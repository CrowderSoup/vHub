// Local vHub Worker on a port with temporary D1/R2/DO state, used by dev/local.py and checks.
// One Miniflare/workerd process only; dispose on SIGTERM/SIGINT.
import fs from "node:fs";
import path from "node:path";
import { Miniflare } from "miniflare";

const args = process.argv.slice(2);
const opt = (name, fallback = "") => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : fallback; };
const port = Number(opt("--port", "8790"));
const state = opt("--state", "") || fs.mkdtempSync("/tmp/opencode/vhub-state-");
const seed = opt("--seed", "");
const issuer = opt("--issuer", "http://127.0.0.1:8791");
const mainOrigin = opt("--main-origin", `http://127.0.0.1:${port}`);
const oldOrigin = opt("--old-origin", "http://hub.crowdersoup.com");
const fakeResend = opt("--resend", "");
const dev = opt("--dev", "1") === "1";
const clientId = opt("--client-id", "vhub");
const clientSecret = opt("--client-secret", "dev-secret");
const signingKey = opt("--signing-key", "ZGV2ZWxvcG1lbnQtb25seS1rZXktMzItYnl0ZXMhISE=");
const signupOpen = opt("--signup-open", "1");
const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const read = (f) => fs.readFileSync(path.join(root, f), "utf8");
const manifest = {
	mainModule: "worker.js",
	modules: {
		"worker.js": { type: "esm", contents: read("worker.js") },
		"build/worker.js": { type: "esm", contents: read("build/worker.js") },
		"build/shim.mjs": { type: "esm", contents: read("build/shim.mjs") },
		"build/static.js": { type: "esm", contents: read("build/static.js") },
		"build/app.wasm": { type: "wasm", contents: fs.readFileSync(path.join(root, "build/app.wasm")) },
		"vendor/vsuite/js/sse.mjs": { type: "esm", contents: read("vendor/vsuite/js/sse.mjs") },
		"vendor/vsuite/js/fetch.mjs": { type: "esm", contents: read("vendor/vsuite/js/fetch.mjs") },
	},
};
const env = {
	DB: { type: "d1", id: "00000000-0000-4000-8000-000000000000" },
	FILES: { type: "r2", name: "vhub-files" },
	MAIN_ORIGIN: { type: "text", value: mainOrigin },
	OLD_ORIGIN: { type: "text", value: oldOrigin },
	ISSUER: { type: "text", value: issuer },
	OIDC_CLIENT_ID: { type: "text", value: clientId },
	OIDC_CLIENT_SECRET: { type: "text", value: clientSecret },
	SIGNING_KEY: { type: "text", value: signingKey },
	RESEND_KEY: { type: "text", value: "re_test" },
	MAIL_FROM: { type: "text", value: "vHub <hub@email.crowder.cloud>" },
	SIGNUP_OPEN: { type: "text", value: signupOpen },
	DEV: { type: "text", value: dev ? "1" : "0" },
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
async function applySql(sql) {
	const clean = sql.split("\n").filter((line) => !line.trim().startsWith("--")).join("\n");
	for (const raw of clean.split(";")) {
		const stmt = raw.trim();
		if (stmt.length) await db.prepare(stmt).run();
	}
}
const has = await db.prepare("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'users_user'").first();
if (!has) await applySql(read("migrations/0001_core.sql"));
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
