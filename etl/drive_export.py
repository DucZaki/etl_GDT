"""Minimal Python helper for Hybrid ETL: download Drive files, map headers, flag NEW/UNCHANGED."""
from __future__ import annotations

import csv
import hashlib
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from etl.config import INCOMING_DIR, SQL_DIR, Settings
from etl.db import connect_db, run_sql_file
from etl.drive import download_to_path, list_folder_files
from etl.logger import get_logger
from etl.mapping import is_whitelisted_sheet, load_mapping, match_dataset_for_filename, resolve_headers

UNIFIED_TARGET_COLS = (
    "data_code",
    "order_at",
    "customer_name",
    "phone_number",
    "address",
    "classification",
    "order_details",
    "notes",
    "ads_staff_name",
    "product_name",
    "link",
    "capture_form",
)


def _csv_val(val: Any, col: str) -> str:
    if val is None:
        return ""
    if col == "order_at":
        if isinstance(val, datetime):
            return val.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(val, date):
            return val.strftime("%Y-%m-%d 00:00:00")
    return str(val).replace("\r\n", " ").replace("\n", " ").strip()


def _row_hash(values: list[str]) -> str:
    return hashlib.sha256("\x1f".join(values).encode("utf-8")).hexdigest()


def _load_existing_hashes(stg_conn, table_name: str) -> dict[str, str]:
    with stg_conn.cursor() as cur:
        cur.execute(f"SELECT data_code, row_hash FROM public.{table_name} WHERE data_code IS NOT NULL;")
        return {code: (rhash or "") for code, rhash in cur.fetchall() if code}


def reset_all(settings: Settings) -> dict[str, Any]:
    """Wipe Staging & Business DBs."""
    stg = connect_db(settings.staging_db)
    try:
        with stg.cursor() as cur:
            cur.execute(
                "DROP TABLE IF EXISTS public.stg_luneva_orders, public.stg_luneva_16, "
                "public.stg_luneva_18, public.stg_schema_drift, public.stg_file_state CASCADE;"
            )
        stg.commit()
    finally:
        stg.close()

    biz = connect_db(settings.business_db)
    try:
        run_sql_file(biz, SQL_DIR / "business" / "00_reset_business.sql")
        run_sql_file(biz, SQL_DIR / "business" / "01_init_business.sql")
    finally:
        biz.close()
    return {"status": "reset_ok"}


def fetch_drive_to_csv(settings: Settings, batch_id: str) -> dict[str, Any]:
    """Download LUNEVA 16 & 18, map dynamic headers, flag NEW/UPDATED/UNCHANGED vs unified Staging DB."""
    log = get_logger("etl.drive_export", settings.log_level)
    cfg = load_mapping()
    files = list_folder_files(settings.drive_folder_id or cfg.drive_folder_id, settings.google_api_key)
    matched = [(f, s) for f in files if (s := match_dataset_for_filename(cfg, f.name)) is not None]
    if not matched:
        raise RuntimeError("No LUNEVA 16 / 18 workbooks found in Google Drive folder")

    out_dir = INCOMING_DIR / batch_id
    if out_dir.exists():
        shutil.rmtree(out_dir, ignore_errors=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    stg = connect_db(settings.staging_db)
    try:
        existing = _load_existing_hashes(stg, "stg_luneva_orders")
    finally:
        stg.close()

    drift_rows: list[list[str]] = []
    counts: dict[str, dict[str, int]] = {}
    file_states: list[tuple] = []

    csv_path = out_dir / "luneva_orders.csv"
    header_cols = [
        "batch_id",
        "dataset",
        "source_file",
        "source_sheet",
        "source_row",
        *UNIFIED_TARGET_COLS,
        "row_hash",
        "sync_flag",
    ]

    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header_cols)

        for df, spec in matched:
            xlsx_path, file_hash, size_bytes = download_to_path(df, out_dir)
            file_states.append((df.file_id, df.name, spec.name, file_hash, size_bytes))
            ds_counts = {"NEW": 0, "UPDATED": 0, "UNCHANGED": 0}

            wb = load_workbook(xlsx_path, read_only=True, data_only=True)
            try:
                sheets_ok = 0
                for sname in wb.sheetnames:
                    if not is_whitelisted_sheet(cfg, sname):
                        continue
                    sheets_ok += 1
                    rows = wb[sname].iter_rows(values_only=True)
                    raw_headers = next(rows, None)
                    if not raw_headers:
                        continue
                    res = resolve_headers(spec, raw_headers, fuzzy_threshold=cfg.fuzzy_rename_threshold)
                    for ev in res.drift_events:
                        drift_rows.append([
                            batch_id, spec.name, df.name, sname,
                            ev.drift_type, ev.source_column or "", ev.target_column or "", ev.message,
                        ])
                    for rnum, row in enumerate(rows, start=2):
                        if not any(v is not None and str(v).strip() != "" for v in row):
                            continue
                        mapped = res.extract_mapped_row(row)
                        vals = [_csv_val(mapped.get(c), c) for c in UNIFIED_TARGET_COLS]
                        rhash = _row_hash(vals)
                        code = vals[0]
                        if not code or code not in existing:
                            flag = "NEW"
                        elif existing[code] != rhash:
                            flag = "UPDATED"
                        else:
                            flag = "UNCHANGED"
                        ds_counts[flag] += 1
                        if flag != "UNCHANGED":
                            writer.writerow([batch_id, spec.name, df.name, sname, rnum, *vals, rhash, flag])
                if sheets_ok == 0:
                    raise RuntimeError(f"Workbook {df.name} has no whitelisted sheets {cfg.sheet_whitelist}")
            finally:
                wb.close()
            xlsx_path.unlink(missing_ok=True)
            counts[spec.name] = ds_counts
            log.info(
                "Exported %s -> %s (NEW=%d, UPDATED=%d, UNCHANGED=%d)",
                df.name,
                csv_path.name,
                ds_counts["NEW"],
                ds_counts["UPDATED"],
                ds_counts["UNCHANGED"],
            )

    with (out_dir / "schema_drift.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["batch_id", "dataset", "source_file", "source_sheet", "drift_type", "source_column", "target_column", "message"])
        w.writerows(drift_rows)

    stg = connect_db(settings.staging_db)
    try:
        with stg.cursor() as cur:
            for fid, fname, ds, fhash, sz in file_states:
                cur.execute(
                    """
                    INSERT INTO public.stg_file_state (file_id, file_name, dataset, file_hash, size_bytes, checked_at)
                    VALUES (%s, %s, %s, %s, %s, now())
                    ON CONFLICT (file_id) DO UPDATE
                        SET file_name = EXCLUDED.file_name, file_hash = EXCLUDED.file_hash,
                            size_bytes = EXCLUDED.size_bytes, checked_at = now();
                    """,
                    (fid, fname, ds, fhash, sz),
                )
        stg.commit()
    finally:
        stg.close()

    return {"batch_id": batch_id, "counts": counts, "drift_events": len(drift_rows)}


def cleanup_batch(batch_id: str) -> dict[str, Any]:
    target = INCOMING_DIR / batch_id
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    return {"cleaned": str(target)}
