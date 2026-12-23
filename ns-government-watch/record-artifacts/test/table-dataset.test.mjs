// Frozen WP0 table dataset contract: same fixtures as tests/test_foipop_values_tables.py.
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {parseDecimal, parseQuantity, assertPlottedVerified, plottableDecimal, summableDecimal, totalRows, TOTAL_WORD} from '../dist/quantity.js';
import {datasetPlotValues} from '../dist/graphics.js';
import {validateTableDataset, sealTableDataset, datasetId, validateArtifact} from '../dist/validate.js';

const load = name => JSON.parse(readFileSync(new URL('../fixtures/' + name, import.meta.url)));
const DATASET = load('table-dataset.json'), CASES = load('table-dataset-cases.json');

function mutate(c) {
  if (c.v1_artifact) return load('record.json').blocks.find(b => b.kind === 'table').content;
  const d = structuredClone(DATASET);
  for (const [path, value] of c.set) {
    let target = d;
    for (const key of path.slice(0, -1)) target = target[key];
    const last = path.at(-1);
    if (value && value.$delete === true) delete target[last]; else target[last] = value;
  }
  return c.reseal === false ? d : sealTableDataset(d);
}

test('dataset fixture validates, reseals identically and matches Python digests', () => {
  validateTableDataset(DATASET);
  assert.deepEqual(sealTableDataset(structuredClone(DATASET)), DATASET);
  assert.deepEqual(DATASET.coverage, {total: 15, verified: 11, unverified: 2, residual: 2});
  assert.equal(DATASET.dataset_id, datasetId('synthetic-dataset', 'c'.repeat(64), 3, 'native-table:0'));
});

for (const c of CASES.reject) test(`dataset contract rejects ${c.name}`, () => {
  assert.throws(() => validateTableDataset(mutate(c)), new RegExp(c.error));
});

test('a header-reference part may name a later data page', () => {
  const transform = {mediabox: [0, 0, 612, 792], cropbox: [0, 0, 612, 792], rotation: 0,
                     raster_sha256: null, raster_width: null, raster_height: null};
  const cell = (id, part, row, column, role, headers = []) => ({
    id, part, row, column, rowspan: 1, colspan: 1, role, headers, unit: '', source_bbox: null,
    raw: '', value: null, state: 'unresolved', basis: 'unresolved', verification: 'residual',
    reason: 'candidate_reading', witnesses: []});
  const base = {
    schema: 'foipop.table-dataset/v1', dataset_id: 'ds-' + 'a'.repeat(32), record_id: 'synthetic',
    block_id: null, official_source_url: null, official_pdf_url: null, title: 'Header reference',
    parts: [{id: 'part-0', pdf_sha256: 'c'.repeat(64), page_number: 4, bbox: [0.1, 0.1, 0.9, 0.2], transform: {...transform}},
            {id: 'part-1', pdf_sha256: 'c'.repeat(64), page_number: 20, bbox: [0.1, 0.3, 0.9, 0.6], transform: {...transform}}],
    row_count: 2, column_count: 2, notes: [],
    cells: [cell('cell-0', 'part-0', 0, 0, 'column_header'), cell('cell-1', 'part-0', 0, 1, 'column_header'),
            cell('cell-2', 'part-1', 1, 0, 'data', ['cell-0']), cell('cell-3', 'part-1', 1, 1, 'data', ['cell-1'])],
  };
  validateTableDataset(sealTableDataset(base));
  const dataPart0 = structuredClone(base);
  dataPart0.row_count = 3;
  dataPart0.cells = [cell('cell-0', 'part-0', 0, 0, 'column_header'), cell('cell-1', 'part-0', 0, 1, 'column_header'),
    cell('cell-2', 'part-0', 1, 0, 'data', ['cell-0']), cell('cell-3', 'part-0', 1, 1, 'data', ['cell-1']),
    cell('cell-4', 'part-1', 2, 0, 'data', ['cell-0']), cell('cell-5', 'part-1', 2, 1, 'data', ['cell-1'])];
  assert.throws(() => validateTableDataset(sealTableDataset(dataPart0)), /consecutive pages/);
});

// Same layouts as tests/test_foipop_values_tables.py::test_dataset_part_shape_matches_wp4.
function withParts(layout) {
  const transform = {mediabox: [0, 0, 612, 792], cropbox: [0, 0, 612, 792], rotation: 0,
                     raster_sha256: null, raster_width: null, raster_height: null};
  const parts = [], cells = [], headerIds = [];
  layout.forEach(([page, kind], index) => {
    const part = `part-${index}`;
    parts.push({id: part, pdf_sha256: 'c'.repeat(64), page_number: page, bbox: [0.1, 0.1, 0.9, 0.2], transform: {...transform}});
    for (let column = 0; column < 2; column++) {
      const id = `cell-${cells.length}`;
      cells.push({id, part, row: index, column, rowspan: 1, colspan: 1, role: kind === 'header' ? 'column_header' : 'data',
        headers: kind === 'header' ? [] : headerIds.slice(column, column + 1), unit: '', source_bbox: null, raw: '', value: null,
        state: 'unresolved', basis: 'unresolved', verification: 'residual', reason: 'candidate_reading', witnesses: []});
      if (kind === 'header') headerIds.push(id);
    }
  });
  return sealTableDataset({schema: 'foipop.table-dataset/v1', dataset_id: 'ds-' + 'a'.repeat(32), record_id: 'synthetic',
    block_id: null, official_source_url: null, official_pdf_url: null, title: 'Header reference', parts,
    row_count: layout.length, column_count: 2, cells, notes: []});
}
test('dataset part shape matches the WP4 rule', () => {
  const reject = [
    [[[3, 'data'], [4, 'header'], [100, 'data']], /header-only part must lead/],
    [[[3, 'data'], [4, 'header'], [5, 'data']], /header-only part must lead/],
    [[[4, 'header'], [5, 'header'], [6, 'data']], /header-only part must lead/],
    [[[4, 'header']], /no data rows/],
    [[[4, 'header'], [20, 'data'], [22, 'data']], /consecutive pages/],
    [[[4, 'header'], [3, 'data']], /consecutive pages/],
  ];
  for (const [layout, error] of reject) assert.throws(() => validateTableDataset(withParts(layout)), error, JSON.stringify(layout));
  for (const layout of [[[4, 'header'], [228, 'data']], [[4, 'header'], [20, 'data'], [21, 'data']],
                        [[3, 'data'], [4, 'data'], [4, 'data']], [[4, 'header'], [4, 'data']]]) validateTableDataset(withParts(layout));
});

// Same cases as tests/test_foipop_values_tables.py::test_printed_total_rows_validate_and_leave_sums.
function totalRow(raw, kind, evidence) {
  const d = structuredClone(DATASET), label = d.cells[12];
  if (raw) { label.raw = raw; label.state = 'present'; for (const w of label.witnesses) w.read = raw; }
  d.row_kinds = [{row: 4, kind, evidence, cells: evidence.includes('printed_label') ? ['cell-12', 'cell-13'] : ['cell-13']}];
  return sealTableDataset(d);
}
test('printed total rows validate, keep their verified value and are never summed or plotted', () => {
  for (const [raw, kind, evidence] of [['', 'total', ['printed_emphasis']], ['Total', 'total', ['printed_label']],
    ['Eastern Total', 'total', ['printed_emphasis', 'printed_label']], ['Sub-total', 'subtotal', ['printed_label']]]) {
    const d = totalRow(raw, kind, evidence);
    validateTableDataset(d);
    assert.equal(plottableDecimal(d.cells[13]), '0.125');
    assert.equal(summableDecimal(d, d.cells[13]), null);
    assert.equal(summableDecimal(d, d.cells[5]), '80865.40');
    assert.deepEqual([...totalRows(d)], [4]);
    assert.deepEqual(datasetPlotValues(d, ['cell-5', 'cell-13']), ['80865.40', null]);
    assert.deepEqual(datasetPlotValues(d, ['cell-13']), ['0.125']);   // a series of totals plots them
  }
  assert.throws(() => validateTableDataset(totalRow('Subtotal', 'total', ['printed_label'])), /subtotal row needs/);
});

test('a witnessed printed caption validates (gap 4)', () => {
  const d = structuredClone(DATASET);
  const w = ancestry => ({ancestry, tool: {name: 't', version: '1'}, read: 'Asset: VT 44', receipt_sha256: '1'.repeat(64)});
  d.caption = {text: 'Asset: VT 44', part: 'part-0', source_bbox: [0.1, 0.02, 0.5, 0.05], witnesses: [w('pdf_text_layer'), w('raster_ocr')]};
  validateTableDataset(sealTableDataset(d));
  const top = d.parts[0].bbox[1];
  d.caption.source_bbox = [0.1, top - 0.01, 0.5, top + 0.01];   // reaches into the table
  assert.throws(() => validateTableDataset(sealTableDataset(d)), /above its part/);
});

test('exact-decimal parse matches Python fixtures and the v1 quantity grammar', () => {
  for (const c of load('decimals.json')) assert.equal(parseDecimal(c.raw, c.format), c.expected, c.raw);
  for (const c of load('quantities.json')) {
    const n = parseQuantity(c.raw, c.format), exact = parseDecimal(c.raw, c.format);
    if (n !== null) assert.equal(Number(exact), n, c.raw);
  }
});

test('plot predicate accepts verified exact decimals only', () => {
  const ids = Object.keys(CASES.plot.accept);
  assert.deepEqual(assertPlottedVerified(DATASET, ids), Object.values(CASES.plot.accept));
  for (const id of CASES.plot.reject) assert.throws(() => assertPlottedVerified(DATASET, ['cell-5', id]), /not a verified exact decimal/);
  const unverified = DATASET.cells.find(c => c.verification === 'unverified' && c.value !== null);
  assert.equal(plottableDecimal(unverified), null);
});

test('v1 fixtures still decode unchanged and carry no verification upgrade', () => {
  const record = load('record.json');
  validateArtifact(record);
  assert.equal(record.schema, 'foipop.record-artifact/v1');
  assert.doesNotMatch(JSON.stringify(record), /verification/);
});

test('a total word names the row only where it stands as the label (review-merged P2-3)', () => {
  for (const t of ['Total', 'TOTAL:', 'Eastern Total', 'Grand Total', 'Subtotal - East', 'Total for 2016', 'Sum'])
    assert.ok(TOTAL_WORD.test(t), t);
  for (const t of ['Total Phosphorus', 'Total Coliforms', 'Anion Sum', 'Lump sum payment', 'Total Organic Carbon'])
    assert.ok(!TOTAL_WORD.test(t), t);
});
