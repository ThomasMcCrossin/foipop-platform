// The local quick start: seed a throwaway directory, then serve it with the `local` config.
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import config from "../cloudflare.config.ts";

const script = fileURLToPath(new URL("../scripts/seed-local.mjs", import.meta.url));
const run = (...args) => spawnSync(process.execPath, ["--experimental-strip-types", script, ...args], { encoding: "utf8" });

test("seed:local refuses remote targets and unknown arguments", () => {
  for (const args of [["--remote"], ["--mode", "production"], ["--persist-to"]]) {
    const result = run(...args);
    assert.equal(result.status, 2, `${args.join(" ")}: ${result.stderr}`);
    assert.match(result.stderr, /local only/);
  }
});

test("a seeded local Worker is healthy and serves the demo records", async () => {
  const state = mkdtempSync(join(tmpdir(), "foipop-seed-"));
  let mf;
  try {
    // Twice: seeding must be safe to repeat.
    for (let i = 0; i < 2; i += 1) execFileSync(process.execPath, ["--experimental-strip-types", script, "--persist-to", state]);
    const { env } = config({ mode: "local" }).worker;
    const of = (type) => Object.entries(env).filter(([, binding]) => binding.type === type);
    const compiled = await build({ entryPoints: [fileURLToPath(new URL("./index.ts", import.meta.url))], bundle: true, write: false, format: "esm", target: "es2022" });
    mf = new Miniflare({
      ...convertV4MiniflareOptions({
        modules: true, script: compiled.outputFiles[0].text, compatibilityDate: "2026-07-04",
        bindings: Object.fromEntries(of("text").map(([name, binding]) => [name, binding.value])),
        d1Databases: Object.fromEntries(of("d1").map(([name, binding]) => [name, binding.id])),
        r2Buckets: Object.fromEntries(of("r2").map(([name, binding]) => [name, binding.name])),
      }),
      resourcePersistencePath: join(state, "v3"), telemetry: { enabled: false },
    });
    const get = async (path) => {
      const response = await mf.dispatchFetch(`http://localhost:8787${path}`);
      const body = await response.text();
      assert.equal(response.status, 200, `${path}: ${body.slice(0, 300)}`);
      return body;
    };

    assert.equal(JSON.parse(await get("/health")).ok, true);
    for (const path of ["/", "/records"]) {
      const html = await get(path);
      assert.equal(new Set(html.match(/data-record-id="demo-[a-z-]+"/g)).size, 4, path);
      assert.match(html, /Demo: /);
    }
    const expected = {
      "demo-clean-page": /trail maintenance/,
      "demo-poor-scan": /OCR/,
      "demo-redaction": /\[REDACTED/,
      "demo-table": /Culvert/,
    };
    for (const [id, text] of Object.entries(expected)) {
      const page = await get(`/records/${id}`);
      assert.match(page, /Demo: /);
      assert.match(page, text, id);
      assert.match(page, /https:\/\/example\.org\//);
      assert.match(await get(`/records/${id}.txt`), text, id);
      assert.match(await get(`/records/${id}.md`), /Demo: /);
      assert.match(JSON.parse(await get(`/records/${id}.json`)).title, /^Demo: /);
    }
    assert.match(await get("/records/demo-poor-scan"), /may contain errors/);
    assert.match(await get("/records/demo-table"), /<table>[\s\S]*Culvert/);
    const found = JSON.parse(await get("/api/search?q=culvert"));
    assert.deepEqual([...new Set(found.results.map((row) => row.asset_id))], ["demo-table"]);
  } finally {
    await mf?.dispose();
    rmSync(state, { recursive: true, force: true });
  }
});
