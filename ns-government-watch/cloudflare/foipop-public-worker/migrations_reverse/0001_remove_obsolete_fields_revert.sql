-- Reverse migration for 0001_remove_obsolete_fields (repaired 2026-10-05,
-- NS-FOI issue #13, review blocker B2): restore the pre-2026-08-27 legacy
-- quote-safety shape from the row-keyed preimage tables the forward migration
-- created.
--
-- This file lives in migrations_reverse/, NOT in the auto-applied migrations/
-- directory. It is never applied by `wrangler d1 migrations apply`; an
-- operator runs it deliberately:
--   local rehearsal: python3 scripts/revert_0001_remove_obsolete_fields_d1.py <copy.sqlite> --rehearsal-copy
-- EXECUTION CONTRACT (issue #13 review B6, measured 2026-10-05): DO NOT
-- execute this file as one raw --file import batch on D1: the one-shot
-- import path fails with error 7009 (import-endpoint timeout) on full
-- volumes. The only supported remote path is the receipted split runner
--   scripts/remote_d1_rehearsal.py (phase: reverse-split),
-- which applies these statements verbatim as one-statement slices through a
-- content-addressed plan, and validates every backfilled value in its
-- column through a remote gate BEFORE any preimage table is dropped.
-- THIS SAFE REHEARSAL SPLIT IS NOT LIVE ADOPTION AUTHORIZATION: rehearsing
-- against a scratch database on the scratch account grants no authorization
-- to run this file, its split form, or any derivative against the serving
-- (foipop-public-staging-...), legacy, or canonical databases. Any live
-- adoption is a separate, explicitly recorded approval.
--   live (operator step): wrangler d1 execute DB --remote --file=migrations_reverse/0001_remove_obsolete_fields_revert.sql
--
-- Semantics, per issue #13 review B2 and the D1 constraints:
--   - contains NO BEGIN/COMMIT/SAVEPOINT/PRAGMA (D1 rejects transaction
--     control; `wrangler d1 execute --file` runs the statements as one batch
--     transaction, and the driver verifies row counts, index definitions and
--     foreign_key_check BEFORE committing in local rehearsal);
--   - restores every removed legacy column with its EXACT pre-migration
--     definition (type, NOT NULL, DEFAULT, CHECK domain) and backfills its
--     values from migration_20260827_preimage_<table> keyed on the primary
--     key (row_key_0 = CAST(pk AS TEXT)); rows added after the forward
--     migration keep the DEFAULT, pre-existing rows get their preimage value
--     back verbatim, including NULLs where the old definition allowed them;
--   - re-widens the three indexes 0001 narrowed (idx_pages_flags,
--     idx_search_chunks_filters, idx_search_chunks_public_filters) to their
--     exact pre-migration definitions;
--   - restores the site_schema_info version marker the forward step advanced;
--   - drops the preimage tables and their row-key lookup indexes AFTER the
--     backfill, so a complete reverse leaves the pre-migration shape and
--     reclaims the preimage storage against D1's 10 GB per-database cap
--     (nothing is lost: every preimage value is back in its column first).
--
-- Column order note: ALTER TABLE ADD COLUMN appends; a reversed table has the
-- legacy columns last rather than in their original positions. Data, types,
-- defaults, CHECK domains, keys and FKs are exact; column ORDER is cosmetic
-- and nothing in the platform depends on it.
--
-- Volume/limits: on full-size projections these UPDATEs scan up to ~930 k rows
-- per table; D1 caps a query at 30 s. Rehearse on a scratch database first
-- and split per-table blocks if a single UPDATE times out. The per-table
-- blocks below are independent apart from the final index/version/preimage
-- cleanup and can be executed in separate wrangler invocations safely.

-- documents: re-add legacy column(s) from migration_20260827_preimage_documents
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_documents_rowkey ON migration_20260827_preimage_documents(row_key_0);
ALTER TABLE "documents" ADD COLUMN "quote_safe_page_count" INTEGER NOT NULL DEFAULT 0;
ALTER TABLE "documents" ADD COLUMN "quote_safe_fraction" REAL;
UPDATE "documents" SET
  "quote_safe_page_count" = (SELECT p."quote_safe_page_count" FROM migration_20260827_preimage_documents p WHERE p.row_key_0 = CAST("documents"."document_id" AS TEXT)),
  "quote_safe_fraction" = (SELECT p."quote_safe_fraction" FROM migration_20260827_preimage_documents p WHERE p.row_key_0 = CAST("documents"."document_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_documents p WHERE p.row_key_0 = CAST("documents"."document_id" AS TEXT));

-- pages: re-add legacy column(s) from migration_20260827_preimage_pages
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_pages_rowkey ON migration_20260827_preimage_pages(row_key_0);
ALTER TABLE "pages" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
UPDATE "pages" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_pages p WHERE p.row_key_0 = CAST("pages"."page_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_pages p WHERE p.row_key_0 = CAST("pages"."page_id" AS TEXT));

-- page_text_layers: re-add legacy column(s) from migration_20260827_preimage_page_text_layers
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_page_text_layers_rowkey ON migration_20260827_preimage_page_text_layers(row_key_0);
ALTER TABLE "page_text_layers" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
UPDATE "page_text_layers" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_page_text_layers p WHERE p.row_key_0 = CAST("page_text_layers"."page_text_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_page_text_layers p WHERE p.row_key_0 = CAST("page_text_layers"."page_text_id" AS TEXT));

-- page_regions: re-add legacy column(s) from migration_20260827_preimage_page_regions
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_page_regions_rowkey ON migration_20260827_preimage_page_regions(row_key_0);
ALTER TABLE "page_regions" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
UPDATE "page_regions" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_page_regions p WHERE p.row_key_0 = CAST("page_regions"."region_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_page_regions p WHERE p.row_key_0 = CAST("page_regions"."region_id" AS TEXT));

-- region_representations: re-add legacy column(s) from migration_20260827_preimage_region_representations
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_region_representations_rowkey ON migration_20260827_preimage_region_representations(row_key_0);
ALTER TABLE "region_representations" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "region_representations" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "region_representations" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_region_representations p WHERE p.row_key_0 = CAST("region_representations"."region_representation_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_region_representations p WHERE p.row_key_0 = CAST("region_representations"."region_representation_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_region_representations p WHERE p.row_key_0 = CAST("region_representations"."region_representation_id" AS TEXT));

-- table_artifacts: re-add legacy column(s) from migration_20260827_preimage_table_artifacts
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_table_artifacts_rowkey ON migration_20260827_preimage_table_artifacts(row_key_0);
ALTER TABLE "table_artifacts" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "table_artifacts" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "table_artifacts" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_table_artifacts p WHERE p.row_key_0 = CAST("table_artifacts"."table_artifact_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_table_artifacts p WHERE p.row_key_0 = CAST("table_artifacts"."table_artifact_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_table_artifacts p WHERE p.row_key_0 = CAST("table_artifacts"."table_artifact_id" AS TEXT));

-- table_columns: re-add legacy column(s) from migration_20260827_preimage_table_columns
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_table_columns_rowkey ON migration_20260827_preimage_table_columns(row_key_0);
ALTER TABLE "table_columns" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "table_columns" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "table_columns" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_table_columns p WHERE p.row_key_0 = CAST("table_columns"."table_column_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_table_columns p WHERE p.row_key_0 = CAST("table_columns"."table_column_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_table_columns p WHERE p.row_key_0 = CAST("table_columns"."table_column_id" AS TEXT));

-- table_rows: re-add legacy column(s) from migration_20260827_preimage_table_rows
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_table_rows_rowkey ON migration_20260827_preimage_table_rows(row_key_0);
ALTER TABLE "table_rows" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "table_rows" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "table_rows" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_table_rows p WHERE p.row_key_0 = CAST("table_rows"."table_row_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_table_rows p WHERE p.row_key_0 = CAST("table_rows"."table_row_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_table_rows p WHERE p.row_key_0 = CAST("table_rows"."table_row_id" AS TEXT));

-- table_cells: re-add legacy column(s) from migration_20260827_preimage_table_cells
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_table_cells_rowkey ON migration_20260827_preimage_table_cells(row_key_0);
ALTER TABLE "table_cells" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "table_cells" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "table_cells" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_table_cells p WHERE p.row_key_0 = CAST("table_cells"."table_cell_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_table_cells p WHERE p.row_key_0 = CAST("table_cells"."table_cell_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_table_cells p WHERE p.row_key_0 = CAST("table_cells"."table_cell_id" AS TEXT));

-- chart_artifacts: re-add legacy column(s) from migration_20260827_preimage_chart_artifacts
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_chart_artifacts_rowkey ON migration_20260827_preimage_chart_artifacts(row_key_0);
ALTER TABLE "chart_artifacts" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "chart_artifacts" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "chart_artifacts" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_chart_artifacts p WHERE p.row_key_0 = CAST("chart_artifacts"."chart_artifact_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_chart_artifacts p WHERE p.row_key_0 = CAST("chart_artifacts"."chart_artifact_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_chart_artifacts p WHERE p.row_key_0 = CAST("chart_artifacts"."chart_artifact_id" AS TEXT));

-- chart_axes: re-add legacy column(s) from migration_20260827_preimage_chart_axes
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_chart_axes_rowkey ON migration_20260827_preimage_chart_axes(row_key_0);
ALTER TABLE "chart_axes" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "chart_axes" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "chart_axes" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_chart_axes p WHERE p.row_key_0 = CAST("chart_axes"."chart_axis_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_chart_axes p WHERE p.row_key_0 = CAST("chart_axes"."chart_axis_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_chart_axes p WHERE p.row_key_0 = CAST("chart_axes"."chart_axis_id" AS TEXT));

-- chart_series: re-add legacy column(s) from migration_20260827_preimage_chart_series
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_chart_series_rowkey ON migration_20260827_preimage_chart_series(row_key_0);
ALTER TABLE "chart_series" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "chart_series" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "chart_series" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_chart_series p WHERE p.row_key_0 = CAST("chart_series"."chart_series_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_chart_series p WHERE p.row_key_0 = CAST("chart_series"."chart_series_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_chart_series p WHERE p.row_key_0 = CAST("chart_series"."chart_series_id" AS TEXT));

-- chart_datapoints: re-add legacy column(s) from migration_20260827_preimage_chart_datapoints
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_chart_datapoints_rowkey ON migration_20260827_preimage_chart_datapoints(row_key_0);
ALTER TABLE "chart_datapoints" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "chart_datapoints" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "chart_datapoints" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_chart_datapoints p WHERE p.row_key_0 = CAST("chart_datapoints"."chart_datapoint_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_chart_datapoints p WHERE p.row_key_0 = CAST("chart_datapoints"."chart_datapoint_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_chart_datapoints p WHERE p.row_key_0 = CAST("chart_datapoints"."chart_datapoint_id" AS TEXT));

-- diagram_artifacts: re-add legacy column(s) from migration_20260827_preimage_diagram_artifacts
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_diagram_artifacts_rowkey ON migration_20260827_preimage_diagram_artifacts(row_key_0);
ALTER TABLE "diagram_artifacts" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "diagram_artifacts" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "diagram_artifacts" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_diagram_artifacts p WHERE p.row_key_0 = CAST("diagram_artifacts"."diagram_artifact_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_diagram_artifacts p WHERE p.row_key_0 = CAST("diagram_artifacts"."diagram_artifact_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_diagram_artifacts p WHERE p.row_key_0 = CAST("diagram_artifacts"."diagram_artifact_id" AS TEXT));

-- diagram_nodes: re-add legacy column(s) from migration_20260827_preimage_diagram_nodes
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_diagram_nodes_rowkey ON migration_20260827_preimage_diagram_nodes(row_key_0);
ALTER TABLE "diagram_nodes" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "diagram_nodes" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "diagram_nodes" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_diagram_nodes p WHERE p.row_key_0 = CAST("diagram_nodes"."diagram_node_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_diagram_nodes p WHERE p.row_key_0 = CAST("diagram_nodes"."diagram_node_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_diagram_nodes p WHERE p.row_key_0 = CAST("diagram_nodes"."diagram_node_id" AS TEXT));

-- diagram_edges: re-add legacy column(s) from migration_20260827_preimage_diagram_edges
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_diagram_edges_rowkey ON migration_20260827_preimage_diagram_edges(row_key_0);
ALTER TABLE "diagram_edges" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "diagram_edges" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "diagram_edges" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_diagram_edges p WHERE p.row_key_0 = CAST("diagram_edges"."diagram_edge_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_diagram_edges p WHERE p.row_key_0 = CAST("diagram_edges"."diagram_edge_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_diagram_edges p WHERE p.row_key_0 = CAST("diagram_edges"."diagram_edge_id" AS TEXT));

-- visual_evidence_crops: re-add legacy column(s) from migration_20260827_preimage_visual_evidence_crops
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_visual_evidence_crops_rowkey ON migration_20260827_preimage_visual_evidence_crops(row_key_0);
ALTER TABLE "visual_evidence_crops" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
ALTER TABLE "visual_evidence_crops" ADD COLUMN "quote_safety" TEXT NOT NULL DEFAULT 'unknown' CHECK (quote_safety IN ('quote_safe', 'public_safe_metadata_or_placeholders', 'search_safe_not_quote_safe', 'ocr_not_quote_safe', 'vision_not_quote_safe', 'ai_summary_only', 'not_quote_safe', 'unknown'));
UPDATE "visual_evidence_crops" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_visual_evidence_crops p WHERE p.row_key_0 = CAST("visual_evidence_crops"."visual_evidence_crop_id" AS TEXT)),
  "quote_safety" = (SELECT p."quote_safety" FROM migration_20260827_preimage_visual_evidence_crops p WHERE p.row_key_0 = CAST("visual_evidence_crops"."visual_evidence_crop_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_visual_evidence_crops p WHERE p.row_key_0 = CAST("visual_evidence_crops"."visual_evidence_crop_id" AS TEXT));

-- search_chunks: re-add legacy column(s) from migration_20260827_preimage_search_chunks
CREATE INDEX IF NOT EXISTS migration_20260827_preimage_search_chunks_rowkey ON migration_20260827_preimage_search_chunks(row_key_0);
ALTER TABLE "search_chunks" ADD COLUMN "quote_safe" INTEGER NOT NULL DEFAULT 0 CHECK (quote_safe IN (0, 1));
UPDATE "search_chunks" SET
  "quote_safe" = (SELECT p."quote_safe" FROM migration_20260827_preimage_search_chunks p WHERE p.row_key_0 = CAST("search_chunks"."chunk_id" AS TEXT))
WHERE EXISTS (SELECT 1 FROM migration_20260827_preimage_search_chunks p WHERE p.row_key_0 = CAST("search_chunks"."chunk_id" AS TEXT));

-- Re-widen the three indexes 0001 narrowed, to their exact
-- pre-2026-08-27 definitions (schema/public_d1.sql revision 5db9479).
DROP INDEX IF EXISTS idx_pages_flags;
CREATE INDEX idx_pages_flags ON pages(needs_vision_pass, has_figure, quote_safe);
DROP INDEX IF EXISTS idx_search_chunks_filters;
CREATE INDEX idx_search_chunks_filters ON search_chunks(quote_safe, text_source, confidence_bucket, needs_vision_pass);
DROP INDEX IF EXISTS idx_search_chunks_public_filters;
CREATE INDEX idx_search_chunks_public_filters ON search_chunks(needs_vision_pass, quote_safe, confidence_bucket, document_id);

-- Restore the schema version marker 0001 advanced.
INSERT OR REPLACE INTO site_schema_info (schema_key, schema_value, updated_at)
VALUES ('public_d1_schema_version', '0.5.0', '2026-10-05T00:00:00Z');

-- Drop the preimage tables and their lookup indexes. Safe: the values above
-- are already back in their columns; dropping reclaims 10 GB-cap storage.
DROP TABLE IF EXISTS migration_20260827_preimage_documents;
DROP TABLE IF EXISTS migration_20260827_preimage_pages;
DROP TABLE IF EXISTS migration_20260827_preimage_page_text_layers;
DROP TABLE IF EXISTS migration_20260827_preimage_page_regions;
DROP TABLE IF EXISTS migration_20260827_preimage_region_representations;
DROP TABLE IF EXISTS migration_20260827_preimage_table_artifacts;
DROP TABLE IF EXISTS migration_20260827_preimage_table_columns;
DROP TABLE IF EXISTS migration_20260827_preimage_table_rows;
DROP TABLE IF EXISTS migration_20260827_preimage_table_cells;
DROP TABLE IF EXISTS migration_20260827_preimage_chart_artifacts;
DROP TABLE IF EXISTS migration_20260827_preimage_chart_axes;
DROP TABLE IF EXISTS migration_20260827_preimage_chart_series;
DROP TABLE IF EXISTS migration_20260827_preimage_chart_datapoints;
DROP TABLE IF EXISTS migration_20260827_preimage_diagram_artifacts;
DROP TABLE IF EXISTS migration_20260827_preimage_diagram_nodes;
DROP TABLE IF EXISTS migration_20260827_preimage_diagram_edges;
DROP TABLE IF EXISTS migration_20260827_preimage_visual_evidence_crops;
DROP TABLE IF EXISTS migration_20260827_preimage_search_chunks;

