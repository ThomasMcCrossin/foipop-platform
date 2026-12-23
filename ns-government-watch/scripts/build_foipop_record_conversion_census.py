#!/usr/bin/env python3
"""Freeze all local PDFs and a compact, claim-specific private evidence index.

No canonical writes, inference, rendering, remote access or publication. A failed
or drifted generation is retained but never sealed. See conversion-census.md.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import time
import zlib
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from foipop_conversion_census import (
    SCHEMA, SourceDrift, check_database, database_identity, digest, encoded,
    file_digest, readonly, scan_rows, stat_identity,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import foipop_runtime_paths as runtime_paths  # noqa: E402

LUNA_SHA = "72b7182f45fc125ff69ce8a4e0bdd652f755ccf4b6f5a31bed99d0b642f4813b"
LAYOUT_SHA = "716e22a0ea7d9a3823cdc37c79a010766594ca058181befb38d8111c56cedd97"

DDL = """
CREATE TABLE records(record_id TEXT PRIMARY KEY, official_source_url TEXT,
 official_pdf_url TEXT, metadata_json TEXT NOT NULL, pdf_json TEXT NOT NULL,
 warnings_json TEXT NOT NULL);
CREATE TABLE sources(source_id TEXT PRIMARY KEY, canonical_page_id TEXT,
 identity_kind TEXT NOT NULL, record_id TEXT NOT NULL, page_number INTEGER NOT NULL,
 pdf_sha256 TEXT, source_status TEXT NOT NULL, baseline_text_ref TEXT,
 selected_text_ref TEXT, redaction_text_ref TEXT, quality_json TEXT NOT NULL,
 coverage_json TEXT NOT NULL);
CREATE INDEX sources_record ON sources(record_id,page_number);
CREATE TABLE evidence(evidence_id TEXT PRIMARY KEY, source_id TEXT, claim_kind TEXT NOT NULL,
 origin TEXT NOT NULL, locator_json TEXT NOT NULL, row_sha256 TEXT NOT NULL,
 source_image_sha256 TEXT, identity_status TEXT NOT NULL, review_status TEXT,
 selection_role TEXT NOT NULL, summary_json TEXT NOT NULL, payload_sha256 TEXT);
CREATE INDEX evidence_source ON evidence(source_id,claim_kind);
CREATE TABLE payloads(sha256 TEXT PRIMARY KEY, body BLOB NOT NULL);
CREATE TABLE images(source_id TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT,
 status TEXT NOT NULL, byte_size INTEGER, origin TEXT NOT NULL, stat_json TEXT,
 PRIMARY KEY(source_id,path));
CREATE TABLE files(path TEXT PRIMARY KEY, sha256 TEXT, stat_json TEXT, role TEXT NOT NULL);
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def local_path(value) -> Path | None:
    if not value:
        return None
    parsed = urlparse(str(value))
    if parsed.scheme == "file":
        if parsed.netloc not in ("", "localhost"):
            return None
        return Path(unquote(parsed.path))
    if not parsed.scheme and str(value).startswith("/"):
        return Path(value)
    return None


def pdf_count(path: Path) -> tuple[int | None, str | None]:
    try:
        result = subprocess.run(["pdfinfo", str(path)], capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return None, "pdfinfo_timeout"
    if result.returncode:
        return None, "pdfinfo_failed:" + result.stderr.decode(errors="replace")[:500]
    match = re.search(rb"^Pages:\s+(\d+)\s*$", result.stdout, re.MULTILINE)
    return (int(match[1]), None) if match else (None, "pdfinfo_page_count_unknown")


def default_external(corpus: Path) -> list[dict]:
    """Named final inputs from inventory.md, not recursive latest-result selection."""
    packs = corpus / "orchestration/agent-packs"
    july = corpus / "orchestration/2026-07-05-full-corpus-understanding"
    o = packs / "2026-07-13/AP-OCR-009-012/20260713T212624Z"
    luna = packs / "2026-08-24/AP-VISION-LUNA-5000-001"
    semantic = packs / "2026-08-27/AP-SEMANTIC-REGION-5000-001"
    inputs = [
        {"path": str(luna / "selection.jsonl"), "kind": "image_locator"},
        {"path": str(semantic / "frozen-population.jsonl"), "kind": "image_locator"},
        {"path": str(luna / "accepted-results/foipop-luna-5000-accepted-results.jsonl"),
         "kind": "luna", "sha256": LUNA_SHA},
        {"path": str(semantic / "candidate-calibration-layout-a6-v1.jsonl"),
         "kind": "layout", "sha256": LAYOUT_SHA},
    ]
    dirs = [july / "ocr-consensus-synthesis" / name for name in (
        "worker-n-shard-0001-plus-easyocr", "shard-0002-plus-easyocr",
        *(f"canteen-shard-{n:04d}-full-plus-easyocr" for n in range(1, 9)))]
    dirs += [o / "ocr-consensus-synthesis" / f"canteen-shard-{n:04d}-full-plus-easyocr" for n in (9, 10)]
    dirs += [o / "shard-0011-final-three-engine-synthesis-20260720T220300Z/synthesis",
             o / "ocr-consensus-synthesis/canteen-shard-0012-three-engine-followthrough-20260723"]
    for directory in dirs:
        for kind, filename in (("ocr_candidate", "ocr_consensus_candidate_manifest.jsonl"),
                               ("consensus", "ocr_consensus_outputs.jsonl")):
            item = {"path": str(directory / filename), "kind": kind}
            if "shard-0012" in str(directory):
                item["sha256"] = ("6d34750d0df0c1f9e2e4ac5857c3ca908eab9de5515d9ec4be40a43b8b5a75f4"
                                  if kind == "ocr_candidate" else
                                  "ef5cbd3c8d8986668238673015ee2db15e4a514e452c222c32679a194b46b9d0")
            inputs.append(item)
    multi = packs / "2026-07-13/AP-MULTIMODAL-001/20260713T211416Z/outputs"
    for kind, name in (("chart", "chart_outputs.jsonl"), ("diagram", "diagram_outputs.jsonl"),
                       ("description", "image_figure_descriptions.jsonl")):
        inputs.append({"path": str(multi / name), "kind": kind})
    inputs.append({"path": str(packs / "2026-08-19/AP-FULL-EXTRACTION-001/20260819T205856Z/outputs/combined.output.jsonl"),
                   "kind": "full_extraction"})
    # Only scored waves, never the explicitly contaminated attempt.
    for score in sorted((july / "targeted-visual-verification").glob("*/score-report.json")):
        if "contaminated" not in str(score):
            inputs.extend({"path": str(p), "kind": "localized_verification"}
                          for p in sorted((score.parent / "packets/outputs").glob("*.output.jsonl")))
    return inputs


class Builder:
    def __init__(self, database: Path, corpus: Path, output: Path, *, external=None, free_floor_gib=64):
        if not database.is_absolute() or not corpus.is_absolute() or not output.is_absolute():
            raise ValueError("database, corpus and output must be absolute paths")
        self.database, self.corpus, self.output = database, corpus, output
        self.external = default_external(corpus) if external is None else external
        self.free_floor = int(free_floor_gib * 1024**3)
        self.source = database_identity(database)
        self.sources = {}  # canonical IDs -> small identity/selection metadata, not evidence bodies
        self.by_number = {}
        self.pdfs = {}
        self.missing = []
        self.counts = Counter()
        self.c = None

    def guard(self):
        check_database(self.database, self.source["stat"])
        if shutil.disk_usage(self.output.parent).free < self.free_floor:
            raise RuntimeError("free disk below configured floor; 40 GiB backup reserve remains protected")

    def track_file(self, path: Path, role: str, expected=None):
        self.guard()
        old = self.c.execute("SELECT * FROM files WHERE path=?", (str(path),)).fetchone()
        if old:
            if stat_identity(path) != json.loads(old["stat_json"]):
                raise SourceDrift(f"input changed: {path}")
            sha = old["sha256"]
        else:
            before = stat_identity(path)
            sha = file_digest(path)
            self.c.execute("INSERT INTO files VALUES(?,?,?,?)", (str(path), sha, encoded(before).decode(), role))
        if expected and expected != sha:
            raise SourceDrift(f"pinned artifact digest mismatch: {path}")
        return sha

    def add_image(self, source_id, value, origin):
        path = local_path(value)
        if path is not None:
            self.c.execute("INSERT OR IGNORE INTO images VALUES(?,?,NULL,'unresolved',NULL,?,NULL)",
                           (source_id, str(path), origin))

    def evidence(self, row, *, origin, claim, locator, source_id=None, role="candidate", freeze=False,
                 image_sha=None, summary=None, evidence_id=None):
        raw = encoded(row)
        sha = digest(raw)
        eid = evidence_id or "e:" + digest(encoded([origin, locator]))
        if freeze:
            self.c.execute("INSERT OR IGNORE INTO payloads VALUES(?,?)", (sha, zlib.compress(raw)))
        status = "identity_unknown" if source_id is None else "canonical_generation_bound"
        source = self.sources.get(source_id, {})
        if source and source["status"] != "pdf_verified":
            status = source["status"]
        elif source_id is not None and image_sha:
            status = "image_hash_pending"
        elif source_id is not None and locator["kind"] == "jsonl":
            status = "source_hash_unknown"
        self.c.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
            eid, source_id, claim, origin, encoded(locator).decode(), sha, image_sha, status,
            row.get("review_status", "candidate"), role, encoded(summary or {}).decode(), sha if freeze else None))
        self.counts["evidence:" + origin] += 1
        return eid

    def build_records(self):
        records = {r["asset_id"]: r for r in scan_rows(self.database, self.source, "foipop_packages")}
        self.pdf_listing = sorted(str(p) for p in (self.corpus / "pdfs").glob("*.pdf"))
        for name in self.pdf_listing:
            path = Path(name)
            records.setdefault(path.stem, {"asset_id": path.stem, "orphan_local_pdf": True})
        for i, (record_id, row) in enumerate(sorted(records.items())):
            self.guard()
            warnings = []
            preferred = self.corpus / "pdfs" / (record_id + ".pdf")
            stored = local_path(row.get("local_pdf_uri"))
            path = preferred if preferred.is_file() else stored
            pdf = {"path": str(path) if path else None, "sha256": None, "byte_size": None,
                   "page_count": None, "status": "pdf_missing", "declared_sha256": row.get("pdf_sha256"),
                   "declared_page_count": row.get("page_count")}
            if path and path.is_file():
                sha = self.track_file(path, "pdf")
                pages, error = pdf_count(path)
                # Counting must refer to the same bytes that were hashed.
                self.track_file(path, "pdf")
                pdf.update(sha256=sha, byte_size=path.stat().st_size, page_count=pages,
                           status="pdf_verified" if sha == row.get("pdf_sha256") else "pdf_hash_unknown")
                if row.get("pdf_sha256") and sha != row["pdf_sha256"]:
                    pdf["status"] = "pdf_hash_mismatch"
                if error:
                    warnings.append(error)
                if row.get("page_count") != pages:
                    warnings.append("declared_page_count_differs")
                if path != stored:
                    warnings.append("stored_pdf_locator_rebased_to_local_file")
                self.counts["pdf_bytes"] += pdf["byte_size"]
                self.counts["pdf_pages"] += pages or 0
                self.counts["pdf_counted"] += pages is not None
            if pdf["status"] != "pdf_verified":
                warnings.append(pdf["status"])
            if row.get("orphan_local_pdf"):
                warnings.append("no_canonical_package")
            # Do not duplicate per-page OCR metadata embedded in package raw_json.
            metadata = {k: v for k, v in row.items() if k not in {"raw_json", "metadata_json"}}
            metadata["canonical_package_row_sha256"] = digest(encoded(row))
            self.c.execute("INSERT INTO records VALUES(?,?,?,?,?,?)", (
                record_id, row.get("source_url") or row.get("catalog_permalink"), row.get("download_url"),
                encoded(metadata).decode(), encoded(pdf).decode(), encoded(warnings).decode()))
            self.pdfs[record_id] = pdf
            self.counts["records"] += 1
            self.counts[pdf["status"]] += 1
            if i % 250 == 0:
                self.c.commit()
                print(f"PDFs {i + 1}/{len(records)}", flush=True)

    def build_sources(self):
        for row in scan_rows(self.database, self.source, "foipop_pages"):
            sid, asset, number = row["page_id"], row["asset_id"], row["page_number"]
            pdf = self.pdfs[asset]
            status = pdf["status"]
            if pdf["page_count"] is not None and not 1 <= number <= pdf["page_count"]:
                status = "canonical_page_outside_pdf"
            self.insert_source(sid, asset, number, "canonical", status, row)
            base = self.evidence(row, origin="foipop_pages", claim="text", source_id=sid,
                                 role="baseline", freeze=True,
                                 locator={"kind": "sqlite", "table": "foipop_pages", "key": "page_id", "value": sid},
                                 summary={"text_source": row.get("text_source"), "text_nonempty": bool(row.get("text")),
                                          "redaction_check_required": True})
            self.c.execute("UPDATE sources SET baseline_text_ref=?,selected_text_ref=? WHERE source_id=?", (base, base, sid))
            self.sources[sid]["baseline"] = base
            self.add_image(sid, row.get("page_image_uri"), "canonical_page_image_uri")
        for asset, pdf in sorted(self.pdfs.items()):
            for number in range(1, (pdf["page_count"] or 0) + 1):
                if (asset, number) not in self.by_number:
                    sid = f"synthetic-pdf-page:{asset}:{pdf['sha256']}:p{number:04d}"
                    self.insert_source(sid, asset, number, "synthetic_pdf_page", pdf["status"], {})
        self.c.commit()
        print(f"Sources {len(self.sources)}", flush=True)

    def insert_source(self, sid, asset, number, kind, status, row):
        self.sources[sid] = {"asset": asset, "number": number, "status": status,
                             "text_source": row.get("text_source"), "nonempty": bool(row.get("text"))}
        self.by_number[(asset, number)] = sid
        quality = {k: row.get(k) for k in ("needs_vision_pass", "render_failed", "vision_reasons_json",
                                          "mean_conf", "has_images", "has_figure")}
        quality.update(public_warning="unknown", ocr_quality="unknown", confidence_bucket="unknown",
                       redaction_check_required=True)
        self.c.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?,NULL,NULL,NULL,?,?)", (
            sid, sid if kind == "canonical" else None, kind, asset, number,
            self.pdfs[asset]["sha256"], status, encoded(quality).decode(), "{}"))
        standard = self.corpus / "ocr/pages" / asset / f"p{number:04d}.png"
        if standard.is_file():
            self.add_image(sid, str(standard), "standard_page_path")
        self.counts["sources"] += 1
        self.counts["sources:" + kind] += 1

    def canonical_evidence(self):
        with closing(readonly(self.database)) as source:
            tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            primary_keys = {t: next(r[1] for r in source.execute(f'PRAGMA table_info("{t}")') if r[5])
                            for t in tables if t.startswith("foipop_") and not t.endswith("fts")
                            and any(r[5] for r in source.execute(f'PRAGMA table_info("{t}")'))}
        lanes = {"foipop_page_texts": "text", "foipop_page_regions": "region",
                 "foipop_page_classifications": "quality", "foipop_page_quality_features": "quality_feature",
                 "foipop_vision_results": "vision", "foipop_image_descriptions": "description",
                 "foipop_region_representations": "representation", "foipop_visual_evidence_crops": "crop",
                 "foipop_model_runs": "model_run", "foipop_prompt_versions": "prompt_version"}
        for family, children in (("table", ("artifacts", "columns", "rows", "cells")),
                                 ("chart", ("artifacts", "axes", "series", "datapoints")),
                                 ("diagram", ("artifacts", "nodes", "edges"))):
            for child in children:
                lanes[f"foipop_{family}_{child}"] = family if child == "artifacts" else family + "_" + child
        # Later canonical OCR migrations are indexed if already present in this generation.
        for t in tables:
            if t.startswith("foipop_ocr_"):
                lanes[t] = "canonical_ocr"
        parents = {}
        for table, claim in lanes.items():
            if table not in tables:
                self.missing.append({"table": table, "reason": "schema_absent"})
                continue
            key = primary_keys[table]
            for index, row in enumerate(scan_rows(self.database, self.source, table)):
                sid = row.get("page_id")
                if sid not in self.sources:
                    sid = parents.get(row.get("table_artifact_id") or row.get("chart_artifact_id") or row.get("diagram_artifact_id"))
                if table.endswith("_artifacts") and sid:
                    parents[row[key]] = sid
                role, freeze, summary = "candidate", False, {}
                image_sha = row.get("input_image_sha256") or row.get("source_image_sha256")
                if table == "foipop_page_texts":
                    summary = {k: row.get(k) for k in ("text_source", "engine", "model", "confidence", "review_status")}
                    summary["text_nonempty"] = bool(row.get("text"))
                    summary["redaction_check_required"] = True
                    if sid and row["text_source"] == self.sources[sid]["text_source"]:
                        role, freeze = "canonical_selected", True
                    elif row["text_source"] == "visible_redactions_public_text":
                        role, freeze = "redaction_candidate", True
                elif table == "foipop_page_regions":
                    summary = {k: row.get(k) for k in ("region_id", "region_type", "bbox_json", "extraction_source", "review_status")}
                    freeze = row.get("region_type") == "redaction"
                elif claim == "quality" and row.get("is_current") and sid:
                    qrow = self.c.execute("SELECT quality_json FROM sources WHERE source_id=?", (sid,)).fetchone()
                    quality = json.loads(qrow[0])
                    quality.update({k: row.get(k) for k in ("ocr_quality", "public_warning", "confidence", "page_type", "layout_risk",
                                                           "uncertainty", "reasons_json", "recommended_next_action", "review_status")})
                    quality["confidence_bucket"] = ("low" if row.get("public_warning") == "visual_check_needed" else
                        "unusable" if row.get("ocr_quality") == "unusable_ocr" else
                        "medium" if row.get("ocr_quality") in {"embedded_exact", "good_ocr", "usable_ocr"}
                        and not quality.get("needs_vision_pass") else "unknown")
                    self.c.execute("UPDATE sources SET quality_json=? WHERE source_id=?", (encoded(quality).decode(), sid))
                    role = "current_quality"
                elif claim in {"vision", "description", "representation", "crop", "model_run", "prompt_version"} or claim.startswith(("table", "chart", "diagram")):
                    freeze = True
                    summary = {k: row.get(k) for k in ("region_id", "table_artifact_id", "chart_artifact_id", "diagram_artifact_id", "source_prompt_version", "source_model_run_id", "source_tool_name", "source_tool_version") if row.get(k) is not None}
                eid = self.evidence(row, origin=table, claim=claim, source_id=sid, role=role, freeze=freeze,
                                    image_sha=image_sha, summary=summary,
                                    locator={"kind": "sqlite", "table": table, "key": key, "value": row[key]})
                if role in {"canonical_selected", "redaction_candidate"}:
                    column = "selected_text_ref" if role == "canonical_selected" else "redaction_text_ref"
                    self.c.execute(f"UPDATE sources SET {column}=? WHERE source_id=?", (eid, sid))
                if sid:
                    self.add_image(sid, row.get("input_image_uri") or row.get("source_image_uri"), table)
                if index % 1024 == 0:
                    self.guard()
                    self.c.commit()
            self.c.commit()
            print(f"Evidence {table}: {self.counts['evidence:' + table]}", flush=True)

    def external_evidence(self):
        for spec in self.external:
            path, kind = Path(spec["path"]), spec["kind"]
            if not path.is_absolute():
                raise ValueError("external evidence paths must be absolute")
            if not path.is_file():
                self.missing.append({"path": str(path), "reason": "external_file_missing", "kind": kind})
                continue
            sha = self.track_file(path, "external:" + kind, spec.get("sha256"))
            with path.open("rb") as f:
                while True:
                    offset = f.tell()
                    line = f.readline()
                    if not line:
                        break
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    identity = row.get("envelope") or row.get("source") or row
                    asset, number = identity.get("asset_id"), identity.get("page_number")
                    declared = identity.get("page_id") or identity.get("eval_item_id")
                    sid = self.by_number.get((asset, number))
                    if declared and declared != sid:
                        sid = None  # Do not accept page-number matches over conflicting original IDs.
                    image_sha = identity.get("input_image_sha256") or identity.get("source_image_sha256")
                    declared_pdf = identity.get("source_pdf_sha256")
                    pdf_conflict = bool(sid and declared_pdf and declared_pdf != self.pdfs[asset]["sha256"])
                    if sid and not pdf_conflict:
                        self.add_image(sid, identity.get("source_image_path") or identity.get("source_image_uri") or identity.get("page_image_uri"), kind)
                    if kind == "image_locator":
                        # Locator is evidence too: retain its PDF/image hash and exact row reference.
                        claim = "image_locator"
                    else:
                        claim = {"luna": "vision", "consensus": "text", "ocr_candidate": "text", "layout": "layout"}.get(kind, kind)
                    summary = {k: row.get(k) for k in ("decision", "public_warning", "confidence", "agreement_score", "independent_engine_count",
                        "engine_family", "span_id", "span_type", "candidate_text_ids", "prompt_version", "model", "provider", "run_id") if row.get(k) is not None}
                    selector = {k: identity[k] for k in ("region_id", "bbox", "span_id", "span_type", "item_id") if k in identity}
                    if selector:
                        summary["source_selector"] = selector
                    if kind == "layout":
                        summary["region_count"] = len(row.get("regions", []))
                    if kind in {"consensus", "ocr_candidate", "luna"}:
                        summary["text_nonempty"] = bool(row.get("display_text") or row.get("candidate_text"))
                        summary["redaction_check_required"] = True
                    eid = self.evidence(row, origin="external:" + kind, claim=claim, source_id=sid,
                                  image_sha=image_sha, summary=summary,
                                  role="accepted_file_candidate" if kind == "luna" else "candidate",
                                  locator={"kind": "jsonl", "path": str(path), "file_sha256": sha, "offset": offset, "length": len(line)})
                    if pdf_conflict:
                        self.c.execute("UPDATE evidence SET identity_status='pdf_hash_mismatch' WHERE evidence_id=?", (eid,))
            self.track_file(path, "external:" + kind, sha)
            self.c.commit()
            print(f"External {kind}: {path.name}", flush=True)

    def verify_images(self):
        # Image paths are only source locators. Hash them; never render/hydrate here.
        rows = self.c.execute("SELECT source_id,path FROM images ORDER BY source_id,path").fetchall()
        for index, row in enumerate(rows):
            sid, name = row
            path = Path(name)
            if path.is_file():
                sha = self.track_file(path, "image")
                stat = stat_identity(path)
                self.c.execute("UPDATE images SET sha256=?,status='available',byte_size=?,stat_json=? WHERE source_id=? AND path=?",
                               (sha, stat["size"], encoded(stat).decode(), sid, name))
            else:
                self.c.execute("UPDATE images SET status='missing' WHERE source_id=? AND path=?", (sid, name))
            if index % 1000 == 0:
                self.c.commit()
                print(f"Images {index}/{len(rows)}", flush=True)
        self.c.execute("""UPDATE evidence SET identity_status=CASE WHEN EXISTS
          (SELECT 1 FROM images i WHERE i.source_id=evidence.source_id AND i.sha256=evidence.source_image_sha256)
          THEN 'image_hash_matched' WHEN EXISTS
          (SELECT 1 FROM images i WHERE i.source_id=evidence.source_id AND i.status='available')
          THEN 'image_hash_mismatch' ELSE 'image_unavailable' END
          WHERE identity_status='image_hash_pending'""")
        self.c.commit()

    def coverage(self):
        # Presence of candidate evidence never establishes visual absence or conversion completion.
        for index, (sid, source) in enumerate(self.sources.items()):
            rows = self.c.execute("SELECT claim_kind,origin,identity_status,summary_json FROM evidence WHERE source_id=?", (sid,)).fetchall()
            counts, eligible = Counter(), Counter()
            nonempty = source["nonempty"]
            for claim, origin, status, summary in rows:
                counts[claim] += 1
                if status in {"canonical_generation_bound", "image_hash_matched"}:
                    eligible[claim] += 1
                if claim == "text" and status in {"canonical_generation_bound", "image_hash_matched"}:
                    nonempty = nonempty or json.loads(summary).get("text_nonempty", False)
            coverage = {"candidate_counts": dict(counts), "identity_bound_counts": dict(eligible),
                        "text_candidate_nonempty": bool(nonempty), "visual_absence": "unknown",
                        "conversion_complete": False, "redaction_check_required": True,
                        "layout": "candidate" if eligible["layout"] else "unknown",
                        "table_cells": "candidate" if eligible["table_cells"] else "unknown",
                        "chart_datapoints": "candidate" if eligible["chart_datapoints"] else "unknown",
                        "diagram_edges": "candidate" if eligible["diagram_edges"] else "unknown"}
            self.c.execute("UPDATE sources SET coverage_json=? WHERE source_id=?", (encoded(coverage).decode(), sid))
            if index % 1024 == 0:
                self.guard()
                self.c.commit()
        self.c.commit()

    def finish(self, started, previous):
        self.guard()
        if sorted(str(p) for p in (self.corpus / "pdfs").glob("*.pdf")) != self.pdf_listing:
            raise SourceDrift("PDF population changed during census")
        for path, stat in self.c.execute("SELECT path,stat_json FROM files"):
            if not Path(path).is_file() or stat_identity(Path(path)) != json.loads(stat):
                raise SourceDrift(f"source file changed across scan: {path}")
        if database_identity(self.database) != self.source:
            raise SourceDrift("source database schema/generation changed")
        for key, sql in {
            "sources_with_image": "SELECT count(DISTINCT source_id) FROM images WHERE status='available'",
            "sources_without_image": "SELECT count(*) FROM sources s WHERE NOT EXISTS (SELECT 1 FROM images i WHERE i.source_id=s.source_id AND i.status='available')",
            "image_files_missing": "SELECT count(*) FROM images WHERE status='missing'",
            "available_image_locators": "SELECT count(*) FROM images WHERE status='available'",
            "unique_image_bytes": "SELECT coalesce(sum(json_extract(stat_json,'$.size')),0) FROM files WHERE role='image'",
            "sources_unknown_pdf_count": "SELECT count(*) FROM records WHERE json_extract(pdf_json,'$.page_count') IS NULL",
            "unjoined_evidence": "SELECT count(*) FROM evidence WHERE source_id IS NULL AND claim_kind NOT IN ('model_run','prompt_version')",
            "canonical_tables_without_cells": "SELECT count(*) FROM evidence e WHERE origin='foipop_table_artifacts' AND NOT EXISTS (SELECT 1 FROM evidence c WHERE c.source_id=e.source_id AND c.claim_kind='table_cells' AND json_extract(c.summary_json,'$.table_artifact_id')=json_extract(e.summary_json,'$.table_artifact_id'))",
            "canonical_charts_without_datapoints": "SELECT count(*) FROM evidence e WHERE origin='foipop_chart_artifacts' AND NOT EXISTS (SELECT 1 FROM evidence c WHERE c.source_id=e.source_id AND c.claim_kind='chart_datapoints' AND json_extract(c.summary_json,'$.chart_artifact_id')=json_extract(e.summary_json,'$.chart_artifact_id'))",
        }.items():
            self.counts[key] = self.c.execute(sql).fetchone()[0]
        statuses = dict(self.c.execute("SELECT identity_status,count(*) FROM evidence GROUP BY identity_status"))
        record_digest = digest(encoded([tuple(r) for r in self.c.execute("SELECT record_id,pdf_json FROM records ORDER BY record_id")]))
        # Only record metadata is exported twice; no per-page mega-JSON/manifest pair.
        with (self.output / "records.jsonl").open("wb") as f:
            for row in self.c.execute("SELECT * FROM records ORDER BY record_id"):
                f.write(encoded(dict(row)) + b"\n")
        self.c.commit()
        self.c.close()
        self.c = None
        outputs = {p.name: {"sha256": file_digest(p), "bytes": p.stat().st_size}
                   for p in (self.output / "census.sqlite", self.output / "records.jsonl")}
        self.guard()
        manifest = {"schema": SCHEMA, "status": "sealed", "started_at": started[0], "sealed_at": now(),
                    "duration_seconds": round(time.monotonic() - started[1], 3), "source_database": self.source,
                    "record_pdf_identity_sha256": record_digest, "counts": dict(self.counts),
                    "evidence_identity_statuses": statuses, "missing_inputs": self.missing, "outputs": outputs,
                    "previous_generations": previous, "free_bytes_at_seal": shutil.disk_usage(self.output).free,
                    "free_floor_bytes": self.free_floor, "backup_reserve_bytes": 40 * 1024**3,
                    "limitations": ["Candidate inventory, not accepted content completion or visual absence.",
                        "Canonical-only alternative refs require unchanged source generation; selected payloads are frozen.",
                        "Image hash binds retained evidence bytes, not independently verified PDF render equivalence.",
                        "No remote archive hydration; missing named files remain explicit.",
                        "Every selected/alternate text still requires source redaction checks before publication."],
                    "builder_sha256": file_digest(Path(__file__).absolute()),
                    "reader_sha256": file_digest(Path(__file__).with_name("foipop_conversion_census.py").absolute()),
                    "pdfinfo_version": subprocess.run(["pdfinfo", "-v"], capture_output=True, text=True, check=True).stderr.splitlines()[0]}
        (self.output / "manifest.json").write_bytes(encoded(manifest) + b"\n")
        sha = file_digest(self.output / "manifest.json")
        (self.output / "manifest.sha256").write_text(sha + "  manifest.json\n")
        print(json.dumps({"output": str(self.output), "manifest_sha256": sha, "counts": dict(self.counts),
                          "duration_seconds": manifest["duration_seconds"], "bytes": sum(x["bytes"] for x in outputs.values())}), flush=True)
        return manifest

    def run(self):
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.guard()
        previous = [{"path": str(p), "sha256": file_digest(p)} for p in sorted(self.output.parent.glob("*/manifest.json"))]
        self.output.mkdir()  # Never overwrite even failed generations.
        started = (now(), time.monotonic())
        try:
            self.c = sqlite3.connect(self.output / "census.sqlite")
            self.c.row_factory = sqlite3.Row
            self.c.executescript(DDL)
            self.build_records()
            self.build_sources()
            self.canonical_evidence()
            self.external_evidence()
            self.verify_images()
            self.coverage()
            return self.finish(started, previous)
        except BaseException as exc:
            if self.c is not None:
                self.c.rollback()
                self.c.close()
                self.c = None
            (self.output / "failure.json").write_bytes(encoded({"schema": SCHEMA, "status": "unsealed",
                "error": str(exc), "source_database": self.source, "at": now(), "counts": dict(self.counts),
                "previous_generations": previous}) + b"\n")
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--corpus-root", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True, help="new immutable generation directory")
    parser.add_argument("--external-inputs", type=Path, help="JSON list of explicit path/kind/optional sha256 inputs")
    args = parser.parse_args()
    external = json.loads(args.external_inputs.read_text()) if args.external_inputs else None
    args.database = args.database or runtime_paths.canonical_database()
    args.corpus_root = args.corpus_root or runtime_paths.corpus_root()
    Builder(args.database, args.corpus_root, args.output_dir, external=external).run()


if __name__ == "__main__":
    main()
