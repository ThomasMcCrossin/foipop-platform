"""Unit and end-to-end SQLite tests for build_compact_successor_release.py.

Pure local only: no network, no canonical database writes.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import re
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "ns-government-watch/scripts"
SCHEMA = ROOT / "ns-government-watch/schema/public_compact_d1.sql"
sys.path.insert(0, str(SCRIPTS))
builder = importlib.import_module("build_compact_successor_release")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


BASE_ID = "foipop-compact-" + "1" * 24
BASE_SCHEMA = sha("schema")
BASE_MEMBERSHIP = sha("base-membership")
BASE_RECEIPT_ID = "rcpt-" + "1" * 16
BASE_RECEIPT_SHA = sha("base-receipt")
BASE_ACTIVATED = "2026-12-12T00:00:00.000Z"
BASE_DEPLOY = f"deploy-{BASE_ID}"
BASE_RECEIPT_FIELDS = {
    "receipt_id": BASE_RECEIPT_ID,
    "release_id": BASE_ID,
    "prior_release_id": None,
    "worker_deployment_id": BASE_DEPLOY,
    "sealed_payload_sha256": sha("base-seal"),
    "action": "activate",
    "created_at": BASE_ACTIVATED,
    "deployment_evidence_sha256": sha("base-evidence"),
    "verification_sha256": sha("base-verification"),
    "prior_receipt_sha256": None,
}
BASE_RECEIPT_RAW = builder.canonical_json(BASE_RECEIPT_FIELDS)
BASE_RECEIPT_SHA = sha(BASE_RECEIPT_RAW)


def record(
    record_id: str,
    content_version: str,
    search_version: str,
    *,
    title: str,
    segments: list[tuple[str, str]] | None = None,
    facets: list[list[str]] | None = None,
) -> dict:
    return {
        "record_id": record_id,
        "content_version": content_version,
        "search_version": search_version,
        "manifest_sha256": sha(f"manifest|{record_id}|{content_version}"),
        "official_source_url": f"https://example.invalid/{record_id}",
        "official_pdf_url": f"https://example.invalid/{record_id}.pdf",
        "quality_json": builder.canonical_json({
            "status": "ok",
            "public_warning": [],
            "ocr_quality": "good_ocr",
            "confidence_bucket": "high",
        }),
        "metadata": {
            "title": title,
            "request_number": "FOI-2026-001",
            "organization": "Synthetic Department",
            "published_date": "2026-01-02",
        },
        "facets": facets if facets is not None else [["status", "ok"]],
        "segments": [
            {
                "ordinal": index,
                "first_block_id": f"p{index + 1}",
                "last_block_id": f"p{index + 1}",
                "content_layer": "source",
                "anchor_map_json": f'[[0,"p{index + 1}"]]',
                "body": body,
                "text_sha256": sha(body),
            }
            for index, (_, body) in enumerate(segments or [])
        ],
    }


def build_records() -> list[dict]:
    return [
        record(
            "rec-aaa",
            BASE_A_VERSION,
            BASE_A_SEARCH,
            title="Unchanged record",
            facets=[["status", "ok"]],
        ),
        record(
            "rec-bbb",
            CHANGED_VERSION,
            CHANGED_SEARCH,
            title="Changed record",
            segments=[("p1", "changed payload alpha")],
            facets=[["redaction_presence", "present"], ["status", "ok"]],
        ),
        record(
            "rec-ccc",
            NEW_VERSION,
            NEW_SEARCH,
            title="Brand new record",
            segments=[("p1", "brand new zebrafish discovery"), ("p2", "second new segment")],
            facets=[["redaction_presence", "present"], ["status", "new"]],
        ),
    ]


BASE_A_VERSION = sha("base-a-content")
BASE_A_SEARCH = sha("base-a-search")
BASE_B_VERSION = sha("base-b-content")
BASE_B_SEARCH = sha("base-b-search")
CHANGED_VERSION = sha("rec-bbb-v2-content")
CHANGED_SEARCH = sha("rec-bbb-v2-search")
NEW_VERSION = sha("rec-ccc-content")
NEW_SEARCH = sha("rec-ccc-search")


def seed_d1(path: Path) -> sqlite3.Connection:
    """Create a temp compact D1 SQLite with real schema + FTS + triggers and 2 base records."""
    connection = sqlite3.connect(path)
    connection.executescript(SCHEMA.read_text(encoding="utf-8"))
    connection.execute("PRAGMA foreign_keys = ON")
    # Base release row (its receipt receives the real digest so receipt_sha256 is consistent).
    connection.execute(
        "INSERT INTO public_releases VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            BASE_ID, BASE_SCHEMA, sha("base-gen"), sha("base-seal"),
            f"releases/{BASE_ID}/release-manifest.json", sha("base-manifest"),
            f"releases/{BASE_ID}/release-sentinel.json", sha("base-sentinel"),
            "{}", "active", BASE_ACTIVATED,
        ),
    )
    # Two base records with search sets + segments + release_membership (before base layout).
    for index, (rid, version, search_version, title) in enumerate([
        ("rec-aaa", BASE_A_VERSION, BASE_A_SEARCH, "Base record A"),
        ("rec-bbb", BASE_B_VERSION, BASE_B_SEARCH, "Base record B"),
    ], start=1):
        connection.execute(
            "INSERT INTO record_search_sets VALUES (?,?,?,?)",
            (rid, search_version, "foipop.compact-search/v2", 1),
        )
        connection.execute(
            "INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid, version, title, "FOI-2026-001", "Synthetic Department", "2026-01-02",
                f"https://example.invalid/{rid}", f"https://example.invalid/{rid}.pdf",
                "{}", search_version, version, f"objects/sha256/{version}", version,
            ),
        )
        connection.execute(
            "INSERT INTO record_search_segments VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                index, rid, search_version, 0, "p1", "p1", "source", '[[0,"p1"]]',
                f"base body {rid}", sha(f"base body {rid}"),
            ),
        )
        connection.execute(
            "INSERT INTO record_facets VALUES (?,?,?,?)",
            (rid, version, "status", "ok"),
        )
        connection.execute(
            "INSERT INTO release_membership VALUES (?,?,?)",
            (BASE_ID, rid, version),
        )
    # Base layout seals the two membership rows (no receipts/verifications exist yet).
    connection.execute(
        "INSERT INTO release_layouts VALUES (?,?,?,?,?,?,?,?,?)",
        (
            BASE_ID, "foipop.compact-layout/v1", None,
            json.dumps([BASE_ID], separators=(",", ":")), 2, 2, BASE_MEMBERSHIP,
            f"objects/sha256/{sha('base-index')}", sha("base-index"),
        ),
    )
    connection.execute(
        "INSERT INTO public_release_receipts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            BASE_RECEIPT_ID, BASE_ID, None, BASE_DEPLOY, sha("base-seal"), "activate",
            BASE_ACTIVATED, sha("base-evidence"), sha("base-verification"), None,
            BASE_RECEIPT_SHA, BASE_RECEIPT_RAW,
        ),
    )
    connection.execute(
        "INSERT INTO public_release_state VALUES (?,?,?,?,?,?)",
        (1, BASE_ID, None, BASE_DEPLOY, BASE_RECEIPT_ID, BASE_ACTIVATED),
    )
    connection.commit()
    return connection


def write_state_dir(
    directory: Path,
    *,
    existing_records: list[list[str]] | None = None,
    existing_search_sets: list[list[str]] | None = None,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    base_records = [
        {"record_id": "rec-aaa", "artifact_version": BASE_A_VERSION, "search_version": BASE_A_SEARCH},
        {"record_id": "rec-bbb", "artifact_version": BASE_B_VERSION, "search_version": BASE_B_SEARCH},
    ]
    state = {
        "active_release_id": BASE_ID,
        "prior_release_id": None,
        "worker_deployment_id": BASE_DEPLOY,
        "activation_receipt_id": BASE_RECEIPT_ID,
        "activated_at": BASE_ACTIVATED,
        "receipt_sha256": BASE_RECEIPT_SHA,
        "schema_sha256": BASE_SCHEMA,
        "membership_sha256": BASE_MEMBERSHIP,
        "lineage": [BASE_ID],
        "max_segment_id": 2,
        "segment_count": 2,
        "base_record_count": 2,
        "existing_record_versions_count": 2,
        "existing_search_sets_count": 2,
    }
    defaults_records = [["rec-aaa", BASE_A_VERSION], ["rec-bbb", BASE_B_VERSION]]
    defaults_search = [["rec-aaa", BASE_A_SEARCH], ["rec-bbb", BASE_B_SEARCH]]
    (directory / "live_d1_state.json").write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    (directory / "base_records.json").write_text(json.dumps(base_records), encoding="utf-8")
    (directory / "existing_records.json").write_text(
        json.dumps(existing_records if existing_records is not None else defaults_records), encoding="utf-8"
    )
    (directory / "existing_search_sets.json").write_text(
        json.dumps(existing_search_sets if existing_search_sets is not None else defaults_search), encoding="utf-8"
    )
    return directory


def write_text_checks(path: Path, rows: list[tuple[str, int, str, str]]) -> Path:
    path.write_text(
        "".join(
            json.dumps({
                "asset_id": asset_id, "page_number": page, "text_sha256": sha(text),
                "status": status, "version": "test-1",
            }) + "\n"
            for asset_id, page, text, status in rows
        ),
        encoding="utf-8",
    )
    return path


def test_canonical_json_and_sql_str():
    assert builder.canonical_json({"b": 1, "a": "é"}) == '{"a":"é","b":1}'
    assert builder.canonical_json(["x", {"z": None, "a": True}]) == '["x",{"a":true,"z":null}]'
    assert builder.sql_str(None) == "NULL"
    assert builder.sql_str(42) == "42"
    assert builder.sql_str("O'Reilly") == "'O''Reilly'"


def test_build_sql_statements_order_and_fk_shape():
    records = build_records()
    changed = [records[1], records[2]]
    public_row = ["foipop-compact-fake", "a" * 64, "b" * 64, "c" * 64, "m", "d" * 64, "s", "e" * 64, "{}", "active"]
    statements = builder.build_sql_statements(
        "foipop-compact-fake",
        public_row,
        "2026-12-19T00:00:00.000Z",
        changed,
        changed,
        changed,
        17,
    )
    assert statements[0].startswith("INSERT OR IGNORE INTO public_releases VALUES (")
    assert all(stmt.startswith("INSERT OR IGNORE INTO ") for stmt in statements)
    # First search set and its segment come next, with segment id max_segment_id + 1.
    assert statements[1].startswith("INSERT OR IGNORE INTO record_search_sets VALUES ('rec-bbb'")
    assert statements[2].startswith("INSERT OR IGNORE INTO record_search_segments VALUES (18,")
    # Two changed records => two search sets, three total segments, ids 18..20.
    segment_statements = [s for s in statements if "INTO record_search_segments" in s]
    assert len(segment_statements) == 3
    assert segment_statements[-1].startswith("INSERT OR IGNORE INTO record_search_segments VALUES (20,")
    # Records/facets come before release_membership.
    first_record = next(i for i, s in enumerate(statements) if "INTO records VALUES" in s)
    first_membership = next(i for i, s in enumerate(statements) if "INTO release_membership VALUES" in s)
    assert first_record < first_membership
    assert statements[-1] == (
        "INSERT OR IGNORE INTO release_membership VALUES "
        "('foipop-compact-fake','rec-ccc','%s');" % NEW_VERSION
    )


ORIGINS = {
    "origin": "https://records.example.org",
    "staging_origin": "https://staging.example.org",
    "alias_domains": ("www.records.example.org",),
}
CLI_ORIGINS = ["--origin", ORIGINS["origin"], "--staging-origin", ORIGINS["staging_origin"]]


@pytest.mark.parametrize("flags", [
    [],
    CLI_ORIGINS[:2],
    ["--origin", "http://records.example.org", *CLI_ORIGINS[2:]],
    ["--origin", "https://records.example.org/path", *CLI_ORIGINS[2:]],
    ["--origin", "https://user@records.example.org", *CLI_ORIGINS[2:]],
    ["--origin", "https://records.example.org:8443", *CLI_ORIGINS[2:]],
    ["--origin", CLI_ORIGINS[3], *CLI_ORIGINS[2:]],
    [*CLI_ORIGINS, "--alias-domain", "https://www.example.org"],
    [*CLI_ORIGINS, "--alias-domain", "staging.example.org"],
])
def test_cli_requires_valid_origins(tmp_path, capsys, flags):
    with pytest.raises(SystemExit) as refused:
        builder.main(["--out", str(tmp_path / "build"), "--d1-state-dir", str(tmp_path), *flags])
    assert refused.value.code == 2
    assert re.search("origin|alias", capsys.readouterr().err)
    assert not (tmp_path / "build").exists()


def test_write_activate_sql_receipt_evidence_and_stamp_refresh(tmp_path):
    records = build_records()
    state_dir = write_state_dir(tmp_path / "state")
    out = tmp_path / "build"
    summary = builder.build_release(
        out,
        **ORIGINS,
        d1_state_dir=state_dir,
        worktree=ROOT,
        records=records,
        chunk_size=2,
        now_ms=1_700_000_000_000,
        d1_database_name="test-db",
        r2_bucket="test-bucket",
        beta_banner="1",
    )
    activation = json.loads((out / "activation_inputs.json").read_text(encoding="utf-8"))
    rows = json.loads((out / "content_rows.json").read_text(encoding="utf-8"))

    # Every activate.sql receipt/evidence field is canonically sealed.
    activate_sql = (out / "activate.sql").read_text(encoding="utf-8")
    assert activate_sql.startswith("INSERT INTO release_layouts VALUES (")
    receipt_line = next(
        line for line in activate_sql.splitlines()
        if line.startswith("INSERT INTO public_release_receipts VALUES (")
    )
    raw_literal = re.search(r",'(\{.*\})'\);$", receipt_line).group(1)
    raw_json = raw_literal.replace("''", "'")
    receipt_fields = json.loads(raw_json)
    assert raw_json == builder.canonical_json(receipt_fields)
    assert receipt_fields["prior_release_id"] == BASE_ID
    assert receipt_fields["prior_receipt_sha256"] == BASE_RECEIPT_SHA
    assert receipt_fields["sealed_payload_sha256"] == activation["sealedPayloadSha"]
    assert sha(raw_json) in activate_sql
    assert summary["_stamp"]["receiptId"] == receipt_fields["receipt_id"]

    # stamp-only refreshes timestamps while preserving rows and statement order.
    before_statements = (out / "content.sql").read_text(encoding="utf-8").splitlines()
    before_activate = activate_sql
    first_row_before = before_statements[0]
    result = builder.main(["--stamp-activate-only", "--out", str(out), "--chunk-size", "3"])
    assert result == 0
    after_statements = (out / "content.sql").read_text(encoding="utf-8").splitlines()
    assert after_statements[1:] == before_statements[1:]
    assert after_statements[0] != first_row_before
    assert after_statements[0].startswith("INSERT OR IGNORE INTO public_releases VALUES (")
    assert (out / "activate.sql").read_text(encoding="utf-8") != before_activate
    # Chunking with size 3 rewrote chunks matching content.sql.
    chunks_dir = out / "content_chunks"
    new_chunks = sorted(chunks_dir.glob("chunk_*.sql"))
    assert len(new_chunks) == (len(after_statements) + 2) // 3
    assert "".join(p.read_text(encoding="utf-8") for p in new_chunks) == "\n".join(after_statements) + "\n"
    # No stale chunks: exactly 3 statements each except possibly the last.
    for path in new_chunks[:-1]:
        assert len(path.read_text(encoding="utf-8").splitlines()) == 3


def test_build_refuses_objects_left_by_an_earlier_build(tmp_path):
    out = tmp_path / "build"
    left = out / "r2_objects" / "objects" / "sha256" / ("f" * 64)
    left.parent.mkdir(parents=True)
    left.write_text("earlier", encoding="utf-8")
    with pytest.raises(ValueError, match="already holds objects from an earlier build"):
        builder.build_release(
            out, **ORIGINS, d1_state_dir=write_state_dir(tmp_path / "state"), worktree=ROOT, records=build_records()
        )
    assert left.read_text(encoding="utf-8") == "earlier"
    assert sorted(p.name for p in out.iterdir()) == ["r2_objects"]


def test_build_release_dedupes_against_existing_sets(tmp_path):
    records = build_records()
    state_dir = write_state_dir(
        tmp_path / "state",
        existing_records=[["rec-aaa", BASE_A_VERSION], ["rec-bbb", BASE_B_VERSION], ["rec-bbb", CHANGED_VERSION]],
        existing_search_sets=[["rec-aaa", BASE_A_SEARCH], ["rec-bbb", BASE_B_SEARCH], ["rec-bbb", CHANGED_SEARCH]],
    )
    out = tmp_path / "build"
    summary = builder.build_release(
        out,
        **ORIGINS,
        d1_state_dir=state_dir,
        worktree=ROOT,
        records=records,
        chunk_size=2500,
        now_ms=1_700_000_000_000,
    )
    # Changed record still changes membership, but both its search set and record row exist already.
    assert summary["changes"] == 2
    assert summary["search_changes"] == 1
    content = (out / "content.sql").read_text(encoding="utf-8")
    records_inserts = [line for line in content.splitlines() if "INTO records VALUES" in line]
    assert len(records_inserts) == 1 and "'rec-ccc'" in records_inserts[0]
    set_inserts = [line for line in content.splitlines() if "INTO record_search_sets VALUES" in line]
    assert len(set_inserts) == 1 and "'rec-ccc'" in set_inserts[0]
    membership_inserts = [line for line in content.splitlines() if "INTO release_membership VALUES" in line]
    assert len(membership_inserts) == 2


def test_end_to_end_build_and_sqlite_activate_rollback(tmp_path):
    d1_path = tmp_path / "d1.sqlite"
    seed_connection = seed_d1(d1_path)
    seed_connection.close()
    state_dir = write_state_dir(tmp_path / "state")
    out = tmp_path / "build"
    records = build_records()

    summary = builder.build_release(
        out,
        **ORIGINS,
        d1_state_dir=state_dir,
        worktree=ROOT,
        records=records,
        chunk_size=2,
        now_ms=1_700_000_000_000,
        d1_database_name="test-db",
        r2_bucket="test-bucket",
        beta_banner="0",
    )
    release_id = summary["release_id"]
    assert release_id.startswith("foipop-compact-") and len(release_id) == len("foipop-compact-") + 24
    assert summary["base_release_id"] == BASE_ID
    assert summary["records"] == 3
    assert summary["changes"] == 2          # changed + brand-new
    assert summary["search_changes"] == 2
    assert summary["new_segment_ids"] == [3, 5]

    # Artifacts and deployment inputs.
    for name in [
        "content.sql", "activate.sql", "rollback.sql", "activation_inputs.json",
        "content_rows.json", "r2_upload_manifest.json", "release_summary.json",
        "wrangler-staging.json", "wrangler-prod.json",
    ]:
        assert (out / name).is_file(), name
    chunks = sorted((out / "content_chunks").glob("chunk_*.sql"))
    assert len(chunks) >= 2 and chunks[0].name == "chunk_000.sql"
    content_sql = (out / "content.sql").read_text(encoding="utf-8")
    all_statements = content_sql.splitlines()
    assert len(all_statements) == summary["content_rows"] + 1
    assert all(statement.startswith("INSERT OR IGNORE INTO ") for statement in all_statements)
    assert "".join(path.read_text(encoding="utf-8") for path in chunks) == content_sql
    assert chunks[0].read_text(encoding="utf-8").splitlines()[0].startswith(
        "INSERT OR IGNORE INTO public_releases VALUES ("
    )
    assert not re.search(r"\b(DROP|TRUNCATE|DELETE|UPDATE|INSERT\s+OR\s+REPLACE)\b", content_sql, re.I)
    assert len(chunks[0].read_text(encoding="utf-8").splitlines()) <= 2

    # Release docs and presentation artifacts are canonical and internally consistent.
    manifest_raw = (out / "r2_objects" / "releases" / release_id / "release-manifest.json").read_bytes()
    assert manifest_raw.endswith(b"\n")
    manifest = json.loads(manifest_raw)
    assert manifest["schema"] == "foipop.compact-release-manifest/v2"
    assert manifest["release_id"] == release_id
    assert manifest["membership_base_release_id"] == BASE_ID
    assert manifest["record_count"] == 3
    assert builder.canonical_json(manifest) + "\n" == manifest_raw.decode("utf-8")
    sentinel_raw = (out / "r2_objects" / "releases" / release_id / "release-sentinel.json").read_bytes()
    sentinel = json.loads(sentinel_raw)
    assert sentinel["schema"] == "foipop.compact-store/v2"
    assert sentinel["release_id"] == release_id
    assert sentinel["sealed_payload_sha256"].startswith(release_id.rsplit("-", 1)[-1])
    assert sentinel["manifest_sha256"] == hashlib.sha256(manifest_raw).hexdigest()
    assert builder.canonical_json(sentinel) + "\n" == sentinel_raw.decode("utf-8")

    activation = json.loads((out / "activation_inputs.json").read_text(encoding="utf-8"))
    layout = activation["layoutRow"]
    assert layout["release_id"] == release_id
    assert layout["membership_base_release_id"] == BASE_ID
    assert layout["membership_change_count"] == 2
    assert layout["member_count"] == 3
    assert layout["membership_lineage_json"] == json.dumps([BASE_ID, release_id], separators=(",", ":"))
    assert manifest["presentation_index_sha256"] == layout["presentation_index_sha256"]

    index_raw = (out / "r2_objects" / "objects" / "sha256" / layout["presentation_index_sha256"]).read_bytes()
    index_doc = json.loads(index_raw)
    assert index_doc["schema"] == "foipop.compact-presentation-index/v1"
    assert index_doc["record_count"] == 3
    assert all(key in index_doc["shards"] for key in index_doc["shards"])
    assert index_doc["facets"] == sorted(index_doc["facets"], key=lambda row: (row[0], -row[2], row[1]))
    assert ["redaction_presence", "present", 2] in index_doc["facets"]
    for sid, shard_sha in index_doc["shards"].items():
        shard_path = out / "r2_objects" / "objects" / "sha256" / shard_sha
        shard_doc = json.loads(shard_path.read_bytes())
        assert sid in index_doc["shards"]
        shard_doc_bytes = shard_path.read_bytes()
        assert builder.canonical_json(shard_doc) + "\n" == shard_doc_bytes.decode("utf-8")
        assert hashlib.sha256(shard_doc_bytes).hexdigest() == shard_sha
    upload_keys = {item["key"] for item in json.loads((out / "r2_upload_manifest.json").read_text(encoding="utf-8"))}
    assert f"releases/{release_id}/release-manifest.json" in upload_keys
    assert f"releases/{release_id}/release-sentinel.json" in upload_keys
    assert f"objects/sha256/{layout['presentation_index_sha256']}" in upload_keys
    assert f"objects/sha256/{summary['css_sha256']}" in upload_keys

    staging = json.loads((out / "wrangler-staging.json").read_text(encoding="utf-8"))
    prod = json.loads((out / "wrangler-prod.json").read_text(encoding="utf-8"))
    for config, name, base_url in [
        (staging, "foipop-public-worker-staging", "https://staging.example.org"),
        (prod, "foipop-public-worker", "https://records.example.org"),
    ]:
        assert config["name"] == name
        assert config["vars"]["PUBLIC_RELEASE_ID"] == release_id
        assert config["vars"]["PUBLIC_SERVING_MODE"] == "compact"
        assert config["vars"]["PUBLIC_BETA_BANNER"] == "0"
        assert config["vars"]["PUBLIC_BASE_URL"] == base_url
        assert config["d1_databases"][0]["database_id"] == builder.DEFAULT_D1_DATABASE_ID
        assert config["d1_databases"][0]["database_name"] == "test-db"
        assert config["r2_buckets"][0]["bucket_name"] == "test-bucket"

    assert [route["pattern"] for route in prod["routes"]] == ["records.example.org", "www.records.example.org"]
    assert [route["pattern"] for route in staging["routes"]] == ["staging.example.org"]

    # Execute generated SQL against the seeded temp D1 with real triggers + FTS5.
    connection = sqlite3.connect(d1_path)
    connection.execute("PRAGMA foreign_keys = ON")
    for chunk_path in chunks:
        connection.executescript(chunk_path.read_text(encoding="utf-8"))
    # Replaying insert-only content before activation is idempotent and does not duplicate FTS rows.
    for chunk_path in chunks:
        connection.executescript(chunk_path.read_text(encoding="utf-8"))
    assert connection.execute(
        "SELECT active_release_id FROM public_release_state WHERE state_key = 1"
    ).fetchone()[0] == BASE_ID
    assert connection.execute(
        "SELECT count(*) FROM record_search_fts WHERE record_search_fts MATCH 'zebrafish'"
    ).fetchone()[0] == 1
    assert connection.execute(
        "SELECT min(id), max(id) FROM record_search_segments WHERE record_id = 'rec-ccc'"
    ).fetchone() == (4, 5)

    # Activation fires release_layouts_sealed and passes; state flips base -> new.
    connection.executescript((out / "activate.sql").read_text(encoding="utf-8"))
    state_row = connection.execute(
        "SELECT active_release_id, prior_release_id, worker_deployment_id, activation_receipt_id, activated_at "
        "FROM public_release_state WHERE state_key = 1"
    ).fetchone()
    assert state_row[0] == release_id
    assert state_row[1] == BASE_ID
    assert state_row[2] == f"deploy-{release_id}"
    assert state_row[3] == f"rcpt-{activation['sealedPayloadSha'][:16]}"
    assert state_row[4] == builder._iso_ms(1_700_000_000_000 - 10000)
    layout_row = connection.execute(
        "SELECT membership_change_count, member_count, membership_sha256 FROM release_layouts WHERE release_id = ?",
        (release_id,),
    ).fetchone()
    assert layout_row == (2, 3, layout["membership_sha256"])
    assert connection.execute(
        "SELECT count(*) FROM release_membership WHERE release_id = ?", (release_id,)
    ).fetchone()[0] == 2
    assert connection.execute(
        "SELECT count(*) FROM record_search_fts WHERE record_search_fts MATCH 'alpha'"
    ).fetchone()[0] == 1
    assert connection.execute(
        "SELECT count(*) FROM record_search_fts WHERE record_search_fts MATCH 'segment'"
    ).fetchone()[0] == 1

    # Rollback restores the base release state exactly.
    connection.executescript((out / "rollback.sql").read_text(encoding="utf-8"))
    restored = connection.execute(
        "SELECT active_release_id, prior_release_id, worker_deployment_id, activation_receipt_id, activated_at "
        "FROM public_release_state WHERE state_key = 1"
    ).fetchone()
    assert restored == (BASE_ID, None, BASE_DEPLOY, BASE_RECEIPT_ID, BASE_ACTIVATED)
    connection.close()


def test_render_shard_preserves_ol_start_and_builds_release(tmp_path):
    """End-to-end smoke test invoking compact_successor_render_shard.mjs via build_release."""
    canon_db = tmp_path / "canon.sqlite"
    conn = sqlite3.connect(canon_db)
    conn.executescript(
        """
        CREATE TABLE foipop_packages (
            asset_id TEXT PRIMARY KEY,
            request_number TEXT,
            decision_maker TEXT,
            title TEXT,
            description TEXT,
            publication_date TEXT,
            date_closed TEXT,
            source_url TEXT,
            download_url TEXT,
            pdf_sha256 TEXT,
            page_count INTEGER
        );
        CREATE TABLE foipop_pages (
            asset_id TEXT NOT NULL,
            page_number INTEGER NOT NULL,
            text TEXT,
            text_source TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO foipop_packages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            "3357-nz25", "2026-00001-EDU", "EDU, Education", "Sample list",
            "Sample list continuation", "2026-12-18", "2026-12-18",
            "https://openinformation.novascotia.ca/d/3357-nz25",
            "https://openinformation.novascotia.ca/download/3357-nz25/application%2Fpdf",
            "a" * 64, 1,
        ),
    )
    conn.execute(
        "INSERT INTO foipop_pages VALUES (?,?,?,?)",
        (
            "3357-nz25", 1,
            "Appendix C: Previous Recommendations\n\n"
            "2) Second item continues\n"
            "3) Third item continues\n",
            "embedded_text",
        ),
    )
    conn.commit()
    conn.close()

    state_dir = write_state_dir(tmp_path / "state")
    out = tmp_path / "build"
    page_text = sqlite3.connect(canon_db).execute("SELECT text FROM foipop_pages").fetchone()[0]
    summary = builder.build_release(
        out,
        **ORIGINS,
        d1_state_dir=state_dir,
        db_path=canon_db,
        text_checks=str(write_text_checks(tmp_path / "checks.jsonl", [("3357-nz25", 1, page_text, "clear")])),
        worktree=ROOT,
        shards=1,
        now_ms=1_700_000_000_000,
    )
    assert summary["records"] == 1
    manifest = json.loads(
        (out / "r2_objects/releases" / summary["release_id"] / "release-manifest.json").read_text(encoding="utf-8")
    )
    rec_manifest_sha = manifest["records"][0]["manifest_sha256"]
    rec_manifest = json.loads(
        (out / "r2_objects/objects/sha256" / rec_manifest_sha).read_text(encoding="utf-8")
    )
    html_sha = rec_manifest["formats"]["html"][0]["sha256"]
    html = (out / "r2_objects/objects/sha256" / html_sha).read_text(encoding="utf-8")
    assert '<ol start="2">' in html
    assert "Second item continues" in html
    assert "Third item continues" in html


WORD = "quillwort"
PAGE_TEXT = (
    f"Notes on {WORD}\n\nThe {WORD} survey cites 20(1) and lists [Redacted] entries.\n\n"
    f"| {WORD} | count |\n|---|---|\n| {WORD} | 4 |\n"
)


MASKED_TEXT = "Kept opening words [Redacted] kept closing words"
PLATE = {
    "asset_id": "rec-one", "page_number": 1, "avif_rel": "rec-one/1.avif", "sha256": "b" * 64,
    "mask_applied": True, "caption": f"Chart of {WORD}", "width": 800, "height": 600,
}


def render_one_page(
    tmp_path: Path,
    monkeypatch,
    *,
    text_source: str,
    check: str | None,
    verdict_note: str | None = None,
    checks_file: bool = True,
    **options: str,
) -> tuple[dict, Path]:
    """Build a one-page release. `check` is a status, "stale", or None for no row."""
    db_path = tmp_path / "canon.sqlite"
    connection = sqlite3.connect(db_path)
    connection.executescript(
        """
        CREATE TABLE foipop_packages (asset_id TEXT PRIMARY KEY, request_number TEXT, decision_maker TEXT,
            title TEXT, description TEXT, publication_date TEXT, date_closed TEXT, source_url TEXT,
            download_url TEXT, pdf_sha256 TEXT, page_count INTEGER);
        CREATE TABLE foipop_pages (asset_id TEXT NOT NULL, page_number INTEGER NOT NULL, text TEXT, text_source TEXT);
        """
    )
    connection.execute(
        "INSERT INTO foipop_packages VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("rec-one", "FOI-2026-009", "Synthetic Department", "Invented list", "Invented list",
         "2026-01-02", "2026-01-02", "https://example.invalid/rec-one",
         "https://example.invalid/rec-one.pdf", "a" * 64, 1),
    )
    connection.execute("INSERT INTO foipop_pages VALUES (?,?,?,?)", ("rec-one", 1, PAGE_TEXT, text_source))
    connection.commit()
    connection.close()

    optional: dict[str, str] = dict(options)
    if checks_file:
        rows = []
        if check == "stale":
            rows = [("rec-one", 1, PAGE_TEXT + " earlier", "clear")]
        elif check in ("masked", "masked_stale"):
            stored = PAGE_TEXT + (" earlier" if check == "masked_stale" else "")
            rows = [("rec-one", 1, stored, "masked")]
        elif check is not None:
            rows = [("rec-one", 1, PAGE_TEXT, check)]
        path = write_text_checks(tmp_path / "checks.jsonl", rows)
        if check in ("masked", "masked_stale"):
            row = {**json.loads(path.read_text(encoding="utf-8")), "masked_text": MASKED_TEXT}
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        optional["text_checks"] = str(path)
    if verdict_note is not None:
        verdicts = tmp_path / "verdicts.jsonl"
        verdicts.write_text(
            json.dumps(["rec-one", 1, None, None, None, False, verdict_note, [], []]) + "\n", encoding="utf-8"
        )
        optional["verdicts"] = str(verdicts)
    scans_db = tmp_path / "scans.sqlite"
    connection = sqlite3.connect(scans_db)
    connection.execute("CREATE TABLE page_images (asset_id TEXT, page_number INTEGER, width INTEGER, height INTEGER)")
    connection.execute("INSERT INTO page_images VALUES ('rec-one', 1, 850, 1100)")
    connection.commit()
    connection.close()

    # Keep shard_N.json so it is read back with the other emitted files.
    real_unlink = Path.unlink
    monkeypatch.setattr(
        Path, "unlink",
        lambda self, *a, **k: None if self.name.startswith("shard_") else real_unlink(self, *a, **k),
    )
    out = tmp_path / "build"
    summary = builder.build_release(
        out,
        **ORIGINS,
        d1_state_dir=write_state_dir(tmp_path / "state"),
        db_path=db_path,
        worktree=ROOT,
        shards=1,
        scans_db=str(scans_db),
        now_ms=1_700_000_000_000,
        **optional,
    )
    return summary, out


def emitted_text(out: Path) -> str:
    return "\n".join(p.read_bytes().decode("utf-8") for p in sorted(out.rglob("*")) if p.is_file())


def record_json(out: Path) -> dict:
    for path in (out / "r2_objects/objects/sha256").iterdir():
        raw = path.read_text(encoding="utf-8")
        if raw.startswith("{") and json.loads(raw).get("schema") == "foipop.record-artifact/v1":
            return json.loads(raw)
    raise AssertionError("record JSON not emitted")


@pytest.mark.parametrize(
    ("text_source", "check", "verdict_note"),
    [
        ("embedded_text", "covered", None),
        ("embedded_text", "unsure", None),
        ("embedded_text", None, f"Note about {WORD}"),
        ("embedded_text", "stale", None),
        ("ocr", "covered", f"Note about {WORD}"),
    ],
)
def test_held_page_text_is_in_no_emitted_file(tmp_path, monkeypatch, text_source, check, verdict_note):
    summary, out = render_one_page(
        tmp_path, monkeypatch, text_source=text_source, check=check, verdict_note=verdict_note
    )
    everything = emitted_text(out)
    assert WORD not in everything
    assert (out / "shard_0.json").is_file()
    assert "The text of this page is withheld. View the page image or the official PDF." in everything
    assert "/records/rec-one/pages/1.avif" in everything
    assert summary["text_held_pages"] == 1
    quality = record_json(out)["quality"]
    assert quality["ocr_quality"] == "unusable_ocr"
    assert quality["confidence_bucket"] == "low"
    assert quality["status"] == "unresolved"
    assert quality["public_warning"] == ["reader_text_unavailable"]
    facets = json.loads((out / "shard_0.json").read_text(encoding="utf-8"))[0]["facets"]
    assert not [f for f in facets if f[0] in ("exemption", "has_tables")]


def test_masked_page_publishes_only_the_masked_text(tmp_path, monkeypatch):
    plates = tmp_path / "plates.jsonl"
    plates.write_text(json.dumps(PLATE) + "\n", encoding="utf-8")
    summary, out = render_one_page(
        tmp_path, monkeypatch, text_source="embedded_text", check="masked",
        verdict_note=f"Note about {WORD}", visual_plates=str(plates),
    )
    everything = emitted_text(out)
    assert WORD not in everything
    assert MASKED_TEXT in everything
    assert (summary["text_held_pages"], summary["text_masked_pages"]) == (0, 1)
    quality = record_json(out)["quality"]
    assert quality["confidence_bucket"] == "medium"
    assert "redaction_present" in quality["public_warning"]


def test_masked_row_for_changed_text_holds_the_page(tmp_path, monkeypatch):
    summary, out = render_one_page(tmp_path, monkeypatch, text_source="embedded_text", check="masked_stale")
    everything = emitted_text(out)
    assert WORD not in everything
    assert MASKED_TEXT not in everything
    assert (summary["text_held_pages"], summary["text_masked_pages"]) == (1, 0)


def test_clear_page_text_is_published(tmp_path, monkeypatch):
    summary, out = render_one_page(tmp_path, monkeypatch, text_source="embedded_text", check="clear")
    assert WORD in emitted_text(out)
    assert summary["text_held_pages"] == 0


def test_embedded_text_without_a_checks_file_fails(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="Missing --text-checks"):
        render_one_page(tmp_path, monkeypatch, text_source="embedded_text", check=None, checks_file=False)


@pytest.mark.parametrize(
    ("text_source", "verdict_note", "ocr_quality", "confidence"),
    [
        ("ocr", None, "usable_ocr", "medium"),
        ("rapidocr_invented", None, "usable_ocr", "medium"),
        ("tesseract_tsv_text", "Checked", "usable_ocr", "medium"),
        ("vlm_invented", "Checked", "good_ocr", "medium"),
        ("vlm_invented", None, "good_ocr", "medium"),
        ("embedded_text", None, "embedded_exact", "medium"),
        ("embedded_text", "Checked", "embedded_exact", "high"),
    ],
)
def test_confidence_label_by_text_source(tmp_path, monkeypatch, text_source, verdict_note, ocr_quality, confidence):
    _, out = render_one_page(
        tmp_path, monkeypatch, text_source=text_source, check="clear", verdict_note=verdict_note
    )
    quality = record_json(out)["quality"]
    assert (quality["ocr_quality"], quality["confidence_bucket"]) == (ocr_quality, confidence)
    facets = json.loads((out / "shard_0.json").read_text(encoding="utf-8"))[0]["facets"]
    assert ["confidence_bucket", confidence] in facets
