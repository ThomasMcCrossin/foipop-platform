// Measure D1 rows_read for compact search and record membership at corpus scale on local
// workerd D1 (Miniflare). Synthetic data only; never opens a corpus database.
//
//   node --experimental-strip-types scripts/measure-compact-search.mjs \
//     --records 5904 --depth 49 [--impl src/compact-search.ts] [--schema ../../schema/public_compact_d1.sql] --out DIR
//
// --impl/--schema select the code under test, so a prior revision (git show REV:path > file)
// can be measured on identical data. Prints one JSON object of rows_read per request.
import { DatabaseSync } from "node:sqlite";
import { readFileSync, mkdirSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createHash } from "node:crypto";
import { parseArgs } from "node:util";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";

const { values: args } = parseArgs({ options: {
  records: { type: "string", default: "5904" }, depth: { type: "string", default: "49" },
  impl: { type: "string", default: new URL("../src/compact-search.ts", import.meta.url).pathname },
  schema: { type: "string", default: new URL("../../../schema/public_compact_d1.sql", import.meta.url).pathname },
  out: { type: "string" }, explain: { type: "string" } } });
const N = Number(args.records), DEPTH = Number(args.depth);
const hash = (v) => createHash("sha256").update(v).digest("hex");
const search = await import(resolve(args.impl));

// Deterministic synthetic corpus: ~8.5 segments and ~18 facet rows per record, 40 organizations,
// one term in every record, one in ten records, one in 0.2% of records.
const src = new DatabaseSync(":memory:");
src.exec(readFileSync(args.schema, "utf8"));
const levels = Array.from({ length: DEPTH }, (_, i) => `level-${String(i).padStart(3, "0")}`);
const perLevel = DEPTH > 1 ? Math.floor(N * 0.97 / (DEPTH - 1) / 1.1) : 0;
const rootCount = N - perLevel * (DEPTH - 1);
const ins = (table, row) => src.prepare(`INSERT INTO ${table} (${Object.keys(row).join(",")}) VALUES (${Object.keys(row).map(() => "?").join(",")})`).run(...Object.values(row));
for (const id of levels) ins("public_releases", { release_id: id, schema_sha256: hash("s"), input_generation_sha256: hash("g"), sealed_payload_sha256: hash(id),
  manifest_key: `releases/${id}/release-manifest.json`, manifest_sha256: hash(id + "m"), sentinel_key: `releases/${id}/release-sentinel.json`,
  sentinel_sha256: hash(id + "s"), manifest_json: "{}", status: "active", created_at: "2026-01-01T00:00:00Z" });
let segment = 1;
const version = (rid, n) => hash(`${rid} v${n}`);
function addRecord(rid, n, i) {
  const sv = hash(`${rid} search`), av = version(rid, n);
  if (n === 0) {
    const count = 1 + (i % 16);
    ins("record_search_sets", { record_id: rid, search_version: sv, contract: "synthetic", segment_count: count });
    for (let o = 0; o < count; o++) {
      const words = [o === 0 ? "everyterm" : "body", i % 10 === 0 && o === count - 1 ? "tenthterm" : "text", i % 500 === 0 ? "rareterm" : "plain"];
      const body = `${words.join(" ")} ${"filler words of a public record ".repeat(20)}`;
      ins("record_search_segments", { id: segment++, record_id: rid, search_version: sv, ordinal: o, first_block_id: "b", last_block_id: "b",
        content_layer: "source", anchor_map_json: "[[0,\"b\"]]", body, text_sha256: hash(body) });
    }
  }
  ins("records", { record_id: rid, artifact_version: av, search_version: sv, title: `Record ${rid}`, request_number: `FOI-${i}`,
    organization: `Org-${i % 40}`, published_date: `20${10 + (i % 16)}-${String(1 + (i % 12)).padStart(2, "0")}-01`,
    official_source_url: null, official_pdf_url: null, quality_json: "{}", record_hash: av, artifact_manifest_key: `objects/sha256/${av}`, artifact_manifest_sha256: av });
  const facets = [["source_type", "foipop"], ["organization", `Org-${i % 40}`], ["ocr_quality", ["good", "uncertain", "poor"][i % 3]],
    ["confidence_bucket", ["high", "medium", "low"][i % 3]], ["redaction_presence", i % 2 ? "present" : "unknown"],
    ["source_availability", "available"], ...Array.from({ length: 12 }, (_, k) => ["public_warning", `Warning ${(i + k) % 30}`]),
    ...(i % 500 === 7 ? [["public_warning", "Rare warning"]] : [])];
  for (const [facet, value] of facets) ins("record_facets", { record_id: rid, artifact_version: av, facet, value });
  return av;
}
const members = new Map();
let next = 0;
for (let li = 0; li < DEPTH; li++) {
  const level = levels[li], fresh = li === 0 ? rootCount : perLevel, changed = li === 0 ? 0 : Math.floor(perLevel / 10);
  for (let k = 0; k < fresh; k++) { const rid = `rec-${next}`; members.set(rid, addRecord(rid, 0, next)); next++; }
  for (let k = 0; k < changed; k++) { const i = (li * 7919 + k * 104729) % rootCount; const rid = `rec-${i}`; members.set(rid, addRecord(rid, li, i)); }
  for (const [rid, av] of members) {
    const prior = src.prepare("SELECT 1 FROM release_membership WHERE record_id=? AND artifact_version=?").get(rid, av);
    if (!prior) ins("release_membership", { release_id: level, record_id: rid, artifact_version: av });
  }
  // Also a legacy-style full membership for the same population at the last level.
  if (li === DEPTH - 1) for (const [rid, av] of members) ins("release_records", { release_id: level, record_id: rid, artifact_version: av });
}
for (const [table, n] of [["records", 0], ["record_facets", 0], ["record_search_segments", 0], ["release_membership", 0]])
  console.error(table, src.prepare(`SELECT count(*) AS n FROM ${table}`).get().n);

const root = args.out ?? mkdtempSync(join(tmpdir(), "foipop-measure-"));
mkdirSync(root, { recursive: true });
const output = mkdtempSync(join(root, "mf-"));
const mf = new Miniflare({ ...convertV4MiniflareOptions({ modules: true, script: "export default { fetch() { return new Response('') } }",
  compatibilityDate: "2026-07-04", d1Databases: ["DB"] }), resourcePersistencePath: join(output, "state"), resourceTmpPath: join(output, "scratch"),
  telemetry: { enabled: false } });
try {
  const db = await mf.getD1Database("DB");
  for (const row of src.prepare("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'record_search_fts_%' ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END, rowid").all())
    await db.prepare(row.sql).run();
  for (const table of ["public_releases", "record_search_sets", "records", "record_search_segments", "record_facets", "release_membership", "release_records"]) {
    const rows = src.prepare(`SELECT * FROM ${table}`).all();
    for (let i = 0; i < rows.length; i += 500) {
      await db.batch(rows.slice(i, i + 500).map((row) => db.prepare(`INSERT INTO ${table} (${Object.keys(row).join(",")}) VALUES (${Object.keys(row).map(() => "?").join(",")})`).bind(...Object.values(row))));
    }
  }
  let read = 0;
  const wrap = (stmt, sql, binds = []) => ({ bind: (...v) => wrap(stmt.bind(...v), sql, v),
    async all() {
      const r = await stmt.all(); read += r.meta.rows_read;
      if (args.explain) {
        const plan = await db.prepare(`EXPLAIN QUERY PLAN ${sql}`).bind(...binds).all();
        console.error(`--- rows_read ${r.meta.rows_read}\n${sql.replace(/\s+/g, " ").slice(0, 300)}\n${plan.results.map((p) => `  ${p.id}/${p.parent} ${p.detail}`).join("\n")}`);
      }
      return r;
    },
    async first() { const r = await stmt.all(); read += r.meta.rows_read; return r.results[0] ?? null; },
    async run() { const r = await stmt.run(); read += r.meta.rows_read; return r; } });
  const counted = { prepare: (sql) => wrap(db.prepare(sql), sql) };
  const measure = async (fn) => { read = 0; const value = await fn(); return { rows_read: read, value }; };
  const layout = { releaseId: levels.at(-1), lineage: levels };
  const legacyScope = { releaseId: levels.at(-1), lineage: null };
  const result = { records: N, depth: DEPTH, members: members.size, impl: args.impl, schema_sha256: hash(readFileSync(args.schema)), requests: {} };
  const requests = { catalogue: "", "catalogue offset 1000": "offset=1000", "organization filter": "organization=Org-7",
    "facet filter": "ocr_quality=poor", "q rare (0.2%)": "q=rareterm", "q tenth (10%)": "q=tenthterm", "q every record": "q=everyterm",
    "q every record + organization": "q=everyterm&organization=Org-7", "q two terms": "q=everyterm+tenthterm",
    "catalogue oldest": "sort=oldest", "catalogue oldest offset 1000": "sort=oldest&offset=1000", "q rare oldest": "q=rareterm&sort=oldest",
    "q every record oldest": "q=everyterm&sort=oldest", "organization filter oldest": "organization=Org-7&sort=oldest",
    "year=2025": "year=2025", "year=2025 oldest": "year=2025&sort=oldest", "from/to range": "from=2021-03-01&to=2021-08-31",
    "year + organization": "year=2025&organization=Org-7", "year + redaction present": "year=2025&redaction_presence=present",
    "year + q rare": "year=2025&q=rareterm", "rare facet (0.2%)": "public_warning=Rare+warning", "rare facet + year": "public_warning=Rare+warning&year=2025",
    "mid facet (40%)": "public_warning=Warning+7", "dense facet (redaction present)": "redaction_presence=present" };
  for (const [scopeName, scope] of [["layout", layout], ["legacy release_records", legacyScope]]) {
    for (const [name, query] of Object.entries(requests)) {
      if (args.explain && name !== args.explain) continue;
      const { rows_read, value } = await measure(() => search.compactSearch(counted, new URL(`https://x.test/records?${query}`), scope,
        // A layout release's sealed facet counts come from its cached R2 presentation index.
        async () => scope.lineage ? [] : null));
      result.requests[`${scopeName}: ${name}`] = { rows_read, results: value.results.length, has_more: value.has_more,
        facet_rows: value.facets.length, ...(value.facets_complete === undefined ? {} : { facets_complete: value.facets_complete }) };
    }
    for (const rid of ["rec-1", `rec-${N - 1}`]) {
      const { rows_read, value } = await measure(() => search.memberRecord(counted, scope, rid));
      result.requests[`${scopeName}: member ${rid}`] = { rows_read, found: !!value };
    }
  }
  console.log(JSON.stringify(result, null, 1));
} finally { await mf.dispose(); }
