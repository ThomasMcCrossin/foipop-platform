"""Badge-honesty and redaction-honesty detectors (#152, seed 20261212)."""

from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "ns-government-watch" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import foipop_badge_honesty as bh  # noqa: E402

CLEAN_PROSE = (
    "The Department of Health and Wellness received your application for access to information "
    "under the Freedom of Information and Protection of Privacy Act on May 19, 2022. You requested "
    "a copy of the following records relating to the prescriber exemption program and its review."
)


def claims(result, ocr="embedded_exact", conf="high", status="validated"):
    return bh.badge_claims(
        bh.cap(ocr, result["ocr_quality_cap"], bh.OCR_ORDER),
        bh.cap(conf, result["confidence_cap"], bh.CONF_ORDER),
        bh.cap_review_status(status, result["review_status_cap"]),
    )


def test_born_digital_clean_page_keeps_top_badge():
    r = bh.assess_page(CLEAN_PROSE, text_source="embedded_text")
    assert r["earns_top_badge"] and not r["warnings"] and not r["prefer_scan_default"]
    assert "passed automatic checks" in claims(r)


def test_scanned_page_never_claims_top_badges_even_when_clean():
    r = bh.assess_page(CLEAN_PROSE, text_source="embedded_text", has_images=1)
    assert not r["earns_top_badge"]
    assert set(claims(r)) & {"passed automatic checks", "high machine confidence"} == set()


def test_rescue_engine_caps_to_weak_ocr():
    r = bh.assess_page(CLEAN_PROSE, text_source="rapidocr_rescue_20261211")
    assert claims(r, ocr="good_ocr") == []


def test_symbol_soup_leader_dots():
    text = "Table of Contents\n" + "\n".join("DEFINITIONS cecececececeseeeeeeeseeeseseesecs 4 " * 3 for _ in range(6))
    r = bh.assess_page(text, text_source="tesseract_rowgroup_rescue_20261211")
    assert "symbol_soup" in r["warnings"] and r["prefer_scan_default"]


def test_glued_words_on_rescue_engine():
    text = "AdvicetoMinister NovaScotiaNomineeProgramStreamConsolidation ImmigrationandPopulationGrowthbranch " * 3
    r = bh.assess_page(text, text_source="rapidocr_rescue_20261211")
    assert "glued_words" in r["warnings"]
    assert claims(r) == []


def test_glued_words_ignores_emails_and_urls():
    text = CLEAN_PROSE + " Contact Alice.Carter-Smith@example.gov.test or AccessServices@example.gov.test."
    assert not bh.glued_words(text, rescue_engine=True)


def test_redaction_omission_without_marker():
    text = CLEAN_PROSE + " Information withheld under 20(1) and 14(1) of the Act."
    r = bh.assess_page(text, text_source="embedded_text")
    assert "redaction_omission" in r["warnings"] and not r["earns_top_badge"]
    kept = {"redaction_kind": "black_box", "codes": ["20(1)"], "bbox": [0.1, 0.1, 0.3, 0.12]}
    r2 = bh.assess_page(text, text_source="embedded_text", redactions=[kept])
    assert "redaction_omission" not in r2["warnings"]


def test_fabricated_redaction_wi3k_wuzr_p22_shape():
    # ~71% of page height uncoded outlined box from pr113_opencv: a frame, not a redaction.
    frame = {"redaction_kind": "outlined_box", "codes": [], "bbox": [0.0984, 0.1901, 0.6342, 0.9081]}
    assert bh.fabricated_redaction(frame)
    r = bh.assess_page(CLEAN_PROSE, text_source="paddleocr_vl_1_6_wave2_20261203", redactions=[frame])
    assert "fabricated_redaction" in r["warnings"] and r["prefer_scan_default"]


def test_small_or_coded_outlines_are_kept():
    small = {"redaction_kind": "outlined_box", "codes": [], "bbox": [0.1, 0.1, 0.3, 0.13]}
    coded = {"redaction_kind": "outlined_box", "codes": ["20(1)"], "bbox": [0.0, 0.0, 1.0, 1.0]}
    marked = {"redaction_kind": "outlined_box", "visible_marker_text": "[Redacted]", "bbox": [0.0, 0.0, 1.0, 1.0]}
    assert not any(bh.fabricated_redaction(r) for r in (small, coded, marked))


def test_caps_never_upgrade():
    assert bh.cap("weak_ocr", "usable_ocr", bh.OCR_ORDER) == "weak_ocr"
    assert bh.cap("low", "medium", bh.CONF_ORDER) == "low"
    assert bh.cap("not-a-label", "low", bh.CONF_ORDER) == "not-a-label"
    assert bh.cap_review_status("candidate", "candidate") == "candidate"


def test_assess_page_is_deterministic():
    text = "Ref Mo VA ah Ah Al\n" * 20
    assert bh.assess_page(text, text_source="ocr") == bh.assess_page(text, text_source="ocr")


def test_review_regressions_bbox_shapes_and_codes() -> None:
    # dict bbox (x/y/w/h) and x0..y1 forms are measured; pixel coords never claim area
    assert bh.redaction_bbox_area({"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.5}) > 0.2
    assert bh.redaction_bbox_area({"x0": 0, "y0": 0, "x1": 0.5, "y1": 0.5}) > 0.2
    assert bh.redaction_bbox_area([100, 100, 102, 102]) == 0.0
    blank_codes = {"redaction_kind": "outlined_box", "codes": [" "], "bbox": [0.0, 0.0, 0.9, 0.9]}
    assert bh.fabricated_redaction(blank_codes)
    non_str_marker = {"redaction_kind": "outlined_box", "codes": [], "bbox": [0.0, 0.0, 0.9, 0.9], "visible_marker_text": 123}
    assert not bh.fabricated_redaction(non_str_marker)
    r = bh.assess_page("Records released subject to s. 12(1)(a) and section 16.", text_source="embedded_text")
    assert "redaction_omission" in r["warnings"]


def test_review_regressions_prose_not_clipped_and_omission_caps() -> None:
    prose = "\n".join(["The department reviewed the request and", "found that the records were", "responsive to the application in full"] * 4)
    assert not bh.clipped_letters(prose)
    r = bh.assess_page("Withheld under 20(1) of the Act.", text_source="embedded_text")
    assert not r["earns_top_badge"]
    assert "high confidence" not in bh.badge_claims(bh.cap("embedded_exact", r["ocr_quality_cap"], bh.OCR_ORDER), bh.cap("high", r["confidence_cap"], bh.CONF_ORDER), "candidate")


def test_canonical_outlined_kind_from_wi3k_wuzr_p22_is_fabricated() -> None:
    import audit_foipop_badge_honesty as audit  # noqa: E402

    raw = '{"kind": "outlined", "bbox": [0.0984, 0.1901, 0.6342, 0.9008], "codes": []}'
    assert bh.fabricated_redaction(audit.redaction_facts(raw))


def test_interleaved_sidebar_column_is_flattened_table() -> None:
    text = "\n".join([
        "Information Access    FOIPOP Statistics for Other Public Bodies (ABCs,",
        "and Privacy Services",
        "                       Health Authorities, Universities and Colleges, and",
        "      Annual Report",
        "          2019/20      Regional Centres for Education)",
        "",
        "                 18    Most public bodies outside the provincial government that",
        "                       receive FOIPOP applications track their own applications",
        "                       independently. The data presented in this section originated with",
    ])
    r = bh.assess_page(text, text_source="embedded_text")
    assert "flattened_table" in r["warnings"]
    assert r["earns_top_badge"] is False


def test_review2_nits_null_codes_and_list_markers() -> None:
    assert bh.fabricated_redaction({"redaction_kind": "outlined", "codes": [None], "bbox": [0.0, 0.0, 0.9, 0.9]})
    listy = "\n".join(["a.     The suspected incidence of rabies;", "7.      Migratory Birds", "1.      General",
                       "2.      Veterinarian", "(b)    Reporting duties apply", "The minister may designate officers."])
    assert not bh.flattened_table(listy)


def test_audit_writes_quality_note_and_one_verdict_row_per_page() -> None:
    import io
    import json
    import sqlite3

    import audit_foipop_badge_honesty as audit  # noqa: E402

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE foipop_pages (page_id TEXT, asset_id TEXT, page_number INTEGER, text_source TEXT,
            has_images INTEGER, has_figure INTEGER, needs_vision_pass INTEGER, text TEXT);
        CREATE TABLE foipop_page_texts (page_id TEXT, text_source TEXT, text TEXT);
        CREATE TABLE foipop_page_regions (region_id TEXT, page_id TEXT, region_type TEXT, review_status TEXT, raw_json TEXT);
        INSERT INTO foipop_pages VALUES ('a:1', 'a', 1, 'embedded_text', 0, 0, 0, 'A plain born-digital sentence.');
        INSERT INTO foipop_pages VALUES ('a:2', 'a', 2, 'ocr', 1, 0, 0, 'Withheld under 20(1) of the Act.');
        INSERT INTO foipop_page_regions VALUES ('r1', 'a:2', 'redaction', NULL,
            '{"kind": "outlined", "bbox": [0.1, 0.1, 0.9, 0.9], "codes": []}');
    """)
    manifest, verdicts = io.StringIO(), io.StringIO()
    summary = audit.audit(conn, manifest, None, verdicts)
    rows = [json.loads(line) for line in verdicts.getvalue().splitlines()]
    assert [r[:2] for r in rows] == [["a", 1], ["a", 2]]
    clean, flagged = rows
    assert clean[2:7] == [None, None, None, False, None]
    assert flagged[2:6] == ["weak_ocr", "low", "candidate", True]
    assert flagged[8] == ["r1"] and "fabricated_redaction" in flagged[7]
    cleanup = [json.loads(line) for line in manifest.getvalue().splitlines()]
    assert len(cleanup) == 1 and cleanup[0]["quality_note"] == flagged[6]
    assert summary["totals"]["pages"] == 2


# --- W3-B (#167): text-layer omission and garble detectors -------------------
#
# Real page text from the canonical corpus (read-only) for the four open D pages of the
# Wave 2 re-audit, plus the clean A-grade shapes that must stay unflagged.

SCHEDULE_A_TABLE_GLYPHS = "\n".join([
    "Page 39",
    "SCHEDULE “A”",
    "Residential Component | 6units | —_",
    "apital Cost Estimates | 1 7(1)",
    "Acquisition ss | —CidCTX",
    "SolTest —“‘i;‘“CSC‘i*dr",
    "Demolition —C—Cs—C—idCS",
    "Survey | —“‘CSCsisdCY",
    "Recording | —Csi—Csizr",
    "otal Land Costs | |",
    "Building | —“Ct*wi—“C*sCSCC—C—C~srCr",
    "Consultants | —“‘té‘“C;C*CstisrY",
    "legaiFees ss | —“(;é‘“C;C™C*‘sdrC",
    "Appliances | —“(‘“‘;‘C;CC*@rt",
    "Financing | —“‘;‘“CS;CSC‘idr",
    "[NetIncome ——s—CSCSCidz",
])

EMAIL_WITH_EXCISED_NAMES = "\n".join([
    "Cc: Pat Morgan <PMorgan@agency.example.test>",
    "Subject:                          - Purchase of Lands in Woodside",
    "",
    "Hi Donna,",
    "",
    "See attached for signed Agreement of Purchase and Sale from                  for the Woodside Lands.",
    "",
    "Please have the document executed on your side and I will deliver to               and his lawyer.",
    "",
    "I believe Innovacorp is okay with                                            ) holding the deposit. But please confirm.",
])

CORRESPONDENCE_FORM_BLANK_FIELDS = "\n".join([
    "Page 23", "", "2023 Departmental Correspondence", "", "Office: Minister", "",
    "Log: 2023-00850", "", "Registry:", "", "Status: Filed", "",
    "Letter Date: 31/05/2023", "", "Date Received: 21/06/2023", "", "Respond: No", "",
    "Response Due: / /", "", "To: Hon Example Person, Premier", "", "From:", "", "Title:", "",
    "Association:", "", "Address:", "", "Phone:", "", "Alt Phone:", "", "Fax:", "",
    "Email:", "",
    "Subject: Email: Here's a suggestion instead of wasting all the taxpayers money how about",
    "buying some WATER BOMBERS instead of having to borrow them.",
    "", "Destination: Sample Person - FYI", "", "CC:", "", "Intended for Public Use",
])

WITHHELD_STUB_PAGE = "13(1) 17(1) 456\n\nIntended for Public Use"
P239_CODED_REGIONS = [
    {"redaction_kind": "black_box", "codes": ["17(1)"], "bbox": {"x": 1350, "y": 135, "w": 98, "h": 42}},
    {"redaction_kind": "black_box", "codes": ["13(1)"], "bbox": {"x": 1015, "y": 142, "w": 99, "h": 46}},
]

ALIGNED_EMAIL_HEADER = "\n".join([
    "From:                Taylor, Jordan (EC) <jordan.taylor@federal.example.test>",
    "Sent:                July 17, 2018 11:55 AM",
    "To:                  Person, Second (EC); Example, Third E",
    "Subject:             RE: TR: Conference call ECCC-NS Aboriginal Aff: Alton Gaz",
    "        call:                                                                                                   15(1)(k)",
    "                 Local Dial-in number                                                      613-555-0114",
    "                 Toll-free Dial-in number                                                1 877-555-0190",
])

ALIGNED_TABLE_ROWS = "\n".join([
    "BuildX                                                               Dominion Beach Biological Monitoring RFQ",
    " 1.     General",
    "      Issue Date of SOW                                   October 31 , 2025",
    "      Deadline for Questions                              November 4, 2025 @ 2:00 PM AT",
    "      Submission Deadline                                 November 7, 2025@ 2:00 PM AT",
    "      Anticipated Execution of Agreement                  November 12, 2025",
    " 2.     Consultant Requirements",
    " 3.     Outline of Work",
])

LETTERHEAD_COLUMNS = "\n".join([
    "Service Nova Scotia and                  PO Box 00, Stn. Example Bus: 902-555-0189",
    "                                   Internal Services                        Halifax, NS B0X 0X0     Fax: 902 555-0166",
    "Dear                          :",
])

FILLED_FORM = "\n".join([
    "Office: Minister",
    "Log: 2023-00850",
    "Registry: A-17",
    "Status: Filed",
    "Letter Date: 31/05/2023",
    "Date Received: 21/06/2023",
    "Respond: No",
    "To: Hon Example Person, Premier",
    "From: Sample Person",
    "Title: Deputy Minister",
    "Address: 100 Example St",
    "Phone: 902-555-0121",
    "Email: sam.reed@example.gov.test",
])

CHEMICAL_TABLE_SYMBOLS = "\n".join([
    "P.O.     (Al)     (Sb)     (As)     (Ba)     (Be)     (Bi)     (B)     (Cd)",
    "<0.3     <0.3     <0.3     <0.3     <0.3     (Cr)     (Co)     (Cu)     (Fe)",
    "<0.1     <0.1     <0.1     <0.1     (Pb)     (Li)     (Mn)     (Hg)     <0.1",
])


def test_67y2_nwib_p40_garbled_table_cells_are_honest() -> None:
    assert bh.table_cell_glyphs(SCHEDULE_A_TABLE_GLYPHS)
    r = bh.assess_page(SCHEDULE_A_TABLE_GLYPHS, text_source="tesseract_rowgroup_rescue_20261211")
    assert "table_cell_glyphs" in r["warnings"]
    assert r["prefer_scan_default"] and not r["earns_top_badge"]
    assert claims(r) == []


def test_wjsq_sr8e_p81_broken_sentences_are_honest() -> None:
    assert bh.broken_sentence_gaps(EMAIL_WITH_EXCISED_NAMES)
    r = bh.assess_page(EMAIL_WITH_EXCISED_NAMES, text_source="embedded_text", has_images=1)
    assert "broken_sentence_gaps" in r["warnings"]
    assert r["prefer_scan_default"] and not r["earns_top_badge"]
    assert claims(r) == []


def test_w5db_4zn7_p25_blank_identity_fields_are_honest() -> None:
    assert bh.blank_identity_fields(CORRESPONDENCE_FORM_BLANK_FIELDS)
    r = bh.assess_page(CORRESPONDENCE_FORM_BLANK_FIELDS, text_source="chandra_ocr2_rescue_20261204")
    assert "blank_identity_fields" in r["warnings"]
    assert r["prefer_scan_default"] and not r["earns_top_badge"]
    assert claims(r) == []


def test_rzk4_wijx_p239_stub_beside_redaction_geometry_is_honest() -> None:
    assert bh.mostly_redacted_text(WITHHELD_STUB_PAGE, redaction_count=len(P239_CODED_REGIONS))
    r = bh.assess_page(
        WITHHELD_STUB_PAGE,
        text_source="paddleocr_vl_1_6_wave1_20261202",
        redactions=P239_CODED_REGIONS,
        has_images=1,
        has_figure=1,
        needs_vision_pass=1,
    )
    assert "mostly_redacted_text" in r["warnings"]
    assert r["prefer_scan_default"] and not r["earns_top_badge"]
    assert claims(r) == []


def test_all_four_open_detection_gap_pages_open_on_the_scan() -> None:
    pages = {
        "67y2-nwib p40": (SCHEDULE_A_TABLE_GLYPHS, "tesseract_rowgroup_rescue_20261211", []),
        "wjsq-sr8e p81": (EMAIL_WITH_EXCISED_NAMES, "embedded_text", []),
        "w5db-4zn7 p25": (CORRESPONDENCE_FORM_BLANK_FIELDS, "chandra_ocr2_rescue_20261204", []),
        "rzk4-wijx p239": (WITHHELD_STUB_PAGE, "paddleocr_vl_1_6_wave1_20261202", P239_CODED_REGIONS),
    }
    for name, (text, source, regions) in pages.items():
        r = bh.assess_page(text, text_source=source, redactions=regions)
        assert r["prefer_scan_default"], name
        assert r["warnings"], name
        assert r["quality_note"], name
        assert r["review_status_cap"] == "candidate", name
        assert claims(r) == [], name


def test_clean_a_grade_shapes_add_no_new_warning() -> None:
    # Aligned email headers, aligned table rows, letterhead columns and a filled form are
    # ordinary page layout, not removed text: none of them may gain a warning.
    assert not bh.broken_sentence_gaps(ALIGNED_EMAIL_HEADER)
    assert not bh.broken_sentence_gaps(ALIGNED_TABLE_ROWS)
    assert not bh.broken_sentence_gaps(LETTERHEAD_COLUMNS)
    assert not bh.broken_sentence_gaps(CLEAN_PROSE)
    assert not bh.blank_identity_fields(FILLED_FORM)
    assert not bh.blank_identity_fields(LETTERHEAD_COLUMNS)
    assert not bh.table_cell_glyphs(CHEMICAL_TABLE_SYMBOLS)
    assert not bh.table_cell_glyphs(CLEAN_PROSE)
    for text in (ALIGNED_TABLE_ROWS, LETTERHEAD_COLUMNS, FILLED_FORM, CHEMICAL_TABLE_SYMBOLS):
        r = bh.assess_page(text, text_source="embedded_text")
        assert not {"broken_sentence_gaps", "blank_identity_fields", "table_cell_glyphs"} & set(r["warnings"])


def test_single_missing_word_is_not_a_broken_sentence() -> None:
    # One qualifying line is below the two-line floor: letterheads and "Dear      :" leave one blank.
    one_gap = (
        "Attached are notes for the HOA Act amendments"
        "                                                   . Please review and confirm them."
    )
    assert bh.broken_sentence_gaps(one_gap) is False


def test_stub_page_without_redaction_geometry_does_not_claim_redaction() -> None:
    # vu82-dinm p57 is an A page: the text itself says the page is withheld, no geometry.
    text = "Page 104\nWithheld\n16\n\nIntended for Public Use"
    assert not bh.mostly_redacted_text(text, redaction_count=0)
    assert not bh.mostly_redacted_text(text, redaction_count=1)  # no exemption code either
    # No geometry at all is not enough, even when the text does cite a code.
    assert not bh.mostly_redacted_text(WITHHELD_STUB_PAGE, redaction_count=0)
    r = bh.assess_page(text, text_source="paddleocr_vl_1_6_wave2_20261203")
    assert "mostly_redacted_text" not in r["warnings"]


def test_quality_note_stays_inside_the_renderer_limit() -> None:
    every = list(bh.QUALITY_NOTES)
    assert len(bh.quality_note(every)) <= bh.NOTE_MAX_CHARS
    assert bh.quality_note(["not_a_warning"]) is None
    note = bh.quality_note(["symbol_soup", "flattened_table"])
    assert "garbled characters" in note and "flattened" in note


def test_quality_note_names_the_redaction_risk_first() -> None:
    # assess_page appends redaction warnings after the OCR detectors; the note must still
    # lead with the redaction risk when the truncation limit is reached.
    every = ["symbol_soup", "rotated_or_garbled_table", "glued_words", "flattened_table",
             "clipped_letters", "table_cell_glyphs", "broken_sentence_gaps",
             "blank_identity_fields", "mostly_redacted_text", "redaction_omission"]
    note = bh.quality_note(every)
    assert note.startswith(bh.QUALITY_NOTES["redaction_omission"])
    assert len(note) <= bh.NOTE_MAX_CHARS


def test_elided_mikmaq_words_are_not_garbled_cells() -> None:
    # Mi'kmaq words carry two apostrophes between letters; they are language, not damage.
    text = (
        "We are in Mi'kma'ki, the ancestral and unceded territory of the Mi'kmaq. "
        "Ke’aknutma’tinej? The Mi’kma’ki treaty relationship is acknowledged here. "
        "See Mi'kma'ki. Thank you for reading this note about Mi’kma’ki today."
    )
    assert not bh.table_cell_glyphs(text)


def test_markdown_and_csv_cells_are_not_garbled() -> None:
    markdown = "\n".join([
        "**From:** [REDACTED] 15(1)(e)",
        "**Sent:** Sunday, September 09, 2018 5:53 PM",
        "| Q# | A | B | C | Avg | Max |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
        'services,"410,480","383,297"',
        'Additions,-,-,"(3,063,086)",-,-,"(3,063,086)"',
        '(“DMAH”) and (“CMHC”) and (“NHS”) and (“CNSTHB”).',
    ])
    assert not bh.table_cell_glyphs(markdown)


SPREADSHEET_LEFT = [
    "Response ID   Date Completed   Proposed changes for NS Education system",
    "  538226      2017-10-24       of teacher and parents. They have already",
    "  538229      2017-10-24       office.",
    "  538230      2017-10-25       should include appropriate intensive supports",
    "  538231      2017-10-26       hours per week by ASD professionals and",
    "  538232      2017-10-27       made available if needed by the district",
]
SPREADSHEET_RIGHT = [
    "proposed changes for EECD are listed below",
    "spoken and told you what is needed here",
    "them with new math concepts and approaches",
    "with the primary goal of helping families",
    "through identifying the child and its needs",
    "families and other partners who need this",
]


def test_spreadsheet_export_columns_are_not_broken_sentences() -> None:
    # A spreadsheet export pads its columns to one offset, so every row restarts its
    # right-hand text in the same place: that is a column layout, not removed words.
    aligned = "\n".join(
        f"{left:<90}{right}" for left, right in zip(SPREADSHEET_LEFT, SPREADSHEET_RIGHT)
    )
    right_starts = [len(line) - len(right) for line, right in zip(aligned.splitlines(), SPREADSHEET_RIGHT)]
    assert len(set(right_starts)) == 1
    assert bh._aligned_right_column(right_starts)
    assert bh.broken_sentence_gaps(aligned) is False
    # The same sentences with the blank wherever the cut ended are removed words.
    cut = "\n".join(
        f"{left}{' ' * (16 + 9 * i)}{right}" for i, (left, right) in enumerate(zip(SPREADSHEET_LEFT, SPREADSHEET_RIGHT))
    )
    assert bh._aligned_right_column([len(line) - len(right) for line, right in zip(cut.splitlines(), SPREADSHEET_RIGHT)]) is False
    assert bh.broken_sentence_gaps(cut) is True


def test_broken_email_with_aligned_headers_still_warns() -> None:
    # An Outlook header block is aligned to one value column; the excisions below it are not,
    # so the page still reads as removed words.
    text = "\n".join([
        "From:                Sample, Pat E",
        "Sent:                Thursday, May 25, 2017 8:44 AM",
        "To:                  Example, John; Sample, Robin",
        "Cc:                  Example, Sandra",
        "Subject:             Comments on HRM",
        "",
        EMAIL_WITH_EXCISED_NAMES,
    ])
    assert bh.broken_sentence_gaps(text) is True


# --- v3 (#188 QA-1): record-hotspot detectors and cry-wolf calibration ----------


def test_yugm_se9i_p5_corrupted_code_and_unrepresented_regions() -> None:
    text = "\n".join([
        "Rob's suggested [4(1)] is captured in the email below.",
        "The department reviewed the request and confirmed the records.",
        "Please see the attached response for details.",
    ])
    regions = [
        {"redaction_kind": "outlined_box", "codes": [], "bbox": [0.1, 0.1 + i * 0.01, 0.35, 0.2 + i * 0.01]}
        for i in range(4)
    ]
    r = bh.assess_page(text, text_source="embedded_text", has_images=1, redactions=regions)
    assert "corrupted_exemption_code" in r["warnings"]
    assert "unrepresented_redaction_regions" in r["warnings"]
    assert r["prefer_scan_default"] and not r["earns_top_badge"]
    for clean in ("[1]", "[4]", "s. 4(1)", "2021)"):
        assert not bh.corrupted_exemption_code(clean), clean
    assert bh.corrupted_exemption_code("Rob's suggested [4(1)]")
    placeholders = [{"redaction_kind": "black_box", "codes": [], "bbox": None} for _ in range(4)]
    assert not bh.unrepresented_redaction_regions(text, placeholders)


def test_3mcn_ymus_p11_damage_code_repeat_soup_and_url() -> None:
    text = "\n".join([
        "~~ +",
        "SS we Q",
        "Malifax, Ns 83) 2m4",
        "SCSCSCSCSCSCSCSCSCSCSCSC",
        "Owner: damage201)",
    ])
    assert bh.corrupted_exemption_code("Owner: damage201)")
    assert bh.symbol_soup(text)
    r = bh.assess_page(text, text_source="tesseract_rowgroup_rescue_20261211")
    assert "corrupted_exemption_code" in r["warnings"]
    assert "symbol_soup" in r["warnings"]
    assert r["prefer_scan_default"]
    url = "https://www.novascotia.ca/" + "SC" * 40 + "/program/details"
    assert not bh.symbol_soup(url)


def test_g9h7_b88c_p266_single_line_pipe_table_and_markdown_exemption() -> None:
    single_line = " | ".join([
        "SCHOOL", "ENROLMENT", "NUMBER OF SYRIAN REFUGEES PRIMARY",
        "NUMBER OF SYRIAN REFUGEES JUNIOR", "TOTAL REFUGEES", "GRADE PRIMARY",
        "GRADE JUNIOR", "SUPPORT HOURS", "EAL TEACHER", "RESOURCE TEACHER",
        "SETTLEMENT WORKER", "ATTENDANCE RATE", "LITERACY SCORE",
        "NUMERACY SCORE", "NOTES",
    ])
    assert single_line.count("|") == 14 and len(single_line) >= 120
    assert bh.flattened_table(single_line)
    r = bh.assess_page(single_line, text_source="embedded_text", has_images=1)
    assert "flattened_table" in r["warnings"] and r["prefer_scan_default"]
    markdown = "\n".join([
        "| School | Grade | Enrolled | Count | Notes | Total | Support | Status | District |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        "| " + " | ".join([
            "Alpha School Primary", "3", "400", "20", "reviewed by regional staff",
            "420", "8", "active enrolment", "Northern District Regional Centre for Education",
        ]) + " |",
    ])
    long_row = markdown.splitlines()[-1]
    assert len(long_row) >= 120 and long_row.count("|") >= 6
    assert not bh.flattened_table(markdown)


def test_54fn_gp5v_p11_embedded_redaction_omission_is_usable_ocr() -> None:
    text = (
        "From: Jane Doe <jane.doe@example.gov.test>\n"
        "Sent: January 6, 2020 9:00 AM\n"
        "To: John Smith <john.smith@example.gov.test>\n"
        "Subject: Beach Meadows property\n\n"
        "The property described as 20(1) in Beach Meadows Nova Scotia was reviewed by staff and counsel."
    )
    r = bh.assess_page(text, text_source="embedded_text", has_images=1)
    assert "redaction_omission" in r["warnings"]
    assert r["prefer_scan_default"]
    assert r["ocr_quality_cap"] == "usable_ocr"
    assert r["ocr_quality_cap"] != "weak_ocr"


def test_wjsq_sr8e_p81_blank_body_email_and_normal_email() -> None:
    blank_header = "\n".join([
        "From:",
        "Sent: November 3, 2020 10:00 AM",
        "To:",
        "Subject: RE: Land",
        "69",
        "Intended for Public Use",
    ])
    assert bh.blank_identity_fields(blank_header)
    r = bh.assess_page(blank_header, text_source="embedded_text", has_images=1)
    assert "blank_identity_fields" in r["warnings"] and r["prefer_scan_default"]
    normal = "\n".join([
        "From: Jane Doe <jane@example.gov.test>",
        "Sent: November 3, 2020 10:00 AM",
        "To: John Smith <john@example.gov.test>",
        "Subject: RE: Land",
        "",
        "Hello John, please see the attached agreement and confirm your comments on the sale.",
    ])
    assert not bh.blank_identity_fields(normal)
    normal_result = bh.assess_page(normal, text_source="embedded_text", has_images=1)
    assert "blank_identity_fields" not in normal_result["warnings"]


def test_wjsq_sr8e_p82_broken_sentence_gaps() -> None:
    text = (
        "I will advise            and have him confirm the deposit.\n"
        "Please proceed with the sale\n"
        "to             . Please arrange to get his deposit and contact the buyer."
    )
    assert bh.broken_sentence_gaps(text)
    r = bh.assess_page(text, text_source="embedded_text", has_images=1)
    assert "broken_sentence_gaps" in r["warnings"] and r["prefer_scan_default"]


def test_rzk4_wijx_p348_mostly_redacted_email_stub() -> None:
    text = "\n".join([
        "From: someone@example.gov.test",
        "Sent: January 1, 2020",
        "To: other@example.gov.test",
        "Subject: RE: Request",
        "13(1)",
        "14(1)",
        "17(1)",
        "- 1. [Redacted]",
        "- 14(1) [Redacted]",
        "- 17(1) [Redacted]",
        "- 2. [Redacted]",
    ])
    assert bh.mostly_redacted_text(text, redaction_count=0)
    r = bh.assess_page(text, text_source="embedded_text")
    assert "mostly_redacted_text" in r["warnings"]
    assert r["prefer_scan_default"] and not r["earns_top_badge"]


def test_mu2k_378g_p92_vertical_repeated_column_spreadsheet() -> None:
    lines = ["Response ID / Status"]
    for i in range(20):
        lines.append(f"2020-01-{i + 1:02d}")
        lines.append("In Progress")
    lines += [f"Additional row {i} with notes" for i in range(30)]
    text = "\n".join(lines)
    assert len(lines) >= 60
    assert bh.flattened_table(text)
    r = bh.assess_page(text, text_source="embedded_text")
    assert "flattened_table" in r["warnings"] and r["prefer_scan_default"]


def test_bt4a_2bzp_p1_redacted_addressee_block() -> None:
    header = [
        "Nova Scotia Office of the Information and Privacy Commissioner",
        "Freedom of Information and Protection of Privacy Act",
        "January 6, 2020",
    ]
    blank_block = "\n".join(header + ["", "", "", "", "Re: Your request 2019-01270-ENV",
        "The records contain information about the environment."])
    named_block = "\n".join(header + ["Jane Doe", "123 Main Street",
        "Re: Your request 2019-01270-ENV",
        "The records contain information about the environment."])
    assert bh.redacted_addressee_block(blank_block, has_images=1)
    assert not bh.redacted_addressee_block(named_block, has_images=1)
    r = bh.assess_page(blank_block, text_source="embedded_text", has_images=1)
    assert "redacted_addressee_block" in r["warnings"] and r["prefer_scan_default"]
    named_result = bh.assess_page(named_block, text_source="embedded_text", has_images=1)
    assert "redacted_addressee_block" not in named_result["warnings"]


def test_mtdj_yij2_p3_decorative_slide_banner_and_cry_wolf_guards() -> None:
    banner = {
        "redaction_kind": "filled_box",
        "codes": [],
        "bbox": [0.0595, 0.1786, 0.9421, 0.2652],
    }
    assert bh.fabricated_redaction(banner)
    r = bh.assess_page(
        CLEAN_PROSE,
        text_source="paddleocr_vl_1_6_wave2_20261203",
        redactions=[banner],
    )
    assert "fabricated_redaction" in r["warnings"]
    assert r["fabricated_redaction_count"] == 1
    assert r["ocr_quality_cap"] == "usable_ocr"
    assert r["ocr_quality_cap"] != "weak_ocr"
    stacked = bh.assess_page(
        CLEAN_PROSE,
        text_source="paddleocr_vl_1_6_wave2_20261203",
        redactions=[banner, dict(banner)],
    )
    assert "fabricated_redaction" not in stacked["warnings"]
    assert not bh.fabricated_redaction(banner, page_text="Intended for Public Use")
    assert not bh.fabricated_redaction(
        banner, page_text=CLEAN_PROSE + " Withheld under 20(1) of the Act."
    )


def test_g7f6_bduy_p3_moores_ford_header_gibberish() -> None:
    text = "\n".join([
        "WTa\\ oF SS Ty A CULL | a ote : 3 { : SES UEEUES nenewa",
        "WVTR ORAS EBSA SANA DA.......... | Information Syste",
        "SLs: Pr) € Pi |",
    ])
    assert bh.symbol_soup(text)
    r = bh.assess_page(text, text_source="tesseract_rowgroup_rescue_20261211")
    assert "symbol_soup" in r["warnings"] and r["prefer_scan_default"]


def test_2zvr_ip7q_p125_dense_ocr_table_wall() -> None:
    wall = " ".join(f"cell{i} 3033.02.38 2072-02-18 val{i}" for i in range(30))
    assert len(wall) >= 600
    assert len(wall.split()) >= 100
    assert len(wall.splitlines()) <= 3
    assert len(bh.IMPOSSIBLE_DATE_RE.findall(wall)) >= 2
    assert bh.dense_ocr_table_wall(wall)
    plausible = " ".join(f"cell{i} alpha{i} 2020-02-18 val{i}" for i in range(30))
    assert bh.dense_ocr_table_wall(plausible, text_source="ocr", low_conf_fraction=0.871)
    r = bh.assess_page(wall, text_source="ocr", low_conf_fraction=0.871)
    assert "dense_ocr_table_wall" in r["warnings"] and r["prefer_scan_default"]


def test_sxt3_9nty_p39_visual_page_sparse_ocr_and_vlm_divider() -> None:
    sparse = (
        "Map of the province showing highways rivers lakes parks hospitals schools offices "
        "boundaries routes regions districts"
    )
    assert bh.visual_page_sparse_ocr(
        sparse, text_source="ocr", has_images=1, has_figure=1, needs_vision_pass=1
    )
    r = bh.assess_page(
        sparse,
        text_source="ocr",
        has_images=1,
        has_figure=1,
        needs_vision_pass=1,
    )
    assert "visual_page_sparse_ocr" in r["warnings"] and r["prefer_scan_default"]
    divider = "Nova Scotia Department of Health and Wellness Annual Report 2019 2020 Highlights Section"
    assert not bh.visual_page_sparse_ocr(
        divider,
        text_source="paddleocr_vl_1_6_wave2_20261203",
        has_images=1,
        has_figure=1,
        needs_vision_pass=1,
    )
    divider_result = bh.assess_page(
        divider,
        text_source="paddleocr_vl_1_6_wave2_20261203",
        has_images=1,
        has_figure=1,
        needs_vision_pass=1,
    )
    assert "visual_page_sparse_ocr" not in divider_result["warnings"]


def test_2jii_hze4_p2_statutory_continuation_no_false_omission() -> None:
    continuation = "\n".join([
        "-2-",
        "20(1), The head of a public body shall refuse to disclose information if disclosure "
        "could reasonably be expected to harm a third party.",
        "You have the right to ask for a review of this decision by the Information Access "
        "and Privacy Commissioner.",
    ])
    assert bh.is_statutory_boilerplate_only(continuation)
    r = bh.assess_page(continuation, text_source="embedded_text")
    assert "redaction_omission" not in r["warnings"]
    assert r["prefer_scan_default"] is False
    cover = "\n".join([
        "Re: You are entitled to part of the requested record",
        "Dear",
        "20(1), The head of a public body shall refuse to disclose information.",
        "You have the right to ask for a review.",
    ])
    cover_result = bh.assess_page(cover, text_source="embedded_text", has_images=1)
    assert "redaction_omission" in cover_result["warnings"]


def test_q587_sbte_p3_clean_whitespace_table_not_flattened() -> None:
    text = "\n".join([
        "Deaths by Month",
        "Month  2020  2021  2022  2023  2024",
        "January  120  110  130  125  140",
        "February  105  112  118  121  133",
        "March  98  101  109  115  127",
        "April  91  95  102  108  119",
    ])
    assert not bh.flattened_table(text)
    r = bh.assess_page(text, text_source="embedded_text")
    assert "flattened_table" not in r["warnings"]
    assert r["prefer_scan_default"] is False


def test_t9xd_26jb_p254_glued_words_in_confidential_footer() -> None:
    text = "\n".join([
        "CONFIDENTIAL:ThisdocumentcontainstheconfidentialinformationofCanadaHealthInfoway，"
        "includinghighlysensitivebusiness",
        "andcommercialinformationofthecorporation，isnotforpublicdisclosureandmaynotbereproduced",
    ])
    assert bh.glued_words(text, rescue_engine=False)
    r = bh.assess_page(text, text_source="embedded_text")
    assert "glued_words" in r["warnings"] and r["prefer_scan_default"]


def test_8cjg_4p44_p101_clipped_letters_tilde_split() -> None:
    text = (
        "NOVAS~TIA Community Health Centre\n"
        "Mobi le: 902-555-0134\n"
        "Shubenaca di e\n"
        "The wildfire centre responded to the request and provided the records in full.\n"
    )
    assert bh.clipped_letters(text)
    r = bh.assess_page(text, text_source="embedded_text")
    assert "clipped_letters" in r["warnings"] and r["prefer_scan_default"]


def test_wfsz_wiue_p15_split_bullets_caps_without_scan_default() -> None:
    text = "\n".join([
        "• The department reviewed the application thoroughly and",
        "  confirmed the records were responsive to the request",
        "• The ministry consulted with the office and other",
        "  parties before issuing the final decision letter",
        "• The agency completed its search of all relevant",
        "  files and databases in accordance with the act",
    ])
    assert bh.split_bullet_structure(text)
    r = bh.assess_page(text, text_source="embedded_text", has_images=0, has_figure=0)
    assert "split_bullet_structure" in r["warnings"]
    assert r["earns_top_badge"] is False
    assert r["ocr_quality_cap"] == "usable_ocr"
    assert r["confidence_cap"] == "medium"
    assert r["review_status_cap"] == "candidate"
    assert r["prefer_scan_default"] is False


def test_cry_wolf_clean_vlm_pages_never_weak_ocr() -> None:
    pages = {
        "qjxu-kv8q p1": (
            "Information Access and Privacy Services\nEmail: accessservices@example.gov.test\n\n" + CLEAN_PROSE,
            "chandra_ocr2_rescue_20261204",
        ),
        "eq9s-9cz8 p3": (CLEAN_PROSE, "chandra_ocr2_rescue_20261204"),
        "2nhe-v3m6 p63": ("Dear Ms. Smith,\n\n" + CLEAN_PROSE, "paddleocr_vl_1_6_wave2_20261203"),
        "33ke-nwgf p242": (
            "Annual Report 2019-2020\n\n" + CLEAN_PROSE,
            "paddleocr_vl_1_6_wave2_20261203",
        ),
    }
    for name, (text, source) in pages.items():
        r = bh.assess_page(text, text_source=source)
        assert r["warnings"] == [], name
        assert r["ocr_quality_cap"] == "usable_ocr", name
        assert r["ocr_quality_cap"] != "weak_ocr", name
        assert r["earns_top_badge"] is False, name
    rapid = bh.assess_page(CLEAN_PROSE, text_source="rapidocr_rescue_20261211")
    assert rapid["ocr_quality_cap"] == "weak_ocr"


def _audit_db(extra_page_columns: str = ""):
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(f"""
        CREATE TABLE foipop_pages (page_id TEXT, asset_id TEXT, page_number INTEGER, text_source TEXT,
            has_images INTEGER, has_figure INTEGER, needs_vision_pass INTEGER, text TEXT{extra_page_columns});
        CREATE TABLE foipop_page_texts (page_id TEXT, text_source TEXT, text TEXT);
        CREATE TABLE foipop_page_regions (region_id TEXT, page_id TEXT, region_type TEXT, review_status TEXT, raw_json TEXT);
    """)
    return conn


def test_audit_v3_prefers_nonempty_page_text_over_mismatched_page_texts() -> None:
    import io
    import json

    import audit_foipop_badge_honesty as audit  # noqa: E402

    conn = _audit_db()
    conn.executescript("""
        INSERT INTO foipop_pages VALUES ('a:1', 'a', 1, 'embedded_text', 0, 0, 0,
            'Withheld under 20(1) of the Act.');
        INSERT INTO foipop_page_texts VALUES ('a:1', 'embedded_text',
            'A clean born-digital sentence with no exemption code.');
    """)
    verdicts = io.StringIO()
    audit.audit(conn, io.StringIO(), None, verdicts)
    row = json.loads(verdicts.getvalue().strip())
    assert "redaction_omission" in row[7]


def test_audit_v3_reads_mean_conf_and_low_conf_fraction_columns() -> None:
    import io
    import json

    import audit_foipop_badge_honesty as audit  # noqa: E402

    conn = _audit_db(", mean_conf REAL, low_conf_fraction REAL")
    wall = " ".join(f"cell{i} alpha{i} 2020-02-18 val{i}" for i in range(30))
    conn.execute(
        "INSERT INTO foipop_pages VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("w:1", "w", 1, "ocr", 0, 0, 0, wall, 55.0, 0.871),
    )
    traced: list[str] = []
    conn.set_trace_callback(traced.append)
    verdicts = io.StringIO()
    audit.audit(conn, io.StringIO(), None, verdicts)
    assert any("p.mean_conf" in query and "p.low_conf_fraction" in query for query in traced)
    row = json.loads(verdicts.getvalue().strip())
    assert "dense_ocr_table_wall" in row[7]
    assert row[2] == "weak_ocr"


def test_audit_v3_fabricated_region_ids_include_decorative_banner() -> None:
    import io
    import json

    import audit_foipop_badge_honesty as audit  # noqa: E402

    conn = _audit_db()
    conn.execute(
        "INSERT INTO foipop_pages VALUES (?,?,?,?,?,?,?,?)",
        ("b:1", "b", 1, "paddleocr_vl_1_6_wave2_20261203", 0, 0, 0, CLEAN_PROSE),
    )
    conn.execute(
        "INSERT INTO foipop_page_regions VALUES (?,?,?,?,?)",
        (
            "r-banner",
            "b:1",
            "redaction",
            None,
            json.dumps({"kind": "filled_box", "bbox": [0.0595, 0.1786, 0.9421, 0.2652], "codes": []}),
        ),
    )
    manifest, verdicts = io.StringIO(), io.StringIO()
    summary = audit.audit(conn, manifest, None, verdicts)
    row = json.loads(verdicts.getvalue().strip())
    assert "fabricated_redaction" in row[7]
    assert row[8] == ["r-banner"]
    manifest_row = json.loads(manifest.getvalue().strip())
    assert manifest_row["fabricated_redaction_region_ids"] == ["r-banner"]
    assert summary["totals"]["fabricated_redaction_regions"] == 1


# --- W5.1-B (#188): v4 weak_ocr & redaction/hybrid-PDF detectors -------------


def test_v4_weak_ocr_routes_to_scan_first_and_low_confidence() -> None:
    # i646-by92 p14 (rapidocr) & 5twe-uvhv p188 (ocr) shapes: weak_ocr must never stay text-first
    # or pair "poor, may be garbled" with medium confidence.
    museum = "\n".join([
        "Page 41",
        "Nova Scotia Museum",
        "n Use &Volunteer Activity Form, 20252026",
        "1176", "263", "45", "118", "124", "H31", "111", "1",
        "Intended for Public Use",
    ])
    r1 = bh.assess_page(museum, text_source="rapidocr_delta_anchor_20261205", has_images=1)
    assert r1["version"] == "foipop-badge-honesty/v4"
    assert r1["ocr_quality_cap"] == "weak_ocr"
    assert r1["confidence_cap"] == "low"
    assert r1["prefer_scan_default"] is True
    assert "weak_ocr" in r1["warnings"]
    assert r1["quality_note"]

    bridges = (
        "VICO38 VICO38 VICO39 VICO39 ROPERS BRIDGE SHAVES BROOK BRIDGE "
        "SOUTH GUT BRIDGE WRECK COVE BRIDGE Level 2 Level 1"
    )
    r2 = bh.assess_page(
        bridges, text_source="ocr", has_images=1, has_figure=1, needs_vision_pass=1, low_conf_fraction=0.2
    )
    assert r2["ocr_quality_cap"] == "weak_ocr"
    assert r2["confidence_cap"] == "low"
    assert r2["prefer_scan_default"] is True
    assert "weak_ocr" in r2["warnings"]

    # High low_conf_fraction on VLM OCR also routes weak_ocr -> scan-first + low confidence.
    r3 = bh.assess_page(
        CLEAN_PROSE,
        text_source="paddleocr_vl_1_6_wave2_20261203",
        has_images=1,
        low_conf_fraction=0.35,
    )
    assert r3["ocr_quality_cap"] == "weak_ocr"
    assert r3["confidence_cap"] == "low"
    assert r3["prefer_scan_default"] is True

    # Clean VLM page stays usable_ocr + text-first (zero cry-wolf regression).
    clean_vlm = bh.assess_page(
        CLEAN_PROSE,
        text_source="paddleocr_vl_1_6_wave2_20261203",
        has_images=1,
        low_conf_fraction=0.05,
    )
    assert clean_vlm["ocr_quality_cap"] == "usable_ocr"
    assert clean_vlm["prefer_scan_default"] is False
    assert clean_vlm["warnings"] == []


def test_v4_46ge_4enb_p187_coded_bbox_and_glued_code_route_to_scan() -> None:
    text = "\n".join([
        "From: Sample Sender",
        "Sent: May 3, 2017 3:54 PM",
        "To: @examplegroup @example20(1)",
        "Subject: Itinerary May 10-12",
        "Here you go, Gents.",
    ])
    regions = [
        {"redaction_kind": "filled", "codes": ["20(1)"], "bbox": [0.4011, 0.381, 0.6086, 0.4041]},
        {"redaction_kind": "filled", "codes": ["20(1)"], "bbox": [0.1037, 0.3868, 0.2952, 0.4025]},
        {"redaction_kind": "filled", "codes": ["20(1)"], "bbox": [0.6749, 0.3818, 0.7497, 0.405]},
        {"redaction_kind": "blue", "codes": ["20(1)"], "bbox": [0.7647, 0.3835, 0.8107, 0.4]},
    ]
    assert bh.unrepresented_redaction_regions(text, regions)
    assert bh.corrupted_exemption_code(text)
    r = bh.assess_page(
        text,
        text_source="paddleocr_vl_1_6_wave1_20261202",
        redactions=regions,
        has_images=1,
        has_figure=1,
        needs_vision_pass=1,
    )
    assert "unrepresented_redaction_regions" in r["warnings"]
    assert "corrupted_exemption_code" in r["warnings"]
    assert r["prefer_scan_default"] is True
    assert r["confidence_cap"] == "low"
    assert r["quality_note"]

    # When explicit [Redacted] or [REDACTED: s.20(1)] placeholders mark the redactions, coded bbox alone does not trigger.
    marked = "From: Sample Sender\nTo: [Redacted] @examplegroup [Redacted] 20(1)\nHere you go."
    assert not bh.unrepresented_redaction_regions(marked, regions)
    marked_coded = "From: Sample Sender\nTo: [REDACTED: s.20(1)] @examplegroup\nHere you go."
    assert not bh.unrepresented_redaction_regions(marked_coded, regions)

    # Negative guard: bbox=None placeholder on clean text-first slip-sheet (szbd-3bt3 p13) stays clean.
    slip = "Page 012 to/à Page 029\n\nWithheld\nNot responsive\n\nIntended for Public Use"
    slip_regions = [{"redaction_kind": None, "codes": [], "visible_marker_text": "Not responsive", "bbox": None}]
    r_slip = bh.assess_page(
        slip,
        text_source="paddleocr_vl_1_6_wave2_20261203",
        redactions=slip_regions,
        has_images=1,
        has_figure=1,
        needs_vision_pass=1,
    )
    assert r_slip["prefer_scan_default"] is False
    assert r_slip["warnings"] == []


def test_v4_77kn_dzra_p239_hybrid_pdf_sparse_overlay() -> None:
    text = "\n".join([
        "244",
        "",
        "Not Responsive",
        "",
        "APPROVED WITH DIRECTION - SEE NOTES",
        "",
        "                                                   14(1)",
        "",
        "                                                   14(1)",
        "",
        "                                   14(1)   17(1)",
        "",
        "                 Intended for Public Use",
    ])
    placeholder_regions = [
        {"redaction_kind": None, "codes": ["14(1)"], "visible_marker_text": "14(1)", "bbox": None},
        {"redaction_kind": None, "codes": ["17(1)"], "visible_marker_text": "17(1)", "bbox": None},
    ]
    assert bh.hybrid_pdf_sparse_overlay(
        text, text_source="embedded_text", has_images=1, has_figure=1, needs_vision_pass=1
    )
    assert bh.MOSTLY_REDACTED_LINE_RE.match("14(1)   17(1)")
    r = bh.assess_page(
        text,
        text_source="embedded_text",
        redactions=placeholder_regions,
        has_images=1,
        has_figure=1,
        needs_vision_pass=1,
    )
    assert "hybrid_pdf_sparse_overlay" in r["warnings"]
    assert r["prefer_scan_default"] is True
    assert r["confidence_cap"] == "low"
    assert r["quality_note"]

    # Negative guards: clean born-digital notice (j9sv-3389 p3) & short clean embedded page with needs_vision_pass=0.
    notice = "Records are too large to attach\nPlease contact IAP Services at AccessServices@example.gov.test."
    assert not bh.hybrid_pdf_sparse_overlay(
        notice, text_source="embedded_text", has_images=0, has_figure=0, needs_vision_pass=0
    )
    assert not bh.hybrid_pdf_sparse_overlay(
        "Exact embedded page text.", text_source="embedded_text", has_images=1, has_figure=1, needs_vision_pass=0
    )
    # Clean numeric table (q587-sbte p3) has >30 total tokens even with <=25 alpha words.
    numeric_table = "\n".join([
        "Deaths by Month",
        "Month  2022  2023  2024  2025",
        "January  1034  1065  1043  974",
        "February  951  861  945  970",
        "March  954  958  943  1081",
        "April  920  921  932  913",
        "May  892  915  973  909",
        "June  893  819  836  820",
    ])
    assert not bh.hybrid_pdf_sparse_overlay(
        numeric_table, text_source="embedded_text", has_images=1, has_figure=1, needs_vision_pass=1
    )


def test_v4_h9fc_3h6v_p55_dirty_embedded_ocr_and_corrupted_codes() -> None:
    text = "\n".join([
        "Page 54",
        "  < ICE@novascoti a. ca>",
        "  Subject: Fwd: Whale Sanctuary Project",
        "~ou don't often get email tronf 0( 1}     pg mail .com. learn why this is important",
        "  Dear Nova Scotia Department of Environmental and Climate Change:",
        "   https;/ /novascotia . ca/nse/d.ept/region.al-office-loG_ations~.asQ",
        "   Kind regards,",
        " 120(1)",
    ])
    assert bh.corrupted_exemption_code(text)
    assert bh.dirty_embedded_ocr(text, text_source="embedded_text", has_images=1)
    r = bh.assess_page(
        text, text_source="embedded_text", has_images=1, has_figure=1, needs_vision_pass=1
    )
    assert "dirty_embedded_ocr" in r["warnings"]
    assert "corrupted_exemption_code" in r["warnings"]
    assert r["ocr_quality_cap"] == "weak_ocr"
    assert r["confidence_cap"] == "low"
    assert r["prefer_scan_default"] is True

    # dirty_embedded_ocr alone (without corrupted_exemption_code) still routes scan-first + weak_ocr.
    url_only = "Please see https;/ /novascotia . ca/nse/dept/offices.asp for details."
    r_url = bh.assess_page(url_only, text_source="embedded_text", has_images=1)
    assert r_url["warnings"] == ["dirty_embedded_ocr"]
    assert r_url["ocr_quality_cap"] == "weak_ocr"
    assert r_url["confidence_cap"] == "low"
    assert r_url["prefer_scan_default"] is True

    # Clean embedded_text with clean URL/email does not trigger.
    clean_email = "Contact office@example.gov.test or visit https://novascotia.ca/nse/dept/offices.asp."
    assert not bh.dirty_embedded_ocr(clean_email, text_source="embedded_text", has_images=1)


def test_v4_dinm_97tg_p1_and_qe99_gg4h_p2_cover_letters() -> None:
    cover_2018 = "\n".join([
        "NOVA SCOTIA",
        "Lands and Forestry",
        "December 13, 2018",
        "",
        "Dear",
        "",
        "Re: You are entitled to part of the information you requested – 2018-07915-DLF",
        "Lands and Forestry received your application for access to information under the "
        "Freedom of Information and Protection of Privacy Act on November 23, 2018.",
        "The severed information is exempt from disclosure under the Act for the following reasons:",
        "- Section 14: advice by or for a public body or minister.",
        "- Section 20: unreasonable invasion of personal privacy.",
    ])
    small_boxes = [
        {"redaction_kind": "filled", "codes": [], "bbox": [0.1065, 0.3259, 0.3387, 0.3806]},
        {"redaction_kind": "filled", "codes": [], "bbox": [0.1581, 0.4096, 0.2806, 0.4312]},
    ]
    assert bh.redacted_addressee_block(cover_2018, has_images=1, kept_redactions=small_boxes)
    r1 = bh.assess_page(
        cover_2018,
        text_source="paddleocr_vl_1_6_wave2_20261203",
        redactions=small_boxes,
        has_images=1,
        has_figure=1,
    )
    assert "redacted_addressee_block" in r1["warnings"]
    assert r1["prefer_scan_default"] is True
    assert r1["quality_note"]

    # Non-blank addressee ("Dear Ms. Jones:") does not trigger.
    named_cover = cover_2018.replace("\nDear\n", "\nDear Ms. Jones:\n")
    assert not bh.redacted_addressee_block(named_cover, has_images=1, kept_redactions=small_boxes)

    # qe99-gg4h p2: FOIPOP cover letter page 2 with grey applicant-name bar between Page 2 and date.
    cover_p2 = "\n".join([
        "Page 2",
        "",
        "November 27, 2026",
        "",
        "Please contact Example Person at 902-555-0126 or by e-mail at contact.desk@example.gov.test, if you",
        "need further assistance regarding this application.",
        "",
        "Sincerely,",
        "",
        "Sample Person",
        "Executive Deputy Minister",
    ])
    assert bh.redacted_addressee_block(cover_p2, has_images=1, kept_redactions=[])
    r2 = bh.assess_page(cover_p2, text_source="embedded_text", has_images=1)
    assert "redacted_addressee_block" in r2["warnings"]
    assert r2["prefer_scan_default"] is True

    # Negative guard: ache-jv5v p2 (no Page 2 + Date header) stays text-first & clean.
    ache_p2 = (
        "response to your FOIPOP application will be made public after 14 days.\n\n"
        "Please contact Example Person at 902-555-0145 if you need further assistance regarding this application.\n\n"
        "Yours truly,\nSample Person\nExecutive Deputy Minister"
    )
    assert not bh.redacted_addressee_block(ache_p2, has_images=1, kept_redactions=[])
    r_ache = bh.assess_page(ache_p2, text_source="embedded_text", has_images=1)
    assert r_ache["prefer_scan_default"] is False
    assert r_ache["warnings"] == []

