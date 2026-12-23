"""Dataset heading, spliced-table and classification guards (#188)."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "ns-government-watch" / "scripts"
PROJECTION_SCRIPT = SCRIPTS / "export_foipop_public_site_projection.py"
sys.path.insert(0, str(SCRIPTS))

import foipop_dataset_projection as dp  # noqa: E402


def load_projection_module():
    spec = importlib.util.spec_from_file_location("export_foipop_public_site_projection", PROJECTION_SCRIPT)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


P0473_CHART_DESCRIPTION = (
    "A 3D pie chart illustrating the distribution of cost drivers by Education Entity. "
    "The chart is divided into six segments: NSTU (53%), NSGEU (12%), CUPE (22%), "
    "Non-Union (4%), PSAANS (5%), and NSUPE (2%)."
)

# 2hgp-6kku p.43: two disconnected pipe tables, each preceded by a VLM chart description.
P0043_PAGE_TEXT = "\n".join(
    [
        "2025/26 EDUCATION ESTIMATES NOTE   Confidential Advice   Page 43",
        P0473_CHART_DESCRIPTION,
        "[Image: 3D pie chart showing the distribution of cost drivers by Education Entity]",
        "| Education Entity | Percentage |",
        "| --- | --- |",
        "| NSTU | 53% |",
        "| NSGEU | 12% |",
        "| CUPE | 22% |",
        "| Non-Union | 4% |",
        "| PSAANS | 5% |",
        "| NSUPE | 2% |",
        "",
        P0473_CHART_DESCRIPTION,
        "[Image: 3D pie chart showing the distribution of cost drivers by Education Entity]",
        "| Cost Driver | Percentage |",
        "| --- | --- |",
        "| Salaries | 78% |",
        "| Benefits | 12% |",
        "| Supplies | 5% |",
        "| Travel | 3% |",
        "| Other | 2% |",
    ]
)

# 24yi-a4ji p.5: a printed heading, a timeline image description, and a clean 10-row table.
P0005_PAGE_TEXT = "\n".join(
    [
        "Page 5",
        "A Statistical Snapshot for 2025/26",
        "[Image: A horizontal timeline infographic showing key statistics across the school year]",
        "| Statistic | Value |",
        "| --- | --- |",
        "| Total students | 123,456 |",
        "| Schools | 401 |",
        "| Educators | 10,250 |",
        "| Average class size | 21.4 |",
        "| Graduation rate | 89% |",
        "| Budget | $1,234,500 |",
        "| Boards | 7 |",
        "| Programs | 52 |",
        "| Libraries | 380 |",
        "| Buses | 1,402 |",
    ]
)

# 2hgp-6kku p.28: budget bullets and raw slide metric callouts above a 10-column table.
P0028_PAGE_TEXT = "\n".join(
    [
        "# PRE-PRIMARY",
        "BUDGET HIGHLIGHTS:",
        "- 2026-27 Budget $71.5 Million",
        "- Enrolment increase: 4.2%",
        "Additional Information:",
        "Avg Students per ECE: **6.0 Students: 1 ECE**                    Avg Students per Class: **15.1**",
        "Avg Cost per Class: **$169,400**                    Avg Cost per Student: **$11,200**",
        "| Entity | Students | # of Classes | Total Cost |",
        "| --- | --- | --- | --- |",
        "| NSTU | 6.0 | 1 | $169,400 |",
        "| NSGEU | 15.1 | 2 | $338,800 |",
    ]
)


def test_p0043_extracts_two_separate_clean_tables_without_vlm_headings() -> None:
    tables = dp.extract_contiguous_pipe_tables(P0043_PAGE_TEXT)
    assert len(tables) == 2
    assert tables[0]["headers"] == ["Education Entity", "Percentage"]
    assert tables[1]["headers"] == ["Cost Driver", "Percentage"]
    assert tables[0]["heading"] == "Education Entity · Percentage"
    assert tables[1]["heading"] == "Cost Driver · Percentage"
    for table in tables:
        assert not dp.is_vlm_image_description(table["heading"])
        assert table["subtitle"] is not None
        assert "pie chart" in table["subtitle"].lower()
        assert table["classification"]["is_clean_table"] is True
        assert table["classification"]["status"] == "clean"
        assert table["classification"]["is_page_description"] is False


def test_p0043_contiguous_tables_are_not_spliced_together() -> None:
    tables = dp.extract_contiguous_pipe_tables(P0043_PAGE_TEXT)
    all_rows = [row for table in tables for row in table["rows"]]
    assert not any(row and row[0] == "Cost Driver" for row in all_rows)
    assert not dp.detect_spliced_table(tables[0]["headers"], tables[0]["rows"])
    assert not dp.detect_spliced_table(tables[1]["headers"], tables[1]["rows"])


def test_already_spliced_2_in_1_table_is_never_clean() -> None:
    headers = ["Education Entity", "Percentage"]
    rows = [
        ["NSTU", "53%"],
        ["NSGEU", "12%"],
        ["Cost Driver", "Percentage"],
        ["Salaries", "78%"],
        ["Benefits", "12%"],
        ["Supplies", "5%"],
    ]
    assert dp.detect_spliced_table(headers, rows) is True
    result = dp.classify_dataset_table(headers, rows)
    assert result["table_class"] == "needs_visual_check"
    assert result["status"] == "needs_visual_check"
    assert result["is_clean_table"] is False
    assert "spliced_multi_table" in result["warnings"]


def test_p0005_clean_summary_table_uses_printed_heading_and_stays_clean() -> None:
    tables = dp.extract_contiguous_pipe_tables(P0005_PAGE_TEXT)
    assert len(tables) == 1
    table = tables[0]
    assert table["heading"] == "A Statistical Snapshot for 2025/26"
    assert table["subtitle"] is not None
    assert "timeline infographic" in table["subtitle"].lower()
    assert len(table["rows"]) == 10
    assert table["classification"]["table_class"] == "clean_table"
    assert table["classification"]["status"] == "clean"
    assert table["classification"]["is_clean_table"] is True
    assert table["classification"]["is_page_description"] is False


def test_p0005_never_inverts_to_page_description_from_image_caption() -> None:
    headers = ["Statistic", "Value"]
    rows = [["Total students", "123,456"], ["Schools", "401"], ["Graduation rate", "89%"]]
    caption = "[Image: A horizontal timeline infographic showing key statistics]"
    result = dp.classify_dataset_table(headers, rows, caption=caption)
    assert result["table_class"] == "clean_table"
    assert result["status"] == "clean"
    assert result["is_page_description"] is False
    assert "page_description_not_table" not in result["warnings"]


def test_p0028_skips_raw_metric_callouts_and_selects_pre_primary() -> None:
    assert dp.is_raw_metric_callout("Avg Cost per Class: **$169,400**     Avg Cost per Student: **$11,200**")
    assert dp.is_raw_metric_callout("Avg Students per ECE: **6.0 Students: 1 ECE**   Avg Students per Class: **15.1**")
    tables = dp.extract_contiguous_pipe_tables(P0028_PAGE_TEXT)
    assert len(tables) == 1
    assert tables[0]["heading"] == "PRE-PRIMARY"


def test_true_page_description_cases_are_not_clean() -> None:
    single_column = dp.classify_dataset_table(["Description"], [["Only one column"], ["Still one column"]])
    assert single_column["table_class"] == "page_description"
    assert single_column["status"] == "needs_visual_check"
    assert single_column["is_page_description"] is True
    assert "page_description_not_table" in single_column["warnings"]

    vlm_rows = [
        [
            "A 3D pie chart illustrating the distribution of cost drivers by Education Entity.",
            "This image shows the annual totals across the school boards.",
        ],
        [
            "The chart is divided into six segments: NSTU, NSGEU, CUPE, Non-Union.",
            "The figure depicts the same totals in a second panel.",
        ],
    ]
    vlm_result = dp.classify_dataset_table(["First", "Second"], vlm_rows)
    assert vlm_result["table_class"] == "page_description"
    assert vlm_result["is_clean_table"] is False

    long_prose = (
        "The department reviewed the application and found that the responsive records "
        "were prepared in the ordinary course of business across several program areas and regions."
    )
    prose_result = dp.classify_dataset_table(
        ["Section", "Details"],
        [[long_prose, long_prose], [long_prose, long_prose]],
    )
    assert prose_result["table_class"] == "page_description"
    assert prose_result["is_page_description"] is True


def test_word_boundary_truncation_is_bounded_and_never_splits_a_word() -> None:
    text = (
        "Education Entity Funding Allocation and Cost Driver Summary for Nova Scotia "
        "Public Schools and Regional Centres for Education in 2025/26"
    )
    cleaned = dp.clean_heading_text(text, max_chars=75)
    assert len(cleaned) <= 75
    assert cleaned.endswith("…")
    prefix = cleaned[:-1]
    assert prefix in text
    assert not text[len(prefix)].isalnum()
    assert prefix.split() == text[: len(prefix)].split()


def test_usable_heading_rejections() -> None:
    bad = [
        "",
        "abc",
        "Page 42",
        "Intended for Public Use",
        "Not Responsive",
        "---",
        "[Image: A horizontal timeline infographic]",
        P0473_CHART_DESCRIPTION,
        "Avg Cost per Class: $169,400 Avg Cost per Student: $11,200",
        "20(1)",
        "Additional Information:",
        "BUDGET HIGHLIGHTS:",
        "KEY FACTS & FIGURES:",
        "EDUCATION PROGRAM   ESTIMATES NOTE   Confidential Advice",
        "This is a long prose sentence that starts as a heading and then goes on and on with enough words to form a full sentence.",
    ]
    for value in bad:
        assert not dp.is_usable_dataset_heading(value), value
    for value in ["PRE-PRIMARY", "A Statistical Snapshot for 2025/26", "# Budget Overview", "Example table"]:
        assert dp.is_usable_dataset_heading(value), value


def test_select_dataset_heading_falls_back_to_headers_then_data_table() -> None:
    page_text = "[Image: A horizontal timeline infographic]\n| col_1 | 20(1) | Price |\n| --- | --- | --- |\n| a | b | 1 |"
    heading, subtitle = dp.select_dataset_heading(page_text, 1, headers=["col_1", "20(1)", "Price"])
    assert heading == "Price"
    assert subtitle is not None

    no_headers = "| col_1 | 20(1) |\n| --- | --- |\n| a | b |"
    heading, _ = dp.select_dataset_heading(no_headers, 0, headers=["col_1", "20(1)"], page_number=4)
    assert heading == "Data table (p.4)"
    heading, _ = dp.select_dataset_heading(no_headers, 0, headers=["col_1", "20(1)"])
    assert heading == "Data table"


def test_sanitize_table_projection_metadata_guards_vlm_and_metric_callouts() -> None:
    headers = ["Education Entity", "Percentage"]
    vlm_result = dp.sanitize_table_projection_metadata(
        P0473_CHART_DESCRIPTION,
        "[Image: 3D pie chart showing cost drivers]",
        headers=headers,
        rows=[["NSTU", "53%"], ["NSGEU", "12%"]],
        page_number=43,
    )
    assert vlm_result["title"] == "Education Entity · Percentage"
    assert vlm_result["caption"] is None
    assert vlm_result["demoted_subtitle"] is not None
    assert "pie chart" in vlm_result["demoted_subtitle"].lower()
    assert vlm_result["classification"]["table_class"] == "clean_table"

    metric_result = dp.sanitize_table_projection_metadata(
        "Avg Cost per Class: $169,400     Avg Cost per Student: $11,200",
        None,
        headers=["Entity", "Students"],
        rows=[["NSTU", "6.0"], ["NSGEU", "15.1"]],
        page_number=28,
    )
    assert metric_result["title"] == "Entity · Students"
    assert metric_result["demoted_subtitle"] is None

    no_headers = dp.sanitize_table_projection_metadata(
        "Avg Cost per Class: $169,400",
        None,
        page_number=28,
    )
    assert no_headers["title"] == "Data table (p.28)"
    assert no_headers["classification"] is None

    clean = dp.sanitize_table_projection_metadata(
        "Example table",
        None,
        headers=["Name", "Amount"],
        rows=[["Example", "$10"], ["Second", "$20"]],
    )
    assert clean["title"] == "Example table"
    assert clean["caption"] is None
    assert clean["demoted_subtitle"] is None
    assert clean["classification"]["table_class"] == "clean_table"


def _table_artifact_row(title, caption, raw_json, page_number=43):
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE table_row (
            table_artifact_id TEXT,
            region_representation_id TEXT,
            region_id TEXT,
            page_id TEXT,
            asset_id TEXT,
            page_number INTEGER,
            table_kind TEXT,
            title TEXT,
            caption TEXT,
            row_count INTEGER,
            column_count INTEGER,
            header_row_count INTEGER,
            source_bbox_json TEXT,
            confidence REAL,
            source_model_run_id TEXT,
            source_prompt_version TEXT,
            source_tool_name TEXT,
            source_tool_version TEXT,
            provenance_json TEXT,
            raw_json TEXT,
            created_at TEXT
        );
        """
    )
    connection.execute(
        """
        INSERT INTO table_row VALUES (
            'table-1', 'rep-1', 'region-1', 'page-1', 'asset-1', ?, 'data_table',
            ?, ?, 6, 2, 1, '{}', 0.9, 'run-1', 'prompt-1', 'fixture', '1.0',
            '{}', ?, '2026-12-19T00:00:00Z'
        )
        """,
        (page_number, title, caption, raw_json),
    )
    row = connection.execute("SELECT * FROM table_row").fetchone()
    connection.close()
    return row


def test_exporter_d1_table_artifact_row_rejects_vlm_and_metric_titles_preserving_raw() -> None:
    projection = load_projection_module()

    vlm_row = projection.d1_table_artifact_row(
        _table_artifact_row(
            "[Image: A horizontal timeline infographic showing key statistics]",
            None,
            '{"source_evidence": "kept"}',
            page_number=5,
        )
    )
    assert vlm_row["title"] == "Data table (p.5)"
    vlm_raw = json.loads(vlm_row["raw_json"])
    assert vlm_raw["source_evidence"] == "kept"
    guard = vlm_raw["dataset_projection_guard"]
    assert guard["original_title"] == "[Image: A horizontal timeline infographic showing key statistics]"
    assert guard["demoted_subtitle"] is not None

    metric_title = "Avg Cost per Class: $169,400     Avg Cost per Student: $11,200"
    metric_row = projection.d1_table_artifact_row(
        _table_artifact_row(metric_title, None, "{}", page_number=28)
    )
    assert metric_row["title"] == "Data table (p.28)"
    assert json.loads(metric_row["raw_json"])["dataset_projection_guard"]["original_title"] == metric_title

    clean_row = projection.d1_table_artifact_row(
        _table_artifact_row("Example table", None, "{}", page_number=1)
    )
    assert clean_row["title"] == "Example table"
    assert clean_row["caption"] is None
    assert clean_row["raw_json"] == "{}"


# --- Slice 2 / #188 QA-3: exporter dataset honesty parity -------------------

def test_cognos_filter_strings_and_bare_request_ids_rejected_as_headings() -> None:
    cognos = "Suppress Items - Total is Null or Zero (Rows and columns)"
    assert dp.is_bi_filter_string(cognos)
    for value in (
        cognos,
        "Filter: Department = Health",
        "Report Filters: Fiscal Year 2025",
        "Prompt Values: All",
        "Parameters: Region",
        "Suppress zeros",
    ):
        assert dp.is_bi_filter_string(value), value
        assert not dp.is_usable_dataset_heading(value), value
    assert not dp.is_bi_filter_string("Diesel")

    for value in (
        "2024-02080-HEA",
        "Request 2024-02080-HEA",
        "File # 2018-07915-DLF",
        "2026-02673-PRE / PRE-26-38",
    ):
        assert dp.is_bare_request_id(value), value
        assert not dp.is_usable_dataset_heading(value), value
    assert not dp.is_bare_request_id("2024-25 Budget Summary")
    assert dp.is_usable_dataset_heading("2024-25 Budget Summary")

    page_text = "\n".join(
        [
            cognos,
            "| Department | 2024-25 | 2025-26 |",
            "| --- | --- | --- |",
            "| Health | 100 | 110 |",
        ]
    )
    tables = dp.extract_contiguous_pipe_tables(page_text)
    assert len(tables) == 1
    assert "Department" in tables[0]["heading"]
    assert not dp.is_bi_filter_string(tables[0]["heading"])

    request_page = "\n".join(
        [
            "2024-02080-HEA",
            "| Department | 2024-25 | 2025-26 |",
            "| --- | --- | --- |",
            "| Health | 100 | 110 |",
        ]
    )
    request_tables = dp.extract_contiguous_pipe_tables(request_page)
    assert len(request_tables) == 1
    assert "Department" in request_tables[0]["heading"]
    assert not dp.is_bare_request_id(request_tables[0]["heading"])


def test_placeholder_header_helpers() -> None:
    assert dp.has_synthetic_placeholder_headers(["Diesel", "col_8", "col_9"])
    assert dp.has_generic_placeholder_headers(["Diesel", "col_8", "col_9"])
    assert dp.has_synthetic_placeholder_headers(["Column 2", "Column 3", "Name"])
    assert dp.has_generic_placeholder_headers(["Column 2", "Column 3", "Name"])
    assert not dp.has_synthetic_placeholder_headers(["Column 1", "Name", "Value"])
    assert dp.has_generic_placeholder_headers(["Column 1", "Name", "Value"])
    assert not dp.has_synthetic_placeholder_headers(["Department", "2024-25", "2025-26"])
    assert not dp.has_generic_placeholder_headers(["Statistic", "Value"])


def test_74pm_shifted_headers_and_synthetic_placeholders_never_reconcile() -> None:
    headers = [
        "Diesel",
        "Gasoline",
        "Heating Oil",
        "Propane",
        "Other",
        "Total",
        "col_8",
        "col_9",
        "col_10",
        "col_11",
    ]
    rows = [
        ["2023", "100", "200", "300", "400", "1000", "1", "2", "3", "4"],
        ["2024", "110", "210", "310", "410", "1050", "1", "2", "3", "4"],
        ["2025", "120", "220", "320", "420", "1080", "1", "2", "3", "4"],
        ["2026", "130", "230", "330", "430", "1120", "1", "2", "3", "4"],
    ]
    assert dp.has_synthetic_placeholder_headers(headers)
    assert dp.has_shifted_headers(headers, rows)

    shifted_only_headers = headers[:6]
    shifted_only_rows = [row[:6] for row in rows]
    assert dp.has_shifted_headers(shifted_only_headers, shifted_only_rows)
    assert not dp.has_synthetic_placeholder_headers(shifted_only_headers)

    result = dp.classify_dataset_table(headers, rows, sum_ok=True, source_status="clean")
    assert result["table_class"] == "needs_visual_check"
    assert result["status"] == "needs_visual_check"
    assert result["is_clean_table"] is False
    assert result["totals_verified"] is False
    assert result["quality_badge"] == "check_pdf"
    assert "synthetic_placeholder_headers" in result["warnings"]
    assert "shifted_column_headers" in result["warnings"]

    badge = dp.dataset_quality_badge("clean", sum_ok=True, headers=headers, rows=rows)
    assert badge["totals_verified"] is False
    assert badge["quality_badge"] == "check_pdf"


def test_dfip_needs_visual_check_source_status_never_reconciles() -> None:
    headers = ["Department", "2024-25", "2025-26"]
    rows = [["Health", "100", "110"], ["Education", "200", "210"], ["Transportation", "300", "310"]]
    result = dp.classify_dataset_table(
        headers,
        rows,
        sum_ok=True,
        source_status="needs_visual_check",
    )
    assert result["table_class"] == "needs_visual_check"
    assert result["status"] == "needs_visual_check"
    assert result["totals_verified"] is False
    assert result["quality_badge"] == "check_pdf"

    metadata = dp.sanitize_table_projection_metadata(
        "Departmental spending",
        None,
        headers=headers,
        rows=rows,
        sum_ok=True,
        source_status="needs_visual_check",
    )
    assert metadata["totals_verified"] is False
    assert metadata["quality_badge"] == "check_pdf"

    no_headers = dp.sanitize_table_projection_metadata(
        "Departmental spending",
        None,
        sum_ok=True,
        source_status="needs_visual_check",
    )
    assert no_headers["classification"] is None
    assert no_headers["totals_verified"] is False
    assert no_headers["quality_badge"] == "check_pdf"


def test_clean_verified_table_reconciles() -> None:
    headers = ["Department", "2024-25", "2025-26"]
    rows = [["Health", "100", "110"], ["Education", "200", "210"], ["Transportation", "300", "310"]]
    result = dp.classify_dataset_table(headers, rows, sum_ok=True, source_status="clean")
    assert result["table_class"] == "clean_table"
    assert result["status"] == "clean"
    assert result["is_clean_table"] is True
    assert result["totals_verified"] is True
    assert result["quality_badge"] == "reconciled"

    unsummed = dp.classify_dataset_table(headers, rows, sum_ok=None, source_status="clean")
    assert unsummed["totals_verified"] is False
    assert unsummed["quality_badge"] == "clean"


def test_exporter_d1_table_artifact_row_sanitizes_cognos_and_request_id_titles() -> None:
    projection = load_projection_module()

    cognos_title = "Suppress Items - Total is Null or Zero (Rows and columns)"
    cognos_row = projection.d1_table_artifact_row(
        _table_artifact_row(
            cognos_title,
            None,
            json.dumps(
                {
                    "headers": ["Department", "2024-25"],
                    "rows": [["Health", "10"], ["Education", "20"]],
                    "source_evidence": "kept",
                }
            ),
            page_number=8,
        )
    )
    assert cognos_row["title"] == "Department · 2024-25"
    cognos_raw = json.loads(cognos_row["raw_json"])
    assert cognos_raw["source_evidence"] == "kept"
    assert cognos_raw["dataset_projection_guard"]["original_title"] == cognos_title

    request_title = "2024-02080-HEA"
    request_row = projection.d1_table_artifact_row(
        _table_artifact_row(
            request_title,
            None,
            json.dumps(
                {
                    "headers": ["Column 1", "Column 2"],
                    "rows": [["a", "b"], ["c", "d"]],
                    "source_evidence": "kept",
                }
            ),
            page_number=108,
        )
    )
    assert request_row["title"] == "Data table (p.108)"
    request_raw = json.loads(request_row["raw_json"])
    assert request_raw["source_evidence"] == "kept"
    assert request_raw["dataset_projection_guard"]["original_title"] == request_title


def test_exporter_d1_table_artifact_row_suppresses_totals_on_needs_visual_check() -> None:
    projection = load_projection_module()
    raw = {
        "status": "needs_visual_check",
        "sum_ok": True,
        "totals_verified": True,
        "quality_badge": "reconciled",
        "headers": ["Department", "2024-25"],
        "rows": [["Health", "10"], ["Education", "20"]],
        "source_evidence": "kept",
    }
    row = projection.d1_table_artifact_row(
        _table_artifact_row("Departmental spending", None, json.dumps(raw), page_number=70)
    )
    assert row["title"] == "Departmental spending"
    projected = json.loads(row["raw_json"])
    assert projected["source_evidence"] == "kept"
    assert projected["sum_ok"] is False
    assert projected["totals_verified"] is False
    assert projected["quality_badge"] == "check_pdf"
    guard = projected["dataset_projection_guard"]
    assert guard["original_sum_ok"] is True
    assert guard["original_status"] == "needs_visual_check"
    assert guard["classification"]["table_class"] == "needs_visual_check"
    assert guard["classification"]["totals_verified"] is False


def test_exporter_d1_table_artifact_row_suppresses_totals_on_shifted_placeholders() -> None:
    projection = load_projection_module()
    headers = [
        "Diesel",
        "Gasoline",
        "Heating Oil",
        "Propane",
        "Other",
        "Total",
        "col_8",
        "col_9",
        "col_10",
        "col_11",
    ]
    rows = [
        ["2023", "100", "200", "300", "400", "1000", "1", "2", "3", "4"],
        ["2024", "110", "210", "310", "410", "1050", "1", "2", "3", "4"],
        ["2025", "120", "220", "320", "420", "1080", "1", "2", "3", "4"],
        ["2026", "130", "230", "330", "430", "1120", "1", "2", "3", "4"],
    ]
    raw = {
        "status": "clean",
        "sum_ok": True,
        "headers": headers,
        "rows": rows,
        "source_evidence": "kept",
    }
    row = projection.d1_table_artifact_row(
        _table_artifact_row("Fuel deliveries by year", None, json.dumps(raw), page_number=54)
    )
    projected = json.loads(row["raw_json"])
    assert projected["source_evidence"] == "kept"
    assert projected["sum_ok"] is False
    assert projected["totals_verified"] is False
    assert projected["quality_badge"] == "check_pdf"
    guard = projected["dataset_projection_guard"]
    assert guard["original_sum_ok"] is True
    assert guard["original_status"] == "clean"
    assert "synthetic_placeholder_headers" in guard["classification"]["warnings"]
    assert "shifted_column_headers" in guard["classification"]["warnings"]


def test_exporter_d1_table_artifact_row_preserves_clean_verified_raw() -> None:
    projection = load_projection_module()
    raw = {
        "status": "clean",
        "sum_ok": True,
        "totals_verified": True,
        "quality_badge": "reconciled",
        "headers": ["Department", "2024-25", "2025-26"],
        "rows": [["Health", "100", "110"], ["Education", "200", "210"], ["Transportation", "300", "310"]],
        "source_evidence": "kept",
    }
    row = projection.d1_table_artifact_row(
        _table_artifact_row("Departmental spending", None, json.dumps(raw), page_number=12)
    )
    assert row["title"] == "Departmental spending"
    assert json.loads(row["raw_json"]) == raw


def test_single_column_n_placeholder_blocks_totals_checked() -> None:
    result = dp.classify_dataset_table(
        ["Name", "Column 2", "Total"],
        [["Alpha", "10", "$10"], ["Beta", "20", "$20"]],
        sum_ok=True,
    )
    assert result["status"] == "needs_visual_check"
    assert result["totals_verified"] is False
    assert result["quality_badge"] == "check_pdf"
    assert "synthetic_placeholder_headers" in result["warnings"]

