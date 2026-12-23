import test from "node:test";
import assert from "node:assert/strict";
import { gzipSync, gunzipSync } from "node:zlib";
import { maskEmails, maskRequest, maskResponse, isMaskableContentType } from "./email-mask.ts";

// Real shapes from the 259,637-page corpus audit (#131).
const CASES = [
  ["Alice.Carter@example.gov.test", "A***@e***.test"],
  ["bob.vance@dept-ops.example.test", "b***@d***.test"],
  ["mailto:Pat.Morgan@dept.example.org", "mailto:P***@d***.org"],
  ["alexb @ example.org", "a***@e***.org"],
  ["vance@dept-ops . example . org", "v***@d***.org"],
  ["Sam.Reed‑ops@unit.example.test", "S***@u***.test"],
  ["Dana.Miller@\nexample.gov.test", "D***@\ne***.test"],
  ["[REDACTED]@example.gov.test", "[REDACTED]@e***.test"],
  ["press.desk@Example.com", "p***@E***.com"],
  ["x@sub.example.net", "x***@s***.net"]
];
// Must survive untouched.
const KEEP = ["Cell 902-\n@example.gov.test", "tel 902-555-0155", "follow @nsgov and @NewsroomGC", "joe@nsgov. The end", "a@b"];

test("masks every audited address shape and leaves phones and handles alone", () => {
  for (const [input, expected] of CASES) assert.equal(maskEmails(input), expected, input);
  for (const text of KEEP) assert.equal(maskEmails(text), text, text);
});

test("only text content types are masked", () => {
  for (const t of ["text/html; charset=utf-8", "text/plain", "application/json", "application/ld+json", "text/csv", "application/x-ndjson"]) assert.ok(isMaskableContentType(t), t);
  for (const t of ["application/zip", "image/png", "application/pdf", null]) assert.ok(!isMaskableContentType(t), String(t));
});

function chunked(text, size) {
  const bytes = new TextEncoder().encode(text);
  let i = 0;
  return new ReadableStream({ pull(c) { if (i >= bytes.length) c.close(); else { c.enqueue(bytes.slice(i, i + size)); i += size; } } });
}

test("streamed bodies mask addresses split across any chunk boundary", async () => {
  const line = `{"from":"Alice.Carter@example.gov.test","cc":"vance@dept-ops . example . org","note":"Cell 902-\\n"}`;
  const text = `${line}\n${"é ".repeat(40)}${line}\nDana.Miller@\nexample.gov.test end`;
  const expected = maskEmails(text);
  for (const size of [1, 2, 3, 7, 16, 64, 4096]) {
    const res = await maskResponse(new Response(chunked(text, size), { headers: { "content-type": "application/json" } }));
    assert.equal(await res.text(), expected, `chunk size ${size}`);
  }
});

test("gzip bodies stay gzip, keep an encoding-specific masked ETag and pull nothing early", async () => {
  const text = "To: Dana.Miller@example.gov.test\n";
  let pulls = 0;
  const gz = gzipSync(text);
  const source = new ReadableStream({ pull(c) { pulls += 1; c.enqueue(new Uint8Array(gz)); c.close(); } }, { highWaterMark: 0 });
  const res = await maskResponse(new Response(source, { headers: { "content-type": "text/plain", "content-encoding": "gzip", "content-length": String(gz.length), etag: '"sha256-ab-gzip"' } }));
  assert.equal(pulls, 0, "nothing read before the client reads");
  assert.equal(res.headers.get("content-encoding"), "gzip");
  assert.equal(res.headers.get("content-length"), null);
  assert.equal(res.headers.get("etag"), '"sha256-ab-m1-gzip"');
  assert.equal(gunzipSync(Buffer.from(await res.arrayBuffer())).toString(), "To: D***@e***.test\n");
});

test("If-None-Match maps masked tags back and drops tags cached before masking", () => {
  const req = (inm) => maskRequest(new Request("https://x.test/", { headers: { "if-none-match": inm } })).headers.get("if-none-match");
  assert.equal(req('"sha256-ab-m1-gzip"'), '"sha256-ab-gzip"');
  assert.equal(req('W/"x-m1"'), 'W/"x"');
  assert.equal(req('"sha256-ab-gzip"'), null, "pre-masking copy must refetch");
  assert.equal(req("*"), "*");
});

test("HEAD and 304 carry the masked validator without a body", async () => {
  const head = await maskResponse(new Response("a@example.org", { headers: { "content-type": "text/plain", etag: '"t-identity"', "content-length": "13" } }), "HEAD");
  assert.equal(head.headers.get("etag"), '"t-m1-identity"');
  assert.equal(head.headers.get("content-length"), null);
  assert.equal(await head.text(), "");
  const nm = await maskResponse(new Response(null, { status: 304, headers: { "content-type": "text/plain", etag: '"t"' } }));
  assert.equal(nm.status, 304);
  assert.equal(nm.headers.get("etag"), '"t-m1"');
});

test("/methods explains the masking and that the official PDF is unaltered", async () => {
  const { methodsContent } = await import("./index.ts");
  const html = methodsContent();
  assert.match(html, /id="email-privacy"/);
  assert.match(html, /C\*\*\*@n\*\*\*\.ca/);
  assert.match(html, /official Nova Scotia PDF on every record page is unaltered/);
});

test("browsers get an HTML 404 page; API paths and machine clients keep JSON", async () => {
  const { friendlyErrorPage } = await import("./index.ts");
  const jsonErr = () => new Response(JSON.stringify({ error: "not_found" }), { status: 404, headers: { "content-type": "application/json" } });
  const browser = (path) => new Request(`https://foipop.com${path}`, { headers: { accept: "text/html,*/*" } });
  const page = friendlyErrorPage(browser("/records/nope-x"), new URL("https://foipop.com/records/nope-x"), "GET", jsonErr(), "auto", "/records/nope-x");
  assert.equal(page.status, 404);
  assert.match(page.headers.get("content-type"), /text\/html/);
  assert.match(await page.text(), /<h1>Page not found<\/h1>/);
  const api = friendlyErrorPage(browser("/api/records/x"), new URL("https://foipop.com/api/records/x"), "GET", jsonErr(), "auto", "/");
  assert.match(api.headers.get("content-type"), /json/);
  const curl = friendlyErrorPage(new Request("https://foipop.com/records/x"), new URL("https://foipop.com/records/x"), "GET", jsonErr(), "auto", "/");
  assert.match(curl.headers.get("content-type"), /json/);
});
