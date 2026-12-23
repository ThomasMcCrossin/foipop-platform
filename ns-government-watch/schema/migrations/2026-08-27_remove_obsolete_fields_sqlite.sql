-- Migration 2026-08-27 (repaired 2026-10-05, issue #13): remove obsolete
-- quote-safety fields from canonical SQLite while preserving every record,
-- every warning value and referential integrity.
--
-- Repairs against the 2026-08-27 draft (schema audit):
--   1. Follow-up foreign keys no longer dangle at deleted *_old parents:
--      the rebuild renames each table and drops the *_old copy with
--      foreign_keys OFF (this driver only ever runs SQLite locally, where
--      FK enforcement may be suspended), so dependent tables' FK clauses
--      keep pointing at the final recreated table names instead of the
--      *_old names. Verified with PRAGMA foreign_key_check at commit.
--   2. Rebuilt tables keep their explicit indexes: idx_foipop_ocr_consensus_spans_page,
--      idx_foipop_redaction_artifacts_region, idx_foipop_text_quality_checks_span and
--      idx_foipop_structured_artifacts_region are recreated after the rebuilds
--      (the draft restored only two of the five dropped indexes).
--   3. Removed data is retained as preimages:
--        migration_20260827_preimage_<table>  – full row copies of tables
--            foipop_redaction_quote_safety_audits and
--            foipop_public_projection_gates before they are removed;
--        migration_20260827_removed_column_values – (table,row,column,value)
--            rows for every dropped legacy column, captured before the drop.
--      A tested reversal lives in revert_2026_08_27_obsolete_fields.py.
--   4. Legacy columns are discovered dynamically from the actual schema
--      (stem match on the retired quote-safety names plus the known
--      non-stem legacy markers), instead of trusting a hardcoded table list,
--      so no obsolete field survives on a real live schema.
--   5. Driver-side July prerequisites check: this migration may only run on
--      databases that already carry the 2026-07-05 consensus/redaction tables.
--   6. Lossless check_type domain: the legacy literal 'agreement_gate' is
--      admitted beside 'engine_agreement' in foipop_text_quality_checks,
--      matching the 2026-07-05 source. The pinned #6 shard-0012 evidence
--      stores 'agreement_gate' on 1,985 rows; the value is preserved verbatim
--      and never rewritten, so the domain stays a superset of the renamed one.
--
-- Apply ONLY through apply_2026_08_27_obsolete_fields.py (guardrailed, local
-- rehearsal copies only). That driver opens the transaction, captures
-- preimages, executes the rebuild blocks below, drops legacy columns/tables,
-- recreates the restored indexes, verifies PRAGMA foreign_key_check, and
-- stamps schema_info. Reversal: revert_2026_08_27_obsolete_fields.py.

-- REBUILD-TABLE: foipop_structured_artifacts
CREATE TABLE foipop_structured_artifacts (
    structured_artifact_id TEXT PRIMARY KEY,
    structured_run_id TEXT NOT NULL
        REFERENCES foipop_structured_artifact_runs(structured_run_id) ON DELETE CASCADE,
    region_id TEXT REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    artifact_kind TEXT NOT NULL
        CHECK (artifact_kind IN ('table', 'chart', 'diagram', 'image', 'redaction', 'mixed', 'source_only')),
    artifact_status TEXT NOT NULL
        CHECK (artifact_status IN ('candidate', 'needs_context', 'needs_tooling', 'promotable', 'promoted', 'rejected', 'superseded', 'hard_hold')),
    source_bbox_id TEXT REFERENCES foipop_region_bboxes(bbox_id) ON DELETE SET NULL,
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    quality_flags_json TEXT NOT NULL DEFAULT '[]',
    raw_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
-- REBUILD-TABLE: foipop_redaction_artifacts
CREATE TABLE foipop_redaction_artifacts (
    redaction_artifact_id TEXT PRIMARY KEY,
    structured_artifact_id TEXT NOT NULL
        REFERENCES foipop_structured_artifacts(structured_artifact_id) ON DELETE CASCADE,
    region_id TEXT NOT NULL REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    source_bbox_id TEXT REFERENCES foipop_region_bboxes(bbox_id) ON DELETE SET NULL,
    redaction_kind TEXT NOT NULL
        CHECK (redaction_kind IN ('black_box', 'whiteout', 'withheld_page', 'not_responsive', 'inline_mask', 'outlined_box', 'unknown')),
    visible_marker_text TEXT,
    public_placeholder TEXT NOT NULL,
    placeholder_basis TEXT NOT NULL
        CHECK (placeholder_basis IN ('visible_exemption_code', 'visible_not_responsive', 'deterministic_redacted', 'source_text_placeholder', 'unknown')),
    exemption_codes_json TEXT NOT NULL DEFAULT '[]',
    adjacent_text_before TEXT,
    adjacent_text_after TEXT,
    adjacency_uncertainty INTEGER NOT NULL DEFAULT 0 CHECK (adjacency_uncertainty IN (0, 1)),
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}'
);
-- REBUILD-TABLE: foipop_ocr_consensus_spans
CREATE TABLE foipop_ocr_consensus_spans (
    consensus_span_id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    span_id TEXT NOT NULL,
    span_type TEXT NOT NULL
        CHECK (span_type IN ('page', 'paragraph', 'line', 'word', 'character', 'table_cell')),
    parent_consensus_span_id TEXT REFERENCES foipop_ocr_consensus_spans(consensus_span_id) ON DELETE SET NULL,
    table_artifact_id TEXT REFERENCES foipop_table_artifacts(table_artifact_id) ON DELETE SET NULL,
    table_cell_id TEXT REFERENCES foipop_table_cells(table_cell_id) ON DELETE SET NULL,
    display_text TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    original_candidate_variants_json TEXT NOT NULL DEFAULT '[]',
    candidate_text_ids_json TEXT NOT NULL DEFAULT '[]',
    candidate_run_ids_json TEXT NOT NULL DEFAULT '[]',
    candidate_count INTEGER NOT NULL DEFAULT 0 CHECK (candidate_count >= 0),
    independent_engine_count INTEGER NOT NULL DEFAULT 0 CHECK (independent_engine_count >= 0),
    agreement_score REAL NOT NULL CHECK (agreement_score >= 0 AND agreement_score <= 1),
    disagreement_reason TEXT,
    bbox_json TEXT,
    source_image_uri TEXT,
    source_image_sha256 TEXT,
    public_warning TEXT NOT NULL DEFAULT 'none'
        CHECK (public_warning IN ('none', 'visual_check_needed', 'layout_may_be_lost', 'uncertain_span')),
    review_status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (review_status IN ('candidate', 'current', 'reviewed', 'rejected', 'superseded')),
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT,
    UNIQUE (page_id, span_id)
);
-- REBUILD-TABLE: foipop_text_quality_checks
CREATE TABLE foipop_text_quality_checks (
    text_quality_check_id TEXT PRIMARY KEY,
    consensus_span_id TEXT NOT NULL REFERENCES foipop_ocr_consensus_spans(consensus_span_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    check_type TEXT NOT NULL
        CHECK (check_type IN ('unknown_word', 'grammar_anomaly', 'weird_character', 'mojibake', 'line_break_damage', 'repeated_token', 'suspicious_number', 'date_anomaly', 'address_anomaly', 'phone_anomaly', 'email_anomaly', 'redaction_adjacent_uncertainty', 'noise_score', 'agreement_gate', 'engine_agreement', 'custom_dictionary', 'other')),
    check_status TEXT NOT NULL CHECK (check_status IN ('pass', 'warn', 'fail', 'not_run')),
    severity TEXT NOT NULL DEFAULT 'info' CHECK (severity IN ('info', 'low', 'medium', 'high')),
    checked_text TEXT,
    tool_name TEXT NOT NULL,
    tool_version TEXT,
    tool_config_json TEXT NOT NULL DEFAULT '{}',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
-- REBUILD-TABLE: foipop_text_span_annotations
CREATE TABLE foipop_text_span_annotations (
    text_span_annotation_id TEXT PRIMARY KEY,
    consensus_span_id TEXT NOT NULL REFERENCES foipop_ocr_consensus_spans(consensus_span_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    annotation_type TEXT NOT NULL
        CHECK (annotation_type IN ('preserved_original_spelling', 'ocr_uncertain', 'ocr_consensus_verified', 'vision_assisted_verified', 'source_confirmed', 'redaction_placeholder', 'quality_warning', 'other')),
    annotation_text TEXT,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
-- RUNTIME_LEGACY_REMOVALS
-- The driver also removes (with preimage): legacy tables
-- foipop_redaction_quote_safety_audits and foipop_public_projection_gates,
-- plus any table column matching the retired quote-safety stems.
-- RESTORE-INDEX
CREATE INDEX IF NOT EXISTS idx_foipop_pages_vision ON foipop_pages(needs_vision_pass);
CREATE INDEX IF NOT EXISTS idx_foipop_search_chunks_filters ON foipop_search_chunks(text_source, confidence_bucket, needs_vision_pass);
CREATE INDEX IF NOT EXISTS idx_foipop_ocr_consensus_spans_page ON foipop_ocr_consensus_spans(page_id, span_type);
CREATE INDEX IF NOT EXISTS idx_foipop_redaction_artifacts_region ON foipop_redaction_artifacts(region_id, redaction_kind);
CREATE INDEX IF NOT EXISTS idx_foipop_text_quality_checks_span ON foipop_text_quality_checks(consensus_span_id, check_status);
CREATE INDEX IF NOT EXISTS idx_foipop_structured_artifacts_region ON foipop_structured_artifacts(artifact_kind, region_id, artifact_status);
INSERT OR REPLACE INTO schema_info (key, value) VALUES ('foipop_obsolete_fields_removed', '2026-08-27');