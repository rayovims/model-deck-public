"""Reload the models the fleet was serving after the head loses power.

ownlight-recover.timer runs this every minute on the head. Each run reads the
server's Ownlight state over loopback and remembers, per admission lane, which
models were ready and whether every machine in the lane was online. When the
head's boot id changes, the head went down with the fleet: every lane that was
online with models before is queued for restore. Machines in those lanes that
have power control get a Wake-on-LAN request during the first hour, and each
queued model is loaded through the server's own `models/load` control once its
lane is back, one load at a time, never evicting anything. A lane is dropped
from the queue when its models are ready, when the owner loads something else
there, after three failed loads of a model, or six hours after the boot.

Only a head reboot starts a restore, so a machine the owner shuts down or puts
to sleep on purpose is never loaded or woken behind their back.

It reads the same configuration file as the server (--config or
OWNLIGHT_CONFIG) for the API listener and the state directory, and the API
key from OWNLIGHT_API_KEY.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config

WAKE_WINDOW = 3600
WAKE_EVERY = 600
RESTORE_WINDOW = 6 * 3600
MAX_ATTEMPTS = 3


def log(message):
    print(f"fleet-recover: {message}", flush=True)


GUARD = STATE_FILE = ""


def call(key, method, path, body=None):
    """Returns (HTTP status, parsed JSON or {}); status 0 when the server did not answer."""
    request = urllib.request.Request(
        f"{GUARD}/bridge/ownlight/{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except ValueError:
            return error.code, {}
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return 0, {}


def error_text(body):
    detail = body.get("error") if isinstance(body, dict) else None
    if isinstance(detail, dict): return detail.get("message", "")
    return detail or (body.get("detail", "") if isinstance(body, dict) else "")


def load_saved():
    try:
        with open(STATE_FILE) as saved:
            return json.load(saved)
    except (FileNotFoundError, ValueError):
        return {}


def save(saved):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE + ".tmp", "w") as out:
        json.dump(saved, out, indent=1)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


def lanes_of(deck):
    online = {m["id"]: bool(m.get("online")) for m in deck.get("machines", [])}
    ready = {}
    for model in deck.get("models", []):
        if model.get("status") == "loaded":
            ready.setdefault(model.get("machine"), []).append(model["id"])
    lanes = {}
    for lane in deck.get("lanes", []):
        machines = lane.get("machines") or [lane["id"]]
        lanes[lane["id"]] = {
            "machines": machines, "held": bool(lane.get("held")),
            "online": all(online.get(m, False) for m in machines),
            "ready": [ident for m in machines for ident in ready.get(m, [])]}
    return lanes


def wake(key, deck, saved, lanes, now):
    power = {m["id"]: m.get("power") or {} for m in deck.get("machines", [])}
    online = {m["id"]: bool(m.get("online")) for m in deck.get("machines", [])}
    woke = saved.setdefault("wokeAt", {})
    for lane in saved["restore"]:
        for machine in lanes.get(lane, {}).get("machines", []):
            if online.get(machine) or not power.get(machine, {}).get("control"): continue
            if now - woke.get(machine, 0) < WAKE_EVERY: continue
            woke[machine] = now
            status, body = call(key, "POST", f"machines/{machine}/wake", {})
            log(f"asked {machine} to wake" if status < 300 and status else
                f"could not wake {machine} (HTTP {status}) {error_text(body)}".rstrip())


def restore(key, deck, saved, lanes, now):
    """Starts at most one load. Returns nothing; progress lives in saved['restore']."""
    known = {m["id"] for m in deck.get("models", [])}
    busy = deck.get("loading") or deck.get("locked") or any(
        op.get("status") == "running" for op in deck.get("operations", []))
    for lane_id in list(saved["restore"]):
        entry = saved["restore"][lane_id]
        lane = lanes.get(lane_id)
        if lane is None or not lane["online"] or lane["held"]: continue
        if any(ident not in entry["models"] for ident in lane["ready"]):
            log(f"{lane_id} is serving a model loaded since the boot; its restore is cancelled")
            del saved["restore"][lane_id]
            continue
        waiting = [ident for ident in entry["models"] if ident not in lane["ready"]]
        for ident in waiting:
            if ident not in known:
                log(f"{ident} is no longer offered on {lane_id}; skipped")
            elif entry["attempts"].get(ident, 0) >= MAX_ATTEMPTS:
                log(f"{ident} failed to load {MAX_ATTEMPTS} times on {lane_id}; skipped")
        waiting = [ident for ident in waiting if ident in known and entry["attempts"].get(ident, 0) < MAX_ATTEMPTS]
        if not waiting:
            restored = all(ident in lane["ready"] for ident in entry["models"])
            log(f"{lane_id} is restored" if restored else f"stopped restoring {lane_id}")
            del saved["restore"][lane_id]
            continue
        if busy: return
        ident = waiting[0]
        status, body = call(key, "POST", "models/load", {"model": ident})
        if status == 409:
            log(f"waiting to load {ident} on {lane_id}: {error_text(body)}")
            return
        entry["attempts"][ident] = entry["attempts"].get(ident, 0) + 1
        log(f"loading {ident} on {lane_id}" if 200 <= status < 300 else
            f"loading {ident} on {lane_id} failed (HTTP {status}) {error_text(body)}".rstrip())
        return


def run(key, boot_file):
    with open(boot_file) as boot:
        boot_id = boot.read().strip()
    status, deck = call(key, "GET", "state")
    if status != 200:
        log(f"the server did not answer (HTTP {status}); nothing to do")
        return
    now = time.time()
    saved = load_saved()
    saved.setdefault("restore", {})
    lanes = lanes_of(deck)
    if saved.get("bootId") and saved["bootId"] != boot_id:
        saved["restore"] = {
            lane: {"models": before["models"], "attempts": {}}
            for lane, before in saved.get("lanes", {}).items() if before.get("online") and before.get("models")}
        saved["bootAt"] = now
        saved["wokeAt"] = {}
        log("the head rebooted; restoring " + (", ".join(
            f"{', '.join(e['models'])} on {lane}" for lane, e in saved["restore"].items()) or "nothing"))
    saved["bootId"] = boot_id
    if saved["restore"] and now - saved.get("bootAt", now) > RESTORE_WINDOW:
        log("gave up restoring " + ", ".join(saved["restore"]) + " six hours after the boot")
        saved["restore"] = {}
    if saved["restore"] and now - saved.get("bootAt", now) < WAKE_WINDOW:
        wake(key, deck, saved, lanes, now)
    if saved["restore"]:
        restore(key, deck, saved, lanes, now)
    remembered = saved.setdefault("lanes", {})
    for lane_id, lane in lanes.items():
        if lane_id in saved["restore"]: continue
        if lane["online"]:
            remembered[lane_id] = {"online": True, "models": lane["ready"]}
        else:
            remembered.setdefault(lane_id, {"models": []})["online"] = False
    save(saved)


def main():
    global GUARD, STATE_FILE
    parser = argparse.ArgumentParser(prog="python -m ownlight_server.recover", description="Restore the fleet's models after the head reboots.")
    parser.add_argument("--config", default=os.environ.get("OWNLIGHT_CONFIG", os.environ.get("MODEL_DECK_CONFIG")), help="the server's configuration file (default: $OWNLIGHT_CONFIG)")
    parser.add_argument("--boot-id", default="/proc/sys/kernel/random/boot_id", help="the file holding this boot's id")
    arguments = parser.parse_args()
    key = os.environ.get("OWNLIGHT_API_KEY", os.environ.get("MODEL_DECK_API_KEY", ""))
    if not arguments.config or not key:
        raise SystemExit("fleet-recover: set OWNLIGHT_CONFIG (or --config) and OWNLIGHT_API_KEY.")
    try:
        settings = config.load(arguments.config, Path.home()).settings
    except config.ConfigError as exc:
        raise SystemExit(f"fleet-recover: {exc}")
    api = settings["api"]
    host = "127.0.0.1" if api["host"] in ("0.0.0.0", "::") else api["host"]
    GUARD = f"http://{'[' + host + ']' if ':' in host else host}:{api['port']}"
    STATE_FILE = os.path.join(settings["stateDir"], "fleet-recover.json")
    run(key, arguments.boot_id)


if __name__ == "__main__":
    sys.exit(main())
