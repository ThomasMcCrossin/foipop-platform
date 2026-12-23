from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "ns-government-watch" / "schema" / "v1_sqlite.sql"
SCRIPT = ROOT / "ns-government-watch" / "scripts" / "export_foipop_text_artifacts.py"


def make_database(tmp_path: Path) -> Path:
    database = tmp_path / "watch.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    connection.execute(
        """
        INSERT INTO foipop_packages (
          asset_id, request_number, decision_maker, title, description,
          source_type, date_closed, publication_date, catalog_permalink,
          source_url, download_url, ocr_status, page_count,
          mean_ocr_confidence, needs_vision_pass,
          pages_needing_vision, metadata_json, raw_json
        )
        VALUES (
          'asset-1', 'REQ-1', 'TIR', 'REQ-1', 'Toll records',
          'public', '2021-01-01', '2021-02-01', 'https://example.test/catalog',
          'https://example.test/source', 'https://example.test/file.pdf',
          'complete', 2, 64.2, 1, 1, '{}', '{}'
        )
        """
    )
    pages = [
        (
            "foipop-page:asset-1:p0001",
            1,
                "embedded text page",
                "embedded_text",
                18,
            3,
            100.0,
            0,
            0.0,
            0,
            0,
            0,
            0,
            0,
            0,
            "[]",
            None,
        ),
        (
            "foipop-page:asset-1:p0002",
            2,
                "bad ocr",
                "ocr",
                7,
            2,
            37.0,
            2,
            0.75,
            1,
            1,
            1,
            1,
            0,
            1,
            '["low_mean_confidence", "figure_dominant_low_text"]',
            "/tmp/asset-1/p0002.png",
        ),
    ]
    for page in pages:
        connection.execute(
            """
            INSERT INTO foipop_pages (
              page_id, asset_id, page_number, text, text_source,
              char_count, word_count, mean_conf, low_conf_word_count,
              low_conf_fraction, has_images, image_count, has_figure,
              figure_count, render_failed, needs_vision_pass,
              vision_reasons_json, page_image_uri, raw_json
            )
            VALUES (?, 'asset-1', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}')
            """,
            page,
        )
    connection.execute(
        """
        INSERT INTO foipop_page_texts (
          page_text_id, page_id, asset_id, page_number, text_source,
          text, engine, confidence, review_status,
          provenance_json, raw_json
        )
        VALUES (
          'text-1', 'foipop-page:asset-1:p0001', 'asset-1', 1,
          'embedded_text', 'Exact embedded page text.', 'source',
          100.0, 'reviewed_source', '{}', '{}'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_page_texts (
          page_text_id, page_id, asset_id, page_number, text_source,
          text, engine, confidence, review_status,
          provenance_json, raw_json
        )
        VALUES (
          'text-2', 'foipop-page:asset-1:p0002', 'asset-1', 2,
          'ocr', 'Broken OCR text.', 'tesseract',
          37.0, 'candidate', '{}', '{}'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_page_regions (
          region_id, page_id, asset_id, page_number, region_type, bbox_json,
          text, description, extraction_source, model, confidence,
          review_status, raw_json
        )
        VALUES (
          'region-1', 'foipop-page:asset-1:p0002', 'asset-1', 2, 'figure',
          '{"x": 10, "y": 20, "w": 300, "h": 120}',
          NULL, 'Map figure preserved as image clip.', 'source_page_image_probe',
          NULL, 0.7, 'candidate', '{"image_artifact_uri": "/tmp/asset-1/p0002.png"}'
        )
        """
    )
    connection.commit()
    connection.close()
    return database


def run_export(
    database: Path,
    output_root: Path,
    *extra_args: str,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--database",
            str(database),
            "--output-root",
            str(output_root),
            "--asset-id",
            "asset-1",
            "--force",
            *extra_args,
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )


def test_exports_doc_level_text_artifacts_and_manifest(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    output_root = tmp_path / "generated-text"

    result = run_export(database, output_root)

    assert result.returncode == 0, result.stderr
    record_dir = output_root / "records" / "asset-1"
    assert (record_dir / "record.md").exists()
    assert (record_dir / "record.txt").exists()
    assert (record_dir / "pages.jsonl").exists()
    assert not (record_dir / "pages").exists()
    markdown = (record_dir / "record.md").read_text(encoding="utf-8")
    assert "Export warnings" in markdown
    assert "hard_low_mean_confidence" in markdown
    assert "Exact embedded page text." in markdown
    assert "Broken OCR text." in markdown
    manifest_rows = [
        json.loads(line)
        for line in (output_root / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert manifest_rows[0]["asset_id"] == "asset-1"
    assert manifest_rows[0]["exported_page_count"] == 2


def test_pages_jsonl_preserves_page_warnings_and_metadata(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    output_root = tmp_path / "generated-text"

    result = run_export(database, output_root)

    assert result.returncode == 0, result.stderr
    rows = [
        json.loads(line)
        for line in (output_root / "records" / "asset-1" / "pages.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert all("quote" not in key for key in rows[0])
    assert rows[1]["page_id"] == "foipop-page:asset-1:p0002"
    assert rows[1]["needs_vision_pass"] is True
    assert "hard_low_mean_confidence" in rows[1]["export_warnings"]
    assert "hard_figure_dominant" in rows[1]["export_warnings"]
    assert rows[1]["regions"][0]["region_type"] == "figure"
    assert rows[1]["regions"][0]["bbox"] == {"x": 10, "y": 20, "w": 300, "h": 120}
    assert rows[1]["regions"][0]["raw"]["image_artifact_uri"] == "/tmp/asset-1/p0002.png"


def test_export_updates_public_artifacts_and_site_exports(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    output_root = tmp_path / "generated-text"

    result = run_export(database, output_root)

    assert result.returncode == 0, result.stderr
    connection = sqlite3.connect(database)
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM foipop_public_artifacts WHERE object_key LIKE ?",
            (f"{output_root}%",),
        ).fetchone()[0]
        == 3
    )
    assert (
        connection.execute(
            "SELECT COUNT(*) FROM foipop_site_exports WHERE route LIKE '/records/asset-1%'"
        ).fetchone()[0]
        == 3
    )


def test_no_db_update_writes_files_without_db_rows(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    output_root = tmp_path / "generated-text"

    result = run_export(database, output_root, "--no-db-update")

    assert result.returncode == 0, result.stderr
    assert (output_root / "records" / "asset-1" / "record.md").exists()
    connection = sqlite3.connect(database)
    assert connection.execute("SELECT COUNT(*) FROM foipop_public_artifacts").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM foipop_site_exports").fetchone()[0] == 0
