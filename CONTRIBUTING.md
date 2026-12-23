# Contributing

Thanks for helping improve the NS-FOI Public Records Platform. These guidelines
keep the project safe to publish and simple to redistribute.

## Privacy and hygiene rules

- **Never commit real FOIPOP records or extracted document text.** Fixtures must
  be synthetic and small.
- **Never commit real personal or government staff email addresses.** Use
  RFC 2606 reserved addresses only: `@example.com`, `@example.org`, or
  `@example.gov.test`.
- **Never commit live Cloudflare identifiers** — account IDs, API tokens, D1
  database UUIDs, R2 bucket names, or release IDs. Tracked config files keep
  placeholders; deployment identity stays untracked and local.
- **Never commit credentials, tokens, keys, or `.env` files.** Use
  `.env.example` for documented variable names with empty values.
- Do not add internal hostnames, filesystem paths, or operator-only runbook
  commands to committed files.

## Licensing

- Code contributed to this repository is licensed under the MIT License (see
  `LICENSE`). By opening a pull request you agree your contribution is provided
  under those terms.
- Do not add runtime dependencies under AGPL or GPL. Permissive (MIT, Apache-2.0,
  BSD, HPND, ISC) and weak-copyleft dependencies that are dynamically linked and
  clearly noticed (EPL-2.0, LGPL-3.0) are acceptable. Every new dependency must be
  added to `THIRD_PARTY_NOTICES.md` with its version, license, and role.

## Record-preservation rule

Public records are never silently dropped, filtered, or "cleaned up". If a record
has weak OCR, missing enrichment, unresolved redactions, or an unknown official
URL, publish the metadata shell with its warnings and facets intact. Extraction
quality changes presentation; it never decides whether a record is discoverable.

When you change a projection, keep `official_source_url` and `official_pdf_url`
intact, and keep generated warning fields (`public_warning`, `ocr_quality`,
`confidence_bucket`) truthful. Never hand-edit generated projections — change the
exporter or renderer and rebuild.

## Before opening a pull request

Run the suites for the layers you touched:

```bash
# Renderer changes
cd ns-government-watch/record-artifacts
npm ci && npm run build && npm test

# Worker changes
cd ns-government-watch/cloudflare/foipop-public-worker
npm ci && npm test && npm run typecheck

# Python importer / schema / projection changes
.venv/bin/pytest -q tests/test_<subject>.py
```

There is no hosted CI gate for this repository by default. In your pull request
description, list the exact commands you ran and their results.

## Pull request expectations

- Keep changes small and scoped to one behavior. Do not refactor unrelated code.
- Update the affected documentation when runtime behavior, configuration
  variables, bindings, or scripts change.
- Include a test that exercises the public behavior you changed, not just an
  internal helper.
- Never weaken a quality gate, badge-honesty check, or email-masking path to make
  a test pass.
