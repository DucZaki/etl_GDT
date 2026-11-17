# etl_GDT

ETL pipeline: **Google Drive (xlsx) -> Apache Hop -> Supabase Postgres**, plus a
read-only Flask API.

The default flow is **incremental**:

```
Drive xlsx
  -> Hop initializes tables, permissions and views
  -> Hop copies the workbook to data/incoming/<workflow-id>.xlsx
  -> cleaning/incremental.py --stage all
       map headers -> stage input -> plan and apply changes -> refresh snapshot
  -> Hop checks the batch status in etl_run_log
```

The legacy full-reload flow is kept as a fallback:

- `workflows/etl_drive_to_db_full.hwf`
- `workflows/etl_load_batch.hwf` for configured extra tables such as `suppliers`
- [Full-load and configured-table guide](docs/pipeline-workflow.md)

## What "incremental" means here

Every source row has a stable ID (`customer_id`, `product_id`, `order_id`).
`etl_source_snapshot` stores the last source payload for each ID, so a run can
tell exactly what changed:

| Source change | Behaviour |
|---|---|
| One cell edited | Update the changed value and any affected validation fields |
| New row | `insert` only that row |
| Deleted row | `deleted_at = now()` (soft delete); safety abort above 10% missing IDs |
| New column | column added as `text`, recorded in `etl_schema_drift` / `etl_column_mapping`, backfilled |
| Renamed column | alias / fuzzy header match; no new target column |
| Reordered columns | matched by header name, not position |
| Missing optional column | Existing values are preserved |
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

On Windows, install the Python dependencies in the project environment:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r cleaning/requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
if (!(Test-Path metadata/rdbms/supabase.json)) {
    Copy-Item metadata/rdbms/supabase.json.example metadata/rdbms/supabase.json
}
```

Fill in `SUPABASE_*` in `.env` for Python. Set the same variables in a private
[Hop lifecycle environment](https://hop.apache.org/manual/latest/projects/projects-environments.html)
and activate it in Hop. Configure the OAuth credentials and token folder in
**Tools → Options → Google Drive**. Preview the source in
`pipelines/drive/01_check_drive.hpl`. Set `GDRIVE_SOURCE_PATH` in the pipeline
or workflow parameters when you use a different workbook.

Open `workflows/etl_drive_to_db.hwf` with the `local` run configuration.
Its defaults use the Windows runner and Drive workbook
`googledrive:///etl/sample_data_dirty.xlsx`. On Linux or macOS, set
`ETL_INCREMENTAL_RUNNER` to the absolute path of `cleaning/incremental.sh`
and install dependencies in the Python environment used by Hop.

The scheduler starts `etl_drive_to_db_once.hwf` daily at 02:00 in the Hop host's
time zone. Open that child workflow directly for a single run. Use
`etl_drive_to_db_full.hwf` to refresh
staging and upsert the three core tables. Use `etl_load_batch.hwf` and
`cleaning/mapping.json` to load configured tables.

## Database setup

For a fresh database, run these once (the workflow also runs them idempotently):

```text
sql/init/01_staging.sql       stg_* staging tables
sql/init/02_target.sql        customers/products/orders + deleted_at
sql/init/03_logging.sql       etl_run_log / etl_rejects + counters
sql/init/07_incremental.sql   snapshot, delta, drift, mapping, current run
sql/init/06_security.sql      RLS, FKs, views
```

For an existing database, the `alter table ... add column if not exists`
statements in those files are safe to re-run.

## Testing on a separate schema

Use a test database or a dedicated schema for the local sample. For example,
start a local database with `docker compose -f docker/compose.yaml --profile dev up -d postgres`,
then run from the repo root.

```powershell
$env:ETL_BUSINESS_DSN = "postgresql://etl:etl@127.0.0.1:55432/etl"
.\.venv\Scripts\python.exe cleaning/incremental.py --source data/sample_data_dirty.xlsx --schema etl_test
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

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```

## Read API

Flask + psycopg2, read-only.

```powershell
.\.venv\Scripts\python.exe -m pip install -r api/requirements.txt
.\.venv\Scripts\python.exe api/app.py
```

Base URL: `http://127.0.0.1:8000` (change `API_HOST` / `API_PORT` in `.env`).
If `API_KEY` is set, send `X-API-Key`.
The API reads the `public` schema. Set `API_DATABASE_DSN` for a dedicated
read connection and apply the database setup above before starting the API.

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

- Workflow audit files go to `logs/executions/<uuid>/workflow-log.txt`.
- Mapped batches write `logs/YYYY/MM/DD/<batch-id>.log`.
- Hop CLI accepts `--logfile`. The API logs to its terminal.

## Docker preview

The Hop image runs `pipelines/drive/01_check_drive.hpl`. Set
`ETL_HOP_STATE_DIR` to a directory containing `config/hop-config.json` and the
OAuth files. Use container paths under `/opt/hop/.hop` in that configuration.
Run `docker compose -f docker/compose.yaml run --rm --build hop`.
[Apache Hop Docker project setup](https://hop.apache.org/manual/latest/hop-server/deploy-project-image.html)

## Operational notes

- Schedule one workflow per source and target. Wait for a running full load to
  finish before starting another, since full loads share `stg_*` tables.
- **Full-load fallback**: open `etl_drive_to_db_full.hwf` to refresh staging and
  upsert present rows. The incremental workflow handles source deletions.
- **Delete guard**: an incremental run aborts if more than 10% of known IDs
  disappear; this catches a truncated/wrong source file. Override with
  `settings.max_delete_ratio` in `config/mapping.yml`.
- **Duplicates**: duplicates are rejected into `etl_rejects`; the row with the
  most populated fields wins (later source row on a tie).
- **New columns**: discovered columns are added as `text`. Use a database
  migration and update the mapping when a target column needs a different type.
- Rotate `API_KEY` before exposing the API publicly (`openssl rand -hex 32`).
