#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."

if command -v xcodegen >/dev/null 2>&1; then
  xcodegen generate
fi
xcodebuild build -project ModelDeck.xcodeproj -scheme ModelDeck \
  -destination 'generic/platform=iOS Simulator' \
  -derivedDataPath "${MODEL_DECK_DERIVED_DATA:-$PWD/.build/DerivedData}"
