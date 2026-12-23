// #122 Developer surface: a static /developers page and /openapi.json. No D1 or R2 reads.
// Every example here is exercised against the live site by scripts/probe_foipop_public_endpoints.py.

const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

export function developersContent(origin: string): string {
  const o = origin.replace(/\/$/, "");
  const curl = `curl -s '${o}/api/search?q=hospital&limit=5'
curl -s '${o}/api/records/7sxr-t8zc'
curl -s '${o}/records/7sxr-t8zc.txt'
curl -s '${o}/api/datasets?limit=5'
curl -s '${o}/api/transparency'`;
  const py = `import json, urllib.request

url = "${o}/api/search?q=hospital&limit=5"
with urllib.request.urlopen(url) as res:
    data = json.load(res)
for r in data["results"]:
    print(r["record_id"], r["title"], r["official_pdf_url"])`;
  const js = `const res = await fetch("${o}/api/search?q=hospital&limit=5");
const data = await res.json();
for (const r of data.results) console.log(r.record_id, r.title, r.official_pdf_url);`;
  const mcpConfig = `{
  "mcpServers": {
    "foipop": { "type": "http", "url": "${o}/mcp" }
  }
}`;
  const mcpCurl = `curl -s ${o}/mcp \\
  -H 'content-type: application/json' \\
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
      "name": "search_foipop_records",
      "arguments": { "q": "hospital", "limit": 3 }
    }
  }'`;
  const pre = (lang: string, label: string, s: string) =>
    `<div class="code-card"><div class="code-card__head"><span class="code-card__lang">${esc(lang)}</span>` +
    `<button type="button" class="code-copy" aria-label="Copy ${esc(label)}">Copy</button></div>` +
    `<div class="code-scroll"><pre><code>${esc(s)}</code></pre></div></div>`;
  return `<div class="prose"><h1>For developers</h1>
<p>All of this is free, read-only and needs no key. Every answer links back to the official Nova Scotia record (<code>official_source_url</code>, <code>official_pdf_url</code>). This is a research copy, not the official source. Check the original PDF before you quote it.</p>
<p class="dev-links"><a class="button button--quiet" href="/openapi.json">OpenAPI 3.1 spec</a> <a class="button button--quiet" href="/llms.txt">llms.txt</a> <a class="button button--quiet" href="/datasets/download/all-clean.zip">All clean CSVs (.zip)</a> <a class="button button--quiet ext" href="https://github.com/ThomasMcCrossin/foipop-platform" rel="noopener">GitHub source</a></p>
<h2 id="endpoints">Quick endpoint reference</h2>
<p>Any website may read the JSON, CSV and text addresses from a browser (<code>Access-Control-Allow-Origin: *</code>). Every example below is live right now:</p>
<div class="dev-table-wrap"><table class="dev-endpoints"><thead><tr><th scope="col">Route</th><th scope="col">Format</th><th scope="col">Try live</th></tr></thead><tbody>
<tr><td><code>GET /api/search</code></td><td>JSON</td><td><a href="/api/search?q=hospital&amp;limit=5">/api/search?q=hospital&amp;limit=5</a></td></tr>
<tr><td><code>GET /api/records/{id}</code></td><td>JSON</td><td><a href="/api/records/7sxr-t8zc">/api/records/7sxr-t8zc</a></td></tr>
<tr><td><code>GET /records/{id}.json</code></td><td>JSON</td><td><a href="/records/7sxr-t8zc.json">/records/7sxr-t8zc.json</a></td></tr>
<tr><td><code>GET /records/{id}.txt</code></td><td>Text</td><td><a href="/records/7sxr-t8zc.txt">/records/7sxr-t8zc.txt</a></td></tr>
<tr><td><code>GET /records/{id}/provenance.json</code></td><td>JSON</td><td><a href="/records/7sxr-t8zc/provenance.json">/records/7sxr-t8zc/provenance.json</a></td></tr>
<tr><td><code>GET /records/facets.json</code></td><td>JSON</td><td><a href="/records/facets.json">/records/facets.json</a></td></tr>
<tr><td><code>GET /api/datasets</code></td><td>JSON</td><td><a href="/api/datasets?limit=5">/api/datasets?limit=5</a></td></tr>
<tr><td><code>GET /datasets/{id}.csv</code></td><td>CSV</td><td><a href="/datasets/24yi-a4ji-p0005.csv">/datasets/24yi-a4ji-p0005.csv</a></td></tr>
<tr><td><code>GET /api/visuals</code></td><td>JSON</td><td><a href="/api/visuals?limit=5">/api/visuals?limit=5</a></td></tr>
<tr><td><code>GET /api/transparency</code></td><td>JSON</td><td><a href="/api/transparency">/api/transparency</a></td></tr>
</tbody></table></div>
<h2 id="api">JSON API examples</h2>
<p>The full machine-readable contract is in <a href="/openapi.json">/openapi.json</a> (OpenAPI 3.1). See <a href="/methods#search">How search works</a> for matching rules and email masking.</p>
${pre("cURL", "cURL API examples", curl)}
<h3>Python</h3>
${pre("Python", "Python search example", py)}
<h3>JavaScript</h3>
${pre("JavaScript", "JavaScript search example", js)}
<h2 id="search-reference">Search parameters &amp; response fields</h2>
<ul>
<li><strong>Parameters on <code>/api/search</code>:</strong> <code>q</code> (whole-word AND, or <code>"quoted phrase"</code>), <code>organization</code> (or alias <code>decision_maker</code>), <code>year</code> or <code>from</code>/<code>to</code> (<code>YYYY-MM-DD</code>, inclusive), <code>sort=newest|oldest</code>, <code>limit</code> (1–100), <code>offset</code> (0–1,000,000), <code>redaction_presence</code> (<code>present</code>|<code>unknown</code>), <code>exemption</code> (e.g. <code>20(1)</code>), <code>has_tables=1</code>, <code>has_visuals=1</code>, <code>ocr_quality</code>, <code>confidence_bucket</code>, <code>public_warning</code>, <code>source_availability</code> and <code>source_type</code>.</li>
<li><strong>Response fields:</strong> each item is one record (<code>result_unit: "record"</code>), newest first by default, with <code>record_id</code>, <code>title</code>, <code>request_number</code>, <code>organization</code>, <code>published_date</code>, <code>hit_excerpt</code>, <code>hit_url</code>, <code>quality</code>, <code>official_source_url</code> and <code>official_pdf_url</code>.</li>
<li><strong>Paging &amp; counts:</strong> <code>limit</code>, <code>offset</code>, <code>has_more</code>, <code>matched_count</code> (with <code>matched_count_capped</code> when capped) and <code>facets</code> (with <code>facets_complete</code>). Responses name their release in the <code>X-FOIPOP-Release-Id</code> header.</li>
</ul>
<h2 id="mcp">MCP server for AI assistants</h2>
<p><code>${esc(o)}/mcp</code> is a remote MCP server (Streamable HTTP, JSON responses, no sign-in). Its tools are <code>search_foipop_records</code>, <code>get_foipop_record</code>, <code>list_foipop_datasets</code>, <code>get_foipop_dataset</code> and <code>get_transparency_observatory</code>. They only read the same public pages listed above.</p>
${pre("JSON · MCP client config", "MCP client configuration", mcpConfig)}
<p>Or call it directly:</p>
${pre("cURL · MCP JSON-RPC", "MCP direct cURL example", mcpCurl)}
<h2 id="limits">Limits &amp; bulk access</h2>
<ul>
<li><code>/api/search</code>: <code>limit</code> 1 to 100 and <code>offset</code> 0 to 1,000,000; values outside the range are clamped, and a value that is not a whole number returns 400 with <code>invalid_pagination</code>. Results are newest first, not ranked by relevance.</li>
<li><code>/mcp</code>: POST only, request bodies up to 64 KiB, and no batches. A tool answer whose JSON is over 200,000 bytes is refused, so ask for less. The answer is sent twice, as text and as structured content, so a full response can be about twice that size.</li>
<li>Bulk use: download <a href="/datasets/download/all-clean.zip">/datasets/download/all-clean.zip</a> or walk <a href="/sitemap.xml">/sitemap.xml</a> instead of paging through search.</li>
</ul>
</div>`;
}

const DEVELOPERS_JS = `(() => {
  "use strict";
  function copyText(text) {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      return navigator.clipboard.writeText(text);
    }
    return new Promise((resolve, reject) => {
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
        resolve();
      } catch (err) {
        reject(err);
      }
    });
  }

  document.querySelectorAll(".code-copy").forEach((btn) => {
    btn.addEventListener("click", () => {
      const card = btn.closest(".code-card");
      const code = card && card.querySelector("pre code");
      if (!code) return;
      const orig = btn.textContent || "Copy";
      copyText(code.textContent || "").then(() => {
        btn.textContent = "Copied";
        btn.dataset.copied = "true";
        setTimeout(() => {
          btn.textContent = orig;
          delete btn.dataset.copied;
        }, 1800);
      }).catch(() => {
        btn.textContent = "Copy failed";
        setTimeout(() => { btn.textContent = orig; }, 1800);
      });
    });
  });

  function updateOverflow() {
    document.querySelectorAll(".code-scroll").forEach((wrap) => {
      const pre = wrap.querySelector("pre");
      if (!pre) return;
      wrap.classList.toggle("is-overflowing", pre.scrollWidth > pre.clientWidth + 2);
    });
  }
  updateOverflow();
  window.addEventListener("resize", updateOverflow, { passive: true });
})();
`;

export function serveDevelopersScript(method: string): Response {
  return new Response(method === "HEAD" ? null : DEVELOPERS_JS, {
    headers: {
      "content-type": "application/javascript; charset=utf-8",
      "cache-control": "public, max-age=86400",
      "x-content-type-options": "nosniff",
    },
  });
}

const json = { "application/json": { schema: { type: "object" } } };
const text = (type: string) => ({ [type]: { schema: { type: "string" } } });
const ok = (content: Record<string, unknown>, description = "OK") => ({ description, content });
const notFound = { description: "Not found", content: json };
const idParam = (name: string, pattern: string) => ({ name, in: "path", required: true, schema: { type: "string", pattern } });
const RECORD = "^[a-z0-9][a-z0-9-]{0,63}$";
const DATASET = "^[a-z0-9][a-z0-9-]{2,80}$";

export function openApiDocument(origin: string): Record<string, unknown> {
  const o = origin.replace(/\/$/, "");
  const q = (name: string, schema: Record<string, unknown>, description: string) => ({ name, in: "query", required: false, schema, description });
  return {
    openapi: "3.1.0",
    info: {
      title: "Nova Scotia FOIPOP Records (research copy)",
      version: "1.0.0",
      description: "Read-only public API over Nova Scotia FOIPOP releases. Not the official source: every record carries official_source_url and official_pdf_url.",
    },
    servers: [{ url: o }],
    paths: {
      "/api/search": {
        get: {
          summary: "Search records (newest or oldest first, not relevance-ranked)",
          parameters: [
            q("q", { type: "string", maxLength: 200 }, "Words that must all appear, at most 32 (400 too_many_search_terms). No wildcards or operators."),
            q("organization", { type: "string", maxLength: 200 }, "Exact department name (see /records/facets.json)."),
            q("decision_maker", { type: "string", maxLength: 200 }, "Alias of organization. Giving both with different values is a 400 (conflicting_organization_filter)."),
            q("source_type", { type: "string", maxLength: 200 }, "Requester type (see /records/facets.json)."),
            q("public_warning", { type: "string", maxLength: 200 }, "Records carrying this public warning (see /records/facets.json)."),
            q("ocr_quality", { type: "string", maxLength: 200 }, "Records with at least one passage read at this level."),
            q("confidence_bucket", { type: "string", maxLength: 200 }, "Extraction confidence bucket."),
            q("redaction_presence", { type: "string", enum: ["present", "unknown"] }, "'unknown' means none detected, not a confirmation there are none."),
            q("source_availability", { type: "string", enum: ["available", "missing"] }, "Whether the official source is available."),
            q("year", { type: "string", pattern: "^[0-9]{4}$" }, "Release year. Not combinable with from/to (400 conflicting_date_filter)."),
            q("from", { type: "string", format: "date" }, "Released on or after (yyyy-mm-dd)."),
            q("to", { type: "string", format: "date" }, "Released on or before, inclusive (yyyy-mm-dd)."),
            q("sort", { type: "string", enum: ["newest", "oldest"], default: "newest" }, "Publication-date order."),
            q("limit", { type: "integer", minimum: 1, maximum: 100, default: 25 }, "Results per page; out-of-range values are clamped."),
            q("offset", { type: "integer", minimum: 0, maximum: 1000000, default: 0 }, "Results to skip; out-of-range values are clamped."),
          ],
          responses: { 200: ok(json), 400: { description: "Invalid parameter", content: json } },
        },
      },
      "/api/records/{id}": { get: { summary: "Record summary", parameters: [idParam("id", RECORD)], responses: { 200: ok(json), 404: notFound } } },
      "/records/{id}.json": { get: { summary: "Full record JSON with quality metadata", parameters: [idParam("id", RECORD)], responses: { 200: ok(json), 404: notFound } } },
      "/records/{id}.txt": { get: { summary: "Extracted plain text", parameters: [idParam("id", RECORD)], responses: { 200: ok(text("text/plain")), 404: notFound } } },
      "/records/{id}/provenance.json": { get: { summary: "Record release, integrity, reading-quality and format-digest provenance", parameters: [idParam("id", RECORD)], responses: { 200: ok(json), 404: notFound } } },
      "/records/facets.json": { get: { summary: "Facet counts for the search filters", responses: { 200: ok(json) } } },
      "/api/datasets": {
        get: {
          summary: "Catalogue of extracted tables",
          parameters: [
            q("q", { type: "string", maxLength: 120 }, "Words to match in caption, headers, department or request number."),
            q("department", { type: "string" }, "Exact department name."),
            q("year", { type: "string", pattern: "^[0-9]{4}$" }, "Four-digit year."),
            q("topic", { type: "string", enum: ["budgets", "housing", "environment", "health", "highways", "education", "justice"] }, "Topic slug."),
            q("status", { type: "string", enum: ["clean", "reconciled"] }, "Table check status."),
            q("limit", { type: "integer", minimum: 1, maximum: 100, default: 24 }, "Results per page; out-of-range values are clamped."),
            q("offset", { type: "integer", minimum: 0, maximum: 50000, default: 0 }, "Results to skip; clamped."),
          ],
          responses: { 200: ok(json) },
        },
      },
      "/datasets/{id}.json": { get: { summary: "One extracted table as JSON", parameters: [idParam("id", DATASET)], responses: { 200: ok(json), 404: notFound } } },
      "/datasets/{id}.csv": { get: { summary: "One extracted table as CSV", parameters: [idParam("id", DATASET)], responses: { 200: ok(text("text/csv")), 404: notFound } } },
      "/datasets/download/{pack}.zip": {
        get: {
          summary: "Clean tables in one ZIP: every table (all-clean) or one topic",
          parameters: [{ name: "pack", in: "path", required: true, schema: { type: "string", enum: ["all-clean", "budgets", "housing", "environment", "health", "highways", "education", "justice"] } }],
          responses: { 200: ok({ "application/zip": { schema: { type: "string", format: "binary" } } }), 404: notFound },
        },
      },
      "/api/transparency": { get: { summary: "Redaction and release statistics", responses: { 200: ok(json), 503: { description: "Data not published yet", content: json } } } },
      "/api/visuals": {
        get: {
          summary: "Catalogue of redaction-safe visual plates",
          parameters: [
            q("q", { type: "string" }, "Words to match; text past 120 characters is ignored."),
            q("type", { type: "string" }, "Plate type."),
            q("department", { type: "string" }, "Exact department name."),
            q("limit", { type: "integer", minimum: 1, maximum: 100, default: 24 }, "Results per page; out-of-range values are clamped."),
            q("offset", { type: "integer", minimum: 0, maximum: 50000, default: 0 }, "Results to skip; out-of-range values are clamped."),
          ],
          responses: { 200: ok(json) },
        },
      },
      "/llms.txt": { get: { summary: "Plain-text guide for AI agents", responses: { 200: ok(text("text/plain")) } } },
      "/transparency/by-{slice}.csv": {
        get: {
          summary: "Transparency statistics as CSV",
          parameters: [{ name: "slice", in: "path", required: true, schema: { type: "string", enum: ["minister", "department", "year", "exemption"] } }],
          responses: { 200: ok(text("text/csv")), 404: notFound },
        },
      },
      "/health": { get: { summary: "Release readiness", responses: { 200: ok(json), 503: { description: "Release not ready", content: json } } } },
      "/mcp": {
        post: {
          summary: "Remote MCP server (JSON-RPC 2.0, Streamable HTTP, stateless)",
          requestBody: { required: true, content: { "application/json": { schema: { type: "object", required: ["jsonrpc", "method"] } } } },
          responses: { 200: ok(json), 202: { description: "Notification accepted" }, 400: { description: "Parse or request error", content: json }, 405: { description: "Method other than POST or OPTIONS", content: json }, 413: { description: "Body over 64 KiB", content: json }, 415: { description: "Content-Type is not application/json", content: json } },
        },
      },
    },
  };
}
