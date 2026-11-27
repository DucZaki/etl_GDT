"""CLI entrypoint invoked by Apache Hop actions and operators."""
from __future__ import annotations

import argparse
import json
import sys
import uuid

from etl.config import load_settings
from etl.logger import get_logger
from etl.pipeline_steps import (
    extract_stage,
    load_business,
    log_failure,
    mark_staging_init,
    reset_all,
    validate_and_flag,
    write_logs,
)
from etl.sync_config import sync_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LUNEVA ETL pipeline CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("sync-config", help="Generate Hop RDBMS JSONs and sync schedule from .env")
    sub.add_parser("reset-all", help="Reset Staging & Business DBs and clear staging init flag")
    sub.add_parser("mark-staging-init", help="Verify staging schema and write init flag")

    p_ext = sub.add_parser("extract-stage", help="Extract Drive workbooks into Staging DB")
    p_ext.add_argument("--batch-id", default=str(uuid.uuid4()))
    p_ext.add_argument("--triggered-by", default="manual")

    p_val = sub.add_parser("validate", help="Validate & flag NEW/UPDATED/UNCHANGED/INVALID rows")
    p_val.add_argument("--batch-id", required=True)

    p_log = sub.add_parser("write-log", help="Write ETL logs & delta plan to Business DB")
    p_log.add_argument("--batch-id", required=True)
    p_log.add_argument("--triggered-by", default="manual")

    p_load = sub.add_parser("load-business", help="Load NEW/UPDATED rows into Business DB")
    p_load.add_argument("--batch-id", required=True)

    p_fail = sub.add_parser("log-failure", help="Record failed run")
    p_fail.add_argument("--batch-id", required=True)
    p_fail.add_argument("--triggered-by", default="manual")
    p_fail.add_argument("--error", default="Workflow step failed")

    args = parser.parse_args(argv)
    settings = load_settings()
    log = get_logger("etl.cli", settings.log_level)

    try:
        if args.command == "sync-config":
            res = sync_config(settings)
        elif args.command == "reset-all":
            res = reset_all(settings)
        elif args.command == "mark-staging-init":
            res = mark_staging_init(settings)
        elif args.command == "extract-stage":
            res = extract_stage(settings, args.batch_id, args.triggered_by)
        elif args.command == "validate":
            res = validate_and_flag(settings, args.batch_id)
        elif args.command == "write-log":
            res = write_logs(settings, args.batch_id, args.triggered_by)
        elif args.command == "load-business":
            res = load_business(settings, args.batch_id)
        elif args.command == "log-failure":
            log_failure(settings, args.batch_id, args.triggered_by, args.error)
            res = {"status": "failure_logged", "batch_id": args.batch_id}
        else:
            raise ValueError(f"Unknown command: {args.command}")
        print(json.dumps(res, ensure_ascii=False))
        return 0
    except Exception as exc:
        log.exception("Command %s failed: %s", args.command, exc)
        if hasattr(args, "batch_id") and args.command != "log-failure":
            log_failure(
                settings,
                args.batch_id,
                getattr(args, "triggered_by", "manual"),
                f"{args.command}: {exc}",
            )
        return 1


if __name__ == "__main__":
    sys.exit(main())
