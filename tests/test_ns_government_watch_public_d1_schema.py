from __future__ import annotations

import sqlite3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "ns-government-watch" / "schema" / "public_d1.sql"


def test_public_d1_schema_loads() -> None:
    connection = sqlite3.connect(":memory:")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))

    tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert "documents" in tables
    assert "pages" in tables
    assert "image_descriptions" in tables
    assert "search_chunks" in tables
    assert "model_runs" in tables
    assert "artifact_objects" in tables
    assert "public_release_artifacts" in tables
    assert "public_release_verifications" in tables


def test_public_d1_projection_table_widths_are_stable() -> None:
    connection = sqlite3.connect(":memory:")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))

    expected_widths = {"documents": 36, "pages": 29, "search_chunks": 19}
    for table, expected_width in expected_widths.items():
        columns = connection.execute(f"PRAGMA table_info({table})").fetchall()
        assert len(columns) == expected_width


def test_public_d1_schema_rejects_drifted_page_type() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))

    connection.execute(
        """
        INSERT INTO documents (
          document_id, source_family, asset_id, title, page_count,
          canonical_route, created_at, updated_at
        )
        VALUES ('foipop:test', 'foipop', 'test', 'Test', 1,
                '/records/test', '2026-06-15T00:00:00Z', '2026-06-15T00:00:00Z')
        """
    )

    try:
        connection.execute(
            """
            INSERT INTO pages (
              page_id, document_id, asset_id, page_number, page_type, updated_at
            )
            VALUES ('foipop-page:test:p0001', 'foipop:test', 'test', 1,
                    'calendar', '2026-06-15T00:00:00Z')
            """
        )
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("schema accepted drifted page_type=calendar")


def test_public_d1_schema_rejects_overlong_alt_text() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))

    connection.execute(
        """
        INSERT INTO documents (
          document_id, source_family, asset_id, title, page_count,
          canonical_route, created_at, updated_at
        )
        VALUES ('foipop:test', 'foipop', 'test', 'Test', 1,
                '/records/test', '2026-06-15T00:00:00Z', '2026-06-15T00:00:00Z')
        """
    )
    connection.execute(
        """
        INSERT INTO pages (page_id, document_id, asset_id, page_number, updated_at)
        VALUES ('foipop-page:test:p0001', 'foipop:test', 'test', 1,
                '2026-06-15T00:00:00Z')
        """
    )

    overlong = "x" * 321
    try:
        connection.execute(
            """
            INSERT INTO image_descriptions (
              image_description_id, page_id, image_scope, figure_type,
              image_usefulness, alt_text, needs_focused_vision,
              recommended_next_action, confidence, prompt_version, created_at
            )
            VALUES (
              'desc:test', 'foipop-page:test:p0001', 'page', 'unknown',
              'low', ?, 0, 'index_description', 0.5,
              'page_image_description_v1.0', '2026-06-15T00:00:00Z'
            )
            """,
            (overlong,),
        )
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("schema accepted overlong alt text")


def test_public_d1_document_status_has_one_published_contract() -> None:
    connection = sqlite3.connect(":memory:")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    connection.execute(
        """
        INSERT INTO documents (
          document_id, source_family, asset_id, title, page_count,
          canonical_route, created_at, updated_at
        )
        VALUES ('foipop:published', 'foipop', 'published', 'Published shell', 0,
                '/records/published', '2026-07-13T00:00:00Z', '2026-07-13T00:00:00Z')
        """
    )
    assert connection.execute(
        "SELECT public_status FROM documents WHERE asset_id = 'published'"
    ).fetchone()[0] == "published"

    for suppressed_status in ("draft", "hidden", "superseded"):
        try:
            connection.execute(
                """
                INSERT INTO documents (
                  document_id, source_family, asset_id, title, page_count,
                  public_status, canonical_route, created_at, updated_at
                ) VALUES (?, 'foipop', ?, 'Suppressed shell', 0, ?, ?,
                          '2026-07-13T00:00:00Z', '2026-07-13T00:00:00Z')
                """,
                (
                    f"foipop:{suppressed_status}",
                    suppressed_status,
                    suppressed_status,
                    f"/records/{suppressed_status}",
                ),
            )
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError(f"schema accepted suppressing public_status={suppressed_status}")


def test_public_release_objects_allow_duplicate_content_at_distinct_immutable_keys() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    connection.execute(
        """
        INSERT INTO public_releases (
          release_id, canonical_database_sha256, schema_sha256,
          sealed_payload_sha256, manifest_sha256, manifest_json, status, created_at
        ) VALUES ('foipop-release-test', 'canonical', 'schema', 'seal', 'manifest', '{}', 'sealed', '2026-07-21T00:00:00Z')
        """
    )
    connection.executemany(
        """
        INSERT INTO public_release_objects (release_id, object_key, byte_size, sha256)
        VALUES ('foipop-release-test', ?, 42, 'same-content-sha')
        """,
        [
            ('releases/foipop-release-test/records/a/meta.json',),
            ('releases/foipop-release-test/records/b/meta.json',),
        ],
    )
    assert connection.execute("SELECT COUNT(*) FROM public_release_objects").fetchone()[0] == 2


def test_public_release_artifact_association_is_additive_over_prior_artifact_shape() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE artifact_objects (
          object_id TEXT PRIMARY KEY,
          storage_provider TEXT NOT NULL,
          object_key TEXT NOT NULL,
          content_type TEXT,
          byte_size INTEGER,
          sha256 TEXT,
          etag TEXT,
          source_url TEXT,
          generated_by_batch_id TEXT,
          created_at TEXT NOT NULL,
          metadata_json TEXT NOT NULL DEFAULT '{}',
          UNIQUE (storage_provider, object_key)
        );
        CREATE TABLE site_schema_info (
          schema_key TEXT PRIMARY KEY,
          schema_value TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        INSERT INTO site_schema_info VALUES ('public_d1_schema_version', '0.2.0', '2026-07-21T00:00:00Z');
        """
    )
    prior_columns = [row[1] for row in connection.execute("PRAGMA table_info(artifact_objects)")]
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    assert [row[1] for row in connection.execute("PRAGMA table_info(artifact_objects)")] == prior_columns
    assert connection.execute(
        "SELECT schema_value FROM site_schema_info WHERE schema_key = 'public_d1_schema_version'"
    ).fetchone()[0] == "0.5.0"
    connection.execute(
        """
        INSERT INTO public_releases (
          release_id, canonical_database_sha256, schema_sha256,
          sealed_payload_sha256, manifest_sha256, manifest_json, status, created_at
        ) VALUES ('foipop-release-test', 'canonical', 'schema', 'seal', 'manifest', '{}', 'sealed', '2026-07-23T00:00:00Z')
        """
    )
    connection.execute(
        """
        INSERT INTO artifact_objects (object_id, storage_provider, object_key, created_at)
        VALUES ('artifact:valid', 'r2', 'releases/foipop-release-test/a.json', '2026-07-23T00:00:00Z')
        """
    )
    connection.execute(
        "INSERT INTO public_release_artifacts (release_id, object_id) VALUES ('foipop-release-test', 'artifact:valid')"
    )
    assert connection.execute("SELECT COUNT(*) FROM public_release_artifacts").fetchone()[0] == 1


def test_public_release_artifact_association_rejects_invalid_linkage() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    try:
        connection.execute(
            """
            INSERT INTO public_release_artifacts (release_id, object_id)
            VALUES ('foipop-release-missing', 'artifact:missing')
            """
        )
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("schema accepted an invalid release-artifact association")


def test_public_release_control_schema_has_one_lease_and_append_only_receipt_evidence() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    connection.execute(
        "INSERT INTO public_releases (release_id, canonical_database_sha256, schema_sha256, sealed_payload_sha256, manifest_sha256, manifest_json, status, created_at) VALUES ('foipop-release-test', 'canonical', 'schema', 'seal', 'manifest', '{}', 'sealed', '2026-07-23T00:00:00Z')"
    )
    connection.execute(
        "INSERT INTO public_release_leases (lease_id, holder, release_id, token_sha256, acquired_at, expires_at, status) VALUES ('lease-one', 'one', 'foipop-release-test', 'token-one', '2026-07-23T00:00:00Z', '2026-07-23T01:00:00Z', 'active')"
    )
    try:
        connection.execute(
            "INSERT INTO public_release_leases (lease_id, holder, release_id, token_sha256, acquired_at, expires_at, status) VALUES ('lease-two', 'two', 'foipop-release-test', 'token-two', '2026-07-23T00:00:00Z', '2026-07-23T01:00:00Z', 'active')"
        )
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("schema accepted concurrent active release leases")
    connection.execute(
        "INSERT INTO public_release_verifications (verification_id, release_id, worker_deployment_id, deployment_evidence_sha256, verification_sha256, verified_at, evidence_json) VALUES ('verification', 'foipop-release-test', 'deployment', 'evidence', 'verification-hash', '2026-07-23T00:00:00Z', '{}')"
    )
    try:
        connection.execute("UPDATE public_release_verifications SET evidence_json = '{}' WHERE verification_id = 'verification'")
    except sqlite3.IntegrityError as error:
        assert "immutable" in str(error)
    else:
        raise AssertionError("schema accepted mutation of readiness evidence")
