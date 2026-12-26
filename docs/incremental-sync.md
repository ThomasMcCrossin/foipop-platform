# Incremental Release Sync and Compact Release Build

How new Nova Scotia FOIPOP disclosure releases are pulled into the canonical
evidence store, rendered, and published as an additive public release. Every
stage is resumable and safe to rerun: reruns skip finished work.

All paths below are placeholders. Substitute your own repository root,
canonical database path, work directory, and Cloudflare bucket names, and keep
them out of version control.

## Local paths and required settings

Data defaults to `.artifacts/` inside the checkout (linked git worktrees share the
main checkout's). The compact publish lock and journal are per user, in
`~/.local/state/ns-foi-compact-publish`, so every clone takes
the same lock. Override with `FOIPOP_ARTIFACTS_ROOT` and `FOIPOP_STATE_ROOT`; the
canonical database is `NS_FOI_CANONICAL_DB`. All three take absolute paths. If
data from an earlier location exists and the matching variable is unset, the
scripts stop and name the variable to set.

The PDF archive (`FOIPOP_ARCHIVE_REMOTE`, an rclone `remote:path`) and the backup
units (`FOIPOP_BACKUP_UNIT`, `FOIPOP_BACKUP_TIMER_UNIT`) have no default; the
stages that need them refuse to run while unset.

## 1. Incremental release sync

`scripts/sync_new_foipop_releases.py` finds packages on the Nova Scotia
open-information portal that are not yet in the canonical SQLite and carries them
through the same stages the corpus import uses. The default mode is a dry run:
it makes zero writes to the canonical database, R2, D1, or the PDF archive.
`--apply` is required for any write.

```bash
.venv/bin/python scripts/sync_new_foipop_releases.py \
  --database <canonical.sqlite> \
  --work-dir <sync-run-dir> \
  --dry-run
```

Stages, in order (`--stages` selects a subset):

1. `discover` — pages the public catalog and diffs it against the package table
   (opened read-only). Writes `delta_manifest.json`. A canonical asset that is
   missing from the portal is reported as a withdrawn candidate and is never
   dropped.
2. `fetch` — downloads each new PDF into the spool directory, checks the `%PDF`
   header, and records SHA-256, byte size, and page count in `fetch.jsonl`.
3. `archive` — copies each PDF into the private year/slug archive tree and checks
   the remote size. Skipped under `--dry-run`.
4. `extract` — runs embedded text first, then CPU OCR with column-faithful
   lines, plus redaction and blank-page classification. Results go to
   `staged_pages.jsonl`, tagged with badge-honesty and detached-form-column
   evidence.
5. `avif` — runs the page-image pipeline for the new assets only. It shares the
   page-image state, so finished pages are skipped. Under `--dry-run` it prints
   the command and a size estimate.
6. `promote` — writes to the canonical SQLite in one `BEGIN IMMEDIATE`
   transaction using `INSERT ... ON CONFLICT DO NOTHING` and deterministic ids.
   It needs an exclusive lock file and, for any canonical database location, a
   recent successful backup. It only takes packages the `archive` stage verified,
   records that archived path, and writes `rollback.sql` first. Under `--dry-run` the transaction rolls back and the
   database is opened read-only.
7. `publish` — refreshes the incremental search projection for the new assets,
   then writes the release plan (export and compact-publish commands) to
   `publish_plan.json`. Building and activating a release stays an operator step.
8. `cleanup` — deletes spooled PDFs once their archived copy is verified. Keeps
   manifests, `rollback.sql`, and receipts.

Useful flags: `--since <ISO date>`, `--only-assets <id,id>`, `--workers <n>`
(OCR workers, bounded), `--bucket <r2-bucket>`, `--lock <lock-path>`,
`--archive-remote <remote:path>`, `--backup-unit <unit>`. The default writer lock is
`<canonical.sqlite>.sync.lock`, beside the database.

The canonical database has no write-ahead log or busy timeout: **only one writer
at a time**, and only from local disk, never over a network or FUSE mount.

## 2. Page images (AVIF)

`scripts/render_page_images_avif.py` streams each release PDF through fixed-width
page rasterization, AVIF encode, and put-if-absent upload to R2 under an
immutable key:

```text
page-images/v1/<asset_id>/p<NNNN>.avif     # NNNN is 1-based, zero-padded
```

The spool holds at most `--prefetch` PDFs, so nothing is held for the whole
corpus. Progress lives in its own state SQLite (`--state`), so a rerun skips
finished pages and the run can be stopped at any point. The canonical database
is opened read-only solely to learn the asset list and expected page counts; a
page-count disagreement is recorded as a warning and every page the PDF actually
has is still rendered. Without `--upload`, images are written under `--out` for a
local dry run. The script never prints credential values.

## 3. Search projection rebuild

Search chunks, facet counts, and site exports are projections — never hand-edited.
After importing records, refresh them:

```bash
.venv/bin/python scripts/rebuild_search_projection.py \
  --database <canonical.sqlite> --changed-asset <asset_id>
```

A whole-corpus rebuild deletes and rebuilds the projection and requires
`--acknowledge-full-rebuild`.

## 4. Export the public site projection

`scripts/export_foipop_public_site_projection.py` turns canonical rows into D1/R2
projection artifacts:

```bash
.venv/bin/python scripts/export_foipop_public_site_projection.py \
  --database <canonical.sqlite> \
  --output-dir <projection-dir> \
  --site-base-url https://records.example.org \
  --scope changed-assets \
  --asset-manifest <changed-assets.txt>
```

Notes:

- `--scope all` projects every known FOIPOP page so classification lag never
  hides records; corpus-wide exports require `--acknowledge-full-export`.
- `--scope assets` with `--asset-manifest` performs a bounded record refresh
  (newline-delimited ids, a JSON array, or `{"asset_ids": [...]}`).
- `--previous-compact-projection <prior-output>` emits hash-keyed content deltas
  so unchanged records produce no writes.
- `--page-scans-state <avif-state.sqlite>` wires uploaded page images into the
  reader's Text / Original scan toggle.
- `--badge-honesty-manifest <manifest.jsonl>` attaches `prefer_scan_default` and
  `quality_note` to each page scan.
- Leave `--acknowledge-full-export`, `--allow-pending`, and the private
  approval/admission registries to the maintainers who own a release.

## 5. Build a sealed, additive compact successor release

`scripts/build_compact_successor_release.py` builds a strictly additive compact
successor from live base state. It is pure standard library: it reads base state
from a directory of four JSON files (`live_d1_state.json`, `base_records.json`,
`existing_records.json`, `existing_search_sets.json`) or fetches them read-only
from Cloudflare D1, runs parallel `compact_successor_render_shard.mjs` shards,
writes the canonical R2 presentation and release objects, and emits insert-only
SQL (`content.sql` with `content_chunks/`, `activate.sql`, `rollback.sql`) plus
activation and deployment inputs. It makes no canonical SQLite or Cloudflare
writes itself. The generated Worker configs take their domains from `--origin`
and `--staging-origin` (https, no path) and the optional, repeatable
`--alias-domain`. Without `--alias-domain` no `www` route (or any other extra
hostname) is generated.

```bash
.venv/bin/python scripts/build_compact_successor_release.py \
  --out <release-build-dir> \
  --d1-state-dir <base-state-dir> \
  --db <canonical.sqlite> \
  --origin https://records.example.org \
  --staging-origin https://staging.example.org \
  --alias-domain www.records.example.org \
  --worktree <repo-root> \
  --text-checks <text-checks.jsonl> \
  --shards 8 \
  --r2-bucket <r2-bucket> \
  --d1-database-name <release-d1-name> \
  --batch-tag <release-tag> \
  --beta-banner 0
```

`--text-checks` is required when the database holds text taken from a PDF's own text
layer. `scripts/foipop_text_visibility.py` writes it: one row per page, saying whether
the words of the layer are visible on the rendered page. Pages that are not `clear` are
published with a withheld note and their page image. A `masked` row (written from
`masked_text()`) publishes the page with `[Redacted]` in place of the words that are not
visible.

```bash
.venv/bin/python scripts/foipop_text_visibility.py \
  --database <canonical.sqlite> --pdf-dir <pdf-dir> --out <text-checks.jsonl>
```

Then follow the release plan: apply the insert-only SQL to D1, deploy the Worker
with the new `PUBLIC_RELEASE_ID` and matching config, and verify `GET /health`
reports the expected release identity and serving mode. Keep `rollback.sql` with
the release receipt until the release is superseded.

## Guardrails

- Record shells publish immediately; uncertainty surfaces as warnings, never as
  exclusion. See `publication-policy.md`.
- Never commit canonical databases, projection outputs, spooled PDFs, or live
  identifiers. Keep artifacts beside the repository, not in it.
- One writer at a time on the canonical SQLite, always from local disk.
- Public projections stay derived: rebuild them from the canonical store rather
  than editing `r2_objects/`, D1 rows, or facet counts by hand.
