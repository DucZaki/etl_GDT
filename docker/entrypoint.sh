#!/usr/bin/env bash
set -euo pipefail

export HOP_HOME="${HOP_HOME:-/opt/hop}"
export HOP_PROJECT_NAME="${HOP_PROJECT_NAME:-etl}"
export HOP_PROJECT_FOLDER="/opt/hop/projects/etl"
export HOP_RUN_CONFIG="${HOP_RUN_CONFIG:-local}"
export HOP_STEP_RUNNER="/opt/hop/projects/etl/scripts/hop_step.sh"

cd "$HOP_PROJECT_FOLDER"

# Sync .env -> Hop RDBMS metadata JSONs & scheduled_etl.hwf
python3 -m etl.cli sync-config >/dev/null

# Register Hop project idempotently inside the container's Hop config
if ! /opt/hop/hop-conf.sh -pl 2>/dev/null | grep -qE "^[[:space:]]*${HOP_PROJECT_NAME}[[:space:]]*:"; then
  /opt/hop/hop-conf.sh -pn true >/dev/null 2>&1 || true
  /opt/hop/hop-conf.sh -pc -p "$HOP_PROJECT_NAME" -ph "$HOP_PROJECT_FOLDER" -pkf >/dev/null
fi

MODE="${1:-scheduler}"
shift || true

case "$MODE" in
  once)
    exec /opt/hop/hop-run.sh \
      -j "$HOP_PROJECT_NAME" \
      -r "$HOP_RUN_CONFIG" \
      -f "$HOP_PROJECT_FOLDER/workflows/main_etl.hwf" \
      -p "TRIGGERED_BY=docker" \
      -p "HOP_STEP_RUNNER=$HOP_STEP_RUNNER" \
      "$@"
    ;;
  scheduler)
    exec python3 "$HOP_PROJECT_FOLDER/scripts/scheduler.py" "$@"
    ;;
  api)
    export API_HOST="${API_HOST:-0.0.0.0}"
    exec python3 "$HOP_PROJECT_FOLDER/api/app.py" "$@"
    ;;
  watcher)
    exec python3 "$HOP_PROJECT_FOLDER/scripts/drive_watcher.py" "$@"
    ;;
  *)
    exec "$MODE" "$@"
    ;;
esac
