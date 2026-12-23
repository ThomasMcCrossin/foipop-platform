PRAGMA foreign_keys = ON;

INSERT OR REPLACE INTO schema_info (key, value)
VALUES ('foipop_ocr_consensus_schema', '2026-07-05');

CREATE TABLE IF NOT EXISTS foipop_ocr_candidate_runs (
    candidate_run_id TEXT PRIMARY KEY,
    run_label TEXT,
    task_name TEXT NOT NULL DEFAULT 'foipop_ocr_candidate_generation',
    engine_name TEXT NOT NULL,
    engine_version TEXT,
    engine_family TEXT NOT NULL
        CHECK (engine_family IN ('source_text', 'tesseract', 'rapidocr', 'easyocr', 'doctr', 'paddleocr', 'surya', 'layoutparser', 'docling', 'markitdown', 'unstructured', 'vision', 'vlm_server', 'other')),
    engine_config_json TEXT NOT NULL DEFAULT '{}',
    command_json TEXT NOT NULL DEFAULT '{}',
    code_version TEXT,
    input_manifest_uri TEXT,
    input_manifest_sha256 TEXT,
    output_uri TEXT,
    output_sha256 TEXT,
    started_at TEXT,
    completed_at TEXT,
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'running', 'complete', 'failed', 'superseded')),
    failure_reason TEXT,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_ocr_candidate_texts (
    candidate_text_id TEXT PRIMARY KEY,
    candidate_run_id TEXT NOT NULL REFERENCES foipop_ocr_candidate_runs(candidate_run_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    span_id TEXT NOT NULL,
    span_type TEXT NOT NULL
        CHECK (span_type IN ('page', 'paragraph', 'line', 'word', 'character', 'table_cell')),
    parent_span_id TEXT,
    table_artifact_id TEXT REFERENCES foipop_table_artifacts(table_artifact_id) ON DELETE SET NULL,
    table_cell_id TEXT REFERENCES foipop_table_cells(table_cell_id) ON DELETE SET NULL,
    candidate_text TEXT NOT NULL,
    normalized_text TEXT NOT NULL,
    confidence REAL,
    bbox_json TEXT,
    source_image_uri TEXT,
    source_image_sha256 TEXT,
    text_order INTEGER,
    engine_confidence_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (candidate_run_id, page_id, span_id)
);

CREATE TABLE IF NOT EXISTS foipop_ocr_consensus_spans (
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

CREATE TABLE IF NOT EXISTS foipop_text_quality_checks (
    text_quality_check_id TEXT PRIMARY KEY,
    consensus_span_id TEXT NOT NULL REFERENCES foipop_ocr_consensus_spans(consensus_span_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    check_type TEXT NOT NULL
        CHECK (check_type IN ('unknown_word', 'grammar_anomaly', 'weird_character', 'mojibake', 'line_break_damage', 'repeated_token', 'suspicious_number', 'date_anomaly', 'address_anomaly', 'phone_anomaly', 'email_anomaly', 'redaction_adjacent_uncertainty', 'noise_score', 'agreement_gate', 'engine_agreement', 'custom_dictionary', 'other')),
    check_status TEXT NOT NULL
        CHECK (check_status IN ('pass', 'warn', 'fail', 'not_run')),
    severity TEXT NOT NULL DEFAULT 'info'
        CHECK (severity IN ('info', 'low', 'medium', 'high')),
    checked_text TEXT,
    tool_name TEXT NOT NULL,
    tool_version TEXT,
    tool_config_json TEXT NOT NULL DEFAULT '{}',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS foipop_text_span_annotations (
    text_span_annotation_id TEXT PRIMARY KEY,
    consensus_span_id TEXT NOT NULL REFERENCES foipop_ocr_consensus_spans(consensus_span_id) ON DELETE CASCADE,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    annotation_type TEXT NOT NULL
        CHECK (annotation_type IN ('preserved_original_spelling', 'ocr_uncertain', 'source_confirmed', 'redaction_placeholder', 'quality_warning', 'other')),
    annotation_text TEXT,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS foipop_targeted_vision_followups (
    targeted_vision_followup_id TEXT PRIMARY KEY,
    consensus_span_id TEXT REFERENCES foipop_ocr_consensus_spans(consensus_span_id) ON DELETE CASCADE,
    text_quality_check_id TEXT REFERENCES foipop_text_quality_checks(text_quality_check_id) ON DELETE SET NULL,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    span_id TEXT NOT NULL,
    span_type TEXT NOT NULL
        CHECK (span_type IN ('page', 'paragraph', 'line', 'word', 'character', 'table_cell')),
    followup_reason TEXT NOT NULL
        CHECK (followup_reason IN ('ocr_disagreement', 'quality_gate_failure', 'handwriting', 'table_cell_ambiguity', 'redaction_adjacent_uncertainty', 'source_image_unusable', 'other')),
    question TEXT NOT NULL,
    surrounding_text TEXT,
    candidate_variants_json TEXT NOT NULL DEFAULT '[]',
    bbox_json TEXT,
    source_image_uri TEXT,
    source_image_sha256 TEXT,
    allowed_decisions_json TEXT NOT NULL DEFAULT '["preserve_original","correct_ocr","promote_verified","keep_uncertain","needs_stronger_vision","source_image_unusable"]',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'in_progress', 'complete', 'failed', 'skipped', 'hard_hold')),
    decision TEXT
        CHECK (decision IS NULL OR decision IN ('preserve_original', 'correct_ocr', 'promote_verified', 'keep_uncertain', 'needs_stronger_vision', 'source_image_unusable')),
    model_run_id TEXT REFERENCES foipop_model_runs(model_run_id) ON DELETE SET NULL,
    prompt_version TEXT REFERENCES foipop_prompt_versions(prompt_version) ON DELETE SET NULL,
    result_json TEXT NOT NULL DEFAULT '{}',
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_foipop_ocr_candidate_texts_page
ON foipop_ocr_candidate_texts (page_id, span_type);

CREATE INDEX IF NOT EXISTS idx_foipop_ocr_consensus_spans_page
ON foipop_ocr_consensus_spans (page_id, span_type);

CREATE INDEX IF NOT EXISTS idx_foipop_text_quality_checks_span
ON foipop_text_quality_checks (consensus_span_id, check_status);

CREATE INDEX IF NOT EXISTS idx_foipop_targeted_vision_followups_status
ON foipop_targeted_vision_followups (status, followup_reason);
