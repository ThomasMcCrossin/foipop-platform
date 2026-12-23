import assert from "node:assert/strict";
import { test } from "node:test";
import { DatabaseSync } from "node:sqlite";
import worker from "./index.ts";
import { FEEDBACK_TABLE_SQL, MAX_BODY_BYTES } from "./feedback.ts";

// A D1 stand-in backed by real SQLite so the table DDL and queries are exercised as written.
function d1() {
  const db = new DatabaseSync(":memory:");
  db.exec(FEEDBACK_TABLE_SQL);
  return {
    db,
    prepare(sql) {
      let args = [];
      const stmt = {
        bind(...a) { args = a; return stmt; },
        async first() { return db.prepare(sql.replace(/\?\d+/g, "?")).get(...args) ?? null; },
        async run() { db.prepare(sql.replace(/\?\d+/g, "?")).run(...args); return { success: true }; },
      };
      return stmt;
    },
  };
}

const envFor = (DB, extra = {}) => ({ SITE_TITLE: "t", PUBLIC_BASE_URL: "https://foipop.com", DB, PUBLIC_OBJECTS: { async get() { return null; } }, ...extra });
const rows = (DB) => DB.db.prepare("SELECT * FROM public_feedback_reports").all();
const post = (path, body, headers = {}) =>
  new Request(`https://foipop.com${path}`, { method: "POST", body, headers: { "cf-connecting-ip": "203.0.113.9", ...headers } });
const form = (o) => new URLSearchParams(o).toString();
const FORM = { "content-type": "application/x-www-form-urlencoded", origin: "https://foipop.com" };
const valid = { page_url: "/records/g7f6-bduy", pdf_page: "3", category: "OCR / reading mistake", details: "Table on page 3 says <b>good</b> but is scrambled", contact: "" };

test("GET /feedback pre-fills the page, lists categories, has a hidden honeypot and gets the banner", async () => {
  const res = await worker.fetch(new Request("https://foipop.com/feedback?page=%2Frecords%2Fg7f6-bduy&pdf_page=3", { headers: { accept: "text/html" } }), envFor(d1(), { PUBLIC_BETA_BANNER: "1" }));
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("cache-control"), "no-store, no-transform");
  assert.match(res.headers.get("content-security-policy"), /form-action 'self'/);
  const html = await res.text();
  assert.match(html, /<main id="main" class="wrap"><div class="prose">/);
  assert.match(html, /<form class="feedback-form" action="\/feedback" method="post">/);
  assert.match(html, /name="page_url"[^>]*value="\/records\/g7f6-bduy"/);
  assert.match(html, /name="pdf_page"[^>]*value="3"/);
  assert.match(html, /<option>Scrambled form or table<\/option>/);
  assert.match(html, /name="website"[^>]*tabindex="-1"/);
  assert.match(html, /class="beta-banner"/);
  assert.match(html, /class="feedback-actions"/);
});

test("page pre-fill refuses off-site and script-bearing values", async () => {
  for (const bad of ["https://evil.test/x", "//evil.test", '/x"><script>alert(1)</script>']) {
    const res = await worker.fetch(new Request(`https://foipop.com/feedback?page=${encodeURIComponent(bad)}`), envFor(d1()));
    const html = await res.text();
    assert.match(html, /name="page_url" type="text" maxlength="300" value="(|\/x&quot;&gt;&lt;script&gt;alert\(1\)&lt;\/script&gt;)"/);
    assert.doesNotMatch(html, /<script>/);
  }
});

test("form POST stores one row with a hashed IP and redirects to the thank-you page", async () => {
  const DB = d1();
  const res = await worker.fetch(post("/feedback", form(valid), FORM), envFor(DB));
  assert.equal(res.status, 303);
  assert.equal(res.headers.get("location"), "/feedback?sent=1&page=%2Frecords%2Fg7f6-bduy");
  const [row] = rows(DB);
  assert.equal(row.page_path, "/records/g7f6-bduy");
  assert.equal(row.pdf_page, "3");
  assert.equal(row.category, "OCR / reading mistake");
  assert.equal(row.contact, null);
  assert.match(row.ip_hash, /^[0-9a-f]{64}$/);
  assert.ok(!JSON.stringify(row).includes("203.0.113.9"), "raw IP is never stored");
  const thanks = await (await worker.fetch(new Request(`https://foipop.com${res.headers.get("location")}`), envFor(DB))).text();
  assert.match(thanks, /your report was received/);
  assert.match(thanks, /href="\/records\/g7f6-bduy"/);
});

test("JSON POST /api/feedback returns 201 with the report id", async () => {
  const DB = d1();
  const res = await worker.fetch(post("/api/feedback", JSON.stringify({ ...valid, pdf_page: 7 }), { "content-type": "application/json" }), envFor(DB));
  assert.equal(res.status, 201);
  const body = await res.json();
  assert.equal(body.ok, true);
  assert.equal(rows(DB)[0].id, body.id);
  assert.equal(rows(DB)[0].pdf_page, "7");
});

test("honeypot submissions look successful but store nothing", async () => {
  const DB = d1();
  const res = await worker.fetch(post("/feedback", form({ ...valid, website: "http://spam" }), FORM), envFor(DB));
  assert.equal(res.status, 303);
  assert.equal(rows(DB).length, 0);
});

test("invalid input re-renders the form escaped with a 400 and stores nothing", async () => {
  const DB = d1();
  const res = await worker.fetch(post("/feedback", form({ ...valid, category: "<script>x</script>" }), FORM), envFor(DB));
  assert.equal(res.status, 400);
  const html = await res.text();
  assert.match(html, /role="alert"/);
  assert.doesNotMatch(html, /<b>good<\/b>/, "details are echoed escaped");
  assert.match(html, /&lt;b&gt;good&lt;\/b&gt;/);
  const api = await worker.fetch(post("/api/feedback", JSON.stringify({ ...valid, page_url: "https://evil.test" }), { "content-type": "application/json" }), envFor(DB));
  assert.equal(api.status, 400);
  assert.equal(rows(DB).length, 0);
});

test("cross-origin posts, oversize bodies, odd content types and other methods are refused", async () => {
  const DB = d1();
  const env = envFor(DB);
  assert.equal((await worker.fetch(post("/feedback", form(valid), { ...FORM, origin: "https://evil.test" }), env)).status, 403);
  assert.equal((await worker.fetch(post("/feedback", form(valid), { ...FORM, origin: "null" }), env)).status, 403);
  assert.equal((await worker.fetch(post("/feedback", form({ ...valid, details: "x".repeat(MAX_BODY_BYTES) }), FORM), env)).status, 413);
  assert.equal((await worker.fetch(post("/feedback", "x", { "content-type": "text/plain" }), env)).status, 415);
  assert.equal((await worker.fetch(new Request("https://foipop.com/feedback", { method: "PUT", body: "x" }), env)).status, 405);
  assert.equal(rows(DB).length, 0);
});

test("ten reports per hour per connection, then 429", async () => {
  const DB = d1();
  const env = envFor(DB);
  for (let i = 0; i < 10; i++) {
    assert.equal((await worker.fetch(post("/api/feedback", JSON.stringify(valid), { "content-type": "application/json" }), env)).status, 201);
  }
  const res = await worker.fetch(post("/api/feedback", JSON.stringify(valid), { "content-type": "application/json" }), env);
  assert.equal(res.status, 429);
  assert.equal(rows(DB).length, 10);
});

test("the rate-limit query uses the ip_hash index", () => {
  const DB = d1();
  const plan = DB.db.prepare("EXPLAIN QUERY PLAN SELECT COUNT(*) AS n FROM public_feedback_reports WHERE ip_hash = ? AND created_at >= ?").all("a", "b");
  assert.match(plan.map((r) => r.detail).join(" "), /USING COVERING INDEX idx_public_feedback_reports_ip_created/);
});

test("a release D1 without the table answers 503, not a bare 500", async () => {
  const DB = { prepare() { return { bind() { return this; }, async first() { throw new Error("no such table: public_feedback_reports"); }, async run() { throw new Error("no such table"); } }; } };
  const res = await worker.fetch(post("/api/feedback", JSON.stringify(valid), { "content-type": "application/json" }), envFor(DB));
  assert.equal(res.status, 503);
});

test("review fixes: control characters in the page path, chunked oversize bodies and empty or cross-site origins are refused", async () => {
  const DB = d1();
  const env = envFor(DB);
  const tab = await worker.fetch(new Request("https://foipop.com/feedback?sent=1&page=%2F%09%2Fevil.test", { headers: { accept: "text/html" } }), env);
  assert.doesNotMatch(await tab.text(), /href="\/\s*\/evil\.test"/);
  assert.equal((await worker.fetch(post("/feedback", form({ ...valid, page_url: "/\t/evil.test" }), FORM), env)).status, 400);
  const big = new TextEncoder().encode(form({ ...valid, details: "x".repeat(MAX_BODY_BYTES) }));
  const chunked = new ReadableStream({ start(c) { for (let i = 0; i < big.length; i += 1024) c.enqueue(big.slice(i, i + 1024)); c.close(); } });
  const res = await worker.fetch(new Request("https://foipop.com/api/feedback", { method: "POST", body: chunked, duplex: "half", headers: { "content-type": "application/x-www-form-urlencoded", origin: "https://foipop.com" } }), env);
  assert.equal(res.status, 413);
  assert.equal((await worker.fetch(post("/feedback", form(valid), { ...FORM, origin: "" }), env)).status, 403);
  const { origin, ...noOrigin } = FORM;
  assert.equal((await worker.fetch(post("/feedback", form(valid), { ...noOrigin, "sec-fetch-site": "cross-site" }), env)).status, 403);
  assert.equal((await worker.fetch(post("/feedback", form(valid), { ...FORM, "content-length": "abc" }), env)).status, 415);
  assert.equal(rows(DB).length, 0);
});

const MAIL = { RESEND_API_KEY: "re_synthetic_key", FEEDBACK_FROM_EMAIL: " from@example.org ", FEEDBACK_TO_EMAIL: "to@example.org\n" };
/** Submit one report with a stubbed mail API; returns what was sent and logged once waitUntil settles. */
async function submitWithMail(t, env, answer = () => new Response("{}", { status: 200 })) {
  const sent = [], logs = [], pending = [];
  t.mock.method(globalThis, "fetch", async (url, init) => { sent.push({ url: String(url), body: JSON.parse(init.body) }); return answer(); });
  t.mock.method(console, "error", (...args) => { logs.push(args.join(" ")); });
  const DB = d1();
  const res = await worker.fetch(post("/api/feedback", JSON.stringify({ ...valid, contact: "reader@example.org" }), { "content-type": "application/json" }),
    envFor(DB, env), { waitUntil: (p) => pending.push(p) });
  await Promise.all(pending);
  assert.equal(res.status, 201);
  assert.equal(rows(DB).length, 1, "the report is stored whatever happens to the email");
  for (const secret of [MAIL.RESEND_API_KEY, "from@example.org", "to@example.org", "reader@example.org", "scrambled"]) assert.ok(!logs.join("\n").includes(secret), secret);
  return { sent, logs };
}

test("feedback email uses the configured addresses and site host", async (t) => {
  const { sent, logs } = await submitWithMail(t, { ...MAIL, PUBLIC_BASE_URL: "https://records.example.org" });
  assert.equal(sent.length, 1);
  assert.equal(sent[0].body.from, "from@example.org");
  assert.deepEqual(sent[0].body.to, ["to@example.org"]);
  assert.equal(sent[0].body.subject, "records.example.org report: OCR / reading mistake");
  assert.deepEqual(logs, []);
});

test("an unset address skips the email and names the missing variable", async (t) => {
  for (const name of ["FEEDBACK_FROM_EMAIL", "FEEDBACK_TO_EMAIL"]) await t.test(name, async (t) => {
    const { sent, logs } = await submitWithMail(t, { ...MAIL, [name]: "  " });
    assert.equal(sent.length, 0);
    assert.equal(logs.length, 1);
    assert.match(logs[0], new RegExp(name));
  });
  await t.test("no key: silent", async (t) => {
    const { sent, logs } = await submitWithMail(t, {});
    assert.deepEqual([sent, logs], [[], []]);
  });
});

test("a rejected email is logged by status only", async (t) => {
  const { logs } = await submitWithMail(t, MAIL, () => new Response("to@example.org is not verified", { status: 500 }));
  assert.equal(logs.length, 1);
  assert.match(logs[0], /500/);
});

test("a network error sending the email is logged", async (t) => {
  const { logs } = await submitWithMail(t, MAIL, () => { throw new TypeError("connect failed for to@example.org"); });
  assert.equal(logs.length, 1);
  assert.match(logs[0], /feedback email failed/);
});
