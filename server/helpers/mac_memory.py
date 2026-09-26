"""Conservative macOS unified-memory admission, with no privileged commands."""
import re
import subprocess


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


def telemetry():
    try:
        total = int(subprocess.check_output(['/usr/sbin/sysctl', '-n', 'hw.memsize'], text=True, timeout=5)) / 2**30
        available = available_gib()
        return {'online': available > 0, 'memoryTotalGiB': round(total, 1), 'memoryAvailableGiB': round(available, 1)}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {'online': False}
