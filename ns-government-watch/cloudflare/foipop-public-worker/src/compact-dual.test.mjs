import assert from "node:assert/strict";
import { test } from "node:test";
import { DatabaseSync } from "node:sqlite";
import { readFileSync, mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { join, relative } from "node:path";
import { execFileSync } from "node:child_process";
import { tmpdir } from "node:os";
import http from "node:http";
import { gunzipSync } from "node:zlib";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import { build } from "esbuild";
import { fixture, hash, insert, addRelease, addReceipt, layoutRecord, POINTER_SQL, pointerArgs } from "./compact-fixture.mjs";
import { canonicalJson } from "./compact-integrity.ts";
import { candidateEnv, BANNER_CSS, BANNER_CSS_SHA256 } from "./compact-dual.ts";
import { createHash } from "node:crypto";
import { readyRelease } from "./compact-integrity.ts";

const testOutput = () => {
  const root = process.env.FOIPOP_TEST_OUTPUT;
  if (root) mkdirSync(root, { recursive: true });
  const output = mkdtempSync(join(root ?? tmpdir(), "miniflare-"));
  if (!root) process.once("exit", () => rmSync(output, { recursive: true, force: true }));
  return output;
};

async function copyDatabase(source, target, { skip = [] } = {}) {
  // Parse DDL with SQLite, not split(';'): triggers contain internal semicolons.
  const wanted = (row) => !skip.includes(row.name) && !skip.includes(row.tbl_name);
  for (const row of source.prepare("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL AND name NOT LIKE 'record_search_fts_%' ORDER BY rowid").all())
    if (wanted(row)) await target.prepare(row.sql).run();
  for (const row of source.prepare("SELECT name, tbl_name, sql FROM sqlite_master WHERE type IN ('index','trigger','view') AND sql IS NOT NULL ORDER BY rowid").all())
    if (wanted(row)) await target.prepare(row.sql).run();
  const order = ["site_schema_info", "public_releases", "record_search_sets", "records", "release_records", "release_membership", "release_layouts", "record_search_segments", "record_facets", "public_release_leases", "public_release_receipts", "public_release_verifications", "public_release_state", "documents"].filter((t) => !skip.includes(t));
  for (const table of order) {
    if (!source.prepare("SELECT 1 FROM sqlite_master WHERE name=?").get(table)) continue;
    // Copy layout rows in publish order (ancestor levels first), as an import would.
    const order = table === "release_layouts" ? " ORDER BY json_array_length(membership_lineage_json), membership_change_count = 0" : "";
    for (const row of source.prepare(`SELECT * FROM ${table}${order}`).all()) {
      const columns = Object.keys(row);
      await target.prepare(`INSERT INTO ${table} (${columns.join(',')}) VALUES (${columns.map(() => '?').join(',')})`).bind(...Object.values(row)).run();
    }
  }
}

test("candidate binding adapter only reads release-scoped keys", async () => {
  const calls = [];
  const env = candidateEnv({ COMPACT_CANDIDATE: {}, PUBLIC_OBJECTS: {
    get: async key => calls.push(key), head: async key => calls.push(key)
  } }, "candidate-1");
  await env.PUBLIC_OBJECTS.get(`objects/sha256/${'a'.repeat(64)}`);
  assert.equal(calls[0], `releases/candidate-1/objects/sha256/${'a'.repeat(64)}`);
  assert.throws(() => env.PUBLIC_OBJECTS.get("releases/legacy/release-sentinel.json"), /outside_release/);
  assert.throws(() => env.PUBLIC_OBJECTS.head("objects/sha256/../../legacy"), /outside_release/);
  assert.equal(env.PUBLIC_OBJECTS.put, undefined);
  // No configured-release fallback: a missing release cannot silently pin the old one (P2-4).
  assert.throws(() => candidateEnv({ COMPACT_CANDIDATE: {}, COMPACT_RELEASE_ID: "candidate-1", PUBLIC_OBJECTS: {} }), /candidate_unconfigured/);
});

test("dual serving on real local workerd/D1/R2 retains legacy discovery and routes", async t => {
  const output = testOutput();
  const f = fixture();
  const legacy = new DatabaseSync(":memory:");
  legacy.exec(readFileSync(new URL("../../../schema/public_d1.sql", import.meta.url), "utf8"));
  legacy.exec("UPDATE site_schema_info SET schema_value='0.6.0' WHERE schema_key='public_d1_schema_version'");
  const insert = (table, row) => legacy.prepare(`INSERT INTO ${table} (${Object.keys(row).join(',')}) VALUES (${Object.keys(row).map(() => '?').join(',')})`).run(...Object.values(row));
  const legacyManifestBase = { manifest_version: "1.2", release_id: "legacy-unchanged", canonical_database: { sha256: hash("legacy-db") }, schema: { sha256: hash("legacy-schema") }, sealed_payload_sha256: hash("legacy-seal") };
  const legacyManifest = { ...legacyManifestBase, manifest_sha256: hash(canonicalJson(legacyManifestBase)) };
  insert("public_releases", { release_id: "legacy-unchanged", canonical_database_sha256: hash("legacy-db"), schema_sha256: hash("legacy-schema"), sealed_payload_sha256: hash("legacy-seal"), manifest_sha256: legacyManifest.manifest_sha256, manifest_json: canonicalJson(legacyManifest), status: "active", created_at: "2026-01-01T00:00:00Z" });
  insert("public_release_receipts", { receipt_id: "legacy-receipt", release_id: "legacy-unchanged", prior_release_id: null, worker_deployment_id: "legacy-worker", sealed_payload_sha256: hash("legacy-seal"), action: "activate", created_at: "2026-01-01T00:01:00Z", deployment_evidence_sha256: hash("legacy-evidence"), verification_sha256: hash("legacy-verification"), prior_receipt_sha256: null, receipt_sha256: hash("legacy-receipt"), raw_json: "{}" });
  insert("public_release_state", { state_key: 1, active_release_id: "legacy-unchanged", prior_release_id: null, worker_deployment_id: "legacy-worker", activation_receipt_id: "legacy-receipt", activated_at: "2026-01-01T00:01:00Z" });
  for (const id of ["old-1", "old-2", "asset-1"]) legacy.prepare(`INSERT INTO documents
    (document_id,source_family,asset_id,title,source_type,canonical_route,created_at,updated_at,official_pdf_url)
    VALUES (?,'foipop',?,?,'foipop',?,'2026-01-01','2026-01-01','https://example.test/legacy.pdf')`)
    .run(id, id, `Legacy needle ${id}`, `/records/${id}`);
  const compiled = await build({ entryPoints: [new URL("./index.ts", import.meta.url).pathname], bundle: true, write: false, format: "esm", target: "es2022" });
  const mf = new Miniflare({ ...convertV4MiniflareOptions({ modules: true, script: compiled.outputFiles[0].text,
    compatibilityDate: "2026-07-04", bindings: { SITE_TITLE: "Synthetic FOIPOP", PUBLIC_BASE_URL: "https://fixture.test",
      PUBLIC_RELEASE_ID: "legacy-unchanged", PUBLIC_SERVING_MODE: "dual", COMPACT_RELEASE_ID: f.releaseId },
    d1Databases: ["DB", "COMPACT_CANDIDATE"], r2Buckets: ["PUBLIC_OBJECTS"] }),
    resourcePersistencePath: join(output, "state"), resourceTmpPath: join(output, "scratch"), telemetry: { enabled: false } });
  try {
    const db = await mf.getD1Database("DB"), candidate = await mf.getD1Database("COMPACT_CANDIDATE");
    await copyDatabase(legacy, db); await copyDatabase(f.db, candidate);
    const bucket = await mf.getR2Bucket("PUBLIC_OBJECTS");
    await bucket.put("releases/legacy-unchanged/release-sentinel.json", canonicalJson({ canonical_database_sha256: hash("legacy-db"), schema_sha256: hash("legacy-schema"), sealed_payload_sha256: hash("legacy-seal"), manifest_sha256: legacyManifest.manifest_sha256, release_id: "legacy-unchanged" }) + "\n");
    for (const [key, o] of f.objects) await bucket.put(key.startsWith("objects/") ? `releases/${f.releaseId}/${key}` : key, o.bytes, {
      sha256: o.sha256, customMetadata: { sha256: o.sha256 }, httpMetadata: { contentType: o.content_type,
        ...(o.content_encoding === "identity" ? {} : { contentEncoding: o.content_encoding }) }
    });
    for (const id of ["old-1", "old-2", "asset-1"]) await bucket.put(`records/${id}/index.html`, `<html><body>Legacy body ${id}</body></html>`, { httpMetadata: { contentType: "text/html; charset=utf-8" } });
    const get = (path, options) => mf.dispatchFetch(`https://fixture.test${path}`, options);
    await t.test("members use compact and a visible preview notice; others remain legacy", async () => {
      const compact = await get("/records/asset-1", { headers: { "accept-encoding": "gzip" } });
      assert.equal(compact.status, 200);
      assert.equal(compact.headers.get("x-foipop-preview"), "compact");
      assert.equal(compact.headers.get("etag"), null, "rewritten HTML has no artifact ETag");
      assert.match(await compact.text(), /New reader/);
      assert.equal((await get("/records/%61sset-1")).headers.get("x-foipop-preview"), "compact");
      assert.equal((await get("/records/asset-1.md")).status, 404);
      const health = await (await get("/health")).json();
      assert.equal(health.ok, true); assert.equal(health.schemaVersion, "0.6.0");
      assert.equal(health.compact_preview.available, true);
      assert.match(await (await get("/records/old-1")).text(), /Legacy needle old-1/);
      const newRecord = await get("/records/shell-2");
      assert.equal(newRecord.status, 200); assert.equal(newRecord.headers.get("x-foipop-preview"), "compact");
      assert.match(await newRecord.text(), /source.pdf/);
      assert.equal((await get("/records/not-known")).status, 404);
      const head = await get("/records/asset-1", { method: "HEAD" });
      assert.equal(head.status, 200); assert.equal(await head.text(), "");
      assert.equal((await get("/records/asset-1", { method: "POST" })).status, 405);
    });
    await t.test("dataset downloads run through the compact candidate binding in dual mode", async () => {
      const csv = await get("/records/asset-1/datasets/ds-fixture.csv", { headers: { "accept-encoding": "identity" } });
      assert.equal(csv.status, 200);
      assert.equal(csv.headers.get("x-foipop-preview"), "compact");
      assert.equal(csv.headers.get("cache-control"), "private, no-store");
      assert.equal(csv.headers.get("x-content-type-options"), "nosniff");
      assert.equal(csv.headers.get("x-foipop-dataset-id"), "ds-fixture");
      assert.equal(csv.headers.get("content-disposition"), 'attachment; filename="ds-fixture.csv"');
      assert.equal(await csv.text(), f.datasetCsv.toString());
      const wide = await get("/records/asset-1/datasets/ds-fixture.wide.csv");
      assert.equal(wide.status, 200); assert.equal(await wide.text(), f.datasetWideCsv.toString());
      const json = await get("/api/records/asset-1/datasets/ds-fixture.json");
      assert.equal(json.status, 200); assert.equal(json.headers.get("x-foipop-preview"), "compact");
      assert.equal(await json.text(), f.datasetJson.toString());
      const pinned = await get(`/records/asset-1/datasets/ds-fixture/${f.dataset.revision}.csv`);
      assert.equal(pinned.status, 200); assert.equal(await pinned.text(), f.datasetCsv.toString());
      // The table page is an HTML reader page: preview headers and banner, not a download.
      const page = await get(`/records/asset-1/datasets/ds-fixture/${f.dataset.revision}`);
      assert.equal(page.status, 200); assert.equal(page.headers.get("x-foipop-preview"), "compact");
      assert.equal(page.headers.get("content-disposition"), null);
      const pageBody = await page.text();
      assert.match(pageBody, /<h1>Table, PDF page 3<\/h1>/); assert.match(pageBody, /preview-banner/);
      // Absent dataset, wrong revision and traversal stay 404 and never fall back to legacy.
      assert.equal((await get("/records/shell-2/datasets/ds-fixture.csv")).status, 404);
      assert.equal((await get(`/records/asset-1/datasets/ds-fixture/${hash("wrong")}.csv`)).status, 404);
      assert.equal((await get("/records/asset-1/datasets/%2e%2e/x.csv")).status, 404);
      assert.equal((await get("/records/old-1/datasets/ds-fixture.csv")).status, 404, "a legacy-only record has no dataset route");
      assert.equal((await get("/records/asset-1")).headers.get("x-foipop-preview"), "compact");
    });
    await t.test("over real HTTP, identity clients (wget, scripts) get identity dataset bytes", async () => {
      // workerd rewrites the request Accept-Encoding to "br, gzip" before the Worker runs;
      // dispatchFetch also decodes gzip itself, so only a raw HTTP client sees the bytes.
      const base = await mf.ready;
      const raw = (path, headers) => new Promise((resolve, reject) => {
        http.get(new URL(path, base), { headers }, (response) => {
          const chunks = []; response.on("data", (c) => chunks.push(c));
          response.on("end", () => resolve({ status: response.statusCode, headers: response.headers, body: Buffer.concat(chunks) }));
        }).on("error", reject);
      });
      for (const [path, expected] of [["/records/asset-1/datasets/ds-fixture.csv", f.datasetCsv],
        ["/records/asset-1/datasets/ds-fixture.wide.csv", f.datasetWideCsv],
        ["/api/records/asset-1/datasets/ds-fixture.json", f.datasetJson]]) {
        for (const headers of [{ "accept-encoding": "identity" }, {}]) {
          const response = await raw(path, headers);
          assert.equal(response.status, 200, `${path} ${JSON.stringify(headers)}`);
          assert.equal(response.headers["content-encoding"], undefined, `${path} ${JSON.stringify(headers)}`);
          assert.deepEqual(response.body, Buffer.from(expected), `${path} ${JSON.stringify(headers)}`);
        }
        // Dual mode negotiates identity upstream for every member route, so a gzip client
        // gets either identity or a correct gzip stream; never mislabelled bytes.
        const zipped = await raw(path, { "accept-encoding": "gzip" });
        const decoded = zipped.headers["content-encoding"] === "gzip" ? gunzipSync(zipped.body) : zipped.body;
        assert.deepEqual(decoded, Buffer.from(expected), path);
      }
      // The explicit preview still negotiates identity upstream and rewrites the HTML.
      const preview = await raw("/compact-preview/records/asset-1", { "accept-encoding": "gzip" });
      assert.equal(preview.status, 200);
      const text = preview.headers["content-encoding"] === "gzip" ? gunzipSync(preview.body).toString() : preview.body.toString();
      assert.match(text, /preview-banner/);
      // The injected <style> is allowed by its exact hash; style-src stays 'self' otherwise.
      assert.equal(BANNER_CSS_SHA256, "sha256-" + createHash("sha256").update(BANNER_CSS, "utf8").digest("base64"));
      const csp = preview.headers["content-security-policy"];
      assert.match(csp, new RegExp(`style-src 'self' '${BANNER_CSS_SHA256.replace(/[+/=]/g, "\\$&")}'`));
      assert.doesNotMatch(csp, /unsafe-inline/);
    });
    await t.test("browse and search preserve every old result with independent preview pagination", async () => {
      const body = await (await get("/records?limit=2&compact_limit=1")).text();
      assert.match(body, /New reader/); assert.match(body, /Legacy needle/);
      assert.ok(body.indexOf("New reader") < body.indexOf("Legacy needle"), "site identity/search and the new-reader panel precede legacy results");
      assert.match(body, /id="new-reader-results"/); assert.match(body, /id="catalogue-results"/);
      assert.match(body, /compact_offset=1/);
      // One page, one h1, one search form; the new-reader group replaces the marker in place.
      assert.equal((body.match(/<h1[ >]/g) || []).length, 1);
      assert.equal((body.match(/role="search"/g) || []).length, 1);
      assert.doesNotMatch(body, /id="results-start"/);
      assert.ok(body.indexOf('class="brand"') < body.indexOf('role="search"') && body.indexOf('role="search"') < body.indexOf('id="new-reader-results"'));
      assert.match(body, /<h2 id="results">In the main catalogue<\/h2>/);
      const visible = body.replace(/<style>[\s\S]*?<\/style>/g, "").replace(/<[^>]+>/g, " ");
      assert.doesNotMatch(visible, /OCR|facet|compact|residual|extraction/i);
      const record = await (await get("/records/asset-1")).text();
      if (record.includes('class="site-header')) assert.ok(record.indexOf('class="preview-banner"') > record.indexOf('class="site-header'), "banner follows site identity");
      const first = await (await get("/api/search?q=needle&limit=2")).json();
      const second = await (await get("/api/search?q=needle&limit=2&offset=2")).json();
      assert.deepEqual([...first.results, ...second.results].map(r => r.asset_id), ["asset-1", "old-1", "old-2"]);
      const compact = await (await get("/api/search?q=tailneedle")).json();
      assert.deepEqual(compact.compact_preview.results.map(r => r.record_id), ["asset-1"]);
      assert.deepEqual(compact.results, []);
      assert.equal((await get("/compact-preview/health")).status, 200);
    });
    await t.test("F05: main-catalogue records that open in the new reader are marked, in HTML and the API", async () => {
      const body = await (await get("/records?q=needle")).text();
      const card = (id) => new RegExp(`<li class="result" data-record-id="${id}">[\\s\\S]*?</li>`).exec(body)[0];
      assert.match(card("asset-1"), /<p class="also-new">Opens in the new reader<\/p>/);
      assert.doesNotMatch(card("old-1"), /also-new/);
      assert.match(body, /Records marked .Opens in the new reader. use the new reading page/);
      const api = await (await get("/api/search?q=needle")).json();
      assert.deepEqual(api.results.map(r => [r.asset_id, r.in_new_reader]), [["asset-1", true], ["old-1", false], ["old-2", false]]);
      assert.equal(api.result_unit, "passage");
      assert.equal(api.compact_preview.result_unit, "record");
      assert.equal(api.compact_preview.search_scope, "full_text_and_metadata");
    });
    await t.test("F05: a request the main catalogue rejects returns no preview results beside the error", async () => {
      const response = await get("/api/search");
      assert.equal(response.status, 400);
      const payload = await response.json();
      assert.equal(payload.error, "query_or_filter_required");
      assert.equal(payload.compact_preview.skipped, "main_catalogue_rejected_request");
      assert.equal(payload.compact_preview.results, undefined);
    });
    await t.test("F05: new-reader API pages carry next/previous URLs on compact_offset", async () => {
      const first = await (await get("/api/search?organization=Health&compact_limit=1")).json();
      assert.equal(first.compact_preview.has_more, true);
      const next = new URL(first.compact_preview.next_url, "https://fixture.test");
      assert.equal(next.searchParams.get("compact_offset"), "1");
      assert.equal(next.searchParams.get("compact_limit"), "1");
      const second = await (await get(first.compact_preview.next_url)).json();
      assert.equal(second.compact_preview.has_more, false);
      assert.equal(second.compact_preview.next_url, null);
      assert.notDeepEqual(second.compact_preview.results.map(r => r.record_id), first.compact_preview.results.map(r => r.record_id));
    });
    await t.test("F03/F07: requester type is a main-catalogue filter; the new reader says it cannot apply it", async () => {
      const body = await (await get("/records?source_type=foipop")).text();
      assert.match(body, /data-compact-unsupported="source_type"/);
      assert.match(body, /The new reader has no requester type/);
      assert.match(body, /Legacy needle/);
      const api = await get("/api/search?q=needle&source_type=foipop");
      assert.equal(api.status, 200);
      const payload = await api.json();
      assert.deepEqual(payload.compact_preview.error, { type: "unsupported_filter", panel: "compact", code: "requester_type_unavailable", filter: "source_type" });
      assert.deepEqual(payload.compact_preview.results, []);
      assert.equal(payload.results.length, 3);
    });
    await t.test("F03: main-catalogue paging keeps the new reader's offset and vice versa", async () => {
      const body = await (await get("/records?limit=1&compact_limit=1&compact_offset=1")).text();
      const href = (rel, label) => new URL(new RegExp(`<a rel="${rel}" href="([^"]+)">${label}`).exec(body)[1].replace(/&amp;/g, "&"), "https://fixture.test").searchParams;
      const legacyNext = href("next", "Next results");
      assert.equal(legacyNext.get("compact_offset"), "1"); assert.equal(legacyNext.get("offset"), "1");
      const compactPrev = href("prev", "Previous new-reader records");
      assert.equal(compactPrev.get("compact_offset"), "0"); assert.equal(compactPrev.get("limit"), "1");
    });
    await t.test("F03: the explicit preview catalogue keeps its form and paging under /compact-preview", async () => {
      const response = await get("/compact-preview/records?limit=1");
      const body = await response.text();
      assert.match(body, /<form class="search-form" role="search" method="get" action="\/compact-preview\/records">/);
      assert.match(body, /<a class="button button--quiet" rel="next" data-step="1" href="\/compact-preview\/records\?limit=1&amp;offset=1">/);
      assert.doesNotMatch(body, /href="\/records\?(?:limit|offset)/);
      assert.doesNotMatch(response.headers.get("content-security-policy"), /unsafe-inline/);
      assert.doesNotMatch(body, /<style|style="/, "no inline styles under the strict CSP");
    });
    await t.test("F07: new-reader facets are offered as links that reset only its paging", async () => {
      const body = await (await get("/records?compact_offset=1&offset=1")).text();
      const panel = body.slice(body.indexOf('id="new-reader-results"'), body.indexOf('id="catalogue-results"'));
      assert.match(panel, /<details class="facet-links"><summary>Filter by redactions, exemptions, tables, charts or reading quality<\/summary>/);
      const link = /<a href="(\/records\?[^"]*ocr_quality=uncertain[^"]*)"/.exec(panel)[1].replace(/&amp;/g, "&");
      const params = new URL(link, "https://fixture.test").searchParams;
      assert.equal(params.get("compact_offset"), null); assert.equal(params.get("offset"), "1");
      const filtered = await (await get(link)).text();
      assert.match(filtered, /<details class="facet-links" open>/);
      assert.match(filtered, /aria-current="true">uncertain \(2\)/);
      assert.match(filtered, /The main catalogue cannot filter by reading quality/);
    });
    await t.test("F14: new-reader cards link their department to a scoped search in the same population", async () => {
      const body = await (await get("/records")).text();
      assert.match(body, /<a class="scope-link" href="\/records\?organization=Health"/);
      const preview = await (await get("/compact-preview/records")).text();
      assert.match(preview, /<a class="scope-link" href="\/compact-preview\/records\?organization=Health"/);
    });
    await t.test("F06: the new reader orders by publication date in both directions", async () => {
      await candidate.prepare("UPDATE records SET published_date='2020-05-01' WHERE record_id='shell-2'").run();
      try {
        const order = async (sort) => (await (await get(`/api/search?organization=Health${sort}`)).json()).compact_preview.results.map(r => r.record_id);
        assert.deepEqual(await order(""), ["asset-1", "shell-2"]);
        assert.deepEqual(await order("&sort=oldest"), ["shell-2", "asset-1"]);
        const body = await (await get("/records?sort=oldest")).text();
        const panel = body.slice(body.indexOf('id="new-reader-results"'), body.indexOf('id="catalogue-results"'));
        assert.ok(panel.indexOf("/records/shell-2") < panel.indexOf("/records/asset-1"), "oldest first in the HTML panel");
        assert.match(panel, /sorted by release date, oldest first/);
      } finally { await candidate.prepare("UPDATE records SET published_date='2026-01-01' WHERE record_id='shell-2'").run(); }
    });
    for (const [query, code] of [
      ["redaction_presence=absent", "invalid_facet_value"],
      ["redaction_presence=nonsense", "invalid_facet_value"],
      ["exemption=99(9)", "invalid_facet_value"],
      ["has_tables=yes", "invalid_facet_value"],
      ["has_visuals=0", "invalid_facet_value"],
      ["compact_limit=oops", "invalid_pagination"],
      ["compact_offset=-1", "invalid_pagination"],
    ]) await t.test(`compact query validation is not a preview outage: ${query}`, async () => {
      const response = await get(`/api/search?q=needle&${query}`);
      assert.equal(response.status, 400);
      const payload = await response.json();
      assert.equal(payload.compact_preview.available, true);
      assert.deepEqual(payload.compact_preview.error, { type: "invalid_query", panel: "compact", code });
      assert.deepEqual(payload.results.map(r => r.asset_id), ["asset-1", "old-1", "old-2"]);
      const html = await get(`/records?${query}`);
      assert.equal(html.status, 400);
      const body = await html.text();
      assert.match(body, new RegExp(`data-compact-error="${code}"`));
      assert.doesNotMatch(body, /preview is unavailable/);
      assert.match(body, /Legacy needle/);
      const head = await get(`/api/search?${query}`, { method: "HEAD" });
      assert.equal(head.status, 400); assert.equal(await head.text(), "");
    });
    await t.test("known missing compact artifact serves its source shell, not another store's body", async () => {
      const key = `releases/${f.releaseId}/${f.manifest.formats.html[0].object_key}`;
      const saved = f.objects.get(f.manifest.formats.html[0].object_key);
      await bucket.delete(key);
      const body = await (await get("/records/asset-1")).text();
      assert.match(body, /The text of this record is not available right now/); assert.match(body, /source.pdf/);
      assert.doesNotMatch(body, /Legacy body asset-1/);
      await bucket.put(key, saved.bytes, { customMetadata: { sha256: saved.sha256 }, httpMetadata: { contentType: saved.content_type } });
    });
    await t.test("unactivated candidate never diverts canonical legacy routes", async () => {
      const state = await candidate.prepare("SELECT * FROM public_release_state").first();
      await candidate.prepare("DELETE FROM public_release_state").run();
      assert.match(await (await get("/records/asset-1")).text(), /Legacy needle asset-1/);
      assert.ok((await get("/methods")).status < 500, "unactivated /methods keeps its legacy response");
      const columns = Object.keys(state);
      await candidate.prepare(`INSERT INTO public_release_state (${columns.join(',')}) VALUES (${columns.map(() => '?').join(',')})`).bind(...Object.values(state)).run();
    });
    await t.test("corrupt active preview fails closed without taking legacy discovery down", async () => {
      await bucket.delete(f.sentinelKey);
      assert.equal((await get("/records/asset-1")).status, 503);
      assert.equal((await get("/records/old-2")).status, 200);
      const body = await (await get("/records")).text();
      assert.match(body, /not available right now/); assert.match(body, /Legacy needle old-2/);
      const result = await (await get("/api/search?q=needle")).json();
      assert.equal(result.results.length, 3); assert.equal(result.compact_preview.available, false);
      assert.deepEqual(result.results.map(r => r.in_new_reader), [null, null, null], "unknown, not false, while the preview is down");
      const health = await get("/health");
      assert.equal(health.status, 200); assert.equal((await health.json()).compact_preview.available, false);
    });
    assert.equal((await db.prepare("SELECT schema_value FROM site_schema_info WHERE schema_key='public_d1_schema_version'").first()).schema_value, "0.6.0");
    assert.equal((await db.prepare("SELECT count(*) AS n FROM documents").first()).n, 3);
    assert.match(await (await bucket.get("records/asset-1/index.html")).text(), /Legacy body asset-1/);
  } finally { await mf.dispose(); f.close(); legacy.close(); }
});

test("dual serving follows the active D1 pointer across a successor switch without redeploy", async t => {
  const output = testOutput();
  const f = fixture();
  const successor = "compact-successor-release";
  // A successor release reuses every immutable content row; only control rows differ.
  const successorControl = { schema: "foipop.compact-store/v2", release_id: successor,
    schema_sha256: hash("successor schema"), input_generation_sha256: hash("successor generation"),
    sealed_payload_sha256: hash("successor seal"), manifest_key: `objects/sha256/${hash("successor manifest")}`,
    manifest_sha256: hash("successor manifest") };
  const successorSentinel = Buffer.from(canonicalJson(successorControl) + "\n");
  const priorReceiptSha = f.db.prepare("SELECT receipt_sha256 FROM public_release_receipts WHERE release_id=?").get(f.releaseId).receipt_sha256;
  const successorEvidence = { release_id: successor, worker_release_id: successor, d1_release_id: successor,
    r2_release_id: successor, worker_deployment_id: "successor-deployment",
    sealed_payload_sha256: successorControl.sealed_payload_sha256, manifest_sha256: successorControl.manifest_sha256,
    verified_at: "2026-01-01T00:11:00Z", verification_status: "verified" };
  const successorReceipt = { receipt_id: "successor-receipt", release_id: successor, prior_release_id: f.releaseId,
    worker_deployment_id: "successor-deployment", sealed_payload_sha256: successorControl.sealed_payload_sha256,
    action: "activate", created_at: "2026-01-01T00:12:00Z", deployment_evidence_sha256: hash(canonicalJson(successorEvidence)),
    verification_sha256: hash("successor verification"), prior_receipt_sha256: priorReceiptSha };
  const legacy = new DatabaseSync(":memory:");
  legacy.exec(readFileSync(new URL("../../../schema/public_d1.sql", import.meta.url), "utf8"));
  legacy.exec("UPDATE site_schema_info SET schema_value='0.6.0' WHERE schema_key='public_d1_schema_version'");
  insert(legacy, "public_releases", { release_id: "legacy-unchanged", canonical_database_sha256: hash("legacy-db"), schema_sha256: hash("legacy-schema"), sealed_payload_sha256: hash("legacy-seal"), manifest_sha256: hash("legacy-manifest"), manifest_json: "{}", status: "active", created_at: "2026-01-01T00:00:00Z" });
  insert(legacy, "public_release_receipts", { receipt_id: "legacy-receipt", release_id: "legacy-unchanged", prior_release_id: null, worker_deployment_id: "legacy-worker", sealed_payload_sha256: hash("legacy-seal"), action: "activate", created_at: "2026-01-01T00:01:00Z", deployment_evidence_sha256: hash("legacy-evidence"), verification_sha256: hash("legacy-verification"), prior_receipt_sha256: null, receipt_sha256: hash("legacy-receipt"), raw_json: "{}" });
  insert(legacy, "public_release_state", { state_key: 1, active_release_id: "legacy-unchanged", prior_release_id: null, worker_deployment_id: "legacy-worker", activation_receipt_id: "legacy-receipt", activated_at: "2026-01-01T00:01:00Z" });
  legacy.prepare(`INSERT INTO documents (document_id,source_family,asset_id,title,source_type,canonical_route,created_at,updated_at,official_pdf_url)
    VALUES ('old-1','foipop','old-1','Legacy needle old-1','foipop','/records/old-1','2026-01-01','2026-01-01','https://example.test/legacy.pdf')`).run();
  const compiled = await build({ entryPoints: [new URL("./index.ts", import.meta.url).pathname], bundle: true, write: false, format: "esm", target: "es2022" });
  const mf = new Miniflare({ ...convertV4MiniflareOptions({ modules: true, script: compiled.outputFiles[0].text,
    compatibilityDate: "2026-07-04", bindings: { SITE_TITLE: "Synthetic FOIPOP", PUBLIC_BASE_URL: "https://fixture.test",
      PUBLIC_RELEASE_ID: "legacy-unchanged", PUBLIC_SERVING_MODE: "dual", COMPACT_RELEASE_ID: f.releaseId },
    d1Databases: ["DB", "COMPACT_CANDIDATE"], r2Buckets: ["PUBLIC_OBJECTS"] }),
    resourcePersistencePath: join(output, "state"), resourceTmpPath: join(output, "scratch"), telemetry: { enabled: false } });
  try {
    const db = await mf.getD1Database("DB"), candidate = await mf.getD1Database("COMPACT_CANDIDATE");
    await copyDatabase(legacy, db); await copyDatabase(f.db, candidate);
    const insertRow = async (table, row) => { const cols = Object.keys(row); await candidate.prepare(`INSERT INTO ${table} (${cols.join(",")}) VALUES (${cols.map(() => "?").join(",")})`).bind(...Object.values(row)).run(); };
    await insertRow("public_releases", { release_id: successor, schema_sha256: successorControl.schema_sha256, input_generation_sha256: successorControl.input_generation_sha256, sealed_payload_sha256: successorControl.sealed_payload_sha256, manifest_key: successorControl.manifest_key, manifest_sha256: successorControl.manifest_sha256, sentinel_key: `releases/${successor}/release-sentinel.json`, sentinel_sha256: hash(successorSentinel), manifest_json: canonicalJson(successorControl), status: "active", created_at: "2026-01-01T00:10:00Z" });
    await insertRow("public_release_receipts", { ...successorReceipt, receipt_sha256: hash(canonicalJson(successorReceipt)), raw_json: canonicalJson(successorReceipt) });
    await insertRow("public_release_verifications", { verification_id: "successor-verification", release_id: successor, worker_deployment_id: "successor-deployment", deployment_evidence_sha256: successorReceipt.deployment_evidence_sha256, verification_sha256: successorReceipt.verification_sha256, verified_at: successorEvidence.verified_at, evidence_json: canonicalJson(successorEvidence) });
    await insertRow("public_release_leases", { lease_id: "successor-lease", holder: "fixture", release_id: successor, token_sha256: hash("successor-lease"), acquired_at: "2026-01-01T00:10:00Z", expires_at: "2026-01-01T01:00:00Z", released_at: "2026-01-01T00:13:00Z", status: "released" });
    for (const row of f.db.prepare("SELECT record_id, artifact_version FROM release_records").all())
      await insertRow("release_records", { release_id: successor, record_id: row.record_id, artifact_version: row.artifact_version });
    const bucket = await mf.getR2Bucket("PUBLIC_OBJECTS");
    for (const [key, o] of f.objects) {
      if (!key.startsWith("objects/")) continue;
      for (const release of [f.releaseId, successor])
        await bucket.put(`releases/${release}/${key}`, o.bytes, { sha256: o.sha256, customMetadata: { sha256: o.sha256 },
          httpMetadata: { contentType: o.content_type, ...(o.content_encoding === "identity" ? {} : { contentEncoding: o.content_encoding }) } });
    }
    const priorSentinel = f.objects.get(f.sentinelKey);
    await bucket.put(f.sentinelKey, priorSentinel.bytes, { httpMetadata: { contentType: priorSentinel.content_type } });
    await bucket.put(`releases/${successor}/release-sentinel.json`, successorSentinel, { httpMetadata: { contentType: "application/json" } });
    const get = (path, options) => mf.dispatchFetch(`https://fixture.test${path}`, options);
    await t.test("the configured binding serves its release before the switch", async () => {
      const record = await get("/records/asset-1");
      assert.equal(record.status, 200); assert.equal(record.headers.get("x-foipop-preview"), "compact");
      assert.equal(record.headers.get("x-foipop-release-id"), f.releaseId);
      assert.equal((await (await get("/health")).json()).compact_preview.release_id, f.releaseId);
    });
    await t.test("a D1 pointer switch serves the successor with no redeploy or restart", async () => {
      await candidate.prepare("UPDATE public_release_state SET active_release_id=?, prior_release_id=?, worker_deployment_id=?, activation_receipt_id=?, activated_at=? WHERE state_key=1")
        .bind(successor, f.releaseId, "successor-deployment", "successor-receipt", successorReceipt.created_at).run();
      const record = await get("/records/asset-1");
      assert.equal(record.status, 200); assert.equal(record.headers.get("x-foipop-preview"), "compact");
      assert.equal(record.headers.get("x-foipop-release-id"), successor);
      assert.match(await record.text(), /TAILNEEDLE/);
      const health = await (await get("/health")).json();
      assert.equal(health.compact_preview.available, true); assert.equal(health.compact_preview.release_id, successor);
      assert.match(await (await get("/records")).text(), /In the new reader/);
      assert.match(await (await get("/records/old-1")).text(), /Legacy needle old-1/);
    });
    await t.test("a pinned-old-config adapter fails readiness once the pointer moves (P0-1)", async () => {
      const envBase = { DB: candidate, PUBLIC_OBJECTS: bucket };
      await assert.rejects(() => readyRelease({ ...envBase, PUBLIC_RELEASE_ID: f.releaseId }), /worker_d1_release_mismatch/);
      const ready = await readyRelease({ ...envBase, PUBLIC_RELEASE_ID: successor });
      assert.equal(ready.state.active_release_id, successor);
    });
    await t.test("a rollback receipt serves the retained prior release with the pointer-following Worker", async () => {
      const priorRelease = await candidate.prepare("SELECT * FROM public_releases WHERE release_id=?").bind(f.releaseId).first();
      const rollbackEvidence = { release_id: f.releaseId, worker_release_id: f.releaseId, d1_release_id: f.releaseId, r2_release_id: f.releaseId,
        worker_deployment_id: "fixture-deployment", sealed_payload_sha256: priorRelease.sealed_payload_sha256,
        manifest_sha256: priorRelease.manifest_sha256, verified_at: "2026-01-01T00:20:00Z", verification_status: "verified" };
      const rollbackReceipt = { receipt_id: "rollback-receipt", release_id: f.releaseId, prior_release_id: successor,
        worker_deployment_id: "fixture-deployment", sealed_payload_sha256: priorRelease.sealed_payload_sha256, action: "rollback",
        created_at: "2026-01-01T00:21:00Z", deployment_evidence_sha256: hash(canonicalJson(rollbackEvidence)),
        verification_sha256: hash("rollback verification"), prior_receipt_sha256: hash(canonicalJson(successorReceipt)) };
      await insertRow("public_release_receipts", { ...rollbackReceipt, receipt_sha256: hash(canonicalJson(rollbackReceipt)), raw_json: canonicalJson(rollbackReceipt) });
      await insertRow("public_release_verifications", { verification_id: "rollback-verification", release_id: f.releaseId,
        worker_deployment_id: "fixture-deployment", deployment_evidence_sha256: rollbackReceipt.deployment_evidence_sha256,
        verification_sha256: rollbackReceipt.verification_sha256, verified_at: rollbackEvidence.verified_at, evidence_json: canonicalJson(rollbackEvidence) });
      await insertRow("public_release_leases", { lease_id: "rollback-lease", holder: "fixture", release_id: f.releaseId,
        token_sha256: hash("rollback-lease"), acquired_at: "2026-01-01T00:19:00Z", expires_at: "2026-01-01T02:00:00Z", released_at: null, status: "active" });
      await candidate.prepare("UPDATE public_release_state SET active_release_id=?, prior_release_id=?, worker_deployment_id=?, activation_receipt_id=?, activated_at=? WHERE state_key=1")
        .bind(f.releaseId, successor, "fixture-deployment", "rollback-receipt", rollbackReceipt.created_at).run();
      const record = await get("/records/asset-1");
      assert.equal(record.status, 200); assert.equal(record.headers.get("x-foipop-preview"), "compact");
      assert.equal(record.headers.get("x-foipop-release-id"), f.releaseId);
      assert.match(await record.text(), /TAILNEEDLE/);
    });
  } finally { await mf.dispose(); f.close(); legacy.close(); }
});

// The live migration (2026-10-13): the active legacy release keeps serving while the additive
// layout tables arrive, then a layout root, a growth release (delta membership), a re-render
// (no D1 content rows) and a rollback are each one pointer switch on real workerd/D1/R2.
async function legacyCatalogue() {
  const legacy = new DatabaseSync(":memory:");
  legacy.exec(readFileSync(new URL("../../../schema/public_d1.sql", import.meta.url), "utf8"));
  legacy.exec("UPDATE site_schema_info SET schema_value='0.6.0' WHERE schema_key='public_d1_schema_version'");
  insert(legacy, "public_releases", { release_id: "legacy-unchanged", canonical_database_sha256: hash("legacy-db"), schema_sha256: hash("legacy-schema"), sealed_payload_sha256: hash("legacy-seal"), manifest_sha256: hash("legacy-manifest"), manifest_json: "{}", status: "active", created_at: "2026-01-01T00:00:00Z" });
  insert(legacy, "public_release_receipts", { receipt_id: "legacy-receipt", release_id: "legacy-unchanged", prior_release_id: null, worker_deployment_id: "legacy-worker", sealed_payload_sha256: hash("legacy-seal"), action: "activate", created_at: "2026-01-01T00:01:00Z", deployment_evidence_sha256: hash("legacy-evidence"), verification_sha256: hash("legacy-verification"), prior_receipt_sha256: null, receipt_sha256: hash("legacy-receipt"), raw_json: "{}" });
  insert(legacy, "public_release_state", { state_key: 1, active_release_id: "legacy-unchanged", prior_release_id: null, worker_deployment_id: "legacy-worker", activation_receipt_id: "legacy-receipt", activated_at: "2026-01-01T00:01:00Z" });
  for (const id of ["old-1", "third-3"]) legacy.prepare(`INSERT INTO documents (document_id,source_family,asset_id,title,source_type,canonical_route,created_at,updated_at,official_pdf_url)
    VALUES (?,'foipop',?,?,'foipop',?,'2026-01-01','2026-01-01','https://example.test/legacy.pdf')`).run(id, id, `Legacy needle ${id}`, `/records/${id}`);
  return legacy;
}
// The Worker source live on 2026-10-13 (version 5b9eea96): pointer-following, pre-layout.
const PRE_LAYOUT_WORKER = "fdd26f539d7755586ef333e56e2a19a0f14198f9";
function gitRevision(commit) {
  const top = execFileSync("git", ["rev-parse", "--show-toplevel"], { encoding: "utf8" }).trim();
  return { name: "git-revision", setup(b) {
    b.onLoad({ filter: /\.ts$/ }, (args) => {
      const path = relative(top, args.path);
      try { return { contents: execFileSync("git", ["show", `${commit}:${path}`], { cwd: top, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }), loader: "ts" }; }
      catch { return undefined; }
    });
  } };
}
async function workerd(f, legacy, output, { skip = [], commit = null } = {}) {
  const compiled = await build({ entryPoints: [new URL("./index.ts", import.meta.url).pathname], bundle: true, write: false, format: "esm", target: "es2022",
    plugins: commit ? [gitRevision(commit)] : [] });
  const mf = new Miniflare({ ...convertV4MiniflareOptions({ modules: true, script: compiled.outputFiles[0].text,
    compatibilityDate: "2026-07-04", bindings: { SITE_TITLE: "Synthetic FOIPOP", PUBLIC_BASE_URL: "https://fixture.test",
      PUBLIC_RELEASE_ID: "legacy-unchanged", PUBLIC_SERVING_MODE: "dual", COMPACT_RELEASE_ID: f.releaseId },
    d1Databases: ["DB", "COMPACT_CANDIDATE"], r2Buckets: ["PUBLIC_OBJECTS"] }),
    resourcePersistencePath: join(output, "state"), resourceTmpPath: join(output, "scratch"), telemetry: { enabled: false } });
  const db = await mf.getD1Database("DB"), candidate = await mf.getD1Database("COMPACT_CANDIDATE");
  try {
    await copyDatabase(legacy, db); await copyDatabase(f.db, candidate, { skip });
    const bucket = await mf.getR2Bucket("PUBLIC_OBJECTS");
    const releases = f.db.prepare("SELECT release_id FROM public_releases").all().map((r) => r.release_id);
    for (const [key, o] of f.objects) {
      const meta = { sha256: o.sha256, customMetadata: { sha256: o.sha256 }, httpMetadata: { contentType: o.content_type, ...(o.content_encoding === "identity" ? {} : { contentEncoding: o.content_encoding }) } };
      if (!key.startsWith("objects/")) { await bucket.put(key, o.bytes, meta); continue; }
      // Each release owns a physical prefix; an inherited record's objects are uploaded again.
      for (const release of releases) await bucket.put(`releases/${release}/${key}`, o.bytes, meta);
    }
  } catch (error) { await mf.dispose(); throw error; }
  return { mf, candidate, get: (path, options) => mf.dispatchFetch(`https://fixture.test${path}`, options) };
}

test("a pointer-following Worker keeps serving a legacy release before the layout tables exist", async () => {
  const f = fixture(); const legacy = await legacyCatalogue();
  const { mf, get } = await workerd(f, legacy, testOutput(), { skip: ["release_layouts", "release_membership"] });
  try {
    const record = await get("/records/asset-1");
    assert.equal(record.status, 200); assert.equal(record.headers.get("x-foipop-preview"), "compact");
    assert.equal(record.headers.get("x-foipop-release-id"), f.releaseId);
    assert.equal((await (await get("/health")).json()).compact_preview.available, true);
    assert.deepEqual((await (await get("/api/search?q=tailneedle")).json()).compact_preview.results.map((r) => r.record_id), ["asset-1"]);
  } finally { await mf.dispose(); f.close(); legacy.close(); }
});

test("migration on real workerd/D1/R2: legacy -> layout root -> growth -> re-render -> rollback", async t => {
  const f = fixture(); const legacy = await legacyCatalogue();
  const asset = layoutRecord(f, f.base), shell = layoutRecord(f, f.shellBase);
  const root = addRelease(f, "layout-root", { layout: { base: f.releaseId, lineage: [], changes: [asset, shell], records: [asset, shell] }, prior: f.releaseId });
  const thirdBase = { ...f.shellBase, record_id: "third-3", search_version: hash("third search"),
    metadata: { ...f.shellBase.metadata, title: "Third record", request_number: "FOI-3333" },
    formats: { html: f.formats("<!doctype html><title>Third</title><main>Third body</main>", "text/html; charset=utf-8") } };
  insert(f.db, "record_search_sets", { record_id: "third-3", search_version: thirdBase.search_version, contract: "fixture", segment_count: 1 });
  insert(f.db, "record_search_segments", { id: 9, record_id: "third-3", search_version: thirdBase.search_version, ordinal: 0, first_block_id: "record", last_block_id: "record", content_layer: "mixed", anchor_map_json: "[[0,\"record\"]]", body: "thirdonlyterm body", text_sha256: hash("thirdonlyterm body") });
  const third = layoutRecord(f, thirdBase);
  const growth = addRelease(f, "layout-growth", { layout: { base: "layout-root", lineage: ["layout-root"], changes: [third], records: [asset, shell, third] }, prior: "layout-root" });
  const restyled = layoutRecord(f, { ...f.base, formats: { ...f.base.formats, html: f.formats("<!doctype html><main><h1>Restyled</h1> TAILNEEDLE</main>", "text/html; charset=utf-8") } });
  const rerender = addRelease(f, "layout-rerender", { layout: { base: "layout-growth", lineage: ["layout-root", "layout-growth"], changes: [], records: [restyled, shell, third] }, prior: "layout-growth" });
  const rollback = addReceipt(f, "layout-root", "layout-rerender", { action: "rollback" });
  assert.equal(rerender.contentRowsWritten, 2, "a re-render writes only its release and layout rows");
  assert.equal(growth.contentRowsWritten, 1 + 6 + 1 + 1);
  const { mf, candidate, get } = await workerd(f, legacy, testOutput());
  const point = (pointer) => candidate.prepare(POINTER_SQL).bind(...pointerArgs(pointer)).run();
  try {
    await t.test("the legacy release still serves beside the new tables", async () => {
      const record = await get("/records/asset-1");
      assert.equal(record.headers.get("x-foipop-release-id"), f.releaseId);
      assert.match(await (await get("/records/third-3")).text(), /Legacy needle third-3/, "not yet a member: legacy route");
    });
    await t.test("layout root: same records, D1 content identity, presentation through R2", async () => {
      await point(root.pointer);
      const record = await get("/records/asset-1");
      assert.equal(record.status, 200); assert.equal(record.headers.get("x-foipop-release-id"), "layout-root");
      assert.equal(record.headers.get("x-foipop-artifact-version"), asset.manifest.artifact_version);
      assert.match(await record.text(), /TAILNEEDLE/);
      assert.equal((await get("/records/shell-2")).headers.get("x-foipop-preview"), "compact");
      assert.equal((await (await get("/health")).json()).compact_preview.release_id, "layout-root");
    });
    await t.test("growth: the new member serves and is searchable; inherited members still serve", async () => {
      await point(growth.pointer);
      const record = await get("/records/third-3");
      assert.equal(record.headers.get("x-foipop-preview"), "compact"); assert.match(await record.text(), /Third body/);
      assert.equal((await get("/records/asset-1")).headers.get("x-foipop-release-id"), "layout-growth");
      const search = await (await get("/api/search?q=thirdonlyterm")).json();
      assert.deepEqual(search.compact_preview.results.map((r) => r.record_id), ["third-3"]);
      // A bare /api/search is rejected by the main catalogue, so the shared page skips the new
      // reader too (legacyRejected); the explicit preview lists the whole population.
      const all = await (await get("/compact-preview/api/search?limit=10")).json();
      assert.deepEqual(all.results.map((r) => r.record_id).sort(), ["asset-1", "shell-2", "third-3"]);
      assert.equal(all.facets.find((x) => x.facet === "source_type").result_count, 3);
      // Main-catalogue rows learn their new-reader membership through the delta chain.
      const marked = await (await get("/api/search?q=needle")).json();
      assert.ok(marked.results.some((row) => row.in_new_reader === true && String(row.asset_id) === "third-3"), "the growth member is marked");
      for (const row of marked.results) assert.equal(row.in_new_reader, ["asset-1", "shell-2", "third-3"].includes(String(row.asset_id)), String(row.asset_id));
    });
    await t.test("re-render: new bytes, same D1 rows, no new membership level", async () => {
      await point(rerender.pointer);
      const record = await get("/records/asset-1");
      assert.equal(record.headers.get("x-foipop-artifact-version"), restyled.manifest.artifact_version);
      assert.match(await record.text(), /<h1>Restyled<\/h1>/);
      assert.equal((await get("/records/third-3")).headers.get("x-foipop-preview"), "compact");
      const membership = await candidate.prepare("SELECT count(*) AS n FROM release_membership").first();
      assert.equal(membership.n, 3, "two root rows plus one growth row; the re-render added none");
    });
    await t.test("rollback is a pointer switch back to the retained root", async () => {
      await point(rollback);
      assert.equal((await get("/records/asset-1")).headers.get("x-foipop-release-id"), "layout-root");
      assert.match(await (await get("/records/third-3")).text(), /Legacy needle third-3/);
      assert.equal((await (await get("/compact-preview/health"))).status, 200);
    });
  } finally { await mf.dispose(); f.close(); legacy.close(); }
});

// Review 2026-10-13 P1-1: sealed releases cannot change by INSERT, and a layout row that is not
// the one sealed into the release control fails readiness (visible in /health), never silently
// changing or emptying what is served.
function layoutChain(f) {
  const asset = layoutRecord(f, f.base), shell = layoutRecord(f, f.shellBase);
  const root = addRelease(f, "layout-root", { layout: { base: f.releaseId, lineage: [], changes: [asset, shell], records: [asset, shell] }, prior: f.releaseId });
  const restyled = layoutRecord(f, { ...f.base, formats: { ...f.base.formats, html: f.formats("<!doctype html><main><h1>Restyled</h1> TAILNEEDLE</main>", "text/html; charset=utf-8") } });
  const rerender = addRelease(f, "layout-rerender", { layout: { base: "layout-root", lineage: ["layout-root"], changes: [], records: [restyled, shell] }, prior: "layout-root" });
  return { asset, shell, root, rerender };
}
const available = async (get) => (await (await get("/health")).json()).compact_preview.available;

test("P1-1: sealed levels refuse INSERT and a forged or added layout row fails readiness", async t => {
  const f = fixture(); const legacy = await legacyCatalogue();
  const { asset, root, rerender } = layoutChain(f);
  const { mf, candidate, get } = await workerd(f, legacy, testOutput());
  const point = (pointer) => candidate.prepare(POINTER_SQL).bind(...pointerArgs(pointer)).run();
  const refused = (sql, ...args) => assert.rejects(candidate.prepare(sql).bind(...args).run(), /seal/);
  const layoutSql = "INSERT INTO release_layouts SELECT ?, layout_schema, membership_base_release_id, ?, membership_change_count, member_count, membership_sha256, presentation_index_key, presentation_index_sha256 FROM release_layouts WHERE release_id = 'layout-root'";
  try {
    await t.test("the schema refuses every out-of-band INSERT", async () => {
      // A layout row for the active, receipted legacy release (the reviewer's one-row outage).
      await refused(layoutSql, f.releaseId, JSON.stringify([f.releaseId]));
      // Membership injected into a sealed level, whether active or the rollback target.
      await refused("INSERT INTO release_membership VALUES ('layout-root', 'gen-9', ?)", asset.row.artifact_version);
      await refused("INSERT INTO release_membership VALUES (?, 'asset-1', ?)", f.releaseId, asset.row.artifact_version);
      assert.equal(await available(get), true);
    });
    await t.test("with the guards bypassed, an added layout row for a legacy release fails readiness", async () => {
      await candidate.prepare("DROP TRIGGER release_layouts_sealed").run();
      await candidate.prepare(layoutSql).bind(f.releaseId, JSON.stringify(["layout-root"])).run();
      assert.equal(await available(get), false, "the preview reports unavailable instead of serving nothing");
      assert.equal((await get("/compact-preview/health")).status, 503);
      assert.notEqual((await get("/records/asset-1")).headers.get("x-foipop-preview"), "compact");
    });
    await t.test("a layout row other than the sealed one fails readiness", async () => {
      await point(rerender.pointer);
      assert.equal(await available(get), true);
      await candidate.prepare("DROP TRIGGER release_layouts_no_delete").run();
      const row = await candidate.prepare("SELECT * FROM release_layouts WHERE release_id = 'layout-rerender'").first();
      await candidate.prepare("DELETE FROM release_layouts WHERE release_id = 'layout-rerender'").run();
      await candidate.prepare("INSERT INTO release_layouts VALUES (?,?,?,?,?,?,?,?,?)").bind(...Object.values({ ...row, member_count: row.member_count + 1 })).run();
      assert.equal(await available(get), false);
      assert.equal((await get("/compact-preview/records/asset-1")).status, 503);
      await point(root.pointer);
      assert.equal(await available(get), true, "the untouched root still serves");
    });
  } finally { await mf.dispose(); f.close(); legacy.close(); }
});

// Review 2026-10-13 P1-2: a code rollback to the live pre-layout Worker while a layout release is
// active must show the preview as unavailable, not serve it empty with health green.
test("P1-2: the pre-layout Worker fails readiness on a layout release instead of emptying the preview", async (t) => {
  try { execFileSync("git", ["cat-file", "-e", `${PRE_LAYOUT_WORKER}^{commit}`], { stdio: "ignore" }); } catch { t.skip("pre-layout historical git commit not present in squashed export"); return; }
  const f = fixture(); const legacy = await legacyCatalogue();
  const { root } = layoutChain(f);
  const { mf, candidate, get } = await workerd(f, legacy, testOutput(), { commit: PRE_LAYOUT_WORKER });
  try {
    assert.equal(await available(get), true, "the old Worker serves the legacy release");
    assert.equal((await get("/records/asset-1")).headers.get("x-foipop-preview"), "compact");
    await candidate.prepare(POINTER_SQL).bind(...pointerArgs(root.pointer)).run();
    assert.equal(await available(get), false);
    assert.equal((await get("/compact-preview/health")).status, 503);
  } finally { await mf.dispose(); f.close(); legacy.close(); }
});
