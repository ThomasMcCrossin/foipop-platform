PRAGMA foreign_keys = ON;

INSERT OR REPLACE INTO schema_info (key, value)
VALUES ('foipop_public_representation_schema', '2026-07-03');

CREATE TABLE IF NOT EXISTS foipop_region_representations (
    region_representation_id TEXT PRIMARY KEY,
    region_id TEXT NOT NULL REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    representation_mode TEXT NOT NULL
        CHECK (representation_mode IN ('text_only', 'reproduce_as_html', 'reproduce_as_chart', 'reproduce_as_diagram', 'serve_optimized_image', 'source_only', 'needs_contextual_description')),
    artifact_kind TEXT NOT NULL DEFAULT 'unknown'
        CHECK (artifact_kind IN ('text', 'html_table_spec', 'chart_spec', 'hierarchy_diagram_spec', 'optimized_image_region', 'source_only', 'unknown')),
    representation_status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (representation_status IN ('candidate', 'current', 'published', 'needs_context', 'rejected', 'superseded')),
    title TEXT,
    summary TEXT,
    source_bbox_json TEXT,
    source_text TEXT,
    confidence REAL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    source_prompt_version TEXT REFERENCES foipop_prompt_versions(prompt_version),
    source_tool_name TEXT,
    source_tool_version TEXT,
    artifact_spec_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    html_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    source_image_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS foipop_table_artifacts (
    table_artifact_id TEXT PRIMARY KEY,
    region_representation_id TEXT NOT NULL REFERENCES foipop_region_representations(region_representation_id) ON DELETE CASCADE,
    region_id TEXT NOT NULL REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    table_kind TEXT NOT NULL DEFAULT 'unknown'
        CHECK (table_kind IN ('data_table', 'form_table', 'layout_table', 'redaction_table', 'unknown')),
    title TEXT,
    caption TEXT,
    row_count INTEGER,
    column_count INTEGER,
    header_row_count INTEGER NOT NULL DEFAULT 0,
    source_bbox_json TEXT,
    confidence REAL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    source_prompt_version TEXT REFERENCES foipop_prompt_versions(prompt_version),
    source_tool_name TEXT,
    source_tool_version TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS foipop_table_columns (
    table_column_id TEXT PRIMARY KEY,
    table_artifact_id TEXT NOT NULL REFERENCES foipop_table_artifacts(table_artifact_id) ON DELETE CASCADE,
    column_index INTEGER NOT NULL,
    header_text TEXT,
    normalized_name TEXT,
    data_type TEXT NOT NULL DEFAULT 'unknown'
        CHECK (data_type IN ('text', 'number', 'currency', 'date', 'percent', 'boolean', 'mixed', 'unknown')),
    unit TEXT,
    source_bbox_json TEXT,
    confidence REAL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (table_artifact_id, column_index)
);

CREATE TABLE IF NOT EXISTS foipop_table_rows (
    table_row_id TEXT PRIMARY KEY,
    table_artifact_id TEXT NOT NULL REFERENCES foipop_table_artifacts(table_artifact_id) ON DELETE CASCADE,
    row_index INTEGER NOT NULL,
    row_role TEXT NOT NULL DEFAULT 'body'
        CHECK (row_role IN ('header', 'body', 'footer', 'section', 'note', 'unknown')),
    label_text TEXT,
    source_bbox_json TEXT,
    confidence REAL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (table_artifact_id, row_index)
);

CREATE TABLE IF NOT EXISTS foipop_table_cells (
    table_cell_id TEXT PRIMARY KEY,
    table_artifact_id TEXT NOT NULL REFERENCES foipop_table_artifacts(table_artifact_id) ON DELETE CASCADE,
    table_row_id TEXT REFERENCES foipop_table_rows(table_row_id) ON DELETE CASCADE,
    table_column_id TEXT REFERENCES foipop_table_columns(table_column_id) ON DELETE SET NULL,
    row_index INTEGER NOT NULL,
    column_index INTEGER NOT NULL,
    cell_text TEXT,
    normalized_value TEXT,
    value_type TEXT NOT NULL DEFAULT 'unknown'
        CHECK (value_type IN ('text', 'number', 'currency', 'date', 'percent', 'boolean', 'redacted', 'missing', 'unknown')),
    is_redacted INTEGER NOT NULL DEFAULT 0 CHECK (is_redacted IN (0, 1)),
    is_missing INTEGER NOT NULL DEFAULT 0 CHECK (is_missing IN (0, 1)),
    source_bbox_json TEXT,
    source_text TEXT,
    confidence REAL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    source_tool_name TEXT,
    source_tool_version TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (table_artifact_id, row_index, column_index)
);

CREATE TABLE IF NOT EXISTS foipop_chart_artifacts (
    chart_artifact_id TEXT PRIMARY KEY,
    region_representation_id TEXT NOT NULL REFERENCES foipop_region_representations(region_representation_id) ON DELETE CASCADE,
    region_id TEXT NOT NULL REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    chart_type TEXT NOT NULL DEFAULT 'unknown'
        CHECK (chart_type IN ('bar', 'line', 'pie', 'scatter', 'area', 'stacked_bar', 'table_chart', 'mixed', 'unknown')),
    title TEXT,
    subtitle TEXT,
    source_bbox_json TEXT,
    confidence REAL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    source_prompt_version TEXT REFERENCES foipop_prompt_versions(prompt_version),
    source_tool_name TEXT,
    source_tool_version TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS foipop_chart_axes (
    chart_axis_id TEXT PRIMARY KEY,
    chart_artifact_id TEXT NOT NULL REFERENCES foipop_chart_artifacts(chart_artifact_id) ON DELETE CASCADE,
    axis_role TEXT NOT NULL
        CHECK (axis_role IN ('x', 'y', 'y2', 'category', 'value', 'time', 'legend', 'unknown')),
    label TEXT,
    unit TEXT,
    scale_type TEXT NOT NULL DEFAULT 'unknown'
        CHECK (scale_type IN ('linear', 'log', 'categorical', 'time', 'unknown')),
    min_value TEXT,
    max_value TEXT,
    source_bbox_json TEXT,
    confidence REAL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (chart_artifact_id, axis_role, label)
);

CREATE TABLE IF NOT EXISTS foipop_chart_series (
    chart_series_id TEXT PRIMARY KEY,
    chart_artifact_id TEXT NOT NULL REFERENCES foipop_chart_artifacts(chart_artifact_id) ON DELETE CASCADE,
    series_index INTEGER NOT NULL,
    label TEXT,
    chart_type TEXT NOT NULL DEFAULT 'unknown'
        CHECK (chart_type IN ('bar', 'line', 'pie', 'scatter', 'area', 'stacked_bar', 'table_chart', 'mixed', 'unknown')),
    value_axis_id TEXT REFERENCES foipop_chart_axes(chart_axis_id) ON DELETE SET NULL,
    category_axis_id TEXT REFERENCES foipop_chart_axes(chart_axis_id) ON DELETE SET NULL,
    color TEXT,
    unit TEXT,
    source_bbox_json TEXT,
    confidence REAL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (chart_artifact_id, series_index)
);

CREATE TABLE IF NOT EXISTS foipop_chart_datapoints (
    chart_datapoint_id TEXT PRIMARY KEY,
    chart_artifact_id TEXT NOT NULL REFERENCES foipop_chart_artifacts(chart_artifact_id) ON DELETE CASCADE,
    chart_series_id TEXT REFERENCES foipop_chart_series(chart_series_id) ON DELETE CASCADE,
    datapoint_index INTEGER NOT NULL,
    category_label TEXT,
    x_value TEXT,
    y_value TEXT,
    value_text TEXT,
    value_numeric REAL,
    is_estimated INTEGER NOT NULL DEFAULT 0 CHECK (is_estimated IN (0, 1)),
    is_redacted INTEGER NOT NULL DEFAULT 0 CHECK (is_redacted IN (0, 1)),
    source_bbox_json TEXT,
    source_text TEXT,
    confidence REAL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    source_tool_name TEXT,
    source_tool_version TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (chart_artifact_id, chart_series_id, datapoint_index)
);

CREATE TABLE IF NOT EXISTS foipop_diagram_artifacts (
    diagram_artifact_id TEXT PRIMARY KEY,
    region_representation_id TEXT NOT NULL REFERENCES foipop_region_representations(region_representation_id) ON DELETE CASCADE,
    region_id TEXT NOT NULL REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    diagram_type TEXT NOT NULL DEFAULT 'unknown'
        CHECK (diagram_type IN ('hierarchy', 'org_chart', 'flowchart', 'network', 'process', 'timeline', 'mixed', 'unknown')),
    title TEXT,
    render_hint TEXT,
    source_bbox_json TEXT,
    confidence REAL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    source_prompt_version TEXT REFERENCES foipop_prompt_versions(prompt_version),
    source_tool_name TEXT,
    source_tool_version TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS foipop_diagram_nodes (
    diagram_node_id TEXT PRIMARY KEY,
    diagram_artifact_id TEXT NOT NULL REFERENCES foipop_diagram_artifacts(diagram_artifact_id) ON DELETE CASCADE,
    node_key TEXT NOT NULL,
    label TEXT,
    role TEXT,
    unit TEXT,
    person_name TEXT,
    node_status TEXT NOT NULL DEFAULT 'unknown'
        CHECK (node_status IN ('filled', 'vacant', 'redacted', 'unknown', 'not_applicable')),
    level INTEGER,
    sort_order INTEGER,
    source_bbox_json TEXT,
    source_text TEXT,
    confidence REAL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    source_tool_name TEXT,
    source_tool_version TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (diagram_artifact_id, node_key)
);

CREATE TABLE IF NOT EXISTS foipop_diagram_edges (
    diagram_edge_id TEXT PRIMARY KEY,
    diagram_artifact_id TEXT NOT NULL REFERENCES foipop_diagram_artifacts(diagram_artifact_id) ON DELETE CASCADE,
    from_node_id TEXT REFERENCES foipop_diagram_nodes(diagram_node_id) ON DELETE CASCADE,
    to_node_id TEXT REFERENCES foipop_diagram_nodes(diagram_node_id) ON DELETE CASCADE,
    from_node_key TEXT,
    to_node_key TEXT,
    relation_type TEXT NOT NULL DEFAULT 'unknown'
        CHECK (relation_type IN ('reports_to', 'contains', 'flows_to', 'connects_to', 'references', 'unknown')),
    label TEXT,
    source_bbox_json TEXT,
    confidence REAL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    source_tool_name TEXT,
    source_tool_version TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_visual_evidence_crops (
    visual_evidence_crop_id TEXT PRIMARY KEY,
    region_representation_id TEXT REFERENCES foipop_region_representations(region_representation_id) ON DELETE CASCADE,
    region_id TEXT REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    crop_kind TEXT NOT NULL DEFAULT 'source_region'
        CHECK (crop_kind IN ('source_region', 'optimized_region', 'visual_fallback', 'thumbnail', 'debug', 'unknown')),
    source_bbox_json TEXT,
    crop_applied INTEGER NOT NULL DEFAULT 0 CHECK (crop_applied IN (0, 1)),
    width_px INTEGER,
    height_px INTEGER,
    source_image_uri TEXT,
    source_image_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    crop_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    avif_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    webp_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    png_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    alt_text TEXT CHECK (alt_text IS NULL OR length(alt_text) <= 320),
    description TEXT,
    confidence REAL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    source_prompt_version TEXT REFERENCES foipop_prompt_versions(prompt_version),
    source_tool_name TEXT,
    source_tool_version TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_foipop_region_representations_page ON foipop_region_representations(page_id, representation_mode, representation_status);
CREATE INDEX IF NOT EXISTS idx_foipop_region_representations_region ON foipop_region_representations(region_id, artifact_kind);
CREATE INDEX IF NOT EXISTS idx_foipop_table_artifacts_region ON foipop_table_artifacts(region_id, table_kind);
CREATE INDEX IF NOT EXISTS idx_foipop_table_columns_table ON foipop_table_columns(table_artifact_id, column_index);
CREATE INDEX IF NOT EXISTS idx_foipop_table_rows_table ON foipop_table_rows(table_artifact_id, row_index);
CREATE INDEX IF NOT EXISTS idx_foipop_table_cells_table ON foipop_table_cells(table_artifact_id, row_index, column_index);
CREATE INDEX IF NOT EXISTS idx_foipop_chart_artifacts_region ON foipop_chart_artifacts(region_id, chart_type);
CREATE INDEX IF NOT EXISTS idx_foipop_chart_axes_chart ON foipop_chart_axes(chart_artifact_id, axis_role);
CREATE INDEX IF NOT EXISTS idx_foipop_chart_series_chart ON foipop_chart_series(chart_artifact_id, series_index);
CREATE INDEX IF NOT EXISTS idx_foipop_chart_datapoints_series ON foipop_chart_datapoints(chart_series_id, datapoint_index);
CREATE INDEX IF NOT EXISTS idx_foipop_diagram_artifacts_region ON foipop_diagram_artifacts(region_id, diagram_type);
CREATE INDEX IF NOT EXISTS idx_foipop_diagram_nodes_diagram ON foipop_diagram_nodes(diagram_artifact_id, node_key);
CREATE INDEX IF NOT EXISTS idx_foipop_diagram_edges_diagram ON foipop_diagram_edges(diagram_artifact_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_foipop_visual_evidence_crops_page ON foipop_visual_evidence_crops(page_id, crop_kind);
CREATE INDEX IF NOT EXISTS idx_foipop_visual_evidence_crops_region ON foipop_visual_evidence_crops(region_id, crop_kind);
