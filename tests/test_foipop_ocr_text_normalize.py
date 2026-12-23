"""Behavior tests for ns-government-watch/scripts/foipop_ocr_text_normalize.py."""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "ns-government-watch" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from foipop_ocr_text_normalize import normalize_vlm_latex_markup


def test_cleans_real_wave2_vlm_latex_artifacts() -> None:
    raw = (
        r"Click \(\underline{\text{here}}\) or email \(\underline{\text{office@example.gov.test}}\). "
        r"Funding is up to \(\frac{1}{3}\) of costs at \(70 \mu g/m^3\) and \(1 \times 10^{-5}\) with PM\(_{10}\)."
    )
    cleaned = normalize_vlm_latex_markup(raw)
    assert cleaned == "Click here or email office@example.gov.test. Funding is up to 1/3 of costs at 70 µg/m³ and 1 × 10⁻⁵ with PM₁₀."


def test_plain_text_without_latex_is_untouched() -> None:
    plain = "General Conditions $815,396 — 14(1); 20(1) (see Section 12(1)(a)(i))."
    assert normalize_vlm_latex_markup(plain) == plain
