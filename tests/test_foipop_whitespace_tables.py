import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ns-government-watch" / "scripts"))
import foipop_record_artifact as artifact  # noqa: E402
from foipop_record_artifact import detect_whitespace_tables  # noqa: E402

DEATHS = """Page 1




            Deaths by Month

Month       2022   2023       2024   2025
January     1034    1065      1043    974
February     951     861       945    970
March        954     958       943   1081
April        920     921       932    913
May          892     915       973    909
June         893     819       836    820
July         905     854       886    853
August       980     847       942    815
September    934     881       960    469
October      954     984       891     53
November     981     998       912      0
December    1097    1024       921      0




                                            Intended for Public Use"""


def test_deaths_by_month_rescued():
    [(start, end, title, rows)] = detect_whitespace_tables(DEATHS)
    assert title == "Deaths by Month"
    assert rows[0] == ["Month", "2022", "2023", "2024", "2025"]
    assert rows[1] == ["January", "1034", "1065", "1043", "974"]
    assert len(rows) == 13 and rows[-1][0] == "December"


def test_email_headers_untouched():
    text = """From:    Smith, Jane  <jane@example.gov.test>
Sent:    March 3, 2023  10:14 AM
To:      Doe, John
Subject: Budget  2023
"""
    assert detect_whitespace_tables(text) == []


def test_prose_and_letters_untouched():
    text = """Dear Mr. Smith,

Thank you for your letter of  March 3, 2023.  We reviewed  the request
and found  responsive records  in 2022  and 2023.

Sincerely,

Jane Doe      Director
Policy Branch      902-555-1234
"""
    assert detect_whitespace_tables(text) == []


def test_bullets_untouched():
    text = "- Item one    12\n- Item two    13\n- Item three    14\n- Item four    15\n"
    assert detect_whitespace_tables(text) == []


def test_signature_block_with_numbers_untouched():
    text = "Jane Doe    902-555-1234\nJohn Roe    902-555-9876\nAmy Poe    902-555-1111\n"
    assert detect_whitespace_tables(text) == []


def test_short_runs_rejected():
    assert detect_whitespace_tables("Year    Count\n2022    10\n2023    12\n") == []


def test_placeholder_only_grid_rejected():
    text = "Part    Value\nPiers    NA\nBents    NA\nPiles    NA\n"
    assert detect_whitespace_tables(text) == []


def test_exemption_code_is_not_a_title():
    text = "21(1)\nGRAND TOTAL    699,207\nRESIDENT DAYS    1,460\nPER DIEM    478.91\n"
    [(_, _, title, _)] = detect_whitespace_tables(text)
    assert title is None


def test_repeated_footer_row_rejects_run():
    text = "Item    A    B\nOne    1    2\nTwo    3    4\n5    5    5\n"
    assert detect_whitespace_tables(text) == []


QUALITY = dict(status="candidate", public_warning=[], ocr_quality="unverified", confidence_bucket="unknown")
SOURCE = dict(pdf_sha256="a" * 64, page_number=3, region_id="page-3", selector="embedded-text")


def _assemble(text):
    b = artifact.make_block(record_id="q587-sbte", kind="paragraph", source=dict(SOURCE),
        evidence_refs=["e-page"], quality=QUALITY, content=dict(text=text, basis="transcription"))
    return b, artifact.assemble_record(record_id="q587-sbte", official_source_url="https://example.org/s",
        official_pdf_url="https://example.org/s.pdf", quality=QUALITY, blocks=[b],
        provenance_ref="/records/q587-sbte/provenance.json")


def test_assembly_splits_deaths_page_without_losing_text():
    original, rec = _assemble(DEATHS)
    kinds = [b["kind"] for b in rec["blocks"]]
    assert kinds == ["paragraph", "table", "paragraph"]
    assert rec["blocks"][0]["id"] == original["id"]  # anchor survives
    table = rec["blocks"][1]["content"]
    assert table["title"] == "Deaths by Month"
    assert (table["row_count"], table["column_count"]) == (13, 5)
    by_pos = {(c["row"], c["column"]): c for c in table["cells"]}
    assert by_pos[(1, 1)]["data"]["raw"] == "1034" and by_pos[(1, 1)]["data"]["value"] == 1034
    assert by_pos[(0, 4)]["role"] == "column_header" and by_pos[(1, 0)]["role"] == "row_header"
    assert "Deaths by Month" not in rec["blocks"][0]["content"]["text"]
    assert "Intended for Public Use" in rec["blocks"][2]["content"]["text"]
    # Every printed token survives somewhere in the record.
    visible = " ".join([rec["blocks"][0]["content"]["text"], rec["blocks"][2]["content"]["text"], table["title"]]
                       + [c["data"]["raw"] for c in table["cells"]])
    for token in DEATHS.split():
        assert token in visible
    assert not [r for r in rec["residuals"] if r["block_id"] == rec["blocks"][1]["id"]]


def test_assembly_leaves_letters_alone():
    letter = "Dear Mr. Smith,\n\nThank you for your letter of March 3, 2023.\n\nSincerely,\nJane Doe"
    original, rec = _assemble(letter)
    assert [b["id"] for b in rec["blocks"]] == [original["id"]]
    assert rec["blocks"][0]["content"]["text"] == letter


def _sealed(rec, *, selector="embedded-text"):
    ev = dict(id="e-page", asset_id="q587-sbte", source=dict(SOURCE, selector=selector),
              input_sha256="b" * 64, source_image_sha256=None, model_run_id=None, prompt_version=None,
              tool=dict(name="pdf-text-layer", version="v1"), quality=QUALITY, visibility="visible")
    provenance = dict(schema="foipop.public-provenance/v1", record_id="q587-sbte", evidence=[ev])
    context = dict(schema="foipop.seal-context/v1", record_id="q587-sbte",
        sources=[dict(asset_id="q587-sbte", pdf_sha256=SOURCE["pdf_sha256"], page_number=3, source_image_sha256=None)],
        evidence=[dict(id="e-page", sha256=artifact._digest(ev))],
        blocks=[dict(id=b["id"], sha256=artifact.selected_block_digest(b), mask_receipt=None) for b in rec["blocks"]],
        record_sha256=artifact.selected_record_digest(rec))
    artifact.validate_public_provenance(provenance, rec, seal_context=context)


def test_split_pieces_seal_against_parent_evidence():
    # Split pieces carry `<selector>:wsN`; the sidecar only holds the parent selector.
    _, rec = _assemble(DEATHS)
    assert [b["source"]["selector"] for b in rec["blocks"]] == ["embedded-text", "embedded-text:ws1", "embedded-text:ws2"]
    _sealed(rec)


def test_split_suffix_does_not_bind_foreign_selector():
    _, rec = _assemble(DEATHS)
    try:
        _sealed(rec, selector="other-text")
    except ValueError as exc:
        assert "selector missing" in str(exc)
    else:
        raise AssertionError("foreign selector must not seal")


def test_review_merged_tokens_are_not_numbers():
    # pdftotext can collapse "1034  1065" to "1034 1065"; that is two numbers, never one.
    text = "Month   2022   2023\nJanuary   1034 1065   10\nFebruary   951 861   11\nMarch   954 958   12\n"
    tables = detect_whitespace_tables(text)
    assert all("1034 1065" not in cell for _, _, _, rows in tables for row in rows for cell in row[1:]) or not tables
    phones = "Contact   Phone\nJane Doe   902 555 1234\nJohn Roe   902 555 9876\nAmy Poe   902 555 1111\n"
    assert detect_whitespace_tables(phones) == []


def test_review_year_header_counts_as_header():
    text = "Month   2022   2023\nJanuary   1   2\nFebruary   3   4\n"
    assert detect_whitespace_tables(text) == []  # 2 body rows < min_rows once the year row is the header


def test_review_wrapped_sentence_tail_is_not_a_title():
    text = ("The branch recorded counts across all regional offices for the years\nbelow\n\n"
            "Office   2022   2023\nDigby   1   2\nTruro   3   4\nAmherst   5   6\n")
    (_, _, title, _), = detect_whitespace_tables(text)
    assert title is None


def test_review_numbered_items_and_form_fields_rejected():
    numbered = "(1)   First item   20\n(2)   Second item   30\n(3)   Third item   40\n"
    form = "File Number:   2024103\nTotal Pages:   14\nReleased Pages:   12\n"
    assert detect_whitespace_tables(numbered) == []
    assert detect_whitespace_tables(form) == []
