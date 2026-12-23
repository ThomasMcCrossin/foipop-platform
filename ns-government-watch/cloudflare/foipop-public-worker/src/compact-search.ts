// Compact D1 v2 is owned by the projection generator. No reader/evidence joins.
export type CompactRecord = {
  record_id: string;
  artifact_version: string;
  search_version: string;
  hit_anchor?: string | null;
  hit_layer?: string | null;
  title: string;
  request_number: string | null;
  organization: string | null;
  published_date: string | null;
  official_source_url: string | null;
  official_pdf_url: string | null;
  quality_json: string;
  record_hash: string;
  artifact_manifest_key: string;
  artifact_manifest_sha256: string;
  hit_excerpt?: string | null;
};

export class QueryError extends Error {}

// Which records a release serves. Legacy releases list every member in release_records.
// Layout releases resolve a bounded lineage (<= MAX_LINEAGE levels, see compact-integrity.ts):
// each record takes its row from the newest level that has one. A level's position is the
// position of its quoted id in the canonical lineage JSON (ids are [a-z0-9-], so a quoted id
// cannot match inside another). release_membership is keyed (record_id, release_id), so one
// record's rows are adjacent: a membership lookup is one seek, whatever the lineage depth.
export type MembershipScope = { releaseId: string; lineage: string[] | null };
export function membershipScope(ready: { state: { active_release_id: string }; layout: { lineage: string[] } | null }): MembershipScope {
  return { releaseId: ready.state.active_release_id, lineage: ready.layout?.lineage ?? null };
}
const LEVEL = `instr(?, '"' || m.release_id || '"')`;
// SQL true when the records row `r` is the version this release serves. Bindings follow the
// placeholders in order.
export function memberPredicate(scope: MembershipScope): { sql: string; bindings: string[] } {
  if (!scope.lineage) return { sql: `EXISTS (SELECT 1 FROM release_records rr WHERE rr.release_id = ?
      AND rr.record_id = r.record_id AND rr.artifact_version = r.artifact_version)`, bindings: [scope.releaseId] };
  const lineage = JSON.stringify(scope.lineage);
  return { sql: `r.artifact_version = (SELECT m.artifact_version FROM release_membership m
      WHERE m.record_id = r.record_id AND ${LEVEL} > 0 ORDER BY ${LEVEL} DESC LIMIT 1)`, bindings: [lineage, lineage] };
}
// One query per record request. `whileActive` also requires the D1 pointer to still name
// this release in the same read.
export async function memberRecord(db: D1Database, scope: MembershipScope, recordId: string, whileActive = false): Promise<CompactRecord | null> {
  const active = whileActive ? " AND EXISTS (SELECT 1 FROM public_release_state s WHERE s.state_key = 1 AND s.active_release_id = ?)" : "";
  const guard = whileActive ? [scope.releaseId] : [];
  if (!scope.lineage) return db.prepare(`SELECT r.* FROM records r JOIN release_records rr
    ON rr.record_id = r.record_id AND rr.artifact_version = r.artifact_version
    WHERE rr.release_id = ? AND r.record_id = ?${active}`).bind(scope.releaseId, recordId, ...guard).first<CompactRecord>();
  const lineage = JSON.stringify(scope.lineage);
  return db.prepare(`SELECT r.* FROM release_membership m
    JOIN records r ON r.record_id = m.record_id AND r.artifact_version = m.artifact_version
    WHERE m.record_id = ? AND ${LEVEL} > 0${active} ORDER BY ${LEVEL} DESC LIMIT 1`).bind(recordId, lineage, ...guard, lineage).first<CompactRecord>();
}

// Which of `ids` (at most 100) this release serves, in one bounded read. A chained layout
// release never removes a record, so a row at any lineage level means membership.
export async function memberIds(db: D1Database, scope: MembershipScope, ids: string[]): Promise<Set<string>> {
  const wanted = JSON.stringify([...new Set(ids)].slice(0, 100));
  const rows = scope.lineage
    ? await db.prepare(`SELECT DISTINCT m.record_id FROM release_membership m
        WHERE m.record_id IN (SELECT value FROM json_each(?)) AND ${LEVEL} > 0`).bind(wanted, JSON.stringify(scope.lineage)).all<{ record_id: string }>()
    : await db.prepare(`SELECT record_id FROM release_records
        WHERE release_id = ? AND record_id IN (SELECT value FROM json_each(?))`).bind(scope.releaseId, wanted).all<{ record_id: string }>();
  return new Set((rows.results ?? []).map((row) => row.record_id));
}

// Keep in step with normalizeLiteralQuery() in index.ts: collapse whitespace and
// ignore a matched pair of surrounding quotes, so `"moose"` and `moose` mean the
// same thing in both stores. The legacy snippet search caps at 100 characters;
// the segment index accepts 200.
export function normalizeLiteralQuery(value: string, maxLength = 200): string {
  let query = value.trim().replace(/\s+/g, " ").slice(0, maxLength);
  if (query.length >= 2 && query.startsWith("\"") && query.endsWith("\"")) {
    query = query.slice(1, -1).trim();
  }
  return query;
}

// FTS operators, column selectors, quotes and parentheses are never executable.
// Unicode words are literal AND terms; punctuation-only queries still match IDs.
export function literalFtsQuery(query: string): string | null {
  const terms = query.match(/[\p{L}\p{N}]+/gu) ?? [];
  if (terms.length > 32) throw new QueryError("too_many_search_terms");
  return terms.length ? terms.map((word) => `"${word}"`).join(" AND ") : null;
}

/**
 * A search wrapped in one pair of double quotes is a phrase (#177): `q="Tim Houston"` asks for
 * the words next to each other, not anywhere in the record. Returns the phrase text, or null
 * when the query is not one quoted pair (an unbalanced or repeated quote stays an ordinary
 * literal search, and the page says what happens to it).
 */
export function quotedPhrase(rawQuery: string): string | null {
  const trimmed = rawQuery.trim();
  if (trimmed.length < 3 || !trimmed.startsWith('"') || !trimmed.endsWith('"')) return null;
  const inner = trimmed.slice(1, -1);
  if (!inner.trim() || inner.includes('"')) return null;
  return inner.replace(/\s+/g, " ").trim();
}

/** One FTS5 phrase expression for a phrase query: `"tim houston"`. FTS5 matches adjacent tokens
 * inside one segment, so this is the same bounded posting read as a single term, and it can
 * never become a per-row MATCH (#173). Fewer than two words is not a phrase: one word keeps
 * its normal term search. */
export function phraseFtsQuery(phrase: string): string | null {
  const terms = phrase.match(/[\p{L}\p{N}]+/gu) ?? [];
  if (terms.length < 2) return null;
  if (terms.length > 32) throw new QueryError("too_many_search_terms");
  return `"${terms.join(" ")}"`;
}

// The full-text predicate on the records row `r`: every term must sit on a segment of the
// record's own search revision, never on another record or a retained revision.
// One FTS5 expression for the whole query (`"health" AND "accord"`), because FTS5 intersects
// the term lists itself, driving from the rarest term. The alternative — one correlated
// `MATCH` per term per candidate row — re-walks a posting list per row and took 3 to 7 seconds
// on the live 19k-row catalogue, which exhausted the database's 10-second resource window and
// turned every search into a 503 (#173). The term's (record, revision) pairs are materialised
// once instead, so the cost is the query's own postings, not postings x rows.
function termPredicate(): string {
  return `(r.record_id, r.search_version) IN (SELECT s.record_id, s.search_version FROM record_search_fts
        JOIN record_search_segments s ON s.id = record_search_fts.rowid WHERE record_search_fts MATCH ?)`;
}

/** The same bounded read as one term, for a quoted phrase: the phrase's posting set is
 * materialised once, so a phrase search costs its own postings and never a scan (#173, #177). */
function phrasePredicate(): string { return termPredicate(); }

// A facet filter materialises the value's (record, version) pairs from record_facets_lookup
// once: a rare value is a handful of index rows, and a value on most of the catalogue is still
// one ordered index read, so no shape scans the facet table row by row.
function facetPredicate(): string {
  return `(r.record_id, r.artifact_version) IN (SELECT f.record_id, f.artifact_version FROM record_facets f
        WHERE f.facet = ? AND f.value = ?)`;
}

// Strict calendar dates only: `2025-99-99` and `2025-02-30` are rejected, never rolled over.
function isoDay(value: string): Date {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  const date = m ? new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))) : null;
  if (!m || !date || date.toISOString().slice(0, 10) !== value) throw new QueryError("invalid_date_filter");
  return date;
}
const day = (date: Date) => date.toISOString().slice(0, 10);

export function searchFilter(url: URL) {
  const rawQuery = (url.searchParams.get("q") ?? "").trim();
  if (rawQuery.length > 200) throw new QueryError("query_too_long");
  const query = normalizeLiteralQuery(rawQuery);
  // `q="Tim Houston"` is a phrase (#177): the words must sit next to each other. Unquoted, the
  // record-wide AND below is unchanged, so dense single terms stay as fast and as complete.
  const phraseText = quotedPhrase(rawQuery);
  const phrase = phraseFtsQuery(phraseText ?? "");
  const filters = ["1 = 1"];
  const bindings: (string | number)[] = [];
  const terms = phrase ? [] : literalFtsQuery(query)?.split(" AND ") ?? [];
  // The excerpt lookup asks for the phrase itself, or any of the terms ("a" OR "b"): it names
  // the passage that matched, whichever term it was.
  const excerpt = phrase ?? (terms.length ? terms.join(" OR ") : null);
  if (query) {
    const like = `%${query.replace(/[\\%_]/g, "\\$&")}%`;
    const metadata = ["record_id", "request_number", "title", "organization"]
      .map((name) => `r.${name} LIKE ? ESCAPE '\\'`).join(" OR ");
    bindings.push(like, like, like, like);
    if (phrase) {
      bindings.push(excerpt!);
      filters.push(`(${metadata} OR ${phrasePredicate()})`);
    } else {
      bindings.push(...terms);
      // Record-wide AND: a term may sit on any segment of the record's own revision, so each
      // term keeps its own posting set instead of one FTS5 phrase that would demand every
      // term inside a single segment.
      filters.push(`(${metadata}${terms.length ? ` OR (${terms.map(() => termPredicate()).join(" AND ")})` : ""})`);
    }
  }
  // One department scope: `organization` is canonical, `decision_maker` is a
  // backwards-compatible alias. Conflicting values are rejected, never ANDed
  // into an empty set that looks like an honest no-match.
  const organization = url.searchParams.get("organization");
  const decisionMaker = url.searchParams.get("decision_maker");
  if (organization && decisionMaker && organization !== decisionMaker) {
    throw new QueryError("conflicting_organization_filter");
  }
  const organizationValue = organization || decisionMaker;
  if (organizationValue) {
    if (organizationValue.length > 200) throw new QueryError("filter_too_long");
    filters.push("r.organization = ?");
    bindings.push(organizationValue);
  }
  // Release date, as B-tree range bounds on records_catalogue (never substr()/LIKE, which scan).
  // `to` is inclusive of the whole day, so the bound is the next day, exclusive.
  const yearParam = url.searchParams.get("year");
  const fromParam = url.searchParams.get("from");
  const toParam = url.searchParams.get("to");
  if (yearParam) {
    if (fromParam || toParam) throw new QueryError("conflicting_date_filter");
    if (!/^\d{4}$/.test(yearParam)) throw new QueryError("invalid_date_filter");
    filters.push("r.published_date >= ? AND r.published_date < ?");
    bindings.push(`${yearParam}-01-01`, `${String(Number(yearParam) + 1).padStart(4, "0")}-01-01`);
  } else {
    const from = fromParam ? isoDay(fromParam) : null;
    const to = toParam ? isoDay(toParam) : null;
    if (from && to && from > to) throw new QueryError("inverted_date_filter");
    if (from) { filters.push("r.published_date >= ?"); bindings.push(day(from)); }
    if (to) { filters.push("r.published_date < ?"); bindings.push(day(new Date(to.getTime() + 86_400_000))); }
  }
  // Fixed SQL column/facet names; every caller-supplied value is bound.
  const facetFilters: { facet: string; value: string }[] = [];
  for (const [param, facet] of [
    ["source_type", "source_type"], ["public_warning", "public_warning"],
    ["ocr_quality", "ocr_quality"], ["confidence_bucket", "confidence_bucket"],
    ["redaction_presence", "redaction_presence"], ["source_availability", "source_availability"],
    ["exemption", "exemption"], ["has_tables", "has_tables"], ["has_visuals", "has_visuals"]
  ]) {
    if (url.searchParams.getAll(param).filter(Boolean).length > 1) throw new QueryError("invalid_facet_value");
    let value = url.searchParams.get(param);
    if (value) {
      if (value.length > 200) throw new QueryError("filter_too_long");
      // Statutory section cited on a page ("20(1)", "s.20(1)", "16"); stored without the "s." prefix.
      if (facet === "exemption") value = normalizeExemption(value);
      if ((facet === "redaction_presence" && !["present", "unknown"].includes(value)) ||
          (facet === "source_availability" && !["available", "missing"].includes(value)) ||
          ((facet === "has_tables" || facet === "has_visuals") && value !== "1")) {
        throw new QueryError("invalid_facet_value");
      }
      filters.push(facetPredicate());
      bindings.push(facet, value);
      facetFilters.push({ facet, value });
    }
  }
  // `phrase` is the phrase as typed (no quote marks); the FTS expression never leaves this module.
  return { query, terms, excerpt, facetFilters, where: filters.join(" AND "), bindings, filtered: filters.length > 1, phrase: phrase ? phraseText : null };
}

/** FOIPOP section codes the release scans for; anything else is a caller error, never a silent miss. */
export const EXEMPTION_CODES = ["12(1)", "13(1)", "14(1)", "15(1)", "16", "17(1)", "18(1)", "19(1)", "20(1)", "21(1)"];
/** A FOIPOP reference number as the catalogue prints it (`2025-02947-SNS`): one compact code
 * token with no spaces and at least one digit. Seventeen catalogue rows put a document title in
 * the request-number field instead (the annual IAP reports and two contact lists), so every
 * surface asks this before it writes "Request …" in front of a value (#167). */
export function requestNumberLike(value: string | null | undefined): boolean {
  const v = (value ?? "").trim();
  return v.length > 0 && v.length <= 30 && !/\s/.test(v) && /\d/.test(v) && /^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(v);
}

export function canonicalExemption(raw: string): string {
  return raw.trim().replace(/^s(?:ection)?\.?\s*/i, "").replace(/\s+/g, "");
}
export function normalizeExemption(raw: string): string {
  const code = canonicalExemption(raw);
  if (!EXEMPTION_CODES.includes(code)) throw new QueryError("invalid_facet_value");
  return code;
}

export function pageInteger(value: string | null, fallback: number, max: number, min = 0): number {
  if (value === null) return fallback;
  if (!/^\d+$/.test(value)) throw new QueryError("invalid_pagination");
  return Math.min(max, Math.max(min, Number(value)));
}

// Release order over `published_date` (ISO text): undated (NULL or '') records come last in
// both orders, and `record_id` ASC breaks ties, so every page boundary is a total order and
// OFFSET paging neither repeats nor skips a record. SQLite sorts NULL < '' < any date.
// - newest: `published_date DESC, record_id ASC` walks records_catalogue forward with no sort.
// - oldest: an ascending walk would put undated records first, so the page merges three
//   index-ordered branches, each capped at take + offset rows: dated ascending (a backward
//   walk, sorting only within one date), then NULL, then '' (each an index seek in record_id
//   order). `u` ranks the branch; the merged order is undated-last, published_date ASC,
//   record_id ASC. Ordering lives in the statement itself (no window function), so LIMIT
//   stops the walk as soon as the page is filled.
export function pageQuery(sort: "newest" | "oldest", matching: string, bindings: (string | number)[], take: number, offset: number) {
  if (sort === "newest") {
    return { sql: `SELECT r.record_id, r.artifact_version ${matching}
      ORDER BY r.published_date DESC, r.record_id ASC LIMIT ? OFFSET ?`, bindings: [...bindings, take, offset] };
  }
  const reach = take + offset;
  const branch = (u: number, date: string) => `SELECT * FROM (SELECT r.record_id, r.artifact_version,
      r.published_date, ${u} AS u ${matching} AND ${date} ORDER BY r.published_date ASC, r.record_id ASC LIMIT ?)`;
  return { sql: `SELECT record_id, artifact_version FROM (
      ${branch(0, "r.published_date > ''")}
      UNION ALL ${branch(1, "r.published_date IS NULL")}
      UNION ALL ${branch(2, "r.published_date = ''")}
      ORDER BY u ASC, published_date ASC, record_id ASC LIMIT ? OFFSET ?)`,
    bindings: [...bindings, reach, ...bindings, reach, ...bindings, reach, take, offset] };
}

export type FacetCount = { facet: string; value: string; result_count: number };
// Bounded reads (review 2026-10-13 P2-1, and #173): no request reads every member's rows.
// - One ordered read of the catalogue per search returns the page, the has-more signal and
//   (for a filtered search) the facet basis: the first FACET_SCAN + 1 matching records.
// - Results are read by id for the page only, and one FTS lookup per page row writes the excerpt.
// - Facets: the unfiltered catalogue reads the release's sealed counts (one cached R2 object).
//   A filtered search counts facets over at most FACET_SCAN matching records, with one
//   record_facets seek per record; past that it reports facets_complete=false with the
//   release-wide values (or none for a legacy release).
export const FACET_SCAN = 200;
export async function compactSearch(db: D1Database, url: URL, scope: MembershipScope,
    releaseFacets: () => Promise<FacetCount[] | null> = async () => null) {
  const probe = searchFilter(url);
  const limit = pageInteger(url.searchParams.get("limit"), 25, 100, 1);
  const offset = pageInteger(url.searchParams.get("offset"), 0, 1_000_000);
  // Same values as the main catalogue; the sort date here is the publication date.
  const sort: "newest" | "oldest" = url.searchParams.get("sort") === "oldest" ? "oldest" : "newest";
  const { query, excerpt, where, bindings, filtered, phrase } = probe;
  const member = memberPredicate(scope);
  const matching = `FROM records r WHERE ${where} AND ${member.sql}`;
  const matchingBindings = [...bindings, ...member.bindings];
  // A filtered search always needs the facet basis, and so does a release without sealed counts
  // (a legacy release): its facets are counted in D1. Reading the sealed counts first keeps the
  // common unfiltered catalogue read at limit + 1 rows.
  const sealed = filtered ? null : await releaseFacets();
  // One ordered read of the catalogue serves the page, the has-more signal and the facet basis.
  // Reading them together keeps a search to a single walk of the catalogue instead of a page
  // walk plus a separate full-table facet scan (#173).
  const take = Math.max(offset + limit + 1, sealed ? 0 : FACET_SCAN + 1);
  const page = pageQuery(sort, matching, matchingBindings, take, 0);
  const selected = (await db.prepare(page.sql).bind(...page.bindings).all<{ record_id: string; artifact_version: string }>()).results ?? [];
  const pageRows = selected.slice(offset, offset + limit);
  const hasMore = selected.length > offset + limit;
  // FTS finds the first actual token hit. Only its character offset and a bounded
  // excerpt (240 characters) leave SQLite; the segment body is never returned as
  // a value. The excerpt explains why a result matched, on metadata or text.
  const marker = `char(1)||s.text_sha256||char(2)`;
  const at = `instr(highlight(record_search_fts,0,${marker},char(3)),${marker})-1`;
  const hit = excerpt ? `(SELECT json_object('offset', ${at},
      'excerpt', substr(s.body, max(1, ${at}-60), 240),
      'anchors', s.anchor_map_json, 'layer', s.content_layer)
    FROM record_search_segments s CROSS JOIN record_search_fts ON record_search_fts.rowid = s.id
    WHERE s.record_id = r.record_id AND s.search_version = r.search_version AND record_search_fts MATCH ?
    ORDER BY s.ordinal LIMIT 1)` : "NULL";
  // The page is chosen first (ids only); full rows and hit excerpts are read for it alone.
  const chosen = JSON.stringify(pageRows.map((row) => [row.record_id, row.artifact_version]));
  const records = await db.prepare(`SELECT r.*, ${hit} AS hit_json FROM json_each(?) j
    JOIN records r ON r.record_id = json_extract(j.value, '$[0]') AND r.artifact_version = json_extract(j.value, '$[1]')
    ORDER BY CAST(j.key AS INTEGER)`)
    .bind(...(excerpt ? [excerpt] : []), chosen)
    .all<CompactRecord & { hit_json: string | null }>();
  const fetched = records.results ?? [];
  const results = fetched.map(({ hit_json, ...record }) => {
    if (!hit_json) return { ...record, hit_anchor: null, hit_layer: null, hit_excerpt: null };
    const hit = JSON.parse(hit_json) as { offset: number; excerpt: string; anchors: string; layer: string };
    const anchors = JSON.parse(hit.anchors) as [number, string][];
    const anchor = anchors.filter(([offset]) => offset <= hit.offset).at(-1)?.[1] ?? "record";
    const excerpt = snapExcerpt(hit.excerpt, hit.offset > 60, hit.excerpt.length >= 240);
    return { ...record, hit_anchor: anchor, hit_layer: hit.layer, hit_excerpt: excerpt || null };
  });
  // `phrase` is the quoted phrase this search ran as, or null. The page puts it back in the box.
  const shape = { result_unit: "record" as const, search_scope: "full_text_and_metadata" as const, sort, sort_date: "published_date" as const, phrase };
  if (sealed) {
    const redTotal = sealed.filter((f) => f.facet === "redaction_presence").reduce((sum, f) => sum + f.result_count, 0);
    const srcTotal = redTotal || sealed.filter((f) => f.facet === "source_availability").reduce((sum, f) => sum + f.result_count, 0);
    const totalCount = srcTotal || null;
    return {
      query, ...shape, results, facets: sealed, facets_complete: true, limit, offset, has_more: hasMore,
      matched_count: totalCount, matched_count_capped: false,
    };
  }
  const basis = selected.slice(0, FACET_SCAN + 1);
  if (basis.length > FACET_SCAN) {
    // Too many matches to count within the read bound: the release's values, honestly flagged.
    return {
      query, ...shape, results, facets: (await releaseFacets()) ?? [], facets_complete: false, limit, offset, has_more: hasMore,
      matched_count: FACET_SCAN, matched_count_capped: true,
    };
  }
  // Facet counts over exactly the matching records: one primary-key seek per record, so the
  // count is bounded by the basis (at most FACET_SCAN records), never by the catalogue.
  const facets = basis.length ? (await db.prepare(`SELECT f.facet, f.value, COUNT(DISTINCT f.record_id) AS result_count
    FROM json_each(?) j JOIN record_facets f
      ON f.record_id = json_extract(j.value, '$[0]') AND f.artifact_version = json_extract(j.value, '$[1]')
    GROUP BY f.facet, f.value ORDER BY 1, 3 DESC, 2`).bind(JSON.stringify(basis.map((row) => [row.record_id, row.artifact_version])))    .all<FacetCount>()).results ?? [] : [];
  return {
    query, ...shape, results, facets, facets_complete: true, limit, offset, has_more: hasMore,
    matched_count: basis.length, matched_count_capped: false,
  };
}

/**
 * Trims a fixed-width excerpt window to whole words (#130): a window cut mid-word on
 * either side drops the partial word, and "\u2026" marks only a side that was truncated.
 * A word is kept whole if no space falls within the first/last 30 characters.
 */
export function snapExcerpt(raw: string, cutStart: boolean, cutEnd: boolean): string {
  let text = raw.replace(/\s+/g, " ");
  if (cutStart) {
    const space = text.indexOf(" ");
    if (space >= 0 && space <= 30) text = text.slice(space + 1);
  }
  if (cutEnd) {
    const space = text.lastIndexOf(" ");
    if (space >= 0 && text.length - space <= 30) text = text.slice(0, space);
  }
  text = text.trim();
  if (!text) return "";
  return `${cutStart ? "\u2026" : ""}${text}${cutEnd ? "\u2026" : ""}`;
}

/**
 * Display-only repair for words glued by extraction (#130): "2024Number" and
 * "for:Number" gain a space. URLs, emails, ids and camelCase are left alone.
 */
export function repairGlue(text: string): string {
  return text
    .split(/(\s+)/)
    .map((token) => {
      if (/[/@]|^https?:|^www\./i.test(token)) return token;
      return token
        .replace(/^(\d{4})([A-Z][a-z]{2,})/, "$1 $2")
        .replace(/([a-z]{2,}):([A-Z][a-z]{2,})/g, "$1: $2")
        .replace(/([a-z]{3,})\((?=[A-Z])/g, "$1 (");
    })
    .join("");
}
