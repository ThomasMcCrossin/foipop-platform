"""FOIPOP statutory exemption sections cited in released text.

One rule shared by the record facet (``exemption``) and the /transparency builder, so a
transparency count links to a /records filter that returns the same records (#120).
"""
from __future__ import annotations

import re
from typing import Any, Iterable

CODES = ("12(1)", "13(1)", "14(1)", "15(1)", "16", "17(1)", "18(1)", "19(1)", "20(1)", "21(1)")
FOIPOP_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:s\.?[ \t]*)?(12\(1\)|13\(1\)|14\(1\)|15\(1\)|17\(1\)|18\(1\)|19\(1\)|20\(1\)|21\(1\))(?![A-Za-z0-9])"
)
SEC16_RE = re.compile(r"\b(?:s\.?\s*16|section\s+16)\b", re.I)


def cited(text: str) -> set[str]:
    """Sections printed in one passage of text."""
    if not text:
        return set()
    found = set(FOIPOP_RE.findall(text))
    if SEC16_RE.search(text):
        found.add("16")
    return found


def strings(value: Any) -> Iterable[str]:
    """Every string in a block's content, tables and lists included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from strings(child)
