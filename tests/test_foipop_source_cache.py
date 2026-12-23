from __future__ import annotations

import importlib.util
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "ns-government-watch" / "scripts" / "foipop_source_cache.py"


def load_module():
    spec = importlib.util.spec_from_file_location("foipop_source_cache", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stamp(seconds: int = 0) -> datetime:
    return datetime(2026, 7, 23, 12, 0, 0, tzinfo=UTC) + timedelta(seconds=seconds)


def asset(module, asset_id: str, data: bytes, local_path: str, accessed: str = "2026-07-20T00:00:00Z"):
    return module.Asset(
        asset_id=asset_id,
        local_path=local_path,
        remote_ref=f"immutable/{asset_id}",
        byte_size=len(data),
        sha256=module.hashlib.sha256(data).hexdigest(),
        last_accessed_at=accessed,
    )


def proof(item, now: datetime, kind: str = "remote"):
    row = {"asset_id": item.asset_id, "sha256": item.sha256, "byte_size": item.byte_size, "verified_at": now.isoformat().replace("+00:00", "Z")}
    if kind == "remote":
        row |= {"remote_ref": item.remote_ref, "archive_identity": "archive-20260723", "inventory_ref": "inventory-sha256:abc", "check_ref": "check-sha256:def"}
    elif kind == "readback": row["readback_ref"] = "readback-sha256:ghi"
    else: row["recovery_ref"] = "recovery-sha256:jkl"
    return row


def evidence(module, item, now: datetime):
    return ({item.asset_id: proof(item, now, "remote")}, {item.asset_id: proof(item, now, "readback")}, {item.asset_id: proof(item, now, "recovery")})


def test_catalog_rejects_duplicate_identity_and_destination_ambiguity(tmp_path: Path) -> None:
    module = load_module()
    digest = "a" * 64
    catalog = tmp_path / "catalog.jsonl"
    catalog.write_text(
        "\n".join(
            json.dumps({"asset_id": name, "local_path": "same.pdf", "remote_ref": f"drive/{name}", "byte_size": 1, "sha256": digest})
            for name in ("a", "b")
        ) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(module.SourceCacheError, match="destination ambiguity"):
        module.load_catalog(catalog)


@pytest.mark.parametrize("asset_id,local_path", [("../escape", "a.pdf"), ("asset-a", "./a.pdf")])
def test_catalog_rejects_unsafe_asset_and_canonical_path_alias(tmp_path: Path, asset_id: str, local_path: str) -> None:
    module = load_module()
    catalog = tmp_path / "catalog.jsonl"
    catalog.write_text(json.dumps({"asset_id": asset_id, "local_path": local_path, "remote_ref": "archive/a", "byte_size": 1, "sha256": "a" * 64}) + "\n")
    with pytest.raises(module.SourceCacheError):
        module.load_catalog(catalog)


def test_hydrate_hash_mismatch_preserves_target_and_valid_stream_promotes_atomically(tmp_path: Path) -> None:
    module = load_module()
    cache = tmp_path / "cache"
    item = asset(module, "asset-a", b"verified bytes", "pdfs/a.pdf")
    target = cache / item.local_path

    with pytest.raises(module.SourceCacheError, match="identity mismatch"):
        module.hydrate(item, cache, io.BytesIO(b"wrong"))
    assert not target.exists()
    assert not list((cache / "pdfs").glob("*.stage-*"))

    receipt = module.hydrate(item, cache, io.BytesIO(b"verified bytes"))
    assert target.read_bytes() == b"verified bytes"
    assert receipt == {"event": "hydrated", "asset_id": "asset-a", "byte_size": 14, "sha256": item.sha256, "cache_state": "promoted"}
    with pytest.raises(module.SourceCacheError, match="target already exists"):
        module.hydrate(item, cache, io.BytesIO(b"verified bytes"))


def test_hydrate_target_race_never_clobbers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module = load_module()
    item = asset(module, "asset-a", b"verified", "a.pdf")
    target = tmp_path / "cache" / "a.pdf"
    original_link = module.os.link
    def race(source, destination):
        Path(destination).write_bytes(b"racer")
        return original_link(source, destination)
    monkeypatch.setattr(module.os, "link", race)
    with pytest.raises(module.SourceCacheError, match="target already exists"):
        module.hydrate(item, tmp_path / "cache", io.BytesIO(b"verified"))
    assert target.read_bytes() == b"racer"


def test_lease_token_expiry_heartbeat_release_and_reclaim(tmp_path: Path) -> None:
    module = load_module()
    ledger = tmp_path / "leases.json"
    initial = module.acquire_lease(ledger, "asset-a", "worker-a", 60, stamp())
    assert initial["token"]
    with pytest.raises(module.SourceCacheError, match="active lease"):
        module.acquire_lease(ledger, "asset-a", "worker-b", 60, stamp(1))
    renewed = module.heartbeat_lease(ledger, "asset-a", initial["token"], 120, stamp(30))
    assert renewed["expires_at"] == "2026-07-23T12:02:30Z"
    with pytest.raises(module.SourceCacheError, match="stale or invalid"):
        module.release_lease(ledger, "asset-a", "wrong", stamp(31))
    assert module.release_lease(ledger, "asset-a", initial["token"], stamp(31))["released"] is True
    expired = module.acquire_lease(ledger, "asset-a", "worker-a", 1, stamp(40))
    assert module.reclaim_expired(ledger, stamp(42)) == {"reclaimed_asset_ids": ["asset-a"]}
    replacement = module.acquire_lease(ledger, "asset-a", "worker-b", 60, stamp(42))
    assert replacement["token"] != expired["token"]


def test_dry_run_lru_selection_is_deterministic_and_non_destructive(tmp_path: Path) -> None:
    module = load_module()
    cache = tmp_path / "cache"
    old = asset(module, "old", b"1111", "old.pdf", "2026-07-01T00:00:00Z")
    middle = asset(module, "middle", b"2222", "middle.pdf", "2026-07-02T00:00:00Z")
    for item, data in ((old, b"1111"), (middle, b"2222")):
        path = cache / item.local_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    remote, readback, recovery = evidence(module, old, stamp())
    for item in (middle,):
        remote[item.asset_id], readback[item.asset_id], recovery[item.asset_id] = proof(item, stamp(), "remote"), proof(item, stamp(), "readback"), proof(item, stamp(), "recovery")
    plan = module.plan_eviction([middle, old], cache, {"leases": {}}, remote, readback, recovery, 4, stamp(), 3600)
    assert plan["selected_asset_ids"] == ["old"]
    assert plan["dry_run"] is True
    assert (cache / old.local_path).exists() and (cache / middle.local_path).exists()


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ("remote_missing", "remote_digest_mismatch_or_absent"),
        ("remote_mismatch", "remote_digest_mismatch_or_absent"),
        ("readback_missing", "fresh_readback_proof_missing"),
        ("readback_stale", "fresh_readback_proof_missing"),
        ("recovery_missing", "recovery_proof_missing"),
        ("incomplete_provenance", "archive_provenance_incomplete"),
        ("active_lease", "active_lease"),
        ("destination_ambiguity", "destination_ambiguity"),
    ],
)
def test_every_eviction_refusal_condition(tmp_path: Path, condition: str, expected: str) -> None:
    module = load_module()
    item = asset(module, "asset-a", b"data", "a.pdf")
    cache = tmp_path / "cache"
    (cache / "a.pdf").parent.mkdir(parents=True)
    (cache / "a.pdf").write_bytes(b"data")
    remote, readback, recovery = evidence(module, item, stamp())
    leases = {}
    candidate = item
    if condition == "remote_missing": remote = {}
    elif condition == "remote_mismatch": remote[item.asset_id]["sha256"] = "0" * 64
    elif condition == "readback_missing": readback = {}
    elif condition == "readback_stale": readback[item.asset_id]["verified_at"] = "2026-07-20T00:00:00Z"
    elif condition == "recovery_missing": recovery = {}
    elif condition == "incomplete_provenance": remote[item.asset_id].pop("check_ref")
    elif condition == "active_lease": leases[item.asset_id] = {"token": "x", "expires_at": "2026-07-23T13:00:00Z"}
    elif condition == "destination_ambiguity": candidate = module.Asset(item.asset_id, "../escape.pdf", item.remote_ref, item.byte_size, item.sha256)
    assert module.eviction_refusal(candidate, cache, leases, remote, readback, recovery, stamp(), 3600) == expected


def test_deletion_receipt_is_prepared_then_finalized_with_archive_proof(tmp_path: Path) -> None:
    module = load_module()
    cache = tmp_path / "cache"
    item = asset(module, "asset-a", b"data", "nested/a.pdf")
    target = cache / item.local_path
    target.parent.mkdir(parents=True)
    target.write_bytes(b"data")
    remote, readback, recovery = evidence(module, item, stamp())
    plan = module.plan_eviction([item], cache, {"leases": {}}, remote, readback, recovery, 0, stamp(), 3600)
    ledger_path = tmp_path / "leases.json"
    receipts = module.execute_eviction(plan, {item.asset_id: item}, cache, {"leases": {}}, remote, readback, recovery, stamp(), 3600, tmp_path / "receipts", ledger_path)
    assert not target.exists()
    assert receipts == [{"event": "local_deletion", "asset_id": "asset-a", "byte_size": 4, "sha256": item.sha256, "deleted_byte_size": 4, "local_deletion": True, "publication_effect": "none"}]
    durable = json.loads(next((tmp_path / "receipts").glob("*.json")).read_text(encoding="utf-8"))
    assert durable["state"] == "deleted"
    assert durable["remote_ref"] == item.remote_ref
    assert durable["archive_proof"]["remote"]["archive_identity"] == "archive-20260723"
    assert item.local_path not in json.dumps(durable)

    failed_plan = {**plan, "selected_asset_ids": [item.asset_id]}
    with pytest.raises(module.SourceCacheError, match="local_asset_missing"):
        module.execute_eviction(failed_plan, {item.asset_id: item}, cache, {"leases": {}}, remote, readback, recovery, stamp(), 3600, tmp_path / "failed-receipts", ledger_path)
    assert not (tmp_path / "failed-receipts").exists()


@pytest.mark.parametrize("wrong_bytes", [b"wrong", b"data!"])
def test_eviction_rejects_missing_lock_or_local_identity_mismatch_without_mutation(tmp_path: Path, wrong_bytes: bytes) -> None:
    module = load_module()
    item = asset(module, "asset-a", b"data", "a.pdf")
    cache = tmp_path / "cache"; cache.mkdir(); target = cache / "a.pdf"; target.write_bytes(wrong_bytes)
    remote, readback, recovery = evidence(module, item, stamp())
    plan = {"selected_asset_ids": [item.asset_id]}
    with pytest.raises(module.SourceCacheError, match="lock-backed"):
        module.execute_eviction(plan, {item.asset_id: item}, cache, {"leases": {}}, remote, readback, recovery, stamp(), 3600, tmp_path / "receipts", None)
    with pytest.raises(module.SourceCacheError, match="local_identity_mismatch"):
        module.execute_eviction(plan, {item.asset_id: item}, cache, {"leases": {}}, remote, readback, recovery, stamp(), 3600, tmp_path / "receipts", tmp_path / "leases.json")
    assert target.read_bytes() == wrong_bytes and not (tmp_path / "receipts").exists()


def test_direct_unsafe_asset_id_cannot_escape_receipt_directory(tmp_path: Path) -> None:
    module = load_module()
    item = asset(module, "asset-a", b"data", "a.pdf")
    unsafe = module.Asset("../escape", item.local_path, item.remote_ref, item.byte_size, item.sha256)
    cache = tmp_path / "cache"; cache.mkdir(); target = cache / "a.pdf"; target.write_bytes(b"data")
    remote, readback, recovery = evidence(module, unsafe, stamp())
    with pytest.raises(module.SourceCacheError, match="unsafe_asset_id"):
        module.execute_eviction({"selected_asset_ids": [unsafe.asset_id]}, {unsafe.asset_id: unsafe}, cache, {}, remote, readback, recovery, stamp(), 3600, tmp_path / "receipts", tmp_path / "leases.json")
    assert target.exists() and not (tmp_path / "receipts").exists()


@pytest.mark.parametrize("failure", ["prepared", "prepared_fsync", "finalize", "finalize_fsync"])
def test_receipt_write_or_fsync_failure_never_leaves_unrecorded_deletion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    module = load_module()
    item = asset(module, "asset-a", b"data", "a.pdf")
    cache = tmp_path / "cache"; cache.mkdir(); target = cache / "a.pdf"; target.write_bytes(b"data")
    remote, readback, recovery = evidence(module, item, stamp())
    plan = {"selected_asset_ids": [item.asset_id]}; receipt_dir = tmp_path / "receipts"; ledger = tmp_path / "leases.json"
    original_write, original_fsync = module.write_json_atomic, module.fsync_directory
    calls = {"write": 0, "fsync": 0}
    def fail_write(path, value):
        calls["write"] += 1
        if failure == "prepared" and calls["write"] == 1: raise OSError("prepared write failed")
        if failure == "finalize" and calls["write"] == 2: raise OSError("finalize failed")
        return original_write(path, value)
    def fail_fsync(path):
        calls["fsync"] += 1
        if path == receipt_dir:
            calls["receipt_fsync"] = calls.get("receipt_fsync", 0) + 1
            if failure == "prepared_fsync" and calls["receipt_fsync"] == 1: raise OSError("prepared fsync failed")
            if failure == "finalize_fsync" and calls["receipt_fsync"] == 2: raise OSError("finalize fsync failed")
        return original_fsync(path)
    monkeypatch.setattr(module, "write_json_atomic", fail_write); monkeypatch.setattr(module, "fsync_directory", fail_fsync)
    with pytest.raises(OSError):
        module.execute_eviction(plan, {item.asset_id: item}, cache, {}, remote, readback, recovery, stamp(), 3600, receipt_dir, ledger)
    if failure in {"prepared", "prepared_fsync"}:
        assert target.exists()
    else:
        assert not target.exists()
        durable = json.loads(next(receipt_dir.glob("*.json")).read_text())
        assert durable["state"] == ("deleted" if failure == "finalize_fsync" else "prepared_reconciliation_required")
