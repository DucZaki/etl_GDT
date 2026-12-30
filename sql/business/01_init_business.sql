-- =============================================================================
-- 01_init_business.sql - Target Business table (unified LUNEVA orders)
-- =============================================================================

CREATE OR REPLACE FUNCTION public.set_updated_at()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

CREATE TABLE IF NOT EXISTS public.luneva_orders (
    id             BIGSERIAL PRIMARY KEY,
    dataset        TEXT NOT NULL,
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
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

DROP TRIGGER IF EXISTS trg_luneva_orders_updated_at ON public.luneva_orders;
CREATE TRIGGER trg_luneva_orders_updated_at
    BEFORE UPDATE ON public.luneva_orders
    FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();

CREATE INDEX IF NOT EXISTS idx_luneva_orders_dataset ON public.luneva_orders (dataset);
CREATE INDEX IF NOT EXISTS idx_luneva_orders_order_at ON public.luneva_orders (order_at);
CREATE INDEX IF NOT EXISTS idx_luneva_orders_phone ON public.luneva_orders (phone_number);
CREATE INDEX IF NOT EXISTS idx_luneva_orders_product ON public.luneva_orders (product_name);
CREATE INDEX IF NOT EXISTS idx_luneva_orders_sheet ON public.luneva_orders (source_sheet);
CREATE INDEX IF NOT EXISTS idx_luneva_orders_class ON public.luneva_orders (classification);

ALTER TABLE public.luneva_orders ENABLE ROW LEVEL SECURITY;
