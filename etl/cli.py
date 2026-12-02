"""Minimal CLI entrypoint for Hybrid Apache Hop ETL."""
from __future__ import annotations

import argparse
import json
import sys
import uuid

from etl.config import load_settings
from etl.drive_export import cleanup_batch, fetch_drive_to_csv, mark_staging_init, reset_all
from etl.logger import get_logger
from etl.sync_config import sync_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LUNEVA Hybrid ETL CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("sync-config", help="Sync .env into Hop RDBMS JSONs and scheduled_etl.hwf")
    sub.add_parser("reset-all", help="Reset Staging & Business DBs and clear staging init flag")
    sub.add_parser("mark-staging-init", help="Verify staging schema and write init flag")

    p_fetch = sub.add_parser("fetch-drive", help="Download Drive files & export mapped CSVs for Hop")
    p_fetch.add_argument("--batch-id", default=str(uuid.uuid4()))

    p_clean = sub.add_parser("cleanup", help="Remove temporary CSV folder for a batch")
    p_clean.add_argument("--batch-id", required=True)

    p_err = sub.add_parser("log-error", help="Write workflow failure line to logs/etl_errors.log")
    p_err.add_argument("--batch-id", default="")
    p_err.add_argument("--triggered-by", default="unknown")
    p_err.add_argument("--message", default="Apache Hop workflow execution failed")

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
        elif args.command == "fetch-drive":
            res = fetch_drive_to_csv(settings, args.batch_id)
        elif args.command == "cleanup":
            res = cleanup_batch(args.batch_id)
        elif args.command == "log-error":
            err_log = get_logger("etl.workflow", settings.log_level)
            err_log.error(
                "ETL_FAILED batch_id=%s triggered_by=%s message=%s",
                args.batch_id,
                args.triggered_by,
                args.message,
            )
            res = {"logged": "error", "batch_id": args.batch_id}
        else:
            raise ValueError(f"Unknown command: {args.command}")
        print(json.dumps(res, ensure_ascii=False))
        return 0
    except Exception as exc:
        log.exception("Command %s failed: %s", args.command, exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
