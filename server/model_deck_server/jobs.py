"""Jobs: renders, encodes and other programs, queued here and run on whichever machine of the fleet is free for them.

The queue lives in this server because it is the only program that can keep a model load and a render off the same
graphics card. A job's files come from the owner's computer over the owner API, go on to a machine over the SSH login
its other helpers use, and the runner there (helpers/deck_jobs.py) works on without this server: a restart picks every
job up where it is. placement.py decides who runs where, job_files.py keeps the files.
"""
import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import re
import secrets
import subprocess
import sys
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from fastapi.responses import FileResponse, JSONResponse
from helpers import HELPERS
from helpers.deck_jobs import PROGRAMS

from . import fleet as registry, placement
from .job_files import IDENT, MAX_FILES, JobFiles, relative
from .placement import BESIDE, RESERVE_GIB, UNLOAD
from .residency import MemoryChoice
from .store import Conflict
from .tasks import OwnedTask

log = logging.getLogger("model-deck")

ACTIVE = ("copying", "running", "returning")
OPEN = ("sending", "waiting", *ACTIVE)
CARDS = ("none", "any", "nvidia", "apple")
LISTED, KEPT = 60, 200  # Finished jobs a client gets, and those the list remembers.
FILES_SECONDS, UNCOLLECTED_SECONDS = 3 * 86400, 14 * 86400  # How long a finished job's files stay here.
WATCH_SECONDS = 30
UPLOAD_SECONDS = 900  # Without a byte for this long, an upload has ended.
# How long a machine may not answer before its job is given up there. A render goes on elsewhere from its missing frames;
# a command would begin anew, and it may well be working on, so only a day without a word ends it. What has ended lies
# there whole, a video for one, so it is waited for longer.
SILENT_SECONDS = {"blender": 180, "command": 86400}
ENDED_SILENT_SECONDS = 1800
RETRY_SECONDS = 5
ATTEMPTS = 3
FETCHES = 5  # Copies in a row that a machine finished without the files that were asked for.
RELOAD_AFTER, RELOAD_WAITS = 60, (10, 30, 60, 120, 300, 600)
REFUSED_SECONDS = 7200  # How long a load that is not even begun is asked for again.
SETTLE_SECONDS = 30  # How long a card may take to be free once its models are unloaded.
QUIET_WAIT_SECONDS = 1800  # How long a job that is copied in waits for the models of its card to be quiet.
STUCK_SECONDS = 3600  # How often a machine is asked again to remove what it could not remove.
SLEEP_AFTER = 300
MISSED_SECONDS = 300  # A machine that went without being asked to may be restarting. It is woken after this long.
NOT_WOKEN_SECONDS = 6 * 3600  # A machine that was awake for a job and could not take it is not woken for it again so soon.
GONE_SECONDS = 120  # A woken machine out of sight for this long sleeps again; for less, a reading was missed.
WAKE_AGAIN = 1800
FRAMES = r"\d{1,6}(-\d{1,6})?(,\d{1,6}(-\d{1,6})?)*"
INSTALL = """import base64, os
target = os.path.join(os.path.expanduser("~"), {path!r})
os.makedirs(os.path.dirname(target), exist_ok=True)
with open(target + ".new", "wb") as out:
    out.write(base64.b64decode({data!r}))
os.replace(target + ".new", target)
print("installed")
"""


class Unreachable(Conflict):
    """The machine did not answer, or a copy was cut off. heard says that something arrived all the same."""
    def __init__(self, message, heard=False):
        super().__init__(message)
        self.heard = heard


class Moved(Conflict):
    """The job cannot stay on its machine and goes back to the queue."""
    def __init__(self, message, wait=60, started=False):
        super().__init__(message)
        self.wait, self.started = wait, started


async def call(args, stdin=None, timeout=30):
    """A command's exit code and output. A thread starts it, as in run_program."""
    process = await asyncio.to_thread(subprocess.Popen, args, stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(asyncio.to_thread(process.communicate, stdin), timeout)
        return process.returncode, out
    finally:
        if process.poll() is None:
            process.kill()


def minutes(seconds):
    count = max(1, round(seconds / 60))
    return "a minute" if count == 1 else f"{count} minutes"


def words(value, name, limit, empty=True):
    # \ud800-\udfff is half a character: it can neither be stored nor sent.
    if not isinstance(value, str) or len(value) > limit or not empty and not value.strip() or re.search(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]", value):
        raise Conflict(f"The job's {name} must be text of {'at most' if empty else '1 to'} {limit} characters.")
    return value.strip()


def travels(path):
    """Whether a file's name can be stored here and on the owner's computer."""
    try:
        return bool(relative(path))
    except Conflict:
        return False


def printable(path):
    return "".join(c if c.isprintable() else "?" for c in path)[:120]


def amount(value, name):
    if value is None:
        return 0
    if type(value) not in (int, float) or not 0 <= value <= 1000:
        raise Conflict(f"{name} must be a number of GiB from 0 to 1000.")
    return value


class Jobs:
    def __init__(self, deck):
        self.deck, self.s, self.db = deck, deck.s, deck.db
        self.files = JobFiles(deck.db_path.parent / "jobs")
        self.rows = {row["id"]: row for row in self.db.all("jobs", 1_000_000)}
        saved = self.db.get("settings", "jobs") or {}
        self.paused = saved.get("paused", False)
        self.order = saved.get("order", [])
        self.choices = saved.get("machines", {})
        self.displaced = saved.get("displaced", {})  # lane -> the models unloaded there for jobs, to be loaded again
        self.woken = saved.get("woken", {})  # machine -> when the queue woke it
        self.known = saved.get("known", {})  # machine -> its last look, so a sleeping machine's programs stay known
        self.left = saved.get("left", {})  # machine -> what jobs left there until the machine says it is gone, by job
        self.looks, self.gone = {}, {}
        self.tasks, self.chores, self.used = {}, {}, {}
        self.freed, self.returned = {}, {}  # machine -> when a job last left it; model -> when it was loaded again after one
        for row in self.rows.values():
            if row["status"] == "copying":  # Copied again from the start: half a folder on a machine proves nothing.
                self.left.setdefault(row["machine"], {})[row["id"]] = {"name": row["name"], "slot": row["slot"], "running": False, "next": 0}
                self.remember()
                self.change(row, status="waiting", machine=None, slot=None, progress=None)
            elif row["status"] == "sending":  # Nobody could send while the server was away.
                row["touched"] = time.time()
        self.pass_task = None
        self.watched_at = float("-inf")
        self.pruned_at = 0
        self.pool = ThreadPoolExecutor(16, "jobs")
        self.runner = (HELPERS / "deck_jobs.py").read_bytes()
        self.runner_digest = hashlib.sha256(self.runner).hexdigest()
        self.expected = {}  # sending job -> its announced files by path

    # ---------- What is stored ----------

    def save(self, job):
        self.db.put("jobs", job["id"], job)

    def change(self, job, **values):
        job.update(values)
        self.save(job)

    def remember(self):
        self.db.put("settings", "jobs", {"paused": self.paused, "order": self.order, "machines": self.choices,
                                         "displaced": self.displaced, "woken": self.woken, "known": self.known, "left": self.left})

    def waiting(self):
        return sorted((j for j in self.rows.values() if j["status"] == "waiting"), key=lambda j: j["order"])

    def active(self, machine=None):
        return [j for j in self.rows.values() if j["status"] in ACTIVE and machine in (None, j["machine"])]

    def titles(self, models):
        """Models' names in a sentence, without the remark in brackets that many end with."""
        return [re.sub(r"\s*\([^()]*\)$", "", name) or name for name in self.deck.model_names(models)]

    def label(self, machine):
        return self.s.FLEET.by_id[machine]["label"] if machine in self.s.FLEET.by_id else "A machine that left the fleet"

    # ---------- What the rest of the server asks ----------

    def holder(self, lane):
        """The job that keeps models from loading on this lane ('' for any): one that has, or is about to have, the
        graphics card, or one that was given up while its program may still run there. It is read from what is stored,
        so it holds from the first request after a restart. A model that is loaded beside the job answers on."""
        holding = [j for j in self.active() if j["slot"] == "graphics" and (j["status"] != "returning" or j.get("there"))]
        # A change of the whole fleet does not wait for a machine that may sleep for days.
        holding += [{**e, "machine": m} for m, e in self.lingering() if e["slot"] == "graphics" and (lane or self.s.reachable(m))]
        return next((j for j in holding if lane == "" or self.s.lane_of(j["machine"]) == lane), None)

    def lingering(self, machine=None):
        """Programs of jobs that left their machine and may still run there."""
        return [(m, e) for m, entries in self.left.items() if m in self.s.FLEET.by_id and machine in (None, m) for e in entries.values() if e["running"]]

    def held_words(self, job):
        if "status" not in job:
            return (f"{self.label(job['machine'])} may still be running {job['name']}, a job that was given up or stopped while the machine did not answer, "
                    "so no model can load there until that has ended. Choose a model on another machine.")
        return (f"{self.label(job['machine'])} is running a job that needs its graphics card, so no model can load there until it ends. "
                "Choose a model on another machine, or stop the job in Local, Jobs.")

    async def ended_beside(self, model, lane):
        """Whether a model that is listed as loaded beside a job has ended since: the runtime would load it for a request."""
        if not self.holder(lane):
            return False
        try:
            entries = await self.s.swap_entries(self.s.swap_base(model))
        except (httpx.HTTPError, ValueError):
            return False
        return model not in [r.get("model") for r in entries if isinstance(r, dict)]

    def refuse(self, lane):
        """A load or another change of models on a machine whose card a job has. None is a change of files only."""
        job = None if lane is None else self.holder(lane)
        if job:
            raise Conflict(self.held_words(job))

    def activity(self, machine):
        return [self.doing(job) for job in self.active(machine)]

    def doing(self, job):
        if job["status"] == "copying":
            return f"Copying {job['name']} in" if job.get("progress") else f"{job['name']} waits for the card"
        if job["status"] == "returning":
            return f"Bringing {job['name']} back"
        done = job.get("progress") or {}
        frames = f", frame {done['done']} of {done['total']}" if done.get("unit") == "frames" else ""
        return f"{'Rendering' if job['kind'] == 'blender' else 'Running'} {job['name']}{frames}"

    # ---------- The owner API ----------

    async def route(self, request, method, path):
        parts = path.split("/")
        if path == "jobs" and method == "GET":
            return await self.listing()
        if path == "jobs" and method == "POST":
            return await self.create(await self.sent(request))
        if path == "jobs/settings" and method == "PUT":
            paused = (await self.sent(request)).get("paused")
            if type(paused) is not bool:
                raise Conflict("Say whether the queue is paused: true or false.")
            self.paused = paused
            self.remember()
            return {"paused": paused}
        if path == "jobs/order" and method == "PUT":
            return await self.reorder((await self.sent(request)).get("machines"))
        if len(parts) == 3 and parts[1] == "machines" and method == "PUT":
            return await self.configure(parts[2], await self.sent(request))
        match = re.fullmatch(rf"jobs/({IDENT})(?:/(send|received|stop|next|again)|/(files|results)/(.+))?", path, re.S)
        job = self.rows.get(match[1]) if match else None
        if not match or not job:
            return JSONResponse({"error": {"message": "This job is no longer in the list." if match else "Model Deck operation not found."}}, status_code=404)
        action, kind, name = match[2], match[3], match[4]
        if kind == "files" and method == "PUT":
            return await self.upload(job, relative(name), request)
        if kind == "results" and method == "GET":
            return self.download(job, name)
        if method == "GET" and not action and not kind:
            self.watched_at = time.monotonic()
            results = dict(self.files.results(job["id"]))  # More may arrive meanwhile, in another thread.
            return {**self.public(job), "log": await asyncio.to_thread(self.files.log, job["id"]),
                    "results": [{"path": p, "size": r["size"], "sha256": r["sha256"]} for p, r in results.items()]}
        if method == "DELETE" and not action and not kind:
            if job["status"] in OPEN:
                raise Conflict("Stop this job before removing it from the list.")
            await self.forget(job)
            return {"deleted": True}
        if method == "POST" and action:
            data = await self.s.body(request, optional=True)
            return await getattr(self, "job_" + action)(job, data if isinstance(data, dict) else {})
        return JSONResponse({"error": {"message": "Model Deck operation not found."}}, status_code=404)

    async def sent(self, request):
        data = await self.s.body(request)
        if not isinstance(data, dict):
            raise Conflict("Send a JSON object.")
        return data

    async def listing(self):
        self.watched_at = time.monotonic()
        facts = await self.facts()
        done = sorted((j for j in self.rows.values() if j["status"] not in OPEN), key=lambda j: -(j["finishedAt"] or 0))[:LISTED]
        started = sorted(self.active(), key=lambda j: j["startedAt"] or 0)
        sending = sorted((j for j in self.rows.values() if j["status"] == "sending"), key=lambda j: j["order"])
        return {"version": 1, "serverTime": time.time(), "paused": self.paused,
                "jobs": [self.public(j) for j in [*started, *self.waiting(), *sending, *done]], "machines": [self.machine(m) for m in facts]}

    def public(self, job):
        """A job as a client sees it."""
        waiting = self.waiting() if job["status"] == "waiting" else []
        shown = {k: job.get(k) for k in ("id", "name", "project", "kind", "command", "blender", "needs", "from", "status", "reason", "machine", "slot",
                                         "progress", "secondsLeft", "createdAt", "startedAt", "runningAt", "finishedAt", "files", "attempt",
                                         "unloaded", "delivered", "againOf")}
        if self.paused and waiting:
            shown["reason"] = "The queue is paused."
        return {**shown, "machineName": self.label(job["machine"]) if job["machine"] else None,
                "position": waiting.index(job) + 1 if waiting else None, "resultFiles": job.get("back") or self.files.totals(job["id"]),
                "canRunAgain": job["status"] not in OPEN and job["kept"]}

    async def create(self, data):
        kind = data.get("kind")
        if kind not in ("command", "blender"):
            raise Conflict("A job is a command or a Blender render.")
        listed = data.get("files", [])
        if not isinstance(listed, list) or len(listed) > MAX_FILES:
            raise Conflict(f"A job takes at most {MAX_FILES:,} files. Send only the ones it needs.")
        files, names = [], set()
        for row in listed:
            if not isinstance(row, dict) or type(row.get("size")) is not int or not 0 <= row["size"] <= 2**50:
                raise Conflict("Each file needs its path and its size in bytes.")
            path = relative(row.get("path"))
            if path in names:
                raise Conflict(f"“{path[:120]}” is listed twice.")
            names.add(path)
            files.append({"path": path, "size": row["size"], **({"executable": True} if row.get("executable") is True else {})})
        origin = data.get("from") if isinstance(data.get("from"), dict) else {}
        now, ident = time.time(), secrets.token_hex(12)
        job = {"id": ident, "name": words(data.get("name"), "name", 80, empty=False), "project": words(data.get("project") or "", "project", 60),
               "kind": kind, "command": None, "blender": None, "needs": self.needs(data.get("needs"), kind),
               "from": {"computer": words(origin.get("computer") or "", "computer", 120), "folder": words(origin.get("folder") or "", "folder", 1000),
                        "agent": words(origin.get("agent") or "", "agent", 80)},
               "status": "sending" if files else "waiting", "reason": None, "machine": None, "slot": None, "progress": None, "secondsLeft": None,
               "createdAt": now, "startedAt": None, "runningAt": None, "finishedAt": None, "attempt": 1, "unloaded": None, "delivered": False,
               "againOf": None, "kept": True, "order": now, "touched": now, "files": {"count": len(files), "bytes": sum(f["size"] for f in files)}}
        if kind == "command":
            job["command"] = words(data.get("command"), "command", 8000, empty=False)
        else:
            job["blender"] = self.render(data.get("blender"), names)
        size = job["files"]["bytes"] / 1024**3
        await asyncio.to_thread(self.make_space, size)
        free = await asyncio.to_thread(self.files.free_gib)
        if free < size + RESERVE_GIB:
            raise Conflict(f"{self.label('head')} has {placement.gib(free)} of disk free, and this job's files need {placement.gib(size)}. "
                           "Free some space there, or send only the files the job needs.")
        await asyncio.to_thread(self.files.create, ident, files)
        self.save(job)
        self.rows[ident] = job
        self.s.DB.audit("deck.job-created", ident)
        return self.public(job)

    def needs(self, value, kind):
        value = value if isinstance(value, dict) else {}
        card = value.get("card") or ("any" if kind == "blender" else "none")
        if card not in CARDS:
            raise Conflict("The graphics card must be none, any, nvidia or apple.")
        wanted = value.get("programs") or []
        if not isinstance(wanted, list) or len(wanted) > 20 or not all(isinstance(p, str) and re.fullmatch(r"[A-Za-z0-9][\w.+-]{0,39}", p) for p in wanted):
            raise Conflict("List the programs the job needs by name, such as ffmpeg.")
        machine, system = value.get("machine") or None, value.get("system") or None
        if machine and machine not in self.s.FLEET.by_id:
            named = ", ".join(f"{m['id']} ({m['label']})" for m in self.s.FLEET.machines)
            raise Conflict(f"No machine is called {str(machine)[:40]}. The fleet has {named}.")
        if system and system not in placement.SYSTEM_NAMES:
            raise Conflict("The system must be linux, mac or windows.")
        return {"card": card, "cardMemoryGiB": amount(value.get("cardMemoryGiB"), "The card memory"), "memoryGiB": amount(value.get("memoryGiB"), "The memory"),
                "programs": list(dict.fromkeys(wanted)), "machine": machine, "system": system}

    @staticmethod
    def render(value, names):
        if not isinstance(value, dict):
            raise Conflict("Say which Blender file to render.")
        file = relative(value.get("file"))
        if not file.lower().endswith(".blend") or file not in names:
            raise Conflict(f"{file[:120]} is not a .blend file among the job's files.")
        frames = re.sub(r"\s", "", words(value.get("frames") or "", "frames", 2000))
        if frames and not re.fullmatch(FRAMES, frames):
            raise Conflict("Write frames as 1-250 or 1,5,9-12, or leave them empty for the scene's own range.")
        for part in filter(None, frames.split(",")):
            first, _, last = part.partition("-")
            if last and int(last) < int(first):
                raise Conflict(f"The frames {part} end before they begin.")
        output = value.get("output") or "renders/" + file.rsplit("/", 1)[-1][:-6]
        return {"file": file, "frames": frames, "output": relative(output.strip("/") if isinstance(output, str) else output)}

    async def upload(self, job, path, request):
        if job["status"] != "sending":
            raise Conflict("This job's files are complete.")
        if job["id"] not in self.expected:
            self.expected[job["id"]] = {row["path"]: row for row in self.files.announced(job["id"])}
        row = self.expected[job["id"]].get(path)
        if row is None:
            raise Conflict(f"“{path[:120]}” was not announced for this job.")
        arrived = 0
        async def chunks():
            nonlocal arrived
            async for chunk in request.stream():
                job["touched"] = time.time()
                arrived += len(chunk)
                self.moved(job, len(chunk))
                yield chunk
        if not job.get("progress"):
            job["progress"] = self.copying(job["files"]["bytes"])
        try:
            return await self.files.store(job["id"], path, row["size"], chunks())
        except BaseException:
            self.moved(job, -arrived)
            raise

    @staticmethod
    def copying(total):
        return {"done": 0, "total": total, "unit": "bytes", "fraction": 0}

    @staticmethod
    def moved(job, count):
        progress = job.get("progress")
        if progress and progress["unit"] == "bytes":
            progress["done"] = max(0, min(progress["total"], progress["done"] + count))
            progress["fraction"] = progress["done"] / progress["total"] if progress["total"] else 1

    def download(self, job, name):
        place = self.files.result(job["id"], name)
        if not place or not place.is_file():
            return JSONResponse({"error": {"message": "This file is no longer on the head."}}, status_code=404)
        response = FileResponse(place, media_type="application/octet-stream")
        response.chunk_size = 1024 * 1024
        return response

    async def job_send(self, job, data):
        if job["status"] == "sending":
            missing = await asyncio.to_thread(self.files.missing, job["id"])
            if missing:
                more = f" and {len(missing) - 3} more" if len(missing) > 3 else ""
                raise Conflict(f"These files have not arrived: {', '.join(missing[:3])}{more}.")
            if job["status"] != "sending":  # It was stopped while the files were looked over.
                return self.public(job)
            self.expected.pop(job["id"], None)
            self.change(job, status="waiting", progress=None, reason=None)
            self.soon()
        return self.public(job)

    async def job_received(self, job, data):
        if job["status"] not in OPEN and type(data.get("count")) is int and data["count"] >= len(self.files.results(job["id"])):
            self.change(job, delivered=True)
        return self.public(job)

    async def job_next(self, job, data):
        waiting = self.waiting()
        if job not in waiting:
            raise Conflict("Only a waiting job can be moved to the front.")
        if waiting[0] is not job:
            self.change(job, order=waiting[0]["order"] - 1)
            self.soon()
        return self.public(job)

    async def job_stop(self, job, data):
        if job["status"] in ("sending", "waiting"):
            await self.end(job, "stopped", None)
        elif job["status"] in ACTIVE and not job.get("stopping"):
            self.change(job, stopping=True, reason="Stopping")
            task = self.tasks.get(job["id"])
            if job["status"] != "running" and task:
                task.cancel()  # Only files are moving; a running program is asked to end by the task that follows it.
        self.s.DB.audit("deck.job-stopped", job["id"])
        return self.public(job)

    async def job_again(self, job, data):
        if job["status"] in OPEN:
            raise Conflict("This job has not ended yet.")
        if not job["kept"] or not await asyncio.to_thread(self.files.kept, job["id"]):
            raise Conflict("The head no longer has this job's files. Send it again from its folder.")
        ident, now = secrets.token_hex(12), time.time()
        fresh = {**job, "id": ident, "againOf": job["id"], "status": "waiting", "createdAt": now, "order": now, "touched": now, "delivered": False,
                 "attempt": 1, "carried": []}
        for key in ("reason", "machine", "slot", "progress", "secondsLeft", "startedAt", "runningAt", "finishedAt", "unloaded"):
            fresh[key] = None
        for key in ("stopping", "excluded", "outcome", "logAt", "pace", "how", "back", "begun", "savedAt", "cuts", "there", "refused", "short"):
            fresh.pop(key, None)
        if job["kind"] == "blender" and job["status"] != "done":
            fresh["carried"] = [*job.get("carried", []), *self.files.results(job["id"])]
        await asyncio.to_thread(self.files.reuse, job["id"], ident)
        self.save(fresh)
        self.rows[ident] = fresh
        self.soon()
        return self.public(fresh)

    async def configure(self, machine, data):
        if machine not in self.s.FLEET.by_id:
            raise Conflict("This machine is not in the fleet.")
        if set(data) - {"enabled", "unload"} or not all(type(v) is bool for v in data.values()):
            raise Conflict("Say whether the machine takes jobs (enabled) and whether its model may be unloaded for one (unload): true or false.")
        if data.get("unload") and not self.can_unload(machine):
            raise Conflict(f"{self.label(machine)} shares its models with other machines, so they are never unloaded for a job.")
        self.choices[machine] = {**self.choices.get(machine, {}), **data}
        self.remember()
        self.soon()
        return next(self.machine(m) for m in await self.facts() if m["id"] == machine)

    async def reorder(self, machines):
        known = [m["id"] for m in self.s.FLEET.machines]
        if not isinstance(machines, list) or not all(isinstance(m, str) for m in machines) or sorted(machines) != sorted(known):
            raise Conflict("Send every machine of the fleet once, the first choice first.")
        self.order = machines
        self.remember()
        self.soon()
        return {"machines": [self.machine(m) for m in await self.facts()]}

    # ---------- The machines ----------

    def in_order(self):
        """The fleet in the owner's order; before there is one, cards that render fastest first and the shared lane last."""
        rank = {"linux-pc": 0, "windows-pc": 1, "mac-studio": 2, "dgx-spark": 3}
        return sorted(self.s.FLEET.machines, key=lambda m: (self.order.index(m["id"]) if m["id"] in self.order else 1000,
                                                            m["role"] != "standalone", rank.get(m["kind"], 4)))

    def can_unload(self, machine):
        return self.s.FLEET.by_id[machine]["role"] == "standalone"

    def takes(self, machine):
        """Whether the machine takes jobs. Until the owner says so, only machines that stand alone do."""
        return self.choices.get(machine, {}).get("enabled", self.can_unload(machine))

    def may_unload(self, machine):
        return self.can_unload(machine) and self.choices.get(machine, {}).get("unload", True)

    async def facts(self):
        """What every machine has and does now, in the owner's order: what placement decides on and clients show."""
        s, now = self.s, time.time()
        readings, _, disks, entries = await asyncio.gather(s.standalone_telemetry(), s.telemetry(), self.deck.disk_state(),
                                                           s.running_entries(lane="", listing=True))
        readings = {**{r["id"]: r for r in s.RT.machines}, **readings}
        disks = {d["id"]: (d["free"] / 1024**3, d["total"] / 1024**3) for d in disks if d["online"]}
        locked, studio = s.quarantined(), self.deck.studio.holder() if self.deck.studio else None
        rows = []
        for record in self.in_order():
            ident, kind, lane = record["id"], record["kind"], s.lane_of(record["id"])
            reading, look = readings.get(ident, {}), self.known.get(ident)
            cards = [c for c in reading.get("gpus") or [] if None not in (c.get("memoryTotalGiB"), c.get("memoryUsedGiB"))]
            unified = kind not in registry.NVIDIA_KINDS
            card = max(cards, key=lambda c: c["memoryTotalGiB"] - c["memoryUsedGiB"], default=None)
            power = self.deck.power_state(ident)
            asleep = power and power["state"] in ("asleep", "sleeping")
            if asleep and now - power["since"] < (WAKE_AGAIN if power.get("note") else MISSED_SECONDS if power.get("unasked") else 0):
                asleep, power = False, None  # It did not wake a moment ago, or went by itself: it is not woken at once.
            loaded = {r["model"]: r.get("state") for r in entries if isinstance(r, dict) and r.get("machine") == lane and r.get("model")}
            held = [v for v in s.lane_entries(lane).values() if not v.get("queued")]
            busy = {j["slot"]: j["name"] for j in [*(e for _, e in self.lingering(ident)), *self.active(ident)]}
            online = bool(reading.get("online"))
            total = {"cardTotal": reading.get("memoryTotalGiB") if unified else card and card["memoryTotalGiB"],
                     "ramTotal": reading.get("memoryTotalGiB" if unified else "systemMemoryTotalGiB")}
            if online and look and any(v and v != look.get(k) for k, v in total.items()):  # Known for when it sleeps.
                look.update({k: v for k, v in total.items() if v})
                self.remember()
            elif not online and look:
                total = {k: look.get(k) for k in total}
            rows.append({
                "id": ident, "record": record, "label": record["label"], "system": placement.SYSTEMS[kind], "now": now,
                "enabled": self.takes(ident), "unload": self.may_unload(ident), "online": online, "reading": reading,
                "power": "asleep" if asleep else power["state"] if power else None, "recovering": lane in locked,
                "personal": kind == "windows-pc" and bool(record.get("power")) and ident not in self.woken,
                "programs": look["programs"] if look else None, "sought": look["sought"] if look else [], "cores": look and look.get("cores"),
                "load": self.looks.get(ident, {}).get("load") if online else None, "problem": self.looks.get(ident, {}).get("problem"),
                "card": "apple" if kind == "mac-studio" else "nvidia", "gpu": card,
                "cardFree": reading.get("memoryAvailableGiB") if unified else card and card["memoryTotalGiB"] - card["memoryUsedGiB"],
                **total,
                "ramFree": reading.get("memoryAvailableGiB" if unified else "systemMemoryAvailableGiB"),
                "diskFree": disks.get(ident, (None, None))[0], "diskTotal": disks.get(ident, (None, None))[1],
                "busy": {"graphics": busy.get("graphics"), "processor": busy.get("processor")},
                "loaded": list(loaded), "models": self.titles(loaded), "answering": any(not v.get("deckControl") for v in held),
                "changing": any(v.get("deckControl") or v.get("cold") for v in held),
                "quiet": now - max([self.used.get(lane, 0), *map(self.last_used, loaded)]),
                "other": f"ComfyUI is making images on {record['label']}." if self.deck.comfy.busy(lane) else
                         f"Duet Studio is rendering on {record['label']}." if studio and lane == self.deck.studio.machine else None})
        return rows

    def last_used(self, model):
        return (self.db.get("settings", "resident:" + model) or {}).get("lastUsed", 0)

    def machine(self, m):
        """A machine as the Jobs page shows it."""
        jobs = {j["slot"]: j["id"] for j in self.active(m["id"])}
        lane = self.s.lane_of(m["id"])
        away_models = self.titles(self.displaced.get(lane, {}).get("models", []))
        loading = self.chores.get(f"load:{lane}")
        coming = (f"Loading {away_models[0]} again" if loading and not loading.done() else
                  f"{' and '.join(away_models)} could not be loaded again yet" if self.displaced[lane].get("problem") else
                  f"{' and '.join(away_models)} is loaded again when no job needs the card") if away_models else None
        ending = next((f"Ending {e['name']}" for _, e in self.lingering(m["id"])), None)
        away = m["power"] if m["power"] in ("asleep", "sleeping", "waking") else "away"
        state = ("off" if not m["enabled"] and not jobs else "recovering" if m["recovering"] else "busy" if jobs else
                 ("asleep" if away == "sleeping" else away) if not m["online"] else
                 "full" if m["diskFree"] is not None and m["diskFree"] < RESERVE_GIB else "ready")
        loaded = " and ".join(m["models"])
        line = ("; ".join(self.activity(m["id"])) if jobs else
                "Switched off for jobs" if state == "off" else
                {"recovering": "Recovering from a failed model operation", "asleep": "Asleep, wakes for a job", "waking": "Waking",
                 "away": "Not answering", "full": f"Only {placement.gib(m['diskFree'] or 0)} of disk free"}.get(state) or
                ("Going to sleep" if m["power"] == "asleep" else None) or ending or (m["other"] or "").rstrip(".") or coming or m["problem"] or
                ("Awake, so somebody may be using it" if m["personal"] else
                 f"{loaded} is answering" if loaded and m["answering"] else f"{loaded} is loaded" if loaded else "Free"))
        gpu, reading = m["gpu"], m["reading"]
        card = None
        if m["online"] and m["cardTotal"]:
            values = gpu or {"name": "Apple graphics" if m["card"] == "apple" else "NVIDIA graphics", "utilization": reading.get("gpuUtilization"),
                             "temperature": reading.get("temperature"), "powerWatts": reading.get("powerWatts"), "memoryTotalGiB": m["cardTotal"],
                             "memoryUsedGiB": m["cardTotal"] - (m["cardFree"] or 0)}
            card = {k: values.get(k) for k in ("name", "utilization", "memoryUsedGiB", "memoryTotalGiB", "temperature", "powerWatts")}
        return {"id": m["id"], "name": m["record"]["name"], "label": m["label"], "kind": m["record"]["kind"], "enabled": m["enabled"],
                "unload": m["unload"], "canUnload": self.can_unload(m["id"]), "state": state, "line": line,
                "slots": [{"kind": kind, "job": jobs.get(kind)} for kind in ("graphics", "processor")], "models": m["models"], "gpu": card,
                "processor": {"load": m["load"], "cores": m["cores"]} if m["cores"] else None,
                "memory": {"availableGiB": m["ramFree"], "totalGiB": m["ramTotal"]} if m["online"] and m["ramTotal"] else None,
                "disk": {"freeGiB": m["diskFree"], "totalGiB": m["diskTotal"]} if m["diskTotal"] else None, "programs": m["programs"] or {}}

    def runner_argv(self, machine, *args):
        record = self.s.FLEET.by_id[machine]
        if record["role"] == "head":
            return [sys.executable, *(str(Path.home() / a) if a == registry.runner(record) else a for a in args)]
        return ["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=8", "-oServerAliveInterval=10", "-oServerAliveCountMax=3", record["ssh"],
                record.get("python", "python3"), *args]

    async def ask(self, machine, command, *args, stdin=None, timeout=30):
        """One runner command on a machine. A machine without the runner gets it first."""
        for attempt in range(2):
            try:
                code, out = await call(self.runner_argv(machine, registry.runner(self.s.FLEET.by_id[machine]), command, *args),
                                       None if stdin is None else (json.dumps(stdin) + "\n").encode(), timeout)
            except (TimeoutError, OSError):
                raise Unreachable(f"{self.label(machine)} is not answering.") from None
            answer = self.answer(out)
            if answer is not None:
                if answer.get("error") and "status" not in answer:  # A job's state has an error of its own.
                    raise Conflict(str(answer["error"])[:400])
                return answer
            if code == 255 or attempt:
                raise Unreachable(f"{self.label(machine)} is not answering." if code == 255 else f"The job runner on {self.label(machine)} did not answer.")
            await self.install(machine)

    @staticmethod
    def answer(out):
        try:
            value = json.loads(out.decode(errors="replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None
        return value if isinstance(value, dict) else None

    async def install(self, machine):
        """Put this version's runner beside the machine's other helpers. Its script travels on standard input."""
        script = INSTALL.format(path=registry.runner(self.s.FLEET.by_id[machine]), data=base64.b64encode(self.runner).decode())
        try:
            code, out = await call(self.runner_argv(machine, "-"), script.encode(), 60)
        except (TimeoutError, OSError):
            raise Unreachable(f"{self.label(machine)} is not answering.") from None
        if b"installed" not in out:
            raise Unreachable(f"The job runner could not be installed on {self.label(machine)}. Check that its model-deck folder can be written to.")
        self.s.DB.audit("deck.job-runner-installed", machine)

    async def look(self, machine):
        """A machine's programs, processor and leftover jobs."""
        entry, names = self.looks[machine], sorted({p for j in self.waiting() for p in j["needs"]["programs"]})
        try:
            seen = await self.ask(machine, "look", *names, timeout=25)
            if seen.get("runner") != self.runner_digest:  # Running jobs keep the one they were started with.
                await self.install(machine)
                seen = await self.ask(machine, "look", *names, timeout=25)
        except Conflict as exc:
            entry.update(at=time.time(), load=None, problem=str(exc).rstrip("."))
            return
        entry.update(at=time.time(), load=seen.get("load"), idle=seen.get("idleSeconds"), problem=None, runner=self.runner_digest)
        known = {**self.known.get(machine, {}), "programs": {str(k).lower(): str(v) for k, v in (seen.get("programs") or {}).items()}, "cores": seen.get("cores"),
                 "sought": sorted({n.lower() for n in (*PROGRAMS, *names)})}
        if self.known.get(machine) != known:
            self.known[machine] = known
            self.remember()
        for ident in seen.get("jobs") or []:
            if ident in self.rows and ident not in self.left.get(machine, {}) and not any(j["id"] == ident for j in self.active(machine)):
                self.leave(self.rows[ident], machine)

    async def renew(self, machine):
        """This version's runner on the machine, before it is given a job."""
        entry = self.looks.setdefault(machine, {"at": 0, "task": None})
        if entry.get("runner") != self.runner_digest:
            if (await self.ask(machine, "look", timeout=25)).get("runner") != self.runner_digest:
                await self.install(machine)
            entry["runner"] = self.runner_digest

    def leave(self, job, machine, running=False):
        """Have a machine forget a job that is over there. What it left is remembered until the machine says that it is
        gone, and a program that may still run keeps its place until then: a load beside it would share its card."""
        self.left.setdefault(machine, {})[job["id"]] = {"name": job["name"], "slot": job["slot"], "running": running, "next": 0}
        self.remember()
        self.tidy(machine, job["id"])

    def tidy(self, machine, ident):
        return self.chore(f"clear:{machine}:{ident}", self.clear(machine, ident))

    def tidy_up(self, facts):
        for m in facts:
            for ident, entry in list(self.left.get(m["id"], {}).items()):
                if m["online"] and time.time() >= entry["next"] and not any(j["id"] == ident for j in self.active(m["id"])):
                    self.tidy(m["id"], ident)

    async def clear(self, machine, ident):
        entry = self.left[machine][ident]
        entry["next"] = time.time() + 15
        try:
            await self.ask(machine, "remove", ident)
        except Unreachable:
            raise
        except Conflict:
            await self.ask(machine, "stop", ident)
            for tries in range(10):  # A program gets ten seconds to end by itself.
                await asyncio.sleep(3)
                try:
                    await self.ask(machine, "remove", ident)
                    break
                except Unreachable:
                    raise
                except Conflict:
                    if (await self.ask(machine, "state", ident)).get("status") != "running":
                        # Its program has ended, so the card is free. Only its files can't be removed, such as another account's.
                        entry.update(running=False, next=time.time() + STUCK_SECONDS)
                        self.remember()
                        async with self.s.RT.slots:
                            self.s.RT.slots.notify_all()
                        self.soon()
                        raise
                    if tries == 9:
                        entry["next"] = time.time() + 15
                        raise
        self.gone_from(machine, ident)
        async with self.s.RT.slots:
            self.s.RT.slots.notify_all()
        self.soon()

    def gone_from(self, machine, ident):
        if self.left.get(machine, {}).pop(ident, None):
            if not self.left[machine]:
                self.left.pop(machine)
            self.remember()

    # ---------- The scheduler ----------

    def watched(self):
        return time.monotonic() - self.watched_at < WATCH_SECONDS

    def soon(self):
        """Look at the queue now, not at the next scheduler pass."""
        if not self.deck.closed and (self.pass_task is None or self.pass_task.done()):
            self.pass_task = asyncio.create_task(self.run_pass())

    def tick(self):
        now = time.time()
        for lane in {self.s.lane_of(m["id"]) for m in self.s.FLEET.machines}:
            if any(not v.get("deckControl") for v in self.s.lane_entries(lane).values()):
                self.used[lane] = now
        left = any(m in self.s.FLEET.by_id and self.s.reachable(m) for m in self.left)
        if self.watched() or self.displaced or self.woken or left or now - self.pruned_at > 3600 or any(j["status"] in OPEN for j in self.rows.values()):
            self.soon()

    async def run_pass(self):
        try:
            for job in self.active():
                if job["id"] not in self.tasks:  # After a restart: the runner went on without this server.
                    self.begin(job)
            now = time.time()
            for job in [j for j in self.rows.values() if j["status"] == "sending" and now - j["touched"] > UPLOAD_SECONDS]:
                await self.end(job, "failed", "Its files stopped arriving. Send the job again.")
            if now - self.pruned_at > 3600:
                self.pruned_at = now
                await self.prune()
            facts = await self.facts()
            self.look_around(facts)
            self.tidy_up(facts)
            if not self.paused and self.waiting():
                await self.place(facts)
            self.put_back(facts)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("The job queue's pass failed; it retries in two seconds.")

    def look_around(self, facts):
        every = 10 if self.watched() else 30
        if not self.watched() and not self.waiting():
            return
        for m in facts:
            if not m["enabled"] or not m["online"]:
                continue
            entry = self.looks.setdefault(m["id"], {"at": 0, "task": None})
            if time.time() - entry["at"] > every and (entry["task"] is None or entry["task"].done()):
                entry["task"] = self.chore(f"look:{m['id']}", self.look(m["id"]))

    def chore(self, name, work):
        """A piece of background work, one at a time per name."""
        task = self.chores.get(name)
        if task and not task.done():
            work.close()
            return task
        async def guarded():
            try:
                await work
            except Conflict as exc:
                log.warning("Jobs, %s: %s", name, exc)
            except Exception:
                log.exception("Jobs, %s failed.", name)
        self.chores[name] = asyncio.create_task(guarded())
        return self.chores[name]

    async def place(self, facts):
        start, wake, reasons = placement.choose(self.waiting(), facts)
        for job, machine, how in start:
            reason = await self.claim(job, machine, how)
            if reason:
                reasons[job["id"]] = reason
            else:
                self.begin(job)
        for job, machine in wake:
            try:
                await self.deck.wake_machine(machine)
            except (Conflict, OSError) as exc:
                reasons[job["id"]] = str(exc) if isinstance(exc, Conflict) else f"{self.label(machine)} could not be woken."
                continue
            self.woken[machine] = time.time()
            self.remember()
        for job in self.waiting():
            if job["id"] in reasons:
                job["reason"] = reasons[job["id"]]  # Not stored: every pass says it anew.

    async def reading(self, machine):
        """A machine's telemetry of this moment."""
        if self.s.FLEET.by_id[machine]["role"] == "standalone":
            return await self.deck.machine_helper(machine, "telemetry", timeout=15)
        await self.s.telemetry()
        return next((r for r in self.s.RT.machines if r["id"] == machine), {})

    async def card_free(self, machine):
        """A machine's free graphics memory read now: the listed reading may be from before a model grew."""
        reading = await self.reading(machine)
        if self.s.FLEET.by_id[machine]["role"] != "standalone":
            return reading.get("memoryAvailableGiB")
        cards = [c["memoryTotalGiB"] - c["memoryUsedGiB"] for c in reading.get("gpus") or [] if None not in (c.get("memoryTotalGiB"), c.get("memoryUsedGiB"))]
        return max(cards) if cards else reading.get("memoryAvailableGiB")

    def room(self, job, machine):
        return placement.room(job, "apple" if self.s.FLEET.by_id[machine]["kind"] == "mac-studio" else "nvidia")

    async def claim(self, job, machine, how):
        """Take the machine for the job, or say why not. The check and the claim share the admission lock, so no request
        can start a load between them; from then on holder() refuses loads."""
        name, place, lane = self.label(machine), placement.slot(job), self.s.lane_of(machine)
        if place == "graphics" and how == BESIDE:
            try:
                free = await self.card_free(machine)
            except Conflict as exc:
                return str(exc)
            if free is None or free < self.room(job, machine):
                self.s.probe_soon(machine)
                return f"{name}'s card filled up a moment ago."
        async with self.s.RT.slots:
            if job["status"] != "waiting":
                return "This job is no longer waiting."
            if any(j["slot"] == place for j in [*self.active(machine), *(e for _, e in self.lingering(machine))]):
                return f"{name} is running another job."
            if (self.deck.power_state(machine) or {}).get("state") == "sleeping":
                return f"{name} is going to sleep."
            if place == "graphics":
                entries = self.s.lane_entries(lane)
                if any(v.get("deckControl") or v.get("cold") for v in entries.values()):
                    return f"{name} is loading or unloading a model."
                if how == UNLOAD and entries or any(v.get("ollama") for v in entries.values()):
                    return f"A model is answering on {name}."
                if self.deck.comfy.busy(lane):
                    return f"ComfyUI is making images on {name}."
            now = time.time()
            self.change(job, status="copying", machine=machine, slot=place, how=how, reason=None, startedAt=job["startedAt"] or now,
                        progress=self.copying(job["files"]["bytes"]), secondsLeft=None, unloaded=None)
            return None

    def begin(self, job):
        self.tasks[job["id"]] = OwnedTask(self.drive(job))

    async def drive(self, job):
        """Everything that happens to a job on its machine, from any point a restart left it at."""
        try:
            if job["status"] == "copying":
                machine = job["machine"]
                if job["id"] in self.left.get(machine, {}):  # What an earlier try left on the same machine.
                    await asyncio.wait({self.tidy(machine, job["id"])})
                    if job["id"] in self.left.get(machine, {}):
                        raise Moved(f"{self.label(machine)} has not cleared away this job's last try yet.", 30)
                await self.renew(machine)
                await self.copy_in(job)
                if job["how"] == UNLOAD:  # Last, so that its models answer meanwhile, and stay when the copy fails.
                    await self.make_room(job)
                self.change(job, status="running", runningAt=time.time(), progress=None, logAt=0, pace=None, begun=False, there=True)
            if job["status"] == "running":
                if not job["begun"]:  # Asked again after a restart or a lost answer: a job that runs is not started twice.
                    spec = await self.spec(job)
                    await self.patient(job, lambda: self.ask(job["machine"], "start", job["id"], stdin=spec, timeout=60))
                    self.change(job, begun=True)
                await self.follow(job)
            await self.bring_back(job)
        except asyncio.CancelledError:
            if self.deck.closed or not job.get("stopping"):
                raise
            await self.end(job, "stopped", None)
        except Moved as exc:
            await self.requeue(job, exc)
        except Unreachable as exc:
            await self.requeue(job, Moved(str(exc), 300))
        except Conflict as exc:
            if job["status"] == "copying":  # Nothing was started yet, so nothing has failed.
                await self.requeue(job, Moved(str(exc), 300))
            else:
                await self.end(job, "failed", str(exc))
        except Exception:
            log.exception("Job %s failed in the queue.", job["id"])
            await self.end(job, "failed", "The queue could not finish this job. The server's log on the head says why; run it again.")
        finally:
            self.tasks.pop(job["id"], None)
            self.soon()

    async def quiet_models(self, job, until):
        """The models to unload for the job, once nobody has asked them for two minutes: the copy may have taken a while."""
        machine, name = job["machine"], self.label(job["machine"])
        while True:
            m = next(m for m in await self.facts() if m["id"] == machine)
            if m["cardFree"] is not None and m["cardFree"] >= self.room(job, machine):
                return []
            try:
                loaded = [r["model"] for r in await self.s.swap_entries(self.s.FLEET.by_id[machine]["swapUrl"]) if isinstance(r, dict) and r.get("model")]
            except (httpx.HTTPError, ValueError):
                raise Moved(f"{name} did not say which models it runs.", 30) from None
            names = " and ".join(self.titles(loaded))
            if loaded and not m["unload"]:
                raise Moved(f"{names} fills {name}, and its models are not unloaded for jobs.", 60)
            for model in loaded:  # Before the first one is unloaded: half the room is of no use.
                try:
                    await self.s.require_model(model)
                except Conflict:
                    raise Moved(f"{name} also runs {self.titles([model])[0]}, which Model Deck can't unload, so there is no room for this job.", 900) from None
            if not loaded or not m["answering"] and not m["changing"] and m["quiet"] >= placement.QUIET_SECONDS:
                return loaded
            if time.time() > until:
                raise Moved(f"{names} on {name} stayed in use for {minutes(QUIET_WAIT_SECONDS)}.", 900)
            job["reason"] = f"{names} is answering on {name}. The job starts once it has been quiet for two minutes."
            await asyncio.sleep(2)

    async def make_room(self, job):
        """Unload the machine's models for the job, and make sure that the card is really free."""
        machine, lane, until = job["machine"], self.s.lane_of(job["machine"]), time.time() + QUIET_WAIT_SECONDS
        job["progress"] = None
        loaded = await self.quiet_models(job, until)
        job["reason"] = None
        for model in loaded:
            while True:
                try:
                    operation = await self.deck.start_control("unload", {"model": model})
                    break
                except Conflict as exc:  # Somebody asked it at this moment, or another operation runs.
                    if time.time() > until:
                        raise Moved(str(exc), 300) from None
                    job["reason"] = str(exc)
                    await asyncio.sleep(5)
                    if model not in await self.quiet_models(job, until):
                        operation = None
                        break
            job["reason"] = None
            if not operation:
                continue
            if self.deck.resident_models:
                entry = self.displaced.setdefault(lane, {"models": [], "tries": 0})
                entry["models"] = [m for m in entry["models"] if m != model] + [model]
                self.remember()
            while operation["status"] == "running":
                await asyncio.sleep(0.25)
            if operation["status"] != "completed":
                raise Moved(f"The model on {self.label(machine)} could not be unloaded: {operation.get('error') or 'the unload did not finish'}", 300)
        self.change(job, unloaded=" and ".join(self.titles(loaded)) or None)
        need, until = self.room(job, machine), time.time() + SETTLE_SECONDS
        while True:
            try:
                free = await self.card_free(machine)
            except Conflict:  # One missed reading says nothing.
                free = None
            if free is not None and free >= need:
                return
            if time.time() > until:
                if free is None:
                    raise Moved(f"{self.label(machine)} did not report its card's memory.", 300)
                words = (f"{self.label(machine)}'s card has only {placement.gib(free)} free even without its models, "
                         f"and this job needs {placement.gib(placement.card_need(job))} and {placement.CARD_SPARE_GIB} GiB to spare.")
                if loaded:  # Unloading them a third time would not help either.
                    job["short"] = [*job.get("short", []), machine]
                    if job["short"].count(machine) > 1:
                        job["refused"] = {**job.get("refused", {}), machine: words}
                raise Moved(words, 900)
            await asyncio.sleep(1)

    async def stream(self, args, work):
        """Run a command in the copy pool with work(process) feeding or reading it; its exit code and what work returned."""
        started = {}
        def run():
            process = started["process"] = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                if started.get("cancelled"):
                    raise BrokenPipeError()
                value = work(process)
                return process.wait(60), value
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdout.close()
                with contextlib.suppress(OSError):
                    process.stdin.close()
        task = asyncio.get_running_loop().run_in_executor(self.pool, run)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            started["cancelled"] = True
            if process := started.get("process"):
                process.kill()
            with contextlib.suppress(Exception):
                await task
            raise

    async def copy_in(self, job):
        def feed(process):
            with contextlib.suppress(BrokenPipeError):
                self.files.pack(job["id"], process.stdin, lambda count: self.moved(job, count))
                process.stdin.close()
            return process.stdout.read()
        machine = job["machine"]
        for attempt in range(2):
            job["progress"] = self.copying(job["files"]["bytes"])
            args = self.runner_argv(machine, registry.runner(self.s.FLEET.by_id[machine]), "receive", job["id"])
            code, out = await self.stream(args, feed)
            answer = self.answer(out)
            if answer and not answer.get("error"):
                return
            if answer:
                words = f"{self.label(machine)} could not take the files: {str(answer['error'])[:300]}"
                if answer.get("never"):  # Names its disk can't store: the same at every try.
                    job["refused"] = {**job.get("refused", {}), machine: words}
                raise Moved(words, 900)
            if code == 255 or attempt:
                job["cuts"] = job.get("cuts", 0) + 1
                raise Moved(f"The copy to {self.label(machine)} was cut off.", min(300, 5 * 2 ** job["cuts"]))
            await self.install(machine)

    async def spec(self, job):
        machine = job["machine"]
        facts = next(m for m in await self.facts() if m["id"] == machine)
        limit = None
        if facts["system"] == "linux":
            free = facts["ramFree"]
            with contextlib.suppress(Conflict):  # The listed reading may be from before a model was unloaded.
                own = self.s.FLEET.by_id[machine]["kind"] in registry.NVIDIA_KINDS
                free = (await self.reading(machine)).get("systemMemoryAvailableGiB" if own else "memoryAvailableGiB")
            limit = free and max(4, round(free - placement.RAM_SPARE_GIB, 1))
        return {"id": job["id"], "kind": job["kind"], "command": job["command"], "blender": job["blender"], "card": job["needs"]["card"],
                "memoryLimitGiB": limit,
                "done": [*job.get("carried", []), *self.files.results(job["id"])] if job["kind"] == "blender" else []}

    async def state(self, job):
        """What the runner says of the job. An error of its own, a disk that is slow to answer for one, says nothing of the job."""
        try:
            return await self.ask(job["machine"], "state", job["id"], str(job.get("logAt") or 0))
        except Unreachable:
            raise
        except Conflict as exc:
            raise Unreachable(str(exc)) from None

    async def patient(self, job, work):
        """Repeat work until the machine answers, for as long as a job of its kind may be out of sight."""
        since, limit = None, SILENT_SECONDS[job["kind"]]
        if job["status"] == "returning":
            limit = max(limit, ENDED_SILENT_SECONDS)
        while True:
            try:
                answer = await work()
                if since and not job.get("stopping"):
                    job["reason"] = None
                return answer
            except Unreachable as exc:
                now = time.time()
                since = now if exc.heard or not since else since
                if job.get("stopping") and now - since > 60:
                    return None
                if now - since > limit:
                    words = f"{self.label(job['machine'])} stopped answering while the job ran."
                    if job["kind"] == "blender":
                        raise Moved(words, 900, started=True) from None
                    raise Conflict(words + " Run it again when the machine is back, or on another one.") from None
                job["reason"] = (f"{exc} Trying again." if now - since < 60 else
                                 f"{self.label(job['machine'])} has not answered for {minutes(now - since)}. The job goes on there if the machine is up.")
                await asyncio.sleep(RETRY_SECONDS)

    async def follow(self, job):
        machine, asked = job["machine"], False
        while True:
            state = await self.patient(job, lambda: self.state(job))
            if state is None:
                break
            status = state.get("status")
            self.add_log(job, state)
            if status in ("lost", "none"):  # "none" after its start: a power cut took the runner's own notes.
                if job.get("stopping"):
                    break
                words = f"{self.label(machine)} restarted or ended the job while it ran."
                if job["kind"] == "blender":
                    await self.fetch(job, state)
                    raise Moved(words, 30, started=True)
                raise Conflict(words + " Run it again.")
            self.measure(job, state.get("progress"))
            if not job.get("stopping"):
                job["reason"] = None
            if status != "running":
                self.change(job, status="returning", outcome={"status": status, "reason": self.outcome(job, state)}, secondsLeft=None,
                            ran=job["progress"], progress=None, there=False)
                self.free(machine)
                return
            if job.get("stopping") and not asked:
                await self.patient(job, lambda: self.ask(machine, "stop", job["id"]))
                asked = True
            await self.fetch(job, state)
            if time.time() - job.get("savedAt", 0) > 10:
                self.change(job, savedAt=time.time())
            await asyncio.sleep(2 if self.watched() or time.time() - job["runningAt"] < 60 else 5)
        self.change(job, status="returning", outcome={"status": "stopped", "reason": None}, secondsLeft=None, ran=job["progress"], progress=None)

    def add_log(self, job, state):
        """Keep the output that came with a state, and where it goes on. A program that prints faster than it is read is
        caught up with near its end. True when there is more to read."""
        following, size = state.get("logNext") or 0, state.get("logSize") or 0
        self.files.add_log(job["id"], state.get("log") or "")
        if size - following > 1024 * 1024:
            self.files.add_log(job["id"], "\n[Some of the output is left out here.]\n")
            following = size - 64 * 1024
        job["logAt"] = following
        return following < size

    def outcome(self, job, state):
        if state["status"] != "failed":
            return None
        if state.get("error"):
            return str(state["error"])[:2000]
        code = state.get("exitCode")
        return f"The program ended with exit code {code}. The end of its output says why." if code is not None else "The program ended without saying why."

    def measure(self, job, progress):
        """The program's progress, and the time left from how fast it went since the first reading."""
        if not isinstance(progress, dict) or type(progress.get("fraction")) not in (int, float):
            return
        now, fraction = time.time(), min(1, max(0, progress["fraction"]))
        job["progress"] = {"done": progress.get("done"), "total": progress.get("total"), "unit": progress.get("unit"), "fraction": fraction}
        pace = job.get("pace")
        if not pace or fraction < pace[1]:
            job["pace"] = [now, fraction]
            return
        gained, took = fraction - pace[1], now - pace[0]
        if gained > 0 and took >= 5:
            job["secondsLeft"] = round(took / gained * (1 - fraction))

    def due(self, job, rows):
        """The files among rows that are not here yet, or were written again, by path."""
        have = self.files.results(job["id"])
        return {r["path"]: r for r in rows if have.get(r["path"], {}).get("size") != r["size"] or have[r["path"]]["mtime"] != r["mtime"]}

    @staticmethod
    def whole(state):
        """The files a machine lists that are finished and whose names can travel."""
        return [r for r in state.get("results") or [] if r.get("final") and travels(r["path"])]

    async def fetch(self, job, state):
        """Bring the files that are new or were written again to the head. Returns the paths that stayed behind."""
        wanted, machine, tries, again = self.due(job, self.whole(state)), job["machine"], 0, False
        if not wanted:
            return []
        size = sum(r["size"] for r in wanted.values()) / 1024**3
        while await asyncio.to_thread(self.files.free_gib) < size + RESERVE_GIB:
            if job.get("stopping"):
                return list(wanted)
            job["reason"] = f"{self.label('head')} is short of disk, so the results wait on {self.label(machine)}. Free some space there."
            await asyncio.to_thread(self.make_space, size)
            await asyncio.sleep(5)
        def read(process):
            process.stdin.write((json.dumps({"paths": list(wanted)}) + "\n").encode())
            process.stdin.close()
            try:
                self.files.unpack(job["id"], process.stdout, wanted, lambda count: self.moved(job, count))
            except (OSError, EOFError, tarfile.TarError) as exc:
                process.stdout.close()  # The runner ends then, and its exit code says whether the way there was cut.
                return exc
        async def once():
            nonlocal wanted, tries, again
            if again:  # The program may have written on, or removed files, since they were listed.
                now = await self.state(job)
                if now.get("status") != "none":
                    wanted = self.due(job, [r for r in self.whole(now) if r["path"] in wanted])
            if not wanted or tries == FETCHES or job.get("stopping") and job["status"] == "running":
                return
            before, again = len(wanted), True
            try:
                code, cut = await self.stream(self.runner_argv(machine, registry.runner(self.s.FLEET.by_id[machine]), "send", job["id"]), read)
            except (OSError, subprocess.TimeoutExpired) as exc:
                code, cut = None, exc
            wanted = self.due(job, wanted.values())
            arrived = len(wanted) < before
            # A copy that was cut says nothing of the files, which are still there once the program has ended.
            tries = 0 if arrived else tries + (code not in (None, 255) or job["status"] == "running")
            if wanted:
                raise Unreachable(f"The copy from {self.label(machine)} was cut off{f' ({type(cut).__name__})' if cut else ''}.", heard=arrived)
        await self.patient(job, once)
        return list(wanted)

    async def bring_back(self, job):
        """What is left to fetch once the program has ended: the rest of its output and its files."""
        machine, outcome, behind = job["machine"], job["outcome"], []
        more = True
        while more:
            state = await self.patient(job, lambda: self.state(job))
            more = bool(state) and state.get("status") not in ("none", None) and self.add_log(job, state)
        if state and state.get("status") == "none" and not job.get("stopping"):
            words = f"{self.label(machine)} lost its notes about this job, so what was not copied back yet is gone."
            if job["kind"] == "blender" and outcome["status"] == "done":
                raise Moved(words, 30, started=True)
            outcome = {"status": "failed", "reason": f"{outcome['reason'] or ''} {words} Run it again.".strip()}
        if state and state.get("status") not in ("none", None):
            if state["status"] in ("done", "failed", "stopped"):
                job["there"] = False
            job["progress"] = self.copying(sum(r["size"] for r in self.due(job, self.whole(state)).values()))
            behind = [printable(p) for p in await self.fetch(job, state)]
            behind += [printable(r["path"]) for r in state.get("results") or [] if not travels(r["path"])] + (state.get("leftBehind") or [])
            count = max(len(behind), len(behind) - len(state.get("leftBehind") or []) + (state.get("leftBehindCount") or 0))
        reason = outcome["reason"]
        if behind:
            words = (f"{'One file' if count == 1 else f'{count} files'} could not be brought back from {self.label(machine)}: "
                     f"{', '.join(behind[:3])}{f' and {count - 3} more' if count > 3 else ''}.")
            self.files.add_log(job["id"], f"\n[{words}]\n")
            reason = f"{reason} {words}" if reason else words
        await self.end(job, "stopped" if job.get("stopping") and outcome["status"] != "done" else outcome["status"], reason)

    async def end(self, job, status, reason):
        lane = self.s.lane_of(job["machine"]) if job["machine"] in self.s.FLEET.by_id else None
        back, half = self.files.totals(job["id"]), job["status"] == "sending"
        if half:  # Half an upload is of no use to anybody.
            self.expected.pop(job["id"], None)
            job["kept"] = False
        job.pop("stopping", None)
        if lane:
            self.leave(job, job["machine"], bool(job.pop("there", False)))
        self.change(job, status=status, reason=reason, finishedAt=time.time(), secondsLeft=None, progress=job.pop("ran", None), back=back,
                    delivered=not back["count"] or not job["from"]["folder"])
        if half:  # Only now, so that nothing starts it while its files go.
            await asyncio.to_thread(self.files.drop_files, job["id"])
        if lane:
            self.free(job["machine"])
        self.s.DB.audit("deck.job-" + status, job["id"])
        async with self.s.RT.slots:
            self.s.RT.slots.notify_all()

    async def requeue(self, job, exc):
        machine = job["machine"]
        if job.get("stopping"):
            return await self.end(job, "stopped", None)
        attempt = job["attempt"] + 1 if exc.started else job["attempt"]
        if attempt > ATTEMPTS:
            return await self.end(job, "failed", f"{exc} It was started {ATTEMPTS} times, so the queue stopped trying.")
        self.leave(job, machine, bool(job.pop("there", False)))
        self.change(job, status="waiting", reason=str(exc), machine=None, slot=None, progress=None, secondsLeft=None, runningAt=None, attempt=attempt,
                    logAt=0, pace=None, excluded={**job.get("excluded", {}), machine: [time.time() + exc.wait, str(exc)]})
        self.free(machine)
        async with self.s.RT.slots:
            self.s.RT.slots.notify_all()

    def free(self, machine):
        """A job needs the machine no more: from now on count the waits of what comes after it."""
        self.freed[machine] = time.time()
        entry = self.displaced.get(self.s.lane_of(machine))
        if entry:
            entry.update(since=time.time(), next=0)
            entry.pop("asked", None)
            self.remember()

    # ---------- Afterwards ----------

    def put_back(self, facts):
        """Load the models that were unloaded for jobs again, and put the machines the queue woke back to sleep."""
        now, by_id = time.time(), {m["id"]: m for m in facts}
        waiting = [] if self.paused else self.waiting()
        def wanted(m):
            return any(placement.verdict(j, m)[0] != placement.NEVER for j in waiting if placement.slot(j) == "graphics")
        for lane, entry in list(self.displaced.items()):
            m = by_id.get(lane)
            if not m or not entry["models"]:
                self.displaced.pop(lane)
                self.remember()
            elif not self.holder(lane) and m["online"] and now >= entry.get("next", 0) and (
                    not wanted(m) or now - entry.get("since", 0) > RELOAD_AFTER and not m["busy"]["graphics"]):
                self.chore(f"load:{lane}", self.load_again(lane))
        for machine, since in list(self.woken.items()):
            m = by_id.get(machine)
            if m and (m["online"] or m["power"] == "waking" or self.active(machine)):
                self.gone.pop(machine, None)
            elif m and now - self.gone.setdefault(machine, now) < GONE_SECONDS:
                continue
            if not m or machine in self.gone or self.sat_down(machine):
                self.gone.pop(machine, None)
                self.woken.pop(machine)  # It never woke, it sleeps again, or somebody sat down at it: it is theirs.
                self.remember()
                continue
            last = max([since, self.freed.get(machine, 0), *(j["finishedAt"] or 0 for j in self.rows.values() if j["machine"] == machine)])
            # Windows' own desktop keeps a card a quarter busy; a game or an export keeps it much busier.
            quiet = (not self.active(machine) and machine not in self.left and machine not in self.displaced and not m["other"] and not m["answering"]
                     and not any(self.last_used(x) > max(since, self.returned.get(x, 0) + 5) for x in m["loaded"])  # Somebody uses that model.
                     and ((m["gpu"] or {}).get("utilization") or 0) < 50)
            if m["online"] and quiet and now - last > SLEEP_AFTER and self.stuck(m) is not None:
                self.chore(f"sleep:{machine}", self.back_to_sleep(machine))

    def sat_down(self, machine):
        """Whether somebody has used the keyboard or mouse of a machine since the queue woke it."""
        entry = self.looks.get(machine, {})
        return entry.get("idle") is not None and entry["at"] - entry["idle"] > self.woken[machine] + 90

    def stuck(self, m):
        """The waiting jobs that an awake machine can't take as it is, with why. None when it can take one now or soon."""
        verdicts = [(j, *placement.verdict(j, m)) for j in ([] if self.paused else self.waiting())]
        if any(kind not in (placement.NEVER, placement.BLOCKED) for _, kind, _ in verdicts):
            return None
        return [(j, words) for j, kind, words in verdicts if kind == placement.BLOCKED]

    async def back_to_sleep(self, machine):
        entry = self.looks.setdefault(machine, {"at": 0, "task": None})
        await self.look(machine)  # Nobody may have looked for a while, and somebody may sit there by now.
        stuck = self.stuck(next(m for m in await self.facts() if m["id"] == machine))
        if entry.get("problem") or self.sat_down(machine) or self.active(machine) or stuck is None:
            return
        await self.deck.sleep_machine(machine)
        self.woken.pop(machine, None)
        self.remember()
        until = time.time() + NOT_WOKEN_SECONDS
        for job, words in stuck:  # Awake for all this time, it could not take them.
            if job.get("excluded", {}).get(machine, [0])[0] < time.time() and job["status"] == "waiting":
                self.change(job, excluded={**job.get("excluded", {}), machine: [until, words]})

    def let_go(self, model):
        """The owner unloads a model ('' for all): it is not to come back by itself after a job."""
        for lane, entry in list(self.displaced.items()):
            if model in ("", *entry["models"]):
                entry["models"] = [m for m in entry["models"] if model and m != model]
                if not entry["models"]:
                    self.displaced.pop(lane)
                self.remember()

    async def load_again(self, lane):
        """Load the models a job displaced. A failed load leaves nothing loaded at all, so it is tried again for a while
        and the owner is told when it stays gone. A load that is not even begun, because another operation is running or
        the machine is not ready, proves nothing and uses up no try."""
        entry = self.displaced[lane]
        while entry["models"]:
            model, now = entry["models"][0], time.time()
            name = self.titles([model])[0]
            try:
                operation = await self.deck.start_control("load", {"model": model})
            except MemoryChoice as exc:
                if any(m["id"] not in entry.get("back", []) for m in exc.memory_choice["models"]):
                    self.s.DB.audit("deck.job-model-replaced", model)  # Somebody loaded another model there meanwhile: that one stays.
                    self.next_model(lane, entry, model)
                    continue
                problem, begun = f"{self.label(lane)} is short of memory.", False
            except Conflict as exc:
                problem, begun = str(exc), False
            else:
                while operation["status"] == "running":
                    await asyncio.sleep(0.5)
                if operation["status"] == "completed":
                    self.returned[model] = time.time()
                    entry["back"] = [*entry.get("back", []), model]
                if operation["status"] == "completed" or model not in entry["models"]:  # Or the owner unloaded it while it came back.
                    self.next_model(lane, entry, model)
                    continue
                problem, begun = operation.get("error") or "The load did not finish.", True
            tries = entry["tries"] = entry["tries"] + begun
            since = entry.setdefault("asked", now)
            entry.update(problem=problem, next=now + RELOAD_WAITS[min(max(0, tries - 1), len(RELOAD_WAITS) - 1)])
            if tries >= len(RELOAD_WAITS) or not begun and now - since > REFUSED_SECONDS:
                self.next_model(lane, entry, model)
                log.warning("%s was unloaded for a job and could not be loaded again: %s", name, problem)
                self.s.alert("jobs.model-gone", f"{name} was unloaded on {self.label(lane)} for a job and could not be loaded again.")
                continue
            self.remember()
            return

    def next_model(self, lane, entry, model):
        """Done with one displaced model, however it went."""
        entry["models"] = [m for m in entry["models"] if m != model]
        entry["tries"] = 0
        for key in ("asked", "problem"):
            entry.pop(key, None)
        if not entry["models"] and self.displaced.get(lane) is entry:
            self.displaced.pop(lane)
        self.remember()

    async def forget(self, job):
        self.rows.pop(job["id"], None)
        self.db.delete("jobs", job["id"])
        await asyncio.to_thread(self.files.drop, job["id"])

    def finished(self):
        return sorted((j for j in list(self.rows.values()) if j["status"] not in OPEN), key=lambda j: j["finishedAt"] or 0)

    def make_space(self, size):
        """Drop the oldest collected files here until size more GB fit."""
        for job in self.finished():
            if self.files.free_gib() >= size + RESERVE_GIB:
                return
            if job["kept"] and job["delivered"]:
                self.files.drop_files(job["id"])
                self.change(job, kept=False)

    async def prune(self):
        now, done = time.time(), self.finished()
        for place, job in enumerate(done, start=1 - len(done)):
            age = now - (job["finishedAt"] or 0)
            if job["kept"] and age > (FILES_SECONDS if job["delivered"] else UNCOLLECTED_SECONDS):
                await asyncio.to_thread(self.files.drop_files, job["id"])
                self.change(job, kept=False)
            if place <= -KEPT and (job["delivered"] or not job["kept"]):  # What nobody collected yet stays for its days.
                await self.forget(job)

    def close(self):
        """Every task to cancel when the server stops. The machines work on; the next start follows them again."""
        tasks = [self.pass_task, *self.tasks.values(), *self.chores.values()]
        self.pool.shutdown(wait=False)
        return [t for t in tasks if t and not t.done()]
