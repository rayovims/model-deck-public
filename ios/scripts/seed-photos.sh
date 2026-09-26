#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# -ne 1 || ! "$1" =~ ^[A-Fa-f0-9-]{36}$ ]]; then
  echo "Usage: $0 DEDICATED-BOOTED-SIMULATOR-UDID" >&2
  exit 2
fi
# Original generated artwork only; no personal Photos library or live data.
xcrun simctl addmedia "$1" Sources/App/Assets.xcassets/AppIcon.appiconset/AppIcon.png
