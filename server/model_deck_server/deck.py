"""Model Deck's owner services: the Hugging Face hub, downloads, profiles, chats and the state the clients read.

Only the server's admission lanes let work reach a machine.
"""
import asyncio
import contextlib
import base64
import binascii
import hashlib
import json
import math
import re
import secrets
import shlex
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from fastapi.responses import JSONResponse
from .state import DeckStore, Trace, number
from .insights import runtime_metrics
from .prefill import CacheScale, PrefillProgress
from helpers import HELPERS
from helpers.deck_transfer import COMMIT, REPO, RESERVE, inside, safe_name
from .runtime import RuntimeControls
from .power import PowerControl
from . import fleet as registry
from .config import ENGINES
from .tuning import RuntimeTuning
from .chat import ChatService
from .settings import ModelSettings
from .store import Conflict
from .tasks import OwnedTask, run_program
from .web import WebTools
from .storage import ModelStorage
from .usage import UsageLedger
from . import comfy, fleetview, jobs, names, orchestration, studio, voice

HUB = "https://huggingface.co"
DISK_SECONDS = 60  # Free space changes slowly; a download or a deletion here reads the disks again sooner.
WATCH_SECONDS = 30  # Owner clients read the state every few seconds while open; none for this long means nobody watches.
SUFFIXES = (".safetensors", ".json", ".model", ".txt", ".tiktoken", ".jinja", ".jinja2", ".vocab", ".merges")
TERMINAL = ("completed", "failed", "cancelled", "paused")
STREAMS_PROGRESS = ("llama.cpp", "ninfer", "mlx")  # Their streams carry prompt progress, so nothing is read beside them.
READINGS = ("online", "memoryTotalGiB", "memoryAvailableGiB", "gpuUtilization", "temperature", "powerWatts", "fabricMbps",
            "systemMemoryTotalGiB", "systemMemoryAvailableGiB", "gpuMemoryTotalGiB", "gpuMemoryUsedGiB", "gpus")


def repository_id(value):
    if not isinstance(value, str):
        raise Conflict("Enter a Hugging Face repository.")
    value = value.strip()
    if value.startswith("https://"):
        try:
            parsed = urlsplit(value)
            if parsed.hostname != "huggingface.co" or parsed.port not in (None, 443) or parsed.username or parsed.password:
                raise ValueError()
            value = "/".join(parsed.path.strip("/").split("/")[:2])
        except ValueError:
            raise Conflict("Use a huggingface.co repository URL.")
    if not REPO.fullmatch(value) or ".." in value:
        raise Conflict("Use a repository such as creator/model, or its Hugging Face URL.")
    return value


class Deck(RuntimeControls, RuntimeTuning, ChatService, ModelSettings, WebTools, ModelStorage, PowerControl, UsageLedger):
    def __init__(self, server):
        self.s = server
        self.db_path = Path(server.DB.path)
        self.db = DeckStore(names.database(self.db_path.parent))
        self.db.scrub_chats(self.s.seal)
        head = server.FLEET.head
        self.root = Path(head["models"])
        self.config_dir = Path(head["llamaSwap"]["profilesDir"])
        self.swap_binary = head["llamaSwap"]["binary"]
        self.swap_config = head["llamaSwap"]["config"]
        self.swap_unit = head["llamaSwap"]["unit"]
        self.llama_binary = head["llamaServer"]
        self.vllm_image = head["vllmImage"] or ""
        self.download_tasks, self.processes, self.chat_tasks, self.traces = {}, {}, {}, {}
        # Each kind of control keeps its newest outcome per model, so a failed load still reads failed after a restart.
        self.operations = {op["id"]: op for op in reversed(self.db.all("operations", 20))}
        self.runtime_metrics, self.metrics_unsupported, self.slot_totals = {}, {}, {}
        self.ready_models = set()  # What llama-swap listed as ready at the last scheduler pass.
        self.watched_at = float("-inf")  # When an owner client last read the state (monotonic).
        self.prefill_tasks, self.tuning_reviews = {}, {}
        self.wake_tasks = {}
        self.power_last, self.power_sampled, self.power_task = {}, 0, None
        self.price_task, self.prices_tried = None, 0
        self.streaming_loader_seen, self.streaming_loader_task = None, None
        self.cache_scales = {}
        self.download_lock = asyncio.Lock()
        self.manifests, self.disks = {}, []
        self.metadata_cache = {}
        self.requirements = {}  # model -> (version of the profiles and downloads, resident_requirement)
        self.disk_at = self.last_prune = 0
        self.disk_task = self.totals_task = None
        self.closed = False
        self.studio = studio.Studio(server, server.STUDIO) if server.STUDIO else None
        self.comfy = comfy.Comfy(self, server.SETTINGS.get("comfy", []))
        self.voice = voice.Voice(self)
        self.jobs = jobs.Jobs(self)
        for row in self.db.all("downloads"):
            if row["status"] not in TERMINAL:
                row.update(status="paused", intent=None, autoResume=False, error="The agent restarted. Resume this download when ready.")
                self.db.put("downloads", row["id"], row)
        self.db.recover_requests()
        self.db.backfill_usage()
        for row in self.db.all("chats"):
            if row.get("activeRequest"):
                messages = self.s.unseal(row["sealed"])
                for message in messages:
                    if message.get("status") == "running":
                        message.update(status="cancelled", error="The agent restarted.")
                        if message.get('wire'): self.repair_tool_history(message['wire'])
                        for event in message.get('toolEvents', []):
                            if event['status'] == 'running': event.update(status='cancelled', completedAt=time.time())
                row.update(activeRequest=None, sealed=self.s.seal(messages), updatedAt=time.time())
                self.db.put("chats", row["id"], row)

    def engine(self, model):
        row = self.db.get("profiles", model)
        return row["engine"] if row else self.s.CATALOG.get(self.source_model(model), {}).get("engine", "llama.cpp")

    def trace_start(self, ident, model, source, cold, queued=False, meta=None):
        profile = self.profiles().get(model) or self.s.PROFILES.get(model) or {}
        self.traces[ident] = Trace(self.db, ident, model, source, cold, seal=self.s.seal, queued=queued,
                                   context=profile.get("context"), meta=meta)

    def trace_admit(self, ident, cold):
        trace = self.traces.get(ident)
        if trace:
            trace.admit(cold)

    def trace_finish(self, ident, completed):
        task = self.prefill_tasks.pop(ident, None)
        if task:
            task.cancel()
        trace = self.traces.get(ident)
        if trace:
            trace.finish("completed" if completed else "cancelled")

    def trace_rejected(self, code):
        trace = Trace(self.db, secrets.token_hex(12), "—", "gateway")
        if code == 499: trace.finish("cancelled")  # Its client left before a model was asked.
        else: trace.finish("rejected", f"Request rejected (HTTP {code}).")

    def token(self):
        stored = self.db.get("settings", "huggingface")
        return self.s.unseal(stored["sealed"]) if stored else ""

    async def hub_json(self, path, params=None):
        headers = {"User-Agent": "ModelDeck/1.0"}
        token = self.token()
        if token:
            headers["Authorization"] = "Bearer " + token
        response = await self.s.RT.http.get(HUB + path, params=params, headers=headers, timeout=25, follow_redirects=False)
        if response.status_code in (401, 403):
            raise Conflict("This repository needs Hugging Face access. Add a read token and accept the model’s access terms on Hugging Face.")
        if response.status_code == 404:
            raise Conflict("Repository or revision not found on Hugging Face.")
        if response.status_code == 429:
            raise Conflict("Hugging Face is limiting requests. Wait a moment and retry.")
        if not response.is_success:
            raise Conflict("Hugging Face is temporarily unavailable. Retry shortly.")
        if len(response.content) > 12 * 1024 * 1024:
            raise Conflict("This repository is too large to inspect in one request.")
        return response.json()

    async def search(self, query, format_filter):
        if not isinstance(query, str) or len(query) > 300:
            raise Conflict("Keep model searches under 300 characters.")
        if query.strip().startswith("https://") or REPO.fullmatch(query.strip()):
            repo = await self.repository(query)
            return {"models": [repo["summary"]]}
        params = {"limit": 24, "sort": "downloads", "direction": -1, "full": "false"}
        if query.strip():
            params["search"] = query.strip()
        if format_filter in ("gguf", "safetensors", "mlx", "ninfer"):
            params["filter"] = 'ninfer' if format_filter == 'ninfer' else format_filter
        values = await self.hub_json("/api/models", params)
        return {"models": [self.summary(v) for v in values if isinstance(v, dict) and REPO.fullmatch(v.get("id", ""))]}

    def summary(self, value):
        tags = value.get("tags", [])
        return {"id": value.get("id") or value.get("modelId"), "downloads": value.get("downloads", 0),
                "likes": value.get("likes", 0), "gated": bool(value.get("gated")), "private": bool(value.get("private")),
                "pipeline": value.get("pipeline_tag", ""), "formats": [x for x in ("gguf", "safetensors", "mlx", "ninfer") if x in {str(t).lower() for t in tags}],
                "license": next((x[8:] for x in tags if isinstance(x, str) and x.startswith("license:")), None)}

    async def repository(self, value, revision=None):
        repo = repository_id(value)
        if revision is not None and (not isinstance(revision, str) or not COMMIT.fullmatch(revision)):
            raise Conflict("Select a discovered model revision.")
        cached = self.manifests.get((repo, revision))
        if cached and time.time() - cached[0] < 120:
            return cached[1]
        data = await self.hub_json("/api/models/" + repo + "/revision/" + (revision or "main"), {"blobs": "true"})
        commit = data.get("sha", "")
        if not COMMIT.fullmatch(commit):
            raise Conflict("Hugging Face did not return a pinned revision.")
        files = []
        for item in data.get("siblings", []):
            name = item.get("rfilename", "")
            try:
                safe_name(name)
            except ValueError:
                continue
            if name in names.RESERVED_FILES or not (name == "ngram_table.bin" or name.lower().endswith((".gguf", ".ninfer") + SUFFIXES)):
                continue
            lfs = item.get("lfs") or {}
            size = lfs.get("size", item.get("size"))
            sha = lfs.get("sha256") or lfs.get("oid")
            if isinstance(sha, str):
                sha = sha.removeprefix("sha256:")
            oid = item.get("blobId")
            if type(size) is not int or size < 0 or sha and not re.fullmatch(r"[a-f0-9]{64}", sha):
                continue
            if not sha and not (isinstance(oid, str) and re.fullmatch(r"[a-f0-9]{40}", oid)):
                continue
            files.append({"name": name, "size": size, "sha256": sha, "oid": oid})
        options = []
        for item in files:
            if item['name'].endswith('.ninfer'):
                options.append({'id': item['name'], 'label': item['name'], 'format': 'ninfer', 'size': item['size'],
                                'fileCount': 1, 'files': [item['name']]})
        projectors = [f for f in files if 'mmproj' in f['name'].lower() and f['name'].lower().endswith('.gguf')]
        for item in files:
            name = item["name"]
            if not name.lower().endswith(".gguf") or "mmproj" in name.lower():
                continue
            match = re.match(r"^(.*)-(\d{5})-of-(\d{5})\.gguf$", name)
            if match and match[2] != "00001":
                continue
            group = [f for f in files if re.fullmatch(re.escape(match[1]) + r"-\d{5}-of-" + match[3] + r"\.gguf", f["name"])] if match else [item]
            if match and {f["name"] for f in group} != {f"{match[1]}-{i:05d}-of-{match[3]}.gguf" for i in range(1, int(match[3]) + 1)}:
                continue
            options.append({"id": name, "label": Path(name).name, "format": "gguf", "size": sum(f["size"] for f in group),
                            "fileCount": len(group), "files": [f["name"] for f in group]})
            for projector in projectors[:4]:
                options.append({"id": name + "::vision:" + projector['name'], "label": Path(name).name + " + " + Path(projector['name']).name + " · Vision", "format": "gguf", "size": sum(f['size'] for f in group) + projector['size'], "fileCount": len(group) + 1, "files": [f['name'] for f in group] + [projector['name']]})
        # A snapshot is the repository root: MLX repositories keep other quantizations in subfolders.
        snapshot = [f for f in files if (f["name"] == "ngram_table.bin" or f["name"].lower().endswith(SUFFIXES)) and "/" not in f["name"]]
        if any(f["name"].endswith(".safetensors") for f in snapshot) and any(f["name"] == "config.json" for f in snapshot):
            mlx = "mlx" in {t.lower() for t in data.get("tags", []) if isinstance(t, str)} or "mlx" in repo.lower()
            options.append({"id": "snapshot", "label": "MLX weights, tokenizer and configuration" if mlx else "Safetensors + tokenizer & configuration",
                            "format": "mlx" if mlx else "safetensors",
                            "size": sum(f["size"] for f in snapshot), "fileCount": len(snapshot), "files": [f["name"] for f in snapshot]})
        result = {"repo": repo, "revision": commit, "summary": self.summary(data), "options": sorted(options, key=lambda x: x["size"]), "files": files}
        self.manifests[(repo, revision)] = (time.time(), result)
        if len(self.manifests) > 40:
            self.manifests.pop(next(iter(self.manifests)))
        return result

    async def command(self, *args, timeout=30, failure="The machine operation failed"):
        """A runtime command's output. A failure is refused with failure and the end of what the command printed to
        stderr, with each path cut to its last part so the owner sees the file without the folders around it."""
        code, out, err = await run_program(args, timeout, asyncio.subprocess.PIPE)
        if code:
            lines = [line.strip() for line in err.decode(errors="replace").splitlines() if line.strip()][-3:]
            reason = re.sub(r"(?:[A-Za-z]:)?(?:[\\/][\w.~-]+)+[\\/]([\w.~-]+)", r"\1", " ".join(lines))[:300].strip()
            raise Conflict(f"{failure}: {reason}" if reason else f"{failure}. Check the runtime and retry.")
        return out.decode()

    async def disk_state(self, fresh=False):
        """Each machine's disk with the space downloads in progress still need. The machines are read again every
        DISK_SECONDS, every 10 s while a download writes, and at once after anything here changed their disks;
        overlapping polls share one reading, since every remote reading is an SSH connection."""
        if fresh or time.time() - self.disk_at >= (10 if self.download_tasks else DISK_SECONDS):
            reading = self.disk_task
            if fresh or reading is None or reading.done():
                reading = self.disk_task = asyncio.ensure_future(self.read_disks())
            disks = await asyncio.shield(reading)
        else:
            disks = self.disks
        downloads = self.db.memo("downloads:open", ("downloads",), lambda: tuple(
            (row["total"], tuple(row["destinations"]), {k: v.get("bytes", 0) for k, v in row.get("targets", {}).items()})
            for row in self.db.all("downloads") if row["status"] not in ("completed", "cancelled", "failed")))
        return [{**disk, "reserved": sum(max(0, total - written.get(disk["id"], 0)) for total, destinations, written in downloads
                                         if disk["id"] in destinations)} for disk in disks]

    async def session_totals(self):
        """The sessions with their totals. A thread reads them, since they take the whole request history: a second for
        130,000 requests, and seven from a disk that a model is loading from. Overlapping polls share one reading."""
        if self.totals_task is None or self.totals_task.done():
            self.totals_task = asyncio.create_task(asyncio.to_thread(self.db.sessions))
        return await asyncio.shield(self.totals_task)

    async def read_disks(self):
        anchor = self.root
        while not anchor.exists():
            anchor = anchor.parent
        disk = shutil.disk_usage(anchor)
        fleet = self.s.FLEET
        # Built locally: overlapping state and storage polls would otherwise interleave their appends.
        disks = [{"id": "head", "name": fleet.head["name"], "total": disk.total, "free": disk.free, "online": True}]
        disks += await asyncio.gather(*(self.remote_disk(m) for m in fleet.machines if m["role"] != "head"))
        if self.disk_task is asyncio.current_task():  # A reading begun before the disks changed is not kept.
            self.disks, self.disk_at = disks, time.time()
        return disks

    def forget_disks(self):
        """The disks changed here: the next disk_state reads every machine again."""
        self.disk_at, self.disk_task = 0, None

    async def remote_disk(self, machine):
        code = "import json,shutil;from pathlib import Path;d=shutil.disk_usage(Path.home());print(json.dumps(dict(total=d.total,free=d.free)))"
        offline = {"id": machine["id"], "name": machine["name"], "online": False, "total": 0, "free": 0}
        if machine["role"] == "standalone" and not self.s.reachable(machine["id"]):
            return offline  # A sleeping machine is not asked; its models are listed as offline copies.
        try:
            if machine["kind"] in registry.NVIDIA_KINDS:
                # The PC helper reports its disk with its telemetry, so the reading costs no second connection.
                usage = (await self.s.standalone_telemetry()).get(machine["id"], {}).get("disk")
                if not isinstance(usage, dict):
                    return offline
                return {"id": machine["id"], "name": machine["name"], "online": True, "total": int(usage["total"]), "free": int(usage["free"])}
            if machine["kind"] == "mac-studio":
                out = await self.command(*self.s.helper_argv(machine["id"], "disk"), timeout=10)
            else:
                out = await self.command("ssh", "-oBatchMode=yes", "-oConnectTimeout=5", machine["ssh"], "python3", "-c", shlex.quote(code), timeout=10)
            return {"id": machine["id"], "name": machine["name"], "online": True, **json.loads(out)}
        except Exception:
            return offline

    def machine_state(self, machine, reading, engines):
        """One registry machine as the browser sees it: identity, live readings and power state, never its SSH address, URL or paths.
        A standalone machine also says whether its llama-swap answered its last read (serving); an awake machine with
        its runtime stopped is online and not serving."""
        if machine["role"] == "standalone":
            runs = list(registry.ENGINES[machine["kind"]])
            if machine['kind'] in registry.NVIDIA_KINDS and reading.get('ninferAvailable'):
                runs.append('ninfer')
        elif machine["role"] == "head":
            runs = [e["id"] for e in engines if e["available"] and e["id"] not in ("mlx", "ninfer")]
        else:
            runs = []
        state = {"online": False, **{k: reading[k] for k in READINGS if k in reading},
                 "id": machine["id"], "name": machine["name"], "label": machine["label"], "kind": machine["kind"], "role": machine["role"],
                 "group": self.s.FLEET.group_of(machine["id"]), "standalone": machine["role"] != "partner", "engines": runs}
        if machine["role"] == "standalone":
            state["serving"] = state["online"] and fleetview.serving(self.s.RT.views, machine["id"])
        if machine.get("power"):
            state["power"] = self.power_state(machine["id"])
        return state

    def unregistered_rows(self):
        """Stored rows naming a machine the registry does not list. Ids never change, so these mean the registry lost a machine.
        Every owner request asks, so the answer is kept until a profile, copy or download is written."""
        known = self.s.FLEET.by_id

        def read():
            rows = [{"kind": "profile", "id": row["id"], "machines": [row["machine"]]} for row in self.db.all("profiles", 1000000) if row.get("machine", "head") not in known]
            for table in ("artifacts", "downloads"):
                for row in self.db.all(table, 1000000):
                    missing = sorted({*row["destinations"], *row.get("targets", {})} - set(known))
                    if missing:
                        rows.append({"kind": table[:-1], "id": row["id"], "machines": missing})
            return tuple(rows)
        return [dict(row) for row in self.db.memo(f"unregistered:{id(known)}", ("profiles", "artifacts", "downloads"), read)]

    def recovery(self):
        """What recovery decided after the last reboot, as the recover timer wrote it, or None before any restore."""
        row = self.s.DB.setting("deck.recovery", "")
        return json.loads(row) if row else None

    def alert_recovery(self):
        """One alert for each model recovery left unloaded and one for its give-up, never repeated, even across restarts."""
        report = self.recovery()
        if not report:
            return
        boot = report["bootAt"]
        outcomes = {f"{boot}:{row['lane']}:{row['model']}": row["reason"] for row in report["skipped"]}
        if report["gaveUpAt"]:
            outcomes[f"{boot}:gave-up"] = f"it stopped six hours after the boot with {', '.join(report['gaveUp'])} still waiting"
        alerted = set(json.loads(self.s.DB.setting("deck.recovery-alerted", "[]")))
        new = {key: words for key, words in outcomes.items() if key not in alerted}
        if new and self.s.alert("recovery", "After the reboot, recovery did not bring back every model: " + "; ".join(new.values()) + "."):
            self.s.DB.set_setting("deck.recovery-alerted", json.dumps(sorted((alerted | set(new)) & set(outcomes))))

    async def state(self):
        self.watched_at = time.monotonic()
        self.comfy.current()
        fleet, models, disks, standalone, _ = await asyncio.gather(self.s.status(), self.s.catalog(), self.disk_state(), self.s.standalone_telemetry(),
                                                                   self.studio.current() if self.studio else asyncio.sleep(0))
        readings = self.s.fleet_readings(fleet["machines"], standalone)
        engines = [{"id": "llama.cpp", "available": Path(self.llama_binary).exists() or any(m["kind"] in registry.NVIDIA_KINDS for m in self.s.FLEET.standalone), "promptProgress": True},
                   {"id": "ninfer", "available": any(r.get('ninferAvailable') for r in standalone.values()), "promptProgress": True},
                   {"id": "vllm", "available": bool(self.vllm_image), "promptProgress": True},
                   {"id": "mlx", "available": bool(self.s.FLEET.standalone), "promptProgress": True}]
        # The other engines a qualified catalog model may name: available while one of the head's models on it can start.
        engines += [{"id": engine, "available": any(m["available"] and m["machine"] == "head" and self.engine(m["id"]) == engine for m in models),
                     "promptProgress": engine in ("sglang", "tensorfold")} for engine in ENGINES if engine not in ("llama.cpp", "vllm")]
        # Requests never lock the deck: each machine lane reports its own activity below. Only recovery does.
        locked, reason = False, ""
        try:
            self.s.DB.assert_operator()
        except Conflict as exc:
            locked, reason = True, str(exc)
        # A client that knows only the fleet-wide lock (2.1.9 and the web client) offers Resume from it, so a locked
        # machine raises it too; lanes[].quarantined says which machines are locked, and fleetLocked whether all are.
        fleet_locked = locked
        if not locked and (machines := self.s.quarantined()):
            locked, reason = True, " ".join(self.s.recovering(lane) for lane in machines)
        result_models = []
        profiles, rates = self.profiles(), await asyncio.to_thread(self.db.average_rates)
        # A machine that does not answer lists nothing, but its profiles are still on its disk.
        listed = {m["id"] for m in models}
        models = models + [{"id": ident, "name": ident, **profile, "status": "unloaded", "available": False, "unavailableReason": silent}
                           for ident, profile in profiles.items()
                           if ident not in listed and (silent := self.s.unavailable_reason(profile["machine"]))]
        for model in models:
            managed = self.db.get("profiles", model["id"])
            result_models.append({**model, **rates.get(model["id"], {}), "machines": self.machine_ids(model), "ttl": 0 if self.resident_models else model.get("ttl", 900), "engine": self.engine(model["id"]), "managed": bool(managed),
                                  "artifactId": managed.get("artifactId") if managed else None,
                                  "defaults": self.defaults(model["id"], profiles), "capabilities": self.capabilities(model["id"]),
                                  "runtimeSettings": {k: managed.get(k) for k in ("cpu", "memoryFraction", "eager", "maxImages", "loadFormat", "ninfer", "mlxRuntime")} if managed else None,
                                  "name": managed.get("name", model["name"]) if managed else model["name"]})
        machines = [self.machine_state(m, readings[m["id"]], engines) for m in self.s.FLEET.machines]
        if self.studio:
            activity = self.studio.activity()
            for machine in machines:
                if machine["id"] in activity:
                    machine["activity"] = activity[machine["id"]]
        for machine in machines:
            activity = self.comfy.activity(machine["id"], readings[machine["id"]]) + self.jobs.activity(machine["id"])
            if activity:
                machine["activity"] = machine.get("activity", []) + activity
            comfy = self.comfy.controls(machine["id"])
            if comfy:
                machine["comfy"] = comfy
        return {"online": True, "residentModels": self.resident_models, "serverTime": time.time(), "locked": locked, "lockReason": reason,
                "fleetLocked": fleet_locked,
                "maintenance": fleet.get("maintenance", False),
                "machines": machines,
                "groups": [dict(g) for g in self.s.FLEET.groups], "machineRegistry": self.s.FLEET.source,
                "running": fleet.get("running", []), "runningModels": fleet.get("runningModels", []), "loading": fleet.get("loading"),
                "activeRequests": fleet.get("activeRequests", 0), "queuedRequests": fleet.get("queuedRequests", 0),
                "lanes": self.s.lane_state(), "recovery": self.recovery(),
                "runtime": self.runtime_rows(),
                "models": result_models, "disks": disks, "downloads": self.db.all("downloads", 100),
                "artifacts": self.db.all("artifacts", 200), "operations": list(self.operations.values())[-20:],
                "hasHubToken": bool(self.db.get("settings", "huggingface")),
                "hasBraveKey": bool(self.db.get("settings", "brave")),
                "apiBase": self.s.SETTINGS["publicApiBase"],
                "engines": engines, "studio": self.studio.public() if self.studio else None}

    def transfer_command(self, target, *args):
        """The transfer worker on one machine: this process on the head, one SSH command elsewhere."""
        if target == "head":
            return [sys.executable, str(HELPERS / "deck_transfer.py"), "--root", str(self.root), *args]
        machine = self.s.FLEET.by_id.get(target)
        if not machine:
            raise Conflict(f"Machine {target} is not in the machine registry.")
        ssh = ["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=8", "-oServerAliveInterval=10", "-oServerAliveCountMax=2"]
        if machine["role"] == "standalone":
            return ssh + [machine["ssh"], machine["python"], registry.worker(machine), "--root", machine["models"], *args]
        return ssh + [machine["ssh"], "python3", registry.worker(machine), *args]

    async def machine_helper(self, machine, *args, stdin=None, timeout=30, lenient=False):
        """One helper command on a standalone machine; its own message becomes the conflict shown to the owner. A lenient
        call takes the helper's first line as the answer and drops the connection, because a sleep command's connection
        only ends when the machine is gone."""
        label = self.s.FLEET.by_id[machine]["label"]
        proc = await asyncio.create_subprocess_exec(*self.s.helper_argv(machine, *args), stdin=asyncio.subprocess.PIPE if stdin is not None else None,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            async with asyncio.timeout(timeout):
                if lenient:
                    out = await proc.stdout.readline()
                else:
                    out, _ = await proc.communicate((json.dumps(stdin) + "\n").encode() if stdin is not None else None)
        except TimeoutError:
            raise Conflict(f"The {label} did not answer in time. Check that it is awake and reachable.")
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        try:
            result = json.loads(out)
        except ValueError:
            raise Conflict(f"The {label} did not answer. Check that it is awake and reachable.")
        if (proc.returncode and not lenient) or not isinstance(result, dict) or result.get("error"):
            raise Conflict(result.get("error") if isinstance(result, dict) and result.get("error") else f"The {label} operation failed. Check the machine and retry.")
        return result

    def metadata_root(self, artifact):
        """Where this model's metadata is read: its head copy, or the mirror of a copy that lives only on Macs."""
        return self.root if "head" in artifact["destinations"] else self.root / ".metadata"

    async def ensure_metadata(self, artifact):
        """Mirror the small metadata of a model that lives only on standalone machines, from the first one holding it,
        so capabilities and launch settings read locally. A GGUF's mirror is its first shard cut after the header."""
        holders = [t for t in artifact["destinations"] if self.s.FLEET.by_id[t]["role"] == "standalone"]
        if "head" in artifact["destinations"] or not holders:
            return
        folder = self.root / ".metadata" / artifact["id"]
        marker = folder / ".revision"
        if marker.exists() and marker.read_text() == artifact["revision"]:
            return
        files = await self.machine_helper(holders[0], "metadata", artifact["id"])
        label = self.s.FLEET.by_id[holders[0]]["label"]
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name, value in files.items():
            path = inside(folder, name)
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if isinstance(value, str):
                path.write_text(value)
            elif isinstance(value, dict) and isinstance(value.get("base64"), str):
                try:
                    path.write_bytes(base64.b64decode(value["base64"], validate=True))
                except (ValueError, binascii.Error):
                    raise Conflict(f"The {label} returned unreadable model metadata.")
            else:
                raise Conflict(f"The {label} returned unreadable model metadata.")
        marker.write_text(artifact["revision"])
        self.metadata_cache.pop((artifact["id"], artifact.get("revision")), None)

    async def download(self, data):
        repo = await self.repository(data.get("repo"), data.get("revision"))
        option = next((o for o in repo["options"] if o["id"] == data.get("option")), None)
        if not option:
            raise Conflict("Choose a model file from the current Hugging Face inventory.")
        destination, fleet = data.get("destination"), self.s.FLEET
        if destination == "both" and fleet.pair:
            destinations = list(fleet.pair["members"])
        elif isinstance(destination, str) and destination in fleet.by_id:
            destinations = [destination]
        else:
            raise Conflict("Choose " + ", ".join(m["label"] for m in fleet.machines) + (" or the " + fleet.pair["label"] if fleet.pair else "") + ".")
        async with self.download_lock:
            for row in self.db.all("downloads"):
                if row["repo"] == repo["repo"] and row["revision"] == repo["revision"] and row["option"] == option["id"] and row["destinations"] == destinations and row["status"] not in ("failed", "cancelled"):
                    return row
            for disk in await self.disk_state(fresh=True):
                if disk["id"] in destinations:
                    if not disk["online"]:
                        raise Conflict("The selected machine is offline.")
                    if disk["free"] - disk["reserved"] < option["size"] + RESERVE:
                        raise Conflict(f"{disk['name']} needs more free space for this download and its 8 GiB reserve.")
            ident = secrets.token_hex(12)
            row = {"id": ident, "repo": repo["repo"], "revision": repo["revision"], "option": option["id"],
                   "name": option["label"], "format": option["format"], "files": [f for f in repo["files"] if f["name"] in option["files"]],
                   "total": option["size"], "bytes": 0, "speed": 0, "file": "", "destinations": destinations, "targets": {},
                   "status": "queued", "intent": None, "createdAt": time.time(), "error": None, "generation": 0}
            self.db.put("downloads", ident, row)
            await self.tick()
            return self.db.get("downloads", ident)

    def busy(self):
        """Downloads pause only for recovery; the owner's own requests never stop them."""
        return self.s.DB.setting("quarantine") == "1"

    def runtime_base(self, model):
        return self.s.swap_base(model) + "/upstream/" + quote(model, safe="")

    async def may_be_asked(self, model):
        """Whether a model's own figures can be read. /upstream/<id>/... starts a model that is not running, and the cached
        list lags an unload, so its machine is asked before each question, and one being changed is left alone."""
        ready = await self.ready_now(model)
        return ready and not any(v.get("deckControl") and v.get("model") == model for v in self.s.RT.requests.values())

    async def read_counters(self, model, path):
        """One reading of the figures a model publishes while it serves a request."""
        if self.metrics_unsupported.get(model, 0) > time.time():
            return None
        try:
            if not await self.may_be_asked(model):
                return None
            response = await self.s.RT.http.get(self.runtime_base(model) + path, timeout=3)
        except (httpx.HTTPError, ValueError):
            return None
        if response.status_code != 200:
            self.metrics_unsupported[model] = time.time() + 120
            return None
        return response.text

    def watch_prefill(self, ident):
        """Measure a request's prompt processing from its runtime's own figures, unless the runtime always streams it."""
        trace = self.traces.get(ident)
        if not trace or ident in self.prefill_tasks:
            return
        model = trace.data["model"]
        if self.engine(model) in STREAMS_PROGRESS:
            return
        others = lambda: [key for key, entry in self.s.RT.requests.items()
                          if key != ident and entry.get("model") == model and not entry.get("queued")]
        only_prompt = lambda: not any(key not in self.traces or self.traces[key].data["status"] in ("loading", "processing") for key in others())
        if model not in self.cache_scales:
            self.cache_scales[model] = self.stored_cache_scale(model)
        progress = PrefillProgress(trace, lambda path: self.read_counters(model, path), lambda: not others(), only_prompt,
                                   self.cache_scales[model])
        self.prefill_tasks[ident] = OwnedTask(self.run_prefill_watch(ident, model, progress))

    async def run_prefill_watch(self, ident, model, progress):
        try:
            await progress.run()
        finally:
            self.prefill_tasks.pop(ident, None)
            with contextlib.suppress(Exception):
                self.save_cache_scale(model, progress.scale)

    def cache_scale_shape(self, model):
        """A profile's launch command, which decides how much cache the runtime allocates."""
        row = self.db.get("profiles", model)
        if not row:
            return None
        try:
            cmd = self.config_entry(row)["models"][model]["cmd"]
        except Exception:
            return None
        return hashlib.sha256(cmd.encode()).hexdigest()[:16]

    def stored_cache_scale(self, model):
        """The scale learned from an earlier load of this exact profile.

        A runtime re-profiles free memory every time it starts, so the cache it
        allocates moves by a percent or two between loads. That is close enough
        to show a percentage on the first prompt, and the next finished prompt
        replaces it with the measurement from this load.
        """
        scale = CacheScale()
        stored = self.db.get("settings", "cache-scale:" + model)
        if stored and stored.get("shape") == self.cache_scale_shape(model):
            value = stored.get("tokensPerUnit")
            if type(value) in (int, float) and 0 < value < 1e12:
                scale.tokens_per_unit = float(value)
        return scale

    def save_cache_scale(self, model, scale):
        shape = self.cache_scale_shape(model)
        if scale.tokens_per_unit and shape:
            self.db.put("settings", "cache-scale:" + model,
                        {"tokensPerUnit": scale.tokens_per_unit, "shape": shape})

    async def poll_runtime_metrics(self, counters=True):
        """Read each ready Deck backend's own counters through llama-swap. Never touches a model that is not loaded.
        Without counters, while nobody watches, only what runs is listed: that keeps the fleet view fresh for
        admission, and counters kept from earlier are dropped rather than shown stale when someone looks again."""
        entries = await self.s.running_entries(listing=True)
        # A dead Mac runtime can remain listed as ready even while every dashboard is closed.
        # Keep probing just the Macs serving models. The helper runs in the background.
        serving = {r.get('machine') for r in entries if isinstance(r, dict) and r.get('state') == 'ready'}
        for machine in self.s.FLEET.standalone:
            if machine['kind'] == 'mac-studio' and machine['id'] in serving:
                self.s.schedule_standalone_probe(machine['id'])
        ready = {r["model"] for r in entries if isinstance(r, dict) and r.get("state") == "ready" and isinstance(r.get("model"), str)}
        for model in (self.ready_models | set(self.runtime_metrics)) - ready:
            self.runtime_metrics.pop(model, None)
            self.slot_totals.pop(model, None)
            # A reloaded runtime allocates a different cache; its scale is relearned.
            self.cache_scales.pop(model, None)
        if not counters:
            self.ready_models = ready
            self.runtime_metrics.clear()
            return
        self.ready_models = ready
        for model in ready:
            row = self.db.get("profiles", model)
            if not row or row.get("engine") not in ("llama.cpp", "vllm", "mlx") or self.metrics_unsupported.get(model, 0) > time.time():
                continue  # Only Deck-managed launchers expose counters; qualified wrappers are never probed.
            engine = row["engine"]
            base = self.runtime_base(model)
            try:
                if engine == "llama.cpp" and model not in self.slot_totals:
                    if not await self.may_be_asked(model):
                        continue
                    props = await self.s.RT.http.get(base + "/props", timeout=3)
                    self.slot_totals[model] = props.json().get("total_slots") if props.status_code == 200 else None
                if not await self.may_be_asked(model):
                    continue
                response = await self.s.RT.http.get(base + "/metrics", timeout=3)
            except (httpx.HTTPError, ValueError):
                continue  # Observational only; the next sweep reads again.
            if response.status_code != 200:
                self.metrics_unsupported[model] = time.time() + 120
                self.runtime_metrics.pop(model, None)
                continue
            self.runtime_metrics[model] = runtime_metrics(model, engine, response.text, self.runtime_metrics.get(model), self.slot_totals.get(model))

    def runtime_rows(self):
        """Each ready runtime's counters. llama.cpp counts a reply only once it has ended, so while one runs its speeds
        are the requests' own measurements added up."""
        def speed(model, status, field):
            rates = [t.data[field] for t in self.traces.values() if not t.terminal and t.data["model"] == model and t.data["status"] == status
                     and number(t.data[field]) and not (field == "decodeTps" and t.data["decodeTpsEstimated"])]
            return sum(rates) if rates else None
        return [row if row["engine"] != "llama.cpp" else
                {**row, "promptTps": speed(row["model"], "processing", "promptTps") or row["promptTps"],
                 "decodeTps": speed(row["model"], "generating", "decodeTps") or row["decodeTps"]} for row in self.runtime_metrics.values()]

    def close_orphaned_traces(self, grace=5):
        """A request's entry and its trace are released in one step, so a trace still open without an
        entry lost its release somewhere; the log stops showing it as running."""
        for ident, trace in list(self.traces.items()):
            if trace.terminal or ident in self.s.RT.requests or time.time() - trace.data["updatedAt"] < grace:
                continue
            trace.finish("cancelled", "The server lost track of this request.")

    def watched(self):
        """Whether an owner client read the state within WATCH_SECONDS; they poll it every few seconds while open."""
        return time.monotonic() - self.watched_at < WATCH_SECONDS

    async def tick(self):
        if self.closed:
            return
        self.jobs.tick()
        watched = self.watched()
        # ComfyUI's index and the runtimes' counters only feed what owner clients show, so they refresh while
        # someone watches or ComfyUI has work to reconcile. Admission probes what it needs itself.
        if watched or self.comfy.working():
            self.comfy.current()
        await self.poll_runtime_metrics(counters=watched)
        self.close_orphaned_traces()
        self.usage_tick()
        self.alert_recovery()
        if time.time() - self.last_prune > 60:
            await asyncio.to_thread(self.db.prune)
            self.traces = {k: v for k, v in self.traces.items() if not v.terminal or time.time() - v.data["updatedAt"] < 120}
            self.last_prune = time.time()
        if self.busy():
            for ident in list(self.download_tasks):
                row = self.db.get("downloads", ident)
                if row and not row.get("intent"):
                    await self.download_action(ident, "auto_pause")
            return
        if self.download_tasks:
            return
        rows = sorted(self.db.all("downloads"), key=lambda x: x["createdAt"])
        row = next((r for r in rows if r["status"] == "queued" or r["status"] == "paused" and r.get("autoResume")), None)
        if row:
            row.update(status="downloading", intent=None, autoResume=False, generation=row["generation"] + 1, error=None)
            self.db.put("downloads", row["id"], row)
            self.download_tasks[row["id"]] = OwnedTask(self.run_download(row))

    async def download_action(self, ident, action):
        row = self.db.get("downloads", ident)
        if not row:
            raise Conflict("Download not found.")
        if action in ("resume", "retry"):
            if ident in self.download_tasks:
                raise Conflict("The download is still stopping. Retry in a moment.")
            if row["status"] == "completed":
                return row
            row.update(status="queued", intent=None, autoResume=False, error=None)
            self.db.put("downloads", ident, row)
            await self.tick()
            return self.db.get("downloads", ident)
        if action not in ("pause", "cancel", "auto_pause"):
            raise Conflict("Invalid download action.")
        if row["status"] == "completed":
            return row
        running = ident in self.download_tasks
        row.update(intent=action, status=("cancelling" if action == "cancel" else "pausing") if running else ("cancelled" if action == "cancel" else "paused"),
                   autoResume=action == "auto_pause", speed=0)
        self.db.put("downloads", ident, row)
        proc = self.processes.get(ident)
        if proc and proc.stdin:
            with contextlib.suppress(Exception):
                proc.stdin.write(b'{"action":"cancel"}\n')
                await proc.stdin.drain()
        return row

    async def run_download(self, initial):
        ident, generation, proc = initial["id"], initial["generation"], None
        try:
            for target in initial["destinations"]:
                row = self.db.get("downloads", ident)
                if row.get("intent"):
                    break
                if row.get("targets", {}).get(target, {}).get("status") == "completed":
                    continue
                proc = await asyncio.create_subprocess_exec(*self.transfer_command(target), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                            stderr=asyncio.subprocess.DEVNULL, limit=1024 * 1024)
                self.processes[ident] = proc
                row = self.db.get("downloads", ident)
                if not row or row["generation"] != generation or row.get("intent"):
                    proc.stdin.close()
                    await proc.wait()
                    break
                spec = {k: row[k] for k in ("id", "repo", "revision", "files")}
                spec["token"] = self.token()
                proc.stdin.write((json.dumps(spec) + "\n").encode())
                await proc.stdin.drain()
                terminal_event = None
                while line := await proc.stdout.readline():
                    event = json.loads(line)
                    row = self.db.get("downloads", ident)
                    if not row or row["generation"] != generation:
                        break
                    if row.get("intent"):
                        with contextlib.suppress(Exception):
                            proc.stdin.write(b'{"action":"cancel"}\n')
                            await proc.stdin.drain()
                        continue
                    state = event.get("status")
                    if state not in ("downloading", "verifying", "completed", "failed", "paused"):
                        continue
                    row["targets"][target] = {k: event[k] for k in ("status", "bytes", "total") if k in event}
                    error = event.get("error")
                    if event.get("reason") == "disk_full":
                        error = (f"The disk on {self.s.FLEET.by_id[target]['name']} is full: {event['free'] / 1024**3:.0f} GiB free, and downloads keep "
                                 f"{RESERVE // 1024**3} GiB free. Free up space there, then resume the download.")
                    row.update(status="downloading" if state == "completed" else state, bytes=event.get("bytes", row["bytes"]),
                               file=event.get("file", ""), speed=event.get("speed", 0), currentTarget=target, error=error, errorReason=event.get("reason"))
                    self.db.put("downloads", ident, row)
                    if state in TERMINAL:
                        terminal_event = state
                await proc.wait()
                row = self.db.get("downloads", ident)
                if row.get("intent"):
                    break
                if proc.returncode or terminal_event != "completed":
                    row.update(status="failed", speed=0, error=row.get("error") or "The download connection ended. Resume to retry.")
                    self.db.put("downloads", ident, row)
                    return
            row = self.db.get("downloads", ident)
            if row["generation"] != generation:
                return
            if row.get("intent"):
                row.update(status="cancelled" if row["intent"] == "cancel" else "paused", speed=0)
            else:
                row.update(status="completed", bytes=row["total"], speed=0, completedAt=time.time())
                artifact = {k: row[k] for k in ("id", "repo", "revision", "name", "format", "files", "total", "destinations", "completedAt")}
                self.db.put("artifacts", ident, artifact)
                # The mirror is read again when a profile is created, so a Mac that has just gone to sleep costs nothing here.
                with contextlib.suppress(Conflict):
                    await self.ensure_metadata(artifact)
            self.db.put("downloads", ident, row)
        except asyncio.CancelledError:
            row = self.db.get("downloads", ident)
            if row:
                row.update(status="paused", speed=0, error="The agent stopped. Resume when ready.")
                self.db.put("downloads", ident, row)
            raise
        except Exception:
            row = self.db.get("downloads", ident)
            if row:
                row.update(status="failed", speed=0, error="The download worker stopped. Resume to retry.")
                self.db.put("downloads", ident, row)
        finally:
            if proc:
                if proc.stdin:
                    proc.stdin.close()
                if proc.returncode is None:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(proc.wait(), 20)
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            self.processes.pop(ident, None)
            self.download_tasks.pop(ident, None)
            self.forget_disks()

    async def close(self):
        self.closed = True
        tasks = list(self.chat_tasks.values()) + list(self.download_tasks.values())
        tasks += list(self.wake_tasks.values()) + list(self.voice.tasks.values())
        tasks += [t for t in (self.power_task, self.price_task, self.disk_task) if t and not t.done()]
        if self.comfy.task and not self.comfy.task.done():
            tasks.append(self.comfy.task)
        tasks += self.comfy.asking.values()
        tasks += self.jobs.close()
        if self.studio and self.studio.task and not self.studio.task.done():
            tasks.append(self.studio.task)
        tasks += [v["task"] for v in self.s.RT.requests.values() if v.get("deckControl") and v.get("task")]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def route(self, request, path):
        method = request.method
        if path == 'jobs' or path.startswith('jobs/'):
            return await self.jobs.route(request, method, path)  # It reads its own bodies: a job's files are streamed.
        # An action that names everything in its path takes no body, so a bare POST (curl -X POST) works.
        bodyless = re.fullmatch(r"machines/[a-z0-9][a-z0-9-]{1,31}/(wake|sleep)|downloads/[a-f0-9]{24}/(pause|resume|retry|cancel)", path)
        data = await self.s.body(request, optional=bool(bodyless)) if method in ("POST", "PUT") else {}
        if not isinstance(data, dict):
            raise Conflict("Send a JSON object.")
        if path == 'orchestration' or path.startswith('orchestration/'):
            return await orchestration.route(self, method, path, data)
        if path == 'images' or path.startswith('images/'):
            return await self.comfy.route(request, method, path, data)
        if path == 'voice' or path.startswith('voice/'):
            return await self.voice.route(request, method, path, data)
        if path.startswith('studio/'):
            return await studio.route(self, request, method, path, data)
        if method == "GET" and path == "state":
            return await self.state()
        if method == "POST" and path == "recovery/resume":
            return await self.s.resume_recovery()
        if method == "GET" and path == "hub/search":
            return await self.search(request.query_params.get("q", ""), request.query_params.get("format", "all"))
        if method == "GET" and path == "hub/repository":
            return await self.repository(request.query_params.get("repo", ""))
        if method == "PUT" and path == "settings/brave":
            return self.save_brave_key(data.get("key", ""))
        if method == "GET" and path == "storage":
            return await self.storage_inventory()
        if method == "POST" and path == "storage/preview-delete":
            return await self.preview_delete(data.get("id"))
        if method == "POST" and path == "storage/delete":
            return await self.start_control("delete-storage", {"token": data.get("token"), "unloads": data.get("unloads", [])})
        if method == "POST" and path == "downloads":
            return await self.download(data)
        remove = re.fullmatch(r"downloads/([a-f0-9]{24})", path)
        if method == "DELETE" and remove:
            return await self.start_control("delete-download", {"artifactId": remove[1]})
        match = re.fullmatch(r"downloads/([a-f0-9]{24})/(pause|resume|retry|cancel)", path)
        if method == "POST" and match:
            return await self.download_action(match[1], match[2])
        match = re.fullmatch(r"machines/([a-z0-9][a-z0-9-]{1,31})/(wake|sleep)", path)
        if method == "POST" and match:
            return await (self.wake_machine if match[2] == "wake" else self.sleep_machine)(match[1])
        if method == "POST" and path == "models/tune":
            return await self.tune_profile(data)
        if method == "POST" and path in ("models/load", "models/unload", "models/configure", "models/remove-profile"):
            return await self.start_control(path.split("/")[-1], data)
        if method == "PUT" and path == "models/settings":
            return await self.save_model_settings(data.get("model"), data.get("parameters"))
        match = re.fullmatch(r"artifacts/([a-f0-9]{24})", path)
        if method == "DELETE" and match:
            return await self.start_control("delete-artifact", {"artifactId": match[1]})
        if method == "GET" and path == "usage":
            return await self.usage_report()
        if method == "PUT" and path == "usage/settings":
            return await self.save_usage_settings(data)
        if method == "GET" and path == "sessions":
            return await self.session_totals()
        if method == "POST" and path == "sessions":
            self.totals_task = None
            return self.db.new_session()
        if method == "GET" and path == "requests":
            try:
                since = float(request.query_params.get("since", "0") or 0)
                if not math.isfinite(since) or since < 0: raise ValueError()
                before = request.query_params.get('before')
                if before:
                    stamp, ident = before.split(':')
                    stamp = float(stamp)
                    if not math.isfinite(stamp) or not re.fullmatch(r'[a-f0-9]{24}', ident): raise ValueError()
                    before = (stamp, ident)
            except (ValueError, TypeError): raise Conflict("Refresh the request history and try again.")
            session = request.query_params.get('session')
            if session and not re.fullmatch(r'[a-f0-9]{24}', session): raise Conflict("Choose a valid session.")
            now = time.time()
            page = await asyncio.to_thread(self.db.request_page, session, since, before)
            # Chat requests exist only as in-memory traces, so the log shows them only while those last.
            chats = [dict(t.data) for t in self.traces.values() if not t.recorded and not t.deleted and t.data["updatedAt"] > since
                     and (not session or t.data["sessionId"] == session) and (not before or (t.data["startedAt"], t.data["id"]) < before)]
            page["requests"] = sorted(page["requests"] + chats, key=lambda row: (row["startedAt"], row["id"]), reverse=True)
            return {**page, "serverTime": now, "currentSessionId": self.db.current_session()}
        match = re.fullmatch(r"requests/([a-f0-9]{24})", path)
        if method == 'GET' and match:
            trace = self.traces.get(match[1])
            if trace and not trace.recorded and not trace.deleted:
                return {**trace.data, 'details': trace.capture.public() if trace.capture and trace.capture.rounds else None}
            row = await asyncio.to_thread(self.db.get, 'requests', match[1])
            if not row:
                return JSONResponse({'error': {'message': 'This request is no longer in the retained history.'}}, status_code=404)
            stored = await asyncio.to_thread(self.db.get, 'request_details', match[1])
            details = self.s.unseal(stored['sealed']) if stored and row['source'] in ('personal', 'ownlight') else None
            return {**{k: v for k, v in row.items() if k != 'sealed'}, 'details': details}
        if method == "DELETE" and path in ("requests", "sessions"):
            for trace in self.traces.values():
                trace.deleted = True
                trace.capture = None
            self.totals_task = None
            self.db.clear_sessions()
            self.db.truncate_log()
            return {"cleared": True}
        if method == "GET" and path == "chats":
            return {"chats": self.chats()}
        if method == "POST" and path == "chats":
            return self.new_chat(data.get("model", ""))
        match = re.fullmatch(r"chats/([a-f0-9]{24})(?:/(messages|stop|settings))?", path)
        if match:
            ident, action = match.groups()
            if method == "GET" and not action:
                return self.chat_public(self.db.get("chats", ident))
            if method == "PUT" and action == "settings":
                return await self.save_chat_settings(ident, data)
            if method == "POST" and action == "messages":
                return await self.send_chat(ident, data)
            if method == "POST" and action == "stop":
                return await self.stop_chat(ident)
            if method == "DELETE" and not action:
                await self.stop_chat(ident)
                self.traces = {k: v for k, v in self.traces.items() if v.data.get("chatId") != ident}
                self.db.delete_chat(ident)
                return {"deleted": True}
        if method == "PUT" and path == "settings/huggingface":
            token = data.get("token", "")
            if not isinstance(token, str) or token and not re.fullmatch(r"hf_[A-Za-z0-9]{10,250}", token):
                raise Conflict("Enter a valid Hugging Face read token, or leave it empty to remove it.")
            if token:
                self.db.put("settings", "huggingface", {"sealed": self.s.seal(token)})
            else:
                self.db.delete("settings", "huggingface")
            self.manifests.clear()
            return {"hasHubToken": bool(token)}
        return JSONResponse({"error": {"message": "Model Deck operation not found."}}, status_code=404)
