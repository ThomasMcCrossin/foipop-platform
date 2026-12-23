PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_info (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

INSERT OR IGNORE INTO schema_info (key, value)
VALUES
    ('schema_name', 'ns-government-watch-v1'),
    ('created_at', '2026-06-12');

INSERT OR REPLACE INTO schema_info (key, value)
VALUES ('foipop_site_alignment_schema', '2026-06-15');

INSERT OR REPLACE INTO schema_info (key, value)
VALUES ('foipop_public_representation_schema', '2026-07-03');

CREATE TABLE IF NOT EXISTS source_authorities (
    authority_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    jurisdiction TEXT NOT NULL,
    base_url TEXT NOT NULL,
    reliability_class TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS source_endpoints (
    endpoint_id TEXT PRIMARY KEY,
    authority_id TEXT NOT NULL REFERENCES source_authorities(authority_id),
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    source_family TEXT NOT NULL,
    endpoint_type TEXT NOT NULL,
    acquisition_method TEXT NOT NULL,
    tool TEXT NOT NULL,
    parser_target TEXT NOT NULL,
    scraper_required INTEGER NOT NULL CHECK (scraper_required IN (0, 1)),
    priority INTEGER NOT NULL,
    phase INTEGER NOT NULL,
    cadence TEXT NOT NULL,
    primary_keys_json TEXT NOT NULL,
    emits_json TEXT NOT NULL,
    artifacts_json TEXT NOT NULL,
    access_notes TEXT NOT NULL DEFAULT '',
    robots_notes TEXT NOT NULL DEFAULT '',
    raw_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingest_runs (
    ingest_run_id TEXT PRIMARY KEY,
    endpoint_id TEXT REFERENCES source_endpoints(endpoint_id),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    host TEXT,
    tool_name TEXT NOT NULL,
    tool_version TEXT,
    code_version TEXT,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'partial')),
    artifact_count INTEGER NOT NULL DEFAULT 0,
    error_summary TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS scraper_bundles (
    bundle_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL UNIQUE,
    site_name TEXT NOT NULL,
    contract_version TEXT NOT NULL,
    phase INTEGER,
    endpoint_id TEXT REFERENCES source_endpoints(endpoint_id),
    job_id TEXT,
    generated_at TEXT NOT NULL,
    completed_at TEXT,
    duration_s REAL,
    source_registry_hash TEXT,
    source_registry_path TEXT,
    record_count INTEGER NOT NULL DEFAULT 0,
    document_count INTEGER NOT NULL DEFAULT 0,
    artifact_count INTEGER NOT NULL DEFAULT 0,
    source_span_count INTEGER NOT NULL DEFAULT 0,
    followup_job_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    records_ndjson TEXT,
    documents_ndjson TEXT,
    raw_artifacts_ndjson TEXT,
    source_spans_ndjson TEXT,
    followup_jobs_ndjson TEXT,
    failures_ndjson TEXT,
    policy_json TEXT NOT NULL DEFAULT '{}',
    counts_by_record_type_json TEXT NOT NULL DEFAULT '{}',
    manifest_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scraper_records (
    scraper_record_id TEXT PRIMARY KEY,
    source_row_index INTEGER NOT NULL,
    record_id TEXT NOT NULL,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    record_type TEXT NOT NULL,
    source_family TEXT,
    source_key TEXT,
    source_url TEXT,
    canonical_url TEXT,
    artifact_id TEXT,
    document_id TEXT,
    document_version_id TEXT,
    observed_at TEXT,
    quality_flags_json TEXT NOT NULL DEFAULT '[]',
    source_span_ids_json TEXT NOT NULL DEFAULT '[]',
    payload_json TEXT NOT NULL,
    normalized_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (normalized_status IN ('pending', 'normalized', 'ignored', 'error')),
    normalized_at TEXT,
    error_summary TEXT,
    raw_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scraper_documents (
    scraper_document_id TEXT PRIMARY KEY,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    document_id TEXT NOT NULL,
    document_version_id TEXT,
    artifact_id TEXT,
    authority_id TEXT REFERENCES source_authorities(authority_id),
    endpoint_id TEXT REFERENCES source_endpoints(endpoint_id),
    source_family TEXT,
    source_key TEXT,
    document_type TEXT NOT NULL,
    title TEXT NOT NULL,
    source_url TEXT,
    canonical_url TEXT,
    observed_at TEXT,
    content_sha256 TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL,
    UNIQUE (bundle_id, document_id, document_version_id)
);

CREATE TABLE IF NOT EXISTS scraper_source_spans (
    scraper_source_span_id TEXT PRIMARY KEY,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    source_row_index INTEGER NOT NULL,
    span_id TEXT NOT NULL,
    record_id TEXT,
    artifact_id TEXT,
    document_id TEXT,
    selector_type TEXT,
    selector TEXT,
    table_index INTEGER,
    row_index INTEGER,
    link_text TEXT,
    text_snippet TEXT,
    snippet_hash TEXT,
    raw_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scraper_followup_jobs (
    followup_job_id TEXT PRIMARY KEY,
    source_job_id TEXT NOT NULL,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT,
    phase INTEGER,
    priority INTEGER,
    reason TEXT,
    source_record_id TEXT,
    url TEXT,
    dedupe_key TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'claimed', 'succeeded', 'failed', 'cancelled', 'superseded')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    UNIQUE (bundle_id, source_job_id)
);

CREATE TABLE IF NOT EXISTS scraper_failures (
    failure_id TEXT PRIMARY KEY,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT,
    url TEXT,
    failure_type TEXT NOT NULL,
    retryable INTEGER NOT NULL DEFAULT 0 CHECK (retryable IN (0, 1)),
    status_code INTEGER,
    message TEXT,
    occurred_at TEXT,
    raw_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_artifacts (
    artifact_id TEXT PRIMARY KEY,
    ingest_run_id TEXT REFERENCES ingest_runs(ingest_run_id),
    endpoint_id TEXT REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT NOT NULL,
    canonical_url TEXT,
    artifact_type TEXT NOT NULL,
    media_type TEXT,
    fetched_at TEXT NOT NULL,
    published_at TEXT,
    http_status INTEGER,
    etag TEXT,
    last_modified TEXT,
    sha256 TEXT NOT NULL UNIQUE,
    byte_size INTEGER,
    storage_uri TEXT NOT NULL,
    text_storage_uri TEXT,
    parser_status TEXT NOT NULL DEFAULT 'unparsed',
    raw_metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS scraper_raw_artifacts (
    scraper_raw_artifact_id TEXT PRIMARY KEY,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    source_row_index INTEGER NOT NULL,
    artifact_id TEXT NOT NULL,
    endpoint_id TEXT REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT NOT NULL,
    canonical_url TEXT,
    artifact_type TEXT NOT NULL,
    media_type TEXT,
    fetched_at TEXT NOT NULL,
    http_status INTEGER,
    sha256 TEXT NOT NULL,
    byte_size INTEGER,
    storage_uri TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    UNIQUE (bundle_id, source_row_index)
);

CREATE TABLE IF NOT EXISTS documents (
    document_id TEXT PRIMARY KEY,
    authority_id TEXT NOT NULL REFERENCES source_authorities(authority_id),
    endpoint_id TEXT REFERENCES source_endpoints(endpoint_id),
    document_type TEXT NOT NULL,
    jurisdiction TEXT NOT NULL DEFAULT 'Nova Scotia',
    title TEXT NOT NULL,
    canonical_url TEXT,
    external_key TEXT,
    publication_date TEXT,
    source_date TEXT,
    reliability_class TEXT NOT NULL,
    current_version_id TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (authority_id, document_type, external_key)
);

CREATE TABLE IF NOT EXISTS document_versions (
    document_version_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    artifact_id TEXT REFERENCES raw_artifacts(artifact_id),
    version_label TEXT,
    seen_first_at TEXT NOT NULL,
    seen_last_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    extracted_text_hash TEXT,
    is_current INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0, 1)),
    structured_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS source_spans (
    span_id TEXT PRIMARY KEY,
    document_version_id TEXT REFERENCES document_versions(document_version_id) ON DELETE CASCADE,
    artifact_id TEXT REFERENCES raw_artifacts(artifact_id),
    selector_type TEXT NOT NULL,
    page_number INTEGER,
    paragraph_index INTEGER,
    table_index INTEGER,
    row_index INTEGER,
    line_start INTEGER,
    line_end INTEGER,
    char_start INTEGER,
    char_end INTEGER,
    start_sec REAL,
    end_sec REAL,
    snippet TEXT,
    snippet_hash TEXT,
    confidence REAL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_packages (
    asset_id TEXT PRIMARY KEY,
    request_number TEXT,
    decision_maker TEXT,
    source_type TEXT,
    domain_category TEXT,
    title TEXT,
    description TEXT,
    inventory_summary TEXT,
    date_complete_received TEXT,
    date_closed TEXT,
    publication_date TEXT,
    catalog_permalink TEXT,
    source_url TEXT,
    download_url TEXT,
    local_pdf_uri TEXT,
    pdf_sha256 TEXT,
    pdf_byte_size INTEGER,
    download_status TEXT,
    ocr_status TEXT NOT NULL DEFAULT 'pending',
    ocr_engine TEXT,
    ocr_at TEXT,
    page_count INTEGER,
    mean_ocr_confidence REAL,
    has_figures INTEGER CHECK (has_figures IN (0, 1)),
    needs_vision_pass INTEGER CHECK (needs_vision_pass IN (0, 1)),
    pages_needing_vision INTEGER,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_pages (
    page_id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    text TEXT,
    text_source TEXT,
    char_count INTEGER,
    word_count INTEGER,
    mean_conf REAL,
    low_conf_word_count INTEGER,
    low_conf_fraction REAL,
    has_images INTEGER CHECK (has_images IN (0, 1)),
    image_count INTEGER,
    has_figure INTEGER CHECK (has_figure IN (0, 1)),
    figure_count INTEGER,
    render_failed INTEGER NOT NULL DEFAULT 0 CHECK (render_failed IN (0, 1)),
    needs_vision_pass INTEGER NOT NULL DEFAULT 0 CHECK (needs_vision_pass IN (0, 1)),
    vision_reasons_json TEXT NOT NULL DEFAULT '[]',
    page_image_uri TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (asset_id, page_number)
);

CREATE TABLE IF NOT EXISTS foipop_page_texts (
    page_text_id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    text_source TEXT NOT NULL,
    text TEXT NOT NULL,
    engine TEXT,
    model TEXT,
    confidence REAL,
    review_status TEXT NOT NULL DEFAULT 'candidate',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (page_id, text_source)
);

CREATE TABLE IF NOT EXISTS foipop_page_regions (
    region_id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    region_type TEXT NOT NULL,
    bbox_json TEXT,
    text TEXT,
    description TEXT,
    extraction_source TEXT NOT NULL,
    model TEXT,
    confidence REAL,
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_vision_results (
    vision_result_id TEXT PRIMARY KEY,
    page_id TEXT REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    region_id TEXT REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    provider TEXT,
    model TEXT NOT NULL,
    prompt_version TEXT,
    input_image_uri TEXT,
    input_image_sha256 TEXT,
    extracted_text TEXT,
    description TEXT,
    labels_json TEXT NOT NULL DEFAULT '[]',
    confidence_json TEXT NOT NULL DEFAULT '{}',
    review_status TEXT NOT NULL DEFAULT 'candidate',
    created_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_public_artifacts (
    object_id TEXT PRIMARY KEY,
    storage_provider TEXT NOT NULL CHECK (storage_provider IN ('r2', 'official_url', 'local_cache', 'external')),
    object_key TEXT NOT NULL,
    content_type TEXT,
    byte_size INTEGER,
    sha256 TEXT,
    etag TEXT,
    source_url TEXT,
    created_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (storage_provider, object_key)
);

CREATE TABLE IF NOT EXISTS foipop_prompt_versions (
    prompt_version TEXT PRIMARY KEY,
    task_name TEXT NOT NULL,
    prompt_path TEXT,
    prompt_sha256 TEXT,
    schema_name TEXT NOT NULL,
    schema_version TEXT,
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'active', 'deprecated')),
    notes TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS foipop_model_runs (
    model_run_id TEXT PRIMARY KEY,
    task_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    effort_label TEXT,
    prompt_version TEXT REFERENCES foipop_prompt_versions(prompt_version),
    input_manifest_uri TEXT,
    input_manifest_sha256 TEXT,
    output_manifest_uri TEXT,
    output_manifest_sha256 TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    status TEXT NOT NULL
        CHECK (status IN ('planned', 'running', 'complete', 'failed', 'superseded')),
    metrics_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_page_quality_features (
    feature_id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    feature_version TEXT NOT NULL,
    unknown_word_fraction REAL,
    weird_char_fraction REAL,
    short_token_fraction REAL,
    punctuation_fraction REAL,
    numeric_fraction REAL,
    repeated_token_score REAL,
    line_length_anomaly_score REAL,
    image_coverage_fraction REAL,
    table_line_score REAL,
    form_field_score REAL,
    redaction_score REAL,
    rotation_guess TEXT,
    computed_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (page_id, feature_version)
);

CREATE TABLE IF NOT EXISTS foipop_page_classifications (
    classification_id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    prompt_version TEXT REFERENCES foipop_prompt_versions(prompt_version),
    classifier_version TEXT NOT NULL,
    page_type TEXT NOT NULL
        CHECK (page_type IN ('letter', 'email', 'memo', 'form', 'table', 'map', 'photograph', 'slide', 'spreadsheet', 'report_page', 'cover_page', 'blank', 'withheld', 'divider', 'unknown')),
    layout_risk TEXT NOT NULL
        CHECK (layout_risk IN ('none', 'low', 'medium', 'high', 'unknown')),
    ocr_quality TEXT NOT NULL
        CHECK (ocr_quality IN ('embedded_exact', 'good_ocr', 'usable_ocr', 'weak_ocr', 'unusable_ocr', 'unknown')),
    needs_cleanup INTEGER NOT NULL CHECK (needs_cleanup IN (0, 1)),
    cleanup_unit TEXT NOT NULL
        CHECK (cleanup_unit IN ('none', 'page', 'region', 'table', 'figure', 'document_context')),
    public_warning TEXT NOT NULL
        CHECK (public_warning IN ('none', 'visual_check_needed', 'layout_may_be_lost')),
    confidence REAL,
    reasons_json TEXT NOT NULL DEFAULT '[]',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    uncertainty TEXT,
    recommended_next_action TEXT NOT NULL
        CHECK (recommended_next_action IN ('none', 'deterministic_index_only', 'vision_triage', 'full_cleanup', 'focused_vision')),
    is_current INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0, 1)),
    review_status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
    created_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_image_descriptions (
    image_description_id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    region_id TEXT REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    image_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    prompt_version TEXT REFERENCES foipop_prompt_versions(prompt_version),
    image_scope TEXT NOT NULL
        CHECK (image_scope IN ('page', 'figure', 'map', 'photo', 'chart', 'table', 'form', 'stamp', 'signature', 'redaction', 'unknown')),
    figure_type TEXT NOT NULL
        CHECK (figure_type IN ('map', 'chart', 'table', 'photo', 'diagram', 'form', 'email_screenshot', 'slide', 'stamp', 'signature', 'redaction_page', 'blank_or_withheld', 'mixed', 'unknown')),
    image_usefulness TEXT NOT NULL
        CHECK (image_usefulness IN ('none', 'low', 'medium', 'high')),
    alt_text TEXT NOT NULL CHECK (length(alt_text) <= 320),
    long_description TEXT,
    visible_text_summary TEXT,
    organizing_tags_json TEXT NOT NULL DEFAULT '[]',
    privacy_or_redaction_notes TEXT,
    needs_focused_vision INTEGER NOT NULL DEFAULT 0 CHECK (needs_focused_vision IN (0, 1)),
    recommended_next_action TEXT NOT NULL
        CHECK (recommended_next_action IN ('none', 'index_description', 'extract_table_or_chart', 'focused_vision', 'exclude_as_blank')),
    visual_signals_json TEXT NOT NULL DEFAULT '[]',
    confidence REAL,
    is_current INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0, 1)),
    review_status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
    created_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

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

CREATE TABLE IF NOT EXISTS foipop_cleanup_queue (
    cleanup_queue_id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    cleanup_unit TEXT NOT NULL
        CHECK (cleanup_unit IN ('page', 'region', 'table', 'figure', 'document_context')),
    reasons_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'in_progress', 'complete', 'reviewed', 'failed', 'skipped')),
    assigned_worker TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    output_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    locked_at TEXT,
    completed_at TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (page_id, cleanup_unit, status)
);

CREATE TABLE IF NOT EXISTS foipop_search_chunks (
    chunk_id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_id TEXT REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    page_text_id TEXT REFERENCES foipop_page_texts(page_text_id) ON DELETE SET NULL,
    chunk_index INTEGER NOT NULL,
    route TEXT NOT NULL UNIQUE,
    title TEXT,
    snippet TEXT,
    snippet_sha256 TEXT,
    chunk_artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    text_source TEXT NOT NULL,
    confidence_bucket TEXT NOT NULL
        CHECK (confidence_bucket IN ('exact', 'high', 'medium', 'low', 'unusable', 'unknown')),
    page_type TEXT NOT NULL DEFAULT 'unknown'
        CHECK (page_type IN ('letter', 'email', 'memo', 'form', 'table', 'map', 'photograph', 'slide', 'spreadsheet', 'report_page', 'cover_page', 'blank', 'withheld', 'divider', 'unknown')),
    has_figure INTEGER NOT NULL DEFAULT 0 CHECK (has_figure IN (0, 1)),
    needs_vision_pass INTEGER NOT NULL DEFAULT 0 CHECK (needs_vision_pass IN (0, 1)),
    public_warning TEXT NOT NULL DEFAULT 'none'
        CHECK (public_warning IN ('none', 'visual_check_needed', 'layout_may_be_lost')),
    topic_tags_json TEXT NOT NULL DEFAULT '[]',
    entity_tags_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (asset_id, chunk_index)
);

CREATE TABLE IF NOT EXISTS foipop_topics (
    topic_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    description TEXT,
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'reviewed', 'hidden', 'deprecated')),
    created_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_topic_links (
    topic_link_id TEXT PRIMARY KEY,
    topic_id TEXT NOT NULL REFERENCES foipop_topics(topic_id) ON DELETE CASCADE,
    target_type TEXT NOT NULL CHECK (target_type IN ('document', 'page', 'chunk', 'collection')),
    target_id TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('manual', 'classifier', 'keyword', 'import')),
    confidence REAL,
    review_status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
    created_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (topic_id, target_type, target_id, source)
);

CREATE TABLE IF NOT EXISTS foipop_entities (
    entity_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL
        CHECK (entity_type IN ('person', 'organization', 'place', 'law', 'program', 'project', 'other')),
    canonical_name TEXT NOT NULL,
    slug TEXT UNIQUE,
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'reviewed', 'merged', 'hidden', 'deprecated')),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_entity_mentions (
    entity_mention_id TEXT PRIMARY KEY,
    entity_id TEXT REFERENCES foipop_entities(entity_id) ON DELETE CASCADE,
    target_type TEXT NOT NULL CHECK (target_type IN ('document', 'page', 'chunk', 'region', 'image_description')),
    target_id TEXT NOT NULL,
    mention_text TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('manual', 'classifier', 'ocr', 'vision', 'import')),
    confidence REAL,
    review_status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
    created_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_document_links (
    document_link_id TEXT PRIMARY KEY,
    from_asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    to_asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    relation_type TEXT NOT NULL
        CHECK (relation_type IN ('same_request', 'same_topic', 'same_department', 'same_entity', 'mentions', 'cites', 'duplicate', 'supersedes', 'related')),
    source TEXT NOT NULL CHECK (source IN ('manual', 'classifier', 'import', 'keyword')),
    confidence REAL,
    review_status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
    created_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (from_asset_id, to_asset_id, relation_type, source)
);

CREATE TABLE IF NOT EXISTS foipop_collections (
    collection_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    description TEXT,
    public_status TEXT NOT NULL DEFAULT 'draft'
        CHECK (public_status IN ('draft', 'published', 'hidden', 'superseded')),
    route TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_collection_items (
    collection_item_id TEXT PRIMARY KEY,
    collection_id TEXT NOT NULL REFERENCES foipop_collections(collection_id) ON DELETE CASCADE,
    target_type TEXT NOT NULL CHECK (target_type IN ('document', 'page', 'chunk', 'topic', 'entity')),
    target_id TEXT NOT NULL,
    sort_key TEXT,
    annotation TEXT,
    source TEXT NOT NULL CHECK (source IN ('manual', 'classifier', 'import')),
    review_status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
    created_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (collection_id, target_type, target_id)
);

CREATE TABLE IF NOT EXISTS foipop_site_exports (
    site_export_id TEXT PRIMARY KEY,
    export_type TEXT NOT NULL
        CHECK (export_type IN ('sitemap', 'llms_txt', 'robots_txt', 'record_html', 'record_md', 'record_txt', 'record_json', 'chunk_index', 'facet_snapshot')),
    route TEXT,
    artifact_id TEXT REFERENCES foipop_public_artifacts(object_id),
    generated_at TEXT NOT NULL,
    source_model_run_id TEXT REFERENCES foipop_model_runs(model_run_id),
    sha256 TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_facet_counts (
    facet_count_id TEXT PRIMARY KEY,
    facet_name TEXT NOT NULL,
    facet_value TEXT NOT NULL,
    route_scope TEXT NOT NULL DEFAULT 'global',
    result_count INTEGER NOT NULL,
    generated_at TEXT NOT NULL,
    source_site_export_id TEXT REFERENCES foipop_site_exports(site_export_id),
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (facet_name, facet_value, route_scope, generated_at)
);

CREATE TABLE IF NOT EXISTS operator_policy_pages (
    operator_policy_page_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    page_path TEXT NOT NULL,
    title TEXT,
    source_url TEXT,
    canonical_url TEXT,
    observed_at TEXT,
    artifact_id TEXT,
    document_id TEXT,
    is_app_shell INTEGER NOT NULL DEFAULT 0 CHECK (is_app_shell IN (0, 1)),
    visible_text TEXT,
    fare_rule_count INTEGER,
    public_notice_count INTEGER,
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS operator_fare_rules (
    operator_fare_rule_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT,
    observed_at TEXT,
    artifact_id TEXT,
    document_id TEXT,
    page_path TEXT,
    api_path TEXT,
    vehicle_label TEXT,
    vehicle_class TEXT,
    axle_count TEXT,
    primary_amount TEXT,
    primary_amount_cents INTEGER,
    amounts_json TEXT NOT NULL DEFAULT '[]',
    source_line TEXT,
    public_ready INTEGER NOT NULL DEFAULT 0 CHECK (public_ready IN (0, 1)),
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS operator_vehicle_classes (
    operator_vehicle_class_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT,
    observed_at TEXT,
    artifact_id TEXT,
    document_id TEXT,
    api_path TEXT,
    toll_category_id TEXT,
    category_code TEXT,
    category_description TEXT,
    fare_group TEXT,
    fields_json TEXT NOT NULL DEFAULT '{}',
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS operator_account_profiles (
    operator_account_profile_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT,
    observed_at TEXT,
    artifact_id TEXT,
    document_id TEXT,
    api_path TEXT,
    account_profile_id TEXT,
    profile_name TEXT,
    profile_text TEXT,
    account_type TEXT,
    account_subtype TEXT,
    fields_json TEXT NOT NULL DEFAULT '{}',
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS operator_public_notices (
    operator_public_notice_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT,
    observed_at TEXT,
    artifact_id TEXT,
    document_id TEXT,
    page_path TEXT,
    api_path TEXT,
    notice_type TEXT,
    notice_text TEXT,
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS operator_api_captures (
    operator_api_capture_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT,
    observed_at TEXT,
    artifact_id TEXT,
    document_id TEXT,
    api_path TEXT,
    is_json INTEGER NOT NULL DEFAULT 0 CHECK (is_json IN (0, 1)),
    top_level_type TEXT,
    top_level_keys_json TEXT NOT NULL DEFAULT '[]',
    byte_size INTEGER,
    note TEXT,
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS procurement_search_runs (
    procurement_search_run_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT,
    observed_at TEXT,
    query TEXT,
    source_surface TEXT,
    match_count INTEGER,
    total_records INTEGER,
    blocked INTEGER NOT NULL DEFAULT 0 CHECK (blocked IN (0, 1)),
    pagination_json TEXT NOT NULL DEFAULT '{}',
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS procurement_notices (
    procurement_notice_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT,
    observed_at TEXT,
    solicitation_number TEXT,
    tender_id TEXT,
    title TEXT,
    description TEXT,
    status TEXT,
    solicitation_type TEXT,
    posted_at TEXT,
    closing_at TEXT,
    procurement_entity TEXT,
    end_user_entity TEXT,
    source_surface TEXT,
    record_scope TEXT,
    detail_url TEXT,
    api_detail_url TEXT,
    attachment_count INTEGER,
    matched_terms_json TEXT NOT NULL DEFAULT '[]',
    relevance_score INTEGER NOT NULL DEFAULT 0,
    relevance_category TEXT NOT NULL DEFAULT 'unscored',
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS procurement_awards (
    procurement_award_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT,
    observed_at TEXT,
    solicitation_number TEXT,
    tender_id TEXT,
    altp_id TEXT,
    title TEXT,
    vendor TEXT,
    award_value TEXT,
    award_amount REAL,
    currency TEXT,
    award_date TEXT,
    status TEXT,
    source_surface TEXT,
    record_scope TEXT,
    detail_url TEXT,
    matched_terms_json TEXT NOT NULL DEFAULT '[]',
    bid_records_json TEXT NOT NULL DEFAULT '[]',
    award_records_json TEXT NOT NULL DEFAULT '[]',
    relevance_score INTEGER NOT NULL DEFAULT 0,
    relevance_category TEXT NOT NULL DEFAULT 'unscored',
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS contract_followup_candidates (
    contract_followup_candidate_id TEXT PRIMARY KEY,
    scraper_record_id TEXT NOT NULL UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id TEXT NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id TEXT NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    source_url TEXT,
    observed_at TEXT,
    solicitation_number TEXT,
    title TEXT,
    detail_url TEXT,
    reason TEXT,
    relevance_score INTEGER NOT NULL DEFAULT 0,
    relevance_category TEXT NOT NULL DEFAULT 'unscored',
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS legislative_bodies (
    body_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    body_type TEXT NOT NULL,
    jurisdiction TEXT NOT NULL DEFAULT 'Nova Scotia',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS assemblies (
    assembly_id TEXT PRIMARY KEY,
    jurisdiction TEXT NOT NULL DEFAULT 'Nova Scotia',
    assembly_number INTEGER NOT NULL,
    start_date TEXT,
    end_date TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (jurisdiction, assembly_number)
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    assembly_id TEXT NOT NULL REFERENCES assemblies(assembly_id),
    session_number INTEGER NOT NULL,
    start_date TEXT,
    end_date TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (assembly_id, session_number)
);

CREATE TABLE IF NOT EXISTS organizations (
    organization_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    organization_type TEXT NOT NULL,
    parent_organization_id TEXT REFERENCES organizations(organization_id),
    jurisdiction TEXT DEFAULT 'Nova Scotia',
    canonical_url TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS organization_aliases (
    alias_id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(organization_id) ON DELETE CASCADE,
    alias TEXT NOT NULL,
    start_date TEXT,
    end_date TEXT,
    source_span_id TEXT REFERENCES source_spans(span_id),
    UNIQUE (organization_id, alias)
);

CREATE TABLE IF NOT EXISTS people (
    person_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    sort_name TEXT,
    canonical_url TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS person_aliases (
    alias_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(person_id) ON DELETE CASCADE,
    alias TEXT NOT NULL,
    alias_type TEXT NOT NULL DEFAULT 'name',
    source_span_id TEXT REFERENCES source_spans(span_id),
    UNIQUE (person_id, alias, alias_type)
);

CREATE TABLE IF NOT EXISTS ridings (
    riding_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    jurisdiction TEXT NOT NULL DEFAULT 'Nova Scotia',
    start_date TEXT,
    end_date TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS roles (
    role_id TEXT PRIMARY KEY,
    role_name TEXT NOT NULL,
    role_type TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (role_name, role_type)
);

CREATE TABLE IF NOT EXISTS person_roles (
    person_role_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(person_id),
    role_id TEXT NOT NULL REFERENCES roles(role_id),
    organization_id TEXT REFERENCES organizations(organization_id),
    riding_id TEXT REFERENCES ridings(riding_id),
    body_id TEXT REFERENCES legislative_bodies(body_id),
    start_date TEXT,
    end_date TEXT,
    source_span_id TEXT REFERENCES source_spans(span_id),
    confidence REAL,
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS committees (
    committee_id TEXT PRIMARY KEY,
    body_id TEXT REFERENCES legislative_bodies(body_id),
    name TEXT NOT NULL,
    committee_type TEXT NOT NULL,
    slug TEXT,
    canonical_url TEXT,
    active_start_date TEXT,
    active_end_date TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS committee_meetings (
    committee_meeting_id TEXT PRIMARY KEY,
    committee_id TEXT NOT NULL REFERENCES committees(committee_id),
    meeting_date TEXT NOT NULL,
    meeting_slug TEXT,
    title TEXT,
    topic TEXT,
    location TEXT,
    document_id TEXT REFERENCES documents(document_id),
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (committee_id, meeting_date, meeting_slug)
);

CREATE TABLE IF NOT EXISTS agenda_items (
    agenda_item_id TEXT PRIMARY KEY,
    committee_meeting_id TEXT REFERENCES committee_meetings(committee_meeting_id),
    proceeding_id TEXT,
    item_order INTEGER,
    title TEXT NOT NULL,
    description TEXT,
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS public_submissions (
    submission_id TEXT PRIMARY KEY,
    committee_id TEXT REFERENCES committees(committee_id),
    bill_id TEXT,
    submitter_name TEXT,
    organization_id TEXT REFERENCES organizations(organization_id),
    received_date TEXT,
    document_id TEXT REFERENCES documents(document_id),
    source_span_id TEXT REFERENCES source_spans(span_id),
    privacy_review_status TEXT NOT NULL DEFAULT 'unreviewed',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS bills (
    bill_id TEXT PRIMARY KEY,
    jurisdiction TEXT NOT NULL DEFAULT 'Nova Scotia',
    assembly_id TEXT REFERENCES assemblies(assembly_id),
    session_id TEXT REFERENCES sessions(session_id),
    bill_number TEXT NOT NULL,
    title TEXT NOT NULL,
    short_title TEXT,
    sponsor_person_id TEXT REFERENCES people(person_id),
    sponsor_text TEXT,
    bill_type TEXT,
    status TEXT NOT NULL,
    source_document_id TEXT REFERENCES documents(document_id),
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (jurisdiction, assembly_id, session_id, bill_number)
);

CREATE TABLE IF NOT EXISTS bill_versions (
    bill_version_id TEXT PRIMARY KEY,
    bill_id TEXT NOT NULL REFERENCES bills(bill_id) ON DELETE CASCADE,
    version_label TEXT NOT NULL,
    stage TEXT,
    document_version_id TEXT REFERENCES document_versions(document_version_id),
    introduced_at TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS bill_events (
    bill_event_id TEXT PRIMARY KEY,
    bill_id TEXT NOT NULL REFERENCES bills(bill_id) ON DELETE CASCADE,
    event_date TEXT NOT NULL,
    event_type TEXT NOT NULL,
    stage TEXT,
    title TEXT NOT NULL,
    actor_person_id TEXT REFERENCES people(person_id),
    actor_text TEXT,
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS bill_sections (
    bill_section_id TEXT PRIMARY KEY,
    bill_version_id TEXT NOT NULL REFERENCES bill_versions(bill_version_id) ON DELETE CASCADE,
    section_number TEXT NOT NULL,
    heading TEXT,
    text TEXT NOT NULL,
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS statutes (
    statute_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    citation TEXT,
    jurisdiction TEXT NOT NULL DEFAULT 'Nova Scotia',
    canonical_url TEXT,
    source_document_id TEXT REFERENCES documents(document_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS statute_versions (
    statute_version_id TEXT PRIMARY KEY,
    statute_id TEXT NOT NULL REFERENCES statutes(statute_id) ON DELETE CASCADE,
    version_type TEXT NOT NULL,
    effective_date TEXT,
    document_version_id TEXT REFERENCES document_versions(document_version_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS statute_sections (
    statute_section_id TEXT PRIMARY KEY,
    statute_version_id TEXT NOT NULL REFERENCES statute_versions(statute_version_id) ON DELETE CASCADE,
    section_number TEXT NOT NULL,
    heading TEXT,
    text TEXT NOT NULL,
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS commencement_events (
    commencement_event_id TEXT PRIMARY KEY,
    event_date TEXT,
    in_force_date TEXT,
    affected_act_title TEXT NOT NULL,
    affected_citation TEXT,
    affected_sections TEXT,
    bill_id TEXT REFERENCES bills(bill_id),
    statute_id TEXT REFERENCES statutes(statute_id),
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS proclamations (
    proclamation_id TEXT PRIMARY KEY,
    commencement_event_id TEXT REFERENCES commencement_events(commencement_event_id),
    oic_id TEXT,
    gazette_notice_id TEXT,
    act_title TEXT NOT NULL,
    section_reference TEXT,
    effective_date TEXT,
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS orders_in_council (
    oic_id TEXT PRIMARY KEY,
    oic_year INTEGER NOT NULL,
    oic_number TEXT NOT NULL,
    oic_date TEXT,
    department_name TEXT,
    statute TEXT,
    title TEXT,
    detail_url TEXT,
    document_id TEXT REFERENCES documents(document_id),
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (oic_year, oic_number)
);

CREATE TABLE IF NOT EXISTS royal_gazette_issues (
    gazette_issue_id TEXT PRIMARY KEY,
    part TEXT NOT NULL,
    volume TEXT,
    issue_number TEXT,
    issue_date TEXT NOT NULL,
    document_id TEXT REFERENCES documents(document_id),
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (part, volume, issue_number, issue_date)
);

CREATE TABLE IF NOT EXISTS gazette_notices (
    gazette_notice_id TEXT PRIMARY KEY,
    gazette_issue_id TEXT NOT NULL REFERENCES royal_gazette_issues(gazette_issue_id) ON DELETE CASCADE,
    notice_type TEXT NOT NULL,
    title TEXT NOT NULL,
    regulation_number TEXT,
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS regulations (
    regulation_id TEXT PRIMARY KEY,
    regulation_number TEXT NOT NULL,
    year INTEGER NOT NULL,
    title TEXT,
    statute TEXT,
    gazette_notice_id TEXT REFERENCES gazette_notices(gazette_notice_id),
    document_id TEXT REFERENCES documents(document_id),
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (regulation_number, year)
);

CREATE TABLE IF NOT EXISTS proceedings (
    proceeding_id TEXT PRIMARY KEY,
    body_id TEXT REFERENCES legislative_bodies(body_id),
    committee_id TEXT REFERENCES committees(committee_id),
    assembly_id TEXT REFERENCES assemblies(assembly_id),
    session_id TEXT REFERENCES sessions(session_id),
    proceeding_type TEXT NOT NULL,
    proceeding_date TEXT NOT NULL,
    title TEXT NOT NULL,
    document_id TEXT REFERENCES documents(document_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS speech_segments (
    speech_segment_id TEXT PRIMARY KEY,
    proceeding_id TEXT NOT NULL REFERENCES proceedings(proceeding_id) ON DELETE CASCADE,
    speaker_person_id TEXT REFERENCES people(person_id),
    speaker_text TEXT,
    item_order INTEGER,
    start_sec REAL,
    end_sec REAL,
    text TEXT NOT NULL,
    text_authority TEXT NOT NULL,
    timing_authority TEXT,
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS media_assets (
    media_asset_id TEXT PRIMARY KEY,
    proceeding_id TEXT REFERENCES proceedings(proceeding_id),
    authority_id TEXT REFERENCES source_authorities(authority_id),
    media_type TEXT NOT NULL,
    youtube_video_id TEXT,
    playlist_id TEXT,
    title TEXT,
    source_url TEXT NOT NULL,
    duration_sec REAL,
    upload_date TEXT,
    artifact_id TEXT REFERENCES raw_artifacts(artifact_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS transcript_versions (
    transcript_version_id TEXT PRIMARY KEY,
    media_asset_id TEXT REFERENCES media_assets(media_asset_id),
    proceeding_id TEXT REFERENCES proceedings(proceeding_id),
    transcript_source TEXT NOT NULL,
    text_authority TEXT NOT NULL,
    timing_authority TEXT,
    speaker_source TEXT,
    engine TEXT,
    model TEXT,
    created_at TEXT NOT NULL,
    artifact_id TEXT REFERENCES raw_artifacts(artifact_id),
    confidence REAL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS transcript_segments (
    transcript_segment_id TEXT PRIMARY KEY,
    transcript_version_id TEXT NOT NULL REFERENCES transcript_versions(transcript_version_id) ON DELETE CASCADE,
    segment_order INTEGER NOT NULL,
    speaker_person_id TEXT REFERENCES people(person_id),
    speaker_text TEXT,
    start_sec REAL,
    end_sec REAL,
    text TEXT NOT NULL,
    confidence REAL,
    alignment_method TEXT,
    source_span_id TEXT REFERENCES source_spans(span_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS clip_exports (
    clip_export_id TEXT PRIMARY KEY,
    media_asset_id TEXT NOT NULL REFERENCES media_assets(media_asset_id),
    start_sec REAL NOT NULL,
    end_sec REAL NOT NULL,
    purpose TEXT NOT NULL,
    storage_uri TEXT,
    source_manifest_json TEXT NOT NULL,
    review_status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topics (
    topic_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    parent_topic_id TEXT REFERENCES topics(topic_id),
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS topic_links (
    topic_link_id TEXT PRIMARY KEY,
    topic_id TEXT NOT NULL REFERENCES topics(topic_id) ON DELETE CASCADE,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    source_span_id TEXT REFERENCES source_spans(span_id),
    confidence REAL,
    review_status TEXT NOT NULL DEFAULT 'candidate'
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    event_date TEXT NOT NULL,
    event_type TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    actor_person_id TEXT REFERENCES people(person_id),
    actor_organization_id TEXT REFERENCES organizations(organization_id),
    actor_text TEXT,
    source_span_id TEXT REFERENCES source_spans(span_id),
    confidence REAL,
    review_status TEXT NOT NULL DEFAULT 'candidate',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY,
    claimant_person_id TEXT REFERENCES people(person_id),
    claimant_organization_id TEXT REFERENCES organizations(organization_id),
    claimant_text TEXT,
    stated_at TEXT,
    claim_text TEXT NOT NULL,
    claim_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'candidate',
    finding TEXT,
    public_ready INTEGER NOT NULL DEFAULT 0 CHECK (public_ready IN (0, 1)),
    confidence REAL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS claim_evidence (
    claim_evidence_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL REFERENCES claims(claim_id) ON DELETE CASCADE,
    source_span_id TEXT NOT NULL REFERENCES source_spans(span_id),
    relation TEXT NOT NULL CHECK (relation IN ('supports', 'qualifies', 'contradicts', 'context', 'needs_review')),
    evidence_summary TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS observations (
    observation_id TEXT PRIMARY KEY,
    observation_type TEXT NOT NULL CHECK (observation_type IN ('observed_fact', 'hypothesis', 'research_task', 'strategy_note')),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    source_span_id TEXT REFERENCES source_spans(span_id),
    confidence REAL,
    review_status TEXT NOT NULL DEFAULT 'candidate',
    created_at TEXT NOT NULL,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS review_decisions (
    review_decision_id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    reviewer TEXT,
    decided_at TEXT NOT NULL,
    notes TEXT,
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS agent_jobs (
    agent_job_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    priority INTEGER NOT NULL DEFAULT 5,
    input_json TEXT NOT NULL,
    output_json TEXT,
    model_or_tool TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    locked_by TEXT,
    locked_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    error_summary TEXT
);

CREATE TABLE IF NOT EXISTS search_documents (
    search_id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    UNIQUE (target_type, target_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS search_documents_fts
USING fts5(title, body, metadata_json, content='search_documents', content_rowid='rowid');

CREATE INDEX IF NOT EXISTS idx_source_endpoints_authority ON source_endpoints(authority_id);
CREATE INDEX IF NOT EXISTS idx_source_endpoints_phase ON source_endpoints(phase, priority);
CREATE INDEX IF NOT EXISTS idx_ingest_runs_endpoint ON ingest_runs(endpoint_id, started_at);
CREATE INDEX IF NOT EXISTS idx_scraper_bundles_phase ON scraper_bundles(phase, generated_at);
CREATE INDEX IF NOT EXISTS idx_scraper_records_type ON scraper_records(record_type, endpoint_id);
CREATE INDEX IF NOT EXISTS idx_scraper_records_source_key ON scraper_records(source_key);
CREATE INDEX IF NOT EXISTS idx_scraper_records_normalized ON scraper_records(normalized_status, record_type);
CREATE INDEX IF NOT EXISTS idx_scraper_records_endpoint_observed ON scraper_records(endpoint_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_scraper_records_artifact ON scraper_records(artifact_id);
CREATE INDEX IF NOT EXISTS idx_scraper_raw_artifacts_bundle ON scraper_raw_artifacts(bundle_id, artifact_id);
CREATE INDEX IF NOT EXISTS idx_scraper_raw_artifacts_sha256 ON scraper_raw_artifacts(sha256);
CREATE INDEX IF NOT EXISTS idx_scraper_source_spans_span ON scraper_source_spans(span_id);
CREATE INDEX IF NOT EXISTS idx_scraper_source_spans_record ON scraper_source_spans(record_id);
CREATE INDEX IF NOT EXISTS idx_scraper_followup_jobs_status ON scraper_followup_jobs(status, priority);
CREATE INDEX IF NOT EXISTS idx_scraper_failures_type ON scraper_failures(failure_type, retryable);
CREATE INDEX IF NOT EXISTS idx_raw_artifacts_endpoint ON raw_artifacts(endpoint_id, fetched_at);
CREATE INDEX IF NOT EXISTS idx_raw_artifacts_sha256 ON raw_artifacts(sha256);
CREATE INDEX IF NOT EXISTS idx_documents_type_date ON documents(document_type, publication_date);
CREATE INDEX IF NOT EXISTS idx_documents_canonical_url ON documents(canonical_url);
CREATE INDEX IF NOT EXISTS idx_operator_fare_rules_amount ON operator_fare_rules(primary_amount_cents, vehicle_label);
CREATE INDEX IF NOT EXISTS idx_operator_policy_pages_path ON operator_policy_pages(page_path, observed_at);
CREATE INDEX IF NOT EXISTS idx_procurement_notices_solicitation ON procurement_notices(solicitation_number, source_surface);
CREATE INDEX IF NOT EXISTS idx_procurement_notices_relevance ON procurement_notices(relevance_category, relevance_score);
CREATE INDEX IF NOT EXISTS idx_procurement_awards_solicitation ON procurement_awards(solicitation_number, source_surface);
CREATE INDEX IF NOT EXISTS idx_procurement_awards_relevance ON procurement_awards(relevance_category, relevance_score);
CREATE INDEX IF NOT EXISTS idx_contract_followups_relevance ON contract_followup_candidates(relevance_category, relevance_score);
CREATE INDEX IF NOT EXISTS idx_document_versions_document ON document_versions(document_id, is_current);
CREATE INDEX IF NOT EXISTS idx_source_spans_document_version ON source_spans(document_version_id);
CREATE INDEX IF NOT EXISTS idx_foipop_packages_request ON foipop_packages(request_number);
CREATE INDEX IF NOT EXISTS idx_foipop_packages_decision_maker ON foipop_packages(decision_maker);
CREATE INDEX IF NOT EXISTS idx_foipop_packages_dates ON foipop_packages(date_closed, publication_date);
CREATE INDEX IF NOT EXISTS idx_foipop_packages_ocr ON foipop_packages(ocr_status, needs_vision_pass);
CREATE INDEX IF NOT EXISTS idx_foipop_pages_asset ON foipop_pages(asset_id, page_number);
CREATE INDEX IF NOT EXISTS idx_foipop_page_texts_page ON foipop_page_texts(page_id, text_source);
CREATE INDEX IF NOT EXISTS idx_foipop_page_regions_page ON foipop_page_regions(page_id, region_type);
CREATE INDEX IF NOT EXISTS idx_foipop_vision_results_page ON foipop_vision_results(page_id, review_status);
CREATE INDEX IF NOT EXISTS idx_foipop_public_artifacts_key ON foipop_public_artifacts(storage_provider, object_key);
CREATE INDEX IF NOT EXISTS idx_foipop_model_runs_task ON foipop_model_runs(task_name, status);
CREATE INDEX IF NOT EXISTS idx_foipop_page_quality_page ON foipop_page_quality_features(page_id, feature_version);
CREATE INDEX IF NOT EXISTS idx_foipop_page_classifications_page ON foipop_page_classifications(page_id, is_current, review_status);
CREATE INDEX IF NOT EXISTS idx_foipop_page_classifications_labels ON foipop_page_classifications(page_type, layout_risk, ocr_quality);
CREATE INDEX IF NOT EXISTS idx_foipop_image_descriptions_page ON foipop_image_descriptions(page_id, is_current, review_status);
CREATE INDEX IF NOT EXISTS idx_foipop_image_descriptions_type ON foipop_image_descriptions(figure_type, image_usefulness);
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
CREATE INDEX IF NOT EXISTS idx_foipop_cleanup_queue_status ON foipop_cleanup_queue(status, priority);
CREATE INDEX IF NOT EXISTS idx_foipop_search_chunks_asset ON foipop_search_chunks(asset_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_foipop_search_chunks_page ON foipop_search_chunks(page_id);
CREATE INDEX IF NOT EXISTS idx_foipop_topic_links_target ON foipop_topic_links(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_foipop_entity_mentions_target ON foipop_entity_mentions(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_foipop_document_links_from ON foipop_document_links(from_asset_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_foipop_document_links_to ON foipop_document_links(to_asset_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_foipop_collection_items_target ON foipop_collection_items(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_foipop_facet_counts_scope ON foipop_facet_counts(route_scope, facet_name, facet_value);
CREATE INDEX IF NOT EXISTS idx_people_sort_name ON people(sort_name);
CREATE INDEX IF NOT EXISTS idx_person_roles_person ON person_roles(person_id, start_date, end_date);
CREATE INDEX IF NOT EXISTS idx_person_roles_org ON person_roles(organization_id, start_date, end_date);
CREATE INDEX IF NOT EXISTS idx_bills_session_number ON bills(session_id, bill_number);
CREATE INDEX IF NOT EXISTS idx_bill_events_bill_date ON bill_events(bill_id, event_date);
CREATE INDEX IF NOT EXISTS idx_committee_meetings_date ON committee_meetings(meeting_date);
CREATE INDEX IF NOT EXISTS idx_commencement_events_date ON commencement_events(in_force_date, event_date);
CREATE INDEX IF NOT EXISTS idx_oic_year_number ON orders_in_council(oic_year, oic_number);
CREATE INDEX IF NOT EXISTS idx_gazette_issues_date ON royal_gazette_issues(issue_date);
CREATE INDEX IF NOT EXISTS idx_proceedings_date ON proceedings(proceeding_date, proceeding_type);
CREATE INDEX IF NOT EXISTS idx_speech_segments_proceeding ON speech_segments(proceeding_id, item_order);
CREATE INDEX IF NOT EXISTS idx_transcript_segments_version ON transcript_segments(transcript_version_id, segment_order);
CREATE INDEX IF NOT EXISTS idx_events_date_type ON events(event_date, event_type);
CREATE INDEX IF NOT EXISTS idx_claims_status ON claims(status, public_ready);
CREATE INDEX IF NOT EXISTS idx_agent_jobs_status ON agent_jobs(status, priority, created_at);
