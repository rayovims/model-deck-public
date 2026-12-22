#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."

# All UI tests opt into the in-process fixture backend. No live machines are used.
# Override with a dedicated simulator UDID, for example:
# DESTINATION='platform=iOS Simulator,id=YOUR-UDID' bash scripts/test.sh --ui-only
derived_data="${MODEL_DECK_DERIVED_DATA:-$PWD/.build/DerivedData}"
mode="${1:---all}"
case "$mode" in
  --all|--unit-only|--ui-only) ;;
  *) echo "Usage: $0 [--all|--unit-only|--ui-only]" >&2; exit 2 ;;
esac

# Resolve once so the fixture Photos import and both suites target the same
# device, even when several simulators or iOS runtimes are installed.
if [[ -n "${DESTINATION:-}" ]]; then
  simulator_id="$(python3 scripts/resolve-simulator.py "$DESTINATION")"
else
  # Reuse/create only this app's dedicated simulator; another task may own any
  # other booted device. No simulator is erased or shut down by this script.
  simulator_id="$(python3 scripts/resolve-simulator.py --ensure-dedicated)"
fi
destination="platform=iOS Simulator,id=$simulator_id"

if command -v xcodegen >/dev/null 2>&1; then
  xcodegen generate
fi
common=(-project ModelDeck.xcodeproj -scheme ModelDeck -destination "$destination"
  -derivedDataPath "$derived_data" -parallel-testing-enabled NO)

# Separate the hosted unit suite and UI runner to avoid simulator launch contention.
if [[ "$mode" != "--ui-only" ]]; then
  xcodebuild test "${common[@]}" -only-testing:ModelDeckTests
fi
if [[ "$mode" != "--unit-only" ]]; then
  # The real native Photos picker needs a selectable image on a fresh simulator.
  # This imports only the project's original icon, never personal Photos data.
  xcrun simctl bootstatus "$simulator_id" -b
  ./scripts/seed-photos.sh "$simulator_id"
  xcodebuild test "${common[@]}" -only-testing:ModelDeckUITests
fi
