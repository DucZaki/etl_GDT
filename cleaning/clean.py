#!/usr/bin/env python3
"""Business rules for the original three datasets."""
import math
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from uuid import UUID

import pandas as pd
from psycopg2 import sql
from psycopg2.extras import execute_values


# ---------- helpers ----------
def safe_date(txt):
    if txt is None:
        return None
    s = str(txt).strip()
    if s == "":
        return None
    # try several formats
    import datetime
    fmts = ["%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y"]
    # handle trailing time: take first 10 chars for ISO-like
    for fmt in fmts:
        for cand in (s, s[:10]):
            try:
                return datetime.datetime.strptime(cand, fmt).date()
            except ValueError:
                continue
    return None

def parse_price(txt):
    if txt is None:
        return None
    s = str(txt).strip()
    if s == "":
        return None
    s = s.replace("$", "").replace("EUR", "").replace("eur", "").replace("₫", "").replace("đ", "").replace(" ", "")
    # both , and . : , thousands, . decimal
    if re.match(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$", s):
        s = s.replace(",", "")
    elif re.match(r"^-?\d+,\d+$", s) and not re.match(r"^-?\d{1,3}(,\d{3})+$", s):
        s = s.replace(",", ".")
    elif re.match(r"^-?\d{1,3}(\.\d{3})+$", s):
        s = s.replace(".", "")
    try:
        n = float(s)
    except ValueError:
        return None
    if not math.isfinite(n) or n <= 0:
        return None
    return round(n, 2)

def parse_int(txt):
    if txt is None:
        return None
    s = str(txt).strip().replace(",", ".")
    if not re.match(r"^-?\d+(\.0+)?$", s):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None

CITY_MAP = {
    "hcm": "Ho Chi Minh", "hcm city": "Ho Chi Minh", "tp hcm": "Ho Chi Minh",
    "tphcm": "Ho Chi Minh", "ho chi minh": "Ho Chi Minh", "ho chi minh city": "Ho Chi Minh",
    "sai gon": "Ho Chi Minh", "saigon": "Ho Chi Minh", "sg": "Ho Chi Minh",
    "tp ho chi minh": "Ho Chi Minh",
    "ha noi": "Ha Noi", "hanoi": "Ha Noi", "hn": "Ha Noi", "ha noi city": "Ha Noi",
    "thu do ha noi": "Ha Noi",
    "da nang": "Da Nang", "danang": "Da Nang", "dn": "Da Nang", "đà nẵng": "Da Nang",
    "da nang city": "Da Nang",
    "hai phong": "Hai Phong", "haiphong": "Hai Phong", "hp": "Hai Phong", "hải phòng": "Hai Phong",
    "can tho": "Can Tho", "cantho": "Can Tho", "ct": "Can Tho", "cần thơ": "Can Tho",
}

def norm_city(txt):
    if txt is None:
        return None
    s = re.sub(r"\s+", " ", str(txt).strip().lower().replace(".", ""))
    if s == "":
        return None
    if s in CITY_MAP:
        return CITY_MAP[s]
    return s.title()

def norm_country(txt):
    if txt is None:
        return None
    s = str(txt).strip().lower()
    if s in ("vn", "vietnam", "viet nam", "viet-nam"):
        return "VN"
    if s in ("", "n/a", "na", "none", "null"):
        return None
    return s[:2].upper()

def norm_status(s):
    s = (s or "").strip().lower()
    if s in ("", "null"):
        return "unknown"
    mapping = {
        "done": "completed", "complete": "completed", "completed": "completed",
        "đã giao": "completed", "da giao": "completed", "hoàn thành": "completed",
        "hoan thanh": "completed",
        "shipped": "shipped", "shipping": "shipped", "đang giao": "shipped", "dang giao": "shipped",
        "pending": "pending", "chờ xử lý": "pending", "cho xu ly": "pending",
        "cancelled": "cancelled", "canceled": "cancelled", "đã hủy": "cancelled", "da huy": "cancelled",
    }
    return mapping.get(s, s)

def norm_payment(s):
    s = (s or "").strip().lower()
    mapping = {
        "cod": "COD", "cash on delivery": "COD",
        "credit_card": "Credit Card", "credit card": "Credit Card", "card": "Credit Card",
        "ck": "Bank Transfer", "bank transfer": "Bank Transfer", "bank_transfer": "Bank Transfer",
        "chuyển khoản": "Bank Transfer", "chuyen khoan": "Bank Transfer",
        "momo": "Momo",
    }
    if s in ("", "null"):
        return "unknown"
    return mapping.get(s, s)

def norm_gender(s):
    s = (s or "").strip().lower()
    if s in ("nam", "male", "m", "1"):
        return "male"
    if s in ("nữ", "nu", "female", "f", "0"):
        return "female"
    return None

def norm_category(s):
    s = (s or "").strip().lower()
    if s in ("electronics", "electronic", "điện tử", "dien tu"):
        return "electronics"
    if s in ("phụ kiện", "phu kien", "linh kiện", "linh kien", "accessories", "accessory"):
        return "accessories"
    return s if s not in ("", "null") else None

def norm_currency(s):
    s = (s or "").strip().lower()
    if s in ("", "vnd", "đ", "₫", "vnđ"):
        return "VND"
    if s in ("usd", "$"):
        return "USD"
    if len(s) == 3 and s.isalpha():
        return s.upper()
    return None

def prepare_business(stg_customers, stg_products, stg_orders, existing_customers, existing_products):
    # ---------- customers ----------
    src = pd.DataFrame({
        "customer_id": stg_customers["customerid"].fillna("").astype(str).str.strip().str.upper(),
        "full_name": stg_customers["fullname"],
        "email": stg_customers["email"].fillna("").astype(str).str.strip().str.lower(),
        "phone": stg_customers["phone"].fillna("").astype(str).str.strip(),
        "city": stg_customers["city"],
        "country": stg_customers["country"],
        "signupdate": stg_customers["signupdate"],
        "status": stg_customers["status"],
        "gender": stg_customers["gender"],
        "_loaded_at": stg_customers["_loaded_at"],
        "_present": stg_customers["_present"],
    })
    src = src[src["customer_id"].notna() & (src["customer_id"] != "") & (src["customer_id"] != "NAN")]
    # dedupe
    # prefer non-null safe_date then latest loaded_at
    src["_missing_date"] = src["signupdate"].apply(lambda value: safe_date(value) is None)
    src = src.sort_values(["_missing_date", "_loaded_at"], ascending=[True, False])
    src = src.drop_duplicates("customer_id").copy()

    src["full_name"] = src["full_name"].apply(lambda x: re.sub(r"\s+", " ", re.sub(r"[^A-Za-zÀ-ỹ0-9 .'-]", "", str(x) if x is not None else "")).strip() or None)
    src["full_name"] = src["full_name"].astype("string").str.title()
    valid_email = src["email"].astype("string").str.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", na=False)
    src["email"] = src["email"].where(valid_email)
    src["is_email_valid"] = valid_email
    def _phone(p):
        d = re.sub(r"[^0-9]", "", str(p or ""))
        if re.match(r"^84[0-9]{9}$", d):
            return "0" + d[2:]
        if len(d) in (10, 11):
            return d
        return None
    src["phone"] = src["phone"].apply(_phone)
    src["city"] = src["city"].apply(norm_city)
    src["country"] = src["country"].apply(norm_country)
    src["signup_date"] = src["signupdate"].apply(safe_date)
    src["status"] = src["status"].apply(lambda x: "unknown" if x is None or str(x).strip().lower() in ("", "null") else str(x).strip().lower())
    src["gender"] = src["gender"].apply(norm_gender)

    customers_df = src[["customer_id", "full_name", "email", "is_email_valid", "phone", "city", "country", "signup_date", "status", "gender", "_present"]].copy()

    # ---------- products ----------
    psrc = pd.DataFrame({
        "product_id": stg_products["productid"].fillna("").astype(str).str.strip().str.upper(),
        "product_name": stg_products["productname"],
        "category": stg_products["category"],
        "unit_price": stg_products["unitprice"],
        "currency": stg_products["currency"],
        "stock": stg_products["stock"],
        "updated_at": stg_products["updatedat"],
        "_loaded_at": stg_products["_loaded_at"],
        "_present": stg_products["_present"],
    })
    psrc = psrc[psrc["product_id"].notna() & (psrc["product_id"] != "") & (psrc["product_id"] != "NAN")]

    psrc["_missing_price"] = psrc["unit_price"].apply(lambda value: parse_price(value) is None)
    psrc["_updated"] = psrc["updated_at"].apply(safe_date)
    psrc = psrc.sort_values(["_missing_price", "_updated", "_loaded_at"], ascending=[True, False, False])
    psrc = psrc.drop_duplicates("product_id").copy()

    psrc["product_name"] = psrc["product_name"].apply(lambda x: re.sub(r"\s+", " ", str(x) if x is not None else "").strip() or None)
    psrc["product_name"] = psrc["product_name"].astype("string").str.title()
    psrc["category"] = psrc["category"].apply(norm_category)
    psrc["unit_price"] = psrc["unit_price"].apply(parse_price)
    psrc["currency"] = psrc["currency"].apply(norm_currency)
    def _stock(s):
        v = parse_int(s)
        if v is None:
            return None
        return max(v, 0)
    psrc["stock"] = psrc["stock"].apply(_stock)
    psrc["updated_at"] = psrc["updated_at"].apply(safe_date)

    products_df = psrc[["product_id", "product_name", "category", "unit_price", "currency", "stock", "updated_at", "_present"]].copy()

    # ---------- orders ----------
    osrc = pd.DataFrame({
        "order_id": stg_orders["orderid"].fillna("").astype(str).str.strip().str.upper(),
        "customer_id": stg_orders["customerid"].fillna("").astype(str).str.strip().str.upper(),
        "product_id": stg_orders["productid"].fillna("").astype(str).str.strip().str.upper(),
        "qty_raw": stg_orders["quantity"],
        "unit_price": stg_orders["unitprice"],
        "order_date_raw": stg_orders["orderdate"],
        "status": stg_orders["status"],
        "payment_method": stg_orders["paymentmethod"],
        "shipping_city": stg_orders["shippingcity"],
        "_loaded_at": stg_orders["_loaded_at"],
        "_present": stg_orders["_present"],
    })
    osrc = osrc[osrc["order_id"].notna() & (osrc["order_id"] != "") & (osrc["order_id"] != "NAN")]

    # dedupe by order_id, keep latest loaded_at
    osrc = osrc.sort_values("_loaded_at", ascending=False).drop_duplicates("order_id", keep="first").copy()

    osrc["customer_id"] = osrc["customer_id"].apply(lambda x: x if x not in ("", "NAN") else None)
    osrc["product_id"] = osrc["product_id"].apply(lambda x: x if x not in ("", "NAN") else None)
    osrc["quantity"] = osrc["qty_raw"].apply(parse_int)
    osrc["unit_price"] = osrc["unit_price"].apply(parse_price)
    osrc["order_date"] = osrc["order_date_raw"].apply(safe_date)
    osrc["status"] = osrc["status"].apply(norm_status)
    osrc["payment_method"] = osrc["payment_method"].apply(norm_payment)
    osrc["shipping_city"] = osrc["shipping_city"].apply(norm_city)

    # validity flags
    customer_ids = set(customers_df["customer_id"]).union(existing_customers)
    product_price = dict(existing_products)
    for product in products_df.to_dict("records"):
        key = product["product_id"]
        if "unitprice" in product["_present"] or key not in product_price:
            price = product["unit_price"]
            product_price[key] = float(price) if pd.notna(price) else None
    product_ids = set(product_price)

    osrc["is_customer_valid"] = osrc["customer_id"].isin(customer_ids)
    osrc["is_product_valid"] = osrc["product_id"].isin(product_ids)
    osrc["is_quantity_valid"] = osrc["quantity"].gt(0).fillna(False)
    osrc["is_future_date"] = osrc["order_date"].apply(lambda value: pd.notna(value) and value > date.today())
    reference_price = osrc["product_id"].map(product_price)
    osrc["price_mismatch"] = reference_price.notna() & osrc["unit_price"].notna() & osrc["unit_price"].ne(reference_price)

    # nullify orphan ids for FK
    osrc["customer_id"] = osrc.apply(lambda r: r["customer_id"] if r["is_customer_valid"] else None, axis=1)
    osrc["product_id"] = osrc.apply(lambda r: r["product_id"] if r["is_product_valid"] else None, axis=1)

    orders_df = osrc[["order_id", "customer_id", "product_id", "quantity", "unit_price", "order_date",
                      "status", "payment_method", "shipping_city",
                      "is_customer_valid", "is_product_valid", "is_quantity_valid", "is_future_date", "price_mismatch", "_present"]].copy()
    return customers_df, products_df, orders_df


BUSINESS_FIELDS = {
    "customers": {
        "customer_id": ("customerid",), "full_name": ("fullname",),
        "email": ("email",), "is_email_valid": ("email",), "phone": ("phone",),
        "city": ("city",), "country": ("country",), "signup_date": ("signupdate",),
        "status": ("status",), "gender": ("gender",),
    },
    "products": {
        "product_id": ("productid",), "product_name": ("productname",),
        "category": ("category",), "unit_price": ("unitprice",), "currency": ("currency",),
        "stock": ("stock",), "updated_at": ("updatedat",),
    },
    "orders": {
        "order_id": ("orderid",), "customer_id": ("customerid",), "product_id": ("productid",),
        "quantity": ("quantity",), "unit_price": ("unitprice",), "order_date": ("orderdate",),
        "status": ("status",), "payment_method": ("paymentmethod",), "shipping_city": ("shippingcity",),
        "is_customer_valid": ("customerid",), "is_product_valid": ("productid",),
        "is_quantity_valid": ("quantity",), "is_future_date": ("orderdate",),
        "price_mismatch": ("productid", "unitprice"),
    },
}


def upsert(cursor, table, key, fields, rows, touch_loaded_at=False, changes=None):
    """Preserve absent columns and report changes when the caller holds a write lock."""
    groups = defaultdict(list)
    for row in rows:
        present = row["_present"]
        columns = tuple(field for field, sources in fields.items() if all(src in present for src in sources))
        groups[columns].append(tuple(None if pd.isna(row[field]) else row[field] for field in columns))

    candidates = written = inserted = 0
    target = sql.Identifier(table)
    key_column = sql.Identifier(key)
    returning = key_column if changes is not None else sql.SQL("1")
    for columns, values in groups.items():
        candidates += len(values)
        if changes is not None:
            key_index = columns.index(key)
            cursor.execute(
                sql.SQL("select {} from public.{} where {} = any(%s)").format(key_column, target, key_column),
                ([row[key_index] for row in values],),
            )
            existing = {row[0] for row in cursor}
        active = [sql.Identifier(col) for col in columns if col != key]
        assignments = [sql.SQL("{0} = excluded.{0}").format(col) for col in active]
        conditions = []
        if active:
            conditions.append(sql.SQL("({}) is distinct from ({})").format(
                sql.SQL(", ").join(sql.SQL("target.{}").format(col) for col in active),
                sql.SQL(", ").join(sql.SQL("excluded.{}").format(col) for col in active),
            ))
        if touch_loaded_at:
            assignments.extend((sql.SQL("loaded_at = now()"), sql.SQL("deleted_at = null")))
            conditions.append(sql.SQL("target.deleted_at is not null"))
        if conditions:
            update = sql.SQL("update set {} where {}").format(
                sql.SQL(", ").join(assignments), sql.SQL(" or ").join(conditions),
            )
        else:
            update = sql.SQL("nothing")
        statement = sql.SQL(
            "insert into public.{} as target ({}) values %s on conflict ({}) do {} returning {}"
        ).format(target, sql.SQL(", ").join(map(sql.Identifier, columns)), key_column, update, returning)
        written_rows = execute_values(cursor, statement, values, fetch=True)
        written += len(written_rows)
        if changes is not None:
            inserted += sum(written_key not in existing for written_key, in written_rows)

    if changes is not None:
        changes[table] = (inserted, written - inserted, candidates - written)
    return written


def write_business(cursor, stg_customers, stg_products, stg_orders, changes=None):
    customer_refs = {str(row).strip().upper() for row in stg_orders["customerid"].dropna()}
    product_refs = {str(row).strip().upper() for row in stg_orders["productid"].dropna()}
    cursor.execute("select customer_id from public.customers where deleted_at is null and customer_id = any(%s)",
                   (list(customer_refs),))
    existing_customers = {row[0] for row in cursor}
    cursor.execute("select product_id, unit_price from public.products where deleted_at is null and product_id = any(%s)",
                   (list(product_refs),))
    existing_products = {key: float(price) if price is not None else None for key, price in cursor}

    frames = prepare_business(stg_customers, stg_products, stg_orders, existing_customers, existing_products)
    return {
        table: upsert(cursor, table, next(iter(fields)), fields, frame.to_dict("records"),
                      touch_loaded_at=True, changes=changes)
        for (table, fields), frame in zip(BUSINESS_FIELDS.items(), frames)
    }


def create_views(cursor):
    cursor.execute("""
    create or replace view public.v_orders_clean as
    select * from public.orders
    where deleted_at is null
      and is_customer_valid and is_product_valid and is_quantity_valid and not is_future_date;
    """)
    cursor.execute("""
    create or replace view public.v_data_quality as
      select 'customers_total' as metric, count(*)::bigint as value from public.customers where deleted_at is null
      union all select 'customers_invalid_email', count(*) from public.customers where deleted_at is null and not is_email_valid
      union all select 'customers_missing_phone', count(*) from public.customers where deleted_at is null and phone is null
      union all select 'customers_missing_signup', count(*) from public.customers where deleted_at is null and signup_date is null
      union all select 'products_total', count(*) from public.products where deleted_at is null
      union all select 'products_missing_price', count(*) from public.products where deleted_at is null and unit_price is null
      union all select 'orders_total', count(*) from public.orders where deleted_at is null
      union all select 'orders_orphan_customer', count(*) from public.orders where deleted_at is null and not is_customer_valid
      union all select 'orders_orphan_product', count(*) from public.orders where deleted_at is null and not is_product_valid
      union all select 'orders_bad_quantity', count(*) from public.orders where deleted_at is null and not is_quantity_valid
      union all select 'orders_future_date', count(*) from public.orders where deleted_at is null and is_future_date
      union all select 'orders_price_mismatch', count(*) from public.orders where deleted_at is null and price_mismatch;
    """)


if __name__ == "__main__":
    import argparse

    from sync import connection_settings

    import psycopg2

    parser = argparse.ArgumentParser(description="Publish validated staging rows to the business tables.")
    parser.add_argument("--workflow-id", type=UUID)
    args = parser.parse_args()
    changes = {} if args.workflow_id else None
    with psycopg2.connect(**connection_settings()) as connection, connection.cursor() as cursor:
        run_id = load_started_at = None
        if changes is not None:
            cursor.execute("""
                select run_id, started_at from public.etl_run_log
                where workflow_id = %s and status = 'running'
                for update
            """, (str(args.workflow_id),))
            pending = cursor.fetchone()
            if pending is None:
                raise SystemExit("No pending Hop batch. Start the workflow at Init staging schema.")
            run_id, load_started_at = pending

        frames = []
        missing = []
        for table in BUSINESS_FIELDS:
            source = sql.SQL("select * from public.{}").format(sql.Identifier("stg_" + table))
            if load_started_at is None:
                cursor.execute(source)
            else:
                cursor.execute(source + sql.SQL(" where _loaded_at >= %s"), (load_started_at,))
            frame = pd.DataFrame(cursor.fetchall(), columns=[column.name for column in cursor.description], dtype=object)
            if load_started_at is not None and frame.empty:
                missing.append(table)
            frame["_present"] = [set(frame.columns) - {"_loaded_at"} for _ in range(len(frame))]
            frames.append(frame)
        if missing:
            raise SystemExit(f"No fresh staging rows for sheet(s): {', '.join(missing)}. Check the Drive workbook and Excel Input.")

        cursor.execute("select pg_advisory_xact_lock(71645000)")
        business_schema = Path(__file__).resolve().parents[1] / "sql/init/02_target.sql"
        cursor.execute(business_schema.read_text(encoding="utf-8"))
        if changes is not None:
            # Keep existing-key checks and upserts in sync with other writers.
            cursor.execute("lock table public.customers, public.products, public.orders in share row exclusive mode")
        counts = write_business(cursor, *frames, changes=changes)
        create_views(cursor)
        if changes is not None:
            inserted, updated, unchanged = map(sum, zip(*changes.values()))
            cursor.execute("""
                update public.etl_run_log
                   set rows_read = %s, rows_written = %s,
                       rows_inserted = %s, rows_updated = %s, rows_unchanged = %s
                 where run_id = %s
            """, (sum(len(frame) for frame in frames), inserted + updated, inserted, updated, unchanged, run_id))

    if changes is not None:
        for table, (inserted, updated, unchanged) in changes.items():
            print(f"{table}: inserted={inserted} updated={updated} unchanged={unchanged}")
    else:
        print(" ".join(f"{table}={count}" for table, count in counts.items()))
