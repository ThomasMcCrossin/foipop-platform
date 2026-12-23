/**
 * Zero-JS public explore surfaces & theme preference handler:
 * - GET /theme?mode=light|dark|auto&next=/...       (cookie-backed Light/Dark/Auto switcher, zero JS)
 * - GET /datasets & GET /api/datasets               (searchable catalog of extracted CSV tables + topic packs)
 * - GET /datasets/<id>[.csv|.json]                  (full HTML table viewer + CSV/JSON download from R2 shards)
 * - GET /datasets/download/<pack>.zip               (bulk CSV ZIP packs)
 * - GET /visuals  & GET /api/visuals                (browsable gallery of verified redaction-safe visual plates)
 * - GET /visuals/plates/<asset>/<page>.avif         (safe composited AVIF stream from R2)
 * - GET /transparency, /api/transparency, /*.csv    (Nova Scotia FOIPOP Redaction & Transparency Observatory)
 */
import { EXEMPTION_CODES, requestNumberLike } from "./compact-search.ts";

export interface ExploreEnv {
  SITE_TITLE: string;
  PUBLIC_OBJECTS: {
    get(key: string): Promise<{
      body: ReadableStream | null;
      text(): Promise<string>;
      etag?: string;
      size?: number;
      httpMetadata?: { contentType?: string; cacheControl?: string };
    } | null>;
  };
}

export interface DatasetCatalogItem {
  dataset_id: string;
  asset_id: string;
  page_number: number;
  request_number: string;
  department: string;
  year: string;
  caption: string;
  headers: string[];
  rows: number;
  cols: number;
  status: string;
  sum_ok: boolean | null;
  topics?: string[];
  official_pdf_url: string;
}

interface DatasetCatalogPayload {
  total: number;
  topics?: Array<{ slug: string; label: string; count: number }>;
  packs?: Record<string, { label: string; count: number; bytes?: number }>;
  items: DatasetCatalogItem[];
}

interface MinisterPeriod {
  name: string;
  party: string;
  period: string;
  releases: number;
  redacted_release_pct: number;
  boxes: number;
}

interface TransparencySlice {
  summary: {
    releases: number;
    pages: number;
    redacted_releases: number;
    redacted_release_pct: number;
    redacted_pages: number;
    redacted_page_pct: number;
    boxes: number;
  };
  portfolios: Array<{
    slug: string;
    name: string;
    raw_org: string;
    codes: string[];
    releases: number;
    pages: number;
    redacted_releases: number;
    redacted_release_pct: number;
    redacted_page_pct: number;
    boxes: number;
    top_exemption: string;
    ministers: MinisterPeriod[];
  }>;
  departments: Array<{
    department: string;
    raw_org?: string;
    releases: number;
    pages: number;
    redacted_releases: number;
    redacted_release_pct: number;
    redacted_page_pct: number;
    boxes: number;
    top_exemption: string;
    ministers?: MinisterPeriod[];
  }>;
  ministers: Array<{
    name: string;
    party: string;
    portfolios: string[];
    tenures: string[];
    raw_org: string;
    releases: number;
    pages: number;
    redacted_releases: number;
    redacted_release_pct: number;
    redacted_page_pct: number;
    boxes: number;
    top_exemption: string;
  }>;
  exemptions: Array<{
    code: string;
    title: string;
    description: string;
    releases: number;
    pages: number;
  }>;
}

interface TransparencyObservatory {
  generated_at: string;
  summary: {
    total_releases: number;
    total_pages: number;
    redacted_releases: number;
    redacted_release_pct: number;
    redacted_pages: number;
    redacted_page_pct: number;
    total_redaction_boxes: number;
    total_tables: number;
    total_visual_plates: number;
    departments_tracked: number;
    ministers_tracked?: number;
  };
  by_year: Array<{
    year: string;
    releases: number;
    pages: number;
    redacted_releases: number;
    redacted_release_pct: number;
    redacted_pages: number;
    redacted_page_pct: number;
    boxes: number;
  }>;
  by_term?: Array<{
    slug: string;
    label: string;
    full_label: string;
    span: string;
    releases: number;
    pages: number;
    redacted_releases: number;
    redacted_release_pct: number;
    redacted_pages: number;
    redacted_page_pct: number;
    boxes: number;
  }>;
  by_department: Array<{
    department: string;
    raw_org?: string;
    releases: number;
    pages: number;
    redacted_releases: number;
    redacted_release_pct: number;
    redacted_pages: number;
    redacted_page_pct: number;
    boxes: number;
    top_exemption: string;
    ministers?: MinisterPeriod[];
  }>;
  by_exemption: Array<{
    code: string;
    title: string;
    description: string;
    releases: number;
    pages: number;
  }>;
  slices?: Record<string, TransparencySlice>;
  top_redacted: Array<{
    asset_id: string;
    request_number: string;
    department: string;
    year: string;
    minister?: string;
    title: string;
    pages: number;
    redacted_pages: number;
    redacted_pct: number;
    boxes: number;
    official_pdf_url: string;
  }>;
}

export const DATASET_PACK_PREFIX = "exports/packs/masked-v1/";
const DATASET_PACK_SLUGS = new Set(["all-clean", "budgets", "housing", "environment", "health", "highways", "education", "justice"]);
const TRANSPARENCY_CSV_NAMES = new Set(["by-department.csv", "by-year.csv", "by-exemption.csv", "by-minister.csv"]);

export interface VisualPlateCatalogItem {
  page_id: string;
  asset_id: string;
  page_number: number;
  request_number?: string;
  department?: string;
  year?: string;
  avif_rel: string;
  visual_subtype: string;
  caption: string;
  width?: number;
  height?: number;
  official_pdf_url?: string;
}

const VALID_SUBTYPES: ReadonlyArray<readonly [string, string]> = [
  ["map", "Maps"],
  ["cad_drawing", "CAD drawings"],
  ["photo", "Photos"],
  ["diagram", "Diagrams"],
  ["floorplan", "Floorplans"],
  ["chart", "Charts"],
  ["screenshot", "Screenshots"],
];

const SUBTYPE_LABEL: Record<string, string> = {
  map: "Map",
  cad_drawing: "CAD drawing",
  photo: "Photo",
  diagram: "Diagram",
  floorplan: "Floorplan",
  chart: "Chart",
  screenshot: "Screenshot",
  // A page the reader described as text: still a plate, and it used to be counted in "All"
  // without a pill of its own, so the pills never added up to the total (#167).
  prose: "Text page",
};

function esc(value: string): string {
  return value.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
}

export const EXPLORE_CSS = `
.theme-switch {
  display: inline-flex; align-items: center; gap: 0.15rem;
  padding: 0.15rem; border: 1px solid var(--line); border-radius: 999px;
  background: var(--paper); font-size: var(--step--1);
}
.theme-switch a {
  display: inline-flex; align-items: center; min-block-size: 2rem; padding-inline: 0.55rem;
  border-radius: 999px; text-decoration: none; color: var(--ink-2); font-weight: 550;
}
.theme-switch a[aria-current="true"] {
  background: var(--brand); color: var(--brand-ink); font-weight: 650;
}
@media (hover: hover) and (pointer: fine) {
  .theme-switch a:not([aria-current="true"]):hover { background: var(--surface-2); color: var(--ink); }
}
.explore-head { display: grid; gap: var(--s-xs); padding-block: clamp(1rem, 2.4vw, 2rem) var(--s-s); max-inline-size: 56rem; }
.explore-head .lede { font-size: var(--step-1); color: var(--ink-2); max-inline-size: 56ch; }
.explore-bar {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr));
  gap: var(--s-xs) var(--s-s); align-items: end;
  padding: var(--s-s); border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface);
}
.explore-bar label { display: grid; gap: var(--s-3xs); min-inline-size: 0; font-size: var(--step--1); font-weight: 600; }
.explore-bar input[type="search"], .explore-bar select {
  inline-size: 100%; min-inline-size: 0; min-block-size: var(--target-min);
  padding-inline: var(--s-xs); border: 1px solid var(--line-strong); border-radius: var(--radius);
  background: var(--paper); font-weight: 400; font-size: var(--step-0);
}
.subtype-pills { display: flex; flex-wrap: wrap; gap: var(--s-2xs); padding-block: var(--s-xs); }
.subtype-pills a {
  display: inline-flex; align-items: center; gap: 0.35rem; min-block-size: 2.35rem; padding-inline: var(--s-xs);
  border: 1px solid var(--line-strong); border-radius: 999px; background: var(--surface);
  font-size: var(--step--1); font-weight: 600; text-decoration: none; color: var(--ink);
}
.subtype-pills a[aria-current="page"] {
  background: var(--brand); border-color: var(--brand); color: var(--brand-ink);
}
.subtype-pills .pill-count { opacity: 0.8; font-variant-numeric: tabular-nums; font-weight: 500; }
@media (hover: hover) and (pointer: fine) {
  .subtype-pills a:not([aria-current="page"]):hover { border-color: var(--link); background: var(--paper); }
}
@media (max-width: 42rem) {
  .subtype-pills a { min-block-size: var(--target-min, 2.75rem); max-inline-size: 100%; overflow-wrap: anywhere; }
}
.dataset-grid {
  list-style: none; padding: 0; margin: var(--s-s) 0 0;
  display: grid; gap: var(--s-xs);
}
.ds-card {
  display: grid; gap: var(--s-2xs); padding: var(--s-s) var(--s-m);
  border: 1px solid var(--line); border-radius: var(--radius); background: var(--paper);
}
.ds-card__meta {
  display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-3xs) var(--s-s);
  font-size: var(--step--1); color: var(--ink-2); font-variant-numeric: tabular-nums;
}
.ds-card__title { font-size: var(--step-1); line-height: 1.3; max-inline-size: 64ch; }
.ds-badge {
  /* A badge is also a filter link, so it keeps a 24px target instead of a 22px one (#167). */
  display: inline-flex; align-items: center; min-block-size: 1.5rem; padding: 0.05rem 0.5rem;
  border: 1px solid var(--line-strong); border-radius: 999px; background: var(--surface);
  font-size: 0.84em; font-weight: 650; color: var(--ink);
}
.ds-badge--verified { border-color: var(--brand); background: color-mix(in oklch, var(--brand) 14%, var(--paper)); color: var(--ink); }
.ds-badge--caution { border-color: var(--caution); background: var(--caution-bg); color: var(--caution-ink); }
.ds-caution-note { padding-block: var(--s-xs); padding-inline: var(--s-s); border-inline-start: 4px solid var(--caution); background: var(--caution-bg); color: var(--ink); border-radius: var(--radius); font-size: var(--step--1); display: grid; gap: var(--s-3xs); max-inline-size: 62ch; margin-block: var(--s-s) 0; }
.ds-caution-note ul { margin: 0; padding-inline-start: 1.25rem; display: grid; gap: var(--s-3xs); }
.ds-caution-note a { font-weight: 600; }
.ds-headers {
  display: flex; flex-wrap: wrap; gap: 0.3rem; list-style: none; padding: 0; margin: 0;
  font-size: var(--step--1);
}
.ds-headers li {
  padding: 0.1rem 0.45rem; border: 1px solid var(--line); border-radius: 3px;
  background: var(--surface); color: var(--ink-2); max-inline-size: 100%; overflow-wrap: anywhere;
}
.ds-card__meta a { display: inline-flex; align-items: center; min-block-size: 1.5rem; color: inherit; text-underline-offset: 0.18em; }
.ds-card__meta a.ds-badge { text-decoration: none; }
.ds-headers li.ds-headers__more { border-style: dashed; background: var(--paper); }
.ds-crumbs ol {
  display: flex; flex-wrap: wrap; gap: var(--s-3xs) var(--s-2xs); list-style: none; padding: 0; margin: 0;
  font-size: var(--step--1);
}
.ds-crumbs li + li::before { content: "›"; margin-inline-end: var(--s-2xs); color: var(--ink-2); }
.data-table th a { color: inherit; text-underline-offset: 0.18em; }
.ds-more { display: grid; gap: var(--s-2xs); margin-block-start: var(--s-m); }
.ds-more h2 { font-size: var(--step-1); }
.pack-list { flex-basis: 100%; }
.pack-list summary { cursor: pointer; font-weight: 600; min-block-size: 2.25rem; display: flex; align-items: center; }
.pack-list ul { list-style: none; padding: 0; margin: var(--s-2xs) 0 0; display: grid; gap: var(--s-3xs); }
.pack-list li { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-2xs); }
.pack-list__label { flex: 1 1 14rem; }
button.visual-card__media { padding: 0.35rem; border: 0; border-block-end: 1px solid var(--line); cursor: zoom-in; inline-size: 100%; display: block; }
.visual-card__caption a { color: inherit; text-decoration: none; }
.visual-card__caption a:hover { text-decoration: underline; }
.visual-card__meta a { display: inline-flex; align-items: center; min-block-size: 1.5rem; color: inherit; text-underline-offset: 0.18em; }
.visual-card__meta a.ds-badge { text-decoration: none; }
.plate-lightbox {
  inline-size: min(96vw, 80rem); max-block-size: 94vh; padding: var(--s-2xs);
  border: 1px solid var(--line-strong); border-radius: var(--radius); background: var(--surface); color: var(--ink);
}
.plate-lightbox::backdrop { background: rgb(0 0 0 / 0.72); }
.plate-lightbox img { inline-size: 100%; max-block-size: calc(94svh - 6rem); object-fit: contain; block-size: auto; }
.plate-lightbox__bar { position: sticky; inset-block-end: 0; background: var(--surface); padding-block: var(--s-2xs); display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-2xs); margin: var(--s-2xs) 0 0; font-size: var(--step--1); }
.plate-lightbox__bar span { flex: 1 1 16rem; }
.plate-lightbox__bar button { min-block-size: 2.25rem; }
.visual-grid {
  list-style: none; padding: 0; margin: var(--s-s) 0 0;
  display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 19rem), 1fr));
  gap: var(--s-s);
}
.visual-card {
  display: grid; grid-template-rows: auto 1fr auto; gap: var(--s-2xs);
  border: 1px solid var(--line); border-radius: var(--radius); background: var(--paper);
  overflow: clip;
}
.visual-card__media {
  display: block; aspect-ratio: 5 / 4; background: var(--surface-2); padding: 0.35rem;
  border-block-end: 1px solid var(--line); overflow: clip;
}
.visual-card__media img {
  inline-size: 100%; block-size: 100%; object-fit: contain; object-position: center; display: block;
}
.visual-card__body { display: grid; gap: var(--s-3xs); padding: 0 var(--s-s); align-content: start; }
.visual-card__caption { font-size: var(--step-0); font-weight: 600; line-height: 1.35; }
.visual-card__meta { font-size: var(--step--1); color: var(--ink-2); font-variant-numeric: tabular-nums; }
.visual-card__actions { display: flex; flex-wrap: wrap; gap: var(--s-2xs); padding: 0 var(--s-s) var(--s-s); font-size: var(--step--1); }
.visual-card__actions a {
  display: inline-flex; align-items: center; min-block-size: 2.35rem; padding-inline: var(--s-xs);
  border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface);
  text-decoration: none; font-weight: 600;
}
@media (hover: hover) and (pointer: fine) {
  .visual-card__actions a:hover { border-color: var(--link); background: var(--paper); }
}
.pack-bar {
  display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-2xs) var(--s-s);
  padding: var(--s-xs) var(--s-s); border: 1px solid var(--line); border-radius: var(--radius);
  background: var(--surface); font-size: var(--step--1);
}
.pack-bar strong { color: var(--ink); }
.pack-bar a {
  display: inline-flex; align-items: center; gap: 0.35rem; min-block-size: 2.25rem; padding-inline: var(--s-xs);
  border: 1px solid var(--line-strong); border-radius: var(--radius); background: var(--paper);
  font-weight: 600; text-decoration: none;
}
.ds-actions {
  display: flex; flex-wrap: wrap; gap: var(--s-2xs); align-items: center; font-size: var(--step--1);
}
.ds-actions a {
  display: inline-flex; align-items: center; min-block-size: 2.25rem; padding-inline: var(--s-xs);
  border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface);
  text-decoration: none; font-weight: 600;
}
.ds-actions a.ds-primary {
  background: var(--brand); border-color: var(--brand); color: var(--brand-ink);
}
.data-scroll {
  overflow-x: auto; border: 1px solid var(--line); border-radius: var(--radius);
  background:
    linear-gradient(to right, var(--paper) 30%, transparent) left / 1.75rem 100% no-repeat local,
    linear-gradient(to left, var(--paper) 30%, transparent) right / 1.75rem 100% no-repeat local,
    radial-gradient(farthest-side at 0 50%, oklch(0 0 none / 0.18), transparent) left / 0.6rem 100% no-repeat scroll,
    radial-gradient(farthest-side at 100% 50%, oklch(0 0 none / 0.18), transparent) right / 0.6rem 100% no-repeat scroll,
    var(--paper);
  margin-block: var(--s-s);
}
.data-scroll--tall { max-block-size: 72vh; overflow-y: auto; }
@media (max-width: 42rem) { .data-scroll { max-block-size: none; } }
@media (max-width: 42rem) { .data-scroll--tall { max-block-size: none; overflow-y: visible; } .table-tall-hint { display: none; } }
.table-scroll-hint { display: none; margin: var(--s-xs) 0 calc(-1 * var(--s-2xs)); font-size: var(--step--1); color: var(--ink-2); font-weight: 550; }
.table-tall-hint { margin: var(--s-xs) 0 calc(-1 * var(--s-2xs)); font-size: var(--step--1); color: var(--ink-2); font-weight: 550; }
@media (max-width: 56rem) { .table-scroll-hint { display: block; } }
.ds-source-note { font-size: var(--step--1); color: var(--ink-2); max-inline-size: 62ch; }
.data-table {
  inline-size: 100%; border-collapse: separate; border-spacing: 0; font-size: var(--step--1);
  font-variant-numeric: tabular-nums;
}
.data-table--wide { inline-size: max-content; min-inline-size: 100%; }
.data-table thead th {
  position: sticky; inset-block-start: 0; z-index: 2;
  background: var(--surface-2); color: var(--ink); font-weight: 650; text-align: start;
  padding: 0.55rem 0.7rem; border-block-end: 2px solid var(--line-strong); border-inline-end: 1px solid var(--line);
  white-space: normal; max-inline-size: 18ch; word-break: normal; overflow-wrap: normal;
}
.data-table--wide thead th { min-inline-size: 6.25rem; }
.data-table tbody td, .data-table tbody th {
  padding: 0.48rem 0.7rem; border-block-end: 1px solid var(--line); border-inline-end: 1px solid var(--line);
  vertical-align: top; max-inline-size: 38ch; overflow-wrap: break-word; word-break: normal;
}
.data-table tbody tr:nth-child(even) td, .data-table tbody tr:nth-child(even) th {
  background: color-mix(in oklch, var(--surface) 55%, var(--paper));
}
.data-table .num { text-align: end; white-space: nowrap; }
.data-table .cell-code { white-space: nowrap; }
.kpi-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: var(--s-xs); margin-block: var(--s-s);
}
@media (min-width: 52rem) { .kpi-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@media (max-width: 20rem) { .kpi-grid { grid-template-columns: minmax(0, 1fr); } }
.export-menu { border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface); font-size: var(--step--1); }
.export-menu > summary { display: flex; align-items: center; min-block-size: var(--target-min, 2.75rem); padding-inline: var(--s-s); font-weight: 650; cursor: pointer; }
.export-menu > .pack-bar { border: 0; border-block-start: 1px solid var(--line); border-radius: 0 0 var(--radius) var(--radius); }
.filter-disclosure { border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface); }
.filter-disclosure > summary { display: flex; align-items: center; min-block-size: var(--target-min, 2.75rem); padding-inline: var(--s-s); font-weight: 650; cursor: pointer; }
.filter-disclosure > .explore-bar { border: 0; border-block-start: 1px solid var(--line); border-radius: 0 0 var(--radius) var(--radius); }
.kpi-card {
  display: grid; gap: 0.2rem; padding: var(--s-s); border: 1px solid var(--line);
  border-radius: var(--radius); background: var(--paper);
}
.kpi-card__value { font-size: var(--step-2); font-weight: 700; line-height: 1.1; font-variant-numeric: tabular-nums; color: var(--ink); }
.kpi-card__label { font-size: var(--step--1); color: var(--ink-2); }
.chart-grid {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 26rem), 1fr));
  gap: var(--s-m); margin-block: var(--s-m);
}
.chart-panel {
  display: grid; grid-template-columns: minmax(0, 1fr); min-inline-size: 0; gap: var(--s-xs); padding: var(--s-s) var(--s-m);
  border: 1px solid var(--line); border-radius: var(--radius); background: var(--paper);
}
.chart-panel h2 { font-size: var(--step-1); margin: 0; }
.chart-panel .chart-sub { font-size: var(--step--1); color: var(--ink-2); margin: 0; }
.obs-scroll { overflow-x: auto; overscroll-behavior-x: contain; }
.obs-svg { inline-size: 100%; min-inline-size: 32rem; block-size: auto; display: block; overflow: visible; }
.obs-svg text { fill: var(--ink); font-family: inherit; font-size: 11px; }
.obs-svg .axis-label { fill: var(--ink-2); font-size: 11px; }
.obs-svg .val-label { fill: var(--ink); font-size: 11px; font-weight: 600; }
.obs-svg .bar-bg { fill: var(--surface-2); }
.obs-svg .bar-total { fill: color-mix(in oklch, var(--brand) 38%, var(--surface-2)); }
.obs-svg .bar-redacted { fill: var(--brand); }
.obs-svg .bar-accent { fill: var(--caution, #c46d1f); }
.obs-svg .grid-line { stroke: var(--line); stroke-width: 1; }
.obs-legend { display: flex; flex-wrap: wrap; gap: var(--s-s); font-size: var(--step--1); color: var(--ink-2); }
.obs-legend span { display: inline-flex; align-items: center; gap: 0.35rem; }
.obs-swatch { display: inline-block; inline-size: 0.8rem; block-size: 0.8rem; border-radius: 2px; }
.obs-swatch--total { background: color-mix(in oklch, var(--brand) 38%, var(--surface-2)); }
.obs-swatch--redacted { background: var(--brand); }
.obs-controls {
  display: grid; gap: var(--s-xs); padding: var(--s-s);
  border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface);
  margin-block: var(--s-s);
}
.obs-control-row {
  display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem;
}
.obs-control-label {
  font-size: var(--step--1); font-weight: 650; color: var(--ink-2); min-inline-size: 6.5rem;
}
.obs-pill {
  display: inline-flex; align-items: center; gap: 0.3rem; min-block-size: 2.2rem; padding-inline: 0.7rem;
  border: 1px solid var(--line-strong); border-radius: 999px; background: var(--paper);
  font-size: var(--step--1); font-weight: 600; text-decoration: none; color: var(--ink); cursor: pointer;
  transition: background-color 180ms ease, border-color 180ms ease, color 180ms ease;
}
.obs-pill[aria-current="true"], .obs-pill[aria-pressed="true"] {
  background: var(--brand); border-color: var(--brand); color: var(--brand-ink);
}
.obs-pill--play {
  background: var(--surface-2); border-color: var(--brand); color: var(--ink);
}
.party-badge {
  display: inline-block; padding: 0.02rem 0.4rem; border-radius: 999px; font-size: 0.78em; font-weight: 650;
  border: 1px solid var(--line-strong); background: var(--surface); color: var(--ink); vertical-align: middle;
}
.party-badge--pc { border-color: oklch(0.55 0.14 250); color: oklch(0.38 0.14 250); }
.party-badge--lib { border-color: oklch(0.58 0.16 20); color: oklch(0.42 0.16 20); }
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) .party-badge--pc { color: oklch(0.8 0.1 245); }
  :root:not([data-theme="light"]) .party-badge--lib { color: oklch(0.8 0.11 20); }
}
:root[data-theme="dark"] .party-badge--pc { color: oklch(0.8 0.1 245); }
:root[data-theme="dark"] .party-badge--lib { color: oklch(0.8 0.11 20); }
.minister-list {
  list-style: none; padding: 0; margin: 0; display: grid; gap: 0.25rem; font-size: 0.92em;
}
.minister-list li { line-height: 1.3; }
.minister-period { color: var(--ink-2); font-size: 0.88em; }
.obs-svg rect { transition: opacity 220ms ease; }
.obs-control-row--primary .obs-control-label { color: var(--ink); }
.obs-pill-row { display: flex; flex-wrap: wrap; gap: 0.4rem; }
.obs-context {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--s-xs);
  padding: var(--s-s) var(--s-m); margin-block: var(--s-s);
  border: 1px solid var(--brand); border-inline-start-width: 0.35rem; border-radius: var(--radius);
  background: color-mix(in oklch, var(--brand) 10%, var(--paper));
}
.obs-context__text { margin: 0; font-size: var(--step-1); font-weight: 700; color: var(--ink); font-variant-numeric: tabular-nums; }
.obs-context__text:focus { outline: none; }
.obs-context__ctas { display: flex; flex-wrap: wrap; gap: 0.4rem; }
.obs-cta {
  display: inline-flex; align-items: center; min-block-size: 2.2rem; padding-inline: 0.8rem;
  border: 1px solid var(--line-strong); border-radius: var(--radius); background: var(--paper);
  font-size: var(--step--1); font-weight: 650; color: var(--ink); text-decoration: none;
}
.obs-cta--primary { background: var(--brand); border-color: var(--brand); color: var(--brand-ink); }
.kpi-card--link { text-decoration: none; color: inherit; border-color: var(--line-strong); transition: border-color 180ms ease; }
.kpi-card--link .kpi-card__label { color: var(--link); text-decoration: underline; text-underline-offset: 0.15em; }
.chart-panel__head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: var(--s-xs); }
.obs-play {
  min-block-size: 2rem; padding-inline: 0.6rem; border: 1px dashed var(--line-strong); border-radius: 999px;
  background: transparent; color: var(--ink-2); font: inherit; font-size: var(--step--1); cursor: pointer;
}
.obs-play[aria-pressed="true"] { border-style: solid; border-color: var(--brand); color: var(--ink); }
.obs-bar-link { cursor: pointer; }
.obs-bar-link:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
.obs-bar-link[aria-current="true"] .bar-total { fill: color-mix(in oklch, var(--brand) 60%, var(--surface-2)); }
.obs-bar-link[aria-current="true"] .axis-label, .obs-bar-link[aria-current="true"] .val-label { fill: var(--ink); font-weight: 800; }
.obs-bar-link[aria-current="true"] .bar-redacted { stroke: var(--ink); stroke-width: 1.5; }
.data-table tr:target { outline: 2px solid var(--brand); outline-offset: -2px; }
.minister-records { font-size: 0.85em; }
.obs-cta:focus-visible, .kpi-card--link:focus-visible, .obs-play:focus-visible { outline: 2px solid var(--link); outline-offset: 2px; }
@media (hover: hover) and (pointer: fine) {
  .obs-cta:not(.obs-cta--primary):hover, .kpi-card--link:hover { border-color: var(--link); }
  .obs-bar-link:hover rect:not(.bar-bg) { opacity: 0.82; }
}
@media (prefers-reduced-motion: reduce) {
  .obs-svg rect, .obs-pill, .kpi-card--link { transition: none; }
}
@media (hover: hover) and (pointer: fine) {
  .pack-bar a:hover, .ds-actions a:not(.ds-primary):hover, .obs-pill:not([aria-current="true"]):hover { border-color: var(--link); background: var(--paper); }
}
@media (forced-colors: active) {
  .theme-switch, .ds-card, .ds-badge, .visual-card, .subtype-pills a, .kpi-card, .chart-panel, .pack-bar { border: 1px solid CanvasText; forced-color-adjust: none; background: Canvas; color: CanvasText; }
}
@media print {
  .theme-switch, .explore-bar, .subtype-pills, .pack-bar { display: none !important; }
}
`;

async function readJsonCatalog<T>(env: ExploreEnv, key: string): Promise<{ total: number; items: T[]; raw?: Record<string, unknown> } | null> {
  const obj = await env.PUBLIC_OBJECTS.get(key);
  if (!obj) return null;
  try {
    const parsed = JSON.parse(await obj.text()) as { total?: number; items?: T[] } & Record<string, unknown>;
    if (!Array.isArray(parsed.items)) return null;
    return { total: parsed.total ?? parsed.items.length, items: parsed.items, raw: parsed };
  } catch {
    return null;
  }
}

function formatBytes(n: number | undefined): string {
  if (!n || n <= 0) return "";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(n / 1000))} KB`;
}

function parseCsv(csvText: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cur = "";
  let inQuotes = false;
  for (let i = 0; i < csvText.length; i++) {
    const ch = csvText[i]!;
    if (inQuotes) {
      if (ch === '"') {
        if (csvText[i + 1] === '"') { cur += '"'; i++; }
        else inQuotes = false;
      } else {
        cur += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ",") {
      row.push(cur); cur = "";
    } else if (ch === "\n") {
      row.push(cur);
      if (row.some((c) => c.trim() !== "")) rows.push(row);
      row = []; cur = "";
    } else if (ch !== "\r") {
      cur += ch;
    }
  }
  if (cur.length || row.length) {
    row.push(cur);
    if (row.some((c) => c.trim() !== "")) rows.push(row);
  }
  return rows;
}

const NUMERIC_CELL_RE = /^\s*[-+(]?(?:\$\s*)?\d[\d,]*(?:\.\d+)?%?\)?\s*$/;

async function sha256HexPrefix(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  const bytes = new Uint8Array(digest);
  return bytes[0]!.toString(16).padStart(2, "0");
}

async function loadDatasetFromShard(env: ExploreEnv, datasetId: string): Promise<(DatasetCatalogItem & { csv: string }) | null> {
  const sid = await sha256HexPrefix(datasetId);
  const obj = await env.PUBLIC_OBJECTS.get(`exports/dataset-shards/${sid}.json.gz`);
  if (!obj) return null;
  let parsed: Record<string, DatasetCatalogItem & { csv: string }>;
  try {
    if (obj.body && typeof DecompressionStream !== "undefined") {
      try {
        const decompressed = obj.body.pipeThrough(new DecompressionStream("gzip"));
        parsed = (await new Response(decompressed).json()) as Record<string, DatasetCatalogItem & { csv: string }>;
      } catch {
        const obj2 = await env.PUBLIC_OBJECTS.get(`exports/dataset-shards/${sid}.json.gz`);
        if (!obj2) return null;
        parsed = JSON.parse(await obj2.text()) as Record<string, DatasetCatalogItem & { csv: string }>;
      }
    } else {
      parsed = JSON.parse(await obj.text()) as Record<string, DatasetCatalogItem & { csv: string }>;
    }
  } catch {
    return null;
  }
  return parsed[datasetId] ?? null;
}

function pdfWithPage(baseUrl: string | undefined, page: number): string {
  if (!baseUrl) return "";
  try {
    const u = new URL(baseUrl);
    u.hash = `page=${page}`;
    return u.href;
  } catch {
    return "";
  }
}

function clampInt(raw: string | null, fallback: number, min: number, max: number): number {
  const n = Number.parseInt(raw ?? "", 10);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, n));
}

function tokenMatch(haystack: string, query: string): boolean {
  const tokens = query.toLowerCase().trim().split(/\s+/).filter(Boolean);
  if (!tokens.length) return true;
  const lower = haystack.toLowerCase();
  return tokens.every((t) => lower.includes(t));
}

function datasetFilterHref(key: string, value: string): string {
  return `/datasets?${esc(new URLSearchParams([[key, value]]).toString())}`;
}

type DatasetQualityKind = "reconciled" | "clean" | "check_pdf" | "page_description";

function isVlmDescriptionCaption(caption: string): boolean {
  const raw = caption.replace(/\s+/g, " ").trim();
  return BAD_CAPTION_RE.test(raw) || VLM_PROSE_RE.test(raw);
}

function isChartDescriptionCaption(caption: string): boolean {
  const raw = caption.replace(/\s+/g, " ").trim();
  return isVlmDescriptionCaption(raw) && /\b(?:pie|bar|line|donut|doughnut|scatter|area|stacked|3d)\s+(?:chart|graph)\b/i.test(raw);
}

function isRawCalloutCaption(caption: string): boolean {
  const raw = caption.replace(/\s+/g, " ").trim();
  if (!raw) return false;
  if (/^\$[\d,.\s]*$/.test(raw)) return true;
  const dollarMatches = raw.match(/\$\s*\d[\d,.]*/g) ?? [];
  const colonMatches = raw.match(/:\s*\$\s*\d/g) ?? [];
  return dollarMatches.length >= 2 && colonMatches.length >= 2;
}

/** Detects a second table spliced mid-way into one CSV (e.g. a repeated non-numeric header row like ["Cost Driver", "Percentage"]). */
function hasSplicedHeaderRow(headRow: string[], dataRows: string[][]): boolean {
  if (headRow.length < 2 || dataRows.length < 3) return false;
  const normHead = headRow.map((h) => h.replace(/\s+/g, " ").trim().toLowerCase());
  const numericCols = new Set<number>();
  for (let c = 0; c < headRow.length; c++) {
    let numCount = 0;
    for (const r of dataRows) {
      if (NUMERIC_CELL_RE.test((r[c] ?? "").trim())) numCount++;
    }
    if (numCount >= Math.max(2, Math.floor(dataRows.length * 0.4))) numericCols.add(c);
  }
  if (!numericCols.size) return false;
  for (let i = 1; i < dataRows.length - 1; i++) {
    const row = dataRows[i]!;
    let matchesHeader = false;
    let hasNumericInNumericCol = false;
    for (let c = 0; c < headRow.length; c++) {
      const cell = (row[c] ?? "").replace(/\s+/g, " ").trim();
      if (numericCols.has(c) && NUMERIC_CELL_RE.test(cell)) hasNumericInNumericCol = true;
      if (normHead[c] && normHead[c]!.length >= 3 && cell.toLowerCase() === normHead[c]) matchesHeader = true;
    }
    if (matchesHeader && !hasNumericInNumericCol) return true;
  }
  return false;
}

/** Placeholder column names (col_8, Column 2) mean printed headers were not mapped cleanly. */
function hasSyntheticHeaders(headers: string[]): boolean {
  return (headers ?? []).some((h) => /^(?:col_\d+|column\s*\d+)$/i.test((h ?? "").trim()));
}

function datasetQualityKind(
  it: { sum_ok: boolean | null; status: string; caption?: string; headers?: string[]; rows?: number; cols?: number },
  opts: { spliced?: boolean; rowMismatch?: boolean } | boolean = {},
): DatasetQualityKind {
  const spliced = typeof opts === "boolean" ? opts : Boolean(opts.spliced);
  const rowMismatch = typeof opts === "boolean" ? false : Boolean(opts.rowMismatch);
  const caption = (it.caption ?? "").trim();
  const vlmDesc = isVlmDescriptionCaption(caption);
  const substantiveHeaders = cardHeaders(it.headers ?? []);
  const rowCount = it.rows ?? 0;
  const colCount = it.cols ?? (it.headers?.length ?? 0);
  const looksLikeRealTable = rowCount >= 2 && colCount >= 2 && substantiveHeaders.length >= 2;
  if (spliced || isChartDescriptionCaption(caption)) {
    return looksLikeRealTable ? "check_pdf" : "page_description";
  }
  if (vlmDesc && !looksLikeRealTable) return "page_description";
  if (it.status !== "clean" || hasSyntheticHeaders(it.headers ?? []) || spliced || rowMismatch) return "check_pdf";
  return it.sum_ok === true ? "reconciled" : "clean";
}

function datasetQualityBadge(
  it: { sum_ok: boolean | null; status: string; caption?: string; headers?: string[]; rows?: number; cols?: number },
  opts: { spliced?: boolean; rowMismatch?: boolean } | boolean = {},
): string {
  const kind = datasetQualityKind(it, opts);
  if (kind === "reconciled") return `<a class="ds-badge ds-badge--verified" href="${datasetFilterHref("status", "reconciled")}">Totals checked</a>`;
  if (kind === "clean") return `<a class="ds-badge" href="${datasetFilterHref("status", "clean")}">Clean table</a>`;
  if (kind === "page_description") return `<a class="ds-badge" href="${datasetFilterHref("status", "clean")}" title="The page was read as an image or page description, not as a table">Page description, not a clean table</a>`;
  return `<a class="ds-badge ds-badge--caution" href="${datasetFilterHref("status", "unverified")}" title="Needs visual check — verify column headers, alignment, and rows against the original scan">Needs visual check</a>`;
}

/** A bare redaction or exemption code is a place information was withheld, never a column name. */
function isExemptionCodeLabel(label: string): boolean {
  const code = label.trim().replace(/^s(?:ection)?\.?\s*/i, "").replace(/\s+/g, "");
  return /^\d{1,2}\(\d\)(?:\([a-z]\))?$/i.test(code);
}

/** Column labels worth showing on a card: real words only, no position placeholders, no codes. */
function cardHeaders(headers: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of headers) {
    const h = raw.replace(/\s+/g, " ").trim();
    if (!h || /^col_\d+$/i.test(h) || isExemptionCodeLabel(h) || !isSubstantiveHeader(h)) continue;
    const key = h.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(h);
  }
  return out;
}

function isSubstantiveHeader(label: string): boolean {
  const h = label.trim();
  if (h.length < 3) return false;
  if (/^[\d\s.,$%()+-]+$/.test(h)) return false;
  if (/^(?:column\s*\d+|col_\d+|total|totals|notes?)$/i.test(h)) return false;
  return true;
}

function datasetFacetLinks(it: { department: string; request_number: string; year: string }): string {
  return (it.department ? `<a href="${datasetFilterHref("department", it.department)}">${esc(it.department)}</a>` : "") +
    (requestNumberLike(it.request_number) ? `<a href="${datasetFilterHref("request", it.request_number)}">Request ${esc(it.request_number)}</a>` : "") +
    (it.year ? `<a href="${datasetFilterHref("year", it.year)}">${esc(it.year)}</a>` : "");
}

export async function renderDatasetsPage(
  url: URL,
  env: ExploreEnv,
  method: string,
  shell: { css: string; header: string; footer: string },
  asJson = false,
): Promise<Response> {
  const catalog = await readJsonCatalog<DatasetCatalogItem>(env, "exports/datasets-catalog.json");
  const rawCatalog = catalog?.raw as Partial<DatasetCatalogPayload> | undefined;
  const q = (url.searchParams.get("q") ?? "").trim().slice(0, 120);
  const dept = (url.searchParams.get("department") ?? "").trim();
  const year = (url.searchParams.get("year") ?? "").trim();
  const status = (url.searchParams.get("status") ?? "").trim();
  const topic = (url.searchParams.get("topic") ?? "").trim().toLowerCase();
  const request = (url.searchParams.get("request") ?? "").trim();
  const asset = (url.searchParams.get("asset") ?? "").trim();
  const limit = clampInt(url.searchParams.get("limit"), 24, 1, 100);
  const offset = clampInt(url.searchParams.get("offset"), 0, 0, 50000);

  const allItems = catalog?.items ?? [];
  const deptCounts = new Map<string, number>();
  const yearCounts = new Map<string, number>();
  for (const it of allItems) {
    if (it.department) deptCounts.set(it.department, (deptCounts.get(it.department) ?? 0) + 1);
    if (it.year) yearCounts.set(it.year, (yearCounts.get(it.year) ?? 0) + 1);
  }

  const filtered = allItems.filter((it) => {
    if (dept && it.department !== dept) return false;
    if (year && it.year !== year) return false;
    if (request && it.request_number !== request) return false;
    if (asset && it.asset_id !== asset) return false;
    if (topic && !(it.topics ?? []).includes(topic)) return false;
    if (status === "reconciled" && datasetQualityKind(it) !== "reconciled") return false;
    if (status === "clean" && datasetQualityKind(it) !== "clean" && datasetQualityKind(it) !== "reconciled") return false;
    if (status === "unverified" && datasetQualityKind(it) !== "check_pdf") return false;
    if (q) {
      const hay = `${it.caption} ${it.headers.join(" ")} ${it.department} ${it.request_number}`;
      if (!tokenMatch(hay, q)) return false;
    }
    return true;
  });

  // On default browse (no explicit status filter), stably rank verified & clean tables ahead of
  // check-PDF and page descriptions while keeping every table published and accessible (#188).
  const QUALITY_RANK: Record<DatasetQualityKind, number> = { reconciled: 0, clean: 1, check_pdf: 2, page_description: 3 };
  const ordered = status
    ? filtered
    : [...filtered].sort((a, b) => QUALITY_RANK[datasetQualityKind(a)] - QUALITY_RANK[datasetQualityKind(b)]);

  const pageItems = ordered.slice(offset, offset + limit);
  const hasMore = offset + limit < ordered.length;

  if (asJson) {
    return new Response(
      method === "HEAD"
        ? null
        : JSON.stringify({
            available: catalog !== null,
            total_catalog: allItems.length,
            total_matching: filtered.length,
            limit,
            offset,
            has_more: hasMore,
            topics: rawCatalog?.topics ?? [],
            packs: rawCatalog?.packs ?? {},
            results: pageItems,
          }),
      { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "public, max-age=120" } },
    );
  }

  const pageLink = (nextOffset: number) => {
    const p = new URLSearchParams();
    if (q) p.set("q", q);
    if (dept) p.set("department", dept);
    if (year) p.set("year", year);
    if (status) p.set("status", status);
    if (topic) p.set("topic", topic);
    if (request) p.set("request", request);
    if (asset) p.set("asset", asset);
    p.set("offset", String(nextOffset));
    return `/datasets?${esc(p.toString())}`;
  };

  const topicLink = (nextTopic: string) => {
    const p = new URLSearchParams();
    if (q) p.set("q", q);
    if (dept) p.set("department", dept);
    if (year) p.set("year", year);
    if (status) p.set("status", status);
    if (request) p.set("request", request);
    if (asset) p.set("asset", asset);
    if (nextTopic) p.set("topic", nextTopic);
    const qs = p.toString();
    return qs ? `/datasets?${esc(qs)}` : "/datasets";
  };

  const topicsList = rawCatalog?.topics ?? [];
  const topicPills = topicsList.length
    ? `<nav class="subtype-pills" aria-label="Dataset topics">` +
      `<a href="${topicLink("")}"${topic === "" ? ' aria-current="page"' : ""}>All <span class="pill-count">${allItems.length.toLocaleString("en-CA")}</span></a>` +
      topicsList.map((t) => `<a href="${topicLink(t.slug)}"${topic === t.slug ? ' aria-current="page"' : ""}>${esc(t.label)} <span class="pill-count">${t.count.toLocaleString("en-CA")}</span></a>`).join("") +
      `</nav>`
    : "";

  const packs = rawCatalog?.packs ?? {};
  const allPack = packs["all-clean"];
  const topicPack = topic && DATASET_PACK_SLUGS.has(topic) ? packs[topic] : undefined;
  const topicPackRows = [...DATASET_PACK_SLUGS]
    .filter((slug) => slug !== "all-clean" && packs[slug])
    .map((slug) => {
      const pk = packs[slug];
      return `<li><span class="pack-list__label">${esc(pk.label)} <span class="pill-count">${pk.count.toLocaleString("en-CA")}${pk.bytes ? ` · ${formatBytes(pk.bytes)}` : ""}</span></span>` +
        `<a href="/datasets?topic=${esc(encodeURIComponent(slug))}&amp;status=clean">Browse topic</a>` +
        `<a href="/datasets/download/${esc(slug)}.zip" download>Download ZIP</a></li>`;
    })
    .join("");
  const topicPackDetails = topicPackRows
    ? `<details class="pack-list"><summary>Topic packs</summary><p class="chart-sub">A table can sit in more than one topic pack, so the pack sizes add up to more than the all-clean total.</p><ul>${topicPackRows}</ul></details>`
    : "";
  const packBar = allPack
    ? `<div class="pack-bar"><strong>Bulk CSV packs:</strong>` +
      `<a href="/datasets/download/all-clean.zip" download>All clean tables (${allPack.count.toLocaleString("en-CA")}${allPack.bytes ? ` · ${formatBytes(allPack.bytes)}` : ""})</a>` +
      (topicPack ? `<a href="/datasets/download/${esc(topic)}.zip" download>${esc(topicPack.label)} pack (${topicPack.count.toLocaleString("en-CA")}${topicPack.bytes ? ` · ${formatBytes(topicPack.bytes)}` : ""})</a>` : "") +
      topicPackDetails +
      `</div>`
    : "";

  const deptOpts = [...deptCounts.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([d, n]) => `<option value="${esc(d)}"${d === dept ? " selected" : ""}>${esc(d)} (${n})</option>`)
    .join("");
  const yearOpts = [...yearCounts.entries()]
    .sort((a, b) => b[0].localeCompare(a[0]))
    .map(([y, n]) => `<option value="${esc(y)}"${y === year ? " selected" : ""}>${esc(y)} (${n})</option>`)
    .join("");

  const cards = pageItems.map((it) => {
    const badge = datasetQualityBadge(it);
    const pdfHref = pdfWithPage(it.official_pdf_url, it.page_number);
    const cleanHeaders = cardHeaders(it.headers);
    const dsHref = `/datasets/${esc(encodeURIComponent(it.dataset_id))}`;
    const extraCols = cleanHeaders.length - 6;
    const moreCols = extraCols > 0
      ? `<li class="ds-headers__more"><a href="${dsHref}#table-view">+${extraCols} more ${extraCols === 1 ? "column" : "columns"}</a></li>`
      : "";
    const hdrs = cleanHeaders.length
      ? `<ul class="ds-headers" aria-label="Column headings">${cleanHeaders.slice(0, 6).map((h) => `<li>${esc(h)}</li>`).join("")}${moreCols}</ul>`
      : "";
    const heading = cleanDatasetHeading(it);
    const pageLabel = pdfHref ? `PDF p.${it.page_number}` : `p.${it.page_number}`;
    return `<li class="ds-card">
      <p class="ds-card__meta">${datasetFacetLinks(it)}<span>${pageLabel}</span><span>${it.rows} rows × ${it.cols} cols</span>${badge}</p>
      <h3 class="ds-card__title"><a href="${dsHref}">${esc(heading)}</a></h3>
      ${hdrs}
      <div class="ds-actions">
        <a class="ds-primary" href="${dsHref}">View table</a>
        <a href="${dsHref}.csv" download>Download CSV</a>
        <a href="${dsHref}.json" download>JSON</a>
        <a href="/records/${esc(encodeURIComponent(it.asset_id))}#page-${it.page_number}">Open record</a>
        ${pdfHref ? `<a class="ext" rel="nofollow" href="${esc(pdfHref)}">PDF p.${it.page_number}</a>` : ""}
      </div>
    </li>`;
  }).join("");

  const range = pageItems.length ? `${offset + 1}–${offset + pageItems.length} of ${filtered.length.toLocaleString("en-CA")}` : "0";
  const pager = [
    offset > 0 ? `<a class="button button--quiet" rel="prev" href="${pageLink(Math.max(0, offset - limit))}">Previous</a>` : "",
    hasMore ? `<a class="button button--quiet" rel="next" href="${pageLink(offset + limit)}">Next</a>` : pageItems.length ? '<span class="end-of-results">End of tables</span>' : "",
  ].filter(Boolean).join(" ");

  const bodyState = catalog === null
    ? `<div class="empty-state"><p><strong>Table directory is not loaded in this environment yet.</strong> Individual records still show their tables directly.</p><p><a class="button button--quiet" href="/records">Browse all records</a></p></div>`
    : cards
      ? `<ol class="dataset-grid">${cards}</ol>`
      : `<div class="empty-state"><p><strong>No tables match these filters.</strong> Try a broader keyword or clear a filter.</p><p><a class="button button--quiet" href="/datasets">Show all tables</a></p></div>`;

  const html = `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">
  <title>Data tables | ${esc(env.SITE_TITLE)}</title><style>${shell.css}</style></head><body>
  <a class="skip" href="#dataset-results">Skip to tables</a>${shell.header}
  <main id="main" class="wrap">
    <section class="explore-head" aria-labelledby="datasets-title">
      <h1 id="datasets-title">Data tables &amp; spreadsheets</h1>
      <p class="lede">View and download budgets, counts, schedules and financial tables pulled from Nova Scotia FOIPOP releases as clean CSV or JSON. Every table links straight to its source PDF page.</p>
      ${topicPills}
      ${packBar}
      <form class="explore-bar" role="search" method="get" action="/datasets">
        ${topic ? `<input type="hidden" name="topic" value="${esc(topic)}">` : ""}
        <label>Search captions &amp; columns<input type="search" name="q" maxlength="120" value="${esc(q)}" placeholder="e.g. budget, staffing"></label>
        <label>Department<select name="department"><option value="">All departments</option>${deptOpts}</select></label>
        <label>Year<select name="year"><option value="">All years</option>${yearOpts}</select></label>
        <label>Verification<select name="status">
          <option value=""${status === "" ? " selected" : ""}>All tables</option>
          <option value="reconciled"${status === "reconciled" ? " selected" : ""}>Totals checked</option>
          <option value="clean"${status === "clean" ? " selected" : ""}>Clean tables</option>
          <option value="unverified"${status === "unverified" ? " selected" : ""}>Needs visual check</option>
        </select></label>
        ${request ? `<input type="hidden" name="request" value="${esc(request)}">` : ""}
        ${asset ? `<input type="hidden" name="asset" value="${esc(asset)}">` : ""}
        <button type="submit">Filter tables</button>
      </form>
      <p class="not-official">This is a research copy, not the official government source. Verify figures against the linked PDF page before quoting.</p>
    </section>
    <section class="result-section" id="dataset-results" aria-labelledby="tables-heading">
      <header><h2 id="tables-heading">Extracted tables</h2><p>${catalog ? `Showing ${range} tables` : "Directory pending release upload"}</p></header>
      ${bodyState}
      <nav class="pager" aria-label="Table pages">${pager}</nav>
    </section>
  </main>${shell.footer}</body></html>`;

  return new Response(method === "HEAD" ? null : html, {
    headers: { "content-type": "text/html; charset=utf-8", "cache-control": "public, max-age=180" },
  });
}

export async function renderDatasetDetailPage(
  pathname: string,
  env: ExploreEnv,
  method: string,
  shell: { css: string; header: string; footer: string },
): Promise<Response> {
  const rest = pathname.slice("/datasets/".length);
  const m = /^([a-z0-9][a-z0-9-]{2,80})(?:\.(csv|json))?$/i.exec(rest);
  if (!m) {
    return new Response(JSON.stringify({ error: "not_found" }), {
      status: 404,
      headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
    });
  }
  const datasetId = m[1]!;
  const ext = (m[2] ?? "").toLowerCase();
  const entry = await loadDatasetFromShard(env, datasetId);
  if (!entry) {
    return new Response(JSON.stringify({ error: "dataset_not_found" }), {
      status: 404,
      headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
    });
  }

  if (ext === "csv") {
    return new Response(method === "HEAD" ? null : entry.csv, {
      headers: {
        "content-type": "text/csv; charset=utf-8",
        "content-disposition": `attachment; filename="${datasetId}.csv"`,
        "cache-control": "public, max-age=86400",
      },
    });
  }

  const grid = parseCsv(entry.csv);
  const headRow = grid[0] ?? [];
  const dataRows = grid.slice(1);
  const colCount = Math.max(headRow.length, ...dataRows.map((r) => r.length), 0);

  if (ext === "json") {
    const headers = Array.from({ length: colCount }, (_, i) => headRow[i]?.trim() || `col_${i + 1}`);
    const payload = {
      dataset_id: entry.dataset_id,
      asset_id: entry.asset_id,
      request_number: entry.request_number,
      department: entry.department,
      year: entry.year,
      page_number: entry.page_number,
      caption: entry.caption,
      status: entry.status,
      sum_ok: entry.sum_ok,
      official_pdf_url: entry.official_pdf_url,
      headers,
      rows: dataRows,
    };
    return new Response(method === "HEAD" ? null : JSON.stringify(payload, null, 2) + "\n", {
      headers: {
        "content-type": "application/json; charset=utf-8",
        "content-disposition": `attachment; filename="${datasetId}.json"`,
        "cache-control": "public, max-age=86400",
      },
    });
  }

  const pdfHref = pdfWithPage(entry.official_pdf_url, entry.page_number);
  const spliced = hasSplicedHeaderRow(headRow, dataRows);
  const parsedHeaders = colCount
    ? Array.from({ length: colCount }, (_, i) => headRow[i]?.trim() || `col_${i + 1}`)
    : (entry.headers ?? []);
  const syntheticHeaders = hasSyntheticHeaders(parsedHeaders);
  const rowMismatch = typeof entry.rows === "number" && entry.rows > 0 && entry.rows !== dataRows.length;
  const kind = datasetQualityKind({ ...entry, headers: parsedHeaders, rows: dataRows.length, cols: colCount }, { spliced, rowMismatch });
  const badge = datasetQualityBadge({ ...entry, headers: parsedHeaders, rows: dataRows.length, cols: colCount }, { spliced, rowMismatch });

  const cautionReasons: string[] = [];
  if (entry.status !== "clean") cautionReasons.push("Flagged for visual check: automatic extraction may have shifted headers, missing values, or alignment issues.");
  if (syntheticHeaders) cautionReasons.push("Some columns have placeholder names (such as col_8 or Column 2) because printed headers could not be mapped cleanly.");
  if (spliced) cautionReasons.push("More than one table from the page may have been merged into this grid.");
  if (rowMismatch) cautionReasons.push(`Catalog metadata lists ${entry.rows} rows while ${dataRows.length} rows are shown below.`);
  if (entry.sum_ok === true) cautionReasons.push("Automatic column sums matched, but layout and header checks did not pass.");
  if (!cautionReasons.length && (kind === "check_pdf" || kind === "page_description")) {
    cautionReasons.push("This page was read as an image or page description rather than a mapped table, so verify it against the original scan.");
  }
  const recordVerifyHref = `/records/${esc(encodeURIComponent(entry.asset_id))}#page-${entry.page_number}`;
  const cautionNote = (kind === "check_pdf" || kind === "page_description") && cautionReasons.length
    ? `<div class="ds-caution-note" role="note"><ul>${cautionReasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>` +
      `<p>Verify against the <a href="${recordVerifyHref}">original page scan</a>${pdfHref ? ` or <a class="ext" rel="nofollow" href="${esc(pdfHref)}">official PDF (p.${entry.page_number})</a>` : ""} before quoting.</p></div>`
    : "";

  const thCell = (c: number): string => {
    const label = headRow[c]?.trim() || `Column ${c + 1}`;
    return isSubstantiveHeader(label)
      ? `<th scope="col"><a href="${datasetFilterHref("q", label.slice(0, 120))}">${esc(label)}</a></th>`
      : `<th scope="col">${esc(label)}</th>`;
  };
  const thead = colCount
    ? `<thead><tr>${Array.from({ length: colCount }, (_, c) => thCell(c)).join("")}</tr></thead>`
    : "";
  const isWide = colCount >= 5;
  const tbody = dataRows.map((r) =>
    `<tr>${Array.from({ length: colCount }, (_, c) => {
      const val = (r[c] ?? "").trim();
      const cls = val && NUMERIC_CELL_RE.test(val)
        ? ' class="num"'
        : isWide && val && val.length <= 14 && !/\s/.test(val)
          ? ' class="cell-code"'
          : "";
      return `<td${cls}>${esc(val)}</td>`;
    }).join("")}</tr>`,
  ).join("");

  const dsHref = `/datasets/${esc(encodeURIComponent(entry.dataset_id))}`;
  const heading = cleanDatasetHeading({ ...entry, headers: parsedHeaders });
  const rawCaption = (entry.caption || "").replace(/\s+/g, " ").trim();
  const captionReplaced = rawCaption && heading !== rawCaption && heading !== `${rawCaption}…` && !/^\$[\d,.\s]*$/.test(rawCaption);
  const sourceNote = captionReplaced
    ? `<p class="ds-source-note">${esc(rawCaption.length >= 160 && !/[.!?…]\s*$/.test(rawCaption) ? `${rawCaption.replace(/\s+\S*$/, "")}…` : rawCaption)}</p>`
    : "";
  const crumbHref = (pairs: Array<[string, string]>) => `/datasets?${esc(new URLSearchParams(pairs).toString())}`;
  const deptPair: Array<[string, string]> = entry.department ? [["department", entry.department]] : [];
  const crumbs = [
    `<li><a href="/datasets">All tables</a></li>`,
    entry.department ? `<li><a href="${crumbHref(deptPair)}">${esc(entry.department)}</a></li>` : "",
    entry.year ? `<li><a href="${crumbHref([...deptPair, ["year", entry.year]])}">${esc(entry.year)}</a></li>` : "",
    entry.request_number ? (requestNumberLike(entry.request_number)
      ? `<li><a href="${crumbHref([["request", entry.request_number]])}" aria-current="page">Request ${esc(entry.request_number)}</a></li>`
      : `<li><a href="${crumbHref([["request", entry.request_number]])}" aria-current="page">${esc(entry.request_number)}</a></li>`) : "",
  ].join("");
  const recordsOrgHref = entry.department
    ? `/records?${esc(new URLSearchParams([["organization", entry.department], ...(entry.year ? [["year", entry.year]] as Array<[string, string]> : [])]).toString())}`
    : "";
  const shardTopics = entry.topics ?? [];
  const moreTables = [
    `<a href="${datasetFilterHref("asset", entry.asset_id)}">Other tables in this record</a>`,
    entry.department ? `<a href="${datasetFilterHref("department", entry.department)}">${esc(entry.department)} tables</a>` : "",
    entry.year ? `<a href="${datasetFilterHref("year", entry.year)}">Tables from ${esc(entry.year)}</a>` : "",
    ...shardTopics.map((t) => `<a href="${datasetFilterHref("topic", t)}">Topic: ${esc(t)}</a>`),
    recordsOrgHref ? `<a href="${recordsOrgHref}">${esc(entry.department)} records${entry.year ? ` from ${esc(entry.year)}` : ""}</a>` : "",
  ].filter(Boolean).join("");
  const html = `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">
  <title>${esc(heading)} | Data tables | ${esc(env.SITE_TITLE)}</title><style>${shell.css}</style></head><body>
  <a class="skip" href="#table-view">Skip to table</a>${shell.header}
  <main id="main" class="wrap">
    <section class="explore-head" aria-labelledby="ds-title">
      <nav class="ds-crumbs" aria-label="Breadcrumb"><ol>${crumbs}</ol></nav>
      <p class="ds-card__meta">${datasetFacetLinks(entry)}<span>${pdfHref ? "PDF " : ""}p.${entry.page_number}</span><span>${rowMismatch ? `${dataRows.length} rendered rows (catalog lists ${entry.rows})` : `${dataRows.length} data rows`} × ${colCount} cols</span>${badge}</p>
      <h1 id="ds-title">${esc(heading)}</h1>
      ${sourceNote}
      <div class="ds-actions">
        <a class="ds-primary" href="${dsHref}.csv" download>Download CSV</a>
        <a href="${dsHref}.json" download>Download JSON</a>
        <a href="/records/${esc(encodeURIComponent(entry.asset_id))}#page-${entry.page_number}">Open full record (p.${entry.page_number})</a>
        ${pdfHref ? `<a class="ext" rel="nofollow" href="${esc(pdfHref)}">Verify on original PDF p.${entry.page_number}</a>` : ""}
      </div>
      <p class="not-official">Extracted automatically from the released PDF. Verify figures against the original PDF page before quoting.</p>
    </section>
    <section id="table-view" aria-label="Extracted table data">
      ${cautionNote}
      ${isWide ? `<p class="table-scroll-hint">Scroll sideways to view all ${colCount} columns →</p>` : ""}
      ${dataRows.length > 60 ? `<p class="table-tall-hint">Showing ${dataRows.length} rows — scroll inside the table to view all rows.</p>` : ""}
      <div class="data-scroll${dataRows.length > 60 ? " data-scroll--tall" : ""}" tabindex="0" role="region" aria-label="Scrollable data table">
        <table class="data-table${isWide ? " data-table--wide" : ""}">${thead}<tbody>${tbody}</tbody></table>
      </div>
    </section>
    <nav class="ds-more" aria-labelledby="ds-more-title">
      <h2 id="ds-more-title">More tables</h2>
      <div class="ds-actions">${moreTables}</div>
    </nav>
  </main>${shell.footer}</body></html>`;

  return new Response(method === "HEAD" ? null : html, {
    headers: { "content-type": "text/html; charset=utf-8", "cache-control": "public, max-age=3600" },
  });
}

export async function serveDatasetPack(pathname: string, env: ExploreEnv, method: string): Promise<Response> {
  const m = /^\/datasets\/download\/([a-z-]+)\.zip$/.exec(pathname);
  if (!m || !DATASET_PACK_SLUGS.has(m[1]!)) {
    return new Response(JSON.stringify({ error: "not_found" }), {
      status: 404,
      headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
    });
  }
  const slug = m[1]!;
  // masked-v1 packs carry C***@n***.ca addresses (#131); the older unmasked keys are never served.
  const obj = await env.PUBLIC_OBJECTS.get(`${DATASET_PACK_PREFIX}ns-foipop-tables-${slug}.zip`);
  if (!obj) {
    return new Response(JSON.stringify({ error: "pack_not_found" }), {
      status: 404,
      headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
    });
  }
  const headers = new Headers({
    "content-type": "application/zip",
    "content-disposition": `attachment; filename="ns-foipop-tables-${slug}.zip"`,
    "cache-control": "public, max-age=86400",
  });
  if (obj.etag) headers.set("etag", obj.etag);
  if (obj.size !== undefined) headers.set("content-length", String(obj.size));
  return new Response(method === "HEAD" ? null : obj.body, { headers });
}

type ObsPeriod = {
  key: string;
  kind: "all" | "year" | "term";
  label: string;
  year?: string;
  from?: string;
  to?: string;
};

const MONTHS: Record<string, number> = {
  jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6, jul: 7, aug: 8, sep: 9, oct: 10, nov: 11, dec: 12,
};

function lastDayOfMonth(year: number, month: number): string {
  const day = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

// Parses a term span such as "Aug 2021–Dec 2024", "Feb–Aug 2021", "2018–Feb 2021" or
// "Dec 2024–present" into month-granular ISO bounds (open-ended when "present").
export function parseTermSpan(span: string): { from?: string; to?: string } {
  const parts = String(span || "").split(/\s*[–—-]\s*/);
  if (parts.length !== 2) return {};
  const parseSide = (raw: string): { month?: number; year?: number; present?: boolean } => {
    const s = raw.trim().toLowerCase();
    if (s === "present" || s === "now") return { present: true };
    const m = s.match(/^(?:([a-z]{3})[a-z]*\.?\s*)?(\d{4})?$/);
    if (!m) return {};
    return { month: m[1] ? MONTHS[m[1]] : undefined, year: m[2] ? Number(m[2]) : undefined };
  };
  const left = parseSide(parts[0]);
  const right = parseSide(parts[1]);
  const startYear = left.year ?? right.year;
  const out: { from?: string; to?: string } = {};
  if (startYear) out.from = `${startYear}-${String(left.month ?? 1).padStart(2, "0")}-01`;
  if (!right.present && right.year) out.to = lastDayOfMonth(right.year, right.month ?? 12);
  return out;
}

function resolveObsPeriod(obs: TransparencyObservatory, key: string): ObsPeriod {
  if (key.startsWith("year:")) {
    const year = key.slice(5);
    return { key, kind: "year", label: year, year };
  }
  if (key.startsWith("term:")) {
    const slug = key.slice(5);
    const term = (obs.by_term || []).find((t) => t.slug === slug);
    if (term) return { key, kind: "term", label: `${term.label} (${term.span})`, ...parseTermSpan(term.span) };
  }
  return { key: "all", kind: "all", label: "All years" };
}

function periodParams(p: ObsPeriod): Array<[string, string]> {
  if (p.kind === "year" && p.year) return [["year", p.year]];
  if (p.kind === "term") {
    const out: Array<[string, string]> = [];
    if (p.from) out.push(["from", p.from]);
    if (p.to) out.push(["to", p.to]);
    return out;
  }
  return [];
}

function recordsHref(p: ObsPeriod, extra: Array<[string, string]> = []): string {
  const qs = new URLSearchParams([...extra, ...periodParams(p)]).toString();
  return qs ? `/records?${qs}` : "/records";
}

function orgPeriodHref(rawOrg: string | undefined, fallbackName: string, p: ObsPeriod, redacted = false): string {
  const extra: Array<[string, string]> = rawOrg && rawOrg.trim()
    ? [["organization", rawOrg.trim()]]
    : [["q", fallbackName]];
  if (redacted) extra.push(["redaction_presence", "present"]);
  return recordsHref(p, extra);
}

function exemptionAnchor(code: string): string {
  return `ex-${String(code).replace(/[^A-Za-z0-9]+/g, "-").replace(/^-+|-+$/g, "")}`;
}

function sliceHref(sliceKey: string): string {
  return sliceKey === "all" ? "/transparency" : `/transparency?slice=${encodeURIComponent(sliceKey)}`;
}

function sliceCsvPrefix(sliceKey: string): string {
  return sliceKey === "all" ? "/transparency/" : `/transparency/${sliceKey.replace(":", "-")}/`;
}

type BarItem = { label: string; value: number; display: string; max?: number; href?: string; title?: string; current?: boolean };

function renderYearlyChartSvg(years: TransparencyObservatory["by_year"], activeKey = "all"): string {
  if (!years.length) return "";
  const w = 560;
  const rowH = 26;
  const padL = 44;
  const padR = 115;
  const barMax = w - padL - padR;
  const maxVal = Math.max(1, ...years.map((y) => y.releases));
  const h = years.length * rowH + 10;
  const rows = years.map((y, idx) => {
    const yy = idx * rowH + 4;
    const totalW = Math.max(2, Math.round((y.releases / maxVal) * barMax));
    const redW = Math.max(y.redacted_releases > 0 ? 2 : 0, Math.round((y.redacted_releases / maxVal) * barMax));
    const key = `year:${y.year}`;
    const current = key === activeKey ? ` aria-current="true"` : "";
    return `<a class="obs-bar-link" href="${sliceHref(key)}" data-obs-slice="${esc(key)}"${current}><title>${esc(y.year)}: ${y.releases.toLocaleString("en-CA")} releases, ${y.redacted_release_pct}% redacted — view ${esc(y.year)}</title>
      <text class="axis-label" x="0" y="${yy + 15}">${esc(y.year)}</text>
      <rect class="bar-total" data-bar="t${idx}" x="${padL}" y="${yy + 2}" width="${totalW}" height="16" rx="3"/>
      <rect class="bar-redacted" data-bar="r${idx}" x="${padL}" y="${yy + 2}" width="${redW}" height="16" rx="3"/>
      <rect class="bar-hit" x="0" y="${yy}" width="${w}" height="26" fill="transparent"/>
      <text class="val-label" x="${padL + totalW + 6}" y="${yy + 15}">${y.releases.toLocaleString("en-CA")} (${y.redacted_release_pct}%)</text>
    </a>`;
  }).join("");
  return `<div class="obs-scroll"><svg class="obs-svg" viewBox="0 0 ${w} ${h}" role="group" aria-label="FOIPOP releases and redacted share by year; select a year to inspect it">${rows}</svg></div>
    <div class="obs-legend"><span><i class="obs-swatch obs-swatch--total" aria-hidden="true"></i>Total releases</span><span><i class="obs-swatch obs-swatch--redacted" aria-hidden="true"></i>Releases with redactions</span></div>`;
}

function renderHorizontalBarSvg(items: BarItem[], ariaLabel: string, barClass = "bar-redacted"): string {
  if (!items.length) return "";
  const w = 580;
  const rowH = 26;
  const padL = 200;
  const padR = 155;
  const barMax = w - padL - padR;
  const maxVal = Math.max(1, ...items.map((it) => it.max ?? it.value));
  const h = items.length * rowH + 6;
  const rows = items.map((it, idx) => {
    const yy = idx * rowH + 2;
    const bw = Math.max(it.value > 0 ? 2 : 0, Math.round((it.value / maxVal) * barMax));
    const shortLabel = it.label.length > 31 ? `${it.label.slice(0, 29).trimEnd()}…` : it.label;
    const inner = `<text class="axis-label" x="${padL - 8}" y="${yy + 16}" text-anchor="end">${esc(shortLabel)}</text>
      <rect class="bar-bg" x="${padL}" y="${yy + 3}" width="${barMax}" height="16" rx="3"/>
      <rect class="${barClass}" data-bar="b${idx}" x="${padL}" y="${yy + 3}" width="${bw}" height="16" rx="3"/>
      <rect class="bar-hit" x="0" y="${yy}" width="${w}" height="26" fill="transparent"/>
      <text class="val-label" x="${padL + bw + 6}" y="${yy + 16}">${esc(it.display)}</text>`;
    const title = `<title>${esc(it.title || `${it.label}: ${it.display}`)}</title>`;
    if (!it.href) return `<g>${title}${inner}</g>`;
    const sliceAttr = it.href.startsWith("/transparency?slice=")
      ? ` data-obs-slice="${esc(decodeURIComponent(it.href.slice("/transparency?slice=".length)))}"`
      : "";
    return `<a class="obs-bar-link" href="${esc(it.href)}"${sliceAttr}${it.current ? ` aria-current="true"` : ""}>${title}${inner}</a>`;
  }).join("");
  return `<div class="obs-scroll"><svg class="obs-svg" viewBox="0 0 ${w} ${h}" role="group" aria-label="${esc(ariaLabel)}">${rows}</svg></div>`;
}

const BAD_CAPTION_RE = /^(?:\[?\s*(?:image|logo|chart|figure|graph|photo|diagram|map|seal|signature|icon|graphic|illustration|redacted|stamp)\s*[:\]-]|!\[)/i;
const VLM_PROSE_RE = /^(?:(?:a|an|the|this)\s+(?:\S+\s+){0,4}(?:pie\s+chart|bar\s+chart|line\s+chart|chart|graph|diagram|infographic|timeline|image|photo|photograph|map|screenshot|slide|graphic|figure|illustration)\s+(?:illustrating|showing|depicting|displaying|presenting|comparing|summarizing|with|divided|consisting)\b|(?:(?:3d|stacked|grouped|horizontal|vertical)\s+)?(?:pie|bar|line|area|scatter)\s+(?:chart|graph)\s+(?:illustrating|showing|depicting|displaying|of)\b)/i;

function cleanDatasetHeading(it: { caption: string; request_number: string; page_number: number; headers?: string[] }): string {
  const raw = (it.caption || "").replace(/\s+/g, " ").trim();
  // The exported catalogue cuts a caption at 160 characters, so a caption that long and not
  // ending a sentence was cut mid-word: show the ellipsis instead of a half word (#167).
  const capped = raw.length >= 160 && !/[.!?…]\s*$/.test(raw) ? `${raw}…` : raw;
  const lowerRef = (it.request_number || "").trim().toLowerCase();
  const strippedRef = raw.replace(/^(?:request|foipop|file|case)\s*(?:#|no\.?|number)?\s*/i, "").trim();
  const badCaption = /^(?:suppress\s+(?:items|zeros?|nulls?|empty|rows|columns)\b|filters?\s*[:\-]|report\s+filters?\b|prompt\s+values?\b|applied\s+filters?\b)/i.test(raw) ||
    /\b(?:total\s+is\s+null\s+or\s+zero|\(rows\s+and\s+columns\))\b/i.test(raw) ||
    requestNumberLike(raw) ||
    (lowerRef !== "" && raw.toLowerCase() === lowerRef) ||
    requestNumberLike(strippedRef) ||
    (raw.length <= 16 && /:$/.test(raw));
  if (capped && !badCaption && !isVlmDescriptionCaption(capped) && !isRawCalloutCaption(capped) && capped.length >= 6) {
    return capped;
  }
  const cols = cardHeaders(it.headers ?? []).slice(0, 3);
  // A catalogue row may hold a document title where a request number belongs; it is still
  // worth naming, but never as "request …" (#167).
  const ref = (it.request_number || "").trim();
  const named = ref ? (requestNumberLike(ref) ? `request ${ref}` : ref) : "";
  if (cols.length) return `${cols.join(" · ")}${named ? ` — ${named}` : ""} (p.${it.page_number})`;
  return `${named ? `Data table from ${named}` : "Data table"} (PDF p.${it.page_number})`;
}

function partyBadgeHtml(party: string): string {
  const cls = party === "PC" ? "party-badge party-badge--pc" : party === "Liberal" ? "party-badge party-badge--lib" : "party-badge";
  return `<span class="${cls}">${esc(party)}</span>`;
}

function renderMinistersCell(ministers: MinisterPeriod[] | undefined, rawOrg: string | undefined, orgName: string, obs: TransparencyObservatory): string {
  if (!ministers || !ministers.length) return `<span class="minister-period">—</span>`;
  const slices = obs.slices || {};
  const items = ministers.map((m) => {
    const startYear = (String(m.period).match(/^(\d{4})/) || [])[1];
    const yearKey = startYear ? `year:${startYear}` : "";
    const periodHtml = yearKey && slices[yearKey]
      ? `<a href="${sliceHref(yearKey)}" data-obs-slice="${esc(yearKey)}" title="Inspect ${esc(startYear)} in the observatory">${esc(m.period)}</a>`
      : esc(m.period);
    const recLink = yearKey && slices[yearKey]
      ? ` <a class="minister-records" href="${esc(orgPeriodHref(rawOrg, orgName, { key: yearKey, kind: "year", label: startYear, year: startYear }))}" title="${esc(orgName)} releases in ${esc(startYear)} (tenure start year)">records</a>`
      : "";
    return `<li><strong>${esc(m.name)}</strong> ${partyBadgeHtml(m.party)} <span class="minister-period">${periodHtml} · ${m.releases.toLocaleString("en-CA")} releases, ${m.redacted_release_pct}% redacted</span>${recLink}</li>`;
  });
  return `<ul class="minister-list">${items.join("")}</ul>`;
}

function exemptionCodeLink(code: string): string {
  if (!code) return "—";
  return `<a href="#${exemptionAnchor(code)}"><code>s.${esc(code)}</code></a>`;
}

export async function renderTransparencyPage(
  url: URL,
  env: ExploreEnv,
  method: string,
  shell: { css: string; header: string; footer: string },
  asJson = false,
): Promise<Response> {
  const obj = await env.PUBLIC_OBJECTS.get("exports/transparency-observatory.json");
  let obs: TransparencyObservatory | null = null;
  if (obj) {
    try {
      obs = JSON.parse(await obj.text()) as TransparencyObservatory;
    } catch {
      obs = null;
    }
  }
  if (asJson) {
    return new Response(method === "HEAD" ? null : JSON.stringify(obs ?? { available: false }), {
      status: obs ? 200 : 503,
      headers: { "content-type": "application/json; charset=utf-8", "cache-control": "public, max-age=300" },
    });
  }
  if (!obs) {
    const html = `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark"><title>Transparency Observatory | ${esc(env.SITE_TITLE)}</title><style>${shell.css}</style></head><body>${shell.header}<main id="main" class="wrap"><section class="explore-head"><h1>Nova Scotia FOIPOP Transparency Observatory</h1><p class="lede">Observatory metrics are pending upload in this environment.</p></section></main>${shell.footer}</body></html>`;
    return new Response(method === "HEAD" ? null : html, {
      headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" },
    });
  }

  const slices = obs.slices || {};
  const reqSlice = (url.searchParams.get("slice") || "all").trim();
  const activeSliceKey = Object.hasOwn(slices, reqSlice) ? reqSlice : "all";
  const period = resolveObsPeriod(obs, activeSliceKey);
  const viewParam = (url.searchParams.get("view") || "portfolios").toLowerCase();
  const activeView = viewParam === "ministers" || viewParam === "departments" ? viewParam : "portfolios";
  const sortParam = (url.searchParams.get("sort") || "releases").toLowerCase();
  const sortMode = sortParam === "rate" || sortParam === "boxes" ? sortParam : "releases";

  const fallbackSlice: TransparencySlice = {
    summary: {
      releases: obs.summary.total_releases,
      pages: obs.summary.total_pages,
      redacted_releases: obs.summary.redacted_releases,
      redacted_release_pct: obs.summary.redacted_release_pct,
      redacted_pages: obs.summary.redacted_pages,
      redacted_page_pct: obs.summary.redacted_page_pct,
      boxes: obs.summary.total_redaction_boxes,
    },
    portfolios: [],
    departments: obs.by_department,
    ministers: [],
    exemptions: obs.by_exemption,
  };
  const sl = slices[activeSliceKey] || fallbackSlice;
  const effectiveView = activeView === "portfolios" && sl.portfolios.length === 0 ? "departments" : activeView;
  const ministersCount = sl.ministers.length || obs.summary.ministers_tracked || 0;

  const ctrlHref = (nextSlice: string, nextView: string, nextSort: string): string => {
    const p = new URLSearchParams();
    if (nextSlice !== "all") p.set("slice", nextSlice);
    if (nextView !== "portfolios") p.set("view", nextView);
    if (nextSort !== "releases") p.set("sort", nextSort);
    const qs = p.toString();
    return qs ? `/transparency?${qs}` : "/transparency";
  };
  const pill = (key: string, label: string, extraAttr = ""): string =>
    `<a class="obs-pill" data-obs-slice="${esc(key)}" href="${esc(ctrlHref(key, effectiveView, sortMode))}"${activeSliceKey === key ? ` aria-current="true"` : ""}${extraAttr}>${esc(label)}</a>`;

  const years = obs.by_year.map((y) => y.year);
  const yearSpan = years.length ? `${years[0]}–${years[years.length - 1]}` : "";
  const yearPills = [pill("all", yearSpan ? `All (${yearSpan})` : "All years")]
    .concat(obs.by_year.filter((y) => slices[`year:${y.year}`]).map((y) => pill(`year:${y.year}`, y.year, ` title="${y.releases.toLocaleString("en-CA")} releases"`)))
    .join("");
  // The year pills can only sum the releases that carry a release year (#167): say out loud how
  // many do not, so the pills never look like they should add up to the catalogue total.
  const yearSliceReleases = obs.by_year.reduce((n, y) => n + (slices[`year:${y.year}`]?.summary.releases ?? 0), 0);
  const undatedReleases = yearSliceReleases > 0 ? Math.max(0, obs.summary.total_releases - yearSliceReleases) : 0;
  const undatedNote = undatedReleases > 0
    ? `<p class="chart-sub" id="obs-undated">${undatedReleases.toLocaleString("en-CA")} of ${obs.summary.total_releases.toLocaleString("en-CA")} releases ${undatedReleases === 1 ? "has" : "have"} no recorded release year, so the year pills add up to ${yearSliceReleases.toLocaleString("en-CA")}. ${undatedReleases === 1 ? "It is" : "They are"} still published and searchable in <a href="/records">the full catalogue</a>.</p>`
    : "";
  const termPills = (obs.by_term || [])
    .filter((t) => slices[`term:${t.slug}`])
    .map((t) => pill(`term:${t.slug}`, t.label, ` title="${esc(t.full_label)} · ${esc(t.span)}"`))
    .join("");
  const viewPills = [
    ["portfolios", "By portfolio (grouped)"],
    ["ministers", `By minister (${ministersCount})`],
    ["departments", "Exact dept. names"],
  ].map(([v, label]) => `<a class="obs-pill" data-obs-view="${v}" href="${esc(ctrlHref(activeSliceKey, v, sortMode))}"${effectiveView === v ? ` aria-current="true"` : ""}>${esc(label)}</a>`).join("");
  const sortPills = [
    ["releases", "Most releases"],
    ["rate", "Highest redaction %"],
    ["boxes", "Most redaction boxes"],
  ].map(([s, label]) => `<a class="obs-pill" data-obs-sort="${s}" href="${esc(ctrlHref(activeSliceKey, effectiveView, s))}"${sortMode === s ? ` aria-current="true"` : ""}>${esc(label)}</a>`).join("");

  // Active-period context bar, mirrored in <title>.
  const viewingLabel = period.kind === "all" ? `All years${yearSpan ? ` (${yearSpan})` : ""}` : period.label;
  const viewingText = `Viewing ${viewingLabel} · ${sl.summary.releases.toLocaleString("en-CA")} releases · ${sl.summary.redacted_release_pct}% redacted`;
  const tablesHref = period.kind === "year" && period.year ? `/datasets?year=${encodeURIComponent(period.year)}` : "/datasets";
  const contextCtas = [
    `<a class="obs-cta obs-cta--primary" href="${esc(recordsHref(period))}">Browse ${sl.summary.releases.toLocaleString("en-CA")} releases</a>`,
    // The catalogue's redaction filter counts redaction *flags*, which also include an exemption
    // notice or an unshown passage, so it lists more records than this page's redacted-page
    // count. Link it by what it is, and keep the number where its definition is exact (#167).
    `<a class="obs-cta" href="${esc(recordsHref(period, [["redaction_presence", "present"]]))}" title="Records the catalogue flags for redactions: a located redaction box, a redaction typed inside a table, chart or diagram, or a printed redaction placeholder">Redaction flags in the catalogue</a>`,
    period.kind !== "term" ? `<a class="obs-cta" href="${esc(tablesHref)}">Tables</a>` : "",
    period.kind !== "all" ? `<a class="obs-cta" href="/transparency" data-obs-slice="all">All years</a>` : "",
  ].join("");
  const contextBar = `<section class="obs-context" id="obs-context" aria-live="polite" aria-label="Active period"><p class="obs-context__text" id="obs-context-text">${esc(viewingText)}</p><div class="obs-context__ctas">${contextCtas}</div></section>`;

  const topEx = sl.exemptions.find((x) => x.releases > 0);
  const kpiLink = (id: string, value: string, label: string, href: string) =>
    `<a class="kpi-card kpi-card--link" id="${id}" href="${esc(href)}"><span class="kpi-card__value">${esc(value)}</span><span class="kpi-card__label">${esc(label)}</span></a>`;
  const kpiStatic = (id: string, value: string, label: string) =>
    `<div class="kpi-card" id="${id}"><span class="kpi-card__value">${esc(value)}</span><span class="kpi-card__label">${esc(label)}</span></div>`;
  const kpis = [
    kpiLink("kpi-releases", sl.summary.releases.toLocaleString("en-CA"), "Releases in view", recordsHref(period)),
    kpiStatic("kpi-pages", sl.summary.pages.toLocaleString("en-CA"), "Pages indexed"),
    kpiLink("kpi-red-pct", `${sl.summary.redacted_release_pct}%`, `Releases with a redacted page (${sl.summary.redacted_releases.toLocaleString("en-CA")})`, recordsHref(period, [["redaction_presence", "present"]])),
    kpiStatic("kpi-boxes", sl.summary.boxes.toLocaleString("en-CA"), "Measured redaction boxes"),
    kpiStatic("kpi-ministers", String(ministersCount), "Cabinet ministers tracked"),
    topEx
      ? kpiLink("kpi-top-ex", `s.${topEx.code}`, `Top exemption (${topEx.releases.toLocaleString("en-CA")} releases)`, "#exemptions")
      : kpiStatic("kpi-top-ex", "—", "Top exemption"),
  ].join("");

  const termChartItems: BarItem[] = (obs.by_term || []).map((t) => ({
    label: t.label,
    value: t.redacted_release_pct,
    max: 100,
    display: `${t.redacted_release_pct}% (${t.releases.toLocaleString("en-CA")})`,
    href: slices[`term:${t.slug}`] ? sliceHref(`term:${t.slug}`) : undefined,
    title: `${t.full_label} · ${t.span}: ${t.redacted_release_pct}% of ${t.releases.toLocaleString("en-CA")} releases redacted — view this administration`,
    current: activeSliceKey === `term:${t.slug}`,
  }));

  const rateCell = (href: string, pct: number) => `<a href="${esc(href)}" title="Redacted releases in this period">${pct}%</a>`;
  const countCell = (href: string, n: number) => `<a href="${esc(href)}" title="Releases in this period">${n.toLocaleString("en-CA")}</a>`;
  const sortValue = (x: { releases: number; redacted_release_pct: number; boxes: number }) =>
    sortMode === "rate" ? x.redacted_release_pct : sortMode === "boxes" ? x.boxes : x.releases;
  const barDisplay = (x: { releases: number; redacted_release_pct: number; boxes: number }) =>
    sortMode === "rate" ? `${x.redacted_release_pct}% (${x.releases})` : sortMode === "boxes" ? `${x.boxes.toLocaleString("en-CA")} boxes` : `${x.releases} releases (${x.redacted_release_pct}%)`;
  const sortLabel = sortMode === "rate" ? "redaction %" : sortMode === "boxes" ? "redaction boxes" : "releases";

  let rankChartItems: BarItem[] = [];
  let tableHead = "";
  let tableBody = "";
  let boardHeading = "";
  let rankNoun = "";
  if (effectiveView === "ministers") {
    const sorted = [...sl.ministers].sort((a, b) => sortValue(b) - sortValue(a) || b.releases - a.releases);
    boardHeading = `Cabinet ministers scoreboard (${sorted.length} ministers)`;
    rankNoun = "ministers";
    rankChartItems = sorted.slice(0, 12).map((m) => ({
      label: `${m.name} (${m.party === "Liberal" ? "Lib" : m.party})`,
      value: sortValue(m),
      max: sortMode === "rate" ? 100 : undefined,
      display: barDisplay(m),
      href: orgPeriodHref(m.raw_org, m.name, period),
      title: `${m.name}: ${barDisplay(m)} — open their department's releases for ${viewingLabel}`,
    }));
    tableHead = `<tr><th scope="col">Minister</th><th scope="col">Party</th><th scope="col">Portfolio(s) &amp; tenure</th><th scope="col" class="num">Releases</th><th scope="col" class="num">Releases redacted</th><th scope="col" class="num">Pages redacted</th><th scope="col" class="num">Boxes</th><th scope="col">Top exemption</th></tr>`;
    tableBody = sorted.map((m) => `<tr><th scope="row"><a href="${esc(orgPeriodHref(m.raw_org, m.name, period))}">${esc(m.name)}</a></th><td>${partyBadgeHtml(m.party)}</td><td>${esc(m.portfolios.join(", "))}<br><span class="minister-period">${esc(m.tenures.join(", "))}</span></td><td class="num">${countCell(orgPeriodHref(m.raw_org, m.name, period), m.releases)}</td><td class="num">${rateCell(orgPeriodHref(m.raw_org, m.name, period, true), m.redacted_release_pct)}</td><td class="num">${m.redacted_page_pct}%</td><td class="num">${m.boxes.toLocaleString("en-CA")}</td><td>${exemptionCodeLink(m.top_exemption)}</td></tr>`).join("");
  } else if (effectiveView === "portfolios") {
    const sorted = [...sl.portfolios].sort((a, b) => sortValue(b) - sortValue(a) || b.releases - a.releases);
    boardHeading = `Portfolio lineage scoreboard (${sorted.length} portfolios)`;
    rankNoun = "portfolios";
    rankChartItems = sorted.slice(0, 12).map((p) => ({
      label: p.name,
      value: sortValue(p),
      max: sortMode === "rate" ? 100 : undefined,
      display: barDisplay(p),
      href: orgPeriodHref(p.raw_org, p.name, period),
      title: `${p.name}: ${barDisplay(p)} — open releases for ${viewingLabel}`,
    }));
    tableHead = `<tr><th scope="col">Portfolio (grouped across renames)</th><th scope="col">Minister(s) in charge</th><th scope="col" class="num">Releases</th><th scope="col" class="num">Releases redacted</th><th scope="col" class="num">Pages redacted</th><th scope="col" class="num">Boxes</th><th scope="col">Top exemption</th></tr>`;
    tableBody = sorted.map((p) => `<tr><th scope="row"><a href="${esc(orgPeriodHref(p.raw_org, p.name, period))}">${esc(p.name)}</a><br><span class="minister-period">Codes: ${esc(p.codes.join(", "))}</span></th><td>${renderMinistersCell(p.ministers, p.raw_org, p.name, obs!)}</td><td class="num">${countCell(orgPeriodHref(p.raw_org, p.name, period), p.releases)}</td><td class="num">${rateCell(orgPeriodHref(p.raw_org, p.name, period, true), p.redacted_release_pct)}</td><td class="num">${p.redacted_page_pct}%</td><td class="num">${p.boxes.toLocaleString("en-CA")}</td><td>${exemptionCodeLink(p.top_exemption)}</td></tr>`).join("");
  } else {
    const sorted = [...sl.departments].sort((a, b) => sortValue(b) - sortValue(a) || b.releases - a.releases);
    boardHeading = `Exact department scoreboard (${sorted.length} departments)`;
    rankNoun = "departments";
    rankChartItems = sorted.slice(0, 12).map((d) => ({
      label: d.department,
      value: sortValue(d),
      max: sortMode === "rate" ? 100 : undefined,
      display: barDisplay(d),
      href: orgPeriodHref(d.raw_org, d.department, period),
      title: `${d.department}: ${barDisplay(d)} — open releases for ${viewingLabel}`,
    }));
    tableHead = `<tr><th scope="col">Department (exact name)</th><th scope="col">Minister(s) in charge</th><th scope="col" class="num">Releases</th><th scope="col" class="num">Releases redacted</th><th scope="col" class="num">Pages redacted</th><th scope="col" class="num">Boxes</th><th scope="col">Top exemption</th></tr>`;
    tableBody = sorted.map((d) => `<tr><th scope="row"><a href="${esc(orgPeriodHref(d.raw_org, d.department, period))}">${esc(d.department)}</a></th><td>${renderMinistersCell(d.ministers, d.raw_org, d.department, obs!)}</td><td class="num">${countCell(orgPeriodHref(d.raw_org, d.department, period), d.releases)}</td><td class="num">${rateCell(orgPeriodHref(d.raw_org, d.department, period, true), d.redacted_release_pct)}</td><td class="num">${d.redacted_page_pct}%</td><td class="num">${d.boxes.toLocaleString("en-CA")}</td><td>${exemptionCodeLink(d.top_exemption)}</td></tr>`).join("");
  }
  const rankTitle = `Top ${Math.min(12, rankChartItems.length)} ${rankNoun} by ${sortLabel} · ${viewingLabel}`;

  const topExemptions: BarItem[] = sl.exemptions.filter((x) => x.releases > 0).slice(0, 10).map((x) => ({
    label: `s.${x.code} ${x.title}`,
    value: x.releases,
    display: `${x.releases.toLocaleString("en-CA")} releases`,
    href: EXEMPTION_CODES.includes(x.code) ? recordsHref(period, [["exemption", x.code]]) : `#${exemptionAnchor(x.code)}`,
    title: `s.${x.code} ${x.title}: ${x.releases.toLocaleString("en-CA")} releases — browse them`,
  }));

  // top_redacted is matched to the active period by release year (the export has no exact date).
  const termYears = (): Set<string> => {
    const out = new Set<string>();
    const fromY = Number((period.from || "").slice(0, 4)) || Number(years[0] || 0);
    const toY = Number((period.to || "").slice(0, 4)) || Number(years[years.length - 1] || 0);
    for (let y = fromY; y <= toY; y++) out.add(String(y));
    return out;
  };
  const allowedYears = period.kind === "year" ? new Set([period.year || ""]) : period.kind === "term" ? termYears() : null;
  const topRedacted = allowedYears ? obs.top_redacted.filter((r) => allowedYears.has(String(r.year))) : obs.top_redacted;
  const topRedRows = topRedacted.slice(0, 25).map((r) => {
    const pdf = pdfWithPage(r.official_pdf_url, 1);
    const yearKey = `year:${r.year}`;
    const yearCell = slices[yearKey]
      ? `<a href="${sliceHref(yearKey)}" data-obs-slice="${esc(yearKey)}">${esc(r.year)}</a>`
      : esc(r.year);
    const deptHref = `/records?${new URLSearchParams([["q", r.department], ["year", String(r.year)]]).toString()}`;
    return `<tr><th scope="row"><a href="/records/${esc(encodeURIComponent(r.asset_id))}">${esc(r.request_number || r.asset_id)}</a></th><td><a href="${esc(deptHref)}">${esc(r.department)}</a></td><td>${esc(r.minister || "—")}</td><td class="num">${yearCell}</td><td>${esc(r.title)}</td><td class="num">${r.redacted_pages} / ${r.pages} (${r.redacted_pct}%)</td><td class="num">${r.boxes.toLocaleString("en-CA")}</td><td>${pdf ? `<a class="ext" rel="nofollow" href="${esc(pdf)}">PDF</a>` : "—"}</td></tr>`;
  }).join("");
  const redactedSubsetHref = recordsHref(period, [["redaction_presence", "present"]]);
  const topRedNote = period.kind === "all"
    ? `<p class="chart-sub">The ${Math.min(25, topRedacted.length)} releases with the most measured redaction boxes across all years.</p>`
    : topRedacted.length
      ? `<p class="chart-sub" id="top-red-note">Showing ${Math.min(25, topRedacted.length)} of the corpus-wide ${obs.top_redacted.length} most-redacted releases that fall in ${esc(viewingLabel)}${period.kind === "term" ? " (matched by release year)" : ""}. <a href="${esc(redactedSubsetHref)}">Browse every redacted release in this period</a>.</p>`
      : `<p class="chart-sub" id="top-red-note">None of the corpus-wide ${obs.top_redacted.length} most-redacted releases fall in ${esc(viewingLabel)}. <a href="${esc(redactedSubsetHref)}">Browse every redacted release in this period</a>.</p>`;

  const exRows = sl.exemptions.map((x) => `<tr id="${exemptionAnchor(x.code)}"><th scope="row"><code>s.${esc(x.code)}</code></th><td><strong>${esc(x.title)}</strong><br>${esc(x.description)}</td><td class="num">${x.releases > 0 && EXEMPTION_CODES.includes(x.code) ? countCell(recordsHref(period, [["exemption", x.code]]), x.releases) : "0"}</td><td class="num">${x.pages.toLocaleString("en-CA")}</td></tr>`).join("");

  const csvPrefix = sliceCsvPrefix(activeSliceKey);
  const scopeNote = period.kind === "all" ? "" : ` · ${viewingLabel}`;
  const exportBar = `<details class="export-menu" id="obs-exports"><summary>Export data ▾</summary><div class="pack-bar"><strong>Export open data${esc(scopeNote)}:</strong>
      <a href="${csvPrefix}by-department.csv" download>By department (.csv)</a>
      <a href="${csvPrefix}by-minister.csv" download>By minister (.csv)</a>
      <a href="${csvPrefix}by-exemption.csv" download>By exemption (.csv)</a>
      <a href="/transparency/by-year.csv" download>By year, all years (.csv)</a>
      <a href="/api/transparency">Full JSON API</a>
    </div></details>`;

  const title = `${viewingText} — Transparency Observatory | ${env.SITE_TITLE}`;
  const html = `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark"><title>${esc(title)}</title><style>${shell.css}</style><script src="/assets/transparency.js" defer></script></head><body><a class="skip" href="#obs-charts">Skip to charts</a>${shell.header}
  <main id="main" class="wrap" data-obs-app data-slice="${esc(activeSliceKey)}" data-view="${esc(effectiveView)}" data-sort="${esc(sortMode)}">
    <section class="explore-head" aria-labelledby="obs-title">
      <h1 id="obs-title">Nova Scotia FOIPOP Transparency Observatory</h1>
      <p class="lede">Pick a year to see what was released, how much of it was redacted, and by whom — then jump straight into those records. ${obs.summary.total_releases.toLocaleString("en-CA")} releases (${obs.summary.total_pages.toLocaleString("en-CA")} pages) in total.</p>
      <div class="obs-controls" role="group" aria-label="Filter transparency view">
        <div class="obs-control-row obs-control-row--primary"><span class="obs-control-label" id="obs-year-label">Year</span><nav class="obs-pill-row" aria-labelledby="obs-year-label">${yearPills}</nav></div>
        ${undatedNote}
        ${termPills ? `<div class="obs-control-row"><span class="obs-control-label" id="obs-term-label">Government</span><nav class="obs-pill-row" aria-labelledby="obs-term-label">${termPills}</nav></div>` : ""}
        <div class="obs-control-row"><span class="obs-control-label">Group by</span>${viewPills}</div>
        <div class="obs-control-row"><span class="obs-control-label">Rank by</span>${sortPills}</div>
      </div>
      ${contextBar}
      <div class="kpi-grid" id="obs-kpis">${kpis}</div>
      <p class="chart-sub" id="obs-count-basis">Two different redaction counts, on purpose: this page counts a release when a page carries a located redaction box, while the catalogue's redaction filter also counts a redaction that was printed as text or typed inside a table, chart or diagram, so it lists more records.</p>
      ${exportBar}
      <p class="not-official"><strong>Methodology note:</strong> Minister attribution reflects the Nova Scotia Executive Council member holding each portfolio on the FOIPOP release date; underlying documents inside a PDF may predate their tenure. Term filters are month-granular. Verify figures against original PDFs before quoting.</p>
    </section>
    <section id="obs-charts" class="chart-grid" aria-label="Transparency charts">
      <article class="chart-panel chart-panel--years">
        <header class="chart-panel__head"><h2>Releases &amp; redaction rate by year</h2><button type="button" class="obs-play" id="obs-play-btn" aria-pressed="false" hidden>Optional: ▶ Play year-by-year</button></header>
        <p class="chart-sub">Select a year bar to inspect that year.</p>
        <div id="obs-year-chart">${renderYearlyChartSvg(obs.by_year, activeSliceKey)}</div>
      </article>
      <article class="chart-panel">
        <h2 id="obs-rank-title">${esc(rankTitle)}</h2>
        <p class="chart-sub">Select a bar to open those releases.</p>
        <div id="obs-rank-chart">${renderHorizontalBarSvg(rankChartItems, "Ranked transparency breakdown", "bar-redacted")}</div>
      </article>
      <article class="chart-panel">
        <h2>Most cited FOIPOP statutory exemptions</h2>
        <p class="chart-sub">Distinct releases citing each section of Nova Scotia's FOIPOP Act in ${esc(viewingLabel)}.</p>
        <div id="obs-ex-chart">${renderHorizontalBarSvg(topExemptions, "Most cited FOIPOP statutory exemptions", "bar-accent")}</div>
      </article>
      ${termChartItems.length ? `<article class="chart-panel">
        <h2>Apples-to-apples by Nova Scotia administration</h2>
        <p class="chart-sub">Share of released FOIPOP packages containing measured redactions under each government. Select one to inspect it.</p>
        <div id="obs-term-chart">${renderHorizontalBarSvg(termChartItems, "Redaction rate by administration", "bar-redacted")}</div>
      </article>` : ""}
    </section>
    <section class="result-section" id="departments" aria-labelledby="dept-heading">
      <header><h2 id="dept-heading">${esc(boardHeading)}</h2></header>
      <div class="data-scroll" tabindex="0" role="region" aria-label="Interactive transparency scoreboard">
        <table class="data-table"><thead>${tableHead}</thead><tbody>${tableBody}</tbody></table>
      </div>
    </section>
    <section class="result-section" id="exemptions" aria-labelledby="ex-heading">
      <header><h2 id="ex-heading">FOIPOP statutory exemptions reference</h2></header>
      <div class="data-scroll" tabindex="0" role="region" aria-label="Statutory exemptions table">
        <table class="data-table"><thead><tr><th scope="col">Section</th><th scope="col">Plain-English meaning</th><th scope="col" class="num">Releases</th><th scope="col" class="num">Pages</th></tr></thead><tbody>${exRows}</tbody></table>
      </div>
    </section>
    <section class="result-section" id="most-redacted" aria-labelledby="top-red-heading">
      <header><h2 id="top-red-heading">Most heavily redacted releases${esc(scopeNote)}</h2>${topRedNote}</header>
      ${topRedRows ? `<div class="data-scroll" tabindex="0" role="region" aria-label="Most redacted releases table">
        <table class="data-table"><thead><tr><th scope="col">Request</th><th scope="col">Department</th><th scope="col">Minister at release</th><th scope="col" class="num">Year</th><th scope="col">Subject</th><th scope="col" class="num">Redacted pages</th><th scope="col" class="num">Boxes</th><th scope="col">Original</th></tr></thead><tbody>${topRedRows}</tbody></table>
      </div>` : ""}
    </section>
  </main>${shell.footer}</body></html>`;
  return new Response(method === "HEAD" ? null : html, {
    headers: {
      "content-type": "text/html; charset=utf-8",
      "cache-control": "public, max-age=300",
      "content-security-policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
    },
  });
}

// Client enhancement: the server renders every period; this script swaps in the server-rendered
// page for a new slice/view/sort (same URL, same edge cache entry), animates the bars, and runs the
// optional year-by-year timeline. Without JS every control is a plain link.
const TRANSPARENCY_JS = `(() => {
  "use strict";
  const appSel = "[data-obs-app]";
  if (!document.querySelector(appSel)) return;
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const CHARTS = ["obs-year-chart", "obs-rank-chart", "obs-ex-chart", "obs-term-chart"];
  let playTimer = null;
  let navSeq = 0;
  let lastPath = location.pathname + location.search;
  let navCtl = null;

  function captureWidths() {
    const out = {};
    for (const id of CHARTS) {
      const el = document.getElementById(id);
      if (!el) continue;
      const m = {};
      el.querySelectorAll("rect[data-bar]").forEach((r) => { m[r.getAttribute("data-bar")] = Number(r.getAttribute("width")) || 0; });
      out[id] = m;
    }
    return out;
  }

  function animateFrom(prev) {
    if (reduceMotion) return;
    const bars = [];
    for (const id of CHARTS) {
      const el = document.getElementById(id);
      if (!el || !prev[id]) continue;
      el.querySelectorAll("rect[data-bar]").forEach((r) => {
        const to = Number(r.getAttribute("width")) || 0;
        const from = prev[id][r.getAttribute("data-bar")];
        if (from === undefined || from === to) return;
        r.setAttribute("width", String(from));
        bars.push({ r, from, to });
      });
    }
    if (!bars.length) return;
    const t0 = performance.now();
    const dur = 340;
    function step(now) {
      const p = Math.min(1, (now - t0) / dur);
      const ease = 1 - Math.pow(1 - p, 3);
      for (const b of bars) b.r.setAttribute("width", String(Math.round(b.from + (b.to - b.from) * ease)));
      if (p < 1) requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  }

  async function swapTo(href, push) {
    const seq = ++navSeq;
    if (navCtl) navCtl.abort();
    const ctl = new AbortController();
    navCtl = ctl;
    try {
      const res = await fetch(href, { headers: { accept: "text/html" }, credentials: "same-origin", signal: ctl.signal });
      if (!res.ok) throw new Error("bad status");
      const body = await res.text();
      if (seq !== navSeq) return false;
      const doc = new DOMParser().parseFromString(body, "text/html");
      const next = doc.querySelector(appSel);
      const cur = document.querySelector(appSel);
      if (!next || !cur) throw new Error("no app");
      const prev = captureWidths();
      const wasPlaying = !!playTimer;
      cur.replaceWith(next);
      document.title = doc.title;
      if (push) history.pushState(null, "", href);
      lastPath = location.pathname + location.search;
      initPlay(wasPlaying);
      animateFrom(prev);
      return true;
    } catch (_) {
      if (seq === navSeq) window.location.assign(href);
      return false;
    } finally {
      if (navCtl === ctl) navCtl = null;
    }
  }

  function stopPlay() {
    if (playTimer) { clearInterval(playTimer); playTimer = null; }
    const btn = document.getElementById("obs-play-btn");
    if (btn) { btn.textContent = "Optional: \\u25B6 Play year-by-year"; btn.setAttribute("aria-pressed", "false"); }
  }

  function yearKeys() {
    return Array.from(document.querySelectorAll("[data-obs-app] .obs-control-row--primary [data-obs-slice^='year:']")).map((a) => a.getAttribute("data-obs-slice"));
  }

  function initPlay(keepPlaying) {
    const btn = document.getElementById("obs-play-btn");
    if (!btn) return;
    btn.hidden = false;
    if (keepPlaying && playTimer) { btn.textContent = "\\u275A\\u275A Pause"; btn.setAttribute("aria-pressed", "true"); }
  }

  function hrefForSlice(key) {
    const app = document.querySelector(appSel);
    const p = new URLSearchParams();
    if (key && key !== "all") p.set("slice", key);
    const view = app ? app.dataset.view : "portfolios";
    const sort = app ? app.dataset.sort : "releases";
    if (view && view !== "portfolios") p.set("view", view);
    if (sort && sort !== "releases") p.set("sort", sort);
    const qs = p.toString();
    return qs ? "/transparency?" + qs : "/transparency";
  }

  function startPlay() {
    const keys = yearKeys();
    if (!keys.length) return;
    const btn = document.getElementById("obs-play-btn");
    if (btn) { btn.textContent = "\\u275A\\u275A Pause"; btn.setAttribute("aria-pressed", "true"); }
    const app = document.querySelector(appSel);
    let idx = keys.indexOf(app ? app.dataset.slice : "");
    if (idx >= keys.length - 1) idx = -1;
    const tick = () => {
      idx = idx + 1;
      if (idx >= keys.length) { stopPlay(); return; }
      swapTo(hrefForSlice(keys[idx]), true);
    };
    playTimer = setInterval(tick, 1600);
    tick();
  }

  document.addEventListener("click", (ev) => {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    const target = ev.target instanceof Element ? ev.target : null;
    if (!target) return;
    const play = target.closest("#obs-play-btn");
    if (play) {
      ev.preventDefault();
      if (playTimer) stopPlay(); else startPlay();
      return;
    }
    const link = target.closest("a[data-obs-slice], a[data-obs-view], a[data-obs-sort]");
    if (!link || !link.closest(appSel)) return;
    const href = link.getAttribute("href") || link.getAttribute("xlink:href");
    if (!href || !href.startsWith("/transparency")) return;
    ev.preventDefault();
    stopPlay();
    swapTo(href, true).then((ok) => {
      if (ok) {
        const ctx = document.getElementById("obs-context-text");
        if (ctx && ctx.focus) { ctx.setAttribute("tabindex", "-1"); ctx.focus({ preventScroll: true }); }
      }
    });
  });

  window.addEventListener("popstate", () => {
    const here = location.pathname + location.search;
    if (here === lastPath) return;
    lastPath = here;
    stopPlay();
    swapTo(here, false);
  });
  initPlay(false);
})();`;

export function serveTransparencyScript(method: string): Response {
  return new Response(method === "HEAD" ? null : TRANSPARENCY_JS, {
    headers: {
      "content-type": "application/javascript; charset=utf-8",
      "cache-control": "public, max-age=86400",
      "x-content-type-options": "nosniff",
    },
  });
}

function csvCell(v: unknown): string {
  const s = v === null || v === undefined ? "" : String(v);
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function csvTable(header: string[], rows: unknown[][]): string {
  return [header, ...rows].map((r) => r.map(csvCell).join(",")).join("\n") + "\n";
}

function ministersText(ms?: MinisterPeriod[]): string {
  return (ms || []).map((m) => `${m.name} (${m.party}) ${m.period}`).join("; ");
}

function synthesizeSliceCsv(name: string, sl: TransparencySlice): string | null {
  if (name === "by-department.csv") {
    return csvTable(
      ["department", "raw_org", "releases", "pages", "redacted_releases", "redacted_release_pct", "redacted_page_pct", "boxes", "top_exemption", "ministers"],
      sl.departments.map((d) => [d.department, d.raw_org ?? "", d.releases, d.pages, d.redacted_releases, d.redacted_release_pct, d.redacted_page_pct, d.boxes, d.top_exemption, ministersText(d.ministers)]),
    );
  }
  if (name === "by-minister.csv") {
    return csvTable(
      ["name", "party", "portfolios", "tenures", "raw_org", "releases", "pages", "redacted_releases", "redacted_release_pct", "redacted_page_pct", "boxes", "top_exemption"],
      sl.ministers.map((m) => [m.name, m.party, m.portfolios.join("; "), m.tenures.join("; "), m.raw_org, m.releases, m.pages, m.redacted_releases, m.redacted_release_pct, m.redacted_page_pct, m.boxes, m.top_exemption]),
    );
  }
  if (name === "by-exemption.csv") {
    return csvTable(
      ["code", "title", "description", "releases", "pages"],
      sl.exemptions.map((x) => [x.code, x.title, x.description, x.releases, x.pages]),
    );
  }
  return null;
}

// /transparency/<name>.csv serves the cached all-years export. A period-scoped CSV lives at
// /transparency/year-YYYY/<name>.csv or /transparency/term-<slug>/<name>.csv (or ?slice= when the
// caller passes the full URL) and is synthesized from the cached observatory JSON: 1 R2 read, 0 D1.
export async function serveTransparencyCsv(pathOrUrl: string | URL, env: ExploreEnv, method: string): Promise<Response> {
  const pathname = typeof pathOrUrl === "string" ? pathOrUrl.split("?")[0] : pathOrUrl.pathname;
  const notFound = () => new Response(JSON.stringify({ error: "not_found" }), {
    status: 404,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
  const rest = pathname.slice("/transparency/".length);
  const parts = rest.split("/");
  let sliceKey = "";
  let name = rest;
  if (parts.length === 2) {
    const m = parts[0].match(/^(year|term)-([a-z0-9-]+)$/);
    if (!m) return notFound();
    sliceKey = `${m[1]}:${m[2]}`;
    name = parts[1];
  } else if (parts.length !== 1) {
    return notFound();
  }
  if (!sliceKey && typeof pathOrUrl !== "string") {
    const q = (pathOrUrl.searchParams.get("slice") || "").trim();
    if (q && q !== "all") sliceKey = q;
  }
  if (!TRANSPARENCY_CSV_NAMES.has(name)) return notFound();

  if (!sliceKey) {
    const obj = await env.PUBLIC_OBJECTS.get(`exports/transparency/${name}`);
    if (!obj) return notFound();
    const body = method === "HEAD" ? null : await obj.text();
    return new Response(body, {
      headers: {
        "content-type": "text/csv; charset=utf-8",
        "content-disposition": `attachment; filename="ns-foipop-transparency-${name}"`,
        "cache-control": "public, max-age=3600",
      },
    });
  }

  if (name === "by-year.csv") return notFound();
  const obj = await env.PUBLIC_OBJECTS.get("exports/transparency-observatory.json");
  if (!obj) return notFound();
  let obs: TransparencyObservatory;
  try {
    obs = JSON.parse(await obj.text()) as TransparencyObservatory;
  } catch {
    return notFound();
  }
  const sl = obs.slices && Object.hasOwn(obs.slices, sliceKey) ? obs.slices[sliceKey] : undefined;
  if (!sl) return notFound();
  const csv = synthesizeSliceCsv(name, sl);
  if (csv === null) return notFound();
  const slug = sliceKey.replace(":", "-");
  return new Response(method === "HEAD" ? null : csv, {
    headers: {
      "content-type": "text/csv; charset=utf-8",
      "content-disposition": `attachment; filename="ns-foipop-transparency-${slug}-${name}"`,
      "cache-control": "public, max-age=3600",
    },
  });
}

export async function renderVisualsPage(
  url: URL,
  env: ExploreEnv,
  method: string,
  shell: { css: string; header: string; footer: string },
  asJson = false,
): Promise<Response> {
  const catalog = await readJsonCatalog<VisualPlateCatalogItem>(env, "exports/visual-plates-catalog.json");
  const q = (url.searchParams.get("q") ?? "").trim().slice(0, 120);
  const subtype = (url.searchParams.get("type") ?? "").trim().toLowerCase();
  const dept = (url.searchParams.get("department") ?? "").trim();
  const year = (url.searchParams.get("year") ?? "").trim();
  const request = (url.searchParams.get("request") ?? "").trim();
  const asset = (url.searchParams.get("asset") ?? "").trim();
  const limit = clampInt(url.searchParams.get("limit"), 24, 1, 100);
  const offset = clampInt(url.searchParams.get("offset"), 0, 0, 50000);

  const allItems = catalog?.items ?? [];
  const subtypeCounts = new Map<string, number>();
  const deptCounts = new Map<string, number>();
  const yearCounts = new Map<string, number>();
  // Each plate keeps its own page; a repeat print of the same caption in one record is named
  // rather than dropped, so "All" still counts every plate.
  const plateKey = (it: VisualPlateCatalogItem) => `${it.asset_id}\u0000${(it.caption || "").replace(/\s+/g, " ").trim().toLowerCase()}\u0000${it.width ?? 0}x${it.height ?? 0}`;
  const firstPlatePage = new Map<string, number>();
  for (const it of allItems) {
    if (!(it.caption || "").trim()) continue; // an empty caption proves no repeat
    const seenPage = firstPlatePage.get(plateKey(it));
    if (seenPage === undefined || it.page_number < seenPage) firstPlatePage.set(plateKey(it), it.page_number);
  }
  for (const it of allItems) {
    const st = (it.visual_subtype || "").toLowerCase();
    if (st) subtypeCounts.set(st, (subtypeCounts.get(st) ?? 0) + 1);
    if (it.department) deptCounts.set(it.department, (deptCounts.get(it.department) ?? 0) + 1);
    if (it.year) yearCounts.set(it.year, (yearCounts.get(it.year) ?? 0) + 1);
  }

  const filtered = allItems.filter((it) => {
    if (subtype && (it.visual_subtype || "").toLowerCase() !== subtype) return false;
    if (dept && (it.department ?? "") !== dept) return false;
    if (year && (it.year ?? "") !== year) return false;
    if (request && (it.request_number ?? "") !== request) return false;
    if (asset && it.asset_id !== asset) return false;
    if (q) {
      const hay = `${it.caption} ${it.visual_subtype} ${it.department ?? ""} ${it.request_number ?? ""}`;
      if (!tokenMatch(hay, q)) return false;
    }
    return true;
  });

  const pageItems = filtered.slice(offset, offset + limit);
  const hasMore = offset + limit < filtered.length;

  if (asJson) {
    return new Response(
      method === "HEAD"
        ? null
        : JSON.stringify({
            available: catalog !== null,
            total_catalog: allItems.length,
            total_matching: filtered.length,
            limit,
            offset,
            has_more: hasMore,
            results: pageItems,
          }),
      { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "public, max-age=120" } },
    );
  }

  const baseParams = (): URLSearchParams => {
    const p = new URLSearchParams();
    if (q) p.set("q", q);
    if (dept) p.set("department", dept);
    if (year) p.set("year", year);
    if (request) p.set("request", request);
    if (asset) p.set("asset", asset);
    return p;
  };
  const typeLink = (nextType: string) => {
    const p = baseParams();
    if (nextType) p.set("type", nextType);
    const qs = p.toString();
    return qs ? `/visuals?${esc(qs)}` : "/visuals";
  };

  const pageLink = (nextOffset: number) => {
    const p = baseParams();
    if (subtype) p.set("type", subtype);
    p.set("offset", String(nextOffset));
    return `/visuals?${esc(p.toString())}`;
  };
  const visualFilterHref = (key: string, value: string) =>
    `/visuals?${esc(new URLSearchParams([[key, value]]).toString())}`;

  const pills = [
    `<a href="${typeLink("")}"${subtype === "" ? ' aria-current="page"' : ""}>All <span class="pill-count">${allItems.length}</span></a>`,
    // Every subtype present gets a pill, in a fixed order, so the pills add up to the total
    // above (#167: two plates had a subtype with no pill and the counts never reconciled).
    ...[...VALID_SUBTYPES, ...[...subtypeCounts.keys()].filter((k) => !VALID_SUBTYPES.some(([v]) => v === k)).map((k) => [k, SUBTYPE_LABEL[k] ?? `Other (${k})`] as const)]
      .filter(([k]) => (subtypeCounts.get(k) ?? 0) > 0).map(
        ([k, label]) =>
          `<a href="${typeLink(k)}"${subtype === k ? ' aria-current="page"' : ""}>${esc(label)} <span class="pill-count">${subtypeCounts.get(k) ?? 0}</span></a>`,
      ),
  ].join("");

  const deptOpts = [...deptCounts.entries()]
    .sort((a, b) => b[1] - a[1])
    .map(([d, n]) => `<option value="${esc(d)}"${d === dept ? " selected" : ""}>${esc(d)} (${n})</option>`)
    .join("");
  const yearOpts = [...yearCounts.entries()]
    .sort((a, b) => b[0].localeCompare(a[0]))
    .map(([y, n]) => `<option value="${esc(y)}"${y === year ? " selected" : ""}>${esc(y)} (${n})</option>`)
    .join("");

  const visualChipParams = (): URLSearchParams => {
    const p = new URLSearchParams();
    if (q) p.set("q", q);
    if (dept) p.set("department", dept);
    if (year) p.set("year", year);
    if (request) p.set("request", request);
    if (asset) p.set("asset", asset);
    if (subtype) p.set("type", subtype);
    return p;
  };
  const visualChipHref = (drop: string) => {
    const p = visualChipParams();
    p.delete(drop);
    const qs = p.toString();
    return qs ? `/visuals?${esc(qs)}` : "/visuals";
  };
  const activeChipItems: Array<[string, string, string]> = [];
  if (request) activeChipItems.push(["request", `Request: ${request}`, "request"]);
  if (asset) activeChipItems.push(["asset", `Record: ${asset}`, "record"]);
  if (dept) activeChipItems.push(["department", dept, "department"]);
  if (year) activeChipItems.push(["year", `Year: ${year}`, "year"]);
  if (q) activeChipItems.push(["q", `Search: “${q}”`, "search"]);
  const activeFilters = activeChipItems.length
    ? `<p class="active-filters" aria-label="Active filters">${activeChipItems.map(([key, label, what]) =>
      `<a class="filter-chip filter-chip--active" href="${visualChipHref(key)}" aria-label="Remove ${esc(what)} filter: ${esc(label)}">${esc(label)} <span aria-hidden="true">×</span></a>`).join(" ")} <a class="filter-chip filter-chip--clear" href="/visuals">Clear all</a></p>`
    : "";

  const cards = pageItems.map((it, i) => {
    const st = (it.visual_subtype || "").toLowerCase();
    const kindLabel = SUBTYPE_LABEL[st] ?? "Visual page";
    const imgSrc = `/visuals/plates/${it.avif_rel.split("/").map(encodeURIComponent).join("/")}`;
    const pdfHref = pdfWithPage(it.official_pdf_url, it.page_number);
    const recordHref = `/records/${esc(encodeURIComponent(it.asset_id))}#page-${it.page_number}`;
    const popId = `plate-${offset + i + 1}`;
    const kindHtml = `<a class="ds-badge" href="${visualFilterHref("type", st)}">${esc(kindLabel)}</a>`;
    // The same plate is printed on more than one page of some records: keep every page (never
    // drop one) and say which page this copy repeats, instead of showing two identical cards
    // with no explanation (#167).
    const repeatOf = firstPlatePage.get(plateKey(it));
    const repeatHtml = repeatOf !== undefined && repeatOf !== it.page_number
      ? `<span title="The same caption and page size appears on PDF p.${repeatOf} too">same caption and size as PDF p.${repeatOf}</span>` : "";
    const metaLinks = [
      it.department ? `<a href="${visualFilterHref("department", it.department)}">${esc(it.department)}</a>` : "",
      requestNumberLike(it.request_number) ? `<a href="${visualFilterHref("request", it.request_number!)}">Request ${esc(it.request_number!)}</a>` : "",
      it.year ? `<a href="${visualFilterHref("year", it.year)}">${esc(it.year)}</a>` : "",
      `<span>${pdfHref ? "PDF " : ""}p.${it.page_number}</span>`,
      repeatHtml,
    ].filter(Boolean).join(" · ");
    const dims = `${it.width ? ` width="${it.width}"` : ""}${it.height ? ` height="${it.height}"` : ""}`;
    return `<li class="visual-card">
      <button type="button" class="visual-card__media" popovertarget="${popId}" aria-label="Enlarge: ${esc(it.caption)}">
        <img loading="lazy" src="${esc(imgSrc)}" alt="${esc(it.caption)}"${dims}>
      </button>
      <div id="${popId}" popover class="plate-lightbox" aria-label="${esc(it.caption)}">
        <img loading="lazy" src="${esc(imgSrc)}" alt="${esc(it.caption)}"${dims}>
        <p class="plate-lightbox__bar"><span>${esc(it.caption)}</span><a href="${recordHref}">Open record</a>${pdfHref ? `<a class="ext" rel="nofollow" href="${esc(pdfHref)}">PDF p.${it.page_number}</a>` : ""}<button type="button" popovertarget="${popId}" popovertargetaction="hide">Close</button></p>
      </div>
      <div class="visual-card__body">
        <p class="visual-card__meta">${kindHtml} ${metaLinks}</p>
        <p class="visual-card__caption"><a href="${recordHref}">${esc(it.caption)}</a></p>
      </div>
      <div class="visual-card__actions">
        <a href="${recordHref}">Open record</a>
        ${pdfHref ? `<a class="ext" rel="nofollow" href="${esc(pdfHref)}">PDF p.${it.page_number}</a>` : ""}
        <a href="${visualFilterHref("asset", it.asset_id)}">More from this record</a>
      </div>
    </li>`;
  }).join("");

  const range = pageItems.length ? `${offset + 1}–${offset + pageItems.length} of ${filtered.length.toLocaleString("en-CA")}` : "0";
  const pager = [
    offset > 0 ? `<a class="button button--quiet" rel="prev" href="${pageLink(Math.max(0, offset - limit))}">Previous</a>` : "",
    hasMore ? `<a class="button button--quiet" rel="next" href="${pageLink(offset + limit)}">Next</a>` : pageItems.length ? '<span class="end-of-results">End of gallery</span>' : "",
  ].filter(Boolean).join(" ");

  const bodyState = catalog === null
    ? `<div class="empty-state"><p><strong>Visual gallery is not loaded in this environment yet.</strong> Maps and drawings remain linked inside their individual records.</p><p><a class="button button--quiet" href="/records">Browse all records</a></p></div>`
    : cards
      ? `<ol class="visual-grid">${cards}</ol>`
      : `<div class="empty-state"><p><strong>No visuals match these filters.</strong> Try clearing your search or choosing another category.</p><p><a class="button button--quiet" href="/visuals">Show all visuals</a></p></div>`;

  const html = `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">
  <title>Maps, drawings &amp; photos | ${esc(env.SITE_TITLE)}</title><style>${shell.css}</style></head><body>
  <a class="skip" href="#visual-results">Skip to gallery</a>${shell.header}
  <main id="main" class="wrap">
    <section class="explore-head" aria-labelledby="visuals-title">
      <h1 id="visuals-title">Maps, drawings &amp; photos</h1>
      <p class="lede">Redaction-safe page images from Nova Scotia FOIPOP releases — site maps, engineering drawings, floorplans, charts and site photos.</p>
      <nav class="subtype-pills" aria-label="Visual categories">${pills}</nav>
      ${activeFilters}
      <details class="filter-disclosure"${q || dept || year ? " open" : ""}><summary>Filter${q || dept || year ? " (active)" : ""}</summary>
      <form class="explore-bar" role="search" method="get" action="/visuals">
        ${subtype ? `<input type="hidden" name="type" value="${esc(subtype)}">` : ""}
        ${request ? `<input type="hidden" name="request" value="${esc(request)}">` : ""}
        ${asset ? `<input type="hidden" name="asset" value="${esc(asset)}">` : ""}
        <label>Search captions<input type="search" name="q" maxlength="120" value="${esc(q)}" placeholder="e.g. highway, floor plan"></label>
        <label>Department<select name="department"><option value="">All departments</option>${deptOpts}</select></label>
        <label>Year<select name="year"><option value="">All years</option>${yearOpts}</select></label>
        <button type="submit">Filter gallery</button>
      </form></details>
      <p class="not-official">Every plate is a composited page render with all redactions preserved. Verify against the linked official PDF page before quoting.</p>
    </section>
    <section class="result-section" id="visual-results" aria-labelledby="gallery-heading">
      <header><h2 id="gallery-heading">Verified visual plates</h2><p>${catalog ? `Showing ${range} plates` : "Gallery pending release upload"}</p></header>
      ${bodyState}
      <nav class="pager" aria-label="Gallery pages">${pager}</nav>
    </section>
  </main>${shell.footer}</body></html>`;

  return new Response(method === "HEAD" ? null : html, {
    headers: { "content-type": "text/html; charset=utf-8", "cache-control": "public, max-age=180" },
  });
}

export async function serveVisualPlateAsset(pathname: string, env: ExploreEnv, method: string): Promise<Response> {
  const rel = pathname.slice("/visuals/plates/".length);
  const m = /^([a-z0-9][a-z0-9-]{0,63})\/(p\d{4}\.avif)$/.exec(rel);
  if (!m) {
    return new Response(JSON.stringify({ error: "not_found" }), {
      status: 404,
      headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
    });
  }
  const obj = await env.PUBLIC_OBJECTS.get(`visual-plates/${m[1]}/${m[2]}`);
  if (!obj) {
    return new Response(JSON.stringify({ error: "not_found" }), {
      status: 404,
      headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
    });
  }
  const headers = new Headers({
    "content-type": "image/avif",
    "cache-control": "public, max-age=86400, immutable",
  });
  if (obj.etag) headers.set("etag", obj.etag);
  if (obj.size !== undefined) headers.set("content-length", String(obj.size));
  return new Response(method === "HEAD" ? null : obj.body, { headers });
}

