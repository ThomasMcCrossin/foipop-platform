"""Tests for ns-government-watch/scripts/foipop_text_visibility.py and its use at ingestion.

All PDFs are built here from invented words.
"""
from __future__ import annotations

import hashlib
import io
import json
import random
import shutil
import sqlite3
import stat
import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "ns-government-watch"
sys.path.insert(0, str(ROOT / "scripts"))

pdfium = pytest.importorskip("pypdfium2")

import foipop_text_visibility as visibility  # noqa: E402
import rescue_foipop_empty_pages as rescue  # noqa: E402

LINE = "BT /F 12 Tf 72 700 Td (quorvax blimtod) Tj ET"
COVER = " 70 695 150 18 re f"


def build_pdf(ops: str, *, annot: str | list[str] | None = None, image: bytes | None = None) -> bytes:
    """One 612x792 page; ``image`` is 160x20 grey samples exposed as /Im."""
    content = ops.encode()
    xobject = b"/XObject<</Im 6 0 R>>" if image else b""
    entries = [annot] if isinstance(annot, str) else annot or []
    first = 7 if image else 6
    annots = b"/Annots[%s]" % b" ".join(b"%d 0 R" % (first + i) for i in range(len(entries))) if entries else b""
    objs = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F 5 0 R>>" + xobject
        + b">>/Contents 4 0 R" + annots + b">>",
        b"<</Length %d>>stream\n" % len(content) + content + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    if image:
        data = zlib.compress(image)
        objs.append(b"<</Type/XObject/Subtype/Image/Width 160/Height 20/ColorSpace/DeviceGray"
                    b"/BitsPerComponent 8/Filter/FlateDecode/Length %d>>stream\n" % len(data) + data + b"\nendstream")
    objs.extend(entry.encode() for entry in entries)
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    out.write(b"".join(b"%010d 00000 n \n" % o for o in offsets))
    out.write(b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref))
    return out.getvalue()


def check(data: bytes, text: str | None = None) -> dict:
    document = pdfium.PdfDocument(data)
    page = document[0]
    result = visibility.check_page(page) if text is None else visibility.check_page(page, text)
    page.close()
    document.close()
    return result


def noisy_dark() -> bytes:
    rng = random.Random(1)
    return bytes(rng.randrange(0, 45) for _ in range(160 * 20))


def test_plain_page_is_clear():
    assert check(build_pdf(LINE)) == {"version": visibility.VERSION, "status": "clear",
                                      "unseen_words": 0, "words": 2}


def test_page_without_text_layer_is_clear():
    result = check(build_pdf("0 g 70 600 100 30 re f"))
    assert (result["status"], result["words"]) == ("clear", 0)


@pytest.mark.parametrize("fill", ["0 g", ".5 g", "1 g", "0.8 0.1 0.1 rg"])
def test_filled_box_over_text_is_covered(fill):
    result = check(build_pdf(f"{LINE} {fill}{COVER}"))
    assert (result["status"], result["unseen_words"], result["words"]) == ("covered", 2, 2)


@pytest.mark.parametrize("box", ["70 703 150 18 re f", "70 690 150 14 re f"])
def test_covered_text_crossed_by_the_edge_of_the_box_is_covered(box):
    # White text: only the edge of the grey box gives its letters any contrast.
    result = check(build_pdf(f"1 g {LINE} .5 g {box}"))
    assert (result["status"], result["unseen_words"]) == ("covered", 2)


def test_covering_box_with_visible_label_elsewhere():
    ops = f"{LINE} 0 g{COVER} 300 600 100 30 re f 1 g BT /F 12 Tf 310 610 Td (label) Tj ET"
    result = check(build_pdf(ops))
    assert (result["status"], result["unseen_words"], result["words"]) == ("covered", 2, 3)


def test_white_text_on_black_box_is_clear():
    result = check(build_pdf(f"0 g{COVER} 1 g {LINE}"))
    assert (result["status"], result["words"]) == ("clear", 2)


def test_noisy_dark_image_over_text_is_covered():
    result = check(build_pdf(f"{LINE} q 160 0 0 20 68 694 cm /Im Do Q", image=noisy_dark()))
    assert (result["status"], result["unseen_words"]) == ("covered", 2)


def test_off_page_text_is_covered():
    result = check(build_pdf("BT /F 12 Tf 700 700 Td (quorvax) Tj ET"))
    assert (result["status"], result["unseen_words"]) == ("covered", 1)


@pytest.mark.parametrize("subtype", [
    "<</Type/Annot/Subtype/Redact/Rect[70 695 220 713]>>",
    "<</Type/Annot/Subtype/Square/Rect[70 695 220 713]/C[0 0 0]/IC[0 0 0]>>",
])
def test_annotation_over_text_is_covered(subtype):
    result = check(build_pdf(LINE, annot=subtype))
    assert (result["status"], result["unseen_words"]) == ("covered", 2)


def test_failure_while_checking_is_unsure(monkeypatch):
    def fail(*_args, **_kwargs):
        raise RuntimeError("no geometry")

    monkeypatch.setattr(visibility.pdfium_c, "FPDFText_GetCharBox", fail)
    assert check(build_pdf(LINE))["status"] == "unsure"


def ingest(tmp_path, monkeypatch, data: bytes) -> tuple[dict, list]:
    if shutil.which("pdftotext") is None:
        pytest.skip("pdftotext missing")
    seen: list = []

    def engine(image):
        seen.append(image)
        return [([[0, 0], [100, 0], [100, 20], [0, 20]], "zeppig", 0.9)], None

    monkeypatch.setattr(rescue, "ocr_engine", lambda: engine)
    path = tmp_path / "page.pdf"
    path.write_bytes(data)
    task = {"asset_id": "test-0001", "page_number": 1, "reason": "new_package",
            "prior_text_source": None, "bucket": None, "pdf_path": str(path)}
    return rescue.process_page(task), seen


BODY = "BT /F 12 Tf 72 700 Td (quorvax blimtod vendrel ashcombe prindle wexmoor) Tj 0 -20 Td (ombry talvek) Tj ET"


def test_ingestion_uses_text_layer_of_uncovered_page(tmp_path, monkeypatch):
    rec, seen = ingest(tmp_path, monkeypatch, build_pdf(BODY))
    assert "quorvax" in rec["text"] and rec["text_source"] == "embedded_text"
    assert rec["text_visibility"]["status"] == "clear" and not seen


def test_ingestion_drops_text_layer_of_covered_page(tmp_path, monkeypatch):
    rec, seen = ingest(tmp_path, monkeypatch, build_pdf(f"{BODY} 0 g 70 695 400 18 re f"))
    assert "quorvax" not in rec["text"]
    assert rec["text"] == "zeppig" and rec["text_source"] == rescue.OCR_SOURCE
    assert rec["text_visibility"]["status"] == "covered" and len(seen) == 1


@pytest.mark.parametrize("data", [
    build_pdf(BODY, annot="<</Type/Annot/Subtype/Redact/Rect[70 695 470 713]>>"),
    build_pdf(BODY, annot="<</Type/Annot/Subtype/Square/Rect[70 695 470 713]/C[0 0 0]/IC[0 0 0]>>"),
])
def test_ocr_image_hides_annotated_area(tmp_path, monkeypatch, data):
    rec, seen = ingest(tmp_path, monkeypatch, data)
    assert "quorvax" not in rec["text"]
    scale = rescue.RENDER_DPI / 72
    area = seen[0][int((792 - 711) * scale):int((792 - 697) * scale), int(72 * scale):int(460 * scale)]
    assert area.max() < 40


def test_ingestion_drops_text_layer_when_check_is_unsure(tmp_path, monkeypatch):
    monkeypatch.setattr(visibility, "check_page", lambda page, text=None: {
        "version": visibility.VERSION, "status": "unsure", "unseen_words": 0, "words": 0})
    rec, _ = ingest(tmp_path, monkeypatch, build_pdf(BODY))
    assert "quorvax" not in rec["text"] and rec["text"] == "zeppig"


@pytest.mark.parametrize("ink", ["0 g", "1 g"])
def test_label_printed_over_a_filled_box_is_unsure(ink):
    box, label = ("1 g", "0 g") if ink == "0 g" else ("0 g", "1 g")
    ops = (f"BT /F 12 Tf 72 700 Td (Quorv) Tj ET {box} 70 695 60 18 re f "
           f"{label} BT /F 12 Tf 72 700 Td (s. 20\\(1\\) z9) Tj ET")
    assert check(build_pdf(ops))["status"] == "unsure"


def test_identical_words_printed_twice_are_clear():
    ops = f"{LINE} BT /F 12 Tf 72.6 699.6 Td (quorvax blimtod) Tj ET"
    assert check(build_pdf(ops))["status"] == "clear"


@pytest.mark.parametrize("hidden", [
    "BT /F 0.001 Tf 72 600 Td (vendrel) Tj ET",
    "BT /F 12 Tf 0 Tz 72 600 Td (vendrel) Tj ET",
])
def test_supplied_word_absent_from_the_layer_is_not_clear(hidden):
    data = build_pdf(f"{LINE} {hidden}")
    assert check(data, "quorvax blimtod vendrel")["status"] != "clear"
    assert check(data, "quorvax blim-\ntod")["status"] in ("clear", "covered")


def test_supplied_text_matching_is_tolerant_of_marks_and_soft_hyphens():
    assert check(build_pdf(LINE), "Quorv\u00e1x blim\u00adtod, ok 42")["status"] == "clear"


@pytest.mark.parametrize("hidden", ["0.001 Tf", "12 Tf 0 Tz"])
def test_ingestion_drops_text_with_words_absent_from_the_layer(tmp_path, monkeypatch, hidden):
    data = build_pdf(f"{BODY} BT /F {hidden} 72 600 Td (yimsel) Tj ET")
    rec, _ = ingest(tmp_path, monkeypatch, data)
    assert "yimsel" not in rec["text"]


def test_unreadable_annotation_still_reads_the_rendered_page(tmp_path, monkeypatch):
    data = build_pdf(BODY, annot=["42", "<</Type/Annot/Subtype/Redact/Rect[70 695 470 713]>>"])
    rec, seen = ingest(tmp_path, monkeypatch, data)
    assert rec["page_status"] != "extraction_failed" and rec["text"] == "zeppig"
    assert rec["text_visibility"]["status"] == "unsure"
    assert rec["text_visibility"]["annotations_unreadable"] is True
    scale = rescue.RENDER_DPI / 72
    area = seen[0][int((792 - 711) * scale):int((792 - 697) * scale), int(72 * scale):int(460 * scale)]
    assert area.max() < 40


def test_cli_writes_one_status_per_embedded_text_page(tmp_path, capsys):
    pdf_dir = tmp_path / "pdfs" / "2026"
    pdf_dir.mkdir(parents=True)
    files = {"open-0001": build_pdf(LINE), "boxd-0002": build_pdf(f"{LINE} 0 g{COVER}"),
             "junk-0003": b"not a pdf", "diff-0005": build_pdf(LINE), "none-0006": build_pdf(LINE)}
    for asset_id, data in files.items():
        (pdf_dir / f"ref__{asset_id}.pdf").write_bytes(data)
    hashes = {asset_id: hashlib.sha256(data).hexdigest() for asset_id, data in files.items()}
    hashes.update({"diff-0005": "0" * 64, "none-0006": None, "gone-0004": "1" * 64})
    database = tmp_path / "db.sqlite"
    con = sqlite3.connect(database)
    con.execute("CREATE TABLE foipop_packages (asset_id TEXT PRIMARY KEY, pdf_sha256 TEXT)")
    con.execute("CREATE TABLE foipop_pages (asset_id TEXT, page_number INTEGER, text TEXT, text_source TEXT)")
    con.executemany("INSERT INTO foipop_packages VALUES (?,?)", hashes.items())
    text = "quorvax blimtod\n"
    rows = [(asset_id, 1, text, "embedded_text") for asset_id in hashes]
    rows += [("open-0001", 2, text, "embedded_text"), ("open-0001", 3, "", "embedded_text"),
             ("open-0001", 4, text, "ocr")]
    con.executemany("INSERT INTO foipop_pages VALUES (?,?,?,?)", rows)
    con.commit()
    con.close()
    out = tmp_path / "out.jsonl"
    assert visibility.main(["--database", str(database), "--pdf-dir", str(tmp_path / "pdfs"),
                            "--out", str(out), "--workers", "2"]) == 0
    records = [json.loads(line) for line in out.read_text().splitlines()]
    assert {(r["asset_id"], r["page_number"]): r["status"] for r in records} == {
        ("open-0001", 1): "clear", ("open-0001", 2): "unsure", ("boxd-0002", 1): "covered",
        ("junk-0003", 1): "unsure", ("gone-0004", 1): "unsure", ("diff-0005", 1): "unsure",
        ("none-0006", 1): "unsure"}
    assert {r["text_sha256"] for r in records} == {hashlib.sha256(text.encode()).hexdigest()}
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    printed = capsys.readouterr().out
    assert "pages=7 clear=1 covered=1 unsure=5" in printed and "quorvax" not in printed


def masked(data: bytes) -> str | None:
    document = pdfium.PdfDocument(data)
    page = document[0]
    text = visibility.masked_text(page)
    page.close()
    document.close()
    return text


def test_masking_replaces_only_the_covered_words():
    line = "BT /F 12 Tf 72 700 Td (before quorvax blimtod, after) Tj 0 -30 Td (second line) Tj ET"
    # "before " ends near x=110 and ", after" starts near x=202 in 12pt Helvetica.
    assert masked(build_pdf(f"{line} 0 g 110 695 90 18 re f")) == "before [Redacted] after\n\nsecond line"


def test_masking_replaces_a_word_with_one_covered_letter():
    assert masked(build_pdf(f"{LINE} 0 g 70 695 9 18 re f")) == "[Redacted] blimtod"


def test_masking_leaves_visible_text_alone():
    assert masked(build_pdf(LINE)) == "quorvax blimtod"


def test_masking_refuses_a_page_it_cannot_read(monkeypatch):
    label = "1 g BT /F 12 Tf 74 700 Td (labels here) Tj ET"
    assert masked(build_pdf(f"{LINE} 0 g{COVER} {label}")) is None

    def fail(*args, **kwargs):
        raise ValueError("unreadable")

    monkeypatch.setattr(visibility, "_examine", fail)
    assert masked(build_pdf(LINE)) is None


def test_word_crossed_only_at_its_top_by_other_ink_is_not_published():
    # A drawn squiggle (not text) runs over the top of the covered words.
    ops = f"{LINE} 0.8 g{COVER} 0 g " + " ".join(f"{x} 706 2 8 re f" for x in range(72, 160, 5))
    assert check(build_pdf(ops))["status"] == "unsure"
    assert masked(build_pdf(ops)) == "[Redacted]"


SIDEWAYS = "BT /F 12 Tf 0 1 -1 0 300 300 Tm (quorvax blimtod) Tj ET"


@pytest.mark.parametrize("ops", [
    f"1 g {SIDEWAYS} 0 g 297 295 12 120 re f",
    f"1 g {SIDEWAYS} .5 g 280 295 14 120 re f",
])
def test_sideways_text_crossed_by_the_edge_of_a_box_is_covered(ops):
    assert check(build_pdf(ops))["status"] == "covered"
    assert masked(build_pdf(ops)) == "[Redacted]"


@pytest.mark.parametrize("ops", [
    f"{SIDEWAYS} 0 g 295.5 295 12 120 re f",
    f"{SIDEWAYS} .8 g 288 295 16 120 re f 0 g " + " ".join(f"288 {y} 8 2 re f" for y in range(298, 400, 5)),
])
def test_sideways_text_showing_only_a_strip_is_not_published(ops):
    result = check(build_pdf(ops))["status"]
    assert result in ("covered", "unsure")
    assert "quorvax" not in (masked(build_pdf(ops)) or "") and "blimtod" not in (masked(build_pdf(ops)) or "")


def test_plain_sideways_text_is_clear():
    assert check(build_pdf(SIDEWAYS))["status"] == "clear"
    assert masked(build_pdf(SIDEWAYS)) == "quorvax blimtod"


@pytest.mark.parametrize("ops", [
    "BT /F 12 Tf 72 700 Td (A) Tj ET 0 g 72 695 8.004 18 re f",
    "BT /F 12 Tf 72 700 Td (x) Tj ET .5 g 72 695 6 18 re f",
    "1 g BT /F 12 Tf 72 700 Td (7) Tj ET .5 g 75 690 60 30 re f",
    "BT /F 12 Tf 72 700 Td (1) Tj ET .8 g 68 695 20 18 re f 0 g 74 706 2 8 re f",
])
def test_covered_single_character_is_not_published(ops):
    assert check(build_pdf(ops))["status"] in ("covered", "unsure")
    assert masked(build_pdf(ops)) in ("[Redacted]", None)


@pytest.mark.parametrize("letter", ["I", "l", "1", "i", "J", "t", "7", "A"])
@pytest.mark.parametrize("ground", ["", ".9 g 60 690 60 30 re f 0 g "])
def test_visible_single_character_is_clear(letter, ground):
    data = build_pdf(f"{ground}BT /F 12 Tf 72 700 Td ({letter}) Tj ET")
    assert check(data)["status"] == "clear"
    assert masked(data) == letter


def test_covered_signs_standing_alone_are_masked():
    text = "BT /F 12 Tf 72 700 Td (quorvax $ @ quorvax) Tj ET"
    out = masked(build_pdf(f"{text} 0 g 114 695 40 18 re f"))
    assert "$" not in out and "@" not in out and "[Redacted]" in out
    assert masked(build_pdf(text)) == "quorvax $ @ quorvax"
