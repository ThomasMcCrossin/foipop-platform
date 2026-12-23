import assert from "node:assert/strict";
import { test } from "node:test";
import { gzipSync } from "node:zlib";
import worker, { applyBetaBanner, applyFooterFeedback, betaBannerHtml } from "./index.ts";

const page = '<!doctype html><html lang="en-CA"><head><title>x</title></head><body class="r"><header class="site-header ui">NS-FOI</header></body></html>';
const html = (body, extra = {}) => new Response(body, { headers: { "content-type": "text/html; charset=utf-8", etag: '"abc"', ...extra } });

test("banner is off unless PUBLIC_BETA_BANNER is exactly 1", async () => {
  for (const flag of [undefined, "0", "true", ""]) {
    const out = await applyBetaBanner(html(page), { PUBLIC_BETA_BANNER: flag }, "GET", "/records/a");
    assert.equal(await out.text(), page);
  }
});

test("banner lands right after <body> with a pre-filled report link", async () => {
  const out = await applyBetaBanner(html(page), { PUBLIC_BETA_BANNER: "1" }, "GET", "/records/g7f6-bduy?q=x");
  const text = await out.text();
  assert.ok(text.includes(`<body class="r">${betaBannerHtml("/records/g7f6-bduy?q=x")}<header`));
  assert.match(text, /role="note"/);
  assert.match(text, /href="\/feedback\?page=%2Frecords%2Fg7f6-bduy%3Fq%3Dx"/);
  assert.match(text, /href="\/assets\/beta.css"/);
  assert.doesNotMatch(text, /style=/, "CSP style-src 'self' forbids inline styles");
  assert.equal(out.headers.get("etag"), null);
});

test("stored gzip record pages are decoded, bannered once, and re-emitted unencoded", async () => {
  const gz = html(gzipSync(page), { "content-encoding": "gzip" });
  const out = await applyBetaBanner(gz, { PUBLIC_BETA_BANNER: "1" }, "GET", "/records/a");
  assert.equal(out.headers.get("content-encoding"), null);
  const text = await out.text();
  assert.equal(text.split('class="beta-banner"').length, 2);
  const again = await applyBetaBanner(html(text), { PUBLIC_BETA_BANNER: "1" }, "GET", "/records/a");
  assert.equal((await again.text()).split('class="beta-banner"').length, 2);
});

test("non-HTML, HEAD and hostile return paths are safe", async () => {
  const jsonRes = new Response('{"a":1}', { headers: { "content-type": "application/json" } });
  assert.equal(await (await applyBetaBanner(jsonRes, { PUBLIC_BETA_BANNER: "1" }, "GET", "/api/x")).text(), '{"a":1}');
  assert.equal(await (await applyBetaBanner(html(page), { PUBLIC_BETA_BANNER: "1" }, "HEAD", "/")).text(), page);
  assert.match(betaBannerHtml("//evil.test/x"), /page=%2F"/);
  assert.doesNotMatch(betaBannerHtml('/"><script>'), /<script>/);
});

test("/assets/beta.css is served as CSS without touching D1", async () => {
  const res = await worker.fetch(new Request("https://fixture.test/assets/beta.css"), { PUBLIC_BETA_BANNER: "1" });
  assert.equal(res.status, 200);
  assert.match(res.headers.get("content-type"), /text\/css/);
  assert.match(await res.text(), /\.beta-banner\{/);
});

test("review fixes: 304s pass through untouched and a gzip early return drops the stored etag", async () => {
  const env = { PUBLIC_BETA_BANNER: "1" };
  const notModified = new Response(null, { status: 304, headers: { "content-type": "text/html; charset=utf-8", etag: '"abc"' } });
  const out = await applyBetaBanner(notModified, env, "GET", "/records/a");
  assert.equal(out.status, 304);
  const already = gzipSync(Buffer.from(page.replace("<body class=\"r\">", `<body class="r">${betaBannerHtml("/records/a")}`)));
  const again = await applyBetaBanner(html(already, { "content-encoding": "gzip", etag: '"sha256-x-gzip"' }), env, "GET", "/records/a");
  assert.equal(again.headers.get("content-encoding"), null);
  assert.equal(again.headers.get("etag"), null);
  assert.equal((await again.text()).split('class="beta-banner"').length, 2);
});

const E0 = { PUBLIC_BETA_BANNER: "0" };
test("footer carries one Report an issue link inside .wrap with the banner off, never hijacking card snippets", async () => {
  const withFooter = page.replace("</body>", '<main><blockquote class="result-snippet"><p>Hit</p><footer><span>Match</span></footer></blockquote></main><footer class="site-footer"><div class="wrap"><p>x</p></div></footer></body>');
  const plain = await (await applyFooterFeedback(html(withFooter), E0, "GET", "/records/g7f6-bduy")).text();
  assert.match(plain, /<p class="footer-feedback"><a href="\/feedback\?page=%2Frecords%2Fg7f6-bduy">Report an issue<\/a><\/p><\/div><\/footer>/);
  assert.match(plain, /<blockquote class="result-snippet"><p>Hit<\/p><footer><span>Match<\/span><\/footer><\/blockquote>/);
  assert.doesNotMatch(plain, /beta-banner/);
  const stored = await applyFooterFeedback(html(gzipSync(withFooter), { "content-encoding": "gzip" }), E0, "GET", "/records/g7f6-bduy");
  assert.equal(stored.headers.get("content-encoding"), null);
  const again = await (await applyFooterFeedback(html(plain), E0, "GET", "/records/g7f6-bduy")).text();
  assert.equal(again.split('class="footer-feedback"').length, 2);
  assert.equal(await (await applyFooterFeedback(html(withFooter), E0, "GET", "/feedback")).text(), withFooter);
});

test("footer link is only injected when the banner is explicitly 0", async () => {
  const withFooter = page.replace("</body>", '<footer class="site-footer"></footer></body>');
  for (const flag of [undefined, "1"]) assert.equal(await (await applyFooterFeedback(html(withFooter), { PUBLIC_BETA_BANNER: flag }, "GET", "/")).text(), withFooter);
});
