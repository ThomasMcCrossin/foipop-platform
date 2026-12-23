#!/usr/bin/env python3
"""Verify that FOIPOP staging rejects anonymous browsers and accepts agent auth."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from playwright.sync_api import sync_playwright


REPO_ROOT = Path(__file__).resolve().parents[4]


def load_env_file(path: Path) -> None:
    if not path.is_file():
        raise SystemExit(f"Access credential file not found: {path}")
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"Missing {name} in the environment or credential file")
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(
            os.environ.get(
                "FOIPOP_ACCESS_ENV_FILE", REPO_ROOT / ".env"
            )
        ),
        help="File containing CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET",
    )
    parser.add_argument(
        "--url",
        default=None,
        help="Access-protected URL to audit",
    )
    parser.add_argument(
        "--executable-path",
        default=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE", "/usr/bin/google-chrome"),
    )
    args = parser.parse_args()
    load_env_file(args.env_file.expanduser())
    url = args.url or (
        os.environ.get(
            "FOIPOP_ACCESS_BASE_URL", "https://records.example.org"
        ).rstrip("/")
        + "/health"
    )

    client_id = require_env("CF_ACCESS_CLIENT_ID")
    client_secret = require_env("CF_ACCESS_CLIENT_SECRET")

    with sync_playwright() as playwright:
        launch_args = {"headless": True}
        if Path(args.executable_path).is_file():
            launch_args["executable_path"] = args.executable_path
        browser = playwright.chromium.launch(**launch_args)
        try:
            anonymous = browser.new_context()
            anonymous_response = anonymous.request.get(url, max_redirects=0)
            anonymous_status = anonymous_response.status
            anonymous.close()

            authenticated = browser.new_context(
                extra_http_headers={
                    "CF-Access-Client-Id": client_id,
                    "CF-Access-Client-Secret": client_secret,
                }
            )
            page = authenticated.new_page()
            response = page.goto(url, wait_until="domcontentloaded")
            authenticated_status = response.status if response else 0
            authenticated.close()
        finally:
            browser.close()

    print(f"anonymous_status={anonymous_status}")
    print(f"authenticated_status={authenticated_status}")
    if anonymous_status not in {301, 302, 303, 307, 308, 401, 403}:
        raise SystemExit("FAIL: anonymous browser was not denied or redirected")
    if authenticated_status != 200:
        raise SystemExit("FAIL: service-token browser did not receive HTTP 200")
    print("PASS: Cloudflare Access gate and service-token browser auth are working")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
