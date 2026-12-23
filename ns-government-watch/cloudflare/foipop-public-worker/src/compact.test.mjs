import { readFileSync as readNotices } from "node:fs";
const notices = JSON.parse(readNotices(new URL("../../../record-artifacts/public-notices.json", import.meta.url), "utf8"));
import assert from "node:assert/strict";
import { test } from "node:test";
import { gunzipSync } from "node:zlib";
import worker from "./index.ts";
import { fixture, hash } from "./compact-fixture.mjs";
import { chooseEncoding, canonicalJson } from "./compact-integrity.ts";
import { literalFtsQuery } from "./compact-search.ts";

const request = (path, options) => new Request(`https://fixture.test${path}`, options);
async function withFixture(run, options) { const f = fixture(options); try { await run(f); } finally { f.close(); } }
function replaceManifest(f, change) {
  const manifest = structuredClone(f.manifest); change(manifest);
  const bytes = Buffer.from(canonicalJson(manifest) + "\n"), sha256 = hash(bytes), key = `objects/sha256/${sha256}`;
  f.objects.set(key, { bytes, sha256, content_type: "application/json", content_encoding: "identity" });
  f.db.prepare("UPDATE records SET artifact_manifest_key=?,artifact_manifest_sha256=? WHERE record_id=? AND artifact_version=?")
    .run(key, sha256, f.record.record_id, f.record.artifact_version);
}

test("compact health and all routes require coherent release, receipt, sentinel and lease", async () => {
  const corruptions = [
    (f) => { f.env.PUBLIC_RELEASE_ID = "wrong"; },
    (f) => f.db.exec("UPDATE public_releases SET status='sealed'"),
    (f) => f.db.exec("UPDATE public_release_state SET worker_deployment_id='wrong'"),
    (f) => f.db.exec("DELETE FROM public_release_leases"),
    (f) => { f.objects.get(f.sentinelKey).bytes = Buffer.from("wrong\n"); },
    (f) => f.db.exec("UPDATE public_releases SET manifest_json=manifest_json || ' '"),
    (f) => { f.db.exec("DROP TRIGGER public_release_receipts_no_update; UPDATE public_release_receipts SET raw_json='{}'"); },
    (f) => { f.db.exec("DROP TRIGGER public_release_verifications_no_update; UPDATE public_release_verifications SET evidence_json='{}'"); }
  ];
  await withFixture(async (f) => {
    assert.equal((await worker.fetch(request("/health"), f.env)).status, 200, "released historical lease remains valid");
  });
  for (const corrupt of corruptions) await withFixture(async (f) => {
    corrupt(f);
    for (const path of ["/health", "/records", "/records/asset-1", "/api/records/asset-1", "/api/search?q=tailneedle", "/assets/compact-catalog.css"])
      assert.equal((await worker.fetch(request(path), f.env)).status, 503, path);
  });
});

test("complete HTML/text/data stream without text()/json() or pre-reading record bodies", async () => withFixture(async (f) => {
  for (const [path, expected] of [["/records/asset-1", f.html], ["/records/asset-1.html", f.html], ["/records/asset-1/text.txt", f.source], ["/api/records/asset-1/reader", f.json], ["/records/asset-1/meta.json", f.json]]) {
    const before = f.stats().payloadPulls;
    const response = await worker.fetch(request(path), f.env);
    assert.equal(response.status, 200);
    assert.ok(f.stats().payloadPulls - before <= 1, "response constructed before whole payload consumed");
    assert.equal(response.headers.get("x-foipop-artifact-version"), f.record.artifact_version);
    assert.equal(await response.text(), expected);
  }
  assert.ok(f.queries.every((sql) => !/\b(?:pages|page_text_layers|table_cells|diagram_nodes|search_chunks)\b/.test(sql)));
}, { long: true }));

test("gzip negotiation, identity fallback, encoding-specific ETags, HEAD and conditional GET", async () => withFixture(async (f) => {
  const path = "/records/asset-1";
  const identity = await worker.fetch(request(path, { headers: { "accept-encoding": "br" } }), f.env);
  assert.equal(identity.headers.get("content-encoding"), null);
  const identityTag = identity.headers.get("etag");
  assert.match(identityTag, /-identity"$/);
  assert.equal(await identity.text(), f.html);
  const zipped = await worker.fetch(request(path, { headers: { "accept-encoding": "gzip" } }), f.env);
  assert.equal(zipped.headers.get("content-encoding"), "gzip");
  const gzipTag = zipped.headers.get("etag");
  assert.notEqual(gzipTag, identityTag);
  assert.equal(gunzipSync(Buffer.from(await zipped.arrayBuffer())).toString(), f.html);
  const cached = await worker.fetch(request(path, { headers: { "accept-encoding": "gzip", "if-none-match": `W/${gzipTag}` } }), f.env);
  assert.equal(cached.status, 304);
  assert.equal(cached.headers.get("vary"), "Accept-Encoding, Cookie");
  assert.equal(cached.headers.get("content-length"), null);
  const changedEncoding = await worker.fetch(request(path, { headers: { "accept-encoding": "identity", "if-none-match": gzipTag } }), f.env);
  assert.equal(changedEncoding.status, 200); await changedEncoding.body.cancel();
  const head = await worker.fetch(request(path, { method: "HEAD", headers: { "accept-encoding": "gzip" } }), f.env);
  assert.equal(head.headers.get("etag"), gzipTag); assert.equal(await head.text(), "");
  assert.equal(f.calls.at(-1).body, false, "HEAD uses R2 head, not body read");
  assert.equal((await worker.fetch(request(path, { headers: { "accept-encoding": "gzip;q=0, identity;q=0" } }), f.env)).status, 406);
  // #129 & #188: gzip record HTML with a theme cookie is decoded and stamped, never served unthemed,
  // and omits no-transform so Cloudflare can serve Brotli/gzip compression on huge records.
  const darkZip = await worker.fetch(request(path, { headers: { "accept-encoding": "gzip", cookie: "nsfoi_theme=dark" } }), f.env);
  assert.equal(darkZip.headers.get("content-encoding"), null);
  assert.equal(darkZip.headers.get("cache-control"), "private, no-store");
  assert.doesNotMatch(darkZip.headers.get("cache-control") ?? "", /no-transform/i);
  assert.match(darkZip.headers.get("vary"), /Cookie/);
  assert.match(await darkZip.text(), /<html[^>]*data-theme="dark"/);
  // Auto-theme record HTML also omits no-transform so huge records compress at the edge.
  const autoHtml = await worker.fetch(request(path), f.env);
  assert.doesNotMatch(autoHtml.headers.get("cache-control") ?? "", /no-transform/i);
  // #188: /records/<id>/provenance.json synthesizes verified record provenance when no separate provenance object exists.
  const prov = await worker.fetch(request("/records/asset-1/provenance.json"), f.env);
  assert.equal(prov.status, 200);
  const provBody = await prov.json();
  assert.equal(provBody.schema, "foipop.record-provenance/v1");
  assert.equal(provBody.record_id, "asset-1");
  assert.equal(provBody.block_provenance_url, "/records/asset-1.json");
  assert.ok(provBody.formats.html && provBody.formats.html.sha256);
  assert.equal((await worker.fetch(request("/api/search?q=tailneedle", { method: "HEAD" }), f.env)).body, null);
}));

test("encoding quality values and wildcard exclusions", () => {
  const variants = [{ content_encoding: "identity" }, { content_encoding: "gzip" }];
  for (const [accept, expected] of [[null, "identity"], ["gzip;q=0", "identity"], ["gzip;q=0.4,identity;q=0.2", "gzip"], ["*;q=0", null], ["*;q=0,identity;q=1", "identity"], ["gzip;q=nonsense", "identity"], ["gzip;q=1.1", "identity"]])
    assert.equal(chooseEncoding(variants, accept)?.content_encoding ?? null, expected);
});

test("manifest identity, descriptor checksums, encoding/size/type, and membership fail closed", async () => {
  for (const change of [
    (m) => { m.record_id = "other"; }, (m) => { m.artifact_version = hash("wrong"); },
    (m) => { m.official_pdf_url = "https://wrong.test"; }, (m) => { m.quality.public_warning = []; },
    (m) => { m.formats.html[0].object_key = "private/raw-attempt.json"; },
    (m) => { m.formats.html[1].logical_sha256 = hash("wrong"); }
  ]) await withFixture(async (f) => {
    replaceManifest(f, change);
    assert.equal((await worker.fetch(request("/records/asset-1"), f.env)).status, 503);
  });
  for (const change of [
    (o) => { o.sha256 = hash("wrong"); }, (o) => { o.content_type = "application/json"; },
    (o) => { o.content_encoding = "gzip"; }, (o) => { o.bytes = Buffer.from("short"); }
  ]) await withFixture(async (f) => {
    change(f.objects.get(f.manifest.formats.html[0].object_key));
    assert.equal((await worker.fetch(request("/records/asset-1"), f.env)).status, 503);
  });
  await withFixture(async (f) => {
    for (const path of ["/records/asset-1/private.json", `/records/asset-1/objects/${hash("not-member")}`, "/records/asset-1/objects/../../secret", "/api/records/asset-1/provenance.json", "/records/asset-1/index.md"])
      assert.equal((await worker.fetch(request(path), f.env)).status, 404, path);
    const css = await worker.fetch(request(`/records/asset-1/objects/${f.manifest.assets[0].sha256}`), f.env);
    assert.equal(css.status, 200); assert.match(css.headers.get("content-type"), /text\/css/);
  });
});

test("metadata drift cannot disagree with the sealed reader on record/API routes", async () => withFixture(async (f) => {
  f.db.prepare("UPDATE records SET title=? WHERE record_id=?").run("Changed behind the seal", "asset-1");
  for (const path of ["/records/asset-1", "/api/records/asset-1", "/api/records/asset-1/reader"])
    assert.equal((await worker.fetch(request(path), f.env)).status, 503);
}));

test("pointer changes while reading fail closed and cancel the pending stream",  async () => withFixture(async (f) => {
  const get = f.env.PUBLIC_OBJECTS.get;
  f.env.PUBLIC_OBJECTS.get = async (key) => {
    const object = await get(key);
    if (key === f.manifest.formats.html[0].object_key) f.db.exec("UPDATE public_release_state SET activated_at='2026-01-02T00:00:00Z'");
    return object;
  };
  assert.equal((await worker.fetch(request("/records/asset-1"), f.env)).status, 503);
  assert.ok(f.stats().payloadCancels >= 1);
}));

test("full FTS tail matches, distinct-record facets, metadata-only IDs and active-version filtering", async () => withFixture(async (f) => {
  const search = async (q) => {
    const r = await worker.fetch(request(`/api/search?q=${encodeURIComponent(q)}`), f.env);
    assert.equal(r.status, 200); return r.json();
  };
  const tail = await search("tailneedle");
  assert.deepEqual(tail.results.map((r) => r.record_id), ["asset-1"]);
  assert.equal(tail.facets.find((f) => f.facet === "organization").result_count, 1, "two matching segments count once");
  assert.equal((await search("obsoleteonlyterm")).results.length, 0);
  assert.deepEqual((await search("FOI-9999")).results.map((r) => r.record_id), ["shell-2"]);
  assert.deepEqual((await search("asset-1")).results.map((r) => r.record_id), ["asset-1"]);
  assert.equal((await search("' OR 1=1 --")).results.length, 0);
  assert.equal((await search("%")).results.length, 0, "LIKE wildcards remain literal");
  assert.equal((await search('" OR NEAR(foo) : *')).results.length, 0, "FTS syntax is not executed");
  const all = await worker.fetch(request("/api/search?confidence_bucket=low"), f.env);
  assert.equal((await all.json()).results.length, 2, "quality is a filter, never an availability gate");
  assert.equal((await worker.fetch(request(`/api/search?q=${"x".repeat(201)}`), f.env)).status, 400);
  assert.equal((await worker.fetch(request("/api/search?limit=wat"), f.env)).status, 400);
  assert.equal(literalFtsQuery('hello OR "world"'), '"hello" AND "OR" AND "world"');
}));

test("every emitted facet filters results and counts, including redactions and availability", async () => withFixture(async (f) => {
  const insert = f.db.prepare("INSERT INTO record_facets SELECT record_id, artifact_version, ?, ? FROM records WHERE record_id=?");
  for (const [id, redaction, available] of [["asset-1", "present", "available"], ["shell-2", "unknown", "missing"]]) {
    insert.run("redaction_presence", redaction, id);
    insert.run("source_availability", available, id);
  }
  const query = async (params) => {
    const response = await worker.fetch(request("/api/search?" + new URLSearchParams(params)), f.env);
    assert.equal(response.status, 200); return response.json();
  };
  for (const [param, value, id] of [["redaction_presence", "present", "asset-1"], ["redaction_presence", "unknown", "shell-2"],
    ["source_availability", "available", "asset-1"], ["source_availability", "missing", "shell-2"]]) {
    const result = await query({[param]: value});
    assert.deepEqual(result.results.map(r => r.record_id), [id]);
    assert.deepEqual(result.facets.filter(f => f.facet === param), [{facet: param, value, result_count: 1}]);
  }
  const all = await query({});
  for (const facet of all.facets) {
    const result = await query({[facet.facet]: facet.value});
    assert.equal(result.results.length, facet.result_count, facet.facet);
    // Other allowed string facets with an absent value must not silently match all.
    if (!["redaction_presence", "source_availability"].includes(facet.facet)) {
      assert.equal((await query({[facet.facet]: "SYNTHETIC_ABSENT"})).results.length, 0, facet.facet);
    }
  }
  assert.equal((await query({redaction_presence: "present", source_availability: "missing"})).results.length, 0);
  for (const facet of ["redaction_presence", "source_availability"]) {
    assert.equal((await worker.fetch(request(`/api/search?${facet}=nonsense`), f.env)).status, 400);
  }
}));

test("record-wide AND matches across segments and anchors the actual hit block", async () => withFixture(async (f) => {
  const query = async (q) => (await (await worker.fetch(request(`/api/search?q=${encodeURIComponent(q)}`), f.env)).json());
  const result = await query("selected second");
  assert.deepEqual(result.results.map(r => r.record_id), ["asset-1"]);
  assert.equal(result.results[0].hit_anchor, "stable-text");
  assert.equal((await query("tailneedle")).results[0].hit_anchor, "stable-tail");
  assert.equal((await query("tailneedle")).results[0].hit_url, "/records/asset-1#stable-tail");
  assert.equal((await query("selected obsoleteonlyterm")).results.length, 0);
  f.db.prepare("INSERT INTO record_search_segments VALUES (4,'shell-2',?,0,'record','record','metadata','[[0,\"record\"]]','otherrecordonly',?)")
    .run(f.record.search_version, hash("otherrecordonly"));
  assert.equal((await query("selected otherrecordonly")).results.length, 0);
  assert.deepEqual((await query("otherrecordonly")).results.map(r => r.record_id), ["shell-2"]);
  const filtered = await worker.fetch(request("/api/search?source_type=foipop"), f.env);
  assert.equal((await filtered.json()).results.length, 2);
  // Offsets count Unicode codepoints, not JavaScript UTF-16 code units.
  const body = "😀 prefix\n\nhitneedle";
  f.db.prepare("UPDATE record_search_segments SET body=?,anchor_map_json=? WHERE id=1")
    .run(body, JSON.stringify([[0, "stable-text"], [10, "stable-tail"]]));
  assert.equal((await query("hitneedle")).results[0].hit_anchor, "stable-tail");
}));

test("known missing or unavailable artifacts keep source-linked shells; unknown records stay 404", async () => {
  for (const missing of ["manifest", "body", "transport"]) await withFixture(async (f) => {
    if (missing === "manifest") f.objects.delete(f.record.artifact_manifest_key);
    if (missing === "body") f.objects.delete(f.manifest.formats.html[0].object_key);
    if (missing === "transport") {
      const get = f.env.PUBLIC_OBJECTS.get;
      f.env.PUBLIC_OBJECTS.get = async key => { if (key === f.record.artifact_manifest_key) throw Error("R2 unavailable"); return get(key); };
    }
    const response = await worker.fetch(request("/records/asset-1"), f.env);
    assert.equal(response.status, 200);
    const html = await response.text();
    assert.match(html, /The text of this record is not available right now/);
    assert.match(html, /https:\/\/example.test\/source.pdf/);
    assert.ok(html.includes(notices.extraction_limit_unclassified));
    assert.equal((await worker.fetch(request("/records/not-known"), f.env)).status, 404);
    if (missing !== "body") {
      const api = await worker.fetch(request("/api/records/asset-1"), f.env);
      const metadata = await api.json();
      assert.equal(metadata.availability, "artifact_unavailable");
      assert.equal(metadata.record.official_pdf_url, "https://example.test/source.pdf");
    }
    // A missing artifact cannot bypass a concurrent activation/global failure.
    f.db.exec("UPDATE public_releases SET status='sealed'");
    assert.equal((await worker.fetch(request("/records/asset-1"), f.env)).status, 503);
  });
});

test("metadata-only shell keeps official links and warnings without reader joins", async () => withFixture(async (f) => {
  const response = await worker.fetch(request("/records/shell-2"), f.env);
  assert.equal(response.status, 200);
  const body = await response.text();
  assert.match(body, /The text of this record is not shown here yet/);
  assert.match(body, /https:\/\/example.test\/source.pdf/);
  assert.ok(body.includes(notices.extraction_limit_unclassified));
  assert.doesNotMatch(body, /OCR|extract/i);
  const api = await worker.fetch(request("/api/records/shell-2"), f.env);
  assert.equal((await api.json()).record.record_id, "shell-2");
}));

test("search returns a bounded match excerpt, has_more from a bounded read, and one department scope", async () => withFixture(async (f) => {
  const query = async (params) => {
    const response = await worker.fetch(request("/api/search?" + new URLSearchParams(params)), f.env);
    assert.equal(response.status, 200); return response.json();
  };
  const before = f.queries.length;
  const hit = await query({ q: "tailneedle" });
  const searchQueries = f.queries.slice(before);
  const selectionReads = searchQueries.filter((sql) => /ORDER BY r\.published_date DESC, r\.record_id ASC LIMIT \?/.test(sql));
  const recordReads = searchQueries.filter((sql) => sql.includes("SELECT r.*,"));
  const facetReads = searchQueries.filter((sql) => sql.includes("COUNT(DISTINCT f.record_id)"));
  assert.equal(selectionReads.length, 1, "one ordered catalogue read per search (page and facet basis together)");
  assert.equal(recordReads.length, 1, "one bounded record read per search");
  assert.equal(facetReads.length, 1, "one bounded facet read per search");
  assert.match(facetReads[0], /FROM json_each\(\?\) j JOIN record_facets f/, "facets are counted over the matching records only");
  assert.ok(!/record_search_fts/.test(facetReads[0]), "counting facets never re-reads the text index");
  assert.doesNotMatch(recordReads[0], /s\.body\s+AS\b/, "the segment body is never returned as a column");
  assert.ok(searchQueries.every((sql) => !/\bsearch_chunks\b/.test(sql)));
  assert.ok(recordReads[0].includes("substr("));
  assert.equal(hit.results.length, 1);
  assert.equal(hit.has_more, false);
  const excerpt = hit.results[0].hit_excerpt;
  assert.ok(excerpt && excerpt.length <= 242, "excerpt is bounded");
  assert.match(excerpt, /tailneedle/);
  assert.equal(hit.results[0].hit_layer, "mixed");
  const paged = await query({ limit: "1" });
  assert.equal(paged.results.length, 1);
  assert.equal(paged.has_more, true, "limit+1 proves there is a next page");
  const second = await query({ limit: "1", offset: "1" });
  assert.equal(second.has_more, false);
  // organization and decision_maker are one scope; conflicts are rejected.
  const byOrg = await query({ organization: "Health" });
  const byAlias = await query({ decision_maker: "Health" });
  assert.deepEqual(byOrg.results.map((r) => r.record_id), byAlias.results.map((r) => r.record_id));
  const conflict = await worker.fetch(request("/api/search?organization=Health&decision_maker=Other"), f.env);
  assert.equal(conflict.status, 400);
  assert.match((await conflict.json()).error, /conflicting_organization_filter/);
}));

 test("catalogue shows match context, keeps record links, and pages with an end state", async () => withFixture(async (f) => {
  const body = await (await worker.fetch(request("/records?q=tailneedle"), f.env)).text();
  assert.match(body, /Match in document text/);
  assert.match(body, /Read this passage/);
  assert.match(body, /<mark>tailneedle<\/mark>/i);
  assert.match(body, /Government page|Original PDF/);
  assert.match(body, /href="\/records\/asset-1#stable-tail"/);
  assert.match(body, /Original PDF/);
  const first = await (await worker.fetch(request("/records?limit=1"), f.env)).text();
  assert.match(first, /Load 1 more record/); assert.doesNotMatch(first, /Previous results/);
  const pagerJs = await (await worker.fetch(request("/assets/records-pager.js"), f.env)).text();
  assert.doesNotMatch(pagerJs, /IntersectionObserver/, "explicit Load more button, never auto-infinite-scroll");
  const paged = await (await worker.fetch(request("/records?limit=1&offset=1"), f.env)).text();
  assert.match(paged, /Previous results/);
  const none = await (await worker.fetch(request("/records?q=zzzznope"), f.env)).text();
  assert.match(none, /No records match \u201czzzznope\u201d/);
  assert.doesNotMatch(none, /End of results/);
}));

 test("FTS insert/update/delete lifecycle follows external content, with no stale active hit",  async () => withFixture(async (f) => {
  f.db.prepare("UPDATE record_search_segments SET body=? WHERE id=1").run("replacementneedle");
  f.db.exec("DELETE FROM record_search_segments WHERE id=2");
  const search = async (q) => (await (await worker.fetch(request(`/api/search?q=${q}`), f.env)).json()).results;
  assert.equal((await search("tailneedle")).length, 0);
  assert.equal((await search("replacementneedle")).length, 1);
  f.db.exec("DELETE FROM record_search_segments WHERE id=1");
  assert.equal((await search("replacementneedle")).length, 0);
}));

test("method and explicit mode guards refuse compact fallthrough",  async () => withFixture(async (f) => {
  assert.equal((await worker.fetch(request("/records/asset-1", { method: "POST" }), f.env)).status, 405);
  assert.equal((await worker.fetch(request("/records"), { ...f.env, PUBLIC_SERVING_MODE: "typo" })).status, 503);
  assert.equal((await worker.fetch(request("/api/search?offset=-1"), f.env)).status, 400);
}));

// --- foipop.compact-layout/v1: delta membership and presentation outside D1 -------------
import { addRelease, layoutRecord, switchPointer } from "./compact-fixture.mjs";
import { memberRecord, compactSearch as searchStore } from "./compact-search.ts";

const CONTENT_TABLES = ["records", "record_facets", "record_search_sets", "record_search_segments", "release_records", "release_membership"];
const contentRows = (f) => Object.fromEntries(CONTENT_TABLES.map((t) => [t, f.db.prepare(`SELECT count(*) AS n FROM ${t}`).get().n]));

/** Fixture release (legacy layout) -> layout root L1 with both records, as the live migration does. */
function layoutRoot(f) {
  const records = [layoutRecord(f, f.base), layoutRecord(f, f.shellBase)];
  const { pointer } = addRelease(f, "layout-root", { layout: { base: f.releaseId, lineage: [], changes: records, records }, prior: f.releaseId });
  switchPointer(f, pointer);
  return records;
}
/** A third record with its own searchable text, as a later batch adds it. */
function thirdRecord(f) {
  const base = { ...f.shellBase, record_id: "third-3", search_version: hash("third search"),
    metadata: { ...f.shellBase.metadata, title: "Third record", request_number: "FOI-3333" },
    formats: { html: f.formats("<!doctype html><title>Third</title><main>Third body</main>", "text/html; charset=utf-8") } };
  f.db.prepare("INSERT INTO record_search_sets VALUES (?,?,?,?)").run("third-3", base.search_version, "fixture", 1);
  f.db.prepare("INSERT INTO record_search_segments VALUES (?,?,?,?,?,?,?,?,?,?)")
    .run(9, "third-3", base.search_version, 0, "record", "record", "mixed", "[[0,\"record\"]]", "thirdonlyterm body", hash("thirdonlyterm body"));
  return layoutRecord(f, base);
}

test("layout release serves every route through its presentation index", async () => withFixture(async (f) => {
  const [asset] = layoutRoot(f);
  const html = await worker.fetch(request("/records/asset-1"), f.env);
  assert.equal(html.status, 200);
  assert.equal(html.headers.get("x-foipop-release-id"), "layout-root");
  assert.equal(html.headers.get("x-foipop-artifact-version"), asset.manifest.artifact_version, "serving version covers rendered bytes");
  assert.notEqual(asset.manifest.artifact_version, asset.row.artifact_version);
  assert.equal(await html.text(), f.html);
  assert.equal(await (await worker.fetch(request("/records/asset-1.txt"), f.env)).text(), f.source);
  assert.equal((await (await worker.fetch(request("/api/records/asset-1"), f.env)).json()).record.artifact_version, asset.row.artifact_version);
  assert.equal(await (await worker.fetch(request("/records/asset-1/datasets/ds-fixture.csv"), f.env)).text(), f.datasetCsv.toString());
  assert.equal((await worker.fetch(request(`/records/asset-1/objects/${f.manifest.assets[0].sha256}`), f.env)).status, 200);
  assert.equal((await worker.fetch(request("/records/shell-2"), f.env)).status, 200);
  const search = await (await worker.fetch(request("/api/search?q=tailneedle"), f.env)).json();
  assert.deepEqual(search.results.map((r) => r.record_id), ["asset-1"]);
  const facets = await (await worker.fetch(request("/records/facets.json"), f.env)).json();
  assert.equal(facets.facets.find((x) => x.facet === "source_type").result_count, 2);
  // Superseded/legacy rows of the same record are not members of the layout release.
  assert.ok(f.queries.some((sql) => /release_membership/.test(sql)));
}));

test("layout manifest must reproduce its D1 content identity; index and layout fail closed", async () => {
  const cases = [
    (f) => f.db.prepare("UPDATE records SET title='Changed behind the seal' WHERE record_id='asset-1' AND artifact_version=?").run(f.layoutAsset.row.artifact_version),
    (f) => { const key = `objects/sha256/${f.layoutAsset.manifestSha}`; const o = f.objects.get(key);
      const m = JSON.parse(o.bytes); m.facets = m.facets.slice(1); const b = Buffer.from(canonicalJson(m) + "\n");
      f.objects.set(key, { ...o, bytes: b, sha256: hash(b) }); },
    (f) => { f.db.exec("DROP TRIGGER release_layouts_no_update; UPDATE release_layouts SET membership_lineage_json='[\"bad id\"]'"); },
    // An index that does not cover the member (verified bytes are cached by digest, so the
    // tamper is a D1 row naming different, valid-looking index bytes).
    (f) => { const index = f.addObject(canonicalJson({ schema: "foipop.compact-presentation-index/v1", record_count: 2, shards: {} }) + "\n", "application/json");
      f.db.exec(`DROP TRIGGER release_layouts_no_update; UPDATE release_layouts SET presentation_index_key='${index.object_key}', presentation_index_sha256='${index.sha256}'`); },
    (f) => f.db.exec(`DROP TRIGGER release_layouts_no_update; UPDATE release_layouts SET presentation_index_sha256='${hash("other")}'`),
  ];
  for (const corrupt of cases) await withFixture(async (f) => {
    [f.layoutAsset] = layoutRoot(f);
    assert.equal((await worker.fetch(request("/records/asset-1"), f.env)).status, 200);
    corrupt(f);
    assert.equal((await worker.fetch(request("/records/asset-1"), f.env)).status, 503);
  });
});

test("a re-render writes zero D1 content or membership rows and adds no lineage level", async () => withFixture(async (f) => {
  const [asset, shell] = layoutRoot(f);
  const before = contentRows(f);
  // New rendered bytes and a new stylesheet: only R2 presentation objects change.
  const css = f.addObject("main{color:green}", "text/css; charset=utf-8");
  const rerendered = layoutRecord(f, { ...f.base, formats: { ...f.base.formats, html: f.formats("<!doctype html><main>Re-rendered TAILNEEDLE</main>", "text/html; charset=utf-8") }, assets: [css] });
  assert.equal(rerendered.row.artifact_version, asset.row.artifact_version, "D1 content identity ignores presentation");
  const { pointer, contentRowsWritten } = addRelease(f, "layout-rerender", { layout: { base: "layout-root", lineage: ["layout-root"], changes: [], records: [rerendered, shell] }, prior: "layout-root" });
  assert.deepEqual(contentRows(f), before);
  assert.equal(contentRowsWritten, 2, "only the release and layout rows");
  assert.equal(f.db.prepare("SELECT membership_lineage_json FROM release_layouts WHERE release_id='layout-rerender'").get().membership_lineage_json, '["layout-root"]');
  switchPointer(f, pointer);
  const response = await worker.fetch(request("/records/asset-1"), f.env);
  assert.equal(response.headers.get("x-foipop-artifact-version"), rerendered.manifest.artifact_version);
  assert.match(await response.text(), /Re-rendered TAILNEEDLE/);
  assert.equal((await worker.fetch(request(`/records/asset-1/objects/${css.sha256}`), f.env)).status, 200);
  assert.deepEqual((await (await worker.fetch(request("/api/search?q=tailneedle"), f.env)).json()).results.map((r) => r.record_id), ["asset-1"]);
}));

test("a growth release writes only its new member and inherits the rest; rollback is a pointer switch", async () => withFixture(async (f) => {
  const [asset, shell] = layoutRoot(f);
  const third = thirdRecord(f);
  const { pointer, contentRowsWritten } = addRelease(f, "layout-growth", { layout: { base: "layout-root", lineage: ["layout-root"], changes: [third], records: [asset, shell, third] }, prior: "layout-root" });
  assert.equal(f.db.prepare("SELECT count(*) AS n FROM release_membership WHERE release_id='layout-growth'").get().n, 1);
  assert.equal(contentRowsWritten, 1 + (1 + 5) + 1 + 1, "release, new record + facets, one membership row, layout");
  switchPointer(f, pointer);
  assert.equal((await worker.fetch(request("/records/third-3"), f.env)).status, 200);
  assert.equal((await worker.fetch(request("/records/asset-1"), f.env)).status, 200, "inherited from the base level");
  assert.deepEqual((await (await worker.fetch(request("/api/search?q=thirdonlyterm"), f.env)).json()).results.map((r) => r.record_id), ["third-3"]);
  const all = await (await worker.fetch(request("/api/search"), f.env)).json();
  assert.deepEqual(all.results.map((r) => r.record_id).sort(), ["asset-1", "shell-2", "third-3"]);
  // A later content change to one record overrides it at a new level; the others are untouched.
  const retitled = layoutRecord(f, { ...f.shellBase, metadata: { ...f.shellBase.metadata, title: "Metadata only, retitled" } });
  const next = addRelease(f, "layout-retitle", { layout: { base: "layout-growth", lineage: ["layout-root", "layout-growth"], changes: [retitled], records: [asset, retitled, third] }, prior: "layout-growth" });
  switchPointer(f, next.pointer);
  const scope = { releaseId: "layout-retitle", lineage: ["layout-root", "layout-growth", "layout-retitle"] };
  assert.equal((await memberRecord(f.env.DB, scope, "shell-2")).title, "Metadata only, retitled");
  assert.equal((await memberRecord(f.env.DB, { releaseId: "layout-root", lineage: ["layout-root"] }, "shell-2")).title, "Metadata only");
  const listed = await searchStore(f.env.DB, new URL("https://x.test/?limit=100"), scope);
  assert.deepEqual(listed.results.map((r) => `${r.record_id}:${r.title}`).sort(),
    ["asset-1:Complete record", "shell-2:Metadata only, retitled", "third-3:Third record"]);
  assert.equal(listed.facets.find((x) => x.facet === "source_type").result_count, 3, "facets count each record once");
  // Rollback to the root: a pointer switch; the newer rows stay and are simply not reachable.
  const back = addRelease(f, "layout-root-again", { layout: { base: "layout-root", lineage: ["layout-root"], changes: [], records: [asset, shell] }, prior: "layout-retitle" });
  switchPointer(f, back.pointer);
  assert.equal((await worker.fetch(request("/records/third-3"), f.env)).status, 404);
  assert.equal((await (await worker.fetch(request("/api/records/shell-2"), f.env)).json()).record.title, "Metadata only");
}));

// Review 2026-10-13 P2-1: the unfiltered catalogue reads the release's sealed facet counts and
// never every member's facet rows; filtered searches count facets in D1 over a bounded scan.
test("layout catalogue facets come from the sealed index; filtered facets are counted and bounded", async () => withFixture(async (f) => {
  layoutRoot(f);
  f.queries.length = 0;
  const catalogue = await (await worker.fetch(request("/api/search"), f.env)).json();
  assert.equal(catalogue.facets_complete, true);
  assert.deepEqual(catalogue.facets.find((x) => x.facet === "organization"), { facet: "organization", value: "Health", result_count: 2 });
  assert.ok(!f.queries.some((sql) => /record_facets/.test(sql)), "no D1 facet rows for the unfiltered catalogue");
  assert.ok(f.queries.every((sql) => !/record_facets/.test(sql) || /LIMIT/.test(sql)));
  const filtered = await (await worker.fetch(request("/api/search?q=tailneedle"), f.env)).json();
  assert.equal(filtered.facets_complete, true);
  assert.equal(filtered.facets.find((x) => x.facet === "source_type").result_count, 1);
  const basis = f.queries.find((sql) => /ORDER BY r\.published_date DESC, r\.record_id ASC LIMIT \?/.test(sql));
  assert.ok(basis, "one ordered catalogue read chooses the page and the facet basis");
  assert.ok(f.queries.some((sql) => /COUNT\(DISTINCT f\.record_id\)/.test(sql) && /FROM json_each\(\?\) j JOIN record_facets f/.test(sql)),
    "filtered facets are counted with one seek per matching record");
  // The page's rows are chosen before any excerpt is computed.
  assert.ok(f.queries.some((sql) => /FROM json_each\(\?\) j\s+JOIN records r ON/.test(sql)));
}));

// Integration of the record-scale release order with the d1-delta bounded page query: newest and
// oldest both put undated records last with record_id as the tiebreak, and OFFSET paging over the
// page-first query neither repeats nor skips a record.
const releaseOrder = (rows, sort) => [...rows].sort((a, b) => {
  const ua = a.published_date ? 0 : 1, ub = b.published_date ? 0 : 1;
  if (ua !== ub) return ua - ub;
  if (a.published_date !== b.published_date) {
    // Undated: NULL before '' ascending, after it descending (SQLite: NULL < '').
    const rank = (v) => v === null ? -1 : v === "" ? 0 : 1;
    const cmp = rank(a.published_date) - rank(b.published_date) || (a.published_date < b.published_date ? -1 : 1);
    return sort === "oldest" ? cmp : -cmp;
  }
  return a.record_id < b.record_id ? -1 : 1;
}).map((r) => r.record_id);

test("compact sort: newest/oldest over published_date, undated last, stable across 3 bounded pages", async () => {
  await withFixture(async (f) => {
    const dates = ["2025-03-01", "2025-03-01", "2025-03-01", "2024-12-31", "2026-02-02", "", "2023-07-15", "", "2025-03-01", "2026-02-02", "", "2019-01-01", "2024-12-31"];
    const searchVersion = f.record.search_version;
    dates.forEach((published_date, i) => {
      const record_id = `sort-${String((i * 7) % 13).padStart(2, "0")}`;
      f.db.prepare("INSERT INTO record_search_sets (record_id, search_version, contract, segment_count) VALUES (?,?,?,0)").run(record_id, searchVersion, "fixture");
      f.db.prepare("INSERT INTO records SELECT ?, artifact_version, title, request_number, organization, ?, official_source_url, official_pdf_url, quality_json, search_version, record_hash, artifact_manifest_key, artifact_manifest_sha256 FROM records WHERE record_id='asset-1' AND artifact_version=?")
        .run(record_id, published_date, f.record.artifact_version);
      f.db.prepare("INSERT INTO release_records (release_id, record_id, artifact_version) VALUES (?,?,?)").run(f.releaseId, record_id, f.record.artifact_version);
    });
    const members = f.db.prepare("SELECT r.record_id, r.published_date FROM records r JOIN release_records rr ON rr.record_id=r.record_id AND rr.artifact_version=r.artifact_version").all();
    assert.equal(members.length, 15);
    for (const sort of ["newest", "oldest"]) {
      const seen = [];
      for (const offset of [0, 5, 10]) {
        const body = await (await worker.fetch(request(`/api/search?sort=${sort}&limit=5&offset=${offset}`), f.env)).json();
        assert.equal(body.sort, sort); assert.equal(body.sort_date, "published_date"); assert.equal(body.result_unit, "record");
        assert.equal(body.results.length, 5, `${sort} page at ${offset}`);
        assert.equal(body.has_more, offset < 10, `${sort} has_more at ${offset}`);
        seen.push(...body.results.map((r) => r.record_id));
      }
      assert.equal(new Set(seen).size, 15, `${sort}: no duplicates`);
      assert.deepEqual(seen, releaseOrder(members, sort), `${sort}: release order, no skips`);
      assert.deepEqual(seen.slice(-3).map((id) => members.find((m) => m.record_id === id).published_date), ["", "", ""], `${sort}: undated last`);
    }
  });
});

test("compact pageQuery: NULL and empty dates last in both orders, bounded and gap-free", async () => {
  const { DatabaseSync } = await import("node:sqlite");
  const { pageQuery } = await import("./compact-search.ts");
  // published_date is NOT NULL in the compact schema; the order still places a NULL last.
  const db = new DatabaseSync(":memory:");
  db.exec(`CREATE TABLE records (record_id TEXT NOT NULL, artifact_version TEXT NOT NULL, published_date TEXT, PRIMARY KEY (record_id, artifact_version));
    CREATE INDEX records_catalogue ON records(published_date DESC, record_id, artifact_version);`);
  const rows = [];
  for (let i = 0; i < 21; i++) {
    const published_date = [null, "", "2024-01-01", "2025-06-30", "2025-06-30", "2020-02-29", "2026-10-13"][i % 7];
    const record_id = `r-${String((i * 11) % 21).padStart(2, "0")}`;
    rows.push({ record_id, published_date });
    db.prepare("INSERT INTO records VALUES (?, 'v', ?)").run(record_id, published_date);
  }
  for (const sort of ["newest", "oldest"]) {
    const seen = [];
    for (const offset of [0, 7, 14]) {
      const page = pageQuery(sort, "FROM records r WHERE 1 = 1", [], 8, offset);
      const got = db.prepare(page.sql).all(...page.bindings);
      assert.equal(got.length, offset === 14 ? 7 : 8, `${sort}: take rows while more remain`);
      seen.push(...got.slice(0, 7).map((r) => r.record_id));
    }
    assert.equal(new Set(seen).size, 21, `${sort}: no duplicates`);
    assert.deepEqual(seen, releaseOrder(rows, sort), `${sort}: release order, no skips`);
    const tail = seen.slice(-6).map((id) => rows.find((r) => r.record_id === id).published_date);
    assert.deepEqual(tail, sort === "oldest" ? [null, null, null, "", "", ""] : ["", "", "", null, null, null], `${sort}: undated last`);
    // Every read of records walks records_catalogue; none sorts the whole table.
    const page = pageQuery(sort, "FROM records r WHERE 1 = 1", [], 8, 7);
    const plan = db.prepare(`EXPLAIN QUERY PLAN ${page.sql}`).all(...page.bindings).map((r) => r.detail);
    for (const line of plan.filter((l) => / r\b/.test(l) && /^(SCAN|SEARCH)/.test(l))) assert.match(line, /records_catalogue/, `${sort}: ${line}`);
  }
  db.close();
});

test("an exemption citation flags the card as redacted, not as a part not shown", async () => {
  const { flags } = await import("./compact.ts");
  const quality_json = JSON.stringify({ status: "validated", public_warning: ["exemption_cited", "redaction_screening_limited"], ocr_quality: "embedded_exact", confidence_bucket: "high" });
  const html = flags({ quality_json });
  assert.match(html, /Has redacted parts/);
  assert.doesNotMatch(html, /Some parts not shown here/);
});

test("quality_json parses once at a typed boundary: contract rows serve unchanged, out-of-contract rows fail closed", async () => {
  const { recordQuality, IntegrityError } = await import("./compact-integrity.ts");
  const quality = { status: "unresolved", public_warning: ["Some extracted text may contain errors."], ocr_quality: "uncertain", confidence_bucket: "low" };
  // A contract row round-trips: the served object keeps every key and the producer's key order.
  const parsed = recordQuality({ quality_json: JSON.stringify(quality) });
  assert.deepEqual(parsed, quality);
  assert.equal(JSON.stringify(parsed), JSON.stringify(quality));
  for (const bad of ["{", "null", "[1]",
      JSON.stringify({ status: 1, public_warning: [], ocr_quality: "x", confidence_bucket: "low" }),
      JSON.stringify({ status: "validated", public_warning: "scalar", ocr_quality: "x", confidence_bucket: "low" }),
      JSON.stringify({ status: "validated", public_warning: ["ok", 5], ocr_quality: "x", confidence_bucket: "low" })]) {
    assert.throws(() => recordQuality({ quality_json: bad }),
      (error) => Object.prototype.isPrototypeOf.call(IntegrityError.prototype, error) && error.message === "record_quality_invalid", bad);
  }
  await withFixture(async (f) => {
    const stored = f.db.prepare("SELECT quality_json FROM records WHERE record_id = 'asset-1'").get().quality_json;
    // The record .json view serves the producer's bytes exactly.
    const record = await (await worker.fetch(request("/api/records/asset-1"), f.env)).json();
    assert.equal(JSON.stringify(record.record.quality), stored);
    // A tampered row fails closed with the named reason on the record route and on search.
    f.db.prepare("UPDATE records SET quality_json = ? WHERE record_id = 'asset-1'").run("{");
    for (const path of ["/records/asset-1", "/api/search", "/records"])
      assert.equal((await worker.fetch(request(path), f.env)).status, 503, path);
    const body = await (await worker.fetch(request("/api/records/asset-1"), f.env)).json();
    assert.equal(body.release.reason, "record_quality_invalid");
  });
});
