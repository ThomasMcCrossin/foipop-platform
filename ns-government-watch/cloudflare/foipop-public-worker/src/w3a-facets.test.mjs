// #167 Wave 3A: honest facet labels, catalogue request numbers, tidy dataset and visual cards,
// the transparency count notes, and the code-sample scroll cue.
import assert from "node:assert/strict";
import { test } from "node:test";
import { renderDatasetsPage, renderDatasetDetailPage, renderTransparencyPage, renderVisualsPage } from "./explore.ts";
import { requestNumberLike } from "./compact-search.ts";
import { facetLinks } from "./compact.ts";

const shell = { css: "", header: "<header></header>", footer: "<footer></footer>" };
const obj = (value) => ({ text: async () => JSON.stringify(value) });
const u = (p) => new URL(`https://fixture.test${p}`);
const html = async (res) => { assert.equal(res.status, 200); return res.text(); };

test("a catalogue value that is a document title is not a request number", () => {
  for (const good of ["2025-02947-SNS", "2024-00123", "REQ-123-XYZ", "F-2020-0001"])
    assert.equal(requestNumberLike(good), true, good);
  for (const title of ["IAP Services Annual Report 2025-2026", "Criteria for Publishing Access to Information Requests", "Contact", "", null])
    assert.equal(requestNumberLike(title), false, String(title));
});

test("the redaction facet says the status is unknown, never that no redactions exist", () => {
  const links = facetLinks(
    [{ facet: "redaction_presence", value: "unknown", result_count: 2825 },
     { facet: "redaction_presence", value: "present", result_count: 3567 }],
    new URLSearchParams(""), "/records", "#results-section", "offset", true, true);
  assert.match(links, /Redaction status unknown/);
  assert.doesNotMatch(links, /No redactions detected/);
  assert.match(links, /title="No passage or cell in this copy is marked as a redaction. That is not a confirmation that nothing was withheld."/);
});

const datasets = [
  { dataset_id: "ds-code", asset_id: "asset-1", page_number: 3, request_number: "2024-00123", department: "Health",
    year: "2024", caption: "Overtime by unit", headers: ["Unit", "20(1)", "12"], rows: 4, cols: 3, status: "clean",
    sum_ok: null, topics: [], official_pdf_url: "https://example.test/a.pdf" },
  { dataset_id: "ds-image", asset_id: "asset-2", page_number: 7, request_number: "IAP Services Annual Report 2025-2026",
    department: "Justice", year: "2023", caption: "[Image: a chart of cost drivers across entities]",
    headers: ["col_1"], rows: 1, cols: 1, status: "clean", sum_ok: null, topics: [] },
  { dataset_id: "ds-long", asset_id: "asset-3", page_number: 9, request_number: "2023-00009", department: "Justice",
    year: "2023", caption: "x".repeat(150) + "circular node", headers: ["A", "B"], rows: 2, cols: 2, status: "clean",
    sum_ok: null, topics: [] },
];
const visuals = [
  { page_id: "p1", asset_id: "a1", page_number: 5, request_number: "2024-00123", department: "Health", year: "2024",
    avif_rel: "a/p1.avif", visual_subtype: "map", caption: "Site map", width: 1200, height: 800 },
  { page_id: "p2", asset_id: "a1", page_number: 9, request_number: "2024-00123", department: "Health", year: "2024",
    avif_rel: "a/p9.avif", visual_subtype: "map", caption: "Site map", width: 1200, height: 800 },
  { page_id: "p3", asset_id: "a2", page_number: 2, request_number: "2023-00009", department: "Justice", year: "2023",
    avif_rel: "b/p2.avif", visual_subtype: "prose", caption: "Letter page", width: 1200, height: 1600 },
];
const env = {
  SITE_TITLE: "FOIPOP",
  PUBLIC_OBJECTS: {
    async get(key) {
      if (key === "exports/datasets-catalog.json") return obj({ total: datasets.length, items: datasets, topics: [] });
      if (key === "exports/visual-plates-catalog.json") return obj({ total: visuals.length, items: visuals });
      return null;
    },
  },
};

test("a redaction code is never a column heading and an image description is not a clean table", async () => {
  const page = await html(await renderDatasetsPage(u("/datasets"), env, "GET", shell));
  assert.doesNotMatch(page, /<li>20\(1\)<\/li>/);
  assert.match(page, /<li>Unit<\/li>/);
  // The image-description row is labelled for what it is.
  assert.match(page, /Page description, not a clean table/);
  // A title in the request-number field is never written as "Request <title>".
  assert.doesNotMatch(page, /Request IAP Services/);
  // A real table whose headings are short codes is still a table, not a page description.
  assert.match(page, /Clean table/);
});

test("a caption the export cut mid-word shows an ellipsis instead of a half word", async () => {
  const page = await html(await renderDatasetsPage(u("/datasets"), env, "GET", shell));
  assert.match(page, /circular node…/);
});

test("every visual subtype has a pill, so the pills add up to the total", async () => {
  const page = await html(await renderVisualsPage(u("/visuals"), env, "GET", shell));
  assert.match(page, /All <span class="pill-count">3<\/span>/);
  assert.match(page, /Maps <span class="pill-count">2<\/span>/);
  assert.match(page, /Text page <span class="pill-count">1<\/span>/);
});

test("a repeated plate keeps its page and says which page it repeats", async () => {
  const page = await html(await renderVisualsPage(u("/visuals"), env, "GET", shell));
  assert.match(page, /same caption and size as PDF p\.5/);
  assert.match(page, /#page-9/);
});

function obsFixture() {
  const year = (y, releases, pct) => ({ year: y, releases, redacted_releases: Math.round(releases * pct / 100), redacted_release_pct: pct, pages: releases * 40, redacted_pages: releases, boxes: releases * 10 });
  const byYear = [year("2021", 600, 50), year("2022", 400, 40)];
  const summary = { total_releases: 1001, total_pages: 40000, redacted_releases: 500, redacted_release_pct: 50, redacted_pages: 5000, redacted_page_pct: 12, total_redaction_boxes: 9000, total_tables: 10, total_visual_plates: 3, departments_tracked: 1, ministers_tracked: 1 };
  const sliceFor = (releases, pct) => ({ summary: { releases, pages: releases * 40, redacted_releases: Math.round(releases * pct / 100), redacted_release_pct: pct, redacted_pages: releases, redacted_page_pct: 10, boxes: releases * 10 }, portfolios: [], departments: [], ministers: [], exemptions: [] });
  return {
    generated_at: "2026-12-12T00:00:00Z", summary, by_year: byYear, by_term: [], by_department: [], by_exemption: [], top_redacted: [],
    slices: { all: sliceFor(1001, 50), "year:2021": sliceFor(600, 50), "year:2022": sliceFor(400, 40) },
  };
}

test("transparency says how many releases have no year, and names the flag list it links", async () => {
  const obs = obsFixture();
  const envT = { SITE_TITLE: "FOIPOP", PUBLIC_OBJECTS: { async get() { return obj(obs); } } };
  const page = await html(await renderTransparencyPage(u("/transparency"), envT, "GET", shell));
  // 1,001 releases, 1,000 in the year pills: the one undated release is stated, not hidden.
  assert.match(page, /1 of 1,001 releases has no recorded release year, so the year pills add up to 1,000/);
  assert.match(page, /Redaction flags in the catalogue/);
  assert.match(page, /Releases with a redacted page/);
  assert.match(page, /Two different redaction counts, on purpose: this page counts a release when a page carries a located redaction box/);
  assert.match(page, /also counts a redaction that was printed as text or typed inside a table/);
  assert.doesNotMatch(page, /exemption notice or a passage not shown here/);
  // Each chart bar carries a 26-unit hit area, so the bar is a real target, not a 16px sliver.
  assert.match(page, /class="bar-hit"[^>]*height="26"/);
  assert.match(page, /most measured redaction boxes across all years/);
});

test("W5-A #188: dataset heading guards, inverted badge fix, wide-table nowrap/scroll hint & currency alignment", async () => {
  const shardEntries = {
    "24yi-a4ji-p0005": {
      dataset_id: "24yi-a4ji-p0005", asset_id: "24yi-a4ji", page_number: 5,
      request_number: "IAP Services Annual Report 2025-2026", department: "", year: "2026",
      caption: "[Image: A horizontal timeline infographic showing key statistics for the 2025/26 period. The timeline consists of a central blue ribbon with eight circular node",
      headers: ["Statistic", "Value"], rows: 3, cols: 2, status: "clean", sum_ok: null,
      official_pdf_url: "https://example.test/a.pdf",
      csv: "Statistic,Value\nApplications received,\"3,737\"\nCompleted within 30 days,82%\nPIAs completed,43\n",
    },
    "2hgp-6kku-p0043": {
      dataset_id: "2hgp-6kku-p0043", asset_id: "2hgp-6kku", page_number: 43,
      request_number: "2026-00807-EDU", department: "EDU, Education", year: "2026",
      caption: "A 3D pie chart illustrating the distribution of cost drivers by Education Entity. The chart is divided into six segments: NSTU (53%), NSGEU (12%), CUPE (22%), N",
      headers: ["Education Entity", "Percentage"], rows: 5, cols: 2, status: "clean", sum_ok: null,
      official_pdf_url: "https://example.test/b.pdf",
      csv: "Education Entity,Percentage\nNSTU,53%\nNSGEU,12%\nCost Driver,Percentage\nSalaries and Benefits,82%\n",
    },
    "2hgp-6kku-p0028": {
      dataset_id: "2hgp-6kku-p0028", asset_id: "2hgp-6kku", page_number: 28,
      request_number: "2026-00807-EDU", department: "EDU, Education", year: "2026",
      caption: "Avg Cost per Class: $169,400 Avg Cost per Student: $11,200",
      headers: ["Entity", "Students", "# of Classes", "25-26 ECEs", "Total Cost (000's)"],
      rows: 2, cols: 5, status: "needs_visual_check", sum_ok: null,
      official_pdf_url: "https://example.test/b.pdf",
      csv: "Entity,Students,# of Classes,25-26 ECEs,Total Cost (000's)\nAVRCE,743,45,133,\"$ 8,811\"\nCBVRCE,637,48,127,\"$ 8,003\"\n",
    },
  };
  const dsEnv = {
    SITE_TITLE: "FOIPOP",
    PUBLIC_OBJECTS: {
      async get(key) {
        if (key.startsWith("exports/dataset-shards/")) return obj(shardEntries);
        return null;
      },
    },
  };
  const cleanStat = await html(await renderDatasetDetailPage("/datasets/24yi-a4ji-p0005", dsEnv, "GET", shell));
  assert.match(cleanStat, /<h1 id="ds-title">Statistic · Value — IAP Services Annual Report 2025-2026 \(p\.5\)<\/h1>/);
  assert.match(cleanStat, />Clean table<\/a>/);
  assert.doesNotMatch(cleanStat, /Page description, not a clean table/);

  const pieSpliced = await html(await renderDatasetDetailPage("/datasets/2hgp-6kku-p0043", dsEnv, "GET", shell));
  assert.match(pieSpliced, /<h1 id="ds-title">Education Entity · Percentage — request 2026-00807-EDU \(p\.43\)<\/h1>/);
  assert.doesNotMatch(pieSpliced, /<h1[^>]*>A 3D pie chart/);
  assert.match(pieSpliced, />Needs visual check<\/a>/);
  assert.doesNotMatch(pieSpliced, />Clean table<\/a>/);
  assert.match(pieSpliced, /class="ds-source-note"/);

  const wideCost = await html(await renderDatasetDetailPage("/datasets/2hgp-6kku-p0028", dsEnv, "GET", shell));
  assert.match(wideCost, /<h1 id="ds-title">Entity · Students · # of Classes — request 2026-00807-EDU \(p\.28\)<\/h1>/);
  assert.match(wideCost, /class="data-table data-table--wide"/);
  assert.match(wideCost, /Scroll sideways to view all 5 columns/);
  assert.match(wideCost, /<td class="cell-code">AVRCE<\/td>/);
  assert.match(wideCost, /<td class="num">\$ 8,811<\/td>/);
});
