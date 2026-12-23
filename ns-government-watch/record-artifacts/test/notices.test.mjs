import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { warningText } from '../dist/notices.js';
import { renderRecord } from '../dist/render.js';
import { digest } from '../dist/validate.js';

const notices = JSON.parse(readFileSync(new URL('../public-notices.json', import.meta.url), 'utf8'));

test('shared notice vocabulary renders host copy without changing machine codes', async () => {
  const root = JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url), 'utf8'));
  root.quality.public_warning = Object.keys(notices);
  const { artifact_version, ...body } = root;
  root.artifact_version = digest(body);
  const html = await renderRecord(root);
  for (const [code, text] of Object.entries(notices)) {
    assert.equal(warningText(code), text);
    assert.ok(html.includes(text));
    assert.ok(root.quality.public_warning.includes(code));
  }
});

test('unknown warning tokens and extractor prose never reach a reader', () => {
  const generic = notices.extraction_limit_unclassified;
  assert.equal(warningText('No explicit chart title is visible within the slide image.'), generic);
  assert.equal(warningText('SYNTHETIC_UNKNOWN_CODE'), generic);
  assert.equal(warningText(notices.visual_check_needed), notices.visual_check_needed);
});
