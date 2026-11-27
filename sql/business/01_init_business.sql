-- =============================================================================
-- 01_init_business.sql - Target Business tables (LUNEVA 16 & LUNEVA 18)
-- =============================================================================

CREATE TABLE IF NOT EXISTS public.luneva_16_orders (
    id             BIGSERIAL PRIMARY KEY,
    data_code      TEXT NOT NULL UNIQUE,
    order_at       TIMESTAMPTZ,
    customer_name  TEXT,
    phone_number   TEXT,
    address        TEXT,
    order_details  TEXT,
    notes          TEXT,
    ads_staff_name TEXT,
    product_name   TEXT,
    link           TEXT,
    capture_form   TEXT,
    source_file    TEXT NOT NULL,
    source_sheet   TEXT NOT NULL,
    row_hash       TEXT NOT NULL,
    row_version    INT NOT NULL DEFAULT 1,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.luneva_18_orders (
    id             BIGSERIAL PRIMARY KEY,
    data_code      TEXT NOT NULL UNIQUE,
    order_at       TIMESTAMPTZ,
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
    source_file    TEXT NOT NULL,
    source_sheet   TEXT NOT NULL,
    row_hash       TEXT NOT NULL,
    row_version    INT NOT NULL DEFAULT 1,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_luneva_16_order_at ON public.luneva_16_orders (order_at);
CREATE INDEX IF NOT EXISTS idx_luneva_16_phone ON public.luneva_16_orders (phone_number);
CREATE INDEX IF NOT EXISTS idx_luneva_16_product ON public.luneva_16_orders (product_name);
CREATE INDEX IF NOT EXISTS idx_luneva_16_sheet ON public.luneva_16_orders (source_sheet);

CREATE INDEX IF NOT EXISTS idx_luneva_18_order_at ON public.luneva_18_orders (order_at);
CREATE INDEX IF NOT EXISTS idx_luneva_18_phone ON public.luneva_18_orders (phone_number);
CREATE INDEX IF NOT EXISTS idx_luneva_18_product ON public.luneva_18_orders (product_name);
CREATE INDEX IF NOT EXISTS idx_luneva_18_sheet ON public.luneva_18_orders (source_sheet);
CREATE INDEX IF NOT EXISTS idx_luneva_18_class ON public.luneva_18_orders (classification);
