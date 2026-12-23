// Served text equals stored text apart from email masking. Retired pipeline
// quote-safety fields are removed from metadata only, never from record content.
import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "./index.ts";

const PHRASE = 'Staff wrote "this is not quote safe", "quote_safe", "Quote-safety" and ocr_not_quote_safe.';

const doc = {
  document_id: "foipop:one", asset_id: "one", canonical_route: "/records/one",
  title: "Is this quote safe?", description: PHRASE, request_number: "REQ-one"
};

function stubEnv(objects, { searchRows = [] } = {}) {
  return {
    SITE_TITLE: "Nova Scotia FOIPOP Records",
    PUBLIC_BASE_URL: "https://fixture.test",
    DB: {
      prepare(sql) {
        return {
          bind() { return this; },
          async first() { return sql.includes("FROM documents") ? doc : null; },
          async all() { return { results: sql.includes("search_chunks") ? searchRows : [] }; }
        };
      }
    },
    PUBLIC_OBJECTS: {
      async get(key) {
        if (!(key in objects)) return null;
        const bytes = new TextEncoder().encode(objects[key]);
        return {
          body: new Blob([bytes]).stream(), size: bytes.length, etag: '"abc"', httpMetadata: {},
          async arrayBuffer() { return bytes.slice().buffer; },
          async text() { return new TextDecoder().decode(bytes); }
        };
      },
      async head() { return null; }
    }
  };
}

const fetchPath = (path, env, method = "GET") => worker.fetch(new Request(`https://fixture.test${path}`, { method }), env);
const served = async (path, env) => Buffer.from(await (await fetchPath(path, env)).arrayBuffer());

async function assertHeadAgrees(path, env) {
  const get = await fetchPath(path, env);
  const head = await fetchPath(path, env, "HEAD");
  for (const name of ["etag", "content-length"]) assert.equal(head.headers.get(name), get.headers.get(name), `${path} ${name}`);
  return get;
}

for (const [ext, key, body] of [
  ["txt", "records/one/text.txt", `${PHRASE}\r\nQuote safe | quote_safe=true\n`],
  ["md", "records/one/index.md", `# Quote safe\n\n| quote_safe | quote-safe |\n| --- | --- |\n\n${PHRASE}\n`],
  ["html", "records/one/index.html", `<!doctype html><title>Quote safe</title><p>${PHRASE}</p>\n`]
]) {
  test(`records/<id>.${ext} is served byte for byte`, async () => {
    const env = stubEnv({ [key]: body });
    assert.deepEqual(await served(`/records/one.${ext}`, env), Buffer.from(body));
    const get = await assertHeadAgrees(`/records/one.${ext}`, env);
    assert.equal(get.headers.get("etag"), '"abc-m1"');
  });
}

test("XML objects are served byte for byte", async () => {
  const body = `<?xml version="1.0"?><urlset><!-- quote safe quote_safe --></urlset>\n`;
  const env = stubEnv({ "exports/sitemaps/records-0001.xml": body });
  assert.deepEqual(await served("/sitemap-records-0001.xml", env), Buffer.from(body));
});

test("record JSON with nothing to clean keeps its original bytes and validators", async () => {
  const body = `{"title":"Quote safe","text":${JSON.stringify(PHRASE)},\n   "tables":[{"Quote safe":"quote_safe","headers":["quote_safe"]}],"raw":"{\\"quote_safe\\": 1}"}\n`;
  const env = stubEnv({ "records/one/meta.json": body });
  assert.deepEqual(await served("/records/one.json", env), Buffer.from(body));
  const get = await assertHeadAgrees("/records/one.json", env);
  assert.equal(get.headers.get("etag"), '"abc-m1"');
});

test("record JSON loses retired pipeline metadata and nothing else", async () => {
  const content = {
    title: "Quote safe", text: PHRASE, snippet: "quote_safe",
    cells: [{ header: "Quote safe", raw_value: "quote_safe" }],
    row: { "Quote safe": "yes" },
    note: '{"quote_safe": true}'
  };
  const stored = {
    ...content,
    quote_safe: true, quote_safety: "quote_safe", quote_safe_page_count: 2, quote_safe_fraction: 0.5,
    counts: { ocr_not_quote_safe: 3 },
    public_warning: "ocr_not_quote_safe",
    export_warnings: ["ocr_text", "badge_honesty:ocr_not_quote_safe"],
    provenance_json: JSON.stringify({ quote_safe: false, source_engine: "quote safe", warnings: ["ocr_not_quote_safe"] }),
    vision_reasons_json: JSON.stringify(["ocr_not_quote_safe", "low_conf"]),
    // raw_json can hold table cells copied from the record: retired fields go, cell text stays.
    pages: [{ raw_json: JSON.stringify(["cell says quote_safe"]) }, { raw_json: "cell says quote_safe" },
      { raw_json: JSON.stringify({ quote_safe: true, cells: ["ocr_not_quote_safe"] }) }]
  };
  const env = stubEnv({ "records/one/meta.json": JSON.stringify(stored) });
  const response = await fetchPath("/records/one.json", env);
  assert.deepEqual(await response.json(), {
    ...content,
    counts: {},
    public_warning: "extraction_uncertainty",
    export_warnings: ["ocr_text", "badge_honesty:extraction_uncertainty"],
    provenance_json: JSON.stringify({ source_engine: "quote safe", warnings: ["extraction_uncertainty"] }),
    vision_reasons_json: JSON.stringify(["extraction_uncertainty", "low_conf"]),
    pages: [{ raw_json: JSON.stringify(["cell says quote_safe"]) }, { raw_json: "cell says quote_safe" },
      { raw_json: JSON.stringify({ cells: ["ocr_not_quote_safe"] }) }]
  });
  const get = await assertHeadAgrees("/records/one.json", env);
  assert.equal(get.headers.get("etag"), null);
});

test("unparseable JSON is served verbatim", async () => {
  const body = `{"quote_safe": true, "text": "quote safe"`;
  const env = stubEnv({ "records/one/meta.json": body });
  assert.deepEqual(await served("/records/one.json", env), Buffer.from(body));
});

test("a JSONL chunks export is cleaned line by line", async () => {
  const kept = `{"text": ${JSON.stringify(PHRASE)}}`;
  const broken = `not json quote_safe`;
  const body = `${kept}\n{"quote_safe":true,"text":"quote safe","public_warning":"ocr_not_quote_safe"}\n${broken}\n`;
  const env = stubEnv({ "exports/chunk-index.jsonl": body });
  const response = await fetchPath("/records/chunks.jsonl", env);
  assert.match(response.headers.get("content-type"), /x-ndjson/);
  assert.equal(await response.text(), `${kept}\n{"text":"quote safe","public_warning":"extraction_uncertainty"}\n${broken}\n`);
  await assertHeadAgrees("/records/chunks.jsonl", env);

  const clean = stubEnv({ "exports/chunk-index.jsonl": `${kept}\r\n${broken}\n` });
  assert.deepEqual(await served("/records/chunks.jsonl", clean), Buffer.from(`${kept}\r\n${broken}\n`));
  await assertHeadAgrees("/records/chunks.jsonl", clean);
});

test("/api/search returns snippets and titles as stored", async () => {
  const env = stubEnv({}, {
    searchRows: [{ asset_id: "one", title: "Quote safe", snippet: PHRASE, public_warning: "ocr_not_quote_safe", sort_date: null }]
  });
  const body = await (await fetchPath("/api/search?q=quote%20safe", env)).json();
  assert.equal(body.query, "quote safe");
  assert.equal(body.results[0].title, "Quote safe");
  assert.equal(body.results[0].snippet, PHRASE);
  assert.equal(body.results[0].public_warning, "extraction_uncertainty");
});

test("/records/facets.json translates retired public_warning values and no other facet", async () => {
  const facet = (facet_name, facet_value, result_count) =>
    ({ facet_count_id: `${facet_name}-${facet_value}`, facet_name, facet_value, route_scope: "global", result_count });
  const env = stubEnv({ "exports/facet-counts.json": JSON.stringify({ facets: [
    facet("public_warning", "ocr_not_quote_safe", 2), facet("public_warning", "none", 5),
    facet("public_warning", "ai_assisted_not_quote_safe", 3), facet("decision_maker", "Quote safe", 1)
  ] }) });
  const { facets } = await (await fetchPath("/records/facets.json", env)).json();
  assert.deepEqual(facets.map((f) => [f.facet_name, f.facet_value, f.result_count]), [
    ["public_warning", "extraction_uncertainty", 5], ["public_warning", "none", 5], ["decision_maker", "Quote safe", 1]
  ]);
});
