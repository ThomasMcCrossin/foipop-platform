"""Synthetic canonical chart rows; no production readings are committed."""
import copy
import json

import pytest

from test_foipop_record_artifact import SOURCE, QUALITY, seal
import foipop_record_artifact as a

KW = dict(record_id="fixture-record", source=SOURCE, evidence_refs=["e-source"], quality=QUALITY)


def rows():
    spec = {"chart_type": "bar_chart_with_trend_line", "title": "Synthetic chart",
        "subtitle": "For illustration, not a forecast", "quality_limits": ["Synthetic limitation"],
        "notes": ["Synthetic note"], "annotations": ["Synthetic annotation"],
        "axes": {"x_axis": "Year", "y_axis": "Quantity"},
        "series": [{"name": "Observed", "categories": ["2030", "2031"], "values": [15, 23]}]}
    chart = dict(chart_artifact_id="chart", asset_id="fixture-record", page_number=1, chart_type="unknown",
        title=spec["title"], subtitle=spec["subtitle"], raw_json=json.dumps(spec),
        provenance_json=json.dumps({"backfill_tool": "foipop_public_representation_backfill_v0.1"}))
    series = [dict(chart_artifact_id="chart", chart_series_id="s", series_index=0, label="Observed", raw_json=json.dumps(spec["series"][0]))]
    points = [dict(chart_artifact_id="chart", chart_series_id="s", chart_datapoint_id=f"p{i}", datapoint_index=i,
        category_label=None, value_numeric=n, value_text=str(n), source_text=str(n), is_redacted=0, is_estimated=0,
        raw_json=json.dumps({"category_label": None, "is_estimated": False, "value": n})) for i, n in enumerate([15, 23])]
    return chart, [], series, points


def test_recovers_categories_only_from_exact_retained_series_ordinals_and_values():
    data = rows()
    before = copy.deepcopy(data)
    b = a.adapt_typed_chart(*data, **KW)
    assert data == before
    assert b["kind"] == "chart"
    c = b["content"]
    assert c["x_axis"]["label"] == "Year"
    assert [(p["x"]["value"], p["y"]["value"]) for p in c["series"][0]["points"]] == [("2030", 15), ("2031", 23)]
    assert all(p["y"]["basis"] == "unknown" for p in c["series"][0]["points"])
    text = a.artifact_text(seal([b]))
    assert "Point 1" not in text
    for note in ["For illustration, not a forecast", "Synthetic limitation", "Synthetic note", "Synthetic annotation"]:
        assert note not in text
    assert "chart_partially_transcribed" in b["quality"]["public_warning"]
    assert "Chart drawing is pending" in text


@pytest.mark.parametrize("mutation", ["ordinal", "value", "category", "series", "parent"])
def test_conflicting_category_association_stays_unresolved(mutation):
    chart, axes, series, points = rows()
    if mutation == "ordinal": points[0]["datapoint_index"] = 7
    if mutation == "value": points[0]["value_numeric"] = 999
    if mutation == "category": points[0]["category_label"] = "CONFLICT"
    if mutation == "series": series[0]["label"] = "Other"
    if mutation == "parent": chart["raw_json"] = "{}"
    b = a.adapt_typed_chart(chart, axes, series, points, **KW)
    assert b["kind"] == "chart"
    assert all(p["x"]["state"] == "unresolved" for p in b["content"]["series"][0]["points"])
    assert "chart_labels_unresolved" in b["quality"]["public_warning"]
    seal([b])


@pytest.mark.parametrize("mutation", ["record", "page", "chart", "series"])
def test_identity_failures_are_fatal(mutation):
    chart, axes, series, points = rows()
    if mutation == "record": chart["asset_id"] = "other"
    if mutation == "page": chart["page_number"] = 2
    if mutation == "chart": points[0]["chart_artifact_id"] = "other"
    if mutation == "series": points[0]["chart_series_id"] = "other"
    with pytest.raises(ValueError, match="identity|another"):
        a.adapt_typed_chart(chart, axes, series, points, **KW)


def test_redacted_and_uncalibrated_estimates_never_expose_or_plot_numeric_values():
    chart, axes, series, points = rows()
    points[0].update(is_redacted=1, source_text="SYNTHETIC_HIDDEN_TEXT", value_numeric=999)
    points[1]["is_estimated"] = 1
    b = a.adapt_typed_chart(chart, axes, series, points, **KW)
    text = a.artifact_text(seal([b]))
    assert "SYNTHETIC_HIDDEN_TEXT" not in json.dumps(b) and "999" not in json.dumps(b)
    assert "[Redacted]" in text and "not plotted" in text
    assert all(p["y"]["value"] is None for p in b["content"]["series"][0]["points"])


@pytest.mark.parametrize("raw", ["null", "17", '"string"', "[]", "invalid"])
def test_missing_points_and_legacy_shapes_retain_qualifier_residual(raw):
    chart, axes, series, _ = rows()
    chart["raw_json"] = raw
    b = a.adapt_typed_chart(chart, axes, series, [], **KW, selected_notes=[dict(
        text=chart["subtitle"], basis="transcription", evidence_refs=["e-note-span"])])
    assert b["kind"] == "unresolved"
    assert "For illustration, not a forecast" in a.artifact_text(seal([b]))


def test_axis_categories_and_subtitle_survive_two_series():
    chart, axes, series, points = rows()
    spec = json.loads(chart["raw_json"])
    categories = spec["series"][0].pop("categories")
    spec["x_axis"] = {"label": "Category", "categories": categories}
    spec["chart_type"] = "stacked_bar"
    spec["series"].append({"name": "Other", "values": [25, 37]})
    chart.update(chart_type="stacked_bar", raw_json=json.dumps(spec))
    series[0]["raw_json"] = json.dumps(spec["series"][0])
    series.append({**series[0], "chart_series_id": "s2", "series_index": 1, "label": "Other", "raw_json": json.dumps(spec["series"][1])})
    points += [{**p, "chart_series_id": "s2", "chart_datapoint_id": f"q{i}", "value_numeric": n, "source_text": str(n),
        "value_text": str(n), "raw_json": json.dumps({"value": n})} for i, (p, n) in enumerate(zip(points[:], [25, 37]))]
    b = a.adapt_typed_chart(chart, axes, series, points, **KW, selected_notes=[dict(
        text=chart["subtitle"], basis="transcription", evidence_refs=["e-note-span"])])
    assert b["kind"] == "chart"
    assert [p["x"]["raw"] for s in b["content"]["series"] for p in s["points"]] == categories * 2
    assert b["content"]["stack"] == "unknown", "do not infer stack normalization"
    assert "For illustration, not a forecast" in a.artifact_text(seal([b]))
