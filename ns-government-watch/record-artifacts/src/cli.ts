import { renderRecord, renderTableDataset, type PublicationMetadata, type RecordDataset, type DatasetRenderOptions, type RelatedRelease, type PageScan } from './render.js';
const chunks: Buffer[] = [];
let size = 0;
for await (const chunk of process.stdin) {
  size += chunk.length;
  if (size > 128 * 1024 * 1024) throw new Error('one record exceeds CLI input bound; retain source and report residual');
  chunks.push(chunk);
}
try {
  const input: unknown = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  let html: string;
  if (process.argv[3] === '--dataset-page') {
    // One table's own page: {dataset, options}. The stylesheet argument wins over options.
    const envelope = input as {dataset: unknown; options?: DatasetRenderOptions};
    html = renderTableDataset(envelope.dataset, {...(envelope.options ?? {}), stylesheetURL: process.argv[2]});
  } else {
    const envelope = input as {artifact: unknown; metadata: PublicationMetadata; datasets?: RecordDataset[]; related_releases?: RelatedRelease[]; page_scans?: PageScan[]};
    html = process.argv[3] === '--metadata'
      ? await renderRecord(envelope.artifact, process.argv[2], envelope.metadata, envelope.datasets ?? [], envelope.related_releases ?? [], envelope.page_scans ?? [])
      : await renderRecord(input, process.argv[2]);
  }
  process.stdout.write(JSON.stringify({html}));
} catch (error) {
  console.error(error instanceof Error ? error.message : String(error)); process.exitCode = 1;
}
