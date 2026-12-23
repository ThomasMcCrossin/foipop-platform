import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { DOMParser } from '@xmldom/xmldom';
import { renderRecord } from '../dist/render.js';
import { validateArtifact, digest, blockId } from '../dist/validate.js';

const css = readFileSync(new URL('../record-artifact.css', import.meta.url), 'utf8');
const fixture = () => JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url), 'utf8'));
const seal = a => { const {artifact_version, ...rest} = a; a.artifact_version = digest(rest); return a; };
const doc = html => new DOMParser().parseFromString(html, 'text/html');
const tags = (node, name) => Array.from(node.getElementsByTagName(name));
const cls = (node, name) => (node.getAttribute('class') || '').split(/\s+/).includes(name);
const byClass = (node, tag, name) => tags(node, tag).filter(n => cls(n, name));

function mkBlock(a, page, selector, kind, content, qualityOverride = {}) {
  const source = {...a.blocks[0].source, page_number: page, selector};
  return {
    id: blockId(a.record_id, source),
    kind,
    source,
    evidence_refs: a.blocks[0].evidence_refs,
    quality: {...a.blocks[0].quality, ...qualityOverride},
    content,
  };
}

test('W5-B #1: desktop .page-head is never sticky (0px scan occlusion)', () => {
  assert.match(css, /\.page-head\s*\{\s*position:\s*static;\s*\}/);
  assert.doesNotMatch(css, /\.page-head\s*\{[^}]*position:\s*sticky/);
});

test('W5-B #2: ordered list preserves start=N and suppresses doubled markers while keeping amber-rail clearance', async () => {
  const a = fixture();
  const weak = {ocr_quality: 'weak_ocr', confidence_bucket: 'medium', status: 'candidate', public_warning: []};
  a.quality = {...weak};
  a.blocks = [
    mkBlock(a, 194, 'p194:list:rec', 'list', {
      ordered: true,
      start: 2,
      items: [
        {basis: 'transcription', text: 'Elaborate high impact practices of collaborative professionalism'},
        {basis: 'transcription', text: 'Develop a specific network design for circulating professional knowledge and practice.'},
      ],
    }, weak),
    mkBlock(a, 194, 'p194:list:default', 'list', {
      ordered: true,
      items: [
        {basis: 'transcription', text: 'First item'},
        {basis: 'transcription', text: 'Second item'},
      ],
    }, weak),
    mkBlock(a, 194, 'p194:list:source-num-ul', 'list', {
      ordered: false,
      items: [
        {basis: 'transcription', text: '1. Head south on Dr Bernie MacDonald Dr'},
        {basis: 'transcription', text: '2. Turn right onto Pictou Rd/NS-4 W'},
      ],
    }, weak),
    mkBlock(a, 194, 'p194:list:source-num-ol', 'list', {
      ordered: true,
      items: [
        {basis: 'transcription', text: '2) Recommendation two verbatim'},
        {basis: 'transcription', text: '3) Recommendation three verbatim'},
      ],
    }, weak),
  ];
  a.residuals = [];
  a.aliases = {};
  validateArtifact(seal(a));
  const html = await renderRecord(a);
  const parsed = doc(html);
  const ols = tags(parsed, 'ol').filter(n => !n.parentNode || !cls(n.parentNode, 'details'));
  // Find the two rendered <ol> blocks inside #page-194
  const page194 = tags(parsed, 'section').find(s => s.getAttribute('id') === 'page-194');
  const pageOls = tags(page194, 'ol');
  assert.equal(pageOls.length, 3);
  assert.equal(pageOls[0].getAttribute('start'), '2');
  assert.equal(pageOls[0].getAttribute('class') || '', '');
  assert.equal(pageOls[1].getAttribute('start') || '', '');
  assert.equal(pageOls[2].getAttribute('start'), '2');
  assert.ok(cls(pageOls[2], 'list--source-numbered'));
  assert.equal(tags(pageOls[2], 'li')[0].textContent, '2) Recommendation two verbatim');

  const pageUls = tags(page194, 'ul');
  assert.equal(pageUls.length, 1);
  assert.ok(cls(pageUls[0], 'list--source-numbered'));
  assert.equal(tags(pageUls[0], 'li')[0].textContent, '1. Head south on Dr Bernie MacDonald Dr');

  // CSS gives ordered and unordered lists explicit clearance past the weak_ocr amber rail.
  assert.match(css, /\.block:is\(\[data-quality="weak_ocr"\],\s*\[data-quality="poor_ocr"\],\s*\[data-quality="unusable_ocr"\]\)\s*>\s*ol\s*\{\s*padding-inline-start:\s*calc\(var\(--s-xs\)\s*\+\s*2\.5rem\)/);
  assert.match(css, /\.block:is\(\[data-quality="weak_ocr"\],\s*\[data-quality="poor_ocr"\],\s*\[data-quality="unusable_ocr"\]\)\s*>\s*ul\s*\{\s*padding-inline-start:\s*calc\(var\(--s-xs\)\s*\+\s*1\.5rem\)/);
});

test('W5-B #3: wide desktop Side-by-side breaks out up to 87.5rem/96vw and keeps landscape scans side-by-side', () => {
  assert.match(css, /@media\s*\(width\s*>=\s*64rem\)/);
  assert.match(css, /inline-size:\s*min\(96vw,\s*87\.5rem\)/);
  // Landscape scans must sit genuinely side-by-side (5fr 7fr), never stacked with order: -1 or 1fr.
  assert.match(css, /\.pdf-page:has\(input\[value="both"\]:checked\):has\(\.page-scan--land\)\s*\.page-views\s*\{\s*grid-template-columns:\s*minmax\(0,\s*5fr\)\s*minmax\(0,\s*7fr\)/);
  assert.doesNotMatch(css, /\.page-scan--land\s*\{\s*order:\s*-1/);
});

test('W5-B #4: Rotate 90° scan toolbar is zero-JS, accessible, CSP-safe, and unique per page occurrence', async () => {
  const a = fixture();
  a.blocks = [
    mkBlock(a, 2, 'p2:p1', 'paragraph', {basis: 'transcription', text: 'Section 20 boilerplate letter.'}),
    mkBlock(a, 377, 'p377:p1', 'paragraph', {basis: 'transcription', text: 'Retaining wall elevation.'}),
    mkBlock(a, 2, 'p2:p2-repeat', 'paragraph', {basis: 'transcription', text: 'Reappearing page 2 block.'}),
  ];
  a.residuals = [];
  a.aliases = {};
  const html = await renderRecord(seal(a), '/assets/record-artifact.css', {}, [], [], [
    {page: 2, width: 1600, height: 1236, prefer_scan_default: true},
    {page: 377, width: 2400, height: 1500, prefer_scan_default: true},
  ]);
  assert.doesNotMatch(html, /<script\b/i);
  assert.doesNotMatch(html, /\sstyle="/);
  const parsed = doc(html);
  const rotates = byClass(parsed, 'div', 'scan-rotate');
  assert.equal(rotates.length, 3);
  // First page 2 occurrence uses rot-p2-*, repeated occurrence uses rot-p2-2-* (no duplicate IDs).
  const ids = tags(parsed, 'input').map(i => i.getAttribute('id')).filter(Boolean);
  assert.equal(new Set(ids).size, ids.length, 'every rotate radio id is unique');
  assert.ok(ids.includes('rot-p2-0') && ids.includes('rot-p2-90') && ids.includes('rot-p2-180') && ids.includes('rot-p2-270'));
  assert.ok(ids.includes('rot-p2-2-0'));
  // Labels cycle 0 -> 90 -> 180 -> 270 -> 0.
  const firstLabels = tags(rotates[0], 'label');
  assert.deepEqual(firstLabels.map(l => l.getAttribute('for')), ['rot-p2-90', 'rot-p2-180', 'rot-p2-270', 'rot-p2-0']);
  assert.match(firstLabels[0].textContent, /Rotate 90°/);
  // Wide CAD sheet (2400x1500, aspect 1.6 > 1.45) gets both --land and --wide classes.
  const figures = byClass(parsed, 'figure', 'page-scan');
  assert.ok(cls(figures[0], 'page-scan--land') && !cls(figures[0], 'page-scan--wide'));
  assert.ok(cls(figures[1], 'page-scan--land') && cls(figures[1], 'page-scan--wide'));
});

test('W5-B #5: .pdf-page uses content-visibility:auto with safe block-size containment and print/target overrides', () => {
  assert.match(css, /\.pdf-page\s*\{[^}]*content-visibility:\s*auto;[^}]*contain-intrinsic-block-size:\s*auto 900px;/s);
  assert.match(css, /\.pdf-page:target,\s*\.pdf-page:has\(:target\)\s*\{\s*content-visibility:\s*visible;\s*\}/);
  assert.match(css, /@media print\s*\{[\s\S]*\.pdf-page\s*\{\s*content-visibility:\s*visible;\s*contain-intrinsic-block-size:\s*none;\s*\}/);
  // Never introduce banned CSS tokens.
  assert.doesNotMatch(css, /line-clamp|outline:\s*none|overflow:\s*hidden/);
});

test('W5-B #6: VLM image captions are quarantined as unverified machine image notes without dropping provenance or text', async () => {
  const a = fixture();
  const weak = {ocr_quality: 'weak_ocr', confidence_bucket: 'medium', status: 'candidate', public_warning: []};
  const mapCaption = '[Image: A detailed street map of Truro, Nova Scotia, Canada. Highway 101 and the Truro River are visible.]';
  a.blocks = [
    mkBlock(a, 116, 'p116:p1', 'paragraph', {basis: 'transcription', text: 'Page 134'}, weak),
    mkBlock(a, 116, 'p116:p2', 'paragraph', {basis: 'transcription', text: '[Image: Google logo]'}, weak),
    mkBlock(a, 116, 'p116:p3', 'paragraph', {basis: 'transcription', text: mapCaption}, weak),
    mkBlock(a, 116, 'p116:h1', 'heading', {basis: 'transcription', level: 1, text: '[Image: Map banner header]'}, weak),
    mkBlock(a, 116, 'p116:h2', 'heading', {basis: 'transcription', level: 2, text: 'Driving directions'}, weak),
    mkBlock(a, 116, 'p116:mixed', 'paragraph', {basis: 'transcription', text: 'Before map.\n[Image: Inset arrow]\nAfter map.'}, weak),
    mkBlock(a, 116, 'p116:inf', 'paragraph', {basis: 'inference', text: 'Model description of visual layout.'}, weak),
  ];
  // Also ensure repeated [Image: Logo] across 5 pages never becomes a printed-edge stamp.
  for (let p = 1; p <= 5; p++) {
    a.blocks.push(mkBlock(a, p, `p${p}:logo`, 'paragraph', {basis: 'transcription', text: '[Image: Nova Scotia logo]'}, {ocr_quality: 'good_ocr', confidence_bucket: 'high', status: 'validated', public_warning: []}));
    a.blocks.push(mkBlock(a, p, `p${p}:body`, 'paragraph', {basis: 'transcription', text: `Body text on page ${p} with enough prose.`}, {ocr_quality: 'good_ocr', confidence_bucket: 'high', status: 'validated', public_warning: []}));
  }
  a.residuals = [];
  a.aliases = {};
  const html = await renderRecord(seal(a), '/assets/record-artifact.css', {}, [], [], [
    {page: 116, width: 1000, height: 1400},
    {page: 1, width: 1000, height: 1400},
  ]);
  const parsed = doc(html);
  const page116 = tags(parsed, 'section').find(s => s.getAttribute('id') === 'page-116');
  const notes = byClass(page116, 'details', 'vlm-image-note');
  assert.equal(notes.length, 5, 'Google logo, map caption, VLM heading, mixed inline VLM line, and inference paragraph are all quarantined');
  for (const n of notes) {
    assert.match(tags(n, 'summary')[0].textContent, /Unverified machine image note/);
    assert.match(tags(n, 'summary')[0].textContent, /verify against original scan/);
    // Hallucinated place names never appear in summary chrome.
    assert.doesNotMatch(tags(n, 'summary')[0].textContent, /Highway 101|Truro River/);
  }
  // Full verbatim text stays intact inside the disclosure for transparency & provenance.
  assert.ok(html.includes(mapCaption));
  assert.ok(html.includes('Before map.') && html.includes('After map.'));
  assert.ok(html.includes('Generated description:'));
  // VLM caption heading never rendered as <h4>, and real heading after it lands cleanly on <h4> (no skip!).
  const page116Headings = Array.from(page116.getElementsByTagName('*'))
    .filter(n => /^h[1-6]$/.test(n.tagName.toLowerCase()))
    .map(n => `${n.tagName.toLowerCase()}:${n.textContent}`);
  assert.deepEqual(page116Headings, ['h3:PDF page 116', 'h4:Driving directions']);
  // Repeated [Image: Nova Scotia logo] across 5 pages is NEVER marked as a printed page stamp,
  // and page 1 (good_ocr + high confidence) still gets .scan-cue because of the VLM note!
  assert.equal(byClass(parsed, 'p', 'printed-stamp-note').length, 0);
  const page1 = tags(parsed, 'section').find(s => s.getAttribute('id') === 'page-1');
  assert.equal(byClass(page1, 'p', 'scan-cue').length, 1);
});
