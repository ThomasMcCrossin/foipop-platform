#!/usr/bin/env python3
"""Backfill first-class FOIPOP public representation tables from page regions.

Recovered raw producer shapes (nested ``tables[]``, ``row_groups[]``,
``header_rows[]`` and chart ``categories``/dict ``values``) are candidate
witnesses: every recovered artifact, row and cell is marked
``candidate_witness``/``verification=unverified`` and stays residual for the
record-artifact adapter.

This tool never supersedes an existing region representation: a region that
already has one is skipped (``existing_region_representation`` in the summary),
so a canonical re-run is a no-op for already-adapted regions and will not place
new nested-table artifacts beside the old zero-cell artifact. Replacing an
existing representation (a supersede) needs an owner-authorised path and is
deliberately not implemented here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402


BACKFILL_TOOL = "foipop_public_representation_backfill_v0.1"

SOURCE_TABLES = {"foipop_page_regions"}
REPRESENTATION_TABLES = {
    "foipop_region_representations",
    "foipop_table_artifacts",
    "foipop_table_columns",
    "foipop_table_rows",
    "foipop_table_cells",
    "foipop_chart_artifacts",
    "foipop_chart_axes",
    "foipop_chart_series",
    "foipop_chart_datapoints",
    "foipop_diagram_artifacts",
    "foipop_diagram_nodes",
    "foipop_diagram_edges",
    "foipop_visual_evidence_crops",
}

REPRESENTATION_MODES = {
    "text_only",
    "reproduce_as_html",
    "reproduce_as_chart",
    "reproduce_as_diagram",
    "serve_optimized_image",
    "source_only",
    "needs_contextual_description",
}
TARGET_ARTIFACT_KINDS = {
    "text",
    "html_table_spec",
    "chart_spec",
    "hierarchy_diagram_spec",
    "optimized_image_region",
    "source_only",
    "unknown",
}
ARTIFACT_KIND_ALIASES = {
    "none": "source_only",
    "context_needed": "unknown",
}
STATUS_ALIASES = {
    "candidate": "candidate",
    "current": "current",
    "published": "published",
    "needs_context": "needs_context",
    "needs_local_tooling": "needs_context",
    "needs_optimized_image": "candidate",
    "rejected": "rejected",
    "superseded": "superseded",
}

def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def stable_id(prefix: str, *parts: Any) -> str:
    payload = "\x1f".join("" if part is None else str(part) for part in parts)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return f"{prefix}:{digest}"


def sqlite_readonly_uri(database: Path) -> str:
    return f"file:{quote(str(database.resolve()), safe='/')}?mode=ro"


def connect_database(database: Path, *, dry_run: bool) -> sqlite3.Connection:
    if dry_run:
        connection = sqlite3.connect(sqlite_readonly_uri(database), uri=True)
        connection.execute("PRAGMA query_only = ON")
    else:
        connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        str(row["name"])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        )
    }


def table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return table in table_names(connection)


def existing_fk(
    connection: sqlite3.Connection,
    table: str,
    column: str,
    value: Any,
) -> str | None:
    if value is None or not table_exists(connection, table):
        return None
    text_value = str(value)
    row = connection.execute(
        f"SELECT 1 FROM {quote_identifier(table)} WHERE {quote_identifier(column)} = ? LIMIT 1",
        (text_value,),
    ).fetchone()
    return text_value if row is not None else None


def assert_required_tables(connection: sqlite3.Connection) -> None:
    names = table_names(connection)
    missing_source = sorted(SOURCE_TABLES - names)
    missing_representation = sorted(REPRESENTATION_TABLES - names)
    if missing_source:
        raise ValueError(f"missing source table(s): {', '.join(missing_source)}")
    if missing_representation:
        raise ValueError(
            "missing expected public representation table(s): "
            + ", ".join(missing_representation)
        )


def read_json_object(value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def dict_value(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def list_value(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def coerce_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return json_text(value)


def coerce_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def coerce_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.replace(",", ""))
        except ValueError:
            return None
    return None


def json_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            json.loads(stripped)
        except json.JSONDecodeError:
            return stripped
        return stripped
    return json_text(value)


def raw_output(raw: dict[str, Any]) -> dict[str, Any]:
    return dict_value(raw.get("output")) or raw


def artifact_spec_from(raw: dict[str, Any]) -> dict[str, Any] | None:
    output = raw_output(raw)
    for source in (output, raw, dict_value(raw.get("public_representation")) or {}):
        spec = dict_value(source.get("artifact_spec"))
        if spec:
            return spec
    return None


def public_representation_from(raw: dict[str, Any]) -> dict[str, Any]:
    representation = dict_value(raw.get("public_representation"))
    if representation is not None:
        return representation
    output = raw_output(raw)
    strategy = output.get("public_representation_strategy")
    return {"strategy": strategy} if isinstance(strategy, str) else {}


def source_artifact_kind(raw: dict[str, Any], spec: dict[str, Any] | None) -> str:
    if spec and isinstance(spec.get("kind"), str):
        return str(spec["kind"])
    representation = public_representation_from(raw)
    kind = representation.get("artifact_spec_kind")
    return str(kind) if isinstance(kind, str) and kind.strip() else "unknown"


def target_artifact_kind(source_kind: str) -> str:
    kind = ARTIFACT_KIND_ALIASES.get(source_kind, source_kind)
    return kind if kind in TARGET_ARTIFACT_KINDS else "unknown"


def infer_strategy(raw: dict[str, Any], source_kind: str) -> str | None:
    representation = public_representation_from(raw)
    strategy = representation.get("strategy")
    if isinstance(strategy, str) and strategy in REPRESENTATION_MODES:
        return strategy
    output_strategy = raw_output(raw).get("public_representation_strategy")
    if isinstance(output_strategy, str) and output_strategy in REPRESENTATION_MODES:
        return output_strategy
    if source_kind == "html_table_spec":
        return "reproduce_as_html"
    if source_kind == "chart_spec":
        return "reproduce_as_chart"
    if source_kind == "hierarchy_diagram_spec":
        return "reproduce_as_diagram"
    if source_kind == "optimized_image_region":
        return "serve_optimized_image"
    if source_kind in {"source_only", "none"}:
        return "source_only"
    if source_kind == "context_needed":
        return "needs_contextual_description"
    return None


def representation_status(raw: dict[str, Any], strategy: str) -> str:
    representation = public_representation_from(raw)
    status = representation.get("status")
    if strategy == "needs_contextual_description" and status in {None, "candidate"}:
        return "needs_context"
    if isinstance(status, str) and status in STATUS_ALIASES:
        return STATUS_ALIASES[status]
    return "candidate"


def first_text(*values: Any) -> str | None:
    for value in values:
        text = coerce_text(value)
        if text:
            return text
    return None


def truncate_text(value: str | None, limit: int) -> str | None:
    if value is None or len(value) <= limit:
        return value
    return value[: limit - 3].rstrip() + "..."


def infer_table_kind(output: dict[str, Any], spec: dict[str, Any]) -> str:
    explicit = spec.get("table_kind")
    valid = {"data_table", "form_table", "layout_table", "redaction_table", "unknown"}
    if isinstance(explicit, str) and explicit in valid:
        return explicit
    content_kind = str(output.get("content_kind") or "")
    visual_kind = str(output.get("visual_structure_kind") or "")
    if content_kind == "redacted_table":
        return "redaction_table"
    if visual_kind == "form":
        return "form_table"
    if content_kind == "mixed_table_text":
        return "layout_table"
    if content_kind == "table":
        return "data_table"
    return "unknown"


def header_text(header: Any) -> str | None:
    if isinstance(header, dict):
        return first_text(
            header.get("header_text"),
            header.get("text"),
            header.get("name"),
            header.get("label"),
            header.get("value"),
        )
    return coerce_text(header)


def row_values(row: Any) -> list[Any]:
    if isinstance(row, dict):
        if isinstance(row.get("values"), list):
            return list(row["values"])
        if isinstance(row.get("cells"), list):
            return list(row["cells"])
        return []
    if isinstance(row, list):
        return list(row)
    return []


def cell_text(value: Any) -> str | None:
    if isinstance(value, dict):
        return first_text(
            value.get("cell_text"),
            value.get("text"),
            value.get("value"),
            value.get("label"),
        )
    return coerce_text(value)


def value_type(value: Any, text: str | None) -> str:
    lowered = (text or "").strip().lower()
    if value is None or lowered in {"", "n/a", "na", "null"}:
        return "missing"
    if "redact" in lowered or "withheld" in lowered or "\u2588" in lowered:
        return "redacted"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "number"
    if "$" in lowered:
        return "currency"
    if "%" in lowered:
        return "percent"
    normalized = lowered.replace(",", "")
    try:
        float(normalized)
    except ValueError:
        pass
    else:
        return "number"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}", lowered):
        return "date"
    return "text"


def source_bbox(region: sqlite3.Row, spec: dict[str, Any] | None, child: Any = None) -> str | None:
    if isinstance(child, dict):
        for key in ("source_bbox_json", "bbox_json", "bbox"):
            value = child.get(key)
            if value is not None:
                return json_or_none(value)
    if spec:
        for key in ("source_bbox_json", "bbox_json", "bbox"):
            value = spec.get(key)
            if value is not None:
                return json_or_none(value)
    return region["bbox_json"]


def source_prompt_version(connection: sqlite3.Connection, output: dict[str, Any]) -> str | None:
    return existing_fk(
        connection,
        "foipop_prompt_versions",
        "prompt_version",
        output.get("prompt_version"),
    )


def source_model_run_id(connection: sqlite3.Connection, raw: dict[str, Any]) -> str | None:
    model_run_id = raw.get("model_run_id")
    if model_run_id is None:
        model_run_id = raw.get("source_model_run_id")
    return existing_fk(connection, "foipop_model_runs", "model_run_id", model_run_id)


def source_provenance(
    row: sqlite3.Row,
    raw: dict[str, Any],
    source_kind: str,
    strategy: str,
) -> dict[str, Any]:
    return {
        "backfill_tool": BACKFILL_TOOL,
        "source_table": "foipop_page_regions",
        "source_region_id": row["region_id"],
        "source_region_type": row["region_type"],
        "source_extraction_source": row["extraction_source"],
        "source_model": row["model"],
        "source_artifact_kind": source_kind,
        "source_public_representation_strategy": strategy,
        "source_raw_json": raw,
    }


def existing_region_representation(
    connection: sqlite3.Connection,
    region_id: str,
    representation_id: str,
) -> bool:
    row = connection.execute(
        """
        SELECT 1
        FROM foipop_region_representations
        WHERE region_id = ? OR region_representation_id = ?
        LIMIT 1
        """,
        (region_id, representation_id),
    ).fetchone()
    return row is not None


def build_region_representation(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    raw: dict[str, Any],
    spec: dict[str, Any] | None,
    source_kind: str,
    strategy: str,
    created_at: str,
) -> dict[str, Any]:
    output = raw_output(raw)
    representation = public_representation_from(raw)
    source_prompt = source_prompt_version(connection, output)
    source_model_run = source_model_run_id(connection, raw)
    source_bbox_json = source_bbox(row, spec)
    return {
        "region_representation_id": stable_id(
            "foipop-region-representation",
            row["region_id"],
        ),
        "region_id": row["region_id"],
        "page_id": row["page_id"],
        "asset_id": row["asset_id"],
        "page_number": row["page_number"],
        "representation_mode": strategy,
        "artifact_kind": target_artifact_kind(source_kind),
        "representation_status": representation_status(raw, strategy),
        "title": first_text(
            spec.get("title") if spec else None,
            output.get("title_or_subject"),
            representation.get("title"),
        ),
        "summary": first_text(
            output.get("structured_summary"),
            representation.get("worker_notes"),
            row["description"],
        ),
        "source_bbox_json": source_bbox_json,
        "source_text": row["text"],
        "confidence": coerce_float(row["confidence"])
        if row["confidence"] is not None
        else coerce_float(output.get("confidence")),
        "source_model_run_id": source_model_run,
        "source_prompt_version": source_prompt,
        "source_tool_name": row["extraction_source"],
        "source_tool_version": first_text(output.get("prompt_version"), spec.get("schema_version") if spec else None),
        "artifact_spec_artifact_id": existing_fk(
            connection,
            "foipop_public_artifacts",
            "object_id",
            representation.get("artifact_spec_artifact_id")
            or representation.get("artifact_spec_object_id"),
        ),
        "html_artifact_id": existing_fk(
            connection,
            "foipop_public_artifacts",
            "object_id",
            representation.get("html_artifact_id") or representation.get("html_object_id"),
        ),
        "source_image_artifact_id": existing_fk(
            connection,
            "foipop_public_artifacts",
            "object_id",
            representation.get("source_image_artifact_id")
            or representation.get("source_image_object_id"),
        ),
        "provenance_json": json_text(source_provenance(row, raw, source_kind, strategy)),
        "raw_json": json_text(raw),
        "created_at": created_at,
        "updated_at": None,
    }


def normalize_key(value: Any) -> str:
    text = coerce_text(value) or ""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def artifact_spec_recovery(spec: dict[str, Any]) -> str | None:
    """Known producer raw shapes that lose structure in the canonical columns.

    These are model/worker shapes, never source authority. Anything recovered
    through them is a candidate witness and must stay unverified downstream.
    """
    if list_value(spec.get("tables")):
        return "nested_tables"
    if list_value(spec.get("row_groups")):
        return "row_groups"
    if list_value(spec.get("header_rows")):
        return "header_rows"
    return None


def chart_spec_recovery(spec: dict[str, Any]) -> str | None:
    """True when chart categories or value objects had to be recovered."""
    for series in list_value(spec.get("series")):
        if not isinstance(series, dict):
            continue
        if list_value(series.get("categories")):
            return "chart_series_categories"
        if any(isinstance(value, dict) for value in list_value(series.get("values"))):
            return "chart_series_categories"
    return None


def candidate_witness_provenance(recovery: str, nested_index: int | None) -> dict[str, Any]:
    provenance: dict[str, Any] = {
        "candidate_witness": True,
        "verification": "unverified",
        "witness_origin": "raw_artifact_spec",
        "recovered_structure": recovery,
    }
    if nested_index is not None:
        provenance["nested_table_index"] = nested_index
    return provenance


def normalized_table_specs(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand a raw spec into one entry per table it actually contains."""
    nested = [item for item in list_value(spec.get("tables")) if isinstance(item, dict)]
    if not nested:
        return [{"spec": spec, "recovery": artifact_spec_recovery(spec), "nested_index": None}]
    inherited = {
        key: spec[key]
        for key in (
            "kind",
            "schema_version",
            "notes",
            "quality_limits",
            "redactions",
            "unreadable_regions",
        )
        if key in spec
    }
    entries: list[dict[str, Any]] = []
    # A spec may carry its own top-level grid beside nested tables[]; recover it
    # too instead of silently dropping it.
    if any(list_value(spec.get(key)) for key in ("columns", "rows", "header_rows")):
        top_level = {key: value for key, value in spec.items() if key != "tables"}
        entries.append(
            {
                "spec": top_level,
                "recovery": artifact_spec_recovery(top_level),
                "nested_index": None,
            }
        )
    for index, nested_table in enumerate(nested):
        merged = dict(inherited)
        merged.update(nested_table)
        entries.append({"spec": merged, "recovery": "nested_tables", "nested_index": index})
    return entries


ROW_GROUP_LABEL_KEYS = ("label", "row_label", "group_label", "group_title", "group_name", "name")
ROW_GROUP_META_KEYS = {
    "role",
    "row_role",
    "is_header",
    "all_visible_rows_included",
    "is_complete",
    "complete",
    "confidence",
}
ROW_GROUP_NESTED_KEYS = ("rows", "sample_rows")


def recovered_row_group_rows(spec: dict[str, Any], headers: list[str | None]) -> list[dict[str, Any]]:
    """Recover summary ``row_groups`` without inventing column bindings.

    A group is recovered only when every key either names the group or maps to
    a column header. Nested ``rows``/``sample_rows`` become body rows carrying
    the group label. A group with any unmapped key is kept whole in the row
    ``raw_json`` and marked residual rather than bound positionally or dropped.
    """
    groups = [group for group in list_value(spec.get("row_groups")) if isinstance(group, dict)]
    if not groups:
        return []
    normalized_headers = [normalize_key(header) for header in headers]
    recovered: list[dict[str, Any]] = []
    for group in groups:
        label = first_text(*(group.get(key) for key in ROW_GROUP_LABEL_KEYS))
        mapped: dict[int, Any] = {}
        nested_rows: list[list[Any]] = []
        unmatched: list[str] = []
        for key, value in group.items():
            if key in ROW_GROUP_LABEL_KEYS or key in ROW_GROUP_META_KEYS:
                continue
            if key in ROW_GROUP_NESTED_KEYS and isinstance(value, list):
                if all(isinstance(item, list) for item in value):
                    nested_rows.extend(value)
                else:
                    unmatched.append(key)
                continue
            target = normalize_key(key)
            if target and target in normalized_headers:
                mapped[normalized_headers.index(target)] = value
            else:
                unmatched.append(key)
        if unmatched:
            recovered.append(
                {
                    "values": [],
                    "row_role": "note",
                    "label": label,
                    "recovered_from": "row_groups",
                    "residual": True,
                    "unmatched_keys": unmatched,
                    "raw_group": group,
                }
            )
            continue
        if nested_rows:
            for nested_row in nested_rows:
                recovered.append(
                    {
                        "values": list(nested_row),
                        "row_role": "body",
                        "label": label,
                        "recovered_from": "row_groups",
                    }
                )
            if not mapped:
                continue
        ordered: list[Any] = []
        for index in sorted(mapped):
            while len(ordered) <= index:
                ordered.append(None)
            ordered[index] = mapped[index]
        recovered.append(
            {
                "label": label,
                "values": ordered,
                "row_role": "footer",
                "recovered_from": "row_groups",
            }
        )
    return recovered


def recovered_cell_raw(value: Any, value_dict: dict[str, Any], recovery: str | None) -> Any:
    """Preserve the raw cell, but mark recovered cells as needing source review.

    The record-artifact adapter treats ``requires_image_region`` as an explicit
    unresolved state, so a recovered candidate witness can never be certified
    as a published cell from this raw shape alone.
    """
    if recovery is None:
        return value
    original = dict(value_dict) if value_dict else {"text": value}
    raw_cell = dict(original)
    # Model-supplied markers never survive: the recoverer owns these keys.
    raw_cell["requires_image_region"] = True
    # Unknown topology keys force the record-artifact adapter to keep the whole
    # recovered table an unresolved residual rather than certifying its cells.
    raw_cell["candidate_witness"] = True
    raw_cell["verification"] = "unverified"
    raw_cell["model_raw"] = original
    return raw_cell


def build_table_rows(
    row: sqlite3.Row,
    raw: dict[str, Any],
    spec: dict[str, Any],
    representation: dict[str, Any],
    created_at: str,
    *,
    recovery: str | None = None,
    nested_index: int | None = None,
) -> dict[str, list[dict[str, Any]] | dict[str, Any]]:
    output = raw_output(raw)
    id_parts: list[Any] = [representation["region_representation_id"]]
    if nested_index is not None:
        id_parts.append(nested_index)
    table_id = stable_id("foipop-table-artifact", *id_parts)
    max_value_columns = max([len(row_values(item)) for item in list_value(spec.get("rows"))] or [0])
    raw_headers = list_value(spec.get("columns"))
    if not raw_headers:
        header_rows = [item for item in list_value(spec.get("header_rows")) if isinstance(item, list)]
        if header_rows:
            width = max(len(item) for item in header_rows)
            raw_headers = []
            for column in range(width):
                parts = [header_text(item[column]) for item in header_rows if column < len(item)]
                unique = list(dict.fromkeys(part for part in parts if part))
                raw_headers.append({"text": " ".join(unique)} if unique else {})
    headers = [header_text(header) for header in raw_headers]
    rows = list_value(spec.get("rows")) + recovered_row_group_rows(spec, headers)
    column_count = max(len(headers), max_value_columns, max([len(row_values(item)) for item in rows] or [0]))
    base_provenance = {
        "backfill_tool": BACKFILL_TOOL,
        "source_region_id": row["region_id"],
        "source_artifact_kind": "html_table_spec",
    }
    if recovery is not None:
        base_provenance.update(candidate_witness_provenance(recovery, nested_index))
    table = {
        "table_artifact_id": table_id,
        "region_representation_id": representation["region_representation_id"],
        "region_id": row["region_id"],
        "page_id": row["page_id"],
        "asset_id": row["asset_id"],
        "page_number": row["page_number"],
        "table_kind": infer_table_kind(output, spec),
        "title": first_text(spec.get("title"), output.get("title_or_subject")),
        "caption": first_text(spec.get("caption"), spec.get("subtitle")),
        "row_count": len(rows) if rows else coerce_int(spec.get("row_count")),
        "column_count": column_count or coerce_int(spec.get("column_count")),
        "header_row_count": coerce_int(spec.get("header_row_count")) or 0,
        "source_bbox_json": source_bbox(row, spec),
        "confidence": coerce_float(spec.get("confidence")) or representation["confidence"],
        "source_model_run_id": representation["source_model_run_id"],
        "source_prompt_version": representation["source_prompt_version"],
        "source_tool_name": representation["source_tool_name"],
        "source_tool_version": representation["source_tool_version"],
        "provenance_json": json_text(base_provenance),
        "raw_json": json_text(spec),
        "created_at": created_at,
    }

    columns: list[dict[str, Any]] = []
    for index in range(column_count):
        header = headers[index] if index < len(headers) else None
        columns.append(
            {
                "table_column_id": stable_id("foipop-table-column", table_id, index),
                "table_artifact_id": table_id,
                "column_index": index,
                "header_text": header,
                "normalized_name": header.lower().replace(" ", "_") if header else None,
                "data_type": "unknown",
                "unit": None,
                "source_bbox_json": None,
                "confidence": table["confidence"],
                "provenance_json": json_text({**base_provenance, "column_index": index}),
                "raw_json": json_text(headers[index] if index < len(headers) else {}),
            }
        )

    normalized_rows: list[dict[str, Any]] = []
    cells: list[dict[str, Any]] = []
    valid_row_roles = {"header", "body", "footer", "section", "note", "unknown"}
    for row_index, source_row in enumerate(rows):
        source_row_dict = source_row if isinstance(source_row, dict) else {}
        role = source_row_dict.get("row_role") or source_row_dict.get("role") or "body"
        if source_row_dict.get("is_header") is True:
            role = "header"
        if role not in valid_row_roles:
            role = "body"
        table_row_id = stable_id("foipop-table-row", table_id, row_index)
        normalized_rows.append(
            {
                "table_row_id": table_row_id,
                "table_artifact_id": table_id,
                "row_index": row_index,
                "row_role": role,
                "label_text": first_text(
                    source_row_dict.get("label"),
                    source_row_dict.get("row_label"),
                    source_row_dict.get("title"),
                ),
                "source_bbox_json": source_bbox(row, spec, source_row_dict),
                "confidence": coerce_float(source_row_dict.get("confidence")) or table["confidence"],
                "provenance_json": json_text(
                    {
                        **base_provenance,
                        "row_index": row_index,
                        **(
                            {"recovered_from": "row_groups"}
                            if source_row_dict.get("recovered_from") == "row_groups"
                            else {}
                        ),
                        **(
                            {
                                "residual": True,
                                "unmatched_keys": source_row_dict.get("unmatched_keys"),
                            }
                            if source_row_dict.get("residual") is True
                            else {}
                        ),
                    }
                ),
                "raw_json": json_text(source_row),
            }
        )
        for column_index, value in enumerate(row_values(source_row)):
            value_dict = value if isinstance(value, dict) else {}
            text = cell_text(value)
            inferred_type = value_type(value_dict.get("value", value), text)
            declared_redacted = value_dict.get("is_redacted") is True or value_dict.get("redacted") is True
            declared_missing = value_dict.get("is_missing") is True or value_dict.get("missing") is True
            if declared_redacted:
                inferred_type = "redacted"
                text = None
            elif declared_missing and inferred_type != "redacted":
                inferred_type = "missing"
            is_uncertain = bool(source_row_dict.get("uncertain") or value_dict.get("uncertain"))

            cells.append(
                {
                    "table_cell_id": stable_id(
                        "foipop-table-cell",
                        table_id,
                        row_index,
                        column_index,
                    ),
                    "table_artifact_id": table_id,
                    "table_row_id": table_row_id,
                    "table_column_id": stable_id("foipop-table-column", table_id, column_index)
                    if column_index < column_count
                    else None,
                    "row_index": row_index,
                    "column_index": column_index,
                    "cell_text": text,
                    "normalized_value": first_text(value_dict.get("normalized_value"), text),
                    "value_type": inferred_type,
                    "is_redacted": 1 if inferred_type == "redacted" else 0,
                    "is_missing": 1 if inferred_type == "missing" else 0,
                    "source_bbox_json": source_bbox(row, spec, value_dict),
                    "source_text": text,
                    "confidence": coerce_float(value_dict.get("confidence"))
                    or normalized_rows[-1]["confidence"],
                    "source_model_run_id": representation["source_model_run_id"],
                    "source_tool_name": representation["source_tool_name"],
                    "source_tool_version": representation["source_tool_version"],
                    "provenance_json": json_text(
                        {
                            **base_provenance,
                            "row_index": row_index,
                            "column_index": column_index,
                            "source_uncertain": is_uncertain,
                        }
                    ),
                    "raw_json": json_text(recovered_cell_raw(value, value_dict, recovery)),
                }
            )
    return {
        "table": table,
        "columns": columns,
        "rows": normalized_rows,
        "cells": cells,
    }


def build_table_plan(
    row: sqlite3.Row,
    raw: dict[str, Any],
    spec: dict[str, Any],
    representation: dict[str, Any],
    created_at: str,
) -> dict[str, Any]:
    """Build one table artifact per nested raw table, keeping them separate."""
    built = [
        build_table_rows(
            row,
            raw,
            entry["spec"],
            representation,
            created_at,
            recovery=entry["recovery"],
            nested_index=entry["nested_index"],
        )
        for entry in normalized_table_specs(spec)
    ]
    primary = built[0]
    primary["additional_tables"] = built[1:]
    return primary


def normalize_chart_type(value: Any) -> str:
    if not isinstance(value, str):
        return "unknown"
    normalized = value.strip().lower().replace(" ", "_").replace("-", "_")
    aliases = {"column": "bar", "stacked": "stacked_bar"}
    normalized = aliases.get(normalized, normalized)
    valid = {"bar", "line", "pie", "scatter", "area", "stacked_bar", "table_chart", "mixed", "unknown"}
    return normalized if normalized in valid else "unknown"


def axis_label(axis: Any) -> str | None:
    if isinstance(axis, dict):
        return first_text(axis.get("label"), axis.get("title"), axis.get("name"))
    if isinstance(axis, str):
        return axis
    return None


def axis_scale(axis: Any) -> str:
    if isinstance(axis, dict):
        explicit = axis.get("scale_type") or axis.get("scale")
        if explicit in {"linear", "log", "categorical", "time", "unknown"}:
            return str(explicit)
        if isinstance(axis.get("categories"), list):
            return "categorical"
    if isinstance(axis, list):
        return "categorical"
    return "unknown"


def axis_min(axis: Any) -> str | None:
    if isinstance(axis, dict):
        return first_text(axis.get("min_value"), axis.get("min"))
    return None


def axis_max(axis: Any) -> str | None:
    if isinstance(axis, dict):
        return first_text(axis.get("max_value"), axis.get("max"))
    return None


def axis_categories(axis: Any) -> list[Any]:
    if isinstance(axis, dict) and isinstance(axis.get("categories"), list):
        return list(axis["categories"])
    if isinstance(axis, list):
        return list(axis)
    return []


def build_chart_rows(
    row: sqlite3.Row,
    raw: dict[str, Any],
    spec: dict[str, Any],
    representation: dict[str, Any],
    created_at: str,
) -> dict[str, list[dict[str, Any]] | dict[str, Any]]:
    chart_id = stable_id("foipop-chart-artifact", representation["region_representation_id"])
    chart_type = normalize_chart_type(spec.get("chart_type"))
    recovery = chart_spec_recovery(spec)
    base_provenance = {
        "backfill_tool": BACKFILL_TOOL,
        "source_region_id": row["region_id"],
        "source_artifact_kind": "chart_spec",
    }
    if recovery is not None:
        # Recovered categories/values are candidate witnesses on the chart, its
        # series and its points; the artifact adapter and the public projection
        # read this flag before treating the values as sourced.
        base_provenance.update(candidate_witness_provenance(recovery, None))
    chart = {
        "chart_artifact_id": chart_id,
        "region_representation_id": representation["region_representation_id"],
        "region_id": row["region_id"],
        "page_id": row["page_id"],
        "asset_id": row["asset_id"],
        "page_number": row["page_number"],
        "chart_type": chart_type,
        "title": first_text(spec.get("title"), raw_output(raw).get("title_or_subject")),
        "subtitle": first_text(spec.get("subtitle")),
        "source_bbox_json": source_bbox(row, spec),
        "confidence": coerce_float(spec.get("confidence")) or representation["confidence"],
        "source_model_run_id": representation["source_model_run_id"],
        "source_prompt_version": representation["source_prompt_version"],
        "source_tool_name": representation["source_tool_name"],
        "source_tool_version": representation["source_tool_version"],
        "provenance_json": json_text(base_provenance),
        "raw_json": json_text(spec),
        "created_at": created_at,
    }

    axes: list[dict[str, Any]] = []
    axis_ids: dict[str, str] = {}
    for role, axis in [
        ("x", spec.get("x_axis")),
        ("y", spec.get("y_axis")),
        ("y2", spec.get("y2_axis")),
    ]:
        if axis is None:
            continue
        label = axis_label(axis)
        axis_id = stable_id("foipop-chart-axis", chart_id, role, label or "")
        axis_ids[role] = axis_id
        axes.append(
            {
                "chart_axis_id": axis_id,
                "chart_artifact_id": chart_id,
                "axis_role": role,
                "label": label,
                "unit": axis.get("unit") if isinstance(axis, dict) else None,
                "scale_type": axis_scale(axis),
                "min_value": axis_min(axis),
                "max_value": axis_max(axis),
                "source_bbox_json": source_bbox(row, spec, axis if isinstance(axis, dict) else None),
                "confidence": chart["confidence"],
                "provenance_json": json_text({**base_provenance, "axis_role": role}),
                "raw_json": json_text(axis),
            }
        )

    categories = axis_categories(spec.get("x_axis"))
    series_rows: list[dict[str, Any]] = []
    datapoints: list[dict[str, Any]] = []
    for series_index, series in enumerate(list_value(spec.get("series"))):
        if not isinstance(series, dict):
            series = {"value": series}
        series_id = stable_id("foipop-chart-series", chart_id, series_index)
        series_type = normalize_chart_type(series.get("chart_type") or chart_type)
        series_rows.append(
            {
                "chart_series_id": series_id,
                "chart_artifact_id": chart_id,
                "series_index": series_index,
                "label": first_text(series.get("label"), series.get("name")),
                "chart_type": series_type,
                "value_axis_id": axis_ids.get("y"),
                "category_axis_id": axis_ids.get("x"),
                "color": first_text(series.get("color")),
                "unit": first_text(series.get("unit")),
                "source_bbox_json": source_bbox(row, spec, series),
                "confidence": coerce_float(series.get("confidence")) or chart["confidence"],
                "provenance_json": json_text({**base_provenance, "series_index": series_index}),
                "raw_json": json_text(
                    {**series, "model_raw": dict(series), **candidate_witness_provenance(recovery, None)}
                    if recovery is not None
                    else series
                ),
            }
        )
        source_points = list_value(series.get("points"))
        series_categories = list_value(series.get("categories")) or categories
        if not source_points and isinstance(series.get("values"), list):
            expanded: list[dict[str, Any]] = []
            for index, value in enumerate(series["values"]):
                category = series_categories[index] if index < len(series_categories) else None
                if isinstance(value, dict):
                    point = dict(value)
                    point.setdefault(
                        "category_label",
                        value.get("category") or value.get("label") or category,
                    )
                    point.setdefault("value", value.get("y", value.get("text")))
                else:
                    point = {
                        "category_label": category,
                        "value": value,
                        "is_estimated": series.get("values_are_exact") is False,
                    }
                expanded.append(point)
            source_points = expanded
        for datapoint_index, point in enumerate(source_points):
            point_dict = point if isinstance(point, dict) else {"value": point}
            value = (
                point_dict.get("value")
                if "value" in point_dict
                else point_dict.get("y")
                if "y" in point_dict
                else point_dict.get("value_text")
            )
            value_text = first_text(point_dict.get("value_text"), value)
            estimated = bool(
                point_dict.get("is_estimated")
                or point_dict.get("estimated")
                or series.get("values_are_exact") is False
            )
            datapoints.append(
                {
                    "chart_datapoint_id": stable_id(
                        "foipop-chart-datapoint",
                        chart_id,
                        series_index,
                        datapoint_index,
                    ),
                    "chart_artifact_id": chart_id,
                    "chart_series_id": series_id,
                    "datapoint_index": datapoint_index,
                    "category_label": first_text(
                        point_dict.get("category_label"),
                        point_dict.get("category"),
                        point_dict.get("label"),
                        series_categories[datapoint_index]
                        if datapoint_index < len(series_categories)
                        else None,
                    ),
                    "x_value": first_text(point_dict.get("x"), point_dict.get("x_value")),
                    "y_value": first_text(point_dict.get("y"), point_dict.get("y_value"), value),
                    "value_text": value_text,
                    "value_numeric": coerce_float(point_dict.get("value_numeric"))
                    if point_dict.get("value_numeric") is not None
                    else coerce_float(value),
                    "is_estimated": 1 if estimated else 0,
                    "is_redacted": 1
                    if value_type(value, value_text) == "redacted"
                    else 0,
                    "source_bbox_json": source_bbox(row, spec, point_dict),
                    "source_text": value_text,
                    "confidence": coerce_float(point_dict.get("confidence"))
                    or series_rows[-1]["confidence"],
                    "source_model_run_id": representation["source_model_run_id"],
                    "source_tool_name": representation["source_tool_name"],
                    "source_tool_version": representation["source_tool_version"],
                    "provenance_json": json_text(
                        {
                            **base_provenance,
                            "series_index": series_index,
                            "datapoint_index": datapoint_index,
                        }
                    ),
                    "raw_json": json_text(
                        {
                            **point_dict,
                            "model_raw": point_dict,
                            **candidate_witness_provenance(recovery, None),
                        }
                        if recovery is not None
                        else point
                    ),
                }
            )
    return {"chart": chart, "axes": axes, "series": series_rows, "datapoints": datapoints}


def normalize_diagram_type(value: Any) -> str:
    if not isinstance(value, str):
        return "unknown"
    normalized = value.strip().lower().replace(" ", "_").replace("-", "_")
    aliases = {
        "responsibility_tree": "hierarchy",
        "classification_tree": "hierarchy",
        "hierarchy_tree": "hierarchy",
        "outline": "hierarchy",
        "connected_to": "network",
    }
    normalized = aliases.get(normalized, normalized)
    valid = {"hierarchy", "org_chart", "flowchart", "network", "process", "timeline", "mixed", "unknown"}
    return normalized if normalized in valid else "unknown"


def normalize_node_status(value: Any) -> str:
    if not isinstance(value, str):
        return "unknown"
    normalized = value.strip().lower().replace(" ", "_").replace("-", "_")
    valid = {"filled", "vacant", "redacted", "unknown", "not_applicable"}
    return normalized if normalized in valid else "unknown"


def normalize_relation(value: Any) -> str:
    if not isinstance(value, str):
        return "unknown"
    normalized = value.strip().lower().replace(" ", "_").replace("-", "_")
    aliases = {
        "connected_to": "connects_to",
        "supports": "connects_to",
        "support": "connects_to",
    }
    normalized = aliases.get(normalized, normalized)
    valid = {"reports_to", "contains", "flows_to", "connects_to", "references", "unknown"}
    return normalized if normalized in valid else "unknown"


def node_label(node: dict[str, Any]) -> str | None:
    lines = node.get("text_lines")
    if isinstance(lines, list):
        joined = "\n".join(str(line).strip() for line in lines if str(line).strip())
        if joined:
            return joined
    return first_text(node.get("label"), node.get("text"), node.get("name"))


def build_diagram_rows(
    row: sqlite3.Row,
    raw: dict[str, Any],
    spec: dict[str, Any],
    representation: dict[str, Any],
    created_at: str,
) -> dict[str, list[dict[str, Any]] | dict[str, Any]]:
    diagram_id = stable_id("foipop-diagram-artifact", representation["region_representation_id"])
    base_provenance = {
        "backfill_tool": BACKFILL_TOOL,
        "source_region_id": row["region_id"],
        "source_artifact_kind": "hierarchy_diagram_spec",
    }
    diagram = {
        "diagram_artifact_id": diagram_id,
        "region_representation_id": representation["region_representation_id"],
        "region_id": row["region_id"],
        "page_id": row["page_id"],
        "asset_id": row["asset_id"],
        "page_number": row["page_number"],
        "diagram_type": normalize_diagram_type(spec.get("diagram_type")),
        "title": first_text(spec.get("title"), raw_output(raw).get("title_or_subject")),
        "render_hint": first_text(spec.get("render_hint")),
        "source_bbox_json": source_bbox(row, spec),
        "confidence": coerce_float(spec.get("confidence")) or representation["confidence"],
        "source_model_run_id": representation["source_model_run_id"],
        "source_prompt_version": representation["source_prompt_version"],
        "source_tool_name": representation["source_tool_name"],
        "source_tool_version": representation["source_tool_version"],
        "provenance_json": json_text(base_provenance),
        "raw_json": json_text(spec),
        "created_at": created_at,
    }

    nodes: list[dict[str, Any]] = []
    node_ids: dict[str, str] = {}
    for sort_order, node in enumerate(list_value(spec.get("nodes"))):
        if not isinstance(node, dict):
            continue
        node_key = first_text(node.get("id"), node.get("node_key"), sort_order) or str(sort_order)
        node_id = stable_id("foipop-diagram-node", diagram_id, node_key)
        node_ids[node_key] = node_id
        label = node_label(node)
        node_sort_order = coerce_int(node.get("sibling_order"))
        nodes.append(
            {
                "diagram_node_id": node_id,
                "diagram_artifact_id": diagram_id,
                "node_key": node_key,
                "label": label,
                "role": first_text(node.get("role")),
                "unit": first_text(node.get("unit")),
                "person_name": first_text(node.get("person"), node.get("person_name")),
                "node_status": normalize_node_status(node.get("status") or node.get("node_status")),
                "level": coerce_int(node.get("level")),
                "sort_order": node_sort_order if node_sort_order is not None else sort_order,
                "source_bbox_json": source_bbox(row, spec, node),
                "source_text": label,
                "confidence": coerce_float(node.get("confidence")) or diagram["confidence"],
                "source_model_run_id": representation["source_model_run_id"],
                "source_tool_name": representation["source_tool_name"],
                "source_tool_version": representation["source_tool_version"],
                "provenance_json": json_text({**base_provenance, "node_key": node_key}),
                "raw_json": json_text(node),
            }
        )

    edges: list[dict[str, Any]] = []
    for edge_index, edge in enumerate(list_value(spec.get("edges"))):
        if not isinstance(edge, dict):
            continue
        from_key = first_text(edge.get("from"), edge.get("from_node_key"))
        to_key = first_text(edge.get("to"), edge.get("to_node_key"))
        edges.append(
            {
                "diagram_edge_id": stable_id("foipop-diagram-edge", diagram_id, edge_index),
                "diagram_artifact_id": diagram_id,
                "from_node_id": node_ids.get(from_key or ""),
                "to_node_id": node_ids.get(to_key or ""),
                "from_node_key": from_key,
                "to_node_key": to_key,
                "relation_type": normalize_relation(edge.get("relation") or edge.get("relation_type")),
                "label": first_text(edge.get("label")),
                "source_bbox_json": source_bbox(row, spec, edge),
                "confidence": coerce_float(edge.get("confidence")) or diagram["confidence"],
                "source_model_run_id": representation["source_model_run_id"],
                "source_tool_name": representation["source_tool_name"],
                "source_tool_version": representation["source_tool_version"],
                "provenance_json": json_text({**base_provenance, "edge_index": edge_index}),
                "raw_json": json_text(edge),
            }
        )
    return {"diagram": diagram, "nodes": nodes, "edges": edges}


def build_visual_crop_row(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    raw: dict[str, Any],
    spec: dict[str, Any],
    representation: dict[str, Any],
    created_at: str,
) -> dict[str, Any]:
    derivatives = dict_value(raw.get("optimized_image_derivatives")) or {}
    public_representation = public_representation_from(raw)
    source_bbox_json = source_bbox(row, spec)
    avif_id = existing_fk(
        connection,
        "foipop_public_artifacts",
        "object_id",
        derivatives.get("avif_artifact_id") or derivatives.get("avif_object_id"),
    )
    webp_id = existing_fk(
        connection,
        "foipop_public_artifacts",
        "object_id",
        derivatives.get("webp_artifact_id") or derivatives.get("webp_object_id"),
    )
    png_id = existing_fk(
        connection,
        "foipop_public_artifacts",
        "object_id",
        derivatives.get("png_artifact_id") or derivatives.get("png_object_id"),
    )
    crop_id = existing_fk(
        connection,
        "foipop_public_artifacts",
        "object_id",
        derivatives.get("crop_artifact_id") or derivatives.get("crop_object_id"),
    )
    return {
        "visual_evidence_crop_id": stable_id(
            "foipop-visual-evidence-crop",
            representation["region_representation_id"],
            "optimized",
        ),
        "region_representation_id": representation["region_representation_id"],
        "region_id": row["region_id"],
        "page_id": row["page_id"],
        "asset_id": row["asset_id"],
        "page_number": row["page_number"],
        "crop_kind": "optimized_region" if any([avif_id, webp_id, png_id, crop_id]) else "visual_fallback",
        "source_bbox_json": source_bbox_json,
        "crop_applied": 1 if any([avif_id, webp_id, png_id, crop_id]) else 0,
        "width_px": coerce_int(spec.get("width_px") or derivatives.get("width_px")),
        "height_px": coerce_int(spec.get("height_px") or derivatives.get("height_px")),
        "source_image_uri": first_text(
            spec.get("source_image_uri"),
            raw.get("image_artifact_uri"),
            row["page_image_uri"],
        ),
        "source_image_artifact_id": existing_fk(
            connection,
            "foipop_public_artifacts",
            "object_id",
            public_representation.get("source_image_artifact_id")
            or public_representation.get("source_image_object_id"),
        ),
        "crop_artifact_id": crop_id,
        "avif_artifact_id": avif_id,
        "webp_artifact_id": webp_id,
        "png_artifact_id": png_id,
        "alt_text": truncate_text(first_text(spec.get("alt_text"), spec.get("suggested_alt_text")), 320),
        "description": first_text(spec.get("description"), spec.get("reason"), row["description"]),
        "confidence": coerce_float(spec.get("confidence")) or representation["confidence"],
        "source_model_run_id": representation["source_model_run_id"],
        "source_prompt_version": representation["source_prompt_version"],
        "source_tool_name": representation["source_tool_name"],
        "source_tool_version": representation["source_tool_version"],
        "provenance_json": json_text(
            {
                "backfill_tool": BACKFILL_TOOL,
                "source_region_id": row["region_id"],
                "source_artifact_kind": "optimized_image_region",
            }
        ),
        "raw_json": json_text(spec),
        "created_at": created_at,
    }


def build_plan_for_row(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    created_at: str,
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    raw = read_json_object(row["raw_json"])
    if raw is None:
        return None, "invalid_or_non_object_raw_json", None
    spec = artifact_spec_from(raw)
    source_kind = source_artifact_kind(raw, spec)
    strategy = infer_strategy(raw, source_kind)
    if strategy is None:
        return None, "missing_public_representation_strategy", source_kind
    if strategy not in REPRESENTATION_MODES:
        return None, "unsupported_public_representation_strategy", source_kind

    representation = build_region_representation(
        connection,
        row,
        raw,
        spec,
        source_kind,
        strategy,
        created_at,
    )
    if existing_region_representation(
        connection,
        str(row["region_id"]),
        str(representation["region_representation_id"]),
    ):
        return None, "existing_region_representation", source_kind

    plan: dict[str, Any] = {"region_representation": representation}
    if spec and source_kind == "html_table_spec":
        plan["table"] = build_table_plan(row, raw, spec, representation, created_at)
    elif spec and source_kind == "chart_spec":
        plan["chart"] = build_chart_rows(row, raw, spec, representation, created_at)
    elif spec and source_kind == "hierarchy_diagram_spec":
        plan["diagram"] = build_diagram_rows(row, raw, spec, representation, created_at)
    elif spec and source_kind == "optimized_image_region":
        plan["visual_crop"] = build_visual_crop_row(
            connection,
            row,
            raw,
            spec,
            representation,
            created_at,
        )
    return plan, None, source_kind


def count_plan_rows(plan: dict[str, Any]) -> Counter[str]:
    counts: Counter[str] = Counter({"foipop_region_representations": 1})
    table = plan.get("table")
    if isinstance(table, dict):
        for built in [table, *table.get("additional_tables", [])]:
            counts["foipop_table_artifacts"] += 1
            counts["foipop_table_columns"] += len(built["columns"])
            counts["foipop_table_rows"] += len(built["rows"])
            counts["foipop_table_cells"] += len(built["cells"])
    chart = plan.get("chart")
    if isinstance(chart, dict):
        counts["foipop_chart_artifacts"] += 1
        counts["foipop_chart_axes"] += len(chart["axes"])
        counts["foipop_chart_series"] += len(chart["series"])
        counts["foipop_chart_datapoints"] += len(chart["datapoints"])
    diagram = plan.get("diagram")
    if isinstance(diagram, dict):
        counts["foipop_diagram_artifacts"] += 1
        counts["foipop_diagram_nodes"] += len(diagram["nodes"])
        counts["foipop_diagram_edges"] += len(diagram["edges"])
    if isinstance(plan.get("visual_crop"), dict):
        counts["foipop_visual_evidence_crops"] += 1
    return counts


def select_source_regions(
    connection: sqlite3.Connection,
    *,
    asset_id: str | None,
    limit: int | None,
) -> list[sqlite3.Row]:
    filters = [
        "(r.raw_json LIKE '%public_representation%' OR r.raw_json LIKE '%artifact_spec%')"
    ]
    parameters: list[Any] = []
    if asset_id:
        filters.append("r.asset_id = ?")
        parameters.append(asset_id)
    sql = f"""
        SELECT r.region_id, r.page_id, r.asset_id, r.page_number,
               r.region_type, r.bbox_json, r.text, r.description,
               r.extraction_source, r.model, r.confidence,
               r.raw_json, p.page_image_uri
        FROM foipop_page_regions AS r
        LEFT JOIN foipop_pages AS p ON p.page_id = r.page_id
        WHERE {' AND '.join(filters)}
        ORDER BY r.asset_id, r.page_number, r.region_id
    """
    if limit is not None:
        sql += " LIMIT ?"
        parameters.append(limit)
    return list(connection.execute(sql, parameters).fetchall())


def insert_row(
    connection: sqlite3.Connection,
    table: str,
    row: dict[str, Any],
) -> int:
    columns = list(row)
    placeholders = ", ".join("?" for _ in columns)
    quoted_columns = ", ".join(quote_identifier(column) for column in columns)
    sql = (
        f"INSERT OR IGNORE INTO {quote_identifier(table)} "
        f"({quoted_columns}) VALUES ({placeholders})"
    )
    cursor = connection.execute(sql, [row[column] for column in columns])
    return max(cursor.rowcount, 0)


def apply_plan(connection: sqlite3.Connection, plan: dict[str, Any]) -> Counter[str]:
    inserted: Counter[str] = Counter()
    inserted["foipop_region_representations"] += insert_row(
        connection,
        "foipop_region_representations",
        plan["region_representation"],
    )
    table = plan.get("table")
    if isinstance(table, dict):
        for built in [table, *table.get("additional_tables", [])]:
            inserted["foipop_table_artifacts"] += insert_row(
                connection,
                "foipop_table_artifacts",
                built["table"],
            )
            for column in built["columns"]:
                inserted["foipop_table_columns"] += insert_row(
                    connection,
                    "foipop_table_columns",
                    column,
                )
            for table_row in built["rows"]:
                inserted["foipop_table_rows"] += insert_row(
                    connection,
                    "foipop_table_rows",
                    table_row,
                )
            for cell in built["cells"]:
                inserted["foipop_table_cells"] += insert_row(
                    connection,
                    "foipop_table_cells",
                    cell,
                )
    chart = plan.get("chart")
    if isinstance(chart, dict):
        inserted["foipop_chart_artifacts"] += insert_row(
            connection,
            "foipop_chart_artifacts",
            chart["chart"],
        )
        for axis in chart["axes"]:
            inserted["foipop_chart_axes"] += insert_row(connection, "foipop_chart_axes", axis)
        for series in chart["series"]:
            inserted["foipop_chart_series"] += insert_row(
                connection,
                "foipop_chart_series",
                series,
            )
        for datapoint in chart["datapoints"]:
            inserted["foipop_chart_datapoints"] += insert_row(
                connection,
                "foipop_chart_datapoints",
                datapoint,
            )
    diagram = plan.get("diagram")
    if isinstance(diagram, dict):
        inserted["foipop_diagram_artifacts"] += insert_row(
            connection,
            "foipop_diagram_artifacts",
            diagram["diagram"],
        )
        for node in diagram["nodes"]:
            inserted["foipop_diagram_nodes"] += insert_row(
                connection,
                "foipop_diagram_nodes",
                node,
            )
        for edge in diagram["edges"]:
            inserted["foipop_diagram_edges"] += insert_row(
                connection,
                "foipop_diagram_edges",
                edge,
            )
    visual_crop = plan.get("visual_crop")
    if isinstance(visual_crop, dict):
        inserted["foipop_visual_evidence_crops"] += insert_row(
            connection,
            "foipop_visual_evidence_crops",
            visual_crop,
        )
    return inserted


def sorted_counter(counter: Counter[str]) -> dict[str, int]:
    return {key: counter[key] for key in sorted(counter)}


def sorted_table_counts(counter: Counter[str]) -> dict[str, int]:
    return {table: int(counter.get(table, 0)) for table in sorted(REPRESENTATION_TABLES)}


def backfill(
    connection: sqlite3.Connection,
    *,
    dry_run: bool,
    asset_id: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    assert_required_tables(connection)
    created_at = utc_now()
    source_rows = select_source_regions(connection, asset_id=asset_id, limit=limit)

    skipped: Counter[str] = Counter()
    source_kind_counts: Counter[str] = Counter()
    strategy_counts: Counter[str] = Counter()
    planned_counts: Counter[str] = Counter()
    inserted_counts: Counter[str] = Counter()
    planned = 0

    if not dry_run:
        connection.execute("BEGIN")
    try:
        for row in source_rows:
            plan, skip_reason, source_kind = build_plan_for_row(connection, row, created_at)
            if source_kind:
                source_kind_counts[source_kind] += 1
            if plan is None:
                skipped[skip_reason or "unknown_skip"] += 1
                continue
            strategy = str(plan["region_representation"]["representation_mode"])
            strategy_counts[strategy] += 1
            planned += 1
            planned_counts.update(count_plan_rows(plan))
            if not dry_run:
                inserted_counts.update(apply_plan(connection, plan))
        if not dry_run:
            connection.commit()
    except Exception:
        if not dry_run:
            connection.rollback()
        raise

    summary = {
        "mode": "dry_run" if dry_run else "apply",
        "source_regions_scanned": len(source_rows),
        "planned_region_representations": planned,
        "source_artifact_kind_counts": sorted_counter(source_kind_counts),
        "planned_strategy_counts": sorted_counter(strategy_counts),
        "planned_insert_rows": sorted_table_counts(planned_counts),
        "inserted_rows": sorted_table_counts(inserted_counts) if not dry_run else {},
        "skipped": sorted_counter(skipped),
    }
    return summary


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="canonical SQLite (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    parser.add_argument("--asset-id", help="Restrict backfill planning to one asset_id.")
    parser.add_argument("--limit", type=int, help="Maximum source regions to scan.")
    parser.add_argument("--summary-json", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Plan only. This is the default.")
    mode.add_argument("--apply", action="store_true", help="Apply inserts to the given database.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    database = (args.database or runtime_paths.canonical_database()).expanduser().resolve()
    dry_run = not bool(args.apply)
    try:
        with connect_database(database, dry_run=dry_run) as connection:
            summary = backfill(
                connection,
                dry_run=dry_run,
                asset_id=args.asset_id,
                limit=args.limit,
            )
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    summary["database"] = str(database)
    if args.summary_json:
        args.summary_json.parent.mkdir(parents=True, exist_ok=True)
        args.summary_json.write_text(json_text(summary) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
