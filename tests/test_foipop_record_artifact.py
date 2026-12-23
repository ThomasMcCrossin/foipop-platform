"""Synthetic source-bound projections only. No canonical database or model calls."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "ns-government-watch" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import foipop_record_artifact as artifact
sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
from foipop_safety_fixtures import context as synthetic_context

QUALITY = dict(status="candidate", public_warning=["Synthetic fixture. Not a government record."], ocr_quality="unverified", confidence_bucket="unknown")
SOURCE = dict(pdf_sha256="a" * 64, page_number=1, region_id="synthetic-region", selector="visible-paragraph", bbox=[0, 0, 1, 1])


def value(raw, number=None, **kw):
    return artifact.source_value(raw, raw if number is None else number, ["e-source"], **kw)


def block(kind, content, selector):
    return artifact.make_block(record_id="fixture-record", kind=kind, content=content,
        source={**SOURCE, "selector": selector}, evidence_refs=["e-" + selector], quality=QUALITY)


def seal(blocks, **kwargs):
    return artifact.assemble_record(record_id="fixture-record", official_source_url="https://example.org/source",
        official_pdf_url="https://example.org/original.pdf", quality=QUALITY, blocks=blocks,
        provenance_ref="/records/fixture-record/provenance.json", **kwargs)


def fixture_record():
    def cell(id, row, column, data, **kwargs):
        return dict(id=id, row=row, column=column, data=data, rowspan=1, colspan=1,
                    role="data", headers=[], unit="", **kwargs)
    # Multi-level column headers and a row span; explicit missing != zero.
    cells = [
        dict(id="group", row=0, column=0, data=value("Synthetic totals"), rowspan=1, colspan=2, role="column_header", headers=[], unit=""),
        dict(id="period", row=1, column=0, data=value("Period"), rowspan=1, colspan=1, role="column_header", headers=["group"], unit=""),
        dict(id="amount", row=1, column=1, data=value("Amount"), rowspan=1, colspan=1, role="column_header", headers=["group"], unit="CAD"),
        dict(id="label", row=2, column=0, data=value("Fixture"), rowspan=2, colspan=1, role="row_header", headers=["period"], unit=""),
        dict(id="zero", row=2, column=1, data=value("0.00", 0), rowspan=1, colspan=1, role="data", headers=["amount", "label"], unit="CAD"),
        dict(id="missing", row=3, column=1, data=artifact.source_value("", None, ["e-source"], state="missing", basis="unresolved"), rowspan=1, colspan=1, role="data", headers=["amount", "label"], unit="CAD")]
    axis = lambda label, domain: dict(label=label, unit="", scale="linear", domain=domain, reverse=False)
    points = [dict(id="one", x=value("1", 1, basis="printed"), y=value("2", 2, basis="printed")),
              dict(id="gap", x=value("4", 4, basis="printed"), y=artifact.source_value("", None, ["e-source"], state="redacted", basis="redacted")),
              dict(id="last", x=value("100", 100, basis="printed"), y=value("8", 8, basis="printed"))]
    return seal([
        block("heading", dict(text="Synthetic reader fixture", basis="transcription", level=2), "heading"),
        block("paragraph", dict(text='Literal source <script>alert("never execute")</script> & exact  spacing.\nSecond line.', basis="transcription"), "paragraph"),
        block("table", dict(title="Synthetic table", row_count=4, column_count=2, cells=cells, notes=[dict(text="Printed fixture note.", basis="transcription")]), "table"),
        block("chart", dict(title="Synthetic scatter", chart_type="scatter", x_axis=axis("Numeric x", [0, 100]), y_axis=axis("Value", [0, 10]), stack="none", series=[dict(id="series-1", label="Observed", points=points)], notes=[]), "scatter"),
        block("diagram", dict(description="Two synthetic nodes. One verified connector and one unresolved connection.", description_basis="inference", spatial=False,
            nodes=[dict(id="start", label=value("Start")), dict(id="end", label=value("End"))],
            edges=[dict(id="connector", source="start", target="end", label="Source arrow", directed=True, evidence_refs=["e-source"], state="verified"),
                   dict(id="ambiguous", source="end", target="start", label="Unclear connector", directed=False, evidence_refs=["e-source"], state="unresolved")]), "diagram"),
        block("redaction", dict(state="redacted"), "mask"),
        block("unresolved", dict(reason="Source structure is incomplete.", visible_text="Tail find marker: last-visible-fixture-text"), "tail")])


def reseal(a):
    a["artifact_version"] = artifact._digest({k: v for k, v in a.items() if k != "artifact_version"})
    return a


def test_stable_source_anchor_and_version():
    a = fixture_record()
    b = copy.deepcopy(a)
    b["blocks"][1]["content"]["text"] = "Corrected source-supported reading."
    b = reseal(b)
    artifact.validate_artifact(b)
    assert a["blocks"][1]["id"] == b["blocks"][1]["id"]
    assert a["artifact_version"] != b["artifact_version"]
    assert fixture_record() == a
    b["blocks"][1]["source"]["page_number"] = 2
    with pytest.raises(ValueError, match="identity"):
        artifact.validate_artifact(reseal(b))


def test_complete_text_and_shells():
    a = fixture_record()
    text = artifact.artifact_text(a)
    assert "last-visible-fixture-text" in text and "0.00" in text
    assert "[missing]" in text and "[Redacted]" in text and "[Generated description]" in text
    assert all(artifact.block_text(b) in text for b in a["blocks"])
    shell = artifact.assemble_record(record_id="no-source", official_source_url=None, official_pdf_url=None,
        quality=QUALITY, blocks=[], provenance_ref=None)
    assert artifact.artifact_text(shell).startswith("no-source")


@pytest.mark.parametrize("url", ["javascript:alert(1)", "//evil.test", "https://user:pass@example.org", "https://example.org/?token=private", "https://example.org/\nfoo", "https://example.org\\evil"])
def test_official_url_rejection(url):
    a = fixture_record(); a["official_pdf_url"] = url
    with pytest.raises(ValueError): artifact.validate_artifact(reseal(a))


@pytest.mark.parametrize("url", ["//evil.test/a", "/a/../private", "/a/%2e%2e/private", "/foo?token=x", "data:image/svg+xml,test"])
def test_local_url_rejection(url):
    with pytest.raises(ValueError): artifact.safe_url(url, local=True)


@pytest.mark.parametrize("private", ["/home/operator/attempt.json", "~/private/input", "C:/private/input", "runs/raw-attempt", '{"raw":"response"}', "prompt words here", "https://private.example/attempt"])
def test_build_inputs_reject_private_paths_and_raw_text(private):
    with pytest.raises(ValueError, match="schema"):
        seal([], build_inputs={"input": private})


def test_table_grid_and_headers_are_not_invented():
    a = fixture_record()
    table = a["blocks"][2]["content"]
    table["cells"][-1]["row"] = 2
    with pytest.raises(ValueError, match="overlapping"): artifact.validate_artifact(reseal(a))
    a = fixture_record(); a["blocks"][2]["content"]["cells"].pop()
    with pytest.raises(ValueError, match="incomplete"): artifact.validate_artifact(reseal(a))
    a = fixture_record(); a["blocks"][2]["content"]["cells"][-1]["headers"] = ["unknown"]
    with pytest.raises(ValueError, match="header"): artifact.validate_artifact(reseal(a))


def test_redaction_and_estimate_constraints():
    a = fixture_record(); v = a["blocks"][3]["content"]["series"][0]["points"][1]["y"]
    v["raw"] = "concealed"
    with pytest.raises(ValueError, match="redacted"): artifact.validate_artifact(reseal(a))
    a = fixture_record(); v = a["blocks"][3]["content"]["series"][0]["points"][0]["y"]
    v["basis"] = "estimated"
    with pytest.raises(ValueError, match="estimate"): artifact.validate_artifact(reseal(a))
    v["estimate"] = dict(lower=1, upper=3, precision="±1", calibration_refs=["e-ticks"])
    artifact.validate_artifact(reseal(a))
    assert "Estimated" in artifact.artifact_text(a)


def test_json_unknown_executable_fields_and_nonfinite():
    for field in ("expr", "html", "svg", "url", "foreignObject", "hidden_text"):
        a = fixture_record(); a["blocks"][3]["content"][field] = "malicious"
        with pytest.raises(ValueError, match="schema"): artifact.validate_artifact(reseal(a))
    with pytest.raises(ValueError): artifact._digest(float("nan"))


def test_semantic_adapter_keeps_candidate_quality_and_requires_stable_selectors():
    p = dict(kind="text", blocks=[dict(block_type="paragraph", text="exact  source"), dict(block_type="heading", text="Heading", heading_level=2)])
    kw = dict(record_id="fixture-record", source=SOURCE, evidence_refs=["e-source"], quality=QUALITY)
    with pytest.raises(ValueError, match="selector"): artifact.adapt_semantic_payload(p, **kw)
    blocks = artifact.adapt_semantic_payload(p, text_selectors=["span-1", "span-2"], **kw)
    assert blocks[0]["content"]["text"] == "exact  source"
    assert blocks[0]["quality"]["status"] == "candidate"
    p["redactions"] = [dict(path="blocks.0.text", marker="redacted")]
    blocks = artifact.adapt_semantic_payload(p, text_selectors=["span-1", "span-2"], **kw)
    assert "exact" not in json.dumps(blocks)
    assert blocks[0]["kind"] == "unresolved"


def test_incomplete_semantic_table_retained_as_unresolved():
    p = dict(kind="table", columns=[dict(column_id="a", label="A"), dict(column_id="b", label="B")], rows=[dict(row_id="row1", cells=[dict(column_id="a", value="Visible")])])
    blocks = artifact.adapt_semantic_payload(p, record_id="fixture-record", source=SOURCE, evidence_refs=["e-source"], quality=QUALITY)
    assert blocks[0]["kind"] == "unresolved" and "Visible" in blocks[0]["content"]["visible_text"]


def public_provenance():
    sources = [("e-source", SOURCE)] + [(b["evidence_refs"][0], b["source"]) for b in fixture_record()["blocks"]]
    return dict(schema="foipop.public-provenance/v1", record_id="fixture-record", evidence=[
        dict(id=id, asset_id="fixture-record", source=source, input_sha256="b" * 64, source_image_sha256="c" * 64,
             model_run_id=None, prompt_version=None, tool=dict(name="fixture", version="1"), quality=QUALITY, visibility="visible")
        for id, source in sources])


def test_public_provenance_allowlist_and_membership():
    p = public_provenance()
    root = fixture_record()
    artifact.validate_public_provenance(p, root, seal_context=synthetic_context(root, p))
    p["evidence"][0]["local_path"] = "/private/source"
    with pytest.raises(ValueError, match="schema"): artifact.validate_public_provenance(p)
    p = public_provenance(); p["evidence"][0]["id"] = "another"
    with pytest.raises(ValueError, match="unbound"): artifact.validate_public_provenance(p, fixture_record())
    p = public_provenance(); a = fixture_record(); a["blocks"][0]["quality"]["status"] = "validated"
    with pytest.raises(ValueError, match="upgraded"): artifact.validate_public_provenance(p, reseal(a))


def test_typed_table_adapter_masks_and_retains_incomplete_candidates():
    kw = dict(record_id="fixture-record", source=SOURCE, evidence_refs=["e-source"], quality=QUALITY)
    table = dict(table_artifact_id="t", asset_id="fixture-record", page_number=1, title="Stored table", row_count=2, column_count=1)
    rows = [dict(table_artifact_id="t", row_index=0, row_role="header"), dict(table_artifact_id="t", row_index=1, row_role="body")]
    cells = [dict(table_artifact_id="t", table_cell_id="h", row_index=0, column_index=0, cell_text="Amount"),
             dict(table_artifact_id="t", table_cell_id="r", row_index=1, column_index=0, source_text="must not leak", normalized_value="leak-7731", is_redacted=1)]
    b = artifact.adapt_typed_table(table, rows, cells, **kw)
    a = seal([b]); assert b["kind"] == "table"
    assert "must not leak" not in json.dumps(a) and "leak-7731" not in json.dumps(a)
    assert b["quality"]["status"] == "candidate"
    assert b["content"]["cells"][1]["headers"] == ["cell-0"]
    b = artifact.adapt_typed_table(table, rows, [], **kw)
    assert b["kind"] == "unresolved" and "Stored table" in b["content"]["visible_text"]
    cells[0]["table_artifact_id"] = "other"
    with pytest.raises(ValueError, match="another artifact"):
        artifact.adapt_typed_table(table, rows, cells, **kw)


def test_residuals_are_accounted_without_changing_candidate_quality():
    a = fixture_record()
    reasons = [r["reason"] for r in a["residuals"]]
    assert "Some table cells are unresolved." in reasons
    assert "Some diagram connections are unresolved." in reasons
    assert "Source structure is incomplete." in reasons
    assert all(b["quality"]["status"] == "candidate" for b in a["blocks"])


def test_invalid_time_and_category_domains():
    a = fixture_record(); c = a["blocks"][3]["content"]
    c["x_axis"]["scale"] = "time"; c["x_axis"]["domain"] = ["2024-02-30", "2024-03-31"]
    with pytest.raises(ValueError): artifact.validate_artifact(reseal(a))
    c["x_axis"]["scale"] = "category"; c["x_axis"]["domain"] = ["one"]
    with pytest.raises(ValueError, match="category domain"): artifact.validate_artifact(reseal(a))


def test_node_renderer_complete_and_safe():
    if not (artifact.PACKAGE / "dist" / "cli.js").is_file():
        pytest.skip("npm ci && npm run build enables cross-language renderer gate")
    a = fixture_record()
    outputs = artifact.render_record(a, stylesheet_url="/records/fixture-record/objects/" + "f" * 64)
    html = outputs["html"]
    assert html.count("<article ") == 1 and "<script>" not in html
    assert "&lt;script&gt;" in html and "last-visible-fixture-text" in html
    assert 'colspan="2"' in html and 'rowspan="2"' in html
    assert '<svg' in html and 'headers="' in html
    assert "page-navigation" not in html
    assert json.loads(outputs["json"]) == a
    assert artifact.render_record(a, stylesheet_url="/records/fixture-record/objects/" + "f" * 64) == outputs


if __name__ == "__main__":
    target = artifact.PACKAGE / "fixtures"
    target.mkdir(exist_ok=True)
    (target / "record.json").write_text(artifact.canonical_json(fixture_record()) + "\n")
    (target / "provenance.json").write_text(artifact.canonical_json(public_provenance()) + "\n")
