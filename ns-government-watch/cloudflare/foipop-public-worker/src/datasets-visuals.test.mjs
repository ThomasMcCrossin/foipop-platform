// #120 Wave B: /datasets and /visuals clickability. Every card fact is a filter link,
// status=unverified filters, the detail page has a breadcrumb and "More tables", and
// /visuals has a zero-JS popover lightbox and never shows "PDF p.N" without a PDF link.
import assert from "node:assert/strict";
import { test } from "node:test";
import { renderDatasetsPage, renderDatasetDetailPage, renderVisualsPage } from "./explore.ts";

const shell = { css: "", header: "<header></header>", footer: "<footer></footer>" };
const obj = (value) => ({ text: async () => JSON.stringify(value) });

const datasets = [
  { dataset_id: "ds-aaa", asset_id: "asset-1", page_number: 3, request_number: "2024-00123", department: "Health",
    year: "2024", caption: "Overtime by unit", headers: ["Unit", "Hours", "12"], rows: 4, cols: 3, status: "clean",
    sum_ok: true, topics: ["budgets"], official_pdf_url: "https://example.test/a.pdf" },
  { dataset_id: "ds-bbb", asset_id: "asset-2", page_number: 7, request_number: "2023-00009", department: "Justice",
    year: "2023", caption: "Contracts", headers: ["Vendor"], rows: 2, cols: 1, status: "reconciled", sum_ok: false, topics: [] },
];
const shard = { "ds-aaa": { ...datasets[0], csv: "Unit,Hours,12\nWard A,10,1\n" } };
const visuals = [
  { page_id: "p1", asset_id: "asset-1", page_number: 5, request_number: "2024-00123", department: "Health", year: "2024",
    avif_rel: "a/p1.avif", visual_subtype: "map", caption: "Site map", official_pdf_url: "https://example.test/a.pdf" },
  { page_id: "p2", asset_id: "asset-2", page_number: 2, request_number: "2023-00009", department: "Justice", year: "2023",
    avif_rel: "b/p2.avif", visual_subtype: "photo", caption: "Building photo" },
];
const env = {
  SITE_TITLE: "FOIPOP",
  PUBLIC_OBJECTS: {
    async get(key) {
      if (key === "exports/datasets-catalog.json") return obj({ total: datasets.length, items: datasets, topics: [] });
      if (key === "exports/visual-plates-catalog.json") return obj({ total: visuals.length, items: visuals });
      if (key.startsWith("exports/dataset-shards/")) return obj(shard);
      return null;
    },
  },
};
const html = async (res) => { assert.equal(res.status, 200); return res.text(); };
const u = (p) => new URL(`https://fixture.test${p}`);

test("/datasets status=unverified keeps only non-clean or unsummed tables", async () => {
  const body = await (await renderDatasetsPage(u("/datasets?status=unverified"), env, "GET", shell, true)).json();
  assert.deepEqual(body.results.map((r) => r.dataset_id), ["ds-bbb"]);
  const page = await html(await renderDatasetsPage(u("/datasets"), env, "GET", shell));
  assert.match(page, /<option value="unverified"/);
});

test("/datasets cards link department, request, year and quality badge", async () => {
  const page = await html(await renderDatasetsPage(u("/datasets"), env, "GET", shell));
  assert.match(page, /href="\/datasets\?department=Health"/);
  assert.match(page, /href="\/datasets\?request=2024-00123"/);
  assert.match(page, /href="\/datasets\?year=2024"/);
  assert.match(page, /href="\/datasets\?status=reconciled"[^>]*>Totals checked/);
  // No PDF URL: page label is plain "p.N", never "PDF p.N".
  assert.doesNotMatch(page, /PDF p\.7/);
});

test("/datasets/<id> has hierarchical breadcrumb, header links and More tables", async () => {
  const page = await html(await renderDatasetDetailPage("/datasets/ds-aaa", env, "GET", shell));
  assert.match(page, /<nav class="ds-crumbs" aria-label="Breadcrumb"><ol>/);
  assert.match(page, /All tables<\/a><\/li><li><a href="\/datasets\?department=Health">Health/);
  assert.match(page, /href="\/datasets\?department=Health&amp;year=2024">2024/);
  assert.match(page, /<th scope="col"><a href="\/datasets\?q=Unit">Unit<\/a><\/th>/);
  assert.match(page, /<th scope="col">12<\/th>/);
  assert.match(page, /More tables/);
  assert.match(page, /href="\/datasets\?asset=asset-1"/);
  assert.match(page, /href="\/datasets\?topic=budgets"/);
  assert.match(page, /href="\/records\?organization=Health&amp;year=2024"/);
});

test("/visuals cards use a zero-JS popover lightbox and linked meta", async () => {
  const page = await html(await renderVisualsPage(u("/visuals"), env, "GET", shell));
  assert.match(page, /<button type="button" class="visual-card__media" popovertarget="plate-1"/);
  assert.match(page, /<div id="plate-1" popover class="plate-lightbox"/);
  assert.match(page, /popovertargetaction="hide"/);
  assert.doesNotMatch(page, /<script/);
  assert.match(page, /<a href="\/records\/asset-1#page-5">Site map<\/a>/);
  assert.match(page, /href="\/visuals\?type=map"/);
  assert.match(page, /href="\/visuals\?department=Health"/);
  assert.match(page, /href="\/visuals\?request=2024-00123"/);
  assert.match(page, /href="\/visuals\?asset=asset-1"/);
  assert.match(page, /<select name="year">/);
  // Plate without a PDF URL never claims "PDF p.2".
  assert.doesNotMatch(page, /PDF p\.2/);
});

test("/visuals filters by year, request and asset", async () => {
  const ids = async (qs) =>
    (await (await renderVisualsPage(u(`/visuals?${qs}`), env, "GET", shell, true)).json()).results.map((r) => r.page_id);
  assert.deepEqual(await ids("year=2023"), ["p2"]);
  assert.deepEqual(await ids("request=2024-00123"), ["p1"]);
  assert.deepEqual(await ids("asset=asset-2"), ["p2"]);
  const page = await html(await renderVisualsPage(u("/visuals?asset=asset-2&type=photo"), env, "GET", shell));
  assert.match(page, /<input type="hidden" name="asset" value="asset-2">/);
});
