"""Compact-store tests isolate D's producer boundary, not a second renderer.

The committed checkpoint also records a real C→D sealed integration.
"""
from __future__ import annotations

import hashlib
import csv
import io
import collections
import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "ns-government-watch/scripts"
sys.path.insert(0, str(SCRIPTS))
import foipop_compact_projection as compact
import rebuild_search_projection as search
import verify_foipop_public_release as controls
import export_foipop_public_site_projection as exporter

QUALITY = {"status": "candidate", "public_warning": ["Fixture uncertainty"],
           "ocr_quality": "mixed", "confidence_bucket": "low"}


PRODUCTION_FREE_FLOOR = compact.MIN_FREE_BYTES


@pytest.fixture(autouse=True)
def any_host_disk(monkeypatch):
    """Fixture builds are tiny; the production free-disk floor has its own test below."""
    monkeypatch.setattr(compact, "MIN_FREE_BYTES", 0)


def test_free_floor_refuses_a_nearly_full_disk(monkeypatch, tmp_path):
    assert PRODUCTION_FREE_FLOOR == 64 * 1024**3
    monkeypatch.setattr(compact, "MIN_FREE_BYTES", PRODUCTION_FREE_FLOOR)
    monkeypatch.setattr(compact.shutil, "disk_usage", lambda path: SimpleNamespace(free=PRODUCTION_FREE_FLOOR - 1))
    with pytest.raises(ValueError, match="free floor"):
        compact.free_floor(tmp_path / "out", 0)  # a caller cannot lower the floor


@pytest.fixture
def producer(monkeypatch, tmp_path):
    """A small versioned stand-in; C owns actual content validation/rendering."""
    import foipop_record_artifact as real_artifact

    def validate(root):
        assert root["schema"] == "foipop.record-artifact/v1"

    def block_text(block):
        return block["content"]["text"]

    def render(root, *, stylesheet_url, metadata=None, datasets=None):
        text = "\n\n".join(block_text(b) for b in root["blocks"])
        tables = "".join(f'<section id="table-{escape(d["dataset"]["dataset_id"])}" data-revision="{d["export"]["revision"]}">'
                         f'{escape(d["dataset"]["title"])}</section>' for d in datasets or [])
        return {"html": f'<link rel="stylesheet" href="{stylesheet_url}"><main>{tables}{escape(text)}</main>',
                "text": text, "json": compact.canonical(root) + "\n"}

    def provenance(value, artifact=None, *, seal_context=None):
        if set(value) != {"schema", "evidence"}:
            raise ValueError("private provenance")

    # The record renderer/seal boundary is stubbed above; dataset contract validation
    # stays on the real WP0 implementation so export tests exercise it.
    stub = SimpleNamespace(validate_artifact=validate, render_record=render, block_text=block_text,
                           artifact_text=lambda root: "\n\n".join(block_text(b) for b in root["blocks"]),
                           render_html=lambda root, **kw: render(root, **kw)["html"],
                           validate_public_provenance=provenance,
                           validate_table_dataset=real_artifact.validate_table_dataset,
                           seal_table_dataset=real_artifact.seal_table_dataset,
                           dataset_id=real_artifact.dataset_id, _digest=real_artifact._digest,
                           parse_decimal=real_artifact.parse_decimal, __file__=__file__)
    original = compact.module
    # This suite stubs C's producer/seal boundary; real issuer/export tests live
    # in test_foipop_record_producer.py and test_foipop_artifact_safety.py.
    approval_stub = SimpleNamespace(load_approvals=lambda path, sha, batch: dict.fromkeys(batch["expected_record_ids"]),
                                    check_approval=lambda *args: None)
    monkeypatch.setattr(compact, "module", lambda name: stub if name == "foipop_record_artifact" else
                        approval_stub if name == "foipop_seal_issuer" else original(name))
    # The table page is C's renderer too; a deterministic stand-in keeps D's
    # reproducibility check honest (it must re-derive the same bytes from JSON).
    monkeypatch.setattr(compact, "render_dataset_page", lambda dataset, stylesheet_url, options:
                        f'<link rel="stylesheet" href="{escape(stylesheet_url)}"><main data-page="{escape(compact.canonical(options))}">'
                        f'{escape(dataset["title"] or "")} {dataset["revision"]} {len(dataset["cells"])}</main>')
    css = tmp_path / "fixture.css"
    css.write_text("main { display: block; }\n")
    monkeypatch.setattr(compact, "STYLESHEET_PATH", css)
    return stub


def inputs(path, text="headword " + "évidence " * 6500 + " tailuniqueterm", *, title="Fixture record", datasets=None):
    path.mkdir()
    entries = []
    for rid in ("fixture-1", "shell-2"):
        root = {"schema": "foipop.record-artifact/v1", "record_id": rid,
                "artifact_version": hashlib.sha256(text.encode()).hexdigest(),
                "official_source_url": "https://example.gov/records/" + rid,
                "official_pdf_url": "https://example.gov/" + rid + ".pdf" if rid == "fixture-1" else None,
                "quality": QUALITY, "blocks": [{"id": "b-fixture", "kind": "paragraph", "quality": QUALITY,
                                                  "content": {"text": text}}] if rid == "fixture-1" else [],
                "residuals": [], "provenance_ref": f"/records/{rid}/provenance.json" if rid == "fixture-1" else None}
        root_path = path / f"{rid}.json"
        root_path.write_bytes(compact.encoded(root))
        entries.append({"record_id": rid, "root_path": root_path.name,
                        "root_sha256": compact.file_digest(root_path),
                        "metadata": {"title": title if rid == "fixture-1" else "Zebrashell metadata only",
                                     "request_number": "2026-014", "organization": "Health", "published_date": "2026-10-08"}})
    sidecar = path / "provenance.json"
    sidecar.write_bytes(compact.encoded({"schema": "foipop.public-provenance/v1", "evidence": []}))
    entries[0].update(provenance_path=sidecar.name, provenance_sha256=compact.file_digest(sidecar))
    for rid, value in (datasets or {}).items():
        target = next(entry for entry in entries if entry["record_id"] == rid)
        for index, dataset in enumerate(value if isinstance(value, list) else [value]):
            name = f"{rid}.dataset.json" if index == 0 else f"{rid}.{index}.dataset.json"
            (path / name).write_bytes(compact.encoded(dataset))
            target.setdefault("datasets", []).append({"path": name, "sha256": compact.file_digest(path / name)})
    if datasets:
        write_admissions(path, entries)
    manifest = path / "manifest.json"
    manifest.write_bytes(compact.encoded({"schema": compact.INPUT_SCHEMA, "input_generation_sha256": "a" * 64,
                                         "expected_record_ids": [r["record_id"] for r in entries], "records": entries}))
    return manifest


def write_admissions(path, entries, *, skip=()):
    """A WP4-shaped admission registry for every listed dataset (the issuer's role in these tests)."""
    import foipop_record_artifact as real_artifact
    admissions = []
    for entry in entries:
        root = json.loads((path / entry["root_path"]).read_bytes())
        for item in entry.get("datasets", []):
            dataset = json.loads((path / item["path"]).read_bytes())
            if dataset["dataset_id"] in skip or any(a["dataset_id"] == dataset["dataset_id"] for a in admissions):
                continue
            admissions.append({"schema": compact.DATASET_ADMISSION_SCHEMA, "record_id": dataset["record_id"],
                               "dataset_id": dataset["dataset_id"], "dataset_revision": dataset["revision"],
                               "dataset_sha256": real_artifact._digest(dataset),
                               "official_source_url": root["official_source_url"],
                               "official_pdf_url": root["official_pdf_url"]})
    registry = {"schema": compact.DATASET_ADMISSIONS_SCHEMA, "input_generation_sha256": "b" * 64,
                "admissions": admissions, "rejections": []}
    (path / "dataset-admissions.json").write_bytes(compact.encoded(registry))


def build(tmp_path, producer, name="build", *, source=None, previous=None):
    source = source or inputs(tmp_path / (name + "-input"))
    output = tmp_path / name
    registry = Path(source).parent / "dataset-admissions.json"
    args = SimpleNamespace(record_artifact_manifest=source, output_dir=output,
                           site_base_url="https://example.gov", previous_compact_projection=previous,
                           database=Path("/does-not-exist/canonical.sqlite"),
                           dataset_admission_registry=registry if registry.exists() else None,
                           dataset_admission_sha256=compact.file_digest(registry) if registry.exists() else None)
    result = exporter.build_projection(args)
    return output, result


def active_members(db):
    """The active release's (record_id, artifact_version) pairs through the same lineage
    resolution the Worker uses; the legacy active_* views only see release_records."""
    state = db.execute("SELECT active_release_id FROM public_release_state WHERE state_key=1").fetchone()
    return set(compact.effective_members(db, state[0])) if state else set()


def active_facet_count(db, facet, value=None):
    rows = {(r[0], r[1], r[2]) for r in db.execute(
        "SELECT record_id, artifact_version, value FROM record_facets WHERE facet=?", (facet,))}
    members = active_members(db)
    return len({rid for rid, version, item in rows if (rid, version) in members and value in (None, item)})


def matches(db, term, *, active=False):
    found = {(r[0], r[1]) for r in db.execute(
        "SELECT s.record_id, v.artifact_version FROM record_search_segments s JOIN record_search_fts f ON s.id=f.rowid "
        "JOIN records v ON v.record_id=s.record_id AND v.search_version=s.search_version WHERE record_search_fts MATCH ?", (term,))}
    if active:
        found &= active_members(db)
    return {record_id for record_id, _ in found}


def activate(db, output, now):
    manifest = compact.json_file(output / "release-manifest.json")
    lease = controls.acquire_lease(db, "local-fixture", manifest["release_id"], 60, now)
    check = compact.verify_projection(output)
    evidence = {k: check[k] for k in ("release_id", "manifest_sha256", "sealed_payload_sha256")}
    evidence.update(worker_deployment_id="local-fixture-not-deployed", worker_release_id=check["release_id"],
                    d1_release_id=check["release_id"], r2_release_id=check["release_id"],
                    verified_at=controls.timestamp(now), verification_status="verified")
    path = output / "local-fixture-readiness.json"
    path.write_bytes(compact.encoded(evidence))
    receipt = compact.activate_local(db, output, token=lease["lease_token"], evidence_path=path,
                                    deployment_id=evidence["worker_deployment_id"], now=now)
    controls.release_lease(db, lease["lease_token"], now)
    return receipt


def test_utf8_complete_semantic_segments_and_stable_ids():
    text = "表" * 24000 + " word\nlast"
    rows = list(search.record_search_segments("record", "version", [("stable-block", text)]))
    assert len(rows) > 2
    assert "".join(row["body"] for row in rows) == text
    assert all(len(r["body"].encode()) <= 32768 for r in rows)
    assert all(r["first_block_id"] == r["last_block_id"] == "stable-block" for r in rows)
    assert rows == list(search.record_search_segments("record", "version", [("stable-block", text)]))
    assert len({r["id"] for r in rows}) == len(rows)


def test_sealed_build_tail_shell_facets_and_rebuild(tmp_path, producer):
    output, result = build(tmp_path, producer)
    assert result["record_count"] == 2 and result["active"] is False
    with compact.local_connection(output / "compact.sqlite") as db:
        assert matches(db, "tailuniqueterm") == {"fixture-1"}
        assert matches(db, "Zebrashell") == {"shell-2"}
        assert matches(db, "evidence") == {"fixture-1"}  # unicode61 accent folding
        assert not matches(db, "tailuniqueterm", active=True)
        activate(db, output, datetime(2026, 10, 8, tzinfo=UTC))
        assert matches(db, "tailuniqueterm", active=True) == {"fixture-1"}
        assert active_facet_count(db, "public_warning") == 2
        assert len(active_members(db)) == 2
        assert active_facet_count(db, "source_type", "foipop") == 2
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not names & {"pages", "page_regions", "page_text_layers", "table_cells"}
    with compact.local_connection(tmp_path / "rebuild.sqlite", create=True) as db:
        compact.stage_projection(db, output)
        assert matches(db, "tailuniqueterm") == {"fixture-1"}
        compact.verify_database(db, output)


def test_fts_insert_update_delete_and_rollback_are_transactional(tmp_path, producer):
    output, _ = build(tmp_path, producer)
    with compact.local_connection(output / "compact.sqlite") as db:
        rid, version = db.execute("SELECT record_id,search_version FROM records LIMIT 1").fetchone()
        db.execute("INSERT INTO record_search_segments VALUES (42,?,?,999,'b','b','mixed','[]','oldtoken','x')", (rid, version))
        db.commit()
        assert matches(db, "oldtoken") == {rid}
        db.execute("UPDATE record_search_segments SET body='newtoken' WHERE id=42")
        assert not matches(db, "oldtoken") and matches(db, "newtoken") == {rid}
        db.rollback()
        assert matches(db, "oldtoken") == {rid} and not matches(db, "newtoken")
        db.execute("DELETE FROM record_search_segments WHERE id=42")
        assert not matches(db, "oldtoken")
        db.commit()
        compact.verify_database(db, output)


def test_presentation_changes_write_zero_search_rows(tmp_path, producer):
    source = inputs(tmp_path / "inputs")
    first, _ = build(tmp_path, producer, "first", source=source)
    compact.STYLESHEET_PATH.write_text("main { color: blue; }\n")
    second, result = build(tmp_path, producer, "css", source=source, previous=first)
    # CSS/renderer identity lives only in the R2 presentation manifests: no D1 content row,
    # no membership row and no membership level changes; only the release + layout rows.
    assert result["delta"]["changed_record_ids"] == []
    assert result["delta"]["content_row_writes"] == dict.fromkeys(compact.CONTENT_TABLES, 0)
    assert result["membership"] == {"base_release_id": compact.json_file(first / "release-manifest.json")["release_id"],
                                    "lineage_depth": 1, "change_count": 0, "member_count": 2, "root": False}
    assert result["write_estimate"]["ordinary_rows_plus_indexes"] == 4
    old, new = (compact.json_file(path / "release-manifest.json") for path in (first, second))
    assert old["records"] == new["records"] and compact.release_lineage(new) == compact.release_lineage(old)
    assert compact.record_manifest_path(first, "fixture-1") != compact.record_manifest_path(second, "fixture-1")
    compact.verify_delta(second, first)
    with compact.local_connection(first / "compact.sqlite") as db:
        before = [tuple(r) for r in db.execute("SELECT * FROM record_search_fts_data ORDER BY id")]
        writes = compact.stage_projection(db, second)
        assert {table for table, count in writes.items() if count} == {"public_releases", "release_layouts"}
        assert before == [tuple(r) for r in db.execute("SELECT * FROM record_search_fts_data ORDER BY id")]
        assert compact.effective_members(db, new["release_id"]) == compact.effective_members(db, old["release_id"])
    # Source artifact versions also include renderer/lockfile/SVG identities.
    batch = compact.json_file(source)
    for entry in batch["records"]:
        path = source.parent / entry["root_path"]
        root = compact.json_file(path)
        root["artifact_version"] = "b" * 64
        path.write_bytes(compact.encoded(root))
        entry["root_sha256"] = compact.file_digest(path)
    source.write_bytes(compact.encoded(batch))
    _, result = build(tmp_path, producer, "renderer", source=source, previous=second)
    assert result["delta"]["content_row_writes"] == dict.fromkeys(compact.CONTENT_TABLES, 0)
    assert result["membership"]["change_count"] == 0


def test_only_changed_text_record_gets_new_search_set(tmp_path, producer):
    first, _ = build(tmp_path, producer, "first")
    source = inputs(tmp_path / "changed-input", text="changedtext")
    # Change precisely one record, including its source/build identity.
    shell = source.parent / "shell-2.json"
    shell.write_bytes((tmp_path / "first-input/shell-2.json").read_bytes())
    batch = compact.json_file(source)
    batch["records"][1]["root_sha256"] = compact.file_digest(shell)
    source.write_bytes(compact.encoded(batch))
    second, result = build(tmp_path, producer, "second", source=source, previous=first)
    assert result["delta"]["changed_record_ids"] == ["fixture-1"]
    for table in compact.CONTENT_TABLES:
        assert {r["record_id"] for r in compact.jsonl(second / "delta" / f"{table}.jsonl")} == {"fixture-1"}
    assert result["delta"]["content_row_writes"]["record_search_sets"] == 1


def test_search_revision_covers_selection_layer_anchors_and_warnings():
    runs = [{"text": "same text", "layer": "mixed", "target_id": "b-one"}]
    base = search.search_content_revision(runs, {"warning": "uncertain", "visibility": "public"})
    for key, value in [("text", "other text"), ("layer", "source"), ("target_id", "b-two")]:
        assert search.search_content_revision([{**runs[0], key: value}], {"warning": "uncertain", "visibility": "public"}) != base
    assert search.search_content_revision(runs, {"warning": "changed", "visibility": "public"}) != base
    assert search.search_content_revision(runs, {"warning": "uncertain", "visibility": "private"}) != base


@pytest.mark.parametrize("failure", ["render_record", "block_text"])
def test_record_failure_seals_shell_and_reuses_successes(tmp_path, producer, monkeypatch, failure):
    source = inputs(tmp_path / "inputs", text="must-not-leak-on-failure")
    original = getattr(producer, failure)
    def broken(value, **kwargs):
        if value.get("record_id") == "fixture-1" or value.get("id") == "b-fixture":
            raise RuntimeError("must-not-leak-exception")
        return original(value, **kwargs)
    monkeypatch.setattr(producer, failure, broken)
    first, result = build(tmp_path, producer, "first", source=source)
    assert result["record_count"] == 2
    assert result["completeness"]["failed_shell_records"] == 1
    assert result["completeness"]["records_with_residuals"] == 1
    rows = list(compact.jsonl(first / "d1_jsonl/records.jsonl"))
    row = next(r for r in rows if r["record_id"] == "fixture-1")
    record = compact.json_file(compact.record_manifest_path(first, row["record_id"]))
    assert record["build_status"] == "failed_shell"
    assert record["quality"]["status"] == "unresolved"
    html = (first / "r2_objects" / record["formats"]["html"][0]["object_key"]).read_text()
    assert "https://example.gov/fixture-1.pdf" in html
    assert "must-not-leak" not in html
    assert "provenance" not in record["formats"]
    assert "must-not-leak" not in (first / "d1_jsonl/record_search_segments.jsonl").read_text()
    monkeypatch.setattr(producer, failure, original)
    second, result = build(tmp_path, producer, "retry", source=source, previous=first)
    assert result["completeness"]["reused_records"] == 1
    assert result["completeness"]["failed_shell_records"] == 0
    assert compact.verify_delta(second, first)["changed_record_count"] == 1


def test_restart_cache_and_validation_before_reuse(tmp_path, producer, monkeypatch):
    source = inputs(tmp_path / "inputs")
    first, _ = build(tmp_path, producer, "first", source=source)
    def no_render(*args, **kwargs):
        raise AssertionError("unchanged record spawned renderer")
    monkeypatch.setattr(producer, "render_record", no_render)
    _, result = build(tmp_path, producer, "retry", source=source)
    assert result["completeness"]["reused_records"] == 2
    def reject(root):
        raise ValueError("redaction identity rejection")
    monkeypatch.setattr(producer, "validate_artifact", reject)
    with pytest.raises(ValueError, match="redaction identity"):
        build(tmp_path, producer, "rejected", source=source)
    assert not (tmp_path / "rejected/release-manifest.json").exists()


def test_cache_rejects_cross_record_json_even_with_valid_checkpoint_hash(tmp_path, producer):
    import foipop_compact_render_cache as cache
    source = inputs(tmp_path / "inputs")
    build(tmp_path, producer, "first", source=source)
    for path in (tmp_path / "compact-render-cache").glob("*.json"):
        saved = compact.json_file(path)
        if saved["payload"]["record_id"] != "fixture-1":
            continue
        root = json.loads(saved["payload"]["rendered"]["json"])
        root["record_id"] = "shell-2"
        saved["payload"]["rendered"]["json"] = compact.canonical(root)
        saved["sha256"] = cache.digest(saved["payload"])
        path.write_bytes(compact.encoded(saved))
    _, result = build(tmp_path, producer, "retry", source=source)
    assert result["completeness"]["reused_records"] == 1
    assert result["completeness"]["rendered_records"] == 1


def test_late_identity_rejection_retains_prior_success_checkpoint(tmp_path, producer, monkeypatch):
    source = inputs(tmp_path / "inputs")
    original = producer.validate_artifact
    def reject_second(root):
        if root["record_id"] == "shell-2":
            raise ValueError("identity rejection")
        original(root)
    monkeypatch.setattr(producer, "validate_artifact", reject_second)
    with pytest.raises(ValueError, match="identity rejection"):
        build(tmp_path, producer, "interrupted", source=source)
    assert len(list((tmp_path / "compact-render-cache").glob("*.json"))) == 1
    monkeypatch.setattr(producer, "validate_artifact", original)
    _, result = build(tmp_path, producer, "retry", source=source)
    assert result["completeness"]["reused_records"] == 1
    assert result["completeness"]["rendered_records"] == 1


def test_failure_shell_validates_with_real_artifact_contract():
    import foipop_record_artifact as actual
    import foipop_compact_render_cache as cache
    root = compact.json_file(SCRIPTS.parent / "record-artifacts/fixtures/record.json")
    root["blocks"][0]["quality"]["public_warning"].append("Local uncertainty")
    # The recovery boundary only accepts a validated root.
    root = actual.assemble_record(record_id=root["record_id"], official_source_url=root["official_source_url"],
                                  official_pdf_url=root["official_pdf_url"], quality=root["quality"],
                                  blocks=root["blocks"], provenance_ref=root["provenance_ref"])
    shell, rendered = cache.failed_render_shell(root, {"title": "Synthetic failure"})
    actual.validate_artifact(shell)
    # Free-text warnings are never echoed; they render as the generic host notice.
    assert "Local uncertainty" not in rendered["html"]
    import foipop_public_notices as notices
    assert escape(notices.NOTICES["extraction_limit_unclassified"]) in rendered["html"]
    assert notices.NOTICES["redaction_present"] in rendered["html"]
    assert rendered["html"].count(notices.NOTICES["extraction_limit_unclassified"]) <= 1
    assert shell["residuals"] and not shell["blocks"]
    assert rendered["json"] == actual.canonical_json(shell) + "\n"


def test_segment_maps_are_bounded_and_cover_actual_unicode_offsets():
    runs = [{"text": "😀 prefix", "layer": "mixed", "target_id": "first"},
            {"text": "hitneedle", "layer": "mixed", "target_id": "second"}]
    rows = list(search.record_search_segments("record", "search", runs))
    assert json.loads(rows[0]["anchor_map_json"]) == [[0, "first"], [10, "second"]]
    rows = list(search.record_search_segments("record", "search", [(str(i), "x") for i in range(1000)]))
    assert len(rows) == 8
    assert all(len(json.loads(r["anchor_map_json"])) <= 128 for r in rows)


def test_unchanged_hash_noop_and_staged_version_activation(tmp_path, producer):
    source = inputs(tmp_path / "inputs")
    first, _ = build(tmp_path, producer, "first", source=source)
    second, same = build(tmp_path, producer, "same", source=source, previous=first)
    assert same["delta"]["content_row_writes"] == dict.fromkeys(compact.CONTENT_TABLES, 0)
    old, new = (compact.json_file(path / "release-manifest.json") for path in (first, second))
    # Same content and presentation: same members and objects; only the base binding differs.
    assert new["records"] == old["records"] and new["objects"] == old["objects"]
    assert new["layout"]["membership_change_count"] == 0 and compact.release_lineage(new) == compact.release_lineage(old)
    changed_source = inputs(tmp_path / "changed-input", text="replacementtoken")
    changed, delta = build(tmp_path, producer, "changed", source=changed_source, previous=first)
    # This fixture deliberately changes both roots' source version; both versions stage.
    assert "fixture-1" in delta["delta"]["changed_record_ids"]
    with compact.local_connection(first / "compact.sqlite") as db:
        now = datetime(2026, 10, 8, tzinfo=UTC)
        activate(db, first, now)
        before = db.total_changes
        assert {t for t, n in compact.stage_projection(db, second).items() if n} == {"public_releases", "release_layouts"}
        assert db.total_changes == before + 2
        compact.stage_projection(db, changed)
        assert matches(db, "tailuniqueterm", active=True) == {"fixture-1"}
        assert not matches(db, "replacementtoken", active=True)
        activate(db, changed, now + timedelta(seconds=2))
        assert not matches(db, "tailuniqueterm", active=True)
        assert matches(db, "replacementtoken", active=True) == {"fixture-1"}
        assert matches(db, "tailuniqueterm") == {"fixture-1"}  # old postings retained for rollback
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM public_release_receipts")


def test_metadata_only_change_versions_the_pointer(tmp_path, producer):
    a, _ = build(tmp_path, producer, "first", source=inputs(tmp_path / "a", title="Before"))
    b, summary = build(tmp_path, producer, "second", source=inputs(tmp_path / "b", title="After"), previous=a)
    assert summary["delta"]["changed_record_ids"] == ["fixture-1"]
    assert summary["delta"]["unchanged_record_count"] == 1
    assert compact.verify_delta(b, a)["changed_record_count"] == 1
    with (b / "delta/records.jsonl").open("ab") as stream:
        stream.write(b"{}\n")
    with pytest.raises(ValueError, match="delta row bytes"):
        compact.verify_delta(b, a)


@pytest.mark.parametrize("member", ["object", "sentinel", "control", "segments", "membership", "layout", "base", "extra"])
def test_seal_rejects_tampering(tmp_path, producer, member):
    output, _ = build(tmp_path, producer)
    manifest = compact.json_file(output / "release-manifest.json")
    control = compact.release_row(manifest, compact.file_digest(output / "release-manifest.json"))
    path = {"object": output / "r2_objects" / manifest["objects"][0]["object_key"],
            "sentinel": output / "r2_objects" / control["sentinel_key"],
            "control": output / "d1_jsonl/public_releases.jsonl",
            "segments": output / "d1_jsonl/record_search_segments.jsonl",
            "membership": output / "d1_jsonl/release_membership.jsonl",
            "layout": output / "d1_jsonl/release_layouts.jsonl",
            "base": output / "membership/base.jsonl",
            "extra": output / "r2_objects/extra"}[member]
    path.write_bytes(b"{}\n")
    with pytest.raises(ValueError):
        compact.verify_projection(output)


def test_encoding_type_membership_and_source_links_are_verified(tmp_path, producer):
    output, _ = build(tmp_path, producer)
    manifest = compact.json_file(output / "release-manifest.json")
    encoded = next(d for d in manifest["objects"] if d["content_encoding"] == "gzip")
    with pytest.raises(ValueError, match="size/hash"):
        compact.check_object(output / "r2_objects", {**encoded, "logical_sha256": "0" * 64})
    with pytest.raises(ValueError, match="encoding"):
        compact.check_object(output / "r2_objects", {**encoded, "content_encoding": "br"})
    for row in compact.jsonl(output / "d1_jsonl/records.jsonl"):
        root = compact.json_file(compact.record_manifest_path(output, row["record_id"]))
        assert root["official_source_url"] == row["official_source_url"]
        assert root["quality"] == QUALITY
        assert root["assets"][0]["content_type"] == "text/css; charset=utf-8"


def test_input_population_drift_and_private_provenance_fail_closed(tmp_path, producer):
    source = inputs(tmp_path / "input")
    manifest = compact.json_file(source)
    manifest["expected_record_ids"].append("missing-record")
    source.write_bytes(compact.encoded(manifest))
    with pytest.raises(ValueError, match="omits"):
        build(tmp_path, producer, source=source)
    manifest["expected_record_ids"].pop()
    manifest["records"][0]["root_sha256"] = "0" * 64
    source.write_bytes(compact.encoded(manifest))
    with pytest.raises(ValueError, match="hash drift"):
        build(tmp_path, producer, "drift", source=source)
    manifest["records"][0]["root_sha256"] = compact.file_digest(source.parent / manifest["records"][0]["root_path"])
    sidecar = source.parent / "provenance.json"
    sidecar.write_bytes(compact.encoded({"schema": "foipop.public-provenance/v1", "evidence": [], "raw_attempt": "private"}))
    manifest["records"][0]["provenance_sha256"] = compact.file_digest(sidecar)
    source.write_bytes(compact.encoded(manifest))
    with pytest.raises(ValueError, match="private provenance"):
        build(tmp_path, producer, "private", source=source)


def test_new_activation_cannot_remove_active_records(tmp_path, producer):
    first, _ = build(tmp_path, producer, "first")
    source = inputs(tmp_path / "smaller-input")
    batch = compact.json_file(source)
    batch["expected_record_ids"] = batch["expected_record_ids"][:1]
    batch["records"] = batch["records"][:1]
    source.write_bytes(compact.encoded(batch))
    smaller, _ = build(tmp_path, producer, "smaller", source=source)
    with compact.local_connection(first / "compact.sqlite") as db:
        now = datetime(2026, 10, 8, tzinfo=UTC)
        activate(db, first, now)
        compact.stage_projection(db, smaller)
        with pytest.raises(ValueError, match="silently remove"):
            activate(db, smaller, now + timedelta(seconds=2))
        assert len(active_members(db)) == 2


def add_record(source, record_id, title):
    """Append one more sealed record (a copy of the shell) to an input manifest."""
    batch = compact.json_file(source)
    shell = next(entry for entry in batch["records"] if entry["record_id"] == "shell-2")
    root = compact.json_file(source.parent / shell["root_path"])
    root["record_id"] = record_id
    path = source.parent / f"{record_id}.json"
    path.write_bytes(compact.encoded(root))
    batch["expected_record_ids"].append(record_id)
    batch["records"].append({**shell, "record_id": record_id, "root_path": path.name, "root_sha256": compact.file_digest(path),
                             "metadata": {**shell["metadata"], "title": title}})
    source.write_bytes(compact.encoded(batch))


def test_membership_is_a_delta_chain_and_presentation_adds_no_level(tmp_path, producer, monkeypatch):
    issuer = compact.module("foipop_seal_issuer")
    monkeypatch.setattr(issuer, "load_approvals", lambda *_a, **_k: collections.defaultdict(dict))
    monkeypatch.setattr(issuer, "check_approval", lambda *_a, **_k: None)
    source = inputs(tmp_path / "inputs")
    a, root = build(tmp_path, producer, "a", source=source)
    assert root["membership"] == {"base_release_id": None, "lineage_depth": 1, "change_count": 2, "member_count": 2, "root": True}
    add_record(source, "third-3", "Third record")
    b, grown = build(tmp_path, producer, "b", source=source, previous=a)
    # Only the new record gets a membership row; the two others are inherited from A.
    assert grown["membership"]["change_count"] == 1 and grown["membership"]["lineage_depth"] == 2
    assert [r["record_id"] for r in compact.jsonl(b / "d1_jsonl/release_membership.jsonl")] == ["third-3"]
    assert grown["write_estimate"]["membership_rows"] == 1
    compact.STYLESHEET_PATH.write_text("main { color: green; }\n")
    c, restyled = build(tmp_path, producer, "c", source=source, previous=b)
    assert restyled["membership"]["change_count"] == 0 and restyled["membership"]["lineage_depth"] == 2
    assert restyled["delta"]["content_row_writes"] == dict.fromkeys(compact.CONTENT_TABLES, 0)
    manifests = {name: compact.json_file(path / "release-manifest.json") for name, path in (("a", a), ("b", b), ("c", c))}
    assert compact.release_lineage(manifests["c"]) == [manifests["a"]["release_id"], manifests["b"]["release_id"]]
    # A content change to one inherited record overrides only that record at the new level.
    batch = compact.json_file(source)
    next(entry for entry in batch["records"] if entry["record_id"] == "third-3")["metadata"]["title"] = "Third, retitled"
    source.write_bytes(compact.encoded(batch))
    d, changed = build(tmp_path, producer, "d", source=source, previous=c)
    assert [r["record_id"] for r in compact.jsonl(d / "d1_jsonl/release_membership.jsonl")] == ["third-3"]
    manifests["d"] = compact.json_file(d / "release-manifest.json")
    with compact.local_connection(a / "compact.sqlite") as db:
        now = datetime(2026, 10, 8, tzinfo=UTC)
        activate(db, a, now)
        for step, path in enumerate((b, c, d), start=1):
            compact.stage_projection(db, path)
            activate(db, path, now + timedelta(seconds=2 * step))
            expected = sorted((r["record_id"], r["artifact_version"]) for r in compact.json_file(path / "release-manifest.json")["records"])
            assert compact.effective_members(db, compact.json_file(path / "release-manifest.json")["release_id"]) == expected
            assert active_members(db) == set(expected)
        # Prior releases are untouched: B still resolves to its own sealed members.
        assert compact.effective_members(db, manifests["b"]["release_id"]) == sorted(
            (r["record_id"], r["artifact_version"]) for r in manifests["b"]["records"])
        assert db.execute("SELECT count(*) FROM release_membership").fetchone()[0] == 2 + 1 + 0 + 1
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE release_membership SET artifact_version=artifact_version")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM release_layouts")
    # Dropping a record cannot be expressed as a chained delta; a root may be built instead.
    smaller = inputs(tmp_path / "smaller-input")
    with pytest.raises(ValueError, match="cannot silently remove|cannot remove"):
        build(tmp_path, producer, "e", source=smaller, previous=d)
    args_root = SimpleNamespace(record_artifact_manifest=source, output_dir=tmp_path / "f", site_base_url="https://example.gov",
                                previous_compact_projection=d, membership_root=True, database=Path("/does-not-exist"))
    rooted = exporter.build_projection(args_root)
    assert rooted["membership"] == {"base_release_id": manifests["d"]["release_id"], "lineage_depth": 1,
                                    "change_count": 3, "member_count": 3, "root": True}


def test_layout_rejects_presentation_and_membership_tampering(tmp_path, producer):
    output, _ = build(tmp_path, producer)
    manifest = compact.json_file(output / "release-manifest.json")
    shard_index = compact.json_file(output / "r2_objects" / manifest["layout"]["presentation_index"]["object_key"])
    shard = output / "r2_objects/objects/sha256" / next(iter(shard_index["shards"].values()))
    shard.write_bytes(shard.read_bytes().replace(b"content_version", b"content_versiom"))
    with pytest.raises(ValueError):
        compact.verify_projection(output)


def test_layout_seals_facet_counts_and_its_layout_row_digest(tmp_path, producer):
    """Review 2026-10-13: the index seals the release's facet counts (P2-1) and the control
    seals the exact layout row (P1-1), so neither can drift from what D1 holds."""
    output, _ = build(tmp_path, producer)
    manifest = compact.json_file(output / "release-manifest.json")
    index = compact.json_file(output / "r2_objects" / manifest["layout"]["presentation_index"]["object_key"])
    members = {m["record_id"]: m["artifact_version"] for m in manifest["records"]}
    facets = [f for f in compact.jsonl(output / "d1_jsonl/record_facets.jsonl") if members.get(f["record_id"]) == f["artifact_version"]]
    assert index["facets"] == compact.facet_counts((f["record_id"], f["facet"], f["value"]) for f in facets)
    assert ["source_type", "foipop", len(members)] in index["facets"]
    row = next(compact.jsonl(output / "d1_jsonl/public_releases.jsonl"))
    control = json.loads(row["manifest_json"])
    assert "layout_sha256" not in row
    assert control["layout_sha256"] == compact.digest(compact.encoded(next(compact.jsonl(output / "d1_jsonl/release_layouts.jsonl"))))
    sentinel = output / "r2_objects" / row["sentinel_key"]
    assert sentinel.read_bytes() == compact.encoded(control)


def test_compact_rejects_canonical_write_flag_and_wrong_lease(tmp_path, producer):
    with pytest.raises(ValueError, match="never writes canonical"):
        exporter.build_projection(SimpleNamespace(record_artifact_manifest=Path("unused"), apply_local_search_chunks=True))
    output, _ = build(tmp_path, producer)
    with compact.local_connection(output / "compact.sqlite") as db:
        verification = compact.verify_projection(output)
        now = datetime(2026, 10, 8, tzinfo=UTC)
        with pytest.raises(ValueError, match="lease"):
            controls.active_lease(db, "not-a-lease", now, verification["release_id"])
        db.execute("UPDATE record_search_segments SET body='corruption' WHERE id=(SELECT min(id) FROM record_search_segments)")
        db.commit()
        with pytest.raises(ValueError, match="staged record_search_segments"):
            compact.verify_database(db, output)


def test_selected_text_budget_is_read_only_and_measures_rows_and_bytes():
    """F01 proposal: the completeness budget is measured, never written."""
    rows = list(search.record_search_segments("record", "version", [("b-1", "évidence " * 4000)]))
    rows += list(search.record_search_segments("record-2", "version", [("b-2", "other text")]))
    budget = search.selected_text_budget(rows)

    assert budget["records"] == 2
    assert budget["segments"] == len(rows)
    assert budget["body_bytes"] == sum(len(r["body"].encode("utf-8")) for r in rows)
    assert budget["body_bytes_per_record"] == budget["body_bytes"] // 2
    assert budget["largest_segment_bytes"] == 32768
    assert budget["jsonl_bytes"] > budget["body_bytes"]
    # Measuring must not mutate the supplied rows.
    assert "".join(r["body"] for r in rows).startswith("évidence")


# ---- WP6 dataset export: JSON, CSV, catalogue, search join, canary ----------

FIXTURE_DATASET = SCRIPTS.parent / "record-artifacts/fixtures/table-dataset.json"


def _witness(ancestry, read, receipt):
    return {"ancestry": ancestry, "tool": {"name": "pdfplumber" if ancestry == "pdf_text_layer" else "tesseract",
            "version": "0"}, "read": read, "receipt_sha256": receipt}


def _verified(cid, row, col, raw, *, span=(1, 1), role="data"):
    return {"id": cid, "part": "part-0", "row": row, "column": col, "rowspan": span[0], "colspan": span[1],
            "role": role, "headers": [], "unit": "", "source_bbox": [0.0, 0.0, 0.5, 0.5], "raw": raw,
            "value": None, "state": "present", "basis": "printed", "verification": "verified", "reason": None,
            "witnesses": [_witness("pdf_text_layer", raw, "1" * 64), _witness("raster_ocr", raw, "2" * 64)]}


def _rewrite(dataset, cell_id, raw, value):
    cell = next(c for c in dataset["cells"] if c["id"] == cell_id)
    cell["raw"], cell["value"] = raw, value
    for witness in cell["witnesses"]:
        if witness["ancestry"] in ("pdf_text_layer", "raster_ocr", "adjudication"):
            witness["read"] = raw
    return dataset


def formula_dataset(record_id):
    """The WP0 fixture with formula-led and residual cells, official URLs left to bind."""
    import foipop_record_artifact as real
    dataset = json.loads(FIXTURE_DATASET.read_text())
    dataset["record_id"] = record_id
    dataset["block_id"] = None
    dataset["official_source_url"] = None
    dataset["official_pdf_url"] = None
    dataset["dataset_id"] = real.dataset_id(record_id, dataset["parts"][0]["pdf_sha256"], 3, "native-table:3:0")
    _rewrite(dataset, "cell-3", "=SUM(A1)", None)
    _rewrite(dataset, "cell-4", "+12.50", "12.50")
    _rewrite(dataset, "cell-7", "-0.50", "-0.50")
    _rewrite(dataset, "cell-13", "@label", None)
    return real.seal_table_dataset(dataset)


def spanning_dataset(record_id):
    """A complete WP0 grid whose merged header is not a clean unspanned lattice."""
    import foipop_record_artifact as real
    return real.seal_table_dataset({
        "schema": "foipop.table-dataset/v1",
        "dataset_id": real.dataset_id(record_id, "c" * 64, 3, "native-table:3:0"),
        "record_id": record_id, "block_id": None, "official_source_url": None, "official_pdf_url": None,
        "title": "Spanning fixture",
        "parts": [{"id": "part-0", "pdf_sha256": "c" * 64, "page_number": 3, "bbox": [0.0, 0.0, 1.0, 1.0],
                   "transform": {"mediabox": [0, 0, 612, 792], "cropbox": [0, 0, 612, 792], "rotation": 0,
                                 "raster_sha256": None, "raster_width": None, "raster_height": None}}],
        "row_count": 2, "column_count": 2,
        "cells": [_verified("cell-0", 0, 0, "Combined", span=(1, 2), role="column_header"),
                  _verified("cell-1", 1, 0, "A"), _verified("cell-2", 1, 1, "B")], "notes": []})


def unverified_header_dataset(record_id):
    """The WP0 fixture with an unverified column header reading."""
    import foipop_record_artifact as real
    dataset = json.loads(FIXTURE_DATASET.read_text())
    dataset.update(record_id=record_id, block_id=None, official_source_url=None, official_pdf_url=None)
    dataset["dataset_id"] = real.dataset_id(record_id, dataset["parts"][0]["pdf_sha256"], 3, "native-table:3:0")
    header = next(cell for cell in dataset["cells"] if cell["id"] == "cell-2")
    header["verification"], header["reason"] = "unverified", "ocr_disagree"
    return real.seal_table_dataset(dataset)


def total_row_dataset(record_id):
    """Header, two body rows and a printed total row (56ur p.88 shape), marked by WP3."""
    import foipop_record_artifact as real
    cells = [_verified("cell-0", 0, 0, "Description", role="column_header"),
             _verified("cell-1", 0, 1, "Amount", role="column_header")]
    for row, (label, amount) in enumerate([("PATCH A", "9,288.44"), ("PATCH B", "16,072.90"),
                                           ("Eastern Total", "25,361.34")], start=1):
        cells.append(_verified(f"cell-{len(cells)}", row, 0, label))
        amount_cell = _verified(f"cell-{len(cells)}", row, 1, amount)
        amount_cell.update(value=amount.replace(",", ""), format={"locale": "en-CA", "unit": "", "percent": "none"})
        cells.append(amount_cell)
    return real.seal_table_dataset({
        "schema": "foipop.table-dataset/v1",
        "dataset_id": real.dataset_id(record_id, "c" * 64, 88, "native-table:88:0"),
        "record_id": record_id, "block_id": None, "official_source_url": None, "official_pdf_url": None,
        "title": "Table, PDF page 88",
        "parts": [{"id": "part-0", "pdf_sha256": "c" * 64, "page_number": 88, "bbox": [0.0, 0.0, 1.0, 1.0],
                   "transform": {"mediabox": [0, 0, 612, 792], "cropbox": [0, 0, 612, 792], "rotation": 0,
                                 "raster_sha256": None, "raster_width": None, "raster_height": None}}],
        "row_count": 4, "column_count": 2, "cells": cells, "notes": [],
        "row_kinds": [{"row": 3, "kind": "total", "evidence": ["printed_emphasis", "printed_label"],
                       "cells": ["cell-6", "cell-7"]}]})


def test_printed_total_rows_are_marked_in_both_csvs_and_left_out_of_sums():
    """Gap 3 (56ur p.88): a printed total keeps its verified value, carries its row kind in
    the long and wide CSV, and is excluded from any column sum."""
    import foipop_record_artifact as real
    dataset = total_row_dataset("56ur-xadt")
    real.validate_table_dataset(dataset)
    public = compact.public_dataset_readings(dataset)
    assert public["row_kinds"] == dataset["row_kinds"]
    long_rows = compact.dataset_long_rows(public)
    header = long_rows[0]
    assert header[-2:] == ["row_kind", "caption"]
    kinds = {row[header.index("cell_id")]: row[header.index("row_kind")] for row in long_rows[1:]}
    assert kinds == {"cell-0": "header", "cell-1": "header", "cell-2": "data", "cell-3": "data",
                     "cell-4": "data", "cell-5": "data", "cell-6": "total", "cell-7": "total"}
    total = next(row for row in long_rows[1:] if row[header.index("cell_id")] == "cell-7")
    assert total[header.index("raw")] == "25,361.34" and total[header.index("value")] == "25361.34"
    wide = compact.dataset_wide_rows(public)
    assert wide[0] == ["Description", "Amount", "row_kind"]
    assert wide[-1] == ["Eastern Total", "25,361.34", "total"] and wide[1][-1] == "data"
    amounts = [real.summable_decimal(public, c) for c in public["cells"] if c["column"] == 1 and c["role"] == "data"]
    assert amounts == ["9288.44", "16072.90", None]
    assert real.plottable_decimal(public["cells"][7]) == "25361.34"  # still verified as printed


def test_a_printed_caption_rides_in_the_long_csv_and_the_public_json():
    """Gap 4: the WP3-witnessed caption is public (JSON), repeated in the long CSV like the
    title, and is never a wide-CSV column."""
    import foipop_record_artifact as real
    dataset = total_row_dataset("icfv-2z7u")
    read = "Asset: VT 44 (Lindsay)R95306"
    dataset["parts"][0]["bbox"][1] = 0.1                    # the caption prints above the table
    for cell in dataset["cells"]:
        cell["source_bbox"] = [0.0, 0.1, 0.5, 0.5]
    dataset["caption"] = {"text": read, "part": "part-0", "source_bbox": [0.08, 0.02, 0.4, 0.08],
                          "witnesses": [_witness("pdf_text_layer", read, "1" * 64), _witness("raster_ocr", read, "2" * 64)]}
    dataset = real.seal_table_dataset(dataset)
    real.validate_table_dataset(dataset)
    public = compact.public_dataset_readings(dataset)
    assert public["caption"] == dataset["caption"]
    long_rows = compact.dataset_long_rows(public)
    assert long_rows[0][-1] == "caption" and {row[-1] for row in long_rows[1:]} == {read}
    assert read not in compact.dataset_wide_rows(public)[0]
    without = compact.dataset_long_rows(compact.public_dataset_readings(total_row_dataset("x")))
    assert {row[-1] for row in without[1:]} == {""}


def dataset_object(output, entry, name):
    return (output / "r2_objects" / entry["formats"][name][0]["object_key"]).read_bytes()


def test_dataset_export_json_csv_catalogue_and_search(tmp_path, producer):
    source = inputs(tmp_path / "input", datasets={"fixture-1": formula_dataset("fixture-1")})
    output, result = build(tmp_path, producer, "dataset", source=source)
    record_row = next(r for r in compact.jsonl(output / "d1_jsonl/records.jsonl") if r["record_id"] == "fixture-1")
    record = compact.json_file(compact.record_manifest_path(output, record_row["record_id"]))
    assert len(record["datasets"]) == 1
    entry = record["datasets"][0]
    assert entry["source_revision"] != entry["revision"] and entry["topology_complete"] is True
    assert set(entry["formats"]) == {"json", "long_csv", "wide_csv", "html"}
    assert entry["csv"]["formula_neutralisation"] == "apostrophe-prefix"

    exported = compact.json_file(output / "r2_objects" / entry["formats"]["json"][0]["object_key"])
    assert exported["official_source_url"] == "https://example.gov/records/fixture-1"
    assert exported["official_pdf_url"] == "https://example.gov/fixture-1.pdf"
    cells_by_id = {cell["id"]: cell for cell in exported["cells"]}
    assert cells_by_id["cell-7"]["raw"] == "-0.50"  # JSON keeps a verified reading exact
    # A non-verified reading never reaches the public JSON: no raw, no value, no witness read.
    assert cells_by_id["cell-8"]["raw"] == "not verified — see PDF p.3"
    assert cells_by_id["cell-8"]["value"] is None and cells_by_id["cell-8"]["witnesses"] == []
    assert cells_by_id["cell-14"]["raw"] == "not verified — see PDF p.4"
    assert cells_by_id["cell-10"]["raw"] == "" and cells_by_id["cell-10"]["value"] is None
    assert "555.00" not in json.dumps(exported, ensure_ascii=False)

    long_rows = list(csv.reader(io.StringIO(dataset_object(output, entry, "long_csv").decode("utf-8"))))
    header = long_rows[0]
    by_cell = {row[header.index("cell_id")]: row for row in long_rows[1:]}
    value_of = lambda cid, column: by_cell[cid][header.index(column)]
    assert value_of("cell-3", "raw") == "'=SUM(A1)"  # a leading sigil is still neutralised
    assert value_of("cell-4", "raw") == "+12.50" and value_of("cell-4", "value") == "12.50"
    assert value_of("cell-7", "raw") == "-0.50" and value_of("cell-7", "value") == "-0.50"
    assert value_of("cell-13", "raw") == "'@label"
    # A non-verified cell is never a CSV number, 0 or blank.
    assert value_of("cell-8", "raw") == "not verified — see PDF p.3" and value_of("cell-8", "value") == ""
    assert value_of("cell-14", "raw") == "not verified — see PDF p.4"
    assert value_of("cell-10", "verification") == "residual" and value_of("cell-10", "value") == ""
    assert value_of("cell-10", "display") == "not verified — see PDF p.4"
    assert value_of("cell-11", "display") == "not verified — see PDF p.4"

    wide_rows = list(csv.reader(io.StringIO(dataset_object(output, entry, "wide_csv").decode("utf-8"))))
    assert wide_rows[0] == ["Facility", "Year", "Amount ($)", "row_kind"]
    assert wide_rows[3][1] == "not verified — see PDF p.4" and wide_rows[3][2] == "not verified — see PDF p.4"
    assert {row[-1] for row in wide_rows[1:]} == {"data"}
    assert {value_of(cid, "row_kind") for cid in by_cell} == {"header", "data"}

    catalogue = compact.json_file(output / "r2_objects"
                                  / compact.json_file(output / "release-manifest.json")["catalogue"]["formats"]["json"][0]["object_key"])
    assert catalogue["schema"] == "foipop.dataset-catalogue/v1" and len(catalogue["datasets"]) == 1
    assert catalogue["datasets"][0]["dataset_id"] == entry["dataset_id"]
    compact.verify_projection(output)

    with compact.local_connection(output / "compact.sqlite") as db:
        assert matches(db, "Harbour") == {"fixture-1"}  # dataset text joins the record
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not any("dataset" in name for name in names)
    assert result["datasets"]["count"] == 1 and result["datasets"]["d1_rows"] == 2  # source + derived segment
    assert result["datasets"]["wide_csv_count"] == 1 and result["datasets"]["r2_stored_bytes"] > 0
    # An unchanged rebuild writes no content rows and binds the dataset objects in the sealed delta.
    second, same = build(tmp_path, producer, "dataset-again", source=source, previous=output)
    assert same["delta"]["content_row_writes"] == dict.fromkeys(compact.CONTENT_TABLES, 0)
    assert same["delta"]["new_object_count"] == 0
    compact.verify_delta(second, output)


def test_dataset_export_no_wide_csv_for_merged_topology(tmp_path, producer):
    source = inputs(tmp_path / "input", datasets={"fixture-1": spanning_dataset("fixture-1")})
    output, _ = build(tmp_path, producer, "spanning", source=source)
    record_row = next(r for r in compact.jsonl(output / "d1_jsonl/records.jsonl") if r["record_id"] == "fixture-1")
    record = compact.json_file(compact.record_manifest_path(output, record_row["record_id"]))
    entry = record["datasets"][0]
    assert entry["topology_complete"] is False and set(entry["formats"]) == {"json", "long_csv", "html"}
    compact.verify_projection(output)
    with pytest.raises(ValueError):
        (output / "r2_objects" / entry["formats"]["long_csv"][0]["object_key"]).write_bytes(b"tampered\n")
        compact.verify_projection(output)


@pytest.mark.parametrize("case", ["record_mismatch", "no_official_pdf", "unknown_field"])
def test_dataset_export_fails_closed(tmp_path, producer, case):
    if case == "record_mismatch":
        dataset, rid = formula_dataset("other-record"), "fixture-1"
        match = "record identity"
    elif case == "no_official_pdf":
        dataset, rid = formula_dataset("shell-2"), "shell-2"
        match = "official source and PDF URLs"
    else:
        dataset = formula_dataset("fixture-1")
        dataset["private_note"] = "must not ship"
        rid = "fixture-1"
        match = "schema"
    with pytest.raises(ValueError, match=match):
        build(tmp_path, producer, f"{case}-out", source=inputs(tmp_path / f"{case}-input", datasets={rid: dataset}))


def test_public_surface_canary_never_leaves_a_candidate(tmp_path, producer):
    canary = "PRIVATE-CANARY-7f3a-do-not-publish"
    source = inputs(tmp_path / "input", datasets={"fixture-1": formula_dataset("fixture-1")})
    (source.parent / "candidate.json").write_text('{"raw_notes": "' + canary + '"}')
    output, _ = build(tmp_path, producer, "canary", source=source)
    surfaces = [path.read_bytes() for path in (output / "r2_objects").rglob("*") if path.is_file()]
    surfaces += [path.read_bytes() for path in (output / "d1_jsonl").iterdir() if path.is_file()]
    surfaces += [(output / name).read_bytes() for name in ("summary.json", "release-manifest.json", "build-checkpoint.json")]
    with compact.local_connection(output / "compact.sqlite") as db:
        surfaces += [row[0].encode("utf-8") for row in db.execute("SELECT body FROM record_search_segments")]
    assert all(canary.encode("utf-8") not in blob for blob in surfaces)


def test_dataset_formats_use_the_shared_keys(tmp_path, producer):
    """The dataset manifest exposes json/long_csv/wide_csv plus the table page (html); wide_csv is optional."""
    assert set(compact.DATASET_FORMAT_TYPES) == {"json", "long_csv", "wide_csv", "html"}
    output, _ = build(tmp_path, producer, "format-keys",
                      source=inputs(tmp_path / "format-input", datasets={"fixture-1": formula_dataset("fixture-1")}))
    row = next(r for r in compact.jsonl(output / "d1_jsonl/records.jsonl") if r["record_id"] == "fixture-1")
    entry = compact.json_file(compact.record_manifest_path(output, row["record_id"]))["datasets"][0]
    assert set(entry["formats"]) == {"json", "long_csv", "wide_csv", "html"} and entry["topology_complete"] is True
    spanning, _ = build(tmp_path, producer, "format-span",
                        source=inputs(tmp_path / "span-input", datasets={"fixture-1": spanning_dataset("fixture-1")}))
    span_row = next(r for r in compact.jsonl(spanning / "d1_jsonl/records.jsonl") if r["record_id"] == "fixture-1")
    span_entry = compact.json_file(compact.record_manifest_path(spanning, span_row["record_id"]))["datasets"][0]
    assert set(span_entry["formats"]) == {"json", "long_csv", "html"} and span_entry["topology_complete"] is False


def test_csv_neutralise_keeps_bare_numbers_and_a_leading_line_feed():
    assert compact.csv_neutralise("-0.50") == "-0.50"
    assert compact.csv_neutralise("+12.50") == "+12.50"
    assert compact.csv_neutralise("12.50") == "12.50"
    assert compact.csv_neutralise("-0.50 CAD") == "'-0.50 CAD"  # not a bare number
    assert compact.csv_neutralise("=1+1") == "'=1+1"
    assert compact.csv_neutralise("\n=1") == "'\n=1"
    assert compact.csv_neutralise("\r=1") == "'\r=1"


def test_dataset_unverified_readings_never_reach_any_public_surface(tmp_path, producer):
    """No non-verified raw or value in JSON, long CSV, wide header or the FTS body."""
    source = inputs(tmp_path / "input", datasets={"fixture-1": unverified_header_dataset("fixture-1")})
    output, _ = build(tmp_path, producer, "unverified", source=source)
    row = next(r for r in compact.jsonl(output / "d1_jsonl/records.jsonl") if r["record_id"] == "fixture-1")
    entry = compact.json_file(compact.record_manifest_path(output, row["record_id"]))["datasets"][0]
    exported = compact.json_file(output / "r2_objects" / entry["formats"]["json"][0]["object_key"])
    body = json.dumps(exported, ensure_ascii=False)
    assert "Amount ($)" not in body and "555.00" not in body
    assert all(cell["value"] is None and cell["witnesses"] == []
               for cell in exported["cells"] if cell["verification"] != "verified")
    assert next(cell for cell in exported["cells"] if cell["id"] == "cell-2")["raw"] == "not verified — see PDF p.3"

    long_csv = dataset_object(output, entry, "long_csv").decode("utf-8")
    assert "Amount ($)" not in long_csv and "555.00" not in long_csv
    wide_rows = list(csv.reader(io.StringIO(dataset_object(output, entry, "wide_csv").decode("utf-8"))))
    assert wide_rows[0] == ["Facility", "Year", "not verified — see PDF p.3", "row_kind"]

    segments = " ".join(r["body"] for r in compact.jsonl(output / "d1_jsonl/record_search_segments.jsonl"))
    assert "555.00" not in segments and "Amount ($)" not in segments
    assert "Harbour A" in segments  # verified text stays searchable
    compact.verify_projection(output)


def test_dataset_search_anchors_are_record_page_ids(tmp_path, producer):
    # The table card (or embedded table) id, which the record page always prints; a
    # text-only record has no page-N section for a page anchor to land on.
    assert compact.dataset_search_anchor({"dataset_id": "ds-a", "block_id": "b-table", "parts": [{"page_number": 3}]}) == "table-ds-a"
    assert compact.dataset_search_anchor({"dataset_id": "ds-b", "block_id": None, "parts": [{"page_number": 5}]}) == "table-ds-b"
    source = inputs(tmp_path / "input", datasets={"fixture-1": formula_dataset("fixture-1")})
    output, _ = build(tmp_path, producer, "anchors", source=source)
    targets = set()
    for segment in compact.jsonl(output / "d1_jsonl/record_search_segments.jsonl"):
        targets.update(target for _, target in json.loads(segment["anchor_map_json"]))
    record_row = next(r for r in compact.jsonl(output / "d1_jsonl/records.jsonl") if r["record_id"] == "fixture-1")
    record = compact.json_file(compact.record_manifest_path(output, record_row["record_id"]))
    html = (output / "r2_objects" / record["formats"]["html"][0]["object_key"]).read_text()
    table_targets = {t for t in targets if t.startswith("table-")}
    assert table_targets == {f"table-{record['datasets'][0]['dataset_id']}"} and "record" in targets
    assert all(f'id="{t}"' in html for t in table_targets)  # the hit lands on a real record-page id
    assert not any(target.startswith("ds-") for target in targets)


def test_dataset_table_page_is_a_pinned_reproducible_object(tmp_path, producer, monkeypatch):
    source = inputs(tmp_path / "input", datasets={"fixture-1": formula_dataset("fixture-1")})
    output, result = build(tmp_path, producer, "page", source=source)
    record_row = next(r for r in compact.jsonl(output / "d1_jsonl/records.jsonl") if r["record_id"] == "fixture-1")
    record = compact.json_file(compact.record_manifest_path(output, record_row["record_id"]))
    entry = record["datasets"][0]
    variants = entry["formats"]["html"]
    assert [v["content_encoding"] for v in variants] == ["identity", "gzip"]
    assert variants[0]["content_type"] == "text/html; charset=utf-8"
    page = dataset_object(output, entry, "html").decode("utf-8")
    css = next(d for d in record["assets"] if d["content_type"].startswith("text/css"))
    assert f'href="/records/fixture-1/objects/{css["sha256"]}"' in page  # a stylesheet the record already serves
    options = compact.dataset_page_options("fixture-1", {"dataset_id": entry["dataset_id"], "revision": entry["revision"]},
                                           set(entry["formats"]), request_number="2026-014", site_base_url="https://example.gov")
    assert escape(compact.canonical(options)) in page
    assert options["datasetExport"] == {"dataset_id": entry["dataset_id"], "revision": entry["revision"],
                                        "formats": {"json": {}, "long_csv": {}, "wide_csv": {}, "html": {}}}
    assert options["recordURL"] == "/records/fixture-1" and options["requestNumber"] == "2026-014"
    assert options["siteOrigin"] == "https://example.gov"
    assert result["datasets"]["page_html_bytes"] == variants[0]["logical_byte_size"]
    assert entry["revision"] in page
    compact.verify_projection(output)
    # A page the renderer would no longer derive from the sealed JSON fails verification.
    real = compact.render_dataset_page
    monkeypatch.setattr(compact, "render_dataset_page", lambda *a: real(*a).replace("<main", "<main hidden"))
    with pytest.raises(ValueError, match="dataset page is not reproducible"):
        compact.verify_projection(output)
    # An earlier sealed release stays readable after a renderer change; its bytes are still hash-checked.
    compact.verify_projection(output, sealed_prior=True)
    page_path = output / "r2_objects" / variants[0]["object_key"]
    page_path.write_bytes(page_path.read_bytes().replace(b"<main", b"<main hidden"))
    with pytest.raises(ValueError, match="size/hash mismatch"):
        compact.verify_projection(output, sealed_prior=True)


def test_dataset_duplicate_id_fails_closed(tmp_path, producer):
    dataset = formula_dataset("fixture-1")
    source = inputs(tmp_path / "input", datasets={"fixture-1": [dataset, dict(dataset)]})
    with pytest.raises(ValueError, match="duplicate dataset_id"):
        build(tmp_path, producer, "duplicate", source=source)


def test_dataset_order_follows_dataset_id_not_input_path(tmp_path, producer):
    artifact = compact.module("foipop_record_artifact")
    first = formula_dataset("fixture-1")
    second = json.loads(json.dumps(first))
    for part in second["parts"]:
        part["pdf_sha256"] = "d" * 64
    second["dataset_id"] = artifact.dataset_id("fixture-1", "d" * 64, 3, "native-table:3:0")
    second = artifact.seal_table_dataset(second)
    smaller, larger = sorted([first, second], key=lambda dataset: dataset["dataset_id"])
    assert smaller["dataset_id"] != larger["dataset_id"]
    source = inputs(tmp_path / "input")
    manifest = json.loads(source.read_text())
    record = manifest["records"][0]
    # The identity-larger dataset is listed first by path, so input order is the reverse of identity order.
    for name, document in (("a.dataset.json", larger), ("b.dataset.json", smaller)):
        (source.parent / name).write_bytes(compact.encoded(document))
        record.setdefault("datasets", []).append({"path": name, "sha256": compact.file_digest(source.parent / name)})
    source.write_bytes(compact.encoded(manifest))
    write_admissions(source.parent, manifest["records"])
    output, _ = build(tmp_path, producer, "ordered", source=source)
    row = next(r for r in compact.jsonl(output / "d1_jsonl/records.jsonl") if r["record_id"] == "fixture-1")
    ids = [entry["dataset_id"] for entry in compact.json_file(compact.record_manifest_path(output, row["record_id"]))["datasets"]]
    assert ids == sorted(ids) == [smaller["dataset_id"], larger["dataset_id"]]
    compact.verify_projection(output)


def test_dataset_d1_rows_measures_the_search_segment_delta(tmp_path, producer):
    _, with_dataset = build(tmp_path, producer, "with-dataset",
                            source=inputs(tmp_path / "with-input", datasets={"fixture-1": formula_dataset("fixture-1")}))
    _, without = build(tmp_path, producer, "without-dataset", source=inputs(tmp_path / "without-input"))
    assert with_dataset["rows"]["record_search_segments"] - without["rows"]["record_search_segments"] == 2
    assert with_dataset["datasets"]["d1_rows"] == 2  # measured, not a hard-coded zero
    assert "measured" in with_dataset["datasets"]["note"]


@pytest.mark.parametrize("case", ["no-registry", "not-admitted", "rejected-only", "edited-after-admission",
                                  "registry-drift", "foreign-record-admission"])
def test_only_wp4_admitted_datasets_are_projected(tmp_path, producer, case):
    """review-3 P1-4: the projection reads the pinned WP4 registry; anything else fails closed."""
    dataset = formula_dataset("fixture-1")
    source = inputs(tmp_path / "input", datasets={"fixture-1": dataset})
    registry_path = source.parent / "dataset-admissions.json"
    registry = json.loads(registry_path.read_bytes())
    manifest = json.loads(source.read_bytes())
    if case == "no-registry":
        registry_path.unlink()
    elif case == "not-admitted":
        registry["admissions"] = []
    elif case == "rejected-only":
        registry["rejections"] = [{"dataset_id": dataset["dataset_id"], "reason": "selector_receipt_not_reproducible"}]
        registry["admissions"] = []
    elif case == "edited-after-admission":
        edited = _rewrite(json.loads(json.dumps(dataset)), "cell-4", "+99.50", "99.50")
        edited = compact.module("foipop_record_artifact").seal_table_dataset(edited)
        name = manifest["records"][0]["datasets"][0]["path"]
        (source.parent / name).write_bytes(compact.encoded(edited))
        manifest["records"][0]["datasets"][0]["sha256"] = compact.file_digest(source.parent / name)
        source.write_bytes(compact.encoded(manifest))
    elif case == "foreign-record-admission":
        registry["admissions"][0]["record_id"] = "shell-2"
    if case not in ("no-registry", "edited-after-admission"):
        registry_path.write_bytes(compact.encoded(registry))
    args = SimpleNamespace(record_artifact_manifest=source, output_dir=tmp_path / "out",
                           site_base_url="https://example.gov", previous_compact_projection=None,
                           database=Path("/does-not-exist/canonical.sqlite"),
                           dataset_admission_registry=registry_path if case != "no-registry" else None,
                           dataset_admission_sha256=("0" * 64 if case == "registry-drift" else
                                                     compact.file_digest(registry_path) if registry_path.exists() else None))
    if case == "registry-drift":
        registry_path.write_bytes(compact.encoded(registry))
    with pytest.raises(ValueError, match="admission|admitted"):
        exporter.build_projection(args)


def test_admitted_dataset_renders_in_its_record_page_with_the_manifest_revision(tmp_path, producer):
    source = inputs(tmp_path / "input", datasets={"fixture-1": formula_dataset("fixture-1")})
    output, result = build(tmp_path, producer, "page", source=source)
    assert result["datasets"]["admission_registry_sha256"] == compact.file_digest(source.parent / "dataset-admissions.json")
    row = next(r for r in compact.jsonl(output / "d1_jsonl/records.jsonl") if r["record_id"] == "fixture-1")
    record = compact.json_file(compact.record_manifest_path(output, row["record_id"]))
    entry = record["datasets"][0]
    html = (output / "r2_objects" / record["formats"]["html"][0]["object_key"]).read_bytes().decode("utf-8")
    assert f'id="table-{entry["dataset_id"]}" data-revision="{entry["revision"]}"' in html
    shell = next(r for r in compact.jsonl(output / "d1_jsonl/records.jsonl") if r["record_id"] == "shell-2")
    shell_record = compact.json_file(compact.record_manifest_path(output, shell["record_id"]))
    assert shell_record["datasets"] == []
    compact.verify_projection(output)


def test_real_renderer_draws_the_pinned_table_page():
    """No stand-in: the trusted renderer CLI turns the public JSON into the table page."""
    dataset = json.loads((SCRIPTS.parent / "record-artifacts/fixtures/table-dataset.json").read_text())
    options = compact.dataset_page_options(dataset["record_id"], dataset, {"json", "long_csv", "wide_csv"},
                                           request_number="2026-014", site_base_url="https://example.gov/")
    css = "/records/x/objects/" + "a" * 64
    page = compact.render_dataset_page(dataset, css, options)
    root = f"/records/{dataset['record_id']}/datasets/{dataset['dataset_id']}/{dataset['revision']}"
    assert page.startswith("<!doctype html>") and f'href="{css}"' in page
    for suffix in (".csv", ".wide.csv", ".json"):
        assert f'href="{root}{suffix}"' in page
    assert f"Research copy: NS-FOI, https://example.gov{root}, table {dataset['dataset_id']}" in page
    assert f'href="/records/{dataset["record_id"]}#table-{dataset["dataset_id"]}"' in page
    assert page == compact.render_dataset_page(dataset, css, options)  # deterministic


def test_dataset_page_span_and_catalogue_name_rows_not_the_inherited_heading_page():
    """Review-final P1-A: a continuation's header-only part (p.4) is not a page of rows."""
    parts = [{"id": "part-0", "page_number": 4}, {"id": "part-1", "page_number": 228}]
    cells = [{"part": "part-0", "role": "column_header"}, {"part": "part-1", "role": "data"}]
    assert compact.dataset_data_pages({"parts": parts, "cells": cells}) == (228, 228)
    assert compact.dataset_data_pages({"parts": parts[1:], "cells": cells[1:]}) == (228, 228)
    lined = [{"id": "part-0", "page_number": 3}, {"id": "part-1", "page_number": 4}]
    assert compact.dataset_data_pages({"parts": lined, "cells": [
        {"part": "part-0", "role": "column_header"}, {"part": "part-0", "role": "data"},
        {"part": "part-1", "role": "data"}]}) == (3, 4)
    entry = {"record_id": "4uyg-6v4k", "dataset_id": "ds-" + "a" * 32, "title": "Table, PDF pages 4-228",
             "page_first": 228, "page_last": 228, "coverage": {"verified": 1, "total": 2},
             "official_source_url": None, "official_pdf_url": None}
    page = compact.catalogue_html([entry])
    assert ">Table from PDF page 228</a>" in page and "4-228" not in page and "p.228<" in page
    printed = compact.catalogue_html([dict(entry, title="Incidents by facility", page_first=3, page_last=11)])
    assert ">Incidents by facility</a>" in printed and "p.3–11" in printed
    # Gap 1: the reissued selector title names the data page and the heading page apart.
    reissued = compact.catalogue_html([dict(entry, title="Table, PDF page 228 (column headings on page 4)")])
    assert ">Table from PDF page 228</a>" in reissued and "column headings" not in reissued
    spanned = compact.catalogue_html([dict(entry, title="Table, PDF pages 3 to 11", page_first=3, page_last=11)])
    assert ">Table from PDF pages 3 to 11</a>" in spanned


def test_related_releases_json_wires_published_neighbours_only(tmp_path, producer, monkeypatch):
    import foipop_record_artifact as real_artifact
    stub = compact.module("foipop_record_artifact")
    seen = {}

    base_render = stub.render_record

    def render_record(root, *, related_releases=None, **kw):
        seen[root["record_id"]] = related_releases
        out = base_render(root, **kw)
        out["html"] += "".join(f'<a href="/records/{r["asset_id"]}">' for r in related_releases or [])
        return out

    monkeypatch.setattr(stub, "related_release_items", real_artifact.related_release_items, raising=False)
    monkeypatch.setattr(stub, "render_record", render_record)
    monkeypatch.setattr(stub, "render_html", lambda root, **kw: render_record(root, **kw)["html"])
    source = inputs(tmp_path / "input")
    related = tmp_path / "related.json"
    related.write_text(json.dumps({"fixture-1": [
        {"asset_id": "shell-2", "request_number": "2026-014", "department": "Health", "score": 0.91},
        {"asset_id": "fixture-1", "score": 0.99},          # self
        {"asset_id": "not-published", "score": 0.95},      # outside this release
        {"asset_id": "Bad ID!", "score": 0.97}]}))         # invalid id
    args = SimpleNamespace(record_artifact_manifest=source, output_dir=tmp_path / "out",
                           site_base_url="https://example.gov", previous_compact_projection=None,
                           database=Path("/does-not-exist/canonical.sqlite"),
                           dataset_admission_registry=None, dataset_admission_sha256=None,
                           related_releases_json=related)
    result = exporter.build_projection(args)
    assert seen["fixture-1"] == [{"asset_id": "shell-2", "request_number": "2026-014",
                                  "department": "Health", "score": 0.91}]
    assert seen["shell-2"] is None
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    stats = summary["related_releases"]
    assert stats["records_with_related"] == 1 and stats["cards"] == 1
    assert stats["source_sha256"] == hashlib.sha256(related.read_bytes()).hexdigest()
    assert result["record_count"] == 2
    assert summary["completeness"]["failed_shell_records"] == 0


def test_wave3_exemption_table_and_visual_facets(monkeypatch):
    """#120: cited sections, tables and visuals become record facets."""
    import foipop_exemptions as exemptions

    assert exemptions.cited("Withheld under s. 20(1) and 21(1)(a); see section 16.") == {"20(1)", "21(1)", "16"}
    assert exemptions.cited("Room 120(1) and s20(1)x") == set()

    def block(kind, content):
        return {"id": f"b-{kind}", "kind": kind, "content": content, "quality": {}, "evidence_refs": []}

    root = {
        "official_pdf_url": "https://example.test/a.pdf",
        "blocks": [
            block("paragraph", {"text": "Information severed under s.20(1)."}),
            block("table", {"rows": [["Reason", "s. 14(1)"]]}),
            block("chart", {"title": "Deaths by Month"}),
        ],
    }
    rows = compact.facet_rows("rec-1", "v1", {"organization": "Health"}, {}, root)
    got = {(r["facet"], r["value"]) for r in rows}
    assert {("exemption", "20(1)"), ("exemption", "14(1)"), ("has_tables", "1"), ("has_visuals", "1")} <= got

    root["blocks"] = root["blocks"][:1]
    got = {(r["facet"], r["value"]) for r in compact.facet_rows("rec-1", "v1", {"organization": "Health"}, {}, root)}
    assert not {f for f, _ in got} & {"has_tables", "has_visuals"}


def test_badge_honesty_manifest_rides_on_page_scans_into_the_renderer(tmp_path, producer, monkeypatch):
    """#152 W2-C: W2-B's prefer_scan_default/quality_note reach render.ts via page_scans."""
    stub = compact.module("foipop_record_artifact")
    seen = {}
    base_render = stub.render_record

    def render_record(root, *, page_scans=None, **kw):
        seen[root["record_id"]] = page_scans
        return base_render(root, **kw)

    monkeypatch.setattr(stub, "render_record", render_record)
    monkeypatch.setattr(stub, "render_html", lambda root, **kw: render_record(root, **kw)["html"])
    scans = tmp_path / "scans.sqlite"
    with sqlite3.connect(scans) as db:
        db.execute("CREATE TABLE page_images (asset_id TEXT, page_number INTEGER, width INTEGER, height INTEGER)")
        db.executemany("INSERT INTO page_images VALUES (?, ?, ?, ?)",
                       [("fixture-1", 1, 1700, 2200), ("fixture-1", 2, 1700, 2200)])
    manifest = tmp_path / "badge-honesty.jsonl"
    manifest.write_text("\n".join(json.dumps(r) for r in [
        {"asset_id": "fixture-1", "page_number": 1, "prefer_scan_default": True,
         "quality_note": "Parts of this page may be redacted but are not marked in the text.",
         "warnings": ["redaction_omission"], "fabricated_redaction_region_ids": []},
        {"asset_id": "no-scan-record", "page_number": 1, "prefer_scan_default": True, "quality_note": None},
    ]) + "\n")
    args = SimpleNamespace(record_artifact_manifest=inputs(tmp_path / "input"), output_dir=tmp_path / "out",
                           site_base_url="https://example.gov", previous_compact_projection=None,
                           database=Path("/does-not-exist/canonical.sqlite"),
                           dataset_admission_registry=None, dataset_admission_sha256=None,
                           page_scans_state=scans, badge_honesty_manifest=manifest)
    exporter.build_projection(args)
    assert seen["fixture-1"] == [
        {"page": 1, "width": 1700, "height": 2200, "prefer_scan_default": True,
         "quality_note": "Parts of this page may be redacted but are not marked in the text."},
        {"page": 2, "width": 1700, "height": 2200},
    ]
    stats = json.loads((tmp_path / "out" / "summary.json").read_text())["page_scans"]
    assert stats["prefer_scan_default"] == 1 and stats["quality_notes"] == 1


def test_badge_honesty_manifest_rejects_a_non_boolean_scan_default(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"asset_id": "a", "page_number": 1, "prefer_scan_default": "yes"}) + "\n")
    with pytest.raises(ValueError, match="prefer_scan_default"):
        compact.load_badge_honesty_manifest(bad)
