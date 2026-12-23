"""Fail-closed, exact text-range selection against a page's union of masks.

No file/database access, OCR, private redaction input, or model strings. Geometry
is supplied by the hash-bound PDF sidecar. Offsets are Unicode code points in
the unchanged frozen selected text, NOT the visible_redactions string.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
import re

VERSION = "foipop-span-selector/v1"
MARGIN_PX = 12  # conservative at the sidecar's maximum 3300px page dimension


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


def box(value, dimensions):
    """Only explicit, finite, positive, in-page pixel rectangles are usable."""
    if not isinstance(value, dict) or set(value) != {"x", "y", "w", "h"}:
        raise ValueError("span_geometry_missing_or_ambiguous")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value.values()):
        raise ValueError("span_geometry_missing_or_ambiguous")
    x, y, w, h = (value[k] for k in ("x", "y", "w", "h"))
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > dimensions[0] + .01 or y + h > dimensions[1] + .01:
        raise ValueError("span_geometry_outside_page")
    return dict(x=x, y=y, w=w, h=h)


def intersects(a, b, margin=MARGIN_PX):
    # Touching the expanded mask is excluded too; no percentage-overlap rule.
    return not (a["x"] + a["w"] < b["x"] - margin or b["x"] + b["w"] + margin < a["x"]
                or a["y"] + a["h"] < b["y"] - margin or b["y"] + b["h"] + margin < a["y"])


def select_spans(*, text, identity, text_ref, text_row_sha256, image_sha256,
                 dimensions, geometry, masks, mask_revision, margin=MARGIN_PX):
    """Authorize only uniquely located, exact whole-line token sequences.

    A repeated line at either end, bad geometry, or overlapping PDF text objects
    cannot pick a convenient occurrence. A line touching a mask loses ALL its
    tokens. This intentionally leaves more residual than per-character OCR.
    Geometry text is used only for equality; public strings are frozen slices.
    """
    if not isinstance(text, str) or margin < MARGIN_PX or not math.isfinite(margin):
        raise ValueError("span_input_invalid")
    if not masks:
        raise ValueError("span_mask_union_missing")
    rectangles = [box(m, dimensions) for m in masks]
    tokens = list(re.finditer(r"\S+", text))
    values = [m.group() for m in tokens]
    lines = []
    for line in geometry:
        words = line.get("words")
        if not isinstance(words, list) or not words:
            raise ValueError("span_geometry_missing_or_ambiguous")
        boxes = [box(w.get("bbox"), dimensions) for w in words]
        if any(not isinstance(w.get("text"), str) or not w["text"] or len(w["text"].split()) != 1 for w in words):
            raise ValueError("span_geometry_missing_or_ambiguous")
        left, top = min(b["x"] for b in boxes), min(b["y"] for b in boxes)
        bounds = box(dict(x=left, y=top,
            w=max(b["x"] + b["w"] for b in boxes) - left,
            h=max(b["y"] + b["h"] for b in boxes) - top), dimensions)
        lines.append((tuple(w["text"] for w in words), bounds, boxes))
    occurrences = Counter(words for words, _, _ in lines)
    allowed, refused = [], Counter()
    for index, (words, bounds, boxes) in enumerate(lines):
        matches = [i for i in range(len(values) - len(words) + 1) if tuple(values[i:i + len(words)]) == words]
        if occurrences[words] != 1 or len(matches) != 1:
            refused["nonunique_or_unmatched_text_geometry"] += 1
            continue
        if any(intersects(bounds, other, 0) for j, (_, other, _) in enumerate(lines) if j != index):
            refused["overlapping_text_geometry"] += 1
            continue
        if any(intersects(bounds, mask, margin) for mask in rectangles):
            refused["mask_intersection_with_margin"] += 1
            continue
        start = matches[0]
        allowed.append(dict(start=tokens[start].start(), end=tokens[start + len(words) - 1].end(),
                            token_start=start, token_end=start + len(words), bbox=bounds, word_boxes=boxes))
    allowed.sort(key=lambda item: item["start"])
    if any(a["end"] > b["start"] for a, b in zip(allowed, allowed[1:])):
        raise ValueError("span_ranges_overlap")
    binding = dict(selector=VERSION, identity=identity, text_ref=text_ref, text_row_sha256=text_row_sha256,
        text_sha256=hashlib.sha256(text.encode()).hexdigest(), source_image_sha256=image_sha256,
        dimensions=dimensions, geometry_sha256=digest(geometry), mask_union_sha256=digest(rectangles),
        mask_revision=mask_revision, margin_px=margin, ranges=allowed)
    return dict(binding=binding, selection_sha256=digest(binding), refused=dict(refused),
                spans=[dict(start=r["start"], end=r["end"], text=text[r["start"]:r["end"]]) for r in allowed])
