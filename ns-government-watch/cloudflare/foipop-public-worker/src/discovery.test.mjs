// Package A regressions: whole-site discovery, filter scope, paging, query
// literal handling and the renderer-matching legacy hit anchor.
import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "./index.ts";

const request = (path, options) => new Request(`https://fixture.test${path}`, options);

function stubEnv({ documents = [], searchRows = [], facets = {} } = {}) {
  const calls = [];
  const env = {
    SITE_TITLE: "Nova Scotia FOIPOP Records",
    PUBLIC_BASE_URL: "https://fixture.test",
    DB: {
      prepare(sql) {
        let args = [];
        const record = { sql, args };
        calls.push(record);
        return {
          bind(...values) { args = values; record.args = values; return this; },
          async first() { return null; },
          async all() {
            if (sql.includes("FROM facet_counts")) return { results: facets[args[0]] ?? [] };
            if (sql.includes("LEFT JOIN search_chunks")) return { results: page(searchRows, args) };
            if (sql.includes("FROM documents")) return { results: page(documents, args) };
            return { results: [] };
          }
        };
      }
    },
    PUBLIC_OBJECTS: { async get() { return null; }, async head() { return null; } }
  };
  return { env, calls };
}

// The last two bindings of a page query are LIMIT (already +1) and OFFSET.
function page(rows, args) {
  const limit = Number(args[args.length - 2]) || rows.length;
  const offset = Number(args[args.length - 1]) || 0;
  return rows.slice(offset, offset + limit);
}

const doc = (id, overrides = {}) => ({
  document_id: `foipop:${id}`, asset_id: id, canonical_route: `/records/${id}`,
  cleanup_status: "not_needed", date_closed: null, decision_maker_raw: "Health", description: null,
  has_figures: 0, mean_ocr_confidence: null, needs_vision_pass: 0, official_pdf_url: null,
  official_source_url: null, catalog_permalink: null, page_count: 1, public_status: "published",
  request_number: `REQ-${id}`, sort_date: "2026-01-01", source_type: "foipop", title: `Record ${id}`,
  updated_at: "2026-01-01", ...overrides
});

test("catalogue puts identity and the search form first, with no 'records records'", async () => {
  const { env } = stubEnv({ documents: [doc("one")] });
  const body = await (await worker.fetch(request("/records"), env)).text();
  assert.equal((body.match(/<h1[ >]/g) || []).length, 1);
  assert.match(body, /<h1 id="site-title">Search Nova Scotia government documents released under freedom-of-information law<\/h1>/);
  assert.match(body, /<title>Nova Scotia FOIPOP Records<\/title>/);
  assert.doesNotMatch(body, /Records records/);
  // Identity, then the h1, then the search form, then results.
  const order = ['class="brand"', 'id="site-title"', 'role="search"', 'id="results"'].map((m) => body.indexOf(m));
  assert.deepEqual([...order].sort((a, b) => a - b), order, "brand, h1, search, results");
  assert.ok(order.every((i) => i >= 0));
  assert.match(body, /Skip to results/);
  assert.match(body, /not the official government source/);
  // Phone reflow: shrinkable filter tracks and controls, not clipped intrinsic width.
  assert.match(body, /grid-template-columns: repeat\(auto-fit, minmax\(min\(100%, 12rem\), 1fr\)\)/);
  assert.match(body, /min-inline-size: 0/);
  // Design focus ring and dark-mode tokens apply to the legacy catalogue too.
  assert.match(body, /:focus-visible \{ outline: 3px solid var\(--focus\)/);
  assert.match(body, /@media \(prefers-color-scheme: dark\)/);
  // Help bullets describe the real matching rules, not a promise of whole-word search.
  assert.match(body, /as one phrase/);
  const visible = body.replace(/<style>[\s\S]*?<\/style>/g, "").replace(/<[^>]+>/g, " ");
  assert.doesNotMatch(visible, /OCR|facet|compact|residual|extraction/i);
});

test("catalogue pages on a bounded limit+1 read with a real end state", async () => {
  const { env, calls } = stubEnv({ documents: [doc("one"), doc("two"), doc("three")] });
  const first = await (await worker.fetch(request("/records?limit=2"), env)).text();
  assert.match(first, /Next results/);
  assert.doesNotMatch(first, /Previous results/);
  assert.match(first, /Records 1–2/);
  const second = await (await worker.fetch(request("/records?limit=2&offset=2"), env)).text();
  assert.match(second, /Previous results/);
  assert.match(second, /End of results/);
  const listCalls = calls.filter((c) => c.sql.includes("FROM documents"));
  for (const call of listCalls) {
    assert.equal(call.args[call.args.length - 2], 3, "list reads limit + 1 rows at most");
  }
});

test("no-match copy names the query and suggests a spelling check", async () => {
  const { env } = stubEnv({ documents: [] });
  const body = await (await worker.fetch(request("/records?q=hosptial"), env)).text();
  assert.match(body, /No matches for \u201chosptial\u201d/);
  assert.match(body, /Check the spelling, or try fewer or different words/);
  assert.match(body, /Browse all records/);
});

test("one department scope: organization is an alias for decision_maker and preserved in paging", async () => {
  const dept = "HEA, Health and Wellness";
  const { env, calls } = stubEnv({
    documents: [doc("one", { decision_maker_raw: dept }), doc("two", { decision_maker_raw: dept })],
    facets: { decision_maker: [{ facet_name: "decision_maker", facet_value: dept, result_count: 2 }] }
  });
  const body = await (await worker.fetch(request("/records?organization=HEA%2C+Health+and+Wellness&limit=1"), env)).text();
  const listCall = calls.find((c) => c.sql.includes("FROM documents"));
  assert.ok(listCall.args.includes(dept), "organization filters the legacy population");
  assert.match(body, /<option value="HEA, Health and Wellness" selected>/);
  assert.match(body, /decision_maker=HEA%2C%20Health%20and%20Wellness/);
});

test("separate bounded facet reads so one facet cannot starve the other", async () => {
  const many = Array.from({ length: 120 }, (_, i) => ({ facet_name: "decision_maker", facet_value: `Dept ${i}`, result_count: 1 }));
  const { env, calls } = stubEnv({ facets: { source_type: [{ facet_name: "source_type", facet_value: "foipop", result_count: 3 }], decision_maker: many } });
  const body = await (await worker.fetch(request("/records"), env)).text();
  assert.match(body, /<option value="foipop">foipop \(3\)<\/option>/);
  assert.match(body, /Dept 119/);
  const facetCalls = calls.filter((c) => c.sql.includes("FROM facet_counts"));
  assert.equal(facetCalls.length, 2, "source_type and decision_maker are queried separately");
  assert.deepEqual(facetCalls.map((c) => c.args[0]).sort(), ["decision_maker", "source_type"]);
  assert.equal(facetCalls.find((c) => c.args[0] === "source_type").args[1], 50);
  assert.equal(facetCalls.find((c) => c.args[0] === "decision_maker").args[1], 200);
});

test("search API returns has_more from a bounded extra row and keeps the raw chunk route", async () => {
  const rows = [1, 2, 3].map((n) => ({
    asset_id: `a${n}`, canonical_route: `/records/a${n}`, chunk_id: `c${n}`, confidence_bucket: "exact",
    document_id: `foipop:a${n}`, needs_vision_pass: 0, page_id: `p${n}`, public_warning: "none",
    chunk_route: `/records/a${n}#p000${n}-c000${n}`, route: `/records/a${n}#page-${n}`,
    snippet: "s", text_source: "ocr", title: `Record ${n}`, review_status: null, provenance_json: null,
    model_run_id: null, model_provider: null, model_name: null
  }));
  const { env, calls } = stubEnv({ searchRows: rows });
  const first = await (await worker.fetch(request("/api/search?q=needle&limit=2"), env)).json();
  assert.equal(first.results.length, 2);
  assert.equal(first.has_more, true);
  assert.equal(first.results[0].route, "/records/a1#page-1");
  assert.equal(first.results[0].chunk_route, "/records/a1#p0001-c0001", "raw published fragment stays visible as provenance");
  const last = await (await worker.fetch(request("/api/search?q=needle&limit=2&offset=2"), env)).json();
  assert.equal(last.results.length, 1);
  assert.equal(last.has_more, false);
  const searchCall = calls.find((c) => c.sql.includes("LEFT JOIN search_chunks"));
  assert.match(searchCall.sql, /CASE WHEN p\.page_number IS NOT NULL/);
  assert.match(searchCall.sql, /'#page-'/);
  assert.equal(searchCall.args[searchCall.args.length - 2], 3, "search reads limit + 1 rows at most");
});

test("quotes and wildcards are literal in both stores", async () => {
  const { env, calls } = stubEnv({ searchRows: [] });
  await worker.fetch(request("/api/search?q=%22moose%22"), env);
  const quoted = calls.find((c) => c.sql.includes("LEFT JOIN search_chunks"));
  assert.ok(quoted.args.includes("%moose%"), "surrounding quotes do not become part of the LIKE pattern");
  calls.length = 0;
  await worker.fetch(request("/api/search?q=%25"), env);
  const wildcard = calls.find((c) => c.sql.includes("LEFT JOIN search_chunks"));
  assert.ok(wildcard.args.includes("%\\%%"), "a literal % is escaped, not a wildcard");
});
