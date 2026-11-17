from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def incremental(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "cleaning"))
    return import_module("incremental")


def test_dry_run_checks_workbook_without_applying(incremental, monkeypatch, tmp_path):
    workbook = tmp_path / "source.xlsx"
    workbook.touch()
    connection = Mock()
    ingest = Mock(return_value={"run_id": 1, "batch_id": "test"})
    apply = Mock()
    monkeypatch.setattr(incremental, "connect", lambda: connection)
    monkeypatch.setattr(incremental, "ensure_schema", Mock())
    monkeypatch.setattr(incremental, "stage_ingest", ingest)
    monkeypatch.setattr(incremental, "stage_apply", apply)

    assert incremental.main(["--source", str(workbook), "--dry-run"]) == 0

    ingest.assert_called_once()
    apply.assert_not_called()
    connection.commit.assert_not_called()
    connection.close.assert_called_once()


def test_dry_run_does_not_update_previous_log_on_error(incremental, monkeypatch, tmp_path):
    workbook = tmp_path / "source.xlsx"
    workbook.touch()
    connection = Mock()
    monkeypatch.setattr(incremental, "connect", lambda: connection)
    monkeypatch.setattr(incremental, "ensure_schema", Mock())
    monkeypatch.setattr(incremental, "stage_ingest", Mock(side_effect=incremental.MappingError("missing column")))

    assert incremental.main(["--source", str(workbook), "--dry-run"]) == 1

    connection.rollback.assert_called_once()
    connection.cursor.assert_not_called()
    connection.commit.assert_not_called()


@pytest.mark.parametrize("deleted_at", [None, "2026-01-01"])
def test_apply_preserves_columns_absent_from_workbook(incremental, monkeypatch, deleted_at):
    previous = {"customer_id": "C1", "full_name": "Old Name", "email": "c@example.org",
                "is_email_valid": True, "deleted_at": deleted_at}
    monkeypatch.setattr(incremental, "load_target_rows", lambda *_: {"C1": previous})
    update = Mock()
    upsert = Mock()
    monkeypatch.setattr(incremental, "update_row", update)
    monkeypatch.setattr(incremental, "upsert_row", upsert)
    monkeypatch.setattr(incremental, "mark_delta", Mock())
    delta = {
        "delta_id": 1, "record_id": "C1", "action": "insert" if deleted_at else "update",
        "changed_columns": ["full_name"], "payload": {"customer_id": "C1", "full_name": "New Name"},
    }
    cleaned = {"C1": {"customer_id": "C1", "full_name": "New Name", "email": None, "is_email_valid": False}}
    types = {"customer_id": "text", "full_name": "text", "email": "text", "is_email_valid": "boolean"}
    connection = Mock()

    incremental.apply_entity(
        connection, "public", incremental.load_mapping(), "customers", [delta], cleaned, types,
        id_col="customer_id", table="customers",
    )

    if deleted_at:
        upsert.assert_called_once_with(
            connection, "public", "customers", "customer_id",
            {"customer_id": "C1", "full_name": "New Name"}, types, set(),
        )
        update.assert_not_called()
    else:
        update.assert_called_once_with(
            connection, "public", "customers", "customer_id", "C1", ["full_name"], cleaned["C1"], types,
        )
        upsert.assert_not_called()
