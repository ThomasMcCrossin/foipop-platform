"""Behavior tests for ns-government-watch/scripts/foipop_ocr_quality_gate.py."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "ns-government-watch" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import foipop_ocr_quality_gate as gate


def test_clean_budget_table_passes_strict_gate() -> None:
    text = "\n".join(
        [
            "Page 101",
            "General Conditions      $ 815,396",
            "Demolition              $   9,350",
            "Outdoor pool            $ 1,322,470",
            "Total =                 $ 7,149,885",
        ]
    )
    ev = gate.evaluate_page({"page_id": "foipop-page:t2ya-d5kc:p0088", "status": "ok", "finish_reason": "stop", "text": text})
    assert ev["status"] == "strict_pass"
    assert ev["flags"] == []
    assert ev["route"] == "accept"
    assert ev["keep_baseline_pending_review"] is False


def test_detects_column_scrambled_budget_table() -> None:
    scrambled = (
        "General Conditions Demolition Formwork Rebar Concrete Finishing Masonry Roofing "
        "Drywall Flooring Painting 815,396 9,350 160,020 98,131 60,527 27,314 17,683 "
        "181,088 229,782 235,716 7,149,885"
    )
    ev = gate.evaluate_page({"page_id": "foipop-page:test:p0001", "status": "ok", "finish_reason": "stop", "text": scrambled})
    assert ev["status"] == "flagged"
    assert "column_scrambled_numbers" in ev["flags"]
    assert ev["route"] == "chandra_table_geometry"


def test_detects_runaway_line_repeat_and_block_loop() -> None:
    loop_text = "\n".join(["Halifax"] * 25)
    ev = gate.evaluate_page({"page_id": "foipop-page:2zvr-ip7q:p0124", "status": "ok", "finish_reason": "length", "text": loop_text})
    assert ev["status"] == "flagged"
    assert "finish_length" in ev["flags"]
    assert "runaway_line_repeat" in ev["flags"]
    assert ev["route"] == "chandra_or_minicpm_escalation"


def test_detects_empty_table_cells() -> None:
    tbl = "\n".join(
        [
            "| Item | Qty | Unit | Rate | Subtotal |",
            "| --- | --- | --- | --- | --- |",
            "| Concrete | 1 | | | |",
            "| Rebar | 2 | | | |",
            "| Masonry | 3 | | | |",
            "| Drywall | 4 | | | |",
        ]
    )
    ev = gate.evaluate_page({"page_id": "foipop-page:t2ya-d5kc:p0015", "status": "ok", "finish_reason": "stop", "text": tbl})
    assert ev["status"] == "flagged"
    assert "empty_table_cells" in ev["flags"]
    assert ev["route"] == "chandra_table_geometry"


def test_detects_symbol_soup() -> None:
    soup = "SO 08 in 00 © i 00 a ® 0 ™ § ¶ ¤ ¦ ¬ ± µ © ® ™ § ¶ ¤ ¦ ¬ ± µ 7,149,885 " * 3
    ev = gate.evaluate_page({"page_id": "foipop-page:test:p0002", "status": "ok", "finish_reason": "stop", "text": soup})
    assert ev["status"] == "flagged"
    assert "symbol_soup" in ev["flags"]
    assert ev["route"] == "chandra_or_olmocr2_rescan"


def test_high_conf_baseline_number_hallucination_triggers_fidelity_hold() -> None:
    baseline = (
        "Contract awarded to Maritime Paving Ltd for Highway 101 widening. "
        "Bid amounts: $815,396, $160,020, $98,131, $1,322,470, and $7,149,885. "
        "Signed by Shelby Dunmore, Robin Sample, Chrystal Landmarke, Casey Jardine, Anna Hollstra, Gordon Mockley."
    )
    # Fluent VLM output that quietly corrupts three numbers!
    hallucinated = (
        "Contract awarded to Maritime Paving Ltd for Highway 101 widening. "
        "Bid amounts: $815,396, $169,020, $93,131, $1,322,470, and $7,140,885. "
        "Signed by Shelby Dunmore, Robin Sample, Chrystal Landmarke, Casey Jardine, Anna Hollstra, Gordon Mockley."
    )
    ev = gate.evaluate_page(
        {"page_id": "foipop-page:wave2:p0010", "status": "ok", "finish_reason": "stop", "text": hallucinated},
        baseline_text=baseline,
        baseline_mean_conf=95.4,
    )
    assert ev["status"] == "flagged"
    assert "number_fidelity_drift" in ev["flags"]
    assert ev["keep_baseline_pending_review"] is True
    assert ev["route"] == "chandra_fidelity_adjudication"
    assert "160020" in ev["fidelity"]["missing_numbers"]


def test_high_conf_baseline_proper_noun_drift_triggers_fidelity_hold() -> None:
    baseline = (
        "Attendees: Shelby Dunmore, Robin Sample, Chrystal Landmarke, Gordon Mockley, "
        "Alex Nordani, Edgard Molina, Michael Marlow, Miles Marwick, Matthew Tester."
    )
    drifted = (
        "Attendees: Shelby Dunmore, Robin Sample, Crystal Landmark, Gordon Muckley, "
        "Alex Nordane, Edward Molina, Michael Marlow, Miles Marwick, Matthew Tester."
    )
    ev = gate.evaluate_page(
        {"page_id": "foipop-page:wave2:p0011", "status": "ok", "finish_reason": "stop", "text": drifted},
        baseline_text=baseline,
        baseline_mean_conf=94.1,
    )
    assert ev["status"] == "flagged"
    assert "proper_noun_fidelity_drift" in ev["flags"]
    assert ev["keep_baseline_pending_review"] is True
    assert ev["route"] == "chandra_fidelity_adjudication"


def test_low_conf_baseline_does_not_trigger_fidelity_hold() -> None:
    # Below 92 conf, Tesseract itself is untrusted (e.g., t2ya-d5kc p88 at 70.2 conf)
    baseline = "Garbled 12345 67890 11111 22222 SO 08 in 00"
    clean_vlm = "General Conditions $ 815,396\nTotal = $ 7,149,885"
    ev = gate.evaluate_page(
        {"page_id": "foipop-page:wave1:p0088", "status": "ok", "finish_reason": "stop", "text": clean_vlm},
        baseline_text=baseline,
        baseline_mean_conf=70.2,
    )
    assert ev["status"] == "strict_pass"
    assert ev["fidelity"]["checked"] is False


def test_cli_reads_sqlite_baselines_and_writes_summary_and_queue(tmp_path: Path) -> None:
    db = tmp_path / "test.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE foipop_pages (page_id TEXT PRIMARY KEY, text TEXT, text_source TEXT, mean_conf REAL)")
    con.execute(
        "INSERT INTO foipop_pages VALUES (?, ?, 'ocr', 95.0)",
        ("foipop-page:a:p0001", "Values 1001 2002 3003 4004 5005"),
    )
    con.execute(
        "INSERT INTO foipop_pages VALUES (?, ?, 'ocr', 96.0)",
        ("foipop-page:a:p0002", "Values 1001 2002 3003 4004 5005"),
    )
    con.commit()
    con.close()

    inp = tmp_path / "in.jsonl"
    inp.write_text(
        "\n".join(
            [
                json.dumps({"page_id": "foipop-page:a:p0001", "asset_id": "a", "page_number": 1, "status": "ok", "finish_reason": "stop", "text": "Values 1001 2002 3003 4004 5005"}),
                json.dumps({"page_id": "foipop-page:a:p0002", "asset_id": "a", "page_number": 2, "status": "ok", "finish_reason": "stop", "text": "Values 1001 9999 8888 4004 5005"}),
            ]
        )
        + "\n"
    )
    out_sum = tmp_path / "sum.json"
    out_q = tmp_path / "q.jsonl"
    summary = gate.run_cli(inp, out_sum, out_q, db)
    assert summary["total_pages"] == 2
    assert summary["strict_pass"] == 1
    assert summary["flagged"] == 1
    assert summary["baseline_fidelity_checked"] == 2
    assert summary["keep_baseline_pending_review"] == 1
    queued = [json.loads(ln) for ln in out_q.read_text().splitlines() if ln.strip()]
    assert len(queued) == 1
    assert queued[0]["page_id"] == "foipop-page:a:p0002"
    assert "number_fidelity_drift" in queued[0]["flags"]


def test_detects_vertical_column_scramble_from_school_board_table() -> None:
    vertical_scrambled = "\n".join(
        [
            "Annapolis",
            "CB Vic",
            "Chignecto",
            "CSAP",
            "Halifax",
            "South Shore",
            "Strait",
            "Tri County",
            "12,717",
            "12,477",
            "19,380",
            "5,348",
            "47,355",
            "6,242",
            "6,058",
            "5,694",
            "115,271",
            "29.50",
            "375,097",
        ]
    )
    ev = gate.evaluate_page(
        {"page_id": "foipop-page:2drq-thm8:p0033", "status": "ok", "finish_reason": "stop", "text": vertical_scrambled}
    )
    assert ev["status"] == "flagged"
    assert "vertical_column_scramble" in ev["flags"]
    assert ev["route"] == "chandra_table_geometry"


def test_detects_dropped_foipop_redaction_marker() -> None:
    baseline = (
        "ISSUE / CURRENT SITUATION:\n"
        "- On May 31, 2021, the Commission submitted its report.\n"
        "- 14(1)\n"
        "RECOMMENDATION / ADVICE:\n"
        "- 14(1)\n"
    )
    # VLM kept the second 14(1) but silently dropped the first redaction box
    candidate = (
        "ISSUE / CURRENT SITUATION:\n"
        "- On May 31, 2021, the Commission submitted its report.\n"
        "RECOMMENDATION / ADVICE:\n"
        "- 14(1)\n"
    )
    ev = gate.evaluate_page(
        {"page_id": "foipop-page:56s8-myzf:p0133", "status": "ok", "finish_reason": "stop", "text": candidate},
        baseline_text=baseline,
        baseline_mean_conf=95.47,
    )
    assert ev["status"] == "flagged"
    assert "redaction_marker_dropped" in ev["flags"]
    assert ev["fidelity"]["missing_redactions"] == ["14(1) (1/2)"]
    assert ev["keep_baseline_pending_review"] is True
    assert ev["route"] == "chandra_fidelity_adjudication"


def test_redaction_marker_does_not_fuse_across_newlines_or_subsection_ocr_noise() -> None:
    baseline = "Account No. 20(1) Project Address. Also 12(1)(a)(ili) applies.\n(1) Interest rate is calculated half-yearly."
    candidate = "Account No.\n\n20(1)\n\n(1) Interest rate is calculated half-yearly.\nAlso 12(1)(a)(i) applies."
    ev = gate.evaluate_page(
        {"page_id": "foipop-page:49dc-vci6:p0224", "status": "ok", "finish_reason": "stop", "text": candidate},
        baseline_text=baseline,
        baseline_mean_conf=95.0,
    )
    assert "redaction_marker_dropped" not in ev["flags"]


def test_glued_calendar_digits_and_single_tesseract_typos_do_not_false_flag() -> None:
    baseline = (
        "Calendar 2021: 12345 6 7 8 91011121314 15 16 17 18 19 20 2022 2023. "
        "Boards: Annapolis, Chignacto, Halitax, Strait, Yarmouth, Pictou, Truro."
    )
    cleaned_vlm = (
        "Calendar 2021: 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 2022 2023. "
        "Boards: Annapolis, Chignecto, Halifax, Strait, Yarmouth, Pictou, Truro."
    )
    ev = gate.evaluate_page(
        {"page_id": "foipop-page:7pgx-ettj:p0134", "status": "ok", "finish_reason": "stop", "text": cleaned_vlm},
        baseline_text=baseline,
        baseline_mean_conf=93.0,
    )
    assert ev["status"] == "strict_pass"
    assert ev["flags"] == []


def test_detects_foreign_script_hallucination() -> None:
    ev = gate.evaluate_page(
        {
            "page_id": "foipop-page:rv3b-b2au:p0005",
            "status": "ok",
            "finish_reason": "stop",
            "text": "Please note many municipal原因 may have been caused by water supplies.",
        }
    )
    assert ev["status"] == "flagged"
    assert "foreign_script_hallucination" in ev["flags"]
    assert ev["route"] == "chandra_or_olmocr2_rescan"


def test_detects_indented_orphan_table_rows() -> None:
    table = "\n".join(
        [
            "DSP (HM)    Medical Transp.    150    7    $150.00    8    $150.00",
            "                    >150 - 250    9    $182.57    14    $191.91",
            "                    150    91    $150.00    94    $150.00",
            "                    >150 - 250    117    $194.96    139    $194.11",
            "                    150    652    $150.00    657    $150.00",
        ]
    )
    ev = gate.evaluate_page({"page_id": "foipop-page:gup6-f87p:p0004", "status": "ok", "finish_reason": "stop", "text": table})
    assert ev["status"] == "flagged"
    assert "indented_orphan_table_rows" in ev["flags"]
    assert ev["route"] == "chandra_table_geometry"


def test_detects_two_col_empty_table_and_runaway_pipe_wall() -> None:
    two_col = "\n".join(["Moderate (2) | ", "Serious (3) | ", "Critical (4) | ", "Catastrophic (5) | "])
    ev1 = gate.evaluate_page({"page_id": "foipop-page:hkh6-dyzz:p0019", "status": "ok", "finish_reason": "stop", "text": two_col})
    assert "empty_table_cells" in ev1["flags"]

    pipe_wall = "TOTAL (Batch 2) | $240,694 | " + " | ".join([""] * 35)
    ev2 = gate.evaluate_page({"page_id": "foipop-page:knz9-8p47:p0017", "status": "ok", "finish_reason": "stop", "text": pipe_wall})
    assert "empty_table_cells" in ev2["flags"]


def test_detects_email_header_phase_shift() -> None:
    shifted = "\n".join(
        [
            "From: 20(1)",
            "Sent: Sample Person @corp.example.com",
            "To: Wednesday, November 21, 2018 4:52 PM",
            "Subject: example.ca",
        ]
    )
    ev = gate.evaluate_page({"page_id": "foipop-page:65kz-aufw:p0005", "status": "ok", "finish_reason": "stop", "text": shifted})
    assert ev["status"] == "flagged"
    assert "email_header_phase_shift" in ev["flags"]
    assert ev["route"] == "chandra_table_geometry"


def test_detects_ns_false_friend_place_drop_length_collapse_dollar_phone_domain_html() -> None:
    # 1. Global false-friend swap (Annapolis -> Minneapolis) + dropped NS place
    ev1 = gate.evaluate_page(
        {
            "page_id": "foipop-page:6rzc-zj5q:p0015",
            "status": "ok",
            "finish_reason": "stop",
            "text": "Summary of the 2020 year-end land sale of the Minneapolis Area and regional roads.",
        },
        baseline_text="Summary of the 2020 year-end land sale of the Annapolis Area and regional roads.",
        baseline_mean_conf=88.0,
    )
    assert "ns_false_friend_hallucination" in ev1["flags"]
    assert "ns_place_entity_drift" in ev1["flags"]
    assert ev1["fidelity"]["missing_ns_places"] == ["annapolis"]

    # 2. Curly-apostrophe Mi'kmaq vs Mi’kmaq must NOT false-flag
    ev_apos = gate.evaluate_page(
        {
            "page_id": "foipop-page:test:p0009",
            "status": "ok",
            "finish_reason": "stop",
            "text": "Consultation with Mi\u2019kmaq communities in Lunenburg County regarding water permits.",
        },
        baseline_text="Consultation with Mi'kmaq communities in Lunenburg County regarding water permits.",
        baseline_mean_conf=90.0,
    )
    assert ev_apos["status"] == "strict_pass"

    # 3. Silent >=55% text-length collapse + dropped $500,000 figure
    base_long = "Property Online Map County COLCHESTER Value $500,000. " + ("Details about parcel and land registration. " * 12)
    ev3 = gate.evaluate_page(
        {"page_id": "foipop-page:7fmw-exe6:p0033", "status": "ok", "finish_reason": "stop", "text": "Property Online Map Page 1 of 1"},
        baseline_text=base_long,
        baseline_mean_conf=90.5,
    )
    assert "len_collapse_gt55pct" in ev3["flags"]
    assert "big_dollar_dropped" in ev3["flags"]

    # 4. (902) -> (802) phone, @novascotla.ca domain typo, and raw HTML leak
    ev4 = gate.evaluate_page(
        {
            "page_id": "foipop-page:test:p0012",
            "status": "ok",
            "finish_reason": "stop",
            "text": "Contact J***@novascotla.ca or 802-555-0136. <table><tr><td>Total</td></tr></table>",
        },
        baseline_text="Contact J***@novascotia.ca or 902-555-0136. Total",
        baseline_mean_conf=84.0,
    )
    assert "phone_902_to_202" in ev4["flags"]
    assert "ns_domain_typo" in ev4["flags"]
    assert "raw_html_leak" in ev4["flags"]


def test_cli_supports_rapidocr_anchor_jsonl(tmp_path: Path) -> None:
    anchor = tmp_path / "rapidocr.jsonl"
    anchor.write_text(
        json.dumps(
            {
                "page_id": "foipop-page:new1:p0001",
                "status": "ok",
                "avg_conf": 95.5,
                "text": "Municipality of the District of Lunenburg budget $500,000 approved.",
            }
        )
        + "\n"
    )
    inp = tmp_path / "vlm.jsonl"
    inp.write_text(
        json.dumps(
            {
                "page_id": "foipop-page:new1:p0001",
                "asset_id": "new1",
                "page_number": 1,
                "status": "ok",
                "finish_reason": "stop",
                "text": "Municipality of the District of Luxembourg budget $50,000 approved.",
            }
        )
        + "\n"
    )
    summary = gate.run_cli(inp, tmp_path / "s.json", tmp_path / "q.jsonl", None, anchor_jsonl=anchor)
    assert summary["flagged"] == 1
    assert "ns_false_friend_hallucination" in summary["flag_counts"]
    assert "big_dollar_dropped" in summary["flag_counts"]


def test_bare_redaction_placeholder_and_db_coded_redaction_dropped(tmp_path: Path) -> None:
    # 1. Bare email domain ("From: @example.com>") with zero exemption marker
    ev1 = gate.evaluate_page(
        {
            "page_id": "foipop-page:ce3n-e9ap:p0179",
            "status": "ok",
            "finish_reason": "stop",
            "text": "From: @example.com>\nSubject: RE: Marine Sites\nHi Amanda, please call.",
        }
    )
    assert "bare_redaction_placeholder" in ev1["flags"]
    assert ev1["route"] == "chandra_fidelity_adjudication"

    # Same text WITH an explicit 20(1) marker must NOT trigger bare_redaction_placeholder
    ev1_ok = gate.evaluate_page(
        {
            "page_id": "foipop-page:ce3n-e9ap:p0179",
            "status": "ok",
            "finish_reason": "stop",
            "text": "20(1) From: @example.com>\nSubject: RE: Marine Sites\nHi Amanda, please call.",
        }
    )
    assert "bare_redaction_placeholder" not in ev1_ok["flags"]

    # 2. Truncated NS phone suffix ("reached at 902-") with zero exemption marker
    ev2 = gate.evaluate_page(
        {
            "page_id": "foipop-page:a6n4-iufh:p0096",
            "status": "ok",
            "finish_reason": "stop",
            "text": "If someone is available to address them, I can be reached at 902-",
        }
    )
    assert "bare_redaction_placeholder" in ev2["flags"]

    # 3. DB coded visible_redactions present while OCR output has zero redaction markers
    import sqlite3

    db_path = tmp_path / "mini.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE foipop_pages (page_id TEXT, text TEXT, mean_conf REAL, text_source TEXT)")
    con.execute("CREATE TABLE foipop_page_regions (page_id TEXT, extraction_source TEXT, text TEXT)")
    con.execute(
        "INSERT INTO foipop_page_regions VALUES (?, 'visible_redactions', '[REDACTED 20(1)]')",
        ("foipop-page:demo:p0002",),
    )
    con.execute(
        "INSERT INTO foipop_page_regions VALUES (?, 'visible_redactions', '[REDACTED]')",
        ("foipop-page:demo:p0003",),
    )
    con.commit()
    con.close()

    inp = tmp_path / "vlm_db.jsonl"
    inp.write_text(
        "\n".join(
            [
                json.dumps({"page_id": "foipop-page:demo:p0002", "asset_id": "demo", "page_number": 2, "status": "ok", "finish_reason": "stop", "text": "Dear Minister, thank you for your note."}),
                json.dumps({"page_id": "foipop-page:demo:p0003", "asset_id": "demo", "page_number": 3, "status": "ok", "finish_reason": "stop", "text": "Dear Minister, unlabeled box only."}),
            ]
        )
        + "\n"
    )
    summary = gate.run_cli(inp, tmp_path / "s2.json", tmp_path / "q2.jsonl", db_path)
    assert summary["flagged"] == 1
    assert summary["flag_counts"] == {"db_coded_redaction_dropped": 1}


MOORES_FORD_LABELS = [
    "Structure", "Structure Type", "Structure Configuration", "Highway", "Location Description",
    "Inspector", "Assistant Inspector", "Inspection Date", "Inspection Type", "Overall Rating",
    "Previous Inspection Rating", "Is Followup Requested", "Has Followup Completed", "Is Created in Error",
]
MOORES_FORD_VALUES = [
    "PIC085: MOORE'S FORD", "Bridge", "Steel Through Truss", "WEST BRANCH",
    "West Branch, 0.7 km North from Black River Road", "Robin Sample", "May 11, 2015", "Level 2v", "5", "No", "No", "No",
]


def test_detects_detached_form_columns_from_bridge_inspection() -> None:
    # 2026-02482-DPW p.3: labels read as one column, values as a second column (#150).
    text = "\n".join(["Inspection Details - MOORE'S FORD", *MOORES_FORD_LABELS, "", *MOORES_FORD_VALUES])
    ev = gate.evaluate_page({"page_id": "foipop-page:g7f6-bduy:p0003", "status": "ok", "finish_reason": "stop", "text": text})
    assert "detached_form_columns" in ev["flags"]
    assert ev["status"] == "flagged"
    assert ev["route"] == "chandra_table_geometry"


def test_paired_form_rows_are_not_detached() -> None:
    text = "\n".join(f"{label} | {value}" for label, value in zip(MOORES_FORD_LABELS, MOORES_FORD_VALUES))
    assert gate.detect_detached_form_columns(text) is None


def test_email_header_block_is_not_a_detached_form() -> None:
    labels = ["From:", "Sent:", "To:", "Cc:", "Subject:", "Attachments:", "Importance:", "Bcc:"]
    values = ["Smith, Jane", "July 28, 2022 8:52 AM", "Doe, John", "Roe, Richard A", "RE: Briefing", "note.docx", "High", "-"]
    assert gate.detect_detached_form_columns("\n".join([*labels, *values])) is None
