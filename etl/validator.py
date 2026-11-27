"""Row standardization, validation, and deterministic row hashing."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

TZ_VN = timezone(timedelta(hours=7))

DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y",
)


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).replace("\r\n", "\n").strip()
    return text if text != "" else None


def parse_order_at(value: Any) -> tuple[str | None, str | None]:
    """Return (ISO-8601 timestamptz string, error_code)."""
    if value is None or str(value).strip() == "":
        return None, None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=TZ_VN)
        return dt.isoformat(), None
    if isinstance(value, date):
        dt = datetime(value.year, value.month, value.day, tzinfo=TZ_VN)
        return dt.isoformat(), None
    raw = str(value).strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ_VN)
        return dt.isoformat(), None
    except ValueError:
        pass
    for fmt in DATETIME_FORMATS:
        try:
            dt = datetime.strptime(raw, fmt).replace(tzinfo=TZ_VN)
            return dt.isoformat(), None
        except ValueError:
            continue
    return None, "invalid_order_at"


def normalize_phone(value: Any) -> tuple[str | None, str | None]:
    """Normalize Excel float/text phone numbers to clean digit strings."""
    if value is None or str(value).strip() == "":
        return None, None
    if isinstance(value, (int, float)):
        try:
            d = Decimal(str(value))
            if d.is_nan():
                return None, None
            raw = str(int(d)) if d == d.to_integral_value() else str(value).strip()
        except (InvalidOperation, ValueError):
            raw = str(value).strip()
    else:
        raw = str(value).strip()
        if re.fullmatch(r"\d+\.0+", raw):
            raw = raw.split(".", 1)[0]

    if re.search(r"[A-Za-z]", raw):
        return None, "invalid_phone_number"

    has_plus = raw.startswith("+")
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return None, None
    if not (7 <= len(digits) <= 15):
        return None, "invalid_phone_number"
    return (f"+{digits}" if has_plus else digits), None


def validate_link(value: Any) -> tuple[str | None, str | None]:
    text = clean_text(value)
    if text is None:
        return None, None
    if not re.match(r"^https?://\S+$", text, re.IGNORECASE):
        return None, "invalid_link"
    return text, None


def compute_row_hash(source_sheet: str, clean_payload: dict[str, Any]) -> str:
    body = {"_sheet": source_sheet, **{k: clean_payload.get(k) for k in sorted(clean_payload)}}
    serialized = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ValidationResult:
    data_code: str | None
    clean_payload: dict[str, Any]
    row_hash: str
    errors: list[str]

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


def validate_and_clean_row(
    mapped_payload: dict[str, Any],
    *,
    source_sheet: str,
    target_columns: list[str],
    present_columns: list[str],
) -> ValidationResult:
    errors: list[str] = []
    clean: dict[str, Any] = {}
    present_set = set(present_columns)

    data_code = clean_text(mapped_payload.get("data_code"))
    if not data_code:
        errors.append("missing_data_code")
    clean["data_code"] = data_code

    for col in target_columns:
        if col == "data_code":
            continue
        if col not in present_set:
            continue
        raw_val = mapped_payload.get(col)
        if col == "order_at":
            parsed, err = parse_order_at(raw_val)
            if err:
                errors.append(err)
            clean[col] = parsed
        elif col == "phone_number":
            phone, err = normalize_phone(raw_val)
            if err:
                errors.append(err)
            clean[col] = phone
        elif col == "link":
            link, err = validate_link(raw_val)
            if err:
                errors.append(err)
            clean[col] = link
        else:
            clean[col] = clean_text(raw_val)

    row_hash = compute_row_hash(source_sheet, clean)
    return ValidationResult(
        data_code=data_code,
        clean_payload=clean,
        row_hash=row_hash,
        errors=errors,
    )
