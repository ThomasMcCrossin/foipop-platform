PRAGMA foreign_keys = ON;

INSERT OR REPLACE INTO schema_info (key, value)
VALUES ('foipop_structured_redaction_schema', '2026-07-05');

-- Canonical ledger entry for the generalized six-lane importer. Keep the
-- legacy redaction key above so already-migrated databases remain auditable.
INSERT OR REPLACE INTO schema_info (key, value)
VALUES ('foipop_structured_artifact_schema', '2026-07-13');

CREATE TABLE IF NOT EXISTS foipop_structured_artifact_runs (
    structured_run_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL
        CHECK (lane IN ('table', 'chart', 'diagram', 'image', 'redaction', 'mixed')),
    model_run_id TEXT,
    tool_name TEXT NOT NULL,
    tool_version TEXT,
    manifest_uri TEXT NOT NULL,
    manifest_sha256 TEXT,
    output_uri TEXT,
    output_sha256 TEXT,
    schema_name TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('dry_run', 'complete', 'failed', 'superseded', 'rejected')),
    row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    created_at TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_region_bboxes (
    bbox_id TEXT PRIMARY KEY,
    page_id TEXT NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    region_id TEXT REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    source_image_uri TEXT,
    source_image_sha256 TEXT,
    coordinate_space TEXT NOT NULL
        CHECK (coordinate_space IN ('pixel', 'normalized', 'pdf_points', 'crop_pixel')),
    x REAL NOT NULL,
    y REAL NOT NULL,
    width REAL NOT NULL CHECK (width >= 0),
    height REAL NOT NULL CHECK (height >= 0),
    rotation_degrees REAL NOT NULL DEFAULT 0,
    parent_bbox_id TEXT REFERENCES foipop_region_bboxes(bbox_id) ON DELETE SET NULL,
    bbox_source TEXT NOT NULL
        CHECK (bbox_source IN ('manifest', 'page_region', 'tool', 'ocr_word', 'vision', 'manual_override', 'derived_crop')),
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
    provenance_json TEXT NOT NULL DEFAULT '{}',
    raw_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS foipop_structured_artifacts (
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

CREATE TABLE IF NOT EXISTS foipop_redaction_artifacts (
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


CREATE TABLE IF NOT EXISTS foipop_public_projection_gates (
    projection_gate_id TEXT PRIMARY KEY,
    structured_artifact_id TEXT NOT NULL
        REFERENCES foipop_structured_artifacts(structured_artifact_id) ON DELETE CASCADE,
    region_representation_id TEXT REFERENCES foipop_region_representations(region_representation_id) ON DELETE SET NULL,
    gate_version TEXT NOT NULL,
    requested_mode TEXT NOT NULL,
    decision TEXT NOT NULL
        CHECK (decision IN ('allow_public', 'allow_public_with_warnings', 'metadata_only', 'needs_context', 'reject', 'hard_hold')),
    decision_reasons_json TEXT NOT NULL DEFAULT '[]',
    bbox_provenance_satisfied INTEGER NOT NULL DEFAULT 0 CHECK (bbox_provenance_satisfied IN (0, 1)),
    asset_derivatives_satisfied INTEGER NOT NULL DEFAULT 0 CHECK (asset_derivatives_satisfied IN (0, 1)),
    official_source_link_present INTEGER NOT NULL DEFAULT 0 CHECK (official_source_link_present IN (0, 1)),
    created_at TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_foipop_region_bboxes_region
ON foipop_region_bboxes (region_id, page_id);

CREATE INDEX IF NOT EXISTS idx_foipop_structured_artifacts_region
ON foipop_structured_artifacts (artifact_kind, region_id, artifact_status);
