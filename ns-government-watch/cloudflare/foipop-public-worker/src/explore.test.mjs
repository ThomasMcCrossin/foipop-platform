import test from "node:test";
import assert from "node:assert/strict";
import worker, { applyThemeToHtmlResponse, browserHtmlHeaders } from "./index.ts";
import { gzipSync } from "node:zlib";

function makeEnv(objects = {}) {
  return {
    SITE_TITLE: "Nova Scotia FOIPOP Records",
    PUBLIC_BASE_URL: "https://nsfoi.ca",
    DB: {
      prepare() {
        return {
          bind() { return this; },
          async first() { return null; },
          async all() { return { results: [] }; },
        };
      },
    },
    PUBLIC_OBJECTS: {
      async get(key) {
        const val = objects[key];
        if (val === undefined) return null;
        if (val instanceof Uint8Array) {
          return {
            body: new ReadableStream({ start(c) { c.enqueue(val); c.close(); } }),
            size: val.byteLength,
            etag: '"abc"',
            async text() { return new TextDecoder().decode(val); },
          };
        }
        const text = typeof val === "string" ? val : JSON.stringify(val);
        return {
          body: new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode(text)); c.close(); } }),
          size: text.length,
          async text() { return text; },
        };
      },
      async head() { return null; },
    },
  };
}

test("/theme sets nsfoi_theme cookie, blocks external open redirects, and stamps data-theme on HTML", async () => {
  const res = await worker.fetch(new Request("https://nsfoi.ca/theme?mode=light&next=/methods"), makeEnv());
  assert.equal(res.status, 303);
  assert.equal(res.headers.get("location"), "/methods");
  assert.match(res.headers.get("set-cookie") ?? "", /nsfoi_theme=light/);

  const badNext = await worker.fetch(new Request("https://nsfoi.ca/theme?mode=dark&next=//evil.example/x"), makeEnv());
  assert.equal(badNext.status, 303);
  assert.equal(badNext.headers.get("location"), "/");

  const clear = await worker.fetch(new Request("https://nsfoi.ca/theme?mode=auto&next=/datasets"), makeEnv());
  assert.match(clear.headers.get("set-cookie") ?? "", /Max-Age=0/);

  const themed = await worker.fetch(
    new Request("https://nsfoi.ca/methods", { headers: { cookie: "nsfoi_theme=light" } }),
    makeEnv(),
  );
  const html = await themed.text();
  assert.match(html, /<html lang="en-CA" data-theme="light">/);
  assert.match(themed.headers.get("vary") ?? "", /Cookie/i);
  assert.doesNotMatch(html, /<script/i);
});

test("/theme only ever redirects within this site", async () => {
  const location = async (next) => {
    const res = await worker.fetch(new Request(`https://nsfoi.ca/theme?mode=dark&next=${encodeURIComponent(next)}`), makeEnv());
    assert.equal(res.status, 303);
    return res.headers.get("location");
  };
  const hostile = [
    "https://evil.example", "http:evil.example", "javascript:alert(1)", "evil.example", "",
    "//evil.example", "///evil.example", " //evil.example", "\\evil.example", "\\\\evil.example",
    "/\\evil.example", "/\\/evil.example", "/\t/evil.example", "/\n/evil.example", "/\r/evil.example",
    "\t//evil.example", "/\0/evil.example", "/ok\\..\\evil.example", "/\x7f/evil.example",
  ];
  for (const next of hostile) assert.equal(await location(next), "/", JSON.stringify(next));

  const local = ["/", "/methods", "/records?q=a%20b&sort=oldest#top", "/records/ab-cd.txt", "/records?u=https://example.org/x",
    "/.//evil.example", "/x/..//evil.example"];
  for (const next of local) {
    const target = await location(next);
    assert.equal(target, next);
    assert.equal(new URL(target, "https://nsfoi.ca/theme").origin, "https://nsfoi.ca", next);
  }
});

test("/datasets and /api/datasets filter tables, handle empty R2 gracefully, and stay CSP-clean", async () => {
  const emptyRes = await worker.fetch(new Request("https://nsfoi.ca/datasets"), makeEnv());
  assert.equal(emptyRes.status, 200);
  assert.match(await emptyRes.text(), /not loaded in this environment yet/);

  const catalog = {
    total: 2,
    items: [
      {
        dataset_id: "2h5x-xg78-p0002", asset_id: "2h5x-xg78", page_number: 2,
        request_number: "2022-00111-AGR", department: "AGR, Agriculture", year: "2022",
        caption: "Planned Harness Racing Budget 2022", headers: ["Budget Line Items", "Proposed for 2022"],
        rows: 10, cols: 2, status: "clean", sum_ok: true,
        official_pdf_url: "https://openinformation.novascotia.ca/download/2h5x-xg78/application%2Fpdf",
      },
      {
        dataset_id: "r62b-fhp9-p0031", asset_id: "r62b-fhp9", page_number: 31,
        request_number: "2020-20104-TIR", department: "TIR, Transportation", year: "2020",
        caption: "Highway Salt Tonnage by Depot", headers: ["Depot", "Tonnes"],
        rows: 32, cols: 4, status: "needs_visual_check", sum_ok: null,
        official_pdf_url: "https://openinformation.novascotia.ca/download/r62b-fhp9/application%2Fpdf",
      },
    ],
  };
  const env = makeEnv({ "exports/datasets-catalog.json": catalog });
  const htmlRes = await worker.fetch(new Request("https://nsfoi.ca/datasets?q=budget&status=reconciled"), env);
  assert.equal(htmlRes.status, 200);
  const html = await htmlRes.text();
  assert.match(html, /Planned Harness Racing Budget 2022/);
  assert.match(html, /Totals checked/);
  assert.doesNotMatch(html, /Highway Salt Tonnage/);
  assert.doesNotMatch(html, /\sstyle="/i);
  assert.doesNotMatch(html, /<script/i);

  const apiRes = await worker.fetch(new Request("https://nsfoi.ca/api/datasets?q=salt"), env);
  const data = await apiRes.json();
  assert.equal(data.total_matching, 1);
  assert.equal(data.results[0].dataset_id, "r62b-fhp9-p0031");
});

test("/visuals, /api/visuals, and /visuals/plates stream safe AVIFs and refuse traversal", async () => {
  const catalog = {
    total: 2,
    items: [
      {
        page_id: "foipop-page:2jii-hze4:p0106", asset_id: "2jii-hze4", page_number: 106,
        request_number: "2021-00412-NRR", department: "NRR, Natural Resources", year: "2021",
        avif_rel: "2jii-hze4/p0106.avif", visual_subtype: "map",
        caption: "Crown land parcel site plan sketch", width: 1236, height: 1600,
        official_pdf_url: "https://openinformation.novascotia.ca/download/2jii-hze4/application%2Fpdf",
      },
      {
        page_id: "foipop-page:3nsu-kwpd:p0004", asset_id: "3nsu-kwpd", page_number: 4,
        request_number: "2023-00918-DPW", department: "DPW, Public Works", year: "2023",
        avif_rel: "3nsu-kwpd/p0004.avif", visual_subtype: "photo",
        caption: "Bridge abutment inspection photo", width: 1200, height: 900,
        official_pdf_url: "https://openinformation.novascotia.ca/download/3nsu-kwpd/application%2Fpdf",
      },
    ],
  };
  const fakeAvif = new Uint8Array([0, 0, 0, 28, 0x66, 0x74, 0x79, 0x70]);
  const env = makeEnv({
    "exports/visual-plates-catalog.json": catalog,
    "visual-plates/2jii-hze4/p0106.avif": fakeAvif,
  });

  const htmlRes = await worker.fetch(new Request("https://nsfoi.ca/visuals?type=map"), env);
  const html = await htmlRes.text();
  assert.match(html, /Crown land parcel site plan sketch/);
  assert.doesNotMatch(html, /Bridge abutment inspection photo/);
  assert.doesNotMatch(html, /\sstyle="/i);
  assert.doesNotMatch(html, /<script/i);

  const imgRes = await worker.fetch(new Request("https://nsfoi.ca/visuals/plates/2jii-hze4/p0106.avif"), env);
  assert.equal(imgRes.status, 200);
  assert.equal(imgRes.headers.get("content-type"), "image/avif");

  const traversal = await worker.fetch(new Request("https://nsfoi.ca/visuals/plates/..%2Fsecret/p0001.avif"), env);
  assert.equal(traversal.status, 404);
});

test("/datasets/<id>, .csv, .json, and /datasets/download/<pack>.zip stream tables and stay CSP-clean", async () => {
  const { gzipSync } = await import("node:zlib");
  const { createHash } = await import("node:crypto");
  const did = "2h5x-xg78-p0002";
  const sid = createHash("sha256").update(did).digest("hex").slice(0, 2);
  const shardPayload = {
    [did]: {
      dataset_id: did,
      asset_id: "2h5x-xg78",
      page_number: 2,
      request_number: "2022-00111-AGR",
      department: "AGR, Agriculture",
      year: "2022",
      caption: "Planned Harness Racing Budget 2022",
      headers: ["Item", "Amount"],
      rows: 2,
      cols: 2,
      status: "clean",
      sum_ok: true,
      official_pdf_url: "https://openinformation.novascotia.ca/download/2h5x-xg78/application%2Fpdf",
      csv: "Item,Amount\nTrack Maintenance,$45,000\nPurses,$120,000\n",
    },
  };
  const fakeZip = new Uint8Array([0x50, 0x4b, 0x03, 0x04]);
  const env = makeEnv({
    [`exports/dataset-shards/${sid}.json.gz`]: new Uint8Array(gzipSync(Buffer.from(JSON.stringify(shardPayload)))),
    "exports/packs/masked-v1/ns-foipop-tables-all-clean.zip": fakeZip,
  });

  const htmlRes = await worker.fetch(new Request(`https://nsfoi.ca/datasets/${did}`), env);
  assert.equal(htmlRes.status, 200);
  const html = await htmlRes.text();
  assert.match(html, /Track Maintenance/);
  assert.match(html, /<table class="data-table">/);
  assert.doesNotMatch(html, /\sstyle="/i);
  assert.doesNotMatch(html, /<script/i);

  const csvRes = await worker.fetch(new Request(`https://nsfoi.ca/datasets/${did}.csv`), env);
  assert.equal(csvRes.status, 200);
  assert.match(csvRes.headers.get("content-type") ?? "", /text\/csv/);
  assert.match(csvRes.headers.get("content-disposition") ?? "", /2h5x-xg78-p0002\.csv/);
  assert.match(await csvRes.text(), /Track Maintenance/);

  const jsonRes = await worker.fetch(new Request(`https://nsfoi.ca/datasets/${did}.json`), env);
  assert.equal(jsonRes.status, 200);
  const j = await jsonRes.json();
  assert.equal(j.dataset_id, did);
  assert.equal(j.rows.length, 2);

  const zipRes = await worker.fetch(new Request("https://nsfoi.ca/datasets/download/all-clean.zip"), env);
  assert.equal(zipRes.status, 200);
  assert.equal(zipRes.headers.get("content-type"), "application/zip");

  const badZip = await worker.fetch(new Request("https://nsfoi.ca/datasets/download/evil.zip"), env);
  assert.equal(badZip.status, 404);
});

test("/transparency, /api/transparency, and CSV exports render SVG charts and stay CSP-clean", async () => {
  const obs = {
    generated_at: "2026-12-09T00:00:00Z",
    summary: {
      total_releases: 6392, total_pages: 259637, redacted_releases: 3353,
      redacted_release_pct: 52.5, redacted_pages: 32585, redacted_page_pct: 12.6,
      total_redaction_boxes: 110692, total_tables: 16508, total_visual_plates: 752,
      departments_tracked: 81,
    },
    by_year: [{ year: "2026", releases: 733, pages: 31000, redacted_releases: 410, redacted_release_pct: 55.9, redacted_pages: 4200, redacted_page_pct: 13.5, boxes: 12000 }],
    by_department: [{ department: "Health and Wellness", releases: 620, pages: 40000, redacted_releases: 400, redacted_release_pct: 64.5, redacted_pages: 5000, redacted_page_pct: 12.5, boxes: 18000, top_exemption: "20(1)" }],
    by_exemption: [{ code: "20(1)", title: "Personal information", description: "Privacy.", releases: 2800, pages: 19000 }],
    top_redacted: [{ asset_id: "5526-xyzq", request_number: "2017-02933-HEA", department: "Health and Wellness", year: "2019", title: "Health Accord", pages: 111, redacted_pages: 13, redacted_pct: 11.7, boxes: 75, official_pdf_url: "https://openinformation.novascotia.ca/download/5526-xyzq/application%2Fpdf" }],
  };
  const env = makeEnv({
    "exports/transparency-observatory.json": obs,
    "exports/transparency/by-department.csv": "department,releases\nHealth and Wellness,620\n",
  });

  const htmlRes = await worker.fetch(new Request("https://nsfoi.ca/transparency?sort=rate"), env);
  assert.equal(htmlRes.status, 200);
  const html = await htmlRes.text();
  assert.match(html, /Nova Scotia FOIPOP Transparency Observatory/);
  assert.match(html, /<svg class="obs-svg"/);
  assert.match(html, /Health and Wellness/);
  assert.doesNotMatch(html, /\sstyle="/i);
  assert.doesNotMatch(html, /<script(?![^>]*src="\/assets\/transparency\.js")/i);

  const jsRes = await worker.fetch(new Request("https://nsfoi.ca/assets/transparency.js"), env);
  assert.equal(jsRes.status, 200);
  assert.match(jsRes.headers.get("content-type") ?? "", /javascript/);

  const apiRes = await worker.fetch(new Request("https://nsfoi.ca/api/transparency"), env);
  assert.equal(apiRes.status, 200);
  const data = await apiRes.json();
  assert.equal(data.summary.total_releases, 6392);

  const csvRes = await worker.fetch(new Request("https://nsfoi.ca/transparency/by-department.csv"), env);
  assert.equal(csvRes.status, 200);
  assert.match(csvRes.headers.get("content-type") ?? "", /text\/csv/);
  assert.match(await csvRes.text(), /Health and Wellness,620/);

  const badCsv = await worker.fetch(new Request("https://nsfoi.ca/transparency/secret.csv"), env);
  assert.equal(badCsv.status, 404);
});

test("www.foipop.com redirects 301 to foipop.com and compact mode serves robots.txt, llms.txt & sitemap.xml", async () => {
  const redir = await worker.fetch(new Request("https://www.foipop.com/records/2sqg-h45i?x=1"), makeEnv());
  assert.equal(redir.status, 301);
  assert.equal(redir.headers.get("location"), "https://foipop.com/records/2sqg-h45i?x=1");

  const compactEnv = {
    ...makeEnv({ "exports/sitemap.xml": '<?xml version="1.0"?><urlset></urlset>' }),
    PUBLIC_SERVING_MODE: "compact",
    PUBLIC_BASE_URL: "https://foipop.com",
  };
  const robots = await worker.fetch(new Request("https://foipop.com/robots.txt"), compactEnv);
  assert.equal(robots.status, 200);
  const robotsTxt = await robots.text();
  assert.match(robotsTxt, /User-agent: OAI-SearchBot\nAllow: \//);
  assert.match(robotsTxt, /User-agent: PerplexityBot\nAllow: \//);
  assert.match(robotsTxt, /User-agent: Bytespider\nDisallow: \//);
  assert.match(robotsTxt, /Disallow: \/api\/search/);
  assert.match(robotsTxt, /Sitemap: https:\/\/foipop\.com\/sitemap\.xml/);

  const llms = await worker.fetch(new Request("https://foipop.com/llms.txt"), compactEnv);
  assert.equal(llms.status, 200);
  const llmsText = await llms.text();
  assert.match(llmsText, /Nova Scotia FOIPOP Records/);
  for (const needle of ["/api/search?q=", "/openapi.json", "/mcp"]) assert.ok(llmsText.includes(needle), needle);

  const sitemap = await worker.fetch(new Request("https://foipop.com/sitemap.xml"), compactEnv);
  assert.equal(sitemap.status, 200);
  assert.match(sitemap.headers.get("content-type") ?? "", /application\/xml/);
});

test("TMC lockup SVG assets serve with official brand colours", async () => {
  const light = await worker.fetch(new Request("https://nsfoi.ca/assets/tmc-lockup.svg"), makeEnv());
  assert.equal(light.status, 200);
  assert.match(light.headers.get("content-type") ?? "", /^image\/svg\+xml/);
  const lightSvg = await light.text();
  assert.ok(lightSvg.includes("#0f3d6e") && lightSvg.includes("#e8702a"));

  const dark = await worker.fetch(new Request("https://nsfoi.ca/assets/tmc-lockup-dark.svg"), makeEnv());
  assert.equal(dark.status, 200);
  assert.match(dark.headers.get("content-type") ?? "", /^image\/svg\+xml/);
  const darkSvg = await dark.text();
  assert.ok(darkSvg.includes("#edf3fa") && darkSvg.includes("#e8702a"));

  // Stacked footer mark: same official paths, TMC over "Solutions".
  const stacked = await (await worker.fetch(new Request("https://nsfoi.ca/assets/tmc-stacked.svg"), makeEnv())).text();
  assert.ok(stacked.includes("#0f3d6e") && stacked.includes("#e8702a") && stacked.includes("<title id=\"title\">TMC Solutions</title>"));
  const stackedDark = await worker.fetch(new Request("https://nsfoi.ca/assets/tmc-stacked-dark.svg"), makeEnv());
  assert.equal(stackedDark.status, 200);
  assert.ok((await stackedDark.text()).includes("#edf3fa"));
  assert.equal((await worker.fetch(new Request("https://nsfoi.ca/assets/tmc-wide.svg"), makeEnv())).status, 404);
});

test("site footer carries the s.20(1) redacted TMC credit with no inline styles", async () => {
  for (const path of ["/", "/datasets", "/transparency"]) {
    const res = await worker.fetch(new Request(`https://nsfoi.ca${path}`), makeEnv());
    assert.equal(res.status, 200, path);
    const html = await res.text();
    const footer = html.slice(html.indexOf('<footer class="site-footer"'));
    assert.ok(footer.includes('<details class="tmc-credit__redact">'), path);
    assert.ok(footer.includes("s.20(1)"), path);
    assert.ok(footer.includes("example.org/#contact"), path);
    // v2 (#120): the un-redacted content is the stacked mark itself, linking to example.org.
    assert.match(footer, /<a class="tmc-credit__logo" href="https:\/\/example\.org\/"[^>]*><img[^>]+tmc-stacked\.svg[^>]+><img[^>]+tmc-stacked-dark\.svg/, path);
    assert.ok(!footer.includes("<script"), `${path} footer needs no JavaScript`);
    assert.ok(!/\sstyle=/.test(footer), `${path} footer has inline style`);
  }
});

test("theme never oscillates: every HTML response varies on Cookie and is not browser-fresh (#129)", async () => {
  const auto = await worker.fetch(new Request("https://nsfoi.ca/methods"), makeEnv());
  assert.match(auto.headers.get("vary") ?? "", /Cookie/i);
  assert.equal(auto.headers.get("cache-control"), "no-cache, no-transform");
  assert.doesNotMatch(await auto.text(), /<html[^>]*data-theme=/);

  const dark = await worker.fetch(new Request("https://nsfoi.ca/methods", { headers: { cookie: "nsfoi_theme=dark" } }), makeEnv());
  assert.match(dark.headers.get("vary") ?? "", /Cookie/i);
  assert.equal(dark.headers.get("cache-control"), "private, no-store, no-transform");
  assert.match(await dark.text(), /<html lang="en-CA" data-theme="dark">/);

  const json = browserHtmlHeaders(new Response("{}", { headers: { "content-type": "application/json", "cache-control": "public, max-age=60" } }), "dark");
  assert.equal(json.headers.get("cache-control"), "public, max-age=60");
});

test("gzipped record HTML is decoded and stamped with the cookie theme (#129)", async () => {
  const gz = gzipSync(Buffer.from('<!doctype html><html lang="en-CA"><body>record</body></html>'));
  const stored = new Response(gz, { headers: { "content-type": "text/html; charset=utf-8", "content-encoding": "gzip", "content-length": String(gz.length), etag: '"x"' } });
  const out = await applyThemeToHtmlResponse(stored, "dark", "GET");
  assert.equal(out.headers.get("content-encoding"), null);
  assert.equal(out.headers.get("etag"), null);
  assert.match(out.headers.get("vary") ?? "", /Cookie/i);
  assert.match(await out.text(), /<html lang="en-CA" data-theme="dark">/);
});

test("record-artifacts mirrors the v2 footer credit byte-for-byte (#120)", async () => {
  const { readFile } = await import("node:fs/promises");
  const root = new URL("../../../record-artifacts/", import.meta.url);
  const render = await readFile(new URL("src/render.ts", root), "utf8");
  const css = await readFile(new URL("record-artifact.css", root), "utf8");
  const served = await (await worker.fetch(new Request("https://nsfoi.ca/methods"), makeEnv())).text();
  const credit = served.match(/<div class="tmc-credit">[\s\S]*?<\/details><\/div>/)?.[0];
  assert.ok(credit, "served footer has the v2 credit");
  assert.ok(render.includes(credit), "render.ts SITE_FOOTER drifted from index.ts CREDIT_HTML");
  const source = await readFile(new URL("./index.ts", import.meta.url), "utf8");
  const creditCss = source.match(/const CREDIT_CSS = `([\s\S]*?)`;/)?.[1];
  assert.ok(creditCss, "CREDIT_CSS found in index.ts");
  assert.ok(css.includes(creditCss.trim()), "record-artifact.css drifted from index.ts CREDIT_CSS");
  assert.ok(!render.includes("credit-redact") && !css.includes("credit-redact"), "v1 credit left in record-artifacts");
});

test("/search redirects to /records with the query in every serving mode (#152)", async () => {
  for (const mode of ["legacy", "compact", "dual"]) {
    const env = { ...makeEnv(), PUBLIC_SERVING_MODE: mode };
    for (const path of ["/search?q=amherst&org=x", "/search/?q=amherst&org=x"]) {
      const res = await worker.fetch(new Request(`https://foipop.com${path}`), env);
      assert.equal(res.status, 302, `${mode} ${path}`);
      assert.equal(res.headers.get("location"), "/records?q=amherst&org=x", `${mode} ${path}`);
    }
  }
});
