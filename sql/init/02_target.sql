-- ============================================================================
-- 02_target.sql - clean target tables (idempotent, works on a fresh database)
-- ============================================================================
create table if not exists public.customers (
  customer_id   text primary key,
  full_name     text,
  email         text,
  is_email_valid boolean not null default false,
  phone         text,
  city          text,
  country       text,
  signup_date   date,
  status        text,
  gender        text,
  loaded_at     timestamptz not null default now(),
  deleted_at    timestamptz
);

create table if not exists public.products (
  product_id   text primary key,
  product_name text,
  category     text,
  unit_price   numeric,
  currency     text,
  stock        integer,
  updated_at   date,
  loaded_at    timestamptz not null default now(),
  deleted_at   timestamptz
);

create table if not exists public.orders (
  order_id          text primary key,
  customer_id       text,
  product_id        text,
  quantity          integer,
  unit_price        numeric,
  line_total        numeric generated always as ((quantity)::numeric * unit_price) stored,
  order_date        date,
  status            text,
  payment_method    text,
  shipping_city     text,
  is_customer_valid boolean not null default false,
  is_product_valid  boolean not null default false,
  is_quantity_valid boolean not null default false,
  is_future_date    boolean not null default false,
  price_mismatch    boolean not null default false,
  loaded_at         timestamptz not null default now(),
  deleted_at        timestamptz
);

-- Existing installations may predate soft delete / source columns.
alter table public.customers add column if not exists deleted_at timestamptz;
alter table public.products  add column if not exists deleted_at timestamptz;
alter table public.orders    add column if not exists deleted_at timestamptz;

-- Avoid char(n) truncation when the source starts returning longer values.
do $$
begin
  if exists (select 1 from information_schema.columns
              where table_schema = 'public' and table_name = 'customers'
                and column_name = 'country' and data_type <> 'text') then
    alter table public.customers alter column country type text;
  end if;
  if exists (select 1 from information_schema.columns
              where table_schema = 'public' and table_name = 'products'
                and column_name = 'currency' and data_type <> 'text') then
    alter table public.products alter column currency type text;
  end if;
end $$;

create index if not exists idx_customers_deleted_at on public.customers(deleted_at);
create index if not exists idx_products_deleted_at  on public.products(deleted_at);
create index if not exists idx_orders_deleted_at    on public.orders(deleted_at);

alter table public.customers enable row level security;
alter table public.products enable row level security;
alter table public.orders enable row level security;
