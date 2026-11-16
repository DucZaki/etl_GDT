#!/usr/bin/env python3
"""Pure dataframe cleaning rules shared by full and incremental loads.

Input frames use target column names.  Extra columns (new source columns) are
carried through untouched apart from trimming.
"""
from __future__ import annotations

import datetime
import math
import re
from datetime import date
from typing import Iterable

import pandas as pd

CUSTOMER_CORE = [
    "customer_id",
    "full_name",
    "email",
    "is_email_valid",
    "phone",
    "city",
    "country",
    "signup_date",
    "status",
    "gender",
]
PRODUCT_CORE = [
    "product_id",
    "product_name",
    "category",
    "unit_price",
    "currency",
    "stock",
    "updated_at",
]
ORDER_CORE = [
    "order_id",
    "customer_id",
    "product_id",
    "quantity",
    "unit_price",
    "order_date",
    "status",
    "payment_method",
    "shipping_city",
    "is_customer_valid",
    "is_product_valid",
    "is_quantity_valid",
    "is_future_date",
    "price_mismatch",
]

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


def is_blank(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return str(value).strip() == ""


def safe_date(txt):
    if is_blank(txt):
        return None
    if isinstance(txt, datetime.datetime):
        return txt.date()
    if isinstance(txt, date):
        return txt
    s = str(txt).strip()
    formats = ["%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y"]
    for fmt in formats:
        for cand in (s, s[:10]):
            try:
                return datetime.datetime.strptime(cand, fmt).date()
            except ValueError:
                continue
    return None


def parse_price(txt):
    if is_blank(txt):
        return None
    s = str(txt).strip()
    s = (
        s.replace("$", "")
        .replace("EUR", "")
        .replace("eur", "")
        .replace("₫", "")
        .replace("đ", "")
        .replace(" ", "")
    )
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
    if n <= 0:
        return None
    return round(n, 2)


def parse_int(txt):
    if is_blank(txt):
        return None
    s = str(txt).strip().replace(",", ".")
    if not re.match(r"^-?\d+(\.0+)?$", s):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def norm_city(txt):
    if is_blank(txt):
        return None
    s = re.sub(r"\s+", " ", str(txt).strip().lower().replace(".", ""))
    if s == "":
        return None
    if s in CITY_MAP:
        return CITY_MAP[s]
    return s.title()


def norm_country(txt):
    if is_blank(txt):
        return None
    s = str(txt).strip().lower()
    if s in ("vn", "vietnam", "viet nam", "viet-nam"):
        return "VN"
    if s in ("", "n/a", "na", "none", "null"):
        return None
    return s[:2].upper()


def norm_status(s):
    s = (str(s) if not is_blank(s) else "").strip().lower()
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
    s = (str(s) if not is_blank(s) else "").strip().lower()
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
    s = (str(s) if not is_blank(s) else "").strip().lower()
    if s in ("nam", "male", "m", "1"):
        return "male"
    if s in ("nữ", "nu", "female", "f", "0"):
        return "female"
    return None


def norm_category(s):
    s = (str(s) if not is_blank(s) else "").strip().lower()
    if s in ("electronics", "electronic", "điện tử", "dien tu"):
        return "electronics"
    if s in ("phụ kiện", "phu kien", "linh kiện", "linh kien", "accessories", "accessory"):
        return "accessories"
    return s if s not in ("", "null") else None


def norm_currency(s):
    s = (str(s) if not is_blank(s) else "").strip().lower()
    if s in ("", "vnd", "đ", "₫", "vnđ"):
        return "VND"
    if s in ("usd", "$"):
        return "USD"
    if len(s) == 3 and s.isalpha():
        return s.upper()
    return None


def clean_extra_value(value):
    if is_blank(value):
        return None
    if isinstance(value, datetime.datetime):
        return value.date().isoformat() if value.time() == datetime.time.min else value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _extra_columns(df: pd.DataFrame, core: Iterable[str]) -> list[str]:
    return [c for c in df.columns if c not in set(core) and c != "_loaded_at"]


def _add_extras(out: pd.DataFrame, src: pd.DataFrame, extras: list[str]) -> pd.DataFrame:
    for col in extras:
        out[col] = src[col].apply(clean_extra_value) if col in src.columns else None
    return out


def _empty(columns: list[str]) -> pd.DataFrame:
    return pd.DataFrame(columns=columns)


def _ensure_input_columns(df: pd.DataFrame, columns: Iterable[str]) -> pd.DataFrame:
    out = df.copy()
    for col in columns:
        if col not in out.columns:
            out[col] = None
    return out


def clean_customers(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return _empty(CUSTOMER_CORE)
    extras = _extra_columns(df, CUSTOMER_CORE)
    work = _ensure_input_columns(
        df,
        ["customer_id", "full_name", "email", "phone", "city", "country", "signup_date", "status", "gender"],
    )
    work["customer_id"] = work["customer_id"].astype(str).str.strip().str.upper()
    work = work[
        work["customer_id"].notna()
        & ~work["customer_id"].isin(["", "NAN", "NONE", "NULL"])
    ].copy()
    if work.empty:
        return _empty(CUSTOMER_CORE)

    if "_loaded_at" not in work.columns:
        work["_loaded_at"] = pd.Timestamp.utcnow()
    work["_loaded_at"] = pd.to_datetime(work["_loaded_at"], errors="coerce")
    work["_sd_missing"] = work["signup_date"].apply(lambda x: safe_date(x) is None)
    work = (
        work.sort_values(
            ["customer_id", "_sd_missing", "_loaded_at"],
            ascending=[True, True, False],
        )
        .drop_duplicates("customer_id", keep="first")
        .copy()
    )

    work["full_name"] = work["full_name"].apply(
        lambda x: re.sub(r"\s+", " ", re.sub(r"[^A-Za-zÀ-ỹ0-9 .'-]", "", str(x or ""))).strip() or None
    )
    work["full_name"] = work["full_name"].apply(lambda x: x.title() if x else None)
    work["email"] = work["email"].apply(
        lambda x: x if re.match(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$", str(x or "").strip().lower()) else None
    )
    work["is_email_valid"] = work["email"].apply(
        lambda x: bool(x and re.match(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$", x))
    )
    work["phone"] = work["phone"].apply(_phone)
    work["city"] = work["city"].apply(norm_city)
    work["country"] = work["country"].apply(norm_country)
    work["signup_date"] = work["signup_date"].apply(safe_date)
    work["status"] = work["status"].apply(
        lambda x: "unknown" if is_blank(x) or str(x).strip().lower() == "null" else str(x).strip().lower()
    )
    work["gender"] = work["gender"].apply(norm_gender)

    out = work[CUSTOMER_CORE].copy()
    return _add_extras(out, work, extras)


def _phone(p):
    d = re.sub(r"[^0-9]", "", str(p or ""))
    if re.match(r"^84[0-9]{9}$", d):
        return "0" + d[2:]
    if len(d) in (10, 11):
        return d
    return None


def clean_products(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return _empty(PRODUCT_CORE)
    extras = _extra_columns(df, PRODUCT_CORE)
    work = _ensure_input_columns(
        df,
        ["product_id", "product_name", "category", "unit_price", "currency", "stock", "updated_at"],
    )
    work["product_id"] = work["product_id"].astype(str).str.strip().str.upper()
    work = work[
        work["product_id"].notna()
        & ~work["product_id"].isin(["", "NAN", "NONE", "NULL"])
    ].copy()
    if work.empty:
        return _empty(PRODUCT_CORE)

    if "_loaded_at" not in work.columns:
        work["_loaded_at"] = pd.Timestamp.utcnow()
    work["_loaded_at"] = pd.to_datetime(work["_loaded_at"], errors="coerce")
    work["_price_missing"] = work["unit_price"].apply(lambda x: parse_price(x) is None)
    work["_upd"] = work["updated_at"].apply(safe_date)
    work = (
        work.sort_values(
            ["product_id", "_price_missing", "_upd", "_loaded_at"],
            ascending=[True, True, False, False],
        )
        .drop_duplicates("product_id", keep="first")
        .copy()
    )

    work["product_name"] = work["product_name"].apply(
        lambda x: re.sub(r"\s+", " ", str(x or "")).strip() or None
    )
    work["product_name"] = work["product_name"].apply(lambda x: x.title() if x else None)
    work["category"] = work["category"].apply(norm_category)
    work["unit_price"] = work["unit_price"].apply(parse_price)
    work["currency"] = work["currency"].apply(norm_currency)
    work["stock"] = work["stock"].apply(lambda s: max(v, 0) if (v := parse_int(s)) is not None else None)
    work["updated_at"] = work["updated_at"].apply(safe_date)

    out = work[PRODUCT_CORE].copy()
    return _add_extras(out, work, extras)


def clean_orders(
    df: pd.DataFrame,
    customers: pd.DataFrame,
    products: pd.DataFrame,
) -> pd.DataFrame:
    """Validate orders against the current customer/product state.

    ``customers`` and ``products`` may include soft-deleted rows.  A deleted
    customer/product keeps its foreign key but is marked invalid.
    """
    if df.empty:
        return _empty(ORDER_CORE)
    extras = _extra_columns(df, ORDER_CORE)
    work = _ensure_input_columns(
        df,
        [
            "order_id", "customer_id", "product_id", "quantity", "unit_price",
            "order_date", "status", "payment_method", "shipping_city",
        ],
    )
    work["order_id"] = work["order_id"].astype(str).str.strip().str.upper()
    work = work[
        work["order_id"].notna()
        & ~work["order_id"].isin(["", "NAN", "NONE", "NULL"])
    ].copy()
    if work.empty:
        return _empty(ORDER_CORE)

    if "_loaded_at" not in work.columns:
        work["_loaded_at"] = pd.Timestamp.utcnow()
    work["_loaded_at"] = pd.to_datetime(work["_loaded_at"], errors="coerce")
    work = work.sort_values("_loaded_at", ascending=False).drop_duplicates("order_id", keep="first").copy()

    work["customer_id"] = work["customer_id"].apply(_norm_id)
    work["product_id"] = work["product_id"].apply(_norm_id)
    work["quantity"] = work["quantity"].apply(parse_int)
    work["unit_price"] = work["unit_price"].apply(parse_price)
    work["order_date"] = work["order_date"].apply(safe_date)
    work["status"] = work["status"].apply(norm_status)
    work["payment_method"] = work["payment_method"].apply(norm_payment)
    work["shipping_city"] = work["shipping_city"].apply(norm_city)

    customer_state: dict[str, bool] = {}
    if not customers.empty:
        cdf = customers.copy()
        if "deleted_at" not in cdf.columns:
            cdf["deleted_at"] = None
        for row in cdf[["customer_id", "deleted_at"]].itertuples(index=False):
            customer_state[str(row.customer_id)] = row.deleted_at is None or pd.isna(row.deleted_at)
    product_state: dict[str, tuple[bool, float | None]] = {}
    if not products.empty:
        pdf = products.copy()
        if "deleted_at" not in pdf.columns:
            pdf["deleted_at"] = None
        if "unit_price" not in pdf.columns:
            pdf["unit_price"] = None
        for row in pdf[["product_id", "unit_price", "deleted_at"]].itertuples(index=False):
            valid = row.deleted_at is None or pd.isna(row.deleted_at)
            price = None if pd.isna(row.unit_price) else float(row.unit_price)
            product_state[str(row.product_id)] = (valid, price)

    def known_customer(cid: str | None) -> bool:
        return bool(cid and cid in customer_state)

    def valid_customer(cid: str | None) -> bool:
        return bool(cid and customer_state.get(cid, False))

    def known_product(pid: str | None) -> bool:
        return bool(pid and pid in product_state)

    def valid_product(pid: str | None) -> bool:
        return bool(pid and product_state.get(pid, (False, None))[0])

    work["is_customer_valid"] = work["customer_id"].apply(valid_customer)
    work["is_product_valid"] = work["product_id"].apply(valid_product)
    work["is_quantity_valid"] = work["quantity"].apply(lambda x: x is not None and x > 0)
    work["is_future_date"] = work["order_date"].apply(lambda x: x is not None and x > date.today())

    def mismatch(row) -> bool:
        pid = row["product_id"]
        if not valid_product(pid):
            return False
        price = product_state[pid][1]
        return price is not None and row["unit_price"] is not None and row["unit_price"] != price

    work["price_mismatch"] = work.apply(mismatch, axis=1)

    # Keep known IDs (even if soft-deleted) so a reappearing row can be
    # restored.  Unknown IDs must be nulled to satisfy the FK.
    work["customer_id"] = work.apply(
        lambda r: r["customer_id"] if known_customer(r["customer_id"]) else None, axis=1
    )
    work["product_id"] = work.apply(
        lambda r: r["product_id"] if known_product(r["product_id"]) else None, axis=1
    )

    out = work[ORDER_CORE].copy()
    return _add_extras(out, work, extras)


def _norm_id(value) -> str | None:
    if is_blank(value):
        return None
    text = str(value).strip().upper()
    return None if text in ("", "NAN", "NONE", "NULL") else text
