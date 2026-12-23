"""Same-printed-table check for an inherited column header (review-final P1-C).

A continuation page that prints no header borrows the header printed on an earlier page
of the same asset. That is only honest when the earlier page prints the header of *this*
table. The check reads Poppler words only (no candidate text, no extractor decision) and
needs four things to hold, or the header is not inherited:

1. **Labels sit over their columns.** Each printed label's nearest data column (by its
   centre) is the column it names, labels run left to right, and every printed label
   group on the header line is one of the labels (none dropped).
2. **The header page prints this table's body under the header.** At least
   ``MIN_BODY_LINES`` body lines below the header line, whose column edges agree with the
   data page's within ``EDGE_TOL_PT`` (a right-aligned number column keeps its right edge,
   a text column its left edge).
3. **The table runs on.** On the header page and every page between it and the data
   page, the body runs down to the page foot (last body line at or below
   ``FOOT_FRACTION`` of the page height): a table that ends mid-page was not continued.
4. **Nothing else intervenes.** Every page between the header page and the data page is a
   headerless body page of the same columns; a page with its own header line or other
   column edges is a different table.

Coordinates are normalised to the page (``x / width``, ``y / height``), the frame of WP0
``source_bbox``. WP2 runs this before it inherits a header; the WP4 issuer runs it again on
its own from the candidate's cell geometry and the PDF, so a wrong inheritance is refused
even when the candidate came from somewhere else.
"""
from pathlib import Path
import math

import foipop_table_geometry as geometry

CHECK_VERSION = "header-continuity/v1"
EDGE_TOL_PT = 3.0           # column edge agreement between pages (points)
EDGE_AGREEMENT = 0.6        # share of a column's lines that must sit on its edge
MIN_EDGE_LINES = 3          # a column needs this many body lines to have an edge
MIN_BODY_LINES = 3          # header page / intervening page body lines
FOOT_FRACTION = 0.80        # last body line bottom, as a fraction of page height
GAP_SPACES = 1.5            # label groups split at 1.5 word spaces (as WP2)
SCALE_RANGE = (0.9, 1.1)    # horizontal scale allowed between two pages of one table


def page_words(pdf, page, cache=None):
    """Poppler words of one page, normalised to the page; ``None`` when unreadable."""
    key = (str(pdf), int(page))
    if cache is not None and key in cache:
        return cache[key]
    try:
        found = geometry.visual_words(Path(pdf), int(page))
    except (ValueError, OSError):
        found = None
    result = None
    if found is not None:
        width, height = found["page_points"]
        words = [dict(text=w["text"], numeric=geometry.is_numeric(w["text"]),
                      box=[w["box"][0] / width, w["box"][1] / height,
                           w["box"][2] / width, w["box"][3] / height])
                 for w in found["words"] if (w["text"] or "").strip()]
        result = dict(width=width, height=height, words=words)
    if cache is not None:
        cache[key] = result
    return result


def _lines(words):
    """Words grouped into printed lines by vertical overlap, each sorted by x."""
    lines = []
    for word in sorted(words, key=lambda w: ((w["box"][1] + w["box"][3]) / 2, w["box"][0])):
        cy = (word["box"][1] + word["box"][3]) / 2
        if lines and lines[-1]["y0"] <= cy <= lines[-1]["y1"]:
            line = lines[-1]
            line["words"].append(word)
            line["y0"], line["y1"] = min(line["y0"], word["box"][1]), max(line["y1"], word["box"][3])
        else:
            lines.append(dict(words=[word], y0=word["box"][1], y1=word["box"][3]))
    for line in lines:
        line["words"].sort(key=lambda w: w["box"][0])
    return lines


def _groups(words, width_pt, height_pt):
    """Split one line into label groups at gaps of ``GAP_SPACES`` word spaces."""
    if not words:
        return []
    heights = sorted((w["box"][3] - w["box"][1]) * height_pt for w in words)
    space = heights[len(heights) // 2] * 0.28 / width_pt
    groups, current = [], [words[0]]
    for left, right in zip(words, words[1:]):
        if right["box"][0] - left["box"][2] >= GAP_SPACES * space:
            groups.append(current)
            current = [right]
        else:
            current.append(right)
    groups.append(current)
    return groups


def _slots(columns):
    """Column extents -> slot boundaries (midpoints between neighbours); ``None`` if unordered."""
    if any(c is None for c in columns) or len(columns) < 2:
        return None
    for left, right in zip(columns, columns[1:]):
        if (left[0] + left[1]) / 2 >= (right[0] + right[1]) / 2:
            return None
    cuts = []
    for left, right in zip(columns, columns[1:]):
        if left[1] <= right[0]:
            cuts.append((left[1] + right[0]) / 2)
        else:
            cuts.append(((left[0] + left[1]) / 2 + (right[0] + right[1]) / 2) / 2)
    return cuts


def _slot(x, cuts):
    for index, cut in enumerate(cuts):
        if x < cut:
            return index
    return len(cuts)


def _body_lines(lines, cuts):
    """Lines that read as table rows: a number, and words in at least half the columns."""
    n = len(cuts) + 1
    need = max(2, math.ceil(n / 2))
    body = []
    for line in lines:
        if not any(w["numeric"] for w in line["words"]):
            continue
        slots = {}
        for word in line["words"]:
            slots.setdefault(_slot((word["box"][0] + word["box"][2]) / 2, cuts), []).append(word)
        if len(slots) >= need:
            body.append(dict(line, slots=slots))
    return body


def _edges(body, n):
    """Per column: ``{"left": [...], "right": [...]}`` cell edges over the body lines."""
    edges = [dict(left=[], right=[]) for _ in range(n)]
    for line in body:
        for index, words in line["slots"].items():
            edges[index]["left"].append(min(w["box"][0] for w in words))
            edges[index]["right"].append(max(w["box"][2] for w in words))
    return edges


def _agreement(values, tol):
    if len(values) < MIN_EDGE_LINES:
        return None, 0.0
    ordered = sorted(values)
    median = ordered[len(ordered) // 2]
    return median, sum(1 for v in values if abs(v - median) <= tol) / len(values)


def _frame(edges, tol):
    """The data page's anchored edges per column: ``{side: x}`` (empty when none).

    A column whose cells all have one width is anchored on both sides; which side is the
    printed alignment only shows on a page with other widths, so both are kept.
    """
    frame = []
    for column in edges:
        anchored = {}
        for side in ("left", "right"):
            median, share = _agreement(column[side], tol)
            if median is not None and share >= EDGE_AGREEMENT:
                anchored[side] = median
        frame.append(anchored)
    return frame


def _edges_agree(frame, edges, tol):
    """The other page's column edges are the data page's, up to one horizontal scale.

    Each column anchored on both pages must keep at least one anchored edge at the same
    x. The first page of a printed report can be laid out a little wider than its
    continuation pages (icfv p.133 vs p.134: x' = 1.036 x - 0.018), so one affine map
    ``x' = a x + b`` with ``a`` within ``SCALE_RANGE`` is allowed when it is fitted from,
    and checked on, at least three columns; with two columns only the identity counts.
    """
    pairs = []
    for anchored, column in zip(frame, edges):
        sides = []
        for side, x in anchored.items():
            median, share = _agreement(column[side], tol)
            if median is not None and share >= EDGE_AGREEMENT:
                sides.append((x, median))
        if anchored and sides:
            pairs.append(sides)
        elif anchored and len(column["left"]) >= MIN_EDGE_LINES:
            return False        # the column is printed on both pages but its edge moved
    if len(pairs) < 2:
        return False

    def fits(a, b):
        return all(any(abs(a * x + b - y) <= tol for x, y in sides) for sides in pairs)

    if fits(1.0, 0.0):
        return True
    if len(pairs) < 3:
        return False
    points = [(i, x, y) for i, sides in enumerate(pairs) for x, y in sides]
    for k, (i, x1, y1) in enumerate(points):
        for j, x2, y2 in points[k + 1:]:
            if i == j or abs(x2 - x1) < 1e-6:
                continue
            a = (y2 - y1) / (x2 - x1)
            if SCALE_RANGE[0] <= a <= SCALE_RANGE[1] and fits(a, y1 - a * x1):
                return True
    return False


def _header_like(line, n, width_pt, height_pt):
    """An all-text line with near one label per column: a table's printed header."""
    if any(w["numeric"] for w in line["words"]) or len(line["words"]) < 2:
        return False
    return len(_groups(line["words"], width_pt, height_pt)) >= max(2, n - 2)


def check(pdf, header_page, labels, data_page, columns, cache=None):
    """``(True, None)`` when the header on ``header_page`` belongs to the data page's table.

    ``labels``: ``[(column, box)]`` for every printed label (normalised boxes on the header
    page). ``columns``: the data page's column extents ``[x0, x1]`` (normalised), in column
    order. Returns ``(False, reason)`` otherwise; the caller must then leave the columns
    unlabelled (WP2) or refuse the dataset (WP4).
    """
    header_page, data_page = int(header_page), int(data_page)
    n = len(columns)
    if header_page >= data_page:
        return False, "header_not_before_data"
    cuts = _slots(columns)
    if cuts is None:
        return False, "data_columns_unordered"
    labels = [(int(c), b) for c, b in labels if b is not None]
    if not labels or any(not 0 <= c < n for c, _ in labels):
        return False, "header_labels_missing"
    # 1. Each label's nearest column is the one it names, in order.
    previous = -1
    for column, box in sorted(labels, key=lambda item: item[1][0]):
        centre = (box[0] + box[2]) / 2
        distance = [0.0 if lo <= centre <= hi else min(abs(centre - lo), abs(centre - hi))
                    for lo, hi in columns]
        nearest = min(range(n), key=lambda j: distance[j])
        if nearest != column or column <= previous:
            return False, "header_label_off_its_column"
        previous = column
    data = page_words(pdf, data_page, cache)
    head = page_words(pdf, header_page, cache)
    if data is None or head is None:
        return False, "page_unreadable"
    tol = EDGE_TOL_PT / data["width"]
    data_body = _body_lines(_lines(data["words"]), cuts)
    frame = _frame(_edges(data_body, n), tol)
    if sum(1 for f in frame if f) < 2:
        return False, "data_columns_without_edges"
    # 1b. Every printed label group on the header's line(s) is one of the labels. A header
    # may print a second line (units, notes) under its labels; each printed line is split
    # into label groups on its own.
    y0 = min(b[1] for _, b in labels)
    y1 = max(b[3] for _, b in labels)
    head_lines = _lines(head["words"])
    for line in head_lines:
        printed = [w for w in line["words"] if y0 <= (w["box"][1] + w["box"][3]) / 2 <= y1]
        groups = _groups(printed, head["width"], head["height"])
        if len(groups) > n:
            return False, "header_has_more_labels_than_columns"
        for group in groups:
            cx = (min(w["box"][0] for w in group) + max(w["box"][2] for w in group)) / 2
            if not any(b[0] <= cx <= b[2] for _, b in labels):
                return False, "printed_label_not_inherited"
    # 2. The header page prints this table's body under the header.
    below = [line for line in head_lines if line["y0"] >= y1 - 1e-6]
    body = _body_lines(below, cuts)
    if len(body) < MIN_BODY_LINES:
        return False, "header_page_has_no_table_body"
    if not _edges_agree(frame, _edges(body, n), tol):
        return False, "header_page_columns_differ"
    if body[-1]["y1"] < FOOT_FRACTION:
        return False, "header_page_table_ends"
    # 3/4. Every page in between continues the same table to its foot, with no header.
    for page in range(header_page + 1, data_page):
        found = page_words(pdf, page, cache)
        if found is None:
            return False, "page_unreadable"
        ok, reason = continues(found, frame, cuts, n)
        if not ok:
            return False, reason
    return True, None


def continues(found, frame, cuts, n):
    """``(True, None)`` when one intervening page is a headerless body page of the table."""
    lines = _lines(found["words"])
    body = _body_lines(lines, cuts)
    if len(body) < MIN_BODY_LINES:
        return False, "intervening_page_not_this_table"
    top = body[0]["y0"]
    if any(_header_like(line, n, found["width"], found["height"])
           for line in lines if line["y1"] <= top):
        return False, "intervening_page_prints_a_header"
    if not _edges_agree(frame, _edges(body, n), EDGE_TOL_PT / found["width"]):
        return False, "intervening_page_columns_differ"
    if body[-1]["y1"] < FOOT_FRACTION:
        return False, "intervening_table_ends"
    return True, None


def data_frame(pdf, data_page, columns, cache=None):
    """``(frame, cuts)`` of the data page, for a caller scanning pages one at a time."""
    cuts = _slots(columns)
    data = page_words(pdf, data_page, cache)
    if cuts is None or data is None:
        return None, None
    frame = _frame(_edges(_body_lines(_lines(data["words"]), cuts), len(columns)),
                   EDGE_TOL_PT / data["width"])
    return frame, cuts
