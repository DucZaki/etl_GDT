-- =============================================================================
-- 02_init_logging.sql - Business DB observability tables
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.etl_run_log (
    run_id         BIGSERIAL PRIMARY KEY,
    batch_id       UUID NOT NULL UNIQUE,
    triggered_by   TEXT NOT NULL DEFAULT 'manual',
    status         TEXT NOT NULL DEFAULT 'running',
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    rows_extracted BIGINT NOT NULL DEFAULT 0,
    rows_new       BIGINT NOT NULL DEFAULT 0,
    rows_updated   BIGINT NOT NULL DEFAULT 0,
    rows_unchanged BIGINT NOT NULL DEFAULT 0,
    rows_invalid   BIGINT NOT NULL DEFAULT 0,
    rows_loaded    BIGINT NOT NULL DEFAULT 0,
    schema_changes BIGINT NOT NULL DEFAULT 0,
    error_message  TEXT,
    details        JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS public.etl_delta_log (
    delta_id        BIGSERIAL PRIMARY KEY,
    batch_id        UUID NOT NULL,
    dataset         TEXT NOT NULL,
    data_code       TEXT NOT NULL,
    action          TEXT NOT NULL,
    changed_columns TEXT[] NOT NULL DEFAULT ARRAY[]::TEXT[],
    row_hash        TEXT,
    applied         BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    applied_at      TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS public.etl_rejects (
    reject_id   BIGSERIAL PRIMARY KEY,
    batch_id    UUID NOT NULL,
    dataset     TEXT NOT NULL,
    source_file TEXT,
    source_sheet TEXT,
    source_row  INT,
    data_code   TEXT,
    reasons     TEXT[] NOT NULL,
    raw_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.etl_schema_drift (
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

CREATE INDEX IF NOT EXISTS idx_etl_delta_batch ON public.etl_delta_log (batch_id);
CREATE INDEX IF NOT EXISTS idx_etl_rejects_batch ON public.etl_rejects (batch_id);
CREATE INDEX IF NOT EXISTS idx_etl_biz_drift_batch ON public.etl_schema_drift (batch_id);
