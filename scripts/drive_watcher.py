"""Listen for changes to LUNEVA 16 & 18 on Google Drive and trigger Apache Hop."""
from __future__ import annotations

import argparse
import hashlib
import platform
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from etl.config import load_settings  # noqa: E402
from etl.db import connect_db  # noqa: E402
from etl.drive import download_file_bytes, list_folder_files  # noqa: E402
from etl.logger import get_logger  # noqa: E402
from etl.mapping import load_mapping, match_dataset_for_filename  # noqa: E402


def _known_hashes(settings) -> dict[str, str]:
    conn = connect_db(settings.staging_db)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.stg_file_state');")
            if cur.fetchone()[0] is None:
                return {}
            cur.execute("SELECT file_id, file_hash FROM public.stg_file_state;")
            return {fid: (fhash or "") for fid, fhash in cur.fetchall()}
    finally:
        conn.close()


def _trigger_hop(settings, log) -> int:
    hop_home = Path(settings.hop_home)
    hop_run = hop_home / ("hop-run.bat" if platform.system() == "Windows" else "hop-run.sh")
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
        "TRIGGERED_BY=drive_watcher",
    ]
    if platform.system() != "Windows":
        cmd.extend(["-p", f"HOP_STEP_RUNNER={ROOT_DIR / 'scripts' / 'hop_step.sh'}"])
    log.info("Triggering Apache Hop: %s", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT_DIR))
    return proc.returncode


def check_once(settings, log) -> bool:
    mapping_cfg = load_mapping()
    folder_id = settings.drive_folder_id or mapping_cfg.drive_folder_id
    drive_files = list_folder_files(folder_id, settings.google_api_key)
    known = _known_hashes(settings)

    changed = False
    for df in drive_files:
        spec = match_dataset_for_filename(mapping_cfg, df.name)
        if spec is None:
            continue
        fingerprint = df.md5_checksum or ""
        if not fingerprint:
            data = download_file_bytes(df.file_id)
            fingerprint = hashlib.sha256(data).hexdigest()
        prev = known.get(df.file_id)
        if prev != fingerprint:
            log.info("Change detected on Drive file %s (%s): prev=%s new=%s", df.name, df.file_id, prev, fingerprint[:12])
            changed = True

    if changed:
        rc = _trigger_hop(settings, log)
        log.info("Hop execution finished with return code %d", rc)
    else:
        log.info("No Drive changes detected for LUNEVA 16 / 18.")
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description="Poll Google Drive for LUNEVA file changes")
    parser.add_argument("--once", action="store_true", help="Run a single check cycle and exit")
    args = parser.parse_args()

    settings = load_settings()
    log = get_logger("etl.watcher", settings.log_level)

    if args.once:
        check_once(settings, log)
        return 0

    log.info("Starting Drive watcher (interval=%ss, folder=%s)", settings.watch_interval_seconds, settings.drive_folder_id)
    while True:
        try:
            check_once(settings, log)
        except Exception as exc:
            log.exception("Drive watcher cycle error: %s", exc)
        time.sleep(max(10, settings.watch_interval_seconds))


if __name__ == "__main__":
    raise SystemExit(main())
