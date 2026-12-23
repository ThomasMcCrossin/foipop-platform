// Regression cover for the 2026-12-12 live search outage (#173).
//
// Every search on the production release returned HTTP 503 `invalid_compact_store`. The cause
// was D1's per-database resource window: a search's facet count scanned the whole `records`
// table with a correlated `MATCH` per row (96k rows, 3 to 7 seconds), and a two-word search did
// the same per candidate row. A handful of searches in ten seconds exhausted the database and
// every later query failed with "D1 DB is overloaded", which the Worker reported as a broken
// store. These tests pin the shape that replaced it on the real schema:
//   - one ordered read of the catalogue per search, bounded by the page and the facet basis;
//   - one FTS posting set per term (never a MATCH per row);
//   - facet counts over the matching records only.
// They also pin the behaviour that must not drift with it: dense and sparse terms, record-wide
// multi-term AND across segments, delta-lineage releases, exact counts, honest caps and paging.
import assert from "node:assert/strict";
import { test } from "node:test";
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import { canonicalJson, sha256 } from "./compact-integrity.ts";
import { compactSearch, FACET_SCAN, membershipScope, pageQuery } from "./compact-search.ts";
import { hash, insert, schemaPath } from "./compact-fixture.mjs";

const HASH = (value) => hash(value);
const DENSE = "agreement"; // on every record
const SPARSE = "truro"; // on a handful
const RARE = "shubenacadie"; // on exactly one

/** A layout release: `levels` delta releases over `count` records, each with `segments` parts. */
function catalogue({ count = 60, levels = 3, segments = 3 } = {}) {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(schemaPath, "utf8"));
  const lineage = Array.from({ length: levels }, (_, i) => `level-${String(i).padStart(3, "0")}`);
  for (const release_id of lineage) {
    insert(db, "public_releases", {
      release_id, schema_sha256: HASH("s"), input_generation_sha256: HASH("g"), sealed_payload_sha256: HASH(release_id),
      manifest_key: `releases/${release_id}/release-manifest.json`, manifest_sha256: HASH(`${release_id}m`),
      sentinel_key: `releases/${release_id}/release-sentinel.json`, sentinel_sha256: HASH(`${release_id}s`),
      manifest_json: "{}", status: "active", created_at: "2026-01-01T00:00:00Z",
    });
  }
  let segment = 1;
  const ids = [];
  for (let i = 0; i < count; i++) {
    const record_id = `rec-${String(i).padStart(3, "0")}`;
    ids.push(record_id);
    const search_version = HASH(`${record_id} search`);
    const artifact_version = HASH(`${record_id} v${i % levels}`);
    insert(db, "record_search_sets", { record_id, search_version, contract: "fixture", segment_count: segments });
    for (let ordinal = 0; ordinal < segments; ordinal++) {
      // The dense term sits on the first segment of every record; the sparse and rare terms sit
      // on later segments, so a match genuinely spans segments of one record's own revision.
      const words = [ordinal === 0 ? DENSE : "body"];
      if (ordinal === segments - 1 && i % 12 === 0) words.push(SPARSE);
      if (record_id === "rec-007") words.push(RARE);
      const body = `${words.join(" ")} ${"public record text ".repeat(12)}`;
      insert(db, "record_search_segments", {
        id: segment++, record_id, search_version, ordinal, first_block_id: "b", last_block_id: "b",
        content_layer: "source", anchor_map_json: "[[0,\"b\"]]", body, text_sha256: HASH(body),
      });
    }
    // The served row comes from the newest lineage level that has this record; earlier levels hold
    // retained versions the release must not serve.
    insert(db, "records", {
      record_id, artifact_version, search_version, title: `Record ${record_id}`, request_number: `REQ-${i}`,
      organization: i % 2 ? "Health" : "Justice", published_date: `20${20 + (i % 5)}-0${1 + (i % 9)}-15`,
      official_source_url: null, official_pdf_url: null, quality_json: "{}", record_hash: artifact_version,
      artifact_manifest_key: `objects/sha256/${artifact_version}`, artifact_manifest_sha256: artifact_version,
    });
    for (const [facet, value] of [["source_type", "foipop"], ["organization", i % 2 ? "Health" : "Justice"], ["ocr_quality", "good"]])
      insert(db, "record_facets", { record_id, artifact_version, facet, value });
    insert(db, "release_membership", { release_id: lineage[0], record_id, artifact_version });
    if (i % 5 === 0) {
      // A later level supersedes this record: the newest level's row is the one the release serves.
      const newer = HASH(`${record_id} v${levels}`);
      insert(db, "records", {
        record_id, artifact_version: newer, search_version, title: `Record ${record_id} (reissued)`, request_number: `REQ-${i}`,
        organization: i % 2 ? "Health" : "Justice", published_date: "2026-01-05", official_source_url: null,
        official_pdf_url: null, quality_json: "{}", record_hash: newer,
        artifact_manifest_key: `objects/sha256/${newer}`, artifact_manifest_sha256: newer,
      });
      insert(db, "release_membership", { release_id: lineage[1], record_id, artifact_version: newer });
    }
  }
  // The active release adds no membership rows of its own: its lineage is the two levels below.
  const active = `level-active`;
  insert(db, "public_releases", {
    release_id: active, schema_sha256: HASH("s"), input_generation_sha256: HASH("g"), sealed_payload_sha256: HASH(active),
    manifest_key: `releases/${active}/release-manifest.json`, manifest_sha256: HASH(`${active}m`),
    sentinel_key: `releases/${active}/release-sentinel.json`, sentinel_sha256: HASH(`${active}s`),
    manifest_json: "{}", status: "active", created_at: "2026-01-01T00:00:00Z",
  });
  const layout = { release_id: active, layout_schema: "foipop.compact-layout/v1", membership_base_release_id: lineage[0],
    membership_lineage_json: JSON.stringify(lineage.slice(0, 2)), membership_change_count: 0, member_count: count,
    membership_sha256: HASH("members"), presentation_index_key: `objects/sha256/${HASH("index")}`, presentation_index_sha256: HASH("index") };
  insert(db, "release_layouts", layout);
  const scope = { releaseId: active, lineage: JSON.parse(layout.membership_lineage_json) };
  const seen = [];
  const d1 = { prepare(sql) { seen.push(sql); let args = []; return {
    bind(...values) { args = values; return this; },
    async first() { return db.prepare(sql).get(...args) ?? null; },
    async all() { return { results: db.prepare(sql).all(...args) }; } }; } };
  return { db, d1, scope, seen, count, ids };
}

const url = (query) => new URL(`https://x.test/records?${query}`);
const search = (f, query) => compactSearch(f.d1, url(query), f.scope);

test("a term on every record returns a full page, and its facets stay honestly capped", async () => {
  const f = catalogue({ count: 260 });
  const result = await search(f, `q=${DENSE}`);
  assert.equal(result.results.length, 25);
  assert.equal(result.has_more, true);
  // The whole catalogue matches: counts cannot be complete inside the read bound, and the page
  // says so instead of reporting a silent zero or a partial count as final.
  assert.equal(result.facets_complete, false);
  assert.equal(result.matched_count, FACET_SCAN);
  assert.equal(result.matched_count_capped, true);
  // The unfiltered catalogue keeps the release's sealed counts (one cached R2 object) and never
  // counts facets in D1 at all.
  const sealed = await compactSearch(f.d1, url(""), f.scope, async () => [{ facet: "source_type", value: "foipop", result_count: 260 }]);
  assert.equal(sealed.facets_complete, true);
  assert.equal(sealed.matched_count, null, "no redaction/source facet total is invented");
  assert.deepEqual(sealed.facets, [{ facet: "source_type", value: "foipop", result_count: 260 }]);
  f.db.close();
});

test("a sparse term counts exactly and reports complete facets", async () => {
  const f = catalogue({ count: 60 });
  const result = await search(f, `q=${SPARSE}`);
  assert.equal(result.results.length, 5, "every twelfth record of 60");
  assert.equal(result.has_more, false);
  assert.equal(result.matched_count, 5);
  assert.equal(result.matched_count_capped, false);
  assert.equal(result.facets_complete, true);
  const org = result.facets.find((facet) => facet.facet === "organization");
  assert.ok(org && org.result_count > 0, "facet counts describe the matching records");
  // An exact one-record match keeps its excerpt and its anchor.
  const rare = await search(f, `q=${RARE}`);
  assert.deepEqual(rare.results.map((record) => record.record_id), ["rec-007"]);
  assert.equal(rare.results[0].hit_anchor, "b");
  assert.match(rare.results[0].hit_excerpt, /shubenacadie/i);
  f.db.close();
});

test("multi-term search is a record-wide AND across one record's own segments", async () => {
  const f = catalogue({ count: 60 });
  // DENSE sits on segment 0, SPARSE on the record's last segment: a single-segment phrase would
  // find nothing, a record-wide AND finds the five records that carry both.
  const both = await search(f, `q=${DENSE}+${SPARSE}`);
  assert.equal(both.results.length, 5);
  assert.equal(both.has_more, false);
  const none = await search(f, `q=${DENSE}+nomatchterm`);
  assert.equal(none.results.length, 0);
  assert.equal(none.matched_count, 0);
  f.db.close();
});

test("a quoted query is a phrase: adjacent words only, in one bounded posting read (#177)", async () => {
  const f = catalogue({ count: 12 });
  let nextSegmentId = 9000;
  // Replace one record's search text by hand. FTS follows the segment row through its triggers.
  const rewrite = (record_id, segments) => {
    const version = HASH(`${record_id} phrase`);
    f.db.prepare("DELETE FROM record_search_segments WHERE record_id = ?").run(record_id);
    insert(f.db, "record_search_sets", { record_id, search_version: version, contract: "fixture", segment_count: segments.length });
    segments.forEach((body, ordinal) => insert(f.db, "record_search_segments", {
      id: nextSegmentId++, record_id, search_version: version, ordinal,
      first_block_id: "b", last_block_id: "b", content_layer: "source", anchor_map_json: '[[0,"b"]]',
      body, text_sha256: HASH(body),
    }));
    f.db.prepare("UPDATE records SET search_version = ? WHERE record_id = ?").run(version, record_id);
  };
  rewrite("rec-001", ["the premier tim houston announced the plan"]);
  rewrite("rec-002", ["tim gregory replied; houston was not there"]);
  rewrite("rec-003", ["tim", "houston"]);
  const both = await search(f, "q=tim+houston");
  assert.deepEqual(both.results.map((record) => record.record_id).sort(), ["rec-001", "rec-002", "rec-003"],
    "unquoted: every record with both words anywhere, exactly as before");
  assert.equal(both.query, "tim houston", "the page echoes the words without the quote marks");
  const phrase = await search(f, "q=%22tim+houston%22");
  assert.deepEqual(phrase.results.map((record) => record.record_id), ["rec-001"],
    "quoted: only the record where the words sit next to each other");
  assert.match(phrase.results[0].hit_excerpt, /tim houston/i);
  assert.equal(phrase.matched_count, 1);
  // One posting read for the phrase, never a MATCH per candidate row (#173 stays intact).
  f.seen.length = 0;
  await search(f, "q=%22tim+houston%22");
  const catalogueReads = f.seen.filter((sql) => /FROM records r WHERE/.test(sql));
  assert.ok(catalogueReads.length > 0);
  for (const statement of catalogueReads) {
    assert.doesNotMatch(statement, /CROSS JOIN record_search_fts/, "a phrase predicate never re-walks postings per row");
    if (/record_search_fts MATCH/.test(statement))
      assert.match(statement, /\(r\.record_id, r\.search_version\) IN \(SELECT s\.record_id, s\.search_version FROM record_search_fts/);
  }
  // A single quoted word is not a phrase, and a dense term stays one fast term search.
  const single = await search(f, 'q=%22tim%22');
  assert.equal(single.results.length, 3);
  f.db.close();
});

test("a delta-lineage release serves the newest version of a record and never a retained one", async () => {
  const f = catalogue({ count: 60 });
  const result = await search(f, `q=${DENSE}&limit=100`);
  const reissued = result.results.filter((record) => record.record_id === "rec-000" || record.record_id === "rec-005");
  assert.equal(reissued.length, 2);
  for (const record of reissued) assert.match(record.title, /\(reissued\)$/, "the newest lineage level's row is served");
  // No duplicated record and no retained version in the page.
  assert.equal(new Set(result.results.map((record) => record.record_id)).size, result.results.length);
  f.db.close();
});

test("paging walks release order once: no repeats, no skips, page and facet basis from one read", async () => {
  const f = catalogue({ count: 60 });
  const first = await search(f, `q=${DENSE}&limit=10`);
  const second = await search(f, `q=${DENSE}&limit=10&offset=10`);
  const ids = [...first.results, ...second.results].map((record) => record.record_id);
  assert.equal(new Set(ids).size, 20);
  assert.equal(first.has_more, true);
  assert.equal(second.has_more, true);
  // One catalogue read per search, and it is the read that also carries the facet basis.
  const catalogueReads = f.seen.filter((sql) => /ORDER BY r\.published_date DESC, r\.record_id ASC LIMIT \?/.test(sql));
  assert.ok(catalogueReads.length >= 2, "each search reads the catalogue once, in release order");
  // Oldest order is the same set of records, reversed, undated last.
  const oldest = await search(f, `q=${DENSE}&limit=10&sort=oldest`);
  assert.equal(oldest.results.length, 10);
  assert.equal(oldest.results[0].published_date < oldest.results.at(-1).published_date, true);
  f.db.close();
});

test("no search reads a posting list per candidate row or scans the facet table", async () => {
  const f = catalogue({ count: 60 });
  f.seen.length = 0;
  await search(f, `q=${DENSE}+${SPARSE}`);
  await search(f, "year=2025");
  await search(f, "ocr_quality=good&q=" + DENSE);
  // The 2026-12-12 outage shape: the term predicate re-walked an FTS posting list for every
  // candidate row, inside the catalogue read. Only the page's own excerpt lookup may touch the
  // text index, and only for the rows already chosen.
  const catalogueReads = f.seen.filter((sql) => /FROM records r WHERE/.test(sql));
  assert.ok(catalogueReads.length > 0);
  for (const statement of catalogueReads) {
    assert.doesNotMatch(statement, /CROSS JOIN record_search_fts/, "a term predicate never re-walks postings per row");
    if (/record_search_fts MATCH/.test(statement))
      assert.match(statement, /\(r\.record_id, r\.search_version\) IN \(SELECT s\.record_id, s\.search_version FROM record_search_fts/,
        "a term match is one materialised posting set");
  }
  // Every facet count is driven by the matching records, never by the whole facet table.
  for (const statement of f.seen.filter((s) => s.includes("COUNT(DISTINCT f.record_id)")))
    assert.match(statement, /FROM json_each\(\?\) j JOIN record_facets f/);
  f.db.close();
});

test("pageQuery orders by the catalogue index under EXPLAIN QUERY PLAN for both sorts", async () => {
  const f = catalogue({ count: 60 });
  for (const sort of ["newest", "oldest"]) {
    const page = pageQuery(sort, "FROM records r WHERE 1 = 1", [], 26, 0);
    const plan = f.db.prepare(`EXPLAIN QUERY PLAN ${page.sql}`).all(...page.bindings).map((row) => row.detail);
    const scans = plan.filter((line) => /^(SCAN|SEARCH) r\b/.test(line));
    assert.ok(scans.length > 0, plan.join("\n"));
    for (const line of scans) assert.match(line, /records_catalogue/, `${sort}: ${line}`);
    assert.ok(!plan.some((line) => /USE TEMP B-TREE FOR ORDER BY/.test(line) && /window/i.test(line)));
  }
  f.db.close();
});
