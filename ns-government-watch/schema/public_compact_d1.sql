-- foipop.compact-store/v2. New database only; never apply over legacy or compact v1 D1.
PRAGMA foreign_keys = ON;
CREATE TABLE site_schema_info (schema_key TEXT PRIMARY KEY, schema_value TEXT NOT NULL);
INSERT INTO site_schema_info VALUES ('public_d1_schema_version', 'foipop.compact-store/v2');

CREATE TABLE public_releases (
  release_id TEXT PRIMARY KEY,
  schema_sha256 TEXT NOT NULL,
  input_generation_sha256 TEXT NOT NULL,
  sealed_payload_sha256 TEXT NOT NULL UNIQUE,
  manifest_key TEXT NOT NULL,
  manifest_sha256 TEXT NOT NULL,
  sentinel_key TEXT NOT NULL,
  sentinel_sha256 TEXT NOT NULL,
  manifest_json TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('sealed','verified','active','superseded','failed')),
  created_at TEXT NOT NULL
);
CREATE TABLE record_search_sets (
  record_id TEXT NOT NULL,
  search_version TEXT NOT NULL,
  contract TEXT NOT NULL,
  segment_count INTEGER NOT NULL CHECK (segment_count >= 0),
  PRIMARY KEY (record_id, search_version)
);
CREATE TABLE records (
  record_id TEXT NOT NULL,
  artifact_version TEXT NOT NULL,
  title TEXT NOT NULL,
  request_number TEXT NOT NULL,
  organization TEXT NOT NULL,
  published_date TEXT NOT NULL,
  official_source_url TEXT,
  official_pdf_url TEXT,
  quality_json TEXT NOT NULL,
  search_version TEXT NOT NULL,
  record_hash TEXT NOT NULL,
  artifact_manifest_key TEXT NOT NULL,
  artifact_manifest_sha256 TEXT NOT NULL,
  PRIMARY KEY (record_id, artifact_version),
  FOREIGN KEY (record_id, search_version) REFERENCES record_search_sets(record_id, search_version)
);
CREATE TABLE release_records (
  release_id TEXT NOT NULL REFERENCES public_releases(release_id),
  record_id TEXT NOT NULL,
  artifact_version TEXT NOT NULL,
  PRIMARY KEY (release_id, record_id),
  FOREIGN KEY (record_id, artifact_version) REFERENCES records(record_id, artifact_version)
);
CREATE TABLE record_search_segments (
  id INTEGER PRIMARY KEY CHECK (id BETWEEN 0 AND 4503599627370495),
  record_id TEXT NOT NULL,
  search_version TEXT NOT NULL,
  ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
  first_block_id TEXT NOT NULL,
  last_block_id TEXT NOT NULL,
  content_layer TEXT NOT NULL CHECK (content_layer IN ('metadata','mixed','source','derived','enhancement')),
  anchor_map_json TEXT NOT NULL CHECK (length(CAST(anchor_map_json AS BLOB)) <= 40000),
  body TEXT NOT NULL CHECK (length(CAST(body AS BLOB)) BETWEEN 1 AND 32768),
  text_sha256 TEXT NOT NULL,
  UNIQUE (record_id, search_version, ordinal),
  FOREIGN KEY (record_id, search_version) REFERENCES record_search_sets(record_id, search_version)
);
CREATE VIRTUAL TABLE record_search_fts USING fts5(
  body, content='record_search_segments', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER record_search_ai AFTER INSERT ON record_search_segments BEGIN
  INSERT INTO record_search_fts(rowid,body) VALUES (new.id,new.body);
END;
CREATE TRIGGER record_search_ad AFTER DELETE ON record_search_segments BEGIN
  INSERT INTO record_search_fts(record_search_fts,rowid,body) VALUES ('delete',old.id,old.body);
END;
CREATE TRIGGER record_search_au AFTER UPDATE ON record_search_segments BEGIN
  INSERT INTO record_search_fts(record_search_fts,rowid,body) VALUES ('delete',old.id,old.body);
  INSERT INTO record_search_fts(rowid,body) VALUES (new.id,new.body);
END;
CREATE TABLE record_facets (
  record_id TEXT NOT NULL,
  artifact_version TEXT NOT NULL,
  facet TEXT NOT NULL,
  value TEXT NOT NULL,
  PRIMARY KEY (record_id, artifact_version, facet, value),
  FOREIGN KEY (record_id, artifact_version) REFERENCES records(record_id, artifact_version)
);
CREATE INDEX record_facets_lookup ON record_facets(facet,value,record_id,artifact_version);

-- Same lease / readiness / receipt API as verify_foipop_public_release.py.
CREATE TABLE public_release_state (
  state_key INTEGER PRIMARY KEY CHECK (state_key = 1),
  active_release_id TEXT NOT NULL REFERENCES public_releases(release_id),
  prior_release_id TEXT REFERENCES public_releases(release_id),
  worker_deployment_id TEXT NOT NULL,
  activation_receipt_id TEXT NOT NULL UNIQUE REFERENCES public_release_receipts(receipt_id),
  activated_at TEXT NOT NULL
);
CREATE TABLE public_release_leases (
  lease_id TEXT PRIMARY KEY, holder TEXT NOT NULL,
  release_id TEXT NOT NULL REFERENCES public_releases(release_id),
  token_sha256 TEXT NOT NULL UNIQUE, acquired_at TEXT NOT NULL, expires_at TEXT NOT NULL,
  released_at TEXT, status TEXT NOT NULL CHECK (status IN ('active','released','expired'))
);
CREATE UNIQUE INDEX public_release_one_active_lease ON public_release_leases(status) WHERE status='active';
CREATE TABLE public_release_receipts (
  receipt_id TEXT PRIMARY KEY, release_id TEXT NOT NULL REFERENCES public_releases(release_id),
  prior_release_id TEXT REFERENCES public_releases(release_id), worker_deployment_id TEXT NOT NULL,
  sealed_payload_sha256 TEXT NOT NULL, action TEXT NOT NULL CHECK (action IN ('activate','rollback')),
  created_at TEXT NOT NULL, deployment_evidence_sha256 TEXT NOT NULL, verification_sha256 TEXT NOT NULL,
  prior_receipt_sha256 TEXT, receipt_sha256 TEXT NOT NULL UNIQUE, raw_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE public_release_verifications (
  verification_id TEXT PRIMARY KEY, release_id TEXT NOT NULL REFERENCES public_releases(release_id),
  worker_deployment_id TEXT NOT NULL, deployment_evidence_sha256 TEXT NOT NULL,
  verification_sha256 TEXT NOT NULL UNIQUE, verified_at TEXT NOT NULL, evidence_json TEXT NOT NULL,
  UNIQUE (release_id,worker_deployment_id,deployment_evidence_sha256)
);
CREATE TRIGGER public_release_receipts_no_update BEFORE UPDATE ON public_release_receipts BEGIN
  SELECT RAISE(ABORT,'public release receipts are immutable'); END;
CREATE TRIGGER public_release_receipts_no_delete BEFORE DELETE ON public_release_receipts BEGIN
  SELECT RAISE(ABORT,'public release receipts are append-only'); END;
CREATE TRIGGER public_release_verifications_no_update BEFORE UPDATE ON public_release_verifications BEGIN
  SELECT RAISE(ABORT,'public release verifications are immutable'); END;
CREATE TRIGGER public_release_verifications_no_delete BEFORE DELETE ON public_release_verifications BEGIN
  SELECT RAISE(ABORT,'public release verifications are append-only'); END;
CREATE TRIGGER public_release_lease_guard BEFORE UPDATE ON public_release_leases
WHEN NEW.lease_id != OLD.lease_id OR NEW.holder != OLD.holder OR NEW.release_id != OLD.release_id
 OR NEW.token_sha256 != OLD.token_sha256 OR NEW.acquired_at != OLD.acquired_at
 OR OLD.status != 'active' OR NEW.status NOT IN ('active','released','expired')
BEGIN SELECT RAISE(ABORT,'invalid public release lease transition'); END;

CREATE VIEW active_records AS SELECT r.* FROM records r
 JOIN release_records m USING(record_id,artifact_version)
 JOIN public_release_state s ON s.active_release_id=m.release_id AND s.state_key=1;
CREATE VIEW active_record_search_segments AS SELECT t.* FROM record_search_segments t
 JOIN active_records r USING(record_id,search_version);
CREATE VIEW active_record_facets AS SELECT f.* FROM record_facets f
 JOIN active_records r USING(record_id,artifact_version);
CREATE VIEW facet_counts AS SELECT facet,value,count(DISTINCT record_id) AS record_count
 FROM active_record_facets GROUP BY facet,value;

-- foipop.compact-layout/v1, added 2026-10-13 (additive only: new tables, no ALTER, no
-- rewrite of an existing row). A release with a release_layouts row stores membership as a
-- delta chain and keeps presentation identity (rendered bytes, CSS, renderer) in an R2
-- presentation index, so D1 changes only when D1-visible content changes. A release
-- without a layout row keeps the original release_records semantics.
-- membership_lineage_json is the ordered list of releases whose release_membership rows
-- form this release's membership: a record's version is the row from the LAST listed
-- release that has one. It ends at this release only when the release changed membership;
-- a presentation-only release reuses its base lineage unchanged.
CREATE TABLE release_layouts (
  release_id TEXT PRIMARY KEY REFERENCES public_releases(release_id),
  layout_schema TEXT NOT NULL CHECK (layout_schema = 'foipop.compact-layout/v1'),
  membership_base_release_id TEXT,
  membership_lineage_json TEXT NOT NULL CHECK (length(membership_lineage_json) BETWEEN 2 AND 16384),
  membership_change_count INTEGER NOT NULL CHECK (membership_change_count >= 0),
  member_count INTEGER NOT NULL CHECK (member_count > 0),
  membership_sha256 TEXT NOT NULL,
  presentation_index_key TEXT NOT NULL,
  presentation_index_sha256 TEXT NOT NULL
) WITHOUT ROWID;
-- WITHOUT ROWID: one B-tree write per membership row (the PK is the table), not two.
CREATE TABLE release_membership (
  release_id TEXT NOT NULL REFERENCES public_releases(release_id),
  record_id TEXT NOT NULL,
  artifact_version TEXT NOT NULL,
  -- Record first: a record's membership rows are adjacent (one seek per lookup, whatever
  -- the lineage depth), and a membership scan pages by record_id. A level's own rows are
  -- found by scanning; only sealing and verification do that.
  PRIMARY KEY (record_id, release_id),
  FOREIGN KEY (record_id, artifact_version) REFERENCES records(record_id, artifact_version)
) WITHOUT ROWID;
CREATE TRIGGER release_layouts_no_update BEFORE UPDATE ON release_layouts BEGIN
  SELECT RAISE(ABORT,'release layouts are immutable'); END;
CREATE TRIGGER release_layouts_no_delete BEFORE DELETE ON release_layouts BEGIN
  SELECT RAISE(ABORT,'release layouts are append-only'); END;
CREATE TRIGGER release_membership_no_update BEFORE UPDATE ON release_membership BEGIN
  SELECT RAISE(ABORT,'release membership is immutable'); END;
CREATE TRIGGER release_membership_no_delete BEFORE DELETE ON release_membership BEGIN
  SELECT RAISE(ABORT,'release membership is append-only'); END;
-- Seal on INSERT too (review 2026-10-13, P1-1). Import writes a release's membership rows
-- first and its layout row last, so a level is open only until its layout row exists. A
-- layout row may only seal a release that has no legacy membership and was never verified
-- or receipted, with exactly its own change count. (Ancestor levels are not checked here: a
-- chained release is staged alone during a local build. Import verify checks the lineage, and
-- the Worker checks the row against the digest sealed in the release control.)
-- RAISE-only triggers write nothing; their reads are index seeks, except receipts (small).
CREATE TRIGGER release_membership_sealed BEFORE INSERT ON release_membership
WHEN EXISTS (SELECT 1 FROM release_layouts WHERE release_id = NEW.release_id)
  OR EXISTS (SELECT 1 FROM release_records WHERE release_id = NEW.release_id)
BEGIN SELECT RAISE(ABORT,'release membership level is sealed'); END;
CREATE TRIGGER release_layouts_sealed BEFORE INSERT ON release_layouts
WHEN EXISTS (SELECT 1 FROM release_records WHERE release_id = NEW.release_id)
  OR EXISTS (SELECT 1 FROM public_release_verifications WHERE release_id = NEW.release_id)
  OR EXISTS (SELECT 1 FROM public_release_receipts WHERE release_id = NEW.release_id)
  OR (SELECT count(*) FROM release_membership WHERE release_id = NEW.release_id) != NEW.membership_change_count
BEGIN SELECT RAISE(ABORT,'release layout must seal an unpublished release with exactly its own membership rows'); END;
-- Bounded reads (review P2-1): readiness finds a release's leases by seek, and the layout
-- catalogue walks records newest-first through an index with LIMIT instead of sorting all.
CREATE INDEX public_release_leases_release ON public_release_leases(release_id);
CREATE INDEX records_catalogue ON records(published_date DESC, record_id, artifact_version);
CREATE INDEX IF NOT EXISTS records_organization ON records(organization, published_date DESC, record_id, artifact_version);
