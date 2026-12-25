"""The files of jobs while they are on the head: what came from the owner's computer, and what the machines sent back.

One folder per job: in/ and files.json (what the computer announced), out/ and results.jsonl (what came back, one line
per file as it arrived), log.txt. Nothing here trusts a name: every path is checked before it touches the disk.
"""
import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import tarfile
from pathlib import Path

from .store import Conflict

BLOCK = 4 * 1024 * 1024
MAX_FILES = 50_000
MAX_LOG = 8 * 1024 * 1024
IDENT = r"[a-f0-9]{24}"
PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff")


def relative(value):
    """A path inside a job's folder, as sent: forward slashes, no way out, nothing a machine's disk would refuse."""
    if not isinstance(value, str) or not 1 <= len(value) <= 1000 or len(value.encode(errors="replace")) > 2000:
        raise Conflict("A file's path in the job's folder must have 1 to 1,000 characters.")
    parts = value.split("/")
    # \ud800-\udfff is half a character: a name that is not UTF-8, which no other computer can store.
    if (any(p in ("", ".", "..") or re.search(r"[\x00-\x1f\x7f\\\ud800-\udfff]", p) or len(p.encode()) > 255 for p in parts)
            or re.match(r"[A-Za-z]:", value)):
        raise Conflict(f"“{value[:120].encode(errors='replace').decode()}” is not a path inside the job's folder.")
    return value


class JobFiles:
    def __init__(self, root):
        self.root = Path(root)
        self.arrived = {}  # job -> {path: {size, mtime, sha256}}, read once from results.jsonl

    def folder(self, ident):
        if not re.fullmatch(IDENT, ident):
            raise ValueError("Not a job id.")
        return self.root / ident

    def create(self, ident, files):
        folder = self.folder(ident)
        (folder / "in").mkdir(parents=True)
        (folder / "out").mkdir()
        (folder / "files.json").write_text(json.dumps(files))

    def announced(self, ident):
        try:
            return json.loads((self.folder(ident) / "files.json").read_text())
        except FileNotFoundError:
            return []

    def missing(self, ident):
        """Announced files that are not here in full yet."""
        base = self.folder(ident) / "in"
        def there(row):
            try:
                return (base / row["path"]).stat().st_size == row["size"]
            except OSError:
                return False
        return [row["path"] for row in self.announced(ident) if not there(row)]

    def kept(self, ident):
        """Whether the head still has everything the job was sent with."""
        return (self.folder(ident) / "files.json").exists() and not self.missing(ident)

    async def store(self, ident, path, size, chunks):
        """One uploaded file, hashed while it is written and put in place only when it is whole."""
        base = self.folder(ident) / "in"
        target = base / path
        partial = self.folder(ident) / ("part-" + secrets.token_hex(8))
        digest, written = hashlib.sha256(), 0
        def write(out, block):
            digest.update(block)
            out.write(block)
        try:
            with open(partial, "wb") as out:
                block = bytearray()
                async for chunk in chunks:
                    written += len(chunk)
                    if written > size:
                        raise Conflict(f"{path} is larger than announced. It changed while it was sent: send the job again.")
                    block += chunk
                    if len(block) >= BLOCK:
                        await asyncio.to_thread(write, out, bytes(block))
                        block.clear()
                await asyncio.to_thread(write, out, bytes(block))
            if written != size:
                raise Conflict(f"{path} arrived with {written} of {size} bytes. Send it again.")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)
        return {"path": path, "size": size, "sha256": digest.hexdigest()}

    def reuse(self, old, new):
        """The new job starts with the old one's files, without a second copy on the disk."""
        self.create(new, self.announced(old))
        source, target = self.folder(old) / "in", self.folder(new) / "in"
        for row in self.announced(old):
            place = target / row["path"]
            place.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(source / row["path"], place)
            except OSError:
                shutil.copy2(source / row["path"], place)

    def results(self, ident):
        if ident not in self.arrived:
            rows = {}
            try:
                with open(self.folder(ident) / "results.jsonl") as lines:
                    for line in lines:
                        try:
                            row = json.loads(line)
                        except ValueError:
                            continue  # The last line of a write that was cut off; its file is fetched again.
                        rows[row["path"]] = {k: row[k] for k in ("size", "mtime", "sha256")}
            except FileNotFoundError:
                pass
            self.arrived[ident] = rows
        return self.arrived[ident]

    def result(self, ident, path):
        """A returned file's place on the disk, for a path the job really returned."""
        return self.folder(ident) / "out" / path if path in self.results(ident) else None

    def totals(self, ident):
        rows = dict(self.results(ident))  # More may arrive meanwhile, in another thread.
        pictures = [(row["mtime"], path) for path, row in rows.items() if path.lower().endswith(PICTURES)]
        return {"count": len(rows), "bytes": sum(row["size"] for row in rows.values()), "latest": max(pictures)[1] if pictures else None}

    def pack(self, ident, stream, count):
        """Everything the job was sent with, as a tar stream. Blocking; count is told every block that went out."""
        base = self.folder(ident) / "in"
        with tarfile.open(fileobj=Counted(stream, count), mode="w|", bufsize=1024 * 1024, format=tarfile.PAX_FORMAT) as tar:
            for row in self.announced(ident):
                info = tar.gettarinfo(str(base / row["path"]), arcname=row["path"])
                info.mode = 0o755 if row.get("executable") else 0o644
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with open(base / row["path"], "rb") as source:
                    tar.addfile(info, source)

    def unpack(self, ident, stream, wanted, count):
        """The files a machine sends back. Only the names that were asked for are written. Blocking."""
        base, rows = self.folder(ident) / "out", self.results(ident)
        with tarfile.open(fileobj=Counted(stream, count), mode="r|", bufsize=1024 * 1024) as tar, \
             open(self.folder(ident) / "results.jsonl", "a") as listed:
            for member in tar:
                row = wanted.get(member.name)
                if not row or not member.isfile():
                    raise Conflict("The machine sent back a file nobody asked for.")
                path, partial = relative(member.name), self.folder(ident) / ("part-" + secrets.token_hex(8))
                digest, source = hashlib.sha256(), tar.extractfile(member)
                try:
                    with open(partial, "wb") as out:
                        while block := source.read(BLOCK):
                            digest.update(block)
                            out.write(block)
                    target = base / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(partial, target)
                finally:
                    partial.unlink(missing_ok=True)
                arrived = {"size": member.size, "mtime": row["mtime"], "sha256": digest.hexdigest()}
                listed.write(json.dumps({"path": path, **arrived}) + "\n")
                listed.flush()
                rows[path] = arrived

    def add_log(self, ident, text):
        """Keep output. Of a very long one the end stays: it says how the program went."""
        path = self.folder(ident) / "log.txt"
        if not text:
            return
        with open(path, "a", encoding="utf-8", errors="replace") as log:
            log.write(text)
        if path.stat().st_size > MAX_LOG:
            kept = path.read_bytes()[-MAX_LOG // 2:].decode(errors="ignore")
            path.write_text("[The beginning of the output is left out here.]\n" + kept, encoding="utf-8")

    def log(self, ident, limit=64 * 1024):
        try:
            with open(self.folder(ident) / "log.txt", "rb") as log:
                log.seek(max(0, log.seek(0, os.SEEK_END) - limit))
                return log.read().decode(errors="replace")
        except FileNotFoundError:
            return ""

    def drop_files(self, ident):
        """Forget the copies and keep the log: the row stays in the list."""
        for name in ("in", "out"):
            shutil.rmtree(self.folder(ident) / name, ignore_errors=True)
        for name in ("files.json", "results.jsonl"):
            (self.folder(ident) / name).unlink(missing_ok=True)
        self.arrived.pop(ident, None)

    def drop(self, ident):
        shutil.rmtree(self.folder(ident), ignore_errors=True)
        self.arrived.pop(ident, None)

    def free_gib(self):
        anchor = self.root
        while not anchor.exists():
            anchor = anchor.parent
        return shutil.disk_usage(anchor).free / 1024**3


class Counted:
    """A pipe that tells how much went through it."""
    def __init__(self, stream, count):
        self.stream, self.count = stream, count

    def write(self, block):
        self.stream.write(block)
        self.count(len(block))
        return len(block)

    def read(self, size=-1):
        block = self.stream.read(size)
        self.count(len(block))
        return block
