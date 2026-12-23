-- Migration 2026-10-13 (scale-20261013 discovery, review-discovery P1-1): additive
-- expression indexes so the public Worker can list legacy catalogue records in date order
-- without reading every document. `documents.sort_date` is mostly MM/DD/YYYY text; the
-- expression is the Worker's SORT_DATE_KEY (src/index.ts), byte-identical, which turns it
-- into yyyy-mm-dd and leaves unreadable dates NULL (sorted last). One index per direction,
-- because the ORDER BY mixes ASC on the NULL flag with DESC/ASC on the key.
--
-- Target: legacy public D1 (Worker binding DB). Additive only: no table, row or column
-- changes; about 2 x 5,904 index entries. Approved by Tom 2026-10-13 (coordinator relay).
-- Apply with `wrangler d1 execute <db> --remote --file <this file>`, NOT through
-- `wrangler d1 migrations apply` (the Worker migrations_dir holds 0001, which was adopted
-- through the guarded split runner and must never be re-run as a batch).
--
-- Rollback (also additive-safe; the Worker then falls back to full scans, still correct):
--   DROP INDEX IF EXISTS idx_documents_sort_key_desc;
--   DROP INDEX IF EXISTS idx_documents_sort_key_asc;

CREATE INDEX IF NOT EXISTS idx_documents_sort_key_desc ON documents(((CASE WHEN sort_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]*' THEN substr(sort_date,7,4)||'-'||substr(sort_date,1,2)||'-'||substr(sort_date,4,2) WHEN sort_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' THEN substr(sort_date,1,10) END) IS NULL) ASC, (CASE WHEN sort_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]*' THEN substr(sort_date,7,4)||'-'||substr(sort_date,1,2)||'-'||substr(sort_date,4,2) WHEN sort_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' THEN substr(sort_date,1,10) END) DESC, asset_id ASC);
CREATE INDEX IF NOT EXISTS idx_documents_sort_key_asc ON documents(((CASE WHEN sort_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]*' THEN substr(sort_date,7,4)||'-'||substr(sort_date,1,2)||'-'||substr(sort_date,4,2) WHEN sort_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' THEN substr(sort_date,1,10) END) IS NULL) ASC, (CASE WHEN sort_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]*' THEN substr(sort_date,7,4)||'-'||substr(sort_date,1,2)||'-'||substr(sort_date,4,2) WHEN sort_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' THEN substr(sort_date,1,10) END) ASC, asset_id ASC);
