#!/usr/bin/env bash
# Usage: ./watch.sh <twitch_channel> [--min 5] [--mult 2.5] [--model base] [-v] ...
set -euo pipefail
if [[ $# -lt 1 || "$1" == -* ]]; then
  echo "usage: $0 <twitch_channel> [options]   (see: python3 clipwatch.py -h)" >&2
  exit 1
fi
cd "$(dirname "$0")"
exec python3 -u clipwatch.py "$@"
