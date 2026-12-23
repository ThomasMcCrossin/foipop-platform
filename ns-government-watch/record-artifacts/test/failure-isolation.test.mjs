import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { View } from 'vega';
import { renderRecord } from '../dist/render.js';
import { digest } from '../dist/validate.js';

const fixture = () => JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url)));
const seal = a => { const { artifact_version, ...rest } = a; a.artifact_version = digest(rest); return a; };

test('chart failure retains values, redactions and the later blocks, not exception text', async t => {
  t.mock.method(View.prototype, 'toSVG', async () => { throw Error('private-diagnostic'); });
  const html = await renderRecord(fixture());
  assert.match(html, /data-render-residual="chart"/);
  assert.match(html, /Synthetic scatter: available values/);
  assert.match(html, /\[Redacted\]/);
  assert.match(html, /last-visible-fixture-text/);
  assert.doesNotMatch(html, /private-diagnostic/);
  const invalid = fixture(); invalid.blocks[3].content.series[0].points[1].y.raw = 'concealed';
  await assert.rejects(renderRecord(seal(invalid)), /redacted/);
});

test('diagram layout failure retains the complete node list and later text', async () => {
  const a = fixture(), label = 'long-label-'.repeat(17000);
  a.blocks[4].content.nodes[0].label.raw = label;
  a.blocks[4].content.nodes[0].label.value = label;
  const html = await renderRecord(seal(a));
  assert.match(html, /data-render-residual="diagram"/);
  assert.ok(html.includes(label));
  assert.match(html, /Unclear connector \[unresolved\]/);
  assert.match(html, /last-visible-fixture-text/);
});
