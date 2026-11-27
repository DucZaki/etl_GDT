"""Config-driven scheduler reading ETL_SCHEDULE_* from .env and running Apache Hop."""
from __future__ import annotations

import argparse
import platform
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from etl.config import load_settings  # noqa: E402
from etl.logger import get_logger  # noqa: E402
from etl.sync_config import sync_config  # noqa: E402


def _run_hop_once(settings, log) -> int:
    hop_home = Path(settings.hop_home)
    is_win = platform.system() == "Windows"
    hop_run = hop_home / ("hop-run.bat" if is_win else "hop-run.sh")
    workflow_file = ROOT_DIR / "workflows" / "main_etl.hwf"
    cmd = [
        str(hop_run),
        "-j",
        settings.hop_project_name,
        "-r",
        settings.hop_run_config,
        "-f",
        str(workflow_file),
        "-p",
        "TRIGGERED_BY=schedule",
    ]
    if not is_win:
        cmd.extend(["-p", f"HOP_STEP_RUNNER={ROOT_DIR / 'scripts' / 'hop_step.sh'}"])
    log.info("Running scheduled Hop workflow: %s", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT_DIR))
    log.info("Scheduled Hop run finished with exit code %d", proc.returncode)
    return proc.returncode


def _seconds_until_next_daily(hhmm: str) -> float:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", hhmm)
    hour, minute = (int(m.group(1)), int(m.group(2))) if m else (2, 0)
    now = datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(1.0, (target - now).total_seconds())


def main() -> int:
    parser = argparse.ArgumentParser(description="Run LUNEVA Apache Hop ETL on .env schedule")
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit")
    args = parser.parse_args()

    settings = load_settings()
    sync_config(settings)
    log = get_logger("etl.scheduler", settings.log_level)

    if args.once:
        return _run_hop_once(settings, log)

    if settings.schedule_mode == "off":
        log.info("ETL_SCHEDULE_MODE=off; scheduler exiting cleanly.")
        return 0

    log.info(
        "Scheduler started (mode=%s, interval=%sm, daily_at=%s)",
        settings.schedule_mode,
        settings.schedule_minutes,
        settings.schedule_daily_at,
    )

    while True:
        settings = load_settings()
        if settings.schedule_mode == "off":
            log.info("ETL_SCHEDULE_MODE=off; stopping scheduler.")
            return 0
        if settings.schedule_mode == "daily":
            wait_sec = _seconds_until_next_daily(settings.schedule_daily_at)
            log.info("Next daily ETL run at %s (in %.0fs)", settings.schedule_daily_at, wait_sec)
            time.sleep(wait_sec)
            _run_hop_once(settings, log)
        else:
            _run_hop_once(settings, log)
            wait_sec = max(60, settings.schedule_minutes * 60)
            log.info("Sleeping %ds before next interval run...", wait_sec)
            time.sleep(wait_sec)


if __name__ == "__main__":
    raise SystemExit(main())
