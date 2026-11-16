# etl_GDT

ETL pipeline: **Google Drive (xlsx) -> Apache Hop -> Supabase Postgres**, plus a
read-only Flask API.

The default flow is **incremental**:

```
Drive xlsx
  -> Hop COPY_FILES -> data/incoming/source_raw.xlsx
  -> Hop Shell: cleaning/incremental.py --stage ingest
       read workbook -> resolve headers -> stg/etl_input_rows -> etl_delta_log
  -> Hop Shell: cleaning/incremental.py --stage apply
       clean changed rows -> update only changed columns -> soft-delete missing IDs
       -> refresh snapshot -> etl_run_log
  -> SQL: security/views -> log success
```

The legacy full-reload flow is kept as a fallback:

- `workflows/etl_drive_to_db_full.hwf`
- `workflows/etl_local_to_db_full.hwf`
- `cleaning/clean.py` (shares cleaning rules with `cleaning/transform.py`)

## What "incremental" means here

Every source row has a stable ID (`customer_id`, `product_id`, `order_id`).
`etl_source_snapshot` stores the last source payload for each ID, so a run can
tell exactly what changed:

| Source change | Behaviour |
|---|---|
| One cell edited | `update` only that column; other columns are not written |
| New row | `insert` only that row |
| Deleted row | `deleted_at = now()` (soft delete); safety abort above 10% missing IDs |
| New column | column added as `text`, recorded in `etl_schema_drift` / `etl_column_mapping`, backfilled |
| Renamed column | alias / fuzzy header match; no new target column |
| Reordered columns | matched by header name, not position |
| Duplicate ID | most populated row wins; other rows go to `etl_rejects` |
| Missing/blank ID | row goes to `etl_rejects`, run continues |
| Duplicate/no-change run | no target rows written |

Cleaning still happens before every write, so formatting-only changes are
detected by comparing the cleaned row with the database row and do not produce
an update.

`config/mapping.yml` is the reviewed source -> target contract. The resolver
extends it at runtime with columns discovered in the database
(`etl_column_mapping`), and can auto-add genuinely new source columns.

## Quick start

```bash
# Drive -> Supabase, incremental (scheduled 02:00 inside Hop)
/Users/minhduc/Documents/WorkSpace/etl_GDT_tools/bin/run-workflow.sh

# local xlsx -> Supabase, incremental (no Drive)
/Users/minhduc/Documents/WorkSpace/etl_GDT_tools/bin/run-workflow.sh --local

# full reload fallback
/Users/minhduc/Documents/WorkSpace/etl_GDT_tools/bin/run-workflow.sh --full
/Users/minhduc/Documents/WorkSpace/etl_GDT_tools/bin/run-workflow.sh --local --full
```

The workflow `Start` action has `Repeat` enabled, daily at 02:00
(`doNotWaitOnFirstExecution=N`). `hop-run` stays alive between runs.

Open the GUI:

```bash
/Users/minhduc/Documents/WorkSpace/etl_GDT_tools/bin/open-gui.sh workflows/etl_drive_to_db.hwf
```

## Database setup

For a fresh database, run these once (the workflow also runs them idempotently):

```text
sql/init/01_staging.sql       stg_* staging tables
sql/init/02_target.sql        customers/products/orders + deleted_at
sql/init/03_logging.sql       etl_run_log / etl_rejects + counters
sql/init/06_security.sql      RLS, FKs, views
sql/init/07_incremental.sql   snapshot, delta, drift, mapping, current run
sql/init/04_api.sql           API role/policies (if used)
```

For an existing database, the `alter table ... add column if not exists`
statements in those files are safe to re-run.

## Testing on a separate schema

Do not apply the local sample workbook to `public` when Drive contains different
data. Create a clone schema and point the incremental job at it:

```bash
python3 - <<'PY'
# create schema, clone public target tables, then:
#   python3 cleaning/incremental.py \
#     --source data/incoming/test.xlsx --stage all --schema etl_test --finalize
PY
```

Useful checks:

```sql
select run_id, status, rows_read, rows_inserted, rows_updated, rows_deleted,
       rows_unchanged, rows_rejected, schema_changes, error_message
  from etl_test.etl_run_log order by run_id desc;

select entity, record_id, action, status, changed_columns
  from etl_test.etl_delta_log order by delta_id desc;

select entity, status, source_column, target_column
  from etl_test.etl_schema_drift order by drift_id desc;
```

Unit tests (no database needed):

```bash
python3 -m pytest -q tests
```

## Read API

Flask + psycopg2, read-only.

```bash
/Users/minhduc/Documents/WorkSpace/etl_GDT_tools/bin/run-api.sh --daemon
/Users/minhduc/Documents/WorkSpace/etl_GDT_tools/bin/stop-api.sh
```

Base URL: `http://127.0.0.1:8000` (change `API_HOST` / `API_PORT` in `.env`).
If `API_KEY` is set, send `X-API-Key`.

| Method | Path | Description |
|---|---|---|
| GET | `/health` | API + DB health (public) |
| GET | `/api/v1/summary` | active counts, revenue, latest run |
| GET | `/api/v1/customers` | list (`limit`, `offset`, `q`, `status`, `country`, `include_deleted`) |
| GET | `/api/v1/customers/<id>` | one customer + active orders |
| GET | `/api/v1/products` | list (`limit`, `offset`, `q`, `category`, `currency`, `include_deleted`) |
| GET | `/api/v1/products/<id>` | one product + active orders |
| GET | `/api/v1/orders` | list (`limit`, `offset`, `customer_id`, `product_id`, `status`, `from`, `to`, `include_deleted`) |
| GET | `/api/v1/orders/<id>` | one order + customer + product |
| GET | `/api/v1/order-details` | joined orders + customers + products |
| GET | `/api/v1/etl/runs` | run history with incremental counters |
| GET | `/api/v1/etl/deltas` | delta plan (`entity`, `action`, `status`, `batch_id`) |
| GET | `/api/v1/etl/schema-drift` | added/removed/renamed/unmapped columns |
| GET | `/api/v1/etl/rejects` | rejected rows (`batch_id`, `transform`) |

Soft-deleted rows are hidden by default; pass `include_deleted=1` to include
them. Pagination is `limit` default 50 / max 200.

Postman: import `api/etl_gdt.postman_collection.json` and set the `apiKey`
collection variable. See `api/README.md`.

## Logs

- Hop CLI: `logs/run_YYYYMMDD_HHMMSS.log`
- Hop GUI: `logs/executions/<uuid>/workflow-log.txt`
- Daemon: `logs/daemon_YYYYMMDD_HHMMSS.log`
- API daemon: `logs/api_YYYYMMDD_HHMMSS.log`
- Newest log: `/Users/minhduc/Documents/WorkSpace/etl_GDT_tools/bin/last-log.sh`
- Copy newest: `/Users/minhduc/Documents/WorkSpace/etl_GDT_tools/bin/last-log.sh --copy`

## Operational notes

- **Manual runs**: the daemon holds `/tmp/etl_gdt_workflow.lock`, so stop it
  first (`stop-daemon.sh`) before running `run-workflow.sh` by hand.
- **Rollback**: switch to `--full` to rebuild from the source workbook. The
  full flow upserts every row, clears `deleted_at` for rows present again, and
  soft-deletes rows that disappeared.
- **Delete guard**: an incremental run aborts if more than 10% of known IDs
  disappear; this catches a truncated/wrong source file. Override with
  `settings.max_delete_ratio` in `config/mapping.yml`.
- **Duplicates**: duplicates are rejected into `etl_rejects`; the row with the
  most populated fields wins (later source row on a tie).
- **New columns**: added as `text` and backfilled. Change the type in
  `config/mapping.yml` and run the full fallback if a typed column is required.
- **Google OAuth**: the OAuth app is still in Testing mode, so the refresh token
  may expire about every 7 days and needs re-authentication.
- Rotate `API_KEY` before exposing the API publicly (`openssl rand -hex 32`).
