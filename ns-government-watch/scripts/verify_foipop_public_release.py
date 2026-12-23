#!/usr/bin/env python3
"""Verify a sealed FOIPOP D1/R2 release without contacting Cloudflare.

This is the pre-promotion half of the release contract.  The deployment
steward must still compare these exact values with D1, R2, and Worker
readiness before inserting the single active-release pointer.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import secrets
import sqlite3
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


CONTROL_TABLES = {
    "public_releases",
    "public_release_objects",
    "public_release_state",
    "public_release_leases",
    "public_release_receipts",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical_json(value: Any) -> str:
    """Return canonical JSON: sorted UTF-8 keys and no insignificant space."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def legacy_json(value: Any) -> str:
    """Return the pre-v1.1 stable JSON used by release identity and payload seals."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def jsonl_inventory(directory: Path) -> list[dict[str, Any]]:
    inventory: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.jsonl")):
        if path.stem in CONTROL_TABLES:
            continue
        with path.open("rb") as handle:
            row_count = sum(1 for line in handle if line.strip())
        inventory.append({"table": path.stem, "row_count": row_count, "sha256": sha256_file(path)})
    return inventory


def r2_inventory(directory: Path) -> list[dict[str, Any]]:
    return [
        {
            "object_key": path.relative_to(directory).as_posix(),
            "byte_size": path.stat().st_size,
            "sha256": sha256_file(path),
        }
        for path in sorted(item for item in directory.rglob("*") if item.is_file())
    ]


def release_sentinel_payload(manifest: dict[str, Any]) -> dict[str, str]:
    """Return the exact derived sentinel for a release manifest."""
    return {
        "canonical_database_sha256": str(manifest["canonical_database"]["sha256"]),
        "manifest_sha256": str(manifest["manifest_sha256"]),
        "release_id": str(manifest["release_id"]),
        "schema_sha256": str(manifest["schema"]["sha256"]),
        "sealed_payload_sha256": str(manifest["sealed_payload_sha256"]),
    }


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise ValueError(f"missing release control file: {path}")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def release_identity_for_manifest(manifest: dict[str, Any]) -> str:
    """Recompute the release key from its deliberately non-circular content."""
    content = manifest.get("release_identity_content")
    if not isinstance(content, dict):
        raise ValueError("release manifest has no stable release identity content")
    return "foipop-release-" + sha256_text(legacy_json(content))[:24]


def release_control_manifest(manifest: dict[str, Any], *, include_digest: bool) -> dict[str, Any]:
    control = {
        "canonical_database": manifest["canonical_database"],
        "manifest_version": manifest["manifest_version"],
        "release_id": manifest["release_id"],
        "schema": manifest["schema"],
        "sealed_payload_sha256": manifest["sealed_payload_sha256"],
    }
    if include_digest:
        control["manifest_sha256"] = manifest["manifest_sha256"]
    return control


def zero_reference_counts() -> dict[str, int]:
    return {
        "missing": 0,
        "extra_active": 0,
        "size_mismatched": 0,
        "digest_mismatched": 0,
        "release_mismatched": 0,
        "canonical_digest_mismatched": 0,
        "schema_digest_mismatched": 0,
    }


def fail_reference_counts(counts: dict[str, int]) -> None:
    if any(counts.values()):
        summary = " ".join(f"{key}={value}" for key, value in counts.items())
        raise ValueError(f"release reference mismatch: {summary}")


def verify(projection_dir: Path, canonical_database: Path, schema: Path) -> dict[str, Any]:
    projection_dir = projection_dir.expanduser().resolve()
    manifest_path = projection_dir / "release-manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"missing release manifest: {manifest_path}")
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    if manifest.get("manifest_version") != "1.2":
        raise ValueError("release readiness requires manifest_version 1.2")
    release_id = str(manifest.get("release_id") or "")
    if not release_id.startswith("foipop-release-"):
        raise ValueError("release manifest has no valid release_id")
    if manifest_bytes != (canonical_json(manifest) + "\n").encode("utf-8"):
        raise ValueError("release manifest is not canonical JSON")
    if release_id != release_identity_for_manifest(manifest):
        raise ValueError("release manifest release_id does not match stable sealed content")

    sealed_payload = {
        key: value for key, value in manifest.items()
        if key not in {"release_id", "sealed_payload_sha256", "manifest_sha256"}
    }
    expected_seal = str(manifest.get("sealed_payload_sha256") or "")
    actual_seal = sha256_text(legacy_json(sealed_payload))
    # Release identity and sealed payload retain their established stable
    # serializer; control documents use compact canonical bytes.
    if expected_seal != actual_seal:
        raise ValueError("release manifest sealed payload digest mismatch")
    expected_manifest_digest = str(manifest.get("manifest_sha256") or "")
    if expected_manifest_digest != sha256_text(
        canonical_json(release_control_manifest(manifest, include_digest=False))
    ):
        raise ValueError("release manifest digest mismatch")

    counts = zero_reference_counts()
    actual_canonical = sha256_file(canonical_database.expanduser().resolve())
    actual_schema = sha256_file(schema.expanduser().resolve())
    if actual_canonical != manifest["canonical_database"]["sha256"]:
        counts["canonical_digest_mismatched"] += 1
    if actual_schema != manifest["schema"]["sha256"]:
        counts["schema_digest_mismatched"] += 1
    fail_reference_counts(counts)

    actual_d1 = jsonl_inventory(projection_dir / "d1_jsonl")
    if actual_d1 != manifest["d1_jsonl"]:
        counts["release_mismatched"] += 1

    r2_root = projection_dir / "r2_objects"
    actual_r2 = r2_inventory(r2_root)
    payload_objects = manifest.get("r2_payload_objects")
    if not isinstance(payload_objects, list):
        raise ValueError("release manifest has no r2_payload_objects")
    sentinel = f"releases/{release_id}/release-sentinel.json"
    expected_sentinel_bytes = (canonical_json(release_sentinel_payload(manifest)) + "\n").encode("utf-8")
    expected_sentinel = {
        "object_key": sentinel,
        "byte_size": len(expected_sentinel_bytes),
        "sha256": hashlib.sha256(expected_sentinel_bytes).hexdigest(),
    }
    if actual_r2 != sorted([*payload_objects, expected_sentinel], key=lambda row: str(row["object_key"])):
        counts["release_mismatched"] += 1
    prefix = f"releases/{release_id}/"
    unscoped = [row["object_key"] for row in actual_r2 if not row["object_key"].startswith(prefix)]
    if unscoped:
        raise ValueError("R2 inventory contains mutable/unscoped keys: " + ", ".join(unscoped[:5]))

    artifact_file = projection_dir / "d1_jsonl" / "artifact_objects.jsonl"
    all_artifact_rows = load_jsonl(artifact_file)
    artifact_rows = [row for row in all_artifact_rows if row.get("storage_provider") == "r2"]
    release_artifact_rows = load_jsonl(
        projection_dir / "d1_jsonl" / "public_release_artifacts.jsonl"
    )
    artifact_keys = {str(row["object_key"]): row for row in artifact_rows}
    r2_keys = {str(row["object_key"]): row for row in actual_r2}
    counts["missing"] = sum(key not in r2_keys for key in artifact_keys)
    counts["size_mismatched"] = sum(
        int(row.get("byte_size") or -1) != int(r2_keys[key]["byte_size"])
        for key, row in artifact_keys.items() if key in r2_keys
    )
    counts["digest_mismatched"] = sum(
        row.get("sha256") != r2_keys[key]["sha256"]
        for key, row in artifact_keys.items() if key in r2_keys
    )
    payload_keys = {str(row["object_key"]) for row in payload_objects}
    counts["extra_active"] = sum(key not in payload_keys and key != sentinel for key in r2_keys)
    if sentinel not in r2_keys:
        counts["missing"] += 1
    elif r2_keys[sentinel] != expected_sentinel:
        counts["digest_mismatched"] += 1
    else:
        sentinel_path = r2_root / sentinel
        if sentinel_path.read_bytes() != expected_sentinel_bytes:
            counts["digest_mismatched"] += 1

    control_dir = projection_dir / "d1_jsonl"
    release_rows = load_jsonl(control_dir / "public_releases.jsonl")
    if len(release_rows) != 1:
        raise ValueError("public_releases must contain exactly one sealed candidate")
    release_row = release_rows[0]
    expected_release_fields = {
        "release_id": release_id,
        "canonical_database_sha256": manifest["canonical_database"]["sha256"],
        "schema_sha256": manifest["schema"]["sha256"],
        "sealed_payload_sha256": expected_seal,
        "manifest_sha256": expected_manifest_digest,
        "manifest_json": canonical_json(release_control_manifest(manifest, include_digest=True)),
        "status": "sealed",
    }
    # Control files cannot seal themselves. Derive their complete candidate
    # bodies from sealed data instead, including the export timestamp. Legacy
    # v1.2 identities lack generated_at, but their sealed batch still carries it.
    batches = load_jsonl(control_dir / "import_batches.jsonl")
    if len(batches) != 1:
        raise ValueError("import_batches must contain exactly one export batch")
    expected_release_fields["created_at"] = batches[0]["started_at"]
    generated_at = manifest["release_identity_content"].get("generated_at")
    if generated_at is not None and generated_at != expected_release_fields["created_at"]:
        counts["release_mismatched"] += 1
    if release_row != expected_release_fields:
        counts["release_mismatched"] += 1

    object_rows = load_jsonl(control_dir / "public_release_objects.jsonl")
    expected_objects = [
        {
            "release_id": release_id,
            "object_key": row["object_key"],
            "byte_size": row["byte_size"],
            "sha256": row["sha256"],
            "content_type": None,
        }
        for row in actual_r2
    ]
    if object_rows != expected_objects:
        counts["release_mismatched"] += 1
    expected_associations = [
        {"release_id": release_id, "object_id": str(row["object_id"])}
        for row in sorted(all_artifact_rows, key=lambda row: str(row["object_id"]))
    ]
    if release_artifact_rows != expected_associations:
        counts["release_mismatched"] += 1
    association_by_object = {
        str(row.get("object_id")): row for row in release_artifact_rows
    }
    object_by_key = {str(row.get("object_key")): row for row in object_rows}
    for key, artifact in artifact_keys.items():
        association = association_by_object.get(str(artifact.get("object_id")))
        if association is None:
            counts["missing"] += 1
        elif association.get("release_id") != release_id:
            counts["release_mismatched"] += 1
        release_object = object_by_key.get(key)
        if release_object is None:
            counts["missing"] += 1
        elif (
            release_object.get("release_id") != release_id
            or release_object.get("byte_size") != artifact.get("byte_size")
            or release_object.get("sha256") != artifact.get("sha256")
        ):
            counts["release_mismatched"] += 1
    for table in ("public_release_state", "public_release_leases", "public_release_receipts"):
        if load_jsonl(control_dir / f"{table}.jsonl"):
            raise ValueError(f"export candidate must not pre-activate {table}")
    fail_reference_counts(counts)
    return {
        "ok": True,
        "release_id": release_id,
        "sealed_payload_sha256": expected_seal,
        "d1_table_count": len(actual_d1),
        "r2_object_count": len(actual_r2),
        "artifact_pointer_count": len(artifact_keys),
        "sentinel_key": sentinel,
        "reference_counts": counts,
    }


REQUIRED_READINESS_EVIDENCE = {
    "release_id", "sealed_payload_sha256", "manifest_sha256",
    "worker_deployment_id", "worker_release_id", "d1_release_id",
    "r2_release_id", "verified_at", "verification_status",
}


def utc_now(value: str | None) -> datetime:
    if value is None:
        return datetime.now(UTC).replace(microsecond=0)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("--now must include a UTC offset or Z")
    return parsed.astimezone(UTC).replace(microsecond=0)


def parse_utc_timestamp(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from error
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a UTC offset or Z")
    return parsed.astimezone(UTC)


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def control_connection(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def active_lease(
    db: sqlite3.Connection, token: str, now: datetime, release_id: str | None = None,
) -> sqlite3.Row:
    token_hash = sha256_text(token)
    row = db.execute(
        "SELECT * FROM public_release_leases WHERE status = 'active' AND token_sha256 = ?",
        (token_hash,),
    ).fetchone()
    if row is None or not hmac.compare_digest(str(row["token_sha256"]), token_hash):
        raise ValueError("active lease token was not accepted")
    if parse_utc_timestamp(str(row["expires_at"]), "lease expires_at") <= now.astimezone(UTC):
        raise ValueError("active lease has expired")
    if release_id is not None and row["release_id"] != release_id:
        raise ValueError("active lease is for a different release")
    return row


def acquire_lease(
    db: sqlite3.Connection, holder: str, release_id: str, seconds: int, now: datetime,
) -> dict[str, str]:
    if seconds <= 0:
        raise ValueError("--lease-seconds must be positive")
    token = secrets.token_urlsafe(32)
    lease_id = f"lease-{uuid.uuid4()}"
    now_text = timestamp(now)
    expires_at = timestamp(now + timedelta(seconds=seconds))
    db.execute("BEGIN IMMEDIATE")
    try:
        if db.execute("SELECT 1 FROM public_releases WHERE release_id = ?", (release_id,)).fetchone() is None:
            raise ValueError("release does not exist")
        db.execute(
            "UPDATE public_release_leases SET status = 'expired', released_at = ? "
            "WHERE status = 'active' AND expires_at <= ?", (now_text, now_text),
        )
        db.execute(
            "INSERT INTO public_release_leases "
            "(lease_id, holder, release_id, token_sha256, acquired_at, expires_at, status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'active')",
            (lease_id, holder, release_id, sha256_text(token), now_text, expires_at),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"lease_id": lease_id, "lease_token": token, "expires_at": expires_at, "release_id": release_id}


def renew_lease(db: sqlite3.Connection, token: str, seconds: int, now: datetime) -> dict[str, str]:
    if seconds <= 0:
        raise ValueError("--lease-seconds must be positive")
    db.execute("BEGIN IMMEDIATE")
    try:
        row = active_lease(db, token, now)
        expires_at = timestamp(now + timedelta(seconds=seconds))
        db.execute("UPDATE public_release_leases SET expires_at = ? WHERE lease_id = ?", (expires_at, row["lease_id"]))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"lease_id": row["lease_id"], "expires_at": expires_at, "release_id": row["release_id"]}


def release_lease(db: sqlite3.Connection, token: str, now: datetime) -> dict[str, str]:
    db.execute("BEGIN IMMEDIATE")
    try:
        row = active_lease(db, token, now)
        db.execute(
            "UPDATE public_release_leases SET status = 'released', released_at = ? WHERE lease_id = ?",
            (timestamp(now), row["lease_id"]),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"lease_id": row["lease_id"], "released_at": timestamp(now), "release_id": row["release_id"]}


def read_readiness_evidence(path: Path, verification: dict[str, Any]) -> tuple[dict[str, Any], str, str]:
    evidence = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(evidence, dict) or set(evidence) != REQUIRED_READINESS_EVIDENCE:
        raise ValueError("deployment evidence must contain exactly the required readiness fields")
    if evidence["verification_status"] != "verified":
        raise ValueError("deployment evidence is not verified")
    for field in REQUIRED_READINESS_EVIDENCE - {"verification_status"}:
        if not isinstance(evidence[field], str) or not evidence[field]:
            raise ValueError(f"deployment evidence {field} must be a non-empty string")
    for field in ("release_id", "sealed_payload_sha256", "manifest_sha256"):
        if evidence[field] != verification[field]:
            raise ValueError(f"deployment evidence {field} does not match local verifier")
    identities = {evidence[field] for field in ("release_id", "worker_release_id", "d1_release_id", "r2_release_id")}
    if len(identities) != 1:
        raise ValueError("deployment evidence does not prove Worker, D1, and R2 release identity agreement")
    return evidence, sha256_text(canonical_json(evidence)), sha256_text(canonical_json(verification))


def require_fresh_readiness_evidence(
    evidence: dict[str, Any], lease: sqlite3.Row, now: datetime,
) -> None:
    verified_at = parse_utc_timestamp(evidence["verified_at"], "deployment evidence verified_at")
    acquired_at = parse_utc_timestamp(str(lease["acquired_at"]), "lease acquired_at")
    evaluation_at = now.astimezone(UTC)
    if verified_at < acquired_at:
        raise ValueError("deployment readiness evidence predates the active lease")
    if verified_at > evaluation_at:
        raise ValueError("deployment readiness evidence is after activation evaluation")


def verified_release(projection_dir: Path, canonical_database: Path, schema: Path) -> dict[str, Any]:
    result = verify(projection_dir, canonical_database, schema)
    manifest = json.loads((projection_dir / "release-manifest.json").read_text(encoding="utf-8"))
    return {
        "release_id": result["release_id"],
        "sealed_payload_sha256": result["sealed_payload_sha256"],
        "manifest_sha256": manifest["manifest_sha256"],
        "verification_status": "verified",
        "local_verification": result,
    }


def change_release_pointer(
    db: sqlite3.Connection, action: str, release_id: str, deployment_id: str, token: str,
    evidence_path: Path, verification: dict[str, Any], now: datetime,
) -> dict[str, str]:
    if action not in {"activate", "rollback"}:
        raise ValueError("unsupported release pointer action")
    evidence, evidence_digest, verification_digest = read_readiness_evidence(evidence_path, verification)
    db.execute("BEGIN IMMEDIATE")
    try:
        lease = active_lease(db, token, now, release_id)
        require_fresh_readiness_evidence(evidence, lease, now)
        release_row = db.execute("SELECT * FROM public_releases WHERE release_id = ?", (release_id,)).fetchone()
        if release_row is None:
            raise ValueError("release does not exist")
        if (release_row["sealed_payload_sha256"], release_row["manifest_sha256"]) != (verification["sealed_payload_sha256"], verification["manifest_sha256"]):
            raise ValueError("release row does not match verified sealed release")
        prior = db.execute("SELECT * FROM public_release_state WHERE state_key = 1").fetchone()
        if action == "activate" and release_row["status"] not in ("sealed", "verified"):
            raise ValueError("activation target is not a sealed or verified release")
        if action == "rollback":
            if prior is None or prior["prior_release_id"] != release_id:
                raise ValueError("rollback target is not the recorded prior release")
            if release_row["status"] not in ("verified", "superseded"):
                raise ValueError("rollback target is not a prior verified immutable release")
        if evidence["worker_deployment_id"] != deployment_id:
            raise ValueError("--worker-deployment-id does not match deployment evidence")
        db.execute(
            "INSERT OR IGNORE INTO public_release_verifications "
            "(verification_id, release_id, worker_deployment_id, deployment_evidence_sha256, verification_sha256, verified_at, evidence_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (f"verification-{uuid.uuid4()}", release_id, deployment_id, evidence_digest, verification_digest, evidence["verified_at"], canonical_json(evidence)),
        )
        receipt_id = f"receipt-{uuid.uuid4()}"
        prior_id = None if prior is None else str(prior["active_release_id"])
        prior_receipt = None if prior is None else db.execute(
            "SELECT receipt_sha256 FROM public_release_receipts WHERE receipt_id = ?", (prior["activation_receipt_id"],)
        ).fetchone()[0]
        receipt = {
            "receipt_id": receipt_id, "release_id": release_id, "prior_release_id": prior_id,
            "worker_deployment_id": deployment_id, "sealed_payload_sha256": verification["sealed_payload_sha256"],
            "action": action, "created_at": timestamp(now), "deployment_evidence_sha256": evidence_digest,
            "verification_sha256": verification_digest, "prior_receipt_sha256": prior_receipt,
        }
        receipt_digest = sha256_text(canonical_json(receipt))
        db.execute(
            "INSERT INTO public_release_receipts "
            "(receipt_id, release_id, prior_release_id, worker_deployment_id, sealed_payload_sha256, action, created_at, deployment_evidence_sha256, verification_sha256, prior_receipt_sha256, receipt_sha256, raw_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*receipt.values(), receipt_digest, canonical_json(receipt)),
        )
        if prior is None:
            db.execute(
                "INSERT INTO public_release_state (state_key, active_release_id, prior_release_id, worker_deployment_id, activation_receipt_id, activated_at) VALUES (1, ?, NULL, ?, ?, ?)",
                (release_id, deployment_id, receipt_id, timestamp(now)),
            )
        else:
            db.execute(
                "UPDATE public_release_state SET active_release_id = ?, prior_release_id = ?, worker_deployment_id = ?, activation_receipt_id = ?, activated_at = ? WHERE state_key = 1",
                (release_id, prior_id, deployment_id, receipt_id, timestamp(now)),
            )
            db.execute("UPDATE public_releases SET status = 'superseded' WHERE release_id = ?", (prior_id,))
        db.execute("UPDATE public_releases SET status = 'active' WHERE release_id = ?", (release_id,))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"action": action, "release_id": release_id, "receipt_id": receipt_id, "receipt_sha256": receipt_digest, "worker_deployment_id": deployment_id}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("--projection-dir", type=Path, required=True)
    verify_parser.add_argument("--canonical-database", type=Path, required=True)
    verify_parser.add_argument("--schema", type=Path, required=True)
    for name in ("acquire", "renew", "release", "activate", "rollback"):
        command = commands.add_parser(name)
        command.add_argument("--database", type=Path, required=True)
        command.add_argument("--now")
        if name == "acquire":
            command.add_argument("--holder", required=True)
            command.add_argument("--release-id", required=True)
            command.add_argument("--lease-seconds", type=int, required=True)
        elif name in ("renew", "release"):
            command.add_argument("--lease-token", required=True)
            if name == "renew":
                command.add_argument("--lease-seconds", type=int, required=True)
        else:
            command.add_argument("--release-id", required=True)
            command.add_argument("--lease-token", required=True)
            command.add_argument("--worker-deployment-id", required=True)
            command.add_argument("--deployment-evidence", type=Path, required=True)
            command.add_argument("--projection-dir", type=Path, required=True)
            command.add_argument("--canonical-database", type=Path, required=True)
            command.add_argument("--schema", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "verify":
            result = verify(args.projection_dir, args.canonical_database, args.schema)
        else:
            db = control_connection(args.database)
            now = utc_now(args.now)
            if args.command == "acquire":
                result = acquire_lease(db, args.holder, args.release_id, args.lease_seconds, now)
            elif args.command == "renew":
                result = renew_lease(db, args.lease_token, args.lease_seconds, now)
            elif args.command == "release":
                result = release_lease(db, args.lease_token, now)
            else:
                result = change_release_pointer(
                    db, args.command, args.release_id, args.worker_deployment_id, args.lease_token,
                    args.deployment_evidence,
                    verified_release(args.projection_dir, args.canonical_database, args.schema), now,
                )
        print(json.dumps(result, indent=2, sort_keys=True))
    except (OSError, ValueError, sqlite3.Error, json.JSONDecodeError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
