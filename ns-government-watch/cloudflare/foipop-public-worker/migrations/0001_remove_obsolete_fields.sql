-- Migration 0001 (repaired 2026-10-05, NS-FOI issue #13): remove obsolete
-- quote-safety fields from the public D1 projection.
--
-- Repairs against the 2026-08-27 draft (schema audit):
--   1. Runs under D1's always-on foreign_keys. It contains no PRAGMA at all:
--      every affected table is first renamed to <table>__mig_20260827 (which
--      rewrites dependent FK clauses consistently while no data disappears),
--      then recreated under its original name, copied, and only afterwards
--      is the old renamed table dropped, children before parents. Old-table
--      drops can only cascade into rows already copied above. This is what
--      the draft got wrong: dropping the old documents table first
--      cascade-deleted pages, and it would have cascade-deleted
--      page_quality_features, image_descriptions, cleanup_queue and
--      document_links, which the draft never rebuilt (all four are rebuilt
--      here).
--   2. No warning value is destroyed. The draft's UPDATE ... SET
--      public_warning = 'none' and promote/demote_quote_safe -> 'revise'
--      statements are removed. Legacy public_warning and review decision
--      values stay in their columns; the CHECK domains below are extended
--      losslessly to admit them (same extension in schema/public_d1.sql).
--   3. Every removed column value is retained before the old tables drop, in
--      per-table preimage tables migration_20260827_preimage_<table>
--      (row-keyed). Nothing can recreate values that had no preimage; these
--      tables are the data the reversal restores.
--   4. All explicit indexes are recreated after the rebuilds, including the
--      three whose definitions dropped the obsolete quote_safe column.
--
-- Execution facts, stated up front (issue #13 review B1/B2):
--   - This file contains NO BEGIN/COMMIT/SAVEPOINT/PRAGMA: Cloudflare D1
--     rejects transaction-control SQL outright (B1, reproduced with
--     `wrangler d1 migrations apply --local`). D1 supports a restricted
--     PRAGMA subset; this migration needs neither FK disabling nor PRAGMA.
--     D1 wraps each migration batch in its own transaction (wrangler sends
--     the file as one batch plus its d1_migrations bookkeeping row), so the
--     original single-transaction intent is preserved by the engine.
--   - Reversal is EXPLICIT and lives OUTSIDE this auto-applied migrations
--     directory (B2): migrations_reverse/0001_remove_obsolete_fields_revert.sql
--     plus scripts/revert_0001_remove_obsolete_fields_d1.py for a local
--     FK-ON rehearsal, or `wrangler d1 execute DB --remote --file=...` run by
--     the operator. The preimage tables below are the data the reverse
--     restores; a complete reverse drops them afterwards, reclaiming their
--     storage against D1's 10 GB per-database cap.
--   - documents.pages_needing_vision stays by policy, not omission: it is a
--     live operational field (written by import, consumed by the projection
--     and export builders, present in current schemas v1_sqlite.sql and
--     public_d1.sql). Only quote-safety stems are removed.
--   - Volume/limits (R1): on full-size projections the copy statements are
--     large; D1 caps a query at 30 s and the database at 10 GB (preimage
--     tables count against the cap until the reverse drops them). CLOSED by
--     measurement (2026-10-05 remote rehearsal, issue #13): a one-shot
--     `wrangler d1 migrations apply` of this file exceeds the per-request
--     CPU cap (measured 7429 CPU units over its ~38 s batch wall clock) and
--     the one-shot `wrangler d1 execute --file` import path fails with 7009.
--     The rehearsal ran this migration one statement at a time against a
--     receipted scratch database via scripts/remote_d1_rehearsal.py
--     (forward and reverse, full volume, content-compared); one-shot apply
--     to any staging/serving database is unsafe and is refused by the
--     runner's guard (review B6).
-- EXECUTION CONTRACT (issue #13 review B6, measured 2026-10-05): DO NOT
-- execute this file as one raw batch on D1:
--   - the one-shot `wrangler d1 migrations apply` batch exceeded D1's
--     per-request CPU cap at a measured 7429 CPU units over its ~38 s wall
--     clock on the full-volume rehearsal; and
--   - the one-shot `wrangler d1 execute --file` import path fails with error
--     7009 (import-endpoint timeout).
-- The only supported path is the receipted split runner
--   scripts/remote_d1_rehearsal.py (phases: forward-split / reverse-split),
-- which applies these statements verbatim as numbered slices through a
-- content-addressed plan with remote postcondition gates BEFORE drops and
-- BEFORE the version marker.
-- THIS SAFE REHEARSAL SPLIT IS NOT LIVE ADOPTION AUTHORIZATION: rehearsing
-- against a scratch database on the scratch account grants no authorization
-- to run this file, its split form, or any derivative against the serving
-- (foipop-public-staging-...), legacy, or canonical databases. Any live
-- adoption is a separate, explicitly recorded approval.
-- 1. Rename every affected table; dependent FK clauses follow the rename.
ALTER TABLE "documents" RENAME TO "documents__mig_20260827";
ALTER TABLE "pages" RENAME TO "pages__mig_20260827";
ALTER TABLE "page_classifications" RENAME TO "page_classifications__mig_20260827";
ALTER TABLE "page_text_layers" RENAME TO "page_text_layers__mig_20260827";
ALTER TABLE "page_regions" RENAME TO "page_regions__mig_20260827";
ALTER TABLE "region_representations" RENAME TO "region_representations__mig_20260827";
ALTER TABLE "table_artifacts" RENAME TO "table_artifacts__mig_20260827";
ALTER TABLE "table_columns" RENAME TO "table_columns__mig_20260827";
ALTER TABLE "table_rows" RENAME TO "table_rows__mig_20260827";
ALTER TABLE "table_cells" RENAME TO "table_cells__mig_20260827";
ALTER TABLE "chart_artifacts" RENAME TO "chart_artifacts__mig_20260827";
ALTER TABLE "chart_axes" RENAME TO "chart_axes__mig_20260827";
ALTER TABLE "chart_series" RENAME TO "chart_series__mig_20260827";
ALTER TABLE "chart_datapoints" RENAME TO "chart_datapoints__mig_20260827";
ALTER TABLE "diagram_artifacts" RENAME TO "diagram_artifacts__mig_20260827";
ALTER TABLE "diagram_nodes" RENAME TO "diagram_nodes__mig_20260827";
ALTER TABLE "diagram_edges" RENAME TO "diagram_edges__mig_20260827";
ALTER TABLE "visual_evidence_crops" RENAME TO "visual_evidence_crops__mig_20260827";
ALTER TABLE "search_chunks" RENAME TO "search_chunks__mig_20260827";
ALTER TABLE "review_decisions" RENAME TO "review_decisions__mig_20260827";
ALTER TABLE "page_quality_features" RENAME TO "page_quality_features__mig_20260827";
ALTER TABLE "image_descriptions" RENAME TO "image_descriptions__mig_20260827";
ALTER TABLE "cleanup_queue" RENAME TO "cleanup_queue__mig_20260827";
ALTER TABLE "document_links" RENAME TO "document_links__mig_20260827";
-- 2. Recreate tables under their original names (definitions from
--    schema/public_d1.sql, with legacy warning/decision values preserved).
CREATE TABLE "documents"  (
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
CREATE TABLE "pages"  (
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
CREATE TABLE "page_classifications"  (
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
CREATE TABLE "page_text_layers"  (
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
CREATE TABLE "page_regions"  (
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
CREATE TABLE "image_descriptions"  (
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
CREATE TABLE "page_quality_features"  (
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
CREATE TABLE "region_representations"  (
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
CREATE TABLE "table_artifacts"  (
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
CREATE TABLE "table_columns"  (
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
CREATE TABLE "table_rows"  (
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
CREATE TABLE "table_cells"  (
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
CREATE TABLE "chart_artifacts"  (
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
CREATE TABLE "chart_axes"  (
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
CREATE TABLE "chart_series"  (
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
CREATE TABLE "chart_datapoints"  (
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
CREATE TABLE "diagram_artifacts"  (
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
CREATE TABLE "diagram_nodes"  (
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
CREATE TABLE "diagram_edges"  (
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
CREATE TABLE "visual_evidence_crops"  (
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
CREATE TABLE "document_links"  (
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
CREATE TABLE "cleanup_queue"  (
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
CREATE TABLE "search_chunks"  (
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
CREATE TABLE "review_decisions"  (
  review_decision_id TEXT PRIMARY KEY,
  target_type TEXT NOT NULL CHECK (target_type IN ('document', 'page', 'page_text', 'classification', 'image_description', 'topic_link', 'entity_mention', 'document_link', 'collection_item')),
  target_id TEXT NOT NULL,
  decision TEXT NOT NULL CHECK (decision IN ('approve', 'reject', 'revise', 'merge', 'promote_quote_safe', 'demote_quote_safe')),
  reviewer TEXT,
  reviewed_at TEXT NOT NULL,
  notes TEXT,
  raw_json TEXT NOT NULL DEFAULT '{}'
);
-- 3. Copy rows. Legacy warning and decision values are copied verbatim.
INSERT INTO "documents" ("document_id", "source_family", "asset_id", "request_number", "title", "description", "source_type", "domain_category", "organization_id", "decision_maker_raw", "date_complete_received", "date_closed", "publication_date", "sort_date", "official_source_url", "official_pdf_url", "catalog_permalink", "pdf_sha256", "pdf_byte_size", "page_count", "exact_text_page_count", "ocr_page_count", "mean_ocr_confidence", "has_figures", "needs_vision_pass", "pages_needing_vision", "cleanup_status", "public_status", "canonical_route", "markdown_object_id", "text_object_id", "json_object_id", "created_at", "updated_at", "source_batch_id", "raw_json") SELECT "document_id", "source_family", "asset_id", "request_number", "title", "description", "source_type", "domain_category", "organization_id", "decision_maker_raw", "date_complete_received", "date_closed", "publication_date", "sort_date", "official_source_url", "official_pdf_url", "catalog_permalink", "pdf_sha256", "pdf_byte_size", "page_count", "exact_text_page_count", "ocr_page_count", "mean_ocr_confidence", "has_figures", "needs_vision_pass", "pages_needing_vision", "cleanup_status", "public_status", "canonical_route", "markdown_object_id", "text_object_id", "json_object_id", "created_at", "updated_at", "source_batch_id", "raw_json" FROM "documents__mig_20260827";
INSERT INTO "pages" ("page_id", "document_id", "asset_id", "page_number", "text_source_primary", "char_count", "word_count", "mean_conf", "low_conf_word_count", "low_conf_fraction", "has_images", "image_count", "has_figure", "figure_count", "render_failed", "needs_vision_pass", "vision_reasons_json", "page_type", "layout_risk", "ocr_quality", "public_warning", "cleanup_status", "cleanup_priority", "page_image_object_id", "page_json_object_id", "canonical_anchor", "source_batch_id", "updated_at", "raw_json") SELECT "page_id", "document_id", "asset_id", "page_number", "text_source_primary", "char_count", "word_count", "mean_conf", "low_conf_word_count", "low_conf_fraction", "has_images", "image_count", "has_figure", "figure_count", "render_failed", "needs_vision_pass", "vision_reasons_json", "page_type", "layout_risk", "ocr_quality", "public_warning", "cleanup_status", "cleanup_priority", "page_image_object_id", "page_json_object_id", "canonical_anchor", "source_batch_id", "updated_at", "raw_json" FROM "pages__mig_20260827";
INSERT INTO "page_classifications" ("classification_id", "page_id", "model_run_id", "prompt_version", "classifier_version", "page_type", "layout_risk", "ocr_quality", "needs_cleanup", "cleanup_unit", "public_warning", "confidence", "reasons_json", "evidence_json", "uncertainty", "recommended_next_action", "is_current", "review_status", "created_at", "raw_json") SELECT "classification_id", "page_id", "model_run_id", "prompt_version", "classifier_version", "page_type", "layout_risk", "ocr_quality", "needs_cleanup", "cleanup_unit", "public_warning", "confidence", "reasons_json", "evidence_json", "uncertainty", "recommended_next_action", "is_current", "review_status", "created_at", "raw_json" FROM "page_classifications__mig_20260827";
INSERT INTO "page_text_layers" ("page_text_id", "page_id", "layer_type", "text_source", "model_run_id", "text_object_id", "markdown_object_id", "text_sha256", "snippet", "char_count", "word_count", "confidence", "review_status", "created_at", "provenance_json", "raw_json") SELECT "page_text_id", "page_id", "layer_type", "text_source", "model_run_id", "text_object_id", "markdown_object_id", "text_sha256", "snippet", "char_count", "word_count", "confidence", "review_status", "created_at", "provenance_json", "raw_json" FROM "page_text_layers__mig_20260827";
INSERT INTO "page_regions" ("region_id", "page_id", "region_type", "bbox_json", "image_object_id", "text", "description", "extraction_source", "model_run_id", "confidence", "review_status", "raw_json") SELECT "region_id", "page_id", "region_type", "bbox_json", "image_object_id", "text", "description", "extraction_source", "model_run_id", "confidence", "review_status", "raw_json" FROM "page_regions__mig_20260827";
INSERT INTO "image_descriptions" ("image_description_id", "page_id", "region_id", "image_object_id", "model_run_id", "prompt_version", "image_scope", "figure_type", "image_usefulness", "alt_text", "long_description", "visible_text_summary", "organizing_tags_json", "privacy_or_redaction_notes", "needs_focused_vision", "recommended_next_action", "visual_signals_json", "confidence", "is_current", "review_status", "created_at", "raw_json") SELECT "image_description_id", "page_id", "region_id", "image_object_id", "model_run_id", "prompt_version", "image_scope", "figure_type", "image_usefulness", "alt_text", "long_description", "visible_text_summary", "organizing_tags_json", "privacy_or_redaction_notes", "needs_focused_vision", "recommended_next_action", "visual_signals_json", "confidence", "is_current", "review_status", "created_at", "raw_json" FROM "image_descriptions__mig_20260827";
INSERT INTO "page_quality_features" ("feature_id", "page_id", "feature_version", "unknown_word_fraction", "weird_char_fraction", "short_token_fraction", "punctuation_fraction", "numeric_fraction", "repeated_token_score", "line_length_anomaly_score", "image_coverage_fraction", "table_line_score", "form_field_score", "redaction_score", "rotation_guess", "computed_at", "raw_json") SELECT "feature_id", "page_id", "feature_version", "unknown_word_fraction", "weird_char_fraction", "short_token_fraction", "punctuation_fraction", "numeric_fraction", "repeated_token_score", "line_length_anomaly_score", "image_coverage_fraction", "table_line_score", "form_field_score", "redaction_score", "rotation_guess", "computed_at", "raw_json" FROM "page_quality_features__mig_20260827";
INSERT INTO "region_representations" ("region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "representation_mode", "artifact_kind", "representation_status", "title", "summary", "source_bbox_json", "source_text", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "artifact_spec_object_id", "html_object_id", "source_image_object_id", "provenance_json", "raw_json", "created_at", "updated_at") SELECT "region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "representation_mode", "artifact_kind", "representation_status", "title", "summary", "source_bbox_json", "source_text", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "artifact_spec_object_id", "html_object_id", "source_image_object_id", "provenance_json", "raw_json", "created_at", "updated_at" FROM "region_representations__mig_20260827";
INSERT INTO "table_artifacts" ("table_artifact_id", "region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "table_kind", "title", "caption", "row_count", "column_count", "header_row_count", "source_bbox_json", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "provenance_json", "raw_json", "created_at") SELECT "table_artifact_id", "region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "table_kind", "title", "caption", "row_count", "column_count", "header_row_count", "source_bbox_json", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "provenance_json", "raw_json", "created_at" FROM "table_artifacts__mig_20260827";
INSERT INTO "table_columns" ("table_column_id", "table_artifact_id", "column_index", "header_text", "normalized_name", "data_type", "unit", "source_bbox_json", "confidence", "provenance_json", "raw_json") SELECT "table_column_id", "table_artifact_id", "column_index", "header_text", "normalized_name", "data_type", "unit", "source_bbox_json", "confidence", "provenance_json", "raw_json" FROM "table_columns__mig_20260827";
INSERT INTO "table_rows" ("table_row_id", "table_artifact_id", "row_index", "row_role", "label_text", "source_bbox_json", "confidence", "provenance_json", "raw_json") SELECT "table_row_id", "table_artifact_id", "row_index", "row_role", "label_text", "source_bbox_json", "confidence", "provenance_json", "raw_json" FROM "table_rows__mig_20260827";
INSERT INTO "table_cells" ("table_cell_id", "table_artifact_id", "table_row_id", "table_column_id", "row_index", "column_index", "cell_text", "normalized_value", "value_type", "is_redacted", "is_missing", "source_bbox_json", "source_text", "confidence", "source_model_run_id", "source_tool_name", "source_tool_version", "provenance_json", "raw_json") SELECT "table_cell_id", "table_artifact_id", "table_row_id", "table_column_id", "row_index", "column_index", "cell_text", "normalized_value", "value_type", "is_redacted", "is_missing", "source_bbox_json", "source_text", "confidence", "source_model_run_id", "source_tool_name", "source_tool_version", "provenance_json", "raw_json" FROM "table_cells__mig_20260827";
INSERT INTO "chart_artifacts" ("chart_artifact_id", "region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "chart_type", "title", "subtitle", "source_bbox_json", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "provenance_json", "raw_json", "created_at") SELECT "chart_artifact_id", "region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "chart_type", "title", "subtitle", "source_bbox_json", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "provenance_json", "raw_json", "created_at" FROM "chart_artifacts__mig_20260827";
INSERT INTO "chart_axes" ("chart_axis_id", "chart_artifact_id", "axis_role", "label", "unit", "scale_type", "min_value", "max_value", "source_bbox_json", "confidence", "provenance_json", "raw_json") SELECT "chart_axis_id", "chart_artifact_id", "axis_role", "label", "unit", "scale_type", "min_value", "max_value", "source_bbox_json", "confidence", "provenance_json", "raw_json" FROM "chart_axes__mig_20260827";
INSERT INTO "chart_series" ("chart_series_id", "chart_artifact_id", "series_index", "label", "chart_type", "value_axis_id", "category_axis_id", "color", "unit", "source_bbox_json", "confidence", "provenance_json", "raw_json") SELECT "chart_series_id", "chart_artifact_id", "series_index", "label", "chart_type", "value_axis_id", "category_axis_id", "color", "unit", "source_bbox_json", "confidence", "provenance_json", "raw_json" FROM "chart_series__mig_20260827";
INSERT INTO "chart_datapoints" ("chart_datapoint_id", "chart_artifact_id", "chart_series_id", "datapoint_index", "category_label", "x_value", "y_value", "value_text", "value_numeric", "is_estimated", "is_redacted", "source_bbox_json", "source_text", "confidence", "source_model_run_id", "source_tool_name", "source_tool_version", "provenance_json", "raw_json") SELECT "chart_datapoint_id", "chart_artifact_id", "chart_series_id", "datapoint_index", "category_label", "x_value", "y_value", "value_text", "value_numeric", "is_estimated", "is_redacted", "source_bbox_json", "source_text", "confidence", "source_model_run_id", "source_tool_name", "source_tool_version", "provenance_json", "raw_json" FROM "chart_datapoints__mig_20260827";
INSERT INTO "diagram_artifacts" ("diagram_artifact_id", "region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "diagram_type", "title", "render_hint", "source_bbox_json", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "provenance_json", "raw_json", "created_at") SELECT "diagram_artifact_id", "region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "diagram_type", "title", "render_hint", "source_bbox_json", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "provenance_json", "raw_json", "created_at" FROM "diagram_artifacts__mig_20260827";
INSERT INTO "diagram_nodes" ("diagram_node_id", "diagram_artifact_id", "node_key", "label", "role", "unit", "person_name", "node_status", "level", "sort_order", "source_bbox_json", "source_text", "confidence", "source_model_run_id", "source_tool_name", "source_tool_version", "provenance_json", "raw_json") SELECT "diagram_node_id", "diagram_artifact_id", "node_key", "label", "role", "unit", "person_name", "node_status", "level", "sort_order", "source_bbox_json", "source_text", "confidence", "source_model_run_id", "source_tool_name", "source_tool_version", "provenance_json", "raw_json" FROM "diagram_nodes__mig_20260827";
INSERT INTO "diagram_edges" ("diagram_edge_id", "diagram_artifact_id", "from_node_id", "to_node_id", "from_node_key", "to_node_key", "relation_type", "label", "source_bbox_json", "confidence", "source_model_run_id", "source_tool_name", "source_tool_version", "provenance_json", "raw_json") SELECT "diagram_edge_id", "diagram_artifact_id", "from_node_id", "to_node_id", "from_node_key", "to_node_key", "relation_type", "label", "source_bbox_json", "confidence", "source_model_run_id", "source_tool_name", "source_tool_version", "provenance_json", "raw_json" FROM "diagram_edges__mig_20260827";
INSERT INTO "visual_evidence_crops" ("visual_evidence_crop_id", "region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "crop_kind", "source_bbox_json", "crop_applied", "width_px", "height_px", "source_image_uri", "source_image_object_id", "crop_object_id", "avif_object_id", "webp_object_id", "png_object_id", "alt_text", "description", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "provenance_json", "raw_json", "created_at") SELECT "visual_evidence_crop_id", "region_representation_id", "region_id", "page_id", "document_id", "asset_id", "page_number", "crop_kind", "source_bbox_json", "crop_applied", "width_px", "height_px", "source_image_uri", "source_image_object_id", "crop_object_id", "avif_object_id", "webp_object_id", "png_object_id", "alt_text", "description", "confidence", "source_model_run_id", "source_prompt_version", "source_tool_name", "source_tool_version", "provenance_json", "raw_json", "created_at" FROM "visual_evidence_crops__mig_20260827";
INSERT INTO "document_links" ("document_link_id", "from_document_id", "to_document_id", "relation_type", "source", "confidence", "review_status", "created_at") SELECT "document_link_id", "from_document_id", "to_document_id", "relation_type", "source", "confidence", "review_status", "created_at" FROM "document_links__mig_20260827";
INSERT INTO "cleanup_queue" ("cleanup_queue_id", "page_id", "priority", "cleanup_unit", "reasons_json", "status", "assigned_worker", "attempts", "model_run_id", "output_object_id", "locked_at", "completed_at", "error", "created_at") SELECT "cleanup_queue_id", "page_id", "priority", "cleanup_unit", "reasons_json", "status", "assigned_worker", "attempts", "model_run_id", "output_object_id", "locked_at", "completed_at", "error", "created_at" FROM "cleanup_queue__mig_20260827";
INSERT INTO "search_chunks" ("chunk_id", "document_id", "page_id", "page_text_id", "chunk_index", "route", "title", "snippet", "snippet_sha256", "chunk_object_id", "text_source", "confidence_bucket", "page_type", "has_figure", "needs_vision_pass", "public_warning", "topic_tags_json", "entity_tags_json", "updated_at") SELECT "chunk_id", "document_id", "page_id", "page_text_id", "chunk_index", "route", "title", "snippet", "snippet_sha256", "chunk_object_id", "text_source", "confidence_bucket", "page_type", "has_figure", "needs_vision_pass", "public_warning", "topic_tags_json", "entity_tags_json", "updated_at" FROM "search_chunks__mig_20260827";
INSERT INTO "review_decisions" ("review_decision_id", "target_type", "target_id", "decision", "reviewer", "reviewed_at", "notes", "raw_json") SELECT "review_decision_id", "target_type", "target_id", "decision", "reviewer", "reviewed_at", "notes", "raw_json" FROM "review_decisions__mig_20260827";
-- 4. Preimage: retain every removed column value (row-keyed).
CREATE TABLE migration_20260827_preimage_documents AS
  SELECT CAST("document_id" AS TEXT) AS row_key_0, "quote_safe_page_count", "quote_safe_fraction" FROM "documents__mig_20260827";
CREATE TABLE migration_20260827_preimage_pages AS
  SELECT CAST("page_id" AS TEXT) AS row_key_0, "quote_safe" FROM "pages__mig_20260827";
CREATE TABLE migration_20260827_preimage_page_text_layers AS
  SELECT CAST("page_text_id" AS TEXT) AS row_key_0, "quote_safe" FROM "page_text_layers__mig_20260827";
CREATE TABLE migration_20260827_preimage_page_regions AS
  SELECT CAST("region_id" AS TEXT) AS row_key_0, "quote_safe" FROM "page_regions__mig_20260827";
CREATE TABLE migration_20260827_preimage_region_representations AS
  SELECT CAST("region_representation_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "region_representations__mig_20260827";
CREATE TABLE migration_20260827_preimage_table_artifacts AS
  SELECT CAST("table_artifact_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "table_artifacts__mig_20260827";
CREATE TABLE migration_20260827_preimage_table_columns AS
  SELECT CAST("table_column_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "table_columns__mig_20260827";
CREATE TABLE migration_20260827_preimage_table_rows AS
  SELECT CAST("table_row_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "table_rows__mig_20260827";
CREATE TABLE migration_20260827_preimage_table_cells AS
  SELECT CAST("table_cell_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "table_cells__mig_20260827";
CREATE TABLE migration_20260827_preimage_chart_artifacts AS
  SELECT CAST("chart_artifact_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "chart_artifacts__mig_20260827";
CREATE TABLE migration_20260827_preimage_chart_axes AS
  SELECT CAST("chart_axis_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "chart_axes__mig_20260827";
CREATE TABLE migration_20260827_preimage_chart_series AS
  SELECT CAST("chart_series_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "chart_series__mig_20260827";
CREATE TABLE migration_20260827_preimage_chart_datapoints AS
  SELECT CAST("chart_datapoint_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "chart_datapoints__mig_20260827";
CREATE TABLE migration_20260827_preimage_diagram_artifacts AS
  SELECT CAST("diagram_artifact_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "diagram_artifacts__mig_20260827";
CREATE TABLE migration_20260827_preimage_diagram_nodes AS
  SELECT CAST("diagram_node_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "diagram_nodes__mig_20260827";
CREATE TABLE migration_20260827_preimage_diagram_edges AS
  SELECT CAST("diagram_edge_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "diagram_edges__mig_20260827";
CREATE TABLE migration_20260827_preimage_visual_evidence_crops AS
  SELECT CAST("visual_evidence_crop_id" AS TEXT) AS row_key_0, "quote_safe", "quote_safety" FROM "visual_evidence_crops__mig_20260827";
CREATE TABLE migration_20260827_preimage_search_chunks AS
  SELECT CAST("chunk_id" AS TEXT) AS row_key_0, "quote_safe" FROM "search_chunks__mig_20260827";
-- 5. Drop the renamed old tables, children before parents. Any CASCADE
--    from these drops can only touch rows already copied above.
DROP TABLE "review_decisions__mig_20260827";
DROP TABLE "search_chunks__mig_20260827";
DROP TABLE "cleanup_queue__mig_20260827";
DROP TABLE "document_links__mig_20260827";
DROP TABLE "visual_evidence_crops__mig_20260827";
DROP TABLE "diagram_edges__mig_20260827";
DROP TABLE "diagram_nodes__mig_20260827";
DROP TABLE "diagram_artifacts__mig_20260827";
DROP TABLE "chart_datapoints__mig_20260827";
DROP TABLE "chart_series__mig_20260827";
DROP TABLE "chart_axes__mig_20260827";
DROP TABLE "chart_artifacts__mig_20260827";
DROP TABLE "table_cells__mig_20260827";
DROP TABLE "table_rows__mig_20260827";
DROP TABLE "table_columns__mig_20260827";
DROP TABLE "table_artifacts__mig_20260827";
DROP TABLE "region_representations__mig_20260827";
DROP TABLE "page_quality_features__mig_20260827";
DROP TABLE "image_descriptions__mig_20260827";
DROP TABLE "page_regions__mig_20260827";
DROP TABLE "page_text_layers__mig_20260827";
DROP TABLE "page_classifications__mig_20260827";
DROP TABLE "pages__mig_20260827";
DROP TABLE "documents__mig_20260827";
-- 6. Restore the full explicit index set (schema/public_d1.sql).
CREATE INDEX IF NOT EXISTS idx_documents_request_number ON documents(request_number);
CREATE INDEX IF NOT EXISTS idx_documents_sort_date ON documents(sort_date);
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
INSERT OR REPLACE INTO site_schema_info (schema_key, schema_value, updated_at) VALUES ('public_d1_schema_version', '0.6.0', '2026-10-05T00:00:00Z');
