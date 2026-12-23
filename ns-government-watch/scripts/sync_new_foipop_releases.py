#!/usr/bin/env python3
"""Incremental NS FOIPOP release sync (#183).

Finds packages on the Nova Scotia open-information portal that are not yet in the
canonical SQLite, and carries them through the same steps the 2026-12 corpus rescue
used. Every stage is resumable and safe to rerun; reruns skip finished work.

Stages, in order (``--stages`` picks a subset):

``discover``  Page the Socrata catalog and diff it against ``foipop_packages`` (opened
              ``mode=ro``). Writes ``delta_manifest.json``. A canonical asset that is
              missing from the portal is reported as ``withdrawn_candidates``. It is
              never dropped.
``fetch``     Download each new PDF into ``<work>/spool``. Checks the ``%PDF`` header,
              then records SHA-256, byte size and page count in ``fetch.jsonl``.
``archive``   Copies each PDF to ``$FOIPOP_ARCHIVE_REMOTE/<year>/<slug>__<asset>.pdf``
              with ``rclone copyto`` and checks the remote size. Skipped under
              ``--dry-run``.
``extract``   Runs ``rescue_foipop_empty_pages.process_page`` on every page: embedded
              text first, then CPU RapidOCR with column-faithful lines, plus
              redaction/blank classification. Results go to ``staged_pages.jsonl``,
              tagged with badge-honesty and detached-form-column evidence.
``avif``      Runs ``render_page_images_avif.py`` for the new assets only. It shares
              the page-images state, so finished pages are skipped. Under
              ``--dry-run`` it only prints the command and a size estimate.
``promote``   Writes to the canonical SQLite in one ``BEGIN IMMEDIATE`` transaction,
              using ``INSERT ... ON CONFLICT DO NOTHING``/deterministic ids. It needs
              an exclusive lock file and a recent successful backup, and it writes
              ``rollback.sql`` first. Under ``--dry-run`` the transaction is rolled
              back and the database is opened read-only.
``publish``   Refreshes the incremental search projection for the new assets. It
              then writes the release plan (export and compact-publish commands) to
              ``publish_plan.json``. Building and activating a release stays an
              operator step.
``cleanup``   Deletes spool PDFs once their archived copy is verified. Keeps manifests,
              ``rollback.sql`` and receipts.

``--dry-run`` is the default and makes zero writes to the canonical DB, R2, D1 or gdrive.
``--apply`` is required for any of those writes.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import foipop_badge_honesty as badge  # noqa: E402
import foipop_runtime_paths as runtime_paths  # noqa: E402
import promote_corpus_rescue_20261211 as promote_lib  # noqa: E402
from foipop_ocr_quality_gate import detect_detached_form_columns  # noqa: E402

ROOT = SCRIPTS.parent
PAGE_IMAGES: Path | None = None  # override; default: <artifacts root>/page-images-v1
DEFAULT_BUCKET = "foipop-public-placeholder"
PORTAL = "https://openinformation.novascotia.ca"
CATALOG_URL = "https://api.us.socrata.com/api/catalog/v1"
CATALOG_DOMAIN = "openinformation.novascotia.ca"
USER_AGENT = "NS-FOI-IncrementalSync/1.0 (+https://github.com/ThomasMcCrossin/foipop-platform)"
PAGE_SIZE = 100
SYNC_VERSION = "incremental_sync_v1"
CLASSIFIER_VERSION = "incremental_sync_page_status_v1"
BACKUP_MAX_AGE_HOURS = 36
MAX_OCR_WORKERS = 4
STAGES = ("discover", "fetch", "archive", "extract", "avif", "promote", "publish", "cleanup")
WRITE_STAGES = {"archive", "promote", "publish", "cleanup"}
DRY_RUN_STAGES = ("discover", "fetch", "extract", "avif", "promote", "publish")
PENDING_SOURCE = promote_lib.PENDING_SOURCE
ASSET_RE = re.compile(r"^[a-z0-9]{4}-[a-z0-9]{4}$")
THREAD_ENV = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")


class SyncError(RuntimeError):
    pass


# ----------------------------------------------------------------- small helpers


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a torn final line from an interrupted run is redone on resume
    return rows


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(dumps(row) + "\n")
        handle.flush()


def write_json(path: Path, value: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def connect_ro(db: Path) -> sqlite3.Connection:
    uri = f"file:{urllib.parse.quote(str(db.resolve()))}?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def slug(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")
    return cleaned[:120] or "package"


def page_id_for(asset_id: str, page_number: int) -> str:
    return f"foipop-page:{asset_id}:p{page_number:04d}"


def official_pdf_url(asset_id: str) -> str:
    return f"{PORTAL}/download/{asset_id}/application%2Fpdf"


def official_source_url(asset_id: str) -> str:
    return f"{PORTAL}/d/{asset_id}"


# ----------------------------------------------------------------- discover


def http_json(url: str, *, timeout: int = 60, retries: int = 4) -> Any:
    delay = 2.0
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001 - retried, then re-raised
            if attempt == retries - 1:
                raise
            time.sleep(delay)
            delay *= 2
    raise AssertionError("unreachable")


def catalog_pages(fetch: Callable[[str], Any] = http_json, *, page_size: int = PAGE_SIZE,
                  pause: float = 0.5) -> Iterator[dict[str, Any]]:
    """Yield every file result on the portal, oldest first, paginating politely."""
    offset = 0
    total: int | None = None
    while total is None or offset < total:
        query = urllib.parse.urlencode({
            "domains": CATALOG_DOMAIN, "search_context": CATALOG_DOMAIN, "only": "files",
            "order": "createdAt", "limit": page_size, "offset": offset,
        })
        payload = fetch(f"{CATALOG_URL}?{query}")
        total = int(payload.get("resultSetSize") or 0)
        results = payload.get("results") or []
        if not results:
            break
        yield from results
        offset += len(results)
        if pause and offset < total:
            time.sleep(pause)


def normalize_catalog_row(item: dict[str, Any]) -> dict[str, Any]:
    """Map a Socrata catalog result to the corpus ``catalog.ndjson`` row shape."""
    resource = item.get("resource") or {}
    classification = item.get("classification") or {}
    meta = {m.get("key"): m.get("value") for m in classification.get("domain_metadata") or []}
    asset_id = resource.get("id") or ""
    publication = resource.get("publication_date") or resource.get("createdAt")
    return {
        "asset_id": asset_id,
        "request_number": meta.get("Request-Details_Request-Number") or resource.get("name"),
        "name": resource.get("name"),
        "description": resource.get("description"),
        "decision_maker": meta.get("Request-Details_Decision-Maker"),
        "source_type": meta.get("Request-Details_Source"),
        "date_complete_received": meta.get("Request-Details_Date-Complete-Received"),
        "date_closed": meta.get("Request-Details_Date-Closed"),
        "domain_category": classification.get("domain_category"),
        "blob_mime_type": resource.get("blob_mime_type"),
        "created_at": resource.get("createdAt"),
        "updated_at": resource.get("updatedAt"),
        "publication_date": publication,
        "download_count": resource.get("download_count"),
        "permalink": item.get("permalink") or official_source_url(asset_id),
        "link": item.get("link"),
        "download_url": official_pdf_url(asset_id),
        "catalog_metadata": meta,
    }


def discover(db: Path, work: Path, *, fetch: Callable[[str], Any] = http_json,
             since: str | None = None, only_assets: Iterable[str] = (), pause: float = 0.5) -> dict[str, Any]:
    with contextlib.closing(connect_ro(db)) as connection:
        known = {row[0] for row in connection.execute("SELECT asset_id FROM foipop_packages")}
    catalog: dict[str, dict[str, Any]] = {}
    for item in catalog_pages(fetch, pause=pause):
        row = normalize_catalog_row(item)
        if ASSET_RE.match(row["asset_id"]):
            catalog[row["asset_id"]] = row
    if not catalog:
        raise SyncError("portal catalog returned no assets; refusing to diff against an empty listing")
    only = set(only_assets)
    delta = [
        row for aid, row in catalog.items()
        if aid not in known
        and (not only or aid in only)
        and (since is None or (row["publication_date"] or "") >= since)
    ]
    delta.sort(key=lambda r: (r["publication_date"] or "", r["asset_id"]))
    non_pdf = [r["asset_id"] for r in delta if (r["blob_mime_type"] or "application/pdf") != "application/pdf"]
    withdrawn = sorted(known - set(catalog))
    manifest = {
        "schema": "foipop.incremental-delta/v1",
        "generated_at": utc_now(),
        "database": str(db),
        "portal_assets": len(catalog),
        "canonical_packages": len(known),
        "new_assets": len(delta),
        "non_pdf_new_assets": non_pdf,
        "withdrawn_candidates": withdrawn,
        "withdrawn_policy": "report only; canonical records are never dropped",
        "by_decision_maker": dict(Counter(r["decision_maker"] or "unknown" for r in delta).most_common()),
        "by_publication_date": dict(sorted(Counter((r["publication_date"] or "")[:10] for r in delta).items())),
        "delta": delta,
    }
    previous = work / "delta_manifest.json"
    if previous.exists():
        # A rerun in the same work dir keeps earlier delta rows (they are canonical
        # now, so discovery no longer sees them) so avif/publish/cleanup still cover them.
        seen = {r["asset_id"] for r in manifest["delta"]}
        carried = [r for r in json.loads(previous.read_text(encoding="utf-8"))["delta"]
                   if r["asset_id"] not in seen]
        manifest["delta"] = carried + manifest["delta"]
        manifest["carried_from_previous_run"] = len(carried)
    write_json(work / "delta_manifest.json", manifest)
    return manifest


def load_delta(work: Path) -> list[dict[str, Any]]:
    path = work / "delta_manifest.json"
    if not path.exists():
        raise SyncError(f"{path} missing; run the discover stage first")
    return json.loads(path.read_text(encoding="utf-8"))["delta"]


# ----------------------------------------------------------------- fetch


def download_pdf(url: str, dest: Path, *, timeout: int = 300) -> None:
    part = dest.with_suffix(".pdf.part")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response, part.open("wb") as handle:
        shutil.copyfileobj(response, handle, length=1 << 20)
    part.replace(dest)


def pdf_page_count(path: Path) -> int:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(str(path))
    try:
        return len(document)
    finally:
        document.close()


def fetch_stage(work: Path, *, downloader: Callable[[str, Path], None] = download_pdf,
                counter: Callable[[Path], int] = pdf_page_count) -> dict[str, Any]:
    spool = work / "spool"
    spool.mkdir(parents=True, exist_ok=True)
    log = work / "fetch.jsonl"
    done = {r["asset_id"]: r for r in read_jsonl(log) if r.get("status") == "ok"}
    archived = {r["asset_id"] for r in read_jsonl(work / "archive.jsonl") if r.get("status") == "verified"}
    stats: Counter[str] = Counter()
    for row in load_delta(work):
        aid = row["asset_id"]
        pdf = spool / f"{aid}.pdf"
        if aid in done and pdf.exists() and sha256_file(pdf) == done[aid]["pdf_sha256"]:
            stats["skipped_done"] += 1
            continue
        if aid in done and not pdf.exists() and aid in archived:
            stats["skipped_archived"] += 1
            continue
        record: dict[str, Any] = {"asset_id": aid, "download_url": row["download_url"], "fetched_at": utc_now()}
        try:
            downloader(row["download_url"], pdf)
            with pdf.open("rb") as handle:
                if handle.read(5) != b"%PDF-":
                    raise SyncError("download is not a PDF")
            record.update(status="ok", pdf_sha256=sha256_file(pdf), pdf_byte_size=pdf.stat().st_size,
                          page_count=counter(pdf), local_path=str(pdf))
            stats["fetched"] += 1
        except Exception as exc:  # noqa: BLE001 - logged per asset; the run continues
            pdf.unlink(missing_ok=True)
            record.update(status="error", error=f"{type(exc).__name__}: {exc}")
            stats["failed"] += 1
        append_jsonl(log, record)
    return dict(stats)


def fetched(work: Path) -> dict[str, dict[str, Any]]:
    """Latest ok fetch row per asset (later lines win)."""
    rows: dict[str, dict[str, Any]] = {}
    for r in read_jsonl(work / "fetch.jsonl"):
        if r.get("status") == "ok":
            rows[r["asset_id"]] = r
    return rows


# ----------------------------------------------------------------- archive


def archive_relpath(row: dict[str, Any]) -> str:
    year = (row.get("publication_date") or "")[:4] or "unknown"
    return f"{year}/{slug(row.get('request_number') or row.get('name') or '')}__{row['asset_id']}.pdf"


def rclone_size(remote_path: str) -> int | None:
    out = subprocess.run(["rclone", "lsf", "--format", "s", remote_path], capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout.strip():
        return None
    return int(out.stdout.split()[0])


def archive_stage(work: Path, *, dry_run: bool, remote: str | None = None,
                  copier: Callable[[Path, str], None] | None = None,
                  sizer: Callable[[str], int | None] = rclone_size) -> dict[str, Any]:
    def default_copier(src: Path, dest: str) -> None:
        subprocess.run(["rclone", "copyto", "--checksum", str(src), dest], check=True)

    remote = runtime_paths.archive_remote(remote)
    copier = copier or default_copier
    log = work / "archive.jsonl"
    done = {r["asset_id"] for r in read_jsonl(log) if r.get("status") == "verified"}
    files = fetched(work)
    stats: Counter[str] = Counter()
    plan = []
    for row in load_delta(work):
        aid = row["asset_id"]
        if aid in done:
            stats["skipped_done"] += 1
            continue
        if aid not in files:
            stats["not_fetched"] += 1
            continue
        dest = f"{remote}/{archive_relpath(row)}"
        if dry_run:
            plan.append({"asset_id": aid, "remote": dest})
            stats["planned"] += 1
            continue
        src = Path(files[aid]["local_path"])
        copier(src, dest)
        size = sizer(dest)
        status = "verified" if size == files[aid]["pdf_byte_size"] else "size_mismatch"
        append_jsonl(log, {"asset_id": aid, "remote": dest, "status": status, "remote_size": size,
                           "pdf_sha256": files[aid]["pdf_sha256"], "archived_at": utc_now()})
        stats[status] += 1
    if dry_run:
        write_json(work / "archive_plan.json", plan)
    return dict(stats)


# ----------------------------------------------------------------- extract


def page_evidence(rec: dict[str, Any]) -> dict[str, Any]:
    """Badge-honesty verdict and detached-form detector for one staged page."""
    text = rec.get("text") or ""
    verdict = badge.assess_page(text, text_source=rec.get("text_source"),
                                has_images=1 if rec.get("image_count") else 0)
    detached = detect_detached_form_columns(text) if text else None
    return {
        "badge_honesty": {k: verdict[k] for k in (
            "version", "warnings", "ocr_quality_cap", "confidence_cap", "review_status_cap",
            "prefer_scan_default", "quality_note")},
        "detached_form_columns": detached,
        "needs_rowgroup_ocr": detached is not None,
    }


def _process(task: dict[str, Any]) -> dict[str, Any]:
    import rescue_foipop_empty_pages as rescue

    rec = rescue.process_page(task)
    rec.update(page_evidence(rec))
    return rec


def extract_stage(work: Path, *, workers: int = MAX_OCR_WORKERS,
                  processor: Callable[[dict[str, Any]], dict[str, Any]] = _process) -> dict[str, Any]:
    out = work / "staged_pages.jsonl"
    done = {r["page_id"] for r in read_jsonl(out) if r.get("page_status") != "extraction_failed"}
    files = fetched(work)
    tasks = []
    for row in load_delta(work):
        meta = files.get(row["asset_id"])
        if not meta or not Path(meta["local_path"]).exists():
            continue
        for n in range(1, int(meta["page_count"]) + 1):
            pid = page_id_for(row["asset_id"], n)
            if pid in done:
                continue
            tasks.append({"asset_id": row["asset_id"], "page_id": pid, "page_number": n,
                          "reason": "new_package", "prior_text_source": None, "bucket": None,
                          "pdf_path": meta["local_path"], "pdf_sha256": meta["pdf_sha256"]})
    stats: Counter[str] = Counter(skipped_done=len(done))
    if not tasks:
        return dict(stats)
    for var in THREAD_ENV:
        os.environ[var] = "1"
    workers = max(1, min(workers, MAX_OCR_WORKERS))

    def emit(rec: dict[str, Any], task: dict[str, Any]) -> None:
        rec.setdefault("pdf_sha256", task["pdf_sha256"])
        rec["pdf_origin"] = "official_download_url"
        rec["sync_version"] = SYNC_VERSION
        append_jsonl(out, rec)
        stats[rec.get("page_status") or "unknown"] += 1

    if workers == 1 or processor is not _process:
        for task in tasks:
            emit(processor(task), task)
    else:
        from multiprocessing import get_context

        with get_context("spawn").Pool(workers) as pool:
            for task, rec in zip(tasks, pool.imap(processor, tasks, chunksize=1)):
                emit(rec, task)
    return dict(stats)


def staged_pages(work: Path) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for r in read_jsonl(work / "staged_pages.jsonl"):
        rows[r["page_id"]] = r  # later lines (successful reruns) win
    return rows


# ----------------------------------------------------------------- avif


def avif_command(work: Path, *, dry_run: bool, bucket: str = DEFAULT_BUCKET,
                 db: Path | None = None, remote: str | None = None) -> list[str]:
    python = page_images() / "venv" / "bin" / "python"
    db = db or runtime_paths.canonical_database()
    cmd = ["nice", "-n", "15", str(python), "-W", "ignore", str(SCRIPTS / "render_page_images_avif.py"),
           "--db", str(db), "--listing", str(work / "avif_listing.lsf"),
           # Without --upload the renderer still marks pages done in --state, so a
           # preview must never share the production state DB.
           "--state", str(work / "avif_preview_state.sqlite" if dry_run else page_images() / "state.sqlite"),
           "--spool", str(work / "avif_spool"),
           "--pilot-first", str(work / "avif_assets.txt"), "--only-pilot", "--workers", "4"]
    remote = remote or os.environ.get("FOIPOP_ARCHIVE_REMOTE")
    cmd += ["--remote", remote] if remote else []
    return cmd + (["--out", str(work / "avif_preview")] if dry_run else ["--upload", "--bucket", bucket])


def avif_stage(work: Path, *, dry_run: bool, db: Path, bucket: str = DEFAULT_BUCKET,
               runner: Callable[[list[str]], int] | None = None, remote: str | None = None) -> dict[str, Any]:
    delta = {r["asset_id"]: r for r in load_delta(work)}
    files = fetched(work)
    archived = {r["asset_id"]: r for r in read_jsonl(work / "archive.jsonl") if r.get("status") == "verified"}
    listing = [f"{files[a]['pdf_byte_size']};{archive_relpath(delta[a])}" for a in delta if a in files]
    (work / "avif_listing.lsf").write_text("\n".join(listing) + ("\n" if listing else ""), encoding="utf-8")
    (work / "avif_assets.txt").write_text("".join(f"{a}\n" for a in delta if a in files), encoding="utf-8")
    pages = sum(int(files[a]["page_count"]) for a in delta if a in files)
    mean_bytes = 33_933
    state = page_images() / "state.sqlite"
    if state.exists():
        with contextlib.closing(connect_ro(state)) as connection:
            value = connection.execute("SELECT AVG(byte_size) FROM page_images").fetchone()[0]
            mean_bytes = int(value or mean_bytes)
    if not dry_run:
        remote = runtime_paths.archive_remote(remote)
    cmd = avif_command(work, dry_run=dry_run, bucket=bucket, db=db, remote=remote)
    result: dict[str, Any] = {"pages": pages, "estimated_avif_mb": round(pages * mean_bytes / 1e6, 1),
                              "mean_page_bytes": mean_bytes, "command": cmd}
    if dry_run:
        result["status"] = "planned"
        return result
    missing = [a for a in delta if a in files and a not in archived]
    if missing:
        raise SyncError(f"avif reads PDFs from the archive; {len(missing)} assets are not archived yet")
    runner = runner or (lambda c: subprocess.run(c).returncode)
    # render_page_images_avif reads expected page counts from canonical foipop_pages,
    # so it must run after promote; the CLI orders it that way.
    result["returncode"] = runner(cmd)
    if result["returncode"] != 0:
        raise SyncError(f"render_page_images_avif exited {result['returncode']}; rerun --stages avif")
    result["status"] = "ok"
    return result


# ----------------------------------------------------------------- promote


def backup_age_hours(unit: str | None) -> float | None:
    if not unit:
        raise SyncError("no backup unit: set FOIPOP_BACKUP_UNIT or pass --backup-unit; promote needs a fresh backup")
    out = subprocess.run(["systemctl", "--user", "show", unit, "-p", "Result", "-p", "ExecMainExitTimestamp",
                          "--timestamp=unix"], capture_output=True, text=True)
    fields = dict(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line)
    stamp = fields.get("ExecMainExitTimestamp", "").lstrip("@")
    if fields.get("Result") != "success" or not stamp.isdigit():
        return None
    return (time.time() - int(stamp)) / 3600


def page_images() -> Path:
    return PAGE_IMAGES or runtime_paths.artifacts_root() / "page-images-v1"


def default_lock(db: Path) -> Path:
    """Beside the database itself, so every checkout writing to it takes the same lock."""
    return Path(f"{db.resolve()}.sync.lock")


@contextlib.contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SyncError(f"another sync holds {path}") from exc
        handle.write(f"{os.getpid()} {utc_now()}\n")
        handle.flush()
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def package_row(row: dict[str, Any], fetch_row: dict[str, Any], page_count: int, pdf_uri: str | None) -> tuple:
    aid = row["asset_id"]
    raw = {"asset_id": aid, "request_number": row["request_number"], "name": row["name"],
           "permalink": row["permalink"], "download_url": row["download_url"], "import_batch": SYNC_VERSION}
    metadata = {"catalog": row, "download": {k: fetch_row.get(k) for k in (
        "download_url", "fetched_at", "pdf_sha256", "pdf_byte_size", "page_count")}, "sync_version": SYNC_VERSION}
    return (
        aid, row["request_number"], row["decision_maker"], row["source_type"], row["domain_category"],
        row["name"] or row["request_number"] or aid, row["description"], None,
        row["date_complete_received"], row["date_closed"], row["publication_date"], row["permalink"],
        row["permalink"] or official_source_url(aid), row["download_url"] or official_pdf_url(aid),
        pdf_uri, fetch_row["pdf_sha256"], fetch_row["pdf_byte_size"],
        "downloaded", "pending", page_count, dumps(metadata), dumps(raw),
    )


PACKAGE_INSERT = """
INSERT INTO foipop_packages (
    asset_id, request_number, decision_maker, source_type, domain_category, title, description,
    inventory_summary, date_complete_received, date_closed, publication_date, catalog_permalink,
    source_url, download_url, local_pdf_uri, pdf_sha256, pdf_byte_size, download_status, ocr_status,
    page_count, metadata_json, raw_json)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(asset_id) DO NOTHING
"""


def run_id_for(work: Path, now: str = "") -> str:
    # One model run per promote invocation, so each appended rollback block is independent.
    stamp = re.sub(r"[^0-9]", "", now)[:14]
    return f"foipop-model-run:{SYNC_VERSION}:{work.name}" + (f":{stamp}" if stamp else "")


def insert_page(connection: sqlite3.Connection, rec: dict[str, Any], run_id: str, now: str,
                stats: Counter[str]) -> None:
    text = rec.get("text") or ""
    source = rec["text_source"]
    current = connection.execute("SELECT text_source, text FROM foipop_pages WHERE page_id = ?",
                                 (rec["page_id"],)).fetchone()
    if current is not None:
        # Never overwrite: an existing page (an earlier sync or any later review) stays as-is.
        stats["pages_existing_kept"] += 1
        return
    evidence = {k: rec.get(k) for k in ("badge_honesty", "detached_form_columns", "needs_rowgroup_ocr")}
    raw = {"page_id": rec["page_id"], "asset_id": rec["asset_id"], "page_number": rec["page_number"],
           SYNC_VERSION: {"page_status": rec["page_status"], "reason": "new_package", "text_sha256": rec.get("sha256"),
                          "pdf_sha256": rec.get("pdf_sha256"), "pdf_origin": rec.get("pdf_origin"),
                          "render_dpi": rec.get("render_dpi"), "model_run_id": run_id, **evidence}}
    image_count = int(rec.get("image_count") or 0)
    connection.execute(
        """INSERT INTO foipop_pages (page_id, asset_id, page_number, text, text_source, char_count, word_count,
               mean_conf, has_images, image_count, needs_vision_pass, raw_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,0,?) ON CONFLICT(page_id) DO NOTHING""",
        (rec["page_id"], rec["asset_id"], rec["page_number"], text, source, len(text),
         promote_lib.word_count(text), rec.get("mean_conf"), 1 if image_count else 0, image_count, dumps(raw)))
    stats["pages_inserted"] += 1
    confidence = None if rec.get("mean_conf") is None else float(rec["mean_conf"]) / 100.0
    honesty = rec.get("badge_honesty") or {}
    if honesty.get("confidence_cap") == "low" and confidence is not None:
        confidence = min(confidence, 0.5)
    promote_lib.upsert_text(
        connection, page_id=rec["page_id"], asset_id=rec["asset_id"], page_number=rec["page_number"],
        text_source=source, text=text,
        engine="pdf_embedded_text" if source == "embedded_text" else source, model=None,
        confidence=confidence,
        provenance={"import_batch": SYNC_VERSION, "model_run_id": run_id, "page_status": rec["page_status"],
                    "pdf_sha256": rec.get("pdf_sha256"), "text_sha256": rec.get("sha256")},
        raw={"import_batch": SYNC_VERSION, **evidence})
    stats["page_texts_upserted"] += 1
    cls = promote_lib.classification_for(rec)
    if rec.get("needs_rowgroup_ocr"):
        cls.update(layout_risk="high", needs_cleanup=1, cleanup_unit="page",
                   recommended_next_action="full_cleanup")
    class_id = promote_lib.stable_id("foipop-page-classification", rec["page_id"], CLASSIFIER_VERSION)
    connection.execute(
        """INSERT INTO foipop_page_classifications (
               classification_id, page_id, asset_id, page_number, model_run_id, classifier_version, page_type,
               layout_risk, ocr_quality, needs_cleanup, cleanup_unit, public_warning, reasons_json, evidence_json,
               recommended_next_action, is_current, review_status, created_at, raw_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'candidate', ?, ?)
           ON CONFLICT(classification_id) DO NOTHING""",
        (class_id, rec["page_id"], rec["asset_id"], rec["page_number"], run_id, CLASSIFIER_VERSION,
         cls["page_type"], cls["layout_risk"], cls["ocr_quality"], cls["needs_cleanup"], cls["cleanup_unit"],
         cls["public_warning"], dumps([rec["page_status"], rec.get("reason")]),
         dumps({"ink_fraction": rec.get("ink_fraction"), "dark_fraction": rec.get("dark_fraction"),
                "image_cover": rec.get("image_cover"), "char_count": len(text),
                "badge_warnings": honesty.get("warnings") or []}),
         cls["recommended_next_action"], now, dumps({"page_status": rec["page_status"], "import_batch": SYNC_VERSION})))
    stats["classifications"] += 1


def rollback_sql(asset_ids: list[str], run_id: str) -> str:
    quoted = ", ".join("'" + a.replace("'", "''") + "'" for a in asset_ids) or "''"
    return "\n".join([
        f"-- Rollback for {run_id}: removes only the packages this sync inserted.",
        "-- Child rows go first so it works with or without PRAGMA foreign_keys.",
        "BEGIN IMMEDIATE;",
        f"DELETE FROM foipop_page_classifications WHERE asset_id IN ({quoted});",
        f"DELETE FROM foipop_page_texts WHERE asset_id IN ({quoted});",
        f"DELETE FROM foipop_pages WHERE asset_id IN ({quoted});",
        f"DELETE FROM foipop_packages WHERE asset_id IN ({quoted}) AND raw_json LIKE '%\"import_batch\": \"{SYNC_VERSION}\"%';",
        f"DELETE FROM foipop_model_runs WHERE model_run_id = '{run_id.replace(chr(39), chr(39) * 2)}';",
        "COMMIT;", "",
    ])


def promote_stage(db: Path, work: Path, *, dry_run: bool, lock_path: Path | None = None,
                  require_backup: bool | None = None, backup_age: Callable[[], float | None] | None = None,
                  now: str | None = None, backup_unit: str | None = None) -> dict[str, Any]:
    now = now or utc_now()
    delta = load_delta(work)
    files = fetched(work)
    pages = staged_pages(work)
    archived = {(r["asset_id"], r["pdf_sha256"]): r["remote"] for r in read_jsonl(work / "archive.jsonl")
                if r.get("status") == "verified"}
    ready, incomplete = [], []
    for row in delta:
        meta = files.get(row["asset_id"])
        if not meta:
            incomplete.append({"asset_id": row["asset_id"], "reason": "not_fetched"})
            continue
        expected = [page_id_for(row["asset_id"], n) for n in range(1, int(meta["page_count"]) + 1)]
        missing = [p for p in expected if p not in pages or pages[p].get("page_status") == "extraction_failed"]
        if missing:
            incomplete.append({"asset_id": row["asset_id"], "reason": "pages_not_extracted", "pages": len(missing)})
            continue
        if not dry_run and (row["asset_id"], meta["pdf_sha256"]) not in archived:
            incomplete.append({"asset_id": row["asset_id"], "reason": "not_archived"})
            continue
        ready.append((row, meta, [pages[p] for p in expected]))
    for _, _, recs in ready:
        for rec in recs:
            if rec["text_source"] not in promote_lib.P2_TEXT_SOURCES or rec["page_status"] not in promote_lib.P2_PAGE_STATUSES:
                raise SyncError(f"{rec['page_id']}: unexpected staged source/status "
                                f"{rec['text_source']!r}/{rec['page_status']!r}")
    run_id = run_id_for(work, now)
    asset_ids = [row["asset_id"] for row, _, _ in ready]
    result: dict[str, Any] = {"dry_run": dry_run, "ready_assets": len(ready), "incomplete": incomplete,
                              "ready_pages": sum(len(r) for _, _, r in ready), "model_run_id": run_id}
    if require_backup is None:
        require_backup = runtime_paths.is_canonical_database(db)
    if not dry_run and require_backup:
        unit = backup_unit or os.environ.get("FOIPOP_BACKUP_UNIT")
        age = backup_age() if backup_age else backup_age_hours(unit)
        if age is None or age > BACKUP_MAX_AGE_HOURS:
            raise SyncError(f"last successful {unit or 'backup'} run is not within {BACKUP_MAX_AGE_HOURS}h (age={age})")
        result["backup_age_hours"] = round(age, 1)
    if not ready:
        result["stats"] = {}
        return result
    stats: Counter[str] = Counter()
    inserted: list[str] = []
    lock = contextlib.nullcontext() if dry_run else exclusive_lock(lock_path or default_lock(db))
    with lock:
        if dry_run:
            connection = connect_ro(db)
            existing = {r[0] for r in connection.execute(
                f"SELECT asset_id FROM foipop_packages WHERE asset_id IN ({','.join('?' * len(asset_ids))})", asset_ids)}
            connection.close()
            result["stats"] = {"would_insert_packages": len(set(asset_ids) - existing),
                               "would_skip_existing_packages": len(existing),
                               "would_insert_pages": sum(len(r) for row, _, r in ready if row["asset_id"] not in existing)}
            result["would_write_rollback_sql"] = str(work / "rollback.sql")
            return result
        connection = sqlite3.connect(str(db), isolation_level=None, timeout=0)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            promote_lib.record_run(
                connection, run_id=run_id, task="foipop_incremental_release_sync", provider="local",
                model="pdftotext+rapidocr_onnxruntime", input_uri=str(work / "staged_pages.jsonl"),
                input_sha=sha256_file(work / "staged_pages.jsonl"),
                metrics={"assets": len(ready), "pages": result["ready_pages"]}, now=now)
            connection.execute("UPDATE foipop_model_runs SET raw_json = ? WHERE model_run_id = ?",
                               (dumps({"import_batch": SYNC_VERSION}), run_id))
            # Checked inside the write transaction: a package already in the canonical DB
            # (an earlier sync, the corpus importer, a human) is never touched or refreshed.
            existing = {r[0] for r in connection.execute(
                f"SELECT asset_id FROM foipop_packages WHERE asset_id IN ({','.join('?' * len(asset_ids))})",
                asset_ids)}
            for row, meta, recs in ready:
                if row["asset_id"] in existing:
                    stats["packages_existing_kept"] += 1
                    stats["pages_existing_kept"] += len(recs)
                    continue
                connection.execute(PACKAGE_INSERT, package_row(row, meta, len(recs),
                                                            archived[row["asset_id"], meta["pdf_sha256"]]))
                stats["packages_inserted"] += 1
                inserted.append(row["asset_id"])
                for rec in recs:
                    insert_page(connection, rec, run_id, now, stats)
                promote_lib.refresh_new_package(connection, row["asset_id"], now)
            placeholders = ",".join("?" * len(inserted))
            pending = connection.execute(
                f"SELECT COUNT(*) FROM foipop_pages WHERE asset_id IN ({placeholders}) "
                f"AND (text_source = ? OR text_source IS NULL)", [*inserted, PENDING_SOURCE]).fetchone()[0] if inserted else 0
            if pending:
                raise SyncError(f"{pending} new pages would stay pending or sourceless")
            check = connection.execute("PRAGMA quick_check").fetchone()[0]
            if check != "ok":
                raise SyncError(f"PRAGMA quick_check: {check}")
            if not inserted:
                connection.execute("ROLLBACK")  # nothing new: leave no empty model run behind
            else:
                # Written before COMMIT so a crash after commit still leaves the rollback on disk;
                # it only names packages inserted by this transaction.
                with (work / "rollback.sql").open("a", encoding="utf-8") as handle:
                    handle.write(rollback_sql(inserted, run_id))
                connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.close()
    result["stats"] = dict(stats)
    result["pending_left"] = 0
    result["inserted_asset_ids"] = inserted
    # Accumulate across reruns in one work dir: later stages act on everything promoted here.
    prior = promoted_assets(work)
    receipt = {**result, "asset_ids": prior + [a for a in inserted if a not in prior], "promoted_at": now}
    with (work / "promote_receipts.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(receipt, sort_keys=True) + "\n")
    write_json(work / "promote_receipt.json", receipt)
    return result


# ----------------------------------------------------------------- publish


def promoted_assets(work: Path) -> list[str]:
    path = work / "promote_receipt.json"
    return json.loads(path.read_text(encoding="utf-8"))["asset_ids"] if path.exists() else []


def publish_stage(db: Path, work: Path, *, dry_run: bool, lock_path: Path | None = None,
                  refresher: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    assets = promoted_assets(work) if not dry_run else [r["asset_id"] for r in load_delta(work)]
    manifest = work / "changed_assets.json"
    write_json(manifest, {"asset_ids": assets})
    plan = {
        "changed_assets": str(manifest),
        "steps": [
            {"step": "search_projection_refresh", "automated": True,
             "command": [sys.executable, str(SCRIPTS / "rebuild_search_projection.py"), "--database", str(db),
                         *[arg for a in assets for arg in ("--changed-asset", a)]]},
            {"step": "public_site_export", "automated": False,
             "command": [sys.executable, str(SCRIPTS / "export_foipop_public_site_projection.py"), "--database",
                         str(db), "--scope", "changed-assets", "--changed-asset-manifest", str(manifest),
                         "--output-dir", str(work / "export"), "--site-base-url", "<site-base-url>"]},
            {"step": "release_build_and_activate", "automated": False,
             "note": "successor release (content.sql/activate.sql/rollback.sql) is still built per release; "
                     "then compact_publish.py / publish_compact_release.sh with your Cloudflare deploy credentials"},
        ],
    }
    write_json(work / "publish_plan.json", plan)
    result: dict[str, Any] = {"dry_run": dry_run, "assets": len(assets), "plan": str(work / "publish_plan.json")}
    if dry_run or not assets:
        result["search_refresh"] = "planned" if dry_run else "nothing_promoted"
        return result
    if refresher is None:
        import rebuild_search_projection

        refresher = rebuild_search_projection.refresh
    # The search refresh writes the canonical DB too: same single-writer lock as promote.
    with exclusive_lock(lock_path or default_lock(db)):
        result["search_refresh"] = refresher(db, changed_assets=tuple(assets))
    return result


# ----------------------------------------------------------------- cleanup


def cleanup_stage(work: Path, *, dry_run: bool) -> dict[str, Any]:
    archived = {r["asset_id"]: r for r in read_jsonl(work / "archive.jsonl") if r.get("status") == "verified"}
    promoted = set(promoted_assets(work))
    files = fetched(work)
    freed = 0
    removed, kept = [], []
    for aid, meta in files.items():
        pdf = Path(meta["local_path"])
        if not pdf.exists():
            continue
        if aid in archived and aid in promoted and archived[aid]["pdf_sha256"] == meta["pdf_sha256"]:
            if not dry_run:
                freed += pdf.stat().st_size
                pdf.unlink()
            removed.append(aid)
        else:
            kept.append(aid)
    scratch = [work / "avif_spool", work / "avif_preview"]
    for path in scratch:
        if path.exists() and not dry_run:
            freed += sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
            shutil.rmtree(path)
    return {"dry_run": dry_run, "pdfs_removed" if not dry_run else "pdfs_removable": len(removed),
            "pdfs_kept_unverified": kept, "bytes_freed": freed}


# ----------------------------------------------------------------- CLI


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", type=Path, help="canonical SQLite (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    parser.add_argument("--work-dir", type=Path, help="run directory (default: incremental-sync/<UTC date>)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", dest="apply", action="store_false", default=False,
                      help="default: no writes to canonical DB, R2, D1 or gdrive")
    mode.add_argument("--apply", dest="apply", action="store_true", help="perform archive/promote/publish/cleanup writes")
    parser.add_argument("--stages", default=None,
                        help=f"comma list from {','.join(STAGES)} (default: all with --apply, "
                             f"{','.join(DRY_RUN_STAGES)} with --dry-run)")
    parser.add_argument("--since", help="only assets published on/after this ISO date")
    parser.add_argument("--only-assets", default="", help="comma list of asset ids")
    parser.add_argument("--workers", type=int, default=MAX_OCR_WORKERS, help=f"OCR workers (<= {MAX_OCR_WORKERS})")
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--lock", type=Path, help="writer lock file (default: <database>.sync.lock)")
    parser.add_argument("--archive-remote", help="rclone path of the PDF archive (default: $FOIPOP_ARCHIVE_REMOTE)")
    parser.add_argument("--backup-unit", help="systemd user unit that backs up the database "
                        "(default: $FOIPOP_BACKUP_UNIT; promote refuses without it)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    dry_run = not args.apply
    args.database = args.database or runtime_paths.canonical_database()
    stages = tuple(s for s in (args.stages.split(",") if args.stages else (STAGES if args.apply else DRY_RUN_STAGES)) if s)
    unknown = set(stages) - set(STAGES)
    if unknown:
        print(f"unknown stages: {sorted(unknown)}", file=sys.stderr)
        return 2
    # promote before avif: the renderer reads expected page counts from canonical foipop_pages.
    order = ("discover", "fetch", "archive", "extract", "promote", "avif", "publish", "cleanup")
    stages = tuple(s for s in order if s in stages)
    work = args.work_dir or runtime_paths.artifacts_root() / "incremental-sync" / dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    work.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"dry_run": dry_run, "work_dir": str(work), "database": str(args.database),
                               "started_at": utc_now(), "stages": {}}
    try:
        for stage in stages:
            print(f"[sync] {stage} ({'dry-run' if dry_run else 'apply'})", flush=True)
            if stage == "discover":
                m = discover(args.database, work, since=args.since,
                             only_assets=[a for a in args.only_assets.split(",") if a])
                out = {k: m[k] for k in ("portal_assets", "canonical_packages", "new_assets", "by_decision_maker",
                                         "by_publication_date", "non_pdf_new_assets")}
                out["withdrawn_candidates"] = len(m["withdrawn_candidates"])
            elif stage == "fetch":
                out = fetch_stage(work)
            elif stage == "archive":
                out = archive_stage(work, dry_run=dry_run, remote=args.archive_remote)
            elif stage == "extract":
                out = extract_stage(work, workers=args.workers)
            elif stage == "promote":
                out = promote_stage(args.database, work, dry_run=dry_run, lock_path=args.lock,
                                    backup_unit=args.backup_unit)
            elif stage == "avif":
                out = avif_stage(work, dry_run=dry_run, db=args.database, bucket=args.bucket,
                                 remote=args.archive_remote)
            elif stage == "publish":
                out = publish_stage(args.database, work, dry_run=dry_run, lock_path=args.lock)
            else:
                out = cleanup_stage(work, dry_run=dry_run)
            summary["stages"][stage] = out
            print(json.dumps(out, indent=2, sort_keys=True, default=str), flush=True)
    except SyncError as exc:
        summary["error"] = str(exc)
        print(f"[sync] stopped: {exc}", file=sys.stderr)
        return 2
    finally:
        summary["finished_at"] = utc_now()
        write_json(work / ("summary.dry-run.json" if dry_run else "summary.json"), summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
