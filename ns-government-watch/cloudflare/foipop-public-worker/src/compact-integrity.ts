import type { Env } from "./index.ts";
import type { CompactRecord, FacetCount } from "./compact-search.ts";

export class IntegrityError extends Error {}
export class ArtifactUnavailable extends Error {}
export const STORE_SCHEMA = "foipop.compact-store/v2";
const SHA = /^[a-f0-9]{64}$/;
export const ID = /^[a-z0-9][a-z0-9-]{0,63}$/;

export function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    const item = value as Record<string, unknown>;
    return `{${Object.keys(item).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(item[key])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

export async function sha256(bytes: Uint8Array): Promise<string> {
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(hash)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
async function textHash(text: string) { return sha256(new TextEncoder().encode(text)); }
function requireIntegrity(ok: unknown, reason: string): asserts ok {
  if (!ok) throw new IntegrityError(reason);
}
export function objectKey(key: unknown): key is string {
  return typeof key === "string" && key.length < 1024 &&
    /^(?:objects\/sha256\/|artifacts\/|releases\/)[a-zA-Z0-9_./-]+$/.test(key) &&
    !key.split("/").some((part) => part === "." || part === ".." || part === "");
}

// The producer contract for a records row's quality_json is record-artifact.schema.json's
// `$defs/quality`: an object with `status`, `public_warning` (an array of nonempty strings),
// `ocr_quality` and `confidence_bucket` (nonempty strings). validate_artifact enforces it
// before the projection writes canonical(root.quality) to the row, and the record manifest
// re-seals the same document. This is the Worker's single typed boundary for that column:
// a contract row serves exactly the producer's object (spread keeps every key and its
// order, so the record .json view stays byte-identical), and an out-of-contract row fails
// closed as a named integrity error instead of a raw JSON.parse or member-access crash.
export type RecordQuality = {
  status: string;
  public_warning: Array<string>;
  ocr_quality: string;
  confidence_bucket: string;
};
export function recordQuality(record: Pick<CompactRecord, "quality_json">): RecordQuality {
  let value: unknown;
  try { value = JSON.parse(record.quality_json); }
  catch { throw new IntegrityError("record_quality_invalid"); }
  requireIntegrity(value !== null && typeof value === "object" && !Array.isArray(value), "record_quality_invalid");
  const q = value as Record<string, unknown>;
  requireIntegrity(typeof q.status === "string", "record_quality_invalid");
  requireIntegrity(typeof q.ocr_quality === "string", "record_quality_invalid");
  requireIntegrity(typeof q.confidence_bucket === "string", "record_quality_invalid");
  const warning: unknown = q.public_warning;
  const warnings = (Array.isArray(warning) ? warning : []).filter((item): item is string => typeof item === "string");
  requireIntegrity(Array.isArray(warning) && warnings.length === warning.length, "record_quality_invalid");
  return { ...q, status: q.status, public_warning: warnings, ocr_quality: q.ocr_quality, confidence_bucket: q.confidence_bucket };
}

// Only control documents are buffered, with both advertised and actual bounds.
// Reader HTML, JSON, text, CSS and crops never use this function.
export async function boundedObject(bucket: R2Bucket, key: string, digest: string, maxBytes: number, recordLocal = false): Promise<string> {
  requireIntegrity(objectKey(key) && SHA.test(digest), "invalid_control_pointer");
  let object;
  try { object = await bucket.get(key); }
  catch (error) { if (recordLocal) throw new ArtifactUnavailable("artifact_unavailable"); throw error; }
  if (!object && recordLocal) throw new ArtifactUnavailable("artifact_unavailable");
  requireIntegrity(object && object.size <= maxBytes, "control_object_missing_or_oversized");
  requireIntegrity(!object.httpMetadata?.contentEncoding || object.httpMetadata.contentEncoding === "identity", "compressed_control_object");
  const reader = object.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    while (true) {
      const part = await reader.read();
      if (part.done) break;
      size += part.value.byteLength;
      requireIntegrity(size <= maxBytes, "control_object_oversized");
      chunks.push(part.value);
    }
  } catch (error) {
    await reader.cancel().catch(() => {});
    if (recordLocal && !(error instanceof IntegrityError)) throw new ArtifactUnavailable("artifact_unavailable");
    throw error;
  } finally { reader.releaseLock(); }
  requireIntegrity(size === object.size, "control_object_size_mismatch");
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  requireIntegrity(await sha256(bytes) === digest, "control_object_digest_mismatch");
  return new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(bytes);
}

export type ReleaseState = {
  active_release_id: string; prior_release_id: string | null;
  activation_receipt_id: string; worker_deployment_id: string; activated_at: string;
};
type Release = {
  release_id: string; status: string; manifest_key: string; manifest_sha256: string;
  sentinel_key: string; sentinel_sha256: string; schema_sha256: string;
  input_generation_sha256: string; sealed_payload_sha256: string; manifest_json: string;
};
type Receipt = {
  receipt_id: string; release_id: string; prior_release_id: string | null;
  worker_deployment_id: string; sealed_payload_sha256: string; action: string;
  created_at: string; deployment_evidence_sha256: string; verification_sha256: string;
  prior_receipt_sha256: string | null; receipt_sha256: string; raw_json: string;
};
type Verification = { evidence_json: string; verified_at: string };
// foipop.compact-layout/v1: a release with a layout row resolves membership through its
// lineage (release_membership deltas) and presentation through an R2 index; a release
// without one keeps release_records and D1-pinned record manifests.
export type Layout = {
  release_id: string; membership_base_release_id: string | null; lineage: string[];
  membership_change_count: number; member_count: number;
  presentation_index_key: string; presentation_index_sha256: string;
};
export type ReadyRelease = { state: ReleaseState; release: Release; layout: Layout | null };
export const LAYOUT_SCHEMA = "foipop.compact-layout/v1";
export const MAX_LINEAGE = 128;
type LayoutRow = {
  release_id: string; layout_schema: string; membership_base_release_id: string | null; membership_lineage_json: string;
  membership_change_count: number; member_count: number; membership_sha256: string;
  presentation_index_key: string; presentation_index_sha256: string;
};

// A candidate D1 whose additive layout tables are not installed yet holds only legacy
// releases. Only that exact condition reads as "no layout"; any other failure propagates.
function missingLayoutTable(error: unknown): boolean {
  return /no such table: (?:main\.)?release_(?:layouts|membership)\b/.test(String((error as Error)?.message ?? error));
}

export async function releaseLayout(db: D1Database, releaseId: string): Promise<Layout | null> {
  return (await sealedLayout(db, releaseId)).layout;
}
// The validated layout and the digest of its exact row (null for a legacy release). The digest
// is bound into the sealed control, so readiness rejects a forged or added layout row (P1-1).
async function sealedLayout(db: D1Database, releaseId: string): Promise<{ layout: Layout | null; digest: string | null }> {
  const layout = await readLayout(db, releaseId);
  return layout ? { layout: layout.layout, digest: await textHash(`${canonicalJson(layout.row)}\n`) } : { layout: null, digest: null };
}
async function readLayout(db: D1Database, releaseId: string): Promise<{ layout: Layout; row: LayoutRow } | null> {
  let row: LayoutRow | null;
  try { row = await db.prepare("SELECT * FROM release_layouts WHERE release_id = ?").bind(releaseId).first<LayoutRow>(); }
  catch (error) { if (missingLayoutTable(error)) return null; throw error; }
  if (!row) return null;
  let lineage: unknown;
  try { lineage = JSON.parse(row.membership_lineage_json); } catch { lineage = null; }
  requireIntegrity(row.release_id === releaseId && row.layout_schema === LAYOUT_SCHEMA && Array.isArray(lineage) &&
    lineage.length >= 1 && lineage.length <= MAX_LINEAGE && lineage.every((id) => typeof id === "string" && ID.test(id)) &&
    new Set(lineage).size === lineage.length && row.membership_lineage_json === JSON.stringify(lineage) &&
    (row.membership_base_release_id === null || ID.test(row.membership_base_release_id)) &&
    Number.isSafeInteger(row.membership_change_count) && row.membership_change_count >= 0 &&
    Number.isSafeInteger(row.member_count) && row.member_count > 0 &&
    (row.membership_change_count > 0) === (lineage.at(-1) === releaseId) &&
    SHA.test(row.membership_sha256) && SHA.test(row.presentation_index_sha256) &&
    row.presentation_index_key === `objects/sha256/${row.presentation_index_sha256}`, "d1_release_layout_invalid");
  return { row, layout: { release_id: releaseId, membership_base_release_id: row.membership_base_release_id, lineage: lineage as string[],
    membership_change_count: row.membership_change_count, member_count: row.member_count,
    presentation_index_key: row.presentation_index_key, presentation_index_sha256: row.presentation_index_sha256 } };
}

// The active release is the D1 pointer's target. A successor replaces that pointer
// without redeploying; this read is the cheap preflight before full readiness.
export async function activeReleaseId(db: D1Database): Promise<string> {
  const state = await db.prepare("SELECT active_release_id FROM public_release_state WHERE state_key = 1")
    .first<{ active_release_id: string }>();
  requireIntegrity(state && ID.test(state.active_release_id), "worker_active_release_unconfigured");
  return state.active_release_id;
}

export async function readyRelease(env: Env): Promise<ReadyRelease> {
  const configured = env.PUBLIC_RELEASE_ID?.trim();
  requireIntegrity(configured && ID.test(configured), "worker_release_id_unconfigured");
  const schema = await env.DB.prepare("SELECT schema_value FROM site_schema_info WHERE schema_key = ?")
    .bind("public_d1_schema_version").first<{ schema_value: string }>();
  requireIntegrity(schema?.schema_value === STORE_SCHEMA, "compact_schema_mismatch");
  const state = await env.DB.prepare("SELECT * FROM public_release_state WHERE state_key = 1").first<ReleaseState>();
  requireIntegrity(state && state.active_release_id === configured, "worker_d1_release_mismatch");
  const release = await env.DB.prepare("SELECT * FROM public_releases WHERE release_id = ?").bind(configured).first<Release>();
  requireIntegrity(release && release.status === "active", "d1_active_release_invalid");
  const receipt = await env.DB.prepare("SELECT * FROM public_release_receipts WHERE receipt_id = ?")
    .bind(state.activation_receipt_id).first<Receipt>();
  requireIntegrity(receipt && receipt.release_id === configured && receipt.worker_deployment_id === state.worker_deployment_id &&
    receipt.sealed_payload_sha256 === release.sealed_payload_sha256 && receipt.created_at === state.activated_at &&
    receipt.prior_release_id === state.prior_release_id && ["activate", "rollback"].includes(receipt.action), "d1_activation_receipt_mismatch");
  const { raw_json, receipt_sha256, ...receiptFields } = receipt;
  requireIntegrity(raw_json === canonicalJson(receiptFields) && await textHash(raw_json) === receipt_sha256, "d1_receipt_digest_mismatch");
  if (state.prior_release_id) {
    const prior = await env.DB.prepare("SELECT receipt_sha256 FROM public_release_receipts WHERE release_id = ? AND receipt_sha256 = ?")
      .bind(state.prior_release_id, receipt.prior_receipt_sha256).first();
    requireIntegrity(prior, "d1_prior_receipt_missing");
  } else requireIntegrity(receipt.prior_receipt_sha256 === null, "d1_prior_receipt_mismatch");
  const verification = await env.DB.prepare(`SELECT evidence_json, verified_at FROM public_release_verifications
    WHERE release_id = ? AND worker_deployment_id = ? AND deployment_evidence_sha256 = ? AND verification_sha256 = ?`)
    .bind(configured, state.worker_deployment_id, receipt.deployment_evidence_sha256, receipt.verification_sha256).first<Verification>();
  requireIntegrity(verification && verification.evidence_json.length <= 16384, "d1_verification_missing");
  const evidence = JSON.parse(verification.evidence_json);
  requireIntegrity(canonicalJson(evidence) === verification.evidence_json && await textHash(verification.evidence_json) === receipt.deployment_evidence_sha256 &&
    evidence.verification_status === "verified" && evidence.worker_deployment_id === state.worker_deployment_id &&
    evidence.manifest_sha256 === release.manifest_sha256 && evidence.sealed_payload_sha256 === release.sealed_payload_sha256 &&
    evidence.verified_at === verification.verified_at &&
    [evidence.release_id, evidence.worker_release_id, evidence.d1_release_id, evidence.r2_release_id].every((id) => id === configured), "d1_readiness_evidence_mismatch");
  const activated = Date.parse(state.activated_at);
  const verified = Date.parse(verification.verified_at);
  requireIntegrity(Number.isFinite(activated) && Number.isFinite(verified) && verified <= activated && activated <= Date.now(), "d1_activation_time_invalid");
  const leases = await env.DB.prepare(`SELECT acquired_at, expires_at, released_at, status FROM public_release_leases WHERE release_id = ?`)
    .bind(configured).all<{ acquired_at: string; expires_at: string; released_at: string | null; status: string }>();
  // Deployment leases can be released/expire after activation. They do not become
  // a permanent serving lease, but must cover the recorded verification+activation.
  requireIntegrity((leases.results ?? []).some((lease) =>
    ["active", "released", "expired"].includes(lease.status) && Date.parse(lease.acquired_at) <= verified &&
    Date.parse(lease.expires_at) > activated && (!lease.released_at || Date.parse(lease.released_at) >= activated)), "d1_activation_lease_missing");
  // A layout release seals the digest of its exact release_layouts row in this control (and so
  // in the R2 sentinel). A legacy release seals none, so a layout row added for it fails here.
  const sealed = await sealedLayout(env.DB, configured);
  const control = {
    schema: STORE_SCHEMA, release_id: configured, schema_sha256: release.schema_sha256,
    input_generation_sha256: release.input_generation_sha256, sealed_payload_sha256: release.sealed_payload_sha256,
    manifest_key: release.manifest_key, manifest_sha256: release.manifest_sha256,
    ...(sealed.digest ? { layout_sha256: sealed.digest } : {})
  };
  requireIntegrity([release.schema_sha256, release.input_generation_sha256, release.sealed_payload_sha256, release.manifest_sha256].every((s) => SHA.test(s)) &&
    objectKey(release.manifest_key) && release.manifest_json === canonicalJson(control) &&
    release.sentinel_key === `releases/${configured}/release-sentinel.json`, "d1_manifest_mismatch");
  const sentinel = await boundedObject(env.PUBLIC_OBJECTS, release.sentinel_key, release.sentinel_sha256, 8192);
  requireIntegrity(sentinel === `${canonicalJson(control)}\n`, "r2_release_sentinel_mismatch");
  return { state, release, layout: sealed.layout };
}

export async function stillActive(env: Env, ready: ReadyRelease): Promise<void> {
  const state = await env.DB.prepare("SELECT * FROM public_release_state WHERE state_key = 1").first<ReleaseState>();
  requireIntegrity(state && canonicalJson(state) === canonicalJson(ready.state), "active_release_changed");
}

export type Descriptor = {
  object_key: string; sha256: string; byte_size: number;
  logical_sha256: string; logical_byte_size: number;
  content_type: string; content_encoding: "identity" | "gzip";
};
// One published table/chart dataset is a record-scoped member. Its revision is the
// canonical digest of the dataset document, so a pinned revision is a permanent name.
// `formats` uses the same identity+gzip descriptor discipline as record formats.
export type DatasetDescriptor = {
  dataset_id: string; revision: string; title: string;
  formats: Record<string, Descriptor[]>;
};
export type RecordManifest = {
  schema: string; record_id: string; artifact_version: string; source_artifact_version: string; record_hash: string;
  search_version: string;
  official_source_url: string | null; official_pdf_url: string | null; quality: unknown;
  metadata: { title: string; request_number: string; organization: string; published_date: string };
  formats: Record<string, Descriptor[]>; assets: Descriptor[];
  datasets?: DatasetDescriptor[];
  // foipop.compact-record/v3 (layout releases) only.
  content_version?: string; facets?: [string, string][];
};
function validDescriptor(d: Descriptor): boolean {
  return !!d && d.object_key === `objects/sha256/${d.sha256}` && SHA.test(d.sha256) && SHA.test(d.logical_sha256) &&
    Number.isSafeInteger(d.byte_size) && d.byte_size >= 0 && Number.isSafeInteger(d.logical_byte_size) && d.logical_byte_size >= 0 &&
    ["identity", "gzip"].includes(d.content_encoding) && typeof d.content_type === "string" &&
    /^(?:text\/(?:html|plain|css|csv)|application\/json|image\/(?:svg\+xml|avif|webp|png|jpeg))(?:; charset=utf-8)?$/.test(d.content_type) &&
    (d.content_encoding !== "identity" || (d.sha256 === d.logical_sha256 && d.byte_size === d.logical_byte_size));
}
// The shared producer contract: `json`, `long_csv`, an optional `wide_csv` (only for a
// complete unspanned grid) and an optional `html` (the table's own page, pre-rendered by the
// producer). Routes map `.json`/`.csv`/`.wide.csv` and the bare pinned revision onto these keys.
const DATASET_FORMATS: Record<string, string> = { json: "application/json", long_csv: "text/csv", wide_csv: "text/csv", html: "text/html" };
// dataset_id is an anchor-derived name (anchors contain `:`), so it is wider than a record
// id but still a closed grammar: no slash, no backslash, no percent, no dot-only segment.
const DATASET_ID = /^[a-z0-9][a-z0-9._:-]{0,127}$/;
export function validDatasetId(id: unknown): id is string {
  return typeof id === "string" && DATASET_ID.test(id) &&
    !id.includes("..") && !id.startsWith(".") && !id.endsWith(".") &&
    id.split(":").every((part) => part.length > 0 && part !== "." && part !== "..");
}
// A dataset is one dataset_id/revision with its own exact descriptor set. No format or
// dataset may duplicate another, and each format needs the same identity+gzip discipline
// as a record format so HEAD, ETag and encoding fallback behave identically.
function validDataset(dataset: unknown): dataset is DatasetDescriptor {
  if (!dataset || typeof dataset !== "object") return false;
  const d = dataset as DatasetDescriptor;
  if (!validDatasetId(d.dataset_id) || !SHA.test(d.revision ?? "") || typeof d.title !== "string") return false;
  const formats = d.formats;
  if (!formats || Array.isArray(formats) || Object.keys(formats).length === 0) return false;
  return Object.entries(formats).every(([format, variants]) => {
    if (!Object.hasOwn(DATASET_FORMATS, format) || !Array.isArray(variants) || variants.length === 0 || !variants.every(validDescriptor)) return false;
    const identity = variants.find((v) => v.content_encoding === "identity");
    return !!identity && new Set(variants.map((v) => v.content_encoding)).size === variants.length &&
      variants.every((v) => v.logical_sha256 === identity.logical_sha256 && v.logical_byte_size === identity.logical_byte_size && v.content_type === identity.content_type) &&
      identity.content_type.split(";")[0] === DATASET_FORMATS[format];
  });
}
function validDatasets(datasets: DatasetDescriptor[]): boolean {
  return datasets.every(validDataset) && new Set(datasets.map((dataset) => dataset.dataset_id)).size === datasets.length;
}
// Presentation index and shard documents are content-addressed and verified before use,
// so a small per-isolate cache keyed by their SHA-256 can never serve different bytes.
const controlCache = new Map<string, unknown>();
async function verifiedControlJson(bucket: R2Bucket, sha: string, maxBytes: number): Promise<unknown> {
  if (controlCache.has(sha)) return controlCache.get(sha);
  const raw = await boundedObject(bucket, `objects/sha256/${sha}`, sha, maxBytes, true);
  let value: unknown;
  try { value = JSON.parse(raw); } catch { throw new IntegrityError("presentation_control_invalid"); }
  requireIntegrity(raw === `${canonicalJson(value)}\n`, "presentation_control_not_canonical");
  if (controlCache.size >= 64) controlCache.delete(controlCache.keys().next().value!);
  controlCache.set(sha, value);
  return value;
}

// Layout releases: D1 pins the content identity; the rendered manifest is found through the
// release's hash-pinned presentation index -> shard (sha256(record_id)[0:2]) -> manifest.
type PresentationIndex = { schema: string; record_count: number; shards: Record<string, unknown>; facets: [string, string, number][] };
async function presentationIndex(env: Env, layout: Layout): Promise<PresentationIndex> {
  const index = await verifiedControlJson(env.PUBLIC_OBJECTS, layout.presentation_index_sha256, 256 * 1024) as Partial<PresentationIndex>;
  requireIntegrity(index && index.schema === "foipop.compact-presentation-index/v1" && index.record_count === layout.member_count &&
    index.shards && typeof index.shards === "object" && !Array.isArray(index.shards) && Array.isArray(index.facets) &&
    index.facets.every((f) => Array.isArray(f) && f.length === 3 && typeof f[0] === "string" && typeof f[1] === "string" &&
      Number.isSafeInteger(f[2]) && f[2] > 0 && f[2] <= layout.member_count), "presentation_index_invalid");
  return index as PresentationIndex;
}
// The release's sealed facet counts (distinct members per facet value), for the unfiltered
// catalogue. Legacy releases have none; their facets are counted in D1.
export async function releaseFacets(env: Env, layout: Layout | null): Promise<FacetCount[] | null> {
  if (!layout) return null;
  return (await presentationIndex(env, layout)).facets.map(([facet, value, result_count]) => ({ facet, value, result_count }));
}
async function presentationManifestSha(env: Env, record: CompactRecord, layout: Layout): Promise<string> {
  const index = await presentationIndex(env, layout);
  const shardId = (await textHash(record.record_id)).slice(0, 2);
  const shardSha = Object.hasOwn(index.shards, shardId) ? index.shards[shardId] : undefined;
  requireIntegrity(typeof shardSha === "string" && SHA.test(shardSha), "presentation_shard_missing");
  const shard = await verifiedControlJson(env.PUBLIC_OBJECTS, shardSha, 1024 * 1024) as
    { schema?: unknown; shard?: unknown; records?: Record<string, { manifest_sha256?: unknown; content_version?: unknown }> };
  requireIntegrity(shard && shard.schema === "foipop.compact-presentation-shard/v1" && shard.shard === shardId &&
    shard.records && typeof shard.records === "object" && !Array.isArray(shard.records), "presentation_shard_invalid");
  const entry = Object.hasOwn(shard.records, record.record_id) ? shard.records[record.record_id] : undefined;
  requireIntegrity(entry && typeof entry.manifest_sha256 === "string" && SHA.test(entry.manifest_sha256) &&
    entry.content_version === record.artifact_version, "presentation_entry_mismatch");
  return entry.manifest_sha256 as string;
}

export const CONTENT_SCHEMA = "foipop.compact-content/v1";
export async function recordManifest(env: Env, record: CompactRecord, layout: Layout | null = null): Promise<RecordManifest> {
  requireIntegrity(record.artifact_manifest_key === `objects/sha256/${record.artifact_manifest_sha256}`, "invalid_record_manifest_pointer");
  const manifestSha = layout ? await presentationManifestSha(env, record, layout) : record.artifact_manifest_sha256;
  const raw = await boundedObject(env.PUBLIC_OBJECTS, `objects/sha256/${manifestSha}`, manifestSha, 1024 * 1024, true);
  const manifest = JSON.parse(raw) as RecordManifest;
  const { schema, artifact_version, record_hash, ...base } = manifest;
  requireIntegrity(raw === `${canonicalJson(manifest)}\n` && SHA.test(manifest.source_artifact_version) &&
    artifact_version === record_hash && await textHash(`${canonicalJson(base)}\n`) === record_hash, "record_manifest_hash_mismatch");
  requireIntegrity(manifest.metadata && ["title", "request_number", "organization", "published_date"].every((key) =>
    manifest.metadata[key as keyof typeof manifest.metadata] === record[key as keyof CompactRecord]), "record_metadata_mismatch");
  requireIntegrity(manifest.record_id === record.record_id &&
    SHA.test(manifest.search_version) && manifest.search_version === record.search_version &&
    manifest.official_source_url === record.official_source_url && manifest.official_pdf_url === record.official_pdf_url &&
    canonicalJson(manifest.quality) === canonicalJson(recordQuality(record)), "record_manifest_identity_mismatch");
  if (layout) {
    // The D1 row's version is the digest of exactly its own content; the manifest must
    // reproduce it, so presentation can change without any D1 row changing.
    const content = { schema: CONTENT_SCHEMA, record_id: manifest.record_id, search_version: manifest.search_version,
      official_source_url: manifest.official_source_url, official_pdf_url: manifest.official_pdf_url,
      quality: manifest.quality, metadata: manifest.metadata, facets: manifest.facets };
    requireIntegrity(manifest.schema === "foipop.compact-record/v3" && Array.isArray(manifest.facets) &&
      manifest.content_version === record.artifact_version && record.record_hash === record.artifact_version &&
      record.artifact_manifest_sha256 === record.artifact_version &&
      await textHash(`${canonicalJson(content)}\n`) === record.artifact_version, "record_content_identity_mismatch");
  } else {
    requireIntegrity(manifest.schema === "foipop.compact-record/v2" && manifest.artifact_version === record.artifact_version &&
      manifest.record_hash === record.record_hash, "record_manifest_identity_mismatch");
  }
  requireIntegrity(manifest.formats && !Array.isArray(manifest.formats) && Array.isArray(manifest.assets), "record_manifest_invalid");
  for (const [format, variants] of Object.entries(manifest.formats)) {
    requireIntegrity(["html", "text", "json", "provenance"].includes(format) && Array.isArray(variants) && variants.length > 0 && variants.every(validDescriptor), "record_format_invalid");
    const identity = variants.find((v) => v.content_encoding === "identity");
    requireIntegrity(identity && new Set(variants.map((v) => v.content_encoding)).size === variants.length &&
      variants.every((v) => v.logical_sha256 === identity.logical_sha256 && v.logical_byte_size === identity.logical_byte_size && v.content_type === identity.content_type), "record_encoding_mismatch");
    const expected = { html: "text/html", text: "text/plain", json: "application/json", provenance: "application/json" }[format];
    requireIntegrity(identity.content_type.split(";")[0] === expected, "record_content_type_mismatch");
  }
  requireIntegrity(manifest.assets.every(validDescriptor), "record_asset_invalid");
  // A dataset block is optional and record-scoped. Its shape is checked here, but a bad
  // dataset list must not fail the whole manifest: the record page still serves and only
  // the dataset routes refuse (see `datasetsReady`).
  if (manifest.datasets !== undefined) requireIntegrity(Array.isArray(manifest.datasets), "record_datasets_invalid");
  return manifest;
}

// True when every declared dataset is well formed. When false the record is still a valid
// manifest; dataset routes fail closed (503) while every record route keeps serving.
export function datasetsReady(manifest: RecordManifest): boolean {
  return manifest.datasets === undefined || validDatasets(manifest.datasets);
}

export function chooseEncoding(variants: Descriptor[], accept: string | null): Descriptor | null {
  const values = new Map<string, number>();
  for (const item of (accept ?? "").split(",")) {
    const [coding, ...params] = item.trim().toLowerCase().split(";");
    if (!coding) continue;
    let quality = 1;
    for (const param of params) {
      if (param.trim().startsWith("q=")) {
        const value = param.trim().slice(2);
        quality = /^(?:0(?:\.\d{0,3})?|1(?:\.0{0,3})?)$/.test(value) ? Number(value) : 0;
      }
    }
    values.set(coding, quality);
  }
  const q = (coding: string) => values.get(coding) ?? (coding === "identity" ? (values.get("*") === 0 ? 0 : 1) : values.get("*") ?? 0);
  return [...variants].filter((v) => q(v.content_encoding) > 0)
    .sort((a, b) => q(b.content_encoding) - q(a.content_encoding) || (a.content_encoding === "gzip" ? -1 : 1))[0] ?? null;
}

// The Accept-Encoding the client sent. Cloudflare (and local workerd) rewrite the request
// header to "br, gzip" before the Worker runs and keep the client's own value in
// request.cf.clientAcceptEncoding ("" when the client sent none). Stored gzip bytes are
// streamed as-is (encodeBody manual), so negotiating on the rewritten header would hand
// gzip to wget and scripts that asked for identity (review-final P2-3).
export function clientAcceptEncoding(request: Request): string | null {
  const original = (request as Request & { cf?: { clientAcceptEncoding?: unknown } }).cf?.clientAcceptEncoding;
  return typeof original === "string" ? original : request.headers.get("accept-encoding");
}

export async function streamObject(request: Request, env: Env, ready: ReadyRelease, variants: Descriptor[]): Promise<Response> {
  const descriptor = chooseEncoding(variants, clientAcceptEncoding(request));
  if (!descriptor) return new Response(null, { status: 406, headers: { "cache-control": "no-store", vary: "Accept-Encoding" } });
  let object;
  try { object = request.method === "HEAD" ? await env.PUBLIC_OBJECTS.head(descriptor.object_key) : await env.PUBLIC_OBJECTS.get(descriptor.object_key); }
  catch { throw new ArtifactUnavailable("artifact_unavailable"); }
  if (!object) throw new ArtifactUnavailable("artifact_unavailable");
  try {
    requireIntegrity(object.size === descriptor.byte_size, "artifact_missing_or_size_mismatch");
    const storedHash = object.checksums?.sha256 ? [...new Uint8Array(object.checksums.sha256)].map((b) => b.toString(16).padStart(2, "0")).join("") : object.customMetadata?.sha256;
    requireIntegrity(storedHash === descriptor.sha256 && object.httpMetadata?.contentType === descriptor.content_type &&
      (object.httpMetadata?.contentEncoding || "identity") === descriptor.content_encoding, "artifact_metadata_mismatch");
    await stillActive(env, ready);
    const headers = new Headers({
      "content-type": descriptor.content_type, "content-length": String(descriptor.byte_size),
      "cache-control": "private, no-cache", vary: "Accept-Encoding",
      etag: `"sha256-${descriptor.sha256}-${descriptor.content_encoding}"`,
      "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
      "content-security-policy": "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; form-action 'self'",
      "x-foipop-release-id": ready.state.active_release_id
    });
    if (descriptor.content_encoding !== "identity") headers.set("content-encoding", descriptor.content_encoding);
    const matches = (request.headers.get("if-none-match") ?? "").split(",").some((s) => s.trim() === "*" || s.trim().replace(/^W\//, "") === headers.get("etag"));
    if (matches) {
      if ("body" in object) await (object as R2ObjectBody).body.cancel();
      headers.delete("content-length");
      return new Response(null, { status: 304, headers });
    }
    // encodeBody=manual prevents workerd recompressing bytes already in gzip.
    return new Response(request.method === "HEAD" ? null : (object as R2ObjectBody).body, { headers, encodeBody: "manual" });
  } catch (error) {
    if (object && "body" in object) await (object as R2ObjectBody).body.cancel().catch(() => {});
    throw error;
  }
}
