"""Sync .env settings into Hop RDBMS metadata JSONs and scheduled_etl.hwf."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from etl.config import ROOT_DIR, DbConfig, Settings


def _rdbms_payload(name: str, db: DbConfig) -> dict[str, Any]:
    return {
        "rdbms": {
            "POSTGRESQL": {
                "accessType": 0,
                "pluginId": "POSTGRESQL",
                "pluginName": "PostgreSQL",
                "hostname": db.host,
                "port": str(db.port),
                "databaseName": db.dbname,
                "username": db.user,
                "password": db.password,
                "attributes": {
                    "EXTRA_OPTION_POSTGRESQL.sslmode": db.sslmode,
                },
            }
        },
        "name": name,
    }


def _parse_daily_hhmm(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value or "")
    if not match:
        raise ValueError(f"Invalid ETL_SCHEDULE_DAILY_AT={value!r}; expected HH:MM (24h)")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Out-of-range ETL_SCHEDULE_DAILY_AT={value!r}")
    return hour, minute


def sync_config(settings: Settings, root_dir: Path | None = None) -> dict[str, Any]:
    """Write Hop RDBMS JSONs and update scheduled_etl.hwf from .env Settings."""
    base = root_dir or ROOT_DIR
    rdbms_dir = base / "metadata" / "rdbms"
    rdbms_dir.mkdir(parents=True, exist_ok=True)

    staging_file = rdbms_dir / "staging_db.json"
    business_file = rdbms_dir / "business_db.json"
    staging_file.write_text(
        json.dumps(_rdbms_payload("staging_db", settings.staging_db), indent=2) + "\n",
        encoding="utf-8",
    )
    business_file.write_text(
        json.dumps(_rdbms_payload("business_db", settings.business_db), indent=2) + "\n",
        encoding="utf-8",
    )

    hwf_path = base / "workflows" / "scheduled_etl.hwf"
    hour, minute = _parse_daily_hhmm(settings.schedule_daily_at)
    if hwf_path.exists():
        tree = ET.parse(hwf_path)
        root = tree.getroot()
        for action in root.findall("./actions/action"):
            atype = action.findtext("type")
            if atype != "SPECIAL":
                continue
            if settings.schedule_mode == "off":
                _set_text(action, "repeat", "N")
                _set_text(action, "schedulerType", "0")
            elif settings.schedule_mode == "daily":
                _set_text(action, "repeat", "Y")
                _set_text(action, "schedulerType", "2")
                _set_text(action, "hour", str(hour))
                _set_text(action, "minutes", str(minute))
                _set_text(action, "doNotWaitOnFirstExecution", "N")
            else:
                _set_text(action, "repeat", "Y")
                _set_text(action, "schedulerType", "1")
                _set_text(action, "intervalSeconds", "0")
                _set_text(action, "intervalMinutes", str(settings.schedule_minutes))
                _set_text(action, "doNotWaitOnFirstExecution", "Y")
        tree.write(hwf_path, encoding="UTF-8", xml_declaration=True)

    return {
        "status": "synced",
        "rdbms": [str(staging_file), str(business_file)],
        "schedule_mode": settings.schedule_mode,
        "schedule_minutes": settings.schedule_minutes,
        "schedule_daily_at": f"{hour:02d}:{minute:02d}",
    }


def _set_text(parent: ET.Element, tag: str, value: str) -> None:
    el = parent.find(tag)
    if el is None:
        el = ET.SubElement(parent, tag)
    el.text = value
