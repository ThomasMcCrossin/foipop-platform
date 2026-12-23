// Local synthetic fixture only. Uses D's schema, never opens a corpus database.
import { DatabaseSync } from "node:sqlite";
import { readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { gzipSync } from "node:zlib";
import { canonicalJson } from "./compact-integrity.ts";

export const hash = (value) => createHash("sha256").update(value).digest("hex");
export const schemaPath = process.env.COMPACT_SCHEMA_PATH ?? new URL("../../../schema/public_compact_d1.sql", import.meta.url);
export function insert(db, table, row) {
  const keys = Object.keys(row);
  db.prepare(`INSERT INTO ${table} (${keys.join(",")}) VALUES (${keys.map(() => "?").join(",")})`).run(...Object.values(row));
}

export function fixture({ long = false } = {}) {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(schemaPath, "utf8"));
  const objects = new Map();
  const calls = [], queries = [];
  let payloadPulls = 0, payloadCancels = 0;
  const addObject = (bytes, content_type, content_encoding = "identity", logical = bytes) => {
    bytes = Buffer.from(bytes); logical = Buffer.from(logical);
    const digest = hash(bytes), key = `objects/sha256/${digest}`;
    objects.set(key, { bytes, content_type, content_encoding, sha256: digest });
    return { object_key: key, sha256: digest, byte_size: bytes.length, content_type, content_encoding, logical_sha256: hash(logical), logical_byte_size: logical.length };
  };
  const formats = (text, type) => [addObject(text, type), addObject(gzipSync(text), type, "gzip", text)];
  const releaseId = "compact-test-release";
  const quality = { status: "unresolved", public_warning: ["Some extracted text may contain errors."], ocr_quality: "uncertain", confidence_bucket: "low" };
  // A plain long source fixture proves the response is complete, not client-loaded.
  const source = "Long source paragraph " + "measured evidence ".repeat(long ? 180000 : 80) + " TAILNEEDLE";
  const css = addObject("body{font:100%/1.6 system-ui;margin:0}main{max-inline-size:75ch;margin-inline:auto;padding:1rem;overflow-wrap:break-word}section{min-inline-size:0}.table-scroll{overflow:auto}table{border-collapse:collapse}td,th{padding:.5rem}a{color:inherit}:focus-visible{outline:3px solid currentColor}:target{scroll-margin-block-start:1rem}@media print{.table-scroll{overflow:visible}}", "text/css; charset=utf-8");
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Complete record</title><link rel="stylesheet" href="/records/asset-1/objects/${css.sha256}"></head><body><main><h1>Complete record</h1><p>Some extracted text may contain errors.</p><p><a href="https://example.test/source">Official source page</a> <a href="https://example.test/source.pdf">Official PDF</a></p><nav aria-label="Contents"><a href="#stable-text">Text</a> <a href="#stable-table">Table</a> <a href="#stable-tail">End</a></nav><section id="stable-text"><h2>Document text</h2><p>${source}</p></section><section id="stable-table"><h2>Measurements</h2><div class="table-scroll" role="region" aria-label="Measurements" tabindex="0"><table><caption>Measurements</caption><thead><tr><th scope="col">Reading</th><th scope="col">Status</th></tr></thead><tbody><tr><td>1,200 mg/L</td><td>printed</td></tr><tr><td>[redacted]</td><td>redacted</td></tr></tbody></table></div></section><section id="stable-tail"><h2>End of record</h2><p>TAILNEEDLE</p><details><summary>Provenance</summary><p>Source PDF, physical page 3.</p></details></section></main></body></html>`;
  const json = JSON.stringify({ schema: "foipop.record-artifact/v1", record_id: "asset-1", artifact_version: hash("source"), blocks: [{ id: "stable-text", content: { text: source } }] });
  // A record-scoped table dataset, one revision, mirroring the frozen
  // foipop.table-dataset/v1 shape (verified cell + residual slot, never a guess).
  const datasetDoc = {
    schema: "foipop.table-dataset/v1", dataset_id: "ds-fixture", record_id: "asset-1", block_id: "stable-table",
    official_source_url: null, official_pdf_url: null, title: "Table, PDF page 3",
    parts: [{ id: "part-0", page_number: 3, pdf_sha256: hash("pdf"), bbox: [0.1, 0.2, 0.9, 0.6],
      transform: { mediabox: [0, 0, 612, 792], cropbox: [0, 0, 612, 792], rotation: 0 } }],
    row_count: 1, column_count: 2,
    cells: [
      { id: "cell-0", part: "part-0", row: 0, column: 0, rowspan: 1, colspan: 1, role: "column_header", headers: [], unit: "", source_bbox: [0.1, 0.2, 0.5, 0.3], raw: "Reading", value: null, state: "present", basis: "printed", verification: "verified", reason: null, witnesses: [
        { ancestry: "pdf_text_layer", tool: { name: "pdfplumber", version: "0.11.4" }, read: "Reading", receipt_sha256: hash("r1") },
        { ancestry: "raster_ocr", tool: { name: "tesseract", version: "5.3.4" }, read: "Reading", receipt_sha256: hash("r2") }] },
      { id: "cell-1", part: "part-0", row: 0, column: 1, rowspan: 1, colspan: 1, role: "data", headers: ["cell-0"], unit: "", source_bbox: [0.5, 0.2, 0.9, 0.3], raw: "", value: null, state: "unresolved", basis: "unresolved", verification: "residual", reason: "mask_contact", witnesses: [] }
    ], notes: [], coverage: { total: 2, verified: 1, unverified: 0, residual: 1 }
  };
  const datasetJson = Buffer.from(JSON.stringify(datasetDoc, null, 2));
  const datasetCsv = Buffer.from("row,column,role,raw,value,verification,reason,source_page\n1,0,column_header,Reading,,verified,,3\n1,1,data,,,residual,mask_contact,3\n");
  // The optional wide view exists only for a complete unspanned grid; the residual slot
  // is the residual wording, never a number, 0 or blank (WP6 owns the exact bytes).
  const datasetWideCsv = Buffer.from("Reading,Column 2\nReading,not verified \u2014 see PDF p.3\n");
  const datasetRevision = hash(canonicalJson(datasetDoc) + "\n");
  // The table's own page (format `html`), pre-rendered by the producer; the Worker streams it.
  const datasetPage = Buffer.from(`<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Table | NS-FOI</title><link rel="stylesheet" href="/records/asset-1/objects/${css.sha256}"></head><body><main><h1>Table, PDF page 3</h1><a href="/records/asset-1#table-ds-fixture">Back to the record</a><table><caption>Table</caption><tr><th scope="col">Reading</th></tr><tr><td>not verified \u2014 see PDF p.3</td></tr></table><a href="/records/asset-1/datasets/ds-fixture/${datasetRevision}.csv" download>Download CSV</a></main></body></html>`);
  const dataset = { dataset_id: datasetDoc.dataset_id, revision: datasetRevision, title: datasetDoc.title,
    formats: { json: formats(datasetJson, "application/json; charset=utf-8"), long_csv: formats(datasetCsv, "text/csv; charset=utf-8"),
      wide_csv: formats(datasetWideCsv, "text/csv; charset=utf-8"), html: formats(datasetPage, "text/html; charset=utf-8") } };
  const metadata = { title: "Complete record", request_number: "REQ-123-XYZ", organization: "Health", published_date: "2026-01-01" };
  const base = {
    record_id: "asset-1", source_artifact_version: hash("source"), search_version: hash("search"),
    official_source_url: "https://example.test/source", official_pdf_url: "https://example.test/source.pdf", quality, metadata,
    formats: { html: formats(html, "text/html; charset=utf-8"), text: formats(source, "text/plain; charset=utf-8"), json: formats(json, "application/json; charset=utf-8") }, assets: [css], datasets: [dataset]
  };
  const recordVersion = hash(canonicalJson(base) + "\n");
  const manifest = { schema: "foipop.compact-record/v2", ...base, artifact_version: recordVersion, record_hash: recordVersion };
  const root = addObject(canonicalJson(manifest) + "\n", "application/json; charset=utf-8");
  const control = { schema: "foipop.compact-store/v2", release_id: releaseId, schema_sha256: hash(readFileSync(schemaPath)), input_generation_sha256: hash("generation"), sealed_payload_sha256: hash("seal"), manifest_key: `objects/sha256/${hash("release manifest")}`, manifest_sha256: hash("release manifest") };
  const sentinel = Buffer.from(canonicalJson(control) + "\n");
  const sentinelKey = `releases/${releaseId}/release-sentinel.json`;
  objects.set(sentinelKey, { bytes: sentinel, content_type: "application/json", content_encoding: "identity", sha256: hash(sentinel) });
  insert(db, "public_releases", { release_id: releaseId, schema_sha256: control.schema_sha256, input_generation_sha256: control.input_generation_sha256, sealed_payload_sha256: control.sealed_payload_sha256, manifest_key: control.manifest_key, manifest_sha256: control.manifest_sha256, sentinel_key: sentinelKey, sentinel_sha256: hash(sentinel), manifest_json: canonicalJson(control), status: "active", created_at: "2026-01-01T00:00:00Z" });
  const evidence = { release_id: releaseId, worker_release_id: releaseId, d1_release_id: releaseId, r2_release_id: releaseId, worker_deployment_id: "fixture-deployment", sealed_payload_sha256: control.sealed_payload_sha256, manifest_sha256: control.manifest_sha256, verified_at: "2026-01-01T00:01:00Z", verification_status: "verified" };
  const receipt = { receipt_id: "fixture-receipt", release_id: releaseId, prior_release_id: null, worker_deployment_id: "fixture-deployment", sealed_payload_sha256: control.sealed_payload_sha256, action: "activate", created_at: "2026-01-01T00:02:00Z", deployment_evidence_sha256: hash(canonicalJson(evidence)), verification_sha256: hash("verification"), prior_receipt_sha256: null };
  insert(db, "public_release_receipts", { ...receipt, receipt_sha256: hash(canonicalJson(receipt)), raw_json: canonicalJson(receipt) });
  insert(db, "public_release_verifications", { verification_id: "fixture-verification", release_id: releaseId, worker_deployment_id: "fixture-deployment", deployment_evidence_sha256: receipt.deployment_evidence_sha256, verification_sha256: receipt.verification_sha256, verified_at: evidence.verified_at, evidence_json: canonicalJson(evidence) });
  insert(db, "public_release_leases", { lease_id: "fixture-lease", holder: "fixture", release_id: releaseId, token_sha256: hash("lease"), acquired_at: "2026-01-01T00:00:00Z", expires_at: "2026-01-01T01:00:00Z", released_at: "2026-01-01T00:03:00Z", status: "released" });
  insert(db, "public_release_state", { state_key: 1, active_release_id: releaseId, prior_release_id: null, worker_deployment_id: "fixture-deployment", activation_receipt_id: "fixture-receipt", activated_at: receipt.created_at });
  const record = { record_id: "asset-1", artifact_version: recordVersion, search_version: base.search_version, title: "Complete record", request_number: "REQ-123-XYZ", organization: "Health", published_date: "2026-01-01", official_source_url: manifest.official_source_url, official_pdf_url: manifest.official_pdf_url, quality_json: canonicalJson(quality), record_hash: recordVersion, artifact_manifest_key: root.object_key, artifact_manifest_sha256: root.sha256 };
  for (const [rid, version, count] of [["asset-1", base.search_version, 2], ["asset-1", hash("old-search"), 1], ["shell-2", base.search_version, 0]])
    insert(db, "record_search_sets", { record_id: rid, search_version: version, contract: "fixture", segment_count: count });
  insert(db, "records", record);
  insert(db, "release_records", { release_id: releaseId, record_id: record.record_id, artifact_version: recordVersion });
  const shellBase = { ...base, record_id: "shell-2", metadata: { ...metadata, title: "Metadata only", request_number: "FOI-9999" }, formats: {}, assets: [], datasets: [] };
  const shellVersion = hash(canonicalJson(shellBase) + "\n");
  const shell = { schema: manifest.schema, ...shellBase, artifact_version: shellVersion, record_hash: shellVersion };
  const shellRoot = addObject(canonicalJson(shell) + "\n", "application/json; charset=utf-8");
  insert(db, "records", { ...record, record_id: "shell-2", ...shellBase.metadata, artifact_version: shellVersion, record_hash: shellVersion, artifact_manifest_key: shellRoot.object_key, artifact_manifest_sha256: shellRoot.sha256 });
  insert(db, "release_records", { release_id: releaseId, record_id: "shell-2", artifact_version: shellVersion });
  insert(db, "records", { ...record, artifact_version: hash("old"), search_version: hash("old-search"), title: "Superseded version" });
  const seg = (id, version, ordinal, body) => insert(db, "record_search_segments", { id, record_id: "asset-1", search_version: version, ordinal, first_block_id: "stable-text", last_block_id: "stable-tail", content_layer: "mixed", anchor_map_json: JSON.stringify([[0, "stable-text"], [body.indexOf("tailneedle"), "stable-tail"]].filter(([n]) => n >= 0)), body, text_sha256: hash(body) });
  seg(1, base.search_version, 0, "selected source ".repeat(100) + " tailneedle");
  seg(2, base.search_version, 1, "tailneedle repeated second segment");
  seg(3, hash("old-search"), 0, "obsoleteonlyterm");
  for (const r of [record, { ...record, record_id: "shell-2", artifact_version: shellVersion }]) {
    for (const [facet, value] of [["source_type", "foipop"], ["organization", "Health"], ["public_warning", "Some extracted text may contain errors."], ["ocr_quality", "uncertain"], ["confidence_bucket", "low"]])
      insert(db, "record_facets", { record_id: r.record_id, artifact_version: r.artifact_version, facet, value });
  }
  const payloadKeys = new Set(Object.values(manifest.formats).flat().map((d) => d.object_key));
  const r2Object = (key, body) => {
    calls.push({ key, body });
    const object = objects.get(key);
    if (!object) return null;
    let offset = 0;
    return { size: object.bytes.length, httpMetadata: { contentType: object.content_type, contentEncoding: object.content_encoding === "identity" ? undefined : object.content_encoding }, customMetadata: { sha256: object.sha256 },
      text() { throw Error("whole-object .text() is forbidden"); }, json() { throw Error("whole-object .json() is forbidden"); },
      ...(body ? { body: new ReadableStream({ pull(controller) { if (payloadKeys.has(key)) payloadPulls++; if (offset >= object.bytes.length) { controller.close(); return; } controller.enqueue(object.bytes.subarray(offset, offset + 4096)); offset += 4096; }, cancel() { payloadCancels++; } }) } : {}) };
  };
  const env = { SITE_TITLE: "Nova Scotia FOIPOP Records", PUBLIC_BASE_URL: "https://fixture.test", PUBLIC_RELEASE_ID: releaseId, PUBLIC_SERVING_MODE: "compact", DB: {
    prepare(sql) { queries.push(sql); let args = []; return { bind(...values) { args = values; return this; }, async first() { return db.prepare(sql).get(...args) ?? null; }, async all() { return { results: db.prepare(sql).all(...args) }; } }; }
  }, PUBLIC_OBJECTS: { async get(key) { return r2Object(key, true); }, async head(key) { return r2Object(key, false); } } };
  return { db, env, objects, calls, queries, manifest, record, releaseId, sentinelKey, html, json, source, dataset, datasetDoc, datasetJson, datasetCsv, datasetWideCsv, datasetPage,
    base, shellBase, addObject, formats, stats: () => ({ payloadPulls, payloadCancels }), close: () => db.close() };
}

// --- foipop.compact-layout/v1 helpers (delta membership + R2 presentation index) ---------
export const FIXTURE_FACETS = (organization) => [["confidence_bucket", "low"], ["ocr_quality", "uncertain"],
  ["organization", organization], ["public_warning", "Some extracted text may contain errors."], ["source_type", "foipop"]];

/** A layout record: D1 row keyed by its content version, plus its v3 presentation manifest. */
export function layoutRecord(f, base) {
  const facets = FIXTURE_FACETS(base.metadata.organization);
  const content = { schema: "foipop.compact-content/v1", record_id: base.record_id, search_version: base.search_version,
    official_source_url: base.official_source_url, official_pdf_url: base.official_pdf_url, quality: base.quality,
    metadata: base.metadata, facets };
  const contentObject = f.addObject(canonicalJson(content) + "\n", "application/json");
  const presentation = { ...base, content_version: contentObject.sha256, facets };
  const serving = hash(canonicalJson(presentation) + "\n");
  const manifest = { schema: "foipop.compact-record/v3", ...presentation, artifact_version: serving, record_hash: serving };
  const manifestObject = f.addObject(canonicalJson(manifest) + "\n", "application/json; charset=utf-8");
  const row = { record_id: base.record_id, artifact_version: contentObject.sha256, search_version: base.search_version,
    ...base.metadata, official_source_url: base.official_source_url, official_pdf_url: base.official_pdf_url,
    quality_json: canonicalJson(base.quality), record_hash: contentObject.sha256,
    artifact_manifest_key: contentObject.object_key, artifact_manifest_sha256: contentObject.sha256 };
  return { row, facets, manifest, manifestSha: manifestObject.sha256 };
}

/** Insert a layout record's content rows once; an unchanged record reuses them. */
export function insertLayoutRecord(f, record) {
  if (f.db.prepare("SELECT 1 FROM records WHERE record_id=? AND artifact_version=?").get(record.row.record_id, record.row.artifact_version)) return 0;
  insert(f.db, "records", record.row);
  for (const [facet, value] of record.facets)
    insert(f.db, "record_facets", { record_id: record.row.record_id, artifact_version: record.row.artifact_version, facet, value });
  return 1 + record.facets.length;
}

/** Sharded presentation index (sha256(record_id)[0:2]) for a release's records. */
export function presentationIndex(f, records) {
  const shards = {};
  for (const record of records) {
    const shard = hash(record.row.record_id).slice(0, 2);
    (shards[shard] ??= {})[record.row.record_id] = { content_version: record.row.artifact_version, manifest_sha256: record.manifestSha };
  }
  const pointers = {};
  for (const shard of Object.keys(shards).sort())
    pointers[shard] = f.addObject(canonicalJson({ schema: "foipop.compact-presentation-shard/v1", shard, records: shards[shard] }) + "\n", "application/json").sha256;
  const counts = new Map();
  for (const record of records) for (const [facet, value] of record.facets) counts.set(JSON.stringify([facet, value]), (counts.get(JSON.stringify([facet, value])) ?? 0) + 1);
  const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  const facets = [...counts].map(([key, n]) => [...JSON.parse(key), n]).sort((a, b) => cmp(a[0], b[0]) || b[2] - a[2] || cmp(a[1], b[1]));
  return f.addObject(canonicalJson({ schema: "foipop.compact-presentation-index/v1", record_count: records.length, shards: pointers, facets }) + "\n", "application/json");
}

let releaseClock = 0;
/**
 * Seal, verify and receipt a further release beside the fixture's own (not yet active).
 * `layout` = { base, lineage, changes: [record...], records: [record...] } or null for a
 * legacy release whose release_records rows the caller writes. Returns the pointer row.
 */
export function addRelease(f, releaseId, { layout = null, prior } = {}) {
  const clock = releaseClock++;
  const at = (minutes) => new Date(Date.UTC(2026, 0, 2, 0, clock * 10 + minutes)).toISOString().replace(".000Z", "Z");
  let layoutRow = null;
  if (layout) {
    const index = presentationIndex(f, layout.records);
    const lineage = layout.changes.length ? [...layout.lineage, releaseId] : layout.lineage;
    const members = layout.records.map((r) => [r.row.record_id, r.row.artifact_version]).sort();
    layoutRow = { release_id: releaseId, layout_schema: "foipop.compact-layout/v1",
      membership_base_release_id: layout.base ?? null, membership_lineage_json: JSON.stringify(lineage),
      membership_change_count: layout.changes.length, member_count: layout.records.length,
      membership_sha256: hash(canonicalJson(members) + "\n"), presentation_index_key: index.object_key, presentation_index_sha256: index.sha256 };
  }
  const control = { schema: "foipop.compact-store/v2", release_id: releaseId, schema_sha256: hash(`${releaseId} schema`),
    input_generation_sha256: hash(`${releaseId} generation`), sealed_payload_sha256: hash(`${releaseId} seal`),
    manifest_key: `objects/sha256/${hash(`${releaseId} manifest`)}`, manifest_sha256: hash(`${releaseId} manifest`),
    ...(layoutRow ? { layout_sha256: hash(canonicalJson(layoutRow) + "\n") } : {}) };
  const sentinel = Buffer.from(canonicalJson(control) + "\n");
  const sentinelKey = `releases/${releaseId}/release-sentinel.json`;
  f.objects.set(sentinelKey, { bytes: sentinel, content_type: "application/json", content_encoding: "identity", sha256: hash(sentinel) });
  insert(f.db, "public_releases", { release_id: releaseId, schema_sha256: control.schema_sha256, input_generation_sha256: control.input_generation_sha256,
    sealed_payload_sha256: control.sealed_payload_sha256, manifest_key: control.manifest_key, manifest_sha256: control.manifest_sha256,
    sentinel_key: sentinelKey, sentinel_sha256: hash(sentinel), manifest_json: canonicalJson(control), status: "active", created_at: at(0) });
  let written = 1;
  if (layout) {
    for (const record of layout.changes) {
      written += insertLayoutRecord(f, record);
      insert(f.db, "release_membership", { release_id: releaseId, record_id: record.row.record_id, artifact_version: record.row.artifact_version });
      written += 1;
    }
    insert(f.db, "release_layouts", layoutRow);
    written += 1;
  }
  return { pointer: addReceipt(f, releaseId, prior, { at }), contentRowsWritten: written };
}

/** Verification, receipt and (released) lease that make an existing release activatable. */
export function addReceipt(f, releaseId, prior, { at = null, action = "activate" } = {}) {
  if (!at) {
    const clock = releaseClock++;
    at = (minutes) => new Date(Date.UTC(2026, 0, 2, 0, clock * 10 + minutes)).toISOString().replace(".000Z", "Z");
  }
  const release = f.db.prepare("SELECT * FROM public_releases WHERE release_id=?").get(releaseId);
  const tag = `${releaseId}-${action}-${at(2)}`;
  const priorReceipt = f.db.prepare("SELECT receipt_sha256 FROM public_release_receipts WHERE release_id=? ORDER BY created_at DESC LIMIT 1").get(prior);
  const evidence = { release_id: releaseId, worker_release_id: releaseId, d1_release_id: releaseId, r2_release_id: releaseId,
    worker_deployment_id: "fixture-deployment", sealed_payload_sha256: release.sealed_payload_sha256, manifest_sha256: release.manifest_sha256,
    verified_at: at(1), verification_status: "verified" };
  const receipt = { receipt_id: `${tag}-receipt`, release_id: releaseId, prior_release_id: prior, worker_deployment_id: "fixture-deployment",
    sealed_payload_sha256: release.sealed_payload_sha256, action, created_at: at(2), deployment_evidence_sha256: hash(canonicalJson(evidence)),
    verification_sha256: hash(`${tag} verification`), prior_receipt_sha256: priorReceipt.receipt_sha256 };
  insert(f.db, "public_release_receipts", { ...receipt, receipt_sha256: hash(canonicalJson(receipt)), raw_json: canonicalJson(receipt) });
  insert(f.db, "public_release_verifications", { verification_id: `${tag}-verification`, release_id: releaseId, worker_deployment_id: "fixture-deployment",
    deployment_evidence_sha256: receipt.deployment_evidence_sha256, verification_sha256: receipt.verification_sha256, verified_at: evidence.verified_at, evidence_json: canonicalJson(evidence) });
  insert(f.db, "public_release_leases", { lease_id: `${tag}-lease`, holder: "fixture", release_id: releaseId, token_sha256: hash(`${tag} lease`),
    acquired_at: at(0), expires_at: at(9), released_at: at(3), status: "released" });
  return { active_release_id: releaseId, prior_release_id: prior, worker_deployment_id: "fixture-deployment",
    activation_receipt_id: receipt.receipt_id, activated_at: receipt.created_at };
}

export const POINTER_SQL = "UPDATE public_release_state SET active_release_id=?, prior_release_id=?, worker_deployment_id=?, activation_receipt_id=?, activated_at=? WHERE state_key=1";
export const pointerArgs = (p) => [p.active_release_id, p.prior_release_id, p.worker_deployment_id, p.activation_receipt_id, p.activated_at];
export function switchPointer(f, pointer) { f.db.prepare(POINTER_SQL).run(...pointerArgs(pointer)); f.env.PUBLIC_RELEASE_ID = pointer.active_release_id; }
