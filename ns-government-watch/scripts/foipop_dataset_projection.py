"""Deterministic dataset heading, spliced-table and classification guards (#188).

Public dataset views must never promote a VLM chart/image description or a raw slide
metric callout into a dataset ``<h1>``, must keep disconnected Markdown tables separate,
and must never stamp a spliced 2-in-1 table as clean or invert a clean summary table to
"page description". These helpers are pure, stdlib-only and deterministic; they never
drop or silently rewrite a source record.
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Iterable, Sequence
from typing import Any


_IMAGE_ALT_PREFIX_RE = re.compile(
    r"^\s*(?:\[?\s*(?:image|logo|chart|figure|graph|photo|photograph|diagram|map|"
    r"seal|signature|icon|graphic|illustration|redacted|stamp)\s*"
    r"(?:\d+[a-z]?\s*)?[:\]-]|!\[)",
    re.IGNORECASE,
)

_CHART_DESCRIPTION_RE = re.compile(
    r"^\s*(?:a|an|the)\s+"
    r"(?:(?:2d|3d|stacked|horizontal|vertical|grouped|clustered|coloured|colored|"
    r"detailed|simple|labelled|labeled)\s+){0,3}"
    r"(?:pie|bar|line|area|scatter|donut|doughnut|column|flow|timeline|"
    r"org(?:anization(?:al)?)?)\s+"
    r"(?:chart|graph|diagram|infographic|plot|map|timeline)\b",
    re.IGNORECASE,
)

_VLM_ACTION_RE = re.compile(
    r"^\s*(?:this|the)\s+"
    r"(?:image|figure|chart|graph|diagram|infographic|photograph|photo|map|"
    r"illustration|visual|graphic|slide)\s+"
    r"(?:shows|illustrates|depicts|displays|presents|consists|is\s+divided|"
    r"contains|compares|highlights|outlines)\b",
    re.IGNORECASE,
)

_EXEMPTION_CODE_RE = re.compile(
    r"^(?:s\.?\s*)?\(?(?:1[2-9]|2[0-9]|3[01])\(\d[a-z]?\)(?:\([a-z]{1,4}\))*\)?$",
    re.IGNORECASE,
)

_NUMERIC_CELL_RE = re.compile(r"^[\s$€£]*[-+(]?\s*\d[\d,.\s]*%?\)?$")
_METRIC_PAIR_RE = re.compile(r"^[^:]{1,80}:\s*(?:[\$€£]\s*)?[-+]?\d", re.IGNORECASE)
_METRIC_LABEL_START_RE = re.compile(
    r"^(?:avg|average|total|min|max|median|budget|cost|revenue|expense)\b[^:]{0,40}:\s*\$",
    re.IGNORECASE,
)

_GENERIC_SECTION_BOILERPLATE = frozenset(
    {
        "additional information",
        "budget highlights",
        "key facts & figures",
        "key facts and figures",
    }
)
_STAMP_LINES = frozenset(
    {
        "intended for public use",
        "not responsive",
        "for internal use only",
        "confidential advice",
        "draft",
        "confidential",
    }
)

_SUBSET_WARNING_ALLOWED = frozenset({"contains_redacted_cells"})

_BI_FILTER_PREFIX_RE = re.compile(
    r"^\s*(?:suppress\s+items|suppress\s+(?:items|zeros?|nulls?)\b|"
    r"filter(?:s)?\s*:|prompt\s+values?\s*:|report\s+filters?\s*:|parameters?\s*:)",
    re.IGNORECASE,
)
_BI_FILTER_CLAUSE_RE = re.compile(
    r"\btotal\s+is\s+null\s+or\s+zero\b|\bsuppress\s+(?:items|zeros?|nulls?)\b",
    re.IGNORECASE,
)
_BARE_REQUEST_ID_RE = re.compile(
    r"^\s*(?:(?:request|file)\s*(?:#|no\.?|number)?\s*:?\s*)?"
    r"20\d{2}-\d{4,6}-[A-Za-z]{2,8}(?:\s*/\s*[A-Za-z0-9-]+)?\s*$",
    re.IGNORECASE,
)
_SYNTHETIC_PLACEHOLDER_RE = re.compile(r"^\s*col_\d+\s*$", re.IGNORECASE)
_COLUMN_N_PLACEHOLDER_RE = re.compile(r"^\s*column[_\s]?\d+\s*$", re.IGNORECASE)
_GENERIC_PLACEHOLDER_RE = re.compile(
    r"^\s*(?:col_\d+|column[_\s]?\d+)\s*$", re.IGNORECASE
)
_YEAR_CELL_RE = re.compile(r"^(?:19|20)\d{2}(?:[-/]\d{2,4})?$")
_SHIFT_PERIOD_LABEL_RE = re.compile(
    r"\b(?:year|yr|fy|fiscal|period|date|month|quarter|term|session|calendar)\b",
    re.IGNORECASE,
)


def _strip_bold_italic(text: str) -> str:
    return str(text or "").replace("**", "").replace("__", "")


def is_vlm_image_description(text: str) -> bool:
    """Return True for bracketed image alt-text or prose VLM chart/figure descriptions."""
    value = str(text or "")
    if not value.strip():
        return False
    if _IMAGE_ALT_PREFIX_RE.match(value):
        return True
    if _CHART_DESCRIPTION_RE.match(value):
        return True
    if _VLM_ACTION_RE.match(value):
        return True
    return False


def _metric_pair_segments(text: str, separator_re: re.Pattern[str]) -> list[str]:
    parts = [part.strip() for part in separator_re.split(text.strip()) if part.strip()]
    return parts


def _count_metric_pairs(text: str, separator_re: re.Pattern[str]) -> int:
    segments = _metric_pair_segments(text, separator_re)
    return sum(1 for segment in segments if _METRIC_PAIR_RE.match(segment))


def is_raw_metric_callout(text: str) -> bool:
    """Return True for raw slide metric callouts such as ``Avg Cost per Class: $169,400``."""
    cleaned = _strip_bold_italic(text).strip()
    cleaned = re.sub(r"^\s*(?:[-*•]\s+)+", "", cleaned).strip()
    if not cleaned:
        return False

    if "$" in cleaned:
        if len(re.findall(r"\$\s*\d", cleaned)) >= 2:
            return True
        if _METRIC_LABEL_START_RE.match(cleaned):
            return True
        # 2+ Label: Value pairs separated by 2+ spaces or pipes.
        separated = re.compile(r"\s{2,}|\s*\|\s*")
        if _count_metric_pairs(cleaned, separated) >= 2:
            return True

    # 2+ Label: <number/$/%> callout pairs on one line separated by 3+ spaces.
    wide = re.compile(r"\s{3,}")
    if _count_metric_pairs(cleaned, wide) >= 2:
        return True
    return False


def _truncate_word_boundary(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    budget = max_chars - 1
    if budget <= 0:
        return "…"[:max_chars]
    cut = text[:budget]
    next_char = text[budget : budget + 1]
    if cut and next_char and not next_char.isspace() and not cut[-1].isspace():
        last_space = cut.rfind(" ")
        if last_space > 0:
            cut = cut[:last_space]
    cut = cut.rstrip(" \t,;:|/-–—")
    if not cut:
        cut = text[:budget]
    return cut + "…"


def clean_heading_text(text: str, *, max_chars: int = 75) -> str:
    """Strip heading/bold Markdown and punctuation, collapse whitespace, truncate cleanly."""
    value = str(text or "").replace("\u00a0", " ")
    value = re.sub(r"^\s{0,3}#{1,6}\s+(?!(?i:of)\b)", "", value)
    value = re.sub(r"^\s{0,3}#{1,6}\s*$", "", value)
    value = re.sub(r"\s+#{1,6}\s*$", "", value)
    value = value.replace("**", "").replace("__", "")
    value = re.sub(r"^\s*(?:>\s*)+", "", value)
    value = re.sub(r"^\s*(?:[-*•]\s+)", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    value = value.strip("|").strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1].strip()
    value = re.sub(r"^[\s>*_\-:;,|]+", "", value)
    value = re.sub(r"[\s#*_|:;,\-.]+$", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    if not value:
        return ""
    if max_chars is not None and len(value) > max_chars:
        value = _truncate_word_boundary(value, max_chars)
    return value


def _is_exemption_code(text: str) -> bool:
    candidate = str(text or "").strip().strip(" .:;,")
    return bool(_EXEMPTION_CODE_RE.fullmatch(candidate))


def _is_bare_numeric(text: str) -> bool:
    return bool(re.fullmatch(r"[-+]?[\d,.\s%$]+", str(text or "").strip()))


def _heading_check_text(text: str) -> str:
    value = str(text or "").replace("\u00a0", " ")
    value = re.sub(r"^\s{0,3}#{1,6}\s+(?!(?i:of)\b)", "", value)
    value = re.sub(r"^\s{0,3}#{1,6}\s*$", "", value)
    value = re.sub(r"\s+#{1,6}\s*$", "", value)
    value = value.replace("**", "").replace("__", "")
    value = re.sub(r"^\s*(?:[-*•]\s+)", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def is_bi_filter_string(text: str) -> bool:
    """Return True for Cognos/BI filter prompt strings that are never dataset titles."""
    raw = str(text or "").replace("\u00a0", " ")
    stripped = _heading_check_text(raw)
    for candidate in (raw, stripped):
        value = candidate.strip()
        if not value:
            continue
        if _BI_FILTER_PREFIX_RE.match(value):
            return True
        if _BI_FILTER_CLAUSE_RE.search(value):
            return True
    return False


def is_bare_request_id(text: str) -> bool:
    """Return True for a bare FOIPOP request/file ID such as ``2024-02080-HEA``."""
    raw = str(text or "").replace("\u00a0", " ")
    stripped = _heading_check_text(raw)
    for candidate in (raw, stripped):
        if candidate and _BARE_REQUEST_ID_RE.fullmatch(candidate):
            return True
    return False


def is_usable_dataset_heading(text: str) -> bool:
    """Return True when ``text`` is a printed heading safe to publish as a dataset title."""
    raw = str(text or "").replace("\u00a0", " ")
    if not raw.strip():
        return False
    if re.fullmatch(r"\s*[\-–—_=*|.]+\s*", raw):
        return False
    if len(re.findall(r"[ \t]{3,}", raw)) >= 2:
        return False

    stripped = _heading_check_text(raw)
    if len(stripped) < 4:
        return False
    if is_vlm_image_description(raw) or is_vlm_image_description(stripped):
        return False
    if is_raw_metric_callout(raw) or is_raw_metric_callout(stripped):
        return False
    if is_bi_filter_string(raw) or is_bi_filter_string(stripped):
        return False
    if is_bare_request_id(raw) or is_bare_request_id(stripped):
        return False

    lowered = stripped.lower().strip(" .:;-")
    if re.fullmatch(r"page\s+\d+(?:\s+(?:of|/)\s*\d+)?", lowered):
        return False
    if lowered in _STAMP_LINES:
        return False
    if _is_exemption_code(stripped):
        return False
    if _is_bare_numeric(stripped):
        return False
    if lowered in _GENERIC_SECTION_BOILERPLATE:
        return False
    if len(stripped) > 140:
        return False
    if stripped.endswith(".") and len(stripped.split()) >= 18:
        return False
    return True


def _is_pipe_table_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or "|" not in stripped:
        return False
    cells = _split_pipe_cells(stripped)
    return len(cells) >= 2


def _split_pipe_cells(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_separator_row(cells: Sequence[str]) -> bool:
    if not cells:
        return False
    return all(bool(re.fullmatch(r"\s*:?-{2,}:?\s*", cell or "")) for cell in cells)


def has_generic_placeholder_headers(headers: Sequence[str]) -> bool:
    """Return True when any header is a parser placeholder like ``col_8`` or ``Column 2``."""
    return any(
        _GENERIC_PLACEHOLDER_RE.match(_cell_text(header))
        for header in headers or ()
        if _cell_text(header)
    )


def has_synthetic_placeholder_headers(headers: Sequence[str]) -> bool:
    """Return True for synthetic ``col_N`` headers or a majority of ``Column N`` labels."""
    header_texts = [_cell_text(header) for header in headers or () if _cell_text(header)]
    if not header_texts:
        return False
    if any(_SYNTHETIC_PLACEHOLDER_RE.match(header) for header in header_texts):
        return True
    column_n = [header for header in header_texts if _COLUMN_N_PLACEHOLDER_RE.match(header)]
    if len(column_n) >= 2:
        return True
    return bool(column_n) and (len(column_n) / len(header_texts)) >= 0.5


def has_shifted_headers(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> bool:
    """Detect a column-shifted header row, e.g. ``Diesel`` placed above years ``2023..2034``."""
    header_list = [_cell_text(header) for header in headers or ()]
    row_list = [list(row) for row in rows or ()]
    if len(header_list) < 3 or len(row_list) < 3:
        return False

    body = [row for row in row_list if not _is_total_row(row)]
    if len(body) < 3:
        body = row_list
    if len(body) < 3:
        return False

    column_zero_values = [_cell_text(row[0]) for row in body if row and _cell_text(row[0])]
    if len(column_zero_values) < 3:
        return False
    year_matches = sum(
        1 for value in column_zero_values if _YEAR_CELL_RE.fullmatch(value)
    )
    if year_matches < 3 or (year_matches / len(column_zero_values)) < 0.6:
        return False

    first_header = header_list[0]
    if not first_header or not any(ch.isalpha() for ch in first_header):
        return False
    if _YEAR_CELL_RE.fullmatch(first_header) or _SHIFT_PERIOD_LABEL_RE.search(first_header):
        return False

    if has_synthetic_placeholder_headers(header_list):
        return True

    numeric_cells = 0
    total_cells = 0
    for row in body:
        for cell in row[1:]:
            value = _cell_text(cell)
            if not value:
                continue
            total_cells += 1
            if _is_numeric_cell(value):
                numeric_cells += 1
    return total_cells > 0 and (numeric_cells / total_cells) >= 0.6


def substantive_headers(headers: Iterable[str]) -> list[str]:
    """Filter placeholder/numeric/exemption-code headers down to printable labels."""
    result: list[str] = []
    for header in headers or ():
        if header is None:
            continue
        cleaned = clean_heading_text(str(header), max_chars=10000)
        if not cleaned:
            continue
        if re.fullmatch(r"col_\d+", cleaned, re.IGNORECASE):
            continue
        if re.fullmatch(r"column[_\s]?\d+", cleaned, re.IGNORECASE):
            continue
        if _is_bare_numeric(cleaned):
            continue
        if _is_exemption_code(cleaned):
            continue
        if is_vlm_image_description(cleaned) or is_raw_metric_callout(cleaned):
            continue
        result.append(cleaned)
    return result


def _heading_from_headers(headers: Iterable[str], *, max_chars: int) -> str:
    items = substantive_headers(headers)
    if not items:
        return ""
    return clean_heading_text(" · ".join(items[:3]), max_chars=max_chars)


def select_dataset_heading(
    page_text: str,
    table_start_line: int,
    *,
    headers: Iterable[str] = (),
    fallback_title: str = "",
    request_number: str = "",
    page_number: int | None = None,
    max_chars: int = 75,
) -> tuple[str, str | None]:
    """Choose the nearest printable heading above a table; demote VLM text to subtitle."""
    lines = str(page_text or "").splitlines()
    start = min(max(int(table_start_line or 0) - 1, -1), len(lines) - 1)
    subtitle: str | None = None

    for index in range(start, -1, -1):
        raw_line = lines[index]
        if not raw_line or not raw_line.strip():
            continue
        if _is_pipe_table_line(raw_line):
            continue
        if is_vlm_image_description(raw_line):
            if subtitle is None:
                subtitle = clean_heading_text(raw_line, max_chars=10000) or None
            continue

        bullet_match = re.match(r"^\s*[-*•]\s+(.*)$", raw_line)
        if bullet_match:
            stripped_line = raw_line.strip()
            if "$" in stripped_line or len(stripped_line) > 100:
                continue
            body = bullet_match.group(1).strip()
            if not body.rstrip().endswith(":"):
                continue
            if is_vlm_image_description(body) or is_raw_metric_callout(body):
                continue
            if not is_usable_dataset_heading(raw_line):
                continue
            heading = clean_heading_text(raw_line, max_chars=max_chars)
            if heading:
                return heading, subtitle
            continue

        if not is_usable_dataset_heading(raw_line):
            continue
        heading = clean_heading_text(raw_line, max_chars=max_chars)
        if heading:
            return heading, subtitle

    header_heading = _heading_from_headers(headers, max_chars=max_chars)
    if header_heading:
        return header_heading, subtitle
    if fallback_title:
        cleaned_fallback = clean_heading_text(fallback_title, max_chars=max_chars)
        if cleaned_fallback:
            return cleaned_fallback, subtitle
    if page_number is not None:
        return f"Data table (p.{page_number})", subtitle
    return "Data table", subtitle


def extract_contiguous_pipe_tables(page_text: str) -> list[dict[str, Any]]:
    """Split Markdown pipe tables into separate contiguous blocks (never splice them)."""
    lines = str(page_text or "").splitlines()
    blocks: list[tuple[int, list[str]]] = []
    index = 0
    while index < len(lines):
        if not _is_pipe_table_line(lines[index]):
            index += 1
            continue
        start = index
        block_lines: list[str] = []
        while index < len(lines) and _is_pipe_table_line(lines[index]):
            block_lines.append(lines[index])
            index += 1
        blocks.append((start, block_lines))

    tables: list[dict[str, Any]] = []
    for start_line, block_lines in blocks:
        parsed_rows = [_split_pipe_cells(line) for line in block_lines]
        non_separator = [cells for cells in parsed_rows if not _is_separator_row(cells)]
        if not non_separator:
            continue
        headers = list(non_separator[0])
        rows = [list(cells) for cells in non_separator[1:]]
        heading, subtitle = select_dataset_heading(
            page_text,
            start_line,
            headers=headers,
            page_number=None,
        )
        classification = classify_dataset_table(headers, rows, caption=subtitle or "")
        tables.append(
            {
                "start_line": start_line,
                "headers": headers,
                "rows": rows,
                "heading": heading,
                "subtitle": subtitle,
                "classification": classification,
            }
        )
    return tables


def _cell_text(cell: Any) -> str:
    return str(cell if cell is not None else "").strip()


def _is_numeric_cell(cell: Any) -> bool:
    value = _cell_text(cell)
    if not value:
        return False
    return bool(_NUMERIC_CELL_RE.fullmatch(value))


def _is_short_alpha_label(cell: Any) -> bool:
    value = _cell_text(cell)
    if not value or len(value) > 60:
        return False
    if _is_numeric_cell(value):
        return False
    return any(ch.isalpha() for ch in value)


def _is_total_row(row: Sequence[Any]) -> bool:
    for cell in row:
        value = _cell_text(cell).lower().strip(" :;-")
        if re.match(r"^(?:grand\s+)?(?:total|subtotal|sub-total)\b", value):
            return True
    return False


def detect_spliced_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> bool:
    """Detect an already-spliced 2-in-1 table with an embedded mid-body header row."""
    body = [list(row) for row in rows or ()]
    if len(body) < 3:
        return False
    header_norms = {_cell_text(header).lower() for header in (headers or ()) if _cell_text(header)}

    for row_index in range(1, len(body) - 1):
        row = body[row_index]
        if _is_total_row(row):
            continue
        cells = [_cell_text(cell) for cell in row]
        non_empty = [cell for cell in cells if cell]
        if not non_empty:
            continue
        if any(_is_numeric_cell(cell) for cell in non_empty):
            continue
        alpha_labels = [cell for cell in non_empty if _is_short_alpha_label(cell)]
        if len(alpha_labels) < 2:
            continue

        # Condition A: a cell repeats a column header (e.g. embedded "Percentage").
        if any(cell.lower() in header_norms and cell.lower() for cell in alpha_labels):
            return True

        # Condition B: numeric values in the same column immediately above and below
        # the alphabetic header-label cell.
        before = body[row_index - 1]
        after = body[row_index + 1]
        width = min(len(row), len(before), len(after))
        for column_index in range(width):
            cell = cells[column_index]
            if not cell or not _is_short_alpha_label(cell):
                continue
            if _is_numeric_cell(before[column_index]) and _is_numeric_cell(after[column_index]):
                return True
    return False


def _all_cells(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    cells: list[str] = []
    for header in headers or ():
        text = _cell_text(header)
        if text:
            cells.append(text)
    for row in rows or ():
        for cell in row or ():
            text = _cell_text(cell)
            if text:
                cells.append(text)
    return cells


def _is_page_description_shape(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    ncols: int,
) -> bool:
    if ncols < 2 or len(rows) < 2:
        return True
    cells = _all_cells(headers, rows)
    if cells:
        vlm_cells = sum(1 for cell in cells if is_vlm_image_description(cell))
        if vlm_cells / len(cells) >= 0.5:
            return True
    if cells:
        median_length = statistics.median(len(cell) for cell in cells)
    else:
        median_length = 0
    if median_length >= 120:
        has_numeric_or_short_code_column = False
        width = ncols
        for column_index in range(width):
            column_values: list[str] = []
            for row in rows or ():
                if column_index < len(row):
                    value = _cell_text(row[column_index])
                    if value:
                        column_values.append(value)
            for value in column_values:
                if _is_numeric_cell(value):
                    has_numeric_or_short_code_column = True
                    break
                if len(value) <= 12 and " " not in value and any(ch.isalnum() for ch in value):
                    has_numeric_or_short_code_column = True
                    break
            if has_numeric_or_short_code_column:
                break
        if not has_numeric_or_short_code_column:
            return True
    return False


def dataset_quality_badge(
    status: str,
    *,
    sum_ok: bool | None = None,
    headers: Sequence[str] = (),
    rows: Sequence[Sequence[str]] = (),
    warnings: Iterable[str] = (),
) -> dict[str, Any]:
    """Return honest quality-badge fields; ``reconciled`` only for a verified clean table."""
    status_norm = str(status or "").strip().lower()
    warning_set = {str(warning) for warning in warnings or ()}
    header_list = list(headers or ())
    row_list = [list(row) for row in rows or ()]
    out_warnings = set(warning_set)

    synthetic = has_generic_placeholder_headers(header_list)
    shifted = has_shifted_headers(header_list, row_list)
    spliced = detect_spliced_table(header_list, row_list)
    if synthetic:
        out_warnings.add("synthetic_placeholder_headers")
    if shifted:
        out_warnings.add("shifted_column_headers")
    if spliced:
        out_warnings.add("spliced_multi_table")
    blocking_warnings = {
        warning for warning in out_warnings if warning not in _SUBSET_WARNING_ALLOWED
    }

    totals_verified = bool(
        sum_ok is True
        and status_norm == "clean"
        and not synthetic
        and not shifted
        and not spliced
        and not blocking_warnings
    )
    if totals_verified:
        quality_badge = "reconciled"
    elif status_norm == "clean" and not synthetic and not shifted and not blocking_warnings:
        quality_badge = "clean"
    elif "page_description_not_table" in out_warnings:
        quality_badge = "page_description"
    else:
        quality_badge = "check_pdf"
    return {
        "quality_badge": quality_badge,
        "totals_verified": totals_verified,
        "warnings": sorted(out_warnings),
    }


def classify_dataset_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    caption: str = "",
    warnings: Iterable[str] = (),
    sum_ok: bool | None = None,
    source_status: str | None = None,
) -> dict[str, Any]:
    """Classify a dataset table as clean, a page description, or needing visual check."""
    del caption  # Captions/adjacent image descriptions never invert a clean table.
    out_warnings = set(warnings or ())
    row_list = [list(row) for row in (rows or ())]
    header_list = list(headers or ())
    ncols = max([len(header_list), *(len(row) for row in row_list)] or [0])

    synthetic = has_generic_placeholder_headers(header_list)
    shifted = has_shifted_headers(header_list, row_list)
    spliced = detect_spliced_table(header_list, row_list)
    if synthetic:
        out_warnings.add("synthetic_placeholder_headers")
    if shifted:
        out_warnings.add("shifted_column_headers")
    if spliced:
        out_warnings.add("spliced_multi_table")
    blocking_warnings = {warning for warning in out_warnings if warning not in _SUBSET_WARNING_ALLOWED}
    source_status_norm = (
        str(source_status).strip().lower() if source_status is not None else None
    )
    non_clean_source = source_status_norm is not None and source_status_norm != "clean"

    if _is_page_description_shape(header_list, row_list, ncols):
        table_class = "page_description"
        out_warnings.add("page_description_not_table")
    elif spliced:
        table_class = "needs_visual_check"
    elif synthetic or shifted:
        table_class = "needs_visual_check"
    elif blocking_warnings:
        table_class = "needs_visual_check"
    elif non_clean_source:
        table_class = "needs_visual_check"
    else:
        table_class = "clean_table"

    effective_status = "clean" if table_class == "clean_table" else "needs_visual_check"
    badge = dataset_quality_badge(
        effective_status,
        sum_ok=sum_ok,
        headers=header_list,
        rows=row_list,
        warnings=out_warnings,
    )
    return {
        "table_class": table_class,
        "status": effective_status,
        "is_clean_table": table_class == "clean_table",
        "is_page_description": table_class == "page_description",
        "warnings": sorted(set(out_warnings)),
        "totals_verified": bool(badge["totals_verified"]),
        "quality_badge": str(badge["quality_badge"]),
    }


def sanitize_table_projection_metadata(
    title: str | None,
    caption: str | None,
    *,
    headers: Sequence[str] = (),
    rows: Sequence[Sequence[str]] = (),
    page_number: int | None = None,
    max_chars: int = 75,
    sum_ok: bool | None = None,
    source_status: str | None = None,
) -> dict[str, Any]:
    """Guard projected table title/caption against VLM alt-text and raw metric callouts."""
    demoted_subtitle: str | None = None

    sanitized_title: str | None = title
    if isinstance(title, str) and title.strip():
        if not is_usable_dataset_heading(title):
            if is_vlm_image_description(title):
                demoted_subtitle = clean_heading_text(title, max_chars=10000) or title.strip()
            sanitized_title = None
            header_heading = _heading_from_headers(headers, max_chars=max_chars)
            if header_heading:
                sanitized_title = header_heading
            elif page_number is not None:
                sanitized_title = f"Data table (p.{page_number})"
            else:
                sanitized_title = "Data table"
        elif len(title) > max_chars:
            sanitized_title = clean_heading_text(title, max_chars=max_chars)
    elif title is not None and not isinstance(title, str):
        sanitized_title = None

    sanitized_caption: str | None = caption
    if isinstance(caption, str) and caption.strip():
        if not is_usable_dataset_heading(caption):
            if is_vlm_image_description(caption) and demoted_subtitle is None:
                demoted_subtitle = clean_heading_text(caption, max_chars=10000) or caption.strip()
            sanitized_caption = None
    elif caption is not None and not isinstance(caption, str):
        sanitized_caption = None

    if headers or rows:
        classification = classify_dataset_table(
            headers,
            rows,
            caption=sanitized_caption or "",
            sum_ok=sum_ok,
            source_status=source_status,
        )
        totals_verified = bool(classification["totals_verified"])
        quality_badge = str(classification["quality_badge"])
    else:
        classification = None
        if sum_ok is not None or source_status is not None:
            badge = dataset_quality_badge(
                str(source_status or "").strip().lower(),
                sum_ok=sum_ok,
            )
            totals_verified = bool(badge["totals_verified"])
            quality_badge = str(badge["quality_badge"])
        else:
            totals_verified = False
            quality_badge = "check_pdf"
    return {
        "title": sanitized_title,
        "caption": sanitized_caption,
        "demoted_subtitle": demoted_subtitle,
        "classification": classification,
        "totals_verified": totals_verified,
        "quality_badge": quality_badge,
    }
