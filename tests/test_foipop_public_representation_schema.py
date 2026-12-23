from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest



ROOT = Path(__file__).resolve().parents[1]
V1_SCHEMA = ROOT / "ns-government-watch" / "schema" / "v1_sqlite.sql"
PUBLIC_D1_SCHEMA = ROOT / "ns-government-watch" / "schema" / "public_d1.sql"
SITE_ALIGNMENT_MIGRATION = (
    ROOT
    / "ns-government-watch"
    / "schema"
    / "migrations"
    / "2026-06-15_foipop_site_alignment.sql"
)
PUBLIC_REPRESENTATION_MIGRATION = (
    ROOT
    / "ns-government-watch"
    / "schema"
    / "migrations"
    / "2026-07-03_foipop_public_representations.sql"
)

LOCAL_REPRESENTATION_TABLES = {
    "foipop_region_representations",
    "foipop_table_artifacts",
    "foipop_table_columns",
    "foipop_table_rows",
    "foipop_table_cells",
    "foipop_chart_artifacts",
    "foipop_chart_axes",
    "foipop_chart_series",
    "foipop_chart_datapoints",
    "foipop_diagram_artifacts",
    "foipop_diagram_nodes",
    "foipop_diagram_edges",
    "foipop_visual_evidence_crops",
}

PUBLIC_REPRESENTATION_TABLES = {
    "region_representations",
    "table_artifacts",
    "table_columns",
    "table_rows",
    "table_cells",
    "chart_artifacts",
    "chart_axes",
    "chart_series",
    "chart_datapoints",
    "diagram_artifacts",
    "diagram_nodes",
    "diagram_edges",
    "visual_evidence_crops",
}


def table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }


def connect_with_schema(schema_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    schema = schema_path.read_text(encoding="utf-8")
    connection.executescript(schema)
    return connection


def seed_local_page(connection: sqlite3.Connection) -> None:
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
          page_id, asset_id, page_number, needs_vision_pass, raw_json
        )
        VALUES ('foipop-page:asset-1:p0001', 'asset-1', 1, 1, '{}')
        """
    )
    for region_id, region_type in [
        ("region-table", "table"),
        ("region-chart", "chart"),
        ("region-diagram", "diagram"),
        ("region-visual", "photo"),
    ]:
        connection.execute(
            """
            INSERT INTO foipop_page_regions (
              region_id, page_id, asset_id, page_number, region_type,
              bbox_json, extraction_source, raw_json
            )
            VALUES (?, 'foipop-page:asset-1:p0001', 'asset-1', 1, ?,
                    '{"x":10,"y":20,"w":300,"h":140}',
                    'structured_representation_test', '{}')
            """,
            (region_id, region_type),
        )
    connection.executemany(
        """
        INSERT INTO foipop_public_artifacts (
          object_id, storage_provider, object_key, content_type, created_at
        )
        VALUES (?, 'r2', ?, ?, '2026-07-03T00:00:00Z')
        """,
        [
            ("artifact-avif", "records/asset-1/regions/visual.avif", "image/avif"),
            ("artifact-webp", "records/asset-1/regions/visual.webp", "image/webp"),
            ("artifact-spec", "records/asset-1/regions/table.json", "application/json"),
        ],
    )
    connection.execute(
        """
        INSERT INTO foipop_prompt_versions (
          prompt_version, task_name, schema_name, schema_version, created_at
        )
        VALUES (
          'structured_table_chart_artifact_v0.3', 'structured_representation',
          'foipop_public_representation_schema', '2026-07-03',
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
          'model-run-1', 'structured_representation', 'openai', 'gpt-5-mini',
          'structured_table_chart_artifact_v0.3',
          '2026-07-03T00:00:00Z', 'complete'
        )
        """
    )


def insert_local_representations(connection: sqlite3.Connection) -> None:
    representation_rows = [
        ("rep-table", "region-table", "reproduce_as_html", "html_table_spec"),
        ("rep-chart", "region-chart", "reproduce_as_chart", "chart_spec"),
        (
            "rep-diagram",
            "region-diagram",
            "reproduce_as_diagram",
            "hierarchy_diagram_spec",
        ),
        (
            "rep-visual",
            "region-visual",
            "serve_optimized_image",
            "optimized_image_region",
        ),
    ]
    connection.executemany(
        """
        INSERT INTO foipop_region_representations (
          region_representation_id, region_id, page_id, asset_id, page_number,
          representation_mode, artifact_kind, representation_status, title,
          source_bbox_json, confidence,
          source_model_run_id, source_prompt_version, source_tool_name,
          source_tool_version, artifact_spec_artifact_id, provenance_json,
          raw_json, created_at
        )
        VALUES (
          ?, ?, 'foipop-page:asset-1:p0001', 'asset-1', 1, ?, ?, 'candidate',
          'Representation test', '{"x":10,"y":20,"w":300,"h":140}', 0.88,
          'model-run-1',
          'structured_table_chart_artifact_v0.3', 'img2table', '0.4.0',
          'artifact-spec', '{"source":"test"}', '{}', '2026-07-03T00:00:00Z'
        )
        """,
        representation_rows,
    )

    connection.execute(
        """
        INSERT INTO foipop_table_artifacts (
          table_artifact_id, region_representation_id, region_id, page_id,
          asset_id, page_number, table_kind, title, row_count, column_count,
          source_bbox_json, source_model_run_id,
          source_tool_name, created_at
        )
        VALUES (
          'table-1', 'rep-table', 'region-table', 'foipop-page:asset-1:p0001',
          'asset-1', 1, 'data_table', 'Visible table', 1, 1,
          '{"x":10,"y":20,"w":300,"h":140}',
          'model-run-1', 'camelot', '2026-07-03T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_table_columns (
          table_column_id, table_artifact_id, column_index, header_text,
          data_type
        )
        VALUES ('col-1', 'table-1', 0, 'Amount', 'currency')
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_table_rows (
          table_row_id, table_artifact_id, row_index, row_role, label_text
        )
        VALUES ('row-1', 'table-1', 0, 'body', 'Tolls')
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_table_cells (
          table_cell_id, table_artifact_id, table_row_id, table_column_id,
          row_index, column_index, cell_text, normalized_value, value_type,
          source_bbox_json, source_model_run_id,
          source_tool_name
        )
        VALUES (
          'cell-1', 'table-1', 'row-1', 'col-1', 0, 0, '$42', '42',
          'currency', '{"x":50,"y":80,"w":40,"h":15}',
          'model-run-1', 'vision_worker'
        )
        """
    )

    connection.execute(
        """
        INSERT INTO foipop_chart_artifacts (
          chart_artifact_id, region_representation_id, region_id, page_id,
          asset_id, page_number, chart_type, title, source_bbox_json,
          source_model_run_id, source_tool_name, created_at
        )
        VALUES (
          'chart-1', 'rep-chart', 'region-chart', 'foipop-page:asset-1:p0001',
          'asset-1', 1, 'bar', 'Visible chart',
          '{"x":10,"y":20,"w":300,"h":140}',
          'model-run-1', 'vision_worker', '2026-07-03T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_chart_axes (
          chart_axis_id, chart_artifact_id, axis_role, label, scale_type
        )
        VALUES ('axis-x', 'chart-1', 'x', 'Year', 'categorical')
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_chart_series (
          chart_series_id, chart_artifact_id, series_index, label, chart_type,
          category_axis_id
        )
        VALUES ('series-1', 'chart-1', 0, 'Revenue', 'bar', 'axis-x')
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_chart_datapoints (
          chart_datapoint_id, chart_artifact_id, chart_series_id,
          datapoint_index, category_label, value_text, value_numeric,
          source_bbox_json, source_model_run_id,
          source_tool_name
        )
        VALUES (
          'point-1', 'chart-1', 'series-1', 0, '2025', '$42', 42.0,
          '{"x":80,"y":60,"w":20,"h":80}',
          'model-run-1', 'vision_worker'
        )
        """
    )

    connection.execute(
        """
        INSERT INTO foipop_diagram_artifacts (
          diagram_artifact_id, region_representation_id, region_id, page_id,
          asset_id, page_number, diagram_type, title, source_bbox_json,
          source_model_run_id, source_tool_name, created_at
        )
        VALUES (
          'diagram-1', 'rep-diagram', 'region-diagram',
          'foipop-page:asset-1:p0001', 'asset-1', 1, 'org_chart',
          'Visible org chart', '{"x":10,"y":20,"w":300,"h":140}',
          'model-run-1', 'vision_worker',
          '2026-07-03T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_diagram_nodes (
          diagram_node_id, diagram_artifact_id, node_key, label, role,
          node_status, source_bbox_json, source_model_run_id,
          source_tool_name
        )
        VALUES (
          'node-1', 'diagram-1', 'n1', 'Director', 'Director', 'filled',
          '{"x":20,"y":30,"w":100,"h":30}',
          'model-run-1', 'vision_worker'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_diagram_nodes (
          diagram_node_id, diagram_artifact_id, node_key, label, node_status
        )
        VALUES ('node-2', 'diagram-1', 'n2', 'Manager', 'unknown')
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_diagram_edges (
          diagram_edge_id, diagram_artifact_id, from_node_id, to_node_id,
          from_node_key, to_node_key, relation_type,
          source_model_run_id, source_tool_name
        )
        VALUES (
          'edge-1', 'diagram-1', 'node-1', 'node-2', 'n1', 'n2',
          'reports_to', 'model-run-1', 'vision_worker'
        )
        """
    )

    connection.execute(
        """
        INSERT INTO foipop_visual_evidence_crops (
          visual_evidence_crop_id, region_representation_id, region_id,
          page_id, asset_id, page_number, crop_kind, source_bbox_json,
          crop_applied, width_px, height_px, avif_artifact_id,
          webp_artifact_id, alt_text, source_model_run_id,
          source_tool_name, created_at
        )
        VALUES (
          'crop-1', 'rep-visual', 'region-visual',
          'foipop-page:asset-1:p0001', 'asset-1', 1, 'optimized_region',
          '{"x":10,"y":20,"w":300,"h":140}', 1, 300, 140,
          'artifact-avif', 'artifact-webp', 'Visible photo region',
          'model-run-1',
          'pillow', '2026-07-03T00:00:00Z'
        )
        """
    )


def seed_public_page(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        INSERT INTO documents (
          document_id, source_family, asset_id, title, page_count,
          canonical_route, created_at, updated_at
        )
        VALUES (
          'document-1', 'foipop', 'asset-1', 'Representation Test', 1,
          '/records/asset-1', '2026-07-03T00:00:00Z',
          '2026-07-03T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO pages (
          page_id, document_id, asset_id, page_number, updated_at
        )
        VALUES (
          'page-1', 'document-1', 'asset-1', 1, '2026-07-03T00:00:00Z'
        )
        """
    )
    for region_id, region_type in [
        ("region-table", "table"),
        ("region-chart", "chart"),
        ("region-diagram", "diagram"),
        ("region-visual", "photo"),
    ]:
        connection.execute(
            """
            INSERT INTO page_regions (
              region_id, page_id, region_type, bbox_json, extraction_source,
              raw_json
            )
            VALUES (?, 'page-1', ?, '{"x":10,"y":20,"w":300,"h":140}',
                    'structured_representation_test', '{}')
            """,
            (region_id, region_type),
        )
    connection.executemany(
        """
        INSERT INTO artifact_objects (
          object_id, storage_provider, object_key, content_type, created_at
        )
        VALUES (?, 'r2', ?, ?, '2026-07-03T00:00:00Z')
        """,
        [
            ("object-avif", "records/asset-1/regions/visual.avif", "image/avif"),
            ("object-webp", "records/asset-1/regions/visual.webp", "image/webp"),
            ("object-spec", "records/asset-1/regions/table.json", "application/json"),
        ],
    )
    connection.execute(
        """
        INSERT INTO prompt_versions (
          prompt_version, task_name, schema_version, created_at
        )
        VALUES (
          'structured_table_chart_artifact_v0.3', 'structured_representation',
          '2026-07-03', '2026-07-03T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO model_runs (
          model_run_id, task_name, provider, model, prompt_version, started_at,
          status
        )
        VALUES (
          'model-run-1', 'structured_representation', 'openai', 'gpt-5-mini',
          'structured_table_chart_artifact_v0.3',
          '2026-07-03T00:00:00Z', 'complete'
        )
        """
    )


def insert_public_representations(connection: sqlite3.Connection) -> None:
    representation_rows = [
        ("rep-table", "region-table", "reproduce_as_html", "html_table_spec"),
        ("rep-chart", "region-chart", "reproduce_as_chart", "chart_spec"),
        (
            "rep-diagram",
            "region-diagram",
            "reproduce_as_diagram",
            "hierarchy_diagram_spec",
        ),
        (
            "rep-visual",
            "region-visual",
            "serve_optimized_image",
            "optimized_image_region",
        ),
    ]
    connection.executemany(
        """
        INSERT INTO region_representations (
          region_representation_id, region_id, page_id, document_id, asset_id,
          page_number, representation_mode, artifact_kind,
          representation_status, title, source_bbox_json, confidence,
          source_model_run_id, source_prompt_version,
          source_tool_name, source_tool_version, artifact_spec_object_id,
          provenance_json, raw_json, created_at
        )
        VALUES (
          ?, ?, 'page-1', 'document-1', 'asset-1', 1, ?, ?, 'candidate',
          'Representation test', '{"x":10,"y":20,"w":300,"h":140}', 0.88,
          'model-run-1',
          'structured_table_chart_artifact_v0.3', 'img2table', '0.4.0',
          'object-spec', '{"source":"test"}', '{}', '2026-07-03T00:00:00Z'
        )
        """,
        representation_rows,
    )

    connection.execute(
        """
        INSERT INTO table_artifacts (
          table_artifact_id, region_representation_id, region_id, page_id,
          document_id, asset_id, page_number, table_kind, title, row_count,
          column_count, source_bbox_json, source_model_run_id,
          source_tool_name, created_at
        )
        VALUES (
          'table-1', 'rep-table', 'region-table', 'page-1', 'document-1',
          'asset-1', 1, 'data_table', 'Visible table', 1, 1,
          '{"x":10,"y":20,"w":300,"h":140}',
          'model-run-1', 'camelot', '2026-07-03T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO table_columns (
          table_column_id, table_artifact_id, column_index, header_text,
          data_type
        )
        VALUES ('col-1', 'table-1', 0, 'Amount', 'currency')
        """
    )
    connection.execute(
        """
        INSERT INTO table_rows (
          table_row_id, table_artifact_id, row_index, row_role, label_text
        )
        VALUES ('row-1', 'table-1', 0, 'body', 'Tolls')
        """
    )
    connection.execute(
        """
        INSERT INTO table_cells (
          table_cell_id, table_artifact_id, table_row_id, table_column_id,
          row_index, column_index, cell_text, normalized_value, value_type,
          source_bbox_json, source_model_run_id,
          source_tool_name
        )
        VALUES (
          'cell-1', 'table-1', 'row-1', 'col-1', 0, 0, '$42', '42',
          'currency', '{"x":50,"y":80,"w":40,"h":15}',
          'model-run-1', 'vision_worker'
        )
        """
    )

    connection.execute(
        """
        INSERT INTO chart_artifacts (
          chart_artifact_id, region_representation_id, region_id, page_id,
          document_id, asset_id, page_number, chart_type, title,
          source_bbox_json, source_model_run_id,
          source_tool_name, created_at
        )
        VALUES (
          'chart-1', 'rep-chart', 'region-chart', 'page-1', 'document-1',
          'asset-1', 1, 'bar', 'Visible chart',
          '{"x":10,"y":20,"w":300,"h":140}',
          'model-run-1', 'vision_worker', '2026-07-03T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO chart_axes (
          chart_axis_id, chart_artifact_id, axis_role, label, scale_type
        )
        VALUES ('axis-x', 'chart-1', 'x', 'Year', 'categorical')
        """
    )
    connection.execute(
        """
        INSERT INTO chart_series (
          chart_series_id, chart_artifact_id, series_index, label, chart_type,
          category_axis_id
        )
        VALUES ('series-1', 'chart-1', 0, 'Revenue', 'bar', 'axis-x')
        """
    )
    connection.execute(
        """
        INSERT INTO chart_datapoints (
          chart_datapoint_id, chart_artifact_id, chart_series_id,
          datapoint_index, category_label, value_text, value_numeric,
          source_bbox_json, source_model_run_id,
          source_tool_name
        )
        VALUES (
          'point-1', 'chart-1', 'series-1', 0, '2025', '$42', 42.0,
          '{"x":80,"y":60,"w":20,"h":80}',
          'model-run-1', 'vision_worker'
        )
        """
    )

    connection.execute(
        """
        INSERT INTO diagram_artifacts (
          diagram_artifact_id, region_representation_id, region_id, page_id,
          document_id, asset_id, page_number, diagram_type, title,
          source_bbox_json, source_model_run_id,
          source_tool_name, created_at
        )
        VALUES (
          'diagram-1', 'rep-diagram', 'region-diagram', 'page-1',
          'document-1', 'asset-1', 1, 'org_chart', 'Visible org chart',
          '{"x":10,"y":20,"w":300,"h":140}',
          'model-run-1', 'vision_worker', '2026-07-03T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO diagram_nodes (
          diagram_node_id, diagram_artifact_id, node_key, label, role,
          node_status, source_bbox_json, source_model_run_id,
          source_tool_name
        )
        VALUES (
          'node-1', 'diagram-1', 'n1', 'Director', 'Director', 'filled',
          '{"x":20,"y":30,"w":100,"h":30}',
          'model-run-1', 'vision_worker'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO diagram_nodes (
          diagram_node_id, diagram_artifact_id, node_key, label, node_status
        )
        VALUES ('node-2', 'diagram-1', 'n2', 'Manager', 'unknown')
        """
    )
    connection.execute(
        """
        INSERT INTO diagram_edges (
          diagram_edge_id, diagram_artifact_id, from_node_id, to_node_id,
          from_node_key, to_node_key, relation_type,
          source_model_run_id, source_tool_name
        )
        VALUES (
          'edge-1', 'diagram-1', 'node-1', 'node-2', 'n1', 'n2',
          'reports_to', 'model-run-1', 'vision_worker'
        )
        """
    )

    connection.execute(
        """
        INSERT INTO visual_evidence_crops (
          visual_evidence_crop_id, region_representation_id, region_id,
          page_id, document_id, asset_id, page_number, crop_kind,
          source_bbox_json, crop_applied, width_px, height_px, avif_object_id,
          webp_object_id, alt_text, source_model_run_id,
          source_tool_name, created_at
        )
        VALUES (
          'crop-1', 'rep-visual', 'region-visual', 'page-1', 'document-1',
          'asset-1', 1, 'optimized_region',
          '{"x":10,"y":20,"w":300,"h":140}', 1, 300, 140,
          'object-avif', 'object-webp', 'Visible photo region',
          'model-run-1',
          'pillow', '2026-07-03T00:00:00Z'
        )
        """
    )


def test_v1_schema_has_first_class_public_representation_tables() -> None:
    connection = connect_with_schema(V1_SCHEMA)

    assert LOCAL_REPRESENTATION_TABLES <= table_names(connection)
    assert (
        connection.execute(
            "SELECT value FROM schema_info WHERE key = 'foipop_public_representation_schema'"
        ).fetchone()[0]
        == "2026-07-03"
    )


def test_v1_schema_accepts_structured_representations_and_derivatives() -> None:
    connection = connect_with_schema(V1_SCHEMA)
    seed_local_page(connection)
    insert_local_representations(connection)

    assert (
        connection.execute("SELECT cell_text FROM foipop_table_cells").fetchone()[0]
        == "$42"
    )
    assert (
        connection.execute(
            "SELECT value_numeric FROM foipop_chart_datapoints"
        ).fetchone()[0]
        == 42.0
    )
    assert (
        connection.execute(
            "SELECT relation_type FROM foipop_diagram_edges"
        ).fetchone()[0]
        == "reports_to"
    )
    assert connection.execute(
        """
        SELECT avif_artifact_id, webp_artifact_id
        FROM foipop_visual_evidence_crops
        """
    ).fetchone() == ("artifact-avif", "artifact-webp")


def test_public_d1_schema_has_first_class_public_representation_tables() -> None:
    connection = connect_with_schema(PUBLIC_D1_SCHEMA)

    assert PUBLIC_REPRESENTATION_TABLES <= table_names(connection)
    assert (
        connection.execute(
            "SELECT schema_value FROM site_schema_info WHERE schema_key = 'public_representation_schema'"
        ).fetchone()[0]
        == "2026-07-03"
    )


def test_public_d1_schema_accepts_structured_representations_and_derivatives() -> None:
    connection = connect_with_schema(PUBLIC_D1_SCHEMA)
    seed_public_page(connection)
    insert_public_representations(connection)

    assert connection.execute("SELECT cell_text FROM table_cells").fetchone()[0] == "$42"
    assert (
        connection.execute("SELECT value_numeric FROM chart_datapoints").fetchone()[0]
        == 42.0
    )
    assert (
        connection.execute("SELECT relation_type FROM diagram_edges").fetchone()[0]
        == "reports_to"
    )
    assert connection.execute(
        """
        SELECT avif_object_id, webp_object_id
        FROM visual_evidence_crops
        """
    ).fetchone() == ("object-avif", "object-webp")


def test_public_d1_schema_rejects_invalid_representation_mode() -> None:
    connection = connect_with_schema(PUBLIC_D1_SCHEMA)
    seed_public_page(connection)

    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            """
            INSERT INTO region_representations (
              region_representation_id, region_id, page_id, document_id,
              asset_id, page_number, representation_mode, artifact_kind,
              created_at
            )
            VALUES (
              'rep-bad', 'region-table', 'page-1', 'document-1', 'asset-1',
              1, 'screenshot_everything', 'html_table_spec',
              '2026-07-03T00:00:00Z'
            )
            """
        )


def test_public_representation_migration_loads_after_site_alignment() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE schema_info (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE foipop_packages (
            asset_id TEXT PRIMARY KEY
        );
        CREATE TABLE foipop_pages (
            page_id TEXT PRIMARY KEY,
            asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id),
            page_number INTEGER NOT NULL
        );
        CREATE TABLE foipop_page_regions (
            region_id TEXT PRIMARY KEY,
            page_id TEXT REFERENCES foipop_pages(page_id)
        );
        """
    )
    connection.executescript(SITE_ALIGNMENT_MIGRATION.read_text(encoding="utf-8"))
    connection.executescript(
        PUBLIC_REPRESENTATION_MIGRATION.read_text(encoding="utf-8")
    )
    connection.executescript(
        PUBLIC_REPRESENTATION_MIGRATION.read_text(encoding="utf-8")
    )

    assert LOCAL_REPRESENTATION_TABLES <= table_names(connection)
    assert (
        connection.execute(
            "SELECT value FROM schema_info WHERE key = 'foipop_public_representation_schema'"
        ).fetchone()[0]
        == "2026-07-03"
    )
