"""Model Deck's bounded Hugging Face transfer worker (stdlib; also runs over SSH).

stdin: one immutable job spec, then pause/resume/cancel JSON lines.
stdout: progress JSON lines only. EOF cancels; no orphan download after disconnect.
"""
import errno
import hashlib
import argparse
import json
import os
import re
import shutil
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

COMMIT = re.compile(r"^[a-f0-9]{40}$")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
IDENT = re.compile(r"^[a-f0-9]{24}$")
RESERVE = 8 * 1024**3
CHUNK = 1024 * 1024


class DiskFull(ValueError):
    """The disk holding the models has no room for the download and its reserve."""


class Cancelled(Exception):
    pass


def safe_name(value):
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ValueError("Invalid model filename.")
    if "\\" in value or "\x00" in value or any(ord(c) < 32 for c in value):
        raise ValueError("Invalid model filename.")
    parts = value.split("/")
    if any(p in ("", ".", "..") for p in parts) or value.startswith("/"):
        raise ValueError("Invalid model filename.")
    return value


def inside(root, name):
    safe_name(name)
    candidate = root / name
    if root.is_symlink() or candidate.is_symlink() or any(p.is_symlink() for p in candidate.parents if p != root.parent):
        raise ValueError("Symbolic links are not permitted in managed storage.")
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise ValueError("Invalid model filename.")
    return candidate


def allowed_host(host):
    return host == "huggingface.co" or host.endswith(".huggingface.co") or host == "hf.co" or host.endswith(".hf.co")


class HubRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != "https" or not allowed_host(parsed.hostname or "") or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise ValueError("The download redirected outside Hugging Face.")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and parsed.hostname != "huggingface.co":
            redirected.remove_header("Authorization")
        return redirected


class Control:
    def __init__(self, source=None):
        self.cancelled = threading.Event()
        self.paused = threading.Event()
        if source is not None:
            threading.Thread(target=self.read, args=(source,), daemon=True).start()

    def read(self, source):
        try:
            for line in source:
                try:
                    action = json.loads(line).get("action")
                except (ValueError, AttributeError):
                    continue
                if action == "cancel":
                    self.cancelled.set()
                elif action == "pause":
                    self.paused.set()
                elif action == "resume":
                    self.paused.clear()
        finally:
            self.cancelled.set()

    def check(self):
        while self.paused.is_set() and not self.cancelled.is_set():
            time.sleep(0.1)
        if self.cancelled.is_set():
            raise Cancelled()


def emit(**value):
    print(json.dumps(value, separators=(",", ":")), flush=True)


def verify(path, item, control):
    if path.stat().st_size != item["size"]:
        raise ValueError("Downloaded file size does not match Hugging Face.")
    digest = hashlib.sha256() if item.get("sha256") else hashlib.sha1()
    if not item.get("sha256"):
        digest.update(("blob " + str(item["size"]) + "\0").encode())
    with path.open("rb") as f:
        while block := f.read(CHUNK):
            control.check()
            digest.update(block)
    expected = item.get("sha256") or item.get("oid")
    if not expected or digest.hexdigest() != expected:
        raise ValueError("Downloaded file checksum does not match Hugging Face.")


def validate_spec(spec):
    if not isinstance(spec, dict) or not REPO.fullmatch(spec.get("repo", "")) or not COMMIT.fullmatch(spec.get("revision", "")) or not IDENT.fullmatch(spec.get("id", "")):
        raise ValueError("Invalid pinned download.")
    files = spec.get("files")
    if not isinstance(files, list) or not 1 <= len(files) <= 4096:
        raise ValueError("Invalid download manifest.")
    seen = set()
    for item in files:
        name = safe_name(item.get("name"))
        if name in (".model-deck.json", ".ownlight.json"):
            raise ValueError("This filename is reserved for Model Deck.")
        if name in seen:
            raise ValueError("Duplicate filename.")
        seen.add(name)
        if type(item.get("size")) is not int or item["size"] < 0:
            raise ValueError("File sizes must be known before downloading.")
        digest = item.get("sha256") or item.get("oid")
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}" if item.get("sha256") else "[a-f0-9]{40}", digest):
            raise ValueError("File checksum unavailable.")
    ordered = sorted(seen)
    if any(b.startswith(a + "/") for a, b in zip(ordered, ordered[1:])):
        raise ValueError("Model filenames conflict with their directories.")
    return files


def transfer(spec, root, control, report=emit, opener=None):
    files = validate_spec(spec)
    root = Path(root).expanduser()
    if root.is_symlink():
        raise ValueError("Managed storage cannot be a symbolic link.")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    stage = inside(root, ".partial/" + spec["id"])
    final = inside(root, spec["id"])
    stage.mkdir(parents=True, exist_ok=True, mode=0o700)
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), HubRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    total = sum(f["size"] for f in files)
    if final.exists():
        # Idempotence after a controller restart between publication and ACK.
        for item in files:
            verify(inside(final, item["name"]), item, control)
        report(status="completed", bytes=total, total=total, file="")
        return
    completed = 0
    began = time.monotonic()
    last_report = 0.0
    received = 0
    for item in files:
        control.check()
        path = inside(stage, item["name"])
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if item["size"] == 0 and not path.exists():
            path.touch(mode=0o600)
        offset = path.stat().st_size if path.exists() else 0
        if offset > item["size"]:
            path.unlink()
            offset = 0
        remaining = sum(max(0, f["size"] - min(f["size"], inside(stage, f["name"]).stat().st_size if inside(stage, f["name"]).exists() else 0)) for f in files)
        if shutil.disk_usage(root).free < remaining + RESERVE:
            raise DiskFull("Not enough free disk space. Keep at least 8 GiB free.")
        if offset < item["size"]:
            url = "https://huggingface.co/" + spec["repo"] + "/resolve/" + spec["revision"] + "/" + urllib.parse.quote(item["name"], safe="/") + "?download=true"
            for attempt in range(4):
                control.check()
                offset = path.stat().st_size if path.exists() else 0
                if offset == item["size"]:
                    break
                headers = {"User-Agent": "ModelDeck/1.0", "Accept-Encoding": "identity"}
                if offset:
                    headers["Range"] = f"bytes={offset}-"
                if spec.get("token"):
                    headers["Authorization"] = "Bearer " + spec["token"]
                try:
                    with opener.open(urllib.request.Request(url, headers=headers), timeout=15) as response:
                        if response.headers.get("Content-Encoding", "identity").lower() not in ("identity", ""):
                            raise ValueError("Unexpected compressed download response.")
                        status = getattr(response, "status", 200)
                        if status == 206:
                            content_range = response.headers.get("Content-Range", "")
                            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
                            if not match or tuple(map(int, match.groups())) != (offset, item["size"] - 1, item["size"]):
                                raise ValueError("Unexpected partial download response.")
                        elif status == 200:
                            offset = 0
                        else:
                            raise ValueError("Hugging Face rejected the file request.")
                        with path.open("ab" if offset else "wb") as out:
                            while True:
                                control.check()
                                block = (response.read1(CHUNK) if hasattr(response, "read1") else response.read(CHUNK))
                                if not block:
                                    break
                                if offset + len(block) > item["size"]:
                                    raise ValueError("The download exceeded its declared size.")
                                if shutil.disk_usage(root).free < len(block) + RESERVE:
                                    raise DiskFull("Download paused to protect free disk space.")
                                out.write(block)
                                offset += len(block)
                                received += len(block)
                                t = time.monotonic()
                                if t - last_report >= 0.3 or offset == item["size"]:
                                    report(status="downloading", bytes=completed + offset, total=total, file=item["name"], speed=received / max(0.01, t - began))
                                    last_report = t
                            out.flush()
                            os.fsync(out.fileno())
                    if offset != item["size"]:
                        raise OSError("Incomplete download.")
                    break
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    if exc.errno == errno.ENOSPC:
                        raise DiskFull("The disk ran out of space.") from None
                    if attempt == 3:
                        raise ValueError("Download interrupted. Resume to retry the remaining bytes.")
                    for _ in range(10 * (attempt + 1)):
                        control.check()
                        time.sleep(0.1)
        report(status="verifying", bytes=completed + item["size"], total=total, file=item["name"])
        try:
            verify(path, item, control)
        except ValueError:
            path.unlink(missing_ok=True)
            raise
        completed += item["size"]
    control.check()
    metadata = {k: spec[k] for k in ("id", "repo", "revision", "files")}
    inside(stage, ".model-deck.json").write_text(json.dumps(metadata))
    control.check()
    os.replace(stage, final)
    report(status="completed", bytes=total, total=total, file="")


def main():
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--root", default=str(Path.home() / "models" / ("ownlight" if Path(__file__).resolve().parent.name == "ownlight" else "model-deck")))
        parser.add_argument("--delete")
        args = parser.parse_args()
        if args.delete:
            if not IDENT.fullmatch(args.delete):
                raise ValueError("Invalid managed artifact.")
            root = Path(args.root)
            for name in (args.delete, ".partial/" + args.delete):
                path = inside(root, name)
                if path.exists():
                    shutil.rmtree(path)
            emit(status="deleted")
            return 0
        line = sys.stdin.readline(4 * 1024 * 1024)
        if not line.endswith("\n"):
            raise ValueError("Invalid or oversized download specification.")
        spec = json.loads(line)
        control = Control(sys.stdin)
        transfer(spec, Path(args.root), control)
    except Cancelled:
        emit(status="paused", error="Download paused. Verified partial files are kept for resuming.")
    except DiskFull as exc:
        emit(status="failed", reason="disk_full", free=shutil.disk_usage(Path(args.root).expanduser()).free, error=str(exc))
        return 1
    except Exception as exc:
        # Do not print URLs, redirect query credentials, tokens, or tracebacks.
        message = str(exc) if type(exc) is ValueError else "The download worker stopped. Resume to retry."
        emit(status="failed", error=message[:240])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
