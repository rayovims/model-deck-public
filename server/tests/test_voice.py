"""Voice contract tests: saved voices, scripts, takes and the speech gateway against an in-process fake model."""
import asyncio
import base64
import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import support
from support import s, API_KEY, CATALOG, MODEL
from model_deck_server import config
from model_deck_server.residency import MemoryChoice
from model_deck_server.voice import Voice, spoken

SPEECH = 'drama-3'
SPEECH_CATALOG = {'models': {**CATALOG['models'], SPEECH: {'profile': {'context': 8192, 'nodes': 1, 'concurrency': 4, 'format': 'FP8 MoE',
                                                                        'ttl': 0, 'memoryGiB': 70}, 'engine': 'sglang-omni', 'speech': True}}}


def wav(seconds, rate=44100, level=0):
    out = io.BytesIO()
    with wave.open(out, 'wb') as writer:
        writer.setnchannels(1); writer.setsampwidth(2); writer.setframerate(rate)
        writer.writeframes(level.to_bytes(2, 'little', signed=True) * round(seconds * rate))
    return out.getvalue()


def frames(audio):
    with wave.open(io.BytesIO(audio)) as reader:
        return reader.getnframes()


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        support.configure(self.root, catalog=SPEECH_CATALOG)
        self.patches = [patch.object(s, 'RT', s.Runtime()), patch.object(s, 'running', AsyncMock(return_value=[SPEECH, MODEL])),
                        patch.object(s, 'read_machine', AsyncMock(return_value={'online': True}))]
        for p in self.patches: p.start()
        self.spoken, self.speech_status, self.hold, self.speaking = [], 200, None, asyncio.Event()
        self.reply_audio = wav(1.5, level=100)

        async def upstream(req):
            if req.url.path.endswith('/v1/models'):
                return httpx.Response(200, json={'data': [{'id': SPEECH, 'name': 'Drama 3', 'status': {'value': 'loaded'}},
                                                          {'id': MODEL, 'name': 'DeepSeek', 'status': {'value': 'loaded'}}]})
            if req.url.path == '/api/ps':
                return httpx.Response(200, json={'models': []})
            if req.url.path == '/running':
                return httpx.Response(200, json={'running': [{'model': SPEECH, 'state': 'ready'}, {'model': MODEL, 'state': 'ready'}]})
            if req.url.path == '/v1/audio/speech':
                self.spoken.append(json.loads(req.content))
                self.speaking.set()
                if self.hold: await self.hold.wait()
                if self.speech_status != 200:
                    return httpx.Response(self.speech_status, json={'error': {'message': 'Drama 3 request: input: text must not be empty'}})
                return httpx.Response(200, content=self.reply_audio, headers={'content-type': 'audio/wav'})
            raise AssertionError(req.url.path)
        s.RT.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        self.deck = s.deck_runtime()
        self.api = httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9410',
                                     headers={'Authorization': 'Bearer ' + API_KEY})
        self.lan = httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9292')

    async def asyncTearDown(self):
        await self.deck.close()
        await self.api.aclose(); await self.lan.aclose(); await s.RT.http.aclose()
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    async def call(self, method, path, body=None):
        return await self.api.request(method, '/bridge/model-deck/' + path, json=body)

    async def add_voice(self, seconds=6, **overrides):
        body = {'name': 'Owner', 'transcript': 'I build computers and film what happens.', 'consent': True,
                'audio': 'data:audio/wav;base64,' + base64.b64encode(wav(seconds, level=7)).decode(), **overrides}
        return await self.call('POST', 'voice/voices', body)

    async def add_script(self, text='[calm] First line.\nSecond <emphasis>line</emphasis>.\n\n', voice=None):
        r = await self.call('POST', 'voice/scripts', {'title': 'Intro', 'voice': voice, 'text': text})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    async def settled(self):
        while self.deck.voice.tasks:
            await asyncio.gather(*self.deck.voice.tasks.values(), return_exceptions=True)

    async def test_the_owner_key_guards_every_voice_route(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url='http://fixture:9410') as anonymous:
            self.assertEqual((await anonymous.get('/bridge/model-deck/voice')).status_code, 401)
        r = await self.call('GET', 'voice')
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()['voices'], r.json()['scripts']), ([], []))
        self.assertIn('emphasis', r.json()['wordTags'])
        self.assertEqual((await self.call('GET', 'voice/elsewhere')).status_code, 404)

    async def test_a_voice_needs_consent_words_and_a_wav_between_three_and_sixty_seconds(self):
        self.assertIn('Confirm', (await self.add_voice(consent=False)).json()['error']['message'])
        self.assertIn('exactly what the sample says', (await self.add_voice(transcript=' ')).json()['error']['message'])
        self.assertIn('16-bit PCM WAV', (await self.add_voice(audio=base64.b64encode(b'not audio').decode())).json()['error']['message'])
        self.assertIn('1.0 s long', (await self.add_voice(seconds=1)).json()['error']['message'])
        self.assertIn('61.0 s long', (await self.add_voice(seconds=61)).json()['error']['message'])
        r = await self.add_voice()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()['name'], r.json()['seconds']), ('Owner', 6.0))
        self.assertEqual([v['id'] for v in (await self.call('GET', 'voice')).json()['voices']], [r.json()['id']])

    async def test_samples_are_encrypted_at_rest_and_deleted_with_their_voice(self):
        voice = (await self.add_voice()).json()
        stored = self.root / 'voice' / 'samples' / f"{voice['id']}.wav.enc"
        self.assertNotIn(b'WAVEfmt ', stored.read_bytes())  # Fernet text is base64, which has no spaces.
        self.assertNotIn(b'I build computers', (self.root / 'model-deck.sqlite').read_bytes())
        sample = await self.call('GET', f"voice/voices/{voice['id']}/sample")
        self.assertEqual((sample.status_code, sample.headers['content-type'], sample.content), (200, 'audio/wav', wav(6, level=7)))
        self.assertEqual((await self.call('DELETE', f"voice/voices/{voice['id']}")).status_code, 200)
        self.assertFalse(stored.exists())
        self.assertEqual((await self.call('GET', f"voice/voices/{voice['id']}/sample")).status_code, 404)

    async def test_a_script_splits_into_lines_and_an_edit_keeps_takes_of_unchanged_lines(self):
        script = await self.add_script()
        self.assertEqual([line['text'] for line in script['lines']], ['[calm] First line.', 'Second <emphasis>line</emphasis>.'])
        first, second = script['lines']
        await self.call('POST', f"voice/scripts/{script['id']}/lines/{second['id']}/takes", {'model': SPEECH})
        await self.settled()
        take = (await self.call('GET', f"voice/scripts/{script['id']}")).json()['lines'][1]['takes'][0]
        stored = self.root / 'voice' / 'takes' / f"{take['id']}.wav.enc"
        self.assertTrue(stored.exists())
        r = await self.call('PUT', f"voice/scripts/{script['id']}", {'text': 'Second <emphasis>line</emphasis>.\nA new closing line.'})
        lines = r.json()['lines']
        self.assertEqual((lines[0]['id'], lines[0]['takes'][0]['id']), (second['id'], take['id']))
        self.assertNotIn(first['id'], [line['id'] for line in lines])
        self.assertTrue(stored.exists())
        await self.call('PUT', f"voice/scripts/{script['id']}", {'text': 'Only a new line now.'})
        self.assertFalse(stored.exists())

    async def test_a_take_sends_the_direction_the_voice_sample_and_its_words_then_stores_the_audio(self):
        voice = (await self.add_voice()).json()
        script = await self.add_script(text='Welcome back to the channel.', voice=voice['id'])
        line = script['lines'][0]
        await self.call('PUT', f"voice/scripts/{script['id']}/lines/{line['id']}", {'direction': '[warm, a little tired]'})
        r = await self.call('POST', f"voice/scripts/{script['id']}/lines/{line['id']}/takes", {'model': SPEECH})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['lines'][0]['takes'][0]['state'], 'rendering')
        await self.settled()
        sent = self.spoken[0]
        self.assertEqual((sent['model'], sent['input'], sent['response_format']), (SPEECH, '[warm, a little tired] Welcome back to the channel.', 'wav'))
        self.assertEqual(sent['references'], [{'data': base64.b64encode(wav(6, level=7)).decode(), 'media_type': 'audio/wav',
                                               'text': 'I build computers and film what happens.'}])
        take = (await self.call('GET', f"voice/scripts/{script['id']}")).json()['lines'][0]['takes'][0]
        self.assertEqual((take['state'], take['seconds'], take['direction']), ('ready', 1.5, '[warm, a little tired]'))
        audio = await self.call('GET', f"voice/takes/{take['id']}")
        self.assertEqual((audio.headers['content-type'], audio.content), ('audio/wav', self.reply_audio))
        self.assertFalse(s.RT.requests)

    async def test_keeping_a_delivery_adds_that_take_as_a_reference_with_its_spoken_words(self):
        script = await self.add_script(text='[angry] It is going to <emphasis>blow</emphasis>.')
        line = script['lines'][0]
        await self.call('POST', f"voice/scripts/{script['id']}/lines/{line['id']}/takes", {'model': SPEECH})
        await self.settled()
        first = (await self.call('GET', f"voice/scripts/{script['id']}")).json()['lines'][0]['takes'][0]
        await self.call('POST', f"voice/scripts/{script['id']}/lines/{line['id']}/takes", {'model': SPEECH, 'keep': first['id']})
        await self.settled()
        self.assertNotIn('references', self.spoken[0])
        self.assertEqual(self.spoken[1]['references'], [{'data': base64.b64encode(self.reply_audio).decode(), 'media_type': 'audio/wav',
                                                         'text': 'It is going to blow .'}])
        self.assertEqual(spoken('[shaky breath] Really. [small laugh] <whisper>Go on</whisper>.'), 'Really. Go on .')

    async def test_a_refused_take_fails_with_the_models_reason_and_frees_the_lane(self):
        script = await self.add_script(text='Hello.')
        self.speech_status = 400
        await self.call('POST', f"voice/scripts/{script['id']}/lines/{script['lines'][0]['id']}/takes", {'model': SPEECH})
        await self.settled()
        take = (await self.call('GET', f"voice/scripts/{script['id']}")).json()['lines'][0]['takes'][0]
        self.assertEqual((take['state'], take['error']), ('failed', 'The voice model refused this take: input: text must not be empty'))
        self.assertFalse(s.RT.requests)
        self.speech_status = 500
        await self.call('POST', f"voice/scripts/{script['id']}/lines/{script['lines'][0]['id']}/takes", {'model': SPEECH})
        await self.settled()
        take = (await self.call('GET', f"voice/scripts/{script['id']}")).json()['lines'][0]['takes'][1]
        self.assertIn('check the model’s log', take['error'])

    async def test_a_take_that_needs_memory_asks_what_to_unload_and_saves_nothing(self):
        script = await self.add_script(text='Hello.')
        plan = {'token': 't', 'model': SPEECH, 'name': 'Drama 3', 'requiredGiB': 78, 'machines': [], 'models': []}
        with patch.dict(s.SETTINGS, {'residentModels': True}), \
             patch.object(self.deck, 'prepare_resident', AsyncMock(side_effect=MemoryChoice(plan))):
            r = await self.call('POST', f"voice/scripts/{script['id']}/lines/{script['lines'][0]['id']}/takes", {'model': SPEECH})
        self.assertEqual((r.status_code, r.json()['error']['code']), (409, 'unload_required'))
        self.assertEqual((await self.call('GET', f"voice/scripts/{script['id']}")).json()['lines'][0]['takes'], [])
        self.assertFalse(self.spoken)
        self.assertFalse(s.RT.requests)

    async def test_only_a_speech_model_renders_takes(self):
        script = await self.add_script(text='Hello.')
        r = await self.call('POST', f"voice/scripts/{script['id']}/lines/{script['lines'][0]['id']}/takes", {'model': MODEL})
        self.assertEqual((r.status_code, r.json()['error']['message']), (409, 'This model does not speak. Choose a voice model.'))
        self.assertFalse(self.spoken)
        self.assertFalse(s.RT.requests)

    async def test_picking_and_exporting_joins_each_lines_chosen_take_with_a_pause(self):
        script = await self.add_script(text='One.\nTwo.')
        one, two = script['lines']
        missing = await self.call('GET', f"voice/scripts/{script['id']}/export")
        self.assertEqual((missing.status_code, missing.json()['error']['code']), (409, 'take_missing'))
        for line in (one, one, two):
            await self.call('POST', f"voice/scripts/{script['id']}/lines/{line['id']}/takes", {'model': SPEECH})
            await self.settled()
        takes = (await self.call('GET', f"voice/scripts/{script['id']}")).json()['lines'][0]['takes']
        self.assertEqual((await self.call('PUT', f"voice/scripts/{script['id']}/lines/{one['id']}", {'picked': 'f' * 24})).status_code, 409)
        r = await self.call('PUT', f"voice/scripts/{script['id']}/lines/{one['id']}", {'picked': takes[0]['id']})
        self.assertEqual(r.json()['lines'][0]['picked'], takes[0]['id'])
        export = await self.call('GET', f"voice/scripts/{script['id']}/export")
        self.assertEqual(export.headers['content-type'], 'audio/wav')
        self.assertEqual(frames(export.content), 2 * frames(self.reply_audio) + round(44100 * 0.4))

    async def test_a_take_deleted_or_a_script_removed_takes_its_audio_with_it(self):
        script = await self.add_script(text='Hello.')
        line = script['lines'][0]
        await self.call('POST', f"voice/scripts/{script['id']}/lines/{line['id']}/takes", {'model': SPEECH})
        await self.settled()
        take = (await self.call('GET', f"voice/scripts/{script['id']}")).json()['lines'][0]['takes'][0]
        await self.call('POST', f"voice/scripts/{script['id']}/lines/{line['id']}/takes", {'model': SPEECH})
        await self.settled()
        r = await self.call('DELETE', f"voice/scripts/{script['id']}/lines/{line['id']}/takes/{take['id']}")
        self.assertEqual(len(r.json()['lines'][0]['takes']), 1)
        self.assertFalse((self.root / 'voice' / 'takes' / f"{take['id']}.wav.enc").exists())
        await self.call('DELETE', f"voice/scripts/{script['id']}")
        self.assertEqual(list((self.root / 'voice' / 'takes').iterdir()), [])
        self.assertEqual((await self.call('GET', 'voice')).json()['scripts'], [])

    async def test_a_take_still_rendering_at_restart_is_marked_failed(self):
        script = await self.add_script(text='Hello.')
        self.hold = asyncio.Event()
        await self.call('POST', f"voice/scripts/{script['id']}/lines/{script['lines'][0]['id']}/takes", {'model': SPEECH})
        await asyncio.wait_for(self.speaking.wait(), 5)
        restarted = Voice(self.deck)
        take = restarted.script(script['id'])['lines'][0]['takes'][0]
        self.assertEqual((take['state'], take['error']), ('failed', 'The server restarted while this take rendered. Render it again.'))
        self.hold.set()
        await self.settled()

    async def test_the_lan_gateway_speaks_through_the_model_and_refuses_streams(self):
        r = await self.lan.post('/v1/audio/speech', json={'model': SPEECH, 'input': 'Hello from the gateway.'})
        self.assertEqual((r.status_code, r.headers['content-type'], r.content), (200, 'audio/wav', self.reply_audio))
        self.assertEqual(self.spoken[-1], {'model': SPEECH, 'input': 'Hello from the gateway.'})
        r = await self.lan.post('/v1/audio/speech', json={'model': SPEECH, 'input': 'Hi', 'stream': True})
        self.assertEqual(r.status_code, 409)
        r = await self.lan.post('/v1/audio/speech', json={'model': MODEL, 'input': 'Hi'})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(len(self.spoken), 1)
        self.assertFalse(s.RT.requests)

    async def test_speech_models_are_kept_out_of_the_launch_list_and_flagged_in_capabilities(self):
        self.assertTrue(self.deck.capabilities(SPEECH)['speech'])
        self.assertFalse(self.deck.capabilities(MODEL)['speech'])
        r = await self.lan.get('/model-deck/models')
        self.assertNotIn(SPEECH, [m['id'] for m in r.json()['models']])
        self.assertIn(MODEL, [m['id'] for m in r.json()['models']])

    def test_the_catalog_takes_a_true_or_false_speech_flag(self):
        profile, entry = config.model_entry(SPEECH, SPEECH_CATALOG['models'][SPEECH])
        self.assertEqual((entry['engine'], entry['speech'], profile['nodes']), ('sglang-omni', True, 1))
        with self.assertRaisesRegex(config.ConfigError, 'speech must be true or false'):
            config.model_entry(SPEECH, {**SPEECH_CATALOG['models'][SPEECH], 'speech': 'yes'})


if __name__ == '__main__':
    unittest.main()
