export interface Quality { status: 'candidate'|'validated'|'unresolved'; public_warning: string[]; ocr_quality: string; confidence_bucket: string }
export interface Source { pdf_sha256: string; page_number: number; region_id: string; selector: string; bbox?: number[] }
export interface QuantityFormat { locale: 'en-CA'|'fr-CA'; unit: string; percent: 'none'|'points'|'fraction' }
export interface Value {
  raw: string; value: string|number|boolean|null;
  state: 'present'|'blank'|'missing'|'unreadable'|'redacted'|'unresolved';
  basis: 'transcription'|'printed'|'source_table'|'estimated'|'unknown'|'unresolved'|'redacted';
  format?: QuantityFormat;
  evidence_refs: string[];
  estimate: null|{lower: number; upper: number; precision: string; calibration_refs: string[]};
}
export interface Text { text: string; basis: 'transcription'|'inference'; evidence_refs?: string[] }
export interface Cell { id: string; row: number; column: number; rowspan: number; colspan: number; role: 'data'|'row_header'|'column_header'; headers: string[]; unit: string; data: Value }
export interface Table { title: string; row_count: number; column_count: number; cells: Cell[]; notes: Text[] }
export interface Axis { label: string; unit: string; scale: 'linear'|'log'|'time'|'category'|'unknown'; domain: (number|string)[]|null; reverse: boolean }
export interface Chart { title: string; chart_type: 'bar'|'line'|'scatter'|'area'|'stacked_bar'|'pie'|'mixed'|'unknown'; x_axis: Axis; y_axis: Axis; stack: 'none'|'zero'|'normalize'|'unknown'; series: {id: string; label: string; points: {id: string; x: Value; y: Value}[]}[]; notes: Text[] }
export type DiagramEdge = {id: string; source: string; target: string; label: string; evidence_refs: string[]; state: 'verified'|'unresolved'} & ({direction: 'directed'|'undirected'|'bidirectional'|'unknown'; directed?: never}|{directed: boolean; direction?: never});
export interface Diagram { description: string; description_basis: 'inference'; spatial: boolean; nodes: {id: string; label: Value}[]; edges: DiagramEdge[] }
export interface Image { src: string; sha256: string; mime: 'image/webp'|'image/avif'|'image/png'; width: number; height: number; bbox: number[]; source_image_sha256: string; justification: string; alt: string; description: Text; encoding: string; mask_applied: true }
interface Contents {
  heading: Text & {level: number}; paragraph: Text; list: {items: Text[]; ordered: boolean; start?: number};
  email: {fields: {label: string; value: Value}[]; body: Text}; form: Contents['email'];
  table: Table; chart: Chart; diagram: Diagram; image: Image;
  redaction: {state: 'redacted'}; unresolved: {reason: string; visible_text: string};
}
export type Kind = keyof Contents;
export type Block = {[K in Kind]: {id: string; kind: K; source: Source; evidence_refs: string[]; quality: Quality; content: Contents[K]}}[Kind];
export interface RecordArtifact {
  schema: 'foipop.record-artifact/v1'; record_id: string; artifact_version: string;
  official_source_url: string|null; official_pdf_url: string|null; quality: Quality; blocks: Block[];
  provenance_ref: string|null; residuals: {block_id: string|null; reason: string; evidence_refs: string[]}[];
  build_inputs: Record<string, string>; aliases: Record<string, string>;
}

/* Frozen WP0 table dataset contract: table-dataset.schema.json and
 * docs/81_RECORD_VALUE_CONTRACT.md#frozen-table-dataset-contract. A standalone
 * document; RecordArtifact v1 is unchanged and never upgraded into it. */
export type WitnessAncestry = 'pdf_text_layer'|'raster_ocr'|'blind_vision'|'adjudication'|'model_candidate';
export interface Witness { ancestry: WitnessAncestry; tool: {name: string; version: string}; read: string; receipt_sha256: string }
export interface DatasetTransform {
  mediabox: number[]; cropbox: number[]; rotation: 0|90|180|270;
  raster_sha256: string|null; raster_width: number|null; raster_height: number|null;
}
export interface DatasetPart { id: string; pdf_sha256: string; page_number: number; bbox: number[]; transform: DatasetTransform }
export type Verification = 'verified'|'unverified'|'residual';
export interface DatasetCell {
  id: string; part: string|null; row: number; column: number; rowspan: number; colspan: number;
  role: 'data'|'row_header'|'column_header'; headers: string[]; unit: string; source_bbox: number[]|null;
  /** Exact source string; `value` is its exact-decimal parse or null. Never a JS float. */
  raw: string; value: string|null; format?: QuantityFormat;
  state: 'present'|'blank'|'missing'|'unreadable'|'redacted'|'unresolved';
  basis: 'printed'|'transcription'|'unknown'|'unresolved'|'redacted';
  verification: Verification; reason: string|null; witnesses: Witness[];
}
export interface DatasetCoverage { total: number; verified: number; unverified: number; residual: number }
/** A printed total or subtotal row: decided only from a printed label or the printed layout. */
export interface DatasetRowKind { row: number; kind: 'total'|'subtotal'; evidence: ('printed_emphasis'|'printed_label')[]; cells: string[] }
export interface TableDataset {
  schema: 'foipop.table-dataset/v1'; dataset_id: string; revision: string; record_id: string; block_id: string|null;
  official_source_url: string|null; official_pdf_url: string|null; title: string;
  parts: DatasetPart[]; row_count: number; column_count: number; cells: DatasetCell[];
  notes: {text: string; basis: 'transcription'|'inference'}[]; coverage: DatasetCoverage;
  row_kinds?: DatasetRowKind[];
  /** The line printed directly above the table, read by two witnesses; absent when none. */
  caption?: DatasetCaption;
}
export interface DatasetCaption { text: string; part: string; source_bbox: number[]; witnesses: Witness[] }
