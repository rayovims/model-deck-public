"""Reload the models the fleet was serving after the head loses power.

model-deck-recover.timer runs this every minute on the head. Each run reads the
server's Model Deck state over loopback and remembers, per admission lane, which
models were ready and whether every machine in the lane was online. When the
head's boot id changes, the head went down with the fleet: every lane that was
online with models before is queued for restore. Machines in those lanes that
have power control get a Wake-on-LAN request during the first hour, and each
queued model is loaded through the server's own `models/load` control once its
lane is back, one load at a time, never evicting anything. A lane is dropped
from the queue when its models are ready, when the owner loads something else
there, after three failed loads of a model, or six hours after the boot. A
model the owner unloads after the boot is not loaded again.

Only a head reboot starts a restore, so a machine the owner shuts down or puts
to sleep on purpose is never loaded or woken behind their back.

It reads the same configuration file as the server (--config or
MODEL_DECK_CONFIG) for the API listener and the state directory, and the API
key from MODEL_DECK_API_KEY.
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
from .names import setting
from .store import Store

WAKE_WINDOW = 3600
WAKE_EVERY = 600
RESTORE_WINDOW = 6 * 3600
MAX_ATTEMPTS = 3


def log(message):
    print(f"fleet-recover: {message}", flush=True)


GUARD = STATE_FILE = ""
STORE = None  # The server's guard.sqlite: its audit trail says what the owner changed since the boot.


def call(key, method, path, body=None):
    """Returns (HTTP status, parsed JSON or {}); status 0 when the server did not answer."""
    request = urllib.request.Request(
        f"{GUARD}/bridge/model-deck/{path}", method=method,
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
        # The state passes llama-swap's own word through ("ready"); "loaded" is
        # what Model Deck's readers call it.
        if model.get("status") in ("ready", "loaded"):
            ready.setdefault(model.get("machine"), []).append(model["id"])
    # What each machine's runtime reports running, so a model the catalog leaves out is remembered too. Restore loads
    # only what the catalog still offers and reports the rest.
    for row in deck.get("runningModels", []):
        if row.get("state") == "ready" and row["model"] not in ready.get(row.get("machine"), []):
            ready.setdefault(row.get("machine"), []).append(row["model"])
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


def unloaded_by_owner(since):
    """Models the owner unloaded since the boot, '*' for an unload of every model (or an older server's row, which
    named none)."""
    rows = STORE.query("SELECT action, subject, detail FROM audit WHERE at >= ? AND (action = 'deck.resident-unloaded-by-choice'"
                       " OR (action = 'deck.control-completed' AND detail = 'unload'))", (int(since),))
    # A model unloaded to make room is the first word of "<victim> for <model>".
    return {row["detail"].split(" for ")[0] if row["action"] == "deck.resident-unloaded-by-choice" else row["subject"] or "*" for row in rows}


def skipped(saved, lane_id, ident, reason):
    report = saved["report"]["skipped"]
    if not any(row["lane"] == lane_id and row["model"] == ident for row in report):
        report.append({"lane": lane_id, "model": ident, "reason": reason})


def skip_reason(ident, lane_id, entry, known, owner):
    if ident in owner or "*" in owner: return f"{ident} was unloaded by the owner after the boot"
    if ident not in known: return f"{ident} is no longer offered on {lane_id}"
    if entry["attempts"].get(ident, 0) >= MAX_ATTEMPTS: return f"{ident} failed to load {MAX_ATTEMPTS} times on {lane_id}"
    return None


def restore(key, deck, saved, lanes, now):
    """Starts at most one load. Returns nothing; progress lives in saved['restore']."""
    known = {m["id"] for m in deck.get("models", [])}
    # A model the server lists as unavailable (its machine or its runtime is not answering, its launcher is missing)
    # waits; asking would only be refused, and the other lanes are restored meanwhile.
    unavailable = {m["id"]: m.get("unavailableReason") or "the server lists it as unavailable" for m in deck.get("models", []) if m.get("available") is False}
    owner = unloaded_by_owner(saved.get("bootAt", now))
    # A locked machine raises state.locked too, but holds only its own lane, which reads held.
    fleet_locked = deck.get("locked") and not any(lane.get("quarantined") for lane in deck.get("lanes", []))
    busy = deck.get("loading") or fleet_locked or any(
        op.get("status") == "running" for op in deck.get("operations", []))
    for lane_id in list(saved["restore"]):
        entry = saved["restore"][lane_id]
        lane = lanes.get(lane_id)
        if lane is None or not lane["online"] or lane["held"]: continue
        if any(ident not in entry["models"] for ident in lane["ready"]):
            log(f"{lane_id} is serving a model loaded since the boot; its restore is cancelled")
            for ident in entry["models"]:
                if ident not in lane["ready"]: skipped(saved, lane_id, ident, f"{lane_id} is serving a model loaded since the boot")
            del saved["restore"][lane_id]
            continue
        waiting = [ident for ident in entry["models"] if ident not in lane["ready"]]
        for ident in waiting:
            reason = skip_reason(ident, lane_id, entry, known, owner)
            if reason:
                log(reason + "; skipped")
                skipped(saved, lane_id, ident, reason)
        waiting = [ident for ident in waiting if not skip_reason(ident, lane_id, entry, known, owner)]
        if not waiting:
            restored = all(ident in lane["ready"] for ident in entry["models"])
            log(f"{lane_id} is restored" if restored else f"stopped restoring {lane_id}")
            back = [ident for ident in entry["models"] if ident in lane["ready"]]
            if back: saved["report"]["restored"][lane_id] = back
            del saved["restore"][lane_id]
            continue
        for ident in waiting:
            if ident in unavailable: log(f"waiting to load {ident} on {lane_id}: {unavailable[ident]}")
        waiting = [ident for ident in waiting if ident not in unavailable]
        if not waiting: continue
        if busy: return
        ident = waiting[0]
        status, body = call(key, "POST", "models/load", {"model": ident})
        if status == 409:
            log(f"waiting to load {ident} on {lane_id}: {error_text(body)}")
            continue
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
        saved["report"] = {"bootAt": now, "queued": {}, "restored": {}, "skipped": [], "gaveUp": [], "gaveUpAt": None}
        log("the head rebooted; restoring " + (", ".join(
            f"{', '.join(e['models'])} on {lane}" for lane, e in saved["restore"].items()) or "nothing"))
    saved["bootId"] = boot_id
    restoring = bool(saved["restore"])
    if restoring:
        # A restore an older recover started has no report yet.
        saved.setdefault("report", {"bootAt": saved.get("bootAt", now), "queued": {}, "restored": {}, "skipped": [], "gaveUp": [], "gaveUpAt": None})
    if saved["restore"] and now - saved.get("bootAt", now) > RESTORE_WINDOW:
        log("gave up restoring " + ", ".join(saved["restore"]) + " six hours after the boot")
        saved["report"].update(gaveUp=list(saved["restore"]), gaveUpAt=now)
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
    if restoring:
        # The server shows this row to the owner: what came back, what did not and why.
        saved["report"].update(updatedAt=now, queued={
            lane_id: [ident for ident in entry["models"] if ident not in lanes.get(lane_id, {}).get("ready", [])]
            for lane_id, entry in saved["restore"].items()})
        STORE.set_setting("deck.recovery", json.dumps(saved["report"]))
    save(saved)


def main():
    global GUARD, STATE_FILE, STORE
    parser = argparse.ArgumentParser(prog="python -m model_deck_server.recover", description="Restore the fleet's models after the head reboots.")
    parser.add_argument("--config", default=setting("CONFIG"), help="the server's configuration file (default: $MODEL_DECK_CONFIG)")
    parser.add_argument("--boot-id", default="/proc/sys/kernel/random/boot_id", help="the file holding this boot's id")
    arguments = parser.parse_args()
    key = setting("API_KEY")
    if not arguments.config or not key:
        raise SystemExit("fleet-recover: set MODEL_DECK_CONFIG (or --config) and MODEL_DECK_API_KEY.")
    try:
        settings = config.load(arguments.config, Path.home()).settings
    except config.ConfigError as exc:
        raise SystemExit(f"fleet-recover: {exc}")
    api = settings["api"]
    host = "127.0.0.1" if api["host"] in ("0.0.0.0", "::") else api["host"]
    GUARD = f"http://{'[' + host + ']' if ':' in host else host}:{api['port']}"
    STATE_FILE = os.path.join(settings["stateDir"], "fleet-recover.json")
    STORE = Store(Path(settings["stateDir"]) / "guard.sqlite")
    run(key, arguments.boot_id)


if __name__ == "__main__":
    sys.exit(main())
