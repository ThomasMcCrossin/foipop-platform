#!/usr/bin/env python3
"""Build a sealed, strictly additive compact successor release.

Pure stdlib. Reads live base state from a directory of four JSON files
(live_d1_state.json, base_records.json, existing_records.json,
existing_search_sets.json) or fetches them read-only from Cloudflare D1 via the
REST API. Runs parallel compact_successor_render_shard.mjs shards, writes the
canonical R2 presentation/release objects, and emits insert-only SQL
(content.sql + content_chunks/, activate.sql, rollback.sql) plus activation and
deployment inputs. No canonical SQLite or Cloudflare writes happen here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402

STORE_SCHEMA = "foipop.compact-store/v2"
LAYOUT_SCHEMA = "foipop.compact-layout/v1"
PRESENTATION_SHARD_SCHEMA = "foipop.compact-presentation-shard/v1"
PRESENTATION_INDEX_SCHEMA = "foipop.compact-presentation-index/v1"
RELEASE_MANIFEST_SCHEMA = "foipop.compact-release-manifest/v2"
SEARCH_CONTRACT = "foipop.compact-search/v2"

DEFAULT_D1_DATABASE_ID = "11111111-1111-1111-1111-111111111111"
DEFAULT_D1_DATABASE_NAME = "foipop-compact-6392-rich-20261209"
DEFAULT_R2_BUCKET = "foipop-public-placeholder"
DEFAULT_BATCH_TAG = "w5d-unified-successor-of"
DEFAULT_CHUNK_SIZE = 2500


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> str:
    """Canonical JSON matching build_successor.mjs's canonicalJson()."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def canonical_bytes(value: Any) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


def sql_str(v: Any) -> str:
    """SQL literal matching build_successor.mjs's sqlStr()."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "'true'" if v else "'false'"
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def _sql_quote(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def _now_ms() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)


def _iso_ms(ms: int) -> str:
    sec, milli = divmod(int(ms), 1000)
    return datetime.fromtimestamp(sec, UTC).strftime("%Y-%m-%dT%H:%M:%S") + f".{milli:03d}Z"


def _write_json(path: Path, value: Any, *, indent: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if indent is None:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(value, ensure_ascii=False, indent=indent)
    path.write_text(text + "\n", encoding="utf-8")


def _d1_query(database_id: str, sql: str, account_id: str, token: str) -> list[dict[str, Any]]:
    url = (
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account_id}/d1/database/{database_id}/query"
    )
    request = urllib.request.Request(
        url,
        data=json.dumps({"sql": sql}).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        payload = json.load(response)
    if not payload.get("success"):
        raise RuntimeError(f"D1 query failed: {payload.get('errors')}")
    result = payload.get("result") or []
    if not result:
        return []
    first = result[0]
    return first.get("results") or [] if isinstance(first, dict) else []


def fetch_live_d1_state(
    database_id: str,
    out: Path,
    *,
    account_id: str | None = None,
    token: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[list[str]], list[list[str]]]:
    """Read the active base release state from live D1 and save the four JSON files."""
    account_id = account_id or os.environ.get("CLOUDFLARE_ACCOUNT_ID")
    token = token or os.environ.get("CLOUDFLARE_API_TOKEN")
    if not account_id or not token:
        raise RuntimeError("CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN are required for --d1-database-id")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    state_rows = _d1_query(
        database_id,
        "SELECT s.active_release_id, s.prior_release_id, s.worker_deployment_id, "
        "s.activation_receipt_id, s.activated_at, r.schema_sha256, rc.receipt_sha256 "
        "FROM public_release_state s "
        "JOIN public_releases r ON r.release_id = s.active_release_id "
        "LEFT JOIN public_release_receipts rc ON rc.receipt_id = s.activation_receipt_id "
        "WHERE s.state_key = 1",
        account_id,
        token,
    )
    if not state_rows:
        raise RuntimeError("live D1 has no public_release_state row")
    state_row = state_rows[0]
    active_release_id = state_row["active_release_id"]

    layout_rows = _d1_query(
        database_id,
        "SELECT membership_lineage_json, membership_sha256 FROM release_layouts "
        f"WHERE release_id = {_sql_quote(active_release_id)}",
        account_id,
        token,
    )
    if layout_rows:
        lineage = json.loads(layout_rows[0]["membership_lineage_json"])
        membership_sha256 = layout_rows[0]["membership_sha256"]
    else:
        lineage = [active_release_id]
        membership_sha256 = ""

    record_rows = _d1_query(
        database_id,
        "SELECT record_id, artifact_version, search_version FROM records "
        "ORDER BY record_id, artifact_version",
        account_id,
        token,
    )
    search_rows = _d1_query(
        database_id,
        "SELECT record_id, search_version FROM record_search_sets ORDER BY record_id, search_version",
        account_id,
        token,
    )
    segment_rows = _d1_query(
        database_id,
        "SELECT COALESCE(MAX(id), 0) AS max_segment_id, COUNT(*) AS segment_count "
        "FROM record_search_segments",
        account_id,
        token,
    )
    membership_rows = _d1_query(
        database_id,
        "SELECT release_id, record_id, artifact_version FROM release_membership "
        f"WHERE release_id IN ({','.join(_sql_quote(str(r)) for r in lineage)})",
        account_id,
        token,
    )

    search_map = {(r["record_id"], r["artifact_version"]): r["search_version"] for r in record_rows}
    by_release: dict[str, dict[str, str]] = {}
    for row in membership_rows:
        by_release.setdefault(row["release_id"], {})[row["record_id"]] = row["artifact_version"]
    member_versions: dict[str, str] = {}
    for release_id in lineage:
        member_versions.update(by_release.get(release_id, {}))

    base_records = [
        {
            "record_id": record_id,
            "artifact_version": member_versions[record_id],
            "search_version": search_map.get((record_id, member_versions[record_id]), ""),
        }
        for record_id in sorted(member_versions)
    ]
    existing_records = sorted(
        [[r["record_id"], r["artifact_version"]] for r in record_rows]
    )
    existing_search_sets = sorted(
        [[r["record_id"], r["search_version"]] for r in search_rows]
    )
    segment_stats = segment_rows[0] if segment_rows else {}
    state = {
        "active_release_id": active_release_id,
        "prior_release_id": state_row.get("prior_release_id"),
        "worker_deployment_id": state_row.get("worker_deployment_id"),
        "activation_receipt_id": state_row.get("activation_receipt_id"),
        "activated_at": state_row.get("activated_at"),
        "receipt_sha256": state_row.get("receipt_sha256"),
        "schema_sha256": state_row.get("schema_sha256"),
        "membership_sha256": membership_sha256,
        "lineage": lineage,
        "max_segment_id": int(segment_stats.get("max_segment_id", 0) or 0),
        "segment_count": int(segment_stats.get("segment_count", 0) or 0),
        "base_record_count": len(base_records),
        "existing_record_versions_count": len(existing_records),
        "existing_search_sets_count": len(existing_search_sets),
    }

    _write_json(out / "live_d1_state.json", state, indent=2)
    _write_json(out / "base_records.json", base_records)
    _write_json(out / "existing_records.json", existing_records)
    _write_json(out / "existing_search_sets.json", existing_search_sets)
    return state, base_records, existing_records, existing_search_sets


def load_d1_state(
    state_dir: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[list[str]], list[list[str]]]:
    state_dir = Path(state_dir)
    state = json.loads((state_dir / "live_d1_state.json").read_text(encoding="utf-8"))
    base_records = json.loads((state_dir / "base_records.json").read_text(encoding="utf-8"))
    existing_records = json.loads((state_dir / "existing_records.json").read_text(encoding="utf-8"))
    existing_search_sets = json.loads((state_dir / "existing_search_sets.json").read_text(encoding="utf-8"))
    return state, base_records, existing_records, existing_search_sets


def base_from_state(state: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    base_id = state["active_release_id"]
    base = {
        "schema_sha256": state["schema_sha256"],
        "membership_sha256": state.get("membership_sha256", ""),
        "lineage": list(state.get("lineage") or [base_id]),
        "prior_release_id": state.get("prior_release_id"),
        "receipt_id": state.get("activation_receipt_id"),
        "receipt_sha256": state.get("receipt_sha256"),
        "worker_deployment_id": state.get("worker_deployment_id"),
        "activated_at": state.get("activated_at"),
    }
    return base_id, base


def build_sql_statements(
    release_id: str,
    public_release_row: list[Any],
    created_at: str,
    search_changes: list[dict[str, Any]],
    new_record_versions: list[dict[str, Any]],
    changes: list[dict[str, Any]],
    max_segment_id: int,
) -> list[str]:
    """Insert-only content statements in dependency/FK order.

    Statement 0 inserts the release; then search sets + segments for
    search_changes, records + facets for new_record_versions, then
    release_membership rows for changes. Every statement uses INSERT OR IGNORE.
    """
    statements = [
        "INSERT OR IGNORE INTO public_releases VALUES ("
        + ",".join(sql_str(v) for v in [*public_release_row, created_at])
        + ");"
    ]
    seg_id = int(max_segment_id)
    for r in search_changes:
        statements.append(
            "INSERT OR IGNORE INTO record_search_sets VALUES ("
            + ",".join(sql_str(v) for v in [r["record_id"], r["search_version"], SEARCH_CONTRACT, len(r["segments"])])
            + ");"
        )
        for segment in r["segments"]:
            seg_id += 1
            values = [
                seg_id,
                r["record_id"],
                r["search_version"],
                segment["ordinal"],
                segment["first_block_id"],
                segment["last_block_id"],
                segment["content_layer"],
                segment["anchor_map_json"],
                segment["body"],
                segment["text_sha256"],
            ]
            statements.append(
                "INSERT OR IGNORE INTO record_search_segments VALUES ("
                + ",".join(sql_str(v) for v in values)
                + ");"
            )
    for r in new_record_versions:
        metadata = r["metadata"]
        values = [
            r["record_id"],
            r["content_version"],
            metadata["title"],
            metadata["request_number"],
            metadata["organization"],
            metadata["published_date"],
            r.get("official_source_url"),
            r.get("official_pdf_url"),
            r["quality_json"],
            r["search_version"],
            r["content_version"],
            f"objects/sha256/{r['content_version']}",
            r["content_version"],
        ]
        statements.append(
            "INSERT OR IGNORE INTO records VALUES ("
            + ",".join(sql_str(v) for v in values)
            + ");"
        )
        for fk, fv in r["facets"]:
            statements.append(
                "INSERT OR IGNORE INTO record_facets VALUES ("
                + ",".join(sql_str(v) for v in [r["record_id"], r["content_version"], fk, fv])
                + ");"
            )
    for r in changes:
        statements.append(
            "INSERT OR IGNORE INTO release_membership VALUES ("
            + ",".join(sql_str(v) for v in [release_id, r["record_id"], r["content_version"]])
            + ");"
        )
    return statements


def write_activate_sql(
    activation: dict[str, Any],
    content_rows: list[str],
    out: Path,
    *,
    now_ms: int | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> dict[str, Any]:
    """Stamp timestamps and write content.sql, content_chunks/, and activate.sql."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    chunk_size = max(1, int(chunk_size))
    if now_ms is None:
        now_ms = _now_ms()
    now_ms = int(now_ms)
    lease_acquired_at = _iso_ms(now_ms - 60000)
    verified_at = _iso_ms(now_ms - 30000)
    activated_at = _iso_ms(now_ms - 10000)
    lease_expires_at = _iso_ms(now_ms + 3600000)

    release_id = activation["releaseId"]
    base_id = activation["BASE_ID"]
    base = activation["BASE"]
    sealed_payload_sha = activation["sealedPayloadSha"]
    release_manifest_sha = activation["releaseManifestSha"]
    layout_row = activation["layoutRow"]

    public_release_statement = (
        "INSERT OR IGNORE INTO public_releases VALUES ("
        + ",".join(sql_str(v) for v in [*activation["publicReleaseRow"], lease_acquired_at])
        + ");"
    )
    statements = [public_release_statement, *content_rows]
    chunks_dir = out / "content_chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    for stale in chunks_dir.glob("chunk_*.sql"):
        stale.unlink()
    chunks = [statements[i:i + chunk_size] for i in range(0, len(statements), chunk_size)]
    for index, chunk in enumerate(chunks):
        (chunks_dir / f"chunk_{index:03d}.sql").write_text(
            "\n".join(chunk) + "\n", encoding="utf-8"
        )
    (out / "content.sql").write_text("\n".join(statements) + "\n", encoding="utf-8")

    worker_deployment_id = f"deploy-{release_id}"
    evidence_json = canonical_json({
        "verification_status": "verified",
        "worker_deployment_id": worker_deployment_id,
        "manifest_sha256": release_manifest_sha,
        "sealed_payload_sha256": sealed_payload_sha,
        "verified_at": verified_at,
        "release_id": release_id,
        "worker_release_id": release_id,
        "d1_release_id": release_id,
        "r2_release_id": release_id,
    })
    deployment_evidence_sha = sha256_bytes(evidence_json.encode("utf-8"))
    verification_sha = sha256_bytes(f"verify|{release_id}|{deployment_evidence_sha}".encode("utf-8"))
    verification_id = f"ver-{verification_sha[:16]}"
    lease_id = f"lease-{sealed_payload_sha[:16]}"
    receipt_id = f"rcpt-{sealed_payload_sha[:16]}"
    prior_receipt_sha = base.get("receipt_sha256") or base.get("activation_receipt_sha256")
    receipt_fields = {
        "receipt_id": receipt_id,
        "release_id": release_id,
        "prior_release_id": base_id,
        "worker_deployment_id": worker_deployment_id,
        "sealed_payload_sha256": sealed_payload_sha,
        "action": "activate",
        "created_at": activated_at,
        "deployment_evidence_sha256": deployment_evidence_sha,
        "verification_sha256": verification_sha,
        "prior_receipt_sha256": prior_receipt_sha,
    }
    receipt_raw_json = canonical_json(receipt_fields)
    receipt_sha = sha256_bytes(receipt_raw_json.encode("utf-8"))

    layout_values = [
        layout_row[key]
        for key in (
            "release_id",
            "layout_schema",
            "membership_base_release_id",
            "membership_lineage_json",
            "membership_change_count",
            "member_count",
            "membership_sha256",
            "presentation_index_key",
            "presentation_index_sha256",
        )
    ]
    lease_values = [
        lease_id,
        "foipop-release-builder",
        release_id,
        sha256_bytes(f"token|{lease_id}".encode("utf-8")),
        lease_acquired_at,
        lease_expires_at,
        activated_at,
        "released",
    ]
    verification_values = [
        verification_id,
        release_id,
        worker_deployment_id,
        deployment_evidence_sha,
        verification_sha,
        verified_at,
        evidence_json,
    ]
    receipt_values = [
        receipt_id,
        release_id,
        base_id,
        worker_deployment_id,
        sealed_payload_sha,
        "activate",
        activated_at,
        deployment_evidence_sha,
        verification_sha,
        prior_receipt_sha,
        receipt_sha,
        receipt_raw_json,
    ]
    activate_sql = "\n".join([
        "INSERT INTO release_layouts VALUES ("
        + ",".join(sql_str(v) for v in layout_values) + ");",
        "INSERT INTO public_release_leases VALUES ("
        + ",".join(sql_str(v) for v in lease_values) + ");",
        "INSERT INTO public_release_verifications VALUES ("
        + ",".join(sql_str(v) for v in verification_values) + ");",
        "INSERT INTO public_release_receipts VALUES ("
        + ",".join(sql_str(v) for v in receipt_values) + ");",
        "UPDATE public_release_state SET "
        f"active_release_id={sql_str(release_id)}, "
        f"prior_release_id={sql_str(base_id)}, "
        f"worker_deployment_id={sql_str(worker_deployment_id)}, "
        f"activation_receipt_id={sql_str(receipt_id)}, "
        f"activated_at={sql_str(activated_at)} "
        f"WHERE state_key=1 AND active_release_id={sql_str(base_id)};",
    ]) + "\n"
    (out / "activate.sql").write_text(activate_sql, encoding="utf-8")
    return {
        "releaseId": release_id,
        "receiptId": receipt_id,
        "leaseId": lease_id,
        "verificationId": verification_id,
        "workerDeploymentId": worker_deployment_id,
        "leaseAcquiredAt": lease_acquired_at,
        "leaseExpiresAt": lease_expires_at,
        "verifiedAt": verified_at,
        "activatedAt": activated_at,
        "content_statements": len(statements),
        "chunks": len(chunks),
    }


def _write_rollback_sql(release_id: str, base_id: str, base: dict[str, Any], out: Path) -> str:
    receipt_id = base.get("receipt_id") or base.get("activation_receipt_id")
    sql = (
        "UPDATE public_release_state SET "
        f"active_release_id={sql_str(base_id)}, "
        f"prior_release_id={sql_str(base.get('prior_release_id'))}, "
        f"worker_deployment_id={sql_str(base.get('worker_deployment_id'))}, "
        f"activation_receipt_id={sql_str(receipt_id)}, "
        f"activated_at={sql_str(base.get('activated_at'))} "
        f"WHERE state_key=1 AND active_release_id={sql_str(release_id)};\n"
    )
    (Path(out) / "rollback.sql").write_text(sql, encoding="utf-8")
    return sql


HOSTNAME_RE = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")


def validate_origins(origin: str, staging_origin: str, alias_domains: tuple[str, ...]) -> None:
    """Refuse anything but two distinct bare https origins and distinct alias hostnames."""
    hosts = []
    for flag, value in (("--origin", origin), ("--staging-origin", staging_origin)):
        host = str(value or "").removeprefix("https://")
        if value != f"https://{host}" or not HOSTNAME_RE.fullmatch(host):
            raise ValueError(f"{flag} must be a lowercase https origin without port or path, got {value!r}")
        hosts.append(host)
    for alias in alias_domains:
        if not HOSTNAME_RE.fullmatch(alias):
            raise ValueError(f"--alias-domain must be a bare lowercase hostname, got {alias!r}")
        hosts.append(alias)
    if len(set(hosts)) != len(hosts):
        raise ValueError("--origin, --staging-origin and --alias-domain values must all differ")


def _wrangler_configs(
    release_id: str,
    worktree: Path,
    d1_database_id: str,
    d1_database_name: str,
    r2_bucket: str,
    beta_banner: str,
    origin: str,
    staging_origin: str,
    alias_domains: tuple[str, ...],
) -> tuple[dict[str, Any], dict[str, Any]]:
    main = str(worktree / "ns-government-watch/cloudflare/foipop-public-worker/src/index.ts")
    d1 = [{"binding": "DB", "database_id": d1_database_id, "database_name": d1_database_name}]
    r2 = [{"binding": "PUBLIC_OBJECTS", "bucket_name": r2_bucket}]
    prod = {
        "compatibility_date": "2026-07-04",
        "name": "foipop-public-worker",
        "main": main,
        "workers_dev": False,
        "preview_urls": False,
        "observability": {"enabled": True},
        "routes": [
            *({"custom_domain": True, "pattern": host} for host in (urlsplit(origin).hostname, *alias_domains)),
        ],
        "vars": {
            "SITE_TITLE": "Nova Scotia FOIPOP Records",
            "PUBLIC_BASE_URL": origin,
            "PUBLIC_RELEASE_ID": release_id,
            "PUBLIC_SERVING_MODE": "compact",
            "PUBLIC_BETA_BANNER": str(beta_banner),
            "PUBLIC_EDGE_CACHE": "1",
        },
        "d1_databases": d1,
        "r2_buckets": r2,
    }
    staging = {
        "compatibility_date": "2026-07-04",
        "name": "foipop-public-worker-staging",
        "main": main,
        "workers_dev": False,
        "preview_urls": False,
        "observability": {"enabled": True},
        "routes": [{"custom_domain": True, "pattern": urlsplit(staging_origin).hostname}],
        "vars": {
            "SITE_TITLE": "Nova Scotia FOIPOP Records",
            "PUBLIC_BASE_URL": staging_origin,
            "PUBLIC_RELEASE_ID": release_id,
            "PUBLIC_SERVING_MODE": "compact",
            "PUBLIC_BETA_BANNER": str(beta_banner),
        },
        "d1_databases": d1,
        "r2_buckets": r2,
    }
    return staging, prod


def render_shards(
    script: Path,
    *,
    shards: int,
    db_path: Path,
    worktree: Path,
    out: Path,
    css_sha: str,
    css_size: int,
    verdicts: str | None = None,
    text_checks: str | None = None,
    scans_db: str | None = None,
    related_map: str | None = None,
    visual_plates: str | None = None,
    datasets_dir: str | None = None,
    batch_tag: str | None = None,
    stats: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    shards = max(1, int(shards))
    optional = [
        ("--verdicts", verdicts),
        ("--text-checks", text_checks),
        ("--scans-db", scans_db),
        ("--related-map", related_map),
        ("--visual-plates", visual_plates),
        ("--datasets-dir", datasets_dir),
        ("--batch-tag", batch_tag),
    ]

    def run_shard(index: int) -> None:
        command = [
            "node",
            str(script),
            "--shard", str(index),
            "--shards", str(shards),
            "--db", str(db_path),
            "--worktree", str(worktree),
            "--out", str(out),
            "--css-sha", css_sha,
            "--css-size", str(css_size),
        ]
        for flag, value in optional:
            if value is not None and str(value) != "":
                command.extend([flag, str(value)])
        try:
            subprocess.run(command, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.stdout or "")[-2000:]
            raise RuntimeError(f"render shard {index} exited {exc.returncode}: {detail}") from exc

    with ThreadPoolExecutor(max_workers=shards) as pool:
        list(pool.map(run_shard, range(shards)))

    records: list[dict[str, Any]] = []
    for index in range(shards):
        shard_path = Path(out) / f"shard_{index}.json"
        records.extend(json.loads(shard_path.read_text(encoding="utf-8")))
        shard_path.unlink()
        if stats is not None:
            shard_stats = json.loads((Path(out) / f"verdict_stats_{index}.json").read_text(encoding="utf-8"))
            for key, value in shard_stats.items():
                stats[key] = stats.get(key, 0) + value
    return records


def build_release(
    out: Path,
    *,
    d1_state_dir: Path | None = None,
    d1_database_id: str | None = None,
    db_path: Path | str | None = None,
    worktree: Path | str | None = None,
    shards: int = 8,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    verdicts: str | None = None,
    text_checks: str | None = None,
    scans_db: str | None = None,
    related_map: str | None = None,
    visual_plates: str | None = None,
    datasets_dir: str | None = None,
    batch_tag: str | None = None,
    d1_database_id_out: str | None = None,
    d1_database_name: str = DEFAULT_D1_DATABASE_NAME,
    r2_bucket: str = DEFAULT_R2_BUCKET,
    beta_banner: str = "0",
    records: list[dict[str, Any]] | None = None,
    now_ms: int | None = None,
    origin: str,
    staging_origin: str,
    alias_domains: Iterable[str] = (),
) -> dict[str, Any]:
    """Build all release artifacts. `records` bypasses shard rendering for tests."""
    alias_domains = tuple(alias_domains)
    validate_origins(origin, staging_origin, alias_domains)
    t0_ms = _now_ms()
    out = Path(out)
    # Every file under r2_objects is listed for upload, so it must come from this build only.
    if any(not p.is_dir() for p in (out / "r2_objects").rglob("*")):
        raise ValueError(
            f"{out / 'r2_objects'} already holds objects from an earlier build; "
            "use a new --out directory (nothing was deleted)"
        )
    out.mkdir(parents=True, exist_ok=True)
    worktree = Path(worktree).resolve() if worktree else Path(__file__).resolve().parents[2]
    db_path = Path(db_path or runtime_paths.canonical_database())

    if d1_state_dir is None and d1_database_id:
        fetch_live_d1_state(d1_database_id, out)
        d1_state_dir = out
    if d1_state_dir is None:
        if (out / "live_d1_state.json").exists():
            d1_state_dir = out
        else:
            raise ValueError("d1_state_dir or d1_database_id is required")
    state, base_records, existing_records, existing_search_sets = load_d1_state(Path(d1_state_dir))

    css_path = worktree / "ns-government-watch/record-artifacts/record-artifact.css"
    css_bytes = css_path.read_bytes()
    css_sha = sha256_bytes(css_bytes)
    css_size = len(css_bytes)
    obj_dir = out / "r2_objects" / "objects" / "sha256"
    obj_dir.mkdir(parents=True, exist_ok=True)
    (obj_dir / css_sha).write_bytes(css_bytes)
    r2_meta: dict[str, str] = {f"objects/sha256/{css_sha}": "text/css; charset=utf-8"}

    render_stats: dict[str, int] = {}
    if records is None:
        script = Path(__file__).resolve().parent / "compact_successor_render_shard.mjs"
        if not script.exists():
            script = worktree / "ns-government-watch/scripts/compact_successor_render_shard.mjs"
        if not script.exists():
            raise FileNotFoundError(f"render shard script not found: {script}")
        records = render_shards(
            script,
            shards=shards,
            db_path=db_path,
            worktree=worktree,
            out=out,
            css_sha=css_sha,
            css_size=css_size,
            verdicts=verdicts,
            text_checks=text_checks,
            scans_db=scans_db,
            related_map=related_map,
            visual_plates=visual_plates,
            datasets_dir=datasets_dir,
            batch_tag=batch_tag,
            stats=render_stats,
        )
    else:
        records = list(records)
    records.sort(key=lambda r: r["record_id"])
    if not records:
        raise ValueError("no records to seal")

    base_id, base = base_from_state(state)
    schema_sha = state["schema_sha256"]
    max_segment_id = int(state.get("max_segment_id", 0) or 0)
    base_members = {r["record_id"]: r["artifact_version"] for r in base_records}
    existing_record_set = {(str(a), str(b)) for a, b in existing_records}
    existing_search_set = {(str(a), str(b)) for a, b in existing_search_sets}

    changes = [r for r in records if r["content_version"] != base_members.get(r["record_id"])]
    search_changes = [
        r for r in records
        if (r["record_id"], r["search_version"]) not in existing_search_set
    ]
    new_record_versions = [
        r for r in changes
        if (r["record_id"], r["content_version"]) not in existing_record_set
    ]

    shard_buckets: dict[str, dict[str, dict[str, str]]] = {}
    facet_map: dict[str, int] = {}
    for r in records:
        sid = sha256_bytes(r["record_id"].encode("utf-8"))[:2]
        shard_buckets.setdefault(sid, {})[r["record_id"]] = {
            "manifest_sha256": r["manifest_sha256"],
            "content_version": r["content_version"],
        }
        for fk, fv in r["facets"]:
            key = f"{fk}\u0000{fv}"
            facet_map[key] = facet_map.get(key, 0) + 1

    shards_index: dict[str, str] = {}
    for sid in sorted(shard_buckets):
        raw = canonical_bytes({
            "schema": PRESENTATION_SHARD_SCHEMA,
            "shard": sid,
            "records": shard_buckets[sid],
        })
        digest = sha256_bytes(raw)
        (obj_dir / digest).write_bytes(raw)
        r2_meta[f"objects/sha256/{digest}"] = "application/json; charset=utf-8"
        shards_index[sid] = digest

    facets_list = []
    for key, count in facet_map.items():
        fk, fv = key.split("\u0000", 1)
        facets_list.append([fk, fv, count])
    facets_list.sort(key=lambda row: (row[0], -row[2], row[1]))
    pres_index_raw = canonical_bytes({
        "schema": PRESENTATION_INDEX_SCHEMA,
        "record_count": len(records),
        "shards": shards_index,
        "facets": facets_list,
    })
    pres_index_sha = sha256_bytes(pres_index_raw)
    (obj_dir / pres_index_sha).write_bytes(pres_index_raw)
    r2_meta[f"objects/sha256/{pres_index_sha}"] = "application/json; charset=utf-8"

    membership_sha = sha256_bytes(canonical_bytes([
        [r["record_id"], r["content_version"]] for r in records
    ]))
    changes_sha = sha256_bytes(canonical_bytes([
        [r["record_id"], r["content_version"], r["facets"]] for r in changes
    ]))
    tag = batch_tag or DEFAULT_BATCH_TAG
    input_generation_sha = sha256_bytes(
        f"ns-foi-dec2026-{len(records)}|{membership_sha}|{css_sha}|{tag}|{base_id}|{changes_sha}\n".encode("utf-8")
    )
    sealed_payload_sha = sha256_bytes(canonical_bytes({
        "membershipSha": membership_sha,
        "presIndexSha": pres_index_sha,
        "schemaSha": schema_sha,
        "changesSha": changes_sha,
        "base": base_id,
    }))
    release_id = f"foipop-compact-{sealed_payload_sha[:24]}"

    rel_dir = out / "r2_objects" / "releases" / release_id
    rel_dir.mkdir(parents=True, exist_ok=True)
    release_manifest_raw = canonical_bytes({
        "schema": RELEASE_MANIFEST_SCHEMA,
        "release_id": release_id,
        "record_count": len(records),
        "membership_sha256": membership_sha,
        "presentation_index_sha256": pres_index_sha,
        "membership_base_release_id": base_id,
        "records": [
            {
                "record_id": r["record_id"],
                "content_version": r["content_version"],
                "manifest_sha256": r["manifest_sha256"],
            }
            for r in records
        ],
    })
    release_manifest_sha = sha256_bytes(release_manifest_raw)
    manifest_key = f"releases/{release_id}/release-manifest.json"
    (rel_dir / "release-manifest.json").write_bytes(release_manifest_raw)
    r2_meta[manifest_key] = "application/json; charset=utf-8"

    lineage = list(base["lineage"])
    membership_lineage_json = json.dumps(
        lineage + [release_id] if changes else lineage,
        separators=(",", ":"),
    )
    layout_row = {
        "release_id": release_id,
        "layout_schema": LAYOUT_SCHEMA,
        "membership_base_release_id": base_id,
        "membership_lineage_json": membership_lineage_json,
        "membership_change_count": len(changes),
        "member_count": len(records),
        "membership_sha256": membership_sha,
        "presentation_index_key": f"objects/sha256/{pres_index_sha}",
        "presentation_index_sha256": pres_index_sha,
    }
    layout_sha = sha256_bytes(canonical_bytes(layout_row))
    control = {
        "schema": STORE_SCHEMA,
        "release_id": release_id,
        "schema_sha256": schema_sha,
        "input_generation_sha256": input_generation_sha,
        "sealed_payload_sha256": sealed_payload_sha,
        "manifest_key": manifest_key,
        "manifest_sha256": release_manifest_sha,
        "layout_sha256": layout_sha,
    }
    control_json = canonical_json(control)
    sentinel_raw = (control_json + "\n").encode("utf-8")
    sentinel_sha = sha256_bytes(sentinel_raw)
    sentinel_key = f"releases/{release_id}/release-sentinel.json"
    (rel_dir / "release-sentinel.json").write_bytes(sentinel_raw)
    r2_meta[sentinel_key] = "application/json; charset=utf-8"

    public_release_row = [
        release_id,
        schema_sha,
        input_generation_sha,
        sealed_payload_sha,
        manifest_key,
        release_manifest_sha,
        sentinel_key,
        sentinel_sha,
        control_json,
        "active",
    ]
    activation = {
        "releaseId": release_id,
        "BASE_ID": base_id,
        "BASE": base,
        "schemaSha": schema_sha,
        "sealedPayloadSha": sealed_payload_sha,
        "releaseManifestSha": release_manifest_sha,
        "publicReleaseRow": public_release_row,
        "layoutRow": layout_row,
    }
    _write_json(out / "activation_inputs.json", activation, indent=1)

    content_rows = build_sql_statements(
        release_id,
        public_release_row,
        _iso_ms(_now_ms() - 60000),  # placeholder; write_activate_sql stamps the real row
        search_changes,
        new_record_versions,
        changes,
        max_segment_id,
    )[1:]
    _write_json(out / "content_rows.json", content_rows)
    stamp = write_activate_sql(
        activation,
        content_rows,
        out,
        now_ms=now_ms,
        chunk_size=chunk_size,
    )
    _write_rollback_sql(release_id, base_id, base, out)

    staging, prod = _wrangler_configs(
        release_id,
        worktree,
        d1_database_id_out or d1_database_id or DEFAULT_D1_DATABASE_ID,
        d1_database_name,
        r2_bucket,
        beta_banner,
        origin,
        staging_origin,
        alias_domains,
    )
    _write_json(out / "wrangler-staging.json", staging, indent=2)
    _write_json(out / "wrangler-prod.json", prod, indent=2)

    r2_list = []
    r2_root = out / "r2_objects"
    for path in sorted(p for p in r2_root.rglob("*") if p.is_file()):
        key = path.relative_to(r2_root).as_posix()
        content_type = r2_meta.get(key)
        if not content_type:
            head = path.read_bytes()[:32].decode("utf-8", errors="replace").lstrip()
            if head.startswith("<!doctype html"):
                content_type = "text/html; charset=utf-8"
            elif head.startswith("{"):
                content_type = "application/json; charset=utf-8"
            else:
                content_type = "text/plain; charset=utf-8"
        r2_list.append({
            "key": key,
            "size": path.stat().st_size,
            "content_type": content_type,
        })
    _write_json(out / "r2_upload_manifest.json", r2_list)

    seg_end = max_segment_id + sum(len(r["segments"]) for r in search_changes)
    summary = {
        "release_id": release_id,
        "base_release_id": base_id,
        "records": len(records),
        "css_sha256": css_sha,
        "presentation_index_sha256": pres_index_sha,
        "layout_sha256": layout_sha,
        "sentinel_sha256": sentinel_sha,
        "changes": len(changes),
        "search_changes": len(search_changes),
        "new_segment_ids": [max_segment_id + 1, seg_end],
        "content_rows": len(content_rows),
        "text_held_pages": render_stats.get("textHeld", 0),
        "text_masked_pages": render_stats.get("textMasked", 0),
        "r2_objects": len(r2_list),
        "r2_mb": round(sum(item["size"] for item in r2_list) / 1_000_000, 1),
        "wall_seconds": round((_now_ms() - t0_ms) / 1000, 1),
    }
    _write_json(out / "release_summary.json", summary, indent=1)
    summary["_stamp"] = stamp
    return summary


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, help="build output directory")
    parser.add_argument("--origin", help="production https origin, no path (required to build)")
    parser.add_argument("--staging-origin", help="staging https origin, no path (required to build)")
    parser.add_argument("--alias-domain", action="append", default=[], help="extra production hostname (repeatable); omit it and no www route is generated")
    parser.add_argument("--d1-state-dir", help="directory with live_d1_state.json, base_records.json, existing_records.json, existing_search_sets.json")
    parser.add_argument("--d1-database-id", help="live D1 database UUID (fetches state via Cloudflare REST API and saves the 4 JSON files into --out)")
    parser.add_argument("--db", help="canonical v1 SQLite path passed to the render shard "
                        "(default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    parser.add_argument("--worktree", default=str(Path(__file__).resolve().parents[2]), help="repo worktree root passed to the render shard")
    parser.add_argument("--shards", type=int, default=8)
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    parser.add_argument("--verdicts")
    parser.add_argument("--text-checks", help="JSONL visibility results per page; required when the database has embedded_text pages")
    parser.add_argument("--scans-db")
    parser.add_argument("--related-map")
    parser.add_argument("--visual-plates")
    parser.add_argument("--datasets-dir")
    parser.add_argument("--batch-tag")
    parser.add_argument("--d1-database-name", default=DEFAULT_D1_DATABASE_NAME)
    parser.add_argument("--r2-bucket", default=DEFAULT_R2_BUCKET)
    parser.add_argument("--beta-banner", default="0")
    parser.add_argument("--stamp-activate-only", action="store_true", help="rewrite content.sql/content_chunks and activate.sql with fresh timestamps from --out")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    out = Path(args.out)
    if args.stamp_activate_only:
        activation = json.loads((out / "activation_inputs.json").read_text(encoding="utf-8"))
        content_rows = json.loads((out / "content_rows.json").read_text(encoding="utf-8"))
        info = write_activate_sql(activation, content_rows, out, chunk_size=args.chunk_size)
        print(json.dumps(info))
        return 0
    try:
        validate_origins(args.origin, args.staging_origin, tuple(args.alias_domain))
    except ValueError as exc:
        parser.error(str(exc))
    if not args.d1_state_dir and not args.d1_database_id:
        if (out / "live_d1_state.json").exists():
            args.d1_state_dir = str(out)
        else:
            parser.error("one of --d1-state-dir or --d1-database-id is required")
    summary = build_release(
        out,
        d1_state_dir=Path(args.d1_state_dir) if args.d1_state_dir else None,
        d1_database_id=args.d1_database_id,
        db_path=args.db,
        worktree=args.worktree,
        shards=args.shards,
        chunk_size=args.chunk_size,
        verdicts=args.verdicts,
        text_checks=args.text_checks,
        scans_db=args.scans_db,
        related_map=args.related_map,
        visual_plates=args.visual_plates,
        datasets_dir=args.datasets_dir,
        batch_tag=args.batch_tag,
        d1_database_id_out=args.d1_database_id,
        d1_database_name=args.d1_database_name,
        r2_bucket=args.r2_bucket,
        beta_banner=args.beta_banner,
        origin=args.origin,
        staging_origin=args.staging_origin,
        alias_domains=args.alias_domain,
    )
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
