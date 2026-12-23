import { compile, type TopLevelSpec } from 'vega-lite';
import { View, parse, loader } from 'vega';
import { Worker } from 'node:worker_threads';
import type { ElkNode } from 'elkjs';
import type { Chart, Diagram, Axis, TableDataset } from './types.js';
import { escape, safeSVG } from './svg.js';
import { validateChart, validateDiagram } from './validate.js';
import { plottedValue, edgeDirection, plottableDecimal, summableDecimal, totalRows } from './quantity.js';

export function chartHold(c: Chart): string|null {
  if (!['line', 'scatter', 'bar'].includes(c.chart_type)) return 'This chart has not been redrawn yet. The available values are below.';
  if (c.stack !== 'none') return 'Stacking needs source verification. The available values are below.';
  if (c.y_axis.scale === 'category' || c.y_axis.scale === 'time' || [c.x_axis, c.y_axis].some(a => a.scale === 'unknown' || a.domain === null)) return 'The chart axes or scale ranges are unresolved. The available values are below.';
  if (c.chart_type === 'bar' && c.x_axis.scale !== 'category') return 'Bar widths still need to be checked against the source. The available values are below.';
  if (c.chart_type === 'bar' && c.series.length !== 1) return 'Grouped bars still need to be checked against the source. The available values are below.';
  if (c.chart_type === 'bar' && (c.y_axis.scale === 'log' || c.y_axis.domain![0] !== 0)) return 'The bar baseline needs source verification. The available values are below.';
  if (c.series.reduce((n, s) => n + s.points.length, 0) > 10_000) return 'This chart exceeds the drawing limit. All available values are below.';
  if (c.series.some(s => s.points.some(p => p.x.basis === 'estimated' || p.y.basis === 'estimated'))) return 'The estimated values and their ranges are listed below. They have not been plotted.';
  return null;
}
function encoding(a: Axis, field: string) {
  const type = a.scale === 'category' ? 'nominal' : a.scale === 'time' ? 'temporal' : 'quantitative';
  const scale = a.scale === 'category' ? {domain: a.domain!, reverse: a.reverse} : {type: a.scale === 'time' ? 'utc' : a.scale, domain: a.domain!, reverse: a.reverse, zero: false, nice: false};
  return {field, type, title: a.label + (a.unit ? ` (${a.unit})` : ''), scale, ...(a.scale === 'category' ? {sort: a.domain} : {})};
}
/** Neutral source data only. No model Vega specs, transforms, expressions or URLs. */
export function chartSpec(c: Chart): TopLevelSpec {
  validateChart(c);
  const hold = chartHold(c); if (hold) throw new Error(hold);
  let rows: {x: unknown; y: unknown; series: string; segment: string; order: number}[] = [];
  for (const [seriesIndex, series] of c.series.entries()) {
    let gap = 0;
    series.points.forEach((p, i) => {
      const x = plottedValue(p.x), y = plottedValue(p.y);
      if (x === null || y === null) { gap++; return; }
      rows.push({x, y, series: series.label + ' (Series ' + (seriesIndex + 1) + ')', segment: seriesIndex + ':' + gap, order: i});
    });
  }
  // Explicit per-series segments avoid connecting over redacted/missing values.
  // Scatter uses point marks only; numeric x is never a category index.
  return {
    width: 640, height: 320, background: '#ffffff', data: {values: rows},
    mark: c.chart_type === 'scatter' ? {type: 'point', filled: true, size: 55} : c.chart_type === 'line' ? {type: 'line', point: true} : {type: 'bar'},
    encoding: {
      x: encoding(c.x_axis, 'x'), y: {...encoding(c.y_axis, 'y'), stack: null},
      ...(c.chart_type === 'bar' ? {y2: {datum: c.y_axis.domain![0]}} : {}),
      color: {field: 'series', type: 'nominal', title: 'Series'},
      ...(c.chart_type === 'line' ? {detail: {field: 'segment'}, order: {field: 'order', type: 'quantitative'}} : {}),
      ...(c.chart_type === 'scatter' ? {shape: {field: 'series', type: 'nominal'}} : {})
    },
    config: {font: 'sans-serif', axis: {labelLimit: 0, titleLimit: 0}, legend: {labelLimit: 0}}
  } as TopLevelSpec;
}
export async function chartSVG(c: Chart, id: string): Promise<string> {
  const spec = compile(chartSpec(c)).spec;
  const deny = loader();
  deny.load = async () => { throw new Error('external data loading forbidden'); };
  deny.sanitize = async () => { throw new Error('external URL forbidden'); };
  const view = new View(parse(spec), {renderer: 'none', loader: deny});
  try {
    const svg = await view.toSVG();
    // Vega's root styling/namespace are constant library output, not source data.
    const cleaned = svg.replace(' xmlns:xlink="http://www.w3.org/1999/xlink"', '').replace(' style="background-color: white;"', '').replace(' style="pointer-events: none;"', '');
    return safeSVG(cleaned, id);
  } finally { view.finalize(); }
}
/** Dataset-backed plots may only use the A predicate (`plottableDecimal`): a
 * verified, present cell whose exact decimal re-derives from its raw string.
 * Returns canonical decimal strings, never JS numbers; a null keeps a gap so a
 * line can never bridge a not-verified cell. In a series that mixes ordinary and printed
 * total rows, the total is a gap too (`summableDecimal`): it is not one more value of the
 * column. A series drawn only from total rows (totals by year) plots them (review-merged
 * P2-4). Unknown cell IDs are refused. */
export function datasetPlotValues(dataset: TableDataset, cellIds: string[]): (string | null)[] {
  const byId = new Map(dataset.cells.map(c => [c.id, c]));
  const cells = cellIds.map(id => {
    const cell = byId.get(id);
    if (!cell) throw new Error('plotted cell is not in the dataset: ' + id);
    return cell;
  });
  const totals = totalRows(dataset);
  const onlyTotals = cells.length > 0 && cells.every(c => totals.has(c.row));
  return cells.map(cell => onlyTotals ? plottableDecimal(cell) : summableDecimal(dataset, cell));
}

/** Hold message when a dataset carries nothing verified to draw. Never a fallback plot. */
export function datasetChartHold(dataset: TableDataset): string | null {
  if (!dataset.cells.some(c => plottableDecimal(c) !== null))
    return 'No verified value is available to draw. The readings are listed below.';
  return null;
}

function layout(graph: ElkNode): Promise<ElkNode> {
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL('./elk-worker.js', import.meta.url), {workerData: graph, resourceLimits: {maxOldGenerationSizeMb: 128}});
    const timer = setTimeout(() => { void worker.terminate(); reject(new Error('diagram layout timeout')); }, 10_000);
    worker.once('message', result => { clearTimeout(timer); void worker.terminate(); result.error ? reject(new Error(result.error)) : resolve(result); });
    worker.once('error', error => { clearTimeout(timer); void worker.terminate(); reject(error); });
    worker.once('exit', code => { clearTimeout(timer); if (code !== 0) reject(new Error('diagram worker exited')); });
  });
}
export function diagramHold(c: Diagram): string|null {
  if (c.spatial) return 'The positions in this diagram need a source image. The available nodes and connections are below.';
  if (c.nodes.length > 200 || c.edges.length > 400) return 'This diagram exceeds the drawing limit. All available nodes and connections are below.';
  if (!c.nodes.length) return 'Diagram nodes are unresolved.';
  return null;
}
export async function diagramSVG(c: Diagram, id: string): Promise<string> {
  validateDiagram(c);
  const hold = diagramHold(c); if (hold) throw new Error(hold);
  const labels = new Map(c.nodes.map(n => [n.id, n.label.state === 'redacted' ? '[Redacted]' : n.label.raw]));
  const lines = new Map([...labels].map(([id, label]) => [id, label.match(/[\s\S]{1,28}/gu) || ['']]));
  const edges = c.edges.filter(e => e.state === 'verified' && edgeDirection(e) !== 'unknown');
  const graph = await layout({id: 'root', layoutOptions: {'elk.algorithm': 'layered', 'elk.direction': 'DOWN', 'elk.randomSeed': '42'},
    children: c.nodes.map(n => ({id: n.id, width: 250, height: 24 + 18 * lines.get(n.id)!.length})),
    edges: edges.map(e => ({id: e.id, sources: [e.source], targets: [e.target]}))});
  const width = graph.width!, height = graph.height!;
  if (!Number.isFinite(width) || !Number.isFinite(height) || width > 100_000 || height > 100_000) throw new Error('diagram dimensions exceed drawing limit');
  const parts = [`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="Diagram. Complete nodes and connections follow."><defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M0 0L10 5L0 10Z" fill="currentColor"/></marker></defs>`];
  for (const e of graph.edges || []) for (const section of e.sections || []) {
    const evidence = edges.find(edge => edge.id === e.id)!;
    const points = [section.startPoint, ...(section.bendPoints || []), section.endPoint];
    if (points.some(p => !Number.isFinite(p.x) || !Number.isFinite(p.y))) throw new Error('nonfinite diagram coordinate');
    const direction = edgeDirection(evidence);
    parts.push(`<polyline points="${points.map(p => `${p.x},${p.y}`).join(' ')}" fill="none" stroke="currentColor" stroke-width="2"${direction === 'bidirectional' ? ' marker-start="url(#arrow)"' : ''}${direction === 'directed' || direction === 'bidirectional' ? ' marker-end="url(#arrow)"' : ''}/>`);
  }
  for (const n of graph.children || []) {
    parts.push(`<g transform="translate(${n.x},${n.y})"><rect width="${n.width}" height="${n.height}" fill="none" stroke="currentColor"/><text x="8" y="20" fill="currentColor" font-family="sans-serif" font-size="14">${lines.get(n.id)!.map((line, i) => `<tspan x="8" dy="${i ? 18 : 0}">${escape(line)}</tspan>`).join('')}</text></g>`);
  }
  parts.push('</svg>');
  return safeSVG(parts.join(''), id);
}
