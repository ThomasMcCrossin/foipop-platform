PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS site_schema_info (
  schema_key TEXT PRIMARY KEY,
  schema_value TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

INSERT INTO site_schema_info (schema_key, schema_value, updated_at)
VALUES ('public_d1_schema_version', '0.5.0', '2026-07-23T00:00:00Z')
ON CONFLICT(schema_key) DO UPDATE SET
  schema_value = excluded.schema_value,
  updated_at = excluded.updated_at;

INSERT OR IGNORE INTO site_schema_info (schema_key, schema_value, updated_at)
VALUES ('public_representation_schema', '2026-07-03', '2026-07-03T00:00:00Z');

-- Release control is deliberately separate from content quality.  A release
-- can change representations without changing the rule that every stable
-- record shell remains publicly available.
CREATE TABLE IF NOT EXISTS public_releases (
  release_id TEXT PRIMARY KEY,
  canonical_database_sha256 TEXT NOT NULL,
  schema_sha256 TEXT NOT NULL,
  sealed_payload_sha256 TEXT NOT NULL UNIQUE,
  manifest_sha256 TEXT NOT NULL,
  manifest_json TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('sealed', 'verified', 'active', 'superseded', 'failed')),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public_release_objects (
  release_id TEXT NOT NULL REFERENCES public_releases(release_id) ON DELETE RESTRICT,
  object_key TEXT NOT NULL,
  byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
  sha256 TEXT NOT NULL,
  content_type TEXT,
  PRIMARY KEY (release_id, object_key)
);

-- There is exactly one active pointer.  Exports never insert this row: the
-- deployment steward does so only after D1/R2/Worker readiness passes.
CREATE TABLE IF NOT EXISTS public_release_state (
  state_key INTEGER PRIMARY KEY CHECK (state_key = 1),
  active_release_id TEXT NOT NULL REFERENCES public_releases(release_id) ON DELETE RESTRICT,
  prior_release_id TEXT REFERENCES public_releases(release_id) ON DELETE RESTRICT,
  worker_deployment_id TEXT NOT NULL,
  activation_receipt_id TEXT NOT NULL UNIQUE REFERENCES public_release_receipts(receipt_id) ON DELETE RESTRICT,
  activated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS public_release_leases (
  lease_id TEXT PRIMARY KEY,
  holder TEXT NOT NULL,
  release_id TEXT NOT NULL REFERENCES public_releases(release_id) ON DELETE RESTRICT,
  token_sha256 TEXT NOT NULL UNIQUE,
  acquired_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  released_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('active', 'released', 'expired'))
);

CREATE TABLE IF NOT EXISTS public_release_receipts (
  receipt_id TEXT PRIMARY KEY,
  release_id TEXT NOT NULL REFERENCES public_releases(release_id) ON DELETE RESTRICT,
  prior_release_id TEXT REFERENCES public_releases(release_id) ON DELETE RESTRICT,
  worker_deployment_id TEXT NOT NULL,
  sealed_payload_sha256 TEXT NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('activate', 'rollback')),
  created_at TEXT NOT NULL,
  deployment_evidence_sha256 TEXT NOT NULL,
  verification_sha256 TEXT NOT NULL,
  prior_receipt_sha256 TEXT,
  receipt_sha256 TEXT NOT NULL UNIQUE,
  raw_json TEXT NOT NULL DEFAULT '{}'
);

-- Verification is local evidence about an already-performed deployment/readiness
-- check.  It does not grant authority or cause any remote mutation.
CREATE TABLE IF NOT EXISTS public_release_verifications (
  verification_id TEXT PRIMARY KEY,
  release_id TEXT NOT NULL REFERENCES public_releases(release_id) ON DELETE RESTRICT,
  worker_deployment_id TEXT NOT NULL,
  deployment_evidence_sha256 TEXT NOT NULL,
  verification_sha256 TEXT NOT NULL UNIQUE,
  verified_at TEXT NOT NULL,
  evidence_json TEXT NOT NULL,
  UNIQUE (release_id, worker_deployment_id, deployment_evidence_sha256)
);

-- A partial unique index is the database-level single-writer fence.  Expiry is
-- reclaimed in the same IMMEDIATE transaction that acquires a successor.
CREATE UNIQUE INDEX IF NOT EXISTS public_release_one_active_lease
ON public_release_leases(status) WHERE status = 'active';

CREATE TRIGGER IF NOT EXISTS public_release_receipts_no_update
BEFORE UPDATE ON public_release_receipts
BEGIN
  SELECT RAISE(ABORT, 'public release receipts are immutable');
END;

CREATE TRIGGER IF NOT EXISTS public_release_receipts_no_delete
BEFORE DELETE ON public_release_receipts
BEGIN
  SELECT RAISE(ABORT, 'public release receipts are append-only');
END;

CREATE TRIGGER IF NOT EXISTS public_release_verifications_no_update
BEFORE UPDATE ON public_release_verifications
BEGIN
  SELECT RAISE(ABORT, 'public release verifications are immutable');
END;

CREATE TRIGGER IF NOT EXISTS public_release_verifications_no_delete
BEFORE DELETE ON public_release_verifications
BEGIN
  SELECT RAISE(ABORT, 'public release verifications are append-only');
END;

CREATE TRIGGER IF NOT EXISTS public_release_lease_guard
BEFORE UPDATE ON public_release_leases
WHEN NEW.lease_id != OLD.lease_id
  OR NEW.holder != OLD.holder
  OR NEW.release_id != OLD.release_id
  OR NEW.token_sha256 != OLD.token_sha256
  OR NEW.acquired_at != OLD.acquired_at
  OR (OLD.status != 'active')
  OR (NEW.status NOT IN ('active', 'released', 'expired'))
BEGIN
  SELECT RAISE(ABORT, 'invalid public release lease transition');
END;

CREATE TABLE IF NOT EXISTS import_batches (
  batch_id TEXT PRIMARY KEY,
  source_name TEXT NOT NULL,
  source_snapshot_uri TEXT,
  input_manifest_uri TEXT,
  input_manifest_sha256 TEXT,
  corpus_page_count INTEGER,
  corpus_document_count INTEGER,
  started_at TEXT NOT NULL,
  completed_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('planned', 'running', 'complete', 'failed', 'superseded')),
  notes TEXT,
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS artifact_objects (
  object_id TEXT PRIMARY KEY,
  storage_provider TEXT NOT NULL CHECK (storage_provider IN ('r2', 'official_url', 'local_cache', 'external')),
  object_key TEXT NOT NULL,
  content_type TEXT,
  byte_size INTEGER,
  sha256 TEXT,
  etag TEXT,
  source_url TEXT,
  generated_by_batch_id TEXT REFERENCES import_batches(batch_id),
  created_at TEXT NOT NULL,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (storage_provider, object_key)
);

-- This additive association preserves already-created artifact_objects tables.
-- Artifact rows can remain reusable provenance records while each immutable
-- release declares exactly which rows its sealed projection publishes.
CREATE TABLE IF NOT EXISTS public_release_artifacts (
  release_id TEXT NOT NULL REFERENCES public_releases(release_id) ON DELETE RESTRICT,
  object_id TEXT NOT NULL REFERENCES artifact_objects(object_id) ON DELETE RESTRICT,
  PRIMARY KEY (release_id, object_id)
);

CREATE TABLE IF NOT EXISTS organizations (
  organization_id TEXT PRIMARY KEY,
  raw_name TEXT NOT NULL UNIQUE,
  normalized_name TEXT,
  organization_type TEXT,
  parent_organization_id TEXT REFERENCES organizations(organization_id),
  status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate', 'reviewed', 'merged', 'deprecated')),
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS documents (
  document_id TEXT PRIMARY KEY,
  source_family TEXT NOT NULL CHECK (source_family IN ('foipop', 'legal', 'gazette', 'oic', 'procurement', 'operator', 'news', 'external')),
  asset_id TEXT NOT NULL UNIQUE,
  request_number TEXT,
  title TEXT NOT NULL,
  description TEXT,
  source_type TEXT,
  domain_category TEXT,
  organization_id TEXT REFERENCES organizations(organization_id),
  decision_maker_raw TEXT,
  date_complete_received TEXT,
  date_closed TEXT,
  publication_date TEXT,
  sort_date TEXT,
  official_source_url TEXT,
  official_pdf_url TEXT,
  catalog_permalink TEXT,
  pdf_sha256 TEXT,
  pdf_byte_size INTEGER,
  page_count INTEGER NOT NULL DEFAULT 0,
  exact_text_page_count INTEGER NOT NULL DEFAULT 0,
  ocr_page_count INTEGER NOT NULL DEFAULT 0,
  mean_ocr_confidence REAL,
  has_figures INTEGER NOT NULL DEFAULT 0 CHECK (has_figures IN (0, 1)),
  needs_vision_pass INTEGER NOT NULL DEFAULT 0 CHECK (needs_vision_pass IN (0, 1)),
  pages_needing_vision INTEGER NOT NULL DEFAULT 0,
  cleanup_status TEXT NOT NULL DEFAULT 'not_started' CHECK (cleanup_status IN ('not_started', 'queued', 'partial', 'complete', 'reviewed')),
  -- Public D1 is a publication projection, not an approval queue. Every row
  -- has exactly one route-bearing status; quality and workflow state only
  -- control warnings and representation details.
  public_status TEXT NOT NULL DEFAULT 'published' CHECK (public_status = 'published'),
  canonical_route TEXT NOT NULL UNIQUE,
  markdown_object_id TEXT REFERENCES artifact_objects(object_id),
  text_object_id TEXT REFERENCES artifact_objects(object_id),
  json_object_id TEXT REFERENCES artifact_objects(object_id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  source_batch_id TEXT REFERENCES import_batches(batch_id),
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS pages (
  page_id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
  asset_id TEXT NOT NULL,
  page_number INTEGER NOT NULL,
  text_source_primary TEXT NOT NULL DEFAULT 'unknown' CHECK (text_source_primary IN ('embedded_text', 'ocr', 'vision', 'manual', 'mixed', 'unknown')),
  char_count INTEGER,
  word_count INTEGER,
  mean_conf REAL,
  low_conf_word_count INTEGER,
  low_conf_fraction REAL,
  has_images INTEGER NOT NULL DEFAULT 0 CHECK (has_images IN (0, 1)),
  image_count INTEGER,
  has_figure INTEGER NOT NULL DEFAULT 0 CHECK (has_figure IN (0, 1)),
  figure_count INTEGER,
  render_failed INTEGER NOT NULL DEFAULT 0 CHECK (render_failed IN (0, 1)),
  needs_vision_pass INTEGER NOT NULL DEFAULT 0 CHECK (needs_vision_pass IN (0, 1)),
  vision_reasons_json TEXT NOT NULL DEFAULT '[]',
  page_type TEXT NOT NULL DEFAULT 'unknown' CHECK (page_type IN ('letter', 'email', 'memo', 'form', 'table', 'map', 'photograph', 'slide', 'spreadsheet', 'report_page', 'cover_page', 'blank', 'withheld', 'divider', 'unknown')),
  layout_risk TEXT NOT NULL DEFAULT 'unknown' CHECK (layout_risk IN ('none', 'low', 'medium', 'high', 'unknown')),
  ocr_quality TEXT NOT NULL DEFAULT 'unknown' CHECK (ocr_quality IN ('embedded_exact', 'good_ocr', 'usable_ocr', 'weak_ocr', 'unusable_ocr', 'unknown')),
  public_warning TEXT NOT NULL DEFAULT 'none' CHECK (public_warning IN ('none', 'ocr_not_quote_safe', 'visual_check_needed', 'layout_may_be_lost', 'ai_assisted_not_quote_safe')),
  cleanup_status TEXT NOT NULL DEFAULT 'not_needed' CHECK (cleanup_status IN ('not_needed', 'candidate', 'queued', 'in_progress', 'complete', 'reviewed', 'failed')),
  cleanup_priority INTEGER NOT NULL DEFAULT 0,
  page_image_object_id TEXT REFERENCES artifact_objects(object_id),
  page_json_object_id TEXT REFERENCES artifact_objects(object_id),
  canonical_anchor TEXT,
  source_batch_id TEXT REFERENCES import_batches(batch_id),
  updated_at TEXT NOT NULL,
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (document_id, page_number),
  UNIQUE (asset_id, page_number)
);

CREATE TABLE IF NOT EXISTS page_quality_features (
  feature_id TEXT PRIMARY KEY,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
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

CREATE TABLE IF NOT EXISTS prompt_versions (
  prompt_version TEXT PRIMARY KEY,
  task_name TEXT NOT NULL,
  prompt_object_id TEXT REFERENCES artifact_objects(object_id),
  prompt_sha256 TEXT,
  schema_version TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate', 'active', 'deprecated')),
  notes TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_runs (
  model_run_id TEXT PRIMARY KEY,
  task_name TEXT NOT NULL,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  effort_label TEXT,
  prompt_version TEXT REFERENCES prompt_versions(prompt_version),
  input_manifest_object_id TEXT REFERENCES artifact_objects(object_id),
  output_manifest_object_id TEXT REFERENCES artifact_objects(object_id),
  started_at TEXT NOT NULL,
  completed_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('planned', 'running', 'complete', 'failed', 'superseded')),
  metrics_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS page_classifications (
  classification_id TEXT PRIMARY KEY,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  model_run_id TEXT REFERENCES model_runs(model_run_id),
  prompt_version TEXT REFERENCES prompt_versions(prompt_version),
  classifier_version TEXT NOT NULL,
  page_type TEXT NOT NULL CHECK (page_type IN ('letter', 'email', 'memo', 'form', 'table', 'map', 'photograph', 'slide', 'spreadsheet', 'report_page', 'cover_page', 'blank', 'withheld', 'divider', 'unknown')),
  layout_risk TEXT NOT NULL CHECK (layout_risk IN ('none', 'low', 'medium', 'high', 'unknown')),
  ocr_quality TEXT NOT NULL CHECK (ocr_quality IN ('embedded_exact', 'good_ocr', 'usable_ocr', 'weak_ocr', 'unusable_ocr', 'unknown')),
  needs_cleanup INTEGER NOT NULL CHECK (needs_cleanup IN (0, 1)),
  cleanup_unit TEXT NOT NULL CHECK (cleanup_unit IN ('none', 'page', 'region', 'table', 'figure', 'document_context')),
  public_warning TEXT NOT NULL CHECK (public_warning IN ('none', 'ocr_not_quote_safe', 'visual_check_needed', 'layout_may_be_lost', 'ai_assisted_not_quote_safe')),
  confidence REAL,
  reasons_json TEXT NOT NULL DEFAULT '[]',
  evidence_json TEXT NOT NULL DEFAULT '{}',
  uncertainty TEXT,
  recommended_next_action TEXT NOT NULL CHECK (recommended_next_action IN ('none', 'deterministic_index_only', 'vision_triage', 'full_cleanup', 'focused_vision')),
  is_current INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0, 1)),
  review_status TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
  created_at TEXT NOT NULL,
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS page_text_layers (
  page_text_id TEXT PRIMARY KEY,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  layer_type TEXT NOT NULL CHECK (layer_type IN ('embedded_text', 'ocr_tesseract', 'vision_cleanup', 'focused_vision', 'summary')),
  text_source TEXT NOT NULL,
  model_run_id TEXT REFERENCES model_runs(model_run_id),
  text_object_id TEXT REFERENCES artifact_objects(object_id),
  markdown_object_id TEXT REFERENCES artifact_objects(object_id),
  text_sha256 TEXT,
  snippet TEXT,
  char_count INTEGER,
  word_count INTEGER,
  confidence REAL,
  review_status TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN ('candidate', 'reviewed_source', 'source_confirmed', 'rejected', 'superseded')),
  created_at TEXT NOT NULL,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS page_regions (
  region_id TEXT PRIMARY KEY,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  region_type TEXT NOT NULL CHECK (region_type IN ('text', 'table', 'figure', 'map', 'photo', 'chart', 'diagram', 'form', 'stamp', 'signature', 'handwriting', 'redaction', 'unknown')),
  bbox_json TEXT,
  image_object_id TEXT REFERENCES artifact_objects(object_id),
  text TEXT,
  description TEXT,
  extraction_source TEXT NOT NULL,
  model_run_id TEXT REFERENCES model_runs(model_run_id),
  confidence REAL,
  review_status TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS image_descriptions (
  image_description_id TEXT PRIMARY KEY,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  region_id TEXT REFERENCES page_regions(region_id) ON DELETE CASCADE,
  image_object_id TEXT REFERENCES artifact_objects(object_id),
  model_run_id TEXT REFERENCES model_runs(model_run_id),
  prompt_version TEXT REFERENCES prompt_versions(prompt_version),
  image_scope TEXT NOT NULL CHECK (image_scope IN ('page', 'figure', 'map', 'photo', 'chart', 'table', 'form', 'stamp', 'signature', 'redaction', 'unknown')),
  figure_type TEXT NOT NULL CHECK (figure_type IN ('map', 'chart', 'table', 'photo', 'diagram', 'form', 'email_screenshot', 'slide', 'stamp', 'signature', 'redaction_page', 'blank_or_withheld', 'mixed', 'unknown')),
  image_usefulness TEXT NOT NULL CHECK (image_usefulness IN ('none', 'low', 'medium', 'high')),
  alt_text TEXT NOT NULL CHECK (length(alt_text) <= 320),
  long_description TEXT,
  visible_text_summary TEXT,
  organizing_tags_json TEXT NOT NULL DEFAULT '[]',
  privacy_or_redaction_notes TEXT,
  needs_focused_vision INTEGER NOT NULL DEFAULT 0 CHECK (needs_focused_vision IN (0, 1)),
  recommended_next_action TEXT NOT NULL CHECK (recommended_next_action IN ('none', 'index_description', 'extract_table_or_chart', 'focused_vision', 'exclude_as_blank')),
  visual_signals_json TEXT NOT NULL DEFAULT '[]',
  confidence REAL,
  is_current INTEGER NOT NULL DEFAULT 0 CHECK (is_current IN (0, 1)),
  review_status TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
  created_at TEXT NOT NULL,
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS region_representations (
  region_representation_id TEXT PRIMARY KEY,
  region_id TEXT NOT NULL REFERENCES page_regions(region_id) ON DELETE CASCADE,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
  asset_id TEXT NOT NULL,
  page_number INTEGER NOT NULL,
  representation_mode TEXT NOT NULL CHECK (representation_mode IN ('text_only', 'reproduce_as_html', 'reproduce_as_chart', 'reproduce_as_diagram', 'serve_optimized_image', 'source_only', 'needs_contextual_description')),
  artifact_kind TEXT NOT NULL DEFAULT 'unknown' CHECK (artifact_kind IN ('text', 'html_table_spec', 'chart_spec', 'hierarchy_diagram_spec', 'optimized_image_region', 'source_only', 'unknown')),
  representation_status TEXT NOT NULL DEFAULT 'candidate' CHECK (representation_status IN ('candidate', 'current', 'published', 'needs_context', 'rejected', 'superseded')),
  title TEXT,
  summary TEXT,
  source_bbox_json TEXT,
  source_text TEXT,
  confidence REAL,
  source_model_run_id TEXT REFERENCES model_runs(model_run_id),
  source_prompt_version TEXT REFERENCES prompt_versions(prompt_version),
  source_tool_name TEXT,
  source_tool_version TEXT,
  artifact_spec_object_id TEXT REFERENCES artifact_objects(object_id),
  html_object_id TEXT REFERENCES artifact_objects(object_id),
  source_image_object_id TEXT REFERENCES artifact_objects(object_id),
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS table_artifacts (
  table_artifact_id TEXT PRIMARY KEY,
  region_representation_id TEXT NOT NULL REFERENCES region_representations(region_representation_id) ON DELETE CASCADE,
  region_id TEXT NOT NULL REFERENCES page_regions(region_id) ON DELETE CASCADE,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
  asset_id TEXT NOT NULL,
  page_number INTEGER NOT NULL,
  table_kind TEXT NOT NULL DEFAULT 'unknown' CHECK (table_kind IN ('data_table', 'form_table', 'layout_table', 'redaction_table', 'unknown')),
  title TEXT,
  caption TEXT,
  row_count INTEGER,
  column_count INTEGER,
  header_row_count INTEGER NOT NULL DEFAULT 0,
  source_bbox_json TEXT,
  confidence REAL,
  source_model_run_id TEXT REFERENCES model_runs(model_run_id),
  source_prompt_version TEXT REFERENCES prompt_versions(prompt_version),
  source_tool_name TEXT,
  source_tool_version TEXT,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS table_columns (
  table_column_id TEXT PRIMARY KEY,
  table_artifact_id TEXT NOT NULL REFERENCES table_artifacts(table_artifact_id) ON DELETE CASCADE,
  column_index INTEGER NOT NULL,
  header_text TEXT,
  normalized_name TEXT,
  data_type TEXT NOT NULL DEFAULT 'unknown' CHECK (data_type IN ('text', 'number', 'currency', 'date', 'percent', 'boolean', 'mixed', 'unknown')),
  unit TEXT,
  source_bbox_json TEXT,
  confidence REAL,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (table_artifact_id, column_index)
);

CREATE TABLE IF NOT EXISTS table_rows (
  table_row_id TEXT PRIMARY KEY,
  table_artifact_id TEXT NOT NULL REFERENCES table_artifacts(table_artifact_id) ON DELETE CASCADE,
  row_index INTEGER NOT NULL,
  row_role TEXT NOT NULL DEFAULT 'body' CHECK (row_role IN ('header', 'body', 'footer', 'section', 'note', 'unknown')),
  label_text TEXT,
  source_bbox_json TEXT,
  confidence REAL,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (table_artifact_id, row_index)
);

CREATE TABLE IF NOT EXISTS table_cells (
  table_cell_id TEXT PRIMARY KEY,
  table_artifact_id TEXT NOT NULL REFERENCES table_artifacts(table_artifact_id) ON DELETE CASCADE,
  table_row_id TEXT REFERENCES table_rows(table_row_id) ON DELETE CASCADE,
  table_column_id TEXT REFERENCES table_columns(table_column_id) ON DELETE SET NULL,
  row_index INTEGER NOT NULL,
  column_index INTEGER NOT NULL,
  cell_text TEXT,
  normalized_value TEXT,
  value_type TEXT NOT NULL DEFAULT 'unknown' CHECK (value_type IN ('text', 'number', 'currency', 'date', 'percent', 'boolean', 'redacted', 'missing', 'unknown')),
  is_redacted INTEGER NOT NULL DEFAULT 0 CHECK (is_redacted IN (0, 1)),
  is_missing INTEGER NOT NULL DEFAULT 0 CHECK (is_missing IN (0, 1)),
  source_bbox_json TEXT,
  source_text TEXT,
  confidence REAL,
  source_model_run_id TEXT REFERENCES model_runs(model_run_id),
  source_tool_name TEXT,
  source_tool_version TEXT,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (table_artifact_id, row_index, column_index)
);

CREATE TABLE IF NOT EXISTS chart_artifacts (
  chart_artifact_id TEXT PRIMARY KEY,
  region_representation_id TEXT NOT NULL REFERENCES region_representations(region_representation_id) ON DELETE CASCADE,
  region_id TEXT NOT NULL REFERENCES page_regions(region_id) ON DELETE CASCADE,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
  asset_id TEXT NOT NULL,
  page_number INTEGER NOT NULL,
  chart_type TEXT NOT NULL DEFAULT 'unknown' CHECK (chart_type IN ('bar', 'line', 'pie', 'scatter', 'area', 'stacked_bar', 'table_chart', 'mixed', 'unknown')),
  title TEXT,
  subtitle TEXT,
  source_bbox_json TEXT,
  confidence REAL,
  source_model_run_id TEXT REFERENCES model_runs(model_run_id),
  source_prompt_version TEXT REFERENCES prompt_versions(prompt_version),
  source_tool_name TEXT,
  source_tool_version TEXT,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chart_axes (
  chart_axis_id TEXT PRIMARY KEY,
  chart_artifact_id TEXT NOT NULL REFERENCES chart_artifacts(chart_artifact_id) ON DELETE CASCADE,
  axis_role TEXT NOT NULL CHECK (axis_role IN ('x', 'y', 'y2', 'category', 'value', 'time', 'legend', 'unknown')),
  label TEXT,
  unit TEXT,
  scale_type TEXT NOT NULL DEFAULT 'unknown' CHECK (scale_type IN ('linear', 'log', 'categorical', 'time', 'unknown')),
  min_value TEXT,
  max_value TEXT,
  source_bbox_json TEXT,
  confidence REAL,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (chart_artifact_id, axis_role, label)
);

CREATE TABLE IF NOT EXISTS chart_series (
  chart_series_id TEXT PRIMARY KEY,
  chart_artifact_id TEXT NOT NULL REFERENCES chart_artifacts(chart_artifact_id) ON DELETE CASCADE,
  series_index INTEGER NOT NULL,
  label TEXT,
  chart_type TEXT NOT NULL DEFAULT 'unknown' CHECK (chart_type IN ('bar', 'line', 'pie', 'scatter', 'area', 'stacked_bar', 'table_chart', 'mixed', 'unknown')),
  value_axis_id TEXT REFERENCES chart_axes(chart_axis_id) ON DELETE SET NULL,
  category_axis_id TEXT REFERENCES chart_axes(chart_axis_id) ON DELETE SET NULL,
  color TEXT,
  unit TEXT,
  source_bbox_json TEXT,
  confidence REAL,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (chart_artifact_id, series_index)
);

CREATE TABLE IF NOT EXISTS chart_datapoints (
  chart_datapoint_id TEXT PRIMARY KEY,
  chart_artifact_id TEXT NOT NULL REFERENCES chart_artifacts(chart_artifact_id) ON DELETE CASCADE,
  chart_series_id TEXT REFERENCES chart_series(chart_series_id) ON DELETE CASCADE,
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
  source_model_run_id TEXT REFERENCES model_runs(model_run_id),
  source_tool_name TEXT,
  source_tool_version TEXT,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (chart_artifact_id, chart_series_id, datapoint_index)
);

CREATE TABLE IF NOT EXISTS diagram_artifacts (
  diagram_artifact_id TEXT PRIMARY KEY,
  region_representation_id TEXT NOT NULL REFERENCES region_representations(region_representation_id) ON DELETE CASCADE,
  region_id TEXT NOT NULL REFERENCES page_regions(region_id) ON DELETE CASCADE,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
  asset_id TEXT NOT NULL,
  page_number INTEGER NOT NULL,
  diagram_type TEXT NOT NULL DEFAULT 'unknown' CHECK (diagram_type IN ('hierarchy', 'org_chart', 'flowchart', 'network', 'process', 'timeline', 'mixed', 'unknown')),
  title TEXT,
  render_hint TEXT,
  source_bbox_json TEXT,
  confidence REAL,
  source_model_run_id TEXT REFERENCES model_runs(model_run_id),
  source_prompt_version TEXT REFERENCES prompt_versions(prompt_version),
  source_tool_name TEXT,
  source_tool_version TEXT,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS diagram_nodes (
  diagram_node_id TEXT PRIMARY KEY,
  diagram_artifact_id TEXT NOT NULL REFERENCES diagram_artifacts(diagram_artifact_id) ON DELETE CASCADE,
  node_key TEXT NOT NULL,
  label TEXT,
  role TEXT,
  unit TEXT,
  person_name TEXT,
  node_status TEXT NOT NULL DEFAULT 'unknown' CHECK (node_status IN ('filled', 'vacant', 'redacted', 'unknown', 'not_applicable')),
  level INTEGER,
  sort_order INTEGER,
  source_bbox_json TEXT,
  source_text TEXT,
  confidence REAL,
  source_model_run_id TEXT REFERENCES model_runs(model_run_id),
  source_tool_name TEXT,
  source_tool_version TEXT,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  UNIQUE (diagram_artifact_id, node_key)
);

CREATE TABLE IF NOT EXISTS diagram_edges (
  diagram_edge_id TEXT PRIMARY KEY,
  diagram_artifact_id TEXT NOT NULL REFERENCES diagram_artifacts(diagram_artifact_id) ON DELETE CASCADE,
  from_node_id TEXT REFERENCES diagram_nodes(diagram_node_id) ON DELETE CASCADE,
  to_node_id TEXT REFERENCES diagram_nodes(diagram_node_id) ON DELETE CASCADE,
  from_node_key TEXT,
  to_node_key TEXT,
  relation_type TEXT NOT NULL DEFAULT 'unknown' CHECK (relation_type IN ('reports_to', 'contains', 'flows_to', 'connects_to', 'references', 'unknown')),
  label TEXT,
  source_bbox_json TEXT,
  confidence REAL,
  source_model_run_id TEXT REFERENCES model_runs(model_run_id),
  source_tool_name TEXT,
  source_tool_version TEXT,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS visual_evidence_crops (
  visual_evidence_crop_id TEXT PRIMARY KEY,
  region_representation_id TEXT REFERENCES region_representations(region_representation_id) ON DELETE CASCADE,
  region_id TEXT REFERENCES page_regions(region_id) ON DELETE CASCADE,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
  asset_id TEXT NOT NULL,
  page_number INTEGER NOT NULL,
  crop_kind TEXT NOT NULL DEFAULT 'source_region' CHECK (crop_kind IN ('source_region', 'optimized_region', 'visual_fallback', 'thumbnail', 'debug', 'unknown')),
  source_bbox_json TEXT,
  crop_applied INTEGER NOT NULL DEFAULT 0 CHECK (crop_applied IN (0, 1)),
  width_px INTEGER,
  height_px INTEGER,
  source_image_uri TEXT,
  source_image_object_id TEXT REFERENCES artifact_objects(object_id),
  crop_object_id TEXT REFERENCES artifact_objects(object_id),
  avif_object_id TEXT REFERENCES artifact_objects(object_id),
  webp_object_id TEXT REFERENCES artifact_objects(object_id),
  png_object_id TEXT REFERENCES artifact_objects(object_id),
  alt_text TEXT CHECK (alt_text IS NULL OR length(alt_text) <= 320),
  description TEXT,
  confidence REAL,
  source_model_run_id TEXT REFERENCES model_runs(model_run_id),
  source_prompt_version TEXT REFERENCES prompt_versions(prompt_version),
  source_tool_name TEXT,
  source_tool_version TEXT,
  provenance_json TEXT NOT NULL DEFAULT '{}',
  raw_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cleanup_queue (
  cleanup_queue_id TEXT PRIMARY KEY,
  page_id TEXT NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
  priority INTEGER NOT NULL DEFAULT 0,
  cleanup_unit TEXT NOT NULL CHECK (cleanup_unit IN ('page', 'region', 'table', 'figure', 'document_context')),
  reasons_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'in_progress', 'complete', 'reviewed', 'failed', 'skipped')),
  assigned_worker TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  model_run_id TEXT REFERENCES model_runs(model_run_id),
  output_object_id TEXT REFERENCES artifact_objects(object_id),
  locked_at TEXT,
  completed_at TEXT,
  error TEXT,
  created_at TEXT NOT NULL,
  UNIQUE (page_id, cleanup_unit, status)
);

CREATE TABLE IF NOT EXISTS search_chunks (
  chunk_id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
  page_id TEXT REFERENCES pages(page_id) ON DELETE CASCADE,
  page_text_id TEXT REFERENCES page_text_layers(page_text_id) ON DELETE SET NULL,
  chunk_index INTEGER NOT NULL,
  route TEXT NOT NULL UNIQUE,
  title TEXT,
  snippet TEXT,
  snippet_sha256 TEXT,
  chunk_object_id TEXT REFERENCES artifact_objects(object_id),
  text_source TEXT NOT NULL,
  confidence_bucket TEXT NOT NULL CHECK (confidence_bucket IN ('exact', 'high', 'medium', 'low', 'unusable', 'unknown')),
  page_type TEXT NOT NULL DEFAULT 'unknown',
  has_figure INTEGER NOT NULL DEFAULT 0 CHECK (has_figure IN (0, 1)),
  needs_vision_pass INTEGER NOT NULL DEFAULT 0 CHECK (needs_vision_pass IN (0, 1)),
  public_warning TEXT NOT NULL DEFAULT 'none',
  topic_tags_json TEXT NOT NULL DEFAULT '[]',
  entity_tags_json TEXT NOT NULL DEFAULT '[]',
  updated_at TEXT NOT NULL,
  UNIQUE (document_id, chunk_index)
);

CREATE TABLE IF NOT EXISTS topics (
  topic_id TEXT PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  label TEXT NOT NULL,
  description TEXT,
  status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate', 'reviewed', 'hidden', 'deprecated')),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topic_links (
  topic_link_id TEXT PRIMARY KEY,
  topic_id TEXT NOT NULL REFERENCES topics(topic_id) ON DELETE CASCADE,
  target_type TEXT NOT NULL CHECK (target_type IN ('document', 'page', 'chunk', 'collection')),
  target_id TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('manual', 'classifier', 'keyword', 'import')),
  confidence REAL,
  review_status TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
  created_at TEXT NOT NULL,
  UNIQUE (topic_id, target_type, target_id, source)
);

CREATE TABLE IF NOT EXISTS entities (
  entity_id TEXT PRIMARY KEY,
  entity_type TEXT NOT NULL CHECK (entity_type IN ('person', 'organization', 'place', 'law', 'program', 'project', 'other')),
  canonical_name TEXT NOT NULL,
  slug TEXT UNIQUE,
  status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate', 'reviewed', 'merged', 'hidden', 'deprecated')),
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS entity_mentions (
  entity_mention_id TEXT PRIMARY KEY,
  entity_id TEXT REFERENCES entities(entity_id) ON DELETE CASCADE,
  target_type TEXT NOT NULL CHECK (target_type IN ('document', 'page', 'chunk', 'region', 'image_description')),
  target_id TEXT NOT NULL,
  mention_text TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('manual', 'classifier', 'ocr', 'vision', 'import')),
  confidence REAL,
  review_status TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document_links (
  document_link_id TEXT PRIMARY KEY,
  from_document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
  to_document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
  relation_type TEXT NOT NULL CHECK (relation_type IN ('same_request', 'same_topic', 'same_department', 'mentions', 'cites', 'duplicate', 'supersedes', 'related')),
  source TEXT NOT NULL CHECK (source IN ('manual', 'classifier', 'import', 'keyword')),
  confidence REAL,
  review_status TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
  created_at TEXT NOT NULL,
  UNIQUE (from_document_id, to_document_id, relation_type, source)
);

CREATE TABLE IF NOT EXISTS collections (
  collection_id TEXT PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  description TEXT,
  public_status TEXT NOT NULL DEFAULT 'draft' CHECK (public_status IN ('draft', 'published', 'hidden', 'superseded')),
  route TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collection_items (
  collection_item_id TEXT PRIMARY KEY,
  collection_id TEXT NOT NULL REFERENCES collections(collection_id) ON DELETE CASCADE,
  target_type TEXT NOT NULL CHECK (target_type IN ('document', 'page', 'chunk', 'topic', 'entity')),
  target_id TEXT NOT NULL,
  sort_key TEXT,
  annotation TEXT,
  source TEXT NOT NULL CHECK (source IN ('manual', 'classifier', 'import')),
  review_status TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN ('candidate', 'reviewed', 'rejected', 'superseded')),
  created_at TEXT NOT NULL,
  UNIQUE (collection_id, target_type, target_id)
);

CREATE TABLE IF NOT EXISTS facet_counts (
  facet_count_id TEXT PRIMARY KEY,
  facet_name TEXT NOT NULL,
  facet_value TEXT NOT NULL,
  route_scope TEXT NOT NULL DEFAULT 'global',
  result_count INTEGER NOT NULL,
  generated_at TEXT NOT NULL,
  source_batch_id TEXT REFERENCES import_batches(batch_id),
  UNIQUE (facet_name, facet_value, route_scope, source_batch_id)
);

CREATE TABLE IF NOT EXISTS site_exports (
  site_export_id TEXT PRIMARY KEY,
  export_type TEXT NOT NULL CHECK (export_type IN ('sitemap', 'llms_txt', 'robots_txt', 'record_html', 'record_md', 'record_txt', 'record_json', 'chunk_index', 'facet_snapshot')),
  route TEXT,
  object_id TEXT REFERENCES artifact_objects(object_id),
  generated_at TEXT NOT NULL,
  source_batch_id TEXT REFERENCES import_batches(batch_id),
  sha256 TEXT,
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS review_decisions (
  review_decision_id TEXT PRIMARY KEY,
  target_type TEXT NOT NULL CHECK (target_type IN ('document', 'page', 'page_text', 'classification', 'image_description', 'topic_link', 'entity_mention', 'document_link', 'collection_item')),
  target_id TEXT NOT NULL,
  decision TEXT NOT NULL CHECK (decision IN ('approve', 'reject', 'revise', 'merge', 'promote_quote_safe', 'demote_quote_safe')),
  reviewer TEXT,
  reviewed_at TEXT NOT NULL,
  notes TEXT,
  raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_documents_request_number ON documents(request_number);
CREATE INDEX IF NOT EXISTS idx_documents_sort_date ON documents(sort_date);
-- Date-order keys for the Worker's legacy catalogue (migration 2026-10-13); the expression
-- must stay byte-identical to SORT_DATE_KEY in cloudflare/foipop-public-worker/src/index.ts.
CREATE INDEX IF NOT EXISTS idx_documents_sort_key_desc ON documents(((CASE WHEN sort_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]*' THEN substr(sort_date,7,4)||'-'||substr(sort_date,1,2)||'-'||substr(sort_date,4,2) WHEN sort_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' THEN substr(sort_date,1,10) END) IS NULL) ASC, (CASE WHEN sort_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]*' THEN substr(sort_date,7,4)||'-'||substr(sort_date,1,2)||'-'||substr(sort_date,4,2) WHEN sort_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' THEN substr(sort_date,1,10) END) DESC, asset_id ASC);
CREATE INDEX IF NOT EXISTS idx_documents_sort_key_asc ON documents(((CASE WHEN sort_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]*' THEN substr(sort_date,7,4)||'-'||substr(sort_date,1,2)||'-'||substr(sort_date,4,2) WHEN sort_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' THEN substr(sort_date,1,10) END) IS NULL) ASC, (CASE WHEN sort_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]*' THEN substr(sort_date,7,4)||'-'||substr(sort_date,1,2)||'-'||substr(sort_date,4,2) WHEN sort_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' THEN substr(sort_date,1,10) END) ASC, asset_id ASC);
CREATE INDEX IF NOT EXISTS idx_documents_org ON documents(organization_id);
CREATE INDEX IF NOT EXISTS idx_documents_public ON documents(public_status, source_family);
CREATE INDEX IF NOT EXISTS idx_documents_public_sort ON documents(public_status, sort_date, asset_id);

CREATE INDEX IF NOT EXISTS idx_pages_document_page ON pages(document_id, page_number);
CREATE INDEX IF NOT EXISTS idx_pages_quality ON pages(page_type, layout_risk, ocr_quality);
CREATE INDEX IF NOT EXISTS idx_pages_flags ON pages(needs_vision_pass, has_figure);
CREATE INDEX IF NOT EXISTS idx_pages_cleanup ON pages(cleanup_status, cleanup_priority);

CREATE INDEX IF NOT EXISTS idx_page_text_layers_page ON page_text_layers(page_id, layer_type, review_status);
CREATE INDEX IF NOT EXISTS idx_page_classifications_page ON page_classifications(page_id, is_current, review_status);
CREATE INDEX IF NOT EXISTS idx_image_descriptions_page ON image_descriptions(page_id, is_current, review_status);
CREATE INDEX IF NOT EXISTS idx_region_representations_page ON region_representations(page_id, representation_mode, representation_status);
CREATE INDEX IF NOT EXISTS idx_region_representations_region ON region_representations(region_id, artifact_kind);
CREATE INDEX IF NOT EXISTS idx_table_artifacts_region ON table_artifacts(region_id, table_kind);
CREATE INDEX IF NOT EXISTS idx_table_columns_table ON table_columns(table_artifact_id, column_index);
CREATE INDEX IF NOT EXISTS idx_table_rows_table ON table_rows(table_artifact_id, row_index);
CREATE INDEX IF NOT EXISTS idx_table_cells_table ON table_cells(table_artifact_id, row_index, column_index);
CREATE INDEX IF NOT EXISTS idx_chart_artifacts_region ON chart_artifacts(region_id, chart_type);
CREATE INDEX IF NOT EXISTS idx_chart_axes_chart ON chart_axes(chart_artifact_id, axis_role);
CREATE INDEX IF NOT EXISTS idx_chart_series_chart ON chart_series(chart_artifact_id, series_index);
CREATE INDEX IF NOT EXISTS idx_chart_datapoints_series ON chart_datapoints(chart_series_id, datapoint_index);
CREATE INDEX IF NOT EXISTS idx_diagram_artifacts_region ON diagram_artifacts(region_id, diagram_type);
CREATE INDEX IF NOT EXISTS idx_diagram_nodes_diagram ON diagram_nodes(diagram_artifact_id, node_key);
CREATE INDEX IF NOT EXISTS idx_diagram_edges_diagram ON diagram_edges(diagram_artifact_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_visual_evidence_crops_page ON visual_evidence_crops(page_id, crop_kind);
CREATE INDEX IF NOT EXISTS idx_visual_evidence_crops_region ON visual_evidence_crops(region_id, crop_kind);
CREATE INDEX IF NOT EXISTS idx_cleanup_queue_status ON cleanup_queue(status, priority);

CREATE INDEX IF NOT EXISTS idx_search_chunks_document ON search_chunks(document_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_search_chunks_page ON search_chunks(page_id);
CREATE INDEX IF NOT EXISTS idx_search_chunks_filters ON search_chunks(text_source, confidence_bucket, needs_vision_pass);
CREATE INDEX IF NOT EXISTS idx_search_chunks_public_filters ON search_chunks(needs_vision_pass, confidence_bucket, document_id);

CREATE INDEX IF NOT EXISTS idx_topic_links_target ON topic_links(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_entity_mentions_target ON entity_mentions(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_document_links_from ON document_links(from_document_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_document_links_to ON document_links(to_document_id, relation_type);
CREATE INDEX IF NOT EXISTS idx_collection_items_target ON collection_items(target_type, target_id);
CREATE INDEX IF NOT EXISTS idx_site_exports_route_type ON site_exports(route, export_type);
