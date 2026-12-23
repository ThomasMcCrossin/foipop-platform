// WP7: dataset download route. Membership is release -> record -> dataset -> object;
// nothing is a filesystem path, and CSV/JSON bytes stream with the same integrity,
// gzip and HEAD discipline as record formats.
import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { gunzipSync } from "node:zlib";
import worker from "./index.ts";
import { fixture, hash } from "./compact-fixture.mjs";
import { canonicalJson } from "./compact-integrity.ts";

const request = (path, options) => new Request(`https://fixture.test${path}`, options);
async function withFixture(run, options) { const f = fixture(options); try { await run(f); } finally { f.close(); } }
function resealManifest(f, change) {
  const manifest = structuredClone(f.manifest); change(manifest);
  const { schema, artifact_version, record_hash, ...base } = manifest;
  const version = hash(canonicalJson(base) + "\n");
  manifest.artifact_version = version; manifest.record_hash = version;
  const bytes = Buffer.from(canonicalJson(manifest) + "\n"), sha256 = hash(bytes), key = `objects/sha256/${sha256}`;
  f.objects.set(key, { bytes, sha256, content_type: "application/json", content_encoding: "identity" });
  // records is referenced by release_records, so both keys move together with FK checks off.
  f.db.exec("PRAGMA foreign_keys=OFF");
  try {
    f.db.prepare("UPDATE records SET artifact_version=?,record_hash=?,artifact_manifest_key=?,artifact_manifest_sha256=? WHERE record_id=? AND artifact_version=?")
      .run(version, version, key, sha256, f.record.record_id, f.record.artifact_version);
    f.db.prepare("UPDATE release_records SET artifact_version=? WHERE record_id=? AND artifact_version=?")
      .run(version, f.record.record_id, f.record.artifact_version);
  } finally { f.db.exec("PRAGMA foreign_keys=ON"); }
}

test("dataset download requires release, record, dataset, revision and object membership", async () => withFixture(async (f) => {
  const revision = f.dataset.revision;
  const csvSha = f.dataset.formats.long_csv[0].sha256;
  const identity = (path, options) => worker.fetch(request(path, options), f.env);
  const csv = await identity("/records/asset-1/datasets/ds-fixture.csv");
  assert.equal(csv.status, 200);
  assert.equal(csv.headers.get("content-type"), "text/csv; charset=utf-8");
  assert.equal(csv.headers.get("x-foipop-dataset-id"), "ds-fixture");
  assert.equal(csv.headers.get("x-foipop-dataset-revision"), revision);
  assert.equal(await csv.text(), f.datasetCsv.toString());
  const json = await identity("/api/records/asset-1/datasets/ds-fixture.json");
  assert.equal(json.status, 200);
  assert.match(json.headers.get("content-type"), /application\/json/);
  assert.equal(await json.text(), f.datasetJson.toString());
  // The optional wide view is the third shared key and has its own extension.
  const wide = await identity("/records/asset-1/datasets/ds-fixture.wide.csv");
  assert.equal(wide.status, 200);
  assert.equal(wide.headers.get("content-type"), "text/csv; charset=utf-8");
  assert.equal(await wide.text(), f.datasetWideCsv.toString());
  // A pinned revision is the permanent name; the object route is that exact member.
  const pinned = await identity(`/records/asset-1/datasets/ds-fixture/${revision}.csv`);
  assert.equal(pinned.status, 200); assert.equal(await pinned.text(), f.datasetCsv.toString());
  const pinnedWide = await identity(`/records/asset-1/datasets/ds-fixture/${revision}.wide.csv`);
  assert.equal(pinnedWide.status, 200); assert.equal(await pinnedWide.text(), f.datasetWideCsv.toString());
  const object = await identity(`/records/asset-1/datasets/ds-fixture/${revision}/objects/${csvSha}`);
  assert.equal(object.status, 200); assert.equal(await object.text(), f.datasetCsv.toString());
  // Wrong record, unknown record, unlisted dataset, bare id and unknown format stay 404.
  assert.equal((await identity("/records/shell-2/datasets/ds-fixture.csv")).status, 404);
  assert.equal((await identity("/records/not-known/datasets/ds-fixture.csv")).status, 404);
  assert.equal((await identity("/records/asset-1/datasets/ds-other.csv")).status, 404);
  assert.equal((await identity("/records/asset-1/datasets/ds-fixture")).status, 404);
  assert.equal((await identity("/records/asset-1/datasets/ds-fixture.tsv")).status, 404);
  // A dataset without a wide view is a 404 for `.wide.csv` while the long view still serves.
  await withFixture(async (g) => {
    resealManifest(g, (m) => { delete m.datasets[0].formats.wide_csv; });
    assert.equal((await worker.fetch(request("/records/asset-1/datasets/ds-fixture.wide.csv"), g.env)).status, 404);
    assert.equal((await worker.fetch(request("/records/asset-1/datasets/ds-fixture.csv"), g.env)).status, 200);
  });
  // Wrong revision and wrong hash are distinct refusals, not a silent latest-version fallback.
  assert.equal((await identity(`/records/asset-1/datasets/ds-fixture/${hash("wrong")}.csv`)).status, 404);
  assert.equal((await identity(`/records/asset-1/datasets/ds-fixture/${revision}/objects/${hash("wrong")}`)).status, 404);
  // A dataset object is not a record asset: the record objects route cannot reach it.
  assert.equal((await identity(`/records/asset-1/objects/${csvSha}`)).status, 404);
}, { long: true }));

test("dataset routes map .json, .csv and .wide.csv onto the shared manifest format keys", async () => {
  await withFixture(async (f) => {
    assert.deepEqual(Object.keys(f.dataset.formats).sort(), ["html", "json", "long_csv", "wide_csv"]);
    // A dataset_id is percent-encoded once in the URL; the anchor form contains `:`.
    resealManifest(f, (m) => { m.datasets[0].dataset_id = "asset-1:native-table:3:0"; });
    const id = "asset-1%3Anative-table%3A3%3A0";
    for (const [path, body] of [
      [`/records/asset-1/datasets/${id}.csv`, f.datasetCsv],
      [`/records/asset-1/datasets/${id}.wide.csv`, f.datasetWideCsv],
      [`/records/asset-1/datasets/${id}.json`, f.datasetJson]
    ]) {
      const response = await worker.fetch(request(path), f.env);
      assert.equal(response.status, 200, path);
      assert.equal(await response.text(), body.toString(), path);
    }
    // Decoded exactly once: a double-encoded id keeps a `%` and cannot match a declared id.
    assert.equal((await worker.fetch(request("/records/asset-1/datasets/asset-1%253Anative-table%253A3%253A0.csv"), f.env)).status, 404);
  });
});

test("dataset downloads refuse traversal and malformed paths without touching a key", async () => withFixture(async (f) => {
  for (const path of [
    "/records/asset-1/datasets/../../secret.csv", "/records/asset-1/datasets/%2e%2e/x.csv",
    "/records/asset-1/datasets/ds-fixture/%2e%2e%2f.csv", "/records/asset-1/datasets//x.csv",
    "/records/asset-1/datasets/DS-FIXTURE.csv", "/records/asset-1/datasets/ds-fixture/objects/" + "a".repeat(64),
    "/records/asset-1/datasets/ds-fixture/" + "a".repeat(63) + ".csv", "/records/asset-1/datasets/ds-fixture/objects/../../x"
  ]) assert.equal((await worker.fetch(request(path), f.env)).status, 404, path);
  assert.ok(f.calls.every((call) => !/\.\./.test(call.key)), "no traversal-shaped key was opened");
}));

test("dataset downloads are attachments with a filename built from the declared id and format", async () => {
  await withFixture(async (f) => {
    const get = (path) => worker.fetch(request(path), f.env);
    const revision = f.dataset.revision.slice(0, 8);
    for (const [path, filename] of [
      ["/records/asset-1/datasets/ds-fixture.csv", "ds-fixture.csv"],
      ["/records/asset-1/datasets/ds-fixture.wide.csv", "ds-fixture.wide.csv"],
      ["/api/records/asset-1/datasets/ds-fixture.json", "ds-fixture.json"],
      [`/records/asset-1/datasets/ds-fixture/${f.dataset.revision}.csv`, `ds-fixture.${revision}.csv`],
      [`/records/asset-1/datasets/ds-fixture/${f.dataset.revision}.wide.csv`, `ds-fixture.${revision}.wide.csv`],
      [`/records/asset-1/datasets/ds-fixture/${f.dataset.revision}/objects/${f.dataset.formats.long_csv[0].sha256}`, `ds-fixture.${revision}.csv`]
    ]) {
      const response = await get(path);
      assert.equal(response.status, 200, path);
      assert.equal(response.headers.get("content-disposition"), `attachment; filename="${filename}"`, path);
      assert.equal(response.headers.get("x-content-type-options"), "nosniff", path);
    }
    // `:` is not a filename-safe character on every platform, so it is folded to `-`.
    resealManifest(f, (m) => { m.datasets[0].dataset_id = "asset-1:native-table:3:0"; });
    const colon = await get("/records/asset-1/datasets/asset-1%3Anative-table%3A3%3A0.csv");
    assert.equal(colon.status, 200);
    assert.equal(colon.headers.get("content-disposition"), 'attachment; filename="asset-1-native-table-3-0.csv"');
    assert.doesNotMatch(colon.headers.get("content-disposition"), /[^\x20-\x7e]/);
  });
});

test("dataset gzip negotiation, encoding-specific ETags, HEAD and conditional GET", async () => withFixture(async (f) => {
  const path = "/records/asset-1/datasets/ds-fixture.csv";
  const identity = await worker.fetch(request(path, { headers: { "accept-encoding": "br" } }), f.env);
  assert.equal(identity.headers.get("content-encoding"), null);
  assert.equal(identity.headers.get("vary"), "Accept-Encoding");
  const identityTag = identity.headers.get("etag");
  assert.match(identityTag, /-identity"$/);
  const zipped = await worker.fetch(request(path, { headers: { "accept-encoding": "gzip" } }), f.env);
  assert.equal(zipped.headers.get("content-encoding"), "gzip");
  assert.notEqual(zipped.headers.get("etag"), identityTag);
  assert.equal(gunzipSync(Buffer.from(await zipped.arrayBuffer())).toString(), f.datasetCsv.toString());
  const cached = await worker.fetch(request(path, { headers: { "accept-encoding": "gzip", "if-none-match": zipped.headers.get("etag") } }), f.env);
  assert.equal(cached.status, 304); assert.equal(cached.headers.get("content-length"), null);
  assert.equal((await worker.fetch(request(path, { headers: { "accept-encoding": "gzip;q=0, identity;q=0" } }), f.env)).status, 406);
  const head = await worker.fetch(request(path, { method: "HEAD", headers: { "accept-encoding": "gzip" } }), f.env);
  assert.equal(head.status, 200); assert.equal(head.headers.get("content-encoding"), "gzip"); assert.equal(await head.text(), "");
  assert.equal(f.calls.at(-1).body, false, "HEAD uses R2 head, not a body read");
}));

test("dataset downloads negotiate on the client's own Accept-Encoding, not the runtime's rewrite", async () => withFixture(async (f) => {
  // Cloudflare rewrites Accept-Encoding to "br, gzip" and keeps the client value in
  // request.cf.clientAcceptEncoding ("" when the client sent none): wget and scripts
  // that asked for identity must get identity bytes, not stored gzip (review-final P2-3).
  const viaEdge = (path, client) => {
    const r = request(path, { headers: { "accept-encoding": "br, gzip" } });
    Object.defineProperty(r, "cf", { value: { clientAcceptEncoding: client } });
    return worker.fetch(r, f.env);
  };
  for (const [path, expected] of [["/records/asset-1/datasets/ds-fixture.csv", f.datasetCsv],
    ["/records/asset-1/datasets/ds-fixture.wide.csv", f.datasetWideCsv],
    ["/api/records/asset-1/datasets/ds-fixture.json", f.datasetJson],
    [`/records/asset-1/datasets/ds-fixture/${f.dataset.revision}.csv`, f.datasetCsv]]) {
    for (const client of ["identity", "", "br", "gzip;q=0"]) {
      const response = await viaEdge(path, client);
      assert.equal(response.status, 200, `${path} ${client}`);
      assert.equal(response.headers.get("content-encoding"), null, `${path} ${client}`);
      assert.match(response.headers.get("etag"), /-identity"$/);
      assert.deepEqual(Buffer.from(await response.arrayBuffer()), Buffer.from(expected), `${path} ${client}`);
    }
    const zipped = await viaEdge(path, "gzip, deflate");
    assert.equal(zipped.headers.get("content-encoding"), "gzip", path);
    assert.deepEqual(gunzipSync(Buffer.from(await zipped.arrayBuffer())), Buffer.from(expected), path);
  }
}));

test("a corrupt, duplicated or mistyped dataset manifest fails closed", async () => {
  for (const change of [
    (m) => { m.datasets[0].formats.long_csv[0].content_type = "text/html; charset=utf-8"; },
    (m) => { m.datasets[0].formats.long_csv[0].sha256 = hash("wrong"); },
    (m) => { m.datasets.push(structuredClone(m.datasets[0])); },
    (m) => { m.datasets[0].revision = "not-a-digest"; },
    (m) => { m.datasets[0].formats.tsv = structuredClone(m.datasets[0].formats.long_csv); }
  ]) await withFixture(async (f) => {
    resealManifest(f, change);
    assert.equal((await worker.fetch(request("/records/asset-1/datasets/ds-fixture.csv"), f.env)).status, 503);
  });
  await withFixture(async (f) => {
    const datasetObject = f.objects.get(f.dataset.formats.long_csv[0].object_key);
    datasetObject.bytes = Buffer.from("tampered");
    assert.equal((await worker.fetch(request("/records/asset-1/datasets/ds-fixture.csv"), f.env)).status, 503);
  });
  // A missing manifest is a 404 download, never a 200 metadata shell.
  await withFixture(async (f) => {
    f.objects.delete(f.record.artifact_manifest_key);
    assert.equal((await worker.fetch(request("/records/asset-1/datasets/ds-fixture.csv"), f.env)).status, 404);
  });
  // A manifest with no datasets still serves the record; only its dataset route is absent.
  await withFixture(async (f) => {
    resealManifest(f, (m) => { delete m.datasets; });
    assert.equal((await worker.fetch(request("/records/asset-1/datasets/ds-fixture.csv"), f.env)).status, 404);
    assert.equal((await worker.fetch(request("/records/asset-1"), f.env)).status, 200);
  });
});

test("a bad dataset manifest fails closed only on the dataset routes", async () => {
  for (const change of [
    (m) => { m.datasets.push(structuredClone(m.datasets[0])); },
    (m) => { m.datasets[0].formats.tsv = structuredClone(m.datasets[0].formats.long_csv); },
    (m) => { m.datasets[0].revision = "not-a-digest"; }
  ]) await withFixture(async (f) => {
    resealManifest(f, change);
    const get = (path) => worker.fetch(request(path), f.env);
    // The record page and its own formats keep serving: a bad dataset block is not a 503.
    assert.equal((await get("/records/asset-1")).status, 200);
    assert.equal((await get("/records/fixture-does-not-exist")).status, 404);
    assert.equal((await get("/records/asset-1.json")).status, 200);
    assert.equal((await get("/api/records/asset-1")).status, 200);
    assert.equal((await get("/records/asset-1.txt")).status, 200);
    // Only the dataset routes refuse, and they fail closed.
    assert.equal((await get("/records/asset-1/datasets/ds-fixture.csv")).status, 503);
    assert.equal((await get("/records/asset-1/datasets/ds-fixture.json")).status, 503);
  });
});

test("tracked config keeps the dataset route on the Access-protected custom domain", async (t) => {
  const { default: config } = await import("../cloudflare.config.ts");
  const scratch = mkdtempSync(join(tmpdir(), "foipop-config-"));
  const inherited = process.env.FOIPOP_DEPLOY_CONFIG;
  t.after(() => {
    rmSync(scratch, { recursive: true, force: true });
    if (inherited === undefined) delete process.env.FOIPOP_DEPLOY_CONFIG;
    else process.env.FOIPOP_DEPLOY_CONFIG = inherited;
  });
  const deployment = (change, name = "foipop-public-worker") => {
    const path = join(scratch, `deployment-${Math.random().toString(36).slice(2)}.json`);
    const base = {
      name,
      routes: [{ pattern: "foipop.com", custom_domain: true }],
      vars: { SITE_TITLE: "Nova Scotia FOIPOP Records", PUBLIC_RELEASE_ID: "release-fixture", PUBLIC_BETA_BANNER: "0", PUBLIC_SERVING_MODE: "compact" },
      d1_databases: [{ binding: "DB", database_id: "db-fixture", database_name: "db-name-fixture" }],
      r2_buckets: [{ binding: "PUBLIC_OBJECTS", bucket_name: "bucket-fixture" }],
    };
    writeFileSync(path, JSON.stringify(change ? change(base) : base));
    return path;
  };
  const evaluate = (mode, path) => {
    if (path) process.env.FOIPOP_DEPLOY_CONFIG = path;
    else delete process.env.FOIPOP_DEPLOY_CONFIG;
    return config({ mode, isPreview: false }).worker;
  };

  // The tracked placeholders cannot serve: local mode has no custom domain, no workers.dev.
  const local = evaluate("local");
  assert.equal(local.workersDev, false);
  assert.equal(local.previewUrls, false);
  assert.deepEqual(local.domains ?? [], []);

  // Live modes take every binding and domain from the deployment-local config.
  for (const [mode, name] of [["production", "foipop-public-worker"], ["staging", "foipop-public-worker-staging"]]) {
    const worker = evaluate(mode, deployment(undefined, name));
    assert.equal(worker.name, name);
    assert.equal(worker.workersDev, false);
    assert.equal(worker.previewUrls, false);
    assert.deepEqual(worker.domains, ["foipop.com"], "the deployment config's custom domains, verbatim");
    assert.deepEqual(worker.env.DB, { type: "d1", id: "db-fixture", name: "db-name-fixture" });
    assert.deepEqual(worker.env.PUBLIC_OBJECTS, { type: "r2", name: "bucket-fixture" });
    assert.equal(worker.env.PUBLIC_RELEASE_ID.value, "release-fixture");
    assert.equal(worker.env.PUBLIC_BETA_BANNER.value, "0");
  }

  // Fail closed: no deployment identity, the wrong Worker, a route cf cannot carry, a dropped var.
  assert.throws(() => evaluate("production"), /FOIPOP_DEPLOY_CONFIG/);
  assert.throws(() => evaluate("production", deployment((c) => ({ ...c, name: "somebody-else" }))), /somebody-else/);
  assert.throws(() => evaluate("production", deployment((c) => ({ ...c, routes: [{ pattern: "foipop.com/*" }] }))), /custom domain/);
  assert.throws(
    () => evaluate("production", deployment((c) => ({ ...c, vars: { ...c.vars, PUBLIC_RELEASE_ID: "" } }))),
    /PUBLIC_RELEASE_ID/,
  );
  assert.throws(
    () => evaluate("production", deployment((c) => ({ ...c, d1_databases: [] }))),
    /no DB d1 binding/,
  );
  assert.throws(
    () => evaluate("production", deployment((c) => ({ ...c, r2_buckets: [] }))),
    /no PUBLIC_OBJECTS r2 binding/,
  );
  assert.throws(() => evaluate("production", deployment((c) => ({ ...c, vars: { ...c.vars, SITE_TITLE: " " } }))), /SITE_TITLE/);
  assert.throws(
    () => evaluate("staging", deployment((c) => ({ ...c, env: { staging: {} } }))),
    /flattened deployment config/,
  );
  // Access itself is an external gate; the operator check is the existing audit script.
  assert.ok(readFileSync(new URL("../scripts/audit-access.py", import.meta.url), "utf8").includes("CF-Access-Client-Id"));
});

// Miniflare/workerd end to end: the same route in a real Worker runtime.
async function copyDatabase(source, target) {
  for (const row of source.prepare("SELECT sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL AND name NOT LIKE 'record_search_fts_%' ORDER BY rowid").all())
    await target.prepare(row.sql).run();
  for (const row of source.prepare("SELECT sql FROM sqlite_master WHERE type IN ('index','trigger','view') AND sql IS NOT NULL ORDER BY rowid").all())
    await target.prepare(row.sql).run();
  const order = ["site_schema_info", "public_releases", "record_search_sets", "records", "release_records", "record_search_segments", "record_facets", "public_release_leases", "public_release_receipts", "public_release_verifications", "public_release_state"];
  for (const table of order) {
    if (!source.prepare("SELECT 1 FROM sqlite_master WHERE name=?").get(table)) continue;
    for (const row of source.prepare(`SELECT * FROM ${table}`).all()) {
      const columns = Object.keys(row);
      await target.prepare(`INSERT INTO ${table} (${columns.join(",")}) VALUES (${columns.map(() => "?").join(",")})`).bind(...Object.values(row)).run();
    }
  }
}

test("Miniflare dataset downloads stream CSV/JSON, negotiate gzip and refuse wrong revision", async (t) => {
  const { Miniflare, convertV4MiniflareOptions } = await import("miniflare");
  const { build } = await import("esbuild");
  const root = process.env.FOIPOP_TEST_OUTPUT;
  if (root) mkdirSync(root, { recursive: true });
  const output = mkdtempSync(join(root ?? tmpdir(), "miniflare-"));
  if (!root) t.after(() => rmSync(output, { recursive: true, force: true }));
  const f = fixture();
  const compiled = await build({ entryPoints: [new URL("./index.ts", import.meta.url).pathname], bundle: true, write: false, format: "esm", target: "es2022" });
  const mf = new Miniflare({ ...convertV4MiniflareOptions({ modules: true, script: compiled.outputFiles[0].text,
    compatibilityDate: "2026-07-04", bindings: { SITE_TITLE: "Synthetic FOIPOP", PUBLIC_BASE_URL: "https://fixture.test",
      PUBLIC_RELEASE_ID: f.releaseId, PUBLIC_SERVING_MODE: "compact" },
    d1Databases: ["DB"], r2Buckets: ["PUBLIC_OBJECTS"] }),
    resourcePersistencePath: join(output, "state"), resourceTmpPath: join(output, "scratch"), telemetry: { enabled: false } });
  try {
    const db = await mf.getD1Database("DB");
    await copyDatabase(f.db, db);
    const bucket = await mf.getR2Bucket("PUBLIC_OBJECTS");
    for (const [key, o] of f.objects) await bucket.put(key, o.bytes, { sha256: o.sha256, customMetadata: { sha256: o.sha256 },
      httpMetadata: { contentType: o.content_type, ...(o.content_encoding === "identity" ? {} : { contentEncoding: o.content_encoding }) } });
    const get = (path, options) => mf.dispatchFetch(`https://fixture.test${path}`, options);
    await t.test("CSV, wide CSV and JSON stream with dataset identity headers", async () => {
      const csv = await get("/records/asset-1/datasets/ds-fixture.csv", { headers: { "accept-encoding": "gzip" } });
      assert.equal(csv.status, 200);
      assert.equal(csv.headers.get("content-type"), "text/csv; charset=utf-8");
      assert.match(csv.headers.get("etag"), /-gzip"$/, "the workerd edge negotiates the gzip variant");
      assert.equal(csv.headers.get("x-foipop-dataset-id"), "ds-fixture");
      assert.equal(csv.headers.get("x-foipop-dataset-revision"), f.dataset.revision);
      assert.equal(await csv.text(), f.datasetCsv.toString(), "gzip bytes decode to the exact CSV");
      const wide = await get("/records/asset-1/datasets/ds-fixture.wide.csv");
      assert.equal(wide.status, 200); assert.equal(await wide.text(), f.datasetWideCsv.toString());
      const json = await get("/api/records/asset-1/datasets/ds-fixture.json");
      assert.equal(json.status, 200); assert.match(json.headers.get("content-type"), /application\/json/);
      assert.equal(await json.text(), f.datasetJson.toString());
      const head = await get("/records/asset-1/datasets/ds-fixture.csv", { method: "HEAD" });
      assert.equal(head.status, 200); assert.equal(await head.text(), "");
    });
    await t.test("wrong revision, traversal and non-member objects stay 404", async () => {
      assert.equal((await get(`/records/asset-1/datasets/ds-fixture/${hash("wrong")}.csv`)).status, 404);
      assert.equal((await get("/records/asset-1/datasets/%2e%2e/x.csv")).status, 404);
      assert.equal((await get(`/records/asset-1/objects/${f.dataset.formats.long_csv[0].sha256}`)).status, 404);
      assert.equal((await get("/records/shell-2/datasets/ds-fixture.csv")).status, 404);
    });
  } finally { await mf.dispose(); f.close(); }
});

test("a pinned revision with no suffix is the table's own page, read in the browser", async () => withFixture(async (f) => {
  const get = (path, options) => worker.fetch(request(path, options), f.env);
  const page = `/records/asset-1/datasets/ds-fixture/${f.dataset.revision}`;
  const response = await get(page);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("content-type"), "text/html; charset=utf-8");
  assert.equal(response.headers.get("content-disposition"), null, "not a download");
  assert.equal(response.headers.get("x-foipop-dataset-revision"), f.dataset.revision);
  assert.equal(await response.text(), f.datasetPage.toString());
  // Same identity/gzip discipline as every other object.
  const zipped = await get(page, { headers: { "accept-encoding": "gzip" } });
  assert.equal(zipped.headers.get("content-encoding"), "gzip");
  assert.equal(gunzipSync(Buffer.from(await zipped.arrayBuffer())).toString(), f.datasetPage.toString());
  // Only the pinned revision: no unpinned page, no other revision, no API copy, no .html alias.
  assert.equal((await get("/records/asset-1/datasets/ds-fixture")).status, 404);
  assert.equal((await get(`/records/asset-1/datasets/ds-fixture/${hash("wrong")}`)).status, 404);
  assert.equal((await get(`/api/records/asset-1/datasets/ds-fixture/${f.dataset.revision}`)).status, 404);
  assert.equal((await get(`${page}.html`)).status, 404);
  assert.equal((await get(`/records/shell-2/datasets/ds-fixture/${f.dataset.revision}`)).status, 404);
  // Its object route is a download named .html.
  const object = await get(`${page}/objects/${f.dataset.formats.html[0].sha256}`);
  assert.equal(object.headers.get("content-disposition"), `attachment; filename="ds-fixture.${f.dataset.revision.slice(0, 8)}.html"`);
  // A dataset whose producer made no page has no page route; its files still serve.
  await withFixture(async (g) => {
    resealManifest(g, (m) => { delete m.datasets[0].formats.html; });
    const missing = await worker.fetch(request(`/records/asset-1/datasets/ds-fixture/${g.dataset.revision}`), g.env);
    assert.equal(missing.status, 404);
    assert.equal((await missing.json()).error, "dataset_format_not_found");
    assert.equal((await worker.fetch(request(`/records/asset-1/datasets/ds-fixture/${g.dataset.revision}.csv`), g.env)).status, 200);
  });
}));

