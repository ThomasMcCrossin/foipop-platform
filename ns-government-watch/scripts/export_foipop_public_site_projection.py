#!/usr/bin/env python3
"""Export canonical FOIPOP rows into public-site D1/R2 projection artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from functools import lru_cache
from html import escape as html_escape
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402
import foipop_badge_honesty as badge_honesty  # noqa: E402
import foipop_dataset_projection as dataset_projection  # noqa: E402
GENERATED_AT = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
STRUCTURED_REGION_TYPES = {"table", "chart", "diagram", "form"}
STRUCTURED_FOLLOWUP_ACTIONS = {"run_crop_or_table_tool", "run_crop_or_diagram_tool"}
PROVISIONAL_REPRESENTATION_STATUSES = {"needs_local_tooling"}
PLACEHOLDER_SITE_BASE_URL = "https://ns-foi.example"
RENDERABLE_ARTIFACT_SPEC_KINDS = {
    "html_table_spec",
    "chart_spec",
    "hierarchy_diagram_spec",
}
SITEMAP_MAX_URLS = 50_000
DEFAULT_MIN_FREE_BYTES = 50 * 1024**3
PUBLIC_RELEASE_MANIFEST_VERSION = "1.2"


def json_text(value: Any) -> str:
    """Return the legacy stable JSON text used by existing release identity fields."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def canonical_json_text(value: Any) -> str:
    """Return canonical JSON: sorted UTF-8 keys and no insignificant space."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def compact_json_text(value: Any, *, max_bytes: int = 32768) -> str:
    text = value if isinstance(value, str) else json_text(value)
    payload = text.encode("utf-8")
    if len(payload) <= max_bytes:
        return text
    return json_text(
        {
            "d1_compacted": True,
            "original_byte_size": len(payload),
            "original_sha256": sha256_bytes(payload),
            "prefix": text[:4000],
        }
    )


def stable_id(prefix: str, *parts: Any) -> str:
    payload = "\x1f".join("" if part is None else str(part) for part in parts)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
    return f"{prefix}:{digest}"


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_text(value: str) -> str:
    return sha256_bytes(value.encode("utf-8"))


def sha256_file(path: Path) -> str:
    """Hash an input without loading a corpus-scale SQLite file into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def stable_sealed_content(
    *, canonical_database_sha256: str, scope_identity: str, site_base_url: str, schema_sha256: str,
    deployment_eligible: bool, output_profile: dict[str, Any],
) -> dict[str, Any]:
    """Return the non-circular generation contract used to name a release.

    Catalogue artifacts contain the generation timestamp, so it must participate
    in identity. The exporter digest distinguishes changed serialization code.
    Local paths and release-prefixed inventories remain excluded; the separate
    payload seal commits to the resulting bytes. This is not a content address.
    """
    return {
        "generated_at": GENERATED_AT,
        "exporter_sha256": sha256_file(Path(__file__)),
        "canonical_database_sha256": canonical_database_sha256,
        "manifest_version": PUBLIC_RELEASE_MANIFEST_VERSION,
        "projection": {
            "deployment_eligible": deployment_eligible,
            "output_profile": output_profile,
            "scope_identity": scope_identity,
            "site_base_url": site_base_url,
        },
        "schema_sha256": schema_sha256,
    }


def stable_output_profile(
    *, table_policy: dict[str, Any], hot_r2_only: bool,
    omit_page_text_layer_objects: bool, omit_search_chunk_objects: bool,
) -> dict[str, Any]:
    """Return the stable, path/time-free controls that change public output.

    The omission controls are deliberately effective values: enabling either
    raw flag while hot-R2-only is already enabled has no further output effect.
    """
    return {
        "hot_r2_only": hot_r2_only,
        "omit_page_text_layer_objects": hot_r2_only or omit_page_text_layer_objects,
        "omit_search_chunk_objects": hot_r2_only or omit_search_chunk_objects,
        "table_policy": {"decision": table_policy.get("decision", "candidate_only")},
    }


def release_id_for_sealed_content(content: dict[str, Any]) -> str:
    """Return a catalogue generation identity; the payload seal identifies bytes."""
    return f"foipop-release-{sha256_text(json_text(content))[:24]}"


def release_object_key(release_id: str, logical_key: str) -> str:
    key = logical_key.lstrip("/")
    prefix = f"releases/{release_id}/"
    if key.startswith(prefix):
        return key
    return prefix + key


def release_r2_inventory(output_dir: Path) -> list[dict[str, Any]]:
    root = output_dir / "r2_objects"
    inventory: list[dict[str, Any]] = []
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        payload = path.read_bytes()
        inventory.append(
            {
                "object_key": path.relative_to(root).as_posix(),
                "byte_size": len(payload),
                "sha256": sha256_bytes(payload),
            }
        )
    return inventory


def release_sentinel_payload(
    *, release_id: str, canonical_database_sha256: str, schema_sha256: str,
    sealed_payload_sha256: str, manifest_sha256: str,
) -> dict[str, str]:
    """Return the deliberately small, derived (never inventoried) R2 sentinel.

    The manifest seals only payload objects.  The sentinel is derived afterwards
    from five cross-store identity fields, keeping the digest graph acyclic:
    payload -> sealed payload -> manifest -> sentinel.
    """
    return {
        "canonical_database_sha256": canonical_database_sha256,
        "manifest_sha256": manifest_sha256,
        "release_id": release_id,
        "schema_sha256": schema_sha256,
        "sealed_payload_sha256": sealed_payload_sha256,
    }


def release_control_manifest(
    *,
    release_id: str,
    canonical_database_sha256: str,
    schema_sha256: str,
    sealed_payload_sha256: str,
    manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Return the compact cross-store identity document persisted in D1.

    D1 limits a row/string to 2 MB and an SQL statement to 100 KB. The full
    release manifest contains the complete D1/R2 inventories and can exceed
    both limits, so v1.2 commits to that inventory through sealed_payload_sha256
    while keeping the D1 readiness row deliberately small.
    """
    control = {
        "canonical_database": {"sha256": canonical_database_sha256},
        "manifest_version": PUBLIC_RELEASE_MANIFEST_VERSION,
        "release_id": release_id,
        "schema": {"sha256": schema_sha256},
        "sealed_payload_sha256": sealed_payload_sha256,
    }
    if manifest_sha256 is not None:
        control["manifest_sha256"] = manifest_sha256
    return control


def jsonl_inventory(jsonl_dir: Path, *, exclude: set[str] | None = None) -> list[dict[str, Any]]:
    excluded = exclude or set()
    rows: list[dict[str, Any]] = []
    for path in sorted(jsonl_dir.glob("*.jsonl")):
        if path.stem in excluded:
            continue
        with path.open("rb") as handle:
            line_count = sum(1 for line in handle if line.strip())
        rows.append({"table": path.stem, "row_count": line_count, "sha256": sha256_file(path)})
    return rows


def compact_d1_text(value: Any, *, max_bytes: int = 16000) -> tuple[Any, dict[str, Any] | None]:
    if value is None:
        return None, None
    text = str(value)
    payload = text.encode("utf-8")
    if len(payload) <= max_bytes:
        return text, None
    marker = "\n\n[Public D1 preview truncated; full text remains in canonical source exports.]"
    marker_bytes = marker.encode("utf-8")
    prefix_budget = max(0, max_bytes - len(marker_bytes))
    preview = payload[:prefix_budget].decode("utf-8", "ignore").rstrip() + marker
    return preview, {
        "d1_compacted": True,
        "original_byte_size": len(payload),
        "original_sha256": sha256_bytes(payload),
        "preview_byte_size": len(preview.encode("utf-8")),
    }


def now_utc() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_json(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


@lru_cache(maxsize=1)
def public_schema_columns() -> dict[str, set[str]]:
    """Return the public projection's accepted columns from its schema."""
    connection = sqlite3.connect(":memory:")
    try:
        connection.executescript((ROOT / "schema" / "public_d1.sql").read_text(encoding="utf-8"))
        return {
            table: {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}
            for table in (
                "table_columns", "table_rows", "table_cells", "chart_axes", "chart_series",
                "chart_datapoints", "diagram_nodes", "diagram_edges",
            )
        }
    finally:
        connection.close()


def public_structured_row(row: sqlite3.Row, table: str) -> dict[str, Any]:
    allowed = public_schema_columns()[table]
    return {key: row[key] for key in row.keys() if key in allowed}
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def candidate_witness_row(row: sqlite3.Row) -> bool:
    """True when a typed artifact or child declares an unverified recovery."""
    for column in ("provenance_json", "raw_json"):
        try:
            payload = parse_json(row[column], {})
        except (IndexError, KeyError):
            continue
        if isinstance(payload, dict) and payload.get("candidate_witness") is True:
            return True
    return False


def document_id(asset_id: str) -> str:
    return f"foipop:{asset_id}"


def canonical_record_route(asset_id: str) -> str:
    return f"/records/{asset_id}"


def canonical_record_markdown_route(asset_id: str) -> str:
    return f"/records/{asset_id}.md"


def canonical_record_text_route(asset_id: str) -> str:
    return f"/records/{asset_id}.txt"


def canonical_record_json_route(asset_id: str) -> str:
    return f"/records/{asset_id}.json"


def public_url(site_base_url: str, route: str) -> str:
    return f"{site_base_url.rstrip('/')}/{route.lstrip('/')}"


def validate_site_base_url(site_base_url: str | None) -> str:
    value = str(site_base_url or "").strip().rstrip("/")
    if not value:
        raise ValueError("--site-base-url is required for public-site projection exports")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("--site-base-url must be an absolute http(s) URL")
    if parsed.query or parsed.fragment:
        raise ValueError("--site-base-url must not include a query string or fragment")
    if value == PLACEHOLDER_SITE_BASE_URL or parsed.netloc.lower() == "ns-foi.example":
        raise ValueError(
            "--site-base-url must be a real public origin, not the placeholder "
            f"{PLACEHOLDER_SITE_BASE_URL}"
        )
    return value


def canonical_page_anchor(page_number: int) -> str:
    return f"p{page_number:04d}"


def d1_text_source(value: str | None) -> str:
    if value in {"embedded_text", "ocr", "vision", "manual", "mixed"}:
        return str(value)
    if value in {"foipop_broad_calibration_agent_gold_v1", "visible_redactions_public_text"}:
        return "vision"
    if value in {"pdftotext_layout"}:
        return "embedded_text"
    if value in {"tesseract_tsv_text"}:
        return "ocr"
    return "unknown"


def layer_type(row: sqlite3.Row) -> str:
    raw = parse_json(row["raw_json"], {})
    staging_fields = raw.get("staging_fields") if isinstance(raw, dict) else {}
    staged = staging_fields.get("layer_type") if isinstance(staging_fields, dict) else None
    if staged in {"embedded_text", "ocr_tesseract", "vision_cleanup", "focused_vision", "summary"}:
        return str(staged)
    source = str(row["text_source"])
    if source == "embedded_text":
        return "embedded_text"
    if source in {"ocr", "tesseract_tsv_text"}:
        return "ocr_tesseract"
    if source in {"visible_redactions_public_text"}:
        return "vision_cleanup"
    if source in {"foipop_broad_calibration_agent_gold_v1"}:
        return "focused_vision"
    if source in {"pdftotext_layout"}:
        return "embedded_text"
    return "summary"


def text_sha(row: sqlite3.Row) -> str:
    raw = parse_json(row["raw_json"], {})
    staging_fields = raw.get("staging_fields") if isinstance(raw, dict) else {}
    staged = staging_fields.get("text_sha256") if isinstance(staging_fields, dict) else None
    return str(staged or sha256_text(str(row["text"] or "")))


def snippet(text: str, limit: int = 480) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "..."


def count_words(text: str) -> int:
    return len([part for part in text.split() if part.strip()])


def confidence_bucket(*, text_row: sqlite3.Row, page_row: sqlite3.Row, classification: sqlite3.Row | None) -> str:
    warning = str(classification["public_warning"]) if classification else "none"
    ocr_quality = str(classification["ocr_quality"]) if classification else "unknown"
    if warning == "visual_check_needed":
        return "low"
    if ocr_quality in {"embedded_exact", "good_ocr", "usable_ocr"} and int(page_row["needs_vision_pass"] or 0) == 0:
        return "medium"
    if ocr_quality == "unusable_ocr":
        return "unusable"
    return "unknown"


def cleanup_status(classification: sqlite3.Row | None) -> str:
    if not classification or int(classification["needs_cleanup"] or 0) == 0:
        return "not_needed"
    if str(classification["recommended_next_action"]) in {"full_cleanup", "focused_vision", "vision_triage"}:
        return "candidate"
    return "not_needed"


def cleanup_priority(classification: sqlite3.Row | None) -> int:
    if not classification or int(classification["needs_cleanup"] or 0) == 0:
        return 0
    unit = str(classification["cleanup_unit"])
    if unit in {"table", "figure", "region"}:
        return 70
    if unit == "page":
        return 50
    if unit == "document_context":
        return 40
    return 10


def public_page_text_review_status(value: Any) -> str:
    if value in {"candidate", "reviewed_source", "source_confirmed", "rejected", "superseded"}:
        return str(value)
    if value in {"promoted_gold", "promoted_partial_gold"}:
        return "source_confirmed"
    return "candidate"


def public_page_text_provenance(row: sqlite3.Row) -> str:
    """Keep reader provenance explicit without promoting D1 to the research store."""
    provenance = parse_json(row["provenance_json"], {})
    if not isinstance(provenance, dict):
        provenance = {}
    review_status = public_page_text_review_status(row["review_status"])
    if row["engine"]:
        provenance.setdefault("source_engine", row["engine"])
    if row["model"]:
        provenance.setdefault("source_model", row["model"])
    provenance.setdefault("transformation", layer_type(row))
    return compact_json_text(provenance)


def redaction_facts(region_raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a stored redaction region's raw_json for badge_honesty."""
    codes = region_raw.get("codes") or region_raw.get("exemption_codes") or []
    return {
        "redaction_kind": region_raw.get("kind") or region_raw.get("redaction_kind"),
        "codes": codes if isinstance(codes, list) else [codes],
        "visible_marker_text": str(region_raw.get("visible_marker_text") or ""),
        "bbox": region_raw.get("bbox"),
    }


def page_badge_honesty(page_row: Any, primary_text: Any, regions: Any) -> dict[str, Any]:
    """Deterministic badge/redaction honesty verdict for one exported page (#152)."""
    row = primary_text if primary_text else page_row
    text = str(row["text"] or "")
    source = str(row["text_source"] or "")
    redactions = []
    for region in regions or []:
        if region["region_type"] != "redaction" or region["review_status"] in {"rejected", "superseded"}:
            continue
        raw = parse_json(region["raw_json"], {})
        redactions.append(redaction_facts(raw if isinstance(raw, dict) else {}))
    page_keys = set(page_row.keys()) if hasattr(page_row, "keys") else set()
    return badge_honesty.assess_page(
        text,
        text_source=source,
        redactions=redactions,
        has_images=page_row["has_images"],
        has_figure=page_row["has_figure"],
        needs_vision_pass=page_row["needs_vision_pass"],
        mean_conf=page_row["mean_conf"] if "mean_conf" in page_keys else None,
        low_conf_fraction=page_row["low_conf_fraction"] if "low_conf_fraction" in page_keys else None,
    )


def public_badge_honesty(honesty: dict[str, Any]) -> dict[str, Any]:
    return {
        "version": honesty["version"],
        "warnings": honesty["warnings"],
        "prefer_scan_default": honesty["prefer_scan_default"],
        "quality_note": honesty["quality_note"],
        "earns_top_badge": honesty["earns_top_badge"],
    }


def public_region_review_status(value: Any) -> str:
    if value in {"candidate", "reviewed", "rejected", "superseded"}:
        return str(value)
    if value in {"promoted_gold", "promoted_partial_gold", "source_confirmed", "reviewed_source"}:
        return "reviewed"
    return "candidate"


def choose_primary_text(text_rows: list[sqlite3.Row], page_row: sqlite3.Row) -> sqlite3.Row | None:
    if not text_rows:
        return None
    page_source = page_row["text_source"]
    for row in text_rows:
        if row["text_source"] == page_source:
            return row
    preferred_sources = [
        "embedded_text",
        "ocr",
        "foipop_broad_calibration_agent_gold_v1",
        "pdftotext_layout",
        "visible_redactions_public_text",
        "tesseract_tsv_text",
    ]
    by_source = {str(row["text_source"]): row for row in text_rows if row["text"]}
    for source in preferred_sources:
        if source in by_source:
            return by_source[source]
    return max(text_rows, key=lambda row: len(str(row["text"] or "")))


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json_text(row) + "\n")


def write_jsonl_with_artifact_validation(
    path: Path,
    table_name: str,
    rows: Any,
    artifact_object_ids: set[str],
) -> int:
    nulled = 0
    fields = ARTIFACT_REFERENCE_FIELDS_BY_TABLE.get(table_name, [])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            for field in fields:
                value = row.get(field)
                if value is not None and str(value) not in artifact_object_ids:
                    row[field] = None
                    nulled += 1
            handle.write(json_text(row) + "\n")
    return nulled


def write_object(output_dir: Path, object_key: str, body: str | bytes) -> dict[str, Any]:
    path = output_dir / "r2_objects" / object_key
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = body if isinstance(body, bytes) else body.encode("utf-8")
    path.write_bytes(payload)
    return {
        "byte_size": len(payload),
        "sha256": sha256_bytes(payload),
        "local_path": str(path),
    }


def write_jsonl_object(output_dir: Path, object_key: str, rows: Any) -> dict[str, Any]:
    """Write an R2 JSONL object incrementally without constructing its full body."""
    path = output_dir / "r2_objects" / object_key
    path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    byte_size = 0
    with path.open("wb") as handle:
        for row in rows:
            payload = (json_text(row) + "\n").encode("utf-8")
            handle.write(payload)
            digest.update(payload)
            byte_size += len(payload)
    return {
        "byte_size": byte_size,
        "sha256": digest.hexdigest(),
        "local_path": str(path),
    }


def count_r2_object_files(output_dir: Path) -> int:
    r2_dir = output_dir / "r2_objects"
    if not r2_dir.exists():
        return 0
    return sum(1 for path in r2_dir.rglob("*") if path.is_file())


def safe_object_key_part(value: str) -> str:
    safe = "".join(ch if ch.isascii() and (ch.isalnum() or ch in {"-", "_"}) else "_" for ch in value)
    return safe[:160].strip("_") or "artifact"


def html_text(value: Any) -> str:
    return html_escape("" if value is None else str(value), quote=True)


def first_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def list_items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def render_notes_list(title: str, items: Any) -> str:
    values = [item for item in list_items(items) if str(item).strip()]
    if not values:
        return ""
    body = "".join(f"<li>{html_text(item)}</li>" for item in values)
    return f"<section><h3>{html_text(title)}</h3><ul>{body}</ul></section>"


def render_html_table_spec(spec: dict[str, Any]) -> str:
    title = first_text(spec.get("title"), "Reproduced table")
    columns = [str(column) for column in list_items(spec.get("columns"))]
    rows = [row for row in list_items(spec.get("rows")) if isinstance(row, dict)]
    has_row_labels = any(str(row.get("label") or "").strip() for row in rows)
    head_cells = ["<th scope=\"col\">Row</th>"] if has_row_labels else []
    head_cells.extend(f"<th scope=\"col\">{html_text(column)}</th>" for column in columns)
    if not head_cells:
        head_cells.append("<th scope=\"col\">Visible value</th>")
    body_rows: list[str] = []
    for row in rows:
        values = [str(value) for value in list_items(row.get("values"))]
        if not values:
            values = [""]
        cells: list[str] = []
        if has_row_labels:
            cells.append(f"<th scope=\"row\">{html_text(row.get('label'))}</th>")
        cells.extend(f"<td>{html_text(value)}</td>" for value in values)
        row_attrs = " data-uncertain=\"true\"" if row.get("uncertain") else ""
        body_rows.append(f"<tr{row_attrs}>{''.join(cells)}</tr>")
    if not body_rows:
        body_rows.append("<tr><td>No machine-readable rows were available.</td></tr>")
    notes = render_notes_list("Redactions", spec.get("redactions"))
    notes += render_notes_list("Unreadable cells or regions", spec.get("unreadable"))
    return (
        "<figure class=\"foipop-region foipop-table\" data-artifact-kind=\"html_table_spec\">"
        f"<figcaption>{html_text(title)}</figcaption>"
        "<table>"
        f"<thead><tr>{''.join(head_cells)}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table>"
        f"{notes}"
        "</figure>\n"
    )


def render_chart_spec(spec: dict[str, Any]) -> str:
    title = first_text(spec.get("title"), "Reproduced chart data")
    x_axis = spec.get("x_axis") if isinstance(spec.get("x_axis"), dict) else {}
    y_axis = spec.get("y_axis") if isinstance(spec.get("y_axis"), dict) else {}
    series = [item for item in list_items(spec.get("series")) if isinstance(item, dict)]
    rows: list[str] = []
    for item in series:
        values = item.get("points") if item.get("points") else item.get("values")
        value_text = ", ".join(html_text(value) for value in list_items(values))
        rows.append(
            "<tr>"
            f"<th scope=\"row\">{html_text(item.get('label'))}</th>"
            f"<td>{value_text or 'Not machine-readable'}</td>"
            f"<td>{html_text(item.get('values_are_exact'))}</td>"
            "</tr>"
        )
    if not rows:
        rows.append("<tr><td colspan=\"3\">No exact chart values were machine-readable.</td></tr>")
    notes = render_notes_list("Legend", spec.get("legend"))
    notes += render_notes_list("Unreadable values or regions", spec.get("unreadable"))
    return (
        "<figure class=\"foipop-region foipop-chart\" data-artifact-kind=\"chart_spec\">"
        f"<figcaption>{html_text(title)}</figcaption>"
        "<dl>"
        f"<dt>Chart type</dt><dd>{html_text(spec.get('chart_type'))}</dd>"
        f"<dt>X axis</dt><dd>{html_text(x_axis.get('label'))}</dd>"
        f"<dt>Y axis</dt><dd>{html_text(y_axis.get('label'))}</dd>"
        "</dl>"
        "<table>"
        "<thead><tr><th scope=\"col\">Series</th><th scope=\"col\">Visible values</th>"
        "<th scope=\"col\">Exact values</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table>"
        f"{notes}"
        "</figure>\n"
    )


def hierarchy_node_label(node: dict[str, Any]) -> str:
    lines = [str(line).strip() for line in list_items(node.get("text_lines")) if str(line).strip()]
    return " / ".join(lines) or first_text(node.get("role"), node.get("unit"), node.get("person"), node.get("id"))


def render_hierarchy_children(
    node_id: str,
    nodes_by_id: dict[str, dict[str, Any]],
    children_by_parent: dict[str, list[str]],
    seen: set[str],
) -> str:
    if node_id in seen:
        return ""
    seen.add(node_id)
    node = nodes_by_id[node_id]
    details = []
    for key in ("role", "unit", "person", "status"):
        if node.get(key):
            details.append(f"<span data-field=\"{html_text(key)}\">{html_text(node.get(key))}</span>")
    child_items = "".join(
        render_hierarchy_children(child_id, nodes_by_id, children_by_parent, seen)
        for child_id in children_by_parent.get(node_id, [])
        if child_id in nodes_by_id
    )
    child_list = f"<ol>{child_items}</ol>" if child_items else ""
    return (
        "<li>"
        f"<div class=\"foipop-hierarchy-node\"><strong>{html_text(hierarchy_node_label(node))}</strong>"
        f"{''.join(details)}</div>"
        f"{child_list}"
        "</li>"
    )


def render_hierarchy_diagram_spec(spec: dict[str, Any]) -> str:
    title = first_text(spec.get("title"), "Reproduced hierarchy")
    nodes = [node for node in list_items(spec.get("nodes")) if isinstance(node, dict) and node.get("id")]
    edges = [edge for edge in list_items(spec.get("edges")) if isinstance(edge, dict)]
    nodes_by_id = {str(node["id"]): node for node in nodes}
    children_by_parent: dict[str, list[str]] = {}
    child_ids: set[str] = set()
    for edge in edges:
        parent = str(edge.get("from") or "")
        child = str(edge.get("to") or "")
        if parent in nodes_by_id and child in nodes_by_id:
            children_by_parent.setdefault(parent, []).append(child)
            child_ids.add(child)
    roots = [node_id for node_id in nodes_by_id if node_id not in child_ids] or list(nodes_by_id)
    hierarchy = "".join(
        render_hierarchy_children(node_id, nodes_by_id, children_by_parent, set())
        for node_id in roots
    )
    edge_rows = "".join(
        "<tr>"
        f"<td>{html_text(edge.get('from'))}</td>"
        f"<td>{html_text(edge.get('to'))}</td>"
        f"<td>{html_text(edge.get('relation'))}</td>"
        "</tr>"
        for edge in edges
    )
    notes = render_notes_list("Unreadable nodes or connectors", spec.get("unreadable"))
    notes += render_notes_list("Quality limits", spec.get("quality_limits"))
    if not hierarchy:
        hierarchy = "<li>No machine-readable hierarchy nodes were available.</li>"
    if not edge_rows:
        edge_rows = "<tr><td colspan=\"3\">No visible connectors were encoded.</td></tr>"
    return (
        "<figure class=\"foipop-region foipop-hierarchy\" data-artifact-kind=\"hierarchy_diagram_spec\">"
        f"<figcaption>{html_text(title)}</figcaption>"
        f"<ol>{hierarchy}</ol>"
        "<table>"
        "<thead><tr><th scope=\"col\">From</th><th scope=\"col\">To</th>"
        "<th scope=\"col\">Relation</th></tr></thead>"
        f"<tbody>{edge_rows}</tbody>"
        "</table>"
        f"{notes}"
        "</figure>\n"
    )


def render_artifact_spec_html(spec: dict[str, Any]) -> str | None:
    kind = spec.get("kind")
    if kind == "html_table_spec":
        return render_html_table_spec(spec)
    if kind == "chart_spec":
        return render_chart_spec(spec)
    if kind == "hierarchy_diagram_spec":
        return render_hierarchy_diagram_spec(spec)
    return None


def artifact_row(
    *,
    object_id: str,
    object_key: str,
    content_type: str,
    file_info: dict[str, Any],
    batch_id: str,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    return {
        "object_id": object_id,
        "storage_provider": "r2",
        "object_key": object_key,
        "content_type": content_type,
        "byte_size": file_info["byte_size"],
        "sha256": file_info["sha256"],
        "etag": None,
        "source_url": None,
        "generated_by_batch_id": batch_id,
        "created_at": GENERATED_AT,
        "metadata_json": json_text(metadata),
    }


def site_export_row(
    *,
    export_type: str,
    route: str,
    object_id: str,
    file_info: dict[str, Any],
    batch_id: str,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    return {
        "site_export_id": stable_id("site-export", batch_id, export_type, route, object_id),
        "export_type": export_type,
        "route": route,
        "object_id": object_id,
        "generated_at": GENERATED_AT,
        "source_batch_id": batch_id,
        "sha256": file_info["sha256"],
        "raw_json": json_text(metadata),
    }


def local_artifact_row(public_row: dict[str, Any]) -> dict[str, Any]:
    return {
        "object_id": public_row["object_id"],
        "storage_provider": public_row["storage_provider"],
        "object_key": public_row["object_key"],
        "content_type": public_row["content_type"],
        "byte_size": public_row["byte_size"],
        "sha256": public_row["sha256"],
        "etag": public_row["etag"],
        "source_url": public_row["source_url"],
        "created_at": public_row["created_at"],
        "metadata_json": public_row["metadata_json"],
    }


def page_export_warnings(page_row: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    review_status = page_row.get("primary_text_review_status")
    if review_status in {"rejected", "superseded"}:
        warnings.append(f"primary_text_{review_status}")
    if page_row["text_source_primary"] == "ocr":
        warnings.append("ocr_text")
    if int(page_row["needs_vision_pass"] or 0) == 1:
        warnings.append("vision_needed")
    if int(page_row["render_failed"] or 0) == 1:
        warnings.append("render_failed")
    if page_row["public_warning"] != "none":
        warnings.append(str(page_row["public_warning"]))
    if page_row["ocr_quality"] in {"weak_ocr", "unusable_ocr"}:
        warnings.append(str(page_row["ocr_quality"]))
    return sorted(set(warnings))


RETIRED_WARNING_VALUES = frozenset({"ocr_not_quote_safe", "ai_assisted_not_quote_safe"})


def public_warning_label(value: str) -> str:
    """Name a retired warning value for public output. For labels only, never record text."""
    return "extraction_uncertainty" if value in RETIRED_WARNING_VALUES else value


def public_page_labels(page: dict[str, Any]) -> dict[str, Any]:
    """A copy of one record-export page with its warning labels translated."""
    return {
        **page,
        "public_warning": public_warning_label(page["public_warning"]),
        "export_warnings": sorted({public_warning_label(w) for w in page["export_warnings"]}),
    }


def public_facet_rows(facet_counts: list[dict[str, Any]], batch_id: str) -> list[dict[str, Any]]:
    """Facet rows for the public snapshot; retired warning values merge into one row."""
    rows: dict[str, dict[str, Any]] = {}
    for row in facet_counts:
        if row["facet_name"] == "public_warning" and row["facet_value"] in RETIRED_WARNING_VALUES:
            value = public_warning_label(row["facet_value"])
            facet_id = stable_id("facet-count", batch_id, row["facet_name"], value, row["route_scope"])
            count = row["result_count"] + rows.get(facet_id, {}).get("result_count", 0)
            row = {**row, "facet_count_id": facet_id, "facet_value": value, "result_count": count}
        rows[row["facet_count_id"]] = row
    return sorted(rows.values(), key=lambda row: row["facet_count_id"])


PROPOSED_DATE_FORMATS = ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y")


def proposed_canonical_date(value: Any) -> dict[str, Any]:
    """Reference implementation for the proposed date normalisation.

    Not wired into the projection. The public export contract records the
    proposal and its measured population; the owner authorises any migration.
    Recognised formats become ``YYYY-MM-DD``. The catalogue's ``MM/DD/YYYY``
    strings are read as month/day/year to match the legacy sort, and the
    original string is always preserved. Anything else is reported as unknown
    rather than guessed.
    """
    if value is None or not str(value).strip():
        return {"original": value, "canonical": None, "status": "absent"}
    original = str(value).strip()
    text = original
    if len(text) >= 19 and text[4] == "-" and text[10] in {"T", " "}:
        text = text[:10]
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d").date()
        return {"original": original, "canonical": parsed.isoformat(), "status": "parsed"}
    except ValueError:
        pass
    for date_format in PROPOSED_DATE_FORMATS[1:]:
        try:
            parsed = datetime.strptime(text, date_format).date()
        except ValueError:
            continue
        return {"original": original, "canonical": parsed.isoformat(), "status": "parsed"}
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if match:
        month, day, year = (int(part) for part in match.groups())
        if 1 <= month <= 12 and 1 <= day <= 31:
            try:
                parsed = datetime(year, month, day).date()
            except ValueError:
                return {"original": original, "canonical": None, "status": "unknown"}
            return {"original": original, "canonical": parsed.isoformat(), "status": "parsed"}
    return {"original": original, "canonical": None, "status": "unknown"}


def record_citation(document: dict[str, Any], *, site_base_url: str) -> str:
    """A suggested citation assembled only from fields already in the record."""
    asset_id = str(document["asset_id"])
    parts = [str(document.get("title") or asset_id)]
    if document.get("request_number"):
        parts.append(f"request {document['request_number']}")
    if document.get("decision_maker_raw"):
        parts.append(str(document["decision_maker_raw"]))
    if document.get("publication_date"):
        parts.append(f"published {document['publication_date']}")
    url = public_url(site_base_url, canonical_record_route(asset_id))
    return f"{', '.join(parts)}. NS-FOI, {url}. Add the date you retrieved this record."


RETRIEVAL_GUIDANCE = (
    "Cite the release shown here and add the date you retrieved the record. "
    "Extracted text is a reading aid, not the government's wording: check the official "
    "source or PDF before quoting."
)


def record_json_export(
    *,
    document: dict[str, Any],
    pages: list[dict[str, Any]],
    site_base_url: str,
    release_id: str,
) -> str:
    asset_id = str(document["asset_id"])
    payload = {
        "schema_name": "foipop_public_record_export_v1",
        "generated_at": GENERATED_AT,
        "release_id": release_id,
        "canonical_url": public_url(site_base_url, canonical_record_route(asset_id)),
        "suggested_citation": record_citation(document, site_base_url=site_base_url),
        "retrieval_guidance": RETRIEVAL_GUIDANCE,
        "alternate_formats": {
            "html": canonical_record_route(asset_id),
            "markdown": canonical_record_markdown_route(asset_id),
            "text": canonical_record_text_route(asset_id),
            "json": canonical_record_json_route(asset_id),
        },
        "document": document,
        "pages": pages,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def record_markdown_export(
    *, document: dict[str, Any], pages: list[dict[str, Any]], site_base_url: str, release_id: str
) -> str:
    asset_id = str(document["asset_id"])
    front_matter = {
        "asset_id": asset_id,
        "release_id": release_id,
        "request_number": document.get("request_number"),
        "title": document.get("title"),
        "source_family": document.get("source_family"),
        "source_type": document.get("source_type"),
        "decision_maker": document.get("decision_maker_raw"),
        "canonical_route": canonical_record_route(asset_id),
        "json_route": canonical_record_json_route(asset_id),
        "text_route": canonical_record_text_route(asset_id),
        "official_source_url": document.get("official_source_url"),
        "official_pdf_url": document.get("official_pdf_url"),
        "catalog_permalink": document.get("catalog_permalink"),
        "page_count": document.get("page_count"),
        "pages_needing_vision": document.get("pages_needing_vision"),
    }
    lines = ["---"]
    for key, value in front_matter.items():
        lines.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    lines.extend(["---", "", f"# {document.get('title') or asset_id}", ""])
    if document.get("description"):
        lines.extend([str(document["description"]), ""])
    lines.extend(
        [
            f"- Canonical route: `{canonical_record_route(asset_id)}`",
            f"- JSON: `{canonical_record_json_route(asset_id)}`",
            f"- Plain text: `{canonical_record_text_route(asset_id)}`",
        ]
    )
    if document.get("official_source_url"):
        lines.append(f"- Official source: {document['official_source_url']}")
    if document.get("official_pdf_url"):
        lines.append(f"- Official PDF: {document['official_pdf_url']}")
    if not document.get("official_source_url") and not document.get("official_pdf_url"):
        lines.append("- Official source: not yet present in catalog metadata (metadata debt)")
        if document.get("catalog_permalink"):
            lines.append(f"- Catalog entry: {document['catalog_permalink']}")
    lines.extend(
        [
            "",
            f"Suggested citation: {record_citation(document, site_base_url=site_base_url)}",
            RETRIEVAL_GUIDANCE,
        ]
    )
    lines.extend(["", "## Pages", ""])
    for page in pages:
        page_number = int(page["page_number"])
        lines.extend(
            [
                f"### Page {page_number:04d}",
                "",
                f"- Page ID: `{page['page_id']}`",
                f"- Text source: `{page['text_source_primary']}`",
                f"- OCR quality: `{page['ocr_quality']}`",
                f"- Public warning: `{page['public_warning']}`",
            ]
        )
        if page.get("export_warnings"):
            lines.append(f"- Export warnings: `{', '.join(page['export_warnings'])}`")
        if page.get("image_descriptions"):
            lines.extend(["", "Image descriptions:"])
            for description in page["image_descriptions"]:
                lines.append(f"- {description['alt_text']}")
        lines.extend(["", "```text", str(page.get("text") or ""), "```", ""])
    return "\n".join(lines).rstrip() + "\n"


def record_text_export(
    *, document: dict[str, Any], pages: list[dict[str, Any]], site_base_url: str, release_id: str
) -> str:
    asset_id = str(document["asset_id"])
    lines = [
        f"asset_id: {asset_id}",
        f"release_id: {release_id}",
        f"request_number: {document.get('request_number') or ''}",
        f"title: {document.get('title') or ''}",
        f"canonical_route: {canonical_record_route(asset_id)}",
        f"official_source_url: {document.get('official_source_url') or ''}",
        f"official_pdf_url: {document.get('official_pdf_url') or ''}",
        f"catalog_permalink: {document.get('catalog_permalink') or ''}",
        f"suggested_citation: {record_citation(document, site_base_url=site_base_url)}",
        f"retrieval_guidance: {RETRIEVAL_GUIDANCE}",
        "",
    ]
    for page in pages:
        lines.append(
            "===== PAGE "
            f"{int(page['page_number']):04d} | page_id={page['page_id']} | "
            f"source={page['text_source_primary']} | "
            f"warnings={','.join(page.get('export_warnings') or [])} ====="
        )
        if page.get("image_descriptions"):
            lines.append("image_descriptions:")
            for description in page["image_descriptions"]:
                lines.append(f"- {description['alt_text']}")
        lines.append(str(page.get("text") or ""))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def record_html_export(
    *,
    document: dict[str, Any],
    pages: list[dict[str, Any]],
    site_base_url: str,
    release_id: str,
) -> str:
    asset_id = str(document["asset_id"])
    title = str(document.get("title") or asset_id)
    canonical = public_url(site_base_url, canonical_record_route(asset_id))
    official_links: list[str] = []
    if document.get("official_source_url"):
        official_links.append(
            f'<a rel="external" href="{html_escape(str(document["official_source_url"]))}">Official source page</a>'
        )
    if document.get("official_pdf_url"):
        official_links.append(
            f'<a rel="external" href="{html_escape(str(document["official_pdf_url"]))}">Official PDF</a>'
        )
    if not official_links and document.get("catalog_permalink"):
        official_links.append(
            f'<a rel="external" href="{html_escape(str(document["catalog_permalink"]))}">Catalog entry</a>'
        )
    official_links_html = (
        " | ".join(official_links)
        if official_links
        else "Official source link is not currently available in the catalog metadata (metadata debt)."
    )
    rows = [
        ("Request number", document.get("request_number")),
        ("Decision maker", document.get("decision_maker_raw")),
        ("Source type", document.get("source_type")),
        ("Publication date", document.get("publication_date")),
        ("Date closed", document.get("date_closed")),
        ("Official source", document.get("official_source_url")),
        ("Official PDF", document.get("official_pdf_url")),
        ("Catalog entry", document.get("catalog_permalink")),
    ]
    metadata_html = "\n".join(
        f"<dt>{html_escape(label)}</dt><dd>{html_escape(str(value or ''))}</dd>"
        for label, value in rows
        if value
    )
    page_html: list[str] = []
    for page in pages:
        page_number = int(page["page_number"])
        warning_text = ", ".join(page.get("export_warnings") or [])
        descriptions = "".join(
            f"<li>{html_escape(str(description['alt_text']))}</li>"
            for description in page.get("image_descriptions", [])
        )
        descriptions_html = f"<ul>{descriptions}</ul>" if descriptions else ""
        warning_html = (
            f"<p><strong>Extraction warning:</strong> {html_escape(warning_text)}</p>"
            if warning_text
            else ""
        )
        page_html.append(
            "\n".join(
                [
                    f'<section id="{html_escape(str(page["canonical_anchor"]))}">',
                    f"<h2>Page {page_number:04d}</h2>",
                    "<dl>",
                    f"<dt>Page ID</dt><dd>{html_escape(str(page['page_id']))}</dd>",
                    f"<dt>Text source</dt><dd>{html_escape(str(page['text_source_primary']))}</dd>",
                    f"<dt>OCR quality</dt><dd>{html_escape(str(page['ocr_quality']))}</dd>",
                    "</dl>",
                    warning_html,
                    descriptions_html,
                    f"<pre>{html_escape(str(page.get('text') or ''))}</pre>",
                    "</section>",
                ]
            )
        )
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{html_escape(title)}</title>\n"
        f'  <link rel="canonical" href="{html_escape(canonical)}">\n'
        f'  <link rel="alternate" type="text/markdown" href="{html_escape(canonical_record_markdown_route(asset_id))}">\n'
        f'  <link rel="alternate" type="text/plain" href="{html_escape(canonical_record_text_route(asset_id))}">\n'
        f'  <link rel="alternate" type="application/json" href="{html_escape(canonical_record_json_route(asset_id))}">\n'
        "</head>\n"
        "<body>\n"
        "<main>\n"
        "<article>\n"
        f"<h1>{html_escape(title)}</h1>\n"
        "<p><strong>Source notice:</strong> NS-FOI is a research, search, and accessibility layer. "
        "Review the linked official record before relying on extracted or agent-produced representations.</p>\n"
        f"<p>{official_links_html}</p>\n"
        f"<p>{html_escape(str(document.get('description') or ''))}</p>\n"
        '<section class="downloads" aria-label="Download and cite">\n'
        "<h2>Download and cite</h2>\n"
        "<ul>\n"
        f'<li><a href="{html_escape(canonical_record_markdown_route(asset_id))}">Markdown</a></li>\n'
        f'<li><a href="{html_escape(canonical_record_text_route(asset_id))}">Plain text</a></li>\n'
        f'<li><a href="{html_escape(canonical_record_json_route(asset_id))}">JSON (schema foipop_public_record_export_v1)</a></li>\n'
        + (
            f'<li><a rel="external" href="{html_escape(str(document["official_pdf_url"]))}">Original PDF</a></li>\n'
            if document.get("official_pdf_url")
            else ""
        )
        + "</ul>\n"
        f'<p class="citation">Suggested citation: {html_escape(record_citation(document, site_base_url=site_base_url))}</p>\n'
        f'<p class="release-identity">Release <code>{html_escape(release_id)}</code>. {html_escape(RETRIEVAL_GUIDANCE)}</p>\n'
        "</section>\n"
        f"<dl>{metadata_html}</dl>\n"
        f"{''.join(page_html)}\n"
        "</article>\n"
        "</main>\n"
        "</body>\n"
        "</html>\n"
    )


def sitemap_xml(*, site_base_url: str, routes: list[str]) -> str:
    items = [
        "  <url>"
        f"<loc>{html_escape(public_url(site_base_url, route), quote=True)}</loc>"
        f"<lastmod>{GENERATED_AT[:10]}</lastmod>"
        "</url>"
        for route in routes
    ]
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(items)
        + "\n</urlset>\n"
    )


def sitemap_index_xml(*, site_base_url: str, sitemap_routes: list[str]) -> str:
    items = [
        "  <sitemap>"
        f"<loc>{html_escape(public_url(site_base_url, route), quote=True)}</loc>"
        f"<lastmod>{GENERATED_AT[:10]}</lastmod>"
        "</sitemap>"
        for route in sitemap_routes
    ]
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(items)
        + "\n</sitemapindex>\n"
    )


def robots_txt(*, site_base_url: str) -> str:
    return "\n".join(
        [
            "User-agent: *",
            "Allow: /",
            f"Sitemap: {public_url(site_base_url, '/sitemap.xml')}",
            "",
        ]
    )


def llms_txt(*, site_base_url: str, release_id: str) -> str:
    route = lambda path: public_url(site_base_url, path)
    return "\n".join(
        [
            "# Nova Scotia public records (NS-FOI)",
            "",
            "NS-FOI is a research copy of records released under Nova Scotia's",
            "freedom-of-information law (FOIPOP). It is not the official government source.",
            "Each record links to its official source page and PDF when the catalogue provides",
            "them. The text here can contain errors and gaps. Check the official source or PDF",
            "before you quote a record, and do not present this text as the government's wording.",
            "",
            "The site serves two kinds of record page, and their formats and schemas differ.",
            "Read the format you receive. The two JSON payloads do not match.",
            "",
            "## Catalogue records",
            "",
            f"- {route('/records/<asset_id>')} HTML reading page",
            f"- {route('/records/<asset_id>.md')} Markdown export",
            f"- {route('/records/<asset_id>.txt')} plain text export",
            f"- {route('/records/<asset_id>.json')} JSON export, schema foipop_public_record_export_v1",
            "  (document metadata, pages, warnings, release id, suggested citation)",
            "",
            "## New-reader records (a named release subset)",
            "",
            f"- {route('/records/<record_id>')} HTML reading page",
            f"- {route('/records/<record_id>.txt')} plain text export",
            f"- {route('/records/<record_id>.json')} rendered artifact, schema foipop.record-artifact/v1 (layout releases)",
            "  (earlier compact block releases used foipop.compact-record/v2. A record manifest is not this artifact)",
            f"- {route('/records/<record_id>/provenance.json')} evidence references",
            f"- {route('/api/records/<record_id>')} JSON metadata; includes the release_id",
            "Markdown is not offered for new-reader records.",
            "",
            "## Search",
            "",
            f"- {route('/records?q=<words>')} HTML results",
            f"- {route('/api/search?q=<words>&limit=25&offset=0')} JSON results",
            "Search terms match literally. Quotation marks, wildcards, AND, OR and minus signs are",
            "ordinary text, not operators. Each search row is a matching passage,",
            "not a whole record; several rows can belong to one record, and the two stores",
            "paginate separately. A response identifies the release it came from.",
            "",
            "## Other machine routes",
            "",
            f"- {route('/sitemap.xml')} record URLs",
            f"- {route('/records/facets.json')} available filter values with counts",
            f"- {route('/records/chunks.jsonl')} matching passages (one JSON object per line)",
            f"- {route('/robots.txt')} crawl rules",
            "",
            "## Downloads and citation",
            "",
            "Catalogue record pages list their formats under \"Download and cite\". New-reader pages",
            "use \"Download\" and \"Cite this record\". Suggested citation: title, request number,",
            "department, publication date, the record URL, and the date you retrieved it. Cite",
            "the release identity shown with the record or returned by the API. The catalogue",
            "JSON export carries release_id. The new-reader API returns release_id and the",
            "header x-foipop-artifact-version.",
            "",
            "## Release identity",
            "",
            f"This catalogue export was built as release {release_id}.",
            f"{RETRIEVAL_GUIDANCE}",
            "",
        ]
    )


def build_site_export_artifacts(
    *,
    output_dir: Path,
    artifact_objects: dict[str, dict[str, Any]],
    documents: list[dict[str, Any]],
    record_pages: dict[str, list[dict[str, Any]]],
    search_chunks: list[dict[str, Any]],
    facet_counts: list[dict[str, Any]],
    batch_id: str,
    site_base_url: str,
    release_id: str,
) -> list[dict[str, Any]]:
    site_exports: list[dict[str, Any]] = []

    def add_export(
        *,
        export_type: str,
        route: str,
        object_key: str,
        content_type: str,
        body: str,
        metadata: dict[str, Any],
    ) -> str:
        object_id = stable_id("artifact-object", "r2", object_key)
        file_info = write_object(output_dir, object_key, body)
        artifact_objects[object_id] = artifact_row(
            object_id=object_id,
            object_key=object_key,
            content_type=content_type,
            file_info=file_info,
            batch_id=batch_id,
            metadata=metadata,
        )
        site_exports.append(
            site_export_row(
                export_type=export_type,
                route=route,
                object_id=object_id,
                file_info=file_info,
                batch_id=batch_id,
                metadata=metadata,
            )
        )
        return object_id

    def add_jsonl_export(
        *,
        export_type: str,
        route: str,
        object_key: str,
        content_type: str,
        rows: Any,
        metadata: dict[str, Any],
    ) -> str:
        object_id = stable_id("artifact-object", "r2", object_key)
        file_info = write_jsonl_object(output_dir, object_key, rows)
        artifact_objects[object_id] = artifact_row(
            object_id=object_id,
            object_key=object_key,
            content_type=content_type,
            file_info=file_info,
            batch_id=batch_id,
            metadata=metadata,
        )
        site_exports.append(
            site_export_row(
                export_type=export_type,
                route=route,
                object_id=object_id,
                file_info=file_info,
                batch_id=batch_id,
                metadata=metadata,
            )
        )
        return object_id

    record_routes: list[str] = []
    for document in sorted(documents, key=lambda row: row["document_id"]):
        asset_id = str(document["asset_id"])
        pages = sorted(record_pages.get(asset_id, []), key=lambda row: int(row["page_number"]))
        record_routes.append(canonical_record_route(asset_id))
        html_object_id = add_export(
            export_type="record_html",
            route=canonical_record_route(asset_id),
            object_key=f"records/{asset_id}/index.html",
            content_type="text/html; charset=utf-8",
            body=record_html_export(document=document, pages=pages, site_base_url=site_base_url, release_id=release_id),
            metadata={"asset_id": asset_id, "artifact_role": "record_html"},
        )
        markdown_object_id = add_export(
            export_type="record_md",
            route=canonical_record_markdown_route(asset_id),
            object_key=f"records/{asset_id}/index.md",
            content_type="text/markdown; charset=utf-8",
            body=record_markdown_export(document=document, pages=pages, site_base_url=site_base_url, release_id=release_id),
            metadata={"asset_id": asset_id, "artifact_role": "record_md"},
        )
        text_object_id = add_export(
            export_type="record_txt",
            route=canonical_record_text_route(asset_id),
            object_key=f"records/{asset_id}/text.txt",
            content_type="text/plain; charset=utf-8",
            body=record_text_export(document=document, pages=pages, site_base_url=site_base_url, release_id=release_id),
            metadata={"asset_id": asset_id, "artifact_role": "record_txt"},
        )
        json_object_id = add_export(
            export_type="record_json",
            route=canonical_record_json_route(asset_id),
            object_key=f"records/{asset_id}/meta.json",
            content_type="application/json",
            body=record_json_export(document=document, pages=pages, site_base_url=site_base_url, release_id=release_id),
            metadata={"asset_id": asset_id, "artifact_role": "record_json"},
        )
        document["markdown_object_id"] = markdown_object_id
        document["text_object_id"] = text_object_id
        document["json_object_id"] = json_object_id
        document_raw = parse_json(document.get("raw_json"), {})
        if not isinstance(document_raw, dict):
            document_raw = {}
        document_raw["html_object_id"] = html_object_id
        document["raw_json"] = json_text(document_raw)

    ordered_search_chunks = (
        search_chunks
        if isinstance(search_chunks, DiskBackedRows)
        else sorted(search_chunks, key=lambda row: row["chunk_id"])
    )
    add_jsonl_export(
        export_type="chunk_index",
        route="/records/chunks.jsonl",
        object_key="exports/chunk-index.jsonl",
        content_type="application/x-ndjson",
        rows=({**row, "public_warning": public_warning_label(row["public_warning"])} for row in ordered_search_chunks),
        metadata={"artifact_role": "chunk_index", "row_count": len(search_chunks)},
    )
    public_facets = public_facet_rows(facet_counts, batch_id)
    facet_snapshot_body = json.dumps(
        {
            "generated_at": GENERATED_AT,
            "facets": public_facets,
        },
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    ) + "\n"
    add_export(
        export_type="facet_snapshot",
        route="/records/facets.json",
        object_key="exports/facet-counts.json",
        content_type="application/json",
        body=facet_snapshot_body,
        metadata={"artifact_role": "facet_snapshot", "row_count": len(public_facets)},
    )
    sitemap_routes: list[str] = []
    for shard_index, start in enumerate(range(0, len(record_routes), SITEMAP_MAX_URLS), start=1):
        shard_routes = record_routes[start : start + SITEMAP_MAX_URLS]
        sitemap_route = f"/sitemap-records-{shard_index:04d}.xml"
        sitemap_routes.append(sitemap_route)
        add_export(
            export_type="sitemap",
            route=sitemap_route,
            object_key=f"exports/sitemaps/records-{shard_index:04d}.xml",
            content_type="application/xml",
            body=sitemap_xml(site_base_url=site_base_url, routes=shard_routes),
            metadata={
                "artifact_role": "record_sitemap",
                "record_count": len(shard_routes),
                "shard_index": shard_index,
            },
        )
    add_export(
        export_type="sitemap",
        route="/sitemap.xml",
        object_key="exports/sitemap.xml",
        content_type="application/xml",
        body=sitemap_index_xml(site_base_url=site_base_url, sitemap_routes=sitemap_routes),
        metadata={"artifact_role": "sitemap_index", "record_sitemap_count": len(sitemap_routes)},
    )
    add_export(
        export_type="robots_txt",
        route="/robots.txt",
        object_key="exports/robots.txt",
        content_type="text/plain; charset=utf-8",
        body=robots_txt(site_base_url=site_base_url),
        metadata={"artifact_role": "robots_txt"},
    )
    add_export(
        export_type="llms_txt",
        route="/llms.txt",
        object_key="exports/llms.txt",
        content_type="text/plain; charset=utf-8",
        body=llms_txt(site_base_url=site_base_url, release_id=release_id),
        metadata={"artifact_role": "llms_txt"},
    )
    return site_exports


def artifact_spec_from_region_raw(region_raw: dict[str, Any]) -> dict[str, Any] | None:
    output = region_raw.get("output")
    artifact_spec = output.get("artifact_spec") if isinstance(output, dict) else None
    if isinstance(artifact_spec, dict) and artifact_spec.get("kind"):
        return artifact_spec
    artifact_spec = region_raw.get("artifact_spec")
    if isinstance(artifact_spec, dict) and artifact_spec.get("kind"):
        return artifact_spec
    return None


def register_generated_artifact(
    *,
    artifact_objects: dict[str, dict[str, Any]],
    output_dir: Path,
    batch_id: str,
    object_key: str,
    content_type: str,
    body: str | bytes,
    metadata: dict[str, Any],
) -> str:
    object_id = stable_id("artifact-object", "r2", object_key)
    file_info = write_object(output_dir, object_key, body)
    artifact_objects[object_id] = artifact_row(
        object_id=object_id,
        object_key=object_key,
        content_type=content_type,
        file_info=file_info,
        batch_id=batch_id,
        metadata=metadata,
    )
    return object_id


def export_region_artifact_spec(
    *,
    artifact_objects: dict[str, dict[str, Any]],
    output_dir: Path,
    batch_id: str,
    asset_id: str,
    page_number: int,
    region_id: str,
    artifact_spec: dict[str, Any] | None,
) -> dict[str, Any]:
    if not artifact_spec or artifact_spec.get("kind") not in RENDERABLE_ARTIFACT_SPEC_KINDS:
        return {}
    region_key = safe_object_key_part(region_id)
    object_prefix = f"records/{asset_id}/pages/p{page_number:04d}/regions/{region_key}"
    kind = str(artifact_spec["kind"])
    spec_object_id = register_generated_artifact(
        artifact_objects=artifact_objects,
        output_dir=output_dir,
        batch_id=batch_id,
        object_key=f"{object_prefix}/artifact_spec.json",
        content_type="application/json",
        body=json.dumps(artifact_spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        metadata={
            "source_table": "foipop_page_regions",
            "region_id": region_id,
            "artifact_kind": kind,
            "artifact_role": "structured_spec",
        },
    )
    html_body = render_artifact_spec_html(artifact_spec)
    html_object_id = None
    if html_body is not None:
        html_object_id = register_generated_artifact(
            artifact_objects=artifact_objects,
            output_dir=output_dir,
            batch_id=batch_id,
            object_key=f"{object_prefix}/artifact.html",
            content_type="text/html; charset=utf-8",
            body=html_body,
            metadata={
                "source_table": "foipop_page_regions",
                "region_id": region_id,
                "artifact_kind": kind,
                "artifact_role": "public_semantic_html_render",
            },
        )
    return {
        "artifact_spec_object_id": spec_object_id,
        "html_object_id": html_object_id,
        "artifact_spec_kind": kind,
        "renderer": {
            "html_table_spec": "html_table",
            "chart_spec": "semantic_chart",
            "hierarchy_diagram_spec": "hierarchy_diagram",
        }[kind],
        "render_status": "exported_candidate",
    }


def bbox_tuple(value: str | None) -> tuple[int, int, int, int] | None:
    raw = parse_json(value, {}) if isinstance(value, str) else value
    if not isinstance(raw, dict):
        return None
    try:
        if {"x", "y", "w", "h"} <= set(raw):
            x = int(float(raw["x"]))
            y = int(float(raw["y"]))
            return x, y, x + int(float(raw["w"])), y + int(float(raw["h"]))
        if {"left", "top", "right", "bottom"} <= set(raw):
            return (
                int(float(raw["left"])),
                int(float(raw["top"])),
                int(float(raw["right"])),
                int(float(raw["bottom"])),
            )
    except (TypeError, ValueError):
        return None
    return None


def region_image_source_path(region_raw: dict[str, Any]) -> str | None:
    for key in ("optimized_image_uri", "region_image_uri", "crop_image_uri", "image_artifact_uri"):
        value = region_raw.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    artifact_spec = artifact_spec_from_region_raw(region_raw)
    if isinstance(artifact_spec, dict):
        for key in ("optimized_image_uri", "region_image_uri", "crop_image_uri", "source_image_uri"):
            value = artifact_spec.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def source_looks_like_region_crop(source_uri: str, region_raw: dict[str, Any]) -> bool:
    for key in ("image_artifact_scope", "image_scope", "source_image_scope", "artifact_scope"):
        value = region_raw.get(key)
        if isinstance(value, str) and value in {"region", "region_crop", "crop", "figure", "photo", "map"}:
            return True
    parts = [part.lower() for part in Path(source_uri).parts]
    return any("crop" in part or "region" in part for part in parts)


def crop_image_if_needed(image: Any, bbox: tuple[int, int, int, int] | None) -> tuple[Any, bool]:
    if bbox is None:
        return image, False
    left, top, right, bottom = bbox
    width, height = image.size
    left = max(0, min(width, left))
    right = max(0, min(width, right))
    top = max(0, min(height, top))
    bottom = max(0, min(height, bottom))
    if right <= left or bottom <= top:
        return image, False
    return image.crop((left, top, right, bottom)), True


def export_optimized_image_derivatives(
    *,
    artifact_objects: dict[str, dict[str, Any]],
    output_dir: Path,
    batch_id: str,
    asset_id: str,
    page_number: int,
    region_id: str,
    region_raw: dict[str, Any],
    bbox_json: str | None,
) -> dict[str, Any]:
    source_uri = region_image_source_path(region_raw)
    if not source_uri:
        return {"status": "skipped_no_region_image_source"}
    bbox = bbox_tuple(bbox_json)
    if bbox is None and not source_looks_like_region_crop(source_uri, region_raw):
        return {
            "status": "skipped_full_page_source_provenance_only",
            "source_image_uri": source_uri,
        }
    source_path = Path(source_uri).expanduser()
    if not source_path.exists() or not source_path.is_file():
        return {
            "status": "skipped_source_missing",
            "source_image_uri": source_uri,
        }
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError:
        return {
            "status": "skipped_pillow_unavailable",
            "source_image_uri": source_uri,
        }
    generated: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    try:
        with Image.open(source_path) as opened:
            image, crop_applied = crop_image_if_needed(opened, bbox)
            image = image.copy()
    except Exception as exc:  # pragma: no cover - corrupt images are environment-dependent.
        return {
            "status": "skipped_source_unreadable",
            "source_image_uri": source_uri,
            "error": f"{type(exc).__name__}: {exc}",
        }
    if image.mode not in {"RGB", "RGBA"}:
        image = image.convert("RGB")
    image.thumbnail((1800, 1800))
    region_key = safe_object_key_part(region_id)
    object_prefix = f"records/{asset_id}/pages/p{page_number:04d}/regions/{region_key}"
    formats = [
        ("avif", "AVIF", "image/avif", {"quality": 55}),
        ("webp", "WEBP", "image/webp", {"quality": 80, "method": 6}),
    ]
    for extension, pil_format, content_type, save_options in formats:
        buffer = BytesIO()
        try:
            image.save(buffer, format=pil_format, **save_options)
        except Exception as exc:
            skipped.append(
                {
                    "format": extension,
                    "reason": f"{type(exc).__name__}: {exc}",
                }
            )
            continue
        object_key = f"{object_prefix}/image.{extension}"
        object_id = register_generated_artifact(
            artifact_objects=artifact_objects,
            output_dir=output_dir,
            batch_id=batch_id,
            object_key=object_key,
            content_type=content_type,
            body=buffer.getvalue(),
            metadata={
                "source_table": "foipop_page_regions",
                "region_id": region_id,
                "artifact_role": "optimized_region_image",
                "source_image_uri": source_uri,
                "crop_applied": crop_applied,
            },
        )
        generated.append(
            {
                "format": extension,
                "content_type": content_type,
                "object_id": object_id,
            }
        )
    if not generated:
        return {
            "status": "skipped_no_supported_derivative_format",
            "source_image_uri": source_uri,
            "skipped": skipped,
        }
    return {
        "status": "generated",
        "source_image_uri": source_uri,
        "crop_applied": crop_applied,
        "preferred_object_id": generated[0]["object_id"],
        "derivatives": generated,
        "skipped": skipped,
    }


def public_representation_for_region(region_type: str, region_raw: dict[str, Any]) -> dict[str, Any]:
    existing = region_raw.get("public_representation")
    if isinstance(existing, dict) and existing.get("strategy"):
        return existing
    output = region_raw.get("output")
    artifact_spec = output.get("artifact_spec") if isinstance(output, dict) else None
    artifact_kind = artifact_spec.get("kind") if isinstance(artifact_spec, dict) else None
    if artifact_kind == "hierarchy_diagram_spec":
        strategy = "reproduce_as_diagram"
    elif region_type == "table":
        strategy = "reproduce_as_html"
    elif region_type == "chart":
        strategy = "reproduce_as_chart"
    elif region_type == "diagram":
        strategy = "reproduce_as_diagram"
    elif region_type in {"figure", "map", "photo", "stamp", "signature", "handwriting"}:
        strategy = "serve_optimized_image"
    elif region_type == "redaction":
        strategy = "reproduce_as_html"
    else:
        strategy = "needs_contextual_description"
    return {
        "strategy": strategy,
        "status": "candidate",
        "summary_is_final_public_asset": False,
        "optimized_image_fallback": strategy in {
            "reproduce_as_html",
            "reproduce_as_chart",
            "reproduce_as_diagram",
            "serve_optimized_image",
            "needs_contextual_description",
        },
        "requires_document_context": strategy == "needs_contextual_description",
        "artifact_spec_available": isinstance(artifact_spec, dict) and bool(artifact_spec),
        "artifact_spec_kind": artifact_kind,
        "renderer": "hierarchy_diagram" if artifact_kind == "hierarchy_diagram_spec" else None,
        "notes": (
            "Projection default inferred from region_type; final public assets "
            "should reproduce structured content where possible and use optimized "
            "image fallback where not."
        ),
    }


def structured_public_representation_cautions(
    region_type: str,
    region_raw: dict[str, Any],
    representation: dict[str, Any],
) -> list[str]:
    if region_type not in STRUCTURED_REGION_TYPES:
        return []
    output = region_raw.get("output")
    next_action = output.get("recommended_next_action") if isinstance(output, dict) else None
    cautions: list[str] = []
    if next_action in STRUCTURED_FOLLOWUP_ACTIONS:
        cautions.append(f"recommended_next_action:{next_action}")
    status = representation.get("status")
    if status in PROVISIONAL_REPRESENTATION_STATUSES:
        cautions.append(f"public_representation_status:{status}")
    return cautions


def d1_existing_artifact_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "object_id": row["object_id"],
        "storage_provider": row["storage_provider"],
        "object_key": row["object_key"],
        "content_type": row["content_type"],
        "byte_size": row["byte_size"],
        "sha256": row["sha256"],
        "etag": row["etag"],
        "source_url": row["source_url"],
        "generated_by_batch_id": None,
        "created_at": row["created_at"],
        "metadata_json": row["metadata_json"],
    }


def load_table_policy(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"decision": "candidate_only", "projection_policy": {"table_regions": "candidate_only"}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected JSON object")
    return data


def load_asset_manifest(path: Path) -> dict[str, Any]:
    """Load a bounded, explicit FOIPOP asset selection.

    The manifest may be a newline-delimited list of asset IDs, a JSON array of
    asset IDs, or a JSON object with an ``asset_ids`` array.  Its normalized
    identity is independent of harmless formatting changes so it can be used
    to audit an incremental projection run.
    """
    manifest_path = Path(path).expanduser().resolve()
    if not manifest_path.is_file():
        raise ValueError(f"asset manifest does not exist or is not a file: {manifest_path}")
    payload = manifest_path.read_bytes()
    text = payload.decode("utf-8")
    if not text.strip():
        raise ValueError(f"asset manifest contains no asset IDs: {manifest_path}")
    stripped = text.lstrip()
    if stripped.startswith(("[", "{")):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"asset manifest is not valid JSON: {manifest_path}: {exc.msg}") from exc
        if isinstance(parsed, dict):
            parsed = parsed.get("asset_ids")
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise ValueError(
                "asset manifest JSON must be an array of asset IDs or an object "
                f"with an asset_ids array: {manifest_path}"
            )
        candidates = parsed
    else:
        candidates = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    asset_ids: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        asset_id = candidate.strip()
        if not asset_id:
            continue
        if asset_id not in seen:
            seen.add(asset_id)
            asset_ids.append(asset_id)
    if not asset_ids:
        raise ValueError(f"asset manifest contains no asset IDs: {manifest_path}")
    normalized_payload = ("\n".join(asset_ids) + "\n").encode("utf-8")
    normalized_sha256 = sha256_bytes(normalized_payload)
    return {
        "path": str(manifest_path),
        "content_sha256": sha256_bytes(payload),
        "sha256": normalized_sha256,
        "identity": f"asset-manifest:{normalized_sha256}",
        "asset_ids": asset_ids,
        "asset_count": len(asset_ids),
    }


def fetch_packages_for_asset_ids(
    connection: sqlite3.Connection,
    asset_ids: list[str],
) -> list[sqlite3.Row]:
    if not asset_ids:
        return []
    rows: list[sqlite3.Row] = []
    for index in range(0, len(asset_ids), 500):
        chunk = asset_ids[index : index + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows.extend(
            connection.execute(
                f"SELECT * FROM foipop_packages WHERE asset_id IN ({placeholders})",
                chunk,
            ).fetchall()
        )
    order = {asset_id: index for index, asset_id in enumerate(asset_ids)}
    return sorted(rows, key=lambda row: order[str(row["asset_id"])])


def page_ids_for_asset_ids(connection: sqlite3.Connection, asset_ids: list[str]) -> set[str]:
    if not asset_ids:
        return set()
    page_ids: set[str] = set()
    for index in range(0, len(asset_ids), 500):
        chunk = asset_ids[index : index + 500]
        placeholders = ",".join("?" for _ in chunk)
        page_ids.update(
            str(row[0])
            for row in connection.execute(
                f"SELECT page_id FROM foipop_pages WHERE asset_id IN ({placeholders})",
                chunk,
            )
        )
    return page_ids


def scope_page_ids(connection: sqlite3.Connection, scope: str) -> set[str]:
    if scope == "classified":
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT page_id FROM foipop_page_classifications WHERE is_current = 1 ORDER BY asset_id, page_number"
            )
        }
    if scope == "all":
        return {str(row[0]) for row in connection.execute("SELECT page_id FROM foipop_pages ORDER BY asset_id, page_number")}
    raise ValueError(f"unsupported scope: {scope}")


def rows_by_page(rows: list[sqlite3.Row]) -> dict[str, list[sqlite3.Row]]:
    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault(str(row["page_id"]), []).append(row)
    return grouped


def fetch_rows(connection: sqlite3.Connection, table: str, page_ids: set[str]) -> list[sqlite3.Row]:
    if not page_ids:
        return []
    rows: list[sqlite3.Row] = []
    ordered = sorted(page_ids)
    for index in range(0, len(ordered), 500):
        chunk = ordered[index : index + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows.extend(connection.execute(f"SELECT * FROM {table} WHERE page_id IN ({placeholders})", chunk).fetchall())
    return rows


def fetch_pages_without_text(connection: sqlite3.Connection, page_ids: set[str]) -> list[sqlite3.Row]:
    """Fetch page metadata without retaining the corpus-sized fallback text column."""
    if not page_ids:
        return []
    columns = [str(row[1]) for row in connection.execute("PRAGMA table_info(foipop_pages)")]
    select_columns = ["NULL AS text" if column == "text" else column for column in columns]
    rows: list[sqlite3.Row] = []
    ordered = sorted(page_ids)
    for index in range(0, len(ordered), 500):
        chunk = ordered[index : index + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows.extend(
            connection.execute(
                f"SELECT {','.join(select_columns)} FROM foipop_pages "
                f"WHERE page_id IN ({placeholders})",
                chunk,
            ).fetchall()
        )
    return rows


class BatchedPageRows:
    """Page-keyed rows loaded only for the current bounded page window."""

    def __init__(self, database: Path, table: str, ordered_page_ids: list[str], batch_size: int = 500):
        self.connection = sqlite3.connect(database)
        self.connection.row_factory = sqlite3.Row
        self.table = table
        self.ordered_page_ids = ordered_page_ids
        self.page_positions = {
            page_id: index for index, page_id in enumerate(ordered_page_ids)
        }
        self.batch_size = batch_size
        self.loaded_batch_start: int | None = None
        self.rows: dict[str, list[sqlite3.Row]] = {}
        self.peak_loaded_rows = 0

    def get(self, page_id: str, default: Any = None) -> Any:
        position = self.page_positions.get(page_id)
        if position is None:
            return default
        batch_start = (position // self.batch_size) * self.batch_size
        if batch_start != self.loaded_batch_start:
            chunk = self.ordered_page_ids[batch_start : batch_start + self.batch_size]
            self.rows = rows_by_page(fetch_rows(self.connection, self.table, set(chunk)))
            self.loaded_batch_start = batch_start
            self.peak_loaded_rows = max(
                self.peak_loaded_rows,
                sum(len(rows) for rows in self.rows.values()),
            )
        return self.rows.get(page_id, default)

    def close(self) -> None:
        self.connection.close()


class DiskBackedRecordPages:
    """Spool full record text by asset so only one record is resident at export time."""

    def __init__(self, output_dir: Path):
        output_dir.mkdir(parents=True, exist_ok=True)
        self.temporary_directory = tempfile.TemporaryDirectory(
            prefix="foipop-record-pages-",
            dir=output_dir,
        )
        self.root = Path(self.temporary_directory.name)

    def _path(self, asset_id: str) -> Path:
        return self.root / f"{stable_id('record-page-spool', asset_id)}.jsonl"

    def add(self, asset_id: str, page: dict[str, Any]) -> None:
        with self._path(asset_id).open("a", encoding="utf-8") as handle:
            handle.write(json_text(page) + "\n")

    def get(self, asset_id: str, default: Any = None) -> Any:
        path = self._path(asset_id)
        if not path.exists():
            return default
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def close(self) -> None:
        self.temporary_directory.cleanup()


class DiskBackedRows:
    """Appendable, deterministically sorted row collection backed by temporary SQLite."""

    def __init__(self, output_dir: Path, name: str, sort_key: Any):
        output_dir.mkdir(parents=True, exist_ok=True)
        self.temporary_directory = tempfile.TemporaryDirectory(
            prefix=f"foipop-projection-{name}-",
            dir=output_dir,
        )
        self.path = Path(self.temporary_directory.name) / "rows.sqlite"
        self.connection = sqlite3.connect(self.path)
        self.connection.execute("PRAGMA journal_mode = OFF")
        self.connection.execute("PRAGMA synchronous = OFF")
        self.connection.execute(
            "CREATE TABLE rows (sequence INTEGER PRIMARY KEY, sort_key TEXT NOT NULL, body TEXT NOT NULL)"
        )
        self.sort_key = sort_key
        self.count = 0

    def append(self, row: dict[str, Any]) -> None:
        self.connection.execute(
            "INSERT INTO rows (sort_key, body) VALUES (?, ?)",
            (str(self.sort_key(row)), json_text(row)),
        )
        self.count += 1

    def __iter__(self):
        self.connection.commit()
        cursor = self.connection.execute("SELECT body FROM rows ORDER BY sort_key, sequence")
        for (body,) in cursor:
            yield json.loads(body)

    def __len__(self) -> int:
        return self.count

    def close(self) -> None:
        self.connection.close()
        self.temporary_directory.cleanup()


def fetch_rows_by_column(
    connection: sqlite3.Connection,
    table: str,
    column: str,
    values: set[str],
) -> list[sqlite3.Row]:
    if not values:
        return []
    rows: list[sqlite3.Row] = []
    ordered = sorted(values)
    for index in range(0, len(ordered), 500):
        chunk = ordered[index : index + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows.extend(
            connection.execute(
                f"SELECT * FROM {table} WHERE {column} IN ({placeholders})",
                chunk,
            ).fetchall()
        )
    return rows


def fetch_distinct_page_values(
    connection: sqlite3.Connection,
    table: str,
    column: str,
    page_ids: set[str],
) -> set[str]:
    values: set[str] = set()
    ordered = sorted(page_ids)
    for index in range(0, len(ordered), 500):
        chunk = ordered[index : index + 500]
        placeholders = ",".join("?" for _ in chunk)
        values.update(
            str(row[0])
            for row in connection.execute(
                f"SELECT DISTINCT {column} FROM {table} "
                f"WHERE page_id IN ({placeholders}) AND {column} IS NOT NULL",
                chunk,
            )
            if row[0]
        )
    return values


def collect_text_values(rows: list[sqlite3.Row], *columns: str) -> set[str]:
    values: set[str] = set()
    for row in rows:
        for column in columns:
            if column in row.keys() and row[column]:
                values.add(str(row[column]))
    return values


def canonical_artifact_ids_for_scope(
    *,
    image_description_rows: list[sqlite3.Row],
    representation_rows: list[sqlite3.Row],
    visual_evidence_crop_rows: list[sqlite3.Row],
) -> set[str]:
    """Return canonical artifact rows directly referenced by a bounded projection."""
    return set().union(
        collect_text_values(image_description_rows, "image_artifact_id"),
        collect_text_values(
            representation_rows,
            "artifact_spec_artifact_id",
            "html_artifact_id",
            "source_image_artifact_id",
        ),
        collect_text_values(
            visual_evidence_crop_rows,
            "source_image_artifact_id",
            "crop_artifact_id",
            "avif_artifact_id",
            "webp_artifact_id",
            "png_artifact_id",
        ),
    )


def d1_prompt_version_row(row: sqlite3.Row) -> dict[str, Any]:
    schema_version = row["schema_version"] or row["schema_name"] or "unknown"
    notes = row["notes"]
    if row["prompt_path"]:
        notes = f"{notes or ''}\nprompt_path: {row['prompt_path']}".strip()
    return {
        "prompt_version": row["prompt_version"],
        "task_name": row["task_name"],
        "prompt_object_id": None,
        "prompt_sha256": row["prompt_sha256"],
        "schema_version": schema_version,
        "status": row["status"],
        "notes": notes,
        "created_at": row["created_at"],
    }


def d1_model_run_row(row: sqlite3.Row) -> dict[str, Any]:
    raw = parse_json(row["raw_json"], {})
    if not isinstance(raw, dict):
        raw = {}
    raw = {
        **raw,
        "input_manifest_uri": row["input_manifest_uri"],
        "input_manifest_sha256": row["input_manifest_sha256"],
        "output_manifest_uri": row["output_manifest_uri"],
        "output_manifest_sha256": row["output_manifest_sha256"],
    }
    return {
        "model_run_id": row["model_run_id"],
        "task_name": row["task_name"],
        "provider": row["provider"],
        "model": row["model"],
        "effort_label": row["effort_label"],
        "prompt_version": row["prompt_version"],
        "input_manifest_object_id": None,
        "output_manifest_object_id": None,
        "started_at": row["started_at"],
        "completed_at": row["completed_at"],
        "status": row["status"],
        "metrics_json": row["metrics_json"],
        "raw_json": compact_json_text(raw),
    }


def d1_region_representation_row(row: sqlite3.Row) -> dict[str, Any]:
    asset_id = str(row["asset_id"])
    return {
        "region_representation_id": row["region_representation_id"],
        "region_id": row["region_id"],
        "page_id": row["page_id"],
        "document_id": document_id(asset_id),
        "asset_id": asset_id,
        "page_number": row["page_number"],
        "representation_mode": row["representation_mode"],
        "artifact_kind": row["artifact_kind"],
        "representation_status": row["representation_status"],
        "title": row["title"],
        "summary": row["summary"],
        "source_bbox_json": row["source_bbox_json"],
        "source_text": row["source_text"],
        "confidence": row["confidence"],
        "source_model_run_id": row["source_model_run_id"],
        "source_prompt_version": row["source_prompt_version"],
        "source_tool_name": row["source_tool_name"],
        "source_tool_version": row["source_tool_version"],
        "artifact_spec_object_id": row["artifact_spec_artifact_id"],
        "html_object_id": row["html_artifact_id"],
        "source_image_object_id": row["source_image_artifact_id"],
        "provenance_json": compact_json_text(row["provenance_json"]),
        "raw_json": compact_json_text(row["raw_json"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def d1_scoped_artifact_row(row: sqlite3.Row, *, id_column: str, kind_column: str) -> dict[str, Any]:
    asset_id = str(row["asset_id"])
    return {
        id_column: row[id_column],
        "region_representation_id": row["region_representation_id"],
        "region_id": row["region_id"],
        "page_id": row["page_id"],
        "document_id": document_id(asset_id),
        "asset_id": asset_id,
        "page_number": row["page_number"],
        kind_column: row[kind_column],
        "title": row["title"],
        "caption": row["caption"] if "caption" in row.keys() else None,
        "subtitle": row["subtitle"] if "subtitle" in row.keys() else None,
        "render_hint": row["render_hint"] if "render_hint" in row.keys() else None,
        "row_count": row["row_count"] if "row_count" in row.keys() else None,
        "column_count": row["column_count"] if "column_count" in row.keys() else None,
        "header_row_count": row["header_row_count"] if "header_row_count" in row.keys() else None,
        "source_bbox_json": row["source_bbox_json"],
        "confidence": row["confidence"],
        "source_model_run_id": row["source_model_run_id"],
        "source_prompt_version": row["source_prompt_version"],
        "source_tool_name": row["source_tool_name"],
        "source_tool_version": row["source_tool_version"],
        "provenance_json": compact_json_text(row["provenance_json"]),
        "raw_json": compact_json_text(row["raw_json"]),
        "created_at": row["created_at"],
    }


def trim_row(row: dict[str, Any], columns: list[str]) -> dict[str, Any]:
    return {column: row[column] for column in columns}


def d1_table_artifact_row(row: sqlite3.Row) -> dict[str, Any]:
    exported = trim_row(
        d1_scoped_artifact_row(row, id_column="table_artifact_id", kind_column="table_kind"),
        [
            "table_artifact_id",
            "region_representation_id",
            "region_id",
            "page_id",
            "document_id",
            "asset_id",
            "page_number",
            "table_kind",
            "title",
            "caption",
            "row_count",
            "column_count",
            "header_row_count",
            "source_bbox_json",
            "confidence",
            "source_model_run_id",
            "source_prompt_version",
            "source_tool_name",
            "source_tool_version",
            "provenance_json",
            "raw_json",
            "created_at",
        ],
    )
    raw_title = exported["title"]
    raw_caption = exported["caption"]
    table_page_number = exported["page_number"]
    raw_json_value = row["raw_json"]
    existing_raw = parse_json(raw_json_value, None)
    raw_headers: list[Any] = []
    raw_rows: list[Any] = []
    raw_status: str | None = None
    raw_sum_ok: bool | None = None
    if isinstance(existing_raw, dict):
        if isinstance(existing_raw.get("headers"), (list, tuple)):
            raw_headers = list(existing_raw["headers"])
        if isinstance(existing_raw.get("rows"), (list, tuple)):
            raw_rows = [row_value for row_value in existing_raw["rows"] if isinstance(row_value, (list, tuple))]
        status_value = existing_raw.get("status", existing_raw.get("table_status"))
        if isinstance(status_value, str) and status_value.strip():
            raw_status = status_value.strip()
        for key in ("sum_ok", "totals_verified", "totals_checked"):
            if isinstance(existing_raw.get(key), bool):
                raw_sum_ok = existing_raw[key]
                break
    metadata = dataset_projection.sanitize_table_projection_metadata(
        raw_title,
        raw_caption,
        headers=raw_headers,
        rows=raw_rows,
        page_number=table_page_number,
        sum_ok=raw_sum_ok,
        source_status=raw_status,
    )
    title_changed = metadata["title"] != raw_title or metadata["caption"] != raw_caption
    downgrade_totals = False
    if isinstance(existing_raw, dict) and not metadata["totals_verified"]:
        downgrade_totals = bool(
            existing_raw.get("sum_ok") is True
            or existing_raw.get("totals_verified") is True
            or existing_raw.get("totals_checked") is True
            or existing_raw.get("quality_badge") == "reconciled"
        )
    if title_changed or downgrade_totals:
        exported["title"] = metadata["title"]
        exported["caption"] = metadata["caption"]
        if isinstance(existing_raw, dict):
            guard_raw = dict(existing_raw)
        elif existing_raw is not None:
            guard_raw = {"source_raw_json": existing_raw}
        elif raw_json_value not in (None, "") and str(raw_json_value).strip() not in ("", "null"):
            guard_raw = {"source_raw_json": raw_json_value}
        else:
            guard_raw = {}
        if not metadata["totals_verified"]:
            if guard_raw.get("sum_ok") is True:
                guard_raw["sum_ok"] = False
            if guard_raw.get("totals_checked") is True:
                guard_raw["totals_checked"] = False
            guard_raw["totals_verified"] = False
            guard_raw["quality_badge"] = metadata["quality_badge"]
        guard_raw["dataset_projection_guard"] = {
            "original_title": raw_title,
            "original_caption": raw_caption,
            "projected_title": metadata["title"],
            "projected_caption": metadata["caption"],
            "demoted_subtitle": metadata["demoted_subtitle"],
            "classification": metadata["classification"],
            "quality_badge": metadata["quality_badge"],
            "totals_verified": metadata["totals_verified"],
            "original_sum_ok": raw_sum_ok,
            "original_status": raw_status,
        }
        exported["raw_json"] = compact_json_text(guard_raw)
    return exported


def d1_chart_artifact_row(row: sqlite3.Row) -> dict[str, Any]:
    return trim_row(
        d1_scoped_artifact_row(row, id_column="chart_artifact_id", kind_column="chart_type"),
        [
            "chart_artifact_id",
            "region_representation_id",
            "region_id",
            "page_id",
            "document_id",
            "asset_id",
            "page_number",
            "chart_type",
            "title",
            "subtitle",
            "source_bbox_json",
            "confidence",
            "source_model_run_id",
            "source_prompt_version",
            "source_tool_name",
            "source_tool_version",
            "provenance_json",
            "raw_json",
            "created_at",
        ],
    )


def d1_diagram_artifact_row(row: sqlite3.Row) -> dict[str, Any]:
    return trim_row(
        d1_scoped_artifact_row(row, id_column="diagram_artifact_id", kind_column="diagram_type"),
        [
            "diagram_artifact_id",
            "region_representation_id",
            "region_id",
            "page_id",
            "document_id",
            "asset_id",
            "page_number",
            "diagram_type",
            "title",
            "render_hint",
            "source_bbox_json",
            "confidence",
            "source_model_run_id",
            "source_prompt_version",
            "source_tool_name",
            "source_tool_version",
            "provenance_json",
            "raw_json",
            "created_at",
        ],
    )


def d1_visual_evidence_crop_row(row: sqlite3.Row) -> dict[str, Any]:
    asset_id = str(row["asset_id"])
    return {
        "visual_evidence_crop_id": row["visual_evidence_crop_id"],
        "region_representation_id": row["region_representation_id"],
        "region_id": row["region_id"],
        "page_id": row["page_id"],
        "document_id": document_id(asset_id),
        "asset_id": asset_id,
        "page_number": row["page_number"],
        "crop_kind": row["crop_kind"],
        "source_bbox_json": row["source_bbox_json"],
        "crop_applied": int(row["crop_applied"] or 0),
        "width_px": row["width_px"],
        "height_px": row["height_px"],
        "source_image_uri": row["source_image_uri"],
        "source_image_object_id": row["source_image_artifact_id"],
        "crop_object_id": row["crop_artifact_id"],
        "avif_object_id": row["avif_artifact_id"],
        "webp_object_id": row["webp_artifact_id"],
        "png_object_id": row["png_artifact_id"],
        "alt_text": row["alt_text"],
        "description": row["description"],
        "confidence": row["confidence"],
        "source_model_run_id": row["source_model_run_id"],
        "source_prompt_version": row["source_prompt_version"],
        "source_tool_name": row["source_tool_name"],
        "source_tool_version": row["source_tool_version"],
        "provenance_json": compact_json_text(row["provenance_json"]),
        "raw_json": compact_json_text(row["raw_json"]),
        "created_at": row["created_at"],
    }


ARTIFACT_REFERENCE_FIELDS_BY_TABLE = {
    "documents": ["markdown_object_id", "text_object_id", "json_object_id"],
    "pages": ["page_image_object_id", "page_json_object_id"],
    "prompt_versions": ["prompt_object_id"],
    "model_runs": ["input_manifest_object_id", "output_manifest_object_id"],
    "page_text_layers": ["text_object_id", "markdown_object_id"],
    "page_regions": ["image_object_id"],
    "image_descriptions": ["image_object_id"],
    "region_representations": [
        "artifact_spec_object_id",
        "html_object_id",
        "source_image_object_id",
    ],
    "visual_evidence_crops": [
        "source_image_object_id",
        "crop_object_id",
        "avif_object_id",
        "webp_object_id",
        "png_object_id",
    ],
    "cleanup_queue": ["output_object_id"],
    "search_chunks": ["chunk_object_id"],
    "site_exports": ["object_id"],
}


def null_missing_artifact_references(
    outputs: dict[str, list[dict[str, Any]]],
    artifact_object_ids: set[str],
) -> int:
    nulled = 0
    for table_name, fields in ARTIFACT_REFERENCE_FIELDS_BY_TABLE.items():
        for row in outputs.get(table_name, []):
            for field in fields:
                value = row.get(field)
                if value is not None and str(value) not in artifact_object_ids:
                    row[field] = None
                    nulled += 1
    return nulled


PENDING_IMPORT_TEXT_SOURCE = "pending_dec2026_import"


def count_pending_import_pages(database: Path) -> int:
    """Count page rows still awaiting the Dec 2026 corpus-rescue import (P2 gate)."""
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as connection:
        has_table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'foipop_pages'"
        ).fetchone()
        if not has_table:
            return 0
        return int(connection.execute(
            "SELECT COUNT(*) FROM foipop_pages WHERE text_source = ?",
            (PENDING_IMPORT_TEXT_SOURCE,),
        ).fetchone()[0])


def build_projection(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "record_artifact_manifest", None) is not None:
        # Explicit opt-in: this path never opens --database or writes canonical.
        scripts = str(Path(__file__).resolve().parent)
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        from foipop_compact_projection import build_compact_projection
        return build_compact_projection(args)
    if getattr(args, "previous_compact_projection", None) is not None or getattr(args, "membership_root", False):
        raise ValueError("--previous-compact-projection/--membership-root require --record-artifact-manifest")
    database = (args.database or runtime_paths.canonical_database()).expanduser().resolve()
    output_dir = (args.output_dir or runtime_paths.corpus_root() / "public-site-projection"
                  / "foi-exec-007-20260624").expanduser().resolve()
    table_policy = load_table_policy((args.table_policy_json or runtime_paths.corpus_root() / "experiments"
                                      / "foipop-processing-tools" / "reports"
                                      / "foi-exec-009-table-lane-probe-summary-20260624.json").expanduser().resolve())
    site_base_url = validate_site_base_url(getattr(args, "site_base_url", None))
    asset_manifest_path = getattr(args, "asset_manifest", None)
    asset_manifest = load_asset_manifest(asset_manifest_path) if asset_manifest_path else None
    if args.scope in {"assets", "changed-assets"} and asset_manifest is None:
        raise ValueError("--asset-manifest is required when an asset scope is used")
    if asset_manifest is not None and args.limit is not None:
        raise ValueError("--limit cannot be combined with --asset-manifest; manifest exports include every selected record page")
    if args.limit is not None and args.limit <= 0:
        raise ValueError("--limit must be a positive integer")
    is_full_export = asset_manifest is None and args.scope == "all" and args.limit is None
    if is_full_export and not bool(getattr(args, "acknowledge_full_export", False)):
        raise ValueError(
            "full public projection export refused; pass --acknowledge-full-export "
            "after confirming a corpus-wide export is intended"
        )
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError(f"output directory must be empty: {output_dir}")
    disk_probe = output_dir
    while not disk_probe.exists():
        if disk_probe.parent == disk_probe:
            raise ValueError(f"cannot find an existing parent for output directory: {output_dir}")
        disk_probe = disk_probe.parent
    min_free_bytes = int(getattr(args, "min_free_bytes", DEFAULT_MIN_FREE_BYTES))
    if min_free_bytes < 0:
        raise ValueError("--min-free-bytes must be non-negative")
    free_bytes = shutil.disk_usage(disk_probe).free
    if free_bytes < min_free_bytes:
        raise ValueError(
            f"insufficient free disk for projection: free={free_bytes} required={min_free_bytes} "
            f"filesystem={disk_probe}"
        )
    pending_pages = count_pending_import_pages(database)
    if pending_pages and not bool(getattr(args, "allow_pending", False)):
        raise ValueError(
            f"public projection refused: {pending_pages} foipop_pages rows still have "
            f"text_source={PENDING_IMPORT_TEXT_SOURCE!r}; import the corpus rescue first "
            "or pass --allow-pending for a non-release preview"
        )
    effective_scope = "asset_manifest" if asset_manifest is not None else args.scope
    scope_identity = (
        str(asset_manifest["identity"])
        if asset_manifest is not None
        else f"{args.scope}:{'all-pages' if args.limit is None else f'limit:{args.limit}'}"
    )
    canonical_database_sha256 = sha256_file(database)
    public_schema_path = ROOT / "schema" / "public_d1.sql"
    public_schema_sha256 = sha256_file(public_schema_path)
    deployment_eligible = asset_manifest is None and args.scope == "all" and args.limit is None and not pending_pages
    hot_r2_only = bool(getattr(args, "hot_r2_only", False))
    omit_page_text_layer_objects = bool(getattr(args, "omit_page_text_layer_objects", False))
    omit_search_chunk_objects = bool(getattr(args, "omit_search_chunk_objects", False))
    output_profile = stable_output_profile(
        table_policy=table_policy,
        hot_r2_only=hot_r2_only,
        omit_page_text_layer_objects=omit_page_text_layer_objects,
        omit_search_chunk_objects=omit_search_chunk_objects,
    )
    release_identity_content = stable_sealed_content(
        canonical_database_sha256=canonical_database_sha256,
        scope_identity=scope_identity,
        site_base_url=site_base_url,
        schema_sha256=public_schema_sha256,
        deployment_eligible=deployment_eligible,
        output_profile=output_profile,
    )
    release_id = release_id_for_sealed_content(release_identity_content)
    batch_id = stable_id("foipop-public-batch", scope_identity, GENERATED_AT)
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        if asset_manifest is not None:
            selected_asset_ids = asset_manifest["asset_ids"]
            packages = fetch_packages_for_asset_ids(connection, selected_asset_ids)
            known_asset_ids = {str(package["asset_id"]) for package in packages}
            unknown_asset_ids = [
                asset_id for asset_id in selected_asset_ids if asset_id not in known_asset_ids
            ]
            if unknown_asset_ids:
                raise ValueError(
                    "asset manifest includes unknown FOIPOP asset IDs: "
                    + ", ".join(unknown_asset_ids)
                )
            # Asset manifests are record-complete: select every page for the
            # requested records, while retaining zero-page package shells.
            page_ids = page_ids_for_asset_ids(connection, selected_asset_ids)
        else:
            page_ids = scope_page_ids(connection, args.scope)
            if args.limit:
                page_ids = set(sorted(page_ids)[: args.limit])
        pages = (
            fetch_pages_without_text(connection, page_ids)
            if hot_r2_only
            else fetch_rows(connection, "foipop_pages", page_ids)
        )
        text_rows = [] if hot_r2_only else fetch_rows(connection, "foipop_page_texts", page_ids)
        class_rows = [] if hot_r2_only else fetch_rows(connection, "foipop_page_classifications", page_ids)
        region_rows = [] if hot_r2_only else fetch_rows(connection, "foipop_page_regions", page_ids)
        image_description_rows = (
            [] if hot_r2_only else fetch_rows(connection, "foipop_image_descriptions", page_ids)
        )
        representation_rows = fetch_rows(connection, "foipop_region_representations", page_ids)
        table_artifact_rows = fetch_rows(connection, "foipop_table_artifacts", page_ids)
        chart_artifact_rows = fetch_rows(connection, "foipop_chart_artifacts", page_ids)
        diagram_artifact_rows = fetch_rows(connection, "foipop_diagram_artifacts", page_ids)
        visual_evidence_crop_rows = fetch_rows(connection, "foipop_visual_evidence_crops", page_ids)
        # Candidate witnesses never publish through the legacy projection as
        # ordinary typed rows: withhold the artifact and all of its children,
        # and caution the page region instead. The record-artifact adapter and
        # the seal issuer already keep these shapes residual; this closes the
        # projection/Worker path before any canonical write.
        residualized_table_ids = {
            str(row["table_artifact_id"])
            for row in table_artifact_rows
            if candidate_witness_row(row)
        }
        residualized_chart_ids = {
            str(row["chart_artifact_id"])
            for row in chart_artifact_rows
            if candidate_witness_row(row)
        }
        residualized_region_ids = {
            str(row["region_id"])
            for row in table_artifact_rows
            if str(row["table_artifact_id"]) in residualized_table_ids
        } | {
            str(row["region_id"])
            for row in chart_artifact_rows
            if str(row["chart_artifact_id"]) in residualized_chart_ids
        }
        table_artifact_rows = [
            row
            for row in table_artifact_rows
            if str(row["table_artifact_id"]) not in residualized_table_ids
        ]
        chart_artifact_rows = [
            row
            for row in chart_artifact_rows
            if str(row["chart_artifact_id"]) not in residualized_chart_ids
        ]
        table_ids = collect_text_values(table_artifact_rows, "table_artifact_id")
        chart_ids = collect_text_values(chart_artifact_rows, "chart_artifact_id")
        diagram_ids = collect_text_values(diagram_artifact_rows, "diagram_artifact_id")
        table_column_rows = fetch_rows_by_column(connection, "foipop_table_columns", "table_artifact_id", table_ids)
        table_row_rows = fetch_rows_by_column(connection, "foipop_table_rows", "table_artifact_id", table_ids)
        table_cell_rows = fetch_rows_by_column(connection, "foipop_table_cells", "table_artifact_id", table_ids)
        chart_axis_rows = fetch_rows_by_column(connection, "foipop_chart_axes", "chart_artifact_id", chart_ids)
        chart_series_rows = fetch_rows_by_column(connection, "foipop_chart_series", "chart_artifact_id", chart_ids)
        chart_datapoint_rows = fetch_rows_by_column(
            connection,
            "foipop_chart_datapoints",
            "chart_artifact_id",
            chart_ids,
        )
        diagram_node_rows = fetch_rows_by_column(
            connection,
            "foipop_diagram_nodes",
            "diagram_artifact_id",
            diagram_ids,
        )
        diagram_edge_rows = fetch_rows_by_column(
            connection,
            "foipop_diagram_edges",
            "diagram_artifact_id",
            diagram_ids,
        )
        if asset_manifest is not None:
            scoped_canonical_artifact_ids = canonical_artifact_ids_for_scope(
                image_description_rows=image_description_rows,
                representation_rows=representation_rows,
                visual_evidence_crop_rows=visual_evidence_crop_rows,
            )
            scoped_existing_artifact_rows = fetch_rows_by_column(
                connection,
                "foipop_public_artifacts",
                "object_id",
                scoped_canonical_artifact_ids,
            )
            existing_artifact_row_count = len(scoped_existing_artifact_rows)
            existing_artifact_rows = [] if hot_r2_only else scoped_existing_artifact_rows
        elif hot_r2_only:
            existing_artifact_row_count = int(
                connection.execute("SELECT COUNT(*) FROM foipop_public_artifacts").fetchone()[0]
            )
            existing_artifact_rows = []
        else:
            existing_artifact_rows = connection.execute("SELECT * FROM foipop_public_artifacts").fetchall()
            existing_artifact_row_count = len(existing_artifact_rows)
        referenced_model_run_ids = set().union(
            collect_text_values(class_rows, "model_run_id"),
            collect_text_values(image_description_rows, "model_run_id"),
            collect_text_values(representation_rows, "source_model_run_id"),
            collect_text_values(table_artifact_rows, "source_model_run_id"),
            collect_text_values(table_cell_rows, "source_model_run_id"),
            collect_text_values(chart_artifact_rows, "source_model_run_id"),
            collect_text_values(chart_datapoint_rows, "source_model_run_id"),
            collect_text_values(diagram_artifact_rows, "source_model_run_id"),
            collect_text_values(diagram_node_rows, "source_model_run_id"),
            collect_text_values(diagram_edge_rows, "source_model_run_id"),
            collect_text_values(visual_evidence_crop_rows, "source_model_run_id"),
        )
        referenced_prompt_versions = set().union(
            collect_text_values(class_rows, "prompt_version"),
            collect_text_values(image_description_rows, "prompt_version"),
            collect_text_values(representation_rows, "source_prompt_version"),
            collect_text_values(table_artifact_rows, "source_prompt_version"),
            collect_text_values(chart_artifact_rows, "source_prompt_version"),
            collect_text_values(diagram_artifact_rows, "source_prompt_version"),
            collect_text_values(visual_evidence_crop_rows, "source_prompt_version"),
        )
        if hot_r2_only:
            for table, columns in (
                ("foipop_page_classifications", ("model_run_id", "prompt_version")),
                ("foipop_image_descriptions", ("model_run_id", "prompt_version")),
            ):
                referenced_model_run_ids.update(
                    fetch_distinct_page_values(connection, table, columns[0], page_ids)
                )
                referenced_prompt_versions.update(
                    fetch_distinct_page_values(connection, table, columns[1], page_ids)
                )
        model_run_rows = fetch_rows_by_column(
            connection,
            "foipop_model_runs",
            "model_run_id",
            referenced_model_run_ids,
        )
        referenced_prompt_versions.update(collect_text_values(model_run_rows, "prompt_version"))
        prompt_version_rows = fetch_rows_by_column(
            connection,
            "foipop_prompt_versions",
            "prompt_version",
            referenced_prompt_versions,
        )
        if asset_manifest is not None:
            pass
        elif args.scope == "all" and not args.limit:
            # A package row with a non-blank asset_id is the canonical stable-record
            # identity contract. Page import success is intentionally irrelevant.
            packages = connection.execute(
                "SELECT * FROM foipop_packages "
                "WHERE asset_id IS NOT NULL AND trim(asset_id) <> '' ORDER BY asset_id"
            ).fetchall()
        else:
            package_ids = sorted({str(row["asset_id"]) for row in pages})
            packages = []
            for index in range(0, len(package_ids), 500):
                chunk = package_ids[index : index + 500]
                placeholders = ",".join("?" for _ in chunk)
                packages.extend(
                    connection.execute(
                        f"SELECT * FROM foipop_packages WHERE asset_id IN ({placeholders})",
                        chunk,
                    ).fetchall()
                )

    pages.sort(key=lambda row: (str(row["asset_id"]), int(row["page_number"])))
    ordered_page_ids = [str(row["page_id"]) for row in pages]
    classifications_by_page: Any = (
        BatchedPageRows(database, "foipop_page_classifications", ordered_page_ids)
        if hot_r2_only
        else {
            str(row["page_id"]): row for row in class_rows if int(row["is_current"] or 0) == 1
        }
    )
    text_by_page = (
        BatchedPageRows(database, "foipop_page_texts", ordered_page_ids)
        if hot_r2_only
        else rows_by_page(text_rows)
    )
    fallback_text_by_page = (
        BatchedPageRows(database, "foipop_pages", ordered_page_ids)
        if hot_r2_only
        else None
    )
    regions_by_page: Any = (
        BatchedPageRows(database, "foipop_page_regions", ordered_page_ids)
        if hot_r2_only
        else rows_by_page(region_rows)
    )
    image_descriptions_by_page: Any = (
        BatchedPageRows(database, "foipop_image_descriptions", ordered_page_ids)
        if hot_r2_only
        else rows_by_page(image_description_rows)
    )

    include_existing_artifact_rows = not hot_r2_only
    artifact_objects: dict[str, dict[str, Any]] = (
        {str(row["object_id"]): d1_existing_artifact_row(row) for row in existing_artifact_rows}
        if include_existing_artifact_rows
        else {}
    )
    documents: list[dict[str, Any]] = []
    def row_collection(name: str, key: Any) -> Any:
        return DiskBackedRows(output_dir, name, key) if hot_r2_only else []

    d1_pages = row_collection(
        "pages",
        lambda row: f"{row['asset_id']}\0{int(row['page_number']):010d}",
    )
    page_classifications = row_collection(
        "page-classifications",
        lambda row: row["classification_id"],
    )
    page_text_layers = row_collection("page-text-layers", lambda row: row["page_text_id"])
    page_regions = row_collection("page-regions", lambda row: row["region_id"])
    image_descriptions = row_collection(
        "image-descriptions",
        lambda row: row["image_description_id"],
    )
    search_chunks = row_collection("search-chunks", lambda row: row["chunk_id"])
    prompt_versions = [d1_prompt_version_row(row) for row in prompt_version_rows]
    model_runs = [d1_model_run_row(row) for row in model_run_rows]
    region_representations = [d1_region_representation_row(row) for row in representation_rows]
    table_artifacts = [d1_table_artifact_row(row) for row in table_artifact_rows]
    table_columns = [public_structured_row(row, "table_columns") for row in table_column_rows]
    table_rows = [public_structured_row(row, "table_rows") for row in table_row_rows]
    table_cells = [public_structured_row(row, "table_cells") for row in table_cell_rows]
    chart_artifacts = [d1_chart_artifact_row(row) for row in chart_artifact_rows]
    chart_axes = [public_structured_row(row, "chart_axes") for row in chart_axis_rows]
    chart_series = [public_structured_row(row, "chart_series") for row in chart_series_rows]
    chart_datapoints = [public_structured_row(row, "chart_datapoints") for row in chart_datapoint_rows]
    diagram_artifacts = [d1_diagram_artifact_row(row) for row in diagram_artifact_rows]
    diagram_nodes = [public_structured_row(row, "diagram_nodes") for row in diagram_node_rows]
    diagram_edges = [public_structured_row(row, "diagram_edges") for row in diagram_edge_rows]
    visual_evidence_crops = [d1_visual_evidence_crop_row(row) for row in visual_evidence_crop_rows]
    chunk_index_by_asset: Counter[str] = Counter()
    record_export_pages: Any = (
        DiskBackedRecordPages(output_dir) if hot_r2_only else {}
    )
    write_page_text_layer_objects = not (hot_r2_only or omit_page_text_layer_objects)
    write_search_chunk_objects = not (hot_r2_only or omit_search_chunk_objects)

    import_batch = {
        "batch_id": batch_id,
        "source_name": "foipop_public_site_projection",
        "source_snapshot_uri": f"urn:sha256:{canonical_database_sha256}",
        "input_manifest_uri": f"urn:sha256:{asset_manifest['sha256']}" if asset_manifest else None,
        "input_manifest_sha256": asset_manifest["sha256"] if asset_manifest else None,
        "corpus_page_count": len(pages),
        "corpus_document_count": len(packages),
        "started_at": GENERATED_AT,
        "completed_at": GENERATED_AT,
        "status": "complete",
        "notes": "FOI-EXEC-007 public-site projection export.",
        "raw_json": json_text(
            {
                "scope": effective_scope,
                "scope_identity": scope_identity,
                "scope_asset_count": asset_manifest["asset_count"] if asset_manifest else None,
                "table_policy": output_profile["table_policy"],
                "hot_r2_only": hot_r2_only,
                "write_page_text_layer_objects": write_page_text_layer_objects,
                "write_search_chunk_objects": write_search_chunk_objects,
            }
        ),
    }

    package_page_counts = Counter(str(row["asset_id"]) for row in pages)
    page_vision_counts = Counter(
        str(row["asset_id"]) for row in pages if int(row["needs_vision_pass"] or 0) == 1
    )
    page_figure_counts = Counter(
        str(row["asset_id"]) for row in pages if int(row["has_figure"] or 0) == 1
    )
    record_complete_page_scope = asset_manifest is not None or (
        args.scope == "all" and args.limit is None
    )
    stale_package_aggregate_count = 0
    for package in packages:
        asset_id = str(package["asset_id"])
        title = package["title"] or package["request_number"] or asset_id
        projected_page_count = package_page_counts[asset_id]
        if record_complete_page_scope:
            pages_needing_vision = page_vision_counts[asset_id]
            has_figures = int(page_figure_counts[asset_id] > 0)
            needs_vision_pass = int(pages_needing_vision > 0)
            package_aggregate_mismatch = any(
                (
                    int(package["page_count"] or 0) != projected_page_count,
                    int(package["pages_needing_vision"] or 0) != pages_needing_vision,
                    int(package["has_figures"] or 0) != has_figures,
                    int(package["needs_vision_pass"] or 0) != needs_vision_pass,
                )
            )
        else:
            pages_needing_vision = int(package["pages_needing_vision"] or 0)
            has_figures = int(package["has_figures"] or 0)
            needs_vision_pass = int(package["needs_vision_pass"] or 0)
            package_aggregate_mismatch = False
        stale_package_aggregate_count += int(package_aggregate_mismatch)
        documents.append(
            {
                "document_id": document_id(asset_id),
                "source_family": "foipop",
                "asset_id": asset_id,
                "request_number": package["request_number"],
                "title": title,
                "description": package["description"],
                "source_type": package["source_type"],
                "domain_category": package["domain_category"],
                "organization_id": None,
                "decision_maker_raw": package["decision_maker"],
                "date_complete_received": package["date_complete_received"],
                "date_closed": package["date_closed"],
                "publication_date": package["publication_date"],
                "sort_date": package["date_closed"] or package["publication_date"] or package["date_complete_received"],
                "official_source_url": package["source_url"],
                "official_pdf_url": package["download_url"],
                "catalog_permalink": package["catalog_permalink"],
                "pdf_sha256": package["pdf_sha256"],
                "pdf_byte_size": package["pdf_byte_size"],
                "page_count": (
                    projected_page_count
                    if record_complete_page_scope
                    else int(package["page_count"] or projected_page_count)
                ),
                "exact_text_page_count": 0,
                "ocr_page_count": projected_page_count if record_complete_page_scope else int(package["page_count"] or 0),
                "mean_ocr_confidence": package["mean_ocr_confidence"],
                "has_figures": has_figures,
                "needs_vision_pass": needs_vision_pass,
                "pages_needing_vision": pages_needing_vision,
                "cleanup_status": "partial",
                "public_status": "published",
                "canonical_route": canonical_record_route(asset_id),
                "markdown_object_id": None,
                "text_object_id": None,
                "json_object_id": None,
                "created_at": GENERATED_AT,
                "updated_at": GENERATED_AT,
                "source_batch_id": batch_id,
                "raw_json": json_text(
                    {
                        "local_projection_scope_page_count": package_page_counts[asset_id],
                        "package_aggregate_mismatch": package_aggregate_mismatch,
                        "source_link_state": (
                            "official_source_available"
                            if package["source_url"] or package["download_url"]
                            else "metadata_debt"
                        ),
                        "source_link_fallback": package["catalog_permalink"],
                    }
                ),
            }
        )

    for page in pages:
        page_id = str(page["page_id"])
        asset_id = str(page["asset_id"])
        page_number = int(page["page_number"])
        classification_value = classifications_by_page.get(page_id)
        if isinstance(classifications_by_page, BatchedPageRows):
            classification = next(
                (
                    row
                    for row in classification_value or []
                    if int(row["is_current"] or 0) == 1
                ),
                None,
            )
        else:
            classification = classification_value
        text_candidates = text_by_page.get(page_id, [])
        primary_text = choose_primary_text(text_candidates, page)
        honesty = page_badge_honesty(page, primary_text, regions_by_page.get(page_id, []))
        page_projection = {
                "page_id": page_id,
                "document_id": document_id(asset_id),
                "asset_id": asset_id,
                "page_number": page_number,
                "text_source_primary": d1_text_source(primary_text["text_source"] if primary_text else page["text_source"]),
                "char_count": int(page["char_count"] or 0),
                "word_count": int(page["word_count"] or 0),
                "mean_conf": page["mean_conf"],
                "low_conf_word_count": page["low_conf_word_count"],
                "low_conf_fraction": page["low_conf_fraction"],
                "has_images": int(page["has_images"] or 0),
                "image_count": page["image_count"],
                "has_figure": int(page["has_figure"] or 0),
                "figure_count": page["figure_count"],
                "render_failed": int(page["render_failed"] or 0),
                "needs_vision_pass": int(page["needs_vision_pass"] or 0),
                "vision_reasons_json": page["vision_reasons_json"] or "[]",
                "page_type": classification["page_type"] if classification else "unknown",
                "layout_risk": classification["layout_risk"] if classification else "unknown",
                "ocr_quality": badge_honesty.cap(
                    str(classification["ocr_quality"]) if classification else "unknown",
                    honesty["ocr_quality_cap"],
                    badge_honesty.OCR_ORDER,
                ),
                "public_warning": classification["public_warning"] if classification else "none",
                "cleanup_status": cleanup_status(classification),
                "cleanup_priority": cleanup_priority(classification),
                "page_image_object_id": None,
                "page_json_object_id": None,
                "canonical_anchor": canonical_page_anchor(int(page["page_number"])),
                "source_batch_id": batch_id,
                "updated_at": GENERATED_AT,
                "raw_json": json_text(
                    {
                        "table_policy": table_policy.get("decision", "candidate_only"),
                        "badge_honesty": public_badge_honesty(honesty),
                    }
                ),
        }
        d1_pages.append(page_projection)
        fallback_rows = fallback_text_by_page.get(page_id, []) if fallback_text_by_page else []
        fallback_text = fallback_rows[0]["text"] if fallback_rows else page["text"]
        selected_text = str(primary_text["text"] if primary_text else fallback_text or "")
        page_export = {
            **page_projection,
            "primary_text_review_status": public_page_text_review_status(primary_text["review_status"]) if primary_text else None,
            "text": selected_text,
            "text_sha256": sha256_text(selected_text),
            "image_descriptions": [],
        }
        page_export["export_warnings"] = sorted(
            set(page_export_warnings(page_export)) | {f"badge_honesty:{w}" for w in honesty["warnings"]}
        )
        page_export["prefer_scan_default"] = honesty["prefer_scan_default"]
        page_export["quality_note"] = honesty["quality_note"]
        if classification:
            page_classifications.append(
                {
                    "classification_id": classification["classification_id"],
                    "page_id": page_id,
                    "model_run_id": classification["model_run_id"],
                    "prompt_version": classification["prompt_version"],
                    "classifier_version": classification["classifier_version"],
                    "page_type": classification["page_type"],
                    "layout_risk": classification["layout_risk"],
                    "ocr_quality": classification["ocr_quality"],
                    "needs_cleanup": int(classification["needs_cleanup"] or 0),
                    "cleanup_unit": classification["cleanup_unit"],
                    "public_warning": classification["public_warning"],
                    "confidence": classification["confidence"],
                    "reasons_json": classification["reasons_json"],
                    "evidence_json": classification["evidence_json"],
                    "uncertainty": classification["uncertainty"],
                    "recommended_next_action": classification["recommended_next_action"],
                    "is_current": int(classification["is_current"] or 0),
                    "review_status": classification["review_status"],
                    "created_at": classification["created_at"],
                    "raw_json": compact_json_text(classification["raw_json"]),
                }
            )

        for text_row in text_candidates:
            text = str(text_row["text"] or "")
            object_id = None
            if write_page_text_layer_objects:
                object_key = f"records/{asset_id}/pages/p{int(page['page_number']):04d}/text_layers/{text_row['page_text_id']}.txt"
                object_id = stable_id("artifact-object", "r2", object_key)
                file_info = write_object(output_dir, object_key, text)
                artifact_objects[object_id] = artifact_row(
                    object_id=object_id,
                    object_key=object_key,
                    content_type="text/plain; charset=utf-8",
                    file_info=file_info,
                    batch_id=batch_id,
                    metadata={"source_table": "foipop_page_texts", "page_text_id": text_row["page_text_id"]},
                )
            page_text_layers.append(
                {
                    "page_text_id": text_row["page_text_id"],
                    "page_id": page_id,
                    "layer_type": layer_type(text_row),
                    "text_source": text_row["text_source"],
                    "model_run_id": None,
                    "text_object_id": object_id,
                    "markdown_object_id": None,
                    "text_sha256": text_sha(text_row),
                    "snippet": snippet(text),
                    "char_count": len(text),
                    "word_count": count_words(text),
                    "confidence": text_row["confidence"],
                    "review_status": public_page_text_review_status(text_row["review_status"]),
                    "created_at": GENERATED_AT,
                    "provenance_json": public_page_text_provenance(text_row),
                    "raw_json": compact_json_text(text_row["raw_json"]),
                }
            )

        if primary_text:
            chunk_index_by_asset[asset_id] += 1
            chunk_index = chunk_index_by_asset[asset_id]
            chunk_id = f"foipop-chunk:{asset_id}:p{page_number:04d}:c{chunk_index:04d}"
            route = f"{canonical_record_route(asset_id)}#p{page_number:04d}-c{chunk_index:04d}"
            chunk_body = {
                "chunk_id": chunk_id,
                "page_id": page_id,
                "page_text_id": primary_text["page_text_id"],
                "route": route,
                "text": primary_text["text"],
            }
            object_id = None
            if write_search_chunk_objects:
                object_key = f"records/{asset_id}/chunks/{chunk_id}.json"
                object_id = stable_id("artifact-object", "r2", object_key)
                file_info = write_object(output_dir, object_key, json.dumps(chunk_body, ensure_ascii=False, indent=2) + "\n")
                artifact_objects[object_id] = artifact_row(
                    object_id=object_id,
                    object_key=object_key,
                    content_type="application/json",
                    file_info=file_info,
                    batch_id=batch_id,
                    metadata={"source": "foipop_search_chunk", "page_id": page_id},
                )
            search_chunks.append(
                {
                    "chunk_id": chunk_id,
                    "document_id": document_id(asset_id),
                    "page_id": page_id,
                    "page_text_id": primary_text["page_text_id"],
                    "chunk_index": chunk_index,
                    "route": route,
                    "title": f"{asset_id} p. {page_number}",
                    "snippet": snippet(str(primary_text["text"] or "")),
                    "snippet_sha256": sha256_text(snippet(str(primary_text["text"] or ""))),
                    "chunk_object_id": object_id,
                    "text_source": str(primary_text["text_source"]),
                    "confidence_bucket": badge_honesty.cap(
                        confidence_bucket(
                            text_row=primary_text,
                            page_row=page,
                            classification=classification,
                        ),
                        honesty["confidence_cap"],
                        badge_honesty.CONF_ORDER,
                    ),
                    "page_type": classification["page_type"] if classification else "unknown",
                    "has_figure": int(page["has_figure"] or 0),
                    "needs_vision_pass": int(page["needs_vision_pass"] or 0),
                    "public_warning": classification["public_warning"] if classification else "none",
                    "topic_tags_json": "[]",
                    "entity_tags_json": "[]",
                    "updated_at": GENERATED_AT,
                }
            )

        page_regions_list = regions_by_page.get(page_id, [])
        active_redaction_count = sum(
            1
            for reg in page_regions_list
            if reg["region_type"] == "redaction"
            and reg["review_status"] not in {"rejected", "superseded"}
        )
        for region in page_regions_list:
            region_raw = parse_json(region["raw_json"], {})
            region_raw_dict = region_raw if isinstance(region_raw, dict) else {}
            artifact_spec = artifact_spec_from_region_raw(region_raw_dict)
            public_raw = {
                **region_raw_dict,
                "foi_exec_009_table_policy": table_policy.get("decision", "candidate_only")
                if region["region_type"] == "table"
                else None,
            }
            representation = dict(public_representation_for_region(
                str(region["region_type"]),
                region_raw_dict,
            ))
            fabricated_redaction = region["region_type"] == "redaction" and badge_honesty.fabricated_redaction(
                redaction_facts(region_raw_dict),
                page_text=selected_text,
                page_redaction_count=active_redaction_count,
            )
            if fabricated_redaction:
                # A frame/table border, not a redaction: keep the row, never claim it.
                public_raw["badge_honesty"] = "fabricated_redaction_region"
            if artifact_spec:
                representation.setdefault("artifact_spec_available", True)
                representation.setdefault("artifact_spec_kind", artifact_spec.get("kind"))
                representation.setdefault(
                    "artifact_spec_version",
                    artifact_spec.get("schema_version") or artifact_spec.get("version"),
                )
            public_representation_cautions = structured_public_representation_cautions(
                str(region["region_type"]),
                region_raw_dict,
                representation,
            )
            if str(region["region_id"]) in residualized_region_ids:
                public_representation_cautions.append("candidate_witness_residualized")
            if region["region_type"] == "table":
                public_raw["public_projection_policy"] = "structured_evidence_with_context"
            if public_representation_cautions:
                public_raw["public_projection_policy"] = "provisional_structured_evidence_with_warning"
                public_raw["public_representation_cautions"] = public_representation_cautions
            artifact_export = export_region_artifact_spec(
                artifact_objects=artifact_objects,
                output_dir=output_dir,
                batch_id=batch_id,
                asset_id=asset_id,
                page_number=page_number,
                region_id=str(region["region_id"]),
                artifact_spec=artifact_spec,
            )
            if artifact_export:
                representation.update(artifact_export)
                public_raw["public_artifact_exports"] = artifact_export
                public_raw["public_projection_policy"] = "candidate_structured_artifact_exported"
            projected_text = region["text"]
            projected_description = region["description"]
            image_object_id = None
            if representation.get("strategy") == "serve_optimized_image":
                derivative_export = export_optimized_image_derivatives(
                    artifact_objects=artifact_objects,
                    output_dir=output_dir,
                    batch_id=batch_id,
                    asset_id=asset_id,
                    page_number=page_number,
                    region_id=str(region["region_id"]),
                    region_raw=public_raw,
                    bbox_json=region["bbox_json"],
                )
                public_raw["optimized_image_derivatives"] = derivative_export
                preferred_image_object_id = derivative_export.get("preferred_object_id")
                if isinstance(preferred_image_object_id, str):
                    image_object_id = preferred_image_object_id
                    representation["optimized_image_object_id"] = image_object_id
                    representation["status"] = "exported_candidate"
            d1_projected_text, d1_text_compaction = compact_d1_text(projected_text)
            d1_projected_description, d1_description_compaction = compact_d1_text(projected_description)
            d1_compactions = {
                key: value
                for key, value in {
                    "text": d1_text_compaction,
                    "description": d1_description_compaction,
                }.items()
                if value
            }
            if d1_compactions:
                public_raw["d1_field_compactions"] = d1_compactions
            public_raw["public_representation"] = representation
            page_regions.append(
                {
                    "region_id": region["region_id"],
                    "page_id": page_id,
                    "region_type": region["region_type"],
                    "bbox_json": region["bbox_json"],
                    "image_object_id": image_object_id,
                    "text": d1_projected_text,
                    "description": d1_projected_description,
                    "extraction_source": region["extraction_source"],
                    "model_run_id": None,
                    "confidence": region["confidence"],
                    "review_status": "rejected"
                    if fabricated_redaction
                    else "candidate"
                    if region["region_type"] == "table"
                    else public_region_review_status(region["review_status"]),
                    "raw_json": compact_json_text(public_raw),
                }
            )

        for description in image_descriptions_by_page.get(page_id, []):
            image_description = {
                "image_description_id": description["image_description_id"],
                "page_id": page_id,
                "region_id": description["region_id"],
                "image_object_id": description["image_artifact_id"],
                "model_run_id": description["model_run_id"],
                "prompt_version": description["prompt_version"],
                "image_scope": description["image_scope"],
                "figure_type": description["figure_type"],
                "image_usefulness": description["image_usefulness"],
                "alt_text": description["alt_text"],
                "long_description": description["long_description"],
                "visible_text_summary": description["visible_text_summary"],
                "organizing_tags_json": description["organizing_tags_json"] or "[]",
                "privacy_or_redaction_notes": description["privacy_or_redaction_notes"],
                "needs_focused_vision": int(description["needs_focused_vision"] or 0),
                "recommended_next_action": description["recommended_next_action"],
                "visual_signals_json": description["visual_signals_json"] or "[]",
                "confidence": description["confidence"],
                "is_current": int(description["is_current"] or 0),
                "review_status": description["review_status"],
                "created_at": description["created_at"],
                "raw_json": compact_json_text(description["raw_json"]),
            }
            image_descriptions.append(image_description)
            page_export["image_descriptions"].append(
                {
                    "image_description_id": image_description["image_description_id"],
                    "image_scope": image_description["image_scope"],
                    "figure_type": image_description["figure_type"],
                    "image_usefulness": image_description["image_usefulness"],
                    "alt_text": image_description["alt_text"],
                    "needs_focused_vision": bool(image_description["needs_focused_vision"]),
                    "recommended_next_action": image_description["recommended_next_action"],
                    "confidence": image_description["confidence"],
                }
            )
        page_export = public_page_labels(page_export)
        if isinstance(record_export_pages, DiskBackedRecordPages):
            record_export_pages.add(asset_id, page_export)
        else:
            record_export_pages.setdefault(asset_id, []).append(page_export)

    facet_counts: list[dict[str, Any]] = []
    facet_sources = {
        "source_type": Counter(row["source_type"] for row in documents if row.get("source_type")),
        "decision_maker": Counter(
            row["decision_maker_raw"] for row in documents if row.get("decision_maker_raw")
        ),
        "page_type": Counter(row["page_type"] for row in d1_pages),
        "public_warning": Counter(row["public_warning"] for row in d1_pages),
        "ocr_quality": Counter(row["ocr_quality"] for row in d1_pages),
        "text_source": Counter(row["text_source"] for row in search_chunks),
        "confidence_bucket": Counter(row["confidence_bucket"] for row in search_chunks),
        "region_type": Counter(row["region_type"] for row in page_regions),
    }
    for facet_name, counts in facet_sources.items():
        for value, count in sorted(counts.items()):
            facet_counts.append(
                {
                    "facet_count_id": stable_id("facet-count", batch_id, facet_name, value, "global"),
                    "facet_name": facet_name,
                    "facet_value": str(value),
                    "route_scope": "global",
                    "result_count": int(count),
                    "generated_at": GENERATED_AT,
                    "source_batch_id": batch_id,
                }
            )

    site_exports = build_site_export_artifacts(
        output_dir=output_dir,
        artifact_objects=artifact_objects,
        documents=documents,
        record_pages=record_export_pages,
        search_chunks=search_chunks,
        facet_counts=facet_counts,
        batch_id=batch_id,
        site_base_url=site_base_url,
        release_id=release_id,
    )
    if isinstance(text_by_page, BatchedPageRows):
        text_by_page.close()
    if fallback_text_by_page:
        fallback_text_by_page.close()
    for source_rows in (
        classifications_by_page,
        regions_by_page,
        image_descriptions_by_page,
    ):
        if isinstance(source_rows, BatchedPageRows):
            source_rows.close()
    if isinstance(record_export_pages, DiskBackedRecordPages):
        record_export_pages.close()

    # The exporter may build files using convenient logical paths, but no
    # release is allowed to publish those mutable paths.  Move the completed
    # tree once, then make every D1 artifact pointer release-scoped.
    r2_root = output_dir / "r2_objects"
    immutable_root = r2_root / "releases" / release_id
    if immutable_root.exists():
        raise ValueError(f"immutable release path already exists: {immutable_root}")
    immutable_root.mkdir(parents=True, exist_ok=False)
    for child in sorted(r2_root.iterdir()):
        if child.name == "releases":
            continue
        shutil.move(str(child), str(immutable_root / child.name))
    for artifact in artifact_objects.values():
        artifact["object_key"] = release_object_key(release_id, str(artifact["object_key"]))

    def ordered_output(rows: Any, key: Any) -> Any:
        return rows if isinstance(rows, DiskBackedRows) else sorted(rows, key=key)

    outputs = {
        "import_batches": [import_batch],
        "artifact_objects": sorted(artifact_objects.values(), key=lambda row: row["object_id"]),
        "public_release_artifacts": [
            {"release_id": release_id, "object_id": object_id}
            for object_id in sorted(artifact_objects)
        ],
        "documents": sorted(documents, key=lambda row: row["document_id"]),
        "pages": ordered_output(d1_pages, lambda row: (row["asset_id"], row["page_number"])),
        "prompt_versions": sorted(prompt_versions, key=lambda row: row["prompt_version"]),
        "model_runs": sorted(model_runs, key=lambda row: row["model_run_id"]),
        "page_classifications": ordered_output(
            page_classifications,
            lambda row: row["classification_id"],
        ),
        "page_text_layers": ordered_output(page_text_layers, lambda row: row["page_text_id"]),
        "page_regions": ordered_output(page_regions, lambda row: row["region_id"]),
        "image_descriptions": ordered_output(
            image_descriptions,
            lambda row: row["image_description_id"],
        ),
        "region_representations": sorted(
            region_representations,
            key=lambda row: row["region_representation_id"],
        ),
        "table_artifacts": sorted(table_artifacts, key=lambda row: row["table_artifact_id"]),
        "table_columns": sorted(table_columns, key=lambda row: row["table_column_id"]),
        "table_rows": sorted(table_rows, key=lambda row: row["table_row_id"]),
        "table_cells": sorted(table_cells, key=lambda row: row["table_cell_id"]),
        "chart_artifacts": sorted(chart_artifacts, key=lambda row: row["chart_artifact_id"]),
        "chart_axes": sorted(chart_axes, key=lambda row: row["chart_axis_id"]),
        "chart_series": sorted(chart_series, key=lambda row: row["chart_series_id"]),
        "chart_datapoints": sorted(chart_datapoints, key=lambda row: row["chart_datapoint_id"]),
        "diagram_artifacts": sorted(diagram_artifacts, key=lambda row: row["diagram_artifact_id"]),
        "diagram_nodes": sorted(diagram_nodes, key=lambda row: row["diagram_node_id"]),
        "diagram_edges": sorted(diagram_edges, key=lambda row: row["diagram_edge_id"]),
        "visual_evidence_crops": sorted(
            visual_evidence_crops,
            key=lambda row: row["visual_evidence_crop_id"],
        ),
        "search_chunks": ordered_output(search_chunks, lambda row: row["chunk_id"]),
        "facet_counts": sorted(facet_counts, key=lambda row: row["facet_count_id"]),
        "site_exports": sorted(site_exports, key=lambda row: row["site_export_id"]),
    }
    jsonl_dir = output_dir / "d1_jsonl"
    artifact_object_ids = set(artifact_objects)
    if hot_r2_only:
        nulled_missing_artifact_references = sum(
            write_jsonl_with_artifact_validation(
                jsonl_dir / f"{name}.jsonl",
                name,
                rows,
                artifact_object_ids,
            )
            for name, rows in outputs.items()
        )
    else:
        nulled_missing_artifact_references = null_missing_artifact_references(
            outputs,
            artifact_object_ids,
        )
        for name, rows in outputs.items():
            write_jsonl(jsonl_dir / f"{name}.jsonl", rows)

    d1_inventory = jsonl_inventory(jsonl_dir)
    # The payload inventory is sealed before the sentinel exists.  The
    # sentinel is derived from the completed manifest below and is therefore
    # deliberately excluded from r2_payload_objects.
    r2_payload_objects = release_r2_inventory(output_dir)
    sealed_payload = {
        "canonical_database": {"sha256": canonical_database_sha256},
        "d1_jsonl": d1_inventory,
        "manifest_version": PUBLIC_RELEASE_MANIFEST_VERSION,
        "projection": {
            "scope_identity": scope_identity,
            "site_base_url": site_base_url,
            "deployment_eligible": deployment_eligible,
            "output_profile": output_profile,
        },
        "r2_payload_objects": r2_payload_objects,
        "release_identity_content": release_identity_content,
        "schema": {"sha256": public_schema_sha256},
    }
    sealed_payload_sha256 = sha256_text(json_text(sealed_payload))
    manifest_without_digest = {
        "release_id": release_id,
        "sealed_payload_sha256": sealed_payload_sha256,
        **sealed_payload,
    }
    # v1.2 stores only this compact identity document in D1. Its sealed payload
    # digest commits to the complete inventories held in the full local
    # release manifest without exceeding D1's row and statement limits.
    control_without_digest = release_control_manifest(
        release_id=release_id,
        canonical_database_sha256=canonical_database_sha256,
        schema_sha256=public_schema_sha256,
        sealed_payload_sha256=sealed_payload_sha256,
    )
    manifest_sha256 = sha256_text(canonical_json_text(control_without_digest))
    control_manifest = release_control_manifest(
        release_id=release_id,
        canonical_database_sha256=canonical_database_sha256,
        schema_sha256=public_schema_sha256,
        sealed_payload_sha256=sealed_payload_sha256,
        manifest_sha256=manifest_sha256,
    )
    release_manifest = {
        **manifest_without_digest,
        "manifest_sha256": manifest_sha256,
    }
    (output_dir / "release-manifest.json").write_text(
        canonical_json_text(release_manifest) + "\n",
        encoding="utf-8",
    )
    sentinel_payload = canonical_json_text(release_sentinel_payload(
        release_id=release_id,
        canonical_database_sha256=canonical_database_sha256,
        schema_sha256=public_schema_sha256,
        sealed_payload_sha256=sealed_payload_sha256,
        manifest_sha256=manifest_sha256,
    )) + "\n"
    write_object(output_dir, release_object_key(release_id, "release-sentinel.json"), sentinel_payload)
    r2_physical_objects = release_r2_inventory(output_dir)
    # These control rows are intentionally not part of the sealed payload
    # inventory above: the manifest is what supplies their immutable values.
    # An exporter seals a candidate; only a deployment steward writes the one
    # active pointer and its activation receipt.
    write_jsonl(
        jsonl_dir / "public_releases.jsonl",
        [
            {
                "release_id": release_id,
                "canonical_database_sha256": canonical_database_sha256,
                "schema_sha256": public_schema_sha256,
                "sealed_payload_sha256": sealed_payload_sha256,
                "manifest_sha256": manifest_sha256,
                "manifest_json": canonical_json_text(control_manifest),
                "status": "sealed",
                "created_at": GENERATED_AT,
            }
        ],
    )
    write_jsonl(
        jsonl_dir / "public_release_objects.jsonl",
        [
            {
                "release_id": release_id,
                "object_key": row["object_key"],
                "byte_size": row["byte_size"],
                "sha256": row["sha256"],
                "content_type": None,
            }
            for row in r2_physical_objects
        ],
    )
    write_jsonl(jsonl_dir / "public_release_state.jsonl", [])
    write_jsonl(jsonl_dir / "public_release_leases.jsonl", [])
    write_jsonl(jsonl_dir / "public_release_receipts.jsonl", [])

    r2_physical_files = count_r2_object_files(output_dir)
    projection_role = "full_publication" if deployment_eligible else "bounded_delta_or_diagnostic"
    summary = {
        "generated_at": GENERATED_AT,
        "release": {
            "release_id": release_id,
            "canonical_database_sha256": canonical_database_sha256,
            "schema_sha256": public_schema_sha256,
            "sealed_payload_sha256": sealed_payload_sha256,
            "manifest_sha256": manifest_sha256,
            "manifest_path": str(output_dir / "release-manifest.json"),
            "activation": "not_activated_by_export",
        },
        "database": str(database),
        "output_dir": str(output_dir),
        "scope": effective_scope,
        "projection_role": projection_role,
        "deployment_eligible": deployment_eligible,
        "deployment_block_reason": (
            None
            if deployment_eligible
            else "Bounded or diagnostic projections are not complete public corpora and must not replace the all-record deployment."
        ),
        "scope_identity": scope_identity,
        "scope_asset_count": asset_manifest["asset_count"] if asset_manifest else len(packages),
        "asset_manifest": (
            {
                "path": asset_manifest["path"],
                "content_sha256": asset_manifest["content_sha256"],
                "sha256": asset_manifest["sha256"],
                "asset_count": asset_manifest["asset_count"],
            }
            if asset_manifest
            else None
        ),
        "batch_id": batch_id,
        "table_policy": table_policy.get("decision", "candidate_only"),
        "counts": {name: len(rows) for name, rows in outputs.items()},
        "r2_object_files": r2_physical_files,
        "r2_artifact_rows_added": len(outputs["artifact_objects"])
        - (existing_artifact_row_count if include_existing_artifact_rows else 0),
        "canonical_artifact_objects_seen": existing_artifact_row_count,
        "existing_artifact_rows_included": include_existing_artifact_rows,
        "nulled_missing_artifact_references": nulled_missing_artifact_references,
        "local_apply_search_chunks": bool(args.apply_local_search_chunks),
        "site_base_url": site_base_url,
        "hot_r2_only": hot_r2_only,
        "write_page_text_layer_objects": write_page_text_layer_objects,
        "write_search_chunk_objects": write_search_chunk_objects,
        "canonical_stable_record_count": len(packages),
        "projected_document_count": len(documents),
        "projected_record_route_count": sum(
            1
            for row in site_exports
            if row["export_type"] == "record_html"
        ),
        "missing_source_url_count": sum(
            1
            for row in documents
            if not row["official_source_url"] and not row["official_pdf_url"]
        ),
        "stale_package_aggregate_count": stale_package_aggregate_count,
    }
    (output_dir / "projection-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if args.apply_local_search_chunks:
        apply_local_search_chunks(
            database=database,
            artifact_objects=list(artifact_objects.values()),
            search_chunks=search_chunks,
        )
    for rows in outputs.values():
        if isinstance(rows, DiskBackedRows):
            rows.close()
    return summary


def apply_local_search_chunks(
    *,
    database: Path,
    artifact_objects: list[dict[str, Any]],
    search_chunks: list[dict[str, Any]],
) -> None:
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            for artifact in artifact_objects:
                local = local_artifact_row(artifact)
                columns = list(local)
                placeholders = ",".join("?" for _ in columns)
                assignments = ",".join(f"{column}=excluded.{column}" for column in columns if column != "object_id")
                connection.execute(
                    f"INSERT INTO foipop_public_artifacts ({','.join(columns)}) VALUES ({placeholders}) "
                    f"ON CONFLICT(object_id) DO UPDATE SET {assignments}",
                    [local[column] for column in columns],
                )
            projected_asset_ids = sorted({str(chunk["document_id"]).removeprefix("foipop:") for chunk in search_chunks})
            for index in range(0, len(projected_asset_ids), 500):
                asset_chunk = projected_asset_ids[index : index + 500]
                placeholders = ",".join("?" for _ in asset_chunk)
                connection.execute(
                    f"DELETE FROM foipop_search_chunks WHERE asset_id IN ({placeholders})",
                    asset_chunk,
                )
            for chunk in search_chunks:
                local = {
                    "chunk_id": chunk["chunk_id"],
                    "asset_id": chunk["document_id"].removeprefix("foipop:"),
                    "page_id": chunk["page_id"],
                    "page_text_id": chunk["page_text_id"],
                    "chunk_index": chunk["chunk_index"],
                    "route": chunk["route"],
                    "title": chunk["title"],
                    "snippet": chunk["snippet"],
                    "snippet_sha256": chunk["snippet_sha256"],
                    "chunk_artifact_id": chunk["chunk_object_id"],
                    "text_source": chunk["text_source"],
                    "confidence_bucket": chunk["confidence_bucket"],
                    "page_type": chunk["page_type"],
                    "has_figure": chunk["has_figure"],
                    "needs_vision_pass": chunk["needs_vision_pass"],
                    "public_warning": chunk["public_warning"],
                    "topic_tags_json": chunk["topic_tags_json"],
                    "entity_tags_json": chunk["entity_tags_json"],
                    "updated_at": chunk["updated_at"],
                    "raw_json": json_text({"projection_source": "FOI-EXEC-007"}),
                }
                columns = list(local)
                placeholders = ",".join("?" for _ in columns)
                assignments = ",".join(f"{column}=excluded.{column}" for column in columns if column != "chunk_id")
                connection.execute(
                    f"INSERT INTO foipop_search_chunks ({','.join(columns)}) VALUES ({placeholders}) "
                    f"ON CONFLICT(chunk_id) DO UPDATE SET {assignments}",
                    [local[column] for column in columns],
                )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seal-approval-registry", type=Path,
        help="PRIVATE issuer approval registry supplied independently of the compact candidate manifest")
    parser.add_argument("--seal-approval-sha256", help="Trusted SHA-256 pin for --seal-approval-registry")
    parser.add_argument("--dataset-admission-registry", type=Path,
        help="PRIVATE WP4 issuer dataset admission registry (foipop.dataset-admissions/v1); only datasets it admits are projected")
    parser.add_argument("--dataset-admission-sha256", help="Trusted SHA-256 pin for --dataset-admission-registry")
    parser.add_argument("--database", type=Path, help="canonical SQLite (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--record-artifact-manifest", type=Path,
        help="Opt into compact foipop.record-artifact/v1 projection from a pinned foipop.compact-input/v1 manifest; no canonical DB access.",
    )
    parser.add_argument(
        "--previous-compact-projection", type=Path,
        help="Prior sealed compact projection for hash-keyed content deltas (unchanged records emit no writes). "
             "A prior layout release is also the membership base: only new or content-changed records get a membership row.",
    )
    parser.add_argument(
        "--membership-root", action="store_true",
        help="Compact only: write a full membership root instead of a delta on the previous release "
             "(one row per member; resets the membership lineage).",
    )
    parser.add_argument("--table-policy-json", type=Path)
    parser.add_argument(
        "--scope",
        choices=["classified", "all", "assets", "changed-assets"],
        default="all",
        help=(
            "Projection scope. Defaults to all known FOIPOP pages so classification lag never hides "
            "records. Use assets with --asset-manifest for an explicit bounded record refresh."
        ),
    )
    parser.add_argument(
        "--asset-manifest",
        "--changed-asset-manifest",
        dest="asset_manifest",
        type=Path,
        help=(
            "Explicit bounded asset selection: newline-delimited IDs, a JSON array, or "
            "{\"asset_ids\": [...]}. Includes every page and zero-page record shell for each ID."
        ),
    )
    parser.add_argument("--limit", type=int)
    parser.add_argument(
        "--related-releases-json",
        type=Path,
        help="Compact mode: precomputed {record_id: [neighbour, ...]} map that fills each record's "
        "Related releases strip (e.g. OpenEmbed related_releases_6392.json).",
    )
    parser.add_argument(
        "--page-scans-state",
        type=Path,
        help="Compact mode: the AVIF page-image pipeline state SQLite (render_page_images_avif.py "
        "--state); its uploaded pages get the Text | Original scan reader toggle. Opened read-only.",
    )
    parser.add_argument(
        "--badge-honesty-manifest",
        type=Path,
        help="Compact mode (#152): audit_foipop_badge_honesty.py JSONL manifest; its prefer_scan_default "
        "and quality_note ride on each page scan into the reader.",
    )
    parser.add_argument("--site-base-url", required=True)
    parser.add_argument(
        "--acknowledge-full-export",
        action="store_true",
        help="Acknowledge a corpus-wide export when --scope all is used without --limit.",
    )
    parser.add_argument(
        "--allow-pending",
        action="store_true",
        help="Preview only: export even while foipop_pages rows still carry "
        "text_source='pending_dec2026_import' (blank pages awaiting the corpus rescue).",
    )
    parser.add_argument(
        "--min-free-bytes",
        type=int,
        default=DEFAULT_MIN_FREE_BYTES,
        help="Minimum free bytes required on the output filesystem before export.",
    )
    parser.add_argument("--apply-local-search-chunks", action="store_true")
    parser.add_argument(
        "--hot-r2-only",
        action="store_true",
        help="Only write public hot-path R2 objects; omit cold per-page text layer and search chunk objects.",
    )
    parser.add_argument(
        "--omit-page-text-layer-objects",
        action="store_true",
        help="Do not write one R2 object per page text layer; D1 text_object_id values are left null.",
    )
    parser.add_argument(
        "--omit-search-chunk-objects",
        action="store_true",
        help="Do not write one R2 object per search chunk; D1 chunk_object_id values are left null.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        summary = build_projection(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
