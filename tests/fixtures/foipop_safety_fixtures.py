"""Invented selections for validator tests, NEVER a production receipt issuer.

Only synthetic fixtures may derive a trusted context from an output. Production
must resolve ownership and accept visible readings/masks independently first.
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "ns-government-watch/scripts"))
import foipop_record_artifact as a

Q = dict(status="candidate", public_warning=[], ocr_quality="unverified", confidence_bucket="unknown")
S = dict(pdf_sha256="a" * 64, page_number=1, region_id="synthetic-region", selector="synthetic-span", bbox=[0, 0, 1, 1])


def context(root, provenance, *, masks=False):
    sources = {(e["asset_id"], e["source"]["pdf_sha256"], e["source"]["page_number"]): dict(
        asset_id=e["asset_id"], pdf_sha256=e["source"]["pdf_sha256"], page_number=e["source"]["page_number"],
        source_image_sha256=e["source_image_sha256"]) for e in provenance["evidence"]}
    blocks = []
    for b in root["blocks"]:
        receipt = None
        if masks and b["kind"] == "image":
            c = b["content"]
            receipt = dict(method="raster-mask/v1", source_image_sha256=c["source_image_sha256"],
                output_sha256=c["sha256"], bbox=c["bbox"], mask_revision_sha256="d" * 64)
        blocks.append(dict(id=b["id"], sha256=a.selected_block_digest(b), mask_receipt=receipt))
    return dict(schema="foipop.seal-context/v1", record_id=root["record_id"], sources=list(sources.values()),
        evidence=[dict(id=e["id"], sha256=a._digest(e)) for e in provenance["evidence"]],
        blocks=blocks, record_sha256=a.selected_record_digest(root))


def evidence(id="e-source", source=S, visibility="visible"):
    return dict(id=id, asset_id="fixture-record", source=copy.deepcopy(source), input_sha256="b" * 64,
        source_image_sha256="c" * 64, model_run_id=None, prompt_version=None,
        tool=dict(name="synthetic-fixture", version="1"), quality=copy.deepcopy(Q), visibility=visibility)


def value(raw="SYNTHETIC_VISIBLE", state="present", refs=None):
    return a.source_value(raw, raw if state == "present" else None, refs or ["e-source"], state=state,
        basis="transcription" if state == "present" else "redacted" if state == "redacted" else "unresolved")


def reseal(root):
    root["artifact_version"] = a._digest({k: v for k, v in root.items() if k != "artifact_version"})


def case(name, kind="paragraph", content=None):
    b = a.make_block(record_id="fixture-record", source=S, kind=kind, evidence_refs=["e-source"], quality=Q,
        content=content if content is not None else dict(text="SYNTHETIC_VISIBLE", basis="transcription"))
    root = dict(schema=a.SCHEMA, record_id="fixture-record", official_source_url="https://example.org/catalog",
        official_pdf_url="https://example.org/source.pdf", provenance_ref="/records/fixture-record/provenance.json",
        quality=copy.deepcopy(Q), blocks=[b], aliases={}, residuals=[], build_inputs={"fixture": "synthetic-v1"})
    reseal(root)
    p = dict(schema="foipop.public-provenance/v1", record_id=root["record_id"], evidence=[evidence()])
    return dict(name=name, artifact=root, provenance=p, seal_context=context(root, p), error=None)


def shared_cases():
    cases = [case("visible-paragraph")]
    text = "SYNTHETIC_MASKED_PAYLOAD"
    t = lambda: dict(text=text, basis="transcription")
    image = dict(src="/records/fixture-record/objects/" + "e" * 64, sha256="e" * 64, mime="image/png",
        width=16, height=16, bbox=[0, 0, 1, 1], source_image_sha256="c" * 64,
        justification=text, alt=text, description=t(), encoding="PNG", mask_applied=True)
    axis = dict(label=text, unit=text, scale="category", domain=[text], reverse=False)
    table = dict(title=text, row_count=1, column_count=1, notes=[t()], cells=[dict(id="cell", row=0, column=0,
        rowspan=1, colspan=1, role="data", headers=[], unit=text, data=value(text))])
    chart = dict(title=text, chart_type="unknown", x_axis=copy.deepcopy(axis), y_axis=copy.deepcopy(axis), stack="none",
        series=[dict(id="series", label=text, points=[])], notes=[t()])
    diagram = dict(description=text, description_basis="inference", spatial=False,
        nodes=[dict(id="node", label=value(text))], edges=[dict(id="edge", source="node", target="node",
        label=text, directed=False, state="unresolved", evidence_refs=["e-source"])])
    # Isolate each factual leaf: no earlier forbidden title/label can hide a gap.
    contents = {"paragraph": t(), "heading": {**t(), "level": 2}, "list": dict(ordered=False, items=[t()]),
        "form": dict(fields=[dict(label=text, value=value(text))], body=t()),
        "email": dict(fields=[dict(label=text, value=value(text))], body=t()),
        "table": table, "chart": chart, "diagram": diagram, "image": image,
        "unresolved": dict(reason="Typed table structure needs source verification.", visible_text=text)}

    def leaves(v, path=()):
        if isinstance(v, dict):
            for k, child in v.items():
                yield from leaves(child, (*path, k))
        elif isinstance(v, list):
            for i, child in enumerate(v):
                yield from leaves(child, (*path, i))
        elif v == text:
            yield path

    def isolate(v, target, path=()):
        if isinstance(v, dict):
            if "raw" in v and "state" in v:
                # A present Value's raw/value are inseparable. Other values can
                # be empty redaction markers while testing a title/unit/caption.
                return copy.deepcopy(v) if target[:len(path)] == path else value("", state="redacted")
            return {k: isolate(child, target, (*path, k)) for k, child in v.items()}
        if isinstance(v, list):
            return [isolate(child, target, (*path, i)) for i, child in enumerate(v)]
        if v == text and path != target and path != ("justification",):
            return ""
        return v

    for kind, content in contents.items():
        paths = list(leaves(content))
        for path in paths:
            isolated = isolate(content, path)
            x = case("redaction-only-" + kind + "-" + "-".join(map(str, path)), kind, isolated)
            x["provenance"]["evidence"][0]["visibility"] = "redaction"
            x["error"] = "visible evidence"
            cases.append(x)
    x = case("unresolved-visibility"); x["provenance"]["evidence"][0]["visibility"] = "unresolved"; x["error"] = "visible evidence"; cases.append(x)
    x = case("explicit-text-mask-ref")
    x["artifact"]["blocks"][0]["content"]["evidence_refs"] = ["e-mask"]
    x["provenance"]["evidence"].append(evidence("e-mask", visibility="redaction"))
    x["error"] = "visible evidence"; cases.append(x)
    x = case("unresolved-raw-text", "form", dict(fields=[dict(label="", value=value(text, state="unresolved"))], body=dict(text="", basis="transcription")))
    x["provenance"]["evidence"][0]["visibility"] = "redaction"; x["error"] = "visible evidence"; cases.append(x)
    x = case("present-value", "form", dict(fields=[dict(label="", value=value(text))], body=dict(text="", basis="transcription")))
    x["provenance"]["evidence"][0]["visibility"] = "redaction"; x["error"] = "visible evidence"; cases.append(x)
    x = case("safe-redaction-marker", "redaction", dict(state="redacted")); x["provenance"]["evidence"][0]["visibility"] = "redaction"
    x["seal_context"] = context(x["artifact"], x["provenance"]); cases.append(x)
    x = case("safe-redacted-value", "form", dict(fields=[dict(label="", value=value("", state="redacted"))], body=dict(text="", basis="transcription")))
    x["provenance"]["evidence"][0]["visibility"] = "redaction"; x["seal_context"] = context(x["artifact"], x["provenance"]); cases.append(x)
    x = case("safe-mask-residual", "unresolved", dict(reason="Redaction locations need source verification.", visible_text=""))
    x["provenance"]["evidence"][0]["visibility"] = "redaction"; x["seal_context"] = context(x["artifact"], x["provenance"]); cases.append(x)
    for field, val, error in [("asset_id", "other-record", "cross-record"), ("visibility", "visible", "trusted evidence digest")]:
        x = case("foreign-evidence-" + field)
        x["provenance"]["evidence"][0][field] = val
        if field == "visibility":
            x["provenance"]["evidence"][0]["input_sha256"] = "f" * 64
        x["error"] = error; cases.append(x)
    for field, val in [("pdf_sha256", "f" * 64), ("page_number", 2)]:
        x = case("foreign-source-" + field)
        x["provenance"]["evidence"][0]["source"][field] = val
        b = x["artifact"]["blocks"][0]; b["source"][field] = val; b["id"] = a.stable_block_id("fixture-record", b["source"])
        x["error"] = "owned record source"; cases.append(x)
    for field, val in [("selector", "other-selector"), ("bbox", [0, 0, .5, .5])]:
        x = case("different-" + field); x["provenance"]["evidence"][0]["source"][field] = val
        x["error"] = "source selector"; cases.append(x)
    x = case("foreign-text-with-local-citation"); x["artifact"]["blocks"][0]["content"]["text"] = "SYNTHETIC_OTHER_RECORD_TEXT"
    x["error"] = "selected block content digest"; cases.append(x)
    x = case("missing-context"); x["seal_context"] = None; x["error"] = "trusted seal context"; cases.append(x)
    x = case("wrong-context-record"); x["seal_context"]["record_id"] = "other-record"; x["error"] = "context record mismatch"; cases.append(x)
    x = case("wrong-owner-in-context"); x["seal_context"]["sources"][0]["asset_id"] = "other-record"; x["error"] = "cross-record"; cases.append(x)
    x = case("image-no-receipt", "image", image); x["error"] = "trusted mask receipt"; cases.append(x)
    x = case("image-bound-receipt", "image", image); x["seal_context"] = context(x["artifact"], x["provenance"], masks=True); cases.append(x)
    for field, val in [("source_image_sha256", "f" * 64), ("output_sha256", "f" * 64), ("bbox", [0, 0, .5, .5])]:
        x = copy.deepcopy(cases[-1] if cases[-1]["error"] is None else next(c for c in cases if c["name"] == "image-bound-receipt"))
        x["name"] = "wrong-mask-" + field; x["seal_context"]["blocks"][0]["mask_receipt"][field] = val
        x["error"] = "trusted mask receipt"; cases.append(x)
    x = copy.deepcopy(next(c for c in cases if c["name"] == "image-bound-receipt")); x["name"] = "image-other-record-bytes"
    x["artifact"]["blocks"][0]["content"]["sha256"] = "f" * 64; x["error"] = "selected block content digest"; cases.append(x)
    for key, low, high in [("confidence_bucket", "low", "high"), ("ocr_quality", "weak_ocr", "good_ocr"), ("status", "candidate", "validated")]:
        x = case("quality-upgrade-" + key); x["provenance"]["evidence"][0]["quality"][key] = low
        x["artifact"]["blocks"][0]["quality"][key] = high; x["artifact"]["quality"][key] = high
        x["error"] = "upgraded"; cases.append(x)
    x = case("lost-evidence-warning"); x["provenance"]["evidence"][0]["quality"]["public_warning"] = ["uncertain_span"]
    x["error"] = "warning omitted"; cases.append(x)
    x = case("lost-root-warning"); x["artifact"]["blocks"][0]["quality"]["public_warning"] = ["uncertain_span"]
    x["error"] = "warning omitted"; cases.append(x)
    x = case("inherited-limitations")
    for q in [x["provenance"]["evidence"][0]["quality"], x["artifact"]["quality"], x["artifact"]["blocks"][0]["quality"]]:
        q.update(public_warning=["uncertain_span"], confidence_bucket="low", ocr_quality="weak_ocr")
    x["seal_context"] = context(x["artifact"], x["provenance"]); cases.append(x)
    x = case("foreign-residual-text"); x["artifact"]["residuals"] = [dict(block_id=None, reason="SYNTHETIC_OTHER_RECORD_TEXT", evidence_refs=["e-source"])]
    x["error"] = "selected record notices digest"; cases.append(x)
    x = case("unapproved-warning-text"); x["artifact"]["quality"]["public_warning"] = ["SYNTHETIC_OTHER_RECORD_TEXT"]
    x["error"] = "selected record notices digest"; cases.append(x)
    x = case("root-confidence-upgrade"); x["artifact"]["quality"]["confidence_bucket"] = "high"
    x["error"] = "upgraded"; cases.append(x)
    x = case("unranked-quality-upgrade"); x["provenance"]["evidence"][0]["quality"]["ocr_quality"] = "legacy-unknown-quality"
    x["artifact"]["blocks"][0]["quality"]["ocr_quality"] = "good_ocr"; x["error"] = "upgraded"; cases.append(x)
    x = case("secondary-evidence-warning"); x["provenance"]["evidence"].append(evidence("e-secondary"))
    x["provenance"]["evidence"][1]["quality"]["public_warning"] = ["uncertain_span"]
    x["artifact"]["blocks"][0]["content"]["evidence_refs"] = ["e-secondary"]
    x["error"] = "warning omitted"; cases.append(x)
    x = case("foreign-value-with-local-citation", "form", dict(fields=[dict(label="Visible label", value=value())], body=dict(text="", basis="transcription")))
    x["artifact"]["blocks"][0]["content"]["fields"][0]["value"].update(raw="SYNTHETIC_OTHER_RECORD_VALUE", value="SYNTHETIC_OTHER_RECORD_VALUE")
    x["error"] = "selected block content digest"; cases.append(x)
    x = case("foreign-child-evidence", "form", dict(fields=[dict(label="", value=value(refs=["e-other"]))], body=dict(text="", basis="transcription")))
    e = evidence("e-other"); e["asset_id"] = "other-record"; x["provenance"]["evidence"].append(e)
    x["error"] = "cross-record"; cases.append(x)
    x = case("calibration-mask", "form", dict(fields=[dict(label="", value=a.source_value("2", 2, ["e-source"], basis="estimated",
        estimate=dict(lower=1, upper=3, precision="synthetic", calibration_refs=["e-mask"])))], body=dict(text="", basis="transcription")))
    x["provenance"]["evidence"].append(evidence("e-mask", visibility="redaction")); x["error"] = "visible evidence"; cases.append(x)
    x = case("unbound-residual-mask-text"); x["provenance"]["evidence"].append(evidence("e-mask", visibility="redaction"))
    x["artifact"]["residuals"] = [dict(block_id=None, reason="SYNTHETIC_MASKED_PAYLOAD", evidence_refs=["e-mask"])]
    x["error"] = "visible evidence"; cases.append(x)
    x = case("unresolved-evidence-status-upgrade"); x["provenance"]["evidence"][0]["quality"]["status"] = "unresolved"
    x["error"] = "upgraded"; cases.append(x)
    x = case("private-tier-provenance-key"); x["provenance"]["evidence"][0]["private_observations"] = "SYNTHETIC_PRIVATE_GUESS"
    x["error"] = "provenance schema"; cases.append(x)
    x = case("private-tier-artifact-key"); x["artifact"]["private_observations"] = "SYNTHETIC_PRIVATE_GUESS"
    x["error"] = "artifact schema"; cases.append(x)
    x = copy.deepcopy(next(c for c in cases if c["name"] == "image-bound-receipt")); x["name"] = "mask-revision-required"
    del x["seal_context"]["blocks"][0]["mask_receipt"]["mask_revision_sha256"]
    x["error"] = "seal context schema"; cases.append(x)
    # Review A1: topology symbols are not evidence-bound prose. Even a locally
    # reissued synthetic context must not authorize model strings in public IDs.
    for target in ("node", "edge", "series", "point", "cell"):
        redacted = value("", state="redacted")
        if target in ("node", "edge"):
            content = dict(description="", description_basis="inference", spatial=False,
                nodes=[dict(id="n", label=redacted)], edges=[])
            if target == "edge":
                content["edges"] = [dict(id="e", source="n", target="n", label="", direction="unknown", state="unresolved", evidence_refs=["e-source"])]
            kind = "diagram"
        elif target in ("series", "point"):
            axis = dict(label="", unit="", scale="unknown", domain=None, reverse=False)
            content = dict(title="", chart_type="unknown", x_axis=axis, y_axis=axis, stack="unknown", notes=[],
                series=[dict(id="s", label="", points=[dict(id="p", x=redacted, y=redacted)])])
            kind = "chart"
        else:
            content = dict(title="", row_count=1, column_count=1, notes=[], cells=[dict(id="c", row=0, column=0,
                rowspan=1, colspan=1, role="data", headers=[], unit="", data=redacted)])
            kind = "table"
        x = case("masked-topology-" + target, kind, content)
        c = x["artifact"]["blocks"][0]["content"]
        obj = {"node": c.get("nodes", [None])[0], "edge": c.get("edges", [None])[0] if c.get("edges") else None,
               "series": c.get("series", [None])[0], "point": c["series"][0]["points"][0] if "series" in c else None,
               "cell": c.get("cells", [None])[0]}[target]
        obj["id"] = "SYNTHETIC_MASKED_PERSON_NAME"
        x["provenance"]["evidence"][0]["visibility"] = "redaction"
        x["seal_context"] = context(x["artifact"], x["provenance"])
        x["error"] = "topology handles"
        cases.append(x)
    for x in cases:
        reseal(x["artifact"])
    return cases


if __name__ == "__main__":
    target = REPO / "ns-government-watch/record-artifacts/fixtures/sealing-cases.json"
    target.write_text("[\n" + ",\n".join(json.dumps(c, ensure_ascii=False, separators=(",", ":")) for c in shared_cases()) + "\n]\n")
