import test from 'node:test';
import assert from 'node:assert/strict';
import {maskEmails, EMAIL_MASK_NOTE} from '../dist/render.js';

const RAW = /[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/;
const span = t => `<span class="email-masked" title="Email address masked to prevent spam scraping; see original PDF">${t}</span>`;
const m = t => maskEmails(`<p>${t}</p>`).replace(/^<p>|<\/p>$/g, '');

test('standard, compound and subdomain formats in text nodes', () => {
  assert.equal(m('Example.Person@example.gov.test'), span('E***@e***.test'));
  assert.equal(m('bob.vance@dept-ops.example.test'), span('b***@d***.test'));
  assert.equal(m('user@dept.example.org'), span('u***@d***.org'));
  assert.equal(m('user@unit.example.com'), span('u***@u***.com'));
  assert.equal(m('a@x.example.net'), span('a***@x***.net'));
});

test('attributes get bare masks, mailto stripped, no raw email anywhere', () => {
  const out = maskEmails('<p title="example.person@example.gov.test"><a href="mailto:a.b@dept.example.org">Example Person &lt;Example.Person@example.gov.test&gt;</a> phone 902-555-0155 or (902) 555-0134 ext. 2</p>');
  assert.doesNotMatch(out, RAW);
  assert.doesNotMatch(out, /mailto:/);
  assert.ok(out.includes('title="e***@e***.test"'));
  assert.ok(out.includes('href="a***@d***.org"'));
  assert.ok(out.includes(`Example Person &lt;${span('E***@e***.test')}&gt;`));
  assert.match(out, /902-555-0155/);
  assert.match(out, /\(902\) 555-0134 ext\. 2/);
});

test('mailto: in text and %40', () => {
  assert.equal(m('[mailto:Pat.Morgan@example.gov.test]'), `[${span('P***@e***.test')}]`);
  assert.equal(m('name%40example.gov.test'), span('n***@e***.test'));
});

test('Unicode hyphens in local and domain', () => {
  assert.equal(m('Sam.Reed@sub‐unit.example.test'), span('S***@s***.test'));
  assert.equal(m('jo‑hn@example.org'), span('j***@e***.org'));
});

test('OCR spaces around @ and in the address', () => {
  assert.equal(m('alexb @ example.org'), span('a***@e***.org'));
  assert.equal(m('projects @ example.com'), span('p***@e***.com'));
  assert.equal(m('ca rl .vance@dept .example.test'), span('c***@d***.test'));
});

test('newline after @ is joined; newline before @ is not', () => {
  assert.equal(m('Dana.C.Miller@\nexample.gov.test'), span('D***@e***.test'));
  const t = 'Cell 902-\n@example.gov.test';
  assert.equal(m(t), t);
});

test('[REDACTED] local part is preserved', () => {
  assert.equal(m('[REDACTED]@example.gov.test'), span('[REDACTED]@e***.test'));
});

test('non-emails untouched', () => {
  for (const t of ['@nsgov', '@NewsroomGC', 'Slug @ | Velocity', '902-555-0167', 'Request 2024-00123 · 1-800-555-0100 · @handle', 'see foo@bar. Next sentence']) {
    assert.equal(m(t), t);
  }
  const html = '<p data-x="20(1)">x</p>';
  assert.equal(maskEmails(html), html);
});

test('idempotent and sentence punctuation kept', () => {
  const once = maskEmails('<p>Write to a.b@example.gov.test. Thanks</p>');
  assert.ok(once.includes(`${span('a***@e***.test')}. Thanks`));
  assert.equal(maskEmails(once), once);
});

test('note shows the masked format', () => {
  assert.match(EMAIL_MASK_NOTE, /C\*\*\*@n\*\*\*\.ca/);
});

test('OCR residue: trailing-dot local part, digits glued to TLD, one-letter TLD (#131 rebuild scan)', () => {
  assert.equal(m('Claire.Stone.@example.gov.test'), span('C***@e***.test'));
  assert.equal(m('Jordan...@example.gov.test'), span('J***@e***.test'));
  assert.equal(m('reader@example.com20'), `${span('r***@e***.com')}20`);
  assert.equal(m('desk@example.org1'), `${span('d***@e***.org')}1`);
  assert.equal(m('librarian@unit.example.test'), span('l***@u***.test'));
  assert.equal(m('By Email: Morgan.Ellis@example.org1'), `By Email: ${span('M***@e***.org')}1`);
  assert.equal(m('andrea.parker@.example.org'), span('a***@e***.org'));
  assert.equal(m('office@example..test'), span('o***@e***.test'));
  assert.equal(m('user@dept.example.org'), span('u***@d***.org'));
  const toc = 'EX@CUtIVE.......eeeeeeesese 12';
  assert.equal(m(toc), toc);
});
