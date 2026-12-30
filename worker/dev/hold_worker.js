// Test-only entry (used only by dev/check_close_lock.py): hold D1 statements matching a pattern
// after the Worker's open-state check and before they run, until /__test/hold/release. The edge
// creates the server with this module instead of worker.js; production never includes it.
import worker from "./worker.js";
export { HubLive } from "./worker.js";

let armed = null;
let id = 0;
const wait = (ms) => new Promise((done) => setTimeout(done, ms));
const enc = new TextEncoder();

function arm(pattern, all) {
	id += 1;
	armed = { pattern: new RegExp(pattern), all: Boolean(all), arrived: 0, released: false, id };
}

async function gate(sql) {
	if (!armed || !armed.pattern.test(sql)) return;
	if (!armed.all && armed.arrived > 0) return;
	armed.arrived += 1;
	const mine = armed;
	while (!mine.released) await wait(10);
}

function wrapStmt(stmt, sql) {
	return new Proxy(stmt, {
		get(target, prop) {
			if (prop === "__sql") return sql;
			if (prop === "bind") return (...args) => wrapStmt(target.bind(...args), sql);
			if (["first", "all", "raw", "run"].includes(prop)) return async (...args) => {
				await gate(sql);
				return target[prop](...args);
			};
			const v = Reflect.get(target, prop, target);
			return typeof v === "function" ? v.bind(target) : v;
		},
	});
}

function proxyEnv(env) {
	if (!env.DB) return env;
	const db = new Proxy(env.DB, {
		get(target, prop) {
			if (prop === "prepare") return (sql) => wrapStmt(target.prepare(sql), sql);
			if (prop === "batch") return async (stmts) => {
				for (const s of stmts) await gate(String(s?.__sql ?? s?.sql ?? ""));
				return target.batch(stmts);
			};
			const v = Reflect.get(target, prop, target);
			return typeof v === "function" ? v.bind(target) : v;
		},
	});
	return new Proxy(env, { get(target, prop) { return prop === "DB" ? db : Reflect.get(target, prop, target); } });
}

export default {
	async fetch(request, env, ctx) {
		const u = new URL(request.url);
		if (u.pathname === "/__test/hold") {
			const pattern = u.searchParams.get("pattern") ?? "";
			if (!pattern) return new Response("pattern required", { status: 400 });
			arm(pattern, u.searchParams.get("all") === "1");
			return new Response(JSON.stringify({ ok: true, id }), { status: 200, headers: { "content-type": "application/json" } });
		}
		if (u.pathname === "/__test/hold/status") {
			return new Response(JSON.stringify({ armed: !!armed, id: armed?.id ?? 0, arrived: armed?.arrived ?? 0, released: armed?.released ?? false }), { status: 200, headers: { "content-type": "application/json" } });
		}
		if (u.pathname === "/__test/hold/release") {
			if (armed) armed.released = true;
			return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "content-type": "application/json" } });
		}
		return worker.fetch(request, proxyEnv(env), ctx);
	},
	scheduled: (event, env, ctx) => worker.scheduled(event, proxyEnv(env), ctx),
};
