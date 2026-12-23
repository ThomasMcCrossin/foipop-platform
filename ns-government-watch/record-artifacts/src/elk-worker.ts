import { parentPort, workerData } from 'node:worker_threads';
import { createRequire } from 'node:module';
import type { ELK as ElkInstance } from 'elkjs';
// elkjs is CommonJS; give its constructor the upstream instance interface.
const ELK = createRequire(import.meta.url)('elkjs/lib/elk.bundled.js') as new () => ElkInstance;
// No input layout options or executable spec. Only application-owned topology.
const elk = new ELK();
try { parentPort!.postMessage(await elk.layout(workerData)); }
catch (error) { parentPort!.postMessage({error: String(error)}); }
