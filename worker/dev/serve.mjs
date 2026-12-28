// Local vHub Worker on a port with temporary D1/R2/DO state, used by dev/local.py and checks.
// One Miniflare/workerd process only; dispose on SIGTERM/SIGINT.
import fs from "node:fs";
import path from "node:path";
import { Miniflare } from "miniflare";
import { configProblems } from "../env_check.js";

const args = process.argv.slice(2);
const opt = (name, fallback = "") => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : fallback; };
const port = Number(opt("--port", "8790"));
const state = opt("--state", "") || fs.mkdtempSync("/tmp/opencode/vhub-state-");
const seed = opt("--seed", "");
const issuer = opt("--issuer", "http://127.0.0.1:8791");
const mainOrigin = opt("--main-origin", `http://127.0.0.1:${port}`);
const oldOrigin = opt("--old-origin", "http://hub.crowdersoup.com");
const fakeResend = opt("--resend", "");
const resendKey = opt("--resend-key", process.env.RESEND_KEY ?? "re_test");
const dev = opt("--dev", "1") === "1";
const clientId = opt("--client-id", "vhub");
const clientSecret = opt("--client-secret", "dev-secret");
const signingKey = opt("--signing-key", "ZGV2ZWxvcG1lbnQtb25seS1rZXktMzItYnl0ZXMhISE=");
const signupOpen = opt("--signup-open", dev ? "1" : "0");
const vtodoUrl = opt("--vtodo-url", process.env.VTODO_API_URL || "");
const vtodoToken = opt("--vtodo-token", process.env.VTODO_API_TOKEN || "");
const vjournalUrl = opt("--vjournal-url", process.env.VJOURNAL_API_URL || "");
const vjournalToken = opt("--vjournal-token", process.env.VJOURNAL_API_TOKEN || "");
const hubSource = opt("--hub-source", process.env.HUB_SOURCE || (dev ? "fixture" : ""));
const sentryDsn = opt("--sentry-dsn", process.env.SENTRY_DSN ?? "");
const sentryEnvironment = opt("--sentry-environment", process.env.SENTRY_ENVIRONMENT ?? "production");
const sentryRelease = opt("--sentry-release", process.env.SENTRY_RELEASE ?? "");
const loaderToken = opt("--loader-token", process.env.LOADER_TOKEN ?? "");
const exportToken = opt("--export-token", process.env.EXPORT_TOKEN ?? "");
const fixedNow = opt("--fixed-now", process.env.FIXED_NOW ?? "");
const opsKey = opt("--ops-key", process.env.OPS_KEY ?? "");
const vuploadFake = opt("--vupload-fake", process.env.VUPLOAD_FAKE_URL ?? "");
const exportPauseMs = opt("--export-pause", process.env.EXPORT_PAUSE_MS ?? "0");
const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const configIssues = configProblems({
	DEV: dev ? "1" : "0", HUB_SOURCE: hubSource, VTODO_API_URL: vtodoUrl, VTODO_API_TOKEN: vtodoToken,
	VJOURNAL_API_URL: vjournalUrl, VJOURNAL_API_TOKEN: vjournalToken, SIGNING_KEY: signingKey,
	ISSUER: issuer, OIDC_CLIENT_ID: clientId, OIDC_CLIENT_SECRET: clientSecret,
	MAIN_ORIGIN: mainOrigin, OLD_ORIGIN: oldOrigin, SIGNUP_OPEN: signupOpen,
});
if (configIssues.length) {
	console.error(`vhub: refusing to start: ${configIssues.join("; ")}`);
	process.exit(1);
}
const read = (f) => fs.readFileSync(path.join(root, f), "utf8");
const sharedLimits = fs.readFileSync(path.join(root, "../../vSuite-blood/common/dev/d1_limits.mjs"), "utf8");
// The simulator answers D1 calls in no time, and Cloudflare in tens of milliseconds. So with --d1-delay (also 0) they are
// counted, answered that much later, and told at /__d1. Around the app, not in it.
const d1Delay = opt("--d1-delay", "");
const answerDelay = opt("--answer-delay", "0"); // the way from the laptop to Cloudflare and back, for each request
// Always: R2 refuses an empty cursor when listing (error 10023, trial of 2026-12-28), and the simulator takes it.
const asR2 = `const r2 = (b) => new Proxy(b, { get: (t, k) => k === "list" ? async (o) => { if (o?.cursor === "") throw new Error("list: Continuation token is not valid. (10023)"); return t.list(o); } : typeof t[k] === "function" ? t[k].bind(t) : t[k] });`;
const limitImport = `import { wrapD1, checkD1Sql, checkD1Params, checkD1Rows } from "./d1_limits.js";`;
const strict = `import app, { HubLive } from "./worker.js"; export { HubLive };
${limitImport}
${asR2}
const of = (env) => new Proxy(env, { get: (t, k) => k === "FILES" ? r2(t.FILES) : k === "DB" ? wrapD1(t.DB) : t[k] });
export default { fetch: (req, env, ctx) => app.fetch(req, of(env), ctx), scheduled: (e, env, ctx) => app.scheduled(e, of(env), ctx) };`;
const counted = `import app, { HubLive } from "./worker.js"; export { HubLive };
${limitImport}
${asR2}
let calls = 0;
const slow = (what) => async (...a) => { calls++; await new Promise((r) => setTimeout(r, ${Number(d1Delay)})); return what(...a); };
const wrap = (s, q) => { checkD1Sql(q); return {
  raw_: s,
  bind: (...a) => { checkD1Params(a); checkD1Sql(q, a); return wrap(s.bind(...a), q); },
  run: slow(async (...a) => { checkD1Params(a); return s.run(...a); }),
  all: slow(async (...a) => { checkD1Params(a); const r = await s.all(...a); checkD1Rows(r?.results ?? r); return r; }),
  first: slow(async (...a) => { checkD1Params(a); const r = await s.first(...a); if (r) checkD1Rows(r); return r; }),
  raw: slow(async (...a) => { const r = await s.raw(...a); if (Array.isArray(r)) { const first = a[0] && a[0].columnNames ? r.slice(1) : r; checkD1Rows(first); } return r; }),
}; };
const of = (env) => new Proxy(env, { get: (t, k) => k === "FILES" ? r2(t.FILES) : k === "DB" ? {
  prepare: (q) => wrap(t.DB.prepare(q), q),
  batch: slow(async (l) => { const out = await t.DB.batch(l.map((s) => s.raw_)); if (Array.isArray(out)) for (const item of out) if (item && Array.isArray(item.results)) checkD1Rows(item.results); return out; }),
  exec: slow((q) => { checkD1Sql(q); return t.DB.exec(q); }),
} : t[k] });
export default {
	async fetch(req, env, ctx) { if (new URL(req.url).pathname === "/__d1") { const n = calls; calls = 0; return Response.json(n); } if (new URL(req.url).pathname.startsWith("/_load")) await new Promise((r) => setTimeout(r, ${Number(answerDelay)})); return app.fetch(req, of(env), ctx); },
	scheduled(e, env, ctx) { return app.scheduled(e, of(env), ctx); },
};`;
const manifest = {
	mainModule: "as_cloudflare.js",
	modules: {
		"as_cloudflare.js": { type: "esm", contents: d1Delay ? counted : strict },
		"d1_limits.js": { type: "esm", contents: sharedLimits },
		"worker.js": { type: "esm", contents: read("worker.js") },
		"env_check.js": { type: "esm", contents: read("env_check.js") },
		"report.js": { type: "esm", contents: read("report.js") },
		"photo_prep.js": { type: "esm", contents: read("photo_prep.js") },
		"build/worker.js": { type: "esm", contents: read("build/worker.js") },
		"build/shim.mjs": { type: "esm", contents: read("build/shim.mjs") },
		"build/static.js": { type: "esm", contents: read("build/static.js") },
		"build/app.wasm": { type: "wasm", contents: fs.readFileSync(path.join(root, "build/app.wasm")) },
		"vendor/vsuite/js/sse.mjs": { type: "esm", contents: read("vendor/vsuite/js/sse.mjs") },
		"vendor/vsuite/js/fetch.mjs": { type: "esm", contents: read("vendor/vsuite/js/fetch.mjs") },
		"vendor/qrcode.mjs": { type: "esm", contents: read("vendor/qrcode.mjs") },
	},
};
const env = {
	DB: { type: "d1", id: "00000000-0000-4000-8000-000000000000" },
	FILES: { type: "r2", name: "vhub-files", dev: { experimentalS3Credentials: { accessKeyId: "test-access", secretAccessKey: "test-secret" } } },
	MAIN_ORIGIN: { type: "text", value: mainOrigin },
	OLD_ORIGIN: { type: "text", value: oldOrigin },
	ISSUER: { type: "text", value: issuer },
	OIDC_CLIENT_ID: { type: "text", value: clientId },
	OIDC_CLIENT_SECRET: { type: "text", value: clientSecret },
	SIGNING_KEY: { type: "text", value: signingKey },
	RESEND_KEY: { type: "text", value: resendKey },
	MAIL_FROM: { type: "text", value: "vHub <hub@email.crowder.cloud>" },
	SENTRY_DSN: { type: "text", value: sentryDsn },
	SENTRY_ENVIRONMENT: { type: "text", value: sentryEnvironment },
	SENTRY_RELEASE: { type: "text", value: sentryRelease },
	LOADER_TOKEN: { type: "text", value: loaderToken },
	EXPORT_TOKEN: { type: "text", value: exportToken },
	FIXED_NOW: { type: "text", value: fixedNow },
	OPS_KEY: { type: "text", value: opsKey },
	VUPLOAD_FAKE_URL: { type: "text", value: vuploadFake },
	EXPORT_PAUSE_MS: { type: "text", value: exportPauseMs },
	SIGNUP_OPEN: { type: "text", value: signupOpen },
	DEV: { type: "text", value: dev ? "1" : "0" },
	HUB_SOURCE: { type: "text", value: hubSource },
	VTODO_API_URL: { type: "text", value: vtodoUrl },
	VTODO_API_TOKEN: { type: "text", value: vtodoToken },
	VJOURNAL_API_URL: { type: "text", value: vjournalUrl },
	VJOURNAL_API_TOKEN: { type: "text", value: vjournalToken },
};
// Outbound network goes through Node fetch so local fake OIDC/Resend servers on loopback work.
const outbound = {
	type: "fetcher",
	async handler(request) {
		const url = new URL(request.url);
		try {
			const body = request.method === "GET" || request.method === "HEAD" ? undefined : await request.arrayBuffer();
			let target = url;
			if (fakeResend && url.hostname === "api.resend.com") {
				target = new URL(fakeResend); target.pathname = url.pathname;
			}
			return await fetch(target.href, { method: request.method, headers: Object.fromEntries(request.headers), body });
		} catch (e) {
			console.error("outbound fetch failed", url.href, e?.message ?? e);
			throw e;
		}
	},
};
const mf = new Miniflare({
	host: "127.0.0.1",
	port,
	unsafeTriggerHandlers: true, // /cdn-cgi/local/scheduled runs the real cron entry
	workers: [{
		config: {
			name: "vhub",
			compatibilityDate: "2026-12-22",
			manifest,
			env,
			exports: { HubLive: { type: "durable-object", storage: "sqlite" } },
		},
		dev: { outboundService: outbound },
	}],
	...(state ? { resourcePersistencePath: state } : {}),
});
const db = await mf.getD1Database("DB");
function splitSql(sql) {
	const out = [];
	let cur = "";
	let inTrigger = false;
	for (const line of sql.split("\n")) {
		const t = line.trim();
		if (!t || t.startsWith("--")) continue;
		cur += line + "\n";
		if (/^CREATE\s+TRIGGER\b/i.test(t)) inTrigger = true;
		if (inTrigger) {
			if (/^END\s*;?$/i.test(t)) { out.push(cur.trim()); cur = ""; inTrigger = false; }
			continue;
		}
		const parts = cur.split(";");
		cur = parts.pop();
		for (const part of parts) if (part.trim()) out.push(part.trim());
	}
	if (cur.trim()) out.push(cur.trim());
	return out;
}
async function applySql(sql) {
	for (const stmt of splitSql(sql)) await db.prepare(stmt).run();
}
await db.prepare("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY)").run();
for (const name of fs.readdirSync(path.join(root, "migrations")).filter((f) => f.endsWith(".sql")).sort()) {
	const done = await db.prepare("SELECT name FROM schema_migrations WHERE name = ?").bind(name).first();
	if (!done) {
		await applySql(read("migrations/" + name));
		await db.prepare("INSERT INTO schema_migrations (name) VALUES (?)").bind(name).run();
	}
}
if (seed) await applySql(fs.readFileSync(seed, "utf8"));
fs.writeFileSync(path.join(state, "ready"), "1");
let stopping = false;
const stop = async () => {
	if (stopping) return;
	stopping = true;
	try { await mf.dispose(); } catch {}
	process.exit(0);
};
process.on("SIGTERM", stop);
process.on("SIGINT", stop);
console.log(`vhub worker on http://127.0.0.1:${port} (main ${mainOrigin}, old ${oldOrigin}, issuer ${issuer})`);
