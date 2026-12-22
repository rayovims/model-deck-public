import base64
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support
import deck_pc
from model_deck_server import power as deck_power
from model_deck_server.capabilities import artifact_capabilities

ARTIFACT = 'a' * 24
TEMPLATE = '{% if tools %}{{ tools }}{% endif %}{% if enable_thinking %}<think>{% endif %}{{ reasoning_effort }}'
SHARDS = ['UD-IQ4_XS/Qwen-UD-IQ4_XS-00001-of-00003.gguf', 'UD-IQ4_XS/Qwen-UD-IQ4_XS-00002-of-00003.gguf', 'UD-IQ4_XS/Qwen-UD-IQ4_XS-00003-of-00003.gguf']
NVIDIA_SMI = "0, NVIDIA GeForce RTX 5090, 32607, 10013, 52, 50, 60.90\n1, NVIDIA GeForce RTX 5090, 32607, 0, 0, 34, [N/A]\n"


def gguf_bytes(values, trailer=b'\0' * 64):
    """A GGUF v3 header with these values, then bytes the head must never need."""
    def string(text):
        data = text.encode()
        return struct.pack('<Q', len(data)) + data
    body = b'GGUF' + struct.pack('<IQQ', 3, 0, len(values))
    for key, value in values.items():
        body += string(key)
        if isinstance(value, str):
            body += struct.pack('<I', 8) + string(value)
        elif isinstance(value, list):
            body += struct.pack('<I', 9) + struct.pack('<IQ', 8, len(value)) + b''.join(string(v) for v in value)
        else:
            body += struct.pack('<I', 4) + struct.pack('<I', value)
    return body + trailer


def gguf_artifact(destinations=('dual-5090',)):
    return {'id': ARTIFACT, 'repo': 'unsloth/Qwen-GGUF', 'revision': 'b' * 40, 'name': 'UD-IQ4_XS + mmproj', 'format': 'gguf',
            'files': [{'name': n, 'size': 10, 'sha256': 'e' * 64, 'oid': None} for n in SHARDS + ['mmproj-F16.gguf']],
            'total': 88 * 1024**3, 'destinations': list(destinations), 'completedAt': 1.0}


def gguf_folder(root, context=262144):
    """A managed copy the way the transfer worker leaves it, with only the first shard carrying a real header."""
    folder = root / ARTIFACT
    (folder / 'UD-IQ4_XS').mkdir(parents=True)
    header = gguf_bytes({'general.architecture': 'qwen4exp', 'qwen4exp.context_length': context, 'tokenizer.chat_template': TEMPLATE,
                         'tokenizer.ggml.tokens': ['a', 'b']})
    (folder / SHARDS[0]).write_bytes(header)
    for name in SHARDS[1:] + ['mmproj-F16.gguf']:
        (folder / name).write_bytes(b'\xff' * 128)
    (folder / '.model-deck.json').write_text('{}')
    return folder, header


class PcHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.patches = [patch.object(deck_pc, 'PROFILES', self.root / 'profiles'), patch.object(deck_pc, 'SWAP_CONFIG', self.root / 'config.yaml'),
                        patch.object(deck_pc, 'reload'), patch.object(deck_pc, 'validate')]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def test_metadata_mirrors_the_first_shard_header_and_marks_the_projector(self):
        models = self.root / 'models'
        folder, header = gguf_folder(models)
        (folder / 'config.json').write_text('{"a": 1}')
        files = deck_pc.metadata(models, ARTIFACT)
        self.assertEqual(sorted(files), ['UD-IQ4_XS/Qwen-UD-IQ4_XS-00001-of-00003.gguf', 'config.json', 'mmproj-F16.gguf'])
        self.assertEqual(files['config.json'], '{"a": 1}')
        self.assertEqual(files['mmproj-F16.gguf'], {'base64': ''})
        mirrored = base64.b64decode(files[SHARDS[0]]['base64'])
        self.assertEqual(mirrored, header[:-64])  # The header only, not the trailing tensor bytes.
        mirror = self.root / 'mirror' / ARTIFACT
        for name, value in files.items():
            (mirror / name).parent.mkdir(parents=True, exist_ok=True)
            (mirror / name).write_bytes(base64.b64decode(value['base64']) if isinstance(value, dict) else value.encode())
        capabilities = artifact_capabilities(self.root / 'mirror', gguf_artifact())
        self.assertEqual((capabilities['contextMax'], capabilities['vision'], capabilities['thinking'], capabilities['effortLevels'], capabilities['tools']),
                         (262144, True, True, ['low', 'medium', 'xhigh'], True))
        with self.assertRaises(ValueError): deck_pc.metadata(models, 'nope')
        with self.assertRaises(ValueError): deck_pc.metadata(models, 'b' * 24)

    def test_first_shard_is_the_first_of_a_split_or_the_only_file(self):
        self.assertEqual(deck_pc.first_shard(sorted(SHARDS)), SHARDS[0])
        self.assertEqual(deck_pc.first_shard(['Q4/model.gguf']), 'Q4/model.gguf')
        self.assertIsNone(deck_pc.first_shard([SHARDS[1]]))

    def test_reading_combines_gpu_and_system_memory_and_tolerates_missing_watts(self):
        cards = deck_pc.parse_gpus(NVIDIA_SMI)
        self.assertEqual([(c['index'], c['memoryTotalGiB'], c['memoryUsedGiB'], c['utilization'], c['powerWatts']) for c in cards],
                         [(0, 31.8, 9.8, 52.0, 60.9), (1, 31.8, 0.0, 0.0, None)])
        value = deck_pc.reading((64 * 2**30, 50 * 2**30), cards, {'total': 2 * 10**12, 'free': 10**12})
        self.assertEqual((value['online'], value['memoryTotalGiB'], value['memoryAvailableGiB']), (True, 127.6, 103.8))
        self.assertEqual((value['gpuMemoryTotalGiB'], value['gpuMemoryUsedGiB'], value['systemMemoryTotalGiB'], value['systemMemoryAvailableGiB']), (63.6, 9.8, 64.0, 50.0))
        self.assertEqual((value['gpuUtilization'], value['temperature'], value['powerWatts'], value['disk']), (52.0, 50.0, 60.9, {'total': 2 * 10**12, 'free': 10**12}))
        self.assertNotIn('powerWatts', deck_pc.reading((1, 1), deck_pc.parse_gpus("0, X, 1024, 0, [N/A], [N/A], [N/A]\n"), {}))

    def test_linux_memory_comes_from_meminfo_in_bytes(self):
        meminfo = 'MemTotal:       63401128 kB\nMemFree:         8897504 kB\nMemAvailable:   60169280 kB\n'
        self.assertEqual(deck_pc.linux_memory(meminfo), (63401128 * 1024, 60169280 * 1024))
        with self.assertRaises(OSError): deck_pc.linux_memory('MemTotal: 1 kB\n')

    def test_profile_writes_validate_and_keep_the_previous_file_on_rejection(self):
        ident = 'deck-' + 'a' * 16
        self.assertEqual(deck_pc.write_profile(ident, '{"first": 1}'), {'previous': None})
        self.assertEqual((self.root / 'profiles' / (ident + '.yaml')).read_text(), '{"first": 1}')
        self.assertEqual(deck_pc.reload.call_count, 1)
        deck_pc.validate.side_effect = ValueError('rejected')
        with self.assertRaises(ValueError): deck_pc.write_profile(ident, '{"second": 2}')
        self.assertEqual((self.root / 'profiles' / (ident + '.yaml')).read_text(), '{"first": 1}')
        self.assertEqual(deck_pc.reload.call_count, 1)
        deck_pc.validate.side_effect = None
        self.assertEqual(deck_pc.write_profile(ident, None), {'previous': '{"first": 1}'})
        self.assertFalse((self.root / 'profiles' / (ident + '.yaml')).exists())
        with self.assertRaises(ValueError): deck_pc.write_profile('../escape', 'x')

    def test_magic_packet_is_six_ff_bytes_then_the_address_sixteen_times(self):
        packet = deck_power.magic_packet('00:00:5e:00:53:01')
        self.assertEqual((len(packet), packet[:6], packet[6:12], packet[-6:]), (102, b'\xff' * 6, bytes.fromhex('00005e005301'), bytes.fromhex('00005e005301')))


if __name__ == '__main__':
    unittest.main()
