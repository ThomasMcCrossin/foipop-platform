#!/usr/bin/env python3
"""GLUE adapter for the native table dataset lane (WP2 -> WP3 -> WP0).

Owner: GLUE. Three directions, no verification of its own:

* ``candidate_from_native(document)`` turns a WP2 ``foipop.native-table-candidates/v1``
  document into frozen WP0 ``foipop.table-dataset/v1`` *candidate* documents (the exact
  input ``foipop_table_selector.select`` consumes). Every cell is ``unverified`` (a present
  reading) or ``residual`` (no public reading); no witness is invented, so a candidate can
  never pass the WP0 "verified needs two independent witnesses" rule by construction.
* ``dataset_from_selection(dataset, ...)`` re-seals and validates the selector's output as
  the final WP0 document. It preserves the selector's ``source_bbox`` and residual/reason
  codes and rebinds ``dataset_id`` to the producer anchor; it never upgrades a residual or
  invents a witness.
* ``scoring_candidate(...)`` is the read-only view for the WP11 acceptance harness
  (``tests/test_foipop_dataset_acceptance.py``).

Identity is preserved end to end. WP2's anchor convention
``native-table:<first-page>:<table-index>`` and its ``<asset>:native-table:<page>:<idx>``
dataset id map to WP0's ``dataset_id = datasetId(record, pdf_sha256, first page, anchor)``.
Refusal reasons from WP2 are carried through unchanged.

The adapter reads no datastore, calls no model and never touches the private redaction
store. All geometry conversion is deterministic (see ``normal_box``): WP2 publishes boxes
in the page-point space of ``foipop_table_geometry``; WP0 requires normalised ``[0, 1]``
boxes in the displayed (CropBox, post-/Rotate) page.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_record_artifact as artifact  # noqa: E402

NATIVE_SCHEMA = "foipop.native-table-candidates/v1"
DATASET_SCHEMA = artifact.DATASET_SCHEMA
ADAPTER_VERSION = "glue-v1"
EPS = 1e-6
# Exact-decimal locale for quantity columns; grouped money such as 9,288.44 needs it.
# The schema wants all three keys; no printed unit or percent is assumed here.
QUANTITY_FORMAT = {"locale": "en-CA", "unit": "", "percent": "none"}
QUANTITY_HEADER = re.compile(
    r"amount|cost|total|subtotal|value|price|fee|payment|salary|wage|rate|quantity|"
    r"count|distance|area|volume|weight|percent|%", re.IGNORECASE)


# --------------------------------------------------------------------------- geometry

def _positive(box):
    """Clamp a box into ``[0, 1]`` and keep it a positive-area box."""
    x0, y0, x1, y1 = (float(v) for v in box)
    x0, x1 = max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))
    y0, y1 = max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))
    if x1 <= x0:
        x1 = min(1.0, x0 + EPS)
        if x1 <= x0:
            x0 = max(0.0, x1 - EPS)
    if y1 <= y0:
        y1 = min(1.0, y0 + EPS)
        if y1 <= y0:
            y0 = max(0.0, y1 - EPS)
    return [round(x0, 6), round(y0, 6), round(x1, 6), round(y1, 6)]


def normal_box(box, geometry):
    """WP1 page-point box -> WP0 normalised box for the displayed page.

    ``foipop_table_geometry`` words/points are in the visual (CropBox, post-/Rotate)
    frame; x is measured from the CropBox origin, y already starts at the visual top.
    ``visual`` is the displayed extent. A missing box stays ``None``.
    """
    if box is None:
        return None
    width, height = float(geometry["visual"][0]), float(geometry["visual"][1])
    dx = float(geometry["cropbox"][0])
    if width <= 0 or height <= 0:
        raise ValueError("adapter_unsupported_geometry")
    return _positive([(box[0] - dx) / width, box[1] / height,
                      (box[2] - dx) / width, box[3] / height])


def _union_boxes(boxes):
    """Tightest box containing all of ``boxes`` (already normalised and non-empty)."""
    boxes = [b for b in boxes if b is not None]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


# --------------------------------------------------------------------------- candidate

def _candidate_cell(row, column, cell, part_id, geometry, *, role="data", plottable=False):
    """One WP2 candidate cell -> one WP0 candidate cell. Never verified, never a witness."""
    raw = cell.get("raw") or ""
    bbox = normal_box(cell.get("source_bbox"), geometry)
    out = dict(id="", part=part_id, row=row, column=column,
               rowspan=max(1, int(cell.get("rowspan", 1) or 1)),
               colspan=max(1, int(cell.get("colspan", 1) or 1)),
               role=role, headers=[], unit="", source_bbox=bbox,
               raw=raw, value=None, state="unresolved", basis="unresolved",
               verification="residual", reason=None, witnesses=[])
    if raw:
        value = _quantity_value(raw, plottable)
        out.update(state="present", basis="unknown", verification="unverified",
                   value=value, reason="candidate_reading")
        if value is not None:
            out["format"] = QUANTITY_FORMAT
        if cell.get("gap_flag"):
            # Keep the honest reason; the selector's own glyph-gap gate is authoritative.
            out["reason"] = "glyph_gap"
    elif cell.get("mask_contact"):
        out["reason"] = "mask_contact"
    else:
        out["reason"] = "blank_not_verified"
    return out


def _quantity_value(raw, plottable):
    """Exact-decimal value, or ``None`` for an identifier or a year.

    Contract docs/81_RECORD_VALUE_CONTRACT.md: ``value`` is optional even when ``raw``
    parses; identifiers (work-order numbers, project codes, ``007``) and years stay text.
    Grouped money such as ``9,288.44`` is a quantity and parses under ``en-CA``.
    """
    if not plottable:
        return None
    text = raw.strip()
    value = artifact.parse_decimal(text, QUANTITY_FORMAT)
    if value is None:
        return None
    if re.fullmatch(r"[+-]?(?:1[6-9]\d{2}|20\d{2}|21\d{2})", text):   # a year stays text
        return None
    if re.fullmatch(r"[+-]?0\d+", text):                              # ``007`` identifier
        return None
    return value


def _dataset_quantity_columns(parts):
    """Columns of a whole dataset whose readings are quantities (docs/81:113-114).

    Decided once per dataset, never per page part. A column is a quantity when at least
    half of its printed readings parse as exact decimals under ``en-CA`` and either the
    printed header names a quantity/currency/percent or at least half the readings carry a
    decimal point or thousands separator. Plain integer columns (project codes, work-order
    numbers, count codes, years) stay text, so a chart cannot plot an identifier.
    """
    readings, labels = {}, {}
    for part in parts:
        for column, label in enumerate(part.get("columns", ())):
            if label and not re.fullmatch(r"c\d+", label):
                labels.setdefault(column, label)
        for cell in part.get("header_cells", ()):
            raw = (cell.get("raw") or "").strip()
            if raw:
                labels.setdefault(int(cell["column"]), raw)
        for row in part.get("rows", ()):
            for cell in row.get("cells", ()):
                raw = (cell.get("raw") or "").strip()
                if raw:
                    readings.setdefault(int(cell["column"]), []).append(raw)
    columns = {}
    for column, values in readings.items():
        parsed = [artifact.parse_decimal(value, QUANTITY_FORMAT) for value in values]
        numeric = [value for value in parsed if value is not None]
        shaped = sum(1 for value in values if "." in value or "," in value)
        header = bool(QUANTITY_HEADER.search(labels.get(column, "") or ""))
        columns[column] = bool(
            len(numeric) * 2 >= len(values)
            and (shaped * 2 >= len(values) or header))
    return columns


def candidate_from_native(document, *, record_id=None):
    """Adapt every WP2 dataset into a WP0 candidate + producer identity.

    Returns a list of records::

        {"candidate": <foipop.table-dataset/v1>,
         "anchor": "native-table:3:0", "record_id": "v7pf-vfv8",
         "native_dataset_id": "v7pf-vfv8:native-table:3:0",
         "route": "native_lined", "asset_id": "v7pf-vfv8",
         "part_row_offsets": {"part-0": 0, "part-1": 30},
         "pages": [[asset, page], ...]}

    ``part_row_offsets`` is the global row index of the part's first printed *body* row
    in the WP0 cell grid (WP0 numbers rows across the whole dataset, WP2 numbers them
    per page; printed header rows occupy the rows before it and are emitted as
    ``column_header`` cells).
    """
    if document.get("schema") != NATIVE_SCHEMA:
        raise ValueError("adapter_expected_native_table_candidates")
    pages = {(p["asset_id"], int(p["page_number"])): p for p in document.get("pages", ())}
    records = []
    for dataset in document.get("datasets", ()):
        asset_id = dataset["asset_id"]
        anchor = dataset.get("anchor") or f"native-table:{int(dataset['parts'][0]['page_number'])}:0"
        # The anchor names the table's first data page. An inherited header part may sit on
        # an earlier page; it never moves the anchor (that page can hold its own table).
        first_page = int(anchor.split(":")[1])
        pdf_sha256 = dataset["parts"][0]["pdf_sha256"]
        rid = record_id or asset_id
        parts, cells, row_offsets, refusals = [], [], {}, []
        row_offset = 0
        # Quantity typing is decided per dataset, not per page part (review-4 P1-5).
        quantity_columns = _dataset_quantity_columns(dataset["parts"])
        for index, part in enumerate(dataset["parts"]):
            page_key = (asset_id, int(part["page_number"]))
            page = pages.get(page_key)
            if page is None:
                raise ValueError("adapter_native_page_missing: " + str(page_key))
            geometry = page["geometry"]
            part_id = f"part-{index}"
            plottable = quantity_columns
            header_cells = [c for c in part.get("header_cells", ())]
            header_rows_count = max((int(c.get("row_index", 0)) for c in header_cells),
                                     default=-1) + 1
            body_start = row_offset + header_rows_count
            row_offsets[part_id] = body_start
            part_boxes = []
            for cell in header_cells:
                adapted = _candidate_cell(row_offset + int(cell.get("row_index", 0)),
                                          int(cell["column"]), cell, part_id, geometry,
                                          role="column_header")
                cells.append(adapted)
                if adapted["source_bbox"]:
                    part_boxes.append(adapted["source_bbox"])
            for row in part.get("rows", ()):
                row_index = body_start + int(row["row_index"])
                for cell in row.get("cells", ()):
                    adapted = _candidate_cell(row_index, int(cell["column"]), cell,
                                              part_id, geometry,
                                              plottable=plottable.get(int(cell["column"]), False))
                    cells.append(adapted)
                    if adapted["source_bbox"]:
                        part_boxes.append(adapted["source_bbox"])
            # The part scope is WP2's printed-table bbox (header included), expanded to
            # cover every emitted cell box. It is never shrunk to the union of the
            # cells this adapter happened to emit: a dropped row or column has to stay
            # visible to WP3's completeness gate (review-3 P1-1).
            declared = normal_box(part.get("bbox"), geometry)
            bbox = _union_boxes([declared] + part_boxes)
            if bbox is None:
                raise ValueError("adapter_native_part_without_geometry")
            bbox = _positive(bbox)
            raster = part.get("raster")
            transform = dict(
                mediabox=[float(v) for v in geometry["mediabox"]],
                cropbox=[float(v) for v in geometry["cropbox"]],
                rotation=int(geometry["rotation"]) % 360,
                raster_sha256=raster["sha256"] if raster else None,
                raster_width=int(raster["dimensions"][0]) if raster else None,
                raster_height=int(raster["dimensions"][1]) if raster else None)
            parts.append(dict(id=part_id, pdf_sha256=part["pdf_sha256"],
                              page_number=int(part["page_number"]), bbox=bbox,
                              transform=transform))
            row_offset = body_start + len(part.get("rows", ()))
            if part.get("refusals"):
                refusals.extend(part["refusals"])
        for ordinal, cell in enumerate(cells):
            cell["id"] = f"cell-{ordinal}"
        _link_headers(cells)
        column_count = max([c["column"] for c in cells], default=0) + 1
        candidate = dict(
            schema=DATASET_SCHEMA,
            dataset_id=artifact.dataset_id(rid, pdf_sha256, first_page, anchor),
            record_id=rid, block_id=None, official_source_url=None, official_pdf_url=None,
            title=f"Candidate table, PDF page {first_page}",
            parts=parts, row_count=max(row_offset, 1), column_count=max(column_count, 1),
            cells=cells, notes=[])
        candidate = artifact.seal_table_dataset(candidate)
        artifact.validate_table_dataset(candidate)
        records.append(dict(candidate=candidate, anchor=anchor, record_id=rid,
                            native_dataset_id=dataset.get("dataset_id"), route=dataset["route"],
                            asset_id=asset_id, part_row_offsets=row_offsets,
                            pages=[(asset_id, int(p["page_number"])) for p in dataset["parts"]],
                            table_index=int(dataset["parts"][0].get("table_index", 0))))
    return records


def _link_headers(cells):
    """Point every data cell at the column/row header cells that name it (WP0 ``headers``).

    A column header names a data cell when it stands above it and its column span covers
    it (a multi-row header links every level); a row header names it when it shares the
    row and stands to its left. Header cells never link to themselves, and a header on
    another part of the same dataset (the printed header page of a continuation) is a
    valid path -- WP3's ``header_check`` re-checks the geometry across parts.
    """
    for cell in cells:
        if cell["role"] == "column_header":
            continue
        links = []
        for header in cells:
            if header["id"] == cell["id"] or header["role"] == "data":
                continue
            if header["role"] == "column_header":
                if (header["row"] + header["rowspan"] <= cell["row"]
                        and header["column"] <= cell["column"]
                        and cell["column"] + cell["colspan"]
                        <= header["column"] + header["colspan"]):
                    links.append(header["id"])
            elif header["role"] == "row_header":
                if (header["row"] <= cell["row"]
                        and cell["row"] + cell["rowspan"] <= header["row"] + header["rowspan"]
                        and header["column"] + header["colspan"] <= cell["column"]):
                    links.append(header["id"])
        cell["headers"] = sorted(set(links))


def refusals_from_native(document):
    """WP2 refusals, reason preserved, in the harness's ``{asset_id, physical_page}`` shape."""
    return [dict(asset_id=r["asset_id"], physical_page=int(r["physical_page"]),
                 reason=r.get("reason"), detail=r.get("detail"))
            for r in document.get("refusals", ())]


# --------------------------------------------------------------------------- selected

def dataset_from_selection(dataset, *, anchor=None, record_id=None, pdf_sha256=None,
                           first_page=None):
    """Re-seal the selector output as the frozen WP0 document, preserving its evidence.

    ``source_bbox``, residual reasons and verified witnesses are copied unchanged; only
    ``dataset_id`` is rebound when an anchor is supplied. Validation is strict: a cell the
    selector did not verify can never become ``verified`` here.
    """
    out = copy.deepcopy(dataset)
    if anchor is not None:
        out["dataset_id"] = artifact.dataset_id(
            record_id, pdf_sha256 or out["parts"][0]["pdf_sha256"],
            first_page or int(anchor.split(":")[1]), anchor)
    out = artifact.seal_table_dataset(out)
    artifact.validate_table_dataset(out)
    return out


def assert_no_unwitnessed_verified(dataset):
    """Fail loudly if any ``verified`` cell lacks two independent agreeing witnesses."""
    for cell in dataset["cells"]:
        if cell["verification"] != "verified":
            continue
        if cell["source_bbox"] is None:
            raise ValueError("adapter_verified_without_geometry: " + cell["id"])
        ancestries = {w["ancestry"] for w in cell["witnesses"] if w["read"] == cell["raw"]}
        if len(ancestries & artifact.INDEPENDENT_ANCESTRY) < 2:
            raise ValueError("adapter_verified_without_witnesses: " + cell["id"])


# --------------------------------------------------------------------------- scoring

def scoring_candidate(selected, *, refusals=(), page_offsets=None):
    """Read-only WP11 harness view.

    ``selected`` items carry ``dataset``, ``route``, ``asset_id``, ``table_index`` and
    ``part_row_offsets``. ``page_offsets[(asset, page)]`` is the harness-only frame
    alignment (body-row shift of the candidate's own readings against gold); it is
    measured on candidate readings, never on selector output. Printed header cells are
    not scored: the harness frame is body rows only (role ``data``).
    """
    page_offsets = page_offsets or {}
    datasets = []
    for item in selected:
        dataset = item["dataset"]
        parts = []
        for part in dataset["parts"]:
            key = (item["asset_id"], int(part["page_number"]))
            offset = item["part_row_offsets"].get(part["id"], 0) + page_offsets.get(key, 0)
            cells = [dict(row=c["row"] - offset, col=c["column"], raw=c["raw"],
                          verification=c["verification"])
                     for c in dataset["cells"]
                     if c["part"] == part["id"] and c["role"] == "data"]
            parts.append(dict(asset_id=item["asset_id"], physical_page=int(part["page_number"]),
                              table_index=item.get("table_index", 0), cells=cells))
        datasets.append(dict(dataset_id=dataset["dataset_id"], route=item["route"], parts=parts))
    return dict(datasets=datasets,
                refusals=[dict(asset_id=r["asset_id"], physical_page=int(r["physical_page"]))
                          for r in refusals])


def align_page_offsets(records, gold, *, max_shift=4):
    """Best body-row shift per page from the *candidate's own* readings against gold.

    This is the WP11 harness interface only: it maps WP2's body-row frame onto the gold
    frame (gold excludes header rows too, so the expected shift is 0). Selector output is
    never consulted, and no threshold is tuned here.
    """
    import re

    def norm(text):
        return re.sub(r"\s+", " ", text or "").strip()

    offsets = {}
    for record in records:
        candidate = record["candidate"]
        for (asset_id, page) in record["pages"]:
            doc = gold.get((asset_id, page))
            if not doc or not doc["tables"]:
                offsets[(asset_id, page)] = 0
                continue
            table = doc["tables"][record.get("table_index", 0)]
            rows = table["rows"]
            scored = []
            for shift in range(max_shift + 1):
                hits = 0
                for part_id, base in record["part_row_offsets"].items():
                    part = next(p for p in candidate["parts"] if p["id"] == part_id)
                    if int(part["page_number"]) != page:
                        continue
                    for cell in candidate["cells"]:
                        if cell["part"] != part_id or cell["role"] != "data":
                            continue
                        row = cell["row"] - base - shift
                        if 0 <= row < len(rows) and cell["column"] < len(rows[row]["cells"]):
                            gold_cell = rows[row]["cells"][cell["column"]]
                            if gold_cell["state"] == "text" and cell["raw"]:
                                hits += bool(norm(cell["raw"]) in
                                             {norm(gold_cell["text"]),
                                              *[norm(a) for a in gold_cell.get("alt_accept", ())]})
                scored.append((hits, shift))
            offsets[(asset_id, page)] = max(scored, key=lambda pair: (pair[0], -pair[1]))[1]
    return offsets


# --------------------------------------------------------------------------- cli

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("native", help="WP2 foipop.native-table-candidates/v1 JSON")
    parser.add_argument("--out", required=True, help="output directory for WP0 candidates")
    parser.add_argument("--record-id", default=None)
    args = parser.parse_args(argv)
    document = json.loads(Path(args.native).read_text())
    records = candidate_from_native(document, record_id=args.record_id)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    index = []
    for record in records:
        name = record["native_dataset_id"].replace(":", "_") + ".candidate.json"
        (out / name).write_text(artifact.canonical_json(record["candidate"]) + "\n")
        index.append(dict(name=name, anchor=record["anchor"], asset_id=record["asset_id"],
                          route=record["route"], dataset_id=record["candidate"]["dataset_id"],
                          cells=len(record["candidate"]["cells"])))
    (out / "index.json").write_text(json.dumps(index, indent=1, sort_keys=True) + "\n")
    print(json.dumps(dict(candidates=len(records), refusals=refusals_from_native(document)),
                     indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
