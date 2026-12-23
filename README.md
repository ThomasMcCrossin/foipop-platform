# foipop-platform — Nova Scotia FOIPOP Public Records Platform

An open-source, provenance-preserving research platform for Nova Scotia FOIPOP
disclosure releases, powering [foipop.com](https://foipop.com). It turns public
PDF releases into searchable, continuously scrolling record artifacts while
keeping every record's official government source link, quality warnings, and
redaction state visible.

Repository: https://github.com/ThomasMcCrossin/foipop-platform

## What the platform does

- **Continuous record artifacts.** Each record is one scrolling document — not a
  paginated mimic of the source PDF — with semantic sections, in-record anchors,
  structured tables, charts, and diagrams. Source page and region identities are
  retained internally for citations.
- **Honest quality gates.** OCR quality, confidence buckets, `ocr_quality`, and
  `public_warning` facets are surfaced as warnings in the reader rather than
  silently correcting or hiding content. Badge-honesty checks decide when the
  original page scan should be the default view.
- **Provenance everywhere.** Official source URLs, source page/region geometry,
  model runs, prompt versions, and hashes travel with the record and its derived
  representations.
- **Cloudflare delivery.** Cloudflare Workers + D1 (search, metadata, membership)
  + R2 (record artifacts, search chunks, optimized AVIF page images) serve the
  public portal at low footprint.

## Architecture

Four layers, in dependency order:

1. **Canonical evidence schema** — `ns-government-watch/schema/v1_sqlite.sql`
   defines the local SQLite evidence store: `foipop_packages`,
   `foipop_documents`, `foipop_pages`, `foipop_page_regions`, `foipop_text_spans`,
   `foipop_model_runs`, and `foipop_prompt_versions`. The canonical database is
   the private research layer and is never served directly.
2. **Python pipeline** — extraction, OCR quality gating, search projection,
   public-site export, and AVIF page rendering. Projections are rebuilt by
   scripts (`rebuild_search_projection.py`,
   `export_foipop_public_site_projection.py`) and never hand-edited.
3. **`@ns-foi/record-artifacts`** — the Node/TypeScript renderer that turns sealed
   projection inputs into record HTML, structured table/chart/diagram
   specifications, and manifest-validated artifacts.
4. **`foipop-public-worker`** — the Cloudflare Worker that serves the public
   portal from D1 and R2, performs response-time email masking, and reports
   serving-mode and release identity from `/health`.

## Privacy and data boundary

- The raw, unmasked canonical SQLite database stays private and local. Deployed
  instances index public disclosures only through sealed projection outputs.
- Worker responses and generated text/table/archive downloads mask email
  addresses (`first.last@example.org` renders as `f***@e***.org`). Full names stay
  readable and searchable, and every record links to the unaltered official PDF.
- Records are never dropped or silently "fixed". Extraction uncertainty,
  redactions, and missing enrichment surface as warnings and facets.
- Every record preserves `official_source_url` and `official_pdf_url`, and the
  reader states that the government source is authoritative.

## Quick start

Requires Node >= 22 and Python >= 3.12. The tests also call these system tools:

- Poppler (`pdftotext`, `pdfinfo`; Debian/Ubuntu package `poppler-utils`)
- `ffmpeg` with the `libaom-av1` encoder

```bash
# 0. Clone the repository
git clone https://github.com/ThomasMcCrossin/foipop-platform.git
cd foipop-platform

# 1. Record artifacts renderer
cd ns-government-watch/record-artifacts
npm ci
npm run build
npm test

# 2. Public Worker
cd ../cloudflare/foipop-public-worker
npm ci
npm test
npm run typecheck

# 3. Python pipeline tests (from the repository root)
cd ../../..
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q tests/
```

OCR of scanned pages additionally needs RapidOCR (`rapidocr_onnxruntime` or
`rapidocr`), which the tests do not require and `requirements-dev.txt` omits.

### Local Worker development

After step 2, from the repository root:

```bash
cd ns-government-watch/cloudflare/foipop-public-worker
npm run seed:local   # local D1 schema, invented demo records and R2 objects
npm run dev          # serves http://localhost:8787
```

Then, in another terminal:

```bash
curl http://localhost:8787/health
```

The tracked `cloudflare.config.ts` already has the `local` mode, so there is
nothing to copy and no Cloudflare account is needed. `seed:local` writes only to
local storage under `.cloudflare/state` and is safe to repeat; delete that
directory to start over. Every seeded record is made up and titled `Demo: …`.
`GET /health` returns 200 with `"ok": true` once the data is seeded; browse
http://localhost:8787/records to see the demo records.

## Deployment overview

1. Copy `.env.example` to `.env` and fill in `CLOUDFLARE_ACCOUNT_ID` and
   `CLOUDFLARE_API_TOKEN`. The D1, R2 and site address settings go in the Worker
   config below.
2. Build a deployment-local, flattened Worker config (name, vars, D1/R2 bindings,
   custom domains) and export its path as `FOIPOP_DEPLOY_CONFIG`. The example
   config in this repository refuses to deploy placeholders: a missing,
   mismatched, or env-scoped file fails the deploy.
3. Deploy staging first, verify `/health` and a sample record, then deploy
   production with Cloudflare's `cf` CLI (`cf deploy --mode staging` /
   `--mode production`).
4. Never commit live account, database, bucket, or release identifiers. See
   `docs/publication-policy.md` and `docs/incremental-sync.md` for the content
   and release workflows.

## License and attribution

Software in this repository is licensed under the MIT License — see `LICENSE`.
Third-party notices, including the EPL-2.0 `elkjs` notice and the `libheif` note,
are in `THIRD_PARTY_NOTICES.md`.

This repository contains software and schemas only, not government records.
Deployments that index Nova Scotia FOIPOP disclosure releases must attribute the
public data under the Open Government Licence – Nova Scotia (OGL-NS):
https://novascotia.ca/opendata/licence.asp
