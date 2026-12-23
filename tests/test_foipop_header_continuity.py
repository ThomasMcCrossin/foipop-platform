"""Review-final P1-C: an inherited column header must belong to the same printed table.

WP2 only inherits a header from an earlier page when that page prints the header of the
data page's table (labels over the same columns, the same column edges under it, the
table running on to the page foot, no other table in between). WP4 re-runs the same-table
check on its own from the candidate's cell geometry and the PDF, so a candidate built by
the old inheritance rule is refused. The reviewer's synthetic counterexamples are H2
(unrelated table), H2b (header past a different table), H4 (another column order) and H5
(fewer labels than columns).
"""
from pathlib import Path
import shutil
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "ns-government-watch/scripts"
sys.path.insert(0, str(SCRIPTS))
import foipop_native_table_extract as native  # noqa: E402
import foipop_table_dataset_adapter as adapter  # noqa: E402
import foipop_seal_issuer as issuer  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("pdftotext"), reason="Poppler absent")

COLS = [(72, "l"), (300, "r"), (420, "r")]
TOP, FOOT, LEAD = 740, 60, 14


def body(start, count, kind="a"):
    if kind == "a":     # facility / year / amount
        return [[f"Facility {i}", str(2000 + i % 20), str(90 + i * 37)]
                for i in range(start, start + count)]
    return [[f"Route {i}", str(i % 40 + 1), str(1000 + i * 53)]   # road / km / cost
            for i in range(start, start + count)]


def page(rows, cols=COLS, y=TOP):
    def draw(c):
        c.setFont("Helvetica", 8)
        yy = y
        for row in rows:
            if row is None:
                yy -= LEAD
                continue
            for (x, align), text in zip(cols, row):
                if text:
                    (c.drawString if align == "l" else c.drawRightString)(x, yy, text)
            yy -= LEAD
    return draw


def full(header=None, kind="a", start=1, cols=COLS):
    """A page whose table runs from the top to the page foot (a continued table)."""
    rows = ([header] if header else []) + body(start, (TOP - FOOT) // LEAD + (0 if header else 1), kind)
    return page(rows, cols)


def build(tmp_path, name, pages):
    from reportlab.pdfgen import canvas
    pdf = tmp_path / f"{name}.pdf"
    c = canvas.Canvas(str(pdf), pagesize=(612, 792), invariant=1)
    for draw in pages:
        draw(c)
        c.showPage()
    c.save()
    return pdf


def last_page_dataset(tmp_path, name, pages):
    pdf = build(tmp_path, name, pages)
    document = native.extract([(name, len(pages))], pdf_dir=tmp_path, raster_dir=tmp_path / "r",
                              render=False)
    assert len(document["datasets"]) == 1, document["refusals"]
    return pdf, document, document["datasets"][0]


def header_of(dataset):
    head = dataset["parts"][0]
    return head["page_number"], [c["raw"] for c in head["header_cells"]]


HEADER = ["Facility", "Year", "Amount"]
DATA = page(body(500, 20))                       # the continuation page asked for


def test_a_continued_table_inherits_its_header_across_body_pages(tmp_path):
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "good", [full(HEADER), full(start=60), DATA])
    assert [p["page_number"] for p in dataset["parts"]] == [1, 3]
    assert header_of(dataset) == (1, HEADER)


def test_h2_unrelated_headerless_table_inherits_nothing(tmp_path):
    """p.1 table A ends mid-page; p.2 is an unrelated table in the same column positions."""
    short_a = page([HEADER, None] + body(1, 8))
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "h2", [short_a, page(body(1, 8, "b"))])
    assert [p["page_number"] for p in dataset["parts"]] == [2]
    assert not dataset["parts"][0]["header_cells"]


def test_h2b_header_is_not_taken_past_a_different_table(tmp_path):
    """A full-page different table (other column edges) between header and data page."""
    other = full(kind="b", cols=[(72, "l"), (210, "r"), (520, "r")])
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "h2b", [full(HEADER), other, DATA])
    assert [p["page_number"] for p in dataset["parts"]] == [3]
    # The reviewer's H2b: short table A, then pages of a third headerless table.
    filler = page(body(1, 29, "b"))
    short_a = page([HEADER, None] + body(1, 8))
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "h2b2", [short_a, filler, filler, DATA])
    assert [p["page_number"] for p in dataset["parts"]] == [4]


def test_nearer_header_of_the_same_columns_wins(tmp_path):
    """A table that restarts with its own header on p.2 is the one the data page continues."""
    restart = full(["Route", "Km", "Cost"], kind="b")
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "near", [full(HEADER), restart, DATA])
    assert header_of(dataset) == (2, ["Route", "Km", "Cost"])


def test_h4_header_in_another_column_order_is_not_inherited(tmp_path):
    reordered = [(110, "r"), (160, "l"), (420, "r")]
    rows = [["Amount", "Facility", "Year"]] + [[a, f, y] for f, y, a in body(1, 48)]
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "h4", [page(rows, reordered), DATA])
    assert [p["page_number"] for p in dataset["parts"]] == [2]


def test_h5_fewer_labels_than_columns(tmp_path):
    """Same table: the unlabelled column stays unlabelled. Unrelated table: nothing."""
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "h5", [full(["Facility", "", "Amount"]), DATA])
    assert header_of(dataset) == (1, ["Facility", "", "Amount"])
    short = page([["Facility", "", "Total"], None] + body(1, 8))
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "h5short", [short, page(body(1, 8, "b"))])
    assert [p["page_number"] for p in dataset["parts"]] == [2]


def test_header_with_more_columns_than_the_data_page_is_not_inherited(tmp_path):
    four = [(72, "l"), (300, "r"), (420, "r"), (520, "r")]
    rows = [HEADER + ["Total"]] + [r + [str(7 * i)] for i, r in enumerate(body(1, 48))]
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "four", [page(rows, four), DATA])
    assert [p["page_number"] for p in dataset["parts"]] == [2]


def test_h3_letterhead_line_is_not_a_header(tmp_path):
    def letter(c):
        c.setFont("Helvetica", 10)
        c.drawString(72, 740, "Department of Health")
        c.drawString(300, 740, "Halifax")
        c.drawString(400, 740, "Nova Scotia")
        c.drawString(72, 700, "Dear Applicant:")
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "h3", [letter, DATA])
    assert [p["page_number"] for p in dataset["parts"]] == [2]


# --------------------------------------------------------------- WP4, independently

def _old_groups_to_columns(groups, bands):
    """The pre-fix mapping: a colliding label was shifted onto the next column."""
    columns, previous = [], -1
    for group in groups:
        centre = (min(w["pt_box"][0] for w in group) + max(w["pt_box"][2] for w in group)) / 2
        index = next((j for j, (lo, hi) in enumerate(bands) if lo - 0.5 <= centre <= hi + 0.5), None)
        if index is None:
            index = min(range(len(bands)), key=lambda k: abs((bands[k][0] + bands[k][1]) / 2 - centre))
        index = max(index, previous + 1)
        if index >= len(bands):
            return None
        columns.append(index)
        previous = index
    return columns


def _old_inherited_header(pdf, page, bands, cache=None, data_receipt=None):
    """The pre-fix WP2 rule: the first earlier page with a mappable all-text line."""
    for candidate in range(page - 1, 0, -1):
        found = native._visual_lines(pdf, candidate)
        if found is None:
            continue
        lines, receipt = found
        line, groups = native._printed_header_line(lines)
        if groups is None:
            continue
        columns = _old_groups_to_columns(groups, bands)
        if columns is None or len(set(columns)) < max(2, len(bands) - 2):
            continue
        cells = native._header_cells_from_groups(groups, columns, bands, line)
        bbox = [min(c["source_bbox"][0] for c in cells), min(c["source_bbox"][1] for c in cells),
                max(c["source_bbox"][2] for c in cells), max(c["source_bbox"][3] for c in cells)]
        return candidate, cells, bbox, receipt
    return None


def forged_candidate(tmp_path, monkeypatch, name, pages):
    """The candidate the old inheritance rule produced for the data page (last page)."""
    monkeypatch.setattr(native, "_inherited_header", _old_inherited_header)
    pdf = build(tmp_path, name, pages)
    document = native.extract([(name, len(pages))], pdf_dir=tmp_path, raster_dir=tmp_path / "r",
                              render=False)
    monkeypatch.undo()
    record = adapter.candidate_from_native(document)[0]
    return pdf, record["candidate"]


@pytest.mark.parametrize("name, pages", [
    ("h2", [page([HEADER, None] + body(1, 8)), page(body(1, 8, "b"))]),
    ("h2b", [page([HEADER, None] + body(1, 8)), page(body(1, 29, "b")), page(body(1, 29, "b")), DATA]),
    ("h2bfull", [full(HEADER), full(kind="b", cols=[(72, "l"), (210, "r"), (520, "r")]), DATA]),
    ("h4", [page([["Amount", "Facility", "Year"]] + [[a, f, y] for f, y, a in body(1, 48)],
                 [(110, "r"), (160, "l"), (420, "r")]), DATA]),
    ("h5", [page([["Facility", "", "Total"], None] + body(1, 8)), page(body(1, 8, "b"))]),
])
def test_issuer_refuses_an_inherited_header_from_another_table(tmp_path, monkeypatch, name, pages):
    pdf, candidate = forged_candidate(tmp_path, monkeypatch, name, pages)
    head = candidate["parts"][0]
    assert head["page_number"] < candidate["parts"][1]["page_number"], "the old rule inherited"
    with pytest.raises(issuer.DatasetRejected) as info:
        issuer.check_inherited_header(candidate, pdf)
    assert str(info.value) == "inherited_header_not_same_table"


def test_issuer_accepts_the_header_of_a_continued_table(tmp_path, monkeypatch):
    pdf, candidate = forged_candidate(tmp_path, monkeypatch, "good",
                                      [full(HEADER), full(start=60), DATA])
    assert [p["page_number"] for p in candidate["parts"]] == [1, 3]
    issuer.check_inherited_header(candidate, pdf)


# --------------------------------------------- gap 4: a header printed on two lines (icfv)

def two_line_header(bold=True, units=("", "(yyyy)", "($ CAD)")):
    """A header page whose labels continue on a second printed line (icfv p.4 shape): the
    header lines in a bold face, the body regular, the first body row's label wrapped onto a
    text-only line above its numbers ("Keltic Drive Sydney Nova" over row 1)."""
    rows = body(1, (TOP - FOOT) // LEAD - 3)

    def draw(c):
        face = "Helvetica-Bold" if bold else "Helvetica"
        for y, line in ((TOP, HEADER), (TOP - 10, list(units))):
            c.setFont(face, 8 if y == TOP else 7)
            for (x, align), text in zip(COLS, line):
                if text:
                    (c.drawString if align == "l" else c.drawRightString)(x, y, text)
        c.setFont("Helvetica", 8)
        c.drawString(COLS[0][0], TOP - 24, "Wrapped facility")
        yy = TOP - 31
        for row in rows:
            for (x, align), text in zip(COLS, row):
                (c.drawString if align == "l" else c.drawRightString)(x, yy, text)
            yy -= LEAD
    return draw


def test_a_two_line_printed_header_is_inherited_whole(tmp_path):
    """Each label keeps its second printed line ("Year (yyyy)"); the body's wrapped label
    line under it is not part of the header, because the header is bold and the body is not."""
    pdf, _doc, dataset = last_page_dataset(tmp_path, "twoline", [two_line_header(), full(start=60), DATA])
    assert header_of(dataset) == (1, ["Facility", "Year (yyyy)", "Amount ($ CAD)"])
    cells = dataset["parts"][0]["header_cells"]
    assert len({(c["source_bbox"][1], c["source_bbox"][3]) for c in cells}) == 1   # one header band
    # The WP4 issuer's own same-table check accepts the two-line labels.
    candidate = next(r["candidate"] for r in adapter.candidate_from_native(_doc))
    issuer.check_inherited_header(candidate, pdf)


def test_a_regular_weight_second_line_is_not_taken_for_a_header_line(tmp_path):
    """Without the printed weight difference nothing tells a units line from a wrapped body
    line, so only the first header line is inherited (never the body's text)."""
    _pdf, _doc, dataset = last_page_dataset(tmp_path, "twoline-plain",
                                            [two_line_header(bold=False), full(start=60), DATA])
    assert header_of(dataset) == (1, HEADER)


# ------------------------------------------------- WP4 part shape (review-final P2-1/P2-2)

def _shape(spec):
    """``spec``: one ``(page, roles)`` per part -> a minimal candidate for the shape rule."""
    parts = [dict(id=f"part-{i}", page_number=p) for i, (p, _r) in enumerate(spec)]
    cells = [dict(part=f"part-{i}", role=role) for i, (_p, roles) in enumerate(spec) for role in roles]
    return dict(parts=parts, cells=cells)


def test_dataset_without_data_rows_is_refused():
    with pytest.raises(issuer.DatasetRejected, match="dataset_has_no_data_rows"):
        issuer.dataset_part_shape(_shape([(4, ["column_header"])]))
    with pytest.raises(issuer.DatasetRejected, match="dataset_has_no_data_rows"):
        issuer.dataset_part_shape(_shape([(4, ["column_header"]), (9, ["column_header"])]))


def test_data_part_cannot_skip_pages_behind_a_header_only_part():
    with pytest.raises(issuer.DatasetRejected, match="dataset_header_part_not_leading"):
        issuer.dataset_part_shape(_shape([(3, ["data"]), (4, ["column_header"]), (100, ["data"])]))
    with pytest.raises(issuer.DatasetRejected, match="dataset_parts_skip_pages"):
        issuer.dataset_part_shape(_shape([(4, ["column_header"]), (100, ["data"]), (102, ["data"])]))
    with pytest.raises(issuer.DatasetRejected, match="dataset_parts_skip_pages"):
        issuer.dataset_part_shape(_shape([(3, ["column_header", "data"]), (5, ["data"])]))
    assert issuer.dataset_part_shape(_shape([(4, ["column_header"]), (100, ["data"]),
                                             (101, ["data"])])) == 100
    assert issuer.dataset_part_shape(_shape([(3, ["column_header", "data"]), (4, ["data"])])) == 3
