#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."

if command -v xcodegen >/dev/null 2>&1; then
  xcodegen generate
fi
xcodebuild build -project Ownlight.xcodeproj -scheme Ownlight \
  -destination 'generic/platform=iOS Simulator' \
  -derivedDataPath "${OWNLIGHT_DERIVED_DATA:-$PWD/.build/DerivedData}"
