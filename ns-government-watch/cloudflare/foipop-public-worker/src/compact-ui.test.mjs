// Compact /records clickability (#120 B1): every pill, label and filter a reader sees
// either links somewhere useful or is plainly not a control.
import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "./index.ts";
import { fixture } from "./compact-fixture.mjs";
import { copyGroups, flags, resultCard } from "./compact.ts";

const request = (path, headers = {}) => new Request(`https://fixture.test${path}`, { headers });
async function body(path, headers) {
  const f = fixture();
  try {
    const response = await worker.fetch(request(path, headers), f.env);
    assert.equal(response.status, 200, path);
    return await response.text();
  } finally { f.close(); }
}
const q = (s) => JSON.stringify({ status: "validated", public_warning: s, ocr_quality: "embedded_exact", confidence_bucket: "high" });

test("flags(): a redaction alone is not 'Text may have mistakes', and the redacted pill links to the redacted set", () => {
  const redacted = flags({ quality_json: q(["redaction_present"]) });
  assert.match(redacted, /<a href="\/records\?redaction_presence=present"[^>]*>Has redacted parts<\/a>/);
  assert.doesNotMatch(redacted, /Text may have mistakes/);
  assert.match(flags({ quality_json: q(["ocr_not_quote_safe"]) }), /Text may have mistakes/);
  assert.equal(flags({ quality_json: q([]) }), "");
  assert.match(flags({ quality_json: q(["redaction_present"]) }, "/compact-preview/records"), /href="\/compact-preview\/records\?redaction_presence=present"/);
});

test("result cards link the release year and the request number", async () => {
  const html = await body("/records");
  assert.match(html, /<a class="scope-link" href="\/records\?year=2026"[^>]*>All 2026<\/a>/);
  assert.match(html, /<a class="scope-link" href="\/records\?q=REQ-123-XYZ"[^>]*>REQ-123-XYZ<\/a>/);
});

test("the sort label is a toggle that flips the order, keeps filters and drops paging", async () => {
  const html = await body("/records?organization=Health&offset=1&limit=1");
  const href = /<a class="sort-toggle" href="([^"]+)"/.exec(html)?.[1];
  assert.ok(href, "sort toggle present");
  const next = new URL(href.replaceAll("&amp;", "&"), "https://fixture.test");
  assert.equal(next.pathname, "/records");
  assert.equal(next.searchParams.get("sort"), "oldest");
  assert.equal(next.searchParams.get("organization"), "Health");
  assert.equal(next.searchParams.get("offset"), null);
  const back = await body("/records?sort=oldest");
  assert.match(back, /<a class="sort-toggle" href="\/records\?sort=newest#results-section"[^>]*>oldest first<\/a>/);
});

test("the refine form keeps filters it has no control for and offers a year field", async () => {
  const html = await body("/records?redaction_presence=present&ocr_quality=uncertain&year=2026");
  const form = /<details class="refine-wrap"(?: open)?>[\s\S]*?<\/details>/.exec(html)?.[0] ?? "";
  assert.match(form, /<input type="hidden" name="redaction_presence" value="present">/);
  assert.match(form, /<input type="hidden" name="ocr_quality" value="uncertain">/);
  assert.match(form, /name="year"[^>]*value="2026"/);
  assert.doesNotMatch(form, /type="hidden" name="(?:offset|q|organization|sort|year)"/);
  // A from/to range replaces the year field instead of conflicting with it.
  const ranged = await body("/records?from=2026-01-01");
  assert.match(ranged, /<input type="hidden" name="from" value="2026-01-01">/);
  assert.doesNotMatch(/<details class="refine-wrap"(?: open)?>[\s\S]*?<\/details>/.exec(ranged)?.[0] ?? "", /name="year"/);
});

test("active filters render as removable chips that drop one filter and paging", async () => {
  const html = await body("/records?organization=Health&redaction_presence=present&year=2026&offset=1&limit=1");
  const chips = [...html.matchAll(/<a class="filter-chip filter-chip--active" href="([^"]+)" aria-label="Remove ([^"]+)"/g)];
  assert.equal(chips.length, 3);
  for (const [, href, label] of chips) {
    const next = new URL(href.replaceAll("&amp;", "&"), "https://fixture.test");
    assert.equal(next.searchParams.get("offset"), null, label);
    const kept = ["organization", "redaction_presence", "year"].filter((k) => next.searchParams.has(k));
    assert.equal(kept.length, 2, `${label} drops exactly one filter`);
  }
  assert.doesNotMatch(await body("/records"), /filter-chip--active/);
});

test("the header marks the active nav item and the theme from the cookie", async () => {
  const records = await body("/records", { cookie: "nsfoi_theme=dark" });
  assert.match(records, /<a href="\/records" aria-current="page">Browse/);
  assert.match(records, /<a href="\/theme\?mode=dark&amp;next=%2Frecords" aria-current="true">Dark/);
  assert.match(await body("/"), /aria-current="page">Search/);
  assert.match(await body("/methods"), /aria-current="page">About/);
});

test("compact pages carry no inline style attributes and a strict CSP", async () => {
  const f = fixture();
  try {
    const response = await worker.fetch(request("/records?organization=Health&year=2026"), f.env);
    const html = await response.text();
    assert.doesNotMatch(html, /\sstyle=/);
    assert.match(response.headers.get("content-security-policy") ?? "", /img-src 'self'/);
  } finally { f.close(); }
});

test("one Filter & sort disclosure holds the redaction and reading-quality groups and stays collapsed on arrival (#188)", async () => {
  const html = await body("/records?redaction_presence=present");
  assert.doesNotMatch(html, /Filter by redactions or reading quality<\/summary>/);
  assert.doesNotMatch(html, /<details class="refine-wrap" open>/, "facet routes must not auto-expand Filter & sort");
  const form = /<details class="refine-wrap">[\s\S]*?<\/details>/.exec(html)?.[0] ?? "";
  assert.match(form, /<summary>Filter &amp; sort <span class="now">Now: Has redacted parts · newest first<\/span><\/summary>/);
  assert.match(html, /hero--results/, "active facet routes use compact results header");
  assert.match(html, /filter-chip--clear[^>]*>Clear all<\/a>/);
  const { facetLinks } = await import("./compact.ts");
  const bare = facetLinks([{ facet: "redaction_presence", value: "present", result_count: 3 }], new URLSearchParams(), "/records", "#results-section", "offset", true, true);
  assert.match(bare, /^<div class="facet-links facet-links--bare">/);
  assert.doesNotMatch(bare, /<details/);
});

test("exemption facet link stays current for a spaced or s.-prefixed value (#120)", async () => {
  const { facetLinks } = await import("./compact.ts");
  const html = facetLinks([{ facet: "exemption", value: "20(1)", result_count: 3 }], new URLSearchParams("exemption=s.+20(1)"), "/records", "");
  assert.match(html, /aria-current="true">s\. 20\(1\) \(3\)/);
  assert.match(html, /Filter by redactions, exemptions, tables, charts or reading quality/);
});

test("records that share a request number say which copy they are, and none is hidden (#177)", () => {
  const quality = JSON.stringify({ status: "validated", public_warning: [], ocr_quality: "embedded_exact", confidence_bucket: "high" });
  const row = (record_id, request_number, title) => ({ record_id, request_number, title, quality_json: quality, published_date: "2025-05-21" });
  const rows = [
    row("5mwn-fhsf", "2024-02761-ECC", "Environmental records"),
    row("6ga6-apuw", "2024-02761-ECC", "Environmental records"),
    row("2nhe-v3m6", "2024-02761-ECC", "Environmental records"),
    row("aijw-vw5b", "2023-00401-PRE", "Another release"),
  ];
  const copies = copyGroups(rows);
  assert.equal(copies.size, 3, "only the records that share a request number carry a copy note");
  const html = rows.map((r) => resultCard(r, "", "/records", copies.get(r.record_id))).join("");
  // Every card is still rendered: labelling never drops a record.
  for (const r of rows) assert.match(html, new RegExp(`href="/records/${r.record_id}"`));
  assert.equal((html.match(/class="result-copy ui"/g) || []).length, 3);
  assert.match(html, /Portal ID 5mwn-fhsf/);
  assert.match(html, /Portal ID 6ga6-apuw/);
  assert.match(html, /Portal ID 2nhe-v3m6/);
  assert.match(html, /Multiple records in this list share request number 2024-02761-ECC and the same title \(portal ID 5mwn-fhsf\)\. They are kept as separate records\./);
  // No count or ordinal: the pager appends the next page into the same list, so a count computed
  // from one result page would contradict the cards rendered next to it.
  assert.doesNotMatch(html, /Record \d+ of \d+/);
  // One request number, different documents: neither "same title" nor a copy claim.
  const mixed = copyGroups([row("aa-1", "2024-00001-XX", "Report"), row("aa-2", "2024-00001-XX", "Cover letter")]);
  assert.match(resultCard({ ...row("aa-1", "2024-00001-XX", "Report"), quality_json: quality }, "", "/records", mixed.get("aa-1")),
    /Another record in this list has request number 2024-00001-XX \(portal ID aa-1\)\. It is a separate record, and both stay listed\./);
  // An empty title is not the same title.
  assert.equal(copyGroups([row("cc-1", "2024-00002-XX", ""), row("cc-2", "2024-00002-XX", "")]).get("cc-1").same_title, false);
  // A request-number field holding a document title is not a request number, so it never groups.
  assert.equal(copyGroups([row("bb-1", "IAP Services Contact List", "x"), row("bb-2", "IAP Services Contact List", "x")]).size, 0);
});

test("a quoted phrase search keeps its quote marks in the box and says what the quotes do (#177)", async () => {
  const html = await body("/records?q=%22tailneedle+repeated%22");
  assert.match(html, /<input id="q" type="search" name="q" maxlength="200" value="&quot;tailneedle repeated&quot;">/);
  assert.match(html, /Results for .tailneedle repeated./, "the heading shows the words, not the marks");
  assert.match(html, /The words in the quotation marks must sit next to each other, in that order\./);
  // The fixture's one searchable record is found; the phrase-vs-AND difference itself is pinned
  // in compact-search-dense.test.mjs, where the records differ.
  assert.match(html, /href="\/records\/asset-1"/);
  // An unquoted search stays the record-wide AND and shows no phrase note.
  const plain = await body("/records?q=tailneedle+repeated");
  assert.doesNotMatch(plain, /The words in the quotation marks must sit next to each other/);
  assert.match(plain, /<input id="q" type="search" name="q" maxlength="200" value="tailneedle repeated">/);
});
