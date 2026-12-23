"""Tests for ns-government-watch/scripts/sync_new_foipop_releases.py (#183).

Everything runs against a temp SQLite built from the repo DDL, a fake portal catalog and
locally generated PDFs. Nothing touches the network, gdrive, R2, D1 or the canonical DB.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "ns-government-watch"
sys.path.insert(0, str(ROOT / "scripts"))

import sync_new_foipop_releases as sync  # noqa: E402

pdfium = pytest.importorskip("pypdfium2")

TABLES = ("foipop_packages", "foipop_pages", "foipop_page_texts", "foipop_page_classifications", "foipop_model_runs")


def make_db(path: Path) -> None:
    con = sqlite3.connect(path)
    # Canonical SQLite carries the wider public_warning set than the repo DDL (see test_promote_corpus_rescue).
    ddl = (ROOT / "schema" / "v1_sqlite.sql").read_text().replace(
        "public_warning IN ('none', 'visual_check_needed', 'layout_may_be_lost')",
        "public_warning IN ('none', 'ocr_not_quote_safe', 'visual_check_needed', 'layout_may_be_lost', 'ai_assisted_not_quote_safe')",
    )
    con.executescript(ddl)
    con.execute("INSERT INTO foipop_packages (asset_id, title, ocr_status) VALUES ('old1-aaaa', 'old', 'complete')")
    con.execute("INSERT INTO foipop_packages (asset_id, title, ocr_status) VALUES ('gone-bbbb', 'withdrawn', 'complete')")
    con.execute("""INSERT INTO foipop_pages (page_id, asset_id, page_number, text, text_source)
                   VALUES ('foipop-page:old1-aaaa:p0001', 'old1-aaaa', 1, 'reviewed text', 'embedded_text')""")
    con.commit()
    con.close()


def catalog_item(asset_id: str, created: str, name: str, dm: str = "SNS, Service Nova Scotia") -> dict:
    return {
        "resource": {"id": asset_id, "name": name, "description": f"desc {name}", "createdAt": created,
                     "updatedAt": created, "publication_date": created, "blob_mime_type": "application/pdf",
                     "download_count": 1},
        "classification": {"domain_category": "FOI Requests", "domain_metadata": [
            {"key": "Request-Details_Request-Number", "value": name},
            {"key": "Request-Details_Decision-Maker", "value": dm},
            {"key": "Request-Details_Source", "value": "Media"},
            {"key": "Request-Details_Date-Closed", "value": "12/04/2026"},
        ]},
        "permalink": f"https://openinformation.novascotia.ca/d/{asset_id}",
        "link": f"https://openinformation.novascotia.ca/FOI-Requests/{name}/{asset_id}",
    }


CATALOG = [
    catalog_item("old1-aaaa", "2026-06-01T00:00:00.000Z", "2026-00001-SNS"),
    catalog_item("new2-cccc", "2026-12-18T14:07:46.000Z", "2026-02781-SNS"),
    catalog_item("new1-dddd", "2026-12-10T09:00:00.000Z", "2026-02480-PRE", dm="PRE, Premier's Office"),
]


def fake_fetch(page_size: int = 2):
    calls = []

    def fetch(url: str) -> dict:
        offset = int(url.split("offset=")[1].split("&")[0])
        calls.append(offset)
        return {"resultSetSize": len(CATALOG), "results": CATALOG[offset:offset + page_size]}

    fetch.calls = calls
    return fetch


def make_pdf(path: Path, pages: int) -> None:
    doc = pdfium.PdfDocument.new()
    for _ in range(pages):
        doc.new_page(612, 792)
    doc.save(str(path))
    doc.close()


PAGES = {"new1-dddd": 2, "new2-cccc": 1}


def fake_downloader(url: str, dest: Path) -> None:
    asset = url.split("/download/")[1].split("/")[0]
    make_pdf(dest, PAGES[asset])


def fake_processor(task: dict) -> dict:
    n = task["page_number"]
    text = "" if n == 2 else f"Page {n} of {task['asset_id']} released under FOIPOP with ordinary words."
    rec = {"page_id": task["page_id"], "asset_id": task["asset_id"], "page_number": n, "reason": task["reason"],
           "prior_text_source": None, "bucket": None, "text": text, "char_count": len(text),
           "text_source": "embedded_text" if text else "page_classifier_rescue_20261211",
           "page_status": "text" if text else "blank_page", "mean_conf": 100.0 if text else None,
           "image_count": 0, "ink_fraction": 0.0, "dark_fraction": 0.0, "image_cover": 0.0,
           "sha256": hashlib.sha256(text.encode()).hexdigest(), "render_dpi": 200}
    rec.update(sync.page_evidence(rec))
    return rec


def snapshot(db: Path) -> dict:
    con = sqlite3.connect(db)
    out = {t: sorted(map(tuple, con.execute(f"SELECT * FROM {t}"))) for t in TABLES}
    con.close()
    return out


def archive(work: Path) -> dict:
    remote: dict = {}
    return sync.archive_stage(work, dry_run=False, copier=lambda s, d: remote.__setitem__(d, s.stat().st_size),
                              sizer=remote.get)


def run_pipeline(db: Path, work: Path, lock: Path, *, dry_run: bool = False) -> dict:
    out = {"discover": sync.discover(db, work, fetch=fake_fetch(), pause=0)}
    out["fetch"] = sync.fetch_stage(work, downloader=fake_downloader)
    out["extract"] = sync.extract_stage(work, processor=fake_processor)
    if not dry_run:
        archive(work)
    out["promote"] = sync.promote_stage(db, work, dry_run=dry_run, lock_path=lock, now="2026-12-19T00:00:00Z")
    return out


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FOIPOP_ARCHIVE_REMOTE", "example-archive:pdfs")
    monkeypatch.setattr(sync, "PAGE_IMAGES", tmp_path / "page-images")
    db = tmp_path / "canon.sqlite"
    make_db(db)
    work = tmp_path / "run-20261219"
    work.mkdir()
    return db, work, tmp_path / "sync.lock"


def test_discover_paginates_and_reports_only_new_assets(env):
    db, work, _ = env
    fetch = fake_fetch()
    manifest = sync.discover(db, work, fetch=fetch, pause=0)
    assert fetch.calls == [0, 2]
    assert manifest["portal_assets"] == 3 and manifest["canonical_packages"] == 2
    assert [r["asset_id"] for r in manifest["delta"]] == ["new1-dddd", "new2-cccc"]  # oldest first
    assert manifest["withdrawn_candidates"] == ["gone-bbbb"]  # reported, never dropped
    row = manifest["delta"][1]
    assert row["request_number"] == "2026-02781-SNS"
    assert row["download_url"] == "https://openinformation.novascotia.ca/download/new2-cccc/application%2Fpdf"
    assert row["permalink"] == "https://openinformation.novascotia.ca/d/new2-cccc"
    assert json.loads((work / "delta_manifest.json").read_text())["new_assets"] == 2


def test_discover_refuses_empty_catalog(env):
    db, work, _ = env
    with pytest.raises(sync.SyncError):
        sync.discover(db, work, fetch=lambda url: {"resultSetSize": 0, "results": []}, pause=0)


def test_discover_since_filter(env):
    db, work, _ = env
    manifest = sync.discover(db, work, fetch=fake_fetch(), since="2026-12-15", pause=0)
    assert [r["asset_id"] for r in manifest["delta"]] == ["new2-cccc"]


def test_dry_run_makes_zero_canonical_writes(env):
    db, work, lock = env
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    out = run_pipeline(db, work, lock, dry_run=True)
    assert out["promote"]["stats"] == {"would_insert_packages": 2, "would_skip_existing_packages": 0,
                                       "would_insert_pages": 3}
    copied = []
    sync.archive_stage(work, dry_run=True, copier=lambda s, d: copied.append(d))
    publish = sync.publish_stage(db, work, dry_run=True, refresher=lambda *a, **k: pytest.fail("refresh in dry-run"))
    assert publish["search_refresh"] == "planned"
    cleanup = sync.cleanup_stage(work, dry_run=True)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    assert copied == [] and not (work / "rollback.sql").exists() and not lock.exists()
    assert len(json.loads((work / "archive_plan.json").read_text())) == 2
    assert all((work / "spool" / f"{a}.pdf").exists() for a in PAGES)  # nothing deleted in dry-run
    assert cleanup["pdfs_removable"] == 0


def test_apply_promotes_new_packages_with_provenance(env):
    db, work, lock = env
    out = run_pipeline(db, work, lock)
    assert out["promote"]["stats"] == {"packages_inserted": 2, "pages_inserted": 3, "page_texts_upserted": 3,
                                       "classifications": 3}
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    pkg = con.execute("SELECT * FROM foipop_packages WHERE asset_id = 'new1-dddd'").fetchone()
    assert pkg["source_url"] == "https://openinformation.novascotia.ca/d/new1-dddd"
    assert pkg["download_url"].endswith("/download/new1-dddd/application%2Fpdf")
    assert pkg["page_count"] == 2 and pkg["ocr_status"] == "complete" and pkg["decision_maker"] == "PRE, Premier's Office"
    assert pkg["local_pdf_uri"] == "example-archive:pdfs/2026/2026-02480-PRE__new1-dddd.pdf"
    assert len(pkg["pdf_sha256"]) == 64
    assert con.execute("SELECT COUNT(*) FROM foipop_pages WHERE text_source = ? OR text_source IS NULL",
                       (sync.PENDING_SOURCE,)).fetchone()[0] == 0
    page = con.execute("SELECT * FROM foipop_pages WHERE page_id = 'foipop-page:new1-dddd:p0001'").fetchone()
    raw = json.loads(page["raw_json"])[sync.SYNC_VERSION]
    assert raw["model_run_id"].startswith(sync.run_id_for(work) + ":") and raw["badge_honesty"]["version"]
    text = con.execute("SELECT * FROM foipop_page_texts WHERE page_id = 'foipop-page:new1-dddd:p0001'").fetchone()
    assert text["review_status"] == "candidate" and text["engine"] == "pdf_embedded_text"
    blank = con.execute("SELECT page_type FROM foipop_page_classifications WHERE page_id = 'foipop-page:new1-dddd:p0002'").fetchone()
    assert blank[0] == "blank"
    run = con.execute("SELECT status, raw_json FROM foipop_model_runs").fetchone()
    assert run[0] == "complete" and json.loads(run[1]) == {"import_batch": sync.SYNC_VERSION}
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    con.close()
    assert (work / "rollback.sql").exists() and json.loads((work / "promote_receipt.json").read_text())["asset_ids"] == [
        "new1-dddd", "new2-cccc"]


def test_rerun_is_idempotent(env):
    db, work, lock = env
    run_pipeline(db, work, lock)
    first = snapshot(db)
    fetch_lines = len((work / "fetch.jsonl").read_text().splitlines())
    calls = []
    out = {"fetch": sync.fetch_stage(work, downloader=lambda u, d: calls.append(u)),
           "extract": sync.extract_stage(work, processor=lambda t: pytest.fail("re-extracted a done page")),
           "promote": sync.promote_stage(db, work, dry_run=False, lock_path=lock, now="2026-12-20T00:00:00Z")}
    assert calls == [] and out["fetch"] == {"skipped_done": 2}
    assert out["promote"]["stats"] == {"packages_existing_kept": 2, "pages_existing_kept": 3}
    assert len((work / "fetch.jsonl").read_text().splitlines()) == fetch_lines
    after = snapshot(db)
    # Only the model run's metrics/manifest hash row may refresh; record data is unchanged.
    for table in TABLES[:-1]:
        assert after[table] == first[table], table
    # A second discover after promotion finds nothing new.
    assert sync.discover(db, work, fetch=fake_fetch(), pause=0)["new_assets"] == 0


def test_rollback_sql_restores_prior_state(env):
    db, work, lock = env
    before = snapshot(db)
    run_pipeline(db, work, lock)
    con = sqlite3.connect(db)
    con.executescript((work / "rollback.sql").read_text())
    con.close()
    assert snapshot(db) == before


def test_existing_page_is_never_overwritten(env):
    db, work, lock = env
    sync.discover(db, work, fetch=fake_fetch(), pause=0)
    sync.fetch_stage(work, downloader=fake_downloader)
    archive(work)
    sync.extract_stage(work, processor=fake_processor)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO foipop_packages (asset_id, title, ocr_status) VALUES ('new2-cccc', 'manual', 'complete')")
    con.execute("""INSERT INTO foipop_pages (page_id, asset_id, page_number, text, text_source)
                   VALUES ('foipop-page:new2-cccc:p0001', 'new2-cccc', 1, 'human reviewed', 'reviewed_x')""")
    con.commit()
    con.close()
    out = sync.promote_stage(db, work, dry_run=False, lock_path=lock)
    assert out["stats"]["packages_existing_kept"] == 1 and out["stats"]["pages_existing_kept"] == 1
    con = sqlite3.connect(db)
    assert con.execute("SELECT text, text_source FROM foipop_pages WHERE page_id = 'foipop-page:new2-cccc:p0001'"
                       ).fetchone() == ("human reviewed", "reviewed_x")
    assert con.execute("SELECT title FROM foipop_packages WHERE asset_id = 'new2-cccc'").fetchone()[0] == "manual"


def test_promote_skips_partially_extracted_assets(env):
    db, work, lock = env
    sync.discover(db, work, fetch=fake_fetch(), pause=0)
    sync.fetch_stage(work, downloader=fake_downloader)
    archive(work)
    sync.extract_stage(work, processor=lambda t: {**fake_processor(t), "page_status": "extraction_failed"}
                       if t["page_number"] == 2 else fake_processor(t))
    out = sync.promote_stage(db, work, dry_run=False, lock_path=lock)
    assert out["ready_assets"] == 1
    assert out["incomplete"] == [{"asset_id": "new1-dddd", "reason": "pages_not_extracted", "pages": 1}]
    # The failed page is retried on the next extract run, then the asset promotes.
    sync.extract_stage(work, processor=fake_processor)
    assert sync.promote_stage(db, work, dry_run=False, lock_path=lock)["stats"]["packages_inserted"] == 1


def test_promote_records_the_archived_location_not_todays_remote(env, monkeypatch):
    db, work, lock = env
    sync.discover(db, work, fetch=fake_fetch(), pause=0)
    sync.fetch_stage(work, downloader=fake_downloader)
    sync.extract_stage(work, processor=fake_processor)
    unarchived = sync.promote_stage(db, work, dry_run=False, lock_path=lock)
    assert unarchived["ready_assets"] == 0
    assert {r["reason"] for r in unarchived["incomplete"]} == {"not_archived"}
    archive(work)
    monkeypatch.setenv("FOIPOP_ARCHIVE_REMOTE", "other-archive:elsewhere")
    assert sync.promote_stage(db, work, dry_run=False, lock_path=lock)["stats"]["packages_inserted"] == 2
    con = sqlite3.connect(db)
    uri = con.execute("SELECT local_pdf_uri FROM foipop_packages WHERE asset_id = 'new1-dddd'").fetchone()[0]
    con.close()
    assert uri == "example-archive:pdfs/2026/2026-02480-PRE__new1-dddd.pdf"


def test_promote_guards_lock_and_backup(env):
    db, work, lock = env
    sync.discover(db, work, fetch=fake_fetch(), pause=0)
    sync.fetch_stage(work, downloader=fake_downloader)
    archive(work)
    sync.extract_stage(work, processor=fake_processor)
    before = snapshot(db)
    with pytest.raises(sync.SyncError, match="not within"):
        sync.promote_stage(db, work, dry_run=False, lock_path=lock, require_backup=True, backup_age=lambda: 50.0)
    with pytest.raises(sync.SyncError, match="not within"):
        sync.promote_stage(db, work, dry_run=False, lock_path=lock, require_backup=True, backup_age=lambda: None)
    with sync.exclusive_lock(lock):
        with pytest.raises(sync.SyncError, match="another sync"):
            sync.promote_stage(db, work, dry_run=False, lock_path=lock)
    assert snapshot(db) == before
    out = sync.promote_stage(db, work, dry_run=False, lock_path=lock, require_backup=True, backup_age=lambda: 3.0)
    assert out["backup_age_hours"] == 3.0 and out["stats"]["packages_inserted"] == 2


def test_fetch_rejects_non_pdf_and_retries(env):
    db, work, _ = env
    sync.discover(db, work, fetch=fake_fetch(), pause=0)
    stats = sync.fetch_stage(work, downloader=lambda u, d: d.write_bytes(b"<html>login</html>"))
    assert stats == {"failed": 2} and not list((work / "spool").glob("*.pdf"))
    assert sync.fetch_stage(work, downloader=fake_downloader) == {"fetched": 2}


def test_archive_publish_cleanup_after_promote(env):
    db, work, lock = env
    sync.discover(db, work, fetch=fake_fetch(), pause=0)
    sync.fetch_stage(work, downloader=fake_downloader)
    sync.extract_stage(work, processor=fake_processor)
    remote = {}

    def copier(src: Path, dest: str) -> None:
        remote[dest] = src.stat().st_size

    stats = sync.archive_stage(work, dry_run=False, copier=copier, sizer=remote.get)
    assert stats == {"verified": 2}
    assert "example-archive:pdfs/2026/2026-02781-SNS__new2-cccc.pdf" in remote
    assert sync.archive_stage(work, dry_run=False, copier=copier, sizer=remote.get) == {"skipped_done": 2}
    sync.promote_stage(db, work, dry_run=False, lock_path=lock)
    seen = {}
    out = sync.publish_stage(db, work, dry_run=False,
                             refresher=lambda d, changed_assets: seen.setdefault("assets", changed_assets) and {"ok": 1})
    assert seen["assets"] == ("new1-dddd", "new2-cccc") and out["assets"] == 2
    plan = json.loads((work / "publish_plan.json").read_text())
    assert [s["step"] for s in plan["steps"]] == ["search_projection_refresh", "public_site_export",
                                                  "release_build_and_activate"]
    cleanup = sync.cleanup_stage(work, dry_run=False)
    assert cleanup["pdfs_removed"] == 2 and cleanup["bytes_freed"] > 0
    assert not list((work / "spool").glob("*.pdf"))
    # After cleanup a rerun neither re-downloads nor fails.
    assert sync.fetch_stage(work, downloader=lambda u, d: pytest.fail("re-downloaded")) == {"skipped_archived": 2}


def test_cleanup_keeps_unarchived_pdfs(env):
    db, work, lock = env
    run_pipeline(db, work, lock)
    (work / "archive.jsonl").unlink()
    out = sync.cleanup_stage(work, dry_run=False)
    assert out["pdfs_removed"] == 0 and sorted(out["pdfs_kept_unverified"]) == ["new1-dddd", "new2-cccc"]


def test_avif_dry_run_plans_new_assets_only(env, monkeypatch, tmp_path):
    db, work, lock = env
    run_pipeline(db, work, lock, dry_run=True)
    monkeypatch.setattr(sync, "PAGE_IMAGES", tmp_path / "no-page-images")
    out = sync.avif_stage(work, dry_run=True, db=db)
    assert out["status"] == "planned" and out["pages"] == 3
    assert "--upload" not in out["command"] and "--only-pilot" in out["command"]
    assert (work / "avif_assets.txt").read_text().split() == ["new1-dddd", "new2-cccc"]
    listing = (work / "avif_listing.lsf").read_text().splitlines()
    assert listing[0].endswith(";2026/2026-02480-PRE__new1-dddd.pdf")


def test_real_process_page_on_blank_pdf(env):
    if shutil.which("pdftotext") is None:
        pytest.skip("pdftotext missing")
    db, work, lock = env
    sync.discover(db, work, fetch=fake_fetch(), pause=0, only_assets=["new2-cccc"])
    sync.fetch_stage(work, downloader=fake_downloader)
    stats = sync.extract_stage(work, workers=1)
    assert stats.get("blank_page") == 1
    rec = next(iter(sync.staged_pages(work).values()))
    assert rec["text_source"] in {"page_classifier_rescue_20261211", "embedded_text"}
    assert "badge_honesty" in rec and rec["sync_version"] == sync.SYNC_VERSION


def test_blank_page_needs_no_ocr_engine(tmp_path, monkeypatch):
    if shutil.which("pdftotext") is None:
        pytest.skip("pdftotext missing")
    import rescue_foipop_empty_pages as rescue

    def no_engine():
        raise ModuleNotFoundError("No module named 'rapidocr'")

    monkeypatch.setattr(rescue, "ocr_engine", no_engine)
    make_pdf(tmp_path / "blank.pdf", 1)
    rec = rescue.process_page({"asset_id": "new2-cccc", "page_number": 1, "reason": "new_release",
                               "prior_text_source": None, "bucket": None, "pdf_path": str(tmp_path / "blank.pdf")})
    assert rec.get("error") is None
    assert rec["page_status"] == "blank_page"


def test_cli_dry_run(env, monkeypatch, capsys):
    db, work, lock = env
    monkeypatch.setattr(sync, "http_json", fake_fetch())
    monkeypatch.setattr(sync, "download_pdf", fake_downloader)
    real_discover = sync.discover
    monkeypatch.setattr(sync, "discover", lambda *a, **k: real_discover(*a, **{**k, "fetch": fake_fetch(), "pause": 0}))
    real_fetch = sync.fetch_stage
    monkeypatch.setattr(sync, "fetch_stage", lambda w: real_fetch(w, downloader=fake_downloader))
    real_extract = sync.extract_stage
    monkeypatch.setattr(sync, "extract_stage", lambda w, workers: real_extract(w, processor=fake_processor))
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    code = sync.main(["--database", str(db), "--work-dir", str(work), "--lock", str(lock),
                      "--stages", "discover,fetch,extract,promote,publish"])
    assert code == 0
    summary = json.loads((work / "summary.dry-run.json").read_text())
    assert summary["dry_run"] is True and summary["stages"]["discover"]["new_assets"] == 2
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    assert sync.main(["--stages", "bogus", "--work-dir", str(work)]) == 2


def test_rediscover_after_promote_keeps_delta_for_later_stages(env):
    db, work, lock = env
    run_pipeline(db, work, lock)
    manifest = sync.discover(db, work, fetch=fake_fetch(), pause=0)
    assert manifest["new_assets"] == 0
    assert sorted(r["asset_id"] for r in manifest["delta"]) == ["new1-dddd", "new2-cccc"]
    assert manifest["carried_from_previous_run"] == 2


def test_promote_receipt_and_rollback_accumulate_across_runs(env):
    db, work, lock = env
    before = snapshot(db)
    sync.discover(db, work, fetch=fake_fetch(), pause=0)
    sync.fetch_stage(work, downloader=fake_downloader)
    archive(work)
    sync.extract_stage(work, processor=lambda t: {**fake_processor(t), "page_status": "extraction_failed"}
                       if t["asset_id"] == "new2-cccc" else fake_processor(t))
    first = sync.promote_stage(db, work, dry_run=False, lock_path=lock)
    assert first["ready_assets"] == 1
    # Retry the failed asset in the same work dir.
    staged = [json.loads(l) for l in (work / "staged_pages.jsonl").read_text().splitlines() if l.strip()]
    (work / "staged_pages.jsonl").write_text("".join(json.dumps(r) + "\n" for r in staged
                                                     if r["asset_id"] != "new2-cccc"))
    sync.extract_stage(work, processor=fake_processor)
    sync.promote_stage(db, work, dry_run=False, lock_path=lock)
    receipt = json.loads((work / "promote_receipt.json").read_text())
    assert sorted(receipt["asset_ids"]) == ["new1-dddd", "new2-cccc"]
    assert sorted(sync.promoted_assets(work)) == ["new1-dddd", "new2-cccc"]
    con = sqlite3.connect(db)
    con.executescript((work / "rollback.sql").read_text())
    con.close()
    assert snapshot(db) == before


def test_avif_failure_raises(env, monkeypatch, tmp_path):
    db, work, lock = env
    run_pipeline(db, work, lock)
    with pytest.raises(sync.SyncError):
        sync.avif_stage(work, dry_run=False, db=db, runner=lambda cmd: 1)
