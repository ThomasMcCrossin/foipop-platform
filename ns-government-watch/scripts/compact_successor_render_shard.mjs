#!/usr/bin/env node
// Parameterized successor render shard for the FOIPOP compact record release.
// Port of the W3-C render_shard.mjs with no hardcoded worktree/release/artifact paths.
// Self-contained: whitespace-table detection and exemption-section matching are inlined.
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import zlib from "node:zlib";
import { DatabaseSync } from "node:sqlite";
import { parseArgs } from "node:util";
import { pathToFileURL } from "node:url";

// ---------------------------------------------------------------------------
// Inlined pure helpers (formerly ws_tables.mjs and exemptions.mjs)
// ---------------------------------------------------------------------------

// JS port of scripts/foipop_record_artifact.py detect_whitespace_tables (#137).
const WS_SPLIT = /\s{2,}|\t+/;
const WS_NUMERIC = /^(\()?[-+]?\$? ?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)? ?%?(\))?[*†‡]?$/;
const WS_EMPTY = /^(?:-|—|–|n\/?a|\[?redacted\]?)$/i;
const WS_EXEMPTION_TITLE = /^(?:s\.?\s*)?\d{1,2}\(\d+\)(?:\([a-z]+\))*(?:[,\s]+\d{1,2}\(\d+\)(?:\([a-z]+\))*)*$/i;
const WS_REJECT = /^(?:[-*•▪◦·>•●▪■–—]|\(?(?:\d+|[a-z]|[ivx]+)[.)]\s|(?:from|to|cc|bcc|sent|date|subject|re|fw|fwd|attachments?)\s*:)/i;

function wsCells(line) {
  const s = line.trim();
  if (!s || WS_REJECT.test(s)) return null;
  const cells = s.split(WS_SPLIT).map((c) => (c ?? "").trim()).filter(Boolean);
  return cells.length >= 2 ? cells : null;
}
const wsIsNumber = (c) => { const m = WS_NUMERIC.exec(c); return !!m && !!m[1] === !!m[2]; };
const wsIsNumeric = (c) => wsIsNumber(c) || WS_EMPTY.test(c);
const wsYearHeader = (row) => {
  const y = row.slice(1);
  return !wsIsNumeric(row[0])
    && y.length >= 2
    && y.every((v) => /^(?:19|20)\d\d$/.test(v))
    && y.every((v, i) => i === 0 || Number(y[i - 1]) < Number(v));
};
const wsHeader = (row) => (wsYearHeader(row) || !row.slice(1).every(wsIsNumeric) ? row : null);

function detectWhitespaceTables(text, minRows = 3) {
  const lines = (text || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
  const found = [];
  let i = 0;
  while (i < lines.length) {
    const cells = wsCells(lines[i]);
    if (!cells) { i++; continue; }
    const width = cells.length;
    let j = i;
    const run = [];
    while (j < lines.length) {
      const c = wsCells(lines[j]);
      if (!c || c.length !== width) break;
      run.push(c);
      j++;
    }
    const h = wsHeader(run[0]);
    const body = h ? run.slice(1) : run;
    let ok = body.length > 0 && body.every((r) => r.slice(1).every(wsIsNumeric));
    const real = body.reduce((n, r) => n + r.slice(1).filter(wsIsNumber).length, 0);
    ok = ok && real * 2 >= body.length * (width - 1);
    ok = ok && !body.some((r) => new Set(r).size === 1);
    ok = ok && !body.every((r) => r[0].trimEnd().endsWith(":"));
    const hOk = !h || h.every((x) => x.length <= 40 && x.split(/\s+/).filter(Boolean).length <= 5);
    if (body.length >= minRows && ok && hOk && body.every((r) => r[0].length <= 60)) {
      let title = null;
      let titleLine = null;
      let k = i - 1;
      while (k >= 0 && !lines[k].trim()) k--;
      if (k >= 0 && i - k <= 3 && (k === 0 || !lines[k - 1].trim())) {
        const cand = lines[k].trim();
        if (cand.length <= 120 && !wsCells(lines[k]) && !/[.,;:]$/.test(cand) && !WS_EXEMPTION_TITLE.test(cand)) {
          title = cand;
          titleLine = k;
        }
      }
      found.push({ start: i, end: j, title, titleLine, header: h, rows: (h ? [h] : []).concat(body) });
      i = j;
    } else {
      i++;
    }
  }
  return found;
}

// JS mirror of scripts/foipop_exemptions.py (#120): the facet uses the same rule as /transparency.
const FOIPOP_RE = /(?<![A-Za-z0-9])(?:s\.?[ \t]*)?(12\(1\)|13\(1\)|14\(1\)|15\(1\)|17\(1\)|18\(1\)|19\(1\)|20\(1\)|21\(1\))(?![A-Za-z0-9])/g;
const SEC16_RE = /\b(?:s\.?\s*16|section\s+16)\b/i;
function citedSections(text) {
  const out = new Set();
  if (!text) return out;
  for (const m of text.matchAll(FOIPOP_RE)) out.add(m[1]);
  if (SEC16_RE.test(text)) out.add("16");
  return out;
}

// ---------------------------------------------------------------------------
// CLI parsing
// ---------------------------------------------------------------------------
const { values: args } = parseArgs({
  options: {
    shard: { type: "string" },
    shards: { type: "string" },
    db: { type: "string" },
    worktree: { type: "string" },
    out: { type: "string" },
    "css-sha": { type: "string" },
    "css-size": { type: "string" },
    verdicts: { type: "string" },
    "text-checks": { type: "string" },
    "scans-db": { type: "string" },
    "related-map": { type: "string" },
    "visual-plates": { type: "string" },
    "datasets-dir": { type: "string" },
    "batch-tag": { type: "string" },
  },
  allowPositionals: false,
});

function requireArg(name) {
  const v = args[name];
  if (v === undefined || v === null || String(v) === "") {
    throw new Error(`Missing required --${name}`);
  }
  return String(v);
}
function requireInt(name, { min = Number.NEGATIVE_INFINITY } = {}) {
  const raw = requireArg(name);
  const n = Number(raw);
  if (!Number.isInteger(n) || n < min) throw new Error(`--${name} must be an integer >= ${min} (got ${raw})`);
  return n;
}

const shardIdx = requireInt("shard", { min: 0 });
const shardCount = requireInt("shards", { min: 1 });
if (shardIdx >= shardCount) throw new Error(`--shard ${shardIdx} must be < --shards ${shardCount}`);
const dbPath = requireArg("db");
const worktree = requireArg("worktree");
const outDir = requireArg("out");
const cssSha = requireArg("css-sha");
const cssSize = requireInt("css-size", { min: 0 });
const verdictsPath = args.verdicts ?? "";
const textChecksPath = args["text-checks"] ?? "";
const scansDbPath = args["scans-db"] ?? "";
const relatedMapPath = args["related-map"] ?? "";
const visualPlatesPath = args["visual-plates"] ?? "";
const datasetsDir = args["datasets-dir"] ?? "";
const batchTag = args["batch-tag"] ?? "dec2026-6392";

const { renderRecord } = await import(pathToFileURL(path.join(worktree, "ns-government-watch/record-artifacts/dist/render.js")).href);
const { blockId, digest } = await import(pathToFileURL(path.join(worktree, "ns-government-watch/record-artifacts/dist/validate.js")).href);

// ---------------------------------------------------------------------------
// Verdicts (#152 W2-C: per-page badge-honesty verdicts)
// ---------------------------------------------------------------------------
const verdicts = new Map();
if (verdictsPath && !process.env.VERDICTS_OFF) {
  for (const line of fs.readFileSync(verdictsPath, "utf8").split("\n")) {
    if (!line.trim()) continue;
    const [aid, pg, ocrCap, confCap, reviewCap, preferScan, note, warns, fabIds] = JSON.parse(line);
    verdicts.set(`${aid}\u0000${pg}`, { ocrCap, confCap, reviewCap, preferScan, note, warns, fab: new Set(fabIds) });
  }
}
const OCR_ORDER = ["unusable_ocr", "weak_ocr", "usable_ocr", "good_ocr", "embedded_exact"];
const CONF_ORDER = ["unknown", "low", "medium", "high"];
const STATUS_ORDER = ["unresolved", "candidate", "validated"];
function capTo(value, ceiling, order) {
  if (!ceiling) return value;
  const v = order.indexOf(value), c = order.indexOf(ceiling);
  if (v < 0 || c < 0) return value;
  return v <= c ? value : ceiling;
}
export const verdictStats = { pages: 0, applied: 0, missing: 0, fabricatedDropped: 0, preferScan: 0, notes: 0, textHeld: 0, textMasked: 0 };

// ---------------------------------------------------------------------------
// Text checks: per-page visibility results. Embedded text is published only for a page with a
// "clear" row whose text_sha256 matches the stored text. A "covered" or "unsure" row holds the
// page whatever its text source. A "masked" row supplies the text to publish instead of the stored
// text; if the stored text has changed since the check, the page is held.
// ---------------------------------------------------------------------------
const WITHHELD_NOTE = "The text of this page is withheld. View the page image or the official PDF.";
const clearTextByPage = new Map();
const heldByCheck = new Set();
const maskedByPage = new Map();
if (textChecksPath) {
  for (const line of fs.readFileSync(textChecksPath, "utf8").split("\n")) {
    if (!line.trim()) continue;
    const row = JSON.parse(line);
    const key = `${row.asset_id}\u0000${row.page_number}`;
    if (row.status === "covered" || row.status === "unsure") heldByCheck.add(key);
    else if (row.status === "masked") {
      if (typeof row.masked_text !== "string" || !row.masked_text.includes("[Redacted]") || maskedByPage.has(key)) {
        throw new Error(`--text-checks: bad masked row for ${row.asset_id} page ${row.page_number}`);
      }
      maskedByPage.set(key, row);
    } else if (row.status === "clear") {
      if (!clearTextByPage.has(key)) clearTextByPage.set(key, new Set());
      clearTextByPage.get(key).add(row.text_sha256);
    } else throw new Error(`--text-checks: unknown status ${JSON.stringify(row.status)}`);
  }
}
function isTextHeld(assetId, page) {
  const key = `${assetId}\u0000${page.page_number}`;
  if (heldByCheck.has(key)) return true;
  if (maskedByPage.has(key)) return maskedByPage.get(key).text_sha256 !== sha256Buf(Buffer.from(page.text ?? "", "utf8"));
  if (page.text_source !== "embedded_text" || !page.text.trim()) return false;
  return !clearTextByPage.get(key)?.has(sha256Buf(Buffer.from(page.text, "utf8")));
}

const objDir = path.join(outDir, "r2_objects", "objects", "sha256");
fs.mkdirSync(objDir, { recursive: true });

function sha256Buf(buf) {
  return crypto.createHash("sha256").update(buf).digest("hex");
}
function canonicalJson(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((k) => `${JSON.stringify(k)}:${canonicalJson(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}
function writeObj(buf, contentType) {
  const h = sha256Buf(buf);
  const p = path.join(objDir, h);
  if (!fs.existsSync(p)) {
    fs.writeFileSync(p, buf);
  }
  return {
    object_key: `objects/sha256/${h}`,
    sha256: h,
    byte_size: buf.byteLength,
    logical_sha256: h,
    logical_byte_size: buf.byteLength,
    content_type: contentType,
    content_encoding: "identity",
  };
}
function cleanIsoDate(pub, dc) {
  for (const raw of [pub, dc]) {
    if (!raw) continue;
    const s = String(raw).trim();
    const iso = /^(\d{4}-\d{2}-\d{2})/.exec(s);
    if (iso) return iso[1];
    const mdy = /^(\d{2})\/(\d{2})\/(\d{4})/.exec(s);
    if (mdy) return `${mdy[3]}-${mdy[1]}-${mdy[2]}`;
  }
  return "";
}
function safeUrl(raw) {
  if (!raw) return null;
  try {
    const u = new URL(String(raw).trim());
    if ((u.protocol === "https:" || u.protocol === "http:") && !u.username && !u.password) return u.href;
  } catch {}
  return null;
}

function cleanSourceText(raw) {
  if (!raw) return "";
  let s = String(raw);
  s = s.replace(/<!--[\s\S]*?-->/g, " ");
  s = s.replace(/<br\s*\/?>/gi, "\n");
  s = s.replace(/<\/?(?:p|div|span|b|strong|i|em|u|sup|sub|small|font|center|h[1-6]|li|ul|ol|blockquote)\b[^>]*>/gi, "");
  s = s.replace(/\*\*([^*\n]{1,240})\*\*/g, "$1");
  s = s.replace(/__([^_\n]{1,240})__/g, "$1");
  s = s.replace(/(^|[\s(])\*([^*\n]{2,120})\*(?=[\s).,;:!?]|$)/g, "$1$2");
  return s.trim();
}

function cleanInline(raw) {
  return cleanSourceText(raw).replace(/\s+/g, " ").trim();
}

function parseCsvRows(csvText) {
  const rows = [];
  let row = [];
  let cur = "";
  let inQuotes = false;
  for (let i = 0; i < csvText.length; i++) {
    const ch = csvText[i];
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

function buildTableContent(title, gridRows, evRef) {
  const maxRows = Math.min(gridRows.length, 150);
  const sliced = gridRows.slice(0, maxRows);
  const colCount = Math.min(20, Math.max(0, ...sliced.map((r) => r.length)));
  if (sliced.length < 2 || colCount < 2) return null;

  const cells = [];
  let cid = 0;
  const headerIds = [];
  for (let c = 0; c < colCount; c++) {
    const id = `cell-${cid++}`;
    headerIds.push(id);
    const txt = cleanInline(sliced[0][c] ?? "");
    const isRed = /^\[?redacted\]?$/i.test(txt);
    const data = isRed
      ? { raw: "", value: null, state: "redacted", basis: "redacted", evidence_refs: [evRef], estimate: null }
      : txt === ""
        ? { raw: "", value: null, state: "blank", basis: "transcription", evidence_refs: [evRef], estimate: null }
        : { raw: txt, value: txt, state: "present", basis: "source_table", evidence_refs: [evRef], estimate: null };
    cells.push({ id, row: 0, column: c, rowspan: 1, colspan: 1, role: "column_header", headers: [], unit: "", data });
  }
  for (let r = 1; r < sliced.length; r++) {
    for (let c = 0; c < colCount; c++) {
      const id = `cell-${cid++}`;
      const txt = cleanInline(sliced[r][c] ?? "");
      const isRed = /^\[?redacted\]?$/i.test(txt);
      const data = isRed
        ? { raw: "", value: null, state: "redacted", basis: "redacted", evidence_refs: [evRef], estimate: null }
        : txt === ""
          ? { raw: "", value: null, state: "blank", basis: "transcription", evidence_refs: [evRef], estimate: null }
          : { raw: txt, value: txt, state: "present", basis: "source_table", evidence_refs: [evRef], estimate: null };
      cells.push({ id, row: r, column: c, rowspan: 1, colspan: 1, role: "data", headers: [headerIds[c]], unit: "", data });
    }
  }
  const notes = gridRows.length > maxRows
    ? [{ text: `Showing first ${maxRows} of ${gridRows.length} rows. Open the full table or download the CSV from the Datasets directory.`, basis: "inference" }]
    : [];
  return {
    title: cleanInline(title || "Table").slice(0, 180) || "Table",
    row_count: sliced.length,
    column_count: colCount,
    cells,
    notes,
  };
}

const cssDescriptor = {
  object_key: `objects/sha256/${cssSha}`,
  sha256: cssSha,
  byte_size: cssSize,
  logical_sha256: cssSha,
  logical_byte_size: cssSize,
  content_type: "text/css; charset=utf-8",
  content_encoding: "identity",
};

// ---------------------------------------------------------------------------
// Optional inputs (all loaded read-only / gracefully absent)
// ---------------------------------------------------------------------------

// Load verified visual plates keyed by asset_id:page_number
const plateByPage = new Map();
if (visualPlatesPath && fs.existsSync(visualPlatesPath)) {
  for (const line of fs.readFileSync(visualPlatesPath, "utf8").split("\n")) {
    if (!line.trim()) continue;
    try {
      const p = JSON.parse(line);
      if (p.asset_id && p.page_number && p.avif_rel && p.sha256 && p.mask_applied === true) {
        plateByPage.set(`${p.asset_id}:${p.page_number}`, p);
      }
    } catch {}
  }
}

// Load clean extracted CSV tables keyed by asset_id:page_number
const cleanCsvByPage = new Map();
const dsDbPath = datasetsDir ? path.join(datasetsDir, "datasets_catalog.sqlite") : "";
if (dsDbPath && fs.existsSync(dsDbPath)) {
  const dsDb = new DatabaseSync(dsDbPath, { open: true, readOnly: true });
  for (const r of dsDb.prepare(
    `SELECT dataset_id, asset_id, page_number, caption, csv_sha256
       FROM datasets WHERE validation_status = 'clean' AND n_rows >= 2 AND n_cols >= 2 AND n_cols <= 20`
  ).all()) {
    const key = `${r.asset_id}:${r.page_number}`;
    if (!cleanCsvByPage.has(key)) cleanCsvByPage.set(key, r);
  }
  dsDb.close();
}

const relMap = relatedMapPath && fs.existsSync(relatedMapPath)
  ? JSON.parse(fs.readFileSync(relatedMapPath, "utf8"))
  : {};
const db = new DatabaseSync(dbPath, { open: true, readOnly: true });
if (!textChecksPath && db.prepare(
  `SELECT 1 AS present FROM foipop_pages
    WHERE text_source = 'embedded_text' AND trim(coalesce(text, ''), char(9, 10, 11, 12, 13, 32)) <> '' LIMIT 1`
).get()) {
  throw new Error("Missing --text-checks: the database has embedded_text pages with text, and their visibility results are required.");
}

// #151 Option B: page scans from page-images-v1/state.sqlite (same query as foipop_compact_projection.py).
const scanMap = new Map();
// SCANS_OFF=1 renders the P5 gate probe: same records without page scans.
if (scansDbPath && !process.env.SCANS_OFF && fs.existsSync(scansDbPath)) {
  const sdb = new DatabaseSync(scansDbPath, { open: true, readOnly: true });
  for (const r of sdb.prepare("SELECT asset_id, page_number, width, height FROM page_images ORDER BY asset_id, page_number").all()) {
    if (!scanMap.has(r.asset_id)) scanMap.set(r.asset_id, []);
    const sc = { page: Number(r.page_number), width: Number(r.width), height: Number(r.height) };
    const v = verdicts.get(`${r.asset_id}\u0000${sc.page}`);
    if (v) {
      sc.prefer_scan_default = Boolean(v.preferScan);
      if (v.note && String(v.note).trim()) sc.quality_note = String(v.note).trim().slice(0, 500);
    }
    scanMap.get(r.asset_id).push(sc);
  }
  sdb.close();
}

const allPkgs = db.prepare(
  `SELECT asset_id, request_number, decision_maker, title, description,
          publication_date, date_closed, source_url, download_url, pdf_sha256, page_count
     FROM foipop_packages ORDER BY asset_id`
).all();

const titleByAsset = new Map();
for (const p of allPkgs) {
  const desc = cleanInline(p.description || "");
  const shortDesc = desc.length > 120 ? desc.slice(0, 117).replace(/\s+\S*$/, "") + "…" : desc;
  titleByAsset.set(p.asset_id, shortDesc || p.title || p.request_number || p.asset_id);
}

const myPkgs = allPkgs.filter((_, idx) => idx % shardCount === shardIdx);

const pagesStmt = db.prepare(
  `SELECT page_number, coalesce(text, '') AS text, coalesce(text_source, '') AS text_source
     FROM foipop_pages WHERE asset_id = ? ORDER BY page_number`
);
// Guard against minimal test databases without the redaction-artifacts table.
const hasRedactionTable = Boolean(
  db.prepare("SELECT 1 AS present FROM sqlite_master WHERE type = 'table' AND name = 'foipop_redaction_artifacts'").get()
);
const redStmt = hasRedactionTable
  ? db.prepare(
      `SELECT page_number, region_id, redaction_kind, visible_marker_text, raw_json
         FROM foipop_redaction_artifacts WHERE asset_id = ? ORDER BY page_number, redaction_artifact_id`
    )
  : null;

const EMAIL_HDR_RE = /^(From|Sent|Date|To|Cc|Bcc|Subject|Importance|Attachments):\s*(.+)$/i;
const BRIEFING_HEAD_RE = /^(?:ADVICE\s+TO\s+MINISTER|BRIEFING\s+NOTE|MEMORANDUM|ISSUE\s*:|BACKGROUND\s*:|CURRENT\s+SITUATION\s*:|CONSIDERATIONS\s*:|KEY\s+MESSAGES\s*:|RECOMMENDATION(?:S)?\s*:|NEXT\s+STEPS\s*:)/i;
const MD_HEAD_RE = /^(#{1,4})\s+(.+)$/;
const MD_TABLE_SEP_RE = /^\s*\|?[\s:]*-{2,}[\s:]*(?:\|[\s:]*-{2,}[\s:]*)+\|?\s*$/;
const UNORDERED_LIST_RE = /^(?:[-*•▪◦●])\s+(.+)$/;
const ORDERED_LIST_RE = /^(\d{1,3})[.)]\s+(.+)$/;
const REDACT_TEXT_RE = /\[Redacted\]|\b(?:12\(1\)|13\(1\)|14\(1\)|15\(1\)|17\(1\)|18\(1\)|19\(1\)|20\(1\)|21\(1\))\b/i;

function splitPipeRow(line) {
  let s = line.trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|")) s = s.slice(0, -1);
  return s.split("|").map((c) => c.trim());
}

function qualityForSource(src, hasRedaction) {
  let ocrQuality = "good_ocr";
  if (src === "embedded_text") ocrQuality = "embedded_exact";
  else if (src === "ocr" || src.startsWith("rapidocr_") || src.startsWith("tesseract_")) ocrQuality = "usable_ocr";
  const warnings = [];
  if (hasRedaction) warnings.push("redaction_present");
  return {
    status: "validated",
    public_warning: warnings,
    ocr_quality: ocrQuality,
    confidence_bucket: src === "embedded_text" ? "high" : "medium",
  };
}

function looksLikeEmailStart(lines, idx) {
  const foundKeys = new Set();
  let blanks = 0;
  let end = idx;
  for (let j = idx; j < Math.min(lines.length, idx + 12); j++) {
    const ln = lines[j].trim();
    if (!ln) {
      blanks++;
      if (blanks > 1 || foundKeys.size >= 2) break;
      continue;
    }
    const m = EMAIL_HDR_RE.exec(ln);
    if (m) {
      foundKeys.add(m[1].toLowerCase());
      end = j + 1;
      blanks = 0;
    } else {
      break;
    }
  }
  const hasCore = foundKeys.has("from") || foundKeys.has("to") || foundKeys.has("subject");
  return foundKeys.size >= 2 && hasCore ? end : -1;
}

let wsRescued = 0;
const blockStats = { table: 0, list: 0, heading: 0, email: 0, image: 0, paragraph: 0, redaction: 0 };

function buildBlocksForPage(assetId, pdfSha, pnum, rawText, redactions, pageQuality, held = false, masked = false) {
  const blocks = [];
  const evRef = `ev:${assetId}:p${pnum}`;
  let seq = 0;
  const addBlock = (kind, content, bbox = null) => {
    seq += 1;
    const source = {
      pdf_sha256: pdfSha,
      page_number: pnum,
      region_id: `p${pnum}:r${seq}`,
      selector: `p${pnum}:${kind}:${seq}`,
      ...(bbox ? { bbox } : {}),
    };
    const id = blockId(assetId, source);
    blocks.push({
      id,
      kind,
      source,
      evidence_refs: [evRef],
      quality: pageQuality,
      content,
    });
    blockStats[kind] = (blockStats[kind] || 0) + 1;
    return id;
  };

  // 1. Embed verified redaction-safe AVIF visual plate if present on this page
  // A held page gets the note and its redaction boxes only: no plate, text or extracted table.
  // A masked page gets its masked text, and no plate or extracted table either.
  if (held) addBlock("unresolved", { reason: WITHHELD_NOTE, visible_text: "" });
  const plate = held || masked ? undefined : plateByPage.get(`${assetId}:${pnum}`);
  if (plate) {
    const cap = cleanInline(plate.caption || `Visual plate (page ${pnum})`) || `Visual plate (page ${pnum})`;
    addBlock("image", {
      src: `/visuals/plates/${plate.avif_rel}`,
      sha256: plate.sha256,
      mime: "image/avif",
      width: Number(plate.width) || 1200,
      height: Number(plate.height) || 1600,
      bbox: [0, 0, 1, 1],
      source_image_sha256: plate.sha256,
      justification: `Redaction-safe ${plate.visual_subtype || "visual"} page plate`,
      alt: cap,
      description: { text: cap, basis: "inference" },
      encoding: "avif",
      mask_applied: true,
    });
  }

  // 2. Parse structured page content (tables, emails, headings, lists, clean paragraphs)
  const norm = (held ? "" : rawText || "").replace(/\r\n?/g, "\n").replace(/<br\s*\/?>/gi, "\n").trim();
  let pageHasTable = false;
  // Wave 3 (#137/#120): whitespace-aligned numeric tables with a header row become table blocks.
  const wsTables = new Map((process.env.WS_OFF ? [] : detectWhitespaceTables(norm)).filter((t) => t.header).map((t) => [t.start, t]));
  const wsTitleLines = new Set([...wsTables.values()].filter((t) => t.titleLine !== null).map((t) => t.titleLine));

  if (norm) {
    const lines = norm.split("\n");
    let i = 0;
    let paraBuf = [];
    const flushPara = () => {
      if (!paraBuf.length) return;
      const joined = cleanSourceText(paraBuf.join("\n"));
      paraBuf = [];
      if (!joined) return;
      if (joined.length <= 160 && !joined.includes("\n") && BRIEFING_HEAD_RE.test(joined)) {
        addBlock("heading", { text: joined, basis: "transcription", level: 1 });
      } else {
        addBlock("paragraph", { text: joined, basis: "transcription" });
      }
    };

    while (i < lines.length) {
      const rawLine = lines[i];
      const trimmed = rawLine.trim();

      // Blank line flushes current paragraph
      if (!trimmed) {
        flushPara();
        i++;
        continue;
      }

      if (wsTitleLines.has(i)) { flushPara(); i++; continue; }
      if (wsTables.has(i)) {
        flushPara();
        const t = wsTables.get(i);
        const tbl = buildTableContent(t.title || "Table", t.rows, evRef);
        if (tbl) { addBlock("table", tbl); pageHasTable = true; wsRescued++; }
        else for (let k = t.start; k < t.end; k++) paraBuf.push(lines[k]);
        i = t.end;
        continue;
      }

      // (a) Markdown Pipe Table: current line has '|' and next line is |---|---| separator
      if (trimmed.includes("|") && i + 1 < lines.length && MD_TABLE_SEP_RE.test(lines[i + 1])) {
        flushPara();
        const headerCells = splitPipeRow(trimmed);
        let j = i + 2;
        const dataRows = [];
        while (j < lines.length) {
          const dl = lines[j].trim();
          if (!dl || !dl.includes("|")) break;
          if (MD_TABLE_SEP_RE.test(dl)) { j++; continue; }
          dataRows.push(splitPipeRow(dl));
          j++;
        }
        if (headerCells.length >= 2 && dataRows.length >= 1) {
          // Check if the previous block was a short caption/title for this table
          let tblTitle = `Table (PDF page ${pnum})`;
          const prev = blocks[blocks.length - 1];
          if (prev && (prev.kind === "paragraph" || prev.kind === "heading") && prev.content.text.length <= 180 && !prev.content.text.includes("\n")) {
            tblTitle = prev.content.text;
          }
          const tbl = buildTableContent(tblTitle, [headerCells, ...dataRows], evRef);
          if (tbl) {
            addBlock("table", tbl);
            pageHasTable = true;
            i = j;
            continue;
          }
        }
      }

      // (b) Email header block anywhere on the page
      const hdrEnd = EMAIL_HDR_RE.test(trimmed) ? looksLikeEmailStart(lines, i) : -1;
      if (hdrEnd > i) {
        flushPara();
        const fields = [];
        for (let h = i; h < hdrEnd; h++) {
          const hm = EMAIL_HDR_RE.exec(lines[h].trim());
          if (!hm) continue;
          const valStr = cleanInline(hm[2]);
          if (!valStr) continue;
          fields.push({
            label: hm[1],
            value: { raw: valStr, value: valStr, state: "present", basis: "transcription", evidence_refs: [evRef], estimate: null },
          });
        }
        // Collect email body until next email header block or next markdown table or page end
        let bEnd = hdrEnd;
        const bodyLines = [];
        while (bEnd < lines.length) {
          const bl = lines[bEnd].trim();
          if (bl && EMAIL_HDR_RE.test(bl) && looksLikeEmailStart(lines, bEnd) > bEnd) break;
          if (bl && bl.includes("|") && bEnd + 1 < lines.length && MD_TABLE_SEP_RE.test(lines[bEnd + 1])) break;
          bodyLines.push(lines[bEnd]);
          bEnd++;
        }
        const bodyClean = cleanSourceText(bodyLines.join("\n")) || "(see original PDF)";
        if (fields.length >= 1) {
          addBlock("email", { fields, body: { text: bodyClean, basis: "transcription" } });
          i = bEnd;
          continue;
        }
      }

      // (c) Markdown heading (# / ## / ### / ####)
      const mh = MD_HEAD_RE.exec(trimmed);
      if (mh) {
        flushPara();
        const hText = cleanInline(mh[2]);
        if (hText) {
          addBlock("heading", { text: hText, basis: "transcription", level: Math.min(3, mh[1].length) });
        }
        i++;
        continue;
      }

      // (d) Bullet or numbered list (require at least 2 items OR explicit bullet marker)
      const ulm = UNORDERED_LIST_RE.exec(trimmed);
      const olm = !ulm ? ORDERED_LIST_RE.exec(trimmed) : null;
      if (ulm || olm) {
        const ordered = Boolean(olm);
        const re = ordered ? ORDERED_LIST_RE : UNORDERED_LIST_RE;
        const items = [];
        let j = i;
        while (j < lines.length && items.length < 80) {
          const lt = lines[j].trim();
          if (!lt) {
            // Allow single blank line between list items if next line continues the same list
            if (j + 1 < lines.length && re.test(lines[j + 1].trim())) { j++; continue; }
            break;
          }
          const lm = re.exec(lt);
          if (lm) {
            const itemTxt = cleanInline(ordered ? lm[2] : lm[1]);
            if (itemTxt) items.push({ text: itemTxt, basis: "transcription" });
            j++;
          } else {
            break;
          }
        }
        if (items.length >= 2 || (!ordered && items.length === 1 && trimmed.startsWith("•"))) {
          flushPara();
          // W5-B fix: preserve a non-1 ordered-list start (<ol start="N">).
          const startNum = ordered ? Number(olm[1]) : undefined;
          const listContent = ordered && Number.isInteger(startNum) && startNum >= 0 && startNum !== 1
            ? { items, ordered, start: startNum }
            : { items, ordered };
          addBlock("list", listContent);
          i = j;
          continue;
        }
      }

      // (e) Regular prose line
      paraBuf.push(rawLine);
      i++;
    }
    flushPara();
  }

  // 3. If this page has a clean extracted CSV table in datasets_catalog.sqlite AND wasn't already rendered as a table block, embed it!
  if (!held && !masked && !pageHasTable) {
    const dsMeta = cleanCsvByPage.get(`${assetId}:${pnum}`);
    if (dsMeta && datasetsDir) {
      const gzPath = path.join(datasetsDir, "csv_gz", `${dsMeta.csv_sha256}.csv.gz`);
      if (fs.existsSync(gzPath)) {
        try {
          const csvText = zlib.gunzipSync(fs.readFileSync(gzPath)).toString("utf8");
          const grid = parseCsvRows(csvText);
          const tbl = buildTableContent(dsMeta.caption || `Table (PDF page ${pnum})`, grid, evRef);
          if (tbl) addBlock("table", tbl);
        } catch {}
      }
    }
  }

  // 4. Emit PR #113 height-honest OpenCV redaction blocks (cap at 12 per page)
  for (const red of redactions.slice(0, 12)) {
    let bbox = null;
    try {
      const rj = JSON.parse(red.raw_json || "{}");
      if (Array.isArray(rj.bbox) && rj.bbox.length === 4) {
        const [x0, y0, x1, y1] = rj.bbox.map(Number);
        if (x1 > x0 && y1 > y0 && x0 >= 0 && y0 >= 0 && x1 <= 1 && y1 <= 1) {
          bbox = [x0, y0, x1, y1];
        }
      }
    } catch {}
    addBlock("redaction", { state: "redacted" }, bbox);
  }

  return blocks;
}

const MAX_SEG_BYTES = 28000;
const results = [];
let okCount = 0;
let errCount = 0;

for (const pkg of myPkgs) {
  const aid = pkg.asset_id;
  // Preserve a valid hex pdf_sha256; fall back to a schema-valid zero digest when null/empty.
  const rawPdfSha = pkg.pdf_sha256 == null ? "" : String(pkg.pdf_sha256).trim();
  const pdfSha = /^[0-9a-f]{64}$/i.test(rawPdfSha) ? rawPdfSha.toLowerCase() : "0".repeat(64);
  const reqNum = (pkg.request_number || "").trim();
  const org = (pkg.decision_maker || "").trim();
  const pubDate = cleanIsoDate(pkg.publication_date, pkg.date_closed);
  const rawDesc = cleanInline(pkg.description || "");
  const title = rawDesc && rawDesc !== reqNum
    ? (rawDesc.length > 260 ? rawDesc.slice(0, 257).replace(/\s+\S*$/, "") + "…" : rawDesc)
    : (cleanInline(pkg.title || "") || reqNum || aid);
  const officialSourceUrl = safeUrl(pkg.source_url);
  const officialPdfUrl = safeUrl(pkg.download_url);

  const pageRows = pagesStmt.all(aid);
  const redRows = redStmt ? redStmt.all(aid) : [];
  const redByPage = new Map();
  for (const r of redRows) {
    const arr = redByPage.get(r.page_number) || [];
    arr.push(r);
    redByPage.set(r.page_number, arr);
  }

  let anyRedaction = redRows.length > 0;
  let anyEmbedded = false;
  let anyGood = false;
  let anyUsable = false;

  const blocks = [];
  const plainTextParts = [];
  const segments = [];
  let segBuf = [];
  let segAnchors = [];
  let segCharLen = 0;
  let segBytes = 0;
  let segFirstBlk = null;
  let segLastBlk = null;

  const pushSegText = (blkId, textStr) => {
    const t = textStr.trim();
    if (!t) return;
    const tb = Buffer.from(t, "utf8");
    let pos = 0;
    while (pos < tb.length) {
      const piece = tb.subarray(pos, pos + MAX_SEG_BYTES).toString("utf8").trim();
      pos += MAX_SEG_BYTES;
      if (!piece) continue;
      const pb = Buffer.byteLength(piece, "utf8");
      if (segBuf.length && segBytes + pb + 2 > MAX_SEG_BYTES) {
        const body = segBuf.join("\n\n");
        segments.push({
          ordinal: segments.length,
          first_block_id: segFirstBlk,
          last_block_id: segLastBlk,
          content_layer: segments.length === 0 ? "mixed" : "source",
          anchor_map_json: JSON.stringify(segAnchors),
          body,
          text_sha256: sha256Buf(Buffer.from(body, "utf8")),
        });
        segBuf = [piece];
        segAnchors = [[0, blkId]];
        segCharLen = piece.length;
        segBytes = pb;
        segFirstBlk = blkId;
        segLastBlk = blkId;
      } else {
        if (!segBuf.length) {
          segFirstBlk = blkId;
          segAnchors = [[0, blkId]];
          segCharLen = piece.length;
        } else {
          const offset = segCharLen + 2;
          if (!segAnchors.length || segAnchors[segAnchors.length - 1][1] !== blkId) {
            segAnchors.push([offset, blkId]);
          }
          segCharLen = offset + piece.length;
        }
        segBuf.push(piece);
        segBytes += pb + 2;
        segLastBlk = blkId;
      }
    }
  };

  const pageQualities = [];
  const heldPages = new Set();
  const maskedPages = new Set();
  for (const pr of pageRows) {
    const v = verdicts.get(`${aid}\u0000${pr.page_number}`);
    verdictStats.pages++;
    if (v) verdictStats.applied++; else verdictStats.missing++;
    const allReds = redByPage.get(pr.page_number) || [];
    // A fabricated box is not a redaction: never draw or count it (#162).
    const pReds = v ? allReds.filter((r) => !v.fab.has(r.region_id)) : allReds;
    verdictStats.fabricatedDropped += allReds.length - pReds.length;
    const held = isTextHeld(aid, pr);
    if (held) { heldPages.add(Number(pr.page_number)); verdictStats.textHeld++; }
    const masked = !held && maskedByPage.has(`${aid}\u0000${pr.page_number}`);
    // From here on the stored text of a masked page is not used.
    if (masked) { pr.text = maskedByPage.get(`${aid}\u0000${pr.page_number}`).masked_text; maskedPages.add(Number(pr.page_number)); verdictStats.textMasked++; }
    const hasRed = pReds.length > 0 || (!held && REDACT_TEXT_RE.test(pr.text));
    if (hasRed) anyRedaction = true;
    const pq = qualityForSource(pr.text_source, hasRed);
    if (v) {
      pq.ocr_quality = capTo(pq.ocr_quality, v.ocrCap, OCR_ORDER);
      pq.confidence_bucket = capTo(pq.confidence_bucket, v.confCap, CONF_ORDER);
      pq.status = capTo(pq.status, v.reviewCap, STATUS_ORDER);
      for (const w of v.warns) if (!pq.public_warning.includes(w)) pq.public_warning.push(w);
      if (v.preferScan) verdictStats.preferScan++;
      if (v.note && !held && !masked) verdictStats.notes++;
    }
    // Nothing has checked a page without a verdict.
    if (!v) pq.confidence_bucket = capTo(pq.confidence_bucket, "medium", CONF_ORDER);
    if (masked) pq.confidence_bucket = capTo(pq.confidence_bucket, "medium", CONF_ORDER);
    // An empty embedded_text page has no text to check and is not rated high.
    if (!pr.text.trim()) pq.confidence_bucket = capTo(pq.confidence_bucket, "medium", CONF_ORDER);
    if (held) {
      pq.ocr_quality = "unusable_ocr";
      pq.confidence_bucket = "low";
      pq.status = "unresolved";
      pq.public_warning.push("reader_text_unavailable");
    }
    pageQualities.push(pq);
    if (pq.ocr_quality === "embedded_exact") anyEmbedded = true;
    else if (pq.ocr_quality === "good_ocr") anyGood = true;
    else anyUsable = true;

    const pageBlocks = buildBlocksForPage(aid, pdfSha, pr.page_number, pr.text, pReds, pq, held, masked);
    for (const b of pageBlocks) blocks.push(b);
    if (!held && pr.text.trim()) {
      plainTextParts.push(`===== PAGE ${pr.page_number} =====\n${pr.text.trim()}`);
      const anchor = pageBlocks[0]?.id || `page-${pr.page_number}`;
      pushSegText(anchor, pr.text);
    }
  }

  const metaHeader = [reqNum, org, rawDesc || title].filter(Boolean).join(" — ");
  if (metaHeader) {
    const firstAnchor = blocks[0]?.id || "record";
    const metaBody = Buffer.from(metaHeader, "utf8").subarray(0, MAX_SEG_BYTES).toString("utf8");
    segments.unshift({
      ordinal: 0,
      first_block_id: firstAnchor,
      last_block_id: firstAnchor,
      content_layer: "metadata",
      anchor_map_json: JSON.stringify([[0, firstAnchor]]),
      body: metaBody,
      text_sha256: sha256Buf(Buffer.from(metaBody, "utf8")),
    });
  }
  if (segBuf.length) {
    const body = segBuf.join("\n\n");
    const firstBlk = segFirstBlk || (blocks[0]?.id || "record");
    segments.push({
      ordinal: segments.length,
      first_block_id: firstBlk,
      last_block_id: segLastBlk || firstBlk,
      content_layer: "source",
      anchor_map_json: JSON.stringify(segAnchors.length ? segAnchors : [[0, firstBlk]]),
      body,
      text_sha256: sha256Buf(Buffer.from(body, "utf8")),
    });
  }
  segments.forEach((s, i) => { s.ordinal = i; });

  // #152 W2-C: the record never claims more than its weakest capped page.
  const pageOcr = new Set(pageQualities.map((q) => q.ocr_quality));
  const recordOcrQuality = pageOcr.size === 1 ? [...pageOcr][0] : (pageOcr.size === 0 ? "good_ocr" : "mixed");
  const minBy = (vals, order, dflt) => vals.reduce((m, x) => (order.indexOf(x) < order.indexOf(m) ? x : m), dflt);
  const recWarn = [];
  if (anyRedaction) recWarn.push("redaction_present");
  for (const q of pageQualities) for (const w of q.public_warning) if (!recWarn.includes(w)) recWarn.push(w);
  const recordQualityObj = {
    status: minBy(pageQualities.map((q) => q.status), STATUS_ORDER, "validated"),
    public_warning: recWarn,
    ocr_quality: recordOcrQuality,
    confidence_bucket: pageQualities.length
      ? minBy(pageQualities.map((q) => q.confidence_bucket), CONF_ORDER, "high")
      : "unknown",
  };

  const draft = {
    schema: "foipop.record-artifact/v1",
    record_id: aid,
    official_source_url: officialSourceUrl,
    official_pdf_url: officialPdfUrl,
    quality: recordQualityObj,
    blocks,
    provenance_ref: null,
    residuals: [],
    build_inputs: { renderer: "record-artifacts-v2-rich", batch: batchTag },
    aliases: {},
  };
  const sourceArtifactVersion = digest(draft);
  const sealed = { ...draft, artifact_version: sourceArtifactVersion };

  const related = ((relMap && relMap[aid]) || []).slice(0, 4).map((it) => ({
    asset_id: it.asset_id,
    request_number: it.request_number || "",
    department: it.department || "",
    title: titleByAsset.get(it.asset_id) || it.request_number || it.asset_id,
    score: it.score,
  }));

  const cssHref = `/records/${encodeURIComponent(aid)}/objects/${cssSha}`;
  const pubMeta = {};
  if (title) pubMeta.title = title;
  if (reqNum) pubMeta.request_number = reqNum;
  if (org) pubMeta.organization = org;
  if (pubDate) pubMeta.published_date = pubDate;
  if (rawDesc) pubMeta.request_description = rawDesc;
  // Held pages keep their scan, shown first, without the verdict note. Masked pages lose the note too.
  const scans = (scanMap.get(aid) || []).map((s) => (heldPages.has(s.page)
    ? { page: s.page, width: s.width, height: s.height, prefer_scan_default: true }
    : maskedPages.has(s.page)
      ? { page: s.page, width: s.width, height: s.height, ...(s.prefer_scan_default ? { prefer_scan_default: true } : {}) }
      : s));
  let htmlStr;
  try {
    htmlStr = await renderRecord(sealed, cssHref, pubMeta, [], related, scans);
  } catch (e) {
    errCount++;
    console.error(`[shard ${shardIdx}] renderRecord error on ${aid}:`, e.message);
    continue;
  }

  const htmlDesc = writeObj(Buffer.from(htmlStr, "utf8"), "text/html; charset=utf-8");
  const txtStr = `${title}\nRequest: ${reqNum}\nDepartment: ${org}\nOfficial PDF: ${officialPdfUrl || ""}\n\n${plainTextParts.join("\n\n")}\n`;
  const txtDesc = writeObj(Buffer.from(txtStr, "utf8"), "text/plain; charset=utf-8");
  const jsonStr = `${canonicalJson(sealed)}\n`;
  const jsonDesc = writeObj(Buffer.from(jsonStr, "utf8"), "application/json; charset=utf-8");

  const searchVersion = sha256Buf(Buffer.from(canonicalJson(segments.map((s) => [s.ordinal, s.first_block_id, s.last_block_id, s.content_layer, s.text_sha256])), "utf8"));
  const metadata = { title, request_number: reqNum, organization: org, published_date: pubDate };

  const facets = [];
  if (org) facets.push(["organization", org]);
  facets.push(["redaction_presence", anyRedaction ? "present" : "unknown"]);
  if (anyRedaction) facets.push(["public_warning", "redaction_present"]);
  facets.push(["ocr_quality", recordOcrQuality]);
  facets.push(["confidence_bucket", recordQualityObj.confidence_bucket]);
  facets.push(["source_availability", (officialPdfUrl || officialSourceUrl) ? "available" : "missing"]);
  // Wave 3 (#120): same rule as scripts/foipop_compact_projection.py facet_rows.
  const secs = new Set();
  const walk = (v) => { if (typeof v === "string") { for (const c of citedSections(v)) secs.add(c); } else if (Array.isArray(v)) v.forEach(walk); else if (v && typeof v === "object") Object.values(v).forEach(walk); };
  const kinds = new Set();
  for (const b of blocks) { walk(b.content); kinds.add(b.kind); }
  for (const c of secs) facets.push(["exemption", c]);
  if (kinds.has("table")) facets.push(["has_tables", "1"]);
  if (kinds.has("chart") || kinds.has("diagram") || kinds.has("image")) facets.push(["has_visuals", "1"]);
  facets.sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]));

  const contentObj = {
    schema: "foipop.compact-content/v1",
    record_id: aid,
    search_version: searchVersion,
    official_source_url: officialSourceUrl,
    official_pdf_url: officialPdfUrl,
    quality: recordQualityObj,
    metadata,
    facets,
  };
  const contentVersion = sha256Buf(Buffer.from(`${canonicalJson(contentObj)}\n`, "utf8"));
  // P5 gate input: Wave 3 facets are already live, so the base comparison is the full version
  // (rendered under SCANS_OFF for the probe).
  const baseContentVersion = contentVersion;

  const manifestBase = {
    record_id: aid,
    source_artifact_version: sourceArtifactVersion,
    content_version: contentVersion,
    search_version: searchVersion,
    official_source_url: officialSourceUrl,
    official_pdf_url: officialPdfUrl,
    quality: recordQualityObj,
    metadata,
    facets,
    formats: {
      html: [htmlDesc],
      text: [txtDesc],
      json: [jsonDesc],
    },
    assets: [cssDescriptor],
  };
  const recordHash = sha256Buf(Buffer.from(`${canonicalJson(manifestBase)}\n`, "utf8"));
  const manifestObj = {
    schema: "foipop.compact-record/v3",
    artifact_version: recordHash,
    record_hash: recordHash,
    ...manifestBase,
  };
  const manifestRaw = `${canonicalJson(manifestObj)}\n`;
  const manifestDesc = writeObj(Buffer.from(manifestRaw, "utf8"), "application/json; charset=utf-8");

  results.push({
    record_id: aid,
    content_version: contentVersion,
    base_content_version: baseContentVersion,
    manifest_sha256: manifestDesc.sha256,
    search_version: searchVersion,
    metadata,
    official_source_url: officialSourceUrl,
    official_pdf_url: officialPdfUrl,
    quality_json: canonicalJson(recordQualityObj),
    facets,
    segments,
    html_bytes: htmlDesc.byte_size,
  });
  okCount++;
  if (okCount % 150 === 0) {
    console.log(`[shard ${shardIdx}] rendered ${okCount}/${myPkgs.length} records...`);
  }
}

fs.writeFileSync(path.join(outDir, `shard_${shardIdx}.json`), JSON.stringify(results));
fs.writeFileSync(path.join(outDir, `verdict_stats_${shardIdx}.json`), JSON.stringify(verdictStats));
console.log(`[shard ${shardIdx}] DONE: ok=${okCount}, err=${errCount}, ws_tables=${wsRescued}, blocks=${JSON.stringify(blockStats)}`);
if (errCount > 0) {
  console.error(`[shard ${shardIdx}] FAIL: ${errCount} records failed to render; refusing to drop records.`);
  process.exit(1);
}
