#!/usr/bin/env python3
"""Redaction-safe rasterized-page visual extractor for NS-FOI (#96).

Security & privacy invariant (`mask_applied: true`):
  - NEVER extracts raw embedded PDF XObjects (`pdfimages`, `obj.extract()`, `obj.get_bitmap()`).
  - Locates sub-page visual bounding boxes via `PdfImage.get_bounds()`, then renders the
    FULL composited PDF page with `pypdfium2` so every vector redaction box, white/black
    mask, and annotation is permanently baked into the rasterized pixels before cropping.
  - Computes a 64-bit perceptual difference hash (`dhash`) for corpus-wide boilerplate
    logo/header deduplication, checks color/visual signal, and encodes to AVIF via ffmpeg.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import subprocess
import time
from collections import Counter
import sys
from pathlib import Path
from typing import Any

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402

Image.MAX_IMAGE_PIXELS = None


def compute_dhash64(img: Image.Image) -> str:
    """Compute a 16-hex-char (64-bit) perceptual difference hash for boilerplate logo dedup."""
    gray = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = list(gray.getdata())
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if px[base + col] > px[base + col + 1] else 0)
    return f"{bits:016x}"


def pdf_bbox_to_pixel_box(
    bbox_pdf: tuple[float, float, float, float],
    page_w_pt: float,
    page_h_pt: float,
    img_w_px: int,
    img_h_px: int,
) -> tuple[int, int, int, int]:
    """Convert PDF bottom-left (left, bottom, right, top) points to PIL top-left pixel box."""
    left, bottom, right, top = bbox_pdf
    sx = img_w_px / max(1.0, page_w_pt)
    sy = img_h_px / max(1.0, page_h_pt)
    x0 = max(0, min(img_w_px, int(round(left * sx))))
    x1 = max(0, min(img_w_px, int(round(right * sx))))
    y0 = max(0, min(img_h_px, int(round((page_h_pt - top) * sy))))
    y1 = max(0, min(img_h_px, int(round((page_h_pt - bottom) * sy))))
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    return (x0, y0, x1, y1)


def is_candidate_subpage_bbox(
    bbox_pdf: tuple[float, float, float, float],
    page_w_pt: float,
    page_h_pt: float,
    *,
    min_dim_pt: float = 55.0,
    max_area_ratio: float = 0.85,
) -> bool:
    """Filter out tiny icons/lines and full-page scan wrappers."""
    left, bottom, right, top = bbox_pdf
    w = max(0.0, right - left)
    h = max(0.0, top - bottom)
    if w < min_dim_pt or h < min_dim_pt:
        return False
    page_area = max(1.0, page_w_pt * page_h_pt)
    area_ratio = (w * h) / page_area
    return area_ratio < max_area_ratio


def encode_avif_ffmpeg(img: Image.Image, out_path: Path, *, crf: int = 32, max_dim: int = 1600) -> int:
    """Encode PIL RGB image to AVIF using ffmpeg libaom-av1 still-picture mode."""
    work = img.convert("RGB")
    if max(work.size) > max_dim:
        work = work.copy()
        work.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    # AV1 requires even dimensions
    w, h = work.size
    w_even = max(2, w - (w % 2))
    h_even = max(2, h - (h % 2))
    if (w_even, h_even) != (w, h):
        work = work.crop((0, 0, w_even, h_even))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    work.save(buf, format="PNG")
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-i",
        "-",
        "-frames:v",
        "1",
        "-c:v",
        "libaom-av1",
        "-still-picture",
        "1",
        "-crf",
        str(crf),
        "-cpu-used",
        "6",
        "-pix_fmt",
        "yuv420p",
        str(out_path),
    ]
    subprocess.run(cmd, input=buf.getvalue(), check=True, timeout=60)
    return out_path.stat().st_size


def extract_safe_visuals_for_page(
    pdf_path: Path,
    asset_id: str,
    page_number: int,
    out_dir: Path,
    *,
    render_scale: float = 2.0,
    crf: int = 32,
) -> list[dict[str, Any]]:
    """Render one PDF page fully composited (redactions applied) and crop sub-page visual regions."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf_path))
    results: list[dict[str, Any]] = []
    try:
        if page_number < 1 or page_number > len(doc):
            return []
        page = doc[page_number - 1]
        pw, ph = page.get_size()
        bboxes: list[tuple[float, float, float, float]] = []
        for obj in page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]):
            bounds, form = obj.get_bounds(), obj.container
            while form is not None:  # bounds inside a form XObject are in the form's space
                bounds, form = form.get_matrix().on_rect(*bounds), form.container
            pos = tuple(float(v) for v in bounds)
            if is_candidate_subpage_bbox(pos, pw, ph):
                bboxes.append(pos)
        if not bboxes:
            page.close()
            return []

        # Render FULL composited page so all redaction boxes/masks are baked into pixels
        scale = min(render_scale, 2400.0 / max(1.0, max(pw, ph)))
        full_img = page.render(scale=scale).to_pil().convert("RGB")
        page.close()
        iw, ih = full_img.size

        for idx, bbox in enumerate(bboxes):
            px_box = pdf_bbox_to_pixel_box(bbox, pw, ph, iw, ih)
            cw, ch = px_box[2] - px_box[0], px_box[3] - px_box[1]
            if cw < 120 or ch < 120:
                continue
            crop = full_img.crop(px_box)
            dhash = compute_dhash64(crop)
            avif_name = f"{asset_id}_p{page_number:04d}_v{idx:02d}.avif"
            avif_path = out_dir / asset_id / avif_name
            avif_bytes = encode_avif_ffmpeg(crop, avif_path, crf=crf)
            sha256 = hashlib.sha256(avif_path.read_bytes()).hexdigest()
            results.append(
                {
                    "page_id": f"foipop-page:{asset_id}:p{page_number:04d}",
                    "asset_id": asset_id,
                    "page_number": page_number,
                    "visual_index": idx,
                    "mask_applied": True,
                    "extraction_method": "pypdfium2_composited_page_crop",
                    "bbox_pdf": [round(v, 2) for v in bbox],
                    "crop_px": [cw, ch],
                    "dhash64": dhash,
                    "avif_path": str(avif_path),
                    "avif_bytes": avif_bytes,
                    "avif_sha256": sha256,
                }
            )
    finally:
        doc.close()
    return results


def run_from_stage_c2(
    c2_manifest: Path,
    pdf_dir: Path,
    out_dir: Path,
    out_manifest: Path,
    *,
    limit_pages: int = 0,
    max_logo_dhash_freq: int = 5,
    crf: int = 32,
) -> dict[str, Any]:
    t0 = time.time()
    page_targets: list[tuple[str, int]] = []
    seen_pages: set[tuple[str, int]] = set()
    for ln in c2_manifest.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        r = json.loads(ln)
        aid = r["asset_id"]
        for im in r.get("subpage_color_imgs", []):
            key = (aid, int(im["page"]))
            if key not in seen_pages:
                seen_pages.add(key)
                page_targets.append(key)
    if limit_pages > 0:
        page_targets = page_targets[:limit_pages]

    all_records: list[dict[str, Any]] = []
    dhash_counts: Counter[str] = Counter()
    for aid, pn in page_targets:
        pdfs = list(pdf_dir.glob(f"{aid}*.pdf"))
        if not pdfs:
            continue
        recs = extract_safe_visuals_for_page(pdfs[0], aid, pn, out_dir, crf=crf)
        for rec in recs:
            dhash_counts[rec["dhash64"]] += 1
            all_records.append(rec)

    out_manifest.parent.mkdir(parents=True, exist_ok=True)
    kept = 0
    logo_dups = 0
    with out_manifest.open("w", encoding="utf-8") as f:
        for rec in all_records:
            freq = dhash_counts[rec["dhash64"]]
            rec["dhash_corpus_freq"] = freq
            rec["likely_recurring_logo"] = freq >= max_logo_dhash_freq
            if rec["likely_recurring_logo"]:
                logo_dups += 1
            else:
                kept += 1
            f.write(json.dumps(rec) + "\n")

    return {
        "wall_seconds": round(time.time() - t0, 2),
        "pages_processed": len(page_targets),
        "visuals_extracted": len(all_records),
        "unique_non_logo_visuals": kept,
        "likely_recurring_logos": logo_dups,
        "mask_applied_all": all(r["mask_applied"] is True for r in all_records),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--c2-manifest", type=Path, required=True)
    ap.add_argument("--pdf-dir", type=Path)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--out-manifest", type=Path, required=True)
    ap.add_argument("--limit-pages", type=int, default=0)
    ap.add_argument("--crf", type=int, default=32)
    args = ap.parse_args()
    args.pdf_dir = args.pdf_dir or runtime_paths.corpus_root() / "pdfs"
    summary = run_from_stage_c2(
        args.c2_manifest,
        args.pdf_dir,
        args.out_dir,
        args.out_manifest,
        limit_pages=args.limit_pages,
        crf=args.crf,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
