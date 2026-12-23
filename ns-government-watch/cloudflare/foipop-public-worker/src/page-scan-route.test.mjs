// Original-scan AVIF route: /records/<id>/pages/<n>.avif -> page-images/v1/<id>/p<nnnn>.avif,
// outside the release prefix, served only for a record the active release (or the legacy
// catalogue) publishes.
import assert from "node:assert/strict";
import { test } from "node:test";
import worker, { pageScanRoute } from "./index.ts";
import { fixture } from "./compact-fixture.mjs";

const ctx = { waitUntil() {}, passThroughOnException() {} };
const AVIF = new Uint8Array([0, 0, 0, 0x1c, 0x66, 0x74, 0x79, 0x70]);

test("pageScanRoute maps only the strict shape", () => {
  assert.deepEqual(pageScanRoute("g7f6-bduy/pages/3.avif"), { assetId: "g7f6-bduy", objectKey: "page-images/v1/g7f6-bduy/p0003.avif" });
  assert.deepEqual(pageScanRoute("g7f6-bduy/pages/1234.avif"), { assetId: "g7f6-bduy", objectKey: "page-images/v1/g7f6-bduy/p1234.avif" });
  for (const bad of ["g7f6-bduy/pages/0.avif", "g7f6-bduy/pages/03.avif", "g7f6-bduy/pages/3.png",
    "../x/pages/1.avif", "G7F6/pages/1.avif", "g7f6-bduy/pages/1.avif/x", "g7f6-bduy/index.html", "g7f6-bduy/pages/123456.avif"]) {
    assert.equal(pageScanRoute(bad), null, bad);
  }
});

function legacyEnv(documents, objects) {
  const seen = [];
  return { seen, env: {
    PUBLIC_SERVING_MODE: "legacy", PUBLIC_RELEASE_ID: "rel-1", SITE_TITLE: "t", PUBLIC_BASE_URL: "https://fixture.test",
    DB: { prepare() { let id; return { bind(v) { id = v; return this; }, async first() { return documents.has(id) ? { asset_id: id } : null; } }; } },
    PUBLIC_OBJECTS: { async get(key) { seen.push(key); const b = objects.get(key); if (!b) return null;
      return { body: new Blob([b]).stream(), httpMetadata: {}, size: b.length, async text() { return ""; },
        async arrayBuffer() { return b.buffer; }, writeHttpMetadata() {}, httpEtag: '"e"' }; } },
  } };
}

test("legacy: serves a published document's AVIF with day-long cache headers", async () => {
  const { env, seen } = legacyEnv(new Set(["g7f6-bduy"]), new Map([["page-images/v1/g7f6-bduy/p0002.avif", AVIF]]));
  const res = await worker.fetch(new Request("https://fixture.test/records/g7f6-bduy/pages/2.avif"), env, ctx);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("content-type"), "image/avif");
  assert.equal(res.headers.get("x-content-type-options"), "nosniff");
  assert.deepEqual(new Uint8Array(await res.arrayBuffer()), AVIF);
  assert.deepEqual(seen, ["page-images/v1/g7f6-bduy/p0002.avif"]);
});

test("legacy: an unpublished document's scan is a 404 with no R2 read", async () => {
  const { env, seen } = legacyEnv(new Set(), new Map([["page-images/v1/g7f6-bduy/p0002.avif", AVIF]]));
  const res = await worker.fetch(new Request("https://fixture.test/records/g7f6-bduy/pages/2.avif"), env, ctx);
  assert.equal(res.status, 404);
  assert.deepEqual(seen, []);
});

test("legacy: a missing page is a no-store 404", async () => {
  const { env } = legacyEnv(new Set(["g7f6-bduy"]), new Map());
  const res = await worker.fetch(new Request("https://fixture.test/records/g7f6-bduy/pages/9.avif"), env, ctx);
  assert.equal(res.status, 404);
  assert.match(res.headers.get("cache-control") ?? "", /no-store/);
});

test("compact: a member record's scan serves; a non-member's 404s without reading it", async () => {
  const f = fixture();
  try {
    for (const id of ["asset-1", "not-a-member"]) f.objects.set(`page-images/v1/${id}/p0001.avif`,
      { bytes: AVIF, content_type: "image/avif", content_encoding: "identity", sha256: "x" });
    const ok = await worker.fetch(new Request("https://fixture.test/records/asset-1/pages/1.avif"), f.env, ctx);
    assert.equal(ok.status, 200);
    assert.equal(ok.headers.get("content-type"), "image/avif");
    assert.deepEqual(new Uint8Array(await ok.arrayBuffer()), AVIF);
    const before = f.calls.length;
    const no = await worker.fetch(new Request("https://fixture.test/records/not-a-member/pages/1.avif"), f.env, ctx);
    assert.equal(no.status, 404);
    assert.ok(!f.calls.slice(before).some((c) => c.key.startsWith("page-images/")));
    const api = await worker.fetch(new Request("https://fixture.test/api/records/asset-1/pages/1.avif"), f.env, ctx);
    assert.equal(api.status, 404);
  } finally { f.close(); }
});
