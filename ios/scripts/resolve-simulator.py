#!/usr/bin/env python3
"""Resolve a simulator; --ensure-dedicated can create the app's named test device."""

import json
import re
import subprocess
import sys


def fail(message):
    raise SystemExit(f"Simulator selection: {message}")


if len(sys.argv) != 2:
    fail("supply --ensure-dedicated or one Xcode iOS Simulator destination")

dedicated_name = "Ownlight iOS Tests"
ensure_dedicated = sys.argv[1] == "--ensure-dedicated"
destination = f"platform=iOS Simulator,name={dedicated_name},OS=latest" if ensure_dedicated else sys.argv[1]
options = {}
for part in destination.split(","):
    key, separator, value = part.partition("=")
    if not separator or not key.strip() or not value.strip():
        fail(f"invalid destination component {part!r}")
    options[key.strip()] = value.strip()

if options.get("platform") != "iOS Simulator":
    fail("test.sh uses isolated iOS simulators. Set DESTINATION to an iOS Simulator name or UUID.")
if set(options) - {"platform", "id", "name", "OS"}:
    fail("supported destination fields are platform, id, name, and OS")
if not ("id" in options or "name" in options):
    fail("specify a simulator id or name, or omit DESTINATION to use the dedicated Ownlight iOS Tests simulator")

try:
    inventory = json.loads(subprocess.check_output(["xcrun", "simctl", "list", "--json"], text=True))
except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as error:
    fail(f"could not read installed simulators: {error}")

runtimes = {
    runtime["identifier"]: runtime
    for runtime in inventory.get("runtimes", [])
    if runtime.get("isAvailable") and ".iOS-" in runtime["identifier"]
}
candidates = [
    (device, runtimes[runtime_id])
    for runtime_id, devices in inventory.get("devices", {}).items()
    if runtime_id in runtimes
    for device in devices
    if device.get("isAvailable")
]

def runtime_version(runtime):
    return tuple(int(number) for number in re.findall(r"\d+", runtime.get("version", "0")))


if ensure_dedicated:
    if not runtimes:
        fail("install an available iOS runtime in Xcode before running the tests")
    newest_runtime = max(runtimes.values(), key=runtime_version)
    candidates = [(device, runtime) for device, runtime in candidates
                  if device["name"] == dedicated_name and runtime["identifier"] == newest_runtime["identifier"]]
    if not candidates:
        device_type = next((kind for kind in newest_runtime.get("supportedDeviceTypes", [])
                            if ".iPhone-" in kind["identifier"]), None)
        if not device_type:
            fail("the newest available iOS runtime reports no supported iPhone type; choose DESTINATION explicitly")
        print(f"Creating dedicated {dedicated_name} using {device_type['name']} on iOS {newest_runtime['version']}", file=sys.stderr)
        try:
            created_id = subprocess.check_output([
                "xcrun", "simctl", "create", dedicated_name, device_type["identifier"], newest_runtime["identifier"]
            ], text=True).strip()
        except (OSError, subprocess.CalledProcessError) as error:
            fail(f"could not create the dedicated simulator: {error}")
        if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", created_id):
            fail("simctl did not return a valid simulator UUID")
        candidates = [({"udid": created_id, "name": dedicated_name, "state": "Shutdown"}, newest_runtime)]

if "id" in options:
    candidates = [(device, runtime) for device, runtime in candidates
                  if device["udid"].lower() == options["id"].lower()]
    if not candidates:
        fail("the requested UUID is not an available iOS simulator")
else:
    if "name" in options:
        candidates = [(device, runtime) for device, runtime in candidates if device["name"] == options["name"]]
    version = options.get("OS", "latest")
    if version != "latest":
        candidates = [(device, runtime) for device, runtime in candidates if runtime.get("version") == version]
    if not candidates:
        fail("no available simulator matches. Install an iOS runtime in Xcode or set DESTINATION to an available simulator UUID.")
    if version == "latest":
        newest = max(runtime_version(runtime) for _, runtime in candidates)
        candidates = [(device, runtime) for device, runtime in candidates if runtime_version(runtime) == newest]
    if "name" in options and len(candidates) > 1:
        fail("multiple simulators have this name and iOS version; use DESTINATION with an explicit id")

device, runtime = candidates[0]
print(f"Using {device['name']} · iOS {runtime['version']} · {device['udid']}", file=sys.stderr)
print(device["udid"])
