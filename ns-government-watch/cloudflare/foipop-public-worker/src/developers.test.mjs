// #122 developer surface: static, mode-independent, no D1/R2 reads.
import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "./index.ts";
import { openApiDocument, developersContent } from "./developers.ts";
import { TOOLS } from "./mcp.ts";

const noStore = { prepare() { throw new Error("D1 must not be read"); } };
const noObjects = { async get() { throw new Error("R2 must not be read"); } };
const envFor = (mode) => ({ SITE_TITLE: "t", PUBLIC_BASE_URL: "https://fixture.test", PUBLIC_SERVING_MODE: mode, DB: noStore, PUBLIC_OBJECTS: noObjects });

for (const mode of ["legacy", "compact", "dual"]) {
  test(`/developers and /openapi.json serve without D1 or R2 in ${mode} mode`, async () => {
    const page = await worker.fetch(new Request("https://fixture.test/developers"), envFor(mode));
    assert.equal(page.status, 200);
    assert.match(page.headers.get("content-type"), /text\/html/);
    const html = await page.text();
    assert.match(html, /https:\/\/fixture\.test\/mcp/);
    assert.match(html, /curl -s &#39;|curl -s 'https:\/\/fixture\.test\/api\/search/);
    assert.match(html, /<a href="\/developers" aria-current="page">Developers<\/a>/);
    assert.doesNotMatch(html, /<a href="\/methods" aria-current="page">/);
    assert.match(html, /class="code-copy"/);
    assert.doesNotMatch(html, /A long command scrolls sideways inside this box\./);
    const script = await worker.fetch(new Request("https://fixture.test/assets/developers.js"), envFor(mode));
    assert.equal(script.status, 200);
    assert.match(script.headers.get("content-type"), /javascript/);
    const scriptText = await script.text();
    assert.doesNotThrow(() => new Function(scriptText));
    const spec = await worker.fetch(new Request("https://fixture.test/openapi.json"), envFor(mode));
    assert.equal(spec.status, 200);
    assert.equal(spec.headers.get("access-control-allow-origin"), "*");
    const doc = await spec.json();
    assert.equal(doc.openapi, "3.1.0");
    assert.equal(doc.servers[0].url, "https://fixture.test");
    const head = await worker.fetch(new Request("https://fixture.test/developers", { method: "HEAD" }), envFor(mode));
    assert.equal(head.status, 200);
    assert.equal(await head.text(), "");
  });
}

test("developer page names every MCP tool and only real examples", () => {
  const html = developersContent("https://foipop.com/");
  for (const tool of TOOLS) assert.ok(html.includes(tool.name), tool.name);
  assert.doesNotMatch(html, /foipop\.com\/\//);
  assert.doesNotMatch(html, /<script/);
});

test("OpenAPI paths are routes the worker serves", () => {
  const doc = openApiDocument("https://foipop.com");
  const paths = Object.keys(doc.paths);
  for (const p of ["/api/search", "/api/records/{id}", "/records/{id}.json", "/records/{id}.txt", "/api/datasets", "/api/transparency", "/mcp", "/health"]) {
    assert.ok(paths.includes(p), p);
  }
  const search = doc.paths["/api/search"].get.parameters.find((x) => x.name === "limit");
  assert.equal(search.schema.maximum, 100);
  assert.ok(doc.paths["/mcp"].post);
  assert.equal(doc.paths["/mcp"].get, undefined);
});
