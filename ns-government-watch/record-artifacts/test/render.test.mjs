import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { renderRecord } from '../dist/render.js';
import { validateArtifact, digest, blockId } from '../dist/validate.js';
import { chartSpec, chartSVG, chartHold, diagramSVG } from '../dist/graphics.js';
import { safeSVG } from '../dist/svg.js';

const fixture = () => JSON.parse(readFileSync(new URL('../fixtures/record.json', import.meta.url)));
const seal = a => { const {artifact_version, ...rest} = a; a.artifact_version = digest(rest); return a; };

test('Python fixture validates, including stable source identity and version', () => {
  const a = fixture(); validateArtifact(a);
  assert.equal(blockId(a.record_id, a.blocks[0].source), a.blocks[0].id);
  a.blocks[0].content.text += ' correction';
  assert.throws(() => validateArtifact(a), /digest/);
  validateArtifact(seal(a));
});

test('full no-JS document preserves literal evidence, spans, tail and state labels', async () => {
  const a = fixture(), html = await renderRecord(a);
  assert.equal((html.match(/<article /g) || []).length, 1);
  assert.ok(html.includes('last-visible-fixture-text'));
  assert.ok(html.includes('rowspan="2"') && html.includes('colspan="2"'));
  assert.ok(html.includes('[missing]') && html.includes('[Redacted]'));
  assert.ok(html.includes('Generated description:'));
  assert.ok(html.includes('aria-label="Pages in this record"') && html.includes('>Go to a PDF page (1 page)</summary>'));
  assert.ok(html.includes('href="/records"') && html.includes('href="/methods"'));
  assert.ok(html.includes('&lt;script&gt;'));
  assert.doesNotMatch(html, /<script|foreignObject|<iframe|onload=|onclick=|page-navigation/);
  assert.equal(await renderRecord(a), html);
});

test('scatter retains quantitative x positions and has no connecting line', async () => {
  const a = fixture(), c = a.blocks[3].content, spec = chartSpec(c);
  assert.equal(spec.mark.type, 'point');
  assert.equal(spec.encoding.x.type, 'quantitative');
  assert.deepEqual(spec.data.values.map(v => v.x), [1, 100]);
  const svg = await chartSVG(c, a.blocks[3].id);
  assert.match(svg, /translate\(6.4,256\)/);
  assert.match(svg, /translate\(640,/);
  assert.doesNotMatch(svg, /aria-roledescription="line mark"/);
});

test('line gaps cannot bridge redacted or missing coordinates', () => {
  const c = fixture().blocks[3].content; c.chart_type = 'line';
  const spec = chartSpec(c);
  assert.notEqual(spec.data.values[0].segment, spec.data.values[1].segment);
  assert.equal(spec.encoding.detail.field, 'segment');
  assert.equal(spec.encoding.y.stack, null);
});

test('unsupported charts remain full tables with warning, never approximated', async () => {
  const a = fixture(); a.blocks[3].content.chart_type = 'pie';
  assert.match(chartHold(a.blocks[3].content), /not been redrawn/);
  assert.throws(() => chartSpec(a.blocks[3].content), /not been redrawn/);
  const html = await renderRecord(seal(a));
  assert.ok(html.includes('Synthetic scatter: available values'));
  assert.ok(html.includes('not been redrawn'));
});

test('typed runtime rejects unknown keys, expression, loaders, malformed values and URLs', async () => {
  for (const field of ['expr', 'expression', 'data', 'url', 'html', 'svg', 'foreignObject']) {
    const a = fixture(); a.blocks[3].content[field] = {url: 'https://example.org/private'};
    await assert.rejects(renderRecord(seal(a)), /schema/);
  }
  for (const url of ['javascript:alert(1)', '//evil.test', 'https://user:pass@example.org', 'https://example.org/?token=secret']) {
    const a = fixture(); a.official_pdf_url = url;
    await assert.rejects(renderRecord(seal(a)));
  }
  const a = fixture(); a.blocks[3].content.series[0].points[1].y.raw = 'concealed';
  await assert.rejects(renderRecord(seal(a)), /redacted/);
  const b = fixture(); b.blocks[3].content.series[0].points[0].x.value = NaN;
  assert.throws(() => validateArtifact(b), /non-finite/);
});

test('public build inputs reject paths and raw attempts without silently stripping them', () => {
  for (const input of ['/home/private/attempt.json', 'C:/private/file', 'runs/raw-attempt', '{"raw":"response"}', 'prompt words here']) {
    const a = fixture(); a.build_inputs.private_input = input;
    assert.throws(() => validateArtifact(seal(a)), /schema/);
  }
});

test('direct typed adapter entry points also validate unknown runtime JSON', async () => {
  const a = fixture(), c = a.blocks[3].content;
  c.expression = 'fetch("https://evil.test")';
  assert.throws(() => chartSpec(c), /schema/);
  await assert.rejects(chartSVG(c, a.blocks[3].id), /schema/);
  const d = a.blocks[4].content; d.nodes[0].label.raw = 'leak'; d.nodes[0].label.state = 'redacted';
  await assert.rejects(diagramSVG(d, a.blocks[4].id), /redacted|non-value/);
});

test('source-domain categorical bars and UTC axes are explicit, invalid domains rejected', async () => {
  const a = fixture(), c = a.blocks[3].content;
  c.chart_type = 'bar'; c.x_axis.scale = 'category'; c.x_axis.domain = ['Only'];
  c.series[0].points = [c.series[0].points[0]];
  c.series[0].points[0].x.value = 'Only'; c.series[0].points[0].x.raw = 'Only';
  const spec = chartSpec(c);
  assert.equal(spec.encoding.y2.datum, 0);
  assert.match(await chartSVG(c, a.blocks[3].id), /rect/);
  c.y_axis.domain = [-5, 10];
  assert.match(chartHold(c), /baseline/);
  assert.throws(() => chartSpec(c), /baseline/);
  c.y_axis.domain = [0, 10];
  c.chart_type = 'line'; c.x_axis.scale = 'time'; c.x_axis.domain = ['2024-01-01', '2024-12-31'];
  c.series[0].points[0].x.value = '2024-02-01'; c.series[0].points[0].x.raw = '2024-02-01';
  assert.equal(chartSpec(c).encoding.x.scale.type, 'utc');
  c.series[0].points[0].x.value = '2024-02-30'; c.series[0].points[0].x.raw = '2024-02-30';
  assert.throws(() => chartSpec(c), /invalid time/);
});

test('span holes, overlaps and invalid header associations fail closed', () => {
  const a = fixture(); a.blocks[2].content.cells.pop();
  assert.throws(() => validateArtifact(seal(a)), /incomplete/);
  const b = fixture(); b.blocks[2].content.cells[5].row = 2;
  assert.throws(() => validateArtifact(seal(b)), /overlap/);
  const c = fixture(); c.blocks[2].content.cells[5].headers = ['not-a-header'];
  assert.throws(() => validateArtifact(seal(c)), /header/);
});

test('SVG whitelist refuses executable and external XML, prefixes IDs deterministically', () => {
  const id = fixture().blocks[3].id;
  for (const svg of [
    '<svg><foreignObject><div>evil</div></foreignObject></svg>',
    '<svg onload="alert(1)"/>', '<svg><script>alert(1)</script></svg>',
    '<svg><image href="https://evil.test"/></svg>',
    '<svg><path fill="url(https://evil.test/paint)"/></svg>',
    '<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]><svg>&x;</svg>',
    '<svg><path style="fill:url(https://evil.test)"/></svg>'
  ]) assert.throws(() => safeSVG(svg, id));
  const svg = safeSVG('<svg xmlns="http://www.w3.org/2000/svg"><defs><clipPath id="clip"><rect width="1" height="1"/></clipPath></defs><g clip-path="url(#clip)"/></svg>', id);
  assert.match(svg, new RegExp(`id="${id}-clip"`));
  assert.match(svg, new RegExp(`url\\(#${id}-clip\\)`));
});

test('ELK draws only verified edges, complete semantic edge list remains', async () => {
  const a = fixture(), c = a.blocks[4].content;
  const svg = await diagramSVG(c, a.blocks[4].id);
  assert.equal((svg.match(/<polyline/g) || []).length, 1);
  assert.match(svg, /marker-end="url\(#b-/);
  const html = await renderRecord(a);
  assert.match(html, /Unclear connector \[unresolved\]/);
  c.edges[0].evidence_refs = [];
  await assert.rejects(renderRecord(seal(a)), /connector evidence/);
});

test('diagram bound preserves all node labels without launching oversized layout', async () => {
  const a = fixture(), c = a.blocks[4].content;
  c.nodes = Array.from({length: 201}, (_, i) => ({id: `node-${i}`, label: {...c.nodes[0].label, raw: `Long node ${i}`, value: `Long node ${i}`}}));
  c.edges = [];
  const html = await renderRecord(seal(a));
  assert.match(html, /exceeds the drawing limit/);
  assert.match(html, /Long node 200/);
});

test('old anchors resolve to corrected blocks without changing source IDs', async () => {
  const a = fixture(); a.aliases['b-' + 'e'.repeat(32)] = a.blocks[0].id;
  const html = await renderRecord(seal(a));
  assert.match(html, /id="b-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"/);
  a.aliases['b-' + 'e'.repeat(32)] = 'b-' + 'f'.repeat(32);
  assert.throws(() => validateArtifact(seal(a)), /alias/);
});

test('email blocks fold long recipient lists and external security banners into pure HTML details without dropping text', async () => {
  const a = fixture();
  const baseVal = (raw) => ({
    raw, value: raw, state: 'present', basis: 'transcription',
    evidence_refs: a.blocks[0].evidence_refs, estimate: null
  });
  const longTo = [
    'Carter, Alice <Alice.Carter@example.gov.test>',
    'utility.desk@example.org',
    'Taylor, Jordan <jordan.taylor@stats.example.test>',
    'Sample, Miles (PHAC/ASPC) <health.analyst@agency.example.test>'
  ].join('; ');
  const emailSource = {...a.blocks[0].source, selector: 'p1:email:1'};
  a.blocks.push({
    id: blockId(a.record_id, emailSource),
    kind: 'email',
    source: emailSource,
    evidence_refs: a.blocks[0].evidence_refs,
    quality: a.blocks[0].quality,
    content: {
      fields: [
        {label: 'From', value: baseVal('Example, Casey (PHAC/ASPC)')},
        {label: 'To', value: baseVal(longTo)},
        {label: 'Cc', value: baseVal('Morgan, Pat <Pat.Morgan@example.gov.test>')}
      ],
      body: {
        basis: 'transcription',
        text: '** EXTERNAL EMAIL / COURRIEL EXTERNE ** Exercise caution when opening attachments or clicking on links / Faites preuve de prudence si vous ouvrez une piece jointe ou cliquez sur un lien Hello, sequencing results are attached.'
      }
    }
  });
  const html = await renderRecord(seal(a));
  // Long To list folds into native <details> with compact summary while keeping every verbatim recipient in the DOM
  // Addresses are masked per #131; names stay and the bare-address recipient becomes a masked address
  assert.match(html, /<details class="email-recipients"><summary class="ui">Alice Carter, <span class="email-masked"[^>]*>[A-Za-z]\*\*\*@[A-Za-z]\*\*\*\.[a-z.]+<\/span> \(\+2 more\)<\/summary>/);
  assert.match(html, /Sample, Miles \(PHAC\/ASPC\) &lt;<span class="email-masked"/);
  assert.doesNotMatch(html, /@(?:novascotia|halifaxwater|statcan|phac-aspc)\./);
  // Short Cc list stays flat (only 1 recipient)
  assert.match(html, /<dt>Cc<\/dt><dd class="source-text">Morgan, Pat/);
  // Bilingual security banner folds cleanly into <details class="email-banner"> with full verbatim text retained
  assert.match(html, /<details class="email-banner"><summary class="ui">External email security notice<\/summary>/);
  assert.match(html, /Hello, sequencing results are attached\./);
  assert.match(html, /Faites preuve de prudence/);
  // Button label updated to match attachment download behavior; zero scripts (CSP script-src 'none')
  assert.match(html, />Original PDF</);
  assert.doesNotMatch(html, /<script\b/i);
});

test('renders height-honest CSP-safe redactions, FOIPOP exemption explainer, email reply ladder, briefing note framing, and wide plate zoom', async () => {
  const a = fixture();
  const baseVal = (raw) => ({
    raw, value: raw, state: 'present', basis: 'transcription',
    evidence_refs: a.blocks[0].evidence_refs, estimate: null
  });
  const mkSource = (page, sel, bbox) => ({...a.blocks[0].source, page_number: page, selector: sel, ...(bbox ? {bbox} : {})});

  // 1. Height-honest redaction (23% of page -> data-size="lg", zero inline style="")
  const redSrc = mkSource(2, 'p2:redact:1', [0.1, 0.3, 0.9, 0.53]);
  a.blocks.push({
    id: blockId(a.record_id, redSrc), kind: 'redaction', source: redSrc,
    evidence_refs: a.blocks[0].evidence_refs, quality: a.blocks[0].quality, content: {state: 'redacted'}
  });

  // 2. Email reply ladder citing 12(1)(a) & 20(1)
  const chainSrc = mkSource(2, 'p2:email:chain');
  a.blocks.push({
    id: blockId(a.record_id, chainSrc), kind: 'email', source: chainSrc,
    evidence_refs: a.blocks[0].evidence_refs, quality: a.blocks[0].quality,
    content: {
      fields: [{label: 'From', value: baseVal('Sample, Peter W')}],
      body: {
        basis: 'transcription',
        text: 'Hi Jordan, please see below (12(1)(a)).\n\nOn Dec 23, 2016, at 11:46 AM, Reed, Sam <Sam.Reed@province.example.test> wrote:\nColleagues, note 20(1) applies.\n\nBegin forwarded message:\nOriginal funding draft.'
      }
    }
  });

  // 3. Ministerial Briefing Note page (page 3) with 14(1)
  const bnHeadSrc = mkSource(3, 'p3:h1');
  const bnBodySrc = mkSource(3, 'p3:p1');
  a.blocks.push(
    {
      id: blockId(a.record_id, bnHeadSrc), kind: 'heading', source: bnHeadSrc,
      evidence_refs: a.blocks[0].evidence_refs, quality: a.blocks[0].quality,
      content: {text: 'ADVICE TO MINISTER — ISSUE: Early Learning Framework', basis: 'transcription', level: 1}
    },
    {
      id: blockId(a.record_id, bnBodySrc), kind: 'paragraph', source: bnBodySrc,
      evidence_refs: a.blocks[0].evidence_refs, quality: a.blocks[0].quality,
      content: {text: 'BACKGROUND: Developed with F-P/T committee. RECOMMENDATION: 14(1) applies.', basis: 'transcription'}
    }
  );

  // 4. Wide landscape visual plate (page 4)
  const imgSrc = mkSource(4, 'p4:img:1');
  a.blocks.push({
    id: blockId(a.record_id, imgSrc), kind: 'image', source: imgSrc,
    evidence_refs: a.blocks[0].evidence_refs, quality: a.blocks[0].quality,
    content: {
      src: '/assets/plate-demo.avif', sha256: 'b'.repeat(64), mime: 'image/avif',
      width: 1400, height: 990, bbox: [0.05, 0.05, 0.95, 0.95],
      source_image_sha256: 'c'.repeat(64), justification: 'CAD drawing',
      alt: 'New Germany school floor plan', description: {text: 'Upper level sample locations', basis: 'transcription'},
      encoding: 'avif-still', mask_applied: true
    }
  });

  const html = await renderRecord(seal(a));
  // Strict CSP: zero inline style="" attributes anywhere
  assert.doesNotMatch(html, /\sstyle="/);
  // Height-honest redaction keeps verbatim [Redacted] text + proportional data-size
  assert.match(html, /<p class="redaction redaction--sized" data-size="lg" data-page-share="23">\[Redacted\]<\/p><span class="redaction-extent ui">~23% of page height<\/span>/);
  // FOIPOP statutory exemption explainer cites 12(1)(a), 14(1), 20(1)
  assert.match(html, /<details class="exemption-guide ui"><summary>FOIPOP exemptions cited in this text \(12\(1\)\(a\), 14\(1\), 20\(1\)\)<\/summary>/);
  // Email reply ladder nests quoted & forwarded messages while keeping verbatim text intact
  assert.match(html, /<details class="reply-ladder" data-depth="1" open><summary class="ui">Quoted message · Dec 23, 2016, at 11:46 AM, Reed, Sam<\/summary>/);
  assert.match(html, /<details class="reply-ladder" data-depth="2" open><summary class="ui">Forwarded message<\/summary>/);
  assert.match(html, /Original funding draft\./);
  // Ministerial Briefing Note page framing
  assert.match(html, /<section class="pdf-page pdf-page--briefing" id="page-3"/);
  assert.match(html, /<span class="doc-kind-badge">Briefing note<\/span>/);
  // Wide visual plate + plain-English badge + mobile pan/zoom drawer
  assert.match(html, /<div class="visual-plate">/);
  assert.match(html, /<span class="plate-badge ui">Redactions preserved · full-page render<\/span>/);
  assert.match(html, /<details class="plate-zoom ui"><summary>Inspect full-size drawing \(scroll sideways on phones\)<\/summary>/);
});
