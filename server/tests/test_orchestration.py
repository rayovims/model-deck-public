import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
import httpx
import support
from model_deck_server.orchestration import permitted, route


class OrchestrationTests(unittest.IsolatedAsyncioTestCase):
    def test_paths_are_narrow(self):
        ident = 'a' * 24
        self.assertTrue(permitted('GET', 'orchestration'))
        self.assertTrue(permitted('POST', 'orchestration/tasks/' + ident + '/stop'))
        for path in ('orchestration/../state', 'orchestration/tasks/other/stop',
                     'orchestration/tasks/' + ident + '/shell', 'orchestration/config'):
            self.assertFalse(permitted('POST', path))

    async def test_redirect_and_credentials_are_not_forwarded(self):
        client = SimpleNamespace(request=AsyncMock(return_value=httpx.Response(302)))
        deck = self.deck(client)
        self.assertEqual((await route(deck, 'GET', 'orchestration', {})).status_code, 503)
        self.assertFalse(client.request.call_args.kwargs['follow_redirects'])
        self.assertEqual(client.request.call_args.args[1], 'http://127.0.0.1:9460/orchestration')
        self.assertEqual(client.request.call_args.kwargs['headers'], {'Authorization': 'Bearer key'})

    async def test_task_failure_is_preserved(self):
        client = SimpleNamespace(request=AsyncMock(return_value=httpx.Response(409, json={'error': {'message': 'Load the model.'}})))
        self.assertEqual((await route(self.deck(client), 'POST', 'orchestration/tasks', {})).status_code, 409)

    async def test_without_a_task_service_nothing_is_contacted(self):
        client = SimpleNamespace(request=AsyncMock())
        deck = self.deck(client, None)
        response = await route(deck, 'GET', 'orchestration', {})
        self.assertEqual(response.status_code, 503)
        client.request.assert_not_awaited()

    def deck(self, client, url='http://127.0.0.1:9460'):
        return SimpleNamespace(s=SimpleNamespace(RT=SimpleNamespace(http=client), API_KEY='key', SETTINGS={'orchestratorUrl': url}))
