#!/usr/bin/env python3
"""Read-only FOIPOP Worker deployment identity audit.

Verifies, with product-native reads only, that the deployed Worker surface and
the D1 release pointer agree:

1. The Workers API (owning Worker token) confirms the script, its active
   deployment/version, and its D1/R2 + release-id bindings.
2. The runtime `/health` endpoint (Access service token) returns the live D1
   release pointer read by the deployed Worker itself.

This script performs GET reads only. It never mutates Cloudflare state, never
queries D1 directly (the Worker token holds no D1 authority), and never prints
or logs credential values. No token value is interpolated into any output.

Exit codes: 0 = identity agreement, 1 = mismatch or fetch failure.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

WORKER_ROOT = Path(__file__).resolve().parents[1]
# Repo root: scripts/ -> worker dir (parents[0..1]) -> cloudflare/ ->
# ns-government-watch/ -> repo root. Exactly one level above the carried-over
# namespace directory; never used to hold credentials itself.
REPO_ROOT = WORKER_ROOT.parents[2]

UUID_SHAPE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def load_env_file(path: Path) -> dict[str, str]:
    """Read a 0600 KEY=VALUE credential file; never echo its contents."""
    values: dict[str, str] = {}
    if not path.is_file():
        raise SystemExit(f"Credential file not found: {path}")
    if path.stat().st_mode & 0o077:
        raise SystemExit(
            f"Credential file {path} is group/world accessible (mode "
            f"{path.stat().st_mode & 0o777:o}); refusing to read it. chmod 600 it."
        )
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value:
            values.setdefault(key, value)
    return values


def require(values: dict[str, str], name: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    if name in values:
        return values[name]
    raise SystemExit(f"Missing required credential coordinate: {name}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects.

    urllib's default redirect handling replays the request headers — including
    Authorization and CF-Access credentials — against the redirect target. An
    authenticated audit must fail closed instead: a 3xx is surfaced as an
    HTTPError and reported as an audit failure, never replayed elsewhere.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(NoRedirect)


def _require_https_for_credentials(url: str) -> None:
    split = urllib.parse.urlsplit(url)
    if split.scheme != "https" and split.hostname not in LOOPBACK_HOSTS:
        raise SystemExit(
            f"refusing to send credentials over non-HTTPS target: {url}"
        )


def api_get_json(url: str, token: str | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict | None]:
    _require_https_for_credentials(url)
    request = urllib.request.Request(url, method="GET")
    request.add_header("Accept", "application/json")
    # Access rejects the default python-urllib User-Agent (error 1010); a plain,
    # descriptive audit UA is accepted.
    request.add_header("User-Agent", "foipop-audit-identity/1.0")
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with _OPENER.open(request, timeout=60) as response:
            body = response.read().decode("utf-8")
            return response.status, json.loads(body)
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read().decode("utf-8"))
        except Exception:
            return error.code, None


def api_call_ok(name: str, status: int, body: dict | None) -> tuple[bool, str]:
    """Gate a Workers API GET: fail closed on any non-200 status or a
    success/result payload that is missing, null or the wrong shape.

    The detail carries the explicit HTTP status only — never the raw response
    body, which may echo error strings we do not control and must not print.
    """
    if status != 200:
        return False, f"{name}: Workers API HTTP {status}; failing closed (raw body withheld)"
    shaped = (
        isinstance(body, dict)
        and body.get("success") is True
        and isinstance(body.get("result"), dict)
    )
    if not shaped:
        return False, f"{name}: Workers API HTTP 200 with missing/null/shape-broken result; failing closed (raw body withheld)"
    return True, f"{name}: Workers API GET HTTP 200 success"


def active_deployment(deployments_json: dict | None) -> dict | None:
    """Return the deployment holding >=1 percentage-weighted version entry.

    Null/shape-broken API payloads (e.g. HTTP 429 with "result": null)
    degrade to "no deployment" here so the audit fails closed on the API
    status gate instead of raising AttributeError.
    """
    result = (deployments_json or {}).get("result") if isinstance(deployments_json, dict) else None
    deployments = result.get("deployments") if isinstance(result, dict) else None
    for deployment in deployments or []:
        versions = (deployment or {}).get("versions") or []
        if any((version.get("percentage") or 0) > 0 for version in (version or {} for version in versions)):
            return deployment
    return None


def active_version_ids(deployment: dict | None) -> list[str]:
    return [
        version.get("version_id", "")
        for version in (deployment or {}).get("versions") or []
        if isinstance(version, dict) and (version.get("percentage") or 0) > 0
    ]


def binding_map(bindings: list[dict]) -> dict[str, dict]:
    return {binding.get("name", ""): binding for binding in bindings}


def evaluate_identity(
    *,
    script_found: bool,
    deployments_json: dict | None,
    version_bindings: list[dict],
    health_json: dict | None,
    script_name: str,
) -> tuple[list[dict], bool]:
    """Pure identity evaluation; offline-testable, no network, no secrets."""
    bindings = binding_map(version_bindings or [])
    checks: list[dict] = []

    def check(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "ok": bool(passed), "detail": detail})

    check("worker_script_exists", script_found,
          f"Workers API returned settings success for {script_name}" if script_found
          else f"script {script_name} not found with the owning Worker token")

    deployment = active_deployment(deployments_json)
    version_ids = active_version_ids(deployment)
    check("active_deployment_exists", deployment is not None,
          f"deployment {deployment.get('id')} at {deployment.get('created_on')}" if deployment
          else "no percentage-weighted deployment found")
    check("active_deployment_is_single_version", len(version_ids) == 1,
          "exactly one 100% serving version: " + ", ".join(version_ids))

    db_binding = bindings.get("DB", {})
    check("d1_binding_present", db_binding.get("type") == "d1",
          "DB binding type " + str(db_binding.get("type")))
    check("d1_binding_id_shape", UUID_SHAPE.match(str(db_binding.get("database_id", ""))) is not None,
          "DB database_id matches the 36-char UUID shape")

    r2_binding = bindings.get("PUBLIC_OBJECTS", {})
    check("r2_binding_present", r2_binding.get("type") == "r2_bucket",
          "PUBLIC_OBJECTS binding type " + str(r2_binding.get("type")))

    release_binding = bindings.get("PUBLIC_RELEASE_ID", {})
    worker_release_id = str(release_binding.get("text", "") or "")
    check("public_release_id_configured", bool(worker_release_id),
          "PUBLIC_RELEASE_ID binding text present" if worker_release_id else "PUBLIC_RELEASE_ID empty or absent")

    health_ok = health_json is not None and health_json.get("ok") is True
    release_state = (health_json or {}).get("release") or {}
    d1_active = str(release_state.get("activeReleaseId", "") or "")
    check("health_release_ok", health_ok and release_state.get("ok") is True,
          "runtime /health reports ok with a resolved release" if release_state.get("ok") is True else "runtime /health release readiness is not ok")

    if worker_release_id and d1_active:
        check("worker_release_id_matches_d1_pointer", worker_release_id == d1_active,
              f"Worker PUBLIC_RELEASE_ID and D1 active_release_id both equal {d1_active}")
    else:
        check("worker_release_id_matches_d1_pointer", False,
              "cannot compare: missing worker release id or D1 pointer")

    configured = str(release_state.get("configuredReleaseId", "") or "")
    if configured and d1_active:
        check("configured_release_matches_active_pointer", configured == d1_active,
              f"configured and active release ids agree")
    else:
        check("configured_release_matches_active_pointer", False,
              "cannot compare: missing configured or active release id")

    return checks, all(check["ok"] for check in checks)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, default=None)
    parser.add_argument("--script-name", default=os.environ.get("FOIPOP_WORKER_SCRIPT_NAME", "foipop-public-worker-staging"))
    parser.add_argument("--base-url", default=None)
    args = parser.parse_args()

    env_path = args.env_file
    if env_path is None:
        # FOIPOP_ENV_FILE, else the checkout's .env (never committed). Isolated
        # worktrees should pass an explicit --env-file.
        configured = os.environ.get("FOIPOP_ENV_FILE")
        candidate = Path(configured).expanduser() if configured else REPO_ROOT / ".env"
        if candidate.is_file():
            env_path = candidate
    if env_path is None:
        raise SystemExit("No credential file found; pass --env-file or set FOIPOP_ENV_FILE")

    values = load_env_file(env_path)
    token = str(require(values, "FOIPOP_CLOUDFLARE_WORKERS_TOKEN"))
    account_id = require(values, "CLOUDFLARE_ACCOUNT_ID")
    client_id = require(values, "CF_ACCESS_CLIENT_ID")
    client_secret = require(values, "CF_ACCESS_CLIENT_SECRET")
    base_url = (args.base_url or require(values, "FOIPOP_ACCESS_BASE_URL")).rstrip("/")
    # Credentials must only ever target HTTPS: enforce at the entry point so
    # the check happens before any network call, not on a best-effort basis.
    if not base_url.startswith("https://"):
        raise SystemExit(
            "audit target must be https://; refusing to send Access service "
            f"credentials over plain HTTP: {base_url}"
        )

    api = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/workers"

    settings_status, settings_json = api_get_json(f"{api}/scripts/{args.script_name}/settings", token)
    script_found = settings_status == 200 and bool((settings_json or {}).get("success"))
    deployments_status, deployments_json = api_get_json(f"{api}/scripts/{args.script_name}/deployments", token)

    version_bindings: list[dict] = []
    active_version = ""
    version_status: int | None = None
    version_json: dict | None = None
    deployment = active_deployment(deployments_json)
    version_ids = active_version_ids(deployment)
    if len(version_ids) == 1:
        active_version = version_ids[0]
        version_status, version_json = api_get_json(f"{api}/scripts/{args.script_name}/versions/{active_version}", token)
        version_bindings = (((version_json or {}).get("result") or {}).get("resources") or {}).get("bindings") or []

    # The Access service token authenticates the runtime route; the D1 read
    # happens inside the deployed Worker, so this stays a read-only, product-native
    # surface check rather than a direct D1 query.
    health_status, health_json = api_get_json(
        f"{base_url}/health",
        headers={"CF-Access-Client-Id": client_id, "CF-Access-Client-Secret": client_secret},
    )

    checks, ok = evaluate_identity(
        script_found=script_found,
        deployments_json=deployments_json,
        version_bindings=version_bindings,
        health_json=health_json,
        script_name=args.script_name,
    )

    # Explicit Workers API status gates: every settings/deployments/versions
    # read must be HTTP 200 success with a shaped result, or the audit fails
    # closed. Details carry the HTTP status only; the raw body is never printed.
    api_calls: list[tuple[str, int, dict | None]] = [
        ("settings", settings_status, settings_json),
        ("deployments", deployments_status, deployments_json),
    ]
    if version_status is not None:
        api_calls.append((f"version {active_version}", version_status, version_json))
    for name, status, body in api_calls:
        gate_ok, detail = api_call_ok(name, status, body)
        checks.append({"name": f"workers_api_{name.split()[0]}_ok", "ok": gate_ok, "detail": detail})
        ok = ok and gate_ok

    print(f"# FOIPOP deployment identity audit — script {args.script_name}")
    if 300 <= health_status < 400:
        print("refusal: /health redirected; the audit never follows redirects or forwards credentials")
    print(f"# health HTTP {health_status}")
    for check in checks:
        print(f"[{'PASS' if check['ok'] else 'FAIL'}] {check['name']}: {check['detail']}")

    if health_json is not None:
        schema = (health_json or {}).get("schemaVersion")
        release = (health_json or {}).get("release") or {}
        print(json.dumps({
            "schemaVersion": schema,
            "activeDeploymentId": (deployment or {}).get("id"),
            "activeVersionId": active_version or None,
            "activeReleaseId": release.get("activeReleaseId"),
        }))

    if not ok:
        # An API read that did not return 200 success says nothing about whether
        # the pointers agree, so do not report it as a pointer mismatch.
        if any(check["name"].startswith("workers_api_") and not check["ok"]
               for check in checks):
            print("audit failed: identity agreement not established")
        else:
            print("mismatch: deployed Worker surface and D1 pointer disagree")
        return 1
    print("identity agreement: Worker deployment, bound D1, release pointer and /health all agree")
    return 0


if __name__ == "__main__":
    sys.exit(main())