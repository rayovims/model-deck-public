"""Pinned NInfer artifacts and bounded settings for a PC's runtime: under WSL on Windows, native on Linux."""
import base64
import hashlib
import json
import re

from .store import Conflict

# Qualified artifacts by file digest, from the catalog: each names its file, its display name, its draft decoder
# ('none' for MTP only) and the reasoning efforts its template takes.
# A different artifact needs its own compatibility review before it acquires tools/vision controls.
ARTIFACTS = {}


def identity(artifact):
    files = artifact.get('files', []) if artifact else []
    if artifact and artifact.get('format') == 'ninfer' and len(files) == 1:
        entry = ARTIFACTS.get(files[0].get('sha256'))
        if entry and files[0].get('name') == entry['file']:
            return entry
    raise Conflict('This NInfer artifact is not qualified. Choose an official v3 artifact supported by this runtime.')


def capabilities(artifact):
    entry = identity(artifact)
    draft = entry['draft']
    return {'effortLevels': list(entry['effortLevels']),
            'thinking': True, 'contextMax': 262144, 'tools': True, 'vision': True,
            'toolParser': 'ninfer', 'speculationModes': ['none', 'mtp'] + ([draft] if draft != 'none' else [])}


def settings(value, artifact):
    draft = identity(artifact)['draft']
    defaults = {'device': 0, 'speculation': draft if draft != 'none' else 'mtp',
                'draftTokens': 7 if draft != 'none' else 3, 'kvDtype': 'fp8',
                'kvCapacity': 'auto', 'prefillChunk': 1024, 'hostKvMiB': 8192,
                'deviceStateSlots': 1, 'hostStateSlots': 8, 'vision': True,
                'preserveThinking': True, 'cudaGraphs': True, 'prefixReuse': True,
                'draftHead': True}
    if value is None: value = {}
    if not isinstance(value, dict) or set(value) - set(defaults):
        raise Conflict('Use the supported NInfer runtime settings.')
    out = {**defaults, **value}
    for key, low, high in [('device', 0, 31), ('draftTokens', 1, 15), ('prefillChunk', 128, 8192),
                           ('hostKvMiB', 0, 32768), ('deviceStateSlots', 0, 8), ('hostStateSlots', 0, 32)]:
        if type(out[key]) is not int or not low <= out[key] <= high:
            raise Conflict(f'NInfer {key} must be a whole number from {low} to {high}.')
    for key in ('vision', 'preserveThinking', 'cudaGraphs', 'prefixReuse', 'draftHead'):
        if type(out[key]) is not bool: raise Conflict(f'NInfer {key} must be on or off.')
    if out['speculation'] not in capabilities(artifact)['speculationModes']:
        raise Conflict('This artifact does not include the selected speculative decoder.')
    if out['speculation'] == 'mtp' and out['draftTokens'] > 5:
        raise Conflict('MTP supports 1 to 5 draft tokens.')
    if out['kvDtype'] not in ('bf16', 'int8', 'fp8', 'nvfp4', 'k8v4'):
        raise Conflict('Choose BF16, INT8, FP8, NVFP4 or K8V4 for the KV cache.')
    capacity = out['kvCapacity']
    if capacity != 'auto' and (type(capacity) is not int or not 512 <= capacity <= 262144):
        raise Conflict('KV capacity must be automatic or 512 to 262,144 tokens.')
    return out


def wsl_path(path):
    if not re.fullmatch(r'[A-Za-z]:/[^\x00-\x1f\\]+', path):
        raise Conflict('NInfer needs an absolute Windows drive path.')
    return '/mnt/' + path[0].lower() + path[2:]


def config_entry(row, artifact, machine, resident):
    identity(artifact)
    options = settings(row.get('ninfer'), artifact)
    # A Linux PC runs the launcher natively at its registry paths; Windows reaches it through WSL's view of the drive.
    native = machine['kind'] == 'linux-pc'
    path = (lambda p: p) if native else wsl_path
    payload = {'model': row['id'], 'path': path(machine['models'] + '/' + artifact['id'] + '/' + artifact['files'][0]['name']),
               'context': row['profile']['context'], 'parallel': row['parallel'], 'settings': options}
    encoded = base64.urlsafe_b64encode(json.dumps(payload, separators=(',', ':')).encode()).decode()
    revision = hashlib.sha256(encoded.encode()).hexdigest()[:10]
    launcher = path(machine['home'] + '/' + machine['folder'] + '/deck_ninfer_launcher.py')
    # The local, owner-installed launcher chooses the pinned runtime. Arguments
    # carry only validated settings; no client-supplied shell text is executed.
    command = (machine['python'] + ' ' if native else 'wsl.exe --exec python3 ') + launcher
    entry = {'cmd': command + ' start ' + row['id'] + ' ${PORT} ' + encoded,
             'cmdStop': command + ' stop ' + row['id'], 'checkEndpoint': '/health',
             'unloadTimeout': 60, 'ttl': 0 if resident else 900,
             'name': row['name'] + ' ' + str(row['profile']['context']) + ' ctx ' + revision}
    return {'models': {row['id']: entry}, 'groups': {row['id']: {'swap': True, 'exclusive': not resident, 'members': [row['id']]}}}
