-- =============================================================================
-- 00_reset_business.sql - Wipe Business DB tables for a clean reset
-- =============================================================================

DROP TABLE IF EXISTS
    public.luneva_orders,
    public.luneva_16_orders,
    public.luneva_18_orders,
    public.etl_run_log,
    public.etl_rejects,
    public.etl_schema_drift
CASCADE;
