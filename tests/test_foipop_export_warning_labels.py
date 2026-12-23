"""Generated labels translate retired warning values; record text and database rows keep them."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from test_foipop_text_artifact_export import make_database

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ns-government-watch" / "scripts" / "export_foipop_public_site_projection.py"

RETIRED = ("ocr_not_quote_safe", "ai_assisted_not_quote_safe")
TEXT = 'The memo says "quote safe", quote_safe, ocr_not_quote_safe and ai_assisted_not_quote_safe.'


def export(tmp_path: Path) -> Path:
    database = make_database(tmp_path)
    with sqlite3.connect(database) as connection:
        # A database from before the retirement still holds the old values.
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute("UPDATE foipop_page_texts SET text = ?", (TEXT,))
        for number, warning in enumerate(RETIRED, start=1):
            connection.execute(
                """
                INSERT INTO foipop_page_classifications (
                  classification_id, page_id, asset_id, page_number, classifier_version,
                  page_type, layout_risk, ocr_quality, needs_cleanup, cleanup_unit,
                  public_warning, recommended_next_action, is_current, created_at
                ) VALUES (?, ?, 'asset-1', ?, 'fixture', 'memo', 'low', 'usable_ocr', 0,
                          'none', ?, 'none', 1, '2026-01-01T00:00:00Z')
                """,
                (f"class-{number}", f"foipop-page:asset-1:p{number:04d}", number, warning),
            )
    output = tmp_path / "projection"
    subprocess.run(
        [sys.executable, str(SCRIPT), "--database", str(database), "--output-dir", str(output),
         "--site-base-url", "https://example.gov.test", "--acknowledge-full-export",
         "--min-free-bytes", "0"],
        cwd=ROOT, env={**os.environ, "FOIPOP_ARTIFACTS_ROOT": str(tmp_path / "artifacts")}, check=True, capture_output=True, text=True,
    )
    return output


def jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_retired_warnings_are_translated_in_labels_only(tmp_path: Path) -> None:
    output = export(tmp_path)
    release = next((output / "r2_objects" / "releases").iterdir())
    record = release / "records" / "asset-1"

    for name in ("text.txt", "index.md", "index.html"):
        body = (record / name).read_text(encoding="utf-8")
        page_text = TEXT.replace('"', "&quot;") if name.endswith(".html") else TEXT
        assert body.count(page_text) == 2, name
        labels = body.replace(page_text, "")
        assert "quote_safe" not in labels, name
        assert "extraction_uncertainty" in labels, name

    meta = json.loads((record / "meta.json").read_text(encoding="utf-8"))
    for page in meta["pages"]:
        assert page["text"] == TEXT
        assert page["public_warning"] == "extraction_uncertainty"
        assert "extraction_uncertainty" in page["export_warnings"]
        assert not [w for w in page["export_warnings"] if "quote_safe" in w]

    chunks = jsonl(release / "exports" / "chunk-index.jsonl")
    assert [chunk["public_warning"] for chunk in chunks] == ["extraction_uncertainty"] * 2
    assert all("ocr_not_quote_safe" in chunk["snippet"] for chunk in chunks)

    facets = json.loads((release / "exports" / "facet-counts.json").read_text(encoding="utf-8"))["facets"]
    warning_facets = [f for f in facets if f["facet_name"] == "public_warning"]
    assert [(f["facet_value"], f["result_count"]) for f in warning_facets] == [("extraction_uncertainty", 2)]

    # Database rows keep schema-valid values.
    for name in ("pages", "search_chunks"):
        assert sorted(row["public_warning"] for row in jsonl(output / "d1_jsonl" / f"{name}.jsonl")) == sorted(RETIRED), name
    stored = jsonl(output / "d1_jsonl" / "facet_counts.jsonl")
    assert sorted(f["facet_value"] for f in stored if f["facet_name"] == "public_warning") == sorted(RETIRED)
