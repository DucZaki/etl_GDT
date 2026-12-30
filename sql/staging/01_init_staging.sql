-- =============================================================================
-- 01_init_staging.sql - Separate Staging DB schema (initialized ONCE on first run)
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.stg_luneva_orders (
    stg_id         BIGSERIAL PRIMARY KEY,
    batch_id       TEXT NOT NULL,
    dataset        TEXT NOT NULL,
    source_file    TEXT NOT NULL,
    source_sheet   TEXT NOT NULL,
    source_row     INTEGER,
    data_code      TEXT NOT NULL UNIQUE,
    order_at       TIMESTAMP,
    customer_name  TEXT,
    phone_number   TEXT,
    address        TEXT,
    classification TEXT,
    order_details  TEXT,
    notes          TEXT,
    ads_staff_name TEXT,
    product_name   TEXT,
    link           TEXT,
    capture_form   TEXT,
    row_hash       TEXT NOT NULL,
    sync_flag      TEXT NOT NULL DEFAULT 'NEW',
    loaded_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.stg_schema_drift (
    drift_id      BIGSERIAL PRIMARY KEY,
    batch_id      TEXT NOT NULL,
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
    checked_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_stg_orders_flag ON public.stg_luneva_orders (sync_flag);
CREATE INDEX IF NOT EXISTS idx_stg_orders_dataset ON public.stg_luneva_orders (dataset);
CREATE INDEX IF NOT EXISTS idx_stg_orders_watermark ON public.stg_luneva_orders (dataset, source_sheet, source_row DESC);
CREATE INDEX IF NOT EXISTS idx_stg_drift_batch ON public.stg_schema_drift (batch_id);

ALTER TABLE public.stg_luneva_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.stg_schema_drift ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.stg_file_state ENABLE ROW LEVEL SECURITY;
