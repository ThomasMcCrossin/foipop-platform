// foipop-public-worker — example Cloudflare Worker config.
//
// `cloudflare.config.ts` is tracked and ready to use, so there is nothing to copy;
// `cloudflare.config.example.ts` is an identical reference copy. Tracked
// identifiers are placeholders on purpose: the live D1 database, R2 bucket,
// public release id and custom domains are per-release and deployment-local, so
// a plain checkout cannot reach a live surface.
//
// Local development needs no real identifiers: `npm run dev` uses the `local`
// mode below and serves placeholder bindings.
//
// Live deploy (staging first, then production):
//   FOIPOP_DEPLOY_CONFIG=<deployment-local flattened config> \
//     cf deploy --mode staging|production
// FOIPOP_DEPLOY_CONFIG is the flattened deployment config a release is already
// published from. Every binding, var and custom domain the Worker has live comes
// from it verbatim; a missing or mismatched file fails the deploy instead of
// shipping placeholders.
//
// D1 schema is never applied from here. This directory's migrations/ holds only
// the adopted 0001 baseline; compact/candidate schema work follows the publish
// runbook.
import { readFileSync } from "node:fs";
import { bindings, defineConfig, type D1Binding, type R2Binding, type TextBinding, type WorkerConfig } from "cf/config";

type Env = Record<string, TextBinding | D1Binding | R2Binding>;

/** The flattened, deployment-local config one live deploy is built from. Untracked by design. */
type Deployment = {
	name?: string;
	routes?: { pattern?: string; custom_domain?: boolean }[];
	vars?: Record<string, string>;
	d1_databases?: { binding?: string; database_id?: string; database_name?: string }[];
	r2_buckets?: { binding?: string; bucket_name?: string }[];
};

function fail(message: string): never {
	throw new Error(message);
}

/** A live Worker definition whose bindings, vars and domains come from FOIPOP_DEPLOY_CONFIG. */
function deployed(name: string): WorkerConfig {
	const path = process.env.FOIPOP_DEPLOY_CONFIG?.trim();
	if (!path) {
		fail(
			`deploying ${name} needs FOIPOP_DEPLOY_CONFIG: point it at the flattened ` +
				`deployment config the release is published from.`,
		);
	}
	const config = JSON.parse(readFileSync(path, "utf8")) as Deployment & { env?: unknown };
	if (config.env) fail(`${path} is a tracked or env-scoped config; point FOIPOP_DEPLOY_CONFIG at a flattened deployment config`);
	if (config.name !== name) fail(`${path} names the Worker "${config.name}", not "${name}"; use the mode that matches it`);

	const vars = config.vars ?? {};
	if (!vars.PUBLIC_RELEASE_ID?.trim()) fail(`${path} has no PUBLIC_RELEASE_ID; /health would report worker_d1_release_mismatch`);
	if (vars.PUBLIC_BETA_BANNER !== "0" && vars.PUBLIC_BETA_BANNER !== "1") {
		fail(`${path} needs PUBLIC_BETA_BANNER "0" (post-beta: footer feedback link) or "1" (beta banner); got ${JSON.stringify(vars.PUBLIC_BETA_BANNER)}`);
	}
	if (!["compact", "dual", "legacy"].includes(vars.PUBLIC_SERVING_MODE ?? "")) {
		fail(`${path} needs PUBLIC_SERVING_MODE compact, dual or legacy; got ${JSON.stringify(vars.PUBLIC_SERVING_MODE)}`);
	}

	const env: Env = {};
	for (const [key, value] of Object.entries(vars)) env[key] = bindings.text(value);
	for (const database of config.d1_databases ?? []) {
		if (!database.binding || !database.database_id) fail(`${path}: a d1_databases entry needs binding and database_id`);
		env[database.binding] = bindings.d1({ name: database.database_name, id: database.database_id });
	}
	for (const bucket of config.r2_buckets ?? []) {
		if (!bucket.binding || !bucket.bucket_name) fail(`${path}: an r2_buckets entry needs binding and bucket_name`);
		env[bucket.binding] = bindings.r2({ name: bucket.bucket_name });
	}
	// The Worker reads all three on nearly every request; a config that loses one serves 500s.
	for (const [binding, type] of [["DB", "d1"], ["PUBLIC_OBJECTS", "r2"]] as const) {
		if (env[binding]?.type !== type) fail(`${path} declares no ${binding} ${type} binding; the Worker cannot serve without it`);
	}
	if (!vars.SITE_TITLE?.trim()) fail(`${path} has no SITE_TITLE; every HTML page renders it`);

	const domains: string[] = [];
	for (const route of config.routes ?? []) {
		if (!route.custom_domain || !route.pattern) {
			fail(`${path}: route ${route.pattern} is not a custom domain; this config carries custom domains only`);
		}
		domains.push(route.pattern);
	}
	if (!domains.length) fail(`${path} declares no custom domain; the public site is served only on its domains`);

	return {
		name,
		compatibilityDate: "2026-07-04",
		entrypoint: "src/index.ts",
		workersDev: false,
		previewUrls: false,
		observability: { enabled: true },
		domains,
		env,
	};
}

/** Local development only (`npm run dev`): placeholders, no Workers.dev or custom domain. */
function local(): WorkerConfig {
	return {
		name: "foipop-public-worker-local",
		compatibilityDate: "2026-07-04",
		entrypoint: "src/index.ts",
		workersDev: false,
		previewUrls: false,
		observability: { enabled: true },
		env: {
			SITE_TITLE: bindings.text("Nova Scotia FOIPOP Records (demo data)"),
			PUBLIC_BASE_URL: bindings.text("http://localhost:8787"),
			// The release `npm run seed:local` creates, so /health can verify it.
			PUBLIC_RELEASE_ID: bindings.text("demo-local"),
			PUBLIC_SERVING_MODE: bindings.text("legacy"),
			PUBLIC_BETA_BANNER: bindings.text("1"),
			COMPACT_RELEASE_ID: bindings.text(""),
			DB: bindings.d1({
				name: "foipop-public-local-placeholder",
				id: "11111111-1111-1111-1111-111111111111",
			}),
			COMPACT_CANDIDATE: bindings.d1({
				name: "foipop-compact-candidate-local-placeholder",
				id: "33333333-3333-3333-3333-333333333333",
			}),
			PUBLIC_OBJECTS: bindings.r2({ name: "foipop-public-local-placeholder" }),
		},
	};
}

export default defineConfig((ctx) => {
	switch (ctx.mode) {
		case "local":
			return { worker: local() };
		case "staging":
			return { worker: deployed("foipop-public-worker-staging") };
		// Undefined is `cf deploy` without a mode, which is production, matching the old default.
		case undefined:
		case "production":
			return { worker: deployed("foipop-public-worker") };
		default:
			fail(`unknown --mode ${ctx.mode}: use production, staging or local`);
	}
});
