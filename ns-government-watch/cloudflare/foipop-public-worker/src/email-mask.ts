// Anti-spam email masking for every public text output (#131).
//
// Records keep full names and their official PDF links; only the address itself is
// shortened, e.g. Alice.Carter@example.gov.test -> A***@e***.test and
// bob.vance@dept-ops.example.test -> b***@d***.test. D1 and the canonical SQLite stay
// unchanged, so search for a person's name keeps working; this runs on output only.

const HYPHENS = "\\u2010-\\u2015";
const HSPACE = "[ \\t\\u00a0\\u2000-\\u200a\\u202f]";
const LOCAL_CHAR = `[A-Za-z0-9._%+'${HYPHENS}-]`;
const LABEL = `[A-Za-z0-9](?:[A-Za-z0-9${HYPHENS}-]{0,61}[A-Za-z0-9])?`;

// Common TLDs accepted when OCR put spaces around the domain dots ("bremners . ca").
// Without spaces any alphabetic TLD counts.
const LOOSE_TLDS = new Set([
  "ca", "com", "net", "org", "gov", "edu", "mil", "int", "info", "biz", "io", "co", "us",
  "uk", "au", "nz", "ie", "fr", "de", "be", "nl", "ch", "eu", "me", "tv", "ai", "app", "dev"
]);
// Second-level suffixes kept whole when the domain has a further label in front.
const COMPOUND = /^(?:(?:gc|ns|nb|pe|nl|qc|on|mb|sk|ab|bc|yk|yt|nt|nu)\.ca|(?:gov|co|ac|org|net|ltd|plc|nhs)\.(?:uk|au|nz))$/i;

// Local part: an ordinary local part or a [REDACTED] block. Spaces may sit around "@"
// but a line break may not come before it (so "Cell 902-\n@example.gov.test" keeps 902);
// one line break after "@" is allowed. Domain dots may have horizontal space around them.
const EMAIL = new RegExp(
  `(?<![A-Za-z0-9._%+'${HYPHENS}-])(\\[REDACTED\\]|${LOCAL_CHAR}*[A-Za-z0-9]${LOCAL_CHAR}*)` +
  `(${HSPACE}*@${HSPACE}*(?:\\r?\\n${HSPACE}*)?)` +
  `(${LABEL}(?:${HSPACE}*\\.${HSPACE}*${LABEL})*${HSPACE}*\\.${HSPACE}*[A-Za-z]{2,24})(?![A-Za-z0-9])`,
  "g"
);
const STRICT = new RegExp(
  `(?<![A-Za-z0-9._%+'${HYPHENS}-])(\\[REDACTED\\]|${LOCAL_CHAR}*[A-Za-z0-9]${LOCAL_CHAR}*)` +
  `(@(?:\\r?\\n)?)(${LABEL}(?:\\.${LABEL})*\\.[A-Za-z]{2,24})(?![A-Za-z0-9])`,
  "g"
);
const SPACE_RUN = new RegExp(`${HSPACE}+`, "g");

function maskParts(local: string, at: string, domain: string): string {
  const labels = domain.replace(SPACE_RUN, "").split(".");
  const firstLocal = local === "[REDACTED]" ? local : `${/[A-Za-z0-9]/.exec(local)![0]}***`;
  let suffixLabels = 1;
  if (labels.length >= 3 && COMPOUND.test(labels.slice(-2).join("."))) suffixLabels = 2;
  const suffix = labels.slice(-suffixLabels).join(".");
  const newline = at.includes("\n") ? (at.includes("\r\n") ? "\r\n" : "\n") : "";
  return `${firstLocal}@${newline}${labels[0][0]}***.${suffix}`;
}

export function maskEmails(text: string): string {
  if (!text.includes("@")) return text;
  return text.replace(EMAIL, (match, local: string, at: string, domain: string) => {
    const spaced = SPACE_RUN.test(domain);
    SPACE_RUN.lastIndex = 0;
    if (spaced) {
      const tld = domain.slice(domain.lastIndexOf(".") + 1).trim().toLowerCase();
      // A spaced domain must end in a known TLD ("joe@nsgov. The" is not an address).
      if (!LOOSE_TLDS.has(tld)) return match.replace(STRICT, (_m, l: string, a: string, d: string) => maskParts(l, a, d));
    }
    return maskParts(local, at, domain);
  });
}

const TEXT_TYPE = /^(?:text\/|application\/(?:[a-z0-9.+-]*\+)?(?:json|xml|javascript|ld\+json|x-ndjson|csv)\b)/i;

export function isMaskableContentType(contentType: string | null): boolean {
  return Boolean(contentType && TEXT_TYPE.test(contentType.trim()));
}

// Masked bodies carry their own validator: the stored ETag plus this marker. Bump the
// marker whenever masking output changes so browsers drop copies cached before it.
export const MASK_ETAG_MARK = "-m1";

// The marker goes before an encoding suffix ("…-m1-gzip"), keeping encoding-specific tags.
const ENCODING_SUFFIX = /(-(?:identity|gzip))?("?)$/;

function maskedEtag(etag: string): string {
  return etag.replace(ENCODING_SUFFIX, (_m, enc = "", quote = "") => `${MASK_ETAG_MARK}${enc}${quote}`);
}

function storedEtag(tag: string): string | null {
  const re = new RegExp(`${MASK_ETAG_MARK}((?:-(?:identity|gzip))?"?)$`);
  return re.test(tag) ? tag.replace(re, "$1") : null;
}

// Translates a browser's If-None-Match back to stored validators. A validator without the
// mask marker names a copy cached before masking, so it is dropped (forcing a fresh body).
export function maskRequest(request: Request): Request {
  const inm = request.headers.get("if-none-match");
  if (!inm) return request;
  const kept = inm.split(",").map((v) => v.trim()).filter(Boolean).flatMap((v) => {
    if (v === "*") return [v];
    const stored = storedEtag(v);
    return stored ? [stored] : [];
  });
  const headers = new Headers(request.headers);
  if (kept.length) headers.set("if-none-match", kept.join(", "));
  else headers.delete("if-none-match");
  return new Request(request, { headers });
}

// No address can contain these, so a chunk may be cut just before one without splitting
// a match or changing the context either side of it sees.
const SAFE_CUT = /["<>(),;:=\/\\{}|!?#&*$^~`]/;
const HOLD_LIMIT = 1 << 20;

function safeCut(text: string): number {
  for (let i = text.length - 1; i > 0; i -= 1) {
    const c = text[i];
    if (SAFE_CUT.test(c)) return i;
    if (c === "\n" || c === "\r") {
      // A line break is a boundary unless it follows "@" (an address may wrap after "@").
      let j = i - 1;
      while (j >= 0 && /[ \t  -  \r]/.test(text[j])) j -= 1;
      if (j < 0 || text[j] !== "@") return i;
    }
  }
  return text.length >= HOLD_LIMIT ? text.length : 0;
}

// Streams text through maskEmails, holding back only the tail after the last safe cut.
export function maskTextStream(): TransformStream<string, string> {
  let carry = "";
  return new TransformStream<string, string>({
    transform(chunk, controller) {
      const text = carry + chunk;
      const cut = safeCut(text);
      carry = text.slice(cut);
      if (cut > 0) controller.enqueue(maskEmails(text.slice(0, cut)));
    },
    flush(controller) {
      if (carry) controller.enqueue(maskEmails(carry));
      carry = "";
    }
  });
}

// Rewrites a text response with emails masked, streaming: the body is never buffered whole.
// A gzip body stays gzip (decompressed, masked, recompressed); identity stays identity.
// D1 and R2 keep the original text; only what leaves the Worker is masked.
export async function maskResponse(response: Response, method = "GET"): Promise<Response> {
  if (!isMaskableContentType(response.headers.get("content-type"))) return response;
  const encoding = (response.headers.get("content-encoding") ?? "identity").trim().toLowerCase();
  if (encoding !== "identity" && encoding !== "gzip") return response;
  const headers = new Headers(response.headers);
  const etag = headers.get("etag");
  if (etag) headers.set("etag", maskedEtag(etag));
  const init = { status: response.status, statusText: response.statusText, headers };
  if (response.status === 204 || response.status === 304 || method === "HEAD" || !response.body) {
    if (response.body) await response.body.cancel().catch(() => {});
    if (method === "HEAD") headers.delete("content-length");
    return new Response(null, init);
  }
  headers.delete("content-length");
  const source = response.body;
  // Built on the first read, so nothing is pulled from storage before the client asks.
  let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;
  const body = new ReadableStream<Uint8Array>({
    async pull(controller) {
      if (!reader) {
        let piped: ReadableStream<Uint8Array> = encoding === "gzip" ? source.pipeThrough(new DecompressionStream("gzip")) : source;
        piped = piped
          .pipeThrough(new TextDecoderStream())
          .pipeThrough(maskTextStream())
          .pipeThrough(new TextEncoderStream());
        if (encoding === "gzip") piped = piped.pipeThrough(new CompressionStream("gzip"));
        reader = piped.getReader();
      }
      const { done, value } = await reader.read();
      if (done) controller.close();
      else controller.enqueue(value);
    },
    async cancel(reason) {
      if (reader) await reader.cancel(reason);
      else await source.cancel(reason);
    }
  }, { highWaterMark: 0 });
  // The body is already in its final encoding; the runtime must not re-encode it.
  return new Response(body, encoding === "gzip" ? { ...init, encodeBody: "manual" } as ResponseInit : init);
}
