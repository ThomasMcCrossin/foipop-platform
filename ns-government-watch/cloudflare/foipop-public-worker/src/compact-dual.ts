import type { Env } from "./index.ts";
import { compactFetch, facetLinks, publicRecord, resultCard, RELEASE_CACHE } from "./compact.ts";
import { compactSearch, memberIds, memberRecord, membershipScope, QueryError } from "./compact-search.ts";
import { ID, IntegrityError, activeReleaseId, readyRelease, releaseFacets, releaseLayout, stillActive } from "./compact-integrity.ts";

const PREVIEW = "New reader";

// Worker-owned presentation for the record-page banner only. Discovery pages use the
// legacy catalogue's design stylesheet (SITE_CSS in index.ts); record pages carry the same tokens
// in record-artifact.css, with fallbacks here for older sealed stylesheets.
const BANNER_CSS = `.preview-banner{display:grid;gap:.25rem;inline-size:min(100% - 2*var(--gutter,1rem),var(--wide,76rem));margin:1rem auto 0;padding:1rem 1.5rem;border:1px solid var(--line,#ccc);border-inline-start:4px solid var(--link,#064f8c);border-radius:var(--radius,.375rem);background:var(--surface,Canvas);color:var(--ink,CanvasText);box-sizing:border-box}.preview-banner a{display:inline-flex;align-items:center;min-block-size:2.75rem}`;
// The CSP allows only same-origin stylesheets, so the injected <style> needs its exact hash
// (it was silently blocked before; compact-dual.test.mjs re-derives the hash from BANNER_CSS).
export const BANNER_CSS_SHA256 = "sha256-V7JBV7U9lNl1HWZZfqn2y5Y7MiwVaxx8EbD8Dsepg5U=";
export { BANNER_CSS };
function withBannerStyle(csp: string | null): string | null {
  if (!csp) return csp;
  return csp.replace(/(^|;\s*)style-src ([^;]*)/, (_m, lead: string, sources: string) =>
    `${lead}style-src ${sources.includes(`'${BANNER_CSS_SHA256}'`) ? sources : `${sources} '${BANNER_CSS_SHA256}'`}`);
}
function escape(value: string): string {
  return value.replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
}

// Logical pointers and sealed manifests are unchanged. Only this binding adapter
// maps them to a release-owned physical namespace in the EXISTING bucket. The
// release always comes from the D1 pointer via activeReleaseId; there is no
// configured-release fallback any more.
export function candidateEnv(env: Env, release: string): Env {
  if (!env.COMPACT_CANDIDATE || !release || !ID.test(release)) throw new IntegrityError("candidate_unconfigured");
  const key = (logical: string) => {
    if (/^objects\/sha256\/[a-f0-9]{64}$/.test(logical)) return `releases/${release}/${logical}`;
    if ([`releases/${release}/release-manifest.json`, `releases/${release}/release-sentinel.json`].includes(logical)) return logical;
    throw new IntegrityError("candidate_object_outside_release");
  };
  const bucket = env.PUBLIC_OBJECTS;
  // Expose reads only: a public request cannot upload/delete through this adapter.
  const objects = { get: (logical: string) => bucket.get(key(logical)), head: (logical: string) => bucket.head(key(logical)) } as R2Bucket;
  return { ...env, DB: env.COMPACT_CANDIDATE, PUBLIC_OBJECTS: objects, PUBLIC_RELEASE_ID: release, PUBLIC_SERVING_MODE: "compact" };
}

function previewResponse(response: Response, request: Request, banner: string | null = PREVIEW): Response {
  const headers = new Headers(response.headers);
  headers.set("x-foipop-preview", "compact");
  headers.set("cache-control", "private, no-store");
  if (!headers.get("content-type")?.startsWith("text/html") || response.status !== 200)
    return new Response(request.method === "HEAD" ? null : response.body, { status: response.status, headers, encodeBody: "manual" });
  // HTML only: negotiate identity upstream and stream a notice, not source edits.
  // The notice changes the representation, so upstream lengths/ETags are invalid.
  headers.delete("etag"); headers.delete("content-length"); headers.delete("content-encoding");
  const output = new Response(request.method === "HEAD" ? null : response.body, { status: response.status, headers });
  if (request.method === "HEAD") return output;
  if (banner === null) return output;
  const csp = withBannerStyle(output.headers.get("content-security-policy"));
  if (csp) output.headers.set("content-security-policy", csp);
  const notice = `<style>${BANNER_CSS}</style><aside class="preview-banner" aria-label="About this page"><p><strong>${escape(banner)}.</strong> This record is on our new reading page. It shows the text one PDF page at a time, lists what is missing, and has download links. <a href="/records">Browse all records</a></p></aside>`;
  // Identity first: the banner follows the site header, never precedes it. Older sealed
  // pages without a site header get it at the top of the body.
  let placed = false;
  return new HTMLRewriter()
    .on("header.site-header", { element(element) { placed = true; element.after(notice, { html: true }); } })
    .on("main", { element(element) { if (!placed) { placed = true; element.before(notice, { html: true }); } } })
    .transform(output);
}
function identityRequest(request: Request): Request {
  const headers = new Headers(request.headers);
  headers.set("accept-encoding", "identity"); headers.delete("if-none-match");
  // streamObject negotiates on cf.clientAcceptEncoding when the runtime provides it, so the
  // identity override has to reach that field too.
  const cf = (request as Request & { cf?: Record<string, unknown> }).cf;
  return new Request(request, { headers, ...(cf ? { cf: { ...cf, clientAcceptEncoding: "identity" } } : {}) } as RequestInit);
}

// Deliberately federated discovery: preserve the legacy page/results/pagination
// byte-for-byte in its panel, add a separately paginated compact panel. No top-N
// merge, replacement index, or deduplication that could hide a legacy search hit.
/** Stands in for a page the new reader could not be read for: right now only, so never cached. */
function outage(response: Response): Response {
  response.headers.set("cache-control", "no-store");
  return response;
}

export async function dualFetch(request: Request, env: Env, legacy: (request: Request) => Promise<Response>): Promise<Response> {
  const url = new URL(request.url);
  const explicit = url.pathname === "/compact-preview" || url.pathname.startsWith("/compact-preview/");
  // Decode the same stable ID that legacy accepts, so encoded aliases cannot
  // accidentally select a different store. Unknown format suffixes still belong
  // to the selected record/store (compact returns its own 404).
  const recordUrl = new URL(url);
  let decoded = true;
  try { recordUrl.pathname = decodeURIComponent(url.pathname); } catch { decoded = false; }
  const match = decoded && /^\/(?:api\/)?records\/([a-z0-9][a-z0-9-]{0,63})(?:\.[a-z0-9]+|\/.*)?$/.exec(recordUrl.pathname);
  const relevant = explicit || url.pathname === "/assets/compact-catalog.css" || url.pathname === "/methods"
    || ["/", "/records", "/api/search", "/health"].includes(url.pathname) || Boolean(match);
  // Legacy-only routes never read the compact pointer: one extra D1 read on every
  // request would tax the whole legacy public site (review-1 P2-4).
  if (!relevant) return legacy(request);
  let candidate: Env;
  try {
    if (!env.COMPACT_CANDIDATE) throw new IntegrityError("candidate_unconfigured");
    // Pointer first: a successor activation must take effect without a Worker deploy.
    candidate = candidateEnv(env, await activeReleaseId(env.COMPACT_CANDIDATE));
  } catch (error) {
    if (explicit) return new Response("The new reader preview is unavailable.", { status: 503 });
    // No candidate, or none activated yet, is a steady state; a failed read is an outage.
    const response = error instanceof IntegrityError ? await legacy(request) : outage(await legacy(request));
    response.headers.set("x-foipop-preview", "unavailable");
    return response;
  }
  if (explicit) {
    url.pathname = url.pathname.slice("/compact-preview".length) || "/records";
    // The per-record banner would be wrong on the catalogue page, which has its
    // own identity and heading; only record paths get it.
    const isRecord = /^\/records\/[a-z0-9][a-z0-9-]{0,63}(?:\.[a-z0-9]+|\/.*)?$/.test(url.pathname) && url.pathname !== "/records/facets.json";
    return previewResponse(await compactFetch(new Request(url, identityRequest(request)), candidate, { base: "/compact-preview" }), request, isRecord ? PREVIEW : null);
  }
  if (url.pathname === "/assets/compact-catalog.css") return compactFetch(request, candidate);
  if (url.pathname === "/methods") {
    // Before activation (or on a candidate outage) this existing route keeps its legacy response.
    const response = await compactFetch(request, candidate);
    return response.status >= 500 ? outage(await legacy(request)) : response;
  }
  if (match && recordUrl.pathname !== "/records/facets.json") {
    let member;
    try {
      // Membership through the release's own layout (delta lineage or release_records).
      // compactFetch re-checks readiness and the pointer before serving anything.
      const release = candidate.PUBLIC_RELEASE_ID!;
      const layout = await releaseLayout(candidate.DB, release);
      member = await memberRecord(candidate.DB, { releaseId: release, lineage: layout?.lineage ?? null }, match[1], true);
    } catch {
      // A broken optional preview must not take the live legacy population down.
      const response = outage(await legacy(request)); response.headers.set("x-foipop-preview", "unavailable"); return response;
    }
    if (member) return previewResponse(await compactFetch(new Request(recordUrl, identityRequest(request)), candidate), request);
    return legacy(request);
  }
  if (!["/", "/records", "/api/search", "/health"].includes(url.pathname)) return legacy(request);
  const legacyResponse = await legacy(request);
  // `source_type` on this shared page is the main catalogue's requester type (Media,
  // Public, ...). The new reader has no requester type, so it reports the filter as
  // unsupported instead of running it against its own unrelated source family.
  const requesterType = url.searchParams.get("source_type");
  // A request the main catalogue rejected (no query or filter, conflicting departments)
  // is not run in the new reader either, so the response cannot pair an error with results.
  const legacyRejected = legacyResponse.status >= 400 && legacyResponse.status < 500;
  let result: Awaited<ReturnType<typeof compactSearch>> | null = null;
  let available = false;
  let queryError: string | null = null;
  let unsupported: string | null = null;
  let ready: Awaited<ReturnType<typeof readyRelease>> | null = null;
  try {
    ready = await readyRelease(candidate);
    const scope = membershipScope(ready);
    const layout = ready.layout;
    if (url.pathname !== "/health" && !legacyRejected) {
      if (requesterType) unsupported = "source_type";
      else {
        // year/from/to (and every other known filter) ride along in the copied URL; invalid
        // dates surface as the compact panel's QueryError, never as an unfiltered result.
        const compactUrl = new URL(url);
        compactUrl.searchParams.set("offset", url.searchParams.get("compact_offset") ?? "0");
        compactUrl.searchParams.set("limit", url.searchParams.get("compact_limit") ?? "25");
        try { result = await compactSearch(candidate.DB, compactUrl, scope, () => releaseFacets(candidate, layout)); }
        catch (error) {
          if (!(error instanceof QueryError)) throw error;
          queryError = error.message;
        }
      }
    }
    await stillActive(candidate, ready); available = true;
  } catch { queryError = null; unsupported = null; result = null; /* Keep legacy discovery when the preview is not ready. */ }
  const status = queryError ? 400 : legacyResponse.status;
  let membersKnown = available;
  let cacheControl = available && status === 200 ? RELEASE_CACHE : "no-store";
  // Which main-catalogue records also have a new-reader page (their canonical link opens
  // it). One bounded read of at most 100 ids, only on routes that already read the preview.
  const membership = async (ids: string[]): Promise<Set<string>> => {
    if (!available || !ready || !ids.length) return new Set();
    // Through the release's own layout: the delta chain, or release_records for a legacy release.
    try { return await memberIds(candidate.DB, membershipScope(ready), ids); }
    catch { membersKnown = false; cacheControl = "no-store"; return new Set(); }
  };
  const compactPage = (offset: number) => {
    const params = new URLSearchParams(url.searchParams); params.set("compact_offset", String(offset));
    return `${url.pathname}?${params.toString()}`;
  };
  if (url.pathname === "/health" || url.pathname === "/api/search") {
    const payload = await legacyResponse.json() as Record<string, unknown>;
    if (url.pathname === "/api/search" && Array.isArray(payload.results)) {
      const rows = payload.results as Array<Record<string, unknown>>;
      const members = await membership(rows.map((row) => String(row.asset_id)));
      // Unknown, not false, when the preview could not be read.
      payload.results = rows.map((row) => ({ ...row, in_new_reader: membersKnown ? members.has(String(row.asset_id)) : null }));
    }
    return new Response(request.method === "HEAD" ? null : JSON.stringify({ ...payload,
      compact_preview: { available, release_id: candidate.PUBLIC_RELEASE_ID,
        ...(queryError ? { error: { type: "invalid_query", panel: "compact", code: queryError } } : {}),
        ...(unsupported ? { error: { type: "unsupported_filter", panel: "compact", code: "requester_type_unavailable", filter: unsupported }, results: [] } : {}),
        ...(legacyRejected && url.pathname === "/api/search" ? { skipped: "main_catalogue_rejected_request" } : {}),
        ...(result ? { ...result, results: result.results.map(publicRecord),
          next_url: result.has_more ? compactPage(result.offset + result.limit) : null,
          previous_url: result.offset > 0 ? compactPage(Math.max(0, result.offset - result.limit)) : null } : {}) }
    }), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": url.pathname === "/health" ? "no-store" : cacheControl } });
  }
  const next = new URLSearchParams(url.searchParams);
  next.set("compact_offset", String((result?.offset ?? 0) + (result?.limit ?? 25)));
  const previous = new URLSearchParams(url.searchParams);
  previous.set("compact_offset", String(Math.max(0, (result?.offset ?? 0) - (result?.limit ?? 25))));
  const count = result?.results.length ?? 0;
  const range = `${(result?.offset ?? 0) + 1} to ${(result?.offset ?? 0) + count}`;
  const query = result?.query ?? (url.searchParams.get("q") ?? "");
  const cards = !result ? "" : result.results.map((record) => resultCard(record, query)).join("");
  const sortLabel = result?.sort === "oldest" ? "oldest first" : "newest first";
  const pager = !available || queryError || !result ? "" : `<nav class="pager" aria-label="New reader result pages">${[
    result.offset > 0 ? `<a rel="prev" href="/records?${escape(previous.toString())}#new-reader-results">Previous new-reader records</a>` : "",
    result.has_more ? `<a rel="next" href="/records?${escape(next.toString())}#new-reader-results">Next new-reader records</a>` : count ? `<span class="end-of-results">End of new-reader results.</span>` : ""
  ].filter(Boolean).join(" ")}</nav>`;
  const empty = result && result.offset > 0 ? `<p>There are no more new-reader records after ${result.offset}.</p>`
    : result?.query ? `<p>No new-reader records match “${escape(result.query)}”.</p>` : "<p>No new-reader records match these filters.</p>";
  const body = !available ? "<p>The new reader is not available right now. The main catalogue is below.</p>"
    : legacyRejected ? ""
    : unsupported ? `<p data-compact-unsupported="${escape(unsupported)}">The new reader has no requester type, so it cannot use that filter. To see new-reader records, set requester type to All.</p>`
    : queryError ? `<p data-compact-error="${escape(queryError)}">That search could not run in the new reader. The main catalogue is below.</p>`
    : `${facetLinks(result!.facets, url.searchParams, "/records", "#new-reader-results", "compact_offset", result!.facets_complete)}${cards ? `<ol class="result-list">${cards}</ol>` : empty}${pager}`;
  const panel = `<p class="hint">The same department filter applies to both groups below. Each group counts records, not pages: one record can match in many places.</p>
    <nav class="jump" aria-label="Result groups"><a href="#new-reader-results">In the new reader</a><a href="#catalogue-results">In the main catalogue</a></nav>
    <section id="new-reader-results" class="result-section" aria-labelledby="new-reader-title"><header><h2 id="new-reader-title">In the new reader</h2>
    <p>${available && result ? `${count ? `Records ${range}` : "No records"} · sorted by release date, ${sortLabel} · searches each record's text and details · ` : ""}These records open on the new reading page. It shows the text one PDF page at a time, notes on what is missing, and download links.</p></header>${body}</section>`;
  const headers = new Headers(legacyResponse.headers); headers.set("cache-control", cacheControl);
  headers.delete("etag"); headers.delete("content-length");
  if (request.method === "HEAD") return new Response(null, { status, headers });
  // The main-catalogue page is small (at most 100 cards); read it once to learn which of
  // its records also open in the new reader, then mark them instead of hiding any.
  const html = await legacyResponse.text();
  const members = await membership([...html.matchAll(/data-record-id="([a-z0-9][a-z0-9-]{0,63})"/g)].map((m) => m[1]!));
  headers.set("cache-control", cacheControl);
  return new HTMLRewriter()
    .on("#results-start", { element(element) { element.replace(panel, { html: true }); } })
    .on("#results", { element(element) { element.setInnerContent("In the main catalogue"); } })
    .on("#catalogue-results > header > p", { element(element) {
      element.append(members.size ? " · Records marked “Opens in the new reader” use the new reading page. The rest use the original one." : " · These use the original reading page.", { html: false });
    } })
    .on("#catalogue-results li.result[data-record-id]", { element(element) {
      if (members.has(element.getAttribute("data-record-id") ?? "")) element.append(`<p class="also-new">Opens in the new reader</p>`, { html: true });
    } })
    .transform(new Response(html, { status, headers }));
}
