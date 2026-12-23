// Optional C→D→Worker integration: consume a read-only fixture table export.
// This checks a LOCAL-FIXTURE activation, never represents production acceptance.
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { createReadStream, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Readable } from "node:stream";
import { gunzipSync } from "node:zlib";
import worker from "./index.ts";
import { insert } from "./compact-fixture.mjs";

export function projectionFixture(path) {
  const input = JSON.parse(readFileSync(path, "utf8"));
  const db = new DatabaseSync(":memory:");
  db.exec(input.schema_sql);
  for (const table of ["public_releases", "record_search_sets", "records", "release_records", "record_search_segments", "record_facets", "public_release_leases", "public_release_receipts", "public_release_verifications", "public_release_state"]) {
    // Fixed table allowlist/order; schema seeds site_schema_info.
    for (const row of input.tables[table]) insert(db, table, row);
  }
  const release = input.tables.public_releases.find((r) => r.release_id === input.tables.public_release_state[0].active_release_id);
  const descriptors = new Map(input.manifest.objects.map((d) => [d.object_key, d]));
  descriptors.set(release.sentinel_key, { content_type: "application/json", content_encoding: "identity", sha256: release.sentinel_sha256 });
  const get = async (key, body) => {
    const d = descriptors.get(key);
    if (!d) return null;
    assert.ok(!key.split("/").includes(".."));
    const file = join(input.r2_root, key);
    return { size: statSync(file).size, customMetadata: { sha256: d.sha256 }, httpMetadata: { contentType: d.content_type, contentEncoding: d.content_encoding === "identity" ? undefined : d.content_encoding },
      ...(body ? { body: Readable.toWeb(createReadStream(file)) } : {}) };
  };
  const env = { PUBLIC_SERVING_MODE: "compact", PUBLIC_RELEASE_ID: release.release_id, SITE_TITLE: "NS-FOI fixture", PUBLIC_BASE_URL: "http://127.0.0.1", DB: {
    prepare(sql) { let values = []; return { bind(...args) { values = args; return this; }, async first() { return db.prepare(sql).get(...values) ?? null; }, async all() { return { results: db.prepare(sql).all(...values) }; } }; }
  }, PUBLIC_OBJECTS: { get: (key) => get(key, true), head: (key) => get(key, false) } };
  const objects = new Map([...descriptors].map(([key, d]) => [key, {
    bytes: readFileSync(join(input.r2_root, key)), content_type: d.content_type,
    content_encoding: d.content_encoding, sha256: d.sha256
  }]));
  return { input, db, env, objects, releaseId: release.release_id, close: () => db.close() };
}

if (process.argv[1] === fileURLToPath(import.meta.url) && process.env.COMPACT_PROJECTION_FIXTURE) {
  const f = projectionFixture(process.env.COMPACT_PROJECTION_FIXTURE);
  try {
    const get = (path, headers) => worker.fetch(new Request(`https://fixture.test${path}`, { headers }), f.env);
    const health = await get("/health"); assert.equal(health.status, 200, await health.clone().text());
    const counts = [];
    for (const r of f.input.tables.records) {
      const html = await get(`/records/${r.record_id}`);
      assert.equal(html.status, 200, await html.clone().text());
      const body = await html.text(); assert.match(body, /<article/); assert.ok(body.includes(r.record_id));
      const compressed = await get(`/records/${r.record_id}`, { "accept-encoding": "gzip" });
      assert.equal(compressed.headers.get("content-encoding"), "gzip");
      assert.equal(gunzipSync(Buffer.from(await compressed.arrayBuffer())).toString(), body);
      const api = await get(`/api/records/${r.record_id}`); assert.equal(api.status, 200);
      assert.equal((await api.json()).record.artifact_version, r.artifact_version);
      const data = await get(`/api/records/${r.record_id}/reader`); assert.equal(data.status, 200);
      assert.equal((await data.json()).record_id, r.record_id);
      const css = /<link rel="stylesheet" href="([^"]+)"/.exec(body)?.[1]; assert.ok(css);
      assert.equal((await get(css)).status, 200);
      counts.push({ record_id: r.record_id, html_bytes: Buffer.byteLength(body), source_links: [r.official_source_url, r.official_pdf_url], css });
    }
    const results = await (await get("/api/search?q=zebrashell")).json();
    assert.ok(results.results.some((r) => r.record_id === "shell-record"));
    console.log(JSON.stringify({ ok: true, release: f.env.PUBLIC_RELEASE_ID, local_fixture_only: true, records: counts }));
  } finally { f.close(); }
}
