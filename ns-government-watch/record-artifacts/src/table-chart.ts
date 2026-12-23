// Zero-JS inline SVG charts drawn from a verified table block (#137).
// Strict admissibility: a chart is drawn only when the table is a clean label
// column plus numeric columns whose every body cell is a present, parseable
// number of one shared kind. Anything else returns '' and the table stands alone.
// No <script>, no style="" attributes: colours and type come from CSS classes.
import type { Table, Cell } from './types.js';

const MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];
const SERIES_MAX = 8;
// Full month names or their standard abbreviations only ("Mar", "March", "Sept."), never "Marine".
const MONTH_NAMES = /^(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?$/i;
// Running totals, subtotals and aggregates would double count; identifiers are not measures.
const AGGREGATE_RE = /\b(?:sub-?)?totals?\b|\b(?:sum|average|avg|mean|median|change|diff|difference|variance)\b|subtotal/i;
const INDEX_RE = /\b(?:page|pages|pg|id|code|section|ext|extension|phone|tel|year|file|ref|reference)\b|#/i;

function esc(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

type Kind = 'count' | 'percent' | 'dollar';
interface Parsed { value: number; kind: Kind }

/** Parse one printed number. Footnote marks (*†‡) are tolerated; anything else rejects. */
export function parseChartNumber(raw: string): Parsed | null {
  // Inner whitespace means two printed tokens ("1034 1065"), never one number;
  // only one space after "$" or before "%" is tolerated.
  const s = raw.trim().replace(/[*†‡]+$/, '');
  const m = /^(\()?([-+])?(\$)? ?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)? ?(%)?(\))?$/.exec(s);
  if (!m) return null;
  if (Boolean(m[1]) !== Boolean(m[7])) return null;
  if (m[3] && m[6]) return null;
  let value = Number(m[4]!.replace(/,/g, '') + (m[5] || ''));
  if (!Number.isFinite(value)) return null;
  if (m[1] || m[2] === '-') value = -value;
  return { value, kind: m[6] ? 'percent' : m[3] ? 'dollar' : 'count' };
}

function isTemporal(labels: string[]): boolean {
  const month = labels.every(l => MONTH_NAMES.test(l.trim()));
  const year = labels.every(l => /^(?:19|20)\d{2}(?:[-/](?:\d{2}|\d{4}))?$/.test(l.trim()));
  const quarter = labels.every(l => /^(?:Q[1-4][\s-]*(?:19|20)\d{2}|(?:19|20)\d{2}[\s-]*Q[1-4])$/i.test(l.trim()));
  return month || year || quarter;
}

function cellText(c: Cell | undefined): string {
  if (!c || c.data.state !== 'present') return '';
  return String(c.data.raw || c.data.value || '').trim();
}

export interface ChartPlan {
  type: 'line' | 'bar';
  title: string;
  categories: string[];
  series: { label: string; values: number[] }[];
  kind: Kind;
}

/** Decide whether a table is chart-admissible; returns null on any doubt. */
export function planTableChart(t: Table): ChartPlan | null {
  if (t.column_count < 2 || t.row_count < 4) return null;
  if (t.cells.some(c => c.rowspan !== 1 || c.colspan !== 1)) return null;
  const grid: (Cell | undefined)[][] = Array.from({ length: t.row_count }, () => Array(t.column_count));
  for (const c of t.cells) grid[c.row]![c.column] = c;
  const header = grid[0]!;
  if (!header.every(c => c && c.role === 'column_header')) return null;
  const body = grid.slice(1);
  if (body.some(r => r.some(c => !c || c.role === 'column_header'))) return null;
  const categories = body.map(r => cellText(r[0]));
  if (categories.some(l => !l || l.length > 40 || parseChartNumber(l) && !/^(?:19|20)\d{2}$/.test(l))) return null;
  if (new Set(categories).size !== categories.length) return null;
  // Totals rows would dwarf the series and double count; never chart them.
  if (categories.some(l => AGGREGATE_RE.test(l))) return null;
  const seriesCount = t.column_count - 1;
  const series: ChartPlan['series'] = [];
  let kind: Kind | null = null;
  let units: string | null = null;
  for (let col = 1; col <= seriesCount; col++) {
    const label = cellText(header[col]);
    if (!label || AGGREGATE_RE.test(label) || INDEX_RE.test(label)) return null;
    const values: number[] = [];
    for (const r of body) {
      const c = r[col]!;
      if (c.data.state !== 'present' || c.data.basis === 'estimated') return null;
      // One series, one unit: mixed cell units or quantity formats are never co-plotted.
      const unit = `${c.unit}|${c.data.format?.unit ?? ''}|${c.data.format?.percent ?? ''}`;
      if (units === null) units = unit; else if (unit !== units) return null;
      const p = parseChartNumber(String(c.data.raw || c.data.value || ''));
      if (!p) return null;
      if (kind && p.kind !== kind) return null;
      kind = p.kind;
      values.push(p.value);
    }
    series.push({ label, values });
  }
  if (!kind) return null;
  const title = t.title || 'Table';
  if (isTemporal(categories) && body.length >= 4 && body.length <= 60 && seriesCount <= SERIES_MAX) {
    return { type: 'line', title, categories, series, kind };
  }
  if (seriesCount === 1 && body.length >= 3 && body.length <= 15 && series[0]!.values.every(v => v >= 0) && series[0]!.values.some(v => v > 0)) {
    return { type: 'bar', title, categories, series, kind };
  }
  return null;
}

function niceTicks(lo: number, hi: number, target = 5): number[] {
  if (hi === lo) hi = lo + 1;
  const raw = (hi - lo) / target;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => raw <= s)!;
  const ticks: number[] = [];
  const last = () => ticks[ticks.length - 1]!;
  for (let v = Math.floor(lo / step) * step; v <= hi + step * 1e-9; v += step) ticks.push(Number(v.toPrecision(12)));
  if (last() < hi) ticks.push(Number((last() + step).toPrecision(12)));
  return ticks;
}

function fmt(v: number, kind: Kind): string {
  const s = Math.abs(v) >= 1000 ? v.toLocaleString('en-CA', { maximumFractionDigits: 2 }) : String(Number(v.toPrecision(6)));
  return kind === 'percent' ? `${s}%` : kind === 'dollar' ? `$${s}` : s;
}

function shortLabel(l: string): string { return l.length > 18 ? `${l.slice(0, 17)}…` : l; }

// Worst-case glyph advance in viewBox units: narrow containers scale text up to 18px
// (record-artifact.css), so margins and nudges are sized for that, not for 11px.
const CHAR = 10.5, LINE_GAP = 20;
const textWidth = (t: string) => Math.ceil(t.length * CHAR);

function lineChart(p: ChartPlan, id: string): string {
  const W = 640, H = 300, T = 14, B = 40;
  const all0 = p.series.flatMap(s => s.values);
  const L = Math.min(150, Math.max(52, 10 + Math.max(...niceTicks(Math.min(0, ...all0), Math.max(...all0)).map(t => textWidth(fmt(t, p.kind))))));
  const R = Math.min(200, Math.max(64, 10 + Math.max(...p.series.map(s => textWidth(shortLabel(s.label))))));
  const all = p.series.flatMap(s => s.values);
  const lo = Math.min(0, ...all), hi = Math.max(...all);
  const ticks = niceTicks(lo, hi);
  const y0 = ticks[0]!, y1 = ticks[ticks.length - 1]!;
  const n = p.categories.length;
  const x = (i: number) => L + (n === 1 ? 0 : (i * (W - L - R)) / (n - 1));
  const y = (v: number) => T + (H - T - B) * (1 - (v - y0) / (y1 - y0));
  const grid = ticks.map(t => `<line class="tc-grid" x1="${L}" x2="${W - R}" y1="${y(t).toFixed(1)}" y2="${y(t).toFixed(1)}"/><text class="tc-tick" x="${L - 6}" y="${(y(t) + 4).toFixed(1)}" text-anchor="end">${esc(fmt(t, p.kind))}</text>`).join('');
  const ticksText = p.categories.map(c => shortLabel(c.length > 3 && MONTHS.includes(c.slice(0, 3).toLowerCase()) ? c.slice(0, 3) : c));
  const span = n > 1 ? (W - L - R) / (n - 1) : W;
  const every = Math.max(1, Math.ceil(n / 12), Math.ceil((Math.max(...ticksText.map(textWidth)) + 8) / span));
  const xl = p.categories.map((c, i) => (i % every === 0) ? `<text class="tc-tick" x="${x(i).toFixed(1)}" y="${H - B + 10}" dominant-baseline="hanging" text-anchor="middle">${esc(ticksText[i]!)}</text>` : '').join('');
  // Direct labels at each line's end, nudged apart so they never overlap.
  const ends = p.series.map((s, i) => ({ i, y: y(s.values[n - 1]!) })).sort((a, b) => a.y - b.y);
  for (let k = 1; k < ends.length; k++) if (ends[k]!.y - ends[k - 1]!.y < LINE_GAP) ends[k]!.y = ends[k - 1]!.y + LINE_GAP;
  // Keep the stack inside the plot: lift it if the lowest label falls past the axis.
  const over = ends.length ? ends[ends.length - 1]!.y - (H - B) : 0;
  if (over > 0) for (const e of ends) e.y = Math.max(T, e.y - over);
  const labelY = new Map(ends.map(e => [e.i, e.y]));
  const lines = p.series.map((s, i) => {
    const pts = s.values.map((v, k) => `${x(k).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
    const dots = s.values.map((v, k) => `<circle class="tc-dot" cx="${x(k).toFixed(1)}" cy="${y(v).toFixed(1)}" r="2.6"><title>${esc(`${s.label}, ${p.categories[k]!}: ${fmt(v, p.kind)}`)}</title></circle>`).join('');
    return `<g class="tc-s${i}"><polyline class="tc-line" points="${pts}"/>${dots}<text class="tc-label" x="${W - R + 6}" y="${(labelY.get(i)! + 4).toFixed(1)}">${esc(shortLabel(s.label))}</text></g>`;
  }).join('');
  return svg(p, id, W, H, `${grid}<line class="tc-axis" x1="${L}" x2="${W - R}" y1="${y(y0).toFixed(1)}" y2="${y(y0).toFixed(1)}"/>${xl}${lines}`);
}

function barChart(p: ChartPlan, id: string): string {
  const s = p.series[0]!;
  const n = p.categories.length;
  const ticks = niceTicks(0, Math.max(...s.values), 4);
  const W = 640, T = 8, row = 30, H = T + n * row + 30;
  const L = Math.min(220, Math.max(80, 12 + Math.max(...p.categories.map(c => textWidth(shortLabel(c))))));
  const R = Math.min(160, Math.max(72, 10 + Math.max(...s.values.map(v => textWidth(fmt(v, p.kind))))));
  const max = ticks[ticks.length - 1]!;
  const x = (v: number) => L + ((W - L - R) * v) / max;
  const grid = ticks.map(t => `<line class="tc-grid" x1="${x(t).toFixed(1)}" x2="${x(t).toFixed(1)}" y1="${T}" y2="${T + n * row}"/><text class="tc-tick" x="${x(t).toFixed(1)}" y="${T + n * row + 20}" text-anchor="middle">${esc(fmt(t, p.kind))}</text>`).join('');
  const bars = s.values.map((v, i) => {
    const yy = T + i * row;
    return `<text class="tc-tick tc-cat" x="${L - 8}" y="${yy + row / 2 + 4}" text-anchor="end">${esc(shortLabel(p.categories[i]!))}</text>` +
      `<rect class="tc-bar" x="${L}" y="${yy + 4}" width="${Math.max(0, x(v) - L).toFixed(1)}" height="${row - 8}" rx="2"><title>${esc(`${p.categories[i]!}: ${fmt(v, p.kind)}`)}</title></rect>` +
      `<text class="tc-value" x="${(x(v) + 5).toFixed(1)}" y="${yy + row / 2 + 4}">${esc(fmt(v, p.kind))}</text>`;
  }).join('');
  return svg(p, id, W, H, `${grid}<g class="tc-s0">${bars}</g>`);
}

function svg(p: ChartPlan, id: string, W: number, H: number, inner: string): string {
  const desc = p.type === 'line'
    ? `Line chart of ${p.series.map(s => s.label).join(', ')} across ${p.categories[0]!} to ${p.categories[p.categories.length - 1]!}. Exact values are in the table below.`
    : `Bar chart of ${p.series[0]!.label} for ${p.categories.length} categories. Exact values are in the table below.`;
  return `<svg class="tc-svg tc-${p.type}" viewBox="0 0 ${W} ${H}" role="img" aria-labelledby="${id}-t ${id}-d" focusable="false" xmlns="http://www.w3.org/2000/svg"><title id="${id}-t">${esc(p.title)}</title><desc id="${id}-d">${esc(desc)}</desc>${inner}</svg>`;
}

/** Figure markup for an admissible table, or '' when the table must stand alone. */
export function renderTableChart(t: Table, id: string): string {
  const p = planTableChart(t);
  if (!p) return '';
  const body = p.type === 'line' ? lineChart(p, `${id}-chart`) : barChart(p, `${id}-chart`);
  return `<figure class="table-chart">${body}<figcaption class="ui">Chart drawn from the table below — check the original PDF before quoting.</figcaption></figure>`;
}
