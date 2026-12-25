"""Conservative macOS unified-memory admission, with no privileged commands."""
import json
import re
import subprocess
import sys
from pathlib import Path

GPU_READER = Path(__file__).resolve().parent / 'mac_gpu.py'
GPU_SECONDS = 3  # The reader takes about 0.2 s, and 0.5 s when it has no recent sample to start from.


def parse_vm_stat(text):
    match = re.search(r'page size of (\d+) bytes', text)
    if not match:
        raise ValueError('Missing page size')
    page = int(match.group(1))
    if page not in (4096, 16384):
        raise ValueError('Unexpected page size')
    values = {}
    for line in text.splitlines():
        match = re.fullmatch(r'(Pages [^:]+):\s*(\d+)\.', line.strip())
        if match:
            values[match.group(1)] = int(match.group(2))
    # Purgeable pages overlap other categories; never count them twice. Wired,
    # compressor and active memory cannot fund a model allocation.
    return sum(values[k] for k in ('Pages free', 'Pages inactive', 'Pages speculative')) * page / 2**30


def available_gib():
    try:
        out = subprocess.run(['/usr/bin/vm_stat'], capture_output=True, text=True, check=True, timeout=5)
        return parse_vm_stat(out.stdout)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return 0.0  # Unknown capacity must refuse a new model, never act as infinity.


def gpu():
    """What mac_gpu.py could read. It runs as a process of its own because the system libraries it calls can crash or
    hang, which must never cost the memory reading that admission depends on."""
    values = {}
    try:
        reader = subprocess.Popen([sys.executable, str(GPU_READER)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            lines = reader.communicate(timeout=GPU_SECONDS)[0]
        except subprocess.TimeoutExpired as exc:
            reader.kill()  # Not waited for: a process stuck inside a driver ends only when the driver answers.
            reader.stdout.close()
            lines = exc.output or b''
        for line in lines.splitlines():
            values.update(json.loads(line))
    except (OSError, ValueError):
        pass
    return values


def telemetry():
    try:
        total = int(subprocess.check_output(['/usr/sbin/sysctl', '-n', 'hw.memsize'], text=True, timeout=5)) / 2**30
        available = available_gib()
    except (OSError, ValueError, subprocess.SubprocessError):
        return {'online': False}
    return {**gpu(), 'online': available > 0, 'memoryTotalGiB': round(total, 1), 'memoryAvailableGiB': round(available, 1)}
