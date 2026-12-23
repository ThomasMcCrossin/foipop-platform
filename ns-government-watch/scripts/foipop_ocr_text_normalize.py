#!/usr/bin/env python3
"""Lossless OCR markup normalization for VLM outputs (PaddleOCR-VL-1.6 / Chandra OCR 2).

Cleans VLM-emitted inline LaTeX wrappers (e.g. \\(\\underline{\\text{office@example.gov.test}}\\),
\\(\\frac{1}{3}\\), \\(70 \\mu g/m^3\\), \\(1 \\times 10^{-5}\\)) into clean Unicode/plain text
for SQLite FTS5 indexing and public rendering without altering raw JSONL provenance.
"""
from __future__ import annotations

import re

_INLINE_LATEX_RE = re.compile(r"\\\(([^()]{1,200}|(?:[^\\]|\\(?!\)))*?)\s*\\\)")
_SUP_MAP = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
_SUB_MAP = str.maketrans("0123456789+-", "₀₁₂₃₄₅₆₇₈₉₊₋")


def _clean_latex_body(body: str) -> str:
    s = body.strip()
    # Unwrap common formatting commands (repeat twice for nested \underline{\text{...}})
    for _ in range(3):
        prev = s
        s = re.sub(r"\\(?:underline|text|textbf|textit|mathrm|mathbf|operatorname)\{([^{}]*)\}", r"\1", s)
        if s == prev:
            break
    s = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"\1/\2", s)
    # Scientific/unit exponents and subscripts (e.g. m^3 -> m³, 10^{-5} -> 10⁻⁵, CO_2 -> CO₂)
    s = re.sub(r"\^\{([0-9+-]{1,4})\}", lambda m: m.group(1).translate(_SUP_MAP), s)
    s = re.sub(r"\^([0-9])", lambda m: m.group(1).translate(_SUP_MAP), s)
    s = re.sub(r"_\{([0-9+-]{1,4})\}", lambda m: m.group(1).translate(_SUB_MAP), s)
    s = re.sub(r"_([0-9])", lambda m: m.group(1).translate(_SUB_MAP), s)
    s = re.sub(r"\\mu\s+(?=[A-Za-z])", "µ", s)
    for src, dst in (
        (r"\times", "×"),
        (r"\cdot", "·"),
        (r"\mu", "µ"),
        (r"\pm", "±"),
        (r"\leq", "≤"),
        (r"\geq", "≥"),
        (r"\neq", "≠"),
        (r"\approx", "≈"),
        (r"\degree", "°"),
        (r"\%", "%"),
        (r"\$", "$"),
        (r"\&", "&"),
        (r"\_", "_"),
    ):
        s = s.replace(src, dst)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def normalize_vlm_latex_markup(text: str) -> str:
    """Replace inline LaTeX \\(...\\) formatting artifacts with clean Unicode plain text."""
    if not text or r"\(" not in text:
        return text
    return _INLINE_LATEX_RE.sub(lambda m: _clean_latex_body(m.group(1)), text)
