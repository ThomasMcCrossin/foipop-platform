#!/usr/bin/env python3
"""Check whether the words in a PDF text layer are visible on the rendered page.

The page is rendered with annotations and each letter or digit box is compared with the
pixels under it. A character is unseen when its box is flat (for dark boxes, flat apart
from noise), holds nothing but the edge of a filled box, lies off the page,
or sits under a redaction annotation. A word is unseen
when at least 60% of its letters and digits are unseen. Pixels under a character that a
different word is printed over are not evidence for it: a word that reaches 60% only when
those are counted makes the page "unsure". So does a word with ink on little of its
height, supplied page text holding a token that the visible words of the layer do not
contain, or an annotation that cannot be read.

Results hold counts only, never page words.

Limit: a covering image or pattern that itself has strong contrast is not flat and is
therefore not detected.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import unicodedata
from collections import Counter
from multiprocessing import Pool
from pathlib import Path
from typing import Any

import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

VERSION = "foipop-text-visibility/v3"
SCALE = 2.0
FLAT_SPREAD = 28  # max - min per channel below this: nothing to read
DARK_MEAN = 100
DARK_NOISE_SPREAD = 60  # 10th-90th percentile below this on a dark box: noise only
UNSEEN_SHARE = 0.6
OVERPRINT_SHARE = 0.25  # of the smaller of two character boxes
TOUCHING_SHARE = 0.05  # the same, for masking: a word that other print runs into is masked
INK_HEIGHT_SHARE = 0.55  # a word with ink on fewer of its pixel rows may be other print at its edge
STROKES = "Il1|"
MAX_BOX_PAIRS = 5_000_000
TOKEN_RE = re.compile(r"[^\W_]+")
MASK = "[Redacted]"
MASK_RUN_RE = re.compile(r"\[Redacted\](?:[^\w\n]*\[Redacted\])+")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def _bare(text: str) -> str:
    """Folded text without combining marks or soft hyphens."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower())
                   if not unicodedata.combining(c) and c != "\u00ad")


def _has_missing_token(text: str, words: list[str]) -> bool:
    """True when a token of 3+ letters or digits in ``text`` is not within ``words``."""
    forms = []
    for fold in (_fold, _bare):
        forms.append((fold, "".join(filter(str.isalnum, fold("".join(words))))))
    return any(
        len(token) >= 3 and token not in forms[0][1]
        and "".join(filter(str.isalnum, _bare(token))) not in forms[1][1]
        for token in TOKEN_RE.findall(_fold(text).replace("\u00ad", ""))
    )


def _device_box(page: Any, width: int, height: int, left: float, bottom: float,
                right: float, top: float) -> tuple[int, int, int, int]:
    """Page coordinates to pixel coordinates (honours page rotation and crop box)."""
    x, y = ctypes.c_int(), ctypes.c_int()
    points = []
    for px, py in ((left, bottom), (right, top)):
        if not pdfium_c.FPDF_PageToDevice(page.raw, 0, 0, width, height, 0, px, py, x, y):
            raise ValueError("unreadable geometry")
        points.append((x.value, y.value))
    x0, x1 = sorted(p[0] for p in points)
    y0, y1 = sorted(p[1] for p in points)
    return x0, y0, x1, y1


def redaction_boxes(page: Any, width: int, height: int,
                    unreadable: list[int] | None = None) -> list[tuple[int, int, int, int]]:
    """Pixel boxes of redaction annotations (the renderer does not paint them).

    An annotation entry that cannot be read is skipped and its index added to
    ``unreadable``. A redaction annotation whose area cannot be read covers the whole page.
    """
    boxes = []
    for index in range(pdfium_c.FPDFPage_GetAnnotCount(page.raw)):
        annot = pdfium_c.FPDFPage_GetAnnot(page.raw, index)
        if not annot:
            if unreadable is not None:
                unreadable.append(index)
            continue
        try:
            if pdfium_c.FPDFAnnot_GetSubtype(annot) != pdfium_c.FPDF_ANNOT_REDACT:
                continue
            try:
                rect = pdfium_c.FS_RECTF()
                if not pdfium_c.FPDFAnnot_GetRect(annot, rect):
                    raise ValueError("unreadable annotation")
                boxes.append(_device_box(page, width, height, rect.left, rect.bottom, rect.right, rect.top))
            except ValueError:
                if unreadable is not None:
                    unreadable.append(index)
                boxes.append((0, 0, width, height))
        finally:
            pdfium_c.FPDFPage_CloseAnnot(annot)
    return boxes


def _even(region: np.ndarray, axis: int) -> bool:
    return int((region.max(axis) - region.min(axis)).max()) < FLAT_SPREAD


def _flat(region: np.ndarray) -> bool:
    if int((region.max((0, 1)) - region.min((0, 1))).max()) < FLAT_SPREAD:
        return True
    # Every row even from side to side, or every column from top to bottom: the edge of a box
    # runs through it, not a letter.
    if _even(region, 1) or _even(region, 0):
        return True
    if region.mean() >= DARK_MEAN:
        return False
    low, high = np.percentile(region.reshape(-1, region.shape[2]), (10, 90), axis=0)
    return float((high - low).max()) < DARK_NOISE_SPREAD


def _words(textpage: Any) -> list[list[int]]:
    """Character indexes of each run of letters and digits."""
    words: list[list[int]] = []
    current: list[int] = []
    count = textpage.count_chars()
    if count < 0:
        raise ValueError("unreadable text layer")
    for index in range(count):
        if chr(pdfium_c.FPDFText_GetUnicode(textpage.raw, index)).isalnum():
            current.append(index)
        elif current:
            words.append(current)
            current = []
    if current:
        words.append(current)
    return words


def _overprinted(boxes: np.ndarray, word_ids: np.ndarray, share: float = OVERPRINT_SHARE) -> np.ndarray:
    """Which characters have a different word printed over them.

    ``boxes`` rows are left, bottom, right, top; ``word_ids`` is equal for equal words, so
    a word printed twice in place (shadow or bold) does not count.
    """
    order = np.argsort(boxes[:, 0], kind="stable")
    box, ids = boxes[order], word_ids[order]
    # Pair each box with every later one (by left edge) that starts before it ends.
    spans = np.maximum(np.searchsorted(box[:, 0], box[:, 2]) - np.arange(len(box)) - 1, 0)
    total = int(spans.sum())
    if total > MAX_BOX_PAIRS:
        raise ValueError("too many overlapping characters")
    first = np.repeat(np.arange(len(box)), spans)
    second = first + 1 + np.arange(total) - np.repeat(np.cumsum(spans) - spans, spans)
    a, b = box[first], box[second]
    ix = np.minimum(a[:, 2], b[:, 2]) - np.maximum(a[:, 0], b[:, 0])
    iy = np.minimum(a[:, 3], b[:, 3]) - np.maximum(a[:, 1], b[:, 1])
    area = (box[:, 2] - box[:, 0]) * (box[:, 3] - box[:, 1])
    hit = ((ix > 0) & (iy > 0) & (ids[first] != ids[second])
           & (ix * iy > share * np.minimum(area[first], area[second])))
    found = np.zeros(len(box), bool)
    found[order[first[hit]]] = True
    found[order[second[hit]]] = True
    return found


def _examine(page: Any, textpage: Any, words: list[list[int]], strings: list[str],
             unreadable: list[int], touched: list[bool] | None = None) -> tuple[list[bool], bool]:
    """Per word: unseen or not. Also whether any word is in doubt because of overprinting.

    ``touched`` receives, per word, whether at least one of its characters is unseen or
    has another word printed into it, or the word shows ink on little of its height. Those
    words are then reported there and not as doubt.
    """
    bitmap = page.render(scale=SCALE, draw_annots=True)
    image = bitmap.to_numpy()[:, :, :3].astype(np.int16)
    height, width = image.shape[:2]
    redactions = redaction_boxes(page, width, height, unreadable)
    left, right, bottom, top = (ctypes.c_double() for _ in range(4))
    boxes: list[tuple[float, float, float, float]] = []
    pixels: list[tuple[int, int, int, int]] = []

    def unseen(index: int) -> bool:
        if not pdfium_c.FPDFText_GetCharBox(textpage.raw, index, left, right, bottom, top):
            raise ValueError("unreadable geometry")
        sides = (left.value, bottom.value, right.value, top.value)
        if not all(math.isfinite(v) for v in sides):
            raise ValueError("unreadable geometry")
        boxes.append((min(sides[0], sides[2]), min(sides[1], sides[3]),
                      max(sides[0], sides[2]), max(sides[1], sides[3])))
        x0, y0, x1, y1 = _device_box(page, width, height, *sides)
        pixels.append((x0, y0, x1, y1))
        if sides[0] == sides[2] or sides[1] == sides[3]:
            return True  # zero-area glyph
        if x1 <= 0 or y1 <= 0 or x0 >= width or y0 >= height:
            return True
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if any(a <= cx <= c and b <= cy <= d for a, b, c, d in redactions):
            return True
        region = image[max(0, y0 - 1):y1 + 2, max(0, x0 - 1):x1 + 2]
        if region.size and chr(pdfium_c.FPDFText_GetUnicode(textpage.raw, index)) in STROKES:
            # A plain stroke looks like an edge from close up: it ends just outside its box.
            more_y, more_x = max(3, (y1 - y0) // 3), max(3, (x1 - x0) // 3)
            region = image[max(0, y0 - more_y):y1 + 1 + more_y, max(0, x0 - more_x):x1 + 1 + more_x]
        return region.size == 0 or _flat(region)

    flat = np.array([unseen(index) for word in words for index in word], dtype=bool)
    lengths = np.array([len(word) for word in words])
    starts = np.cumsum(lengths) - lengths
    ids = np.unique([_fold(string) for string in strings], return_inverse=True)[1]
    over = _overprinted(np.array(boxes), np.repeat(ids, lengths))
    needed = UNSEEN_SHARE * lengths
    hidden = np.add.reduceat(flat.astype(int), starts) >= needed
    thin = np.zeros(len(words), bool)
    for number, (start, length) in enumerate(zip(starts, lengths)):
        x0, y0, x1, y1 = (f(side) for f, side in zip((min, min, max, max), zip(*pixels[start:start + length])))
        region = image[max(0, y0):y1 + 1, max(0, x0):x1 + 1]
        if hidden[number] or not region.size:
            continue
        own = pixels[start:start + length]
        sideways = (max(b[1] + b[3] for b in own) - min(b[1] + b[3] for b in own)
                    > max(b[0] + b[2] for b in own) - min(b[0] + b[2] for b in own))
        across = 0 if sideways else 1
        if region.shape[1 - across] >= 8:  # fewer lines are too few to judge
            thin[number] = ((region.max(across) - region.min(across)).max(1) >= FLAT_SPREAD).mean() < INK_HEIGHT_SHARE
    if touched is not None:
        met = flat | np.repeat(thin, lengths) | _overprinted(np.array(boxes), np.repeat(ids, lengths), TOUCHING_SHARE)
        touched.extend((np.add.reduceat(met.astype(int), starts) > 0).tolist())
    doubtful = ~hidden & (np.add.reduceat((flat | over).astype(int), starts) >= needed)
    if touched is None:
        doubtful |= thin
    return hidden.tolist(), bool(doubtful.any())


def check_page(page: Any, text: str | None = None) -> dict[str, Any]:
    """Status "clear", "covered" or "unsure" (could not be checked) for one pdfium page.

    ``text`` is page text extracted or stored elsewhere; it must be within the visible words.
    """
    result: dict[str, Any] = {"version": VERSION, "status": "unsure", "unseen_words": 0, "words": 0}
    try:
        textpage = page.get_textpage()
        try:
            words = _words(textpage)
            strings = ["".join(chr(pdfium_c.FPDFText_GetUnicode(textpage.raw, i)) for i in word) for word in words]
            result["words"] = len(words)
            hidden: list[bool] = []
            doubtful = False
            unreadable: list[int] = []
            if words:
                hidden, doubtful = _examine(page, textpage, words, strings, unreadable)
            else:
                redaction_boxes(page, 1000, 1000, unreadable)
            result["unseen_words"] = sum(hidden)
            if unreadable:
                result["annotations_unreadable"] = True
            elif result["unseen_words"]:
                result["status"] = "covered"
            elif not doubtful:
                visible = [string for string, gone in zip(strings, hidden) if not gone]
                missing = text is not None and (
                    _has_missing_token(text, visible) or (not words and any(map(str.isalnum, text))))
                if not missing:
                    result["status"] = "clear"
        finally:
            textpage.close()
    except Exception:  # noqa: BLE001 - any failure means the page was not checked
        result["status"] = "unsure"
    return result


def masked_text(page: Any) -> str | None:
    """Page text with every word that has an unseen character or other print over it
    replaced by ``MASK``.

    The text is rebuilt from the layer itself, so each character is known by its position
    on the page. None when the page cannot be read with certainty.
    """
    try:
        textpage = page.get_textpage()
        try:
            words = _words(textpage)
            if not words:
                return None
            codes = [pdfium_c.FPDFText_GetUnicode(textpage.raw, i) for i in range(textpage.count_chars())]
            if any(0xD800 <= code <= 0xDFFF for code in codes):
                return None
            chars = ["-" if code in (0x02, 0xFFFE) else chr(code) for code in codes]
            unreadable: list[int] = []
            touched: list[bool] = []
            _, doubtful = _examine(page, textpage, words, ["".join(chars[i] for i in w) for w in words],
                                   unreadable, touched)
            if doubtful or unreadable:
                return None
            covered = {i for word, hit in zip(words, touched) if hit for i in word}
            # Signs standing alone (a tick, a currency sign) are masked when they are unseen.
            signs = [[i] for i, c in enumerate(chars) if not c.isspace() and not c.isalnum() and c.isprintable()]
            if signs:
                hidden, _ = _examine(page, textpage, signs, [chars[i] for i, in signs], [])
                covered.update(i for (i,), gone in zip(signs, hidden) if gone)
        finally:
            textpage.close()
    except Exception:  # noqa: BLE001 - any failure means the page was not checked
        return None
    parts: list[str] = []
    start = 0
    while start < len(chars):
        end = start
        while end < len(chars) and not chars[end].isspace():
            end += 1
        if end == start:
            parts.append("\n" if chars[start] in "\r\n" else " ")
            start += 1
            continue
        # The mark replaces everything between two spaces, joined punctuation included.
        parts.append(MASK if covered.intersection(range(start, end)) else "".join(chars[start:end]))
        start = end
    text = "".join(c for c in "".join(parts) if c == "\n" or c.isprintable())
    # One mark per covered stretch of a line, so it does not show how many words there were.
    text = MASK_RUN_RE.sub(MASK, text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _check_pdf(job: tuple[str, list[str], str | None, list[tuple[int, str]]]) -> list[dict[str, Any]]:
    asset_id, paths, expected, pages = job
    document = None
    try:
        # Only a file whose bytes match the recorded package hash is checked.
        for path in paths if expected else []:
            data = Path(path).read_bytes()
            if hashlib.sha256(data).hexdigest() == expected.lower():
                document = pdfium.PdfDocument(data)
                break
    except Exception:  # noqa: BLE001 - reported as unsure
        document = None
    out = []
    for number, text in pages:
        status = "unsure"
        if document is not None and 1 <= number <= len(document):
            try:
                page = document[number - 1]
                status = check_page(page, text)["status"]
                page.close()
            except Exception:  # noqa: BLE001 - reported as unsure
                status = "unsure"
        out.append({"asset_id": asset_id, "page_number": number,
                    "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    "status": status, "version": VERSION})
    if document is not None:
        document.close()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--database", type=Path, required=True)
    ap.add_argument("--pdf-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)

    pdfs: dict[str, list[str]] = {}
    for path in sorted(args.pdf_dir.rglob("*.pdf")):
        pdfs.setdefault(path.stem.rsplit("__", 1)[-1], []).append(str(path))
    pages: dict[str, list[tuple[int, str]]] = {}
    expected: dict[str, str] = {}
    connection = sqlite3.connect(f"{args.database.resolve().as_uri()}?mode=ro", uri=True)
    try:
        for asset_id, number, text, digest in connection.execute(
            "SELECT g.asset_id, g.page_number, g.text, p.pdf_sha256 FROM foipop_pages g "
            "LEFT JOIN foipop_packages p ON p.asset_id = g.asset_id "
            "WHERE g.text_source = 'embedded_text' AND g.text <> '' ORDER BY g.asset_id, g.page_number"
        ):
            pages.setdefault(asset_id, []).append((number, text))
            expected[asset_id] = digest
    finally:
        connection.close()

    jobs = [(asset_id, pdfs.get(asset_id, []), expected[asset_id], rows) for asset_id, rows in pages.items()]
    counts: Counter[str] = Counter()
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out, Pool(max(1, args.workers)) as pool:
        for records in pool.imap_unordered(_check_pdf, jobs):
            for record in records:
                out.write(json.dumps(record) + "\n")
                counts[record["status"]] += 1
    print(f"assets={len(jobs)} pages={sum(counts.values())} "
          + " ".join(f"{k}={counts[k]}" for k in ("clear", "covered", "unsure")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
