import type { Env } from "./index.ts";
import { warningText } from "../../../record-artifacts/src/notices.ts";
import { siteCss, siteFooter, siteHeader, hero, methodsContent, departmentLink, renderQueryNotes, pageScanRoute, pageScanResponse } from "./index.ts";
import { canonicalExemption, compactSearch, memberRecord, membershipScope, QueryError, repairGlue, requestNumberLike } from "./compact-search.ts";
import type { CompactRecord } from "./compact-search.ts";
import { ID, IntegrityError, ArtifactUnavailable, STORE_SCHEMA, readyRelease, releaseFacets, recordManifest, recordQuality, datasetsReady, stillActive, streamObject, validDatasetId, type Descriptor, type RecordManifest, type ReadyRelease } from "./compact-integrity.ts";

const NO_STORE = { "cache-control": "no-store", "x-content-type-options": "nosniff" };
/** Public 200s bound to one release. The edge may store them (its key names the active release);
 * errors, /health and fallbacks for unavailable artifacts keep no-store. */
export const RELEASE_CACHE = "public, max-age=0, must-revalidate";
function released(response: Response): Response {
  if (response.status === 200 || response.status === 304) response.headers.set("cache-control", RELEASE_CACHE);
  return response;
}
function json(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), { status, headers: { ...NO_STORE, "content-type": "application/json; charset=utf-8" } });
}
function escape(value: string): string {
  return value.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
}
function route(record: CompactRecord): string { return `/records/${encodeURIComponent(record.record_id)}`; }
export function publicRecord(record: CompactRecord) {
  return {
    record_id: record.record_id, artifact_version: record.artifact_version, title: record.title,
    request_number: record.request_number, organization: record.organization, published_date: record.published_date,
    official_source_url: record.official_source_url, official_pdf_url: record.official_pdf_url,
    quality: recordQuality(record), canonical_route: route(record),
    search_version: record.search_version, hit_anchor: record.hit_anchor ?? null,
    hit_layer: record.hit_layer ?? null, hit_excerpt: record.hit_excerpt ?? null,
    hit_url: record.hit_anchor ? `${route(record)}#${encodeURIComponent(record.hit_anchor)}` : null
  };
}
function sourceLink(url: string | null, label: string): string {
  if (!url) return "";
  // A malformed URL remains visible as metadata, never an executable href.
  try {
    const parsed = new URL(url);
    if (["https:", "http:"].includes(parsed.protocol) && !parsed.username && !parsed.password)
      return `<a class="ext" href="${escape(url)}" rel="noreferrer">${label}</a>`;
  } catch { /* Visible below. */ }
  return `<span>${label}: ${escape(url)}</span>`;
}
const READING: Record<string, string> = {
  embedded_exact: "Text from the PDF file", good_ocr: "Read automatically from a scan: check the original PDF", usable_ocr: "Read automatically from a scan: mostly readable",
  weak_ocr: "Read from a scan: poor, may be garbled", poor_ocr: "Read from a scan: poor, may be garbled",
  unusable_ocr: "Read from a scan: unreadable", mixed: "Mixed reading quality"
};
const CONFIDENCE: Record<string, string> = { low: "low machine confidence", medium: "medium machine confidence", high: "high machine confidence" };
function warningsOf(record: CompactRecord): Array<string> {
  return recordQuality(record).public_warning;
}
/** Every distinct record notice in plain words, plus the reading rating. Used where no reader page exists. */
export function quality(record: CompactRecord): string {
  const q = recordQuality(record);
  const notices = [...new Set(warningsOf(record).map((w) => warningText(String(w))))];
  const reading = Object.hasOwn(READING, q.ocr_quality) ? READING[q.ocr_quality] : "Reading quality not rated";
  const confidence = Object.hasOwn(CONFIDENCE, q.confidence_bucket) ? CONFIDENCE[q.confidence_bucket] : "confidence not rated";
  return `<aside class="record-notices-plain" aria-label="Notes about this copy"><ul>${notices.map((t) => `<li>${escape(t)}</li>`).join("")}</ul>
    <p class="hint">${escape(reading)} · ${escape(confidence)}</p></aside>`;
}
// exemption_cited: information was withheld and a section number printed in its place.
const FLAG_REDACTED = new Set(["redaction_present", "exemption_cited"]);
const FLAG_TEXT = new Set(["ocr_not_quote_safe", "unknown", "extraction_limit_unclassified", "source_note_unverified", "value_text_mismatch", "table_values_uncertain"]);
const FACET_PARAMS = ["redaction_presence", "ocr_quality", "exemption", "has_tables", "has_visuals"];
/** "20(1)" → "s. 20(1)"; the stored value stays the bare code. */
function exemptionLabel(code: string): string {
  return `s. ${canonicalExemption(code)}`;
}
/** Card flags summarise the record notices; the full list is on the record page. */
export function flags(record: CompactRecord, list = "/records"): string {
  const codes = warningsOf(record).map(String);
  const out: string[] = [];
  if (codes.some((c) => FLAG_REDACTED.has(c))) out.push(`<li class="flag flag--redacted"><a href="${list}?redaction_presence=present" title="All records with redacted parts">Has redacted parts</a></li>`);
  if (codes.some((c) => FLAG_TEXT.has(c))) out.push('<li class="flag flag--caution">Text may have mistakes</li>');
  if (codes.some((c) => !FLAG_REDACTED.has(c) && !FLAG_TEXT.has(c) && c !== "redaction_screening_limited")) out.push('<li class="flag">Some parts not shown here</li>');
  return out.length ? `<ul class="flags" aria-label="Notes about this record">${out.join("")}</ul>` : "";
}
function department(raw: string): string {
  const m = /^[A-Z][A-Z0-9&]{1,7}, (.+)$/.exec(raw);
  return m ? m[1]! : raw;
}
function shortDate(value: string): string {
  if (/^\d{4}-\d{2}-\d{2}/.test(value)) {
    const d = new Date(value.slice(0, 10) + "T00:00:00Z");
    if (Number.isFinite(d.valueOf())) return `<time datetime="${escape(value)}">${new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" }).format(d)}</time>`;
  }
  return escape(value);
}
/** Mark whole-word query matches inside an already escaped excerpt. */
function highlight(excerpt: string, query: string): string {
  let html = escape(excerpt);
  const words = [...new Set(query.toLowerCase().split(/\s+/).map((w) => w.replace(/^["']+|["']+$/g, "")).filter((w) => w.length > 1))];
  for (const w of words) {
    const pattern = escape(w).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    html = html.replace(new RegExp(`(^|[^\\p{L}\\p{N}&#])(${pattern})(?=$|[^\\p{L}\\p{N}])`, "giu"), "$1<mark>$2</mark>");
  }
  return html;
}
/** Honest filter labels (#167): the stored value is `unknown`, which means our scan found no
 * redaction box, never that someone confirmed nothing was withheld. */
const REDACTION_LABEL: Record<string, string> = { present: "Has redacted parts", unknown: "Redaction status unknown" };
const REDACTION_HINT: Record<string, string> = {
  present: "At least one passage or cell in this copy is marked as a redaction.",
  unknown: "No passage or cell in this copy is marked as a redaction. That is not a confirmation that nothing was withheld.",
};
/** The catalogue prints a department name after its code (`JUS, Justice`). One row drops the
 * first letter (`JUS, ustice`), which read as a duplicate option (#167). The value stays exact —
 * the filter is an exact match, so every count stays true — and the option says why it is there. */
function departmentOptions(
  facets: Array<{ facet: string; value: string; result_count: number }>,
  selected: string,
  complete: boolean,
): string {
  const parts = facets.filter((f) => f.facet === "organization").map((f) => {
    const m = /^([A-Z][A-Z0-9&]{1,7}),\s*(.+)$/.exec(f.value);
    return { ...f, code: m?.[1] ?? "", name: m?.[2] ?? f.value };
  });
  const dropped = new Set(parts.filter((p) => p.code && parts.some((other) =>
    other !== p && other.code === p.code && other.name.length === p.name.length + 1 &&
    other.name.slice(1).toLowerCase() === p.name.toLowerCase())).map((p) => p.value));
  return parts.map((f) => {
    const count = complete ? ` (${f.result_count})` : "";
    const note = dropped.has(f.value) ? " — as the catalogue prints it" : "";
    const title = dropped.has(f.value) ? ' title="The government catalogue prints this department name this way."' : "";
    return `<option value="${escape(f.value)}"${f.value === selected ? " selected" : ""}${title}>${escape(f.value)}${count}${note}</option>`;
  }).join("");
}
/**
 * New-reader-only filters as links with record counts from the same filtered set: redactions
 * and reading quality. Each link keeps every other parameter and resets the new reader's
 * paging. Values with no plain label keep their machine code, never a guessed one. When the
 * counts are incomplete (`facets_complete: false`: too many matches to count within the read
 * bound, so `facets` are the release-wide values), the links stay and the counts are left out.
 */
export function facetLinks(facets: Array<{ facet: string; value: string; result_count: number }>, params: URLSearchParams, list: string, fragment: string, offsetParam = "offset", complete = true, bare = false): string {
  const group = (facet: string, label: string, name: (value: string) => string) => {
    const values = facets.filter((f) => f.facet === facet);
    if (!values.length) return "";
    const raw = params.get(facet);
    const current = raw && facet === "exemption" ? canonicalExemption(raw) : raw;
    const href = (value: string | null) => {
      const next = new URLSearchParams(params); next.delete(offsetParam);
      if (value === null) next.delete(facet); else next.set(facet, value);
      return `${list}?${escape(next.toString())}${fragment}`;
    };
    const hint = (f: { value: string }) => (facet === "redaction_presence" ? REDACTION_HINT[f.value] : undefined);
    const items = values.map((f) => `<li><a href="${href(f.value)}"${f.value === current ? ' aria-current="true"' : ""}${hint(f) ? ` title="${escape(hint(f)!)}"` : ""}>${escape(name(f.value))}${complete ? ` (${f.result_count})` : ""}</a></li>`);
    if (current) items.push(`<li><a href="${href(null)}">Any</a></li>`);
    return `<p class="label">${label}</p><ul>${items.join("")}</ul>`;
  };
  const body = group("redaction_presence", "Redactions", (v) => REDACTION_LABEL[v] ?? v) +
    group("ocr_quality", "Reading quality (records with at least one passage at this level)", (v) => Object.hasOwn(READING, v) ? READING[v]! : v === "unknown" ? "Not rated" : v) +
    group("exemption", "Exemption cited (records with the section printed on at least one page)", (v) => exemptionLabel(v)) +
    group("has_tables", "Tables", () => "Has data tables") +
    group("has_visuals", "Charts and images", () => "Has charts or page images");
  if (!body) return "";
  // Inside the merged "Filter & sort" disclosure (#130) the groups render without their own one.
  if (bare) return `<div class="facet-links facet-links--bare">${body}</div>`;
  const open = FACET_PARAMS.some((k) => params.get(k)) ? " open" : "";
  return `<details class="facet-links"${open}><summary>Filter by redactions, exemptions, tables, charts or reading quality</summary><div>${body}</div></details>`;
}
/** One new-reader search result, as in the design's search mockup. */
export function resultCard(record: CompactRecord, query: string, list = "/records", copies?: CopyGroup): string {
  const href = route(record);
  // Eyebrow reads "Request <num> · Department · Released <date>"; the cleaned request
  // description is the card heading (#130), clamped in CSS.
  const meta = [record.request_number && requestNumberLike(record.request_number) ? `<span>Request <a class="scope-link" href="${list}?q=${encodeURIComponent(record.request_number)}" title="Search for this request number">${escape(record.request_number)}</a></span>` : "",
    departmentLink(record.organization, "organization", record.organization ? department(record.organization) : undefined, list),
    record.published_date ? `<span>Released ${shortDate(record.published_date)}${yearLink(record.published_date, list)}</span>` : "",
    copies ? `<span class="meta-badge">Portal ID ${escape(record.record_id)}</span>` : ""].filter(Boolean).join("");
  // A catalogue row may hold a document title in the request-number field: never prefix that
  // with "Request" (#167). The title then stands as the card's own heading.
  const requestNumber = record.request_number && requestNumberLike(record.request_number) ? record.request_number : "";
  const described = !!record.title && record.title !== record.request_number;
  const name = described ? repairGlue(record.title!) : requestNumber ? `Request ${requestNumber}` : repairGlue(record.title || record.request_number || record.record_id);
  const snippet = record.hit_excerpt ? `<blockquote class="result-snippet"><p>“${highlight(record.hit_excerpt, query)}”</p><footer>` +
    `<span>${record.hit_layer === "metadata" ? "Match in the record details" : "Match in document text"}</span>` +
    `${record.hit_anchor ? `<a href="${href}#${encodeURIComponent(record.hit_anchor)}">Read this passage</a>` : ""}</footer></blockquote>` : "";
  return `<li class="result"><p class="result-meta">${meta}</p><h3 class="result-title"><a href="${href}">${escape(name)}</a></h3>` +
    `${copies ? `<p class="result-copy ui">${escape(copyText(copies, record.record_id))}</p>` : ""}` +
    `${snippet}${flags(record, list)}${links(record)}</li>`;
}

/** A peer record on the same result page that shares this record's request number (#177). */
export interface CopyGroup {
  request_number: string;
  /** Every member carries the same title, so they read as copies of one release. */
  same_title: boolean;
  /** Number of peers sharing this request number on the current page (>= 2). */
  peer_count: number;
}
/**
 * Records that share a request number appear as separate records by design (`2024-02761-ECC`
 * three times, identical PDF). Nothing is merged, hidden or dropped: a card whose request
 * number another card on the list also carries says so and shows its unique portal ID so
 * repeat entries are clearly distinguishable (#177, #188).
 *
 * The note carries no ordinal ("Record 1 of 3"): results page at 25, and the pager appends
 * the next page into the same list, so an ordinal computed from one page would contradict
 * the cards next to it. Keyed on the request number the result rows already carry (0 extra reads).
 */
export function copyGroups(results: CompactRecord[]): Map<string, CopyGroup> {
  const groups = new Map<string, CompactRecord[]>();
  for (const record of results) {
    const key = (record.request_number ?? "").trim();
    if (!key || !requestNumberLike(key)) continue;
    groups.set(key, [...(groups.get(key) ?? []), record]);
  }
  const out = new Map<string, CopyGroup>();
  for (const [request_number, members] of groups) {
    if (members.length < 2) continue;
    // An empty title is not evidence of the same title.
    const titled = members.map((r) => (r.title ?? "").trim()).filter(Boolean);
    const same_title = titled.length === members.length && titled.every((t) => t === titled[0]);
    for (const record of members) out.set(record.record_id, { request_number, same_title, peer_count: members.length });
  }
  return out;
}
function copyText(c: CopyGroup, recordId: string): string {
  if (c.peer_count > 2) {
    return c.same_title
      ? `Multiple records in this list share request number ${c.request_number} and the same title (portal ID ${recordId}). They are kept as separate records.`
      : `Multiple records in this list share request number ${c.request_number} (portal ID ${recordId}). They are kept as separate records.`;
  }
  return c.same_title
    ? `Another record in this list has request number ${c.request_number} and the same title (portal ID ${recordId}). They are kept as separate records.`
    : `Another record in this list has request number ${c.request_number} (portal ID ${recordId}). It is a separate record, and both stay listed.`;
}
function yearLink(date: string, list: string): string {
  const year = /^(\d{4})-/.exec(date)?.[1];
  return year ? ` <a class="scope-link" href="${list}?year=${year}" title="All records released in ${year}">All ${year}</a>` : "";
}
/** Filter params the refine form has no control for; it carries them as hidden inputs. */
const CARRIED_PARAMS = ["from", "to", "source_type", "public_warning", "ocr_quality", "confidence_bucket", "redaction_presence", "source_availability", "exemption", "has_tables", "has_visuals", "limit"];
/** Collect human-readable labels for every active filter so both chips and "Now:" stay in sync. */
function activeFilterItems(params: URLSearchParams): Array<[string, string[], string]> {
  const org = params.get("organization") || params.get("decision_maker");
  const value = (key: string) => params.get(key) || "";
  const chips: Array<[string, string[], string]> = [];
  if (org) chips.push([department(org), ["organization", "decision_maker"], "department"]);
  if (value("year")) chips.push([`Released in ${value("year")}`, ["year"], "year"]);
  if (value("from")) chips.push([`From ${value("from")}`, ["from"], "start date"]);
  if (value("to")) chips.push([`To ${value("to")}`, ["to"], "end date"]);
  if (value("redaction_presence")) chips.push([REDACTION_LABEL[value("redaction_presence")] ?? value("redaction_presence"), ["redaction_presence"], "redactions"]);
  if (value("exemption")) chips.push([exemptionLabel(value("exemption")), ["exemption"], "exemption"]);
  if (value("has_tables")) chips.push(["Has data tables", ["has_tables"], "tables"]);
  if (value("has_visuals")) chips.push(["Has charts or page images", ["has_visuals"], "charts and images"]);
  if (value("ocr_quality")) chips.push([Object.hasOwn(READING, value("ocr_quality")) ? READING[value("ocr_quality")]! : value("ocr_quality"), ["ocr_quality"], "reading quality"]);
  for (const key of ["source_type", "public_warning", "confidence_bucket", "source_availability"])
    if (value(key)) chips.push([`${key.replace(/_/g, " ")}: ${value(key)}`, [key], key.replace(/_/g, " ")]);
  return chips;
}
/** Removable active-filter chips: each link drops one filter (and paging), keeping the rest. */
function filterChips(params: URLSearchParams, list: string): string {
  const chips = activeFilterItems(params);
  if (!chips.length) return "";
  const chipHref = (drop: string[]) => {
    const next = new URLSearchParams(params);
    for (const key of [...drop, "offset"]) next.delete(key);
    const text = next.toString();
    return `${list}${text ? `?${escape(text)}` : ""}#results-section`;
  };
  const clearParams = new URLSearchParams();
  if (params.get("q")) clearParams.set("q", params.get("q")!);
  if (params.get("sort")) clearParams.set("sort", params.get("sort")!);
  const clearQs = clearParams.toString();
  const clearHref = `${list}${clearQs ? `?${escape(clearQs)}` : ""}#results-section`;
  return `<p class="active-filters" aria-label="Active filters">${chips.map(([label, drop, what]) =>
    `<a class="filter-chip filter-chip--active" href="${chipHref(drop)}" aria-label="Remove ${escape(what)} filter: ${escape(label)}">${escape(label)} <span aria-hidden="true">×</span></a>`).join(" ")} <a class="filter-chip filter-chip--clear" href="${clearHref}">Clear all</a></p>`;
}
type NavKey = "search" | "browse" | "about" | "";
type ThemeMode = "light" | "dark" | "auto";
/** Same cookie the shell's theme switch sets; the shell stamps the page, this marks the switch. */
function themeOf(request: Request): ThemeMode {
  const m = /(?:^|;\s*)nsfoi_theme=(light|dark|auto)(?:;|$)/.exec(request.headers.get("cookie") ?? "");
  return (m?.[1] as ThemeMode | undefined) ?? "auto";
}
export function links(record: CompactRecord): string {
  const out = [sourceLink(record.official_pdf_url, "Original PDF"), sourceLink(record.official_source_url, "Government page")].filter(Boolean).join("");
  return `<p class="result-links">${out || "<span>No official link is recorded for this record.</span>"}</p>`;
}
export function downloads(record: CompactRecord): string {
  return `<p class="downloads"><a href="${route(record)}.txt">Plain text</a> <a href="${route(record)}.json">Record details (JSON)</a>${record.official_pdf_url ? ` ${sourceLink(record.official_pdf_url, "Original PDF")}` : ""}</p>`;
}
function page(title: string, content: string, method: string, scriptSrc?: string, shell: { current?: NavKey; theme?: ThemeMode; returnPath?: string } = {}): Response {
  const csp = scriptSrc
    ? "default-src 'none'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    : "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'";
  const scriptTag = scriptSrc ? `<script src="${escape(scriptSrc)}" defer></script>` : "";
  return new Response(method === "HEAD" ? null : `<!doctype html><html lang="en-CA"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark">
    <title>${escape(title)}</title><link rel="stylesheet" href="/assets/compact-catalog.css?v=20261219-w5a">${scriptTag}</head><body>
    <a class="skip" href="#main">Skip to main content</a>${siteHeader(shell.current ?? "", shell.theme ?? "auto", shell.returnPath ?? "/")}<main id="main" class="wrap">${content}</main>${siteFooter()}</body></html>`, {
    headers: { ...NO_STORE, "content-type": "text/html; charset=utf-8", "content-security-policy": csp }
  });
}

// Explicit click-only "Load more records" progressive enhancement (#188): never auto-appends
// on scroll so readers can always reach the footer and TMC Solutions reveal without being pushed down.
const RECORDS_PAGER_JS = `(() => {
  const list = document.querySelector(".result-list");
  const pager = document.querySelector(".pager");
  const rangeEl = document.getElementById("shown-range");
  if (!list || !pager) return;
  let loading = false;

  async function loadNext(nextLink) {
    if (loading || !nextLink) return;
    const href = nextLink.getAttribute("href");
    if (!href) return;
    loading = true;
    const step = Number(nextLink.dataset.step || "25") || 25;
    const origText = nextLink.textContent;
    nextLink.textContent = "Loading more records…";
    nextLink.setAttribute("aria-busy", "true");
    try {
      const res = await fetch(href, { headers: { "x-requested-with": "foipop-pager" } });
      if (!res.ok) throw new Error("HTTP " + res.status);
      const html = await res.text();
      const doc = new DOMParser().parseFromString(html, "text/html");
      const newItems = doc.querySelectorAll(".result-list > li.result");
      const frag = document.createDocumentFragment();
      newItems.forEach((li) => frag.appendChild(document.importNode(li, true)));
      list.appendChild(frag);
      const start = Number((rangeEl && rangeEl.dataset.start) || "1");
      const count = list.querySelectorAll(":scope > li.result").length;
      const end = start + count - 1;
      const rangeText = start + "\\u2013" + end;
      if (rangeEl) {
        rangeEl.textContent = rangeText;
        // An open-ended total ("200+") is only a floor; never show fewer than are listed.
        const totalEl = document.getElementById("shown-total");
        if (totalEl && totalEl.hasAttribute("data-open") && end >= Number(totalEl.textContent.replace(/\\D/g, ""))) {
          totalEl.textContent = end.toLocaleString("en-CA") + "+";
        }
      }
      const nextPagerLink = doc.querySelector('.pager a[rel="next"]');
      const totalEl = document.getElementById("shown-total");
      if (nextPagerLink && newItems.length > 0) {
        nextLink.setAttribute("href", nextPagerLink.getAttribute("href") || "");
        nextLink.textContent = "Load " + step + " more " + (step === 1 ? "record" : "records");
        nextLink.removeAttribute("aria-busy");
      } else {
        if (totalEl && totalEl.hasAttribute("data-open")) {
          totalEl.textContent = end.toLocaleString("en-CA");
          totalEl.removeAttribute("data-open");
        }
        const done = document.createElement("span");
        done.className = "end-of-results";
        done.textContent = "End of results";
        nextLink.replaceWith(done);
      }
      const pagerRange = document.getElementById("pager-range");
      if (pagerRange) {
        pagerRange.textContent = "Showing " + rangeText + (totalEl ? " of " + totalEl.textContent : "");
      }
    } catch {
      nextLink.textContent = origText || ("Load " + step + " more " + (step === 1 ? "record" : "records"));
      nextLink.removeAttribute("aria-busy");
    } finally {
      loading = false;
    }
  }

  const initialNext = pager.querySelector('a[rel="next"]');
  if (initialNext) {
    const step = Number(initialNext.dataset.step || "25") || 25;
    initialNext.textContent = "Load " + step + " more " + (step === 1 ? "record" : "records");
    initialNext.addEventListener("click", (ev) => {
      ev.preventDefault();
      loadNext(initialNext);
    });
  }
})();\n`;

// Catalogue/shell only, the design target's shared tokens and components (SITE_CSS in index.ts).
// Record artifact CSS remains renderer-owned and manifest-served.
export const CATALOG_CSS = siteCss() + `
.record-notices-plain { border: 1px solid var(--line); border-inline-start: 4px solid var(--caution); border-radius: var(--radius); background: var(--caution-bg); padding: var(--s-xs) var(--s-s); display: grid; gap: var(--s-3xs); max-inline-size: 52rem; }
.record-notices-plain ul { padding-inline-start: 1.15rem; display: grid; gap: var(--s-3xs); }
main.wrap > h1 { margin-block: var(--s-l) var(--s-s); }
main.wrap > p, main.wrap > aside { margin-block: var(--s-xs); }`;

// A dataset download names record, dataset, optional pinned revision and optional
// content-addressed object. Nothing here is a filesystem path: every segment is
// matched by a closed grammar, so traversal cannot reach a key. The route extension is
// the shared public grammar: `.json` is `json`, `.csv` is `long_csv` and `.wide.csv`
// is the optional `wide_csv`. A pinned revision with no suffix is the table's own page
// (`html`), which the record page links instead of embedding the whole table.
type DatasetFormat = "json" | "long_csv" | "wide_csv" | "html";
type DatasetSelection = { datasetId: string; revision?: string; object?: string; format?: DatasetFormat };
function datasetRequest(resource: string): DatasetSelection | null {
  const match = /^datasets\/(.+)$/.exec(resource);
  if (!match) return null;
  let rest = match[1]!;
  let format: DatasetFormat | undefined;
  // Strip the content suffix before reading any segment, so `name.wide.csv` can never
  // be mistaken for a dataset whose id is `name.wide` (nor `name.csv` for `name`).
  if (rest.endsWith(".wide.csv")) { format = "wide_csv"; rest = rest.slice(0, -9); }
  else if (rest.endsWith(".csv")) { format = "long_csv"; rest = rest.slice(0, -4); }
  else if (rest.endsWith(".json")) { format = "json"; rest = rest.slice(0, -5); }
  const parts = rest.split("/");
  // dataset_id is percent-encoded in URLs (anchors contain `:`); decode exactly once.
  let datasetId: string | null;
  try { datasetId = decodeURIComponent(parts[0] ?? ""); } catch { return null; }
  if (!validDatasetId(datasetId)) return null;
  const revision = parts[1];
  if (parts.length === 1) return format ? { datasetId, format } : null;
  if (parts.length === 2) return /^[a-f0-9]{64}$/.test(revision ?? "") ? { datasetId, revision: revision!, format: format ?? "html" } : null;
  if (parts.length === 4 && parts[2] === "objects" && !format && /^[a-f0-9]{64}$/.test(revision ?? "") && /^[a-f0-9]{64}$/.test(parts[3]!))
    return { datasetId, revision: revision!, object: parts[3]! };
  return null;
}

// `dataset_id` is anchor-derived and may carry `:`, which is not a safe filename character
// everywhere. Only [a-z0-9._-] survives; the pinned revision is shortened to its first 8
// hex digits, and the suffix comes from the closed content format, never user input.
function datasetFilename(selection: DatasetSelection, contentType: string): string {
  const base = selection.datasetId.replace(/[^a-z0-9._-]/g, "-");
  const pinned = selection.revision ? `.${selection.revision.slice(0, 8)}` : "";
  if (selection.format === "wide_csv") return `${base}${pinned}.wide.csv`;
  if (selection.format === "long_csv" || (selection.object && contentType === "text/csv")) return `${base}${pinned}.csv`;
  if (selection.object && contentType === "text/html") return `${base}${pinned}.html`;
  return `${base}${pinned}.json`;
}

// release -> record -> dataset -> object. The record manifest already proves release
// and record membership; the dataset must be declared in it and the pinned revision
// must match before any bytes are opened. Missing member objects are 404, never a shell.
async function datasetResponse(request: Request, env: Env, ready: ReadyRelease, manifest: RecordManifest, selection: DatasetSelection): Promise<Response> {
  const member = (manifest.datasets ?? []).find((dataset) => dataset.dataset_id === selection.datasetId);
  if (!member) { await stillActive(env, ready); return json({ error: "dataset_not_found" }, 404); }
  if (selection.revision && member.revision !== selection.revision) {
    await stillActive(env, ready); return json({ error: "dataset_revision_not_found" }, 404);
  }
  const variants = selection.object
    ? Object.values(member.formats).flat().filter((descriptor) => descriptor.sha256 === selection.object)
    : member.formats[selection.format!] ?? [];
  if (!variants.length) {
    await stillActive(env, ready);
    return json({ error: selection.object ? "dataset_object_not_found" : "dataset_format_not_found" }, 404);
  }
  let response: Response;
  try { response = await streamObject(request, env, ready, variants); }
  catch (error) {
    if (error instanceof ArtifactUnavailable) { await stillActive(env, ready); return json({ error: "dataset_unavailable" }, 404); }
    throw error;
  }
  response.headers.set("x-foipop-dataset-id", member.dataset_id);
  response.headers.set("x-foipop-dataset-revision", member.revision);
  // The table page is read in the browser; only the data files are attachments.
  if (selection.format === "html") return response;
  // Saved filename is derived only from declared identifiers and the content format,
  // so a download is named for its dataset instead of the browser's route guess.
  response.headers.set("content-disposition",
    `attachment; filename="${datasetFilename(selection, variants[0]!.content_type.split(";")[0]!)}"`);
  return response;
}

async function handle(request: Request, env: Env, base: string): Promise<Response> {
  const url = new URL(request.url);
  const ready = await readyRelease(env);
  const releaseId = ready.state.active_release_id;
  const method = request.method;
  const shell = { theme: themeOf(request), returnPath: `${base}${url.pathname}${url.search}` };
  if (url.pathname === "/health") {
    await stillActive(env, ready);
    return json({ ok: true, schemaVersion: STORE_SCHEMA, release: { ok: true, configuredReleaseId: env.PUBLIC_RELEASE_ID, activeReleaseId: releaseId } });
  }
  if (url.pathname === "/assets/compact-catalog.css") {
    await stillActive(env, ready);
    return released(new Response(method === "HEAD" ? null : CATALOG_CSS, { headers: { ...NO_STORE, "content-type": "text/css; charset=utf-8" } }));
  }
  if (url.pathname === "/assets/records-pager.js") {
    return new Response(method === "HEAD" ? null : RECORDS_PAGER_JS, {
      headers: { "content-type": "application/javascript; charset=utf-8", "cache-control": "public, max-age=86400", "x-content-type-options": "nosniff" }
    });
  }
  if (url.pathname === "/methods") {
    await stillActive(env, ready);
    return released(page(`About this site | ${env.SITE_TITLE}`, methodsContent(), method, undefined, { ...shell, current: "about" }));
  }
  if (["/", "/records", "/api/search", "/records/facets.json"].includes(url.pathname)) {
    const result = await compactSearch(env.DB, url, membershipScope(ready), () => releaseFacets(env, ready.layout));
    await stillActive(env, ready);
    if (url.pathname === "/api/search") return released(json({ ...result, release_id: releaseId, results: result.results.map(publicRecord) }));
    if (url.pathname === "/records/facets.json") return released(json({ release_id: releaseId, facets: result.facets }));
    const selectedOrganization = url.searchParams.get("organization") ?? url.searchParams.get("decision_maker") ?? "";
    // Counts are shown only when they are complete for this filtered set (facets_complete).
    const options = departmentOptions(result.facets, selectedOrganization, result.facets_complete);
    // Links stay under the path this page was served from (the explicit preview is
    // /compact-preview/records), so paging never switches to another population.
    const list = `${base}/records`;
    const copies = copyGroups(result.results);
    const next = new URLSearchParams(url.searchParams); next.set("offset", String(result.offset + result.limit));
    const previous = new URLSearchParams(url.searchParams); previous.set("offset", String(Math.max(0, result.offset - result.limit)));
    const sort = result.sort;
    const sortLabel = sort === "oldest" ? "oldest first" : "newest first";
    const flipped = new URLSearchParams(url.searchParams); flipped.delete("offset"); flipped.set("sort", sort === "oldest" ? "newest" : "oldest");
    const sortToggle = `<a class="sort-toggle" href="${list}?${escape(flipped.toString())}#results-section" title="Change the order">${sortLabel}</a>`;
    const range = result.results.length ? `${result.offset + 1}–${result.offset + result.results.length}` : "0";
    const totalLabel = result.matched_count !== null && result.matched_count !== undefined
      ? (result.matched_count_capped ? `${result.matched_count.toLocaleString("en-CA")}+` : result.matched_count.toLocaleString("en-CA"))
      : (result.has_more ? `${(result.offset + result.results.length).toLocaleString("en-CA")}+` : "");
    const countLine = result.results.length
      ? `Showing <span id="shown-range" data-start="${result.offset + 1}">${range}</span>${totalLabel ? ` of <span id="shown-total"${totalLabel.endsWith("+") ? " data-open" : ""}>${totalLabel}</span>` : ""} ${result.query ? "matching records" : "records"} · sorted by release date, ${sortToggle}`
      : `0 matching records`;
    const pagerRange = result.results.length
      ? `<span class="range" id="pager-range">Showing ${range}${totalLabel ? ` of ${totalLabel}` : ""}</span>`
      : "";
    const pager = [
      pagerRange,
      result.offset > 0 ? `<a class="button button--quiet" rel="prev" href="${list}?${escape(previous.toString())}">Previous results</a>` : "",
      result.has_more ? `<a class="button button--quiet" rel="next" data-step="${result.limit}" href="${list}?${escape(next.toString())}">Load ${result.limit} more ${result.limit === 1 ? "record" : "records"}</a>` : result.results.length ? `<span class="end-of-results">End of results</span>` : ""
    ].filter(Boolean).join(" ");
    const items = result.results.map((r) => resultCard(r, result.query, list, copies.get(r.record_id))).join("");
    const noMatches = result.offset > 0
      ? `<p>There are no more records after ${result.offset}. This is the end of the list.</p>`
      : result.query
      ? `<p>No records match “${escape(result.query)}”.</p><p>Check the spelling, or try fewer or different words.</p><p><a href="${list}">Browse all records</a></p>`
      : `<p>No records match these filters. Try removing a filter.</p><p><a href="${list}">Browse all records</a></p>`;
    const carried = CARRIED_PARAMS.flatMap((key) => url.searchParams.getAll(key).filter(Boolean).map((v) => `<input type="hidden" name="${key}" value="${escape(v)}">`)).join("");
    // A year and a from/to range conflict; with a range active the range chip is the control.
    const yearValue = url.searchParams.get("year") ?? "";
    const yearControl = url.searchParams.get("from") || url.searchParams.get("to") ? ""
      : `<label>Year released<input name="year" type="text" inputmode="numeric" pattern="\\d{4}" maxlength="4" size="4" placeholder="Any" value="${escape(yearValue)}"></label>`;
    const facetGroups = facetLinks(result.facets, url.searchParams, list, "#results-section", "offset", result.facets_complete, true);
    const activeLabels = activeFilterItems(url.searchParams).map(([label]) => label);
    const nowText = activeLabels.length ? `${activeLabels.join(" · ")} · ${sortLabel}` : `all departments · ${sortLabel}`;
    // Keep Filter & sort collapsed on arrival even when facets are active so active chips and
    // Result #1 stay above the fold (#188).
    const filters = `<details class="refine-wrap"><summary>Filter &amp; sort <span class="now">Now: ${escape(nowText)}</span></summary>
      <div class="refine">${carried}<label>Department<select name="organization"><option value="">All departments</option>${options}</select></label>
      <label>Order<select name="sort"><option value="newest"${sort === "newest" ? " selected" : ""}>Newest first</option><option value="oldest"${sort === "oldest" ? " selected" : ""}>Oldest first</option></select></label>
      ${yearControl}<button type="submit">Update results</button></div>${facetGroups}</details>`;
    // The typed query, quotes included, goes back into the box so a phrase search re-submits as one.
    const shownQuery = result.phrase ? `"${result.phrase}"` : result.query;
    const compactHeading = !result.query && activeLabels.length
      ? (activeLabels.length === 1 ? `Records · ${activeLabels[0]}` : "Filtered records")
      : "";
    return released(page(env.SITE_TITLE, `${hero(result.query, filters, list, shownQuery, compactHeading)}${renderQueryNotes(url.searchParams.get("q") ?? "")}
      <section class="result-section" id="results-section" aria-labelledby="results"><header><h2 id="results">Records</h2><p>${countLine}</p></header>
      ${filterChips(url.searchParams, list)}
      ${items ? `<ol class="result-list">${items}</ol>` : noMatches}
      <nav class="pager" aria-label="Result pages">${pager}</nav></section>`, method, "/assets/records-pager.js?v=20261219-w5a", { ...shell, current: url.pathname === "/" || result.query ? "search" : "browse" }));
  }
  const match = /^\/(api\/)?records\/([a-z0-9][a-z0-9-]{0,63})(?:\.(html|txt|json)|\/(.*))?$/.exec(url.pathname);
  if (!match || !ID.test(match[2])) return json({ error: "not_found" }, 404);
  const [, api, recordId, extension, suffix] = match;
  // Only defined formats and a digest handle are routes. No suffix maps to a key.
  const formats: Record<string, string> = {
    "": "html", html: "html", "index.html": "html", txt: "text", "text.txt": "text",
    json: "json", "meta.json": "json", "record.json": "json", "reader": "json", "provenance.json": "provenance"
  };
  const resource = extension ?? suffix ?? "";
  const asset = /^objects\/([a-f0-9]{64})$/.exec(resource);
  const dataset = datasetRequest(resource);
  const scan = !api && suffix ? pageScanRoute(`${recordId}/${suffix}`) : null;
  if (!(resource in formats) && !asset && !dataset && !scan) return json({ error: "not_found" }, 404);
  if (api && resource !== "" && resource !== "reader" && !dataset) return json({ error: "not_found" }, 404);
  // The table page is a reader page, not an API document.
  if (api && dataset?.format === "html") return json({ error: "not_found" }, 404);
  const record = await memberRecord(env.DB, membershipScope(ready), recordId);
  if (!record) { await stillActive(env, ready); return json({ error: "record_not_found" }, 404); }
  // Original-scan AVIF: only for a record this release serves.
  if (scan) { await stillActive(env, ready); return pageScanResponse(env, scan.objectKey, method); }
  // Availability recovery starts only AFTER release readiness and membership.
  // Integrity errors (including corrupt objects) never use this fallback.
  const unavailable = async () => {
    await stillActive(env, ready);
    if (asset) return json({ error: "artifact_unavailable" }, 404);
    if (!api && formats[resource] === "html") return page(record.title || record.record_id,
      `<h1 id="record">${escape(record.title || record.record_id)}</h1>${links(record)}${downloads(record)}${quality(record)}<p>The text of this record is not available right now. Use the original PDF.</p>`, method, undefined, { ...shell, current: "browse" });
    if (formats[resource] === "text") return new Response(method === "HEAD" ? null :
      `${record.title || record.record_id}\n${record.official_source_url ?? ""}\n${record.official_pdf_url ?? ""}\nThe text of this record is not available right now.\n${record.quality_json}\n`,
      { headers: { ...NO_STORE, "content-type": "text/plain; charset=utf-8" } });
    return json({ release_id: releaseId, availability: "artifact_unavailable", record: publicRecord(record) });
  };
  let manifest;
  try { manifest = await recordManifest(env, record, ready.layout); }
  catch (error) {
    if (error instanceof ArtifactUnavailable) {
      if (dataset) { await stillActive(env, ready); return json({ error: "dataset_unavailable" }, 404); }
      return unavailable();
    }
    throw error;
  }
  if (api && !resource) {
    await stillActive(env, ready);
    return released(json({ release_id: releaseId, record: publicRecord(record) }));
  }
  if (dataset) {
    // A record with a malformed or duplicated dataset block still renders and still serves
    // its own formats; only the dataset routes fail closed, never the whole record page.
    if (!datasetsReady(manifest)) { await stillActive(env, ready); return json({ error: "record_datasets_invalid" }, 503); }
    return released(await datasetResponse(request, env, ready, manifest, dataset));
  }
  const selectedAsset = asset ? manifest.assets.find((d) => d.sha256 === asset[1]) : null;
  const variants = asset ? (selectedAsset ? manifest.assets.filter((d) =>
    d.logical_sha256 === selectedAsset.logical_sha256 && d.content_type === selectedAsset.content_type) : []) : manifest.formats[formats[resource]];
  if (!variants?.length) {
    await stillActive(env, ready);
    if (!api && formats[resource] === "html") return released(page(record.title || record.record_id,
      `<h1>${escape(record.title || record.record_id)}</h1><p class="hint">NS-FOI is a research copy, not the official government source.</p>${links(record)}${downloads(record)}${quality(record)}<p>The text of this record is not shown here yet. Use the original PDF.</p>`, method, undefined, { ...shell, current: "browse" }));
    // When a release does not emit a separate provenance object, synthesize a verified record-level
    // provenance payload directly from the sealed manifest & D1 row (0 extra reads, #188).
    if (!api && formats[resource] === "provenance") {
      const formatDigests = Object.fromEntries(
        Object.entries(manifest.formats).map(([fmt, list]) => {
          const identity = list.find((d) => d.content_encoding === "identity") ?? list[0];
          return [fmt, identity ? { sha256: identity.logical_sha256, byte_size: identity.logical_byte_size, content_type: identity.content_type } : null];
        }),
      );
      const res = json({
        schema: "foipop.record-provenance/v1",
        release_id: releaseId,
        record_id: record.record_id,
        artifact_version: manifest.artifact_version,
        source_artifact_version: manifest.source_artifact_version,
        content_version: manifest.content_version ?? record.artifact_version,
        search_version: record.search_version,
        record_hash: manifest.record_hash,
        official_source_url: record.official_source_url,
        official_pdf_url: record.official_pdf_url,
        metadata: manifest.metadata,
        quality: recordQuality(record),
        formats: formatDigests,
        block_provenance_url: `${route(record)}.json`,
        note: "Per-block PDF page, PDF SHA-256, region and reading-quality provenance is included on every block in block_provenance_url.",
      }, 200);
      res.headers.set("x-foipop-release-id", releaseId);
      res.headers.set("x-foipop-record-id", record.record_id);
      res.headers.set("x-foipop-artifact-version", manifest.artifact_version);
      return released(res);
    }
    return json({ error: "record_format_not_found" }, 404);
  }
  let response;
  try { response = await streamObject(request, env, ready, variants); }
  catch (error) { if (error instanceof ArtifactUnavailable) return unavailable(); throw error; }
  response.headers.set("x-foipop-record-id", record.record_id);
  // The serving version covers rendered bytes; for a layout release it differs from the
  // D1 content version (record.artifact_version), which presentation changes never touch.
  response.headers.set("x-foipop-artifact-version", manifest.artifact_version);
  return released(response);
}

export async function compactFetch(request: Request, env: Env, options: { base?: string } = {}): Promise<Response> {
  let response: Response;
  try { response = await handle(request, env, options.base ?? ""); }
  catch (error) {
    if (error instanceof QueryError) response = json({ error: error.message }, 400);
    else {
      console.error("compact request failed", error instanceof IntegrityError ? error.message : `invalid_compact_store: ${error instanceof Error ? error.message : String(error)}`);
      response = json({ ok: false, error: "release_not_ready", release: { ok: false, reason: error instanceof IntegrityError ? error.message : "invalid_compact_store" } }, 503);
    }
  }
  return request.method === "HEAD" ? new Response(null, { status: response.status, headers: response.headers }) : response;
}
