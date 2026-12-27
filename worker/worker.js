// vHub's Worker entry: Artery's app plus static files, body caps, the vUpload/Images binding
// bridges, scheduled dispatch and the styled 500 page. S0 owns this file.
import app, { HubLive as HubLiveBase } from "./build/worker.js";
import { files } from "./build/static.js";
import { installOutboundFetch } from "./vendor/vsuite/js/fetch.mjs";
import qrcode from "./vendor/qrcode.mjs";
import { handlePhotoMultipart } from "./photo_prep.js";
import { openSse } from "./vendor/vsuite/js/sse.mjs";
import { configProblems } from "./env_check.js";
import { reportError } from "./report.js";

// Outbound fetch: common safe wrapper (no redirects, bounded time), plus two internal
// addresses Blood's artery.Fetch can call:
//   https://vupload.internal/<path>  -> env.VUPLOAD service binding (vUpload Worker)
//   https://images.internal/v1/transform?... -> env.IMAGES binding output (format/quality)
const MAX_BODY = 31 * 1024 * 1024;
let envSingleton = null;
const directFetch = installOutboundFetch({
	timeoutMs: 15_000,
	before: async (input, init, realFetch) => {
		let url;
		try { url = new URL(typeof input === "string" || input instanceof URL ? input : input.url); } catch { return undefined; }
		if (url.hostname === "report.internal") {
			let info = {};
			try {
				const raw = init?.body ? await new Response(init.body).text() : "{}";
				info = JSON.parse(raw || "{}");
			} catch {}
			await reportError(envSingleton, { source: "live", message: info.message ?? "live object error" }, realFetch);
			return new Response("ok\n", { status: 202, headers: { "content-type": "text/plain" } });
		}
		if (url.hostname === "d1batch.internal") {
			// Atomic D1 batch for multi-statement writes (RULES "Storage").
			const raw = init?.body ? await new Response(init.body).text() : "{}";
			let payload = {};
			try { payload = JSON.parse(raw || "{}"); } catch { return Response.json({ error: "bad batch body" }, { status: 400 }); }
			try {
				const stmts = (payload.statements || []).map((s) => envSingleton.DB.prepare(String(s.sql)).bind(...(s.params || [])));
				const res = await envSingleton.DB.batch(stmts);
				return Response.json({ results: res.map((r) => ({ changes: Number(r?.meta?.changes ?? r?.changes ?? 0), last_row_id: Number(r?.meta?.last_row_id ?? r?.last_row_id ?? 0) })) });
			} catch (e) {
				console.error("vhub: D1 batch failed:", e?.message ?? e);
				return Response.json({ error: String(e?.message ?? e) }, { status: 500 });
			}
		}
		if (url.hostname === "srcfetch.internal") {
			// Bounded-concurrency batch for vTodo/vJournal: max six in flight, each with its own
			// timeout, redirects never followed. Answers stay in input order.
			const raw = init?.body ? await new Response(init.body).text() : "";
			const payload = JSON.parse(raw || "{}");
			const specs = Array.isArray(payload.specs) ? payload.specs : [];
			const limit = Math.max(1, Math.min(6, Number(payload.limit) || 6));
			const fallbackMs = Math.max(100, Math.min(30000, Number(payload.timeout_ms) || 5000));
			const results = new Array(specs.length);
			let next = 0;
			async function runOne(i) {
				const spec = specs[i] || {};
				const ms = Math.max(100, Math.min(30000, Number(spec.timeout_ms) || fallbackMs));
				try {
					const headers = new Headers();
					for (const pair of Array.isArray(spec.headers) ? spec.headers : []) headers.set(String(pair[0]), String(pair[1]));
					const res = await realFetch(String(spec.url), {
						method: String(spec.method || "GET"),
						headers,
						body: spec.body ? String(spec.body) : undefined,
						redirect: "manual",
						signal: AbortSignal.timeout(ms),
					});
					const location = res.headers.get("location") ?? "";
					const cap = Math.max(0, Number(spec.max_bytes) || 0);
					let body = "";
					if (cap > 0) {
						let total = 0;
						const chunks = [];
						const reader = res.body?.getReader();
						if (reader) {
							while (true) {
								const { done, value } = await reader.read();
								if (done) break;
								total += value.byteLength;
								if (total > cap) { try { await reader.cancel(); } catch {} return void (results[i] = { status: 0, body: "", error: "response too large", location }); }
								chunks.push(value);
							}
							const all = new Uint8Array(total);
							let off = 0;
							for (const c of chunks) { all.set(c, off); off += c.byteLength; }
							body = new TextDecoder().decode(all);
						}
					} else {
						body = await res.text();
					}
					results[i] = { status: res.status, body, error: "", location };
				} catch (e) {
					results[i] = { status: 0, body: "", error: e?.name === "TimeoutError" ? "timed out" : String(e?.message ?? e), location: "" };
				}
			}
			async function worker() {
				while (true) {
					const i = next++;
					if (i >= specs.length) return;
					await runOne(i);
				}
			}
			await Promise.all(Array.from({ length: Math.min(limit, Math.max(1, specs.length)) }, () => worker()));
			return new Response(JSON.stringify(results), { status: 200, headers: { "content-type": "application/json" } });
		}
		if (url.hostname === "qr.internal") {
			// Inline SVG QR for /pair/: error correction M, scale 10, 2-module border, no size.
			const text = url.searchParams.get("data") ?? "";
			const qr = qrcode(0, "M");
			qr.addData(text);
			qr.make();
			const n = qr.getModuleCount();
			const border = 2;
			const scale = 10;
			let d = "";
			for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (qr.isDark(r, c)) d += `M${(c + border) * scale},${(r + border) * scale}h${scale}v${scale}h-${scale}z`;
			const size = (n + border * 2) * scale;
			const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${size} ${size}" shape-rendering="crispEdges"><rect width="${size}" height="${size}" fill="#FFFFFF"/><path d="${d}" fill="#11161D"/></svg>`;
			return new Response(svg, { headers: { "content-type": "image/svg+xml" } });
		}
		if (url.hostname === "vupload.internal") {
			const req = typeof input === "string" || input instanceof URL ? new Request(`http://vupload${url.pathname}${url.search}`, init) : new Request(input, init);
			if (envSingleton?.VUPLOAD && typeof envSingleton.VUPLOAD.fetch === "function") return envSingleton.VUPLOAD.fetch(req);
			if (envSingleton?.DEV === "1" && envSingleton.VUPLOAD_FAKE_URL) {
				const target = new URL(envSingleton.VUPLOAD_FAKE_URL);
				target.pathname = url.pathname; target.search = url.search;
				const body = req.method === "GET" || req.method === "HEAD" ? undefined : await req.arrayBuffer();
				return realFetch(target.href, { method: req.method, headers: req.headers, body, redirect: "manual", signal: AbortSignal.timeout(10000) });
			}
			return new Response("vUpload is not bound\n", { status: 502, headers: { "content-type": "text/plain; charset=utf-8" } });
		}
		if (url.hostname === "images.internal") {
			const body = init.body ? await new Response(init.body).arrayBuffer() : (typeof input === "string" || input instanceof URL ? new ArrayBuffer(0) : await input.arrayBuffer());
			const q = url.searchParams;
			const stream = new ReadableStream({
				start(controller) {
					controller.enqueue(new Uint8Array(body));
					controller.close();
				},
			});
			let img = envSingleton.IMAGES.input(stream);
			img = img.transform({
				width: Number(q.get("width") ?? 1920),
				height: Number(q.get("height") ?? 1920),
				fit: q.get("fit") ?? "scale-down",
			});
			const out = await img.output({
				format: q.get("format") ?? "image/webp",
				quality: Number(q.get("quality") ?? 82),
				anim: false,
			});
			const res = await out.response();
			const buf = await res.arrayBuffer();
			const type = res.headers.get("content-type") ?? (res.ok ? (q.get("format") ?? "image/webp") : "text/plain; charset=utf-8");
			return new Response(buf, { status: res.status, headers: { "content-type": type } });
		}
		return undefined;
	},
});

export class HubLive extends HubLiveBase {
	constructor(ctx, env) {
		super(ctx, env);
		envSingleton = env;
	}
}

const PAGE_500 = `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="30">
  <title>vHub: something went wrong</title>
  <style>
    html, body { margin: 0; height: 100%; background: #11161D; color: #93A0AE; }
    body {
      min-height: 100vh; display: flex; align-items: center; justify-content: center;
      text-align: center; padding: 24px; box-sizing: border-box;
      font: 600 28px system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    }
    small { display: block; margin-top: 12px; font-size: 20px; font-weight: 500; }
  </style>
</head>
<body>
  <div>
    vHub hit a problem.
    <small>Trying again in a moment…</small>
  </div>
</body>
</html>
`;

function page500() {
	return new Response(PAGE_500, {
		status: 500,
		headers: {
			"content-type": "text/html; charset=utf-8",
			"x-content-type-options": "nosniff",
			"referrer-policy": "strict-origin-when-cross-origin",
			"x-frame-options": "DENY",
			"cache-control": "no-store",
		},
	});
}

function staticFile(request, path) {
	if (request.method !== "GET" && request.method !== "HEAD") {
		return new Response("Method Not Allowed\n", { status: 405, headers: { allow: "GET, HEAD", "content-type": "text/plain; charset=utf-8" } });
	}
	let name;
	try { name = decodeURIComponent(path); } catch { return new Response("Not Found\n", { status: 404 }); }
	const hit = Object.hasOwn(files, name) ? files[name] : null;
	if (!hit) return new Response("Not Found\n", { status: 404, headers: { "content-type": "text/plain; charset=utf-8" } });
	const [type, b64] = hit;
	const bytes = Uint8Array.fromBase64(b64);
	const ctype = type === "text/css" ? 'text/css; charset="utf-8"' : type === "text/javascript" ? 'text/javascript; charset="utf-8"' : type;
	return new Response(request.method === "HEAD" ? null : bytes, {
		headers: {
			"content-type": ctype,
			"content-length": String(bytes.length),
			"cache-control": "max-age=0, public",
			"x-content-type-options": "nosniff",
			"referrer-policy": "strict-origin-when-cross-origin",
		},
	});
}

function cleanHeaders(headers) {
	const h = new Headers(headers);
	for (const name of [...h.keys()]) if (name.toLowerCase().startsWith("x-vhub-")) h.delete(name);
	return h;
}

let lastConfigError = "";
function configRefusal(env, where) {
	const problems = configProblems(env);
	if (problems.length === 0) return null;
	const msg = problems.join("; ");
	if (msg !== lastConfigError) {
		lastConfigError = msg;
		console.error(`vhub: refusing to serve (${where}): ${msg}`);
	}
	return new Response("vHub is not configured.\n", {
		status: 500,
		headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff" },
	});
}

async function reportRequest(env, detail) {
	await reportError(env, {
		source: "request", error: detail.error, message: detail.message,
		method: detail.method, path: detail.path, status: detail.status ?? 500,
	}, directFetch);
}

async function runScheduled(env, ctx) {
	envSingleton = env;
	const problems = configProblems(env);
	if (problems.length) {
		const err = new Error(`vHub is not configured: ${problems.join("; ")}`);
		console.error(`vhub: refusing scheduled work: ${problems.join("; ")}`);
		await reportError(env, { source: "job", error: err, method: "POST", path: "/scheduled", status: 500 }, directFetch);
		throw err;
	}
	const state = await env.DB.prepare("SELECT status FROM vhub_move_state WHERE id = 1").first();
	if (!state || state.status !== "open") {
		console.log(`vhub: scheduled jobs off while app is ${state?.status ?? "unopened"}`);
		return;
	}
	const paths = ["/__internal/core/tidy", "/__internal/src/refresh", "/__internal/vup/sweep"];
	const failed = [];
	for (const path of paths) {
		try {
			const res = await app.fetch(new Request(`${env.MAIN_ORIGIN}${path}`, { method: "POST", headers: { "x-vhub-internal": "1", "content-type": "application/json" }, body: "{}" }), env, ctx);
			if (res.status >= 500) {
				const err = new Error(`scheduled job ${path} answered ${res.status}`);
				console.error(`vhub timer: ${path} answered ${res.status}`);
				await reportError(env, { source: "job", error: err, method: "POST", path, status: res.status }, directFetch);
				failed.push(path);
			}
		} catch (e) {
			console.error(`vhub timer: ${path} failed:`, e?.message ?? e);
			await reportError(env, { source: "job", error: e, method: "POST", path, status: 500 }, directFetch);
			failed.push(path);
		}
	}
	if (failed.length) throw new Error(`vHub scheduled jobs failed: ${failed.join(", ")}`);
}

async function moveRefusal(env, pathname) {
	if (pathname === "/healthz" || pathname === "/_dev/scheduled" || pathname.startsWith("/static/") || pathname.startsWith("/_load/") || pathname.startsWith("/_export/") || pathname.startsWith("/_ops/") || pathname.startsWith("/__internal/")) return null;
	try {
		const row = await env.DB.prepare("SELECT status FROM vhub_move_state WHERE id = 1").first();
		if (!row) {
			await env.DB.prepare("INSERT OR IGNORE INTO vhub_move_state (id, status, run, manifest_hash, tables_json, detail, updated_at) VALUES (1, 'open', '', '', '[]', '', ?)").bind(new Date().toISOString()).run();
			const again = await env.DB.prepare("SELECT status FROM vhub_move_state WHERE id = 1").first();
			if (again && again.status === "open") return null;
		} else if (row.status === "open") {
			return null;
		}
	} catch (e) {
		console.error("vhub: move gate failed:", e?.message ?? e);
		return new Response("vHub is not ready.\n", { status: 503, headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff" } });
	}
	return new Response("vHub is being moved. Try again shortly.\n", { status: 503, headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff" } });
}

async function handle(request, env, ctx) {
	envSingleton = env;
	const refused = configRefusal(env, "request");
	if (refused) return refused;
	const url = new URL(request.url);
	const moving = await moveRefusal(env, url.pathname);
	if (moving) return moving;
	if (env.DEV === "1" && request.method === "POST" && url.pathname === "/_dev/scheduled") {
		try {
			await runScheduled(env, ctx);
			return new Response("ok\n", { status: 200, headers: { "content-type": "text/plain" } });
		} catch (e) {
			return new Response(`failed: ${e?.message ?? e}\n`, { status: 500, headers: { "content-type": "text/plain" } });
		}
	}
	if (url.pathname.startsWith("/static/")) return staticFile(request, url.pathname.slice(8));
	if (env.MAIN_ORIGIN.startsWith("https://") && url.protocol === "http:") {
		if (request.method !== "GET" && request.method !== "HEAD") return new Response("Use https.\n", { status: 403, headers: { "content-type": "text/plain; charset=utf-8" } });
		url.protocol = "https:";
		return Response.redirect(url.href, 301);
	}
	// Strip internal headers from incoming requests; only the scheduled hook sets them itself.
	const headers = cleanHeaders(request.headers);
	// The Worker's clock for this request; incoming x-vhub-* headers were stripped above.
	headers.set("x-vhub-now", env.DEV === "1" && env.FIXED_NOW ? String(env.FIXED_NOW) : String(Math.floor(Date.now() / 1000)));
	let response;
	try {
		if (!response && request.method === "GET" && url.pathname === "/hub/events") {
			// SSE: Blood checks hub_access on the real request cookies/origin; this Worker
			// streams from the per-household Durable Object via a hibernating WebSocket.
			const authUrl = new URL("/__internal/live/auth", request.url);
			const ah = new Headers(headers);
			ah.set("x-vhub-internal", "1");
			const authRes = await app.fetch(new Request(authUrl.href, { method: "GET", headers: ah }), env, ctx);
			if (authRes.status !== 200) {
				response = authRes;
			} else {
				let hid = 0;
				try { hid = Number((await authRes.json()).household ?? 0); } catch {}
				const ns = env.LIVE ?? ctx.exports?.HubLive;
				if (!ns || !hid) {
					response = new Response("live updates aren't available\n", { status: 503, headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" } });
				} else {
					const objName = `household:${hid}`;
					const stub = ns.get(ns.idFromName(objName));
					const devBeat = env.DEV === "1" ? Number(url.searchParams.get("heartbeat_ms") ?? 0) : 0;
					const devMax = env.DEV === "1" ? Number(url.searchParams.get("max_ms") ?? 0) : 0;
					const sse = await openSse(request, stub, { name: objName, channel: objName, sseEvent: "changed",
						heartbeatMs: devBeat > 0 ? devBeat : 10000, maxMs: devMax > 0 ? devMax : 30 * 60 * 1000, retryMs: 5000 });
					const oh = new Headers(sse.headers);
					if (oh.has("content-type")) oh.set("content-type", "text/event-stream");
					oh.set("cache-control", "no-cache");
					oh.set("x-accel-buffering", "no");
					response = new Response(sse.body, { status: sse.status, headers: oh });
				}
			}
		}
		// Photo uploads stream multipart in photo_prep.js before any whole-body buffering.
		if (!response && request.method === "POST" && url.pathname.startsWith("/photos/")) {
			const prepared = await handlePhotoMultipart(request, env, ctx, app, MAX_BODY);
			if (prepared) response = prepared;
		}
		if (!response) {
			if (request.method !== "GET" && request.method !== "HEAD") {
				const len = Number(request.headers.get("content-length") ?? 0);
				if (len > MAX_BODY) {
					return new Response("Request body too large.\n", { status: 413, headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" } });
				}
				const body = await request.arrayBuffer();
				if (body.byteLength > MAX_BODY) {
					return new Response("Request body too large.\n", { status: 413, headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" } });
				}
				request = new Request(request.url, { method: request.method, headers, body });
			} else {
				request = new Request(request.url, { method: request.method, headers });
			}
			response = await app.fetch(request, env, ctx);
		}
	} catch (e) {
		console.error("vhub: request failed:", e?.stack ?? e);
		await reportRequest(env, { error: e, method: request.method, path: url.pathname });
		return page500();
	}
	let out = new Headers(response.headers);
	const ct = out.get("content-type") ?? "";
	if (url.pathname !== "/healthz") {
		if (/^text\/html/i.test(ct)) out.set("cache-control", [out.get("cache-control"), "no-transform"].filter(Boolean).join(", "));
		if (!out.has("x-content-type-options")) out.set("x-content-type-options", "nosniff");
		if (!out.has("referrer-policy")) out.set("referrer-policy", "strict-origin-when-cross-origin");
		if (!out.has("x-frame-options")) out.set("x-frame-options", "DENY");
		if (env.MAIN_ORIGIN.startsWith("https://")) out.set("strict-transport-security", "max-age=31536000");
	}
	if (response.status === 500) {
		await reportRequest(env, { message: `HTTP 500 for ${request.method} ${url.pathname}`, method: request.method, path: url.pathname });
		const body = await response.text();
		if (body.includes("Internal Server Error") || body.length === 0) return page500();
		return new Response(body, { status: 500, headers: out });
	}
	if (response.status === 204 || response.status === 304) return new Response(null, { status: response.status, headers: out });
	return new Response(response.body, { status: response.status, headers: out });
}

export default {
	async fetch(request, env, ctx) {
		return handle(request, env, ctx);
	},
	async scheduled(event, env, ctx) {
		await runScheduled(env, ctx);
	},
};
