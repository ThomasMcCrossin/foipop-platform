import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderChartFixture } from './index.ts';

function chart(provenance_json, flags = {}) {
  return {asset_id: 'synthetic', source_image_object_id: null, chart_artifact_id: 'chart',
    region_representation_id: null, title: 'Synthetic basis', chart_type: 'bar', page_number: 1,
    provenance_json: '{}', axes: [], series: [], datapoints: [
      {chart_artifact_id: 'chart', chart_series_id: null, datapoint_index: 0,
       category_label: 'Label', x_value: null, y_value: '15', value_text: '15', value_numeric: 15,
       is_estimated: 0, is_redacted: 0, provenance_json, ...flags}]};
}

test('numeric plus not-estimated is unknown, never implicitly printed', () => {
  for (const provenance of [null, '{}', 'null', '[]', 'invalid', '{"value_basis":"invented"}']) {
    const html = renderChartFixture(chart(provenance));
    assert.match(html, /<td>unknown<\/td>/);
    assert.doesNotMatch(html, /<td>printed<\/td>/);
  }
});

test('only explicit provenance labels printed or source-table numbers', () => {
  for (const basis of ['printed', 'source_table', 'estimated']) {
    const html = renderChartFixture(chart(JSON.stringify({value_basis: basis})));
    assert.match(html, new RegExp(`<td>${basis}</td>`));
  }
});

test('redacted, missing and estimated flags override printed provenance', () => {
  for (const [flags, basis] of [[{is_redacted: 1}, 'redacted'], [{is_estimated: 1}, 'estimated'], [{value_numeric: null}, 'unresolved']]) {
    const html = renderChartFixture(chart('{"value_basis":"printed"}', flags));
    assert.match(html, new RegExp(`<td>${basis}</td>`));
    assert.doesNotMatch(html, /<td>printed<\/td>/);
  }
});
