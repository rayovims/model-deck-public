"""Owner-only ComfyUI discovery, service controls and durable generation jobs.

Only registry hosts are probed. Service argv and API-format workflows are trusted
installation configuration, never supplied by a client. No raw ComfyUI proxy is
exposed. Output references come exclusively from a submitted job's history.
"""
import asyncio
import base64
import json
import copy
import re
import secrets
import time

import httpx
from fastapi.responses import JSONResponse, Response

from .comfy_models import catalog, choices, ltx_graph
from .images import validate_images
from .store import Conflict
from .studio import StudioError
import uuid
import shlex
from pathlib import Path

ID = r"[a-z0-9][a-z0-9-]{1,63}"
FIELDS = {"prompt", "negative", "seed", "width", "height", "steps"}
ACTIVE = {"submitting", "queued", "running", "unknown"}


def settings(value, fleet):
    from .config import ConfigError, url
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 32:
        raise ConfigError("comfy must be a list of at most 32 instances.")
    result = []
    for row in value:
        if not isinstance(row, dict) or set(row) - {"id", "machine", "name", "url", "start", "stop", "workflows", "models", "storage"}:
            raise ConfigError("Each comfy instance takes id, machine, name, url, start, stop workflows, models and storage.")
        if not isinstance(row.get("id"), str) or not re.fullmatch(ID, row["id"]) or any(r["id"] == row["id"] for r in result):
            raise ConfigError("ComfyUI instance ids must be unique lowercase letters, digits and hyphens (2–64 characters).")
        machine = fleet.by_id.get(row["machine"]) if isinstance(row.get("machine"), str) else None
        if not machine or machine["kind"] == "mac-studio":
            raise ConfigError("comfy.machine must name a machine in the registry with an NVIDIA GPU.")
        if not isinstance(row.get("name"), str) or not 1 <= len(row["name"].strip()) <= 80:
            raise ConfigError("comfy.name must contain 1–80 characters.")
        parsed = {**row, "url": url(row.get("url"), "comfy.url")}
        for key in ("start", "stop", "storage"):
            argv = row.get(key)
            if argv is not None and (not isinstance(argv, list) or not 1 <= len(argv) <= 32 or
                                     not all(isinstance(v, str) and 0 < len(v) <= 4096 and "\0" not in v for v in argv)):
                raise ConfigError(f"comfy.{key} must be an argv array executed on the head, or omitted.")
        models = row.get("models", [])
        if not isinstance(models, list) or len(models) > 100 or any(
            not isinstance(m, dict) or set(m) != {"checkpoint", "family"} or
            not isinstance(m["checkpoint"], str) or not 1 <= len(m["checkpoint"]) <= 512 or
            m["family"] not in ("sd", "ltx2") for m in models
        ):
            raise ConfigError("comfy.models takes checkpoint and family (sd or ltx2) entries.")
        workflows = row.get("workflows", [])
        if not isinstance(workflows, list) or len(workflows) > 32:
            raise ConfigError("comfy.workflows must be a list of at most 32 API-format templates.")
        seen = set()
        for workflow in workflows:
            if not isinstance(workflow, dict) or set(workflow) != {"id", "name", "graph", "inputs"}:
                raise ConfigError("Each workflow takes id, name, graph and inputs.")
            if not isinstance(workflow["id"], str) or not re.fullmatch(ID, workflow["id"]) or workflow["id"] in seen or workflow["id"] == "checkpoint":
                raise ConfigError("Workflow ids must be unique; checkpoint is reserved.")
            seen.add(workflow["id"])
            if not isinstance(workflow["name"], str) or not 1 <= len(workflow["name"]) <= 80:
                raise ConfigError("Workflow names must contain 1–80 characters.")
            graph, inputs = workflow["graph"], workflow["inputs"]
            if not isinstance(graph, dict) or not 1 <= len(graph) <= 500 or not all(
                isinstance(n, dict) and isinstance(n.get("class_type"), str) and isinstance(n.get("inputs"), dict) for n in graph.values()):
                raise ConfigError("Workflow graph must be a ComfyUI API-format graph.")
            if not isinstance(inputs, dict) or "prompt" not in inputs or set(inputs) - FIELDS:
                raise ConfigError("Workflow inputs must map prompt and optional negative, seed, width, height, steps.")
            for binding in inputs.values():
                if not isinstance(binding, list) or len(binding) != 2 or not all(isinstance(x, str) for x in binding) or binding[0] not in graph or binding[1] not in graph[binding[0]]["inputs"]:
                    raise ConfigError("Each workflow input must be [node id, input name] in its graph.")
        parsed["workflows"] = workflows
        result.append(parsed)
    return result


def checkpoint_graph(values, checkpoint):
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}
    return {
        "1": node("CheckpointLoaderSimple", ckpt_name=checkpoint),
        "2": node("CLIPTextEncode", text=values["prompt"], clip=["1", 1]),
        "3": node("CLIPTextEncode", text=values["negative"], clip=["1", 1]),
        "4": node("EmptyLatentImage", width=values["width"], height=values["height"], batch_size=1),
        "5": node("KSampler", seed=values["seed"], steps=values["steps"], cfg=7.0, sampler_name="euler",
                  scheduler="normal", denoise=1.0, model=["1", 0], positive=["2", 0], negative=["3", 0], latent_image=["4", 0]),
        "6": node("VAEDecode", samples=["5", 0], vae=["1", 2]),
        "7": node("SaveImage", images=["6", 0], filename_prefix="ModelDeck"),
    }


def parameters(data):
    if set(data) - (FIELDS | {"instance", "workflow", "checkpoint", "model", "frames", "image"}):
        raise Conflict("Unknown image setting. Refresh the image form and try again.")
    result = {"negative": "", "width": 1024, "height": 1024, "steps": 20, "seed": secrets.randbelow(2**32), "frames": 73, **data}
    for key in ("prompt", "negative"):
        if not isinstance(result.get(key), str) or len(result[key]) > 8000 or key == "prompt" and not result[key].strip():
            raise Conflict("Enter an image prompt of 1–8000 characters; the negative prompt can be empty.")
    for key, low, high in (("width", 256, 2048), ("height", 256, 2048), ("steps", 1, 100), ("seed", 0, 2**32-1)):
        if type(result[key]) is not int or not low <= result[key] <= high or key in ("width", "height") and result[key] % 64:
            raise Conflict("Use dimensions from 256–2048 in multiples of 64, 1–100 steps and a seed from 0–4294967295.")
    if type(result["frames"]) is not int or not 9 <= result["frames"] <= 121 or (result["frames"] - 1) % 8:
        raise Conflict("Choose a video length of 9–121 frames in groups of eight plus one.")
    if data.get("image") is not None:
        validate_images([data["image"]])
    return result


class Comfy:
    def __init__(self, deck, configured):
        self.deck, self.s = deck, deck.s
        self.instances = {r["id"]: r for r in configured}
        # Probe only two conventional ports on known GPU machines, never a subnet.
        configured_machines = {r["machine"] for r in configured}
        for machine in self.s.FLEET.machines:
            if machine["kind"] == "mac-studio" or machine["id"] in configured_machines:
                continue
            host = "127.0.0.1" if machine["role"] == "head" else machine["ssh"].split("@", 1)[1]
            for port in (8188, 8189):
                ident = f"{machine['id']}-{port}"
                self.instances[ident] = {"id": ident, "machine": machine["id"], "name": f"ComfyUI port {port}", "url": f"http://{host}:{port}", "workflows": []}
        self.rows = {}
        self.lock = asyncio.Lock()
        self.task = None
        self.asking = {}  # The probes a request did not wait for, by instance.
        self.due = 0
        self.configured = {r["id"] for r in configured}
        self.last_busy = set()
        self.jobs_open = True  # Whether the last index found a job still running; until the first, assume one may be.
        self.model_info = {}
        self.storage_rows = {}

    def lane(self, instance):
        machine = self.s.FLEET.by_id[instance["machine"]]
        return machine["id"] if machine["role"] == "standalone" else "head"

    async def prepare_memory(self, instance):
        """Refuse shared inference memory; never unload a model implicitly.

        Call while holding the lane's admission marker. A missing or malformed
        runtime answer is not proof that the lane is empty. This checks managed
        inference residency, not the unknown memory cost of an arbitrary graph.
        """
        lane = self.lane(instance)
        base = self.s.LLAMA if lane == "head" else self.s.FLEET.by_id[lane].get("swapUrl")
        if not base:
            raise Conflict("This machine has no model runtime configured. Check its configuration before starting ComfyUI.")
        probes = [(base, "/running", "running")]
        if lane == "head" and self.s.OLLAMA:
            probes.append((self.s.OLLAMA, "/api/ps", "models"))
        try:
            async with asyncio.timeout(10):
                answers = await asyncio.gather(*(self.s.fetch_json(base, path) for base, path, _ in probes))
            occupied = False
            for (_, _, key), answer in zip(probes, answers):
                if not isinstance(answer, dict) or not isinstance(answer.get(key), list):
                    raise ValueError("Incomplete model residency response")
                occupied |= bool(answer[key])
        except (httpx.HTTPError, ValueError, TypeError, TimeoutError):
            raise Conflict("Could not confirm that this machine's model memory is free. Check its model runtimes, then retry. No models were unloaded.") from None
        if occupied:
            raise Conflict("Models are still loaded on this ComfyUI machine. Unload them explicitly in Model Deck before starting or submitting a job. No models were unloaded.")


    async def call(self, instance, method, path, body=None, params=None):
        try:
            reply = await self.s.RT.http.request(method, instance["url"] + path, json=body, params=params, timeout=3,
                                                 follow_redirects=False)
            if method == "POST" and path == "/prompt" and reply.status_code == 400:
                raise StudioError("ComfyUI rejected the generation pipeline. Check that the selected checkpoint matches its recipe and that all required nodes are installed.", 422, "comfy_rejected")
            if reply.status_code != 200:
                raise ValueError()
            value = reply.json() if reply.content else {}
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (httpx.HTTPError, ValueError):
            raise StudioError("ComfyUI did not answer or rejected the request. Check the instance and its workflow, then refresh before retrying.", 503, "comfy_unavailable") from None

    async def probe(self, instance, nodes=True):
        """One instance's queue and devices. Its node catalog (/object_info, 1.6 MB) is read again once a minute;
        without nodes, as on the admission path, only an instance never read before fetches it."""
        row = {k: instance[k] for k in ("id", "machine", "name")}
        row.update(online=False, running=None, queued=None, canStart=bool(instance.get("start")), canStop=bool(instance.get("stop")),
                   problem=None, devices=[], checkpoints=[], models=[], workflows=[{"id": w["id"], "name": w["name"], "fields": list(w["inputs"])} for w in instance["workflows"]])
        try:
            stats, queue = await asyncio.gather(self.call(instance, "GET", "/system_stats"), self.call(instance, "GET", "/queue"))
            if not isinstance(stats.get("system"), dict) or not isinstance(queue.get("queue_running"), list) or not isinstance(queue.get("queue_pending"), list):
                raise StudioError("This endpoint did not report a ComfyUI queue.", 503, "comfy_unavailable")
            row.update(online=True, running=len(queue["queue_running"]), queued=len(queue["queue_pending"]))
            for device in (stats.get("devices") if isinstance(stats.get("devices"), list) else []):
                if not isinstance(device, dict):
                    continue
                reading = {"name": str(device.get("name", "GPU"))[:160]}
                for key in ("vram_total", "vram_free", "torch_vram_total", "torch_vram_free"):
                    value = device.get(key)
                    if type(value) in (int, float) and 0 <= value <= 2**60:
                        reading[key] = value
                # CPU/MPS report total system RAM here, not process reservations.
                if device.get("type") not in ("cuda", "xpu", "npu", "mlu"):
                    reading.pop("torch_vram_total", None)
                    reading.pop("torch_vram_free", None)
                row["devices"].append(reading)
            try:
                cached = self.model_info.get(instance["id"])
                if not cached or nodes and time.time() - cached[0] > 60:
                    info = await self.call(instance, "GET", "/object_info")
                    self.model_info[instance["id"]] = (time.time(), info)
                else:
                    info = cached[1]
                row["checkpoints"] = choices(info, "CheckpointLoaderSimple", "ckpt_name")[:1000]
                row["models"] = catalog(info, instance.get("models", []))
            except (StudioError, KeyError, IndexError, TypeError):
                pass
            if row["checkpoints"]:
                row["workflows"].insert(0, {"id": "checkpoint", "name": "Standard checkpoint (SD / SDXL)", "fields": sorted(FIELDS)})
        except StudioError as exc:
            row["problem"] = str(exc) + " An unreachable endpoint may be stopped or offline."
        if row["online"]:
            if row["running"] or row["queued"]:
                self.last_busy.add(instance["id"])
            else:
                self.last_busy.discard(instance["id"])
        self.rows[instance["id"]] = row
        return row

    def jobs(self):
        return [self.s.unseal(row["sealed"]) for row in self.deck.db.all("image_jobs", limit=200)]

    def save(self, job):
        self.deck.db.put("image_jobs", job["id"], {"sealed": self.s.seal(job)})

    async def update(self, job):
        instance = self.instances.get(job["instance"])
        if not instance or job["status"] not in ACTIVE:
            return job
        try:
            history = (await self.call(instance, "GET", "/history/" + job["promptId"])).get(job["promptId"])
            if history:
                status = history.get("status", {})
                if status.get("status_str") == "error":
                    job.update(status="failed", error="ComfyUI could not complete this workflow. Check its model and node requirements before generating again.")
                elif status.get("completed"):
                    outputs = [image for output in history.get("outputs", {}).values() if isinstance(output, dict)
                               for image in output.get("images", []) if self.valid_image(image)]
                    job.update(status="completed" if outputs else "failed", outputs=outputs[:32],
                               error=None if outputs else "The workflow completed without saved media. Check the model and output node.")
            else:
                queue = await self.call(instance, "GET", "/queue")
                running = [r[1] for r in queue.get("queue_running", []) if isinstance(r, list) and len(r) > 1]
                pending = [r[1] for r in queue.get("queue_pending", []) if isinstance(r, list) and len(r) > 1]
                job["status"] = "running" if job["promptId"] in running else "queued" if job["promptId"] in pending else "unknown"
                job["error"] = "The job is absent from ComfyUI's queue and history. It may have been cleared or the instance restarted." if job["status"] == "unknown" else None
        except StudioError:
            job["error"] = "The instance is unreachable. Reconnect to check whether generation finished; do not resubmit automatically."
        self.save(job)
        return job

    @staticmethod
    def valid_image(image):
        if not isinstance(image, dict) or image.get("type") != "output":
            return False
        name, folder = image.get("filename"), image.get("subfolder", "")
        return (isinstance(name, str) and bool(name) and len(name) <= 255 and not any(c in name for c in ("/", "\\", "\0", ":"))
                and name not in (".", "..") and isinstance(folder, str) and len(folder) <= 512 and "\\" not in folder
                and "\0" not in folder and ":" not in folder and not folder.startswith("/") and all(p not in (".", "..") for p in folder.split("/")))

    def public_job(self, job):
        return {k: v for k, v in job.items() if k not in ("outputs", "promptId")} | {
            "images": [f"images/jobs/{job['id']}/files/{n}" for n, output in enumerate(job.get("outputs", [])) if not output["filename"].lower().endswith(".mp4")],
            "media": [{"path": f"images/jobs/{job['id']}/files/{n}", "kind": "video" if output["filename"].lower().endswith(".mp4") else "image"}
                      for n, output in enumerate(job.get("outputs", []))]}

    async def index(self):
        async with self.lock:
            rows = await asyncio.gather(*(self.probe(i) for i in self.instances.values()))
            jobs = await asyncio.gather(*(self.update(j) for j in self.jobs()))
            # An unknown job answered as absent from ComfyUI's queue and history; it is checked again only while watched.
            self.jobs_open = any(j["status"] in ACTIVE - {"unknown"} for j in jobs)
            await asyncio.gather(*(self.storage(i) for i in self.instances.values() if i.get("storage")))
            return {"instances": rows, "jobs": [self.public_job(j) for j in jobs], "storage": list(self.storage_rows.values())}

    async def storage(self, instance):
        cached = self.storage_rows.get(instance["id"])
        if cached and time.time() - cached["checkedAt"] < 120:
            return
        row = {"id": instance["id"], "machine": instance["machine"], "name": instance["name"],
               "checkedAt": time.time(), "groups": [], "problem": None}
        try:
            data = json.loads(await self.deck.command(*instance["storage"], timeout=20))
            groups = data["groups"]
            if not isinstance(groups, list) or len(groups) > 16 or any(
                not isinstance(g, dict) or not isinstance(g.get("name"), str) or len(g["name"]) > 80 or
                type(g.get("bytes")) is not int or not 0 <= g["bytes"] <= 2**60 or
                type(g.get("files")) is not int or g["files"] < 0 for g in groups
            ):
                raise ValueError()
            row["groups"] = [{k: g[k] for k in ("name", "bytes", "files")} for g in groups]
            if not data.get("complete"):
                row["problem"] = "Some folders could not be measured. These disk readings are partial."
        except (ValueError, KeyError, TypeError, OSError, TimeoutError, Conflict):
            row["problem"] = "Disk usage could not be read. Check the configured storage helper and refresh."
        self.storage_rows[instance["id"]] = row

    async def upload(self, instance, image):
        mime, encoded = image["dataUrl"].split(";base64,", 1)
        extension = {"data:image/png": "png", "data:image/jpeg": "jpg", "data:image/webp": "webp"}[mime]
        filename = "ModelDeck-input-" + secrets.token_hex(16) + "." + extension
        try:
            reply = await self.s.RT.http.post(instance["url"] + "/upload/image",
                files={"image": (filename, base64.b64decode(encoded), mime[5:])},
                data={"type": "input", "overwrite": "false"}, timeout=15, follow_redirects=False)
            value = reply.json()
            if reply.status_code != 200 or not isinstance(value, dict) or value.get("name") != filename or value.get("subfolder", ""):
                raise ValueError()
            return filename
        except (httpx.HTTPError, ValueError):
            raise StudioError("The starting image could not be uploaded. Check ComfyUI and try again.", 503, "comfy_upload") from None

    def current(self):
        if not (self.configured or self.rows) or time.time() < self.due or self.task and not self.task.done():
            return
        self.due = time.time() + 5
        self.task = asyncio.create_task(self.index())

    def busy(self, lane):
        return any(ident in self.instances and lane in ("", self.lane(self.instances[ident])) for ident in self.last_busy)

    def working(self):
        """Whether ComfyUI last reported work or a job here has not finished; the index keeps reconciling those even
        while nobody watches."""
        return bool(self.last_busy) or self.jobs_open

    def hold(self, lanes):
        for lane in lanes:
            if self.busy(lane["id"]):
                lane.update(held=True, operation="image-generation")

    def activity(self, machine, reading):
        """Each instance's queue and the memory it holds. ComfyUI's PyTorch figure misses the weights its dynamic VRAM
        loader stages, so a Spark names what its GPU process listening on the instance's port holds. Windows reports no
        per-process figure, so a PC names its card's use by every program."""
        lines = []
        held = reading.get("gpuMemoryMiBByPort")
        held = held if isinstance(held, dict) else {}
        discrete = self.s.FLEET.by_id[machine]["kind"] == "windows-pc"
        for row in self.rows.values():
            if row["machine"] != machine:
                continue
            if not row["online"]:
                if row["id"] in self.last_busy:
                    lines.append(f"{row['name']}: unreachable; last reported active work")
                continue
            lines.append(f"{row['name']}: {row['running']} running, {row['queued']} queued")
            mib = held.get(str(httpx.URL(self.instances[row["id"]]["url"]).port))
            if type(mib) is int:
                lines.append(f"{row['name']}: {mib / 1024:.1f} GiB held by ComfyUI")
            elif discrete:
                for device in row["devices"]:
                    # probe keeps the PyTorch fields only for GPU devices; a CPU device's totals are system RAM.
                    if {"torch_vram_total", "vram_total", "vram_free"} <= device.keys():
                        used, total = (device["vram_total"] - device["vram_free"]) / 1024**3, device["vram_total"] / 1024**3
                        lines.append(f"{row['name']}: {used:.1f} of {total:.1f} GiB in use on {device['name']}")
        for disk in self.storage_rows.values():
            if disk["machine"] == machine:
                for group in disk["groups"]:
                    lines.append(f"{group['name']}: {group['bytes'] / 1024**3:.1f} GiB on disk")
                if disk["problem"]:
                    lines.append(disk["problem"])
        return lines

    def controls(self, machine):
        """The machine's reachable instances, which the Machines view offers to unload."""
        return [{k: row[k] for k in ("id", "name", "running", "queued")} for row in self.rows.values() if row["machine"] == machine and row["online"]]

    async def refuse(self, lane, reject=True, loaded=False):
        """loaded: a request to a model already in memory. It does not wait for an instance that gave no answer last time, which
        is asked beside it: a Windows PC drops what is sent to a closed port, and then a probe takes its whole 3 seconds."""
        relevant = [i for i in self.instances.values() if lane in ("", self.lane(i)) and (i["id"] in self.rows or i["id"] in self.configured)]
        silent = [i["id"] for i in relevant if loaded and not self.rows.get(i["id"], {}).get("online")]
        for ident in set(silent) - set(self.asking):
            self.asking[ident] = asyncio.create_task(self.probe(self.instances[ident], nodes=False))
            self.asking[ident].add_done_callback(lambda _, ident=ident: self.asking.pop(ident))
        await asyncio.gather(*(self.probe(i, nodes=False) for i in relevant if i["id"] not in silent))
        if reject and self.busy(lane):
            raise Conflict("ComfyUI has running or queued work on this machine. Wait for it to finish before changing models.")

    async def submit(self, data):
        values = parameters(data)
        instance = self.instances.get(data["instance"]) if isinstance(data.get("instance"), str) else None
        if not instance:
            raise Conflict("Choose a discovered ComfyUI instance.")
        async with self.lock:
            self.s.DB.assert_operator()
            row = await self.probe(instance)
            if not row["online"]:
                raise Conflict("ComfyUI is unreachable. Start it and refresh before generating.")
            workflow = data.get("workflow")
            selected = None
            if "model" in data:
                selected = next((m for m in row["models"] if m["id"] == data["model"]), None)
                if not selected:
                    raise Conflict("Choose a supported model installed on this instance, then refresh.")
                workflow = selected["family"]
                if values.get("image") and not selected["acceptsImage"]:
                    raise Conflict("This model does not accept a starting image.")
                if workflow == "ltx2" and max(values["width"], values["height"]) > 1024:
                    raise Conflict("Use video dimensions up to 1024 pixels.")
                graph = ltx_graph(values, selected) if workflow == "ltx2" else checkpoint_graph(values, selected["checkpoint"])
            elif workflow == "checkpoint":
                if data.get("checkpoint") not in row["checkpoints"]:
                    raise Conflict("Choose a checkpoint installed on this instance.")
                graph = checkpoint_graph(values, data["checkpoint"])
            else:
                template = next((w for w in instance["workflows"] if w["id"] == workflow), None)
                if not template:
                    raise Conflict("Choose a supported model for this instance.")
                graph = copy.deepcopy(template["graph"])
                for field, (node, key) in template["inputs"].items():
                    graph[node]["inputs"][key] = values[field]
            if values.get("image") and (not selected or not selected["acceptsImage"]):
                raise Conflict("Choose a video model that accepts a starting image.")
            lane = self.lane(instance)
            async with self.s.RT.slots:
                if self.s.lane_entries(lane):
                    raise Conflict("This machine is serving a request or changing a model. Wait for it to finish before generating an image.")
                if self.deck.studio:
                    self.deck.studio.refuse(lane)
                self.deck.jobs.refuse(lane)
                ident = secrets.token_hex(12)
                # The marker closes admission while the remote queue accepts the prompt.
                self.s.RT.requests[ident] = {"machine": lane, "model": "", "deckControl": True, "cold": False, "task": asyncio.current_task(), "deadline": time.time()+600}
            job = {"id": ident, "instance": instance["id"], "machine": instance["machine"], "prompt": values["prompt"], "seed": values["seed"],
                   "workflow": workflow, "kind": selected["kind"] if selected else "image", "model": selected["name"] if selected else data.get("checkpoint", workflow), "createdAt": time.time(), "status": "submitting", "outputs": [], "error": None}
            # Persist before submission. If the response is lost, never silently resubmit.
            job["promptId"] = str(uuid.uuid4())
            submitted = False
            try:
                await self.prepare_memory(instance)
                if values.get("image"):
                    filename = await self.upload(instance, values["image"])
                    graph = ltx_graph(values, selected, filename)
                self.save(job)
                self.last_busy.add(instance["id"])
                submitted = True
                reply = await self.call(instance, "POST", "/prompt", {"prompt": graph, "prompt_id": job["promptId"], "client_id": "model-deck-" + ident})
                returned = reply.get("prompt_id")
                if not isinstance(returned, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,64}", returned):
                    raise StudioError("ComfyUI did not acknowledge the generation job. Refresh before trying again.", 503, "comfy_unavailable")
                job.update(promptId=returned, status="queued")
                self.last_busy.add(instance["id"])
            except BaseException as exc:
                if not submitted or isinstance(exc, StudioError) and exc.code == "comfy_rejected":
                    job.update(status="failed", error=str(exc))
                    if not (row["running"] or row["queued"]):
                        self.last_busy.discard(instance["id"])
                else:
                    job.update(status="unknown", error="Submission was interrupted. Refresh to reconcile the queue before generating again.")
                raise
            finally:
                try:
                    self.save(job)
                finally:
                    async with self.s.RT.slots:
                        self.s.RT.requests.pop(ident, None)
                        self.s.RT.slots.notify_all()
            return self.public_job(job)

    async def control(self, ident, action):
        instance = self.instances.get(ident)
        if not instance or action != "free" and not instance.get(action):
            raise Conflict("This instance has no service command configured. Add its start and stop argv in the server's comfy configuration.")
        async with self.lock:
            self.s.DB.assert_operator()
            lane = self.lane(instance)
            row = await self.probe(instance)
            if action == "free":
                # Releasing ComfyUI's cached models never touches a model runtime, so the machine's requests carry on.
                if self.deck.studio:
                    self.deck.studio.refuse(lane)
                if not row["online"] or row["running"] or row["queued"]:
                    raise Conflict("ComfyUI must be reachable and its queue empty before unloading its models.")
                await self.call(instance, "POST", "/free", {"unload_models": True, "free_memory": True})
                self.s.DB.audit("deck.comfy-free", ident)
                return await self.probe(instance)
            async with self.s.RT.slots:
                if self.s.lane_entries(lane):
                    raise Conflict("This machine is busy. Wait for its requests and operations to finish.")
                if self.deck.studio:
                    self.deck.studio.refuse(lane)
                self.deck.jobs.refuse(lane)
                if action == "stop" and (not row["online"] or row["running"] or row["queued"]):
                    raise Conflict("ComfyUI must be reachable and its queue empty before stopping the instance.")
                if action == "start" and row["online"]:
                    return row
                marker = secrets.token_hex(12)
                self.s.RT.requests[marker] = {"machine": lane, "model": "", "deckControl": True, "cold": False, "task": asyncio.current_task(), "deadline": time.time()+(600 if action == "start" else 30)}
            try:
                if action == "start":
                    await self.prepare_memory(instance)
                await self.deck.command(*instance[action], timeout=20)
                self.s.DB.audit("deck.comfy-" + action, ident)
            finally:
                async with self.s.RT.slots:
                    self.s.RT.requests.pop(marker, None)
                    self.s.RT.slots.notify_all()
            return await self.probe(instance)

    async def submit_external(self, ident, data):
        """Trusted owner integrations submit their graph through fleet admission.

        This route is deliberately absent from both clients' proxy allowlists.
        The integration remains responsible for its own durable job journal.
        """
        instance = self.instances.get(ident)
        graph = data.get("prompt")
        if not instance or set(data) - {"prompt", "prompt_id", "client_id"}:
            raise Conflict("Choose a configured ComfyUI instance and send a prompt graph.")
        if not isinstance(graph, dict) or not 1 <= len(graph) <= 500 or not all(
            isinstance(n, dict) and isinstance(n.get("class_type"), str) and isinstance(n.get("inputs"), dict)
            for n in graph.values()
        ):
            raise Conflict("Send a ComfyUI API graph containing 1–500 nodes.")
        for field in ("prompt_id", "client_id"):
            if not isinstance(data.get(field), str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,64}", data[field]):
                raise Conflict("Send stable prompt_id and client_id identifiers; never retry an uncertain submission.")
        async with self.lock:
            self.s.DB.assert_operator()
            row = await self.probe(instance)
            if not row["online"]:
                raise Conflict("Start ComfyUI through Model Deck before submitting a workflow.")
            lane = self.lane(instance)
            async with self.s.RT.slots:
                if self.s.lane_entries(lane):
                    raise Conflict("This machine is serving a request or changing a model. Wait before submitting the workflow.")
                if self.deck.studio:
                    self.deck.studio.refuse(lane)
                self.deck.jobs.refuse(lane)
                marker = secrets.token_hex(12)
                self.s.RT.requests[marker] = {"machine": lane, "model": "", "deckControl": True, "cold": False,
                                           "task": asyncio.current_task(), "deadline": time.time()+600}
            try:
                await self.prepare_memory(instance)
                self.last_busy.add(ident)
                reply = await self.call(instance, "POST", "/prompt", data)
                if not isinstance(reply.get("prompt_id"), str):
                    raise StudioError("ComfyUI did not acknowledge this job. Reconcile its queue before retrying.", 503, "comfy_unavailable")
                self.s.DB.audit("deck.comfy-external-submit", ident)
                return reply
            except StudioError as exc:
                if exc.code == "comfy_rejected" and not (row["running"] or row["queued"]):
                    self.last_busy.discard(ident)
                raise
            finally:
                async with self.s.RT.slots:
                    self.s.RT.requests.pop(marker, None)
                    self.s.RT.slots.notify_all()

    async def media(self, ident, index, byte_range=None):
        stored = self.deck.db.get("image_jobs", ident)
        job = self.s.unseal(stored["sealed"]) if stored else None
        if not job or index >= len(job.get("outputs", [])) or job["instance"] not in self.instances:
            raise StudioError("This generated media is no longer available. Refresh Create.", 404, "not_found")
        image = job["outputs"][index]
        if not self.valid_image(image):
            raise StudioError("Invalid generated media reference.", 404, "not_found")
        instance = self.instances[job["instance"]]
        if byte_range and not re.fullmatch(r"bytes=\d*-\d*", byte_range):
            raise StudioError("Use one valid byte range.", 416, "invalid_range")
        try:
            async with self.s.RT.http.stream("GET", instance["url"] + "/view", params={k: image[k] for k in ("filename", "subfolder", "type") if k in image},
                                             headers={"Range": byte_range} if byte_range else {}, timeout=30, follow_redirects=False) as reply:
                kind = reply.headers.get("content-type", "").split(";")[0]
                if reply.status_code == 416:
                    return Response(status_code=416, headers={"Content-Range": reply.headers.get("content-range", "bytes */0"), "Cache-Control": "private, no-store"})
                if reply.status_code not in (200, 206) or kind not in ("image/png", "image/jpeg", "image/webp", "video/mp4"):
                    raise ValueError()
                if kind == "video/mp4" and not image["filename"].lower().endswith(".mp4"):
                    raise ValueError()
                chunks, size = [], 0
                async for chunk in reply.aiter_bytes():
                    size += len(chunk)
                    if size > (256 if kind == "video/mp4" else 32) * 1024 * 1024:
                        raise ValueError()
                    chunks.append(chunk)
                headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
                for key in ("content-range", "accept-ranges"):
                    if key in reply.headers:
                        headers[key] = reply.headers[key]
                return Response(b"".join(chunks), status_code=reply.status_code, media_type=kind, headers=headers)
        except (httpx.HTTPError, ValueError):
            raise StudioError("ComfyUI could not send this media. Check that the output still exists and refresh.", 503, "comfy_unavailable") from None

    async def route(self, request, method, path, data):
        try:
            if method == "GET" and path == "images":
                answer = await self.index()
            elif method == "POST" and path == "images/jobs":
                answer = await self.submit(data)
            elif method == "POST" and (match := re.fullmatch(rf"images/instances/({ID})/submit", path)):
                answer = await self.submit_external(match[1], data)
            elif method == "POST" and (match := re.fullmatch(rf"images/instances/({ID})/(start|stop|free)", path)):
                answer = await self.control(match[1], match[2])
            elif method == "GET" and (match := re.fullmatch(r"images/jobs/([a-f0-9]{24})/files/(\d{1,2})", path)):
                return await self.media(match[1], int(match[2]), request.headers.get("range"))
            else:
                raise StudioError("Image operation not found.", 404, "not_found")
            return JSONResponse(answer, headers={"Cache-Control": "no-store"})
        except StudioError as exc:
            return exc.response()
