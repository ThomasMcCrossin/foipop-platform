import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import worker from "./index.ts";
import { fixture } from "./compact-fixture.mjs";
import { dualFetch } from "./compact-dual.ts";

// Map-backed stand-in for caches.default: stores whatever it is given, so every refusal to
// store has to come from the Worker.
const store = new Map();
globalThis.caches = { default: {
  async match(request) {
    const hit = store.get(request.url);
    return hit && new Response(hit.body.slice(0), hit.init);
  },
  async put(request, response) {
    const init = { status: response.status, headers: [...response.headers] };
    store.set(request.url, { body: await response.arrayBuffer(), init });
  },
} };
beforeEach(() => store.clear());

const get = (env, path, headers = {}) => worker.fetch(new Request(`https://fixture.test${path}`, { headers }), env);
const cacheState = (response) => response.headers.get("x-foipop-cache");

/** Legacy-mode env whose sitemap body names the release the D1 pointer selects. */
function pointerEnv(extra = {}) {
  const state = { active: "release-a", candidate: "candidate-a", fail: false, candidateFail: false, reads: 0, onObject: null };
  const db = (pointer, broken) => ({ prepare(sql) {
    const stmt = {
      bind() { return stmt; },
      async first() {
        if (sql.includes("public_release_state")) {
          state.reads++;
          if (state[broken]) throw new Error("no such table: public_release_state");
          return { active_release_id: state[pointer] };
        }
        return sql.includes("site_exports") ? { object_key: `sitemap-${state.active}`, content_type: "application/xml" } : null;
      },
    };
    return stmt;
  } });
  const env = { SITE_TITLE: "t", PUBLIC_BASE_URL: "https://fixture.test", PUBLIC_RELEASE_ID: "release-a", PUBLIC_EDGE_CACHE: "1",
    DB: db("active", "fail"), COMPACT_CANDIDATE: db("candidate", "candidateFail"),
    PUBLIC_OBJECTS: { async get(key) { state.onObject?.(); const text = `<urlset>${key}</urlset>`; return { body: new Response(text).body, async text() { return text; } }; } }, ...extra };
  return { env, state };
}
async function sitemap(env) {
  const response = await get(env, "/sitemap.xml");
  assert.equal(response.status, 200);
  return [cacheState(response), await response.text()];
}

test("a pointer switch serves the new release at once, and a rollback finds the old one", async () => {
  const { env, state } = pointerEnv();
  assert.deepEqual(await sitemap(env), ["MISS", "<urlset>sitemap-release-a</urlset>"]);
  assert.deepEqual(await sitemap(env), ["HIT", "<urlset>sitemap-release-a</urlset>"]);
  state.active = "release-b";
  assert.deepEqual(await sitemap(env), ["MISS", "<urlset>sitemap-release-b</urlset>"]);
  state.active = "release-a";
  assert.deepEqual(await sitemap(env), ["HIT", "<urlset>sitemap-release-a</urlset>"]);
});

test("a pointer change while the page is built is not stored", async () => {
  const { env, state } = pointerEnv();
  state.onObject = () => { state.active = "release-b"; };
  assert.equal((await sitemap(env))[0], null);
  assert.equal(store.size, 0);
});

test("an unreadable pointer bypasses the cache: no match, no put", async () => {
  const { env, state } = pointerEnv();
  await sitemap(env);
  state.fail = true;
  state.active = "release-b";
  assert.deepEqual(await sitemap(env), [null, "<urlset>sitemap-release-b</urlset>"]);
  assert.equal(store.size, 1);
});

test("release-independent routes add no D1 read", async () => {
  const { env, state } = pointerEnv();
  for (const path of ["/developers", "/openapi.json", "/methods"]) {
    assert.equal(cacheState(await get(env, path)), "MISS", path);
    assert.equal(cacheState(await get(env, path)), "HIT", path);
  }
  assert.equal((await get(env, "/assets/beta.css")).status, 200);
  const compact = { ...env, PUBLIC_SERVING_MODE: "compact" };
  for (const path of ["/robots.txt", "/llms.txt"]) assert.equal(cacheState(await get(compact, path)), "MISS", path);
  assert.equal(state.reads, 0);
});

test("dual mode keys on both pointers; an unreadable candidate bypasses the cache", async () => {
  const { env, state } = pointerEnv({ PUBLIC_SERVING_MODE: "dual" });
  assert.equal((await sitemap(env))[0], "MISS");
  assert.equal((await sitemap(env))[0], "HIT");
  state.candidate = "candidate-b";
  assert.equal((await sitemap(env))[0], "MISS");
  state.candidateFail = true;
  assert.equal((await sitemap(env))[0], null, "an unreadable candidate bypasses the cache");
  state.candidateFail = false;
  state.candidate = "candidate-a";
  assert.equal((await sitemap(env))[0], "HIT");
  const { COMPACT_CANDIDATE, ...absent } = env;
  assert.equal((await sitemap(absent))[0], "MISS", "no candidate has its own key");
  assert.equal((await sitemap(absent))[0], "HIT");
});

async function withCompact(run) {
  const f = fixture();
  try { await run(f, { ...f.env, PUBLIC_EDGE_CACHE: "1" }); } finally { f.close(); }
}

test("compact release-bound pages still MISS then HIT, with unchanged browser HTML headers", async () => withCompact(async (f, env) => {
  const pages = [["/records", "no-cache, no-transform"], ["/records/asset-1", "no-cache"], ["/api/search?q=tailneedle"],
    ["/records/facets.json"], ["/api/records/asset-1"], ["/records/asset-1.txt"], ["/records/asset-1/provenance.json"],
    ["/records/asset-1/datasets/ds-fixture.csv"], ["/methods", "no-cache, no-transform"], ["/assets/compact-catalog.css"]];
  for (const [path, html] of pages) for (const expected of ["MISS", "HIT"]) {
    const response = await get(env, path);
    assert.equal(response.status, 200, path);
    assert.equal(cacheState(response), expected, path);
    if (html) assert.equal(response.headers.get("cache-control"), html, path);
    await response.arrayBuffer();
  }
}));

test("compact routes state their own policy: release-bound 200s cacheable, errors and health no-store", async () => withCompact(async (f) => {
  const policy = async (path) => (await get(f.env, path)).headers.get("cache-control");
  for (const path of ["/api/search?q=tailneedle", "/records/asset-1.txt", "/records/asset-1.json"])
    assert.equal(await policy(path), "public, max-age=0, must-revalidate", path);
  for (const path of ["/health", "/records/not-known", "/api/search?year=abc"]) assert.equal(await policy(path), "no-store", path);
}));

test("a no-store response is never stored", async () => withCompact(async (f, env) => {
  // The record's objects are gone: a 200 fallback page that must not outlive the outage.
  for (const key of f.manifest.formats.html.map((d) => d.object_key)) f.objects.delete(key);
  for (let i = 0; i < 2; i++) {
    const response = await get(env, "/records/asset-1");
    assert.equal(response.status, 200);
    assert.equal(cacheState(response), null);
    assert.match(await response.text(), /not available right now/);
  }
  assert.equal(store.size, 0);
}));

test("compact: a moved pointer stops the cached page immediately", async () => withCompact(async (f, env) => {
  await (await get(env, "/records/asset-1")).arrayBuffer();
  f.db.exec("PRAGMA foreign_keys=OFF; UPDATE public_release_state SET active_release_id='withdrawn-successor'");
  const response = await get(env, "/records/asset-1");
  assert.equal(response.status, 503);
  assert.equal(cacheState(response), null);
}));

test("dual: merged search is cacheable, health and preview pages are not", async () => withCompact(async (f) => {
  const strip = (key) => key.replace(`releases/${f.releaseId}/objects/`, "objects/");
  const env = { ...f.env, PUBLIC_SERVING_MODE: "dual", COMPACT_CANDIDATE: f.env.DB,
    PUBLIC_OBJECTS: { get: (key) => f.env.PUBLIC_OBJECTS.get(strip(key)), head: (key) => f.env.PUBLIC_OBJECTS.head(strip(key)) } };
  const legacy = async () => new Response(JSON.stringify({ ok: true, results: [] }), { headers: { "content-type": "application/json", "cache-control": "no-store" } });
  const policy = async (path) => (await dualFetch(new Request(`https://fixture.test${path}`), env, legacy)).headers.get("cache-control");
  assert.equal(await policy("/api/search?q=tailneedle"), "public, max-age=0, must-revalidate");
  assert.equal(await policy("/health"), "no-store");
  assert.equal(await policy("/records/asset-1.txt"), "private, no-store");
  assert.equal(await policy("/compact-preview/records"), "private, no-store");
}));

test("dual: a fallback served during a candidate outage is never cacheable", async () => withCompact(async (f) => {
  const strip = (key) => key.replace(`releases/${f.releaseId}/objects/`, "objects/");
  let failing = null;
  const candidate = { prepare(sql) { if (failing?.test(sql)) throw new Error("D1 unavailable"); return f.env.DB.prepare(sql); } };
  const env = { ...f.env, PUBLIC_SERVING_MODE: "dual", COMPACT_CANDIDATE: candidate,
    PUBLIC_OBJECTS: { get: (key) => f.env.PUBLIC_OBJECTS.get(strip(key)), head: (key) => f.env.PUBLIC_OBJECTS.head(strip(key)) } };
  const legacy = async () => new Response(JSON.stringify({ ok: true, results: [{ asset_id: "asset-1" }] }),
    { headers: { "content-type": "application/json", "cache-control": "public, max-age=300" } });
  const policy = async (path, broken, bindings = env) => {
    failing = broken;
    const response = await dualFetch(new Request(`https://fixture.test${path}`), bindings, legacy);
    assert.equal(response.status, 200, path);
    return response.headers.get("cache-control");
  };
  assert.equal(await policy("/records/asset-1", /SELECT active_release_id FROM public_release_state/), "no-store", "pointer read");
  assert.equal(await policy("/records/asset-1", /release_layouts|release_records|release_membership/), "no-store", "record membership read");
  assert.equal(await policy("/methods", /site_schema_info/), "no-store", "methods");
  // Only the lookup that marks main-catalogue results fails; everything before it succeeds.
  assert.equal(await policy("/api/search?q=tailneedle", /json_each/), "no-store", "result membership read");
  const { COMPACT_CANDIDATE, ...absent } = env;
  assert.equal(await policy("/records/asset-1", null, absent), "public, max-age=300", "no candidate is not an outage");
}));

test("a caller cannot write into another URL's cache entry", async () => withCompact(async (f, env) => {
  for (const name of ["__cv", "__rel", "__active", "__beta"]) {
    const response = await get(env, `/records?${name}=ATTACKERTEXT`);
    assert.equal(cacheState(response), null, name);
    await response.arrayBuffer();
  }
  assert.equal(store.size, 0);
  assert.doesNotMatch(await (await get(env, "/records")).text(), /ATTACKERTEXT/);
}));
