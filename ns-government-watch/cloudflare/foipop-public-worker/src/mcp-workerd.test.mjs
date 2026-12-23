// #122: workerd may call pull() before an async start() settles, which Node never does,
// so the gzip MCP read path is exercised in real workerd (Miniflare), not only in Node.
import assert from "node:assert/strict";
import { test } from "node:test";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import { build } from "esbuild";

test("review #122: gzip text window decodes in workerd and stops reading early", async () => {
  const compiled = await build({ entryPoints: [new URL("./mcp-workerd-probe.ts", import.meta.url).pathname], bundle: true, write: false, format: "esm", target: "es2022" });
  const mf = new Miniflare({ ...convertV4MiniflareOptions({ modules: true, script: compiled.outputFiles[0].text, compatibilityDate: "2026-07-04" }), telemetry: { enabled: false } });
  try {
    const out = await (await mf.dispatchFetch("http://probe/")).json();
    assert.equal(out.status, 200);
    assert.equal(out.err, undefined);
    assert.notEqual(out.isError, true);
    assert.equal(out.len, 1000);
    assert.equal(out.exact, true);
    assert.equal(out.next, 1000);
    assert.ok(out.pulled < out.chunks, `pulled ${out.pulled} of ${out.chunks} chunks`);
    assert.equal(out.cancelled, true);
  } finally { await mf.dispose(); }
});
