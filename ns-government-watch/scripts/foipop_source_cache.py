#!/usr/bin/env python3
"""Deterministic, local-only FOIPOP immutable-source cache lifecycle tools.

The CLI intentionally has no remote client or credential handling.  A privileged
caller may supply a freshly streamed object as ``--stream-file``; this module
then verifies the catalog identity before promoting it into the local cache.
"""

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Iterable


SCHEMA_VERSION = "foipop-source-cache-v1"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ASSET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class SourceCacheError(ValueError):
    """Raised when a cache state transition cannot be safely performed."""


def safe_asset_id(value: str) -> str:
    if not isinstance(value, str) or not ASSET_ID_RE.fullmatch(value):
        raise SourceCacheError("asset_id must use the safe filename grammar")
    return value


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def isoformat(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_time(value: str | None) -> datetime:
    if not isinstance(value, str):
        raise SourceCacheError("missing timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SourceCacheError("invalid timestamp") from exc
    if parsed.tzinfo is None:
        raise SourceCacheError("timestamp must include timezone")
    return parsed.astimezone(UTC)


def safe_relative_path(value: str) -> PurePosixPath:
    if not isinstance(value, str):
        raise SourceCacheError("local_path must be a string")
    path = PurePosixPath(value)
    # Requiring the lexical canonical spelling prevents two catalog rows from
    # naming the same local inode (for example, a.pdf and ./a.pdf).
    if not value or path.is_absolute() or ".." in path.parts or str(path) in {".", ""} or str(path) != value:
        raise SourceCacheError("local_path must be a non-empty safe relative path")
    return path


@dataclass(frozen=True)
class Asset:
    asset_id: str
    local_path: str
    remote_ref: str
    byte_size: int
    sha256: str
    last_accessed_at: str | None = None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Asset":
        required = ("asset_id", "local_path", "remote_ref", "byte_size", "sha256")
        if any(field not in value for field in required):
            raise SourceCacheError("catalog asset missing required identity field")
        asset_id = value["asset_id"]
        remote_ref = value["remote_ref"]
        safe_asset_id(asset_id)
        if not isinstance(remote_ref, str) or not remote_ref:
            raise SourceCacheError(f"{asset_id}: remote_ref must be non-empty")
        safe_relative_path(value["local_path"])
        byte_size = value["byte_size"]
        if isinstance(byte_size, bool) or not isinstance(byte_size, int) or byte_size < 0:
            raise SourceCacheError(f"{asset_id}: byte_size must be a non-negative integer")
        sha256 = value["sha256"]
        if not isinstance(sha256, str) or not SHA256_RE.fullmatch(sha256):
            raise SourceCacheError(f"{asset_id}: sha256 must be lowercase SHA-256")
        last_accessed_at = value.get("last_accessed_at")
        if last_accessed_at is not None:
            parse_time(last_accessed_at)
        return cls(asset_id, value["local_path"], remote_ref, byte_size, sha256, last_accessed_at)

    def identity(self) -> dict[str, Any]:
        return {"asset_id": self.asset_id, "byte_size": self.byte_size, "sha256": self.sha256}


def load_catalog(path: Path) -> dict[str, Asset]:
    assets: dict[str, Asset] = {}
    destinations: set[str] = set()
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SourceCacheError(f"{path}:{line_number}: invalid JSON") from exc
        if not isinstance(row, dict):
            raise SourceCacheError(f"{path}:{line_number}: catalog row must be an object")
        asset = Asset.from_dict(row)
        if asset.asset_id in assets:
            raise SourceCacheError(f"duplicate asset_id: {asset.asset_id}")
        if asset.local_path in destinations:
            raise SourceCacheError(f"destination ambiguity: {asset.local_path}")
        assets[asset.asset_id] = asset
        destinations.add(asset.local_path)
    if not assets:
        raise SourceCacheError("catalog is empty")
    return assets


def catalog_digest(assets: dict[str, Asset]) -> str:
    rows = [assets[key].identity() | {"local_path": assets[key].local_path, "remote_ref": assets[key].remote_ref} for key in sorted(assets)]
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def cache_target(cache_root: Path, asset: Asset) -> Path:
    safe_asset_id(asset.asset_id)
    root = cache_root.resolve()
    target = (root / safe_relative_path(asset.local_path)).resolve()
    if target == root or root not in target.parents:
        raise SourceCacheError(f"{asset.asset_id}: destination escapes cache root")
    return target


def fsync_directory(path: Path) -> None:
    """Durably persist a directory entry change on POSIX filesystems."""
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def hash_stream(source: BinaryIO, destination: BinaryIO | None = None) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(1024 * 1024):
        digest.update(chunk)
        size += len(chunk)
        if destination is not None:
            destination.write(chunk)
    return size, digest.hexdigest()


def hydrate(asset: Asset, cache_root: Path, source: BinaryIO) -> dict[str, Any]:
    """Stage a stream uniquely and atomically promote it only after verification."""
    target = cache_target(cache_root, asset)
    if target.exists():
        raise SourceCacheError(f"{asset.asset_id}: target already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=target.parent, prefix=f".{target.name}.stage-", delete=False) as handle:
            temporary = Path(handle.name)
            byte_size, sha256 = hash_stream(source, handle)
            handle.flush()
            os.fsync(handle.fileno())
        if byte_size != asset.byte_size or sha256 != asset.sha256:
            raise SourceCacheError(f"{asset.asset_id}: staged stream identity mismatch")
        # link(2) is an atomic no-replace promotion when stage and target share
        # a directory/filesystem.  Unlike os.replace it cannot clobber a target
        # created while the stream was being verified.
        try:
            os.link(temporary, target)
        except FileExistsError as exc:
            raise SourceCacheError(f"{asset.asset_id}: target already exists") from exc
        temporary.unlink()
        temporary = None
        fsync_directory(target.parent)
        return {"event": "hydrated", **asset.identity(), "cache_state": "promoted"}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextlib.contextmanager
def ledger_lock(path: Path):
    lock = path.with_suffix(path.suffix + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def load_ledger(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "leases": {}}
    ledger = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(ledger, dict) or ledger.get("schema_version") != SCHEMA_VERSION or not isinstance(ledger.get("leases"), dict):
        raise SourceCacheError("unsupported lease ledger")
    return ledger


def write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        fsync_directory(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def active_lease(lease: dict[str, Any] | None, now: datetime) -> bool:
    return bool(lease and parse_time(lease.get("expires_at")) > now)


def acquire_lease(path: Path, asset_id: str, holder: str, lease_seconds: int, now: datetime) -> dict[str, Any]:
    if not holder or lease_seconds < 1:
        raise SourceCacheError("holder and positive lease duration are required")
    with ledger_lock(path):
        ledger = load_ledger(path)
        prior = ledger["leases"].get(asset_id)
        if active_lease(prior, now):
            raise SourceCacheError(f"{asset_id}: active lease")
        token = secrets.token_urlsafe(32)
        lease = {"holder": holder, "token": token, "acquired_at": isoformat(now), "expires_at": isoformat(now + timedelta(seconds=lease_seconds))}
        ledger["leases"][asset_id] = lease
        write_json_atomic(path, ledger)
    return {"asset_id": asset_id, "holder": holder, "token": token, "expires_at": lease["expires_at"]}


def heartbeat_lease(path: Path, asset_id: str, token: str, lease_seconds: int, now: datetime) -> dict[str, Any]:
    if lease_seconds < 1:
        raise SourceCacheError("lease duration must be positive")
    with ledger_lock(path):
        ledger = load_ledger(path)
        lease = ledger["leases"].get(asset_id)
        if not active_lease(lease, now) or lease.get("token") != token:
            raise SourceCacheError(f"{asset_id}: stale or invalid lease token")
        lease["expires_at"] = isoformat(now + timedelta(seconds=lease_seconds))
        write_json_atomic(path, ledger)
    return {"asset_id": asset_id, "holder": lease["holder"], "expires_at": lease["expires_at"]}


def release_lease(path: Path, asset_id: str, token: str, now: datetime) -> dict[str, Any]:
    with ledger_lock(path):
        ledger = load_ledger(path)
        lease = ledger["leases"].get(asset_id)
        if not active_lease(lease, now) or lease.get("token") != token:
            raise SourceCacheError(f"{asset_id}: stale or invalid lease token")
        del ledger["leases"][asset_id]
        write_json_atomic(path, ledger)
    return {"asset_id": asset_id, "released": True}


def reclaim_expired(path: Path, now: datetime) -> dict[str, Any]:
    with ledger_lock(path):
        ledger = load_ledger(path)
        reclaimed = sorted(asset_id for asset_id, lease in ledger["leases"].items() if not active_lease(lease, now))
        for asset_id in reclaimed:
            del ledger["leases"][asset_id]
        write_json_atomic(path, ledger)
    return {"reclaimed_asset_ids": reclaimed}


def load_proofs(path: Path | None) -> dict[str, dict[str, Any]]:
    if path is None:
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    rows = value.get("proofs") if isinstance(value, dict) else value
    if not isinstance(rows, list):
        raise SourceCacheError("proof file must contain a list or proofs list")
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("asset_id"), str):
            raise SourceCacheError("malformed proof")
        if row["asset_id"] in result:
            raise SourceCacheError("duplicate proof asset_id")
        result[row["asset_id"]] = row
    return result


def valid_proof(proof: dict[str, Any] | None, asset: Asset, now: datetime, max_age_seconds: int, require_fresh: bool) -> bool:
    if not proof or proof.get("sha256") != asset.sha256 or proof.get("byte_size") != asset.byte_size:
        return False
    if require_fresh:
        try:
            verified = parse_time(proof.get("verified_at"))
        except SourceCacheError:
            return False
        return now - verified <= timedelta(seconds=max_age_seconds) and verified <= now
    return True


def required_provenance(asset: Asset, remote: dict[str, Any], readback: dict[str, Any], recovery: dict[str, Any], now: datetime, max_age_seconds: int) -> dict[str, dict[str, str]] | None:
    """Return content-free proof references only when the archive chain is complete."""
    remote_row = remote.get(asset.asset_id)
    readback_row = readback.get(asset.asset_id)
    recovery_row = recovery.get(asset.asset_id)
    if not valid_proof(remote_row, asset, now, max_age_seconds, False):
        return None
    if not valid_proof(readback_row, asset, now, max_age_seconds, True):
        return None
    if not valid_proof(recovery_row, asset, now, max_age_seconds, True):
        return None
    if not all(isinstance(row, dict) for row in (remote_row, readback_row, recovery_row)):
        return None
    archive_identity = remote_row.get("archive_identity")
    if not isinstance(archive_identity, str) or not archive_identity or remote_row.get("remote_ref") != asset.remote_ref:
        return None
    required = (
        (remote_row, "inventory_ref"),
        (remote_row, "check_ref"),
        (readback_row, "readback_ref"),
        (recovery_row, "recovery_ref"),
    )
    if any(not isinstance(row.get(key), str) or not row[key] for row, key in required):
        return None
    return {
        "remote": {"archive_identity": archive_identity, "inventory_ref": remote_row["inventory_ref"], "check_ref": remote_row["check_ref"]},
        "readback": {"readback_ref": readback_row["readback_ref"], "verified_at": readback_row["verified_at"]},
        "recovery": {"recovery_ref": recovery_row["recovery_ref"], "verified_at": recovery_row["verified_at"]},
    }


def local_identity_matches(target: Path, asset: Asset) -> bool:
    if not target.is_file():
        return False
    with target.open("rb") as handle:
        byte_size, sha256 = hash_stream(handle)
    return byte_size == asset.byte_size and sha256 == asset.sha256


def eviction_refusal(asset: Asset, cache_root: Path, leases: dict[str, Any], remote: dict[str, Any], readback: dict[str, Any], recovery: dict[str, Any], now: datetime, max_age_seconds: int) -> str | None:
    try:
        safe_asset_id(asset.asset_id)
    except SourceCacheError:
        return "unsafe_asset_id"
    try:
        target = cache_target(cache_root, asset)
    except SourceCacheError:
        return "destination_ambiguity"
    if active_lease(leases.get(asset.asset_id), now):
        return "active_lease"
    if not valid_proof(remote.get(asset.asset_id), asset, now, max_age_seconds, False):
        return "remote_digest_mismatch_or_absent"
    if not valid_proof(readback.get(asset.asset_id), asset, now, max_age_seconds, True):
        return "fresh_readback_proof_missing"
    if not valid_proof(recovery.get(asset.asset_id), asset, now, max_age_seconds, True):
        return "recovery_proof_missing"
    if required_provenance(asset, remote, readback, recovery, now, max_age_seconds) is None:
        return "archive_provenance_incomplete"
    if not target.is_file():
        return "local_asset_missing"
    return None


def plan_eviction(assets: Iterable[Asset], cache_root: Path, ledger: dict[str, Any], remote: dict[str, Any], readback: dict[str, Any], recovery: dict[str, Any], byte_budget: int, now: datetime, max_age_seconds: int, required_free_bytes: int = 0) -> dict[str, Any]:
    if byte_budget < 0 or required_free_bytes < 0 or max_age_seconds < 0:
        raise SourceCacheError("budgets and proof age must be non-negative")
    asset_list = list(assets)
    present = [(asset, cache_target(cache_root, asset)) for asset in asset_list if cache_target(cache_root, asset).is_file()]
    footprint = sum(path.stat().st_size for _, path in present)
    free = shutil.disk_usage(cache_root).free
    needed = max(0, footprint - byte_budget, required_free_bytes - free)
    selected: list[Asset] = []
    freed = 0
    refusals: dict[str, str] = {}
    ordered = sorted(present, key=lambda pair: (pair[0].last_accessed_at or "", pair[0].asset_id))
    for asset, path in ordered:
        refusal = eviction_refusal(asset, cache_root, ledger["leases"], remote, readback, recovery, now, max_age_seconds)
        if refusal:
            refusals[asset.asset_id] = refusal
            continue
        if freed < needed:
            selected.append(asset)
            freed += path.stat().st_size
    if freed < needed:
        raise SourceCacheError("eviction target cannot be met safely")
    return {"event": "eviction_plan", "catalog_sha256": catalog_digest({asset.asset_id: asset for asset in asset_list}), "footprint_bytes": footprint, "byte_budget": byte_budget, "required_free_bytes": required_free_bytes, "planned_free_bytes": freed, "selected_asset_ids": [asset.asset_id for asset in selected], "refusals": refusals, "dry_run": True}


def execute_eviction(plan: dict[str, Any], assets: dict[str, Asset], cache_root: Path, ledger: dict[str, Any], remote: dict[str, Any], readback: dict[str, Any], recovery: dict[str, Any], now: datetime, max_age_seconds: int, receipt_dir: Path, lease_ledger_path: Path) -> list[dict[str, Any]]:
    if lease_ledger_path is None:
        raise SourceCacheError("eviction execution requires a lock-backed lease ledger")
    receipts: list[dict[str, Any]] = []
    # Hold the lease lock through revalidation and unlink.  The supplied ledger
    # is deliberately ignored: a lock-backed read is the executable authority.
    with ledger_lock(lease_ledger_path):
        current = load_ledger(lease_ledger_path)
        for asset_id in plan["selected_asset_ids"]:
            try:
                asset = assets[asset_id]
            except KeyError as exc:
                raise SourceCacheError(f"unknown asset_id in eviction plan: {asset_id}") from exc
            refusal = eviction_refusal(asset, cache_root, current["leases"], remote, readback, recovery, now, max_age_seconds)
            if refusal:
                raise SourceCacheError(f"{asset_id}: eviction refused: {refusal}")
            target = cache_target(cache_root, asset)
            if not local_identity_matches(target, asset):
                raise SourceCacheError(f"{asset_id}: eviction refused: local_identity_mismatch")
            provenance = required_provenance(asset, remote, readback, recovery, now, max_age_seconds)
            if provenance is None:  # Defensive: refusal checks this too.
                raise SourceCacheError(f"{asset_id}: eviction refused: archive_provenance_incomplete")
            receipt_path = receipt_dir / f"{asset.asset_id}-{asset.sha256}.deletion-receipt.json"
            if receipt_path.exists():
                raise SourceCacheError(f"{asset_id}: deletion receipt already exists")
            prepared = {
                "schema_version": SCHEMA_VERSION,
                "event": "local_deletion",
                "state": "prepared_reconciliation_required",
                "asset": asset.identity(),
                "remote_ref": asset.remote_ref,
                "archive_proof": provenance,
                "expected_local": {"byte_size": asset.byte_size, "sha256": asset.sha256},
                "publication_effect": "none",
            }
            # This write (including directory fsync) is the irreversible-action
            # barrier.  A later failure leaves a durable reconciliation record.
            write_json_atomic(receipt_path, prepared)
            target.unlink()
            fsync_directory(target.parent)
            if target.exists():
                raise SourceCacheError(f"{asset_id}: local deletion could not be confirmed")
            receipt = {**prepared, "state": "deleted", "deleted_byte_size": asset.byte_size, "local_deletion": True}
            write_json_atomic(receipt_path, receipt)
            receipts.append({"event": "local_deletion", **asset.identity(), "deleted_byte_size": asset.byte_size, "local_deletion": True, "publication_effect": "none"})
    return receipts


def require_asset(assets: dict[str, Asset], asset_id: str) -> Asset:
    try:
        return assets[asset_id]
    except KeyError as exc:
        raise SourceCacheError(f"unknown asset_id: {asset_id}") from exc


def command(args: argparse.Namespace) -> dict[str, Any]:
    now = parse_time(args.now) if getattr(args, "now", None) else utc_now()
    if args.action == "catalog-validate":
        assets = load_catalog(args.catalog)
        return {"asset_count": len(assets), "catalog_sha256": catalog_digest(assets)}
    if args.action in {"lease-acquire", "lease-heartbeat", "lease-release", "lease-reclaim"}:
        if args.action == "lease-acquire": return acquire_lease(args.lease_ledger, args.asset_id, args.holder, args.lease_seconds, now)
        if args.action == "lease-heartbeat": return heartbeat_lease(args.lease_ledger, args.asset_id, args.token, args.lease_seconds, now)
        if args.action == "lease-release": return release_lease(args.lease_ledger, args.asset_id, args.token, now)
        return reclaim_expired(args.lease_ledger, now)
    assets = load_catalog(args.catalog)
    if args.action == "hydrate":
        asset = require_asset(assets, args.asset_id)
        with args.stream_file.open("rb") as stream:
            return hydrate(asset, args.cache_root, stream)
    ledger = load_ledger(args.lease_ledger)
    remote, readback, recovery = load_proofs(args.remote_proof), load_proofs(args.readback_proof), load_proofs(args.recovery_proof)
    plan = plan_eviction(assets.values(), args.cache_root, ledger, remote, readback, recovery, args.byte_budget, now, args.max_proof_age_seconds, args.required_free_bytes)
    if args.action == "eviction-plan": return plan
    if not args.apply:
        raise SourceCacheError("eviction execution requires --apply")
    return {"receipts": execute_eviction(plan, assets, args.cache_root, ledger, remote, readback, recovery, now, args.max_proof_age_seconds, args.receipt_dir, args.lease_ledger)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    def catalog_arguments(item: argparse.ArgumentParser) -> None:
        item.add_argument("--catalog", type=Path, required=True)
    validate = commands.add_parser("catalog-validate", help="validate immutable source catalog")
    catalog_arguments(validate)
    for action in ("lease-acquire", "lease-heartbeat", "lease-release", "lease-reclaim"):
        item = commands.add_parser(action)
        item.add_argument("--lease-ledger", type=Path, required=True)
        item.add_argument("--now", help="UTC ISO-8601 time, for deterministic invocation")
        if action != "lease-reclaim": item.add_argument("--asset-id", required=True)
        if action == "lease-acquire":
            item.add_argument("--holder", required=True); item.add_argument("--lease-seconds", type=int, required=True)
        if action == "lease-heartbeat":
            item.add_argument("--token", required=True); item.add_argument("--lease-seconds", type=int, required=True)
        if action == "lease-release": item.add_argument("--token", required=True)
    hydrated = commands.add_parser("hydrate", help="verify staged stream then atomically promote")
    catalog_arguments(hydrated); hydrated.add_argument("--asset-id", required=True); hydrated.add_argument("--cache-root", type=Path, required=True); hydrated.add_argument("--stream-file", type=Path, required=True)
    for action in ("eviction-plan", "eviction-execute"):
        item = commands.add_parser(action, help="compute safe LRU plan" if action == "eviction-plan" else "execute guarded deletion plan")
        catalog_arguments(item); item.add_argument("--cache-root", type=Path, required=True); item.add_argument("--lease-ledger", type=Path, required=True)
        item.add_argument("--remote-proof", type=Path, required=True); item.add_argument("--readback-proof", type=Path, required=True); item.add_argument("--recovery-proof", type=Path, required=True)
        item.add_argument("--byte-budget", type=int, required=True); item.add_argument("--required-free-bytes", type=int, default=0); item.add_argument("--max-proof-age-seconds", type=int, default=86400); item.add_argument("--now")
        if action == "eviction-execute": item.add_argument("--receipt-dir", type=Path, required=True); item.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(command(args), sort_keys=True))
    except (OSError, SourceCacheError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
