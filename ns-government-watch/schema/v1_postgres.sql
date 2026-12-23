-- NS Government Watch v1 Postgres target schema.
--
-- This is the canonical-store target. SQLite remains the local test/snapshot
-- surface in v1_sqlite.sql.

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;

CREATE TABLE IF NOT EXISTS schema_info (
    key text PRIMARY KEY,
    value text NOT NULL
);

INSERT INTO schema_info (key, value)
VALUES
    ('schema_name', 'ns-government-watch-v1-postgres'),
    ('created_at', '2026-06-15')
ON CONFLICT (key) DO NOTHING;

CREATE TABLE IF NOT EXISTS source_authorities (
    authority_id text PRIMARY KEY,
    name text NOT NULL,
    jurisdiction text NOT NULL,
    base_url text NOT NULL,
    reliability_class text NOT NULL,
    notes text NOT NULL DEFAULT '',
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS source_endpoints (
    endpoint_id text PRIMARY KEY,
    authority_id text NOT NULL REFERENCES source_authorities(authority_id),
    title text NOT NULL,
    url text NOT NULL,
    source_family text NOT NULL,
    endpoint_type text NOT NULL,
    acquisition_method text NOT NULL,
    tool text NOT NULL,
    parser_target text NOT NULL,
    scraper_required boolean NOT NULL,
    priority integer NOT NULL,
    phase integer NOT NULL,
    cadence text NOT NULL,
    primary_keys_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    emits_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    artifacts_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    access_notes text NOT NULL DEFAULT '',
    robots_notes text NOT NULL DEFAULT '',
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS scraper_bundles (
    bundle_id text PRIMARY KEY,
    run_id text NOT NULL UNIQUE,
    site_name text NOT NULL,
    contract_version text NOT NULL,
    phase integer,
    endpoint_id text REFERENCES source_endpoints(endpoint_id),
    job_id text,
    generated_at timestamptz NOT NULL,
    completed_at timestamptz,
    duration_s double precision,
    source_registry_hash text,
    source_registry_path text,
    record_count integer NOT NULL DEFAULT 0,
    document_count integer NOT NULL DEFAULT 0,
    artifact_count integer NOT NULL DEFAULT 0,
    source_span_count integer NOT NULL DEFAULT 0,
    followup_job_count integer NOT NULL DEFAULT 0,
    failure_count integer NOT NULL DEFAULT 0,
    records_ndjson text,
    documents_ndjson text,
    raw_artifacts_ndjson text,
    source_spans_ndjson text,
    followup_jobs_ndjson text,
    failures_ndjson text,
    policy_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    counts_by_record_type_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    manifest_json jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS scraper_records (
    scraper_record_id text PRIMARY KEY,
    source_row_index integer NOT NULL,
    record_id text NOT NULL,
    bundle_id text NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id text NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id text REFERENCES source_authorities(authority_id),
    record_type text NOT NULL,
    source_family text,
    source_key text,
    source_url text,
    canonical_url text,
    artifact_id text,
    document_id text,
    document_version_id text,
    observed_at timestamptz,
    quality_flags_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    source_span_ids_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    payload_json jsonb NOT NULL,
    normalized_status text NOT NULL DEFAULT 'pending'
        CHECK (normalized_status IN ('pending', 'normalized', 'ignored', 'error')),
    normalized_at timestamptz,
    error_summary text,
    raw_json jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS scraper_documents (
    scraper_document_id text PRIMARY KEY,
    bundle_id text NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    document_id text NOT NULL,
    document_version_id text,
    artifact_id text,
    authority_id text REFERENCES source_authorities(authority_id),
    endpoint_id text REFERENCES source_endpoints(endpoint_id),
    source_family text,
    source_key text,
    document_type text NOT NULL,
    title text NOT NULL,
    source_url text,
    canonical_url text,
    observed_at timestamptz,
    content_sha256 text,
    metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    raw_json jsonb NOT NULL,
    UNIQUE (bundle_id, document_id, document_version_id)
);

CREATE TABLE IF NOT EXISTS scraper_source_spans (
    scraper_source_span_id text PRIMARY KEY,
    bundle_id text NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    source_row_index integer NOT NULL,
    span_id text NOT NULL,
    record_id text,
    artifact_id text,
    document_id text,
    selector_type text,
    selector text,
    table_index integer,
    row_index integer,
    link_text text,
    text_snippet text,
    snippet_hash text,
    raw_json jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS scraper_followup_jobs (
    followup_job_id text PRIMARY KEY,
    source_job_id text NOT NULL,
    bundle_id text NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id text,
    phase integer,
    priority integer,
    reason text,
    source_record_id text,
    url text,
    dedupe_key text,
    metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'claimed', 'succeeded', 'failed', 'cancelled', 'superseded')),
    claimed_by text,
    claimed_at timestamptz,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL,
    raw_json jsonb NOT NULL,
    UNIQUE (bundle_id, source_job_id)
);

CREATE TABLE IF NOT EXISTS scraper_failures (
    failure_id text PRIMARY KEY,
    bundle_id text NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id text,
    url text,
    failure_type text NOT NULL,
    retryable boolean NOT NULL DEFAULT false,
    status_code integer,
    message text,
    occurred_at timestamptz,
    raw_json jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_artifacts (
    artifact_id text PRIMARY KEY,
    endpoint_id text REFERENCES source_endpoints(endpoint_id),
    authority_id text REFERENCES source_authorities(authority_id),
    source_url text NOT NULL,
    canonical_url text,
    artifact_type text NOT NULL,
    media_type text,
    fetched_at timestamptz NOT NULL,
    published_at timestamptz,
    http_status integer,
    etag text,
    last_modified text,
    sha256 text NOT NULL UNIQUE,
    byte_size bigint,
    storage_uri text NOT NULL,
    text_storage_uri text,
    parser_status text NOT NULL DEFAULT 'unparsed',
    raw_metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS procurement_source_windows (
    procurement_source_window_id text PRIMARY KEY,
    bundle_id text REFERENCES scraper_bundles(bundle_id) ON DELETE SET NULL,
    endpoint_id text NOT NULL REFERENCES source_endpoints(endpoint_id),
    source_surface text NOT NULL,
    query text,
    status_filter text,
    category_filter text,
    solicitation_type_filter text,
    entity_filter text,
    date_field text,
    date_from date,
    date_to date,
    page_size integer,
    pages_seen integer NOT NULL DEFAULT 0,
    total_records integer,
    completed boolean NOT NULL DEFAULT false,
    blocked boolean NOT NULL DEFAULT false,
    observed_at timestamptz NOT NULL,
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS procurement_reference_snapshots (
    procurement_reference_snapshot_id text PRIMARY KEY,
    bundle_id text REFERENCES scraper_bundles(bundle_id) ON DELETE SET NULL,
    observed_at timestamptz NOT NULL,
    statuses_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    categories_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    solicitation_types_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    procurement_entities_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    unspsc_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS procurement_search_runs (
    procurement_search_run_id text PRIMARY KEY,
    scraper_record_id text UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    procurement_source_window_id text REFERENCES procurement_source_windows(procurement_source_window_id),
    bundle_id text NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id text NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id text REFERENCES source_authorities(authority_id),
    source_url text,
    observed_at timestamptz,
    query text,
    source_surface text,
    match_count integer,
    total_records integer,
    blocked boolean NOT NULL DEFAULT false,
    pagination_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    review_status text NOT NULL DEFAULT 'candidate',
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS procurement_notices (
    procurement_notice_id text PRIMARY KEY,
    scraper_record_id text UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id text NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id text NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id text REFERENCES source_authorities(authority_id),
    source_url text,
    observed_at timestamptz,
    solicitation_number text,
    tender_id text,
    title text,
    description text,
    status text,
    solicitation_type text,
    posted_at timestamptz,
    closing_at timestamptz,
    procurement_entity text,
    end_user_entity text,
    source_surface text,
    record_scope text,
    detail_url text,
    api_detail_url text,
    attachment_count integer,
    matched_terms_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    relevance_score integer NOT NULL DEFAULT 0,
    relevance_category text NOT NULL DEFAULT 'unscored',
    review_status text NOT NULL DEFAULT 'candidate',
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS procurement_awards (
    procurement_award_id text PRIMARY KEY,
    scraper_record_id text UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id text NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id text NOT NULL REFERENCES source_endpoints(endpoint_id),
    authority_id text REFERENCES source_authorities(authority_id),
    source_url text,
    observed_at timestamptz,
    solicitation_number text,
    tender_id text,
    altp_id text,
    title text,
    vendor text,
    award_value text,
    award_amount numeric(14, 2),
    currency text,
    award_date date,
    status text,
    source_surface text,
    record_scope text,
    detail_url text,
    matched_terms_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    bid_records_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    award_records_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    relevance_score integer NOT NULL DEFAULT 0,
    relevance_category text NOT NULL DEFAULT 'unscored',
    review_status text NOT NULL DEFAULT 'candidate',
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS procurement_standing_offers (
    procurement_standing_offer_id text PRIMARY KEY,
    scraper_record_id text UNIQUE REFERENCES scraper_records(scraper_record_id) ON DELETE CASCADE,
    bundle_id text NOT NULL REFERENCES scraper_bundles(bundle_id) ON DELETE CASCADE,
    endpoint_id text NOT NULL REFERENCES source_endpoints(endpoint_id),
    source_url text,
    observed_at timestamptz,
    standing_offer_id text,
    contract_id text,
    contract_name text,
    supplier text,
    effective_date date,
    expiration_date date,
    next_tender_call text,
    unspsc text,
    contact_email text,
    attachment_count integer,
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS procurement_attachments (
    procurement_attachment_id text PRIMARY KEY,
    procurement_notice_id text REFERENCES procurement_notices(procurement_notice_id) ON DELETE CASCADE,
    procurement_standing_offer_id text REFERENCES procurement_standing_offers(procurement_standing_offer_id) ON DELETE CASCADE,
    filename text,
    guid text,
    content_type text,
    source_url text,
    artifact_id text REFERENCES raw_artifacts(artifact_id),
    download_status text NOT NULL DEFAULT 'metadata_only'
        CHECK (download_status IN ('metadata_only', 'queued', 'downloaded', 'failed', 'blocked')),
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS foipop_packages (
    asset_id text PRIMARY KEY,
    request_number text,
    title text,
    decision_maker text,
    date_closed date,
    publication_date date,
    package_url text,
    local_pdf_path text,
    sha256 text,
    page_count integer,
    ocr_status text,
    embedded_text_pages integer,
    ocr_pages integer,
    pages_needing_vision integer,
    needs_vision_pass boolean,
    metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS foipop_pages (
    page_id text PRIMARY KEY,
    asset_id text NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    page_number integer NOT NULL,
    image_path text,
    text_path text,
    mean_conf double precision,
    low_conf_fraction double precision,
    word_count integer,
    has_figure boolean NOT NULL DEFAULT false,
    render_failed boolean NOT NULL DEFAULT false,
    needs_vision_pass boolean NOT NULL DEFAULT false,
    vision_reasons_json jsonb NOT NULL DEFAULT '[]'::jsonb,
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (asset_id, page_number)
);

CREATE TABLE IF NOT EXISTS foipop_page_texts (
    page_text_id text PRIMARY KEY,
    page_id text NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id text NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    text_source text NOT NULL,
    body text NOT NULL,
    confidence_summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    review_status text NOT NULL DEFAULT 'candidate',
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS foipop_page_regions (
    region_id text PRIMARY KEY,
    page_id text NOT NULL REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    asset_id text NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    region_type text NOT NULL,
    bbox_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    text text,
    confidence double precision,
    review_status text NOT NULL DEFAULT 'candidate',
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS foipop_vision_results (
    vision_result_id text PRIMARY KEY,
    page_id text REFERENCES foipop_pages(page_id) ON DELETE CASCADE,
    region_id text REFERENCES foipop_page_regions(region_id) ON DELETE CASCADE,
    asset_id text NOT NULL REFERENCES foipop_packages(asset_id) ON DELETE CASCADE,
    model_label text NOT NULL,
    prompt_version text,
    generated_at timestamptz NOT NULL,
    extracted_text text,
    description text,
    structured_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    review_status text NOT NULL DEFAULT 'candidate',
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS review_decisions (
    review_decision_id text PRIMARY KEY,
    target_type text NOT NULL,
    target_id text NOT NULL,
    decision text NOT NULL,
    reviewer text,
    decided_at timestamptz NOT NULL DEFAULT now(),
    notes text,
    raw_json jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS search_documents (
    search_document_id text PRIMARY KEY,
    target_type text NOT NULL,
    target_id text NOT NULL,
    collection_id text,
    title text NOT NULL,
    body text NOT NULL,
    source_url text,
    metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    search_vector tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(body, '')), 'B')
    ) STORED,
    UNIQUE (target_type, target_id)
);

CREATE INDEX IF NOT EXISTS idx_source_endpoints_authority ON source_endpoints(authority_id);
CREATE INDEX IF NOT EXISTS idx_source_endpoints_phase ON source_endpoints(phase, priority);
CREATE INDEX IF NOT EXISTS idx_scraper_bundles_phase ON scraper_bundles(phase, generated_at);
CREATE INDEX IF NOT EXISTS idx_scraper_records_type ON scraper_records(record_type, endpoint_id);
CREATE INDEX IF NOT EXISTS idx_scraper_records_payload_gin ON scraper_records USING gin (payload_json);
CREATE INDEX IF NOT EXISTS idx_scraper_followup_jobs_claim ON scraper_followup_jobs(status, priority, created_at);
CREATE INDEX IF NOT EXISTS idx_procurement_windows_surface ON procurement_source_windows(source_surface, status_filter, date_from, date_to);
CREATE INDEX IF NOT EXISTS idx_procurement_notices_solicitation ON procurement_notices(solicitation_number, source_surface);
CREATE INDEX IF NOT EXISTS idx_procurement_notices_dates ON procurement_notices(posted_at, closing_at);
CREATE INDEX IF NOT EXISTS idx_procurement_notices_relevance ON procurement_notices(relevance_category, relevance_score);
CREATE INDEX IF NOT EXISTS idx_procurement_notices_title_trgm ON procurement_notices USING gin (title gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_procurement_awards_solicitation ON procurement_awards(solicitation_number, source_surface);
CREATE INDEX IF NOT EXISTS idx_procurement_awards_vendor_trgm ON procurement_awards USING gin (vendor gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_procurement_standing_offers_dates ON procurement_standing_offers(effective_date, expiration_date);
CREATE INDEX IF NOT EXISTS idx_foipop_packages_request ON foipop_packages(request_number);
CREATE INDEX IF NOT EXISTS idx_foipop_packages_dates ON foipop_packages(date_closed, publication_date);
CREATE INDEX IF NOT EXISTS idx_foipop_pages_asset ON foipop_pages(asset_id, page_number);
CREATE INDEX IF NOT EXISTS idx_foipop_pages_vision ON foipop_pages(needs_vision_pass);
CREATE INDEX IF NOT EXISTS idx_foipop_page_texts_page ON foipop_page_texts(page_id, text_source);
CREATE INDEX IF NOT EXISTS idx_foipop_vision_results_page ON foipop_vision_results(page_id, review_status);
CREATE INDEX IF NOT EXISTS idx_search_documents_vector ON search_documents USING gin (search_vector);
CREATE INDEX IF NOT EXISTS idx_search_documents_title_trgm ON search_documents USING gin (title gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_search_documents_metadata ON search_documents USING gin (metadata_json);
