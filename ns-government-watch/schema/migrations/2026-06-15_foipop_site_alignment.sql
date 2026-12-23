PRAGMA foreign_keys = ON;

INSERT OR REPLACE INTO schema_info (key, value)
VALUES ('foipop_site_alignment_schema', '2026-06-15');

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

CREATE TABLE IF NOT EXISTS foipop_collection_items_rebuild (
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

INSERT OR IGNORE INTO foipop_collection_items_rebuild (
    collection_item_id,
    collection_id,
    target_type,
    target_id,
    sort_key,
    annotation,
    source,
    review_status,
    created_at,
    raw_json
)
SELECT
    collection_item_id,
    collection_id,
    target_type,
    target_id,
    sort_key,
    annotation,
    source,
    review_status,
    created_at,
    raw_json
FROM foipop_collection_items;

DROP TABLE foipop_collection_items;

ALTER TABLE foipop_collection_items_rebuild
RENAME TO foipop_collection_items;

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

CREATE INDEX IF NOT EXISTS idx_foipop_public_artifacts_key ON foipop_public_artifacts(storage_provider, object_key);
CREATE INDEX IF NOT EXISTS idx_foipop_model_runs_task ON foipop_model_runs(task_name, status);
CREATE INDEX IF NOT EXISTS idx_foipop_page_quality_page ON foipop_page_quality_features(page_id, feature_version);
CREATE INDEX IF NOT EXISTS idx_foipop_page_classifications_page ON foipop_page_classifications(page_id, is_current, review_status);
CREATE INDEX IF NOT EXISTS idx_foipop_page_classifications_labels ON foipop_page_classifications(page_type, layout_risk, ocr_quality);
CREATE INDEX IF NOT EXISTS idx_foipop_image_descriptions_page ON foipop_image_descriptions(page_id, is_current, review_status);
CREATE INDEX IF NOT EXISTS idx_foipop_image_descriptions_type ON foipop_image_descriptions(figure_type, image_usefulness);
CREATE INDEX IF NOT EXISTS idx_foipop_cleanup_queue_status ON foipop_cleanup_queue(status, priority);
CREATE INDEX IF NOT EXISTS idx_foipop_search_chunks_asset ON foipop_search_chunks(asset_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_foipop_search_chunks_page ON foipop_search_chunks(page_id);
CREATE INDEX IF NOT EXISTS idx_foipop_topic_links_target ON foipop_topic_links(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_foipop_entity_mentions_target ON foipop_entity_mentions(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_foipop_document_links_from ON foipop_document_links(from_asset_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_foipop_document_links_to ON foipop_document_links(to_asset_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_foipop_collection_items_target ON foipop_collection_items(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_foipop_facet_counts_scope ON foipop_facet_counts(route_scope, facet_name, facet_value);
