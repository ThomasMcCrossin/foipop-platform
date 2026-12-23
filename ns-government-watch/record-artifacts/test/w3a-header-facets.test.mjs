// #167 Wave 3A: the record page carries the same one-row shell as the catalogue routes, its
// title drops a scraped tail, its footer points at the data pages, and a wide page scan is
// shown whole instead of cropped.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { DOMParser } from '@xmldom/xmldom';
import { renderRecord } from '../dist/render.js';
import { digest } from '../dist/validate.js';

const css = readFileSync(new URL('../record-artifact.css', import.meta.url), 'utf8');
const fixture = () => JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url)));
const seal = a => { const { artifact_version, ...rest } = a; a.artifact_version = digest(rest); return a; };
const doc = html => new DOMParser().parseFromString(html, 'text/html');
const byClass = (node, tag, name) => [...node.getElementsByTagName(tag)].filter(n => (n.getAttribute('class') || '').split(/\s+/).includes(name));
const tags = (node, tag) => [...node.getElementsByTagName(tag)];
const render = (m, scans = []) => renderRecord(seal(fixture()), '/assets/record-artifact.css', m, [], [], scans);

test('record page shell has the phone Menu disclosure, the theme switch and the site search form', async () => {
  const parsed = doc(await render({}));
  const header = byClass(parsed, 'header', 'site-header')[0];
  const menu = byClass(header, 'details', 'nav-menu')[0];
  assert.ok(menu, 'a Menu disclosure is the phone header');
  assert.equal(tags(menu, 'summary')[0].textContent.trim(), 'Menu');
  for (const nav of [byClass(header, 'nav', 'site-nav')[0], byClass(menu, 'nav', 'site-nav--menu')[0]])
    assert.ok(nav, 'the same links are in the row and in the menu');
  assert.equal(byClass(header, 'nav', 'theme-switch').length, 2, 'theme switch in the row and in the menu');
  assert.match(tags(byClass(header, 'nav', 'site-nav')[0], 'a').find(a => a.getAttribute('href') === '/records').toString(), /aria-current="page"/);
  // The search form stays (it is the identity/search-first contract) and hides on phones by CSS.
  const form = tags(header, 'form')[0];
  assert.equal(form.getAttribute('action'), '/records');
  assert.match(css, /@container site-header \(inline-size < 40rem\) \{[\s\S]*?\.site-header__search \{ display: none; \}/);
});

test('exactly one nav link is current: Browse on a record, Search never at the same time', async () => {
  const parsed = doc(await render({}));
  const header = byClass(parsed, 'header', 'site-header')[0];
  const current = tags(header, 'a').filter((a) => a.getAttribute('aria-current') === 'page').map((a) => a.textContent.trim());
  // The same link appears in the row and in the phone menu, so exactly one is current per nav.
  assert.deepEqual(current, ['Browse', 'Browse']);
});

test('the Menu disclosure draws one marker, never two', () => {
  assert.doesNotMatch(css, /\.nav-menu > summary::after/);
  assert.match(css, /details > summary::before \{/);
});

test('a scraped "download file." tail never reaches the title or the h1', async () => {
  const title = 'IAP Administrator Lists for Municipalities and Universities download file.';
  const html = await render({ title, request_number: '2018-00001-JUS' });
  assert.doesNotMatch(html, /download file/i);
  const parsed = doc(html);
  assert.equal(tags(parsed, 'h1')[0].textContent, 'IAP Administrator Lists for Municipalities and Universities');
  assert.match(tags(parsed, 'title')[0].textContent, /^IAP Administrator Lists for Municipalities and Universities \| NS-FOI$/);
});

test('a title that is only the scraped tail is left alone rather than emptied', async () => {
  const parsed = doc(await render({ title: 'download file.' }));
  assert.ok(tags(parsed, 'h1')[0].textContent.trim().length > 0);
});

test('the footer sends readers to the data pages, not to the explanation page', async () => {
  const parsed = doc(await render({}));
  const footer = byClass(parsed, 'footer', 'site-footer')[0];
  const hrefs = tags(footer, 'a').map(a => a.getAttribute('href'));
  assert.ok(hrefs.includes('/datasets'));
  assert.ok(!tags(footer, 'a').some(a => a.textContent.includes('Download data') && a.getAttribute('href') === '/methods'));
});

test('a wide (landscape) page scan is shown whole and offers the full-size scan', async () => {
  const a = fixture();
  const p = a.blocks.find(b => !['redaction', 'unresolved'].includes(b.kind)).source.page_number;
  const parsed = doc(await render({}, [{ page: p, width: 1600, height: 900 }]));
  const figure = byClass(parsed, 'figure', 'page-scan')[0];
  assert.ok((figure.getAttribute('class') || '').includes('page-scan--land'));
  assert.equal(tags(figure, 'a')[0].textContent.trim(), `Open the full-size scan (page ${p}) ↗`);
  assert.match(tags(figure, 'figcaption')[0].textContent, /wide page, so it is shown whole and small/);
  // CSS: no forced minimum width that would crop the drawing at a phone width.
  assert.doesNotMatch(css, /\.page-scan--land img \{[^}]*min-inline-size: min\(/s);
  assert.match(css, /\.page-scan--land img \{ inline-size: 100%; block-size: auto; min-inline-size: 0; max-inline-size: 100%; \}/);
  assert.match(css, /\.page-scan img \{[^}]*object-fit: contain;/s);
});

test('on a phone the passage link floats so a long first line never runs under it', () => {
  const narrow = css.slice(css.indexOf('@container record (inline-size < 40rem)'));
  const rule = narrow.slice(narrow.indexOf('.block > .block-link'), narrow.indexOf('.block-run .block {'));
  assert.match(rule, /float: inline-end/);
  assert.doesNotMatch(rule, /position: absolute/);
});
