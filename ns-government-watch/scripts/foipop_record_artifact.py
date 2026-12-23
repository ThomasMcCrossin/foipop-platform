"""Source-bound public projection envelope. No database, provider or network access.

Input text must already be selected against visible source/redaction masks. This
module cannot certify pixels. See ../record-artifacts/README.md for the boundary.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import subprocess
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from jsonschema import Draft202012Validator, ValidationError
from foipop_quantity import edge_direction, parse_quantity, quantity_value, validate_quantity
from foipop_public_notices import typed_warning_codes, warning_search_text

PACKAGE = Path(__file__).resolve().parents[1] / "record-artifacts"
SCHEMA = "foipop.record-artifact/v1"
# Same public record-id shape renderRelatedReleases() accepts.
RELATED_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def _normalized(value):
    # Cross-language digest format: JSON numbers become IEEE754 big-endian bytes.
    # This avoids Python/JS exponent and integral-float spelling differences.
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or (float(value).is_integer() and abs(value) > 2**53 - 1):
            raise ValueError("non-finite or unsafe JSON number")
        return {"$number": struct.pack(">d", float(value) if value else 0.0).hex()}
    if isinstance(value, list):
        return [_normalized(v) for v in value]
    if isinstance(value, dict) and all(isinstance(k, str) for k in value):
        return {k: _normalized(v) for k, v in value.items()}
    raise ValueError("expected JSON data")


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(canonical_json(_normalized(value)).encode("utf-8")).hexdigest()


def stable_block_id(record_id, source):
    """A corrected text/kind/bbox keeps its ID; selector must be source-stable."""
    return "b-" + _digest([record_id, {k: source[k] for k in
                         ("pdf_sha256", "page_number", "region_id", "selector")}])[:32]


def safe_url(value, *, local=False):
    if not isinstance(value, str) or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        raise ValueError("unsafe URL")
    if local:
        if not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9/_.~,-]*", value) or ".." in value.split("/"):
            raise ValueError("asset URL must be a same-origin path without traversal")
    else:
        u = urlsplit(value)
        if not re.match(r"^https?://", value) or not u.hostname or u.username is not None or u.password is not None:
            raise ValueError("official URL must be HTTP(S), without credentials")
        _ = u.port  # Reject malformed ports consistently with the Node URL parser.
        if any(k.lower() in {"token", "access_token", "api_key", "signature", "authorization"} for k, _ in parse_qsl(u.query)):
            raise ValueError("credential-bearing URL")
    return value


@lru_cache(maxsize=1)
def _validator():
    schema = json.loads((PACKAGE / "record-artifact.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _unique(items, label):
    if len(items) != len(set(items)):
        raise ValueError(f"duplicate {label}")


def _box(box):
    if box[0] >= box[2] or box[1] >= box[3]:
        raise ValueError("bbox must be normalized top-left x0,y0,x1,y1 with positive area")


def _value(data):
    validate_quantity(data)
    state, basis, val = data["state"], data["basis"], data["value"]
    if state != "present":
        if val is not None or data["estimate"] is not None:
            raise ValueError("non-value state carries a value")
        if state == "redacted":
            if data["raw"] != "" or basis != "redacted":
                raise ValueError("redacted content must be empty")
        elif basis not in ("unresolved", "transcription") and not (state == "unresolved" and basis in ("printed", "source_table", "unknown")):
            raise ValueError("missing value basis")
        return
    if basis in ("unresolved", "redacted") or val is None:
        raise ValueError("present value has no source basis")
    estimate = data["estimate"]
    if basis == "estimated":
        if isinstance(val, bool) or not isinstance(val, (int, float)) or estimate is None:
            raise ValueError("estimate requires numeric bounds and calibration")
        if not estimate["lower"] <= val <= estimate["upper"]:
            raise ValueError("estimate outside bounds")
    elif estimate is not None or not data["raw"]:
        raise ValueError("source value requires raw transcription and no estimate")


def _walk_values(value):
    if isinstance(value, dict):
        if {"raw", "state", "basis", "value", "estimate", "evidence_refs"} <= value.keys():
            _value(value)
        for v in value.values():
            _walk_values(v)
    elif isinstance(value, list):
        for v in value:
            _walk_values(v)


def _validate_table(c):
    cells = c["cells"]
    _unique([v["id"] for v in cells], "cell ID")
    headers = {v["id"] for v in cells if v["role"] != "data"}
    # Bound the occupancy check before allocating. Oversized/incomplete tables
    # must be split by the producer with evidence or retained as residuals.
    if c["row_count"] * c["column_count"] > 1_000_000:
        raise ValueError("table grid exceeds validation bound")
    occupied = set()
    for cell in cells:
        if cell["row"] + cell["rowspan"] > c["row_count"] or cell["column"] + cell["colspan"] > c["column_count"]:
            raise ValueError("table span exceeds grid")
        if set(cell["headers"]) - headers or cell["id"] in cell["headers"]:
            raise ValueError("invalid table header association")
        for row in range(cell["row"], cell["row"] + cell["rowspan"]):
            for col in range(cell["column"], cell["column"] + cell["colspan"]):
                if (row, col) in occupied:
                    raise ValueError("overlapping table spans")
                occupied.add((row, col))
    if len(occupied) != c["row_count"] * c["column_count"]:
        raise ValueError("incomplete table topology: retain as unresolved, do not fill cells")


def _time(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d{3})?Z)?", value):
        raise ValueError("time values require explicit ISO date or UTC timestamp")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=timezone.utc).timestamp()


def _validate_chart(c):
    _unique([s["id"] for s in c["series"]], "series ID")
    for axis in (c["x_axis"], c["y_axis"]):
        domain = axis["domain"]
        if domain is not None and axis["scale"] in ("linear", "log"):
            if len(domain) != 2 or any(isinstance(v, bool) or not isinstance(v, (float, int)) for v in domain) or domain[0] >= domain[1]:
                raise ValueError("invalid numeric axis domain")
            if axis["scale"] == "log" and domain[0] <= 0:
                raise ValueError("log domain must be positive")
        if domain is not None and axis["scale"] == "time":
            if len(domain) != 2 or _time(domain[0]) >= _time(domain[1]):
                raise ValueError("invalid time domain")
        if domain is not None and axis["scale"] == "category":
            _unique(domain, "axis category")
    for series in c["series"]:
        _unique([p["id"] for p in series["points"]], "point ID")
        for p in series["points"]:
            for dim in ("x", "y"):
                axis, data = c[dim + "_axis"], p[dim]
                if data["state"] != "present":
                    continue
                v = data["value"]
                if axis["scale"] in ("linear", "log") and (isinstance(v, bool) or not isinstance(v, (int, float))):
                    raise ValueError("numeric axis has nonnumeric value")
                if axis["scale"] == "log" and v <= 0:
                    raise ValueError("log value must be positive")
                if axis["scale"] == "time":
                    instant = _time(v)
                    if axis["domain"] is not None and not _time(axis["domain"][0]) <= instant <= _time(axis["domain"][1]):
                        raise ValueError("point outside time domain")
                if axis["scale"] == "category":
                    if isinstance(v, bool) or not isinstance(v, (str, int, float)) or (axis["domain"] is not None and v not in axis["domain"]):
                        raise ValueError("point outside category domain")
                if axis["domain"] is not None and axis["scale"] in ("linear", "log") and not axis["domain"][0] <= v <= axis["domain"][1]:
                    raise ValueError("point outside declared axis domain")


def validate_artifact(artifact):
    """Strict shape, identity, topology, redaction and URL validation; no I/O."""
    _normalized(artifact)
    try:
        _validator().validate(artifact)
    except Exception as exc:
        raise ValueError(f"record artifact schema: {exc.message if hasattr(exc, 'message') else exc}") from exc
    for field in ("official_source_url", "official_pdf_url"):
        if artifact[field] is not None:
            safe_url(artifact[field])
    if artifact["provenance_ref"] is not None:
        safe_url(artifact["provenance_ref"], local=True)
    ids = [b["id"] for b in artifact["blocks"]]
    _unique(ids, "block ID")
    if set(artifact["aliases"]) & set(ids) or set(artifact["aliases"].values()) - set(ids):
        raise ValueError("alias must map a retired anchor directly to a current block")
    for r in artifact["residuals"]:
        if r["block_id"] is not None and r["block_id"] not in ids:
            raise ValueError("residual references unknown block")
    for block in artifact["blocks"]:
        if block["id"] != stable_block_id(artifact["record_id"], block["source"]):
            raise ValueError("block source identity mismatch")
        if "bbox" in block["source"]:
            _box(block["source"]["bbox"])
        c = block["content"]
        _walk_values(c)
        if block["kind"] == "table":
            _validate_table(c)
        elif block["kind"] == "chart":
            _validate_chart(c)
        elif block["kind"] == "diagram":
            nodes = [n["id"] for n in c["nodes"]]
            _unique(nodes, "node ID")
            _unique([e["id"] for e in c["edges"]], "edge ID")
            for edge in c["edges"]:
                if edge["source"] not in nodes or edge["target"] not in nodes:
                    raise ValueError("diagram endpoint missing")
                if edge["state"] == "verified" and not edge["evidence_refs"]:
                    raise ValueError("verified edge requires connector evidence")
        elif block["kind"] == "image":
            safe_url(c["src"], local=True)
            _box(c["bbox"])
    expected = _digest({k: v for k, v in artifact.items() if k != "artifact_version"})
    if artifact["artifact_version"] != expected:
        raise ValueError("artifact_version content/build-input digest mismatch")


# These are application notices, not source claims. All other prose needs visible
# evidence, including unresolved/raw text, chart labels and residual reasons.
SAFE_NOTICES = frozenset({
    "Chart drawing is pending. Available values are retained.",
    "Some chart values are unresolved.", "Diagram drawing or source crop is pending.",
    "Some diagram connections are unresolved.", "Some table cells are unresolved.",
    "Redaction locations need source verification.",
    "The table headers and merged cells still need source verification.",
    "The table row labels still need source verification.", "Table topology is incomplete.",
    "The chart type, scale ranges and value sources still need verification.",
    "Diagram crop is pending.", "A source-bound image crop is pending.",
    "Typed table structure needs source verification.", "Typed chart structure needs source verification.",
    "Source content is unavailable pending visibility verification.",
})
FACTUAL_FIELDS = frozenset({"text", "raw", "value", "title", "label", "description",
    "alt", "visible_text", "unit", "justification", "precision", "domain", "reason"})


def _references(value):
    refs = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("evidence_refs", "calibration_refs"):
                refs.update(child)
            refs.update(_references(child))
    elif isinstance(value, list):
        for child in value:
            refs.update(_references(child))
    return refs


def _visible_leaves(value, refs, by_id, field=None):
    if isinstance(value, dict):
        refs = value.get("evidence_refs", refs)
        for key, child in value.items():
            if key not in ("evidence_refs", "calibration_refs"):
                _visible_leaves(child, refs, by_id, key)
        if "calibration_refs" in value:
            if any(by_id[r]["visibility"] != "visible" for r in value["calibration_refs"]):
                raise ValueError("calibration is not bound to visible evidence")
    elif isinstance(value, list):
        for child in value:
            _visible_leaves(child, refs, by_id, field)
    elif field in FACTUAL_FIELDS and value is not None and value != "":
        if field == "reason" and value in SAFE_NOTICES:
            return
        if not refs or any(by_id[r]["visibility"] != "visible" for r in refs):
            raise ValueError("factual leaf is not bound to visible evidence")


def _quality_closure(output, inputs):
    """No inferred quality promotion; unknown labels are not ordered as good."""
    ranks = {"confidence_bucket": {"unknown": 0, "low": 1, "medium": 2, "high": 3},
             "ocr_quality": {"unknown": 0, "unverified": 0, "weak_ocr": 1,
                             "mixed": 2, "mixed_ocr": 2, "good_ocr": 3}}
    for source in inputs:
        if set(source["public_warning"]) - set(output["public_warning"]):
            raise ValueError("selected evidence warning omitted")
        statuses = {"unresolved": 0, "candidate": 1, "validated": 2}
        if statuses[output["status"]] > statuses[source["status"]]:
            raise ValueError("candidate evidence cannot be silently upgraded")
        for key, order in ranks.items():
            old, new = source[key], output[key]
            if old == new or new in ("unknown", "unverified"):
                continue
            if old not in order or new not in order or order[new] > order[old]:
                raise ValueError("selected evidence quality cannot be silently upgraded")


def has_redactions(value):
    """Typed redactions are facets even without an upstream warning string."""
    if isinstance(value, dict):
        return (value.get("state") == "redacted" or value.get("visibility") == "redaction"
                or any(has_redactions(v) for v in value.values()))
    return isinstance(value, list) and any(has_redactions(v) for v in value)


def selected_block_digest(block):
    """Binding computed by the trusted selector, never by a model."""
    return _digest(block)


def selected_record_digest(artifact, *, publication_metadata=None):
    """v2 binds the complete root and catalogue fields, including build identity.

    The v1 form remains for historical synthetic validator fixtures. Production
    compact export additionally requires an independently pinned approval registry.
    """
    if publication_metadata is not None:
        return _digest(dict(artifact=artifact, publication_metadata=publication_metadata))
    return _digest({k: artifact[k] for k in ("record_id", "official_source_url",
        "official_pdf_url", "quality", "residuals")})


def _validate_seal_context(context, provenance, artifact, schema, registry):
    from referencing import Resource
    if context is None:
        raise ValueError("nonempty artifact requires trusted seal context")
    _normalized(context)
    try:
        Draft202012Validator({"$ref": schema["$id"] + "#/$defs/seal_context"},
            registry=registry.with_resource(schema["$id"], Resource.from_contents(schema))).validate(context)
    except Exception as exc:
        raise ValueError("seal context schema: " + str(exc)) from exc
    if context["record_id"] != artifact["record_id"]:
        raise ValueError("seal context record mismatch")
    source_keys = [(s["asset_id"], s["pdf_sha256"], s["page_number"]) for s in context["sources"]]
    _unique(source_keys, "owned source")
    if any(s[0] != artifact["record_id"] for s in source_keys):
        raise ValueError("cross-record source ownership")
    owned = {key: s for key, s in zip(source_keys, context["sources"])}
    evidence = context["evidence"]
    _unique([e["id"] for e in evidence], "trusted evidence ID")
    selected = {e["id"]: e["sha256"] for e in evidence}
    if set(selected) != {e["id"] for e in provenance["evidence"]}:
        raise ValueError("trusted evidence membership mismatch")
    for item in provenance["evidence"]:
        s = item["source"]
        source = owned.get((item["asset_id"], s["pdf_sha256"], s["page_number"]))
        if source is None:
            raise ValueError("evidence is not an owned record source")
        if item["source_image_sha256"] != source["source_image_sha256"]:
            raise ValueError("evidence source image mismatch")
        if selected[item["id"]] != _digest(item):
            raise ValueError("trusted evidence digest mismatch")
    bindings = context["blocks"]
    _unique([b["id"] for b in bindings], "selected block ID")
    by_block = {b["id"]: b for b in bindings}
    if set(by_block) != {b["id"] for b in artifact["blocks"]}:
        raise ValueError("selected block membership mismatch")
    if context["record_sha256"] != selected_record_digest(artifact,
            publication_metadata=context.get("publication_metadata")):
        raise ValueError("selected record notices digest mismatch")
    for block in artifact["blocks"]:
        binding = by_block[block["id"]]
        if binding["sha256"] != selected_block_digest(block):
            raise ValueError("selected block content digest mismatch")
        receipt = binding["mask_receipt"]
        if block["kind"] != "image":
            if receipt is not None:
                raise ValueError("mask receipt on non-image block")
            continue
        image, s = block["content"], block["source"]
        source = owned[(artifact["record_id"], s["pdf_sha256"], s["page_number"])]
        if (receipt is None or receipt["source_image_sha256"] != source["source_image_sha256"]
            or receipt["source_image_sha256"] != image["source_image_sha256"]
            or receipt["output_sha256"] != image["sha256"] or receipt["bbox"] != image["bbox"]):
            raise ValueError("image requires a bound trusted mask receipt")


def validate_public_provenance(provenance, artifact=None, *, seal_context=None):
    """Seal selected public content against an independently supplied authority.

    The private context is produced by the trusted ownership/visibility selector,
    not assembled from model output by this validator. No pixel certification or
    model inference occurs here. Shape-only rendering is not publication sealing.
    """
    from referencing import Registry, Resource
    root_schema = _validator().schema
    schema = json.loads((PACKAGE / "public-provenance.schema.json").read_text())
    registry = Registry().with_resource(root_schema["$id"], Resource.from_contents(root_schema))
    _normalized(provenance)
    try:
        Draft202012Validator(schema, registry=registry).validate(provenance)
    except Exception as exc:
        raise ValueError("public provenance schema: " + str(exc)) from exc
    ids = [v["id"] for v in provenance["evidence"]]
    _unique(ids, "evidence ID")
    for item in provenance["evidence"]:
        if item["asset_id"] != provenance["record_id"]:
            raise ValueError("cross-record evidence ownership")
        if "bbox" in item["source"]:
            _box(item["source"]["bbox"])
    if artifact is None:
        return
    validate_artifact(artifact)
    if provenance["record_id"] != artifact["record_id"]:
        raise ValueError("provenance record mismatch")
    by_id = {v["id"]: v for v in provenance["evidence"]}

    used_refs = _references(artifact)
    if used_refs - set(ids):
        raise ValueError("unbound public evidence reference")
    for b in artifact["blocks"]:
        if not any(by_id[r]["source"] in (b["source"], _ws_base_source(b["source"]))
                   for r in b["evidence_refs"]):
            raise ValueError("block source selector missing from evidence sidecar")
        _visible_leaves(b["content"], b["evidence_refs"], by_id)
        if opaque_topology(b["kind"], b["content"]) != b["content"]:
            raise ValueError("public topology handles must be host-owned ordinals")
        _quality_closure(b["quality"], [by_id[r]["quality"] for r in _references(b)])
    for residual in artifact["residuals"]:
        _visible_leaves(residual, residual["evidence_refs"], by_id)
    _quality_closure(artifact["quality"], [b["quality"] for b in artifact["blocks"]]
        + [by_id[r]["quality"] for r in used_refs])
    if artifact["blocks"] or provenance["evidence"] or artifact["residuals"] or seal_context is not None:
        _validate_seal_context(seal_context, provenance, artifact, schema, registry)


_WS_SPLIT_SELECTOR_RE = re.compile(r":ws[1-9][0-9]*$")


def _ws_base_source(source):
    """A whitespace-table split piece (#137) binds to its parent's evidence selector."""
    selector = source.get("selector")
    if not isinstance(selector, str) or not _WS_SPLIT_SELECTOR_RE.search(selector):
        return source
    return dict(source, selector=_WS_SPLIT_SELECTOR_RE.sub("", selector))


def opaque_topology(kind, content):
    """Replace local symbols, never hash/copy them into public identifiers.

    Ordinals are application-owned within a block. Labels remain separate,
    evidence-bound values. Reject ambiguous/dangling references before rewriting.
    """
    c = json.loads(canonical_json(content))

    def rename(items, prefix):
        ids = [item["id"] for item in items]
        _unique(ids, prefix + " ID")
        mapping = {old: f"{prefix}-{i}" for i, old in enumerate(ids)}
        for item, old in zip(items, ids):
            item["id"] = mapping[old]
        return mapping

    def ref(mapping, old):
        if old not in mapping:
            raise ValueError("unknown topology reference")
        return mapping[old]

    if kind == "table":
        ids = rename(c["cells"], "cell")
        for cell in c["cells"]:
            cell["headers"] = [ref(ids, h) for h in cell["headers"]]
    elif kind == "chart":
        rename(c["series"], "series")
        for series in c["series"]:
            rename(series["points"], "point")
    elif kind == "diagram":
        ids = rename(c["nodes"], "node")
        rename(c["edges"], "edge")
        for edge in c["edges"]:
            edge["source"], edge["target"] = ref(ids, edge["source"]), ref(ids, edge["target"])
    return c


def make_block(*, record_id, kind, source, evidence_refs, quality, content):
    return json.loads(canonical_json(dict(id=stable_block_id(record_id, source), kind=kind,
        source=source, evidence_refs=evidence_refs, quality=quality, content=opaque_topology(kind, content))))


@lru_cache(maxsize=1)
def renderer_build_inputs():
    names = ["record-artifact.schema.json", "public-provenance.schema.json", "package-lock.json", "record-artifact.css"]
    names += [str(p.relative_to(PACKAGE)) for p in sorted((PACKAGE / "src").glob("*.ts"))]
    return {"renderer": "foipop-trusted-renderer/v1", "renderer_sha256":
            _digest({name: hashlib.sha256((PACKAGE / name).read_bytes()).hexdigest() for name in names}),
            "assembler_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def representation_residuals(blocks):
    """Account for known representation gaps without changing candidate quality."""
    residuals = []
    for b in blocks:
        c = b["content"]
        reasons = []
        if b["kind"] == "unresolved":
            reasons.append(c["reason"])
        elif b["kind"] == "chart":
            points = [p for s in c["series"] for p in s["points"]]
            if (c["chart_type"] not in ("line", "scatter", "bar") or c["stack"] != "none"
                or c["y_axis"]["scale"] in ("category", "time")
                or any(a["scale"] == "unknown" or a["domain"] is None for a in (c["x_axis"], c["y_axis"]))
                or (c["chart_type"] == "bar" and (c["x_axis"]["scale"] != "category" or len(c["series"]) != 1 or c["y_axis"]["scale"] == "log" or (c["y_axis"]["domain"] is not None and c["y_axis"]["domain"][0] != 0)))
                or len(points) > 10_000 or any(p[d]["basis"] == "estimated" for p in points for d in ("x", "y"))):
                reasons.append("Chart drawing is pending. Available values are retained.")
            if not points or any(p[d]["state"] in ("missing", "unreadable", "unresolved") for p in points for d in ("x", "y")):
                reasons.append("Some chart values are unresolved.")
        elif b["kind"] == "diagram":
            if c["spatial"] or not c["nodes"] or len(c["nodes"]) > 200 or len(c["edges"]) > 400:
                reasons.append("Diagram drawing or source crop is pending.")
            if any(e["state"] == "unresolved" or edge_direction(e) == "unknown" for e in c["edges"]):
                reasons.append("Some diagram connections are unresolved.")
        elif b["kind"] == "table" and any(v["data"]["state"] in ("missing", "unreadable", "unresolved") for v in c["cells"]):
            reasons.append("Some table cells are unresolved.")
        residuals += [dict(block_id=b["id"], reason=reason, evidence_refs=b["evidence_refs"]) for reason in reasons]
    return residuals


def assemble_record(*, record_id, official_source_url, official_pdf_url, quality,
                    blocks, provenance_ref, residuals=(), build_inputs=None, aliases=None):
    inputs = dict(build_inputs or {})
    # Renderer pins cannot be overridden by an input/model.
    inputs.update(renderer_build_inputs())
    record = dict(schema=SCHEMA, record_id=record_id, official_source_url=official_source_url,
        official_pdf_url=official_pdf_url, quality=quality,
        blocks=rescue_whitespace_table_blocks(record_id, list(blocks)), provenance_ref=provenance_ref, residuals=list(residuals), build_inputs=inputs, aliases=aliases or {})
    record["artifact_version"] = _digest(record)
    validate_artifact(record)
    existing = {(r["block_id"], r["reason"]) for r in record["residuals"]}
    record["residuals"] += [r for r in representation_residuals(record["blocks"]) if (r["block_id"], r["reason"]) not in existing]
    record["artifact_version"] = _digest({k: v for k, v in record.items() if k != "artifact_version"})
    return json.loads(canonical_json(record))


def value_text(data):
    validate_quantity(data)
    if data["state"] == "redacted":
        return "[Redacted]"
    if data["state"] != "present":
        note = "; not plotted" if data["state"] == "unresolved" else ""
        return data["raw"] + f" [{data['state']}{note}]"
    if data["basis"] == "estimated":
        e = data["estimate"]
        return f"{data['raw']} [Estimated: {data['value']}; range {e['lower']}–{e['upper']}; {e['precision']}]"
    val = data["value"]
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        numeric = str(int(val)) if float(val).is_integer() else str(val)
        if data["raw"] != numeric:
            return data["raw"] + f" [Normalized: {numeric}]"
    return data["raw"]


def _text(content):
    return ("[Generated description] " if content["basis"] == "inference" else "") + content["text"]


def artifact_text(artifact):
    """Complete linear searchable text, with inference/value states labelled."""
    validate_artifact(artifact)
    out = [artifact["record_id"], *warning_search_text(artifact["quality"]["public_warning"])]
    for key in ("official_source_url", "official_pdf_url"):
        if artifact[key]:
            out.append(artifact[key])
    for b in artifact["blocks"]:
        out.append(block_text(b))
    out += ["[Unresolved] " + r["reason"] for r in artifact["residuals"]]
    return "\n\n".join(out) + "\n"


def block_text(b):
    """Complete block text for record-owned search. Does not certify its source."""
    schema = _validator().schema
    Draft202012Validator({"$ref": "#/$defs/block", "$defs": schema["$defs"]}).validate(b)
    _walk_values(b["content"])
    c, k = b["content"], b["kind"]
    out = [f"[{b['id']}]", f"Quality: {b['quality']['status']}", *warning_search_text(b["quality"]["public_warning"])]
    if k in ("paragraph", "heading"):
        out.append(_text(c))
    elif k == "list":
        out += [_text(v) for v in c["items"]]
    elif k in ("email", "form"):
        out += [f"{f['label']}: {value_text(f['value'])} [{f['value']['basis']}]" for f in c["fields"]]
        out.append(_text(c["body"]))
    elif k == "table":
        out.append(c["title"])
        out += [value_text(v["data"]) + (" " + v["unit"] if v["unit"] else "") + f" [{v['data']['basis']}]"
                for v in sorted(c["cells"], key=lambda v: (v["row"], v["column"]))]
        out += [_text(v) for v in c["notes"]]
    elif k == "chart":
        out += [c["title"], c["chart_type"], "Stack: " + c["stack"]]
        for axis in (c["x_axis"], c["y_axis"]):
            out.append(f"{axis['label']} {axis['unit']} ({axis['scale']}; domain {axis['domain']}; reverse {axis['reverse']})")
        for series in c["series"]:
            out.append(series["label"])
            out += [f"{value_text(p['x'])} [{p['x']['basis']}]\t{value_text(p['y'])} [{p['y']['basis']}]" for p in series["points"]]
        out += [_text(v) for v in c["notes"]]
    elif k == "diagram":
        out.append("[Generated description] " + c["description"])
        nodes = {n["id"]: f"Node {i + 1}" for i, n in enumerate(c["nodes"])}
        out += [f"{nodes[n['id']]}: {value_text(n['label'])}" for n in c["nodes"]]
        symbols = dict(directed="→", undirected="—", bidirectional="↔", unknown="? (direction unknown)")
        out += [f"{nodes[e['source']]} {symbols[edge_direction(e)]} {nodes[e['target']]}: {e['label']} [{e['state']}]" for e in c["edges"]]
    elif k == "image":
        out += ["[Generated description] " + c["alt"], _text(c["description"]), c["justification"]]
    elif k == "redaction":
        out.append("[Redacted]")
    elif k == "unresolved":
        out += [c["visible_text"], "[Unresolved] " + c["reason"]]
    out.append(f"Source PDF p. {b['source']['page_number']}, region {b['source']['region_id']}; evidence: {', '.join(b['evidence_refs'])}")
    return "\n\n".join(out) + "\n"


def related_release_items(record_id, neighbours, published_ids, limit=6):
    """Deterministic "Related releases" input for one record.

    ``neighbours`` is the precomputed semantic-neighbour list for ``record_id`` (OpenEmbed
    ``related_releases_*.json`` value). Keeps only other records in ``published_ids`` so no
    card links to a page outside the release; orders by score desc, then asset_id.
    """
    seen, items = set(), []
    for item in neighbours or []:
        if not isinstance(item, dict):
            continue
        aid = item.get("asset_id")
        if not isinstance(aid, str) or not RELATED_ID_RE.fullmatch(aid) or aid == record_id or aid in seen or aid not in published_ids:
            continue
        seen.add(aid)
        out = {"asset_id": aid}
        for name in ("request_number", "department", "title"):
            if isinstance(item.get(name), str) and item[name].strip():
                out[name] = item[name].strip()
        score = item.get("score")
        if isinstance(score, (int, float)) and not isinstance(score, bool) and math.isfinite(score):
            out["score"] = round(float(score), 4)
        items.append(out)
    items.sort(key=lambda it: (-it.get("score", 0.0), it["asset_id"]))
    return items[:limit]


def render_html(artifact, *, stylesheet_url="/assets/record-artifact.css", metadata=None, datasets=None,
                related_releases=None, page_scans=None):
    """Independent trusted HTML derivation for cache correspondence checks.

    ``datasets`` lists ``{"dataset": <public foipop.table-dataset/v1>, "export": <manifest
    datasets[] entry>}`` for the record's admitted table datasets; they render in the page.
    ``related_releases`` is the output of ``related_release_items`` (bottom-of-page strip).
    """
    validate_artifact(artifact)
    safe_url(stylesheet_url, local=True)
    entry = PACKAGE / "dist" / "cli.js"
    if not entry.is_file():
        raise RuntimeError("trusted renderer is not built; run npm ci && npm run build in record-artifacts")
    # Render-only catalog input. Compact export has already bound it to the
    # independent inventory approval. Do not mutate the selected artifact.
    command = ["node", str(entry), stylesheet_url]
    payload = artifact
    if metadata is not None or datasets or related_releases or page_scans:
        command.append("--metadata")
        payload = {"artifact": artifact, "metadata": metadata or {}}
        if related_releases:
            payload["related_releases"] = list(related_releases)
        if page_scans:
            payload["page_scans"] = list(page_scans)
        if datasets:
            for item in datasets:
                validate_table_dataset(item["dataset"])
                if item["dataset"]["record_id"] != artifact["record_id"]:
                    raise ValueError("dataset belongs to another record")
            payload["datasets"] = datasets
    proc = subprocess.run(command, input=canonical_json(payload),
        text=True, encoding="utf-8", capture_output=True, timeout=120, check=True)
    return json.loads(proc.stdout)["html"]


def render_record(artifact, *, stylesheet_url="/assets/record-artifact.css", metadata=None, datasets=None,
                  related_releases=None, page_scans=None):
    return {"html": render_html(artifact, stylesheet_url=stylesheet_url, metadata=metadata, datasets=datasets,
                                related_releases=related_releases, page_scans=page_scans),
            "text": artifact_text(artifact),
            "json": canonical_json(artifact) + "\n"}


def source_value(raw, value, evidence_refs, *, state="present", basis="transcription", estimate=None, format=None):
    """Convenience constructor, validated with the containing artifact.

    For a new numeric transcription prefer quantity_value(raw, refs, ...), which
    parses instead of accepting a second independently authored number.
    """
    result = dict(raw=raw, value=value, state=state, basis=basis, evidence_refs=evidence_refs, estimate=estimate)
    if format is not None:
        result["format"] = dict(format)
    return result


def adapt_semantic_payload(payload, *, record_id, source, evidence_refs, quality, text_selectors=None):
    """Adapt the EXISTING semantic-region-v2 payload, not raw model HTML/specs.

    This does not mint promotion/verification authority. Caller has already bound
    the payload to its retained assignment, selected candidate and visible pixels.
    Source-stable text selectors are required for multi-block text. Unsupported
    semantics remain an unresolved block, with safe visible labels retained.
    """
    from foipop_semantic_region_v2 import _validate_payload
    p = _validate_payload(payload, payload["kind"])
    q = json.loads(canonical_json(quality))

    def block(kind, content, selector=None):
        s = dict(source)
        if selector is not None:
            s["selector"] = selector
        return make_block(record_id=record_id, kind=kind, source=s,
                          evidence_refs=evidence_refs, quality=q, content=content)

    def unresolved(reason, visible=""):
        q["public_warning"].append(reason)
        return [block("unresolved", dict(reason=reason, visible_text=visible))]

    # Region-level masks do not identify safe spans reliably. Never include the
    # original payload as a public raw blob. Private attempts retain it upstream.
    if p.get("redactions"):
        return unresolved("Redaction locations need source verification.")
    q["public_warning"] += typed_warning_codes(p, p["kind"])
    if p["kind"] == "text":
        if len(p["blocks"]) > 1 and (text_selectors is None or len(text_selectors) != len(p["blocks"])):
            raise ValueError("multi-block text needs one upstream source-stable selector per block")
        result = []
        for i, t in enumerate(p["blocks"]):
            selector = text_selectors[i] if text_selectors is not None else source["selector"]
            if t.get("redactions"):
                result.append(block("redaction", {"state": "redacted"}, selector))
                continue
            content = dict(text=t["text"], basis="transcription")
            kind = "heading" if t["block_type"] == "heading" else "paragraph"
            if kind == "heading":
                content["level"] = t["heading_level"]
            elif t["block_type"] == "list_item":
                kind, content = "list", dict(items=[content], ordered=False)
            b = block(kind, content, selector)
            b["quality"]["public_warning"] += typed_warning_codes(t, "text")
            result.append(b)
        return result
    if p["kind"] == "table":
        visible = [p.get("title", "")]
        visible += [v["label"] + (" " + v["unit"] if v.get("unit") else "") for v in p["columns"]]
        for row in p["rows"]:
            if row.get("row_label"):
                visible.append(row["row_label"])
            for cell in row["cells"]:
                if cell.get("redactions"):
                    visible.append("[Redacted]")
                else:
                    visible.append(cell.get("raw_text", cell["value"] if isinstance(cell["value"], str) else ""))
                    if cell.get("unit"):
                        visible.append(cell["unit"])
        visible += [v["marker"] + " " + v["text"] for v in p.get("footnotes", [])]
        visible += [v["scope"] + ": " + v["label"] for v in p.get("units", [])]
        visible_text = "\n".join(visible)
        # Free-form relationships have no unambiguous target grammar in v2.
        # Do not silently discard their semantics or invent header topology.
        if p.get("relationships"):
            return unresolved("The table headers and merged cells still need source verification.", visible_text)
        cells = []
        columns = [v["column_id"] for v in p["columns"]]
        for col, v in enumerate(p["columns"]):
            cells.append(dict(id=v["column_id"], row=0, column=col, rowspan=1, colspan=1,
                role="column_header", headers=[], unit=v.get("unit", ""),
                data=source_value(v["label"], v["label"], evidence_refs)))
        for row, r in enumerate(p["rows"], 1):
            if r.get("row_label"):
                return unresolved("The table row labels still need source verification.", visible_text)
            for v in r["cells"]:
                redacted = bool(v.get("redactions"))
                raw = v.get("raw_text", v["value"] if isinstance(v["value"], str) else "")
                state = "redacted" if redacted else "present" if v["value"] is not None and raw else "unresolved"
                data = source_value("" if redacted else raw, v["value"] if state == "present" else None,
                    evidence_refs, state=state, basis="redacted" if redacted else "transcription" if state == "present" else "unresolved")
                q["public_warning"] += typed_warning_codes(v, "table")
                cells.append(dict(id=f"{r['row_id']}:{v['column_id']}", row=row, column=columns.index(v["column_id"]),
                    rowspan=v.get("rowspan", 1), colspan=v.get("colspan", 1), role="data",
                    headers=columns[columns.index(v["column_id"]):columns.index(v["column_id"]) + v.get("colspan", 1)],
                    unit=v.get("unit", ""), data=data))
        c = dict(title=p.get("title", ""), row_count=len(p["rows"]) + 1,
            column_count=len(columns), cells=cells, notes=[dict(text=v["marker"] + " " + v["text"], basis="transcription") for v in p.get("footnotes", [])]
            + [dict(text=v["scope"] + ": " + v["label"], basis="transcription") for v in p.get("units", [])])
        try:
            _validate_table(c)
        except ValueError:
            return unresolved("Table topology is incomplete.", visible_text)
        return [block("table", c)]
    if p["kind"] == "chart":
        # v2 has no chart_type, stack/domain, per-point raw text or calibration.
        # Preserve the typed candidate as private evidence, not a fabricated plot.
        visible = [p["title"], *[a["label"] for a in p["axes"]], *[s["name"] for s in p["series"]]]
        visible += [v["label"] + ": " + str(v["value"]) + " " + v.get("unit", "") for v in p.get("printed_values", [])]
        return unresolved("The chart type, scale ranges and value sources still need verification.", "\n".join(visible))
    if p["kind"] == "diagram":
        if p["representation_mode"] == "visual_fallback":
            return [block("paragraph", dict(text=p["description"], basis="inference"), source["selector"] + ":description"),
                    *unresolved("Diagram crop is pending.")]
        # The v2 edge has no connector evidence/direction field. It is not verified
        # merely because it looks like a familiar hierarchy.
        return [block("diagram", dict(description=p["description"], description_basis="inference", spatial=p["subtype"] == "map",
            nodes=[dict(id=n["node_id"], label=source_value(n["label"], n["label"], evidence_refs)) for n in p["nodes"]],
            edges=[dict(id="edge-" + _digest(e)[:24], source=e["source"], target=e["target"], label=e.get("label", ""),
                        direction="unknown", evidence_refs=[], state="unresolved") for e in p["edges"]]))]
    return [block("paragraph", dict(text=p["long_description"], basis="inference"), source["selector"] + ":description"),
            *unresolved("A source-bound image crop is pending.", "\n".join(p.get("visible_labels", [])))]


def _typed_json(value):
    """Decode one legacy JSON column without assuming an object or double-decoding."""
    if not isinstance(value, str):
        return value, True
    try:
        return json.loads(value), True
    except (ValueError, TypeError):
        return None, False


def _typed_object(value):
    decoded, _ = _typed_json(value)
    return decoded if isinstance(decoded, dict) else {}


def typed_note_candidates(row):
    """Private candidates only. A note field is not evidence it was printed."""
    result, seen = [], set()
    for prefix, owner in (("row", row), ("raw", _typed_object(row.get("raw_json")))):
        for key in ("subtitle", "caption", "notes", "annotations"):
            values = owner.get(key, [])
            for index, text in enumerate(values if isinstance(values, list) else [values]):
                if isinstance(text, str) and text.strip() and text not in seen:
                    result.append((f"{prefix}.{key}.{index}", text))
                    seen.add(text)
    return result


def _selected_notes(notes):
    result = json.loads(canonical_json(list(notes)))
    if any(not note.get("evidence_refs") or note.get("basis") != "transcription" for note in result):
        raise ValueError("typed note requires its own selected visible evidence")
    return result


def typed_stub_rows(table, rows, cells, columns):
    """backfill-v0.1 label+values adapter. Counts alone NEVER authorize a shift.

    The frozen spec must agree with every imported ordinal, header and raw value.
    Return source row indexes only; do not mutate the canonical/frozen evidence.
    """
    spec = _typed_object(table.get("raw_json"))
    provenance = _typed_object(table.get("provenance_json"))
    width = table.get("column_count")
    headers = spec.get("columns")
    if (provenance.get("backfill_tool") != "foipop_public_representation_backfill_v0.1"
        or spec.get("kind") != "html_table_spec" or not isinstance(headers, list)
        or len(headers) != width or not all(isinstance(h, str) and h for h in headers)
        or [c.get("column_index") for c in sorted(columns, key=lambda c: c["column_index"])] != list(range(width))
        or [c.get("header_text") for c in sorted(columns, key=lambda c: c["column_index"])] != headers):
        return set()
    source_rows = spec.get("rows")
    if not isinstance(source_rows, list):
        return set()
    by_row = {}
    for cell in cells:
        by_row.setdefault(cell["row_index"], []).append(cell)
    result = set()
    for row in rows:
        index, label = row["row_index"], row.get("label_text")
        raw = _typed_object(row.get("raw_json"))
        values = raw.get("values")
        selected = sorted(by_row.get(index, []), key=lambda c: c["column_index"])
        if (row.get("row_role") != "body" or not isinstance(label, str) or not label
            or raw.get("label") != label or set(raw) - {"label", "values", "uncertain"}
            or not isinstance(values, list) or len(values) != width - 1
            or not 0 <= index < len(source_rows) or source_rows[index] != raw
            or [c["column_index"] for c in selected] != list(range(width - 1))):
            continue
        # This producer's label+values grammar uses scalar value slots. Rich cells
        # may encode their own topology; they need a separate adapter, not a shift.
        decoded = [_typed_json(c.get("raw_json")) for c in selected]
        if (any(not valid or isinstance(v, (dict, list)) for v, valid in decoded)
            or [v for v, _ in decoded] != values or (values and values[0] == label)):
            continue
        result.add(index)
    return result


def _typed_label(label):
    # Match the legacy producer's redaction recognition before adding a stub.
    return "[Redacted]" if re.search(r"redact|withheld|\u2588", label, re.I) else label


def adapt_typed_table(table, rows, cells, *, record_id, source, evidence_refs, quality, columns=(), selected_notes=()):
    """Project selected frozen mappings, never SQL. Originals stay in the census.

    Scalar/null JSON is evidence, not a topology object. Unknown/malformed shapes
    retain safe selected text as a visible residual. Identity failures stay fatal.
    """
    q = json.loads(canonical_json(quality))
    if table.get("asset_id", record_id) != record_id or table.get("page_number", source["page_number"]) != source["page_number"]:
        raise ValueError("typed table source identity mismatch")
    if any(r["table_artifact_id"] != table["table_artifact_id"] for r in [*rows, *columns]):
        raise ValueError("typed table row/column belongs to another artifact")
    if any(c["table_artifact_id"] != table["table_artifact_id"] for c in cells):
        raise ValueError("typed table cell belongs to another artifact")
    row_by_index = {r["row_index"]: r for r in rows}
    units = {c["column_index"]: c.get("unit") or "" for c in columns}
    stubs = typed_stub_rows(table, rows, cells, columns)
    ambiguous = any(r.get("label_text") and r["row_index"] not in stubs for r in rows)
    spec = _typed_object(table.get("raw_json"))
    # Extractor commentary is private. Notes/captions require the caller's
    # independently selected Text leaves, never an automatic transcription label.
    q["public_warning"] += typed_warning_codes([table, *rows, *cells, *columns], "table")
    if table.get("caption") and not selected_notes:
        q["public_warning"].append("source_note_unverified")
    if any(_typed_object(r.get("raw_json")).get("uncertain") for r in rows):
        q["public_warning"].append("table_values_uncertain")
    if stubs:
        q["public_warning"].append("table_stub_column_recovered")
    if ambiguous:
        q["public_warning"].append("table_columns_unresolved")
    projected = []
    unsupported = not cells or not table.get("row_count")
    for cell in cells:
        decoded, valid = _typed_json(cell.get("raw_json"))
        raw_spec = decoded if isinstance(decoded, dict) else {}
        unsupported |= not valid or isinstance(decoded, list)
        unsupported |= bool(set(raw_spec) - {"rowspan", "colspan", "headers", "role", "text", "column", "column_id", "column_key", "confidence", "redacted", "redaction_label", "requires_image_region", "status", "blank"})
        # Named column selectors are not necessarily canonical column IDs. Keep
        # them upstream and mark a residual rather than ignore their topology.
        unsupported |= bool(set(raw_spec) & {"column", "column_id", "column_key"})
        unsupported |= raw_spec.get("status") not in (None, "visible", "blank", "redacted")
        redacted = cell.get("is_redacted") == 1 or cell.get("value_type") == "redacted" or raw_spec.get("redacted") is True or raw_spec.get("status") == "redacted"
        missing = cell.get("is_missing") == 1 or cell.get("value_type") == "missing"
        raw = cell.get("source_text") if cell.get("source_text") is not None else cell.get("cell_text")
        if raw is None:
            raw = raw_spec.get("text") if raw_spec else decoded
            raw = raw if isinstance(raw, str) else canonical_json(raw) if isinstance(raw, (bool, int, float)) else ""
        raw = raw if isinstance(raw, str) else ""
        # Conflicting raw evidence is not silently reconciled; the selected text
        # remains visible but this topology cannot be certified by this adapter.
        if isinstance(raw_spec.get("text"), str) and raw_spec["text"] != raw:
            unsupported = True
        state = ("redacted" if redacted else "blank" if raw_spec.get("blank") is True or raw_spec.get("status") == "blank"
                 else "missing" if missing else "unresolved" if raw_spec.get("requires_image_region") else "present" if raw else "unresolved")
        val = cell.get("normalized_value")
        if val is None:
            val = raw
        if state == "present" and ((isinstance(val, (int, float)) and not isinstance(val, bool) and parse_quantity(raw) != val)
                                   or (isinstance(val, str) and val != raw)):
            state = "unresolved"
            q["public_warning"].append("value_text_mismatch")
        data = source_value("" if redacted else raw, val if state == "present" else None,
            evidence_refs, state=state, basis="redacted" if redacted else "transcription" if state == "present" else "unresolved")
        row = row_by_index.get(cell["row_index"], {})
        role = raw_spec.get("role", "column_header" if row.get("row_role") == "header" else "data")
        col = cell["column_index"] + (1 if cell["row_index"] in stubs else 0)
        projected.append(dict(id=cell["table_cell_id"], row=cell["row_index"], column=col,
            rowspan=raw_spec.get("rowspan", 1), colspan=raw_spec.get("colspan", 1), role=role,
            headers=raw_spec.get("headers", []), unit=units.get(col, ""), data=data))
    selected_projected = list(projected)
    for index in sorted(stubs):
        row = row_by_index[index]
        label = _typed_label(row["label_text"])
        data = (source_value("", None, evidence_refs, state="redacted", basis="redacted") if label == "[Redacted]"
                else source_value(label, label, evidence_refs))
        projected.append(dict(id="stub-" + _digest([table["table_artifact_id"], index])[:24], row=index,
            column=0, rowspan=1, colspan=1, role="row_header", headers=[], unit=units.get(0, ""), data=data))
    # Canonical backfill stores column headers separately, not in row zero.
    # Only prepend a complete header set when there is no in-grid header row.
    prepend = (bool(columns) and table.get("header_row_count", 0) == 0
        and not any(r.get("row_role") == "header" for r in rows)
        and [c["column_index"] for c in sorted(columns, key=lambda c: c["column_index"])] == list(range(table.get("column_count") or 0))
        and all(isinstance(c.get("header_text"), str) and c["header_text"] for c in columns))
    if prepend:
        for cell in projected:
            cell["row"] += 1
        for col in columns:
            label = col["header_text"]
            projected.append(dict(id="header-" + _digest([table["table_artifact_id"], col["column_index"]])[:24], row=0,
                column=col["column_index"], rowspan=1, colspan=1, role="column_header", headers=[],
                unit=col.get("unit") or "", data=source_value(label, label, evidence_refs)))
    projected.sort(key=lambda c: (c["row"], c["column"]))
    # Guard malformed span/role shapes BEFORE doing span arithmetic.
    content = dict(title=table.get("title") or "", row_count=(table.get("row_count") or 0) + int(prepend),
        column_count=table.get("column_count"), cells=projected,
        notes=_selected_notes(selected_notes))
    try:
        if unsupported or ambiguous:
            raise ValueError("unadapted typed raw spec or row header")
        schema = _validator().schema
        Draft202012Validator({"$ref": "#/$defs/table", "$defs": schema["$defs"]}).validate(content)
        for cell in projected:
            if cell["role"] != "column_header" and not cell["headers"]:
                cell["headers"] = [h["id"] for h in projected if
                    (h["role"] == "column_header" and h["row"] < cell["row"] and h["column"] <= cell["column"] < h["column"] + h["colspan"])
                    or (h["role"] == "row_header" and cell["role"] == "data" and h["row"] == cell["row"])]
        _validate_table(content)
    except (ValueError, ValidationError):
        reason = "Typed table structure needs source verification."
        q["public_warning"].append("typed_object_unverified")
        # Do not put unshifted values under possibly wrong headers. Keep the
        # original row order, separate labels and all selected cell states.
        visible = [content["title"], *[n["text"] for n in content["notes"]]]
        visible += [c["header_text"] + (" " + c["unit"] if c.get("unit") else "") for c in columns if c.get("header_text")]
        for index in sorted(set(row_by_index) | {c["row_index"] for c in cells}):
            label = row_by_index.get(index, {}).get("label_text")
            if label:
                visible.append(_typed_label(label))
            visible += [value_text(c["data"]) for c in selected_projected if c["row"] == index + int(prepend)]
        return make_block(record_id=record_id, kind="unresolved", source=source,
            evidence_refs=evidence_refs, quality=q, content=dict(reason=reason, visible_text="\n".join(visible)))
    return make_block(record_id=record_id, kind="table", source=source,
        evidence_refs=evidence_refs, quality=q, content=content)


def adapt_typed_chart(chart, axes, series, datapoints, *, record_id, source, evidence_refs, quality, selected_notes=()):
    """Adapt selected canonical mappings, never SQL or arbitrary Vega specs.

    Backfill category recovery requires exact parent/series/point ordinal and
    raw-value agreement. Parsing never upgrades unknown numeric provenance.
    Unsupported associations stay explicit, unplotted residuals, not Point N.
    Selection/visibility and public warning closure remain the caller's job.
    """
    if chart.get("asset_id", record_id) != record_id or chart.get("page_number", source["page_number"]) != source["page_number"]:
        raise ValueError("typed chart source identity mismatch")
    chart_id = chart["chart_artifact_id"]
    if any(r["chart_artifact_id"] != chart_id for r in [*axes, *series, *datapoints]):
        raise ValueError("typed chart child belongs to another artifact")
    ids = [s["chart_series_id"] for s in series]
    _unique(ids, "typed chart series ID")
    if any(p.get("chart_series_id") not in ids for p in datapoints):
        raise ValueError("typed chart point belongs to another series")
    q = json.loads(canonical_json(quality))
    spec = _typed_object(chart.get("raw_json"))
    # Neither a subtitle column nor a raw note proves words were printed.
    # Only independently selected leaves supplied by the caller can be notes.
    notes = _selected_notes(selected_notes)
    reason = "Typed chart structure needs source verification."
    warnings = typed_warning_codes([chart, *axes, *series, *datapoints], "chart")
    if any(owner.get(key) for owner in (chart, spec) for key in ("subtitle", "caption", "notes", "annotations")) and not notes:
        warnings.append("source_note_unverified")

    def warn(text):
        if text not in warnings:
            warnings.append(text)

    def label(value):
        return value if isinstance(value, str) else ""

    def axis(role):
        found = [a for a in axes if a["axis_role"] == role]
        stored = found[0] if len(found) == 1 else {}
        raw = spec.get(role + "_axis", _typed_object(spec.get("axes")).get(role + "_axis"))
        raw_axis = raw if isinstance(raw, dict) else {}
        scale = {"categorical": "category"}.get(stored.get("scale_type"), stored.get("scale_type", "unknown"))
        result = dict(label=label(stored.get("label")) or label(raw_axis.get("label")) or label(raw),
                      unit=label(stored.get("unit")) or label(raw_axis.get("unit")),
                      scale=scale if scale in ("category", "linear", "log", "time") else "unknown", domain=None, reverse=False)
        if raw_axis.get("reverse") is True:
            result["reverse"] = True
        if result["scale"] in ("linear", "log"):
            bounds = [parse_quantity(str(stored.get(k))) for k in ("min_value", "max_value")]
            if all(v is not None for v in bounds) and bounds[0] < bounds[1] and (result["scale"] != "log" or bounds[0] > 0):
                result["domain"] = bounds
        elif result["scale"] == "time":
            bounds = [stored.get(k) for k in ("min_value", "max_value")]
            try:
                if _time(bounds[0]) < _time(bounds[1]):
                    result["domain"] = bounds
            except (ValueError, TypeError):
                pass
        if len(found) > 1:
            warn("typed_object_unverified")
        return result

    x_axis, y_axis = axis("x"), axis("y")
    parent_series = spec.get("series", [])
    sorted_series = sorted(series, key=lambda s: s["series_index"])
    ordinal_ok = [s["series_index"] for s in sorted_series] == list(range(len(series)))
    backfill = _typed_object(chart.get("provenance_json")).get("backfill_tool") == "foipop_public_representation_backfill_v0.1"
    projected = []
    categories_seen = []
    for s in sorted_series:
        raw = _typed_object(s.get("raw_json"))
        index = s["series_index"]
        points = sorted([p for p in datapoints if p.get("chart_series_id") == s["chart_series_id"]], key=lambda p: p["datapoint_index"])
        values = raw.get("values")
        x_raw = spec.get("x_axis", {})
        categories = raw.get("categories", x_raw.get("categories", []) if isinstance(x_raw, dict) else x_raw if isinstance(x_raw, list) else [])
        matched = (backfill and ordinal_ok and isinstance(parent_series, list) and len(parent_series) == len(series)
                   and parent_series[index] == raw and s.get("label") == (raw.get("label") or raw.get("name"))
                   and isinstance(values, list) and isinstance(categories, list) and len(values) == len(categories) == len(points)
                   and all(isinstance(v, str) and v for v in categories)
                   and [p["datapoint_index"] for p in points] == list(range(len(points))))
        if matched:
            for p, v in zip(points, values):
                point_raw = _typed_object(p.get("raw_json"))
                if point_raw.get("value") != v or p.get("category_label") not in (None, "", categories[p["datapoint_index"]]):
                    matched = False
                    break
                text = p.get("source_text") or p.get("value_text") or ""
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    matched = parse_quantity(text) == v and p.get("value_numeric") in (None, v)
                else:
                    matched = isinstance(v, str) and text == v
                if not matched:
                    break
        converted = []
        for p in points:
            raw_point = _typed_object(p.get("raw_json"))
            # Never copy hidden text, even into the fallback or subtitle/value notes.
            redacted = p.get("is_redacted") == 1 or raw_point.get("redacted") is True or raw_point.get("status") == "redacted"
            x = label(p.get("category_label")) or label(p.get("x_value"))
            if isinstance(values, list) and categories and not matched:
                x = ""
                warn("chart_labels_unresolved")
            elif matched:
                x = categories[p["datapoint_index"]]
            if x and x not in categories_seen:
                categories_seen.append(x)
            xv = source_value(x, x if x else None, evidence_refs, state="present" if x else "unresolved",
                              basis="transcription" if x else "unresolved")
            if x_axis["scale"] in ("linear", "log") and x:
                xv = quantity_value(x, evidence_refs, basis="transcription")
            text = label(p.get("source_text")) or label(p.get("value_text")) or label(p.get("y_value"))
            basis = _typed_object(p.get("provenance_json")).get("value_basis", "unknown")
            basis = basis if basis in ("printed", "transcription", "source_table") else "unknown"
            parsed = parse_quantity(text)
            number = p.get("value_numeric")
            if redacted:
                yv = source_value("", None, evidence_refs, state="redacted", basis="redacted")
            elif p.get("is_estimated") or raw_point.get("is_estimated") or raw.get("values_are_exact") is False:
                yv = source_value(text, None, evidence_refs, state="unresolved", basis="unknown")
                warn("chart_values_estimated")
            elif parsed is None or (number is not None and number != parsed):
                yv = source_value(text, None, evidence_refs, state="unresolved", basis="unknown")
                warn("chart_value_unresolved")
            else:
                yv = source_value(text, parsed, evidence_refs, basis=basis)
            if not x:
                warn("chart_labels_unresolved")
            converted.append(dict(id=p["chart_datapoint_id"], x=xv, y=yv))
        projected.append(dict(id=s["chart_series_id"], label=label(s.get("label")), points=converted))
    # Categories are literal source labels, not invented temporal/numeric domains.
    if categories_seen and x_axis["scale"] in ("unknown", "category"):
        x_axis.update(scale="category", domain=categories_seen)
    if any(a.get("axis_role") not in ("x", "y") for a in axes) or any(s.get("value_axis_id") and s["value_axis_id"] not in {a["chart_axis_id"] for a in axes if a["axis_role"] == "y"} for s in series):
        warn("typed_object_unverified")
        y_axis.update(scale="unknown", domain=None)
    kind = chart.get("chart_type", "unknown")
    kind = kind if kind in ("bar", "line", "scatter", "area", "stacked_bar", "pie", "mixed") else "unknown"
    content = dict(title=label(chart.get("title")), chart_type=kind, x_axis=x_axis, y_axis=y_axis,
                   stack="unknown", series=projected, notes=notes)
    q["public_warning"] += warnings
    try:
        if not datapoints or not projected:
            raise ValueError("no typed chart points")
        schema = _validator().schema
        Draft202012Validator({"$ref": "#/$defs/chart", "$defs": schema["$defs"]}).validate(content)
        _walk_values(content)
        _validate_chart(content)
    except (ValueError, ValidationError):
        q["public_warning"].append("typed_object_unverified")
        visible = [content["title"], *[n["text"] for n in notes], x_axis["label"], y_axis["label"]]
        for s in projected:
            visible.append(s["label"])
            visible += [value_text(p["x"]) + "\t" + value_text(p["y"]) for p in s["points"]]
        return make_block(record_id=record_id, kind="unresolved", source=source, evidence_refs=evidence_refs,
                          quality=q, content=dict(reason=reason, visible_text="\n".join(visible)))
    return make_block(record_id=record_id, kind="chart", source=source, evidence_refs=evidence_refs, quality=q, content=content)


# ---- Frozen WP0 table dataset contract (foipop.table-dataset/v1) ----
# Shape: record-artifacts/table-dataset.schema.json. Semantics:
# docs/81_RECORD_VALUE_CONTRACT.md#frozen-table-dataset-contract. Mirrors
# record-artifacts/src/{quantity,validate}.ts; fixtures/table-dataset*.json pin parity.
DATASET_SCHEMA = "foipop.table-dataset/v1"
INDEPENDENT_ANCESTRY = frozenset({"pdf_text_layer", "raster_ocr", "blind_vision", "adjudication"})


def parse_decimal(raw, format=None):
    """Exact-decimal string for the parse_quantity grammar; never a float.

    Canonical form: optional '-', no grouping or leading zeros, printed fraction
    digits kept ('80,865.40' -> '80865.40'), zero is unsigned. Percent 'fraction'
    shifts the point two places ('12.5%' -> '0.125'). Unparseable -> None.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip().replace("−", "-")
    locale = format.get("locale") if format else None
    unit = format.get("unit", "") if format else ""
    percent = format.get("percent", "none") if format else "none"
    if locale not in (None, "en-CA", "fr-CA") or percent not in ("none", "points", "fraction"):
        return None
    if unit:
        if text.startswith(unit):
            text = text[len(unit):].strip()
        elif text.endswith(unit):
            text = text[:-len(unit)].strip()
    if percent != "none" and text.endswith("%"):
        text = text[:-1].strip()
    if locale == "fr-CA":
        text = text.replace(" ", " ").replace(" ", " ")
        pattern = r"[+-]?(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:,[0-9]+)?"
    elif locale == "en-CA":
        pattern = r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?"
    else:
        pattern = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
    if not re.fullmatch(pattern, text, flags=re.ASCII):
        return None
    text = text.replace(" ", "").replace(",", ".") if locale == "fr-CA" else text.replace(",", "")
    negative = False
    if text[0] in "+-":
        negative, text = text[0] == "-", text[1:]
    whole, _, frac = text.partition(".")
    if percent == "fraction":
        digits, point = whole + frac, len(whole) - 2
        whole, frac = ("0", "0" * -point + digits) if point <= 0 else (digits[:point], digits[point:])
    whole = whole.lstrip("0") or "0"
    out = whole + "." + frac if frac else whole
    if negative and any(c in "123456789" for c in out):
        out = "-" + out
    return None if len(out) > 64 else out


def plottable_decimal(cell):
    """The only plotting predicate: verified + present + value re-derives from raw."""
    if cell["verification"] != "verified" or cell["state"] != "present" or cell["value"] is None:
        return None
    return cell["value"] if parse_decimal(cell["raw"], cell.get("format")) == cell["value"] else None


def assert_plotted_verified(dataset, cell_ids):
    by_id = {c["id"]: c for c in dataset["cells"]}
    out = []
    for cid in cell_ids:
        v = plottable_decimal(by_id[cid]) if cid in by_id else None
        if v is None:
            raise ValueError("plotted value is not a verified exact decimal: " + str(cid))
        out.append(v)
    return out


# A printed total/subtotal row (``row_kinds``). The words are what the PDF prints; the WP3
# selector decides a row is a total only from that printed label or from the printed layout
# (the whole row set in bold, unlike ordinary rows), never from arithmetic.
# The word must stand as the label (``Total``, ``Eastern Total``, ``Total: East``, ``Subtotal for
# 2016``), never as an adjective that names a measure (``Total Phosphorus``, ``Anion Sum``,
# ``Lump sum payment``; review-merged P2-3).
TOTAL_WORD = re.compile(
    r"^\W*(?:grand\s+|sub[- ]?)?totals?\s*(?:$|[:\-\u2013(]|for\b)"
    r"|\b(?:grand\s+|sub[- ]?)?totals?\W*$|^\W*sum\W*$", re.IGNORECASE)
SUBTOTAL_WORD = re.compile(r"\bsub[- ]?totals?\b", re.IGNORECASE)
TOTAL_LABEL = re.compile(r"(?:grand |sub[- ]?)?(?:totals?|sum)\s*:?", re.IGNORECASE)
ROW_KIND_EVIDENCE = ("printed_emphasis", "printed_label")


def total_rows(dataset):
    """Rows the dataset marks as printed totals/subtotals (``row_kinds``)."""
    return {kind["row"] for kind in dataset.get("row_kinds", [])}


def summable_decimal(dataset, cell):
    """The only aggregation predicate: ``plottable_decimal`` outside printed total rows.

    Summing, averaging or charting a column must use this, so a printed subtotal or total
    is never counted again on top of the rows it sums. Its value stays verified as printed.
    """
    if cell["row"] in total_rows(dataset):
        return None
    return plottable_decimal(cell)


def _row_kinds(dataset):
    kinds = dataset.get("row_kinds")
    if kinds is None:
        return
    by_id = {c["id"]: c for c in dataset["cells"]}
    previous = -1
    for kind in kinds:
        row = kind["row"]
        if row <= previous or row >= dataset["row_count"]:
            raise ValueError("row kinds must name rows in order, inside the table")
        previous = row
        if any(c["role"] == "column_header" and c["row"] <= row < c["row"] + c["rowspan"]
               for c in dataset["cells"]):
            raise ValueError("a total row cannot be a header row")
        if list(kind["evidence"]) != sorted(kind["evidence"]):
            raise ValueError("row kind evidence must be sorted")
        if kind["cells"] != sorted(kind["cells"], key=lambda cid: int(cid.split("-")[1])):
            raise ValueError("row kind cells must be in ordinal order")
        cells = []
        for cid in kind["cells"]:
            cell = by_id.get(cid)
            if cell is None or cell["row"] != row or cell["rowspan"] != 1:
                raise ValueError("row kind evidence cell is not in its row")
            if cell["verification"] != "verified":
                raise ValueError("row kind evidence cell must be verified")
            cells.append(cell)
        labelled = "printed_label" in kind["evidence"]
        if labelled and not any(TOTAL_WORD.search(c["raw"]) for c in cells):
            raise ValueError("printed_label evidence needs a printed total label")
        subtotal = labelled and any(SUBTOTAL_WORD.search(c["raw"]) for c in cells)
        if (kind["kind"] == "subtotal") != subtotal:
            raise ValueError("a subtotal row needs a printed subtotal label, and only it")


def _caption(dataset, by_part):
    """A printed caption is only ever a verified reading: two agreeing witnesses of different
    ancestry, a PDF text-layer one among them, on a named part of the dataset."""
    caption = dataset.get("caption")
    if caption is None:
        return
    if caption["part"] not in by_part:
        raise ValueError("caption part missing")
    _box(caption["source_bbox"])
    if caption["source_bbox"][3] > by_part[caption["part"]]["bbox"][1]:
        raise ValueError("caption must sit above its part's box")
    text = caption["text"]
    if text != text.strip() or re.search(r"\s{2,}", text):
        raise ValueError("caption text must be whitespace-normalised")
    independent = [w for w in caption["witnesses"] if w["ancestry"] in INDEPENDENT_ANCESTRY]
    agreeing = {w["ancestry"] for w in independent if w["read"] == text}
    if len(agreeing) < 2 or any(w["read"] != text for w in independent):
        raise ValueError("caption needs two agreeing witnesses of different ancestry")
    if "pdf_text_layer" not in agreeing:
        raise ValueError("caption needs a PDF text-layer witness")


def dataset_id(record_id, pdf_sha256, page_number, anchor):
    """Stable ID for an owned source-table anchor; never a title, value hash or bbox."""
    return "ds-" + _digest(["foipop.table-dataset", record_id, pdf_sha256, page_number, anchor])[:32]


def dataset_coverage(cells):
    n = lambda v: sum(1 for c in cells if c["verification"] == v)
    return dict(total=len(cells), verified=n("verified"), unverified=n("unverified"), residual=n("residual"))


def seal_table_dataset(dataset):
    """Fill coverage and the self-certifying revision. Verifies nothing."""
    content = {k: v for k, v in dataset.items() if k != "revision"}
    content["coverage"] = dataset_coverage(dataset["cells"])
    return {**content, "revision": _digest(content)}


@lru_cache(maxsize=1)
def _dataset_validator():
    from referencing import Registry, Resource
    root = _validator().schema
    schema = json.loads((PACKAGE / "table-dataset.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    registry = Registry().with_resource(root["$id"], Resource.from_contents(root))
    return Draft202012Validator(schema, registry=registry)


def _inside(inner, outer):
    return inner[0] >= outer[0] and inner[1] >= outer[1] and inner[2] <= outer[2] and inner[3] <= outer[3]


def _dataset_cell(c):
    state, basis, raw, ver = c["state"], c["basis"], c["raw"], c["verification"]
    if c["value"] is not None and (state != "present" or parse_decimal(raw, c.get("format")) != c["value"]):
        raise ValueError("dataset value must equal the exact-decimal parse of raw")
    if (state == "redacted") != (basis == "redacted"):
        raise ValueError("redacted state and basis must agree")
    if state == "present" and (not raw or basis not in ("printed", "transcription", "unknown")):
        raise ValueError("present cell needs raw text and a source basis")
    if state in ("blank", "redacted") and raw != "":
        raise ValueError("blank or redacted cell must have empty raw")
    if ver == "verified":
        if c["reason"] is not None:
            raise ValueError("verified cell carries a reason")
        if state not in ("present", "blank") or basis not in ("printed", "transcription"):
            raise ValueError("verified cell must be present or blank with printed/transcription basis")
        if c["source_bbox"] is None:
            raise ValueError("verified cell needs source geometry")
        independent = [w for w in c["witnesses"] if w["ancestry"] in INDEPENDENT_ANCESTRY]
        agreeing = [w for w in independent if w["read"] == raw]
        ancestries = {w["ancestry"] for w in agreeing}
        if len(ancestries) < 2:
            raise ValueError("verified cell needs two agreeing witnesses of different ancestry")
        if len(agreeing) != len(independent) and "adjudication" not in ancestries:
            raise ValueError("verified cell has a disagreeing witness without adjudication")
        if basis == "printed" and "pdf_text_layer" not in ancestries:
            raise ValueError("printed basis needs a PDF text-layer witness")
    else:
        if c["reason"] is None:
            raise ValueError("unverified or residual cell needs a reason code")
        if ver == "unverified" and state != "present":
            raise ValueError("unverified cell must be a present reading")
        if ver == "unverified" and any(w["read"] != raw for w in c["witnesses"]):
            raise ValueError("unverified cell must not carry alternate readings")
        if ver == "residual" and c["witnesses"]:
            raise ValueError("residual cell must not carry witness readings")
        if ver == "residual" and (raw != "" or state in ("present", "blank") or basis not in ("unresolved", "redacted")):
            raise ValueError("residual cell must be an empty, unresolved or redacted slot")
    if state == "redacted" and ver != "residual":
        raise ValueError("redacted cell must be residual")


def validate_table_dataset(dataset):
    """Strict shape + semantic rules of the frozen contract; no I/O, no upgrade of v1."""
    _normalized(dataset)
    try:
        _dataset_validator().validate(dataset)
    except Exception as exc:
        raise ValueError(f"table dataset schema: {exc.message if hasattr(exc, 'message') else exc}") from exc
    for field in ("official_source_url", "official_pdf_url"):
        if dataset[field] is not None:
            safe_url(dataset[field])
    parts = dataset["parts"]
    by_part = {p["id"]: p for p in parts}
    roles = {}
    for cell in dataset["cells"]:
        roles.setdefault(cell["part"], set()).add(cell["role"])
    # Part shape (same rule as WP4 ``dataset_part_shape``): a dataset holds data rows; only
    # part-0 may be header-only (the printed header of a continuation, inherited from an
    # earlier page of the same table), and only that leading header part may name a later
    # page. Every other part holds data and follows its predecessor on the same or the
    # next page, so no data page is ever skipped behind a header-only part.
    if not any("data" in roles.get(p["id"], ()) for p in parts):
        raise ValueError("dataset has no data rows")
    leading_header = "data" not in roles.get(parts[0]["id"], ())
    if leading_header and "column_header" not in roles.get(parts[0]["id"], ()):
        raise ValueError("dataset part holds neither data nor column headers")
    for i, p in enumerate(parts):
        if p["id"] != f"part-{i}":
            raise ValueError("dataset part IDs must be ordinals")
        if p["pdf_sha256"] != parts[0]["pdf_sha256"]:
            raise ValueError("dataset parts must come from one PDF")
        if i and "data" not in roles.get(p["id"], ()):
            raise ValueError("dataset header-only part must lead the dataset")
        if i and not parts[i - 1]["page_number"] <= p["page_number"] <= parts[i - 1]["page_number"] + 1:
            if not (i == 1 and leading_header and p["page_number"] > parts[0]["page_number"]):
                raise ValueError("dataset parts must be ordered consecutive pages")
        _box(p["bbox"])
        t = p["transform"]
        _box(t["mediabox"])
        _box(t["cropbox"])
        if not _inside(t["cropbox"], t["mediabox"]):
            raise ValueError("cropbox must lie inside mediabox")
        if sum(t[k] is None for k in ("raster_sha256", "raster_width", "raster_height")) % 3:
            raise ValueError("raster identity must be complete or absent")
    for i, c in enumerate(dataset["cells"]):
        if c["id"] != f"cell-{i}":
            raise ValueError("dataset cell IDs must be ordinals")
    _validate_table(dataset)
    for c in dataset["cells"]:
        if c["part"] is not None and c["part"] not in by_part:
            raise ValueError("cell part missing")
        if c["source_bbox"] is not None and c["part"] is None:
            raise ValueError("cell geometry needs a part")
        if c["source_bbox"] is not None:
            _box(c["source_bbox"])
            if not _inside(c["source_bbox"], by_part[c["part"]]["bbox"]):
                raise ValueError("cell geometry outside its part")
        _dataset_cell(c)
    _row_kinds(dataset)
    _caption(dataset, by_part)
    if dataset["coverage"] != dataset_coverage(dataset["cells"]):
        raise ValueError("dataset coverage does not match cells")
    if dataset["revision"] != _digest({k: v for k, v in dataset.items() if k != "revision"}):
        raise ValueError("dataset revision digest mismatch")


# --- Whitespace-aligned table rescue (#137) -------------------------------
# Precision over recall: a run is a table only when every line splits into the
# same column count on 2+ space gaps, the body has >= 3 rows, and every non-first
# column of every body row is numeric (or blank/redacted). Email headers, bullets,
# signatures and prose never qualify.
_WS_SPLIT_RE = re.compile(r"\s{2,}|\t+")
# One printed number: thousands commas must group by three, at most one space after
# "$"/"(" or before "%"; any other inner space means two tokens, never one number.
_WS_NUMERIC_RE = re.compile(r"^(\()?[-+]?\$? ?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)? ?%?(\))?[*†‡]?$")
_WS_EMPTY_RE = re.compile(r"^(?:-|—|–|n/?a|\[?redacted\]?)$", re.I)
_WS_EXEMPTION_TITLE_RE = re.compile(r"^(?:s\.?\s*)?\d{1,2}\(\d+\)(?:\([a-z]+\))*(?:[,\s]+\d{1,2}\(\d+\)(?:\([a-z]+\))*)*$", re.I)
_WS_REJECT_LINE_RE = re.compile(
    r"^(?:[-*•▪◦·>\u2022\u25cf\u25aa\u25a0\u2013\u2014]|\(?(?:\d+|[a-z]|[ivx]+)[.)]\s|"
    r"(?:from|to|cc|bcc|sent|date|subject|re|fw|fwd|attachments?)\s*:)",
    re.I,
)


def _ws_cells(line):
    stripped = line.strip()
    if not stripped or _WS_REJECT_LINE_RE.match(stripped):
        return None
    cells = [c.strip() for c in _WS_SPLIT_RE.split(stripped) if c.strip()]
    return cells if len(cells) >= 2 else None


def _ws_number(cell):
    m = _WS_NUMERIC_RE.match(cell)
    return bool(m) and bool(m.group(1)) == bool(m.group(2))


def _ws_numeric(cell):
    return _ws_number(cell) or bool(_WS_EMPTY_RE.match(cell))


def _ws_year_header(row):
    """A label cell over two or more distinct ascending years ("Month 2022 2023 2024")."""
    years = row[1:]
    return (not _ws_numeric(row[0]) and len(years) >= 2
            and all(re.fullmatch(r"(?:19|20)\d\d", y) for y in years)
            and all(int(a) < int(b) for a, b in zip(years, years[1:])))


def _ws_header(row):
    return row if _ws_year_header(row) or not all(_ws_numeric(x) for x in row[1:]) else None


def detect_whitespace_tables(text, *, min_rows=3):
    """Return [(start_line, end_line_exclusive, title, rows)] for aligned numeric runs.

    rows[0] is the header row when it is non-numeric (otherwise no header row is
    included and the caller must keep column labels unresolved). title is the
    nearest short non-blank, non-tabular line within 3 lines above the run, or None.
    """
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    found = []
    i = 0
    while i < len(lines):
        cells = _ws_cells(lines[i])
        if cells is None:
            i += 1
            continue
        width = len(cells)
        j = i
        run = []
        while j < len(lines):
            c = _ws_cells(lines[j])
            if c is None or len(c) != width:
                break
            run.append(c)
            j += 1
        header = _ws_header(run[0])
        body = run[1:] if header else run
        numeric_ok = bool(body) and all(all(_ws_numeric(x) for x in r[1:]) for r in body)
        # Placeholder-only grids (all NA/-/redacted) carry no numbers to rescue.
        real = sum(_ws_number(x) for r in body for x in r[1:])
        numeric_ok = numeric_ok and real * 2 >= len(body) * (width - 1)
        # A body row whose label is itself a bare number repeated across columns
        # (page/footer bleed such as "5  5  5  5") is not a data row.
        numeric_ok = numeric_ok and not any(len(set(r)) == 1 for r in body)
        # Key/value metadata ("File Number:   2024103") is a form, not a table.
        numeric_ok = numeric_ok and not all(r[0].rstrip().endswith(":") for r in body)
        # Header cells must be short labels, never sentences.
        header_ok = header is None or all(len(h) <= 40 and len(h.split()) <= 5 for h in header)
        if len(body) >= min_rows and numeric_ok and header_ok and all(len(r[0]) <= 60 for r in body):
            title = None
            k = i - 1
            while k >= 0 and not lines[k].strip():
                k -= 1
            # Only a standalone line can be a title; the tail of a wrapped sentence
            # (non-blank line directly above it) stays in its paragraph.
            if k >= 0 and i - k <= 3 and (k == 0 or not lines[k - 1].strip()):
                cand = lines[k].strip()
                if len(cand) <= 120 and _ws_cells(lines[k]) is None and not cand.endswith((".", ",", ";", ":")) and not _WS_EXEMPTION_TITLE_RE.match(cand):
                    title = cand
            found.append((i, j, title, ([header] if header else []) + body))
            i = j
        else:
            i += 1
    return found


def _ws_table_content(title, rows, refs):
    """Table content for one detected run. Raw cell text is kept exactly; numbers parse
    through the shared quantity grammar and anything else stays visible text."""
    first = rows[0]
    header = _ws_header(first)
    width = len(rows[0])
    cells, head_ids = [], []
    if header:
        for c, raw in enumerate(header):
            head_ids.append(f"h{c}")
            cells.append(dict(id=f"h{c}", row=0, column=c, rowspan=1, colspan=1, role="column_header",
                              headers=[], unit="", data=source_value(raw, raw, refs)))
    offset = 1 if header else 0
    for r, row in enumerate(rows[offset:], start=offset):
        stub = f"r{r}c0"
        for c, raw in enumerate(row):
            if c == 0:
                cells.append(dict(id=stub, row=r, column=0, rowspan=1, colspan=1, role="row_header",
                                  headers=head_ids[:1], unit="", data=source_value(raw, raw, refs)))
                continue
            number = parse_quantity(raw)
            data = (quantity_value(raw, refs, basis="transcription") if number is not None
                    else source_value(raw, raw, refs))
            cells.append(dict(id=f"r{r}c{c}", row=r, column=c, rowspan=1, colspan=1, role="data",
                              headers=head_ids[c:c + 1] + [stub], unit="", data=data))
    return dict(title=title or "", row_count=len(rows), column_count=width, cells=cells, notes=[])


def rescue_whitespace_table_blocks(record_id, blocks):
    """Split transcription paragraphs around whitespace-aligned numeric tables (#137).

    No text is lost: lines before and after stay paragraphs, the title line moves
    into the table caption, and every cell keeps its exact printed text. The first
    piece keeps the original selector so existing block IDs and anchors survive."""
    out = []
    for b in blocks:
        c = b.get("content") or {}
        if b.get("kind") != "paragraph" or c.get("basis") != "transcription" or not c.get("text"):
            out.append(b)
            continue
        text = c["text"].replace("\r\n", "\n").replace("\r", "\n")
        found = detect_whitespace_tables(text)
        if not found:
            out.append(b)
            continue
        lines = text.split("\n")
        pieces, cursor = [], 0
        for start, end, title, rows in found:
            stop = start
            if title is not None:
                stop = max(k for k in range(start) if lines[k].strip() == title)
            pieces.append(("paragraph", "\n".join(lines[cursor:stop]).strip("\n")))
            pieces.append(("table", (title, rows)))
            cursor = end
        pieces.append(("paragraph", "\n".join(lines[cursor:]).strip("\n")))
        n = 0
        for kind, value in pieces:
            if kind == "paragraph" and not value.strip():
                continue
            source = dict(b["source"])
            if n:
                source["selector"] = f"{source['selector']}:ws{n}"
            n += 1
            content = (dict(c, text=value) if kind == "paragraph"
                       else _ws_table_content(value[0], value[1], b["evidence_refs"]))
            out.append(make_block(record_id=record_id, kind=kind, source=source,
                                  evidence_refs=b["evidence_refs"], quality=b["quality"], content=content))
    return out
