#!/usr/bin/env python3
"""Incremental ETL: Drive workbook -> staging -> delta -> clean -> target.

Stages
------
ingest : read the workbook, resolve headers, write etl_input_rows and
         etl_delta_log, but do not touch customers/products/orders.
apply  : clean the pending delta, update only changed columns, soft-delete
         missing rows, refresh the source snapshot and close the run.

The workflow runs both stages with ``--stage all``.
``--dry-run`` rolls the ingest transaction back.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import psycopg2
from dotenv import load_dotenv
from openpyxl import load_workbook
from psycopg2 import sql
from psycopg2.extras import Json, execute_values

from mapping import (
    DEFAULT_MAPPING,
    ColumnSpec,
    MappingConfig,
    MappingError,
    Resolution,
    canonical_source_value,
    extend_dataset,
    load_mapping,
    normalize_header,
    payload_hash,
    resolve_headers,
)
from transform import clean_customers, clean_orders, clean_products

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
RUN_DIR = ROOT / "data" / "run"
CURRENT_BATCH = RUN_DIR / "current_batch.json"
PIPELINE = "etl_to_db_incremental"
DEFAULT_SOURCE = ROOT / "data" / "incoming" / "source_raw.xlsx"

TARGET_TABLES = {
    "customers": "customers",
    "products": "products",
    "orders": "orders",
}
ENTITY_ORDER = ["customers", "products", "orders"]
DERIVED_INPUTS = {
    "is_email_valid": {"email"},
    "is_customer_valid": {"customer_id"},
    "is_product_valid": {"product_id"},
    "is_quantity_valid": {"quantity"},
    "is_future_date": {"order_date"},
    "price_mismatch": {"product_id", "unit_price"},
}


# ---------------------------------------------------------------------------
# env / connection
# ---------------------------------------------------------------------------
def connect():
    load_dotenv(ENV_PATH, encoding="utf-8-sig", interpolate=False)
    if dsn := os.getenv("ETL_BUSINESS_DSN"):
        return psycopg2.connect(dsn, connect_timeout=10)
    missing = [
        key for key in ("SUPABASE_HOST", "SUPABASE_USER", "SUPABASE_PASSWORD")
        if not os.environ.get(key)
    ]
    if missing:
        raise RuntimeError(f"Missing env vars: {', '.join(missing)}")
    conn = psycopg2.connect(
        host=os.environ["SUPABASE_HOST"],
        port=os.environ.get("SUPABASE_PORT", "5432"),
        dbname=os.environ.get("SUPABASE_DB", "postgres"),
        user=os.environ["SUPABASE_USER"],
        password=os.environ["SUPABASE_PASSWORD"],
        sslmode=os.environ.get("SUPABASE_SSLMODE", "require"),
        connect_timeout=10,
    )
    conn.autocommit = False
    return conn


def T(schema: str, table: str) -> sql.Composed:
    return sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))


def qname(name: str) -> sql.Identifier:
    if not re.match(r"^[a-z_][a-z0-9_]*$", name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return sql.Identifier(name)


# ---------------------------------------------------------------------------
# schema bootstrap
# ---------------------------------------------------------------------------
TARGET_DDL = {
    "customers": """
        create table if not exists {table} (
            customer_id text primary key,
            full_name text,
            email text,
            is_email_valid boolean not null default false,
            phone text,
            city text,
            country text,
            signup_date date,
            status text,
            gender text,
            loaded_at timestamptz not null default now(),
            deleted_at timestamptz
        )
    """,
    "products": """
        create table if not exists {table} (
            product_id text primary key,
            product_name text,
            category text,
            unit_price numeric,
            currency text,
            stock integer,
            updated_at date,
            loaded_at timestamptz not null default now(),
            deleted_at timestamptz
        )
    """,
    "orders": """
        create table if not exists {table} (
            order_id text primary key,
            customer_id text,
            product_id text,
            quantity integer,
            unit_price numeric,
            line_total numeric generated always as ((quantity)::numeric * unit_price) stored,
            order_date date,
            status text,
            payment_method text,
            shipping_city text,
            is_customer_valid boolean not null default false,
            is_product_valid boolean not null default false,
            is_quantity_valid boolean not null default false,
            is_future_date boolean not null default false,
            price_mismatch boolean not null default false,
            loaded_at timestamptz not null default now(),
            deleted_at timestamptz
        )
    """,
}


def ensure_schema(conn, schema: str) -> None:
    cur = conn.cursor()
    if schema != "public":
        cur.execute(sql.SQL("create schema if not exists {}").format(sql.Identifier(schema)))

    for entity, ddl in TARGET_DDL.items():
        cur.execute(sql.SQL(ddl).format(table=T(schema, TARGET_TABLES[entity])))
    for table in TARGET_TABLES.values():
        cur.execute(
            sql.SQL("alter table {} add column if not exists deleted_at timestamptz").format(
                T(schema, table)
            )
        )

    cur.execute(
        sql.SQL(
            """
            create table if not exists {t} (
                run_id uuid not null,
                sequence bigint not null,
                dataset text not null,
                source_file text not null,
                sheet text not null,
                source_row integer not null,
                payload jsonb not null,
                primary key (run_id, sequence)
            )
            """
        ).format(t=T(schema, "etl_input_rows"))
    )
    cur.execute(
        sql.SQL(
            """
            create table if not exists {t} (
                batch_id uuid not null,
                dataset text not null,
                source_file text not null,
                file_hash text,
                sheet text,
                headers jsonb not null default '[]'::jsonb,
                row_count bigint not null default 0,
                ingested_at timestamptz not null default now(),
                primary key (batch_id, dataset)
            )
            """
        ).format(t=T(schema, "etl_source_file"))
    )
    cur.execute(
        sql.SQL(
            """
            create table if not exists {t} (
                entity text not null,
                record_id text not null,
                source_hash text,
                source_data jsonb not null default '{{}}'::jsonb,
                clean_hash text,
                last_seen_batch uuid,
                deleted_at timestamptz,
                updated_at timestamptz not null default now(),
                primary key (entity, record_id)
            )
            """
        ).format(t=T(schema, "etl_source_snapshot"))
    )
    cur.execute(
        sql.SQL(
            """
            create table if not exists {t} (
                delta_id bigserial primary key,
                batch_id uuid not null,
                entity text not null,
                record_id text not null,
                action text not null,
                changed_columns text[],
                source_hash text,
                clean_hash text,
                status text not null default 'pending',
                error_message text,
                payload jsonb not null default '{{}}'::jsonb,
                created_at timestamptz not null default now(),
                applied_at timestamptz
            )
            """
        ).format(t=T(schema, "etl_delta_log"))
    )
    cur.execute(
        sql.SQL(
            """
            create table if not exists {t} (
                drift_id bigserial primary key,
                batch_id uuid not null,
                entity text not null,
                source_column text,
                target_column text,
                status text not null,
                severity text not null default 'info',
                sample_value text,
                detected_at timestamptz not null default now()
            )
            """
        ).format(t=T(schema, "etl_schema_drift"))
    )
    cur.execute(
        sql.SQL(
            """
            create table if not exists {t} (
                entity text not null,
                source_column text not null,
                target_column text not null,
                data_type text not null default 'text',
                active boolean not null default true,
                first_seen_batch uuid,
                updated_at timestamptz not null default now(),
                primary key (entity, source_column)
            )
            """
        ).format(t=T(schema, "etl_column_mapping"))
    )
    cur.execute(
        sql.SQL(
            """
            create table if not exists {t} (
                id integer primary key default 1 check (id = 1),
                run_id bigint,
                batch_id uuid,
                source_file text,
                updated_at timestamptz not null default now()
            )
            """
        ).format(t=T(schema, "etl_current_run"))
    )

    cur.execute(
        sql.SQL(
            """
            create table if not exists {t} (
                run_id bigserial primary key,
                batch_id uuid not null,
                pipeline_name text not null,
                started_at timestamptz not null default now(),
                finished_at timestamptz,
                status text not null default 'running',
                rows_read bigint default 0,
                rows_written bigint default 0,
                rows_rejected bigint default 0,
                error_message text,
                host text,
                triggered_by text,
                workflow_id uuid,
                rows_inserted bigint,
                rows_updated bigint,
                rows_deleted bigint,
                rows_unchanged bigint,
                schema_changes bigint,
                source_file text,
                source_hash text
            )
            """
        ).format(t=T(schema, "etl_run_log"))
    )
    cur.execute(
        sql.SQL(
            """
            create table if not exists {t} (
                reject_id bigserial primary key,
                batch_id uuid not null,
                pipeline_name text not null,
                transform_name text,
                reject_reason text not null,
                raw_payload jsonb,
                created_at timestamptz not null default now()
            )
            """
        ).format(t=T(schema, "etl_rejects"))
    )
    for col, typ in {
        "rows_inserted": "bigint",
        "rows_updated": "bigint",
        "rows_deleted": "bigint",
        "rows_unchanged": "bigint",
        "schema_changes": "bigint",
        "source_file": "text",
        "source_hash": "text",
    }.items():
        cur.execute(
            sql.SQL("alter table {} add column if not exists {} {}").format(
                T(schema, "etl_run_log"), qname(col), sql.SQL(typ)
            )
        )
    cur.execute(
        sql.SQL("create index if not exists {} on {} (batch_id)").format(
            qname("idx_etl_delta_batch"), T(schema, "etl_delta_log")
        )
    )
    cur.execute(
        sql.SQL("create index if not exists {} on {} (entity, record_id)").format(
            qname("idx_etl_delta_entity"), T(schema, "etl_delta_log")
        )
    )
    cur.execute(
        sql.SQL("create index if not exists {} on {} (run_id, dataset)").format(
            qname("idx_etl_input_batch"), T(schema, "etl_input_rows")
        )
    )
    cur.close()


# ---------------------------------------------------------------------------
# workbook reader
# ---------------------------------------------------------------------------
@dataclass
class SheetData:
    dataset: str
    sheet: str
    headers: list[str]
    rows: list[list[Any]]
    row_numbers: list[int]


def json_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, datetime):
        if value.time() == datetime.min.time():
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        if math.isnan(value):
            return None
        if value.is_integer():
            return int(value)
        return value
    return value


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_sheet(workbook, aliases: Iterable[str]) -> str:
    lookup = {normalize_header(name): name for name in workbook.sheetnames}
    for alias in aliases:
        key = normalize_header(alias)
        if key in lookup:
            return lookup[key]
    raise MappingError(
        f"Sheet not found: one of {list(aliases)!r}; available={workbook.sheetnames!r}"
    )


def read_workbook(path: Path, config: MappingConfig) -> dict[str, SheetData]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    result: dict[str, SheetData] = {}
    try:
        for name, dataset in config.datasets.items():
            sheet = find_sheet(workbook, dataset.sheet_aliases)
            ws = workbook[sheet]
            iterator = ws.iter_rows(values_only=True)
            first = next(iterator, None)
            if first is None:
                raise MappingError(f"{name}: sheet {sheet!r} is empty")
            headers = [
                str(value).strip() if value is not None and str(value).strip() else f"column_{idx + 1}"
                for idx, value in enumerate(first)
            ]
            rows: list[list[Any]] = []
            row_numbers: list[int] = []
            max_len = len(headers)
            raw_rows: list[tuple[int, list[Any]]] = []
            for source_row, row in enumerate(iterator, start=2):
                values = list(row)
                if not any(not _blank(v) for v in values):
                    continue
                max_len = max(max_len, len(values))
                raw_rows.append((source_row, values))
            if max_len > len(headers):
                headers.extend(f"column_{idx + 1}" for idx in range(len(headers), max_len))
            for source_row, values in raw_rows:
                values = values + [None] * (max_len - len(values))
                rows.append(values)
                row_numbers.append(source_row)
            result[name] = SheetData(
                dataset=name, sheet=sheet, headers=headers, rows=rows,
                row_numbers=row_numbers,
            )
    finally:
        workbook.close()
    return result


def _blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return str(value).strip() == ""


# ---------------------------------------------------------------------------
# run lifecycle + drift/reject logging
# ---------------------------------------------------------------------------
def start_run(conn, schema: str, batch_id: str, source: Path, source_hash: str) -> int:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            insert into {t}
                (batch_id, pipeline_name, started_at, status, triggered_by, source_file, source_hash)
            values (%s, %s, now(), 'running', 'workflow', %s, %s)
            returning run_id
            """
        ).format(t=T(schema, "etl_run_log")),
        (batch_id, PIPELINE, str(source), source_hash),
    )
    run_id = cur.fetchone()[0]
    cur.execute(
        sql.SQL(
            """
            insert into {t} (id, run_id, batch_id, source_file, updated_at)
            values (1, %s, %s, %s, now())
            on conflict (id) do update set
                run_id = excluded.run_id,
                batch_id = excluded.batch_id,
                source_file = excluded.source_file,
                updated_at = now()
            """
        ).format(t=T(schema, "etl_current_run")),
        (run_id, batch_id, str(source)),
    )
    cur.close()
    return int(run_id)


def finish_run(conn, schema: str, run_id: int, status: str, *, error: str | None = None) -> None:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            update {t}
               set status = %s,
                   finished_at = now(),
                   error_message = %s
             where run_id = %s
            """
        ).format(t=T(schema, "etl_run_log")),
        (status, error, run_id),
    )
    cur.close()


def log_drift(
    conn,
    schema: str,
    batch_id: str,
    entity: str,
    status: str,
    *,
    source_column: str | None = None,
    target_column: str | None = None,
    severity: str = "info",
    sample_value: Any = None,
    count: int = 1,
) -> None:
    cur = conn.cursor()
    payload = [
        (
            batch_id, entity, source_column, target_column, status, severity,
            None if sample_value is None else str(sample_value)[:500],
        )
    ] * count
    execute_values(
        cur,
        sql.SQL(
            """
            insert into {t}
                (batch_id, entity, source_column, target_column, status, severity, sample_value)
            values %s
            """
        ).format(t=T(schema, "etl_schema_drift")).as_string(conn),
        payload,
    )
    cur.close()


def log_reject(
    conn,
    schema: str,
    batch_id: str,
    transform: str,
    reason: str,
    payload: dict[str, Any] | None = None,
) -> None:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            insert into {t}
                (batch_id, pipeline_name, transform_name, reject_reason, raw_payload)
            values (%s, %s, %s, %s, %s)
            """
        ).format(t=T(schema, "etl_rejects")),
        (batch_id, PIPELINE, transform, reason, Json(payload or {})),
    )
    cur.close()


# ---------------------------------------------------------------------------
# ingest
# ---------------------------------------------------------------------------
def load_extra_mappings(conn, schema: str, entity: str) -> list[dict[str, Any]]:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            select source_column, target_column, data_type
              from {t}
             where entity = %s and active
            """
        ).format(t=T(schema, "etl_column_mapping")),
        (entity,),
    )
    rows = [
        {"source_column": r[0], "target_column": r[1], "data_type": r[2]}
        for r in cur.fetchall()
    ]
    cur.close()
    return rows


def remember_column(conn, schema: str, batch_id: str, entity: str, target: str, source: str) -> None:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            insert into {t}
                (entity, source_column, target_column, data_type, active, first_seen_batch, updated_at)
            values (%s, %s, %s, 'text', true, %s, now())
            on conflict (entity, source_column) do update set
                target_column = excluded.target_column,
                active = true,
                updated_at = now()
            """
        ).format(t=T(schema, "etl_column_mapping")),
        (entity, source, target, batch_id),
    )
    cur.close()


def ingest_dataset(
    conn,
    schema: str,
    config: MappingConfig,
    batch_id: str,
    run_id: str,
    source: Path,
    source_hash: str,
    data: SheetData,
    extra_mappings: list[dict[str, Any]],
    sequence_start: int,
) -> tuple[Resolution, int, int]:
    dataset = config.dataset(data.dataset)
    resolution = resolve_headers(
        dataset,
        data.headers,
        extra_mappings=extra_mappings,
        settings=config.settings,
    )
    for warning in resolution.warnings:
        print(f"[mapping] {warning}", file=sys.stderr)
    for error in resolution.errors:
        log_drift(conn, schema, batch_id, dataset.name, "missing_required", severity="error")
    if resolution.errors:
        raise MappingError("; ".join(resolution.errors))

    for col in resolution.added:
        sample = next(
            (row[col.source_index] for row in data.rows if not _blank(row[col.source_index])),
            None,
        )
        log_drift(
            conn, schema, batch_id, dataset.name, "added",
            source_column=col.source_header, target_column=col.target,
            severity="info", sample_value=sample,
        )
        remember_column(conn, schema, batch_id, dataset.name, col.target, col.source_header)
    for col in resolution.renamed:
        sample = next(
            (row[col.source_index] for row in data.rows if not _blank(row[col.source_index])),
            None,
        )
        log_drift(
            conn, schema, batch_id, dataset.name, "renamed",
            source_column=col.source_header, target_column=col.target,
            severity="info", sample_value=sample,
        )
    for col in resolution.removed:
        log_drift(
            conn, schema, batch_id, dataset.name, "removed",
            source_column=col.target, target_column=col.target, severity="warning",
        )
    for header, index in resolution.unmapped:
        sample = next(
            (row[index] for row in data.rows if index < len(row) and not _blank(row[index])),
            None,
        )
        log_drift(
            conn, schema, batch_id, dataset.name, "unmapped",
            source_column=header, severity="warning", sample_value=sample,
        )

    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            insert into {t}
                (batch_id, dataset, source_file, file_hash, sheet, headers, row_count)
            values (%s, %s, %s, %s, %s, %s, %s)
            on conflict (batch_id, dataset) do update set
                source_file = excluded.source_file,
                file_hash = excluded.file_hash,
                sheet = excluded.sheet,
                headers = excluded.headers,
                row_count = excluded.row_count
            """
        ).format(t=T(schema, "etl_source_file")),
        (
            batch_id, dataset.name, str(source), source_hash, data.sheet,
            Json(data.headers), len(data.rows),
        ),
    )
    cur.close()

    # Keep discovered columns on the in-memory spec so the schema/backfill
    # step (and later stages in this process) can see them.
    for col in resolution.added:
        if dataset.column(col.target) is None:
            dataset.columns.append(col.spec)

    rows = []
    sequence = sequence_start
    for source_row, values in zip(data.row_numbers, data.rows):
        payload = resolution.payload_for(values)
        payload = {key: json_value(value) for key, value in payload.items()}
        rows.append(
            (
                run_id,
                sequence,
                dataset.name,
                str(source),
                data.sheet,
                source_row,
                Json(payload),
            )
        )
        sequence += 1
    if rows:
        cur = conn.cursor()
        execute_values(
            cur,
            sql.SQL(
                """
                insert into {t}
                    (run_id, sequence, dataset, source_file, sheet, source_row, payload)
                values %s
                """
            ).format(t=T(schema, "etl_input_rows")).as_string(conn),
            rows,
            page_size=1000,
        )
        cur.close()
    return resolution, sequence, len(rows)


def normalize_id(value: Any, entity: str) -> str:
    if value is None:
        raise MappingError(f"{entity}: empty id")
    text = str(value).strip().upper()
    if text in ("", "NAN", "NONE", "NULL"):
        raise MappingError(f"{entity}: empty id")
    return text


def load_input_rows(conn, schema: str, run_id: str, entity: str) -> list[dict[str, Any]]:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            select source_row, payload
              from {t}
             where run_id = %s and dataset = %s
             order by sequence
            """
        ).format(t=T(schema, "etl_input_rows")),
        (run_id, entity),
    )
    rows = [dict(r[1]) | {"__source_row": r[0]} for r in cur.fetchall()]
    cur.close()
    return rows


def sync_snapshot_from_target(
    conn,
    schema: str,
    config: MappingConfig,
    entity: str,
) -> int:
    """Seed the snapshot with target IDs that have never been seen.

    This makes the first incremental run safe on an existing database: rows
    that are missing from the first source file can still be detected and
    soft-deleted instead of being invisible forever.
    """
    dataset = config.dataset(entity)
    target_rows = load_target_rows(conn, schema, dataset.table, dataset.id_column)
    if not target_rows:
        return 0
    cur = conn.cursor()
    cur.execute(
        sql.SQL("select record_id from {t} where entity = %s").format(
            t=T(schema, "etl_source_snapshot")
        ),
        (entity,),
    )
    known = {str(r[0]) for r in cur.fetchall()}
    cur.close()

    values = []
    for record_id, row in target_rows.items():
        if record_id in known:
            continue
        if row.get("deleted_at") is not None:
            continue
        data = {
            col.target: json_value(row.get(col.target))
            for col in dataset.columns
            if col.target in row
        }
        data[dataset.id_column] = record_id
        values.append(
            (
                entity,
                record_id,
                payload_hash(data),
                Json(data),
                clean_row_hash(row, dataset.target_types),
                None,
            )
        )
    if not values:
        return 0
    cur = conn.cursor()
    execute_values(
        cur,
        sql.SQL(
            """
            insert into {t}
                (entity, record_id, source_hash, source_data, clean_hash, last_seen_batch)
            values %s
            on conflict (entity, record_id) do nothing
            """
        ).format(t=T(schema, "etl_source_snapshot")).as_string(conn),
        values,
        page_size=500,
    )
    cur.close()
    return len(values)


def detect_delta(
    conn,
    schema: str,
    config: MappingConfig,
    batch_id: str,
    run_id: str,
    entity: str,
    dry_run: bool = False,
) -> dict[str, int]:
    dataset = config.dataset(entity)
    id_col = dataset.id_column
    raw_rows = load_input_rows(conn, schema, run_id, entity)
    discovered_columns = {col.target for col in dataset.columns if col.discovered}
    if not raw_rows:
        raise MappingError(f"{entity}: source sheet has no data rows")

    current: dict[str, dict[str, Any]] = {}
    grouped: dict[str, list[tuple[dict[str, Any], int | None]]] = {}
    rejected = 0
    for row in raw_rows:
        source_row = row.pop("__source_row", None)
        try:
            record_id = normalize_id(row.get(id_col), entity)
        except MappingError as exc:
            log_reject(
                conn, schema, batch_id, entity, str(exc),
                {**row, "__source_row": source_row},
            )
            rejected += 1
            continue
        row[id_col] = record_id
        grouped.setdefault(record_id, []).append((row, source_row))
    if not grouped:
        raise MappingError(f"{entity}: no rows with a usable {id_col}")

    # Duplicate IDs are a data-quality problem, not a reason to stop the whole
    # batch.  Keep the row with the most populated fields; on a tie the later
    # source row wins (usually the correction).  Rejected duplicates are kept
    # in etl_rejects for review.
    for record_id, candidates in grouped.items():
        if len(candidates) == 1:
            current[record_id] = candidates[0][0]
            continue
        candidates = sorted(
            candidates,
            key=lambda item: (
                sum(1 for value in item[0].values() if not _blank(value)),
                item[1] or 0,
            ),
        )
        keep_row, keep_source_row = candidates[-1]
        for row, source_row in candidates[:-1]:
            log_reject(
                conn, schema, batch_id, entity,
                f"duplicate {id_col}={record_id}; kept source row {keep_source_row}",
                {**row, "__source_row": source_row},
            )
            rejected += 1
        current[record_id] = keep_row

    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            select record_id, source_hash, source_data, clean_hash, deleted_at
              from {t}
             where entity = %s
            """
        ).format(t=T(schema, "etl_source_snapshot")),
        (entity,),
    )
    snapshot = {
        r[0]: {
            "record_id": r[0],
            "source_hash": r[1],
            "source_data": dict(r[2] or {}),
            "clean_hash": r[3],
            "deleted_at": r[4],
        }
        for r in cur.fetchall()
    }
    cur.close()

    deltas: list[tuple] = []
    inserted = updated = skipped = 0
    for record_id, payload in current.items():
        previous = snapshot.get(record_id)
        if previous is None or previous["deleted_at"] is not None:
            action = "insert"
            changed = [key for key in payload if not key.startswith("__")]
            inserted += 1
        else:
            old = previous["source_data"]
            changed = [
                key for key in sorted(payload)
                if canonical_source_value(payload.get(key))
                != canonical_source_value(old.get(key))
                and (
                    key in old
                    or config.settings.get("backfill_new_columns", True)
                    or key not in discovered_columns
                )
            ]
            if changed:
                action = "update"
                updated += 1
            else:
                action = "skip"
                skipped += 1
        if action == "skip":
            continue
        deltas.append(
            (
                batch_id, entity, record_id, action, changed,
                payload_hash(payload), None, "pending", Json(payload),
            )
        )

    known = {key: value for key, value in snapshot.items() if value["deleted_at"] is None}
    missing_ids = sorted(set(known) - set(current))
    delete_ratio = (len(missing_ids) / len(known)) if known else 0.0
    max_ratio = float(config.settings.get("max_delete_ratio", 0.10))
    if missing_ids and delete_ratio > max_ratio:
        raise MappingError(
            f"{entity}: refusing to delete {len(missing_ids)}/{len(known)} rows "
            f"({delete_ratio:.0%} > {max_ratio:.0%}); check the source file"
        )
    for record_id in missing_ids:
        deltas.append(
            (
                batch_id, entity, record_id, "delete", [id_col],
                None, None, "pending", Json({id_col: record_id}),
            )
        )

    if deltas:
        cur = conn.cursor()
        execute_values(
            cur,
            sql.SQL(
                """
                insert into {t}
                    (batch_id, entity, record_id, action, changed_columns,
                     source_hash, clean_hash, status, payload)
                values %s
                """
            ).format(t=T(schema, "etl_delta_log")).as_string(conn),
            deltas,
            page_size=500,
        )
        cur.close()

    return {
        "rows_read": len(current),
        "inserted": inserted,
        "updated": updated,
        "deleted": len(missing_ids),
        "skipped": skipped,
        "rejected": rejected,
    }


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------
@dataclass
class ApplyStats:
    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    unchanged: int = 0
    cascaded: int = 0


def canonical_db_value(value: Any, ctype: str) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if ctype == "text":
        return str(value)
    if ctype == "integer":
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if ctype == "numeric":
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
    if ctype == "date":
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        return str(value)[:10]
    if ctype == "boolean":
        return bool(value)
    return str(value)


def clean_row_hash(row: dict[str, Any], types: dict[str, str]) -> str:
    payload = {
        key: None if canonical_db_value(value, types.get(key, "text")) is None
        else str(canonical_db_value(value, types.get(key, "text")))
        for key, value in sorted(row.items())
        if key not in ("loaded_at", "deleted_at", "line_total") and not key.startswith("__")
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_target_rows(conn, schema: str, table: str, id_col: str) -> dict[str, dict[str, Any]]:
    cur = conn.cursor()
    cur.execute(sql.SQL("select * from {}").format(T(schema, table)))
    cols = [d[0] for d in cur.description]
    rows = {str(row[cols.index(id_col)]): dict(zip(cols, row)) for row in cur.fetchall()}
    cur.close()
    return rows


def load_deltas(conn, schema: str, batch_id: str) -> dict[str, list[dict[str, Any]]]:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            select delta_id, entity, record_id, action, changed_columns, payload
              from {t}
             where batch_id = %s and status = 'pending'
             order by delta_id
            """
        ).format(t=T(schema, "etl_delta_log")),
        (batch_id,),
    )
    result: dict[str, list[dict[str, Any]]] = {}
    for row in cur.fetchall():
        result.setdefault(row[1], []).append(
            {
                "delta_id": row[0],
                "entity": row[1],
                "record_id": row[2],
                "action": row[3],
                "changed_columns": row[4] or [],
                "payload": dict(row[5] or {}),
            }
        )
    cur.close()
    return result


def mark_delta(conn, schema: str, delta_id: int, status: str, *, error: str | None = None, changed=None) -> None:
    cur = conn.cursor()
    if changed is not None:
        cur.execute(
            sql.SQL(
                """
                update {t}
                   set status = %s, error_message = %s, changed_columns = %s,
                       applied_at = now()
                 where delta_id = %s
                """
            ).format(t=T(schema, "etl_delta_log")),
            (status, error, changed, delta_id),
        )
    else:
        cur.execute(
            sql.SQL(
                """
                update {t}
                   set status = %s, error_message = %s, applied_at = now()
                 where delta_id = %s
                """
            ).format(t=T(schema, "etl_delta_log")),
            (status, error, delta_id),
        )
    cur.close()


def target_column_types(conn, schema: str, table: str) -> dict[str, str]:
    cur = conn.cursor()
    cur.execute(
        """
        select column_name, data_type
          from information_schema.columns
         where table_schema = %s and table_name = %s
        """,
        (schema, table),
    )
    types: dict[str, str] = {}
    for name, data_type in cur.fetchall():
        if data_type in ("integer", "bigint", "smallint"):
            types[name] = "integer"
        elif data_type in ("numeric", "double precision", "real"):
            types[name] = "numeric"
        elif data_type == "date":
            types[name] = "date"
        elif data_type == "boolean":
            types[name] = "boolean"
        else:
            types[name] = "text"
    cur.close()
    return types


def py_value(value: Any) -> Any:
    """Convert pandas missing values to SQL NULL."""
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def upsert_row(
    conn,
    schema: str,
    table: str,
    id_col: str,
    row: dict[str, Any],
    existing_types: dict[str, str],
    generated: set[str],
) -> None:
    columns = [
        key for key in row
        if key not in generated and key not in ("loaded_at", "deleted_at")
    ]
    if id_col not in columns:
        raise ValueError(f"{table}: missing id column {id_col}")
    values = [
        canonical_db_value(py_value(row.get(col)), existing_types.get(col, "text"))
        for col in columns
    ]
    update_cols = [col for col in columns if col != id_col]
    assignments = [sql.SQL("{} = excluded.{}").format(qname(col), qname(col)) for col in update_cols]
    assignments.append(sql.SQL("loaded_at = now()"))
    assignments.append(sql.SQL("deleted_at = null"))
    query = sql.SQL(
        "insert into {} ({}) values ({}) on conflict ({}) do update set {}"
    ).format(
        T(schema, table),
        sql.SQL(", ").join(qname(col) for col in columns),
        sql.SQL(", ").join(sql.Placeholder() for _ in columns),
        qname(id_col),
        sql.SQL(", ").join(assignments),
    )
    cur = conn.cursor()
    try:
        cur.execute(query, values)
    except Exception:
        print(f"[upsert debug] {table} columns={columns}", file=sys.stderr)
        print(f"[upsert debug] values={values}", file=sys.stderr)
        raise
    cur.close()


def update_row(
    conn,
    schema: str,
    table: str,
    id_col: str,
    record_id: str,
    changed: list[str],
    row: dict[str, Any],
    types: dict[str, str],
) -> None:
    if not changed:
        return
    assignments = [sql.SQL("{} = %s").format(qname(col)) for col in changed]
    assignments.append(sql.SQL("loaded_at = now()"))
    params = [
        canonical_db_value(py_value(row.get(col)), types.get(col, "text"))
        for col in changed
    ] + [record_id]
    cur = conn.cursor()
    cur.execute(
        sql.SQL("update {} set {} where {} = %s").format(
            T(schema, table),
            sql.SQL(", ").join(assignments),
            qname(id_col),
        ),
        params,
    )
    cur.close()


def soft_delete(conn, schema: str, table: str, id_col: str, record_id: str, mode: str) -> None:
    cur = conn.cursor()
    if mode == "hard":
        cur.execute(
            sql.SQL("delete from {} where {} = %s").format(T(schema, table), qname(id_col)),
            (record_id,),
        )
    else:
        cur.execute(
            sql.SQL("update {} set deleted_at = now() where {} = %s and deleted_at is null").format(
                T(schema, table), qname(id_col)
            ),
            (record_id,),
        )
    cur.close()


def apply_entity(
    conn,
    schema: str,
    config: MappingConfig,
    entity: str,
    deltas: list[dict[str, Any]],
    cleaned_by_id: dict[str, dict[str, Any]],
    types: dict[str, str],
    *,
    id_col: str,
    table: str,
    generated: set[str] | None = None,
) -> ApplyStats:
    stats = ApplyStats()
    existing = load_target_rows(conn, schema, table, id_col)
    generated = generated or set()
    delete_mode = str(config.settings.get("delete_mode", "soft")).lower()

    for delta in deltas:
        record_id = delta["record_id"]
        action = delta["action"]
        if action == "delete":
            if existing.get(record_id) is None:
                mark_delta(conn, schema, delta["delta_id"], "skipped")
                stats.unchanged += 1
                continue
            if existing[record_id].get("deleted_at") is not None:
                mark_delta(conn, schema, delta["delta_id"], "skipped")
                stats.unchanged += 1
                continue
            soft_delete(conn, schema, table, id_col, record_id, delete_mode)
            mark_delta(conn, schema, delta["delta_id"], "applied", changed=[id_col])
            stats.deleted += 1
            continue

        row = cleaned_by_id.get(record_id)
        if row is None:
            mark_delta(conn, schema, delta["delta_id"], "skipped", error="row dropped by cleaning")
            stats.unchanged += 1
            continue

        previous = existing.get(record_id)
        if previous is None or previous.get("deleted_at") is not None:
            if previous is not None:
                row = {
                    col: value for col, value in row.items()
                    if DERIVED_INPUTS.get(col, {col}) <= delta["payload"].keys()
                }
            upsert_row(conn, schema, table, id_col, row, types, generated)
            mark_delta(conn, schema, delta["delta_id"], "applied", changed=list(row.keys()))
            stats.inserted += 1
            continue

        changed = []
        changed_inputs = set(delta["changed_columns"] or [])
        for col, value in row.items():
            if col == id_col or col not in types or col in generated or col in ("loaded_at", "deleted_at"):
                continue
            inputs = DERIVED_INPUTS.get(col, {col})
            if not inputs <= delta["payload"].keys() or not inputs & changed_inputs:
                continue
            ctype = types.get(col, "text")
            if canonical_db_value(value, ctype) != canonical_db_value(previous.get(col), ctype):
                changed.append(col)
        if not changed:
            mark_delta(conn, schema, delta["delta_id"], "skipped", changed=[])
            stats.unchanged += 1
            continue
        update_row(conn, schema, table, id_col, record_id, changed, row, types)
        mark_delta(conn, schema, delta["delta_id"], "applied", changed=changed)
        stats.updated += 1
    return stats


def clean_delta_frame(
    deltas: list[dict[str, Any]],
    cleaner,
    *args,
) -> tuple[pd.DataFrame, dict[str, dict[str, Any]]]:
    rows = [
        d["payload"] for d in deltas
        if d["action"] in ("insert", "update") and d.get("payload")
    ]
    if not rows:
        return pd.DataFrame(), {}
    frame = pd.DataFrame(rows)
    cleaned = cleaner(frame, *args) if args else cleaner(frame)
    return cleaned, {}


def id_keyed(cleaned: pd.DataFrame, id_col: str) -> dict[str, dict[str, Any]]:
    if cleaned.empty:
        return {}
    result = {}
    for row in cleaned.to_dict(orient="records"):
        value = row.get(id_col)
        if value is None:
            continue
        result[str(value)] = row
    return result


def entity_states(conn, schema: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    customers = pd.DataFrame(load_target_rows(conn, schema, "customers", "customer_id").values())
    products = pd.DataFrame(load_target_rows(conn, schema, "products", "product_id").values())
    return customers, products


def cascade_order_flags(
    conn,
    schema: str,
    changed_customer_ids: set[str],
    changed_product_ids: set[str],
) -> int:
    if not changed_customer_ids and not changed_product_ids:
        return 0
    customers, products = entity_states(conn, schema)
    customer_state = {
        str(row["customer_id"]): row.get("deleted_at") is None or pd.isna(row.get("deleted_at"))
        for _, row in customers.iterrows()
    } if not customers.empty else {}
    product_state = {
        str(row["product_id"]): (
            row.get("deleted_at") is None or pd.isna(row.get("deleted_at")),
            None if pd.isna(row.get("unit_price")) else float(row.get("unit_price")),
        )
        for _, row in products.iterrows()
    } if not products.empty else {}

    where = []
    params: list[Any] = []
    if changed_customer_ids:
        where.append("customer_id = any(%s)")
        params.append(list(changed_customer_ids))
    if changed_product_ids:
        where.append("product_id = any(%s)")
        params.append(list(changed_product_ids))
    cur = conn.cursor()
    cur.execute(
        sql.SQL("select * from {} where ").format(T(schema, "orders"))
        + sql.SQL(" or ").join(sql.SQL(w) for w in where),
        params,
    )
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, row)) for row in cur.fetchall()]
    cur.close()

    updates = 0
    for row in rows:
        cid = row.get("customer_id")
        pid = row.get("product_id")
        valid_customer = bool(cid and customer_state.get(str(cid), False))
        valid_product = bool(pid and product_state.get(str(pid), (False, None))[0])
        price = product_state.get(str(pid), (False, None))[1] if pid else None
        order_price = row.get("unit_price")
        mismatch = bool(
            valid_product and price is not None
            and order_price is not None and not pd.isna(order_price)
            and float(order_price) != price
        )
        changed = []
        if bool(row.get("is_customer_valid")) != valid_customer:
            changed.append("is_customer_valid")
        if bool(row.get("is_product_valid")) != valid_product:
            changed.append("is_product_valid")
        if bool(row.get("price_mismatch")) != mismatch:
            changed.append("price_mismatch")
        if changed:
            update_row(conn, schema, "orders", "order_id", str(row["order_id"]), changed, {
                "is_customer_valid": valid_customer,
                "is_product_valid": valid_product,
                "price_mismatch": mismatch,
            }, {
                "is_customer_valid": "boolean",
                "is_product_valid": "boolean",
                "price_mismatch": "boolean",
            })
            updates += 1
    return updates


def update_snapshot(
    conn,
    schema: str,
    config: MappingConfig,
    batch_id: str,
    entity: str,
    rows: list[dict[str, Any]],
    cleaned_by_id: dict[str, dict[str, Any]],
    deleted_ids: set[str],
) -> None:
    dataset = config.dataset(entity)
    id_col = dataset.id_column
    types = dataset.target_types
    cur = conn.cursor()
    # The source may contain duplicate IDs; detect_delta keeps the most
    # populated row (later row wins on a tie).  Use the same choice here so the
    # snapshot does not drift between runs.
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        try:
            record_id = normalize_id(row.get(id_col), entity)
        except MappingError:
            continue
        normalized = {**row, id_col: record_id}
        grouped.setdefault(record_id, []).append(normalized)
    chosen = {
        record_id: max(
            candidates,
            key=lambda item: (
                sum(1 for key, value in item.items() if not key.startswith("__") and not _blank(value)),
                item.get("__source_row", 0),
            ),
        )
        for record_id, candidates in grouped.items()
    }
    payloads = []
    for record_id, row in chosen.items():
        clean = cleaned_by_id.get(record_id)
        payloads.append(
            (
                entity,
                record_id,
                payload_hash({k: v for k, v in row.items() if not k.startswith("__")}),
                Json({k: v for k, v in row.items() if not k.startswith("__")}),
                clean_row_hash(clean, types) if clean else None,
                batch_id,
            )
        )
    if payloads:
        execute_values(
            cur,
            sql.SQL(
                """
                insert into {t}
                    (entity, record_id, source_hash, source_data, clean_hash,
                     last_seen_batch)
                values %s
                on conflict (entity, record_id) do update set
                    source_hash = excluded.source_hash,
                    source_data = {t}.source_data || excluded.source_data,
                    clean_hash = coalesce(excluded.clean_hash, {t}.clean_hash),
                    last_seen_batch = excluded.last_seen_batch,
                    deleted_at = null,
                    updated_at = now()
                """
            ).format(t=T(schema, "etl_source_snapshot")).as_string(conn),
            payloads,
            page_size=500,
        )
    if deleted_ids:
        cur.execute(
            sql.SQL(
                """
                update {t}
                   set deleted_at = now(), last_seen_batch = %s, updated_at = now()
                 where entity = %s and record_id = any(%s)
                """
            ).format(t=T(schema, "etl_source_snapshot")),
            (batch_id, entity, list(deleted_ids)),
        )
    cur.close()


def update_run_counts(conn, schema: str, run_id: int, counts: dict[str, int]) -> None:
    cur = conn.cursor()
    cur.execute(
        sql.SQL(
            """
            update {t}
               set rows_read = %s,
                   rows_written = %s,
                   rows_inserted = %s,
                   rows_updated = %s,
                   rows_deleted = %s,
                   rows_unchanged = %s,
                   rows_rejected = %s,
                   schema_changes = %s
             where run_id = %s
            """
        ).format(t=T(schema, "etl_run_log")),
        (
            counts.get("rows_read", 0),
            counts.get("inserted", 0) + counts.get("updated", 0) + counts.get("deleted", 0) + counts.get("cascaded", 0),
            counts.get("inserted", 0),
            counts.get("updated", 0) + counts.get("cascaded", 0),
            counts.get("deleted", 0),
            counts.get("unchanged", counts.get("skipped", 0)),
            counts.get("rejected", 0),
            counts.get("schema_changes", 0),
            run_id,
        ),
    )
    cur.close()


def ensure_target_columns(
    conn,
    schema: str,
    config: MappingConfig,
) -> int:
    """Add mapped columns in the same transaction as the target writes."""
    changed = 0
    cur = conn.cursor()
    for entity in ENTITY_ORDER:
        dataset = config.dataset(entity)
        table = dataset.table
        cur.execute(
            """
            select column_name
              from information_schema.columns
             where table_schema = %s and table_name = %s
            """,
            (schema, table),
        )
        existing = {r[0] for r in cur.fetchall()}
        for col in dataset.columns:
            if col.target in existing or col.derived:
                continue
            ctype = col.type if col.type in ("text", "integer", "numeric", "date", "boolean") else "text"
            cur.execute(
                sql.SQL("alter table {} add column if not exists {} {}").format(
                    T(schema, table), qname(col.target), sql.SQL(ctype)
                )
            )
            changed += 1
    cur.close()
    return changed


# ---------------------------------------------------------------------------
# stage orchestration
# ---------------------------------------------------------------------------
def stage_ingest(conn, args, config: MappingConfig, source: Path) -> dict[str, Any]:
    batch_id = args.batch_id
    source_hash = file_sha256(source)
    run_id = start_run(conn, args.schema, batch_id, source, source_hash)
    if not args.dry_run:
        # Keep the run marker even if the data transaction is rolled back, so
        # the failure step can close the same row instead of creating a
        # duplicate.
        conn.commit()
        cur = conn.cursor()
        cur.execute(
            sql.SQL("""
                update {t}
                   set status = 'failed', finished_at = now(),
                       error_message = 'Superseded by a newer incremental batch'
                 where status = 'running' and pipeline_name = %s and run_id <> %s
            """).format(t=T(args.schema, "etl_run_log")),
            (PIPELINE, run_id),
        )
        cur.execute(
            sql.SQL("update {t} set status = 'superseded' where status = 'pending'").format(
                t=T(args.schema, "etl_delta_log")
            )
        )
        cur.close()
    workbook = read_workbook(source, config)
    counts = {"rows_read": 0, "inserted": 0, "updated": 0, "deleted": 0, "skipped": 0, "rejected": 0, "schema_changes": 0}
    sequence = 0
    for entity in ENTITY_ORDER:
        data = workbook[entity]
        extra = load_extra_mappings(conn, args.schema, entity)
        # Merge columns discovered on previous runs into the in-memory spec so
        # later stages (schema check, clean hash, upsert) know about them.
        config.datasets[entity] = extend_dataset(config.dataset(entity), extra)
        resolution, sequence, row_count = ingest_dataset(
            conn, args.schema, config, batch_id, batch_id, source, source_hash,
            data, extra, sequence,
        )
        counts["rows_read"] += row_count
        counts["schema_changes"] += len(resolution.added)
        # On an existing database, seed unknown target IDs before detecting
        # deletes.  This is a no-op after the first run.
        sync_snapshot_from_target(conn, args.schema, config, entity)
        summary = detect_delta(
            conn, args.schema, config, batch_id, batch_id, entity, dry_run=args.dry_run
        )
        for key in ("inserted", "updated", "deleted", "skipped", "rejected"):
            counts[key] += summary[key]
        print(
            f"[{entity}] read={summary['rows_read']} insert={summary['inserted']} "
            f"update={summary['updated']} delete={summary['deleted']} "
            f"skip={summary['skipped']} reject={summary['rejected']}"
        )

    update_run_counts(conn, args.schema, run_id, counts)
    context = {
        "batch_id": batch_id,
        "run_id": run_id,
        "source_file": str(source),
        "source_hash": source_hash,
        "counts": counts,
    }
    if args.dry_run:
        print("[dry-run] rolling back ingest")
        conn.rollback()
        return context
    conn.commit()
    if args.stage == "ingest":
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CURRENT_BATCH.with_suffix(".tmp")
        tmp.write_text(json.dumps(context, indent=2), encoding="utf-8")
        tmp.replace(CURRENT_BATCH)
    return context


def stage_apply(conn, args, config: MappingConfig, context: dict[str, Any]) -> dict[str, int]:
    batch_id = context["batch_id"]
    run_id = int(context["run_id"])
    for entity in ENTITY_ORDER:
        extra = load_extra_mappings(conn, args.schema, entity)
        config.datasets[entity] = extend_dataset(config.dataset(entity), extra)
    counts = context["counts"]
    counts["schema_changes"] = max(
        counts.get("schema_changes", 0), ensure_target_columns(conn, args.schema, config)
    )
    deltas = load_deltas(conn, args.schema, batch_id)
    if not deltas:
        # Even when nothing changed, refresh source_data so a newly added
        # column is remembered and later edits to it are detected.
        input_rows = {
            entity: load_input_rows(conn, args.schema, batch_id, entity)
            for entity in ENTITY_ORDER
        }
        for entity in ENTITY_ORDER:
            update_snapshot(
                conn, args.schema, config, batch_id, entity,
                input_rows[entity], {}, set(),
            )
        print("[apply] no pending delta")
        counts = dict(context.get("counts", {}))
        counts["unchanged"] = max(
            0,
            counts.get("rows_read", 0) - counts.get("inserted", 0)
            - counts.get("updated", 0)
            - counts.get("rejected", 0),
        )
        update_run_counts(conn, args.schema, run_id, counts)
        if args.finalize or args.stage == "all":
            finish_run(conn, args.schema, run_id, "success")
        conn.commit()
        return {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 0, "cascaded": 0}

    # Current source rows are needed for snapshot refresh.
    input_rows = {
        entity: load_input_rows(conn, args.schema, batch_id, entity)
        for entity in ENTITY_ORDER
    }

    customers_delta = deltas.get("customers", [])
    products_delta = deltas.get("products", [])
    orders_delta = deltas.get("orders", [])

    # Customers
    customer_clean, _ = clean_delta_frame(customers_delta, clean_customers)
    customer_by_id = id_keyed(customer_clean, "customer_id")
    customer_types = target_column_types(conn, args.schema, "customers")
    customer_stats = apply_entity(
        conn, args.schema, config, "customers", customers_delta, customer_by_id,
        customer_types, id_col="customer_id", table="customers",
    )

    # Products
    product_clean, _ = clean_delta_frame(products_delta, clean_products)
    product_by_id = id_keyed(product_clean, "product_id")
    product_types = target_column_types(conn, args.schema, "products")
    product_stats = apply_entity(
        conn, args.schema, config, "products", products_delta, product_by_id,
        product_types, id_col="product_id", table="products",
    )

    # Orders use the post-delta customer/product state.
    current_customers, current_products = entity_states(conn, args.schema)
    order_clean, _ = clean_delta_frame(
        orders_delta, clean_orders, current_customers, current_products
    )
    order_by_id = id_keyed(order_clean, "order_id")
    order_types = target_column_types(conn, args.schema, "orders")
    order_stats = apply_entity(
        conn, args.schema, config, "orders", orders_delta, order_by_id,
        order_types, id_col="order_id", table="orders",
        generated={"line_total"},
    )

    # A customer/product change can alter flags on orders that are not in the
    # order delta.  Update only those flag columns.
    changed_customers = {
        d["record_id"] for d in customers_delta
        if d["action"] in ("insert", "update", "delete")
    }
    changed_products = {
        d["record_id"] for d in products_delta
        if d["action"] in ("insert", "update", "delete")
    }
    cascaded = cascade_order_flags(conn, args.schema, changed_customers, changed_products)

    # Refresh snapshot for every row that is still in the source.
    for entity in ENTITY_ORDER:
        dataset = config.dataset(entity)
        rows = input_rows[entity]
        cleaned_map = {
            "customers": customer_by_id,
            "products": product_by_id,
            "orders": order_by_id,
        }[entity]
        deleted_ids = {
            d["record_id"] for d in deltas.get(entity, []) if d["action"] == "delete"
        }
        update_snapshot(
            conn, args.schema, config, batch_id, entity, rows,
            cleaned_map, deleted_ids,
        )

    counts = {
        "rows_read": context.get("counts", {}).get("rows_read", 0),
        "inserted": customer_stats.inserted + product_stats.inserted + order_stats.inserted,
        "updated": customer_stats.updated + product_stats.updated + order_stats.updated,
        "deleted": customer_stats.deleted + product_stats.deleted + order_stats.deleted,
        "rejected": context.get("counts", {}).get("rejected", 0),
        "cascaded": cascaded,
        "schema_changes": context.get("counts", {}).get("schema_changes", 0),
    }
    counts["unchanged"] = max(
        0,
        counts["rows_read"] - counts["inserted"] - counts["updated"]
        - counts["rejected"],
    )
    update_run_counts(conn, args.schema, run_id, counts)
    if args.finalize or args.stage == "all":
        finish_run(conn, args.schema, run_id, "success")
    conn.commit()
    print(
        "[apply] inserted={inserted} updated={updated} deleted={deleted} "
        "unchanged={unchanged} cascaded={cascaded}".format(**counts)
    )
    return counts


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Incremental ETL")
    parser.add_argument("--source", default=os.environ.get("ETL_SOURCE_FILE", str(DEFAULT_SOURCE)))
    parser.add_argument("--mapping", default=str(DEFAULT_MAPPING))
    parser.add_argument("--stage", choices=["ingest", "apply", "all"], default="all")
    parser.add_argument("--schema", default=None)
    parser.add_argument("--batch-id", type=uuid.UUID)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--finalize", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv(ENV_PATH, encoding="utf-8-sig", interpolate=False)
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.dry_run and args.stage == "apply":
        print("--dry-run checks a source workbook. Use --stage ingest or --stage all.", file=sys.stderr)
        return 2
    config = load_mapping(args.mapping)
    args.schema = args.schema or config.schema
    source = Path(args.source).expanduser().resolve()
    if args.stage in ("ingest", "all") and not source.exists():
        print(f"Source workbook not found: {source}", file=sys.stderr)
        return 2

    args.batch_id = str(args.batch_id or uuid.uuid4())
    try:
        conn = connect()
    except (RuntimeError, psycopg2.Error) as exc:
        print(f"Database connection failed: {exc}", file=sys.stderr)
        return 1
    run_id = None
    try:
        if not args.dry_run:
            with conn.cursor() as cur:
                cur.execute("select pg_advisory_lock(71645000)")
        ensure_schema(conn, args.schema)
        if args.stage in ("ingest", "all"):
            context = stage_ingest(conn, args, config, source)
            if args.dry_run:
                return 0
            run_id = context["run_id"]
        else:
            if not CURRENT_BATCH.exists():
                raise RuntimeError(f"No current batch file: {CURRENT_BATCH}")
            context = json.loads(CURRENT_BATCH.read_text(encoding="utf-8"))
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("""
                        select r.run_id from {current} c
                        join {runs} r on r.run_id = c.run_id
                        where c.id = 1 and c.batch_id = %s and r.run_id = %s
                          and r.status = 'running'
                    """).format(current=T(args.schema, "etl_current_run"), runs=T(args.schema, "etl_run_log")),
                    (context["batch_id"], context["run_id"]),
                )
                if cur.fetchone() is None:
                    raise RuntimeError("The staged batch is no longer pending in this database schema")
            run_id = context["run_id"]
        if args.stage in ("apply", "all"):
            stage_apply(conn, args, config, context)
        return 0
    except Exception as exc:
        conn.rollback()
        if not isinstance(exc, MappingError):
            import traceback
            traceback.print_exc()
        if args.dry_run:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if run_id is None and args.stage != "apply":
            try:
                cur = conn.cursor()
                cur.execute(
                    sql.SQL("select run_id from {} where batch_id = %s and status = 'running'").format(
                        T(args.schema, "etl_run_log")
                    ),
                    (args.batch_id,),
                )
                row = cur.fetchone()
                cur.close()
                run_id = row[0] if row else None
            except Exception:
                run_id = None
        if run_id is not None:
            try:
                finish_run(conn, args.schema, int(run_id), "failed", error=str(exc))
                conn.commit()
            except Exception:
                conn.rollback()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
