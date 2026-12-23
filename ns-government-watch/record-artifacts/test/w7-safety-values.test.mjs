import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { digest, validateArtifact } from '../dist/validate.js';
import { chartSpec } from '../dist/graphics.js';
import { renderRecord, valueText } from '../dist/render.js';

const fixture = () => JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url), 'utf8'));
const seal = a => { const {artifact_version, ...rest} = a; a.artifact_version = digest(rest); return a; };

for (const basis of ['printed', 'source_table', 'transcription']) {
  for (const [scale, raw, other] of [['time', '2026-01-01', '2026-12-31'], ['category', 'January', 'December']]) {
    test(`${basis} ${scale} cannot plot a different value from its table`, async () => {
      const a = fixture(), c = a.blocks[3].content;
      c.x_axis = {...c.x_axis, scale, domain: [raw, other]};
      c.series[0].points = [c.series[0].points[0]];
      const v = c.series[0].points[0].x;
      Object.assign(v, {raw, value: other, basis});
      assert.throws(() => validateArtifact(seal(a)), /preserve raw text/);
      assert.throws(() => chartSpec(c), /preserve raw text/);
      assert.throws(() => valueText(v), /preserve raw text/);
      await assert.rejects(renderRecord(a), /preserve raw text/);
      v.value = raw;
      assert.equal(chartSpec(c).data.values[0].x, valueText(v));
    });
  }
}

test('legacy local topology symbols never appear in renderer HTML or SVG', async () => {
  const a = fixture(), marker = 'SYNTHETIC_MASKED_PERSON_NAME';
  const d = a.blocks[4].content;
  d.description = '';
  d.nodes = [{id: marker, label: {raw:'', value:null, state:'redacted', basis:'redacted', evidence_refs:['e-source'], estimate:null}}];
  d.edges = [];
  const c = a.blocks[3].content;
  c.series[0].id = marker;
  c.series[0].points[0].id = marker;
  const cells = a.blocks[2].content.cells;
  const old = cells[0].id;
  cells[0].id = marker;
  for (const cell of cells) cell.headers = cell.headers.map(h => h === old ? marker : h);
  const html = await renderRecord(seal(a));
  assert.ok(!html.includes(marker));
  assert.match(html, /Node 1: \[Redacted\]/);
  assert.match(html, /Series 1/);
  assert.ok(!JSON.stringify(chartSpec(c)).includes(marker));
});
