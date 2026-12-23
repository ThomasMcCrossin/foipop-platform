#!/usr/bin/env python3
"""Independent, deterministic frozen-census selector and PRIVATE seal issuer.

No inference, canonical queries, private-redaction store, or candidate-authored
visibility authority. Only frozen payloads are read. A candidate must equal the
selection re-derived here before it can receive a context. See record-producer.md.

WP4 table datasets (``DatasetAdmitter``): admitted only when an independent re-run
of the WP3 selector reproduces the producer's receipt byte for byte; official links
come from the pinned census record, or, without a census, from one read-only
(``mode=ro``, ``query_only``) canonical ``foipop_packages`` row. See
docs/82_RECORD_PRODUCER.md.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import re
from pathlib import Path
from urllib.parse import quote

import foipop_record_artifact as artifact
import foipop_runtime_paths as runtime_paths
from foipop_conversion_census import Census, SourceDrift, encoded, file_digest, stat_identity
from foipop_public_notices import NOTICE_PATH, typed_warning_codes, warning_codes

VERSION = "foipop-census-selector/v2"
UNAVAILABLE = "Source content is unavailable pending visibility verification."
SCREENING = "redaction_screening_limited"
SHELL = "reader_text_unavailable"
APPROVAL_SCHEMA = "foipop.seal-approvals/v1"
METADATA_FIELDS = ("title", "request_number", "organization", "published_date")


def metadata_for(record):
    """Catalogue fields only. Never accept metadata from an enrichment candidate."""
    raw = record["metadata"]
    return dict(zip(METADATA_FIELDS, [str(raw.get(k) or "") for k in
        ("title", "request_number", "decision_maker", "publication_date")]))


def known_redacted(value):
    if isinstance(value, dict):
        return (bool(value.get("redactions")) or value.get("is_redacted") == 1 or value.get("redacted") is True
            or value.get("status") == "redacted" or value.get("value_type") == "redacted" or value.get("state") == "redacted"
            or any(known_redacted(v) for v in value.values()))
    if isinstance(value, list):
        return any(known_redacted(v) for v in value)
    return isinstance(value, str) and bool(re.search(r"\[\s*(?:redact|withheld|not responsive)|visible redactions:|\u2588", value, re.I))


def typed_redacted(value):
    """Screen the ENTIRE typed row, not just its raw_json or boolean flags.

    Decode JSON columns before screening (including escaped markers). Do not
    treat an unparseable raw structure as permission to publish its other fields.
    """
    if known_redacted(value):
        return True
    if isinstance(value, str) and re.search(r"[<(]\s*(?:redact(?:ed|ion)?|withheld|not\s+responsive)\b", value, re.I):
        return True
    if isinstance(value, dict):
        for key, child in value.items():
            if key.endswith("_json") and isinstance(child, str):
                try:
                    child = json.loads(child)
                except ValueError:
                    pass
            if typed_redacted(child):
                return True
    elif isinstance(value, list):
        return any(typed_redacted(v) for v in value)
    return False


REDACTION_UNVERIFIED = "Redaction locations need source verification."
CITED = "exemption_cited"
# A refused page whose selected text matches a NEIGHBOURING page's visible-redaction
# layer far better than its own: the census layers are offset by whole pages, so the
# text is withheld. Said once per record; other layer disagreements stay generic.
MISALIGNED = "text_layer_misaligned"
MISALIGNED_REASON = "selected_text_differs_from_redaction_layer"
# A record whose readable text covers under this share of its pages is a reader shell.
SHELL_TEXT_SHARE = .05


def placeholder_marker(text):
    """A printed redaction marker ([REDACTED], a block glyph, "not responsive").

    A statute citation such as ``s. 20(1)`` in running text is NOT one: it is
    visible source text. The visible_redactions layer turns a citation that labels
    a redaction spot into a placeholder, and that layer is screened separately.
    """
    from run_foipop_processing_bakeoff import NOT_RESPONSIVE_RE
    return known_redacted(text) or (isinstance(text, str) and bool(NOT_RESPONSIVE_RE.search(text)))


# A bare FOIPOP section label ("s.20", "S 17") as printed inside a redaction cell.
SECTION_LABEL_RE = re.compile(r"\b[sS]\.?\s?(?:1[3-9]|2[01])\b(?!\.\d)")
# A FOIPOP citation needs its context: "s. 20(1)", "(S.20(1))", "section 17(1)", "FOIPOP 20(1)".
# A bare "14(1)(d)" may be a clause of another Act, so it is not a public citation.
CITATION_RE = re.compile(
    r"(?:\b[sS]{1,2}\.?|\b[sS]ec(?:tions?|\.)?|\bFOIPOP\b[^\d\n]{0,12})\s*(?:1[3-9]|2[01])\s*\(\s*\d\s*\)")


def labels_exemption(text):
    """Text that MAY label a redaction: any exemption code 13-21 (``20(1)``, with or
    without context) or a bare section label. Used only to withhold or to ask for
    verification, never as a public claim, so it errs wide."""
    from run_foipop_processing_bakeoff import has_redaction_exemption_code
    return isinstance(text, str) and (has_redaction_exemption_code(text) or bool(SECTION_LABEL_RE.search(text)))


def cites_exemption(text):
    """Text that publicly cites a FOIPOP exemption: a code 13-21 with an s./section/FOIPOP prefix."""
    return isinstance(text, str) and bool(CITATION_RE.search(text))


def widen_redaction_doubt(blocks, assessments, sources):
    """Owner decision (b), 2026-10-14. In a record with any claimed redaction or any
    labelled page, a printed code can live only in the pixels (OCR dropped "20(1)" from a
    white box, td96-fjw9 p30). So every unclaimed page that had a sidecar detector
    candidate, even one judged ``printed``, gets the verification reason on its page
    residual: counted as "may have redactions", never claimed, no text newly hidden."""
    claimed = {b["source"]["page_number"] for b in blocks if b["kind"] == "redaction"}
    if not claimed and not any(a.get("labelled") for a in assessments):
        return
    by_id = {s["source_id"]: s for s in sources}
    pages = {a["source_id"] for a in assessments
             if a.get("sidecar_mask_kinds") and a["page_number"] not in claimed}
    for b in blocks:
        source = by_id.get(b["source"]["region_id"])
        if (b["kind"] == "unresolved" and source and source["source_id"] in pages
                and b["source"]["selector"] == "residual-" + artifact._digest([source["source_id"], "page"])[:32]):
            b["content"]["reason"] = REDACTION_UNVERIFIED


def exemption_label_boxes(receipt):
    """Word boxes (sidecar raster pixels) of exemption labels from the page's PDF text geometry."""
    geometry = receipt.get("geometry") or {}
    return [w["bbox"] for line in geometry.get("lines") or [] for w in line.get("words") or []
            if labels_exemption(w.get("text"))]


def mask_evidence(image, m, *, label_boxes=()):
    """Classify one pixel-detector candidate on the page raster (BGR or gray array).

    ``opaque``: holds a redaction-like box: after a morphological opening of the
    ``<200`` pixels with a k x k kernel a near-rectangular core of at least 2k x k
    remains (glyph strokes do not survive), and that core is neutral grey or black
    (a coloured table band is not), flat (no gradient or photo) and empty (no
    printed text on a shaded header). A box may carry its printed label (a grey
    cell reading "s.20"): when one of ``label_boxes`` (exemption-label word boxes from
    the PDF text geometry) is centred on the core, flat and empty are relaxed.
    Only this pixel evidence may be published as a redaction.
    ``printed``: visible print on a light background, ink spread across the whole
    region and no box outline (a dense text column that the blurred-fill
    detector merges into one blob). Not a mask.
    ``possible``: anything else (an outlined or blank box, a light or coloured
    fill, mixed content). It stays a selection mask and is never claimed either way.
    """
    import numpy as np
    import cv2
    colour = image if image.ndim == 3 else None
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if colour is not None else image
    height, width = gray.shape
    x0, y0 = max(0, int(m["x"])), max(0, int(m["y"]))
    x1, y1 = min(width, math.ceil(m["x"] + m["w"])), min(height, math.ceil(m["y"] + m["h"]))
    roi = gray[y0:y1, x0:x1]
    h, w = roi.shape
    if not h or not w:
        return "possible"
    k = max(12, round(0.005 * max(height, width)))  # ~16 px at the sidecar's 3300 px
    if h >= k and w >= 2 * k:
        opened = cv2.morphologyEx((roi < 200).astype(np.uint8), cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
        n, labels, stats, _ = cv2.connectedComponentsWithStats(opened, connectivity=8)
        for i in range(1, n):
            cx, cy, cw, ch, area = (int(v) for v in stats[i])
            if cw < 2 * k or ch < k or area < .85 * cw * ch:
                continue
            core = roi[cy:cy + ch, cx:cx + cw].astype(int)
            fill = labels[cy:cy + ch, cx:cx + cw] == i
            median = float(np.median(core[fill]))
            chroma = 0.0
            if colour is not None:
                c = colour[y0 + cy:y0 + cy + ch, x0 + cx:x0 + cx + cw].astype(int)
                chroma = float(np.median((c.max(2) - c.min(2))[fill]))
            gx0, gy0, gx1, gy1 = x0 + cx - k, y0 + cy - k, x0 + cx + cw + k, y0 + cy + ch + k
            labelled = any(gx0 <= b["x"] + b["w"] / 2 <= gx1 and gy0 <= b["y"] + b["h"] / 2 <= gy1 for b in label_boxes)
            flat, empty = (.6, .3) if labelled else (.85, .05)
            if (chroma <= 10 and float(np.mean(np.abs(core[fill] - median) <= 12)) >= flat
                    and float(np.mean(np.abs(core - median) > 40)) <= empty):
                return "opaque"
    ring = np.ones(roi.shape, bool)
    if h > 12 and w > 12:
        ring[6:h - 6, 6:w - 6] = False
    if float(np.mean(roi[ring] < 180)) >= .45:
        return "possible"  # outlined box: a white-box redaction looks like this
    inner = roi[4:max(5, h - 4), 4:max(5, w - 4)] < 160
    rows = [inner[i:i + 32].any() for i in range(0, inner.shape[0], 32)]
    cols = [inner[:, j:j + 32].any() for j in range(0, inner.shape[1], 32)]
    if float(np.mean(roi > 200)) >= .5 and sum(rows) >= .6 * len(rows) and sum(cols) >= .6 * len(cols):
        return "printed"
    return "possible"


def quality_for(source):
    raw = source["quality"]
    warnings = warning_codes(raw.get("public_warning") or "unknown")
    return dict(status="candidate", public_warning=warnings,
        ocr_quality=raw.get("ocr_quality") or "unknown", confidence_bucket=raw.get("confidence_bucket") or "unknown")


def approval_for(root, metadata, provenance, context):
    """Transport binding, NOT issuance. Caller must already hold selection authority."""
    return dict(record_id=root["record_id"], root_sha256=artifact._digest(root),
        metadata_sha256=artifact._digest(metadata), provenance_sha256=artifact._digest(provenance),
        context_sha256=artifact._digest(context))


def load_approvals(path, expected_sha256, batch):
    if path is None or expected_sha256 is None:
        raise ValueError("compact publication requires an independently pinned seal approval registry")
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError("seal approval registry hash drift")
    registry = json.loads(data)
    if (set(registry) != {"schema", "input_generation_sha256", "records"}
        or registry["schema"] != APPROVAL_SCHEMA
        or registry["input_generation_sha256"] != batch["input_generation_sha256"]):
        raise ValueError("seal approval registry generation mismatch")
    records = registry["records"]
    if len(records) != len(batch["expected_record_ids"]) or {r["record_id"] for r in records} != set(batch["expected_record_ids"]):
        raise ValueError("seal approval registry population mismatch")
    return {r["record_id"]: r for r in records}


def check_approval(approved, root, metadata, provenance, context):
    if approved != approval_for(root, metadata, provenance, context):
        raise ValueError("publication is not bound to the independent seal approval")
    if context and context.get("schema") == "foipop.seal-context/v2":
        if context["publication_metadata"] != metadata:
            raise ValueError("publication metadata differs from census selection")


# Selection code identity. Reuse (``SealIssuer.carried``) is memoisation keyed on build
# inputs, so the key must cover every repo module selection can execute, not a hand list.
# The closure is static (AST imports, including function-local ones) from these roots, so
# producer and issuer processes derive the same set whatever else they imported.
CODE_ROOTS = ("foipop_seal_issuer", "foipop_record_producer", "foipop_page_render_sidecar",
              "foipop_span_selector", "foipop_record_artifact")
# The compact exporter is imported only to verify a sealed prior projection for issuer
# reuse; it never contributes to a selection, and keying roots on it would make every
# export fix rewrite every member's D1 rows.
CODE_EXCLUDE = frozenset({"foipop_compact_projection"})
RENDERER_PACKAGE = Path(__file__).resolve().parents[1] / "record-artifacts"


def _read_code(path):
    return Path(path).read_bytes()


def selection_code_files(roots=CODE_ROOTS):
    """Repo scripts reachable by import from ``roots``, plus the renderer package's data
    files and built dist that the Python side reads (schemas, notices, CLI)."""
    import ast
    scripts = Path(__file__).resolve().parent
    seen, todo = {}, list(roots)
    while todo:
        name = todo.pop()
        path = scripts / f"{name}.py"
        if name in seen or name in CODE_EXCLUDE or not path.is_file():
            continue
        seen[name] = path
        for node in ast.walk(ast.parse(_read_code(path))):
            if isinstance(node, ast.Import):
                todo += [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                todo.append(node.module.split(".")[0])
    files = sorted(seen.values())
    files += sorted(RENDERER_PACKAGE.glob("*.json"))
    dist = RENDERER_PACKAGE / "dist"
    files += sorted(p for p in dist.rglob("*.js") if p.is_file()) if dist.is_dir() else []
    return files


def selection_code_sha256(files=None):
    base = RENDERER_PACKAGE.parent
    files = selection_code_files() if files is None else files
    return artifact._digest({str(Path(f).resolve().relative_to(base)): hashlib.sha256(_read_code(f)).hexdigest()
                             for f in files})


# Rejection reasons that describe the environment at selection time, not the evidence:
# a root degraded by one of these is never carried forward; it is re-selected.
ENVIRONMENT_REASONS = frozenset({"page_cache_budget_exceeded", "page_render_free_disk_floor", "page_tool_failed",
    "page_tool_unavailable", "source_pdf_unavailable_or_changed", "page_redaction_recheck_unavailable",
    "page_render_destination_exists", "TimeoutExpired", "OSError", "FileNotFoundError", "PermissionError"})


def transient_reasons(*selections):
    """Environment-dependent reasons found in selection records (assessments/rejections)."""
    found = set()
    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in ("reason", "error_type") and isinstance(child, str):
                    if (child in ENVIRONMENT_REASONS or child.startswith("[Errno") or "timed out" in child
                            or "drift" in child or "changed" in child):
                        found.add(child)
                else:
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    for selection in selections:
        visit(selection)
    return sorted(found)


class SealIssuer:
    def __init__(self, census: Census, *, census_sha256: str, page_sidecar=None, page_sidecar_sha256=None):
        if census.manifest["outputs"]["census.sqlite"]["sha256"] != census_sha256:
            raise SourceDrift("unexpected census generation")
        self.census, self.census_sha256 = census, census_sha256
        self._census_stat = stat_identity(census.path)
        self._files = {}
        self._plans = {}
        self.build_inputs = dict(selector=VERSION, census_sha256=census_sha256,
            selector_sha256=file_digest(Path(__file__)), notices_sha256=file_digest(NOTICE_PATH),
            selection_code_sha256=selection_code_sha256())
        self.page_sidecar = None
        if page_sidecar is not None or page_sidecar_sha256 is not None:
            if not page_sidecar or not page_sidecar_sha256:
                raise ValueError("page sidecar requires a separate trusted hash pin")
            from foipop_page_render_sidecar import PageSidecar
            import foipop_span_selector
            self.page_sidecar = PageSidecar(page_sidecar, page_sidecar_sha256, census_sha256)
            self.build_inputs.update(page_sidecar_sha256=page_sidecar_sha256,
                span_selector_sha256=file_digest(Path(foipop_span_selector.__file__)),
                page_selector_sha256=file_digest(Path(__file__).with_name("foipop_page_render_sidecar.py")))

    def record_build_inputs(self, record_id, sources):
        """Per-record artifact identity: bind only this record's own sidecar receipts.

        The whole-manifest pin still gates the run (and the input generation), but an
        unchanged record keeps its artifact version when a successor sidecar extends
        the frame, so a later release does not rewrite every member's rows.
        """
        if self.page_sidecar is None:
            return self.build_inputs
        inputs = {k: v for k, v in self.build_inputs.items() if k != "page_sidecar_sha256"}
        inputs["page_sidecar_record_sha256"] = self.page_sidecar.record_binding(sources)
        return inputs

    def carried(self, root, metadata):
        """May a prior sealed root for this record be reused without re-selection?

        Only when it was assembled from exactly the current per-record inputs (census,
        selector/notice/span/sidecar code, this record's own sidecar receipts and the
        renderer pins) and the owned PDF and census-bound page images are unchanged.
        Selection is deterministic in those inputs, so this is memoisation, never a
        candidate's authority: any mismatch or drift returns False and the caller
        re-selects in full.
        """
        try:
            record = self.record(root["record_id"])
            sources = list(self.census.iter_sources(root["record_id"]))
            expected = {**self.record_build_inputs(root["record_id"], sources), **artifact.renderer_build_inputs()}
            if root.get("build_inputs") != expected or metadata != metadata_for(record):
                return False
            if record["pdf"]["status"] == "pdf_verified":
                self.verify_file(record["pdf"]["path"], record["pdf"]["sha256"])
            for source in sources:
                for image in source["images"]:
                    if image["status"] == "available" and image["sha256"]:
                        self.verify_file(image["path"], image["sha256"])
        except (ValueError, KeyError, TypeError, OSError, SourceDrift):
            return False
        return True

    def record(self, record_id):
        row = self.census.connection.execute("SELECT * FROM records WHERE record_id=?", (record_id,)).fetchone()
        if row is None:
            raise ValueError("record is not in pinned census")
        return self.census._decoded(row)

    def frozen(self, evidence, source):
        if (not evidence["payload_sha256"] or evidence["source_id"] != source["source_id"]
            or evidence["identity_status"] not in {"canonical_generation_bound", "image_hash_matched"}):
            raise ValueError("unfrozen_or_unowned_evidence")
        row = self.census.read_evidence(evidence["evidence_id"])
        for field, expected in (("asset_id", source["record_id"]), ("page_id", source["canonical_page_id"]),
                                ("page_number", source["page_number"])):
            if field in row and row[field] != expected:
                raise ValueError("evidence_ownership_mismatch")
        return row

    def verify_file(self, path, sha256):
        path = Path(path)
        before = stat_identity(path)
        if self._files.get(str(path)) != (before, sha256):
            if file_digest(path) != sha256:
                raise SourceDrift("owned source bytes changed")
            self._files[str(path)] = (before, sha256)

    def image(self, source):
        images = [i for i in source["images"] if i["status"] == "available" and i["sha256"]]
        standard = [i for i in images if i["origin"] == "standard_page_path"]
        images = standard or images
        if not images or len({i["sha256"] for i in images}) != 1:
            raise ValueError("source_image_missing_or_ambiguous")
        image = images[0]
        self.verify_file(image["path"], image["sha256"])
        return image

    def plan(self, record_id, *, shell=False):
        """Return a copy, not authority the caller can mutate before issuance."""
        if stat_identity(self.census.path) != self._census_stat:
            raise SourceDrift("census changed during selection")
        key = (record_id, shell)
        if key not in self._plans:
            self._plans[key] = self._select(record_id, shell=shell)
        if stat_identity(self.census.path) != self._census_stat:
            raise SourceDrift("census changed during selection")
        return copy.deepcopy(self._plans[key])

    def _select(self, record_id, *, shell):
        record = self.record(record_id)
        metadata = metadata_for(record)
        blocks, evidence, residuals, assessments, rejected = [], [], [], [], []
        sources = list(self.census.iter_sources(record_id))
        # Inventory identity failures cannot select content. The inventory shell
        # still exists, even with missing PDF/images or synthetic source pages.
        pdf_ok = record["pdf"]["status"] == "pdf_verified"
        if not shell and pdf_ok:
            try:
                self.verify_file(record["pdf"]["path"], record["pdf"]["sha256"])
            except (OSError, SourceDrift):
                pdf_ok = False
        warnings = {SCREENING}
        differs = []
        for source in sources:
            warnings.update(quality_for(source)["public_warning"])
        if shell:
            warnings.add(SHELL)
        owned = {}
        for source in sources:
            q = quality_for(source)
            sid = source["source_id"]
            rows = list(self.census.iter_evidence(sid))
            by_id = {e["evidence_id"]: e for e in rows}
            masks = [e for e in rows if e["claim_kind"] == "region" and e["summary"].get("region_type") == "redaction"]
            assessed = dict(source_id=sid, page_number=source["page_number"], mask_evidence_ids=[e["evidence_id"] for e in masks],
                selected_text_ref=source["selected_text_ref"], redaction_text_ref=source["redaction_text_ref"], disposition="residual")
            assessments.append(assessed)
            # Even metadata shells retain inventory-grounded redaction presence.
            image_sha = None
            identity_ok = (record["pdf"]["status"] == "pdf_verified" and source["source_status"] == "pdf_verified"
                and source["pdf_sha256"] == record["pdf"]["sha256"]
                and 1 <= source["page_number"] <= (record["pdf"]["page_count"] or 0))
            try:
                if not identity_ok:
                    raise ValueError("source_identity_unavailable")
                owner_key = (record_id, source["pdf_sha256"], source["page_number"])
                owned[owner_key] = dict(asset_id=record_id,
                    pdf_sha256=source["pdf_sha256"], page_number=source["page_number"], source_image_sha256=None)
                frozen_masks = [self.frozen(e, source) for e in masks]
                if self.page_sidecar and self.page_sidecar.has(source):
                    # Optional page-text-only successor. It cannot authorize any
                    # typed object, note, warning prose or source raster export.
                    self.sidecar_page(record, source, rows, by_id, masks, frozen_masks, q,
                        assessed, owned[owner_key], blocks, evidence, warnings, shell=shell, pdf_ok=pdf_ok)
                    continue
                if masks:
                    warnings.add("redaction_present")
                    for item, mask in zip(masks, frozen_masks):
                        b, ev = self.marker(source, item, q, image_sha, "redaction", {"state": "redacted"})
                        blocks.append(b); evidence.append(ev)
                    raise ValueError("redaction_page_requires_span_selection")
                # Typed masks are independent positive evidence even if the
                # page-level detector missed them. Do this before selecting text.
                typed_masks = []
                for item in rows:
                    if item["claim_kind"].startswith(("table", "chart", "diagram")):
                        typed = self.frozen(item, source)
                        if typed_redacted(typed):
                            typed_masks.append(item)
                if typed_masks:
                    warnings.add("redaction_present")
                    b, ev = self.marker(source, typed_masks[0], q, image_sha, "redaction", {"state": "redacted"})
                    blocks.append(b); evidence.append(ev)
                    raise ValueError("typed_redaction_requires_span_selection")
                # A missing raster must not erase a positive placeholder fact.
                layer_item = by_id.get(source["redaction_text_ref"])
                if layer_item and known_redacted(self.frozen(layer_item, source).get("text")):
                    warnings.add("redaction_present")
                    b, ev = self.marker(source, layer_item, q, None, "redaction", {"state": "redacted"})
                    blocks.append(b); evidence.append(ev)
                    raise ValueError("redaction_marker_requires_span_selection")
                if shell:
                    continue
                if not pdf_ok:
                    raise ValueError("source_pdf_unavailable_or_changed")
                image_sha = self.image(source)["sha256"]
                owned[owner_key]["source_image_sha256"] = image_sha
                selected_item = by_id[source["selected_text_ref"]]
                if selected_item["source_image_sha256"] not in (None, image_sha):
                    raise ValueError("text_source_image_mismatch")
                selected = self.frozen(selected_item, source)
                redaction_layer = self.frozen(by_id[source["redaction_text_ref"]], source)
                if (redaction_layer.get("text_source") != "visible_redactions_public_text"
                    or redaction_layer.get("engine") != "visible_redactions"):
                    raise ValueError("redaction_layer_unavailable")
                text = selected.get("text")
                if cites_exemption(text):
                    warnings.add(CITED)
                if not isinstance(text, str) or text != redaction_layer.get("text"):
                    raise ValueError("selected_text_differs_from_redaction_layer")
                # Placeholderization can leave original text beside a suffix;
                # do NOT treat the public layer's name as visibility permission.
                if known_redacted(text):
                    warnings.add("redaction_present")
                    b, ev = self.marker(source, by_id[source["redaction_text_ref"]], q, image_sha, "redaction", {"state": "redacted"})
                    blocks.append(b); evidence.append(ev)
                    raise ValueError("redaction_marker_requires_span_selection")
                assessed["visibility"] = "no_known_masks_and_exact_redaction_layer_agreement"
                if text.strip():
                    b, ev = self.marker(source, by_id[source["selected_text_ref"]], q, image_sha, "paragraph",
                        dict(text=text, basis="transcription"), visibility="visible")
                    blocks.append(b); evidence.append(ev)
                for item in rows:
                    if item["claim_kind"] not in {"table", "chart", "diagram"}:
                        continue
                    try:
                        for b, ev in self.structure(source, item, rows, q, image_sha):
                            blocks.append(b); evidence.append(ev)
                        rejected.append(dict(source_id=sid, evidence_id=item["evidence_id"],
                            reason="typed_structure_requires_localized_selection"))
                    except (ValueError, KeyError, TypeError) as exc:
                        rejected.append(dict(source_id=sid, evidence_id=item["evidence_id"], reason=str(exc)))
                        b, ev = self.residual(source, q, image_sha, item["evidence_id"])
                        blocks.append(b); evidence.append(ev)
                assessed["disposition"] = "selected_with_residuals"
                if labels_exemption(text):
                    assessed["labelled"] = True
                    b, ev = self.residual(source, q, image_sha, reason=REDACTION_UNVERIFIED)
                    blocks.append(b); evidence.append(ev)
                elif not text.strip():
                    b, ev = self.residual(source, q, image_sha)
                    blocks.append(b); evidence.append(ev)
            except (ValueError, KeyError, TypeError, OSError, SourceDrift) as exc:
                assessed["reason"] = str(exc)
                if str(exc) == MISALIGNED_REASON and not shell:
                    differs.append(source)
                if not shell:
                    rejected.append(dict(source_id=sid, reason=str(exc)))
                    if identity_ok:
                        b, ev = self.residual(source, q, image_sha, reason=assessed.get("residual_reason", UNAVAILABLE))
                        blocks.append(b); evidence.append(ev)
                    else:
                        residuals.append(dict(block_id=None, reason=UNAVAILABLE, evidence_refs=[]))
        if not shell:
            widen_redaction_doubt(blocks, assessments, sources)
        if differs and self.layers_offset(differs, sources):
            warnings.add(MISALIGNED)
        # Preserve visual/layout debt even where text selection succeeds. A
        # classifier or a text row cannot certify visual absence/completion.
        if sources and not shell:
            warnings.add("visual_layout_incomplete")
            residuals.append(dict(block_id=None, reason="A source-bound image crop is pending.", evidence_refs=[]))
        text_pages = {b["source"]["page_number"] for b in blocks if b["kind"] not in {"redaction", "unresolved"}}
        if not sources or len(text_pages) < SHELL_TEXT_SHARE * len(sources):
            warnings.add(SHELL)
        for b in blocks:
            warnings.update(b["quality"]["public_warning"])
        root = artifact.assemble_record(record_id=record_id, official_source_url=record["official_source_url"],
            official_pdf_url=record["official_pdf_url"], quality=dict(status="unresolved", public_warning=sorted(warnings),
                ocr_quality="unknown", confidence_bucket="unknown"), blocks=blocks,
            provenance_ref=f"/records/{record_id}/provenance.json", residuals=residuals,
            build_inputs=self.record_build_inputs(record_id, sources))
        provenance = dict(schema="foipop.public-provenance/v1", record_id=record_id, evidence=evidence)
        return dict(root=root, provenance=provenance, metadata=metadata, sources=list(owned.values()),
                    assessments=assessments, rejections=rejected)

    @staticmethod
    def _normalized_mask_bbox(mask_row, dimensions):
        """Normalize a frozen mask bbox_json ({x,y,w,h} pixels or [x0,y0,x1,y1] unit box) to [x0,y0,x1,y1] in [0,1]."""
        raw = mask_row.get("bbox_json") if isinstance(mask_row, dict) else None
        if not raw:
            return None
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return None
        if isinstance(parsed, list) and len(parsed) == 4 and all(isinstance(v, (int, float)) for v in parsed):
            x0, y0, x1, y1 = (float(v) for v in parsed)
            if 0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0:
                return [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]
            if dimensions and len(dimensions) == 2 and dimensions[0] > 0 and dimensions[1] > 0:
                w_px, h_px = float(dimensions[0]), float(dimensions[1])
                nx0, ny0 = max(0.0, min(1.0, x0 / w_px)), max(0.0, min(1.0, y0 / h_px))
                nx1, ny1 = max(0.0, min(1.0, x1 / w_px)), max(0.0, min(1.0, y1 / h_px))
                if nx0 < nx1 and ny0 < ny1:
                    return [round(nx0, 4), round(ny0, 4), round(nx1, 4), round(ny1, 4)]
            return None
        if isinstance(parsed, dict) and all(k in parsed for k in ("x", "y", "w", "h")):
            if not (dimensions and len(dimensions) == 2 and dimensions[0] > 0 and dimensions[1] > 0):
                return None
            try:
                x, y, w, h = float(parsed["x"]), float(parsed["y"]), float(parsed["w"]), float(parsed["h"])
            except (TypeError, ValueError):
                return None
            if w <= 0 or h <= 0:
                return None
            w_px, h_px = float(dimensions[0]), float(dimensions[1])
            nx0 = max(0.0, min(1.0, x / w_px))
            ny0 = max(0.0, min(1.0, y / h_px))
            nx1 = max(0.0, min(1.0, (x + w) / w_px))
            ny1 = max(0.0, min(1.0, (y + h) / h_px))
            if nx0 < nx1 and ny0 < ny1:
                return [round(nx0, 4), round(ny0, 4), round(nx1, 4), round(ny1, 4)]
        return None

    def sidecar_page(self, record, source, rows, by_id, masks, frozen_masks, q,
                     assessed, owned, blocks, evidence, warnings, *, shell, pdf_ok):
        """Only the page-text path consumes the separately pinned successor."""
        evidence_start = len(evidence)
        def mark(item):
            b, ev = self.marker(source, item, q, None, "redaction", {"state": "redacted"})
            blocks.append(b); evidence.append(ev)
            warnings.add("redaction_present")
            return b, ev
        mask_pairs = []
        for item, fmask in zip(masks, frozen_masks):
            mask_pairs.append((mark(item), fmask))  # Positive census facts survive even a damaged sidecar.
        marker_items = []
        layer_item = by_id.get(source["redaction_text_ref"])
        layer = self.frozen(layer_item, source) if layer_item else {}
        if layer_item and known_redacted(layer.get("text")):
            marker_items.append(layer_item)
        # Typed redactions remain a whole-page refusal; this path never grants
        # authority to structure children. Localized typed selection is separate.
        typed_masks = []
        for item in rows:
            if item["claim_kind"].startswith(("table", "chart", "diagram")):
                row = self.frozen(item, source)
                if typed_redacted(row):  # same screen as the main path
                    typed_masks.append(item)
        marker_items.extend(typed_masks)
        for item in marker_items:
            mark(item)
        receipt = self.page_sidecar.page(source)
        dims = (receipt.get("image") or {}).get("dimensions") if isinstance(receipt, dict) else None
        for (b, ev), fmask in mask_pairs:
            norm_box = self._normalized_mask_bbox(fmask, dims)
            if norm_box is not None:
                b["source"]["bbox"] = norm_box
                ev["source"]["bbox"] = norm_box
        # Detector candidates are a deliberately wide safety union. Only an opaque
        # box is published as a redaction; printed text the blurred-fill detector
        # merged into a blob is not a mask; every other candidate stays a mask and
        # its page says the redaction locations need checking (no claim either way).
        selected_item = by_id[source["selected_text_ref"]]
        selected = self.frozen(selected_item, source)
        if labels_exemption(selected.get("text")) or placeholder_marker(selected.get("text")):
            assessed["labelled"] = True
        kinds = self.mask_kinds(receipt, record, label_boxes=exemption_label_boxes(receipt))
        if kinds:
            assessed["sidecar_mask_kinds"] = {k: kinds.count(k) for k in sorted(set(kinds))}
        if "opaque" in kinds:
            mark(dict(evidence_id="sidecar-mask-" + artifact._digest(receipt), row_sha256=artifact._digest(receipt)))
        # A printed exemption code with no claimed box may sit beside a redaction the
        # detectors missed (a light-grey box, a margin code): ask for verification.
        if "possible" in kinds or (labels_exemption(selected.get("text")) and len(evidence) == evidence_start):
            assessed["residual_reason"] = REDACTION_UNVERIFIED
        if placeholder_marker(selected.get("text")):
            if selected_item not in marker_items and selected_item not in masks:
                mark(selected_item)
        if shell:
            return
        if cites_exemption(selected.get("text")):
            warnings.add(CITED)
        if typed_masks:
            raise ValueError("typed_redaction_requires_span_selection")
        if not pdf_ok:
            raise ValueError("source_pdf_unavailable_or_changed")
        if receipt["status"] != "checked":
            raise ValueError(receipt.get("reason", "page_redaction_recheck_unavailable"))
        image = self.page_sidecar.image(receipt, record)
        image_sha = image["sha256"]
        if selected_item["source_image_sha256"] not in (None, image_sha):
            raise ValueError("text_source_image_mismatch")
        if any(item["source_image_sha256"] not in (None, image_sha) for item in masks):
            raise ValueError("mask_source_image_mismatch")
        selection = self.select_page(receipt, source, selected_item, selected, layer, frozen_masks,
            [m for m, kind in zip(receipt["masks"], kinds) if kind != "printed"])
        owned["source_image_sha256"] = image_sha
        for ev in evidence[evidence_start:]:
            ev["source_image_sha256"] = image_sha
        assessed.update(visibility=selection["mode"], span_selection_sha256=selection["binding_sha256"],
                        span_binding=selection.get("binding"), disposition="selected_with_residuals")
        # One passage per run of selected lines: merge spans separated only by
        # whitespace. The block is still one exact frozen slice of the text.
        text, runs = selected["text"], []
        for span in selection["spans"]:
            if runs and not text[runs[-1][1]:span["start"]].strip():
                runs[-1][1] = span["end"]
            else:
                runs.append([span["start"], span["end"]])
        for start, end in runs:
            if not text[start:end].strip():
                continue
            item = dict(evidence_id="span-" + artifact._digest([selected_item["evidence_id"],
                selection["binding_sha256"], start, end]), row_sha256=selection["binding_sha256"])
            b, ev = self.marker(source, item, q, image_sha, "paragraph",
                dict(text=text[start:end], basis="transcription"), visibility="visible")
            blocks.append(b); evidence.append(ev)
        # Nonselected spans and all structure/layout stay explicitly unresolved.
        b, ev = self.residual(source, q, image_sha, reason=assessed.get("residual_reason", UNAVAILABLE))
        blocks.append(b); evidence.append(ev)

    def layers_offset(self, differs, sources, limit=64):
        """True when a refused page's selected text matches the redaction layer of a page
        one or two away (token Jaccard > max(.6, own + .3)). Checks at most ``limit`` pages."""
        by_page = {s["page_number"]: s for s in sources}
        cache = {}
        def texts(source):
            if source["source_id"] not in cache:
                rows = {e["evidence_id"]: e for e in self.census.iter_evidence(source["source_id"])}
                get = lambda ref: self.frozen(rows[ref], source).get("text") if ref in rows else None
                cache[source["source_id"]] = (get(source["selected_text_ref"]), get(source["redaction_text_ref"]))
            return cache[source["source_id"]]
        tokens = lambda t: set(re.findall(r"[a-z0-9]{3,}", t.lower())) if isinstance(t, str) else set()
        def jaccard(a, b):
            a, b = tokens(a), tokens(b)
            return len(a & b) / len(a | b) if a | b else 0.0
        for source in differs[:limit]:
            try:
                selected, own = texts(source)
                near = [texts(by_page[p])[1] for p in (source["page_number"] + d for d in (-2, -1, 1, 2)) if p in by_page]
            except (ValueError, KeyError, TypeError):
                continue
            if any(jaccard(selected, layer) > max(.6, jaccard(selected, own) + .3) for layer in near):
                return True
        return False

    def mask_kinds(self, receipt, record, *, label_boxes=()):
        """One kind per receipt mask: census (frozen positive geometry) or mask_evidence().

        If the raster cannot be loaded every detector candidate is ``possible``:
        kept as a mask, never claimed."""
        masks = receipt.get("masks") or []
        if not masks:
            return []
        from foipop_span_selector import box
        dims = receipt["image"]["dimensions"]
        recheck = {encoded(box(m, dims)) for m in receipt["recheck"]["masks"]}
        gray = None
        try:
            import cv2
            gray = cv2.imread(self.page_sidecar.image(receipt, record)["path"], cv2.IMREAD_COLOR)
            if gray is not None and list(gray.shape[1::-1]) != dims:
                gray = None
        except (ValueError, OSError, SourceDrift):
            gray = None
        return ["census" if encoded(m) not in recheck else "possible" if gray is None else mask_evidence(gray, m, label_boxes=label_boxes)
                for m in masks]

    def select_page(self, receipt, source, selected_item, selected, layer, mask_rows, masks):
        """``PageSidecar.select`` with two issuer rules (kept here so the sidecar
        builder, whose hash is its tool identity, is unchanged):

        * ``masks`` is the receipt union minus ``printed`` candidates;
        * only a placeholder marker, not an in-text statute citation, needs
          census-localized mask geometry, and only placeholders are dropped from spans.
        """
        from foipop_page_render_sidecar import identity
        from foipop_span_selector import digest, select_spans
        if receipt["status"] != "checked":
            raise ValueError(receipt.get("reason", "page_redaction_recheck_unavailable"))
        if receipt["frozen_masks_sha256"] != digest(mask_rows):
            raise SourceDrift("page mask revision drift")
        if receipt["mask_geometry_unresolved"]:
            raise ValueError("span_mask_geometry_unresolved")
        text = selected.get("text")
        if not isinstance(text, str):
            raise ValueError("span_text_layer_unavailable")
        if (layer.get("engine") != "visible_redactions"
            or layer.get("text_source") != "visible_redactions_public_text"):
            raise ValueError("redaction_layer_unavailable")
        # An unlocalized placeholder in any saved layer must not be treated as
        # removed merely because pixels detect no box.
        if (placeholder_marker(text) or known_redacted(layer.get("text"))) and not mask_rows:
            raise ValueError("span_marker_geometry_unresolved")
        binding = digest(dict(receipt=receipt, selection_masks=masks))
        if not masks:
            if text != layer.get("text"):
                raise ValueError("selected_text_differs_from_redaction_layer")
            return dict(mode="recovered_image_exact_layer_agreement", spans=[dict(start=0, end=len(text), text=text)],
                        binding_sha256=binding)
        if not receipt["geometry"]:
            raise ValueError(receipt.get("geometry_reason", "span_geometry_unavailable"))
        result = select_spans(text=text, identity=identity(source), text_ref=selected_item["evidence_id"],
            text_row_sha256=selected_item["row_sha256"], image_sha256=receipt["image"]["sha256"],
            dimensions=receipt["image"]["dimensions"], geometry=receipt["geometry"]["lines"],
            masks=masks, mask_revision=binding)
        # Never publish literal redaction placeholders as selected source text.
        result["spans"] = [s for s in result["spans"] if not placeholder_marker(s["text"])]
        if not result["spans"]:
            raise ValueError("span_no_safe_exact_geometry")
        return dict(mode="mask_disjoint_exact_spans", binding_sha256=digest(result), **result)

    def marker(self, source, item, quality, image_sha, kind, content, *, visibility="redaction", bbox=None):
        selector = dict(pdf_sha256=source["pdf_sha256"], page_number=source["page_number"],
            region_id=source["source_id"], selector=item["evidence_id"])
        if bbox is not None:
            selector["bbox"] = bbox
        eid = "selected-" + artifact._digest([item["evidence_id"], kind])[:32]
        b = artifact.make_block(record_id=source["record_id"], kind=kind, source=selector,
            evidence_refs=[eid], quality=quality, content=content)
        ev = dict(id=eid, asset_id=source["record_id"], source=selector, input_sha256=item["row_sha256"],
            source_image_sha256=image_sha, model_run_id=item.get("summary", {}).get("source_model_run_id"),
            prompt_version=item.get("summary", {}).get("source_prompt_version"),
            tool=dict(name="census-selector", version="v1"), quality=quality, visibility=visibility)
        return b, ev

    def residual(self, source, quality, image_sha, selector="page", *, reason=UNAVAILABLE):
        # Source-inventory citation, not an endorsement of rejected prose.
        item = dict(evidence_id="residual-" + artifact._digest([source["source_id"], selector])[:32],
                    row_sha256=artifact._digest(source))
        return self.marker(source, item, quality, image_sha, "unresolved",
                           dict(reason=reason, visible_text=""), visibility="unresolved")

    def structure(self, source, item, rows, quality, image_sha):
        """No object-wide visibility grant. Unlocalized structure stays residual.

        Existing typed rows do not carry independently selected cell/connector
        geometry. Matching page text cannot authorize topology or value claims.
        Only complete, unique note lines may be independently selected below.
        """
        if item["source_image_sha256"] not in (None, image_sha):
            raise ValueError("typed_source_image_mismatch")
        row = self.frozen(item, source)
        kind = item["claim_kind"]
        children = {}
        for suffix in {"table": ("rows", "cells", "columns"), "chart": ("axes", "series", "datapoints"), "diagram": ("nodes", "edges")}[kind]:
            selected = [e for e in rows if e["claim_kind"] == kind + "_" + suffix
                and e["summary"].get(kind + "_artifact_id") == row[kind + "_artifact_id"]]
            if any(e["source_image_sha256"] not in (None, image_sha) for e in selected):
                raise ValueError("typed_child_image_mismatch")
            children[suffix] = [self.frozen(e, source) for e in selected]
        if typed_redacted([row, children]):
            raise ValueError("typed_object_has_redactions")
        q = copy.deepcopy(quality)
        q["public_warning"] = sorted(set(q["public_warning"]) | {"typed_object_unverified"}
            | set(typed_warning_codes([row, children], kind)))
        # These candidate notes are NOT public yet. Extraction limits never
        # enter this list, even if an extractor happens to echo a source line.
        candidates = artifact.typed_note_candidates(row)
        notes = self.note_spans(source, rows, candidates, q, image_sha, item)
        if len(notes) < len(candidates):
            q["public_warning"].append("source_note_unverified")
        block, ev = self.residual(source, q, image_sha, item["evidence_id"])
        ev["input_sha256"] = artifact._digest(dict(parent=row, children=children))
        return [(block, ev), *notes]

    def note_spans(self, source, rows, candidates, quality, image_sha, parent):
        """One source-bound receipt per note leaf; never inherit parent visibility.

        Exact full-line matching prevents substring/normalization from inventing
        a printed qualifier. Ambiguous or unmatched notes stay private. This
        deliberately does not authorize any structural/value claim.
        """
        by_id = {e["evidence_id"]: e for e in rows}
        selected_item = by_id[source["selected_text_ref"]]
        selected = self.frozen(selected_item, source)
        layer = self.frozen(by_id[source["redaction_text_ref"]], source)
        text = selected.get("text")
        if (not isinstance(text, str) or text != layer.get("text") or known_redacted(text)
            or layer.get("engine") != "visible_redactions"
            or layer.get("text_source") != "visible_redactions_public_text"
            or selected_item["source_image_sha256"] not in (None, image_sha)):
            return []
        result = []
        for field, note in candidates:
            matches = list(re.finditer(r"(?m)^[ \t]*" + re.escape(note) + r"[ \t]*\r?$", text))
            if len(matches) != 1 or known_redacted(note):
                continue
            start = text.index(note, matches[0].start())
            end = start + len(note)
            binding = dict(parent=parent["row_sha256"], field=field, text_row=selected_item["row_sha256"],
                layer_row=by_id[source["redaction_text_ref"]]["row_sha256"], start=start, end=end,
                source_image_sha256=image_sha)
            span_item = dict(evidence_id="note-span-" + artifact._digest(binding)[:32],
                row_sha256=artifact._digest(binding), summary=selected_item.get("summary", {}))
            b, ev = self.marker(source, span_item, copy.deepcopy(quality), image_sha, "paragraph",
                dict(text=text[start:end], basis="transcription"), visibility="visible")
            ev["tool"] = dict(name="census-note-span-selector", version="v1")
            result.append((b, ev))
        return result

    def issue(self, root, provenance, metadata, *, shell=False):
        expected = self.plan(root["record_id"], shell=shell)
        if (root != expected["root"] or provenance != expected["provenance"] or metadata != expected["metadata"]):
            raise ValueError("candidate differs from independently resolved census selection")
        if any(b["kind"] == "image" for b in root["blocks"]):
            # v1 selects no raster assets: no compatibility boolean can mint a
            # mask receipt. A future crop selector must bind actual masked bytes.
            raise ValueError("crop selection requires an issuer-owned raster mask receipt")
        context = dict(schema="foipop.seal-context/v2", record_id=root["record_id"],
            census_sha256=self.census_sha256, publication_metadata=metadata,
            assessment_sha256=artifact._digest(expected["assessments"]), sources=expected["sources"],
            evidence=[dict(id=e["id"], sha256=artifact._digest(e)) for e in provenance["evidence"]],
            blocks=[dict(id=b["id"], sha256=artifact.selected_block_digest(b), mask_receipt=None) for b in root["blocks"]],
            record_sha256=artifact.selected_record_digest(root, publication_metadata=metadata))
        artifact.validate_public_provenance(provenance, root, seal_context=context)
        return context


def sealed_publication(projection, release_id):
    """Public bytes per record from a verified, sealed compact projection with the pinned id.

    The release id is the seal prefix over every record manifest, which binds each record's
    published root JSON, provenance and metadata; the export only sealed them after checking
    an independently pinned approval. Failed-render shells are not reusable.

    A legacy release (`foipop.compact-release/v1`) names each record manifest in its member
    row. A delta-layout release's member row names the D1 content document instead; its
    rendered record manifest is reached through the release's hash-pinned presentation index
    (`compact.record_manifest_path`), and each object on that path is content-addressed.
    """
    import foipop_compact_projection as compact
    projection = Path(projection).expanduser().resolve()
    verification = compact.verify_projection(projection, sealed_prior=True)
    if verification["release_id"] != release_id:
        raise ValueError("sealed projection is not the pinned release")
    def obj(descriptors):
        identity = [d for d in descriptors if d["content_encoding"] == "identity"][0]
        data = (projection / "r2_objects" / identity["object_key"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != identity["sha256"]:
            raise ValueError("sealed object hash drift")
        return data
    release = json.loads((projection / "release-manifest.json").read_bytes())
    layout = None if release["schema"] == compact.LEGACY_RELEASE_SCHEMA else release["layout"]
    def addressed(key):
        path = projection / "r2_objects" / key
        data = path.read_bytes()
        if not key.startswith("objects/sha256/") or hashlib.sha256(data).hexdigest() != key.removeprefix("objects/sha256/"):
            raise ValueError("sealed presentation object hash drift")
        return data
    if layout is not None:
        index = layout["presentation_index"]
        if hashlib.sha256(addressed(index["object_key"])).hexdigest() != index["sha256"]:
            raise ValueError("sealed presentation index hash drift")
    published = {}
    for member in release["records"]:
        if layout is None:
            data = (projection / "r2_objects" / member["artifact_manifest_key"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != member["artifact_manifest_sha256"]:
                raise ValueError("sealed record manifest hash drift")
        else:
            path = compact.record_manifest_path(projection, member["record_id"])
            data = addressed(path.relative_to(projection / "r2_objects").as_posix())
        record = json.loads(data)
        if record.get("build_status") != "rendered" or "provenance" not in record["formats"]:
            continue
        published[member["record_id"]] = dict(root=obj(record["formats"]["json"]),
            provenance=obj(record["formats"]["provenance"]), metadata=record["metadata"])
    return published


def published_encoding(value):
    import foipop_compact_projection as compact
    return compact.encoded(value)


def issue_manifest(census_path, census_sha256, frame_path, frame_sha256, manifest_path, output,
                   *, page_sidecar=None, page_sidecar_sha256=None, reuse_contexts=None,
                   reuse_projection=None, reuse_release_id=None):
    """Separate-process issuance; ignore ALL candidate-supplied contexts/approvals.

    A rejected candidate receives no approval. The producer can subsequently ask
    for the deterministic inventory shell, which is checked by the same issuer.

    Reuse (successor batches) never trusts a candidate or a shared run directory. A record
    keeps its prior context only when ALL hold: its candidate root/provenance/metadata are
    byte-equal to what the sealed, verified ``reuse_projection`` published under the
    operator-pinned ``reuse_release_id`` (bytes the export sealed only after an independent
    approval); its inputs are unchanged (``SealIssuer.carried``, which covers the whole
    selection code closure); and ``reuse_contexts`` (this issuer's OWN prior output
    directory, never inside the candidate's directory) holds a context that validates
    against it and no environment-failure marker. Anything else is re-derived.
    """
    published, prior_dir = {}, None
    if reuse_contexts is not None or reuse_projection is not None or reuse_release_id is not None:
        if not (reuse_contexts and reuse_projection and reuse_release_id):
            raise ValueError("issuer reuse needs its own prior output, a sealed projection and its pinned release id")
        prior_dir = Path(reuse_contexts).expanduser().resolve()
        candidate_dir = Path(manifest_path).resolve().parent
        if prior_dir.is_relative_to(candidate_dir) or candidate_dir.is_relative_to(prior_dir):
            raise ValueError("issuer reuse directory must be separate from the candidate's directory")
        published = sealed_publication(reuse_projection, reuse_release_id)
    output = Path(output).expanduser().resolve()
    if any(output.is_relative_to(root) for root in runtime_paths.protected_checkouts()):
        raise ValueError("private issuer output must be outside the repository")
    frame_data = Path(frame_path).read_bytes()
    if hashlib.sha256(frame_data).hexdigest() != frame_sha256:
        raise SourceDrift("record frame hash drift")
    frame = json.loads(frame_data)
    manifest_path = Path(manifest_path).resolve()
    batch = json.loads(manifest_path.read_bytes())
    if (not isinstance(frame, list) or not frame or len(frame) != len(set(frame))
        or batch["schema"] != "foipop.compact-input/v1" or batch["expected_record_ids"] != frame
        or len(batch["records"]) != len(frame) or {e["record_id"] for e in batch["records"]} != set(frame)):
        raise ValueError("candidate population differs from pinned frame")
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    def save(name, value):
        path = output / name
        with path.open("xb") as f:
            os.chmod(path, 0o600)
            f.write(encoded(value) + b"\n")
    def read(entry, field):
        path = (manifest_path.parent / entry[field + "_path"]).resolve()
        if not path.is_relative_to(manifest_path.parent):
            raise ValueError("candidate path escapes its input directory")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry[field + "_sha256"]:
            raise ValueError("candidate file digest mismatch")
        return json.loads(data)
    with Census(census_path) as census:
        issuer = SealIssuer(census, census_sha256=census_sha256,
            page_sidecar=page_sidecar, page_sidecar_sha256=page_sidecar_sha256)
        generation = artifact._digest(dict(census_sha256=census_sha256, frame_sha256=frame_sha256,
            record_ids=frame, selector=issuer.build_inputs))
        if batch["input_generation_sha256"] != generation:
            raise ValueError("candidate selection generation mismatch")
        approved = []
        for entry in batch["records"]:
            rid = entry["record_id"]
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", rid):
                raise ValueError("invalid record ID")
            root, provenance = read(entry, "root"), read(entry, "provenance")
            if root["record_id"] != rid:
                raise ValueError("candidate record identity mismatch")
            context = None
            sealed = published.get(rid)
            if (sealed is not None and sealed["root"] == (artifact.canonical_json(root) + "\n").encode()
                    and sealed["provenance"] == published_encoding(provenance) and sealed["metadata"] == entry["metadata"]):
                try:
                    marker = json.loads((prior_dir / (rid + ".reuse.json")).read_bytes())
                    prior_context = json.loads((prior_dir / (rid + ".context.json")).read_bytes())
                    if (marker == dict(record_id=rid, transient_reasons=[])
                        and prior_context.get("census_sha256") == census_sha256
                        and prior_context.get("record_id") == rid
                        and prior_context.get("publication_metadata") == entry["metadata"]
                        and issuer.carried(root, entry["metadata"])):
                        artifact.validate_public_provenance(provenance, root, seal_context=prior_context)
                        context = prior_context
                except (OSError, ValueError, KeyError, TypeError):
                    context = None
            if context is not None:
                save(rid + ".context.json", context)
                save(rid + ".reuse.json", dict(record_id=rid, transient_reasons=[]))
                approved.append(approval_for(root, entry["metadata"], provenance, context))
                continue
            try:
                try:
                    context = issuer.issue(root, provenance, entry["metadata"])
                except (ValueError, KeyError, TypeError):
                    context = issuer.issue(root, provenance, entry["metadata"], shell=True)
            except (ValueError, KeyError, TypeError) as exc:
                save(rid + ".rejected.json", dict(record_id=rid, candidate_sha256=artifact._digest(root), reason=str(exc)))
                raise ValueError("candidate rejected; no approval registry issued") from exc
            save(rid + ".context.json", context)
            plan = issuer.plan(rid)  # cached; its environment failures make the result non-reusable
            save(rid + ".reuse.json", dict(record_id=rid, transient_reasons=transient_reasons(
                plan["assessments"], plan["rejections"])))
            approved.append(approval_for(root, entry["metadata"], provenance, context))
        save("seal-approvals.json", dict(schema=APPROVAL_SCHEMA, input_generation_sha256=generation, records=approved))
    return file_digest(output / "seal-approvals.json")


# ---- WP4: independent admission of WP3-selected table datasets ----
# A dataset is never approved because a producer says so or because its JSON
# validates. The issuer re-runs the WP3 selector (foipop_table_selector) on the
# pinned candidate and the record-owned PDF and must reproduce the producer's
# selector receipt byte for byte; the admitted dataset is the issuer's own
# selection with the record's official links bound, and the offered dataset must
# equal it byte for byte. Legacy canonical typed rows are untouched by this path
# (``SealIssuer.structure`` keeps them residual: the W9 hold).
DATASET_SUBMISSION_SCHEMA = "foipop.dataset-submission/v1"
DATASET_ADMISSION_SCHEMA = "foipop.dataset-admission/v1"
DATASET_ADMISSIONS_SCHEMA = "foipop.dataset-admissions/v1"
DATASET_INPUT_SCHEMA = "foipop.dataset-input/v1"
DATASET_ANCHOR = re.compile(r"native-table:([1-9][0-9]{0,5}):(0|[1-9][0-9]{0,3})")
SUBMISSION_FIELDS = frozenset({"schema", "record_id", "anchor", "candidate", "receipt", "dataset"})
REISSUE = "_reissue_required"


def canonical_ro_uri():
    return f"file:{quote(str(runtime_paths.canonical_database()))}?mode=ro"


def corpus_pdfs():
    return runtime_paths.corpus_root() / "pdfs"


class DatasetRejected(ValueError):
    """A dataset submission the issuer will not admit; ``str(exc)`` is the reason code."""


def canonical_record(record_id, *, database_uri=None, pdf_dir=None):
    """Census-shaped record (official links + PDF identity) from the canonical package row.

    Read-only by construction: a ``file:`` URI with ``mode=ro`` plus ``query_only``.
    Only ``foipop_packages`` is read, the same columns the census builder freezes. The
    local corpus PDF is re-hashed; it is ``pdf_verified`` only when it equals the
    canonical ``pdf_sha256``.
    """
    import sqlite3
    database_uri = database_uri or canonical_ro_uri()
    pdf_dir = pdf_dir or corpus_pdfs()
    query = database_uri.split("?", 1)[1] if "?" in database_uri else ""
    if not database_uri.startswith("file:") or "mode=ro" not in query.split("&"):
        raise ValueError("canonical record lookup requires a read-only file: URI (mode=ro)")
    conn = sqlite3.connect(database_uri, uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        row = conn.execute("SELECT asset_id, source_url, catalog_permalink, download_url, pdf_sha256, page_count "
                           "FROM foipop_packages WHERE asset_id=?", (record_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        raise ValueError("record is not in the canonical package table")
    path = Path(pdf_dir) / f"{record_id}.pdf"
    pdf = dict(path=str(path), sha256=None, page_count=row[5], status="pdf_missing")
    if path.is_file():
        sha = file_digest(path)
        pdf.update(sha256=sha, status="pdf_verified" if sha == row[4] else "pdf_hash_mismatch")
    return dict(record_id=row[0], official_source_url=row[1] or row[2], official_pdf_url=row[3], pdf=pdf)


def bind_dataset(selected, record):
    """The publishable form of a selected dataset: official links from the record only."""
    out = {k: copy.deepcopy(v) for k, v in selected.items() if k != "revision"}
    out.update(official_source_url=record["official_source_url"], official_pdf_url=record["official_pdf_url"],
               block_id=None)
    out = artifact.seal_table_dataset(out)
    artifact.validate_table_dataset(out)
    return out


def dataset_part_shape(candidate):
    """Structural part rules WP4 enforces on its own (review-final P2-1, P2-2).

    A dataset holds at least one data cell. A header-only part (column headers, no data)
    may only lead the dataset -- the inherited header of a continuation -- and only it may
    name a later page; every other part holds data and follows the previous part on the
    same or the next page, so no data page is skipped behind a header-only part.
    Returns the first data part's page number, or raises :class:`DatasetRejected`.
    """
    roles = {}
    for cell in candidate["cells"]:
        roles.setdefault(cell["part"], set()).add(cell["role"])
    parts = candidate["parts"]
    data = [p for p in parts if "data" in roles.get(p["id"], ())]
    if not data:
        raise DatasetRejected("dataset_has_no_data_rows")
    for index, part in enumerate(parts):
        has_data = "data" in roles.get(part["id"], ())
        if index and not has_data:
            raise DatasetRejected("dataset_header_part_not_leading")
        if index == 0 and not has_data and "column_header" not in roles.get(part["id"], ()):
            raise DatasetRejected("dataset_part_without_cells")
        if index:
            previous = parts[index - 1]["page_number"]
            leading_header = index == 1 and "data" not in roles.get(parts[0]["id"], ())
            if part["page_number"] < previous or (
                    part["page_number"] > previous + 1 and not leading_header):
                raise DatasetRejected("dataset_parts_skip_pages")
    return data[0]["page_number"]


def check_inherited_header(candidate, pdf_path, cache=None):
    """Refuse a leading header part printed on an earlier page unless it is this table's.

    Independent of WP2's decision: the column extents come from the candidate's data
    cells on the first data page, the label boxes from its header cells, and everything
    else from the PDF's own words (:mod:`foipop_table_header_continuity`). WP3 only
    proves each label is printed where it says; this proves it heads these columns.
    """
    import foipop_table_header_continuity as continuity
    parts = candidate["parts"]
    roles = {}
    for cell in candidate["cells"]:
        roles.setdefault(cell["part"], set()).add(cell["role"])
    head = parts[0]
    if "data" in roles.get(head["id"], ()) or len(parts) < 2:
        return
    first = parts[1]
    if head["page_number"] == first["page_number"]:
        return
    labels = [(c["column"], c["source_bbox"]) for c in candidate["cells"]
              if c["part"] == head["id"] and c["role"] == "column_header" and c["source_bbox"]]
    extents = {}
    for c in candidate["cells"]:
        if c["part"] == first["id"] and c["role"] == "data" and c["source_bbox"]:
            lo, hi = extents.get(c["column"], (c["source_bbox"][0], c["source_bbox"][2]))
            extents[c["column"]] = (min(lo, c["source_bbox"][0]), max(hi, c["source_bbox"][2]))
    columns = [list(extents[j]) if j in extents else None for j in range(candidate["column_count"])]
    if not labels or any(c is None for c in columns):
        raise DatasetRejected("inherited_header_not_same_table")
    ok, _reason = continuity.check(pdf_path, head["page_number"], labels,
                                   first["page_number"], columns, cache)
    if not ok:
        raise DatasetRejected("inherited_header_not_same_table")


def _part_revision(facts):
    """Raster/mask revision of one selected part, read from a selector receipt."""
    page = facts.get("page") or {}
    return dict(pdf_sha256=facts.get("pdf_sha256"), page_number=page.get("page_number"),
                geometry=page.get("geometry"), sidecar_raster=page.get("sidecar_raster"),
                ocr_raster=page.get("ocr_raster"), mask_sha256=(page.get("masks") or {}).get("sha256"),
                rulings_sha256=page.get("rulings_sha256"),
                ledger_sha256=(page.get("ledger") or {}).get("extraction_sha256"))


class DatasetAdmitter:
    """Independent WP4 admission. One instance pins the selector code and tool versions.

    ``record_lookup(record_id)`` returns the census-shaped record from the issuer's own
    pinned source (census or read-only canonical), never from the submission.
    """

    def __init__(self, record_lookup, *, record_source, workdir, jobs=8):
        import foipop_table_selector as selector
        self.selector, self.lookup, self.record_source = selector, record_lookup, record_source
        self.workdir, self.jobs = Path(workdir), jobs
        self.versions = selector.tool_versions()
        self.code = selector.code_pins()
        self.settings = selector.settings()

    def _record(self, rid):
        try:
            record = self.lookup(rid)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise DatasetRejected("record_not_in_pinned_source") from exc
        if record["record_id"] != rid:
            raise DatasetRejected("record_not_in_pinned_source")
        for field in ("official_source_url", "official_pdf_url"):
            if not record.get(field):
                raise DatasetRejected("official_urls_missing")
            try:
                artifact.safe_url(record[field])
            except ValueError as exc:
                raise DatasetRejected("official_url_unsafe") from exc
        pdf = record["pdf"]
        if pdf.get("status") != "pdf_verified" or not pdf.get("sha256") or not pdf.get("path"):
            raise DatasetRejected("record_pdf_unverified")
        try:
            if file_digest(Path(pdf["path"])) != pdf["sha256"]:
                raise DatasetRejected("record_pdf_changed")
        except (OSError, SourceDrift) as exc:
            raise DatasetRejected("record_pdf_changed") from exc
        return record

    def _bound(self, rid, anchor, candidate, offered, pdf_sha):
        try:
            artifact.validate_table_dataset(candidate)
        except (ValueError, KeyError, TypeError) as exc:
            raise DatasetRejected("candidate_invalid") from exc
        if candidate["record_id"] != rid or offered.get("record_id") != rid:
            raise DatasetRejected("dataset_bound_to_another_record")
        if any(p["pdf_sha256"] != pdf_sha for p in candidate["parts"]):
            raise DatasetRejected("dataset_pdf_not_owned_by_record")
        match = DATASET_ANCHOR.fullmatch(anchor) if isinstance(anchor, str) else None
        # The anchor names the first part that holds data; a leading header-reference part
        # (a continuation's inherited header, printed on an earlier page) does not move it.
        first = dataset_part_shape(candidate)
        if (match is None or int(match.group(1)) != first
                or candidate["dataset_id"] != artifact.dataset_id(rid, pdf_sha, first, anchor)
                or offered.get("dataset_id") != candidate["dataset_id"]):
            raise DatasetRejected("dataset_anchor_mismatch")
        if (candidate["block_id"] is not None or candidate["official_source_url"] is not None
                or candidate["official_pdf_url"] is not None):
            raise DatasetRejected("candidate_claims_publication_binding")
        if any(c["verification"] == "verified" or c["witnesses"] for c in candidate["cells"]):
            raise DatasetRejected("candidate_claims_verification")

    def _pins(self, receipt, candidate):
        sel = self.selector
        if receipt.get("schema") != sel.RECEIPT_SCHEMA or not isinstance(receipt.get("receipt_sha256"), str):
            raise DatasetRejected("selector_receipt_invalid")
        if receipt["receipt_sha256"] != sel.digest({k: v for k, v in receipt.items() if k != "receipt_sha256"}):
            raise DatasetRejected("selector_receipt_digest_mismatch")
        if (receipt.get("settings") != self.settings or receipt.get("code") != self.code
                or receipt.get("tools") != self.versions):
            raise DatasetRejected("selector_version_changed" + REISSUE)
        bound = receipt.get("candidate") or {}
        parts = receipt.get("parts") or []
        if (bound.get("sha256") != sel.digest(candidate) or bound.get("dataset_id") != candidate["dataset_id"]
                or bound.get("revision") != candidate["revision"] or len(parts) != len(candidate["parts"])
                or any(f.get("id") != p["id"] or f.get("pdf_sha256") != p["pdf_sha256"]
                       for f, p in zip(parts, candidate["parts"]))):
            raise DatasetRejected("selector_receipt_not_bound_to_candidate")

    def admit(self, submission):
        """Return ``(admitted_dataset, admission)`` or raise :class:`DatasetRejected`."""
        if (not isinstance(submission, dict) or set(submission) != SUBMISSION_FIELDS
                or submission["schema"] != DATASET_SUBMISSION_SCHEMA):
            raise DatasetRejected("dataset_submission_invalid")
        rid, anchor = submission["record_id"], submission["anchor"]
        candidate, receipt, offered = submission["candidate"], submission["receipt"], submission["dataset"]
        if not isinstance(receipt, dict) or not receipt:
            raise DatasetRejected("selector_receipt_missing")
        if not isinstance(candidate, dict) or not isinstance(offered, dict) or not isinstance(rid, str):
            raise DatasetRejected("dataset_submission_invalid")
        record = self._record(rid)
        pdf = record["pdf"]
        self._bound(rid, anchor, candidate, offered, pdf["sha256"])
        self._pins(receipt, candidate)
        check_inherited_header(candidate, Path(pdf["path"]))

        def resolve(sha):
            if sha != pdf["sha256"]:
                raise ValueError("pdf_not_owned_by_record")
            return Path(pdf["path"])
        try:
            selected, rerun = self.selector.select(copy.deepcopy(candidate), resolve, self.workdir,
                                                   versions=self.versions, jobs=self.jobs)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            raise DatasetRejected("selector_rerun_failed") from exc
        if [_part_revision(f) for f in receipt["parts"]] != [_part_revision(f) for f in rerun["parts"]]:
            raise DatasetRejected("raster_mask_revision_changed" + REISSUE)
        if artifact.canonical_json(receipt).encode() != artifact.canonical_json(rerun).encode():
            raise DatasetRejected("selector_receipt_not_reproducible")
        admitted = bind_dataset(selected, record)
        if artifact.canonical_json(offered).encode() != artifact.canonical_json(admitted).encode():
            raise DatasetRejected("dataset_differs_from_independent_selection")
        # Defence in depth: no redaction placeholder text in any published string.
        published = [admitted["title"], *[n["text"] for n in admitted["notes"]],
                     *[c["raw"] for c in admitted["cells"] if c["verification"] != "residual"]]
        if any(typed_redacted(text) for text in published):
            raise DatasetRejected("dataset_carries_redaction_marker")
        admission = dict(schema=DATASET_ADMISSION_SCHEMA, record_id=rid, anchor=anchor,
            dataset_id=admitted["dataset_id"], dataset_revision=admitted["revision"],
            dataset_sha256=artifact._digest(admitted), coverage=admitted["coverage"],
            official_source_url=admitted["official_source_url"], official_pdf_url=admitted["official_pdf_url"],
            pdf_sha256=pdf["sha256"], candidate_sha256=receipt["candidate"]["sha256"],
            receipt_sha256=receipt["receipt_sha256"], record_source=self.record_source,
            selector=dict(version=self.settings["selector"], code=self.code, tools=self.versions),
            parts=[dict(id=f["id"], **_part_revision(f)) for f in rerun["parts"]])
        return admitted, admission


def dataset_generation(record_source, entries):
    """Input identity both producer and issuer derive from the submission set."""
    return artifact._digest(dict(record_source=record_source, entries=[
        [e["record_id"], e["anchor"], e["dataset_id"], e["submission_sha256"]] for e in entries]))


def dataset_registry(admitter, entries, submissions, on_result=None):
    """Admit every submission; a rejected dataset never blocks its record or siblings."""
    admissions, rejections = [], []
    for entry, submission in zip(entries, submissions):
        try:
            admitted, admission = admitter.admit(submission)
        except DatasetRejected as exc:
            rejection = dict(record_id=entry["record_id"], anchor=entry["anchor"], dataset_id=entry["dataset_id"],
                             submission_sha256=entry["submission_sha256"], reason=str(exc))
            rejections.append(rejection)
            if on_result:
                on_result(entry, None, rejection)
            continue
        admissions.append(admission)
        if on_result:
            on_result(entry, admitted, admission)
    return dict(schema=DATASET_ADMISSIONS_SCHEMA,
                input_generation_sha256=dataset_generation(admitter.record_source, entries),
                admissions=admissions, rejections=rejections)


def record_lookup_for(*, census=None, census_sha256=None, canonical_uri=None, pdf_dir=None):
    """``(lookup, record_source)`` for exactly one pinned record source."""
    if (census is None) == (canonical_uri is None):
        raise ValueError("dataset admission needs exactly one record source: census or read-only canonical")
    if census is not None:
        issuer = SealIssuer(census, census_sha256=census_sha256)
        return issuer.record, dict(kind="census", census_sha256=census_sha256)
    return (lambda rid: canonical_record(rid, database_uri=canonical_uri, pdf_dir=pdf_dir),
            dict(kind="canonical_read_only", database_uri=canonical_uri))


def issue_dataset_manifest(manifest_path, output, *, census_path=None, census_sha256=None,
                           canonical_uri=None, pdf_dir=None, jobs=8):
    """Separate-process dataset admission; ignores every producer verdict and registry."""
    output = Path(output).expanduser().resolve()
    if any(output.is_relative_to(root) for root in runtime_paths.protected_checkouts()):
        raise ValueError("private issuer output must be outside the repository")
    manifest_path = Path(manifest_path).resolve()
    batch = json.loads(manifest_path.read_bytes())
    entries = batch.get("entries")
    if (batch.get("schema") != DATASET_INPUT_SCHEMA or not isinstance(entries, list)
            or len({(e["record_id"], e["anchor"]) for e in entries}) != len(entries)
            or len({e["dataset_id"] for e in entries}) != len(entries)):
        raise ValueError("dataset input manifest invalid")
    submissions = []
    for e in entries:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", e["record_id"]):
            raise ValueError("invalid record ID")
        path = (manifest_path.parent / e["submission_path"]).resolve()
        if not path.is_relative_to(manifest_path.parent):
            raise ValueError("submission path escapes its input directory")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != e["submission_sha256"]:
            raise ValueError("dataset submission digest mismatch")
        submissions.append(json.loads(data))
    output.mkdir(parents=True, exist_ok=False, mode=0o700)

    def save(name, value):
        path = output / name
        with path.open("xb") as f:
            os.chmod(path, 0o600)
            f.write(encoded(value) + b"\n")

    def run(lookup, source):
        if batch.get("record_source") != source:
            raise ValueError("dataset input record source mismatch")
        admitter = DatasetAdmitter(lookup, record_source=source, workdir=output / "work", jobs=jobs)

        def note(entry, admitted, result):
            save(entry["dataset_id"] + (".admission.json" if admitted is not None else ".rejected.json"), result)
        registry = dataset_registry(admitter, entries, submissions, on_result=note)
        if batch.get("input_generation_sha256") != registry["input_generation_sha256"]:
            raise ValueError("dataset input generation mismatch")
        save("dataset-admissions.json", registry)
    try:
        if census_path is not None:
            with Census(census_path) as census:
                run(*record_lookup_for(census=census, census_sha256=census_sha256))
        else:
            run(*record_lookup_for(canonical_uri=canonical_uri, pdf_dir=pdf_dir))
    finally:
        work = output / "work"
        if work.exists():
            import shutil
            shutil.rmtree(work)
    return file_digest(output / "dataset-admissions.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--census", type=Path)
    parser.add_argument("--census-sha256")
    parser.add_argument("--frame", type=Path)
    parser.add_argument("--frame-sha256")
    parser.add_argument("--candidate-manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--page-sidecar", type=Path)
    parser.add_argument("--page-sidecar-sha256")
    parser.add_argument("--reuse-contexts", type=Path, help="this issuer's OWN prior output directory (successor batches)")
    parser.add_argument("--reuse-projection", type=Path, help="sealed live projection whose published bytes may be reused")
    parser.add_argument("--reuse-release-id", help="operator-pinned release id of --reuse-projection")
    parser.add_argument("--dataset-manifest", type=Path, help="foipop.dataset-input/v1 (dataset admission mode)")
    parser.add_argument("--canonical-ro", help="read-only canonical file: URI (dataset mode without a census)")
    parser.add_argument("--pdf-dir", type=Path)
    parser.add_argument("--jobs", type=int, default=8)
    args = parser.parse_args()
    if args.dataset_manifest:
        sha = issue_dataset_manifest(args.dataset_manifest, args.output, census_path=args.census,
            census_sha256=args.census_sha256, canonical_uri=args.canonical_ro, pdf_dir=args.pdf_dir, jobs=args.jobs)
        print(json.dumps(dict(dataset_admission_registry=str(args.output / "dataset-admissions.json"),
                              dataset_admission_sha256=sha)))
        return
    if not all((args.census, args.census_sha256, args.frame, args.frame_sha256, args.candidate_manifest)):
        parser.error("record issuance needs --census, --census-sha256, --frame, --frame-sha256, --candidate-manifest")
    sha = issue_manifest(args.census, args.census_sha256, args.frame, args.frame_sha256, args.candidate_manifest, args.output,
        page_sidecar=args.page_sidecar, page_sidecar_sha256=args.page_sidecar_sha256,
        reuse_contexts=args.reuse_contexts, reuse_projection=args.reuse_projection,
        reuse_release_id=args.reuse_release_id)
    print(json.dumps(dict(seal_approval_registry=str(args.output / "seal-approvals.json"), seal_approval_sha256=sha)))


if __name__ == "__main__":
    main()
