"""Deterministic badge-honesty and redaction-honesty checks for public FOIPOP pages (#152).

A page's public quality badge ("high machine confidence", "passed automatic checks",
"mostly readable") must never overstate what the text layer shows. These detectors read
only the page text, its source engine and its stored redaction geometry; they never
change, drop or exclude a record. A hit downgrades the badge, sets
``prefer_scan_default`` so the reader opens on the scan, and adds a plain-language
``quality_note``.

Redaction honesty:
* ``fabricated_redaction_region`` — an uncoded OpenCV ``outlined_box`` (no exemption
  code, no visible marker) covering a large share of the page is a table/frame border,
  not a redaction. It must not be published as a ``[Redacted]`` block; it stays as a
  "redaction locations need checking" warning.
* ``redaction_omission`` — the page text cites FOIPOP exemption codes (``14(1)``,
  ``20(1)``…) or a redaction marker, but no verified redaction geometry exists: the
  page says redactions may be missing from the text.

The same harm also arrives when the text layer itself shows the damage, with or without a
code stamp. These detectors read that damage directly (they never assume a cause, only that
the text cannot represent the page):
* ``broken_sentence_gaps`` — a sentence is broken by a wide blank in the text layer
  (``deliver to               and his lawyer``), which the reader cannot tell apart from
  a column that was read in the wrong order.
* ``blank_identity_fields`` — a form's identity fields (``From:``, ``Phone:``, ``Email:``)
  are label-only lines: the redacted values read as empty.
* ``mostly_redacted_text`` — the text is a handful of words that cites an exemption code
  beside real redaction geometry, so the text view cannot show what the scan withholds.
* ``table_cell_glyphs`` — table cells the text reader turned into glyph soup
  (``—C—Cs—C—idCS``), so no cell value is recoverable.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

VERSION = "foipop-badge-honesty/v4"

# A quality note rides into the record renderer, which rejects one longer than 500 chars.
NOTE_MAX_CHARS = 500
NOTE_PRIORITY = frozenset({
    "redaction_omission",
    "fabricated_redaction",
    "corrupted_exemption_code",
    "unrepresented_redaction_regions",
    "redacted_addressee_block",
})

RAW_OCR_PREFIXES = ("rapidocr", "tesseract", "ocr")
VLM_OCR_PREFIXES = ("chandra", "paddleocr", "grok_4_7_vision", "neon_vision")
RESCUE_ENGINE_PREFIXES = RAW_OCR_PREFIXES + VLM_OCR_PREFIXES

GARBLE_WARNINGS = frozenset({
    "symbol_soup",
    "rotated_or_garbled_table",
    "glued_words",
    "flattened_table",
    "clipped_letters",
    "table_cell_glyphs",
    "dense_ocr_table_wall",
    "dirty_embedded_ocr",
})

WEAK_OCR_WARNINGS = GARBLE_WARNINGS | frozenset({
    "broken_sentence_gaps",
    "blank_identity_fields",
    "mostly_redacted_text",
})

SCAN_DEFAULT_WARNINGS = frozenset({
    "symbol_soup",
    "rotated_or_garbled_table",
    "glued_words",
    "flattened_table",
    "clipped_letters",
    "table_cell_glyphs",
    "broken_sentence_gaps",
    "blank_identity_fields",
    "mostly_redacted_text",
    "corrupted_exemption_code",
    "unrepresented_redaction_regions",
    "redacted_addressee_block",
    "dense_ocr_table_wall",
    "visual_page_sparse_ocr",
    "fabricated_redaction",
    "weak_ocr",
    "hybrid_pdf_sparse_overlay",
    "dirty_embedded_ocr",
})
OVERSTATING_LABELS = ("passed automatic checks", "mostly readable", "high confidence", "high machine confidence")

EXEMPTION_CODE_RE = re.compile(r"(?<![\d.])(?:1[2-9]|2[0-9]|3[01])\s?\(\s?\d[a-z]?\s?\)(?:\s?\([a-z]{1,4}\))*")
REDACTION_WORD_RE = re.compile(r"\[\s*redact(?:ed|ion)\s*\]|\bredacted\b|\bwithheld\b|\bsevered\b", re.IGNORECASE)
TOKEN_RE = re.compile(r"\S+")
EMAIL_URL_RE = re.compile(r"@|https?:|www\.|\.(?:ca|com|org|net|gov)\b", re.IGNORECASE)
REPEAT_SOUP_RE = re.compile(r"((?:[a-z]{1,3}))\1{4,}", re.IGNORECASE)
HYPHEN_SOUP_RE = re.compile(r"(?:[-~][A-Za-z0-9]{1,2}){3,}[-~]?")
GLUED_RE = re.compile(r"^[A-Za-z][A-Za-z'’]{21,}[.,;:]?$")
CAMEL_RE = re.compile(r"[a-z][A-Z]")
WIDE_GAP_RE = re.compile(r"\S {4,}\S")
VOWEL_RE = re.compile(r"[aeiouyAEIOUY]")

LIST_MARKER_RE = re.compile(r"\(?[A-Za-z0-9]{1,3}[.)]\s")
SIDEBAR_GAP_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9/.,)]* {4,}[A-Z(][A-Za-z]")

# A blank inside a sentence, not column alignment: 12+ spaces between two non-space runs.
SENTENCE_GAP_RE = re.compile(r"(?<=\S)[ \t]{12,}(?=\S)")
SENTENCE_GAP_MIN_LINES = 2
SENTENCE_GAP_MIN_SIDE_WORDS = 3
# When this share of gapped lines restarts its right-hand text at one offset, it is a column.
SENTENCE_GAP_ALIGNED_SHARE = 0.8
SENTENCE_FOLLOW_CHARS = ".,;:)]}"
# Label-only form lines: "From:", "Alt Phone:", "Email:" with no value after the colon.
LONE_LABEL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 /&.'\-]{0,24}):$")
# A line that is itself a form field, with or without its value on the same line.
FIELD_LINE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 /&.'\-]{0,24}:\s*\S?")
BLANK_FIELD_MIN_LABELS = 5
BLANK_FIELD_MIN_IDENTITY = 4
IDENTITY_FIELDS = frozenset(
    {
        "from", "to", "cc", "bcc", "title", "name", "address", "phone", "alt phone",
        "telephone", "tel", "fax", "email", "e-mail", "contact", "association",
        "applicant", "recipient", "sender", "signature", "position", "employer",
        "organization", "organisation", "department", "client", "business name",
    }
)
STUB_MAX_WORDS = 15
TABLE_GLYPH_MIN_TOKENS = 3
TABLE_GLYPH_MIN_SHARE = 0.003
SOUP_GLYPHS = "—–‒―\"'‘’“”*~"
APOSTROPHE_GLYPHS = frozenset("'‘’")
# Marks a text reader emits for damage. Asterisks are left out: they are also multiplication.
DAMAGE_GLYPHS = frozenset(SOUP_GLYPHS) - APOSTROPHE_GLYPHS - frozenset("*")
SOUP_RUN_RE = re.compile(rf"[{re.escape(SOUP_GLYPHS)}]{{2,}}")
OUTLINED_KINDS = frozenset({"outlined", "outlined_box"})
FILLED_KINDS = frozenset({"filled", "filled_box"})
FABRICATED_MIN_AREA = 0.20
BOILERPLATE_ALPHA_WORDS = frozenset({
    "intended", "for", "public", "use", "page", "printed", "on", "of",
})

_MOSTLY_REDACTED_CODE = (
    r"(?:1[2-9]|2[0-9]|3[01])\s?\(\s?\d[a-z]?\s?\)(?:\s?\([a-z]{1,4}\))*"
)
MOSTLY_REDACTED_LINE_RE = re.compile(
    r"^(?:[-*•]\s*)?(?:\d+\.\s*)?(?:\[\s*redacted\s*\]|"
    rf"{_MOSTLY_REDACTED_CODE}(?:\s*\[\s*redacted\s*\])?"
    rf"(?:[ \t]+{_MOSTLY_REDACTED_CODE}(?:\s*\[\s*redacted\s*\])?)*)$",
    re.IGNORECASE,
)
EMAIL_HEADER_LINE_RE = re.compile(r"^(?:From|To|Cc|Bcc|Subject|Date|Sent|Attachments)\s*:", re.IGNORECASE)
EMAIL_HEADER_FIELD_RE = re.compile(r"^\s*(From|Sent|Date|To|Cc|Subject)\s*:(.*)$", re.IGNORECASE)
EMAIL_HEADER_OTHER_FIELDS = frozenset({"sent", "date", "to", "cc", "subject"})

STATUTORY_BOILERPLATE_RES = (
    re.compile(r"right to ask for a review", re.IGNORECASE),
    re.compile(r"Information Access and Privacy\s+Commissioner", re.IGNORECASE),
    re.compile(r"de-identified copy of this disclosure letter", re.IGNORECASE),
    re.compile(r"The head of a public body (?:may|shall) refuse to disclose", re.IGNORECASE),
)
COVER_ADDRESSEE_RE = re.compile(r"^\s*Dear(?:\s*:|\s*$)|Re:\s*You are entitled to part of", re.MULTILINE)
STATUTORY_DEFINITION_TAIL = r"[\s,;:–-]+The head of a public body (?:may|shall) refuse to disclose"
SEVERED_EXEMPTION_PHRASE = "The severed information is exempt from disclosure"

IMPOSSIBLE_DATE_RE = re.compile(
    r"\b(?:(?:20[4-9]\d|30\d\d)[-./]\d{2}[-./]\d{2}"
    r"|20\d\d[-./](?:00|[2-9]\d)[-./]\d{2}"
    r"|20\d\d[-./]\d{2}[-./](?:00|[4-9]\d))\b"
)
BULLET_LINE_RE = re.compile(r"^\s*[•▪◦‣]\s+\S")
BULLET_WRAPPED_CONTINUATION_RE = re.compile(r"^[ \t]{2,}[a-zà-ÿ]")
MD_TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:\-|]{5,}\|?\s*$")
ISO_DATE_LINE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LONG_GLUED_TILDE_RE = re.compile(r"\b[A-Za-z]{3,}~[A-Za-z]{2,}\b")
SPLIT_WORD_PAIR_RE = re.compile(
    r"\b(?:[A-Z][a-z]{3,} [a-z]{1,2} [a-z]|[A-Z][a-z]{3,} [a-z](?=[,:;])|[A-Z][a-z]{3,} [a-z]{2}:)"
)

QUALITY_NOTES = {
    "symbol_soup": "Parts of the extracted text are garbled characters or symbols.",
    "rotated_or_garbled_table": "A rotated or garbled table could not be read into text.",
    "glued_words": "Words in the extracted text run together without spaces.",
    "flattened_table": "Table or multi-column layout was flattened; rows and columns may be mixed up.",
    "clipped_letters": "Letters or word fragments were clipped or split by the text reader.",
    "redaction_omission": "Exemption codes are cited but the redacted areas are not marked in the text.",
    "fabricated_redaction": "A decorative border or layout box on this page is not a redaction and is not shown as one.",
    "broken_sentence_gaps": "Sentences are broken by blank gaps: words may be missing, or columns out of order.",
    "blank_identity_fields": "Form fields are blank in the text; the original may show values or redaction boxes.",
    "mostly_redacted_text": "The text is only a few words; this page is mostly redacted in the original.",
    "table_cell_glyphs": "Table cells hold garbled characters the text reader could not resolve.",
    "corrupted_exemption_code": "An exemption code in the extracted text is corrupted and may not show the real redaction.",
    "unrepresented_redaction_regions": "Redacted areas exist on the page but the text view does not show where they are.",
    "redacted_addressee_block": "The applicant's name or address was redacted from this letter; the text view leaves a blank gap.",
    "dense_ocr_table_wall": "The page text is an unreadable wall of OCR text with corrupted dates or low confidence.",
    "visual_page_sparse_ocr": "The text layer captured little of this visual page; the original scan shows the content.",
    "split_bullet_structure": "Bullets are split across lines mid-sentence; the text view is readable but the layout is broken.",
    "weak_ocr": "Automatic OCR on this scan is poor and may be garbled or incomplete; read the original scan.",
    "hybrid_pdf_sparse_overlay": "This PDF page is mostly an image; the text layer only holds overlay stamps or labels, not the page body.",
    "dirty_embedded_ocr": "The PDF's embedded text layer contains OCR errors that corrupt addresses, links, or redaction marks.",
}


def _tokens(text: str) -> list[str]:
    return TOKEN_RE.findall(text or "")


def symbol_soup(text: str) -> bool:
    """Gibberish: long low-variety letter loops, hyphen glyph soup, or symbol-heavy tokens."""
    text = text or ""
    toks = _tokens(text)
    # A single long low-variety repeat-soup token (e.g. a logo/photo OCR loop).
    for t in toks:
        if len(t) < 20 or EMAIL_URL_RE.search(t):
            continue
        match = REPEAT_SOUP_RE.search(t)
        if match and len(match.group(0)) >= 12 and (
            len(set(t.lower())) <= 6
            or len({c for c in t.lower() if c.isalpha()}) <= 6
        ):
            return True
    # OCR logo/photo gibberish line clusters; never treat Markdown pipe tables as gibberish.
    gib_lines = 0
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s.startswith("|"):
            continue
        ltoks = s.split()
        if len(ltoks) >= 4 and (
            any(c in s for c in "\\{}€~`") or "/|" in s or "| . |" in s
        ):
            inked = sum(
                1 for t in ltoks
                if len(t) <= 2
                or not any(ch.isalnum() for ch in t)
                or any(ch in t for ch in "\\{}€~`")
            )
            if inked / len(ltoks) >= 0.50:
                gib_lines += 1
                continue
        if re.search(r"[A-Z]{2,}\.{5,}", s) and any(
            len(t) >= 4 and t.isupper() and not VOWEL_RE.search(t)
            for t in ltoks
        ):
            gib_lines += 1
    if gib_lines >= 2:
        return True
    if len(toks) < 8:
        return False
    loops = sum(1 for t in toks if len(t) >= 12 and REPEAT_SOUP_RE.search(t) and len(set(t.lower())) <= 5)
    if loops >= 2:
        return True
    if len(HYPHEN_SOUP_RE.findall(text)) >= 3:
        return True
    words = [t for t in toks if not EMAIL_URL_RE.search(t)]
    symbolic = sum(1 for t in words if len(t) >= 3 and sum(not c.isalnum() for c in t) / len(t) >= 0.5)
    nonword = sum(1 for t in words if len(t) >= 5 and t.isalpha() and not VOWEL_RE.search(t))
    return len(words) >= 30 and (symbolic + nonword) / len(words) >= 0.12


def rotated_or_garbled_table(text: str) -> bool:
    """Rotated tables OCR as runs of 1–3 character tokens (``MO} MO} VN VN``)."""
    toks = [t for t in _tokens(text) if not t.isdigit()]
    if len(toks) < 40:
        return False
    tiny = sum(1 for t in toks if len(t) <= 3 and not t.isdigit())
    if tiny / len(toks) < 0.55:
        return False
    # Calendars and short-cell schedules are legitimate; require non-dictionary shape.
    caps = sum(1 for t in toks if len(t) <= 3 and t.isupper())
    weird = sum(1 for t in toks if len(t) <= 3 and any(not c.isalnum() for c in t))
    return (caps + weird) / len(toks) >= 0.35


def glued_words(text: str, *, rescue_engine: bool) -> bool:
    """RapidOCR/Paddle drop spaces: very long alphabetic tokens, often camelCase."""
    glued = []
    for token in _tokens(text):
        if EMAIL_URL_RE.search(token):
            continue
        for part in re.split(r"[:,;，；()\[\]]+", token):
            if part and GLUED_RE.match(part):
                glued.append(part)
    camel = [t for t in glued if CAMEL_RE.search(t)]
    return len(glued) >= 3 or len(camel) >= 2 or (rescue_engine and len(glued) >= 1)


def flattened_table(text: str) -> bool:
    """Multi-column tables flattened line-by-line: many lines carrying 3+ wide-gap cells,
    or the existing column-scramble detectors from the OCR quality gate."""
    try:
        from foipop_ocr_quality_gate import (
            detect_detached_form_columns,
            has_column_scrambled_numbers,
            has_indented_orphan_table_rows,
            has_vertical_column_scramble,
        )
    except ImportError:  # pragma: no cover - script dir always on sys.path in practice
        detect_detached_form_columns = has_column_scrambled_numbers = None  # type: ignore[assignment]
        has_indented_orphan_table_rows = has_vertical_column_scramble = None  # type: ignore[assignment]
    try:
        from foipop_record_artifact import detect_whitespace_tables
    except ImportError:  # pragma: no cover - script dir always on sys.path in practice
        detect_whitespace_tables = None  # type: ignore[assignment]
    source = text or ""
    raw = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    rescued: set[int] = set()
    if detect_whitespace_tables is not None:
        try:
            for start, end, *_ in detect_whitespace_tables(source):
                rescued.update(range(int(start), int(end)))
        except Exception:
            rescued = set()
    remaining = [ln for idx, ln in enumerate(raw) if idx not in rescued]
    lines = [ln for ln in remaining if ln.strip()]
    if len(lines) >= 6:
        multi = sum(1 for ln in lines if len(WIDE_GAP_RE.findall(ln)) >= 2)
        if multi >= 4 and multi / len(lines) >= 0.15:
            return True
        # A sidebar column interleaved with body text: alpha text on both sides of a 4+ space gap.
        sidebar = sum(
            1 for ln in lines
            if SIDEBAR_GAP_RE.search(ln.strip()) and not LIST_MARKER_RE.match(ln.strip())
        )
        if sidebar >= 2 and sidebar / len(lines) >= 0.1:
            return True
        pipes = sum(1 for ln in lines if ln.count("|") >= 3)
        if pipes >= 4 and pipes / len(lines) >= 0.2:
            return True
    has_md_sep = any(
        MD_TABLE_SEP_RE.match(ln) and "-" in ln and "|" in ln
        for ln in lines
    )
    if not has_md_sep and any(ln.count("|") >= 6 and len(ln) >= 120 for ln in lines):
        return True
    if len(lines) >= 60:
        iso_dates = sum(1 for ln in lines if ISO_DATE_LINE_RE.match(ln.strip()))
        if iso_dates >= 15:
            repeated = Counter(
                ln.strip()
                for ln in lines
                if not ISO_DATE_LINE_RE.match(ln.strip()) and 4 <= len(ln.strip()) <= 35
            )
            if any(count >= 15 for count in repeated.values()):
                return True
    remaining_text = "\n".join(remaining)
    if has_column_scrambled_numbers is not None:
        if has_column_scrambled_numbers(remaining_text) or has_vertical_column_scramble(remaining_text):
            return True
        if has_indented_orphan_table_rows(remaining_text) or detect_detached_form_columns(remaining_text):
            return True
    return False


def clipped_letters(text: str) -> bool:
    """Clipped glyphs: many line-initial lowercase fragments or split single letters."""
    text = text or ""
    # Embedded OCR split words paired with mid-word tilde corruption (e.g. NOVAS~TIA + Mobi le:).
    if LONG_GLUED_TILDE_RE.search(text) and SPLIT_WORD_PAIR_RE.search(text):
        return True
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 10:
        return False
    # Wrapped prose lines legitimately start lowercase; clipped cells are short label lines.
    short = [ln.split() for ln in lines if len(ln.split()) <= 3]
    frag = sum(1 for toks in short if toks[0][:1].islower() and toks[0].isalpha() and len(toks[0]) >= 3)
    split = len(re.findall(r"(?:\b[A-Za-z] ){4,}", text))
    return (frag >= 5 and frag / len(lines) >= 0.35) or split >= 3


def broken_sentence_gaps(text: str, *, columns: bool = False) -> bool:
    """A sentence is broken by a wide blank, so the text layer cannot be read straight.

    PDF redaction strips text out of the content stream, leaving a long whitespace run in
    the middle of a sentence (``deliver to               and his lawyer``); a column read out
    of order leaves the same mark, and the reader cannot tell them apart from the text alone.
    Tables, letterheads and multi-column forms carry wide gaps too, so a hit needs sentence
    shape (the blank follows a lowercase word and is followed by lowercase prose or sentence
    punctuation) and the page must not be a column layout: ``columns`` is the page's
    flattened-table verdict, and gapped lines whose right-hand text restarts at one offset
    are columns rather than a broken sentence.
    """
    if columns:
        return False
    broken: list[int] = []
    previous_nonblank = ""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        for match in SENTENCE_GAP_RE.finditer(line):
            if not _broken_sentence(line, match, previous=previous_nonblank):
                continue
            broken.append(match.end())
            break  # one broken sentence per line
        previous_nonblank = stripped
    if len(broken) < SENTENCE_GAP_MIN_LINES:
        return False
    return not _aligned_right_column(broken)


def _broken_sentence(line: str, match: re.Match[str], previous: str | None = None) -> bool:
    """The blank splits a sentence: lowercase words either side, or punctuation right after."""
    before = line[: match.start()].rstrip()
    after = line[match.end():].lstrip()
    if not after:
        return False
    before_toks = before.split()
    after_toks = after.split()
    if len(before_toks) >= SENTENCE_GAP_MIN_SIDE_WORDS and len(after_toks) >= SENTENCE_GAP_MIN_SIDE_WORDS:
        word = before.rsplit(None, 1)[-1]
        if word.isalpha() and word.islower() and len(word) >= 2:
            return after[0].islower() or after[0] in SENTENCE_FOLLOW_CHARS
    # Wrapped continuation line: 1-2 lowercase words, blank, then sentence punctuation or prose,
    # directly after a line that is still mid-sentence.
    if 1 <= len(before_toks) <= 2 and all(t.isalpha() and t.islower() for t in before_toks):
        wrapped_ok = after[0] == "." or (after[0].islower() and len(after_toks) >= 4)
        if wrapped_ok and previous:
            prev = previous.rstrip()
            if len(prev.split()) >= 4 and not prev.endswith((".", "!", "?")):
                return True
    return False


def _aligned_right_column(right_starts: list[int]) -> bool:
    """Most broken sentences restart their right-hand text at one offset: a column layout.

    A column keeps the next column at a fixed offset; words cut out of a sentence leave the
    rest of the sentence wherever the cut ended.
    """
    if len(right_starts) < 3:
        return False
    ordered = sorted(right_starts)
    aligned = run = 1
    for previous, current in zip(ordered, ordered[1:]):
        run = run + 1 if current - previous <= 1 else 1
        aligned = max(aligned, run)
    return aligned / len(right_starts) >= SENTENCE_GAP_ALIGNED_SHARE


def blank_identity_fields(text: str) -> bool:
    """Redacted form values leave label-only lines (``From:``, ``Phone:``, ``Email:``).

    A label counts only when the field has no value: the next non-blank line is another
    field or the end of the page. A form whose every value sits on the line below the label
    is a filled form read vertically, not a redacted one.
    """
    lines = [ln.strip() for ln in (text or "").splitlines()]
    labels = set()
    for index, line in enumerate(lines):
        match = LONE_LABEL_RE.match(line)
        if not match:
            continue
        following = next((later for later in lines[index + 1:] if later), "")
        if following and not FIELD_LINE_RE.match(following):
            continue
        labels.add(match.group(1).strip().lower())
    if len(labels) >= BLANK_FIELD_MIN_LABELS and len(labels & IDENTITY_FIELDS) >= BLANK_FIELD_MIN_IDENTITY:
        return True
    return _blank_body_email(text or "")


def _blank_body_email(text: str) -> bool:
    """An email header block with a blank From:/To: and almost no body left."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = EMAIL_HEADER_FIELD_RE.match(line)
        if not match or match.group(1).lower() != "from":
            continue
        headers: list[tuple[str, str]] = []
        cursor = index
        while cursor < len(lines):
            field_match = EMAIL_HEADER_FIELD_RE.match(lines[cursor])
            if not field_match:
                break
            headers.append((field_match.group(1).lower(), field_match.group(2).strip()))
            cursor += 1
        labels = {label for label, _ in headers}
        if "from" not in labels or len(labels & EMAIL_HEADER_OTHER_FIELDS) < 2:
            continue
        values: dict[str, list[str]] = {}
        for label, value in headers:
            values.setdefault(label, []).append(value)
        from_blank = any(value == "" for value in values.get("from", []))
        to_blank = bool(values.get("to")) and any(value == "" for value in values.get("to", []))
        if not (from_blank or to_blank):
            continue
        remainder = "\n".join(lines[cursor:])
        remainder = re.sub(r"Intended for Public Use", " ", remainder, flags=re.IGNORECASE)
        remainder = re.sub(r"(?m)^\s*\d+\s*$", " ", remainder)
        if len(re.findall(r"[A-Za-z]+", remainder)) <= 5:
            return True
    return False


def mostly_redacted_text(text: str, *, redaction_count: int) -> bool:
    """A stub page text beside real redaction geometry: only the scan shows the page."""
    text = text or ""
    if (
        redaction_count > 0
        and len(_tokens(text)) <= STUB_MAX_WORDS
        and bool(EXEMPTION_CODE_RE.search(text))
    ):
        return True
    body_lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if EMAIL_HEADER_LINE_RE.match(line):
            continue
        if re.fullmatch(r"[-_*]{3,}", line):
            continue
        if re.fullmatch(r"\d+", line):
            continue
        if re.fullmatch(r"Intended for Public Use", line, re.IGNORECASE):
            continue
        body_lines.append(line)
    if not body_lines:
        return False
    red_lines = [line for line in body_lines if MOSTLY_REDACTED_LINE_RE.match(line)]
    if len(red_lines) < 3 or len(red_lines) / len(body_lines) < 0.40:
        return False
    redacted_set = set(red_lines)
    non_red_words = _tokens(" ".join(line for line in body_lines if line not in redacted_set))
    if len(non_red_words) > 25:
        return False
    return redaction_count > 0 or len(red_lines) >= 4


def corrupted_exemption_code(text: str) -> bool:
    """OCR-corrupted FOIPOP exemption codes (``[4(1)]``, ``l4(1)``, ``damage201)``)."""
    text = text or ""
    if re.search(r"\[\s*[2-9]\s*\(\s*[1-9]\s*\)\s*\]", text):
        return True
    if re.search(r"(?<![A-Za-z0-9])[Il|]\s*[2-9]\s*\(\s*[1-9]\s*\)", text):
        return True
    if re.search(r"[a-z]{3,}(?:1[2-9]|2[01])1\)", text):
        return True
    if re.search(r"[a-z]{3,}(?:1[2-9]|2[01])\(\d[a-z]?\)", text):
        return True
    if re.search(
        r"(?<![A-Za-z0-9])[0-9Il|]{1,2}\s*(?:\(\s*\d[a-z]?\s*\}|\{\s*\d[a-z]?\s*\))",
        text,
    ):
        return True
    if re.search(r"(?m)^\s*[1Il|](?:1[2-9]|2[01])\s*\(\s*\d[a-z]?\s*\)\s*$", text):
        return True
    return False


def _has_nonblank_code(region: Mapping[str, Any]) -> bool:
    codes = region.get("codes") or []
    return any(code is not None and str(code).strip() for code in codes)


def unrepresented_redaction_regions(
    text: str,
    kept_redactions: Iterable[Mapping[str, Any]],
) -> bool:
    """Real redaction geometry exists but the text has neither a code nor a redaction word."""
    regions = list(kept_redactions)
    if not regions:
        return False
    total_area = sum(redaction_bbox_area(region.get("bbox")) for region in regions)
    has_geometry = total_area >= 0.04 or any(_has_nonblank_code(region) for region in regions)
    if not has_geometry:
        return False
    text = text or ""
    if not re.search(r"\[\s*redact(?:ed|ion)\b[^\]]*\]", text, re.IGNORECASE) and any(
        _has_nonblank_code(region)
        and redaction_bbox_area(region.get("bbox")) > 0
        for region in regions
    ):
        return True
    return not EXEMPTION_CODE_RE.search(text) and not REDACTION_WORD_RE.search(text)


def _non_boilerplate_alpha_word_count(text: str) -> int:
    words = re.findall(r"[A-Za-z]+", text or "")
    return sum(1 for word in words if word.lower() not in BOILERPLATE_ALPHA_WORDS)


def redacted_addressee_block(
    text: str,
    *,
    has_images: int | None = 0,
    kept_redactions: Iterable[Mapping[str, Any]] = (),
) -> bool:
    """FOIPOP decision letter whose applicant address was blanked or covered by a box."""
    text = text or ""
    regions = list(kept_redactions)
    explicit_placeholder = bool(
        re.search(r"\[\s*redact(?:ed|ion)\b[^\]]*\]", text, re.IGNORECASE)
    )
    cover_letter = bool(
        re.search(
            r"Freedom\s+of\s+Information\s+and\s+Protection\s+of\s+Privacy"
            r"|You are entitled to part of",
            text,
            re.IGNORECASE,
        )
    )
    uncoded_filled = any(
        not _has_nonblank_code(region)
        and str(region.get("redaction_kind") or "") in FILLED_KINDS
        for region in regions
    )
    if not explicit_placeholder and (has_images == 1 or uncoded_filled) and cover_letter:
        if re.search(r"(?m)^\s*Dear(?:\s*:|\s*$)", text) and re.search(
            r"\b(?:Section|Subsection|Clause)\s+(?:1[2-9]|2[01])\b"
            r"|\bs\.\s*(?:1[2-9]|2[01])\b",
            text,
            re.IGNORECASE,
        ):
            return True
    if (
        has_images == 1
        and (not regions or uncoded_filled)
        and not explicit_placeholder
        and re.search(
            r"(?m)^\s*Page\s+2\s*\n(?:[ \t]*\n)+"
            r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
            r"\s+\d{1,2},\s+20\d{2}\b",
            text,
        )
        and re.search(
            r"further assistance regarding this application"
            r"|de-identified copy of this disclosure letter"
            r"|Sincerely,\s*\n",
            text,
            re.IGNORECASE,
        )
    ):
        return True
    if has_images != 1 or regions:
        return False
    if not re.search(
        r"Freedom\s+of\s+Information\s+and\s+Protection\s+of\s+Privacy", text
    ):
        return False
    if not re.search(r"Re:.*20\d{2}-\d{4,6}-", text):
        return False
    if REDACTION_WORD_RE.search(text):
        return False
    return bool(
        re.search(
            r"(?m)^[ \t]*(?:January|February|March|April|May|June|July|August|September|October|November|December)"
            r"[ \t]+\d{1,2},[ \t]+\d{4}[ \t]*\n(?:[ \t]*\n){3,}[ \t]*Re:",
            text,
        )
    )


def dense_ocr_table_wall(
    text: str,
    *,
    text_source: str | None = None,
    low_conf_fraction: float | None = None,
) -> bool:
    """A <=3-line wall of OCR text with impossible dates or very low confidence."""
    text = text or ""
    nonblank_lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(nonblank_lines) > 3 or len(text) < 600 or len(_tokens(text)) < 100:
        return False
    if len(IMPOSSIBLE_DATE_RE.findall(text)) >= 2:
        return True
    return bool(
        text_source == "ocr"
        and low_conf_fraction is not None
        and low_conf_fraction >= 0.50
    )


def visual_page_sparse_ocr(
    text: str,
    *,
    text_source: str | None = None,
    has_images: int | None = 0,
    has_figure: int | None = 0,
    needs_vision_pass: int | None = 0,
) -> bool:
    """Legacy ``ocr`` captured almost nothing from a visual figure page."""
    text = text or ""
    if (
        (text_source or "") != "ocr"
        or has_images != 1
        or has_figure != 1
        or needs_vision_pass != 1
        or "[Image:" in text
    ):
        return False
    words = _non_boilerplate_alpha_word_count(text)
    return 1 <= words <= 25


def hybrid_pdf_sparse_overlay(
    text: str,
    *,
    text_source: str | None = None,
    has_images: int | None = 0,
    has_figure: int | None = 0,
    needs_vision_pass: int | None = 0,
) -> bool:
    """A PDF page that is mostly an image whose embedded text is only overlay stamps."""
    del has_figure  # kept for symmetric call signature with visual_page_sparse_ocr
    text = text or ""
    if (
        (text_source or "") != "embedded_text"
        or has_images != 1
        or needs_vision_pass != 1
        or "[Image:" in text
    ):
        return False
    if len(_tokens(text)) > 30:
        return False
    words = _non_boilerplate_alpha_word_count(text)
    return 1 <= words <= 25


def dirty_embedded_ocr(
    text: str,
    *,
    text_source: str | None = None,
    has_images: int | None = 0,
) -> bool:
    """Embedded PDF text that is actually dirty OCR (broken URLs or email domains)."""
    text = text or ""
    if (text_source or "") != "embedded_text" or has_images != 1:
        return False
    if re.search(r"https?[ \t]*;[ \t]*/[ \t]*/", text, re.IGNORECASE):
        return True
    if re.search(r"https?://\S+[ \t]+\.[ \t]*(?:ca|com|org|net|gov)\b", text, re.IGNORECASE):
        return True
    if re.search(
        r"@[A-Za-z0-9._-]+[ \t]+[A-Za-z]{1,2}[ \t]*\.[ \t]*(?:ca|com|org|net|gov)\b",
        text,
        re.IGNORECASE,
    ):
        return True
    if re.search(
        r"\b(?:novascotia|gmail|hotmail|outlook|yahoo)[ \t]+\.[ \t]*(?:ca|com)\b",
        text,
        re.IGNORECASE,
    ):
        return True
    return False


def split_bullet_structure(text: str) -> bool:
    """Three or more mid-sentence bullet lines whose continuation is wrapped on the next line."""
    lines = (text or "").splitlines()
    count = 0
    for index, line in enumerate(lines):
        if not BULLET_LINE_RE.match(line):
            continue
        stripped = line.rstrip()
        if not stripped or stripped[-1] in ".!?:;)":
            continue
        if index + 1 >= len(lines):
            continue
        if BULLET_WRAPPED_CONTINUATION_RE.match(lines[index + 1]):
            count += 1
            if count >= 3:
                return True
    return False


def is_statutory_boilerplate_only(text: str) -> bool:
    """Unredacted FOIPOP statutory boilerplate letter: codes are only section definitions."""
    text = text or ""
    if not any(pattern.search(text) for pattern in STATUTORY_BOILERPLATE_RES):
        return False
    if COVER_ADDRESSEE_RE.search(text):
        return False
    without_phrase = text.replace(SEVERED_EXEMPTION_PHRASE, "")
    if REDACTION_WORD_RE.search(without_phrase):
        return False
    for match in EXEMPTION_CODE_RE.finditer(text):
        clause = re.compile(
            re.escape(match.group(0)) + STATUTORY_DEFINITION_TAIL,
            re.IGNORECASE,
        )
        if not clause.match(text[match.start():]):
            return False
    return True


def table_cell_glyphs(text: str) -> bool:
    """Table cells the text reader turned into glyph soup (``—C—Cs—C—idCS``)."""
    toks = _tokens(text)
    soup = sum(1 for t in toks if _garbled_token(t))
    return soup >= max(TABLE_GLYPH_MIN_TOKENS, int(len(toks) * TABLE_GLYPH_MIN_SHARE))


def _garbled_token(token: str) -> bool:
    """A token the text reader mangled: glyph runs inside it, or marks glued to one letter.

    Two shapes separate damage from ordinary typography, and both are needed:

    * a run of two or more marks between letters *inside* the token (``—“‘``, ``'“``), which
      no word carries, while quoted acronyms ``(“DMAH”)``, Markdown ``**From:**``/``years**,``
      and CSV cells ``"1,234"`` keep their marks at the edges or beside punctuation;
    * two marks (other than apostrophes) sitting next to a single letter
      (``—C—Cs—C—idCS``), while a dash between words is typography
      (``Federal–Provincial–Territorial``, ``King's–Hants``, ``don’t—it’s``) and an elided
      word has no such mark (``Mi'kma'ki``, ``Ke'aknutma'tinej``).
    """
    if token.isalpha() or len(token) < 6 or sum(c.isalpha() for c in token) < 3:
        return False
    for run in SOUP_RUN_RE.finditer(token):
        if run.start() > 0 and run.end() < len(token):
            if token[run.start() - 1].isalnum() and token[run.end()].isalnum():
                return True
    fragmented = 0
    for i, char in enumerate(token):
        if char not in DAMAGE_GLYPHS or i == 0 or i == len(token) - 1:
            continue
        if not (token[i - 1].isalnum() and token[i + 1].isalnum()):
            continue
        left_single = i - 2 < 0 or not _word_char(token[i - 2])
        right_single = i + 2 >= len(token) or not _word_char(token[i + 2])
        if left_single or right_single:
            fragmented += 1
            if fragmented >= 2:
                return True
    return False


def _word_char(char: str) -> bool:
    """Letters, digits and apostrophes read as part of the word around a mark."""
    return char.isalnum() or char in APOSTROPHE_GLYPHS


def quality_note(warnings: Iterable[str]) -> str | None:
    """Join the plain-language notes for ``warnings``, staying inside the renderer's limit.

    Redaction warnings lead (stable sort), so a page with many OCR warnings still tells the
    reader that redacted areas may be missing.
    """
    note = ""
    for warning in sorted(warnings, key=lambda w: w not in NOTE_PRIORITY):
        text = QUALITY_NOTES.get(warning)
        if not text:
            continue
        candidate = f"{note} {text}".strip()
        if len(candidate) > NOTE_MAX_CHARS:
            break
        note = candidate
    return note or None


def is_raw_ocr(text_source: str | None) -> bool:
    src = (text_source or "").lower()
    return src.startswith(RAW_OCR_PREFIXES)


def is_vlm_ocr(text_source: str | None) -> bool:
    src = (text_source or "").lower()
    return src.startswith(VLM_OCR_PREFIXES)


def is_rescue_engine(text_source: str | None) -> bool:
    return is_raw_ocr(text_source) or is_vlm_ocr(text_source)


def _normalized_bbox(bbox: Any) -> tuple[float, float, float, float] | None:
    try:
        if isinstance(bbox, Mapping):
            if {"x0", "y0", "x1", "y1"} <= set(bbox):
                x0, y0, x1, y1 = (float(bbox[k]) for k in ("x0", "y0", "x1", "y1"))
            else:
                x0, y0 = float(bbox["x"]), float(bbox["y"])
                x1, y1 = x0 + float(bbox["w"]), y0 + float(bbox["h"])
        elif isinstance(bbox, (list, tuple)) and len(bbox) == 4:
            x0, y0, x1, y1 = (float(v) for v in bbox)
        else:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    if min(x0, y0, x1, y1) < 0 or max(x0, y0, x1, y1) > 1.0:
        return None
    if x1 < x0 or y1 < y0:
        return None
    return x0, y0, x1, y1


def redaction_bbox_area(bbox: Any) -> float:
    """Normalized page-area share of a bbox; 0.0 when it is not a normalized box."""
    box = _normalized_bbox(bbox)
    if box is None:
        return 0.0
    x0, y0, x1, y1 = box
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def fabricated_redaction(
    region: Mapping[str, Any],
    *,
    page_text: str | None = None,
    page_redaction_count: int | None = None,
) -> bool:
    """An uncoded outlined frame or decorative slide banner is not a real redaction."""
    kind = str(region.get("redaction_kind") or "")
    if _has_nonblank_code(region) or str(region.get("visible_marker_text") or "").strip():
        return False
    # Canonical raw_json says "outlined"; foipop_redaction_artifacts says "outlined_box".
    if kind in OUTLINED_KINDS:
        return redaction_bbox_area(region.get("bbox")) >= FABRICATED_MIN_AREA
    if kind not in FILLED_KINDS:
        return False
    box = _normalized_bbox(region.get("bbox"))
    if box is None:
        return False
    x0, y0, x1, y1 = box
    width = x1 - x0
    height = y1 - y0
    if (
        width < 0.75
        or not (0.04 <= height <= 0.16)
        or height <= 0
        or width / height < 5.0
        or abs(x0 - (1.0 - x1)) > 0.06
        or y0 > 0.25
        or y1 > 0.35
    ):
        return False
    if page_redaction_count is not None and page_redaction_count != 1:
        return False
    if page_text is not None:
        if EXEMPTION_CODE_RE.search(page_text) or REDACTION_WORD_RE.search(page_text):
            return False
        if _non_boilerplate_alpha_word_count(page_text) < 10:
            return False
    return True


def assess_page(
    text: str | None,
    *,
    text_source: str | None = None,
    redactions: Iterable[Mapping[str, Any]] = (),
    has_images: int | None = 0,
    has_figure: int | None = 0,
    needs_vision_pass: int | None = 0,
    mean_conf: float | None = None,
    low_conf_fraction: float | None = None,
) -> dict[str, Any]:
    """Badge-honesty verdict for one page. Pure and deterministic.

    A page earns a top badge ("high machine confidence", "passed automatic checks")
    only on positive evidence: born-digital PDF text (``embedded_text`` on a page with
    no images or figures and no vision-pass flag) with every detector clear and no
    unmarked redaction. Everything else is capped; caps never upgrade a page.
    """
    del mean_conf  # accepted page metadata; reserved for callers and future detectors
    text = text or ""
    rescue = is_rescue_engine(text_source)
    reds = list(redactions)
    fabricated_flags = [
        fabricated_redaction(r, page_text=text, page_redaction_count=len(reds))
        for r in reds
    ]
    fabricated = [r for r, flag in zip(reds, fabricated_flags) if flag]
    kept = [r for r, flag in zip(reds, fabricated_flags) if not flag]
    cited = bool(EXEMPTION_CODE_RE.search(text)) or bool(REDACTION_WORD_RE.search(text))
    flattened = flattened_table(text)
    detectors = {
        "symbol_soup": symbol_soup(text),
        "rotated_or_garbled_table": rotated_or_garbled_table(text),
        "glued_words": glued_words(text, rescue_engine=rescue),
        "flattened_table": flattened,
        "clipped_letters": clipped_letters(text),
        "table_cell_glyphs": table_cell_glyphs(text),
        "broken_sentence_gaps": broken_sentence_gaps(text, columns=flattened),
        "blank_identity_fields": blank_identity_fields(text),
        "mostly_redacted_text": mostly_redacted_text(text, redaction_count=len(kept)),
        "corrupted_exemption_code": corrupted_exemption_code(text),
        "unrepresented_redaction_regions": unrepresented_redaction_regions(text, kept),
        "redacted_addressee_block": redacted_addressee_block(
            text, has_images=has_images, kept_redactions=kept
        ),
        "dense_ocr_table_wall": dense_ocr_table_wall(
            text, text_source=text_source, low_conf_fraction=low_conf_fraction
        ),
        "visual_page_sparse_ocr": visual_page_sparse_ocr(
            text,
            text_source=text_source,
            has_images=has_images,
            has_figure=has_figure,
            needs_vision_pass=needs_vision_pass,
        ),
        "split_bullet_structure": split_bullet_structure(text),
        "hybrid_pdf_sparse_overlay": hybrid_pdf_sparse_overlay(
            text,
            text_source=text_source,
            has_images=has_images,
            has_figure=has_figure,
            needs_vision_pass=needs_vision_pass,
        ),
        "dirty_embedded_ocr": dirty_embedded_ocr(
            text, text_source=text_source, has_images=has_images
        ),
    }
    omission = cited and not kept and not is_statutory_boilerplate_only(text)
    hits = [k for k, v in detectors.items() if v]
    warnings = list(hits)
    if omission:
        warnings.append("redaction_omission")
    if fabricated:
        warnings.append("fabricated_redaction")
    born_digital = (
        (text_source or "") == "embedded_text"
        and has_images == 0
        and has_figure == 0
        and not needs_vision_pass
    )
    garbled = (
        bool(set(warnings) & WEAK_OCR_WARNINGS)
        or is_raw_ocr(text_source)
        or (
            low_conf_fraction is not None
            and low_conf_fraction >= 0.30
            and (text_source or "") != "embedded_text"
        )
    )
    if garbled and not (set(warnings) & WEAK_OCR_WARNINGS):
        warnings.append("weak_ocr")
    clean = born_digital and not warnings
    if garbled:
        ocr_quality_cap: str | None = "weak_ocr"
    elif warnings or is_vlm_ocr(text_source):
        ocr_quality_cap = "usable_ocr"
    else:
        ocr_quality_cap = None
    if clean:
        confidence_cap: str | None = None
    elif (
        garbled
        or set(warnings) & GARBLE_WARNINGS
        or "broken_sentence_gaps" in warnings
        or "blank_identity_fields" in warnings
        or "mostly_redacted_text" in warnings
        or "corrupted_exemption_code" in warnings
        or "unrepresented_redaction_regions" in warnings
        or "hybrid_pdf_sparse_overlay" in warnings
    ):
        confidence_cap = "low"
    else:
        confidence_cap = "medium"
    prefer_scan_default = (
        bool(set(warnings) & SCAN_DEFAULT_WARNINGS)
        or garbled
        or (omission and not born_digital)
    )
    return {
        "version": VERSION,
        "detectors": detectors,
        "warnings": warnings,
        "born_digital": born_digital,
        "earns_top_badge": clean,
        "redaction_omission": omission,
        "fabricated_redaction_count": len(fabricated),
        "fabricated_redactions": fabricated,
        "prefer_scan_default": prefer_scan_default,
        "quality_note": quality_note(warnings),
        # Caps never upgrade: callers take the lower of (existing, cap).
        "ocr_quality_cap": ocr_quality_cap,
        "confidence_cap": confidence_cap,
        "review_status_cap": None if clean else "candidate",
    }


OCR_ORDER = ["unusable_ocr", "weak_ocr", "usable_ocr", "good_ocr", "embedded_exact"]
CONF_ORDER = ["unknown", "low", "medium", "high"]


def cap(value: str, ceiling: str | None, order: list[str]) -> str:
    """Return the lower of ``value`` and ``ceiling`` in ``order``; unknown values pass."""
    if ceiling is None or value not in order:
        return value
    return value if order.index(value) <= order.index(ceiling) else ceiling


def cap_review_status(value: str | None, ceiling: str | None) -> str | None:
    """``validated`` renders as "passed automatic checks"; only a clean page keeps it."""
    if ceiling is None or value != "validated":
        return value
    return ceiling


def badge_claims(ocr_quality: str, confidence_bucket: str, review_status: str | None = None) -> list[str]:
    """Badge phrases the public reader would show for these facets (mirrors render.ts labels)."""
    claims = []
    if ocr_quality in {"embedded_exact", "good_ocr"}:
        claims.append("high confidence")
    if ocr_quality == "usable_ocr":
        claims.append("mostly readable")
    if confidence_bucket == "high":
        claims.append("high machine confidence")
    if review_status == "validated":
        claims.append("passed automatic checks")
    return claims
