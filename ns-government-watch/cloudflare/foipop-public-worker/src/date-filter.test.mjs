import assert from "node:assert/strict";
import { test } from "node:test";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import worker from "./index.ts";
import { fixture, schemaPath } from "./compact-fixture.mjs";
import { compactSearch, memberPredicate, pageQuery, searchFilter, QueryError } from "./compact-search.ts";

const url = (query) => new URL(`https://x.test/records?${query}`);
const SCOPE = { releaseId: "rel", lineage: null };

// Synthetic catalogue: one record per month of 2024 and 2025 plus a few boundary dates.
function catalogue() {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(schemaPath, "utf8"));
  db.exec("PRAGMA foreign_keys = OFF");
  const dates = [];
  for (const y of [2024, 2025]) for (let m = 1; m <= 12; m++) dates.push(`${y}-${String(m).padStart(2, "0")}-15`);
  dates.push("2024-12-31", "2025-01-01", "2025-12-31", "2026-01-01");
  dates.forEach((published_date, i) => {
    const id = `rec-${String(i).padStart(2, "0")}`, av = `av-${i}`, org = i % 2 ? "Health" : "Justice";
    db.prepare(`INSERT INTO records (record_id, artifact_version, title, request_number, organization, published_date, quality_json,
      search_version, record_hash, artifact_manifest_key, artifact_manifest_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?)`)
      .run(id, av, `Title ${i}`, `REQ-${i}`, org, published_date, "{}", "sv", av, "k", "s");
    db.prepare("INSERT INTO release_records (release_id, record_id, artifact_version) VALUES ('rel', ?, ?)").run(id, av);
    const facets = [["source_type", "foipop"], ["redaction_presence", i % 3 ? "unknown" : "present"], ["ocr_quality", i === 5 ? "poor" : "good"]];
    if (i % 4 === 0) facets.push(["exemption", "20(1)"]);
    if (i % 5 === 0) facets.push(["has_tables", "1"]);
    if (i === 7) facets.push(["has_visuals", "1"]);
    for (const [facet, value] of facets) db.prepare("INSERT INTO record_facets (record_id, artifact_version, facet, value) VALUES (?,?,?,?)").run(id, av, facet, value);
  });
  // D1-shaped wrapper over node:sqlite.
  const d1 = { prepare(sql) { let args = []; return { bind(...v) { args = v; return this; },
    async first() { return db.prepare(sql).get(...args) ?? null; }, async all() { return { results: db.prepare(sql).all(...args) }; } }; } };
  return { db, d1 };
}
const dates = async (d1, query) => (await compactSearch(d1, url(`${query}&limit=100`), SCOPE)).results.map((r) => r.published_date);

test("year= is the half-open calendar year", async () => {
  const { db, d1 } = catalogue();
  const got = await dates(d1, "year=2025");
  assert.equal(got.length, 14);
  assert.ok(got.every((d) => d.startsWith("2025-")), got.join());
  assert.ok(got.includes("2025-01-01") && got.includes("2025-12-31"));
  assert.equal((await dates(d1, "year=1999")).length, 0);
  db.close();
});

test("from= and to= are inclusive, either or both", async () => {
  const { db, d1 } = catalogue();
  assert.deepEqual(await dates(d1, "from=2025-12-01&sort=oldest"), ["2025-12-15", "2025-12-31", "2026-01-01"]);
  assert.deepEqual(await dates(d1, "to=2024-01-15&sort=oldest"), ["2024-01-15"]);
  assert.deepEqual(await dates(d1, "from=2024-12-31&to=2025-01-01&sort=oldest"), ["2024-12-31", "2025-01-01"]);
  assert.deepEqual(await dates(d1, "from=2025-06-15&to=2025-06-15"), ["2025-06-15"]);
  db.close();
});

test("dates compose with organization, facets, q and sort", async () => {
  const { db, d1 } = catalogue();
  const all = await compactSearch(d1, url("year=2025&limit=100"), SCOPE);
  const health = await compactSearch(d1, url("year=2025&organization=Health&limit=100"), SCOPE);
  assert.ok(health.results.length > 0 && health.results.length < all.results.length);
  assert.ok(health.results.every((r) => r.organization === "Health" && r.published_date.startsWith("2025-")));
  const red = await compactSearch(d1, url("from=2025-01-01&to=2025-12-31&redaction_presence=present&limit=100"), SCOPE);
  assert.ok(red.results.length > 0 && red.results.every((r) => r.published_date.startsWith("2025-")));
  const both = await compactSearch(d1, url("year=2025&organization=Health&redaction_presence=present&limit=100"), SCOPE);
  assert.ok(both.results.length < Math.min(health.results.length, red.results.length) + 1);
  const title = await compactSearch(d1, url("year=2025&q=REQ-1&limit=100"), SCOPE);
  assert.ok(title.results.length > 0 && title.results.every((r) => r.published_date.startsWith("2025-") && r.request_number.includes("REQ-1")));
  const newest = (await dates(d1, "year=2025&sort=newest")), oldest = (await dates(d1, "year=2025&sort=oldest"));
  assert.deepEqual(newest, [...oldest].reverse());
  assert.equal(all.matched_count, 14, "filtered counts are exact");
  db.close();
});

test("malformed known date filters are QueryErrors; unknown params are ignored", () => {
  for (const q of ["year=abc", "year=25", "year=20255", "from=2025-99-99", "to=2025-02-30", "from=2025-1-1", "from=2025-06-02&to=2025-06-01",
    "year=2025&from=2025-01-01", "year=2025&to=2025-12-31"])
    assert.throws(() => searchFilter(url(q)), QueryError, q);
  assert.doesNotThrow(() => searchFilter(url("utm_source=x&fbclid=y&year=2025")));
  assert.equal(searchFilter(url("utm_source=x")).filtered, false);
});

test("served over HTTP: 400 on bad dates, 200 with date filters and ignored utm_source", async () => {
  const f = fixture();
  try {
    const get = (path) => worker.fetch(new Request(`https://fixture.test${path}`), f.env);
    for (const q of ["year=abc", "from=2025-99-99", "from=2026-02-01&to=2026-01-01", "year=2026&from=2026-01-01"])
      for (const route of ["/api/search", "/records"]) assert.equal((await get(`${route}?${q}`)).status, 400, `${route}?${q}`);
    const hit = await get("/api/search?year=2026&utm_source=newsletter&fbclid=abc");
    assert.equal(hit.status, 200);
    const total = (await (await get("/api/search")).json()).results.length;
    assert.ok(total > 0);
    assert.equal((await hit.json()).results.length, total);
    const miss = await get("/api/search?year=2025");
    assert.equal(miss.status, 200);
    assert.equal((await miss.json()).results.length, 0);
    assert.equal((await get("/records?utm_source=x")).status, 200);
    assert.equal((await (await get("/api/search?from=2026-01-01&to=2026-01-01")).json()).results.length, total);
  } finally { f.close(); }
});

test("EXPLAIN QUERY PLAN: date filters range-search records_catalogue, never scan the table", () => {
  const { db } = catalogue();
  for (const q of ["year=2025", "from=2025-03-01&to=2025-04-30", "from=2025-03-01", "to=2025-04-30", "year=2025&organization=Health&redaction_presence=present"]) {
    for (const sort of ["newest", "oldest"]) {
      const { where, bindings } = searchFilter(url(q));
      const member = memberPredicate(SCOPE);
      const page = pageQuery(sort, `FROM records r WHERE ${where} AND ${member.sql}`, [...bindings, ...member.bindings], 26, 0);
      const plan = db.prepare(`EXPLAIN QUERY PLAN ${page.sql}`).all(...page.bindings).map((r) => r.detail);
      const base = plan.filter((l) => /^(SCAN|SEARCH) r\b/.test(l));
      assert.ok(base.length > 0, plan.join("\n"));
      // Every branch seeks the index; the undated (NULL / '') branches of sort=oldest seek by equality.
      for (const line of base) assert.match(line, /^SEARCH r USING (COVERING )?INDEX (records_catalogue \(published_date|records_organization \(organization=\? AND published_date)[<>=]/, `${q} ${sort}: ${line}`);
      assert.ok(base.some((l) => /published_date[<>]/.test(l)), `${q} ${sort}: a date range bound is used\n${plan.join("\n")}`);
      assert.ok(!plan.some((l) => /^SCAN records\b/.test(l)), `${q} ${sort}: full scan`);
    }
  }
  db.close();
});

test("a facet filter reads the value's index once, for a rare value and a dense one", async () => {
  const { db, d1 } = catalogue();
  const seen = [];
  const spy = { prepare(sql) { seen.push(sql); return d1.prepare(sql); } };
  const result = await compactSearch(spy, url("ocr_quality=poor&limit=100"), SCOPE);
  assert.equal(result.results.length, 1);
  const facetPredicate = () => seen.find((s) => s.includes("FROM records r WHERE") && s.includes("record_facets"));
  assert.match(facetPredicate(), /\(r\.record_id, r\.artifact_version\) IN \(SELECT f\.record_id, f\.artifact_version FROM record_facets f/);
  assert.doesNotMatch(facetPredicate(), /EXISTS \(SELECT 1 FROM record_facets f\s+WHERE f\.record_id = r\.record_id/);
  // A filter that matches a handful of records still reports complete, exact facets.
  assert.equal(result.facets_complete, true);
  const poor = result.facets.find((f) => f.facet === "ocr_quality");
  assert.equal(poor.value, "poor");
  assert.equal(poor.result_count, 1);
  // A value on nearly every record takes the same single seek per row, never a scan of facets.
  db.exec("UPDATE record_facets SET value = 'dense' WHERE facet = 'ocr_quality'");
  seen.length = 0;
  const dense = await compactSearch(spy, url("ocr_quality=dense&limit=100"), SCOPE);
  assert.ok(dense.results.length > 1);
  assert.match(facetPredicate(), /\(r\.record_id, r\.artifact_version\) IN \(SELECT f\.record_id, f\.artifact_version FROM record_facets f/);
  db.close();
});

test("Wave 3 facets: exemption, has_tables, has_visuals filter and compose (#120)", async () => {
  const { db, d1 } = catalogue();
  const ids = async (q) => (await compactSearch(d1, url(`${q}&limit=100`), SCOPE)).results.map((r) => r.record_id).sort();
  const ex = await ids("exemption=20(1)");
  assert.deepEqual(ex, ["rec-00", "rec-04", "rec-08", "rec-12", "rec-16", "rec-20", "rec-24"]);
  assert.deepEqual(await ids("exemption=s.%2020(1)"), ex, "s. prefix and spaces normalise to the stored code");
  assert.deepEqual(await ids("has_tables=1"), ["rec-00", "rec-05", "rec-10", "rec-15", "rec-20", "rec-25"]);
  assert.deepEqual(await ids("has_visuals=1"), ["rec-07"]);
  assert.deepEqual(await ids("exemption=20(1)&has_tables=1"), ["rec-00", "rec-20"]);
  assert.deepEqual(await ids("exemption=20(1)&year=2024"), ["rec-00", "rec-04", "rec-08", "rec-24"]);
  for (const bad of ["exemption=99(9)", "exemption=20(1)&exemption=21(1)", "has_tables=1&has_tables=1", "exemption=drop", "has_tables=0", "has_visuals=true"])
    await assert.rejects(compactSearch(d1, url(bad), SCOPE), (e) => e instanceof QueryError && e.message === "invalid_facet_value", bad);
  db.close();
});
