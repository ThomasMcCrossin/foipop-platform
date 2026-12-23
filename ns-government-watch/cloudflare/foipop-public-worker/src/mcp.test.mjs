// #122: stateless read-only MCP endpoint — JSON-RPC conformance, argument validation,
// bounded bodies/results, and that every tool is a GET on an existing public route.
import assert from "node:assert/strict";
import { test } from "node:test";
import { handleMcp, TOOLS, toolDescriptors, MCP_MAX_BODY_BYTES, CORS_HEADERS } from "./mcp.ts";
import worker, { isCorsPath, MCP_CORS_HEADERS } from "./index.ts";

test("index.ts CORS headers mirror mcp.ts exactly", () => {
  assert.deepEqual(MCP_CORS_HEADERS, CORS_HEADERS);
});

function stubDispatch(routes = {}) {
  const calls = [];
  const dispatch = async (path) => {
    calls.push(path);
    const key = Object.keys(routes).find((k) => path === k || path.startsWith(`${k}?`));
    if (!key) return new Response(JSON.stringify({ error: "not_found" }), { status: 404 });
    const value = routes[key];
    if (typeof value === "string") return new Response(value, { status: 200, headers: { "content-type": "text/plain" } });
    return new Response(JSON.stringify(value), { status: 200, headers: { "content-type": "application/json" } });
  };
  return { dispatch, calls };
}

function post(body, headers = {}) {
  return new Request("https://fixture.test/mcp", {
    method: "POST",
    headers: { "content-type": "application/json", accept: "application/json, text/event-stream", ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
}
const rpc = (method, params, id = 1) => ({ jsonrpc: "2.0", id, method, ...(params === undefined ? {} : { params }) });
async function call(name, args, routes) {
  const { dispatch, calls } = stubDispatch(routes);
  const res = await handleMcp(post(rpc("tools/call", { name, arguments: args })), dispatch);
  assert.equal(res.status, 200);
  const body = await res.json();
  return { body, result: body.result, calls };
}

test("initialize negotiates a supported version and advertises tools only", async () => {
  const { dispatch } = stubDispatch();
  const res = await handleMcp(post(rpc("initialize", { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "t", version: "1" } })), dispatch);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("access-control-allow-origin"), "*");
  assert.equal(res.headers.get("cache-control"), "no-store");
  assert.equal(res.headers.get("mcp-session-id"), null, "stateless: no session id");
  const body = await res.json();
  assert.equal(body.result.protocolVersion, "2025-06-18");
  assert.deepEqual(Object.keys(body.result.capabilities), ["tools"]);
  assert.equal(body.result.serverInfo.name, "foipop");
  const fallback = await (await handleMcp(post(rpc("initialize", { protocolVersion: "1999-01-01" })), dispatch)).json();
  assert.equal(fallback.result.protocolVersion, "2025-06-18");
});

test("notifications and client responses get 202 with no body", async () => {
  const { dispatch } = stubDispatch();
  const res = await handleMcp(post({ jsonrpc: "2.0", method: "notifications/initialized" }), dispatch);
  assert.equal(res.status, 202);
  assert.equal(await res.text(), "");
  assert.equal((await handleMcp(post({ jsonrpc: "2.0", id: 9, result: {} }), dispatch)).status, 202);
});

test("tools/list exposes strict read-only schemas", async () => {
  const { dispatch } = stubDispatch();
  const body = await (await handleMcp(post(rpc("tools/list")), dispatch)).json();
  const names = body.result.tools.map((t) => t.name);
  assert.deepEqual(names, ["search_foipop_records", "get_foipop_record", "list_foipop_datasets", "get_foipop_dataset", "get_transparency_observatory"]);
  for (const tool of body.result.tools) {
    assert.equal(tool.inputSchema.type, "object");
    assert.equal(tool.inputSchema.additionalProperties, false);
    assert.equal(tool.annotations.readOnlyHint, true);
    assert.equal(tool.annotations.destructiveHint, false);
    for (const prop of Object.values(tool.inputSchema.properties)) {
      if (prop.type === "integer") assert.ok(Number.isFinite(prop.maximum), `${tool.name} integers are bounded`);
      if (prop.type === "string") assert.ok(Number.isFinite(prop.maxLength), `${tool.name} strings are bounded`);
    }
  }
  assert.equal(toolDescriptors().length, TOOLS.length);
});

test("protocol errors use the JSON-RPC codes", async () => {
  const { dispatch } = stubDispatch();
  const cases = [
    [post("{not json"), 400, -32700],
    [post([rpc("ping")]), 400, -32600],
    [post({ id: 1, method: "ping" }), 400, -32600],
    [post({ jsonrpc: "2.0", id: { x: 1 }, method: "ping" }), 400, -32600],
    [post(rpc("resources/list")), 200, -32601],
    [post(rpc("tools/call", { name: "drop_tables", arguments: {} })), 200, -32602],
    [post(rpc("tools/call", [1])), 200, -32602],
    [post(rpc("ping"), { "content-type": "text/plain" }), 415, -32600],
    [post(rpc("ping"), { "mcp-protocol-version": "2099-01-01" }), 400, -32600],
  ];
  for (const [req, status, code] of cases) {
    const res = await handleMcp(req, dispatch);
    assert.equal(res.status, status);
    assert.equal((await res.json()).error.code, code);
  }
  const ping = await (await handleMcp(post(rpc("ping", undefined, "abc")), dispatch)).json();
  assert.deepEqual(ping, { jsonrpc: "2.0", id: "abc", result: {} });
});

test("bodies over the cap are refused before parsing, declared or streamed", async () => {
  const { dispatch } = stubDispatch();
  const big = JSON.stringify(rpc("ping", { pad: "x".repeat(MCP_MAX_BODY_BYTES) }));
  const declared = await handleMcp(post(big), dispatch);
  assert.equal(declared.status, 413);
  const stream = new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode(big)); c.close(); } });
  const streamed = await handleMcp(new Request("https://fixture.test/mcp", { method: "POST", headers: { "content-type": "application/json" }, body: stream, duplex: "half" }), dispatch);
  assert.equal(streamed.status, 413);
});

test("GET, DELETE and OPTIONS on /mcp", async () => {
  const { dispatch } = stubDispatch();
  for (const method of ["GET", "DELETE", "PUT"]) {
    const res = await handleMcp(new Request("https://fixture.test/mcp", { method }), dispatch);
    assert.equal(res.status, 405);
    assert.equal(res.headers.get("allow"), "POST, OPTIONS");
  }
  const pre = await handleMcp(new Request("https://fixture.test/mcp", { method: "OPTIONS" }), dispatch);
  assert.equal(pre.status, 204);
  assert.match(pre.headers.get("access-control-allow-headers"), /mcp-protocol-version/);
});

test("search maps to /api/search, drops facets and returns structured content", async () => {
  const { result, calls } = await call("search_foipop_records", { q: "hospital", organization: "HEA, Health", limit: 5 }, {
    "/api/search": { query: "hospital", results: [{ record_id: "a1" }], has_more: false, facets: { big: 1 } },
  });
  assert.deepEqual(calls, ["/api/search?q=hospital&organization=HEA%2C+Health&sort=newest&limit=5&offset=0"]);
  assert.equal(result.isError, false);
  assert.equal(result.structuredContent.facets, undefined);
  assert.deepEqual(JSON.parse(result.content[0].text), result.structuredContent);
});

test("search passes release-date filters through to /api/search", async () => {
  const { calls } = await call("search_foipop_records", { q: "x", from: "2024-01-01", to: "2024-06-30" }, {
    "/api/search": { results: [], has_more: false },
  });
  assert.deepEqual(calls, ["/api/search?q=x&sort=newest&from=2024-01-01&to=2024-06-30&limit=10&offset=0"]);
  const bad = await call("search_foipop_records", { year: "24" }, {});
  assert.equal(bad.result.isError, true);
  assert.deepEqual(bad.calls, []);
});

test("argument validation rejects bad input as a tool error without dispatching", async () => {
  const bad = [
    ["search_foipop_records", { q: "x", extra: 1 }, /unknown argument: extra/],
    ["search_foipop_records", { limit: 26 }, /limit must be between 1 and 25/],
    ["search_foipop_records", { limit: "5" }, /limit must be an integer/],
    ["search_foipop_records", { offset: 1.5 }, /offset must be an integer/],
    ["search_foipop_records", { sort: "relevance" }, /sort must be one of/],
    ["search_foipop_records", { q: "x".repeat(201) }, /longer than 200/],
    ["get_foipop_record", {}, /missing required argument: record_id/],
    ["get_foipop_record", { record_id: "../../etc/passwd" }, /record_id does not match/],
    ["get_foipop_record", { record_id: "abc?x=1" }, /record_id does not match/],
    ["get_foipop_dataset", { dataset_id: "a/b" }, /dataset_id does not match/],
    ["list_foipop_datasets", { year: "20x1" }, /year does not match/],
    ["get_transparency_observatory", { section: "slice" }, /requires slice_key/],
    ["get_transparency_observatory", { slice_key: "all" }, /only valid with section=slice/],
    ["get_transparency_observatory", { section: "slice", slice_key: "term:<x>" }, /slice_key does not match/],
  ];
  for (const [name, args, pattern] of bad) {
    const { result, calls } = await call(name, args, { "/api/transparency": { slices: {} } });
    assert.equal(result.isError, true, `${name} ${JSON.stringify(args)}`);
    assert.match(JSON.parse(result.content[0].text).error, pattern);
    assert.deepEqual(calls, []);
  }
});

test("record text is chunked with a continuation offset", async () => {
  const text = "abcdefghij".repeat(300);
  const routes = { "/api/records/r1": { record_id: "r1", official_pdf_url: "https://x/r1.pdf" }, "/records/r1.txt": text };
  const first = await call("get_foipop_record", { record_id: "r1", format: "text", max_chars: 1000 }, routes);
  const d = first.result.structuredContent;
  assert.deepEqual(first.calls, ["/api/records/r1", "/records/r1.txt"]);
  assert.equal(d.text.length, 1000);
  assert.equal(d.truncated, true);
  assert.equal(d.next_text_offset, 1000);
  assert.equal(d.text_length, null); // the stream was not read past the window
  assert.equal(d.official_pdf_url, "https://x/r1.pdf");
  const last = (await call("get_foipop_record", { record_id: "r1", format: "text", text_offset: 2500, max_chars: 1000 }, routes)).result.structuredContent;
  assert.equal(last.text.length, 500);
  assert.equal(last.truncated, false);
  assert.equal(last.next_text_offset, null);
  assert.equal(last.text_length, 3000);
  assert.equal(last.text, text.slice(2500));
  const past = (await call("get_foipop_record", { record_id: "r1", format: "text", text_offset: 9000, max_chars: 1000 }, routes)).result.structuredContent;
  assert.deepEqual([past.text, past.text_offset, past.text_length, past.truncated], ["", 3000, 3000, false]);
  const summary = await call("get_foipop_record", { record_id: "r1" }, routes);
  assert.deepEqual(summary.calls, ["/api/records/r1"]);
});

test("upstream 404 and unavailable catalogue become tool errors", async () => {
  const missing = await call("get_foipop_record", { record_id: "zzzz-zzzz" }, {});
  assert.equal(missing.result.isError, true);
  assert.equal(JSON.parse(missing.result.content[0].text).error, "not_found");
  const down = await call("list_foipop_datasets", {}, { "/api/datasets": { available: false, results: [] } });
  assert.equal(JSON.parse(down.result.content[0].text).error, "dataset_catalog_unavailable");
});

test("dataset rows are capped and oversized results refused", async () => {
  const rows = Array.from({ length: 300 }, (_, i) => [String(i)]);
  const capped = (await call("get_foipop_dataset", { dataset_id: "ab-cd-p0001", max_rows: 10 }, { "/datasets/ab-cd-p0001.json": { headers: ["n"], rows } })).result.structuredContent;
  assert.equal(capped.rows.length, 10);
  assert.equal(capped.row_count, 300);
  assert.equal(capped.truncated, true);
  const huge = Array.from({ length: 500 }, () => ["y".repeat(1000)]);
  const refused = await call("get_foipop_dataset", { dataset_id: "ab-cd-p0001", max_rows: 500 }, { "/datasets/ab-cd-p0001.json": { headers: ["n"], rows: huge } });
  assert.equal(refused.result.isError, true);
  assert.equal(JSON.parse(refused.result.content[0].text).error, "result_too_large");
});

test("transparency sections slice the observatory payload", async () => {
  const obs = { generated_at: "g", summary: { records: 1 }, by_year: [1], by_term: [2], by_department: [3], slices: { all: { ministers: [4] }, "year:2023": { ministers: [5] } } };
  const overview = (await call("get_transparency_observatory", {}, { "/api/transparency": obs })).result.structuredContent;
  assert.deepEqual(overview.slice_keys, ["all", "year:2023"]);
  assert.equal(overview.slices, undefined);
  const slice = (await call("get_transparency_observatory", { section: "slice", slice_key: "year:2023" }, { "/api/transparency": obs })).result.structuredContent;
  assert.deepEqual(slice.ministers, [5]);
  const dept = (await call("get_transparency_observatory", { section: "by_department" }, { "/api/transparency": obs })).result.structuredContent;
  assert.deepEqual(dept.by_department, [3]);
  const nope = await call("get_transparency_observatory", { section: "slice", slice_key: "year:1900" }, { "/api/transparency": obs });
  assert.equal(JSON.parse(nope.result.content[0].text).error, "slice_not_found");
});

const workerEnv = { SITE_TITLE: "t", PUBLIC_BASE_URL: "https://fixture.test", DB: {}, PUBLIC_OBJECTS: { async get() { return null; } } };

test("worker routes /mcp before the GET/HEAD guard and keeps other POSTs at 405", async () => {
  const res = await worker.fetch(post(rpc("tools/list")), workerEnv);
  assert.equal(res.status, 200);
  assert.equal((await res.json()).result.tools.length, 5);
  const blocked = await worker.fetch(new Request("https://fixture.test/api/search", { method: "POST", body: "{}" }), workerEnv);
  assert.equal(blocked.status, 405);
  assert.equal(blocked.headers.get("allow"), "GET, HEAD, OPTIONS");
  assert.equal(blocked.headers.get("access-control-allow-origin"), "*");
  const page = await worker.fetch(new Request("https://fixture.test/records", { method: "POST", body: "{}" }), workerEnv);
  assert.equal(page.status, 405);
  assert.equal(page.headers.get("allow"), "GET, HEAD");
  assert.equal(page.headers.get("access-control-allow-origin"), null);
});

test("machine-readable routes answer CORS preflight; HTML pages do not", async () => {
  for (const path of ["/api/search", "/api/records/ab-cd", "/records/ab-cd.json", "/records/ab-cd.txt", "/records/ab-cd/provenance.json", "/records/facets.json", "/datasets/x-p0001.csv", "/datasets/download/all-clean.zip", "/openapi.json", "/transparency/by-year.csv", "/llms.txt"]) {
    assert.equal(isCorsPath(path), true, path);
  }
  for (const path of ["/", "/records/ab-cd", "/developers", "/theme", "/datasets", "/transparency", "/mcp"]) {
    assert.equal(isCorsPath(path), false, path);
  }
  const pre = await worker.fetch(new Request("https://fixture.test/api/search", { method: "OPTIONS" }), workerEnv);
  assert.equal(pre.status, 204);
  assert.equal(pre.headers.get("access-control-allow-origin"), "*");
  const html = await worker.fetch(new Request("https://fixture.test/developers", { method: "OPTIONS" }), workerEnv);
  assert.equal(html.status, 405);
});

test("a tool call goes through the worker's own GET path with CORS on the JSON route", async () => {
  const res = await worker.fetch(post(rpc("tools/call", { name: "get_foipop_dataset", arguments: { dataset_id: "no-such-p0001" } })), workerEnv);
  const body = await res.json();
  assert.equal(body.result.isError, true);
  const direct = await worker.fetch(new Request("https://fixture.test/datasets/download/all-clean.zip"), workerEnv);
  assert.equal(direct.headers.get("access-control-allow-origin"), "*");
});

test("review #122: gzip bodies are decoded and text is windowed across stream chunks", async () => {
  const text = "\u00e9t\u00e9 ".repeat(5000);
  const gzip = (str) => new Response(new Blob([str]).stream().pipeThrough(new CompressionStream("gzip")));
  const calls = [];
  const dispatch = async (path) => {
    calls.push(path);
    const body = path === "/records/r1.txt" ? text : JSON.stringify({ record_id: "r1" });
    const ct = path.endsWith(".txt") ? "text/plain; charset=utf-8" : "application/json";
    return new Response((await gzip(body)).body, { status: 200, headers: { "content-type": ct, "content-encoding": "gzip" } });
  };
  const res = await handleMcp(post(rpc("tools/call", { name: "get_foipop_record", arguments: { record_id: "r1", format: "text", text_offset: 7, max_chars: 1000 } })), dispatch);
  const d = (await res.json()).result.structuredContent;
  assert.equal(d.record_id, "r1");
  assert.equal(d.text, text.slice(7, 1007));
  assert.equal(d.next_text_offset, 1007);
});

test("review #122: gzip magic split across 1-byte chunks is still decoded", async () => {
  const text = Array.from({ length: 40000 }, (_, k) => ((k * 2654435761) >>> 0).toString(36)).join(" ");
  const gz = new Uint8Array(await new Response(new Blob([text]).stream().pipeThrough(new CompressionStream("gzip"))).arrayBuffer());
  const dispatch = async (path) => {
    if (!path.endsWith(".txt")) return new Response(JSON.stringify({ record_id: "r1" }), { status: 200, headers: { "content-type": "application/json" } });
    let i = 0;
    const body = new ReadableStream({
      pull(c) {
        if (i >= gz.length) return c.close();
        const n = i < 2 ? 1 : 64; // magic bytes arrive one per chunk
        c.enqueue(gz.slice(i, i + n)); i += n;
      },
    }, { highWaterMark: 0 });
    return new Response(body, { status: 200, headers: { "content-type": "text/plain; charset=utf-8", "content-encoding": "gzip" } });
  };
  const res = await handleMcp(post(rpc("tools/call", { name: "get_foipop_record", arguments: { record_id: "r1", format: "text", text_offset: 5, max_chars: 1000 } })), dispatch);
  const d = (await res.json()).result.structuredContent;
  assert.equal(d.text, text.slice(5, 1005));
});

test("review #122: a text window stops reading the record and cancels its body", async () => {
  // Node's DecompressionStream buffers its whole input, so read-ahead is checked on the identity
  // path (what dispatch asks for); workerd's gzip stream is incremental.
  const big = new TextEncoder().encode("x".repeat(500000));
  let served = 0;
  let cancelled = false;
  const dispatch = async (path) => {
    if (!path.endsWith(".txt")) return new Response(JSON.stringify({ record_id: "r1" }), { status: 200, headers: { "content-type": "application/json" } });
    const body = new ReadableStream({
      pull(c) { if (served >= big.length) return c.close(); c.enqueue(big.slice(served, served + 256)); served += 256; },
      cancel() { cancelled = true; },
    }, { highWaterMark: 0 });
    return new Response(body, { status: 200, headers: { "content-type": "text/plain; charset=utf-8" } });
  };
  const res = await handleMcp(post(rpc("tools/call", { name: "get_foipop_record", arguments: { record_id: "r1", format: "text", max_chars: 1000 } })), dispatch);
  const d = (await res.json()).result.structuredContent;
  assert.equal(d.text.length, 1000);
  assert.equal(d.truncated, true);
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(cancelled, true);
  assert.ok(served < 16384, `read ${served} bytes for a 1000-character window`);
});

test("review #122: null required args and prototype keys are rejected before dispatch", async () => {
  for (const [name, args] of [
    ["get_foipop_record", { record_id: null }],
    ["get_foipop_dataset", { dataset_id: null }],
    ["search_foipop_records", { toString: "x" }],
    ["search_foipop_records", { constructor: 1 }],
    ["get_transparency_observatory", { section: "slice", slice_key: null }],
  ]) {
    const { result, calls } = await call(name, args, {});
    assert.equal(result.isError, true, `${name} ${JSON.stringify(args)}`);
    assert.deepEqual(calls, [], `${name} must not dispatch`);
  }
});
