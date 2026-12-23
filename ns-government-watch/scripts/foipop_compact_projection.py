#!/usr/bin/env python3
"""Sealed, local-only record-artifact projection. No canonical or Cloudflare I/O.

Wire contracts and recovery procedure: architecture/compact-projection.md.
"""
from __future__ import annotations

import gzip
import hashlib
import importlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

from foipop_public_notices import warning_search_text

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "schema/public_compact_d1.sql"
STYLESHEET_PATH = ROOT / "record-artifacts/record-artifact.css"
STORE_SCHEMA = "foipop.compact-store/v2"
INPUT_SCHEMA = "foipop.compact-input/v1"
# v1 releases (the live ones) keep full release_records membership and a D1 row that pins a
# presentation-inclusive record manifest. v2 releases carry the compact layout: membership
# as a delta chain and presentation in an R2 index (architecture/compact-projection.md).
LEGACY_RELEASE_SCHEMA = "foipop.compact-release/v1"
RELEASE_SCHEMA = "foipop.compact-release/v2"
LEGACY_RECORD_SCHEMA = "foipop.compact-record/v2"
RECORD_SCHEMA = "foipop.compact-record/v3"
CONTENT_SCHEMA = "foipop.compact-content/v1"
LAYOUT_SCHEMA = "foipop.compact-layout/v1"
PRESENTATION_INDEX_SCHEMA = "foipop.compact-presentation-index/v1"
PRESENTATION_SHARD_SCHEMA = "foipop.compact-presentation-shard/v1"
# A record request walks at most this many membership levels in one indexed query. A
# presentation-only release adds no level, so only content-changing releases count.
MAX_LINEAGE = 128
# Sealed schema bytes a retained prior projection may carry. Later schema edits are
# additive, so a projection sealed under an older schema still verifies (and rolls back).
ACCEPTED_SCHEMA_SHA256 = {
    "be131e621cd6b00b3593979965c21e5414b01683c3acbc7636d0468a122284bd",  # compact-store/v2 before the layout tables
}
MIN_FREE_BYTES = 64 * 1024**3
CONTENT_TABLES = ("record_search_sets", "records", "record_search_segments", "record_facets")
SEARCH_TABLES = {"record_search_sets", "record_search_segments"}
FORMAT_TYPES = {"html": "text/html; charset=utf-8", "text": "text/plain; charset=utf-8",
                "json": "application/json", "provenance": "application/json"}
DESCRIPTOR_FIELDS = {"object_key", "sha256", "byte_size", "logical_sha256", "logical_byte_size",
                     "content_type", "content_encoding"}
# WP6 dataset export. The dataset document stays the frozen WP0 contract; this
# module only derives public download surfaces from it and never upgrades a cell.
DATASET_SCHEMA = "foipop.table-dataset/v1"
DATASET_FORMAT_TYPES = {"json": "application/json", "long_csv": "text/csv; charset=utf-8",
                        "wide_csv": "text/csv; charset=utf-8", "html": "text/html; charset=utf-8"}
# The table's own page (format `html`): the full table, per-row evidence and citation,
# rendered by the trusted record renderer from the public JSON. The record page shows a
# light card that links it, so the record HTML stays small.
RENDERER_CLI = ROOT / "record-artifacts/dist/cli.js"
DATASET_ENTRY_FIELDS = {"dataset_id", "revision", "source_revision", "block_id", "title", "page_first",
                        "page_last", "coverage", "topology_complete", "csv", "formats"}
CATALOGUE_SCHEMA = "foipop.dataset-catalogue/v1"
# WP4: only a dataset the independent issuer admitted may be projected. The registry
# arrives through a separate pinned channel (path + sha256), like the seal approvals.
DATASET_ADMISSIONS_SCHEMA = "foipop.dataset-admissions/v1"
DATASET_ADMISSION_SCHEMA = "foipop.dataset-admission/v1"
CATALOGUE_FORMAT_TYPES = {"json": "application/json", "html": "text/html; charset=utf-8"}
CATALOGUE_ENTRY_FIELDS = {"record_id", "dataset_id", "revision", "source_revision", "title", "page_first",
                          "page_last", "coverage", "topology_complete", "official_source_url",
                          "official_pdf_url", "formats"}
# A spreadsheet-safe CSV prefixes a leading formula sigil. JSON keeps the exact raw
# string; the transformation is recorded on every dataset entry (`csv`).
CSV_NEUTRALISATION = "apostrophe-prefix"
CSV_FORMULA_PREFIXES = frozenset("=+-@\t\r\n")
# A bare signed decimal is a number to every spreadsheet, never a formula, so it
# must stay byte-exact (a neutralised ``'-0.50`` no longer parses as a number).
CSV_BARE_NUMBER = re.compile(r"^[+-]?\d+(\.\d+)?$")
DATASET_CSV_COLUMNS = ("dataset_id", "dataset_revision", "record_id", "block_id", "title", "cell_id",
                       "part_id", "page_number", "part_bbox", "source_bbox", "row", "column", "rowspan",
                       "colspan", "role", "headers", "unit", "raw", "value", "state", "basis",
                       "verification", "reason", "display", "row_kind", "caption")
# The wide CSV's last column says what each row is. A printed total or subtotal row
# (dataset ``row_kinds``) keeps its verified values; leave it out of any column sum.
WIDE_ROW_KIND_COLUMN = "row_kind"


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def encoded(value: Any) -> bytes:
    return (canonical(value) + "\n").encode("utf-8")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require_digest(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("expected lowercase SHA256")
    return value


def module(name: str) -> Any:
    # Also works when the legacy exporter is loaded by importlib in its tests.
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    return importlib.import_module(name)


def within(directory: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError("invalid relative member path")
    path = Path(relative)
    if path.is_absolute() or any(part in {"..", "."} for part in relative.split("/")):
        raise ValueError("member path must stay inside its sealed directory")
    resolved = (directory / path).resolve()
    if not resolved.is_relative_to(directory.resolve()):
        raise ValueError("member path escapes sealed directory")
    return resolved


def json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def free_floor(path: Path, minimum: int) -> None:
    ancestor = path
    while not ancestor.exists():
        ancestor = ancestor.parent
    if shutil.disk_usage(ancestor).free < max(MIN_FREE_BYTES, minimum):
        raise ValueError("compact projection paused: less than required 64 GiB free floor")


def put_object(output: Path, data: bytes, content_type: str, *, compress: bool = True) -> list[dict[str, Any]]:
    """Deterministic identity and gzip objects; manifests own membership, not D1."""
    logical = digest(data)
    result = []
    for encoding, payload in [("identity", data)] + ([("gzip", gzip.compress(data, mtime=0))] if compress else []):
        stored = digest(payload)
        key = f"objects/sha256/{stored}"
        path = within(output / "r2_objects", key)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if file_digest(path) != stored:
                raise ValueError("immutable object already exists with different bytes")
        else:
            path.write_bytes(payload)
        result.append({"object_key": key, "sha256": stored, "byte_size": len(payload),
                       "logical_sha256": logical, "logical_byte_size": len(data),
                       "content_type": content_type, "content_encoding": encoding})
    return result


def inventory_add(inventory: dict[str, dict[str, Any]], descriptors: list[dict[str, Any]]) -> None:
    for descriptor in descriptors:
        key = descriptor["object_key"]
        if key in inventory and inventory[key] != descriptor:
            raise ValueError("same object key has conflicting encoding/type metadata")
        inventory[key] = descriptor


def check_object(root: Path, descriptor: dict[str, Any]) -> None:
    if set(descriptor) != DESCRIPTOR_FIELDS:
        raise ValueError("invalid object descriptor fields")
    stored = require_digest(descriptor["sha256"])
    require_digest(descriptor["logical_sha256"])
    if descriptor["object_key"] != f"objects/sha256/{stored}":
        raise ValueError("object is not content-addressed")
    if descriptor["content_encoding"] not in {"identity", "gzip"}:
        raise ValueError("unsupported content encoding")
    if descriptor["content_type"] not in {*FORMAT_TYPES.values(), *DATASET_FORMAT_TYPES.values(),
                                          *CATALOGUE_FORMAT_TYPES.values(), "text/css; charset=utf-8",
                                          "image/png", "image/webp", "image/avif"}:
        raise ValueError("unsupported public content type")
    for field in ("byte_size", "logical_byte_size"):
        if type(descriptor[field]) is not int or descriptor[field] < 0:
            raise ValueError("invalid object size")
    path = within(root, descriptor["object_key"])
    if path.stat().st_size != descriptor["byte_size"] or file_digest(path) != stored:
        raise ValueError("stored object size/hash mismatch")
    hasher = hashlib.sha256()
    size = 0
    opener = gzip.open if descriptor["content_encoding"] == "gzip" else open
    try:
        with opener(path, "rb") as stream:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > descriptor["logical_byte_size"]:
                    raise ValueError("decoded object exceeds declared size")
                hasher.update(chunk)
    except (OSError, EOFError) as exc:
        raise ValueError("invalid compressed object") from exc
    if (size, hasher.hexdigest()) != (descriptor["logical_byte_size"], descriptor["logical_sha256"]):
        raise ValueError("logical object size/hash mismatch")


def logical_matches(descriptor: dict[str, Any], data: bytes) -> bool:
    return (descriptor["logical_sha256"], descriptor["logical_byte_size"]) == (digest(data), len(data))


def csv_neutralise(value: Any) -> Any:
    """Prefix spreadsheet formula sigils; quoting alone does not stop execution.

    A bare number is left exact: ``-0.50`` and ``+12.50`` are values, not formulas.
    """
    if not isinstance(value, str) or value[:1] not in CSV_FORMULA_PREFIXES:
        return value
    return value if CSV_BARE_NUMBER.fullmatch(value) else "'" + value


def csv_bytes(rows: Any) -> bytes:
    import csv
    import io
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    for row in rows:
        writer.writerow([csv_neutralise(value) for value in row])
    return buffer.getvalue().encode("utf-8")


def dataset_page(cell: dict[str, Any], parts: dict[str, dict], default_page: int) -> int:
    part = parts.get(cell["part"])
    return part["page_number"] if part else default_page


def dataset_cell_display(cell: dict[str, Any], page_number: int) -> str:
    """The only public reading of a cell: a verified raw string, else the residual slot.

    Never a number, 0 or blank for an unverified/residual cell.
    """
    if cell["verification"] == "verified":
        return cell["raw"]
    return f"not verified — see PDF p.{page_number}"


def dataset_cell_raw(cell: dict[str, Any], page_number: int) -> str:
    """CSV literal column: the exact raw only for a verified cell, else the slot text."""
    return cell["raw"] if cell["verification"] == "verified" else dataset_cell_display(cell, page_number)


def dataset_search_anchor(dataset: dict[str, Any]) -> str:
    """A record-page id a search hit can land on: the table's card (or embedded table),
    ``table-<dataset_id>``, which the record page always prints for an exported dataset.
    A text-only record has no ``page-N`` section, so a page anchor could miss."""
    return f"table-{dataset['dataset_id']}"


def dataset_page_options(record_id: str, dataset: dict[str, Any], format_keys: set[str], *,
                         request_number: str, site_base_url: str) -> dict[str, Any]:
    """Render options for one table page. Only the declared download keys reach the page
    (descriptors are not render input), so the page is reproducible from the JSON."""
    keys = sorted(format_keys & {"json", "long_csv", "wide_csv"}) + ["html"]
    options: dict[str, Any] = {"datasetExport": {"dataset_id": dataset["dataset_id"], "revision": dataset["revision"],
                                                 "formats": dict.fromkeys(keys, {})},
                               "recordURL": f"/records/{quote(record_id, safe='')}"}
    if request_number:
        options["requestNumber"] = request_number
    if site_base_url.startswith("https://"):
        options["siteOrigin"] = site_base_url.rstrip("/")
    return options


def render_dataset_page(dataset: dict[str, Any], stylesheet_url: str, options: dict[str, Any]) -> str:
    """The table page HTML from the trusted renderer (`cli.js --dataset-page`)."""
    if not RENDERER_CLI.is_file():
        raise RuntimeError("trusted renderer is not built; run npm ci && npm run build in record-artifacts")
    proc = subprocess.run(["node", str(RENDERER_CLI), stylesheet_url, "--dataset-page"],
                          input=canonical({"dataset": dataset, "options": options}), text=True, encoding="utf-8",
                          capture_output=True, timeout=120, check=True)
    return json.loads(proc.stdout)["html"]


def dataset_row_kind(dataset: dict[str, Any], row: int) -> str:
    """``total``/``subtotal`` for a printed total row, ``header`` for a column-heading row,
    else ``data``. The kind is the dataset's own (WP3 ``row_kinds``), never recomputed here."""
    for kind in dataset.get("row_kinds", []):
        if kind["row"] == row:
            return kind["kind"]
    if any(cell["role"] == "column_header" and cell["row"] <= row < cell["row"] + cell["rowspan"]
           for cell in dataset["cells"]):
        return "header"
    return "data"


def dataset_long_rows(dataset: dict[str, Any]) -> list[list[Any]]:
    parts = {part["id"]: part for part in dataset["parts"]}
    default_page = dataset["parts"][0]["page_number"]
    box = lambda value: json.dumps(value, separators=(",", ":")) if value is not None else ""
    rows = [list(DATASET_CSV_COLUMNS)]
    kinds = {row: dataset_row_kind(dataset, row) for row in range(dataset["row_count"])}
    # The line printed above the table (WP3, two witnesses), repeated like the title.
    caption = (dataset.get("caption") or {}).get("text", "")
    for cell in dataset["cells"]:
        part = parts.get(cell["part"])
        page = dataset_page(cell, parts, default_page)
        verified = cell["verification"] == "verified"
        rows.append([
            dataset["dataset_id"], dataset["revision"], dataset["record_id"], dataset["block_id"] or "",
            dataset["title"], cell["id"], cell["part"] or "", page, box(part["bbox"] if part else None),
            box(cell["source_bbox"]), cell["row"], cell["column"], cell["rowspan"], cell["colspan"],
            cell["role"], " ".join(cell["headers"]), cell["unit"], dataset_cell_raw(cell, page),
            (cell["value"] or "") if verified else "", cell["state"], cell["basis"], cell["verification"],
            cell["reason"] or "", dataset_cell_display(cell, page), kinds[cell["row"]], caption,
        ])
    return rows


def dataset_topology(dataset: dict[str, Any]) -> tuple[bool, dict[tuple[int, int], dict]]:
    """A clean unspanned lattice: every declared slot covered by exactly one cell."""
    slots: dict[tuple[int, int], dict] = {}
    for cell in dataset["cells"]:
        if cell["rowspan"] != 1 or cell["colspan"] != 1:
            return False, {}
        key = (cell["row"], cell["column"])
        if key in slots:
            return False, {}
        slots[key] = cell
    expected = {(row, column) for row in range(dataset["row_count"])
                for column in range(dataset["column_count"])}
    return (set(slots) == expected and len(slots) == dataset["row_count"] * dataset["column_count"]), \
        ({key: slots[key] for key in expected} if set(slots) == expected else {})


def dataset_wide_rows(dataset: dict[str, Any]) -> list[list[str]]:
    """Rectangular analysis view; only called when dataset_topology() is complete."""
    _, slots = dataset_topology(dataset)
    parts = {part["id"]: part for part in dataset["parts"]}
    default_page = dataset["parts"][0]["page_number"]
    page_of = {cell["id"]: dataset_page(cell, parts, default_page) for cell in dataset["cells"]}
    headers = []
    for column in range(dataset["column_count"]):
        labels: list[str] = []
        for row in range(dataset["row_count"]):
            cell = slots[(row, column)]
            if cell["role"] != "column_header":
                break
            # Only a verified header reading becomes a column name; an unverified or
            # residual header cell contributes the same status placeholder as a data cell.
            label = dataset_cell_display(cell, page_of[cell["id"]])
            if label and label not in labels:
                labels.append(label)
        headers.append(" / ".join(labels) if labels else f"Column {column + 1}")
    rows = [headers + [WIDE_ROW_KIND_COLUMN]]
    for row in range(dataset["row_count"]):
        cells = [slots[(row, column)] for column in range(dataset["column_count"])]
        if all(cell["role"] == "column_header" for cell in cells):
            continue
        rows.append([dataset_cell_display(cell, page_of[cell["id"]]) for cell in cells]
                    + [dataset_row_kind(dataset, row)])
    return rows


def public_dataset_readings(dataset: dict[str, Any]) -> dict[str, Any]:
    """The only public dataset JSON: every non-verified reading is dropped.

    Unverified and residual cells keep their status, basis and reason, but their raw
    text, parsed value and witness reads never leave the internal document. Residual
    cells stay empty (the frozen contract forbids raw on a residual slot); an
    unverified cell carries the same status placeholder the CSV and renderer use. The
    redacted document is re-sealed so it is still a valid foipop.table-dataset/v1 and
    its revision certifies exactly the public bytes.
    """
    parts = {part["id"]: part for part in dataset["parts"]}
    default_page = dataset["parts"][0]["page_number"]
    cells = []
    for cell in dataset["cells"]:
        if cell["verification"] == "verified":
            cells.append(cell)
            continue
        raw = "" if cell["verification"] == "residual" else dataset_cell_display(
            cell, dataset_page(cell, parts, default_page))
        cells.append({**cell, "raw": raw, "value": None, "witnesses": []})
    return module("foipop_record_artifact").seal_table_dataset({**dataset, "cells": cells})


def catalogue_entry(record: dict[str, Any], dataset: dict[str, Any]) -> dict[str, Any]:
    return {key: (record[key] if key in ("record_id", "official_source_url", "official_pdf_url")
                  else dataset[key]) for key in CATALOGUE_ENTRY_FIELDS}


def catalogue_document(entries: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(entries, key=lambda entry: (entry["record_id"], entry["dataset_id"]))
    return {"schema": CATALOGUE_SCHEMA, "datasets": ordered}


SITE_HEADER = ('<header class="site-header ui"><div class="wrap"><a class="brand" href="/">NS-FOI '
               '<small>Nova Scotia FOI releases</small></a><nav class="site-nav" aria-label="Site">'
               '<a href="/">Search</a><a href="/records" aria-current="page">Browse</a>'
               '<a href="/methods">About this site</a></nav></div></header>')
SITE_FOOTER = ('<footer class="site-footer ui"><div class="wrap"><p><strong>NS-FOI is a research copy, not the '
               'official government source.</strong> Every record links to the original PDF published by the '
               'Province of Nova Scotia. Check the original before you rely on or quote any text.</p>'
               '<p><a href="/methods">How this site works</a> · <a href="/methods">Download data and '
               'formats</a></p></div></footer>')


def dataset_data_pages(dataset: dict[str, Any]) -> tuple[int, int]:
    """First and last page of the parts that hold data rows (all parts when none do).

    A continuation's inherited header is a leading header-only part printed on an earlier
    page; it names where the column headings come from, not a page of rows, so it never
    widens the page span shown for the dataset (review-final P1-A).
    """
    with_data = {cell["part"] for cell in dataset["cells"] if cell["role"] == "data"}
    pages = [part["page_number"] for part in dataset["parts"] if part["id"] in with_data] or \
        [part["page_number"] for part in dataset["parts"]]
    return min(pages), max(pages)


# The selector's generic title (``foipop_table_selector.dataset_title``): data pages, and the
# page of an inherited header in brackets. Older seals used "Table, PDF pages 4-228".
_PAGES = r"[0-9]+(?:(?:, | to |-|\u2013)[0-9]+)*"
GENERIC_DATASET_TITLE = re.compile(rf"Table(?:, PDF pages? {_PAGES}(?: \(column headings on pages? {_PAGES}\))?)?")


def catalogue_html(entries: list[dict[str, Any]]) -> str:
    """One sealed R2 catalogue page for the release's table datasets. No new D1 table."""
    from html import escape
    rows = []
    for entry in sorted(entries, key=lambda item: (item["record_id"], item["dataset_id"])):
        coverage = entry["coverage"]
        pages = (f"p.{entry['page_first']}" if entry["page_first"] == entry["page_last"]
                 else f"p.{entry['page_first']}–{entry['page_last']}")
        # A generic sealed title names the table by its pages; the catalogue uses the same
        # short name as the record and table pages ("Table from PDF page 228").
        title = entry["title"] or entry["record_id"]
        if GENERIC_DATASET_TITLE.fullmatch(title or ""):
            title = (f"Table from PDF page {entry['page_first']}" if entry["page_first"] == entry["page_last"]
                     else f"Table from PDF pages {entry['page_first']} to {entry['page_last']}")
        source = ([f'<a class="ext" href="{escape(entry["official_source_url"])}">Government page</a>']
                  if entry["official_source_url"] else [])
        if entry["official_pdf_url"]:
            source.append(f'<a class="ext" href="{escape(entry["official_pdf_url"])}">Original PDF</a>')
        rows.append('<tr>' + f'<th scope="row"><a href="/records/{quote(entry["record_id"], safe="")}">'
                    f'{escape(title)}</a></th>' +
                    f'<td>{escape(entry["record_id"])}</td><td class="num">{coverage["verified"]} of '
                    f'{coverage["total"]}</td><td class="num">{escape(pages)}</td>' +
                    f'<td>{" · ".join(source) or "No official link recorded."}</td></tr>')
    table = ('<div class="wide-scroll" tabindex="0" role="region" aria-label="Table datasets">'
             '<table><caption>Tables turned into data files</caption><thead><tr><th scope="col">Table</th>'
             '<th scope="col">Record</th><th scope="col" class="num">Verified cells</th>'
             '<th scope="col" class="num">PDF pages</th><th scope="col">Official source</th></tr></thead>'
             f'<tbody>{"".join(rows)}</tbody></table></div>') if rows else '<p>No table datasets are in this release yet.</p>'
    hint = ('<p class="hint">A verified cell was read the same way by two independent methods. Cells we could '
            'not verify stay in the files with their reason and point at the PDF page. The PDF is the official '
            'version. Download links for each table are on its record page.</p>')
    return ('<!doctype html><html lang="en-CA"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="color-scheme" content="light dark"><title>Table datasets | NS-FOI</title>'
            '<link rel="stylesheet" href="/assets/compact-catalog.css"></head><body>'
            '<a class="skip" href="#main">Skip to main content</a>' + SITE_HEADER +
            '<main id="main" class="wrap"><h1 id="datasets-title">Table datasets</h1>' + hint + table +
            '</main>' + SITE_FOOTER + '</body></html>\n')


def record_metadata(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) - {"title", "request_number", "organization", "published_date"}:
        raise ValueError("metadata must use the compact allowlist")
    result = {key: value.get(key, "") for key in ("title", "request_number", "organization", "published_date")}
    if any(not isinstance(v, str) for v in result.values()):
        raise ValueError("metadata values must be strings")
    # Bound metadata, never truncate it or source text to get under a D1 limit.
    if len(encoded(result)) > 64 * 1024:
        raise ValueError("metadata exceeds 64KiB; requires explicit schema adaptation")
    return result


def facet_rows(record_id: str, version: str, metadata: dict, quality: dict, root: dict, provenance=None) -> list[dict]:
    safety = importlib.import_module("foipop_record_artifact")
    selected = safety._references(root)
    selected_evidence = [e for e in (provenance or {}).get("evidence", []) if e["id"] in selected]
    values: dict[str, Any] = {}
    for key in ("public_warning", "ocr_quality", "confidence_bucket"):
        values[key] = []
        for q in [quality, *(b["quality"] for b in root["blocks"]), *(e["quality"] for e in selected_evidence)]:
            value = q.get(key)
            values[key].extend(value if isinstance(value, list) else [value])
    # Typed states are authoritative even when old producers omitted a warning.
    values["redaction_presence"] = "present" if safety.has_redactions(root) or safety.has_redactions(selected_evidence) else "unknown"
    no_warning = {"none", "no_warning", "warning_free"}
    if set(values["public_warning"]) - no_warning - {None, ""}:
        values["public_warning"] = [v for v in values["public_warning"] if v not in no_warning]
    values.update({"source_type": "foipop", "organization": metadata["organization"], "source_availability":
                   "available" if root["official_pdf_url"] else "missing"})
    # Wave 3 (#120): sections cited per block, scanned like /transparency so its links agree.
    exemptions = importlib.import_module("foipop_exemptions")
    values["exemption"] = sorted({c for b in root["blocks"] for t in exemptions.strings(b["content"]) for c in exemptions.cited(t)})
    kinds = {b["kind"] for b in root["blocks"]}
    values["has_tables"] = "1" if "table" in kinds else None
    values["has_visuals"] = "1" if kinds & {"chart", "diagram", "image"} else None
    rows = []
    for facet, items in sorted(values.items()):
        for value in sorted(set(items if isinstance(items, list) else [items]) - {None, ""}):
            rows.append({"record_id": record_id, "artifact_version": version, "facet": facet, "value": value})
    return rows


def control_for(manifest: dict, manifest_sha: str) -> dict:
    """The sealed control: D1 ``manifest_json`` and the R2 sentinel, checked by Worker readiness.

    A layout release also binds ``layout_sha256``, the digest of its exact D1
    ``release_layouts`` row. The Worker recomputes it from the row it reads, so a forged or
    extra layout row fails readiness instead of changing what is served (review P1-1). The
    extra field also fails the exact-shape check of a pre-layout Worker, so a code rollback to
    one while a layout release is active shows the preview as unavailable, not empty (P1-2).
    """
    release_id = manifest["release_id"]
    control = {"schema": STORE_SCHEMA, "release_id": release_id,
               "schema_sha256": manifest["schema_sha256"],
               "input_generation_sha256": manifest["input_generation_sha256"],
               "sealed_payload_sha256": manifest["sealed_payload_sha256"],
               "manifest_key": f"releases/{release_id}/release-manifest.json", "manifest_sha256": manifest_sha}
    if manifest.get("schema") == RELEASE_SCHEMA:
        control["layout_sha256"] = digest(encoded(layout_row(manifest)))
    return control


def release_row(manifest: dict, manifest_sha: str) -> dict:
    control = control_for(manifest, manifest_sha)
    return {**{k: v for k, v in control.items() if k not in ("schema", "layout_sha256")},
            "sentinel_key": f"releases/{manifest['release_id']}/release-sentinel.json",
            "sentinel_sha256": digest(encoded(control)), "manifest_json": canonical(control),
            "status": "sealed", "created_at": "1970-01-01T00:00:00Z"}


def content_document(record_id: str, search_version: str, source_url: Any, pdf_url: Any, quality: Any,
                     metadata: dict[str, str], facets: list[list[str]]) -> dict[str, Any]:
    """The D1 content identity of one record: the fields its D1 rows carry, nothing else.

    ``sha256(encoded(content))`` is the D1 ``artifact_version`` / ``record_hash`` and the
    content object's key, so a D1 row is reproducible from this document alone.
    """
    return {"schema": CONTENT_SCHEMA, "record_id": record_id, "search_version": search_version,
            "official_source_url": source_url, "official_pdf_url": pdf_url, "quality": quality,
            "metadata": metadata, "facets": facets}


def membership_digest(pairs: list[tuple[str, str]]) -> str:
    return digest(encoded([list(pair) for pair in sorted(pairs)]))


def release_lineage(manifest: dict) -> list[str]:
    """Membership levels of a layout release, oldest first (see public_compact_d1.sql)."""
    layout = manifest["layout"]
    return [*layout["base_lineage"], *([manifest["release_id"]] if layout["membership_change_count"] else [])]


def layout_row(manifest: dict) -> dict[str, Any]:
    layout = manifest["layout"]
    index = layout["presentation_index"]
    return {"release_id": manifest["release_id"], "layout_schema": LAYOUT_SCHEMA,
            "membership_base_release_id": layout["membership_base_release_id"],
            "membership_lineage_json": canonical(release_lineage(manifest)),
            "membership_change_count": layout["membership_change_count"], "member_count": layout["member_count"],
            "membership_sha256": layout["membership_sha256"], "presentation_index_key": index["object_key"],
            "presentation_index_sha256": index["sha256"]}


def sealed_manifest(path: Path) -> dict[str, Any]:
    """Canonical-form and seal check only; verify_projection() still checks every object."""
    raw = (path / "release-manifest.json").read_bytes()
    manifest = json.loads(raw)
    payload = {k: v for k, v in manifest.items() if k not in {"release_id", "sealed_payload_sha256"}}
    seal = digest(encoded(payload))
    if raw != encoded(manifest) or seal != manifest.get("sealed_payload_sha256") or \
            manifest.get("release_id") != f"foipop-compact-{seal[:24]}":
        raise ValueError("compact manifest seal mismatch")
    return manifest


def membership_base(previous: Path | None, *, root: bool = False) -> dict[str, Any]:
    """The membership a new release inherits.

    No previous, a previous legacy (v1) release, or an explicit root gives a membership
    root: every member gets a row. A previous layout release is the base: only new or
    content-changed records get a row and the rest are inherited through the lineage.
    """
    if previous is None:
        return {"release_id": None, "lineage": [], "members": []}
    manifest = sealed_manifest(previous)
    if manifest.get("schema") != RELEASE_SCHEMA or root:
        return {"release_id": manifest["release_id"], "lineage": [], "members": []}
    return {"release_id": manifest["release_id"], "lineage": release_lineage(manifest),
            "members": sorted((r["record_id"], r["artifact_version"]) for r in manifest["records"])}


def presentation_shard(record_id: str) -> str:
    return digest(record_id.encode("utf-8"))[:2]


def facet_counts(pairs: Any) -> list[list[Any]]:
    """Release-wide facet counts, distinct records, in the Worker's facet order (facet, count
    desc, value). ``pairs`` yields (record_id, facet, value)."""
    counts: dict[tuple[str, str], set[str]] = {}
    for record_id, facet, value in pairs:
        counts.setdefault((facet, value), set()).add(record_id)
    return [[facet, value, len(ids)] for (facet, value), ids in
            sorted(counts.items(), key=lambda item: (item[0][0], -len(item[1]), item[0][1]))]


def write_presentation_index(output: Path, inventory: dict[str, dict], presentation: dict[str, dict],
                             facets: list[list[Any]]) -> dict[str, Any]:
    """Per-release record -> presentation manifest map, sharded so one request reads two
    small hash-pinned objects instead of a corpus-sized one. D1 pins only the index.
    The index also seals the release's facet counts, so the unfiltered catalogue reads its
    facets from one cached object instead of every member's D1 facet rows (review P2-1)."""
    shards: dict[str, dict[str, dict]] = {}
    for record_id in sorted(presentation):
        shards.setdefault(presentation_shard(record_id), {})[record_id] = presentation[record_id]
    pointers = {}
    for shard in sorted(shards):
        data = encoded({"schema": PRESENTATION_SHARD_SCHEMA, "shard": shard, "records": shards[shard]})
        if len(data) > 1024 * 1024:
            raise ValueError("presentation shard exceeds the Worker 1MiB control budget")
        descriptor = put_object(output, data, "application/json", compress=False)[0]
        inventory_add(inventory, [descriptor])
        pointers[shard] = descriptor["sha256"]
    data = encoded({"schema": PRESENTATION_INDEX_SCHEMA, "record_count": len(presentation), "shards": pointers, "facets": facets})
    if len(data) > 256 * 1024:
        raise ValueError("presentation index exceeds the Worker 256KiB control budget")
    descriptor = put_object(output, data, "application/json", compress=False)[0]
    inventory_add(inventory, [descriptor])
    return descriptor


def record_manifest_path(output: Path, record_id: str) -> Path:
    """Local path of a sealed projection's rendered record manifest, for either layout."""
    manifest = json_file(output / "release-manifest.json")
    if manifest["schema"] == LEGACY_RELEASE_SCHEMA:
        row = next(r for r in manifest["records"] if r["record_id"] == record_id)
        return within(output / "r2_objects", row["artifact_manifest_key"])
    index = json_file(within(output / "r2_objects", manifest["layout"]["presentation_index"]["object_key"]))
    shard = json_file(within(output / "r2_objects", f"objects/sha256/{index['shards'][presentation_shard(record_id)]}"))
    return within(output / "r2_objects", f"objects/sha256/{shard['records'][record_id]['manifest_sha256']}")


def load_dataset_admissions(path: Any, expected_sha256: Any) -> dict[str, dict[str, Any]]:
    """The independent WP4 issuer's admissions, keyed by dataset_id.

    A projection never decides admission itself and never trusts a producer verdict: the
    registry must be the pinned ``foipop.dataset-admissions/v1`` document.
    """
    if path is None or expected_sha256 is None:
        raise ValueError("dataset export requires an independently pinned WP4 dataset admission registry")
    data = Path(path).read_bytes()
    if digest(data) != require_digest(expected_sha256):
        raise ValueError("dataset admission registry hash drift")
    registry = json.loads(data)
    if (not isinstance(registry, dict) or set(registry) != {"schema", "input_generation_sha256", "admissions", "rejections"}
            or registry["schema"] != DATASET_ADMISSIONS_SCHEMA or not isinstance(registry["admissions"], list)
            or not isinstance(registry["rejections"], list)):
        raise ValueError("unsupported dataset admission registry")
    require_digest(registry["input_generation_sha256"])
    admitted: dict[str, dict[str, Any]] = {}
    for admission in registry["admissions"]:
        if not isinstance(admission, dict) or admission.get("schema") != DATASET_ADMISSION_SCHEMA:
            raise ValueError("unsupported dataset admission")
        if admission["dataset_id"] in admitted:
            raise ValueError("dataset admitted twice in one registry")
        admitted[admission["dataset_id"]] = admission
    if {rejection["dataset_id"] for rejection in registry["rejections"]} & set(admitted):
        raise ValueError("dataset both admitted and rejected")
    return admitted


def check_dataset_admission(admissions: dict[str, dict[str, Any]], artifact_api: Any, dataset: dict[str, Any],
                            rid: str, source_url: str, pdf_url: str) -> None:
    """The input document must be exactly the admitted one, for this record, with its links."""
    admission = admissions.get(dataset["dataset_id"])
    if admission is None:
        raise ValueError("dataset is not admitted by the pinned WP4 registry")
    if (admission["record_id"] != rid or admission["dataset_revision"] != dataset["revision"]
            or admission["dataset_sha256"] != artifact_api._digest(dataset)):
        raise ValueError("dataset differs from its WP4 admission")
    if (admission["official_source_url"], admission["official_pdf_url"]) != (source_url, pdf_url):
        raise ValueError("dataset admission official URLs disagree with its record")


def export_table_dataset(output: Path, inventory: dict[str, dict], artifact_api: Any, manifest_path: Path,
                         dataset_entry: Any, record: dict, rid: str, table_blocks: set[str],
                         admissions: dict[str, dict[str, Any]] | None = None,
                         page: dict[str, str] | None = None) -> dict[str, Any]:
    """Seal one admitted table dataset into content-addressed public objects.

    The frozen WP0 document is never upgraded: verification states are preserved, and
    the record's official URLs are bound at projection time (a dataset without an
    official PDF cannot ship). CSV surfaces are spreadsheet-safe; JSON stays exact.
    """
    if not isinstance(dataset_entry, dict) or set(dataset_entry) != {"path", "sha256"}:
        raise ValueError("unknown dataset input fields")
    data = within(manifest_path.parent, dataset_entry["path"]).read_bytes()
    if digest(data) != require_digest(dataset_entry["sha256"]):
        raise ValueError("dataset hash drift")
    dataset = json.loads(data)
    if dataset.get("schema") != DATASET_SCHEMA:
        raise ValueError("dataset input must be a foipop.table-dataset/v1 document")
    artifact_api.validate_table_dataset(dataset)
    if dataset["record_id"] != rid:
        raise ValueError("dataset record identity mismatch")
    source_url, pdf_url = record["official_source_url"], record["official_pdf_url"]
    if not source_url or not pdf_url:
        raise ValueError("dataset export requires the record's official source and PDF URLs")
    for field, value in (("official_source_url", source_url), ("official_pdf_url", pdf_url)):
        if dataset[field] not in (None, value):
            raise ValueError("dataset official URL disagrees with its record")
    if dataset["block_id"] is not None and dataset["block_id"] not in table_blocks:
        raise ValueError("dataset block is not a table block of its record")
    if admissions is None:
        raise ValueError("dataset export requires an independently pinned WP4 dataset admission registry")
    check_dataset_admission(admissions, artifact_api, dataset, rid, source_url, pdf_url)
    bound = artifact_api.seal_table_dataset({**dataset, "official_source_url": source_url,
                                             "official_pdf_url": pdf_url})
    artifact_api.validate_table_dataset(bound)
    public = public_dataset_readings(bound)
    artifact_api.validate_table_dataset(public)
    long_bytes = csv_bytes(dataset_long_rows(public))
    complete, _ = dataset_topology(public)
    wide_bytes = csv_bytes(dataset_wide_rows(public)) if complete else None
    formats = {"json": put_object(output, encoded(public), DATASET_FORMAT_TYPES["json"]),
               "long_csv": put_object(output, long_bytes, DATASET_FORMAT_TYPES["long_csv"])}
    if wide_bytes is not None:
        formats["wide_csv"] = put_object(output, wide_bytes, DATASET_FORMAT_TYPES["wide_csv"])
    page_bytes = None
    if page is not None:
        page_bytes = render_dataset_page(public, page["stylesheet_url"], dataset_page_options(
            rid, public, set(formats), request_number=page["request_number"],
            site_base_url=page["site_base_url"])).encode("utf-8")
        formats["html"] = put_object(output, page_bytes, DATASET_FORMAT_TYPES["html"])
    for descriptors in formats.values():
        inventory_add(inventory, descriptors)
    # Only verified readings reach the search body.
    cell_text = "\n".join([cell["raw"] for cell in public["cells"]
                           if cell["verification"] == "verified" and cell["raw"]]
                          + ([public["caption"]["text"]] if public.get("caption") else []))
    derived = "\n".join(value for value in (public["title"], *(note["text"] for note in public["notes"])) if value)
    anchor = dataset_search_anchor(public)
    runs = ([{"target_id": anchor, "text": cell_text, "layer": "source"}] if cell_text else [])
    if derived:
        runs.append({"target_id": anchor, "text": derived, "layer": "derived"})
    entry = {"dataset_id": public["dataset_id"], "revision": public["revision"],
             "source_revision": dataset["revision"], "block_id": public["block_id"], "title": public["title"],
             "page_first": dataset_data_pages(public)[0], "page_last": dataset_data_pages(public)[1],
             "coverage": public["coverage"], "topology_complete": complete,
             "csv": {"formula_neutralisation": CSV_NEUTRALISATION, "columns": list(DATASET_CSV_COLUMNS)},
             "formats": formats}
    return {"entry": entry, "runs": runs, "public": public, "json_bytes": len(encoded(public)), "long_csv_bytes": len(long_bytes),
            "wide_csv_bytes": len(wide_bytes) if wide_bytes is not None else None,
            "page_html_bytes": len(page_bytes) if page_bytes is not None else None,
            "stored_bytes": sum(d["byte_size"] for descriptors in formats.values() for d in descriptors)}


def load_badge_honesty_manifest(path: Path) -> dict[tuple[str, int], dict[str, Any]]:
    """Read the badge-honesty JSONL manifest into {(asset_id, page_number): verdict}."""
    out: dict[tuple[str, int], dict[str, Any]] = {}
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("asset_id"), str) or not isinstance(row.get("page_number"), int):
                raise ValueError(f"badge honesty manifest line {line_no} needs asset_id and integer page_number")
            if not isinstance(row.get("prefer_scan_default", False), bool):
                raise ValueError(f"badge honesty manifest line {line_no}: prefer_scan_default must be boolean")
            out[(row["asset_id"], row["page_number"])] = row
    return out


def build_compact_projection(args: Any) -> dict[str, Any]:
    if getattr(args, "apply_local_search_chunks", False):
        raise ValueError("compact mode never writes canonical search chunks")
    if getattr(args, "limit", None) is not None or getattr(args, "asset_manifest", None) is not None:
        raise ValueError("compact mode uses the exact input manifest population, not legacy scopes/limits")
    source = Path(args.record_artifact_manifest).expanduser().resolve()
    output = Path(args.output_dir).expanduser().resolve()
    if output == ROOT or output.is_relative_to(ROOT.parent):
        raise ValueError("compact outputs must live beside the repo, not inside it")
    free_floor(output, getattr(args, "min_free_bytes", MIN_FREE_BYTES))
    if output.exists():
        raise ValueError("compact output must be a new directory; retain prior sealed inputs")
    batch_bytes = source.read_bytes()
    batch = json.loads(batch_bytes)
    if set(batch) != {"schema", "input_generation_sha256", "expected_record_ids", "records"} or batch["schema"] != INPUT_SCHEMA:
        raise ValueError("unsupported compact input manifest")
    require_digest(batch["input_generation_sha256"])
    expected = batch["expected_record_ids"]
    entries = batch["records"]
    if not isinstance(expected, list) or not expected or len(set(expected)) != len(expected):
        raise ValueError("expected record population must be nonempty and unique")
    if len(entries) != len(expected) or {r["record_id"] for r in entries} != set(expected):
        raise ValueError("input manifest omits or duplicates a record")
    artifact_api = module("foipop_record_artifact")
    search_api = module("rebuild_search_projection")
    cache_api = module("foipop_compact_render_cache")
    renderer_hash = cache_api.render_fingerprint(ROOT, artifact_api, STYLESHEET_PATH)
    cache = output.parent / "compact-render-cache"
    completeness = {"expected_records": len(expected), "rendered_records": 0, "reused_records": 0,
                    "failed_shell_records": 0, "records_with_residuals": 0, "empty_records": 0}
    failures = []
    approvals = None
    catalogue: list[dict] = []
    dataset_stats = {"count": 0, "json_bytes": 0, "long_csv_bytes": 0, "wide_csv_count": 0, "page_html_bytes": 0,
                     "wide_csv_bytes": 0, "catalogue_html_bytes": 0, "d1_rows": 0, "r2_stored_bytes": 0,
                     "admission_registry_sha256": None}
    dataset_admissions: dict[str, dict[str, Any]] | None = None
    if any(entry.get("datasets") for entry in entries):
        dataset_admissions = load_dataset_admissions(getattr(args, "dataset_admission_registry", None),
                                                     getattr(args, "dataset_admission_sha256", None))
        dataset_stats["admission_registry_sha256"] = args.dataset_admission_sha256
    # Optional precomputed semantic neighbours ({record_id: [{asset_id, request_number,
    # department, score}, ...]}, e.g. OpenEmbed related_releases_6392.json). Loaded once;
    # cards are limited to this release's population so none links outside it.
    related_path = getattr(args, "related_releases_json", None)
    related_map: dict[str, Any] = {}
    related_stats = {"source_sha256": None, "records_with_related": 0, "cards": 0}
    if related_path:
        related_bytes = Path(related_path).expanduser().resolve().read_bytes()
        related_map = json.loads(related_bytes)
        if not isinstance(related_map, dict):
            raise ValueError("related releases JSON must map record_id to a neighbour list")
        related_stats["source_sha256"] = hashlib.sha256(related_bytes).hexdigest()
    # Optional original-scan inventory: the AVIF pipeline's state SQLite, whose rows are
    # written only after the R2 put is verified. Opened read-only; never required.
    scans_path = getattr(args, "page_scans_state", None)
    scan_map: dict[str, list[dict[str, int]]] = {}
    scan_stats = {"records_with_scans": 0, "pages": 0}
    if scans_path:
        scan_db = sqlite3.connect(f"file:{Path(scans_path).expanduser().resolve()}?mode=ro", uri=True)
        try:
            for aid, page_number, width, height in scan_db.execute(
                    "SELECT asset_id, page_number, width, height FROM page_images ORDER BY asset_id, page_number"):
                scan_map.setdefault(aid, []).append({"page": page_number, "width": width, "height": height})
        finally:
            scan_db.close()
    # Optional #152 badge-honesty verdicts (audit_foipop_badge_honesty.py JSONL manifest):
    # carried onto the page's scan so the reader opens on the original scan / shows the note.
    honesty_path = getattr(args, "badge_honesty_manifest", None)
    if honesty_path:
        honesty = load_badge_honesty_manifest(Path(honesty_path).expanduser().resolve())
        scan_stats.update({"prefer_scan_default": 0, "quality_notes": 0})
        for aid, scans in scan_map.items():
            for scan in scans:
                verdict = honesty.get((aid, int(scan["page"])))
                if not verdict:
                    continue
                if verdict.get("prefer_scan_default") is True:
                    scan["prefer_scan_default"] = True
                    scan_stats["prefer_scan_default"] += 1
                note = str(verdict.get("quality_note") or "").strip()
                if note:
                    scan["quality_note"] = note[:500]
                    scan_stats["quality_notes"] += 1
    published_ids = frozenset(expected)
    previous = getattr(args, "previous_compact_projection", None)
    previous = Path(previous).expanduser().resolve() if previous else None
    base = membership_base(previous, root=bool(getattr(args, "membership_root", False)))
    output.mkdir(parents=True)
    (output / "d1_jsonl").mkdir()
    (output / "r2_objects").mkdir()
    (output / "schema.sql").write_bytes(SCHEMA_PATH.read_bytes())
    inventory: dict[str, dict] = {}
    presentation: dict[str, dict[str, str]] = {}
    member_facets: dict[str, list[list[str]]] = {}
    css = put_object(output, STYLESHEET_PATH.read_bytes(), "text/css; charset=utf-8", compress=False)[0]
    members = []
    streams = {table: (output / "d1_jsonl" / f"{table}.jsonl").open("wb") for table in CONTENT_TABLES}
    row_counts = dict.fromkeys(CONTENT_TABLES, 0)

    def emit(table: str, row: dict) -> None:
        data = encoded(row)
        if len(data) > 90 * 1024:
            raise ValueError(f"{table} row exceeds compact import statement budget; explicit adaptation needed")
        streams[table].write(data)
        row_counts[table] += 1

    try:
        for entry in sorted(entries, key=lambda r: r["record_id"]):
            free_floor(output, getattr(args, "min_free_bytes", MIN_FREE_BYTES))
            if set(entry) - {"record_id", "root_path", "root_sha256", "metadata", "provenance_path", "provenance_sha256", "seal_context_path", "seal_context_sha256", "assets", "datasets"}:
                raise ValueError("unknown compact input record fields")
            path = within(source.parent, entry["root_path"])
            root_bytes = path.read_bytes()
            if digest(root_bytes) != require_digest(entry["root_sha256"]):
                raise ValueError("input root hash drift")
            root = json.loads(root_bytes)
            artifact_api.validate_artifact(root)
            if root["record_id"] != entry["record_id"]:
                raise ValueError("root record identity mismatch")
            rid = root["record_id"]
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", rid):
                raise ValueError("record_id must fit the compact Worker asset route")
            metadata = record_metadata(entry.get("metadata", {}))
            provenance = None
            seal_context = None
            if root["provenance_ref"] is not None:
                if root["provenance_ref"] != f"/records/{quote(rid, safe='')}/provenance.json":
                    raise ValueError("provenance_ref must use the manifest-constrained record route")
                provenance_bytes = within(source.parent, entry["provenance_path"]).read_bytes()
                if digest(provenance_bytes) != require_digest(entry["provenance_sha256"]):
                    raise ValueError("input provenance hash drift")
                provenance = json.loads(provenance_bytes)
                seal_context = None
                if entry.get("seal_context_path"):
                    context_bytes = within(source.parent, entry["seal_context_path"]).read_bytes()
                    if digest(context_bytes) != require_digest(entry.get("seal_context_sha256")):
                        raise ValueError("input seal context hash drift")
                    seal_context = json.loads(context_bytes)
                elif entry.get("seal_context_sha256"):
                    raise ValueError("unreferenced seal context input")
                artifact_api.validate_public_provenance(provenance, artifact=root, seal_context=seal_context)
            elif any(entry.get(k) for k in ("provenance_path", "provenance_sha256", "seal_context_path", "seal_context_sha256")):
                raise ValueError("unreferenced provenance input")
            elif root["blocks"] or root["residuals"]:
                raise ValueError("nonempty record requires its public evidence sidecar")
            # A candidate manifest cannot authorize itself, including an empty
            # shell. Registry path/hash arrive through a separate trusted channel.
            issuer = module("foipop_seal_issuer")
            if approvals is None:
                approvals = issuer.load_approvals(getattr(args, "seal_approval_registry", None),
                    getattr(args, "seal_approval_sha256", None), batch)
            issuer.check_approval(approvals[rid], root, metadata, provenance, seal_context)
            assets = [css]
            supplied_assets = {}
            for asset in entry.get("assets", []):
                if set(asset) != {"path", "sha256", "content_type"} or asset["content_type"] not in {"image/png", "image/webp", "image/avif"}:
                    raise ValueError("only explicit PNG/WebP/AVIF public crops are allowed")
                data = within(source.parent, asset["path"]).read_bytes()
                if digest(data) != require_digest(asset["sha256"]):
                    raise ValueError("image asset hash drift")
                if asset["sha256"] in supplied_assets:
                    raise ValueError("duplicate supplied asset")
                from PIL import Image
                from io import BytesIO
                with Image.open(BytesIO(data)) as image:
                    if Image.MIME.get(image.format) != asset["content_type"]:
                        raise ValueError("image content type mismatch")
                    dimensions = image.size
                    image.verify()
                descriptor = put_object(output, data, asset["content_type"], compress=False)[0]
                supplied_assets[asset["sha256"]] = (descriptor, dimensions)
            used_assets = set()
            for block in root["blocks"]:
                if block["kind"] == "image":
                    image = block["content"]
                    sha = image["sha256"]
                    if sha not in supplied_assets or image["src"] != f"/records/{quote(rid, safe='')}/objects/{sha}":
                        raise ValueError("image reference missing from record manifest assets")
                    descriptor, dimensions = supplied_assets[sha]
                    if descriptor["content_type"] != image["mime"] or dimensions != (image["width"], image["height"]):
                        raise ValueError("image MIME/dimensions mismatch")
                    used_assets.add(sha)
            if used_assets != set(supplied_assets):
                raise ValueError("unreferenced supplied image asset")
            assets += [supplied_assets[sha][0] for sha in sorted(used_assets)]
            # Identity, provenance and redaction checks above are deliberately
            # outside this content-only recovery boundary.
            source_version = root["artifact_version"]
            # Close over validated selected evidence BEFORE dropping content on failure.
            closed_facets = facet_rows(rid, source_version, metadata, root["quality"], root, provenance)
            table_blocks = {block["id"] for block in root["blocks"] if block["kind"] == "table"}
            # Export every admitted dataset before the page renders (the page embeds them),
            # then fix the public order by anchored dataset_id so renaming an input file
            # cannot reorder `datasets[]` or change record_hash.
            page = {"stylesheet_url": f"/records/{quote(rid, safe='')}/objects/{css['sha256']}",
                    "request_number": metadata["request_number"], "site_base_url": args.site_base_url}
            exports = [export_table_dataset(output, inventory, artifact_api, source, dataset_entry,
                                            root, rid, table_blocks, dataset_admissions, page)
                       for dataset_entry in sorted(entry.get("datasets", []),
                                                   key=lambda item: item.get("path", ""))]
            exports.sort(key=lambda export: export["entry"]["dataset_id"])
            dataset_exports = [export["entry"] for export in exports]
            if len({entry["dataset_id"] for entry in dataset_exports}) != len(dataset_exports):
                raise ValueError("duplicate dataset_id within one record")
            page_datasets = [{"dataset": export["public"], "export": export["entry"]} for export in exports]
            status = "rendered"
            try:
                selected = [{"target_id": block["id"], "text": artifact_api.block_text(block), "layer": "mixed"}
                            for block in root["blocks"]]
                selected += [{"target_id": r["block_id"] or "record", "text": "[Unresolved] " + r["reason"], "layer": "mixed"}
                             for r in root["residuals"]]
                related = (artifact_api.related_release_items(rid, related_map.get(rid), published_ids)
                           if related_map else [])
                key_input = {"entry": entry, "renderer": renderer_hash, "css": css["sha256"]}
                if related:
                    key_input["related_releases"] = related
                scans = scan_map.get(rid, [])
                if scans:
                    key_input["page_scans"] = scans
                key = digest(encoded(key_input))
                rendered, reused = cache_api.checkpoint_render(cache, key, root, artifact_api,
                    f"/records/{quote(rid, safe='')}/objects/{css['sha256']}", metadata=metadata,
                    datasets=page_datasets, related_releases=related, page_scans=scans)
                scan_stats["records_with_scans"] += bool(scans)
                scan_stats["pages"] += len(scans)
                related_stats["records_with_related"] += bool(related)
                related_stats["cards"] += len(related)
                completeness["reused_records" if reused else "rendered_records"] += 1
            except Exception as exc:
                # Never emit subprocess stderr or arbitrary adapter values.
                failures.append({"record_id": rid, "input_sha256": entry["root_sha256"],
                                 "renderer_sha256": renderer_hash, "error_type": type(exc).__name__})
                root, rendered = cache_api.failed_render_shell(root, metadata)
                selected, assets, provenance = [], [], None
                status = "failed_shell"
                completeness["failed_shell_records"] += 1
            residual_count = len(root["residuals"]) + rendered["html"].count(' data-render-residual="')
            completeness["records_with_residuals"] += bool(residual_count)
            completeness["empty_records"] += not bool(root["blocks"])
            inventory_add(inventory, assets)
            formats = {name: put_object(output, rendered[name].encode("utf-8"), FORMAT_TYPES[name])
                       for name in ("html", "text", "json")}
            if provenance is not None:
                formats["provenance"] = put_object(output, encoded(provenance), FORMAT_TYPES["provenance"])
            for descriptors in formats.values():
                inventory_add(inventory, descriptors)
            dataset_runs = [run for export in exports for run in export["runs"]]
            for export in exports:
                dataset_stats["count"] += 1
                dataset_stats["json_bytes"] += export["json_bytes"]
                dataset_stats["long_csv_bytes"] += export["long_csv_bytes"]
                dataset_stats["page_html_bytes"] += export["page_html_bytes"] or 0
                dataset_stats["r2_stored_bytes"] += export["stored_bytes"]
                if export["wide_csv_bytes"] is not None:
                    dataset_stats["wide_csv_count"] += 1
                    dataset_stats["wide_csv_bytes"] += export["wide_csv_bytes"]
                catalogue.append(catalogue_entry(root, export["entry"]))
            metadata_text = "\n".join([rid, *metadata.values(), root["official_source_url"] or "",
                                      root["official_pdf_url"] or "", *warning_search_text(root["quality"]["public_warning"])])
            runs = [{"target_id": "record", "text": metadata_text, "layer": "metadata"}, *selected, *dataset_runs]
            record_runs = runs[:len(runs) - len(dataset_runs)]
            search_version = search_api.search_content_revision(runs, {
                "visibility": "public", "quality": root["quality"],
                "block_quality": [(b["id"], b["quality"]) for b in root["blocks"]], "aliases": root.get("aliases", {})})
            segments = list(search_api.record_search_segments(rid, search_version, runs))
            # The only D1 rows a dataset export adds are the search segments it forces;
            # measure that delta instead of asserting a fixed zero.
            dataset_stats["d1_rows"] += len(segments) - len(list(search_api.record_search_segments(
                rid, search_version, record_runs)))
            emit("record_search_sets", {"record_id": rid, "search_version": search_version,
                                       "contract": search_api.COMPACT_SEARCH_CONTRACT, "segment_count": len(segments)})
            facets = facet_rows(rid, None, metadata, root["quality"], root, provenance)
            if status == "failed_shell":
                facets = [f for f in facets if f["facet"] != "redaction_presence"]
                facets += closed_facets
            warning_values = {f["value"] for f in facets if f["facet"] == "public_warning"}
            if warning_values - {"none", "no_warning", "warning_free"}:
                facets = [f for f in facets if f["facet"] != "public_warning" or f["value"] not in {"none", "no_warning", "warning_free"}]
            facet_pairs = [[facet, value] for facet, value in sorted({(f["facet"], f["value"]) for f in facets})]
            # D1 content identity: exactly what the D1 rows carry. Renderer, CSS, rendered
            # bytes, tool hashes and the root's build version stay out of it, so a
            # presentation-only rebuild leaves every D1 content row as it was.
            content = content_document(rid, search_version, root["official_source_url"], root["official_pdf_url"],
                                       root["quality"], metadata, facet_pairs)
            content_descriptor = put_object(output, encoded(content), "application/json", compress=False)[0]
            inventory_add(inventory, [content_descriptor])
            version = content_descriptor["sha256"]
            record_base = {"record_id": rid, "source_artifact_version": source_version,
                           "search_version": search_version, "build_status": status, "residual_count": residual_count,
                           "official_source_url": root["official_source_url"], "official_pdf_url": root["official_pdf_url"],
                           "quality": root["quality"], "metadata": metadata, "facets": facet_pairs,
                           "content_version": version, "formats": formats, "assets": assets, "datasets": dataset_exports}
            serving = digest(encoded(record_base))
            public_record = {"schema": RECORD_SCHEMA, **record_base, "artifact_version": serving, "record_hash": serving}
            record_bytes = encoded(public_record)
            if len(record_bytes) > 1024 * 1024:
                raise ValueError("record manifest exceeds Worker 1MiB control budget; explicit adaptation needed")
            descriptor = put_object(output, record_bytes, "application/json", compress=False)[0]
            inventory_add(inventory, [descriptor])
            presentation[rid] = {"manifest_sha256": descriptor["sha256"], "content_version": version}
            member_facets[rid] = facet_pairs
            row = {"record_id": rid, "artifact_version": version, **metadata,
                   "official_source_url": root["official_source_url"], "official_pdf_url": root["official_pdf_url"],
                   "quality_json": canonical(root["quality"]), "search_version": search_version, "record_hash": version,
                   "artifact_manifest_key": content_descriptor["object_key"], "artifact_manifest_sha256": version}
            emit("records", row)
            for segment in segments:
                emit("record_search_segments", segment)
            for facet, value in facet_pairs:
                emit("record_facets", {"record_id": rid, "artifact_version": version, "facet": facet, "value": value})
            members.append({key: row[key] for key in ("record_id", "artifact_version", "record_hash",
                                                      "artifact_manifest_key", "artifact_manifest_sha256")})
    finally:
        for stream in streams.values():
            stream.close()
    # Assets staged before a record-local failure are not public members.
    for path in (output / "r2_objects/objects/sha256").iterdir():
        if f"objects/sha256/{path.name}" not in inventory:
            path.unlink()
    (output / "build-checkpoint.json").write_bytes(encoded({"completeness": completeness, "failures": failures}))
    if source.read_bytes() != batch_bytes:
        raise ValueError("input generation manifest drift during projection")
    # The catalogue is a release-level index; it is generated last so every dataset
    # is known, and it is a content-addressed public object, never a D1 table.
    catalogue_block: dict[str, Any] = {"dataset_count": len(catalogue), "formats": {}}
    if catalogue:
        html_bytes = catalogue_html(catalogue).encode("utf-8")
        catalogue_block = {"dataset_count": len(catalogue), "formats": {
            "json": put_object(output, encoded(catalogue_document(catalogue)), CATALOGUE_FORMAT_TYPES["json"]),
            "html": put_object(output, html_bytes, CATALOGUE_FORMAT_TYPES["html"])}}
        for descriptors in catalogue_block["formats"].values():
            inventory_add(inventory, descriptors)
        dataset_stats["catalogue_html_bytes"] = len(html_bytes)
        dataset_stats["r2_stored_bytes"] += sum(d["byte_size"] for descriptors in catalogue_block["formats"].values()
                                              for d in descriptors)
    index_descriptor = write_presentation_index(output, inventory, presentation, facet_counts(
        (rid, facet, value) for rid, pairs in member_facets.items() for facet, value in pairs))
    effective = sorted((m["record_id"], m["artifact_version"]) for m in members)
    removed = sorted({rid for rid, _ in base["members"]} - {rid for rid, _ in effective})
    if removed:
        raise ValueError("a chained compact release cannot remove a record; build a membership root")
    changes = sorted(set(effective) - set(base["members"]))
    lineage_depth = len(base["lineage"]) + (1 if changes else 0)
    if lineage_depth > MAX_LINEAGE:
        raise ValueError(f"membership chain would exceed {MAX_LINEAGE} levels; build with --membership-root")
    (output / "membership").mkdir()
    base_bytes = b"".join(encoded({"record_id": rid, "artifact_version": version}) for rid, version in base["members"])
    (output / "membership/base.jsonl").write_bytes(base_bytes)
    layout = {"schema": LAYOUT_SCHEMA, "membership_base_release_id": base["release_id"],
              "base_lineage": base["lineage"], "base_membership_sha256": digest(base_bytes),
              "membership_change_count": len(changes), "member_count": len(effective),
              "membership_sha256": membership_digest(effective), "presentation_index": index_descriptor}
    payload = {"schema": RELEASE_SCHEMA, "store_schema": STORE_SCHEMA,
               "input_generation_sha256": batch["input_generation_sha256"],
               "schema_sha256": file_digest(SCHEMA_PATH), "site_base_url": args.site_base_url.rstrip("/"),
               "tool_sha256": {Path(__file__).name: file_digest(Path(__file__)),
                               "rebuild_search_projection.py": file_digest(Path(search_api.__file__)),
                               "foipop_record_artifact.py": file_digest(Path(artifact_api.__file__))},
               "records": members, "catalogue": catalogue_block, "layout": layout,
               "objects": sorted(inventory.values(), key=lambda d: d["object_key"]),
               "d1_jsonl": [{"table": table, "row_count": row_counts[table],
                              "sha256": file_digest(output / "d1_jsonl" / f"{table}.jsonl")}
                             for table in CONTENT_TABLES]}
    seal = digest(encoded(payload))
    manifest = {**payload, "release_id": f"foipop-compact-{seal[:24]}", "sealed_payload_sha256": seal}
    manifest_bytes = encoded(manifest)
    (output / "release-manifest.json").write_bytes(manifest_bytes)
    control = control_for(manifest, digest(manifest_bytes))
    row = release_row(manifest, digest(manifest_bytes))
    for key, data in [(control["manifest_key"], manifest_bytes), (row["sentinel_key"], encoded(control))]:
        path = within(output / "r2_objects", key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (output / "d1_jsonl/public_releases.jsonl").write_bytes(encoded(row))
    (output / "d1_jsonl/release_membership.jsonl").write_bytes(b"".join(encoded({
        "release_id": manifest["release_id"], "record_id": rid, "artifact_version": version
    }) for rid, version in changes))
    (output / "d1_jsonl/release_layouts.jsonl").write_bytes(encoded(layout_row(manifest)))
    verification = verify_projection(output)
    with local_connection(output / "compact.sqlite", create=True) as db:
        before = db.total_changes
        stage_projection(db, output)
        sqlite_changes = db.total_changes - before
        verify_database(db, output)
    delta = write_delta(output, previous)
    summary = {**verification, "d1_bytes": (output / "compact.sqlite").stat().st_size,
               "r2_bytes": sum(p.stat().st_size for p in (output / "r2_objects").rglob("*") if p.is_file()),
               "rows": row_counts, "delta": delta, "completeness": completeness, "active": False,
               "datasets": {**dataset_stats, "note": "d1_rows is the measured record_search_segments delta from including "
                                          "the datasets, their only D1 content rows (FTS shadow rows scale with them); "
                                          "r2_stored_bytes is the identity+gzip stored estimate, not a byte-exact upload total."},
               "related_releases": related_stats, "page_scans": scan_stats,
               "local_stage_total_changes": sqlite_changes,
               "membership": {"base_release_id": base["release_id"], "lineage_depth": lineage_depth,
                              "change_count": len(changes), "member_count": len(effective), "root": not base["lineage"]},
               "write_estimate": estimate_writes(delta["content_row_writes"], len(changes), delta["control_write_required"],
                                                 layout=True)}
    (output / "summary.json").write_bytes(encoded(summary))
    return summary


def verify_projection(output: Path, *, sealed_prior: bool = False) -> dict[str, Any]:
    """Reconcile hashes, encodings, member sets, source links and sealed row files.

    ``sealed_prior`` is for an earlier sealed release used as a base or reuse source: its
    bytes are still checked against their hashes, but dataset pages are not re-rendered,
    because a later renderer change must not make an already-published release unreadable."""
    output = output.resolve()
    raw = (output / "release-manifest.json").read_bytes()
    manifest = json.loads(raw)
    if raw != encoded(manifest) or manifest.get("schema") not in {RELEASE_SCHEMA, LEGACY_RELEASE_SCHEMA} \
            or manifest.get("store_schema") != STORE_SCHEMA:
        raise ValueError("noncanonical/unsupported compact manifest")
    layout = manifest["schema"] == RELEASE_SCHEMA
    payload = {k: v for k, v in manifest.items() if k not in {"release_id", "sealed_payload_sha256"}}
    seal = digest(encoded(payload))
    if seal != manifest["sealed_payload_sha256"] or manifest["release_id"] != f"foipop-compact-{seal[:24]}":
        raise ValueError("compact manifest seal mismatch")
    # A layout release needs the current (layout-table) schema; a retained legacy release may
    # carry an earlier sealed schema that the additive layout tables extend.
    accepted = {file_digest(SCHEMA_PATH)} | (set() if layout else ACCEPTED_SCHEMA_SHA256)
    if manifest["schema_sha256"] not in accepted or file_digest(output / "schema.sql") != manifest["schema_sha256"]:
        raise ValueError("compact schema mismatch")
    objects = manifest["objects"]
    inventory = {d["object_key"]: d for d in objects}
    if len(inventory) != len(objects):
        raise ValueError("duplicate object membership")
    for descriptor in objects:
        check_object(output / "r2_objects", descriptor)
    control = control_for(manifest, digest(raw))
    control_row = release_row(manifest, digest(raw))
    actual_keys = {p.relative_to(output / "r2_objects").as_posix() for p in (output / "r2_objects").rglob("*") if p.is_file()}
    if actual_keys != set(inventory) | {control["manifest_key"], control_row["sentinel_key"]}:
        raise ValueError("object inventory membership mismatch")
    if within(output / "r2_objects", control["manifest_key"]).read_bytes() != raw:
        raise ValueError("R2 release manifest mismatch")
    if within(output / "r2_objects", control_row["sentinel_key"]).read_bytes() != encoded(control):
        raise ValueError("release sentinel mismatch")
    if list(jsonl(output / "d1_jsonl/public_releases.jsonl")) != [control_row]:
        raise ValueError("release control row mismatch")
    if [item["table"] for item in manifest["d1_jsonl"]] != list(CONTENT_TABLES):
        raise ValueError("unexpected compact table inventory")
    control_tables = ("public_releases", "release_layouts", "release_membership") if layout else ("public_releases", "release_records")
    if {p.name for p in (output / "d1_jsonl").iterdir()} != {f"{t}.jsonl" for t in (*CONTENT_TABLES, *control_tables)}:
        raise ValueError("unexpected D1 row file membership")
    for item in manifest["d1_jsonl"]:
        path = output / "d1_jsonl" / f"{item['table']}.jsonl"
        if file_digest(path) != item["sha256"] or sum(1 for _ in jsonl(path)) != item["row_count"]:
            raise ValueError("D1 row inventory mismatch")
    rows = list(jsonl(output / "d1_jsonl/records.jsonl"))
    members = [{key: row[key] for key in ("record_id", "artifact_version", "record_hash",
                                         "artifact_manifest_key", "artifact_manifest_sha256")} for row in rows]
    if members != manifest["records"] or len({r["record_id"] for r in rows}) != len(rows):
        raise ValueError("record membership mismatch")
    referenced = set()
    if layout:
        presentation = verify_layout(output, manifest, rows, inventory, referenced)
        facets_of: dict[str, list[list[str]]] = {}
        for facet in jsonl(output / "d1_jsonl/record_facets.jsonl"):
            facets_of.setdefault(facet["record_id"], []).append([facet["facet"], facet["value"]])
    else:
        expected_membership = [{"release_id": manifest["release_id"], "record_id": r["record_id"],
                                "artifact_version": r["artifact_version"]} for r in rows]
        if list(jsonl(output / "d1_jsonl/release_records.jsonl")) != expected_membership:
            raise ValueError("release/version membership mismatch")
    catalogue_expected: list[dict] = []
    for row in rows:
        descriptor = inventory.get(row["artifact_manifest_key"])
        if not descriptor or descriptor["sha256"] != row["artifact_manifest_sha256"] or descriptor["content_encoding"] != "identity" or descriptor["content_type"] != "application/json":
            raise ValueError("record manifest is not an identity JSON inventory member")
        referenced.add(descriptor["object_key"])
        if layout:
            # The D1 pointer names the content document; the rendered record manifest is
            # reached through the release's presentation index.
            content = json_file(within(output / "r2_objects", descriptor["object_key"]))
            expected_content = content_document(
                row["record_id"], row["search_version"], row["official_source_url"], row["official_pdf_url"],
                json.loads(row["quality_json"]), {k: row[k] for k in ("title", "request_number", "organization", "published_date")},
                sorted(facets_of.get(row["record_id"], [])))
            if content != expected_content or not (digest(encoded(content)) == row["artifact_version"] == row["record_hash"]
                                                   == row["artifact_manifest_sha256"]):
                raise ValueError("record content identity mismatch")
            record = json_file(within(output / "r2_objects", f"objects/sha256/{presentation[row['record_id']]}"))
            base = {k: v for k, v in record.items() if k not in {"schema", "artifact_version", "record_hash"}}
            if record["schema"] != RECORD_SCHEMA or record["artifact_version"] != record["record_hash"] or \
                    digest(encoded(base)) != record["record_hash"]:
                raise ValueError("record semantic seal mismatch")
            if record["content_version"] != row["artifact_version"] or record["facets"] != content["facets"]:
                raise ValueError("record presentation is not bound to its D1 content")
            pointer_fields = ("record_id", "search_version", "official_source_url", "official_pdf_url")
        else:
            record = json_file(within(output / "r2_objects", descriptor["object_key"]))
            base = {k: v for k, v in record.items() if k not in {"schema", "artifact_version", "record_hash"}}
            if record["schema"] != LEGACY_RECORD_SCHEMA or digest(encoded(base)) != row["record_hash"]:
                raise ValueError("record semantic seal mismatch")
            pointer_fields = ("record_id", "artifact_version", "search_version", "record_hash", "official_source_url", "official_pdf_url")
        for field in pointer_fields:
            if row[field] != record[field]:
                raise ValueError("record pointer/source mismatch")
        if canonical(record["quality"]) != row["quality_json"] or record["metadata"] != record_metadata({k: row[k] for k in ("title", "request_number", "organization", "published_date")}):
            raise ValueError("record quality/metadata mismatch")
        if set(record["formats"]) - set(FORMAT_TYPES) or not {"html", "text", "json"} <= set(record["formats"]):
            raise ValueError("record has invalid alternate formats")
        for name, variants in record["formats"].items():
            if not variants or variants[0]["content_encoding"] != "identity" or len({v["content_encoding"] for v in variants}) != len(variants):
                raise ValueError("record requires unique variants with identity fallback first")
            for variant in variants:
                if inventory.get(variant["object_key"]) != variant or variant["content_type"] != FORMAT_TYPES[name]:
                    raise ValueError("format type/membership mismatch")
                if (variant["logical_sha256"], variant["logical_byte_size"]) != (variants[0]["logical_sha256"], variants[0]["logical_byte_size"]):
                    raise ValueError("encoded variants disagree")
                referenced.add(variant["object_key"])
        for asset in record["assets"]:
            if inventory.get(asset["object_key"]) != asset:
                raise ValueError("asset membership mismatch")
            referenced.add(asset["object_key"])
        seen_dataset_ids: set[str] = set()
        for entry in record.get("datasets", []):
            if set(entry) != DATASET_ENTRY_FIELDS or set(entry["formats"]) - set(DATASET_FORMAT_TYPES):
                raise ValueError("record has invalid dataset entries")
            if entry["dataset_id"] in seen_dataset_ids:
                raise ValueError("record has a duplicate dataset_id")
            seen_dataset_ids.add(entry["dataset_id"])
            if not {"json", "long_csv"} <= set(entry["formats"]) or entry["csv"] != {
                    "formula_neutralisation": CSV_NEUTRALISATION, "columns": list(DATASET_CSV_COLUMNS)}:
                raise ValueError("dataset entry is missing its CSV contract")
            for name, variants in entry["formats"].items():
                if not variants or variants[0]["content_encoding"] != "identity" or len({v["content_encoding"] for v in variants}) != len(variants):
                    raise ValueError("dataset requires unique variants with identity fallback first")
                for variant in variants:
                    if inventory.get(variant["object_key"]) != variant or variant["content_type"] != DATASET_FORMAT_TYPES[name]:
                        raise ValueError("dataset format type/membership mismatch")
                    if (variant["logical_sha256"], variant["logical_byte_size"]) != (variants[0]["logical_sha256"], variants[0]["logical_byte_size"]):
                        raise ValueError("dataset encoded variants disagree")
                    referenced.add(variant["object_key"])
            dataset = json_file(within(output / "r2_objects", entry["formats"]["json"][0]["object_key"]))
            module("foipop_record_artifact").validate_table_dataset(dataset)
            if (dataset["dataset_id"], dataset["revision"], dataset["record_id"]) != (entry["dataset_id"], entry["revision"], record["record_id"]):
                raise ValueError("dataset identity/revision mismatch")
            if dataset["coverage"] != entry["coverage"] or dataset["title"] != entry["title"] or dataset["block_id"] != entry["block_id"]:
                raise ValueError("dataset coverage/title/block mismatch")
            if dataset_data_pages(dataset) != (entry["page_first"], entry["page_last"]):
                raise ValueError("dataset page span mismatch")
            if dataset["official_source_url"] != record["official_source_url"] or dataset["official_pdf_url"] != record["official_pdf_url"]:
                raise ValueError("dataset official URL is not bound to its record")
            complete, _ = dataset_topology(dataset)
            if complete != entry["topology_complete"] or complete != ("wide_csv" in entry["formats"]):
                raise ValueError("dataset topology/wide-CSV mismatch")
            if not logical_matches(entry["formats"]["long_csv"][0], csv_bytes(dataset_long_rows(dataset))):
                raise ValueError("dataset long CSV is not reproducible from its JSON")
            if complete and not logical_matches(entry["formats"]["wide_csv"][0], csv_bytes(dataset_wide_rows(dataset))):
                raise ValueError("dataset wide CSV is not reproducible from its JSON")
            if "html" in entry["formats"] and not sealed_prior:
                styles = [d for d in objects if d["content_type"].split(";")[0] == "text/css"]
                if len(styles) != 1:
                    raise ValueError("dataset page needs exactly one release stylesheet")
                expected_page = render_dataset_page(dataset, f"/records/{quote(record['record_id'], safe='')}/objects/{styles[0]['sha256']}",
                    dataset_page_options(record["record_id"], dataset, set(entry["formats"]),
                                         request_number=record["metadata"]["request_number"],
                                         site_base_url=manifest["site_base_url"]))
                if not logical_matches(entry["formats"]["html"][0], expected_page.encode("utf-8")):
                    raise ValueError("dataset page is not reproducible from its JSON")
            catalogue_expected.append(catalogue_entry(record, entry))
        dataset_ids = [entry["dataset_id"] for entry in record.get("datasets", [])]
        if dataset_ids != sorted(dataset_ids):
            raise ValueError("record datasets are not ordered by dataset_id")
    catalogue = manifest.get("catalogue", {"dataset_count": 0, "formats": {}})
    if not isinstance(catalogue, dict) or set(catalogue) != {"dataset_count", "formats"} or set(catalogue["formats"]) - set(CATALOGUE_FORMAT_TYPES):
        raise ValueError("invalid dataset catalogue control")
    if catalogue["dataset_count"] != len(catalogue_expected):
        raise ValueError("catalogue dataset count mismatch")
    if not catalogue["dataset_count"]:
        if catalogue["formats"]:
            raise ValueError("empty catalogue must not have objects")
    else:
        if set(catalogue["formats"]) != set(CATALOGUE_FORMAT_TYPES):
            raise ValueError("catalogue requires JSON and HTML")
        for name, variants in catalogue["formats"].items():
            if not variants or variants[0]["content_encoding"] != "identity" or len({v["content_encoding"] for v in variants}) != len(variants):
                raise ValueError("catalogue requires unique variants with identity fallback first")
            for variant in variants:
                if inventory.get(variant["object_key"]) != variant or variant["content_type"] != CATALOGUE_FORMAT_TYPES[name]:
                    raise ValueError("catalogue format type/membership mismatch")
                referenced.add(variant["object_key"])
        document = catalogue_document(catalogue_expected)
        if json_file(within(output / "r2_objects", catalogue["formats"]["json"][0]["object_key"])) != document:
            raise ValueError("catalogue JSON does not match sealed records")
        if not logical_matches(catalogue["formats"]["json"][0], encoded(document)):
            raise ValueError("catalogue JSON is not canonical")
        if not logical_matches(catalogue["formats"]["html"][0], catalogue_html(catalogue_expected).encode("utf-8")):
            raise ValueError("catalogue HTML is not reproducible")
    if referenced != set(inventory):
        raise ValueError("unreferenced inventory object")
    return {"release_id": manifest["release_id"], "sealed_payload_sha256": seal,
            "manifest_sha256": digest(raw), "verification_status": "verified",
            "record_count": len(rows), "object_count": len(objects)}


RELEASE_ID = re.compile(r"foipop-compact-[a-f0-9]{24}")
LAYOUT_FIELDS = {"schema", "membership_base_release_id", "base_lineage", "base_membership_sha256",
                 "membership_change_count", "member_count", "membership_sha256", "presentation_index"}


def json_identity_member(inventory: dict[str, dict], sha256: str, referenced: set[str]) -> dict[str, Any]:
    descriptor = inventory.get(f"objects/sha256/{sha256}")
    if not descriptor or descriptor["content_encoding"] != "identity" or descriptor["content_type"] != "application/json":
        raise ValueError("control object is not an identity JSON inventory member")
    referenced.add(descriptor["object_key"])
    return descriptor


def verify_layout(output: Path, manifest: dict, rows: list[dict], inventory: dict[str, dict],
                  referenced: set[str]) -> dict[str, str]:
    """Check the delta membership, base binding and presentation index of a layout release.

    Returns record_id -> presentation manifest sha256.
    """
    layout = manifest["layout"]
    if not isinstance(layout, dict) or set(layout) != LAYOUT_FIELDS or layout["schema"] != LAYOUT_SCHEMA:
        raise ValueError("invalid compact layout block")
    lineage = layout["base_lineage"]
    base_id = layout["membership_base_release_id"]
    if not isinstance(lineage, list) or not all(isinstance(i, str) and RELEASE_ID.fullmatch(i) for i in lineage) \
            or len(set(lineage)) != len(lineage) or manifest["release_id"] in lineage:
        raise ValueError("invalid membership lineage")
    if base_id is not None and not RELEASE_ID.fullmatch(base_id) or (lineage and base_id is None):
        raise ValueError("invalid membership base release")
    if {p.name for p in (output / "membership").iterdir()} != {"base.jsonl"}:
        raise ValueError("unexpected membership file membership")
    base_bytes = (output / "membership/base.jsonl").read_bytes()
    base = [(item.get("record_id"), item.get("artifact_version")) for item in jsonl(output / "membership/base.jsonl")]
    if not all(isinstance(rid, str) and isinstance(version, str) for rid, version in base):
        raise ValueError("sealed base membership mismatch")
    if digest(base_bytes) != layout["base_membership_sha256"] or base != sorted(set(base)) \
            or b"".join(encoded({"record_id": r, "artifact_version": v}) for r, v in base) != base_bytes:
        raise ValueError("sealed base membership mismatch")
    if not lineage and base:
        raise ValueError("a membership root inherits nothing")
    if len({rid for rid, _ in base}) != len(base):
        raise ValueError("base membership names a record twice")
    effective = sorted((row["record_id"], row["artifact_version"]) for row in rows)
    if {rid for rid, _ in base} - {rid for rid, _ in effective}:
        raise ValueError("a chained compact release cannot remove a record")
    changes = sorted(set(effective) - set(base))
    if layout["member_count"] != len(effective) or layout["membership_sha256"] != membership_digest(effective) \
            or layout["membership_change_count"] != len(changes) or (not changes and not lineage):
        raise ValueError("membership summary mismatch")
    if list(jsonl(output / "d1_jsonl/release_membership.jsonl")) != [
            {"release_id": manifest["release_id"], "record_id": rid, "artifact_version": version} for rid, version in changes]:
        raise ValueError("release membership delta mismatch")
    if len(release_lineage(manifest)) > MAX_LINEAGE:
        raise ValueError("membership lineage exceeds its bound")
    if list(jsonl(output / "d1_jsonl/release_layouts.jsonl")) != [layout_row(manifest)]:
        raise ValueError("release layout row mismatch")
    index_descriptor = layout["presentation_index"]
    if inventory.get(index_descriptor.get("object_key")) != index_descriptor:
        raise ValueError("presentation index is not an inventory member")
    json_identity_member(inventory, index_descriptor["sha256"], referenced)
    index = json_file(within(output / "r2_objects", index_descriptor["object_key"]))
    if set(index) != {"schema", "record_count", "shards", "facets"} or index["schema"] != PRESENTATION_INDEX_SCHEMA \
            or index["record_count"] != len(rows) or not isinstance(index["shards"], dict):
        raise ValueError("invalid presentation index")
    versions = dict(effective)
    if index["facets"] != facet_counts((f["record_id"], f["facet"], f["value"]) for f in jsonl(output / "d1_jsonl/record_facets.jsonl")
                                       if versions.get(f["record_id"]) == f["artifact_version"]):
        raise ValueError("presentation index facet counts mismatch")
    presentation: dict[str, str] = {}
    for shard, sha in sorted(index["shards"].items()):
        if not re.fullmatch(r"[0-9a-f]{2}", shard):
            raise ValueError("invalid presentation shard name")
        descriptor = json_identity_member(inventory, require_digest(sha), referenced)
        document = json_file(within(output / "r2_objects", descriptor["object_key"]))
        if set(document) != {"schema", "shard", "records"} or document["schema"] != PRESENTATION_SHARD_SCHEMA \
                or document["shard"] != shard or not document["records"]:
            raise ValueError("invalid presentation shard")
        for record_id, entry in document["records"].items():
            if presentation_shard(record_id) != shard or record_id in presentation or \
                    set(entry) != {"manifest_sha256", "content_version"} or entry["content_version"] != versions.get(record_id):
                raise ValueError("presentation shard entry mismatch")
            json_identity_member(inventory, require_digest(entry["manifest_sha256"]), referenced)
            presentation[record_id] = entry["manifest_sha256"]
    if set(presentation) != set(versions):
        raise ValueError("presentation index does not cover exactly the release members")
    return presentation


def local_connection(path: Path, *, create: bool = False) -> sqlite3.Connection:
    path = path.expanduser().resolve()
    if create and path.exists():
        raise ValueError("refusing to overwrite local compact database")
    if not create:
        # Probe existing files read-only before any writer is opened. A mistaken
        # canonical/source path must never become a compact writer connection.
        from contextlib import closing
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as probe:
            probe.execute("PRAGMA query_only=ON")
            try:
                marker = probe.execute("SELECT schema_value FROM site_schema_info WHERE schema_key='public_d1_schema_version'").fetchone()
            except sqlite3.Error as exc:
                raise ValueError("not a compact projection database") from exc
            if marker is None or marker[0] != STORE_SCHEMA:
                raise ValueError("not a compact projection database")
    db = sqlite3.connect(path.as_uri() + ("?mode=rwc" if create else "?mode=rw"), uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    if create:
        db.executescript(SCHEMA_PATH.read_text())
    return db


def insert_exact(db: sqlite3.Connection, table: str, row: dict, keys: tuple[str, ...]) -> int:
    columns_in_schema = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
    if set(row) != columns_in_schema:
        raise ValueError(f"unexpected {table} row columns")
    prior = db.execute(f"SELECT * FROM {table} WHERE " + " AND ".join(f"{k}=?" for k in keys),
                       tuple(row[k] for k in keys)).fetchone()
    if prior is not None:
        if dict(prior) != row:
            raise ValueError(f"immutable {table} identity collision")
        return 0
    columns = tuple(row)
    db.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})", tuple(row.values()))
    return 1


def stage_projection(db: sqlite3.Connection, output: Path) -> dict[str, int]:
    """Atomic LOCAL staging; never changes active pointer or old version postings."""
    marker = db.execute("SELECT schema_value FROM site_schema_info WHERE schema_key='public_d1_schema_version'").fetchone()
    if marker is None or marker[0] != STORE_SCHEMA:
        raise ValueError("staging requires a compact projection database")
    verification = verify_projection(output)
    free_floor(output, MIN_FREE_BYTES)
    release = list(jsonl(output / "d1_jsonl/public_releases.jsonl"))[0]
    membership_tables = (("release_membership", "release_layouts") if (output / "d1_jsonl/release_layouts.jsonl").exists()
                         else ("release_records",))
    writes = dict.fromkeys((*CONTENT_TABLES, "public_releases", *membership_tables), 0)
    db.execute("BEGIN IMMEDIATE")
    try:
        existing = db.execute("SELECT * FROM public_releases WHERE release_id=?", (verification["release_id"],)).fetchone()
        if existing:
            if any(existing[k] != release[k] for k in release if k != "status"):
                raise ValueError("immutable release identity collision")
        else:
            writes["public_releases"] = insert_exact(db, "public_releases", release, ("release_id",))
        keys = {"record_search_sets": ("record_id", "search_version"),
                "records": ("record_id", "artifact_version"), "record_search_segments": ("id",),
                "record_facets": ("record_id", "artifact_version", "facet", "value"),
                "release_records": ("release_id", "record_id"), "release_membership": ("release_id", "record_id"),
                "release_layouts": ("release_id",)}
        for table in (*CONTENT_TABLES, *membership_tables):
            for count, row in enumerate(jsonl(output / "d1_jsonl" / f"{table}.jsonl")):
                if count % 1000 == 0:
                    free_floor(output, MIN_FREE_BYTES)
                writes[table] += insert_exact(db, table, row, keys[table])
        verify_database(db, output, check_fts=bool(writes["record_search_segments"]))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return writes


def verify_database(db: sqlite3.Connection, output: Path, *, check_fts: bool = True) -> None:
    """Check candidate content, including external FTS postings, not just a seal row."""
    manifest = json_file(output / "release-manifest.json")
    rid = manifest["release_id"]
    control = db.execute("SELECT * FROM public_releases WHERE release_id=?", (rid,)).fetchone()
    expected_control = release_row(manifest, file_digest(output / "release-manifest.json"))
    if control is None or any(control[k] != v for k, v in expected_control.items() if k != "status"):
        raise ValueError("staged control row mismatch")
    if manifest["schema"] == RELEASE_SCHEMA:
        verify_layout_database(db, output, manifest)
    else:
        verify_legacy_database(db, output, rid)
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("compact database foreign key failure")
    if db.execute("SELECT 1 FROM record_search_sets t WHERE t.segment_count != "
                  "(SELECT count(*) FROM record_search_segments s WHERE s.record_id=t.record_id AND s.search_version=t.search_version) LIMIT 1").fetchone():
        raise ValueError("search set segment count mismatch")
    # rank=1 checks the external content against its index, including deletes.
    if check_fts:
        db.execute("INSERT INTO record_search_fts(record_search_fts,rank) VALUES ('integrity-check',1)")


CONTENT_ORDER = {"records": "r.record_id", "record_search_sets": "r.record_id",
                 "record_search_segments": "r.record_id,r.ordinal", "record_facets": "r.record_id,r.facet,r.value"}
# The Worker's membership resolution (compact-search.ts membershipSource): for each record,
# the row of the last lineage level that has one. SQLite takes the bare columns from the
# max() row; a record has at most one row per release, so the max level is unique.
# A record resolves to its row from the newest lineage level: the level of a release is the
# position of its quoted id in the canonical lineage JSON. Bind the lineage JSON twice.
LAYOUT_MEMBERSHIP_SQL = ("SELECT record_id, artifact_version, max(instr(?, '\"' || release_id || '\"')) AS level "
                         "FROM release_membership WHERE instr(?, '\"' || release_id || '\"') > 0 GROUP BY record_id")


def effective_members(db: sqlite3.Connection, release_id: str) -> list[tuple[str, str]] | None:
    """(record_id, artifact_version) of a staged release, or None when its lineage is not all local."""
    layout = db.execute("SELECT membership_lineage_json FROM release_layouts WHERE release_id=?", (release_id,)).fetchone()
    if layout is None:
        return sorted((r[0], r[1]) for r in db.execute(
            "SELECT record_id, artifact_version FROM release_records WHERE release_id=?", (release_id,)))
    lineage = json.loads(layout[0])
    staged = db.execute("SELECT count(*) FROM release_layouts WHERE release_id IN (SELECT value FROM json_each(?))",
                        (layout[0],)).fetchone()[0]
    if staged != len(lineage):
        return None
    return sorted((r[0], r[1]) for r in db.execute(LAYOUT_MEMBERSHIP_SQL, (layout[0], layout[0])))


def verify_layout_database(db: sqlite3.Connection, output: Path, manifest: dict) -> None:
    rid = manifest["release_id"]
    members = sorted((r["record_id"], r["artifact_version"]) for r in manifest["records"])
    selected = canonical([list(pair) for pair in members])
    effective = ("WITH e AS (SELECT json_extract(value,'$[0]') AS record_id, json_extract(value,'$[1]') AS artifact_version "
                 "FROM json_each(?)) ")
    for table in CONTENT_TABLES:
        join = ("JOIN records v USING(record_id,search_version) JOIN e ON e.record_id=v.record_id "
                "AND e.artifact_version=v.artifact_version") if table in SEARCH_TABLES else "JOIN e USING(record_id,artifact_version)"
        actual = db.execute(f"{effective}SELECT r.* FROM {table} r {join} ORDER BY {CONTENT_ORDER[table]}", (selected,))
        expected = jsonl(output / "d1_jsonl" / f"{table}.jsonl")
        for row in actual:
            if dict(row) != next(expected, None):
                raise ValueError(f"staged {table} does not match sealed rows")
        if next(expected, None) is not None:
            raise ValueError(f"staged {table} is missing rows")
    if [dict(r) for r in db.execute("SELECT * FROM release_membership WHERE release_id=? ORDER BY record_id", (rid,))] \
            != list(jsonl(output / "d1_jsonl/release_membership.jsonl")):
        raise ValueError("staged release membership mismatch")
    if [dict(r) for r in db.execute("SELECT * FROM release_layouts WHERE release_id=?", (rid,))] != [layout_row(manifest)]:
        raise ValueError("staged release layout mismatch")
    resolved = effective_members(db, rid)
    if resolved is not None and resolved != members:
        raise ValueError("staged membership lineage does not resolve to the sealed members")


def verify_legacy_database(db: sqlite3.Connection, output: Path, rid: str) -> None:
    for table in CONTENT_TABLES:
        join = ("JOIN records v USING(record_id,search_version) JOIN release_records m "
                "ON m.record_id=v.record_id AND m.artifact_version=v.artifact_version") if table in SEARCH_TABLES else "JOIN release_records m USING(record_id,artifact_version)"
        actual = db.execute(f"SELECT r.* FROM {table} r {join} WHERE m.release_id=? ORDER BY {CONTENT_ORDER[table]}", (rid,))
        expected = jsonl(output / "d1_jsonl" / f"{table}.jsonl")
        for row in actual:
            if dict(row) != next(expected, None):
                raise ValueError(f"staged {table} does not match sealed rows")
        if next(expected, None) is not None:
            raise ValueError(f"staged {table} is missing rows")
    actual_members = [dict(r) for r in db.execute("SELECT * FROM release_records WHERE release_id=? ORDER BY record_id", (rid,))]
    if actual_members != list(jsonl(output / "d1_jsonl/release_records.jsonl")):
        raise ValueError("staged release membership mismatch")


def activate_local(db: sqlite3.Connection, output: Path, *, token: str, evidence_path: Path,
                   deployment_id: str, now: datetime, action: str = "activate") -> dict:
    """Only local receipt/pointer mechanics. This is NOT remote readiness evidence."""
    verification = verify_projection(output)
    verify_database(db, output)
    if action == "activate":
        state = db.execute("SELECT active_release_id FROM public_release_state WHERE state_key=1").fetchone()
        active = effective_members(db, state[0]) if state else []
        if active is None:
            db.rollback()
            raise ValueError("active release lineage is not staged locally")
        target = effective_members(db, verification["release_id"])
        if target is None:
            target = [(r["record_id"], r["artifact_version"]) for r in json_file(output / "release-manifest.json")["records"]]
        missing = {rid for rid, _ in active} - {rid for rid, _ in target}
        if missing:
            db.rollback()
            raise ValueError("activation would silently remove active records")
    db.commit()  # FTS integrity-check opens a transaction even though no content changes.
    return module("verify_foipop_public_release").change_release_pointer(
        db, action, verification["release_id"], deployment_id, token, evidence_path, verification, now)


def estimate_writes(counts: dict, record_count: int, new_release: bool, *, layout: bool = False) -> dict:
    """Ordinary B-tree writes only; FTS/activation must be measured separately.

    Legacy: ``record_count`` is the whole population (one release_records row plus its PK
    index entry per member). Layout: ``record_count`` is the membership delta; the
    WITHOUT ROWID membership and layout rows are one B-tree write each.
    """
    if layout:
        control = (record_count + 2) if new_release else 0
        indexes = (counts["record_search_sets"] + 2 * counts["records"] + counts["record_search_segments"]
                   + 2 * counts["record_facets"] + 2 * int(new_release))
        ordinary = sum(counts.values()) + control
        return {"ordinary_rows": ordinary, "ordinary_index_entries": indexes,
                "ordinary_rows_plus_indexes": ordinary + indexes, "membership_rows": record_count,
                "fts_segment_inserts": counts["record_search_segments"], "billable_rows_written": None,
                "note": "Estimate excludes FTS shadow/index merges and activation controls (~25 rows). "
                        "Read actual D1 meta.rows_written during authorized import."}
    control = (record_count + 1) if new_release else 0
    indexes = (counts["record_search_sets"] + 2 * counts["records"] + counts["record_search_segments"]
               + 2 * counts["record_facets"] + control + int(new_release))
    ordinary = sum(counts.values()) + control
    return {"ordinary_rows": ordinary, "ordinary_index_entries": indexes,
            "ordinary_rows_plus_indexes": ordinary + indexes,
            "fts_segment_inserts": counts["record_search_segments"],
            "billable_rows_written": None,
            "note": "Estimate excludes FTS shadow/index merges and activation. Read actual D1 meta.rows_written during authorized import."}


def changed_search_records(output: Path, previous: Path | None) -> set[str]:
    prior = {(r["record_id"], r["search_version"]) for r in jsonl(previous / "d1_jsonl/record_search_sets.jsonl")} if previous else set()
    return {r["record_id"] for r in jsonl(output / "d1_jsonl/record_search_sets.jsonl")
            if (r["record_id"], r["search_version"]) not in prior}


def write_delta(output: Path, previous: Path | None) -> dict:
    current = json_file(output / "release-manifest.json")
    old = None
    if previous is not None:
        verify_projection(previous, sealed_prior=True)
        old = json_file(previous / "release-manifest.json")
    prior = {r["record_id"]: r for r in old["records"]} if old else {}
    present = {r["record_id"]: r for r in current["records"]}
    removed = sorted(set(prior) - set(present))
    if removed:
        raise ValueError("compact delta cannot silently remove existing records")
    changed = sorted(rid for rid, row in present.items() if prior.get(rid) != row)
    changed_set = set(changed)
    directory = output / "delta"
    directory.mkdir()
    counts = {}
    search_changed = changed_search_records(output, previous)
    for table in CONTENT_TABLES:
        count = 0
        with (directory / f"{table}.jsonl").open("wb") as stream:
            for row in jsonl(output / "d1_jsonl" / f"{table}.jsonl"):
                if row["record_id"] in (search_changed if table in SEARCH_TABLES else changed_set):
                    stream.write(encoded(row))
                    count += 1
        counts[table] = count
    prior_objects = {v["object_key"] for v in old["objects"]} if old else set()
    delta = {"schema": "foipop.compact-delta/v1", "base_release_id": old["release_id"] if old else None,
             "release_id": current["release_id"], "changed_record_ids": changed,
             "unchanged_record_count": len(present) - len(changed), "content_row_writes": counts,
             "new_objects": [d for d in current["objects"] if d["object_key"] not in prior_objects],
             "control_write_required": old is None or old["release_id"] != current["release_id"],
             "files": {f"{t}.jsonl": file_digest(directory / f"{t}.jsonl") for t in CONTENT_TABLES}}
    (directory / "manifest.json").write_bytes(encoded(delta))
    return {**{k: v for k, v in delta.items() if k != "new_objects"},
            "new_object_count": len(delta["new_objects"]),
            "manifest_sha256": file_digest(directory / "manifest.json")}


def verify_delta(output: Path, previous: Path | None = None) -> dict:
    """Bind ordered delta bytes to both sealed generations, never trust a diff alone."""
    verify_projection(output)
    current = json_file(output / "release-manifest.json")
    old = None
    if previous is not None:
        verify_projection(previous, sealed_prior=True)
        old = json_file(previous / "release-manifest.json")
    prior = {r["record_id"]: r for r in old["records"]} if old else {}
    present = {r["record_id"]: r for r in current["records"]}
    if set(prior) - set(present):
        raise ValueError("delta removes records")
    changed = sorted(rid for rid, row in present.items() if prior.get(rid) != row)
    changed_set = set(changed)
    counts, hashes = {}, {}
    search_changed = changed_search_records(output, previous)
    directory = output / "delta"
    if {p.name for p in directory.iterdir()} != {"manifest.json", *(f"{t}.jsonl" for t in CONTENT_TABLES)}:
        raise ValueError("delta file membership mismatch")
    for table in CONTENT_TABLES:
        count, hasher = 0, hashlib.sha256()
        for row in jsonl(output / "d1_jsonl" / f"{table}.jsonl"):
            if row["record_id"] in (search_changed if table in SEARCH_TABLES else changed_set):
                hasher.update(encoded(row))
                count += 1
        counts[table], hashes[f"{table}.jsonl"] = count, hasher.hexdigest()
        if file_digest(directory / f"{table}.jsonl") != hasher.hexdigest():
            raise ValueError("delta row bytes do not match sealed target")
    prior_objects = {d["object_key"] for d in old["objects"]} if old else set()
    expected = {"schema": "foipop.compact-delta/v1", "base_release_id": old["release_id"] if old else None,
                "release_id": current["release_id"], "changed_record_ids": changed,
                "unchanged_record_count": len(present) - len(changed), "content_row_writes": counts,
                "new_objects": [d for d in current["objects"] if d["object_key"] not in prior_objects],
                "control_write_required": old is None or old["release_id"] != current["release_id"], "files": hashes}
    if (directory / "manifest.json").read_bytes() != encoded(expected):
        raise ValueError("delta manifest does not match sealed base/target")
    return {"release_id": current["release_id"], "changed_record_count": len(changed),
            "manifest_sha256": file_digest(directory / "manifest.json")}


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    verify = sub.add_parser("verify")
    verify.add_argument("--projection", type=Path, required=True)
    verify.add_argument("--previous-projection", type=Path, help="Also verify delta against its sealed base")
    rebuild = sub.add_parser("rebuild", help="Rebuild a NEW local compact DB from sealed row inputs, including FTS")
    rebuild.add_argument("--projection", type=Path, required=True)
    rebuild.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    try:
        verification = verify_projection(args.projection.expanduser().resolve())
        if args.command == "verify" and args.previous_projection:
            verification["delta"] = verify_delta(args.projection.expanduser().resolve(), args.previous_projection.expanduser().resolve())
        if args.command == "rebuild":
            free_floor(args.database, MIN_FREE_BYTES)
            with local_connection(args.database, create=True) as db:
                verification["writes"] = stage_projection(db, args.projection.expanduser().resolve())
        print(json.dumps(verification, indent=2, sort_keys=True))
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
