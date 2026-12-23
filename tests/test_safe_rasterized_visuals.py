"""Behavior tests for ns-government-watch/scripts/extract_safe_rasterized_visuals.py."""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "ns-government-watch" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import extract_safe_rasterized_visuals as safe_vis


def test_pdf_bbox_to_pixel_box_flips_y_axis_cleanly() -> None:
    # Letter page 612x792 rendered at 2x -> 1224x1584; box at top-left quadrant
    box = safe_vis.pdf_bbox_to_pixel_box((61.2, 396.0, 306.0, 712.8), 612.0, 792.0, 1224, 1584)
    assert box == (122, 158, 612, 792)


def test_subpage_bbox_filter_rejects_tiny_icons_and_full_page_scans() -> None:
    assert safe_vis.is_candidate_subpage_bbox((50, 100, 450, 400), 612.0, 792.0) is True
    # Tiny 20x20 icon rejected
    assert safe_vis.is_candidate_subpage_bbox((10, 10, 30, 30), 612.0, 792.0) is False
    # Full-page scan (>85% area) rejected
    assert safe_vis.is_candidate_subpage_bbox((10, 10, 600, 780), 612.0, 792.0) is False


def test_dhash64_matches_identical_and_distinguishes_different_images() -> None:
    im1 = Image.new("RGB", (200, 120), "white")
    ImageDraw.Draw(im1).rectangle([10, 10, 100, 100], fill="navy")
    im2 = im1.resize((100, 60))
    im3 = Image.new("RGB", (200, 120), "white")
    ImageDraw.Draw(im3).rectangle([100, 10, 190, 100], fill="crimson")
    assert safe_vis.compute_dhash64(im1) == safe_vis.compute_dhash64(im2)
    assert safe_vis.compute_dhash64(im1) != safe_vis.compute_dhash64(im3)


def test_encode_avif_ffmpeg_produces_valid_avif(tmp_path: Path) -> None:
    im = Image.new("RGB", (201, 121), "steelblue")
    ImageDraw.Draw(im).rectangle([20, 20, 180, 100], fill="gold")
    out = tmp_path / "sample.avif"
    size = safe_vis.encode_avif_ffmpeg(im, out, crf=32)
    assert size > 100
    header = out.read_bytes()[:32]
    assert b"ftypavif" in header or b"ftypavis" in header
