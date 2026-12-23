// Public Beta "Report an issue" form (/feedback) and JSON endpoint (/api/feedback), #148.
// Loaded with a dynamic import from index.ts so the main bundle's startup cost is unchanged.
// Reports land in the additive D1 table public_feedback_reports; the raw IP is never stored.

export interface FeedbackEnv {
  DB: D1Database;
  RESEND_API_KEY?: string;
  FEEDBACK_FROM_EMAIL?: string;
  FEEDBACK_TO_EMAIL?: string;
  PUBLIC_BASE_URL?: string;
}

export interface FeedbackChrome {
  css: string;
  header: string;
  footer: string;
  theme: "light" | "dark" | "auto";
}

export const FEEDBACK_CATEGORIES = [
  "Blank or missing text",
  "Scrambled form or table",
  "OCR / reading mistake",
  "Redaction or privacy concern",
  "Broken link or mobile layout",
  "Data / API / MCP issue",
  "Other",
] as const;

export const MAX_BODY_BYTES = 8 * 1024;
const MAX_DETAILS = 4000;
const RATE_LIMIT_PER_HOUR = 10;

export const FEEDBACK_TABLE_SQL = `CREATE TABLE IF NOT EXISTS public_feedback_reports (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  page_path TEXT NOT NULL,
  pdf_page TEXT,
  category TEXT NOT NULL,
  details TEXT NOT NULL,
  contact TEXT,
  user_agent TEXT,
  ip_hash TEXT
);
CREATE INDEX IF NOT EXISTS idx_public_feedback_reports_ip_created ON public_feedback_reports (ip_hash, created_at);`;

type Fields = { page: string; pdfPage: string; category: string; details: string; contact: string; website: string };

const NO_STORE = { "cache-control": "no-store", "x-content-type-options": "nosniff" };

function esc(value: string): string {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

export function safePagePath(raw: string | null | undefined): string {
  const trimmed = (raw ?? "").trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//") || /[\x00-\x1f\x7f\\]/.test(trimmed)) return "";
  return trimmed.slice(0, 300);
}

function clip(value: unknown, max: number): string {
  return typeof value === "string" ? value.replace(/\r\n?/g, "\n").trim().slice(0, max) : "";
}

function jsonResponse(body: unknown, status: number, extra: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json; charset=utf-8", ...NO_STORE, ...extra } });
}

export function renderFeedbackPage(chrome: FeedbackChrome, opts: { page: string; pdfPage?: string; sent?: boolean; error?: string; values?: Partial<Fields> }): string {
  const v = opts.values ?? {};
  const page = opts.page;
  const options = FEEDBACK_CATEGORIES.map((c) => `<option${v.category === c ? " selected" : ""}>${esc(c)}</option>`).join("");
  const back = page ? `<p><a href="${esc(page)}">Back to the page you were reading</a></p>` : "";
  const body = opts.sent
    ? `<h1>Thanks — your report was received</h1><p>We read every report to keep the archive accurate. You will hear back only if you left contact details and we need more.</p>${back}<p><a href="/feedback">Report another issue</a></p>`
    : `<h1>Report an issue</h1>` +
      `<p>Spot a blank page, a scrambled table or a reading mistake? Tell us where it is and what looks wrong. Every record also links to the original government PDF, which is the authority.</p>` +
      `<p class="feedback-req-note">Fields marked with <span class="req" aria-hidden="true">*</span> are required.</p>` +
      (opts.error ? `<p class="feedback-error" role="alert"><strong>${esc(opts.error)}</strong></p>` : "") +
      `<form class="feedback-form" action="/feedback" method="post">` +
      `<div class="feedback-field"><label for="fb-page">Page with the problem <span class="req" aria-hidden="true">*</span></label><input id="fb-page" name="page_url" type="text" maxlength="300" value="${esc(page)}" placeholder="/records/…" required></div>` +
      `<div class="feedback-field"><label for="fb-pdf">PDF page number <span class="feedback-opt">(optional)</span></label><input id="fb-pdf" name="pdf_page" type="text" inputmode="numeric" maxlength="20" value="${esc(opts.pdfPage ?? v.pdfPage ?? "")}" placeholder="e.g. 4"></div>` +
      `<div class="feedback-field"><label for="fb-cat">What kind of problem? <span class="req" aria-hidden="true">*</span></label><select id="fb-cat" name="category" required>${options}</select></div>` +
      `<div class="feedback-field"><label for="fb-details">What looks wrong? <span class="req" aria-hidden="true">*</span></label><textarea id="fb-details" name="details" rows="6" maxlength="${MAX_DETAILS}" placeholder="Describe the missing text, scrambled table, or issue…" required>${esc(v.details ?? "")}</textarea></div>` +
      `<div class="feedback-field"><label for="fb-contact">Name or email, if you want a reply <span class="feedback-opt">(optional)</span></label><input id="fb-contact" name="contact" type="text" maxlength="200" value="${esc(v.contact ?? "")}" placeholder="Optional"></div>` +
      `<p class="feedback-hp" aria-hidden="true"><label for="fb-website">Leave this empty</label><input id="fb-website" name="website" type="text" tabindex="-1" autocomplete="off"></p>` +
      `<div class="feedback-actions"><button type="submit">Send report</button></div></form>` +
      `<p class="feedback-api-note">Developers can POST the same fields as JSON to <code>/api/feedback</code>.</p>${back}`;
  const css = `${chrome.css}
.feedback-req-note{font-size:var(--step--1);color:var(--ink-2)}
.feedback-form{display:grid;gap:var(--s-s);max-inline-size:42rem;margin-block-start:var(--s-2xs)}
.feedback-field{display:grid;gap:var(--s-3xs)}
.feedback-form label{font-weight:600;color:var(--ink)}
.feedback-opt{font-weight:400;color:var(--ink-2)}
.req{color:var(--caution-ink);font-weight:700}
.feedback-form input[type="text"],.feedback-form select,.feedback-form textarea{inline-size:100%;max-inline-size:100%;min-block-size:var(--target-min);padding:0.6rem 0.75rem;border:1.5px solid var(--line-strong);border-radius:var(--radius);background:var(--surface);color:var(--ink);font:inherit;line-height:1.45}
.feedback-form textarea{min-block-size:9rem;resize:vertical}
.feedback-form input::placeholder,.feedback-form textarea::placeholder{color:var(--ink-2);opacity:0.85}
.feedback-form input[type="text"]:focus-visible,.feedback-form select:focus-visible,.feedback-form textarea:focus-visible{border-color:var(--focus);outline:3px solid var(--focus);outline-offset:2px}
.feedback-actions{margin-block-start:var(--s-2xs)}
.feedback-api-note{font-size:var(--step--1);color:var(--ink-2)}
.feedback-hp{position:absolute;inset-inline-start:-10000px;inline-size:1px;block-size:1px;overflow:hidden}
.feedback-error{border-inline-start:4px solid var(--caution);background:var(--caution-bg);color:var(--ink);padding:var(--s-xs) var(--s-s);border-radius:var(--radius)}`;
  return `<!doctype html><html lang="en-CA"${chrome.theme === "auto" ? "" : ` data-theme="${chrome.theme}"`}><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light dark"><meta name="robots" content="noindex"><title>Report an issue — NS-FOI</title><style>${css}</style></head><body>` +
    `<a class="skip" href="#main">Skip to main content</a>${chrome.header}<main id="main" class="wrap"><div class="prose">${body}</div></main>${chrome.footer}</body></html>`;
}

function htmlResponse(html: string, status = 200): Response {
  return new Response(html, {
    status,
    headers: {
      "content-type": "text/html; charset=utf-8",
      ...NO_STORE,
      vary: "Cookie",
      "referrer-policy": "same-origin",
      "content-security-policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    },
  });
}

async function readFields(request: Request): Promise<Fields | "too_large" | "bad_body"> {
  const type = (request.headers.get("content-type") ?? "").toLowerCase();
  if (!type.includes("application/json") && !type.includes("application/x-www-form-urlencoded")) return "bad_body";
  const lengthHeader = request.headers.get("content-length");
  if (lengthHeader !== null && !/^\d+$/.test(lengthHeader.trim())) return "bad_body";
  if (Number(lengthHeader ?? "0") > MAX_BODY_BYTES) return "too_large";
  // Stream with a running cap so a chunked body with no Content-Length can't fill the isolate.
  const chunks: Uint8Array[] = [];
  let total = 0;
  if (request.body) {
    const reader = request.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > MAX_BODY_BYTES) {
        await reader.cancel().catch(() => {});
        return "too_large";
      }
      chunks.push(value);
    }
  }
  const buf = new Uint8Array(total);
  let offset = 0;
  for (const c of chunks) {
    buf.set(c, offset);
    offset += c.byteLength;
  }
  const text = new TextDecoder().decode(buf);
  let raw: Record<string, unknown>;
  if (type.includes("application/json")) {
    try {
      const parsed = JSON.parse(text);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return "bad_body";
      raw = parsed as Record<string, unknown>;
    } catch {
      return "bad_body";
    }
  } else if (type.includes("application/x-www-form-urlencoded")) {
    raw = Object.fromEntries(new URLSearchParams(text));
  } else {
    return "bad_body";
  }
  const pdf = typeof raw.pdf_page === "number" ? String(raw.pdf_page) : raw.pdf_page;
  return {
    page: clip(raw.page_url ?? raw.page, 300),
    pdfPage: clip(pdf, 20),
    category: clip(raw.category, 60),
    details: clip(raw.details, MAX_DETAILS),
    contact: clip(raw.contact, 200),
    website: clip(raw.website, 200),
  };
}

export function validateFields(f: Fields): { ok: true; page: string; pdfPage: string | null } | { ok: false; error: string } {
  const page = safePagePath(f.page);
  if (!page) return { ok: false, error: "Enter the page address on this site, starting with /." };
  if (!(FEEDBACK_CATEGORIES as readonly string[]).includes(f.category)) return { ok: false, error: "Choose what kind of problem it is." };
  if (f.details.length < 3) return { ok: false, error: "Describe what looks wrong." };
  if (f.pdfPage && !/^\d{1,5}$/.test(f.pdfPage)) return { ok: false, error: "The PDF page should be a number." };
  return { ok: true, page, pdfPage: f.pdfPage || null };
}

async function sha256Hex(value: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function sameOrigin(request: Request, url: URL): boolean {
  const origin = request.headers.get("origin");
  if (origin !== null) return origin === url.origin;
  // No Origin header: non-browser API clients are fine, but a browser that says cross-site is not.
  const site = (request.headers.get("sec-fetch-site") ?? "").toLowerCase();
  return !site || site === "same-origin" || site === "none";
}

export async function handleFeedback(request: Request, env: FeedbackEnv, chrome: FeedbackChrome, ctx?: { waitUntil(p: Promise<unknown>): void }): Promise<Response> {
  const url = new URL(request.url);
  const method = request.method.toUpperCase();
  const api = url.pathname === "/api/feedback";

  if (method === "GET" || method === "HEAD") {
    if (api) {
      return jsonResponse({ method: "POST", fields: { page_url: "required, a path on this site", pdf_page: "optional integer", category: FEEDBACK_CATEGORIES, details: `required, up to ${MAX_DETAILS} characters`, contact: "optional" } }, 200);
    }
    const html = renderFeedbackPage(chrome, {
      page: safePagePath(url.searchParams.get("page")),
      pdfPage: (url.searchParams.get("pdf_page") ?? "").match(/^\d{1,5}$/)?.[0] ?? "",
      sent: url.searchParams.get("sent") === "1",
    });
    return method === "HEAD" ? new Response(null, htmlResponse(html)) : htmlResponse(html);
  }
  if (method !== "POST") {
    return jsonResponse({ error: "method_not_allowed" }, 405, { allow: "GET, HEAD, POST" });
  }
  if (!sameOrigin(request, url)) {
    return jsonResponse({ error: "cross_origin_forbidden" }, 403);
  }

  const fields = await readFields(request);
  if (fields === "too_large") return jsonResponse({ error: "payload_too_large", max_bytes: MAX_BODY_BYTES }, 413);
  if (fields === "bad_body") return jsonResponse({ error: "unsupported_body", accepted: ["application/json", "application/x-www-form-urlencoded"] }, 415);

  const redirectSent = (page: string) =>
    new Response(null, { status: 303, headers: { location: `/feedback?sent=1${page ? `&page=${encodeURIComponent(page)}` : ""}`, ...NO_STORE } });

  // Honeypot: bots that fill the hidden field get a normal-looking success and nothing is stored.
  if (fields.website) {
    return api ? jsonResponse({ ok: true }, 201) : redirectSent(safePagePath(fields.page));
  }

  const check = validateFields(fields);
  if (!check.ok) {
    if (api) return jsonResponse({ error: "invalid", message: check.error }, 400);
    return htmlResponse(renderFeedbackPage(chrome, { page: safePagePath(fields.page), error: check.error, values: fields }), 400);
  }

  try {
    return await storeReport(request, env, chrome, ctx, api, fields, check, redirectSent);
  } catch (error) {
    // e.g. a fresh release D1 without migration 0002: say so plainly instead of a bare 500.
    console.error("feedback store failed", error instanceof Error ? error.message : String(error));
    const message = "Reports cannot be saved right now. Please try again later.";
    return api
      ? jsonResponse({ error: "unavailable", message }, 503)
      : htmlResponse(renderFeedbackPage(chrome, { page: check.page, error: message, values: fields }), 503);
  }
}

/** Best effort: the report is already stored. Logs never carry the key, addresses or report text. */
async function sendReportEmail(env: FeedbackEnv, text: string, category: string): Promise<void> {
  const from = env.FEEDBACK_FROM_EMAIL?.trim();
  const to = env.FEEDBACK_TO_EMAIL?.trim();
  if (!from || !to) {
    const missing = [!from && "FEEDBACK_FROM_EMAIL", !to && "FEEDBACK_TO_EMAIL"].filter(Boolean).join(", ");
    console.error(`feedback email skipped: ${missing} not set`);
    return;
  }
  const host = URL.canParse(env.PUBLIC_BASE_URL ?? "") ? new URL(env.PUBLIC_BASE_URL!).host : "";
  try {
    const response = await fetch("https://api.resend.com/emails", {
      method: "POST",
      headers: { authorization: `Bearer ${env.RESEND_API_KEY}`, "content-type": "application/json" },
      body: JSON.stringify({ from, to: [to], subject: `${host || "Site"} report: ${category}`, text }),
    });
    if (!response.ok) console.error(`feedback email failed: HTTP ${response.status}`);
    await response.body?.cancel();
  } catch (error) {
    console.error("feedback email failed:", error instanceof Error ? error.name : "network error");
  }
}

async function storeReport(
  request: Request,
  env: FeedbackEnv,
  chrome: FeedbackChrome,
  ctx: { waitUntil(p: Promise<unknown>): void } | undefined,
  api: boolean,
  fields: Fields,
  check: { page: string; pdfPage: string | null },
  redirectSent: (page: string) => Response,
): Promise<Response> {
  const ip = request.headers.get("cf-connecting-ip") ?? "";
  const ipHash = ip ? await sha256Hex(`foipop-feedback:${ip}`) : null;
  const now = new Date();
  if (ipHash) {
    const since = new Date(now.getTime() - 3600_000).toISOString();
    const row = await env.DB.prepare("SELECT COUNT(*) AS n FROM public_feedback_reports WHERE ip_hash = ?1 AND created_at >= ?2")
      .bind(ipHash, since)
      .first<{ n: number }>();
    if ((row?.n ?? 0) >= RATE_LIMIT_PER_HOUR) {
      return api
        ? jsonResponse({ error: "rate_limited" }, 429, { "retry-after": "3600" })
        : htmlResponse(renderFeedbackPage(chrome, { page: check.page, error: "Too many reports from this connection in the last hour. Please try again later.", values: fields }), 429);
    }
  }

  const id = crypto.randomUUID();
  await env.DB.prepare(
    "INSERT INTO public_feedback_reports (id, created_at, page_path, pdf_page, category, details, contact, user_agent, ip_hash) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
  )
    .bind(id, now.toISOString(), check.page, check.pdfPage, fields.category, fields.details, fields.contact || null, (request.headers.get("user-agent") ?? "").slice(0, 300) || null, ipHash)
    .run();

  if (env.RESEND_API_KEY) {
    const send = sendReportEmail(env, `Page: ${check.page}\nPDF page: ${check.pdfPage ?? "-"}\nCategory: ${fields.category}\nContact: ${fields.contact || "-"}\nReport id: ${id}\n\n${fields.details}`, fields.category);
    if (ctx) ctx.waitUntil(send);
  }

  return api ? jsonResponse({ ok: true, id }, 201) : redirectSent(check.page);
}
