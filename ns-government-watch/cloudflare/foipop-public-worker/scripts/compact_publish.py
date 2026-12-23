#!/usr/bin/env python3
"""Small additive production candidate runbook. Every phase is offline unless --execute.

Use `cf run workers-deploy -- ... --execute` for API/Worker phases. Upload/verify
also require helper-supplied, bucket-scoped R2 S3 credentials (see COMPACT.md).
No delete, drop, replace, legacy schema mutation, Access edit or PDF upload path.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from urllib.request import Request, build_opener

from compact_import import (DEFAULT_BUDGET, Journal, canonical, digest, durable_json, effective_members,
                            import_rows, insert_sql, literal, load_layout_plan, load_rows, query_rows,
                            verify_layout_rows, verify_rows)
from compact_r2 import DEFAULT_CONCURRENCY as R2_CONCURRENCY, MAX_CONCURRENCY as R2_MAX_CONCURRENCY, NoRedirect, R2, upload_objects, verify_objects
import compact_smoke

ROOT = Path(__file__).resolve().parents[3]
WORKER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from foipop_compact_projection import verify_delta, verify_projection  # noqa: E402
import foipop_runtime_paths as runtime_paths  # noqa: E402

FIRST_RUN_PHASES = ("plan", "create", "schema", "upload", "import", "verify", "lease", "deploy", "activate", "smoke", "reconcile")
# A successor reuses the active candidate: no create/schema, pointer-first-until-last.
DRY_RUN_EXIT = 3  # a remote phase invoked without --execute
SUCCESSOR_PHASES = ("plan", "schema-check", "schema-extend", "upload", "import", "verify", "lease", "deploy", "activate", "smoke", "rollback", "reconcile")
# Additive foipop.compact-layout/v1 objects that schema-extend may create on a live v2
# candidate. Anything else missing, or any existing object that differs, still stops.
LAYOUT_SCHEMA_OBJECTS = ("release_layouts", "release_membership", "release_layouts_no_update", "release_layouts_no_delete",
                         "release_membership_no_update", "release_membership_no_delete", "release_membership_sealed",
                         "release_layouts_sealed", "public_release_leases_release", "records_catalogue")
PHASES = FIRST_RUN_PHASES
ALL_PHASES = tuple(dict.fromkeys(FIRST_RUN_PHASES + SUCCESSOR_PHASES))
UUID = r"[a-f0-9-]{36}"
HOLDER = os.environ.get("NS_FOI_COMPACT_PUBLISH_HOLDER", "ns-foi-7c/#24")
LEASE_HOURS = 1
LEASE_MARGIN_MINUTES = 10  # activation needs at least this much lease left at every D1 write


def require(ok, message):
    if not ok:
        raise ValueError(message)


def stamp():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def db_binding(config, name="DB"):
    """Select a D1 binding by name, never by list position; a dual baseline may list
    COMPACT_CANDIDATE before DB and position must not select the legacy store."""
    matches = [entry for entry in config.get("d1_databases", []) if entry.get("binding") == name]
    require(len(matches) == 1, f"baseline must preserve exactly one {name} binding")
    return matches[0]


def require_live_lease(api, lease_id, minutes=LEASE_MARGIN_MINUTES):
    """Re-read our own D1 lease row before activation's first D1 write and again before
    the pointer write. The local run.json copy is not authority: the row must still be
    active and safely unexpired."""
    rows = query_rows(api, "SELECT * FROM public_release_leases WHERE lease_id=?", [lease_id])
    require(len(rows) == 1 and rows[0]["status"] == "active", "own activation lease is not active in D1")
    deadline = (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
    require(str(rows[0]["expires_at"]) > deadline, f"own lease expires within {minutes} minutes; "
            "rerun the lease phase for a fresh lease, then activate")


def new_lease(release):
    return {"lease_id": "lease-" + secrets.token_hex(16), "holder": HOLDER, "release_id": release,
            "token_sha256": digest(secrets.token_bytes(32)), "acquired_at": stamp(),
            "expires_at": (datetime.now(UTC) + timedelta(hours=LEASE_HOURS)).isoformat().replace("+00:00", "Z"),
            "released_at": None, "status": "active"}


def replace_lapsed_own_lease(api, run, *, release, expect_active_release):
    """Lease recovery: our own lease for THIS release that can no longer cover an
    activation (expired, or inside the activation margin) is retired in favour of a fresh
    one, but only while the pointer still names the release this successor replaces and
    the activation has not completed. Both leases stay in run.json. A lease we did not
    mint is never adopted: only run["lease"] is considered here."""
    own = run.get("lease")
    if not own:
        return None
    rows = query_rows(api, "SELECT * FROM public_release_leases WHERE lease_id=?", [own["lease_id"]])
    row = rows[0] if rows else own
    require(row["holder"] == HOLDER and row["release_id"] == release == own["release_id"],
            "recorded lease is not this publisher's lease for this release")
    margin = (datetime.now(UTC) + timedelta(minutes=LEASE_MARGIN_MINUTES)).isoformat().replace("+00:00", "Z")
    if str(row["expires_at"]) > margin and (row["status"] == "active" if rows else True):
        return None  # still covers an activation (inserted, or minted but not yet inserted): keep it
    require(not run.get("activated"), "activation already completed; a fresh lease is never needed")
    pointer = query_rows(api, "SELECT * FROM public_release_state WHERE state_key=1")
    require(len(pointer) == 1 and pointer[0]["active_release_id"] == expect_active_release,
            "active pointer moved since the plan; refusing a fresh lease (re-plan)")
    run.setdefault("lease_history", []).append({**own, "replaced_at": stamp(),
        "replaced_because": "expired" if str(row["expires_at"]) <= stamp() else "inside activation margin",
        "d1_status_at_replacement": row["status"] if rows else "never-inserted"})
    run["lease"] = new_lease(release)
    return run["lease"]


def retire_own_lease(api, journal, row, *, now):
    """Close a superseded lease of our own (recorded in run["lease_history"])."""
    require(row["holder"] == HOLDER, "superseded own lease holder mismatch")
    new_status = "released" if str(row["expires_at"]) > now else "expired"
    journal.write(api, "UPDATE public_release_leases SET status=" + literal(new_status) + ", released_at=" + literal(now) +
                  " WHERE lease_id=" + literal(row["lease_id"]) + " AND status='active';", label="own-lease-" + new_status)
    return {"lease_id": row["lease_id"], "status": new_status}


def rebind_identity(stored, current, old_source, *, what):
    """--rebind-source-from: adopt a publisher-script change in an unfinished run. Only
    source_sha256 may differ, and only from the exact hash the operator names."""
    if stored == current:
        return False
    require(re.fullmatch(r"[a-f0-9]{64}", old_source or ""), "--rebind-source-from must be the run's recorded 64-hex source_sha256")
    require({k: v for k, v in stored.items() if k != "source_sha256"} == {k: v for k, v in current.items() if k != "source_sha256"},
            f"{what} belongs to a different sealed input or baseline; only the source hash can be rebound")
    require(stored.get("source_sha256") == old_source, f"--rebind-source-from does not match the {what}'s recorded source_sha256")
    return True


def source_map():
    """Per-file digests behind source_sha256, recorded so a later rebind can prove that
    only publisher scripts (never deployed Worker code) changed."""
    files = sorted([*WORKER.glob("src/*.ts"), *WORKER.glob("scripts/compact_*.py"), WORKER / "package-lock.json"])
    return {str(p.relative_to(WORKER)): digest(p.read_bytes()) for p in files}


def release_superseded_lease(api, journal, row, *, superseded, now):
    """Release the live lease of the release we are superseding (same holder). Any other
    live lease belongs to another publisher and must stop the run (review-1 P1-2a)."""
    if row["holder"] != HOLDER:
        require(str(row["expires_at"]) <= now, "another publisher holds a live lease; do not release it")
        # The unique active-slot index includes expired timestamps. Retire only
        # this expired status; never change its holder/token or adopt its authority.
        journal.write(api, "UPDATE public_release_leases SET status='expired', released_at=" + literal(now) +
                      " WHERE lease_id=" + literal(row["lease_id"]) + " AND status='active' AND expires_at<=" + literal(now) + ";",
                      label="expired-foreign-lease")
        return {"lease_id": row["lease_id"], "status": "expired", "disposition": "expired-foreign-lease-retired"}
    if row["release_id"] != superseded:
        require(str(row["expires_at"]) <= now, "another publisher holds a live lease; do not release it")
        new_status = "expired"
    else:
        require(row["holder"] == HOLDER, "the prior release lease is held by another publisher; do not release it")
        new_status = "released" if str(row["expires_at"]) > now else "expired"
    journal.write(api, "UPDATE public_release_leases SET status=" + literal(new_status) + ", released_at=" + literal(now) + " WHERE lease_id=" + literal(row["lease_id"]) + " AND status='active';", label="successor-prior-lease-" + new_status)
    return {"lease_id": row["lease_id"], "status": new_status}


def pointer_aware_marker(config, deployment, source_hash):
    """Record that a successor-mode deploy put pointer-following code live. Version
    identity is the proof: a later unrelated deploy changes the version and re-arms the gate.
    `layout_aware` marks code that also resolves foipop.compact-layout/v1 releases."""
    return {"script": config["name"], "version_id": deployment["version_id"], "deployment_id": deployment["deployment_id"],
            "source_sha256": source_hash, "pointer_following": True, "layout_aware": True, "at": stamp()}


def require_pointer_aware(config, journal_root, run, readback, *, layout=False):
    """The live Worker must resolve the serving release from the D1 pointer before a
    successor activation may move that pointer. Otherwise the old pinned adapter
    fails readiness and the whole compact preview goes dark (review-1 P0-1)."""
    markers = [run.get("pointer_aware")]
    marker_path = journal_root / "pointer-aware.json"
    if marker_path.exists():
        markers.append(json.loads(marker_path.read_text()))
    for marker in markers:
        if (marker and marker.get("pointer_following") is True and marker.get("script") == config["name"]
                and marker.get("version_id") == readback["version_id"]):
            # A pointer-following Worker from before the layout reads release_records only: it
            # would serve a layout release with no members. Deploy layout-aware code first.
            if layout and marker.get("layout_aware") is not True:
                raise ValueError("a layout release requires a layout-aware Worker deploy first; run the successor deploy phase")
            return marker
    raise ValueError("successor activation requires a pointer-following Worker deploy first; run the successor deploy phase")


def lock(stack, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = stack.enter_context(path.open("a"))
    os.chmod(path, 0o600)
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


class API:
    def __init__(self, account, target=None):
        require(re.fullmatch(r"[a-f0-9]{32}", account), "invalid Cloudflare account id")
        self.base = f"https://api.cloudflare.com/client/v4/accounts/{account}"
        self.target = target
        self.token = os.environ["CLOUDFLARE_API_TOKEN"]
        self.opener = build_opener(NoRedirect())

    def call(self, method, path, payload=None, *, allow_failure=False):
        data = None if payload is None else canonical(payload).encode()
        with self.opener.open(Request(self.base + path, method=method, data=data,
                                      headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}), timeout=90) as response:
            value = json.load(response)
        if not allow_failure:
            require(value.get("success") is True, "Cloudflare API operation failed")
        return value

    def query(self, sql, params=()):
        require(self.target, "candidate D1 not selected")
        # Return native failures too: Journal must persist the response BEFORE
        # deciding whether its write outcome/meter is known enough to advance.
        return self.call("POST", f"/d1/database/{self.target}/query", {"sql": sql, "params": list(params)}, allow_failure=True)


def baseline(path, *, successor=False):
    config = json.loads(path.read_text())
    require("env" not in config, "use a flattened deployment-local JSON config, not tracked/env config")
    require(config.get("workers_dev") is False and config.get("preview_urls") is False, "Access boundary: workers_dev/preview_urls must remain disabled")
    require(re.fullmatch(r"[a-z0-9-]+", config.get("name", "")), "invalid Worker name")
    legacy = db_binding(config)
    require(re.fullmatch(r"[a-f0-9-]{36}", legacy["database_id"]) and len(set(legacy["database_id"].replace("-", ""))) > 1, "refusing placeholder legacy DB identity")
    buckets = config.get("r2_buckets", [])
    require(len(buckets) == 1 and buckets[0]["binding"] == "PUBLIC_OBJECTS" and "placeholder" not in buckets[0]["bucket_name"], "baseline must preserve the existing PUBLIC_OBJECTS")
    require(config["vars"].get("PUBLIC_RELEASE_ID"), "baseline must pin the live legacy release")
    mode = config["vars"].get("PUBLIC_SERVING_MODE", "legacy")
    if successor:
        # A successor baseline may already be the live dual deployment; both keep DB/bucket unchanged.
        require(mode in ("legacy", "dual"), "successor baseline serving mode must be legacy or dual")
    else:
        require([entry for entry in config["d1_databases"] if entry.get("binding") == "DB"] == config["d1_databases"], "baseline must contain only the existing legacy DB")
        require(mode == "legacy", "baseline must pin the live legacy release/mode")
    return config


def candidate_config(config, target, name, release, *, successor=False):
    legacy = db_binding(config)
    require(target != legacy["database_id"], "candidate MUST differ from DB")
    updated = json.loads(json.dumps(config))
    updated["main"] = str(WORKER / "src/index.ts")
    databases = [entry for entry in updated["d1_databases"] if entry.get("binding") != "COMPACT_CANDIDATE"]
    databases.append({"binding": "COMPACT_CANDIDATE", "database_id": target, "database_name": name})
    updated["d1_databases"] = databases
    updated["vars"].update(PUBLIC_SERVING_MODE="dual", COMPACT_RELEASE_ID=release)
    # Do not rewrite old DB, bucket, routes, or PUBLIC_RELEASE_ID for compact.
    assert db_binding(updated) == legacy
    assert updated["r2_buckets"] == config["r2_buckets"]
    return updated


def object_plan(projection, manifest):
    release = manifest["release_id"]
    for descriptor in manifest["objects"]:
        key = descriptor["object_key"]
        require(key == "objects/sha256/" + descriptor["sha256"], "not a content-addressed object")
        yield f"releases/{release}/{key}", projection / "r2_objects" / key, descriptor
    # Controls last, sentinel LAST. Neither can ever overwrite a legacy release.
    for name in ("release-manifest.json", "release-sentinel.json"):
        key = f"releases/{release}/{name}"
        path = projection / "r2_objects" / key
        data = path.read_bytes()
        yield key, path, {"sha256": digest(data), "byte_size": len(data), "content_type": "application/json", "content_encoding": "identity"}


def deployment_readback(api, config, target, release):
    script = config["name"]
    deployment = api.call("GET", f"/workers/scripts/{script}/deployments")["result"]["deployments"][0]
    versions = deployment["versions"]
    require(len(versions) == 1 and versions[0]["percentage"] == 100, "refusing weighted/mixed deployment")
    version = api.call("GET", f"/workers/scripts/{script}/versions/{versions[0]['version_id']}")["result"]
    bindings = {b["name"]: b for b in version["resources"]["bindings"]}
    require(bindings["DB"]["id"] == db_binding(config)["database_id"], "live legacy binding drift")
    require(bindings["PUBLIC_OBJECTS"]["bucket_name"] == config["r2_buckets"][0]["bucket_name"], "live bucket drift")
    require(bindings["COMPACT_CANDIDATE"]["id"] == target, "live candidate binding drift")
    for name, value in (("PUBLIC_RELEASE_ID", config["vars"]["PUBLIC_RELEASE_ID"]), ("PUBLIC_SERVING_MODE", "dual"), ("COMPACT_RELEASE_ID", release)):
        require(bindings[name]["text"] == value, f"live {name} mismatch")
    return {"deployment_id": deployment["id"], "version_id": versions[0]["version_id"], "verified_at": stamp()}


def legacy_deployment_readback(api, config):
    script = config["name"]
    deployment = api.call("GET", f"/workers/scripts/{script}/deployments")["result"]["deployments"][0]
    versions = deployment["versions"]
    require(len(versions) == 1 and versions[0]["percentage"] == 100, "baseline is not one serving version")
    version = api.call("GET", f"/workers/scripts/{script}/versions/{versions[0]['version_id']}")["result"]
    bindings = {b["name"]: b for b in version["resources"]["bindings"]}
    require(bindings["DB"]["id"] == db_binding(config)["database_id"], "baseline DB is stale")
    require(bindings["PUBLIC_OBJECTS"]["bucket_name"] == config["r2_buckets"][0]["bucket_name"], "baseline bucket is stale")
    require(bindings["PUBLIC_RELEASE_ID"]["text"] == config["vars"]["PUBLIC_RELEASE_ID"], "baseline release is stale")
    require(bindings.get("PUBLIC_SERVING_MODE", {"text": "legacy"})["text"] == "legacy", "baseline is not legacy")
    return {"deployment_id": deployment["id"], "version_id": versions[0]["version_id"], "verified_at": stamp()}


def dual_deployment_readback(api, config, target, release=None):
    """Live dual deployment identity. `release=None` follows the D1 pointer."""
    script = config["name"]
    deployment = api.call("GET", f"/workers/scripts/{script}/deployments")["result"]["deployments"][0]
    versions = deployment["versions"]
    require(len(versions) == 1 and versions[0]["percentage"] == 100, "refusing weighted/mixed deployment")
    version = api.call("GET", f"/workers/scripts/{script}/versions/{versions[0]['version_id']}")["result"]
    bindings = {b["name"]: b for b in version["resources"]["bindings"]}
    require(bindings["DB"]["id"] == db_binding(config)["database_id"], "live legacy binding drift")
    require(bindings["PUBLIC_OBJECTS"]["bucket_name"] == config["r2_buckets"][0]["bucket_name"], "live bucket drift")
    require(bindings["COMPACT_CANDIDATE"]["id"] == target, "live candidate binding drift")
    require(bindings["PUBLIC_SERVING_MODE"]["text"] == "dual", "live serving mode is not dual")
    # A frozen baseline can go stale when legacy advances. Deploying it would push an
    # old PUBLIC_RELEASE_ID and darken the legacy public site (review-1 P1-1).
    for name in ("PUBLIC_RELEASE_ID", "PUBLIC_BASE_URL", "SITE_TITLE"):
        expected = config["vars"].get(name)
        if expected is not None:
            require(bindings.get(name, {}).get("text") == expected,
                    f"live {name} differs from the frozen baseline; refresh the baseline before deploying")
    configured = bindings["COMPACT_RELEASE_ID"]["text"]
    require(re.fullmatch(r"foipop-compact-[a-f0-9]{24}", configured), "live candidate release drift")
    if release is not None:
        require(configured == release, "live candidate release mismatch")
    return {"deployment_id": deployment["id"], "version_id": versions[0]["version_id"],
            "configured_release_id": configured, "verified_at": stamp()}


def insert_exact_control(api, journal, table, row, key):
    existing = query_rows(api, f'SELECT * FROM "{table}" WHERE "{key}"=?', [row[key]])
    if existing:
        require(existing == [row], "control identity collision")
    else:
        journal.write(api, insert_sql(table, row), label=table)


def update_exact_control(api, journal, sql, *, label, verify_sql, verify_params, expected):
    """Idempotent single-row UPDATE. Never REPLACE/IGNORE/DELETE; postcondition is read back."""
    if query_rows(api, verify_sql, verify_params) == [expected]:
        return
    journal.write(api, sql, label=label)
    require(query_rows(api, verify_sql, verify_params) == [expected], f"{label} postcondition absent after write")


def parse_drops(values):
    drops = {}
    for value in values:
        record_id, separator, reason = value.partition("=")
        require(separator and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", record_id) and reason.strip(), "each --drop-record must be RECORD_ID=REASON")
        require(record_id not in drops, "duplicate --drop-record")
        drops[record_id] = reason.strip()
    return drops


def schema_objects(rows):
    """(name, type, normalised SQL) for every schema object, so schema-check rejects a
    same-named object with different SQL text (review-1 P2-7)."""
    objects = set()
    for row in rows:
        if isinstance(row, dict):
            name, kind, sql = row["name"], row["type"], row.get("sql")
        else:
            name, kind, sql = row[0], row[1], row[2]
        objects.add((name, kind, " ".join((sql or "").split())))
    return objects


def enforce_superset(prior_ids, successor_ids, drops):
    """Default never removes a previewed record; an explicit reasoned drop is the only exception."""
    prior, successor = set(prior_ids), set(successor_ids)
    missing = sorted(prior - successor)
    unresolved = [record_id for record_id in missing if record_id not in drops]
    require(not unresolved, "successor omits active records without an explicit reason: " + ", ".join(unresolved))
    require(not (set(drops) - prior), "--drop-record names a record that is not in the current active release")
    return {"prior_count": len(prior), "successor_count": len(successor),
            "dropped": {record_id: drops[record_id] for record_id in missing}}


def projection_members(projection):
    """Every member of a sealed projection (a layout release lists them all in records.jsonl)."""
    layout = (projection / "d1_jsonl/release_layouts.jsonl").exists()
    members = []
    with (projection / "d1_jsonl" / ("records.jsonl" if layout else "release_records.jsonl")).open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                members.append(json.loads(line)["record_id"])
    return members


def is_layout(projection):
    return (projection / "d1_jsonl/release_layouts.jsonl").exists()


def sealed_members(projection):
    rows = []
    with (projection / "d1_jsonl/records.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                row = json.loads(line)
                rows.append({"record_id": row["record_id"], "artifact_version": row["artifact_version"]})
    return rows


def sealed_counts(projection):
    manifest = json.loads((projection / "release-manifest.json").read_text())
    return {item["table"]: item["row_count"] for item in manifest["d1_jsonl"]}


def verify_release_rows(api, projection, batches, release, journal):
    """Legacy releases compare every sealed row; layout releases their own rows plus the
    inherited membership/content they resolve to (compact_import.verify_layout_rows)."""
    if is_layout(projection):
        return verify_layout_rows(api, batches, release, journal, members=sealed_members(projection), counts=sealed_counts(projection))
    return verify_rows(api, batches, release, journal)


def release_plan(projection, *, successor):
    return load_layout_plan(projection, delta=successor) if is_layout(projection) else load_rows(projection / "d1_jsonl")


def missing_schema_objects(reference_sql, rows):
    """Schema objects the reference defines that the candidate lacks, with their SQL.
    Present objects must match exactly; only additive layout objects may be missing."""
    import sqlite3
    with sqlite3.connect(":memory:") as reference:
        reference.executescript(reference_sql)
        expected = {row[0]: (row[1], row[2]) for row in reference.execute(
            "SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END, rowid")}
    actual = {name: (kind, sql) for name, kind, sql in schema_objects(rows)}
    differ = sorted(name for name, (kind, sql) in expected.items()
                    if name in actual and actual[name] != (kind, " ".join((sql or "").split())))
    require(not differ, "candidate schema object differs from the sealed schema: " + ", ".join(differ))
    return [(name, sql) for name, (kind, sql) in expected.items() if name not in actual]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=ALL_PHASES)
    parser.add_argument("--projection", type=Path, required=True)
    parser.add_argument("--baseline-config", type=Path, required=True, help="frozen, flattened actual legacy deployment JSON")
    parser.add_argument("--state", type=Path, required=True, help="external durable run directory; never /tmp or inside git")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--rows-written-budget", type=int, default=DEFAULT_BUDGET)
    parser.add_argument("--legacy-smoke-id", help="known record OUTSIDE this compact release")
    parser.add_argument("--smoke-budget", type=int, default=compact_smoke.DEFAULT_BUDGET, help="smoke request cap; "
                        "plan and smoke stop if the changed records need more (never sampled away)")
    parser.add_argument("--smoke-concurrency", type=int, default=compact_smoke.DEFAULT_CONCURRENCY,
                        help=f"concurrent smoke requests, 1..{compact_smoke.MAX_CONCURRENCY}")
    parser.add_argument("--smoke-sample", type=int, default=compact_smoke.DEFAULT_SAMPLE, help="unchanged inherited members to smoke")
    parser.add_argument("--max-records", type=int, default=25, help="sealed bound (no truncation): the whole population of a legacy "
                        "or first release; the new/changed records of a layout successor, whose other members are inherited")
    parser.add_argument("--max-population", type=int, default=10_000, help="layout successor only: whole-population bound")
    parser.add_argument("--recovered-response", type=Path, help="reconcile only: original API response envelope, never an estimated write count")
    parser.add_argument("--successor", action="store_true", help="publish beside the active candidate instead of creating a first candidate")
    parser.add_argument("--candidate-id", help="existing active candidate D1 id (successor)")
    parser.add_argument("--candidate-name", help="existing candidate database name (successor; derived from the prior projection when omitted)")
    parser.add_argument("--prior-projection", type=Path, help="sealed active projection this successor extends (required with --successor)")
    parser.add_argument("--expect-active-release", help="successor guard (required): the sealed prior projection's release id")
    parser.add_argument("--drop-record", action="append", default=[], metavar="RECORD_ID=REASON", help="successor only: explicitly retire a previewed record; default never")
    parser.add_argument("--r2-concurrency", type=int, default=R2_CONCURRENCY,
                        help=f"objects in flight for upload/verify/activate/rollback R2 work, 1..{R2_MAX_CONCURRENCY}")
    parser.add_argument("--rebind-source-from", metavar="SOURCE_SHA256", help="adopt a publisher-script change in an unfinished "
                        "run: the run's recorded identity.source_sha256 (never an activated run, never changed Worker code)")
    args = parser.parse_args(argv)
    require(1 <= args.r2_concurrency <= R2_MAX_CONCURRENCY, f"--r2-concurrency must be 1..{R2_MAX_CONCURRENCY}")
    if args.successor:
        require(args.phase not in ("create", "schema"), "successor reuses the active candidate; use schema-check")
        require(args.candidate_id and re.fullmatch(UUID, args.candidate_id), "--successor requires --candidate-id")
        require(args.prior_projection, "--successor requires --prior-projection")
        require(not args.candidate_name or re.fullmatch(r"[a-z0-9-]+", args.candidate_name), "invalid --candidate-name")
        require(not args.expect_active_release or re.fullmatch(r"foipop-compact-[a-f0-9]{24}", args.expect_active_release), "invalid --expect-active-release")
    else:
        require(args.phase not in ("schema-check", "rollback"), "schema-check/rollback require --successor")
        require(not (args.candidate_id or args.prior_projection or args.drop_record), "--candidate-id/--prior-projection/--drop-record require --successor")
    drops = parse_drops(args.drop_record)
    projection, state = args.projection.expanduser().resolve(), args.state.expanduser().resolve()
    require(state.is_relative_to(runtime_paths.artifacts_root()), "state must be under the artifacts root (FOIPOP_ARTIFACTS_ROOT)")
    verification = verify_projection(projection)
    manifest = json.loads((projection / "release-manifest.json").read_text())
    release = manifest["release_id"]
    config = baseline(args.baseline_config, successor=args.successor)
    require(re.fullmatch(r"foipop-compact-[a-f0-9]{24}", release), "invalid compact release identity")
    require(release != config["vars"]["PUBLIC_RELEASE_ID"], "candidate cannot share the legacy release namespace")
    layout = is_layout(projection)
    if layout and args.successor:
        changed = json.loads((projection / "delta/manifest.json").read_text())["changed_record_ids"]
        require(0 < len(manifest["records"]) <= args.max_population, "sealed population exceeds --max-population; never truncate")
        require(len(changed) <= args.max_records, "new/changed records exceed --max-records; never truncate")
    else:
        require(0 < len(manifest["records"]) <= args.max_records, "sealed population exceeds --max-records; never truncate")
    require(manifest["site_base_url"] == config["vars"]["PUBLIC_BASE_URL"].rstrip("/"), "projection and serving origin differ")
    prior_projection = prior_verification = prior_release = None
    if args.successor:
        prior_projection = args.prior_projection.expanduser().resolve()
        prior_verification = verify_projection(prior_projection, sealed_prior=True)
        prior_release = prior_verification["release_id"]
        require(re.fullmatch(r"foipop-compact-[a-f0-9]{24}", prior_release) and prior_release != release, "successor must extend a different sealed release")
        require(args.expect_active_release, "--successor requires --expect-active-release")
        require(args.expect_active_release == prior_release, "--expect-active-release must equal the sealed prior projection release")
        verify_delta(projection, prior_projection)
        if layout:
            # Membership is inherited from exactly the release this successor replaces
            # (a root names it too, for the superset check).
            require(manifest["layout"]["membership_base_release_id"] == prior_release,
                    "layout successor must be built with the active release as its --previous-compact-projection")
    elif layout:
        require(not manifest["layout"]["base_lineage"], "a first candidate needs a membership root, not a delta")
    batches = release_plan(projection, successor=args.successor)
    name = args.candidate_name or ("foipop-compact-candidate-" + (prior_release or release).removeprefix("foipop-compact-"))
    objects = list(object_plan(projection, manifest))
    phases = SUCCESSOR_PHASES if args.successor else FIRST_RUN_PHASES
    plan = {"phase": args.phase, "execute": args.execute, "mode": "successor" if args.successor else "first-run",
            "candidate_name": name, "release_id": release, "legacy_DB": "unchanged", "PUBLIC_OBJECTS": "unchanged",
            "new_binding": "COMPACT_CANDIDATE", "sql_statements": len(batches),
            "max_statement_bytes": max((len(b["sql"].encode()) for b in batches), default=0),
            "object_count": len(objects), "object_prefix": f"releases/{release}/", "r2_concurrency": args.r2_concurrency,
            "rows_written_stop_budget": args.rows_written_budget, "phases": phases,
            "layout": "foipop.compact-layout/v1" if layout else "legacy-release-records",
            "rows_by_table": {table: sum(b["table"] == table for b in batches) for table in dict.fromkeys(b["table"] for b in batches)}}
    if args.phase in ("plan", "smoke"):
        # Sized before anything is written, so a release smoke cannot cover stops at plan.
        smoke_plan = compact_smoke.plan_smoke(projection, prior_projection, release=release, legacy_smoke_id=args.legacy_smoke_id,
                                              budget=args.smoke_budget, sample=args.smoke_sample)
        plan["smoke"] = {k: smoke_plan[k] for k in ("requests", "budget", "changed_by_reason", "unchanged")}
    if args.successor:
        plan.update({"candidate_id": args.candidate_id, "successor_of": prior_release,
                     "expect_active_release": args.expect_active_release, "drop_records": drops})
    print(json.dumps(plan, indent=2))
    if not args.execute:
        # Crucially before reading credentials, creating API clients, or subprocesses. A remote
        # phase that did nothing must not look like success to a phase loop.
        if args.phase == "plan":
            return 0
        print(f"DRY RUN: {args.phase} made no remote calls; add --execute to run it", file=sys.stderr)
        return DRY_RUN_EXIT
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with ExitStack() as stack:
        lock(stack, state / ".lock")
        sources = source_map()
        source_hash = digest(canonical(sources).encode())
        if args.successor:
            identity = {"manifest_sha256": verification["manifest_sha256"], "baseline_sha256": digest(args.baseline_config.read_bytes()),
                        "prior_manifest_sha256": prior_verification["manifest_sha256"], "candidate_id": args.candidate_id, "source_sha256": source_hash}
        else:
            identity = {"manifest_sha256": verification["manifest_sha256"], "baseline_sha256": digest(args.baseline_config.read_bytes()), "candidate_name": name, "source_sha256": source_hash}
        path = state / "run.json"
        run = json.loads(path.read_text()) if path.exists() else {"identity": identity}
        if args.successor and args.phase == "rollback":
            # Rollback must survive a later renderer/CSS source edit (review-1 P1-3).
            # Bind it to the sealed release inputs and activation receipt, not the tree.
            require({k: v for k, v in run["identity"].items() if k != "source_sha256"} ==
                    {k: v for k, v in identity.items() if k != "source_sha256"},
                    "state belongs to a different sealed input or baseline")
        else:
            if args.rebind_source_from and rebind_identity(run["identity"], identity, args.rebind_source_from, what="run state"):
                require(not run.get("activated"), "an activated run is never rebound to new source")
                recorded = run.get("source_files")
                if recorded:
                    changed = {k for k in set(recorded) | set(sources) if recorded.get(k) != sources.get(k)}
                    require(all(k.startswith("scripts/") for k in changed), "deployed Worker code changed; only publisher scripts may be rebound")
                run.setdefault("source_rebinds", []).append({"from": run["identity"]["source_sha256"], "to": source_hash,
                                                              "phase": args.phase, "at": stamp()})
                run["identity"] = identity
            require(run["identity"] == identity, "state belongs to a different sealed input or baseline"
                    + ("" if args.rebind_source_from else "; a publisher-script change in an unfinished run needs --rebind-source-from <recorded source_sha256>"))
        if args.phase != "rollback":
            run["source_files"] = sources
        if args.successor:
            run.setdefault("candidate_id", args.candidate_id)
            require(run["candidate_id"] == args.candidate_id, "successor candidate custody mismatch")
            run["successor"] = True
            run["prior_release_id"] = prior_release
            run["drop_records"] = drops
        durable_json(path, run)
        if args.phase == "plan":
            # Each chunk is exactly one bounded statement; no default ten-row INSERT.
            directory = state / "sql"
            directory.mkdir(exist_ok=True)
            for index, batch in enumerate(batches):
                (directory / f"{index:06d}.sql").write_text(batch["sql"] + "\n")
            durable_json(directory / "manifest.json", [{k: b[k] for k in ("table", "sha256")} for b in batches])
            if args.successor:
                durable_json(state / "successor-plan.json", {"release_id": release, "prior_release_id": prior_release,
                    "prior_manifest_sha256": prior_verification["manifest_sha256"], "candidate_id": args.candidate_id,
                    "drop_records": drops, "phases": list(phases), "at": stamp()})
            return 0
        account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
        api = API(account, run.get("candidate_id"))
        require(config.get("account_id", account) == account, "baseline account mismatch")
        require(run.get("account", account) == account, "account changed")
        run["account"] = account
        if args.phase == "create":
            if run.get("create_pending") and (state / "create-response.json").exists():
                receipt = json.loads((state / "create-response.json").read_text())
                require(receipt.get("success") is True, "candidate create response was not successful")
                run["candidate_id"] = receipt["result"]["uuid"]
                run["create_pending"] = False
                durable_json(path, run)
            if "candidate_id" not in run:
                # Write intent first; an ambiguous create is reconciled manually by
                # its exact unique name, never retried into duplicate paid stores.
                require(not run.get("create_pending"), "ambiguous create: recover exact candidate identity before retry")
                require(not api.call("GET", f"/d1/database?name={name}")["result"], "candidate name already exists without this run's custody receipt")
                run["create_pending"] = True; durable_json(path, run)
                receipt = api.call("POST", "/d1/database", {"name": name})
                durable_json(state / "create-response.json", receipt)
                run["candidate_id"] = receipt["result"]["uuid"]
                run["create_pending"] = False
                durable_json(path, run)
            require(run["candidate_id"] != db_binding(config)["database_id"], "candidate is legacy DB")
            return 0
        target = run.get("candidate_id")
        require(target and re.fullmatch(UUID, target) and target != db_binding(config)["database_id"], "create separate candidate first")
        info = api.call("GET", f"/d1/database/{target}")["result"]
        if args.successor:
            require(re.fullmatch(r"foipop-compact-candidate-[a-z0-9-]+", info.get("name", "")), "candidate ID/name custody mismatch")
            name = info["name"]
            run["candidate_name"] = name
        else:
            require(info["name"] == name, "candidate ID/name custody mismatch")
        # Global target lock/journal prevents a new --state directory resetting cost.
        journal_root = runtime_paths.compact_publish_journal_root() / account / target
        lock(stack, journal_root / ".lock")
        # Each successor release gets its own journal identity/budget beside the target lock;
        # rollback gets a separate reserved journal so import cost cannot exhaust it (P2-1).
        if args.successor:
            rollback = args.phase == "rollback"
            journal_identity = {**(identity if not rollback else {k: v for k, v in identity.items() if k != "source_sha256"}),
                                "account": account, "candidate_id": target}
            journal_dir = journal_root / (release + "-rollback" if rollback else release)
        else:
            journal_identity, journal_dir = {**identity, "account": account, "candidate_id": target}, journal_root
        progress = journal_dir / "progress.json"
        if args.rebind_source_from and progress.exists():
            # The release journal carries the same source binding; rebind it under the
            # target lock with its rows_written meter and receipts untouched.
            saved = json.loads(progress.read_text())
            if rebind_identity(saved["identity"], journal_identity, args.rebind_source_from, what="journal"):
                saved.setdefault("source_rebinds", []).append({"from": saved["identity"]["source_sha256"],
                                                               "to": source_hash, "at": stamp()})
                saved["identity"] = journal_identity
                durable_json(progress, saved)
        journal = Journal(journal_dir, journal_identity, args.rows_written_budget)
        if args.phase == "reconcile":
            pending = journal.state["pending"]
            require(pending, "no ambiguous batch to reconcile")
            batch = next((b for b in batches if b["sha256"] == pending["request_sha256"]), None)
            require(batch is not None, "control/schema ambiguity needs owner inspection; do not resend")
            from compact_import import compare_row
            exact = compare_row(api, batch)
            durable_json(state / "ambiguous-reconciliation.json", {"candidate_id": target, "request_sha256": pending["request_sha256"], "exact_row_present": exact, "at": stamp()})
            require(exact, "row missing: outcome still unresolved; do not resend")
            if args.recovered_response:
                receipt = json.loads(args.recovered_response.read_text())
                require(receipt["candidate_id"] == target and receipt["request_sha256"] == pending["request_sha256"], "recovered receipt target/query mismatch")
                durable_json(journal_root / pending["response_file"], receipt["response"])
                journal.recover()
            else:
                print("Exact row exists; actual rows_written remains unknown. Import stays paused until the original API receipt is recovered.")
            return 0
        journal.recover()
        if args.phase == "schema-check":
            tables = query_rows(api, "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%'")
            require(tables, "successor candidate has no schema; initialize the first release first")
            schema_sql = (projection / "schema.sql").read_text()
            marker = query_rows(api, "SELECT schema_value FROM site_schema_info WHERE schema_key='public_d1_schema_version'")
            require(marker == [{"schema_value": "foipop.compact-store/v2"}], "refusing legacy/non-v2 candidate schema")
            missing = missing_schema_objects(schema_sql, query_rows(api, "SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL"))
            if missing:
                require({name for name, _ in missing} <= set(LAYOUT_SCHEMA_OBJECTS),
                        "candidate schema is incomplete; no key blocks coexistence, so re-init the candidate")
                raise ValueError("candidate lacks the additive layout tables (" + ", ".join(name for name, _ in missing) +
                                 "); run the schema-extend phase, then schema-check again")
            pointer = query_rows(api, "SELECT * FROM public_release_state WHERE state_key=1")
            require(len(pointer) == 1, "successor requires an existing active pointer; initialize the first release first")
            if args.expect_active_release:
                require(pointer[0]["active_release_id"] == args.expect_active_release, "active pointer changed since the plan")
            # Sealed local superset check; the D1 check at activation is authoritative.
            run["supersession"] = enforce_superset(projection_members(prior_projection), projection_members(projection), drops)
            run["schema"] = True
        elif args.phase == "schema-extend":
            # Additive only: CREATE the missing layout tables/triggers, one journaled
            # statement each. Existing objects must already match; no ALTER, DROP or row write.
            marker = query_rows(api, "SELECT schema_value FROM site_schema_info WHERE schema_key='public_d1_schema_version'")
            require(marker == [{"schema_value": "foipop.compact-store/v2"}], "refusing legacy/non-v2 candidate schema")
            require(len(query_rows(api, "SELECT * FROM public_release_state WHERE state_key=1")) == 1, "schema-extend applies to a live candidate with an active pointer")
            schema_sql = (projection / "schema.sql").read_text()
            missing = missing_schema_objects(schema_sql, query_rows(api, "SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL"))
            require({name for name, _ in missing} <= set(LAYOUT_SCHEMA_OBJECTS), "only the additive layout objects may be created on a live candidate")
            for name, sql in missing:
                require(sql.lstrip().upper().startswith(("CREATE TABLE ", "CREATE TRIGGER ", "CREATE INDEX ")), "schema-extend only creates tables, triggers and indexes")
                journal.write(api, sql + ";", label="schema-extend-" + name)
            require(not missing_schema_objects(schema_sql, query_rows(api, "SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL")),
                    "schema-extend postcondition failed")
            run["schema_extended"] = {"created": [name for name, _ in missing], "at": stamp()}
        elif args.phase == "schema":
            tables = query_rows(api, "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_cf_%'")
            schema_sql = (projection / "schema.sql").read_text()
            if not tables:
                journal.write(api, schema_sql, label="schema-new-candidate-only")
            else:
                require(any(b["label"] == "schema-new-candidate-only" and b["request_sha256"] == digest(schema_sql.encode()) for b in journal.state["batches"]), "nonempty candidate has no successful exact-schema write receipt")
            marker = query_rows(api, "SELECT schema_value FROM site_schema_info WHERE schema_key='public_d1_schema_version'")
            require(marker == [{"schema_value": "foipop.compact-store/v2"}], "refusing legacy/non-v2 candidate schema")
            import sqlite3
            with sqlite3.connect(":memory:") as reference:
                reference.executescript(schema_sql)
                expected = schema_objects(reference.execute("SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL"))
            actual = schema_objects(query_rows(api, "SELECT name,type,sql FROM sqlite_master WHERE sql IS NOT NULL"))
            require(expected <= actual, "candidate schema is incomplete")
            run["schema"] = True
        elif args.phase == "upload":
            require(run.get("schema"), "apply candidate schema first")
            r2 = R2(account, config["r2_buckets"][0]["bucket_name"])
            # Durable receipt per object; on resume verify again, never trust log alone.
            upload_objects(r2, objects, workers=args.r2_concurrency, record=lambda key, descriptor, result: durable_json(
                state / "objects" / (digest(key.encode()) + ".json"), {"key": key, "sha256": descriptor["sha256"], "result": result}))
            run["uploaded"] = True
        elif args.phase == "import":
            require(run.get("uploaded"), "upload and checksum-readback objects first")
            run["import"] = import_rows(api, batches, journal)
        elif args.phase == "verify":
            require(run.get("import"), "import first")
            result = verify_release_rows(api, projection, batches, release, journal)
            r2 = R2(account, config["r2_buckets"][0]["bucket_name"])
            verify_objects(r2, objects, workers=args.r2_concurrency, message="missing R2 candidate object")
            run["verified"] = {**result, "at": stamp()}
        elif args.phase == "lease":
            require(run.get("verified"), "verify first")
            if args.successor:
                # Lease recovery: our own lapsed lease (no completed activation, pointer
                # unmoved) is replaced by a fresh one; the old one is kept in lease_history.
                if replace_lapsed_own_lease(api, run, release=release, expect_active_release=args.expect_active_release):
                    durable_json(path, run)  # intent before any D1 write
                # Free the one active lease slot: the prior release we supersede is ours,
                # but any other live lease belongs to another publisher (review-1 P1-2a).
                now = stamp()
                superseded_own = {lease["lease_id"] for lease in run.get("lease_history", [])}
                for row in query_rows(api, "SELECT * FROM public_release_leases WHERE status='active'"):
                    if row["lease_id"] == run.get("lease", {}).get("lease_id"):
                        continue  # our current lease from an interrupted attempt
                    if row["lease_id"] in superseded_own:
                        run.setdefault("released_leases", []).append(retire_own_lease(api, journal, row, now=now))
                        continue
                    # Anything else, even for this release id, is another publisher's lease.
                    run.setdefault("released_leases", []).append(release_superseded_lease(api, journal, row, superseded=prior_release, now=now))
                durable_json(path, run)
            else:
                require(not query_rows(api, "SELECT * FROM public_release_state"), "this runbook initializes a NEW candidate only")
            if "lease" not in run:
                run["lease"] = new_lease(release)
                durable_json(path, run)
            insert_exact_control(api, journal, "public_release_leases", run["lease"], "lease_id")
        elif args.phase == "deploy":
            require(run.get("lease") and run["lease"]["expires_at"] > stamp(), "acquire a live candidate deployment lease first")
            if run.get("deployment") and not args.successor:
                require(deployment_readback(api, config, target, release)["deployment_id"] == run["deployment"]["deployment_id"], "deployed version changed")
                return 0
            if args.successor and run.get("deployment"):
                readback = dual_deployment_readback(api, config, target)
                require(readback["deployment_id"] == run["deployment"]["deployment_id"], "deployed version changed")
                recorded = run.get("pointer_aware") or {}
                if not recorded or (recorded.get("layout_aware") is not True and recorded.get("source_sha256") == source_hash):
                    # A run that deployed before this gate existed still records its live
                    # pointer-aware version on resume, so activation is not blocked forever.
                    # A marker from this same source predates the layout_aware field only.
                    marker = pointer_aware_marker(config, readback, source_hash)
                    run["pointer_aware"] = marker
                    durable_json(journal_root / "pointer-aware.json", marker)
                return 0
            require(not run.get("deploy_pending"), "ambiguous Worker deploy: inspect deploy.log and live version before resending")
            run["prior_worker"] = dual_deployment_readback(api, config, target) if args.successor else legacy_deployment_readback(api, config)
            deploy_config = candidate_config(config, target, name, release, successor=args.successor)
            deploy_path = state / "wrangler.candidate.json"
            durable_json(deploy_path, deploy_config)
            # Preserve the complete baseline config; its original bytes' digest
            # is in identity. Restore prior_worker.version_id for code rollback.
            durable_json(state / "wrangler.rollback.json", config)
            run["deploy_pending"] = True; durable_json(path, run)
            with (state / "deploy.log").open("a") as log:
                subprocess.run([str(WORKER / "node_modules/.bin/wrangler"), "deploy", "--config", str(deploy_path)],
                               cwd=WORKER, check=True, stdout=log, stderr=subprocess.STDOUT)
            run["deployment"] = dual_deployment_readback(api, config, target, release) if args.successor else deployment_readback(api, config, target, release)
            run["deploy_pending"] = False
            if args.successor:
                # A successor deploy writes pointer-following code; record the live
                # version identity that activate requires before moving the pointer (P0-1).
                marker = pointer_aware_marker(config, run["deployment"], source_hash)
                run["pointer_aware"] = marker
                durable_json(journal_root / "pointer-aware.json", marker)
        elif args.phase == "activate":
            require(run.get("lease"), "acquire a lease first")
            require(run["lease"]["expires_at"] > stamp(), "lease expired; rerun the lease phase (it replaces our own lapsed lease while the pointer is unmoved)")
            if args.successor:
                # The Worker must follow the D1 pointer (a successor deploy of this
                # branch's code) or the switch darkens the whole preview (review-1 P0-1).
                readback = dual_deployment_readback(api, config, target)
                if run.get("deployment"):
                    require(readback["deployment_id"] == run["deployment"]["deployment_id"], "deployment changed")
                require_pointer_aware(config, journal_root, run, readback, layout=layout)
                pointer = query_rows(api, "SELECT * FROM public_release_state WHERE state_key=1")
                require(len(pointer) == 1, "successor activation requires the existing active pointer")
                active_release = pointer[0]["active_release_id"]
                if active_release == release:
                    # Resume after a completed activation: the pointer must still match our receipt.
                    require(run.get("activation") and pointer[0] == run["activation"]["pointer"], "active pointer changed after activation")
                    run["activated"] = True
                    durable_json(path, run)
                    return 0
                require(active_release == args.expect_active_release, "active pointer changed; re-plan")
                # Slow, read-only proof first: D1 rows, then every R2 object (bounded pool).
                verify_release_rows(api, projection, batches, release, journal)
                r2 = R2(account, config["r2_buckets"][0]["bucket_name"])
                verify_objects(r2, objects, workers=args.r2_concurrency, message="missing/corrupt R2 object at activation")
                # D1 membership is authoritative for the superset guard.
                run["supersession"] = enforce_superset(
                    [row["record_id"] for row in effective_members(api, active_release)[1]],
                    [row["record_id"] for row in effective_members(api, release)[1]], drops)
                # Lease re-read AFTER the slow work and BEFORE the first D1 write: a verify
                # that outlived the lease stops here with nothing written, never half-activated.
                require_live_lease(api, run["lease"]["lease_id"])
                prior_receipt = query_rows(api, "SELECT receipt_sha256 FROM public_release_receipts WHERE receipt_id=?", [pointer[0]["activation_receipt_id"]])
                require(len(prior_receipt) == 1, "prior activation receipt missing; rollback chain cannot be recorded")
                if "activation" in run:
                    # Resume of an interrupted activation: its rows are reused exactly, so it
                    # must still chain onto the pointer that is live now.
                    require(run["activation"]["pointer"]["prior_release_id"] == active_release and
                            run["activation"]["receipt"]["prior_receipt_sha256"] == prior_receipt[0]["receipt_sha256"],
                            "recorded activation chains onto a different pointer; re-plan")
                    require(run["activation"]["pointer"]["worker_deployment_id"] == readback["deployment_id"],
                            "recorded activation names a different Worker deployment")
                else:
                    now = stamp()
                    evidence = {"verification_status": "verified", "worker_deployment_id": readback["deployment_id"],
                        "manifest_sha256": verification["manifest_sha256"], "sealed_payload_sha256": verification["sealed_payload_sha256"],
                        "verified_at": now, **{k: release for k in ("release_id", "worker_release_id", "d1_release_id", "r2_release_id")}}
                    evidence_hash = digest(canonical(evidence).encode())
                    verification_hash = digest(canonical(verification).encode())
                    receipt = {"receipt_id": "receipt-" + secrets.token_hex(16), "release_id": release, "prior_release_id": active_release,
                        "worker_deployment_id": readback["deployment_id"], "sealed_payload_sha256": verification["sealed_payload_sha256"],
                        "action": "activate", "created_at": now, "deployment_evidence_sha256": evidence_hash,
                        "verification_sha256": verification_hash, "prior_receipt_sha256": prior_receipt[0]["receipt_sha256"]}
                    run["activation"] = {"evidence": {"verification_id": "verification-" + secrets.token_hex(16), "release_id": release,
                        "worker_deployment_id": readback["deployment_id"], "deployment_evidence_sha256": evidence_hash,
                        "verification_sha256": verification_hash, "verified_at": now, "evidence_json": canonical(evidence)},
                        "receipt": {**receipt, "receipt_sha256": digest(canonical(receipt).encode()), "raw_json": canonical(receipt)},
                        "pointer": {"state_key": 1, "active_release_id": release, "prior_release_id": active_release,
                            "worker_deployment_id": readback["deployment_id"], "activation_receipt_id": receipt["receipt_id"], "activated_at": now}}
                    durable_json(path, run)
                activation = run["activation"]
                insert_exact_control(api, journal, "public_release_verifications", activation["evidence"], "verification_id")
                insert_exact_control(api, journal, "public_release_receipts", activation["receipt"], "receipt_id")
                status = query_rows(api, "SELECT status FROM public_releases WHERE release_id=?", [release])[0]["status"]
                require(status in ("sealed", "verified", "active"), "unexpected successor release status")
                if status != "active":
                    update_exact_control(api, journal, "UPDATE public_releases SET status='active' WHERE release_id=" + literal(release) + " AND status IN ('sealed','verified');",
                        label="successor-status", verify_sql="SELECT status FROM public_releases WHERE release_id=?", verify_params=[release], expected={"status": "active"})
                # Pointer LAST. The prior immutable release keeps status='active', so rollback is a pointer switch back.
                # Re-read our own D1 lease and CAS on the exact pointer read above so a
                # concurrent publisher or an expiring lease cannot be overwritten (P1-2c,d).
                require_live_lease(api, run["lease"]["lease_id"])
                update_exact_control(api, journal,
                    "UPDATE public_release_state SET active_release_id=" + literal(release) + ", prior_release_id=" + literal(active_release) +
                    ", worker_deployment_id=" + literal(activation["pointer"]["worker_deployment_id"]) +
                    ", activation_receipt_id=" + literal(activation["pointer"]["activation_receipt_id"]) +
                    ", activated_at=" + literal(activation["pointer"]["activated_at"]) +
                    " WHERE state_key=1 AND active_release_id=" + literal(pointer[0]["active_release_id"]) +
                    " AND activation_receipt_id=" + literal(pointer[0]["activation_receipt_id"]) + ";",
                    label="successor-pointer", verify_sql="SELECT * FROM public_release_state WHERE state_key=1", verify_params=[], expected=activation["pointer"])
                run["activated"] = True
            else:
                require(run.get("deployment"), "deploy and lease first")
                readback = deployment_readback(api, config, target, release)
                require(readback["deployment_id"] == run["deployment"]["deployment_id"], "deployment changed")
                verify_release_rows(api, projection, batches, release, journal)
                r2 = R2(account, config["r2_buckets"][0]["bucket_name"])
                verify_objects(r2, objects, workers=args.r2_concurrency, message="missing/corrupt R2 object at activation")
                require_live_lease(api, run["lease"]["lease_id"])  # after slow reads, before any write
                if "activation" not in run:
                    now = stamp()
                    evidence = {"verification_status": "verified", "worker_deployment_id": readback["deployment_id"],
                        "manifest_sha256": verification["manifest_sha256"], "sealed_payload_sha256": verification["sealed_payload_sha256"],
                        "verified_at": now, **{k: release for k in ("release_id", "worker_release_id", "d1_release_id", "r2_release_id")}}
                    evidence_hash = digest(canonical(evidence).encode())
                    verification_hash = digest(canonical(verification).encode())
                    receipt = {"receipt_id": "receipt-" + secrets.token_hex(16), "release_id": release, "prior_release_id": None,
                        "worker_deployment_id": readback["deployment_id"], "sealed_payload_sha256": verification["sealed_payload_sha256"],
                        "action": "activate", "created_at": now, "deployment_evidence_sha256": evidence_hash,
                        "verification_sha256": verification_hash, "prior_receipt_sha256": None}
                    run["activation"] = {"evidence": {"verification_id": "verification-" + secrets.token_hex(16), "release_id": release,
                        "worker_deployment_id": readback["deployment_id"], "deployment_evidence_sha256": evidence_hash,
                        "verification_sha256": verification_hash, "verified_at": now, "evidence_json": canonical(evidence)},
                        "receipt": {**receipt, "receipt_sha256": digest(canonical(receipt).encode()), "raw_json": canonical(receipt)},
                        "pointer": {"state_key": 1, "active_release_id": release, "prior_release_id": None,
                            "worker_deployment_id": readback["deployment_id"], "activation_receipt_id": receipt["receipt_id"], "activated_at": now}}
                    durable_json(path, run)
                activation = run["activation"]
                insert_exact_control(api, journal, "public_release_verifications", activation["evidence"], "verification_id")
                insert_exact_control(api, journal, "public_release_receipts", activation["receipt"], "receipt_id")
                status = query_rows(api, "SELECT status FROM public_releases WHERE release_id=?", [release])[0]["status"]
                require(status in ("sealed", "active"), "unexpected candidate release status")
                if status != "active":
                    journal.write(api, "UPDATE public_releases SET status='active' WHERE release_id='" + release + "' AND status='sealed';", label="candidate-status")
                # Pointer LAST; interrupted control writes cannot make candidate ready.
                insert_exact_control(api, journal, "public_release_state", activation["pointer"], "state_key")
                run["activated"] = True
        elif args.phase == "smoke":
            require(run.get("activated"), "activate first")
            members = {row["record_id"] for row in manifest["records"]}
            require(args.legacy_smoke_id and args.legacy_smoke_id not in members and re.fullmatch(r"[a-z0-9-]+", args.legacy_smoke_id), "name a known legacy-only smoke record")
            origin = config["vars"]["PUBLIC_BASE_URL"].rstrip("/")
            require(origin.startswith("https://"), "smoke requires HTTPS")
            # Every new, content-changed and re-rendered record with its dataset routes, plus a
            # sample of unchanged members; the whole release if prior is None (compact_smoke).
            evidence = state / ("smoke-" + compact_smoke.stamp())
            summary = compact_smoke.run_smoke(smoke_plan, origin=origin, out=evidence, concurrency=args.smoke_concurrency)
            run["smoke"] = {**summary, "at": stamp(), "browser_acceptance": "still required"}
        elif args.phase == "rollback":
            require(run.get("activated") and run.get("activation"), "activate a successor before rolling back")
            prior_manifest = json.loads((prior_projection / "release-manifest.json").read_text())
            target_release = run["activation"]["pointer"]["prior_release_id"]
            require(target_release == prior_manifest["release_id"], "rollback target is not the sealed prior projection")
            current = query_rows(api, "SELECT * FROM public_release_state WHERE state_key=1")
            require(len(current) == 1, "missing pointer")
            require(current[0]["active_release_id"] == release, "current active release is not this successor")
            require(current[0]["prior_release_id"] == target_release, "pointer chain changed; rollback target mismatch")
            readback = dual_deployment_readback(api, config, target)
            require_pointer_aware(config, journal_root, run, readback, layout=is_layout(prior_projection))
            # The Worker requires a lease covering the rollback verification+activation.
            # The successor we roll back is ours; any other live lease is foreign (P1-2a).
            now = stamp()
            for row in query_rows(api, "SELECT * FROM public_release_leases WHERE status='active'"):
                if row["release_id"] == target_release:
                    continue  # our own rollback lease from an interrupted attempt
                release_superseded_lease(api, journal, row, superseded=release, now=now)
            if "rollback_lease" not in run:
                run["rollback_lease"] = {"lease_id": "lease-" + secrets.token_hex(16), "holder": HOLDER, "release_id": target_release,
                    "token_sha256": digest(secrets.token_bytes(32)), "acquired_at": stamp(),
                    "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z"), "released_at": None, "status": "active"}
                durable_json(path, run)
            insert_exact_control(api, journal, "public_release_leases", run["rollback_lease"], "lease_id")
            verify_release_rows(api, prior_projection, release_plan(prior_projection, successor=True), target_release, journal)
            r2 = R2(account, config["r2_buckets"][0]["bucket_name"])
            verify_objects(r2, list(object_plan(prior_projection, prior_manifest)), workers=args.r2_concurrency,
                           message="missing prior R2 object at rollback")
            require_live_lease(api, run["rollback_lease"]["lease_id"])  # after slow reads, before any write
            if "rollback" not in run:
                now = stamp()
                current_receipt = query_rows(api, "SELECT receipt_sha256 FROM public_release_receipts WHERE receipt_id=?", [current[0]["activation_receipt_id"]])
                require(len(current_receipt) == 1, "current activation receipt missing; rollback chain cannot be recorded")
                evidence = {"verification_status": "verified", "worker_deployment_id": readback["deployment_id"],
                    "manifest_sha256": prior_verification["manifest_sha256"], "sealed_payload_sha256": prior_verification["sealed_payload_sha256"],
                    "verified_at": now, **{k: target_release for k in ("release_id", "worker_release_id", "d1_release_id", "r2_release_id")}}
                evidence_hash = digest(canonical(evidence).encode())
                # Distinct from the prior activation's verification digest: a rollback of the
                # same sealed release must not collide on the unique verification_sha256.
                verification_hash = digest(canonical({"release_id": target_release, "action": "rollback",
                    "deployment_evidence_sha256": evidence_hash, "verification": prior_verification}).encode())
                receipt = {"receipt_id": "receipt-" + secrets.token_hex(16), "release_id": target_release, "prior_release_id": release,
                    "worker_deployment_id": readback["deployment_id"], "sealed_payload_sha256": prior_verification["sealed_payload_sha256"],
                    "action": "rollback", "created_at": now, "deployment_evidence_sha256": evidence_hash,
                    "verification_sha256": verification_hash, "prior_receipt_sha256": current_receipt[0]["receipt_sha256"]}
                run["rollback"] = {"evidence": {"verification_id": "verification-" + secrets.token_hex(16), "release_id": target_release,
                    "worker_deployment_id": readback["deployment_id"], "deployment_evidence_sha256": evidence_hash,
                    "verification_sha256": verification_hash, "verified_at": now, "evidence_json": canonical(evidence)},
                    "receipt": {**receipt, "receipt_sha256": digest(canonical(receipt).encode()), "raw_json": canonical(receipt)},
                    "pointer": {"state_key": 1, "active_release_id": target_release, "prior_release_id": release,
                        "worker_deployment_id": readback["deployment_id"], "activation_receipt_id": receipt["receipt_id"], "activated_at": now}}
                durable_json(path, run)
            rollback = run["rollback"]
            insert_exact_control(api, journal, "public_release_verifications", rollback["evidence"], "verification_id")
            insert_exact_control(api, journal, "public_release_receipts", rollback["receipt"], "receipt_id")
            # Pointer LAST: rolling back is a pointer switch to the retained prior release,
            # re-checking our lease and CAS-guarding the exact pointer read above (P1-2c,d).
            require_live_lease(api, run["rollback_lease"]["lease_id"])
            update_exact_control(api, journal,
                "UPDATE public_release_state SET active_release_id=" + literal(target_release) + ", prior_release_id=" + literal(release) +
                ", worker_deployment_id=" + literal(rollback["pointer"]["worker_deployment_id"]) +
                ", activation_receipt_id=" + literal(rollback["pointer"]["activation_receipt_id"]) +
                ", activated_at=" + literal(rollback["pointer"]["activated_at"]) +
                " WHERE state_key=1 AND active_release_id=" + literal(current[0]["active_release_id"]) +
                " AND activation_receipt_id=" + literal(current[0]["activation_receipt_id"]) + ";",
                label="successor-rollback-pointer", verify_sql="SELECT * FROM public_release_state WHERE state_key=1", verify_params=[], expected=rollback["pointer"])
            run["rolled_back"] = True
        durable_json(path, run)
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"STOP: {error}", file=sys.stderr)
        raise SystemExit(1)
