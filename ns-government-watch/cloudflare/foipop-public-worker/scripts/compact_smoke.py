#!/usr/bin/env python3
"""Smoke for a compact release: read the live site back for what the release changed.

The plan covers every record whose content or presentation differs from the prior sealed
release (all members on a first run or a full re-render), every dataset route those
records publish, the release identity headers against the sealed manifests, and a bounded
sample of unchanged inherited members. A plan over the request budget stops; a changed
record is never sampled away. Pure read: GET through `cf curl`, to the release origin only.

Standalone (no run.json, no D1): compact_smoke.py --projection P [--prior-projection R]
--origin https://… --legacy-smoke-id ID --out DIR [--plan-only]
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from foipop_compact_projection import json_file, record_manifest_path  # noqa: E402

DEFAULT_BUDGET = 2_000
DEFAULT_CONCURRENCY = 8
MAX_CONCURRENCY = 8
DEFAULT_SAMPLE = 20
MAX_FAILURES = 25  # stop issuing requests once this many have failed
REQUEST_TIMEOUT = 60
# Dataset format -> route suffix after /records/:id/datasets/:dataset_id/:revision
DATASET_ROUTES = {"html": "", "json": ".json", "long_csv": ".csv", "wide_csv": ".wide.csv"}
RECORD_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


@dataclass
class Check:
    route: str
    kind: str  # health, catalogue, legacy, page, api, search, dataset
    record_id: str | None = None
    expect: dict = field(default_factory=dict)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _members(projection: Path) -> list[str]:
    return [row["record_id"] for row in json_file(projection / "release-manifest.json")["records"]]


def _content_versions(projection: Path) -> dict[str, str]:
    """D1 `records.artifact_version` per member: what /api/records/:id reports."""
    versions = {}
    with (projection / "d1_jsonl/records.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                row = json.loads(line)
                versions[row["record_id"]] = row["artifact_version"]
    return versions


def _serving(projection: Path, record_id: str) -> tuple[str, dict]:
    """(manifest sha, manifest) of the rendered record manifest the Worker serves."""
    path = record_manifest_path(projection, record_id)
    return path.name, json_file(path)


def changed_records(projection: Path, prior: Path | None) -> dict[str, str]:
    """Every member that is new, content-changed or re-rendered relative to `prior`, with the
    reason. A member whose prior presentation cannot be read counts as changed."""
    members = _members(projection)
    if prior is None:
        return {rid: "new" for rid in members}
    prior_members = set(_members(prior))
    delta = projection / "delta/manifest.json"
    content = set(json_file(delta)["changed_record_ids"]) if delta.exists() else set()
    changed = {}
    for rid in members:
        if rid not in prior_members:
            changed[rid] = "new"
        elif rid in content:
            changed[rid] = "content"
        else:
            try:
                differs = _serving(prior, rid)[0] != _serving(projection, rid)[0]
            except (KeyError, OSError, ValueError, StopIteration):
                changed[rid] = "prior_presentation_unreadable"
                continue
            if differs:
                changed[rid] = "presentation"
    return changed


def record_checks(record_id: str, manifest: dict, content_version: str, *, full: bool) -> list[Check]:
    """Routes for one member. `full` (changed records) adds search and every dataset route."""
    checks = [Check(f"/records/{record_id}", "page", record_id, {"artifact_version": manifest["artifact_version"]}),
              Check(f"/api/records/{record_id}", "api", record_id, {"artifact_version": content_version})]
    if not full:
        return checks
    checks.append(Check(f"/api/search?q={quote(record_id)}", "search", record_id))
    for dataset in manifest.get("datasets") or []:
        base = f"/records/{record_id}/datasets/{dataset['dataset_id']}/{dataset['revision']}"
        for fmt, variants in sorted(dataset["formats"].items()):
            if fmt not in DATASET_ROUTES:
                raise ValueError(f"smoke has no route for dataset format {fmt!r} of {record_id}; extend DATASET_ROUTES")
            checks.append(Check(base + DATASET_ROUTES[fmt], "dataset", record_id, {
                "dataset_id": dataset["dataset_id"], "revision": dataset["revision"], "format": fmt,
                "sha256": sorted(d["sha256"] for d in variants)}))
    return checks


def plan_smoke(projection: Path, prior: Path | None, *, release: str, legacy_smoke_id: str | None,
               budget: int = DEFAULT_BUDGET, sample: int = DEFAULT_SAMPLE) -> dict:
    """The full request list. Stops if the changed records alone exceed `budget`; only the
    unchanged sample shrinks to fit."""
    if budget < 1 or sample < 0:
        raise ValueError("smoke budget must be positive and sample non-negative")
    members = _members(projection)
    versions = _content_versions(projection)
    changed = changed_records(projection, prior)
    fixed = [Check("/health", "health"), Check("/compact-preview/health", "health"), Check("/records", "catalogue"),
             Check(f"/records/{legacy_smoke_id or 'LEGACY-SMOKE-ID'}", "legacy", legacy_smoke_id)]
    required = list(fixed)
    for rid in sorted(changed):
        required += record_checks(rid, _serving(projection, rid)[1], versions[rid], full=True)
    if len(required) > budget:
        raise ValueError(f"smoke needs {len(required)} requests for {len(changed)} changed records "
                         f"({len(fixed)} fixed routes included) but the smoke budget is {budget}. Raise "
                         "--smoke-budget; a changed record is never sampled away")
    unchanged = sorted((rid for rid in members if rid not in changed),
                       key=lambda rid: _sha256(f"{release}\0{rid}".encode()))
    room = (budget - len(required)) // 2  # page + api per sampled member
    picked = unchanged[:min(sample, room)]
    sampled = [c for rid in picked for c in record_checks(rid, _serving(projection, rid)[1], versions[rid], full=False)]
    reasons = {}
    for reason in changed.values():
        reasons[reason] = reasons.get(reason, 0) + 1
    return {"release_id": release, "checks": required + sampled, "requests": len(required) + len(sampled),
            "budget": budget, "members": len(members), "changed": changed, "changed_by_reason": reasons,
            "unchanged": len(unchanged), "sampled": picked, "sample_requested": sample,
            "sample_trimmed_to_budget": len(picked) < min(sample, len(unchanged))}


def parse_headers(text: str) -> tuple[int | None, dict[str, str]]:
    """Status and lower-cased headers of the last response block (no redirects are followed)."""
    blocks = [b for b in re.split(r"\r?\n\r?\n", text) if b.strip()]
    if not blocks:
        return None, {}
    lines = blocks[-1].splitlines()
    match = re.match(r"HTTP/\S+\s+(\d{3})", lines[0])
    headers = {}
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    return (int(match.group(1)) if match else None), headers


def readback_problems(check: Check, release: str, status: int | None, headers: dict, body: bytes) -> list[str]:
    """Why this response does not prove the release serves `check`; empty when it does."""
    if status != 200:
        return [f"status {status}"]
    problems = []

    def same(label, actual, expected):
        if actual != expected:
            problems.append(f"{label} {actual!r} != {expected!r}")

    def payload():
        try:
            return json.loads(body)
        except ValueError:
            problems.append("body is not JSON")
            return {}

    if check.kind == "health":
        data = payload()
        same("ok", data.get("ok"), True)
        preview = data.get("compact_preview") or {}
        if check.route == "/health":
            same("compact_preview.available", preview.get("available"), True)
        same("reported release", preview.get("release_id") or (data.get("release") or {}).get("activeReleaseId"), release)
    elif check.kind in ("page", "dataset"):
        same("x-foipop-release-id", headers.get("x-foipop-release-id"), release)
        if check.kind == "page":
            same("x-foipop-record-id", headers.get("x-foipop-record-id"), check.record_id)
            same("x-foipop-artifact-version", headers.get("x-foipop-artifact-version"), check.expect["artifact_version"])
        else:
            same("x-foipop-dataset-id", headers.get("x-foipop-dataset-id"), check.expect["dataset_id"])
            same("x-foipop-dataset-revision", headers.get("x-foipop-dataset-revision"), check.expect["revision"])
            if check.expect["format"] != "html":  # the table page is rewritten with site chrome
                if _sha256(body) not in check.expect["sha256"]:
                    problems.append("body bytes are not a sealed variant of this dataset format")
    elif check.kind == "api":
        data = payload()
        same("release_id", data.get("release_id"), release)
        record = data.get("record") or {}
        same("record_id", record.get("record_id"), check.record_id)
        same("artifact_version", record.get("artifact_version"), check.expect["artifact_version"])
    elif check.kind == "search":
        preview = payload().get("compact_preview") or {}
        same("compact_preview.release_id", preview.get("release_id"), release)
        if check.record_id not in {r.get("record_id") for r in preview.get("results") or []}:
            problems.append("record missing from compact search results")
    return problems  # catalogue, legacy: status only


def cf_fetch(url: str, header_path: Path, body_path: Path) -> tuple[int, str]:
    """One GET through `cf curl` (Access token for that host only), no redirects."""
    result = subprocess.run(["cf", "curl", url, "--silent", "--show-error", "--max-time", str(REQUEST_TIMEOUT),
                             "--dump-header", str(header_path), "--output", str(body_path)],
                            capture_output=True, text=True)
    return result.returncode, result.stderr.strip()[-500:]


def _redact(text: str) -> str:
    """Saved headers keep every header name; Access session cookie values are not evidence."""
    return re.sub(r"(?im)^(set-cookie:\s*[^=;\s]+=)[^;\r\n]*", r"\1<redacted>", text)


def run_smoke(plan: dict, *, origin: str, out: Path, concurrency: int = DEFAULT_CONCURRENCY, fetch=cf_fetch) -> dict:
    """Run every planned check, health first. Saves NNNN.headers for every request, bodies for
    the fixed routes and failures, and smoke-index.json. Raises with the failures listed."""
    if not origin.startswith("https://"):
        raise ValueError("smoke requires HTTPS")
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        raise ValueError(f"smoke concurrency must be 1..{MAX_CONCURRENCY}")
    checks = plan["checks"]
    if len(checks) > plan["budget"]:
        raise ValueError("smoke plan exceeds its budget")
    release = plan["release_id"]
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    results: list[dict | None] = [None] * len(checks)
    failures = []
    lock = threading.Lock()

    def one(index: int) -> None:
        with lock:
            if len(failures) >= MAX_FAILURES:
                return
        check = checks[index]
        header_path, body_path = out / f"{index:04d}.headers", out / f"{index:04d}.body"
        started = time.monotonic()
        code, error = fetch(origin + check.route, header_path, body_path)
        elapsed = round(time.monotonic() - started, 3)
        headers_text = header_path.read_text(errors="replace") if header_path.exists() else ""
        if headers_text:
            header_path.write_text(_redact(headers_text))
        body = body_path.read_bytes() if body_path.exists() else b""
        status, headers = parse_headers(headers_text)
        problems = [f"cf curl exit {code}: {error}"] if code else readback_problems(check, release, status, headers, body)
        if not problems and check.kind not in ("health", "catalogue", "legacy"):
            body_path.unlink(missing_ok=True)
        result = {"index": index, "route": check.route, "kind": check.kind, "record_id": check.record_id,
                  "status": status, "bytes": len(body), "sha256": _sha256(body), "seconds": elapsed, "problems": problems}
        with lock:
            results[index] = result
            if problems:
                failures.append(result)

    started = time.monotonic()
    head = [i for i, c in enumerate(checks) if c.kind == "health"]
    for index in head:  # a site that is not serving this release gets no fan-out
        one(index)
    if not failures:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(one, [i for i in range(len(checks)) if i not in head]))
    done = [r for r in results if r is not None]
    summary = {"release_id": release, "origin": origin, "planned": len(checks), "requests": len(done),
               "failures": len(failures), "seconds": round(time.monotonic() - started, 1), "concurrency": concurrency,
               "budget": plan["budget"], "members": plan["members"], "changed_records": len(plan["changed"]),
               "changed_by_reason": plan["changed_by_reason"], "sampled_unchanged": plan["sampled"],
               "sample_trimmed_to_budget": plan["sample_trimmed_to_budget"], "evidence_dir": str(out),
               "routes_by_kind": {k: sum(c.kind == k for c in checks) for k in dict.fromkeys(c.kind for c in checks)}}
    (out / "smoke-index.json").write_text(json.dumps({**summary, "changed": plan["changed"], "results": done}, indent=1) + "\n")
    if failures:
        stopped = "" if len(done) == len(checks) else f"; stopped after {len(done)} of {len(checks)} requests"
        listed = "; ".join(f"{f['route']}: {', '.join(f['problems'])}" for f in sorted(failures, key=lambda f: f["index"])[:10])
        raise ValueError(f"smoke failed {len(failures)} of {len(done)} requests{stopped}: {listed} (evidence {out})")
    return summary


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--projection", type=Path, required=True)
    parser.add_argument("--prior-projection", type=Path, help="sealed release this one replaced; omit for a first release")
    parser.add_argument("--origin", required=True, help="the release's PUBLIC_BASE_URL")
    parser.add_argument("--legacy-smoke-id", required=True, help="known record OUTSIDE this compact release")
    parser.add_argument("--out", type=Path, required=True, help="new evidence directory")
    parser.add_argument("--budget", type=int, default=DEFAULT_BUDGET)
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    parser.add_argument("--sample", type=int, default=DEFAULT_SAMPLE)
    parser.add_argument("--plan-only", action="store_true", help="print the plan size; send nothing")
    args = parser.parse_args(argv)
    projection = args.projection.expanduser().resolve()
    release = json_file(projection / "release-manifest.json")["release_id"]
    members = set(_members(projection))
    if not (RECORD_ID.fullmatch(args.legacy_smoke_id) and args.legacy_smoke_id not in members):
        raise ValueError("name a known legacy-only smoke record")
    plan = plan_smoke(projection, args.prior_projection and args.prior_projection.expanduser().resolve(), release=release,
                      legacy_smoke_id=args.legacy_smoke_id, budget=args.budget, sample=args.sample)
    print(json.dumps({k: plan[k] for k in ("release_id", "requests", "budget", "members", "changed_by_reason", "unchanged",
                                           "sample_trimmed_to_budget")}))
    if args.plan_only:
        return 0
    print(json.dumps(run_smoke(plan, origin=args.origin.rstrip("/"), out=args.out.expanduser(), concurrency=args.concurrency), indent=1))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"STOP: {error}", file=sys.stderr)
        raise SystemExit(1)
