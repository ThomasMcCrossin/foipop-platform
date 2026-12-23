import { DOMParser, XMLSerializer } from '@xmldom/xmldom';

const tags = new Set(['svg', 'g', 'defs', 'clipPath', 'rect', 'path', 'line', 'polyline', 'polygon', 'circle', 'ellipse', 'text', 'tspan', 'title', 'desc', 'marker']);
const attrs = new Set(['xmlns', 'width', 'height', 'viewBox', 'version', 'class', 'id', 'role', 'aria-label', 'aria-roledescription', 'aria-hidden', 'aria-labelledby', 'aria-describedby', 'x', 'y', 'x1', 'x2', 'y1', 'y2', 'dx', 'dy', 'cx', 'cy', 'r', 'rx', 'ry', 'd', 'points', 'transform', 'fill', 'fill-opacity', 'fill-rule', 'stroke', 'stroke-width', 'stroke-opacity', 'stroke-dasharray', 'stroke-dashoffset', 'stroke-linecap', 'stroke-linejoin', 'stroke-miterlimit', 'opacity', 'font-family', 'font-size', 'font-weight', 'font-style', 'text-anchor', 'dominant-baseline', 'clip-path', 'marker-start', 'marker-end', 'markerWidth', 'markerHeight', 'refX', 'refY', 'orient', 'markerUnits', 'preserveAspectRatio', 'pointer-events', 'display']);

/** Defence in depth for application-generated SVG only. Never accepts model SVG. */
export function safeSVG(svg: string, prefix: string): string {
  if (!/^b-[0-9a-f]{32}$/.test(prefix)) throw new Error('SVG prefix must be a block ID');
  if (/<!DOCTYPE|<!ENTITY|<\?/i.test(svg)) throw new Error('SVG declarations forbidden');
  const doc = new DOMParser({onError: (level, message) => { throw new Error(`SVG ${level}: ${message}`); }}).parseFromString(svg, 'image/svg+xml');
  if (doc.documentElement?.tagName !== 'svg') throw new Error('expected SVG');
  const ids = new Map<string, string>();
  const elements = Array.from(doc.getElementsByTagName('*'));
  for (const el of elements) {
    if (!tags.has(el.tagName)) throw new Error('unsafe SVG element ' + el.tagName);
    for (const a of Array.from(el.attributes)) {
      if (!attrs.has(a.name)) throw new Error('unsafe SVG attribute ' + a.name);
      if (a.name === 'display' && a.value !== 'none') throw new Error('SVG display');
      if (a.name === 'pointer-events' && !['none', 'all'].includes(a.value)) throw new Error('SVG pointer events');
      if (a.name === 'xmlns' && a.value !== 'http://www.w3.org/2000/svg') throw new Error('SVG namespace');
      if (a.name === 'id') {
        if (!/^[A-Za-z][A-Za-z0-9_.:-]*$/.test(a.value) || ids.has(a.value)) throw new Error('duplicate/invalid SVG ID');
        ids.set(a.value, `${prefix}-${a.value}`);
      }
      if (['fill', 'stroke', 'clip-path', 'marker-start', 'marker-end'].includes(a.name) && /url\(/i.test(a.value) && !/^url\(#[A-Za-z][A-Za-z0-9_.:-]*\)$/.test(a.value)) throw new Error('external SVG URL');
      if (['fill', 'stroke'].includes(a.name) && !/^(?:none|currentColor|transparent|[a-z]+|#[0-9a-fA-F]{3,8}|rgb\([0-9.,% ]+\)|url\(#[A-Za-z][A-Za-z0-9_.:-]*\))$/.test(a.value)) throw new Error('unsafe SVG paint');
    }
  }
  for (const el of elements) for (const a of Array.from(el.attributes)) {
    if (a.name === 'id') el.setAttribute(a.name, ids.get(a.value)!);
    else if (['clip-path', 'marker-start', 'marker-end', 'fill', 'stroke'].includes(a.name) && a.value.startsWith('url(')) {
      const target = ids.get(a.value.slice(5, -1));
      if (!target) throw new Error('SVG fragment missing'); el.setAttribute(a.name, `url(#${target})`);
    } else if (['aria-labelledby', 'aria-describedby'].includes(a.name)) {
      el.setAttribute(a.name, a.value.split(/\s+/).map(id => { const mapped = ids.get(id); if (!mapped) throw new Error('SVG aria reference missing'); return mapped; }).join(' '));
    }
  }
  return new XMLSerializer().serializeToString(doc);
}
export function escape(text: unknown): string {
  return String(text).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]!));
}
