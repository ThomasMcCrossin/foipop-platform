// #130 Design Review Board polish for /transparency, /datasets, /visuals (explore.ts only).
import assert from "node:assert/strict";
import { test } from "node:test";
import worker from "./index.ts";
import { EXPLORE_CSS, renderVisualsPage, renderDatasetsPage } from "./explore.ts";

const sl = (n) => ({
  summary: { releases: n, pages: n * 10, redacted_releases: 5, redacted_release_pct: 50, redacted_pages: 1, redacted_page_pct: 1, boxes: 9 },
  portfolios: [{ slug: "h", name: "Health", raw_org: "H", codes: ["H"], releases: 9, pages: 9, redacted_releases: 4, redacted_release_pct: 44, redacted_page_pct: 1, boxes: 3, top_exemption: "14(1)",
    ministers: [{ name: "Zed Minister", party: "PC", period: "2021-08–present", releases: 1234, redacted_release_pct: 40, boxes: 3 }] }],
  departments: [{ department: "Health", raw_org: "H", releases: 9, pages: 9, redacted_releases: 4, redacted_release_pct: 44, redacted_page_pct: 1, boxes: 3, top_exemption: "14(1)", ministers: [] }],
  ministers: [{ name: "Zed Minister", party: "PC", portfolios: ["Health"], tenures: ["2021-08–present"], raw_org: "H", releases: 9, pages: 9, redacted_releases: 4, redacted_release_pct: 44, redacted_page_pct: 1, boxes: 3, top_exemption: "14(1)" }],
  exemptions: [{ code: "14(1)", title: "Advice", description: "d", releases: 7, pages: 9 }],
});
const OBS = {
  generated_at: "2026-12-10T00:00:00Z",
  summary: { total_releases: 100, total_pages: 900, redacted_releases: 50, redacted_release_pct: 50, redacted_pages: 9, redacted_page_pct: 1, total_redaction_boxes: 9, total_tables: 1, total_visual_plates: 1, departments_tracked: 1, ministers_tracked: 1 },
  by_year: [{ year: "2021", releases: 100, pages: 900, redacted_releases: 50, redacted_release_pct: 50, redacted_pages: 9, redacted_page_pct: 1, boxes: 9 }],
  by_term: [], by_department: sl(100).departments, by_exemption: sl(100).exemptions,
  slices: { all: sl(100), "year:2021": sl(100) }, top_redacted: [],
};
const objEnv = (objects) => ({
  SITE_TITLE: "FOIPOP", PUBLIC_BASE_URL: "https://nsfoi.ca",
  DB: { prepare() { throw new Error("no D1"); } },
  PUBLIC_OBJECTS: { async get(k) { const v = objects[k]; if (v === undefined) return null; const t = JSON.stringify(v); return { size: t.length, etag: '"a"', async text() { return t; } }; } },
});
const shell = { css: "", header: "<header></header>", footer: "<footer></footer>" };
const u = (p) => new URL(`https://fixture.test${p}`);

test("/transparency: exports sit inside a compact details menu with every link kept", async () => {
  const res = await worker.fetch(new Request("https://nsfoi.ca/transparency"), objEnv({ "exports/transparency-observatory.json": OBS }));
  const text = await res.text();
  const m = text.match(/<details class="export-menu"[^>]*><summary>Export data ▾<\/summary>([\s\S]*?)<\/details>/);
  assert.ok(m, "export-menu details present");
  for (const h of ["by-department.csv", "by-minister.csv", "by-exemption.csv", "/transparency/by-year.csv", "/api/transparency"]) {
    assert.ok(m[1].includes(h), `export link ${h} inside the menu`);
  }
  assert.ok(text.indexOf('id="obs-kpis"') < text.indexOf('class="export-menu"'), "KPIs precede exports");
});

test("/transparency spells out releases and never shows rel.", async () => {
  const res = await worker.fetch(new Request("https://nsfoi.ca/transparency"), objEnv({ "exports/transparency-observatory.json": OBS }));
  const text = await res.text();
  assert.doesNotMatch(text, /\brel\.(?!\w)/);
  assert.doesNotMatch(text, /% red\./);
  assert.match(text, /1,234 releases, 40% redacted/);
  assert.match(text, /Top exemption \(7 releases\)/);
  assert.match(text, /<div class="obs-scroll"><svg class="obs-svg"/);
});

test("CSS: balanced KPI grid, badge contrast per theme, chart scroll floor, pill rail, table wrap", () => {
  assert.match(EXPLORE_CSS, /\.kpi-grid \{[^}]*repeat\(2, minmax\(0, 1fr\)\)/);
  assert.match(EXPLORE_CSS, /@media \(min-width: 52rem\) \{ \.kpi-grid \{ grid-template-columns: repeat\(3,/);
  assert.match(EXPLORE_CSS, /\.obs-scroll \{ overflow-x: auto/);
  assert.match(EXPLORE_CSS, /\.obs-svg \{[^}]*min-inline-size: 32rem/);
  // The panel's grid column must be able to shrink below the SVG floor, or the page itself scrolls sideways on phones.
  assert.match(EXPLORE_CSS, /\.chart-panel \{[^}]*grid-template-columns: minmax\(0, 1fr\)/);
  // Default (light and auto-light) badge text is dark; dark overrides cover auto-dark and forced dark.
  assert.match(EXPLORE_CSS, /\n\.party-badge--pc \{[^}]*color: oklch\(0\.38 /);
  assert.match(EXPLORE_CSS, /prefers-color-scheme: dark\) \{\s*:root:not\(\[data-theme="light"\]\) \.party-badge--pc \{ color: oklch\(0\.8 /);
  assert.match(EXPLORE_CSS, /:root\[data-theme="dark"\] \.party-badge--lib \{ color: oklch\(0\.8 /);
  // #152: phone pills wrap so every topic is visible; no hidden-scrollbar rail, no clipped column headings.
  const rail = EXPLORE_CSS.match(/@media \(max-width: 42rem\) \{\s*\.subtype-pills a \{([^}]*)\}/);
  assert.ok(rail, "wrapping pill rule under 42rem");
  assert.match(rail[1], /overflow-wrap: anywhere/);
  assert.doesNotMatch(EXPLORE_CSS, /\.subtype-pills \{[^}]*flex-wrap: nowrap/);
  assert.doesNotMatch(EXPLORE_CSS, /scrollbar-width: none/);
  assert.doesNotMatch(EXPLORE_CSS, /\.ds-headers li \{[^}]*(26ch|ellipsis)/);
  assert.match(EXPLORE_CSS, /\.data-table thead th \{[^}]*white-space: normal; max-inline-size: 18ch/);
  assert.match(EXPLORE_CSS, /@media \(max-width: 42rem\) \{ \.data-scroll \{ max-block-size: none; \} \}/);
  assert.match(EXPLORE_CSS, /\.plate-lightbox__bar \{ position: sticky; inset-block-end: 0/);
  assert.match(EXPLORE_CSS, /\.plate-lightbox img \{[^}]*max-block-size: calc\(94svh - 6rem\)/);
});

const visuals = [{ page_id: "p1", asset_id: "a1", page_number: 5, request_number: "2024-1", department: "Health", year: "2024", avif_rel: "a/p1.avif", visual_subtype: "map", caption: "Site map" }];
const vEnv = { SITE_TITLE: "FOIPOP", PUBLIC_OBJECTS: { async get(k) { return k === "exports/visual-plates-catalog.json" ? { text: async () => JSON.stringify({ total: 1, items: visuals }) } : null; } } };

test("/visuals: filter controls collapse into a details, open only when a filter is active", async () => {
  const closed = await (await renderVisualsPage(u("/visuals"), vEnv, "GET", shell)).text();
  assert.match(closed, /<details class="filter-disclosure"><summary>Filter<\/summary>\s*<form class="explore-bar"/);
  const open = await (await renderVisualsPage(u("/visuals?q=map"), vEnv, "GET", shell)).text();
  assert.match(open, /<details class="filter-disclosure" open><summary>Filter \(active\)<\/summary>/);
  assert.match(open, /<\/form><\/details>/);
  assert.match(closed, /class="plate-lightbox__bar"/);
});

test("/datasets still renders its topic pill nav", async () => {
  const env = { SITE_TITLE: "F", PUBLIC_OBJECTS: { async get() { return { text: async () => JSON.stringify({ total: 0, items: [], topics: [{ slug: "budgets", label: "Budgets", count: 2 }] }) }; } } };
  const page = await (await renderDatasetsPage(u("/datasets"), env, "GET", shell)).text();
  assert.match(page, /<nav class="subtype-pills" aria-label="Dataset topics">/);
});
