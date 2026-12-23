// Wave A legacy-records-methods-shell (#120): legacy date filters, card/filter clickability,
// footer, quick topics and /methods links, run against the real legacy D1 schema.
import assert from "node:assert/strict";
import { test } from "node:test";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import worker, { dateScope, siteFooter, methodsContent } from "./index.ts";

const schema = readFileSync(new URL("../../../schema/public_d1.sql", import.meta.url), "utf8");

function sqliteEnv(documents) {
  const db = new DatabaseSync(":memory:");
  db.exec(schema);
  for (const d of documents) {
    const row = {
      document_id: `foipop:${d.id}`, source_family: "foipop", asset_id: d.id, title: `Record ${d.id}`,
      canonical_route: `/records/${d.id}`, created_at: "2026-01-01", updated_at: "2026-01-01",
      request_number: `2020-${d.id}`, description: "moose", decision_maker_raw: "HEA, Health",
      source_type: d.source_type ?? "Media", date_closed: d.closed ?? null, sort_date: d.sort ?? d.closed ?? null
    };
    db.prepare(`INSERT INTO documents (${Object.keys(row).join(",")}) VALUES (${Object.keys(row).map(() => "?").join(",")})`).run(...Object.values(row));
  }
  const calls = [];
  const env = {
    SITE_TITLE: "Nova Scotia FOIPOP Records", PUBLIC_BASE_URL: "https://fixture.test",
    DB: { prepare(sql) { let args = []; const call = { sql, args }; calls.push(call);
      return { bind(...v) { args = v; call.args = v; return this; },
        async all() { return { results: db.prepare(sql).all(...args) }; },
        async first() { return db.prepare(sql).get(...args) ?? null; } }; } },
    PUBLIC_OBJECTS: { async get() { return null; }, async head() { return null; } }
  };
  return { env, db, calls };
}
const fixture = () => sqliteEnv([
  { id: "a2021", closed: "12/20/2021" }, { id: "a2024", closed: "07/08/2024" }, { id: "b2025", closed: "2025-03-02", source_type: "Political Party" },
  { id: "c2025", closed: "12/31/2025" }, { id: "nodt" }
]);
const get = (env, path) => worker.fetch(new Request(`https://fixture.test${path}`), env);
const html = async (env, path) => (await get(env, path)).text();
const ids = (body) => [...body.matchAll(/data-record-id="([^"]+)"/g)].map((m) => m[1]);

test("dateScope: year/from/to ranges, intersection, and strict errors", () => {
  const q = (s) => dateScope(new URLSearchParams(s));
  assert.deepEqual(q("year=2025"), { lower: "2025-01-01", upper: "2026-01-01" });
  assert.deepEqual(q("from=2021-08-31&to=2024-11-26"), { lower: "2021-08-31", upper: "2024-11-27" });
  assert.deepEqual(q("year=2025&to=2025-06-30"), { lower: "2025-01-01", upper: "2025-07-01" });
  assert.deepEqual(q("utm_source=x&foo=bar"), { lower: undefined, upper: undefined });
  assert.equal(q("year=25").error, "invalid_year");
  assert.equal(q("from=2021-02-30").error, "invalid_from");
  assert.equal(q("to=yesterday").error, "invalid_to");
  assert.equal(q("from=2024-01-02&to=2024-01-01").error, "inverted_date_range");
});

test("legacy /records and /api/search apply year/from/to; bad values are 400, unknown params are not", async () => {
  const { env } = fixture();
  assert.deepEqual(ids(await html(env, "/records?year=2025")).sort(), ["b2025", "c2025"]);
  assert.deepEqual(ids(await html(env, "/records?from=2021-12-20&to=2024-07-08")).sort(), ["a2021", "a2024"]);
  assert.deepEqual(ids(await html(env, "/records?year=2025&sort=oldest")), ["b2025", "c2025"]);
  const api = await (await get(env, "/api/search?year=2024")).json();
  assert.deepEqual([...new Set(api.results.map((r) => r.asset_id))], ["a2024"]);
  for (const bad of ["year=20x5", "from=2024-13-01", "to=2024-1-1", "from=2025-01-02&to=2025-01-01"]) {
    assert.equal((await get(env, `/records?${bad}`)).status, 400, bad);
    assert.equal((await get(env, `/api/search?q=moose&${bad}`)).status, 400, bad);
  }
  assert.equal((await get(env, "/records?utm_source=newsletter&year=2025")).status, 200);
});

test("date filters keep the sort-key index and avoid a temp B-tree", async () => {
  const { env, db, calls } = fixture();
  for (const [path, dir] of [["/records?year=2025", "desc"], ["/records?from=2021-01-01&to=2024-12-31&sort=oldest", "asc"]]) {
    calls.length = 0;
    await get(env, path);
    const page = calls.find(({ sql }) => /FROM documents/.test(sql) && /LIMIT \? OFFSET \?/.test(sql));
    assert.match(page.sql, /IS NULL\) = 0 AND .*>= \? AND .*< \?/s, path);
    const plan = db.prepare(`EXPLAIN QUERY PLAN ${page.sql}`).all(...page.args).map((r) => r.detail).join(" | ");
    // The mandated `(key IS NULL) = 0` equality turns the range into a bounded index SEARCH
    // (only matching rows are read); the final ORDER BY then sorts just that bounded set.
    assert.match(plan, /SEARCH documents USING (COVERING )?INDEX idx_documents_sort_key_(asc|desc) \(<expr>=\? AND <expr>>/, `${path} (${dir}): ${plan}`);
    assert.doesNotMatch(plan, /SCAN documents/, `${path}: ${plan}`);
  }
});

test("legacy cards link requester type and year; chips are removable and outside <summary>", async () => {
  const { env } = fixture();
  const body = await html(env, "/records?year=2025&source_type=Political%20Party&decision_maker=HEA%2C%20Health");
  assert.match(body, /<a class="meta-badge scope-link" href="\/records\?source_type=Political%20Party"/);
  assert.match(body, /href="\/records\?year=2025"[^>]*>All 2025<\/a>/);
  const summary = body.match(/<summary>Filter[\s\S]*?<\/summary>/)[0];
  assert.doesNotMatch(summary, /<a /);
  const chips = [...body.matchAll(/<a class="filter-chip filter-chip--active" href="([^"]+)"/g)].map((m) => m[1]);
  assert.equal(chips.length, 3);
  assert.ok(chips.some((h) => !h.includes("year=") && h.includes("source_type=") && h.includes("decision_maker=")), "year chip drops only year");
  assert.ok(chips.some((h) => h.includes("year=") && !h.includes("source_type=") && h.includes("decision_maker=")), "requester chip drops only source_type");
  const paged = await html(env, "/records?year=2025&limit=1");
  const next = paged.match(/rel="next" href="([^"]+)"/)[1];
  const fromPage2 = await html(env, next.replace("#catalogue-results", "").replace(/&amp;/g, "&"));
  assert.ok([...fromPage2.matchAll(/filter-chip--active" href="([^"]+)"/g)].every((m) => !m[1].includes("offset=")), "chips reset offset");
});

test("sort indicator toggles newest/oldest, keeping filters and resetting offset", async () => {
  const { env } = fixture();
  const newest = await html(env, "/records?year=2025&offset=1");
  assert.match(newest, /<a class="scope-link" href="\/records\?year=2025&amp;sort=oldest"[^>]*>newest first<\/a>/);
  const oldest = await html(env, "/records?year=2025&sort=oldest");
  assert.match(oldest, /href="\/records\?year=2025&amp;sort=newest"[^>]*>oldest first<\/a>/);
});

test("footer links data tables to /datasets and keeps the TMC credit", () => {
  const footer = siteFooter();
  assert.match(footer, /<a href="\/methods">How this site works<\/a> · <a href="\/datasets">Download data tables<\/a>/);
  assert.equal((footer.match(/href="\/methods"/g) ?? []).length, 1);
  assert.match(footer, /class="tmc-credit"/);
  assert.match(footer, /TMC Solutions/);
});

test("home quick topics offer the 2025 and redacted subsets", async () => {
  const { env } = fixture();
  const body = await html(env, "/records");
  assert.match(body, /<a href="\/records\?year=2025">2025 releases<\/a>/);
  assert.match(body, /<a href="\/records\?redaction_presence=present">Redacted releases<\/a>/);
});

test("methods examples link to real subsets; #developers links only to /developers and /openapi.json", () => {
  const m = methodsContent();
  for (const href of ["/records?q=hospital", "/records?year=2025", "/records?from=2021-08-31&amp;to=2024-11-26", "/records?source_type=Media", "/records?redaction_presence=present", "/datasets"]) {
    assert.ok(m.includes(`href="${href}"`), href);
  }
  const developers = m.slice(m.indexOf('<h2 id="developers">'));
  const next = developers.indexOf("<h2", 1);
  const section = next === -1 ? developers : developers.slice(0, next);
  const links = [...section.matchAll(/<a href="([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(links, ["/developers", "/openapi.json"]);
});
