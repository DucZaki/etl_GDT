-- =============================================================================
-- 01_init_staging.sql - Separate Staging DB schema (initialized ONCE on first run)
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.stg_batches (
    batch_id    UUID PRIMARY KEY,
    triggered_by TEXT NOT NULL DEFAULT 'manual',
    status      TEXT NOT NULL DEFAULT 'running',
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    metrics     JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS public.stg_raw_orders (
    stg_id            BIGSERIAL PRIMARY KEY,
    batch_id          UUID NOT NULL,
    dataset           TEXT NOT NULL,
    source_file       TEXT NOT NULL,
    source_sheet      TEXT NOT NULL,
    source_row        INT NOT NULL,
    data_code         TEXT,
    present_columns   TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    mapped_payload    JSONB NOT NULL DEFAULT '{}'::jsonb,
    raw_payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
    clean_payload     JSONB,
    row_hash          TEXT,
    sync_flag         TEXT NOT NULL DEFAULT 'PENDING',
    changed_columns   TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    validation_errors TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    is_synced         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.stg_row_snapshot (
    dataset       TEXT NOT NULL,
    data_code     TEXT NOT NULL,
    source_sheet  TEXT NOT NULL,
    row_hash      TEXT NOT NULL,
    clean_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_batch_id UUID,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (dataset, data_code)
);

CREATE TABLE IF NOT EXISTS public.stg_schema_drift (
    drift_id      BIGSERIAL PRIMARY KEY,
    batch_id      UUID NOT NULL,
    dataset       TEXT NOT NULL,
    source_file   TEXT,
    source_sheet  TEXT,
    drift_type    TEXT NOT NULL,
    source_column TEXT,
    target_column TEXT,
    message       TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.stg_file_state (
    file_id       TEXT PRIMARY KEY,
    file_name     TEXT NOT NULL,
    dataset       TEXT NOT NULL,
    file_hash     TEXT,
    size_bytes    BIGINT,
    last_batch_id UUID,
    checked_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_stg_raw_orders_batch ON public.stg_raw_orders (batch_id, dataset);
CREATE INDEX IF NOT EXISTS idx_stg_raw_orders_flag ON public.stg_raw_orders (batch_id, sync_flag);
CREATE INDEX IF NOT EXISTS idx_stg_raw_orders_code ON public.stg_raw_orders (dataset, data_code);
CREATE INDEX IF NOT EXISTS idx_stg_drift_batch ON public.stg_schema_drift (batch_id);
