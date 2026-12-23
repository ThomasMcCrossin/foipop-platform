"""Unit tests for render_page_images_avif: pypdfium2 rendering + AVIF pipeline."""
from __future__ import annotations

import io
import re
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest
from PIL import Image

START = Path(__file__).resolve()
REPO_ROOT = next(
    p for p in START.parents
    if (p / "ns-government-watch" / "scripts" / "render_page_images_avif.py").is_file()
)
SCRIPTS = REPO_ROOT / "ns-government-watch" / "scripts"
SCRIPT_PATH = SCRIPTS / "render_page_images_avif.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import render_page_images_avif as pipe  # noqa: E402


# ---------------------------------------------------------------- synthetic PDFs

def _pdf_bytes(pages: list[dict]) -> bytes:
    """Build a valid uncompressed PDF in pure Python (synthetic, no PDF library)."""
    objs: list[bytes | None] = [None]

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs) - 1

    catalog = add(b"")
    pages_id = add(b"")
    kids: list[int] = []
    for spec in pages:
        width = spec.get("width", 612)
        height = spec.get("height", 792)
        rotate = spec.get("rotate", 0)
        content = spec.get(
            "content",
            (
                "1 1 1 rg 0 0 {w} {h} re f\n"
                "0.05 0.05 0.05 rg 72 108 468 540 re f\n"
                "1 0 0 rg 120 600 120 80 re f"
            ).format(w=width, h=height).encode("ascii"),
        )
        if isinstance(content, str):
            content = content.encode("ascii")
        stream_id = add(
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
        )
        rot = f" /Rotate {rotate}" if rotate else ""
        page_id = add(
            (
                f"<< /Type /Page /Parent {pages_id} 0 R "
                f"/MediaBox [0 0 {width} {height}] "
                f"/Contents {stream_id} 0 R{rot} >>"
            ).encode("ascii")
        )
        kids.append(page_id)
    objs[pages_id] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] "
        f"/Count {len(kids)} >>"
    ).encode("ascii")
    objs[catalog] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0] * len(objs)
    for i in range(1, len(objs)):
        offsets[i] = len(out)
        out += f"{i} 0 obj\n".encode("ascii") + (objs[i] or b"") + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs)}\n".encode("ascii") + b"0000000000 65535 f \n"
    for i in range(1, len(objs)):
        out += f"{offsets[i]:010d} 00000 n \n".encode("ascii")
    out += (
        f"trailer\n<< /Size {len(objs)} /Root {catalog} 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode("ascii")
    return bytes(out)


def make_pdf(path: Path, pages: int | list[dict] = 1) -> Path:
    if isinstance(pages, int):
        specs = [{} for _ in range(pages)]
    else:
        specs = pages
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_pdf_bytes(specs))
    return path


# ---------------------------------------------------------------- static guards

def test_source_has_no_copyleft_pdf_references():
    source = SCRIPT_PATH.read_text("utf-8")
    lowered = source.lower()
    banned_pkg = "py" + "mupdf"
    banned_mod = "fi" + "tz"
    for needle in (
        f"import {banned_mod}",
        f"from {banned_mod}",
        f"import {banned_pkg}",
        f"from {banned_pkg}",
        banned_pkg,
        banned_mod,
    ):
        assert needle not in lowered, f"unexpected {needle!r} in {SCRIPT_PATH}"
    assert "pypdfium2" in source


def test_docstring_is_clean_of_production_specifics():
    source = SCRIPT_PATH.read_text("utf-8")
    assert not re.search(r"foipop-release-[0-9a-f]{16}", source)
    assert "cf run workers-deploy" not in source
    assert "<your-r2-bucket>" in source


# ---------------------------------------------------------------- unit behaviour

def test_helpers_page_key_and_settings_tag():
    assert pipe.page_key("g7f6-bduy", 3) == "page-images/v1/g7f6-bduy/p0003.avif"
    assert pipe.settings_tag() == f"w{pipe.WIDTH}-q{pipe.QUALITY}-s{pipe.SPEED}-rgb"


def test_pdf_page_count_accuracy(tmp_path):
    one = make_pdf(tmp_path / "one.pdf", 1)
    three = make_pdf(tmp_path / "three.pdf", 3)
    assert pipe.pdf_page_count(str(one)) == 1
    assert pipe.pdf_page_count(str(three)) == 3


@pytest.mark.parametrize("page_number", [0, 4, -1, 99])
def test_render_page_pil_rejects_out_of_range(tmp_path, page_number):
    pdf = make_pdf(tmp_path / "three.pdf", 3)
    with pytest.raises(IndexError):
        pipe.render_page_pil(str(pdf), page_number)
    with pytest.raises(IndexError):
        pipe.render_page(str(pdf), page_number)


def test_render_page_pil_letter_dimensions_and_content(tmp_path):
    pdf = make_pdf(tmp_path / "letter.pdf", 1)
    img = pipe.render_page_pil(str(pdf), 1)
    assert isinstance(img, Image.Image)
    assert img.mode == "RGB"
    assert img.width == 1200
    assert img.height == 1553
    extrema = img.getextrema()
    assert all(lo < 50 for lo, _hi in extrema), extrema
    assert all(hi > 200 for _lo, hi in extrema), extrema


def test_render_page_pil_rotated_page_uses_landscape_size(tmp_path):
    pdf = make_pdf(
        tmp_path / "rotated.pdf",
        [
            {"width": 612, "height": 792, "rotate": 0},
            {"width": 612, "height": 792, "rotate": 90},
        ],
    )
    portrait = pipe.render_page_pil(str(pdf), 1)
    rotated = pipe.render_page_pil(str(pdf), 2)
    assert portrait.size == (1200, 1553)
    assert rotated.width == 1200
    assert rotated.width > rotated.height
    assert rotated.height == 928
    assert rotated.mode == "RGB"


def test_render_page_returns_valid_avif_bytes(tmp_path):
    pdf = make_pdf(tmp_path / "letter.pdf", 1)
    page_number, data, width, height = pipe.render_page(str(pdf), 1)
    assert page_number == 1
    assert (width, height) == (1200, 1553)
    assert isinstance(data, bytes) and len(data) > 32
    assert data[4:8] == b"ftyp"
    assert data[8:12] in (b"avif", b"avis") or b"avif" in data[4:12]


def test_encode_avif_directly_returns_avif_image():
    payload = pipe._encode_avif(Image.new("RGB", (1200, 1553), (10, 120, 220)))
    assert payload[4:8] == b"ftyp"
    assert payload[8:12] in (b"avif", b"avis") or b"avif" in payload[4:12]


def test_local_sink_writes_and_replaces(tmp_path):
    sink = pipe.LocalSink(tmp_path)
    sink.put("page-images/v1/a/p0001.avif", b"first", "sha1")
    dest = tmp_path / "page-images" / "v1" / "a" / "p0001.avif"
    assert dest.read_bytes() == b"first"
    sink.put("page-images/v1/a/p0001.avif", b"second", "sha2")
    assert dest.read_bytes() == b"second"
    assert not list(dest.parent.glob("*.part"))


def test_state_tracks_done_pages_and_assets(tmp_path):
    state = pipe.State(tmp_path / "state.sqlite")
    try:
        state.record_page("a", 1, "k1", "sha", 10, 1200, 1553)
        state.record_asset("a", 2, 2, "done")
        assert state.done_pages("a") == {1}
        assert state.finished_assets() == {"a"}
    finally:
        state.con.close()


def test_order_assets_pilot_first():
    assets = [("a", "p/a.pdf", 1), ("b", "p/b.pdf", 2), ("c", "p/c.pdf", 3)]
    ordered = pipe.order_assets(assets, ["c", "missing", "a"])
    assert [a[0] for a in ordered] == ["c", "a", "b"]


# ---------------------------------------------------------------- end to end

@pytest.fixture
def corpus(tmp_path):
    remote = tmp_path / "remote"
    make_pdf(remote / "2026" / "2026-00001-ABC__aaaa-1111.pdf", 3)
    make_pdf(remote / "2026" / "2026-00002-ABC__bbbb-2222.pdf", 2)
    listing = tmp_path / "listing.lsf"
    listing.write_text(
        "1;2026/2026-00001-ABC__aaaa-1111.pdf\n"
        "1;2026/2026-00002-ABC__bbbb-2222.pdf\n"
    )
    db = tmp_path / "canon.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE foipop_pages (asset_id TEXT, page_number INTEGER)")
    # bbbb-2222 claims 3 pages but the PDF has 2: must warn, never drop.
    con.executemany(
        "INSERT INTO foipop_pages VALUES (?,?)",
        [("aaaa-1111", n) for n in (1, 2, 3)]
        + [("bbbb-2222", n) for n in (1, 2, 3)],
    )
    con.commit()
    con.close()
    pilot = tmp_path / "pilot.txt"
    pilot.write_text("bbbb-2222\n")
    return tmp_path, remote, listing, db, pilot


def args_for(tmp, remote, listing, db, pilot):
    return [
        "--db", str(db), "--listing", str(listing), "--remote", str(remote),
        "--state", str(tmp / "state.sqlite"), "--spool", str(tmp / "spool"),
        "--out", str(tmp / "out"), "--pilot-first", str(pilot),
        "--workers", "2", "--uploads", "2",
    ]


def test_main_local_sink_pilot_warning_and_resume(corpus, monkeypatch):
    tmp, remote, listing, db, pilot = corpus

    def fake_fetch(remote_arg, rel, spool, asset_id):
        dest = spool / f"{asset_id}.pdf"
        shutil.copyfile(remote / rel, dest)
        return dest

    monkeypatch.setattr(pipe, "fetch_pdf", fake_fetch)
    assert pipe.main(args_for(*corpus)) == 0

    out = tmp / "out" / "page-images" / "v1"
    assert sorted(p.name for p in (out / "aaaa-1111").iterdir()) == ["p0001.avif", "p0002.avif", "p0003.avif"]
    assert sorted(p.name for p in (out / "bbbb-2222").iterdir()) == ["p0001.avif", "p0002.avif"]
    sample = (out / "aaaa-1111" / "p0001.avif").read_bytes()
    assert sample[4:8] == b"ftyp"
    assert sample[8:12] in (b"avif", b"avis") or b"avif" in sample[4:12]
    assert not (tmp / "spool").exists()

    con = sqlite3.connect(tmp / "state.sqlite")
    rows = con.execute("SELECT asset_id, width, height, settings FROM page_images ORDER BY 1, rowid").fetchall()
    assert len(rows) == 5
    assert all(r[1] == pipe.WIDTH and r[2] == 1553 and r[3] == "w1200-q38-s8-rgb" for r in rows)
    status = dict(con.execute("SELECT asset_id, warning FROM asset_status WHERE status='done'"))
    assert status == {"aaaa-1111": None, "bbbb-2222": "pdf_pages=2 expected=3"}
    first = con.execute("SELECT asset_id FROM page_images ORDER BY done_at, rowid LIMIT 1").fetchone()[0]
    assert first == "bbbb-2222"  # pilot list runs first
    con.close()

    # Resume: rerun after deleting outputs; nothing is re-rendered.
    for f in out.rglob("*.avif"):
        f.unlink()
    assert pipe.main(args_for(*corpus)) == 0
    assert not list(out.rglob("*.avif"))
