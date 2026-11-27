"""Unit tests for LUNEVA Drive ETL mapping, normalization, and validation."""
from __future__ import annotations

from datetime import datetime
from etl.drive import normalize_filename
from etl.mapping import (
    MappingError,
    is_whitelisted_sheet,
    load_mapping,
    match_dataset_for_filename,
    resolve_headers,
)
from etl.validator import compute_row_hash, normalize_phone, parse_order_at, validate_and_clean_row


def test_dataset_filename_and_sheet_matching():
    cfg = load_mapping()
    assert match_dataset_for_filename(cfg, "LUNEVA 16.xlsx").name == "luneva_16"
    # NFD decomposed Vietnamese filename from Google Drive
    nfd_name = "LUNEVA 18 (co\u0301 pha\u0302n loa\u0323i).xlsx"
    assert normalize_filename(nfd_name) == "LUNEVA 18 (có phân loại).xlsx"
    assert match_dataset_for_filename(cfg, nfd_name).name == "luneva_18"
    assert match_dataset_for_filename(cfg, "LUNEVA 0.xlsx") is None
    assert match_dataset_for_filename(cfg, "~$LUNEVA 16.xlsx") is None

    assert is_whitelisted_sheet(cfg, "LadiPageMP") is True
    assert is_whitelisted_sheet(cfg, "LadiPageGD") is True
    assert is_whitelisted_sheet(cfg, "Cushion JUICYPOP") is False
    assert is_whitelisted_sheet(cfg, "Trang tính5") is False


def test_header_reordering_renames_and_strict_capture_form():
    cfg = load_mapping()
    spec16 = cfg.datasets["luneva_16"]

    # Reordered + renamed headers + blank unnamed columns + extra ignored columns
    headers = [
        "Data Code",
        None,
        "Phone Number",
        "Customer Name",
        "Date and Time",
        "Address",
        "Order Details",
        "Notes",
        "Ads Staff Name",
        "Product Name",
        "Link",
        "Capture Form",
        "Processing Status",
    ]
    res = resolve_headers(spec16, headers)
    assert set(res.present_targets) == {
        "data_code",
        "phone_number",
        "customer_name",
        "order_at",
        "address",
        "order_details",
        "notes",
        "ads_staff_name",
        "product_name",
        "link",
        "capture_form",
    }
    assert any(
        ev.drift_type == "ignored_extra_column" and ev.source_column == "Processing Status"
        for ev in res.drift_events
    )

    # Strict Capture Form rule: when unnamed column P has 'FORM6' but Capture Form (R) is empty -> None
    row = ["GDT01", "ignored", 9755706698.0, "Alice", datetime(2026, 10, 6, 12, 0), "Manila", "Buy 1", None, "Ads1", "Gel", "https://a.com", None, "COPIED"]
    mapped = res.extract_mapped_row(row)
    assert mapped["capture_form"] is None
    assert mapped["data_code"] == "GDT01"


def test_missing_required_data_code_raises():
    cfg = load_mapping()
    spec18 = cfg.datasets["luneva_18"]
    try:
        resolve_headers(spec18, ["Date and Time", "Customer Name", "Classification"])
    except MappingError as exc:
        assert "data_code" in str(exc)
    else:
        raise AssertionError("Expected MappingError when Data Code column is missing")


def test_validation_normalization_and_hash_stability():
    phone, err = normalize_phone(9755706698.0)
    assert phone == "9755706698" and err is None

    bad_phone, err2 = normalize_phone("abc123")
    assert bad_phone is None and err2 == "invalid_phone_number"

    iso_dt, dt_err = parse_order_at(datetime(2026, 11, 9, 14, 47, 23))
    assert iso_dt == "2026-11-09T14:47:23+07:00" and dt_err is None

    res = validate_and_clean_row(
        {
            "data_code": " GDT79000000000011 ",
            "order_at": datetime(2026, 11, 9, 14, 47, 23),
            "customer_name": " Kien ",
            "phone_number": 912345678999.0,
            "address": "Vietnam test",
            "classification": "Light/Fair skin tone",
            "order_details": "Buy 3",
            "notes": "",
            "ads_staff_name": "TÚ",
            "product_name": "JuicyPop",
            "link": "https://www.luxebloom.click/ktd-htu",
            "capture_form": None,
        },
        source_sheet="LadiPageMP",
        target_columns=[
            "data_code", "order_at", "customer_name", "phone_number", "address",
            "classification", "order_details", "notes", "ads_staff_name",
            "product_name", "link", "capture_form",
        ],
        present_columns=[
            "data_code", "order_at", "customer_name", "phone_number", "address",
            "classification", "order_details", "notes", "ads_staff_name",
            "product_name", "link", "capture_form",
        ],
    )
    assert res.is_valid
    assert res.clean_payload["phone_number"] == "912345678999"
    assert res.clean_payload["notes"] is None
    assert res.row_hash == compute_row_hash("LadiPageMP", res.clean_payload)
