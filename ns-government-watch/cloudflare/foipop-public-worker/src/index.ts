
type ThemeMode = "light" | "dark" | "auto";

function parseThemeCookie(request: Request): ThemeMode {
  const cookie = request.headers.get("cookie") ?? "";
  const m = /(?:^|;\s*)nsfoi_theme=(light|dark|auto)(?:;|$)/.exec(cookie);
  return (m?.[1] as ThemeMode | undefined) ?? "auto";
}

function safeLocalNext(raw: string | null): string {
  if (!raw) return "/";
  const trimmed = raw.trim();
  // Browsers read "\" as "/" and drop tabs and newlines, so "/\host" and "/<tab>/host" leave the site.
  if (!trimmed.startsWith("/") || trimmed.startsWith("//") || /[\x00-\x1f\x7f\\]/.test(trimmed)) return "/";
  return trimmed.slice(0, 300);
}

function handleThemeSwitch(url: URL): Response {
  const modeParam = (url.searchParams.get("mode") ?? "auto").toLowerCase();
  const mode: ThemeMode = modeParam === "light" || modeParam === "dark" ? modeParam : "auto";
  const next = safeLocalNext(url.searchParams.get("next"));
  const secure = url.protocol === "https:" ? "; Secure" : "";
  const cookie = mode === "auto"
    ? `nsfoi_theme=; Path=/; Max-Age=0; SameSite=Lax${secure}`
    : `nsfoi_theme=${mode}; Path=/; Max-Age=31536000; SameSite=Lax${secure}`;
  return new Response(null, {
    status: 303,
    headers: { location: next, "set-cookie": cookie, "cache-control": "no-store" },
  });
}

function isHtmlResponse(response: Response): boolean {
  return (response.headers.get("content-type") ?? "").toLowerCase().includes("text/html");
}

// Browser-facing headers for every HTML response (fresh, edge HIT or MISS). HTML depends on the
// nsfoi_theme cookie, so the browser must never reuse a page rendered for another theme:
// Vary: Cookie always, and no browser-side freshness (themed pages are private, no-store; auto
// pages revalidate every time, the edge cache still absorbs the load).
export function browserHtmlHeaders(response: Response, theme: ThemeMode): Response {
  if (!isHtmlResponse(response)) return response;
  const headers = new Headers(response.headers);
  const vary = headers.get("vary");
  if (!vary) headers.set("vary", "Cookie");
  else if (!/\bcookie\b/i.test(vary)) headers.set("vary", `${vary}, Cookie`);
  headers.set("cache-control", theme === "auto" ? "no-cache" : "private, no-store");
  // Already-encoded bodies (gzip record HTML) must pass through untouched, never recompressed.
  const encodeBody = headers.has("content-encoding") ? "manual" : "automatic";
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers, encodeBody });
}

/** The theme switch follows the cookie on pages rendered for one theme, including sealed record
 * pages whose markup always says Auto. */
function syncThemeSwitch(html: string, theme: ThemeMode): string {
  return html.replace(/<nav class="theme-switch"[\s\S]*?<\/nav>/gi, (nav) =>
    nav.replace(/(<a\s[^>]*href="\/theme\?mode=(light|dark|auto)[^"]*"[^>]*)>/gi,
      (whole, attrs: string, mode: string) => `${attrs.replace(/\s*aria-current="[^"]*"/i, "")}${mode === theme ? ' aria-current="true"' : ""}>`));
}

export async function applyThemeToHtmlResponse(response: Response, theme: ThemeMode, method: string): Promise<Response> {
  if (theme === "auto" || method === "HEAD") return response;
  if (!isHtmlResponse(response)) return response;
  const headers = new Headers(response.headers);
  const vary = headers.get("vary");
  if (!vary) headers.set("vary", "Cookie");
  else if (!/\bcookie\b/i.test(vary)) headers.set("vary", `${vary}, Cookie`);
  const encoding = (response.headers.get("content-encoding") ?? "").trim().toLowerCase();
  let html: string;
  if (!encoding || encoding === "identity") {
    html = await response.text();
  } else if (encoding === "gzip" && response.body) {
    // Stored record HTML is served gzip with encodeBody "manual"; decode it so the theme stamp lands.
    html = await new Response(response.body.pipeThrough(new DecompressionStream("gzip"))).text();
    headers.delete("content-encoding");
  } else {
    return response;
  }
  const stamped = /<html\b[^>]*\bdata-theme=/i.test(html)
    ? html
    : html.replace(/<html\b([^>]*)>/i, `<html$1 data-theme="${theme}">`);
  const themed = syncThemeSwitch(stamped, theme);
  headers.delete("content-length");
  headers.delete("etag");
  return new Response(themed, { status: response.status, statusText: response.statusText, headers });
}

const BETA_CSS = `.beta-banner{border-bottom:1px solid color-mix(in srgb,currentColor 18%,transparent);font:0.875rem/1.45 system-ui,sans-serif;padding:0.45rem 1rem;text-align:center}.beta-banner strong{font-weight:600}.beta-banner a{color:inherit;text-decoration:underline;text-underline-offset:2px;display:inline-block;padding-block:0.25rem}@media (max-width:42rem){.beta-banner{font-size:0.8125rem;line-height:1.35;padding:0.3rem 0.75rem}.beta-banner__ask{display:none}}`;

export function betaBannerHtml(returnPath: string): string {
  const page = encodeURIComponent(safeLocalNext(returnPath));
  return `<link rel="stylesheet" href="/assets/beta.css"><div class="beta-banner" role="note"><strong>Public Beta</strong> — this archive is still being audited. <span class="beta-banner__ask">Spot a blank page, scrambled table or reading error?</span> <a href="/feedback?page=${page}">Report an issue</a></div>`;
}

/** Calm Public Beta banner on every HTML page while PUBLIC_BETA_BANNER=1, stored gzip record pages included. */
export async function applyBetaBanner(response: Response, env: Env, method: string, returnPath: string): Promise<Response> {
  if (env.PUBLIC_BETA_BANNER !== "1" || method !== "GET" || !isHtmlResponse(response)) return response;
  // 204/304 and other null-body responses carry no page to put a banner in (#148 review).
  if (!response.body || response.status === 204 || response.status === 304) return response;
  const headers = new Headers(response.headers);
  const encoding = (headers.get("content-encoding") ?? "").trim().toLowerCase();
  let html: string;
  if (!encoding || encoding === "identity") {
    html = await response.text();
  } else if (encoding === "gzip" && response.body) {
    html = await new Response(response.body.pipeThrough(new DecompressionStream("gzip"))).text();
    headers.delete("content-encoding");
  } else {
    return response;
  }
  if (html.includes('class="beta-banner"') || !/<body\b[^>]*>/i.test(html)) {
    headers.delete("content-length");
    if (encoding === "gzip") headers.delete("etag");
    return new Response(html, { status: response.status, statusText: response.statusText, headers });
  }
  const out = html.replace(/<body\b[^>]*>/i, (tag) => `${tag}${betaBannerHtml(returnPath)}`);
  headers.delete("content-length");
  headers.delete("etag");
  return new Response(out, { status: response.status, statusText: response.statusText, headers });
}

/** Calm "Report an issue" link in the footer of every HTML page (Worker routes and stored gzip record pages), once the launch banner is explicitly off with PUBLIC_BETA_BANNER=0 (#152). */
export async function applyFooterFeedback(response: Response, env: Env, method: string, returnPath: string): Promise<Response> {
  if (env.PUBLIC_BETA_BANNER !== "0" || method !== "GET" || !isHtmlResponse(response)) return response;
  if (!response.body || response.status === 204 || response.status === 304) return response;
  if (returnPath === "/feedback" || returnPath.startsWith("/feedback?")) return response;
  const headers = new Headers(response.headers);
  const encoding = (headers.get("content-encoding") ?? "").trim().toLowerCase();
  let html: string;
  if (!encoding || encoding === "identity") {
    html = await response.text();
  } else if (encoding === "gzip") {
    html = await new Response(response.body.pipeThrough(new DecompressionStream("gzip"))).text();
    headers.delete("content-encoding");
  } else {
    return response;
  }
  let out = html;
  if (!html.includes('class="footer-feedback"') && html.includes("</footer>")) {
    const linkHtml = `<p class="footer-feedback"><a href="/feedback?page=${encodeURIComponent(safeLocalNext(returnPath))}">Report an issue</a></p>`;
    // Insert inside the site footer's .wrap container (targeting the last </footer>, never a
    // result-snippet <footer>) so "Report an issue" aligns cleanly with the footer layout (#188).
    const lastFooterClose = html.lastIndexOf("</footer>");
    const beforeClose = html.slice(0, lastFooterClose);
    const wrapCloseMatch = /(<\/div>\s*)$/.exec(beforeClose);
    if (wrapCloseMatch) {
      const insertAt = lastFooterClose - wrapCloseMatch[1]!.length;
      out = `${html.slice(0, insertAt)}${linkHtml}${html.slice(insertAt)}`;
    } else {
      out = `${beforeClose}${linkHtml}${html.slice(lastFooterClose)}`;
    }
  }
  headers.delete("content-length");
  headers.delete("etag");
  return new Response(out, { status: response.status, statusText: response.statusText, headers });
}

function themeSwitcherHtml(currentTheme: ThemeMode, returnPath: string): string {
  const next = encodeURIComponent(safeLocalNext(returnPath));
  const item = (mode: ThemeMode, label: string) =>
    `<a href="/theme?mode=${mode}&amp;next=${next}"${currentTheme === mode ? ' aria-current="true"' : ""}>${label}</a>`;
  return `<nav class="theme-switch" aria-label="Colour theme">${item("light", "Light")}${item("dark", "Dark")}${item("auto", "Auto")}</nav>`;
}

export interface Env {
  DB: D1Database;
  PUBLIC_OBJECTS: R2Bucket;
  SITE_TITLE: string;
  PUBLIC_BASE_URL: string;
  PUBLIC_RELEASE_ID?: string;
  PUBLIC_SERVING_MODE?: "legacy" | "compact" | "dual";
  PUBLIC_EDGE_CACHE?: string;
  COMPACT_CANDIDATE?: D1Database;
  COMPACT_RELEASE_ID?: string;
  PUBLIC_BETA_BANNER?: string;
  RESEND_API_KEY?: string;
  FEEDBACK_FROM_EMAIL?: string;
  FEEDBACK_TO_EMAIL?: string;
}

type DocumentRow = {
  asset_id: string;
  canonical_route: string;
  cleanup_status: string;
  date_closed: string | null;
  decision_maker_raw: string | null;
  description: string | null;
  document_id: string;
  has_figures: number;
  mean_ocr_confidence: number | null;
  needs_vision_pass: number;
  official_pdf_url: string | null;
  official_source_url: string | null;
  catalog_permalink: string | null;
  page_count: number;
  public_status: string;
  request_number: string | null;
  sort_date: string | null;
  source_type: string | null;
  title: string;
  text_object_key?: string | null;
  updated_at: string;
};

type RecordTextPage = {
  pageNumber: number;
  rawText: string;
  displayText: string;
  transformations: string[];
  residuals: string[];
};

type SearchRow = {
  asset_id: string;
  canonical_route: string;
  chunk_id: string;
  chunk_route?: string | null;
  confidence_bucket: string;
  document_id: string;
  needs_vision_pass: number;
  page_id: string | null;
  public_warning: string;
  route: string;
  snippet: string | null;
  text_source: string | null;
  title: string | null;
  review_status: string | null;
  provenance_json: string | null;
  model_run_id: string | null;
  model_provider: string | null;
  model_name: string | null;
};

type PageRow = {
  canonical_anchor: string | null;
  cleanup_status: string | null;
  has_figure: number | null;
  needs_vision_pass: number | null;
  ocr_quality: string | null;
  page_id: string;
  page_number: number;
  page_type: string | null;
  public_warning: string | null;
};

type RegionRepresentationRow = {
  artifact_kind: string | null;
  confidence: number | null;
  page_number: number | null;
  region_id: string;
  region_representation_id: string;
  representation_mode: string | null;
  representation_status: string | null;
  source_model_run_id: string | null;
  source_model_provider: string | null;
  source_model_name: string | null;
  source_prompt_version: string | null;
  source_tool_name: string | null;
  source_tool_version: string | null;
  source_image_object_id: string | null;
  provenance_json: string | null;
  title: string | null;
};

type TableArtifactRow = {
  table_artifact_id: string;
  region_representation_id: string | null;
  title: string | null;
  table_kind: string | null;
  page_number: number | null;
};

type TableColumnRow = {
  table_artifact_id: string;
  column_index: number;
  header_text: string | null;
};

type TableCellRow = {
  table_artifact_id: string;
  row_index: number;
  column_index: number;
  cell_text: string | null;
  normalized_value: string | null;
  value_type: string | null;
  is_redacted: number;
  is_missing: number;
  provenance_json: string | null;
};

type TableRowRow = {
  table_artifact_id: string;
  row_index: number;
  row_role: string | null;
  label_text: string | null;
};

type ChartArtifactRow = {
  chart_artifact_id: string;
  region_representation_id: string | null;
  title: string | null;
  chart_type: string | null;
  page_number: number | null;
  provenance_json: string | null;
};

type ChartAxisRow = {
  chart_artifact_id: string;
  axis_role: string;
  label: string | null;
  unit: string | null;
  scale_type: string;
  min_value: string | null;
  max_value: string | null;
};

type ChartSeriesRow = {
  chart_artifact_id: string;
  chart_series_id: string;
  series_index: number;
  label: string | null;
  chart_type: string;
  color: string | null;
  unit: string | null;
};

type ChartDatapointRow = {
  chart_artifact_id: string;
  chart_series_id: string | null;
  datapoint_index: number;
  category_label: string | null;
  x_value: string | null;
  y_value: string | null;
  value_text: string | null;
  value_numeric: number | null;
  is_estimated: number;
  is_redacted: number;
  provenance_json: string | null;
};

type DiagramArtifactRow = {
  diagram_artifact_id: string;
  region_representation_id: string | null;
  title: string | null;
  diagram_type: string | null;
  page_number: number | null;
};

type DiagramNodeRow = {
  diagram_artifact_id: string;
  label: string | null;
  node_key: string | null;
  node_status: string | null;
  role: string | null;
};

type DiagramEdgeRow = {
  diagram_artifact_id: string;
  from_node_key: string | null;
  to_node_key: string | null;
  relation_type: string | null;
};

type VisualEvidenceCropRow = {
  visual_evidence_crop_id: string;
  page_number: number;
  crop_kind: string;
  source_bbox_json: string | null;
  source_image_object_id: string | null;
  crop_object_id: string | null;
  avif_object_id: string | null;
  webp_object_id: string | null;
  alt_text: string | null;
  description: string | null;
  confidence: number | null;
};

type SiteExportRow = {
  content_type: string | null;
  object_key: string;
  route: string;
};

type StaticExportRoute = {
  contentType: string;
  objectKey: string;
};

const JSON_HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "public, max-age=60"
};

const NO_STORE_JSON_HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "no-store"
};

const HTML_HEADERS = {
  "content-type": "text/html; charset=utf-8",
  "cache-control": "public, max-age=300"
};

const STATIC_EXPORT_TYPES = ["sitemap", "llms_txt", "robots_txt", "chunk_index", "facet_snapshot"];

const STATIC_EXPORT_ROUTES: Record<string, StaticExportRoute> = {
  "/llms.txt": {
    objectKey: "exports/llms.txt",
    contentType: "text/plain; charset=utf-8"
  },
  "/records/chunks.jsonl": {
    objectKey: "exports/chunk-index.jsonl",
    contentType: "application/x-ndjson"
  },
  "/records/facets.json": {
    objectKey: "exports/facet-counts.json",
    contentType: "application/json; charset=utf-8"
  },
  "/robots.txt": {
    objectKey: "exports/robots.txt",
    contentType: "text/plain; charset=utf-8"
  },
  "/sitemap-records-0001.xml": {
    objectKey: "exports/sitemaps/records-0001.xml",
    contentType: "application/xml; charset=utf-8"
  },
  "/sitemap.xml": {
    objectKey: "exports/sitemap.xml",
    contentType: "application/xml; charset=utf-8"
  }
};

function publicRobotsTxt(baseUrl: string): string {
  const origin = baseUrl.replace(/\/+$/, "");
  return [
    "# AI Search & Citation Crawlers (allowed on cached public pages, /llms.txt, and /sitemap.xml)",
    "User-agent: OAI-SearchBot",
    "Allow: /",
    "Disallow: /api/search",
    "Disallow: /records?*",
    "",
    "User-agent: ChatGPT-User",
    "Allow: /",
    "Disallow: /api/search",
    "Disallow: /records?*",
    "",
    "User-agent: Claude-SearchBot",
    "Allow: /",
    "Disallow: /api/search",
    "Disallow: /records?*",
    "",
    "User-agent: Claude-User",
    "Allow: /",
    "Disallow: /api/search",
    "Disallow: /records?*",
    "",
    "User-agent: PerplexityBot",
    "Allow: /",
    "Disallow: /api/search",
    "Disallow: /records?*",
    "",
    "# Bulk unpolite training scrapers",
    "User-agent: Bytespider",
    "Disallow: /",
    "",
    "User-agent: CCBot",
    "Disallow: /",
    "",
    "User-agent: Amazonbot",
    "Disallow: /",
    "",
    "User-agent: Meta-ExternalAgent",
    "Disallow: /",
    "",
    "User-agent: *",
    "Allow: /",
    "Disallow: /api/search",
    "Disallow: /records?*",
    "Disallow: /theme",
    "",
    `# AI & research index: ${origin}/llms.txt`,
    `# Bulk tables pack: ${origin}/datasets/download/all-clean.zip`,
    `Sitemap: ${origin}/sitemap.xml`,
    "",
  ].join("\n");
}

function publicLlmsTxt(baseUrl: string): string {
  const origin = baseUrl.replace(/\/+$/, "");
  return [
    "# Nova Scotia FOIPOP Records (foipop.com)",
    "",
    "> Public research archive of 6,392 Nova Scotia Freedom of Information and Protection of Privacy (FOIPOP) releases (259,637 pages, 2018-2026), with 16,508 extracted CSV data tables, 752 verified redaction-safe visual plates, and a province-wide Transparency & Redaction Observatory.",
    "",
    "## Citation & Verification",
    "- Every record is a research copy, not the official government source.",
    "- Always cite and verify against the linked official Nova Scotia PDF (`official_pdf_url`).",
    "",
    "## Key Public Hubs (edge-cached)",
    `- [Search & Browse Releases](${origin}/): 6,392 Nova Scotia FOIPOP releases with full-text search, redaction markers, and Related Releases.`,
    `- [Transparency Observatory](${origin}/transparency): Redaction rates by Nova Scotia Premier/administration (McNeil, Rankin, Houston Term 1 & 2), year, grouped portfolio lineage, 49 cabinet ministers, and statutory exemptions.`,
    `- [Transparency JSON API](${origin}/api/transparency): Structured JSON for all yearly, administration, portfolio, department, and minister slices.`,
    `- [Transparency CSV Exports](${origin}/transparency/by-minister.csv): Also available at /transparency/by-department.csv, /transparency/by-year.csv, and /transparency/by-exemption.csv.`,
    `- [Data Tables & Spreadsheets](${origin}/datasets): 16,508 extracted tables filterable by topic (Budgets, Housing, Environment, Health, Highways, Education, Justice) with CSV/JSON downloads.`,
    `- [Bulk Clean Tables ZIP](${origin}/datasets/download/all-clean.zip): Download all 10,417 clean CSV tables plus INDEX.csv in a single request instead of crawling individual table pages.`,
    `- [Maps, Drawings & Photos](${origin}/visuals): 752 verified redaction-safe AVIF visual plates.`,
    `- [Record Sitemap](${origin}/sitemap.xml): Complete list of all 6,392 canonical /records/<id> URLs.`,
    "",
    "## Per-Record Formats",
    `- \`${origin}/records/<id>\`: Structured HTML reader (tables, email chains, lists, headings, inline visual plates, redaction boxes).`,
    `- \`${origin}/records/<id>.txt\`: Plain text export.`,
    `- \`${origin}/records/<id>.json\`: Structured record JSON with provenance and quality metadata.`,
    "",
    "## Developers",
    `- [Developer guide](${origin}/developers): curl, Python, JavaScript and MCP examples.`,
    `- Search JSON: \`${origin}/api/search?q=hospital&limit=5\` (newest first; filters in OpenAPI).`,
    `- [OpenAPI 3.1](${origin}/openapi.json): every public JSON/CSV/text route.`,
    `- MCP server: \`${origin}/mcp\` (Streamable HTTP, stateless, read-only tools).`,
    "",
  ].join("\n");
}

function edgeCacheControlFor(pathname: string): string {
  if (
    pathname.startsWith("/records/") ||
    pathname.startsWith("/datasets/") ||
    pathname.startsWith("/visuals/plates/") ||
    pathname.startsWith("/transparency") ||
    pathname.startsWith("/assets/") ||
    pathname === "/sitemap.xml" ||
    pathname === "/robots.txt" ||
    pathname === "/llms.txt" ||
    pathname === "/methods" ||
    pathname === "/developers" ||
    pathname === "/openapi.json"
  ) {
    return "public, max-age=3600, s-maxage=86400";
  }
  return "public, max-age=180, s-maxage=1800";
}

/** Routes whose bytes do not change with a release: cached without reading the release pointer. */
function isReleaseIndependentPath(pathname: string, env: Env): boolean {
  if (pathname.startsWith("/assets/") || pathname === "/developers" || pathname === "/openapi.json") return true;
  // Compact generates these from config; legacy and dual read them from the release's exports.
  if (env.PUBLIC_SERVING_MODE === "compact") return pathname === "/robots.txt" || pathname === "/llms.txt";
  return (env.PUBLIC_SERVING_MODE ?? "legacy") === "legacy" && pathname === "/methods";
}

/** The release(s) D1 serves right now, read by primary key on every request (no isolate memo, so a
 * pointer switch or rollback applies to the very next one). null: unreadable, do not use the cache. */
async function activeReleaseKey(env: Env): Promise<string | null> {
  const read = async (db: D1Database) => (await db.prepare("SELECT active_release_id FROM public_release_state WHERE state_key = 1")
    .first<{ active_release_id: string }>())?.active_release_id || null;
  try {
    const active = await read(env.DB);
    if (!active || env.PUBLIC_SERVING_MODE !== "dual") return active;
    // The candidate is optional. "!" is outside the release id grammar, so the marker is never an id.
    const candidate = env.COMPACT_CANDIDATE ? await read(env.COMPACT_CANDIDATE) : null;
    return `${active}|${candidate ?? "!none"}`;
  } catch (error) {
    console.error("release pointer read failed; edge cache bypassed", errorMessage(error));
    return null;
  }
}

async function handleRoute(request: Request, env: Env, url: URL, method: string, theme: ThemeMode, returnPath: string): Promise<Response> {
  if (url.pathname === "/theme") {
    return handleThemeSwitch(url);
  }
  if (url.pathname === "/datasets" || url.pathname === "/api/datasets") {
    const { renderDatasetsPage, EXPLORE_CSS } = await import("./explore.ts");
    const res = await renderDatasetsPage(
      url,
      env,
      method,
      { css: SITE_CSS + EXPLORE_CSS, header: siteHeader("datasets", theme, returnPath), footer: SITE_FOOTER },
      url.pathname === "/api/datasets",
    );
    return applyThemeToHtmlResponse(res, theme, method);
  }
  if (url.pathname.startsWith("/datasets/download/")) {
    const { serveDatasetPack } = await import("./explore.ts");
    return serveDatasetPack(url.pathname, env, method);
  }
  if (url.pathname.startsWith("/datasets/")) {
    const { renderDatasetDetailPage, EXPLORE_CSS } = await import("./explore.ts");
    const res = await renderDatasetDetailPage(
      url.pathname,
      env,
      method,
      { css: SITE_CSS + EXPLORE_CSS, header: siteHeader("datasets", theme, returnPath), footer: SITE_FOOTER },
    );
    return applyThemeToHtmlResponse(res, theme, method);
  }
  if (url.pathname === "/assets/transparency.js") {
    const { serveTransparencyScript } = await import("./explore.ts");
    return serveTransparencyScript(method);
  }
  const tmcLogo = /^\/assets\/tmc-(lockup|stacked)(-dark)?\.svg$/.exec(url.pathname);
  if (tmcLogo) {
    const { serveTmcLogoAsset } = await import("./tmc-logo.ts");
    return serveTmcLogoAsset(Boolean(tmcLogo[2]), method, tmcLogo[1] === "stacked");
  }
  if (url.pathname === "/transparency" || url.pathname === "/api/transparency") {
    const { renderTransparencyPage, EXPLORE_CSS } = await import("./explore.ts");
    const res = await renderTransparencyPage(
      url,
      env,
      method,
      { css: SITE_CSS + EXPLORE_CSS, header: siteHeader("transparency", theme, returnPath), footer: SITE_FOOTER },
      url.pathname === "/api/transparency",
    );
    return applyThemeToHtmlResponse(res, theme, method);
  }
  if (url.pathname.startsWith("/transparency/") && url.pathname.endsWith(".csv")) {
    const { serveTransparencyCsv } = await import("./explore.ts");
    return serveTransparencyCsv(url.pathname, env, method);
  }
  if (url.pathname === "/visuals" || url.pathname === "/api/visuals") {
    const { renderVisualsPage, EXPLORE_CSS } = await import("./explore.ts");
    const res = await renderVisualsPage(
      url,
      env,
      method,
      { css: SITE_CSS + EXPLORE_CSS, header: siteHeader("visuals", theme, returnPath), footer: SITE_FOOTER },
      url.pathname === "/api/visuals",
    );
    return applyThemeToHtmlResponse(res, theme, method);
  }
  if (url.pathname.startsWith("/visuals/plates/")) {
    const { serveVisualPlateAsset } = await import("./explore.ts");
    return serveVisualPlateAsset(url.pathname, env, method);
  }

  // #122 Static developer surface, identical in every serving mode; no D1 or R2 read.
  if (url.pathname === "/assets/developers.js") {
    const { serveDevelopersScript } = await import("./developers.ts");
    return serveDevelopersScript(method);
  }
  if (url.pathname === "/developers") {
    const { developersContent } = await import("./developers.ts");
    const body = `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
  <title>For developers | ${escapeHtml(env.SITE_TITLE)}</title><style>${SITE_CSS}</style><script src="/assets/developers.js?v=20261219-w5a" defer></script></head><body>
  <a class="skip" href="#main">Skip to main content</a>${siteHeader("developers", theme, returnPath)}<main id="main" class="wrap">${developersContent(env.PUBLIC_BASE_URL || url.origin)}</main>${SITE_FOOTER}</body></html>`;
    return applyThemeToHtmlResponse(new Response(method === "HEAD" ? null : body, {
      headers: {
        ...HTML_HEADERS,
        "content-security-policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
      },
    }), theme, method);
  }
  if (url.pathname === "/openapi.json") {
    const { openApiDocument } = await import("./developers.ts");
    return new Response(method === "HEAD" ? null : JSON.stringify(openApiDocument(env.PUBLIC_BASE_URL || url.origin), null, 2), {
      headers: { "content-type": "application/json; charset=utf-8", "cache-control": "public, max-age=3600" },
    });
  }

  // Original-scan AVIFs live outside the release prefix, so the same page bytes back every
  // release (render_page_images_avif.py writes them put-if-absent). Legacy mode serves one only
  // for a published document; compact and dual check release membership in compact.ts.
  if (env.PUBLIC_SERVING_MODE !== "compact" && env.PUBLIC_SERVING_MODE !== "dual" &&
      url.pathname.startsWith("/records/") && (method === "GET" || method === "HEAD")) {
    const scan = pageScanRoute(url.pathname.slice("/records/".length));
    if (scan) {
      if (!(await getDocument(scan.assetId, env))) return json({ error: "record_not_found" }, 404, NO_STORE_JSON_HEADERS);
      return pageScanResponse(env, scan.objectKey, method);
    }
  }
  // Before the serving-mode switch so compact, dual and legacy all redirect (#152).
  if (url.pathname === "/search" || url.pathname === "/search/") {
    // Old and guessed links (#152): /search?q=… is the records list, keep every query param.
    return new Response(null, { status: 302, headers: { location: `/records${url.search}`, "cache-control": "no-store" } });
  }  if (env.PUBLIC_SERVING_MODE === "compact") {
    if (url.pathname === "/robots.txt") {
      return new Response(method === "HEAD" ? null : publicRobotsTxt(env.PUBLIC_BASE_URL || url.origin), {
        headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "public, max-age=86400" },
      });
    }
    if (url.pathname === "/llms.txt") {
      return new Response(method === "HEAD" ? null : publicLlmsTxt(env.PUBLIC_BASE_URL || url.origin), {
        headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "public, max-age=86400" },
      });
    }
    if (url.pathname === "/sitemap.xml") {
      const obj = await env.PUBLIC_OBJECTS.get("exports/sitemap.xml");
      if (!obj) {
        return json({ error: "not_found" }, 404, NO_STORE_JSON_HEADERS);
      }
      return new Response(method === "HEAD" ? null : obj.body, {
        headers: { "content-type": "application/xml; charset=utf-8", "cache-control": "public, max-age=86400" },
      });
    }
    const { compactFetch } = await import("./compact.ts");
    return applyThemeToHtmlResponse(await compactFetch(request, env), theme, method);
  }
  if (env.PUBLIC_SERVING_MODE === "dual") {
    const { dualFetch } = await import("./compact-dual.ts");
    const res = await dualFetch(request, env, (next) => handleRoute(next, { ...env, PUBLIC_SERVING_MODE: "legacy" }, new URL(next.url), next.method.toUpperCase(), theme, returnPath));
    return applyThemeToHtmlResponse(res, theme, method);
  }
  if (env.PUBLIC_SERVING_MODE && env.PUBLIC_SERVING_MODE !== "legacy") {
    return json({ error: "invalid_serving_mode" }, 503, NO_STORE_JSON_HEADERS);
  }


  if (url.pathname === "/" || url.pathname === "/records") {
    return applyThemeToHtmlResponse(await listRecords(url, env, theme, returnPath), theme, method);
  }

  if (url.pathname === "/health") {
    return health(env);
  }

  // Static explanation; no D1 or R2 read.
  if (url.pathname === "/methods") {
    return applyThemeToHtmlResponse(methodsPage(env, method, theme, returnPath), theme, method);
  }

  if (url.pathname === "/api/search") {
    return search(url, env);
  }

  if (url.pathname.startsWith("/api/records/")) {
    const recordApiPath = url.pathname.slice("/api/records/".length);
    if (recordApiPath.endsWith("/reader")) {
      return recordReaderJson(recordApiPath.slice(0, -"/reader".length), env);
    }
    return recordJson(recordApiPath, env);
  }

  const exported = await siteExportRoute(url.pathname, env, method);
  if (exported) {
    return exported;
  }

  if (url.pathname.startsWith("/records/")) {
    return recordRoute(url, env, method);
  }

  return json({ error: "not_found" }, 404, NO_STORE_JSON_HEADERS);
}

/** Machine-readable public routes: any origin may read them (no cookies, no credentials). */
export function isCorsPath(pathname: string): boolean {
  return pathname.startsWith("/api/") ||
    pathname === "/openapi.json" ||
    pathname === "/llms.txt" ||
    pathname === "/health" ||
    pathname.startsWith("/datasets/download/") ||
    /^\/(records|datasets)\/[^/]+\.(json|csv|txt)$/.test(pathname) ||
    /^\/records\/[^/]+\/(provenance|reader)\.json$/.test(pathname) ||
    pathname === "/records/facets.json" ||
    /^\/transparency\/[a-z-]+\.csv$/.test(pathname);
}

// Mirrors mcp.ts CORS_HEADERS (asserted equal in mcp.test.mjs). Kept local: index.ts has no
// static imports so the Python UI harness can load it from a data: URL; mcp.ts loads lazily.
export const MCP_CORS_HEADERS: Record<string, string> = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET, HEAD, POST, OPTIONS",
  "access-control-allow-headers": "content-type, accept, mcp-protocol-version, mcp-session-id, last-event-id",
  "access-control-expose-headers": "x-foipop-release-id, x-foipop-record-id, x-foipop-artifact-version, x-foipop-cache, mcp-protocol-version",
  "access-control-max-age": "86400",
};

function withCors(response: Response): Response {
  if (response.headers.get("access-control-allow-origin")) return response;
  try {
    // Set in place: rewrapping would drop encodeBody "manual" on pre-gzipped R2 bodies.
    for (const [key, value] of Object.entries(MCP_CORS_HEADERS)) response.headers.set(key, value);
    return response;
  } catch {
    // Immutable headers (e.g. Response.redirect / cache match): rewrap, keeping manual encoding.
    const headers = new Headers(response.headers);
    for (const [key, value] of Object.entries(MCP_CORS_HEADERS)) headers.set(key, value);
    const init: ResponseInit & { encodeBody?: "manual" } = { status: response.status, statusText: response.statusText, headers };
    if (headers.get("content-encoding")) init.encodeBody = "manual";
    return new Response(response.body, init);
  }
}

/**
 * Record reader HTML (up to ~24 MB on huge releases like 8e3x-gazk) must remain eligible for
 * Cloudflare edge Brotli/gzip compression instead of being blocked by `no-transform` (#188).
 */
function isRecordHtmlPath(pathname: string): boolean {
  return /^\/records\/[a-z0-9][a-z0-9-]{0,63}(?:\.html|\/index\.html|\/datasets\/.+)?$/i.test(pathname);
}

/**
 * Cloudflare's zone features (Web Analytics RUM beacon, JS detections) inject inline and
 * third-party scripts into HTML unless the response says `no-transform`. Our CSP blocks those
 * scripts, so every page logged two console errors (#152). Opt small Worker HTML routes out while
 * allowing Cloudflare Brotli/gzip compression on record HTML pages (#188).
 */
function withNoTransform(response: Response, pathname: string): Response {
  if (!isHtmlResponse(response)) return response;
  if (isRecordHtmlPath(pathname)) return response;
  const cacheControl = response.headers.get("cache-control") ?? "";
  if (/\bno-transform\b/i.test(cacheControl)) return response;
  const headers = new Headers(response.headers);
  headers.set("cache-control", cacheControl ? `${cacheControl}, no-transform` : "no-transform");
  const encodeBody = headers.has("content-encoding") ? "manual" : "automatic";
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers, encodeBody });
}

export default {
  async fetch(request: Request, env: Env, ctx?: ExecutionContext): Promise<Response> {
    const pathname = new URL(request.url).pathname;
    return withNoTransform(await routeRequest(request, env, ctx), pathname);
  }
};

async function routeRequest(request: Request, env: Env, ctx?: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);
    const method = request.method.toUpperCase();

    if (url.hostname === "www.foipop.com") {
      return Response.redirect(`https://foipop.com${url.pathname}${url.search}`, 301);
    }

    if (url.pathname === "/feedback" || url.pathname === "/api/feedback") {
      // Report-an-issue form and JSON endpoint (#148): never edge-cached, accepts POST.
      const theme = parseThemeCookie(request);
      const returnPath = `${url.pathname}${url.search}`;
      const { handleFeedback } = await import("./feedback.ts");
      const res = await handleFeedback(request, env, { css: SITE_CSS, header: siteHeader("", theme, returnPath), footer: SITE_FOOTER, theme }, ctx);
      return applyBetaBanner(res, env, method, returnPath);
    }

    if (url.pathname === "/mcp") {
      try {
        const dispatch = (pathAndQuery: string) => {
          // Tools only build "/..." paths; refuse anything that could rebase onto another origin.
          if (!pathAndQuery.startsWith("/") || pathAndQuery.startsWith("//")) throw new Error("invalid dispatch path");
          return serveGet(new Request(`${url.origin}${pathAndQuery}`, { method: "GET", headers: { "accept-encoding": "identity" } }), env, ctx);
        };
        const { handleMcp } = await import("./mcp.ts");
        return await handleMcp(request, dispatch);
      } catch (error) {
        console.error("mcp request failed", errorMessage(error));
        return json({ jsonrpc: "2.0", id: null, error: { code: -32603, message: "Internal error" } }, 500, { ...NO_STORE_JSON_HEADERS, ...MCP_CORS_HEADERS });
      }
    }

    const cors = isCorsPath(url.pathname);
    if (method === "OPTIONS" && cors) {
      return new Response(null, { status: 204, headers: MCP_CORS_HEADERS });
    }

    if (method !== "GET" && method !== "HEAD") {
      return cors
        ? json({ error: "method_not_allowed" }, 405, { ...NO_STORE_JSON_HEADERS, ...MCP_CORS_HEADERS, allow: "GET, HEAD, OPTIONS" })
        : json({ error: "method_not_allowed" }, 405, { ...NO_STORE_JSON_HEADERS, allow: "GET, HEAD" });
    }

    const response = await serveGet(request, env, ctx);
    return cors ? withCors(response) : response;
}

const FRIENDLY_ERRORS: Record<number, [string, string]> = {
  400: ["We could not read that request", "Part of the address is not in a form this site understands. Check the link, or start a new search."],
  404: ["Page not found", "There is no page at this address. The record may have a different number, or the link may be mistyped."],
};

/**
 * Browsers that hit a 400/404 get a readable HTML page with the site header (#130). API
 * paths, machine clients (no text/html in Accept) and HEAD keep the JSON error body.
 */
export function friendlyErrorPage(request: Request, url: URL, method: string, response: Response, theme: ThemeMode, returnPath: string): Response {
  const copy = FRIENDLY_ERRORS[response.status];
  if (!copy || method !== "GET") return response;
  if (/^\/(api|mcp)(\/|$)/.test(url.pathname) || /\.(json|txt|csv|zip|xml)$/i.test(url.pathname)) return response;
  if (!(request.headers.get("accept") ?? "").includes("text/html")) return response;
  if (!(response.headers.get("content-type") ?? "").includes("application/json")) return response;
  const [title, lede] = copy;
  const body = `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark"><meta name="robots" content="noindex"><title>${escapeHtml(title)} — NS-FOI</title><style>${SITE_CSS}</style></head><body>` +
    `<a class="skip" href="#main">Skip to main content</a>${siteHeader("", theme, returnPath)}<main id="main" class="wrap prose"><h1>${escapeHtml(title)}</h1><p>${escapeHtml(lede)}</p>` +
    `<form class="search-form" action="/records" method="get" role="search"><label for="err-q">Search the records</label><div class="search-row"><input id="err-q" name="q" type="search"><button type="submit">Search</button></div></form>` +
    `<p><a href="/records">Browse all records</a> · <a href="/">Home</a></p></main>${SITE_FOOTER}</body></html>`;
  response.body?.cancel().catch(() => {});
  return new Response(body, { status: response.status, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff" } });
}

async function serveGet(request: Request, env: Env, ctx?: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);
    const method = request.method.toUpperCase();

    const theme = parseThemeCookie(request);
    const returnPath = `${url.pathname}${url.search}`;
    const canEdgeCache =
      env.PUBLIC_EDGE_CACHE === "1" &&
      method === "GET" &&
      theme === "auto" &&
      url.pathname !== "/health" &&
      url.pathname !== "/theme" &&
      // The page would echo these key fields in its links, so a caller could fill another URL's entry.
      !["__cv", "__rel", "__active", "__beta"].some((name) => url.searchParams.has(name)) &&
      typeof caches !== "undefined" &&
      Boolean((caches as unknown as { default?: Cache }).default);

    try {
      const releaseBound = canEdgeCache && !isReleaseIndependentPath(url.pathname, env);
      const activeKey = releaseBound ? await activeReleaseKey(env) : null;
      const edgeCache = canEdgeCache && (!releaseBound || activeKey) ? (caches as unknown as { default: Cache }).default : null;
      const cacheKey = edgeCache ? (() => {
        const keyUrl = new URL(url.href);
        // Bump __cv whenever Worker-rendered HTML changes for the same release (#152).
        // 20261212-p0search: search results, counts and facets changed with #173.
        // 20261214-wave4: quoted phrase search, duplicate-copy labels (#177).
        // 20261219-w5a: footer/nav/developers/datasets/records/transparency polish + record compression (#188).
        // 20261219-w5d: Wave 5 unified release (6,415 records: #177 + W5-A/B/C + #183; PUBLIC_BETA_BANNER=0).
        // 20261219-w51a: Wave 5.1-A /datasets honesty + row visibility + H1 filters & /visuals chips + framing (#188).
        // 20261219-w51c: Wave 5.1 additive successor release (W5.1-A reader/explore + W5.1-B v4 verdicts; #188).
        // 20261222-labels: record text served as stored; retired warning values renamed in metadata.
        keyUrl.searchParams.set("__cv", "20261222-labels");
        // A release cutover must not keep serving the previous release's cached pages (#120).
        keyUrl.searchParams.set("__rel", env.PUBLIC_RELEASE_ID ?? "");
        // Releases also switch through the D1 pointer with no deploy.
        if (activeKey) keyUrl.searchParams.set("__active", activeKey);
        keyUrl.searchParams.set("__beta", env.PUBLIC_BETA_BANNER === "1" ? "1" : "0");
        return new Request(keyUrl.href, { method: "GET" });
      })() : null;
      if (edgeCache && cacheKey) {
        const cached = await edgeCache.match(cacheKey);
        if (cached) {
          const hitHeaders = new Headers(cached.headers);
          hitHeaders.set("x-foipop-cache", "HIT");
          return browserHtmlHeaders(new Response(cached.body, { status: cached.status, statusText: cached.statusText, headers: hitHeaders }), theme);
        }
      }

      // Anti-spam: every text output (HTML, TXT, JSON, CSV, MCP via dispatch) leaves with
      // emails shortened to C***@n***.ca (#131). Loaded lazily; D1 and R2 stay unmasked.
      // The Python UI harness evaluates this file alone from a data: URL, where a sibling
      // module cannot resolve; only there does output pass through unmasked. A deployed
      // bundle always resolves it, and any other import failure still fails the request.
      const { maskResponse, maskRequest } = await import("./email-mask.ts").catch((error: unknown) => {
        if ((import.meta as { url?: string }).url?.startsWith("data:")) return { maskResponse: async (r: Response) => r, maskRequest: (r: Request) => r };
        throw error;
      });
      if (url.pathname === "/assets/beta.css") {
        return new Response(method === "HEAD" ? null : BETA_CSS, {
          headers: { "content-type": "text/css; charset=utf-8", "cache-control": "public, max-age=3600", "x-content-type-options": "nosniff" },
        });
      }
      // Footer and banner injection change the bytes, so stored ETags describe the un-injected bytes: never let them revalidate to a 304.
      let routedRequest = maskRequest(request);
      if ((env.PUBLIC_BETA_BANNER === "1" || env.PUBLIC_BETA_BANNER === "0") && routedRequest.headers.has("if-none-match")) {
        const stripped = new Headers(routedRequest.headers);
        stripped.delete("if-none-match");
        routedRequest = new Request(routedRequest, { headers: stripped });
      }
      const routed = friendlyErrorPage(request, url, method, await handleRoute(routedRequest, env, url, method, theme, returnPath), theme, returnPath);
      const response = await maskResponse(await applyFooterFeedback(await applyBetaBanner(routed, env, method, returnPath), env, method, returnPath), method);
      // A route that says no-store or private is never stored, and neither is a page built while the
      // pointer moved: a later rollback to the key's release would serve the other release's page.
      if (edgeCache && cacheKey && response.status === 200 && !response.headers.has("set-cookie") &&
          !/\b(no-store|private)\b/i.test(response.headers.get("cache-control") ?? "") &&
          (!releaseBound || await activeReleaseKey(env) === activeKey)) {
        const headers = new Headers(response.headers);
        headers.set("cache-control", edgeCacheControlFor(url.pathname));
        headers.set("x-foipop-cache", "MISS");
        const cacheable = new Response(response.body, { status: response.status, statusText: response.statusText, headers });
        const storePromise = edgeCache.put(cacheKey, cacheable.clone());
        if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(storePromise);
        else await storePromise;
        return browserHtmlHeaders(cacheable, theme);
      }
      return browserHtmlHeaders(response, theme);
    } catch (error) {
      console.error("request failed", errorMessage(error));
      return json({ error: "internal_error" }, 500, NO_STORE_JSON_HEADERS);
    }
}

async function health(env: Env): Promise<Response> {
  const row = await env.DB.prepare("SELECT schema_value FROM site_schema_info WHERE schema_key = ?")
    .bind("public_d1_schema_version")
    .first<{ schema_value: string }>();
  const readiness = await releaseReadiness(env);
  return json({
    ok: readiness.ok,
    schemaVersion: row?.schema_value ?? null,
    release: readiness
  }, readiness.ok ? 200 : 503, NO_STORE_JSON_HEADERS);
}

type ReleaseReadiness = {
  ok: boolean;
  configuredReleaseId: string | null;
  activeReleaseId: string | null;
  reason?: string;
};

type ReleaseReadinessRow = {
  active_release_id: string;
  activation_receipt_id: string;
  release_id: string;
  status: string;
  sealed_payload_sha256: string;
  manifest_sha256: string;
  manifest_json: string;
  receipt_release_id: string;
  receipt_sealed_payload_sha256: string;
};

type ReleaseSentinel = {
  canonical_database_sha256: string;
  manifest_sha256: string;
  release_id: string;
  schema_sha256: string;
  sealed_payload_sha256: string;
};

function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return `{${Object.keys(record).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

// Releases published before migrations/0001 still carry the retired quote-safety pipeline
// fields. They are cleaned from pipeline metadata only; record text is never rewritten.
const RETIRED_PUBLIC_KEYS = new Set([
  "quote_safe", "quote_safety", "quote_safe_page_count", "quote_safe_fraction",
  "ocr_not_quote_safe", "ai_assisted_not_quote_safe"
]);
const PIPELINE_METADATA_FIELDS = new Set([
  "public_warning", "warning", "warnings", "export_warnings", "flags", "warning_flags",
  "provenance_json", "metadata_json", "metrics_json", "evidence_json",
  "reasons_json", "vision_reasons_json", "quality_json"
]);

/** A FOIPOP request number as the catalogue prints it (`2025-02947-SNS`); kept beside
 * requestNumberLike() in compact-search.ts because this module takes no top-level imports of
 * sibling modules (the Python UI harnesses evaluate it alone). */
function looksLikeRequestNumber(value: string | null | undefined): boolean {
  const v = (value ?? "").trim();
  return v.length > 0 && v.length <= 30 && !/\s/.test(v) && /\d/.test(v) && /^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(v);
}

function sanitizeMetadataText(value: string): string {
  return value
    .replace(/\s*\|\s*(?:(?:ocr_)?(?:not_)?quote_safe(?:ty)?)=(?:true|false|0|1)/gi, "")
    .replace(/(?:(?:ocr|ai_assisted)_)?(?:not_)?quote_safe(?:ty)?/gi, "extraction_uncertainty");
}

/** Translates retired `public_warning` facet values and adds together the rows that then match.
 * Returns `rows` itself when nothing needs cleaning. */
function sanitizeWarningFacets(rows: unknown[]): unknown[] {
  const merged = new Map<string, { result_count: number }>();
  const out: unknown[] = [];
  let changed = false;
  for (const row of rows) {
    const facet = row as { facet_name?: unknown; facet_value?: unknown; route_scope?: unknown; result_count: number } | null;
    if (facet?.facet_name !== "public_warning" || typeof facet.facet_value !== "string") {
      out.push(row);
      continue;
    }
    const value = sanitizeMetadataText(facet.facet_value);
    changed ||= value !== facet.facet_value;
    const key = JSON.stringify([facet.route_scope, value]);
    const seen = merged.get(key);
    if (seen) {
      seen.result_count += facet.result_count;
      continue;
    }
    const copy = { ...facet, facet_value: value };
    merged.set(key, copy);
    out.push(copy);
  }
  return changed ? out : rows;
}

/** Returns `value` itself when nothing needs cleaning. `field` is the key that holds it:
 * strings are only translated (or parsed, for *_json) under a pipeline metadata field. */
function sanitizePublicValue(value: unknown, field = ""): unknown {
  if (Array.isArray(value)) {
    const items = value.map((item) => sanitizePublicValue(item, field));
    const cleaned = items.some((item, index) => item !== value[index]) ? items : value;
    return field === "facets" ? sanitizeWarningFacets(cleaned) : cleaned;
  }
  if (value && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    const kept = entries
      .filter(([key]) => !RETIRED_PUBLIC_KEYS.has(key))
      .map(([key, item]) => [key, sanitizePublicValue(item, key)] as const);
    const changed = kept.length !== entries.length || kept.some(([key, item]) => item !== (value as Record<string, unknown>)[key]);
    return changed ? Object.fromEntries(kept) : value;
  }
  // raw_json can hold table cells copied from the record: only its retired field names are cleaned.
  if (typeof value === "string" && field === "raw_json") return sanitizeJsonText(value);
  if (typeof value === "string" && PIPELINE_METADATA_FIELDS.has(field)) {
    return field.endsWith("_json") && /^\s*[\[{]/.test(value) ? sanitizeJsonText(value, undefined, field) : sanitizeMetadataText(value);
  }
  return value;
}

/** Cleans one JSON document or JSONL line. Unchanged or unparseable input comes back as is. */
function sanitizeJsonText(text: string, indent?: number, field = ""): string {
  try {
    const parsed: unknown = JSON.parse(text);
    const cleaned = sanitizePublicValue(parsed, field);
    return cleaned === parsed ? text : JSON.stringify(cleaned, null, indent);
  } catch {
    return text;
  }
}

async function sha256Text(value: string): Promise<string> {
  const bytes = new TextEncoder().encode(value);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

async function releaseReadiness(env: Env): Promise<ReleaseReadiness> {
  const configuredReleaseId = env.PUBLIC_RELEASE_ID?.trim() || null;
  if (!configuredReleaseId) {
    return { ok: false, configuredReleaseId: null, activeReleaseId: null, reason: "worker_release_id_unconfigured" };
  }
  const state = await env.DB.prepare(
    `SELECT s.active_release_id, s.activation_receipt_id,
            r.release_id, r.status, r.sealed_payload_sha256, r.manifest_sha256, r.manifest_json,
            receipt.release_id AS receipt_release_id,
            receipt.sealed_payload_sha256 AS receipt_sealed_payload_sha256
       FROM public_release_state s
       JOIN public_releases r ON r.release_id = s.active_release_id
       JOIN public_release_receipts receipt ON receipt.receipt_id = s.activation_receipt_id
      WHERE s.state_key = 1`
  ).first<ReleaseReadinessRow>();
  const activeReleaseId = state?.active_release_id ?? null;
  if (activeReleaseId !== configuredReleaseId) {
    return { ok: false, configuredReleaseId, activeReleaseId, reason: "worker_d1_release_mismatch" };
  }
  if (!state || state.release_id !== configuredReleaseId || state.status !== "active") {
    return { ok: false, configuredReleaseId, activeReleaseId, reason: "d1_active_release_invalid" };
  }
  if (state.receipt_release_id !== configuredReleaseId || state.receipt_sealed_payload_sha256 !== state.sealed_payload_sha256) {
    return { ok: false, configuredReleaseId, activeReleaseId, reason: "d1_activation_receipt_mismatch" };
  }
  let manifest: Record<string, unknown>;
  try {
    manifest = JSON.parse(state.manifest_json) as Record<string, unknown>;
  } catch {
    return { ok: false, configuredReleaseId, activeReleaseId, reason: "d1_manifest_invalid_json" };
  }
  if (canonicalJson(manifest) !== state.manifest_json) {
    return { ok: false, configuredReleaseId, activeReleaseId, reason: "d1_manifest_not_canonical" };
  }
  const { manifest_sha256: declaredManifestSha256, ...manifestWithoutDigest } = manifest;
  if (
    manifest.manifest_version !== "1.2" ||
    manifest.release_id !== configuredReleaseId ||
    manifest.sealed_payload_sha256 !== state.sealed_payload_sha256 ||
    declaredManifestSha256 !== state.manifest_sha256 ||
    await sha256Text(canonicalJson(manifestWithoutDigest)) !== state.manifest_sha256
  ) {
    return { ok: false, configuredReleaseId, activeReleaseId, reason: "d1_manifest_mismatch" };
  }
  const sentinel = await env.PUBLIC_OBJECTS.get(`releases/${configuredReleaseId}/release-sentinel.json`);
  if (!sentinel) {
    return { ok: false, configuredReleaseId, activeReleaseId, reason: "r2_release_sentinel_missing" };
  }
  const expectedSentinel: ReleaseSentinel = {
    canonical_database_sha256: String((manifest.canonical_database as Record<string, unknown>)?.sha256 ?? ""),
    manifest_sha256: state.manifest_sha256,
    release_id: configuredReleaseId,
    schema_sha256: String((manifest.schema as Record<string, unknown>)?.sha256 ?? ""),
    sealed_payload_sha256: state.sealed_payload_sha256,
  };
  const sentinelText = await sentinel.text();
  if (sentinelText !== `${canonicalJson(expectedSentinel)}\n`) {
    return { ok: false, configuredReleaseId, activeReleaseId, reason: "r2_release_sentinel_mismatch" };
  }
  return { ok: true, configuredReleaseId, activeReleaseId };
}

// Legacy order. `sort_date` is mostly MM/DD/YYYY text (a few ISO), so the raw column is
// not chronological. SORT_DATE_KEY turns it into yyyy-mm-dd and leaves anything else NULL
// (sorted last). It must stay byte-identical to the expression in
// schema/migrations/2026-10-13_public_d1_documents_sort_key_indexes.sql and schema/public_d1.sql:
// idx_documents_sort_key_desc / _asc only serve ORDER BY terms that match it, and without
// them every page reads all documents and their chunk probes (review-discovery P1-1).
// discovery-contract.test.mjs checks both the text and the query plan.
const SORT_DATE_KEY = "(CASE WHEN sort_date GLOB '[0-9][0-9]/[0-9][0-9]/[0-9][0-9][0-9][0-9]*' THEN substr(sort_date,7,4)||'-'||substr(sort_date,1,2)||'-'||substr(sort_date,4,2) WHEN sort_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' THEN substr(sort_date,1,10) END)";
// Workers treat named exports as entrypoints, so shared strings are exposed as functions.
export function sortDateKey(): string { return SORT_DATE_KEY; }
export function legacyOrder(sort: SortOrder): string {
  return `ORDER BY (${SORT_DATE_KEY} IS NULL) ASC, ${SORT_DATE_KEY} ${sort === "oldest" ? "ASC" : "DESC"}, asset_id ASC`;
}
// The passage API also orders by chunk, which no index covers; it was already a full join
// and sort before this change. Same key, qualified for the join.
function legacySearchOrder(sort: SortOrder): string {
  const key = SORT_DATE_KEY.replaceAll("sort_date", "d.sort_date");
  return `ORDER BY (${key} IS NULL) ASC, ${key} ${sort === "oldest" ? "ASC" : "DESC"}, d.document_id ASC, COALESCE(sc.chunk_index, 0) ASC`;
}

export type SortOrder = "newest" | "oldest";
export function sortOrder(value: string | null): SortOrder {
  return value === "oldest" ? "oldest" : "newest";
}

/** ISO yyyy-mm-dd for a recognised catalogue date string, else null. Never guesses. */
export function isoCatalogueDate(value: string | null): string | null {
  if (!value) return null;
  let m = /^(\d{2})\/(\d{2})\/(\d{4})/.exec(value);
  if (m) return `${m[3]}-${m[1]}-${m[2]}`;
  m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
  return m ? `${m[1]}-${m[2]}-${m[3]}` : null;
}

export function readableDate(value: string | null): string {
  const iso = isoCatalogueDate(value);
  if (!iso) return value ? escapeHtml(value) : "";
  const date = new Date(`${iso}T00:00:00Z`);
  if (!Number.isFinite(date.valueOf())) return escapeHtml(value ?? "");
  const text = new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" }).format(date);
  return `<time datetime="${iso}">${text}</time>`;
}

// Filters only the new reader can apply. The main catalogue has no such fields, so it
// says so instead of returning an unfiltered list that looks filtered.
const NEW_READER_ONLY_FILTERS: Array<[string, string]> = [
  ["public_warning", "notes about the copy"], ["ocr_quality", "reading quality"],
  ["confidence_bucket", "confidence"], ["redaction_presence", "redactions"],
  ["source_availability", "original PDF availability"], ["exemption", "exemption cited"],
  ["has_tables", "data tables"], ["has_visuals", "charts and images"]
];
export function newReaderOnlyFilters(params: URLSearchParams): string[] {
  return NEW_READER_ONLY_FILTERS.filter(([name]) => params.get(name)).map(([name]) => name);
}
function newReaderOnlyLabels(names: string[]): string {
  return NEW_READER_ONLY_FILTERS.filter(([name]) => names.includes(name)).map(([, label]) => label).join(", ");
}

type Department = { value: string; error?: string; note?: string };
// One department scope for both stores: `organization` is canonical, `decision_maker`
// the legacy alias. Conflicting values are an error in the API and a visible note in HTML.
function departmentScope(params: URLSearchParams): Department {
  const organization = (params.get("organization") ?? "").trim().slice(0, 160);
  const decision = (params.get("decision_maker") ?? "").trim().slice(0, 160);
  const value = organization || decision;
  if (organization && decision && organization !== decision) {
    return { value, error: "conflicting_organization_filter", note: `Two department filters were supplied. Showing ${value}.` };
  }
  return { value };
}

export type DateScope = { error?: string; lower?: string; upper?: string };
const ISO_DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
function validIsoDay(value: string): boolean {
  const m = ISO_DAY.exec(value);
  if (!m) return false;
  const d = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(d.valueOf()) && d.toISOString().slice(0, 10) === value;
}
/**
 * Legacy year/from/to scope as a half-open [lower, upper) range on the yyyy-mm-dd sort key.
 * Known params that are malformed or inverted are an error; unknown params are never read.
 * year, from and to compose by intersection.
 */
export function dateScope(params: URLSearchParams): DateScope {
  const year = (params.get("year") ?? "").trim();
  const from = (params.get("from") ?? "").trim();
  const to = (params.get("to") ?? "").trim();
  let lower: string | undefined;
  let upper: string | undefined;
  if (year) {
    if (!/^\d{4}$/.test(year)) return { error: "invalid_year" };
    lower = `${year}-01-01`;
    upper = `${Number(year) + 1}-01-01`.padStart(10, "0");
  }
  if (from) {
    if (!validIsoDay(from)) return { error: "invalid_from" };
    if (!lower || from > lower) lower = from;
  }
  if (to) {
    if (!validIsoDay(to)) return { error: "invalid_to" };
    const next = new Date(`${to}T00:00:00Z`);
    next.setUTCDate(next.getUTCDate() + 1);
    const exclusive = next.toISOString().slice(0, 10);
    if (!upper || exclusive < upper) upper = exclusive;
  }
  if (from && to && from > to) return { error: "inverted_date_range" };
  if (lower && upper && lower >= upper) return { error: "empty_date_range" };
  return { lower, upper };
}
/** SQL for a DateScope on the legacy sort key; `alias` qualifies sort_date for joins. */
function dateScopeSql(scope: DateScope, alias = ""): { sql: string[]; bindings: string[] } {
  if (!scope.lower && !scope.upper) return { sql: [], bindings: [] };
  const key = alias ? SORT_DATE_KEY.replaceAll("sort_date", `${alias}sort_date`) : SORT_DATE_KEY;
  const sql = [`(${key} IS NULL) = 0`];
  const bindings: string[] = [];
  if (scope.lower) { sql.push(`${key} >= ?`); bindings.push(scope.lower); }
  if (scope.upper) { sql.push(`${key} < ?`); bindings.push(scope.upper); }
  return { sql, bindings };
}

/**
 * Search syntax the site does not support. Nothing is executed as an operator; these
 * notes say how each store reads the text instead, so the result is not mistaken for a
 * phrase, prefix, exclusion or currency search.
 */
export function queryNotes(query: string): string[] {
  const notes: string[] = [];
  if (/[\p{L}\p{N}]\*|\*[\p{L}\p{N}]/u.test(query)) notes.push("wildcard");
  if (/(^|\s)-[\p{L}\p{N}]/u.test(query)) notes.push("exclusion");
  if (/(^|\s)(AND|OR|NOT)(\s|$)/.test(query)) notes.push("boolean");
  // One pair of quotes around the whole search is a phrase search in both stores when it holds
  // two or more words (#177). A quoted single word is plain, as before. Any other quote mark is
  // not a phrase: say what happens to it.
  // The same tokenization the phrase search itself uses: two or more word/number tokens.
  const pair = /^"([^"]+)"$/.exec(query.trim());
  if (pair && (pair[1]!.match(/[\p{L}\p{N}]+/gu) ?? []).length >= 2) notes.push("phrase");
  else if (!pair && query.includes('"')) notes.push("stray_quotes");
  if (/[$%#@&+]/.test(query)) notes.push("symbols");
  return notes;
}
const QUERY_NOTE_TEXT: Record<string, string> = {
  wildcard: "* is not a wildcard. The main catalogue looks for the * as typed, and the new reader ignores it.",
  exclusion: "A minus sign does not leave a word out. The new reader still looks for that word, and the main catalogue looks for the minus sign as typed.",
  boolean: "AND, OR and NOT are searched as ordinary words.",
  phrase: "The words in the quotation marks must sit next to each other, in that order. Remove the marks to find records that have each word anywhere in their text.",
  stray_quotes: "Only one pair of quotation marks around the whole search makes a phrase, like “Tim Houston”. Other quote marks are looked for as typed by the main catalogue and ignored by the new reader.",
  symbols: "The new reader ignores symbols such as $ and %, so $100 also finds 100. The main catalogue looks for them as typed."
};
export function renderQueryNotes(query: string): string {
  const notes = queryNotes(query);
  if (!notes.length) return "";
  return `<div class="scope-note" role="note"><p><strong>About your search</strong></p><ul>${notes.map((n) => `<li>${QUERY_NOTE_TEXT[n]}</li>`).join("")}</ul></div>`;
}

/** What the main catalogue's search reads. Shown with every main-catalogue result set. */
const LEGACY_SEARCH_SCOPE = "metadata_and_snippets";
const LEGACY_SCOPE_NOTE = `<p class="filter-note scope-coverage">The main catalogue searches titles, request descriptions, request numbers and short text summaries. It does not search the full text of each document. If it finds nothing, the words may still be in a document. To search everything, <a href="/methods#full-text">download the full text</a>.</p>`;

async function listRecords(url: URL, env: Env, theme: ThemeMode = "auto", returnPath = "/"): Promise<Response> {
  const limit = boundedInteger(url.searchParams.get("limit"), 25, 1, 100);
  const offset = boundedInteger(url.searchParams.get("offset"), 0, 0, 1000000);
  const query = normalizeLiteralQuery(url.searchParams.get("q") ?? "");
  const sourceType = (url.searchParams.get("source_type") ?? "").trim().slice(0, 100);
  const sort = sortOrder(url.searchParams.get("sort"));
  // One department scope for both stores; conflicting values keep a visible note here.
  const department = departmentScope(url.searchParams);
  const decisionMaker = department.value;
  const filterNote = department.note ?? "";
  const dates = dateScope(url.searchParams);
  if (dates.error) return json({ error: dates.error }, 400, NO_STORE_JSON_HEADERS);
  const filters: string[] = [];
  const bindings: Array<string | number> = [];
  if (query) {
    filters.push(`(title LIKE ? ESCAPE '\\' OR description LIKE ? ESCAPE '\\' OR request_number LIKE ? ESCAPE '\\' OR EXISTS (
      SELECT 1 FROM search_chunks sc WHERE sc.document_id = documents.document_id AND sc.snippet LIKE ? ESCAPE '\\'
    ))`);
    const like = likePattern(query);
    bindings.push(like, like, like, like);
  }
  if (sourceType) {
    filters.push("source_type = ?");
    bindings.push(sourceType);
  }
  if (decisionMaker) {
    filters.push("decision_maker_raw = ?");
    bindings.push(decisionMaker);
  }
  const dateSql = dateScopeSql(dates);
  filters.push(...dateSql.sql);
  bindings.push(...dateSql.bindings);
  const where = filters.length ? `WHERE ${filters.join(" AND ")}` : "";
  // limit + 1 is the bounded has-more signal; no exact corpus count is issued.
  const result = await env.DB.prepare(
    `SELECT document_id, asset_id, request_number, title, description, decision_maker_raw,
            source_type, date_closed, sort_date, page_count, mean_ocr_confidence,
            has_figures, needs_vision_pass, cleanup_status, public_status, canonical_route,
            official_source_url, official_pdf_url, catalog_permalink, updated_at
       FROM documents
      ${where}
      ${legacyOrder(sort)}
      LIMIT ? OFFSET ?`
  )
    .bind(...bindings, limit + 1, offset)
    .all<DocumentRow>();
  const fetched = result.results ?? [];
  const hasMore = fetched.length > limit;
  const records = hasMore ? fetched.slice(0, limit) : fetched;

  // Separate bounded reads: one facet can no longer starve the other out of a
  // shared LIMIT. Source type is a small vocabulary; departments are larger.
  const facetQuery = async (name: string, cap: number) => (await env.DB.prepare(
    `SELECT facet_name, facet_value, SUM(result_count) AS result_count
       FROM facet_counts
      WHERE facet_name = ?
      GROUP BY facet_name, facet_value
      ORDER BY result_count DESC, facet_value
      LIMIT ?`
  ).bind(name, cap).all<{ facet_name: string; facet_value: string; result_count: number }>()).results ?? [];
  const facets = [...await facetQuery("source_type", 50), ...await facetQuery("decision_maker", 200)];
  return new Response(renderRecordList(records, facets, {
    query, sourceType, decisionMaker, filterNote, limit, offset, hasMore, sort,
    params: url.searchParams, newReaderOnly: newReaderOnlyFilters(url.searchParams), theme, returnPath
  }, env), { headers: HTML_HEADERS });
}

async function search(url: URL, env: Env): Promise<Response> {
  const rawQuery = (url.searchParams.get("q") ?? "").trim();
  const limit = boundedInteger(url.searchParams.get("limit"), 25, 1, 100);
  const offset = boundedInteger(url.searchParams.get("offset"), 0, 0, 1000000);
  const needsVision = optionalBoolean(url.searchParams.get("needs_vision"));
  const sourceType = (url.searchParams.get("source_type") ?? "").trim().slice(0, 100);
  const department = departmentScope(url.searchParams);
  const sort = sortOrder(url.searchParams.get("sort"));
  const dates = dateScope(url.searchParams);

  if (rawQuery.length > 100) {
    return json({ error: "query_too_long" }, 400, NO_STORE_JSON_HEADERS);
  }
  if (department.error) {
    return json({ error: department.error }, 400, NO_STORE_JSON_HEADERS);
  }
  if (dates.error) {
    return json({ error: dates.error }, 400, NO_STORE_JSON_HEADERS);
  }
  const query = normalizeLiteralQuery(rawQuery);
  if (!query && needsVision === null && !department.value && !sourceType && !dates.lower && !dates.upper) {
    return json({ error: "query_or_filter_required" }, 400, NO_STORE_JSON_HEADERS);
  }

  const filters: string[] = [];
  const bindings: Array<string | number> = [];

  if (query) {
    filters.push("(sc.snippet LIKE ? ESCAPE '\\' OR d.title LIKE ? ESCAPE '\\' OR d.description LIKE ? ESCAPE '\\' OR d.request_number LIKE ? ESCAPE '\\' OR d.decision_maker_raw LIKE ? ESCAPE '\\' OR d.source_type LIKE ? ESCAPE '\\')");
    const like = likePattern(query);
    bindings.push(like, like, like, like, like, like);
  }
  if (needsVision !== null) {
    filters.push("COALESCE(sc.needs_vision_pass, d.needs_vision_pass) = ?");
    bindings.push(needsVision ? 1 : 0);
  }
  // The same department and requester-type scope as the HTML catalogue, so an API
  // result set can never claim a department filter it did not apply.
  if (department.value) {
    filters.push("d.decision_maker_raw = ?");
    bindings.push(department.value);
  }
  if (sourceType) {
    filters.push("d.source_type = ?");
    bindings.push(sourceType);
  }
  const dateSql = dateScopeSql(dates, "d.");
  filters.push(...dateSql.sql);
  bindings.push(...dateSql.bindings);

  const where = filters.length > 0 ? `WHERE ${filters.join(" AND ")}` : "";
  // Published chunk fragments (`#p0009-c0009`) have no element in the rendered
  // record, which emits `#page-9`. Return a route that the renderer actually
  // renders, and keep the raw stored chunk route beside it as provenance.
  const result = await env.DB.prepare(
    `SELECT d.asset_id, d.canonical_route,
            COALESCE(sc.chunk_id, 'metadata:' || d.asset_id) AS chunk_id,
            COALESCE(sc.confidence_bucket, 'unknown') AS confidence_bucket,
            d.document_id, COALESCE(sc.needs_vision_pass, d.needs_vision_pass) AS needs_vision_pass,
            sc.page_id, COALESCE(sc.public_warning, 'none') AS public_warning,
            COALESCE(sc.route, d.canonical_route) AS chunk_route,
            CASE WHEN p.page_number IS NOT NULL
                 THEN d.canonical_route || '#page-' || p.page_number
                 ELSE COALESCE(sc.route, d.canonical_route) END AS route,
            COALESCE(sc.snippet, d.description, d.title) AS snippet,
            COALESCE(sc.title, d.title) AS title,
            d.sort_date
       FROM documents d
       LEFT JOIN search_chunks sc ON d.document_id = sc.document_id
       LEFT JOIN pages p ON p.page_id = sc.page_id
       ${where}
      ${legacySearchOrder(sort)}
      LIMIT ? OFFSET ?`
  )
    .bind(...bindings, limit + 1, offset)
    .all<SearchRow & { sort_date: string | null }>();
  const fetched = result.results ?? [];
  const hasMore = fetched.length > limit;
  const results = (hasMore ? fetched.slice(0, limit) : fetched)
    .map((row) => ({ ...row, sort_date_iso: isoCatalogueDate(row.sort_date) }));
  const pageUrl = (nextOffset: number) => {
    const params = new URLSearchParams(url.searchParams);
    params.set("offset", String(nextOffset));
    return `/api/search?${params.toString()}`;
  };

  return json({
    query,
    // One result is one matching passage (or a metadata match), not one record:
    // a record can appear many times. distinct_records_on_page counts record ids.
    result_unit: "passage",
    search_scope: LEGACY_SEARCH_SCOPE,
    // Chronological on the ISO key of sort_date; missing or unreadable dates come last.
    order: sort === "oldest" ? "date_asc" : "date_desc",
    chronological: true,
    sort,
    sort_date: "date_closed, else publication_date, else date_received (sort_date)",
    query_notes: queryNotes(rawQuery),
    unsupported_filters: newReaderOnlyFilters(url.searchParams),
    results,
    distinct_records_on_page: new Set(results.map((row) => row.asset_id)).size,
    limit,
    offset,
    has_more: hasMore,
    next_url: hasMore ? pageUrl(offset + limit) : null,
    previous_url: offset > 0 ? pageUrl(Math.max(0, offset - limit)) : null
  });
}

async function recordJson(assetId: string, env: Env): Promise<Response> {
  const cleanAssetId = normalizeAssetId(assetId);
  if (!cleanAssetId) {
    return json({ error: "bad_record_id" }, 400, NO_STORE_JSON_HEADERS);
  }

  const document = await getDocument(cleanAssetId, env);
  if (!document) {
    return json({ error: "record_not_found" }, 404, NO_STORE_JSON_HEADERS);
  }

  const pages = await env.DB.prepare(
    `SELECT page_id, page_number, canonical_anchor, page_type, ocr_quality,
            public_warning, needs_vision_pass, has_figure, cleanup_status
       FROM pages
      WHERE asset_id = ?
      ORDER BY page_number ASC
      LIMIT 5000`
  )
    .bind(cleanAssetId)
    .all();

  return json({
    document,
    pages: pages.results ?? []
  });
}

async function recordReaderJson(assetId: string, env: Env): Promise<Response> {
  const cleanAssetId = normalizeAssetId(assetId);
  if (!cleanAssetId) {
    return json({ error: "bad_record_id" }, 400, NO_STORE_JSON_HEADERS);
  }

  const document = await getDocument(cleanAssetId, env);
  if (!document) {
    return json({ error: "record_not_found" }, 404, NO_STORE_JSON_HEADERS);
  }

  const reader = await getReaderBundle(cleanAssetId, env);
  return json({
    document,
    ...reader,
    notice: nonAuthoritativeNotice(document)
  });
}

async function recordRoute(url: URL, env: Env, method: string): Promise<Response> {
  const recordPath = url.pathname.slice("/records/".length);
  const flatExport = flatRecordExport(recordPath);
  if (flatExport) {
    const document = await getDocument(flatExport.assetId, env);
    if (!document) {
      return json({ error: "record_not_found" }, 404, NO_STORE_JSON_HEADERS);
    }
    return r2Object(env, releaseObjectKey(env, flatExport.objectKey), flatExport.headers, method);
  }

  const pathParts = recordPath.split("/").filter(Boolean);
  const assetId = normalizeAssetId(pathParts[0] ?? "");
  if (!assetId) {
    return json({ error: "bad_record_id" }, 400, NO_STORE_JSON_HEADERS);
  }

  const document = await getDocument(assetId, env);
  if (!document) {
    return json({ error: "record_not_found" }, 404, NO_STORE_JSON_HEADERS);
  }

  const suffix = pathParts.slice(1).join("/");
  const objectId = pathParts.length === 3 && pathParts[1] === "objects" ? pathParts[2] : null;
  if (objectId) {
    const object = await env.DB.prepare(
      `SELECT ao.object_key, ao.content_type
         FROM artifact_objects ao
         JOIN public_release_artifacts pra ON pra.object_id = ao.object_id
         JOIN public_release_state prs ON prs.active_release_id = pra.release_id
        WHERE ao.object_id = ?
          AND (ao.object_key LIKE ? OR ao.object_key LIKE ?)
        LIMIT 1`
    )
      .bind(objectId, `records/${assetId}/%`, `releases/%/records/${assetId}/%`)
      .first<{ object_key: string; content_type: string | null }>();
    if (!object) {
      return json({ error: "record_object_not_found" }, 404, NO_STORE_JSON_HEADERS);
    }
    return r2Object(env, object.object_key, object.content_type ? { "content-type": object.content_type } : undefined, method);
  }
  if (suffix) {
    return r2Object(env, releaseObjectKey(env, `records/${assetId}/${suffix}`), undefined, method);
  }

  const reader = await getReaderBundle(assetId, env);
  const recordText = method === "HEAD" ? null : await getRecordText(document, env);
  return new Response(method === "HEAD" ? null : renderRecordFallback(document, reader, recordText, env), {
    headers: HTML_HEADERS,
    status: 200
  });
}

async function getReaderBundle(assetId: string, env: Env) {
  const pages = await env.DB.prepare(
    `SELECT page_id, page_number, canonical_anchor, page_type, ocr_quality,
            public_warning, needs_vision_pass, has_figure,
            cleanup_status
       FROM pages
      WHERE asset_id = ?
      ORDER BY page_number ASC
      LIMIT 5000`
  )
    .bind(assetId)
    .all<PageRow>();

  const spans = await env.DB.prepare(
    `SELECT d.asset_id, d.canonical_route, sc.chunk_id, sc.confidence_bucket,
            sc.document_id, sc.needs_vision_pass, sc.page_id,
            sc.public_warning, sc.route, sc.snippet,
            sc.text_source, COALESCE(sc.title, d.title) AS title,
            ptl.review_status, ptl.provenance_json, ptl.model_run_id,
            mr.provider AS model_provider, mr.model AS model_name
       FROM search_chunks sc
       JOIN documents d ON d.document_id = sc.document_id
       LEFT JOIN page_text_layers ptl ON ptl.page_text_id = sc.page_text_id
       LEFT JOIN model_runs mr ON mr.model_run_id = ptl.model_run_id
      WHERE d.asset_id = ?
      ORDER BY sc.document_id ASC, sc.chunk_index ASC
      LIMIT 200`
  )
    .bind(assetId)
    .all<SearchRow>();

  const representations = await env.DB.prepare(
    `SELECT rr.region_representation_id, rr.region_id, rr.page_number,
            rr.representation_mode, rr.artifact_kind, rr.representation_status, rr.title,
            rr.confidence, rr.source_model_run_id,
            mr.provider AS source_model_provider, mr.model AS source_model_name,
            rr.source_prompt_version, rr.source_tool_name, rr.source_tool_version,
            rr.source_image_object_id, rr.provenance_json
       FROM region_representations rr
       LEFT JOIN model_runs mr ON mr.model_run_id = rr.source_model_run_id
      WHERE rr.asset_id = ?
      ORDER BY page_number ASC, region_representation_id ASC
      LIMIT 200`
  )
    .bind(assetId)
    .all<RegionRepresentationRow>();

  const tables = await env.DB.prepare(
    `SELECT table_artifact_id, region_representation_id, title, table_kind,
            page_number
       FROM table_artifacts
      WHERE asset_id = ?
      ORDER BY page_number ASC, table_artifact_id ASC
      LIMIT 100`
  )
    .bind(assetId)
    .all<TableArtifactRow>();

  const tableIds = (tables.results ?? []).map((table) => table.table_artifact_id);
  const tableColumns = tableIds.length > 0 ? await tableScopedRows<TableColumnRow>(
    env,
    `SELECT table_artifact_id, column_index, header_text
       FROM table_columns
      WHERE table_artifact_id IN (${placeholders(tableIds.length)})
      ORDER BY table_artifact_id ASC, column_index ASC`,
    tableIds
  ) : [];
  const tableCells = tableIds.length > 0 ? await tableScopedRows<TableCellRow>(
    env,
    `SELECT table_artifact_id, row_index, column_index, cell_text,
            normalized_value, value_type, is_redacted, is_missing, provenance_json
       FROM table_cells
      WHERE table_artifact_id IN (${placeholders(tableIds.length)})
      ORDER BY table_artifact_id ASC, row_index ASC, column_index ASC`,
    tableIds
  ) : [];
  const tableRows = tableIds.length > 0 ? await tableScopedRows<TableRowRow>(
    env,
    `SELECT table_artifact_id, row_index, row_role, label_text
       FROM table_rows
      WHERE table_artifact_id IN (${placeholders(tableIds.length)})
      ORDER BY table_artifact_id ASC, row_index ASC`,
    tableIds
  ) : [];

  const charts = await env.DB.prepare(
    `SELECT chart_artifact_id, region_representation_id, title, chart_type,
            page_number, provenance_json
       FROM chart_artifacts
      WHERE asset_id = ?
      ORDER BY page_number ASC, chart_artifact_id ASC
      LIMIT 100`
  )
    .bind(assetId)
    .all<ChartArtifactRow>();

  const chartIds = (charts.results ?? []).map((chart) => chart.chart_artifact_id);
  const chartAxes = chartIds.length > 0 ? await tableScopedRows<ChartAxisRow>(
    env,
    `SELECT chart_artifact_id, axis_role, label, unit, scale_type, min_value, max_value
       FROM chart_axes
      WHERE chart_artifact_id IN (${placeholders(chartIds.length)})
      ORDER BY chart_artifact_id ASC, axis_role ASC`,
    chartIds
  ) : [];
  const chartSeries = chartIds.length > 0 ? await tableScopedRows<ChartSeriesRow>(
    env,
    `SELECT chart_artifact_id, chart_series_id, series_index, label, chart_type, color, unit
       FROM chart_series
      WHERE chart_artifact_id IN (${placeholders(chartIds.length)})
      ORDER BY chart_artifact_id ASC, series_index ASC`,
    chartIds
  ) : [];
  const chartDatapoints = chartIds.length > 0 ? await tableScopedRows<ChartDatapointRow>(
    env,
    `SELECT chart_artifact_id, chart_series_id, datapoint_index, category_label,
            x_value, y_value, value_text, value_numeric, is_estimated,
            is_redacted, provenance_json
       FROM chart_datapoints
      WHERE chart_artifact_id IN (${placeholders(chartIds.length)})
      ORDER BY chart_artifact_id ASC, datapoint_index ASC`,
    chartIds
  ) : [];

  const visualCrops = await env.DB.prepare(
    `SELECT visual_evidence_crop_id, page_number, crop_kind, source_bbox_json,
            source_image_object_id, crop_object_id, avif_object_id, webp_object_id,
            alt_text, description, confidence
       FROM visual_evidence_crops
      WHERE asset_id = ?
        AND crop_kind IN ('source_region', 'optimized_region', 'visual_fallback')
      ORDER BY page_number ASC, visual_evidence_crop_id ASC
      LIMIT 200`
  )
    .bind(assetId)
    .all<VisualEvidenceCropRow>();

  const diagrams = await env.DB.prepare(
    `SELECT diagram_artifact_id, region_representation_id, title,
            diagram_type, page_number
       FROM diagram_artifacts
      WHERE asset_id = ?
      ORDER BY page_number ASC, diagram_artifact_id ASC
      LIMIT 100`
  )
    .bind(assetId)
    .all<DiagramArtifactRow>();

  const diagramIds = (diagrams.results ?? []).map((diagram) => diagram.diagram_artifact_id);
  const diagramNodes = diagramIds.length > 0 ? await tableScopedRows<DiagramNodeRow>(
    env,
    `SELECT diagram_artifact_id, node_key, label, role, node_status
       FROM diagram_nodes
      WHERE diagram_artifact_id IN (${placeholders(diagramIds.length)})
      ORDER BY diagram_artifact_id ASC, node_key ASC`,
    diagramIds
  ) : [];
  const diagramEdges = diagramIds.length > 0 ? await tableScopedRows<DiagramEdgeRow>(
    env,
    `SELECT diagram_artifact_id, from_node_key, to_node_key,
            relation_type
       FROM diagram_edges
      WHERE diagram_artifact_id IN (${placeholders(diagramIds.length)})
      ORDER BY diagram_artifact_id ASC, diagram_edge_id ASC`,
    diagramIds
  ) : [];

  return {
    pages: pages.results ?? [],
    spans: (spans.results ?? []).map(publicSpan),
    representations: representations.results ?? [],
    tables: (tables.results ?? []).map((table) => ({
      ...table,
      asset_id: assetId,
      source_image_object_id: (representations.results ?? []).find(
        (representation) => representation.region_representation_id === table.region_representation_id
      )?.source_image_object_id ?? null,
      columns: tableColumns.filter((column) => column.table_artifact_id === table.table_artifact_id),
      rows: tableRows.filter((row) => row.table_artifact_id === table.table_artifact_id),
      cells: tableCells.filter((cell) => cell.table_artifact_id === table.table_artifact_id)
    })),
    charts: (charts.results ?? []).map((chart) => ({
      ...chart,
      asset_id: assetId,
      source_image_object_id: (representations.results ?? []).find(
        (representation) => representation.region_representation_id === chart.region_representation_id
      )?.source_image_object_id ?? null,
      axes: chartAxes.filter((axis) => axis.chart_artifact_id === chart.chart_artifact_id),
      series: chartSeries.filter((series) => series.chart_artifact_id === chart.chart_artifact_id),
      datapoints: chartDatapoints.filter((point) => point.chart_artifact_id === chart.chart_artifact_id)
    })),
    diagrams: (diagrams.results ?? []).map((diagram) => ({
      ...diagram,
      asset_id: assetId,
      source_image_object_id: (representations.results ?? []).find(
        (representation) => representation.region_representation_id === diagram.region_representation_id
      )?.source_image_object_id ?? null,
      nodes: diagramNodes.filter((node) => node.diagram_artifact_id === diagram.diagram_artifact_id),
      edges: diagramEdges.filter((edge) => edge.diagram_artifact_id === diagram.diagram_artifact_id)
    })),
    visualCrops: visualCrops.results ?? []
  };
}

async function getRecordText(document: DocumentRow, env: Env): Promise<string | null> {
  if (!document.text_object_key) {
    return null;
  }
  const object = await env.PUBLIC_OBJECTS.get(document.text_object_key);
  return object ? object.text() : null;
}

async function tableScopedRows<T>(env: Env, sql: string, bindings: string[]): Promise<T[]> {
  const result = await env.DB.prepare(sql).bind(...bindings).all<T>();
  return result.results ?? [];
}

async function siteExportRoute(pathname: string, env: Env, method: string): Promise<Response | null> {
  const placeholders = STATIC_EXPORT_TYPES.map(() => "?").join(", ");
  const row = await env.DB.prepare(
    `SELECT se.route, ao.object_key, ao.content_type
       FROM site_exports se
       JOIN artifact_objects ao ON ao.object_id = se.object_id
      WHERE se.route = ?
        AND se.export_type IN (${placeholders})
      LIMIT 1`
  )
    .bind(pathname, ...STATIC_EXPORT_TYPES)
    .first<SiteExportRow>();
  if (!row) {
    const staticRoute = STATIC_EXPORT_ROUTES[pathname];
    if (!staticRoute) {
      return null;
    }
    return r2Object(env, releaseObjectKey(env, staticRoute.objectKey), { "content-type": staticRoute.contentType }, method);
  }
  return r2Object(env, row.object_key, row.content_type ? { "content-type": row.content_type } : undefined, method);
}

async function r2Object(env: Env, key: string, overrideHeaders?: Record<string, string>, method = "GET"): Promise<Response> {
  const object = await env.PUBLIC_OBJECTS.get(key);
  if (!object) {
    return json({ error: "object_not_found" }, 404, NO_STORE_JSON_HEADERS);
  }

  return objectResponse(object, overrideHeaders, key, method);
}

const PAGE_SCAN_HEADERS: Record<string, string> = {
  "content-type": "image/avif",
  // A day, not immutable: withdrawing a record must stop its scans within a day.
  "cache-control": "public, max-age=86400",
  "x-content-type-options": "nosniff",
  "x-robots-tag": "noindex",
};

export function pageScanResponse(env: Env, objectKey: string, method: string): Promise<Response> {
  return r2Object(env, objectKey, PAGE_SCAN_HEADERS, method);
}

// `/records/<asset_id>/pages/<n>.avif` → `page-images/v1/<asset_id>/p<nnnn>.avif`. Strict shape only;
// anything else falls through to the normal record routes.
export function pageScanRoute(recordPath: string): { assetId: string; objectKey: string } | null {
  const match = /^([a-z0-9][a-z0-9-]{0,63})\/pages\/([1-9][0-9]{0,4})\.avif$/.exec(recordPath);
  if (!match) return null;
  return { assetId: match[1], objectKey: `page-images/v1/${match[1]}/p${match[2].padStart(4, "0")}.avif` };
}

function releaseObjectKey(env: Env, logicalKey: string): string {
  const releaseId = env.PUBLIC_RELEASE_ID?.trim();
  return releaseId ? `releases/${releaseId}/${logicalKey.replace(/^\/+/, "")}` : logicalKey;
}

async function getDocument(assetId: string, env: Env): Promise<DocumentRow | null> {
  return env.DB.prepare(
    `SELECT d.document_id, d.asset_id, d.request_number, d.title, d.description, d.decision_maker_raw,
            d.source_type, d.sort_date, d.date_closed, d.page_count,
            d.mean_ocr_confidence, d.has_figures, d.needs_vision_pass, d.cleanup_status,
            d.public_status, d.canonical_route, d.official_source_url, d.official_pdf_url,
            d.catalog_permalink, text_object.object_key AS text_object_key,
            d.updated_at
       FROM documents d
       LEFT JOIN artifact_objects text_object ON text_object.object_id = d.text_object_id
      WHERE d.asset_id = ?`
  )
    .bind(assetId)
    .first<DocumentRow>();
}

async function objectResponse(object: R2ObjectBody, overrideHeaders?: Record<string, string>, key?: string, method = "GET"): Promise<Response> {
  const headers = new Headers(overrideHeaders);
  if (!headers.has("content-type")) {
    headers.set("content-type", object.httpMetadata?.contentType ?? contentTypeForKey(key) ?? "application/octet-stream");
  }
  if (!headers.has("cache-control")) {
    headers.set("cache-control", object.httpMetadata?.cacheControl ?? "public, max-age=3600");
  }
  const contentType = headers.get("content-type") ?? "";
  // Only JSON is cleaned here. Text formats are served as stored, even where an older export
  // wrote retired values into their labels; the exporter translates those labels.
  const jsonl = /ndjson|jsonl/i.test(contentType) || /\.jsonl$/i.test(key ?? "");
  let bytes: ArrayBuffer | null = null;
  if (jsonl || /json/i.test(contentType) || /\.json$/i.test(key ?? "")) {
    // HEAD reads the body too: its validators must match what GET would send.
    bytes = await object.arrayBuffer();
    const raw = new TextDecoder().decode(bytes);
    const body = jsonl ? raw.split("\n").map((line) => sanitizeJsonText(line)).join("\n") : sanitizeJsonText(raw, 2);
    if (body !== raw) {
      headers.delete("etag");
      headers.delete("content-length");
      return new Response(method === "HEAD" ? null : body, { headers });
    }
  }
  if (object.etag) {
    headers.set("etag", object.etag);
  }
  if (object.size !== undefined && !headers.has("content-length")) {
    headers.set("content-length", String(object.size));
  }
  return new Response(method === "HEAD" ? null : bytes ?? object.body, { headers });
}

function flatRecordExport(recordPath: string): { assetId: string; objectKey: string; headers?: Record<string, string> } | null {
  const match = /^([a-z0-9][a-z0-9-]{0,63})\.(html|md|txt|json)$/.exec(recordPath);
  if (!match) {
    return null;
  }

  const assetId = match[1];
  switch (match[2]) {
    case "html":
      return { assetId, objectKey: `records/${assetId}/index.html`, headers: HTML_HEADERS };
    case "md":
      return { assetId, objectKey: `records/${assetId}/index.md` };
    case "txt":
      return { assetId, objectKey: `records/${assetId}/text.txt` };
    case "json":
      return { assetId, objectKey: `records/${assetId}/meta.json` };
    default:
      return null;
  }
}

function contentTypeForKey(key: string | undefined): string | null {
  if (!key) {
    return null;
  }
  if (key.endsWith(".html")) {
    return "text/html; charset=utf-8";
  }
  if (key.endsWith(".md")) {
    return "text/markdown; charset=utf-8";
  }
  if (key.endsWith(".txt")) {
    return "text/plain; charset=utf-8";
  }
  if (key.endsWith(".json")) {
    return "application/json; charset=utf-8";
  }
  if (key.endsWith(".xml")) {
    return "application/xml; charset=utf-8";
  }
  return null;
}

type ReaderBundle = Awaited<ReturnType<typeof getReaderBundle>>;

function renderRecordList(
  records: DocumentRow[],
  facets: Array<{ facet_name: string; facet_value: string; result_count: number }>,
  state: { query: string; sourceType: string; decisionMaker: string; filterNote: string; limit: number; offset: number; hasMore: boolean;
    sort: SortOrder; params: URLSearchParams; newReaderOnly: string[]; theme?: ThemeMode; returnPath?: string },
  env: Env
): string {
  const facetOptions = (name: string, selected: string) => facets
    .filter((facet) => facet.facet_name === name)
    .map((facet) => `<option value="${escapeHtml(facet.facet_value)}"${facet.facet_value === selected ? " selected" : ""}>${escapeHtml(facet.facet_value)} (${facet.result_count})</option>`)
    .join("");
  const officialLink = (url: string | null, label: string) => url ? `<a class="ext" rel="nofollow" href="${escapeHtml(url)}">${label}</a>` : "";
  const items = records.map((record) => {
    // Name the date the list is sorted by: closing date when there is one, else the
    // catalogue's publication date. sort_date carries the same fallback order.
    const shown = record.date_closed ? readableDate(record.date_closed) : readableDate(record.sort_date);
    const date = record.date_closed ? `Request closed ${shown}` : record.sort_date ? `Published ${shown}` : "Date not known";
    const links = [officialLink(record.official_pdf_url, "Original PDF"), officialLink(record.official_source_url, "Government page"),
      !record.official_pdf_url && !record.official_source_url && record.catalog_permalink ? officialLink(record.catalog_permalink, "Catalogue entry") : ""].filter(Boolean).join("");
    const rawTitle = (record.title || "").trim();
    const rawDesc = (record.description || "").trim();
    const titleIsCode = !rawTitle || (looksLikeRequestNumber(record.request_number) && rawTitle === record.request_number) || rawTitle === record.asset_id;
    // Lead with the human request summary when the catalogue title is just the request code,
    // while keeping the exact request number in the scannable metadata strip.
    const headline = titleIsCode && rawDesc
      ? (rawDesc.length > 320 ? rawDesc.slice(0, 317).replace(/\s+\S*$/, "") + "…" : rawDesc)
      : (rawTitle || record.asset_id);
    const showFullDesc = !titleIsCode || rawDesc.length > 320;
    const requesterBadge = record.source_type && !/^foipop$/i.test(record.source_type)
      ? `<a class="meta-badge scope-link" href="/records?source_type=${encodeURIComponent(record.source_type)}" title="All ${escapeHtml(record.source_type)} requests">${escapeHtml(record.source_type)}</a>` : "";
    const cardYear = (isoCatalogueDate(record.date_closed || record.sort_date) ?? "").slice(0, 4);
    const yearLink = cardYear ? ` <a class="scope-link" href="/records?year=${cardYear}" title="All records from ${cardYear}">All ${cardYear}</a>` : "";
      return `<li class="result" data-record-id="${escapeHtml(record.asset_id)}"><p class="result-meta">${departmentLink(record.decision_maker_raw, "decision_maker")}<span>${date}${yearLink}</span><span class="meta-pages">${record.page_count} page${record.page_count === 1 ? "" : "s"}</span>${requesterBadge}${looksLikeRequestNumber(record.request_number) ? requestLink(record.request_number!) : ""}</p>
    <h3><a href="${escapeHtml(record.canonical_route)}">${escapeHtml(headline)}</a></h3>
    ${showFullDesc ? `<p class="result-desc">${rawDesc ? `<span class="label">What was requested:</span> ${escapeHtml(rawDesc)}` : "Record details are not written out yet. The original document is still listed here."}</p>` : ""}
    <p class="result-links">${links || "<span>No official link is recorded for this record.</span>"}</p></li>`;
  }).join("");
  // Paging keeps every parameter it was given (filters, sort and the new reader's own
  // compact_offset/compact_limit), changing only this list's offset.
  const pageHref = (nextOffset: number) => {
    const params = new URLSearchParams(state.params);
    params.delete("organization");
    if (state.decisionMaker) params.set("decision_maker", state.decisionMaker); else params.delete("decision_maker");
    params.set("limit", String(state.limit));
    params.set("offset", String(nextOffset));
    return `/records?${escapeHtml(params.toString())}#catalogue-results`;
  };
  const previous = Math.max(0, state.offset - state.limit);
  const next = state.offset + state.limit;
  const range = records.length ? `${state.offset + 1}–${state.offset + records.length}` : "0";
  const pagination = [
    state.offset > 0 ? `<a rel="prev" href="${pageHref(previous)}">Previous results</a>` : "",
    state.hasMore ? `<a rel="next" href="${pageHref(next)}">Next results</a>` : records.length ? `<span class="end-of-results">End of results</span>` : ""
  ].filter(Boolean).join(" ");
  const noMatches = state.offset > 0
    ? `<div class="empty-state"><p><strong>There are no more records after ${state.offset}.</strong> This is the end of the list.</p><p><a class="button button--quiet" href="${pageHref(0)}">Back to the first page</a></p></div>`
    : state.query
    ? `<div class="empty-state"><p><strong>No matches for “${escapeHtml(state.query)}”.</strong> Check the spelling, or try fewer or different words.</p><p><a class="button button--quiet" href="/records">Browse all records</a></p></div>`
    : `<div class="empty-state"><p><strong>No records match these filters.</strong> Try removing a filter.</p><p><a class="button button--quiet" href="/records">Browse all records</a></p></div>`;
  const filterNote = state.filterNote ? `<p class="filter-note">${escapeHtml(state.filterNote)}</p>` : "";
  const onlyNewReader = state.newReaderOnly.length
    ? `<p class="filter-note">The main catalogue cannot filter by ${escapeHtml(newReaderOnlyLabels(state.newReaderOnly))}, so its list below is not filtered by ${state.newReaderOnly.length === 1 ? "it" : "them"}.</p>`
    : "";
  const sortLabel = state.sort === "oldest" ? "oldest first" : "newest first";
  const chipHref = (drop: string[], extra: Record<string, string> = {}) => {
    const params = new URLSearchParams(state.params);
    for (const name of drop) params.delete(name);
    params.delete("offset");
    for (const [k, v] of Object.entries(extra)) params.set(k, v);
    const text = params.toString();
    return escapeHtml(text ? `/records?${text}` : "/records");
  };
  const activeChips = [
    state.decisionMaker ? [state.decisionMaker, ["organization", "decision_maker"], "department"] : null,
    state.sourceType ? [state.sourceType, ["source_type"], "requester type"] : null,
    state.params.get("year") ? [state.params.get("year") ?? "", ["year"], "year"] : null,
    state.params.get("from") ? [`from ${state.params.get("from")}`, ["from"], "start date"] : null,
    state.params.get("to") ? [`to ${state.params.get("to")}`, ["to"], "end date"] : null
  ].filter((chip): chip is [string, string[], string] => chip !== null)
    .map(([label, drop, what]) => `<a class="filter-chip filter-chip--active" href="${chipHref(drop)}" aria-label="Remove ${what} filter: ${escapeHtml(label)}">${escapeHtml(label)} <span aria-hidden="true">×</span></a>`)
    .join("");
  const activeChipRow = activeChips ? `<p class="active-filters" aria-label="Active filters">${activeChips}</p>` : "";
  const flipSort: SortOrder = state.sort === "oldest" ? "newest" : "oldest";
  const sortToggle = `<a class="scope-link" href="${chipHref([], { sort: flipSort })}" title="Show ${flipSort} first">${sortLabel}</a>`;
  const stateChips = [
    `<span class="filter-chip${state.decisionMaker ? " filter-chip--active" : ""}">${escapeHtml(state.decisionMaker || "All departments")}</span>`,
    `<span class="filter-chip${state.sourceType ? " filter-chip--active" : ""}">${escapeHtml(state.sourceType || "All requester types")}</span>`,
    `<span class="filter-chip">${escapeHtml(sortLabel)}</span>`,
  ].join("");
  const filters = `<details class="refine-wrap"><summary>Filter <span class="now">${stateChips}</span></summary><div class="refine">
    <label>Department<select name="decision_maker"><option value="">All departments</option>${facetOptions("decision_maker", state.decisionMaker)}</select></label>
    <label>Requester type<select name="source_type"><option value="">All requester types</option>${facetOptions("source_type", state.sourceType)}</select></label>
    <label>Order<select name="sort"><option value="newest"${state.sort === "newest" ? " selected" : ""}>Newest first</option><option value="oldest"${state.sort === "oldest" ? " selected" : ""}>Oldest first</option></select></label>
    <button type="submit">Update results</button></div></details>${activeChipRow}`;
  return `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
  <title>${state.query ? `Results for “${escapeHtml(state.query)}” | ` : ""}${escapeHtml(env.SITE_TITLE)}</title><style>${SITE_CSS}</style></head><body>
  <a class="skip" href="#results">Skip to results</a>${siteHeader(state.query ? "" : "search", state.theme ?? "auto", state.returnPath ?? "/")}
  <main id="main" class="wrap">${hero(state.query, filters)}
  ${renderQueryNotes(state.params.get("q") ?? "")}${filterNote}<span id="results-start"></span>
  <section class="result-section" id="catalogue-results" aria-labelledby="results"><header><h2 id="results">All records</h2>
  <p>${records.length ? `Records ${range}${state.query ? ` matching “${escapeHtml(state.query)}”` : ""} · sorted by date closed, ${sortToggle}` : "No records"}</p></header>
  ${items ? `${state.query ? LEGACY_SCOPE_NOTE : ""}${onlyNewReader}<ol class="result-list">${items}</ol>` : `${noMatches}${onlyNewReader}${state.query ? LEGACY_SCOPE_NOTE : ""}`}
  <nav class="pager" aria-label="Result pages">${pagination}</nav></section>
  </main>${SITE_FOOTER}</body></html>`;
}

/** A department name as a link to every record from that department (the raw value, no aliasing). */
export function departmentLink(raw: string | null, param: "decision_maker" | "organization", label?: string, list = "/records"): string {
  if (!raw) return "<span>Department not listed</span>";
  return `<span><a class="scope-link" href="${list}?${param}=${encodeURIComponent(raw)}" title="All records from ${escapeHtml(raw)}">${escapeHtml(label ?? raw)}</a></span>`;
}
/** A request number as a search for that number across both stores. */
export function requestLink(requestNumber: string): string {
  return `<span>Request <a class="scope-link" href="/records?q=${encodeURIComponent(requestNumber)}">${escapeHtml(requestNumber)}</a></span>`;
}

function renderRecordFallback(document: DocumentRow, reader: ReaderBundle, recordText: string | null, env: Env): string {
  const title = escapeHtml(document.title || document.asset_id);
  const description = document.description ? `<p>${escapeHtml(document.description)}</p>` : "";
  const officialLinks = renderOfficialLinks(document);
  const pageSummary = renderPageSummary(reader.pages);
  const pages = renderRecordText(recordText);
  const tables = reader.tables.map(renderTableFixture).join("");
  const charts = reader.charts.map(renderChartFixture).join("");
  const diagrams = reader.diagrams.map(renderDiagramFixture).join("");
  const visuals = reader.visualCrops.map((crop) => renderVisualCropFixture(document.asset_id, crop)).join("");

  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>${title} | ${escapeHtml(env.SITE_TITLE)}</title>
  <style>
    body { color: #1d2830; font-family: system-ui, sans-serif; line-height: 1.5; margin: 0; overflow-wrap: anywhere; }
    main { margin: 0 auto; max-width: 72rem; padding: 1.5rem; }
    a { color: #064f8c; }
    .notice { border-left: 4px solid #a15c00; background: #fff6e6; padding: 0.75rem 1rem; }
    .meta { display: flex; flex-wrap: wrap; gap: 0.35rem 1.25rem; margin: 1rem 0; padding: 0; }
    .meta div { display: flex; gap: 0.35rem; }
    .meta dt { font-weight: 600; }
    .meta dd { margin: 0; }
    .document-text { max-width: 76ch; }
    .page-jump > details > summary { cursor: pointer; display: flex; align-items: center; gap: 0.5rem; min-block-size: 2.75rem; list-style: none; font-weight: 600; }
    .page-jump > details > summary::-webkit-details-marker { display: none; }
    .page-jump > details > summary::before { content: ""; flex: none; inline-size: 0.55em; block-size: 0.55em; border-inline-end: 2px solid currentColor; border-block-end: 2px solid currentColor; rotate: -45deg; margin-inline: 0.1em 0.25em; }
    .page-jump details[open] > summary::before { rotate: 45deg; }
    @media (prefers-reduced-motion: no-preference) { .page-jump > details > summary::before { transition: rotate 120ms ease-out; } }
    .page-jump .page-nav { display: grid; grid-template-columns: repeat(auto-fill, minmax(2.75rem, 1fr)); gap: 0.25rem; list-style: none; margin: 0.5rem 0 0; padding: 0; }
    .page-jump .page-nav a { border: 1px solid #cfd8dc; border-radius: 0.25rem; display: grid; place-items: center; min-block-size: 2.75rem; text-decoration: none; font-variant-numeric: tabular-nums; }
    .document-page { border-top: 1px solid #d7dee2; margin-top: 2rem; padding-top: 1rem; }
    .page-text { margin: 0; overflow-wrap: anywhere; }
    .page-text p { margin: 0 0 1rem; }
    .page-text--layout { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; overflow-x: auto; white-space: pre-wrap; }
    .text-transformation-note { border-left: 4px solid #a15c00; background: #fff6e6; padding: 0.65rem 0.85rem; }
    .raw-extracted-text { margin-top: 1rem; }
    .raw-extracted-text pre { max-height: 28rem; overflow: auto; white-space: pre-wrap; }
    .structured-item { border: 1px solid #d7dee2; margin: 1rem 0; padding: 1rem; }
    .table-overflow { overflow-x: auto; }
    .table-overflow:focus { outline: 3px solid #064f8c; outline-offset: 3px; }
    .downloads { display: flex; flex-wrap: wrap; gap: 0.5rem 1.25rem; list-style: none; margin: 0.75rem 0; padding: 0; }
    .downloads a { min-block-size: 2.5rem; display: inline-flex; align-items: center; }
    .skip { position: absolute; left: -9999px; }
    .skip:focus { position: static; display: inline-block; background: #fff; padding: 0.5rem; outline: 3px solid #064f8c; }
    .normalized-value, .cell-type { display: block; color: #52616b; font-size: .85em; margin-top: .2rem; }
    .visual-evidence img, .chart-source img { border: 1px solid #cfd8dc; display: block; height: auto; max-width: 100%; }
    .uncertainty-note { border-left: 4px solid #b42318; background: #fff8f7; padding: 0.65rem 0.85rem; }
    .tag { background: #eef3f5; display: inline-block; font-size: 0.82rem; margin: 0.1rem 0.25rem 0.1rem 0; padding: 0.1rem 0.35rem; }
    .technical { border-top: 1px solid #d7dee2; color: #52616b; font-size: 0.9rem; margin-top: 2rem; padding-top: 1rem; }
    :focus-visible { outline: 3px solid #064f8c; outline-offset: 3px; }
    table { border-collapse: collapse; width: 100%; }
    th, td { border: 1px solid #cfd8dc; padding: 0.4rem; text-align: left; vertical-align: top; }
    .chart-svg { background: #f8fafb; border: 1px solid #cfd8dc; display: block; height: auto; max-width: 100%; }
    .chart-legend { display: flex; flex-wrap: wrap; gap: .5rem 1rem; list-style: none; padding: 0; }
    .chart-data { margin-top: 1rem; }
  </style>
</head>
<body>
  <main>
    <a class="skip" href="#record-body">Skip to document content</a>
    <nav aria-label="Record navigation"><a href="/records">All records</a> · <a href="/methods">About this site and methods</a></nav>
    <h1>${title}</h1>
    <p class="notice">${escapeHtml(nonAuthoritativeNotice(document))}</p>
    ${description}
    <dl class="meta" aria-label="Record summary">
      ${looksLikeRequestNumber(document.request_number) ? `<div><dt>Request</dt><dd><a href="/records?q=${encodeURIComponent(document.request_number!)}" title="Search for this request number">${escapeHtml(document.request_number!)}</a></dd></div>` : ""}
      <div><dt>Department</dt><dd>${document.decision_maker_raw ? `<a href="/records?decision_maker=${encodeURIComponent(document.decision_maker_raw)}" title="All records from this department">${escapeHtml(document.decision_maker_raw)}</a>` : "Not listed"}</dd></div>
      ${document.date_closed ? `<div><dt>Request closed</dt><dd>${readableDate(document.date_closed)}</dd></div>` : ""}
      <div><dt>Length</dt><dd>${document.page_count} page${document.page_count === 1 ? "" : "s"}</dd></div>
    </dl>
    ${officialLinks}
    <p class="downloads"><a href="/records/${escapeHtml(document.asset_id)}.txt">Plain text</a> <a href="/records/${escapeHtml(document.asset_id)}.json">Record details (JSON)</a></p>
    ${pageSummary}
    <section class="document-text" id="record-body" aria-labelledby="document-text">
      <h2 id="document-text">Document text</h2>
      ${pages}
    </section>
    <section aria-labelledby="structured-content">
      <h2 id="structured-content">Tables, charts, diagrams and visual evidence</h2>
      ${tables || charts || diagrams || visuals ? "" : "<p>This record has no separately reconstructed tables, charts, diagrams, or visual evidence.</p>"}
      ${tables}
      ${charts}
      ${diagrams}
      ${visuals}
    </section>
    <details class="technical"><summary>Technical data for researchers and software</summary>
      <p><a href="/api/records/${escapeHtml(document.asset_id)}">Record metadata (JSON)</a> · <a href="/api/records/${escapeHtml(document.asset_id)}/reader">Extracted structure and provenance (JSON)</a></p>
    </details>
  </main>
</body>
</html>`;
}

function renderOfficialLinks(document: DocumentRow): string {
  const links: string[] = [];
  if (document.official_source_url) {
    links.push(`<a rel="nofollow" href="${escapeHtml(document.official_source_url)}">Official source page</a>`);
  }
  if (document.official_pdf_url) {
    links.push(`<a rel="nofollow" href="${escapeHtml(document.official_pdf_url)}">Official PDF</a>`);
  }
  if (links.length === 0 && document.catalog_permalink) {
    links.push(`<a rel="nofollow" href="${escapeHtml(document.catalog_permalink)}">Catalog entry</a>`);
  }
  return links.length > 0
    ? `<p>${links.join(" | ")}</p>`
    : '<p class="notice">Official source link is missing from catalog metadata (metadata debt).</p>';
}

function renderPageSummary(pages: ReaderBundle["pages"]): string {
  if (pages.length === 0 || !pages.some((page) => page.public_warning && page.public_warning !== "none")) {
    return "";
  }
  return '<p class="uncertainty-note"><strong>Some extracted text may contain errors.</strong></p>';
}

function renderRecordText(recordText: string | null): string {
  const pages = parseRecordTextExport(recordText);
  if (pages.length === 0) {
    return "<p>Full extracted text is not available yet. Use the official source above while this record is being converted.</p>";
  }
  const navigation = pages.length > 1
    ? `<nav class="page-jump" aria-label="Pages in this record"><details><summary>Go to a PDF page (${pages.length} pages)</summary><ol class="page-nav">${pages.map((page) => `<li><a href="#page-${page.pageNumber}" aria-label="Page ${page.pageNumber}">${page.pageNumber}</a></li>`).join("")}</ol></details></nav>`
    : "";
  const content = pages.map((page) => `<section class="document-page" id="page-${page.pageNumber}" aria-labelledby="page-${page.pageNumber}-heading">
    <h3 id="page-${page.pageNumber}-heading">Page ${page.pageNumber}</h3>
    ${renderReadablePageText(page)}
  </section>`).join("");
  return navigation + content;
}

function parseRecordTextExport(recordText: string | null): RecordTextPage[] {
  if (!recordText) {
    return [];
  }
  const rawPages: Array<{ pageNumber: number; rawText: string }> = [];
  const marker = /^===== PAGE (\d+) \|[^\n]*=====$/gm;
  let match: RegExpExecArray | null;
  let current: { pageNumber: number; contentStart: number } | null = null;
  while ((match = marker.exec(recordText)) !== null) {
    if (current) {
      rawPages.push({
        pageNumber: current.pageNumber,
        rawText: recordText.slice(current.contentStart, match.index)
      });
    }
    current = { pageNumber: Number(match[1]), contentStart: marker.lastIndex };
  }
  if (current) {
    rawPages.push({
      pageNumber: current.pageNumber,
      rawText: recordText.slice(current.contentStart)
    });
  }
  const runningLines = findRepeatedRunningLines(rawPages);
  return rawPages.map((page) => formatRecordTextPage(page.pageNumber, page.rawText, runningLines));
}

function renderReadablePageText(page: RecordTextPage): string {
  if (page.rawText.trim().length === 0) {
    return `<p class="text-transformation-note">No extracted text was supplied for this page.</p>
      <details class="raw-extracted-text"><summary>Show exact raw extracted page text</summary><pre>${escapeHtml(page.rawText)}</pre></details>`;
  }
  const disclosure = page.transformations.length > 0
    ? `<p class="text-transformation-note"><strong>Readable display generated from extracted text.</strong> ${escapeHtml(page.transformations.join(" "))}${page.residuals.length > 0 ? ` ${escapeHtml(page.residuals.join(" "))}` : ""} This display is derived from extracted text; the exact extracted text is available below.</p>
      <details class="raw-extracted-text"><summary>Show exact raw extracted page text</summary><pre>${escapeHtml(page.rawText)}</pre></details>`
    : page.residuals.length > 0
      ? `<p class="text-transformation-note">${escapeHtml(page.residuals.join(" "))}</p>`
      : "";
  const display = page.displayText.includes("\n\n")
    ? page.displayText.split(/\n{2,}/).map((paragraph) => `<p>${escapeHtml(paragraph)}</p>`).join("")
    : `<p>${escapeHtml(page.displayText)}</p>`;
  return `${disclosure}<div class="page-text">${display}</div>`;
}

function findRepeatedRunningLines(pages: Array<{ pageNumber: number; rawText: string }>): Set<string> {
  const counts = new Map<string, number>();
  for (const page of pages) {
    const lines = page.rawText.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    const boundaryLines = new Set([...lines.slice(0, 3), ...lines.slice(-3)]);
    for (const line of boundaryLines) {
      if (/[A-Za-z]/.test(line) && line.length <= 120) {
        counts.set(line, (counts.get(line) ?? 0) + 1);
      }
    }
  }
  return new Set([...counts].filter(([, count]) => count >= 2).map(([line]) => line));
}

function formatRecordTextPage(pageNumber: number, rawText: string, runningLines: Set<string>): RecordTextPage {
  const transformations: string[] = [];
  const residuals: string[] = [];
  const lines = rawText.replace(/^\r?\n/, "").replace(/\r?\n$/, "").split(/\r?\n/);
  const retained: string[] = [];
  let removedRunningMatter = false;
  let collapsedPositioning = false;
  if (rawText !== rawText.trim()) {
    transformations.push("Leading or trailing extraction whitespace was removed from the readable display.");
  }
  for (const [lineIndex, originalLine] of lines.entries()) {
    const trimmed = originalLine.trim();
    const isBoundaryLine = lineIndex < 3 || lineIndex >= lines.length - 3;
    const isMatchingPageNumber = trimmed === String(pageNumber)
      || new RegExp(`^page\\s+0*${pageNumber}(?:\\s+of\\s+|\\s*\\/\\s*)\\d+$`, "i").test(trimmed);
    if (trimmed && isBoundaryLine && (runningLines.has(trimmed) || isMatchingPageNumber)) {
      removedRunningMatter = true;
      continue;
    }
    if (/\t| {3,}/.test(originalLine)) {
      collapsedPositioning = true;
      retained.push(trimmed.replace(/\s{2,}/g, " "));
    } else {
      retained.push(trimmed);
    }
  }
  if (removedRunningMatter) transformations.push("Repeated running headers, footers, or bare page numbers were omitted from the readable display.");
  if (collapsedPositioning) {
    transformations.push("Large positional spacing was collapsed into source-line order.");
    residuals.push("Column, table, form, and infographic reading order can remain ambiguous; reconstructed structured artifacts below are preserved separately.");
  }
  const paragraphs: string[] = [];
  let current = "";
  let joinedLines = false;
  let dehyphenated = false;
  for (const line of retained) {
    if (!line) {
      if (current) paragraphs.push(current);
      current = "";
      continue;
    }
    if (!current) {
      current = line;
      continue;
    }
    const canJoin = !collapsedPositioning && shouldJoinTextLines(current, line);
    if (canJoin) {
      if (/-$/.test(current) && /^[a-z]/.test(line)) {
        current = `${current.slice(0, -1)}${line}`;
        dehyphenated = true;
      } else {
        current = `${current} ${line}`;
      }
      joinedLines = true;
    } else {
      paragraphs.push(current);
      current = line;
    }
  }
  if (current) paragraphs.push(current);
  if (joinedLines) transformations.push("Hard line breaks that appeared to split prose were reflowed.");
  if (dehyphenated) transformations.push("Probable end-of-line word splits were joined.");
  return { pageNumber, rawText, displayText: paragraphs.join("\n\n"), transformations, residuals };
}

function shouldJoinTextLines(previous: string, next: string): boolean {
  if (!previous || !next || /[.!?;:]$/.test(previous) || /^(?:[-*•]|\d+[.)])\s/.test(next)) return false;
  if (/^[A-Z][A-Z\s]{3,}$/.test(previous) || /^[A-Z][A-Z\s]{3,}$/.test(next)) return false;
  return /^[a-z0-9("']/.test(next) || /-$/.test(previous);
}

export function renderTableFixture(table: ReaderBundle["tables"][number]): string {
  const headers = table.columns.length > 0 ? table.columns : inferredColumns(table.cells);
  const rows = table.rows.length > 0
    ? table.rows
    : groupByRow(table.cells).map((cells) => ({
      table_artifact_id: table.table_artifact_id,
      row_index: cells[0]?.row_index ?? 0,
      row_role: "body",
      label_text: null
    }));
  const headerHtml = headers.map((column) => `<th scope="col">${escapeHtml(column.header_text ?? `Column ${column.column_index + 1}`)}</th>`).join("");
  const bodyHtml = rows.map((rowRecord) => {
    const row = table.cells.filter((cell) => cell.row_index === rowRecord.row_index);
    const cells = headers.map((column) => {
      const cell = row.find((candidate) => candidate.column_index === column.column_index);
      if (!cell) return '<td data-quality="missing"><span class="unresolved-cell">Unresolved</span></td>';
      const raw = cell.cell_text ?? (cell.is_missing ? "Missing" : "");
      const normalized = cell.normalized_value && cell.normalized_value !== raw
        ? `<small class="normalized-value">Normalized: ${escapeHtml(cell.normalized_value)}</small>`
        : "";
      const flags = [cell.is_redacted ? "redacted" : "", cell.is_missing ? "missing" : ""].filter(Boolean).join(" ");
      const valueType = cell.value_type && cell.value_type !== "unknown"
        ? `<small class="cell-type">${escapeHtml(cell.value_type)}</small>`
        : "";
      return `<td${flags ? ` data-quality="${flags}"` : ""}>${escapeHtml(raw)}${normalized}${valueType}</td>`;
    }).join("");
    const rowRole = rowRecord.row_role && rowRecord.row_role !== "body"
      ? ` data-row-role="${escapeHtml(rowRecord.row_role)}"`
      : "";
    return `<tr${rowRole}>${cells}</tr>`;
  }).join("");
  return `<article class="structured-item">
    <h3>${escapeHtml(table.title ?? "Table")}</h3>
    ${renderStructuredWarning()}
    <div class="table-overflow" tabindex="0" aria-label="Scrollable table region">
    <table>
      <caption>${escapeHtml(table.title ?? "Reconstructed table")} — raw values are shown; normalized values are labelled where present.</caption>
      <thead><tr>${headerHtml}</tr></thead>
      <tbody>${bodyHtml || `<tr><td colspan="${Math.max(headers.length, 1)}">No source-bound rows available.</td></tr>`}</tbody>
    </table>
    </div>
    ${renderSourceCropLink(table.asset_id, table.source_image_object_id, "table")}
  </article>`;
}

export function renderChartFixture(chart: ReaderBundle["charts"][number]): string {
  const points = normalizedChartPoints(chart);
  const seriesNames = [...new Set(points.map((point) => point.series))];
  const categories = [...new Set(points.map((point) => point.label))];
  const numeric = points.filter((point) => point.value !== null);
  const yAxis = chart.axes.find((axis) => axis.axis_role === "y" || axis.axis_role === "value");
  const requestedMin = parseFiniteNumber(yAxis?.min_value);
  const requestedMax = parseFiniteNumber(yAxis?.max_value);
  const dataMin = numeric.length ? Math.min(...numeric.map((point) => point.value as number)) : 0;
  const dataMax = numeric.length ? Math.max(...numeric.map((point) => point.value as number)) : 1;
  let min = requestedMin ?? Math.min(0, dataMin);
  let max = requestedMax ?? Math.max(1, dataMax);
  if (max <= min) max = min + Math.max(1, Math.abs(min) * 0.1);
  const range = Math.max(1, max - min);
  const x = (label: string) => categories.length <= 1 ? 50 : (categories.indexOf(label) / (categories.length - 1)) * 100;
  const y = (value: number) => 140 - ((value - min) / range) * 120;
  const colors = ["#2f6f73", "#8a4baf", "#b42318", "#1d5f9a", "#a15c00"];
  const lineLike = ["line", "area", "scatter"].includes(chart.chart_type ?? "");
  const paths = lineLike ? seriesNames.map((series, seriesIndex) => {
    const segments: string[] = [];
    let path = "";
    for (const point of points.filter((candidate) => candidate.series === series)) {
      if (point.value === null) {
        if (path) segments.push(path);
        path = "";
        continue;
      }
      path += `${path ? " L" : "M"} ${x(point.label)} ${y(point.value)}`;
    }
    if (path) segments.push(path);
    return segments.map((segment) => `<path d="${segment}" fill="none" stroke="${colors[seriesIndex % colors.length]}" stroke-width="2" />`).join("");
  }).join("") : "";
  const marks = lineLike ? points.map((point) => {
    if (point.value === null) return "";
    const color = colors[seriesNames.indexOf(point.series) % colors.length];
    return `<circle cx="${x(point.label)}" cy="${y(point.value)}" r="3.5" fill="${color}"><title>${escapeHtml(point.label)} — ${escapeHtml(point.series)}: ${escapeHtml(point.display)} (${point.basis})</title></circle>`;
  }).join("") : "";
  const ticks = Array.from({ length: 5 }, (_, index) => min + (range * index) / 4).map((value) => {
    const yy = y(value);
    return `<line x1="0" y1="${yy}" x2="100" y2="${yy}" stroke="#d7dee2" /><text x="-3" y="${yy + 2}" text-anchor="end" font-size="4">${escapeHtml(formatChartNumber(value))}</text>`;
  }).join("");
  const labels = categories.map((label) => `<text x="${x(label)}" y="150" text-anchor="middle" font-size="4">${escapeHtml(label)}</text>`).join("");
  const legend = seriesNames.map((name, index) => `<li><span aria-hidden="true" style="color:${colors[index % colors.length]}">●</span> ${escapeHtml(name)}</li>`).join("");
  const tableRows = points.map((point) => `<tr><th scope="row">${escapeHtml(point.label)}</th><td>${escapeHtml(point.series)}</td><td>${escapeHtml(point.display)}</td><td>${point.value === null ? "" : escapeHtml(formatChartNumber(point.value))}</td><td>${point.basis}</td></tr>`).join("");
  const chartGraphic = lineLike && numeric.length > 0
    ? `<ul class="chart-legend" aria-label="Series legend">${legend}</ul>
      <svg class="chart-svg" viewBox="-30 -5 135 165" role="img" aria-labelledby="chart-${escapeHtml(chart.chart_artifact_id)}-title chart-${escapeHtml(chart.chart_artifact_id)}-summary">
        <title id="chart-${escapeHtml(chart.chart_artifact_id)}-title">${escapeHtml(chart.title ?? "Chart")}</title>
        <g aria-hidden="true">${ticks}</g>
        <line x1="0" y1="20" x2="0" y2="140" stroke="#52616b" />
        <line x1="0" y1="140" x2="100" y2="140" stroke="#52616b" />
        ${paths}${marks}<g aria-hidden="true">${labels}</g>
      </svg>`
    : '<p>No source-supported line plot is available; use the semantic data table below.</p>';
  return `<article class="structured-item">
    <h3>${escapeHtml(chart.title ?? "Chart")}</h3>
    ${renderStructuredWarning()}
    <p id="chart-${escapeHtml(chart.chart_artifact_id)}-summary">${escapeHtml(chart.chart_type ?? "Unknown")} chart${yAxis?.unit ? `; value unit: ${escapeHtml(yAxis.unit)}` : ""}. Estimated and unresolved values are labelled rather than converted to exact values.</p>
    ${chartGraphic}
    <table class="chart-data"><caption>Equivalent semantic chart data</caption><thead><tr><th scope="col">Label</th><th scope="col">Series</th><th scope="col">Source value</th><th scope="col">Numeric value</th><th scope="col">Basis</th></tr></thead><tbody>${tableRows || '<tr><td colspan="5">No datapoints available.</td></tr>'}</tbody></table>
    ${renderSourceCropLink(chart.asset_id, chart.source_image_object_id, "chart")}
  </article>`;
}

type NormalizedChartPoint = {
  label: string;
  series: string;
  display: string;
  value: number | null;
  basis: "printed" | "source_table" | "estimated" | "redacted" | "unresolved" | "unknown";
};

function normalizedChartPoints(chart: ReaderBundle["charts"][number]): NormalizedChartPoint[] {
  const seriesById = new Map(chart.series.map((series) => [series.chart_series_id, series]));
  return chart.datapoints.map((point) => {
    const series = point.chart_series_id ? seriesById.get(point.chart_series_id) : undefined;
    const value = point.is_redacted ? null : point.value_numeric;
    const provenance = parseJsonObject(point.provenance_json);
    // is_estimated defaults to zero in canonical SQL. It is not printed-value
    // evidence. Only an explicit source-bound value_basis may make that claim.
    const declared = provenance.value_basis;
    const basis = point.is_redacted ? "redacted" : value === null ? "unresolved" : point.is_estimated ? "estimated"
      : declared === "printed" || declared === "source_table" || declared === "estimated" ? declared : "unknown";
    return {
      label: point.category_label?.trim() || point.x_value?.trim() || `Point ${point.datapoint_index + 1}`,
      series: series?.label?.trim() || `Series ${(series?.series_index ?? 0) + 1}`,
      display: point.is_redacted ? "Redacted" : point.value_text?.trim() || point.y_value?.trim() || (value === null ? "Unresolved" : String(value)),
      value,
      basis
    };
  });
}

function parseFiniteNumber(value: string | null | undefined): number | null {
  if (value === null || value === undefined || value.trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function formatChartNumber(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(2).replace(/0+$/, "").replace(/[.]$/, "");
}

export function renderDiagramFixture(diagram: ReaderBundle["diagrams"][number]): string {
  const nodes = diagram.nodes.map((node) => `<li>
    <strong>${escapeHtml(node.label ?? node.node_key ?? "Node")}</strong>
    ${node.role ? `(${escapeHtml(node.role)})` : ""}
  </li>`).join("");
  const edges = diagram.edges.map((edge) => `<li>
    ${escapeHtml(edge.from_node_key ?? "?")} ${escapeHtml(edge.relation_type ?? "links_to")} ${escapeHtml(edge.to_node_key ?? "?")}
  </li>`).join("");
  return `<article class="structured-item">
    <h3>${escapeHtml(diagram.title ?? "Diagram")}</h3>
    ${renderStructuredWarning()}
    <p>Node and relationship labels appear only when present in the source-bound extraction.</p>
    <h4>Nodes</h4>
    <ul aria-label="Diagram nodes">${nodes || "<li>No nodes available.</li>"}</ul>
    <h4>Relationships</h4>
    <ul aria-label="Diagram relationships">${edges || "<li>No connector evidence available.</li>"}</ul>
    ${renderSourceCropLink(diagram.asset_id, diagram.source_image_object_id, "diagram")}
  </article>`;
}

export function renderVisualCropFixture(assetId: string, crop: VisualEvidenceCropRow): string {
  const displayObjectId = crop.avif_object_id ?? crop.webp_object_id ?? crop.crop_object_id ?? crop.source_image_object_id;
  const sourceObjectId = crop.source_image_object_id ?? crop.crop_object_id ?? displayObjectId;
  const alt = crop.alt_text?.trim() || "Source-bound visual evidence; detailed alternative text is unavailable.";
  const description = crop.description?.trim() || "No independently verified long description is available.";
  const image = displayObjectId
    ? `<a href="${recordObjectHref(assetId, sourceObjectId as string)}"><img loading="lazy" src="${recordObjectHref(assetId, displayObjectId)}" alt="${escapeHtml(alt)}" /></a>`
    : "";
  return `<article class="structured-item visual-evidence">
    <h3>Visual evidence from page ${crop.page_number}</h3>
    ${renderStructuredWarning()}
    <figure>${image}<figcaption>${sourceObjectId ? `<a href="${recordObjectHref(assetId, sourceObjectId)}">Open source crop</a>` : "Source crop unavailable"}; coordinates: ${escapeHtml(crop.source_bbox_json ?? "not recorded")}.</figcaption></figure>
    <p>${escapeHtml(description)}</p>
  </article>`;
}

function renderSourceCropLink(assetId: string, objectId: string | null, kind: string): string {
  return objectId ? `<p><a href="${recordObjectHref(assetId, objectId)}">Open source ${escapeHtml(kind)} crop</a></p>` : "";
}

function recordObjectHref(assetId: string, objectId: string): string {
  return `/records/${encodeURIComponent(assetId)}/objects/${encodeURIComponent(objectId)}`;
}

function renderStructuredWarning(): string {
  return '<p class="uncertainty-note">This reconstructed content may contain errors.</p>';
}

function formatModelProvenance(provider: string | null, model: string | null, runId: string | null): string {
  const name = [provider, model].filter(Boolean).join("/") || "not recorded";
  return runId ? `${name} (run ${runId})` : name;
}

function publicSpan(span: SearchRow) {
  const provenance = parseJsonObject(span.provenance_json);
  return {
    asset_id: span.asset_id,
    canonical_route: span.canonical_route,
    chunk_id: span.chunk_id,
    confidence_bucket: span.confidence_bucket,
    document_id: span.document_id,
    needs_vision_pass: span.needs_vision_pass,
    page_id: span.page_id,
    public_warning: span.public_warning,
    route: span.route,
    snippet: span.snippet,
    text_source: span.text_source,
    title: span.title,
    review_status: span.review_status,
    provenance_json: span.provenance_json,
    model_run_id: span.model_run_id,
    model_provider: span.model_provider,
    model_name: span.model_name,
    source_agent: formatModelProvenance(
      span.model_provider,
      span.model_name ?? stringValue(provenance.source_model) ?? stringValue(provenance.source_engine),
      span.model_run_id
    ),
    transformation: stringValue(provenance.transformation) ?? "not recorded",
    ocr_annotation: span.public_warning && span.public_warning !== "none"
      ? "Extracted text may contain errors; check the official source."
      : "Extracted text provenance and OCR quality are reported separately."
  };
}

function parseJsonObject(value: string | null): Record<string, unknown> {
  if (!value) return {};
  try {
    const parsed: unknown = JSON.parse(value);
    return parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)
      ? parsed as Record<string, unknown>
      : {};
  } catch {
    return {};
  }
}

function stringValue(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

function nonAuthoritativeNotice(document: DocumentRow): string {
  const suffix = document.official_source_url || document.official_pdf_url
    ? " Review the linked official source before relying on extracted text, tables, charts, or derived data."
    : " No official source link is currently available for this record.";
  return `NS-FOI is a research, search, accessibility, and indexing layer, not the authoritative government source.${suffix}`;
}

function inferredColumns(cells: TableCellRow[]): TableColumnRow[] {
  const indexes = [...new Set(cells.map((cell) => cell.column_index))].sort((a, b) => a - b);
  return indexes.map((index) => ({
    table_artifact_id: cells[0]?.table_artifact_id ?? "",
    column_index: index,
    header_text: `Column ${index + 1}`
  }));
}

function groupByRow(cells: TableCellRow[]): TableCellRow[][] {
  const rowIndexes = [...new Set(cells.map((cell) => cell.row_index))].sort((a, b) => a - b);
  return rowIndexes.map((rowIndex) => cells.filter((cell) => cell.row_index === rowIndex));
}

function placeholders(count: number): string {
  return Array.from({ length: count }, () => "?").join(", ");
}

function formatOptionalPercent(value: number | null): string {
  return value === null ? "Unknown" : `${Math.round(value * 100)}%`;
}

function formatOptionalNumber(value: number | null): string {
  return value === null ? "Unknown" : String(value);
}

function json(body: unknown, status = 200, headers: Record<string, string> = JSON_HEADERS): Response {
  return new Response(JSON.stringify(sanitizePublicValue(body), null, 2), {
    status,
    headers
  });
}

function boundedInteger(value: string | null, fallback: number, min: number, max: number): number {
  if (value === null) {
    return fallback;
  }
  const parsed = Number.parseInt(value, 10);
  if (!Number.isFinite(parsed)) {
    return fallback;
  }
  return Math.min(Math.max(parsed, min), max);
}

function optionalBoolean(value: string | null): boolean | null {
  if (value === null || value === "") {
    return null;
  }
  if (["1", "true", "yes"].includes(value.toLowerCase())) {
    return true;
  }
  if (["0", "false", "no"].includes(value.toLowerCase())) {
    return false;
  }
  return null;
}

function normalizeAssetId(value: string): string | null {
  let decoded: string;
  try {
    decoded = decodeURIComponent(value).trim();
  } catch {
    return null;
  }
  return /^[a-z0-9][a-z0-9-]{0,63}$/.test(decoded) ? decoded : null;
}

// Literal query contract shared with compact-search.ts's literalFtsQuery():
// collapse whitespace, cap length, and ignore a matched pair of surrounding
// quotes so `"moose"` and `moose` mean the same thing in both stores. Search
// operators are not executed; unsupported syntax stays a literal string.
function normalizeLiteralQuery(value: string): string {
  let query = value.trim().replace(/\s+/g, " ").slice(0, 100);
  if (query.length >= 2 && query.startsWith("\"") && query.endsWith("\"")) {
    query = query.slice(1, -1).trim();
  }
  return query;
}

// `%` and `_` are LIKE wildcards; a literal query must not act as a wildcard.
function likePattern(value: string): string {
  return `%${value.replace(/[\\%_]/g, "\\$&")}%`;
}

function escapeHtml(value: string): string {
  return value.replace(/[&<>"']/g, (char) => {
    switch (char) {
      case "&":
        return "&amp;";
      case "<":
        return "&lt;";
      case ">":
        return "&gt;";
      case "\"":
        return "&quot;";
      default:
        return "&#39;";
    }
  });
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Unknown error";
}

// ---- Shared public-site shell ----
// Shared public-site stylesheet, ported from the 2026-10-11 design target (design.css
// sections 1-4: tokens, base, site shell, search and catalogue). Used by the legacy
// catalogue, the dual discovery page and the compact catalogue. Record pages use the
// sealed record-artifact.css, which carries the same tokens.
// Footer credit v2 (#120): a black s.20(1) redaction bar that un-redacts in place to the
// stacked TMC Solutions mark; the mark itself is the link, so the second click lands on
// example.org. Zero JavaScript: <details>/<summary> does the toggle.
//
// Class names are `tmc-credit*`, not v1's `credit-redact*`: sealed record pages already in R2
// keep v1 markup and CSS (and /assets/tmc-lockup*.svg) until the next release rebuild, which
// picks this up from the mirror in record-artifacts/src/render.ts + record-artifact.css.
// Kept in this file (not a module) because the Python UI harnesses load index.ts standalone,
// and not exported: workerd treats every named export of the main module as an entrypoint.

const LOGO_ALT = "TMC Solutions — visit example.org";

const CREDIT_HTML =
  '<div class="tmc-credit"><span class="tmc-credit__label">Created by</span>' +
  '<details class="tmc-credit__redact"><summary class="tmc-credit__toggle">' +
  '<span class="tmc-credit__closed"><span class="tmc-credit__bar" aria-hidden="true"><span class="tmc-credit__ink">TMC Solutions</span><span class="tmc-credit__code">s.20(1)</span></span>' +
  '<span class="visually-hidden">Redacted under section 20(1).</span><span class="tmc-credit__hint">Click to unredact</span></span>' +
  '<span class="tmc-credit__hint tmc-credit__hide">Hide</span></summary>' +
  '<div class="tmc-credit__reveal">' +
  `<a class="tmc-credit__logo" href="https://example.org/" rel="noopener">` +
  `<img class="tmc-credit__img tmc-credit__img--light" src="/assets/tmc-stacked.svg" alt="${LOGO_ALT}" width="82" height="48" decoding="async">` +
  `<img class="tmc-credit__img tmc-credit__img--dark" src="/assets/tmc-stacked-dark.svg" alt="${LOGO_ALT}" width="82" height="48" decoding="async"></a>` +
  '<a class="tmc-credit__contact" href="https://example.org/#contact" rel="noopener">Contact Tom</a>' +
  "</div></details></div>";

const CREDIT_CSS = `
.tmc-credit {
  display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-2xs, 0.5rem);
  margin-block-start: var(--s-xs, 0.75rem); padding-block-start: var(--s-s, 1rem);
  border-block-start: 1px solid var(--line, currentColor); color: var(--ink-2, inherit);
}
.tmc-credit__redact { min-inline-size: 0; }
.tmc-credit__toggle {
  display: inline-flex; align-items: center; gap: var(--s-2xs, 0.5rem);
  min-block-size: var(--target-min, 2.75rem); cursor: pointer; list-style: none;
  border-radius: var(--radius, 4px); color: var(--ink-2, inherit);
}
.tmc-credit__toggle::-webkit-details-marker { display: none; }
.tmc-credit__toggle::before, .tmc-credit__toggle::after { content: none; display: none; }
.tmc-credit__toggle:active { background: transparent; }
.tmc-credit__closed { display: inline-flex; align-items: center; gap: var(--s-2xs, 0.5rem); }
.tmc-credit__bar {
  display: inline-flex; align-items: center; gap: 0.5rem;
  padding: 0.24rem 0.6rem; border-radius: 3px;
  border: 1px solid oklch(0.14 0 none); background: oklch(0.14 0 none);
  font-weight: 700; line-height: 1.25; -webkit-user-select: none; user-select: none;
}
.tmc-credit__ink { color: transparent; }
.tmc-credit__code { font-family: var(--font-mono, ui-monospace, monospace); font-size: 0.72em; font-weight: 600; color: oklch(0.76 0 none); }
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) .tmc-credit__bar { background: oklch(0.08 0 none); border-color: oklch(0.42 0.015 250); }
}
:root[data-theme="dark"] .tmc-credit__bar { background: oklch(0.08 0 none); border-color: oklch(0.42 0.015 250); }
.tmc-credit__hint { font-size: 0.85em; text-decoration: underline; text-underline-offset: 0.18em; }
.tmc-credit__hide { display: none; }
.tmc-credit__redact[open] > .tmc-credit__toggle { float: inline-end; margin-inline-start: var(--s-xs, 0.75rem); }
.tmc-credit__redact[open] .tmc-credit__closed { display: none; }
.tmc-credit__redact[open] .tmc-credit__hide { display: inline; }
.tmc-credit__reveal { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-2xs, 0.5rem) var(--s-s, 1rem); }
.tmc-credit .tmc-credit__logo {
  display: inline-flex; align-items: center; padding: 0.25rem; margin-inline-start: -0.25rem;
  border-radius: var(--radius, 4px); text-decoration: none;
}
.tmc-credit__img { block-size: 3rem; inline-size: auto; }
.tmc-credit__img--dark { display: none; }
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) .tmc-credit__img--light { display: none; }
  :root:not([data-theme="light"]) .tmc-credit__img--dark { display: block; }
}
:root[data-theme="dark"] .tmc-credit__img--light { display: none; }
:root[data-theme="dark"] .tmc-credit__img--dark { display: block; }
:root[data-theme="light"] .tmc-credit__img--light { display: block; }
:root[data-theme="light"] .tmc-credit__img--dark { display: none; }
.tmc-credit .tmc-credit__contact { display: inline-flex; align-items: center; min-block-size: var(--target-min, 2.75rem); padding-block: 0; }
.tmc-credit__toggle:focus-visible, .tmc-credit .tmc-credit__logo:focus-visible { outline: 3px solid var(--focus, Highlight); outline-offset: 2px; }
@media (hover: hover) and (pointer: fine) {
  .tmc-credit__redact:not([open]) > .tmc-credit__toggle:hover .tmc-credit__bar { border-color: var(--link, LinkText); }
  .tmc-credit__toggle:hover .tmc-credit__hint { color: var(--link, LinkText); }
}
@media (prefers-reduced-motion: no-preference) {
  .tmc-credit__toggle:active .tmc-credit__bar { transform: scale(0.97); }
  .tmc-credit__redact[open] .tmc-credit__reveal { animation: tmc-credit-in 220ms ease-out; }
}
@keyframes tmc-credit-in { from { opacity: 0; transform: scale(0.96); } to { opacity: 1; transform: none; } }
@media (forced-colors: active) {
  .tmc-credit__bar { forced-color-adjust: none; background: CanvasText; border-color: CanvasText; }
  .tmc-credit__code { color: Canvas; }
}
`;

const SITE_CSS = `.hero--results { padding-block: var(--s-l) var(--s-s); }
:root {
  color-scheme: light dark;
  interpolate-size: allow-keywords;
  --paper:        oklch(0.985 0.004 90);
  --surface:      oklch(0.962 0.007 90);
  --surface-2:    oklch(0.93 0.01 90);
  --ink:          oklch(0.24 0.02 250);
  --ink-2:        oklch(0.44 0.02 250);
  --line:         oklch(0.84 0.01 250);
  --line-strong:  oklch(0.55 0.015 250);
  --link:         oklch(0.45 0.13 245);
  --brand:        oklch(0.36 0.09 245);
  --brand-ink:    oklch(0.99 0 none);
  --focus:        oklch(0.45 0.16 245);
  --caution:      oklch(0.63 0.14 62);
  --caution-bg:   oklch(0.968 0.03 85);
  --caution-ink:  oklch(0.43 0.1 55);
  --redact:       oklch(0.3 0.015 250);
  --redact-bg:    oklch(0.9 0.008 250);
  --mark:         oklch(0.92 0.12 98);
  --target:       oklch(0.95 0.05 245);
  --chart-1:      oklch(0.5 0.12 245);
  --font-ui: system-ui, -apple-system, "Segoe UI", Roboto, "Noto Sans", sans-serif;
  --font-doc: "Iowan Old Style", "Palatino Linotype", Palatino, "Book Antiqua", Georgia, "Noto Serif", serif;
  --font-mono: ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace;
  --step--1: clamp(0.875rem, 0.86rem + 0.07vw, 0.9rem);
  --step-0:  clamp(1rem, 0.97rem + 0.15vw, 1.0625rem);
  --step-1:  clamp(1.125rem, 1.07rem + 0.3vw, 1.3rem);
  --step-2:  clamp(1.3rem, 1.16rem + 0.7vw, 1.7rem);
  --step-3:  clamp(1.65rem, 1.3rem + 1.75vw, 2.6rem);
  --doc-size: clamp(1.0625rem, 1rem + 0.3vw, 1.1875rem);
  --s-3xs: 0.25rem; --s-2xs: 0.5rem; --s-xs: 0.75rem; --s-s: 1rem;
  --s-m: 1.5rem;  --s-l: 2rem; --s-xl: 3rem;
  --s-section: clamp(2rem, 1.5rem + 2.5vw, 3.5rem);
  --gutter: clamp(1rem, 0.6rem + 2vw, 2rem);
  --measure: 68ch;
  --wide: 72rem;
  --radius: 0.375rem;
  --target-min: 2.75rem;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
    --paper:       oklch(0.185 0.012 250);
    --surface:     oklch(0.23 0.014 250);
    --surface-2:   oklch(0.28 0.016 250);
    --ink:         oklch(0.94 0.008 90);
    --ink-2:       oklch(0.83 0.01 250);
    --line:        oklch(0.45 0.015 250);
    --line-strong: oklch(0.72 0.02 250);
    --link:        oklch(0.82 0.1 235);
    --brand:       oklch(0.82 0.1 235);
    --brand-ink:   oklch(0.17 0.02 250);
    --focus:       oklch(0.84 0.12 235);
    --caution:     oklch(0.76 0.13 70);
    --caution-bg:  oklch(0.25 0.035 70);
    --caution-ink: oklch(0.88 0.1 78);
    --redact:      oklch(0.78 0.01 250);
    --redact-bg:   oklch(0.32 0.01 250);
    --mark:        oklch(0.40 0.09 98);
    --target:      oklch(0.28 0.05 245);
    --chart-1:     oklch(0.74 0.11 240);
  }
}
:root[data-theme="light"] {
  color-scheme: light;
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --paper:       oklch(0.185 0.012 250);
  --surface:     oklch(0.23 0.014 250);
  --surface-2:   oklch(0.28 0.016 250);
  --ink:         oklch(0.94 0.008 90);
  --ink-2:       oklch(0.83 0.01 250);
  --line:        oklch(0.45 0.015 250);
  --line-strong: oklch(0.72 0.02 250);
  --link:        oklch(0.82 0.1 235);
  --brand:       oklch(0.82 0.1 235);
  --brand-ink:   oklch(0.17 0.02 250);
  --focus:       oklch(0.84 0.12 235);
  --caution:     oklch(0.76 0.13 70);
  --caution-bg:  oklch(0.25 0.035 70);
  --caution-ink: oklch(0.88 0.1 78);
  --redact:      oklch(0.78 0.01 250);
  --redact-bg:   oklch(0.32 0.01 250);
  --mark:        oklch(0.40 0.09 98);
  --target:      oklch(0.28 0.05 245);
  --chart-1:     oklch(0.74 0.11 240);
}
*, *::before, *::after { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; text-size-adjust: 100%; scrollbar-gutter: stable; }
body {
  margin: 0; min-block-size: 100svh;
  font-family: var(--font-ui); font-size: var(--step-0); line-height: 1.55;
  color: var(--ink); background: var(--paper);
  overflow-wrap: break-word;
}
h1, h2, h3, h4 { line-height: 1.2; text-wrap: balance; margin-block: 0; }
h1 { font-size: var(--step-3); letter-spacing: -0.01em; }
h2 { font-size: var(--step-2); }
h3 { font-size: var(--step-1); }
p, ul, ol, dl, blockquote { margin-block: 0; }
figure { margin: 0; }
p { text-wrap: pretty; }
a { color: var(--link); text-underline-offset: 0.18em; text-decoration-thickness: 0.06em; }
a:active { background: var(--surface-2); }
@media (hover: hover) and (pointer: fine) {
  a:hover { text-decoration-thickness: 0.14em; }
}
:focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; border-radius: 2px; }
::selection { background: color-mix(in oklch, var(--link) 30%, var(--paper)); color: var(--ink); }
img, svg { display: block; max-inline-size: 100%; block-size: auto; }
input, select, button, textarea { font: inherit; color: inherit; }
mark { background: var(--mark); color: var(--ink); padding-inline: 0.1em; border-radius: 2px; }
.visually-hidden {
  position: absolute !important; inline-size: 1px; block-size: 1px; overflow: clip;
  clip-path: inset(50%); white-space: nowrap;
}
.ui, .block-link, .page-head, .block-status, .passage-cite { -webkit-user-select: none; user-select: none; }
.passage-cite .cite-text { -webkit-user-select: text; user-select: text; }
.skip {
  position: absolute; inset-inline-start: var(--s-s); inset-block-start: var(--s-s); z-index: 10;
  padding: var(--s-xs) var(--s-s); background: var(--brand); color: var(--brand-ink);
  font-weight: 650; border-radius: var(--radius);
  translate: 0 -200%;
}
.skip:focus-visible { translate: 0 0; outline-color: var(--ink); }
@media (prefers-reduced-motion: no-preference) { .skip { transition: translate 150ms ease-out; } }
.button, button[type="submit"], .original-pdf {
  display: inline-flex; align-items: center; justify-content: center; gap: var(--s-2xs);
  min-block-size: var(--target-min); padding-inline: var(--s-m);
  border: 2px solid var(--brand); border-radius: var(--radius);
  background: var(--brand); color: var(--brand-ink);
  font-weight: 650; text-decoration: none; cursor: pointer;
}
.button--quiet { background: transparent; color: var(--link); border-color: var(--line-strong); }
.button:active, button[type="submit"]:active, .original-pdf:active { background: color-mix(in oklch, var(--brand) 82%, var(--ink)); }
@media (hover: hover) and (pointer: fine) {
  .button:hover, button[type="submit"]:hover, .original-pdf:hover { background: color-mix(in oklch, var(--brand) 86%, var(--paper)); }
  .button--quiet:hover { background: var(--surface); }
}
.ext::after { content: " ↗"; font-weight: 400; }
details > summary { cursor: pointer; min-block-size: var(--target-min); display: flex; align-items: center; gap: var(--s-2xs); list-style: none; }
details > summary::-webkit-details-marker { display: none; }
details > summary::before {
  content: ""; flex: none; inline-size: 0.55em; block-size: 0.55em;
  border-inline-end: 2px solid currentColor; border-block-end: 2px solid currentColor;
  rotate: -45deg; margin-inline: 0.1em 0.25em;
}
details[open] > summary::before { rotate: 45deg; }
@media (prefers-reduced-motion: no-preference) { details > summary::before { transition: rotate 120ms ease-out; } }
summary:active { background: var(--surface-2); }
.wrap { inline-size: min(100% - 2 * var(--gutter), var(--wide)); margin-inline: auto; }
.site-header { border-block-end: 1px solid var(--line); background: var(--surface); }
.site-header .wrap { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-3xs) var(--s-s); padding-block: var(--s-2xs); }
.brand { display: inline-flex; align-items: baseline; gap: var(--s-2xs); min-block-size: var(--target-min); align-items: center; color: var(--ink); text-decoration: none; font-weight: 750; font-size: var(--step-1); letter-spacing: -0.01em; }
.brand small { font-weight: 500; font-size: var(--step--1); color: var(--ink-2); letter-spacing: 0; }
.site-nav { display: flex; flex-wrap: wrap; gap: 0 var(--s-s); margin-inline-start: auto; }
.site-nav a { display: inline-flex; align-items: center; min-block-size: var(--target-min); }
.site-nav a[aria-current="page"] { font-weight: 650; color: var(--ink); text-decoration-thickness: 0.14em; }
.nav-menu { display: none; margin-inline-start: auto; position: relative; }
.nav-menu > summary { display: inline-flex; align-items: center; min-block-size: var(--target-min); padding-inline: var(--s-xs); border: 1px solid var(--line-strong); border-radius: var(--radius); cursor: pointer; font-weight: 600; list-style: none; }
.nav-menu > summary::-webkit-details-marker { display: none; }
/* One disclosure mark only (#167): the shared summary::before chevron. A second ▾/▴ after the
   label read as a broken double arrow. */

.nav-menu__panel { position: absolute; inset-inline-end: 0; inset-block-start: calc(100% + var(--s-3xs)); z-index: 30; display: grid; gap: var(--s-2xs); min-inline-size: 14.5rem; padding: var(--s-xs); background: var(--surface); border: 1px solid var(--line-strong); border-radius: var(--radius); box-shadow: 0 10px 28px rgb(0 0 0 / 0.24); }
.nav-menu__panel .theme-switch { inline-size: fit-content; }
.site-nav--menu { display: grid; gap: 0; margin: 0; }
@media (max-width: 42rem) {
  .site-header .wrap { flex-wrap: nowrap; }
  .site-header .wrap > .site-nav, .site-header .wrap > .theme-switch { display: none; }
  .nav-menu { display: block; }
  .brand small { display: none; }
}
.site-footer { margin-block-start: var(--s-section); border-block-start: 1px solid var(--line); background: var(--surface); color: var(--ink-2); font-size: var(--step--1); }
.site-footer .wrap { padding-block: var(--s-l); display: grid; gap: var(--s-xs); }
.site-footer a { display: inline-block; padding-block: 0.6rem; }
.footer-feedback { margin-block: 0; }
${CREDIT_CSS}
.hero { padding-block: clamp(1.1rem, 2.8vw, 2.5rem) var(--s-m); display: grid; gap: var(--s-xs); max-inline-size: 52rem; }
.hero .lede { font-size: var(--step-1); color: var(--ink-2); max-inline-size: 52ch; }
.quick-topics { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-3xs) var(--s-2xs); font-size: var(--step--1); color: var(--ink-2); }
.quick-topics a {
  display: inline-flex; align-items: center; min-block-size: 2.2rem; padding-inline: var(--s-xs);
  border: 1px solid var(--line); border-radius: 999px; background: var(--surface);
  text-decoration: none; font-weight: 550; color: var(--link);
}
@media (hover: hover) and (pointer: fine) { .quick-topics a:hover { border-color: var(--link); background: var(--paper); } }
.filter-chip {
  display: inline-flex; align-items: center; gap: 0.25rem; min-block-size: 2rem; padding: 0.15rem 0.65rem;
  border: 1px solid var(--line); border-radius: 999px; background: var(--paper);
  font-size: 0.85em; color: var(--ink-2); text-decoration: none;
}
.filter-chip--active { background: color-mix(in oklch, var(--brand) 12%, var(--paper)); border-color: var(--brand); color: var(--brand); font-weight: 650; }
.filter-chip--clear { border-color: var(--line-strong); color: var(--link); font-weight: 600; background: var(--surface); }
.active-filters { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-2xs); margin-block: var(--s-s) 0; }
.refine-wrap > summary .now { display: inline-flex; flex-wrap: wrap; gap: var(--s-3xs); font-weight: 400; color: var(--ink-2); font-size: var(--step--1); }
.not-official { font-size: var(--step--1); color: var(--ink-2); max-inline-size: 60ch; }
.search-form { display: grid; gap: var(--s-2xs); max-inline-size: 56rem; }
.search-form label { font-weight: 650; }
.search-row { display: flex; flex-wrap: wrap; gap: var(--s-2xs); }
.search-row input[type="search"] {
  flex: 1 1 14rem; min-inline-size: 0; min-block-size: 3.25rem;
  padding-inline: var(--s-s); border: 2px solid var(--line-strong); border-radius: var(--radius);
  background: var(--paper); font-size: var(--step-1);
}
.search-row button { flex: 0 0 auto; min-block-size: 3.25rem; }
.search-form--compact .search-row input[type="search"] { min-block-size: var(--target-min); font-size: var(--step-0); }
.search-form--compact .search-row button { min-block-size: var(--target-min); }
.hint { color: var(--ink-2); font-size: var(--step--1); }
.hint a { display: inline-block; padding-block: 0.5rem; margin-inline-end: 0.35rem; }
.search-help { font-size: var(--step--1); max-inline-size: 46rem; }
.search-help > summary { color: var(--link); text-decoration: underline; text-underline-offset: 0.18em; inline-size: fit-content; }
.search-help ul { padding-inline-start: 1.25rem; display: grid; gap: var(--s-3xs); color: var(--ink-2); padding-block-end: var(--s-xs); }
.preview-banner {
  display: grid; gap: var(--s-3xs); padding: var(--s-s) var(--s-m);
  border: 1px solid var(--line); border-inline-start: 4px solid var(--link); border-radius: var(--radius);
  background: var(--surface); max-inline-size: 52rem;
}
.preview-banner strong { font-size: var(--step-0); }
.section { padding-block-start: var(--s-section); display: grid; gap: var(--s-s); }
.section > h2 { font-size: var(--step-2); }
.dept-list { list-style: none; padding: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 17rem), 1fr)); gap: 0 var(--s-l); }
.dept-list a { display: flex; justify-content: space-between; gap: var(--s-s); min-block-size: var(--target-min); align-items: center; border-block-end: 1px solid var(--line); text-decoration: none; }
.dept-list a span:first-child { text-decoration: underline; text-underline-offset: 0.18em; }
.dept-list .count { color: var(--ink-2); font-variant-numeric: tabular-nums; }
.results-head { display: grid; gap: var(--s-s); padding-block: var(--s-l) var(--s-s); }
.scope { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-2xs); font-size: var(--step--1); }
.chip {
  display: inline-flex; align-items: center; gap: var(--s-2xs); min-block-size: var(--target-min);
  padding-inline: var(--s-xs) var(--s-2xs); border: 1px solid var(--line-strong); border-radius: 999px; background: var(--paper);
}
.chip a { display: inline-grid; place-items: center; inline-size: 2rem; block-size: 2rem; border-radius: 999px; text-decoration: none; font-weight: 700; }
.chip a:active { background: var(--surface-2); }
.jump { display: flex; flex-wrap: wrap; gap: 0 var(--s-m); }
.jump a { display: inline-flex; min-block-size: var(--target-min); align-items: center; font-weight: 600; }
.refine-wrap { border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface); }
.refine-wrap > summary { padding-inline: var(--s-s); font-weight: 650; flex-wrap: wrap; column-gap: var(--s-2xs); }
.refine-wrap > summary .now { font-weight: 400; color: var(--ink-2); font-size: var(--step--1); }
.refine-wrap .refine { border: 0; border-block-start: 1px solid var(--line); border-radius: 0 0 var(--radius) var(--radius); }
@media (max-width: 42rem) {
  .refine-wrap[open] {
    position: fixed; inset-inline: 0; inset-block-end: 0; inset-block-start: auto; z-index: 40;
    max-block-size: 82svh; overflow-y: auto; overscroll-behavior: contain;
    border-radius: 0.75rem 0.75rem 0 0; border-block-end: 0;
    box-shadow: 0 -8px 28px rgb(0 0 0 / 0.28), 0 0 0 100vmax rgb(0 0 0 / 0.48);
  }
  .refine-wrap[open] > summary {
    position: sticky; inset-block-start: 0; z-index: 2;
    background: var(--surface); border-block-end: 1px solid var(--line);
  }
  .refine-wrap[open] > summary::after {
    content: "Close"; margin-inline-start: auto; font-size: var(--step--1); font-weight: 650; color: var(--link);
  }
}
.refine { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr)); gap: var(--s-xs) var(--s-s); align-items: end; padding: var(--s-s); background: var(--surface); border-radius: var(--radius); border: 1px solid var(--line); }
.refine label { display: grid; gap: var(--s-3xs); min-inline-size: 0; font-size: var(--step--1); font-weight: 600; }
.refine select, .refine input {
  inline-size: 100%; max-inline-size: 100%; min-inline-size: 0; min-block-size: var(--target-min);
  padding-inline: var(--s-xs); border: 1px solid var(--line-strong); border-radius: var(--radius); background: var(--paper);
  font-weight: 400; font-size: var(--step-0);
}
.refine fieldset { border: 0; padding: 0; margin: 0; min-inline-size: 0; display: grid; gap: var(--s-3xs); font-size: var(--step--1); }
.refine legend { font-weight: 600; padding: 0; margin-block-end: var(--s-3xs); }
.refine .check { display: flex; align-items: center; gap: var(--s-2xs); min-block-size: var(--target-min); font-weight: 400; font-size: var(--step-0); }
.refine .check input { inline-size: 1.25rem; min-block-size: 1.25rem; accent-color: var(--brand); }
.refine button { inline-size: 100%; }
.result-section { display: grid; gap: 0; padding-block-start: var(--s-l); scroll-margin-block-start: var(--s-s); }
.result-section > header { display: grid; gap: var(--s-3xs); padding-block-end: var(--s-s); border-block-end: 2px solid var(--ink); }
.result-section > header p { color: var(--ink-2); font-size: var(--step--1); }
.result-list { list-style: none; padding: 0; margin: 0; max-inline-size: 56rem; }
.result {
  display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--s-2xs);
  padding: var(--s-s) var(--s-m); margin-block-end: var(--s-xs);
  border: 1px solid var(--line); border-radius: var(--radius); background: var(--paper);
  container-type: inline-size;
}
.result-desc, .result-snippet p, .result h3 { overflow-wrap: anywhere; }
.result-meta { display: flex; flex-wrap: wrap; align-items: center; gap: var(--s-3xs) var(--s-s); font-size: var(--step--1); color: var(--ink-2); font-variant-numeric: tabular-nums; }
.result-meta .scope-link { color: var(--ink-2); text-decoration-color: var(--line-strong); }
@media (hover: hover) and (pointer: fine) { .result-meta .scope-link:hover { color: var(--link); text-decoration-color: currentColor; } }
.result-meta .meta-badge {
  display: inline-flex; align-items: center; padding: 0.05rem 0.45rem;
  border: 1px solid var(--line-strong); border-radius: 999px; background: var(--surface);
  font-size: 0.84em; font-weight: 600; color: var(--ink);
}
.result h3 { font-size: var(--step-1); line-height: 1.3; max-inline-size: 62ch; }
.result h3 a { display: inline-block; padding-block: 0.15rem; text-decoration-thickness: 0.07em; }
.result-title a { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; line-clamp: 3; overflow: hidden; }
@media (max-width: 42rem) { .result-title { font-size: var(--step-0); } .result-title a { -webkit-line-clamp: 2; line-clamp: 2; } }
.result-desc { max-inline-size: var(--measure); color: var(--ink-2); font-size: var(--step--1); }
/* Records that share a request number are separate records; the card says which one it is (#177). */
.result-copy { margin: 0; font-size: var(--step--1); color: var(--ink-2); max-inline-size: var(--measure); }
.label { font-weight: 650; color: var(--ink); }
.result-snippet {
  margin: 0; padding: var(--s-xs) var(--s-s); max-inline-size: var(--measure);
  border-inline-start: 3px solid var(--line-strong); background: var(--surface); border-radius: 0 var(--radius) var(--radius) 0;
  display: grid; gap: var(--s-3xs);
}
.result-snippet p { font-family: var(--font-doc); font-size: var(--step-0); }
.result-snippet footer { font-size: var(--step--1); color: var(--ink-2); display: flex; flex-wrap: wrap; gap: 0 var(--s-xs); align-items: center; }
.result-snippet footer a { display: inline-flex; align-items: center; min-block-size: var(--target-min); font-weight: 600; }
.flags { display: flex; flex-wrap: wrap; gap: var(--s-3xs) var(--s-2xs); list-style: none; padding: 0; font-size: var(--step--1); }
.flag { padding: 0.1rem 0.55rem; border: 1px solid var(--line-strong); border-radius: 999px; color: var(--ink-2); }
.flag--redacted { border-color: var(--redact); color: var(--ink); background: repeating-linear-gradient(135deg, var(--redact-bg) 0 4px, transparent 4px 8px); }
.flag--caution { border-color: var(--caution); color: var(--caution-ink); background: var(--caution-bg); }
.result-links { display: flex; flex-wrap: wrap; gap: var(--s-2xs); padding-block-start: var(--s-3xs); font-size: var(--step--1); }
.result-links a {
  display: inline-flex; align-items: center; min-block-size: var(--target-min);
  padding-inline: var(--s-xs); border: 1px solid var(--line); border-radius: var(--radius);
  background: var(--surface); text-decoration: none; font-weight: 600;
}
@media (hover: hover) and (pointer: fine) { .result-links a:hover { border-color: var(--link); background: var(--paper); } }
.pager { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--s-xs); padding-block: var(--s-m); }
.pager .range { color: var(--ink-2); font-size: var(--step--1); }
.end-of-results { padding-block: var(--s-s); color: var(--ink-2); font-size: var(--step--1); font-weight: 600; }
.result-list { margin-block-start: var(--s-s); }
.empty-state {
  display: grid; gap: var(--s-xs); justify-items: start; margin-block-start: var(--s-s);
  padding: var(--s-m); border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface);
  max-inline-size: 46rem;
}
.methods-callout {
  padding: var(--s-s) var(--s-m); border: 1px solid var(--line); border-inline-start: 4px solid var(--caution);
  border-radius: var(--radius); background: var(--caution-bg); color: var(--ink);
}
.methods-jump { display: flex; flex-wrap: wrap; gap: var(--s-2xs); padding-block: var(--s-xs); border-block: 1px solid var(--line); font-size: var(--step--1); }
.methods-jump a {
  display: inline-flex; align-items: center; min-block-size: 2.35rem; padding-inline: var(--s-xs);
  border: 1px solid var(--line); border-radius: 999px; background: var(--surface);
  text-decoration: none; font-weight: 600;
}
@media (hover: hover) and (pointer: fine) { .methods-jump a:hover { border-color: var(--link); background: var(--paper); } }
.mode-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 19rem), 1fr)); gap: var(--s-s); }
.mode-card { padding: var(--s-s); border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface); display: grid; gap: var(--s-2xs); align-content: start; }
.mode-card h3 { font-size: var(--step-0); margin: 0; }
.mode-card p { font-size: var(--step--1); color: var(--ink-2); }
.mode-card p + p { padding-block-start: var(--s-2xs); border-block-start: 1px solid var(--line); }
.prose h2 { margin-block-start: var(--s-m); padding-block-start: var(--s-s); border-block-start: 1px solid var(--line); }
.search-form--compact .search-row input[type="search"] { flex-basis: 9rem; }
.site-header .search-form--compact { padding-block-end: var(--s-2xs); }
.filter-note { color: var(--ink-2); font-size: var(--step--1); }
.prose { display: grid; gap: var(--s-s); max-inline-size: 56rem; padding-block: var(--s-l); }
.scope-coverage { padding-block: var(--s-xs) 0; max-inline-size: var(--measure); }
.scope-note { border: 1px solid var(--line); border-inline-start: 4px solid var(--caution); border-radius: var(--radius); background: var(--caution-bg); padding: var(--s-xs) var(--s-s); display: grid; gap: var(--s-3xs); font-size: var(--step--1); max-inline-size: 52rem; margin-block: var(--s-xs); }
.scope-note ul { padding-inline-start: 1.15rem; display: grid; gap: var(--s-3xs); }
.also-new { font-size: var(--step--1); font-weight: 600; }
.facet-links { font-size: var(--step--1); border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface); margin-block: var(--s-xs); }
.facet-links > summary { padding-inline: var(--s-s); font-weight: 650; }
.facet-links--bare { display: grid; gap: var(--s-xs); margin: 0; border: 0; border-block-start: 1px solid var(--line); border-radius: 0; padding: var(--s-xs) var(--s-s) var(--s-s); }
.facet-links > div { display: grid; gap: var(--s-xs); padding: 0 var(--s-s) var(--s-s); }
.facet-links ul { display: flex; flex-wrap: wrap; gap: 0 var(--s-m); list-style: none; padding: 0; }
.facet-links li a { display: inline-flex; align-items: center; min-block-size: var(--target-min); }
.facet-links a[aria-current="true"], .order-links a[aria-current="true"] { font-weight: 650; color: var(--ink); }
.prose ul { padding-inline-start: 1.25rem; display: grid; gap: var(--s-2xs); }
.prose code { overflow-wrap: anywhere; font-family: var(--font-mono); }
.prose :not(pre) > code { padding: 0.08em 0.35em; border-radius: 3px; background: var(--surface); border: 1px solid var(--line); font-size: 0.9em; }
.prose > * { min-inline-size: 0; }
.prose pre { max-inline-size: 100%; overflow-x: auto; margin: 0; padding: var(--s-s); border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface); font-size: var(--step--1); line-height: 1.5; }
.prose pre code { overflow-wrap: normal; background: none; border: 0; padding: 0; font-size: inherit; }
.dev-links { display: flex; flex-wrap: wrap; gap: var(--s-2xs); }
.dev-table-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: var(--radius); background: var(--paper); }
.dev-endpoints { inline-size: 100%; border-collapse: collapse; font-size: var(--step--1); }
.dev-endpoints th, .dev-endpoints td { padding: 0.55rem 0.75rem; border-block-end: 1px solid var(--line); text-align: start; vertical-align: top; }
.dev-endpoints thead th { background: var(--surface); font-weight: 650; }
.dev-endpoints tbody tr:last-child td { border-block-end: 0; }
.code-card { border: 1px solid var(--line); border-radius: var(--radius); background: var(--surface); overflow: clip; }
.code-card__head { display: flex; align-items: center; justify-content: space-between; gap: var(--s-xs); padding: 0.35rem var(--s-s); border-block-end: 1px solid var(--line); background: var(--surface-2); font-size: var(--step--1); }
.code-card__lang { font-weight: 650; color: var(--ink-2); }
.code-copy { display: inline-flex; align-items: center; justify-content: center; min-block-size: 2rem; padding-inline: 0.65rem; border: 1px solid var(--line-strong); border-radius: var(--radius); background: var(--paper); color: var(--ink); font-size: 0.85rem; font-weight: 600; cursor: pointer; }
.code-copy:active { background: var(--surface-2); }
.code-copy[data-copied="true"] { border-color: var(--brand); background: var(--brand); color: var(--brand-ink); }
@media (hover: hover) and (pointer: fine) {
  .code-copy:not([data-copied="true"]):hover { border-color: var(--link); color: var(--link); }
}
.code-card .code-scroll pre { border: 0; border-radius: 0; }
.code-scroll { max-inline-size: 100%; min-inline-size: 0; }
.code-scroll pre {
  background:
    linear-gradient(to right, var(--surface) 30%, transparent) left / 2rem 100% no-repeat local,
    linear-gradient(to left, var(--surface) 30%, transparent) right / 2rem 100% no-repeat local,
    radial-gradient(farthest-side at 0 50%, oklch(0 0 none / 0.22), transparent) left / 0.6rem 100% no-repeat scroll,
    radial-gradient(farthest-side at 100% 50%, oklch(0 0 none / 0.22), transparent) right / 0.6rem 100% no-repeat scroll,
    var(--surface);
}
.code-scroll pre::-webkit-scrollbar { block-size: 0.5rem; }
.code-scroll pre::-webkit-scrollbar-thumb { background: var(--line-strong); border-radius: 999px; }
.code-scroll.is-overflowing::after { content: "Scroll sideways →"; display: block; padding: 0.25rem var(--s-s); border-block-start: 1px solid var(--line); font-size: 0.8rem; color: var(--ink-2); text-align: end; }
@media (forced-colors: active) {
  .flag, .chip, .preview-banner { border: 1px solid CanvasText; forced-color-adjust: none; background: Canvas; color: CanvasText; }
  :focus-visible { outline: 3px solid Highlight; }
}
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
@media print {
  :root { color-scheme: light; --paper: #fff; --surface: #fff; --ink: #000; --ink-2: #333; --link: #000; }
  .site-header, .skip, .search-form, .refine-wrap, .pager, .jump, .theme-switch { display: none !important; }
  .result { break-inside: avoid; }
  .result-links a::after { content: " <" attr(href) ">"; font-size: 8pt; overflow-wrap: anywhere; }
}`;

function siteEscape(value: string): string {
  return value.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
}

/** Site identity first: brand and site links. Search lives in the page's hero form. */
export function siteHeader(
  current: "search" | "browse" | "datasets" | "visuals" | "transparency" | "developers" | "about" | "" = "",
  theme: ThemeMode = "auto",
  returnPath = "/",
): string {
  const link = (href: string, label: string, key: string) => `<a href="${href}"${key === current ? ' aria-current="page"' : ""}>${label}</a>`;
  const navLinks = `${link("/", "Search", "search")}${link("/records", "Browse", "browse")}${link("/datasets", "Datasets", "datasets")}${link("/visuals", "Visuals", "visuals")}${link("/transparency", "Transparency", "transparency")}${link("/developers", "Developers", "developers")}${link("/methods", "About this site", "about")}`;
  return `<header class="site-header"><div class="wrap"><a class="brand" href="/">NS-FOI <small>Nova Scotia FOI releases</small></a>` +
    `<nav class="site-nav" aria-label="Site">${navLinks}</nav>` +
    `${themeSwitcherHtml(theme, returnPath)}` +
    // Phones (#130): the same links and theme switch fold into one zero-JS menu so the
    // header stays one row (<= 64px). Exactly one of the two copies is displayed.
    `<details class="nav-menu"><summary>Menu</summary><div class="nav-menu__panel">` +
    `<nav class="site-nav site-nav--menu" aria-label="Site menu">${navLinks}</nav>` +
    `${themeSwitcherHtml(theme, returnPath)}</div></details></div></header>`;
}

const SITE_FOOTER = `<footer class="site-footer"><div class="wrap"><p><strong>NS-FOI is a research copy, not the official government source.</strong> Every record links to the original PDF published by the Province of Nova Scotia. Check the original before you rely on or quote any text.</p><p><a href="/methods">How this site works</a> · <a href="/datasets">Download data tables</a> · <a href="/developers">Developers</a></p>${CREDIT_HTML}</div></footer>`;

/** Help text that matches the two stores' actual query behaviour. */
const SEARCH_HELP = `<details class="search-help"><summary>How search works</summary><ul>` +
  `<li>The main catalogue looks for exactly what you type, as one phrase, in titles, request descriptions, request numbers and short text summaries. Part of a word counts, so hospital also finds hospitals.</li>` +
  `<li>The new reader finds records whose full text has every word you type. Each word must match as a whole word.</li>` +
  `<li>Put one pair of quotation marks around the whole search to find words side by side, like “Tim Houston”. Without them, the new reader finds every word anywhere in a record. AND, OR and minus signs are treated as ordinary text.</li>` +
  `<li>Both lists show the newest records first unless you choose oldest first. The main catalogue goes by the date the request was closed, and the new reader by the date the record was published. Neither list is ranked by how well it matches.</li></ul></details>`;

const QUICK_TOPICS = `<nav class="quick-topics" aria-label="Example searches"><span>Try:</span>` +
  ["Health Accord", "asbestos", "briefing note", "housing", "highway", "hospital"]
    .map((t) => `<a href="/records?q=${encodeURIComponent(t)}">${t}</a>`).join("") +
  `<a href="/records?year=2025">2025 releases</a><a href="/records?redaction_presence=present">Redacted releases</a></nav>`;

/** Home/catalogue hero: h1, purpose, the one search form, help, not-official line. */
/** `inputValue` keeps the query exactly as typed, so a quoted phrase survives a re-submit. */
export function hero(query: string, filters: string, action = "/records", inputValue = query, compactHeading = ""): string {
  const compact = Boolean(query || compactHeading);
  // With a query or active filter, a short h1 keeps results and active chips above the fold.
  const intro = query
    ? `<h1 id="site-title">Results for \u201c${siteEscape(query)}\u201d</h1>`
    : compactHeading
    ? `<h1 id="site-title">${siteEscape(compactHeading)}</h1>`
    : `<h1 id="site-title">Search Nova Scotia government documents released under freedom-of-information law</h1>` +
      `<p class="lede">Letters, emails, reports and spreadsheets that people asked for under FOIPOP, Nova Scotia's freedom-of-information law. Search them by topic, place, person or request number.</p>`;
  return `<section class="hero${compact ? " hero--results" : ""}" aria-labelledby="site-title">${intro}` +
    `<form class="search-form" role="search" method="get" ${action === "/records" ? 'action="/records"' : `action="${siteEscape(action)}"`}><label for="q">Search all released documents</label>` +
    `<div class="search-row"><input id="q" type="search" name="q" maxlength="200" value="${siteEscape(inputValue)}"><button type="submit">Search</button></div>` +
    `${compact ? "" : QUICK_TOPICS}${filters}</form>${SEARCH_HELP}` +
    `<p class="not-official">This is a research copy, not the official government source. Every record links to the original PDF. Check it before you quote.</p></section>`;
}

/** The Methods page body, shared by the main catalogue and the new reader. */
const METHODS_CONTENT = `<div class="prose"><h1>About this site</h1>
<div class="methods-callout"><p><strong>NS-FOI is a research copy, not the official government source.</strong> It publishes records released under FOIPOP, Nova Scotia's freedom-of-information law. Each record links to the original PDF and the government page when we have them. Check the original before you quote.</p></div>
<nav class="methods-jump" aria-label="On this page"><a href="#search">How search works</a><a href="#filters">Filters</a><a href="#full-text">Full-text search</a><a href="#formats">Download formats</a><a href="#email-privacy">Email addresses</a><a href="#developers">For developers</a></nav>
<h2 id="search">How search works</h2>
<p>When the new reader is available, search results come in two lists, and each list searches different text:</p>
<div class="mode-cards">
<section class="mode-card"><h3>Main catalogue</h3><p><strong>Searches:</strong> titles, request descriptions, request numbers and short text summaries as one phrase. Part of a word counts, so <a href="/records?q=hospital"><code>hospital</code></a> also finds <code>hospitals</code>.</p><p><strong>Does not search:</strong> the full body text of every PDF page — so no matches here does not mean the words are missing from the documents.</p></section>
<section class="mode-card"><h3>New reader</h3><p><strong>Searches:</strong> the full text of every page for all words you type, in any order. Each word matches as a whole word; symbols such as <code>$</code> and <code>%</code> are ignored so <code>$100</code> finds <code>100</code>.</p><p><strong>Sorted by:</strong> release publication date (newest or oldest first), not relevance.</p></section>
</div>
<ul>
<li><strong>Plain-text queries only:</strong> Neither list has wildcards (<code>*</code>), a minus sign to leave a word out, or <code>AND</code>/<code>OR</code>. One pair of quotation marks around the whole search is a phrase: <a href="/records?q=%22Tim+Houston%22"><code>"Tim Houston"</code></a> finds those words side by side, in that order, in one passage. Without quotes, the new reader finds records that have each word anywhere in the text. Quote marks anywhere else are looked for as typed by the main catalogue and ignored by the new reader. If your search uses one of these, the results page tells you how it was read.</li>
<li><strong>Date sorting:</strong> The main catalogue is sorted by the date the request was closed (or publication date if no closing date is listed); the new reader is sorted by publication date. Records with no readable date come last. Results are not ranked by how well they match.</li>
<li><strong>Overlap &amp; paging:</strong> Each list counts records. A record can be in both lists, and records in the new reader are marked in the main catalogue. Each list has its own Next and Previous links, and the end of each list is marked.</li>
</ul>
<h2 id="filters">Filters</h2>
<p>The department filter applies to both lists. Department names are shown as the government catalogue prints them, so one department can appear under several spellings or names. Choose each one you need.</p>
<p>You can also scope by release year, for example <a href="/records?year=2025"><code>/records?year=2025</code></a>, or by dates with <code>from=YYYY-MM-DD</code> and <code>to=YYYY-MM-DD</code>, for example <a href="/records?from=2021-08-31&amp;to=2024-11-26"><code>/records?from=2021-08-31&amp;to=2024-11-26</code></a>. Dates in the wrong form are refused, not ignored.</p>
<p>Requester type (for example <a href="/records?source_type=Media">Media</a> or <a href="/records?source_type=Political%20Party">Political Party</a>) is the kind of person or group that asked for the records. Only the main catalogue has it, so the new reader shows no records while it is selected.</p>
<p>Only the new reader can filter by redactions and reading quality, for example <a href="/records?redaction_presence=present">records with redactions</a>. A reading-quality filter finds records with at least one passage read at that level. It is not a grade for the whole record. The redaction filter has two honest states: “Has redacted parts” means at least one passage or cell in this copy is marked as a redaction — a located box, a redaction typed inside a table, chart or diagram, or a printed redaction placeholder; “Redaction status unknown” means our copy carries no such marking, which is not a confirmation that nothing was withheld.</p>
<h2 id="full-text">Searching the full text yourself</h2>
<p>To be sure you have found every mention of something, download the text and search it on your own computer. Every record has a plain-text file at <code>/records/&lt;id&gt;.txt</code>, and <code>/sitemap.xml</code> links to lists of every record page. The text was read by a computer and can contain mistakes, so check the original PDF before you quote it.</p>
<h2 id="formats">Download formats</h2>
<p>Each record page links to its original PDF. The PDF is the official version. You can also download:</p>
<ul>
<li><code>/records/&lt;id&gt;.txt</code>: the plain text.</li>
<li><a href="/datasets">Data tables</a>: CSV, JSON and ZIP downloads of the tables found in released records.</li>
<li><code>/records/&lt;id&gt;.json</code>: the record in detail. For new-reader records this is each passage with its PDF page and reading quality. For other records it is the record details and a list of its pages.</li>
<li><code>/records/&lt;id&gt;/provenance.json</code>: where each passage came from in the PDF. This file exists only when the release publishes it for that record. Otherwise the address returns 404 with <code>{"error":"record_format_not_found"}</code>.</li>
<li><code>/api/records/&lt;id&gt;</code>: a short summary of the record.</li>
</ul>
<p>There is no Markdown version.</p>
<h2 id="email-privacy">Email addresses</h2>
<p>Out of respect for public servants and citizens named in released records, email addresses are partially masked (for example <code>C***@n***.ca</code>) across this web and API copy, including text files, data tables and ZIP downloads, to prevent automated spam scraping. Full names stay intact and searchable, and the linked official Nova Scotia PDF on every record page is unaltered.</p>
<h2 id="developers">For developers</h2>
<p>The full JSON API reference, cURL / Python / JavaScript examples, bulk downloads and MCP server guide live on the <a href="/developers">Developers</a> page, with the complete OpenAPI 3.1 schema at <a href="/openapi.json">/openapi.json</a>.</p>
<p>Summary of the search contract: <code>/api/search</code> returns <code>result_unit</code> (<code>record</code> in the new reader, <code>passage</code> in legacy mode with <code>query_notes</code>, <code>unsupported_filters</code> and <code>search_scope</code>; dual mode adds <code>compact_preview.results</code> paged by <code>compact_offset</code> and marks matches with <code>in_new_reader</code>) plus <code>matched_count_capped</code> and <code>facets_complete</code>.</p></div>`;
export function methodsContent(): string { return METHODS_CONTENT; }

function methodsPage(env: Env, method: string, theme: ThemeMode = "auto", returnPath = "/methods"): Response {
  const body = `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
  <title>About this site | ${escapeHtml(env.SITE_TITLE)}</title><style>${SITE_CSS}</style></head><body>
  <a class="skip" href="#main">Skip to main content</a>${siteHeader("about", theme, returnPath)}<main id="main" class="wrap">${METHODS_CONTENT}</main>${SITE_FOOTER}</body></html>`;
  return new Response(method === "HEAD" ? null : body, { headers: HTML_HEADERS });
}

// Workers treat named module exports as entrypoints, so shared strings are exposed as functions.
export function siteCss(): string { return SITE_CSS; }
export function siteFooter(): string { return SITE_FOOTER; }
