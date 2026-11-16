from __future__ import annotations

from datetime import date, datetime

import pytest

from cleaning.mapping import (
    MappingError,
    load_mapping,
    normalize_header,
    payload_hash,
    resolve_headers,
    snake_case,
)


def test_normalize_header_ignores_case_space_and_accents() -> None:
    assert normalize_header("Customer ID") == "customerid"
    assert normalize_header("Mã KH") == "makh"
    assert normalize_header("  full_name  ") == "fullname"


def test_snake_case_splits_camel_case() -> None:
    assert snake_case("CustomerID") == "customer_id"
    assert snake_case("LoyaltyTier") == "loyalty_tier"
    assert snake_case("Đơn Giá") == "don_gia"
    assert snake_case("123") == "col_123"


def test_resolve_headers_maps_aliases_and_adds_new_column() -> None:
    config = load_mapping()
    dataset = config.dataset("customers")
    resolution = resolve_headers(
        dataset,
        [
            "Mã KH",
            "Họ Tên",
            "Email",
            "Phone",
            "City",
            "Country",
            "SignupDate",
            "Status",
            "Gender",
            "LoyaltyTier",
        ],
        settings=config.settings,
    )
    assert not resolution.errors
    assert resolution.by_target["customer_id"].source_header == "Mã KH"
    assert resolution.by_target["full_name"].source_header == "Họ Tên"
    assert [c.target for c in resolution.added] == ["loyalty_tier"]
    payload = resolution.payload_for(
        ["c001", "Nguyễn Văn An", "an@example.com", "0901234567", "Hà Nội", "VN",
         date(2024, 1, 3), "active", "Nam", "gold"]
    )
    assert payload["customer_id"] == "c001"
    assert payload["loyalty_tier"] == "gold"


def test_resolve_headers_fuzzy_rename() -> None:
    config = load_mapping()
    dataset = config.dataset("customers")
    resolution = resolve_headers(
        dataset,
        ["CustomerID", "Full Nmae", "Email"],
        settings=config.settings,
    )
    assert resolution.by_target["full_name"].status == "renamed"
    assert resolution.by_target["full_name"].source_header == "Full Nmae"


def test_missing_required_column_is_an_error() -> None:
    config = load_mapping()
    dataset = config.dataset("customers")
    resolution = resolve_headers(dataset, ["FullName", "Email"], settings=config.settings)
    assert any("customer_id" in error for error in resolution.errors)


def test_duplicate_source_header_is_rejected() -> None:
    config = load_mapping()
    dataset = config.dataset("customers")
    with pytest.raises(MappingError, match="duplicate source header"):
        resolve_headers(dataset, ["CustomerID", "CustomerID"], settings=config.settings)


def test_payload_hash_normalizes_dates_and_numbers() -> None:
    first = payload_hash({"id": "C001", "d": datetime(2024, 1, 3), "n": 450000.0})
    second = payload_hash({"id": "C001", "d": date(2024, 1, 3), "n": 450000})
    assert first == second
