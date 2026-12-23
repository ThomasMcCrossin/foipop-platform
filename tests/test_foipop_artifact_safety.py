"""Synthetic sealing regressions. Never imports corpus text or canonical data."""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ns-government-watch/scripts"))
import foipop_record_artifact as artifact

FIXTURES = Path(__file__).parent / "fixtures"
sys.path.insert(0, str(FIXTURES))
from foipop_safety_fixtures import context, shared_cases
from foipop_approval_fixture import approve_fixture

SHARED = artifact.PACKAGE / "fixtures/sealing-cases.json"
CASES = json.loads(SHARED.read_text())


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["name"])
def test_shared_sealing_contract(case):
    args = (case["provenance"], case["artifact"])
    kw = dict(seal_context=case["seal_context"])
    if case["error"]:
        with pytest.raises(ValueError, match=case["error"]):
            artifact.validate_public_provenance(*args, **kw)
    else:
        artifact.validate_public_provenance(*args, **kw)


@pytest.fixture(autouse=True)
def any_host_disk(monkeypatch):
    """Fixture exports are tiny; do not require the production free-disk floor of the test host."""
    import foipop_compact_projection as compact

    monkeypatch.setattr(compact, "MIN_FREE_BYTES", 0)


def test_shared_fixtures_reproducible():
    assert shared_cases() == CASES


def test_redaction_only_paragraph_cannot_be_sealed():
    quality = dict(status="candidate", public_warning=[], ocr_quality="unverified", confidence_bucket="unknown")
    source = dict(pdf_sha256="a" * 64, page_number=1, region_id="synthetic-region", selector="synthetic-mask")
    block = artifact.make_block(record_id="fixture-record", kind="paragraph", source=source,
        evidence_refs=["e-mask"], quality=quality,
        content=dict(text="SYNTHETIC_MASKED_PAYLOAD", basis="transcription"))
    root = artifact.assemble_record(record_id="fixture-record", official_source_url="https://example.org/catalog",
        official_pdf_url="https://example.org/source.pdf", quality=quality, blocks=[block],
        provenance_ref="/records/fixture-record/provenance.json")
    sidecar = dict(schema="foipop.public-provenance/v1", record_id="fixture-record", evidence=[dict(
        id="e-mask", asset_id="fixture-record", source=source, input_sha256="b" * 64, source_image_sha256=None,
        model_run_id=None, prompt_version=None, tool=dict(name="fixture", version="1"),
        quality=quality, visibility="redaction")])
    # Before the fix this assertion fails: unsafe prose passes and is searchable.
    assert "SYNTHETIC_MASKED_PAYLOAD" in artifact.artifact_text(root)
    with pytest.raises(ValueError, match="visible evidence"):
        artifact.validate_public_provenance(sidecar, root)


def compact_input(directory, case):
    import foipop_compact_projection as compact
    directory.mkdir()
    c = copy.deepcopy(case)
    entry = dict(record_id=c["artifact"]["record_id"], metadata={})
    for field, value in [("root", c["artifact"]), ("provenance", c["provenance"]), ("seal_context", c["seal_context"])]:
        if value is None:
            continue
        path = directory / (field + ".json")
        path.write_bytes(compact.encoded(value))
        entry[field + "_path"] = path.name
        entry[field + "_sha256"] = compact.file_digest(path)
    manifest = directory / "manifest.json"
    manifest.write_bytes(compact.encoded(dict(schema=compact.INPUT_SCHEMA, input_generation_sha256="a" * 64,
        expected_record_ids=[entry["record_id"]], records=[entry])))
    return manifest


@pytest.mark.parametrize("name", ["redaction-only-paragraph-text", "foreign-evidence-asset_id",
    "foreign-source-pdf_sha256", "foreign-source-page_number", "foreign-child-evidence",
    "foreign-text-with-local-citation", "foreign-value-with-local-citation", "image-no-receipt",
    "missing-context", "lost-evidence-warning", "quality-upgrade-confidence_bucket"])
def test_compact_export_fails_before_unsafe_render_or_search(tmp_path, monkeypatch, name):
    import foipop_compact_projection as compact
    c = next(c for c in CASES if c["name"] == name)
    source = compact_input(tmp_path / "input", c)
    def no_render(*args, **kwargs):
        pytest.fail("unsafe artifact reached the renderer")
    monkeypatch.setattr(artifact, "render_record", no_render)
    output = tmp_path / "output"
    with pytest.raises(ValueError, match=c["error"]):
        compact.build_compact_projection(SimpleNamespace(record_artifact_manifest=source, output_dir=output,
            site_base_url="https://example.org"))
    assert not (output / "release-manifest.json").exists()
    for file in (output / "d1_jsonl").glob("*.jsonl"):
        assert file.read_bytes() == b""
    for file in (output / "r2_objects").rglob("*"):
        if file.is_file():
            assert b"SYNTHETIC_MASKED_PAYLOAD" not in file.read_bytes()
            assert b"SYNTHETIC_OTHER_RECORD" not in file.read_bytes()


@pytest.mark.parametrize("name,redaction", [("visible-paragraph", "unknown"), ("safe-redacted-value", "present"), ("inherited-limitations", "unknown")])
def test_real_sealed_export_preserves_facets_and_keeps_context_private(tmp_path, name, redaction):
    import foipop_compact_projection as compact
    c = next(c for c in CASES if c["name"] == name)
    source = compact_input(tmp_path / "input", c)
    output = tmp_path / "output"
    result = compact.build_compact_projection(SimpleNamespace(record_artifact_manifest=source, output_dir=output,
        site_base_url="https://example.org", **approve_fixture(source)))
    assert result["record_count"] == 1
    facets = {(r["facet"], r["value"]) for r in compact.jsonl(output / "d1_jsonl/record_facets.jsonl")}
    assert ("redaction_presence", redaction) in facets
    if name == "inherited-limitations":
        assert {("public_warning", "uncertain_span"), ("ocr_quality", "weak_ocr"), ("confidence_bucket", "low")} <= facets
        assert ("confidence_bucket", "high") not in facets
    for file in (output / "r2_objects").rglob("*"):
        if file.is_file():
            assert b"foipop.seal-context" not in file.read_bytes()
    assert compact.verify_projection(output)["verification_status"] == "verified"


def test_facets_include_selected_mask_and_no_contradictory_none():
    import foipop_compact_projection as compact
    c = copy.deepcopy(CASES[0])
    c["provenance"]["evidence"][0]["visibility"] = "redaction"
    c["artifact"]["quality"]["public_warning"] = ["none", "uncertain_span"]
    facets = {(r["facet"], r["value"]) for r in compact.facet_rows("fixture-record", "v1", {"organization": ""},
        c["artifact"]["quality"], c["artifact"], c["provenance"])}
    assert ("redaction_presence", "present") in facets
    assert ("public_warning", "uncertain_span") in facets
    assert ("public_warning", "none") not in facets


def test_compact_seal_context_file_hash_is_checked(tmp_path):
    import foipop_compact_projection as compact
    manifest = compact_input(tmp_path / "input", CASES[0])
    (manifest.parent / "seal_context.json").write_text("{}")
    with pytest.raises(ValueError, match="seal context hash drift"):
        compact.build_compact_projection(SimpleNamespace(record_artifact_manifest=manifest, output_dir=tmp_path / "output",
            site_base_url="https://example.org"))


def test_residual_only_root_cannot_bypass_sealing(tmp_path):
    import foipop_compact_projection as compact
    c = copy.deepcopy(CASES[0])
    c["artifact"].update(blocks=[], provenance_ref=None,
        residuals=[dict(block_id=None, reason="SYNTHETIC_OTHER_RECORD_TEXT", evidence_refs=[])])
    c["artifact"]["artifact_version"] = artifact._digest({k: v for k, v in c["artifact"].items() if k != "artifact_version"})
    manifest = compact_input(tmp_path / "input", c)
    batch = compact.json_file(manifest)
    for key in ("provenance_path", "provenance_sha256", "seal_context_path", "seal_context_sha256"):
        batch["records"][0].pop(key)
    manifest.write_bytes(compact.encoded(batch))
    with pytest.raises(ValueError, match="nonempty record requires"):
        compact.build_compact_projection(SimpleNamespace(record_artifact_manifest=manifest, output_dir=tmp_path / "output",
            site_base_url="https://example.org"))
