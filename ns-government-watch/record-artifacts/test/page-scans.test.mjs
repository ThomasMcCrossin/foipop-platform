import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { renderRecord } from '../dist/render.js';
import { digest } from '../dist/validate.js';

const fixture = () => JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url)));
const seal = a => { const {artifact_version, ...rest} = a; a.artifact_version = digest(rest); return a; };
const page = a => a.blocks.find(b => !['redaction', 'unresolved'].includes(b.kind)).source.page_number;
const render = (a, scans) => renderRecord(seal(a), undefined, {}, [], [], scans);
const pageSection = (html, n) => html.slice(html.indexOf(`aria-label="PDF page ${n}"`)).split('</header>')[0];

test('pages with scans default to Text and get a record-level All pages switch', async () => {
  const a = fixture(); const p = page(a);
  const html = await render(a, [{page: p, width: 800, height: 1000}]);
  assert.match(html, /<fieldset class="view-all">.*name="view-all" value="all-page" checked/s);
  assert.match(pageSection(html, p), /value="text" checked/);
  assert.doesNotMatch(pageSection(html, p), /value="scan" checked/);
});

test('no scans: no record-level switch', async () => {
  const html = await render(fixture(), []);
  assert.doesNotMatch(html, /view-all/);
});

test('prefer_scan_default opens the page on the original scan', async () => {
  const a = fixture(); const p = page(a);
  const head = pageSection(await render(a, [{page: p, width: 800, height: 1000, prefer_scan_default: true}]), p);
  assert.match(head, /value="scan" checked/);
  assert.doesNotMatch(head, /value="text" checked/);
});

test('quality_note is shown and suppresses reassuring labels on that page', async () => {
  const a = fixture(); const p = page(a);
  for (const b of a.blocks) if (b.source.page_number === p) Object.assign(b.quality, {ocr_quality: 'usable_ocr', confidence_bucket: 'high', status: 'validated'});
  const plain = pageSection(await render(structuredClone(a), [{page: p, width: 800, height: 1000}]), p);
  assert.match(plain, /mostly readable/);
  const head = pageSection(await render(a, [{page: p, width: 800, height: 1000, quality_note: 'Columns were read out of order <here>'}]), p);
  assert.match(head, /class="block-status block-status--caution"><span class="page-quality-note">Columns were read out of order &lt;here&gt;<\/span>/);
  assert.doesNotMatch(head, /passed automatic checks|mostly readable|high machine confidence/i);
});

test('page scan contract rejects malformed optional fields', async () => {
  const a = fixture(); const p = page(a);
  for (const bad of [{prefer_scan_default: 'yes'}, {quality_note: ''}, {quality_note: 3}, {quality_note: 'x'.repeat(501)}, {extra: 1}])
    await assert.rejects(render(structuredClone(a), [{page: p, width: 800, height: 1000, ...bad}]), /page scans/);
});
