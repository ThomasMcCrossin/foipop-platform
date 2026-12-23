from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ns-government-watch" / "scripts" / "report_foipop_public_projection_freshness.py"


def load_report_module():
    spec = importlib.util.spec_from_file_location("report_foipop_public_projection_freshness", SCRIPT)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def make_database(tmp_path: Path) -> Path:
    database = tmp_path / "watch.sqlite"
    connection = sqlite3.connect(database)
    connection.executescript(
        """
        CREATE TABLE foipop_search_chunks (
            chunk_id TEXT PRIMARY KEY,
            route TEXT,
            updated_at TEXT,
            raw_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE foipop_site_exports (
            site_export_id TEXT PRIMARY KEY,
            export_type TEXT,
            route TEXT,
            generated_at TEXT,
            raw_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE foipop_facet_counts (
            facet_count_id TEXT PRIMARY KEY,
            facet_name TEXT,
            facet_value TEXT,
            route_scope TEXT,
            result_count INTEGER,
            generated_at TEXT,
            raw_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE foipop_page_regions (
            region_id TEXT PRIMARY KEY,
            region_type TEXT,
            raw_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE foipop_public_artifacts (
            object_id TEXT PRIMARY KEY,
            object_key TEXT,
            content_type TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE foipop_packages (
            asset_id TEXT PRIMARY KEY,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            raw_json TEXT NOT NULL DEFAULT '{}',
            source_url TEXT,
            download_url TEXT,
            catalog_permalink TEXT
        );
        """
    )
    connection.executemany(
        "INSERT INTO foipop_search_chunks (chunk_id, route, updated_at, raw_json) VALUES (?, ?, ?, ?)",
        [
            ("chunk-1", "/foipop/asset-1#p0001", "2026-06-01T00:00:00Z", "{}"),
            ("chunk-2", "/records/asset-1#p0002", "2026-06-02T00:00:00Z", "{}"),
            ("chunk-3", "/records/asset-2#p0001", "2026-06-03T00:00:00Z", "{}"),
            ("chunk-4", "/legacy/asset-2#p0001", "2026-06-04T00:00:00Z", "{}"),
        ],
    )
    connection.executemany(
        """
        INSERT INTO foipop_site_exports
            (site_export_id, export_type, route, generated_at, raw_json)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            ("export-1", "record_html", "/records/asset-1", "2026-06-01T00:00:00Z", "{}"),
            ("export-2", "record_json", "/records/asset-1.json", "2026-06-02T00:00:00Z", "{}"),
            ("export-3", "record_html", "/foipop/asset-2", "2026-06-03T00:00:00Z", "{}"),
            ("export-4", "sitemap", None, "2026-06-04T00:00:00Z", "{}"),
        ],
    )
    connection.executemany(
        """
        INSERT INTO foipop_facet_counts
            (facet_count_id, facet_name, facet_value, route_scope, result_count, generated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            ("facet-1", "department", "DPW", "global", 3, "2026-06-04T00:00:00Z"),
            ("facet-2", "topic", "highway-104", "global", 5, "2026-06-04T00:00:00Z"),
        ],
    )
    connection.executemany(
        "INSERT INTO foipop_page_regions (region_id, region_type, raw_json) VALUES (?, ?, ?)",
        [
            (
                "region-1",
                "table",
                json.dumps(
                    {
                        "public_representation": {"strategy": "reproduce_as_html"},
                        "output": {"artifact_spec": {"kind": "html_table_spec"}},
                    }
                ),
            ),
            (
                "region-2",
                "chart",
                json.dumps(
                    {
                        "public_representation": {"strategy": "reproduce_as_chart"},
                        "output": {"artifact_spec": {"kind": "chart_spec"}},
                    }
                ),
            ),
            (
                "region-3",
                "figure",
                json.dumps({"public_representation": {"strategy": "serve_optimized_image"}}),
            ),
            ("region-4", "stamp", "{not-json"),
        ],
    )
    connection.executemany(
        """
        INSERT INTO foipop_public_artifacts
            (object_id, object_key, content_type, metadata_json)
        VALUES (?, ?, ?, ?)
        """,
        [
            ("artifact-1", "records/asset-1/figures/region-1.webp", "image/webp", "{}"),
            ("artifact-2", "records/asset-1/figures/region-1.avif", "image/avif", "{}"),
            (
                "artifact-3",
                "records/asset-1/figures/region-2.webp",
                "application/octet-stream",
                '{"source_run": "FOI-EXEC-191"}',
            ),
            ("artifact-4", "records/asset-1/meta.json", "application/json", "{}"),
        ],
    )
    connection.execute(
        """
        INSERT INTO foipop_packages
            (asset_id, metadata_json, raw_json, source_url, download_url)
        VALUES ('asset-1', '{}', '{}', 'https://example.test/source', 'https://example.test/file.pdf')
        """
    )
    connection.commit()
    connection.close()
    return database


def test_report_summarizes_projection_freshness_counts(tmp_path: Path) -> None:
    report_module = load_report_module()
    database = make_database(tmp_path)

    report = report_module.build_report(
        database,
        check_db_health=True,
        scan_paths=[tmp_path / "foi-exec-197-vision-output.jsonl"],
    )

    assert report["read_only"] is True
    assert report["db_health"]["quick_check"] == ["ok"]
    assert report["route_counts"]["foipop_search_chunks"]["prefix_counts"] == {
        "/records/*": 2,
        "/foipop/*": 1,
        "blank_or_null": 0,
        "other": 1,
    }
    assert report["route_counts"]["foipop_site_exports"]["prefix_counts"] == {
        "/records/*": 2,
        "/foipop/*": 1,
        "blank_or_null": 1,
        "other": 0,
    }
    assert report["site_exports"]["total"] == 4
    assert report["site_exports"]["by_export_type"] == {
        "record_html": 2,
        "record_json": 1,
        "sitemap": 1,
    }
    assert report["facet_counts"]["total"] == 2
    assert report["facet_counts"]["result_count_sum"] == 8
    assert report["canonical_projection_completeness"] == {
        "canonical_table_exists": True,
        "canonical_stable_record_count": 1,
        "projected_document_route_count": 1,
        "counts_match": True,
        "complete": True,
        "missing_asset_ids": [],
        "extra_asset_ids": [],
        "missing_source_metadata_count": 0,
        "catalog_fallback_count": 0,
    }
    assert report["page_regions"]["by_region_type"] == {
        "chart": 1,
        "figure": 1,
        "stamp": 1,
        "table": 1,
    }
    assert report["page_regions"]["raw_json"]["public_representation_strategy_counts"] == {
        "(invalid_json)": 1,
        "reproduce_as_chart": 1,
        "reproduce_as_html": 1,
        "serve_optimized_image": 1,
    }
    assert report["page_regions"]["raw_json"]["output_artifact_spec_kind_counts"] == {
        "(invalid_json)": 1,
        "(missing)": 1,
        "chart_spec": 1,
        "html_table_spec": 1,
    }
    assert report["public_artifacts"]["optimized_image_artifacts"] == {
        "avif": 1,
        "webp": 2,
        "total": 3,
    }
    assert {
        warning["marker"]
        for warning in report["quarantine_warnings"]
    } == {"FOI-EXEC-191", "FOI-EXEC-197"}
    assert "foipop_search_chunks has 1 stale /foipop/* route(s)" in report["freshness_warnings"]
    assert "foipop_site_exports has 1 stale /foipop/* route(s)" in report["freshness_warnings"]


def test_report_identifies_unprojected_metadata_only_record_and_catalog_fallback(tmp_path: Path) -> None:
    report_module = load_report_module()
    database = make_database(tmp_path)
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            INSERT INTO foipop_packages (
                asset_id, metadata_json, raw_json, source_url, download_url, catalog_permalink
            ) VALUES ('metadata-only-2', '{}', '{}', NULL, NULL,
                      'https://catalog.example.test/metadata-only-2')
            """
        )
        connection.commit()

    report = report_module.build_report(database)
    completeness = report["canonical_projection_completeness"]
    assert completeness["canonical_stable_record_count"] == 2
    assert completeness["projected_document_route_count"] == 1
    assert completeness["counts_match"] is False
    assert completeness["complete"] is False
    assert completeness["missing_asset_ids"] == ["metadata-only-2"]
    assert completeness["missing_source_metadata_count"] == 1
    assert completeness["catalog_fallback_count"] == 1
    assert any("canonical/projected record routes are incomplete" in warning for warning in report["freshness_warnings"])


def test_cli_emits_json_and_does_not_modify_database(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    before = database.read_bytes()

    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--database",
            str(database),
            "--check-db-health",
            "--scan-path",
            str(tmp_path / "foi-exec-197-results.jsonl"),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert database.read_bytes() == before
    report = json.loads(result.stdout)
    assert report["database"] == str(database)
    assert report["read_only"] is True
    assert report["search_chunks"]["total"] == 4
    assert report["site_exports"]["total"] == 4
    assert any(warning["marker"] == "FOI-EXEC-197" for warning in report["quarantine_warnings"])
