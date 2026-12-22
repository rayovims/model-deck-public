"""Model Deck's helper on a Windows or Linux PC with NVIDIA GPUs (stdlib; runs over SSH from the head's Model Deck server).

The head's server stays the only control surface. One command per call: read
machine facts, mirror a model's metadata, replace one llama-swap profile file,
or put the machine to sleep. Nothing here loads a model: llama-swap watches
its configuration and reads the profile folder again on its own.
"""
import argparse
import base64
import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
# The server looks for this file in ~/model-deck, or in ~/ownlight on a machine set up under the old name.
FOLDER = "ownlight" if Path(__file__).resolve().parent.name == "ownlight" else "model-deck"
PROFILES = HOME / FOLDER / "profiles"
WINDOWS = sys.platform == "win32"
SWAP_BINARY = HOME / "llama-swap" / ("llama-swap.exe" if WINDOWS else "llama-swap")
SWAP_CONFIG = HOME / "llama-swap" / "config.yaml"
PROFILE = re.compile(r"^deck-[a-f0-9]{16}$")
ARTIFACT = re.compile(r"^[a-f0-9]{24}$")
METADATA = ("config.json", "generation_config.json", "tokenizer_config.json", "chat_template.jinja",
            "chat_template.jinja2", "preprocessor_config.json", "processor_config.json")
METADATA_LIMIT = 4 * 1024 * 1024
HEADER_LIMIT = 64 * 1024 * 1024
GPU_QUERY = "index,name,memory.total,memory.used,utilization.gpu,temperature.gpu,power.draw"


def linux_memory(text):
    """Total and available physical memory in bytes, from /proc/meminfo's kB figures."""
    values = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in ("MemTotal", "MemAvailable"):
            values[key] = int(rest.split()[0]) * 1024
    if len(values) != 2:
        raise OSError("The memory reading failed.")
    return values["MemTotal"], values["MemAvailable"]


def system_memory():
    """Total and available physical memory in bytes, from the kernel."""
    if not WINDOWS:
        return linux_memory(Path("/proc/meminfo").read_text())
    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong), ("available", ctypes.c_ulonglong),
                    ("pageTotal", ctypes.c_ulonglong), ("pageAvailable", ctypes.c_ulonglong), ("virtualTotal", ctypes.c_ulonglong),
                    ("virtualAvailable", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
    status = Status()
    status.length = ctypes.sizeof(Status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError("The memory reading failed.")
    return status.total, status.available


def number(text):
    try:
        return float(text)
    except ValueError:
        return None  # nvidia-smi prints [N/A] for a reading the card lacks.


def parse_gpus(text):
    cards = []
    for line in text.strip().splitlines():
        cells = [c.strip() for c in line.split(",")]
        if len(cells) != 7:
            continue
        index, name, total, used, utilization, temperature, watts = cells
        cards.append({"index": int(index), "name": name, "memoryTotalGiB": round(float(total) / 1024, 1), "memoryUsedGiB": round(float(used) / 1024, 1),
                      "utilization": number(utilization), "temperature": number(temperature), "powerWatts": number(watts)})
    return cards


def gpus():
    out = subprocess.check_output(["nvidia-smi", "--query-gpu=" + GPU_QUERY, "--format=csv,noheader,nounits"], text=True, timeout=8)
    return parse_gpus(out)


def reading(memory, cards, disk_usage):
    """The machine as the head sees it. Memory is the GPUs' plus the system's, which is what a mapped llama.cpp model spans."""
    total, available = memory
    gpu_total = round(sum(c["memoryTotalGiB"] for c in cards), 1)
    gpu_used = round(sum(c["memoryUsedGiB"] for c in cards), 1)
    system_total, system_available = round(total / 2**30, 1), round(available / 2**30, 1)
    values = {"online": True, "memoryTotalGiB": round(system_total + gpu_total, 1), "memoryAvailableGiB": round(system_available + gpu_total - gpu_used, 1),
              "systemMemoryTotalGiB": system_total, "systemMemoryAvailableGiB": system_available,
              "gpuMemoryTotalGiB": gpu_total, "gpuMemoryUsedGiB": gpu_used, "gpus": cards, "disk": disk_usage}
    for key, field in (("utilization", "gpuUtilization"), ("temperature", "temperature")):
        known = [c[key] for c in cards if c[key] is not None]
        if known:
            values[field] = max(known)
    watts = [c["powerWatts"] for c in cards if c["powerWatts"] is not None]
    if watts:
        values["powerWatts"] = round(sum(watts), 1)
    return values


def disk(models):
    anchor = models
    while not anchor.exists() and anchor != anchor.parent:
        anchor = anchor.parent
    usage = shutil.disk_usage(anchor)
    return {"total": usage.total, "free": usage.free}


def telemetry(models):
    return {**reading(system_memory(), gpus(), disk(models)),
            'ninferAvailable': (HOME / FOLDER / 'ninfer-runtime.json').is_file()
                               and (HOME / FOLDER / 'deck_ninfer_launcher.py').is_file()}


def gguf_header_length(path):
    """Bytes from the start of a GGUF to the end of its metadata, walked the way the head parses it."""
    with open(path, "rb") as f:
        def read(n):
            if n < 0 or f.tell() + n > HEADER_LIMIT: raise ValueError("Metadata limit")
            out = f.read(n)
            if len(out) != n: raise ValueError("Truncated metadata")
            return out
        def integer(fmt): return struct.unpack("<" + fmt, read(struct.calcsize(fmt)))[0]
        formats = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
        def skip(kind, depth=0):
            if kind in formats: read(struct.calcsize(formats[kind]))
            elif kind == 8: read(integer("Q"))
            elif kind == 9 and depth <= 1:
                subtype, count = integer("I"), integer("Q")
                if count > 2000000: raise ValueError("Metadata array limit")
                if subtype in formats: read(count * struct.calcsize(formats[subtype]))
                else:
                    for _ in range(count): skip(subtype, depth + 1)
            else: raise ValueError("Invalid metadata type")
        if read(4) != b"GGUF" or integer("I") not in (2, 3): raise ValueError("Unsupported GGUF")
        integer("Q")
        count = integer("Q")
        if count > 100000: raise ValueError("Metadata count limit")
        for _ in range(count):
            read(integer("Q"))
            skip(integer("I"))
        return f.tell()


def first_shard(names):
    """The GGUF the head reads for a model's capabilities: its only file, or the first of its shards."""
    for name in names:
        base = name.rsplit("/", 1)[-1]
        if re.search(r"-00001-of-\d{5}\.gguf$", base) or not re.search(r"-\d{5}-of-\d{5}\.gguf$", base):
            return name
    return None


def metadata(models, ident):
    """What the head needs to judge a model: its small text files, the first GGUF shard cut after its header, and an
    empty placeholder for each vision projector so the head sees that one exists."""
    if not ARTIFACT.fullmatch(ident):
        raise ValueError("Invalid managed artifact.")
    folder = models / ident
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError("The downloaded model is missing from managed storage.")
    files, ggufs = {}, {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(folder)
        if len(relative.parts) > 2:
            continue
        name = relative.as_posix()
        if path.name in METADATA and path.stat().st_size <= METADATA_LIMIT:
            files[name] = path.read_text(encoding="utf8")
        elif path.suffix.lower() == ".gguf":
            if "mmproj" in path.name.lower():
                files[name] = {"base64": ""}
            else:
                ggufs[name] = path
    first = first_shard(sorted(ggufs))
    if first:
        length = gguf_header_length(ggufs[first])
        with open(ggufs[first], "rb") as f:
            files[first] = {"base64": base64.b64encode(f.read(length)).decode()}
    return files


def validate():
    result = subprocess.run([str(SWAP_BINARY), "-config", str(SWAP_CONFIG), "-config-dir", str(PROFILES), "-validate"],
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ValueError("The PC runtime rejected the profile configuration.")


def reload():
    """llama-swap watches its configuration file; a fresh timestamp makes it read the profile folder again."""
    os.utime(SWAP_CONFIG, None)


def write_profile(ident, content):
    """Replace one profile file, keep the previous bytes when llama-swap rejects the result, and reload."""
    if not PROFILE.fullmatch(ident):
        raise ValueError("Invalid profile id.")
    if content is not None and not isinstance(content, str):
        raise ValueError("Invalid profile content.")
    PROFILES.mkdir(parents=True, exist_ok=True)
    path = PROFILES / (ident + ".yaml")
    previous = path.read_text() if path.exists() else None
    if content is None:
        path.unlink(missing_ok=True)
    else:
        temp = path.with_suffix(".pending")
        temp.write_text(content)
        os.replace(temp, path)
    try:
        validate()
    except ValueError:
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(previous)
        raise
    reload()
    return {"previous": previous}


def enable_shutdown_privilege():
    """Turn on SeShutdownPrivilege for this process. Handles are 64-bit, so every call declares its types;
    the default int conversion would truncate the process pseudo-handle and fail to open the token."""
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class Luid(ctypes.Structure):
        _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_int32)]

    class Privileges(ctypes.Structure):
        _fields_ = [("count", ctypes.c_uint32), ("luid", Luid), ("attributes", ctypes.c_uint32)]
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.LookupPrivilegeValueW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.POINTER(Luid)]
    advapi32.AdjustTokenPrivileges.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(Privileges), ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    token = ctypes.c_void_p()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0020 | 0x0008, ctypes.byref(token)):
        raise OSError(f"The helper could not open its own token (Windows error {ctypes.get_last_error()}).")
    try:
        privileges = Privileges(1, Luid(), 0x00000002)
        if not advapi32.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(privileges.luid)):
            raise OSError("The shutdown privilege is unknown here.")
        advapi32.AdjustTokenPrivileges(token, 0, ctypes.byref(privileges), 0, None, None)
        error = ctypes.get_last_error()
        if error:
            raise OSError(f"This account may not put the machine to sleep (Windows error {error}).")
    finally:
        kernel32.CloseHandle(token)


def suspend():
    """Standby, never hibernate: SetSuspendState(hibernate=0, force=0, disableWakeEvent=0) keeps Wake-on-LAN armed."""
    powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
    powrprof.SetSuspendState.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
    powrprof.SetSuspendState.restype = ctypes.c_ubyte
    if not powrprof.SetSuspendState(0, 0, 0):
        raise OSError(f"Windows refused to sleep (Windows error {ctypes.get_last_error()}).")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", default=str(HOME / "models" / FOLDER))
    parser.add_argument("command", choices=("telemetry", "disk", "profile", "reload", "metadata", "sleep"))
    parser.add_argument("ident", nargs="?")
    args = parser.parse_args()
    models = Path(args.models)
    try:
        if args.command == "telemetry":
            result = telemetry(models)
        elif args.command == "disk":
            result = disk(models)
        elif args.command == "reload":
            reload()
            result = {"reloaded": True}
        elif args.command == "metadata":
            result = metadata(models, args.ident or "")
        elif args.command == "sleep" and not WINDOWS:
            # Queuing the job fails at once when suspend is masked or not permitted; systemd starts it a moment after
            # this answer is out.
            if subprocess.run(["sudo", "-n", "systemctl", "suspend", "--no-block"], capture_output=True, timeout=10).returncode:
                raise OSError("This machine refused to sleep: suspend is disabled or this account may not request it.")
            print(json.dumps({"sleeping": True}), flush=True)
            return 0
        elif args.command == "sleep":
            enable_shutdown_privilege()
            # The head reads this answer before the network goes down with the machine.
            print(json.dumps({"sleeping": True}), flush=True)
            time.sleep(1)
            suspend()
            return 0
        else:
            spec = json.loads(sys.stdin.readline(2 * 1024 * 1024))
            result = write_profile(args.ident or "", spec.get("content"))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        message = str(exc) if type(exc) in (ValueError, OSError) else "The PC helper could not complete this operation."
        print(json.dumps({"error": message[:240]}), flush=True)
        return 1
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
