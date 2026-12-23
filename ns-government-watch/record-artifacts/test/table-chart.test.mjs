import test from 'node:test';
import assert from 'node:assert/strict';
import {planTableChart, renderTableChart, parseChartNumber} from '../dist/table-chart.js';
import {renderTable} from '../dist/render.js';

const ID = 'b-' + 'a'.repeat(32);
const val = (raw, state = 'present') => state === 'present'
  ? {raw, value: raw, state, basis: 'source_table', evidence_refs: ['ev'], estimate: null}
  : {raw: '', value: null, state, basis: state === 'redacted' ? 'redacted' : 'transcription', evidence_refs: ['ev'], estimate: null};

function table(title, rows, states = {}) {
  const cells = [];
  let id = 0;
  const heads = rows[0].map(() => `c${id++}`);
  rows[0].forEach((h, c) => cells.push({id: heads[c], row: 0, column: c, rowspan: 1, colspan: 1, role: 'column_header', headers: [], unit: '', data: val(h)}));
  rows.slice(1).forEach((r, ri) => r.forEach((x, c) => cells.push({
    id: `c${id++}`, row: ri + 1, column: c, rowspan: 1, colspan: 1, role: 'data', headers: [heads[c]], unit: '',
    data: val(x, states[`${ri + 1},${c}`] || 'present'),
  })));
  return {title, row_count: rows.length, column_count: rows[0].length, cells, notes: []};
}

const DEATHS = table('Deaths by Month', [
  ['Month', '2022', '2023', '2024', '2025'],
  ['January', '1034', '1065', '1043', '974'], ['February', '951', '861', '945', '970'],
  ['March', '954', '958', '943', '1081'], ['April', '920', '921', '932', '913'],
  ['May', '892', '915', '973', '909'], ['June', '893', '819', '836', '820'],
  ['July', '905', '854', '886', '853'], ['August', '980', '847', '942', '815'],
  ['September', '934', '881', '960', '469'], ['October', '954', '984', '891', '53'],
  ['November', '981', '998', '912', '0'], ['December', '1097', '1024', '921', '0'],
]);

const assertSafeSVG = html => {
  assert.doesNotMatch(html, /<script/i);
  assert.doesNotMatch(html, /\sstyle=/i);
  assert.doesNotMatch(html, /\son[a-z]+=/i);
};

test('Deaths by Month becomes a four-series line chart with direct labels', () => {
  const plan = planTableChart(DEATHS);
  assert.equal(plan.type, 'line');
  assert.deepEqual(plan.series.map(s => s.label), ['2022', '2023', '2024', '2025']);
  assert.deepEqual(plan.series[3].values.slice(-3), [53, 0, 0]);
  const html = renderTableChart(DEATHS, ID);
  assertSafeSVG(html);
  assert.match(html, /role="img"/);
  assert.match(html, /<title id="[^"]+-t">Deaths by Month<\/title>/);
  assert.equal((html.match(/class="tc-line"/g) || []).length, 4);
  assert.match(html, /check the original PDF/);
});

test('renderTable puts the chart above the exact table', () => {
  const html = renderTable(DEATHS, ID);
  assert.ok(html.indexOf('table-chart') < html.indexOf('<table'));
  assert.match(html, /<td[^>]*>1034/);
  assertSafeSVG(html);
});

test('single numeric column with categories becomes a horizontal bar chart', () => {
  const t = table('Sites', [['Site', 'Quantity'], ['Digby', '8'], ['Dartmouth', '7'], ['Truro', '3'], ['Yarmouth', '2']]);
  assert.equal(planTableChart(t).type, 'bar');
  const html = renderTableChart(t, ID);
  assertSafeSVG(html);
  assert.equal((html.match(/class="tc-bar"/g) || []).length, 4);
});

test('inadmissible tables draw no chart', () => {
  const mixed = table('Mixed', [['Group', 'Count'], ['A', '10'], ['B', '20%'], ['C', '5'], ['D', '7']]);
  const totals = table('Totals', [['Site', 'N'], ['A', '1'], ['B', '2'], ['C', '3'], ['Total', '6']]);
  const redacted = table('Red', [['Month', 'N'], ['January', '1'], ['February', '2'], ['March', '3'], ['April', '4']], {'2,1': 'redacted'});
  const words = table('People', [['From', 'To'], ['Jane', 'John'], ['Amy', 'Bob'], ['Kim', 'Lee'], ['Max', 'Ned']]);
  const tiny = table('Tiny', [['Year', 'N'], ['2022', '1'], ['2023', '2']]);
  for (const t of [mixed, totals, redacted, words, tiny]) {
    assert.equal(planTableChart(t), null, t.title);
    assert.equal(renderTableChart(t, ID), '', t.title);
  }
});

test('number grammar keeps printed numbers and rejects prose', () => {
  assert.deepEqual(parseChartNumber('1,034'), {value: 1034, kind: 'count'});
  assert.deepEqual(parseChartNumber('(32,100)'), {value: -32100, kind: 'count'});
  assert.deepEqual(parseChartNumber('974‡'), {value: 974, kind: 'count'});
  assert.deepEqual(parseChartNumber('11%'), {value: 11, kind: 'percent'});
  for (const bad of ['902-555-1234', '1,03', 'about 5', '(5', '$5%', '']) assert.equal(parseChartNumber(bad), null, bad);
});

test('chart text is escaped', () => {
  const t = table('<b>x</b>', [['Site', 'N'], ['A<script>', '1'], ['B', '2'], ['C', '3']]);
  const html = renderTableChart(t, ID);
  assert.doesNotMatch(html, /<script>|<b>/);
});

test('review #137: merged tokens, aggregates, index columns and mixed units draw no chart', () => {
  for (const bad of ['1034 1065', '902 555 1234', '1 2 3']) assert.equal(parseChartNumber(bad), null, bad);
  assert.deepEqual(parseChartNumber('$ 500'), {value: 500, kind: 'dollar'});
  assert.deepEqual(parseChartNumber('12 %'), {value: 12, kind: 'percent'});
  const subtotal = table('S', [['Site', 'N'], ['A', '1'], ['B', '2'], ['C', '3'], ['Subtotal', '6']]);
  const totals = table('T', [['Site', 'N'], ['A', '1'], ['B', '2'], ['C', '3'], ['Totals', '6']]);
  const toc = table('Contents', [['Section', 'Page'], ['Intro', '1'], ['Budget', '4'], ['Staff', '9'], ['Annex', '12']]);
  const units = table('U', [['Site', 'N'], ['A', '1'], ['B', '2'], ['C', '3'], ['D', '4']]);
  units.cells.find(c => c.row === 2 && c.column === 1).unit = 'days';
  for (const t of [subtotal, totals, toc, units]) assert.equal(planTableChart(t), null, t.title);
});

test('review #137: only real month names are temporal', () => {
  const t = table('Sectors', [['Sector', '2022', '2023'], ['Marine', '1', '2'], ['Maritime', '3', '4'], ['Marsh', '5', '6'], ['Market', '7', '8']]);
  assert.notEqual(planTableChart(t)?.type, 'line');
  assert.equal(planTableChart(DEATHS).type, 'line');
});

test('review #137: margins fit the longest label at narrow-screen font size', () => {
  const t = table('Long', [['Region', 'N'], ['Nova Scotia Health', '100000'], ['IWK', '5'], ['Other', '3']]);
  const html = renderTableChart(t, ID);
  const cat = /<text class="tc-tick tc-cat" x="([\d.]+)"/.exec(html);
  assert.ok(Number(cat[1]) >= 'Nova Scotia Health'.length * 10.5, 'category labels fit inside the viewBox');
  const line = renderTableChart(DEATHS, ID);
  const ys = [...line.matchAll(/<text class="tc-label" x="[\d.]+" y="([\d.]+)"/g)].map(m => Number(m[1])).sort((a, b) => a - b);
  for (let k = 1; k < ys.length; k++) assert.ok(ys[k] - ys[k - 1] >= 19.9, 'end labels never overlap at 18px');
  assert.ok(ys.every(y => y <= 300), 'end labels stay inside the chart');
});
