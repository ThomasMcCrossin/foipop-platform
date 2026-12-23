# Record artifacts v1

Source repository: [ThomasMcCrossin/foipop-platform](https://github.com/ThomasMcCrossin/foipop-platform).
Implementation follows [EXECUTION §5](../architecture/full-corpus-plan/EXECUTION.md).
This package assembles **selected, source-bound evidence** into one complete HTML
article, text and JSON. It neither extracts a corpus nor establishes source truth.
No database, model, network loader, browser runtime or framework is required by
the reader. Node runs only at build time. PDF page anchors (`#page-N`), the page list,
Search (`/`), Browse (`/records`) and About (`/methods`) navigate without JavaScript.

## Build and call

```sh
cd ns-government-watch/record-artifacts
npm ci --ignore-scripts --no-audit --no-fund
npm run build
npm test
npm run typecheck
```

Python uses the repo's existing `jsonschema` dependency. Put
`ns-government-watch/scripts` on `sys.path` and import `foipop_record_artifact`:

```python
make_block(*, record_id, kind, source, evidence_refs, quality, content) -> dict
assemble_record(*, record_id, official_source_url, official_pdf_url, quality,
                blocks, provenance_ref, residuals=(), build_inputs=None,
                aliases=None) -> dict
validate_artifact(artifact) -> None
block_text(block) -> str
artifact_text(artifact) -> str
validate_public_provenance(provenance, artifact=None, *, seal_context=None) -> None
render_record(artifact, *, stylesheet_url="/assets/record-artifact.css", metadata=None) -> dict
```

`render_record` returns `{"html": str, "text": str, "json": str}`. It calls
`node record-artifacts/dist/cli.js` with JSON on stdin, with a 120-second deadline.
Direct TypeScript API: `renderRecord(input: unknown, stylesheetURL?: string, publicationMetadata?: PublicationMetadata)`
in `src/render.ts`, compiled to `dist/render.js`. Both public entry points validate
at runtime. Python `assemble_record` validates and computes the semantic digest;
`make_block` is a constructor, not an acceptance gate. `block_text` validates its
shape/redaction values; validate the whole artifact before using it in an index.

The optional HTML-only metadata contains `title`, `request_number`, `organization`
and `published_date`. Compact export passes its existing independently approved
catalog metadata, after `check_approval`; direct callers must establish that same
ownership themselves. Do not derive a record title from arbitrary source prose.
The CLI's optional `--metadata` third argument reads `{artifact, metadata}` from
stdin; without it the legacy artifact-only input remains supported. Metadata is
not added to the selected root, downloaded text/JSON or search content. Missing
fields are omitted, with the record ID as the title fallback. Only unambiguous ISO
dates/UTC timestamps receive a formatted date; the exact original stays in the
`time` attributes. See [the presentation contract](../../docs/85_RECORD_PRESENTATION.md).

After whole-artifact validation, chart/diagram drawing exceptions are isolated to
that graphic (2026-10-10). Safe complete value tables/node lists and later blocks
remain, with a `data-render-residual` warning. No exception text is published.
Identity/redaction validation still rejects the record before rendering. The compact
exporter counts drawing residuals and checkpoints successful record renders; see
[projection v2](../architecture/compact-projection.md).

The exporter owns compression, output descriptors, sealed manifests and storage.
Pass its membership-checked stylesheet route:
`/records/<record_id>/objects/<stylesheet_sha256>`. Hash the exact bytes of
`record-artifact.css`; add them to each record's asset descriptors (the object is
shared). Crop `src` uses the same route with the crop's digest. The renderer does
not rewrite official URLs or access assets. Default `/assets/record-artifact.css`
is convenient for local consumers, not a new serving authorization.

## Shared format, not another extraction schema

[`record-artifact.schema.json`](record-artifact.schema.json) is
`foipop.record-artifact/v1`. [`fixtures/record.json`](fixtures/record.json) is
synthetic, not source evidence. Required envelope fields:

- `record_id`, `artifact_version`, nullable `official_source_url` and
  `official_pdf_url`, `quality`, ordered `blocks`, nullable `provenance_ref`,
  `residuals`, `build_inputs`, `aliases`.
- `quality = {status: candidate|validated|unresolved, public_warning: string[],
  ocr_quality: string, confidence_bucket: string}`. Original warning strings and
  quality labels are retained. Candidate input is not upgraded by assembly.
- Every block: `id`, `kind`, `source`, `evidence_refs`, `quality`, `content`.
  Kinds: heading/paragraph/list/email/form/table/chart/diagram/image/redaction/
  unresolved. Content child schemas reject unknown fields recursively.
- `source = {pdf_sha256, page_number, region_id, selector, bbox?}`. `bbox` is
  normalized top-left `[x0,y0,x1,y1]`. `selector` is an upstream stable span,
  field or region identity, **not an output ordinal or text hash**. IDs hash
  record + PDF + source page + region + selector; text/kind/bbox corrections do
  not change them. `aliases` maps retired block IDs directly to current IDs.
- `residuals = [{block_id: string|null, reason, evidence_refs: string[]}]`.
  An empty block list still renders a record shell and retains source URLs.

`artifact_version` is SHA-256 of normalized semantic/build inputs, excluding
itself. Canonical JSON sorts keys, preserves Unicode and rejects non-finite values.
For the digest only, numbers become `{"$number":"<IEEE754 big-endian hex>"}`;
negative zero normalizes to zero. This is deterministic across Python/Node,
including exponent spelling. Integer values beyond JS's safe range are refused;
retain their exact printed string instead. It is **not** a timestamp or the
exporter's separate serving-version digest. Renderer/schema/CSS/lockfile and Python assembler hashes
are automatically pinned in `build_inputs`. Supplying different inputs changes
the version. `build_inputs` is public: only bounded digest/version identifiers
are allowed; absolute/private path prefixes, URLs, JSON blobs and prose are
rejected. Producers must hash private input bytes rather than smuggle raw attempts,
credentials or prompts into identifier strings. The renderer never silently
strips a field. Source strings are never whitespace-normalized or copy-edited.

## Evidence and redactions

The sidecar is [`public-provenance.schema.json`](public-provenance.schema.json),
`foipop.public-provenance/v1`:

```text
{schema, record_id, evidence:[
  {id, asset_id, source, input_sha256, source_image_sha256, model_run_id, prompt_version,
   tool:{name,version}, quality, visibility: visible|redaction|unresolved}
]}
```

Image digest, model run and prompt version may be null. `source` and `quality`
reuse the artifact definitions. Unknown/private/raw keys fail closed. The caller
must supply only public identifiers, not local paths or raw attempts disguised
as labels. `validate_public_provenance(sidecar, artifact)` also binds record,
all evidence/calibration references, exact primary source membership (including
selector and bbox), selected content and quality. Passing only the sidecar
validates its allowlist, not selection authority. Private files, prompts,
alternate attempts and raw specs stay upstream.

### Hardened sealing profile (2026-10-10, #43 F1/F3)

Every evidence entry also requires `asset_id`, equal to the owning `record_id`.
Every nonempty factual leaf must cite **only visible evidence**. Ordinary text
inherits its block refs, or uses explicit `evidence_refs` on text/heading objects.
Values and edge labels use their own refs; empty edge refs cannot support a
nonempty label. This covers titles, captions/notes, descriptions, alt text,
form labels, table units/cells, chart labels/domains, unresolved visible text,
non-present raw readings, estimates and calibration. Inference is not a visibility
exemption. Empty redaction markers and the validator's fixed application-notice
allowlist are not concealed facts.

A nonempty artifact additionally requires an independently supplied, **private**
`foipop.seal-context/v2` object (schema under `public-provenance.schema.json`'s
`$defs/seal_context`). Python and TypeScript
`validatePublicProvenance(sidecar, artifact, sealContext)` enforce the same rules.
The context contains:

- `record_id` and `sources`: trusted `{asset_id,pdf_sha256,page_number,source_image_sha256}`
  ownership rows, resolved by the selector from the pinned source inventory;
- `evidence`: exact `{id,sha256}` bindings to the selected public evidence entries;
- `blocks`: exact `{id,sha256,mask_receipt}` bindings to selected complete blocks;
- `publication_metadata`: inventory-derived title, request number, organization
  and publication date; `census_sha256` and `assessment_sha256` pin their authority;
- `record_sha256`: the normalized digest of `{artifact,publication_metadata}`,
  binding the complete root, including official URLs, warnings, aliases and build
  identifiers. The historical v1 subset binding remains for synthetic fixtures.

These hashes use the same normalized JSON digest as `artifact_version`, **not**
SHA256 of a JSON file's spelling. `selected_block_digest` / `selectedBlockDigest`
and `selected_record_digest` / `selectedRecordDigest` expose those definitions.
They are digest functions, not approval functions. V2 includes all root build
pins. A compact CSS-only rebuild reuses the same selected root/approval and has
its own render fingerprint; it need not change the selected reading.

**Do not generate context by hashing an unreviewed output.** The trusted selector
must resolve asset/PDF/page ownership and bind selected visible readings first,
then attach host-generated identities/digests. Model output never supplies the
context. Replacing text/value/image bytes, source locators, visibility or evidence
quality after selection fails closed, even if artifact hashes are recomputed.
No receipt can prove semantic entailment, inspect pixels or detect a wrong upstream
visibility judgment. The production issuer is now
[`../scripts/foipop_seal_issuer.py`](../scripts/record-producer.md). It independently
resolves frozen evidence and conservative known-mask selections, then compares
the candidate against them. Missing authority rejects the derivative, never the
record. Compact export requires an independently supplied, hash-pinned approval
registry even for empty shells. It uploads neither that registry nor contexts.
The producer retains private rejection receipts and inventory-derived shells.
The wave-3 issuer screens every typed field (including decoded raw JSON) and no
longer grants object-wide visibility. Unlocalized typed structures stay residuals.
Notes require their own independently selected visible spans. The typed table/chart
adapters accept explicit `selected_notes` with per-leaf evidence refs; raw notes,
subtitles, captions, annotations and extraction commentary are not public defaults.

[`public-notices.json`](public-notices.json) is the shared Python/TypeScript
code-to-notice vocabulary for extraction limits. Production selection accepts
known codes and maps unknown warning prose to `extraction_limit_unclassified`.
JSON/facets retain codes. Reader HTML shows notices; text/search include both.
Historical sealed artifacts still render literal notices, but that compatibility
fallback does not authorize new arbitrary extractor prose.

An image needs more than `mask_applied:true`: its trusted binding must include a
`mask_receipt` with `method:raster-mask/v1`, owned `source_image_sha256`, exact
`output_sha256`, crop `bbox`, and `mask_revision_sha256`. The trusted raster-mask
stage owns the mask revision and output byte check; the exporter independently
checks the supplied output bytes, MIME and dimensions. A model-authored mask flag
or a receipt for another crop/source cannot seal.

Warnings on every selected reference (including child/calibration/residual refs)
must appear at block scope where used and in root quality. Status, confidence and
OCR quality cannot silently improve; unknown labels cannot be ranked as good.
An improvement needs newly assessed, trusted evidence upstream, not an output
label change. Compact facets include typed/selected-evidence redactions as
`redaction_presence=present`; no detection remains `unknown`, never verified
absence. Contradictory `none` warning facets are suppressed when warnings exist.
Validated facet closure is retained before render-failure recovery, so a shell
keeps known redactions and selected-evidence warnings after content is removed.
Shared synthetic acceptance/rejection cases live in `fixtures/sealing-cases.json`
and run in both languages. Historical v1 artifacts still decode/render; their
old sidecars are not newly sealable without the hardened selection authority.

A `Value` separates `raw` transcription from normalized `value`, state, basis,
evidence and optional estimate. States distinguish present/blank/missing/
unreadable/redacted/unresolved. Redacted values must have empty `raw`, null
`value`, no estimate and redacted basis; they render only `[Redacted]`. Never use
totals or context to fill a concealed cell. Estimated numbers require bounds,
precision and calibration evidence; they are labelled, not printed values.

Numeric `printed`, `source_table` and `transcription` values must equal a deterministic
parse of `raw` in both Python and TypeScript. `{raw:"15", value:9000, basis:"printed"}`
is rejected, including at direct chart/table entry points. Use
`foipop_quantity.quantity_value(raw, refs, basis="printed", format=...)` or
`quantityValue(raw, refs, "printed", format)` to construct a quantity from text.
An unparseable reading keeps its exact raw text, null value and unresolved state.
It has no plotted mark and is labelled `not plotted`; line segments cannot bridge it.
String labels and dates with `printed`, `source_table` or `transcription` basis
must equal their raw text exactly. This identity parse is the only supported
string normalization. An ISO time axis also validates the calendar date. Unknown
normalizations remain unresolved, never a second independently authored value.

`format` is optional. Without it only an ungrouped decimal is accepted. Declared
`{locale:"en-CA"|"fr-CA", unit:string, percent:"none"|"points"|"fraction"}` permits
that locale's grouping/decimal characters, a literal unit affix and explicit
percent normalization. No unit multipliers, approximations, footnotes or ranges
are guessed. `15%` with `fraction` is `0.15`; with `points` it is `15`. The table
shows the raw text and normalized number when their spellings differ. The same
validated quantity supplies SVG data. Shared parser cases live in
[`fixtures/quantities.json`](fixtures/quantities.json).

`basis:"unknown"` remains unknown and is not plotted. A successful number parse
never establishes printed provenance. The separate legacy Worker reads explicit
`provenance_json.value_basis`; a default-zero `is_estimated` flag proves nothing
about whether a value was printed. See the [numbered value contract](../../docs/81_RECORD_VALUE_CONTRACT.md).

**Selection/masking is upstream.** Neither JSON validation nor an OCR agreement
can prove pixels are visible. Embedded/alternate text intersecting redaction
masks must not be passed to this module. The semantic-v2 adapter refuses to
publish region text when mask paths do not establish safe spans. This is not a
hidden-text recovery tool. Crop inputs carry source image/crop hashes, geometry,
encoding, justification and labelled description; the independent trusted mask
receipt above is required for publication sealing.

## Local topology handles

`make_block` and the structure-packet attachment replace model/adapter symbols
with block-local `cell-N`, `series-N`, `point-N`, `node-N` and `edge-N` ordinals
(starting at zero). References are rewritten together; duplicates and dangling
references fail. Original symbols stay in private evidence, never public JSON.
Both sealing validators require these exact host-owned ordinals. Existing v1
roots still decode, but must be adapted and independently reselected to seal.
Renderers use generated `Node 1` / `Series 1` labels and ordinal HTML targets,
including for legacy roots. Source-authored labels remain separate visible-evidence
claims. Renaming a symbol is not permission to publish its text as a label.

## Existing evidence adapters

`adapt_semantic_payload(payload, *, record_id, source, evidence_refs, quality,
text_selectors=None)` validates existing `semantic-region-v2` payloads through
`foipop_semantic_region_v2`, then wraps/adapts them. It does not mint promotion
or independently verify source/assignment bindings. Bind and select retained
candidates upstream first. Multi-block text needs a stable selector per block.

Text, lists and complete simple tables are preserved, including spans, units,
footnotes, raw strings and uncertainty. Table overlap, uncovered grid positions
or ambiguous relationship/row-header grammar stays unresolved, never filled
with invented cells. Semantic-v2 chart data lacks chart type, source domain,
raw point strings and calibration, so it cannot silently become a faithful
plot. Missing crop geometry stays pending. V2 edges without connector evidence
remain unresolved and are listed, not drawn as verified relationships. Keep the
original typed candidate in the private census under its evidence ref.

`adapt_typed_table(table, rows, cells, *, record_id, source, evidence_refs,
quality, columns=())` consumes frozen canonical `foipop_table_*` mappings without
SQL. It preserves cell strings, normalized values, redactions, stored spans,
header associations, units and captions. Missing cells and richer raw specs
without an agreed projection remain unresolved with safe visible text retained.
Raw hidden/redacted cell text never enters the public envelope.

The adapter accepts JSON strings, nulls, numbers, booleans and objects without
assuming `raw_json` is a topology object. Malformed/unsupported shapes retain
selected visible text with a residual instead of raising before fallback. It
never exports arbitrary raw JSON. Originals remain unchanged in frozen/private
evidence. Object redaction/blank status is respected; unadapted named-column
selectors and conflicting topology remain residuals.

`typed_stub_rows` identifies the exact `foipop_public_representation_backfill_v0.1`
`label + values` grammar. A shift requires matching raw/imported headers, row
identity, every cell ordinal and raw value, and declared width. Counts alone
never authorize a shift. Supported labels become first-column row headers, data
cells shift one slot, units follow their corrected columns, and separately stored
column headers get explicit HTML associations. A visible transformation note is
added. Ambiguous labels stay in original order as a warned residual, never under
possibly wrong column headings. Header-only evidence is not declared a complete
table. The [2026-10-10 screen](../orchestration/checkpoints/2026-10-10-values-tables-hardening.md)
records counts and remaining ambiguities; it is not a source-image quality grade.

`adapt_typed_chart(chart, axes, series, datapoints, *, record_id, source,
evidence_refs, quality)` consumes selected canonical `foipop_chart_*` mappings.
It preserves subtitles, notes/annotations/limitations, axes, series and value
states. Backfill series categories are recovered only when parent/series specs,
ordinals and every raw/imported value agree. No `Point N` category is invented.
Conflicts remain unplotted, with a warning; missing points keep a text residual.
A successful parse does not supply printed provenance, calibrated estimate bounds,
stack normalization or an axis domain. Unsupported drawings retain the complete
available-value table. The adapter does not issue publication selection authority.

`assemble_record` also accounts for known table/chart/diagram gaps in root
residuals, without changing the input quality label. This is representation
accounting, not source verification.

Direct `make_block` content is the projection adapter seam for canonical typed
structures and source-bound build inputs; it is **not** a request for model code.
Unknown versions must be adapted explicitly rather than passed through as specs.

## Trusted rendering and current limits

- Tables are native HTML with spans, row/column headers, explicit associations,
  units, state/basis labels and full raw strings. Complete topology is checked;
  validation is bounded to one million grid positions per table. Larger tables
  need source-supported partitioning or an unresolved representation, never a
  dropped record.
- Vega-Lite **6.4.3** / Vega **6.4.0** generate SVG from an application-owned
  neutral-data adapter. Scatter uses unconnected points and quantitative x
  spacing. Lines split at missing/redacted coordinates. Complete value tables
  accompany every chart. Input specs, expressions, external loaders and URLs
  are not accepted. The Vega loader also rejects network access.
- Initially drawn: source-domain-bound scatter/line and single-series categorical
  zero-baseline bars. Unsupported marks, stacking, unknown domains/baselines, estimated interval plots,
  numeric bar widths and >10,000 points retain complete semantic tables and a
  visible pending-drawing warning. No renderer fallbacks approximate these.
- ELK **0.12.0** runs in an owned worker thread with a 10-second deadline,
  128 MiB old-generation bound, fixed algorithm/seed, ≤200 nodes / ≤400 edges.
  Only verified relations draw; every node and edge remains in semantic lists.
  Spatial diagrams remain crop work. Layout is not original source geometry.
  New edges use `direction: directed|undirected|bidirectional|unknown`. Unknown
  direction is listed explicitly and is never drawn as an undirected connection,
  even when connector existence is verified. Bidirectional edges have two arrows.
  For v1 rollback reads, `directed:true` decodes as directed; legacy `false` decodes
  conservatively as unknown. Supply exactly one of `direction` or `directed`.
- Generated SVG is parsed against a tag/attribute allowlist, with no script,
  event handler, `foreignObject`, external link or paint URL. Per-block IDs
  rewrite internal fragment references. No model HTML/JS/SVG is executed.
- The CLI bounds one input to 128 MiB; failures are explicit, never a truncated
  success. It buffers one record during build. Reader delivery can stream its
  complete output. No claim of whole-corpus throughput/coverage or production
  readiness follows from these synthetic tests.

## CSS and UI copy

The 2026-10-10 pass reads the installed good-css skill and its task-relevant
`foundations`, `layout`, `spacing-and-shape`, `text-and-media`, `interaction`,
`show-and-hide` and `scroll-and-viewport` references.

The reader stylesheet is a port of the design target's `design.css`: logical
properties, rem+vw clamp tokens, OKLCH colour tokens redefined under
`prefers-color-scheme: dark`, color-mix states, a 3px `--focus` outline, 44px
`--target-min` controls, fine-pointer hover gates and active feedback. There is no
reader JavaScript, source rewriting or text clamping; the only motion is the skip link
and disclosure chevron, inside `prefers-reduced-motion: no-preference`.

- Layout and class contract follow the 2026-10-11 design target; see
  `docs/85_RECORD_PRESENTATION.md` for the full order. A `.site-header` with brand,
  site links and a GET search form leads every record page. The record header has one
  `h1` ("Request <number>" unless a distinct catalogue title exists), the approved
  request description when supplied, `.record-facts`, both official links (original PDF
  filled) and one closed `.record-notices` disclosure.
- `.downloads` (original PDF, plain text, page/quality JSON, provenance JSON) and a
  closed `#cite` citation built only from known metadata. No retrieval date is
  invented; the citation ends "Accessed [add the date you viewed it]".
- Blocks are grouped in `section.pdf-page#page-N` with a PDF-page link and one page
  status line; `nav#pages` replaces mechanical position outlines; heavily redacted
  records (≥20% of pages) add a `.page-map`. `.skip` targets `#document-text`.
- Quality labels name every admitted bucket ("Text from the PDF file", "Read from a
  scan: good / mostly readable / poor, may be garbled / unreadable"); a known weak or
  unusable reading is never shown as not rated. Warning codes use the single
  [`public-notices.json`](public-notices.json) vocabulary shared with Python.
  Unknown codes and arbitrary legacy warning prose display the registered generic
  notice, never the raw token. Exact registered historical host notices remain
  readable. The artifact's warning values/facets are not rewritten here.
- Record notices are grouped (blacked-out parts, text accuracy, not shown yet) with a
  passage-count table. Every distinct notice appears once, including table/chart
  notices when no table or chart block was issued.
- Runs of three or more redacted/not-shown passages on one page share a `.block-run`
  summary; every block keeps its ID, marker and anchor. The `#record-notes` footer
  groups residuals by exact reason with counts, page links and unlinked counts.
- Interface chrome is in `.ui` containers marked `user-select: none` by
  `record-artifact.css`, so a passage copied across adjacent blocks contains only the
  source strings. Each block's `¶` link reveals a `:target` citation card with its
  full source locators.
- Tables and chart data tables have one default-provenance legend. Only differing
  present-value bases need extra marks. State, estimate and normalization text
  remains unchanged. The legend is display-only, not a new source-quality decision.
- Only a leading, self-contained column-header band becomes a `thead`. Rowspans,
  ordering, explicit header associations, units and cell anchors stay intact.
  Wide/tall tables scroll locally with keyboard access. The whole header band is
  sticky, so multiple header rows do not overlap.
- Table datasets (reader lane, 2026-10-13; full rules in doc 85): a verified cell shows
  only its printed string, so a copied row carries no interface text. The exact decimal is
  the "As a plain number" row in the cell's "In the PDF" evidence, the CSV `value` column
  and the JSON `value`. The table's name (`tableName`) is a printed title, else a witnessed
  caption printed on the first page of rows, else "Table from PDF page N"; the eyebrow,
  counts line and citation still name the page. The record header says how tables are
  shown, including "plain lines, without its columns" when there is no typed table.
  At phone width a not-verified slot wraps at 16ch and cells cap at `min(38ch, 50vw)`.
- Concise PDF-page citations stay visible; region IDs, hashes and selectors move
  into native source-evidence details. Redactions and unresolved blocks have distinct
  borders and explicit text, not color-only signals.
- Print releases scroll height limits, repeats table headers where supported, opens
  evidence details and prints official URLs. Light/dark and forced-colors keep visible
  focus. Build-time chart palettes retain a light canvas; currentColor diagrams use
  the reader theme.

Unsupported container queries leave labels/contents stacked. Unsupported modern
colors retain Canvas/CanvasText/LinkText; sticky failure leaves a complete scrolling
table. Print-details behavior on older browsers still needs separate acceptance.
Only application copy receives humanize then ai-check. Source transcriptions are
never copy-edited. New browser/copy/gate evidence is in
[the presentation checkpoint](../orchestration/checkpoints/2026-10-10-w11-presentation.md);
[the initial implementation checkpoint](../orchestration/checkpoints/2026-10-08-record-artifacts.md)
retains the earlier evidence.

## Local staged source-frame sample (#73)

`../scripts/build_foipop_staged_sample.py` builds before/after reader HTML, text,
record JSON and search-segment JSON using this package and the existing search
projection helpers. It is bounded to 27 validated released pages from at most
three PDFs. Sample record IDs use `staged-sample:`; the heading and coverage
receipt name sampled/total physical pages. Claimed totals must match the pinned
PDF page-tree metadata; unselected page text/images are not processed.

Original page text, physical-page anchors, official links, prior OCR quality and
warnings stay present. Added tables are **unverified layout candidates**, not
quote-safe transcriptions, table-dataset seals or publication authority. A narrow
two-column adapter retains exact OCR spans for aligned rows with repeated values;
it does not invent headers or normalize quantities. An optional image-bound TSV
band can supply measured cells and explicitly selected visible headers. It rejects
clipped words, crossing columns, missing cells, OCR scores below 80 and readings
absent from the retained text. That score gate is not an accuracy certification.
Literal `unknown` remains a present source string, never a guessed quantity.

`--selections` supplies PDF totals, actual lookup queries and optional TSV
path/hash, image hash, pixel bounds, column edges and header-row count. Input and
existing output directories cannot be reused as output. No inference is invoked.
Run from the repository with explicit external input/output paths:

```bash
.venv/bin/python ns-government-watch/scripts/build_foipop_staged_sample.py \
  --frame "$FRAME" --release-dir "$RELEASE" \
  --release-manifest-sha256 "$RELEASE_SHA256" \
  --renderer-settings "$SETTINGS" --selections "$SELECTIONS" \
  --output "$NEW_OUTPUT_DIRECTORY"
```

The two local `before-search.sqlite` / `after-search.sqlite` files use the existing
`public_compact_d1.sql` schema, projection contract, complete-text packing, anchor
maps and FTS triggers verbatim. Only search sets/segments are populated; no record
membership, release seal or active pointer is fabricated. Added row runs link to
cell IDs already emitted by this renderer. Existing strings may already match
before: distinguish better row/cell navigation from new recall. The receipt records
actual FTS queries, precise matching contexts, unchanged records and unresolved
layouts. This does not change the public exporter, Worker or publication rules.
See [the staged acceptance checkpoint](../orchestration/checkpoints/2026-11-07-staged-records.md).
