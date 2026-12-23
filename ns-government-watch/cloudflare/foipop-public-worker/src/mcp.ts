// Stateless, read-only remote MCP server (Streamable HTTP, JSON responses only).
// No sessions, no Durable Objects, no SSE stream. Every tool is a GET on an existing
// public route through the Worker's own fetch handler, so it reuses that route's
// validation, bounded D1 queries, R2 objects and edge cache, and returns the same JSON.

export type Dispatch = (pathAndQuery: string) => Promise<Response>;

export const MCP_MAX_BODY_BYTES = 64 * 1024;
// Tool payloads are serialized twice (structuredContent + a text block); this caps one copy.
export const MCP_MAX_RESULT_BYTES = 200_000;
export const MCP_PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"];
const SERVER_INFO = { name: "foipop", title: "Nova Scotia FOIPOP Records", version: "1.0.0" };

export const CORS_HEADERS: Record<string, string> = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET, HEAD, POST, OPTIONS",
  "access-control-allow-headers": "content-type, accept, mcp-protocol-version, mcp-session-id, last-event-id",
  "access-control-expose-headers": "x-foipop-release-id, x-foipop-record-id, x-foipop-artifact-version, x-foipop-cache, mcp-protocol-version",
  "access-control-max-age": "86400",
};
const JSON_HEADERS = { ...CORS_HEADERS, "content-type": "application/json; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff" };

type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
type Args = Record<string, unknown>;
type Prop = { type: "string" | "integer"; description: string; enum?: string[]; pattern?: string; maxLength?: number; minimum?: number; maximum?: number; default?: Json };
type Tool = {
  name: string;
  title: string;
  description: string;
  properties: Record<string, Prop>;
  required?: string[];
  run: (args: Args, dispatch: Dispatch) => Promise<ToolResult>;
};
type ToolResult = { ok: true; data: Record<string, unknown> } | { ok: false; error: string; detail?: unknown };

class ArgError extends Error {}

const RECORD_ID = "^[a-z0-9][a-z0-9-]{0,63}$";
const DATASET_ID = "^[a-z0-9][a-z0-9-]{2,80}$";
const SLICE_KEY = "^(all|term:[a-z0-9-]{1,40}|year:[0-9]{4})$";
const text = (description: string, maxLength = 200, extra: Partial<Prop> = {}): Prop => ({ type: "string", description, maxLength, ...extra });
const int = (description: string, minimum: number, maximum: number, dflt: number): Prop => ({ type: "integer", description, minimum, maximum, default: dflt });

/** Validates arguments against the tool's own schema: unknown keys, types, enums, patterns and ranges. */
function validate(tool: Tool, raw: unknown): Args {
  if (raw === undefined || raw === null) raw = {};
  if (typeof raw !== "object" || Array.isArray(raw)) throw new ArgError("arguments must be an object");
  const args = raw as Args;
  for (const key of Object.keys(args)) {
    if (!Object.hasOwn(tool.properties, key)) throw new ArgError(`unknown argument: ${key}`);
  }
  for (const key of tool.required ?? []) {
    if (args[key] === undefined || args[key] === null || args[key] === "") throw new ArgError(`missing required argument: ${key}`);
  }
  const out: Args = {};
  for (const [key, prop] of Object.entries(tool.properties)) {
    const value = args[key];
    if (value === undefined || value === null) {
      if (prop.default !== undefined) out[key] = prop.default;
      continue;
    }
    if (prop.type === "integer") {
      if (typeof value !== "number" || !Number.isInteger(value)) throw new ArgError(`${key} must be an integer`);
      if (value < prop.minimum! || value > prop.maximum!) throw new ArgError(`${key} must be between ${prop.minimum} and ${prop.maximum}`);
    } else {
      if (typeof value !== "string") throw new ArgError(`${key} must be a string`);
      if (prop.maxLength !== undefined && value.length > prop.maxLength) throw new ArgError(`${key} is longer than ${prop.maxLength} characters`);
      if (prop.enum && !prop.enum.includes(value)) throw new ArgError(`${key} must be one of: ${prop.enum.join(", ")}`);
      if (prop.pattern && !new RegExp(prop.pattern).test(value)) throw new ArgError(`${key} does not match ${prop.pattern}`);
    }
    out[key] = value;
  }
  return out;
}

function query(args: Args, keys: string[]): string {
  const params = new URLSearchParams();
  for (const key of keys) {
    const value = args[key];
    if (value !== undefined && value !== "") params.set(key, String(value));
  }
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

/**
 * Body as a decoded stream. Dispatch asks for identity, but an edge-cache hit can still carry
 * `content-encoding: gzip` over bytes the runtime already decoded, so the header alone is not
 * trusted: only a body that starts with the gzip magic bytes (1f 8b) is decompressed.
 */
function decodedBody(res: Response): ReadableStream<Uint8Array> | null {
  if (!res.body) return null;
  if ((res.headers.get("content-encoding") ?? "").toLowerCase() !== "gzip") return res.body;
  const reader = res.body.getReader();
  let inner: ReadableStreamDefaultReader<Uint8Array> | null = null;
  let cancelled = false;
  // Hold enough leading bytes to see both gzip magic bytes (1f 8b), however the body is chunked.
  // Built lazily in pull(), not start(): workerd may call pull() before an async start() settles.
  async function open(): Promise<ReadableStreamDefaultReader<Uint8Array>> {
    let held = new Uint8Array(0);
    let ended = false;
    while (held.length < 2) {
      const { done, value } = await reader.read();
      if (done) { ended = true; break; }
      const joined = new Uint8Array(held.length + value.length);
      joined.set(held); joined.set(value, held.length);
      held = joined;
    }
    const gz = held.length >= 2 && held[0] === 0x1f && held[1] === 0x8b;
    let first: Uint8Array | null = held.length ? held : null;
    const replay = new ReadableStream<Uint8Array>({
      async pull(c) {
        if (first) { c.enqueue(first); first = null; return; }
        if (ended) { c.close(); return; }
        const { done, value } = await reader.read();
        if (done) c.close(); else c.enqueue(value);
      },
      cancel(reason) { return reader.cancel(reason); },
    }, { highWaterMark: 0 });
    return (gz ? replay.pipeThrough(new DecompressionStream("gzip")) : replay).getReader();
  }
  // Pull-based: one upstream chunk per downstream read, so a reader that stops early
  // (readTextWindow) stops the decompression too, and cancel reaches the source.
  return new ReadableStream<Uint8Array>({
    async pull(controller) {
      if (!inner) {
        const opened = await open();
        if (cancelled) { await opened.cancel(); return; }
        inner = opened;
      }
      const { done, value } = await inner.read();
      if (done) controller.close(); else controller.enqueue(value);
    },
    cancel(reason) { cancelled = true; return inner ? inner.cancel(reason) : reader.cancel(reason); },
  }, { highWaterMark: 0 });
}

async function readText(res: Response): Promise<string> {
  const body = decodedBody(res);
  return body ? await new Response(body).text() : "";
}

/**
 * Streams the text and keeps only characters [start, start + count), plus whether more
 * follow. Memory stays bounded by the window whatever the record size or offset; the full
 * length is known only when the stream ends inside or before the window.
 */
async function readTextWindow(res: Response, start: number, count: number):
    Promise<{ text: string; start: number; length: number | null; more: boolean }> {
  const body = decodedBody(res);
  if (!body) return { text: "", start: 0, length: 0, more: false };
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let seen = 0;
  let text = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) {
      const from = Math.min(start, seen);
      // Offset past the end: return the tail start like the old slice did (empty window).
      return { text: start <= seen ? text : "", start: from, length: seen, more: false };
    }
    const chunkStart = seen;
    seen += value.length;
    if (seen > start) text += value.slice(Math.max(0, start - chunkStart));
    if (text.length > count) {
      await reader.cancel();
      return { text: text.slice(0, count), start, length: null, more: true };
    }
  }
}

async function getJson(dispatch: Dispatch, path: string): Promise<ToolResult> {
  const res = await dispatch(path);
  const body = await readText(res);
  let parsed: unknown;
  try { parsed = JSON.parse(body); } catch { parsed = undefined; }
  if (res.status !== 200 || !parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    const err = parsed && typeof parsed === "object" && "error" in parsed ? String((parsed as { error: unknown }).error) : `http_${res.status}`;
    return { ok: false, error: err, detail: { status: res.status, path } };
  }
  return { ok: true, data: parsed as Record<string, unknown> };
}

export const TOOLS: Tool[] = [
  {
    name: "search_foipop_records",
    title: "Search FOIPOP records",
    description: "Full-text and metadata search over Nova Scotia FOIPOP releases (same as GET /api/search). Returns one result per record, newest or oldest first by publication date (not ranked by relevance), with the matching passage, its anchor URL and the official source and PDF links. Page with offset while has_more is true. Facet counts are omitted here; get them from /records/facets.json.",
    properties: {
      q: text("Words to find, all required, in any order. Plain text: no wildcards, minus, AND/OR or phrases. Empty lists all records.", 200),
      organization: text("Exact department name as listed in /records/facets.json (facet 'organization'), e.g. 'JUS, Justice'.", 200),
      sort: text("Publication-date order.", 10, { enum: ["newest", "oldest"], default: "newest" }),
      redaction_presence: text("'present' = redactions detected; 'unknown' = none detected (not a confirmation there are none).", 10, { enum: ["present", "unknown"] }),
      ocr_quality: text("Records with at least one passage read at this level, e.g. 'good_ocr' or 'embedded_exact'.", 200),
      confidence_bucket: text("Extraction confidence bucket, e.g. 'high'.", 200),
      public_warning: text("Records carrying this public warning, e.g. 'redaction_present'.", 200),
      source_availability: text("Whether the official source is available.", 12, { enum: ["available", "missing"] }),
      year: text("Release year (yyyy). Not combinable with from/to.", 4, { pattern: "^[0-9]{4}$" }),
      from: text("Released on or after this date (yyyy-mm-dd).", 10, { pattern: "^[0-9]{4}-[0-9]{2}-[0-9]{2}$" }),
      to: text("Released on or before this date (yyyy-mm-dd, inclusive).", 10, { pattern: "^[0-9]{4}-[0-9]{2}-[0-9]{2}$" }),
      limit: int("Results per page.", 1, 25, 10),
      offset: int("Results to skip.", 0, 10000, 0),
    },
    async run(args, dispatch) {
      const result = await getJson(dispatch, `/api/search${query(args, ["q", "organization", "sort", "redaction_presence", "ocr_quality", "confidence_bucket", "public_warning", "source_availability", "year", "from", "to", "limit", "offset"])}`);
      if (!result.ok) return result;
      const { facets: _facets, ...rest } = result.data;
      return { ok: true, data: rest };
    },
  },
  {
    name: "get_foipop_record",
    title: "Get one FOIPOP record",
    description: "One record by record_id (from search results). format 'summary' (default) returns metadata, quality flags and official links (GET /api/records/<id>). format 'text' returns the extracted plain text (GET /records/<id>.txt) in chunks: read text_offset/max_chars and continue from next_text_offset while truncated is true. Extracted text can contain OCR errors; verify quotes against official_pdf_url.",
    properties: {
      record_id: text("Record id, e.g. '7sxr-t8zc'.", 64, { pattern: RECORD_ID }),
      format: text("What to return.", 10, { enum: ["summary", "text"], default: "summary" }),
      text_offset: int("format=text only: character offset to start from.", 0, 50_000_000, 0),
      max_chars: int("format=text only: maximum characters to return.", 1000, 50_000, 20_000),
    },
    required: ["record_id"],
    async run(args, dispatch) {
      const id = String(args.record_id);
      const summary = await getJson(dispatch, `/api/records/${id}`);
      if (!summary.ok || args.format !== "text") return summary;
      const res = await dispatch(`/records/${id}.txt`);
      if (res.status !== 200) return { ok: false, error: `text_unavailable`, detail: { status: res.status } };
      const window = await readTextWindow(res, Number(args.text_offset), Number(args.max_chars));
      const end = window.start + window.text.length;
      return {
        ok: true,
        data: {
          ...summary.data,
          text: window.text,
          text_offset: window.start,
          // null when the window ended before the record did (the rest was not read).
          text_length: window.length,
          truncated: window.more,
          next_text_offset: window.more ? end : null,
          text_url: `/records/${id}.txt`,
        },
      };
    },
  },
  {
    name: "list_foipop_datasets",
    title: "List extracted data tables",
    description: "Search the catalogue of tables extracted from FOIPOP PDFs (same as GET /api/datasets). Each result names its record (asset_id), PDF page and official PDF link. Bulk use: download https://foipop.com/datasets/download/all-clean.zip instead of paging.",
    properties: {
      q: text("Words that must all appear in the caption, headers, department or request number.", 120),
      department: text("Exact department name.", 200),
      year: text("Four-digit year.", 4, { pattern: "^[0-9]{4}$" }),
      topic: text("Topic slug.", 20, { enum: ["budgets", "housing", "environment", "health", "highways", "education", "justice"] }),
      status: text("'clean' = clean tables; 'reconciled' = totals checked.", 12, { enum: ["clean", "reconciled"] }),
      limit: int("Results per page.", 1, 50, 10),
      offset: int("Results to skip.", 0, 50000, 0),
    },
    async run(args, dispatch) {
      const result = await getJson(dispatch, `/api/datasets${query(args, ["q", "department", "year", "topic", "status", "limit", "offset"])}`);
      if (!result.ok) return result;
      if (result.data.available === false) return { ok: false, error: "dataset_catalog_unavailable" };
      return result;
    },
  },
  {
    name: "get_foipop_dataset",
    title: "Get one data table",
    description: "One extracted table by dataset_id (GET /datasets/<id>.json): headers and rows, with the record, PDF page and official PDF link. Rows are capped by max_rows; full CSV at /datasets/<id>.csv.",
    properties: {
      dataset_id: text("Dataset id from list_foipop_datasets, e.g. '24yi-a4ji-p0005'.", 81, { pattern: DATASET_ID }),
      max_rows: int("Maximum rows to return.", 1, 500, 200),
    },
    required: ["dataset_id"],
    async run(args, dispatch) {
      const id = String(args.dataset_id);
      const result = await getJson(dispatch, `/datasets/${id}.json`);
      if (!result.ok) return result;
      const rows = Array.isArray(result.data.rows) ? result.data.rows : [];
      const max = Number(args.max_rows);
      return {
        ok: true,
        data: { ...result.data, rows: rows.slice(0, max), row_count: rows.length, truncated: rows.length > max, csv_url: `/datasets/${id}.csv` },
      };
    },
  },
  {
    name: "get_transparency_observatory",
    title: "Get redaction statistics",
    description: "Redaction and release statistics from the Transparency Observatory (from GET /api/transparency). section 'overview' (default) returns province-wide totals, by year, by government term and the available slice keys; 'by_department', 'by_exemption' and 'top_redacted' return those tables; 'slice' returns portfolios, departments, ministers and exemptions for one slice_key such as 'all', 'term:houston-2' or 'year:2023'. CSVs: /transparency/by-minister.csv, by-department.csv, by-year.csv, by-exemption.csv.",
    properties: {
      section: text("Which part to return.", 20, { enum: ["overview", "by_department", "by_exemption", "top_redacted", "slice"], default: "overview" }),
      slice_key: text("section=slice only: 'all', 'term:<id>' or 'year:<yyyy>'.", 45, { pattern: SLICE_KEY }),
    },
    async run(args, dispatch) {
      const section = String(args.section);
      if (section !== "slice" && args.slice_key !== undefined) throw new ArgError("slice_key is only valid with section=slice");
      if (section === "slice" && !args.slice_key) throw new ArgError("section=slice requires slice_key");
      const result = await getJson(dispatch, "/api/transparency");
      if (!result.ok) return result;
      const d = result.data as Record<string, unknown>;
      const slices = (d.slices && typeof d.slices === "object" ? d.slices : {}) as Record<string, unknown>;
      if (section === "overview") {
        return { ok: true, data: { generated_at: d.generated_at, summary: d.summary, by_year: d.by_year, by_term: d.by_term, slice_keys: Object.keys(slices) } };
      }
      if (section === "slice") {
        const key = String(args.slice_key);
        if (!Object.hasOwn(slices, key)) return { ok: false, error: "slice_not_found", detail: { slice_keys: Object.keys(slices) } };
        return { ok: true, data: { generated_at: d.generated_at, slice_key: key, ...(slices[key] as Record<string, unknown>) } };
      }
      return { ok: true, data: { generated_at: d.generated_at, [section]: d[section] } };
    },
  },
];

export function toolDescriptors() {
  return TOOLS.map((tool) => ({
    name: tool.name,
    title: tool.title,
    description: tool.description,
    inputSchema: {
      type: "object",
      properties: Object.fromEntries(Object.entries(tool.properties).map(([key, prop]) => [key, prop])),
      ...(tool.required ? { required: tool.required } : {}),
      additionalProperties: false,
    },
    annotations: { title: tool.title, readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  }));
}

const INSTRUCTIONS = "Read-only access to foipop.com, a research copy of Nova Scotia FOIPOP releases. It is not the official government source: cite and verify against each record's official_pdf_url. Extracted text can contain OCR errors; redacted passages are not recoverable. For bulk work prefer the downloads listed at https://foipop.com/developers over paging through tools.";

function rpcResult(id: Json, result: unknown): Response {
  return new Response(JSON.stringify({ jsonrpc: "2.0", id, result }), { status: 200, headers: JSON_HEADERS });
}
function rpcError(id: Json, code: number, message: string, status = 200, data?: unknown): Response {
  return new Response(JSON.stringify({ jsonrpc: "2.0", id, error: { code, message, ...(data === undefined ? {} : { data }) } }), { status, headers: JSON_HEADERS });
}

async function readBody(request: Request): Promise<string | null> {
  const declared = request.headers.get("content-length");
  if (declared !== null && Number(declared) > MCP_MAX_BODY_BYTES) return null;
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MCP_MAX_BODY_BYTES) { await reader.cancel(); return null; }
    chunks.push(value);
  }
  const all = new Uint8Array(size);
  let at = 0;
  for (const chunk of chunks) { all.set(chunk, at); at += chunk.byteLength; }
  return new TextDecoder().decode(all);
}

async function callTool(id: Json, params: Record<string, unknown>, dispatch: Dispatch): Promise<Response> {
  const tool = TOOLS.find((t) => t.name === params.name);
  if (!tool) return rpcError(id, -32602, `Unknown tool: ${String(params.name)}`);
  const toolError = (message: string, detail?: unknown) => rpcResult(id, {
    content: [{ type: "text", text: JSON.stringify({ error: message, ...(detail === undefined ? {} : { detail }) }) }],
    isError: true,
  });
  let result: ToolResult;
  try {
    result = await tool.run(validate(tool, params.arguments), dispatch);
  } catch (error) {
    if (error instanceof ArgError) return toolError(`invalid_arguments: ${error.message}`);
    throw error;
  }
  if (!result.ok) return toolError(result.error, result.detail);
  const serialized = JSON.stringify(result.data);
  const bytes = new TextEncoder().encode(serialized).byteLength;
  if (bytes > MCP_MAX_RESULT_BYTES) {
    return toolError("result_too_large", { bytes, max_bytes: MCP_MAX_RESULT_BYTES, hint: "Lower limit, max_rows or max_chars." });
  }
  return rpcResult(id, { content: [{ type: "text", text: serialized }], structuredContent: result.data, isError: false });
}

export async function handleMcp(request: Request, dispatch: Dispatch): Promise<Response> {
  const method = request.method.toUpperCase();
  if (method === "OPTIONS") return new Response(null, { status: 204, headers: CORS_HEADERS });
  if (method !== "POST") {
    // No server-initiated SSE stream and no sessions to DELETE (stateless server).
    return new Response(JSON.stringify({ error: "method_not_allowed" }), { status: 405, headers: { ...JSON_HEADERS, allow: "POST, OPTIONS" } });
  }
  const mediaType = (request.headers.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
  if (mediaType !== "application/json") {
    return rpcError(null, -32600, "Content-Type must be application/json", 415);
  }
  const version = request.headers.get("mcp-protocol-version");
  if (version !== null && !MCP_PROTOCOL_VERSIONS.includes(version)) {
    return rpcError(null, -32600, `Unsupported MCP-Protocol-Version: ${version.slice(0, 40)}`, 400, { supported: MCP_PROTOCOL_VERSIONS });
  }
  const raw = await readBody(request);
  if (raw === null) return rpcError(null, -32600, `Request body exceeds ${MCP_MAX_BODY_BYTES} bytes`, 413);
  let message: unknown;
  try { message = JSON.parse(raw); } catch { return rpcError(null, -32700, "Parse error", 400); }
  if (Array.isArray(message)) return rpcError(null, -32600, "JSON-RPC batches are not supported", 400);
  if (!message || typeof message !== "object") return rpcError(null, -32600, "Invalid Request", 400);
  const msg = message as Record<string, unknown>;
  if (msg.jsonrpc !== "2.0") return rpcError(null, -32600, "Invalid Request: jsonrpc must be \"2.0\"", 400);
  const hasId = "id" in msg;
  // Client responses (no method) and notifications (no id) are accepted with no body.
  if (typeof msg.method !== "string") {
    if (hasId && ("result" in msg || "error" in msg)) return new Response(null, { status: 202, headers: CORS_HEADERS });
    return rpcError(null, -32600, "Invalid Request: method must be a string", 400);
  }
  if (!hasId) return new Response(null, { status: 202, headers: CORS_HEADERS });
  const id = msg.id;
  if (typeof id !== "string" && !(typeof id === "number" && Number.isFinite(id))) {
    return rpcError(null, -32600, "Invalid Request: id must be a string or number", 400);
  }
  const params = msg.params === undefined ? {} : msg.params;
  if (!params || typeof params !== "object" || Array.isArray(params)) return rpcError(id, -32602, "params must be an object");
  const p = params as Record<string, unknown>;
  switch (msg.method) {
    case "initialize": {
      const requested = typeof p.protocolVersion === "string" ? p.protocolVersion : "";
      const protocolVersion = MCP_PROTOCOL_VERSIONS.includes(requested) ? requested : MCP_PROTOCOL_VERSIONS[0];
      return rpcResult(id, { protocolVersion, capabilities: { tools: { listChanged: false } }, serverInfo: SERVER_INFO, instructions: INSTRUCTIONS });
    }
    case "ping":
      return rpcResult(id, {});
    case "tools/list":
      return rpcResult(id, { tools: toolDescriptors() });
    case "tools/call":
      if (typeof p.name !== "string") return rpcError(id, -32602, "params.name must be a string");
      return callTool(id, p, dispatch);
    default:
      return rpcError(id, -32601, `Method not found: ${msg.method.slice(0, 80)}`);
  }
}
