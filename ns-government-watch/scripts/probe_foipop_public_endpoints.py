#!/usr/bin/env python3
"""Probe every documented public foipop endpoint and print a Proof Matrix (#122).

Read-only: GET/HEAD/OPTIONS against a public origin. Each row records status,
content-type, CORS, cache headers and a body-shape check. Exit 1 if any row fails.

    python3 ns-government-watch/scripts/probe_foipop_public_endpoints.py https://foipop.com --json out.json
"""
from __future__ import annotations

import argparse
import codecs
import json
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable

UA = "ns-foi-proof-matrix/1 (+https://github.com/ThomasMcCrossin/foipop-platform)"


def fetch(url: str, method: str = "GET", headers: dict[str, str] | None = None, body: bytes | None = None) -> tuple[int, dict[str, str], bytes, float]:
    req = urllib.request.Request(url, method=method, data=body, headers={"user-agent": UA, **(headers or {})})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            data = res.read(2_000_000)
            status, hdrs = res.status, {k.lower(): v for k, v in res.headers.items()}
    except urllib.error.HTTPError as err:
        data = err.read(2_000_000)
        status, hdrs = err.code, {k.lower(): v for k, v in err.headers.items()}
    return status, hdrs, data, (time.monotonic() - start) * 1000


def is_json(check: Callable[[Any], bool] = lambda _d: True) -> Callable[[bytes], bool]:
    def run(body: bytes) -> bool:
        try:
            return bool(check(json.loads(body)))
        except (ValueError, KeyError, TypeError, IndexError):
            return False
    return run


def contains(*needles: str) -> Callable[[bytes], bool]:
    return lambda body: all(n.encode() in body for n in needles)


def rows(origin: str, record_id: str) -> list[dict[str, Any]]:
    r = f"/records/{record_id}"
    return [
        {"path": "/", "expect": 200, "ctype": "text/html", "body": contains("<html")},
        {"path": "/methods", "expect": 200, "ctype": "text/html", "body": contains('id="developers"')},
        {"path": "/developers", "expect": 200, "ctype": "text/html", "body": contains("/api/search", "/mcp", "/openapi.json")},
        {"path": "/llms.txt", "expect": 200, "ctype": "text/plain", "body": contains("/api/search", "/mcp", "/openapi.json")},
        {"path": "/robots.txt", "expect": 200, "ctype": "text/plain", "body": contains("Sitemap:")},
        {"path": "/sitemap.xml", "expect": 200, "ctype": "application/xml", "body": lambda b: (b"<urlset" in b and b"/records/" in b) or b"<sitemapindex" in b},
        {"path": "/openapi.json", "expect": 200, "ctype": "application/json", "cors": True,
         "body": is_json(lambda d: d["openapi"].startswith("3.1") and "/api/search" in d["paths"])},
        {"path": "/api/search?q=hospital&limit=2", "expect": 200, "ctype": "application/json", "cors": True,
         "body": is_json(lambda d: len(d["results"]) <= 2 and "official_pdf_url" in d["results"][0])},
        {"path": "/api/search?q=hospital&from=2024-01-01&to=2024-12-31&limit=5", "expect": 200, "ctype": "application/json", "cors": True,
         "body": is_json(lambda d: all("2024-01-01" <= (r.get("published_date") or "")[:10] <= "2024-12-31" for r in d["results"]))},
        {"path": "/api/search?year=2024&from=2024-01-01", "expect": 400, "ctype": "application/json", "cors": True,
         "body": is_json(lambda d: d["error"] == "conflicting_date_filter")},
        {"path": "/api/search?limit=abc", "expect": 400, "ctype": "application/json", "cors": True,
         "body": is_json(lambda d: d["error"] == "invalid_pagination")},
        {"path": "/api/search?q=" + "x" * 201, "expect": 400, "ctype": "application/json", "cors": True,
         "body": is_json(lambda d: d["error"] == "query_too_long")},
        {"path": "/records/facets.json", "expect": 200, "ctype": "application/json", "cors": True,
         "body": is_json(lambda d: isinstance(d["facets"], list))},
        {"path": r, "expect": 200, "ctype": "text/html", "body": contains(record_id)},
        {"path": "/api/search?limit=101", "expect": 200, "ctype": "application/json", "cors": True,
         "body": is_json(lambda d: len(d["results"]) <= 100)},
        # urllib sends no Accept-Encoding: the body must be plain text, never cached gzip.
        {"path": r + ".txt", "expect": 200, "ctype": "text/plain", "cors": True,
         "body": lambda b: not b.startswith(b"\x1f\x8b") and codecs.getincrementaldecoder("utf-8")("strict").decode(b, final=False) is not None},  # a 2 MB read cap may split the last character
        {"path": r + ".json", "expect": 200, "ctype": "application/json", "cors": True, "body": is_json()},
        # provenance.json exists only for new-reader records; otherwise an honest 404.
        {"path": r + "/provenance.json", "expect": (200, 404), "ctype": "application/json", "cors": True, "body": is_json()},
        {"path": "/api" + r, "expect": 200, "ctype": "application/json", "cors": True,
         "body": is_json(lambda d: d["record"]["record_id"] == record_id)},
        {"path": "/api/records/zzzz-zzzz", "expect": 404, "ctype": "application/json", "cors": True},
        {"path": "/datasets", "expect": 200, "ctype": "text/html"},
        {"path": "/api/datasets", "expect": 200, "ctype": "application/json", "cors": True, "body": is_json()},
        {"path": "/transparency", "expect": 200, "ctype": "text/html"},
        {"path": "/api/transparency", "expect": 200, "ctype": "application/json", "cors": True, "body": is_json()},
        {"path": "/transparency/by-minister.csv", "expect": 200, "ctype": "text/csv", "cors": True},
        {"path": "/transparency/by-department.csv", "expect": 200, "ctype": "text/csv", "cors": True},
        {"path": "/transparency/by-year.csv", "expect": 200, "ctype": "text/csv", "cors": True},
        {"path": "/transparency/by-exemption.csv", "expect": 200, "ctype": "text/csv", "cors": True},
        {"path": "/visuals", "expect": 200, "ctype": "text/html"},
        {"path": "/api/visuals", "expect": 200, "ctype": "application/json", "cors": True, "body": is_json()},
        {"path": "/datasets/download/all-clean.zip", "method": "HEAD", "expect": 200, "ctype": "application/zip", "cors": True},
        {"path": "/health", "expect": 200, "ctype": "application/json", "body": is_json(lambda d: d["ok"] is True)},
        {"path": "/api/search", "method": "OPTIONS", "expect": 204, "cors": True,
         "headers": {"origin": "https://example.org", "access-control-request-method": "GET"}},
        {"path": "/api/search", "method": "POST", "expect": 405},
    ]


def mcp_rows() -> list[dict[str, Any]]:
    def rpc(method: str, params: dict[str, Any] | None = None, rid: int | None = 1) -> bytes:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if rid is not None:
            msg["id"] = rid
        return json.dumps(msg).encode()

    post = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
    return [
        {"path": "/mcp", "label": "mcp initialize", "method": "POST", "headers": post, "expect": 200, "cors": True,
         "data": rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "probe", "version": "1"}}),
         "body": is_json(lambda d: d["result"]["serverInfo"]["name"] and "tools" in d["result"]["capabilities"])},
        {"path": "/mcp", "label": "mcp notifications/initialized", "method": "POST", "headers": post, "expect": 202,
         "data": rpc("notifications/initialized", rid=None)},
        {"path": "/mcp", "label": "mcp tools/list", "method": "POST", "headers": post, "expect": 200,
         "data": rpc("tools/list"),
         "body": is_json(lambda d: {t["name"] for t in d["result"]["tools"]} >= {"search_foipop_records", "get_foipop_record"})},
        {"path": "/mcp", "label": "mcp tools/call search", "method": "POST", "headers": post, "expect": 200,
         "data": rpc("tools/call", {"name": "search_foipop_records", "arguments": {"q": "hospital", "limit": 2}}),
         "body": is_json(lambda d: d["result"]["isError"] is False and d["result"]["structuredContent"]["results"])},
        {"path": "/mcp", "label": "mcp tools/call bad args", "method": "POST", "headers": post, "expect": 200,
         "data": rpc("tools/call", {"name": "search_foipop_records", "arguments": {"limit": 500}}),
         "body": is_json(lambda d: d["result"]["isError"] is True)},
        {"path": "/mcp", "label": "mcp unknown method", "method": "POST", "headers": post, "expect": 200,
         "data": rpc("nope/nope"), "body": is_json(lambda d: d["error"]["code"] == -32601)},
        {"path": "/mcp", "label": "mcp parse error", "method": "POST", "headers": post, "expect": 400,
         "data": b"{not json", "body": is_json(lambda d: d["error"]["code"] == -32700)},
        {"path": "/mcp", "label": "mcp oversized body", "method": "POST", "headers": post, "expect": 413,
         "data": b"{" + b" " * 70_000 + b"}"},
        {"path": "/mcp", "label": "mcp GET (no SSE stream)", "method": "GET", "expect": 405},
        {"path": "/mcp", "label": "mcp preflight", "method": "OPTIONS", "expect": 204, "cors": True,
         "headers": {"origin": "https://example.org", "access-control-request-method": "POST",
                     "access-control-request-headers": "content-type, mcp-protocol-version"}},
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("origin")
    ap.add_argument("--record-id", default="")
    ap.add_argument("--json", dest="json_out", default="")
    ap.add_argument("--no-mcp", action="store_true")
    args = ap.parse_args()
    origin = args.origin.rstrip("/")
    record_id = args.record_id
    if not record_id:
        _, _, data, _ = fetch(origin + "/api/search?q=hospital&limit=1")
        record_id = json.loads(data)["results"][0]["record_id"]
    matrix = rows(origin, record_id) + ([] if args.no_mcp else mcp_rows())
    out, failed = [], 0
    for row in matrix:
        method = row.get("method", "GET")
        status, hdrs, body, ms = fetch(origin + row["path"], method, row.get("headers"), row.get("data"))
        problems = []
        expected = row["expect"] if isinstance(row["expect"], tuple) else (row["expect"],)
        if status not in expected:
            problems.append(f"status {status}!={row['expect']}")
        if row.get("ctype") and not hdrs.get("content-type", "").startswith(row["ctype"]):
            problems.append(f"ctype {hdrs.get('content-type')!r}")
        if row.get("cors") and hdrs.get("access-control-allow-origin") != "*":
            problems.append("no CORS *")
        if row.get("body") and method != "HEAD":
            try:
                shape_ok = bool(row["body"](body))
            except (ValueError, KeyError, TypeError, IndexError):  # UnicodeDecodeError and JSON errors are ValueErrors
                shape_ok = False
            if not shape_ok:
                problems.append("body shape")
        ok = not problems
        failed += not ok
        rec = {"label": row.get("label", f"{method} {row['path'][:60]}"), "ok": ok, "status": status,
               "ctype": hdrs.get("content-type", ""), "cors": hdrs.get("access-control-allow-origin", ""),
               "cache": hdrs.get("x-foipop-cache", ""), "cache_control": hdrs.get("cache-control", ""),
               "ms": round(ms), "bytes": len(body), "problems": problems}
        out.append(rec)
        print(f"{'PASS' if ok else 'FAIL'} | {rec['label']:<44} | {status} | {rec['ctype'][:28]:<28} | cors={rec['cors'] or '-'} | {rec['cache'] or '-'} | {rec['ms']}ms | {'; '.join(problems)}")
    print(f"\n{len(out) - failed}/{len(out)} pass  origin={origin} record={record_id}")
    if args.json_out:
        with open(args.json_out, "w") as fh:
            json.dump({"origin": origin, "record_id": record_id, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "rows": out}, fh, indent=1)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
