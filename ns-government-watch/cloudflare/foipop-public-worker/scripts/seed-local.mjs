// Seeds the LOCAL D1 database and R2 bucket that `npm run dev` reads with invented demo records.
// It talks to Miniflare's on-disk storage only; there is no remote code path.
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";
import config from "../cloudflare.config.ts";

const args = process.argv.slice(2);
if (args.length && !(args.length === 2 && args[0] === "--persist-to" && !args[1].startsWith("--"))) {
	console.error(`seed:local is local only: the sole option is --persist-to <directory>; got ${args.join(" ")}`);
	process.exit(2);
}

const workerDir = fileURLToPath(new URL("..", import.meta.url));
const stateDir = args.length ? resolve(args[1]) : join(workerDir, ".cloudflare", "state");
const { env } = config({ mode: "local" }).worker;
const releaseId = env.PUBLIC_RELEASE_ID.value;
const base = `releases/${releaseId}`;
const records = JSON.parse(readFileSync(new URL("./seed-demo-records.json", import.meta.url), "utf8"));
const schemaSql = readFileSync(new URL("../../../schema/public_d1.sql", import.meta.url), "utf8");
const feedbackSql = readFileSync(new URL("../migrations/0002_public_feedback_reports.sql", import.meta.url), "utf8");
const now = "2026-01-01T00:00:00Z";

const sha256 = (value) => createHash("sha256").update(value).digest("hex");
const canonicalJson = (value) => value && typeof value === "object" && !Array.isArray(value)
	? `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`).join(",")}}`
	: JSON.stringify(value);

/** One statement per entry; a trigger body runs to its closing `END;`. */
function statements(sql) {
	const out = [];
	let current = "";
	for (const line of sql.split("\n")) {
		if (/^\s*(--|PRAGMA|$)/.test(line)) continue;
		current += `${line}\n`;
		if (/^\s*CREATE TRIGGER/.test(current) ? /^END;/.test(line) : /;\s*$/.test(line)) {
			out.push(current);
			current = "";
		}
	}
	return out;
}

if (!args.length) {
	// Keep local state out of `git status`.
	mkdirSync(join(workerDir, ".cloudflare"), { recursive: true });
	writeFileSync(join(workerDir, ".cloudflare", ".gitignore"), "*\n");
}

const mf = new Miniflare({
	...convertV4MiniflareOptions({
		modules: true,
		script: "export default {}",
		compatibilityDate: "2026-07-04",
		d1Databases: { DB: env.DB.id },
		r2Buckets: { PUBLIC_OBJECTS: env.PUBLIC_OBJECTS.name },
	}),
	resourcePersistencePath: join(stateDir, "v3"),
	telemetry: { enabled: false },
});

try {
	const db = await mf.getD1Database("DB");
	const bucket = await mf.getR2Bucket("PUBLIC_OBJECTS");
	for (const sql of [...statements(schemaSql), ...statements(feedbackSql)]) await db.prepare(sql).run();

	const insert = (table, row) => db
		.prepare(`INSERT OR IGNORE INTO ${table} (${Object.keys(row).join(",")}) VALUES (${Object.keys(row).map(() => "?").join(",")})`)
		.bind(...Object.values(row))
		.run();

	// The release rows releaseReadiness() in src/index.ts verifies.
	const manifestBody = {
		manifest_version: "1.2",
		release_id: releaseId,
		canonical_database: { sha256: sha256(JSON.stringify(records)) },
		schema: { sha256: sha256(schemaSql) },
		sealed_payload_sha256: sha256(`${releaseId}:${JSON.stringify(records)}`),
	};
	const manifestSha = sha256(canonicalJson(manifestBody));
	await insert("public_releases", {
		release_id: releaseId, canonical_database_sha256: manifestBody.canonical_database.sha256,
		schema_sha256: manifestBody.schema.sha256, sealed_payload_sha256: manifestBody.sealed_payload_sha256,
		manifest_sha256: manifestSha, manifest_json: canonicalJson({ ...manifestBody, manifest_sha256: manifestSha }),
		status: "active", created_at: now,
	});
	// Read the stored row back so the receipt and sentinel agree with it, even after the fixture changes.
	const release = await db.prepare("SELECT * FROM public_releases WHERE release_id = ?").bind(releaseId).first();
	await insert("public_release_receipts", {
		receipt_id: "demo-receipt", release_id: releaseId, worker_deployment_id: "local-demo",
		sealed_payload_sha256: release.sealed_payload_sha256, action: "activate", created_at: now,
		deployment_evidence_sha256: sha256("local-demo"), verification_sha256: sha256("local-demo"),
		receipt_sha256: sha256("demo-receipt"),
	});
	await insert("public_release_state", {
		state_key: 1, active_release_id: releaseId, worker_deployment_id: "local-demo",
		activation_receipt_id: "demo-receipt", activated_at: now,
	});
	await bucket.put(`${base}/release-sentinel.json`, `${canonicalJson({
		canonical_database_sha256: release.canonical_database_sha256, manifest_sha256: release.manifest_sha256,
		release_id: releaseId, schema_sha256: release.schema_sha256, sealed_payload_sha256: release.sealed_payload_sha256,
	})}\n`);

	for (const record of records) {
		const { id, quality } = record;
		const documentId = `doc-${id}`;
		const route = `/records/${id}`;
		const source = `https://example.org/foipop-demo/${id}`;
		const pdf = `${source}.pdf`;
		const needsVision = quality.warning === "none" ? 0 : 1;
		const text = record.pages.map((page, i) => `===== PAGE ${i + 1} | invented demo text =====\n${page}\n`).join("\n");
		const markdown = `# ${record.title}\n\nInvented demo data. Source: ${source}\n\n${record.pages.join("\n\n")}\n`;
		const html = `<!doctype html><meta charset="utf-8"><title>${record.title}</title><h1>${record.title}</h1><p>Invented demo data. <a href="${source}">Example source</a></p><pre>${text}</pre>`;
		const meta = { asset_id: id, title: record.title, demo: true, official_source_url: source, official_pdf_url: pdf };
		for (const [name, body] of [["text.txt", text], ["index.md", markdown], ["index.html", html], ["meta.json", JSON.stringify(meta)]]) {
			await bucket.put(`${base}/records/${id}/${name}`, body);
		}
		await insert("artifact_objects", {
			object_id: `text-${id}`, storage_provider: "r2", object_key: `${base}/records/${id}/text.txt`,
			content_type: "text/plain; charset=utf-8", created_at: now,
		});
		await insert("documents", {
			document_id: documentId, source_family: "foipop", asset_id: id, request_number: record.requestNumber,
			title: record.title, description: record.description, source_type: record.requesterType,
			decision_maker_raw: record.department, date_closed: record.dateClosed, sort_date: record.dateClosed,
			official_source_url: source, official_pdf_url: pdf, page_count: record.pages.length,
			mean_ocr_confidence: quality.meanConfidence, needs_vision_pass: needsVision, canonical_route: route,
			text_object_id: `text-${id}`, created_at: now, updated_at: now,
		});
		for (const [i, page] of record.pages.entries()) {
			const pageId = `page-${id}-${i + 1}`;
			await insert("pages", {
				page_id: pageId, document_id: documentId, asset_id: id, page_number: i + 1,
				page_type: quality.pageType, ocr_quality: quality.ocr, public_warning: quality.warning,
				needs_vision_pass: needsVision, updated_at: now,
			});
			await insert("search_chunks", {
				chunk_id: `chunk-${id}-${i + 1}`, document_id: documentId, page_id: pageId, chunk_index: i,
				route: `${route}#page-${i + 1}`, title: record.title, snippet: page, text_source: "embedded_text",
				confidence_bucket: quality.confidence, public_warning: quality.warning,
				needs_vision_pass: needsVision, updated_at: now,
			});
		}
		if (!record.table) continue;
		const { title, columns, rows } = record.table;
		const pageId = `page-${id}-1`;
		const tableId = `table-${id}`;
		await insert("page_regions", { region_id: `region-${id}`, page_id: pageId, region_type: "table", extraction_source: "demo" });
		await insert("region_representations", {
			region_representation_id: `representation-${id}`, region_id: `region-${id}`, page_id: pageId,
			document_id: documentId, asset_id: id, page_number: 1, representation_mode: "reproduce_as_html",
			artifact_kind: "html_table_spec", representation_status: "published", created_at: now,
		});
		await insert("table_artifacts", {
			table_artifact_id: tableId, region_representation_id: `representation-${id}`, region_id: `region-${id}`,
			page_id: pageId, document_id: documentId, asset_id: id, page_number: 1, title, created_at: now,
		});
		for (const [column, header] of columns.entries()) {
			await insert("table_columns", { table_column_id: `${tableId}-c${column}`, table_artifact_id: tableId, column_index: column, header_text: header });
		}
		for (const [row, cells] of rows.entries()) {
			for (const [column, cell] of cells.entries()) {
				await insert("table_cells", {
					table_cell_id: `${tableId}-r${row}-c${column}`, table_artifact_id: tableId,
					row_index: row, column_index: column, cell_text: cell,
				});
			}
		}
	}

	for (const [facet, key] of [["source_type", "requesterType"], ["decision_maker", "department"]]) {
		for (const value of new Set(records.map((record) => record[key]))) {
			await insert("facet_counts", {
				facet_count_id: `${facet}:${value}`, facet_name: facet, facet_value: value,
				result_count: records.filter((record) => record[key] === value).length, generated_at: now,
			});
		}
	}
	console.log(`Seeded ${records.length} invented demo records into ${stateDir} (release ${releaseId}).`);
} finally {
	await mf.dispose();
}
