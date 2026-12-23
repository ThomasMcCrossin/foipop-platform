// W5-A #188: honest /datasets badges & caution notes, row-count honesty, no desktop
// vertical table clipping, tightened headings, and /visuals active-filter chips + framing.
import assert from "node:assert/strict";
import { test } from "node:test";
import { EXPLORE_CSS, renderDatasetsPage, renderDatasetDetailPage, renderVisualsPage } from "./explore.ts";

const shell = { css: "", header: "<header></header>", footer: "<footer></footer>" };
const obj = (value) => ({ text: async () => JSON.stringify(value) });
const u = (p) => new URL(`https://fixture.test${p}`);
const html = async (res) => { assert.equal(res.status, 200); return res.text(); };

const csv = (headers, rows) => `${headers.join(",")}\n${rows.map((r) => r.join(",")).join("\n")}\n`;
const dfipRows = Array.from({ length: 22 }, (_, i) => [`Event ${i + 1}`, String((i + 1) * 10)]);
dfipRows[21] = ["TOTAL PER EVENT", "2530"];
const tallRows = Array.from({ length: 65 }, (_, i) => [`Item ${i + 1}`, String(i + 1)]);
const mismatchRows = [["Row 1", "1"], ["Row 2", "2"], ["Row 3", "3"]];

const catalogItems = [
  {
    dataset_id: "74pm-hijz-p0054", asset_id: "74pm-hijz", page_number: 54,
    request_number: "2022-00111-AGR", department: "AGR, Agriculture", year: "2022",
    caption: "Diesel fuel use by depot",
    headers: ["Diesel", "Diesel", "col_8", "col_9", "col_10", "col_11"],
    rows: 2, cols: 6, status: "needs_visual_check", sum_ok: true,
    official_pdf_url: "https://example.test/74pm.pdf",
  },
  {
    dataset_id: "dfip-xq8h-p0070", asset_id: "dfip-xq8h", page_number: 70,
    request_number: "2023-00070-INF", department: "INF, Infrastructure", year: "2023",
    caption: "Event costs by event",
    headers: ["Event", "Amount"],
    rows: 22, cols: 2, status: "needs_visual_check", sum_ok: true,
    official_pdf_url: "https://example.test/dfip.pdf",
  },
  {
    dataset_id: "talltest-a0001", asset_id: "talltest", page_number: 1,
    request_number: "2024-00001-ABC", department: "Health", year: "2024",
    caption: "Long inventory table",
    headers: ["Item", "Value"],
    rows: 65, cols: 2, status: "clean", sum_ok: null,
    official_pdf_url: "https://example.test/tall.pdf",
  },
  {
    dataset_id: "mismatch-a0002", asset_id: "mismatch", page_number: 2,
    request_number: "2024-00002-ABC", department: "Health", year: "2024",
    caption: "Row count mismatch table",
    headers: ["Item", "Value"],
    rows: 5, cols: 2, status: "clean", sum_ok: true,
    official_pdf_url: "https://example.test/mismatch.pdf",
  },
  {
    dataset_id: "jgy5-iex8-p0008", asset_id: "jgy5-iex8", page_number: 8,
    request_number: "2022-00975-DPW", department: "DPW, Public Works", year: "2022",
    caption: "Suppress Items - Total is Null or Zero (Rows and columns)",
    headers: ["Budget", "Actual"],
    rows: 2, cols: 2, status: "clean", sum_ok: null,
    official_pdf_url: "https://example.test/jgy5.pdf",
  },
  {
    dataset_id: "h2h4-nhe6-p0108", asset_id: "h2h4-nhe6", page_number: 108,
    request_number: "2024-02080-HEA", department: "HEA, Health", year: "2024",
    caption: "2024-02080-HEA",
    headers: ["Staffing invoice for DCG clinic(s)", "col_2", "col_3", "col_4", "col_5"],
    rows: 2, cols: 5, status: "clean", sum_ok: true,
    official_pdf_url: "https://example.test/h2h4.pdf",
  },
];

const shard = {
  "74pm-hijz-p0054": {
    ...catalogItems[0],
    csv: csv(["Diesel", "Diesel", "col_8", "col_9", "col_10", "col_11"], [["North", "North", "1", "2", "3", "4"], ["South", "South", "5", "6", "7", "8"]]),
  },
  "dfip-xq8h-p0070": {
    ...catalogItems[1],
    csv: csv(["Event", "Amount"], dfipRows),
  },
  "talltest-a0001": {
    ...catalogItems[2],
    csv: csv(["Item", "Value"], tallRows),
  },
  "mismatch-a0002": {
    ...catalogItems[3],
    csv: csv(["Item", "Value"], mismatchRows),
  },
  "jgy5-iex8-p0008": {
    ...catalogItems[4],
    csv: csv(["Budget", "Actual"], [["10", "12"], ["20", "18"]]),
  },
  "h2h4-nhe6-p0108": {
    ...catalogItems[5],
    // Mirrors live h2h4-nhe6-p0108.csv where unlabelled columns are blank header cells (,,,,).
    csv: csv(["Staffing invoice for DCG clinic(s)", "", "", "", ""], [["Clinic A", "1", "2", "3", "4"], ["Clinic B", "5", "6", "7", "8"]]),
  },
};

const visualItems = [
  {
    page_id: "v1", asset_id: "a-chart", page_number: 1, request_number: "2022-00975-DPW",
    department: "Public Works", year: "2022", avif_rel: "a/p1.avif", visual_subtype: "chart",
    caption: "Funding chart", width: 1236, height: 1600, official_pdf_url: "https://example.test/c.pdf",
  },
  {
    page_id: "v2", asset_id: "a-photo", page_number: 2, request_number: "2023-02135-BNS",
    department: "Service NS", year: "2023", avif_rel: "b/p2.avif", visual_subtype: "photo",
    caption: "Building photo", width: 1236, height: 1600, official_pdf_url: "https://example.test/p.pdf",
  },
];

const env = {
  SITE_TITLE: "FOIPOP",
  PUBLIC_OBJECTS: {
    async get(key) {
      if (key === "exports/datasets-catalog.json") return obj({ total: catalogItems.length, items: catalogItems, topics: [] });
      if (key === "exports/visual-plates-catalog.json") return obj({ total: visualItems.length, items: visualItems });
      if (key.startsWith("exports/dataset-shards/")) return obj(shard);
      return null;
    },
  },
};

test("74pm-hijz-p0054: synthetic headers & non-clean status never show Totals checked", async () => {
  const page = await html(await renderDatasetsPage(u("/datasets"), env, "GET", shell));
  assert.match(page, /<li>Diesel<\/li><\/ul>/);
  assert.doesNotMatch(page, /<li>Diesel<\/li><li>Diesel<\/li>/);

  const reconciled = await (await renderDatasetsPage(u("/datasets?status=reconciled"), env, "GET", shell, true)).json();
  assert.ok(!reconciled.results.some((r) => r.dataset_id === "74pm-hijz-p0054"), "excluded from status=reconciled");
  const unverified = await (await renderDatasetsPage(u("/datasets?status=unverified"), env, "GET", shell, true)).json();
  assert.ok(unverified.results.some((r) => r.dataset_id === "74pm-hijz-p0054"), "included in status=unverified");

  const detail = await html(await renderDatasetDetailPage("/datasets/74pm-hijz-p0054", env, "GET", shell));
  assert.match(detail, />Needs visual check<\/a>/);
  assert.doesNotMatch(detail, />Totals checked<\/a>/);
  assert.match(detail, /class="ds-caution-note" role="note"/);
  assert.ok(detail.indexOf('class="ds-caution-note"') < detail.indexOf("<table"), "caution note sits above the table");
  assert.match(detail, /Flagged for visual check/);
  assert.match(detail, /placeholder names/);
  assert.match(detail, /Automatic column sums matched, but layout and header checks did not pass\./);
  assert.match(detail, /href="\/records\/74pm-hijz#page-54"/);
});

test("dfip-xq8h-p0070: all 22 rows render without desktop vertical clipping; >60 rows gets tall class + hint; mismatch shows both counts", async () => {
  const detail = await html(await renderDatasetDetailPage("/datasets/dfip-xq8h-p0070", env, "GET", shell));
  assert.match(detail, />Needs visual check<\/a>/);
  assert.doesNotMatch(detail, />Totals checked<\/a>/);
  assert.match(detail, /class="ds-caution-note" role="note"/);
  const tbody = detail.match(/<tbody>([\s\S]*?)<\/tbody>/);
  assert.ok(tbody, "tbody present");
  assert.equal((tbody[1].match(/<tr>/g) ?? []).length, 22, "all 22 rows are rendered");
  assert.match(detail, /TOTAL PER EVENT/);
  assert.match(detail, /class="data-scroll"/);
  assert.doesNotMatch(detail, /data-scroll--tall/);

  const tall = await html(await renderDatasetDetailPage("/datasets/talltest-a0001", env, "GET", shell));
  assert.match(tall, /class="data-scroll data-scroll--tall"/);
  assert.match(tall, /Showing 65 rows — scroll inside the table to view all rows\./);

  const mismatch = await html(await renderDatasetDetailPage("/datasets/mismatch-a0002", env, "GET", shell));
  assert.match(mismatch, />Needs visual check<\/a>/);
  assert.doesNotMatch(mismatch, />Totals checked<\/a>/);
  assert.match(mismatch, /3 rendered rows \(catalog lists 5\) × 2 cols/);
  assert.match(mismatch, /Catalog metadata lists 5 rows while 3 rows are shown below\./);
});

test("jgy5-iex8-p0008 Cognos filter caption falls back to a structured heading and keeps raw caption", async () => {
  const detail = await html(await renderDatasetDetailPage("/datasets/jgy5-iex8-p0008", env, "GET", shell));
  assert.match(detail, /<h1 id="ds-title">Budget · Actual — request 2022-00975-DPW \(p\.8\)<\/h1>/);
  assert.doesNotMatch(detail, /<h1[^>]*>[^<]*Suppress Items/);
  assert.match(detail, /<p class="ds-source-note">Suppress Items - Total is Null or Zero \(Rows and columns\)<\/p>/);
});

test("h2h4-nhe6-p0108 bare request-ID heading falls back and synthetic columns force Needs visual check", async () => {
  const detail = await html(await renderDatasetDetailPage("/datasets/h2h4-nhe6-p0108", env, "GET", shell));
  assert.match(detail, /<h1 id="ds-title">Staffing invoice for DCG clinic\(s\) — request 2024-02080-HEA \(p\.108\)<\/h1>/);
  assert.match(detail, />Needs visual check<\/a>/);
  assert.doesNotMatch(detail, />Totals checked<\/a>/);
  assert.match(detail, /class="ds-caution-note" role="note"/);
});

test("/visuals?type=chart&request=... and type=photo&request=... expose removable active-filter chips", async () => {
  const chart = await html(await renderVisualsPage(u("/visuals?type=chart&request=2022-00975-DPW"), env, "GET", shell));
  const chartRow = chart.match(/<p class="active-filters" aria-label="Active filters">([\s\S]*?)<\/p>/);
  assert.ok(chartRow, "active-filter row present");
  assert.ok(chart.indexOf('</nav>') < chart.indexOf('class="active-filters"'), "active filters follow subtype pills");
  assert.match(chartRow[1], /href="\/visuals\?type=chart" aria-label="Remove request filter: Request: 2022-00975-DPW">Request: 2022-00975-DPW <span aria-hidden="true">×<\/span><\/a>/);
  assert.match(chartRow[1], /<a class="filter-chip filter-chip--clear" href="\/visuals">Clear all<\/a>/);

  const photo = await html(await renderVisualsPage(u("/visuals?type=photo&request=2023-02135-BNS"), env, "GET", shell));
  const photoRow = photo.match(/<p class="active-filters" aria-label="Active filters">([\s\S]*?)<\/p>/);
  assert.ok(photoRow, "photo active-filter row present");
  assert.match(photoRow[1], /href="\/visuals\?type=photo" aria-label="Remove request filter: Request: 2023-02135-BNS"/);
  assert.match(photoRow[1], /<a class="filter-chip filter-chip--clear" href="\/visuals">Clear all<\/a>/);

  const noFilters = await html(await renderVisualsPage(u("/visuals"), env, "GET", shell));
  assert.doesNotMatch(noFilters, /class="active-filters"/);
});

test("EXPLORE_CSS: contain framing for portrait plates, no unconditional desktop data-scroll clipping", () => {
  assert.match(EXPLORE_CSS, /\.visual-card__media img \{[^}]*object-fit: contain; object-position: center/);
  assert.doesNotMatch(EXPLORE_CSS, /object-fit:\s*cover/);
  assert.doesNotMatch(EXPLORE_CSS, /object-position:\s*top center/);
  const baseScroll = EXPLORE_CSS.match(/\.data-scroll \{([^}]*)\}/);
  assert.ok(baseScroll, ".data-scroll base rule present");
  assert.doesNotMatch(baseScroll[1], /max-block-size/, "base .data-scroll has no unconditional 72vh clip");
  assert.match(EXPLORE_CSS, /\.data-scroll--tall \{ max-block-size: 72vh; overflow-y: auto; \}/);
  assert.match(EXPLORE_CSS, /@media \(max-width: 42rem\) \{ \.data-scroll \{ max-block-size: none; \} \}/);
  assert.match(EXPLORE_CSS, /\.ds-badge--caution \{[^}]*border-color: var\(--caution\); background: var\(--caution-bg\); color: var\(--caution-ink\);/);
  assert.match(EXPLORE_CSS, /\.ds-caution-note \{[^}]*border-inline-start: 4px solid var\(--caution\)/);
});
