"""`model-deck launch`: Codex config edits, generated app settings, and the ChatGPT router."""
import http.client
import http.server
import json
import threading
import unittest

import zstandard

import support  # noqa: F401  (the run's process guard: tests/support.py)
from model_deck_server import cli

GLM = {'id': 'glm-5.3-flash-mia-tp2', 'name': 'GLM 5.3 Flash', 'machine': 'head', 'machineName': 'DGX Spark pair', 'status': 'loaded',
       'context': 1048576, 'defaults': {'temperature': 0.7, 'top_p': 1, 'max_tokens': 4096},
       'capabilities': {'effortLevels': ['low', 'high', 'max'], 'thinking': True, 'thinkingKey': None, 'reasoningFormat': 'template',
                        'tools': True, 'vision': False}}


class ConfigTests(unittest.TestCase):
    def test_top_level_keys_change_without_touching_other_lines(self):
        text = 'model = "gpt-6-astra"\nopenai_base_url = "http://127.0.0.1:11434/api/codex/v1"\n\n[projects."/x"]\ntrust_level = "trusted"\n'
        self.assertEqual(cli.top_level(text, 'openai_base_url'), 'http://127.0.0.1:11434/api/codex/v1')
        self.assertIsNone(cli.top_level(text, 'trust_level'))
        changed = cli.set_top_level(text, 'openai_base_url', cli.ROUTER_URL)
        changed = cli.set_top_level(changed, 'model_catalog_json', '/Users/me/.model-deck/chatgpt-models.json')
        self.assertEqual(changed, 'model = "gpt-6-astra"\nopenai_base_url = "http://127.0.0.1:11530/v1"\n\n'
                                  'model_catalog_json = "/Users/me/.model-deck/chatgpt-models.json"\n[projects."/x"]\ntrust_level = "trusted"\n')
        restored = cli.set_top_level(cli.set_top_level(changed, 'model_catalog_json', None), 'openai_base_url',
                                     'http://127.0.0.1:11434/api/codex/v1')
        self.assertEqual(restored, text)
        self.assertEqual(cli.set_top_level('', 'openai_base_url', 'x'), 'openai_base_url = "x"\n')

    def test_codex_catalog_entry_carries_limits_efforts_and_tool_search(self):
        entry = cli.catalog_entry(GLM)
        self.assertEqual((entry['slug'], entry['context_window'], entry['default_reasoning_level']), (GLM['id'], 1048576, 'high'))
        self.assertEqual([level['effort'] for level in entry['supported_reasoning_levels']], ['low', 'high', 'max'])
        self.assertEqual((entry['input_modalities'], entry['supports_search_tool']), (['text'], True))
        plain = cli.catalog_entry({**GLM, 'context': 32768, 'capabilities': {'effortLevels': [], 'vision': True}})
        self.assertEqual((plain['default_reasoning_level'], plain['input_modalities']), ('medium', ['text', 'image']))
        self.assertEqual((entry['auto_compact_token_limit'], plain['auto_compact_token_limit']), (120000, 29491))

    def test_opencode_config_matches_the_web_export(self):
        config = cli.opencode_config('http://head:9292', GLM)
        profile = config['provider']['model-deck']['models'][GLM['id']]
        self.assertEqual(config['model'], 'model-deck/' + GLM['id'])
        self.assertEqual(config['provider']['model-deck']['options']['baseURL'], 'http://head:9292/v1')
        self.assertEqual(profile['limit'], {'context': 1048576, 'output': 4096})
        self.assertEqual(profile['variants']['max'], {'chat_template_kwargs': {'reasoning_effort': 'max', 'enable_thinking': True}})
        self.assertEqual(profile['variants']['fast'], {'chat_template_kwargs': {'enable_thinking': False}})
        self.assertTrue(profile['reasoning'])


class Recorder(http.server.BaseHTTPRequestHandler):
    """A stand-in for Model Deck or the previous Codex address that remembers each request."""
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.server.seen.append((self.path, dict(self.headers), body))
        reply = b'data: {"type":"response.completed"}\n\n'
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)


def start(handler):
    server = (cli.RouterServer if handler is cli.Router else http.server.ThreadingHTTPServer)(('127.0.0.1', 0), handler)
    server.seen = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.deck, self.previous = start(Recorder), start(Recorder)
        cli.Router.state = {'models': [GLM['id']], 'server': f'http://127.0.0.1:{self.deck.server_port}',
                            'upstream': f'http://127.0.0.1:{self.previous.server_port}/api/codex/v1'}
        self.router = start(cli.Router)

    def tearDown(self):
        for server in (self.router, self.deck, self.previous):
            server.shutdown(); server.server_close()

    def post(self, body, headers):
        connection = http.client.HTTPConnection('127.0.0.1', self.router.server_port, timeout=5)
        connection.request('POST', '/v1/responses', body=body, headers={'Authorization': 'Bearer chatgpt-token', 'chatgpt-account-id': 'acct', **headers})
        response = connection.getresponse()
        result = (response.status, response.read())
        connection.close()
        return result

    def test_model_deck_models_go_to_model_deck_without_the_chatgpt_login(self):
        status, body = self.post(b'\x28\xb5compressed', {'Content-Encoding': 'zstd', 'x-codex-routing-hint': f"model={GLM['id']}"})
        self.assertEqual((status, body), (200, b'data: {"type":"response.completed"}\n\n'))
        path, headers, sent = self.deck.seen[0]
        self.assertEqual((path, sent, headers['Content-Encoding']), ('/v1/responses', b'\x28\xb5compressed', 'zstd'))
        self.assertNotIn('Authorization', headers)
        self.assertNotIn('chatgpt-account-id', headers)
        self.assertFalse(self.previous.seen)

    def test_other_models_keep_going_where_they_went_before(self):
        self.post(json.dumps({'model': 'gpt-6-astra'}).encode(), {'Content-Type': 'application/json'})
        self.post(b'\x28\xb5unknown', {'Content-Encoding': 'zstd'})
        self.assertEqual([seen[0] for seen in self.previous.seen], ['/api/codex/v1/responses'] * 2)
        self.assertEqual(self.previous.seen[0][1]['Authorization'], 'Bearer chatgpt-token')
        self.assertFalse(self.deck.seen)

    def test_a_thread_switched_to_openai_leaves_the_model_deck_reasoning_behind(self):
        local = {'type': 'reasoning', 'id': 'rs_1', 'summary': [], 'content': [{'type': 'reasoning_text', 'text': 'GLM thinking'}], 'encrypted_content': None}
        openai = {'type': 'reasoning', 'id': 'rs_2', 'summary': [], 'encrypted_content': 'gAAA'}
        question = {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Export it'}]}
        body = json.dumps({'model': 'gpt-6.1-sol', 'input': [question, local, openai]}).encode()
        self.post(zstandard.ZstdCompressor().compress(body), {'Content-Encoding': 'zstd', 'x-codex-routing-hint': 'model=gpt-6.1-sol'})
        _, headers, sent = self.previous.seen[0]
        self.assertNotIn('Content-Encoding', headers)
        self.assertEqual(json.loads(sent)['input'], [question, openai])

    def test_websockets_are_declined_so_codex_falls_back_to_http(self):
        connection = http.client.HTTPConnection('127.0.0.1', self.router.server_port, timeout=5)
        connection.request('GET', '/v1/responses', headers={'Upgrade': 'websocket', 'Connection': 'Upgrade'})
        self.assertEqual(connection.getresponse().status, 426)
        connection.close()


if __name__ == '__main__':
    unittest.main()
