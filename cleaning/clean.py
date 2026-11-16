#!/usr/bin/env python3
"""Full-reload cleaning: legacy stg_* -> target tables.

The incremental workflow uses cleaning/incremental.py.  This file remains the
fallback for a full reload (OTF/Drive pipeline -> three fixed stg_* tables).
It shares all cleaning rules with the incremental path via transform.py.
"""
from __future__ import annotations

import math
import os
import warnings
from pathlib import Path

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values

from transform import clean_customers, clean_orders, clean_products

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
if ENV_PATH.exists():
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())

conn = psycopg2.connect(
    host=os.environ["SUPABASE_HOST"],
    port=os.environ.get("SUPABASE_PORT", "5432"),
    dbname=os.environ.get("SUPABASE_DB", "postgres"),
    user=os.environ["SUPABASE_USER"],
    password=os.environ["SUPABASE_PASSWORD"],
    sslmode=os.environ.get("SUPABASE_SSLMODE", "require"),
)
conn.autocommit = False
cur = conn.cursor()


def read_table(name: str) -> pd.DataFrame:
    cur.execute(f"select * from public.{name}")
    cols = [d[0] for d in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=cols)


def py_value(value):
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.date() if pd.notna(value) else None
    return value


def df_to_rows(df: pd.DataFrame):
    return [tuple(py_value(value) for value in row) for row in df.itertuples(index=False, name=None)]


stg_customers = read_table("stg_customers")
stg_products = read_table("stg_products")
stg_orders = read_table("stg_orders")

customers_src = pd.DataFrame(
    {
        "customer_id": stg_customers["customerid"],
        "full_name": stg_customers["fullname"],
        "email": stg_customers["email"],
        "phone": stg_customers["phone"],
        "city": stg_customers["city"],
        "country": stg_customers["country"],
        "signup_date": stg_customers["signupdate"],
        "status": stg_customers["status"],
        "gender": stg_customers["gender"],
        "_loaded_at": stg_customers["_loaded_at"],
    }
)
products_src = pd.DataFrame(
    {
        "product_id": stg_products["productid"],
        "product_name": stg_products["productname"],
        "category": stg_products["category"],
        "unit_price": stg_products["unitprice"],
        "currency": stg_products["currency"],
        "stock": stg_products["stock"],
        "updated_at": stg_products["updatedat"],
        "_loaded_at": stg_products["_loaded_at"],
    }
)
orders_src = pd.DataFrame(
    {
        "order_id": stg_orders["orderid"],
        "customer_id": stg_orders["customerid"],
        "product_id": stg_orders["productid"],
        "quantity": stg_orders["quantity"],
        "unit_price": stg_orders["unitprice"],
        "order_date": stg_orders["orderdate"],
        "status": stg_orders["status"],
        "payment_method": stg_orders["paymentmethod"],
        "shipping_city": stg_orders["shippingcity"],
        "_loaded_at": stg_orders["_loaded_at"],
    }
)

customers_df = clean_customers(customers_src)
products_df = clean_products(products_src)
orders_df = clean_orders(orders_src, customers_df, products_df)


def upsert(df: pd.DataFrame, table: str, id_col: str, generated: set[str] | None = None) -> None:
    generated = generated or set()
    columns = [c for c in df.columns if c not in generated]
    if not columns:
        return
    update_cols = [c for c in columns if c != id_col]
    assignments = ", ".join(f"{c} = excluded.{c}" for c in update_cols)
    if assignments:
        assignments += ", loaded_at = now(), deleted_at = null"
    else:
        assignments = "loaded_at = now(), deleted_at = null"
    sql = (
        f"insert into public.{table} ({', '.join(columns)}) values %s "
        f"on conflict ({id_col}) do update set {assignments}"
    )
    execute_values(cur, sql, df_to_rows(df), page_size=500)


upsert(customers_df, "customers", "customer_id")
upsert(products_df, "products", "product_id")
upsert(orders_df, "orders", "order_id", generated={"line_total"})


def soft_delete_missing(df: pd.DataFrame, table: str, id_col: str) -> int:
    """Full reload: rows no longer in the source are marked deleted, not left active."""
    ids = [str(value) for value in df[id_col].dropna().tolist()]
    cur.execute(
        f"update public.{table} set deleted_at = now() "
        f"where deleted_at is null and not ({id_col} = any(%s))",
        (ids,),
    )
    return cur.rowcount


deleted_orders = soft_delete_missing(orders_df, "orders", "order_id")
deleted_products = soft_delete_missing(products_df, "products", "product_id")
deleted_customers = soft_delete_missing(customers_df, "customers", "customer_id")

cur.execute(
    """
    create or replace view public.v_orders_clean as
    select * from public.orders
    where deleted_at is null
      and is_customer_valid and is_product_valid
      and is_quantity_valid and not is_future_date
    """
)
cur.execute(
    """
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
        from public.orders where deleted_at is null and price_mismatch
    """
)

conn.commit()
print(
    f"customers={len(customers_df)} products={len(products_df)} orders={len(orders_df)} "
    f"soft_deleted={deleted_customers + deleted_products + deleted_orders}"
)
cur.close()
conn.close()
