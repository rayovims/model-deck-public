"""Model Deck's job runner on a machine of the fleet (stdlib; runs over SSH from the head's Model Deck server).

The head decides which job runs where. One command per call: read what this machine can do, take in a job's files, start
its program, say how far it is, hand back what it wrote, end it, or clear it away. `start` leaves a supervisor behind
(`run`) that belongs to no connection, so a job goes on when the head or its server restarts.

A job lives in jobs/<id>/ beside this file: work/ holds its files, log.txt what its program printed, state.json how far
it is. The supervisor holds a lock on the job's lock file for as long as it lives, which is how the other commands know.
"""
import argparse
import base64
import ctypes
import errno
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import threading
import time
import unicodedata
from pathlib import Path

WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"
if WINDOWS:
    import msvcrt
else:
    import fcntl

ROOT = Path(__file__).resolve().parent / "jobs"
JOB = re.compile(r"[a-f0-9]{24}")
BLOCK = 1024 * 1024  # Files are copied in pieces of this size.
LOG_PIECE = 64 * 1024  # The most of a log one answer carries.
STOP_SECONDS = 10  # A program asked to end has this long before it is made to.
START_SECONDS = 20  # The supervisor's first word after a start.
SETTLED_SECONDS = 5  # A picture nobody has written to for this long is finished.
DISK_FLOOR = 2 * 2**30  # A job that leaves this machine less free disk is ended, before everything else here fails.
# Files a program leaves in passing. Ownlight leaves the same out when it sends a folder.
PASSING = {".git", "node_modules", ".venv", "venv", "__pycache__", "target", ".DS_Store"}
PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".exr", ".hdr", ".tif", ".tiff", ".tga", ".bmp", ".dpx", ".cin", ".jp2"}
RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.IGNORECASE)
PROGRAMS = ("blender", "ffmpeg", "ffprobe", "node", "npx", "python3", "python", "uv", "magick", "openscad", "HandBrakeCLI", "git")
VERSIONS = {"blender": "--version", "ffmpeg": "-version", "node": "--version", "python3": "--version", "python": "--version"}
ENDED = ("done", "failed", "stopped")


class Problem(Exception):
    """Why a command cannot be done, in a sentence for the owner."""


class Unfit(Problem):
    """Why this machine can't store the job's files, however often they are sent."""


def job_folder(ident):
    if not JOB.fullmatch(ident or ""):
        raise Problem("This is not a job's id.")
    return ROOT / ident


# ---------- Files ----------

def safe(name, windows=WINDOWS):
    """A file's path inside the job's folder, or a refusal of anything that could land elsewhere."""
    parts = name.split("/")
    while parts and parts[0] == ".":
        parts = parts[1:]
    if (not parts or any(part in ("", ".", "..") for part in parts) or re.match(r"[A-Za-z]:", name)
            or any(ord(c) < 32 for c in name) or name.startswith(("/", "\\\\"))):
        raise Unfit(f"The name {name!r} does not stay inside the job's folder, so nothing was run.")
    if windows and any(RESERVED.fullmatch(part) or part[-1] in ". " or set(part) & set('<>:"\\|?*') for part in parts):
        raise Unfit(f"Windows can't store a file named {name!r}. Rename it, then send the job again.")
    return "/".join(parts)


def travels(name):
    """Whether the head and every other computer can store a file's path as it is. The head goes by the same rule."""
    try:
        size, longest = len(name.encode()), max(len(part.encode()) for part in name.split("/"))
    except UnicodeEncodeError:  # Half a character: the name isn't UTF-8.
        return False
    return len(name) <= 1000 and size <= 2000 and longest <= 255 and not re.search(r"^[A-Za-z]:|[\x00-\x1f\x7f\\]", name)


def stamp(path):
    found = path.stat()
    return [found.st_size, found.st_mtime_ns]


def open_up(folder):
    """Let this account into every folder below. A link is left alone: what it points to isn't the job's."""
    pending = [str(folder)]
    while pending:
        at = pending.pop()
        os.chmod(at, stat.S_IRWXU)
        pending += [entry.path for entry in os.scandir(at) if entry.is_dir(follow_symlinks=False)]


def clear(folder):
    """Remove a folder with everything in it, what is marked read-only too."""
    def unlock(function, path, _):
        if not WINDOWS or os.path.islink(path):
            raise
        os.chmod(path, stat.S_IRWXU)
        function(path)
    for attempt in range(5):
        try:
            if folder.exists():
                shutil.rmtree(folder, onerror=unlock)
            return
        except OSError:
            if attempt == 4:
                raise
            if WINDOWS:
                time.sleep(.5)  # A file that was just closed stays busy for a moment.
            else:
                open_up(folder)


def receive(ident, stream):
    """Take in the job's files, in place of what an earlier attempt left here."""
    job = job_folder(ident)
    if alive(job):
        raise Problem("This job is still running on this machine. Stop it first.")
    end_leftover(job)
    clear(job)
    work = job / "work"
    work.mkdir(parents=True)
    received, size = {}, 0
    try:
        with tarfile.open(fileobj=stream, mode="r|", bufsize=BLOCK) as tar:
            for member in tar:
                if member.isdir():
                    if member.name.strip("./"):
                        (work / safe(member.name.rstrip("/"))).mkdir(parents=True, exist_ok=True)
                    continue
                name = safe(member.name)
                if not member.isreg():
                    raise Problem(f"{name} is a link or a device, and a job takes only files.")
                target = work / name
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    out = open(target, "xb")
                except (FileExistsError, NotADirectoryError):
                    raise Unfit(f"Two files are called {name} on this machine, which doesn't tell capitals apart. Rename one, then send the job again.")
                except OSError as exc:
                    if exc.errno not in (errno.ENAMETOOLONG, errno.EILSEQ, errno.EINVAL) and not isinstance(exc, FileNotFoundError):
                        raise
                    raise Unfit(f"This machine can't store a file with the path {name!r}. Shorten or rename it, then send the job again.")
                with out:
                    shutil.copyfileobj(tar.extractfile(member), out, BLOCK)
                if not WINDOWS:
                    target.chmod(0o755 if member.mode & 0o100 else 0o644)
                os.utime(target, (member.mtime, member.mtime))
                received[name] = stamp(target)
                size += member.size
    except tarfile.TarError:
        raise Problem("The copy to this machine was cut off. It is sent again from the start.")
    write_json(job / "received.json", received)
    return {"files": len(received), "bytes": size}


def written(work):
    """Every file in the job's folder with its facts, and the folders this account may not look into. Links are no files."""
    pending, closed = [("", str(work))], []
    files = []
    while pending:
        inside, folder = pending.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            closed.append(inside)
            continue
        for entry in entries:
            if entry.name in PASSING or entry.is_symlink():
                continue
            try:
                found = os.lstat(entry.path)  # What Windows lists beside a name is out of date while the file is open.
            except OSError:
                continue  # A program's own passing file, gone since the folder was listed.
            if stat.S_ISREG(found.st_mode):
                files.append((inside + entry.name, entry.path, found))
            elif stat.S_ISDIR(found.st_mode) and not getattr(found, "st_file_attributes", 0) & 0x400:  # A junction is Windows' other link.
                pending.append((inside + entry.name + "/", entry.path))
    return files, closed


def readable(path, facts):
    if not WINDOWS:  # The system's own answer takes macOS longer than all else here.
        return facts.st_uid == os.getuid() and bool(facts.st_mode & stat.S_IRUSR) or os.access(path, os.R_OK)
    try:
        with open(path, "rb"):
            return True
    except OSError:
        return False


def alike(name):
    """A name as this system compares it: macOS and Windows find a file whatever its capitals."""
    return unicodedata.normalize("NFC", name).casefold() if MAC or WINDOWS else name


def rendered_files(job):
    """The files of the frames Blender has finished: their place in that order, and the size and time they had then."""
    found = {}
    for place, line in enumerate(lines(job / "finished.txt")):
        try:
            name, size, changed = json.loads(line)
        except ValueError:  # A power cut can leave zeros.
            continue
        found[alike(name)] = [place, size, changed]
    return found


def results(job, state):
    """The files the program added or changed, and the names of those that can't leave this machine. A picture is final
    once nobody has written to it for a while, what Blender wrote when its frame is whole, and anything else, which may be
    a video still growing, when the program has ended."""
    received = {alike(name): facts for name, facts in read_json(job / "received.json", {}).items()}
    blender, rendered = (job / "plan.json").exists(), rendered_files(job)
    status, now, found = state["status"], time.time(), []
    files, left = written(job / "work")
    for name, path, facts in files:
        if received.get(alike(name)) == [facts.st_size, facts.st_mtime_ns]:
            continue
        if not travels(name) or not WINDOWS and not readable(path, facts):
            left.append(name)
            continue
        if blender:
            final = status == "done" or rendered.get(alike(name), [None])[1:] == [facts.st_size, facts.st_mtime_ns]
        else:
            final = status in ENDED or os.path.splitext(name)[1].lower() in PICTURES and now - facts.st_mtime >= SETTLED_SECONDS
        if WINDOWS and final and not readable(path, facts):
            if status in ENDED:
                left.append(name)
                continue
            final = False  # The program still has it to itself.
        found.append({"path": name, "size": facts.st_size, "mtime": round(facts.st_mtime_ns / 1e9, 3), "final": final})
    # A frame's own picture comes after what else belongs to it: whoever has the picture has the frame.
    found.sort(key=lambda row: (rendered.get(alike(row["path"]), [-1])[0], row["path"]))
    return found, sorted(left)


class Whole:
    """An open file that keeps the length it was announced with, also when a program cuts it short meanwhile. It has
    another time then, so the head fetches it again."""

    def __init__(self, file):
        self.file = file

    def read(self, size):
        return self.file.read(size).ljust(size, b"\0")


def send(ident, paths, stream):
    """The named files as a tar stream. What can't be sent any more is left out: a program may delete its files at any
    time, and the others are still wanted."""
    work = (job_folder(ident) / "work").resolve()
    with tarfile.open(fileobj=stream, mode="w|", bufsize=BLOCK, format=tarfile.PAX_FORMAT) as tar:
        for name in paths:
            try:
                path = work / safe(name)
                if path.resolve() != path or not path.is_file():
                    continue
                file = open(path, "rb")
            except (Problem, OSError, ValueError):
                continue
            with file:
                entry = tarfile.TarInfo(name)
                found = os.fstat(file.fileno())
                entry.size, entry.mtime, entry.mode = found.st_size, found.st_mtime, 0o755 if found.st_mode & 0o100 else 0o644
                tar.addfile(entry, Whole(file))


def read_json(path, default=None):
    for attempt in range(20):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):  # A power cut can leave a file empty.
            return default
        except PermissionError:
            if not WINDOWS or attempt == 19:
                raise
            time.sleep(.05)  # Windows refuses to open a file at the moment it is replaced.


def write_json(path, value):
    pending = path.with_name(f"{path.name}.{os.getpid()}")
    pending.write_text(json.dumps(value), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(pending, path)
            return
        except PermissionError:
            if not WINDOWS or attempt == 19:
                raise
            time.sleep(.05)


def lines(path):
    try:
        return path.read_text(encoding="utf-8").split("\n")[:-1]
    except FileNotFoundError:
        return []


# ---------- The supervisor's lock ----------

def hold(job, patience=0, shared=False):
    """The job's lock, or None while a supervisor has it. The system lets go of it when its holder ends, however it ends.
    Those who only ask share it, so that two asking at once don't take each other for the supervisor."""
    until = time.monotonic() + patience
    while True:
        handle = open(job / "lock", "a+b")
        try:
            if WINDOWS:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            return handle
        except OSError:
            handle.close()
            if time.monotonic() >= until:
                return None
            time.sleep(.1)


def alive(job):
    if not (job / "lock").exists():
        return False
    held = hold(job, patience=.3 if WINDOWS else 0, shared=True)  # Windows has no shared lock here: another who asks lets go at once.
    if held is None:
        return True
    held.close()
    return False


def born(pid):
    """When a process started, as the system words it, so its number is never taken for a later process's."""
    try:
        if MAC:
            return subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip() or None
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError, subprocess.SubprocessError):
        return None


def strays(pid):
    """The processes below this one that began a session or group of their own, with when each started: a signal to the
    program's group doesn't reach them."""
    try:
        out = subprocess.run(["/bin/ps", "-A", "-o", "pid=,ppid=,pgid="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    children, found, pending = {}, {}, [pid]
    for line in out.splitlines():
        child, parent, group = map(int, line.split())
        children.setdefault(parent, []).append((child, group))
    while pending:
        for child, group in children.get(pending.pop(), []):
            pending.append(child)
            if group != pid:
                found[child] = born(child)
    return found


def tell(processes, sign):
    for pid, since in processes.items():
        if since and born(pid) == since:
            try:
                os.kill(pid, sign)
            except OSError:
                pass  # It ended by itself.


def end_leftover(job):
    """End a program whose supervisor is gone. On Windows it ended with its supervisor (Group)."""
    program = (read_json(job / "state.json") or {}).get("program")
    if program and not WINDOWS and program["born"] and born(program["pid"]) == program["born"]:
        others = strays(program["pid"])
        try:
            os.killpg(program["pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass
        tell(others, signal.SIGKILL)


# ---------- Programs ----------

def places():
    """Where programs are on this system beside PATH, which is short over SSH and in a service."""
    home = Path.home()
    found = [Path(sys.executable).parent] if WINDOWS else [home / ".local/bin", Path("/usr/local/bin")]
    if MAC:
        found += [Path("/opt/homebrew/bin"), Path("/Applications/Blender.app/Contents/MacOS"), home / "Applications/Blender.app/Contents/MacOS"]
    elif WINDOWS:
        local, programs = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local")), Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        found += newest(programs / "Blender Foundation", "Blender *", "") + [local / "Microsoft/WinGet/Links", home / "scoop/shims",
                 Path(os.environ.get("ProgramData", "C:/ProgramData")) / "chocolatey/bin", programs / "nodejs", programs / "ffmpeg/bin"]
    else:
        found += [Path("/snap/bin")] + newest(Path("/opt"), "blender-*", "")
    found += newest(home / ".nvm/versions/node", "v*", "bin")
    if not WINDOWS:
        found += [Path(p) for p in ("/usr/bin", "/bin", "/usr/sbin", "/sbin")]
    return [str(p) for p in found if p.is_dir()]


def newest(folder, pattern, inside):
    """The latest version among folders named after theirs."""
    if not folder.is_dir():
        return []
    found = sorted(folder.glob(pattern), key=lambda p: [int(n) for n in re.findall(r"\d+", p.name)])
    return [found[-1] / inside] if found else []


def environment():
    env = dict(os.environ)
    known = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    env["PATH"] = os.pathsep.join(known + [p for p in places() if p not in known])
    env["PYTHONUNBUFFERED"] = "1"  # A Python program's output reaches the log as it is printed.
    if WINDOWS:
        env.setdefault("PYTHONIOENCODING", "utf-8")  # Otherwise Python prints in the code page of the owner's language.
    else:
        env.setdefault("LANG", "en_US.UTF-8" if MAC else "C.UTF-8")
    return env


def program(name, env):
    """Where a program is, or None. Windows puts empty stand-ins for Python in PATH that only open its store."""
    for word in (name, "Blender") if name == "blender" else (name,):
        path = shutil.which(word, path=env["PATH"])
        if path and not (WINDOWS and "WindowsApps" in path and os.path.getsize(path) == 0):
            return path
    return None


def version(path, flag, env):
    try:
        out = subprocess.run([path, flag], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=1.5, env=env)
    except (OSError, subprocess.SubprocessError):
        return ""
    found = re.search(r"\d+(\.\d+)+", out.stdout + out.stderr)
    return found[0] if found else ""


def programs(names, env):
    """Each program that is here with its version, '' for one whose version isn't known. A program is asked once: its
    answer is kept until its file changes."""
    kept = read_json(ROOT / "programs.json", {})
    known, asking = {}, []
    def ask(name, path, mark):
        known[name] = version(path, VERSIONS[name], env)
        if known[name]:
            kept[path] = [mark, known[name]]
    for name in names:
        path = program(name, env)
        if not path:
            continue
        mark = stamp(Path(path))
        if name not in VERSIONS:
            known[name] = ""
        elif kept.get(path, [None])[0] == mark:
            known[name] = kept[path][1]
        else:
            asking.append(threading.Thread(target=ask, args=(name, path, mark)))
    for thread in asking: thread.start()
    for thread in asking: thread.join()
    if asking:
        ROOT.mkdir(exist_ok=True)
        write_json(ROOT / "programs.json", kept)
    return {name: known[name] for name in names if name in known}


# ---------- The machine ----------

class Memory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [(name, ctypes.c_uint64) for name in (
        "total", "available", "pageTotal", "pageAvailable", "virtualTotal", "virtualAvailable", "extended")]


def memory():
    """Total and available memory in bytes."""
    if WINDOWS:
        status = Memory()
        status.length = ctypes.sizeof(Memory)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("The memory reading failed.")
        return status.total, status.available
    if MAC:
        total = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], text=True, timeout=5))
        out = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=5)
        pages = dict(re.findall(r"Pages (free|inactive|speculative):\s*(\d+)", out))
        return total, sum(map(int, pages.values())) * int(re.search(r"page size of (\d+)", out)[1])
    values = dict(re.findall(r"^(MemTotal|MemAvailable):\s*(\d+)", Path("/proc/meminfo").read_text(), re.MULTILINE))
    return int(values["MemTotal"]) * 1024, int(values["MemAvailable"]) * 1024


def processor_times():
    """Idle and total processor time since the system started."""
    if WINDOWS:
        times = [ctypes.c_uint64() for _ in range(3)]
        ctypes.windll.kernel32.GetSystemTimes(*(ctypes.byref(t) for t in times))
        idle, kernel, user = (t.value for t in times)
        return idle, kernel + user  # Windows counts idle time as kernel time.
    values = [int(v) for v in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
    return values[3] + values[4], sum(values)


def load(cores):
    if MAC:
        out = subprocess.check_output(["/bin/ps", "-A", "-o", "%cpu="], text=True, timeout=5)
        return round(min(100, sum(float(v.replace(",", ".")) for v in out.split()) / cores))
    idle, total = processor_times()
    time.sleep(.25)
    idle, total = (after - before for after, before in zip(processor_times(), (idle, total)))
    return round(100 * (1 - idle / total)) if total > 0 else None


class Session(ctypes.Structure):  # WTS_SESSION_INFOW
    _fields_ = [("id", ctypes.c_uint32), ("station", ctypes.c_wchar_p), ("state", ctypes.c_int)]


class SessionFacts(ctypes.Structure):  # WTSINFOEXW; its times count 100 ns
    _fields_ = [("level", ctypes.c_uint64), ("id", ctypes.c_uint32), ("state", ctypes.c_int), ("flags", ctypes.c_int32), ("station", ctypes.c_wchar * 33),
                ("user", ctypes.c_wchar * 21), ("domain", ctypes.c_wchar * 18)] + [(name, ctypes.c_int64) for name in (
                    "logon", "connect", "disconnect", "lastInput", "now")] + [("traffic", ctypes.c_uint32 * 6)]


class SessionProcess(ctypes.Structure):  # WTS_PROCESS_INFOW
    _fields_ = [("session", ctypes.c_uint32), ("pid", ctypes.c_uint32), ("name", ctypes.c_wchar_p), ("owner", ctypes.c_void_p)]


def idle_seconds():
    """How long nobody has used this Windows PC; None when nobody is signed in. Windows tells when a remote session was
    last used, but not the PC's own screen: that counts from when it was locked, and as in use while it isn't."""
    wts, kernel = ctypes.WinDLL("wtsapi32"), ctypes.WinDLL("kernel32")
    wts.WTSQuerySessionInformationW.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
    wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    kernel.OpenProcess.restype, kernel.OpenProcess.argtypes = ctypes.c_void_p, [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel.GetProcessTimes.argtypes = [ctypes.c_void_p] * 5
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]

    def listed(ask, kind):
        rows, count = ctypes.POINTER(kind)(), ctypes.c_uint32()
        if not ask(None, 0, 1, ctypes.byref(rows), ctypes.byref(count)):
            return []
        found = [kind.from_buffer_copy(rows[i]) for i in range(count.value)]
        found = [(row, getattr(row, "name", None)) for row in found]  # A name points into the memory given back next.
        wts.WTSFreeMemory(rows)
        return found

    def locked_for(session, now):
        """Since the sign-in screen came up over the session."""
        for process, name in listed(wts.WTSEnumerateProcessesW, SessionProcess):
            if process.session != session or (name or "").lower() != "logonui.exe":
                continue
            handle, times = kernel.OpenProcess(0x1000, 0, process.pid), [ctypes.c_int64() for _ in range(4)]
            known = handle and kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times))
            if handle:
                kernel.CloseHandle(handle)
            return now - times[0].value if known else 0
        return 0

    idle = []
    for session, _ in listed(wts.WTSEnumerateSessionsW, Session):
        facts, size = ctypes.POINTER(SessionFacts)(), ctypes.c_uint32()
        if session.state != 0 or not wts.WTSQuerySessionInformationW(None, session.id, 25, ctypes.byref(facts), ctypes.byref(size)):
            continue
        found = facts.contents
        if found.user:
            idle.append(found.now - found.lastInput if found.lastInput else locked_for(session.id, found.now) if found.flags == 0 else 0)
        wts.WTSFreeMemory(facts)
    return max(0, min(idle) // 10**7) if idle else None


def look(names):
    env, cores = environment(), os.cpu_count()
    total, available = memory()
    usage = shutil.disk_usage(ROOT.parent)
    gib = lambda n: round(n / 2**30, 1)
    return {"system": "windows" if WINDOWS else "mac" if MAC else "linux", "cores": cores, "load": load(cores),
            "memory": {"availableGiB": gib(available), "totalGiB": gib(total)}, "disk": {"freeGiB": gib(usage.free), "totalGiB": gib(usage.total)},
            "programs": programs(list(dict.fromkeys((*PROGRAMS, *names))), env),
            "jobs": sorted(p.name for p in ROOT.glob("*") if JOB.fullmatch(p.name)),
            "idleSeconds": idle_seconds() if WINDOWS else None,
            "runner": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}  # The head replaces this file when its own differs.


# ---------- Starting ----------

def launch(ident, limit):
    """Start the supervisor so that it belongs to no connection: a unit of the user's systemd, a process Windows' own
    management service creates, or a session of its own."""
    argv = [sys.executable, str(Path(__file__).resolve()), "run", ident]
    if WINDOWS:
        quote = lambda text: "'" + text.replace("'", "''") + "'"
        script = ("$ErrorActionPreference = 'Stop'; $s = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow=[uint16]0}; "
                  "(Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=" + quote(subprocess.list2cmdline(argv)) +
                  "; CurrentDirectory=" + quote(str(ROOT)) + "; ProcessStartupInformation=$s}).ReturnValue")
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode()],
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=60)
        if out.stdout.strip() != "0":
            raise Problem(f"Windows did not start the job (answer {out.stdout.strip()[:40] or out.returncode}). Try again.")
        return
    systemd = None if MAC else shutil.which("systemd-run")
    if systemd:
        env = {**os.environ, "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"}
        # Out of memory ends the program and leaves the supervisor to say so.
        limits = ["-p", f"MemoryMax={int(limit * 2**30)}", "-p", "MemorySwapMax=0"] if limit else []
        unit = [systemd, "--user", "--collect", "--quiet", f"--unit=model-deck-job-{ident}-{time.time_ns()}", "-p", "OOMPolicy=continue", *limits]
        if not subprocess.run(unit + argv, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=30).returncode:
            return
    subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, cwd=ROOT)


def start(ident, spec):
    job = job_folder(ident)
    if not (job / "work").is_dir():
        raise Problem("This job's files are not on this machine.")
    if read_json(job / "state.json"):  # It runs, or ran: the answer to an earlier start was lost on its way.
        return {"started": True}
    if not alive(job):
        write_json(job / "spec.json", spec)
        launch(ident, spec.get("memoryLimitGiB"))
    until = time.monotonic() + START_SECONDS
    while not read_json(job / "state.json"):
        if time.monotonic() >= until:
            raise Problem("The job did not start on this machine within 20 seconds.")
        time.sleep(.1)
    return {"started": True}


# ---------- How far a program is ----------

class Progress:
    """Read from what the program prints: a Blender job's own lines, ffmpeg's clock, 12/250, or 45%. A count that only
    appears once is not progress, so it takes two rising ones. What was reached is never taken back."""

    def __init__(self, blender=False):
        self.blender, self.rest, self.value = blender, "", None
        self.duration, self.seen, self.rank = 0, {}, 0

    def reach(self, done, total, unit, fraction=None):
        fraction = min(1, max(0, done / total if fraction is None else fraction))
        if self.value is None or fraction >= self.value["fraction"]:
            self.value = {"done": done, "total": total, "unit": unit, "fraction": round(fraction, 4)}

    def rising(self, rank, done, total):
        """Whether this count continues one seen before, and nothing better than it is known."""
        before = self.seen.get(rank)
        self.seen[rank] = (done, total)
        if rank < self.rank or not before or before[1] != total or done <= before[0]:
            return False
        self.rank = rank
        return True

    def read(self, text):
        *whole, self.rest = re.split(r"[\r\n]", self.rest + text)
        self.rest = self.rest[-4096:]
        for line in whole:
            (self.frame if self.blender else self.line)(line)

    def frame(self, line):
        told = re.match(r"\[deck\].*\((\d+)/(\d+)\)$", line)
        if told:
            self.reach(int(told[1]), int(told[2]), "frames")
            return
        sample, value = re.match(r"\[deck\] Sample (\d+)/([1-9]\d*)$", line), self.value
        if sample and value and value["done"] < value["total"]:
            self.reach(value["done"], value["total"], "frames", (value["done"] + min(1, int(sample[1]) / int(sample[2])) * .99) / value["total"])

    def line(self, line):
        seconds = lambda h, m, s: int(h) * 3600 + int(m) * 60 + float(s)
        length = re.search(r"Duration: (\d+):(\d\d):(\d\d(?:\.\d+)?)", line)
        if length:
            self.duration = max(self.duration, seconds(*length.groups()))
            return
        clock = re.search(r"\btime=(\d+):(\d\d):(\d\d(?:\.\d+)?)", line)
        if clock and self.duration:
            self.rank = 3
            self.reach(min(self.duration, round(seconds(*clock.groups()), 2)), round(self.duration, 2), "seconds")
            return
        count = re.findall(r"(?<![\d/.:])(\d{1,9}) ?/ ?(\d{1,9})(?![\d/.:])", line)
        if count and 0 <= int(count[-1][0]) <= int(count[-1][1]) and int(count[-1][1]) >= 5:
            done, total = map(int, count[-1])
            if self.rising(2, done, total):
                self.reach(done, total, "steps")
            return
        percent = re.findall(r"(?<![\d.])(\d{1,3}(?:\.\d+)?) ?%", line)
        if percent and float(percent[-1]) <= 100 and self.rising(1, float(percent[-1]), 100):
            self.reach(float(percent[-1]), 100, "percent")


# ---------- Blender ----------

# Runs inside Blender, which is started once for all the frames.
RENDER = r'''"""Written by Model Deck's job runner for this job: renders its frames one by one and says how far it is."""
import filecmp
import glob
import json
import os
import re
import sys
import time

import bpy

with open(sys.argv[sys.argv.index("--") + 1], encoding="utf-8") as file:
    plan = json.load(file)
scene = bpy.context.scene
folder = os.path.join(plan["work"], *plan["output"].split("/"))


def say(text):
    print("[deck] " + text, flush=True)


def give_up(problem):
    with open(plan["problem"], "w", encoding="utf-8") as file:
        file.write(problem)
    say(problem)
    sys.stdout.flush()
    os._exit(3)


def every_file():
    """The job's files by their path in its folder, with the size and time of each."""
    found, pending = {}, [("", plan["work"])]
    while pending:
        inside, at = pending.pop()
        for entry in os.scandir(at):
            if entry.is_dir(follow_symlinks=False):
                if entry.name not in plan["passing"]:
                    pending.append((inside + entry.name + "/", entry.path))
            elif not entry.is_symlink():
                try:
                    facts = os.lstat(entry.path)
                except FileNotFoundError:
                    continue  # An add-on's passing file, gone since the folder was listed.
                found[inside + entry.name] = (facts.st_size, facts.st_mtime_ns)
    return found


def finished(before, start):
    """Note what was written since `before` as whole. The files whose path begins with `start` are the picture itself and
    come last: whoever has the picture then has what else belongs to its frame. Returns whether there is one."""
    now = every_file()
    new = [name for name in sorted(now) if now[name] != before.get(name)]
    pictures = [name for name in new if name.startswith(start) and re.match(r"\D[^/]*$", name[len(start):]) and now[name][0]]
    with open(plan["finished"], "a", encoding="utf-8") as file:
        file.write("".join(json.dumps([name, *now[name]]) + "\n" for name in [n for n in new if n not in pictures] + pictures))
    before.clear()
    before.update(now)
    return bool(pictures)


def literal(path):
    """A path as Blender takes it: since 4.5 it fills in {names}."""
    return path.replace("{", "{{").replace("}", "}}") if bpy.app.version >= (4, 5, 0) else path


def check_version():
    saved, here = tuple(bpy.data.version[:2]), tuple(bpy.app.version[:2])
    if saved > here:
        give_up("This file was saved in Blender %d.%d, and this machine has %s, which would lose part of it. "
                "Update Blender here, or send the job to another machine." % (*saved, bpy.app.version_string))


def missing_files():
    """What the scene uses and this machine doesn't have. A picture no material uses is no loss."""
    unused = {os.path.normpath(bpy.path.abspath(i.filepath, library=i.library)) for i in bpy.data.images if i.users <= int(i.use_fake_user)}
    gone = []
    for path in bpy.utils.blend_paths(absolute=True, packed=True, local=False):
        path = os.path.normpath(path)
        # Blender's own assets are found again by Blender, whatever machine the file names.
        if path.startswith("<") or path in unused or os.path.exists(path) or "/datafiles/assets/" in path.replace("\\", "/"):
            continue
        if re.search("<UDIM>|<UVTILE>", path) and glob.glob(re.sub("<UDIM>|<UVTILE>", "*", glob.escape(path))):
            continue
        if not os.path.splitext(path)[1]:
            say("Not found, and left out: " + path)  # A folder, such as a simulation's empty cache.
            continue
        if path not in gone:
            gone.append(path)
    return gone


def check_names(gone):
    """Blender looks for a file by its name alone, and would take the largest of several."""
    places = {}
    for folder, _, files in os.walk(plan["work"]):
        for name in files:
            places.setdefault(os.path.normcase(name), []).append(os.path.join(folder, name))
    for path in gone:
        name = re.split(r"[\\/]", path)[-1]
        found = places.get(os.path.normcase(name), [])
        if any(not filecmp.cmp(found[0], other, shallow=False) for other in found[1:]):
            give_up("The scene looks for %s, and the folder that was sent has %d different files of that name, so the wrong one could be used. "
                    "In Blender, choose File, External Data, Make Paths Relative, save, then send the job again." % (path, len(found)))


def find_files():
    gone, before = missing_files(), None
    while gone and gone != before:  # A library that was found can miss files of its own.
        check_names(gone)
        try:
            bpy.ops.file.find_missing_files(directory=os.path.join(plan["work"], ""))
        except RuntimeError as problem:
            say(str(problem).strip())
        for library in bpy.data.libraries:
            if library.is_missing and os.path.exists(bpy.path.abspath(library.filepath, library=library.parent)):
                library.reload()
        gone, before = missing_files(), gone
    for path in gone:
        say("Missing: " + path)
    if gone:
        names = [re.split(r"[\\/]", path)[-1] for path in gone]
        listed = ", ".join(names[:8]) + (" and %d more" % (len(names) - 8) if len(names) > 8 else "")
        give_up("%s the scene uses %s not in the folder that was sent: %s. Put %s in the folder, or pack %s into the .blend file, then send the job again."
                % (("One file", "is", listed, "it", "it") if len(names) == 1 else ("%d files" % len(names), "are", listed, "them", "them")))


def tell_samples():
    """How far one frame is, about once a second: a single picture can take an hour."""
    told = [0]

    def report(stats, *_):
        found = re.search(r"Sample (\d+)/(\d+)|Rendering (\d+) / (\d+) samples", str(stats))
        if found and time.time() - told[0] >= 1:
            told[0] = time.time()
            say("Sample %s/%s" % tuple(n for n in found.groups() if n))
    bpy.app.handlers.render_stats.append(report)


def use_cards():
    cycles = [s for s in bpy.data.scenes if s.render.engine == "CYCLES"]
    if scene.render.engine != "CYCLES":
        try:
            import gpu
            gpu.init()
            say("Rendering with %s on %s (%s)." % (scene.render.engine, gpu.platform.renderer_get(), gpu.platform.backend_type_get()))
        except Exception as problem:  # Older Blenders have no say in this here, and render all the same.
            say("Rendering with %s (%s)." % (scene.render.engine, problem))
    if not cycles:
        return
    preferences = bpy.context.preferences.addons["cycles"].preferences
    for kind in () if plan["card"] == "none" else ("OPTIX", "CUDA", "METAL", "HIP", "ONEAPI"):
        try:
            preferences.compute_device_type = kind
        except TypeError:
            continue
        preferences.get_devices()
        cards = [d.name for d in preferences.devices if d.type == kind]
        if not cards:
            continue
        for device in preferences.devices:
            device.use = device.type == kind
        for each in cycles:
            scripted = each.cycles.shading_system and kind != "OPTIX"
            each.cycles.device = "CPU" if scripted else "GPU"
            say("Rendering %s with Cycles on %s." % (each.name, "the processor: only OptiX cards run its Open Shading Language" if scripted
                                                     else "%s (%s)" % (", ".join(cards), kind)))
        return
    for each in cycles:
        each.cycles.device = "CPU"
    say("Rendering with Cycles on the processor" + ("." if plan["card"] == "none" else ": Blender found no graphics card it can use here."))


def render_frame(frame):
    """Render one frame to its number. Since 5.0 the files the compositor writes beside it only carry the number too when
    an animation is rendered, and the scene's own range has to stay: a simulation begins anew with it."""
    render = bpy.ops.render.render
    if "frame_end" in render.get_rna_type().properties:
        scene.render.filepath = literal(os.path.join(folder, ""))
        render(animation=True, frame_start=frame, frame_end=frame)
    else:
        scene.render.filepath = literal(os.path.join(folder, "%04d" % frame))
        render(write_still=True)


def render_frames(frames):
    done = {os.path.splitext(p)[0].casefold() for p in plan["done"]}
    left = [f for f in frames if ("%s/%04d" % (plan["output"], f)).casefold() not in done]
    count = len(frames) - len(left)
    say("Rendering %d frames (%d/%d)" % (len(left), count, len(frames)))
    scene.render.use_overwrite, scene.render.use_placeholder = True, False
    before = every_file()
    for frame in frames[:frames.index(left[-1]) + 1] if left else ():
        scene.frame_set(frame)  # Frames already rendered are stepped through, so a simulation reaches the next one as it should.
        if frame not in left:
            continue
        since = time.time()
        render_frame(frame)
        if not finished(before, "%s/%04d" % (plan["output"], frame)):
            give_up("Blender rendered frame %d and wrote no file for it. Check the scene's output settings." % frame)
        count += 1
        say("Frame %d took %.1f s (%d/%d)" % (frame, time.time() - since, count, len(frames)))


def render_video(frames):
    if plan["frames"]:
        scene.frame_step = 1
    if frames != list(range(frames[0], frames[-1] + 1, scene.frame_step)):
        give_up("This scene is set to write a video, which takes one range of frames, such as 1-250. Send it again with a range, or set the output to an image format.")
    scene.frame_start, scene.frame_end = frames[0], frames[-1]
    stem = plan["stem"].replace("#", "_") + "-"  # Blender puts the frame's number in place of a #.
    scene.render.filepath = literal(os.path.join(folder, stem))
    count = [0]
    say("Rendering %d frames to a video (0/%d)" % (len(frames), len(frames)))

    def report(*_):
        count[0] += 1
        say("Frame %d (%d/%d)" % (scene.frame_current, min(count[0], len(frames)), len(frames)))
    bpy.app.handlers.render_write.append(report)
    before = every_file()
    bpy.ops.render.render(animation=True)
    if not finished(before, plan["output"] + "/" + stem[:-1]):
        give_up("Blender rendered the video and wrote no file for it. Check the scene's output settings.")


try:
    if not bpy.data.filepath:
        give_up("Blender could not open " + plan["file"] + ".")
    check_version()
    find_files()
    use_cards()
    tell_samples()
    os.makedirs(folder, exist_ok=True)
    scene.render.use_file_extension = True
    frames = plan["frames"] or list(range(scene.frame_start, scene.frame_end + 1, scene.frame_step))
    (render_video if scene.render.is_movie_format else render_frames)(frames)
except Exception as problem:
    give_up("Blender stopped: " + " ".join(str(problem).split())[:300])
'''


def frame_list(text):
    """'1-250' and '1,5,9-12' as the frames they name, in that order; None for the scene's own range."""
    frames = []
    for part in (text or "").replace(" ", "").split(","):
        if not part and not frames and not (text or "").strip():
            return None
        found = re.fullmatch(r"(\d{1,7})(?:-(\d{1,7}))?", part)
        if not found or int(found[2] or found[1]) < int(found[1]):
            raise Problem("Write the frames as 1-250 or 1,5,9-12, or leave them out for the scene's own range.")
        frames += range(int(found[1]), int(found[2] or found[1]) + 1)
    return list(dict.fromkeys(frames))


def as_stored(work, name):
    """A folder's path with the capitals it has among the job's files, so that every machine writes to the same one."""
    path = ""
    for part in name.split("/"):
        there = sorted(os.listdir(work / path)) if (work / path).is_dir() else []
        path += (part if part in there else next((each for each in there if each.casefold() == part.casefold()), part)) + "/"
    return path[:-1]


def blender_command(job, spec, env):
    scene = spec["blender"]
    file = safe(scene["file"])
    stem = file.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    output = as_stored(job / "work", safe((scene.get("output") or "").rstrip("/") or f"renders/{stem}"))
    passing = next((part for part in output.split("/") if part in PASSING), None)
    if passing:
        raise Problem(f"Nothing in a folder called {passing} is copied back, so the job was not run. Choose another folder for its output.")
    if not (job / "work" / file).is_file():
        raise Problem(f"{file} is not among the files that were sent.")
    blender = program("blender", env)
    if not blender:
        raise Problem("Blender is not installed on this machine.")
    plan = {"work": str(job / "work"), "file": file, "stem": stem, "output": output, "passing": sorted(PASSING),
            "frames": frame_list(scene.get("frames")), "done": spec.get("done") or [], "card": spec.get("card"),
            "problem": str(job / "problem.txt"), "finished": str(job / "finished.txt")}
    write_json(job / "plan.json", plan)
    (job / "render.py").write_text(RENDER, encoding="utf-8")
    # Without a screen, Blender's OpenGL falls back to the processor on Linux unless this account may use /dev/dri. Vulkan
    # finds the NVIDIA card either way: 0.05 s instead of 2.7 s a frame for the same small EEVEE scene.
    known = [int(n) for n in programs(["blender"], env)["blender"].split(".")[:2] if n]
    vulkan = ["--gpu-backend", "vulkan"] if known >= [4, 5] and os.path.exists("/dev/nvidia0") else []
    # -y lets the scene's own Python drivers run, as they do for the owner; without them it can render wrongly.
    return [blender, "-b", "-y", *vulkan, str(job / "work" / file), "--python-exit-code", "3", "--python", str(job / "render.py"), "--", str(job / "plan.json")]


def shell_command(job, command, env):
    if not WINDOWS:
        return ["/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh", "-c", command]
    shell, script = os.environ.get("COMSPEC", "cmd.exe"), [line for line in command.splitlines() if line.strip()]
    if len(script) == 1:
        return f'"{shell}" /d /s /c "{script[0].strip()}"'
    # cmd.exe takes one line, so several go into a file, with the rules of a batch file: %%i in a for, for one.
    path = f"{job / 'work'}{os.pathsep}{env['PATH']}"
    text = "\r\n".join(["@echo off", "chcp 65001 >nul", *(returning(line, path) for line in script), ""])
    (job / "command.cmd").write_bytes(text.encode("utf-8"))
    return f'"{shell}" /d /c call "{job / "command.cmd"}"'  # Without call, some failures end with exit code 0.


def returning(line, path):
    """A batch file's line that comes back from the batch files it starts, as npm and npx are: without call, they end it."""
    def start(found):
        command = found[2] and shutil.which(found[2].strip('"'), path=path)
        return f"{found[1]}call {found[2]}" if command and command.lower().endswith((".cmd", ".bat")) else found[0]
    return re.sub(r'((?:^|&&?|\|\||\(|\bdo\b)\s*@?)("[^"]+"|[^\s"&|<>()]+)|"[^"]*"', start, line)


# ---------- Running ----------

class Group:
    """The program and everything it starts, ended together."""

    def __init__(self, command, limit, **options):
        self.strays = {}
        if not WINDOWS:
            self.child = subprocess.Popen(command, start_new_session=True, **options)
            return
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.restype = ctypes.c_void_p
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        self.kernel.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        self.kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.kernel.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self.kernel.QueryInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
        size, number = ctypes.c_size_t, ctypes.c_uint32

        class Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            _fields_ = [("processTime", ctypes.c_int64), ("jobTime", ctypes.c_int64), ("flags", number), ("least", size), ("most", size),
                        ("processes", number), ("affinity", size), ("priority", number), ("scheduling", number),
                        ("io", ctypes.c_uint64 * 6), ("processMemory", size), ("jobMemory", size), ("processPeak", size), ("jobPeak", size)]
        limits = Limits(flags=0x2000 | (0x200 if limit else 0), jobMemory=int((limit or 0) * 2**30))  # Ends with its last handle, which is this process's.
        self.job = self.kernel.CreateJobObjectW(None, None)
        if not self.job or not self.kernel.SetInformationJobObject(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise OSError(f"Windows refused to group the job's processes (Windows error {ctypes.get_last_error()}).")
        self.child = subprocess.Popen(command, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, **options)
        if not self.kernel.AssignProcessToJobObject(self.job, int(self.child._handle)) and self.child.poll() is None:
            self.child.kill()
            raise OSError(f"Windows refused to group the job's processes (Windows error {ctypes.get_last_error()}).")

    def ask_to_end(self):
        try:
            if WINDOWS:
                self.child.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                self.strays = strays(self.child.pid)  # Before their parents end, after which nothing tells whose they were.
                os.killpg(self.child.pid, signal.SIGTERM)
                tell(self.strays, signal.SIGTERM)
        except OSError:
            pass  # It has ended, or has no console to be asked through; it is made to end next.

    def running(self):
        """Whether anything of the group is left, also after the program itself has ended."""
        if WINDOWS:
            counted = (ctypes.c_uint32 * 12)()  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: four 64-bit times, then counts.
            return bool(self.kernel.QueryInformationJobObject(self.job, 1, counted, ctypes.sizeof(counted), None) and counted[10])
        for ask, pid in [(os.killpg, self.child.pid)] + [(os.kill, stray) for stray in self.strays]:
            try:
                ask(pid, 0)
                return True
            except (ProcessLookupError, PermissionError):  # macOS says the latter of a group whose last process is ending.
                pass
        return False

    def end(self):
        """End what is left of the group, also after the program itself has ended."""
        if WINDOWS:
            self.kernel.TerminateJobObject(self.job, 1)
        else:
            others = {**self.strays, **strays(self.child.pid)}
            try:
                os.killpg(self.child.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            tell(others, signal.SIGKILL)
        return self.child.wait()


def stay_awake():
    if MAC:
        subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif WINDOWS:
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint32(0x80000000 | 0x00000001))  # Until this thread ends.


def out_of_memory():
    """Whether this job's memory limit ended one of its processes (Linux, in a unit of its own)."""
    try:
        group = Path("/proc/self/cgroup").read_text().strip().rpartition("::")[2]
        events = Path("/sys/fs/cgroup" + group, "memory.events").read_text()
        return int(re.search(r"^oom_kill (\d+)", events, re.MULTILINE)[1]) > 0
    except (OSError, TypeError):
        return False


def last_words(log):
    """The last line a failed program printed, which usually says why."""
    try:
        with open(log, "rb") as file:
            file.seek(max(0, os.path.getsize(log) - 8192))
            text = file.read().decode("utf-8", "replace")
    except OSError:
        return ""
    said = [re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", line).strip() for line in re.split(r"[\r\n]", text)]
    said = [line for line in said if line and line != "Blender quit"]
    return said[-1][:200] if said else ""


def supervise(job, spec, state):
    """Run the program to its end; returns the job's status, its exit code and, for a failure, why."""
    env, limit, log = environment(), spec.get("memoryLimitGiB"), job / "log.txt"
    blender = spec["kind"] == "blender"
    command = blender_command(job, spec, env) if blender else shell_command(job, spec["command"], env)
    progress, offset, asked, crowded = Progress(blender), 0, None, False
    with open(log, "ab") as out:
        group = Group(command, limit, cwd=job / "work", env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    if not WINDOWS:
        state["program"] = {"pid": group.child.pid, "born": born(group.child.pid)}
    saved = float("-inf")  # The clock starts at 0 with the process in older Pythons on macOS.
    try:
        with open(log, "rb") as said:
            while True:
                over = group.child.poll() is not None
                size = os.fstat(said.fileno()).st_size
                said.seek(max(offset, size - 4 * LOG_PIECE))
                progress.read(said.read(max(0, size - said.tell())).decode("utf-8", "replace"))
                offset = said.tell()
                state["progress"] = progress.value
                now = time.monotonic()
                if asked is None and over or asked is not None and (now - asked >= STOP_SECONDS or over and not group.running()):
                    break
                if now - saved >= 1:
                    state["beat"], saved = time.time(), now
                    write_json(job / "state.json", state)
                    crowded = crowded or shutil.disk_usage(job).free < DISK_FLOOR
                if asked is None and (crowded or (job / "stop").exists()):
                    asked = now
                    group.ask_to_end()
                time.sleep(.25)
    finally:
        code = group.end()
    if crowded:
        return "failed", code, "This machine's disk is nearly full, so the job was ended. Free some space there, or run it on another machine."
    if asked is not None:
        return "stopped", code, None
    problem = job / "problem.txt"
    if problem.exists():
        return "failed", code, problem.read_text(encoding="utf-8")
    if code == 0:
        if blender and not lines(job / "finished.txt") and not (progress.value and progress.value["fraction"] == 1):
            return "failed", code, "Blender ended without rendering a frame. Read the log to see why."
        if progress.value:
            state["progress"] = {**progress.value, "done": progress.value["total"], "fraction": 1}
        return "done", code, None
    if limit and out_of_memory():
        return "failed", code, f"The program needed more than the {limit:g} GB of memory a job may use on this machine, so the system ended it."
    words = last_words(log)
    ended = f"The program was ended by signal {-code}" if code < 0 else f"The program ended with exit code {code}"
    return "failed", code, f"{ended}. The last thing it printed: {words}" if words else ended + "."


def run(ident):
    job = job_folder(ident)
    lock = hold(job, patience=5)
    if lock is None or read_json(job / "state.json"):  # Two starts at once: the other one ran it.
        return
    state = {"status": "running", "exitCode": None, "error": None, "progress": None, "startedAt": time.time(), "finishedAt": None}
    write_json(job / "state.json", state)
    try:
        stay_awake()
        status, code, error = supervise(job, read_json(job / "spec.json"), state)
    except Problem as exc:
        status, code, error = "failed", None, str(exc)
    except Exception as exc:
        status, code, error = "failed", None, f"The job could not be run on this machine ({type(exc).__name__}: {exc})."[:400]
    state.pop("program", None)
    state.update(status=status, exitCode=code, error=error, finishedAt=time.time())
    write_json(job / "state.json", state)
    lock.close()


# ---------- Answers ----------

def log_piece(job, offset):
    """The log from a byte offset, or its end without one, cut between characters; the offset to go on from; its size."""
    try:
        with open(job / "log.txt", "rb") as file:
            size = os.fstat(file.fileno()).st_size
            begin = max(0, size - LOG_PIECE) if offset is None else min(offset, size)
            file.seek(begin)
            piece = file.read(LOG_PIECE)
    except FileNotFoundError:
        return "", 0, 0
    if begin + len(piece) < size:
        end = len(piece)
        while end > len(piece) - 4 and piece[end - 1] & 0xC0 == 0x80: end -= 1
        if piece[end - 1] >= 0xC0: piece = piece[:end - 1]
    return piece.decode("utf-8", "replace"), begin + len(piece), size


def state_of(ident, offset=None):
    job = job_folder(ident)
    state = read_json(job / "state.json")
    if not state:
        return {"status": "none", "exitCode": None, "error": None, "progress": None, "log": "", "logSize": 0, "logNext": 0, "results": [],
                "leftBehind": [], "leftBehindCount": 0, "startedAt": None, "finishedAt": None}
    if state["status"] not in ENDED and not alive(job):
        state = read_json(job / "state.json")  # It may have ended between the two looks.
        if state["status"] not in ENDED:
            state.update(status="lost", error="This machine restarted or the job's runner was ended, so the job is no longer running.")
    log, following, size = log_piece(job, offset)
    found, left = results(job, state)
    shown = ["".join(c if c.isprintable() else "\ufffd" for c in name) for name in left[:20]]
    return {**{k: state[k] for k in ("status", "exitCode", "error", "progress", "startedAt", "finishedAt")},
            "log": log, "logSize": size, "logNext": following, "results": found, "leftBehind": shown, "leftBehindCount": len(left)}


def stop(ident):
    job = job_folder(ident)
    if job.is_dir():
        (job / "stop").touch()
    return {"stopping": True}


def remove(ident):
    job = job_folder(ident)
    if job.is_dir():
        if alive(job):
            raise Problem("This job is still running on this machine. Stop it first.")
        end_leftover(job)
        clear(job)
    return {"removed": True}


def spoken():
    """The JSON line a command reads."""
    try:
        value = json.loads(sys.stdin.buffer.readline())
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise Problem("The head's request did not arrive whole. Try again.")
    return value


def answer(args):
    if args.command == "look":
        return look(args.rest)
    ident = args.rest[0] if args.rest else ""
    if args.command == "receive":
        return receive(ident, sys.stdin.buffer)
    if args.command == "start":
        return start(ident, spoken())
    if args.command == "state":
        return state_of(ident, int(args.rest[1]) if len(args.rest) > 1 else None)
    return (stop if args.command == "stop" else remove)(ident)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("look", "receive", "start", "run", "state", "send", "stop", "remove"))
    parser.add_argument("rest", nargs="*", help="the job's id, then an offset for state; more programs to find for look")
    args = parser.parse_args()
    try:
        if args.command == "run":
            run(args.rest[0] if args.rest else "")
            return 0
        if args.command == "send":
            send(args.rest[0] if args.rest else "", spoken().get("paths") or [], sys.stdout.buffer)
            sys.stdout.buffer.flush()
            return 0
        result = answer(args)
    except (Problem, OSError, subprocess.SubprocessError) as exc:
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            message = "This machine's disk is full. Free some space there, then try again."
        else:
            message = str(exc) if isinstance(exc, Problem) else f"The job runner could not complete this on its machine ({exc})."
        print(json.dumps({"error": message[:400], **({"never": True} if isinstance(exc, Unfit) else {})}), flush=True)
        return 1
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
