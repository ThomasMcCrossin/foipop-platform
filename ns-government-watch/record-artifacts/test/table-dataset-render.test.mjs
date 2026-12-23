// WP5 renderer: foipop.table-dataset/v1 -> semantic table, residual slots, coverage,
// per-cell evidence. Acceptance: no-JS, keyboard, narrow screen, print, forced colours;
// a residual slot never renders as 0 or blank; rendered values equal the dataset strings
// (so any CSV built from the same document agrees); no chart is drawn from non-verified data.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { DOMParser } from '@xmldom/xmldom';
import { renderTableDataset, renderDatasetSection, datasetDownloadLinks, datasetPageLink, pageRanges, renderRecord, PREVIEW_ROWS } from '../dist/render.js';
import { sealTableDataset, datasetId, validateTableDataset } from '../dist/validate.js';
import { assertPlottedVerified, plottableDecimal } from '../dist/quantity.js';
import { datasetPlotValues, datasetChartHold } from '../dist/graphics.js';

const load = name => JSON.parse(readFileSync(new URL(`../fixtures/${name}`, import.meta.url)));
const DATASET = load('table-dataset.json');           // WP0 fixture
const PILOT = load('table-dataset-pilot.json');       // real kv4g-wyi2:4 pilot, de-hosted
const doc = html => new DOMParser().parseFromString(html.startsWith('<!doctype') ? html : `<html><body>${html}</body></html>`, 'text/html');
const tags = (node, tag) => Array.from(node.getElementsByTagName(tag));
const cls = (node, name) => (node.getAttribute('class') || '').split(' ').includes(name);
const idIn = (parsed, id) => tags(parsed, '*').find(n => n.getAttribute('id') === id);
const cellEl = (parsed, d, cell) => idIn(parsed, `${d.dataset_id}-${cell.id}`);
/** The cell's displayed value. */
const cellValue = (parsed, d, cell) => tags(cellEl(parsed, d, cell), 'span').find(s => cls(s, 'cell-value'));

const witness = (ancestry, read) => ({ancestry, tool: {name: 'tool', version: '1'}, read, receipt_sha256: 'a'.repeat(64)});
/** One fully verified 1x1 dataset, resealed. */
function tiny(mutate = () => {}) {
  const d = {
    schema: 'foipop.table-dataset/v1', dataset_id: datasetId('synthetic-render', 'c'.repeat(64), 3, 'native-table:0'),
    revision: '', record_id: 'synthetic-render', block_id: null, official_source_url: 'https://example.org/source',
    official_pdf_url: 'https://example.org/a.pdf', title: 'Tiny table',
    parts: [{id: 'part-0', pdf_sha256: 'c'.repeat(64), page_number: 3, bbox: [0.1, 0.1, 0.5, 0.2],
      transform: {mediabox: [0, 0, 600, 800], cropbox: [0, 0, 600, 800], rotation: 0, raster_sha256: 'd'.repeat(64), raster_width: 2550, raster_height: 3300}}],
    row_count: 1, column_count: 1,
    cells: [{id: 'cell-0', part: 'part-0', row: 0, column: 0, rowspan: 1, colspan: 1, role: 'data', headers: [], unit: '',
      source_bbox: [0.1, 0.1, 0.5, 0.2], raw: '7.0', value: '7.0', state: 'present', basis: 'printed',
      verification: 'verified', reason: null, witnesses: [witness('pdf_text_layer', '7.0'), witness('raster_ocr', '7.0')]}],
    notes: [], coverage: {total: 1, verified: 1, unverified: 0, residual: 0},
  };
  mutate(d);
  return sealTableDataset(d);
}

const text = node => node.textContent.replace(/\s+/g, ' ').trim();
const byClass = (parsed, tag, name) => tags(parsed, tag).filter(n => cls(n, name));
const EXPORT = d => ({dataset_id: d.dataset_id, revision: d.revision, formats: {json: {}, long_csv: {}}});
const PILOT_EXPORT = {dataset_id: PILOT.dataset_id, revision: PILOT.revision, formats: {json: {}, long_csv: {}, wide_csv: {}}};
/** The WP6/WP7 route contract (owner decision 2026-10-11): `.json` -> json, `.csv` -> long_csv,
 * `.wide.csv` -> wide_csv; record and dataset ids percent-encoded once. Links are pinned to the
 * rendered revision (`/:revision<suffix>`), so the file always matches the page and its citation. */
const ROUTE = /^\/records\/([^/?#]+)\/datasets\/([^/?#]+)\/([a-f0-9]{64})(\.json|\.wide\.csv|\.csv)$/;
const SUFFIX_FORMAT = {'.json': 'json', '.csv': 'long_csv', '.wide.csv': 'wide_csv'};
function resolves(href, d, descriptor) {
  const m = ROUTE.exec(href);
  if (!m) return false;
  return decodeURIComponent(m[1]) === d.record_id && decodeURIComponent(m[2]) === d.dataset_id &&
    encodeURIComponent(decodeURIComponent(m[2])) === m[2] && m[3] === d.revision &&
    Object.hasOwn(descriptor.formats, SUFFIX_FORMAT[m[4]]);
}

test('dataset renders one semantic table with a title caption and a header band', () => {
  validateTableDataset(DATASET);
  const parsed = doc(renderDatasetSection(DATASET));
  const table = tags(parsed, 'table')[0];
  assert.ok(table, 'one table');
  assert.equal(text(tags(table, 'caption')[0]), 'Synthetic harbour costs');
  assert.equal(tags(tags(table, 'thead')[0], 'tr').length, 1);
  const cells = [...tags(parsed, 'th'), ...tags(parsed, 'td')].filter(n => (n.getAttribute('id') || '').includes('-cell-'));
  assert.equal(cells.length, DATASET.cells.length);
  const ids = new Set(cells.map(n => n.getAttribute('id')));
  for (const n of cells) for (const h of (n.getAttribute('headers') || '').split(' ').filter(Boolean)) assert.ok(ids.has(h), h);
  assert.equal(renderDatasetSection(DATASET), renderDatasetSection(DATASET)); // deterministic rebuild
});

test('P1-2: the coverage tally is a status line outside the scroller, never inside the caption', () => {
  const parsed = doc(renderDatasetSection(DATASET));
  const status = byClass(parsed, 'p', 'block-status')[0];
  assert.match(text(status), /11 of 15 cells checked against the PDF/);
  assert.match(text(status), /4 not checked/);
  const scroller = byClass(parsed, 'div', 'wide-scroll')[0];
  assert.ok(!tags(scroller, 'p').some(p => cls(p, 'block-status')), 'status is outside .wide-scroll');
  assert.doesNotMatch(text(tags(parsed, 'caption')[0]), /cells/);
});

test('not-verified slots are explicit and never render as a number, 0 or blank', () => {
  const parsed = doc(renderDatasetSection(DATASET));
  const open = DATASET.cells.filter(c => c.verification !== 'verified');
  assert.equal(open.length, 4);
  for (const c of open) {
    const t = text(cellValue(parsed, DATASET, c));
    assert.match(t, /not verified — see PDF p\.[34]/, c.id);
    assert.doesNotMatch(t, /^0(?:\.0+)?$/);
    if (c.raw) assert.ok(!cellEl(parsed, DATASET, c).textContent.includes(c.raw), `${c.id} must not show ${c.raw}`);
  }
  assert.match(cellValue(parsed, DATASET, DATASET.cells[10]).textContent, /\[Redacted\]/);
  // A real residual-heavy pilot page: every slot is labelled with its real page, none blank.
  const pilot = doc(renderDatasetSection(PILOT));
  const pilotResiduals = PILOT.cells.filter(c => c.verification === 'residual');
  assert.equal(pilotResiduals.length, 38);
  for (const c of pilotResiduals) {
    const t = text(cellValue(pilot, PILOT, c));
    assert.match(t, /^not verified — see PDF p\.4\b/, c.id);
  }
});

test('owner contract: an unverified reading shows no raw text or value anywhere in the page', () => {
  const html = renderTableDataset(DATASET), parsed = doc(html);
  const cell = DATASET.cells.find(c => c.verification === 'unverified');
  assert.match(text(cellValue(parsed, DATASET, cell)), /^not verified — see PDF p\.3/);
  assert.doesNotMatch(html, /555\.00/);
  assert.doesNotMatch(html, /4\.23E\+09/);
  assert.equal(plottableDecimal(cell), null);
  assert.equal(datasetPlotValues(DATASET, [cell.id])[0], null);
  const only = tiny(d => {
    const c = d.cells[0];
    c.raw = '$1,234'; c.value = '1234'; c.format = {locale: 'en-CA', unit: '$', percent: 'none'};
    c.verification = 'unverified'; c.reason = 'single_witness';
    c.witnesses = [{ancestry: 'raster_ocr', tool: {name: 'tool', version: '1'}, read: '$1,234', receipt_sha256: 'a'.repeat(64)}];
  });
  const onlyHtml = renderTableDataset(only);
  assert.doesNotMatch(onlyHtml, /1,234|1234|Normalized/);
  assert.match(onlyHtml, /not verified — see PDF p\.3/);
});

test('rendered verified values are the exact dataset strings, so a CSV from the same document agrees', () => {
  const parsed = doc(renderDatasetSection(DATASET));
  for (const c of DATASET.cells.filter(c => c.verification === 'verified')) {
    if (c.raw === '') continue;
    assert.ok(cellValue(parsed, DATASET, c).textContent.includes(c.raw), `${c.id}: ${c.raw}`);
  }
  // The cell shows only the printed string: no inline "[Normalized: …]" to contaminate a copied row.
  assert.equal(cellValue(parsed, DATASET, DATASET.cells[5]).textContent, '$80,865.40');
  assert.equal(cellValue(parsed, DATASET, DATASET.cells[13]).textContent, '12.5%');
  const zero = tiny(d => { d.cells[0].raw = '0.0'; d.cells[0].value = '0.0'; d.cells[0].witnesses.forEach(w => w.read = '0.0'); });
  assert.equal(cellValue(doc(renderDatasetSection(zero)), zero, zero.cells[0]).textContent.trim(), '0.0');
});

test('P1-3: no per-cell disclosure; one "In the PDF" disclosure per row; skip link past the table', () => {
  const parsed = doc(renderDatasetSection(DATASET));
  for (const c of DATASET.cells) assert.equal(tags(cellEl(parsed, DATASET, c), 'details').length, 0, c.id);
  const evidence = byClass(parsed, 'details', 'cell-evidence');
  assert.equal(evidence.length, 4 + 1); // four body rows + one for the heading band
  assert.ok(tags(parsed, 'th').some(th => text(th) === 'In the PDF' && th.getAttribute('scope') === 'col'));
  const rowOne = evidence.find(dt => text(tags(dt, 'summary')[0]) === 'Row 1 · p.3');
  assert.ok(rowOne, 'Row 1 · p.3');
  assert.equal(tags(rowOne, 'li').length, 3);
  // Each cell's entry is linkable and links back to its cell.
  const entry = idIn(parsed, `${DATASET.dataset_id}-cell-5-pdf`);
  assert.ok(tags(entry, 'a').some(a => a.getAttribute('href') === `#${DATASET.dataset_id}-cell-5` && text(a) === 'Link to this cell'));
  const skip = tags(parsed, 'a').find(a => text(a) === 'Skip past the table');
  const target = skip.getAttribute('href').slice(1);
  assert.ok(idIn(parsed, target), 'skip target exists');
  const css = readFileSync(new URL('../record-artifact.css', import.meta.url), 'utf8');
  assert.match(css, /@media print[\s\S]*\.cell-evidence, \.data-table \.pdf-ref, \.scroll-hint \{ display: none/);
  assert.match(css, /\.data-table td:target/);
});

test('P1-4/P1-5: rows, columns and page range above the table; one tbody and a jump link per PDF page', () => {
  assert.equal(pageRanges([3, 4, 5, 6, 7, 8, 9, 10, 11]), '3 to 11');
  assert.equal(pageRanges([9, 3, 4, 5]), '3 to 5, 9');
  assert.equal(pageRanges([76]), '76');
  const html = renderTableDataset(DATASET), parsed = doc(html);
  assert.match(text(byClass(parsed, 'p', 'block-status')[0]), /4 rows · 3 columns · from PDF pages 3, 4/);
  assert.doesNotMatch(html, /3–4/);
  const bodies = tags(tags(parsed, 'table')[0], 'tbody');
  assert.equal(bodies.length, 2);
  for (const [i, page] of [[0, 3], [1, 4]]) {
    const band = tags(bodies[i], 'th')[0];
    assert.equal(band.getAttribute('scope'), 'rowgroup');
    assert.equal(band.getAttribute('colspan'), String(DATASET.column_count + 1));
    assert.match(text(band), new RegExp(`^PDF page ${page} · View in the PDF`));
    assert.ok(tags(band, 'a').some(a => a.getAttribute('href') === `https://example.org/a.pdf#page=${page}`));
    const jump = tags(parsed, 'nav').find(n => cls(n, 'page-jump'));
    assert.ok(tags(jump, 'a').some(a => a.getAttribute('href') === `#${band.getAttribute('id')}`));
  }
  // One page: no bands, no jump list. Long tables drop the nested scroll cap.
  const single = doc(renderTableDataset(PILOT));
  assert.equal(tags(tags(single, 'table')[0], 'tbody').length, 1);
  assert.equal(tags(single, 'nav').filter(n => cls(n, 'page-jump')).length, 0);
  assert.equal(byClass(single, 'div', 'wide-scroll')[0].getAttribute('data-length'), null);
  const long = tiny(d => {
    d.row_count = 61;
    const base = d.cells[0];
    d.cells = Array.from({length: 61}, (_, r) => ({...structuredClone(base), id: `cell-${r}`, row: r}));
    d.coverage = {total: 61, verified: 61, unverified: 0, residual: 0};
  });
  assert.equal(byClass(doc(renderDatasetSection(long)), 'div', 'wide-scroll')[0].getAttribute('data-length'), 'long');
  assert.match(readFileSync(new URL('../record-artifact.css', import.meta.url), 'utf8'), /\.wide-scroll\[data-length="long"\] \{ max-block-size: none; \}/);
});

test('P1-6/P2-15: the reason is in the link (hidden text + title); visible words stay in its name; reasons summary links cells', () => {
  const parsed = doc(renderDatasetSection(DATASET));
  const link = tags(cellEl(parsed, DATASET, DATASET.cells[11]), 'a')[0];
  assert.equal(link.getAttribute('aria-label'), null);
  assert.equal(link.getAttribute('title'), 'Not checked: two readings of this spot did not match');
  assert.match(text(link), /^not verified — see PDF p\.4 \(two readings of this spot did not match; opens the PDF\)$/);
  assert.equal(link.getAttribute('href'), 'https://example.org/a.pdf#page=4');
  const groups = byClass(parsed, 'details', 'residual-group');
  assert.equal(groups.length, 4);
  const disagree = groups.find(g => /^Two readings of this spot did not match: 1 cell$/.test(text(tags(g, 'summary')[0])));
  assert.ok(disagree);
  assert.ok(tags(disagree, 'a').some(a => a.getAttribute('href') === `#${DATASET.dataset_id}-cell-11`));
});

test('P1-7: evidence is in plain words; codes stay in <code>; no internal jargon reaches the page', () => {
  const html = renderTableDataset(DATASET), parsed = doc(html);
  const entry = idIn(parsed, `${DATASET.dataset_id}-cell-3-pdf`);
  const dts = tags(entry, 'dt').map(text);
  for (const label of ['Table part', 'Position on page', 'Text in the PDF file', 'Read from the page image']) assert.ok(dts.includes(label), label);
  assert.match(text(entry), /Table part 1 of 2/);
  assert.match(text(entry), /0\.120, 0\.340, 0\.360, 0\.440/);
  assert.ok(tags(entry, 'code').some(c => text(c) === 'pdfplumber 0.11.4'));
  const visible = html.replace(/<code>[\s\S]*?<\/code>/g, '').replace(/ (?:id|href|headers|class|data-[a-z-]+)="[^"]*"/g, '');
  assert.doesNotMatch(visible, /residual|witness|part-0|pdf_text_layer|raster_ocr|unresolved \(|Box \(0 to 1\)/i);
  // One part: no "Table part" line.
  const one = doc(renderTableDataset(tiny()));
  assert.ok(!tags(one, 'dt').some(dt => text(dt) === 'Table part'));
  // A not-verified cell's evidence never shows a reading.
  const flagged = idIn(parsed, `${DATASET.dataset_id}-cell-8-pdf`);
  assert.doesNotMatch(text(flagged), /555/);
  assert.match(text(flagged), /Not shown. We couldn't check this cell/);
  const flaggedLabels = tags(flagged, 'dt').map(text);
  for (const label of ['Status', "What's printed", 'Why', 'What each method read']) assert.ok(flaggedLabels.includes(label), label);
  assert.match(text(flagged), /Not checked: read only once/);
  assert.match(text(flagged), /Only one reading of this spot was available\./);
});

test('P1-8: the coverage sentence has no placeholder and says "Every cell was checked." only at N = M', () => {
  const html = renderDatasetSection(DATASET);
  assert.doesNotMatch(html, /p\.N/);
  const summary = text(byClass(doc(html), 'p', 'dataset-summary')[0]);
  assert.match(summary, /read twice, two different ways, and both readings matched/);
  assert.match(summary, /The other 4 couldn't be checked\. Each of those links to its page in the PDF\./);
  assert.match(text(byClass(doc(renderDatasetSection(PILOT)), 'p', 'dataset-summary')[0]), /The other 38 couldn't be checked/);
  assert.doesNotMatch(summary, /Every cell was checked/);
  assert.match(text(byClass(doc(renderDatasetSection(tiny())), 'p', 'dataset-summary')[0]), /^Every cell was checked\./);
  const none = tiny(x => { const c = x.cells[0]; c.verification = 'residual'; c.state = 'unresolved'; c.basis = 'unresolved'; c.raw = ''; c.value = null; c.reason = 'witness_disagreement'; c.witnesses = []; x.coverage = {total: 1, verified: 0, unverified: 0, residual: 1}; });
  assert.equal(text(byClass(doc(renderDatasetSection(none)), 'p', 'dataset-summary')[0]), 'None of the 1 cells could be checked yet. Each one links to its page in the PDF.');
});

test('P1-9: a header that is not verified is named "Column N (heading not checked)", not the slot text', () => {
  const d = tiny(d => {
    d.row_count = 2;
    const h = d.cells[0];
    h.role = 'column_header'; h.verification = 'residual'; h.state = 'unresolved'; h.basis = 'unresolved';
    h.raw = ''; h.value = null; h.reason = 'witness_disagreement'; h.witnesses = [];
    d.cells.push({...structuredClone(d.cells[0]), id: 'cell-1', row: 1, role: 'data', headers: ['cell-0'], raw: '7.0', value: '7.0',
      state: 'present', basis: 'printed', verification: 'verified', reason: null, witnesses: [witness('pdf_text_layer', '7.0'), witness('raster_ocr', '7.0')]});
    d.coverage = {total: 2, verified: 1, unverified: 0, residual: 1};
  });
  const parsed = doc(renderDatasetSection(d));
  const th = cellEl(parsed, d, d.cells[0]);
  assert.equal(th.getAttribute('scope'), 'col');
  assert.equal(th.getAttribute('aria-label'), 'Column 1 (heading not checked)');
  assert.match(text(th), /not verified — see PDF p\.3/);
  // A row header beside one data cell: WP0 refuses a dataset with no data rows.
  const row = cellEl(doc(renderDatasetSection(tiny(x => {
    const c = x.cells[0]; c.role = 'row_header'; c.verification = 'residual'; c.state = 'unresolved'; c.basis = 'unresolved'; c.raw = ''; c.value = null; c.reason = 'single_witness'; c.witnesses = [];
    x.column_count = 2;
    x.cells.push({...structuredClone(x.cells[0]), id: 'cell-1', column: 1, role: 'data', headers: ['cell-0'], reason: 'single_witness'});
    x.coverage = {total: 2, verified: 0, unverified: 0, residual: 2};
  }))), d, d.cells[0]);
  assert.equal(row.getAttribute('aria-label'), 'Row 1 (heading not checked)');
});

test('P1-10: a table citation with request, title, pages, PDF #page, table ID, full version and an unfilled date', () => {
  const parsed = doc(renderTableDataset(DATASET, {requestNumber: 'GOV-2024-00123', siteOrigin: 'https://foi.example.org', pageURL: '/records/synthetic-dataset/tables/one', datasetExport: EXPORT(DATASET)}));
  const cite = idIn(parsed, 'cite');
  assert.equal(cite.tagName.toLowerCase(), 'details');
  assert.equal(text(tags(cite, 'summary')[0]), 'Cite this table');
  const t = text(byClass(cite, 'p', 'cite-text')[0]);
  for (const part of ['Freedom-of-information release GOV-2024-00123.', 'Synthetic harbour costs, PDF pages 3, 4.', 'Official PDF: https://example.org/a.pdf#page=3.',
    'https://foi.example.org/records/synthetic-dataset/tables/one', `table ${DATASET.dataset_id}`, `version ${DATASET.revision}.`, 'Accessed [add the date you viewed it].'])
    assert.ok(t.includes(part), part);
  assert.ok(tags(cite, 'dd').some(dd => text(dd) === DATASET.revision), 'full revision');
});

test('P0-1: no export descriptor, no download links; links exactly match the WP6/WP7 route contract', () => {
  const bare = renderTableDataset(DATASET);
  assert.doesNotMatch(bare, /\/datasets\//);
  assert.match(bare, /Data files for this table are not available yet/);
  const hrefsOf = html => tags(doc(html), 'a').map(a => a.getAttribute('href')).filter(h => h.includes('/datasets/'));
  // Every printed download resolves under the contract; only declared formats appear.
  const descriptor = EXPORT(DATASET);
  const hrefs = hrefsOf(renderTableDataset(DATASET, {datasetExport: descriptor}));
  assert.ok(hrefs.length >= 2);
  for (const href of hrefs) assert.ok(resolves(href, DATASET, descriptor), href);
  assert.ok(!hrefs.some(h => h.endsWith('.wide.csv')), 'wide CSV only when declared');
  const wide = hrefsOf(renderTableDataset(PILOT, {datasetExport: PILOT_EXPORT}));
  assert.ok(wide.some(h => h.endsWith('.wide.csv')));
  for (const href of wide) assert.ok(resolves(href, PILOT, PILOT_EXPORT), href);
  // A ':' in an anchor-shaped id is percent-encoded exactly once.
  const colon = {...DATASET, record_id: 'v7pf-vfv8', dataset_id: 'v7pf-vfv8:native-table:3:0'};
  const links = datasetDownloadLinks(colon, {datasetExport: {dataset_id: colon.dataset_id, revision: colon.revision, formats: {long_csv: {}}}});
  assert.deepEqual(links, {long_csv: `/records/v7pf-vfv8/datasets/v7pf-vfv8%3Anative-table%3A3%3A0/${colon.revision}.csv`});
  // A descriptor for another dataset or another revision links nothing.
  assert.equal(datasetDownloadLinks(DATASET, {datasetExport: {...descriptor, dataset_id: 'ds-' + '0'.repeat(32)}}), null);
  assert.equal(datasetDownloadLinks(DATASET, {datasetExport: {...descriptor, revision: '0'.repeat(64)}}), null);
  assert.equal(datasetDownloadLinks(DATASET, {datasetExport: {...descriptor, formats: {}}}), null);
  // An explicit served base is printed as given.
  assert.deepEqual(datasetDownloadLinks(DATASET, {downloadBase: '/files/t1'}), {json: '/files/t1.json', long_csv: '/files/t1.csv'});
  // Official sources and the record link are always there.
  const all = tags(doc(bare), 'a').map(a => a.getAttribute('href'));
  for (const href of [DATASET.official_pdf_url, DATASET.official_source_url, `/records/synthetic-dataset#table-${DATASET.dataset_id}`]) assert.ok(all.includes(href), href);
});

test('P2-11/13/14/16/17: numbers right-aligned, no database-ID heading, links not repeated, absolute print URLs, legend and hint', () => {
  const parsed = doc(renderTableDataset(PILOT, {datasetExport: PILOT_EXPORT, siteOrigin: 'https://foi.example.org'}));
  const verifiedNum = PILOT.cells.find(c => c.verification === 'verified' && c.role === 'data' && c.value !== null);
  if (verifiedNum) assert.ok(cls(cellEl(parsed, PILOT, verifiedNum), 'num'));
  for (const c of PILOT.cells.filter(c => c.verification !== 'verified')) assert.ok(!cls(cellEl(parsed, PILOT, c), 'num'), c.id);
  assert.equal(text(tags(parsed, 'h1')[0]), 'Table from PDF page 4');
  assert.equal(text(byClass(parsed, 'p', 'eyebrow')[0]), 'Table from this record · PDF page 4');
  const withRequest = doc(renderTableDataset(PILOT, {requestNumber: 'GOV-1'}));
  assert.equal(text(tags(withRequest, 'h1')[0]), 'Table from PDF page 4', 'same name as its record-page card');
  assert.equal(text(byClass(withRequest, 'p', 'eyebrow')[0]), 'Table from request GOV-1 · PDF page 4');
  assert.equal(text(tags(withRequest, 'title')[0]), 'Table from PDF page 4 · Request GOV-1 | NS-FOI');
  const hrefs = tags(doc(renderTableDataset(DATASET, {datasetExport: EXPORT(DATASET)})), 'a').map(a => a.getAttribute('href'));
  assert.equal(hrefs.filter(h => h === DATASET.official_pdf_url).length, 1);
  assert.equal(hrefs.filter(h => h === DATASET.official_source_url).length, 1);
  const csv = tags(parsed, 'a').find(a => a.getAttribute('href').endsWith('.csv') && cls(a.parentNode, 'table-tools'));
  assert.equal(csv.getAttribute('data-print-url'), 'https://foi.example.org' + csv.getAttribute('href'));
  assert.equal(byClass(parsed, 'ul', 'table-legend').length, 1);
  assert.equal(text(byClass(parsed, 'p', 'scroll-hint')[0]), 'Scroll the table sideways to see every column.');
});

test('no script, keyboard-reachable scroller, no chart markup; forced-colour and print rules exist', () => {
  const html = renderTableDataset(DATASET);
  assert.doesNotMatch(html, /<script|onload=|onclick=|javascript:/i);
  assert.doesNotMatch(html, /<svg|<canvas/i);
  const parsed = doc(html);
  const scroll = byClass(parsed, 'div', 'wide-scroll')[0];
  assert.equal(scroll.getAttribute('tabindex'), '0');
  assert.equal(scroll.getAttribute('role'), 'region');
  assert.ok(scroll.getAttribute('aria-label'));
  for (const details of tags(parsed, 'details')) assert.ok(tags(details, 'summary').length >= 1);
  const css = readFileSync(new URL('../record-artifact.css', import.meta.url), 'utf8');
  assert.match(css, /\.wide-scroll :is\(th, td\):is\(\[data-verification="residual"\], \[data-verification="unverified"\]\)/);
  assert.match(css, /@media \(forced-colors: active\)[\s\S]*cell-residual/);
  assert.doesNotMatch(css, /@media \(m(?:ax|in)-width/); // no viewport breakpoint ladder
});

test('cell text is escaped, never executed', () => {
  const injected = tiny(d => { d.cells[0].raw = '<script>alert(1)</script>'; d.cells[0].value = null; d.cells[0].witnesses.forEach(w => w.read = d.cells[0].raw); });
  const html = renderDatasetSection(injected);
  assert.doesNotMatch(html, /<script>/);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
});

test('fully verified is stated only at 100%; chart plotting refuses non-verified cells', () => {
  const full = tiny();
  assert.match(text(byClass(doc(renderDatasetSection(full)), 'p', 'block-status')[0]), /1 of 1 cells checked against the PDF/);
  assert.equal(datasetPlotValues(full, ['cell-0'])[0], '7.0');
  assert.equal(typeof datasetPlotValues(full, ['cell-0'])[0], 'string');
  assert.equal(datasetChartHold(full), null);
  assert.throws(() => datasetPlotValues(full, ['cell-99']), /not in the dataset/);
  assert.equal(datasetPlotValues(DATASET, [DATASET.cells[5].id])[0], '80865.40');
  const residualCell = DATASET.cells.find(c => c.verification === 'residual');
  assert.equal(datasetPlotValues(DATASET, [residualCell.id])[0], null);
  assert.throws(() => assertPlottedVerified(DATASET, [residualCell.id]), /not a verified exact decimal/);
  assert.match(datasetChartHold(PILOT), /No verified value is available to draw/);
});

test('record page without a table page keeps the full table in place, with revision-pinned downloads; foreign or duplicate datasets fail', async () => {
  const root = load('record.json');
  const own = tiny(d => { d.record_id = root.record_id; d.dataset_id = datasetId(root.record_id, 'c'.repeat(64), 3, 'native-table:3:0'); });
  const bare = await renderRecord(root);
  assert.doesNotMatch(bare, /record-tables/);
  const html = await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: own, export: EXPORT(own)}]);
  const parsed = doc(html);
  const section = idIn(parsed, 'tables');
  assert.ok(section && cls(section, 'record-tables'));
  assert.equal(text(tags(section, 'h2')[0]), 'Data table from this record');
  const table = idIn(parsed, `table-${own.dataset_id}`);
  assert.equal(text(tags(table, 'h3')[0]), 'Tiny table');
  assert.equal(tags(table, 'table').length, 1);
  assert.equal(tags(table, 'h2').length, 0, 'inner headings sit below the h3');
  const hrefs = tags(table, 'a').map(a => a.getAttribute('href')).filter(h => h.includes('/datasets/'));
  assert.deepEqual(hrefs.sort(), [`/records/${root.record_id}/datasets/${own.dataset_id}/${own.revision}.csv`,
    `/records/${root.record_id}/datasets/${own.dataset_id}/${own.revision}.json`].sort());
  for (const href of hrefs) assert.ok(resolves(href, own, EXPORT(own)), href);
  // The tables come before the document text, after downloads and citation.
  assert.ok(html.indexOf('id="tables"') > html.indexOf('id="cite"') && html.indexOf('id="tables"') > html.indexOf('id="document-text"'));
  // A stale export descriptor (another revision) prints no links rather than a mismatched file.
  const stale = await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: own, export: {...EXPORT(own), revision: '0'.repeat(64)}}]);
  assert.doesNotMatch(stale, /\/datasets\//);
  const foreign = tiny();
  await assert.rejects(renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: foreign, export: EXPORT(foreign)}]), /another record/);
  await assert.rejects(renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: own}, {dataset: own}]), /duplicate dataset/);
});

// ---------------------------------------------------------------------------
// Record page weight (2026-10-11): a table with its own page (export format `html`)
// is a light card on the record page; the full table lives on the pinned table page.

/** A fully verified grid: one heading row and `rows` data rows over `cols` columns. */
function grid(rows, cols, recordId = 'synthetic-render') {
  return tiny(d => {
    d.record_id = recordId;
    d.dataset_id = datasetId(recordId, 'c'.repeat(64), 3, `native-table:3:${rows}`);
    d.title = 'Incidents by facility';
    d.row_count = rows + 1; d.column_count = cols;
    d.cells = [];
    for (let r = 0; r <= rows; r++) for (let c = 0; c < cols; c++) {
      const raw = r === 0 ? `Heading ${c + 1}` : `${r}.${c}`;
      d.cells.push({id: `cell-${r * cols + c}`, part: 'part-0', row: r, column: c, rowspan: 1, colspan: 1,
        role: r === 0 ? 'column_header' : 'data', headers: r === 0 ? [] : [`cell-${c}`], unit: '',
        source_bbox: [0.1, 0.1, 0.5, 0.2], raw, value: r === 0 ? null : raw, state: 'present', basis: 'printed',
        verification: 'verified', reason: null, witnesses: [witness('pdf_text_layer', raw), witness('raster_ocr', raw)]});
    }
    // One residual slot so the card shows the "not verified" state too.
    Object.assign(d.cells[cols + 1], {raw: '', value: null, state: 'unresolved', basis: 'unresolved', verification: 'residual', reason: 'mask_contact', witnesses: []});
    // And one unverified reading, whose text must never be shown.
    Object.assign(d.cells[cols + 2], {raw: '987654', value: '987654', verification: 'unverified', reason: 'single_witness', witnesses: [witness('pdf_text_layer', '987654')]});
    d.coverage = {total: d.cells.length, verified: d.cells.length - 2, unverified: 1, residual: 1};
  });
}
const PAGE_EXPORT = d => ({dataset_id: d.dataset_id, revision: d.revision, formats: {json: {}, long_csv: {}, wide_csv: {}, html: {}}});
/** Visible text: everything except visually-hidden helper text and the citation block. */
function visibleText(node) {
  if (node.nodeType === 3) return node.data;
  if (node.nodeType !== 1 && node.nodeType !== 9) return '';
  if (node.nodeType === 1 && (cls(node, 'visually-hidden') || cls(node, 'citation'))) return '';
  return Array.from(node.childNodes).map(visibleText).join(' ');
}
const occurrences = (haystack, needle) => haystack.replace(/\s+/g, ' ').split(needle).length - 1;

test('weight: a table with its own page is a light card on the record page; the full table is not embedded', async () => {
  const root = load('record.json');
  const big = grid(300, 4, root.record_id);
  const bare = await renderRecord(root);
  const embedded = await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: big, export: EXPORT(big)}]);
  const carded = await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: big, export: PAGE_EXPORT(big)}]);
  const growth = Buffer.byteLength(carded) - Buffer.byteLength(bare);
  assert.ok(growth < 8 * 1024, `card growth ${growth} bytes`);
  assert.ok(Buffer.byteLength(embedded) - Buffer.byteLength(bare) > 20 * growth, 'the embedded table is the heavy path');
  const parsed = doc(carded);
  const card = idIn(parsed, `table-${big.dataset_id}`);
  assert.ok(card && cls(card, 'dataset-card'));
  // Heading band + the first PREVIEW_ROWS data rows; no evidence column, no reasons list, no cell ids.
  const table = tags(card, 'table')[0];
  assert.equal(tags(table, 'tr').length, 1 + PREVIEW_ROWS);
  assert.equal(text(tags(table, 'caption')[0]), `First ${PREVIEW_ROWS} of 300 rows`);
  assert.equal(byClass(card, 'details', 'cell-evidence').length, 0);
  assert.equal(byClass(card, 'section', 'dataset-reasons').length, 0);
  assert.ok(tags(table, 'td').every(td => !td.getAttribute('id')));
  // A cell that is not verified still shows no value in the preview: words and page only
  // (the card links the PDF page; the table page links every cell).
  for (const state of ['residual', 'unverified']) {
    const slot = tags(table, 'td').find(td => td.getAttribute('data-verification') === state);
    assert.equal(text(slot), 'not verified — see PDF p.3', state);
  }
  assert.doesNotMatch(carded, /987654/);
  assert.ok(tags(card, 'a').some(a => a.getAttribute('href') === `${big.official_pdf_url}#page=3` && text(a) === 'View on PDF page 3'));
  // Counts sit above the preview.
  assert.match(text(byClass(card, 'p', 'dataset-coverage')[0]), /1202 of 1204 cells checked against the PDF.*2 not checked.*300 rows · 4 columns · from PDF page 3/);
  // The page link and every download are pinned to the rendered revision.
  const page = `/records/${root.record_id}/datasets/${big.dataset_id}/${big.revision}`;
  const open = byClass(card, 'a', 'open-table')[0];
  assert.equal(open.getAttribute('href'), page);
  assert.equal(text(open), `Open the full table (300 rows): Incidents by facility`);
  const hrefs = tags(card, 'a').map(a => a.getAttribute('href')).filter(h => h.includes('/datasets/'));
  assert.deepEqual(hrefs.sort(), [page, `${page}.csv`, `${page}.json`, `${page}.wide.csv`].sort());
  for (const href of hrefs.filter(h => h !== page)) assert.ok(resolves(href, big, PAGE_EXPORT(big)), href);
  // A short table says the preview is the whole table.
  const small = grid(3, 2, root.record_id);
  const smallCard = idIn(doc(await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: small, export: PAGE_EXPORT(small)}])), `table-${small.dataset_id}`);
  assert.equal(text(tags(smallCard, 'caption')[0]), 'All 3 rows');
});

test('the table page link exists only for a declared html format of this exact dataset and revision', () => {
  const d = grid(2, 2);
  assert.equal(datasetPageLink(d, PAGE_EXPORT(d)), `/records/${d.record_id}/datasets/${d.dataset_id}/${d.revision}`);
  assert.equal(datasetPageLink(d, EXPORT(d)), null, 'no html format, no page link');
  assert.equal(datasetPageLink(d, undefined), null);
  assert.equal(datasetPageLink(d, {...PAGE_EXPORT(d), revision: '0'.repeat(64)}), null);
  assert.equal(datasetPageLink(d, {...PAGE_EXPORT(d), dataset_id: 'ds-' + '0'.repeat(32)}), null);
  const colon = {...d, dataset_id: 'v7pf-vfv8:native-table:3:0'};
  assert.equal(datasetPageLink(colon, {...PAGE_EXPORT(d), dataset_id: colon.dataset_id}),
    `/records/${d.record_id}/datasets/v7pf-vfv8%3Anative-table%3A3%3A0/${d.revision}`);
});

test('the record header says how many data tables the record has and jumps to them', async () => {
  const root = load('record.json');
  const one = grid(2, 2, root.record_id), two = grid(4, 2, root.record_id);
  assert.equal(byClass(doc(await renderRecord(root)), 'p', 'record-has-tables').length, 0);
  const single = byClass(doc(await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: one, export: PAGE_EXPORT(one)}])), 'p', 'record-has-tables');
  assert.equal(single.length, 1);
  assert.equal(text(single[0]), 'This record has a data table. Go to the table');
  const parsed = doc(await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: one, export: PAGE_EXPORT(one)}, {dataset: two, export: EXPORT(two)}]));
  const note = byClass(parsed, 'p', 'record-has-tables')[0];
  assert.equal(text(note), 'This record has 2 data tables. Go to the tables');
  assert.equal(tags(note, 'a')[0].getAttribute('href'), '#tables');
  assert.ok(idIn(parsed, 'tables'), 'the jump target exists');
  // The note sits in the record header, before the notices.
  const header = tags(parsed, 'header').find(h => cls(h, 'record-header'));
  assert.ok(byClass(header, 'p', 'record-has-tables').length === 1);
});

test('the table title is shown once: the heading names it and the caption is not a visible repeat', async () => {
  const root = load('record.json');
  const d = grid(8, 2, root.record_id);
  for (const html of [await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: d, export: EXPORT(d)}]),
                      await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: d, export: PAGE_EXPORT(d)}]),
                      renderTableDataset(d, {datasetExport: PAGE_EXPORT(d)})]) {
    const parsed = doc(html);
    const main = tags(parsed, 'main')[0];
    assert.equal(occurrences(visibleText(main), 'Incidents by facility'), 1, 'title visible once (citation text aside)');
    // Every data table still has an accessible caption.
    for (const t of tags(main, 'table').filter(t => cls(t, 'data-table'))) assert.ok(text(tags(t, 'caption')[0]).length > 0);
  }
});

test('the table page is pinned: back link to its card, citation and downloads name the revision', () => {
  const d = grid(8, 2);
  const html = renderTableDataset(d, {datasetExport: PAGE_EXPORT(d), siteOrigin: 'https://foi.example', requestNumber: '2026-014'});
  const parsed = doc(html);
  const page = `/records/${d.record_id}/datasets/${d.dataset_id}/${d.revision}`;
  assert.equal(tags(byClass(parsed, 'nav', 'crumbs')[0], 'a')[0].getAttribute('href'), `/records/${d.record_id}#table-${d.dataset_id}`);
  assert.ok(text(byClass(parsed, 'p', 'cite-text')[0]).includes(`Research copy: NS-FOI, https://foi.example${page}, table ${d.dataset_id}, version ${d.revision}.`));
  const downloads = tags(byClass(parsed, 'div', 'table-tools')[0], 'a').map(a => a.getAttribute('href')).filter(h => h.includes('/datasets/'));
  assert.deepEqual(downloads.sort(), [`${page}.csv`, `${page}.json`, `${page}.wide.csv`].sort());
  // The full table is here: every row, its per-row evidence and the reasons list.
  assert.equal(tags(tags(parsed, 'table')[0], 'tbody').flatMap(b => tags(b, 'tr')).length, 8);
  assert.equal(byClass(parsed, 'details', 'cell-evidence').length, 9);
});

test('cli --dataset-page renders one table page with the given stylesheet', async () => {
  const { execFileSync } = await import('node:child_process');
  const d = grid(3, 2);
  const out = execFileSync(process.execPath, [new URL('../dist/cli.js', import.meta.url).pathname, '/records/x/objects/' + 'a'.repeat(64), '--dataset-page'],
    {input: JSON.stringify({dataset: d, options: {datasetExport: PAGE_EXPORT(d), requestNumber: '2026-014'}})});
  const {html} = JSON.parse(out.toString());
  assert.equal(html, renderTableDataset(d, {datasetExport: PAGE_EXPORT(d), requestNumber: '2026-014', stylesheetURL: '/records/x/objects/' + 'a'.repeat(64)}));
  assert.match(html, /<h1 id="dataset-title">Incidents by facility<\/h1>/);
});

test('record page cards follow PDF page order, not dataset id order', async () => {
  const root = load('record.json');
  const at = (page, rows) => tiny(d => {
    d.record_id = root.record_id; d.dataset_id = datasetId(root.record_id, 'c'.repeat(64), page, `native-table:${page}:${rows}`);
    d.parts[0].page_number = page; d.title = `Table on ${page}`;
  });
  const items = [at(210, 1), at(9, 1), at(144, 1)].sort((x, y) => x.dataset_id < y.dataset_id ? -1 : 1).map(d => ({dataset: d, export: PAGE_EXPORT(d)}));
  const parsed = doc(await renderRecord(root, '/assets/record-artifact.css', {}, items));
  assert.deepEqual(tags(idIn(parsed, 'tables'), 'h3').map(text), ['Table on 9', 'Table on 144', 'Table on 210']);
});

/** A continuation (4uyg:228 shape): headings printed on p.4, every data row on p.228. */
function continuation(recordId = 'synthetic-render', title = 'Table, PDF pages 4-228') {
  return tiny(d => {
    d.record_id = recordId;
    d.dataset_id = datasetId(recordId, 'c'.repeat(64), 228, 'native-table:228:0');
    d.title = title;
    d.parts = [{...structuredClone(d.parts[0]), id: 'part-0', page_number: 4, bbox: [0.05, 0.05, 0.95, 0.95]},
               {...structuredClone(d.parts[0]), id: 'part-1', page_number: 228, bbox: [0.05, 0.05, 0.95, 0.95]}];
    d.row_count = 4; d.column_count = 2; d.cells = [];
    const verified = raw => ({raw, state: 'present', basis: 'printed', verification: 'verified', reason: null,
      witnesses: [witness('pdf_text_layer', raw), witness('raster_ocr', raw)]});
    for (let r = 0; r < 4; r++) for (let c = 0; c < 2; c++) {
      const head = r === 0, raw = head ? ['OBJECTID', 'Area ha'][c] : `${7615 + r}.${c}`;
      d.cells.push({id: `cell-${r * 2 + c}`, part: head ? 'part-0' : 'part-1', row: r, column: c, rowspan: 1, colspan: 1,
        role: head ? 'column_header' : 'data', headers: head ? [] : [`cell-${c}`], unit: '',
        source_bbox: [0.1 + c * 0.3, 0.1 + r * 0.05, 0.3 + c * 0.3, 0.14 + r * 0.05], value: null, ...verified(raw)});
    }
    Object.assign(d.cells[3], {raw: '', state: 'unresolved', basis: 'unresolved', verification: 'residual', reason: 'mask_contact', witnesses: []});
    d.coverage = {total: 8, verified: 7, unverified: 0, residual: 1};
  });
}
const SOURCE_LINE = 'Rows from PDF page 228. Column headings printed on page 4, where the table starts. These rows are only part of it. The rest are in the PDF.';

test('review-final P1-A: a continuation card counts and links only its data page and says where the headings come from', async () => {
  const root = load('record.json');
  const d = continuation(root.record_id);
  const parsed = doc(await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: d, export: PAGE_EXPORT(d)}]));
  const card = idIn(parsed, `table-${d.dataset_id}`);
  assert.equal(text(tags(card, 'h3')[0]), 'Table from PDF page 228');
  assert.match(text(byClass(card, 'p', 'dataset-coverage')[0]), /3 rows · 2 columns · from PDF page 228$/);
  assert.equal(text(byClass(card, 'p', 'dataset-source')[0]), SOURCE_LINE);
  const view = tags(card, 'a').filter(a => /^View on PDF page/.test(text(a)));
  assert.deepEqual(view.map(a => [text(a), a.getAttribute('href')]), [['View on PDF page 228', `${d.official_pdf_url}#page=228`]]);
  assert.equal(text(tags(card, 'td').find(td => td.getAttribute('data-verification') === 'residual')), 'not verified — see PDF p.228');
  assert.doesNotMatch(text(card), /4, 228|4 to 228|4-228|pages 4/);
});

test('review-final P1-A: a continuation table page, citation and version details keep rows and headings apart', () => {
  const d = continuation();
  const parsed = doc(renderTableDataset(d, {datasetExport: PAGE_EXPORT(d), requestNumber: '2026-014'}));
  assert.equal(text(tags(parsed, 'h1')[0]), 'Table from PDF page 228');
  assert.match(text(byClass(parsed, 'p', 'eyebrow')[0]), /· PDF page 228$/);
  assert.equal(text(byClass(parsed, 'p', 'dataset-source')[0]), SOURCE_LINE);
  assert.match(text(byClass(parsed, 'p', 'dataset-coverage')[0]), /from PDF page 228$/);
  const tools = tags(byClass(parsed, 'div', 'table-tools')[0], 'a').filter(a => /^View on PDF page/.test(text(a)));
  assert.deepEqual(tools.map(a => [text(a), a.getAttribute('href')]), [['View on PDF page 228', `${d.official_pdf_url}#page=228`]]);
  const cite = text(byClass(parsed, 'p', 'cite-text')[0]);
  assert.ok(cite.includes('Table, PDF page 228 (column headings on page 4).'), cite);
  assert.doesNotMatch(cite, /pages 4|4-228|4, 228/);
  const details = text(tags(byClass(parsed, 'details', 'citation')[0], 'dl')[0]);
  assert.match(details, /PDF page\s*228\s*Column headings\s*PDF page 4/);
  // One page of rows: no page band, and the heading evidence still points at p.4.
  assert.equal(byClass(parsed, 'tr', 'page-band').length, 0);
  assert.match(text(byClass(parsed, 'div', 'heading-evidence')[0]), /Column headings in the PDF · p\.4/);
  // A table whose headings sit on its own first page gets no source line.
  assert.equal(byClass(doc(renderTableDataset(grid(3, 2))), 'p', 'dataset-source').length, 0);
});

test('gap 1: the selector title names data pages only and is still generic, never shown as printed', async () => {
  // foipop_table_selector.dataset_title writes this title; every surface must read it as generic.
  for (const title of ['Table, PDF page 228 (column headings on page 4)', 'Table, PDF pages 4-228', 'Table']) {
    const d = continuation('synthetic-render', title);
    const parsed = doc(renderTableDataset(d, {datasetExport: PAGE_EXPORT(d), requestNumber: '2026-014'}));
    assert.equal(text(tags(parsed, 'h1')[0]), 'Table from PDF page 228', title);
    const cite = text(byClass(parsed, 'p', 'cite-text')[0]);
    assert.ok(cite.includes('Table, PDF page 228 (column headings on page 4).'), cite);
    assert.doesNotMatch(cite, /\(column headings on page 4\), PDF/);
  }
  const multi = grid(3, 2);
  multi.title = 'Table, PDF pages 3 to 11';
  const resealed = sealTableDataset(multi);
  assert.equal(text(tags(doc(renderTableDataset(resealed)), 'h1')[0]), 'Table from PDF page 3');
  const printed = continuation('synthetic-render', 'Asset: VT 44');
  assert.equal(text(tags(doc(renderTableDataset(printed, {datasetExport: PAGE_EXPORT(printed)})), 'h1')[0]), 'Asset: VT 44');
});

test('review-final P2-6: record cards sort by the first page of rows, not the inherited heading page', async () => {
  const root = load('record.json');
  const cont = continuation(root.record_id);
  const early = tiny(d => {
    d.record_id = root.record_id; d.dataset_id = datasetId(root.record_id, 'c'.repeat(64), 9, 'native-table:9:0');
    d.parts[0].page_number = 9; d.title = 'Table on 9';
  });
  const items = [cont, early].map(d => ({dataset: d, export: PAGE_EXPORT(d)}));
  const parsed = doc(await renderRecord(root, '/assets/record-artifact.css', {}, items));
  assert.deepEqual(tags(idIn(parsed, 'tables'), 'h3').map(text), ['Table on 9', 'Table from PDF page 228']);
});

/** grid(4, 3) with rows 2 (bold, unlabelled) and 4 ("Total" label) marked as printed totals. */
function withTotals() {
  const d = structuredClone(grid(4, 3));
  const label = d.cells.find(c => c.row === 4 && c.column === 0);
  Object.assign(label, {raw: 'Total', value: null, witnesses: [witness('pdf_text_layer', 'Total'), witness('raster_ocr', 'Total')]});
  d.row_kinds = [{row: 2, kind: 'total', evidence: ['printed_emphasis'], cells: ['cell-6', 'cell-7', 'cell-8']},
                 {row: 4, kind: 'subtotal', evidence: ['printed_label'], cells: [label.id]}];
  Object.assign(label, {raw: 'Subtotal'}); label.witnesses.forEach(w => { w.read = 'Subtotal'; });
  return sealTableDataset(d);
}

test('gap 3: printed total rows are set apart on the table page and the record card', async () => {
  const d = withTotals();
  validateTableDataset(d);
  const parsed = doc(renderTableDataset(d, {datasetExport: PAGE_EXPORT(d)}));
  const marked = tags(parsed, 'tr').filter(tr => tr.getAttribute('data-row-kind'));
  assert.deepEqual(marked.map(tr => [tr.getAttribute('class'), tr.getAttribute('data-row-kind')]), [['row-total', 'total'], ['row-total', 'subtotal']]);
  // The tag sits in the row's first cell as interface text; the cell value is unchanged.
  assert.match(text(byClass(marked[0], 'span', 'row-kind')[0]), /^Printed total$/);
  assert.match(text(byClass(marked[1], 'span', 'row-kind')[0]), /^Printed subtotal$/);
  assert.match(text(cellEl(parsed, d, d.cells.find(c => c.row === 2 && c.column === 2))), /^2\.2$/);
  assert.equal(byClass(parsed, 'span', 'row-kind').length, 2);
  assert.equal(text(byClass(parsed, 'p', 'dataset-totals')[0]),
    '2 rows are totals printed in the PDF, marked “Printed total” or “Printed subtotal”. Leave them out when you add up a column, or those amounts count twice.');
  const why = byClass(parsed, 'p', 'row-kind-why').map(text);
  assert.deepEqual(why, ['Marked “Printed total” because the whole row is in bold type while ordinary rows are not.', 'Marked “Printed subtotal” because its label reads “Subtotal”.']);
  // Ordinary rows carry no mark.
  assert.equal(tags(parsed, 'tr').filter(tr => tr.getAttribute('class') === 'row-total').length, 2);
  const root = load('record.json');
  const onRecord = structuredClone(d); onRecord.record_id = root.record_id;
  onRecord.dataset_id = datasetId(root.record_id, 'c'.repeat(64), 3, 'native-table:3:4');
  const sealed = sealTableDataset(onRecord);
  const card = idIn(doc(await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: sealed, export: PAGE_EXPORT(sealed)}])), `table-${sealed.dataset_id}`);
  assert.equal(byClass(card, 'p', 'dataset-totals').length, 1);
  assert.deepEqual(tags(card, 'tr').filter(tr => tr.getAttribute('data-row-kind')).map(tr => tr.getAttribute('data-row-kind')), ['total', 'subtotal']);
  // A table without printed totals gets none of this.
  const plain = doc(renderTableDataset(grid(4, 3)));
  assert.equal(byClass(plain, 'p', 'dataset-totals').length + byClass(plain, 'span', 'row-kind').length, 0);
});

test('gap 4: a witnessed printed caption is quoted on the card and the table page, with its page', async () => {
  const d = structuredClone(continuation());
  const read = 'Asset: VT 44 (Lindsay)R95306';
  d.caption = {text: read, part: 'part-0', source_bbox: [0.08, 0.02, 0.4, 0.05], witnesses: [witness('pdf_text_layer', read), witness('raster_ocr', read)]};
  const sealed = sealTableDataset(d);
  const parsed = doc(renderTableDataset(sealed, {datasetExport: PAGE_EXPORT(sealed)}));
  assert.equal(text(byClass(parsed, 'p', 'dataset-caption')[0]), `The line printed above the table on page 4 reads ${read}.`);
  assert.equal(text(tags(parsed, 'h1')[0]), 'Table from PDF page 228');   // the heading stays page-based
  // On its own data page the caption needs no page.
  const own = structuredClone(grid(3, 2));
  own.caption = {text: 'Water Sample Results', part: 'part-0', source_bbox: [0.1, 0.02, 0.5, 0.05], witnesses: [witness('pdf_text_layer', 'Water Sample Results'), witness('raster_ocr', 'Water Sample Results')]};
  assert.equal(text(byClass(doc(renderTableDataset(sealTableDataset(own))), 'p', 'dataset-caption')[0]), 'The line printed above the table reads Water Sample Results.');
  const root = load('record.json');
  const onRecord = structuredClone(sealed); onRecord.record_id = root.record_id;
  onRecord.dataset_id = datasetId(root.record_id, 'c'.repeat(64), 228, 'native-table:228:0');
  const r = sealTableDataset(onRecord);
  const card = idIn(doc(await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: r, export: PAGE_EXPORT(r)}])), `table-${r.dataset_id}`);
  assert.equal(text(byClass(card, 'p', 'dataset-caption')[0]), `The line printed above the table on page 4 reads ${read}.`);
  assert.equal(byClass(doc(renderTableDataset(grid(3, 2))), 'p', 'dataset-caption').length, 0);
});

test('reader: an amount shows only its printed string; the exact decimal stays in the row evidence and the CSV/JSON note', async () => {
  const html = renderTableDataset(DATASET, {datasetExport: EXPORT(DATASET)});
  assert.doesNotMatch(html, /Normalized/);
  const parsed = doc(html);
  // Copying a row copies what the PDF prints: the cell holds nothing else.
  for (const c of [DATASET.cells[5], DATASET.cells[13]]) assert.equal(cellValue(parsed, DATASET, c).textContent, c.raw);
  // The exact decimal is kept, in the cell's evidence entry inside "In the PDF".
  const entry = idIn(parsed, `${DATASET.dataset_id}-cell-5-pdf`);
  const dts = tags(entry, 'dt').map(text), dds = tags(entry, 'dd').map(text);
  assert.equal(dds[dts.indexOf('As a plain number')], '80865.40');
  const e13 = idIn(parsed, `${DATASET.dataset_id}-cell-13-pdf`);
  assert.equal(tags(e13, 'dd').map(text)[tags(e13, 'dt').map(text).indexOf('As a plain number')], '0.125');
  // A cell whose printed string is its number gets no extra row; an unverified one never shows a number.
  const plain = tiny();
  assert.ok(!tags(doc(renderTableDataset(plain)), 'dt').map(text).includes('As a plain number'));
  assert.ok(!text(idIn(parsed, `${DATASET.dataset_id}-cell-8-pdf`)).includes('555'));
  // One sentence says where the plain numbers are, with a real example from this table.
  const note = byClass(parsed, 'p', 'dataset-numbers');
  assert.equal(note.length, 1);
  assert.equal(text(note[0]), 'Numbers are shown as printed. The CSV and JSON files also have them as plain numbers, like 80865.40 for “$80,865.40”.');
  const noFiles = byClass(doc(renderTableDataset(DATASET)), 'p', 'dataset-numbers');
  assert.match(text(noFiles[0]), /Open “In the PDF” on a row to see them as plain numbers/);
  assert.equal(byClass(doc(renderTableDataset(plain)), 'p', 'dataset-numbers').length, 0);
  // The record card preview shows the printed string only too.
  const root = load('record.json');
  const onRecord = structuredClone(DATASET); onRecord.record_id = root.record_id;
  onRecord.dataset_id = datasetId(root.record_id, 'c'.repeat(64), 3, 'native-table:3:9');
  const r = sealTableDataset(onRecord);
  const card = idIn(doc(await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: r, export: PAGE_EXPORT(r)}])), `table-${r.dataset_id}`);
  assert.doesNotMatch(text(card), /Normalized/);
  assert.match(text(card), /\$80,865\.40/);
});

const CAPTION = 'Water Sample Results - General Chemistry and Metals';
const captioned = (text = CAPTION, mutate = () => {}) => {
  const d = structuredClone(grid(3, 2));
  d.title = 'Table, PDF page 3';   // the selector's generic title
  d.caption = {text, part: 'part-0', source_bbox: [0.1, 0.02, 0.5, 0.05], witnesses: [witness('pdf_text_layer', text), witness('raster_ocr', text)]};
  mutate(d);
  return sealTableDataset(d);
};
test('reader: a witnessed caption on the first page of rows is the visible heading; the page is still named', async () => {
  const d = captioned();
  const parsed = doc(renderTableDataset(d, {datasetExport: PAGE_EXPORT(d), requestNumber: '2019-00811-ENV'}));
  assert.equal(text(tags(parsed, 'h1')[0]), CAPTION);
  assert.equal(text(tags(parsed, 'title')[0]), `${CAPTION} · Request 2019-00811-ENV | NS-FOI`);
  assert.equal(text(byClass(parsed, 'p', 'eyebrow')[0]), 'Table from request 2019-00811-ENV · PDF page 3');
  assert.match(text(byClass(parsed, 'p', 'block-status')[0]), /from PDF page 3$/);
  // The caption line no longer repeats the text; it says where the heading comes from.
  assert.equal(text(byClass(parsed, 'p', 'dataset-caption')[0]), 'This heading is the line printed just above the table in the PDF.');
  assert.equal(occurrences(visibleText(tags(parsed, 'main')[0]), CAPTION), 1);
  assert.equal(text(tags(byClass(parsed, 'table', 'data-table')[0], 'caption')[0]), CAPTION);
  // The citation quotes it as printed and keeps the page.
  assert.ok(text(byClass(parsed, 'p', 'cite-text')[0]).includes(`“${CAPTION}”, PDF page 3.`));
  // The record card uses the same name.
  const root = load('record.json');
  const onRecord = structuredClone(d); onRecord.record_id = root.record_id;
  onRecord.dataset_id = datasetId(root.record_id, 'c'.repeat(64), 3, 'native-table:3:caption');
  const r = sealTableDataset(onRecord);
  const card = idIn(doc(await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: r, export: PAGE_EXPORT(r)}])), `table-${r.dataset_id}`);
  assert.equal(text(tags(card, 'h3')[0]), CAPTION);
  assert.match(text(byClass(card, 'p', 'block-status')[0]), /from PDF page 3$/);
});
test('reader: a printed title wins over the caption; an over-long caption keeps the page-based heading and is quoted', () => {
  const titled = captioned(CAPTION, d => { d.title = 'Incidents by facility'; });
  assert.equal(text(tags(doc(renderTableDataset(titled)), 'h1')[0]), 'Incidents by facility');
  const long = 'A'.repeat(121);
  const parsed = doc(renderTableDataset(captioned(long)));
  assert.equal(text(tags(parsed, 'h1')[0]), 'Table from PDF page 3');
  assert.equal(text(byClass(parsed, 'p', 'dataset-caption')[0]), `The line printed above the table reads ${long}.`);
});

test('reader: with data tables and no table blocks, the header also says other tables are plain lines', async () => {
  const {digest} = await import('../dist/validate.js');
  const root = load('record.json');
  root.blocks = root.blocks.filter(b => b.kind !== 'table');
  const kept = new Set(root.blocks.map(b => b.id));
  root.residuals = root.residuals.filter(r => !r.block_id || kept.has(r.block_id));
  root.aliases = Object.fromEntries(Object.entries(root.aliases).filter(([, t]) => kept.has(t)));
  const {artifact_version, ...rest} = root; root.artifact_version = digest(rest);
  const one = grid(2, 2, root.record_id);
  const note = byClass(doc(await renderRecord(root, '/assets/record-artifact.css', {}, [{dataset: one, export: PAGE_EXPORT(one)}])), 'p', 'record-has-tables');
  assert.equal(text(note[0]), 'This record has a data table. Any other table in the PDF shows up in the document text below as plain lines, without its columns. Go to the table');
  assert.equal(tags(note[0], 'a')[0].getAttribute('href'), '#tables');
});

test('reader 390 px: a not-verified slot wraps, and a cell is capped at half the viewport, so amounts beside them stay on screen', () => {
  const css = readFileSync(new URL('../record-artifact.css', import.meta.url), 'utf8');
  // Measured on the live 56ur-xadt p.88 table at 390 px: an unwrapped slot made the Amount
  // column 196 px wide and pushed its right-aligned values past the edge.
  assert.match(css, /\.data-table \.cell-residual \{ max-inline-size: 16ch; \}/);
  assert.match(css, /\.data-table :is\(td, th\) \{ max-inline-size: min\(38ch, 50vw\); \}/);
});
