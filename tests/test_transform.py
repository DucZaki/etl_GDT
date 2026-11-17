from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from cleaning.transform import clean_customers, clean_orders, clean_products


def test_clean_customers_prefers_row_with_signup_date_and_normalizes() -> None:
    raw = pd.DataFrame(
        [
            {
                "customer_id": " c001 ",
                "full_name": "  nguyễn   văn an ",
                "email": "AN@EXAMPLE.COM ",
                "phone": "+84 901 234 567",
                "city": "hcm",
                "country": "Vietnam",
                "signup_date": None,
                "status": None,
                "gender": "Nam",
                "loyalty_tier": "gold",
            },
            {
                "customer_id": "C001",
                "full_name": "Nguyễn Văn An",
                "email": "an@example.com",
                "phone": "0901234567",
                "city": "Hồ Chí Minh",
                "country": "VN",
                "signup_date": "2024-01-03",
                "status": "ACTIVE",
                "gender": "male",
                "loyalty_tier": "silver",
            },
        ]
    )
    cleaned = clean_customers(raw)
    assert len(cleaned) == 1
    row = cleaned.iloc[0]
    assert row["customer_id"] == "C001"
    assert row["email"] == "an@example.com"
    assert row["is_email_valid"]
    assert row["phone"] == "0901234567"
    assert row["country"] == "VN"
    assert row["signup_date"] == date(2024, 1, 3)
    assert row["loyalty_tier"] == "silver"


def test_clean_customers_handles_mixed_valid_and_missing_emails() -> None:
    source = pd.DataFrame({
        "customer_id": ["C001", "C002", "C003"],
        "email": ["  VALID@EXAMPLE.COM ", "missing-at-sign", None],
    })

    result = clean_customers(source).set_index("customer_id")

    assert result.loc["C001", "email"] == "valid@example.com"
    assert result.loc[["C002", "C003"], "email"].isna().all()
    assert result["is_email_valid"].tolist() == [True, False, False]


def test_clean_products_parses_price_stock_and_extras() -> None:
    raw = pd.DataFrame(
        [
            {
                "product_id": "p001",
                "product_name": "  tai nghe  ",
                "category": "Electronics",
                "unit_price": "$1,200.50",
                "currency": "$",
                "stock": "12",
                "updated_at": "2026-08-01",
                "supplier_code": "SUP-1",
            }
        ]
    )
    cleaned = clean_products(raw)
    row = cleaned.iloc[0]
    assert row["product_id"] == "P001"
    assert row["unit_price"] == 1200.50
    assert row["currency"] == "USD"
    assert row["stock"] == 12
    assert row["supplier_code"] == "SUP-1"


def test_clean_orders_sets_validation_flags() -> None:
    customers = pd.DataFrame(
        [
            {"customer_id": "C001", "deleted_at": None},
            {"customer_id": "C002", "deleted_at": pd.Timestamp("2026-01-01")},
        ]
    )
    products = pd.DataFrame(
        [
            {"product_id": "P001", "unit_price": 100.0, "deleted_at": None},
            {"product_id": "P002", "unit_price": 200.0, "deleted_at": None},
        ]
    )
    future = date.today() + timedelta(days=3)
    raw = pd.DataFrame(
        [
            {
                "order_id": "o1",
                "customer_id": "C001",
                "product_id": "P001",
                "quantity": "2",
                "unit_price": "100",
                "order_date": "2026-01-01",
                "status": "done",
                "payment_method": "cod",
                "shipping_city": "hcm",
            },
            {
                "order_id": "O2",
                "customer_id": "C002",
                "product_id": "P001",
                "quantity": "0",
                "unit_price": "100",
                "order_date": future.isoformat(),
                "status": "pending",
                "payment_method": "card",
                "shipping_city": "hanoi",
            },
            {
                "order_id": "O3",
                "customer_id": "C404",
                "product_id": "P404",
                "quantity": "1",
                "unit_price": "100",
                "order_date": "2026-01-01",
                "status": "pending",
                "payment_method": "card",
                "shipping_city": "hanoi",
            },
            {
                "order_id": "O4",
                "customer_id": "C001",
                "product_id": "P002",
                "quantity": "1",
                "unit_price": "150",
                "order_date": "2026-01-01",
                "status": "shipped",
                "payment_method": "bank transfer",
                "shipping_city": "danang",
            },
        ]
    )
    cleaned = clean_orders(raw, customers, products).set_index("order_id")

    assert cleaned.loc["O1", "is_customer_valid"]
    assert cleaned.loc["O1", "is_product_valid"]
    assert cleaned.loc["O1", "is_quantity_valid"]
    assert cleaned.loc["O1", "status"] == "completed"

    assert not cleaned.loc["O2", "is_customer_valid"]  # soft-deleted customer
    assert not cleaned.loc["O2", "is_quantity_valid"]
    assert cleaned.loc["O2", "is_future_date"]

    assert not cleaned.loc["O3", "is_customer_valid"]
    assert not cleaned.loc["O3", "is_product_valid"]
    assert cleaned.loc["O3", "customer_id"] is None or pd.isna(cleaned.loc["O3", "customer_id"])
    assert cleaned.loc["O3", "product_id"] is None or pd.isna(cleaned.loc["O3", "product_id"])

    assert cleaned.loc["O4", "price_mismatch"]
    assert cleaned.loc["O4", "payment_method"] == "Bank Transfer"
