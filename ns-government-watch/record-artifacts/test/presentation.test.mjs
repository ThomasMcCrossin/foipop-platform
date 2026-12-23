import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { DOMParser } from '@xmldom/xmldom';
import { renderRecord, renderTable, valueText } from '../dist/render.js';
import { digest, blockId } from '../dist/validate.js';

const fixture = () => JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url)));
const seal = a => { const {artifact_version, ...rest} = a; a.artifact_version = digest(rest); return a; };
const doc = html => new DOMParser().parseFromString(html.startsWith('<!doctype') ? html : `<html><body>${html}</body></html>`, 'text/html');
const tags = (node, tag) => Array.from(node.getElementsByTagName(tag));
const value = (raw, basis = 'transcription') => ({raw, value: raw, state: 'present', basis, evidence_refs: ['e-source'], estimate: null});
function table() {
  return {title: 'Synthetic mixed readings', row_count: 4, column_count: 3, notes: [],
    cells: Array.from({length: 12}, (_, i) => ({id: `cell-${i}`, row: Math.floor(i / 3), column: i % 3,
      rowspan: 1, colspan: 1, role: i < 3 ? 'column_header' : 'data',
      headers: i < 3 ? [] : [`cell-${i % 3}`], unit: '', data: value(`Reading ${i}`)}))};
}
const id = 'b-' + 'a'.repeat(32);

test('table legend replaces repeated provenance without losing exception/state/normalization text', () => {
  const c = table();
  c.cells[3].data = value('Printed label', 'printed');
  c.cells[4].data = value('Unverified label', 'unknown');
  c.cells[5].data = {...value('about five', 'estimated'), value: 5,
    estimate: {lower: 4, upper: 6, precision: 'nearest whole number', calibration_refs: ['e-source']}};
  c.cells[6].data = {...value('', 'redacted'), value: null, state: 'redacted'};
  c.cells[7].data = {...value('', 'unresolved'), value: null, state: 'missing'};
  c.cells[8].data = {...value('0.00'), value: 0};
  const before = structuredClone(c), html = renderTable(c, id), parsed = doc(html);
  assert.equal(tags(parsed, 'caption')[0].textContent, 'Synthetic mixed readings');
  assert.equal(tags(parsed, 'p').find(p => p.getAttribute('class') === 'table-title').textContent, 'Synthetic mixed readingsTranscribed from the source. Exceptions are marked.');
  assert.doesNotMatch(html, /\[transcription\]/);
  assert.equal(tags(parsed, 'small').length, 2);
  assert.match(html, /\[Printed in the source\]/);
  assert.match(html, /\[Source unknown\]/);
  for (const cell of c.cells) assert.ok(parsed.documentElement.textContent.includes(valueText(cell.data)), cell.id);
  assert.equal(tags(parsed, 'td').length, 9);
  assert.deepEqual(c, before);
});

test('unknown-default table labels the unknown provenance once, never calls it transcription', () => {
  const c = table();
  for (const cell of c.cells) cell.data.basis = 'unknown';
  const html = renderTable(c, id);
  assert.equal((html.match(/Source unknown/g) || []).length, 1);
  assert.doesNotMatch(html, /Transcribed|Printed in the source/);
});

test('multirow column band is one thead, body rowspans and header references survive', () => {
  const b = fixture().blocks[2], parsed = doc(renderTable(b.content, b.id));
  assert.equal(tags(tags(parsed, 'thead')[0], 'tr').length, 2);
  assert.equal(tags(tags(parsed, 'tbody')[0], 'tr').length, 2);
  const cells = [...tags(parsed, 'th'), ...tags(parsed, 'td')];
  assert.equal(cells.length, b.content.cells.length);
  assert.ok(cells.some(v => v.getAttribute('rowspan') === '2' && v.getAttribute('scope') === 'row'));
  const ids = new Set(cells.map(v => v.getAttribute('id')));
  for (const c of cells) for (const h of (c.getAttribute('headers') || '').split(' ').filter(Boolean)) assert.ok(ids.has(h));
});

test('a column-header rowspan crossing into body is not split into invalid row groups', () => {
  const c = {title: 'Synthetic crossing span', row_count: 2, column_count: 2, notes: [], cells: [
    {id: 'cell-0', row: 0, column: 0, rowspan: 2, colspan: 1, role: 'column_header', headers: [], unit: '', data: value('Spans both rows')},
    {id: 'cell-1', row: 0, column: 1, rowspan: 1, colspan: 1, role: 'column_header', headers: [], unit: '', data: value('Heading')},
    {id: 'cell-2', row: 1, column: 1, rowspan: 1, colspan: 1, role: 'data', headers: ['cell-1'], unit: '', data: value('Body')}
  ]};
  const parsed = doc(renderTable(c, id));
  assert.equal(tags(parsed, 'thead').length, 0);
  assert.equal(tags(tags(parsed, 'tbody')[0], 'tr').length, 2);
});

const cls = (node, name) => (node.getAttribute('class') || '').split(' ').includes(name);
const byClass = (node, tag, name) => tags(node, tag).filter(n => cls(n, name));
const recordHeader = parsed => byClass(parsed, 'header', 'record-header')[0];
const byId = (parsed, tag, id) => tags(parsed, tag).find(n => n.getAttribute('id') === id);
const notices = JSON.parse(readFileSync(new URL('../public-notices.json', import.meta.url)));
const blockLike = (a, template, selector, page = 1) => {
  const b = structuredClone(template);
  b.source = {...b.source, selector, page_number: page};
  b.id = blockId(a.record_id, b.source);
  return b;
};
function sealedFixture(mutate) { const a = fixture(); mutate(a); return seal(a); }

test('catalog header uses exact escaped metadata and preserves both official URLs', async () => {
  const a = fixture(), before = structuredClone(a);
  const m = {title: 'Synthetic <title> & request', request_number: 'TEST-2026-001', organization: 'Synthetic Agency', published_date: '2026-10-10'};
  a.blocks[0].content.level = 1;
  const html = await renderRecord(seal(a), '/assets/record-artifact.css', m), parsed = doc(html);
  assert.equal(tags(parsed, 'h1').length, 1);
  assert.equal(tags(parsed, 'h1')[0].textContent, m.title);
  const header = recordHeader(parsed);
  for (const v of [m.title, m.request_number, m.organization]) assert.ok(header.textContent.includes(v));
  assert.equal(tags(header, 'time')[0].getAttribute('datetime'), m.published_date);
  assert.equal(tags(header, 'time')[0].textContent, 'October 10, 2026');
  assert.equal(byClass(header, 'a', 'original-pdf')[0].getAttribute('href'), a.official_pdf_url);
  assert.ok(tags(header, 'a').some(link => link.getAttribute('href') === a.official_source_url));
  assert.deepEqual(a.quality, before.quality);
  assert.equal(a.blocks[0].content.text, before.blocks[0].content.text);
  assert.doesNotMatch(html, /<title> & request/);
});

test('real catalogue records lead with the request number and a plain department name', async () => {
  const m = {title: 'TEST-2026-001', request_number: 'TEST-2026-001', organization: 'DLF, Lands and Forestry', published_date: '2020-12-03T14:10:41.000Z'};
  const parsed = doc(await renderRecord(fixture(), '/assets/record-artifact.css', m));
  assert.equal(tags(parsed, 'h1')[0].textContent, 'Request TEST-2026-001');
  const dept = tags(byClass(parsed, 'dl', 'record-facts')[0], 'dd')[0];
  assert.equal(dept.textContent, 'Lands and Forestry');
  assert.equal(dept.getAttribute('title'), m.organization); // raw catalogue value kept
  assert.match(byClass(parsed, 'p', 'hint')[0].textContent, /description of this request is not available/);
});

test('identity and search come first: brand, site nav and a GET search form precede the record', async () => {
  const html = await renderRecord(fixture()), parsed = doc(html);
  const site = byClass(parsed, 'header', 'site-header')[0];
  assert.ok(site && cls(site, 'ui'));
  assert.match(byClass(site, 'a', 'brand')[0].textContent, /NS-FOI/);
  const form = tags(site, 'form')[0];
  assert.equal(form.getAttribute('method'), 'get');
  assert.equal(form.getAttribute('action'), '/records');
  assert.equal(tags(form, 'input')[0].getAttribute('name'), 'q');
  assert.ok(html.indexOf('class="site-header') < html.indexOf('id="record-title"'));
  assert.match(byClass(parsed, 'footer', 'site-footer')[0].textContent, /not the official government source/);
});

test('date display formats only exact ISO dates and UTC timestamps, retaining their original spelling', async () => {
  for (const date of ['2026-10-10', '2026-10-10T13:07:26.000Z']) {
    const parsed = doc(await renderRecord(fixture(), '/assets/record-artifact.css', {published_date: date}));
    const time = tags(parsed, 'time')[0];
    assert.equal(time.textContent, 'October 10, 2026');
    assert.equal(time.getAttribute('datetime'), date);
    assert.equal(time.getAttribute('title'), date);
  }
  for (const date of ['2026-02-30', '10/11/2026', '<unknown date>']) {
    const parsed = doc(await renderRecord(fixture(), '/assets/record-artifact.css', {published_date: date}));
    assert.equal(tags(parsed, 'time').length, 0);
    assert.ok(recordHeader(parsed).textContent.includes(date));
  }
});

test('missing catalog fields do not become invented dates or organization names', async () => {
  const a = fixture(), html = await renderRecord(a), parsed = doc(html);
  assert.equal(tags(parsed, 'h1')[0].textContent, 'Record fixture-record');
  assert.doesNotMatch(recordHeader(parsed).textContent, /Released|Department|Request number/);
  assert.doesNotMatch(byClass(parsed, 'p', 'cite-text')[0].textContent, /Released|undefined/);
  for (const bad of [null, [], {title: 12}, {secret: 'SYNTHETIC_UNAPPROVED_METADATA'}]) {
    await assert.rejects(renderRecord(a, '/assets/record-artifact.css', bad), /catalog strings/);
  }
});

test('unknown warning codes and quality labels become plain notices, never raw tokens', async () => {
  const a = fixture();
  a.quality.public_warning = ['SYNTHETIC_UNKNOWN_WARNING_TOKEN', 'constructor', 'toString', '<SYNTHETIC_UNKNOWN_COMMENTARY>'];
  a.quality.ocr_quality = 'constructor';
  a.quality.confidence_bucket = 'toString';
  const html = await renderRecord(seal(a));
  assert.doesNotMatch(html, /SYNTHETIC_UNKNOWN|Quality: candidate|OCR/);
  assert.match(html, /not yet checked/);
  assert.match(html, /Reading quality not rated/);
  assert.match(html, /confidence not rated/);
  assert.ok(html.includes(notices.extraction_limit_unclassified));
  assert.doesNotMatch(html, /\[native code\]|constructor|toString/);
});

test('every known warning code uses the shared vocabulary and exact historical host copy remains readable', async () => {
  const a = fixture(); a.quality.public_warning = Object.keys(notices);
  const parsed = doc(await renderRecord(seal(a))), header = recordHeader(parsed);
  for (const [code, text] of Object.entries(notices)) {
    assert.ok(header.textContent.includes(text), code);
    if (code !== 'unknown') assert.ok(!header.textContent.includes(code), code);
  }
  a.quality.public_warning = [notices.table_stub_column_recovered];
  assert.ok(recordHeader(doc(await renderRecord(seal(a)))).textContent.includes(notices.table_stub_column_recovered));
});

test('visible host copy avoids internal vocabulary', async () => {
  const a = fixture(); a.quality.public_warning = Object.keys(notices);
  for (const text of Object.values(notices)) assert.doesNotMatch(text, /\b(OCR|residual|facet|compact|candidate|artifact|extraction)\b/i);
  const parsed = doc(await renderRecord(seal(a), '/assets/record-artifact.css', {title: 'T', request_number: 'T-1', organization: 'Org', published_date: '2026-10-10'}));
  // Interface text only: the source text of the fixture and provenance details are excluded.
  const ui = [...byClass(parsed, 'header', 'record-header'), ...byClass(parsed, 'section', 'downloads'), ...byClass(parsed, 'nav', 'page-jump'),
    ...byClass(parsed, 'header', 'page-head'), ...byClass(parsed, 'footer', 'record-notes')].map(n => n.textContent).join(' ');
  assert.doesNotMatch(ui.replace(/Recorded reason: “[^”]*”/g, ''), /\b(OCR|residual|facet|compact|candidate|artifact|extraction)\b/i);
});

test('blocks are grouped under PDF page headings with page anchors and PDF page links', async () => {
  const artifact = sealedFixture(a => {
    const p = a.blocks[1];
    a.blocks = [blockLike(a, p, 'one', 1), blockLike(a, p, 'two', 2), blockLike(a, p, 'three', 2), blockLike(a, p, 'four', 9)];
    a.residuals = []; a.aliases = {};
  });
  const html = await renderRecord(artifact), parsed = doc(html);
  const pages = byClass(parsed, 'section', 'pdf-page');
  assert.deepEqual(pages.map(s => s.getAttribute('id')), ['page-1', 'page-2', 'page-9']);
  assert.equal(tags(pages[1], 'h3')[0].textContent, 'PDF page 2');
  assert.ok(tags(pages[1], 'a').some(l => l.getAttribute('href') === artifact.official_pdf_url + '#page=2'));
  assert.equal(byClass(pages[1], 'section', 'block').length, 2);
  // The page jump list replaces mechanical "position N" outlines.
  const jump = byId(parsed, 'nav', 'pages');
  assert.deepEqual(tags(jump, 'a').map(l => l.getAttribute('href')), ['#page-1', '#page-2', '#page-9']);
  assert.doesNotMatch(html, /Text position|Reading position/);
  for (const b of artifact.blocks) assert.ok(byId(parsed, 'section', b.id), b.id);
});

test('a page that reappears later never duplicates its anchor id', async () => {
  const artifact = sealedFixture(a => {
    const p = a.blocks[1];
    a.blocks = [blockLike(a, p, 'one', 1), blockLike(a, p, 'two', 2), blockLike(a, p, 'three', 1)];
    a.residuals = []; a.aliases = {};
  });
  const html = await renderRecord(artifact);
  assert.equal((html.match(/id="page-1"/g) || []).length, 1);
  assert.equal(byClass(doc(html), 'section', 'pdf-page').length, 3);
});

test('one record-notices disclosure holds every distinct notice once, grouped, summary names redactions and accuracy', async () => {
  const artifact = sealedFixture(a => {
    a.quality.public_warning = ['redaction_present', 'visual_check_needed', 'redaction_present', 'ocr_not_quote_safe', 'chart_partially_transcribed'];
    for (const b of a.blocks) b.quality.public_warning = ['ocr_not_quote_safe'];
    a.blocks = [a.blocks[0], a.blocks[1]]; // no chart issued: the chart notice is still listed, not merged away
    a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  const details = byClass(parsed, 'details', 'record-notices');
  assert.equal(details.length, 1);
  assert.equal(details[0].getAttribute('id'), 'notices');
  assert.ok(!details[0].hasAttribute('open'));
  const summary = tags(details[0], 'summary')[0].textContent;
  assert.match(summary, /^Before you use this copy: Parts are redacted, and the text may have mistakes\./);
  assert.match(summary, /4 notes about this copy/);
  const items = tags(details[0], 'li').map(li => li.textContent);
  for (const code of ['redaction_present', 'visual_check_needed', 'ocr_not_quote_safe', 'chart_partially_transcribed'])
    assert.equal(items.filter(t => t === notices[code]).length, 1, code);
  assert.deepEqual(tags(details[0], 'h2').map(h => h.textContent).slice(0, 3), ['Redacted or withheld parts', 'How accurate the text is', 'Not shown here yet. See the PDF']);
  // Passage counts are labelled as passages, not pages.
  assert.match(details[0].textContent, /not a share of pages/);
  assert.match(details[0].textContent, /All passages2/);
});

test('exemption citations without a redaction block say information was withheld, never blacked out', async () => {
  const artifact = sealedFixture(a => {
    a.quality.public_warning = ['exemption_cited', 'redaction_screening_limited'];
    a.blocks = a.blocks.filter(b => b.kind !== 'redaction');
    a.residuals = []; a.aliases = {};
  });
  const html = await renderRecord(artifact), parsed = doc(html);
  const summary = tags(byClass(parsed, 'details', 'record-notices')[0], 'summary')[0].textContent;
  assert.match(summary, /^Before you use this copy: Some information was withheld, and the text may have mistakes\./);
  assert.doesNotMatch(html, /Parts are (?:blacked out|redacted)|may have redactions|Where the redactions are/);
  assert.ok(tags(parsed, 'li').some(li => li.textContent === notices.exemption_cited));
});

test('unconfirmed redaction pages say "may have redactions"; fully withheld pages say none of their text is shown', async () => {
  const artifact = sealedFixture(a => {
    const unresolved = a.blocks[6], paragraph = a.blocks[1];
    const maybe = blockLike(a, unresolved, 'gap-maybe', 2);
    maybe.content = {...maybe.content, reason: 'Redaction locations need source verification.'};
    a.quality.public_warning = ['redaction_screening_limited'];
    a.blocks = [blockLike(a, paragraph, 'lead', 1), maybe, blockLike(a, unresolved, 'gap-other', 3)];
    a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  const summary = tags(byClass(parsed, 'details', 'record-notices')[0], 'summary')[0].textContent;
  assert.match(summary, /^Before you use this copy: 1 of 3 pages may have redactions, and the text may have mistakes\./);
  assert.ok(tags(parsed, 'li').some(li => /^On 2 pages, none of the text is shown here\. Each spot has a note/.test(li.textContent)));
  const notes = byClass(parsed, 'p', 'unresolved-note').map(p => p.textContent);
  assert.ok(notes.every(t => t.startsWith('The text of this page is not shown here.')), notes.join('|'));
});

test('page status is shown once per page and only differing passages repeat it; no record notice repeats on a block', async () => {
  const artifact = sealedFixture(a => {
    const p = a.blocks[1];
    a.quality.public_warning = ['ocr_not_quote_safe', 'visual_check_needed'];
    a.blocks = [blockLike(a, p, 'x1'), blockLike(a, p, 'x2'), blockLike(a, p, 'x3')];
    for (const b of a.blocks) { b.quality = {...b.quality, ocr_quality: 'good_ocr', public_warning: ['ocr_not_quote_safe', 'visual_check_needed']}; }
    a.blocks[2].quality = {...a.blocks[2].quality, ocr_quality: 'weak_ocr', public_warning: ['layout_may_be_lost']};
    a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  const page = byId(parsed, 'section', 'page-1');
  assert.equal(byClass(tags(page, 'header')[0], 'p', 'block-status')[0].textContent, 'Read automatically from a scan: check the original PDFconfidence not ratednot yet checked');
  const [one, , weak] = artifact.blocks.map(b => byId(parsed, 'section', b.id));
  assert.equal(byClass(one, 'p', 'block-status').length, 0);
  assert.equal(tags(one, 'li').length, 0);
  const status = byClass(weak, 'p', 'block-status')[0];
  assert.ok(cls(status, 'block-status--caution'));
  assert.match(status.textContent, /Read from a scan: poor, may be garbled/);
  assert.equal(weak.getAttribute('data-quality'), 'weak_ocr');
  assert.ok(tags(weak, 'li').some(li => li.textContent === notices.layout_may_be_lost));
});

test('runs of three or more redacted/not-shown passages share a summary; every block, ID and marker stays', async () => {
  const artifact = sealedFixture(a => {
    const redaction = a.blocks[5], unresolved = a.blocks[6], paragraph = a.blocks[1];
    a.blocks = [
      blockLike(a, paragraph, 'lead', 2),
      blockLike(a, redaction, 'mask-a', 2), blockLike(a, redaction, 'mask-b', 2),
      blockLike(a, redaction, 'mask-c', 2), blockLike(a, unresolved, 'gap-a', 2),
      blockLike(a, paragraph, 'tail', 4),
    ];
    a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  const run = byClass(parsed, 'div', 'block-run')[0];
  assert.ok(run, 'block-run expected');
  assert.equal(run.getAttribute('role'), 'group');
  assert.equal(byClass(run, 'p', 'run-summary')[0].textContent, 'Page 2: 3 redacted passages, 1 part not shown');
  for (const b of artifact.blocks) assert.ok(byId(parsed, 'section', b.id), b.id);
  assert.equal(byClass(run, 'section', 'block').length, 4);
  assert.equal(byClass(run, 'p', 'redaction').map(p => p.textContent).join(), '[Redacted],[Redacted],[Redacted]');
  // The unresolved reason is not in the notes, so it stays on the passage.
  assert.match(byClass(run, 'p', 'unresolved-note')[0].textContent, /Part of this page is not shown here\..*Recorded reason/);
});

test('skip link targets the document text, which follows the header, downloads and page list', async () => {
  const a = fixture();
  const html = await renderRecord(a), parsed = doc(html);
  const skip = byClass(parsed, 'a', 'skip')[0];
  assert.equal(skip.getAttribute('href'), '#document-text');
  assert.ok(byId(parsed, 'div', 'document-text'));
  assert.ok(html.indexOf('id="document-text"') > html.indexOf('id="pages"'));
  assert.ok(html.indexOf('id="document-text"') < html.indexOf(`id="${a.blocks[0].id}"`));
});

test('downloads list the official PDF, plain text, page/quality JSON and provenance', async () => {
  const a = fixture(), parsed = doc(await renderRecord(a));
  const downloads = byClass(parsed, 'section', 'downloads')[0];
  assert.ok(cls(downloads, 'ui'));
  const links = tags(downloads, 'a');
  const hrefs = links.map(l => l.getAttribute('href'));
  for (const href of [a.official_pdf_url, `/records/${a.record_id}.txt`, `/records/${a.record_id}.json`, a.provenance_ref]) assert.ok(hrefs.includes(href), href);
  assert.deepEqual(links.map(l => l.textContent).slice(0, 4), ['Original PDF (official)', 'Plain text', 'Text with page and quality details', 'Where each passage came from']);
});

test('citation uses known metadata only, never fills in the viewing date, and names the source version', async () => {
  const a = fixture();
  const parsed = doc(await renderRecord(a, '/assets/record-artifact.css', {
    title: 'TEST-2026-001', request_number: 'TEST-2026-001', organization: 'SYN, Synthetic Agency', published_date: '2026-10-10',
    request_description: 'Requesting a synthetic description.'}));
  const cite = byId(parsed, 'details', 'cite');
  assert.ok(!cite.hasAttribute('open'));
  const text = byClass(cite, 'p', 'cite-text')[0].textContent;
  assert.equal(text, `Nova Scotia. Synthetic Agency. Freedom-of-information release TEST-2026-001. Released October 10, 2026. Official PDF: ${a.official_pdf_url}. Research copy: NS-FOI, /records/${a.record_id}, source version ${a.artifact_version.slice(0, 12)}. Accessed [add the date you viewed it].`);
  assert.ok(cite.textContent.includes(a.artifact_version));
  assert.match(cite.textContent, /source version/);
  const quote = byClass(parsed, 'blockquote', 'request-quote')[0];
  assert.match(quote.textContent, /Requesting a synthetic description\./);
  assert.match(quote.textContent, /What was requested, as worded in the government catalogue/);
  assert.equal(byClass(doc(await renderRecord(a)), 'blockquote', 'request-quote').length, 0);
});

test('known reading buckets are labelled faithfully, never called not rated', async () => {
  for (const [bucket, label] of [['weak_ocr', 'Read from a scan: poor, may be garbled'], ['unusable_ocr', 'Read from a scan: unreadable'], ['embedded_exact', 'Text from the PDF file']]) {
    const artifact = sealedFixture(a => {
      a.quality.ocr_quality = bucket;
      for (const b of a.blocks) b.quality.ocr_quality = bucket;
    });
    const html = await renderRecord(artifact);
    assert.ok(html.includes(label), bucket);
    assert.doesNotMatch(html, /Reading quality not rated</, bucket);
  }
});

test('notes group missing parts by exact reason with counts, page links and unlinked counts', async () => {
  const artifact = sealedFixture(a => {
    a.residuals = [
      {block_id: a.blocks[2].id, reason: 'Some table cells are unresolved.', evidence_refs: []},
      {block_id: a.blocks[2].id, reason: 'Some table cells are unresolved.', evidence_refs: []},
      {block_id: null, reason: 'A source-bound image crop is pending.', evidence_refs: []},
    ];
  });
  const parsed = doc(await renderRecord(artifact));
  const groups = byClass(byId(parsed, 'footer', 'record-notes'), 'details', 'residual-group');
  assert.equal(groups.length, 2);
  assert.equal(tags(groups[0], 'summary')[0].textContent, 'Some table cells are unresolved.: 2 places');
  assert.match(groups[0].textContent, /Recorded reason: “Some table cells are unresolved\.”/);
  assert.equal(tags(groups[0], 'a')[0].getAttribute('href'), `#${artifact.blocks[2].id}`);
  assert.equal(tags(groups[1], 'summary')[0].textContent, 'A picture from the PDF is not included yet: 1 place');
  assert.match(groups[1].textContent, /1 of these is not linked to a page/);
});

test('every passage has a ¶ link and a citation card with complete source locators', async () => {
  const a = fixture(), parsed = doc(await renderRecord(a));
  const block = byId(parsed, 'section', a.blocks[0].id);
  const link = byClass(block, 'a', 'block-link')[0];
  assert.equal(link.getAttribute('href'), `#${a.blocks[0].id}`);
  assert.equal(link.getAttribute('aria-label'), 'Link to this passage, PDF page 1');
  const card = byClass(block, 'div', 'passage-cite')[0];
  assert.ok(tags(card, 'a').some(l => l.getAttribute('href') === a.official_pdf_url + '#page=1'));
  for (const v of [a.blocks[0].source.region_id, a.blocks[0].source.pdf_sha256, a.blocks[0].source.selector, ...a.blocks[0].evidence_refs]) assert.ok(card.textContent.includes(v));
  assert.ok(byClass(parsed, 'section', 'block-redaction').length);
  assert.ok(byClass(parsed, 'section', 'block-unresolved').length);
});

test('heavily redacted records get a page map with text for every page', async () => {
  const artifact = sealedFixture(a => {
    const p = a.blocks[1], r = a.blocks[5];
    a.blocks = [blockLike(a, r, 'r1', 1), blockLike(a, p, 'p2', 2), blockLike(a, p, 'p4', 4)];
    a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  const map = byClass(parsed, 'section', 'page-map')[0];
  const cells = tags(tags(map, 'ol')[0], 'a');
  assert.equal(cells.length, 4);
  assert.deepEqual(cells.map(c => c.getAttribute('data-state')), ['redacted', 'text', 'none', 'text']);
  assert.equal(cells[0].textContent, 'Page 1: has redactions');
  assert.match(map.textContent, /1 of 4 pages have at least one redaction/);
  const light = sealedFixture(a => { a.blocks = [blockLike(a, a.blocks[1], 'only', 1)]; a.residuals = []; a.aliases = {}; });
  assert.equal(byClass(doc(await renderRecord(light)), 'section', 'page-map').length, 0);
});

test('empty records retain a source-linked header and their notes', async () => {
  const a = fixture(); a.blocks = []; a.aliases = {};
  a.residuals = [{block_id: null, reason: 'Synthetic incomplete structure.', evidence_refs: []}];
  const html = await renderRecord(seal(a), '/assets/record-artifact.css', {title: 'Synthetic shell'});
  assert.match(html, /Synthetic shell/);
  assert.match(html, /Synthetic incomplete structure/);
  assert.match(html, /Original PDF/);
  assert.match(html, /The record stays listed/);
});

test('interface text is marked unselectable and source text is not', async () => {
  const parsed = doc(await renderRecord(fixture()));
  for (const name of ['site-header', 'page-head', 'downloads', 'page-jump', 'block-link', 'run-summary'])
    for (const n of tags(parsed, '*').filter(x => cls(x, name))) assert.ok(cls(n, 'ui') || ['block-link'].includes(name) || cls(n, 'page-head'), name);
  for (const n of byClass(parsed, 'p', 'source-text')) assert.ok(!cls(n, 'ui'));
  const css = readFileSync(new URL('../record-artifact.css', import.meta.url), 'utf8');
  assert.match(css, /\.ui, \.block-link, \.page-head, \.block-status, \.passage-cite \{ -webkit-user-select: none; user-select: none; \}/);
});

test('CSS keeps local scrolling, sticky headers, focus, dark mode, forced colours and printable evidence', () => {
  const css = readFileSync(new URL('../record-artifact.css', import.meta.url), 'utf8');
  for (const token of ['@media (prefers-color-scheme: dark)', 'color-mix(in oklch', ':focus-visible { outline: 3px solid var(--focus)', '@media print', 'max-block-size: none', 'table-header-group', 'content-visibility: visible', '@media (forced-colors: active)', 'position: relative; /* contains']) assert.ok(css.includes(token), token);
  assert.match(css, /\.wide-scroll thead th \{ position: sticky; inset-block-start: 0;/);
  assert.doesNotMatch(css, /line-clamp|outline:\s*none|overflow:\s*hidden/);
});

test('a page with only redacted or not-shown passages carries no reading rating', async () => {
  const artifact = sealedFixture(a => {
    a.blocks = [blockLike(a, a.blocks[5], 'r1', 1), blockLike(a, a.blocks[6], 'u1', 1), blockLike(a, a.blocks[1], 'p2', 2)];
    a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  assert.equal(byClass(tags(byId(parsed, 'section', 'page-1'), 'header')[0], 'p', 'block-status').length, 0);
  assert.equal(byClass(tags(byId(parsed, 'section', 'page-2'), 'header')[0], 'p', 'block-status').length, 1);
});

test('rendered records carry no style attributes the Worker CSP would block', async () => {
  const html = await renderRecord(fixture());
  assert.doesNotMatch(html, /\sstyle="/);
  assert.doesNotMatch(html, /<style[\s>]/);
  const bar = /<svg class="coverage-bar" viewBox="0 0 ([\d.]+) 1"[^>]*>(.*?)<\/svg>/.exec(html);
  assert.ok(bar, 'coverage bar is an SVG');
  const widths = [...bar[2].matchAll(/width="([\d.]+)"/g)].map(m => Number(m[1]));
  assert.ok(widths.length > 0 && Math.abs(widths.reduce((s, w) => s + w, 0) - Number(bar[1])) < 0.01);
});

test('reader: the header says how tables are shown when the record has no table blocks or data tables', async () => {
  const a = sealedFixture(a => {
    a.blocks = a.blocks.filter(b => b.kind !== 'table');
    const kept = new Set(a.blocks.map(b => b.id));
    a.residuals = a.residuals.filter(r => !r.block_id || kept.has(r.block_id));
    a.aliases = Object.fromEntries(Object.entries(a.aliases).filter(([, t]) => kept.has(t)));
  });
  const parsed = doc(await renderRecord(a));
  const note = tags(parsed, 'p').filter(p => (p.getAttribute('class') || '').split(' ').includes('record-has-tables'));
  assert.equal(note.length, 1);
  assert.equal(note[0].textContent, 'No data tables were taken from this record. Any table in the PDF shows up in the document text below as plain lines, without its columns.');
  // Interface text: copying a passage never picks it up.
  assert.match(note[0].getAttribute('class'), /\bui\b/);
  // A record with a typed table block makes no plain-lines claim.
  assert.equal(tags(doc(await renderRecord(fixture())), 'p').filter(p => (p.getAttribute('class') || '').includes('record-has-tables')).length, 0);
});

test('record notes link to the report-an-issue form for this page (#148)', async () => {
  const html = await renderRecord(fixture());
  assert.match(html, /<a href="\/feedback\?page=%2Frecords%2F[^"]+">Report an issue on this page<\/a>/);
});

// ---------------------------------------------------------------------------
// #177 Wave 4 polish. Each test states the defect it pins and the evidence it uses.

test('heading outline never skips a level: h1 record, h2 sections, h3 pages, h4 source headings', async () => {
  const artifact = sealedFixture(a => {
    // The fixture's own heading is level 2, so page 1 opens with a level-2 heading: it must land
    // on h4 (directly under the h3 page card), not h5.
    const heading = a.blocks[0], p = a.blocks[1];
    const first = blockLike(a, heading, 'h-a', 1), second = blockLike(a, heading, 'h-b', 2);
    second.content = {...heading.content, level: 1};
    const deep = blockLike(a, heading, 'h-c', 2);
    deep.content = {...heading.content, level: 3};
    a.blocks = [first, blockLike(a, p, 'p-a', 1), second, deep, blockLike(a, p, 'p-b', 2)];
    a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  const outline = Array.from(parsed.getElementsByTagName('*')).filter(n => /^h[1-6]$/.test(n.tagName.toLowerCase()));
  assert.equal(outline[0].tagName.toLowerCase(), 'h1', 'one h1: the record title');
  assert.equal(outline.filter(n => n.tagName.toLowerCase() === 'h1').length, 1);
  for (const [i, node] of outline.entries()) {
    const level = Number(node.tagName[1]);
    const previous = i ? Number(outline[i - 1].tagName[1]) : 0;
    assert.ok(level <= previous + 1, `${node.tagName} after h${previous}: ${node.textContent}`);
  }
  // A PDF page card is an h3 under the "Document text" h2, both pages alike.
  const pageHeads = tags(parsed, 'header').filter(h => cls(h, 'page-head'));
  assert.deepEqual(pageHeads.map(h => tags(h, 'h3')[0].textContent), ['PDF page 1', 'PDF page 2']);
  assert.deepEqual(pageHeads.map(h => tags(h, 'h2').length), [0, 0]);
  // An in-document heading sits below the page card, never beside it. A level-2 heading that
  // opens a page is h4 (no h3→h5 skip); a level-1 heading is h4 and a following level-3 is h5.
  assert.deepEqual(outline.filter(n => cls(n, 'source-text')).map(n => n.tagName.toLowerCase()), ['h4', 'h4', 'h5']);
  // A diagram closes with h4 lists, so the next heading renders at h5 at the deepest, never h6.
  const withDiagram = sealedFixture(a => {
    const heading = a.blocks[0], p = a.blocks[1], diagram = a.blocks[4];
    const one = blockLike(a, heading, 'd-h1', 1); one.content = {...heading.content, level: 1};
    const two = blockLike(a, heading, 'd-h2', 1); two.content = {...heading.content, level: 2};
    const three = blockLike(a, heading, 'd-h3', 1); three.content = {...heading.content, level: 3};
    // two (level 2 → h5) runs before the diagram, so without the running-level reset the next
    // level-3 heading would jump from the diagram's h4 to h6.
    a.blocks = [one, two, blockLike(a, diagram, 'd-diagram', 1), three, blockLike(a, p, 'd-p', 1)];
    a.residuals = []; a.aliases = {};
  });
  const diagramDoc = doc(await renderRecord(withDiagram));
  const diagramPage = byId(diagramDoc, 'section', 'page-1');
  const diagramOutline = Array.from(diagramPage.getElementsByTagName('*'))
    .filter(n => /^h[1-6]$/.test(n.tagName.toLowerCase())).map(n => n.tagName.toLowerCase());
  assert.deepEqual(diagramOutline, ['h3', 'h4', 'h5', 'h4', 'h4', 'h5']);

  // The notice groups are sections of the record, not sub-items of a page.
  const groups = tags(byClass(parsed, 'details', 'record-notices')[0], 'h2').map(h => h.textContent);
  assert.ok(groups.includes('How much of this record is readable here'), groups.join('|'));
  assert.equal(tags(byClass(parsed, 'details', 'record-notices')[0], 'h3').length, 0);
});

test('external-email banner folds from the printed label without the ** wrapper and no line is invented', async () => {
  const banner = 'EXTERNAL EMAIL / COURRIEL EXTERNE \nExercise caution when opening attachments or clicking on links / Faites preuve de prudence si vous\nouvrez une pièce jointe ou cliquez sur un lien\n\nMs. Sample:\nPlease see the attached briefing.';
  const build = (basis) => sealedFixture(a => {
    const email = blockLike(a, a.blocks[1], `p1:email:${basis}`, 2);
    email.kind = 'email';
    email.content = {fields: [{label: 'From', value: value('Sample, Peter W')}], body: {basis, text: banner}};
    a.blocks = [email]; a.residuals = []; a.aliases = {};
  });
  for (const basis of ['transcription', 'inference']) {
    const parsed = doc(await renderRecord(build(basis)));
    const folded = byClass(parsed, 'details', 'email-banner');
    assert.equal(folded.length, 1, basis);
    assert.equal(tags(folded[0], 'summary')[0].textContent, 'External email security notice');
    // The banner text is kept verbatim inside the disclosure, including its line break.
    assert.equal(tags(folded[0], 'p')[0].textContent, 'EXTERNAL EMAIL / COURRIEL EXTERNE \nExercise caution when opening attachments or clicking on links / Faites preuve de prudence si vous\nouvrez une pièce jointe ou cliquez sur un lien');
    const body = byClass(parsed, 'p', 'source-text')[0].textContent;
    // The reading-basis label stays in front of the body; nothing else is added.
    assert.equal(body, `${basis === 'inference' ? 'Generated description: ' : ''}Ms. Sample:\nPlease see the attached briefing.`, basis);
    assert.equal(/EXTERNAL EMAIL/.test(body), false, basis);
  }
  // Outlook's other banner shape folds too.
  const outlook = sealedFixture(a => {
    const email = blockLike(a, a.blocks[1], 'p1:email:outlook', 1);
    email.kind = 'email';
    email.content = {fields: [{label: 'From', value: value('Sender')}],
      body: {basis: 'transcription', text: 'CAUTION: This e-mail originated from outside of the organization. Do not click links or open attachments unless you recognize the sender and know the content is safe.\n\nBody line.'}};
    a.blocks = [email]; a.residuals = []; a.aliases = {};
  });
  const outlookParsed = doc(await renderRecord(outlook));
  assert.equal(byClass(outlookParsed, 'details', 'email-banner').length, 1);
  assert.equal(byClass(outlookParsed, 'p', 'source-text')[0].textContent, 'Body line.');
});

test('banner folding never cuts a line out of prose or across a paragraph break (#177 review)', async () => {
  const build = (text) => sealedFixture(a => {
    const email = blockLike(a, a.blocks[1], 'p1:email:guard', 1);
    email.kind = 'email';
    email.content = {fields: [{label: 'From', value: value('Sender')}], body: {basis: 'transcription', text}};
    a.blocks = [email]; a.residuals = []; a.aliases = {};
  });
  // The same words mid-sentence are prose, not a banner: nothing is folded or re-broken.
  const prose = 'IT asked us to remove the EXTERNAL EMAIL / COURRIEL EXTERNE notice from internal forwards.';
  const proseParsed = doc(await renderRecord(build(prose)));
  assert.equal(byClass(proseParsed, 'details', 'email-banner').length, 0);
  assert.equal(byClass(proseParsed, 'p', 'source-text')[0].textContent, prose);
  // An Outlook banner whose wording is not the known sentence is left exactly as extracted: the
  // matcher may not swallow the paragraph that follows it to find an end it does not have.
  const body = 'CAUTION: This email originated from outside of the organization. Do not click links or open attachments.\n\nHi Jane, do you recognize the sender of that memo?';
  const bodyParsed = doc(await renderRecord(build(body)));
  assert.equal(byClass(bodyParsed, 'details', 'email-banner').length, 0);
  assert.equal(byClass(bodyParsed, 'p', 'source-text')[0].textContent, body);
  // A body that prints two banners folds both of them.
  const two = 'EXTERNAL EMAIL / COURRIEL EXTERNE\n\nFirst paragraph.\n\nEXTERNAL EMAIL / COURRIEL EXTERNE\n\nSecond paragraph.';
  const twoParsed = doc(await renderRecord(build(two)));
  const folded = byClass(twoParsed, 'details', 'email-banner');
  assert.equal(folded.length, 2);
  assert.deepEqual(byClass(twoParsed, 'p', 'source-text').map(p => p.textContent), [
    'First paragraph.\n\nSecond paragraph.', 'EXTERNAL EMAIL / COURRIEL EXTERNE', 'EXTERNAL EMAIL / COURRIEL EXTERNE',
  ]);
  // The English-only caution line folds with the label; the whole banner is one disclosure.
  const englishOnly = '** EXTERNAL EMAIL / COURRIEL EXTERNE **\nExercise caution when opening attachments or clicking on links.\n\nBody text.';
  const englishParsed = doc(await renderRecord(build(englishOnly)));
  assert.equal(tags(byClass(englishParsed, 'details', 'email-banner')[0], 'p')[0].textContent,
    '** EXTERNAL EMAIL / COURRIEL EXTERNE **\nExercise caution when opening attachments or clicking on links.');
  assert.equal(byClass(englishParsed, 'p', 'source-text')[0].textContent, 'Body text.');
  // The same caution sentence on the label's own line also folds (the printed one-line shape).
  const oneLine = '** EXTERNAL EMAIL / COURRIEL EXTERNE ** Exercise caution when opening attachments or clicking on links / Faites preuve de prudence si vous ouvrez une piece jointe ou cliquez sur un lien Hello, sequencing results are attached.';
  const oneLineParsed = doc(await renderRecord(build(oneLine)));
  assert.match(tags(byClass(oneLineParsed, 'details', 'email-banner')[0], 'p')[0].textContent,
    /Exercise caution when opening attachments or clicking on links \/ Faites preuve de prudence/);
  assert.equal(byClass(oneLineParsed, 'p', 'source-text')[0].textContent, 'Hello, sequencing results are attached.');
  // Windows line endings fold the same way in both branches.
  const crlf = 'EXTERNAL EMAIL / COURRIEL EXTERNE\r\nExercise caution when opening attachments or clicking on links.\r\n\r\nBody text.';
  const crlfParsed = doc(await renderRecord(build(crlf)));
  assert.match(tags(byClass(crlfParsed, 'details', 'email-banner')[0], 'p')[0].textContent, /Exercise caution/);
  assert.equal(byClass(crlfParsed, 'p', 'source-text')[0].textContent, 'Body text.');
  // …and Outlook's branch still refuses to cross a CRLF blank line.
  const crlfIncomplete = 'CAUTION: This email originated from outside of the organization. Do not click links or open attachments.\r\n\r\nHi Jane, do you recognize the sender of that memo?';
  const crlfIncompleteParsed = doc(await renderRecord(build(crlfIncomplete)));
  assert.equal(byClass(crlfIncompleteParsed, 'details', 'email-banner').length, 0);
  // The HTML parser normalises CRLF to LF; nothing else about the text changes.
  assert.equal(byClass(crlfIncompleteParsed, 'p', 'source-text')[0].textContent, crlfIncomplete.replace(/\r\n/g, '\n'));
  // A label that is only the start of a longer sentence is prose, not a banner.
  const labelOnly = 'EXTERNAL EMAIL / COURRIEL EXTERNE banners are added by IT.';
  const labelOnlyParsed = doc(await renderRecord(build(labelOnly)));
  assert.equal(byClass(labelOnlyParsed, 'details', 'email-banner').length, 0);
  assert.equal(byClass(labelOnlyParsed, 'p', 'source-text')[0].textContent, labelOnly);
  // Two banners and no body text: the inference label appears exactly once.
  const inference = sealedFixture(a => {
    const email = blockLike(a, a.blocks[1], 'p1:email:inference-only', 1);
    email.kind = 'email';
    email.content = {fields: [{label: 'From', value: value('Sender')}],
      body: {basis: 'inference', text: 'EXTERNAL EMAIL / COURRIEL EXTERNE\n\nEXTERNAL EMAIL / COURRIEL EXTERNE'}};
    a.blocks = [email]; a.residuals = []; a.aliases = {};
  });
  const inferenceParsed = doc(await renderRecord(inference));
  const label = tags(inferenceParsed, 'span').filter(n => cls(n, 'label')).length;
  assert.equal(label, 1, 'the Generated description label appears exactly once');
});

test('a body without a printed banner is left exactly as extracted, never re-broken', async () => {
  const text = 'Ms. Sample:\n\nEXTERNAL EMAIL / COURRIEL EXTERNE\n\nOur discussion about un lien in the report continues.\n\nRegards.';
  const artifact = sealedFixture(a => {
    const email = blockLike(a, a.blocks[1], 'p1:email:plain', 1);
    email.kind = 'email';
    email.content = {fields: [{label: 'From', value: value('Sender')}], body: {basis: 'transcription', text}};
    a.blocks = [email]; a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  // The label folds; the sentence after it is body text and stays in the paragraph, whole.
  const folded = byClass(parsed, 'details', 'email-banner');
  assert.equal(folded.length, 1);
  assert.equal(tags(folded[0], 'p')[0].textContent, 'EXTERNAL EMAIL / COURRIEL EXTERNE');
  const body = byClass(parsed, 'p', 'source-text')[0].textContent;
  assert.match(body, /Our discussion about un lien in the report continues\./);
  assert.match(body, /^Ms\. Sample:/);
});

test('a weak-reading page carries one plain-text unverified banner, not a label on every passage', async () => {
  const artifact = sealedFixture(a => {
    const p = a.blocks[1];
    a.quality = {...a.quality, ocr_quality: 'weak_ocr', public_warning: []};
    a.blocks = [blockLike(a, p, 'w-1', 1), blockLike(a, p, 'w-2', 1)];
    for (const b of a.blocks) b.quality = {...b.quality, ocr_quality: 'weak_ocr', public_warning: []};
    a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  const labels = byClass(parsed, 'p', 'page-unverified');
  assert.equal(labels.length, 1, 'one page-level banner, never repeated per block');
  assert.equal(labels[0].getAttribute('id'), 'p1-unverified');
  assert.equal(labels[0].getAttribute('role'), 'note');
  assert.equal(labels[0].textContent, 'Text not verified: read automatically from a scan. Check this page in the PDF before quoting it.');
  assert.equal(byClass(parsed, 'p', 'block-unverified').length, 0, 'no per-block visual warning spam');
  for (const b of artifact.blocks) {
    const section = byId(parsed, 'section', b.id);
    assert.equal(section.getAttribute('data-quality'), 'weak_ocr');
    assert.equal(section.getAttribute('aria-describedby'), 'p1-unverified');
    // The citation card revealed by a #b- deep link keeps standalone unverified-text integrity.
    const cite = byClass(section, 'div', 'passage-cite')[0];
    const passageLabel = byClass(cite, 'p', 'passage-cite__unverified')[0];
    assert.ok(passageLabel, 'deep-link citation card carries the passage-level unverified label');
    assert.equal(passageLabel.textContent, 'Text not verified: read automatically from a scan. Check this passage in the PDF before quoting it.');
  }
  // A weak passage that already shows its own status line (it differs from the page's common
  // reading) gets the status text instead, with no page banner and no duplicate notice.
  const mixed = sealedFixture(a => {
    const p = a.blocks[1];
    a.quality = {...a.quality, ocr_quality: 'good_ocr', public_warning: []};
    a.blocks = [blockLike(a, p, 'g-a', 1), blockLike(a, p, 'g-b', 1), blockLike(a, p, 'w-c', 1)];
    for (const b of a.blocks) b.quality = {...b.quality, ocr_quality: 'good_ocr', public_warning: []};
    a.blocks[2].quality = {...a.blocks[2].quality, ocr_quality: 'weak_ocr'};
    a.residuals = []; a.aliases = {};
  });
  const mixedParsed = doc(await renderRecord(mixed));
  assert.equal(byClass(mixedParsed, 'p', 'page-unverified').length, 0, 'mixed-quality page has no common weak banner');
  const weakBlock = byId(mixedParsed, 'section', mixed.blocks[2].id);
  assert.ok(byClass(weakBlock, 'p', 'block-status').length === 1, 'the differing passage shows its own status line');
  assert.equal(byClass(weakBlock, 'p', 'block-unverified').length, 0, 'and does not also repeat the label');
  assert.equal(weakBlock.getAttribute('aria-describedby'), null);
  assert.equal(byClass(byId(mixedParsed, 'section', mixed.blocks[0].id), 'p', 'block-unverified').length, 0);
  assert.equal(byId(mixedParsed, 'section', mixed.blocks[0].id).getAttribute('aria-describedby'), null);
});

test('a line the PDF prints at the edge of many pages is noted, never dropped or read as data', async () => {
  const text = 'Intended for Public Release';
  const artifact = sealedFixture(a => {
    const p = a.blocks[1];
    a.blocks = [];
    for (const page of [1, 2, 3, 4, 5]) {
      // The same line opens and closes every page of this small record.
      const head = blockLike(a, p, `stamp-${page}`, page), mid = blockLike(a, p, `mid-${page}`, page);
      head.content = {...head.content, text};
      mid.content = {...mid.content, text};
      const tail = blockLike(a, p, `tail-${page}`, page);
      tail.content = {...tail.content, text};
      a.blocks.push(head, mid, tail);
    }
    const once = blockLike(a, p, 'once', 6);
    once.content = {...once.content, text: 'Only on this page'};
    a.blocks.push(once);
    a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  const stamped = byClass(parsed, 'section', 'block--stamp');
  assert.equal(stamped.length, 10, 'the first and last block of each of the five pages');
  for (const section of stamped) {
    assert.equal(byClass(section, 'p', 'source-text')[0].textContent, text, 'the printed line is kept verbatim');
    assert.equal(byClass(section, 'p', 'printed-stamp-note')[0].textContent, 'The same line is printed at the edge of 5 pages of this PDF.');
  }
  // The identical paragraph in the middle of each page is body text carrying the same words: it
  // is not marked, so marking is by block id, never by text alone.
  for (const page of [1, 2, 3, 4, 5]) {
    const mid = byId(parsed, 'section', artifact.blocks[(page - 1) * 3 + 1].id);
    assert.equal(cls(mid, 'block--stamp'), false);
    assert.equal(byClass(mid, 'p', 'printed-stamp-note').length, 0);
    assert.equal(byClass(mid, 'p', 'source-text')[0].textContent, text);
  }
  // One-off lines are ordinary text.
  const once = byId(parsed, 'section', artifact.blocks[artifact.blocks.length - 1].id);
  assert.equal(cls(once, 'block--stamp'), false);
  assert.equal(byClass(once, 'p', 'printed-stamp-note').length, 0);
});

test('flattened table lines keep their text, say the labels are not a checked header row, and add no table', async () => {
  const flat = 'PLATENUMBER      REJECTIONTYPE\nGTAIL            Unavailable\nFENSE            Unavailable';
  const artifact = sealedFixture(a => {
    const b = blockLike(a, a.blocks[1], 'p3:r1', 3);
    b.content = {...b.content, text: flat};
    b.quality = {...b.quality, ocr_quality: 'weak_ocr', public_warning: ['flattened_table']};
    a.quality = {...a.quality, ocr_quality: 'weak_ocr', public_warning: ['flattened_table']};
    a.blocks = [b]; a.residuals = []; a.aliases = {};
  });
  const parsed = doc(await renderRecord(artifact));
  const note = byClass(parsed, 'p', 'flattened-table-note');
  assert.equal(note.length, 1);
  assert.match(note[0].textContent, /^A table on this page was flattened into these lines\. The printed column labels are one of the lines, not a checked header row\.$/);
  assert.equal(tags(byId(parsed, 'div', 'document-text'), 'table').length, 0, 'nothing is re-flowed into a table');
  assert.equal(byClass(parsed, 'p', 'source-text')[0].textContent, flat, 'the printed lines are unchanged');
});

test('printed labels encoded as data cells are never promoted to a header row', () => {
  const cell = (id, row, column, role, text) => ({id, row, column, rowspan: 1, colspan: 1, role, headers: [], unit: '', data: value(text)});
  const c = {title: 'Plate list', row_count: 2, column_count: 2, notes: [], cells: [
    cell('cell-0', 0, 0, 'data', 'PLATENUMBER'), cell('cell-1', 0, 1, 'data', 'REJECTIONTYPE'),
    cell('cell-2', 1, 0, 'data', 'GTAIL'), cell('cell-3', 1, 1, 'data', 'Unavailable')
  ]};
  const parsed = doc(renderTable(c, id));
  assert.equal(tags(parsed, 'thead').length, 0);
  assert.equal(tags(parsed, 'th').length, 0);
  const rows = tags(tags(parsed, 'tbody')[0], 'tr');
  assert.deepEqual(rows.map(r => Array.from(r.getElementsByTagName('td')).map(td => td.textContent)), [['PLATENUMBER', 'REJECTIONTYPE'], ['GTAIL', 'Unavailable']]);
});

test('the standalone link types named in #177 keep a real tap target in the sheet', () => {
  const css = readFileSync(new URL('../record-artifact.css', import.meta.url), 'utf8');
  const rule = (selector) => css.split('\n').find(line => line.includes(selector) && line.includes('min-block-size'));
  for (const selector of ['.block-unresolved .unresolved-note a', '.cell-evidence-head a', '.page-band a']) {
    assert.match(rule(selector) ?? '', /min-block-size: 2\.25rem/, selector);
    assert.match(rule(selector) ?? '', /display: inline-flex/, selector);
  }
  // The phone container query lifts the same three to the 44px target.
  const phone = css.indexOf('@container record (inline-size < 40rem) {');
  assert.ok(phone > 0, 'the narrow container query exists');
  // Walk braces from the query's opening brace to find where its block ends.
  let depth = 0, end = -1;
  for (let i = css.indexOf('{', phone); i < css.length; i++) {
    if (css[i] === '{') depth++;
    else if (css[i] === '}' && --depth === 0) { end = i; break; }
  }
  const bump = css.indexOf('.block-unresolved .unresolved-note a, .cell-evidence-head a, .page-band a { min-block-size: var(--target-min); }');
  assert.ok(bump > phone && bump < end, 'the 44px bump sits inside the narrow container query');
});
