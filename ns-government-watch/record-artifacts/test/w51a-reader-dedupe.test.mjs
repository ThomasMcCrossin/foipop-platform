import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { DOMParser } from '@xmldom/xmldom';
import { renderRecord } from '../dist/render.js';
import { digest, blockId } from '../dist/validate.js';

const fixture = () => JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url)));
const seal = a => { const {artifact_version, ...rest} = a; a.artifact_version = digest(rest); return a; };
const doc = html => new DOMParser().parseFromString(html, 'text/html');
const tags = (node, tag) => Array.from(node.getElementsByTagName(tag));
const cls = (node, name) => (node.getAttribute('class') || '').split(/\s+/).includes(name);
const byClass = (node, tag, name) => tags(node, tag).filter(n => cls(n, name));
const byId = (parsed, tag, id) => tags(parsed, tag).find(n => n.getAttribute('id') === id);
const pageSection = (parsed, n) => byId(parsed, 'section', `page-${n}`);

function mkBlock(a, template, page, selector, kind, content, quality = {}) {
  const source = {...template.source, page_number: page, selector};
  return {
    id: blockId(a.record_id, source),
    kind,
    source,
    evidence_refs: template.evidence_refs,
    quality: {...template.quality, ...quality},
    content,
  };
}

test('#188: a multi-block weak-OCR page gets one unverified banner and one flattened-table note (not per block)', async () => {
  const a = fixture();
  const p = a.blocks[1];
  const weakFlat = {ocr_quality: 'weak_ocr', confidence_bucket: 'medium', status: 'candidate', public_warning: ['flattened_table']};
  const prose = text => ({basis: 'transcription', text});
  a.quality = {...a.quality, ...weakFlat};
  a.blocks = [
    mkBlock(a, p, 143, 'p143:folio', 'paragraph', prose('155'), weakFlat),
    mkBlock(a, p, 143, 'p143:vlm-inference', 'paragraph', {basis: 'inference', text: 'Model description of the page layout.'}, weakFlat),
    mkBlock(a, p, 143, 'p143:vlm-caption', 'paragraph', prose('[Image: A scanned form with handwritten notes.]'), weakFlat),
    mkBlock(a, p, 143, 'p143:prose-1', 'paragraph', prose('PLATENUMBER      REJECTIONTYPE\nGTAIL            Unavailable'), weakFlat),
    mkBlock(a, p, 143, 'p143:prose-2', 'paragraph', prose('FENSE            Unavailable'), weakFlat),
  ];
  a.residuals = [];
  a.aliases = {};
  const html = await renderRecord(seal(a));
  assert.doesNotMatch(html, /\sstyle="/);
  const parsed = doc(html);
  const banners = byClass(parsed, 'p', 'page-unverified');
  assert.equal(banners.length, 1, 'one banner for the whole weak page');
  assert.equal(banners[0].getAttribute('id'), 'p143-unverified');
  assert.equal(banners[0].getAttribute('role'), 'note');
  assert.equal(banners[0].textContent, 'Text not verified: read automatically from a scan. Check this page in the PDF before quoting it.');
  assert.equal(byClass(parsed, 'p', 'block-unverified').length, 0, 'no per-block unverified spam');
  const flatNotes = byClass(parsed, 'p', 'flattened-table-note');
  assert.equal(flatNotes.length, 1, 'one flattened-table note for the whole page');
  assert.equal(flatNotes[0].textContent, 'A table on this page was flattened into these lines. The printed column labels are one of the lines, not a checked header row.');
  // It sits at the top of the page's text pane, before the blocks.
  const page = pageSection(parsed, 143);
  const firstBlock = byClass(page, 'section', 'block')[0];
  assert.ok(firstBlock);
  const order = Array.from(page.getElementsByTagName('*'));
  assert.ok(order.indexOf(banners[0]) < order.indexOf(firstBlock));
  assert.ok(order.indexOf(flatNotes[0]) < order.indexOf(firstBlock));
  // VLM notes are excluded from the described-by association; every other weak block points at the banner.
  for (const b of a.blocks) {
    const section = byId(parsed, 'section', b.id);
    assert.equal(section.getAttribute('data-quality'), 'weak_ocr', 'the amber rail cue stays on every weak block');
    const vlm = b.content.basis === 'inference' || /^\s*\[Image:/.test(b.content.text);
    if (vlm) {
      assert.equal(section.getAttribute('aria-describedby'), null, 'collapsed VLM note does not point at the page banner');
    } else {
      assert.equal(section.getAttribute('aria-describedby'), 'p143-unverified');
      const cite = byClass(section, 'div', 'passage-cite')[0];
      assert.ok(byClass(cite, 'p', 'passage-cite__unverified')[0], 'deep-link citation keeps the unverified passage label');
    }
  }
});

test('#188: repeated page occurrence uses a unique unverified banner ID', async () => {
  const a = fixture();
  const p = a.blocks[1];
  const weak = {ocr_quality: 'weak_ocr', confidence_bucket: 'medium', status: 'candidate', public_warning: []};
  const strong = {ocr_quality: 'good_ocr', confidence_bucket: 'high', status: 'validated', public_warning: []};
  const prose = text => ({basis: 'transcription', text});
  a.quality = {...a.quality, ...weak};
  a.blocks = [
    mkBlock(a, p, 143, 'p143:first-a', 'paragraph', prose('First occurrence passage A.'), weak),
    mkBlock(a, p, 143, 'p143:first-b', 'paragraph', prose('First occurrence passage B.'), weak),
    mkBlock(a, p, 1, 'p1:between', 'paragraph', prose('Intervening page.'), strong),
    mkBlock(a, p, 143, 'p143:second-a', 'paragraph', prose('Second occurrence passage A.'), weak),
    mkBlock(a, p, 143, 'p143:second-b', 'paragraph', prose('Second occurrence passage B.'), weak),
  ];
  a.residuals = [];
  a.aliases = {};
  const parsed = doc(await renderRecord(seal(a)));
  const banners = byClass(parsed, 'p', 'page-unverified');
  assert.equal(banners.length, 2);
  assert.deepEqual(banners.map(b => b.getAttribute('id')), ['p143-unverified', 'p143-2-unverified']);
  const ids = tags(parsed, '*').map(n => n.getAttribute('id')).filter(Boolean);
  assert.equal(new Set(ids).size, ids.length, 'every DOM id is unique across repeated page occurrences');
  assert.equal(byId(parsed, 'section', a.blocks[0].id).getAttribute('aria-describedby'), 'p143-unverified');
  assert.equal(byId(parsed, 'section', a.blocks[3].id).getAttribute('aria-describedby'), 'p143-2-unverified');
});

test('#188: a page with a structured HTML table suppresses flattened-table badges and the scan flattened note', async () => {
  const a = fixture();
  const p = a.blocks[1];
  const tableTemplate = a.blocks[2];
  const weakFlat = {ocr_quality: 'weak_ocr', confidence_bucket: 'medium', status: 'candidate', public_warning: ['flattened_table']};
  const prose = text => ({basis: 'transcription', text});
  a.quality = {...a.quality, ...weakFlat};
  a.blocks = [
    mkBlock(a, p, 107, 'p107:folio', 'paragraph', prose('Page 130'), weakFlat),
    mkBlock(a, tableTemplate, 107, 'p107:table', 'table', structuredClone(tableTemplate.content), weakFlat),
    mkBlock(a, p, 43, 'p43:folio', 'paragraph', prose('Page 42'), weakFlat),
    mkBlock(a, tableTemplate, 43, 'p43:table', 'table', structuredClone(tableTemplate.content), weakFlat),
  ];
  a.residuals = [];
  a.aliases = {};
  const scans = [
    {page: 107, width: 800, height: 1000, quality_note: 'Parts of this page are blacked out; check the original scan. Table or multi-column layout was flattened; rows and columns may be mixed up.'},
    {page: 43, width: 800, height: 1000, quality_note: 'Table or multi-column layout was flattened; rows and columns may be mixed up.'},
  ];
  const html = await renderRecord(seal(a), '/assets/record-artifact.css', {}, [], [], scans);
  assert.doesNotMatch(html, /\sstyle="/);
  const parsed = doc(html);
  assert.equal(byClass(parsed, 'p', 'flattened-table-note').length, 0, 'no flattened-table badge on a page that rendered a real table');
  for (const pageNum of [107, 43]) {
    const page = pageSection(parsed, pageNum);
    const head = tags(page, 'header')[0];
    assert.doesNotMatch(head.textContent, /Table or multi-column layout was flattened/i, `page ${pageNum} header drops the false flattened-table note`);
    assert.equal(tags(page, 'table').length, 1, `page ${pageNum} keeps its real structured HTML table intact`);
    assert.equal(byClass(page, 'p', 'page-unverified').length, 1, `page ${pageNum} has at most one unverified banner`);
    assert.equal(byClass(page, 'p', 'block-unverified').length, 0);
  }
  // Other quality-note sentences survive; a note that was only the flattened sentence disappears.
  const head107 = tags(pageSection(parsed, 107), 'header')[0];
  const note107 = byClass(head107, 'span', 'page-quality-note');
  assert.equal(note107.length, 1);
  assert.equal(note107[0].textContent, 'Parts of this page are blacked out; check the original scan.');
  const head43 = tags(pageSection(parsed, 43), 'header')[0];
  assert.equal(byClass(head43, 'span', 'page-quality-note').length, 0);
  assert.equal(byId(parsed, 'section', 'page-107').getAttribute('id'), 'page-107');
  assert.equal(byClass(parsed, 'p', 'page-unverified').map(n => n.getAttribute('id')).join(','), 'p107-unverified,p43-unverified');
});
