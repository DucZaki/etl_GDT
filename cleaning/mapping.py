#!/usr/bin/env python3
"""Header mapping and schema-drift resolution.

The mapping file is the contract between the source workbook and the target
tables.  Source headers are matched by a normalized key so that case, spaces,
underscores and accents do not matter.  Aliases cover renames.  Columns that
are genuinely new can be auto-added.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import yaml

VALID_TYPES = {"text", "integer", "numeric", "date", "boolean"}
DEFAULT_MAPPING = Path(__file__).resolve().parent.parent / "config" / "mapping.yml"


class MappingError(ValueError):
    """Raised when the source schema cannot be mapped safely."""


def strip_accents(value: Any) -> str:
    text = str(value or "").replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def normalize_header(value: Any) -> str:
    """Normalize a header to a comparison key.

    CustomerID, customer_id, "Customer ID" and "Mã KH" all become short,
    accent-free keys.  This is intentionally lossy; it is only used for
    matching, never for output column names.
    """
    text = strip_accents(value).lower().strip()
    return re.sub(r"[^a-z0-9]+", "", text)


def snake_case(value: Any) -> str:
    text = strip_accents(value).strip()
    # Split CamelCase before lowercasing so CustomerID -> customer_id.
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    text = re.sub(r"_+", "_", text)
    if not text:
        return "column"
    if text[0].isdigit():
        text = "col_" + text
    return text


def canonical_source_value(value: Any) -> str | None:
    """Stable text form used by row comparison and hashing."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.time() == datetime.min.time():
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        if value != value:  # NaN
            return None
        if value.is_integer():
            return str(int(value))
        return repr(value)
    text = str(value)
    if text.strip() == "":
        return None
    return text


def payload_hash(payload: dict[str, Any]) -> str:
    normalized = {
        key: canonical_source_value(value) for key, value in sorted(payload.items())
    }
    raw = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ColumnSpec:
    target: str
    type: str = "text"
    required: bool = False
    aliases: tuple[str, ...] = ()
    default: Any = None
    derived: bool = False
    discovered: bool = False


@dataclass
class ResolvedColumn:
    source_header: str
    source_index: int
    target: str
    type: str
    status: str  # matched | renamed | added | unmapped
    spec: ColumnSpec


@dataclass
class Resolution:
    dataset: str
    columns: list[ResolvedColumn] = field(default_factory=list)
    by_target: dict[str, ResolvedColumn] = field(default_factory=dict)
    unmapped: list[tuple[str, int]] = field(default_factory=list)
    removed: list[ColumnSpec] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def added(self) -> list[ResolvedColumn]:
        return [c for c in self.columns if c.status == "added"]

    @property
    def renamed(self) -> list[ResolvedColumn]:
        return [c for c in self.columns if c.status == "renamed"]

    @property
    def mapped_headers(self) -> dict[str, str]:
        return {c.source_header: c.target for c in self.columns}

    @property
    def target_columns(self) -> list[str]:
        return [c.target for c in self.columns]

    def payload_for(self, row: Iterable[Any]) -> dict[str, Any]:
        values = list(row)
        payload: dict[str, Any] = {}
        for col in self.columns:
            value = values[col.source_index] if col.source_index < len(values) else None
            if value is None and col.spec.default is not None:
                value = col.spec.default
            payload[col.target] = value
        return payload


@dataclass
class DatasetSpec:
    name: str
    table: str
    sheet_aliases: tuple[str, ...]
    id_column: str
    columns: list[ColumnSpec]
    derived: tuple[str, ...] = ()

    def column(self, target: str) -> ColumnSpec | None:
        for col in self.columns:
            if col.target == target:
                return col
        return None

    @property
    def target_types(self) -> dict[str, str]:
        result = {c.target: c.type for c in self.columns}
        for target in self.derived:
            result[target] = "boolean"
        return result


@dataclass
class MappingConfig:
    path: Path
    version: int
    settings: dict[str, Any]
    datasets: dict[str, DatasetSpec]

    def dataset(self, name: str) -> DatasetSpec:
        try:
            return self.datasets[name]
        except KeyError as exc:
            raise MappingError(f"Unknown dataset in mapping: {name}") from exc

    @property
    def schema(self) -> str:
        return str(self.settings.get("schema", "public"))


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(v) for v in value)


def load_mapping(path: str | Path | None = None) -> MappingConfig:
    mapping_path = Path(path or DEFAULT_MAPPING)
    with mapping_path.open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}

    settings = dict(raw.get("settings") or {})
    raw_datasets = raw.get("datasets") or {}
    if not raw_datasets:
        raise MappingError(f"No datasets declared in {mapping_path}")

    datasets: dict[str, DatasetSpec] = {}
    for name, body in raw_datasets.items():
        columns: list[ColumnSpec] = []
        seen_targets: set[str] = set()
        seen_aliases: dict[str, str] = {}
        for item in body.get("columns") or []:
            target = str(item["target"]).strip()
            ctype = str(item.get("type", "text")).strip().lower()
            if ctype not in VALID_TYPES:
                raise MappingError(f"{name}.{target}: invalid type {ctype!r}")
            if target in seen_targets:
                raise MappingError(f"{name}: duplicate target column {target!r}")
            seen_targets.add(target)
            aliases = _as_tuple(item.get("aliases"))
            col = ColumnSpec(
                target=target,
                type=ctype,
                required=bool(item.get("required", False)),
                aliases=aliases,
                default=item.get("default"),
                derived=bool(item.get("derived", False)),
            )
            for alias in (target, *aliases):
                key = normalize_header(alias)
                if not key:
                    continue
                if key in seen_aliases and seen_aliases[key] != target:
                    raise MappingError(
                        f"{name}: alias {alias!r} is used by both "
                        f"{seen_aliases[key]!r} and {target!r}"
                    )
                seen_aliases[key] = target
            columns.append(col)

        derived = _as_tuple(body.get("derived"))
        id_column = str(body.get("id_column", "")).strip()
        if not id_column:
            raise MappingError(f"{name}: id_column is required")
        if id_column not in seen_targets:
            raise MappingError(f"{name}: id_column {id_column!r} is not a mapped column")

        datasets[name] = DatasetSpec(
            name=name,
            table=str(body.get("table", name)).strip(),
            sheet_aliases=_as_tuple(body.get("sheet_aliases")) or (name,),
            id_column=id_column,
            columns=columns,
            derived=derived,
        )

    return MappingConfig(
        path=mapping_path,
        version=int(raw.get("version", 1)),
        settings=settings,
        datasets=datasets,
    )


def extend_dataset(
    dataset: DatasetSpec,
    extra_mappings: Iterable[dict[str, Any]],
) -> DatasetSpec:
    """Merge columns discovered on previous runs into the dataset spec."""
    columns = list(dataset.columns)
    known_targets = {c.target for c in columns}
    known_aliases = {
        normalize_header(alias)
        for col in columns
        for alias in (col.target, *col.aliases)
    }
    for item in extra_mappings:
        source = str(item.get("source_column", "")).strip()
        target = str(item.get("target_column", "")).strip()
        ctype = str(item.get("data_type", "text")).strip().lower()
        if not source or not target or target in known_targets:
            continue
        if ctype not in VALID_TYPES:
            ctype = "text"
        col = ColumnSpec(
            target=target,
            type=ctype,
            aliases=(source,),
            discovered=True,
        )
        columns.append(col)
        known_targets.add(target)
        known_aliases.add(normalize_header(source))
    return DatasetSpec(
        name=dataset.name,
        table=dataset.table,
        sheet_aliases=dataset.sheet_aliases,
        id_column=dataset.id_column,
        columns=columns,
        derived=dataset.derived,
    )


def _unique_target(base: str, used: set[str]) -> str:
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def resolve_headers(
    dataset: DatasetSpec,
    source_headers: Iterable[Any],
    *,
    extra_mappings: Iterable[dict[str, Any]] | None = None,
    settings: dict[str, Any] | None = None,
) -> Resolution:
    """Resolve raw workbook headers to target columns.

    Raises MappingError for duplicate targets, missing required columns and
    unknown-column policy 'fail'.  Non-fatal drift is returned in the result.
    """
    settings = settings or {}
    effective = extend_dataset(dataset, extra_mappings or [])
    resolution = Resolution(dataset=dataset.name)
    used_targets: set[str] = set()
    alias_index: dict[str, ColumnSpec] = {}

    for col in effective.columns:
        for alias in (col.target, *col.aliases):
            key = normalize_header(alias)
            if not key:
                continue
            existing = alias_index.get(key)
            if existing is not None and existing.target != col.target:
                raise MappingError(
                    f"{dataset.name}: alias {alias!r} is ambiguous between "
                    f"{existing.target!r} and {col.target!r}"
                )
            alias_index[key] = col

    pending: list[tuple[str, int, str]] = []
    seen_source_keys: dict[str, str] = {}
    for index, raw_header in enumerate(source_headers):
        header = str(raw_header).strip() if raw_header is not None else ""
        if not header:
            header = f"column_{index + 1}"
        key = normalize_header(header)
        if not key:
            resolution.unmapped.append((header, index))
            continue
        if key in seen_source_keys:
            raise MappingError(
                f"{dataset.name}: duplicate source header {header!r} "
                f"(also {seen_source_keys[key]!r})"
            )
        seen_source_keys[key] = header

        spec = alias_index.get(key)
        if spec is None:
            pending.append((header, index, key))
            continue
        if spec.target in used_targets:
            raise MappingError(
                f"{dataset.name}: multiple source columns map to target "
                f"{spec.target!r} ({header!r})"
            )
        used_targets.add(spec.target)
        col = ResolvedColumn(
            source_header=header,
            source_index=index,
            target=spec.target,
            type=spec.type,
            status="matched",
            spec=spec,
        )
        resolution.columns.append(col)
        resolution.by_target[spec.target] = col

    # Fuzzy rename detection: only for headers that did not match exactly.
    if pending:
        remaining_specs = [c for c in effective.columns if c.target not in used_targets]
        for header, index, key in list(pending):
            best: tuple[float, ColumnSpec, str] | None = None
            for spec in remaining_specs:
                if spec.target in used_targets:
                    continue
                for alias in (spec.target, *spec.aliases):
                    alias_key = normalize_header(alias)
                    ratio = difflib.SequenceMatcher(None, key, alias_key).ratio()
                    if best is None or ratio > best[0]:
                        best = (ratio, spec, alias)
            if best is not None and best[0] >= 0.86:
                ratio, spec, alias = best
                used_targets.add(spec.target)
                col = ResolvedColumn(
                    source_header=header,
                    source_index=index,
                    target=spec.target,
                    type=spec.type,
                    status="renamed",
                    spec=spec,
                )
                resolution.columns.append(col)
                resolution.by_target[spec.target] = col
                resolution.warnings.append(
                    f"{dataset.name}: header {header!r} treated as rename of "
                    f"{spec.target!r} (alias {alias!r}, score {ratio:.2f})"
                )
                pending.remove((header, index, key))

    # Remaining headers are genuinely unknown.
    policy = str(settings.get("unknown_column_policy", "add")).lower()
    auto_add = bool(settings.get("auto_add_columns", True))
    if pending and policy == "fail":
        names = ", ".join(repr(h) for h, _, _ in pending)
        resolution.errors.append(f"{dataset.name}: unknown source columns: {names}")
    elif pending and policy in ("add", "warn") and auto_add:
        used = set(used_targets) | {c.target for c in effective.columns}
        for header, index, _ in pending:
            target = _unique_target(snake_case(header), used)
            spec = ColumnSpec(
                target=target,
                type="text",
                aliases=(header,),
                discovered=True,
            )
            col = ResolvedColumn(
                source_header=header,
                source_index=index,
                target=target,
                type="text",
                status="added",
                spec=spec,
            )
            resolution.columns.append(col)
            resolution.by_target[target] = col
            used_targets.add(target)
            resolution.warnings.append(
                f"{dataset.name}: new column {header!r} -> {target!r} (text)"
            )
    else:
        for header, index, _ in pending:
            resolution.unmapped.append((header, index))
            resolution.warnings.append(
                f"{dataset.name}: unmapped source column {header!r} ignored"
            )

    # Required source columns must be present.
    missing_required = [
        c for c in effective.columns
        if c.required and c.target not in resolution.by_target
    ]
    if missing_required:
        names = ", ".join(sorted(c.target for c in missing_required))
        message = f"{dataset.name}: missing required source columns: {names}"
        if str(settings.get("missing_required_policy", "fail")).lower() == "fail":
            resolution.errors.append(message)
        else:
            resolution.warnings.append(message)

    # Optional configured columns that disappeared are logged, never dropped.
    for col in effective.columns:
        if col.required or col.target in resolution.by_target:
            continue
        resolution.removed.append(col)

    # Keep source order stable.
    resolution.columns.sort(key=lambda c: c.source_index)
    return resolution


def describe_resolution(resolution: Resolution) -> str:
    parts = [f"{resolution.dataset}: {len(resolution.columns)} mapped"]
    if resolution.added:
        parts.append("added=" + ",".join(c.target for c in resolution.added))
    if resolution.renamed:
        parts.append("renamed=" + ",".join(c.target for c in resolution.renamed))
    if resolution.removed:
        parts.append("removed=" + ",".join(c.target for c in resolution.removed))
    if resolution.unmapped:
        parts.append("unmapped=" + ",".join(h for h, _ in resolution.unmapped))
    return "; ".join(parts)
