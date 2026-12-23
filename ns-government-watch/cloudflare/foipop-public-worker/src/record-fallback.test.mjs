// Legacy record shell (the D1 fallback reader): the page index is one collapsed
// disclosure, not a wall of one control per page, and every page anchor is kept.
import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "./index.ts";

const request = (path, options) => new Request(`https://fixture.test${path}`, options);

const doc = {
  document_id: "foipop:one", asset_id: "one", canonical_route: "/records/one",
  cleanup_status: "not_needed", date_closed: null, decision_maker_raw: "Premier's Office",
  description: "Synthetic request", has_figures: 0, mean_ocr_confidence: null,
  needs_vision_pass: 0, official_pdf_url: "https://example.test/one.pdf",
  official_source_url: "https://example.test/one", catalog_permalink: null, page_count: 3,
  public_status: "published", request_number: "REQ-one", sort_date: "2026-01-01",
  source_type: "foipop", title: "Synthetic record", updated_at: "2026-01-01",
  text_object_key: "records/one/text.txt"
};

// Three pages in the generated text export, the shape the fallback reader parses.
const textExport = [1, 2, 3].map((page) => `===== PAGE ${page} | p=${page} =====\nPage ${page} body line.\n`).join("");

function stubEnv({ recordText = textExport } = {}) {
  const env = {
    SITE_TITLE: "Nova Scotia FOIPOP Records",
    PUBLIC_BASE_URL: "https://fixture.test",
    DB: {
      prepare(sql) {
        return {
          bind() { return this; },
          async first() { return sql.includes("FROM documents") ? doc : null; },
          async all() { return { results: [] }; }
        };
      }
    },
    PUBLIC_OBJECTS: {
      async get(key) {
        if (key !== doc.text_object_key) return null;
        return { async text() { return recordText; } };
      },
      async head() { return null; }
    }
  };
  return env;
}

test("fallback record page collapses its page index into one disclosure and keeps every anchor", async () => {
  const body = await (await worker.fetch(request("/records/one"), stubEnv())).text();

  assert.match(body, /<nav class="page-jump" aria-label="Pages in this record"><details><summary>Go to a PDF page \(3 pages\)<\/summary><ol class="page-nav">/);
  assert.doesNotMatch(body, /<details open/);
  for (const page of [1, 2, 3]) {
    assert.match(body, new RegExp(`<a href="#page-${page}" aria-label="Page ${page}">${page}</a>`));
    assert.match(body, new RegExp(`<section class="document-page" id="page-${page}"`));
  }
  // The index is links only; page content is never inside the disclosure.
  const summaryEnd = body.indexOf("</summary>");
  assert.ok(body.indexOf('id="page-1"') > summaryEnd, "page content follows the collapsed index");
  // No new script, and the page controls meet the shared 44px target.
  assert.doesNotMatch(body, /<script/);
  assert.match(body, /\.page-jump > details > summary \{[^}]*min-block-size: 2\.75rem/);
  assert.match(body, /\.page-jump \.page-nav a \{[^}]*min-block-size: 2\.75rem/);
});

test("a one-page record keeps no page index", async () => {
  const body = await (await worker.fetch(request("/records/one"), stubEnv({
    recordText: "===== PAGE 1 | p=1 =====\nOnly page body.\n"
  }))).text();
  assert.doesNotMatch(body, /class="page-jump"/);
  assert.match(body, /<section class="document-page" id="page-1"/);
});
