import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

// Starts the offline fixture server, waits for it to listen, then stops it.
async function start(env) {
  const child = spawn(process.execPath, ["--experimental-strip-types", fileURLToPath(new URL("./compact-local.mjs", import.meta.url))],
    { env: { ...process.env, COMPACT_FIXTURE_PORT: "0", ...env }, stdio: ["ignore", "pipe", "pipe"] });
  let stdout = "", stderr = "";
  child.stderr.on("data", (chunk) => { stderr += chunk; });
  const exited = new Promise((done) => child.once("exit", done));
  await new Promise((ready, fail) => {
    child.stdout.on("data", (chunk) => { stdout += chunk; if (stdout.includes("FIXTURE_READY")) ready(); });
    exited.then(() => fail(new Error(stderr)));
  });
  child.kill("SIGTERM");
  await exited;
  return stdout;
}

test("fixture server writes to any explicit output directory", { timeout: 60000 }, async (t) => {
  const output = mkdtempSync(join(tmpdir(), "compact-local-explicit-"));
  t.after(() => rmSync(output, { recursive: true, force: true }));
  await start({ COMPACT_FIXTURE_OUTPUT: output });
  assert.ok(existsSync(join(output, "worker.mjs")));
});

test("fixture server defaults to a fresh OS temp directory", { timeout: 60000 }, async (t) => {
  const stdout = await start({ COMPACT_FIXTURE_OUTPUT: "" });
  const output = /^FIXTURE_OUTPUT (.+)$/m.exec(stdout)?.[1];
  assert.ok(output, stdout);
  t.after(() => rmSync(output, { recursive: true, force: true }));
  assert.equal(dirname(output), tmpdir());
  assert.match(basename(output), /^foipop-compact-fixture-/);
});
