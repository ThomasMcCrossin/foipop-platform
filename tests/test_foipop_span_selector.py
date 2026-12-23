"""Synthetic geometry only; never a real redacted string in this suite."""
import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ns-government-watch/scripts"))
from foipop_span_selector import select_spans


def fixture():
    text = "VISIBLE ALPHA\nSYNTHETIC_CONCEALED\nVISIBLE OMEGA"
    def line(words, y):
        return dict(words=[dict(text=t, bbox=dict(x=10 + n*80, y=y, w=70, h=10)) for n, t in enumerate(words.split())])
    return dict(text=text, identity=dict(record_id="synthetic", source_id="s1", pdf_sha256="1"*64, page_number=1),
        text_ref="layer1", text_row_sha256="2"*64, image_sha256="3"*64, dimensions=[300, 300],
        geometry=[line("VISIBLE ALPHA", 20), line("SYNTHETIC_CONCEALED", 100), line("VISIBLE OMEGA", 200)],
        masks=[dict(x=0, y=90, w=250, h=30)], mask_revision="mask-v1")


def test_exact_codepoint_ranges_exclude_masked_text_and_keep_original_whitespace():
    args = fixture()
    args["text"] = args["text"].replace("VISIBLE ALPHA", "VISIBLE\tALPHA")
    out = select_spans(**args)
    assert [s["text"] for s in out["spans"]] == ["VISIBLE\tALPHA", "VISIBLE OMEGA"]
    assert out["refused"] == {"mask_intersection_with_margin": 1}
    for span in out["spans"]:
        assert span["text"] == args["text"][span["start"]:span["end"]]
    assert out["binding"]["margin_px"] == 12


@pytest.mark.parametrize("change", ["text", "identity", "image_sha256", "mask_revision", "geometry", "masks", "text_ref"])
def test_every_selection_input_changes_binding(change):
    args = fixture()
    before = select_spans(**args)["selection_sha256"]
    if change == "text": args[change] += "\nUNLOCATED"
    elif change == "identity": args[change]["record_id"] = "other"
    elif change == "geometry": args[change][0]["words"][0]["bbox"]["x"] += 1
    elif change == "masks": args[change][0]["x"] += 1
    else: args[change] += "different"
    assert select_spans(**args)["selection_sha256"] != before


@pytest.mark.parametrize("bad", [None, {}, dict(x=0,y=0,w=0,h=4), dict(x=-1,y=0,w=1,h=1),
    dict(x=0,y=0,w=400,h=1), dict(x=float("nan"),y=0,w=1,h=1), dict(x=True,y=0,w=1,h=1)])
def test_unusable_mask_geometry_refuses_whole_page(bad):
    args = fixture(); args["masks"] = [bad]
    with pytest.raises(ValueError, match="geometry"):
        select_spans(**args)


def test_touching_margin_rejects_even_without_direct_overlap():
    args = fixture(); args["masks"] = [dict(x=0,y=42,w=250,h=1)]
    assert "VISIBLE ALPHA" not in [s["text"] for s in select_spans(**args)["spans"]]


@pytest.mark.parametrize("end", ["frozen", "geometry"])
def test_repeated_text_cannot_choose_convenient_unmasked_occurrence(end):
    args = fixture()
    if end == "frozen": args["text"] += "\nVISIBLE ALPHA"
    else:
        line = copy.deepcopy(args["geometry"][0])
        for w in line["words"]: w["bbox"]["y"] = 270
        args["geometry"].append(line)
    assert "VISIBLE ALPHA" not in [s["text"] for s in select_spans(**args)["spans"]]


def test_overlapping_hidden_pdf_text_objects_are_ambiguous():
    args = fixture(); line = copy.deepcopy(args["geometry"][0])
    line["words"][0]["text"] = "OTHER"
    args["geometry"].append(line)
    assert "VISIBLE ALPHA" not in [s["text"] for s in select_spans(**args)["spans"]]


def test_no_substitution_from_geometry_for_unmatched_frozen_text():
    args = fixture(); args["geometry"][0]["words"][0]["text"] = "INJECTED"
    out = select_spans(**args)
    assert [s["text"] for s in out["spans"]] == ["VISIBLE OMEGA"]


def test_missing_word_geometry_refuses_and_no_zero_margin_override():
    args = fixture(); args["geometry"][0]["words"][0].pop("bbox")
    with pytest.raises(ValueError, match="geometry"): select_spans(**args)
    with pytest.raises(ValueError, match="input_invalid"): select_spans(**fixture(), margin=0)
