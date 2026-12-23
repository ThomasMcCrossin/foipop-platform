// Offline workerd fixture server. No credentials, remote bindings or corpus reads.
// COMPACT_SCHEMA_PATH points at D's schema until the sibling PR is integrated.
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import { build } from "esbuild";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { mkdir, mkdtemp, writeFile } from "node:fs/promises";
import { fixture } from "./compact-fixture.mjs";
import { projectionFixture } from "./compact-projection-check.mjs";

const output = process.env.COMPACT_FIXTURE_OUTPUT
  ? resolve(process.env.COMPACT_FIXTURE_OUTPUT)
  : await mkdtemp(join(tmpdir(), "foipop-compact-fixture-"));
await mkdir(output, { recursive: true });
console.log(`FIXTURE_OUTPUT ${output}`);
const f = process.env.COMPACT_PROJECTION_FIXTURE ? projectionFixture(process.env.COMPACT_PROJECTION_FIXTURE) : fixture({ long: true });
const compiled = await build({ entryPoints: [new URL("./index.ts", import.meta.url).pathname], bundle: true, write: false, format: "esm", target: "es2022" });
await writeFile(resolve(output, "worker.mjs"), compiled.outputFiles[0].contents);
const mf = new Miniflare({ ...convertV4MiniflareOptions({ modules: true, script: compiled.outputFiles[0].text,
  host: "127.0.0.1", port: Number(process.env.COMPACT_FIXTURE_PORT ?? 8789),
  compatibilityDate: "2026-07-04", bindings: { SITE_TITLE: f.env.SITE_TITLE, PUBLIC_BASE_URL: "http://127.0.0.1:8789", PUBLIC_RELEASE_ID: f.releaseId, PUBLIC_SERVING_MODE: "compact" },
  d1Databases: ["DB"], r2Buckets: ["PUBLIC_OBJECTS"] }),
  resourcePersistencePath: resolve(output, "state"), resourceTmpPath: resolve(output, "scratch"),
  telemetry: { enabled: false } });
const db = await mf.getD1Database("DB");
const order = ["site_schema_info", "public_releases", "record_search_sets", "records", "release_records", "record_search_segments", "record_search_fts", "record_facets", "release_layouts", "release_membership", "public_release_leases", "public_release_receipts", "public_release_verifications", "public_release_state"];
try {
  for (const table of order) await db.prepare(f.db.prepare("SELECT sql FROM sqlite_master WHERE name=?").get(table).sql).run();
  for (const row of f.db.prepare("SELECT sql FROM sqlite_master WHERE type IN ('index','trigger','view') AND sql IS NOT NULL").all()) await db.prepare(row.sql).run();
  for (const table of order.filter((t) => t !== "record_search_fts")) {
    for (const row of f.db.prepare(`SELECT * FROM ${table}`).all()) {
      const keys = Object.keys(row);
      await db.prepare(`INSERT INTO ${table} (${keys.join(",")}) VALUES (${keys.map(() => "?").join(",")})`).bind(...Object.values(row)).run();
    }
  }
  const bucket = await mf.getR2Bucket("PUBLIC_OBJECTS");
  for (const [key, o] of f.objects) await bucket.put(key, o.bytes, {
    sha256: o.sha256, customMetadata: { sha256: o.sha256 },
    httpMetadata: { contentType: o.content_type, ...(o.content_encoding === "identity" ? {} : { contentEncoding: o.content_encoding }) }
  });
  console.log(`FIXTURE_READY ${await mf.ready}`);
  await new Promise((done) => { process.once("SIGTERM", done); process.once("SIGINT", done); });
} finally { f.close(); await mf.dispose(); }
