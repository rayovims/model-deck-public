"""Model Deck's helper on the Mac Studio (stdlib; runs over SSH from the head's Model Deck server).

The head's server stays the only control surface. One command per call: read
machine facts, mirror a model's metadata, or replace one llama-swap profile
file and reload the Mac's llama-swap. Nothing here loads a model.
"""
import argparse
import base64
import json
import os
import plistlib
import re
import shutil
import socket
import struct
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from mac_memory import telemetry

HOME = Path.home()
# The server looks for this file in ~/model-deck, or in ~/ownlight on a machine set up under the old name.
FOLDER = "ownlight" if Path(__file__).resolve().parent.name == "ownlight" else "model-deck"
ROOT = HOME / "models" / FOLDER
PROFILES = HOME / FOLDER / "profiles"
SWAP_BINARY = HOME / "llama-swap" / "llama-swap"
SWAP_CONFIG = HOME / "llama-swap" / "config.yaml"
LABEL = f"dev.{FOLDER}.llama-swap"
AGENT = HOME / "Library" / "LaunchAgents" / (LABEL + ".plist")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
PROFILE = re.compile(r"^deck-[a-f0-9]{16}$")
ARTIFACT = re.compile(r"^[a-f0-9]{24}$")
METADATA = ("config.json", "generation_config.json", "tokenizer_config.json", "chat_template.jinja",
            "chat_template.jinja2", "preprocessor_config.json", "processor_config.json")
METADATA_LIMIT = 4 * 1024 * 1024
HEADER_LIMIT = 64 * 1024 * 1024


def disk():
    usage = shutil.disk_usage(HOME)
    return {"total": usage.total, "free": usage.free}


def swap_port():
    """The port llama-swap's LaunchAgent tells it to listen on."""
    with AGENT.open("rb") as file:
        arguments = plistlib.load(file)["ProgramArguments"]
    return int(arguments[arguments.index("-listen") + 1].rpartition(":")[2])


def stopped_runtimes():
    """Models llama-swap lists as ready whose runtime no longer listens on this Mac. When macOS kills a runtime to
    reclaim memory, llama-swap can keep its row as ready, so the model reads as loaded and answers nothing. Empty when
    llama-swap itself does not answer: the head already reads that machine as not serving."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{swap_port()}/running", timeout=3) as reply:
            listing = json.load(reply)
            rows = listing.get("running") if isinstance(listing, dict) else None
    except (OSError, ValueError, KeyError, IndexError, TypeError, plistlib.InvalidFileException):
        return []
    if not isinstance(rows, list):
        return []
    stopped = []
    for row in rows:
        if not isinstance(row, dict) or row.get("state") != "ready" or not isinstance(row.get("proxy"), str):
            continue
        try:
            proxy = urlsplit(row["proxy"])
            host, port = proxy.hostname, proxy.port
        except ValueError:
            continue
        if host not in LOOPBACK or not port or not PROFILE.fullmatch(str(row.get("model"))):
            continue
        # create_connection("localhost") only reports its last error. A refused IPv6
        # socket must not hide a busy IPv4 listener (or the other way around).
        for address in (("127.0.0.1", "::1") if host == "localhost" else (host,)):
            try:
                socket.create_connection((address, port), timeout=1).close()
            except ConnectionRefusedError:
                continue
            except OSError:
                pass  # Slow or uncertain is not stopped.
            break
        else:
            stopped.append(row["model"])
    return stopped


def validate():
    result = subprocess.run([str(SWAP_BINARY), "-config", str(SWAP_CONFIG), "-config-dir", str(PROFILES), "-validate"],
                            capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise ValueError("The Mac runtime rejected the profile configuration.")


def reload():
    subprocess.run(["/bin/launchctl", "kill", "SIGHUP", f"gui/{os.getuid()}/{LABEL}"], check=True, timeout=10)


def write_profile(ident, content):
    """Replace one profile file, keep the previous bytes when llama-swap rejects the result, and reload."""
    if not PROFILE.fullmatch(ident):
        raise ValueError("Invalid profile id.")
    if content is not None and not isinstance(content, str):
        raise ValueError("Invalid profile content.")
    PROFILES.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = PROFILES / (ident + ".yaml")
    previous = path.read_text() if path.exists() else None
    if content is None:
        path.unlink(missing_ok=True)
    else:
        temp = path.with_suffix(".pending")
        temp.write_text(content)
        temp.chmod(0o600)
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


def metadata(ident):
    """What the head reads for a model's capabilities, from the model folder and its snapshot subfolders: the small
    text files, the first GGUF shard cut after its header, and an empty placeholder for each vision projector."""
    if not ARTIFACT.fullmatch(ident):
        raise ValueError("Invalid managed artifact.")
    folder = ROOT / ident
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError("The downloaded model is missing from managed storage.")
    files, ggufs = {}, {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(folder)
        if len(relative.parts) > 2:
            continue
        if path.name in METADATA and path.stat().st_size <= METADATA_LIMIT:
            files[str(relative)] = path.read_text()
        elif path.suffix.lower() == ".gguf":
            if "mmproj" in path.name.lower():
                files[str(relative)] = {"base64": ""}
            else:
                ggufs[str(relative)] = path
    first = first_shard(sorted(ggufs))
    if first:
        length = gguf_header_length(ggufs[first])
        with open(ggufs[first], "rb") as f:
            files[first] = {"base64": base64.b64encode(f.read(length)).decode()}
    return files


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("telemetry", "disk", "profile", "reload", "metadata"))
    parser.add_argument("ident", nargs="?")
    args = parser.parse_args()
    try:
        if args.command == "telemetry":
            result = {**telemetry(), "stoppedRuntimes": stopped_runtimes()}
        elif args.command == "disk":
            result = disk()
        elif args.command == "reload":
            reload()
            result = {"reloaded": True}
        elif args.command == "metadata":
            result = metadata(args.ident or "")
        else:
            spec = json.loads(sys.stdin.readline(2 * 1024 * 1024))
            result = write_profile(args.ident or "", spec.get("content"))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        message = str(exc) if type(exc) is ValueError else "The Mac helper could not complete this operation."
        print(json.dumps({"error": message[:240]}), flush=True)
        return 1
    print(json.dumps(result), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
