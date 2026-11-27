-- =============================================================================
-- 00_reset_business.sql - Wipe any legacy tables/data on Business DB
-- =============================================================================

DROP TABLE IF EXISTS
    public.luneva_16_orders,
    public.luneva_18_orders,
    public.etl_run_log,
    public.etl_delta_log,
    public.etl_rejects,
    public.etl_schema_drift,
    public.customers,
    public.products,
    public.orders,
    public.stg_customers,
    public.stg_products,
    public.stg_orders,
    public.etl_input_rows,
    public.etl_source_file,
    public.etl_source_snapshot,
    public.etl_column_mapping,
    public.etl_current_run
CASCADE;
