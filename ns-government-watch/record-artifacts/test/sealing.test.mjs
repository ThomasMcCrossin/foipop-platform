import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { validatePublicProvenance, hasRedactions } from '../dist/validate.js';

const cases = JSON.parse(readFileSync(new URL('../fixtures/sealing-cases.json', import.meta.url), 'utf8'));
for (const c of cases) test(`shared sealing: ${c.name}`, () => {
  const seal = () => validatePublicProvenance(c.provenance, c.artifact, c.seal_context);
  if (c.error) assert.throws(seal, new RegExp(c.error));
  else seal();
});
test('redacted value is detected without an upstream warning', () => {
  const c = cases.find(c => c.name === 'safe-redacted-value');
  assert.equal(hasRedactions(c.artifact), true);
  assert.equal(hasRedactions(cases[0].artifact), false);
});
