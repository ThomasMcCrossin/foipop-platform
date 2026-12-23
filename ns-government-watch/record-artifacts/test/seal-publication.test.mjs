import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {digest, selectedRecordDigest, validatePublicProvenance} from '../dist/validate.js';

const cases = JSON.parse(readFileSync(new URL('../fixtures/sealing-cases.json', import.meta.url)));
function fixture(empty = false) {
  const c = structuredClone(cases.find(c => c.name === 'visible-paragraph'));
  if (empty) {
    c.artifact.blocks = []; c.artifact.residuals = [];
    c.provenance.evidence = []; c.seal_context.sources = [];
    c.seal_context.evidence = []; c.seal_context.blocks = [];
    const {artifact_version, ...body} = c.artifact;
    c.artifact.artifact_version = digest(body);
  }
  Object.assign(c.seal_context, {schema: 'foipop.seal-context/v2', census_sha256: 'a'.repeat(64),
    assessment_sha256: 'b'.repeat(64), publication_metadata: {
      title: 'Synthetic title', request_number: 'TEST-1', organization: 'Synthetic department', published_date: '2026-01-01'
    }});
  c.seal_context.record_sha256 = selectedRecordDigest(c.artifact, c.seal_context.publication_metadata);
  return c;
}
for (const empty of [false, true]) {
  test(`v2 binds catalogue/build fields, including empty=${empty}`, () => {
    const base = fixture(empty);
    validatePublicProvenance(base.provenance, base.artifact, base.seal_context);
    for (const field of ['title', 'request_number', 'organization', 'published_date']) {
      const c = structuredClone(base);
      c.seal_context.publication_metadata[field] = 'SYNTHETIC_FOREIGN';
      assert.throws(() => validatePublicProvenance(c.provenance, c.artifact, c.seal_context), /record notices digest/);
    }
    for (const change of ['build', 'url', 'warning']) {
      const c = structuredClone(base);
      if (change === 'build') c.artifact.build_inputs.producer_note = 'SYNTHETIC_FOREIGN';
      if (change === 'url') c.artifact.official_pdf_url = 'https://example.test/foreign.pdf';
      if (change === 'warning') c.artifact.quality.public_warning.push('SYNTHETIC_FOREIGN');
      const {artifact_version, ...body} = c.artifact;
      c.artifact.artifact_version = digest(body);
      assert.throws(() => validatePublicProvenance(c.provenance, c.artifact, c.seal_context), /record notices digest/);
    }
  });
}

test('v2 receipt cannot omit catalogue or census binding', () => {
  for (const field of ['publication_metadata', 'census_sha256', 'assessment_sha256']) {
    const c = fixture(); delete c.seal_context[field];
    assert.throws(() => validatePublicProvenance(c.provenance, c.artifact, c.seal_context), /seal context schema/);
  }
});
