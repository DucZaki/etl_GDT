"""Header mapping, column-order independence, rename detection, and drift tracking."""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import yaml

from etl.config import MAPPING_PATH


class MappingError(ValueError):
    """Raised when required source headers are missing or ambiguous."""


def strip_accents(value: Any) -> str:
    text = str(value or "").replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def normalize_header(value: Any) -> str:
    """Lossy comparison key: ignores case, spaces, punctuation, and accents."""
    text = strip_accents(value).lower().strip()
    return re.sub(r"[^a-z0-9]+", "", text)


@dataclass(frozen=True)
class ColumnSpec:
    target: str
    type: str
    required: bool = False
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    file_pattern: re.Pattern[str]
    business_table: str
    key_column: str
    columns: tuple[ColumnSpec, ...]

    @property
    def target_names(self) -> list[str]:
        return [c.target for c in self.columns]


@dataclass(frozen=True)
class MappingConfig:
    drive_folder_id: str
    sheet_whitelist: tuple[str, ...]
    fuzzy_rename_threshold: float
    default_timezone: str
    datasets: dict[str, DatasetSpec]


@dataclass(frozen=True)
class ResolvedColumn:
    source_header: str
    source_index: int
    target: str
    col_type: str
    status: str  # matched | renamed


@dataclass(frozen=True)
class DriftEvent:
    drift_type: str  # renamed | ignored_extra_column | missing_optional | missing_required
    source_column: str | None
    target_column: str | None
    message: str


@dataclass
class HeaderResolution:
    dataset: str
    columns: list[ResolvedColumn] = field(default_factory=list)
    drift_events: list[DriftEvent] = field(default_factory=list)

    @property
    def present_targets(self) -> list[str]:
        return [c.target for c in self.columns]

    def extract_mapped_row(self, row: Iterable[Any]) -> dict[str, Any]:
        values = list(row)
        return {
            col.target: (values[col.source_index] if col.source_index < len(values) else None)
            for col in self.columns
        }


def load_mapping(path: Path | None = None) -> MappingConfig:
    cfg_path = path or MAPPING_PATH
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    settings = raw.get("settings") or {}
    datasets: dict[str, DatasetSpec] = {}
    for name, body in (raw.get("datasets") or {}).items():
        cols = tuple(
            ColumnSpec(
                target=str(item["target"]).strip(),
                type=str(item.get("type", "text")).strip().lower(),
                required=bool(item.get("required", False)),
                aliases=tuple(str(a).strip() for a in (item.get("aliases") or ())),
            )
            for item in (body.get("columns") or [])
        )
        datasets[name] = DatasetSpec(
            name=name,
            file_pattern=re.compile(body["file_pattern"]),
            business_table=str(body["business_table"]).strip(),
            key_column=str(body["key_column"]).strip(),
            columns=cols,
        )
    return MappingConfig(
        drive_folder_id=str(settings.get("drive_folder_id", "")).strip(),
        sheet_whitelist=tuple(str(s).strip() for s in (settings.get("sheet_whitelist") or ("LadiPageMP", "LadiPageGD"))),
        fuzzy_rename_threshold=float(settings.get("fuzzy_rename_threshold", 0.86)),
        default_timezone=str(settings.get("default_timezone", "+07:00")),
        datasets=datasets,
    )


def match_dataset_for_filename(cfg: MappingConfig, filename: str) -> DatasetSpec | None:
    nfc_name = unicodedata.normalize("NFC", filename.strip())
    if nfc_name.startswith("~$") or not nfc_name.lower().endswith(".xlsx"):
        return None
    for spec in cfg.datasets.values():
        if spec.file_pattern.search(nfc_name):
            return spec
    return None


def is_whitelisted_sheet(cfg: MappingConfig, sheet_name: str) -> bool:
    key = normalize_header(sheet_name)
    return any(normalize_header(allowed) == key for allowed in cfg.sheet_whitelist)


def resolve_headers(
    spec: DatasetSpec,
    raw_headers: Iterable[Any],
    *,
    fuzzy_threshold: float = 0.86,
) -> HeaderResolution:
    """Map Row 1 headers by name/alias/fuzzy-match regardless of column positions.

    Unnamed (blank) header cells are skipped cleanly without error.
    Extra named headers outside the dataset's whitelist are recorded as drift
    events ('ignored_extra_column') and excluded from business output.
    """
    alias_index: dict[str, ColumnSpec] = {}
    for col in spec.columns:
        for alias in (col.target, *col.aliases):
            k = normalize_header(alias)
            if k:
                alias_index[k] = col

    resolution = HeaderResolution(dataset=spec.name)
    used_targets: set[str] = set()
    pending: list[tuple[str, int, str]] = []
    seen_named_keys: dict[str, str] = {}

    for idx, raw_hdr in enumerate(raw_headers):
        header = str(raw_hdr).strip() if raw_hdr is not None else ""
        if not header:
            continue
        key = normalize_header(header)
        if not key:
            continue
        if key in seen_named_keys:
            raise MappingError(
                f"{spec.name}: duplicate header {header!r} (conflicts with {seen_named_keys[key]!r})"
            )
        seen_named_keys[key] = header

        col_spec = alias_index.get(key)
        if col_spec is None:
            pending.append((header, idx, key))
            continue
        if col_spec.target in used_targets:
            raise MappingError(
                f"{spec.name}: multiple source headers map to target {col_spec.target!r} ({header!r})"
            )
        used_targets.add(col_spec.target)
        resolution.columns.append(
            ResolvedColumn(
                source_header=header,
                source_index=idx,
                target=col_spec.target,
                col_type=col_spec.type,
                status="matched",
            )
        )

    # Fuzzy rename detection for remaining unmapped headers against remaining targets.
    if pending:
        remaining = [c for c in spec.columns if c.target not in used_targets]
        still_pending: list[tuple[str, int, str]] = []
        for header, idx, key in pending:
            best: tuple[float, ColumnSpec, str] | None = None
            for col_spec in remaining:
                if col_spec.target in used_targets:
                    continue
                for alias in (col_spec.target, *col_spec.aliases):
                    ratio = difflib.SequenceMatcher(None, key, normalize_header(alias)).ratio()
                    if best is None or ratio > best[0]:
                        best = (ratio, col_spec, alias)
            if best is not None and best[0] >= fuzzy_threshold:
                ratio, col_spec, alias = best
                used_targets.add(col_spec.target)
                resolution.columns.append(
                    ResolvedColumn(
                        source_header=header,
                        source_index=idx,
                        target=col_spec.target,
                        col_type=col_spec.type,
                        status="renamed",
                    )
                )
                resolution.drift_events.append(
                    DriftEvent(
                        drift_type="renamed",
                        source_column=header,
                        target_column=col_spec.target,
                        message=f"Header {header!r} matched {col_spec.target!r} via fuzzy alias {alias!r} (score={ratio:.2f})",
                    )
                )
            else:
                still_pending.append((header, idx, key))
        pending = still_pending

    for header, _, _ in pending:
        resolution.drift_events.append(
            DriftEvent(
                drift_type="ignored_extra_column",
                source_column=header,
                target_column=None,
                message=f"Ignored non-whitelisted column {header!r} for business table {spec.business_table}",
            )
        )

    missing_required = [c for c in spec.columns if c.required and c.target not in used_targets]
    if missing_required:
        names = ", ".join(c.target for c in missing_required)
        raise MappingError(f"{spec.name}: missing required source column(s): {names}")

    for col in spec.columns:
        if not col.required and col.target not in used_targets:
            resolution.drift_events.append(
                DriftEvent(
                    drift_type="missing_optional",
                    source_column=None,
                    target_column=col.target,
                    message=f"Optional column {col.target!r} absent in sheet; existing DB values preserved on update",
                )
            )

    resolution.columns.sort(key=lambda c: c.source_index)
    return resolution
