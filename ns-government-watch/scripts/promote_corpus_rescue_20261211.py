#!/usr/bin/env python3
"""Promote the 2026-12-11 corpus rescue staging files into canonical SQLite (#149, #150).

Inputs (staged by read-only rescue scripts, never written to canonical):
  P2  pending/pages.jsonl                 3,597 pages: pending_dec2026_import pages, empty legacy
                                          `ocr` pages and the 448 missing pages of y4fc-ykzq.
  P3  forms/run/detached_form_pages.jsonl 1,803 detached-column form pages re-OCR'd row by row.

Everything happens in ONE `BEGIN IMMEDIATE` transaction. Rerunning with the same inputs is a
no-op apart from identical upserts. History is preserved: earlier `foipop_page_texts` rows are
kept, earlier current classifications are marked superseded (never deleted), and every new text
row is `review_status='candidate'` — single-pass OCR is never labelled verified.

Usage:
  promote_corpus_rescue_20261211.py --db PATH --pending PATH --forms PATH [--dry-run]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

IMPORT_BATCH = "corpus_rescue_20261211"
PENDING_SOURCE = "pending_dec2026_import"
FORM_TEXT_SOURCE = "tesseract_rowgroup_rescue_20261211"
CLASSIFIER_VERSION = "corpus_rescue_page_status_20261211"
PROMOTABLE_P2_PRIOR = {PENDING_SOURCE, "ocr", None}
P2_TEXT_SOURCES = {"embedded_text", "rapidocr_rescue_20261211", "page_classifier_rescue_20261211"}
P2_PAGE_STATUSES = {"text", "minimal_text", "blank_page", "no_text_detected", "full_page_redaction"}
P2_RUN_ID = "foipop-model-run:corpus-rescue-20261211-p2-pages"
P3_RUN_ID = "foipop-model-run:corpus-rescue-20261211-p3-forms"
NEW_PACKAGE_ASSET = "y4fc-ykzq"


class PromotionError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def stable_id(prefix: str, *parts: str) -> str:
    return f"{prefix}:{hashlib.sha256('|'.join(parts).encode()).hexdigest()[:24]}"


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def word_count(text: str) -> int:
    return len(text.split())


def classification_for(row: dict[str, Any]) -> dict[str, Any]:
    """Map a P2 page_status to an honest public classification (no 'verified' anywhere)."""
    status = row["page_status"]
    embedded = row["text_source"] == "embedded_text"
    if status == "full_page_redaction":
        page_type, quality, warning = "withheld", "embedded_exact" if embedded else "usable_ocr", "none"
    elif status in {"blank_page", "no_text_detected"}:
        page_type, quality, warning = "blank", "embedded_exact" if embedded else "usable_ocr", "none"
    elif embedded:
        page_type, quality, warning = "unknown", "embedded_exact", "none"
    else:
        page_type, quality, warning = "unknown", "usable_ocr", "ocr_not_quote_safe"
    return {
        "page_type": page_type,
        "layout_risk": "unknown",
        "ocr_quality": quality,
        "needs_cleanup": 0,
        "cleanup_unit": "none",
        "public_warning": warning,
        "recommended_next_action": "none" if embedded else "deterministic_index_only",
    }


def validate_inputs(p2: list[dict[str, Any]], p3: list[dict[str, Any]]) -> dict[str, Any]:
    p2_ids = [r["page_id"] for r in p2]
    if len(p2_ids) != len(set(p2_ids)):
        raise PromotionError("P2 has duplicate page_id rows")
    for r in p2:
        if r.get("prior_text_source") not in PROMOTABLE_P2_PRIOR:
            raise PromotionError(f"P2 {r['page_id']}: unexpected prior_text_source {r.get('prior_text_source')!r}")
        if r.get("text_source") not in P2_TEXT_SOURCES:
            raise PromotionError(f"P2 {r['page_id']}: unexpected text_source {r.get('text_source')!r}")
        if r.get("page_status") not in P2_PAGE_STATUSES:
            raise PromotionError(f"P2 {r['page_id']}: unexpected page_status {r.get('page_status')!r}")
    p3_ok = [r for r in p3 if r.get("status") == "ok"]
    p3_ids = [r["page_id"] for r in p3_ok]
    if len(p3_ids) != len(set(p3_ids)):
        raise PromotionError("P3 has duplicate ok page_id rows")
    for r in p3_ok:
        if r.get("pdf_sha256_match") is not True:
            raise PromotionError(f"P3 {r['page_id']}: fetched PDF SHA-256 does not match")
        if not str(r.get("text") or "").strip():
            raise PromotionError(f"P3 {r['page_id']}: ok row with empty text")
    overlap = sorted(set(p2_ids) & set(p3_ids))
    # Deterministic rule: P3's row-aligned form text wins (it is applied after P2).
    return {"p3_ok": p3_ok, "p3_skipped": [r["page_id"] for r in p3 if r.get("status") != "ok"], "overlap": overlap}


def upsert_text(connection: sqlite3.Connection, *, page_id: str, asset_id: str, page_number: int,
                text_source: str, text: str, engine: str | None, model: str | None,
                confidence: float | None, provenance: dict[str, Any], raw: dict[str, Any]) -> None:
    connection.execute(
        """INSERT INTO foipop_page_texts
             (page_text_id, page_id, asset_id, page_number, text_source, text, engine, model,
              confidence, review_status, provenance_json, raw_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'candidate', ?, ?)
           ON CONFLICT(page_id, text_source) DO UPDATE SET
             text = excluded.text, engine = excluded.engine, model = excluded.model,
             confidence = excluded.confidence, review_status = 'candidate',
             provenance_json = excluded.provenance_json, raw_json = excluded.raw_json""",
        (stable_id("pt", page_id, text_source), page_id, asset_id, page_number, text_source, text,
         engine, model, confidence, dumps(provenance), dumps(raw)),
    )


def record_run(connection: sqlite3.Connection, *, run_id: str, task: str, provider: str, model: str,
               input_uri: str, input_sha: str, metrics: dict[str, Any], now: str) -> None:
    connection.execute(
        """INSERT INTO foipop_model_runs
             (model_run_id, task_name, provider, model, input_manifest_uri, input_manifest_sha256,
              started_at, completed_at, status, metrics_json, raw_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'complete', ?, ?)
           ON CONFLICT(model_run_id) DO UPDATE SET
             input_manifest_uri = excluded.input_manifest_uri,
             input_manifest_sha256 = excluded.input_manifest_sha256,
             metrics_json = excluded.metrics_json""",
        (run_id, task, provider, model, input_uri, input_sha, now, now, dumps(metrics),
         dumps({"import_batch": IMPORT_BATCH})),
    )


def apply_p2(connection: sqlite3.Connection, rows: Iterable[dict[str, Any]], now: str, stats: Counter) -> None:
    for r in rows:
        page_id, asset_id, page_number = r["page_id"], r["asset_id"], int(r["page_number"])
        text = str(r.get("text") or "")
        current = connection.execute(
            "SELECT text_source, raw_json FROM foipop_pages WHERE page_id = ?", (page_id,)
        ).fetchone()
        if current is None:
            if r.get("prior_text_source") is not None:
                raise PromotionError(f"{page_id}: staged as existing ({r['prior_text_source']}) but missing")
            raw: dict[str, Any] = {"page_id": page_id, "asset_id": asset_id, "page_number": page_number,
                                   "bucket": r.get("bucket")}
            connection.execute(
                "INSERT INTO foipop_pages (page_id, asset_id, page_number, raw_json) VALUES (?, ?, ?, ?)",
                (page_id, asset_id, page_number, dumps(raw)),
            )
            stats["p2_pages_inserted"] += 1
        else:
            source = current["text_source"]
            if source not in {r.get("prior_text_source"), r["text_source"]}:
                raise PromotionError(f"{page_id}: canonical text_source {source!r} moved since staging")
            raw = json.loads(current["raw_json"] or "{}")
            # Never overwrite a text row this batch did not write (e.g. a reviewed Tesseract
            # row stored under text_source='embedded_text'): keep it and the page's active text.
            existing = connection.execute(
                "SELECT text, provenance_json FROM foipop_page_texts WHERE page_id = ? AND text_source = ?",
                (page_id, r["text_source"]),
            ).fetchone()
            if existing is not None and (existing["text"] or "") != text and \
                    json.loads(existing["provenance_json"] or "{}").get("import_batch") != IMPORT_BATCH:
                stats["p2_kept_existing_text"] += 1
                continue
        raw[IMPORT_BATCH] = {
            "page_status": r["page_status"], "reason": r.get("reason"), "prior_text_source": r.get("prior_text_source"),
            "text_sha256": r.get("sha256"), "pdf_sha256": r.get("pdf_sha256"), "pdf_origin": r.get("pdf_origin"),
            "render_dpi": r.get("render_dpi"),
        }
        mean_conf = r.get("mean_conf")
        image_count = int(r.get("image_count") or 0)
        connection.execute(
            """UPDATE foipop_pages SET text = ?, text_source = ?, char_count = ?, word_count = ?, mean_conf = ?,
                 has_images = ?, image_count = ?, needs_vision_pass = 0, raw_json = ? WHERE page_id = ?""",
            (text, r["text_source"], len(text), word_count(text), mean_conf, 1 if image_count else 0,
             image_count, dumps(raw), page_id),
        )
        engine = "pdf_embedded_text" if r["text_source"] == "embedded_text" else r["text_source"]
        upsert_text(
            connection, page_id=page_id, asset_id=asset_id, page_number=page_number,
            text_source=r["text_source"], text=text, engine=engine, model=None,
            confidence=(float(mean_conf) / 100.0) if mean_conf is not None else None,
            provenance={"import_batch": IMPORT_BATCH, "model_run_id": P2_RUN_ID, "page_status": r["page_status"],
                        "pdf_sha256": r.get("pdf_sha256"), "text_sha256": r.get("sha256")},
            raw={"page_status": r["page_status"], "reason": r.get("reason")},
        )
        cls = classification_for(r)
        class_id = stable_id("foipop-page-classification", page_id, CLASSIFIER_VERSION)
        connection.execute(
            """UPDATE foipop_page_classifications SET is_current = 0, review_status = 'superseded'
               WHERE page_id = ? AND is_current = 1 AND classification_id != ?""",
            (page_id, class_id),
        )
        connection.execute(
            """INSERT INTO foipop_page_classifications
                 (classification_id, page_id, asset_id, page_number, model_run_id, classifier_version,
                  page_type, layout_risk, ocr_quality, needs_cleanup, cleanup_unit, public_warning,
                  reasons_json, evidence_json, recommended_next_action, is_current, review_status,
                  created_at, raw_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'candidate', ?, ?)
               ON CONFLICT(classification_id) DO UPDATE SET is_current = 1, review_status = 'candidate'""",
            (class_id, page_id, asset_id, page_number, P2_RUN_ID, CLASSIFIER_VERSION, cls["page_type"],
             cls["layout_risk"], cls["ocr_quality"], cls["needs_cleanup"], cls["cleanup_unit"],
             cls["public_warning"], dumps([r["page_status"], r.get("reason")]),
             dumps({"ink_fraction": r.get("ink_fraction"), "dark_fraction": r.get("dark_fraction"),
                    "image_cover": r.get("image_cover"), "char_count": len(text)}),
             cls["recommended_next_action"], now, dumps({"page_status": r["page_status"]})),
        )
        stats[f"p2_{r['page_status']}"] += 1
        stats["p2_pages"] += 1


def apply_p3(connection: sqlite3.Connection, rows: Iterable[dict[str, Any]], stats: Counter) -> None:
    for r in rows:
        page_id = r["page_id"]
        current = connection.execute(
            "SELECT asset_id, page_number, text_source, raw_json FROM foipop_pages WHERE page_id = ?", (page_id,)
        ).fetchone()
        if current is None:
            raise PromotionError(f"{page_id}: P3 page missing from canonical")
        if current["text_source"] not in {r.get("prior_text_source"), FORM_TEXT_SOURCE}:
            raise PromotionError(f"{page_id}: canonical text_source {current['text_source']!r} moved since staging")
        text = str(r["text"])
        upsert_text(
            connection, page_id=page_id, asset_id=current["asset_id"], page_number=int(current["page_number"]),
            text_source=FORM_TEXT_SOURCE, text=text, engine=r.get("engine"), model="tesseract",
            confidence=(float(r["mean_conf"]) / 100.0) if r.get("mean_conf") is not None else None,
            provenance={"import_batch": IMPORT_BATCH, "model_run_id": P3_RUN_ID,
                        "replaces_text_source": r.get("prior_text_source"), "engine_config": r.get("engine_config"),
                        "pdf_sha256": r.get("pdf_sha256"), "archive_pdf_path": r.get("archive_pdf_path")},
            raw={"detector_evidence": r.get("detector_evidence")},
        )
        raw = json.loads(current["raw_json"] or "{}")
        raw.setdefault(f"{IMPORT_BATCH}_forms", {"prior_text_source": r.get("prior_text_source")})
        connection.execute(
            "UPDATE foipop_pages SET text = ?, text_source = ?, char_count = ?, word_count = ?, mean_conf = ?, raw_json = ? WHERE page_id = ?",
            (text, FORM_TEXT_SOURCE, len(text), word_count(text), r.get("mean_conf"), dumps(raw), page_id),
        )
        stats["p3_pages"] += 1


def refresh_new_package(connection: sqlite3.Connection, asset_id: str, now: str) -> None:
    count, mean = connection.execute(
        "SELECT COUNT(*), AVG(mean_conf) FROM foipop_pages WHERE asset_id = ?", (asset_id,)
    ).fetchone()
    if count:
        connection.execute(
            """UPDATE foipop_packages SET page_count = ?, mean_ocr_confidence = ?, ocr_status = 'complete',
                 ocr_at = COALESCE(ocr_at, ?), has_figures = COALESCE(has_figures, 0),
                 needs_vision_pass = COALESCE(needs_vision_pass, 0),
                 pages_needing_vision = COALESCE(pages_needing_vision, 0)
               WHERE asset_id = ?""",
            (count, mean, now, asset_id),
        )


def promote(db: Path, pending: Path, forms: Path, *, dry_run: bool = False, now: str | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    p2 = read_jsonl(pending)
    p3 = read_jsonl(forms)
    checked = validate_inputs(p2, p3)
    connection = sqlite3.connect(str(db), isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    stats: Counter = Counter()
    try:
        connection.execute("BEGIN IMMEDIATE")
        record_run(connection, run_id=P2_RUN_ID, task="foipop_corpus_rescue_pages", provider="local",
                   model="pypdfium2+rapidocr", input_uri=str(pending), input_sha=sha256_file(pending),
                   metrics={"rows": len(p2)}, now=now)
        record_run(connection, run_id=P3_RUN_ID, task="foipop_detached_form_rescue", provider="local",
                   model="tesseract-rowgroup-v1", input_uri=str(forms), input_sha=sha256_file(forms),
                   metrics={"rows": len(p3), "ok": len(checked["p3_ok"]), "skipped": len(checked["p3_skipped"])},
                   now=now)
        apply_p2(connection, p2, now, stats)
        apply_p3(connection, checked["p3_ok"], stats)
        refresh_new_package(connection, NEW_PACKAGE_ASSET, now)
        pending_left = connection.execute(
            "SELECT COUNT(*) FROM foipop_pages WHERE text_source = ?", (PENDING_SOURCE,)
        ).fetchone()[0]
        verified_new = connection.execute(
            "SELECT COUNT(*) FROM foipop_page_texts WHERE text_source IN (?, ?, ?, ?) AND review_status != 'candidate'",
            (*sorted(P2_TEXT_SOURCES - {"embedded_text"}), FORM_TEXT_SOURCE, "embedded_text"),
        ).fetchone()[0]
        connection.execute("ROLLBACK" if dry_run else "COMMIT")
    except Exception:
        connection.execute("ROLLBACK")
        raise
    finally:
        connection.close()
    return {
        "dry_run": dry_run, "stats": dict(sorted(stats.items())), "pending_left": pending_left,
        "p3_skipped_not_ok": checked["p3_skipped"], "p2_p3_overlap": checked["overlap"],
        "non_candidate_rescue_rows": verified_new,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--pending", type=Path, required=True)
    parser.add_argument("--forms", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = promote(args.db, args.pending, args.forms, dry_run=args.dry_run)
    except PromotionError as error:
        print(f"promotion refused: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
