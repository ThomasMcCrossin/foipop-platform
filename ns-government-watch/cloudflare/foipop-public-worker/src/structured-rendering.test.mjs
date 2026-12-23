import assert from "node:assert/strict";
import { test } from "node:test";

import {
  renderChartFixture,
  renderDiagramFixture,
  renderTableFixture,
  renderVisualCropFixture
} from "./index.ts";

test("table rendering preserves raw values and labels normalization", () => {
  const html = renderTableFixture({
    asset_id: "f26e-jdh4",
    source_image_object_id: "source-table",
    table_artifact_id: "table-1",
    region_representation_id: "representation-1",
    title: "Measurements",
    table_kind: "data_table",
    page_number: 4,
    columns: [{ table_artifact_id: "table-1", column_index: 0, header_text: "Reading" }],
    rows: [{ table_artifact_id: "table-1", row_index: 0, row_role: "body", label_text: null }],
    cells: [{
      table_artifact_id: "table-1",
      row_index: 0,
      column_index: 0,
      cell_text: "1,200 mg/L",
      normalized_value: "1200",
      value_type: "number",
      is_redacted: 0,
      is_missing: 0,
      provenance_json: "{}"
    }]
  });

  assert.match(html, /<th scope="col">Reading<\/th>/);
  assert.match(html, /1,200 mg\/L/);
  assert.match(html, /Normalized: 1200/);
  assert.match(html, /\/records\/f26e-jdh4\/objects\/source-table/);
});

test("line charts use declared series and expose equivalent semantic data", () => {
  const html = renderChartFixture({
    asset_id: "f26e-jdh4",
    source_image_object_id: "source-chart",
    chart_artifact_id: "chart-1",
    region_representation_id: "representation-1",
    title: "Readings over time",
    chart_type: "line",
    page_number: 5,
    provenance_json: "{}",
    axes: [{ chart_artifact_id: "chart-1", axis_role: "y", label: "Reading", unit: "mg/L", scale_type: "linear", min_value: "0", max_value: "20" }],
    series: [{ chart_artifact_id: "chart-1", chart_series_id: "series-a", series_index: 0, label: "Station A", chart_type: "line", color: null, unit: "mg/L" }],
    datapoints: [
      { chart_artifact_id: "chart-1", chart_series_id: "series-a", datapoint_index: 0, category_label: "2026-01", x_value: null, y_value: "10", value_text: "10", value_numeric: 10, is_estimated: 0, is_redacted: 0, provenance_json: "{}" },
      { chart_artifact_id: "chart-1", chart_series_id: "series-a", datapoint_index: 1, category_label: "2026-02", x_value: null, y_value: null, value_text: null, value_numeric: null, is_estimated: 0, is_redacted: 0, provenance_json: "{}" },
      { chart_artifact_id: "chart-1", chart_series_id: "series-a", datapoint_index: 2, category_label: "2026-03", x_value: null, y_value: "12", value_text: "~12", value_numeric: 12, is_estimated: 1, is_redacted: 0, provenance_json: "{}" }
    ]
  });

  assert.match(html, /<svg class="chart-svg"/);
  assert.match(html, /Station A/);
  assert.match(html, /Equivalent semantic chart data/);
  assert.match(html, /estimated/);
  assert.equal((html.match(/<path d=/g) ?? []).length, 2, "unresolved datapoints split the rendered line");
  assert.match(html, /\/records\/f26e-jdh4\/objects\/source-chart/);
  assert.doesNotMatch(html, /chart-bars/);
});

test("non-line charts do not invent a line plot", () => {
  const html = renderChartFixture({
    asset_id: "4gkm-6586",
    source_image_object_id: null,
    chart_artifact_id: "chart-2",
    region_representation_id: "representation-2",
    title: "Categories",
    chart_type: "bar",
    page_number: 3,
    provenance_json: "{}",
    axes: [],
    series: [],
    datapoints: []
  });

  assert.doesNotMatch(html, /<svg/);
  assert.match(html, /No source-supported line plot/);
  assert.match(html, /No datapoints available/);
});

test("diagram and visual evidence preserve source-crop access", () => {
  const diagram = renderDiagramFixture({
    asset_id: "dm6g-q5cj",
    source_image_object_id: "diagram-source",
    diagram_artifact_id: "diagram-1",
    region_representation_id: "representation-3",
    title: "Organization",
    diagram_type: "org_chart",
    page_number: 2,
    nodes: [{ diagram_artifact_id: "diagram-1", label: "Director", node_key: "director", node_status: "filled", role: "director" }],
    edges: []
  });
  const visual = renderVisualCropFixture("dm6g-q5cj", {
    visual_evidence_crop_id: "crop-1",
    page_number: 2,
    crop_kind: "optimized_region",
    source_bbox_json: "[10,20,30,40]",
    source_image_object_id: "source-image",
    crop_object_id: "crop-image",
    avif_object_id: "avif-image",
    webp_object_id: null,
    alt_text: "A vehicle beside a building.",
    description: "The source photograph shows a vehicle beside a building.",
    confidence: 0.8
  });

  assert.match(diagram, /aria-label="Diagram relationships"/);
  assert.match(diagram, /objects\/diagram-source/);
  assert.match(visual, /src="\/records\/dm6g-q5cj\/objects\/avif-image"/);
  assert.match(visual, /href="\/records\/dm6g-q5cj\/objects\/source-image"/);
  assert.match(visual, /\[10,20,30,40\]/);
});
