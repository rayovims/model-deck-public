"""Comfy admission never implicitly unloads inference; all runtimes are fake."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import support  # Guards process and host access for every server test.
from model_deck_server.comfy import Comfy
from model_deck_server.store import Conflict


class MemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.instance = {"id": "fixture-comfy", "machine": "head", "name": "Fixture", "workflows": [], "start": ["fixture-start"]}
        self.fleet = SimpleNamespace(by_id={"head": {"id": "head", "kind": "dgx-spark", "role": "head"}}, machines=[], partner=None)
        self.s = SimpleNamespace(FLEET=self.fleet, LLAMA="http://fixture-swap", OLLAMA=None,
            RT=SimpleNamespace(slots=asyncio.Condition(), requests={}),
            DB=SimpleNamespace(assert_operator=Mock(), audit=Mock()), lane_entries=lambda lane: {},
            fetch_json=AsyncMock(return_value={"running": []}), unload_machine=AsyncMock())
        self.deck = SimpleNamespace(s=self.s, studio=None, jobs=Mock(), command=AsyncMock())
        self.comfy = Comfy(self.deck, [self.instance])
        self.row = {"online": True, "running": 0, "queued": 0, "checkpoints": ["fixture.safetensors"]}
        self.comfy.probe = AsyncMock(return_value=self.row)
        self.comfy.call = AsyncMock(return_value={"prompt_id": "fixture-job"})
        self.comfy.save = Mock()
        self.comfy.public_job = lambda job: job
        self.data = {"prompt": {"1": {"class_type": "Fixture", "inputs": {}}}, "prompt_id": "fixture-job", "client_id": "fixture-client"}

    async def asyncTearDown(self):
        self.s.unload_machine.assert_not_awaited()

    async def test_empty_lane_submits_under_admission_and_releases_it(self):
        async def probe(base, path):
            self.assertEqual(len(self.s.RT.requests), 1)
            self.comfy.call.assert_not_awaited()
            return {"running": []}
        self.s.fetch_json.side_effect = probe
        await self.comfy.submit_external("fixture-comfy", self.data)
        self.assertEqual(self.comfy.call.call_args.args[2], "/prompt")
        self.assertTrue(self.comfy.busy("head"))
        self.assertFalse(self.s.RT.requests)
        self.deck.command.assert_not_awaited()

    async def test_loaded_model_refuses_without_upload_or_busy_marker(self):
        self.s.fetch_json.return_value = {"running": [{"model": "fixture-resident"}]}
        with self.assertRaisesRegex(Conflict, "Unload them explicitly"):
            await self.comfy.submit_external("fixture-comfy", self.data)
        self.comfy.call.assert_not_awaited()
        self.assertFalse(self.comfy.busy("head"))
        self.assertFalse(self.s.RT.requests)

    async def test_unreachable_and_malformed_runtime_fail_closed(self):
        for answer in (None, {}, {"running": None}, {"running": {}}, []):
            with self.subTest(answer=answer):
                self.s.fetch_json.return_value = answer
                with self.assertRaisesRegex(Conflict, "Could not confirm"):
                    await self.comfy.submit_external("fixture-comfy", self.data)
                self.assertFalse(self.s.RT.requests)
        self.s.fetch_json.side_effect = httpx.ConnectError("fixture offline")
        with self.assertRaisesRegex(Conflict, "Could not confirm"):
            await self.comfy.submit_external("fixture-comfy", self.data)
        self.comfy.call.assert_not_awaited()

    async def test_active_request_is_not_interrupted(self):
        self.s.lane_entries = lambda lane: {"active": {}}
        with self.assertRaises(Conflict):
            await self.comfy.submit_external("fixture-comfy", self.data)
        self.s.fetch_json.assert_not_awaited()
        self.comfy.call.assert_not_awaited()

    async def test_native_create_records_refusal_and_releases_admission(self):
        self.s.fetch_json.return_value = {"running": [{"model": "fixture"}]}
        with self.assertRaises(Conflict):
            await self.comfy.submit({"instance": "fixture-comfy", "workflow": "checkpoint", "checkpoint": "fixture.safetensors", "prompt": "fixture"})
        self.assertEqual(self.comfy.save.call_args.args[0]["status"], "failed")
        self.comfy.call.assert_not_awaited()
        self.assertFalse(self.s.RT.requests)
        self.assertFalse(self.comfy.busy("head"))

    async def test_partner_uses_pair_runtime_without_cleanup_commands(self):
        self.fleet.by_id["worker"] = {"id": "worker", "kind": "dgx-spark", "role": "partner"}
        self.instance["machine"] = "worker"
        await self.comfy.submit_external("fixture-comfy", self.data)
        self.s.fetch_json.assert_awaited_once_with("http://fixture-swap", "/running")
        self.deck.command.assert_not_awaited()

    async def test_standalone_checks_only_its_own_runtime(self):
        self.fleet.by_id["desktop"] = {"id": "desktop", "kind": "windows-pc", "role": "standalone", "swapUrl": "http://fixture-desktop"}
        self.instance["machine"] = "desktop"
        self.s.OLLAMA = "http://fixture-ollama"
        await self.comfy.submit_external("fixture-comfy", self.data)
        self.s.fetch_json.assert_awaited_once_with("http://fixture-desktop", "/running")

    async def test_ollama_resident_also_refuses(self):
        self.s.OLLAMA = "http://fixture-ollama"
        async def probe(base, path):
            return {"models": [{"name": "fixture"}]} if path == "/api/ps" else {"running": []}
        self.s.fetch_json.side_effect = probe
        with self.assertRaises(Conflict):
            await self.comfy.submit_external("fixture-comfy", self.data)
        self.comfy.call.assert_not_awaited()
        self.assertFalse(self.s.RT.requests)

    async def test_both_empty_runtimes_allow_submission(self):
        self.s.OLLAMA = "http://fixture-ollama"
        async def probe(base, path):
            return {"models": []} if path == "/api/ps" else {"running": []}
        self.s.fetch_json.side_effect = probe
        await self.comfy.submit_external("fixture-comfy", self.data)
        self.assertEqual(self.s.fetch_json.await_count, 2)

    async def test_offline_start_checks_memory_before_launching(self):
        self.comfy.probe.return_value = {**self.row, "online": False}
        self.s.fetch_json.return_value = {"running": [{"model": "fixture"}]}
        with self.assertRaises(Conflict):
            await self.comfy.control("fixture-comfy", "start")
        self.deck.command.assert_not_awaited()
        self.assertFalse(self.s.RT.requests)

    async def test_empty_lane_can_start_and_online_start_is_a_noop(self):
        await self.comfy.control("fixture-comfy", "start")
        self.s.fetch_json.assert_not_awaited()
        self.deck.command.assert_not_awaited()
        self.comfy.probe.return_value = {**self.row, "online": False}
        await self.comfy.control("fixture-comfy", "start")
        self.deck.command.assert_awaited_once_with("fixture-start", timeout=20)
        self.assertFalse(self.s.RT.requests)

    async def test_cancelled_probe_releases_admission_without_submission(self):
        self.s.fetch_json.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.comfy.submit_external("fixture-comfy", self.data)
        self.assertFalse(self.s.RT.requests)
        self.comfy.call.assert_not_awaited()
