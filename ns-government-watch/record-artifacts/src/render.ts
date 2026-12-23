import { readFileSync } from 'node:fs';
import type { RecordArtifact, Block, Text, Value, Table, Chart, Quality, DatasetCell, TableDataset, DatasetRowKind } from './types.js';
import { validateArtifact, validateTable, validateTableDataset, safeURL } from './validate.js';
import { escape as e } from './svg.js';
import { chartSVG, chartHold, diagramSVG, diagramHold } from './graphics.js';
import { validateQuantity, edgeDirection, edgeSymbol, TOTAL_WORD } from './quantity.js';
import { warningText } from './notices.js';
import { renderTableChart } from './table-chart.js';

export function valueText(v: Value): string {
  validateQuantity(v);
  if (v.state === 'redacted') return '[Redacted]';
  if (v.state !== 'present') return v.raw + ` [${v.state}${v.state === 'unresolved' ? '; not plotted' : ''}]`;
  if (v.basis === 'estimated') return `${v.raw} [Estimated: ${v.value}; range ${v.estimate!.lower}–${v.estimate!.upper}; ${v.estimate!.precision}]`;
  if (typeof v.value === 'number' && v.raw !== String(v.value)) return `${v.raw} [Normalized: ${v.value}]`;
  return v.raw;
}
function text(t: Text): string { return `${t.basis === 'inference' ? '<span class="label">Generated description: </span>' : ''}${e(t.text)}`; }
// Catalog fields are a render-only input, supplied after the exporter's metadata approval.
// They never become part of the selected artifact or its search identity.
export interface PublicationMetadata { title?: string; request_number?: string; organization?: string; published_date?: string; request_description?: string }
const METADATA_FIELDS = ['title', 'request_number', 'organization', 'published_date', 'request_description'];
function metadata(input: PublicationMetadata): PublicationMetadata {
  if (!input || typeof input !== 'object' || Array.isArray(input) ||
      Object.entries(input).some(([k, v]) => !METADATA_FIELDS.includes(k) || typeof v !== 'string')) {
    throw new Error('publication metadata must contain only catalog strings');
  }
  // Some catalog rows carry a document title in request_number (e.g. "IAP Services Contact
  // List", #152). Real request numbers are a single token with digits (2020-00715-PRE), so
  // show anything else as the title, never under the "Request number" label.
  const req = input.request_number?.trim();
  if (req !== undefined && (!req || /\s/.test(req) || !/\d/.test(req))) {
    const {request_number: _drop, ...rest} = input;
    return {...rest, ...(rest.title || !req ? {} : {title: req})};
  }
  return input;
}
function publishedDate(value: string): string {
  // Format only unambiguous ISO dates/UTC timestamps. Keep other catalog spellings literal.
  if (/^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)?$/.test(value)) {
    const date = new Date(value);
    if (Number.isFinite(date.valueOf()) && date.toISOString().slice(0, 10) === value.slice(0, 10)) {
      const label = new Intl.DateTimeFormat('en-CA', {year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC'}).format(date);
      return `<time datetime="${e(value)}" title="${e(value)}">${e(label)}</time>`;
    }
  }
  return e(value);
}
const basisLabels: Record<Value['basis'], string> = {
  transcription: 'Transcribed from the source', printed: 'Printed in the source', source_table: 'From a source table',
  estimated: 'Estimated', unknown: 'Source unknown', unresolved: 'Unresolved reading', redacted: 'Redacted'
};
function defaultBasis(values: Value[]): Value['basis'] | undefined {
  const counts = new Map<Value['basis'], number>();
  for (const v of values) if (v.state === 'present') counts.set(v.basis, (counts.get(v.basis) || 0) + 1);
  return [...counts].sort((a, b) => b[1] - a[1])[0]?.[0];
}
function legend(basis: Value['basis'] | undefined): string {
  return `<span class="value-legend">${basis ? `${basisLabels[basis]}. Exceptions are marked.` : 'Value states are marked below.'}</span>`;
}
/** Field blocks state their basis only when it differs from the document default (transcription). */
function blockLegend(basis: Value['basis'] | undefined): string { return basis === 'transcription' ? '' : legend(basis); }
function displayValue(v: Value, basis?: Value['basis']): string {
  // valueText remains the one-value contract, including every state/estimate/normalization.
  return e(valueText(v)) + (v.state === 'present' && v.basis !== basis && v.basis !== 'estimated' ? ` <small class="basis">[${basisLabels[v.basis]}]</small>` : '');
}
function scroller(content: string, label: string): string { return `<div class="wide-scroll" tabindex="0" role="region" aria-label="${e(label)}">${content}</div>`; }
function notes(notes: Text[]): string { return notes.map(t => `<p class="source-text">${text(t)}</p>`).join(''); }
function renderTableUnmasked(c: Table, id: string): string {
  validateTable(c);
  if (!/^b-[0-9a-f]{32}$/.test(id)) throw new Error('table ID must be a block ID');
  const handles = new Map(c.cells.map((cell, i) => [cell.id, `${id}-cell-${i}`]));
  const rows = new Map<number, typeof c.cells>();
  for (const cell of c.cells) { const row = rows.get(cell.row) || []; row.push(cell); rows.set(cell.row, row); }
  const basis = defaultBasis(c.cells.map(v => v.data));
  // Only a leading, self-contained column-header band can become a thead.
  // Never split a rowspan across row groups or infer a header from its text.
  let headerRows = 0;
  while (headerRows < c.row_count && rows.get(headerRows)?.every(v => v.role === 'column_header')) headerRows++;
  if (c.cells.some(v => v.row < headerRows && v.row + v.rowspan > headerRows)) headerRows = 0;
  const body: string[] = [];
  for (let r = 0; r < c.row_count; r++) {
    const row = [...(rows.get(r) || [])].sort((a, b) => a.column - b.column);
    body.push('<tr>' + row.map(v => {
      const tag = v.role === 'data' ? 'td' : 'th';
      const scope = v.role === 'row_header' ? 'row' : v.role === 'column_header' ? 'col' : '';
      return `<${tag} id="${e(handles.get(v.id)!)}" rowspan="${v.rowspan}" colspan="${v.colspan}" data-value-state="${v.data.state}"${scope ? ` scope="${scope}"` : ''}${v.headers.length ? ` headers="${e(v.headers.map(h => handles.get(h)!).join(' '))}"` : ''}>${displayValue(v.data, basis)}${v.unit ? ` <span class="unit">${e(v.unit)}</span>` : ''}</${tag}>`;
    }).join('') + '</tr>');
  }
  const head = headerRows ? `<thead>${body.slice(0, headerRows).join('')}</thead>` : '';
  // The visible title and legend sit outside the scroller so they wrap instead of clipping;
  // the caption stays inside for assistive technology.
  const title = c.title || 'Table';
  return `<div class="table-figure"><p class="table-title"><span aria-hidden="true">${e(title)}</span>${legend(basis)}</p>` +
    renderTableChart(c, id) +
    `<p class="swipe-cue ui" aria-hidden="true">Swipe table →</p>` +
    scroller(`<table><caption class="visually-hidden">${e(title)}</caption>${head}<tbody>${body.slice(headerRows).join('')}</tbody></table>`, `${title}. Scroll to read all rows and columns.`) +
    `</div>` + notes(c.notes);
}

// ---------------------------------------------------------------------------
// Table datasets (foipop.table-dataset/v1, WP0 frozen contract). A dataset is a
// standalone document beside the v1 record. Only a verified cell is a number;
// every other slot keeps its exact source string or the explicit residual text.
// The renderer never plots a chart from a dataset cell: drawable values come
// only from graphics.ts, which enforces quantity.ts's verified predicate.

/** Plain reason reading. The exact snake_case code stays in the cell evidence. */
const DATASET_REASONS: Record<string, string> = {
  single_witness: 'only one reading of this spot was available',
  witness_disagreement: 'two readings of this spot did not match',
  mask_contact: 'a blacked-out or filled area touches this spot',
  glyph_gap: 'the printed characters are spaced, so this is not one number',
  lossy_print: 'the source printed a rounded or shortened number',
  hidden_text: 'the text is not visible in the printed page',
  redacted: 'this cell is blacked out in the source',
  blank_not_verified: 'the printed cell is empty, and that is not verified',
  no_geometry: 'this spot has no recorded position on the page',
  unsupported_geometry: 'the page geometry could not be checked',
  table_geometry_rotation_unsupported: 'the page is rotated in a way we cannot read reliably',
  table_geometry_unsupported_page_box: 'the page box is not a supported shape',
  table_geometry_extent_mismatch: 'the text layer and the printed page disagree on size',
  table_geometry_no_words: 'no machine-readable words were found on the page',
  table_geometry_word_extractor_disagreement: 'two text readers disagreed on where the words are',
  table_geometry_invalid: 'the page could not be measured',
  table_geometry_page_count: 'the page is outside this PDF',
  pdf_hash_mismatch: 'the PDF no longer matches the file that was read',
  transform_mismatch: 'the page transform does not match the file',
  raster_mismatch: 'the page image does not match the file',
  topology_mismatch: 'this cell does not line up with its row and column',
  topology_unsupported: 'the rows and columns of this table could not be separated',
  lane_unsupported: 'this cell does not share a column with enough other cells',
  header_path_missing: 'the column meaning is not backed by a printed header or a rule',
  header_path_unsupported: 'the header does not cover this cell',
  internal_gutter: 'a gap inside this cell suggests two columns were merged',
  row_merge_suspected: 'this cell stacks printed values, so the row boundaries are unsupported',
  word_double_funding: 'one printed word would belong to more than one cell',
  word_overflow: 'a word runs past the edge of this cell',
  word_intrusion: 'ink from another cell reaches into this cell',
  image_overlap: 'a picture overlaps this cell',
  candidate_disagreement: 'the cell reading differs from the text layer',
  unparsed_quantity: 'the reading is not an exact number',
  numeric_merge_hazard: 'two numbers are too close to tell which column they belong to',
  table_incomplete: 'the table may be missing rows or columns',
  page_form_not_table: 'this page is a form, not a table',
  page_column_frame_shifted: 'the columns are shifted relative to the printed page',
  not_a_table: 'this page is not a table',
  additional_table_not_extracted: 'another table on this page was not extracted',
};
function datasetReason(code: string | null): string | null {
  if (!code) return null;
  return DATASET_REASONS[code] ?? 'the reason is recorded in the source evidence';
}

/** A record manifest `datasets[]` entry (worker COMPACT.md). It is the only proof that
 * the dataset files are served, so download links are printed only from it or from an
 * explicit `downloadBase`. The renderer never invents a route. Format keys: `json`,
 * `long_csv` (one row per cell), the optional `wide_csv` (the table's own layout) and the
 * optional `html` (the table's own page, which the record page links instead of embedding). */
export interface DatasetExport { dataset_id: string; revision?: string; formats: Partial<Record<DatasetFormat, unknown>> }
export type DatasetFormat = 'json' | 'long_csv' | 'wide_csv' | 'html';

export interface DatasetRenderOptions {
  stylesheetURL?: string;
  /** Where the owning record's reader page lives. Default `/records/<record_id>` for a URL-safe id. */
  recordURL?: string;
  /** Explicit served base: links `<base>.json` and `<base>.csv` exactly as given. */
  downloadBase?: string;
  /** The manifest entry that makes `/records/:id/datasets/:dataset_id/:revision.{json,csv,wide.csv}` resolve. */
  datasetExport?: DatasetExport;
  /** Approved request number, for the heading and the citation. */
  requestNumber?: string;
  /** `https://` origin of the public site, for absolute citation and print URLs. */
  siteOrigin?: string;
  /** Same-origin path of this table page, for the citation. */
  pageURL?: string;
  /** Embedded under a record page's h3: inner headings drop to h4. */
  nested?: boolean;
}

/** Route suffix per manifest format key (owner contract, 2026-10-11). */
const FORMAT_SUFFIX: Record<DownloadFormat, string> = {json: '.json', long_csv: '.csv', wide_csv: '.wide.csv'};
type DownloadFormat = Exclude<DatasetFormat, 'html'>;
export type DatasetLinks = Partial<Record<DownloadFormat, string>>;
/** `/records/:id/datasets/:dataset_id/:revision<suffix>` for each format the export descriptor
 * declares. Each segment is percent-encoded exactly once (a `:` in an anchor becomes `%3A`). No
 * descriptor, a descriptor for another dataset or another revision: no links at all. */
export function datasetDownloadLinks(d: TableDataset, o: DatasetRenderOptions): DatasetLinks | null {
  if (o.downloadBase !== undefined) {
    const base = o.downloadBase;
    if (!(localPath(base) || /^https:\/\/[^\s"'<>]+$/.test(base))) return null;
    return {json: `${base}.json`, long_csv: `${base}.csv`};
  }
  const x = o.datasetExport;
  if (!x || typeof x !== 'object' || x.dataset_id !== d.dataset_id) return null;
  if (x.revision !== undefined && x.revision !== d.revision) return null;
  // Pinned to the rendered revision, so a downloaded file always matches this page and
  // its citation; the Worker 404s the pinned route once the manifest moves on.
  if (!/^[a-f0-9]{64}$/.test(d.revision)) return null;
  const root = `/records/${encodeURIComponent(d.record_id)}/datasets/${encodeURIComponent(d.dataset_id)}/${d.revision}`;
  const links: DatasetLinks = {};
  for (const f of ['long_csv', 'wide_csv', 'json'] as const)
    if (x.formats && typeof x.formats === 'object' && Object.hasOwn(x.formats, f)) links[f] = root + FORMAT_SUFFIX[f];
  return Object.keys(links).length ? links : null;
}

/** `/records/:id/datasets/:dataset_id/:revision`: the table's own page, pinned to the rendered
 * revision. Printed only when the export descriptor declares the `html` format for this exact
 * dataset and revision, so the record page never links a page nobody serves. */
export function datasetPageLink(d: TableDataset, x: DatasetExport | undefined): string | null {
  if (!x || typeof x !== 'object' || x.dataset_id !== d.dataset_id) return null;
  if (x.revision !== undefined && x.revision !== d.revision) return null;
  if (!/^[a-f0-9]{64}$/.test(d.revision)) return null;
  if (!x.formats || typeof x.formats !== 'object' || !Object.hasOwn(x.formats, 'html')) return null;
  return `/records/${encodeURIComponent(d.record_id)}/datasets/${encodeURIComponent(d.dataset_id)}/${d.revision}`;
}

/** Same-origin path check without throwing on an unusual record id. */
function localPath(value: string): boolean {
  return /^\/[A-Za-z0-9][A-Za-z0-9/_.~,-]*$/.test(value) && !value.split('/').includes('..');
}
function pdfPageLink(pdf: string | null, page: number): string | null {
  if (!pdf) return null;
  try { const u = new URL(pdf); u.hash = `page=${page}`; return u.href; } catch { return null; }
}
function origin(value: string | undefined): string | null {
  if (!value) return null;
  try { const u = new URL(value); return u.protocol === 'https:' && !u.username && !u.password ? u.origin : null; } catch { return null; }
}
const absolute = (base: string | null, href: string) => base && href.startsWith('/') ? base + href : href;

/** "3 to 11", "3 to 5, 9", "76". Consecutive pages collapse into a range. */
export function pageRanges(pages: number[]): string {
  const s = [...new Set(pages)].sort((a, b) => a - b), out: string[] = [];
  for (let i = 0; i < s.length;) {
    let j = i;
    while (j + 1 < s.length && s[j + 1] === s[j]! + 1) j++;
    out.push(j === i ? `${s[i]}` : j === i + 1 ? `${s[i]}, ${s[j]}` : `${s[i]} to ${s[j]}`);
    i = j + 1;
  }
  return out.join(', ');
}
const pagesLabel = (pages: number[]) => `PDF ${new Set(pages).size === 1 ? 'page' : 'pages'} ${pageRanges(pages)}`;
const sentence = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

const STATE_LABELS: Record<DatasetCell['state'], string> = {
  present: 'Printed value', blank: 'The printed cell is empty', missing: 'Nothing is printed here',
  unreadable: 'Could not be read', redacted: 'Blacked out', unresolved: 'Could not be read',
};
const CELL_STATUS: Record<DatasetCell['verification'], string> = {
  verified: 'Checked: two readings matched', unverified: 'Not checked: read only once', residual: 'Not checked',
};
const ANCESTRY_LABELS: Record<string, string> = {
  pdf_text_layer: 'Text in the PDF file', raster_ocr: 'Read from the page image', blind_vision: 'Read from the page image by a second reader',
  adjudication: 'Decided by a reviewer', model_candidate: 'Suggested value',
};

interface DatasetLayout {
  /** `pages`: pages whose parts hold data rows. `headingPages`: other pages that only print
   * the column headings (a continuation's header, printed where its table starts). */
  d: TableDataset; pdf: string | null; page: (c: DatasetCell) => number | null; pages: number[]; headingPages: number[];
  handle: (c: DatasetCell) => string; headerRows: number; rows: Map<number, DatasetCell[]>;
  label: (c: DatasetCell) => string; rowName: (r: number) => string; dataRows: number;
  /** Printed total/subtotal rows (`row_kinds`), by row. */
  kinds: Map<number, DatasetRowKind>;
}
/** Pages of the parts that hold data rows (all pages for a table with none), and the pages
 * that only print its column headings. A heading page is never counted as a page of rows. */
export function datasetPages(d: TableDataset): {data: number[]; headings: number[]} {
  const withData = new Set(d.cells.filter(c => c.role === 'data' && c.part).map(c => c.part!));
  const sorted = (pages: number[]) => [...new Set(pages)].sort((x, y) => x - y);
  const data = sorted(d.parts.filter(p => withData.has(p.id)).map(p => p.page_number));
  if (!data.length) return {data: sorted(d.parts.map(p => p.page_number)), headings: []};
  const headed = new Set(d.cells.filter(c => c.role === 'column_header' && c.part).map(c => c.part!));
  const headings = sorted(d.parts.filter(p => headed.has(p.id) && !withData.has(p.id)).map(p => p.page_number))
    .filter(p => !data.includes(p));
  return {data, headings};
}

function datasetLayout(d: TableDataset): DatasetLayout {
  const pageOf = new Map(d.parts.map(p => [p.id, p.page_number]));
  const where = datasetPages(d);
  const rows = new Map<number, DatasetCell[]>();
  for (const cell of d.cells) { const row = rows.get(cell.row) || []; row.push(cell); rows.set(cell.row, row); }
  for (const row of rows.values()) row.sort((a, b) => a.column - b.column);
  // Only a leading, self-contained column-header band can become a thead; never split a rowspan.
  let headerRows = 0;
  while (headerRows < d.row_count && rows.get(headerRows)?.every(v => v.role === 'column_header')) headerRows++;
  if (d.cells.some(v => v.row < headerRows && v.row + v.rowspan > headerRows)) headerRows = 0;
  const byId = new Map(d.cells.map(c => [c.id, c]));
  const rowName = (r: number) => r < headerRows ? `Heading row ${r + 1}` : `Row ${r - headerRows + 1}`;
  return {
    d, pdf: d.official_pdf_url, headerRows, rows, dataRows: d.row_count - headerRows,
    pages: where.data, headingPages: where.headings, kinds: new Map((d.row_kinds ?? []).map(k => [k.row, k])),
    page: c => c.part ? pageOf.get(c.part) ?? null : null,
    handle: c => `${d.dataset_id}-${c.id}`,
    rowName,
    // A column is named by its verified printed headers only; otherwise by position.
    label: c => {
      const names = c.headers.map(h => byId.get(h)).filter((h): h is DatasetCell => !!h && h.verification === 'verified' && h.raw.trim() !== '').map(h => h.raw.trim());
      return `${rowName(c.row)}, ${names.length ? names.join(' / ') : `column ${c.column + 1}`}`;
    },
  };
}

/** A not-verified slot: the visible words stay the link's name (WCAG 2.5.3); the reason
 * follows as hidden text and as a tooltip. Never a number, 0 or a blank. */
function notVerifiedLink(c: DatasetCell, page: number | null, pdf: string | null, cls: string): string {
  const link = page ? pdfPageLink(pdf, page) : null;
  const text = page ? `not verified — see PDF p.${page}` : 'not verified — check the PDF';
  const reason = datasetReason(c.reason);
  const hidden = `<span class="visually-hidden"> (${reason ? e(reason) + '; ' : ''}${link ? 'opens the PDF' : 'no page link'})</span>`;
  const title = reason ? ` title="${e(`Not checked: ${reason}`)}"` : '';
  return link
    ? `<a class="${cls}" href="${e(link)}"${title}>${e(text)}${hidden}</a>`
    : `<span class="${cls}"${title}>${e(text)}${hidden}</span>`;
}

function datasetCellBody(c: DatasetCell, page: number | null, pdf: string | null): string {
  if (c.verification === 'residual') {
    const redacted = c.state === 'redacted' ? '<span class="redaction-inline">[Redacted]</span> ' : '';
    return `<span class="cell-value">${redacted}${notVerifiedLink(c, page, pdf, 'cell-residual')}</span>`;
  }
  // Only a verified cell carries its text (owner contract): an unverified reading shows the same slot.
  if (c.verification === 'unverified') return `<span class="cell-value">${notVerifiedLink(c, page, pdf, 'cell-residual')}</span>`;
  // The printed string only. The exact decimal (`value`) is in the row's evidence, the CSV and
  // the JSON, so copying a row into a spreadsheet copies what the PDF prints.
  return `<span class="cell-value">${c.raw === '' ? '<span class="cell-blank">blank</span>' : e(c.raw)}</span>`;
}

/** One cell's evidence entry, listed in its row's "In the PDF" disclosure. */
function cellEvidenceItem(c: DatasetCell, L: DatasetLayout): string {
  const page = L.page(c), rows: string[] = [];
  // A verified cell's two matching readings say what "checked" means; the rest say why not.
  if (c.verification !== 'verified') rows.push(`<dt>Status</dt><dd>${CELL_STATUS[c.verification]}</dd><dt>What's printed</dt><dd>${STATE_LABELS[c.state]}</dd>`);
  const reason = datasetReason(c.reason);
  if (reason) rows.push(`<dt>Why</dt><dd>${e(sentence(reason))}. <span class="hint">Reason code <code>${e(c.reason)}</code></span></dd>`);
  if (L.d.parts.length > 1 && c.part) {
    const n = L.d.parts.findIndex(p => p.id === c.part);
    if (n >= 0) rows.push(`<dt>Table part</dt><dd>Table part ${n + 1} of ${L.d.parts.length}</dd>`);
  }
  if (c.source_bbox) rows.push(`<dt>Position on page</dt><dd><code>${e(c.source_bbox.map(n => n.toFixed(3)).join(', '))}</code></dd>`);
  if (c.verification === 'verified' && c.value !== null && c.value !== c.raw) rows.push(`<dt>As a plain number</dt><dd><code>${e(c.value)}</code></dd>`);
  if (c.verification === 'verified') for (const w of c.witnesses) rows.push(`<dt>${e(ANCESTRY_LABELS[w.ancestry] ?? 'Other value')}</dt><dd>“${e(w.read)}” <span class="hint">(<code>${e(w.tool.name)} ${e(w.tool.version)}</code>)</span></dd>`);
  if (c.verification !== 'verified') rows.push("<dt>What each method read</dt><dd>Not shown. We couldn't check this cell, so use the PDF.</dd>");
  return `<li id="${e(L.handle(c))}-pdf"><p class="cell-evidence-head"><strong>${e(L.label(c))}</strong> <a href="#${e(L.handle(c))}">Link to this cell</a></p><dl>${rows.join('')}</dl></li>`;
}
/** Why a row is marked as a printed total: what the PDF shows, never a calculation. */
function rowKindWhy(cells: DatasetCell[], L: DatasetLayout): string {
  const k = cells.length ? L.kinds.get(cells[0]!.row) : undefined;
  if (!k || cells.some(c => c.row !== k.row)) return '';
  const why: string[] = [];
  if (k.evidence.includes('printed_label')) {
    const label = L.d.cells.find(c => k.cells.includes(c.id) && TOTAL_WORD.test(c.raw));
    if (label) why.push(`its label reads “${e(label.raw)}”`);
  }
  if (k.evidence.includes('printed_emphasis')) why.push('the whole row is in bold type while ordinary rows are not');
  return `<p class="row-kind-why">Marked “${ROW_KIND_TAG[k.kind]}” because ${why.join(', and ')}.</p>`;
}
function rowEvidence(cells: DatasetCell[], summary: string, L: DatasetLayout, tag: 'td' | 'div'): string {
  const pages = [...new Set(rowPages(cells, L))].sort((a, b) => a - b);
  const view = pages.map(p => { const l = pdfPageLink(L.pdf, p); return l ? `<a class="ext" href="${e(l)}">View PDF page ${p}</a>` : ''; }).join(' ');
  const inner = `<details class="cell-evidence ui"><summary>${e(summary)}</summary>${view ? `<p>${view}</p>` : ''}${rowKindWhy(cells, L)}<ol>${cells.map(c => cellEvidenceItem(c, L)).join('')}</ol></details>`;
  return tag === 'td' ? `<td class="pdf-ref">${inner}</td>` : inner;
}
const rowPages = (cells: DatasetCell[], L: DatasetLayout) => cells.map(L.page).filter((p): p is number => p !== null);
const shortPages = (pages: number[]) => pages.length ? ` · p.${pageRanges(pages)}` : '';

/** rowspan/colspan only when the cell spans: `1` is the HTML default and cost 25 bytes a cell. */
const spans = (v: {rowspan: number; colspan: number}, maxRows = Infinity) => {
  const r = Math.min(v.rowspan, maxRows);
  return `${r > 1 ? ` rowspan="${r}"` : ''}${v.colspan > 1 ? ` colspan="${v.colspan}"` : ''}`;
};
/** A printed total row: a class for the distinct style and a visible tag in its first cell.
 * The tag is interface text (`.ui`), so copying the row copies only what the PDF prints. */
const ROW_KIND_TAG: Record<DatasetRowKind['kind'], string> = {total: 'Printed total', subtotal: 'Printed subtotal'};
const rowKindAttrs = (L: DatasetLayout, r: number) => {
  const k = L.kinds.get(r);
  return k ? ` class="row-total" data-row-kind="${k.kind}"` : '';
};
const rowKindTag = (L: DatasetLayout, v: DatasetCell) => {
  const k = L.kinds.get(v.row), first = L.rows.get(v.row)?.[0];
  return k && first === v ? `<span class="row-kind ui">${ROW_KIND_TAG[k.kind]}</span> ` : '';
};
function datasetCell(v: DatasetCell, L: DatasetLayout): string {
  const tag = v.role === 'data' ? 'td' : 'th';
  const scope = v.role === 'row_header' ? 'row' : v.role === 'column_header' ? 'col' : '';
  const page = L.page(v);
  // A header that is not verified must not name every cell under it "not verified — see PDF p.7".
  const name = v.verification !== 'verified' && v.role !== 'data'
    ? ` aria-label="${v.role === 'column_header' ? `Column ${v.column + 1}` : L.rowName(v.row)} (heading not checked)"` : '';
  const num = v.verification === 'verified' && v.role === 'data' && v.value !== null ? ' class="num"' : '';
  return `<${tag} id="${e(L.handle(v))}"${num}${spans(v)} data-verification="${v.verification}" data-value-state="${v.state}"${scope ? ` scope="${scope}"` : ''}${name}` +
    `${v.headers.length ? ` headers="${e(v.headers.map(h => `${L.d.dataset_id}-${h}`).join(' '))}"` : ''}>${rowKindTag(L, v)}${datasetCellBody(v, page, L.pdf)}${v.unit && v.verification === 'verified' ? ` <span class="unit">${e(v.unit)}</span>` : ''}</${tag}>`;
}

/** Body rows grouped by PDF page. A rowspan never crosses a group boundary. */
function pageGroups(L: DatasetLayout): {page: number | null; rows: number[]}[] {
  const groups: {page: number | null; rows: number[]}[] = [];
  let reach = -1;
  for (let r = L.headerRows; r < L.d.row_count; r++) {
    const cells = L.rows.get(r) || [];
    const page = rowPages(cells, L)[0] ?? null;
    const last = groups.at(-1);
    if (last && (r <= reach || page === null || page === last.page)) last.rows.push(r);
    else groups.push({page, rows: [r]});
    for (const c of cells) reach = Math.max(reach, r + c.rowspan - 1);
  }
  return groups;
}

function reasonGroups(L: DatasetLayout, h = 'h2'): string {
  const groups = new Map<string, DatasetCell[]>();
  for (const c of L.d.cells) if (c.verification !== 'verified') {
    const key = c.reason ?? '';
    groups.set(key, [...(groups.get(key) ?? []), c]);
  }
  if (!groups.size) return '';
  const LIMIT = 60;
  const items = [...groups].sort((x, y) => y[1].length - x[1].length).map(([code, cells]) => {
    const plain = code ? sentence(datasetReason(code)!) : 'No reason was recorded';
    const links = cells.slice(0, LIMIT).map(c => `<li><a href="#${e(L.handle(c))}">${e(L.label(c))}</a></li>`).join('');
    const more = cells.length > LIMIT ? `<p class="hint">The first ${LIMIT} are listed. ${cells.length - LIMIT} more are marked in the table.</p>` : '';
    return `<details class="residual-group"><summary>${e(plain)}: ${plural(cells.length, 'cell')}</summary>` +
      (code ? `<p class="hint">Reason code <code>${e(code)}</code></p>` : '') + `<ol>${links}</ol>${more}</details>`;
  }).join('');
  return `<section class="dataset-reasons" aria-labelledby="${e(L.d.dataset_id)}-reasons"><${h} id="${e(L.d.dataset_id)}-reasons">Why some cells are not checked</${h}>` +
    `<p>Grouped by reason. Select a cell to go to it in the table.</p>${items}</section>`;
}

/** The status line, outside the scroller so it is never cut off by a wide table. */
function datasetStatus(L: DatasetLayout): string {
  const {total, verified, unverified, residual} = L.d.coverage;
  const parts = [`<span><strong>${verified} of ${total} cells checked against the PDF</strong></span>`];
  const open = unverified + residual;
  if (open) parts.push(`<span>${open} not checked</span>`);
  parts.push(`<span>${plural(L.dataRows, 'row')} · ${plural(L.d.column_count, 'column')} · from ${pagesLabel(L.pages)}</span>`);
  return `<p class="block-status dataset-coverage">${parts.join('')}</p>`;
}
/** Where the rows and the headings come from, when the headings are printed on another page.
 * A continuation's headings are printed where its table starts, so the rows shown are one
 * piece of a longer printed table; the copy says so without guessing how long it is. */
function datasetSource(L: DatasetLayout): string {
  if (!L.headingPages.length) return '';
  return `<p class="dataset-summary dataset-source">Rows from ${pagesLabel(L.pages)}. ` +
    `Column headings printed on ${L.headingPages.length === 1 ? 'page' : 'pages'} ${pageRanges(L.headingPages)}, where the table starts. ` +
    `These rows are only part of it. The rest are in the PDF.</p>`;
}
/** The table's name, used for the h1/h3, the `<title>`, the table caption and the citation:
 * a printed (non-generic) title; else the witnessed caption when it is printed on the first page
 * of rows and is heading-length; else "Table from PDF page N". A continuation's caption belongs
 * to the start of the table on another page, so its rows keep the page-based name. */
const CAPTION_HEADING_MAX = 120;
export function tableName(d: TableDataset): {name: string; source: 'title' | 'caption' | 'pages'} {
  if (d.title && !GENERIC_TITLE.test(d.title)) return {name: d.title, source: 'title'};
  const pages = datasetPages(d).data, c = d.caption;
  const page = c ? d.parts.find(p => p.id === c.part)?.page_number : undefined;
  if (c && page === pages[0] && c.text.length <= CAPTION_HEADING_MAX) return {name: c.text, source: 'caption'};
  return {name: `Table from ${pagesLabel(pages)}`, source: 'pages'};
}
/** The line printed directly above the table (dataset `caption`, read by two witnesses),
 * quoted as printed. It names the page when that is not the table's first page of rows.
 * When the caption is the heading, the line says so instead of repeating it. */
function datasetCaption(L: DatasetLayout): string {
  const c = L.d.caption;
  if (!c) return '';
  if (tableName(L.d).source === 'caption') return `<p class="dataset-summary dataset-caption">This heading is the line printed just above the table in the PDF.</p>`;
  const page = L.d.parts.find(p => p.id === c.part)?.page_number;
  const where = page !== undefined && page !== L.pages[0] ? ` on page ${page}` : '';
  return `<p class="dataset-summary dataset-caption">The line printed above the table${where} reads <q>${e(c.text)}</q>.</p>`;
}
/** Printed total rows: say how many and what to do with them. The count is the dataset's
 * own (`row_kinds`); the copy never adds anything up. */
function datasetTotals(L: DatasetLayout): string {
  const n = L.kinds.size;
  if (!n) return '';
  const tags = [...new Set([...L.kinds.values()].map(k => `“${ROW_KIND_TAG[k.kind]}”`))].join(' or ');
  return `<p class="dataset-summary dataset-totals">${n === 1 ? 'One row is a total' : `${n} rows are totals`} printed in the PDF, marked ${tags}. ` +
    `Leave ${n === 1 ? 'it' : 'them'} out when you add up a column, or those amounts count twice.</p>`;
}
/** Where the plain number of a printed amount is, when any verified cell prints one differently
 * ("9,288.44" is 9288.44). The cells show only the printed string; the example is the first such cell. */
function datasetNumbers(L: DatasetLayout, downloads: boolean): string {
  const c = L.d.cells.find(c => c.verification === 'verified' && c.role === 'data' && c.value !== null && c.raw !== '' && c.value !== c.raw);
  if (!c) return '';
  const where = downloads ? 'The CSV and JSON files also have them' : 'Open “In the PDF” on a row to see them';
  return `<p class="dataset-summary dataset-numbers">Numbers are shown as printed. ${where} as plain numbers, like <code>${e(c.value!)}</code> for “${e(c.raw)}”.</p>`;
}
function datasetCoverageText(d: TableDataset): string {
  const {total, verified, unverified, residual} = d.coverage;
  if (verified === total) return `<p class="dataset-summary">Every cell was checked. Each one was read twice, two different ways, and both readings matched.</p>`;
  if (!verified) return `<p class="dataset-summary">None of the ${total} cells could be checked yet. Each one links to its page in the PDF.</p>`;
  // An unverified reading is shown exactly like a residual slot, so the copy counts them together.
  const open = unverified + residual;
  return `<p class="dataset-summary">${verified === 1 ? 'The checked cell was' : 'Each checked cell was'} read twice, two different ways, and both readings matched. ` +
    `The other ${open} couldn't be checked. Each of those links to its page in the PDF.</p>`;
}
const LEGEND = '<ul class="table-legend ui" aria-label="How to read the cells">' +
  '<li><span class="eg eg-checked">Checked</span> Plain text: checked against the PDF</li>' +
  '<li><span class="eg eg-not-checked">⚠︎ not verified</span> Not checked. Opens that page of the PDF</li>' +
  '<li><span class="eg eg-redacted">[Redacted]</span> Blacked out in the PDF</li></ul>';

/** One dataset as a semantic table section, for embedding beside the v1 record. */
function renderDatasetSectionUnmasked(input: unknown, options: DatasetRenderOptions = {}): string {
  validateTableDataset(input);
  const d: TableDataset = input, L = datasetLayout(d), id = d.dataset_id;
  const links = datasetDownloadLinks(d, options), site = origin(options.siteOrigin);
  const cols = d.column_count + 1;
  const row = (r: number) => {
    const cells = L.rows.get(r) || [];
    return `<tr${rowKindAttrs(L, r)}>${cells.map(c => datasetCell(c, L)).join('')}${cells.length ? rowEvidence(cells, `${L.rowName(r)}${shortPages(rowPages(cells, L))}`, L, 'td') : '<td class="pdf-ref"></td>'}</tr>`;
  };
  const head = L.headerRows
    ? `<thead>${Array.from({length: L.headerRows}, (_, r) => {
        const cells = L.rows.get(r) || [];
        return `<tr>${cells.map(c => datasetCell(c, L)).join('')}${r === 0 ? `<th scope="col" class="pdf-ref" rowspan="${L.headerRows}">In the PDF</th>` : ''}</tr>`;
      }).join('')}</thead>` : '';
  const groups = pageGroups(L), multi = L.pages.length > 1;
  const bodies = groups.map(g => {
    const link = g.page !== null ? pdfPageLink(L.pdf, g.page) : null;
    const band = multi && g.page !== null
      ? `<tr class="page-band"><th scope="rowgroup" colspan="${cols}" id="${e(id)}-page-${g.page}">PDF page ${g.page}${link ? ` · <a class="ext" href="${e(link)}">View in the PDF</a>` : ''}</th></tr>` : '';
    return `<tbody>${band}${g.rows.map(row).join('')}</tbody>`;
  }).join('') || '<tbody></tbody>';
  const firstPage = L.pages[0], firstLink = firstPage !== undefined ? pdfPageLink(L.pdf, firstPage) : null;
  const tool = (href: string, label: string, download = true) => `<a href="${e(href)}"${site && href.startsWith('/') ? ` data-print-url="${e(site + href)}"` : ''}${download ? ' download' : ''}>${e(label)}</a>`;
  const tools: string[] = [];
  for (const f of ['long_csv', 'wide_csv', 'json'] as const) if (links?.[f]) tools.push(tool(links[f]!, DOWNLOAD_LABELS[f]));
  if (firstLink) tools.push(`<a class="ext" href="${e(firstLink)}">View on PDF page ${firstPage}</a>`);
  const toolNote = links ? '<a class="meta" href="/methods">What these files contain</a>' : '<span class="meta">Data files for this table are not available yet. Use the original PDF.</span>';
  const jump = multi && groups.length > 1
    ? `<nav class="page-jump ui" aria-label="Pages in this table"><details><summary>Go to a PDF page (${plural(groups.filter(g => g.page !== null).length, 'page')})</summary><ol>` +
      groups.filter(g => g.page !== null).map(g => `<li><a href="#${e(id)}-page-${g.page}" aria-label="PDF page ${g.page}">${g.page}</a></li>`).join('') + '</ol></details></nav>' : '';
  const headCells = L.headerRows ? d.cells.filter(c => c.row < L.headerRows) : [];
  const headEvidence = headCells.length
    ? `<div class="heading-evidence">${rowEvidence(headCells, `Column headings in the PDF${shortPages(rowPages(headCells, L))}`, L, 'div')}</div>` : '';
  const caption = tableName(d).name;
  const long = L.dataRows > 60 ? ' data-length="long"' : '';
  const methodBody = `${datasetCoverageText(d)}${datasetTotals(L)}${datasetNumbers(L, !!links)}${LEGEND}`;
  const methodDisclosure = `<details class="table-method ui"><summary>How cells were checked &amp; reading key</summary><div class="table-method-body">${methodBody}</div></details>`;
  return `<div class="dataset-intro">${datasetStatus(L)}${datasetCaption(L)}${datasetSource(L)}</div>` +
    `<div class="table-tools ui">${tools.join('')}${toolNote}</div>${methodDisclosure}` +
    `<p class="scroll-hint ui">Scroll the table sideways to see every column.</p>${jump}` +
    `<a class="skip skip-table" href="#${e(id)}-after">Skip past the table</a>` +
    `<div class="wide-scroll" tabindex="0" role="region" aria-label="${e(`${caption}. Scroll to read all rows and columns.`)}"${long}>` +
    `<table class="data-table"><caption class="visually-hidden">${e(caption)}</caption>${head}${bodies}</table></div>` +
    `<div id="${e(id)}-after" class="after-table">${headEvidence}${notes(d.notes)}${reasonGroups(L, options.nested ? 'h4' : 'h2')}</div>`;
}

const DOWNLOAD_LABELS: Record<DownloadFormat, string> = {
  long_csv: 'Download CSV (one row per cell)', wide_csv: 'Download CSV (laid out like the table)', json: 'Download JSON',
};
// The WP3 selector's generic title (`dataset_title`): data pages, then the page of an inherited
// header in brackets ("Table, PDF page 228 (column headings on page 4)"); older seals used
// "Table, PDF pages 4-228". A generic title is never shown as if it were printed.
const PAGES = String.raw`\d+(?:(?:, | to |-|–)\d+)*`;
const GENERIC_TITLE = new RegExp(String.raw`^Table(?:, PDF pages? ${PAGES}(?: \(column headings on pages? ${PAGES}\))?)?$`);

/** Standalone page for one dataset document. Renders no chart and loads no script. */
function renderTableDatasetUnmasked(input: unknown, options: DatasetRenderOptions = {}): string {
  const stylesheetURL = options.stylesheetURL ?? '/assets/record-artifact.css';
  validateTableDataset(input); safeURL(stylesheetURL, true);
  const d: TableDataset = input, L = datasetLayout(d);
  const recordURL = options.recordURL ?? (localPath('/records/' + d.record_id) ? '/records/' + d.record_id : null);
  const site = origin(options.siteOrigin), links = datasetDownloadLinks(d, options);
  const request = options.requestNumber?.trim() || null;
  const where = pagesLabel(L.pages);
  // Same name as the record page card (h3), so a record with several tables keeps them apart.
  const named = tableName(d), heading = named.name;
  const printed = named.source === 'title' ? named.name : named.source === 'caption' ? `“${named.name}”` : null;
  const sources: string[] = [];
  if (d.official_pdf_url) sources.push(`<a class="original-pdf ext" href="${e(d.official_pdf_url)}">Download the original PDF</a>`);
  if (d.official_source_url) sources.push(`<a class="ext" href="${e(d.official_source_url)}">Government page for this record</a>`);
  if (!sources.length) sources.push('<span>No official link is recorded for this table.</span>');
  // Citation: known facts only. The viewing date is never filled in.
  const firstLink = L.pages.length ? pdfPageLink(d.official_pdf_url, L.pages[0]!) : null;
  const headingsAt = L.headingPages.length ? ` (column headings on ${L.headingPages.length === 1 ? 'page' : 'pages'} ${pageRanges(L.headingPages)})` : '';
  const cite = ['Nova Scotia.', request ? `Freedom-of-information release ${request}.` : `Freedom-of-information release, record ${d.record_id}.`,
    `${printed ?? 'Table'}, ${where}${headingsAt}.`];
  if (firstLink) cite.push(`Official PDF: ${firstLink}.`);
  else if (d.official_source_url) cite.push(`Official page: ${d.official_source_url}.`);
  const pageURL = options.pageURL && localPath(options.pageURL) ? options.pageURL : datasetPageLink(d, options.datasetExport);
  cite.push(`Research copy: NS-FOI${pageURL ? `, ${absolute(site, pageURL)}` : recordURL ? `, ${absolute(site, recordURL)}` : ''}, table ${d.dataset_id}, version ${d.revision}.`);
  cite.push('Accessed [add the date you viewed it].');
  const pageList = (pages: number[]) => pages.map(p => { const l = pdfPageLink(d.official_pdf_url, p); return l ? `<a href="${e(l)}">${p}</a>` : String(p); }).join(', ');
  const fileRows = links ? (['long_csv', 'wide_csv', 'json'] as const).flatMap(f => links[f]
    ? [`<dt>${DOWNLOAD_LABELS[f]}</dt><dd><a href="${e(links[f]!)}">${e(absolute(site, links[f]!))}</a></dd>`] : []).join('') : '';
  const citation = `<details class="citation" id="cite"><summary>Cite this table</summary><p class="cite-text">${e(cite.join(' '))}</p>` +
    `<p class="hint ui">Quote from the original PDF. To point at one cell, open “In the PDF” on its row and use “Link to this cell”.</p>` +
    `<details class="ui"><summary>Version details</summary><dl><dt>Record ID</dt><dd>${e(d.record_id)}</dd>` +
    (request ? `<dt>Request number</dt><dd>${e(request)}</dd>` : '') +
    `<dt>Table ID</dt><dd>${e(d.dataset_id)}</dd><dt>Table version</dt><dd>${e(d.revision)}</dd>` +
    `<dt>PDF ${L.pages.length === 1 ? 'page' : 'pages'}</dt><dd>${pageList(L.pages)}</dd>` +
    (L.headingPages.length ? `<dt>Column headings</dt><dd>PDF ${L.headingPages.length === 1 ? 'page' : 'pages'} ${pageList(L.headingPages)}</dd>` : '') + `${fileRows}</dl>` +
    `<p class="hint">The table version changes only when the data in this table changes.</p></details></details>`;
  return `<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">` +
    `<title>${e(heading)}${request ? ` · Request ${e(request)}` : ''} | NS-FOI</title><link rel="stylesheet" href="${e(stylesheetURL)}"></head><body>` +
    `<a class="skip" href="#dataset-table">Skip to the table</a>${siteHeaderHTML('datasets', pageURL ?? recordURL ?? '/datasets')}<main id="main">` +
    `<article class="record" aria-labelledby="dataset-title">` +
    `<header class="record-header"><nav class="crumbs ui" aria-label="Breadcrumb">${recordURL ? `<a href="${e(recordURL)}#table-${e(d.dataset_id)}">← Back to the record</a>` : '<a href="/records">All records</a>'}</nav>` +
    `<div class="dataset-head"><p class="eyebrow">${request ? `Table from request ${e(request)}` : 'Table from this record'} · ${e(where)}</p>` +
    `<h1 id="dataset-title">${e(heading)}</h1></div>` +
    `<div class="source-links ui">${sources.join('')}</div>` +
    `<p class="source-guidance">Every value below is a copy of one printed cell. A cell we could not check says “not verified” and links to its page in the original PDF. Nothing was rounded, filled in or left blank.</p>` +
    `</header>` +
    `<section class="dataset" id="dataset-table" aria-labelledby="dataset-title">${renderDatasetSection(d, options)}</section>` +
    `<div class="get-and-cite">${citation}</div>` +
    `<p class="back-to-top ui"><a href="#dataset-title">↑ Top of table</a></p></article></main>${SITE_FOOTER}</body></html>\n`;
}
function chartData(c: Chart): string {
  const axis = (a: Chart['x_axis']) => `${a.label}${a.unit ? ` (${a.unit})` : ''}`;
  const basis = defaultBasis(c.series.flatMap(s => s.points.flatMap(p => [p.x, p.y])));
  let html = `<table><caption>${e(c.title)}: available values${legend(basis)}</caption><thead><tr><th scope="col">Series</th><th scope="col">${e(axis(c.x_axis))}</th><th scope="col">${e(axis(c.y_axis))}</th></tr></thead><tbody>`;
  for (const [i, s] of c.series.entries()) for (const p of s.points) html += `<tr><th scope="row">${e(s.label)} (Series ${i + 1})</th><td data-value-state="${p.x.state}">${displayValue(p.x, basis)}</td><td data-value-state="${p.y.state}">${displayValue(p.y, basis)}</td></tr>`;
  html += '</tbody></table>';
  return scroller(html, 'Chart values. Scroll to read all columns.') + [c.x_axis, c.y_axis].map(a => `<p>${e(axis(a))}: ${e(a.scale)}; domain ${e(JSON.stringify(a.domain))}; ${a.reverse ? 'reversed' : 'forward'}.</p>`).join('') + `<p>Stacking: ${e(c.stack)}.</p>` + notes(c.notes);
}
const RECIPIENT_FIELD_RE = /^(?:to|cc|bcc)$/i;
/**
 * The external-email banner as the Province's mail client prints it. Two shapes occur:
 * a label line `EXTERNAL EMAIL / COURRIEL EXTERNE` (older output wraps it in `**`), often
 * followed by one caution line, and Outlook's `CAUTION: This e-mail originated from outside…`.
 * Both are matched only from evidence in the source text (#177): the earlier matcher required
 * the `**` wrapper, so on the 2026-12 release it folded 0 of the 9 banner-bearing bodies on
 * wz84-6bp3 and left every one inline.
 *
 * Strictness that keeps source text intact:
 * - a banner must start a line, so the same words mid-sentence are never cut out of prose;
 * - the caution sentence is the known wording, whitespace-tolerant (it wraps at a line feed in
 *   some bodies, OCR prints `œuvre` for `ouvrez`, and the French half is optional because some
 *   bodies print only the English one) — never an open wildcard;
 * - Outlook's branch never crosses a blank line, so it cannot swallow the body paragraph after
 *   an incomplete banner.
 */
const EXTERNAL_EMAIL_CAUTION =
  /Exercise\s+caution\s+when\s+opening\s+attachments\s+or\s+clicking\s+on\s+links\.?(?:\s*\/\s*Faites\s+preuve\s+de\s+prudence\s+si\s+vous\s+\p{L}{0,12}\s+une\s+pi[eè]ce\s+jointe\s+ou\s+cliquez\s+sur\s+un\s+lien\.?)?/iu.source;
const EXTERNAL_EMAIL_LABEL = `(?:^|\\n)[ \\t]*(?:\\*\\*\\s*)?EXTERNAL\\s+EMAIL\\s*\\/\\s*COURRIEL\\s+EXTERNE[ \\t]*(?:\\*\\*)?`;
const EXTERNAL_EMAIL_BANNER_SOURCE =
  // Label plus the known caution sentence, which may follow on the same line or after line feeds.
  `${EXTERNAL_EMAIL_LABEL}[ \\t]*(?:\\r?\\n[ \\t]*)*${EXTERNAL_EMAIL_CAUTION}` +
  // A label with no caution sentence must be a whole line: the same words inline are prose.
  `|${EXTERNAL_EMAIL_LABEL}[ \\t]*(?=\\r?\\n|$)` +
  `|(?:^|\\n)[ \\t]*(?:CAUTION|WARNING):\\s*This\\s+e-?mail\\s+originated\\s+from\\s+outside(?:(?!\\r?\\n[ \\t]*\\r?\\n)[\\s\\S]){0,360}?(?:recognize\\s+the\\s+sender[.,]?(?:\\s*and\\s+know\\s+(?:that\\s+)?the\\s+content\\s+is\\s+safe)?|know\\s+(?:that\\s+)?the\\s+content\\s+is\\s+safe)\\.?`;
const EXTERNAL_EMAIL_BANNER = new RegExp(EXTERNAL_EMAIL_BANNER_SOURCE, 'iu');

function shortRecipientName(raw: string): string {
  const noAddr = raw.replace(/<[^>]+>/g, '').trim().replace(/^[,;\s]+|[,;\s]+$/g, '');
  const m = noAddr.match(/^([^,]+),\s*([^,(]+)/);
  const last = m?.[1]?.trim(), first = m?.[2]?.trim();
  if (last && first && first.split(/\s+/).length <= 3) return `${first} ${last}`;
  return noAddr || raw.trim();
}

/** A header value that is only an exemption code, e.g. `20(1)` or `s. 14(1)(a)`. */
const BARE_CODE_RE = /^\s*(?:s\.?\s*)?(\d{1,2}\(\d{1,2}\)(?:\([a-z]{1,4}\))*)\s*$/i;
/**
 * Email addresses (#131, hardened by the 259,637-page audit). Handles `mailto:`, `%40`, Unicode hyphens,
 * OCR spaces around `@` and before dots, a newline right after `@`, and an already-redacted `[REDACTED]` local part.
 * A newline *before* `@` never matches (it would swallow a phone number), and an `@` with no `.tld` never matches.
 */
const HY = '\\u2010-\\u2014-';
const TOKEN = `[A-Za-z0-9_%+${HY}]+`;
const LOCAL = `(?:\\[REDACTED\\]|(?:[A-Za-z]{1,4}(?:[ \\t]+[A-Za-z]{1,4})*[ \\t]+\\.${TOKEN}|${TOKEN})(?:[ \\t]*\\.${TOKEN})*)`;
const DLABEL = `[A-Za-z0-9${HY}]+`;
// OCR residue seen in the 2026-12-10 rebuild scan (#131): a local part ending in dots (`Steele.@`),
// page/footnote digits glued to the TLD (`gmail.com20`), a TLD cut short (`ns.c`, `novascotia.c1`), and stray dots in the domain
// (`@.nshealth.ca`, `novascotia..c.a`); runs of 4+ dots (TOC leaders) still never match.
const TLD = `[A-Za-z]+(?![A-Za-z]|\\.[A-Za-z0-9])`;
const EMAIL_RE = new RegExp(`(?:mailto:[ \\t]*)?(${LOCAL}\\.*)[ \\t]*(?:@|%40)[ \\t]*\\r?\\n?[ \\t]*(\\.{0,2}${DLABEL}(?:[ \\t]*\\.{1,3}${DLABEL})*?[ \\t]*\\.{1,3}${TLD})`, 'gi');
const COMPOUND_TLDS = new Set(['gc.ca', 'ns.ca', 'nb.ca', 'pe.ca', 'nl.ca', 'on.ca', 'qc.ca', 'bc.ca', 'ab.ca', 'mb.ca', 'sk.ca', 'co.uk', 'gov.uk', 'org.uk', 'com.au', 'gov.au']);
export const EMAIL_MASK_NOTE = 'Email addresses are partially masked (e.g. C***@n***.ca) in this web copy to prevent automated spam scraping; full names stay intact and the linked original PDF is unaltered.';
const EMAIL_TITLE = 'Email address masked to prevent spam scraping; see original PDF';
const firstAlnum = (s: string): string => /[A-Za-z0-9]/.exec(s)?.[0] ?? '';
function maskOne(local: string, domain: string): string {
  const l = /\[REDACTED\]/i.test(local) ? '[REDACTED]' : `${firstAlnum(local)}***`;
  const labels = domain.replace(/\s+/g, '').split('.').filter(Boolean);
  const tailN = labels.length >= 3 && COMPOUND_TLDS.has(labels.slice(-2).join('.').toLowerCase()) ? 2 : 1;
  const head = labels.slice(0, labels.length - tailN);
  return `${l}@${firstAlnum(head[0] ?? labels[0] ?? "")}***.${labels.slice(-tailN).join('.')}`;
}
/**
 * Tom's anti-spam policy (#131): no raw email address survives anywhere in published HTML,
 * in text or in attributes. Names and phone numbers are left as they are. Escaping guarantees
 * attribute values never hold a raw `>`, so splitting on tags separates markup from text safely.
 */
export function maskEmails(html: string): string {
  return html.split(/(<[^>]*>)/).map(part => part.startsWith('<')
    ? part.replace(EMAIL_RE, (_m, l: string, d: string) => maskOne(l, d))
    : part.replace(EMAIL_RE, (_m, l: string, d: string) => `<span class="email-masked" title="${EMAIL_TITLE}">${maskOne(l, d)}</span>`)).join('');
}
function renderEmailField(label: string, value: Value, basis: Value['basis'] | undefined): string {
  if (value.state === 'present') {
    const code = BARE_CODE_RE.exec(valueText(value))?.[1];
    if (code) return `<div><dt>${e(label)}</dt><dd><mark class="redacted" data-section="${e(code)}">s.${e(code)} withheld</mark></dd></div>`;
  }
  const rendered = displayValue(value, basis);
  if (RECIPIENT_FIELD_RE.test(label.trim()) && value.state === 'present') {
    const raw = valueText(value);
    const parts = raw.split(/;\s*/).map(s => s.trim()).filter(Boolean);
    if (parts.length > 2 || raw.length > 180) {
      const shown = parts.slice(0, 2).map(shortRecipientName).join(', ');
      const extra = Math.max(0, parts.length - 2);
      const summary = extra > 0 ? `${shown} (+${extra} more)` : `${shown} (show full list)`;
      return `<div><dt>${e(label)}</dt><dd><details class="email-recipients"><summary class="ui">${e(summary)}</summary><div class="source-text">${rendered}</div></details></dd></div>`;
    }
  }
  return `<div><dt>${e(label)}</dt><dd class="source-text">${rendered}</dd></div>`;
}

function renderEmailSegment(textStr: string, label = ''): string {
  // Every printed banner is folded, not just the first: two bodies on wz84-6bp3 print two each.
  const matches = [...textStr.matchAll(new RegExp(EXTERNAL_EMAIL_BANNER_SOURCE, 'giu'))];
  const banners = matches.map(m => m[0].trim()).filter(Boolean);
  if (!banners.length) return textStr ? `<p class="source-text">${label}${e(textStr)}</p>` : '';
  const chunks: string[] = [];
  let cursor = 0;
  for (const m of matches) {
    chunks.push(textStr.slice(cursor, m.index));
    cursor = m.index + m[0].length;
  }
  chunks.push(textStr.slice(cursor));
  const remaining = chunks.map(chunk => chunk.trim()).filter(Boolean).join('\n\n');
  const bannerHtml = banners.map((banner, i) =>
    `<details class="email-banner"><summary class="ui">External email security notice</summary><p class="source-text">${i === 0 && !remaining ? label : ''}${e(banner)}</p></details>`).join('');
  // The reading-basis label must survive even when the banner is the whole body.
  return (remaining ? `<p class="source-text">${label}${e(remaining)}</p>` : '') + bannerHtml;
}

const REPLY_SPLIT_RE = /^(?:-{3,}\s*Original Message\s*-{3,}|Begin forwarded message:\s*|On\s+[^\n]{6,110}?\bwrote:\s*)$/im;

function shortReplySummary(chunk: string): string {
  const first = chunk.split('\n', 1)[0]?.trim() ?? '';
  if (/^Begin forwarded message:/i.test(first)) return 'Forwarded message';
  if (/^-{3,}\s*Original Message/i.test(first)) return 'Original message';
  const onMatch = first.match(/^On\s+(.{6,85}?)\s+wrote:$/i);
  if (onMatch?.[1]) {
    const clean = onMatch[1].replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim();
    return `Quoted message · ${clean.length > 72 ? clean.slice(0, 69) + '…' : clean}`;
  }
  return 'Quoted message';
}

function splitQuotedReplies(raw: string): string[] {
  const parts: string[] = [];
  let rest = raw;
  for (let guard = 0; guard < 6; guard++) {
    const m = rest.match(REPLY_SPLIT_RE);
    if (!m || m.index === undefined) break;
    // Ignore a delimiter at index 0 unless we already captured a top segment.
    if (m.index === 0) {
      const nextSlice = rest.slice(m[0].length);
      const nextM = nextSlice.match(REPLY_SPLIT_RE);
      if (!nextM || nextM.index === undefined) break;
      const cut = m[0].length + nextM.index;
      parts.push(rest.slice(0, cut).trim());
      rest = rest.slice(cut).trim();
      continue;
    }
    parts.push(rest.slice(0, m.index).trim());
    rest = rest.slice(m.index).trim();
  }
  if (rest) parts.push(rest);
  return parts.filter(Boolean);
}

function renderEmailBody(body: Text): string {
  // The banner is a quoting artefact of the mail client, not reading evidence: fold it whatever
  // the body's basis is. Only the quoted-reply ladder needs a transcription to split at a
  // delimiter that is actually in the text (#177: 9 of 26 bodies kept the banner inline).
  const label = body.basis === 'inference' ? '<span class="label">Generated description: </span>' : '';
  if (body.basis !== 'transcription') return renderEmailSegment(body.text, label);
  const chunks = splitQuotedReplies(body.text);
  if (chunks.length <= 1) return renderEmailSegment(body.text);
  // Nest quoted turns inside pure-HTML collapsible reply-ladder containers while keeping all source text verbatim.
  let nested = '';
  for (let i = chunks.length - 1; i >= 1; i--) {
    const chunk = chunks[i]!;
    const depth = Math.min(2, i);
    const label = shortReplySummary(chunk);
    nested = `<details class="reply-ladder" data-depth="${depth}" open><summary class="ui">${e(label)}</summary>${renderEmailSegment(chunk)}${nested}</details>`;
  }
  return renderEmailSegment(chunks[0]!) + nested;
}

const NS_FOIPOP_EXEMPTIONS: ReadonlyArray<readonly [string, string, string]> = [
  ['12(1)(a)', 'Intergovernmental relations', 'Information that could reasonably be expected to harm relations between Nova Scotia and another government.'],
  ['12(1)(b)', 'Confidential intergovernmental info', 'Information supplied in confidence by or to another Canadian government or its agencies.'],
  ['13(1)', 'Cabinet confidences', 'Substance of deliberations of the Executive Council (Cabinet) or its committees.'],
  ['14(1)', 'Advice to a public body or minister', 'Advice, recommendations, or draft policy options prepared by or for a public body or minister.'],
  ['15(1)', 'Law enforcement & public safety', 'Information that could harm law enforcement, investigations, or system security.'],
  ['16', 'Solicitor–client privilege', 'Legal advice or communications protected by solicitor–client privilege.'],
  ['17(1)(d)', 'Premature financial disclosure', 'Information whose premature disclosure could harm active financial or funding negotiations.'],
  ['17(1)(e)', 'Financial or economic interests', 'Information that could harm the financial or economic interests of the Province or a public body.'],
  ['17(1)', 'Financial or economic interests', 'Information whose disclosure could harm the financial or economic interests of a public body.'],
  ['18(1)', 'Health and safety', 'Information whose disclosure could threaten individual or public health or safety.'],
  ['19(1)', 'Heritage & natural conservation', 'Information whose disclosure could damage endangered heritage sites or rare natural resources.'],
  ['20(1)', 'Personal information', 'Personal information whose disclosure would be an unreasonable invasion of a third party’s personal privacy.'],
  ['21(1)', 'Third-party business interests', 'Third-party trade secrets or confidential commercial/financial information supplied in confidence.'],
];

const FOIPOP_CODE_RE = /(?<![A-Za-z0-9])(?:s\.?[ \t]*)?(12\(1\)\([ab]\)|13\(1\)|14\(1\)|15\(1\)|17\(1\)\([de]\)|17\(1\)|18\(1\)|19\(1\)|20\(1\)|21\(1\))(?![A-Za-z0-9])/g;

function blockPlainTexts(b: Block): string[] {
  switch (b.kind) {
    case 'heading':
    case 'paragraph': return [b.content.text];
    case 'list': return b.content.items.map(i => i.text);
    case 'email':
    case 'form': return [...b.content.fields.map(f => valueText(f.value)), b.content.body.text];
    default: return [];
  }
}

function exemptionGuide(a: RecordArtifact): string {
  const found = new Set<string>();
  for (const b of a.blocks) {
    for (const s of blockPlainTexts(b)) {
      for (const m of s.matchAll(FOIPOP_CODE_RE)) {
        if (m[1]) found.add(m[1]);
      }
    }
  }
  if (!found.size) return '';
  const items = NS_FOIPOP_EXEMPTIONS.filter(([code]) => found.has(code));
  if (!items.length) return '';
  const codes = items.map(([code]) => code).join(', ');
  const rows = items.map(([code, title, desc]) =>
    `<div><dt><code class="exemption-code">${e(code)}</code> <span>${e(title)}</span></dt><dd>${e(desc)}</dd></div>`).join('');
  return `<details class="exemption-guide ui"><summary>FOIPOP exemptions cited in this text (${e(codes)})</summary>` +
    `<p class="hint">Plain-English guide to sections of the Nova Scotia Freedom of Information and Protection of Privacy Act cited on these pages.</p>` +
    `<dl class="exemption-list">${rows}</dl></details>`;
}

const BRIEFING_MARKERS = [
  /\bADVICE\s+TO\s+MINISTER\b/i,
  /\bISSUE\s*(?:\/\s*CURRENT\s+SITUATION)?\s*:/i,
  /\bBACKGROUND\s*:/i,
  /\bCONSIDERATIONS\s*:/i,
  /\bRECOMMENDATION(?:S)?\s*:/i,
];

function isBriefingNotePage(blocks: Block[]): boolean {
  const joined = blocks.flatMap(blockPlainTexts).join('\n');
  if (!joined) return false;
  let hits = 0;
  for (const re of BRIEFING_MARKERS) if (re.test(joined)) hits++;
  return hits >= 2;
}

function renderRedaction(b: Extract<Block, {kind: 'redaction'}>): string {
  const box = b.source.bbox;
  if (box && box.length === 4) {
    const h = Math.max(0, Math.min(1, box[3]! - box[1]!));
    if (h > 0) {
      const pct = Math.max(1, Math.min(100, Math.round(h * 100)));
      const size = pct >= 45 ? 'xl' : pct >= 22 ? 'lg' : pct >= 12 ? 'md' : pct >= 5 ? 'sm' : 'xs';
      return `<p class="redaction redaction--sized" data-size="${size}" data-page-share="${pct}">[Redacted]</p>` +
        `<span class="redaction-extent ui">~${pct}% of page height</span>`;
    }
  }
  return '<p class="redaction">[Redacted]</p>';
}

/**
 * The outline never skips a level (#177). The page card is an h3, so a source heading renders
 * one level below the previous heading on its page — the document's own nesting when that fits,
 * and h4 for a level-2 heading that opens a page — never deeper than h6.
 */
function nextHeadingLevel(sourceLevel: number, state: { last: number }): number {
  const level = Math.min(6, 3 + sourceLevel, state.last + 1);
  state.last = level;
  return level;
}

/**
 * Bracketed visual descriptions emitted inline by OCR/VLM engines (e.g. Chandra OCR
 * `[Image: A detailed street map of Truro...]`, `[Image: Google logo]`). Never render
 * machine image descriptions as plain FOIPOP prose or headings (#188): wrap them in a
 * clearly labelled secondary note while keeping the verbatim text and provenance intact.
 */
const VLM_IMAGE_CAPTION_RE = /^\[(?:Image|Figure|Photo|Photograph|Map|Diagram|Logo|Chart|Illustration|Graphic|Picture|Visual)\s*:\s*[^[\]]+(?:\[[^\]]*\][^[\]]*)*\]$/i;
const SOURCE_NUMBERED_ITEM_RE = /^\s*(\d{1,3})[.)]\s+/;

function isVlmImageCaption(raw: string): boolean {
  return VLM_IMAGE_CAPTION_RE.test(raw.trim());
}

function renderVlmImageNote(innerHtml: string): string {
  return `<details class="vlm-image-note"><summary class="ui"><span class="vlm-note__badge">Unverified machine image note</span> <span class="vlm-note__hint">— verify against original scan</span></summary>` +
    `<div class="vlm-note__body"><p class="vlm-note__warn ui">Automatically generated description of an image or graphic on this page. Machine image notes can misread place names, labels, or numbers — verify against the original scan.</p>` +
    `<p class="source-text vlm-note__text">${innerHtml}</p></div></details>`;
}

function renderParagraphText(t: Text): string {
  if (t.basis === 'inference') return renderVlmImageNote(text(t));
  if (isVlmImageCaption(t.text)) return renderVlmImageNote(e(t.text));
  const lines = t.text.split(/\r?\n/);
  if (lines.length > 1 && lines.some(l => isVlmImageCaption(l))) {
    const out: string[] = [];
    let prose: string[] = [];
    const flush = () => {
      if (!prose.length) return;
      const joined = prose.join('\n');
      if (joined.trim()) out.push(`<p class="source-text">${e(joined)}</p>`);
      prose = [];
    };
    for (const line of lines) {
      if (isVlmImageCaption(line)) {
        flush();
        out.push(renderVlmImageNote(e(line.trim())));
      } else {
        prose.push(line);
      }
    }
    flush();
    return out.join('');
  }
  return `<p class="source-text">${text(t)}</p>`;
}

function blockHasVlmImageNote(b: Block): boolean {
  if (b.kind === 'paragraph') {
    if (b.content.basis === 'inference') return true;
    return isVlmImageCaption(b.content.text) || b.content.text.split(/\r?\n/).some(isVlmImageCaption);
  }
  if (b.kind === 'heading') return isVlmImageCaption(b.content.text);
  if (b.kind === 'list') return b.content.items.some(i => i.basis === 'inference' || isVlmImageCaption(i.text));
  return false;
}

function isWholeVlmBlock(b: Block): boolean {
  if (b.kind === 'paragraph') return b.content.basis === 'inference' || isVlmImageCaption(b.content.text);
  if (b.kind === 'heading') return isVlmImageCaption(b.content.text);
  return false;
}

async function content(b: Block, headingLevel?: number): Promise<string> {
  switch (b.kind) {
    case 'heading': { // h1 is the record, h2 a section, h3 each PDF page, h4+ the source's own headings.
      if (isVlmImageCaption(b.content.text)) return renderVlmImageNote(text(b.content));
      const level = headingLevel ?? Math.min(6, b.content.level + 3); return `<h${level} class="source-text">${text(b.content)}</h${level}>`; }
    case 'paragraph': return renderParagraphText(b.content);
    case 'list': {
      const ordered = b.content.ordered;
      const tag = ordered ? 'ol' : 'ul';
      const items = b.content.items;
      const allSourceNumbered = items.length > 0 && items.every(v => SOURCE_NUMBERED_ITEM_RE.test(v.text));
      const firstNum = allSourceNumbered ? Number(SOURCE_NUMBERED_ITEM_RE.exec(items[0]!.text)?.[1]) : undefined;
      const start = ordered
        ? (typeof b.content.start === 'number' ? b.content.start : firstNum)
        : undefined;
      const startAttr = ordered && start !== undefined && start !== 1 ? ` start="${start}"` : '';
      const clsAttr = allSourceNumbered ? ' class="list--source-numbered"' : '';
      return `<${tag}${startAttr}${clsAttr}>${items.map(v => {
        if (v.basis === 'inference' || isVlmImageCaption(v.text)) return `<li class="list-item--vlm">${renderVlmImageNote(text(v))}</li>`;
        return `<li class="source-text">${text(v)}</li>`;
      }).join('')}</${tag}>`;
    }
    case 'email': {
      const basis = defaultBasis(b.content.fields.map(f => f.value));
      return blockLegend(basis) + `<dl class="fields">${b.content.fields.map(f => renderEmailField(f.label, f.value, basis)).join('')}</dl>${renderEmailBody(b.content.body)}`;
    }
    case 'form': {
      const basis = defaultBasis(b.content.fields.map(f => f.value));
      return blockLegend(basis) + `<dl class="fields">${b.content.fields.map(f => `<div><dt>${e(f.label)}</dt><dd class="source-text">${displayValue(f.value, basis)}</dd></div>`).join('')}</dl><p class="source-text">${text(b.content.body)}</p>`;
    }
    case 'table': return renderTable(b.content, b.id);
    case 'chart': {
      const hold = chartHold(b.content);
      let graphic: string;
      try { graphic = hold ? `<p class="warning">${e(hold)}</p>` : await chartSVG(b.content, b.id); }
      catch { graphic = '<p class="warning" data-render-residual="chart">Chart drawing failed. The available values are below.</p>'; }
      const omitted = b.content.series.some(s => s.points.some(p => [p.x, p.y].some(v => v.state !== 'present' || v.basis === 'unknown')));
      const note = omitted ? '<p class="warning">Values with unknown sources or unresolved readings are not plotted. The available text is retained in the table.</p>' : '';
      return `<figure><figcaption>${e(b.content.title)}</figcaption>${graphic}${note}</figure>` + chartData(b.content);
    }
    case 'diagram': {
      const c = b.content, hold = diagramHold(c);
      let svg: string;
      try { svg = hold ? `<p class="warning">${e(hold)}</p>` : await diagramSVG(c, b.id); }
      catch { svg = '<p class="warning" data-render-residual="diagram">Diagram drawing failed. The available nodes and connections are below.</p>'; }
      const note = c.edges.some(edge => edgeDirection(edge) === 'unknown') ? '<p class="warning">Connections with unknown direction are listed below but not drawn.</p>' : '';
      const nodes = new Map(c.nodes.map((n, i) => [n.id, `Node ${i + 1}`]));
      return `<figure><figcaption class="vlm-caption"><span class="vlm-note__badge ui">Unverified machine image note — verify against original scan</span><span class="vlm-caption__text">Generated description: ${e(c.description)}</span></figcaption>${svg}${note}</figure><h4>Nodes</h4><ul>${c.nodes.map((n, i) => `<li id="${b.id}-node-${i}">Node ${i + 1}: ${e(valueText(n.label))}</li>`).join('')}</ul><h4>Connections</h4><ul>${c.edges.map(edge => `<li>${e(nodes.get(edge.source)!)} ${e(edgeSymbol(edge))} ${e(nodes.get(edge.target)!)}: ${e(edge.label)} [${e(edge.state)}]${edge.evidence_refs.length ? ` Evidence: ${e(edge.evidence_refs.join(', '))}.` : ''}</li>`).join('')}</ul>`;
    }
    case 'image': {
      const c = b.content;
      const widePlate = c.width >= 900 && c.width > c.height * 1.15;
      const zoom = widePlate
        ? `<details class="plate-zoom ui"><summary>Inspect full-size drawing (scroll sideways on phones)</summary>` +
          `<div class="plate-zoom__scroll" tabindex="0" role="region" aria-label="Full-size drawing. Scroll sideways to inspect details.">` +
          `<img src="${e(c.src)}" width="${c.width}" height="${c.height}" alt="" loading="lazy" decoding="async"></div></details>`
        : '';
      return `<div class="visual-plate"><figure><img src="${e(c.src)}" width="${c.width}" height="${c.height}" alt="${e('Generated description: ' + c.alt)}" loading="lazy" decoding="async"><figcaption class="vlm-caption"><span class="vlm-note__badge ui">Unverified machine image note — verify against original scan</span><span class="vlm-caption__text">${text(c.description)}</span></figcaption></figure>${zoom}</div>` +
        `<p class="quality"><span class="plate-badge ui">Redactions preserved · full-page render</span> Crop retained: ${e(c.justification)}</p>`;
    }
    case 'redaction': return renderRedaction(b);
    case 'unresolved': return ''; // rendered by renderBlock, which knows the page and the notes
  }
}
// ---------------------------------------------------------------------------
// Record page. Structure follows the 2026-10-11 design target: identity and search
// first, one notices disclosure, downloads and citation near the header, then the
// document grouped by PDF page. Source text is serif; every interface element sits
// in a `.ui`-class container so copying a passage never picks up chrome.

/** Reading-quality words. A known weak/unusable reading is never "not rated". */
const SOURCE_LABELS: Record<string, string> = {
  embedded_exact: 'Text from the PDF file', good_ocr: 'Read automatically from a scan: check the original PDF',
  usable_ocr: 'Read automatically from a scan: mostly readable', weak_ocr: 'Read from a scan: poor, may be garbled',
  poor_ocr: 'Read from a scan: poor, may be garbled', unusable_ocr: 'Read from a scan: unreadable',
  mixed: 'Mixed reading quality',
};
/** The reader's own score, not a check by a person (#148). */
const CONFIDENCE_LABELS: Record<string, string> = {low: 'low machine confidence', medium: 'medium machine confidence', high: 'high machine confidence'};
/** `validated` means automatic checks passed; nothing here is verified by a person (#148). */
const STATUS_LABELS: Record<string, string> = {candidate: 'not yet checked', validated: 'passed automatic checks', unresolved: 'incomplete'};
const CAUTION = new Set(['weak_ocr', 'poor_ocr', 'unusable_ocr']);
function knownLabel(labels: Record<string, string>, key: string, fallback: string): string {
  return Object.hasOwn(labels, key) ? labels[key]! : fallback;
}
function qualityKey(q: Quality): string { return `${q.ocr_quality}\u0000${q.confidence_bucket}\u0000${q.status}`; }
/** One inline status line: where the text came from · confidence · check state. */
/** A page with an honest quality note, or a warning that the text may be wrong or incomplete,
 * never also says "mostly readable", "high machine confidence" or "passed automatic checks" (#152). */
function statusLine(q: Quality, note?: string): string {
  const degraded = Boolean(note) || q.public_warning.some(w => DEGRADED_WARNINGS.has(w));
  const cls = degraded || CAUTION.has(q.ocr_quality) ? 'block-status block-status--caution' : 'block-status';
  const source = degraded && q.ocr_quality === 'usable_ocr' ? 'Read automatically from a scan: check the original scan'
    : knownLabel(SOURCE_LABELS, q.ocr_quality, 'Reading quality not rated');
  const confidence = degraded && q.confidence_bucket === 'high' ? '' : `<span>${knownLabel(CONFIDENCE_LABELS, q.confidence_bucket, 'confidence not rated')}</span>`;
  const status = degraded && q.status === 'validated' ? '' : `<span>${knownLabel(STATUS_LABELS, q.status, 'check state not recorded')}</span>`;
  return `<p class="${cls}">${note ? `<span class="page-quality-note">${e(note)}</span>` : ''}<span>${source}</span>${confidence}${status}</p>`;
}
function warningTexts(q: Quality): string[] { return [...new Set(q.public_warning.map(warningText))]; }

const NOTICE_GROUPS: [string, string[]][] = [
  ['Redacted or withheld parts', ['redaction_present', 'exemption_cited', 'redaction_screening_limited']],
  ['How accurate the text is', ['ocr_not_quote_safe', 'unknown', 'source_note_unverified', 'extraction_limit_unclassified',
    'value_text_mismatch', 'table_values_uncertain', 'table_stub_column_recovered', 'table_columns_unresolved', 'chart_labels_unresolved']],
  ['Not shown here yet. See the PDF', ['visual_check_needed', 'visual_layout_incomplete', 'layout_may_be_lost',
    'table_partially_transcribed', 'chart_partially_transcribed', 'chart_values_estimated', 'chart_value_unresolved',
    'typed_object_unverified', 'reader_text_unavailable', 'text_layer_misaligned']],
];
const DEGRADED_WARNINGS = new Set(NOTICE_GROUPS.slice(1).flatMap(([, codes]) => codes));
const NOTICE_CODE = new Map<string, string>(NOTICE_GROUPS.flatMap(([, codes]) => codes.map(c => [warningText(c), c] as [string, string])));

const REDACTION_UNVERIFIED = 'Redaction locations need source verification.';
interface PageInfo { blocks: Block[]; state: 'redacted'|'text'|'none' }
function pagesOf(a: RecordArtifact): Map<number, PageInfo> {
  const pages = new Map<number, PageInfo>();
  for (const b of a.blocks) {
    const p = pages.get(b.source.page_number) ?? {blocks: [], state: 'none'};
    p.blocks.push(b);
    if (b.kind === 'redaction') p.state = 'redacted';
    else if (b.kind !== 'unresolved' && p.state !== 'redacted') p.state = 'text';
    pages.set(b.source.page_number, p);
  }
  return new Map([...pages].sort((x, y) => x[0] - y[0]));
}
function pageCount(pages: Map<number, PageInfo>): number { return Math.max(0, ...pages.keys()); }
function plural(n: number, one: string, many = one + 's'): string { return `${n} ${n === 1 ? one : many}`; }

/**
 * A line the PDF prints at the page edge on page after page (#177, the n5mj-wp7f finding):
 * `Intended for Public Release` (113 pages), `Intended for Public Use` (52), `18(1)(a)` (91).
 * It is running header/footer chrome, never data. The guard is deliberately exact:
 * - only the first or last block of a page, by block id, is a candidate (an identical paragraph
 *   in the middle of a page is body text and never marked);
 * - only one unbroken line of at most 120 characters, and it must print on at least five pages;
 * - the note says only what the data shows ("the same line is printed on N pages"), so a
 *   recurring real line is described, not reclassified, and the text is kept verbatim.
 * A table's own label line is never promoted to a header row either: header cells come only from
 * a witnessed `column_header` role (see renderTableUnmasked).
 */
const PAGE_STAMP_MIN_PAGES = 5;
function stampText(b: Block): string | null {
  if (b.kind !== 'paragraph' || b.content.basis === 'inference') return null;
  const raw = b.content.text;
  if (/\r?\n/.test(raw.trim()) || isVlmImageCaption(raw)) return null;
  const text = raw.replace(/\s+/g, ' ').trim();
  return text && text.length <= 120 ? text : null;
}
/** block id → how many pages print that line at an edge. Keyed by id, so `renderBlock` can only
 * mark the block that was actually counted. */
function pageStamps(pages: Map<number, PageInfo>): Map<string, number> {
  const pagesWithLine = new Map<string, number>();
  const textOf = new Map<string, string>();
  for (const {blocks} of pages.values()) {
    const onThisPage = new Map<string, string[]>();
    for (const b of [blocks[0], blocks[blocks.length - 1]]) {
      const text = b ? stampText(b) : null;
      if (!b || !text) continue;
      onThisPage.set(text, [...(onThisPage.get(text) ?? []), b.id]);
    }
    for (const [text, ids] of onThisPage) {
      pagesWithLine.set(text, (pagesWithLine.get(text) ?? 0) + 1);
      for (const id of ids) textOf.set(id, text);
    }
  }
  const out = new Map<string, number>();
  for (const [id, text] of textOf) {
    const count = pagesWithLine.get(text) ?? 0;
    if (count >= PAGE_STAMP_MIN_PAGES) out.set(id, count);
  }
  return out;
}

/** Department display name. The raw catalogue value always stays in `title`. */
function department(raw: string): string {
  const m = /^[A-Z][A-Z0-9&]{1,7}, (.+)$/.exec(raw);
  return m ? m[1]! : raw;
}
function longDate(value: string): string {
  if (/^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)?$/.test(value)) {
    const date = new Date(value);
    if (Number.isFinite(date.valueOf()) && date.toISOString().slice(0, 10) === value.slice(0, 10))
      return new Intl.DateTimeFormat('en-CA', {year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC'}).format(date);
  }
  return value;
}

/** ONE native disclosure for the whole record. Every distinct notice appears once. */
function recordNotices(a: RecordArtifact, pages: Map<number, PageInfo>): string {
  const texts = warningTexts(a.quality);
  const grouped = new Map<string, string[]>(NOTICE_GROUPS.map(([title]) => [title, []]));
  for (const t of texts) {
    const code = NOTICE_CODE.get(t);
    const title = code ? NOTICE_GROUPS.find(([, codes]) => codes.includes(code))![0] : 'How accurate the text is';
    grouped.get(title)!.push(t);
  }
  const withheld = [...pages.values()].filter(p => p.blocks.some(b => b.kind === 'unresolved'));
  const wholePages = withheld.filter(p => p.state !== 'text').length, partPages = withheld.length - wholePages;
  const notShown = grouped.get('Not shown here yet. See the PDF')!;
  if (withheld.length) notShown.unshift((wholePages ? `On ${plural(wholePages, 'page')}, none of the text is shown here. ` : '') +
    (partPages ? `On ${plural(partPages, 'page')}, part of the page is not shown here. ` : '') +
    'Each spot has a note, and the reason is listed under Notes and sources.');
  const groups = [...grouped].filter(([, items]) => items.length)
    .map(([title, items]) => `<section class="notice-group"><h2>${e(title)}</h2><ul>${items.map(t => `<li>${e(t)}</li>`).join('')}</ul></section>`).join('');

  const total = pageCount(pages);
  const redactedPages = [...pages.values()].filter(p => p.state === 'redacted').length;
  const redacted = redactedPages > 0 || a.quality.public_warning.includes('redaction_present');
  // Pages with a printed exemption code or an unconfirmed box: "may have redactions", never a claim.
  const maybe = [...pages.values()].filter(p => p.state !== 'redacted' && p.blocks.some(b => b.kind === 'unresolved' && b.content.reason === REDACTION_UNVERIFIED)).length;
  const headline = redactedPages && maybe ? `Parts are redacted on ${redactedPages} of ${plural(total, 'page')}, and ${maybe} more may have redactions. The text may have mistakes.`
    : redactedPages ? `Parts are redacted on ${redactedPages} of ${plural(total, 'page')}, and the text may have mistakes.`
    : maybe ? `${maybe} of ${plural(total, 'page')} may have redactions, and the text may have mistakes.`
    : redacted ? 'Parts are redacted, and the text may have mistakes.'
    : a.quality.public_warning.includes('exemption_cited') ? 'Some information was withheld, and the text may have mistakes.'
    : 'The text may have mistakes.';

  // Passage counts, not a share of pages.
  const text = a.blocks.filter(b => b.kind !== 'redaction' && b.kind !== 'unresolved');
  const by = (keys: string[]) => text.filter(b => keys.includes(b.quality.ocr_quality)).length;
  const known = ['embedded_exact', 'good_ocr', 'usable_ocr', 'weak_ocr', 'poor_ocr', 'unusable_ocr'];
  const rows: [string, string, number][] = [
    ['cov-file', 'Text from the PDF file', by(['embedded_exact'])],
    ['cov-good', 'Read automatically from a scan: good', by(['good_ocr'])],
    ['cov-usable', 'Read from a scan: mostly readable', by(['usable_ocr'])],
    ['cov-poor', 'Read from a scan: poor or unreadable', by(['weak_ocr', 'poor_ocr', 'unusable_ocr'])],
    ['cov-unrated', 'Reading quality not rated or mixed', text.filter(b => !known.includes(b.quality.ocr_quality)).length],
    ['cov-redacted', 'Redacted (blacked out)', a.blocks.filter(b => b.kind === 'redaction').length],
    ['cov-hidden', 'Not shown here (check the PDF)', a.blocks.filter(b => b.kind === 'unresolved').length],
  ];
  // An SVG, not flex spans: the Worker CSP (`style-src 'self'`) blocks style attributes, which
  // left every segment at its minimum width. Geometry attributes are not styles. A segment is
  // at least 1/250 of the bar so a single passage stays visible.
  const shown = rows.filter(r => r[2]);
  const floor = shown.reduce((s, r) => s + r[2], 0) / 250;
  let x = 0;
  const rects = shown.map(([c, , n]) => { const w = Math.max(n, floor); const r = `<rect class="${c}" x="${+x.toFixed(3)}" y="0" width="${+w.toFixed(3)}" height="1"/>`; x += w; return r; }).join('');
  const bar = rects && `<svg class="coverage-bar" viewBox="0 0 ${+x.toFixed(3)} 1" preserveAspectRatio="none" aria-hidden="true" focusable="false">${rects}</svg>`;
  const coverage = `<section class="notice-group coverage" aria-labelledby="coverage-title"><h2 id="coverage-title">How much of this record is readable here</h2>` +
    `<p class="hint">Counted in passages, the pieces of text we split each page into. A passage can be one line or a whole page, so this is not a share of pages.</p>` +
    bar +
    `<table><caption class="visually-hidden">Passages by reading quality</caption><thead><tr><th scope="col">Passage type</th><th scope="col" class="num">Passages</th></tr></thead><tbody>` +
    rows.map(([c, label, n]) => `<tr><th scope="row"><span class="swatch ${c}" aria-hidden="true"></span>${e(label)}</th><td class="num">${n}</td></tr>`).join('') +
    `</tbody><tfoot><tr><th scope="row">All passages</th><td class="num">${a.blocks.length}</td></tr></tfoot></table>` +
    `<p class="hint">Rating for the record as a whole:</p>${statusLine(a.quality)}</section>`;
  const count = texts.length + (withheld.length ? 1 : 0);
  return `<details class="record-notices" id="notices"><summary><span class="notices-summary"><strong>Before you use this copy: ${e(headline)}</strong>` +
    `<span>${count ? `${plural(count, 'note')} about this copy, and how much of it is readable here.` : 'How much of this copy is readable here.'}</span></span></summary>` +
    `<div class="notices-body">${groups}${coverage}</div></details>`;
}

function downloads(a: RecordArtifact): string {
  const id = e(encodeURIComponent(a.record_id));
  const items: string[] = [];
  if (a.official_pdf_url) items.push(`<li><a class="ext" href="${e(a.official_pdf_url)}">Original PDF (official)</a></li>`);
  items.push(`<li><a href="/records/${id}.txt" download>Plain text</a><span class="meta">.txt</span></li>`);
  items.push(`<li><a href="/records/${id}.json" download>Text with page and quality details</a><span class="meta">.json</span></li>`);
  if (a.provenance_ref) items.push(`<li><a href="${e(a.provenance_ref)}" download>Where each passage came from</a><span class="meta">.json</span></li>`);
  return `<section class="downloads ui" aria-labelledby="downloads-title"><h2 id="downloads-title">Download</h2><ul>${items.join('')}</ul>` +
    `<p class="hint"><a href="/methods">What these files contain</a></p></section>`;
}

/** Record citation from known metadata only. The viewing date is never filled in. */
function citation(a: RecordArtifact, m: PublicationMetadata): string {
  const parts = ['Nova Scotia.'];
  if (m.organization) parts.push(`${department(m.organization)}.`);
  parts.push(m.request_number ? `Freedom-of-information release ${m.request_number}.` : `Freedom-of-information release, record ${a.record_id}.`);
  if (m.published_date) parts.push(`Released ${longDate(m.published_date)}.`);
  const original = a.official_pdf_url ?? a.official_source_url;
  if (original) parts.push(`Official ${a.official_pdf_url ? 'PDF' : 'page'}: ${original}.`);
  parts.push(`Research copy: NS-FOI, /records/${a.record_id}, source version ${a.artifact_version.slice(0, 12)}.`);
  parts.push('Accessed [add the date you viewed it].');
  const sha = a.blocks[0]?.source.pdf_sha256;
  return `<details class="citation" id="cite"><summary>Cite this record</summary><p class="cite-text">${e(parts.join(' '))}</p>` +
    `<p class="hint ui">Quote from the original PDF. To cite one passage, use the ¶ link beside it. That link ends in #b- and a code, and opening it shows a citation with the PDF page.</p>` +
    `<details class="ui"><summary>Version details</summary><dl><dt>Record ID</dt><dd>${e(a.record_id)}</dd>` +
    (m.request_number ? `<dt>Request number</dt><dd>${e(m.request_number)}</dd>` : '') +
    `<dt>Text it was built from (source version)</dt><dd>${e(a.artifact_version)}</dd>` +
    `<dt>This copy (published version) and site release</dt><dd><a href="/api/records/${e(encodeURIComponent(a.record_id))}">Listed in the record details</a></dd>` +
    `<dt>Original PDF fingerprint (SHA-256)</dt><dd>${sha ? e(sha) : 'not recorded'}</dd></dl>` +
    `<p class="hint">The published version changes when we rebuild this page. The source version changes only when the text itself changes.</p></details></details>`;
}

function pageJump(pages: Map<number, PageInfo>): string {
  if (!pages.size) return '';
  const items = [...pages].map(([p, {state}]) => `<li><a href="#page-${p}" data-state="${state}" aria-label="Page ${p}${state === 'redacted' ? ', has redactions' : state === 'none' ? ', nothing shown' : ''}">${p}</a></li>`);
  return `<nav class="page-jump ui" id="pages" aria-label="Pages in this record"><details><summary>Go to a PDF page (${plural(pages.size, 'page')})</summary><ol>${items.join('')}</ol></details></nav>`;
}

/** Heavily redacted records (redactions on at least 20% of pages) get a page map. */
function pageMap(pages: Map<number, PageInfo>): string {
  const total = pageCount(pages);
  const redacted = [...pages.values()].filter(p => p.state === 'redacted').length;
  if (!total || redacted / total < 0.2) return '';
  const state = (p: number) => pages.get(p)?.state ?? 'none';
  const none = Array.from({length: total}, (_, i) => i + 1).filter(p => state(p) === 'none').length;
  const cells = Array.from({length: total}, (_, i) => i + 1).map(p => {
    const s = state(p), words = s === 'redacted' ? 'has redactions' : s === 'none' ? 'nothing shown' : 'text';
    return `<li><a href="#page-${p}" data-state="${s}" title="Page ${p}"><span class="visually-hidden">Page ${p}: ${words}</span></a></li>`;
  });
  return `<section class="page-map ui" aria-labelledby="page-map-title"><h2 id="page-map-title">Where the redactions are</h2>` +
    `<p class="hint">${redacted} of ${plural(total, 'page')} have at least one redaction.${none ? ` ${plural(none, 'page has', 'pages have')} nothing we could show.` : ''} Each square is one PDF page; select one to go to it.</p>` +
    `<ul class="legend"><li><span class="swatch swatch--redacted"></span>Has redactions</li><li><span class="swatch swatch--text"></span>Text only</li><li><span class="swatch swatch--none"></span>Nothing shown</li></ul>` +
    `<ol aria-label="Pages">${cells.join('')}</ol></section>`;
}

/** An uploaded original-scan image of one PDF page (served at /records/<id>/pages/<N>.avif). */
export interface PageScan {
  page: number; width: number; height: number;
  /** Optional (#152): open this page on the original scan rather than the text. */
  prefer_scan_default?: boolean;
  /** Optional (#152): a plain-language warning about this page's reading, shown in its status line. */
  quality_note?: string;
}
const PAGE_SCAN_KEYS = ['page', 'width', 'height', 'prefer_scan_default', 'quality_note'];
function pageScans(input: readonly PageScan[]): Map<number, PageScan> {
  if (!Array.isArray(input)) throw new Error('page scans must be an array');
  const out = new Map<number, PageScan>();
  for (const s of input) {
    if (!s || typeof s !== 'object' || Object.keys(s).some(k => !PAGE_SCAN_KEYS.includes(k)) ||
        ![s.page, s.width, s.height].every(n => Number.isInteger(n) && n > 0 && n <= 100000) || out.has(s.page) ||
        (s.prefer_scan_default !== undefined && typeof s.prefer_scan_default !== 'boolean') ||
        (s.quality_note !== undefined && (typeof s.quality_note !== 'string' || !s.quality_note.trim() || s.quality_note.length > 500)))
      throw new Error('page scans must be unique {page, width, height} positive integers with optional prefer_scan_default boolean and quality_note text');
    out.set(s.page, s);
  }
  return out;
}
interface Ctx { a: RecordArtifact; m: PublicationMetadata; recordLevel: string[]; residualPairs: Set<string>; textPages: Set<number>; scans: Map<number, PageScan>; stamps: Map<string, number> }
function pdfPage(a: RecordArtifact, page: number): string | null {
  if (!a.official_pdf_url) return null;
  const u = new URL(a.official_pdf_url); u.hash = `page=${page}`; return u.href;
}
/** Passage citation and provenance, revealed by CSS only for the linked (:target) passage. */
function passageCite(b: Block, c: Ctx): string {
  const page = b.source.page_number, pdf = pdfPage(c.a, page);
  const who = c.m.request_number || c.a.record_id;
  // Deep links can land on a weak passage far from the page-level notice, so the citation card
  // repeats the unverified-text label inside the passage itself (#177).
  const unverified = !RUN_KINDS.has(b.kind) && CAUTION.has(b.quality.ocr_quality)
    ? '<p class="passage-cite__unverified">Text not verified: read automatically from a scan. Check this passage in the PDF before quoting it.</p>' : '';
  return `<div class="passage-cite"><p><strong>This passage</strong> · PDF page ${page}</p>${unverified}` +
    `<p class="cite-text">${e(`${who}, PDF page ${page}. NS-FOI, /records/${c.a.record_id}#${b.id}`)}</p>` +
    (pdf ? `<p><a class="ext" href="${e(pdf)}">View PDF page ${page}</a></p>` : '') +
    `<details class="evidence"><summary>Where this text came from</summary><dl><dt>Page region</dt><dd>${e(b.source.region_id)}</dd>` +
    `<dt>PDF SHA-256</dt><dd>${e(b.source.pdf_sha256)}</dd><dt>Selector</dt><dd>${e(b.source.selector)}</dd>` +
    `<dt>Evidence</dt><dd>${e(b.evidence_refs.join(', '))}</dd>${b.source.bbox ? `<dt>Page box (0 to 1)</dt><dd>${e(b.source.bbox.join(', '))}</dd>` : ''}</dl></details></div>`;
}
async function renderBlock(b: Block, c: Ctx, showStatus: boolean, headingLevel?: number, pageOpts?: { unverifiedId?: string }): Promise<string> {
  const page = b.source.page_number;
  const local = warningTexts(b.quality).filter(t => !c.recordLevel.includes(t));
  const warnings = local.length ? `<ul class="warnings ui">${local.map(t => `<li class="warning">${e(t)}</li>`).join('')}</ul>` : '';
  const aliases = Object.entries(c.a.aliases).filter(([, target]) => target === b.id).map(([old]) => `<span id="${e(old)}" class="alias"></span>`).join('');
  const breakout = ['table', 'chart', 'diagram', 'image'].includes(b.kind) ? ' breakout' : '';
  // Printed page label (#177): this exact block, at a page edge, prints the same line on five or
  // more pages. The note states that and nothing more; the text stays as printed.
  const stampPages = RUN_KINDS.has(b.kind) ? undefined : c.stamps.get(b.id);
  // The weak-reading label is printed once per page (see renderPage), not on every block. A
  // weak passage under a common weak banner is associated with that notice by aria-describedby;
  // a passage that already shows its own status line does not also point at a banner.
  const describedBy = pageOpts?.unverifiedId && !RUN_KINDS.has(b.kind) && !stampPages && !isWholeVlmBlock(b) && CAUTION.has(b.quality.ocr_quality) && !showStatus
    ? ` aria-describedby="${e(pageOpts.unverifiedId)}"` : '';
  let body: string;
  if (b.kind === 'unresolved') {
    const pdf = pdfPage(c.a, page);
    const visible = b.content.visible_text ? `<p class="source-text">${e(b.content.visible_text)}</p>` : '';
    // The reason is listed once under Notes and sources; repeat it here only when it is not.
    const reason = c.residualPairs.has(`${b.id}\u0000${b.content.reason}`) ? '' : ` <span class="unresolved-reason">Recorded reason: “${e(b.content.reason)}”</span>`;
    const note = c.textPages.has(page) ? 'Part of this page is not shown here.' : 'The text of this page is not shown here.';
    body = `${visible}<p class="unresolved-note ui"><span>${note}</span>` +
      (pdf ? ` <a class="ext" href="${e(pdf)}" aria-label="Check PDF page ${page} for the part not shown">Check the PDF</a>` : ' <span>Check the original PDF.</span>') + `${reason}</p>`;
  } else body = await content(b, headingLevel);
  // A lone scan-printed page number ("Page 04 of 70") is styled quietly; its text is unchanged.
  const folio = /^<p class="source-text">\s*Page\s+\d{1,4}\s+of\s+\d{1,4}\s*<\/p>$/i.test(body) ? ' block--folio' : '';
  const vlmBlock = isWholeVlmBlock(b) ? ' block--vlm-note' : '';
  return `<section id="${b.id}" class="block block-${b.kind}${breakout}${folio}${vlmBlock}${stampPages ? ' block--stamp' : ''}" data-quality="${e(b.quality.ocr_quality)}"${describedBy}>${aliases}` +
    `<a class="block-link" href="#${b.id}" aria-label="Link to this passage, PDF page ${page}">¶</a>` +
    `${showStatus ? statusLine(b.quality) : ''}${stampPages ? `<p class="printed-stamp-note ui">The same line is printed at the edge of ${plural(stampPages, 'page')} of this PDF.</p>` : ''}` +
    `${warnings}${body}${passageCite(b, c)}</section>`;
}

const RUN_KINDS = new Set(['redaction', 'unresolved']);
function runSummary(page: number, run: Block[]): string {
  const redacted = run.filter(b => b.kind === 'redaction').length, hidden = run.length - redacted;
  const parts: string[] = [];
  if (redacted) parts.push(plural(redacted, 'redacted passage'));
  if (hidden) parts.push(plural(hidden, 'part') + ' not shown');
  return `Page ${page}: ${parts.join(', ')}`;
}
/** Zero-JS per-page view switch: native radios; CSS :has() shows the chosen panel. */
function viewToggle(page: number, cue: boolean, preferScan = false): string {
  const opt = (v: string, label: string, checked = false) =>
    `<label class="view-toggle__opt view-toggle__opt--${v}"><input type="radio" name="view-p${page}" value="${v}"${checked ? ' checked' : ''}><span>${label}</span></label>`;
  return `<fieldset class="view-toggle"><legend class="visually-hidden">Page ${page} view</legend>` +
    `${opt('text', 'Text', !preferScan)}${opt('scan', 'Original scan', preferScan)}${opt('both', 'Side by side')}</fieldset>` +
    (cue ? '<p class="scan-cue">Photos, form values or table columns may be missing from the text — check the original scan</p>' : '');
}
/** Record-level switch (#152): one choice for every page with a scan. "Each page" keeps
 * the per-page radios in charge; without :has() support those radios still work alone. */
function recordViewToggle(): string {
  const opt = (v: string, label: string, checked = false) =>
    `<label class="view-toggle__opt view-toggle__opt--${v}"><input type="radio" name="view-all" value="all-${v}"${checked ? ' checked' : ''}><span>${label}</span></label>`;
  return `<fieldset class="view-all"><legend class="view-all__label">All pages</legend><div class="view-toggle view-toggle--all">` +
    `${opt('page', 'Each page', true)}${opt('text', 'Text')}${opt('scan', 'Original scan')}${opt('both', 'Side by side')}</div></fieldset>`;
}
/** Pages whose text cannot carry the layout: visuals, forms, or low-confidence reading. */
/** Text under this many characters on a scanned page is usually labels without their values (forms, photo pages). */
const SPARSE_TEXT_CHARS = 600;
function scanCue(blocks: Block[], q: Quality): boolean {
  const textChars = blocks.filter(b => !RUN_KINDS.has(b.kind)).reduce((n, b) => n + JSON.stringify(b.content).length, 0);
  return blocks.some(b => b.kind === 'image' || b.kind === 'diagram' || b.kind === 'chart' || b.kind === 'table' || blockHasVlmImageNote(b)) ||
    textChars < SPARSE_TEXT_CHARS ||
    q.confidence_bucket === 'low' || CAUTION.has(q.ocr_quality) ||
    blocks.some(b => b.quality.public_warning.some(w => w === 'visual_check_needed' || w === 'layout_may_be_lost' || w === 'visual_layout_incomplete'));
}
/** Lazy scan image: inside an undisplayed panel it fetches nothing until the reader asks for it.
 * A wide (landscape) page is shown whole, scaled to the reader's width (#167): a forced minimum
 * width used to crop a 390px phone view to the left edge of the drawing, which read as a broken
 * scan. The full-size link is the way to see the detail; the whole page is always visible.
 * Includes a zero-JS accessible Rotate 90° control (#188) cycling 0° → 90° → 180° → 270°. */
function scanFigure(recordId: string, s: PageScan, occurrence = 1): string {
  const src = `/records/${encodeURIComponent(recordId)}/pages/${s.page}.avif`;
  const land = s.width > s.height ? ' page-scan--land' : '';
  const wide = s.width > s.height * 1.45 ? ' page-scan--wide' : '';
  const rotPrefix = occurrence > 1 ? `rot-p${s.page}-${occurrence}` : `rot-p${s.page}`;
  const caption = s.width > s.height
    ? `Original scan of PDF page ${s.page}. This is a wide page, so it is shown whole and small here: open the full-size scan, then zoom to read the detail.`
    : `Original scan of PDF page ${s.page}. Open the full-size scan to read small print, or rotate 90° if sideways.`;
  const rotateControl = `<div class="scan-rotate" role="group" aria-label="Rotate scan of PDF page ${s.page}">` +
    `<input class="scan-rotate__in" type="radio" name="${rotPrefix}" id="${rotPrefix}-0" value="0" checked aria-label="Scan upright (0°)">` +
    `<input class="scan-rotate__in" type="radio" name="${rotPrefix}" id="${rotPrefix}-90" value="90" aria-label="Scan rotated 90° clockwise">` +
    `<input class="scan-rotate__in" type="radio" name="${rotPrefix}" id="${rotPrefix}-180" value="180" aria-label="Scan rotated 180°">` +
    `<input class="scan-rotate__in" type="radio" name="${rotPrefix}" id="${rotPrefix}-270" value="270" aria-label="Scan rotated 270° clockwise">` +
    `<label class="scan-rotate__btn scan-rotate__to-90" for="${rotPrefix}-90" title="Rotate scan 90° clockwise"><span aria-hidden="true">↻</span> Rotate 90°</label>` +
    `<label class="scan-rotate__btn scan-rotate__to-180" for="${rotPrefix}-180" title="Rotate scan 90° clockwise (currently 90°)"><span aria-hidden="true">↻</span> Rotate 90° <span class="scan-rotate__deg">(90°)</span></label>` +
    `<label class="scan-rotate__btn scan-rotate__to-270" for="${rotPrefix}-270" title="Rotate scan 90° clockwise (currently 180°)"><span aria-hidden="true">↻</span> Rotate 90° <span class="scan-rotate__deg">(180°)</span></label>` +
    `<label class="scan-rotate__btn scan-rotate__to-0" for="${rotPrefix}-0" title="Reset scan rotation (currently 270°)"><span aria-hidden="true">↻</span> Rotate 90° <span class="scan-rotate__deg">(270°)</span></label>` +
    `</div>`;
  return `<figure class="page-scan${land}${wide}"><div class="page-scan__bar ui"><a class="page-scan__open" href="${e(src)}">Open the full-size scan (page ${s.page}) ↗</a>${rotateControl}</div>` +
    `<a class="page-scan__zoom" href="${e(src)}" tabindex="-1" aria-hidden="true">` +
    `<img src="${e(src)}" width="${s.width}" height="${s.height}" loading="lazy" decoding="async" alt=""></a>` +
    `<figcaption class="ui">${caption}</figcaption></figure>`;
}
/** Strip the flattened-table sentence from a page scan's quality note when the page actually
 * rendered structured HTML tables, keeping every other sentence intact (#188). */
const FLATTENED_TABLE_SENTENCE = /Table\s+or\s+multi-column\s+layout\s+was\s+flattened;\s*rows\s+and\s+columns\s+may\s+be\s+mixed\s+up\.?/gi;
function qualityNoteForPage(note: string | undefined, hasStructuredTable: boolean): string | undefined {
  const trimmed = note?.trim();
  if (!trimmed) return undefined;
  if (!hasStructuredTable) return trimmed;
  const cleaned = trimmed.replace(FLATTENED_TABLE_SENTENCE, ' ').replace(/[ \t]{2,}/g, ' ').trim();
  return cleaned || undefined;
}
async function renderPage(page: number, blocks: Block[], c: Ctx, anchor: boolean, occurrence = 1): Promise<string> {
  const texty = blocks.filter(b => !RUN_KINDS.has(b.kind));
  const pool = texty.length ? texty : blocks;
  const counts = new Map<string, number>();
  for (const b of pool) counts.set(qualityKey(b.quality), (counts.get(qualityKey(b.quality)) ?? 0) + 1);
  const common = [...counts].sort((x, y) => y[1] - x[1])[0]![0];
  const commonQ = pool.find(b => qualityKey(b.quality) === common)!.quality;
  const pdf = pdfPage(c.a, page);
  const briefing = isBriefingNotePage(blocks);
  // A page with only redacted/not-shown passages has no reading to rate.
  const stub = texty.length ? '' : ' pdf-page--stub';
  const scan = c.scans.get(page);
  const hasStructuredTable = blocks.some(b => b.kind === 'table');
  const qualityNote = qualityNoteForPage(scan?.quality_note, hasStructuredTable);
  // One concise unverified-text banner per page whose common reading is weak (never repeated
  // above every block, folio or collapsed VLM note).
  const hasCommonWeakBlocks = CAUTION.has(commonQ.ocr_quality) && blocks.some(b =>
    !RUN_KINDS.has(b.kind) && !c.stamps.get(b.id) && !isWholeVlmBlock(b) &&
    CAUTION.has(b.quality.ocr_quality) && qualityKey(b.quality) === common);
  const unverifiedId = hasCommonWeakBlocks
    ? (occurrence > 1 ? `p${page}-${occurrence}-unverified` : `p${page}-unverified`)
    : undefined;
  // One flattened-table note per page, and never when the page rendered a real HTML table.
  const hasFlattenedTableProse = !hasStructuredTable && blocks.some(b =>
    b.kind === 'paragraph' && b.quality.public_warning.includes('flattened_table') &&
    !isWholeVlmBlock(b) && !c.stamps.get(b.id) &&
    !/^\s*(?:Page\s+)?\d{1,4}(?:\s+of\s+\d{1,4})?\s*$/i.test(b.content.text));
  const pageNotes =
    (unverifiedId ? `<p id="${unverifiedId}" class="page-unverified ui" role="note">Text not verified: read automatically from a scan. Check this page in the PDF before quoting it.</p>` : '') +
    (hasFlattenedTableProse ? '<p class="flattened-table-note ui">A table on this page was flattened into these lines. The printed column labels are one of the lines, not a checked header row.</p>' : '');
  const out = [`<section class="pdf-page${briefing ? ' pdf-page--briefing' : ''}${stub}${scan ? ' has-scan' : ''}"${anchor ? ` id="page-${page}"` : ''} aria-label="PDF page ${page}"><header class="page-head ui"><div class="page-head__row"><h3>PDF page ${page}</h3>` +
    `${briefing ? '<span class="doc-kind-badge">Briefing note</span>' : ''}` +
    `<span class="page-head__links"><a href="#pages">All pages</a>${pdf ? `<a class="ext" href="${e(pdf)}" aria-label="View page ${page} in the PDF">PDF</a>` : ''}</span></div>` +
    `${scan ? viewToggle(page, scanCue(blocks, commonQ), scan.prefer_scan_default === true) : ''}` +
    `${texty.length || qualityNote ? statusLine(commonQ, qualityNote) : ''}</header>`];
  if (scan) out.push(`<div class="page-views"><div class="page-text">${pageNotes}`);
  else if (pageNotes) out.push(pageNotes);
  // The running heading level for this page starts at its own card (h3).
  const heads = { last: 3 };
  for (let i = 0; i < blocks.length;) {
    const b = blocks[i]!;
    if (RUN_KINDS.has(b.kind)) {
      let j = i;
      while (j < blocks.length && RUN_KINDS.has(blocks[j]!.kind)) j++;
      if (j - i >= 3) {
        const run = blocks.slice(i, j), summary = e(runSummary(page, run));
        const items = await Promise.all(run.map(x => renderBlock(x, c, false)));
        out.push(`<div class="block-run" role="group" aria-label="${summary}"><p class="run-summary ui" aria-hidden="true">${summary}</p><div class="run-items">${items.join('')}</div></div>`);
        i = j; continue;
      }
    }
    const headLevel = b.kind === 'heading' && !isVlmImageCaption(b.content.text) ? nextHeadingLevel(b.content.level, heads) : undefined;
    out.push(await renderBlock(b, c, !RUN_KINDS.has(b.kind) && qualityKey(b.quality) !== common, headLevel, unverifiedId ? {unverifiedId} : undefined));
    // A diagram closes with its own h4 Nodes/Connections lists, so the running level is 4 after it.
    if (b.kind === 'diagram') heads.last = 4;
    i++;
  }
  if (scan) out.push(`</div>${scanFigure(c.a.record_id, scan, occurrence)}</div>`);
  out.push('</section>');
  return out.join('');
}

/** Notes footer: everything this copy could not show, grouped by exact reason. */
const PLAIN_REASONS: Record<string, string> = {
  'Source content is unavailable pending visibility verification.': 'Parts not shown because we could not confirm what is visible in the PDF',
  'A source-bound image crop is pending.': 'A picture from the PDF is not included yet',
};
function recordNotes(a: RecordArtifact): string {
  const page = new Map(a.blocks.map(b => [b.id, b.source.page_number]));
  const groups = new Map<string, {located: string[]; unlocated: number}>();
  for (const r of a.residuals) {
    const g = groups.get(r.reason) ?? {located: [], unlocated: 0};
    if (r.block_id && page.has(r.block_id)) g.located.push(r.block_id); else g.unlocated++;
    groups.set(r.reason, g);
  }
  const items = [...groups].sort((x, y) => (y[1].located.length + y[1].unlocated) - (x[1].located.length + x[1].unlocated)).map(([reason, g]) => {
    const n = g.located.length + g.unlocated;
    const links = g.located.map(id => `<li><a href="#${e(id)}" aria-label="Page ${page.get(id)}">p.${page.get(id)}</a></li>`).join('');
    const unlinked = g.unlocated ? `<p class="hint">${g.unlocated} of these ${g.unlocated === 1 ? 'is' : 'are'} not linked to a page.</p>` : '';
    return `<details class="residual-group"><summary>${e(PLAIN_REASONS[reason] ?? reason)}: ${plural(n, 'place')}</summary>` +
      `<p class="hint">Recorded reason: “${e(reason)}”</p>${unlinked}${links ? `<ol>${links}</ol>` : ''}</details>`;
  }).join('');
  return `<footer class="record-notes" id="record-notes"><h2>Notes and sources</h2>` +
    (a.blocks.length ? '' : '<p>The text of this record is not shown here yet. Use the original PDF. The record stays listed.</p>') +
    (items ? `<p>Everything this copy could not show, grouped by reason. Select a page to go to the spot.</p>${items}` : '<p>No parts of this copy are recorded as missing.</p>') +
    `<p class="report-issue"><a href="/feedback?page=${encodeURIComponent(`/records/${a.record_id}`)}">Report an issue on this page</a></p>` +
    `<p class="version">Source version <code>${e(a.artifact_version)}</code></p></footer>`;
}

type SiteNav = 'search' | 'browse' | 'datasets';
/** The same one-row site shell the Worker's catalogue routes use: brand, links, theme switch,
 * and on phones (#167) the same zero-JS "Menu" disclosure, so a record page's title sits under
 * the header instead of a screenful of stacked links. Mirrors siteHeader() in
 * foipop-public-worker/src/index.ts — keep the two in step. */
function siteHeaderHTML(current: SiteNav, returnPath: string): string {
  const next = encodeURIComponent(returnPath);
  const link = (href: string, label: string, key: SiteNav) => `<a href="${href}"${key === current ? ' aria-current="page"' : ''}>${label}</a>`;
  const themeSwitch = `<nav class="theme-switch" aria-label="Colour theme">` +
    `<a href="/theme?mode=light&amp;next=${next}">Light</a><a href="/theme?mode=dark&amp;next=${next}">Dark</a><a href="/theme?mode=auto&amp;next=${next}" aria-current="true">Auto</a></nav>`;
  const nav = link('/', 'Search', 'search') + link('/records', 'Browse', 'browse') + link('/datasets', 'Datasets', 'datasets') +
    '<a href="/visuals">Visuals</a><a href="/transparency">Transparency</a><a href="/methods">About this site</a>';
  return `<header class="site-header ui"><div class="wrap"><a class="brand" href="/">NS-FOI <small>Nova Scotia FOI releases</small></a>` +
    `<nav class="site-nav" aria-label="Site">${nav}</nav>${themeSwitch}` +
    `<details class="nav-menu"><summary>Menu</summary><div class="nav-menu__panel">` +
    `<nav class="site-nav site-nav--menu" aria-label="Site menu">${nav}</nav>${themeSwitch}</div></details></div>` +
    '<div class="wrap site-header__search"><form class="search-form search-form--compact" role="search" action="/records" method="get"><label class="visually-hidden" for="site-q">Search all records</label>' +
    '<div class="search-row"><input id="site-q" type="search" name="q" maxlength="200" autocomplete="off" placeholder="Search records"><button type="submit">Search</button></div></form></div></header>';
}
const SITE_FOOTER = '<footer class="site-footer ui"><div class="wrap"><p><strong>NS-FOI is a research copy, not the official government source.</strong> Every record links to the original PDF published by the Province of Nova Scotia. Check the original before you rely on or quote any text.</p>' +
  '<p><a href="/methods">How this site works</a> · <a href="/datasets">Download data tables</a></p>' +
  // Footer credit v2 (#120): mirror of foipop-public-worker/src/index.ts CREDIT_HTML — keep in sync.
  '<div class="tmc-credit"><span class="tmc-credit__label">Created by</span><details class="tmc-credit__redact"><summary class="tmc-credit__toggle"><span class="tmc-credit__closed"><span class="tmc-credit__bar" aria-hidden="true"><span class="tmc-credit__ink">TMC Solutions</span><span class="tmc-credit__code">s.20(1)</span></span><span class="visually-hidden">Redacted under section 20(1).</span><span class="tmc-credit__hint">Click to unredact</span></span><span class="tmc-credit__hint tmc-credit__hide">Hide</span></summary><div class="tmc-credit__reveal"><a class="tmc-credit__logo" href="https://example.org/" rel="noopener"><img class="tmc-credit__img tmc-credit__img--light" src="/assets/tmc-stacked.svg" alt="TMC Solutions — visit example.org" width="82" height="48" decoding="async"><img class="tmc-credit__img tmc-credit__img--dark" src="/assets/tmc-stacked-dark.svg" alt="TMC Solutions — visit example.org" width="82" height="48" decoding="async"></a><a class="tmc-credit__contact" href="https://example.org/#contact" rel="noopener">Contact Tom</a></div></details></div></div></footer>';

/** Public entry validates unknown JSON at runtime, even for typed callers.
 * Catalog metadata must already be approved by the caller; it is never inferred from source prose.
 */
/** One admitted dataset embedded in its record page, with the manifest entry that serves its files. */
export interface RecordDataset { dataset: unknown; export?: DatasetExport }

/** Semantic neighbour release shown in the "Related releases" strip at the bottom of a record. */
export interface RelatedRelease {
  asset_id: string;
  request_number?: string;
  department?: string;
  title?: string;
  score?: number;
  /** Optional: the neighbour's source PDF fingerprint, when the exporter has it (#177). */
  pdf_sha256?: string;
}

/** Why a related release is also a copy of this record, from the fields it actually carries (#177).
 * Byte-identical copies of one release stay separate records; saying why is the fix. */
function copyNote(it: RelatedRelease, current: { request_number?: string; pdf_sha256?: string }): string {
  const sameRequest = Boolean(current.request_number && it.request_number && it.request_number.trim() === current.request_number.trim());
  const samePdf = Boolean(current.pdf_sha256 && it.pdf_sha256 && it.pdf_sha256 === current.pdf_sha256);
  if (sameRequest && samePdf) return 'Filed under this request number, and the same PDF file.';
  if (samePdf) return 'Another copy of this release: the same PDF file.';
  // A shared request number alone is not proof of a copy: a request can release several documents.
  if (sameRequest) return 'Also filed under this request number: a separate record.';
  return '';
}
function renderRelatedReleases(items: RelatedRelease[], current: { request_number?: string; pdf_sha256?: string } = {}): string {
  const valid = items.filter(it => it && typeof it.asset_id === 'string' && /^[a-z0-9][a-z0-9-]{0,63}$/.test(it.asset_id)).slice(0, 6);
  if (!valid.length) return '';
  const cards = valid.map(it => {
    const dept = it.department ? department(it.department) : '';
    const req = it.request_number?.trim() || '';
    const meta = [dept, req].filter(Boolean).join(' · ');
    const label = (it.title && it.title.trim() && it.title.trim() !== req)
      ? it.title.trim()
      : (req ? `Request ${req}` : `Record ${it.asset_id}`);
    const href = `/records/${encodeURIComponent(it.asset_id)}`;
    const copy = copyNote(it, current);
    return `<li class="related-card">${meta ? `<span class="related-card__meta">${e(meta)}</span>` : ''}<a class="related-card__link" href="${e(href)}">${e(label)}</a>${copy ? `<span class="related-card__copy">${e(copy)}</span>` : ''}</li>`;
  }).join('');
  return `<section class="related-releases ui" id="related-releases" aria-labelledby="related-title">` +
    `<h2 id="related-title">Related releases</h2>` +
    `<p class="hint">Other Nova Scotia FOI releases with similar topics and wording.</p>` +
    `<ol class="related-grid">${cards}</ol></section>`;
}

/** Rows shown in a record page's table card. The full table is on the table's own page. */
export const PREVIEW_ROWS = 5;

/** A preview cell. A not-verified slot keeps its words and page ("not verified — see PDF p.N")
 * but not its per-cell PDF link and reason: the card links the PDF page, and the table page
 * links every cell. Never a value, 0 or a blank. */
function previewCellBody(c: DatasetCell, page: number | null): string {
  if (c.verification !== 'verified') {
    const redacted = c.state === 'redacted' ? '<span class="redaction-inline">[Redacted]</span> ' : '';
    return `${redacted}<span class="cell-residual">${page ? `not verified — see PDF p.${page}` : 'not verified — check the PDF'}</span>`;
  }
  return c.raw === '' ? '<span class="cell-blank">blank</span>' : e(c.raw);
}

/** A short, light preview: the heading band plus the first data rows, with the same cell
 * states as the full table (a cell that is not verified still shows no value). No cell ids,
 * no evidence column: those live on the table page, which is the citable copy. */
function datasetPreview(L: DatasetLayout, title: string): string {
  const shown = Math.min(PREVIEW_ROWS, L.dataRows), last = L.headerRows + shown;
  const cell = (v: DatasetCell, limit: number) => {
    const tag = v.role === 'data' ? 'td' : 'th';
    const scope = v.role === 'row_header' ? 'row' : v.role === 'column_header' ? 'col' : '';
    const name = v.verification !== 'verified' && v.role !== 'data'
      ? ` aria-label="${v.role === 'column_header' ? `Column ${v.column + 1}` : L.rowName(v.row)} (heading not checked)"` : '';
    const num = v.verification === 'verified' && v.role === 'data' && v.value !== null ? ' class="num"' : '';
    return `<${tag}${num}${spans(v, limit - v.row)} data-verification="${v.verification}"${v.state === 'present' ? '' : ` data-value-state="${v.state}"`}${scope ? ` scope="${scope}"` : ''}${name}>` +
      `${rowKindTag(L, v)}${previewCellBody(v, L.page(v))}${v.unit && v.verification === 'verified' ? ` <span class="unit">${e(v.unit)}</span>` : ''}</${tag}>`;
  };
  const row = (r: number, limit: number) => `<tr${rowKindAttrs(L, r)}>${(L.rows.get(r) || []).map(v => cell(v, limit)).join('')}</tr>`;
  const head = L.headerRows ? `<thead>${Array.from({length: L.headerRows}, (_, r) => row(r, L.headerRows)).join('')}</thead>` : '';
  const body = Array.from({length: shown}, (_, i) => row(L.headerRows + i, last)).join('');
  if (!shown) return '';
  const caption = shown === L.dataRows ? `All ${plural(shown, 'row')}` : `First ${shown} of ${L.dataRows} rows`;
  return `<div class="wide-scroll table-preview" tabindex="0" role="region" aria-label="${e(`${caption} of ${title}. Scroll sideways to see every column.`)}">` +
    `<table class="data-table"><caption>${e(caption)}</caption>${head}<tbody>${body}</tbody></table></div>`;
}

/** One table on its record page: a summary card that links to the table's own page. */
function datasetCard(d: TableDataset, x: DatasetExport, page: string, title: string, hid: string): string {
  const L = datasetLayout(d), links = datasetDownloadLinks(d, {datasetExport: x});
  const tools = [`<a class="open-table" href="${e(page)}">Open the full table (${plural(L.dataRows, 'row')})<span class="visually-hidden">: ${e(title)}</span></a>`];
  for (const f of ['long_csv', 'wide_csv', 'json'] as const) if (links?.[f]) tools.push(`<a href="${e(links[f]!)}" download>${e(DOWNLOAD_LABELS[f])}</a>`);
  const first = L.pages[0], firstLink = first !== undefined ? pdfPageLink(L.pdf, first) : null;
  if (firstLink) tools.push(`<a class="ext" href="${e(firstLink)}">View on PDF page ${first}</a>`);
  return `<section class="record-dataset dataset-card" id="${e(hid)}" aria-labelledby="${e(hid)}-title">` +
    `<h3 id="${e(hid)}-title">${e(title)}</h3>${datasetStatus(L)}${datasetCaption(L)}${datasetSource(L)}${datasetTotals(L)}${datasetPreview(L, title)}` +
    `<div class="table-tools ui">${tools.join('')}</div></section>`;
}

/** The record's admitted table datasets, each rendered from its public document. A dataset
 * with its own page (export format `html`) gets a summary card; one without keeps the full
 * table in place, so nothing is lost. A dataset that names another record is a build error,
 * never a silent drop. */
function recordDatasets(a: RecordArtifact, items: RecordDataset[]): string {
  if (!items.length) return '';
  const seen = new Set<string>();
  for (const item of items) validateTableDataset(item.dataset);
  // Shown in PDF page order (the manifest orders by dataset_id, which is not a reading order).
  const firstPage = (item: RecordDataset) => datasetPages(item.dataset as TableDataset).data[0]!;
  const ordered = [...items].sort((x, y) => firstPage(x) - firstPage(y) ||
    ((x.dataset as TableDataset).dataset_id < (y.dataset as TableDataset).dataset_id ? -1 : 1));
  const sections = ordered.map(item => {
    const d = item.dataset as TableDataset;
    if (d.record_id !== a.record_id) throw new Error('dataset belongs to another record');
    if (seen.has(d.dataset_id)) throw new Error('duplicate dataset in one record');
    seen.add(d.dataset_id);
    const title = tableName(d).name;
    const hid = `table-${d.dataset_id}`;
    const page = datasetPageLink(d, item.export);
    if (page) return datasetCard(d, item.export!, page, title, hid);
    return `<section class="dataset record-dataset" id="${e(hid)}" aria-labelledby="${e(hid)}-title">` +
      `<h3 id="${e(hid)}-title">${e(title)}</h3>` +
      renderDatasetSection(d, item.export ? {datasetExport: item.export, nested: true} : {nested: true}) + '</section>';
  });
  return `<section class="record-tables" id="tables" aria-labelledby="tables-title"><div class="document-head ui">` +
    `<h2 id="tables-title">${items.length === 1 ? 'Data table' : 'Data tables'} from this record</h2>` +
    `<p>Copied cell by cell from the PDF. A cell we could not check says “not verified” and gives its PDF page instead of a value.</p></div>` +
    `${sections.join('')}</section>`;
}

/** One header line that says which tables this copy has as rows and columns, with a jump link.
 * Without a typed table block, any other table is in the document text as plain lines; the line
 * says so, so a reader does not take flattened numbers for a checked table. */
function tablesNote(count: number, typedBlocks: boolean): string {
  const plain = typedBlocks ? '' : `${count ? 'Any other table' : 'Any table'} in the PDF shows up in the document text below as plain lines, without its columns.`;
  if (!count) return plain ? `<p class="record-has-tables ui">No data tables were taken from this record. ${plain}</p>` : '';
  return `<p class="record-has-tables ui">${count === 1 ? 'This record has a data table.' : `This record has ${count} data tables.`} ` +
    `${plain ? `${plain} ` : ''}<a href="#tables">${count === 1 ? 'Go to the table' : 'Go to the tables'}</a></p>`;
}

/** Whether a heading repeats the catalogue wording (whitespace, case and outer quotes ignored). */
function sameWording(x: string, y: string): boolean {
  const n = (v: string) => v.normalize('NFKC').replace(/[\u201c\u201d"\s]+/g, ' ').trim().replace(/[.\s]+$/, '').toLowerCase();
  return n(x) === n(y);
}
/** A scraped list-page artefact, not part of the catalogue title: the government site prints
 * "… download file." after every link, and the scraper kept it. Drop that tail only; the rest of
 * the title is left exactly as the catalogue prints it (never reworded, never shortened). */
function withoutScrapeTail(title: string): string {
  return title.replace(/[\s|·:–—-]+download (?:the )?file\.?\s*$/i, '').trim() || title;
}
export async function renderRecord(input: unknown, stylesheetURL = '/assets/record-artifact.css', publicationMetadata: PublicationMetadata = {}, datasets: RecordDataset[] = [], relatedReleases: RelatedRelease[] = [], scans: readonly PageScan[] = []): Promise<string> {
  validateArtifact(input); safeURL(stylesheetURL, true);
  const a = input, m = metadata(publicationMetadata);
  const tables = recordDatasets(a, datasets);
  const cleanTitle = m.title ? withoutScrapeTail(m.title) : '';
  const heading = cleanTitle && cleanTitle !== m.request_number ? cleanTitle : m.request_number ? `Request ${m.request_number}` : cleanTitle || `Record ${a.record_id}`;
  const pages = pagesOf(a);
  const ctx: Ctx = {a, m, recordLevel: warningTexts(a.quality), residualPairs: new Set(a.residuals.map(r => `${r.block_id}\u0000${r.reason}`)),
    textPages: new Set(a.blocks.filter(b => !RUN_KINDS.has(b.kind)).map(b => b.source.page_number)), scans: pageScans(scans), stamps: pageStamps(pages)};
  const facts: string[] = [];
  if (m.organization) facts.push(`<div><dt>Department</dt><dd title="${e(m.organization)}">${e(department(m.organization))}</dd></div>`);
  if (m.published_date) facts.push(`<div><dt>Released</dt><dd>${publishedDate(m.published_date)}</dd></div>`);
  if (pages.size) facts.push(`<div><dt>Pages</dt><dd>${pageCount(pages)}</dd></div>`);
  if (m.request_number) facts.push(`<div><dt>Request number</dt><dd>${e(m.request_number)}</dd></div>`);
  const sources: string[] = [];
  if (a.official_pdf_url) sources.push(`<a class="original-pdf ext" href="${e(a.official_pdf_url)}">Original PDF</a>`);
  if (a.official_source_url) sources.push(`<a class="ext" href="${e(a.official_source_url)}">Government page for this record</a>`);
  if (!sources.length) sources.push('<span>No official link is recorded for this record.</span>');
  const header = `<header class="record-header"><nav class="crumbs ui" aria-label="Breadcrumb"><a href="/records">All records</a></nav>` +
    `<p class="eyebrow">Freedom-of-information release${m.organization ? ` · <span title="${e(m.organization)}">${e(department(m.organization))}</span>` : ''}</p>` +
    `<h1 id="record-title">${e(heading)}</h1>` +
    (m.request_description && sameWording(m.request_description, heading) ? ''
      : m.request_description
      ? `<blockquote class="request-quote"><p>“${e(m.request_description)}”</p><footer>What was requested, as worded in the government catalogue</footer></blockquote>`
      : '<p class="hint">The government catalogue description of this request is not available in this copy yet.</p>') +
    (facts.length ? `<dl class="record-facts">${facts.join('')}</dl>` : '') +
    `<div class="source-links ui">${sources.join('')}${a.blocks.length ? '<a class="jump-to-text" href="#document-text">Read the document ↓</a>' : ''}</div>${tablesNote(datasets.length, a.blocks.some(b => b.kind === 'table'))}` +
    '<p class="source-guidance">This is a copy for searching and reading. The original PDF is the official version. Check it before you quote.</p>' +
    `${recordNotices(a, pages)}${exemptionGuide(a)}</header>`;
  const body: string[] = [];
  const seen = new Map<number, number>();
  // Blocks keep document order; a page that reappears later keeps its first anchor.
  for (let i = 0; i < a.blocks.length;) {
    const page = a.blocks[i]!.source.page_number;
    let j = i;
    while (j < a.blocks.length && a.blocks[j]!.source.page_number === page) j++;
    const occurrence = (seen.get(page) ?? 0) + 1;
    seen.set(page, occurrence);
    body.push(await renderPage(page, a.blocks.slice(i, j), ctx, occurrence === 1, occurrence));
    i = j;
  }
  return maskEmails(`<!doctype html><html lang="en-CA"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">` +
    `<title>${e(heading)} | NS-FOI</title><link rel="stylesheet" href="${e(stylesheetURL)}"></head><body>` +
    `<a class="skip" href="#document-text">Skip to document text</a>${siteHeaderHTML('browse', `/records/${a.record_id}`)}<main id="main">` +
    `<article id="record" class="record" aria-labelledby="record-title">${header}${pageJump(pages)}` +
    `<div class="document" id="document-text" tabindex="-1"><div class="document-head ui"><h2>Document text</h2>` +
    `<p>Shown one PDF page at a time. Text is transcribed from the source; other readings are marked. ${EMAIL_MASK_NOTE} Line breaks and spacing may differ from the PDF. Select ¶ to link to a passage.</p>${ctx.scans.size ? recordViewToggle() : ''}</div>` +
    `${body.join('') || '<p>No text is shown here yet. Use the original PDF.</p>'}</div>` +
    // Page map, downloads/citation and data tables follow the text so reading starts on screen 1.
    `${pageMap(pages)}<div class="get-and-cite">${downloads(a)}${citation(a, m)}</div>${tables}` +
    `${renderRelatedReleases(relatedReleases, {request_number: m.request_number, pdf_sha256: a.blocks[0]?.source.pdf_sha256})}${recordNotes(a)}<p class="back-to-top ui"><a href="#record-title">↑ Top of record</a></p></article></main>${SITE_FOOTER}</body></html>\n`);
}

/** Public renderers apply the #131 email mask; internal callers use the unmasked forms and the page masks once. */
export function renderTable(c: Table, id: string): string { return maskEmails(renderTableUnmasked(c, id)); }
export function renderDatasetSection(input: unknown, options: DatasetRenderOptions = {}): string { return maskEmails(renderDatasetSectionUnmasked(input, options)); }
export function renderTableDataset(input: unknown, options: DatasetRenderOptions = {}): string { return maskEmails(renderTableDatasetUnmasked(input, options)); }
