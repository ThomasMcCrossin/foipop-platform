import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { renderRecord } from '../dist/render.js';

const RECORD = JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url), 'utf8'));

test('renderRecord omits related-releases section when empty', async () => {
  const html = await renderRecord(RECORD);
  assert.doesNotMatch(html, /id="related-releases"/);
});

test('renderRecord renders valid related releases cleanly with strict CSP and skips invalid IDs', async () => {
  const html = await renderRecord(RECORD, '/assets/record-artifact.css', {}, [], [
    { asset_id: 'hw4p-ze9f', request_number: '2018-07188-HEA', department: 'HEA, Health and Wellness', title: 'Health Accord briefing notes' },
    { asset_id: '../evil', request_number: 'BAD', department: 'BAD' },
    { asset_id: 'd9n6-buf4', request_number: '2017-03513-HEA', department: 'HEA, Health and Wellness' },
  ]);
  assert.match(html, /id="related-releases"/);
  assert.match(html, /href="\/records\/hw4p-ze9f"/);
  assert.match(html, /Health Accord briefing notes/);
  assert.match(html, /Request 2017-03513-HEA/);
  assert.doesNotMatch(html, /\.\.\/evil/);
  assert.doesNotMatch(html, /\sstyle="/i);
  assert.doesNotMatch(html, /<script/i);
  assert.ok(html.indexOf('id="related-releases"') < html.indexOf('id="record-notes"'));
});

test('a related release that shares this request number or PDF says why it exists (#177)', async () => {
  const pdf = RECORD.blocks[0].source.pdf_sha256;
  const html = await renderRecord(RECORD, '/assets/record-artifact.css', {request_number: '2024-02761-ECC'}, [], [
    { asset_id: '5mwn-fhsf', request_number: '2024-02761-ECC', pdf_sha256: pdf },
    { asset_id: '6ga6-apuw', request_number: '2024-02761-ECC' },
    { asset_id: 'aijw-vw5b', request_number: '2024-09000-ECC', pdf_sha256: pdf },
    { asset_id: 'nkbx-ie9u', request_number: '2023-00401-PRE' },
  ]);
  // Every card stays: duplication is labelled, never hidden.
  for (const asset of ['5mwn-fhsf', '6ga6-apuw', 'aijw-vw5b', 'nkbx-ie9u']) assert.match(html, new RegExp(`href="/records/${asset}"`));
  // Same request and same PDF, same PDF only, and request number only are all labelled, and a
  // request number alone never claims a copy (one request can release several documents).
  assert.match(html, /Filed under this request number, and the same PDF file\./);
  assert.match(html, /Also filed under this request number: a separate record\./);
  assert.match(html, /Another copy of this release: the same PDF file\./);
  assert.doesNotMatch(html, /a separate copy/);
  // A neighbour with neither signal gets no copy note.
  assert.equal((html.match(/class="related-card__copy"/g) || []).length, 3);
});
