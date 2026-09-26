#!/bin/bash
set -euo pipefail
if [[ $# -lt 1 || $# -gt 2 ]]; then
  echo "Usage: $0 path/to/TestResults.xcresult [output-directory]" >&2
  exit 2
fi
result_bundle="$1"
output_directory="${2:-$(dirname "$0")/../.build/qa-attachments}"
mkdir -p "$output_directory"
xcrun xcresulttool export attachments --path "$result_bundle" --output-path "$output_directory"
