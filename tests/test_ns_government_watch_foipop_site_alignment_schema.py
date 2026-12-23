from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BASE_SCHEMA = ROOT / "ns-government-watch" / "schema" / "v1_sqlite.sql"
MIGRATION = (
    ROOT
    / "ns-government-watch"
    / "schema"
    / "migrations"
    / "2026-06-15_foipop_site_alignment.sql"
)


SITE_TABLES = {
    "foipop_public_artifacts",
    "foipop_prompt_versions",
    "foipop_model_runs",
    "foipop_page_quality_features",
    "foipop_page_classifications",
    "foipop_image_descriptions",
    "foipop_cleanup_queue",
    "foipop_search_chunks",
    "foipop_topics",
    "foipop_topic_links",
    "foipop_entities",
    "foipop_entity_mentions",
    "foipop_document_links",
    "foipop_collections",
    "foipop_collection_items",
    "foipop_site_exports",
    "foipop_facet_counts",
}


def connect_with_base_schema() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(BASE_SCHEMA.read_text(encoding="utf-8"))
    return connection


def seed_page(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        INSERT INTO foipop_packages (
          asset_id, request_number, ocr_status, metadata_json, raw_json
        )
        VALUES ('asset-1', 'REQ-1', 'complete', '{}', '{}')
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_pages (
          page_id, asset_id, page_number, needs_vision_pass, raw_json
        )
          VALUES ('foipop-page:asset-1:p0001', 'asset-1', 1, 1, '{}')
        """
    )


def test_site_alignment_tables_are_in_fresh_v1_schema() -> None:
    connection = connect_with_base_schema()

    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert SITE_TABLES <= tables
    assert (
        connection.execute(
            "SELECT value FROM schema_info WHERE key = 'foipop_site_alignment_schema'"
        ).fetchone()[0]
        == "2026-06-15"
    )


def test_fresh_site_alignment_schema_has_no_retired_safety_columns() -> None:
    connection = connect_with_base_schema()
    columns = {
        column
        for (table,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        for _, column, *_ in connection.execute(f'PRAGMA table_info("{table}")')
    }
    retired_stems = tuple(
        bytes.fromhex(value).decode("ascii")
        for value in ("71756f74655f73616665", "71756f74655f736166657479")
    )
    assert not any(stem in column for stem in retired_stems for column in columns)


def test_site_alignment_migration_loads_on_existing_foipop_base() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE schema_info (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE foipop_packages (
            asset_id TEXT PRIMARY KEY
        );
        CREATE TABLE foipop_pages (
            page_id TEXT PRIMARY KEY,
            asset_id TEXT NOT NULL REFERENCES foipop_packages(asset_id),
            page_number INTEGER NOT NULL
        );
        CREATE TABLE foipop_page_regions (
            region_id TEXT PRIMARY KEY
        );
        """
    )

    connection.executescript(MIGRATION.read_text(encoding="utf-8"))

    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert SITE_TABLES <= tables


def test_site_alignment_rejects_drifted_page_type() -> None:
    connection = connect_with_base_schema()
    seed_page(connection)

    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            """
            INSERT INTO foipop_page_classifications (
              classification_id, page_id, asset_id, page_number,
              classifier_version, page_type, layout_risk, ocr_quality,
              needs_cleanup, cleanup_unit, public_warning, confidence,
              recommended_next_action, created_at
            )
            VALUES (
              'class-1', 'foipop-page:asset-1:p0001', 'asset-1', 1,
              'page_classification_v1.1', 'calendar', 'low', 'weak_ocr',
              1, 'page', 'visual_check_needed', 0.72,
              'vision_triage', '2026-06-15T00:00:00Z'
            )
            """
        )


def test_site_alignment_rejects_overlong_alt_text() -> None:
    connection = connect_with_base_schema()
    seed_page(connection)

    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            """
            INSERT INTO foipop_image_descriptions (
              image_description_id, page_id, asset_id, page_number,
              image_scope, figure_type, image_usefulness, alt_text,
              needs_focused_vision, recommended_next_action, confidence,
              created_at
            )
            VALUES (
              'image-desc-1', 'foipop-page:asset-1:p0001', 'asset-1', 1,
              'page', 'unknown', 'medium', ?,
              0, 'index_description', 0.84, '2026-06-15T00:00:00Z'
            )
            """,
            ("x" * 321,),
        )


def test_site_alignment_allows_entity_collection_items() -> None:
    connection = connect_with_base_schema()
    connection.execute(
        """
        INSERT INTO foipop_collections (
          collection_id, slug, title, public_status, route, created_at, updated_at
        )
        VALUES (
          'collection-1', 'cobequid-pass', 'Cobequid Pass', 'draft',
          '/collections/cobequid-pass', '2026-06-15T00:00:00Z',
          '2026-06-15T00:00:00Z'
        )
        """
    )
    connection.execute(
        """
        INSERT INTO foipop_collection_items (
          collection_item_id, collection_id, target_type, target_id,
          source, created_at
        )
        VALUES (
          'collection-item-1', 'collection-1', 'entity', 'entity:cobequid',
          'manual', '2026-06-15T00:00:00Z'
        )
        """
    )

    assert (
        connection.execute(
            "SELECT target_type FROM foipop_collection_items"
        ).fetchone()[0]
        == "entity"
    )
