-- =============================================================================
-- 02_init_logging.sql - Business DB observability tables
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.etl_run_log (
    run_id          BIGSERIAL PRIMARY KEY,
    batch_id        TEXT NOT NULL UNIQUE,
    triggered_by    TEXT NOT NULL DEFAULT 'manual',
    status          TEXT NOT NULL DEFAULT 'running',
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at     TIMESTAMPTZ,
    luneva_16_total BIGINT NOT NULL DEFAULT 0,
    luneva_18_total BIGINT NOT NULL DEFAULT 0,
    rejects_count   BIGINT NOT NULL DEFAULT 0,
    error_message   TEXT
);

CREATE TABLE IF NOT EXISTS public.etl_rejects (
    reject_id    BIGSERIAL PRIMARY KEY,
    batch_id     TEXT NOT NULL,
    source_file  TEXT,
    source_sheet TEXT,
    source_row   INTEGER,
    data_code    TEXT,
    reason       TEXT NOT NULL DEFAULT 'missing_data_code',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.etl_schema_drift (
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

CREATE INDEX IF NOT EXISTS idx_etl_rejects_batch ON public.etl_rejects (batch_id);
CREATE INDEX IF NOT EXISTS idx_etl_biz_drift_batch ON public.etl_schema_drift (batch_id);
