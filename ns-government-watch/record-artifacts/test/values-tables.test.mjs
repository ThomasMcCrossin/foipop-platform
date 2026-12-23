import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {parseQuantity, quantityValue, edgeDirection} from '../dist/quantity.js';
import {renderRecord, valueText} from '../dist/render.js';
import {validateArtifact, digest} from '../dist/validate.js';
import {chartSpec, diagramSVG} from '../dist/graphics.js';
import {safeSVG} from '../dist/svg.js';

const fixture = () => JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url)));
const seal = a => { const {artifact_version, ...content} = a; a.artifact_version = digest(content); return a; };
const cases = JSON.parse(readFileSync(new URL('../fixtures/quantities.json', import.meta.url)));

test('quantity grammar matches the shared Python fixtures and preserves raw text', () => {
  for (const c of cases) {
    assert.equal(parseQuantity(c.raw, c.format), c.expected, c.raw);
    const value = quantityValue(c.raw, ['e-source'], 'printed', c.format);
    assert.equal(value.raw, c.raw);
    assert.equal(value.state, c.expected === null ? 'unresolved' : 'present');
    if (c.expected === null) assert.match(valueText(value), /not plotted/);
  }
});

test('raw 15 / value 9000 fails artifact validation, chart drawing and table display', async () => {
  const a = fixture(), c = a.blocks[3].content;
  c.y_axis.domain = [0, 10000];
  c.series[0].points[0].y = {...c.series[0].points[0].y, raw: '15', value: 9000};
  assert.throws(() => validateArtifact(seal(a)), /deterministic raw parse/);
  assert.throws(() => chartSpec(c), /deterministic raw parse/);
  assert.throws(() => valueText(c.series[0].points[0].y), /deterministic raw parse/);
  await assert.rejects(renderRecord(seal(a)), /deterministic raw parse/);
});

test('declared percent parse is one quantity for SVG data and accessible table', async () => {
  const a = fixture(), c = a.blocks[3].content;
  const quantity = quantityValue('15%', ['e-source'], 'printed', {locale:'en-CA', unit:'', percent:'fraction'});
  c.series[0].points[0].y = quantity;
  assert.equal(chartSpec(c).data.values[0].y, 0.15);
  assert.match(await renderRecord(seal(a)), /15% \[Normalized: 0.15\]/);
});

test('unparseable printed values stay raw, null and unplotted with visible note and line gap', async () => {
  const a = fixture(), c = a.blocks[3].content;
  c.chart_type = 'line';
  c.series[0].points[1].y = quantityValue('~15', ['e-source'], 'printed');
  const spec = chartSpec(c);
  assert.equal(c.series[0].points[1].y.value, null);
  assert.deepEqual(spec.data.values.map(v => v.y), [2, 8]);
  assert.notEqual(spec.data.values[0].segment, spec.data.values[1].segment);
  const html = await renderRecord(seal(a));
  assert.match(html, /~15 \[unresolved; not plotted\]/);
  assert.match(html, /unresolved readings are not plotted/);
});

test('unknown provenance remains unknown and contributes no plotted mark', async () => {
  const a = fixture(), c = a.blocks[3].content;
  c.series[0].points[0].y = quantityValue('2', ['e-source']);
  assert.deepEqual(chartSpec(c).data.values.map(v => v.y), [8]);
  const html = await renderRecord(seal(a));
  assert.match(html, /\[Source unknown\]/);
  assert.match(html, /unknown sources or unresolved readings are not plotted/);
});

test('direction enums render arrows only when explicit, with unknown listed but never undirected', async () => {
  for (const direction of ['directed', 'undirected', 'bidirectional', 'unknown']) {
    const a = fixture(), c = a.blocks[4].content;
    c.edges = [{...c.edges[0], direction}]; delete c.edges[0].directed;
    const svg = await diagramSVG(c, a.blocks[4].id);
    assert.equal((svg.match(/<polyline/g) || []).length, direction === 'unknown' ? 0 : 1);
    assert.equal(svg.includes('marker-end="'), ['directed', 'bidirectional'].includes(direction));
    assert.equal(svg.includes('marker-start="'), direction === 'bidirectional');
    const html = await renderRecord(seal(a));
    if (direction === 'unknown') {
      assert.match(html, /Node 1 \? \(direction unknown\) Node 2/);
      assert.doesNotMatch(html, /Node 1 — Node 2/);
      assert.match(html, /unknown direction are listed below but not drawn/);
    }
  }
});

test('legacy false direction stays unknown even with connector verification', async () => {
  const a = fixture(), c = a.blocks[4].content;
  c.edges[0].directed = false;
  assert.equal(edgeDirection(c.edges[0]), 'unknown');
  assert.doesNotMatch(await diagramSVG(c, a.blocks[4].id), /<polyline/);
  assert.match(await renderRecord(seal(a)), /direction unknown/);
  c.edges[0].direction = 'undirected';
  assert.throws(() => validateArtifact(seal(a)), /schema/);
});

test('bidirectional marker-start retains SVG local-fragment safety', () => {
  const id = fixture().blocks[4].id;
  assert.throws(() => safeSVG('<svg><path marker-start="url(https://evil.test/a)"/></svg>', id), /external/);
  assert.throws(() => safeSVG('<svg><path marker-start="url(#absent)"/></svg>', id), /fragment/);
});
