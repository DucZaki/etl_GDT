-- ============================================================================
-- 06_security.sql  --  RLS, policies, indexes, FK constraints (run after clean)
-- Idempotent: safe to run many times.
-- ============================================================================

-- --- enable RLS on every public table --------------------------------------
alter table public.customers        enable row level security;
alter table public.products         enable row level security;
alter table public.orders           enable row level security;
alter table public.stg_customers    enable row level security;
alter table public.stg_products     enable row level security;
alter table public.stg_orders       enable row level security;
alter table public.etl_run_log      enable row level security;
alter table public.etl_rejects      enable row level security;
alter table if exists public.etl_input_rows   enable row level security;
alter table if exists public.etl_source_file  enable row level security;
alter table if exists public.etl_source_snapshot enable row level security;
alter table if exists public.etl_delta_log    enable row level security;
alter table if exists public.etl_schema_drift enable row level security;
alter table if exists public.etl_column_mapping enable row level security;
alter table if exists public.etl_current_run  enable row level security;

-- --- indexes on FK columns -------------------------------------------------
create index if not exists idx_orders_customer_id on public.orders(customer_id);
create index if not exists idx_orders_product_id  on public.orders(product_id);
create index if not exists idx_orders_deleted_at  on public.orders(deleted_at);

-- --- policies: anon read, authenticated CRUD on prod tables -----------------
do $$
begin
  -- Supabase provides these roles. A local PostgreSQL instance may omit them.
  if exists (select 1 from pg_roles where rolname = 'anon') then
    if not exists (select 1 from pg_policies where schemaname='public' and tablename='customers' and policyname='customers_anon_read') then
      create policy customers_anon_read on public.customers for select to anon using (true);
    end if;
    if not exists (select 1 from pg_policies where schemaname='public' and tablename='products' and policyname='products_anon_read') then
      create policy products_anon_read on public.products for select to anon using (true);
    end if;
    if not exists (select 1 from pg_policies where schemaname='public' and tablename='orders' and policyname='orders_anon_read') then
      create policy orders_anon_read on public.orders for select to anon using (true);
    end if;
  end if;

  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    if not exists (select 1 from pg_policies where schemaname='public' and tablename='customers' and policyname='customers_auth_all') then
      create policy customers_auth_all on public.customers for all to authenticated using (true) with check (true);
    end if;

    -- products
    if not exists (select 1 from pg_policies where schemaname='public' and tablename='products' and policyname='products_auth_all') then
      create policy products_auth_all on public.products for all to authenticated using (true) with check (true);
    end if;

    -- orders
    if not exists (select 1 from pg_policies where schemaname='public' and tablename='orders' and policyname='orders_auth_all') then
      create policy orders_auth_all on public.orders for all to authenticated using (true) with check (true);
    end if;

    -- etl_run_log: authenticated read only
    if not exists (select 1 from pg_policies where schemaname='public' and tablename='etl_run_log' and policyname='etl_run_log_auth_read') then
      create policy etl_run_log_auth_read on public.etl_run_log for select to authenticated using (true);
    end if;

    -- etl_rejects: authenticated read only
    if not exists (select 1 from pg_policies where schemaname='public' and tablename='etl_rejects' and policyname='etl_rejects_auth_read') then
      create policy etl_rejects_auth_read on public.etl_rejects for select to authenticated using (true);
    end if;
  end if;
end $$;

-- --- FK constraints (nullable, on delete set null) -------------------------
do $$
begin
  if not exists (select 1 from pg_constraint where conrelid = 'public.orders'::regclass and conname = 'fk_orders_customer') then
    alter table public.orders
      add constraint fk_orders_customer
      foreign key (customer_id) references public.customers(customer_id)
      on delete set null;
  end if;
  if not exists (select 1 from pg_constraint where conrelid = 'public.orders'::regclass and conname = 'fk_orders_product') then
    alter table public.orders
      add constraint fk_orders_product
      foreign key (product_id) references public.products(product_id)
      on delete set null;
  end if;
end $$;

-- --- clean views (soft-deleted rows are hidden) -----------------------------
create or replace view public.v_orders_clean as
select *
  from public.orders
 where deleted_at is null
   and is_customer_valid
   and is_product_valid
   and is_quantity_valid
   and not is_future_date;

create or replace view public.v_data_quality as
  select 'customers_total' as metric, count(*)::bigint as value
    from public.customers where deleted_at is null
  union all select 'customers_invalid_email', count(*)
    from public.customers where deleted_at is null and not is_email_valid
  union all select 'customers_missing_phone', count(*)
    from public.customers where deleted_at is null and phone is null
  union all select 'customers_missing_signup', count(*)
    from public.customers where deleted_at is null and signup_date is null
  union all select 'products_total', count(*)
    from public.products where deleted_at is null
  union all select 'products_missing_price', count(*)
    from public.products where deleted_at is null and unit_price is null
  union all select 'orders_total', count(*)
    from public.orders where deleted_at is null
  union all select 'orders_orphan_customer', count(*)
    from public.orders where deleted_at is null and not is_customer_valid
  union all select 'orders_orphan_product', count(*)
    from public.orders where deleted_at is null and not is_product_valid
  union all select 'orders_bad_quantity', count(*)
    from public.orders where deleted_at is null and not is_quantity_valid
  union all select 'orders_future_date', count(*)
    from public.orders where deleted_at is null and is_future_date
  union all select 'orders_price_mismatch', count(*)
    from public.orders where deleted_at is null and price_mismatch;
