"""NInfer's WSL process owner. Called only by the PC's llama-swap, which Model Deck's server drives.

Install beside deck_pc.py. ninfer-runtime.json there pins the built binary.
cmdStop verifies the saved process identity before stopping its process group.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
STATE = Path.home() / ('ownlight' if ROOT.name == 'ownlight' else 'model-deck') / 'ninfer-processes'


def process_start(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_text().split(') ', 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def stop(ident):
    marker = STATE / (ident + '.json')
    if not marker.exists(): return
    record = json.loads(marker.read_text())
    pid = record['pid']
    if process_start(pid) != record['start']:
        marker.unlink(missing_ok=True)
        return
    command = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
    if ident.encode() not in command or Path(f'/proc/{pid}/exe').resolve() != Path(record['binary']).resolve():
        raise ValueError('The NInfer process identity changed; cleanup needs inspection.')
    os.killpg(pid, signal.SIGTERM)
    until = time.monotonic() + 35
    while process_start(pid) == record['start'] and time.monotonic() < until:
        time.sleep(.2)
    if process_start(pid) == record['start']:
        os.killpg(pid, signal.SIGKILL)
        until = time.monotonic() + 5
        while process_start(pid) == record['start'] and time.monotonic() < until:
            time.sleep(.1)
    if process_start(pid) == record['start']:
        raise ValueError('NInfer did not release its process. Retry cleanup before loading another model.')
    marker.unlink(missing_ok=True)


def start(ident, port, encoded):
    if not 1024 <= int(port) <= 65535: raise ValueError('Invalid backend port.')
    spec = json.loads(base64.urlsafe_b64decode(encoded))
    if spec['model'] != ident: raise ValueError('The model identity does not match.')
    config = json.loads((ROOT / 'ninfer-runtime.json').read_text())
    binary = Path(config['binary']).resolve(strict=True)
    with binary.open('rb') as executable:
        if hashlib.file_digest(executable, 'sha256').hexdigest() != config['sha256']:
            raise ValueError('The installed NInfer binary changed. Verify it before loading a model.')
    path = Path(spec['path']).resolve(strict=True)
    if not path.name.endswith('.ninfer') or not re.fullmatch('[a-f0-9]{24}', path.parent.name):
        raise ValueError('NInfer must read a verified managed artifact.')
    if not any((path.parent / marker).is_file() for marker in ('.model-deck.json', '.ownlight.json')):
        raise ValueError('The managed download is not verified.')
    opts = spec['settings']
    args = [str(binary), str(path), '--host', '127.0.0.1', '--port', str(port), '--model-id', ident,
            '--device', '0', '--max-context', str(spec['context']), '--max-concurrency', str(spec['parallel']),
            '--kv-capacity', str(opts['kvCapacity']), '--kv-dtype', opts['kvDtype'], '--prefill-chunk', str(opts['prefillChunk']),
            '--host-kv-mib', str(opts['hostKvMiB']), '--device-state-slots', str(opts['deviceStateSlots']),
            '--host-state-slots', str(opts['hostStateSlots']), '--pending-timeout-ms', '600000']
    if opts['speculation'] != 'none':
        args += ['--spec', opts['speculation'], '--draft-tokens', str(opts['draftTokens'])]
        if opts['draftHead']: args += ['--lm-head-draft']
    for key, flag, enabled in [('vision', '--vision', True), ('preserveThinking', '--preserve-thinking', True),
                               ('cudaGraphs', '--no-cuda-graph', False), ('prefixReuse', '--no-prefix-reuse', False)]:
        if opts[key] is enabled: args += [flag]
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = STATE / (ident + '.json')
    if marker.exists(): raise ValueError('This NInfer profile already has a process. Unload it first.')
    # CUDA kernel initialization expects logical device zero. Isolate the
    # selected physical GPU, in the same PCI order used by fleet telemetry.
    environment = {**os.environ, 'CUDA_DEVICE_ORDER': 'PCI_BUS_ID', 'CUDA_VISIBLE_DEVICES': str(opts['device'])}
    log = STATE / (ident + '.log')
    if log.exists() and log.stat().st_size > 8 * 1024 * 1024:
        log.replace(log.with_suffix('.previous.log'))
    # Upstream's operational stderr excludes prompts, outputs and credentials.
    with log.open('ab') as output:
        child = subprocess.Popen(args, env=environment, stdout=output, stderr=output, start_new_session=True)
    marker.write_text(json.dumps({'pid': child.pid, 'start': process_start(child.pid), 'binary': str(binary)}))
    try:
        return child.wait()
    finally:
        marker.unlink(missing_ok=True)


def main():
    action, ident = sys.argv[1:3]
    if not re.fullmatch(r'deck-[a-f0-9]{16}', ident): raise ValueError('Invalid model identity.')
    if action == 'stop': stop(ident); return 0
    if action == 'start': return start(ident, *sys.argv[3:])
    raise ValueError('Unknown runtime action.')


if __name__ == '__main__':
    sys.exit(main())
