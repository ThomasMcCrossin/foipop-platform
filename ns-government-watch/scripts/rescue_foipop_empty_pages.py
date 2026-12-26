#!/usr/bin/env python3
"""Rescue empty FOIPOP pages into an isolated staging JSONL (#149).

Targets every page whose ``text_source`` starts with ``pending_`` plus empty legacy
``ocr`` pages and packages with no ``foipop_pages`` rows. The canonical SQLite file is
opened read-only (``mode=ro``); results go to ``<staging>/pages.jsonl`` and are imported
later in one serialized pass by ``import_foipop_page_rescue.py``.

Per page, in order:
1. ``pdftotext -layout`` embedded text (the convention of existing ``embedded_text`` rows),
   ignoring the publisher's "Intended for Public Use" stamp.
   The text is used only when ``foipop_text_visibility`` reports the page as clear.
2. If that text is missing, unusable, garbled or the page is image-dominated, render the page and
   measure ink. Near-black pages are ``full_page_redaction``; near-white pages
   ``blank_page``; everything else goes to RapidOCR (CPU) with column-faithful line
   assembly, and the better candidate by dictionary-word count wins.

PDFs come from the ``$FOIPOP_ARCHIVE_REMOTE`` cold copy (sha256-checked against
``foipop_packages.pdf_sha256``), falling back to the official ``download_url``. Each batch
is deleted after processing so disk stays flat. Reruns skip pages already in
``pages.jsonl``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from multiprocessing import Pool
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402

OCR_SOURCE = "rapidocr_rescue_20261211"
EMBEDDED_SOURCE = "embedded_text"
CLASSIFIER_SOURCE = "page_classifier_rescue_20261211"
RENDER_DPI = 200
STAMP_RE = re.compile(r"^\s*intended\s+for\s+public\s+use\s*$", re.I)
MIN_TEXT_CHARS = 40
REDACTION_DARK_FRACTION = 0.6
BLANK_INK_FRACTION = 0.003

_WORDS: set[str] | None = None
_OCR: Any = None


def words() -> set[str]:
    global _WORDS
    if _WORDS is None:
        path = Path("/usr/share/dict/words")
        _WORDS = {w.strip().lower() for w in path.read_text(errors="ignore").splitlines() if w.strip()} if path.exists() else set()
    return _WORDS


def strip_stamp(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not STAMP_RE.match(line))


def nonws(text: str) -> int:
    return len(re.sub(r"\s", "", text))


def good_words(text: str) -> int:
    vocab = words()
    return sum(1 for t in re.findall(r"[A-Za-z]{2,}", text) if t.lower() in vocab)


def alpha_tokens(text: str) -> int:
    return len(re.findall(r"[A-Za-z]{2,}", text))


def clean_layout(text: str) -> str:
    lines = [line.rstrip() for line in text.replace("\r", "").split("\n")]
    out: list[str] = []
    for line in lines:
        if line == "" and out and out[-1] == "":
            continue
        out.append(line)
    return "\n".join(out).strip("\n")


def connect_ro(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True)


def inventory(db: Path) -> list[dict[str, Any]]:
    """Every target page (page_number None = all pages of a zero-page package)."""
    conn = connect_ro(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT g.page_id, g.asset_id, g.page_number, g.text_source, g.raw_json,
               p.pdf_sha256, p.download_url,
               CASE WHEN g.text_source LIKE 'pending\\_%' ESCAPE '\\' THEN 'pending_text_source'
                    ELSE 'empty_legacy_ocr' END AS reason
        FROM foipop_pages g JOIN foipop_packages p USING (asset_id)
        WHERE g.text_source LIKE 'pending\\_%' ESCAPE '\\'
           OR (g.text_source = 'ocr' AND COALESCE(LENGTH(TRIM(g.text)), 0) = 0)
        ORDER BY g.asset_id, g.page_number
        """
    ).fetchall()
    targets = [
        {
            "page_id": r["page_id"],
            "asset_id": r["asset_id"],
            "page_number": r["page_number"],
            "prior_text_source": r["text_source"],
            "bucket": (json.loads(r["raw_json"] or "{}") or {}).get("bucket"),
            "pdf_sha256": r["pdf_sha256"],
            "download_url": r["download_url"],
            "reason": r["reason"],
        }
        for r in rows
    ]
    for r in conn.execute(
        """
        SELECT asset_id, pdf_sha256, download_url FROM foipop_packages p
        WHERE NOT EXISTS (SELECT 1 FROM foipop_pages g WHERE g.asset_id = p.asset_id)
        ORDER BY asset_id
        """
    ):
        targets.append(
            {
                "page_id": None,
                "asset_id": r["asset_id"],
                "page_number": None,
                "prior_text_source": None,
                "bucket": None,
                "pdf_sha256": r["pdf_sha256"],
                "download_url": r["download_url"],
                "reason": "zero_page_package",
            }
        )
    conn.close()
    return targets


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def gdrive_index(listing: Path) -> dict[str, str]:
    index: dict[str, str] = {}
    for line in listing.read_text().splitlines():
        rel = line.split(";", 1)[0]
        m = re.search(r"__([a-z0-9]{4}-[a-z0-9]{4})\.pdf$", rel)
        if m:
            index[m.group(1)] = rel
    return index


def fetch_batch(assets: list[dict[str, Any]], index: dict[str, str], tmp: Path, remote: str) -> dict[str, dict[str, Any]]:
    """Copy a batch from gdrive, verify sha256, fall back to the official URL."""
    tmp.mkdir(parents=True, exist_ok=True)
    files = [index[a["asset_id"]] for a in assets if a["asset_id"] in index]
    lst = tmp / "files.lst"
    lst.write_text("\n".join(files) + "\n")
    if files:
        subprocess.run(
            ["rclone", "copy", remote, str(tmp / "gd"), "--files-from", str(lst), "--transfers", "8"],
            check=False,
        )
    out: dict[str, dict[str, Any]] = {}
    for a in assets:
        aid = a["asset_id"]
        rel = index.get(aid)
        path = tmp / "gd" / rel if rel else None
        origin = "gdrive"
        if path is None or not path.exists() or (a["pdf_sha256"] and sha256_file(path) != a["pdf_sha256"]):
            path = tmp / "url" / f"{aid}.pdf"
            path.parent.mkdir(parents=True, exist_ok=True)
            origin = "official_download_url"
            try:
                req = urllib.request.Request(a["download_url"], headers={"User-Agent": "ns-foi-rescue/1.0"})
                with urllib.request.urlopen(req, timeout=300) as resp, path.open("wb") as fh:
                    shutil.copyfileobj(resp, fh)
            except Exception as exc:  # noqa: BLE001 - recorded per asset
                out[aid] = {"path": None, "origin": origin, "error": f"{type(exc).__name__}: {exc}"}
                continue
        digest = sha256_file(path)
        out[aid] = {
            "path": str(path),
            "origin": origin,
            "sha256": digest,
            "sha256_matches_db": (digest == a["pdf_sha256"]) if a["pdf_sha256"] else None,
        }
    return out


def ocr_engine() -> Any:
    global _OCR
    if _OCR is None:
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
        except ImportError:
            from rapidocr import RapidOCR  # type: ignore[no-redef]
        # Cap ONNX threads: the default grabs every core and 8 workers thrash the host.
        _OCR = RapidOCR(intra_op_num_threads=int(os.environ.get("OMP_NUM_THREADS", "1")), inter_op_num_threads=1)
    return _OCR


def assemble_lines(items: list[tuple[list[list[float]], str, float]]) -> str:
    """Rebuild column-faithful text from OCR boxes (like ``pdftotext -layout``)."""
    boxes = []
    for poly, text, score in items:
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        text = text.strip()
        if text:
            boxes.append((min(xs), max(xs), min(ys), max(ys), text))
    if not boxes:
        return ""
    widths = sorted((b[1] - b[0]) / max(len(b[4]), 1) for b in boxes)
    char_w = max(widths[len(widths) // 2], 1.0)
    boxes.sort(key=lambda b: ((b[2] + b[3]) / 2, b[0]))
    lines: list[list[tuple]] = []
    for b in boxes:
        cy, h = (b[2] + b[3]) / 2, b[3] - b[2]
        if lines:
            last = lines[-1]
            lcy = sum((x[2] + x[3]) / 2 for x in last) / len(last)
            lh = sum(x[3] - x[2] for x in last) / len(last)
            if abs(cy - lcy) <= 0.5 * max(min(h, lh), 1):
                last.append(b)
                continue
        lines.append([b])
    left = min(b[0] for b in boxes)
    out = []
    for line in lines:
        line.sort(key=lambda b: b[0])
        s = ""
        for b in line:
            col = int(round((b[0] - left) / char_w))
            s += " " * (max(col - len(s), 1) if s else col) + b[4]
        out.append(s.rstrip())
    return "\n".join(out)


def page_tasks(asset: dict[str, Any], pdf_path: str) -> list[dict[str, Any]]:
    import pypdfium2 as pdfium

    if asset["page_numbers"] is None:
        n = len(pdfium.PdfDocument(pdf_path))
        numbers = list(range(1, n + 1))
    else:
        numbers = asset["page_numbers"]
    tasks = []
    for num in numbers:
        meta = asset["meta"].get(num) or asset["meta"][None]
        tasks.append({**meta, "page_number": num, "pdf_path": pdf_path})
    return tasks


def process_page(task: dict[str, Any]) -> dict[str, Any]:
    import numpy as np
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    import foipop_text_visibility as visibility

    started = time.monotonic()
    n = task["page_number"]
    rec: dict[str, Any] = {k: task[k] for k in ("asset_id", "page_number", "reason", "prior_text_source", "bucket")}
    rec["page_id"] = task.get("page_id") or f"foipop-page:{task['asset_id']}:p{n:04d}"
    try:
        emb = subprocess.run(
            ["pdftotext", "-layout", "-enc", "UTF-8", "-f", str(n), "-l", str(n), task["pdf_path"], "-"],
            capture_output=True, text=True, timeout=120, check=False,
        ).stdout
        emb = clean_layout(emb.replace("\f", ""))
        emb_core = clean_layout(strip_stamp(emb))
        pdf = pdfium.PdfDocument(task["pdf_path"])
        page = pdf[n - 1]
        pw, ph = page.get_size()
        image_cover = 0.0
        image_count = 0
        for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=3):
            image_count += 1
            bounds, form = obj.get_bounds(), obj.container
            while form is not None:  # bounds inside a form XObject are in the form's space
                bounds, form = form.get_matrix().on_rect(*bounds), form.container
            l, b, r, t = bounds
            image_cover = max(image_cover, max(0.0, min(r, pw) - max(l, 0)) * max(0.0, min(t, ph) - max(b, 0)) / max(pw * ph, 1))
        checked = visibility.check_page(page, emb_core)
        rec["text_visibility"] = checked
        usable = checked["status"] == "clear"
        if not usable:
            emb_core = ""
        # OCR reads what a viewer shows: annotations drawn, redaction annotation areas blacked out.
        pil = page.render(scale=RENDER_DPI / 72, grayscale=True, draw_annots=True).to_pil().convert("L")
        unreadable: list[int] = []
        for x0, y0, x1, y1 in visibility.redaction_boxes(page, pil.width, pil.height, unreadable):
            pil.paste(0, (x0, y0, x1, y1))
        if unreadable:
            checked["annotations_unreadable"] = True
        img = np.asarray(pil)
        dark = float((img < 100).mean())
        ink = float((img < 200).mean())
        emb_alpha = alpha_tokens(emb_core)
        emb_good = good_words(emb_core)
        garbled = emb_alpha >= 10 and emb_good / emb_alpha < 0.4
        # A pure-white render has nothing to read, so it needs no (optional) OCR engine.
        needs_ocr = bool(img.min() < 255) and (nonws(emb_core) < MIN_TEXT_CHARS or image_cover >= 0.5 or garbled)
        rec.update({
            "dark_fraction": round(dark, 4), "ink_fraction": round(ink, 4),
            "image_cover": round(image_cover, 3), "image_count": image_count,
            "embedded_chars": nonws(emb_core), "embedded_good_words": emb_good,
            "embedded_garbled": garbled,
        })
        text, source, conf, ocr_meta = emb_core, EMBEDDED_SOURCE, 100.0, None
        if not usable:
            source, conf = OCR_SOURCE, None
        if needs_ocr:
            items, _ = ocr_engine()(np.asarray(pil.convert("RGB")))
            items = items or []
            ocr_text = clean_layout(strip_stamp(assemble_lines(items)))
            scores = [float(i[2]) for i in items if str(i[1]).strip() and not STAMP_RE.match(str(i[1]))]
            ocr_good = good_words(ocr_text)
            ocr_meta = {"chars": nonws(ocr_text), "good_words": ocr_good, "boxes": len(items)}
            rec["ocr"] = ocr_meta
            if ocr_good > emb_good * 1.15 + 3 or (emb_good == 0 and nonws(ocr_text) > nonws(emb_core)):
                text, source = ocr_text, OCR_SOURCE
                conf = round(100 * sum(scores) / len(scores), 2) if scores else None
        chars = nonws(text)
        if chars < MIN_TEXT_CHARS and dark >= REDACTION_DARK_FRACTION:
            status = "full_page_redaction"
        elif chars == 0 and ink < BLANK_INK_FRACTION:
            status = "blank_page"
        elif chars < MIN_TEXT_CHARS and ink < BLANK_INK_FRACTION:
            status = "blank_page"  # only a page number / stray mark on a white page
        elif chars == 0:
            status = "no_text_detected"  # ink but no legible text (photo, figure, handwriting)
        elif chars < MIN_TEXT_CHARS:
            status = "minimal_text"
        else:
            status = "text"
        if status in ("full_page_redaction", "blank_page") and chars == 0:
            source, conf = CLASSIFIER_SOURCE, None
        rec.update({
            "text": text,
            "text_source": source,
            "char_count": len(text),
            "word_count": len(text.split()),
            "page_status": status,
            "mean_conf": conf,
            "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "render_dpi": RENDER_DPI,
            "elapsed_s": round(time.monotonic() - started, 2),
        })
    except Exception as exc:  # noqa: BLE001 - recorded so the gap is visible, never dropped
        rec.update({"page_status": "extraction_failed", "error": f"{type(exc).__name__}: {exc}", "text": None})
    return rec


def init_worker() -> None:
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, "1")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--database", type=Path, help="canonical SQLite (default: $NS_FOI_CANONICAL_DB or this checkout's data/)")
    ap.add_argument("--staging-dir", type=Path)
    ap.add_argument("--remote", help="rclone path of the PDF archive (default: $FOIPOP_ARCHIVE_REMOTE)")
    ap.add_argument("--gdrive-listing", type=Path, help="rclone lsf -R --format ps listing of gdrive pdfs")
    ap.add_argument("--batch-assets", type=int, default=15)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit-assets", type=int)
    ap.add_argument("--only-assets", help="comma-separated asset ids (trials)")
    args = ap.parse_args(argv)

    remote = runtime_paths.archive_remote(args.remote)
    staging: Path = args.staging_dir or runtime_paths.artifacts_root() / "corpus-rescue-20261211" / "pending"
    staging.mkdir(parents=True, exist_ok=True)
    targets = inventory(args.database or runtime_paths.canonical_database())
    with (staging / "inventory.jsonl").open("w") as fh:
        for t in targets:
            fh.write(json.dumps(t, sort_keys=True) + "\n")
    listing = args.gdrive_listing or staging / "gdrive_listing.txt"
    if not listing.exists():
        listing.write_text(subprocess.run(["rclone", "lsf", "-R", "--files-only", "--format", "ps", remote], capture_output=True, text=True, check=True).stdout)
    index = gdrive_index(listing)

    out_path = staging / "pages.jsonl"
    done: set[tuple[str, int]] = set()
    done_assets: set[str] = set()
    if out_path.exists():
        for line in out_path.read_text().splitlines():
            r = json.loads(line)
            if r.get("page_status") != "extraction_failed":
                done.add((r["asset_id"], r["page_number"]))
                if r["reason"] == "zero_page_package":
                    done_assets.add(r["asset_id"])

    assets: dict[str, dict[str, Any]] = {}
    for t in targets:
        a = assets.setdefault(t["asset_id"], {"asset_id": t["asset_id"], "pdf_sha256": t["pdf_sha256"], "download_url": t["download_url"], "page_numbers": [], "meta": {}})
        meta = {k: t[k] for k in ("asset_id", "page_id", "reason", "prior_text_source", "bucket")}
        if t["page_number"] is None:
            a["page_numbers"] = None
            a["meta"][None] = meta
        elif (t["asset_id"], t["page_number"]) not in done:
            a["page_numbers"].append(t["page_number"])
            a["meta"][t["page_number"]] = meta
    todo = [a for a in assets.values() if (a["page_numbers"] is None and a["asset_id"] not in done_assets) or a["page_numbers"]]
    if args.only_assets:
        wanted = set(args.only_assets.split(","))
        todo = [a for a in todo if a["asset_id"] in wanted]
    if args.limit_assets:
        todo = todo[: args.limit_assets]
    print(f"targets={len(targets)} assets={len(assets)} todo_assets={len(todo)}", flush=True)

    fetch_log = staging / "fetch_log.jsonl"
    tmp_root = staging / "tmp_pdfs"
    with Pool(args.workers, initializer=init_worker) as pool, out_path.open("a") as out, fetch_log.open("a") as flog:
        for start in range(0, len(todo), args.batch_assets):
            batch = todo[start : start + args.batch_assets]
            tmp = tmp_root / f"batch-{start:04d}"
            fetched = fetch_batch(batch, index, tmp, remote)
            tasks: list[dict[str, Any]] = []
            for a in batch:
                info = fetched[a["asset_id"]]
                flog.write(json.dumps({"asset_id": a["asset_id"], **{k: v for k, v in info.items() if k != "path"}}) + "\n")
                if not info.get("path"):
                    continue
                for task in page_tasks(a, info["path"]):
                    task.update({"pdf_origin": info["origin"], "pdf_sha256": info["sha256"]})
                    tasks.append(task)
            flog.flush()
            statuses: Counter[str] = Counter()
            for rec in pool.imap_unordered(process_page, tasks, chunksize=1):
                src = next(t for t in tasks if t["asset_id"] == rec["asset_id"])
                rec["pdf_origin"], rec["pdf_sha256"] = src["pdf_origin"], src["pdf_sha256"]
                out.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
                statuses[rec["page_status"]] += 1
            out.flush()
            shutil.rmtree(tmp, ignore_errors=True)
            print(f"batch {start}-{start + len(batch)} pages={len(tasks)} {dict(statuses)}", flush=True)
    shutil.rmtree(tmp_root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
