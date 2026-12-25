"""Bounded Model Deck runtime controls, using the server's admission set."""
import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import time
import httpx
import yaml
from . import fleetview, ninfer as deck_ninfer
from .capabilities import artifact_capabilities, json_file
from .fleet import ENGINES, NVIDIA_KINDS
from pathlib import Path
from urllib.parse import quote
from helpers.deck_transfer import inside
from .store import Conflict
from .tasks import OwnedTask
from .residency import Answering, ResidentModels, Unreached, WouldUnload, joined
from . import recipes


REREAD_SECONDS = 3  # How long an operation that is done waits for the lists to know it. A machine that is awake answers in milliseconds.


class RuntimeControls(ResidentModels):
    def profiles(self):
        result = {}
        for row in self.db.all("profiles"):
            ident = row["id"]
            if not re.fullmatch(r"deck-[a-f0-9]{16}", ident) or ident in self.s.PROFILES:
                continue
            profile = {k: row["profile"][k] for k in ("context", "nodes", "concurrency", "format", "ttl", "memoryGiB") if k in row["profile"]}
            # A profile made here from a download starts one process on one machine, whatever its row says; only a
            # verified recipe below spans two. A row without a download runs the owner's launcher or a copy of a
            # catalog model's, and says how many Sparks that takes.
            nodes = profile.get("nodes")
            spans = not row.get("artifactId") and row.get("machine", "head") == "head" and type(nodes) is int and nodes > 1
            profile.update(diagnostic=True, concurrency=row.get("parallel", 1), nodes=nodes if spans else 1, ttl=0 if self.resident_models else 900,
                           machine=row.get("machine", "head"))
            if row.get('engine') == 'ninfer':
                profile['ninferDevice'] = row['ninfer']['device']
                profile['ninferHostKvMiB'] = row['ninfer']['hostKvMiB']
            if row.get('runtimeRecipe'):
                recipe = recipes.usable(self.db.get('artifacts', row.get('artifactId', '')))
                if not recipe or recipe['id'] != row['runtimeRecipe']:
                    continue
                if type(profile['concurrency']) is not int or not 1 <= profile['concurrency'] <= recipe['maxParallel']:
                    continue
                profile.update(nodes=2, memoryGiB=recipe['memoryGiB'])
            if type(profile.get("context")) is not int or not 512 <= profile["context"] <= 16777216:
                continue
            result[ident] = profile
        return result

    def control_lane(self, kind, data, model):
        """The machine a control needs to itself: its model's machine, "" for the whole fleet, None when it only
        touches files. Without resident models every control still takes the whole fleet."""
        if not self.resident_models: return ""
        if kind in ("load", "unload", "remove-profile", "configure") and model: return self.s.machine_of(model)
        if kind == "configure": return self.profile_spec(data).get("machine", "head")
        if kind == "delete-storage":
            preview = self.deletion_preview(data.get("token"))
            return (preview["destination"] if preview["destination"] in self.s.FLEET.by_id else "head") if preview["profiles"] else None
        if kind in ("delete-artifact", "delete-download"): return None
        return ""

    async def release_lane(self, lane):
        """Before a runtime reloads its configuration, its machine's models are unloaded; resident models on the
        other machines keep serving. A files-only operation (None) touches no runtime; without resident models
        everything is unloaded as before."""
        if not self.resident_models or lane == "": return await self.s.unload()
        if lane is None: return True
        return await self.s.unload_machine(lane)

    async def agree_to_reload(self, kind, data, lane, agreed):
        """Refuse a change whose reload would stop a loaded model the owner has not agreed to lose. The changed
        profile's own model goes with the change; the model a new profile copies does not."""
        record = self.s.FLEET.by_id.get(lane)
        if record is None: return  # A files-only operation, or a machine that left the registry.
        model = data.get("model", "")
        own = self.deletion_preview(data["token"])["profiles"] if kind == "delete-storage" else [model] if self.db.get("profiles", model) else []
        try:
            entries = await self.s.swap_entries(record["swapUrl"] if record["role"] == "standalone" else self.s.LLAMA)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return  # Nothing runs there. The change itself ends on the same refusal and says so.
        except (httpx.HTTPError, ValueError):
            raise Conflict(f"{self.s.sentence_start(self.s.machine_name(lane))} did not say which models it runs, so nothing on it was changed. Try again.")
        others = [r["model"] for r in entries if r["model"] not in own]
        if set(others) - set(agreed):
            names = self.model_names(others)
            # An app that cannot ask shows these words as they are, cut off after 500 characters: what to do comes first.
            raise WouldUnload(f"Unload {joined(names)} first, then try again. This change restarts the model runtime on {self.s.machine_name(lane)}, "
                              f"which would stop {'it' if len(others) == 1 else 'them'}. Nothing was changed.",
                              [{"id": model, "name": name} for model, name in zip(others, names)])

    def installed(self, data):
        """Whether the head already runs this profile exactly as saved, so that saving it again needs no reload."""
        row = self.profile_spec(data)
        path = self.config_dir / (row["id"] + ".yaml")
        return (row.get("machine", "head") == "head" and self.db.get("profiles", row["id"]) is not None and path.exists()
                and path.read_text() == json.dumps(self.config_entry(row), indent=2))

    async def read_again(self, lane):
        """Have the lists read a Mac or PC anew once its runtime changed. They show its last answer, which may be from
        before, and the catalog would keep that for its five seconds."""
        machines = [m for m in self.s.FLEET.standalone if lane in ("", m["id"])]
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(REREAD_SECONDS):
                await fleetview.refresh(self.s.RT.http, machines, self.s.reachable, self.s.RT.views)

    async def begin_control(self, kind, model="", lane=""):
        async with self.s.RT.lock:
            self.s.assert_lane(lane)
            if self.comfy.busy(lane):
                raise Conflict("ComfyUI has active or unconfirmed work on this machine. Refresh Images before changing models.")
            if kind != "unload":  # An unload only gives a job more room, and is how a job makes it.
                self.jobs.refuse(lane)
            entries = self.s.RT.requests
            if self.s.RT.load or any(v.get("deckControl") for v in entries.values()):
                raise Conflict("Another model operation is already running. Wait for it to finish.")
            if any(v.get("cold") and not v.get("queued") for v in entries.values()):
                raise Conflict("A model is loading for a request. Wait for it to finish.")
            if self.s.lane_entries(lane):
                raise Answering(self.answering_words(lane))
            deadline = time.time() + self.s.LOAD_TIMEOUT
            ident = secrets.token_hex(12)
            # A restart that cuts this operation short reads the marker to know which machine it was changing.
            self.s.DB.set_setting("deck.control-pending", json.dumps({"id": ident, "kind": kind, "model": model, "machine": lane}))
            self.s.RT.requests[ident] = {"model": model, "machine": lane, "task": None, "deadline": deadline, "cold": False, "deckControl": True}
            self.operations[ident] = {"id": ident, "kind": kind, "model": model, "status": "running", "startedAt": time.time(), "error": None}
            return ident, deadline

    async def start_control(self, kind, data):
        agreed = data.get("unloads", [])
        if not isinstance(agreed, list) or not all(isinstance(m, str) for m in agreed):
            raise Conflict("List the ids of the loaded models this change may unload.")
        data = {k: v for k, v in data.items() if k != "unloads"}
        model = data.get("model", "")
        if kind == "load":
            match = await self.s.require_model(model)
            if not match["available"]: raise Conflict(match["unavailableReason"])
        elif kind == "unload" and model:
            await self.s.require_model(model)
        elif kind == "configure":
            if model: await self.s.require_model(model)
            await self.prepare_metadata(data)
            self.config_entry(self.profile_spec(data))
        elif kind == "remove-profile" and not self.db.get("profiles", model):
            raise Conflict("Only Model Deck profiles can be removed here.")
        elif kind == "delete-download":
            row = self.db.get("downloads", data.get("artifactId", ""))
            if not row or row["status"] not in ("paused", "cancelled", "failed") or row["id"] in self.download_tasks:
                raise Conflict("Stop the download before deleting its partial files.")
        elif kind == "delete-artifact":
            if not self.db.get("artifacts", data.get("artifactId", "")):
                raise Conflict("Downloaded model not found.")
            if any(r["artifactId"] == data["artifactId"] for r in self.db.all("profiles")):
                raise Conflict("Remove this model’s runtime profiles before deleting its files.")
        elif kind == "delete-storage":
            self.deletion_preview(data.get("token"))
        elif kind not in ("unload", "configure", "remove-profile"):
            raise Conflict("Invalid model operation.")
        lane = self.control_lane(kind, data, model)
        if kind == "unload": self.jobs.let_go(model)
        if kind == "unload" and await self.stop_waiting(model):
            self.s.assert_lane(lane)
            ident, at = secrets.token_hex(12), time.time()
            self.operations[ident] = {"id": ident, "kind": kind, "model": model, "status": "completed", "startedAt": at, "completedAt": at, "error": None}
            self.s.RT.catalog_at = 0
            self.s.DB.audit("deck.control-completed", model, kind)
            self.db.put("operations", f"{kind}:{model}", self.operations[ident])
            return self.operations[ident]
        if kind in ("load", "configure") and self.studio:
            self.studio.refuse(lane)
        await self.comfy.refuse(lane)
        try:
            ident, deadline = await self.begin_control(kind, model, lane)
        except Answering:
            # What would have to go is worth knowing now, though nothing is unloaded until these requests are done.
            if kind == "load" and self.resident_models and not data.get("unloadChoice"):
                await self.prepare_resident(model, None)
            raise
        if data.get("artifactId"):
            # A new profile has no model id yet: the download it is made from is how the app finds this operation.
            self.operations[ident]["artifactId"] = data["artifactId"]
        try:
            if kind == 'load' and self.resident_models:
                await self.prepare_resident(model, ident, data.get('unloadChoice'))
            elif kind in ("configure", "remove-profile", "delete-storage") and self.resident_models and not (kind == "configure" and self.installed(data)):
                await self.agree_to_reload(kind, data, lane, agreed)
        except BaseException:
            self.s.RT.requests.pop(ident, None)
            self.operations.pop(ident, None)
            self.s.DB.set_setting('deck.control-pending', '')
            raise
        started = asyncio.Event()
        task = OwnedTask(self.run_control(ident, deadline, kind, data, started))
        self.s.RT.requests[ident]["task"] = task
        await asyncio.shield(started.wait())
        return self.operations[ident]

    async def run_control(self, ident, deadline, kind, data, started=None):
        ok, settled = False, False
        failure = None
        if started is not None: started.set()
        lane = self.s.RT.requests[ident].get("machine", "")
        try:
            if kind == "load" and data["model"] in await self.s.running(ready=True, lane=self.s.lane_of(self.s.machine_of(data["model"]))):
                # Already serving on its own machine: nothing is unloaded anywhere, Ollama included.
                ok = settled = True
                self.operations[ident].update(status="completed", completedAt=time.time())
                return
            async with asyncio.timeout(max(1, deadline - time.time())):
                resident_control = self.resident_models and kind in ("load", "unload")
                if resident_control: self.s.DB.set_setting('deck.residency-pending', 'other-runtime-cleanup')
                if lane in ("", "head"):
                    await self.s.clear_other_domain("llama")
                if resident_control: self.s.DB.set_setting('deck.residency-pending', '')
                if not resident_control and not (kind == "configure" and self.installed(data)) and await self.release_lane(lane) is False:
                    raise Conflict("Model memory has not been released yet.")
                if resident_control:
                    if kind == "load":
                        await self.ensure_resident(data["model"], deadline, ident)
                    elif data.get("model"):
                        # Admission and the live catalog are read before any runtime is asked: a refusal there (a
                        # machine that fell asleep since the click) changed nothing, so it is an answer, not an
                        # unverified operation to quarantine for.
                        self.resident_admission(ident)
                        await self.s.require_model(data["model"])
                        self.s.DB.set_setting('deck.residency-pending', data['model'])
                        await self.unload_resident(data["model"], deadline, ident)
                        self.s.DB.set_setting('deck.residency-pending', '')
                    else:
                        self.s.DB.set_setting('deck.residency-pending', '*')
                        if await self.s.unload() is False:
                            raise Conflict("Model memory has not been released yet.")
                        self.s.DB.set_setting('deck.residency-pending', '')
                elif kind == "load":
                    model = data["model"]
                    machine = self.s.machine_of(model)
                    if self.s.lane_of(machine) != "head":
                        # A standalone machine holds its own memory: the head's says nothing about whether this fits.
                        free, _ = (await self.machine_memory(await self.s.require_model(model)))[0]
                        need = self.s.memory_need(model)
                        if free < need:
                            raise Conflict(f"{self.s.sentence_start(self.s.machine_name(machine))} has {free:.0f} GiB free and this profile needs "
                                           f"{need:.0f} GiB. Unload a model there or choose a smaller profile.")
                    elif not await self.s.wait_for_memory(model, max(1, deadline - time.time() - 10)):
                        raise Conflict("Not enough memory is available for this profile.")
                    self.s.begin_load(model)
                    response = await self.s.RT.http.get(self.s.swap_base(model) + "/upstream/" + quote(model, safe="") + "/v1/models", timeout=max(1, deadline - time.time()))
                    if not response.is_success or not response.json().get("data"):
                        raise Conflict("This profile could not start. Check the selected model and context.")
                    self.s.end_load(model, answered=await self.first_answer(model, deadline))
                elif kind == "configure":
                    await self.install_profile(data)
                elif kind == "remove-profile":
                    await self.remove_profile(data["model"])
                elif kind in ("delete-artifact", "delete-download"):
                    await self.delete_artifact(data["artifactId"], partial=kind == "delete-download")
                elif kind == "delete-storage":
                    await self.delete_storage(data["token"])
                await self.read_again(lane)
                ok = True
                settled = True
                self.operations[ident].update(status="completed", completedAt=time.time())
        except BaseException as exc:
            failure = dict(status="cancelled" if isinstance(exc, asyncio.CancelledError) else "failed",
                error=str(exc)[:240] if isinstance(exc, Conflict) else "The model operation stopped. Try a smaller context or another compatible model.")
            entry = self.s.RT.requests.get(ident)
            if entry: entry["cancelRequested"] = True
            if isinstance(exc, Unreached):
                # The machine refused the connection before its runtime was asked anything, so nothing is half done.
                self.s.DB.set_setting('deck.residency-pending', '')
                settled = True
                return
            async def cleanup():
                try:
                    async with asyncio.timeout(self.s.MEMORY_SETTLE_SECONDS + 210):
                        if not (self.resident_models and kind in ("load", "unload")):
                            if await self.release_lane(lane) is False: raise RuntimeError()
                        elif self.s.DB.setting("deck.residency-pending", ""):
                            raise RuntimeError()
                    await self.read_again(lane)
                    return True
                except BaseException:
                    await self.s.quarantine("model-deck-control", lane or "")
                    return False
            cleanup_task = asyncio.create_task(cleanup())
            while not cleanup_task.done():
                try: await asyncio.shield(cleanup_task)
                except asyncio.CancelledError: continue
            settled = cleanup_task.result()
        finally:
            self.s.end_load(record=False)
            if settled: self.s.DB.set_setting("deck.control-pending", "")
            self.s.RT.requests.pop(ident, None)
            # Clients stop polling at a terminal status. They need the final lane and recovery state at that point.
            if failure: self.operations[ident].update(**failure, completedAt=time.time())
            self.s.RT.catalog_at = 0
            self.s.DB.audit("deck.control-completed" if ok else "deck.control-failed", data.get("model", ""), kind)
            self.db.put("operations", f"{kind}:{data.get('model', '')}", self.operations[ident])

    def source_entry(self, source):
        if not self.s.CATALOG.get(source, {}).get("contextEditable"): raise Conflict("This qualified launcher uses a fixed context window.")
        path = Path(self.swap_config)
        if path.stat().st_size > 2 * 1024 * 1024: raise Conflict("Runtime configuration is too large.")
        config = yaml.safe_load(path.read_text())
        entry = config["models"][source]
        command = entry["cmd"]
        for key, value in config.get("macros", {}).items():
            command = command.replace("${" + key + "}", str(value))
        args = shlex.split(command)
        if args[0] != self.llama_binary or args.count("-c") != 1 or args.count("-m") != 1 or "--ctx-size" in args or "--alias" in args:
            raise Conflict("This launcher changed. Its context adapter needs verification.")
        if args[args.index("-c") + 1] != str(self.s.PROFILES[source]["context"]):
            raise Conflict("The qualified context no longer matches the launcher.")
        return entry, args

    @staticmethod
    def parallel_value(data, old, default):
        """Concurrent sequences for a Deck profile; llama.cpp shares the context window across them with a unified cache."""
        value = data.get("parallel", old.get("parallel", default) if old else default)
        if type(value) is not int or not 1 <= value <= 16:
            raise Conflict("Parallel requests must be a whole number from 1 to 16.")
        return value

    def profile_spec(self, data):
        model = data.get("model")
        old = self.db.get("profiles", model) if model else None
        source = old.get("sourceModel") if old else model
        if source:
            if set(data) - {"model", "context", "parallel"}: raise Conflict("Use context and parallel requests only when copying a qualified profile.")
            self.source_entry(source)
            context = data.get("context")
            base = self.s.PROFILES[source]
            if type(context) is not int or not 512 <= context <= base["context"]:
                raise Conflict("Choose a context from 512 to the qualified profile’s window.")
            ident = model if old else "deck-" + hashlib.sha256((source + ":" + str(context)).encode()).hexdigest()[:16]
            if not old and self.db.get("profiles", ident) and self.db.get("profiles", ident)["profile"]["context"] != context:
                ident = "deck-" + secrets.token_hex(8)
            name = (old["name"] if old else source + " · Personal context")
            parallel = self.parallel_value(data, old, 4)
            return {"id": ident, "name": name, "artifactId": None, "sourceModel": source, "engine": "llama.cpp", "parallel": parallel,
                    "profile": {**base, "context": context, "concurrency": parallel, "ttl": 0 if self.resident_models else 900, "diagnostic": True}}
        if model and not old: raise Conflict("Only a discovered profile can be edited.")
        if old:
            if set(data) - {"model", "context", "parallel", "maxImages", "loadFormat", "ninfer", "mlxRuntime"}: raise Conflict("Use the supported runtime settings when editing a profile.")
            data = {**old, "context": old["profile"]["context"], **data}
        artifact = self.db.get("artifacts", data.get("artifactId", ""))
        if not artifact:
            raise Conflict("Download this model before creating a profile.")
        engine = data.get("engine")
        formats = {"llama.cpp": "gguf", "vllm": "safetensors", "mlx": "mlx", "ninfer": "ninfer"}
        if engine not in formats or formats[engine] != artifact["format"]:
            raise Conflict("Choose llama.cpp for GGUF, vLLM for a safetensors snapshot, MLX for an MLX snapshot, or NInfer for a native artifact.")
        fleet = self.s.FLEET
        native_pack = any(f['name'] == 'ngram_table.bin' for f in artifact['files'])
        mlx_runtime = data.get('mlxRuntime', 'mlx-serve' if native_pack else 'mlx-vlm')
        if mlx_runtime not in ('mlx-vlm', 'mlx-serve') or engine != 'mlx' and 'mlxRuntime' in data:
            raise Conflict('Choose mlx-vlm or mlx-serve for an MLX profile.')
        if engine == 'mlx' and native_pack and mlx_runtime != 'mlx-serve':
            raise Conflict('This checkpoint uses an n-gram table and needs mlx-serve.')
        ninfer = deck_ninfer.settings(data.get('ninfer'), artifact) if engine == 'ninfer' else None
        if engine == 'ninfer':
            deck_ninfer.identity(artifact)
            holders = [t for t in artifact['destinations'] if fleet.by_id[t]['kind'] in NVIDIA_KINDS]
            machine = data.get('machine', holders[0] if holders else '')
            if machine not in holders:
                raise Conflict('Download this NInfer artifact to a Windows or Linux PC with the NInfer adapter installed.')
        elif engine == "mlx":
            if not fleet.standalone:
                raise Conflict("No Mac Studio is connected to Model Deck.")
            holders = [t for t in artifact["destinations"] if fleet.by_id[t]["kind"] == "mac-studio"]
            if not holders:
                raise Conflict("Download this model to " + " or ".join("the " + m["label"] for m in fleet.standalone) + " before creating an MLX profile.")
            machine = data.get("machine", holders[0])
            if machine not in holders:
                raise Conflict("This model is not on that Mac Studio. Choose " + " or ".join("the " + fleet.by_id[t]["label"] for t in holders) + ".")
        else:
            # llama.cpp runs on the head and on standalone Macs and PCs, vLLM on the head only; the head is preferred when it holds the copy.
            holders = sorted((t for t in artifact["destinations"] if t == "head" or engine == "llama.cpp" and "llama.cpp" in ENGINES.get(fleet.by_id.get(t, {}).get("kind"), ())),
                             key=lambda t: t != "head")
            if not holders:
                others = [m for m in fleet.standalone if "llama.cpp" in ENGINES[m["kind"]]] if engine == "llama.cpp" else []
                raise Conflict("Download this model to " + fleet.head["label"] + "".join(" or the " + m["label"] for m in others) + " before creating a profile.")
            machine = data.get("machine", holders[0])
            if machine not in holders:
                raise Conflict("This model is not on that machine. Choose " + " or ".join(fleet.by_id[t]["label"] for t in holders) + ".")
        if engine == "vllm" and not self.vllm_image:
            raise Conflict("The vLLM runtime is not configured on this machine.")
        if engine == 'mlx' and mlx_runtime == 'mlx-serve' and not fleet.by_id[machine].get('mlxServe'):
            raise Conflict('Install mlx-serve and configure mlxServe on this Mac before creating this profile.')
        context = data.get("context", 8192)
        if type(context) is not int or not 512 <= context <= 262144:
            raise Conflict("Context must be between 512 and 262,144 tokens.")
        capabilities = artifact_capabilities(self.metadata_root(artifact), artifact)
        maximum = capabilities["contextMax"]
        if context > maximum: raise Conflict(f"This model’s metadata limits context to {maximum:,} tokens.")
        name = data.get("name", artifact["repo"].split("/")[-1])
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise Conflict("Use a profile name of 1 to 100 characters.")
        cpu = data.get("cpu", False)
        if type(cpu) is not bool or cpu and engine != "llama.cpp":
            raise Conflict("CPU diagnostics are available for llama.cpp only.")
        fraction, eager = data.get("memoryFraction", 0.80), data.get("eager", False)
        if type(fraction) not in (float, int) or not 0.10 <= fraction <= 0.85 or type(eager) is not bool:
            raise Conflict("Choose a vLLM memory fraction from 0.10 to 0.85.")
        loader = data.get("loadFormat", "auto")
        # The default loader copies one tensor at a time; the Run:ai streamer reads
        # shards in parallel, which is what a 100 GiB checkpoint is waiting on. Older
        # images do not ship it, and naming a loader the image lacks fails at startup.
        if loader not in ("auto", "runai_streamer") or (loader != "auto" and engine != "vllm"):
            raise Conflict("Choose the default loader or the Run:ai streamer for a vLLM profile.")
        if loader == "runai_streamer" and not self.streaming_loader_seen:
            raise Conflict("This vLLM image does not include the Run:ai streamer. Use the maximum settings action, which checks the image first.")
        # The most images one prompt may carry. vLLM takes it at launch, so it
        # belongs to the profile rather than to a request.
        images = data.get("maxImages", 4)
        if type(images) is not int or not 1 <= images <= 64:
            raise Conflict("Choose an image limit from 1 to 64 images in one prompt.")
        # The default image limit and the machines that predate the registry stay out of the identity so profiles made before them keep their ID.
        # A copy on another Mac gets its own ID, so the same settings on two Macs are two profiles; so does a GGUF on the M3 Ultra, which came later.
        shape = (artifact["id"] + ":" + engine + ":" + str(context) + ":" + str(cpu) + ":" + str(fraction) + ":" + str(eager)
                 + ("" if images == 4 else ":" + str(images)) + ("" if loader == "auto" else ":" + loader)
                 + ("" if machine == "head" or machine == "m3-ultra" and engine == "mlx" else ":" + machine))
        if ninfer: shape += ':gpu:' + str(ninfer['device'])
        if engine == 'mlx' and mlx_runtime == 'mlx-serve': shape += ':mlx-serve'
        ident = "deck-" + hashlib.sha256(shape.encode()).hexdigest()[:16]
        if old: ident = old["id"]
        elif self.db.get("profiles", ident) and self.db.get("profiles", ident)["profile"]["context"] != context:
            ident = "deck-" + secrets.token_hex(8)
        size_gib = artifact["total"] / 1024**3
        recipe = recipes.usable(artifact)
        if recipe:
            if set(artifact['destinations']) != set(fleet.pair['members'] if fleet.pair else ()):
                raise Conflict('This runtime needs the verified model copy on both Sparks.')
            if cpu or fraction not in recipe['acceptedFractions'] or eager:
                raise Conflict(f"This two-Spark runtime uses {round(recipe['memoryFraction'] * 100)}% memory and its verified execution settings. Context can be changed.")
            # A saved row from an older launcher may carry another accepted fraction; the launcher's own is reported.
            fraction = recipe['memoryFraction']
            # The verified launcher sets these; a profile cannot change them.
            images, loader = recipe['maxImages'], "auto"
        head = fleet.head["memory"]
        if size_gib > head["weightsMaxGiB"] and engine != "mlx" and machine == "head":
            if not recipe:
                raise Conflict(f"This download is {size_gib:.0f} GiB, and a model on {fleet.head['label']} can be up to {head['weightsMaxGiB']:g} GiB. Choose a smaller quantization.")
        parallel = self.parallel_value(data, old, 1 if recipe and old else 4)
        if ninfer and parallel > 8:
            raise Conflict('NInfer supports 1 to 8 parallel requests.')
        if recipe and parallel > recipe['maxParallel']:
            raise Conflict(f"This two-Spark runtime supports up to {recipe['maxParallel']} parallel requests.")
        # MLX keeps the weights resident as read and adds a small cache; a Mac's budget caps it the way the head's caps a Spark profile.
        # A PC's llama.cpp maps the weights across its GPUs and RAM, which its helper reports together; a Mac's maps them into unified memory.
        memory = (min(fleet.by_id[machine]["memory"]["budgetGiB"], size_gib * 1.05 + 8) if engine == "mlx"
                  else size_gib * 1.05 + 4 if machine != "head"
                  else min(head["budgetGiB"], max(2, size_gib * 1.15 + (1.5 if fleet.head["kind"] == "linux-pc" else 4), fraction * head["totalGiB"] + 4 if engine == "vllm" else 0)))
        profile = {"context": context, "nodes": 1, "concurrency": parallel, "format": {"llama.cpp": "GGUF", "vllm": "Safetensors", "mlx": "MLX", "ninfer": "NInfer"}[engine],
                   "ttl": 0 if self.resident_models else 900, "memoryGiB": memory, "diagnostic": True, "machine": machine}
        row = {"id": ident, "name": name.strip(), "artifactId": artifact["id"], "engine": engine, "machine": machine, "profile": profile, "cpu": cpu, "memoryFraction": fraction, "eager": eager, "parallel": parallel, "maxImages": images, "loadFormat": loader, "vision": bool(capabilities.get('vision')), "toolParser": capabilities.get("toolParser") if capabilities.get("tools") else None}
        if engine == 'mlx': row['mlxRuntime'] = mlx_runtime
        if ninfer:
            row.update(ninfer=ninfer, vision=ninfer['vision'])
            profile.update(ninferDevice=ninfer['device'], ninferHostKvMiB=ninfer['hostKvMiB'], memoryGiB=30)
        if recipe:
            profile.update(nodes=2, memoryGiB=recipe['memoryGiB'])
            row['runtimeRecipe'] = recipe['id']
        return row

    def config_entry(self, row):
        if row.get('runtimeRecipe'):
            artifact = self.db.get('artifacts', row.get('artifactId', ''))
            recipe = recipes.usable(artifact)
            if not recipe or recipe['id'] != row['runtimeRecipe']:
                raise Conflict('The verified two-Spark runtime is missing or changed.')
            pair = self.s.FLEET.pair
            if set(artifact['destinations']) != set(pair['members'] if pair else ()):
                raise Conflict('This runtime needs the model copy on both Sparks.')
            launcher = shlex.quote(recipe['launcher'])
            context = row['profile']['context']
            parallel = self.parallel_value({}, row, 1)
            if parallel > recipe['maxParallel']:
                raise Conflict(f"This two-Spark runtime supports up to {recipe['maxParallel']} parallel requests.")
            entry = {'cmd': f"{launcher} start ${{PORT}} {context} {row['id']} {parallel}",
                     'cmdStop': launcher + ' stop', 'unloadTimeout': 120, 'ttl': 0 if self.resident_models else 900,
                     'name': row['name'] + ' · ' + str(context) + ' ctx'}
            return {'models': {row['id']: entry}, 'groups': {row['id']: {'swap': True, 'exclusive': not self.resident_models, 'members': [row['id']]}}}
        if row.get("sourceModel"):
            source, args = self.source_entry(row["sourceModel"])
            args[args.index("-c") + 1] = str(row["profile"]["context"])
            parallel = row.get("parallel", 1)
            if "-np" in args: args[args.index("-np") + 1] = str(parallel)
            elif "--parallel" in args: args[args.index("--parallel") + 1] = str(parallel)
            else: args += ["-np", str(parallel)]
            if parallel > 1 and not {"-kvu", "--kv-unified"} & set(args): args += ["-kvu"]
            if "--metrics" not in args: args += ["--metrics"]
            args += ["--alias", row["id"]]
            entry = {k: source[k] for k in ("env", "checkEndpoint", "unloadTimeout") if k in source}
            entry.update(cmd=" ".join(shlex.quote(a) if a != "${PORT}" else a for a in args), name=row["name"] + " · " + str(row["profile"]["context"]) + " ctx", ttl=0 if self.resident_models else 900)
            return {"models": {row["id"]: entry}, "groups": {row["id"]: {"swap": True, "exclusive": not self.resident_models, "members": [row["id"]]}}}
        artifact = self.db.get("artifacts", row["artifactId"])
        if row['engine'] == 'ninfer':
            return deck_ninfer.config_entry(row, artifact, self.s.FLEET.by_id[row['machine']], self.resident_models)
        if row["engine"] == "mlx":
            return self.mlx_entry(row, artifact)
        if row.get("machine", "head") != "head":
            return self.pc_entry(row, artifact)
        root = inside(self.root, artifact["id"])
        if not root.is_dir():
            raise Conflict("The downloaded model is missing from managed storage.")
        context = row["profile"]["context"]
        if row["engine"] == "llama.cpp":
            main = self.main_gguf(artifact)
            parallel = row.get("parallel", 1)
            args = [self.llama_binary, "-m", str(inside(root, main)), "--host", "127.0.0.1", "--port", "${PORT}",
                    "-c", str(context), "-np", str(parallel), "-ngl", "0" if row["cpu"] else "999", "--jinja", "--metrics"]
            if parallel > 1: args += ["-kvu"]
            projectors = [f['name'] for f in artifact['files'] if 'mmproj' in f['name'].lower() and f['name'].endswith('.gguf')]
            if len(projectors) == 1:
                args += ['--mmproj', str(inside(root, projectors[0]))]
                if row['cpu']: args += ['--no-mmproj-offload']
            if not row["cpu"]:
                args += ["--flash-attn", "on", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0"]
        else:
            args = ["/usr/bin/docker", "run", "--rm", "--name", row["id"], "--gpus", "all", "--network", "host",
                    "--ipc", "host", "-v", str(root) + ":/model:ro",
                    "-v", self.s.FLEET.head["folder"] + "-vllm-cache-" + hashlib.sha256(self.vllm_image.encode()).hexdigest()[:12] + ":/root/.cache",
                    "-v", self.s.FLEET.head["folder"] + "-vllm-cuda-" + hashlib.sha256(self.vllm_image.encode()).hexdigest()[:12] + ":/root/.nv/ComputeCache", self.vllm_image,
                    "python3", "-m", "vllm.entrypoints.openai.api_server", "--model", "/model", "--served-model-name", row["id"],
                    "--host", "127.0.0.1", "--port", "${PORT}", "--max-model-len", str(context), "--max-num-seqs", str(row.get("parallel", 1)),
                    "--gpu-memory-utilization", str(row.get("memoryFraction", 0.80)), "--no-enable-log-requests"]
            if row.get("loadFormat", "auto") != "auto": args += ["--load-format", row["loadFormat"]]
            if row.get("eager"): args.append("--enforce-eager")
            if row.get('toolParser') == 'hermes': args += ['--enable-auto-tool-choice', '--tool-call-parser', 'hermes']
            if row.get('vision'):
                args += ['--limit-mm-per-prompt', json.dumps({'image': row.get('maxImages', 4)})]
                # vLLM's Idefics3 adapter forces channels_last, but the Transformers
                # 5 fast processor converts PIL inputs to CHW first. Use its PIL path.
                if json_file(inside(root, 'config.json')).get('model_type') == 'idefics3':
                    args += ['--mm-processor-kwargs', json.dumps({'use_fast': False})]
        cmd = " ".join(shlex.quote(a) if a != "${PORT}" else a for a in args)
        entry = {"cmd": cmd, "name": row["name"] + " · " + str(context) + " ctx", "ttl": 0 if self.resident_models else 900}
        if row["engine"] == "vllm":
            entry["cmdStop"] = "/usr/bin/docker stop -t 20 " + row["id"]
            entry["unloadTimeout"] = 45
        return {"models": {row["id"]: entry}, "groups": {row["id"]: {"swap": True, "exclusive": not self.resident_models, "members": [row["id"]]}}}

    @staticmethod
    def main_gguf(artifact):
        main = next((f["name"] for f in artifact["files"] if f["name"].endswith(".gguf") and 'mmproj' not in f["name"].lower() and
                     (not re.search(r"-\d{5}-of-\d{5}\.gguf$", f["name"]) or "-00001-of-" in f["name"])), None)
        if not main:
            raise Conflict("The first GGUF shard is missing.")
        return main

    def pc_entry(self, row, artifact):
        """llama-server on a Windows PC or a Mac Studio, started and stopped by that machine's own llama-swap. The model
        is mapped from the machine's managed storage, and llama.cpp's fit chooses how many layers and experts the GPUs
        hold; a layer count set by hand switches that off, and the Windows driver then spills the rest into system memory
        until the cache allocation fails. On a Mac fit measures the Metal working set, which holds every layer of a model
        the profile's memory estimate admits."""
        machine = self.s.FLEET.by_id[row["machine"]]
        if machine["id"] not in artifact["destinations"]:
            raise Conflict(f"The downloaded model is missing from the {machine['label']}.")
        windows = machine["kind"] == "windows-pc"
        folder = machine["models"] + "/" + artifact["id"] + "/"
        context, parallel = row["profile"]["context"], row.get("parallel", 1)
        args = [machine["home"] + "/llama.cpp/llama-server" + (".exe" if windows else ""), "-m", folder + self.main_gguf(artifact), "--host", "127.0.0.1", "--port", "${PORT}",
                "-c", str(context), "-np", str(parallel), *(["-ngl", "0"] if row["cpu"] else ["--fit", "on"]), "--jinja", "--metrics"]
        if parallel > 1: args += ["-kvu"]
        projectors = [f['name'] for f in artifact['files'] if 'mmproj' in f['name'].lower() and f['name'].endswith('.gguf')]
        if len(projectors) == 1:
            args += ['--mmproj', folder + projectors[0]]
            if row['cpu']: args += ['--no-mmproj-offload']
        if not row["cpu"]:
            args += ["--flash-attn", "on", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0"]
        # llama-swap on Windows splits the command on spaces; registry paths carry none, and a file name with one is quoted.
        cmd = (" ".join('"' + a + '"' if " " in a else a for a in args) if windows
               else " ".join(shlex.quote(a) if a != "${PORT}" else a for a in args))
        entry = {"cmd": cmd, "name": row["name"] + " · " + str(context) + " ctx", "ttl": 0 if self.resident_models else 900}
        return {"models": {row["id"]: entry}, "groups": {row["id"]: {"swap": True, "exclusive": not self.resident_models, "members": [row["id"]]}}}

    def mlx_entry(self, row, artifact):
        """The configured MLX server, started and stopped by the Mac's own llama-swap."""
        mac = self.s.FLEET.by_id[row["machine"]]
        if mac["id"] not in artifact["destinations"]:
            raise Conflict(f"The downloaded model is missing from the {mac['label']}.")
        context = row["profile"]["context"]
        model_dir = mac["models"] + "/" + artifact["id"]
        if row.get('mlxRuntime', 'mlx-vlm') == 'mlx-serve':
            native = mac.get('mlxServe')
            if not native:
                raise Conflict('The mlx-serve runtime is not configured on this Mac.')
            args = [native["binary"], "--model", model_dir, "--serve", "--host", "127.0.0.1", "--port", "${PORT}",
                    "--ctx-size", str(context), "--max-concurrent", str(row.get("parallel", 1)),
                    "--max-tokens", str(self.s.MAX_OUTPUT), "--max-resident-models", "1", "--metrics",
                    "--mtp" if native["mtp"] else "--no-mtp"]
            cmd = " ".join(shlex.quote(a) if a != "${PORT}" else a for a in args)
            entry = {"cmd": cmd, "checkEndpoint": "/health", "useModelName": "mlx-serve",
                     "name": row["name"] + " with " + str(context) + " context", "ttl": 0 if self.resident_models else 900}
            return {"models": {row["id"]: entry}, "groups": {row["id"]: {"swap": True, "exclusive": not self.resident_models, "members": [row["id"]]}}}
        args = [mac["python"], "-m", "mlx_vlm.server", "--model", model_dir,
                "--host", "127.0.0.1", "--port", "${PORT}", "--max-num-seqs", str(row.get("parallel", 1)), "--max-tokens", str(self.s.MAX_OUTPUT)]
        # The server otherwise serves the checkpoint's full window; a smaller profile context caps its cache.
        if context < artifact_capabilities(self.metadata_root(artifact), artifact)["contextMax"]:
            args += ["--max-kv-size", str(context)]
        cmd = " ".join(shlex.quote(a) if a != "${PORT}" else a for a in args)
        # mlx_vlm takes the request's model field as a checkpoint to load, so llama-swap sends it the loaded path.
        entry = {"cmd": cmd, "env": ["HF_HUB_OFFLINE=1"], "checkEndpoint": "/health", "useModelName": model_dir,
                 "name": row["name"] + " · " + str(context) + " ctx", "ttl": 0 if self.resident_models else 900}
        return {"models": {row["id"]: entry}, "groups": {row["id"]: {"swap": True, "exclusive": not self.resident_models, "members": [row["id"]]}}}

    async def prepare_metadata(self, data):
        """A model that lives only on the Mac is described by a mirror of its metadata, refreshed before its profile is judged."""
        old = self.db.get("profiles", data["model"]) if data.get("model") else None
        artifact = self.db.get("artifacts", (old or data).get("artifactId") or "")
        if artifact:
            if artifact['format'] == 'ninfer':
                row = self.profile_spec(data)
                reading = await self.machine_helper(row['machine'], 'telemetry', timeout=10)
                if not reading.get('ninferAvailable'):
                    raise Conflict('Install the NInfer adapter on this PC before creating its profile.')
                if not any(c['index'] == row['ninfer']['device'] and '5090' in c.get('name', '') for c in reading.get('gpus', [])):
                    raise Conflict('Choose an RTX 5090 reported by this machine.')
                return
            await self.ensure_metadata(artifact)

    async def validate_config(self):
        await self.command(self.swap_binary, "-config", self.swap_config, "-config-dir", str(self.config_dir), "-validate",
                           failure="llama-swap rejected the runtime configuration")

    async def reload_config(self):
        await self.command("systemctl", "--user", "kill", "-s", "HUP", self.swap_unit, timeout=10, failure="llama-swap did not reload its configuration")
        self.s.RT.catalog_at = 0

    async def reload_after_rollback(self, ident):
        """Reload the restored configuration. Its failure is recorded, never raised: the owner needs the reason the
        change failed, and the restored files load on the next reload."""
        try:
            await self.reload_config()
        except (Conflict, TimeoutError) as exc:
            self.s.DB.audit("deck.rollback-failed", ident, str(exc) or "The reload timed out.")

    async def install_profile(self, data):
        row = self.profile_spec(data)
        ident = row["id"]
        if ident in self.s.PROFILES:
            raise Conflict("This ID is already part of the qualified catalog.")
        if row.get("machine", "head") != "head":
            return await self.install_remote_profile(row)
        self.config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.config_dir / (ident + ".yaml")
        previous = path.read_bytes() if path.exists() else None
        previous_row = self.db.get("profiles", ident)
        temp = path.with_suffix(".pending")
        generated = self.config_entry(row)
        runtime_name = generated["models"][ident]["name"]
        temp.write_text(json.dumps(generated, indent=2))
        temp.chmod(0o600)
        if previous == temp.read_bytes() and previous_row:
            temp.unlink()
            return
        os.replace(temp, path)
        try:
            await self.validate_config()
            self.db.put("profiles", ident, row)
            await self.reload_config()
            for _ in range(40):
                with contextlib.suppress(Exception):
                    self.s.RT.catalog_at = 0
                    if any(m["id"] == ident and m.get("name") == runtime_name for m in await self.s.catalog()):
                        if not previous_row and row.get("sourceModel"):
                            self.db.put("settings", "model:" + ident, {"parameters": self.defaults(row["sourceModel"])})
                        return
                await asyncio.sleep(0.25)
            raise Conflict("The runtime did not discover the new profile. The change was rolled back.")
        except BaseException:
            if previous is not None:
                path.write_bytes(previous)
            else:
                path.unlink(missing_ok=True)
            if previous_row:
                self.db.put("profiles", ident, previous_row)
            else:
                self.db.delete("profiles", ident)
            await self.reload_after_rollback(ident)
            raise

    async def install_remote_profile(self, row):
        """The machine's helper writes, validates and reloads; the head keeps the row only once that machine's catalog lists it."""
        ident, machine = row["id"], row["machine"]
        previous_row = self.db.get("profiles", ident)
        generated = self.config_entry(row)
        runtime_name = generated["models"][ident]["name"]
        content = json.dumps(generated, indent=2)
        written = await self.machine_helper(machine, "profile", ident, stdin={"content": content})
        previous = written.get("previous")
        if previous == content and previous_row:
            return
        try:
            self.db.put("profiles", ident, row)
            for _ in range(40):
                with contextlib.suppress(Exception):
                    self.s.RT.catalog_at = 0
                    if any(m["id"] == ident and m.get("name") == runtime_name for m in await self.s.catalog()):
                        return
                await asyncio.sleep(0.25)
            raise Conflict(f"The {self.s.FLEET.by_id[machine]['label']} runtime did not discover the new profile. The change was rolled back.")
        except BaseException:
            if previous_row:
                self.db.put("profiles", ident, previous_row)
            else:
                self.db.delete("profiles", ident)
            await self.machine_helper(machine, "profile", ident, stdin={"content": previous})
            raise

    async def remove_remote_profile(self, ident, row):
        machine = row["machine"]
        written = await self.machine_helper(machine, "profile", ident, stdin={"content": None})
        try:
            self.db.delete("profiles", ident)
            self.s.RT.catalog_at = 0
            for _ in range(40):
                data = await self.s.mac_json(self.s.FLEET.by_id[machine]["swapUrl"], "/v1/models", None)
                if data is not None and not any(m["id"] == ident for m in data.get("data", [])): return
                await asyncio.sleep(0.25)
            raise Conflict(f"The {self.s.FLEET.by_id[machine]['label']} runtime is still removing this profile. The change was rolled back.")
        except BaseException:
            self.db.put("profiles", ident, row)
            if written.get("previous") is not None:
                await self.machine_helper(machine, "profile", ident, stdin={"content": written["previous"]})
            raise

    async def remove_profile(self, ident):
        row = self.db.get("profiles", ident)
        if not row or not re.fullmatch(r"deck-[a-f0-9]{16}", ident):
            raise Conflict("Only Model Deck profiles can be removed here.")
        if row.get("machine", "head") not in self.s.FLEET.by_id:
            self.db.delete("profiles", ident)
            self.s.DB.audit("deck.forget-profile", ident, row["machine"] + " is no longer in the machine registry")
            return
        if row.get("machine", "head") != "head":
            return await self.remove_remote_profile(ident, row)
        path = self.config_dir / (ident + ".yaml")
        previous = path.read_bytes() if path.exists() else None
        path.unlink(missing_ok=True)
        try:
            await self.validate_config()
            self.db.delete("profiles", ident)
            await self.reload_config()
            for _ in range(40):
                data = await self.s.fetch_json(self.s.LLAMA, "/v1/models")
                if not any(m["id"] == ident for m in data.get("data", [])): return
                await asyncio.sleep(0.25)
            raise Conflict("The runtime is still removing this profile. The change was rolled back.")
        except BaseException:
            if previous is not None:
                path.write_bytes(previous)
            self.db.put("profiles", ident, row)
            await self.reload_after_rollback(ident)
            raise

    async def delete_artifact(self, ident, partial=False, destination=None):
        artifact = self.db.get("downloads" if partial else "artifacts", ident)
        if partial and (not artifact or artifact["status"] not in ("paused", "cancelled", "failed") or ident in self.download_tasks):
            raise Conflict("Stop the download before deleting its partial files.")
        if not artifact or not re.fullmatch(r"[a-f0-9]{24}", ident):
            raise Conflict("Downloaded model not found.")
        if not partial:
            from .storage import overlap
            protected, _ = self.protected_storage()
            if any(overlap(self.root.resolve() / ident, path) for path, _ in protected):
                raise Conflict("These files are used by a protected runtime profile.")
            download = self.db.get('downloads', ident)
            if ident in self.download_tasks or download and download['status'] in ('queued', 'downloading', 'verifying', 'pausing', 'cancelling'):
                raise Conflict("Stop the download before deleting a model copy.")
        # A copy's own profiles hold it; the partner's copy only backs the two-Spark runtime, whose profile is reviewed by storage.
        dependent = [r for r in self.db.all("profiles") if r.get("artifactId") == ident and (destination is None or r.get("machine", "head") == destination)]
        partner = self.s.FLEET.partner
        if not (partner and destination == partner["id"]) and dependent:
            raise Conflict("Remove runtime profiles before deleting this model.")
        targets = [destination] if destination else list(artifact["destinations"])
        if any(target not in artifact["destinations"] for target in targets): raise Conflict("This model copy is no longer available.")
        for target in targets:
            if target not in self.s.FLEET.by_id:
                shutil.rmtree(self.root / ".metadata" / ident, ignore_errors=True)
                self.s.DB.audit("deck.forget-copy", ident, target + " is no longer in the machine registry")
            else:
                await self.command(*self.transfer_command(target, "--delete", ident), timeout=60)
                if self.s.FLEET.by_id[target]["role"] == "standalone":
                    shutil.rmtree(self.root / ".metadata" / ident, ignore_errors=True)
            artifact["destinations"].remove(target)
            if artifact["destinations"]: self.db.put("downloads" if partial else "artifacts", ident, artifact)
            else: self.db.delete("downloads" if partial else "artifacts", ident)
            download = self.db.get("downloads", ident)
            if download:
                download["destinations"] = [t for t in download["destinations"] if t != target]
                download.get("targets", {}).pop(target, None)
                if download["destinations"]: self.db.put("downloads", ident, download)
                else: self.db.delete("downloads", ident)
        self.forget_disks()
