import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer
from pathlib import Path

import support  # noqa: F401  (the run's process guard: tests/support.py)
from model_deck_server.store import Store

SERVER = Path(__file__).resolve().parents[1]
KEY = 'deck-key-0123456789abcdef'


class FakeServer:
    """Serves /bridge/model-deck/state from self.deck and records POSTs."""

    def __init__(self):
        self.deck = {}
        self.posts = []
        self.load_status = 202
        self.refused = {}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.headers.get('Authorization') != 'Bearer ' + KEY: return self.reply(404, {})
                self.reply(200, fake.deck)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
                path = self.path.removeprefix('/bridge/model-deck/')
                fake.posts.append((path, body))
                if path == 'models/load':
                    if body['model'] in fake.refused:
                        return self.reply(409, {'error': {'message': fake.refused[body['model']]}})
                    if fake.load_status == 409:
                        return self.reply(409, {'error': {'message': 'A request is running on Spark 1.'}})
                    return self.reply(fake.load_status, {'id': 'op', 'status': 'running'})
                self.reply(202, {})

        # HTTPServer would resolve its own name, which takes seconds on some Macs.
        self.server = ThreadingTCPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'


def machine(ident, online=True, power=None):
    return {'id': ident, 'online': online, **({'power': power} if power else {})}


def model(ident, where, status='unloaded'):
    return {'id': ident, 'machine': where, 'status': status}


LANES = [{'id': 'head', 'machines': ['head', 'worker'], 'held': False},
         {'id': 'm3-ultra', 'machines': ['m3-ultra'], 'held': False},
         {'id': 'dual-5090', 'machines': ['dual-5090'], 'held': False}]
PC_POWER = {'control': True, 'state': 'awake'}


class RecoverTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeServer()
        self.addCleanup(self.fake.server.shutdown)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        port = self.fake.server.server_address[1]
        (self.dir / 'catalog.json').write_text('{"models": {}}')
        (self.dir / 'config.json').write_text(json.dumps({
            'server': {'api': {'host': '127.0.0.1', 'port': port}, 'stateDir': str(self.dir / 'state'),
                       'publicApiBase': 'http://192.0.2.10:9292/v1'},
            'machines': [{'id': 'head', 'name': 'Head', 'label': 'Head', 'kind': 'dgx-spark', 'role': 'head'}]}))
        self.boot('boot-1')

    def boot(self, ident):
        (self.dir / 'boot_id').write_text(ident + '\n')

    def serving(self, spark='qwen', pc='pc-qwen', m3_online=True, pc_online=True, extra=()):
        models = [model('qwen', 'head'), model('glm', 'head'), model('pc-qwen', 'dual-5090'), *extra]
        for m in models:
            if m['id'] in (spark, pc): m['status'] = 'ready'  # llama-swap's word, passed through
        self.fake.deck = {
            'machines': [machine('head'), machine('worker'), machine('m3-ultra', m3_online),
                         machine('dual-5090', pc_online, {**PC_POWER, 'state': 'awake' if pc_online else 'asleep'})],
            'models': models, 'lanes': [dict(l) for l in LANES], 'operations': [], 'loading': None, 'locked': False}

    def run_once(self):
        out = subprocess.run([sys.executable, '-m', 'model_deck_server.recover', '--config', str(self.dir / 'config.json'),
                              '--boot-id', str(self.dir / 'boot_id')], capture_output=True, text=True, timeout=30, cwd=SERVER,
                             env={'MODEL_DECK_API_KEY': KEY, 'HOME': str(self.dir)})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn(KEY, out.stdout + out.stderr)
        return out.stdout

    def saved(self):
        return json.loads((self.dir / 'state' / 'fleet-recover.json').read_text())

    def loads(self):
        return [body['model'] for path, body in self.fake.posts if path == 'models/load']

    def power_cut(self):
        self.serving()
        self.run_once()
        self.boot('boot-2')
        self.serving(spark=None, pc=None, pc_online=False)

    def test_steady_state_remembers_models_and_loads_nothing(self):
        self.serving()
        self.run_once()
        self.run_once()
        self.assertEqual(self.fake.posts, [])
        self.assertEqual(self.saved()['lanes']['head'], {'online': True, 'models': ['qwen']})
        self.assertEqual(self.saved()['lanes']['dual-5090'], {'online': True, 'models': ['pc-qwen']})

    def test_an_owner_unload_is_not_undone(self):
        self.serving()
        self.run_once()
        self.serving(spark=None)
        self.run_once()
        self.run_once()
        self.assertEqual(self.loads(), [])
        self.assertEqual(self.saved()['lanes']['head']['models'], [])

    def test_a_head_reboot_reloads_the_spark_model_and_wakes_the_pc(self):
        self.power_cut()
        out = self.run_once()
        self.assertIn('the head rebooted; restoring qwen on head, pc-qwen on dual-5090', out)
        self.assertEqual(self.fake.posts[0], ('machines/dual-5090/wake', {}))
        self.assertEqual(self.loads(), ['qwen'])
        self.serving(spark=None, pc=None, pc_online=False)
        self.fake.deck['loading'] = {'model': 'qwen'}
        self.run_once()
        self.assertEqual(self.loads(), ['qwen'])
        self.assertEqual([p for p, _ in self.fake.posts].count('machines/dual-5090/wake'), 1)
        self.serving(spark='qwen', pc=None, pc_online=True)
        self.fake.deck['models'][2]['status'] = 'unloaded'
        out = self.run_once()
        self.assertIn('head is restored', out)
        self.assertEqual(self.loads(), ['qwen', 'pc-qwen'])
        self.serving()
        out = self.run_once()
        self.assertIn('dual-5090 is restored', out)
        self.assertEqual(self.saved()['restore'], {})
        self.run_once()
        self.assertEqual(self.loads(), ['qwen', 'pc-qwen'])

    def test_a_machine_that_was_already_off_is_neither_woken_nor_loaded(self):
        self.serving(pc_online=False)
        self.fake.deck['models'] = self.fake.deck['models'][:2]
        self.fake.deck['models'][0]['status'] = 'loaded'
        self.run_once()
        self.boot('boot-2')
        self.serving(spark=None, pc=None, pc_online=False)
        self.run_once()
        self.assertNotIn('machines/dual-5090/wake', [p for p, _ in self.fake.posts])
        self.assertEqual(self.saved()['restore'].keys(), {'head'})

    def test_a_busy_lane_waits_without_spending_an_attempt(self):
        self.power_cut()
        self.fake.load_status = 409
        out = self.run_once()
        self.assertIn('waiting to load qwen on head: A request is running on Spark 1.', out)
        self.assertEqual(self.saved()['restore']['head']['attempts'], {})

    def test_a_model_listed_unavailable_waits_and_the_next_lane_is_restored(self):
        self.power_cut()
        self.serving(spark=None, pc=None)
        reason = "DS4 is not installed on Head, so this model can't start there. Install it, or choose another model."
        self.fake.deck['models'][0].update(available=False, unavailableReason=reason)
        out = self.run_once()
        self.assertIn(f'waiting to load qwen on head: {reason}', out)
        self.assertEqual(self.loads(), ['pc-qwen'])
        self.assertIn('qwen', self.saved()['restore']['head']['models'])

    def test_a_refused_load_on_one_lane_does_not_hold_the_next(self):
        self.power_cut()
        self.serving(spark=None, pc=None)
        self.fake.refused['qwen'] = "Head is on, but its model runtime is not answering, so its models can't load until it does."
        out = self.run_once()
        self.assertIn("waiting to load qwen on head: Head is on, but its model runtime is not answering", out)
        self.assertEqual(self.loads(), ['qwen', 'pc-qwen'])
        self.assertEqual(self.saved()['restore']['head']['attempts'], {})

    def test_three_failed_loads_give_up_on_that_model(self):
        self.power_cut()
        self.fake.load_status = 500
        for _ in range(4): out = self.run_once()
        self.assertEqual(self.loads().count('qwen'), 3)
        self.assertIn('qwen failed to load 3 times on head; skipped', out)
        self.assertNotIn('head', self.saved()['restore'])

    def test_a_model_the_owner_loads_after_the_boot_cancels_that_lane(self):
        self.power_cut()
        self.serving(spark='glm', pc=None, pc_online=False)
        out = self.run_once()
        self.assertIn('head is serving a model loaded since the boot; its restore is cancelled', out)
        self.assertNotIn('qwen', self.loads())

    def test_a_model_the_owner_unloads_after_the_boot_is_not_loaded_again(self):
        guard = Store(self.dir / 'state' / 'guard.sqlite')
        guard.execute('INSERT INTO audit(at,action,subject,detail) VALUES(?,?,?,?)', (int(time.time()) - 86400, 'deck.control-completed', 'qwen', 'unload'))
        self.power_cut()
        self.run_once()
        self.assertEqual(self.loads(), ['qwen'])  # An unload from before the boot is no choice about this one.
        guard.audit('deck.control-completed', 'qwen', 'unload')  # It came back, and the owner unloaded it.
        out = self.run_once()
        self.assertEqual(self.loads(), ['qwen'])
        self.assertIn('qwen was unloaded by the owner after the boot; skipped', out)
        self.assertNotIn('head', self.saved()['restore'])

    def test_unloading_a_model_to_make_room_is_the_owners_choice_too(self):
        self.power_cut()
        self.run_once()
        Store(self.dir / 'state' / 'guard.sqlite').audit('deck.resident-unloaded-by-choice', detail='qwen for glm')
        self.run_once()
        self.assertEqual(self.loads(), ['qwen'])

    def test_a_model_only_the_running_list_shows_is_restored_on_its_machine(self):
        self.serving()
        self.fake.deck['runningModels'] = [{'model': 'mac-model', 'machine': 'm3-ultra', 'state': 'ready'},
                                           {'model': 'mac-starting', 'machine': 'm3-ultra', 'state': 'starting'}]
        self.run_once()
        self.assertEqual(self.saved()['lanes']['m3-ultra'], {'online': True, 'models': ['mac-model']})
        self.boot('boot-2')
        self.serving(spark=None, pc=None, extra=[model('mac-model', 'm3-ultra')])
        self.fake.deck['lanes'][0]['held'] = True
        out = self.run_once()
        self.assertIn('mac-model on m3-ultra', out)
        self.assertEqual(self.loads(), ['mac-model'])

    def test_a_running_model_the_catalog_no_longer_offers_is_reported_not_loaded(self):
        self.serving(spark=None, pc=None)
        self.fake.deck['runningModels'] = [{'model': 'unprofiled', 'machine': 'm3-ultra', 'state': 'ready'}]
        self.run_once()
        self.boot('boot-2')
        self.serving(spark=None, pc=None)
        self.run_once()
        self.assertEqual(self.loads(), [])
        self.assertEqual(self.report()['skipped'], [{'lane': 'm3-ultra', 'model': 'unprofiled', 'reason': 'unprofiled is no longer offered on m3-ultra'}])

    def report(self):
        return json.loads(Store(self.dir / 'state' / 'guard.sqlite').setting('deck.recovery', 'null'))

    def test_what_recovery_decided_is_kept_where_the_owner_can_read_it(self):
        self.power_cut()
        self.fake.load_status = 500
        for _ in range(4): self.run_once()
        report = self.report()
        self.assertEqual(report['skipped'], [{'lane': 'head', 'model': 'qwen', 'reason': 'qwen failed to load 3 times on head'}])
        self.assertEqual((report['queued'], report['restored'], report['gaveUp'], report['gaveUpAt']), ({'dual-5090': ['pc-qwen']}, {}, [], None))
        saved = self.saved(); saved['bootAt'] -= 7 * 3600  # The PC never woke.
        (self.dir / 'state' / 'fleet-recover.json').write_text(json.dumps(saved))
        self.run_once()
        report = self.report()
        self.assertEqual((report['queued'], report['gaveUp']), ({}, ['dual-5090']))
        self.assertGreater(report['gaveUpAt'], report['bootAt'])

    def test_a_restored_lane_is_reported(self):
        self.power_cut()
        self.run_once()
        self.serving(spark='qwen', pc=None, pc_online=False)
        self.run_once()
        self.assertEqual((self.report()['restored'], self.report()['queued']), ({'head': ['qwen']}, {'dual-5090': ['pc-qwen']}))

    def test_a_recovery_lock_or_a_running_operation_holds_every_load(self):
        self.power_cut()
        self.fake.deck['locked'] = True
        self.run_once()
        self.fake.deck['locked'] = False
        self.fake.deck['operations'] = [{'kind': 'configure', 'status': 'running'}]
        self.run_once()
        self.assertEqual(self.loads(), [])

    def test_one_locked_machine_holds_only_its_own_lane(self):
        self.power_cut()
        self.serving(spark=None, pc=None)
        self.fake.deck.update(locked=True, lockReason='Spark 1 is recovering.')
        self.fake.deck['lanes'][0].update(held=True, quarantined=True, operation='recovery')
        self.run_once()
        self.assertEqual(self.loads(), ['pc-qwen'])

    def test_without_the_api_key_nothing_is_asked(self):
        out = subprocess.run([sys.executable, '-m', 'model_deck_server.recover', '--config', str(self.dir / 'config.json')],
                             capture_output=True, text=True, timeout=30, cwd=SERVER, env={'HOME': str(self.dir)})
        self.assertNotEqual(out.returncode, 0)
        self.assertIn('MODEL_DECK_API_KEY', out.stderr)
        self.assertEqual(self.fake.posts, [])

    def test_an_older_server_saying_loaded_is_read_the_same(self):
        self.serving()
        for m in self.fake.deck['models']:
            if m['status'] == 'ready': m['status'] = 'loaded'
        self.run_once()
        self.assertEqual(self.saved()['lanes']['head'], {'online': True, 'models': ['qwen']})

    def test_an_unreachable_server_changes_nothing(self):
        self.serving()
        self.run_once()
        self.fake.server.shutdown()
        self.fake.server.server_close()
        self.boot('boot-2')
        out = self.run_once()
        self.assertIn('the server did not answer (HTTP 0)', out)
        self.assertEqual(self.saved()['bootId'], 'boot-1')


if __name__ == '__main__':
    unittest.main()
