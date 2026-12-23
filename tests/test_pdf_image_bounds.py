"""Image placement on synthetic PDF pages, for both scripts that measure it."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "ns-government-watch" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import extract_safe_rasterized_visuals as safe_vis
import rescue_foipop_empty_pages as rescue

PAGE_W, PAGE_H = 612, 792
# Left, bottom, right, top of the image on the page, in PDF points.
EXPECTED = (180.0, 220.0, 380.0, 380.0)


def _stream(entries: str, data: str) -> str:
    return f"<< {entries} /Length {len(data)} >>\nstream\n{data}\nendstream"


def _write_pdf(path: Path, page_ops: str, forms: list[str]) -> Path:
    """One page painting ``/X0``; each form paints the next one and the last is the image."""
    xobjects = [
        _stream(
            "/Type /XObject /Subtype /Form /BBox [0 0 612 792] /Matrix [1 0 0 1 10 20] "
            f"/Resources << /XObject << /X0 {6 + i} 0 R >> >>",
            ops,
        )
        for i, ops in enumerate(forms)
    ]
    xobjects.append(_stream(
        "/Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB "
        "/BitsPerComponent 8 /Filter /ASCIIHexDecode",
        "1f4e79" * 4 + ">",
    ))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] /Contents 4 0 R "
        "/Resources << /XObject << /X0 5 0 R >> >> >>",
        _stream("", page_ops),
        *xobjects,
    ]
    out = b"%PDF-1.7\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("ascii")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode("ascii")
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    path.write_bytes(out)
    return path


# Every layout puts the image on the same page rectangle.
LAYOUTS = {
    "direct": ("q 200 0 0 160 180 220 cm /X0 Do Q", []),
    "in_form": ("q 2 0 0 2 100 100 cm /X0 Do Q", ["q 100 0 0 80 30 40 cm /X0 Do Q"]),
    "in_nested_form": (
        "q 2 0 0 2 100 100 cm /X0 Do Q",
        ["q 1 0 0 1 5 5 cm /X0 Do Q", "q 100 0 0 80 15 15 cm /X0 Do Q"],
    ),
}


@pytest.fixture(params=sorted(LAYOUTS))
def image_pdf(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    return _write_pdf(tmp_path / f"{request.param}.pdf", *LAYOUTS[request.param])


def test_safe_visuals_locate_the_image_on_the_page(image_pdf: Path, tmp_path: Path) -> None:
    records = safe_vis.extract_safe_visuals_for_page(image_pdf, "demo-0001", 1, tmp_path / "out")
    assert [r["bbox_pdf"] for r in records] == [list(EXPECTED)]


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="Poppler absent")
def test_process_page_measures_image_cover(image_pdf: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rescue, "ocr_engine", lambda: lambda _image: ([], None))
    record = rescue.process_page({
        "asset_id": "demo-0001", "page_number": 1, "reason": "pending_ocr",
        "prior_text_source": None, "bucket": None, "pdf_path": str(image_pdf),
    })
    assert record["page_status"] != "extraction_failed", record.get("error")
    left, bottom, right, top = EXPECTED
    assert record["image_count"] == 1
    assert record["image_cover"] == round((right - left) * (top - bottom) / (PAGE_W * PAGE_H), 3)
