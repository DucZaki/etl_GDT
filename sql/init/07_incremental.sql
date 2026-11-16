-- ============================================================================
-- 07_incremental.sql - mapping, snapshot, delta and schema-drift tables
-- Idempotent.
-- ============================================================================

-- Raw landing.  One row per source row, payload keys already mapped to target
-- column names.  This is the staging area for the incremental flow.
create table if not exists public.etl_input_rows (
  run_id      uuid not null,
  sequence    bigint not null,
  dataset     text not null,
  source_file text not null,
  sheet       text not null,
  source_row  integer not null,
  payload     jsonb not null,
  primary key (run_id, sequence)
);

create table if not exists public.etl_source_file (
  batch_id    uuid not null,
  dataset     text not null,
  source_file text not null,
  file_hash   text,
  sheet       text,
  headers     jsonb not null default '[]'::jsonb,
  row_count   bigint not null default 0,
  ingested_at timestamptz not null default now(),
  primary key (batch_id, dataset)
);

create table if not exists public.etl_source_snapshot (
  entity         text not null,
  record_id      text not null,
  source_hash    text,
  source_data    jsonb not null default '{}'::jsonb,
  clean_hash     text,
  last_seen_batch uuid,
  deleted_at     timestamptz,
  updated_at     timestamptz not null default now(),
  primary key (entity, record_id)
);

create table if not exists public.etl_delta_log (
  delta_id        bigserial primary key,
  batch_id        uuid not null,
  entity          text not null,
  record_id       text not null,
  action          text not null check (action in ('insert', 'update', 'delete')),
  changed_columns text[],
  source_hash     text,
  clean_hash      text,
  status          text not null default 'pending',   -- pending/applied/skipped/error
  error_message   text,
  payload         jsonb not null default '{}'::jsonb,
  created_at      timestamptz not null default now(),
  applied_at      timestamptz
);

create table if not exists public.etl_schema_drift (
  drift_id      bigserial primary key,
  batch_id      uuid not null,
  entity        text not null,
  source_column text,
  target_column text,
  status        text not null,   -- added/removed/renamed/unmapped/missing_required
  severity      text not null default 'info',
  sample_value  text,
  detected_at   timestamptz not null default now()
);

-- Columns discovered from the source on earlier runs.  The YAML file remains
-- the reviewed contract; this table lets a newly added column survive a
-- restart without editing YAML first.
create table if not exists public.etl_column_mapping (
  entity          text not null,
  source_column   text not null,
  target_column   text not null,
  data_type       text not null default 'text',
  active          boolean not null default true,
  first_seen_batch uuid,
  updated_at      timestamptz not null default now(),
  primary key (entity, source_column)
);

-- Single-row pointer used by the workflow's success/failure SQL steps.
create table if not exists public.etl_current_run (
  id         integer primary key default 1 check (id = 1),
  run_id     bigint,
  batch_id   uuid,
  source_file text,
  updated_at timestamptz not null default now()
);

alter table public.etl_run_log add column if not exists rows_inserted bigint;
alter table public.etl_run_log add column if not exists rows_updated bigint;
alter table public.etl_run_log add column if not exists rows_deleted bigint;
alter table public.etl_run_log add column if not exists rows_unchanged bigint;
alter table public.etl_run_log add column if not exists schema_changes bigint;
alter table public.etl_run_log add column if not exists source_file text;
alter table public.etl_run_log add column if not exists source_hash text;

create index if not exists idx_etl_input_batch on public.etl_input_rows(run_id, dataset);
create index if not exists idx_etl_delta_batch on public.etl_delta_log(batch_id);
create index if not exists idx_etl_delta_entity on public.etl_delta_log(entity, record_id);
create index if not exists idx_etl_snapshot_entity on public.etl_source_snapshot(entity);
create index if not exists idx_etl_drift_batch on public.etl_schema_drift(batch_id);
