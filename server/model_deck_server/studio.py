"""Duet Studio, the owner's video pipeline on the Windows PC, seen through the owner API.

The bridge forwards a narrow set of Duet Studio's JSON routes and streams its
project files. Separately, the fleet state carries what the studio is doing:
a running job that uses the PC's GPUs holds that machine's lane, and each
machine the studio reports on gets its activity lines. The studio is read in
the background with a short timeout, so an outage only marks it offline and
never delays or breaks the owner's state.
"""
import asyncio
import re
import time
from urllib.parse import quote, urlsplit

import httpx
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from .store import Conflict

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")
SEGMENT = re.compile(r"[A-Za-z0-9._-]{1,120}")
JOB_ID = re.compile(r"[A-Za-z0-9-]{1,40}")
RANGE = re.compile(r"bytes=\d*-\d*")
STEPS = ("stems", "split", "voices", "keyframes", "render", "upscale", "assemble")
WHERE = ("5090s", "sparks", "all")
RUN_KEYS = {"steps", "shots", "force", "where"}
MEDIA = ("image/", "video/", "audio/")
PASSED = ("content-type", "content-length", "content-range", "accept-ranges", "content-encoding", "last-modified", "etag")
LINK = re.compile(r"/(f|thumb|poster)/(\S+)")
LINK_ROUTES = {"f": "file", "thumb": "thumb", "poster": "poster"}
STATE_TIMEOUT = 2  # A state read never waits longer than this for the studio.
READ_TIMEOUT, RUN_TIMEOUT = 10, 30
JOB_EVERY, MACHINES_EVERY, OFFLINE_EVERY = 3, 8, 10
FRESH_SECONDS = 30  # Last-known jobs keep holding the lane through a short outage, not longer.


class StudioError(Exception):
    def __init__(self, message, status, code, **extra):
        super().__init__(message)
        self.status, self.code, self.extra = status, code, extra

    def response(self):
        return JSONResponse({"error": {"message": str(self), "type": self.code, "code": self.code, **self.extra}},
                            status_code=self.status, headers={"Cache-Control": "no-store"})


def invalid(message):
    return StudioError(message, 400, "invalid_request")


def rewrite(value):
    """Studio links (/f/, /thumb/, /poster/) as paths relative to the owner API root, so every client reaches them through the bridge."""
    if isinstance(value, dict):
        return {k: rewrite(v) for k, v in value.items()}
    if isinstance(value, list):
        return [rewrite(v) for v in value]
    if isinstance(value, str):
        match = LINK.fullmatch(value)
        if match:
            return f"studio/{LINK_ROUTES[match[1]]}/{match[2]}"
    return value


def rel_path(value):
    parts = value.split("/")
    if len(value) > 240 or not all(SEGMENT.fullmatch(p) and p not in (".", "..") for p in parts):
        raise invalid("That file path is not inside a studio project. Use the links the project page gives.")
    return "/".join(quote(p) for p in parts)


def run_body(data):
    unknown = sorted(set(data) - RUN_KEYS)
    if unknown:
        raise invalid(f"A run takes steps, shots, force and where, not {unknown[0]}.")
    steps = data.get("steps")
    if steps != ["remaining"] and (not isinstance(steps, list) or not 1 <= len(steps) <= len(STEPS)
                                   or len(set(map(str, steps))) != len(steps) or not all(s in STEPS for s in steps)):
        raise invalid("Choose one or more steps: " + ", ".join(STEPS) + ", or remaining on its own.")
    shots = data.get("shots") or []
    if not isinstance(shots, list) or len(shots) > 999 or len(set(shots)) != len(shots) \
            or not all(type(n) is int and 1 <= n <= 999 for n in shots):
        raise invalid("Shots are distinct shot numbers from 1, or none for every shot.")
    force = data.get("force", False)
    if type(force) is not bool:
        raise invalid("force must be true or false.")
    where = data.get("where")
    if where is not None and where not in WHERE:
        raise invalid("Upscales run on the 5090s, the Sparks or all four (5090s, sparks or all).")
    return {"steps": steps, "shots": sorted(shots), "force": force, **({"where": where} if where else {})}


def public_job(job):
    return {"id": job.get("id"), "project": job.get("project"), "label": job.get("label"), "step": job.get("current"),
            "steps": job.get("steps") or [], "groups": job.get("groups") or [], "started": job.get("started")}


class Studio:
    def __init__(self, server, settings):
        self.s = server
        self.base, self.machine = settings["url"], settings["machine"]
        self.port = urlsplit(self.base).port or 80
        self.online, self.problem, self.updated = False, "", None
        self.jobs, self.rows, self.deepseek = [], [], None
        self.cursor = None  # (job id, log offset) of the last job read, so each read fetches only new log text.
        self.due = self.machines_due = 0
        self.task = None

    def label(self):
        return self.s.FLEET.by_id[self.machine]["label"]

    def sparks(self):
        return [m["id"] for m in (self.s.FLEET.head, self.s.FLEET.partner) if m and m["kind"] == "dgx-spark"]

    # ---------- fleet state ----------

    async def current(self):
        """Start a background read when one is due. Only the first read is awaited, and never beyond the timeout."""
        if (self.task is None or self.task.done()) and time.time() >= self.due:
            self.task = asyncio.create_task(self.read())
        if self.updated is None and not self.online and not self.problem:
            await asyncio.wait({self.task}, timeout=STATE_TIMEOUT * 2 + 0.5)

    async def read(self):
        try:
            params = {"job": self.cursor[0], "offset": self.cursor[1]} if self.cursor else None
            job = await self.call("GET", "/api/job", params=params, timeout=STATE_TIMEOUT)
            latest = job.get("job") or {}
            self.cursor = (latest["id"], job["offset"]) if latest.get("id") and isinstance(job.get("offset"), int) else None
            self.jobs = [public_job(j) for j in job.get("running") or [] if isinstance(j, dict)]
            if time.time() >= self.machines_due:
                machines = await self.call("GET", "/api/machines", timeout=STATE_TIMEOUT)
                self.rows = [row for row in machines.get("rows") or [] if isinstance(row, dict)]
                self.deepseek = machines.get("deepseek")
                self.machines_due = time.time() + MACHINES_EVERY
            self.online, self.problem, self.updated = True, "", time.time()
        except StudioError:
            self.online = False
            self.problem = (f"Duet Studio on {self.label()} did not answer within {STATE_TIMEOUT} s. Check that it runs there and that "
                            f"the PC's firewall lets the head reach port {self.port}. Model Deck shows what it last reported.")
        self.due = time.time() + (JOB_EVERY if self.online else OFFLINE_EVERY)

    def fresh(self):
        return self.updated is not None and time.time() - self.updated < FRESH_SECONDS

    def job_machines(self, job):
        return ([self.machine] if "5090s" in job["groups"] else []) + (self.sparks() if "sparks" in job["groups"] else [])

    def public(self):
        return {"online": self.online, "problem": self.problem, "updated": self.updated, "machine": self.machine,
                "jobs": [{**job, "machines": self.job_machines(job)} for job in self.jobs], "deepseek": self.deepseek}

    def holder(self):
        """The running job that has the studio machine's GPUs, while the studio's report is recent."""
        return next((j for j in self.jobs if "5090s" in j["groups"]), None) if self.fresh() else None

    def hold(self, lanes):
        job = self.holder()
        lane = next((lane for lane in lanes if self.machine in lane["machines"]), None)
        if not job or not lane:
            return
        if not lane["held"]:
            lane["operation"] = "upscale" if job["step"] == "upscale" else "render"
        lane.update(held=True, label=job["label"], project=job["project"])

    def refuse(self, lane):
        """A load or a profile change on the studio machine while a studio job has its GPUs would starve one of them."""
        job = self.holder()
        if job and lane == self.machine:
            raise Conflict(f"Duet Studio is rendering on {self.label()} ({job['label']} on {job['project']}). Wait for the job to "
                           "finish or stop it in Studio, then load the model.")

    def placed(self, rows):
        """Each studio row with the deck machine it belongs to: PC rows to the studio machine, Spark rows to the Sparks in order."""
        sparks, placed = iter(self.sparks()), []
        for row in rows:
            where = str(row.get("where", ""))
            machine = self.machine if where.startswith("PC") else next(sparks, None) if "DGX Spark" in where else None
            placed.append({**row, "machine": machine})
        return placed

    def activity(self):
        """Activity sentences per deck machine. Where several rows share a machine (the PC's GPUs), lines only one row
        reports are prefixed with its name."""
        if not self.fresh():
            return {}
        grouped = {}
        for row in self.placed(self.rows):
            if row["machine"]:
                grouped.setdefault(row["machine"], []).append(row)
        result = {}
        for machine, rows in grouped.items():
            lines = []
            for row in rows:
                for line in row.get("activity") or []:
                    if not isinstance(line, str):
                        continue
                    shared = len(rows) > 1 and all(line in (other.get("activity") or []) for other in rows)
                    text = line if len(rows) == 1 or shared else f"{row.get('name', '')}: {line}"
                    if text not in lines:
                        lines.append(text)
            result[machine] = lines
        return result

    # ---------- the owner API ----------

    async def call(self, method, path, params=None, body=None, timeout=READ_TIMEOUT):
        try:
            response = await self.s.RT.http.request(method, self.base + path, params=params, json=body, timeout=timeout,
                                                    follow_redirects=False)
        except httpx.HTTPError:
            raise StudioError(f"Duet Studio on {self.label()} did not answer. Check that it runs there and that the PC's firewall "
                              f"lets the head reach port {self.port}, then retry.", 503, "studio_unavailable") from None
        try:
            value = response.json()
        except ValueError:
            value = None
        if response.status_code == 404:
            raise StudioError("Duet Studio has nothing at that name. Reload the project list; the project may have been renamed "
                              "or removed.", 404, "not_found")
        if 300 <= response.status_code < 400 or not isinstance(value, dict):
            raise StudioError(f"Duet Studio on {self.label()} gave an answer Model Deck cannot read (HTTP {response.status_code}). "
                              "Check that it is up to date and retry.", 503, "studio_unavailable")
        if response.status_code >= 400:
            message = value.get("error") if isinstance(value.get("error"), str) else "Duet Studio refused this without saying why."
            status = 502 if response.status_code in (401, 403) else response.status_code
            raise StudioError(message, status, "studio_refused", **({"outside": True} if value.get("outside") else {}))
        return rewrite(value)

    async def media(self, request, path, params=None, cache="private, no-cache"):
        headers = {}
        wanted = request.headers.get("range", "")
        if RANGE.fullmatch(wanted):
            headers["Range"] = wanted
        client = self.s.RT.http
        try:
            upstream = await client.send(client.build_request("GET", self.base + path, params=params, headers=headers,
                                                              timeout=httpx.Timeout(READ_TIMEOUT, read=60)),
                                         stream=True, follow_redirects=False)
        except httpx.HTTPError:
            raise StudioError(f"Duet Studio on {self.label()} did not answer. Retry shortly.", 503, "studio_unavailable") from None
        kind = upstream.headers.get("content-type", "")
        if upstream.status_code == 416:
            await upstream.aclose()
            return Response(status_code=416, headers={k: upstream.headers[k] for k in ("content-range",) if k in upstream.headers})
        if upstream.status_code not in (200, 206) or not kind.startswith(MEDIA):
            await upstream.aclose()
            raise StudioError("That studio file does not exist or is not an image, video or sound.", 404, "not_found")
        passed = {k: upstream.headers[k] for k in PASSED if k in upstream.headers}
        return StreamingResponse(upstream.aiter_raw(), status_code=upstream.status_code,
                                 headers={**passed, "Cache-Control": cache, "X-Content-Type-Options": "nosniff"},
                                 background=BackgroundTask(upstream.aclose))

    async def dispatch(self, request, method, path, data):
        if method == "GET" and path == "studio/projects":
            return await self.call("GET", "/api/projects")
        match = re.fullmatch(r"studio/projects/([^/]+)(/run)?", path)
        if match:
            if not NAME.fullmatch(match[1]):
                raise invalid("Project names are letters, digits, - and _, up to 48 characters.")
            if method == "GET" and not match[2]:
                return await self.call("GET", f"/api/p/{match[1]}")
            if method == "POST" and match[2]:
                started = await self.call("POST", f"/api/p/{match[1]}/run", body=run_body(data), timeout=RUN_TIMEOUT)
                self.due = self.machines_due = 0
                return started
        if method == "GET" and path == "studio/job":
            query = request.query_params
            params = {}
            if query.get("job"):
                if not JOB_ID.fullmatch(query["job"]):
                    raise invalid("That is not a studio job id.")
                params["job"] = query["job"]
            if query.get("project"):
                if not NAME.fullmatch(query["project"]):
                    raise invalid("Project names are letters, digits, - and _, up to 48 characters.")
                params["project"] = query["project"]
            if query.get("offset"):
                if not query["offset"].isdigit() or len(query["offset"]) > 15:
                    raise invalid("offset is the whole number the last job read returned.")
                params["offset"] = query["offset"]
            return await self.call("GET", "/api/job", params=params)
        if method == "POST" and path == "studio/job/stop":
            job = data.get("job")
            if not isinstance(job, str) or not JOB_ID.fullmatch(job):
                raise invalid("Name the job to stop by its id.")
            stopped = await self.call("POST", "/api/job/stop", body={"job": job}, timeout=RUN_TIMEOUT)
            self.due = self.machines_due = 0
            return stopped
        if method == "GET" and path == "studio/machines":
            machines = await self.call("GET", "/api/machines")
            return {**machines, "rows": self.placed([r for r in machines.get("rows") or [] if isinstance(r, dict)])}
        match = re.fullmatch(r"studio/deepseek/(start|stop)", path)
        if method == "POST" and match:
            answer = await self.call("POST", f"/api/deepseek/{match[1]}", body={}, timeout=RUN_TIMEOUT)
            self.machines_due = 0
            return answer
        match = re.fullmatch(r"studio/(file|thumb)/([^/]+)/(.+)", path)
        if method == "GET" and match:
            if not NAME.fullmatch(match[2]):
                raise invalid("Project names are letters, digits, - and _, up to 48 characters.")
            rel = rel_path(match[3])
            if match[1] == "file":
                return await self.media(request, f"/f/{match[2]}/{rel}")
            width = request.query_params.get("w", "480")
            if not width.isdigit() or not 64 <= int(width) <= 1600:
                raise invalid("Thumbnail width w is a whole number from 64 to 1600.")
            return await self.media(request, f"/thumb/{match[2]}/{rel}", {"w": width}, "private, max-age=3600")
        match = re.fullmatch(r"studio/poster/([^/]+)", path)
        if method == "GET" and match:
            if not NAME.fullmatch(match[1]):
                raise invalid("Project names are letters, digits, - and _, up to 48 characters.")
            return await self.media(request, f"/poster/{match[1]}", cache="private, max-age=3600")
        raise StudioError("Studio operation not found.", 404, "not_found")


async def route(deck, request, method, path, data):
    studio = deck.studio
    if studio is None:
        return StudioError("No Duet Studio is configured on this server. Add a studio entry to the configuration file and "
                           "restart the server.", 503, "studio_not_configured").response()
    try:
        answer = await studio.dispatch(request, method, path, data)
    except StudioError as exc:
        return exc.response()
    if isinstance(answer, Response):
        return answer
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})
