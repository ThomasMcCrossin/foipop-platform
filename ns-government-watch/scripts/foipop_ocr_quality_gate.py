#!/usr/bin/env python3
"""Deterministic OCR quality gate and baseline number/proper-noun fidelity checker.

Implements the NS-FOI #96 / #98 pre-promotion gate:
  1. Seven linear-time O(N) corruption detectors (never drops a record; tags exact
     flags and escalation routes).
  2. Baseline number & proper-noun fidelity check for high-confidence (>=92) legacy
     OCR replacements (prevents fluent VLM hallucinations from silently replacing
     verified high-confidence numbers or names).
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import time
from collections import Counter
from itertools import groupby
from pathlib import Path
from typing import Any

MARKER_RE = re.compile(r"\b(?:example\.(?:com|org|net)|lorem\s+ipsum)\b", re.IGNORECASE)
FOREIGN_SCRIPT_RE = re.compile(r"[\u0400-\u04ff\u0600-\u06ff\u0900-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")
RAW_HTML_RE = re.compile(r"</?(?:table|tr|td|th|div|span|p|br|sup|sub|img)\b", re.IGNORECASE)
NS_DOMAIN_TYPO_RE = re.compile(r"@novascot[a-z]{1,3}\.(?:ed|co|om|c)\b|@novascotla\.ca\b", re.IGNORECASE)
PHONE_202_RE = re.compile(r"\b\(?(?:202|802)\)?[-.\s]\d{3}[-.\s]\d{4}\b")
BIG_DOLLAR_RE = re.compile(r"\$\s*(\d{2,3}(?:,\d{3})+)")
NS_FALSE_FRIEND_RE = re.compile(
    r"\b(?:Luxembourg|Indianapolis|Minneapolis|Dortmund|Amsterdam|Schenectady|"
    r"Cape Britain|Picton|Tamagotchi|Bridge Water|North Scotia|Nove Scotia|Novia Scotia|Halitax)\b",
    re.IGNORECASE,
)
NS_PLACES_RE = re.compile(
    r"\b(?:"
    + "|".join(
        re.escape(p)
        for p in (
            "Lunenburg", "Annapolis", "Antigonish", "Pictou", "Truro", "Amherst", "Dartmouth",
            "Yarmouth", "Halifax", "Breton", "Shubenacadie", "Tatamagouche", "Musquodoboit",
            "Cobequid", "Chignecto", "Guysborough", "Shelburne", "Inverness", "Digby", "Canso",
            "Bridgewater", "Kentville", "Wolfville", "Sackville", "Stellarton", "Parrsboro",
            "Mahone", "Baddeck", "Sydney", "Glasgow", "Bedford", "Spryfield", "Middleton",
            "Berwick", "Windsor", "Liverpool", "Lockeport", "Barrington", "Clare", "Argyle",
            "Colchester", "Cumberland", "Hants", "Chester", "Stewiacke", "Elmsdale", "Enfield",
            "Fall River", "Hammonds Plains", "Tantallon", "Hubbards", "Sheet Harbour",
            "Port Hawkesbury", "North Sydney", "Sydney Mines", "New Waterford", "Glace Bay",
            "Louisbourg", "Cheticamp", "Margaree", "Mabou", "Port Hood", "Whycocomagh",
            "Eskasoni", "Membertou", "Millbrook", "Sipekne'katik", "Paqtnkek", "Wagmatcook",
            "Potlotek", "Bear River", "Glooscap", "We'koqma'q", "Pictou Landing", "Acadia",
            "Mi'kmaq", "Mi'kmaw",
        )
    )
    + r")\b",
    re.IGNORECASE,
)
INDENTED_ORPHAN_ROW_RE = re.compile(r"^[ ]{8,}[$<>]?\d[\d,.\-%]*(?:\s+[$<>]?\d[\d,.\-%]*|\s+-\s+\d[\d,.]*)*\s*$")
WEEKDAY_DATE_RE = re.compile(
    r"^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
    r"January|February|March|April|May|June|July|August|September|October|November|December)\b",
    re.IGNORECASE,
)
BARE_DOMAIN_RE = re.compile(r"^[A-Za-z0-9._-]+\.(?:ca|com|org|net|gov|edu)$", re.IGNORECASE)
NUM_TOK_RE = re.compile(r"^\$?\d[\d,.]*$")
NUM_CELL_RE = re.compile(r"^[\$\(\-\+]?\d[\d,.%]*\)?$")
SIG_NUM_RE = re.compile(r"(?<![A-Za-z0-9])\$?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{3,}(?:\.\d+)?|\d+\.\d+)(?![A-Za-z0-9])")
PROPER_NOUN_RE = re.compile(r"\b([A-Z][a-z]{3,})\b")
# Actual Nova Scotia FOIPOP Act exemption sections (ss. 12-21); use horizontal whitespace only
# so a section code never fuses across newlines with a footnote like "\n\n(1) Interest rate...".
REDACTION_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:s\.?[ \t]*)?(1[2-9]|2[01])[ \t]*\(([1-9])\)"
)
EXPLICIT_REDACTION_TEXT_RE = re.compile(
    r"(?i)(?:\[?\s*redacted\s*\]?|not\s+responsive|\b(?:12|13|14|15|16|17|18|19|20|21)[ \t]*\([ \t]*[1-9](?:\.\d+)?[ \t]*\))"
)
# Text-only cues that an inline redaction bar covered the local-part of an email or phone suffix
# while OCR emitted zero exemption codes (e.g. "From: @example.com>" or "reached at 902-\n").
BARE_EMAIL_REDACTED_RE = re.compile(
    r"(?im)^[ \t]*(?:from|to|cc|bcc|reply-to)[ \t]*:[ \t]*<?@[A-Za-z0-9.-]+\.[A-Za-z]{2,}>?"
)
TRUNCATED_NS_PHONE_RE = re.compile(
    r"(?im)(?:reached\s+at|phone|cell|tel|fax|call)[ \t:]*\(?902\)?[ \t-]*$"
)
OCR_GLYPH_SWAPS = frozenset(
    {
        frozenset(("a", "e")),
        frozenset(("c", "e")),
        frozenset(("c", "o")),
        frozenset(("f", "t")),
        frozenset(("i", "l")),
        frozenset(("n", "u")),
    }
)
ALLOWED_PUNCT = frozenset(" \t\n\r.,%$()/&'’\"-+:;!?[]|#*=<>@\\_~`°±—–•·")

COMMON_TITLE_WORDS = frozenset(
    {
        "About", "Above", "Access", "After", "Again", "Also", "Although", "Always", "Another",
        "Application", "April", "Attached", "August", "Because", "Before", "Below", "Between",
        "Both", "Caution", "Copy", "Could", "Date", "Dear", "December", "Department", "During",
        "Each", "Email", "Enclosed", "External", "February", "Find", "Following", "From",
        "Further", "Good", "Government", "Have", "Hello", "Here", "However", "Information",
        "Intended", "January", "July", "June", "Just", "Kind", "March", "Minister", "Monday",
        "Morning", "More", "Most", "Neither", "Note", "Notice", "November", "October", "Office",
        "Only", "Other", "Page", "Part", "Please", "Privacy", "Protection", "Public", "Records",
        "Regards", "Release", "Request", "Requested", "Responsive", "Review", "Saturday", "Section",
        "Sent", "September", "Should", "Since", "Some", "Subject", "Sunday", "Thank", "Thanks",
        "That", "Their", "There", "These", "They", "This", "Those", "Through", "Thursday",
        "Today", "Tuesday", "Under", "Until", "Very", "Wednesday", "What", "When", "Where",
        "Which", "While", "Will", "With", "Would", "Your", "Yours",
    }
)


def has_column_scrambled_numbers(text: str) -> bool:
    """Linear O(N) detector for column-scrambled budget tables: >=6 alpha words then >=8 numeric tokens on one line."""
    for ln in text.splitlines():
        if len(ln) < 80:
            continue
        alpha_run = 0
        num_run = 0
        for tk in ln.split():
            if NUM_TOK_RE.match(tk):
                if alpha_run >= 6:
                    num_run += 1
                    if num_run >= 8:
                        return True
                else:
                    alpha_run = 0
                    num_run = 0
            elif tk[0].isalpha():
                if num_run > 0:
                    alpha_run = 1
                    num_run = 0
                else:
                    alpha_run += 1
            elif num_run > 0 and tk != "$":
                alpha_run = 0
                num_run = 0
    return False


def has_vertical_column_scramble(text: str) -> bool:
    """Linear O(N) detector for vertically flattened tables: >=5 short label lines then >=10 standalone numeric lines."""
    label_run = 0
    num_run = 0
    gap = 0
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if NUM_CELL_RE.match(ln):
            if label_run >= 5:
                num_run += 1
                gap = 0
                if num_run >= 10:
                    return True
            else:
                label_run = 0
                num_run = 0
                gap = 0
            continue

        # Allow a single dash placeholder inside an active numeric column
        if num_run > 0 and ln in ("-", "–", "—", "N/A", "n/a"):
            continue

        words = ln.split()
        is_short_label = (
            1 <= len(words) <= 5
            and len(ln) <= 45
            and any(ch.isalpha() for ch in ln)
            and not any(ch.isdigit() for ch in ln)
            and not ln.endswith((".", "?", "!"))
            and "|" not in ln
        )
        if is_short_label:
            if num_run > 0:
                label_run = 1
                num_run = 0
                gap = 0
            else:
                label_run += 1
                gap = 0
        elif label_run >= 5 and num_run == 0 and gap < 1 and len(ln) <= 25:
            # Allow one short unit/header line (e.g. "$", "2019-20") between labels and values
            gap += 1
        else:
            label_run = 0
            num_run = 0
            gap = 0
    return False


FORM_DATE_RE = re.compile(
    r"\b(?:\d{1,4}[/-]\d{1,2}[/-]\d{1,4}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? \d{1,2},? \d{4})\b"
)
FORM_YES_NO = frozenset({"yes", "no", "n/a", "na", "y", "n", "true", "false", "none", "-", "nil"})
FORM_EMAIL_KEYS = frozenset({"from", "to", "cc", "bcc", "subject", "sent", "date", "attachments", "importance", "reply-to"})
FORM_NON_FORM_FIRST = frozenset({"legend", "menu search", "edit options", "not responsive", "thanks", "sites"})


def _is_form_label(ln: str) -> bool:
    s = ln.rstrip(":").strip()
    words = s.split()
    if not (1 <= len(words) <= 7 and len(s) <= 55):
        return False
    if not (s[0].isupper() or s.startswith("(")):
        return False
    if s.endswith((".", ",", ";", "?", "!")) or "|" in s or any(ch.isdigit() for ch in s):
        return False
    return not (FORM_DATE_RE.search(s) or s.lower() in FORM_YES_NO)


def _is_form_value_signal(ln: str) -> bool:
    return (
        any(ch.isdigit() for ch in ln)
        or ln.lower() in FORM_YES_NO
        or FORM_DATE_RE.search(ln) is not None
        or (ln.isupper() and any(ch.isalpha() for ch in ln))
    )


def detect_detached_form_columns(text: str, min_labels: int = 8) -> dict[str, Any] | None:
    """Linear detector for 2-column forms read column-by-column (#150).

    Fires when >=8 distinct field labels are stacked with no values, followed by a block of
    short value lines (>=30% carry a value signal: digit, date, yes/no or all-caps name).
    Email header blocks, legends and web menus are excluded. Returns evidence or None.
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    n = len(lines)
    i = 0
    while i < n:
        if not _is_form_label(lines[i]):
            i += 1
            continue
        j = i
        while j < n and _is_form_label(lines[j]):
            j += 1
        labels = lines[i:j]
        if len(set(labels)) >= min_labels:
            values: list[str] = []
            k, skipped = j, 0
            while k < n and len(values) < len(labels) + 5:
                s = lines[k]
                if len(s.split()) <= 14 and len(s) <= 90:
                    values.append(s)
                elif not values and skipped < 6:
                    skipped += 1
                else:
                    break
                k += 1
            signals = sum(1 for v in values if _is_form_value_signal(v))
            keys = [lb.rstrip(":").strip().lower() for lb in labels]
            if (
                len(values) >= max(4, int(0.3 * len(labels)))
                and signals >= 2
                and signals >= 0.3 * len(values)
                and sum(key in FORM_EMAIL_KEYS for key in keys) < 0.4 * len(keys)
                and keys[0] not in FORM_NON_FORM_FIRST
            ):
                return {
                    "label_run": len(labels),
                    "value_lines": len(values),
                    "value_signals": signals,
                    "first_label": labels[0],
                    "first_value": values[0],
                }
        i = j
    return None


def has_indented_orphan_table_rows(text: str) -> bool:
    """Detect >=4 deeply indented (>=8 spaces) numeric/dollar table rows missing left-column row labels."""
    orphan_rows = 0
    for raw in text.splitlines():
        if len(raw) >= 10 and raw.startswith("        ") and INDENTED_ORPHAN_ROW_RE.match(raw):
            orphan_rows += 1
            if orphan_rows >= 4:
                return True
    return False


def has_email_header_phase_shift(text: str) -> bool:
    """Detect Outlook email header columns shifted out of phase (e.g. Date in To:, email/@ in Sent:, Re: in Date:)."""
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln or ":" not in ln:
            continue
        key, _, val = ln.partition(":")
        k = key.strip().lower()
        v = val.strip()
        if not v:
            continue
        if k in ("to", "cc", "bcc", "from") and WEEKDAY_DATE_RE.match(v) and re.search(r"\b20\d{2}\b", v):
            return True
        if k in ("sent", "date") and ("@" in v or re.match(r"^(?:re|fw|fwd)\s*:", v, re.IGNORECASE)):
            return True
        if k == "subject" and BARE_DOMAIN_RE.match(v):
            return True
    return False


def _is_glued_consecutive_sequence(num: str, candidate_text: str) -> bool:
    """True if a baseline digit run (e.g. '123', '910', '91011121314') is a glued consecutive calendar sequence spaced in candidate."""
    if not num.isdigit() or not (3 <= len(num) <= 16):
        return False
    for start_len in (1, 2):
        if start_len >= len(num) or num[0] == "0":
            continue
        cur = int(num[:start_len])
        if not (1 <= cur <= 31):
            continue
        parts = [str(cur)]
        pos = start_len
        while pos < len(num):
            cur += 1
            if cur > 31:
                break
            nxt = str(cur)
            if num.startswith(nxt, pos):
                parts.append(nxt)
                pos += len(nxt)
            else:
                break
        if pos == len(num) and len(parts) >= 2:
            pat = r"(?<!\d)" + r"\s+".join(parts) + r"(?!\d)"
            if re.search(pat, candidate_text):
                return True
    return False


def _is_single_ocr_glyph_typo(base_word: str, cand_words: set[str]) -> bool:
    """True if base_word (>=7 chars) differs from a candidate word by exactly one classic lowercase OCR glyph swap."""
    if len(base_word) < 7:
        return False
    b_low = base_word.casefold()
    for cw in cand_words:
        if len(cw) != len(b_low):
            continue
        diffs = [(a, b) for a, b in zip(b_low, cw) if a != b]
        if len(diffs) == 1 and frozenset(diffs[0]) in OCR_GLYPH_SWAPS:
            return True
    return False


def extract_redaction_markers(text: str) -> Counter[str]:
    """Extract normalized Nova Scotia FOIPOP exemption section markers (ss. 12-21, e.g. 14(1), 20(1))."""
    counts: Counter[str] = Counter()
    for m in REDACTION_CODE_RE.finditer(text):
        counts[f"{m.group(1)}({m.group(2)})"] += 1
    return counts


def has_token_ngram_loop(text: str, *, max_width: int = 10, min_repeats: int = 8, min_span: int = 32) -> bool:
    """Detect >=min_repeats consecutive identical 1..max_width token phrases spanning >=min_span tokens."""
    toks = re.findall(r"\w+", text.casefold())
    n = len(toks)
    if n < min_span:
        return False
    for width in range(1, min(max_width, n // min_repeats) + 1):
        streak = 0
        threshold = max(min_span, min_repeats * width) - width
        for i in range(width, n):
            if toks[i] == toks[i - width]:
                streak += 1
                if streak >= threshold:
                    return True
            else:
                streak = 0
    return False


def extract_significant_numbers(text: str) -> set[str]:
    """Normalize multi-digit/decimal numbers (strip commas/trailing .0) for fidelity comparison."""
    nums: set[str] = set()
    for m in SIG_NUM_RE.finditer(text):
        norm = m.group(1).replace(",", "")
        if "." in norm:
            norm = norm.rstrip("0").rstrip(".")
        if norm:
            nums.add(norm)
    return nums


def extract_proper_nouns(text: str) -> set[str]:
    """Extract capitalized proper-noun tokens (>=4 chars) excluding common English/FOIPOP boilerplate words."""
    return {m.group(1) for m in PROPER_NOUN_RE.finditer(text) if m.group(1) not in COMMON_TITLE_WORDS}


def _norm_apos_lower(text: str) -> str:
    return text.replace("\u2019", "'").replace("\u2018", "'").replace("`", "'").casefold()


def check_baseline_fidelity(
    candidate_text: str,
    baseline_text: str | None,
    baseline_mean_conf: float | None,
    *,
    conf_threshold: float = 92.0,
    min_baseline_numbers: int = 4,
    max_missing_number_ratio: float = 0.25,
    min_baseline_nouns: int = 6,
    max_missing_noun_ratio: float = 0.25,
) -> dict[str, Any]:
    """Compare VLM candidate against independent CPU baseline (Tesseract or RapidOCR).

    - Broad number/proper-noun/redaction ratio checks require baseline_mean_conf >= conf_threshold (92).
    - High-precision targeted checks (NS place-name drops, >=55% text-length collapse, $10k+ dollar
      drops, false-friend global swaps, and 902->202/802 area-code swaps) also guard medium-high
      confidence pages (>=85 / >=90) where silent VLM omissions otherwise slip through.
    """
    result: dict[str, Any] = {
        "checked": False,
        "flags": [],
        "keep_baseline_pending_review": False,
        "missing_numbers": [],
        "missing_nouns": [],
        "missing_redactions": [],
        "missing_ns_places": [],
    }
    if not baseline_text or baseline_mean_conf is None:
        return result

    b_norm = _norm_apos_lower(baseline_text)
    c_norm = _norm_apos_lower(candidate_text)

    # Targeted cross-checks that apply even below 92 conf (zero-hallucination precision rules)
    ff_m = NS_FALSE_FRIEND_RE.search(candidate_text)
    if ff_m and ff_m.group(0).casefold() not in b_norm:
        result["flags"].append("ns_false_friend_hallucination")

    if PHONE_202_RE.search(candidate_text) and not PHONE_202_RE.search(baseline_text) and "902" in baseline_text:
        result["flags"].append("phone_902_to_202")

    if baseline_mean_conf >= 85.0:
        if len(baseline_text) >= 400 and len(candidate_text) < len(baseline_text) * 0.45:
            result["flags"].append("len_collapse_gt55pct")
        if len(candidate_text) >= 40:
            b_places = {m.group(0).casefold() for m in NS_PLACES_RE.finditer(b_norm)}
            if b_places:
                missing_places = sorted(p for p in b_places if p not in c_norm)
                if missing_places:
                    result["flags"].append("ns_place_entity_drift")
                    result["missing_ns_places"] = missing_places[:12]

    if baseline_mean_conf >= 90.0:
        b_big = {m.group(1).replace(",", "") for m in BIG_DOLLAR_RE.finditer(baseline_text)}
        if b_big:
            c_digits = re.sub(r"[,\s]", "", candidate_text)
            missing_big = sorted(d for d in b_big if d not in c_digits)
            if missing_big:
                result["flags"].append("big_dollar_dropped")
                result["missing_numbers"] = missing_big[:12]

    if baseline_mean_conf < conf_threshold:
        if result["flags"]:
            result["keep_baseline_pending_review"] = True
        return result

    result["checked"] = True
    base_nums = extract_significant_numbers(baseline_text)
    cand_nums = extract_significant_numbers(candidate_text)
    if len(base_nums) >= min_baseline_numbers:
        missing_nums = sorted(
            n for n in (base_nums - cand_nums) if not _is_glued_consecutive_sequence(n, candidate_text)
        )
        miss_ratio = len(missing_nums) / len(base_nums)
        result["number_recall"] = round(1.0 - miss_ratio, 3)
        if miss_ratio > max_missing_number_ratio:
            result["flags"].append("number_fidelity_drift")
            result["missing_numbers"] = missing_nums[:12]

    base_nouns = extract_proper_nouns(baseline_text)
    cand_nouns = extract_proper_nouns(candidate_text)
    if len(base_nouns) >= min_baseline_nouns:
        # Case-insensitive fallback so ALL-CAPS headings don't count as missing;
        # ignore single classic lowercase Tesseract glyph swaps (e.g. Chignacto->Chignecto, Halitax->Halifax)
        cand_low = candidate_text.casefold()
        cand_words = {w for w in re.findall(r"[a-z]{7,}", cand_low)}
        missing_nouns = sorted(
            n
            for n in base_nouns
            if n not in cand_nouns
            and n.casefold() not in cand_low
            and not _is_single_ocr_glyph_typo(n, cand_words)
        )
        miss_ratio = len(missing_nouns) / len(base_nouns)
        result["proper_noun_recall"] = round(1.0 - miss_ratio, 3)
        if miss_ratio > max_missing_noun_ratio:
            result["flags"].append("proper_noun_fidelity_drift")
            result["missing_nouns"] = missing_nouns[:12]

    base_redactions = extract_redaction_markers(baseline_text)
    if base_redactions:
        cand_redactions = extract_redaction_markers(candidate_text)
        missing_redactions: list[str] = []
        for code, b_cnt in sorted(base_redactions.items()):
            c_cnt = cand_redactions.get(code, 0)
            if c_cnt < b_cnt:
                missing_redactions.append(f"{code} ({c_cnt}/{b_cnt})")
        if missing_redactions:
            result["flags"].append("redaction_marker_dropped")
            result["missing_redactions"] = missing_redactions[:12]

    if result["flags"]:
        result["keep_baseline_pending_review"] = True
    return result


def evaluate_page(
    row: dict[str, Any],
    *,
    baseline_text: str | None = None,
    baseline_mean_conf: float | None = None,
    known_redaction_codes: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate one OCR result row and return strict gate status, flags, fidelity info, and route."""
    flags: list[str] = []
    if row.get("status") != "ok":
        flags.append("runtime_error")
        return {
            "page_id": row.get("page_id"),
            "status": "flagged",
            "flags": flags,
            "route": "retry_or_escalate",
            "keep_baseline_pending_review": True,
            "fidelity": {"checked": False, "flags": [], "keep_baseline_pending_review": False},
        }

    text = row.get("text") or row.get("candidate_text") or ""
    if row.get("finish_reason") == "length":
        flags.append("finish_length")
    if not text.strip():
        flags.append("empty_text")
        return {
            "page_id": row.get("page_id"),
            "status": "flagged",
            "flags": flags,
            "route": "visual_or_blank_check",
            "keep_baseline_pending_review": True,
            "fidelity": {"checked": False, "flags": [], "keep_baseline_pending_review": False},
        }

    if MARKER_RE.search(text):
        flags.append("placeholder_marker")

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if lines:
        max_run = max((len(list(g)) for _, g in groupby(lines)), default=0)
        if max_run >= 20 or (len(lines) >= 10 and max_run / len(lines) >= 0.6):
            flags.append("runaway_line_repeat")

    if len(lines) >= 12:
        trigrams = [tuple(lines[i : i + 3]) for i in range(len(lines) - 2)]
        if max(Counter(trigrams).values(), default=0) >= 5:
            flags.append("block_repeat_loop")

    pipe_rows = [ln for ln in lines if ln.count("|") >= 3 and not re.match(r"^\|?[\s:\-|]+\|?$", ln)]
    empty_table = False
    if len(pipe_rows) >= 4:
        mostly_empty = 0
        for pr in pipe_rows:
            cells = [c.strip() for c in pr.strip("|").split("|")]
            if cells and sum(1 for c in cells if not c) / len(cells) >= 0.5:
                mostly_empty += 1
        if mostly_empty / len(pipe_rows) >= 0.5:
            empty_table = True
    if not empty_table:
        # Also catch 2-column empty-value tables (>=4 rows like "Moderate (2) | ") and runaway empty pipe walls (>=25 pipes)
        two_col_empty = sum(1 for ln in lines if ln.count("|") == 1 and ln.rstrip().endswith("|") and ln.split("|", 1)[0].strip())
        runaway_pipe_wall = any(
            ln.count("|") >= 25
            and sum(1 for c in ln.split("|") if not c.strip()) / (ln.count("|") + 1) >= 0.6
            for ln in lines
        )
        if two_col_empty >= 4 or runaway_pipe_wall:
            empty_table = True
    if empty_table:
        flags.append("empty_table_cells")

    if FOREIGN_SCRIPT_RE.search(text):
        flags.append("foreign_script_hallucination")

    if RAW_HTML_RE.search(text):
        flags.append("raw_html_leak")

    if NS_DOMAIN_TYPO_RE.search(text):
        flags.append("ns_domain_typo")

    bad_chars = [ch for ch in text if not (ch.isalnum() or ch in ALLOWED_PUNCT)]
    if len(text) >= 50 and (len(bad_chars) / len(text) >= 0.08 or len(set(bad_chars)) >= 10):
        flags.append("symbol_soup")

    if has_column_scrambled_numbers(text):
        flags.append("column_scrambled_numbers")

    if has_vertical_column_scramble(text):
        flags.append("vertical_column_scramble")

    if detect_detached_form_columns(text):
        flags.append("detached_form_columns")

    if has_indented_orphan_table_rows(text):
        flags.append("indented_orphan_table_rows")

    if has_email_header_phase_shift(text):
        flags.append("email_header_phase_shift")

    if has_token_ngram_loop(text):
        flags.append("token_ngram_loop")

    has_any_redaction_text = bool(EXPLICIT_REDACTION_TEXT_RE.search(text))
    if not has_any_redaction_text and (
        BARE_EMAIL_REDACTED_RE.search(text) or TRUNCATED_NS_PHONE_RE.search(text)
    ):
        flags.append("bare_redaction_placeholder")

    if known_redaction_codes and not has_any_redaction_text:
        flags.append("db_coded_redaction_dropped")

    conf = baseline_mean_conf if baseline_mean_conf is not None else row.get("legacy_mean_conf")
    fidelity = check_baseline_fidelity(text, baseline_text, conf)
    for fl in fidelity["flags"]:
        if fl not in flags:
            flags.append(fl)

    if not flags:
        return {
            "page_id": row.get("page_id"),
            "status": "strict_pass",
            "flags": [],
            "route": "accept",
            "keep_baseline_pending_review": False,
            "fidelity": fidelity,
        }

    if any(x in flags for x in ("finish_length", "runaway_line_repeat", "block_repeat_loop", "token_ngram_loop")):
        route = "chandra_or_minicpm_escalation"
    elif any(
        x in flags
        for x in (
            "number_fidelity_drift",
            "proper_noun_fidelity_drift",
            "redaction_marker_dropped",
            "db_coded_redaction_dropped",
            "bare_redaction_placeholder",
            "ns_place_entity_drift",
            "ns_false_friend_hallucination",
            "len_collapse_gt55pct",
            "big_dollar_dropped",
            "phone_902_to_202",
        )
    ):
        route = "chandra_fidelity_adjudication"
    elif any(
        x in flags
        for x in (
            "empty_table_cells",
            "column_scrambled_numbers",
            "vertical_column_scramble",
            "detached_form_columns",
            "indented_orphan_table_rows",
            "email_header_phase_shift",
            "raw_html_leak",
        )
    ):
        route = "chandra_table_geometry"
    elif any(x in flags for x in ("symbol_soup", "foreign_script_hallucination", "ns_domain_typo")):
        route = "chandra_or_olmocr2_rescan"
    else:
        route = "retry_or_escalate"

    return {
        "page_id": row.get("page_id"),
        "status": "flagged",
        "flags": flags,
        "route": route,
        "keep_baseline_pending_review": bool(fidelity["keep_baseline_pending_review"] or (conf is not None and conf >= 92.0)),
        "fidelity": fidelity,
    }


def run_cli(
    input_path: Path,
    out_summary: Path,
    out_queue: Path,
    sqlite_path: Path | None,
    anchor_jsonl: Path | None = None,
) -> dict[str, Any]:
    t0 = time.time()
    baselines: dict[str, tuple[str | None, float | None]] = {}
    coded_redactions_by_page: dict[str, list[str]] = {}
    if sqlite_path is not None and sqlite_path.exists():
        con = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
        for pid, txt, conf in con.execute("SELECT page_id, text, mean_conf FROM foipop_pages WHERE text_source='ocr'"):
            baselines[pid] = (txt, conf)
        try:
            for pid, rtxt in con.execute(
                "SELECT page_id, text FROM foipop_page_regions "
                "WHERE extraction_source = 'visible_redactions' "
                "AND text IS NOT NULL AND text != '' AND text != '[REDACTED]'"
            ):
                coded_redactions_by_page.setdefault(pid, []).append(rtxt)
        except sqlite3.OperationalError:
            pass
        con.close()
    if anchor_jsonl is not None and anchor_jsonl.exists():
        with anchor_jsonl.open("r", encoding="utf-8") as af:
            for ln in af:
                if not ln.strip():
                    continue
                ar = json.loads(ln)
                pid = ar.get("page_id")
                if pid and ar.get("status", "ok") == "ok":
                    baselines[pid] = (ar.get("text") or "", ar.get("avg_conf"))

    flag_counts: Counter[str] = Counter()
    route_counts: Counter[str] = Counter()
    pass_cnt = 0
    fail_cnt = 0
    fidelity_checked = 0
    keep_baseline_cnt = 0

    out_queue.parent.mkdir(parents=True, exist_ok=True)
    with input_path.open("r", encoding="utf-8") as inf, out_queue.open("w", encoding="utf-8") as qf:
        for ln in inf:
            if not ln.strip():
                continue
            r = json.loads(ln)
            pid = r.get("page_id", "")
            base_txt, base_conf = baselines.get(pid, (None, r.get("legacy_mean_conf")))
            ev = evaluate_page(
                r,
                baseline_text=base_txt,
                baseline_mean_conf=base_conf,
                known_redaction_codes=coded_redactions_by_page.get(pid),
            )
            if ev["fidelity"].get("checked"):
                fidelity_checked += 1
            if ev["status"] == "strict_pass":
                pass_cnt += 1
            else:
                fail_cnt += 1
                for fl in ev["flags"]:
                    flag_counts[fl] += 1
                route_counts[ev["route"]] += 1
                if ev["keep_baseline_pending_review"]:
                    keep_baseline_cnt += 1
                qf.write(
                    json.dumps(
                        {
                            "page_id": r.get("page_id"),
                            "asset_id": r.get("asset_id"),
                            "page_number": r.get("page_number"),
                            "flags": ev["flags"],
                            "route": ev["route"],
                            "keep_baseline_pending_review": ev["keep_baseline_pending_review"],
                            "missing_numbers": ev["fidelity"].get("missing_numbers", []),
                            "missing_nouns": ev["fidelity"].get("missing_nouns", []),
                            "missing_redactions": ev["fidelity"].get("missing_redactions", []),
                            "missing_ns_places": ev["fidelity"].get("missing_ns_places", []),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

    total = pass_cnt + fail_cnt
    summary = {
        "input": str(input_path),
        "wall_seconds": round(time.time() - t0, 2),
        "total_pages": total,
        "strict_pass": pass_cnt,
        "strict_pass_pct": round(pass_cnt / max(1, total) * 100, 2),
        "flagged": fail_cnt,
        "flagged_pct": round(fail_cnt / max(1, total) * 100, 2),
        "baseline_fidelity_checked": fidelity_checked,
        "keep_baseline_pending_review": keep_baseline_cnt,
        "flag_counts": dict(flag_counts.most_common()),
        "escalation_routes": dict(route_counts.most_common()),
    }
    out_summary.parent.mkdir(parents=True, exist_ok=True)
    out_summary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", type=Path, required=True)
    ap.add_argument("--out-summary", type=Path, required=True)
    ap.add_argument("--out-queue", type=Path, required=True)
    ap.add_argument("--sqlite", type=Path, default=None, help="Optional canonical SQLite (read-only) for baseline fidelity checks.")
    ap.add_argument("--anchor-jsonl", type=Path, default=None, help="Optional CPU anchor JSONL (e.g. RapidOCR) for baseline fidelity checks.")
    args = ap.parse_args()
    summary = run_cli(args.input, args.out_summary, args.out_queue, args.sqlite, anchor_jsonl=args.anchor_jsonl)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
