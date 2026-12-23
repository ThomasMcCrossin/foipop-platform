# Publication Policy

Governing posture for how public FOIPOP records are published by this platform.

## Governing rule

Every known FOIPOP record with a stable identity should be discoverable on the
public site with its source metadata and a prominent link to the official source
page or official PDF when that link is available. If no official URL is currently
known, publish the record shell anyway and track the missing URL as metadata debt
for follow-up.

Processing uncertainty changes how a record is presented. It does not decide
whether the record exists on the site.

Do not answer whether records or pages are publishable by counting source
provenance, reviewed, validated, structurally complete, representation-ready, or
processing-complete rows. Those are enrichment measurements. Once a stable
record identity exists, its metadata-and-official-link shell is publishable.

## Publication is not completion

Immediate record-shell publication is the availability floor, not the product
finish line. Publishing a shell or an uncertain representation never closes the
record's enrichment work.

Processing continues toward the best practical research representation:

- all recoverable text is searchable, readable, provenance-linked, and exposed
  with localized citation guidance;
- headings, sections, emails, forms, repeated fields, and reading order become
  semantic document structure;
- tables become accessible HTML/data with preserved row, column, unit,
  redaction, and source-geometry semantics;
- charts become structured series, axes, labels, and values rendered accessibly
  while remaining faithful to the source;
- diagrams become structured nodes, edges, hierarchies, or other accessible
  representations when their meaning can be reproduced;
- meaningful photos, maps, signatures, stamps, handwriting, and irreducibly
  spatial material receive contextual descriptions and optimized crops or
  images;
- uncertainty, redactions, source identity, hashes, models, prompts, tools, and
  transformations remain visible as provenance.

The public projection minimizes D1/R2 footprint by serving compact text,
semantic structures, lightweight artifact specifications, and only selected
optimized visual assets. The richer canonical research layer preserves the
evidence needed to improve those representations.

Incomplete representation creates residual work; it never hides the record, and
publication never erases the residual.

## Publication and representation states

Publication state and representation quality are separate dimensions.

- `published` means the record shell, source metadata, and official links are
  available to the public.
- Source provenance describes the evidence confidence of a particular text span,
  table cell, chart value, or other derived representation. It is not a
  record-level publication switch.
- `uncertain`, `search_only`, `needs_vision`, `processing_hold`, and similar
  states remain publishable quality metadata. They should produce visible
  warnings and follow-up work.
- A processing hold stops or reroutes a broken extraction job. It does not hide
  the record shell or official source from the public site.
- If no useful derived text or visual representation is ready, the public
  fallback is metadata plus the official source link, not a missing record.

## Presentation rule

Each record is **one continuous scrolling artifact**, not a set of public PDF
pages. Link the original official PDF rather than imposing its pagination or
layout on the reader. Use semantic sections and in-record anchors; preserve
source page and region identities internally for provenance and citations.
Semantic range loading is an implementation detail of the same complete
artifact, not a separate public page model. D1 serves record metadata and
record-owned search; compressed artifacts and selected visuals live in
R2/static delivery.

Use the best currently available representation within that continuous record:

1. semantic HTML or a lightweight structured artifact when the visible structure
   can be reproduced faithfully;
2. source-backed text with localized warnings when some spans remain uncertain;
3. optimized visual crops for content that cannot yet be reproduced as structure;
4. record metadata and the official PDF/source link when derived rendering is
   unavailable.

Presentation may change as evidence improves, while stable record and section
anchors preserve public links and internal source-page/region identifiers
preserve evidence and citation provenance. All original-source links, warnings,
redactions, and uncertainty remain intact.

## Email masking boundary

The canonical evidence store stays private and unmasked. Public responses are
masked on the serving path: email addresses in web and API copy, text files,
data tables, and archive downloads are shortened (for example
`first.last@example.org` renders as `f***@e***.org`). Full names stay readable and
searchable, and the linked official PDF is unaltered.

## Safety with continued availability

The platform must still:

- preserve visible redactions and never attempt to reconstruct hidden content;
- distinguish source text from OCR, inference, and generated descriptions;
- show uncertainty and citation guidance near the affected material;
- retain model, prompt, tool, source-page, region, and transformation provenance;
- validate identities, schemas, coordinates, redaction placeholders, and
  artifact integrity before importing derived evidence;
- link prominently to the official source and state that it is authoritative.

These controls make publication honest and correctable. They are not a reason to
withhold the underlying FOIPOP record from discovery.

## Supersession

When another architecture, workflow, or deployment document conflicts with this
policy, this policy wins. Rewrite the conflicting contract instead of creating a
human review dependency or a confidence-based restriction on availability.
Dated research notes and historical run reports may retain their original
wording as provenance, but they do not govern current behavior.
