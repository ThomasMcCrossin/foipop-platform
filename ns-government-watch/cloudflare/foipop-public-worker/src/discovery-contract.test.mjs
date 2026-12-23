// scale-20261013 discovery wave: the journalist audit's search contract (F01-F15),
// run against the real legacy D1 schema in node:sqlite so SQL ordering and filters
// are executed, not just inspected.
import assert from "node:assert/strict";
import { test } from "node:test";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import worker, { queryNotes, isoCatalogueDate, methodsContent, legacyOrder, sortDateKey } from "./index.ts";

const schema = readFileSync(new URL("../../../schema/public_d1.sql", import.meta.url), "utf8");

function sqliteEnv({ documents = [], chunks = [], facets = [] } = {}) {
  const db = new DatabaseSync(":memory:");
  db.exec(schema);
  const insert = (table, row) => db.prepare(`INSERT INTO ${table} (${Object.keys(row).join(",")}) VALUES (${Object.keys(row).map(() => "?").join(",")})`).run(...Object.values(row));
  for (const d of documents) insert("documents", {
    document_id: `foipop:${d.id}`, source_family: "foipop", asset_id: d.id, title: d.title ?? `Record ${d.id}`,
    canonical_route: `/records/${d.id}`, created_at: "2026-01-01", updated_at: "2026-01-01",
    request_number: d.request ?? `2020-${d.id}`, description: d.description ?? null,
    decision_maker_raw: d.dept ?? "HEA, Health", source_type: d.source_type ?? "Media",
    date_closed: d.closed ?? null, sort_date: d.sort ?? d.closed ?? null, official_pdf_url: `https://example.test/${d.id}.pdf`
  });
  chunks.forEach((c, i) => insert("search_chunks", {
    chunk_id: `c${i}`, document_id: `foipop:${c.id}`, chunk_index: c.index ?? i, route: `/records/${c.id}#p0001-c000${i}`,
    snippet: c.snippet, text_source: "ocr", confidence_bucket: "medium", page_type: "text", updated_at: "2026-01-01"
  }));
  for (const f of facets) insert("facet_counts", { facet_name: f[0], facet_value: f[1], route_scope: "all", result_count: f[2], generated_at: "2026-01-01" });
  const calls = [];
  const env = {
    SITE_TITLE: "Nova Scotia FOIPOP Records", PUBLIC_BASE_URL: "https://fixture.test",
    DB: {
      prepare(sql) {
        let args = [];
        const call = { sql, args };
        calls.push(call);
        return {
          bind(...values) { args = values; call.args = values; return this; },
          async all() { return { results: db.prepare(sql).all(...args) }; },
          async first() { return db.prepare(sql).get(...args) ?? null; }
        };
      }
    },
    PUBLIC_OBJECTS: { async get() { return null; }, async head() { return null; } }
  };
  return { env, calls, db };
}
const get = (env, path) => worker.fetch(new Request(`https://fixture.test${path}`), env);
const html = async (env, path) => (await get(env, path)).text();
const visible = (body) => body.replace(/<style>[\s\S]*?<\/style>/g, "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
const ids = (body) => [...body.matchAll(/data-record-id="([^"]+)"/g)].map((m) => m[1]);

const dated = () => sqliteEnv({ documents: [
  { id: "wqqz", closed: "12/20/2021", description: "mainland moose" },
  { id: "x68v", closed: "12/16/2020", description: "moose habitat" },
  { id: "8e3x", closed: "07/08/2024", description: "moose count" },
  { id: "iso1", closed: "2023-11-29", description: "moose plan" },
  { id: "nodt", description: "moose without a date" },
  { id: "pub1", sort: "2018-12-07T02:01:07.000Z", description: "moose published only" }
] });

// review-discovery P1-1 and the approved 2026-10-13 migration: the chronological key is served
// by idx_documents_sort_key_desc/_asc. Without them every page read all documents (and, for
// common words, all chunk probes), so the plan itself is pinned here.
const planOf = (db, sql, args) => db.prepare(`EXPLAIN QUERY PLAN ${sql}`).all(...args).map((r) => r.detail).join(" | ");
test("P1-1: catalogue browse and search use the date-key indexes with no temp B-tree", async () => {
  const { env, db, calls } = dated();
  const cases = [["/records", "desc"], ["/records?q=moose", "desc"], ["/records?sort=oldest", "asc"], ["/records?q=moose&sort=oldest", "asc"],
    ["/records?decision_maker=HEA%2C%20Health&source_type=Media", "desc"]];
  for (const [path, direction] of cases) {
    calls.length = 0;
    await get(env, path);
    const page = calls.find(({ sql }) => /FROM documents/.test(sql) && /LIMIT \? OFFSET \?/.test(sql));
    assert.ok(page.sql.includes(legacyOrder(direction === "asc" ? "oldest" : "newest")), path);
    const plan = planOf(db, page.sql, page.args);
    assert.match(plan, new RegExp(`SCAN documents USING (COVERING )?INDEX idx_documents_sort_key_${direction}\\b`), `${path}: ${plan}`);
    assert.doesNotMatch(plan, /TEMP B-TREE/, `${path}: ${plan}`);
  }
});

test("P1-1: the Worker key is byte-identical to the migration and the schema the harness loads", () => {
  const key = sortDateKey();
  const migration = readFileSync(new URL("../../../schema/migrations/2026-10-13_public_d1_documents_sort_key_indexes.sql", import.meta.url), "utf8");
  for (const [name, text] of [["migration", migration], ["public_d1.sql", schema]]) {
    assert.ok(text.includes(`CREATE INDEX IF NOT EXISTS idx_documents_sort_key_desc ON documents((${key} IS NULL) ASC, ${key} DESC, asset_id ASC);`), name);
    assert.ok(text.includes(`CREATE INDEX IF NOT EXISTS idx_documents_sort_key_asc ON documents((${key} IS NULL) ASC, ${key} ASC, asset_id ASC);`), name);
  }
  assert.match(migration, /--\s+DROP INDEX IF EXISTS idx_documents_sort_key_desc;/);
  assert.match(migration, /--\s+DROP INDEX IF EXISTS idx_documents_sort_key_asc;/);
});

const titles = (body) => [...body.matchAll(/<h3><a href="\/records\/([^"]+)">/g)].map((m) => m[1]);
test("F06: catalogue and API order MM/DD/YYYY and ISO dates chronologically, unknown dates last", async () => {
  const { env } = dated();
  const api = await (await get(env, "/api/search?q=moose&sort=oldest")).json();
  assert.deepEqual([...new Set(api.results.map((r) => r.asset_id))], ["pub1", "x68v", "wqqz", "iso1", "8e3x", "nodt"]);
  assert.equal(api.order, "date_asc");
  assert.equal(api.chronological, true);
  assert.equal(api.results.find((r) => r.asset_id === "wqqz").sort_date_iso, "2021-12-20");
  assert.equal((await (await get(env, "/api/search?q=moose")).json()).order, "date_desc");
  assert.deepEqual(titles(await html(env, "/records?q=moose")), ["8e3x", "iso1", "wqqz", "x68v", "pub1", "nodt"]);
  assert.deepEqual(titles(await html(env, "/records?q=moose&sort=oldest")), ["pub1", "x68v", "wqqz", "iso1", "8e3x", "nodt"]);
  assert.equal(isoCatalogueDate("12/20/2021"), "2021-12-20");
  assert.equal(isoCatalogueDate("2018-12-20T00:00:00.000"), "2018-12-20");
  assert.equal(isoCatalogueDate("sometime"), null);
});

test("F06: lists name the date they sort by and offer the order control", async () => {
  const { env } = dated();
  const body = await html(env, "/records?q=moose");
  assert.match(body, /Request closed <time datetime="2021-12-20">Dec 20, 2021<\/time>/);
  assert.match(body, /Published <time datetime="2018-12-07">Dec 7, 2018<\/time>/);
  assert.match(body, /Date not known/);
  assert.match(body, /sorted by date closed, (<a [^>]*>)?newest first/);
  assert.doesNotMatch(body, /not in date order/);
  assert.match(body, /<select name="sort"><option value="newest" selected>Newest first<\/option><option value="oldest">Oldest first<\/option>/);
  assert.match(await html(env, "/records?sort=oldest"), /<option value="oldest" selected>Oldest first/);
});

test("F01: main-catalogue results disclose what was searched and link the full-text path", async () => {
  const { env } = dated();
  const body = await html(env, "/records?q=moose");
  assert.match(visible(body), /It does not search the full text of each document\. If it finds nothing, the words may still be in a document/);
  assert.match(body, /href="\/methods#full-text"/);
  const empty = await html(env, "/records?q=IT%20Software%20Purchases");
  assert.match(visible(empty), /No matches for .IT Software Purchases./);
  assert.match(visible(empty), /the words may still be in a document/);
  const api = await (await get(env, "/api/search?q=moose")).json();
  assert.equal(api.search_scope, "metadata_and_snippets");
  assert.match(methodsContent(), /id="full-text"/);
  assert.match(methodsContent(), /\/records\/&lt;id&gt;\.txt/);
});

test("F02: unsupported syntax is reported, never executed, in HTML and the API", async () => {
  assert.deepEqual(queryNotes("moos*"), ["wildcard"]);
  assert.deepEqual(queryNotes("moose -survey"), ["exclusion"]);
  assert.deepEqual(queryNotes("moose OR deer"), ["boolean"]);
  assert.deepEqual(queryNotes('"Cape Breton"'), ["phrase"]);
  assert.deepEqual(queryNotes('"moose"'), [], "a quoted single word is plain");
  assert.deepEqual(queryNotes("$100"), ["symbols"]);
  assert.deepEqual(queryNotes("2020-00782"), [], "a hyphenated request number is not an exclusion");
  assert.deepEqual(queryNotes("Cape Breton"), []);
  const { env } = dated();
  const body = visible(await html(env, "/records?q=moose%20-survey"));
  assert.match(body, /About your search/);
  assert.match(body, /A minus sign does not leave a word out/);
  assert.doesNotMatch(visible(await html(env, "/records?q=moose")), /About your search/);
  const api = await (await get(env, "/api/search?q=moos*")).json();
  assert.deepEqual(api.query_notes, ["wildcard"]);
  // Quotation copy matches the code (#177): one pair around the whole search is a phrase, and
  // any other quote mark is not one, so the note says so instead of claiming quotes are ignored.
  const quoted = visible(await html(env, "/records?q=%22moose%20survey%22%20report"));
  assert.match(quoted, /Only one pair of quotation marks around the whole search makes a phrase, like .Tim Houston./);
  assert.doesNotMatch(quoted, /Quotation marks are ignored\./);
  assert.doesNotMatch(quoted, /The new reader ignores quotation marks/);
  assert.doesNotMatch(quoted, /Results are sorted newest first/);
  assert.deepEqual(queryNotes('"moose survey" report'), ["stray_quotes"]);
  // Punctuated and hyphenated phrases are phrases too: same two-token test as the search itself.
  for (const q of ['"Dr. Strang"', '"Tim, Houston"', '"health (NS)"', '"co-op"', '"2024-02761-ECC"']) assert.deepEqual(queryNotes(q), ["phrase"], q);
  assert.doesNotMatch(methodsContent(), /Quotation marks are ignored\./);
});

test("F03: the search API applies the department and requester-type scope and rejects conflicts", async () => {
  const { env } = sqliteEnv({ documents: [
    { id: "jus1", dept: "JUS, Justice", description: "moose" },
    { id: "dnr1", dept: "DNR, Natural Resources", description: "moose" },
    { id: "pol1", dept: "JUS, Justice", source_type: "Political Party", description: "moose" }
  ] });
  const scoped = await (await get(env, "/api/search?q=moose&decision_maker=JUS%2C%20Justice")).json();
  assert.deepEqual(scoped.results.map((r) => r.asset_id).sort(), ["jus1", "pol1"]);
  const alias = await (await get(env, "/api/search?q=moose&organization=JUS%2C%20Justice&source_type=Political%20Party")).json();
  assert.deepEqual(alias.results.map((r) => r.asset_id), ["pol1"]);
  const conflict = await get(env, "/api/search?q=moose&organization=JUS%2C%20Justice&decision_maker=DNR%2C%20Natural%20Resources");
  assert.equal(conflict.status, 400);
  assert.equal((await conflict.json()).error, "conflicting_organization_filter");
  const filterOnly = await get(env, "/api/search?decision_maker=JUS%2C%20Justice");
  assert.equal(filterOnly.status, 200, "a department alone is a valid scope");
  assert.equal((await get(env, "/api/search")).status, 400);
});

test("F03: paging keeps every scope parameter and the new reader's own offset", async () => {
  const { env } = sqliteEnv({ documents: Array.from({ length: 3 }, (_, i) => ({ id: `r${i}`, dept: "JUS, Justice", closed: `01/0${i + 1}/2020` })) });
  const body = await html(env, "/records?organization=JUS%2C+Justice&limit=1&compact_offset=25&compact_limit=10&sort=oldest&ocr_quality=weak_ocr");
  // sort is the new reader's order; legacy paging passes it through untouched.
  const next = /<a rel="next" href="([^"]+)"/.exec(body)[1].replace(/&amp;/g, "&");
  const params = new URL(next, "https://x.test").searchParams;
  assert.equal(params.get("decision_maker"), "JUS, Justice");
  assert.equal(params.get("organization"), null, "one department parameter, not two that could conflict");
  assert.equal(params.get("compact_offset"), "25");
  assert.equal(params.get("compact_limit"), "10");
  assert.equal(params.get("sort"), "oldest");
  assert.equal(params.get("offset"), "1");
  assert.equal(params.get("ocr_quality"), "weak_ocr");
  assert.match(next, /#catalogue-results$/);
  assert.match(visible(body), /The main catalogue cannot filter by reading quality, so its list below is not filtered by it/);
  const api = await (await get(env, "/api/search?decision_maker=JUS%2C%20Justice&redaction_presence=present")).json();
  assert.deepEqual(api.unsupported_filters, ["redaction_presence"]);
});

test("F05: the API names its unit, counts distinct records and links the next page", async () => {
  const { env } = sqliteEnv({
    documents: [{ id: "one", closed: "01/02/2020" }, { id: "two", closed: "01/01/2020" }],
    chunks: [{ id: "one", snippet: "moose a" }, { id: "one", snippet: "moose b" }, { id: "two", snippet: "moose c" }]
  });
  const first = await (await get(env, "/api/search?q=moose&limit=2")).json();
  assert.equal(first.result_unit, "passage");
  assert.equal(first.results.length, 2);
  assert.equal(first.distinct_records_on_page, 1);
  assert.equal(first.has_more, true);
  assert.equal(first.previous_url, null);
  const second = await (await get(env, first.next_url)).json();
  assert.deepEqual(second.results.map((r) => r.asset_id), ["two"]);
  assert.equal(second.has_more, false);
  assert.equal(second.next_url, null);
  assert.match(second.previous_url, /offset=0/);
});

test("F05: paging past the end says so and offers no Next", async () => {
  const { env } = sqliteEnv({ documents: [{ id: "one" }] });
  const body = await html(env, "/records?offset=25");
  assert.match(visible(body), /There are no more records after 25\. This is the end of the list\./);
  assert.doesNotMatch(body, /rel="next"/);
  assert.match(body, /rel="prev"/);
});

test("F07: requester type is named as such and the department list is complete", async () => {
  const depts = Array.from({ length: 113 }, (_, i) => ["decision_maker", `Dept ${i}`, 1]);
  const { env } = sqliteEnv({ facets: [["source_type", "Media", 4], ["source_type", "Political Party", 9], ...depts] });
  const body = await html(env, "/records");
  assert.match(body, /<label>Requester type<select name="source_type"><option value="">All requester types<\/option><option value="Political Party">Political Party \(9\)/);
  assert.doesNotMatch(body, />Source type</);
  assert.equal((body.match(/<option value="Dept /g) || []).length, 113);
});

test("F14: department and request number are links to scoped searches", async () => {
  const { env } = sqliteEnv({ documents: [{ id: "one", dept: "DNR, Department of Natural Resoures and Renewables", request: "2020-00782-DLF" }] });
  const body = await html(env, "/records");
  assert.match(body, /href="\/records\?decision_maker=DNR%2C%20Department%20of%20Natural%20Resoures%20and%20Renewables"/);
  assert.match(body, /Request <a class="scope-link" href="\/records\?q=2020-00782-DLF">2020-00782-DLF<\/a>/);
  const record = await html(env, "/records/one");
  assert.match(record, /<dd><a href="\/records\?q=2020-00782-DLF"/);
  assert.match(record, /<dd><a href="\/records\?decision_maker=DNR%2C%20Department/);
});

test("F12: /methods documents the search contract without a database read", async () => {
  const { env, calls } = sqliteEnv();
  const response = await get(env, "/methods");
  assert.equal(response.status, 200);
  const body = await response.text();
  assert.equal(calls.length, 0, "static page: no D1 read");
  assert.equal((body.match(/<h1[ >]/g) || []).length, 1);
  for (const term of ["result_unit", "matched_count_capped", "facets_complete", "compact_offset", "query_notes", "unsupported_filters", "search_scope", "in_new_reader", "/records/&lt;id&gt;.json", "There is no Markdown version"])
    assert.ok(body.includes(term), term);
  assert.match(body, /aria-current="page">About this site/);
});

test("F15: legacy record and catalogue focus rings use the dark link colour, not the 1.6:1 amber", async () => {
  const { env } = sqliteEnv({ documents: [{ id: "one" }] });
  const record = await html(env, "/records/one");
  assert.match(record, /:focus-visible \{ outline: 3px solid #064f8c/);
  assert.doesNotMatch(record + await html(env, "/records"), /#ffbf47/i);
});
