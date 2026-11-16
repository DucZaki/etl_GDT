#!/usr/bin/env bash
# Incremental ETL wrapper called by the Hop workflow.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 cleaning/incremental.py "$@"
