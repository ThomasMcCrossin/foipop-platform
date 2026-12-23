from __future__ import annotations

import json
import hashlib
import html
import importlib.util
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "ns-government-watch" / "cloudflare" / "foipop-public-worker"
PROJECTION_SCRIPT = ROOT / "ns-government-watch" / "scripts" / "export_foipop_public_site_projection.py"
RECORD_TEXT_FORMATTING_FIXTURE = ROOT / "tests" / "fixtures" / "foipop-record-text-formatting.json"


def load_projection_module():
    spec = importlib.util.spec_from_file_location("export_foipop_public_site_projection", PROJECTION_SCRIPT)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_public_worker_exposes_fixture_reader_ui_and_api_bones() -> None:
    source = (WORKER / "src" / "index.ts").read_text(encoding="utf-8")
    readme = (WORKER / "README.md").read_text(encoding="utf-8")
    deploy_config = (WORKER / "cloudflare.config.ts").read_text(encoding="utf-8")

    assert 'recordApiPath.endsWith("/reader")' in source
    assert "recordReaderJson" in source
    assert "/api/records/<asset_id>/reader" in readme
    assert "[a-z0-9][a-z0-9-]{0,63}" in source

    assert "not the authoritative government source" in source
    assert "Official source page" in source
    assert "Official PDF" in source
    assert "Catalog entry" in source
    assert "metadata debt" in source

    assert "LEFT JOIN search_chunks" in source
    assert "'metadata:' || d.asset_id" in source
    assert "COALESCE(sc.route, d.canonical_route)" in source
    assert "WHERE public_status" not in source
    assert "PUBLIC_DOCUMENT_STATUS" not in source
    assert "PUBLIC_DOCUMENT_STATUS" not in deploy_config

    assert "PUBLIC_RELEASE_ID" in source
    assert "FROM public_release_state" in source
    assert "release-sentinel.json" in source
    assert "worker_d1_release_mismatch" in source

    assert "Document text" in source
    assert "renderRecordText(recordText)" in source
    assert "renderReaderSpans(reader.spans)" not in source
    assert "Technical data for researchers and software" in source
    assert "Model/tool</dt>" not in source
    assert "Open span anchor" not in source
    assert "ocr_consensus_verified" not in source
    assert "OCR consensus promoted this span" not in source
    assert "Some extracted text may contain errors" in source
    assert "Check the official PDF before quoting" not in source
    assert "Check the official PDF before relying" not in source

    assert "renderTableFixture" in source
    assert "renderChartFixture" in source
    assert "renderDiagramFixture" in source
    assert "table_artifacts" in source
    assert "chart_datapoints" in source
    assert "diagram_nodes" in source
    assert "diagram_edges" in source


def test_normal_record_request_uses_d1_metadata_and_r2_full_text_not_r2_html() -> None:
    source = (WORKER / "src" / "index.ts").read_text(encoding="utf-8")

    normal_route = source[source.index("async function recordRoute"):source.index("async function getReaderBundle")]
    assert "getReaderBundle(assetId, env)" in normal_route
    assert "getRecordText(document, env)" in normal_route
    assert "renderRecordFallback(document, reader, recordText, env)" in normal_route
    assert 'PUBLIC_OBJECTS.get(`records/${assetId}/index.html`)' not in normal_route
    assert r"\.html|md|txt|json" not in source
    assert r"\.(html|md|txt|json)$" in source


def test_worker_health_accepts_python_exporter_fixture_and_rejects_byte_drift(tmp_path: Path) -> None:
    projection = load_projection_module()
    release_id = "foipop-release-test"
    manifest_without_digest = {
        "canonical_database": {"sha256": "canonical"},
        "manifest_version": "1.2",
        "release_id": release_id,
        "schema": {"sha256": "schema"},
        "sealed_payload_sha256": "seal",
    }
    manifest_sha256 = hashlib.sha256(
        projection.canonical_json_text(manifest_without_digest).encode("utf-8")
    ).hexdigest()
    manifest = {**manifest_without_digest, "manifest_sha256": manifest_sha256}
    fixture = {
        "manifest_json": projection.canonical_json_text(manifest),
        "sentinel_text": projection.canonical_json_text(projection.release_sentinel_payload(
            release_id=release_id,
            canonical_database_sha256="canonical",
            schema_sha256="schema",
            sealed_payload_sha256="seal",
            manifest_sha256=manifest_sha256,
        )) + "\n",
    }
    fixture_path = tmp_path / "python-exporter-readiness-fixture.json"
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    harness = r"""
import fs from "node:fs";
import ts from "typescript";
const source = fs.readFileSync("src/index.ts", "utf8");
const compiled = ts.transpileModule(source, {compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
const worker = (await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`)).default;
const fixture = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
const releaseId = "foipop-release-test";
const manifest = JSON.parse(fixture.manifest_json);
const sentinel = JSON.parse(fixture.sentinel_text);
const baseRow = {active_release_id:releaseId,activation_receipt_id:"receipt",release_id:releaseId,status:"active",sealed_payload_sha256:"seal",manifest_sha256:manifest.manifest_sha256,manifest_json:fixture.manifest_json,receipt_release_id:releaseId,receipt_sealed_payload_sha256:"seal"};
const cases = {
  ok:{}, inactive:{row:{status:"sealed"}}, receipt:{row:{receipt_release_id:"wrong"}}, manifest:{row:{manifest_json:fixture.manifest_json+" "}},
  missing:{sentinel:null}, invalid:{sentinel:"not-json\n"}, extra:{sentinel:JSON.stringify({...sentinel,extra:"x"})+"\n"},
  wrong:{sentinel:JSON.stringify({...sentinel,release_id:"wrong"})+"\n"}, mutated:{sentinel:fixture.sentinel_text.slice(0, -1)+" \n"}
};
const results = {};
for (const [name, change] of Object.entries(cases)) {
  const row = {...baseRow,...(change.row || {})};
  const sentinelText = Object.hasOwn(change,"sentinel") ? change.sentinel : fixture.sentinel_text;
  class Statement { constructor(sql){this.sql=sql;} bind(){return this;} async first(){return this.sql.includes("site_schema_info") ? {schema_value:"0.3.0"} : row;} }
  const env = {PUBLIC_RELEASE_ID:releaseId,DB:{prepare:(sql)=>new Statement(sql)},PUBLIC_OBJECTS:{get:async()=>sentinelText === null ? null : {text:async()=>sentinelText}}};
  const response = await worker.fetch(new Request("https://records.example.test/health"), env);
  results[name] = {status:response.status,reason:(await response.json()).release.reason};
}
console.log(JSON.stringify(results));
"""
    completed = subprocess.run(
        ["node", "--input-type=module", "-e", harness, str(fixture_path)], cwd=WORKER, check=True, capture_output=True, text=True,
    )
    results = json.loads(completed.stdout)
    assert results["ok"]["status"] == 200
    assert results["inactive"] == {"status": 503, "reason": "d1_active_release_invalid"}
    assert results["receipt"] == {"status": 503, "reason": "d1_activation_receipt_mismatch"}
    assert results["manifest"] == {"status": 503, "reason": "d1_manifest_not_canonical"}
    assert results["missing"] == {"status": 503, "reason": "r2_release_sentinel_missing"}
    for case in ("invalid", "extra", "wrong", "mutated"):
        assert results[case] == {"status": 503, "reason": "r2_release_sentinel_mismatch"}


def test_reader_request_exposes_browse_facets_local_warnings_and_explicit_provenance() -> None:
    source = (WORKER / "src" / "index.ts").read_text(encoding="utf-8")

    assert 'action="/records"' in source
    assert 'name="q"' in source
    assert 'name="source_type"' in source
    assert 'name="decision_maker"' in source
    assert "facet_counts" in source
    assert "This reconstructed content may contain errors" in source
    assert "source_model_provider" in source
    assert "source_prompt_version" in source
    assert "source_tool_version" in source


def test_worker_requests_render_d1_reader_and_browse_without_r2_index_html() -> None:
    harness = r"""
import fs from "node:fs";
import ts from "typescript";
const source = fs.readFileSync("src/index.ts", "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 }
}).outputText;
const worker = (await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`)).default;
const document = {
  document_id:"foipop:asset-1",asset_id:"asset-1",canonical_route:"/records/asset-1",cleanup_status:"candidate",
  date_closed:null,decision_maker_raw:"TIR",description:"Toll records",has_figures:1,mean_ocr_confidence:88,
  needs_vision_pass:1,official_pdf_url:"https://example.test/file.pdf",official_source_url:"https://example.test/source",
  catalog_permalink:null,page_count:1,public_status:"published",request_number:"REQ-1",
  sort_date:"2021-02-01",source_type:"public",title:"Toll records",text_object_key:"releases/test/records/asset-1/text.txt",updated_at:"2026-07-13T00:00:00Z"
};
const rows = (sql) => {
  if (sql.includes("FROM documents") && !sql.includes("JOIN")) return [document];
  if (sql.includes("FROM facet_counts")) return [{facet_name:"source_type",facet_value:"public",result_count:1},{facet_name:"decision_maker",facet_value:"TIR",result_count:1}];
  if (sql.includes("FROM pages")) return [{page_id:"p1",page_number:1,canonical_anchor:"p0001",page_type:"table",ocr_quality:"usable_ocr",public_warning:"visual_check_needed",needs_vision_pass:1,has_figure:1,cleanup_status:"candidate"}];
  if (sql.includes("FROM search_chunks sc")) return [{asset_id:"asset-1",canonical_route:"/records/asset-1",chunk_id:"c1",confidence_bucket:"low",document_id:"foipop:asset-1",needs_vision_pass:1,page_id:"p1",public_warning:"visual_check_needed",route:"/records/asset-1#p0001",snippet:"Provisional text",text_source:"vision",title:"Page 1",review_status:"candidate",provenance_json:'{"source_model":"fixture-model","transformation":"vision_cleanup"}',model_run_id:null,model_provider:null,model_name:null}];
  if (sql.includes("FROM region_representations")) return [{region_representation_id:"rep-1",region_id:"r1",page_number:1,representation_mode:"reproduce_as_html",artifact_kind:"html_table_spec",representation_status:"candidate",title:"Example table",confidence:.7,source_model_run_id:"run-1",source_model_provider:"openai",source_model_name:"fixture-model",source_prompt_version:"prompt-v1",source_tool_name:"fixture-tool",source_tool_version:"1.0",source_image_object_id:null,provenance_json:"{}"}];
  if (sql.includes("FROM table_artifacts")) return [{table_artifact_id:"table-1",region_representation_id:"rep-1",title:"Example table",table_kind:"data_table",page_number:1}];
  if (sql.includes("FROM table_columns")) return [{table_artifact_id:"table-1",column_index:0,header_text:"Name"}];
  if (sql.includes("FROM table_cells")) return [{table_artifact_id:"table-1",row_index:0,column_index:0,cell_text:"Example"}];
  return [];
};
class Statement {
  constructor(sql){ this.sql=sql; this.bindings=[]; }
  bind(...values){ this.bindings=values; return this; }
  async first(){ return this.bindings[0] === "missing" ? null : (this.sql.includes("FROM documents") ? document : null); }
  async all(){ return {results:rows(this.sql)}; }
}
let r2Calls=0;
const fullText=`asset_id: asset-1

===== PAGE 0001 | page_id=p1 | source=ocr | warnings=ocr_text =====
This is the complete extracted page text, not a search preview.`;
const env={SITE_TITLE:"NS FOI",PUBLIC_BASE_URL:"https://records.example.test",DB:{prepare:(sql)=>new Statement(sql)},PUBLIC_OBJECTS:{get:async()=>{r2Calls++;return {text:async()=>fullText};}}};
const recordResponse=await worker.fetch(new Request("https://records.example.test/records/asset-1"),env);
const recordBody=await recordResponse.text();
const readerResponse=await worker.fetch(new Request("https://records.example.test/api/records/asset-1/reader"),env);
const readerBody=await readerResponse.text();
const listResponse=await worker.fetch(new Request("https://records.example.test/records?q=toll"),env);
const listBody=await listResponse.text();
const missingResponse=await worker.fetch(new Request("https://records.example.test/records/missing"),env);
console.log(JSON.stringify({recordStatus:recordResponse.status,recordType:recordResponse.headers.get("content-type"),recordBody,readerStatus:readerResponse.status,readerBody,listStatus:listResponse.status,listBody,missingStatus:missingResponse.status,r2Calls}));
"""
    completed = subprocess.run(
        ["node", "--input-type=module", "-e", harness],
        cwd=WORKER,
        check=True,
        capture_output=True,
        text=True,
    )
    result = json.loads(completed.stdout)

    assert result["recordStatus"] == 200
    assert result["recordType"].startswith("text/html")
    assert "Example table" in result["recordBody"]
    assert "This reconstructed content may contain errors" in result["recordBody"]
    assert 'href="https://example.test/source"' in result["recordBody"]
    assert 'href="https://example.test/file.pdf"' in result["recordBody"]
    assert "Document text" in result["recordBody"]
    assert "This is the complete extracted page text" in result["recordBody"]
    assert "Provisional text" not in result["recordBody"]
    assert 'id="page-1"' in result["recordBody"]
    for retired_marker in (
        "Model/tool</dt>",
        "Open span anchor",
        "OCR consensus promoted this span",
        "Check the official PDF before quoting",
        "Check the official PDF before relying",
    ):
        assert retired_marker not in result["recordBody"]
        assert retired_marker not in result["readerBody"]
    assert "openai/fixture-model" not in result["recordBody"]
    assert "prompt-v1" not in result["recordBody"]
    assert "fixture-tool" not in result["recordBody"]
    assert result["readerStatus"] == 200
    assert "openai" in result["readerBody"]
    assert "fixture-model" in result["readerBody"]
    assert "prompt-v1" in result["readerBody"]
    assert "fixture-tool" in result["readerBody"]
    assert result["listStatus"] == 200
    assert 'role="search"' in result["listBody"]
    assert "Toll records" in result["listBody"]
    assert result["missingStatus"] == 404
    assert result["r2Calls"] == 1


def test_record_text_formatting_keeps_exact_raw_pages_and_discloses_heuristics() -> None:
    fixture = json.loads(RECORD_TEXT_FORMATTING_FIXTURE.read_text(encoding="utf-8"))
    harness = r"""
import fs from "node:fs";
import ts from "typescript";
const source = fs.readFileSync("src/index.ts", "utf8");
const compiled = ts.transpileModule(source, {compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
const worker = (await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`)).default;
const fixture = JSON.parse(fs.readFileSync(process.argv[1], "utf8"));
const document = {document_id:"foipop:formatting",asset_id:"formatting",canonical_route:"/records/formatting",cleanup_status:"candidate",date_closed:null,decision_maker_raw:"Fixture",description:null,has_figures:1,mean_ocr_confidence:50,needs_vision_pass:1,official_pdf_url:"https://example.test/file.pdf",official_source_url:null,catalog_permalink:null,page_count:5,public_status:"published",request_number:null,sort_date:null,source_type:"public",title:"Formatting fixture",text_object_key:"records/formatting/text.txt",updated_at:"2026-01-01T00:00:00Z"};
class Statement { constructor(sql){this.sql=sql;} bind(){return this;} async first(){return this.sql.includes("FROM documents") ? document : null;} async all(){return {results:[]};} }
const env={SITE_TITLE:"NS FOI",PUBLIC_BASE_URL:"https://records.example.test",DB:{prepare:(sql)=>new Statement(sql)},PUBLIC_OBJECTS:{get:async()=>({text:async()=>fixture.record_text})}};
const response=await worker.fetch(new Request("https://records.example.test/records/formatting"),env);
const body=await response.text();
console.log(JSON.stringify({status:response.status,body,rawPages:fixture.raw_pages}));
"""
    completed = subprocess.run(
        ["node", "--input-type=module", "-e", harness, str(RECORD_TEXT_FORMATTING_FIXTURE)],
        cwd=WORKER,
        check=True,
        capture_output=True,
        text=True,
    )
    result = json.loads(completed.stdout)
    body = result["body"]

    assert result["status"] == 200
    assert 'aria-label="Pages in this record"' in body
    assert '<details><summary>Go to a PDF page (5 pages)</summary>' in body
    assert 'href="#page-5"' in body
    assert "No extracted text was supplied for this page." in body
    assert "Hard line breaks that appeared to split prose were reflowed." in body
    assert "Probable end-of-line word splits were joined." in body
    assert "Large positional spacing was collapsed into source-line order." in body
    assert "Column, table, form, and infographic reading order can remain ambiguous" in body
    assert "rec0rd." in body  # OCR artefacts remain visible; no invented correction is made.
    assert "continues on the next line with an OCR artefact" in body
    assert "Interrupted words should be displayed together." in body
    assert "Program area Approved amount" in body
    assert "Repeated running headers, footers, or bare page numbers were omitted" in body
    assert body.count("FOIPOP REPORT") == 3  # It is retained only in exact raw disclosures.
    assert body.count("UNIQUE NOTE") == 4  # Same-page repetition is not mistaken for cross-page running matter.
    assert body.count("2024") == 2  # Substantive numeric lines are not mistaken for page numbers.
    assert '<h2 id="structured-content">Tables, charts, diagrams and visual evidence</h2>' in body
    assert "Full extracted text is not available yet" not in body
    for raw_page in result["rawPages"]:
        assert f"<pre>{html.escape(raw_page)}</pre>" in body
