"""Shared fixtures: a configured server module over a temporary state directory, and a small catalog."""
import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'helpers'))

import httpx
from cryptography.fernet import Fernet

from ownlight_server import config, server as s
from ownlight_server.store import Store, Conflict

# Tests never depend on the host's real memory.
s.available_gib = lambda: float('inf')

MODEL = 'deepseek-v4-flash-0731-tp2'
SINGLE = 'gpt-oss-120b'
API_KEY = 'test-api-key-' + 'k' * 40
DATA_KEY = Fernet.generate_key().decode()
ENVIRONMENT = {'OWNLIGHT_API_KEY': API_KEY, 'OWNLIGHT_DATA_KEY': DATA_KEY}

CATALOG = {'models': {
    MODEL: {'profile': {'context': 1000000, 'nodes': 2, 'concurrency': 1, 'format': 'Official mixed precision', 'ttl': 900,
                        'memoryGiB': 105, 'typicalLoadSeconds': 324},
            'engine': 'vllm', 'effortLevels': ['low', 'high', 'max'], 'thinking': True, 'thinkingKey': 'thinking', 'tools': True},
    'deepseek-v4-flash-0731-fast-tp2': {'profile': {'context': 1000000, 'nodes': 2, 'concurrency': 1, 'format': 'Official mixed precision',
                                                    'ttl': 0, 'memoryGiB': 105, 'typicalLoadSeconds': 360, 'diagnostic': True,
                                                    'sourceModel': MODEL}},
    'deepseek-v4.1-flash-exl3-tp2': {'profile': {'context': 1048576, 'nodes': 2, 'concurrency': 2, 'format': 'EXL3 2.0bpw', 'ttl': 900,
                                                 'diagnostic': True, 'memoryGiB': 105, 'typicalLoadSeconds': 900},
                                     'engine': 'vllm', 'effortLevels': ['low', 'high', 'max'], 'thinking': True, 'thinkingKey': 'thinking',
                                     'tools': True, 'storage': {'paths': ['models/hf-deepseek-v41-exl3'], 'launcherSha256': 'a' * 64}},
    'glm-5.3-flash-exl3-tp2': {'profile': {'context': 1000000, 'nodes': 2, 'concurrency': 1, 'format': 'EXL3 4bpw', 'ttl': 900,
                                           'memoryGiB': 106, 'typicalLoadSeconds': 534},
                               'engine': 'vllm', 'effortLevels': ['low', 'high', 'max'], 'thinking': True, 'tools': True},
    'glm-5.3-flash-nvidia-nvfp4-tp2': {'profile': {'context': 900096, 'nodes': 2, 'concurrency': 4, 'format': 'NVFP4', 'ttl': 0,
                                                   'diagnostic': True, 'memoryGiB': 112, 'typicalLoadSeconds': 600},
                                       'engine': 'vllm', 'effortLevels': ['low', 'high', 'max'], 'tools': True, 'memoryReserveGiB': 1.0},
    'qwen3.8-27b-nvfp4': {'profile': {'context': 262144, 'nodes': 1, 'concurrency': 1, 'format': 'NVFP4', 'ttl': 900, 'memoryGiB': 90,
                                      'typicalLoadSeconds': 250},
                          'engine': 'sglang', 'effortLevels': ['low', 'medium', 'xhigh'], 'thinking': True, 'tools': True, 'vision': True},
    'qwen3.8-flash-next-iq4xs': {'profile': {'context': 262144, 'nodes': 1, 'concurrency': 1, 'format': 'IQ4_XS', 'ttl': 900,
                                             'memoryGiB': 95, 'typicalLoadSeconds': 85},
                                 'effortLevels': ['low', 'medium', 'xhigh'], 'thinking': True, 'tools': True, 'vision': True},
    SINGLE: {'profile': {'context': 131072, 'nodes': 1, 'concurrency': 1, 'format': 'MXFP4', 'ttl': 900, 'memoryGiB': 80,
                         'typicalLoadSeconds': 126},
             'effortLevels': ['low', 'medium', 'high'], 'tools': True, 'contextEditable': True},
    'qwen3-coder-next': {'profile': {'context': 131072, 'nodes': 1, 'concurrency': 1, 'format': 'Q8', 'ttl': 900, 'memoryGiB': 95,
                                     'typicalLoadSeconds': 266},
                         'tools': True, 'contextEditable': True},
    'qwen3-235b-a22b': {'profile': {'context': 32768, 'nodes': 1, 'concurrency': 1, 'format': 'Q3_K_XL', 'ttl': 900, 'memoryGiB': 108,
                                    'typicalLoadSeconds': 458},
                        'tools': True, 'contextEditable': True},
    'minimax-m2.5': {'profile': {'context': 65536, 'nodes': 1, 'concurrency': 1, 'format': 'IQ3_M', 'ttl': 900, 'memoryGiB': 104,
                                 'typicalLoadSeconds': 452},
                     'tools': True, 'contextEditable': True},
    'minimax-m2.5-dual-q6-196k': {'profile': {'context': 196608, 'nodes': 2, 'concurrency': 1, 'format': 'UD-Q6_K_XL', 'ttl': 900,
                                              'diagnostic': False, 'memoryGiB': 112, 'typicalLoadSeconds': 900},
                                  'tools': True},
    'deepseek-v4-flash': {'profile': {'context': 131072, 'nodes': 1, 'concurrency': 1, 'format': 'GGUF + MTP', 'ttl': 900, 'memoryGiB': 90,
                                      'typicalLoadSeconds': 40},
                          'engine': 'ds4', 'effortLevels': ['low', 'high', 'max'], 'thinking': True, 'reasoning': 'top-level'},
    'tiny-smoke-test': {'profile': {'context': 4096, 'nodes': 1, 'concurrency': 1, 'format': 'CPU diagnostic', 'ttl': 120,
                                    'diagnostic': True, 'memoryGiB': 4, 'typicalLoadSeconds': 2},
                        'contextEditable': True},
}, 'ninferArtifacts': {
    '81f924d440c27261d820c19a9f8d45794c5aee410f8a68bd358133fa8c0375da': {'file': 'qwen3_8_27b.ninfer', 'name': 'Qwen3.8-27B', 'draft': 'none',
                                                                         'effortLevels': ['low', 'medium', 'high', 'xhigh']},
    '74d2c57145e6ff11d1d2faa79594477f9bc903a611af1fb20218189fbbb77d82': {'file': 'qwen3_8_27b_nvfp4.ninfer', 'name': 'Qwen3.8-27B NVFP4',
                                                                         'draft': 'dflash2', 'effortLevels': ['low', 'medium', 'high', 'xhigh']},
    '9b610a7d051e7c4dbf89adb604bd269d248b643c8f6c7ef75bdb871af92c6f6b': {'file': 'qwen3_6_27b.ninfer', 'name': 'Qwen3.6-27B', 'draft': 'none',
                                                                         'effortLevels': []},
}}

HEAD = {'id': 'head', 'name': 'DGX Spark 1', 'label': 'Spark 1', 'kind': 'dgx-spark', 'role': 'head'}
PARTNER = {'id': 'worker', 'name': 'DGX Spark 2', 'label': 'Spark 2', 'kind': 'dgx-spark', 'role': 'partner', 'ssh': 'owner@192.0.2.12'}
MAC = {'id': 'm3-ultra', 'name': 'Mac Studio M3 Ultra', 'label': 'M3 Ultra', 'kind': 'mac-studio', 'role': 'standalone',
       'ssh': 'owner@192.0.2.21', 'swapUrl': 'http://192.0.2.21:9293', 'python': '/Users/owner/mlx-env/bin/python3', 'home': '/Users/owner'}
PC = {'id': 'dual-5090', 'name': 'Dual RTX 5090 desktop', 'label': 'Dual 5090', 'kind': 'windows-pc', 'role': 'standalone',
      'ssh': 'owner@192.0.2.30', 'swapUrl': 'http://192.0.2.30:9293',
      'python': 'C:/Users/owner/AppData/Local/Programs/Python/Python312/python.exe', 'home': 'C:/Users/owner',
      'models': 'D:/ownlight/models', 'power': {'mac': '00:00:5e:00:53:01', 'broadcast': '192.0.2.255'}}
PAIR = {'id': 'spark-pair', 'name': 'DGX Spark pair', 'label': 'Spark pair', 'members': ['head', 'worker']}


def configure(root, machines=None, groups=None, catalog=None, resident=False, head=None, studio=None, **server):
    """Write a configuration under root, load it and point the server module at it; returns what was loaded.
    Ownlight's managed models live in root/models and its llama-swap profiles in root/profiles."""
    root = Path(root)
    head = {**HEAD, 'models': str(root / 'models'), 'llamaSwap': {'profilesDir': str(root / 'profiles')}, **(head or {})}
    machines = [head, PARTNER] if machines is None else [head if m['id'] == 'head' else m for m in machines]
    document = {'server': {'stateDir': str(root), 'publicApiBase': 'http://192.0.2.10:9292/v1', 'residentModels': resident,
                           'ollamaGateway': {'host': '0.0.0.0', 'port': 11434}, 'catalog': 'catalog.json', **server},
                'machines': machines, 'groups': [PAIR] if groups is None else groups}
    if studio is not None:
        document['studio'] = studio
    if not any(m['id'] == 'head' for m in machines):
        document['machines'] = [head, *machines]
    if 'ollamaUrl' not in head:
        document['machines'][[m['id'] for m in document['machines']].index('head')]['ollamaUrl'] = 'http://127.0.0.1:11435'
    (root / 'config.json').write_text(json.dumps(document))
    (root / 'catalog.json').write_text(json.dumps(CATALOG if catalog is None else catalog))
    loaded = config.load(root / 'config.json', root / 'home')
    s.configure(loaded, ENVIRONMENT)
    return loaded


_initial = tempfile.mkdtemp()
configure(_initial)


class Chunks(httpx.AsyncByteStream):
    """Fake upstream body delivered in the given pieces with a small delay, so timing windows are measurable."""
    def __init__(self, parts, delay=0.005): self.parts = parts; self.delay = delay
    async def __aiter__(self):
        for part in self.parts:
            await asyncio.sleep(self.delay); yield part
    async def aclose(self): pass


def sse(*events):
    return [e if isinstance(e, bytes) else b'data: ' + json.dumps(e, separators=(',', ':')).encode() + b'\n\n' for e in events]
