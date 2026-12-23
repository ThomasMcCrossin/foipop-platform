import test from "node:test";
import assert from "node:assert/strict";
import worker from "./index.ts";
import { parseTermSpan } from "./explore.ts";

function makeEnv(objects = {}) {
  const reads = [];
  const env = {
    SITE_TITLE: "Nova Scotia FOIPOP Records",
    PUBLIC_BASE_URL: "https://nsfoi.ca",
    DB: {
      prepare() {
        throw new Error("transparency routes must not touch D1");
      },
    },
    PUBLIC_OBJECTS: {
      async get(key) {
        reads.push(key);
        const val = objects[key];
        if (val === undefined) return null;
        const text = typeof val === "string" ? val : JSON.stringify(val);
        return { size: text.length, etag: '"abc"', async text() { return text; } };
      },
    },
  };
  return { env, reads };
}

const minister = (name, party, period) => ({ name, party, period, releases: 10, redacted_release_pct: 50, boxes: 80 });

function slice(releases, pct, extra = {}) {
  return {
    summary: { releases, pages: releases * 40, redacted_releases: Math.round(releases * pct / 100), redacted_release_pct: pct, redacted_pages: releases * 4, redacted_page_pct: 10, boxes: releases * 15 },
    portfolios: [{
      slug: "health", name: "Health & Wellness", raw_org: "HEA, Health and Wellness", codes: ["HEA"],
      releases: 149, pages: 3924, redacted_releases: 81, redacted_release_pct: 54.4, redacted_page_pct: 9.6, boxes: 1072,
      top_exemption: "14(1)", ministers: [minister("Leo Glavine", "Liberal", "2020-10–2021-02"), minister("Michelle Thompson", "PC", "2021-08–present")],
    }],
    departments: [{
      department: "Health and Wellness", raw_org: "HEA, Health and Wellness", releases: 149, pages: 3924, redacted_releases: 81,
      redacted_release_pct: 54.4, redacted_page_pct: 9.6, boxes: 1072, top_exemption: "14(1)",
      ministers: [minister("Zach Churchill", "Liberal", "2021-02–2021-08")],
    }],
    ministers: [{
      name: "Zach Churchill", party: "Liberal", portfolios: ["Health & Wellness"], tenures: ["2021-02–2021-08"],
      raw_org: "HEA, Health and Wellness", releases: 89, pages: 1728, redacted_releases: 49, redacted_release_pct: 55.1,
      redacted_page_pct: 11.3, boxes: 461, top_exemption: "14(1)",
    }],
    exemptions: [
      { code: "20(1)", title: "Personal information", description: "Unreasonable invasion of privacy, \"third party\".", releases: 175, pages: 2376 },
      { code: "14(1)", title: "Advice to public body or minister", description: "Advice, recommendations.", releases: 156, pages: 2615 },
    ],
    ...extra,
  };
}

const yearRow = (year, releases, pct) => ({ year, releases, pages: releases * 40, redacted_releases: Math.round(releases * pct / 100), redacted_release_pct: pct, redacted_pages: 1, redacted_page_pct: 1, boxes: 1 });
const termRow = (slug, label, span, releases, pct) => ({ slug, label, full_label: label, span, releases, pages: 1, redacted_releases: 1, redacted_release_pct: pct, redacted_pages: 1, redacted_page_pct: 1, boxes: 1 });
const redRow = (asset_id, year, department) => ({ asset_id, request_number: `${year}-${asset_id}`, department, year, minister: "Tim Houston", title: `Title ${asset_id}`, pages: 100, redacted_pages: 90, redacted_pct: 90, boxes: 300, official_pdf_url: `https://openinformation.novascotia.ca/download/${asset_id}/application%2Fpdf` });

const OBS = {
  generated_at: "2026-12-10T00:00:00Z",
  summary: { total_releases: 6392, total_pages: 259637, redacted_releases: 3353, redacted_release_pct: 52.5, redacted_pages: 32585, redacted_page_pct: 12.6, total_redaction_boxes: 110692, total_tables: 16508, total_visual_plates: 752, departments_tracked: 50, ministers_tracked: 49 },
  by_year: [yearRow("2020", 570, 44.2), yearRow("2021", 640, 54.2), yearRow("2022", 700, 48)],
  by_term: [
    termRow("mcneil", "McNeil", "2018–Feb 2021", 2309, 60.8),
    termRow("rankin", "Rankin", "Feb–Aug 2021", 331, 41.7),
    termRow("houston-1", "Houston Term 1", "Aug 2021–Dec 2024", 1951, 46.9),
  ],
  by_department: slice(6392, 52.5).departments,
  by_exemption: slice(6392, 52.5).exemptions,
  slices: {
    all: slice(6392, 52.5),
    "year:2020": slice(570, 44.2),
    "year:2021": slice(640, 54.2),
    "year:2022": slice(700, 48),
    "term:mcneil": slice(2309, 60.8),
    "term:rankin": slice(331, 41.7),
    "term:houston-1": slice(1951, 46.9),
  },
  top_redacted: [redRow("aaaa-2020", "2020", "Premier's Office"), redRow("bbbb-2021", "2021", "Health and Wellness"), redRow("cccc-2022", "2022", "Justice")],
};

const OBJECTS = {
  "exports/transparency-observatory.json": OBS,
  "exports/transparency/by-department.csv": "department,releases\nAll Years Dept,1\n",
  "exports/transparency/by-year.csv": "year,releases\n2021,640\n",
};

async function get(path, objects = OBJECTS) {
  const { env, reads } = makeEnv(objects);
  const res = await worker.fetch(new Request(`https://nsfoi.ca${path}`), env);
  return { res, text: await res.text(), reads };
}

test("parseTermSpan maps administration spans to month-granular ISO bounds", () => {
  assert.deepEqual(parseTermSpan("2018–Feb 2021"), { from: "2018-01-01", to: "2021-02-28" });
  assert.deepEqual(parseTermSpan("Feb–Aug 2021"), { from: "2021-02-01", to: "2021-08-31" });
  assert.deepEqual(parseTermSpan("Aug 2021–Dec 2024"), { from: "2021-08-01", to: "2024-12-31" });
  assert.deepEqual(parseTermSpan("Dec 2024–present"), { from: "2024-12-01" });
  assert.deepEqual(parseTermSpan("garbage"), {});
});

test("per-year layout: Year row first, play is an optional chart-header control, context bar mirrors <title>", async () => {
  const { res, text } = await get("/transparency?slice=year:2021");
  assert.equal(res.status, 200);
  const yearRowIdx = text.indexOf('id="obs-year-label"');
  const termRowIdx = text.indexOf('id="obs-term-label"');
  assert.ok(yearRowIdx > 0 && termRowIdx > yearRowIdx, "Year pill row precedes Government row");
  const yearRowHtml = text.slice(yearRowIdx, termRowIdx);
  assert.match(yearRowHtml, />All \(2020–2022\)</);
  assert.doesNotMatch(yearRowHtml, /Play/);
  assert.doesNotMatch(yearRowHtml, /data-obs-slice="term:/);
  assert.match(text, /<header class="chart-panel__head"><h2>Releases &amp; redaction rate by year<\/h2><button type="button" class="obs-play" id="obs-play-btn" aria-pressed="false" hidden>Optional: ▶ Play year-by-year<\/button>/);
  assert.match(text, /<title>Viewing 2021 · 640 releases · 54\.2% redacted — Transparency Observatory/);
  assert.match(text, /id="obs-context-text">Viewing 2021 · 640 releases · 54\.2% redacted</);
  assert.ok(text.indexOf('id="obs-context"') < text.indexOf('id="obs-kpis"'), "context bar sits above KPIs");
  assert.match(text, /href="\/records\?year=2021">Browse 640 releases</);
  // #167: the CTA names what its destination lists (redaction flags), while the redacted-page
  // count keeps its exact definition on the KPI card.
  assert.match(text, /href="\/records\?redaction_presence=present&amp;year=2021"[^>]*>Redaction flags in the catalogue</);
  assert.match(text, /href="\/datasets\?year=2021">Tables</);
  assert.match(text, /href="\/transparency" data-obs-slice="all">All years</);
  assert.match(text, /data-obs-slice="year:2021" href="\/transparency\?slice=year%3A2021" aria-current="true" title="640 releases">2021</);
});

test("all-years view has no 'All years' CTA and unscoped records links", async () => {
  const { text } = await get("/transparency");
  assert.match(text, /<title>Viewing All years \(2020–2022\) · 6,392 releases · 52\.5% redacted/);
  assert.match(text, /href="\/records">Browse 6,392 releases</);
  assert.doesNotMatch(text, /class="obs-cta"[^>]*>All years</);
});

test("rank and dept headings are distinct (no duplicate scoreboard title)", async () => {
  const { text } = await get("/transparency?slice=year:2021&view=departments");
  const rank = text.match(/<h2 id="obs-rank-title">([^<]*)<\/h2>/)[1];
  const dept = text.match(/<h2 id="dept-heading">([^<]*)<\/h2>/)[1];
  assert.notEqual(rank, dept);
  assert.equal(rank, "Top 1 departments by releases · 2021");
});

test("ministers_tracked fallback feeds the KPI and the view pill", async () => {
  const obs = structuredClone(OBS);
  obs.slices.all.ministers = [];
  const { text } = await get("/transparency", { ...OBJECTS, "exports/transparency-observatory.json": obs });
  assert.match(text, /id="kpi-ministers"><span class="kpi-card__value">49</);
  assert.match(text, />By minister \(49\)</);
  const { text: js } = await get("/assets/transparency.js");
  assert.doesNotMatch(js, /ministers_tracked/, "client does not recompute KPIs");
});

test("yearly and administration chart bars are slice links with active highlight", async () => {
  const { text } = await get("/transparency?slice=year:2021");
  assert.match(text, /<a class="obs-bar-link" href="\/transparency\?slice=year%3A2020" data-obs-slice="year:2020">/);
  assert.match(text, /<a class="obs-bar-link" href="\/transparency\?slice=year%3A2021" data-obs-slice="year:2021" aria-current="true">/);
  assert.equal((text.match(/class="obs-bar-link"[^>]*data-obs-slice="year:[^"]+" aria-current="true"/g) || []).length, 1);
  const term = await get("/transparency?slice=term:rankin");
  assert.match(term.text, /<a class="obs-bar-link" href="\/transparency\?slice=term%3Arankin" data-obs-slice="term:rankin" aria-current="true">/);
  assert.match(term.text, /<a class="obs-bar-link" href="\/transparency\?slice=term%3Amcneil" data-obs-slice="term:mcneil">/);
});

test("rank chart bars link to org + period records", async () => {
  const { text } = await get("/transparency?slice=year:2021");
  const chart = text.slice(text.indexOf('id="obs-rank-chart"'), text.indexOf('id="obs-ex-chart"'));
  assert.match(chart, /<a class="obs-bar-link" href="\/records\?organization=HEA%2C\+Health\+and\+Wellness&amp;year=2021">/);
  const term = await get("/transparency?slice=term:houston-1&view=ministers");
  const tchart = term.text.slice(term.text.indexOf('id="obs-rank-chart"'), term.text.indexOf('id="obs-ex-chart"'));
  assert.match(tchart, /href="\/records\?organization=HEA%2C\+Health\+and\+Wellness&amp;from=2021-08-01&amp;to=2024-12-31"/);
});

test("KPI cards: releases/redacted/top exemption link; pages and boxes stay static", async () => {
  const { text } = await get("/transparency?slice=term:rankin");
  assert.match(text, /<a class="kpi-card kpi-card--link" id="kpi-releases" href="\/records\?from=2021-02-01&amp;to=2021-08-31">/);
  assert.match(text, /<a class="kpi-card kpi-card--link" id="kpi-red-pct" href="\/records\?redaction_presence=present&amp;from=2021-02-01&amp;to=2021-08-31">/);
  assert.match(text, /<a class="kpi-card kpi-card--link" id="kpi-top-ex" href="#exemptions">/);
  assert.match(text, /<div class="kpi-card" id="kpi-pages">/);
  assert.match(text, /<div class="kpi-card" id="kpi-boxes">/);
});

test("scoreboard names, release counts and redaction % link to period-scoped records in every view", async () => {
  for (const view of ["portfolios", "departments", "ministers"]) {
    const { text } = await get(`/transparency?slice=year:2021&view=${view}`);
    const board = text.slice(text.indexOf('id="departments"'), text.indexOf('id="exemptions"'));
    assert.match(board, /<th scope="row"><a href="\/records\?organization=HEA%2C\+Health\+and\+Wellness&amp;year=2021">/, view);
    assert.match(board, /<td class="num"><a href="\/records\?organization=HEA%2C\+Health\+and\+Wellness&amp;year=2021" title="Releases in this period">/, view);
    assert.match(board, /<td class="num"><a href="\/records\?organization=HEA%2C\+Health\+and\+Wellness&amp;redaction_presence=present&amp;year=2021" title="Redacted releases in this period">/, view);
    assert.match(board, /<a href="#ex-14-1"><code>s\.14\(1\)<\/code><\/a>/, view);
  }
});

test("minister tenure rows link start year to its slice and keep an org+year records link", async () => {
  const { text } = await get("/transparency?slice=year:2021&view=departments");
  assert.match(text, /<a href="\/transparency\?slice=year%3A2021" data-obs-slice="year:2021" title="Inspect 2021 in the observatory">2021-02–2021-08<\/a>/);
  assert.match(text, /<a class="minister-records" href="\/records\?organization=HEA%2C\+Health\+and\+Wellness&amp;year=2021" title="Health and Wellness releases in 2021 \(tenure start year\)">records<\/a>/);
});

test("exemption rows keep #ex-<code> anchors; chart bars and counts filter /records by exemption (#120)", async () => {
  const { text } = await get("/transparency");
  assert.match(text, /<tr id="ex-20-1"><th scope="row"><code>s\.20\(1\)<\/code>/);
  assert.match(text, /<a class="obs-bar-link" href="\/records\?exemption=20%281%29">/);
  assert.match(text, /<tr id="ex-20-1">.*?<a href="\/records\?exemption=20%281%29" title="Releases in this period">/);
  const y = await get("/transparency?slice=year:2021");
  assert.match(y.text, /href="\/records\?exemption=20%281%29&amp;year=2021"/);
});

test("top_redacted filters to the active period with honest notes and links", async () => {
  const y = await get("/transparency?slice=year:2021");
  const sec = y.text.slice(y.text.indexOf('id="most-redacted"'));
  assert.match(sec, /bbbb-2021/);
  assert.doesNotMatch(sec, /aaaa-2020|cccc-2022/);
  assert.match(sec, /Showing 1 of the corpus-wide 3 most-redacted releases that fall in 2021\./);
  assert.match(sec, /href="\/records\?redaction_presence=present&amp;year=2021">Browse every redacted release in this period/);
  assert.match(sec, /<a href="\/transparency\?slice=year%3A2021" data-obs-slice="year:2021">2021<\/a>/);
  assert.match(sec, /<a href="\/records\?q=Health\+and\+Wellness&amp;year=2021">Health and Wellness<\/a>/);

  const t = await get("/transparency?slice=term:houston-1");
  const tsec = t.text.slice(t.text.indexOf('id="most-redacted"'));
  assert.match(tsec, /bbbb-2021/);
  assert.match(tsec, /cccc-2022/);
  assert.doesNotMatch(tsec, /aaaa-2020/);
  assert.match(tsec, /matched by release year/);

  const obs = structuredClone(OBS);
  obs.top_redacted = [redRow("aaaa-2020", "2020", "Premier's Office")];
  const empty = await get("/transparency?slice=year:2022", { ...OBJECTS, "exports/transparency-observatory.json": obs });
  const esec = empty.text.slice(empty.text.indexOf('id="most-redacted"'));
  assert.match(esec, /None of the corpus-wide 1 most-redacted releases fall in 2022\./);
  assert.doesNotMatch(esec, /<table/);
});

test("unknown slice falls back to all years", async () => {
  const { res, text } = await get("/transparency?slice=year:1999");
  assert.equal(res.status, 200);
  assert.match(text, /<title>Viewing All years/);
});

test("export links are scoped to the active period; by-year is labelled all years", async () => {
  const { text } = await get("/transparency?slice=year:2021");
  assert.match(text, /href="\/transparency\/year-2021\/by-department\.csv" download/);
  assert.match(text, /href="\/transparency\/year-2021\/by-minister\.csv" download/);
  assert.match(text, /href="\/transparency\/year-2021\/by-exemption\.csv" download/);
  assert.match(text, /href="\/transparency\/by-year\.csv" download>By year, all years \(\.csv\)</);
  const all = await get("/transparency");
  assert.match(all.text, /href="\/transparency\/by-department\.csv" download/);
});

test("slice-scoped CSVs are synthesized from one cached R2 read and no D1", async () => {
  const { res, text, reads } = await get("/transparency/year-2021/by-department.csv");
  assert.equal(res.status, 200);
  assert.match(res.headers.get("content-type"), /text\/csv/);
  assert.match(res.headers.get("content-disposition"), /ns-foipop-transparency-year-2021-by-department\.csv/);
  assert.deepEqual(reads, ["exports/transparency-observatory.json"]);
  const lines = text.trim().split("\n");
  assert.equal(lines[0], "department,raw_org,releases,pages,redacted_releases,redacted_release_pct,redacted_page_pct,boxes,top_exemption,ministers");
  assert.equal(lines[1], 'Health and Wellness,"HEA, Health and Wellness",149,3924,81,54.4,9.6,1072,14(1),Zach Churchill (Liberal) 2021-02–2021-08');

  const ex = await get("/transparency/term-houston-1/by-exemption.csv");
  assert.equal(ex.res.status, 200);
  assert.match(ex.text, /^code,title,description,releases,pages\n20\(1\),Personal information,"Unreasonable invasion of privacy, ""third party""\.",175,2376\n/);

  const mn = await get("/transparency/year-2021/by-minister.csv");
  assert.match(mn.text, /^name,party,portfolios,tenures,raw_org,/);

  const unsliced = await get("/transparency/by-department.csv");
  assert.equal(unsliced.text, "department,releases\nAll Years Dept,1\n");

  for (const bad of ["/transparency/year-1999/by-department.csv", "/transparency/year-2021/by-year.csv", "/transparency/year-2021/secret.csv", "/transparency/bogus/by-department.csv", "/transparency/a/b/by-department.csv"]) {
    const r = await get(bad);
    assert.equal(r.res.status, 404, bad);
  }
});

test("strict CSP: no inline style attributes or inline scripts; script served from /assets", async () => {
  for (const path of ["/transparency", "/transparency?slice=year:2021&view=ministers&sort=rate", "/transparency?slice=term:rankin&view=departments&sort=boxes"]) {
    const { res, text } = await get(path);
    assert.match(res.headers.get("content-security-policy") || "", /script-src 'self'/);
    assert.doesNotMatch(text, /\sstyle="/i, path);
    assert.doesNotMatch(text, /<script(?![^>]*src="\/assets\/transparency\.js")/i, path);
    assert.doesNotMatch(text, /\son[a-z]+="/i, path);
  }
  const { res, text } = await get("/assets/transparency.js");
  assert.equal(res.status, 200);
  assert.match(res.headers.get("content-type"), /javascript/);
  assert.match(text, /DOMParser/);
  assert.match(text, /prefers-reduced-motion/);
  assert.doesNotThrow(() => new Function(text));
});

test("top exemption KPI skips zero-release exemptions; tenure records link needs a real year slice", async () => {
  const obs = structuredClone(OBS);
  obs.slices["year:2021"].exemptions = obs.slices["year:2021"].exemptions.map((x) => ({ ...x, releases: 0 }));
  obs.slices["year:2021"].departments[0].ministers = [{ ...obs.slices["year:2021"].departments[0].ministers[0], period: "2013-10–2017-06" }];
  const { text } = await get("/transparency?slice=year:2021&view=departments", { ...OBJECTS, "exports/transparency-observatory.json": obs });
  assert.match(text, /id="kpi-top-ex"><span class="kpi-card__value">—</);
  assert.doesNotMatch(text, /year=2013/);
  assert.doesNotMatch(text, /data-obs-slice="year:2013"/);
});

test("client navigation is latest-wins and replays from the first year", async () => {
  const { text: js } = await get("/assets/transparency.js");
  assert.match(js, /AbortController/);
  assert.doesNotMatch(js, /if \(busy\)/);
  assert.match(js, /if \(idx >= keys\.length - 1\) idx = -1;/);
  new Function(js);
});
