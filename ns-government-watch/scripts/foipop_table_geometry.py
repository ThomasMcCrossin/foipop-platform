#!/usr/bin/env python3
"""Deterministic native-page geometry for the table/chart data-reproduction lane (WP1).

Owner: WP1 (new geometry module). This file never writes a datastore, never calls a
model and never reads the private redaction/guess store. It builds, from PDF bytes
alone:

* a word/char ledger (Poppler ``pdftotext -bbox-layout`` words cross-checked against
  pdfplumber chars) with an explicit page transform for nonzero MediaBox origin,
  rotated pages and CropBox != MediaBox;
* vector fills + raster mask candidates (union), reusing the page-render sidecar's
  deterministic pixel functions;
* table candidates from ruling lines, numeric lanes and gutters.

The renderer is the same Poppler invocation the sidecar pins
(``pdftoppm -singlefile -cropbox -scale-to 3300 -png``) so a WP3 cell selector can
place receipts in exactly this raster space. ``foipop_page_render_sidecar`` and
``foipop_span_selector`` are imported, never edited.

Public geometry only. Word boxes are aligned to raster ink inside a bounded
tolerance; anything the transform cannot support (unsupported rotation, missing
tools, ambiguous geometry) refuses with a reason rather than guessing.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET

SCHEMA = "foipop.table-geometry/v1"

# Same raster contract as foipop_page_render_sidecar.SETTINGS.
RENDER_SETTINGS = ["-singlefile", "-cropbox", "-scale-to", "3300", "-png"]
TEXT_SETTINGS = ["-cropbox", "-bbox-layout", "-enc", "UTF-8"]
INK_LEVEL = 128              # a glyph pixel is clearly darker than the page
GAP_EM = 0.15                # intra-token glyph gap that refuses a numeric parse

# Extractor cross-check gate (see word_crosscheck/ledger). x edges agree exactly when
# pdfplumber and Poppler describe the same page; y differs only by the word-box
# ascent-vs-ink gap, which stays a few points for every native font in the corpus.
AGREEMENT_MIN = 0.90
RESIDUAL_MAX_X = 2.0
RESIDUAL_MAX_Y = 4.0

# A numeric token: optional currency/sign, digits with separators, optional %/).
NUMERIC = re.compile(r"[$(+-]?[\d,.]+[%)]?")
# A "lined table" is a pdfplumber grid with at least a header row plus two data rows.
LINED_MIN_ROWS = 3
LINED_MIN_COLS = 2
# Numeric lane: a right-edge cluster present in at least this many row bands.
LANE_MIN_BANDS = 4
LANE_TOLERANCE = 4           # pdf points for the right-edge bucket
BAND_TOLERANCE = 5           # pdf points for the row-band bucket
# Promotion thresholds (see classify_page).
DATA_MIN_LANES = 2
DATA_MIN_NUMERIC = 12
DATA_MIN_RULED_ROWS = 5

# Mask fills for classification: a dark, achromatic fill is a redaction-shaped cover.
# Light shading (table zebra/header bands) and coloured header bands are above the
# luminance bar or non-grey and never demote a candidate; the conservative mask
# UNION still keeps every sized non-white achromatic fill. NOTE: classification
# demotes on any such fill *anywhere* on the page (see classify_page), so a chart bar
# or a shaded header can cost coverage; deciding whether a fill really covers cells is
# WP3's cell-level job, not this candidate layer's.
MASK_FILL_MAX = 0.80
MASK_FILL_UNION_MAX = 0.95
MASK_FILL_MIN_WIDTH = 20
MASK_FILL_MIN_HEIGHT = 5
UNION_FILL_MIN_WIDTH = 8
UNION_FILL_MIN_HEIGHT = 5


def _run(command, timeout=120):
    result = subprocess.run(command, capture_output=True, timeout=timeout,
                            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    if result.returncode:
        raise ValueError("table_geometry_tool_failed")
    return result.stdout


def is_numeric(text):
    """True for a numeric token; a dotted leader is not numeric."""
    return bool(NUMERIC.fullmatch(text)) and any(c.isdigit() for c in text)


# --------------------------------------------------------------------------- page

def page_geometry(reader_page):
    """Visual page box for one pypdf page.

    ``visual`` is the rendered extent after /Rotate (swap x/y for 90/270). Poppler's
    bbox output reports coordinates in that visual space, so scaling by
    ``raster / visual`` maps a word box onto the raster for every supported case.
    """
    media = [float(v) for v in reader_page.mediabox]
    crop = [float(v) for v in reader_page.cropbox]
    rotation = int(reader_page.rotation or 0) % 360
    width, height = crop[2] - crop[0], crop[3] - crop[1]
    visual = (height, width) if rotation in (90, 270) else (width, height)
    # Poppler describes 0/90 in visual (CropBox) space. pdfplumber transposes 90 into
    # the same axes but keeps its own MediaBox/CropBox origin, which plumber_offset()
    # removes; at 180/270 pdfplumber reverses the text, so those pages refuse.
    supported = rotation in (0, 90) and width > 0 and height > 0
    return dict(schema=SCHEMA, mediabox=media, cropbox=crop, rotation=rotation,
                visual=[visual[0], visual[1]], supported=supported)


def raster_scale(geometry, dimensions):
    """Per-axis pdf-point -> raster-pixel scale for the sidecar render."""
    return dimensions[0] / geometry["visual"][0], dimensions[1] / geometry["visual"][1]


def to_raster(box, geometry, dimensions):
    """Map a visual-space pdf box ``(x0, y0, x1, y1)`` to raster pixels."""
    sx, sy = raster_scale(geometry, dimensions)
    return [box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy]


def visual_words(pdf, number):
    """Poppler words in visual page-point space, with extraction digest."""
    raw = _run(["pdftotext", "-f", str(number), "-l", str(number), *TEXT_SETTINGS, str(pdf), "-"])
    try:
        root = ET.fromstring(raw)
        pages = root.findall(".//{*}page")
        if len(pages) != 1:
            raise ValueError("table_geometry_page_count")
        page = pages[0]
        width, height = float(page.attrib["width"]), float(page.attrib["height"])
        if not all(math.isfinite(v) and v > 0 for v in (width, height)):
            raise ValueError("table_geometry_dimensions")
        words = []
        for word in root.iter():
            if not word.tag.endswith("word"):
                continue
            x0, y0, x1, y1 = (float(word.attrib[k]) for k in ("xMin", "yMin", "xMax", "yMax"))
            words.append(dict(text=word.text or "", box=[x0, y0, x1, y1]))
        return dict(words=words, extraction_sha256=hashlib.sha256(raw).hexdigest(),
                    page_points=[width, height])
    except (ET.ParseError, KeyError, TypeError) as exc:
        raise ValueError("table_geometry_invalid") from exc


def _pdfplumber_page(pdf, number):
    import pdfplumber
    handle = pdfplumber.open(str(pdf))
    try:
        if not 1 <= number <= len(handle.pages):
            raise ValueError("table_geometry_page_count")
        return handle, handle.pages[number - 1]
    except BaseException:
        handle.close()
        raise


def plumber_words(page):
    return page.extract_words()


def plumber_chars(page):
    return [dict(text=c.get("text", ""), fontname=c.get("fontname"), size=c.get("size"),
                 box=[c["x0"], c["top"], c["x1"], c["bottom"]], upright=c.get("upright", True))
            for c in page.chars]


def _y_residual(box, word, dy):
    """Poppler minus pdfplumber y for one word pair: the top residual, or the bottom one.

    Poppler places a word's top at the font's ascent and pdfplumber at its own glyph
    top; the two conventions differ per font (Calibri 3.7 pt, Segoe UI 7.1 pt on
    ``ads9-e9qy:239``) while the bottoms agree exactly. The pair agrees when either edge
    does, the same rule ``_y_offset``/``measure_offset`` use for the page origin; a
    duplicate one row away is off by a row pitch on both edges and still fails.
    """
    top = box[1] - (word["top"] + dy)
    if abs(top) <= RESIDUAL_MAX_Y or "bottom" not in word:
        return top
    bottom = box[3] - (word["bottom"] + dy)
    return bottom if abs(bottom) <= RESIDUAL_MAX_Y else top


def word_crosscheck(plumber, poppler, offset):
    """Extractor cross-check against the pdfplumber -> visual offset.

    pdfplumber returns x relative to the MediaBox origin and ``top`` from the
    MediaBox top shifted by the box origin, while Poppler normalises both to the
    visual CropBox the sidecar renders. The offset is the deterministic
    ``plumber_offset()``; a large residual means the two extractors do not describe
    the same page. Only pairs whose x/y residual stays inside the gate are counted,
    so a duplicate word matched one row off (a row spacing in y) cannot inflate
    ``matched`` or skew the median residual.
    """
    plumber, poppler = list(plumber), list(poppler)
    dx, dy = float(offset[0]), float(offset[1])
    pairs, used = [], set()
    for word in poppler:
        best = None
        for index, candidate in enumerate(plumber):
            if index in used or candidate["text"] != word["text"]:
                continue
            distance = ((candidate["x0"] + dx - word["box"][0]) ** 2
                        + _y_residual(word["box"], candidate, dy) ** 2)
            if best is None or distance < best[0]:
                best = (distance, index)
        if best is not None:
            used.add(best[1])
            pairs.append((plumber[best[1]], word))
    accepted = []
    for a, b in pairs:
        residual_x = b["box"][0] - (a["x0"] + dx)
        residual_y = _y_residual(b["box"], a, dy)
        if abs(residual_x) <= RESIDUAL_MAX_X and abs(residual_y) <= RESIDUAL_MAX_Y:
            accepted.append((residual_x, residual_y))
    # Tokenisation splits are not disagreement: Poppler can break a tightly kerned
    # run ("04" "59:59") that pdfplumber keeps whole ("0459:59"). A leftover
    # pdfplumber word whose text is the concatenation of consecutive leftover
    # Poppler words, starting at its position, accounts for all of them.
    matched_poppler = {id(b) for a, b in pairs
                       if abs(b["box"][0] - (a["x0"] + dx)) <= RESIDUAL_MAX_X
                       and abs(_y_residual(b["box"], a, dy)) <= RESIDUAL_MAX_Y}
    rest = [w for w in poppler if id(w) not in matched_poppler]
    for index, candidate in enumerate(plumber):
        if index in used:
            continue
        x0 = candidate["x0"] + dx
        for start, word in enumerate(rest):
            if (word is None or not candidate["text"].startswith(word["text"])
                    or abs(word["box"][0] - x0) > RESIDUAL_MAX_X
                    or abs(_y_residual(word["box"], candidate, dy)) > RESIDUAL_MAX_Y):
                continue
            run, text, edge = [start], word["text"], word["box"][2]
            for later in range(start + 1, len(rest)):
                nxt = rest[later]
                # Pieces must abut: same line and starting where the last one ended.
                if (nxt is None or abs(nxt["box"][1] - word["box"][1]) > RESIDUAL_MAX_Y
                        or abs(nxt["box"][0] - edge) > RESIDUAL_MAX_X):
                    continue
                if not candidate["text"].startswith(text + nxt["text"]):
                    continue
                run.append(later)
                text += nxt["text"]
                edge = nxt["box"][2]
                if text == candidate["text"]:
                    break
            if text == candidate["text"] and len(run) > 1:
                used.add(index)
                for k in run:
                    accepted.append((rest[k]["box"][0] - x0 if k == start else 0.0,
                                     _y_residual(rest[k]["box"], candidate, dy)))
                    rest[k] = None
                break
    # The mirror split: pdfplumber breaks a run Poppler keeps whole. A Calibri/Arial
    # spreadsheet print pads a right-aligned amount with space glyphs that overlap its
    # first digit (igig-xtbu:18 `$` + 9 spaces + `37,161`, the last space starts on the
    # `3`), so pdfplumber emits `3` + `7,161` while Poppler reads `37,161`. A leftover
    # Poppler word is accounted for by consecutive, abutting, leftover pdfplumber words
    # on its line whose concatenation is exactly its text, starting at its position.
    for word in rest:
        if word is None:
            continue
        x0 = word["box"][0]
        for index, candidate in enumerate(plumber):
            if (index in used or not word["text"].startswith(candidate["text"])
                    or candidate["text"] == word["text"]
                    or abs(candidate["x0"] + dx - x0) > RESIDUAL_MAX_X
                    or abs(_y_residual(word["box"], candidate, dy)) > RESIDUAL_MAX_Y):
                continue
            run, text = [index], candidate["text"]
            edge = candidate.get("x1", candidate["x0"]) + dx
            for later, nxt in enumerate(plumber):
                if later in used or later in run:
                    continue
                if (abs(_y_residual(word["box"], nxt, dy)) > RESIDUAL_MAX_Y
                        or abs(nxt["x0"] + dx - edge) > RESIDUAL_MAX_X
                        or not word["text"].startswith(text + nxt["text"])):
                    continue
                run.append(later)
                text += nxt["text"]
                edge = nxt.get("x1", nxt["x0"]) + dx
                if text == word["text"]:
                    break
            if text == word["text"] and len(run) > 1:
                used.update(run)
                accepted.append((x0 - (candidate["x0"] + dx), _y_residual(word["box"], candidate, dy)))
                break
    matched = len(accepted)
    median = lambda values: sorted(values)[len(values) // 2] if values else 0.0
    return dict(matched=matched, dx=dx, dy=dy,
                residual_x=median([x for x, _y in accepted]),
                residual_y=median([y for _x, y in accepted]),
                agreement=matched / max(1, len(poppler)))


def plumber_offset(page):
    """pdfplumber -> rendered visual (CropBox) point offset ``(dx, dy)``.

    pdfplumber measures x from the MediaBox origin and ``top`` from the MediaBox top
    shifted by the box origin; the sidecar raster is cropped to the CropBox. A
    nonzero MediaBox origin and a CropBox inset therefore both displace every char,
    rect, line and curve, so the CropBox origin must be removed on both axes. This
    holds for /Rotate 0 and 90 (pdfplumber already transposes 90 into visual axes).
    """
    cropbox = [float(value) for value in page.cropbox]
    return -cropbox[0], -cropbox[1]


def ledger(pdf, number, dimensions):
    """Word/char ledger in raster pixels for one page.

    Returns words (Poppler geometry, the alignment authority), chars (pdfplumber,
    with font metadata and a raster box derived from word-relative positions) and the
    transform/offset receipt. ``status`` is ``checked`` only when both extractors
    agree well enough to publish.
    """
    import pypdf
    reader = pypdf.PdfReader(str(pdf))
    if not 1 <= number <= len(reader.pages):
        raise ValueError("table_geometry_page_count")
    geometry = page_geometry(reader.pages[number - 1])
    receipt = dict(schema=SCHEMA, page_number=number, geometry=geometry,
                   dimensions=list(dimensions), status="resident")
    if not geometry["supported"]:
        receipt["reason"] = ("table_geometry_rotation_unsupported"
                             if geometry["rotation"] in (180, 270)
                             else "table_geometry_unsupported_page_box")
        return receipt
    try:
        poppler = visual_words(pdf, number)
    except ValueError as exc:
        receipt["reason"] = str(exc)
        return receipt
    page_points, visual = poppler["page_points"], geometry["visual"]
    if geometry["rotation"] in (90, 270):
        aligned_extent = (abs(sorted(page_points)[0] - sorted(visual)[0]) <= 1
                          and abs(sorted(page_points)[1] - sorted(visual)[1]) <= 1)
    else:
        aligned_extent = (abs(page_points[0] - visual[0]) <= 1 and abs(page_points[1] - visual[1]) <= 1)
    if not aligned_extent:
        receipt["reason"] = "table_geometry_extent_mismatch"
        return receipt
    sx, sy = raster_scale(geometry, dimensions)
    words = []
    for word in poppler["words"]:
        box = to_raster(word["box"], geometry, dimensions)
        words.append(dict(text=word["text"], box=box, numeric=is_numeric(word["text"])))
    handle, page = _pdfplumber_page(pdf, number)
    try:
        pw = plumber_words(page)
        chars = plumber_chars(page)
    finally:
        handle.close()
    check = word_crosscheck(pw, poppler["words"], plumber_offset(page))
    receipt["crosscheck"] = check
    receipt["extraction_sha256"] = poppler["extraction_sha256"]
    receipt["page_points"] = poppler["page_points"]
    if not poppler["words"]:
        receipt["reason"] = "table_geometry_no_words"
        receipt["words"] = words
        return receipt
    if check["matched"] < min(10, len(poppler["words"])) or check["agreement"] < AGREEMENT_MIN:
        receipt["reason"] = "table_geometry_word_extractor_disagreement"
        receipt["words"] = words
        return receipt
    # Place chars using word-relative geometry; unmatched chars use the measured
    # page offset. This keeps char boxes correct even where pdfplumber's absolute
    # origin is not Poppler's.
    by_text = {}
    for word in pw:
        by_text.setdefault(word["text"], []).append(word)
    cursor = {}
    for word in words:
        pool = by_text.get(word["text"], [])
        index = cursor.get(word["text"], 0)
        if index < len(pool):
            cursor[word["text"]] = index + 1
            source = pool[index]
            origin = (word["box"][0] - source["x0"] * sx, word["box"][1] - source["top"] * sy)
        else:
            source, origin = None, None
        word["chars"] = [c for c in chars if source is not None
                         and source["x0"] - 0.6 <= c["box"][0] and c["box"][2] <= source["x1"] + 0.6
                         and source["top"] - 0.6 <= c["box"][1] and c["box"][3] <= source["bottom"] + 0.6]
        for c in word["chars"]:
            if origin:
                c["raster_box"] = [c["box"][0] * sx + origin[0], c["box"][1] * sy + origin[1],
                                   c["box"][2] * sx + origin[0], c["box"][3] * sy + origin[1]]
            else:
                c["raster_box"] = to_raster([c["box"][0] + check["dx"], c["box"][1] + check["dy"],
                                             c["box"][2] + check["dx"], c["box"][3] + check["dy"]],
                                            geometry, dimensions)
    receipt["status"] = "checked"
    receipt["words"] = words
    receipt["char_count"] = len(chars)
    receipt["word_count"] = len(words)
    return receipt


# ---------------------------------------------------------------------------- ink

def ink_boxes(words, gray):
    """Tightest ink bbox per word from the raster (test/acceptance helper).

    Keeps components whose centroid lies inside the word box and whose extent is
    glyph-sized (a table rule or a merged figure cannot widen the box). Returns
    ``{index: [x0, y0, x1, y1]}``.
    """
    import cv2
    import numpy as np
    mask = (gray < INK_LEVEL).astype(np.uint8)
    count, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    result = {}
    for index, word in enumerate(words):
        x0, y0, x1, y1 = word["box"]
        keep = []
        for component in range(1, count):
            cx, cy = centroids[component]
            area = stats[component, 4]
            w, h = stats[component, 2], stats[component, 3]
            if area < 6:
                continue
            if not (x0 <= cx <= x1 and y0 <= cy <= y1):
                continue
            if w > 2 * max(1.0, x1 - x0) or h > 2 * max(1.0, y1 - y0):
                continue
            keep.append(component)
        if keep:
            result[index] = [min(stats[c, 0] for c in keep), min(stats[c, 1] for c in keep),
                             max(stats[c, 0] + stats[c, 2] for c in keep),
                             max(stats[c, 1] + stats[c, 3] for c in keep)]
    return result


def alignment(words, gray, *, tolerance=2.0):
    """Measure ink containment for every word; report violations over tolerance."""
    boxes = ink_boxes(words, gray)
    violations, worst = [], 0.0
    for index, ink in boxes.items():
        box = words[index]["box"]
        delta = max(box[0] - ink[0], box[1] - ink[1], ink[2] - box[2], ink[3] - box[3])
        worst = max(worst, delta)
        if delta > tolerance:
            violations.append(dict(index=index, text=words[index]["text"], delta=delta))
    return dict(words=len(words), measured=len(boxes), unmeasured=len(words) - len(boxes),
                violations=violations, worst=round(worst, 3), tolerance=tolerance)


# ---------------------------------------------------------------------- masks/rules

def render_page(pdf, number, destination, budget):
    """Render through the sidecar's pinned call; import, never re-implement."""
    from foipop_page_render_sidecar import render
    return render(Path(pdf), number, Path(destination), budget)


def raster_masks(raster):
    """Raster mask candidates from the sidecar's flat-fill detector."""
    import numpy as np
    from PIL import Image
    from foipop_page_render_sidecar import flat_mask_regions
    with Image.open(raster) as image:
        gray = np.array(image.convert("L"))
    return [dict(x=int(r["x"]), y=int(r["y"]), w=int(r["w"]), h=int(r["h"]))
            for r in flat_mask_regions(gray)]


def vector_fills(pdf, number, geometry, dimensions, *, limit=MASK_FILL_UNION_MAX):
    """Sized achromatic pdfplumber fills (vector redaction bars), in raster pixels."""
    handle, page = _pdfplumber_page(pdf, number)
    try:
        boxes = _fill_boxes(page, limit, min_width=UNION_FILL_MIN_WIDTH,
                            min_height=UNION_FILL_MIN_HEIGHT)
        dx, dy = plumber_offset(page)
        rects = [to_raster([b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy],
                           geometry, dimensions) for b in boxes]
    finally:
        handle.close()
    return rects


def union_boxes(boxes, *, tolerance=0.0):
    """Stable de-duplicated union of integer pixel boxes, iterated to a fixed point."""
    seen = {}
    for box in boxes:
        key = tuple(round(float(v), 1) for v in box)
        seen[key] = [float(v) for v in box]
    merged = [seen[k] for k in sorted(seen)]
    changed = True
    while changed:
        changed = False
        result = []
        for box in merged:
            target = None
            for other in result:
                if (box[0] <= other[2] + tolerance and other[0] <= box[2] + tolerance
                        and box[1] <= other[3] + tolerance and other[1] <= box[3] + tolerance):
                    target = other
                    break
            if target is None:
                result.append(list(box))
                continue
            before = tuple(target)
            target[0], target[1] = min(target[0], box[0]), min(target[1], box[1])
            target[2], target[3] = max(target[2], box[2]), max(target[3], box[3])
            if tuple(target) != before:
                changed = True
        merged = result
    return merged


def mask_union(pdf, number, raster, geometry, dimensions, *, budget=None):
    """Vector fills + raster mask candidates in raster pixels, plus a receipt hash.

    Raster candidates come from the sidecar's ``flat_mask_regions`` (import only);
    vector fills are pdfplumber grey/dark rectangles. ``budget`` is unused for an
    already-rendered raster and exists so a caller may pass the sidecar Budget that
    rendered it; the caller owns raster lifecycle.
    """
    raster_boxes = [dict(x=r["x"], y=r["y"], w=r["w"], h=r["h"]) for r in raster_masks(raster)]
    vector_boxes = vector_fills(pdf, number, geometry, dimensions)
    boxes = ([dict(x=b["x"], y=b["y"], w=b["w"], h=b["h"]) for b in raster_boxes]
             + [dict(x=b[0], y=b[1], w=b[2] - b[0], h=b[3] - b[1]) for b in vector_boxes])
    payload = dict(raster=raster_boxes, vector=[[round(v, 2) for v in b] for b in vector_boxes])
    return dict(boxes=union_boxes([[b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"]] for b in boxes]),
                raster_count=len(raster_boxes), vector_count=len(vector_boxes),
                sha256=hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest())


def ruling_segments(page, geometry, dimensions, *, offset=None, min_length=8):
    """Long horizontal/vertical rules (lines + thin filled/stroked rects) in pixels."""
    if offset is None:
        offset = plumber_offset(page)
    check = dict(dx=offset[0], dy=offset[1])
    horizontal, vertical = [], []
    for item in page.lines:
        width, height = abs(item["x1"] - item["x0"]), abs(item["bottom"] - item["top"])
        if width >= min_length and width >= 3 * max(height, 1e-9):
            horizontal.append(item)
        elif height >= min_length and height >= 3 * max(width, 1e-9):
            vertical.append(item)
    for item in list(page.rects) + list(page.curves):
        width, height = item["x1"] - item["x0"], item["bottom"] - item["top"]
        if width >= min_length and height <= 3:
            horizontal.append(dict(x0=item["x0"], x1=item["x1"], top=item["top"]))
        elif height >= min_length and width <= 3:
            vertical.append(dict(top=item["top"], bottom=item["bottom"], x0=item["x0"]))
    sx, sy = raster_scale(geometry, dimensions)
    h = sorted({round((item["top"] + check["dy"]) * sy, 1) for item in horizontal})
    v = sorted({round((item["x0"] + check["dx"]) * sx, 1) for item in vertical})
    return dict(horizontal=h, vertical=v)


def ruling_grids(segments, *, min_rows=LINED_MIN_ROWS, min_cols=LINED_MIN_COLS, gap=3.0):
    """Largest (rows, cols) grid supported by ruling segments; None when unlined."""
    hs, vs = segments["horizontal"], segments["vertical"]
    if len(hs) < min_rows + 1 or len(vs) < min_cols + 1:
        return None
    rows = _group(hs, gap)
    cols = _group(vs, gap)
    if len(rows) - 1 < min_rows or len(cols) - 1 < min_cols:
        return None
    return dict(rows=len(rows) - 1, cols=len(cols) - 1,
                bands=[rows[0], rows[-1], cols[0], cols[-1]])


def _group(values, gap):
    out = []
    for value in sorted(values):
        if out and value - out[-1][-1] <= gap:
            out[-1].append(value)
        else:
            out.append([value])
    return [sum(items) / len(items) for items in out]


# ------------------------------------------------------------------------ signals

def numeric_lanes(words, *, min_bands=LANE_MIN_BANDS):
    """Right-edge x positions of numeric lanes present in >= min_bands row bands."""
    lanes = {}
    for word in words:
        if not word["numeric"]:
            continue
        key = round(word["box"][2] / LANE_TOLERANCE)
        lanes.setdefault(key, []).append((word["box"][2], round(word["box"][1] / BAND_TOLERANCE)))
    edges = []
    for items in lanes.values():
        if len({band for _x, band in items}) < min_bands:
            continue
        edges.append(round(sorted(x for x, _band in items)[len(items) // 2], 1))
    return sorted(edges)


def gutter_bands(words, *, min_width=6.0, min_rows=3):
    """Whitespace columns separating word clusters over the page's word rows."""
    if not words:
        return []
    top = min(w["box"][1] for w in words)
    bottom = max(w["box"][3] for w in words)
    bands = {}
    for word in words:
        y0, y1 = word["box"][1], word["box"][3]
        if y1 - y0 <= 0 or y1 < top or y0 > bottom:
            continue
        bands.setdefault(round(y0 / BAND_TOLERANCE), []).append(word["box"])
    rows = [boxes for boxes in bands.values() if len(boxes) >= min_rows]
    if not rows:
        return []
    spans = sorted((box[0], box[2]) for boxes in rows for box in boxes)
    merged = []
    for x0, x1 in spans:
        if merged and x0 <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], x1)
        else:
            merged.append([x0, x1])
    gutters = []
    for (_, left), (right, _) in zip(merged, merged[1:]):
        if right - left >= min_width:
            gutters.append([round(left, 1), round(right, 1)])
    return gutters


def _fill_luminance(item):
    color = item.get("non_stroking_color")
    if isinstance(color, (int, float)):
        return float(color), True
    if not isinstance(color, (list, tuple)):
        return None
    if len(color) == 1:
        return float(color[0]), True
    if len(color) == 3:
        return sum(color) / 3, max(color) - min(color) <= 0.1
    if len(color) == 4:
        # CMYK: convert through RGB; pure K stays achromatic, a colour channel does not.
        cyan, magenta, yellow, black = (float(value) for value in color)
        rgb = [1 - min(1.0, cyan + black), 1 - min(1.0, magenta + black),
               1 - min(1.0, yellow + black)]
        return sum(rgb) / 3, max(rgb) - min(rgb) <= 0.1
    return None


def _mask_fill_box(item, limit, *, min_width, min_height):
    """A redaction-shaped achromatic fill, or None."""
    if not item.get("fill"):
        return None
    measured = _fill_luminance(item)
    if measured is None:
        return None
    luminance, achromatic = measured
    if luminance > limit or not achromatic:
        return None
    width, height = item["x1"] - item["x0"], item["bottom"] - item["top"]
    if width < min_width or height < min_height:
        return None
    return [item["x0"], item["top"], item["x1"], item["bottom"]]


def _fill_boxes(page, limit, *, min_width, min_height):
    boxes = []
    for item in list(page.rects) + list(page.curves):
        box = _mask_fill_box(item, limit, min_width=min_width, min_height=min_height)
        if box:
            boxes.append(box)
    return boxes


def plumber_signals(page):
    """Frozen-sample signal: lined tables (rows>=3, cols>=2) and numeric lanes."""
    words = page.extract_words()
    numeric = [w for w in words if is_numeric(w["text"])]
    lined = [t for t in page.find_tables() if len(t.rows) >= LINED_MIN_ROWS and len(t.columns) >= LINED_MIN_COLS]
    cells = sum(1 for t in lined for row in t.rows for cell in row.cells if cell is not None)
    boxes = [dict(text=w["text"], box=[w["x0"], w["top"], w["x1"], w["bottom"]],
                  numeric=is_numeric(w["text"])) for w in words]
    lanes = numeric_lanes(boxes)
    gutters = gutter_bands(boxes)
    mask_fills = len(_fill_boxes(page, MASK_FILL_MAX, min_width=MASK_FILL_MIN_WIDTH,
                                 min_height=MASK_FILL_MIN_HEIGHT))
    signals = dict(words=len(words), numeric_words=len(numeric), numeric_lanes=len(lanes),
                   lane_edges=lanes, ruled_tables=len(lined), ruled_cells=cells,
                   max_rows=max([len(t.rows) for t in lined], default=0),
                   max_cols=max([len(t.columns) for t in lined], default=0),
                   gutters=len(gutters), mask_fills=mask_fills,
                   signal=bool(lined or len(lanes) >= 2))
    signals["classification"] = classify_page(signals, mask_hit=bool(mask_fills))
    return signals


def detect_page(pdf, number):
    """Signals for one embedded-text page; no raster and no model call."""
    import pdfplumber
    handle = pdfplumber.open(str(pdf))
    try:
        if not 1 <= number <= len(handle.pages):
            raise ValueError("table_geometry_page_count")
        page = handle.pages[number - 1]
        return plumber_signals(page)
    finally:
        handle.close()


def classify_page(signals, *, mask_hit=False):
    """Conservative promotion. Only ``data_table`` authorises downstream extraction.

    Rules (deterministic, documented in table-geometry.md):
    * a mask-touching grid is ``masked_table`` (never ``data_table``);
    * ``data_table`` needs two aligned numeric lanes or a ruled grid with >=5 rows,
      in both cases >=12 numeric tokens;
    * a ruled grid without the numeric bar is ``list_table``; otherwise ``ambiguous``.
    """
    if mask_hit:
        return "masked_table" if signals.get("ruled_tables") else "masked_region"
    lanes = signals.get("numeric_lanes", 0)
    numeric = signals.get("numeric_words", 0)
    if numeric >= DATA_MIN_NUMERIC and (
            lanes >= DATA_MIN_LANES
            or (signals.get("max_rows", 0) >= DATA_MIN_RULED_ROWS and signals.get("max_cols", 0) >= LINED_MIN_COLS)):
        return "data_table"
    if signals.get("ruled_tables") and signals.get("max_rows", 0) >= LINED_MIN_ROWS:
        return "list_table"
    if lanes >= DATA_MIN_LANES:
        return "numeric_list"
    return "ambiguous"


def glyph_gap_flags(words, *, tolerance=GAP_EM):
    """Flag numeric tokens printed with an internal gap >= tolerance em.

    Uses the raster-box x geometry only; a gap between adjacent glyphs inside one
    token refuses the numeric parse (the ``7 0-10.5`` / ``8 0,865.40`` class).
    """
    flags = []
    for word in words:
        if not word["numeric"] or "chars" not in word:
            continue
        chars = sorted(word.get("chars", []),
                       key=lambda c: (c["raster_box"] if "raster_box" in c else c["box"])[0])
        if len(chars) < 2:
            continue
        heights = [c["raster_box"][3] - c["raster_box"][1] for c in chars if "raster_box" in c]
        em = sorted(heights)[len(heights) // 2] if heights else 0
        for left, right in zip(chars, chars[1:]):
            gap = right["raster_box"][0] - left["raster_box"][2]
            if em and gap >= tolerance * em:
                flags.append(dict(text=word["text"], gap=round(gap, 2), em=round(em, 2)))
                break
    return flags


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
