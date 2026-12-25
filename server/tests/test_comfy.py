"""ComfyUI contract tests using an in-process HTTP transport; no fleet access."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, MODEL, PC
from model_deck_server.comfy_models import LTX_NODES, catalog, ltx_graph
from model_deck_server.comfy import Comfy, checkpoint_graph, parameters, settings
from model_deck_server.config import ConfigError
from model_deck_server.store import Conflict
from model_deck_server.studio import StudioError


class ComfyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        support.configure(Path(self.tmp.name), machines=[PC], groups=[], resident=True)
        self.queue = []; self.history = {}; self.offline = False; self.sent = []
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))
        s.RT.http = self.client
        self.deck = s.deck_runtime()
        self.instance = {"id": "fixture-comfy", "name": "Fixture ComfyUI", "machine": PC["id"], "url": "http://fixture.invalid:8188",
                         "start": ["fixture-service", "start"], "stop": ["fixture-service", "stop"], "workflows": []}
        self.comfy = Comfy(self.deck, [self.instance])
        self.comfy.instances = {self.instance["id"]: self.instance}
        self.deck.comfy = self.comfy
        self.deck.command = AsyncMock()

    def answer(self, request):
        self.sent.append((request.method, request.url.path, json.loads(request.content) if request.content else None))
        if self.offline:
            raise httpx.ConnectError("fixture offline")
        path = request.url.path
        if path == "/running":
            return httpx.Response(200, json={"running": []})
        if path == "/api/ps":
            return httpx.Response(200, json={"models": []})
        if path == "/system_stats":
            return httpx.Response(200, json={"system": {"comfyui_version": "fixture"}, "devices": [{"name": "Fixture GPU", "type": "cuda", "vram_free": 12, "torch_vram_total": 8}]})
        if path == "/queue":
            return httpx.Response(200, json={"queue_running": self.queue, "queue_pending": []})
        if path == "/object_info":
            return httpx.Response(200, json={"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["fixture.safetensors"]]}}}})
        if path == "/prompt":
            data = json.loads(request.content)
            self.queue = [[0, data["prompt_id"], {}, {}, []]]
            return httpx.Response(200, json={"prompt_id": data["prompt_id"]})
        if path.startswith("/history/"):
            return httpx.Response(200, json=self.history)
        if path == "/free":
            return httpx.Response(200)
        if path == "/view":
            return httpx.Response(200, content=b"fixture image", headers={"content-type": "image/png"})
        return httpx.Response(404)

    async def asyncTearDown(self):
        await self.deck.close()
        await self.client.aclose()
        self.tmp.cleanup()

    def body(self, **changes):
        return {"instance": "fixture-comfy", "workflow": "checkpoint", "checkpoint": "fixture.safetensors", "prompt": "Fixture image", **changes}

    async def test_external_workflow_uses_admission_and_retains_client_identity(self):
        payload = {"prompt": checkpoint_graph(parameters(self.body()), "fixture.safetensors"),
                   "prompt_id": "fixture-prompt", "client_id": "fixture-studio"}
        s.RT.requests["llm"] = {"machine": PC["id"], "model": "fixture", "cold": False}
        with self.assertRaises(Conflict):
            await self.comfy.submit_external("fixture-comfy", payload)
        self.assertFalse(any(p == "/prompt" for _, p, _ in self.sent))
        s.RT.requests.clear()
        reply = await self.comfy.submit_external("fixture-comfy", payload)
        self.assertEqual(reply["prompt_id"], "fixture-prompt")
        self.assertIn(("POST", "/prompt", payload), self.sent)
        self.assertTrue(self.comfy.busy(PC["id"]))
        self.assertFalse(s.RT.requests)
        self.assertEqual(self.comfy.jobs(), [])  # Studio owns its own journal.

    async def test_external_workflow_rejects_invalid_graph_and_identifiers(self):
        for data in ({}, {"prompt": []}, {"prompt": {"1": {}}, "prompt_id": "bad/path", "client_id": "x"}):
            with self.assertRaises(Conflict):
                await self.comfy.submit_external("fixture-comfy", data)

    async def test_discovery_memory_and_outage(self):
        index = await self.comfy.index()
        row = index["instances"][0]
        self.assertEqual(row["devices"][0]["torch_vram_total"], 8)
        self.assertEqual(row["checkpoints"], ["fixture.safetensors"])
        self.assertTrue(row["online"])
        self.offline = True
        row = (await self.comfy.index())["instances"][0]
        self.assertFalse(row["online"])
        self.assertIsNone(row["running"])
        self.assertNotIn("url", row)
        self.assertNotIn("start", row)

    async def test_submission_reconnect_history_and_scoped_media(self):
        reply = await self.comfy.submit(self.body(seed=7))
        self.assertEqual(reply["status"], "queued")
        self.assertTrue(self.comfy.busy(PC["id"]))
        self.assertFalse(self.comfy.busy("head"))
        self.assertFalse(s.RT.requests)
        raw = self.deck.db.get("image_jobs", reply["id"])
        self.assertNotIn("Fixture image", json.dumps(raw))
        job = self.comfy.jobs()[0]
        self.history = {job["promptId"]: {"status": {"completed": True}, "outputs": {"7": {"images": [{"filename": "fixture.png", "subfolder": "", "type": "output"}]}}}}
        self.queue = []
        replacement = Comfy(self.deck, [self.instance])
        replacement.instances = self.comfy.instances
        index = await replacement.index()
        self.assertEqual(index["jobs"][0]["status"], "completed")
        self.assertEqual(index["jobs"][0]["seed"], 7)
        self.assertEqual(len(index["jobs"][0]["images"]), 1)
        response = await replacement.media(reply["id"], 0)
        self.assertEqual(response.body, b"fixture image")
        with self.assertRaises(StudioError):
            await replacement.media(reply["id"], 1)

    async def test_busy_queue_refuses_stop_unload_and_model_changes(self):
        await self.comfy.submit(self.body())
        for action in ("stop", "free"):
            with self.assertRaises(Conflict):
                await self.comfy.control("fixture-comfy", action)
        with self.assertRaises(Conflict):
            await self.comfy.refuse(PC["id"])
        await self.comfy.refuse("head")
        self.deck.command.assert_not_awaited()
        self.offline = True
        with self.assertRaises(Conflict):
            await self.comfy.refuse(PC["id"])

    async def test_a_loaded_model_does_not_wait_for_a_port_that_never_answers(self):
        """A Windows PC drops what is sent to a closed port, so every request to its model waited the 3 seconds a probe has."""
        answered, queue = asyncio.Event(), []

        async def silent(request):
            if request.url.host != "silent.invalid":
                return self.answer(request)
            await answered.wait()
            if not queue:
                raise httpx.ConnectTimeout("fixture")
            return httpx.Response(200, json={"system": {}, "devices": [], "queue_running": queue, "queue_pending": []})
        await self.client.aclose()
        self.client = s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(silent))
        port = {"id": "head-8188", "machine": "head", "name": "ComfyUI port 8188", "url": "http://silent.invalid:8188", "workflows": []}
        self.comfy.instances[port["id"]] = port
        self.comfy.rows[port["id"]] = {"id": port["id"], "machine": "head", "online": False}
        with patch.object(s, "running", AsyncMock(return_value=[MODEL])):
            for _ in range(2):
                ident, _ = await asyncio.wait_for(s.enter_request(MODEL), 1)
                await s.finish_request(ident)
            queue.append([0, "prompt", {}, {}, []])  # ComfyUI starts and is given work.
            answered.set()
            while self.comfy.asking:
                await asyncio.sleep(0)
            with self.assertRaisesRegex(Conflict, "ComfyUI has running or queued work"):
                await s.enter_request(MODEL, wait=False)

    async def test_a_model_unloaded_during_a_slow_probe_is_loaded_as_any_other(self):
        """A ComfyUI that answered last time is waited for, up to 3 seconds. A model that went meanwhile was still taken for a
        loaded one, so its load skipped the memory check, left Ollama's models in memory and showed no loading."""
        asked, answered, loaded = asyncio.Event(), asyncio.Event(), [MODEL]

        async def slow(request):
            asked.set()
            await answered.wait()
            return self.answer(request)

        async def running(ready=False, lane=None): return list(loaded)
        await self.deck.close()
        support.configure(Path(self.tmp.name), resident=True)  # Both Sparks, which this model runs across.
        await self.client.aclose()
        self.client = s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(slow))
        self.deck = s.deck_runtime()
        self.deck.comfy = self.comfy = Comfy(self.deck, [])
        port = {"id": "head-8188", "machine": "head", "name": "ComfyUI port 8188", "url": "http://slow.invalid:8188", "workflows": []}
        self.comfy.instances = {port["id"]: port}
        self.comfy.rows = {port["id"]: {"id": port["id"], "machine": "head", "online": True}}
        with patch.object(s, "running", running), patch.object(s, "clear_other_domain", AsyncMock()) as cleared:
            entering = asyncio.create_task(s.enter_request(MODEL))
            await asyncio.wait_for(asked.wait(), 1)
            loaded.clear()
            answered.set()
            ident, _ = await asyncio.wait_for(entering, 1)
            self.assertTrue(s.RT.requests[ident]["cold"])
            cleared.assert_awaited_once_with("llama")
            await s.finish_request(ident)

    async def test_a_load_waits_for_every_port(self):
        self.comfy.rows["fixture-comfy"] = {"id": "fixture-comfy", "machine": PC["id"], "online": False}
        self.queue = [[0, "prompt", {}, {}, []]]
        with self.assertRaises(Conflict):
            await self.comfy.refuse(PC["id"])

    async def test_idle_unload_and_service_control(self):
        await self.comfy.control("fixture-comfy", "free")
        self.assertIn(("POST", "/free", {"unload_models": True, "free_memory": True}), self.sent)
        await self.comfy.control("fixture-comfy", "stop")
        self.deck.command.assert_awaited_once_with("fixture-service", "stop", timeout=20)
        self.deck.command.reset_mock()
        await self.comfy.control("fixture-comfy", "start")
        self.deck.command.assert_not_awaited()  # Already running.

    async def test_active_lane_and_recovery_refuse_mutations(self):
        s.RT.requests["fixture"] = {"machine": PC["id"], "model": "fixture"}
        with self.assertRaises(Conflict):
            await self.comfy.submit(self.body())
        s.RT.requests.clear()
        s.DB.set_setting("quarantine", "1")
        with self.assertRaises(Conflict):
            await self.comfy.submit(self.body())
        with self.assertRaises(Conflict):
            await self.comfy.control("fixture-comfy", "stop")

    async def test_submission_disconnect_is_durable_and_not_retried(self):
        original = self.answer
        def drop(request):
            if request.url.path == "/prompt":
                original(request)  # Accepted, but the connection ended before reply.
                raise httpx.ReadError("fixture lost reply")
            return original(request)
        await self.client.aclose()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(drop))
        s.RT.http = self.client
        with self.assertRaises(StudioError):
            await self.comfy.submit(self.body())
        self.assertEqual(self.comfy.jobs()[0]["status"], "unknown")
        self.assertFalse(s.RT.requests)
        index = await self.comfy.index()
        self.assertEqual(index["jobs"][0]["status"], "running")
        self.assertEqual(sum(path == "/prompt" for _, path, _ in self.sent), 1)

    async def test_missing_job_is_unknown_not_completed(self):
        await self.comfy.submit(self.body())
        self.queue = []
        index = await self.comfy.index()
        self.assertEqual(index["jobs"][0]["status"], "unknown")
        self.assertEqual(index["jobs"][0]["images"], [])

    async def test_failure_and_no_image_outputs(self):
        await self.comfy.submit(self.body())
        job = self.comfy.jobs()[0]
        self.history[job["promptId"]] = {"status": {"status_str": "error"}}
        result = await self.comfy.update(job)
        self.assertEqual(result["status"], "failed")
        self.assertIn("workflow", result["error"])

    async def test_owner_auth_and_route_allowlist(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url="http://fixture:9410") as api:
            response = await api.get("/bridge/model-deck/images")
            self.assertEqual(response.status_code, 401)
            self.assertFalse(self.sent)
            api.headers["Authorization"] = "Bearer " + support.API_KEY
            self.assertEqual((await api.get("/bridge/model-deck/images")).status_code, 200)
            self.assertEqual((await api.get("/bridge/model-deck/images/instances/fixture-comfy/prompt")).status_code, 404)
            bad = await api.post("/bridge/model-deck/images/jobs", json=self.body(instance=[]))
            self.assertEqual(bad.status_code, 409)

    async def test_service_does_not_lock_other_lanes(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def command(*args, **kwargs):
            entered.set()
            await release.wait()
        self.deck.command = command
        task = asyncio.create_task(self.comfy.control("fixture-comfy", "stop"))
        await asyncio.wait_for(entered.wait(), 1)
        try:
            async with asyncio.timeout(1):
                async with s.RT.slots:
                    self.assertFalse(s.lane_entries("head"))
                    self.assertTrue(s.lane_entries(PC["id"]))
        finally:
            release.set()
            await task
        self.assertFalse(s.RT.requests)

    async def test_rejected_workflow_is_failed_not_unknown(self):
        original = self.answer
        def reject(request):
            if request.url.path == "/prompt":
                return httpx.Response(400, json={"error": {"message": "fixture missing model"}})
            return original(request)
        await self.client.aclose()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(reject))
        s.RT.http = self.client
        with self.assertRaises(StudioError) as rejected:
            await self.comfy.submit(self.body())
        self.assertEqual(rejected.exception.status, 422)
        self.assertEqual(self.comfy.jobs()[0]["status"], "failed")
        self.assertFalse(s.RT.requests)

    async def test_cpu_totals_are_not_attributed_to_comfy(self):
        original = self.answer
        def cpu(request):
            if request.url.path == "/system_stats":
                return httpx.Response(200, json={"system": {}, "devices": [{"name": "CPU", "type": "cpu", "vram_total": 100, "torch_vram_total": 100}]})
            return original(request)
        await self.client.aclose()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(cpu))
        s.RT.http = self.client
        row = await self.comfy.probe(self.instance)
        self.assertTrue(row["online"])
        self.assertNotIn("torch_vram_total", row["devices"][0])

    async def test_media_redirect_is_never_followed(self):
        job = {"id": "a"*24, "instance": "fixture-comfy", "outputs": [{"filename": "fixture.png", "type": "output"}]}
        self.comfy.save(job)
        requests = []
        def redirect(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={"location": "http://other.invalid/private"})
        await self.client.aclose()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(redirect))
        s.RT.http = self.client
        with self.assertRaises(StudioError):
            await self.comfy.media(job["id"], 0)
        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0].startswith("http://fixture.invalid:8188/view?"))

    async def test_builtin_video_catalog_submission_and_history(self):
        info = {name: {} for name in LTX_NODES}
        info["CheckpointLoaderSimple"] = {"input": {"required": {"ckpt_name": [["fixture-ltx2.safetensors", "unknown.safetensors", "fixture-sdxl.safetensors"]]}}}
        info["LTXAVTextEncoderLoader"] = {"input": {"required": {"text_encoder": ["COMBO", {"options": ["gemma_3_12b.safetensors"]}]}}}
        models = catalog(info)
        self.assertEqual([m["kind"] for m in models], ["video", "image"])
        missing = {k: v for k, v in info.items() if k != "LTXVConcatAVLatent"}
        self.assertEqual([m["kind"] for m in catalog(missing)], ["image"])
        self.comfy.model_info[self.instance["id"]] = (__import__("time").time(), info)
        body = {"instance": self.instance["id"], "model": models[0]["id"], "prompt": "Fixture video", "frames": 49, "width": 512, "height": 512, "seed": 9}
        reply = await self.comfy.submit(body)
        self.assertEqual(reply["kind"], "video")
        graph = next(data["prompt"] for method, path, data in self.sent if path == "/prompt")
        self.assertEqual(graph["5"]["inputs"]["length"], 49)
        self.assertEqual(graph["19"]["inputs"]["codec"], "h264")
        job = self.comfy.jobs()[0]
        self.history[job["promptId"]] = {"status": {"completed": True}, "outputs": {"19": {"images": [{"filename": "fixture.mp4", "type": "output", "subfolder": "ModelDeck/video"}]}}}
        done = self.comfy.public_job(await self.comfy.update(job))
        self.assertEqual(done["images"], [])
        self.assertEqual(done["media"][0]["kind"], "video")
        self.assertEqual(done["status"], "completed")
        with self.assertRaises(Conflict):
            await self.comfy.submit({**body, "model": "not-installed"})
        with self.assertRaises(Conflict):
            await self.comfy.submit({**body, "image": {"name": "bad", "dataUrl": "https://private.invalid"}})
        for frames in (0, 50, 129, True):
            with self.assertRaises(Conflict):
                parameters({**body, "frames": frames})

    async def test_video_range_and_output_scoping(self):
        job = {"id": "b"*24, "instance": self.instance["id"], "outputs": [{"filename": "fixture.mp4", "type": "output"}]}
        self.comfy.save(job)
        captured = []
        def answer(request):
            captured.append(request)
            return httpx.Response(206, content=b"1234", headers={"Content-Type": "video/mp4", "Content-Range": "bytes 0-3/100", "Accept-Ranges": "bytes"})
        await self.client.aclose()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(answer)); s.RT.http = self.client
        reply = await self.comfy.media(job["id"], 0, "bytes=0-3")
        self.assertEqual(reply.status_code, 206)
        self.assertEqual(reply.headers["content-range"], "bytes 0-3/100")
        self.assertEqual(captured[0].headers["range"], "bytes=0-3")
        self.assertEqual(dict(captured[0].url.params), {"filename": "fixture.mp4", "type": "output"})
        with self.assertRaises(StudioError):
            await self.comfy.media(job["id"], 0, "bytes=0-3,10-20")
        with self.assertRaises(StudioError):
            await self.comfy.media(job["id"], 1)
        self.assertEqual(len(captured), 1)

    async def test_starting_image_upload_is_scoped_and_rejects_redirects(self):
        image = {"name": "fixture.png", "dataUrl": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII="}
        import re
        seen = []
        def upload(request):
            seen.append(request)
            filename = re.search(rb'filename="(ModelDeck-input-[a-f0-9]+.png)"', request.content)[1].decode()
            return httpx.Response(200, json={"name": filename, "type": "input", "subfolder": ""})
        await self.client.aclose()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(upload)); s.RT.http = self.client
        name = await self.comfy.upload(self.instance, image)
        self.assertRegex(name, r"^ModelDeck-input-[a-f0-9]{32}\.png$")
        self.assertEqual(seen[0].url.path, "/upload/image")
        graph = ltx_graph(parameters(self.body()), {"checkpoint": "fixture-ltx2", "textEncoder": "fixture-gemma"}, name)
        self.assertEqual(graph["20"]["inputs"]["image"], name)
        self.assertEqual(graph["8"]["inputs"]["video_latent"], ["21", 0])
        await self.client.aclose()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "http://other.invalid"}))); s.RT.http = self.client
        with self.assertRaises(StudioError):
            await self.comfy.upload(self.instance, image)

    async def test_storage_cache_and_partial_failures(self):
        self.instance["storage"] = ["fixture-helper"]
        self.deck.command.return_value = json.dumps({"groups": [{"name": "Models", "bytes": 123, "files": 2}], "complete": True})
        await self.comfy.storage(self.instance)
        await self.comfy.storage(self.instance)
        self.deck.command.assert_awaited_once()
        row = self.comfy.storage_rows[self.instance["id"]]
        self.assertEqual(row["groups"][0]["bytes"], 123)
        row["checkedAt"] = 0
        self.deck.command.return_value = "bad JSON"
        await self.comfy.storage(self.instance)
        failed = self.comfy.storage_rows[self.instance["id"]]
        self.assertEqual(failed["groups"], [])
        self.assertIn("could not be read", failed["problem"])

    def test_validation_and_graph(self):
        for changes in ({"width": 257}, {"seed": True}, {"steps": 101}, {"prompt": " "}, {"url": "http://evil.invalid"}):
            with self.assertRaises(Conflict):
                parameters(self.body(**changes))
        graph = checkpoint_graph(parameters(self.body(seed=9)), "fixture.safetensors")
        self.assertEqual(graph["5"]["inputs"]["seed"], 9)
        self.assertEqual(graph["4"]["inputs"]["batch_size"], 1)
        for name, folder in (("../x.png", ""), ("x.png", "../private"), ("x.png", "/etc"), ("..", "")):
            self.assertFalse(Comfy.valid_image({"filename": name, "subfolder": folder, "type": "output"}))
        self.assertFalse(Comfy.valid_image({"filename": "x.png", "type": "input"}))
        with self.assertRaises(ConfigError):
            settings([{**self.instance, "start": "shell command"}], s.FLEET)
        with self.assertRaises(ConfigError):
            settings([{**self.instance, "url": "http://user:password@fixture.invalid"}], s.FLEET)
        self.assertEqual(settings([self.instance], s.FLEET)[0]["id"], "fixture-comfy")
