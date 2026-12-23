#!/usr/bin/env node

import { createReadStream, createWriteStream } from "node:fs";
import { mkdir, readdir, stat, writeFile } from "node:fs/promises";
import { basename, join, resolve } from "node:path";
import { createInterface } from "node:readline";

const DEFAULT_TABLE_ORDER = [
  "import_batches",
  "artifact_objects",
  "organizations",
  "documents",
  "pages",
  "page_quality_features",
  "prompt_versions",
  "model_runs",
  "page_classifications",
  "page_text_layers",
  "page_regions",
  "image_descriptions",
  "region_representations",
  "table_artifacts",
  "table_columns",
  "table_rows",
  "table_cells",
  "chart_artifacts",
  "chart_axes",
  "chart_series",
  "chart_datapoints",
  "diagram_artifacts",
  "diagram_nodes",
  "diagram_edges",
  "visual_evidence_crops",
  "cleanup_queue",
  "search_chunks",
  "topics",
  "topic_links",
  "entities",
  "entity_mentions",
  "document_links",
  "collections",
  "collection_items",
  "facet_counts",
  "site_exports",
  "review_decisions",
  "public_releases",
  "public_release_objects",
  "public_release_artifacts",
  "public_release_leases",
  "public_release_receipts",
  "public_release_state",
];

const DEFAULT_MAX_CHUNK_BYTES = 2 * 1024 * 1024;
const DEFAULT_MAX_ROWS_PER_INSERT = 10;
const SINGLE_ROW_INSERT_TABLES = new Set([
  "model_runs",
  "page_regions",
  "region_representations",
]);

function usage() {
  return `
Usage:
  node scripts/build-d1-sql-chunks.mjs --input <projection/d1_jsonl> --output <sql-dir> [options]

Options:
  --input <dir>              Directory containing projection *.jsonl table files.
  --output <dir>             Directory where chunked .sql files and manifest.json are written.
  --tables <a,b,c>           Optional comma-separated table list. Defaults to all *.jsonl files in stable import order.
  --max-chunk-bytes <n>      Approximate max bytes per SQL chunk. Default: ${DEFAULT_MAX_CHUNK_BYTES}.
  --max-rows-per-insert <n>  Max VALUES rows per INSERT statement. Default: ${DEFAULT_MAX_ROWS_PER_INSERT}.
  --insert-mode <mode>       One of insert, ignore, replace. Default: insert.
  --limit-rows <n>           Optional per-table row limit for smoke tests.
  --dry-run                  Read JSONL and report planned chunks without writing SQL files.
  --help                     Show this help.

The script is offline-only: it reads local JSONL and writes deterministic SQL files.
It does not contact Cloudflare.
`.trim();
}

function parseArgs(argv) {
  const args = {
    maxChunkBytes: DEFAULT_MAX_CHUNK_BYTES,
    maxRowsPerInsert: DEFAULT_MAX_ROWS_PER_INSERT,
    insertMode: "insert",
    dryRun: false,
    limitRows: null,
    tables: null,
  };

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--help" || arg === "-h") {
      args.help = true;
    } else if (arg === "--dry-run") {
      args.dryRun = true;
    } else if (arg === "--input") {
      args.input = argv[++i];
    } else if (arg === "--output") {
      args.output = argv[++i];
    } else if (arg === "--tables") {
      args.tables = argv[++i].split(",").map((value) => value.trim()).filter(Boolean);
    } else if (arg === "--max-chunk-bytes") {
      args.maxChunkBytes = parsePositiveInteger(argv[++i], arg);
    } else if (arg === "--max-rows-per-insert") {
      args.maxRowsPerInsert = parsePositiveInteger(argv[++i], arg);
    } else if (arg === "--limit-rows") {
      args.limitRows = parsePositiveInteger(argv[++i], arg);
    } else if (arg === "--insert-mode") {
      args.insertMode = argv[++i];
    } else {
      throw new Error(`Unknown argument: ${arg}`);
    }
  }

  if (args.help) {
    return args;
  }
  if (!args.input) {
    throw new Error("Missing required --input <dir>");
  }
  if (!args.output && !args.dryRun) {
    throw new Error("Missing required --output <dir> unless --dry-run is set");
  }
  if (!["insert", "ignore", "replace"].includes(args.insertMode)) {
    throw new Error("--insert-mode must be one of: insert, ignore, replace");
  }
  return args;
}

function parsePositiveInteger(value, name) {
  const parsed = Number.parseInt(value, 10);
  if (!Number.isSafeInteger(parsed) || parsed <= 0) {
    throw new Error(`${name} must be a positive integer`);
  }
  return parsed;
}

function quoteIdentifier(identifier) {
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(identifier)) {
    throw new Error(`Unsafe SQL identifier: ${identifier}`);
  }
  return `"${identifier}"`;
}

function sqlLiteral(value) {
  if (value === null || value === undefined) {
    return "NULL";
  }
  if (typeof value === "number") {
    return Number.isFinite(value) ? String(value) : "NULL";
  }
  if (typeof value === "boolean") {
    return value ? "1" : "0";
  }
  if (typeof value === "string") {
    return `'${value.replaceAll("'", "''")}'`;
  }
  return `'${JSON.stringify(value).replaceAll("'", "''")}'`;
}

async function listTables(inputDir, requestedTables) {
  const entries = await readdir(inputDir);
  const jsonlTables = new Set(
    entries
      .filter((entry) => entry.endsWith(".jsonl"))
      .map((entry) => entry.slice(0, -".jsonl".length)),
  );

  if (jsonlTables.has("record_search_sets") || jsonlTables.has("release_records")) {
    throw new Error("Compact v2 input requires scripts/compact_publish.py plan/import (dependency order, statement bounds, exact retries and measured-write budget). This helper is legacy-only.");
  }

  if (requestedTables) {
    for (const table of requestedTables) {
      if (!jsonlTables.has(table)) {
        throw new Error(`No JSONL file found for requested table: ${table}`);
      }
    }
    return requestedTables;
  }

  const ordered = DEFAULT_TABLE_ORDER.filter((table) => jsonlTables.has(table));
  const remaining = [...jsonlTables]
    .filter((table) => !DEFAULT_TABLE_ORDER.includes(table))
    .sort();
  return [...ordered, ...remaining];
}

function insertPrefix(insertMode) {
  if (insertMode === "ignore") {
    return "INSERT OR IGNORE INTO";
  }
  if (insertMode === "replace") {
    return "INSERT OR REPLACE INTO";
  }
  return "INSERT INTO";
}

class ChunkWriter {
  constructor({ outputDir, dryRun, maxChunkBytes }) {
    this.outputDir = outputDir;
    this.dryRun = dryRun;
    this.maxChunkBytes = maxChunkBytes;
    this.chunkIndex = 0;
    this.currentStream = null;
    this.currentBytes = 0;
    this.currentPath = null;
    this.files = [];
  }

  async writeStatement(statement) {
    const byteLength = Buffer.byteLength(statement);
    if (!this.currentPath || this.currentBytes + byteLength > this.maxChunkBytes) {
      await this.rotate();
    }
    if (!this.dryRun) {
      await writeToStream(this.currentStream, statement);
    }
    this.currentBytes += byteLength;
  }

  async rotate() {
    await this.close();
    this.chunkIndex += 1;
    const fileName = `chunk-${String(this.chunkIndex).padStart(5, "0")}.sql`;
    this.currentPath = this.outputDir ? join(this.outputDir, fileName) : fileName;
    this.currentBytes = 0;
    this.files.push({
      file: fileName,
      bytes: 0,
      statement_count: 0,
    });
    if (!this.dryRun) {
      this.currentStream = createWriteStream(this.currentPath, { encoding: "utf8" });
    }
  }

  async noteStatement() {
    const current = this.files[this.files.length - 1];
    current.bytes = this.currentBytes;
    current.statement_count += 1;
  }

  async close() {
    if (!this.currentStream) {
      return;
    }
    await new Promise((resolvePromise, rejectPromise) => {
      this.currentStream.end((error) => {
        if (error) {
          rejectPromise(error);
        } else {
          resolvePromise();
        }
      });
    });
    this.currentStream = null;
  }
}

function writeToStream(stream, value) {
  return new Promise((resolvePromise, rejectPromise) => {
    stream.write(value, (error) => {
      if (error) {
        rejectPromise(error);
      } else {
        resolvePromise();
      }
    });
  });
}

async function processTable({ table, inputPath, writer, args }) {
  const fileStats = await stat(inputPath);
  const rl = createInterface({
    input: createReadStream(inputPath, { encoding: "utf8" }),
    crlfDelay: Infinity,
  });

  let columns = null;
  let rows = [];
  let rowCount = 0;
  let insertCount = 0;
  const prefix = insertPrefix(args.insertMode);
  const maxRowsPerInsert = SINGLE_ROW_INSERT_TABLES.has(table) ? 1 : args.maxRowsPerInsert;

  async function flushRows() {
    if (rows.length === 0 || !columns) {
      return;
    }
    const columnSql = columns.map(quoteIdentifier).join(", ");
    const valuesSql = rows
      .map((row) => `(${columns.map((column) => sqlLiteral(row[column])).join(", ")})`)
      .join(",\n");
    const statement = `${prefix} ${quoteIdentifier(table)} (${columnSql}) VALUES\n${valuesSql};\n`;
    await writer.writeStatement(statement);
    await writer.noteStatement();
    insertCount += 1;
    rows = [];
  }

  for await (const line of rl) {
    if (!line.trim()) {
      continue;
    }
    const row = JSON.parse(line);
    if (!columns) {
      columns = Object.keys(row).sort();
    }
    rows.push(row);
    rowCount += 1;
    if (rows.length >= maxRowsPerInsert) {
      await flushRows();
    }
    if (args.limitRows && rowCount >= args.limitRows) {
      break;
    }
  }
  await flushRows();

  return {
    table,
    input_file: basename(inputPath),
    input_bytes: fileStats.size,
    columns,
    rows: rowCount,
    insert_statements: insertCount,
  };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    console.log(usage());
    return;
  }

  const inputDir = resolve(args.input);
  const outputDir = args.output ? resolve(args.output) : null;
  const tables = await listTables(inputDir, args.tables);

  if (outputDir && !args.dryRun) {
    await mkdir(outputDir, { recursive: true });
  }

  const writer = new ChunkWriter({
    outputDir,
    dryRun: args.dryRun,
    maxChunkBytes: args.maxChunkBytes,
  });

  const tableResults = [];
  for (const table of tables) {
    const inputPath = join(inputDir, `${table}.jsonl`);
    tableResults.push(await processTable({ table, inputPath, writer, args }));
  }
  await writer.close();

  const manifest = {
    generated_at: new Date().toISOString(),
    input_dir: inputDir,
    output_dir: outputDir,
    dry_run: args.dryRun,
    insert_mode: args.insertMode,
    max_chunk_bytes: args.maxChunkBytes,
    max_rows_per_insert: args.maxRowsPerInsert,
    limit_rows: args.limitRows,
    tables: tableResults,
    chunks: writer.files,
  };

  if (outputDir && !args.dryRun) {
    await writeFile(join(outputDir, "manifest.json"), `${JSON.stringify(manifest, null, 2)}\n`);
  }

  console.log(JSON.stringify(manifest, null, 2));
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
