from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "ns-government-watch" / "schema" / "v1_sqlite.sql"
SCRIPT = ROOT / "ns-government-watch" / "scripts" / "backfill_foipop_public_representations.py"


def make_database(tmp_path: Path) -> Path:
    database = tmp_path / "watch.sqlite"
    connection = sqlite3.connect(database)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    connection.execute(
        """
        INSERT INTO foipop_packages (
          asset_id, request_number, ocr_status, metadata_json, raw_json
        )
        VALUES ('asset-1', 'REQ-1', 'complete', '{}', '{}')
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_pages (
          page_id, asset_id, page_number, needs_vision_pass,
          page_image_uri, raw_json
        )
        VALUES (
          'foipop-page:asset-1:p0001', 'asset-1', 1, 1,
          ?, '{}'
        )
        """,
        (str(tmp_path / "p0001.png"),),
    )
    connection.execute(
        """
        INSERT INTO foipop_prompt_versions (
          prompt_version, task_name, schema_name, schema_version, created_at
        )
        VALUES (
          'structured_table_chart_artifact_v0.3',
          'foipop_structured_table_chart_extraction',
          'foipop_structured_table_chart_summary_v0',
          'structured_table_chart_artifact_v0.3',
          '2026-07-03T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_model_runs (
          model_run_id, task_name, provider, model, prompt_version, started_at,
          status
        )
        VALUES (
          'model-run-1', 'foipop_structured_table_chart_extraction',
          'openai', 'gpt-5-mini', 'structured_table_chart_artifact_v0.3',
          '2026-07-03T00:00:00Z', 'complete'
        )
        """
    )
    seed_regions(connection)
    connection.commit()
    connection.close()
    return database


def raw_region(
    *,
    strategy: str,
    artifact_spec: dict[str, object],
    summary: str,
    content_kind: str,
) -> str:
    return json.dumps(
        {
            "model_run_id": "model-run-1",
            "output": {
                "artifact_spec": artifact_spec,
                "asset_id": "asset-1",
                "confidence": 0.91,
                "content_kind": content_kind,
                "page_id": "foipop-page:asset-1:p0001",
                "page_number": 1,
                "prompt_version": "structured_table_chart_artifact_v0.3",
                "public_representation_notes": "Backfill test note.",
                "public_representation_strategy": strategy,
                "structured_summary": summary,
                "title_or_subject": artifact_spec.get("title", "Representation"),
            },
            "public_representation": {
                "artifact_spec_available": True,
                "artifact_spec_kind": artifact_spec["kind"],
                "status": "candidate",
                "strategy": strategy,
            },
        },
        sort_keys=True,
    )


def seed_regions(connection: sqlite3.Connection) -> None:
    rows = [
        (
            "region-table",
            "table",
            raw_region(
                strategy="reproduce_as_html",
                content_kind="table",
                summary="The page has a two-row toll table.",
                artifact_spec={
                    "kind": "html_table_spec",
                    "title": "Toll revenue",
                    "columns": ["Year", "Revenue"],
                    "rows": [
                        {"label": "2017", "values": ["2017", "$42"], "uncertain": False},
                        {"label": "2018", "values": ["2018", "redacted"], "uncertain": True},
                    ],
                    "redactions": ["One value is redacted."],
                },
            ),
        ),
        (
            "region-chart",
            "chart",
            raw_region(
                strategy="reproduce_as_chart",
                content_kind="chart",
                summary="The page has a small stacked bar chart.",
                artifact_spec={
                    "kind": "chart_spec",
                    "schema_version": "chart_spec_v0.2",
                    "chart_type": "stacked_bar",
                    "title": "Funding model",
                    "x_axis": {"label": "Model", "categories": ["Before", "After"]},
                    "y_axis": {"label": "Percent", "min": 0, "max": 100},
                    "series": [
                        {"name": "Parent Fees", "values": [75, 20]},
                        {"name": "Public Funding", "values": [25, 80]},
                    ],
                },
            ),
        ),
        (
            "region-diagram",
            "diagram",
            raw_region(
                strategy="reproduce_as_diagram",
                content_kind="hierarchy_diagram",
                summary="The page has a two-node org chart.",
                artifact_spec={
                    "kind": "hierarchy_diagram_spec",
                    "schema_version": "hierarchy_diagram_spec_v0.1",
                    "diagram_type": "org_chart",
                    "title": "Digital Health org chart",
                    "render_hint": "top_down_org_chart",
                    "nodes": [
                        {
                            "id": "n1",
                            "text_lines": ["Director", "Digital Health"],
                            "role": "Director",
                            "status": "filled",
                            "level": 0,
                            "sibling_order": 0,
                            "confidence": 0.99,
                        },
                        {
                            "id": "n2",
                            "text_lines": ["Manager"],
                            "role": "Manager",
                            "status": "unknown",
                            "level": 1,
                            "sibling_order": 0,
                            "confidence": 0.95,
                        },
                    ],
                    "edges": [{"from": "n1", "to": "n2", "relation": "reports_to"}],
                },
            ),
        ),
        (
            "region-visual",
            "photo",
            raw_region(
                strategy="serve_optimized_image",
                content_kind="unknown",
                summary="The page has a visual fallback.",
                artifact_spec={
                    "kind": "optimized_image_region",
                    "reason": "Map geometry should be served as an image.",
                    "suggested_alt_text": "A small map region.",
                },
            ),
        ),
        (
            "region-context",
            "table",
            raw_region(
                strategy="needs_contextual_description",
                content_kind="mixed_table_text",
                summary="The page needs adjacent context.",
                artifact_spec={
                    "kind": "context_needed",
                    "reason": "Continuation page lacks headers.",
                },
            ),
        ),
    ]
    for region_id, region_type, raw_json in rows:
        connection.execute(
            """
            INSERT INTO foipop_page_regions (
              region_id, page_id, asset_id, page_number, region_type,
              bbox_json, text, description, extraction_source, model,
              confidence, review_status, raw_json
            )
            VALUES (
              ?, 'foipop-page:asset-1:p0001', 'asset-1', 1, ?,
              '{"x":10,"y":20,"w":300,"h":140}',
              'Visible source text', 'Visible description',
              'structured_table_chart_artifact_v0.3', 'gpt-5-mini',
                  0.91, 'candidate', ?
            )
            """,
            (region_id, region_type, raw_json),
        )


def run_backfill(database: Path, *extra_args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--database",
            str(database),
            *extra_args,
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )


def load_stdout_json(result: subprocess.CompletedProcess[str]) -> dict[str, object]:
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_backfill_defaults_to_dry_run_and_writes_no_rows(tmp_path: Path) -> None:
    database = make_database(tmp_path)

    summary = load_stdout_json(run_backfill(database))

    assert summary["mode"] == "dry_run"
    assert summary["source_regions_scanned"] == 5
    assert summary["planned_region_representations"] == 5
    assert summary["source_artifact_kind_counts"] == {
        "chart_spec": 1,
        "context_needed": 1,
        "hierarchy_diagram_spec": 1,
        "html_table_spec": 1,
        "optimized_image_region": 1,
    }
    assert summary["planned_strategy_counts"] == {
        "needs_contextual_description": 1,
        "reproduce_as_chart": 1,
        "reproduce_as_diagram": 1,
        "reproduce_as_html": 1,
        "serve_optimized_image": 1,
    }
    assert summary["planned_insert_rows"]["foipop_region_representations"] == 5
    with sqlite3.connect(database) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM foipop_region_representations"
        ).fetchone()[0]
    assert count == 0


def test_backfill_apply_populates_normalized_representation_tables(tmp_path: Path) -> None:
    database = make_database(tmp_path)

    summary = load_stdout_json(run_backfill(database, "--apply"))

    assert summary["mode"] == "apply"
    assert summary["inserted_rows"]["foipop_region_representations"] == 5
    assert summary["inserted_rows"]["foipop_table_artifacts"] == 1
    assert summary["inserted_rows"]["foipop_table_columns"] == 2
    assert summary["inserted_rows"]["foipop_table_rows"] == 2
    assert summary["inserted_rows"]["foipop_table_cells"] == 4
    assert summary["inserted_rows"]["foipop_chart_artifacts"] == 1
    assert summary["inserted_rows"]["foipop_chart_axes"] == 2
    assert summary["inserted_rows"]["foipop_chart_series"] == 2
    assert summary["inserted_rows"]["foipop_chart_datapoints"] == 4
    assert summary["inserted_rows"]["foipop_diagram_artifacts"] == 1
    assert summary["inserted_rows"]["foipop_diagram_nodes"] == 2
    assert summary["inserted_rows"]["foipop_diagram_edges"] == 1
    assert summary["inserted_rows"]["foipop_visual_evidence_crops"] == 1

    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        table_cell = connection.execute(
            """
            SELECT cell_text, value_type
              FROM foipop_table_cells
            WHERE cell_text = 'redacted'
            """
        ).fetchone()
        assert dict(table_cell) == {
            "cell_text": "redacted",
            "value_type": "redacted",
        }
        datapoint = connection.execute(
            """
            SELECT category_label, value_numeric
            FROM foipop_chart_datapoints
            WHERE category_label = 'After' AND value_numeric = 80
            """
        ).fetchone()
        assert dict(datapoint) == {"category_label": "After", "value_numeric": 80.0}
        edge = connection.execute(
            "SELECT relation_type FROM foipop_diagram_edges"
        ).fetchone()[0]
        assert edge == "reports_to"
        crop = connection.execute(
            """
            SELECT crop_kind, crop_applied, alt_text
            FROM foipop_visual_evidence_crops
            """
        ).fetchone()
        assert dict(crop) == {
            "crop_kind": "visual_fallback",
            "crop_applied": 0,
            "alt_text": "A small map region.",
        }
        context_row = connection.execute(
            """
            SELECT representation_mode, artifact_kind, representation_status
            FROM foipop_region_representations
            WHERE region_id = 'region-context'
            """
        ).fetchone()
        assert dict(context_row) == {
            "representation_mode": "needs_contextual_description",
            "artifact_kind": "unknown",
            "representation_status": "needs_context",
        }
        raw = json.loads(
            connection.execute(
                """
                SELECT raw_json
                FROM foipop_region_representations
                WHERE region_id = 'region-table'
                """
            ).fetchone()[0]
        )
        provenance = json.loads(
            connection.execute(
                """
                SELECT provenance_json
                FROM foipop_region_representations
                WHERE region_id = 'region-table'
                """
            ).fetchone()[0]
        )
        assert raw["output"]["artifact_spec"]["kind"] == "html_table_spec"
        assert provenance["source_region_id"] == "region-table"
        assert provenance["source_raw_json"]["public_representation"]["strategy"] == "reproduce_as_html"


def test_backfill_apply_is_idempotent_and_skips_existing_regions(tmp_path: Path) -> None:
    database = make_database(tmp_path)
    first = load_stdout_json(run_backfill(database, "--apply"))
    second = load_stdout_json(run_backfill(database, "--apply"))

    assert first["inserted_rows"]["foipop_region_representations"] == 5
    assert second["planned_region_representations"] == 0
    assert second["skipped"] == {"existing_region_representation": 5}
    with sqlite3.connect(database) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM foipop_region_representations"
        ).fetchone()[0]
    assert count == 5


def test_backfill_refuses_when_expected_representation_tables_are_missing(
    tmp_path: Path,
) -> None:
    database = make_database(tmp_path)
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("DROP TABLE foipop_region_representations")

    result = run_backfill(database)

    assert result.returncode != 0
    assert "missing expected public representation table" in result.stderr
    assert "foipop_region_representations" in result.stderr
