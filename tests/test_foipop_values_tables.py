"""Synthetic legacy table/quantity regressions. No canonical content fixtures."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ns-government-watch/scripts'))
import foipop_record_artifact as a

KW = dict(record_id='synthetic', source=dict(pdf_sha256='a' * 64, page_number=1,
          region_id='r', selector='table'), evidence_refs=['e'],
          quality=dict(status='candidate', public_warning=['Existing warning.'],
                       ocr_quality='unknown', confidence_bucket='unknown'))


def legacy_table():
    raw_row = dict(label='SYN001', values=['Synthetic crossing', '1'], uncertain=False)
    spec = dict(kind='html_table_spec', columns=['Code', 'Name', 'Count'], rows=[raw_row])
    table = dict(table_artifact_id='t', asset_id='synthetic', page_number=1, row_count=1,
                 column_count=3, header_row_count=0, title='Synthetic inventory',
                 raw_json=json.dumps(spec), provenance_json=json.dumps(dict(
                 backfill_tool='foipop_public_representation_backfill_v0.1')))
    rows = [dict(table_artifact_id='t', table_row_id='r', row_index=0,
                 row_role='body', label_text=raw_row['label'], raw_json=json.dumps(raw_row))]
    cells = [dict(table_artifact_id='t', table_cell_id=f'c{i}', row_index=0,
                  column_index=i, source_text=v, cell_text=v, normalized_value=v,
                  raw_json=json.dumps(v)) for i, v in enumerate(raw_row['values'])]
    columns = [dict(table_artifact_id='t', table_column_id=f'h{i}', column_index=i,
                    header_text=h, unit='count' if i == 2 else '') for i, h in enumerate(spec['columns'])]
    return table, rows, cells, columns


def adapt(table, rows, cells, columns=()):
    b = a.adapt_typed_table(table, rows, cells, columns=columns, **KW)
    a.assemble_record(record_id='synthetic', official_source_url='https://example.org/source',
                     official_pdf_url='https://example.org/a.pdf', quality=KW['quality'],
                     blocks=[b], provenance_ref=None)
    return b


@pytest.mark.parametrize('raw_json', ['"literal"', 'null', '42', 'false',
                                     '{"text":"literal"}', '{}', None])
def test_every_legacy_scalar_shape_is_accepted_without_a_topology_assumption(raw_json):
    table = dict(table_artifact_id='t', row_count=1, column_count=1)
    cells = [dict(table_artifact_id='t', table_cell_id='c', row_index=0,
                  column_index=0, source_text='literal', raw_json=raw_json)]
    b = adapt(table, [], cells)
    assert b['kind'] == 'table'
    assert b['content']['cells'][0]['data']['raw'] == 'literal'
    assert b['quality']['public_warning'] == ['Existing warning.']


@pytest.mark.parametrize('raw_json', ['[]', '["literal"]', 'not-json',
    '{"unrecognized_topology":true}', '{"rowspan":"two"}', '{"headers":null}'])
def test_bad_or_unsupported_cell_shapes_fall_back_with_selected_text(raw_json):
    table = dict(table_artifact_id='t', row_count=1, column_count=1)
    cells = [dict(table_artifact_id='t', table_cell_id='c', row_index=0,
                  column_index=0, source_text='literal tail', raw_json=raw_json)]
    b = adapt(table, [], cells)
    assert b['kind'] == 'unresolved'
    assert 'literal tail' in b['content']['visible_text']
    assert 'typed_object_unverified' in b['quality']['public_warning']


def test_stub_projection_repairs_headers_units_and_accessible_associations_without_mutation():
    args = legacy_table()
    frozen = copy.deepcopy(args)
    b = adapt(*args)
    assert args == frozen
    assert b['kind'] == 'table'
    c = b['content']
    assert c['row_count'] == 2 and c['column_count'] == 3
    headers, body = c['cells'][:3], c['cells'][3:]
    assert [v['data']['raw'] for v in headers] == ['Code', 'Name', 'Count']
    assert [v['data']['raw'] for v in body] == ['SYN001', 'Synthetic crossing', '1']
    assert body[0]['role'] == 'row_header'
    assert body[1]['headers'] == [headers[1]['id'], body[0]['id']]
    assert body[1]['unit'] == '' and body[2]['unit'] == 'count'
    assert 'table_stub_column_recovered' in b['quality']['public_warning']


@pytest.mark.parametrize('change', ['producer', 'header_count', 'value', 'raw_row', 'ordinal'])
def test_count_match_alone_never_shifts_an_ambiguous_stub(change):
    table, rows, cells, columns = legacy_table()
    if change == 'producer': table['provenance_json'] = '{}'
    if change == 'header_count':
        spec = json.loads(table['raw_json']); spec['columns'].pop(); table['raw_json'] = json.dumps(spec)
    if change == 'value': cells[0]['raw_json'] = '"different"'
    if change == 'raw_row': rows[0]['raw_json'] = '{}'
    if change == 'ordinal': cells[0]['column_index'] = 2
    b = adapt(table, rows, cells, columns)
    assert b['kind'] == 'unresolved'
    assert 'SYN001' in b['content']['visible_text'] and 'Synthetic crossing' in b['content']['visible_text']
    assert 'table_columns_unresolved' in b['quality']['public_warning']


def test_header_only_is_not_a_complete_table_and_redacted_raw_never_enters_residual():
    table, rows, cells, columns = legacy_table()
    assert adapt(table, rows, [], columns)['kind'] == 'unresolved'
    cells[0]['is_redacted'] = 1
    cells[0]['raw_json'] = '{"unknown":"secret"}'
    cells[0]['source_text'] = 'secret synthetic text'
    b = adapt(table, rows, cells, columns)
    assert b['kind'] == 'unresolved'
    assert 'secret' not in json.dumps(b)
    assert '[Redacted]' in b['content']['visible_text']


def test_raw_redaction_status_overrides_visible_normalized_cell():
    table = dict(table_artifact_id='t', row_count=1, column_count=1)
    cells = [dict(table_artifact_id='t', table_cell_id='c', row_index=0,
                  column_index=0, source_text='secret', normalized_value='secret',
                  raw_json='{"text":"secret","status":"redacted"}')]
    b = adapt(table, [], cells)
    assert 'secret' not in json.dumps(b)
    assert b['content']['cells'][0]['data']['state'] == 'redacted'


def test_identity_failure_does_not_turn_into_a_content_residual():
    table, rows, cells, cols = legacy_table()
    cells[0]['table_artifact_id'] = 'another-record'
    with pytest.raises(ValueError, match='another artifact'):
        adapt(table, rows, cells, cols)


QUANTITIES = json.loads((a.PACKAGE / 'fixtures/quantities.json').read_text())


@pytest.mark.parametrize('case', QUANTITIES)
def test_quantity_parser_and_unresolved_constructor(case):
    assert a.parse_quantity(case['raw'], case.get('format')) == case['expected']
    v = a.quantity_value(case['raw'], ['e'], basis='printed', format=case.get('format'))
    assert v['raw'] == case['raw'] and v['value'] == case['expected']
    a._value(v)
    if case['expected'] is None:
        assert v['state'] == 'unresolved'
        assert 'not plotted' in a.value_text(v)
    else:
        assert v['state'] == 'present'


@pytest.mark.parametrize('basis', ['printed', 'source_table', 'transcription'])
def test_raw_number_divergence_rejected_at_artifact_and_text_boundaries(basis):
    v = a.source_value('15', 9000, ['e'], basis=basis)
    b = a.make_block(kind='form', content=dict(fields=[dict(label='Quantity', value=v)],
        body=dict(text='', basis='transcription')), **KW)
    with pytest.raises(ValueError, match='deterministic raw parse'):
        a.assemble_record(record_id='synthetic', official_source_url=None, official_pdf_url=None,
                          quality=KW['quality'], blocks=[b], provenance_ref=None)
    with pytest.raises(ValueError, match='deterministic raw parse'):
        a.block_text(b)


def test_quantity_format_normalization_and_unknown_basis_are_visible():
    v = a.quantity_value('15%', ['e'], basis='printed',
                         format=dict(locale='en-CA', unit='', percent='fraction'))
    assert a.value_text(v) == '15% [Normalized: 0.15]'
    assert a.quantity_value('15', ['e'])['basis'] == 'unknown'
    v['value'] = 15
    with pytest.raises(ValueError, match='deterministic raw parse'):
        a._value(v)


@pytest.mark.parametrize('direction,symbol', [('directed', '→'), ('undirected', '—'),
                         ('bidirectional', '↔'), ('unknown', '? (direction unknown)')])
def test_diagram_direction_enum_survives_text_and_unknown_adds_residual(direction, symbol):
    value = a.source_value('Node', 'Node', ['e'])
    c = dict(description='Synthetic connection', description_basis='inference', spatial=False,
             nodes=[dict(id='a', label=value), dict(id='b', label=value)],
             edges=[dict(id='e', source='a', target='b', label='Connection', direction=direction,
                         state='verified', evidence_refs=['e'])])
    block = a.make_block(kind='diagram', content=c, **KW)
    record = a.assemble_record(record_id='synthetic', official_source_url=None, official_pdf_url=None,
                              quality=KW['quality'], blocks=[block], provenance_ref=None)
    assert f'Node 1 {symbol} Node 2' in a.artifact_text(record)
    if direction == 'unknown':
        assert 'Some diagram connections are unresolved.' in [r['reason'] for r in record['residuals']]
    block['content']['edges'][0].pop('direction')
    block['content']['edges'][0]['directed'] = False
    assert 'direction unknown' in a.block_text(block)
    assert 'a — b' not in a.block_text(block)


def test_numeric_adapter_conflict_keeps_raw_without_publishing_wrong_number():
    table = dict(table_artifact_id='t', row_count=1, column_count=1)
    cell = dict(table_artifact_id='t', table_cell_id='c', row_index=0,
                column_index=0, source_text='15', normalized_value=9000, raw_json='"15"')
    b = adapt(table, [], [cell])
    data = b['content']['cells'][0]['data']
    assert data['raw'] == '15' and data['value'] is None and data['state'] == 'unresolved'
    assert 'value_text_mismatch' in b['quality']['public_warning']


@pytest.mark.parametrize('raw,visible', [('"literal"', 'literal'), ('15', '15'), ('false', 'false'), ('null', '')])
def test_raw_scalar_without_duplicate_source_text_is_retained(raw, visible):
    table = dict(table_artifact_id='t', row_count=1, column_count=1)
    cell = dict(table_artifact_id='t', table_cell_id='c', row_index=0, column_index=0, raw_json=raw)
    b = adapt(table, [], [cell])
    assert b['content']['cells'][0]['data']['raw'] == visible


def test_unknown_column_selector_and_cell_id_prefix_do_not_lose_visible_text():
    table = dict(table_artifact_id='t', row_count=1, column_count=1)
    cell = dict(table_artifact_id='t', table_cell_id='stub-original', row_index=0, column_index=0,
                source_text='retained tail', raw_json='{"text":"retained tail","column_id":"unmapped"}')
    b = adapt(table, [], [cell])
    assert b['kind'] == 'unresolved' and 'retained tail' in b['content']['visible_text']


# ---- Frozen WP0 table dataset contract: shared Python/TS fixtures ----
FIX = a.PACKAGE / 'fixtures'
DATASET = json.loads((FIX / 'table-dataset.json').read_text())
DATASET_CASES = json.loads((FIX / 'table-dataset-cases.json').read_text())
DECIMALS = json.loads((FIX / 'decimals.json').read_text())


def mutate(case):
    if case.get('v1_artifact'):
        record = json.loads((FIX / 'record.json').read_text())
        return next(b['content'] for b in record['blocks'] if b['kind'] == 'table')
    d = copy.deepcopy(DATASET)
    for path, value in case['set']:
        target = d
        for key in path[:-1]:
            target = target[key]
        if value == {'$delete': True}:
            del target[path[-1]]
        elif isinstance(target, list) and path[-1] == len(target):
            target.append(value)
        else:
            target[path[-1]] = value
    return a.seal_table_dataset(d) if case.get('reseal', True) else d


def test_dataset_fixture_is_valid_sealed_and_counts_coverage():
    a.validate_table_dataset(DATASET)
    assert a.seal_table_dataset(DATASET) == DATASET
    assert DATASET['coverage'] == dict(total=15, verified=11, unverified=2, residual=2)
    assert DATASET['dataset_id'] == a.dataset_id('synthetic-dataset', 'c' * 64, 3, 'native-table:0')


@pytest.mark.parametrize('case', DATASET_CASES['reject'], ids=lambda c: c['name'])
def test_dataset_contract_rejects(case):
    with pytest.raises(ValueError, match=case['error']):
        a.validate_table_dataset(mutate(case))


@pytest.mark.parametrize('case', DECIMALS, ids=lambda c: repr(c['raw']))
def test_exact_decimal_parse(case):
    assert a.parse_decimal(case['raw'], case.get('format')) == case['expected']


def _header_reference_dataset(*, data_page=20, part0_data=False):
    """A two-part dataset whose first part is the printed header of a continuation."""
    transform = dict(mediabox=[0, 0, 612, 792], cropbox=[0, 0, 612, 792], rotation=0,
                     raster_sha256=None, raster_width=None, raster_height=None)

    def cell(cid, part, row, column, role, headers=()):
        return dict(id=cid, part=part, row=row, column=column, rowspan=1, colspan=1,
                    role=role, headers=list(headers), unit='', source_bbox=None,
                    raw='', value=None, state='unresolved', basis='unresolved',
                    verification='residual', reason='candidate_reading', witnesses=[])

    cells = [cell('cell-0', 'part-0', 0, 0, 'column_header'),
             cell('cell-1', 'part-0', 0, 1, 'column_header')]
    if part0_data:
        row = 2
        data = [('part-0', 1, 0, 'cell-0'), ('part-0', 1, 1, 'cell-1'),
                ('part-1', 2, 0, 'cell-0'), ('part-1', 2, 1, 'cell-1')]
    else:
        row = 1
        data = [('part-1', 1, 0, 'cell-0'), ('part-1', 1, 1, 'cell-1')]
    for index, (part, data_row, column, header) in enumerate(data, start=len(cells)):
        cells.append(cell(f'cell-{index}', part, data_row, column, 'data', [header]))
    parts = [dict(id='part-0', pdf_sha256='c' * 64, page_number=4,
                  bbox=[0.1, 0.1, 0.9, 0.2], transform=dict(transform)),
             dict(id='part-1', pdf_sha256='c' * 64, page_number=data_page,
                  bbox=[0.1, 0.3, 0.9, 0.6], transform=dict(transform))]
    dataset = dict(schema='foipop.table-dataset/v1', dataset_id='ds-' + 'a' * 32,
                   record_id='synthetic', block_id=None, official_source_url=None,
                   official_pdf_url=None, title='Header reference', parts=parts,
                   row_count=row + 1, column_count=2, cells=cells, notes=[])
    return a.seal_table_dataset(dataset)


def test_header_reference_part_may_name_a_later_data_page():
    """A printed header inherited from an earlier page is a legal dataset part."""
    dataset = _header_reference_dataset(data_page=20)
    a.validate_table_dataset(dataset)
    assert dataset['coverage'] == dict(total=4, verified=0, unverified=0, residual=4)


def test_data_parts_still_require_consecutive_pages():
    """The header-reference gap must not weaken the dropped-page guard for data parts."""
    with pytest.raises(ValueError, match='consecutive pages'):
        a.validate_table_dataset(_header_reference_dataset(data_page=20, part0_data=True))


def _with_parts(dataset, layout):
    """Rebuild a dataset with parts ``[(page, kind)]``; kind is ``header`` or ``data``.

    A ``header`` part carries the two column-header cells, a ``data`` part one data row.
    """
    base = dataset['parts'][0]
    parts, cells, row = [], [], 0

    def cell(part, row, column, role, headers=()):
        return dict(id=f'cell-{len(cells)}', part=part, row=row, column=column, rowspan=1, colspan=1,
                    role=role, headers=list(headers), unit='', source_bbox=None, raw='', value=None,
                    state='unresolved', basis='unresolved', verification='residual',
                    reason='candidate_reading', witnesses=[])

    header_ids = []
    for index, (page, kind) in enumerate(layout):
        pid = f'part-{index}'
        parts.append({**base, 'id': pid, 'page_number': page})
        for column in range(2):
            if kind == 'header':
                cells.append(cell(pid, row, column, 'column_header'))
                header_ids.append(cells[-1]['id'])
            else:
                cells.append(cell(pid, row, column, 'data', header_ids[column:column + 1]))
        row += 1
    return a.seal_table_dataset({**dataset, 'parts': parts, 'cells': cells, 'row_count': row})


@pytest.mark.parametrize('layout, error', [
    # review-final P2-1: a header-only part that is not first let data skip pages 5-99.
    ([(3, 'data'), (4, 'header'), (100, 'data')], 'header-only part must lead'),
    # A header-only part in the middle is refused even on consecutive pages (as WP4).
    ([(3, 'data'), (4, 'header'), (5, 'data')], 'header-only part must lead'),
    ([(4, 'header'), (5, 'header'), (6, 'data')], 'header-only part must lead'),
    # review-final P2-2: a header with no data rows is not a dataset.
    ([(4, 'header')], 'no data rows'),
    # Only the step from the leading header part may skip; data after it may not.
    ([(4, 'header'), (20, 'data'), (22, 'data')], 'consecutive pages'),
    ([(4, 'header'), (3, 'data')], 'consecutive pages'),
])
def test_dataset_part_shape_matches_wp4(layout, error):
    """WP0 enforces the WP4 part rule itself (``dataset_part_shape``), in both copies."""
    with pytest.raises(ValueError, match=error):
        a.validate_table_dataset(_with_parts(_header_reference_dataset(), layout))


@pytest.mark.parametrize('layout', [
    [(4, 'header'), (228, 'data')],
    [(4, 'header'), (20, 'data'), (21, 'data')],
    [(3, 'data'), (4, 'data'), (4, 'data')],
    [(4, 'header'), (4, 'data')],
])
def test_dataset_part_shape_accepts(layout):
    a.validate_table_dataset(_with_parts(_header_reference_dataset(), layout))


def test_wp0_and_wp4_part_rules_agree():
    """The same layouts pass or fail in WP0 and in the WP4 issuer's own shape check."""
    import foipop_seal_issuer as issuer
    layouts = [[(3, 'data'), (4, 'header'), (100, 'data')], [(3, 'data'), (4, 'header'), (5, 'data')],
               [(4, 'header')], [(4, 'header'), (20, 'data'), (22, 'data')], [(4, 'header'), (3, 'data')],
               [(4, 'header'), (228, 'data')], [(4, 'header'), (20, 'data'), (21, 'data')],
               [(3, 'data'), (4, 'data')], [(4, 'header'), (4, 'data')]]
    for layout in layouts:
        dataset = _with_parts(_header_reference_dataset(), layout)
        try:
            a.validate_table_dataset(dataset)
            wp0 = True
        except ValueError:
            wp0 = False
        try:
            issuer.dataset_part_shape(dataset)
            wp4 = True
        except issuer.DatasetRejected:
            wp4 = False
        assert wp0 == wp4, layout


@pytest.mark.parametrize('case', QUANTITIES)
def test_exact_decimal_agrees_with_v1_quantity_grammar(case):
    number, exact = a.parse_quantity(case['raw'], case.get('format')), a.parse_decimal(case['raw'], case.get('format'))
    if number is not None:
        assert exact is not None and float(exact) == number


def test_plot_predicate_accepts_verified_decimals_only():
    plot = DATASET_CASES['plot']
    assert a.assert_plotted_verified(DATASET, list(plot['accept'])) == list(plot['accept'].values())
    for cid in plot['reject']:
        with pytest.raises(ValueError, match='not a verified exact decimal'):
            a.assert_plotted_verified(DATASET, ['cell-5', cid])
    assert all(isinstance(v, str) for v in a.assert_plotted_verified(DATASET, list(plot['accept'])))


def test_v1_fixtures_still_decode_unchanged_and_are_not_upgraded():
    for name in ('record.json',):
        record = json.loads((FIX / name).read_text())
        a.validate_artifact(record)
        assert record['schema'] == 'foipop.record-artifact/v1'
        assert 'verification' not in json.dumps(record)


def _total_row(raw, kind, evidence):
    """The WP0 fixture with row 4 printed as a total: label cell-12 reads ``raw``."""
    d = copy.deepcopy(DATASET)
    label = d['cells'][12]
    if raw:
        label.update(raw=raw, state='present')
        for w in label['witnesses']:
            w['read'] = raw
    cells = ['cell-12', 'cell-13'] if 'printed_label' in evidence else ['cell-13']
    d['row_kinds'] = [dict(row=4, kind=kind, evidence=evidence, cells=cells)]
    return a.seal_table_dataset(d)


@pytest.mark.parametrize('raw, kind, evidence', [
    ('', 'total', ['printed_emphasis']),
    ('Total', 'total', ['printed_label']),
    ('Eastern Total', 'total', ['printed_emphasis', 'printed_label']),
    ('Sub-total', 'subtotal', ['printed_label']),
])
def test_printed_total_rows_validate_and_leave_sums(raw, kind, evidence):
    """Gap 3: a printed total row keeps its verified value but is not summable."""
    d = _total_row(raw, kind, evidence)
    a.validate_table_dataset(d)
    amount = d['cells'][13]
    assert a.plottable_decimal(amount) == '0.125'          # still verified as printed
    assert a.summable_decimal(d, amount) is None            # never counted again in a sum
    assert a.summable_decimal(d, d['cells'][5]) == '80865.40'
    assert a.total_rows(d) == {4}


def test_total_label_says_subtotal_only_when_printed():
    with pytest.raises(ValueError, match='subtotal row needs'):
        a.validate_table_dataset(_total_row('Subtotal', 'total', ['printed_label']))


def test_a_witnessed_printed_caption_validates():
    """Gap 4: a caption is a verified printed reading on a part of the dataset."""
    d = copy.deepcopy(DATASET)
    w = lambda ancestry: dict(ancestry=ancestry, tool=dict(name='t', version='1'), read='Asset: VT 44',
                              receipt_sha256='1' * 64)
    d['caption'] = dict(text='Asset: VT 44', part='part-0', source_bbox=[0.1, 0.02, 0.5, 0.05],
                        witnesses=[w('pdf_text_layer'), w('raster_ocr')])
    a.validate_table_dataset(a.seal_table_dataset(d))
