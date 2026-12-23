import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { Ajv2020 } from 'ajv/dist/2020.js';
import type { RecordArtifact, Source, Value, Table, Chart, Diagram, Quality, Block, TableDataset, DatasetCell, DatasetCoverage } from './types.js';
import { validateQuantity, parseDecimal, TOTAL_WORD, SUBTOTAL_WORD } from './quantity.js';

const schema = JSON.parse(readFileSync(new URL('../record-artifact.schema.json', import.meta.url), 'utf8'));
const ajv = new Ajv2020({strict: true, strictRequired: false, allowUnionTypes: true, allErrors: false});
const shape = ajv.compile<RecordArtifact>(schema);
const provenanceSchema = JSON.parse(readFileSync(new URL('../public-provenance.schema.json', import.meta.url), 'utf8'));
interface Evidence {
  id: string; asset_id: string; source: Source; source_image_sha256: string|null;
  quality: Quality; visibility: 'visible'|'redaction'|'unresolved';
}
interface PublicProvenance { record_id: string; evidence: Evidence[] }
interface MaskReceipt {
  method: 'raster-mask/v1'; source_image_sha256: string; output_sha256: string;
  bbox: number[]; mask_revision_sha256: string;
}
interface SealContext {
  record_id: string;
  sources: {asset_id: string; pdf_sha256: string; page_number: number; source_image_sha256: string|null}[];
  evidence: {id: string; sha256: string}[];
  blocks: {id: string; sha256: string; mask_receipt: MaskReceipt|null}[];
  record_sha256: string;
  publication_metadata?: Record<string, string>;
}
const provenanceShape = ajv.compile<PublicProvenance>(provenanceSchema);
const datasetSchema = JSON.parse(readFileSync(new URL('../table-dataset.schema.json', import.meta.url), 'utf8'));
const datasetShape = ajv.compile<TableDataset>(datasetSchema);
const contextShape = ajv.compile<SealContext>({$ref: provenanceSchema.$id + '#/$defs/seal_context'});
const chartShape = ajv.compile<Chart>({$ref: schema.$id + '#/$defs/chart'});
const tableShape = ajv.compile<Table>({$ref: schema.$id + '#/$defs/table'});
const diagramShape = ajv.compile<Diagram>({$ref: schema.$id + '#/$defs/diagram'});
function fail(reason: string): never { throw new Error(reason); }
function normalize(v: unknown): unknown {
  if (typeof v === 'number') {
    if (!Number.isFinite(v) || (Number.isInteger(v) && !Number.isSafeInteger(v))) fail('non-finite or unsafe number');
    const b = Buffer.alloc(8); b.writeDoubleBE(v || 0); return {$number: b.toString('hex')};
  }
  if (typeof v === 'string') {
    // Refuse lone UTF-16 surrogates instead of hashing U+FFFD silently.
    if (/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(v)) fail('invalid Unicode');
    return v;
  }
  if (Array.isArray(v)) return v.map(normalize);
  if (v && typeof v === 'object') return Object.fromEntries(Object.keys(v).sort().map(k => [k, normalize((v as Record<string, unknown>)[k])]));
  if (v === null || typeof v === 'boolean') return v;
  return fail('expected JSON data');
}
function canonical(v: unknown): string {
  if (Array.isArray(v)) return '[' + v.map(canonical).join(',') + ']';
  if (v && typeof v === 'object') return '{' + Object.keys(v).sort().map(k => JSON.stringify(k) + ':' + canonical((v as Record<string, unknown>)[k])).join(',') + '}';
  return JSON.stringify(v);
}
// A whitespace-table split piece (#137) binds to its parent's evidence selector.
const WS_SPLIT_SELECTOR_RE = /:ws[1-9][0-9]*$/;
function wsBaseSource<T extends {selector: string}>(source: T): T {
  return WS_SPLIT_SELECTOR_RE.test(source.selector) ? {...source, selector: source.selector.replace(WS_SPLIT_SELECTOR_RE, '')} : source;
}
export function digest(v: unknown): string { return createHash('sha256').update(canonical(normalize(v))).digest('hex'); }
export function blockId(record: string, s: Source): string {
  return 'b-' + digest([record, {pdf_sha256: s.pdf_sha256, page_number: s.page_number, region_id: s.region_id, selector: s.selector}]).slice(0, 32);
}
export function safeURL(value: string, local = false): string {
  if (/[\s\x00-\x1f\x7f\\]/u.test(value)) fail('unsafe URL');
  if (local) {
    if (!/^\/[A-Za-z0-9][A-Za-z0-9/_.~,-]*$/.test(value) || value.split('/').includes('..')) fail('asset must be same-origin without traversal');
  } else {
    if (!/^https?:\/\//.test(value)) fail('official URL must be HTTP(S)');
    const u = new URL(value);
    if (!u.hostname || u.username || u.password || [...u.searchParams.keys()].some(k => ['token', 'access_token', 'api_key', 'signature', 'authorization'].includes(k.toLowerCase()))) fail('credential-bearing URL');
  }
  return value;
}
function unique(ids: string[], label: string): void { if (new Set(ids).size !== ids.length) fail('duplicate ' + label); }
function box(b: number[]): void { if (b[0]! >= b[2]! || b[1]! >= b[3]!) fail('bbox must have positive area'); }
function value(v: Value): void {
  validateQuantity(v);
  if (v.state !== 'present') {
    if (v.value !== null || v.estimate !== null) fail('non-value state carries a value');
    if (v.state === 'redacted') { if (v.raw !== '' || v.basis !== 'redacted') fail('redacted content must be empty'); }
    else if (!['unresolved', 'transcription'].includes(v.basis) && !(v.state === 'unresolved' && ['printed', 'source_table', 'unknown'].includes(v.basis))) fail('missing value basis');
    return;
  }
  if (v.value === null || ['unresolved', 'redacted'].includes(v.basis)) fail('present value has no basis');
  if (v.basis === 'estimated') {
    if (typeof v.value !== 'number' || !v.estimate || v.value < v.estimate.lower || v.value > v.estimate.upper) fail('estimate requires valid bounds and calibration');
  } else if (v.estimate !== null || !v.raw) fail('source value requires raw transcription and no estimate');
}
function walk(v: unknown): void {
  if (Array.isArray(v)) { v.forEach(walk); return; }
  if (v && typeof v === 'object') {
    if (['raw', 'value', 'state', 'basis', 'estimate', 'evidence_refs'].every(k => k in v)) value(v as Value);
    Object.values(v).forEach(walk);
  }
}
function table(c: Table): void {
  unique(c.cells.map(v => v.id), 'cell ID');
  if (c.row_count * c.column_count > 1_000_000) fail('table grid exceeds validation bound');
  const headers = new Set(c.cells.filter(v => v.role !== 'data').map(v => v.id));
  const occupied = new Set<number>();
  for (const v of c.cells) {
    if (v.row + v.rowspan > c.row_count || v.column + v.colspan > c.column_count) fail('table span exceeds grid');
    if (v.headers.some(h => !headers.has(h) || h === v.id)) fail('invalid header association');
    for (let r = v.row; r < v.row + v.rowspan; r++) for (let col = v.column; col < v.column + v.colspan; col++) {
      const pos = r * c.column_count + col;
      if (occupied.has(pos)) fail('overlapping table spans'); occupied.add(pos);
    }
  }
  if (occupied.size !== c.row_count * c.column_count) fail('incomplete table topology');
}
function time(v: unknown): number {
  if (typeof v !== 'string' || !/^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d{3})?Z)?$/.test(v)) fail('explicit ISO date or UTC time required');
  const n = Date.parse(v);
  if (!Number.isFinite(n) || new Date(n).toISOString().slice(0, 10) !== v.slice(0, 10)) fail('invalid time value');
  return n;
}
function chart(c: Chart): void {
  unique(c.series.map(s => s.id), 'series ID');
  for (const a of [c.x_axis, c.y_axis]) if (a.domain) {
    if (['linear', 'log'].includes(a.scale)) {
      if (a.domain.length !== 2 || a.domain.some(v => typeof v !== 'number') || a.domain[0]! >= a.domain[1]!) fail('numeric axis domain');
      if (a.scale === 'log' && Number(a.domain[0]) <= 0) fail('log domain');
    }
    if (a.scale === 'time' && (a.domain.length !== 2 || time(a.domain[0]) >= time(a.domain[1]))) fail('invalid time domain');
    if (a.scale === 'category' && new Set(a.domain).size !== a.domain.length) fail('duplicate axis category');
  }
  for (const s of c.series) {
    unique(s.points.map(p => p.id), 'point ID');
    for (const p of s.points) for (const dim of ['x', 'y'] as const) {
      const a = c[`${dim}_axis`], v = p[dim];
      if (v.state !== 'present') continue;
      if (['linear', 'log'].includes(a.scale) && typeof v.value !== 'number') fail('numeric axis has nonnumeric value');
      if (a.scale === 'log' && Number(v.value) <= 0) fail('log value');
      if (a.scale === 'time') {
        const n = time(v.value);
        if (a.domain && (n < time(a.domain[0]) || n > time(a.domain[1]))) fail('point outside time domain');
      }
      if (a.scale === 'category' && (typeof v.value === 'boolean' || (a.domain && !a.domain.includes(v.value as string|number)))) fail('point outside category domain');
      if (a.domain && ['linear', 'log'].includes(a.scale) && (Number(v.value) < Number(a.domain[0]) || Number(v.value) > Number(a.domain[1]))) fail('point outside declared domain');
    }
  }
}
export function validateChart(input: unknown): asserts input is Chart {
  normalize(input); if (!chartShape(input)) fail('chart schema: ' + JSON.stringify(chartShape.errors));
  walk(input); chart(input);
}
export function validateTable(input: unknown): asserts input is Table {
  normalize(input); if (!tableShape(input)) fail('table schema: ' + JSON.stringify(tableShape.errors));
  walk(input); table(input);
}
export function validateDiagram(input: unknown): asserts input is Diagram {
  normalize(input); if (!diagramShape(input)) fail('diagram schema: ' + JSON.stringify(diagramShape.errors));
  walk(input);
  const nodes = input.nodes.map(n => n.id); unique(nodes, 'node ID'); unique(input.edges.map(e => e.id), 'edge ID');
  for (const edge of input.edges) {
    if (!nodes.includes(edge.source) || !nodes.includes(edge.target)) fail('diagram endpoint missing');
    if (edge.state === 'verified' && !edge.evidence_refs.length) fail('verified edge needs connector evidence');
  }
}
export function validateArtifact(input: unknown): asserts input is RecordArtifact {
  normalize(input);
  if (!shape(input)) fail('record artifact schema: ' + JSON.stringify(shape.errors));
  for (const url of [input.official_source_url, input.official_pdf_url]) if (url !== null) safeURL(url);
  if (input.provenance_ref !== null) safeURL(input.provenance_ref, true);
  const ids = input.blocks.map(b => b.id); unique(ids, 'block ID');
  for (const [old, current] of Object.entries(input.aliases)) if (ids.includes(old) || !ids.includes(current)) fail('alias target invalid');
  for (const r of input.residuals) if (r.block_id !== null && !ids.includes(r.block_id)) fail('residual block missing');
  for (const b of input.blocks) {
    if (b.id !== blockId(input.record_id, b.source)) fail('block source identity mismatch');
    if (b.source.bbox) box(b.source.bbox);
    walk(b.content);
    if (b.kind === 'table') table(b.content);
    if (b.kind === 'chart') chart(b.content);
    if (b.kind === 'image') { safeURL(b.content.src, true); box(b.content.bbox); }
    if (b.kind === 'diagram') {
      const nodes = b.content.nodes.map(n => n.id); unique(nodes, 'node ID'); unique(b.content.edges.map(e => e.id), 'edge ID');
      for (const e of b.content.edges) {
        if (!nodes.includes(e.source) || !nodes.includes(e.target)) fail('diagram endpoint missing');
        if (e.state === 'verified' && !e.evidence_refs.length) fail('verified edge needs connector evidence');
      }
    }
  }
  const {artifact_version, ...content} = input;
  if (artifact_version !== digest(content)) fail('artifact_version digest mismatch');
}

function publicTopology(b: Block): void {
  const ordinals = (items: {id: string}[], prefix: string) => {
    if (items.some((item, i) => item.id !== `${prefix}-${i}`)) fail('public topology handles must be host-owned ordinals');
  };
  if (b.kind === 'table') ordinals(b.content.cells, 'cell');
  if (b.kind === 'chart') {
    ordinals(b.content.series, 'series');
    for (const s of b.content.series) ordinals(s.points, 'point');
  }
  if (b.kind === 'diagram') { ordinals(b.content.nodes, 'node'); ordinals(b.content.edges, 'edge'); }
}

const safeNotices = new Set([
  'Chart drawing is pending. Available values are retained.',
  'Some chart values are unresolved.', 'Diagram drawing or source crop is pending.',
  'Some diagram connections are unresolved.', 'Some table cells are unresolved.',
  'Redaction locations need source verification.',
  'The table headers and merged cells still need source verification.',
  'The table row labels still need source verification.', 'Table topology is incomplete.',
  'The chart type, scale ranges and value sources still need verification.',
  'Diagram crop is pending.', 'A source-bound image crop is pending.',
  'Typed table structure needs source verification.', 'Typed chart structure needs source verification.',
  'Source content is unavailable pending visibility verification.',
]);
const factualFields = new Set(['text', 'raw', 'value', 'title', 'label', 'description',
  'alt', 'visible_text', 'unit', 'justification', 'precision', 'domain', 'reason']);
function references(v: unknown): Set<string> {
  const refs = new Set<string>();
  if (Array.isArray(v)) for (const child of v) for (const ref of references(child)) refs.add(ref);
  else if (v && typeof v === 'object') for (const [key, child] of Object.entries(v)) {
    if (['evidence_refs', 'calibration_refs'].includes(key)) for (const ref of child as string[]) refs.add(ref);
    for (const ref of references(child)) refs.add(ref);
  }
  return refs;
}
function visibleLeaves(v: unknown, inherited: string[], evidence: Map<string, Evidence>, field = ''): void {
  if (Array.isArray(v)) { for (const child of v) visibleLeaves(child, inherited, evidence, field); }
  else if (v && typeof v === 'object') {
    const obj = v as Record<string, unknown>, refs = (obj.evidence_refs as string[]|undefined) ?? inherited;
    for (const [key, child] of Object.entries(obj)) if (!['evidence_refs', 'calibration_refs'].includes(key)) visibleLeaves(child, refs, evidence, key);
    if (obj.calibration_refs && (obj.calibration_refs as string[]).some(r => evidence.get(r)!.visibility !== 'visible')) fail('calibration is not bound to visible evidence');
  } else if (factualFields.has(field) && v !== null && v !== '') {
    if (field === 'reason' && safeNotices.has(v as string)) return;
    if (!inherited.length || inherited.some(r => evidence.get(r)!.visibility !== 'visible')) fail('factual leaf is not bound to visible evidence');
  }
}
function qualityClosure(output: Quality, inputs: Quality[]): void {
  const ranks: Record<'confidence_bucket'|'ocr_quality', Record<string, number>> = {
    confidence_bucket: {unknown: 0, low: 1, medium: 2, high: 3},
    ocr_quality: {unknown: 0, unverified: 0, weak_ocr: 1, mixed: 2, mixed_ocr: 2, good_ocr: 3},
  };
  for (const source of inputs) {
    if (source.public_warning.some(w => !output.public_warning.includes(w))) fail('selected evidence warning omitted');
    const statuses = {unresolved: 0, candidate: 1, validated: 2};
    if (statuses[output.status] > statuses[source.status]) fail('candidate evidence cannot be silently upgraded');
    for (const key of ['confidence_bucket', 'ocr_quality'] as const) {
      const old = source[key], next = output[key], rank = ranks[key];
      if (old === next || ['unknown', 'unverified'].includes(next)) continue;
      if (!(old in rank) || !(next in rank) || rank[next]! > rank[old]!) fail('selected evidence quality cannot be silently upgraded');
    }
  }
}
export function hasRedactions(v: unknown): boolean {
  if (Array.isArray(v)) return v.some(hasRedactions);
  if (v && typeof v === 'object') {
    const obj = v as Record<string, unknown>;
    return obj.state === 'redacted' || obj.visibility === 'redaction' || Object.values(obj).some(hasRedactions);
  }
  return false;
}
export function selectedBlockDigest(b: Block): string { return digest(b); }
export function selectedRecordDigest(a: RecordArtifact, publicationMetadata?: Record<string, string>): string {
  if (publicationMetadata !== undefined) return digest({artifact: a, publication_metadata: publicationMetadata});
  return digest({record_id: a.record_id, official_source_url: a.official_source_url,
    official_pdf_url: a.official_pdf_url, quality: a.quality, residuals: a.residuals});
}
function validateSealContext(input: unknown, provenance: PublicProvenance, artifact: RecordArtifact): void {
  if (input === undefined || input === null) fail('nonempty artifact requires trusted seal context');
  normalize(input);
  if (!contextShape(input)) fail('seal context schema: ' + JSON.stringify(contextShape.errors));
  if (input.record_id !== artifact.record_id) fail('seal context record mismatch');
  const key = (s: {asset_id: string; pdf_sha256: string; page_number: number}) => canonical([s.asset_id, s.pdf_sha256, s.page_number]);
  unique(input.sources.map(key), 'owned source');
  if (input.sources.some(s => s.asset_id !== artifact.record_id)) fail('cross-record source ownership');
  const owned = new Map(input.sources.map(s => [key(s), s]));
  unique(input.evidence.map(e => e.id), 'trusted evidence ID');
  const selected = new Map(input.evidence.map(e => [e.id, e.sha256]));
  if (selected.size !== provenance.evidence.length || provenance.evidence.some(e => !selected.has(e.id))) fail('trusted evidence membership mismatch');
  for (const e of provenance.evidence) {
    const source = owned.get(key({asset_id: e.asset_id, ...e.source}));
    if (!source) fail('evidence is not an owned record source');
    if (source.source_image_sha256 !== e.source_image_sha256) fail('evidence source image mismatch');
    if (selected.get(e.id) !== digest(e)) fail('trusted evidence digest mismatch');
  }
  unique(input.blocks.map(b => b.id), 'selected block ID');
  const bindings = new Map(input.blocks.map(b => [b.id, b]));
  if (bindings.size !== artifact.blocks.length || artifact.blocks.some(b => !bindings.has(b.id))) fail('selected block membership mismatch');
  if (input.record_sha256 !== selectedRecordDigest(artifact, input.publication_metadata)) fail('selected record notices digest mismatch');
  for (const b of artifact.blocks) {
    const binding = bindings.get(b.id)!;
    if (binding.sha256 !== selectedBlockDigest(b)) fail('selected block content digest mismatch');
    const receipt = binding.mask_receipt;
    if (b.kind !== 'image') {
      if (receipt !== null) fail('mask receipt on non-image block');
      continue;
    }
    const image = b.content, source = owned.get(key({asset_id: artifact.record_id, ...b.source}))!;
    if (!receipt || receipt.source_image_sha256 !== source.source_image_sha256 ||
        receipt.source_image_sha256 !== image.source_image_sha256 || receipt.output_sha256 !== image.sha256 ||
        canonical(receipt.bbox) !== canonical(image.bbox)) fail('image requires a bound trusted mask receipt');
  }
}
/** Public sidecar shape-only without artifact; publication sealing with an
 * independently supplied PRIVATE selector context. Never certifies pixels. */
export function validatePublicProvenance(input: unknown, artifact?: unknown, sealContext?: unknown): void {
  normalize(input);
  if (!provenanceShape(input)) fail('public provenance schema: ' + JSON.stringify(provenanceShape.errors));
  unique(input.evidence.map(e => e.id), 'evidence ID');
  for (const e of input.evidence) {
    if (e.asset_id !== input.record_id) fail('cross-record evidence ownership');
    if (e.source.bbox) box(e.source.bbox);
  }
  if (artifact === undefined || artifact === null) return;
  validateArtifact(artifact);
  if (input.record_id !== artifact.record_id) fail('provenance record mismatch');
  const byId = new Map(input.evidence.map(e => [e.id, e])), usedRefs = references(artifact);
  if ([...usedRefs].some(r => !byId.has(r))) fail('unbound public evidence reference');
  for (const b of artifact.blocks) {
    const bases = [digest(b.source), digest(wsBaseSource(b.source))];
    if (!b.evidence_refs.some(r => bases.includes(digest(byId.get(r)!.source)))) fail('block source selector missing from evidence sidecar');
    visibleLeaves(b.content, b.evidence_refs, byId);
    publicTopology(b);
    qualityClosure(b.quality, [...references(b)].map(r => byId.get(r)!.quality));
  }
  for (const residual of artifact.residuals) visibleLeaves(residual, residual.evidence_refs, byId);
  qualityClosure(artifact.quality, [...artifact.blocks.map(b => b.quality), ...[...usedRefs].map(r => byId.get(r)!.quality)]);
  if (artifact.blocks.length || input.evidence.length || artifact.residuals.length || sealContext != null) validateSealContext(sealContext, input, artifact);
}

/* ---- Frozen WP0 table dataset contract (foipop.table-dataset/v1) ---- */

/** Stable ID for an owned source-table anchor; never a title, value hash or bbox. */
export function datasetId(recordId: string, pdfSha256: string, pageNumber: number, anchor: string): string {
  return 'ds-' + digest(['foipop.table-dataset', recordId, pdfSha256, pageNumber, anchor]).slice(0, 32);
}
export function datasetCoverage(cells: DatasetCell[]): DatasetCoverage {
  const n = (v: string) => cells.filter(c => c.verification === v).length;
  return {total: cells.length, verified: n('verified'), unverified: n('unverified'), residual: n('residual')};
}
/** Fill coverage and the self-certifying revision digest. Does not verify anything. */
export function sealTableDataset(input: Omit<TableDataset, 'revision'|'coverage'> & Partial<Pick<TableDataset, 'revision'|'coverage'>>): TableDataset {
  const {revision: _r, ...rest} = input;
  const content = {...rest, coverage: datasetCoverage(input.cells)};
  return {...content, revision: digest(content)} as TableDataset;
}
const INDEPENDENT = new Set(['pdf_text_layer', 'raster_ocr', 'blind_vision', 'adjudication']);
function inside(inner: number[], outer: number[]): boolean {
  return inner[0]! >= outer[0]! && inner[1]! >= outer[1]! && inner[2]! <= outer[2]! && inner[3]! <= outer[3]!;
}
function datasetCell(c: DatasetCell): void {
  if (c.value !== null && (c.state !== 'present' || parseDecimal(c.raw, c.format) !== c.value)) fail('dataset value must equal the exact-decimal parse of raw');
  if ((c.state === 'redacted') !== (c.basis === 'redacted')) fail('redacted state and basis must agree');
  if (c.state === 'present' && (!c.raw || !['printed', 'transcription', 'unknown'].includes(c.basis))) fail('present cell needs raw text and a source basis');
  if (['blank', 'redacted'].includes(c.state) && c.raw !== '') fail('blank or redacted cell must have empty raw');
  if (c.verification === 'verified') {
    if (c.reason !== null) fail('verified cell carries a reason');
    if (!['present', 'blank'].includes(c.state) || !['printed', 'transcription'].includes(c.basis)) fail('verified cell must be present or blank with printed/transcription basis');
    if (c.source_bbox === null) fail('verified cell needs source geometry');
    const independent = c.witnesses.filter(w => INDEPENDENT.has(w.ancestry));
    const agreeing = independent.filter(w => w.read === c.raw);
    const ancestries = new Set(agreeing.map(w => w.ancestry));
    if (ancestries.size < 2) fail('verified cell needs two agreeing witnesses of different ancestry');
    if (agreeing.length !== independent.length && !ancestries.has('adjudication')) fail('verified cell has a disagreeing witness without adjudication');
    if (c.basis === 'printed' && !ancestries.has('pdf_text_layer')) fail('printed basis needs a PDF text-layer witness');
  } else {
    if (c.reason === null) fail('unverified or residual cell needs a reason code');
    if (c.verification === 'unverified' && c.state !== 'present') fail('unverified cell must be a present reading');
    if (c.verification === 'unverified' && c.witnesses.some(w => w.read !== c.raw)) fail('unverified cell must not carry alternate readings');
    if (c.verification === 'residual' && c.witnesses.length) fail('residual cell must not carry witness readings');
    if (c.verification === 'residual' && (c.raw !== '' || c.state === 'present' || c.state === 'blank' || !['unresolved', 'redacted'].includes(c.basis))) fail('residual cell must be an empty, unresolved or redacted slot');
  }
  if (c.state === 'redacted' && c.verification !== 'residual') fail('redacted cell must be residual');
}
/** A printed caption is only ever a verified reading (same rules as Python `_caption`). */
function caption(d: TableDataset, parts: Map<string, unknown>): void {
  const c = d.caption;
  if (c === undefined) return;
  if (!parts.has(c.part)) fail('caption part missing');
  box(c.source_bbox);
  const part = parts.get(c.part) as { bbox: number[] };
  if (c.source_bbox[3]! > part.bbox[1]!) fail("caption must sit above its part's box");
  if (c.text !== c.text.trim() || /\s{2,}/.test(c.text)) fail('caption text must be whitespace-normalised');
  const independent = c.witnesses.filter(w => INDEPENDENT.has(w.ancestry));
  const agreeing = new Set(independent.filter(w => w.read === c.text).map(w => w.ancestry));
  if (agreeing.size < 2 || independent.some(w => w.read !== c.text)) fail('caption needs two agreeing witnesses of different ancestry');
  if (!agreeing.has('pdf_text_layer')) fail('caption needs a PDF text-layer witness');
}
/** Printed total/subtotal rows (same rules as Python `_row_kinds`). */
function rowKinds(d: TableDataset): void {
  if (d.row_kinds === undefined) return;
  const byId = new Map(d.cells.map(c => [c.id, c]));
  let previous = -1;
  for (const k of d.row_kinds) {
    if (k.row <= previous || k.row >= d.row_count) fail('row kinds must name rows in order, inside the table');
    previous = k.row;
    if (d.cells.some(c => c.role === 'column_header' && c.row <= k.row && k.row < c.row + c.rowspan)) fail('a total row cannot be a header row');
    if (canonical(k.evidence) !== canonical([...k.evidence].sort())) fail('row kind evidence must be sorted');
    const ordinal = (id: string) => Number(id.split('-')[1]);
    if (canonical(k.cells) !== canonical([...k.cells].sort((a, b) => ordinal(a) - ordinal(b)))) fail('row kind cells must be in ordinal order');
    const cells = k.cells.map(id => {
      const c = byId.get(id);
      if (!c || c.row !== k.row || c.rowspan !== 1) fail('row kind evidence cell is not in its row');
      if (c.verification !== 'verified') fail('row kind evidence cell must be verified');
      return c;
    });
    const labelled = k.evidence.includes('printed_label');
    if (labelled && !cells.some(c => TOTAL_WORD.test(c.raw))) fail('printed_label evidence needs a printed total label');
    const subtotal = labelled && cells.some(c => SUBTOTAL_WORD.test(c.raw));
    if ((k.kind === 'subtotal') !== subtotal) fail('a subtotal row needs a printed subtotal label, and only it');
  }
}
export function validateTableDataset(input: unknown): asserts input is TableDataset {
  normalize(input);
  if (!datasetShape(input)) fail('table dataset schema: ' + JSON.stringify(datasetShape.errors));
  for (const url of [input.official_source_url, input.official_pdf_url]) if (url !== null) safeURL(url);
  const parts = new Map(input.parts.map(p => [p.id, p]));
  const roles = new Map<string | null, Set<string>>();
  for (const cell of input.cells) roles.set(cell.part, (roles.get(cell.part) ?? new Set()).add(cell.role));
  const has = (part: string, role: string) => roles.get(part)?.has(role) ?? false;
  // Part shape (same rule as WP4 dataset_part_shape): data rows exist; only part-0 may be
  // header-only (a continuation's inherited header) and only it may name a later page;
  // every other part holds data and follows on the same or the next page.
  if (!input.parts.some(p => has(p.id, 'data'))) fail('dataset has no data rows');
  const leadingHeader = !has(input.parts[0]!.id, 'data');
  if (leadingHeader && !has(input.parts[0]!.id, 'column_header')) fail('dataset part holds neither data nor column headers');
  input.parts.forEach((p, i) => {
    if (p.id !== `part-${i}`) fail('dataset part IDs must be ordinals');
    if (p.pdf_sha256 !== input.parts[0]!.pdf_sha256) fail('dataset parts must come from one PDF');
    if (i && !has(p.id, 'data')) fail('dataset header-only part must lead the dataset');
    const previous = i ? input.parts[i - 1]!.page_number : 0;
    if (i && (p.page_number < previous || p.page_number > previous + 1) &&
        !(i === 1 && leadingHeader && p.page_number > input.parts[0]!.page_number)) fail('dataset parts must be ordered consecutive pages');
    box(p.bbox);
    const t = p.transform;
    box(t.mediabox); box(t.cropbox);
    if (!inside(t.cropbox, t.mediabox)) fail('cropbox must lie inside mediabox');
    if ([t.raster_sha256, t.raster_width, t.raster_height].filter(v => v === null).length % 3) fail('raster identity must be complete or absent');
  });
  input.cells.forEach((c, i) => { if (c.id !== `cell-${i}`) fail('dataset cell IDs must be ordinals'); });
  table(input as unknown as Table);
  for (const c of input.cells) {
    if (c.part !== null && !parts.has(c.part)) fail('cell part missing');
    if (c.source_bbox !== null && c.part === null) fail('cell geometry needs a part');
    if (c.source_bbox !== null) { box(c.source_bbox); if (!inside(c.source_bbox, parts.get(c.part!)!.bbox)) fail('cell geometry outside its part'); }
    datasetCell(c);
  }
  rowKinds(input);
  caption(input, parts);
  if (canonical(input.coverage) !== canonical(datasetCoverage(input.cells))) fail('dataset coverage does not match cells');
  const {revision, ...content} = input;
  if (revision !== digest(content)) fail('dataset revision digest mismatch');
}
