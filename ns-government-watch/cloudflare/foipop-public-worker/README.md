# FOIPOP Public Worker

TypeScript Cloudflare Worker serving the public FOIPOP research portal from D1
(metadata, search, release membership) and R2 (record artifacts, search chunks,
optimized AVIF page images).

## Serving modes

`PUBLIC_SERVING_MODE` selects the reader path:

- `legacy` — D1 metadata and snippet search plus per-record R2 objects.
- `compact` — the continuous-record R2 reader with complete D1 FTS5 search.
- `dual` — additive preview: compacts come from a separate `COMPACT_CANDIDATE`
  D1 binding while the legacy `DB`, `PUBLIC_OBJECTS` and release identity stay
  live.

Unset is treated as `legacy`. Tracked config keeps placeholders and
`PUBLIC_SERVING_MODE="legacy"`.

## Bindings

| Binding | Type | Purpose |
|---|---|---|
| `DB` | D1 | Public record metadata, documents, search and release membership |
| `COMPACT_CANDIDATE` | D1 | Additive candidate database used only in `dual` / compact preview |
| `PUBLIC_OBJECTS` | R2 | Rendered record artifacts, text objects, chunk JSON, exports and page images |

The one request-time write is `/feedback` and `/api/feedback` adding a row to
`public_feedback_reports` in `DB`; every other route only reads, streams, and
masks. Live identifiers are supplied through
`FOIPOP_DEPLOY_CONFIG` at deploy time, never committed. See
`cloudflare.config.example.ts` for the placeholder `local`, `staging` and
`production` modes.

## Feedback email

Reports are always stored in D1. To also email them, set all three as Worker
vars/secrets (keep `RESEND_API_KEY` a secret):

| Name | Purpose |
|---|---|
| `RESEND_API_KEY` | Resend API key |
| `FEEDBACK_FROM_EMAIL` | Sender, on a domain the key may send from |
| `FEEDBACK_TO_EMAIL` | Recipient |

With a key but a missing address, no email is sent and the Worker logs the
missing variable name. Send failures are logged and never fail the report.

## Edge cache

With `PUBLIC_EDGE_CACHE="1"`, release-bound pages are cached under the release id
that D1 points to now (both pointers in `dual` mode), so a pointer switch or
rollback applies to the next request that reaches the Worker. A browser that already
holds a text, JSON or CSV file may reuse it for up to an hour. If a pointer cannot be
read, the cache is bypassed. Responses marked `no-store` or `private` are never stored.

## Routes

- `GET /health` — reports the Worker's configured release identity and serving
  mode against the D1 schema marker. A mismatch between the Worker's
  `PUBLIC_RELEASE_ID` and the release recorded in D1 surfaces here as
  `worker_d1_release_mismatch`. Use it to verify every deploy.
- `GET /records` — catalogue listing with paging, department/requester filters
  and oldest/newest ordering.
- `GET /records/<asset_id>` — the record artifact from R2, with a D1 fallback
  shell that links plain text, record JSON and the original PDF.
- `GET /records/<asset_id>/text.txt`, `/records/<asset_id>/meta.json` — generated
  R2 text and metadata objects.
- `GET /api/records/<asset_id>` and `/api/records/<asset_id>/reader` — D1
  document/page metadata and reader JSON (spans, structured table/chart/diagram
  rows).
- `GET /api/search?q=...` — literal, conservative snippet search. Surrounding
  quotes are ignored and `%`/`_` are escaped. Responses carry `has_more`,
  `next_url`/`previous_url`, `query_notes` for unsupported syntax, and
  `unsupported_filters` for filters the active store ignored.
- `GET /robots.txt`, `/llms.txt`, `/sitemap.xml` — exports served from R2.

## Email masking

Public responses partially mask email addresses, for example
`first.last@example.org` renders as `f***@e***.org`. Masking applies to the web
and API copy, including text files, data tables and archive downloads. Full
names stay intact and searchable; the linked official government PDF on each
record page is unaltered. D1 and R2 keep their unmasked generated objects, and
masking is applied on the response path, including streamed text bodies.

## Local development

```bash
npm ci
npm run seed:local   # local D1 schema, invented demo records and R2 objects
npm run dev          # serves http://localhost:8787
curl http://localhost:8787/health   # from another terminal
```

`npm run dev` runs `local` mode from the tracked `cloudflare.config.ts`, with
placeholder D1 and R2 identifiers and no Cloudflare account. `seed:local` fills
the same on-disk storage (`.cloudflare/state`) in `legacy` mode, including the
`demo-local` release that `/health` verifies. It has no remote option, is safe to
repeat, and keeps rows that already exist; delete `.cloudflare/state` to reseed
from scratch. The demo records live in `scripts/seed-demo-records.json`.

## Testing and typechecking

```bash
npm test          # node --test over src/*.test.mjs
npm run typecheck # tsc --noEmit plus the config project (tsconfig.config.json)
```

The config project checks `cloudflare.config.ts`. If you only keep the example
file around, verify it with `tsc --noEmit -p tsconfig.config.json` after copying
it into place.

## Deployment contract (`FOIPOP_DEPLOY_CONFIG`)

A real deploy is driven by a flattened, deployment-local config file whose path
is exported as `FOIPOP_DEPLOY_CONFIG`. That file carries the Worker name, every
var, every D1/R2 binding and the custom domains; the config module refuses to
deploy when the file is missing, env-scoped (`env` present), names a different
Worker than the selected mode, omits `PUBLIC_RELEASE_ID`, `SITE_TITLE`,
`PUBLIC_BETA_BANNER` (`"0"` or `"1"`) or a valid `PUBLIC_SERVING_MODE`, declares
no `DB` D1 binding or `PUBLIC_OBJECTS` R2 binding, or lists a route that is not a
custom domain.

Deploy staging first, then production, with Cloudflare's `cf` CLI:

```bash
FOIPOP_DEPLOY_CONFIG=<flattened-config.json> cf deploy --mode staging
FOIPOP_DEPLOY_CONFIG=<flattened-config.json> cf deploy --mode production
```

After each deploy, read `GET /health` and one record page to confirm the release
identity, serving mode and masking behavior. `npm run deploy` in this directory
is a dry run only.

Never apply D1 migrations from this directory's `migrations/` with a migrations
runner: `0001` is an adopted baseline, and compact/candidate schema changes are
staged separately through the publish runbook.
