"""Deterministic quantity grammar shared with record-artifacts/src/quantity.ts.

This parses selected visible text, not pixels and not provenance. No guessing of
locale, unit multipliers, ranges, footnotes, approximations or concealed values.
"""
import math
import re


def parse_quantity(raw, format=None):
    if not isinstance(raw, str):
        return None
    text = raw.strip().replace('\u2212', '-')
    locale = format.get('locale') if format else None
    unit = format.get('unit', '') if format else ''
    percent = format.get('percent', 'none') if format else 'none'
    if locale not in (None, 'en-CA', 'fr-CA') or percent not in ('none', 'points', 'fraction'):
        return None
    # Unit is a literal affix, never a conversion expression or inferred scale.
    if unit:
        if text.startswith(unit):
            text = text[len(unit):].strip()
        elif text.endswith(unit):
            text = text[:-len(unit)].strip()
    if percent != 'none' and text.endswith('%'):
        text = text[:-1].strip()
    if locale == 'fr-CA':
        text = text.replace('\u00a0', ' ').replace('\u202f', ' ')
        pattern = r'[+-]?(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:,[0-9]+)?'
    elif locale == 'en-CA':
        pattern = r'[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?'
    else:
        pattern = r'[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)'
    if not re.fullmatch(pattern, text):
        return None
    text = text.replace(' ', '').replace(',', '.') if locale == 'fr-CA' else text.replace(',', '')
    number = float(text)
    if percent == 'fraction':
        number /= 100
    if not math.isfinite(number) or abs(number) > 2**53 - 1:
        return None
    # Underflow must not silently turn a nonzero printed quantity into zero.
    if number == 0 and any(c in '123456789' for c in text):
        return None
    return 0.0 if number == 0 else number


def validate_quantity(data):
    if data['state'] != 'present':
        return
    val, basis = data['value'], data['basis']
    if basis in ('printed', 'source_table', 'transcription') and isinstance(val, (int, float)) and not isinstance(val, bool):
        parsed = parse_quantity(data['raw'], data.get('format'))
        if parsed is None or parsed != val:
            raise ValueError('source quantity does not match deterministic raw parse')
    elif basis in ('printed', 'source_table', 'transcription') and (not isinstance(val, str) or val != data['raw'] or data.get('format')):
        raise ValueError('source label/date must preserve raw text; numeric quantities require a deterministic parse')


def quantity_value(raw, evidence_refs, *, basis='unknown', format=None):
    """Construct one quantity; unparseable text stays visible with no number."""
    number = parse_quantity(raw, format)
    result = dict(raw=raw, value=number, state='present' if number is not None else 'unresolved',
                  basis=basis, evidence_refs=evidence_refs, estimate=None)
    if format is not None:
        result['format'] = dict(format)
    return result


def edge_direction(edge):
    # Legacy false does not distinguish unknown from an explicit undirected edge.
    return edge.get('direction', 'directed' if edge.get('directed') is True else 'unknown')
