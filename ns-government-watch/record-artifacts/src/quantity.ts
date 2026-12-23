import type { Value, QuantityFormat, DiagramEdge, DatasetCell, TableDataset } from './types.js';

/** Same bounded grammar as scripts/foipop_quantity.py. Never guesses a locale. */
export function parseQuantity(raw: string, format?: QuantityFormat): number|null {
  let text = raw.trim().replace(/\u2212/g, '-');
  const locale = format?.locale, unit = format?.unit || '', percent = format?.percent || 'none';
  if (locale !== undefined && locale !== 'en-CA' && locale !== 'fr-CA') return null;
  if (!['none', 'points', 'fraction'].includes(percent)) return null;
  if (unit) {
    if (text.startsWith(unit)) text = text.slice(unit.length).trim();
    else if (text.endsWith(unit)) text = text.slice(0, -unit.length).trim();
  }
  if (percent !== 'none' && text.endsWith('%')) text = text.slice(0, -1).trim();
  let pattern: RegExp;
  if (locale === 'fr-CA') {
    text = text.replace(/[\u00a0\u202f]/g, ' ');
    pattern = /^[+-]?(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:,[0-9]+)?$/;
  } else if (locale === 'en-CA') pattern = /^[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?$/;
  else pattern = /^[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)$/;
  if (!pattern.test(text)) return null;
  text = locale === 'fr-CA' ? text.replace(/ /g, '').replace(',', '.') : text.replace(/,/g, '');
  const number = Number(text) / (percent === 'fraction' ? 100 : 1);
  if (!Number.isFinite(number) || Math.abs(number) > Number.MAX_SAFE_INTEGER || (number === 0 && /[1-9]/.test(text))) return null;
  return number === 0 ? 0 : number;
}

export function validateQuantity(v: Value): void {
  if (v.state !== 'present') return;
  if (['printed', 'source_table', 'transcription'].includes(v.basis) && typeof v.value === 'number') {
    const parsed = parseQuantity(v.raw, v.format);
    if (parsed === null || parsed !== v.value) throw new Error('source quantity does not match deterministic raw parse');
  } else if (['printed', 'source_table', 'transcription'].includes(v.basis) && (typeof v.value !== 'string' || v.value !== v.raw || v.format)) {
    throw new Error('source label/date must preserve raw text; numeric quantities require a deterministic parse');
  }
}

export function quantityValue(raw: string, evidence_refs: string[], basis: Value['basis'] = 'unknown', format?: QuantityFormat): Value {
  const value = parseQuantity(raw, format);
  return {raw, value, state: value === null ? 'unresolved' : 'present', basis, evidence_refs, estimate: null, ...(format ? {format} : {})};
}

/** Both the accessible table and plot consume this quantity, never separate data. */
export function plottedValue(v: Value): Value['value'] {
  validateQuantity(v);
  return v.state === 'present' && v.basis !== 'unknown' ? v.value : null;
}

export function edgeDirection(edge: DiagramEdge): 'directed'|'undirected'|'bidirectional'|'unknown' {
  return edge.direction ?? (edge.directed === true ? 'directed' : 'unknown');
}
export function edgeSymbol(edge: DiagramEdge): string {
  return {directed: '→', undirected: '—', bidirectional: '↔', unknown: '? (direction unknown)'}[edgeDirection(edge)];
}

/** Exact-decimal parse for table datasets: same grammar as parseQuantity, but
 * returns a canonical decimal string (sign, no grouping, printed fraction digits
 * kept) instead of a binary float. Mirrors foipop_record_artifact.parse_decimal. */
export function parseDecimal(raw: string, format?: QuantityFormat): string|null {
  if (typeof raw !== 'string') return null;
  let text = raw.trim().replace(/\u2212/g, '-');
  const locale = format?.locale, unit = format?.unit || '', percent = format?.percent || 'none';
  if (locale !== undefined && locale !== 'en-CA' && locale !== 'fr-CA') return null;
  if (!['none', 'points', 'fraction'].includes(percent)) return null;
  if (unit) {
    if (text.startsWith(unit)) text = text.slice(unit.length).trim();
    else if (text.endsWith(unit)) text = text.slice(0, -unit.length).trim();
  }
  if (percent !== 'none' && text.endsWith('%')) text = text.slice(0, -1).trim();
  let pattern: RegExp;
  if (locale === 'fr-CA') {
    text = text.replace(/[\u00a0\u202f]/g, ' ');
    pattern = /^[+-]?(?:[0-9]+|[0-9]{1,3}(?: [0-9]{3})+)(?:,[0-9]+)?$/;
  } else if (locale === 'en-CA') pattern = /^[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?$/;
  else pattern = /^[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)$/;
  if (!pattern.test(text)) return null;
  text = locale === 'fr-CA' ? text.replace(/ /g, '').replace(',', '.') : text.replace(/,/g, '');
  let negative = false;
  if (text[0] === '+' || text[0] === '-') { negative = text[0] === '-'; text = text.slice(1); }
  let [whole = '', frac = ''] = text.split('.');
  if (percent === 'fraction') {
    const digits = whole + frac, point = whole.length - 2;
    if (point <= 0) { whole = '0'; frac = '0'.repeat(-point) + digits; }
    else { whole = digits.slice(0, point); frac = digits.slice(point); }
  }
  whole = whole.replace(/^0+/, '') || '0';
  let out = frac ? whole + '.' + frac : whole;
  if (negative && /[1-9]/.test(out)) out = '-' + out;
  return out.length > 64 ? null : out;
}

/** The only plotting predicate: a verified, present cell whose exact decimal
 * re-derives from its raw string. Returns the decimal string, else null. */
export function plottableDecimal(cell: DatasetCell): string|null {
  if (cell.verification !== 'verified' || cell.state !== 'present' || cell.value === null) return null;
  return parseDecimal(cell.raw, cell.format) === cell.value ? cell.value : null;
}

/** Printed total/subtotal words (same patterns as foipop_record_artifact.TOTAL_WORD etc.). */
export const TOTAL_WORD =
  /^\W*(?:grand\s+|sub[- ]?)?totals?\s*(?:$|[:\-\u2013(]|for\b)|\b(?:grand\s+|sub[- ]?)?totals?\W*$|^\W*sum\W*$/i;
export const SUBTOTAL_WORD = /\bsub[- ]?totals?\b/i;
/** Rows the dataset marks as printed totals or subtotals (`row_kinds`). */
export function totalRows(dataset: TableDataset): Set<number> {
  return new Set((dataset.row_kinds ?? []).map(k => k.row));
}
/** The only aggregation predicate: `plottableDecimal` outside printed total rows, so a
 * printed subtotal or total is never counted again on top of the rows it sums. */
export function summableDecimal(dataset: TableDataset, cell: DatasetCell): string|null {
  return totalRows(dataset).has(cell.row) ? null : plottableDecimal(cell);
}

/** Throws unless every plotted cell ID names a plottable (verified) cell. */
export function assertPlottedVerified(dataset: TableDataset, cellIds: string[]): string[] {
  const byId = new Map(dataset.cells.map(c => [c.id, c]));
  return cellIds.map(id => {
    const cell = byId.get(id), v = cell ? plottableDecimal(cell) : null;
    if (v === null) throw new Error('plotted value is not a verified exact decimal: ' + id);
    return v;
  });
}
