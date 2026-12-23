#!/usr/bin/env python3
"""Deterministic native-table candidate extractor for the table dataset lane (WP2).

Owner: WP2 (new extractor module). It consumes WP1's geometry layer
(``foipop_table_geometry``) and produces **candidate** table datasets:

* lined-grid topology from the PDF's own ruling lines (pdfplumber lattice), with
  unruled body rows inside a ruled frame split at whitespace (``_split_whitespace_rows``);
* borderless column topology from stable printed lanes (numeric right edges, text left
  edges) with whitespace-placed boundaries;
* header-band detection;
* continuation linking across consecutive physical pages of one asset (plan §2);
* a word coverage ledger (assigned / contextual / unassigned) for every page.

It never verifies a cell: no witness, no adjudication, no model call, no OCR. A
candidate cell is at most ``unverified`` (present reading) or ``residual`` (no
public reading). Verification is WP3's selector; identity, record binding and R2/D1
publication are WP4/WP6. Nothing here writes a datastore, reads the private
redaction/guess store or calls a network.

The output document is ``foipop.native-table-candidates/v1`` (this module). A
scoring view for the WP11 acceptance harness is produced by
``to_scoring_candidate()``.

Refusals are named and fail closed: unsupported page geometry, no separable
topology, a masked/empty column, an ambiguous numeric merge hazard, a page with no
table. Records are never dropped.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_table_geometry as geometry  # noqa: E402
import foipop_table_header_continuity as continuity  # noqa: E402

SCHEMA = "foipop.native-table-candidates/v1"

# Anchor convention (WP0 report open question 4): a native table is anchored to the
# first physical page and table ordinal of its dataset, independent of title/bbox and
# stable across re-localisation.
ANCHOR_PREFIX = "native-table"

# Borderless topology thresholds.
LINE_OVERLAP = 0.5           # vertical overlap for grouping words into one printed line
MERGE_HAZARD_EM = 0.5        # adjacent numeric tokens closer than this are a merge hazard
# Printed values that never label a column: a row carrying one is data (review-4 P1-4).
HEADER_PLACEHOLDER = {"n/a", "na", "n.a.", "pending", "null", "nil", "tbd", "tba",
                      "unknown", "none", "-", "--"}
MIN_BORDERLESS_LINES = 4
BLOCK_GAP_RATIO = 1.5        # a printed table block ends upward at a vertical gap above
                            # this times the median line pitch (review-4 P1-1)
BLOCK_GAP_RATIO_DOWN = 2.5   # ... and downward at this multiple: 56ur prints its
                            # eastern total 2.0 line pitches below the last row but the
                            # page footer 6.8 pitches below (4uyg/xgww footers 2.7)

# Borderless numeric-lane column model (see ``_borderless_table``).
LANE_TOL_PT = 1.0            # edges this close belong to one lane
LANE_ANCHOR_GAP_PT = 2.75    # hard floor for the cell-start gap; the live rule scales with
                             # the measured word space (review-4 P1-3): a word anchors only
                             # when the gap before it is a column gutter, never an intra-cell
                             # word space, and a printed run of word spaces is one text run.
ANCHOR_SPACE_FACTOR = 1.5    # ... at least this many measured space advances
ANCHOR_SPACE_RUN = 1.5       # ... and the gap is a printed run of word spaces, not a
                             # gutter that merely carries a padding space (ratio ~1)
ANCHOR_SPACE_MAX = 3         # a genuine word gap is at most this many space glyphs;
                             # xgww pads a column gutter with a run of 12+ spaces
LANE_SUPPORT = 0.5           # a lane must appear on this fraction of printed lines
LANE_MIN_LINES = 4           # ... and never on fewer lines than this

# Continuation signature tolerance (fraction of page width).
SIGNATURE_TOLERANCE = 0.02


def _stable_json(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _digest(payload):
    return hashlib.sha256(_stable_json(payload).encode()).hexdigest()


def _norm(text):
    return " ".join((text or "").split())


def _median(values):
    values = sorted(values)
    return values[len(values) // 2] if values else 0.0


def _span_count(intervals, lo, hi, tol=0.5):
    """How many lattice rows/columns a cell box spans (at least one)."""
    count = 0
    for item in intervals:
        if item is None:
            continue
        a, b = item
        if a >= lo - tol and b <= hi + tol:
            count += 1
    return max(1, count)


def anchor(first_page, table_index):
    return f"{ANCHOR_PREFIX}:{int(first_page)}:{int(table_index)}"


def dataset_id(asset_id, first_page, table_index):
    """Readable candidate dataset identity; WP0/WP4 rebind to a record later."""
    return f"{asset_id}:{anchor(first_page, table_index)}"


# ------------------------------------------------------------------ coordinates

def _raster_and_points(pdf, number, dimensions):
    """One WP1 ledger, plus the scale needed to move between raster and points."""
    ledger = geometry.ledger(pdf, number, dimensions)
    return ledger


def _enrich(ledger, geometry_receipt, dimensions):
    """Add the page-local index and point box every downstream helper expects."""
    for index, word in enumerate(ledger.get("words", [])):
        word["index"] = index
        word["pt_box"] = _to_points(word["box"], geometry_receipt, dimensions)
        word["numeric"] = geometry.is_numeric(word["text"])
    return ledger


def _to_points(box, geometry_receipt, dimensions):
    """Raster pixels -> pdfplumber point space (visual top-left, MediaBox x)."""
    sx, sy = geometry.raster_scale(geometry_receipt, dimensions)
    dx = float(geometry_receipt["cropbox"][0])
    return [box[0] / sx + dx, box[1] / sy, box[2] / sx + dx, box[3] / sy]


def _to_raster(box, geometry_receipt, dimensions, dy=0.0):
    """pdfplumber point space -> raster pixels (WP1 correction plus a measured y origin).

    WP1 fixes x with ``-cropbox.x0`` and leaves y at 0; on pages whose CropBox start
    differs from the MediaBox, pdfplumber's ``top`` and Poppler's y do not share an
    origin. ``_y_offset`` measures the constant residual from unique words on the
    page and passes it here, so a lattice cell box can be compared with the Poppler
    word ledger.
    """
    dx = -float(geometry_receipt["cropbox"][0])
    return geometry.to_raster([box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy],
                              geometry_receipt, dimensions)


def _plumber_bbox(box, geometry_receipt, dimensions, dy=0.0):
    """pdfplumber point box -> the extractor's point frame (the cell source_bbox frame).

    ``_to_points`` turns raster pixels back into points; the round trip through
    ``_to_raster`` puts a pdfplumber table box (and therefore the printed-table scope)
    in exactly the frame the emitted cell ``source_bbox`` values use.
    """
    return _to_points(_to_raster(list(box), geometry_receipt, dimensions, dy),
                      geometry_receipt, dimensions)



Y_ORIGIN_TOL_PT = 1.5   # derived pdfplumber->Poppler y origin must match measured word
                        # tops or bottoms within this (the selector's measure_offset rule)


def _y_offset(ledger, plumber_page):
    """Poppler-y minus pdfplumber-top: derived from the page boxes, then measured.

    The origin is a property of the page boxes: pdfplumber's ``top`` is measured from its
    own CropBox corner, so the offset is ``-cropbox.y0`` (0 on an origin-0 page, +11.5 on
    the nonzero-origin v7pf/h8gj/kv4g/xgww pages). The median word-top delta alone is not
    an origin: Poppler and pdfplumber place a word's *top* at different ascent heights per
    font (Calibri: Poppler's top is 3.2 pt higher), and using it shifted every lattice cell
    of ``cv7d-ayfs:7`` 3.2 pt off its ruled grid (450 ``topology_unsupported``) and
    ``kv4g-wyi2:4`` 3.5 pt up (witness B's crop cut the glyphs). The derived offset is
    accepted when unique words' tops *or* bottoms land within ``Y_ORIGIN_TOL_PT``;
    otherwise the measured top delta is kept (previous behaviour, fail-closed downstream:
    WP3 re-checks every cell edge against its own rules).
    """
    from collections import Counter
    poppler = ledger["words"]
    plumber = plumber_page.extract_words()
    counts = Counter(w["text"] for w in poppler)
    other = Counter(w["text"] for w in plumber)
    unique = [w for w in poppler if counts[w["text"]] == 1 and other.get(w["text"]) == 1]
    by_text = {w["text"]: w for w in plumber}
    tops = [w["pt_box"][1] - by_text[w["text"]]["top"] for w in unique]
    bottoms = [w["pt_box"][3] - by_text[w["text"]]["bottom"] for w in unique]
    if len(tops) < 5:
        return 0.0
    derived = -float(plumber_page.cropbox[1])
    if min(abs(_median(tops) - derived), abs(_median(bottoms) - derived)) <= Y_ORIGIN_TOL_PT:
        return derived
    return _median(tops)


def _centre(box):
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


def _contains(box, x, y, tolerance=0.0):
    return (box[0] - tolerance <= x <= box[2] + tolerance
            and box[1] - tolerance <= y <= box[3] + tolerance)


def _overlap(a, b):
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (x1 - x0) * (y1 - y0)


def _area(box):
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


# ------------------------------------------------------------------ cell text

def _cell_lines(words):
    """One cell's words grouped into printed lines in reading order.

    Words are grouped by vertical overlap (a printed line shares a y band), never by
    x: two tokens of one line can be far apart horizontally inside a cell.
    """
    ordered = sorted(words, key=lambda w: (round(w["pt_box"][1], 1), w["pt_box"][0]))
    lines = []
    for word in ordered:
        height = max(1e-6, word["pt_box"][3] - word["pt_box"][1])
        placed = False
        for line in lines:
            overlap = max(0.0, min(word["pt_box"][3], line["box"][3])
                          - max(word["pt_box"][1], line["box"][1]))
            if overlap / height >= 0.5:
                line["words"].append(word)
                line["box"] = [min(line["box"][0], word["pt_box"][0]),
                               min(line["box"][1], word["pt_box"][1]),
                               max(line["box"][2], word["pt_box"][2]),
                               max(line["box"][3], word["pt_box"][3])]
                placed = True
                break
        if not placed:
            lines.append(dict(box=list(word["pt_box"]), words=[word]))
    return [" ".join(w["text"] for w in sorted(line["words"], key=lambda w: w["pt_box"][0]))
            for line in lines]


def _assemble(words):
    """Join one cell's words in reading order, wrapped lines separated by a space."""
    return _norm(" ".join(p for p in _cell_lines(words) if p))


def _merge_hazard(words):
    """Adjacent numeric-ish tokens printed within the merge-hazard gap.

    Two numeric tokens (or a numeric token followed by a token that begins with a
    digit) closer than ``MERGE_HAZARD_EM`` em cannot be separated by gutter evidence;
    their concatenation is exactly the ``902971022002`` / ``7 0-10.5`` hazard class.
    Only tokens that share a column band are a hazard: a real gutter separates columns.
    """
    ordered = sorted(words, key=lambda w: (round(w["pt_box"][1], 1), w["pt_box"][0]))
    em = _median([w["pt_box"][3] - w["pt_box"][1] for w in ordered])
    if not em:
        return []
    hazards = []
    for left, right in zip(ordered, ordered[1:]):
        if abs(left["pt_box"][3] - right["pt_box"][3]) > em * 0.6:
            continue
        gap = right["pt_box"][0] - left["pt_box"][2]
        if gap < 0 or gap >= MERGE_HAZARD_EM * em:
            continue
        left_numeric = geometry.is_numeric(left["text"]) or bool(_digits(left["text"]))
        right_numeric = geometry.is_numeric(right["text"]) or right["text"][:1].isdigit()
        if left_numeric and right_numeric:
            hazards.append(dict(texts=[left["text"], right["text"]], gap=round(gap, 2)))
    return hazards


def _digits(text):
    return "".join(c for c in text if c.isdigit())


NUMERIC_RANGE = re.compile(r"[+-]?\d[\d,.]*(?:[-\u2013]\d[\d,.]*)?")


def _gap_flag(words):
    """Cell-level glyph-gap flag: intra-word (WP1) plus inter-word numeric split."""
    flags = []
    for word in words:
        chars = sorted(word.get("chars", []),
                       key=lambda c: (c.get("raster_box") or c.get("box"))[0])
        raster_boxes = [c["raster_box"] for c in chars if "raster_box" in c]
        if len(raster_boxes) >= 2 and geometry.is_numeric(word["text"]):
            em = _median([b[3] - b[1] for b in raster_boxes])
            for left, right in zip(raster_boxes, raster_boxes[1:]):
                if em and right[0] - left[2] >= geometry.GAP_EM * em:
                    flags.append(dict(text=word["text"], kind="intra_word"))
                    break
    ordered = sorted(words, key=lambda w: (round(w["pt_box"][1], 1), w["pt_box"][0]))
    em = _median([w["pt_box"][3] - w["pt_box"][1] for w in ordered])
    for left, right in zip(ordered, ordered[1:]):
        if abs(left["pt_box"][3] - right["pt_box"][3]) > em * 0.6:
            continue
        gap = right["pt_box"][0] - left["pt_box"][2]
        if not em or gap < geometry.GAP_EM * em:
            continue
        joined = left["text"] + right["text"]
        # Only a quantity whose gap could hide a decimal point is the hazard class
        # (``7 0-10.5`` / ``8 0,865.40``). A time such as ``05 00:13`` is a printed
        # field separator, not a split numeric token, and is never flagged.
        if ":" in joined or "/" in joined:
            continue
        if NUMERIC_RANGE.fullmatch(joined) and geometry.is_numeric(left["text"]):
            flags.append(dict(text=f"{left['text']} {right['text']}", kind="inter_word"))
    return bool(flags)


# ------------------------------------------------------------------ page render

def render_page(pdf, number, raster_dir, budget):
    """Render one page through the sidecar's pinned call; caller owns the file."""
    raster_dir = Path(raster_dir) if raster_dir else Path(tempfile.gettempdir()) / "foipop-wp2-rasters"
    raster_dir.mkdir(parents=True, exist_ok=True)
    if budget is None:
        from foipop_page_render_sidecar import Budget
        budget = Budget(raster_dir)
    destination = raster_dir / f"{Path(pdf).stem}-p{int(number):05d}.png"
    if destination.exists():
        from PIL import Image
        with Image.open(destination) as image:
            dimensions = list(image.size)
        return dict(sha256=geometry.sha256_file(destination), dimensions=dimensions,
                    path=destination)
    result = geometry.render_page(pdf, number, destination, budget)
    result["path"] = destination
    return result


def _mask_union(pdf, number, geometry_receipt, dimensions, raster_path, budget=None):
    return geometry.mask_union(pdf, number, Path(raster_path), geometry_receipt, dimensions,
                               budget=budget)


def _band_filled(raster_path, band):
    """True when a rule-bounded column band is covered by a non-white fill."""
    import numpy as np
    from PIL import Image
    x0, y0 = int(math.floor(band[0])), int(math.floor(band[1]))
    x1, y1 = int(math.ceil(band[2])), int(math.ceil(band[3]))
    with Image.open(raster_path) as image:
        gray = np.array(image.convert("L"))
    height, width = gray.shape[:2]
    x0, x1 = max(0, x0), min(width, x1)
    y0, y1 = max(0, y0), min(height, y1)
    if x1 <= x0 or y1 <= y0:
        return False
    sub = gray[y0:y1, x0:x1]
    return float((sub < 250).mean()) >= 0.5


# ------------------------------------------------------------------ lined route

def _row_kind(cells):
    texts = [_norm(c["raw"]).upper() for c in cells]
    joined = " ".join(texts)
    if not any(texts):
        return "spacer"
    if "TOTAL" in joined and not joined.startswith("TOTAL"):
        return "subtotal"
    if joined.startswith("TOTAL") or " TOTALS" in joined:
        return "total"
    return "data"


def _headers_equal(rows, prior_headers):
    """True when these header rows print the same text as a previous page's header."""
    if prior_headers is None:
        return False
    return ([_norm(" ".join(r)) for r in rows]
            == [_norm(" ".join(r)) for r in prior_headers])


def _header_rows(text_rows, numeric_columns, prior_headers=None):
    """Leading header bands (plan: header band detection).

    Rule (calibrated on the N1 development pages, never on held-out icfv pages):

    * a row that prints a number is never a header;
    * row 0 is a header when it carries no number;
    * a later row is a header only when its first cell is non-empty, it carries no
      placeholder value (``N/A``, ``pending``, ``-`` ...), and either it labels more
      than one column or its only non-empty cells fall inside numeric columns (a printed
      date/unit continuation such as the 5-Jun-2012 cell);
    * a blank row stays header only when the next non-blank row is still a header;
    * a row with a single non-empty cell in a text column is a section/body row.

    ``prior_headers`` are the header rows printed on the previous physical page of
    the same asset. On a page that continues a dataset, row 0 is only a header when
    it repeats that printed header and the rows after it are headers only if row 0 was;
    otherwise it is a printed body row and must not be discarded (review-4 P1-4).
    """
    if not text_rows:
        return 0
    continuation = prior_headers is not None
    if not numeric_columns:
        if not any(t.strip() for t in text_rows[0]):
            return 0
        if continuation:
            return 1 if _headers_equal([text_rows[0]], prior_headers) else 0
        return 1

    def nonempty(i):
        return [j for j, t in enumerate(text_rows[i]) if t.strip()]

    def numeric(i):
        return any(geometry.is_numeric(text_rows[i][j]) for j in nonempty(i))

    def placeholder(i):
        return any(_norm(text_rows[i][j]).lower() in HEADER_PLACEHOLDER
                   for j in nonempty(i))

    def row_is_header(i, first):
        cells = nonempty(i)
        if not cells:
            return None
        if numeric(i):
            return False
        if first:
            return True
        if text_rows[i][0].strip() and len(cells) >= 2 and not placeholder(i):
            return True
        if set(cells) <= numeric_columns:
            return True
        return False

    count = 0
    for i in range(len(text_rows)):
        first = (i == 0 and not continuation) or (i == 0 and _headers_equal([text_rows[0]],
                                                                            prior_headers))
        verdict = row_is_header(i, first)
        if verdict is True:
            count = i + 1
            continue
        if verdict is None and count:  # blank row: header only if a header follows
            nxt = next((k for k in range(i + 1, len(text_rows)) if nonempty(k)), None)
            if nxt is not None and row_is_header(nxt, False) is True:
                continue
        break
    return count


def _numeric_columns(text_rows):
    """Column indices whose non-empty values are numeric-dominant (>=3 and >=50%)."""
    if not text_rows:
        return set()
    width = max(len(r) for r in text_rows)
    result = set()
    for j in range(width):
        values = [r[j] for r in text_rows if j < len(r) and r[j].strip()]
        if len(values) >= 3 and sum(1 for v in values if geometry.is_numeric(v)) >= max(3, len(values) // 2):
            result.add(j)
    return result


def _load_gray(raster_path):
    """Load one rendered page as a grayscale numpy array, or None."""
    if not raster_path:
        return None
    import numpy as np
    from PIL import Image
    with Image.open(raster_path) as image:
        return np.array(image.convert("L"))


def _box_fill_fraction(gray, box):
    """Fraction of a raster cell box covered by non-white pixels."""
    x0, y0 = int(math.floor(box[0])), int(math.floor(box[1]))
    x1, y1 = int(math.ceil(box[2])), int(math.ceil(box[3]))
    height, width = gray.shape[:2]
    x0, x1 = max(0, x0), min(width, x1)
    y0, y1 = max(0, y0), min(height, y1)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return float((gray[y0:y1, x0:x1] < 250).mean())


# A printed label line that ends like this continues on the next line (wrapped cell) ...
WRAP_TAIL = re.compile(r"(?:[-/,&(\u2013]|\b(?:and|or|nor|of|the|to|for|in|with|a|an))\s*$",
                       re.IGNORECASE)
# ... and so does a line that starts like this.
WRAP_HEAD = re.compile(r"^(?:[(\[&/,\-\u2013]|(?:and|or|nor|of|the|to|for|in|with|by|per|"
                       r"excl|incl|excluding|including|net|less|plus)\b)", re.IGNORECASE)
GRID_PITCH_TOL = 0.03      # a band of k printed rows is k times the table's ruled row
                           # pitch within this fraction of the pitch (5zuk-zuyq:136: 0.4 %)
GRID_SLOT_TOL = 0.10       # each printed line sits in its own row slot within this
                           # fraction of the pitch (5zuk: <= 0.4 %)
GRID_SPREAD_TOL = 0.05     # the single-line ruled rows that set the pitch agree this well


def _raster_lines(words):
    """Printed lines of raster-space ledger words: ``[(y0, y1, [words])]`` top to bottom.

    Same grouping as ``_lines`` (vertical overlap >= ``LINE_OVERLAP`` of the word
    height), on the raster ``box`` so the line extents share the lattice cell frame.
    """
    lines = []
    for word in sorted(words, key=lambda w: (w["box"][1], w["box"][0])):
        height = max(1e-6, word["box"][3] - word["box"][1])
        for line in lines:
            overlap = max(0.0, min(word["box"][3], line[1]) - max(word["box"][1], line[0]))
            if overlap / height >= LINE_OVERLAP:
                line[0], line[1] = min(line[0], word["box"][1]), max(line[1], word["box"][3])
                line[2].append(word)
                break
        else:
            lines.append([word["box"][1], word["box"][3], [word]])
    lines.sort(key=lambda line: line[0])
    return [tuple(line) for line in lines]


def _number_format(text):
    """Printed shape of a numeric token: digits collapsed, separators and marks kept.

    ``35`` -> ``9``, ``12.5%`` -> ``9.9%``, ``$1,234.50`` -> ``$9,9.9``. Two stacked values
    of different shapes (a count over a percent) are two statistics of one row, never
    two rows."""
    return re.sub(r"\d+", "9", text)


def _row_band(cells, ledger):
    """``(y0, y1, lines, per_cell, boxes)`` for one row of single-row cells, or ``None``."""
    anchors = [cell for cell in cells if cell is not None]
    if not anchors or any(cell["rowspan"] != 1 for cell in anchors):
        return None
    per_cell = [_words_in(cell["box"], ledger) for cell in anchors]
    lines = _raster_lines([word for found in per_cell for word in found])
    y0 = min(cell["box"][1] for cell in anchors)
    y1 = max(cell["box"][3] for cell in anchors)
    return y0, y1, lines, per_cell, [cell["box"] for cell in anchors]


def _row_grid(bands):
    """The table's ruled body row pitch and line offset, from single-line ruled rows.

    A body row that the page rules on its own (one printed line carrying a number) shows
    the row grid the table is printed on: its height is the pitch, and the line sits at a
    fixed offset from the row centre. ``None`` when the table has no such row or its
    single rows disagree on the pitch: then nothing is split.
    """
    singles = [(y1 - y0, (lines[0][0] + lines[0][1]) / 2.0 - (y0 + y1) / 2.0)
               for y0, y1, lines, _cells, _boxes in bands
               if len(lines) == 1 and any(w["numeric"] for w in lines[0][2])]
    if not singles:
        return None
    heights = sorted(h for h, _o in singles)
    pitch = _median(heights)
    if pitch <= 0 or heights[-1] - heights[0] > GRID_SPREAD_TOL * pitch:
        return None
    return pitch, _median([o for _h, o in singles])


WRAP_SPACE_EM = 0.33       # space advance assumed by the wrap-fit test, in word heights
                           # (Helvetica 0.278 em; the larger value refuses more splits)


def _wrap_fits(by_line, box):
    """True when a text cell's line breaks look like automatic wrapping.

    A line break where the next line's first word would have fit after the line (one
    space advance, inside the cell's text width) is a deliberate new entry; a break where
    it would not have fit is what a word-wrapping layout produces, so the lines are one
    label. The text width is the cell box less the left inset the text shows, mirrored on
    the right. Measured on Poppler word boxes, the frame of the cell box.
    """
    ordered = [sorted(by_line[n], key=lambda w: w["box"][0]) for n in sorted(by_line)]
    inset = max(0.0, min(words[0]["box"][0] for words in ordered) - box[0])
    limit = box[2] - inset
    for upper, lower in zip(ordered, ordered[1:]):
        first = lower[0]
        height = first["box"][3] - first["box"][1]
        width = first["box"][2] - first["box"][0]
        if upper[-1]["box"][2] + WRAP_SPACE_EM * height + width > limit:
            return True
    return False


def _whitespace_split(band, grid):
    """Sub-row boundaries for one lattice row whose body rows are not ruled, or ``None``.

    A partially ruled crosstab (5zuk-zuyq:136) rules its frame, header band and columns
    but prints several body rows inside one lattice row, separated only by whitespace.
    Line breaks alone cannot tell several rows from one row with a wrapped label and
    stacked values (``Neither Agree`` / ``Nor Disagree`` over ``35`` / ``12.5%``;
    ``Total`` / ``(excluding HST)``), so the row is split only on positive evidence that
    every printed line is a whole row of its own:

    * the table's row grid: the page rules single-line body rows elsewhere in the same
      table, they agree on one pitch, the band is exactly ``k`` pitches tall for its ``k``
      printed lines, and each line sits in its own slot at the same offset the single
      rows show. A wrapped label inside one ruled row breaks this: its lines sit at the
      font's leading, and the row's padding is counted once, not ``k`` times;
    * every cell of the row is a single-row lattice cell; consecutive lines do not overlap;
    * every column that prints anything prints on *every* line; each column is
      all-numeric or all-text; at least one column prints a number on every line; and a
      numeric column prints the same number shape on every line (no count over percent);
    * no text line reads as a continuation: it does not start lower-case, with ``(`` or a
      joining word (``Nor``, ``and``, ``excluding`` ...), and the line above it does not
      end in a joiner (``-`` ``/`` ``,`` ``&`` ``and`` ``of`` ...);
    * wrap fit (``_wrap_fits``): in every text cell, the next line's first word would have
      fit after the line above it, so the break is not automatic wrapping.

    Anything else leaves the row whole: it stays one row (WP3's stacked-line rule makes it
    residual), or the collapsed-row refusal applies. WP3 re-checks only that each new row
    edge is whitespace, so this test is the one witness of the split. A two-line band is
    split only when the same table also splits a band of three or more lines
    (``_split_whitespace_rows``). Residual risk: a *manual* line break (a typed newline in a
    wide label cell) beside the same number of same-shape values in every column, in a
    table printed on its row grid, matches every rule.

    Returns the raster y boundaries between sub-rows (midpoints of the whitespace).
    """
    if band is None or grid is None:
        return None
    y0, y1, lines, per_cell, boxes = band
    if len(lines) < 2:
        return None
    pitch, offset = grid
    k = len(lines)
    if abs((y1 - y0) / k - pitch) > GRID_PITCH_TOL * pitch:
        return None
    slot = (y1 - y0) / k
    for n, (l0, l1, _w) in enumerate(lines):
        if abs((l0 + l1) / 2.0 - (y0 + (n + 0.5) * slot) - offset) > GRID_SLOT_TOL * pitch:
            return None
    for (_a0, a1, _aw), (b0, _b1, _bw) in zip(lines, lines[1:]):
        if b0 <= a1:
            return None
    line_of = {}
    for n, (_l0, _l1, members) in enumerate(lines):
        for word in members:
            line_of[word["index"]] = n
    every = set(range(k))
    numeric_on_every_line = False
    for found, box in zip(per_cell, boxes):
        if not found:
            continue
        by_line = {}
        for word in found:
            by_line.setdefault(line_of[word["index"]], []).append(word)
        if set(by_line) != every:
            return None
        texts = [" ".join(w["text"] for w in sorted(by_line[n], key=lambda w: w["box"][0]))
                 for n in sorted(by_line)]
        kinds = {all(word["numeric"] for word in words) for words in by_line.values()}
        if len(kinds) != 1:
            return None          # a column that is numeric on one line and text on another
        if kinds == {True}:
            if len({_number_format(text) for text in texts}) != 1:
                return None      # stacked statistics of one row (count over percent)
            numeric_on_every_line = True
            continue
        for upper, lower in zip(texts, texts[1:]):
            if lower[:1].islower() or WRAP_HEAD.search(lower) or WRAP_TAIL.search(upper):
                return None      # a wrapped label continues on the next line
        if _wrap_fits(by_line, box):
            return None          # the next line's first word did not fit: automatic wrap
    if not numeric_on_every_line:
        return None
    return [(a1 + b0) / 2.0 for (_a0, a1, _aw), (b0, _b1, _bw) in zip(lines, lines[1:])]


def _split_whitespace_rows(lattice, ledger):
    """Split lattice rows that print several whole body rows (see ``_whitespace_split``).

    Returns ``(lattice, covered, split_count)``: the new lattice (row-span free rows
    replaced by one row per printed line, each cell's box cut at the whitespace
    boundaries), the merged-slot set rebuilt from the anchors' spans, and how many
    lattice rows were split. A row crossed by a row span from above is never split.
    """
    spanned = set()
    for i, cells in enumerate(lattice):
        for cell in cells:
            if cell is not None:
                spanned.update(range(i + 1, i + cell["rowspan"]))
    bands = [None if i in spanned else _row_band(cells, ledger)
             for i, cells in enumerate(lattice)]
    grid = _row_grid([band for band in bands if band is not None])
    splits = [_whitespace_split(band, grid) for band in bands]
    # A two-line band is the shape of one row with a wrapped label over two stacked
    # values; it is split only when the same table already prints three or more whole
    # rows in one ruled band (review whitespace-rows P0-1: ``Total Operating`` /
    # ``Expenses (net)`` alone on an exact row grid).
    if not any(bounds and len(bounds) >= 2 for bounds in splits):
        splits = [None] * len(splits)
    out, split = [], 0
    for i, cells in enumerate(lattice):
        bounds = splits[i]
        if not bounds:
            out.append(cells)
            continue
        split += 1
        for k in range(len(bounds) + 1):
            row = []
            for cell in cells:
                if cell is None:
                    row.append(None)
                    continue
                box = list(cell["box"])
                if k:
                    box[1] = bounds[k - 1]
                if k < len(bounds):
                    box[3] = bounds[k]
                row.append(dict(cell, box=box))
            out.append(row)
    covered = set()
    for i, cells in enumerate(out):
        for j, cell in enumerate(cells):
            if cell is None:
                continue
            for dr in range(cell["rowspan"]):
                for dc in range(cell["colspan"]):
                    covered.add((i + dr, j + dc))
    return out, covered, split


def _lined_table(pdf, page, table, ledger, geometry_receipt, dimensions, masks, dy=0.0,
                 gray=None, prior_headers=None):
    """Candidate from a pdfplumber ruling-line lattice, words assigned from the ledger.

    ``prior_headers`` carries the previous physical page's header rows so a headerless
    continuation page does not have its first body row taken for a header (review-3
    P1-2). Printed header rows are kept as ``header_cells`` (``column_header`` role),
    never discarded.
    """
    # Every lattice cell carries its span. WP0 covers a grid exactly once and the
    # selector derives row/column bands from single-span cells, so a merged header or
    # section cell must be one cell with a colspan/rowspan, never a run of empty slots
    # (review-3 P1-1/P1-2).
    column_intervals = [(float(col.bbox[0]), float(col.bbox[2])) for col in table.columns]
    row_intervals = []
    for row in table.rows:
        boxes = [c for c in row.cells if c is not None]
        row_intervals.append((min(b[1] for b in boxes), max(b[3] for b in boxes))
                             if boxes else None)
    lattice, covered = [], set()   # row -> column -> anchor cell | None; merged slots
    for i, row in enumerate(table.rows):
        cells = []
        for j, cell in enumerate(row.cells):
            if cell is None or (i, j) in covered:
                cells.append(None)
                continue
            colspan = _span_count(column_intervals, cell[0], cell[2])
            rowspan = _span_count(row_intervals, cell[1], cell[3])
            for dr in range(rowspan):
                for dc in range(colspan):
                    covered.add((i + dr, j + dc))
            cells.append(dict(box=_to_raster(cell, geometry_receipt, dimensions, dy),
                              rowspan=rowspan, colspan=colspan))
        lattice.append(cells)
    lattice, covered, whitespace_rows = _split_whitespace_rows(lattice, ledger)
    text_rows = []
    for cells in lattice:
        texts = []
        for cell in cells:
            if cell is None:
                texts.append("")
                continue
            texts.append(_assemble(_words_in(cell["box"], ledger)))
        text_rows.append(texts)
    numeric_columns = _numeric_columns(text_rows)
    header_count = _header_rows(text_rows, numeric_columns, prior_headers)

    empty_columns = set()
    width = len(table.columns)
    for j in range(width):
        if not any(text_rows[i][j].strip() for i in range(header_count, len(text_rows))):
            empty_columns.add(j)

    column_bands = [[float(col.bbox[0]), float(col.bbox[2])] for col in table.columns]
    empty_bands_plumber = [(float(table.columns[j].bbox[0]), float(table.columns[j].bbox[2]))
                           for j in sorted(empty_columns)]
    header_cells, rows = [], []
    assigned_indices = set()
    collapsed = False
    for i in range(len(lattice)):
        cells = []
        for j in range(width):
            anchor = lattice[i][j] if j < len(lattice[i]) else None
            if anchor is None and (i, j) in covered:
                continue          # a merged neighbour already owns this slot
            box = anchor["box"] if anchor is not None else None
            rowspan = anchor["rowspan"] if anchor is not None else 1
            colspan = anchor["colspan"] if anchor is not None else 1
            words = _words_in(box, ledger) if box is not None else []
            for w in words:
                assigned_indices.add(w["index"])
            if words and i >= header_count:
                cell_lines = _cell_lines(words)
                if (len(cell_lines) >= 3
                        and sum(1 for line in cell_lines if geometry.is_numeric(line)) >= 3):
                    collapsed = True
            mask_contact = bool(gray is not None and box is not None
                                and _box_fill_fraction(gray, box) >= 0.5)
            cells.append(dict(
                column=j, rowspan=rowspan, colspan=colspan,
                raw="" if mask_contact else (_assemble(words) if box is not None else ""),
                gap_flag=_gap_flag(words) if words and not mask_contact else False,
                mask_contact=mask_contact,
                source_bbox=([round(v, 2) for v in _to_points(box, geometry_receipt, dimensions)]
                             if box is not None else None),
                word_indices=sorted(w["index"] for w in words),
            ))
        if i < header_count:
            # A printed header row is emitted as its own ``column_header`` cells (role
            # assigned by the adapter); WP3 then verifies or residuals it like any cell.
            for cell in cells:
                header_cells.append(dict(cell, row_index=i))
        else:
            rows.append(dict(row_index=len(rows), kind=_row_kind(cells), cells=cells))
    header_rows = [text_rows[i] for i in range(header_count)]
    columns = []
    for j in range(width):
        label = ""
        for hr in header_rows:
            if j < len(hr) and hr[j].strip():
                label = hr[j]
                break
        columns.append(label or f"c{j + 1}")
    return dict(
        route="native_lined", ruling="partial" if whitespace_rows else "lined",
        whitespace_rows=whitespace_rows,
        bbox=[round(v, 2) for v in _plumber_bbox(table.bbox, geometry_receipt,
                                                 dimensions, dy)],
        column_bands=[[round(_to_points([band[0], 0, band[1], 0], geometry_receipt, dimensions)[i], 2)
                       for i in (0, 2)] for band in column_bands],
        header_rows=[[_norm(t) for t in hr] for hr in header_rows],
        header_cells=header_cells,
        columns=columns,
        rows=rows,
        empty_columns=sorted(empty_columns),
        mask_boxes=masks.get("boxes", []) if masks else [],
        _assigned=assigned_indices,
        _empty_bands_plumber=empty_bands_plumber,
        _table_y_plumber=(float(table.bbox[1]), float(table.bbox[3])),
        _collapsed_rows=collapsed,
    )


def _words_in(box, ledger):
    """Ledger words whose centre falls inside ``box`` (raster space)."""
    found = []
    for word in ledger["words"]:
        x, y = _centre(word["box"])
        if _contains(box, x, y, tolerance=0.5):
            found.append(word)
    return found


# ------------------------------------------------------------------ borderless route

def _lines(words):
    ordered = sorted(words, key=lambda w: (w["pt_box"][1], w["pt_box"][0]))
    lines = []
    for word in ordered:
        placed = False
        for line in lines:
            overlap = max(0.0, min(word["pt_box"][3], line["box"][3])
                          - max(word["pt_box"][1], line["box"][1]))
            height = max(1e-6, word["pt_box"][3] - word["pt_box"][1])
            if overlap / height >= LINE_OVERLAP:
                line["words"].append(word)
                line["box"] = [min(line["box"][0], word["pt_box"][0]),
                               min(line["box"][1], word["pt_box"][1]),
                               max(line["box"][2], word["pt_box"][2]),
                               max(line["box"][3], word["pt_box"][3])]
                placed = True
                break
        if not placed:
            lines.append(dict(box=list(word["pt_box"]), words=[word]))
    for line in lines:
        line["words"].sort(key=lambda w: w["pt_box"][0])
    return lines


def _text_block(lines, seeds):
    """Maximal run of consecutive printed lines around a numeric anchor (review-4 P1-1).

    The printed table is the contiguous text block, not the first..last numeric-anchor
    line: a leading or trailing row whose number cells are blank, ``N/A``/``pending`` or
    redacted must not vanish. A block ends at a vertical gap wider than
    ``BLOCK_GAP_RATIO`` times the median line pitch.
    """
    if not lines:
        return None
    centres = [_centre(line["box"])[1] for line in lines]
    gaps = sorted(gap for gap in (b - a for a, b in zip(centres, centres[1:])) if gap > 0)
    pitch = gaps[len(gaps) // 2] if gaps else 1.0
    runs, start = [], 0
    for i, gap in enumerate(b - a for a, b in zip(centres, centres[1:])):
        if gap > BLOCK_GAP_RATIO * pitch:
            runs.append((start, i))
            start = i + 1
    runs.append((start, len(lines) - 1))
    best = max(runs, key=lambda run: (sum(1 for seed in seeds if run[0] <= seed <= run[1]),
                                      run[1] - run[0]))
    if not any(best[0] <= seed <= best[1] for seed in seeds):
        return None
    # The printed table can also end with a total row set off by a blank line (56ur
    # prints its eastern total 2.0 line pitches below the last row), so the block is
    # extended downward once more at the wider gap. The page footer is still excluded.
    start, end = best
    while end + 1 < len(lines) and centres[end + 1] - centres[end] <= BLOCK_GAP_RATIO_DOWN * pitch:
        end += 1
    return (start, end)


def _anchors(previous, word, space_advance, space_runs):
    """A word begins a cell only when the gap before it is a column gutter (review-4 P1-3).

    The threshold scales with the font: at least ``ANCHOR_SPACE_FACTOR`` measured word
    spaces, never the fixed 2.75 pt that a natural word space exceeds at 10 pt. A printed
    run of word spaces no wider than ``ANCHOR_SPACE_RUN`` advances is one text run, not a
    gutter, so ``Ward 1`` / ``Q1  2019`` cannot invent a column.
    """
    gap = word["pt_box"][0] - previous["pt_box"][2]
    if gap <= 0:
        return False
    em = max(1e-6, max(word["pt_box"][3] - word["pt_box"][1],
                       previous["pt_box"][3] - previous["pt_box"][1]))
    advance = space_advance or 0.28 * em
    if gap < max(ANCHOR_SPACE_FACTOR * advance, LANE_ANCHOR_GAP_PT):
        return False
    runs = [run for run in space_runs
            if run[0] < word["pt_box"][0] and run[1] > previous["pt_box"][2]
            and previous["pt_box"][1] <= (run[2] + run[3]) / 2.0 <= word["pt_box"][3]]
    return not (runs and len(runs) <= ANCHOR_SPACE_MAX
                and gap <= ANCHOR_SPACE_RUN * advance * len(runs))


def _edge_lanes(lines, numeric, space_advance=None, space_runs=()):
    """Cluster one edge of every cell-starting word into lanes.

    A numeric word anchors a lane at its *right* edge (right-aligned columns keep the
    right edge fixed while the left edge floats); a text word anchors at its *left*
    edge. A word only votes when it begins a cell (see ``_anchors``), so a recurring
    second word of a cell ("satellite", "PAVE") cannot invent a column.
    """
    buckets = {}
    for index, line in enumerate(lines):
        words = line["words"]
        for position, word in enumerate(words):
            if word["numeric"] != numeric:
                continue
            if position and not _anchors(words[position - 1], word, space_advance, space_runs):
                continue
            edge = word["pt_box"][2] if numeric else word["pt_box"][0]
            buckets.setdefault(round(edge / LANE_TOL_PT), []).append((edge, index, word["index"]))
    keys = sorted(buckets)
    groups = []
    for key in keys:
        if groups and key - groups[-1][-1] <= 1:
            groups[-1].append(key)
        else:
            groups.append([key])
    lanes = []
    for group in groups:
        entries = [item for key in group for item in buckets[key]]
        edges = sorted(edge for edge, _line, _word in entries)
        lanes.append(dict(
            kind="numeric" if numeric else "text",
            x=edges[len(edges) // 2],
            support=len({line for _edge, line, _word in entries}),
            word_indices=sorted({word for _edge, _line, word in entries})))
    return lanes


def _stable_lanes(lines, space_advance=None, space_runs=()):
    """Numeric-right and text-left lanes present on most printed lines, left to right."""
    needed = max(LANE_MIN_LINES, math.ceil(LANE_SUPPORT * len(lines)))
    lanes = [lane for lane in _edge_lanes(lines, True, space_advance, space_runs)
             + _edge_lanes(lines, False, space_advance, space_runs)
             if lane["support"] >= needed]
    lanes.sort(key=lambda lane: lane["x"])
    return lanes


def _widest_gap(lo, hi, intervals):
    """Centre of the widest x interval in [lo, hi] not covered by any word box."""
    spans = []
    for start, end in intervals:
        start, end = max(start, lo), min(end, hi)
        if end > start:
            spans.append((start, end))
    spans.sort()
    merged = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    gaps, cursor = [], lo
    for start, end in merged:
        if start - cursor > 0:
            gaps.append((cursor, start))
        cursor = max(cursor, end)
    if hi - cursor > 0:
        gaps.append((cursor, hi))
    if not gaps:
        return None
    start, end = max(gaps, key=lambda gap: gap[1] - gap[0])
    return (start + end) / 2.0


def _numeric_leading(text):
    """A token whose first glyph is a digit (numeric or a digit-leading word like ``2.2Km``)."""
    return geometry.is_numeric(text) or bool(text[:1].isdigit())


def _nearest_lane(word, lanes):
    """Index of the column lane a printed word is nearest to (its own x centre)."""
    cx, _cy = _centre(word["pt_box"])
    return min(range(len(lanes)), key=lambda k: abs(lanes[k]["x"] - cx))


def _header_members(line, lanes):
    """Assign a printed borderless header line's words to the column lanes it labels.

    Returns ``{lane_index: [words]}`` only when the line carries no numeric word and
    every lane receives a label; a page label, a data row or a header with a blank
    column does not pass. ``None`` means the line is not a printed header.
    """
    words = line["words"]
    if not words or any(word["numeric"] for word in words):
        return None
    members = {}
    for word in words:
        cx, _cy = _centre(word["pt_box"])
        nearest = min(range(len(lanes)), key=lambda k: abs(lanes[k]["x"] - cx))
        members.setdefault(nearest, []).append(word)
    return members if len(members) == len(lanes) else None


def _gap_groups(words, space):
    """Split one printed line's words into column groups at gaps >= 1.5 word spaces.

    A printed header labels every column, and the gap between two column labels is at
    least three times a word space on the pilot pages (4uyg 9.3-91.9 pt, xgww 5.4-169.5
    pt, icfv 15.0-73.7 pt) while a normal space inside one label is 1.9-2.5 pt. Grouping
    on the measured space keeps ``Area ha`` / ``Cal Yr`` as one label and separates the
    neighbouring columns.
    """
    if not words:
        return []
    groups, current = [], [words[0]]
    for left, right in zip(words, words[1:]):
        if right["pt_box"][0] - left["pt_box"][2] >= 1.5 * space:
            groups.append(current)
            current = [right]
        else:
            current.append(right)
    groups.append(current)
    return groups


def _visual_lines(pdf, page, readers=None):
    """Poppler word lines of one page in the extractor's point frame (no pdfplumber).

    ``_inherited_header`` scans many pages, so it must not pay the pdfplumber/table
    cost of ``analyse_page``. The word boxes are shifted into the same MediaBox-x,
    visual-y frame ``_to_points`` gives every other helper (``cropbox[0]`` added back).
    Returns ``(lines, geometry_receipt)`` or ``None`` for an unsupported page.
    """
    import pypdf
    reader = readers.get(str(pdf)) if readers is not None else None
    if reader is None:
        reader = pypdf.PdfReader(str(pdf))
        if readers is not None:
            readers[str(pdf)] = reader
    if not 1 <= page <= len(reader.pages):
        return None
    receipt = geometry.page_geometry(reader.pages[page - 1])
    if not receipt["supported"]:
        return None
    try:
        poppler = geometry.visual_words(pdf, page)
    except ValueError:
        return None
    dx = float(receipt["cropbox"][0])
    words = []
    for index, word in enumerate(poppler["words"]):
        box = [word["box"][0] + dx, word["box"][1], word["box"][2] + dx, word["box"][3]]
        words.append(dict(text=word["text"], numeric=geometry.is_numeric(word["text"]),
                          pt_box=box, index=index))
    return [line for line in _lines(words) if line["words"]], receipt


def _printed_header_line(lines):
    """The page's printed header line: the all-text line with the most column groups.

    Boilerplate, a page label, a footer and a wrapped address line are all rejected:
    they carry numeric words or a single column group (or few). The returned groups are
    in reading order and each holds one printed column label.
    """
    best = None
    for line in lines:
        if any(word["numeric"] for word in line["words"]):
            continue
        if len(line["words"]) < 2:
            continue
        heights = [word["pt_box"][3] - word["pt_box"][1] for word in line["words"]]
        space = _median(heights) * 0.28 if heights else 0.0
        groups = _gap_groups(line["words"], space)
        if len(groups) < 2:
            continue
        if best is None or len(groups) > best[0]:
            best = (len(groups), line, groups)
    return (best[1], best[2]) if best else (None, None)


def _groups_to_columns(groups, bands):
    """Map printed header groups to columns by x; strictly increasing, or ``None``.

    A group is placed in the band that contains its centre; when it sits in the
    whitespace before its column (a left-aligned label over a right-aligned numeric
    lane) the nearest band is used. Two labels that land on one column, or a label
    order that disagrees with the columns, mean the line is not this table's header:
    ``None``, never a shift onto the next column (review-final P1-C, H4).
    """
    columns, previous = [], -1
    for group in groups:
        x0 = min(word["pt_box"][0] for word in group)
        x1 = max(word["pt_box"][2] for word in group)
        centre = (x0 + x1) / 2
        index = None
        for j, (lo, hi) in enumerate(bands):
            if lo - 0.5 <= centre <= hi + 0.5:
                index = j
                break
        if index is None:
            index = min(range(len(bands)),
                        key=lambda k: min(abs(bands[k][0] - centre), abs(bands[k][1] - centre)))
        if index <= previous:
            return None
        columns.append(index)
        previous = index
    return columns


HEADER_LINE_GAP = 3.5      # a header's second printed line starts within this many line
                           # heights of the line above it (icfv p.4/p.133: 2.7)


BOLD_FONT = re.compile(r"bold|black|heavy|semibold|demibold", re.IGNORECASE)


def _line_weights(pdf, page, receipt, cache=None):
    """``line -> True/False/None``: every glyph of the line in a bold face / not / unknown.

    Font names come from pdfplumber; a glyph belongs to a Poppler word when its centre
    falls in the word box (both in the visual CropBox frame). Rotated pages give ``None``.
    """
    key = ("weights", str(pdf), int(page))
    glyphs = cache.get(key) if cache is not None else None
    if glyphs is None:
        glyphs = []
        if int(receipt.get("rotation") or 0) == 0:
            import pdfplumber
            with pdfplumber.open(str(pdf)) as handle:
                plumber = handle.pages[int(page) - 1]
                cx, cy = float(plumber.cropbox[0]), float(plumber.cropbox[1])
                for c in plumber.chars:
                    if (c.get("text") or "").strip():
                        glyphs.append(((c["x0"] + c["x1"]) / 2 - cx, (c["top"] + c["bottom"]) / 2 - cy,
                                       bool(BOLD_FONT.search((c.get("fontname") or "").split("+")[-1]))))
        if cache is not None:
            cache[key] = glyphs
    dx = float(receipt["cropbox"][0])

    def weight(line):
        found = [bold for x, y, bold in glyphs
                 if any(w["pt_box"][0] - dx <= x <= w["pt_box"][2] - dx and w["pt_box"][1] <= y <= w["pt_box"][3]
                        for w in line["words"])]
        return all(found) if found else None
    return weight


def _header_continuations(lines, line, columns, bands, weight=None):
    """Printed lines under a header line that continue its labels: ``[(line, groups, columns)]``.

    A report header can print a second line under its labels: units and notes such as
    "(yyyy-mm-dd hh mm ss)", "(* Invalid GPS Fix)", "(km/h)" on icfv p.4/p.133. The header
    is set in a bold face and its body rows are not, and that printed weight is what tells
    a second header line from a body row's wrapped first line ("Keltic Drive Sydney Nova"
    prints above its row's numbers). A line continues the header when the header line and
    it are bold, the table's first numbered line below is not, it starts within
    ``HEADER_LINE_GAP`` line heights of the header line above it, prints no number, and
    every one of its label groups sits over a column that already has a printed label
    (strictly in column order). The first line that fails ends the header.
    """
    ordered = sorted(lines, key=lambda item: item["box"][1])
    below = [item for item in ordered if item["box"][1] > line["box"][3]]
    body = next((item for item in below if any(word["numeric"] for word in item["words"])), None)
    if weight is None or body is None or weight(line) is not True or weight(body) is not False:
        return []
    out, previous, labelled = [], line, set(columns)
    for candidate in below:
        if candidate["box"][1] <= previous["box"][3]:
            continue
        height = max(word["pt_box"][3] - word["pt_box"][1] for word in previous["words"])
        if candidate["box"][1] - previous["box"][3] > HEADER_LINE_GAP * height:
            break
        if any(word["numeric"] for word in candidate["words"]) or weight(candidate) is not True:
            break
        heights = [word["pt_box"][3] - word["pt_box"][1] for word in candidate["words"]]
        groups = _gap_groups(candidate["words"], _median(heights) * 0.28)
        mapped = _groups_to_columns(groups, bands)
        if mapped is None or not set(mapped) <= labelled:
            break
        out.append((candidate, groups, mapped))
        previous = candidate
    return out


def _header_cells_from_groups(groups, columns, bands, line, continuations=()):
    """One printed header group per column -> a WP2 ``header_cells`` entry.

    The cell box is the column band by the printed line's full height, not the tight word
    box: WP3's crop witness needs the glyph margin the ruled/header grid gives ordinary
    cells (a word-tight box is clipped by the crop inset and the OCR garbles). A label that
    continues on the header's next printed lines (``continuations``) is one cell whose text
    is every printed line of it, top to bottom; every cell then spans the whole header band.
    """
    y0 = min(word["pt_box"][1] for word in line["words"])
    y1 = max(word["pt_box"][3] for word in line["words"])
    pad = max(1.0, 0.35 * (y1 - y0))    # keep the glyphs off the crop border so WP3's
    words = {column: list(group) for group, column in zip(groups, columns)}
    for extra, extra_groups, extra_columns in continuations:
        y1 = max(y1, max(word["pt_box"][3] for word in extra["words"]))
        for group, column in zip(extra_groups, extra_columns):
            words[column].extend(group)
    cells = []                          # border-ink drop does not erase them
    for column in columns:
        group = words[column]
        x0 = min(word["pt_box"][0] for word in group) - pad
        x1 = max(word["pt_box"][2] for word in group) + pad
        cells.append(dict(
            column=column, row_index=0, raw=_assemble(group), gap_flag=_gap_flag(group),
            mask_contact=False, word_indices=[],
            source_bbox=[round(x0, 2), round(y0 - pad, 2), round(x1, 2), round(y1 + pad, 2)]))
    return cells


def _normal_columns(bands, receipt):
    """Point-frame bands (MediaBox x) -> page-normalised extents (WP0 ``source_bbox`` frame)."""
    width = float(receipt["visual"][0])
    dx = float(receipt["cropbox"][0])
    return [[(lo - dx) / width, (hi - dx) / width] for lo, hi in bands]


def _inherited_header(pdf, page, bands, cache=None, data_receipt=None):
    """Find the printed header of a continuation table on an earlier page of the asset.

    Scans backwards from ``page - 1``. Every page passed on the way must be a headerless
    body page of the same columns that runs to its foot; the first page whose all-text
    line maps onto the columns is the candidate header page, and it is accepted only when
    :func:`foipop_table_header_continuity.check` agrees it prints this table (labels over
    their columns, the same column edges under the header, the table running on, nothing
    else in between). Otherwise nothing is inherited and the columns stay "Column N".
    The text and its ``source_bbox`` are read from the page where they are printed --
    nothing is invented -- and a column whose label is not printed stays unlabelled.
    Returns ``(header_page, header_cells, header_bbox, geometry_receipt)`` or ``None``.
    """
    cache = cache if cache is not None else {}
    words = cache.setdefault("continuity", {})
    readers = cache.setdefault("readers", {})
    if data_receipt is None:
        found = _visual_lines(pdf, page, readers)
        if found is None:
            return None
        data_receipt = found[1]
    columns = _normal_columns(bands, data_receipt)
    frame, cuts = continuity.data_frame(pdf, page, columns, words)
    if frame is None:
        return None
    for candidate in range(page - 1, 0, -1):
        found = cache.get((str(pdf), candidate))
        if found is None:
            found = _visual_lines(pdf, candidate, readers)
            cache[(str(pdf), candidate)] = found
        if found is None:
            return None
        lines, receipt = found
        line, groups = _printed_header_line(lines)
        mapped = _groups_to_columns(groups, bands) if groups is not None else None
        if mapped is None or len(set(mapped)) < max(2, len(bands) - 2):
            # Not a header page: it has to continue the table, or the search stops here.
            page_words = continuity.page_words(pdf, candidate, words)
            if page_words is None or not continuity.continues(page_words, frame, cuts,
                                                              len(bands))[0]:
                return None
            continue
        cells = _header_cells_from_groups(
            groups, mapped, bands, line,
            _header_continuations(lines, line, mapped, bands,
                                  _line_weights(pdf, candidate, receipt, cache)))
        width, dx = float(receipt["visual"][0]), float(receipt["cropbox"][0])
        height = float(receipt["visual"][1])
        labels = [(c["column"], [(c["source_bbox"][0] - dx) / width, c["source_bbox"][1] / height,
                                 (c["source_bbox"][2] - dx) / width, c["source_bbox"][3] / height])
                  for c in cells]
        ok, _reason = continuity.check(pdf, candidate, labels, page, columns, words)
        if not ok:
            return None
        bbox = [min(c["source_bbox"][0] for c in cells),
                min(c["source_bbox"][1] for c in cells),
                max(c["source_bbox"][2] for c in cells),
                max(c["source_bbox"][3] for c in cells)]
        return candidate, cells, bbox, receipt
    return None


def _band_members(words, bands, tol=0.5):
    """Assign words to their one column band by word centre; ``None`` when ambiguous."""
    members = {}
    for word in words:
        cx, _cy = _centre(word["pt_box"])
        hits = [j for j, (lo, hi) in enumerate(bands) if lo - tol <= cx <= hi + tol]
        if len(hits) != 1:
            return None
        members.setdefault(hits[0], []).append(word)
    return members


def _numeric_bands_masked(masks, bands, numeric, line, geometry_receipt, dimensions):
    """True when every numeric column of a printed line is covered by a mask box.

    A body line whose number cells print nothing is either a wrapped text line (reject)
    or a redacted row (keep). A mask over the line's number columns means the row is
    printed but concealed, so it stays a row.
    """
    if not masks:
        return False
    for j, band in enumerate(bands):
        if not numeric[j]:
            continue
        box = _to_raster([band[0], line["box"][1], band[1], line["box"][3]],
                         geometry_receipt, dimensions)
        if any(not (m[2] <= box[0] or box[2] <= m[0] or m[3] <= box[1] or box[3] <= m[1])
               for m in masks):
            return True
    return False


def _borderless_table(ledger, geometry_receipt, dimensions, masks=None, space_advance=None,
                      space_runs=()):
    """Candidate from a numeric-lane column model; refuses anything not separable.

    Whitespace gutters alone cannot separate a right-aligned numeric column whose left
    edge floats (``4uyg``, ``xgww``) or a text column whose right edge floats (``56ur``),
    and a 4 pt gutter floor drops the 3.0-3.9 pt gutters those tables do have. The lane
    model instead clusters stable *edges*: right edges of cell-starting numeric words
    and left edges of cell-starting text words. A lane stable over most lines is a
    column; between adjacent lanes the boundary is the widest printed whitespace, so
    the frame follows the page, not a fixed gutter width. It still fails closed: a
    band must contain exactly one lane, and a tight boundary where both sides are
    numeric-leading tokens is a merge hazard (``90297102 2002``), never a table.
    """
    if ledger["status"] != "checked":
        return None, "unsupported_geometry"
    words = list(ledger["words"])
    lines = [line for line in _lines(words) if line["words"]]
    if len(lines) < MIN_BORDERLESS_LINES:
        return None, "topology_unsupported"

    lanes = _stable_lanes(lines, space_advance, space_runs)
    if len(lanes) < 2:
        return None, "topology_unsupported"

    # Body: the first..last printed line that carries a word anchored to a *numeric*
    # lane. A page label or column header can share a text lane with body text, so a
    # text anchor alone does not open the table; leading/trailing context is excluded.
    # Printed table scope: the contiguous text block containing the numeric anchors.
    # A leading/trailing body row whose number cells are blank or redacted is part of
    # the block and must become a row, not fall outside it (review-4 P1-1).
    numeric_anchors = {index for lane in lanes if lane["kind"] == "numeric"
                       for index in lane["word_indices"]}
    if not numeric_anchors:
        return None, "topology_unsupported"
    anchor_lines = [i for i, line in enumerate(lines)
                    if any(word["index"] in numeric_anchors for word in line["words"])]
    block = _text_block(lines, anchor_lines)
    if block is None:
        return None, "topology_unsupported"
    block_start, block_end = block
    # Printed header lines open the block (review-4 P1-6). They may sit at the block's
    # first line, or one blank printed line above it, so the scan starts at the block
    # start and falls back to the line just above it. Every other line in the block is a
    # body row, including one whose number cells are blank or redacted (review-4 P1-1).
    header_lines = []
    i = block_start
    while i >= 0 and _header_members(lines[i], lanes) is not None:
        header_lines.append(i)
        i -= 1
    if header_lines:
        body_start = block_start + len(header_lines)
    else:
        i = block_start - 1
        while i >= 0 and _header_members(lines[i], lanes) is not None:
            header_lines.append(i)
            i -= 1
        body_start = block_start
    header_lines.reverse()
    body = list(range(body_start, block_end + 1))
    if len(body) < MIN_BORDERLESS_LINES:
        return None, "topology_unsupported"

    intervals = [(word["pt_box"][0], word["pt_box"][2])
                 for i in body for word in lines[i]["words"]]
    bounds = []
    for lane_index, (left_lane, right_lane) in enumerate(zip(lanes, lanes[1:])):
        # A printed header label narrows the gap the boundary may sit in: a label that
        # belongs to the right column must stay wholly right of the boundary (56ur
        # prints "Amount" over the Description/Amount gutter, so the boundary sits
        # left of it), and one that belongs to the left column wholly left.
        left_words = [word for i in header_lines for word in lines[i]["words"]
                      if _nearest_lane(word, lanes) == lane_index]
        right_words = [word for i in header_lines for word in lines[i]["words"]
                       if _nearest_lane(word, lanes) == lane_index + 1]
        lo = max([left_lane["x"]] + [word["pt_box"][2] for word in left_words])
        hi = min([right_lane["x"]] + [word["pt_box"][0] for word in right_words])
        boundary = _widest_gap(lo, hi, intervals)
        if boundary is None:
            return None, "topology_unsupported"
        bounds.append(boundary)
    left = min((word["pt_box"][0] for i in body for word in lines[i]["words"]
                if _centre(word["pt_box"])[0] < bounds[0]), default=lanes[0]["x"])
    right = max((word["pt_box"][2] for i in body for word in lines[i]["words"]
                 if _centre(word["pt_box"])[0] > bounds[-1]), default=lanes[-1]["x"])
    band_edges = [left] + bounds + [right]
    bands = [[band_edges[i], band_edges[i + 1]] for i in range(len(band_edges) - 1)]

    assigned = set()
    line_bands = []
    for i in body:
        members = {}
        for word in lines[i]["words"]:
            cx, _cy = _centre(word["pt_box"])
            hits = [j for j, band in enumerate(bands) if band[0] - 0.5 <= cx <= band[1] + 0.5]
            if len(hits) != 1:
                return None, "topology_unsupported"
            members.setdefault(hits[0], []).append(word)
            assigned.add(word["index"])
        line_bands.append(members)

    # Column purity (fail closed): a band is one column only when it contains its own
    # lane and no other stable lane. A merged or split frame has two lanes in one band.
    for j, band in enumerate(bands):
        inside = [k for k, lane in enumerate(lanes)
                  if band[0] - 0.5 <= lane["x"] <= band[1] + 0.5]
        if inside != [j]:
            return None, "topology_unsupported"

    em = _median([word["pt_box"][3] - word["pt_box"][1]
                  for i in body for word in lines[i]["words"]])
    for i, members in zip(body, line_bands):
        for j, words_in_band in members.items():
            # A split number is only a value hazard inside a *numeric* column; a text
            # column that prints "RTE 316 02" is a road description, not a merged number.
            if lanes[j]["kind"] == "numeric" and _merge_hazard(words_in_band):
                return None, "numeric_merge_hazard"
        # Across a boundary, two numeric-leading tokens closer than the hazard gap are
        # one ambiguous token pair (pnr3 ``90297102 2002``; 4swf longitudes against
        # digit-leading descriptions), even though the lane model separated them.
        for j in range(len(bands) - 1):
            left_words, right_words = members.get(j), members.get(j + 1)
            if not left_words or not right_words:
                continue
            last = max(left_words, key=lambda w: w["pt_box"][2])
            first = min(right_words, key=lambda w: w["pt_box"][0])
            gap = first["pt_box"][0] - last["pt_box"][2]
            if gap < MERGE_HAZARD_EM * em and \
                    _numeric_leading(last["text"]) and _numeric_leading(first["text"]):
                return None, "numeric_merge_hazard"

    occupancy = [[0] * len(bands) for _ in body]
    for n, members in enumerate(line_bands):
        for j, words_in_band in members.items():
            occupancy[n][j] += len(words_in_band)
    empty_columns = [j for j in range(len(bands)) if not any(row[j] for row in occupancy)]
    if empty_columns:
        return None, "topology_unsupported"

    # A wrapped cell (review-4 P1-2): a printed line that carries no word on any numeric
    # column, starts on the previous line's text lane, and follows a line that does carry
    # a number is that number's text continuing, not a new row. Joining it would need a
    # taller cell box than the row grid allows, so the part refuses; a redacted row (its
    # number columns covered by masks) is printed data and stays a row.
    numeric_column = [lane["kind"] == "numeric" for lane in lanes]
    for n in range(1, len(body)):
        line, members = lines[body[n]], line_bands[n]
        if any(numeric_column[j] for j in members):
            continue
        if not any(word["numeric"] for j, words_in_band in line_bands[n - 1].items()
                   if numeric_column[j] for word in words_in_band):
            continue
        left = min(word["pt_box"][0] for word in line["words"])
        previous_left = min(word["pt_box"][0] for word in lines[body[n - 1]]["words"])
        em = max(word["pt_box"][3] - word["pt_box"][1] for word in line["words"])
        if abs(left - previous_left) > 0.5 * em:
            continue
        if _numeric_bands_masked(masks, bands, numeric_column, line,
                                 geometry_receipt, dimensions):
            continue
        return None, "row_merge_suspected"

    rows = []
    for i, members in zip(body, line_bands):
        line = lines[i]
        cells = []
        for j, band in enumerate(bands):
            words_in_band = members.get(j, [])
            cells.append(dict(
                column=j,
                raw=_assemble(words_in_band),
                gap_flag=_gap_flag(words_in_band) if words_in_band else False,
                source_bbox=[round(band[0], 2), round(line["box"][1], 2),
                             round(band[1], 2), round(line["box"][3], 2)],
                word_indices=sorted(w["index"] for w in words_in_band),
            ))
        rows.append(dict(row_index=len(rows), kind=_row_kind(cells), cells=cells))
    # Printed header lines above the first body row are emitted as ``column_header``
    # cells (review-4 P1-6): 56ur prints Description / Amount / District and the
    # published dataset must carry that meaning, not a bare c1..cN grid.
    header_rows, header_cells = [], []
    for ordinal, i in enumerate(header_lines):
        members = _band_members(lines[i]["words"], bands)
        if members is None:
            return None, "topology_unsupported"
        row = []
        for j, band in enumerate(bands):
            words_in_band = members.get(j, [])
            for word in words_in_band:
                assigned.add(word["index"])
            row.append(_norm(" ".join(word["text"] for word in words_in_band)))
            header_cells.append(dict(
                column=j, row_index=ordinal,
                raw=_assemble(words_in_band),
                gap_flag=_gap_flag(words_in_band) if words_in_band else False,
                mask_contact=False,
                source_bbox=[round(band[0], 2), round(lines[i]["box"][1], 2),
                             round(band[1], 2), round(lines[i]["box"][3], 2)],
                word_indices=sorted(word["index"] for word in words_in_band),
            ))
        header_rows.append(row)
    top = min([lines[i]["box"][1] for i in body + header_lines])
    columns = []
    for j in range(len(bands)):
        label = ""
        for header_row in header_rows:
            if j < len(header_row) and header_row[j].strip():
                label = header_row[j]
                break
        columns.append(label or f"c{j + 1}")
    return dict(
        route="native_borderless", ruling="borderless",
        bbox=[round(left, 2), round(top, 2), round(right, 2),
              round(max(lines[i]["box"][3] for i in body), 2)],
        column_bands=[[round(band[0], 2), round(band[1], 2)] for band in bands],
        header_rows=header_rows, header_cells=header_cells,
        columns=columns, rows=rows,
        empty_columns=[], mask_boxes=[], _assigned=assigned,
    ), None


# ------------------------------------------------------------------ page analysis

def analyse_page(pdf, number, *, asset_id=None, raster_dir=None, budget=None,
                 render=True, mask_union=None, prior_headers=None):
    """One page -> candidate tables, refusals and the word coverage ledger."""
    import pdfplumber
    import pypdf
    pdf = Path(pdf)
    reader = pypdf.PdfReader(str(pdf))
    if not 1 <= number <= len(reader.pages):
        raise ValueError("native_extract_page_count")
    geometry_receipt = geometry.page_geometry(reader.pages[number - 1])
    result = dict(schema=SCHEMA, page_number=int(number), asset_id=asset_id,
                  pdf_sha256=geometry.sha256_file(pdf), geometry=geometry_receipt,
                  raster=None, mask_sha256=None, classification=None,
                  tables=[], refusals=[], ledger=None)
    if not geometry_receipt["supported"]:
        result["refusals"].append(dict(reason=result["geometry"].get("reason")
                                       or "unsupported_geometry"))
        result["ledger"] = dict(words=0, assigned=0, contextual=0, unassigned=0)
        return result

    signals = geometry.detect_page(pdf, number)
    result["classification"] = signals["classification"]

    with pdfplumber.open(str(pdf)) as handle:
        page = handle.pages[number - 1]
        tables = [t for t in page.find_tables()
                  if len(t.rows) >= 3 and len(t.columns) >= 2]

    dimensions = [int(geometry_receipt["visual"][0]), int(geometry_receipt["visual"][1])]
    raster, masks = None, None
    # Render when asked, or when a lined page carries vector mask fills whose cells
    # must be screened for concealed/hidden text (v7pf-vfv8:9, h8gj-5gyr:76).
    if render or (tables and signals["mask_fills"] > 0):
        raster = render_page(pdf, number, raster_dir, budget)
    if raster is not None:
        dimensions = list(raster["dimensions"])
        result["raster"] = dict(sha256=raster["sha256"], dimensions=dimensions)
        result["_raster_path"] = str(raster["path"])
        masks = mask_union or _mask_union(pdf, number, geometry_receipt, dimensions,
                                          raster["path"], budget)
        result["mask_sha256"] = masks["sha256"]

    ledger = _raster_and_points(pdf, number, dimensions)
    if ledger["status"] != "checked":
        result["refusals"].append(dict(reason=ledger.get("reason") or "unsupported_geometry"))
        result["ledger"] = dict(words=0, assigned=0, contextual=0, unassigned=0)
        return result
    _enrich(ledger, geometry_receipt, dimensions)
    dy = _y_offset(ledger, page)
    # Measured word space for the lane anchor rule (review-4 P1-3): pdfplumber space
    # glyph widths and boxes, shifted into the extractor's point frame.
    space_runs = [[float(c["x0"]), float(c["x1"]), float(c["top"]) + dy, float(c["bottom"]) + dy]
                  for c in page.chars
                  if c.get("text") == " " and float(c["x1"]) > float(c["x0"])]
    space_advance = _median([run[1] - run[0] for run in space_runs])
    gray = _load_gray(result.get("_raster_path"))

    # A page whose only structure is a masked grid or a masked form is not a
    # publishable candidate (j8yg-358r:10 form, dy6f-szv5:6 prose grid,
    # nxvg-wmtu:10 masked calendar). Legitimate masked data tables carry enough
    # numeric lanes/words to stay (v7pf-vfv8:9, h8gj-5gyr:76).
    if signals["mask_fills"] >= 8:
        result["refusals"].append(dict(reason="mask_contact",
                                       detail=f"{signals['mask_fills']} sized achromatic mask fills"))
        result["ledger"] = _coverage(ledger, [], None, geometry_receipt, dimensions)
        return result
    if signals["classification"] == "masked_table" and signals["numeric_words"] < 30:
        result["refusals"].append(dict(reason="not_a_table",
                                       detail="masked grid without numeric lanes/words"))
        result["ledger"] = _coverage(ledger, [], None, geometry_receipt, dimensions)
        return result

    if tables:
        def ensure_raster():
            nonlocal raster, masks, dimensions
            if result["raster"] is not None:
                return
            raster = render_page(pdf, number, raster_dir, budget)
            dimensions = list(raster["dimensions"])
            result["raster"] = dict(sha256=raster["sha256"], dimensions=dimensions)
            result["_raster_path"] = str(raster["path"])
            masks = mask_union or _mask_union(pdf, number, geometry_receipt, dimensions,
                                              raster["path"], budget)
            result["mask_sha256"] = masks["sha256"]

        # One candidate per ruled table, each anchored ``native-table:<page>:<idx>``. If
        # any table on the page cannot be represented, the page is refused as a whole:
        # a declared page refusal covers every table, so nothing is silently dropped
        # (review-3 P1-3); a page whose tables all extract yields one dataset each.
        candidates, refused = [], []
        for table_index, table in enumerate(tables):
            candidate = _lined_table(pdf, page, table, ledger, geometry_receipt,
                                     dimensions, masks, dy, gray, prior_headers=prior_headers)
            candidate["table_index"] = table_index
            if candidate.get("_collapsed_rows"):
                # Every body cell stacks several printed values (a crosstab whose rows
                # the lattice merged); the row model cannot represent it, so fail closed.
                refused.append(dict(
                    reason="topology_unsupported",
                    detail=f"table {table_index}: lattice rows merge multiple printed values per cell"))
                continue
            if candidate["empty_columns"]:
                # A rule-bounded column with no visible word anywhere is either an unused
                # field or a concealed one. Only a non-white fill (a solid cover over the
                # whole band) makes it concealed: fail closed (ads9-e9qy:239 column A).
                ensure_raster()
                covered = False
                y0p, y1p = candidate["_table_y_plumber"]
                for x0p, x1p in candidate["_empty_bands_plumber"]:
                    band = _to_raster([x0p, y0p, x1p, y1p], geometry_receipt, dimensions, dy)
                    if _band_filled(result["_raster_path"], band):
                        covered = True
                        break
                if covered:
                    refused.append(dict(
                        reason="mask_contact",
                        detail=f"table {table_index}: rule-bounded column(s) {candidate['empty_columns']} carry no visible word and a non-white fill"))
                    continue
            candidates.append(candidate)
        if refused:
            result["refusals"].extend(refused)
            result["ledger"] = _coverage(ledger, [], None, geometry_receipt, dimensions)
            return result
        result["tables"] = candidates
    else:
        candidate, reason = _borderless_table(ledger, geometry_receipt, dimensions,
                                              masks=masks.get("boxes", []) if masks else [],
                                              space_advance=space_advance,
                                              space_runs=space_runs)
        if candidate is None:
            result["refusals"].append(dict(reason=reason))
            result["ledger"] = _coverage(ledger, [], None, geometry_receipt, dimensions)
            return result
        result["tables"].append(candidate)

    assigned = set()
    for table in result["tables"]:
        assigned |= table["_assigned"]
    result["ledger"] = _coverage(ledger, assigned, result["tables"][0]["bbox"],
                                 geometry_receipt, dimensions)
    return result


def _coverage(ledger, assigned, table_bbox, geometry_receipt, dimensions):
    """Every page word is assigned, contextual or unassigned."""
    total = len(ledger["words"])
    contextual, unassigned = 0, 0
    sample = []
    for word in ledger["words"]:
        if word["index"] in assigned:
            continue
        box = _to_points(word["box"], geometry_receipt, dimensions)
        if table_bbox and _contains(table_bbox, *_centre(box), tolerance=1.0):
            contextual += 1
        else:
            unassigned += 1
            if len(sample) < 8:
                sample.append(word["text"])
    return dict(words=total, assigned=len(assigned), contextual=contextual,
                unassigned=unassigned, unassigned_sample=sample)


# ------------------------------------------------------------------ linking

def _signature(table, page_width):
    bands = table["column_bands"]
    width = page_width or 1.0
    return tuple((round(band[0] / width, 3), round(band[1] / width, 3)) for band in bands)


def _compatible(previous_table, previous_page, current_table, current_page, page_widths,
                asset_id):
    """Plan §2 continuation rule: same asset, next page, identical column geometry.

    Tables are matched per ``table_index``; a page with several tables continues each
    one independently (review-3 P1-3).
    """
    if current_page != previous_page + 1:
        return False
    if previous_table["route"] != current_table["route"]:
        return False
    if len(previous_table["column_bands"]) != len(current_table["column_bands"]):
        return False
    sig_a = _signature(previous_table, page_widths.get((asset_id, previous_page)))
    sig_b = _signature(current_table, page_widths.get((asset_id, current_page)))
    if len(sig_a) != len(sig_b):
        return False
    for (a0, a1), (b0, b1) in zip(sig_a, sig_b):
        if abs(a0 - b0) > SIGNATURE_TOLERANCE or abs(a1 - b1) > SIGNATURE_TOLERANCE:
            return False
    # Compatible header: repeated, or the continuation page prints none.
    if not current_table["header_rows"]:
        return True
    return [_norm(" ".join(r)) for r in current_table["header_rows"]] == \
        [_norm(" ".join(r)) for r in previous_table["header_rows"]]


def _attach_inherited_header(dataset, pages, page_index, pdf_dir, cache):
    """Give a headerless continuation dataset the printed header of its table.

    The header is printed on an earlier physical page of the same asset (4uyg:228 on
    p.4, icfv:9 on p.4, icfv:235 on p.133, xgww:6 on p.3). It is emitted as a header
    ``part`` on the page where it is printed so WP0 can bind each header cell to that
    page's ``source_bbox``; the dataset's data parts are untouched. A column whose
    label is not printed gets a blank header cell, so the column name stays positional.
    """
    parts = dataset.get("parts") or []
    if not parts or any(part.get("header_cells") for part in parts):
        return
    first = parts[0]
    if int(first["page_number"]) <= 1:
        return
    pdf = Path(pdf_dir) / f"{dataset['asset_id']}.pdf"
    if not pdf.exists():
        return
    # A lined part's ``column_bands`` are in the pre-fix frame (lanefix-report open
    # question 5), so re-measure the continuation page without the raster scale. A
    # borderless part's bands are already in the point frame the header words use.
    bands = first.get("column_bands")
    if dataset.get("route") != "native_borderless" or not bands or len(bands) < 2:
        probe = analyse_page(pdf, int(first["page_number"]), asset_id=dataset["asset_id"],
                             raster_dir=None, render=False)
        bands = probe["tables"][0]["column_bands"] if probe.get("tables") else None
    if not bands or len(bands) < 2:
        return
    data_page = page_index.get((dataset["asset_id"], int(first["page_number"])))
    found = _inherited_header(pdf, int(first["page_number"]), bands, cache,
                              data_receipt=(data_page or {}).get("geometry"))
    if found is None:
        return
    header_page, header_cells, bbox, receipt = found
    if any(cell.get("source_bbox") is None for cell in header_cells):
        return
    present = {cell["column"] for cell in header_cells}
    for column in range(len(bands)):
        if column not in present:      # no label printed for this column: stays blank
            header_cells.append(dict(column=column, row_index=0, raw="", gap_flag=False,
                                     mask_contact=False, word_indices=[], source_bbox=None))
    header_cells.sort(key=lambda cell: cell["column"])
    header_part = dict(
        part_index=0, asset_id=dataset["asset_id"], page_number=int(header_page),
        pdf_sha256=first["pdf_sha256"], table_index=first.get("table_index", 0),
        route=dataset["route"], ruling=first.get("ruling", "borderless"),
        bbox=[round(v, 2) for v in bbox], column_bands=[[round(v, 2) for v in band] for band in bands],
        columns=[cell["raw"] or f"c{cell['column'] + 1}" for cell in header_cells],
        header_rows=[[cell["raw"] for cell in header_cells]],
        header_cells=header_cells, rows=[], raster=None, mask_sha256=None,
        coverage=dict(cells=0, text_cells=0, gap_flag_cells=0))
    dataset["parts"] = [header_part] + parts
    for index, part in enumerate(dataset["parts"]):
        part["part_index"] = index
    key = (dataset["asset_id"], int(header_page))
    if key not in page_index:
        page_index[key] = dict(
            schema=SCHEMA, page_number=int(header_page), asset_id=dataset["asset_id"],
            pdf_sha256=first["pdf_sha256"], geometry=receipt, raster=None,
            mask_sha256=None, classification=None, tables=[], refusals=[],
            ledger=dict(words=0, assigned=0, contextual=0, unassigned=0))
        pages.append(page_index[key])


def link_datasets(pages, page_widths=None):
    """Group page candidates into datasets with ordered parts (never cross-asset).

    Each table on a page keeps its own dataset keyed by ``(asset, table_index)``, so a
    second table becomes a second dataset instead of being dropped (review-3 P1-3).
    """
    page_widths = page_widths or {}
    datasets = []
    previous = {}          # (asset_id, table_index) -> (dataset_index, page_number, table)
    for page in pages:
        for table in page["tables"]:
            index = table.get("table_index", 0)
            key = (page["asset_id"], index)
            linked = False
            prior = previous.get(key)
            if prior is not None:
                dataset_index, previous_page, previous_table = prior
                if _compatible(previous_table, previous_page, table, page["page_number"],
                               page_widths, page["asset_id"]):
                    datasets[dataset_index]["parts"].append(
                        _part(page, table, len(datasets[dataset_index]["parts"])))
                    linked = True
            if not linked:
                datasets.append(dict(
                    dataset_id=dataset_id(page["asset_id"], page["page_number"], index),
                    anchor=anchor(page["page_number"], index),
                    asset_id=page["asset_id"], route=table["route"],
                    parts=[_part(page, table, 0)],
                ))
                dataset_index = len(datasets) - 1
            previous[key] = (dataset_index, page["page_number"], table)
    for n, dataset in enumerate(datasets):
        dataset["dataset_index"] = n
    return datasets


def _part(page, table, index):
    return dict(
        part_index=index, asset_id=page["asset_id"], page_number=page["page_number"],
        pdf_sha256=page["pdf_sha256"], table_index=table.get("table_index", 0),
        route=table["route"], ruling=table["ruling"], bbox=table["bbox"],
        column_bands=table["column_bands"], columns=table["columns"],
        header_rows=table["header_rows"], header_cells=table.get("header_cells", []),
        rows=table["rows"],
        raster=page["raster"], mask_sha256=page["mask_sha256"],
        coverage=dict(cells=sum(len(r["cells"]) for r in table["rows"]),
                      text_cells=sum(1 for r in table["rows"] for c in r["cells"] if c["raw"]),
                      gap_flag_cells=sum(1 for r in table["rows"] for c in r["cells"] if c["gap_flag"])),
    )


def _strip_internal(value):
    """Recursively drop ``_``-prefixed implementation keys from a candidate document."""
    if isinstance(value, dict):
        return {k: _strip_internal(v) for k, v in value.items() if not k.startswith("_")}
    if isinstance(value, list):
        return [_strip_internal(v) for v in value]
    return value


# ------------------------------------------------------------------ top level

def extract(asset_pages, *, pdf_dir, raster_dir, budget=None, render=True, mask_union=None):
    """Extract a list of ``(asset_id, physical_page)``; returns a candidate document.

    Pages are processed in ``(asset, physical page)`` order so a headerless continuation
    page can be told from the page it continues (review-3 P1-2).
    """
    pdf_dir = Path(pdf_dir)
    pages = []
    previous = None
    for asset_id, number in sorted(((a, int(p)) for a, p in asset_pages),
                                   key=lambda item: (item[0], item[1])):
        prior = None
        if (previous is not None and previous["asset_id"] == asset_id
                and previous["page_number"] + 1 == number and previous["header_rows"]):
            prior = previous["header_rows"]
        pdf = pdf_dir / f"{asset_id}.pdf"
        result = analyse_page(pdf, int(number), asset_id=asset_id,
                              raster_dir=raster_dir, budget=budget, render=render,
                              mask_union=mask_union, prior_headers=prior)
        pages.append(result)
        if result["tables"]:
            last = result["tables"][-1]
            previous = dict(asset_id=asset_id, page_number=int(number),
                            header_rows=last["header_rows"])
        else:
            previous = None
    widths = {}
    for page in pages:
        widths[(page["asset_id"], page["page_number"])] = page["geometry"]["visual"][0]
    datasets = link_datasets(pages, widths)
    header_cache, page_index = {}, {(p["asset_id"], p["page_number"]): p for p in pages}
    for dataset in datasets:
        _attach_inherited_header(dataset, pages, page_index, pdf_dir, header_cache)
    refusals = [dict(asset_id=p["asset_id"], physical_page=p["page_number"],
                     reason=p["refusals"][0]["reason"], detail=p["refusals"][0].get("detail"))
                for p in pages if p["refusals"]]
    return dict(
        schema=SCHEMA,
        pages=[_strip_internal(p) for p in pages],
        datasets=[_strip_internal(d) for d in datasets],
        refusals=refusals,
        ledger={f"{p['asset_id']}:{p['page_number']}": p["ledger"] for p in pages},
    )


def to_scoring_candidate(document):
    """View for the WP11 acceptance harness: every candidate cell is unverified.

    WP2 is the candidate producer; WP3 adds witnesses. Nothing here claims
    verification, so the harness's false-verified gate is satisfied by construction
    and the report measures topology/coverage, not verification.
    """
    datasets = []
    for dataset in document["datasets"]:
        parts = []
        for part in dataset["parts"]:
            cells = []
            for row in part["rows"]:
                for cell in row["cells"]:
                    cells.append(dict(
                        row=row["row_index"], col=cell["column"],
                        raw=cell["raw"],
                        verification="unverified" if cell["raw"] else "residual",
                        gap_flag=cell["gap_flag"],
                    ))
            parts.append(dict(asset_id=dataset["asset_id"],
                              physical_page=part["page_number"],
                              table_index=part["table_index"], cells=cells))
        datasets.append(dict(dataset_id=dataset["dataset_id"], route=dataset["route"],
                             parts=parts))
    refusals = [dict(asset_id=r["asset_id"], physical_page=r["physical_page"])
                for r in document["refusals"]]
    return dict(datasets=datasets, refusals=refusals)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pages", nargs="+", help="<asset>:<physical-page> ...")
    parser.add_argument("--pdf-dir")
    parser.add_argument("--raster-dir", default=None)
    parser.add_argument("--out", default=None)
    parser.add_argument("--no-render", action="store_true")
    parser.add_argument("--scoring", action="store_true")
    args = parser.parse_args(argv)
    if not args.pdf_dir:
        import foipop_runtime_paths as runtime_paths
        args.pdf_dir = str(runtime_paths.corpus_root() / "pdfs")

    items = []
    for spec in args.pages:
        asset, page = spec.rsplit(":", 1)
        items.append((asset, int(page)))
    with tempfile.TemporaryDirectory(prefix="wp2-rasters-") as tmp:
        raster_dir = args.raster_dir or tmp
        document = extract(items, pdf_dir=args.pdf_dir, raster_dir=raster_dir,
                           render=not args.no_render)
    payload = to_scoring_candidate(document) if args.scoring else document
    text = json.dumps(payload, indent=1, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
