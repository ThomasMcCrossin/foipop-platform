import notices from '../public-notices.json' with { type: 'json' };

const table = notices as Record<string, string>;
const hostCopy = new Set(Object.values(table));

/** Shared host copy. Exact host notices in historical artifacts pass through;
 * unknown tokens or extractor prose never reach a reader. */
export function warningText(code: string): string {
  return Object.hasOwn(table, code) ? table[code]! : hostCopy.has(code) ? code : table.extraction_limit_unclassified!;
}
