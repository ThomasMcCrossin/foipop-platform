// #122 test-only worker: drives handleMcp over a chunked gzip body inside real workerd.
import { handleMcp } from "./mcp.ts";
export default { async fetch(req: Request) {
  let pulled = 0, cancelled = false;
  const raw = new Uint8Array(400000); for (let i = 0; i < raw.length; i += 65536) crypto.getRandomValues(raw.subarray(i, i + 65536));
  const big = raw.map((b) => 97 + (b % 26));
  const gz = new Uint8Array(await new Response(new Blob([big]).stream().pipeThrough(new CompressionStream("gzip"))).arrayBuffer());
  const dispatch = async (p: string) => {
    if (p.endsWith(".txt")) { let i = 0; return new Response(new ReadableStream({ pull(c) { if (i >= gz.length) return c.close(); pulled++; c.enqueue(gz.slice(i, i + 4096)); i += 4096; }, cancel() { cancelled = true; } }, { highWaterMark: 0 }), { headers: { "content-type": "text/plain", "content-encoding": "gzip" } }); }
    return new Response(JSON.stringify({ record_id: "r1" }), { headers: { "content-type": "application/json", "content-encoding": "gzip" } });
  };
  const call = (args: unknown) => handleMcp(new Request("https://x/mcp", { method: "POST", headers: { "content-type": "application/json", accept: "application/json, text/event-stream" }, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "get_foipop_record", arguments: args } }) }), dispatch as any);
  const r = await call({ record_id: "r1", format: "text", max_chars: 1000 });
  const j: any = await r.json();
  await new Promise((r) => setTimeout(r, 50)); // cancel reaches the source through pipeThrough, asynchronously
  const sc = j.result?.structuredContent;
  return Response.json({ status: r.status, len: sc?.text?.length, exact: sc?.text === new TextDecoder().decode(big.subarray(0, 1000)), next: sc?.next_text_offset, isError: j.result?.isError, err: j.error, pulled, chunks: Math.ceil(gz.length / 4096), cancelled });
} };
