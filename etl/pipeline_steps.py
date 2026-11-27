"""Core 4-stage ETL execution steps invoked by Apache Hop."""
from __future__ import annotations

import json
import shutil
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from psycopg2 import sql
from psycopg2.extras import Json, execute_values

from etl.config import (
    BATCH_LOGS_DIR,
    INCOMING_DIR,
    SQL_DIR,
    STAGING_INIT_FLAG,
    STATE_DIR,
    Settings,
)
from etl.db import connect_db, run_sql_file
from etl.drive import download_to_path, list_folder_files
from etl.logger import get_logger
from etl.mapping import (
    is_whitelisted_sheet,
    load_mapping,
    match_dataset_for_filename,
    resolve_headers,
)
from etl.validator import validate_and_clean_row


def _json_safe(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, float):
        if value != value:
            return None
        return int(value) if value.is_integer() else value
    return value


def reset_all(settings: Settings) -> dict[str, Any]:
    """Wipe Business DB & Staging DB cleanly and clear the staging-init flag."""
    log = get_logger("etl.reset", settings.log_level)
    stg_conn = connect_db(settings.staging_db)
    try:
        with stg_conn.cursor() as cur:
            cur.execute(
                """
                DROP TABLE IF EXISTS
                    public.stg_batches,
                    public.stg_raw_orders,
                    public.stg_row_snapshot,
                    public.stg_schema_drift,
                    public.stg_file_state
                CASCADE;
                """
            )
        stg_conn.commit()
    finally:
        stg_conn.close()

    if STAGING_INIT_FLAG.exists():
        STAGING_INIT_FLAG.unlink()

    biz_conn = connect_db(settings.business_db)
    try:
        run_sql_file(biz_conn, SQL_DIR / "business" / "00_reset_business.sql")
        run_sql_file(biz_conn, SQL_DIR / "business" / "01_init_business.sql")
        run_sql_file(biz_conn, SQL_DIR / "business" / "02_init_logging.sql")
    finally:
        biz_conn.close()

    log.info("Reset completed: Staging DB wiped, Business DB reset & initialized, init flag removed.")
    return {"status": "reset_ok"}


def mark_staging_init(settings: Settings) -> dict[str, Any]:
    """Verify Staging DB tables exist and create staging_initialized.flag."""
    log = get_logger("etl.init", settings.log_level)
    stg_conn = connect_db(settings.staging_db)
    try:
        with stg_conn.cursor() as cur:
            cur.execute("SELECT to_regclass('public.stg_raw_orders');")
            reg = cur.fetchone()[0]
            if reg is None:
                run_sql_file(stg_conn, SQL_DIR / "staging" / "01_init_staging.sql")
    finally:
        stg_conn.close()

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STAGING_INIT_FLAG.write_text(datetime.now().isoformat(), encoding="utf-8")
    log.info("Staging initialized and flag written to %s", STAGING_INIT_FLAG)
    return {"flag": str(STAGING_INIT_FLAG)}


def extract_stage(settings: Settings, batch_id: str, triggered_by: str) -> dict[str, Any]:
    """Step 1: Download LUNEVA 16 & 18 from Drive, map whitelisted sheets, insert into Staging DB."""
    log = get_logger("etl.extract", settings.log_level)
    mapping_cfg = load_mapping()
    folder_id = settings.drive_folder_id or mapping_cfg.drive_folder_id
    drive_files = list_folder_files(folder_id, settings.google_api_key)

    matched_files = []
    for df in drive_files:
        spec = match_dataset_for_filename(mapping_cfg, df.name)
        if spec is not None:
            matched_files.append((df, spec))

    if not matched_files:
        raise RuntimeError(f"No LUNEVA 16 / 18 workbooks found in Drive folder {folder_id}")

    batch_dir = INCOMING_DIR / batch_id
    staged_rows: list[tuple] = []
    drift_rows: list[tuple] = []
    file_states: list[tuple] = []
    per_dataset_counts: dict[str, int] = {}

    for df, spec in matched_files:
        local_path, file_hash, size_bytes = download_to_path(df, batch_dir)
        log.info("Downloaded %s (%d bytes, sha256=%s...)", df.name, size_bytes, file_hash[:12])
        file_states.append((df.file_id, df.name, spec.name, file_hash, size_bytes, batch_id))

        wb = load_workbook(local_path, read_only=True, data_only=True)
        try:
            whitelisted_found = 0
            for sheet_name in wb.sheetnames:
                if not is_whitelisted_sheet(mapping_cfg, sheet_name):
                    continue
                whitelisted_found += 1
                ws = wb[sheet_name]
                rows_iter = ws.iter_rows(values_only=True)
                try:
                    raw_headers = next(rows_iter)
                except StopIteration:
                    continue

                resolution = resolve_headers(
                    spec,
                    raw_headers,
                    fuzzy_threshold=mapping_cfg.fuzzy_rename_threshold,
                )
                for ev in resolution.drift_events:
                    drift_rows.append(
                        (
                            batch_id,
                            spec.name,
                            df.name,
                            sheet_name,
                            ev.drift_type,
                            ev.source_column,
                            ev.target_column,
                            ev.message,
                        )
                    )

                present_cols = resolution.present_targets
                header_labels = [
                    (str(h).strip() if h is not None and str(h).strip() != "" else f"col_{i + 1}")
                    for i, h in enumerate(raw_headers)
                ]

                sheet_count = 0
                for row_num, row in enumerate(rows_iter, start=2):
                    if not any(v is not None and str(v).strip() != "" for v in row):
                        continue
                    mapped = {
                        k: _json_safe(v)
                        for k, v in resolution.extract_mapped_row(row).items()
                    }
                    raw_dict = {}
                    for i, val in enumerate(row):
                        if val is None or str(val).strip() == "":
                            continue
                        key = header_labels[i] if i < len(header_labels) else f"col_{i + 1}"
                        raw_dict[key] = _json_safe(val)
                    data_code_raw = mapped.get("data_code")
                    data_code = str(data_code_raw).strip() if data_code_raw is not None else None
                    if data_code == "":
                        data_code = None

                    staged_rows.append(
                        (
                            batch_id,
                            spec.name,
                            df.name,
                            sheet_name,
                            row_num,
                            data_code,
                            present_cols,
                            Json(mapped),
                            Json(raw_dict),
                        )
                    )
                    sheet_count += 1
                per_dataset_counts[spec.name] = per_dataset_counts.get(spec.name, 0) + sheet_count
                log.info("Staged %d rows from %s [%s]", sheet_count, df.name, sheet_name)

            if whitelisted_found == 0:
                raise RuntimeError(
                    f"Workbook {df.name} contains none of target sheets {mapping_cfg.sheet_whitelist}"
                )
        finally:
            wb.close()

    stg_conn = connect_db(settings.staging_db)
    try:
        with stg_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.stg_batches (batch_id, triggered_by, status, metrics)
                VALUES (%s::uuid, %s, 'extracting', %s)
                ON CONFLICT (batch_id) DO UPDATE
                    SET triggered_by = EXCLUDED.triggered_by,
                        status = 'extracting',
                        started_at = now(),
                        finished_at = NULL,
                        metrics = EXCLUDED.metrics;
                """,
                (
                    batch_id,
                    triggered_by,
                    Json({"rows_extracted": len(staged_rows), "per_dataset": per_dataset_counts}),
                ),
            )
            cur.execute("DELETE FROM public.stg_raw_orders WHERE batch_id = %s::uuid;", (batch_id,))
            cur.execute("DELETE FROM public.stg_schema_drift WHERE batch_id = %s::uuid;", (batch_id,))

            if staged_rows:
                execute_values(
                    cur,
                    """
                    INSERT INTO public.stg_raw_orders
                        (batch_id, dataset, source_file, source_sheet, source_row,
                         data_code, present_columns, mapped_payload, raw_payload)
                    VALUES %s
                    """,
                    staged_rows,
                    template="(%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s)",
                    page_size=settings.batch_size,
                )

            if drift_rows:
                execute_values(
                    cur,
                    """
                    INSERT INTO public.stg_schema_drift
                        (batch_id, dataset, source_file, source_sheet, drift_type,
                         source_column, target_column, message)
                    VALUES %s
                    """,
                    drift_rows,
                    template="(%s::uuid, %s, %s, %s, %s, %s, %s, %s)",
                )

            execute_values(
                cur,
                """
                INSERT INTO public.stg_file_state
                    (file_id, file_name, dataset, file_hash, size_bytes, last_batch_id, checked_at)
                VALUES %s
                ON CONFLICT (file_id) DO UPDATE
                    SET file_name = EXCLUDED.file_name,
                        dataset = EXCLUDED.dataset,
                        file_hash = EXCLUDED.file_hash,
                        size_bytes = EXCLUDED.size_bytes,
                        last_batch_id = EXCLUDED.last_batch_id,
                        checked_at = now();
                """,
                file_states,
                template="(%s, %s, %s, %s, %s, %s::uuid, now())",
            )
        stg_conn.commit()
    finally:
        stg_conn.close()

    return {
        "batch_id": batch_id,
        "rows_extracted": len(staged_rows),
        "schema_changes": len(drift_rows),
        "per_dataset": per_dataset_counts,
    }


def validate_and_flag(settings: Settings, batch_id: str) -> dict[str, Any]:
    """Step 2: Validate/normalize staged rows and flag NEW / UPDATED / UNCHANGED / INVALID."""
    log = get_logger("etl.validate", settings.log_level)
    mapping_cfg = load_mapping()

    stg_conn = connect_db(settings.staging_db)
    try:
        with stg_conn.cursor() as cur:
            cur.execute(
                """
                SELECT stg_id, dataset, source_sheet, present_columns, mapped_payload
                  FROM public.stg_raw_orders
                 WHERE batch_id = %s::uuid
                 ORDER BY stg_id;
                """,
                (batch_id,),
            )
            rows = cur.fetchall()

            cur.execute(
                """
                SELECT dataset, data_code, source_sheet, row_hash, clean_payload
                  FROM public.stg_row_snapshot;
                """
            )
            snapshots = {
                (ds, code): (sheet, rhash, payload or {})
                for ds, code, sheet, rhash, payload in cur.fetchall()
            }

        # Validate each row first and resolve duplicate data_code inside the same batch.
        validated: list[dict[str, Any]] = []
        winners: dict[tuple[str, str], tuple[int, int]] = {}  # (dataset, data_code) -> (score, idx)

        for idx, (stg_id, dataset, source_sheet, present_cols, mapped_payload) in enumerate(rows):
            spec = mapping_cfg.datasets[dataset]
            res = validate_and_clean_row(
                mapped_payload or {},
                source_sheet=source_sheet,
                target_columns=spec.target_names,
                present_columns=list(present_cols or []),
            )
            entry = {
                "stg_id": stg_id,
                "dataset": dataset,
                "source_sheet": source_sheet,
                "present_columns": list(present_cols or []),
                "data_code": res.data_code,
                "clean_payload": res.clean_payload,
                "row_hash": res.row_hash,
                "errors": list(res.errors),
                "sync_flag": "INVALID" if not res.is_valid else "PENDING",
                "changed_columns": [],
            }
            validated.append(entry)

            if res.is_valid and res.data_code:
                key = (dataset, res.data_code)
                populated = sum(1 for v in res.clean_payload.values() if v is not None)
                score = (populated, stg_id)
                prev = winners.get(key)
                if prev is None:
                    winners[key] = (score, idx)
                else:
                    if score > prev[0]:
                        loser = validated[prev[1]]
                        loser["sync_flag"] = "INVALID"
                        loser["errors"].append("duplicate_data_code_in_batch")
                        winners[key] = (score, idx)
                    else:
                        entry["sync_flag"] = "INVALID"
                        entry["errors"].append("duplicate_data_code_in_batch")

        counts = {"NEW": 0, "UPDATED": 0, "UNCHANGED": 0, "INVALID": 0}
        update_tuples: list[tuple] = []

        for entry in validated:
            if entry["sync_flag"] != "INVALID":
                key = (entry["dataset"], entry["data_code"])
                snap = snapshots.get(key)
                if snap is None:
                    entry["sync_flag"] = "NEW"
                    entry["changed_columns"] = list(entry["present_columns"])
                else:
                    snap_sheet, snap_hash, snap_payload = snap
                    if entry["row_hash"] != snap_hash:
                        entry["sync_flag"] = "UPDATED"
                        changed = [
                            col
                            for col in entry["present_columns"]
                            if col != "data_code"
                            and entry["clean_payload"].get(col) != snap_payload.get(col)
                        ]
                        if entry["source_sheet"] != snap_sheet:
                            changed.append("source_sheet")
                        entry["changed_columns"] = changed or ["payload"]
                    else:
                        entry["sync_flag"] = "UNCHANGED"
                        entry["changed_columns"] = []

            counts[entry["sync_flag"]] += 1
            update_tuples.append(
                (
                    entry["stg_id"],
                    entry["data_code"],
                    Json(entry["clean_payload"]),
                    entry["row_hash"],
                    entry["sync_flag"],
                    entry["changed_columns"],
                    entry["errors"],
                )
            )

        with stg_conn.cursor() as cur:
            if update_tuples:
                execute_values(
                    cur,
                    """
                    UPDATE public.stg_raw_orders AS s
                       SET data_code = v.data_code,
                           clean_payload = v.clean_payload,
                           row_hash = v.row_hash,
                           sync_flag = v.sync_flag,
                           changed_columns = v.changed_columns,
                           validation_errors = v.validation_errors
                      FROM (VALUES %s) AS v(
                          stg_id, data_code, clean_payload, row_hash,
                          sync_flag, changed_columns, validation_errors
                      )
                     WHERE s.stg_id = v.stg_id;
                    """,
                    update_tuples,
                    template="(%s, %s, %s::jsonb, %s, %s, %s::text[], %s::text[])",
                    page_size=settings.batch_size,
                )

            cur.execute(
                """
                UPDATE public.stg_batches
                   SET status = 'validated',
                       metrics = metrics || %s::jsonb
                 WHERE batch_id = %s::uuid;
                """,
                (
                    json.dumps(
                        {
                            "rows_new": counts["NEW"],
                            "rows_updated": counts["UPDATED"],
                            "rows_unchanged": counts["UNCHANGED"],
                            "rows_invalid": counts["INVALID"],
                        }
                    ),
                    batch_id,
                ),
            )
        stg_conn.commit()
    finally:
        stg_conn.close()

    log.info("Validated batch %s: %s", batch_id, counts)
    return {"batch_id": batch_id, **counts}


def write_logs(settings: Settings, batch_id: str, triggered_by: str) -> dict[str, Any]:
    """Step 3: Write run summary, delta plan, rejects, and schema drift to Business DB & log file."""
    log = get_logger("etl.writelog", settings.log_level)

    stg_conn = connect_db(settings.staging_db)
    try:
        with stg_conn.cursor() as cur:
            cur.execute(
                "SELECT metrics FROM public.stg_batches WHERE batch_id = %s::uuid;",
                (batch_id,),
            )
            row = cur.fetchone()
            metrics = (row[0] if row else {}) or {}

            cur.execute(
                """
                SELECT dataset, data_code, sync_flag, changed_columns, row_hash
                  FROM public.stg_raw_orders
                 WHERE batch_id = %s::uuid
                   AND sync_flag IN ('NEW', 'UPDATED')
                 ORDER BY stg_id;
                """,
                (batch_id,),
            )
            deltas = cur.fetchall()

            cur.execute(
                """
                SELECT dataset, source_file, source_sheet, source_row,
                       data_code, validation_errors, raw_payload
                  FROM public.stg_raw_orders
                 WHERE batch_id = %s::uuid
                   AND sync_flag = 'INVALID'
                 ORDER BY stg_id;
                """,
                (batch_id,),
            )
            rejects = cur.fetchall()

            cur.execute(
                """
                SELECT dataset, source_file, source_sheet, drift_type,
                       source_column, target_column, message
                  FROM public.stg_schema_drift
                 WHERE batch_id = %s::uuid
                 ORDER BY drift_id;
                """,
                (batch_id,),
            )
            drifts = cur.fetchall()
    finally:
        stg_conn.close()

    biz_conn = connect_db(settings.business_db)
    try:
        run_sql_file(biz_conn, SQL_DIR / "business" / "02_init_logging.sql")
        with biz_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.etl_run_log (
                    batch_id, triggered_by, status,
                    rows_extracted, rows_new, rows_updated,
                    rows_unchanged, rows_invalid, schema_changes, details
                )
                VALUES (%s::uuid, %s, 'validated', %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (batch_id) DO UPDATE
                    SET triggered_by = EXCLUDED.triggered_by,
                        status = 'validated',
                        rows_extracted = EXCLUDED.rows_extracted,
                        rows_new = EXCLUDED.rows_new,
                        rows_updated = EXCLUDED.rows_updated,
                        rows_unchanged = EXCLUDED.rows_unchanged,
                        rows_invalid = EXCLUDED.rows_invalid,
                        schema_changes = EXCLUDED.schema_changes,
                        details = EXCLUDED.details;
                """,
                (
                    batch_id,
                    triggered_by,
                    int(metrics.get("rows_extracted", 0)),
                    int(metrics.get("rows_new", 0)),
                    int(metrics.get("rows_updated", 0)),
                    int(metrics.get("rows_unchanged", 0)),
                    int(metrics.get("rows_invalid", 0)),
                    len(drifts),
                    Json(metrics),
                ),
            )
            cur.execute("DELETE FROM public.etl_delta_log WHERE batch_id = %s::uuid;", (batch_id,))
            cur.execute("DELETE FROM public.etl_rejects WHERE batch_id = %s::uuid;", (batch_id,))
            cur.execute("DELETE FROM public.etl_schema_drift WHERE batch_id = %s::uuid;", (batch_id,))

            if deltas:
                execute_values(
                    cur,
                    """
                    INSERT INTO public.etl_delta_log
                        (batch_id, dataset, data_code, action, changed_columns, row_hash)
                    VALUES %s
                    """,
                    [
                        (
                            batch_id,
                            ds,
                            code,
                            "insert" if flag == "NEW" else "update",
                            cols,
                            rhash,
                        )
                        for ds, code, flag, cols, rhash in deltas
                    ],
                    template="(%s::uuid, %s, %s, %s, %s, %s)",
                    page_size=settings.batch_size,
                )

            if rejects:
                execute_values(
                    cur,
                    """
                    INSERT INTO public.etl_rejects
                        (batch_id, dataset, source_file, source_sheet, source_row,
                         data_code, reasons, raw_payload)
                    VALUES %s
                    """,
                    [
                        (batch_id, ds, sf, ss, srow, code, errs, Json(raw))
                        for ds, sf, ss, srow, code, errs, raw in rejects
                    ],
                    template="(%s::uuid, %s, %s, %s, %s, %s, %s, %s)",
                )

            if drifts:
                execute_values(
                    cur,
                    """
                    INSERT INTO public.etl_schema_drift
                        (batch_id, dataset, source_file, source_sheet, drift_type,
                         source_column, target_column, message)
                    VALUES %s
                    """,
                    [
                        (batch_id, ds, sf, ss, dtype, scol, tcol, msg)
                        for ds, sf, ss, dtype, scol, tcol, msg in drifts
                    ],
                    template="(%s::uuid, %s, %s, %s, %s, %s, %s, %s)",
                )
        biz_conn.commit()
    finally:
        biz_conn.close()

    BATCH_LOGS_DIR.mkdir(parents=True, exist_ok=True)
    batch_log_path = BATCH_LOGS_DIR / f"{batch_id}.json"
    batch_log_path.write_text(
        json.dumps(
            {
                "batch_id": batch_id,
                "triggered_by": triggered_by,
                "metrics": metrics,
                "deltas": len(deltas),
                "rejects": len(rejects),
                "schema_drift": len(drifts),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    log.info("Wrote logs for batch %s to Business DB and %s", batch_id, batch_log_path)
    return {"batch_id": batch_id, "deltas": len(deltas), "rejects": len(rejects)}


def _cast_expr(col: str, col_type: str) -> sql.Composable:
    if col_type == "timestamptz":
        return sql.SQL("CAST(v.{} AS TIMESTAMPTZ)").format(sql.Identifier(col))
    return sql.SQL("v.{}").format(sql.Identifier(col))


def load_business(settings: Settings, batch_id: str) -> dict[str, Any]:
    """Step 4: Push NEW (insert) and UPDATED (update present columns) rows to Business DB."""
    log = get_logger("etl.load", settings.log_level)
    mapping_cfg = load_mapping()

    stg_conn = connect_db(settings.staging_db)
    try:
        with stg_conn.cursor() as cur:
            cur.execute(
                """
                SELECT stg_id, dataset, source_file, source_sheet, data_code,
                       present_columns, clean_payload, row_hash, sync_flag
                  FROM public.stg_raw_orders
                 WHERE batch_id = %s::uuid
                   AND sync_flag IN ('NEW', 'UPDATED')
                 ORDER BY stg_id;
                """,
                (batch_id,),
            )
            rows_to_sync = cur.fetchall()
    finally:
        stg_conn.close()

    loaded_count = 0
    biz_conn = connect_db(settings.business_db)
    try:
        run_sql_file(biz_conn, SQL_DIR / "business" / "01_init_business.sql")
        run_sql_file(biz_conn, SQL_DIR / "business" / "02_init_logging.sql")

        # Group by (dataset, tuple(present_columns)) so each group updates only columns present in the source sheet.
        grouped: dict[tuple[str, tuple[str, ...]], list[tuple]] = {}
        for row in rows_to_sync:
            _, dataset, source_file, source_sheet, data_code, present_cols, clean_payload, row_hash, _ = row
            cols_key = tuple(c for c in (present_cols or []) if c != "data_code")
            grouped.setdefault((dataset, cols_key), []).append(
                (data_code, source_file, source_sheet, row_hash, clean_payload or {})
            )

        with biz_conn.cursor() as cur:
            for (dataset, present_non_key), items in grouped.items():
                spec = mapping_cfg.datasets[dataset]
                type_by_col = {c.target: c.type for c in spec.columns}
                all_data_cols = ["data_code", *present_non_key]
                meta_cols = ["source_file", "source_sheet", "row_hash"]
                insert_cols = [*all_data_cols, *meta_cols]

                value_cols_idents = [sql.Identifier(c) for c in insert_cols]
                select_exprs = [
                    _cast_expr(c, type_by_col.get(c, "text")) for c in all_data_cols
                ] + [sql.SQL("v.{}").format(sql.Identifier(c)) for c in meta_cols]

                update_assigns = [
                    sql.SQL("{} = EXCLUDED.{}").format(sql.Identifier(c), sql.Identifier(c))
                    for c in [*present_non_key, *meta_cols]
                ] + [
                    sql.SQL("row_version = {}.row_version + 1").format(
                        sql.Identifier(spec.business_table)
                    ),
                    sql.SQL("updated_at = now()"),
                ]

                stmt = sql.SQL(
                    """
                    INSERT INTO {table} ({cols})
                    SELECT {selects}
                      FROM (VALUES %s) AS v({vcols})
                    ON CONFLICT (data_code) DO UPDATE
                       SET {updates};
                    """
                ).format(
                    table=sql.SQL("public.{}").format(sql.Identifier(spec.business_table)),
                    cols=sql.SQL(", ").join(value_cols_idents),
                    selects=sql.SQL(", ").join(select_exprs),
                    vcols=sql.SQL(", ").join(value_cols_idents),
                    updates=sql.SQL(", ").join(update_assigns),
                )

                tuples = [
                    tuple(
                        [code]
                        + [payload.get(c) for c in present_non_key]
                        + [sfile, ssheet, rhash]
                    )
                    for code, sfile, ssheet, rhash, payload in items
                ]
                execute_values(cur, stmt.as_string(biz_conn), tuples, page_size=settings.batch_size)
                loaded_count += len(items)

            cur.execute(
                """
                UPDATE public.etl_delta_log
                   SET applied = TRUE,
                       applied_at = now()
                 WHERE batch_id = %s::uuid;
                """,
                (batch_id,),
            )
            cur.execute(
                """
                UPDATE public.etl_run_log
                   SET status = 'success',
                       rows_loaded = %s,
                       finished_at = now()
                 WHERE batch_id = %s::uuid;
                """,
                (loaded_count, batch_id),
            )
        biz_conn.commit()
    finally:
        biz_conn.close()

    # Refresh Staging DB snapshot & mark batch synced only after Business DB commit succeeds.
    stg_conn = connect_db(settings.staging_db)
    try:
        with stg_conn.cursor() as cur:
            if rows_to_sync:
                snap_tuples = [
                    (ds, code, ssheet, rhash, Json(payload or {}), batch_id)
                    for _, ds, _, ssheet, code, _, payload, rhash, _ in rows_to_sync
                ]
                execute_values(
                    cur,
                    """
                    INSERT INTO public.stg_row_snapshot
                        (dataset, data_code, source_sheet, row_hash, clean_payload, last_batch_id, updated_at)
                    VALUES %s
                    ON CONFLICT (dataset, data_code) DO UPDATE
                        SET source_sheet = EXCLUDED.source_sheet,
                            row_hash = EXCLUDED.row_hash,
                            clean_payload = public.stg_row_snapshot.clean_payload || EXCLUDED.clean_payload,
                            last_batch_id = EXCLUDED.last_batch_id,
                            updated_at = now();
                    """,
                    snap_tuples,
                    template="(%s, %s, %s, %s, %s, %s::uuid, now())",
                    page_size=settings.batch_size,
                )
            cur.execute(
                """
                UPDATE public.stg_raw_orders
                   SET is_synced = TRUE
                 WHERE batch_id = %s::uuid
                   AND sync_flag IN ('NEW', 'UPDATED', 'UNCHANGED');
                """,
                (batch_id,),
            )
            cur.execute(
                """
                UPDATE public.stg_batches
                   SET status = 'success',
                       finished_at = now(),
                       metrics = metrics || %s::jsonb
                 WHERE batch_id = %s::uuid;
                """,
                (json.dumps({"rows_loaded": loaded_count}), batch_id),
            )
        stg_conn.commit()
    finally:
        stg_conn.close()

    temp_dir = INCOMING_DIR / batch_id
    if temp_dir.exists():
        shutil.rmtree(temp_dir, ignore_errors=True)

    log.info("Loaded %d rows into Business DB for batch %s", loaded_count, batch_id)
    return {"batch_id": batch_id, "rows_loaded": loaded_count}


def log_failure(
    settings: Settings,
    batch_id: str,
    triggered_by: str,
    error_message: str = "Workflow action failed",
) -> None:
    log = get_logger("etl.failure", settings.log_level)
    try:
        stg_conn = connect_db(settings.staging_db)
        with stg_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.stg_batches (batch_id, triggered_by, status, finished_at, metrics)
                VALUES (%s::uuid, %s, 'failed', now(), %s)
                ON CONFLICT (batch_id) DO UPDATE
                    SET status = 'failed',
                        finished_at = now(),
                        metrics = public.stg_batches.metrics || EXCLUDED.metrics;
                """,
                (batch_id, triggered_by, Json({"error": error_message})),
            )
        stg_conn.commit()
        stg_conn.close()
    except Exception as exc:
        log.warning("Could not record failure on Staging DB: %s", exc)

    try:
        biz_conn = connect_db(settings.business_db)
        run_sql_file(biz_conn, SQL_DIR / "business" / "02_init_logging.sql")
        with biz_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.etl_run_log (batch_id, triggered_by, status, finished_at, error_message)
                VALUES (%s::uuid, %s, 'failed', now(), %s)
                ON CONFLICT (batch_id) DO UPDATE
                    SET status = 'failed',
                        finished_at = now(),
                        error_message = EXCLUDED.error_message;
                """,
                (batch_id, triggered_by, error_message),
            )
        biz_conn.commit()
        biz_conn.close()
    except Exception as exc:
        log.warning("Could not record failure on Business DB: %s", exc)

    temp_dir = INCOMING_DIR / batch_id
    if temp_dir.exists():
        shutil.rmtree(temp_dir, ignore_errors=True)
