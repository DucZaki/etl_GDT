#!/usr/bin/env python3
"""Load mapped workbooks collected by a Hop pipeline, then publish one business batch."""
import argparse
import csv
import json
import logging
import os
import re
import shutil
import sys
import unicodedata
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pandas as pd
import psycopg2
from dotenv import load_dotenv
from openpyxl import load_workbook
from psycopg2 import sql
from psycopg2.extras import Json, execute_values

from clean import BUSINESS_FIELDS, create_views, safe_date, upsert, write_business

ROOT = Path(__file__).resolve().parent.parent
LOG = logging.getLogger("etl")
TYPES = {
    "text": str,
    "integer": int,
    "numeric": Decimal,
    "date": safe_date,
}


def connection_settings():
    load_dotenv(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
    if os.getenv("ETL_BUSINESS_DSN"):
        return {"dsn": os.environ["ETL_BUSINESS_DSN"], "connect_timeout": 10}
    return {
        "host": os.environ["SUPABASE_HOST"],
        "port": os.getenv("SUPABASE_PORT", "5432"),
        "dbname": os.getenv("SUPABASE_DB", "postgres"),
        "user": os.environ["SUPABASE_USER"],
        "password": os.environ["SUPABASE_PASSWORD"],
        "sslmode": os.getenv("SUPABASE_SSLMODE", "require"),
        "connect_timeout": 10,
    }


def header_key(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).strip().casefold().split())


def load_mapping(path):
    mapping = json.loads(path.read_text(encoding="utf-8-sig"))
    sources = {}
    for table, spec in mapping.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", table) or table.startswith(("etl_", "stg_", "v_")):
            raise ValueError(f"Invalid dataset name: {table}")
        columns = spec["columns"]
        if spec["key"] not in columns or spec["key"] not in spec["required"]:
            raise ValueError(f"{table}: key must be a required mapped field")
        if not set(spec["required"]).issubset(columns):
            raise ValueError(f"{table}: required fields must be mapped")
        aliases = {}
        for field, names in columns.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", field):
                raise ValueError(f"{table}: invalid field name {field}")
            for name in [field, *names]:
                previous = aliases.setdefault(header_key(name), field)
                if previous != field or not header_key(name):
                    raise ValueError(f"{table}: ambiguous header alias {name}")
        spec["aliases"] = aliases
        if table in BUSINESS_FIELDS:
            business_fields = BUSINESS_FIELDS[table]
            expected = {source for fields in business_fields.values() for source in fields}
            if set(columns) != expected or spec["key"] != next(iter(business_fields.values()))[0]:
                raise ValueError(f"{table}: keep the existing staging fields and primary key")
        elif set(spec["types"]) != set(columns) or set(spec["types"].values()) - TYPES.keys():
            raise ValueError(f"{table}: provide supported types for every column")
        for sheet in spec["sheets"]:
            name = header_key(sheet)
            if not name or name in sources:
                raise ValueError(f"Duplicate or empty sheet name: {sheet}")
            sources[name] = table
    if not BUSINESS_FIELDS.keys() <= mapping.keys():
        raise ValueError("The existing customers, products and orders mappings are required")
    return mapping, sources


def map_rows(table, spec, rows, location):
    header = next(rows, ())
    indexes = {}
    for index, value in enumerate(header):
        field = spec["aliases"].get(header_key(value))
        if field is not None:
            if field in indexes:
                raise ValueError(f"{location}: multiple columns map to {field}")
            indexes[field] = index
    missing = set(spec["required"]) - indexes.keys()
    if missing:
        raise ValueError(f"{location}: missing headers {', '.join(sorted(missing))}")
    for number, row in enumerate(rows, 2):
        raw = {
            field: str(row[index]).strip() if index < len(row) and row[index] is not None else None
            for field, index in indexes.items()
        }
        if any(raw.values()):
            yield table, number, raw


def workbook_rows(path, mapping, sources):
    if path.suffix.lower() == ".csv":
        table = sources.get(header_key(path.stem))
        if table:
            with path.open(encoding="utf-8-sig", newline="") as handle:
                for _, number, raw in map_rows(table, mapping[table], csv.reader(handle), path.name):
                    yield table, path.stem, number, raw
        return
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        for sheet in book:
            table = sources.get(header_key(sheet.title))
            if table:
                location = f"{path.name}/{sheet.title}"
                for _, number, raw in map_rows(table, mapping[table], sheet.values, location):
                    yield table, sheet.title, number, raw
    finally:
        book.close()


def load_staging(connection, directory, run_id, mapping, sources):
    paths = sorted(
        path for path in directory.glob("*/*")
        if path.is_file() and path.suffix.lower() in (".xlsx", ".csv") and not path.name.startswith("~$")
    )
    if not paths:
        raise ValueError("No input workbooks or CSV files were collected")
    counts = dict.fromkeys(mapping, 0)
    with connection, connection.cursor() as cursor:
        cursor.execute("""
            create table if not exists public.etl_input_rows (
                run_id uuid not null, sequence bigint not null, dataset text not null,
                source_file text not null, sheet text not null, source_row integer not null,
                payload jsonb not null, primary key (run_id, sequence)
            );
            alter table public.etl_input_rows enable row level security;
        """)
        # Only replace this batch so the incremental workflow keeps its staged input.
        cursor.execute("delete from public.etl_input_rows where run_id = %s", (run_id,))
        batch = []
        sequence = 0
        for path in paths:
            LOG.info("read_file file=%s", path.name)
            try:
                for table, sheet, number, raw in workbook_rows(path, mapping, sources):
                    sequence += 1
                    counts[table] += 1
                    batch.append((run_id, sequence, table, path.name, sheet, number, Json(raw)))
                    if len(batch) == 1000:
                        store_rows(cursor, batch)
                        batch.clear()
            except Exception:
                LOG.error("read_file_failed file=%s", path.name)
                raise
        store_rows(cursor, batch)
        if sequence == 0:
            raise ValueError("No data rows matched the configured sheets")
    LOG.info("staged files=%d counts=%s", len(paths), counts)
    return sum(counts.values())


def store_rows(cursor, batch):
    execute_values(cursor, """
        insert into public.etl_input_rows
            (run_id, sequence, dataset, source_file, sheet, source_row, payload)
        values %s
    """, batch)


def read_dataset(cursor, run_id, table):
    cursor.execute(
        """select sequence, payload, source_file, sheet, source_row from public.etl_input_rows
           where run_id = %s and dataset = %s order by sequence""",
        (run_id, table),
    )
    return cursor.fetchall()


def business_frame(records, columns):
    rows = [dict.fromkeys(columns) | raw | {"_loaded_at": sequence, "_present": set(raw)}
            for sequence, raw, *_ in records]
    return pd.DataFrame(rows, columns=[*columns, "_loaded_at", "_present"], dtype=object)


def write_configured_table(cursor, table, spec, records):
    key = spec["key"]
    unique = {}
    for _, raw, source, sheet, number in records:
        values = {}
        for name, text in raw.items():
            try:
                value = TYPES[spec["types"][name]](text) if text else None
                if spec["types"][name] == "numeric" and value is not None and not value.is_finite():
                    raise ValueError("non-finite number")
                if (text or name == key) and value is None:
                    raise ValueError("invalid or missing value")
            except (ValueError, ArithmeticError) as error:
                raise ValueError(f"{source}/{sheet}:{number}: invalid {name}") from error
            values[name] = value
        unique[values[key]] = values | {"_present": set(raw)}

    columns = [
        sql.SQL("{} {}").format(sql.Identifier(name), sql.SQL(kind))
        for name, kind in spec["types"].items()
    ]
    cursor.execute(sql.SQL("create table if not exists public.{} ({}, primary key ({}))").format(
        sql.Identifier(table), sql.SQL(", ").join(columns), sql.Identifier(key)))
    cursor.execute(sql.SQL("alter table public.{} enable row level security").format(sql.Identifier(table)))
    return upsert(cursor, table, key, {name: (name,) for name in spec["columns"]}, unique.values())


def run(directory, run_id, mapping_file, started):
    mapping, sources = load_mapping(mapping_file)
    bus_settings = connection_settings()
    staging_dsn = os.getenv("ETL_STAGING_DSN")
    staging_settings = {"dsn": staging_dsn, "connect_timeout": 10} if staging_dsn else bus_settings
    if not staging_dsn:
        LOG.warning("ETL_STAGING_DSN is unset; using the business database for staging")

    with closing(psycopg2.connect(**bus_settings)) as bus, closing(psycopg2.connect(**staging_settings)) as stg:
        with bus, bus.cursor() as cursor:
            # Covers staging, publishing and the history record across Drive and local runs.
            cursor.execute("select pg_advisory_xact_lock(71645000)")
            with stg, stg.cursor() as stage:
                # Retain exclusive access to the staging snapshot until publishing is finished.
                stage.execute("select pg_advisory_lock(71645001)")
            cursor.execute((ROOT / "sql/init/02_target.sql").read_text(encoding="utf-8"))
            cursor.execute((ROOT / "sql/init/03_logging.sql").read_text(encoding="utf-8"))
            count = load_staging(stg, directory, run_id, mapping, sources)
            LOG.info("publish_start")
            with stg, stg.cursor() as stage:
                business = [
                    business_frame(read_dataset(stage, run_id, table), mapping[table]["columns"])
                    for table in BUSINESS_FIELDS
                ]
                written = write_business(cursor, *business)
                for table, spec in mapping.items():
                    if table not in BUSINESS_FIELDS:
                        rows = read_dataset(stage, run_id, table)
                        if rows:
                            written[table] = write_configured_table(cursor, table, spec, rows)
            create_views(cursor)
            cursor.execute("""
                insert into public.etl_run_log
                    (batch_id, pipeline_name, started_at, finished_at, status, rows_read, rows_written, triggered_by)
                values (%s, 'etl_to_db', %s, clock_timestamp(), 'success', %s, %s, 'workflow')
            """, (run_id, started, count, sum(written.values())))
        LOG.info("publish_committed rows_read=%d changed=%s", count, written)


def record_failure(run_id, started, step):
    try:
        with closing(psycopg2.connect(**connection_settings())) as bus, bus, bus.cursor() as cursor:
            cursor.execute("select to_regclass('public.etl_run_log')")
            if cursor.fetchone()[0] is not None:
                cursor.execute("""
                    insert into public.etl_run_log
                        (batch_id, pipeline_name, started_at, finished_at, status, error_message, triggered_by)
                    values (%s, 'etl_to_db', %s, clock_timestamp(), 'failed', %s, 'workflow')
                """, (run_id, started, f"{step} failed. See the file log and Hop execution log."))
    except (KeyError, psycopg2.Error):
        LOG.warning("could_not_record_failure_in_business_database")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=UUID)
    parser.add_argument("collection_root", type=Path)
    parser.add_argument("mapping", type=Path, nargs="?", default=ROOT / "cleaning/mapping.json")
    parser.add_argument("--collect-failed", action="store_true")
    args = parser.parse_args()
    run_id = str(args.run_id)
    started = datetime.now().astimezone()
    log_dir = ROOT / "logs" / started.strftime("%Y/%m/%d")
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO, format=f"%(asctime)s %(levelname)s run_id={run_id} %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(log_dir / f"{run_id}.log", encoding="utf-8")],
    )
    directory = args.collection_root / run_id
    try:
        if args.collect_failed:
            LOG.error("file_collection_failed; see the Collect files action in the Hop execution log")
            record_failure(run_id, started, "Collect files")
            return 1
        run(directory, run_id, args.mapping, started)
    except psycopg2.Error as error:
        LOG.error("database_failed type=%s sqlstate=%s", type(error).__name__, error.pgcode)
        record_failure(run_id, started, "Map stage and upsert")
        return 1
    except Exception as error:
        LOG.error("failed %s: %s", type(error).__name__, error)
        record_failure(run_id, started, "Map stage and upsert")
        return 1
    finally:
        cache = ROOT / "logs" / "input-cache"
        if directory.is_dir() and directory.resolve() == cache / run_id:
            try:
                shutil.rmtree(directory)
            except OSError:
                LOG.warning("could_not_remove_input_cache")
    return 0


if __name__ == "__main__":
    sys.exit(main())
