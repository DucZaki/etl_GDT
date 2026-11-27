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


def test_sync_config_writes_rdbms_and_schedule(tmp_path):
    import json
    import xml.etree.ElementTree as ET
    from etl.config import DbConfig, Settings
    from etl.sync_config import sync_config

    wf_dir = tmp_path / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "scheduled_etl.hwf").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><workflow><actions><action>'
        "<type>SPECIAL</type><repeat>Y</repeat><schedulerType>1</schedulerType>"
        "<intervalSeconds>0</intervalSeconds><intervalMinutes>15</intervalMinutes>"
        "<hour>2</hour><minutes>0</minutes><doNotWaitOnFirstExecution>Y</doNotWaitOnFirstExecution>"
        "</action></actions></workflow>",
        encoding="utf-8",
    )
    settings = Settings(
        drive_folder_id="f1",
        target_sheets=("LadiPageMP",),
        google_api_key="",
        staging_db=DbConfig("stg-host", 5432, "postgres", "u1", "p1@@"),
        business_db=DbConfig("biz-host", 5432, "postgres", "u2", "p2@@"),
        batch_size=500,
        log_level="INFO",
        schedule_mode="daily",
        schedule_minutes=15,
        schedule_daily_at="03:45",
        watch_interval_seconds=60,
        api_host="0.0.0.0",
        api_port=8000,
        api_key="k",
        hop_home="/opt/hop",
        hop_project_name="etl",
        hop_run_config="local",
    )
    sync_config(settings, root_dir=tmp_path)

    stg = json.loads((tmp_path / "metadata" / "rdbms" / "staging_db.json").read_text(encoding="utf-8"))
    assert stg["rdbms"]["POSTGRESQL"]["hostname"] == "stg-host"
    assert stg["rdbms"]["POSTGRESQL"]["password"] == "p1@@"

    root = ET.parse(wf_dir / "scheduled_etl.hwf").getroot()
    action = root.find("./actions/action")
    assert action.findtext("schedulerType") == "2"
    assert action.findtext("hour") == "3"
    assert action.findtext("minutes") == "45"


def test_logger_routes_info_to_stdout_and_error_to_stderr(capsys):
    import logging
    from etl.logger import get_logger

    name = "etl.test_streams"
    logging.getLogger(name).handlers.clear()
    log = get_logger(name, "INFO")
    log.info("normal info line")
    log.error("real error line")

    captured = capsys.readouterr()
    assert "normal info line" in captured.out
    assert "normal info line" not in captured.err
    assert "real error line" in captured.err
    logging.getLogger(name).handlers.clear()

