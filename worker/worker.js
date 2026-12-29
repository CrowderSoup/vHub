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

async function askVupload(req, realFetch) {
	if (envSingleton?.VUPLOAD && typeof envSingleton.VUPLOAD.fetch === "function") return envSingleton.VUPLOAD.fetch(req);
	if (envSingleton?.DEV === "1" && envSingleton.VUPLOAD_FAKE_URL) {
		const url = new URL(req.url), target = new URL(envSingleton.VUPLOAD_FAKE_URL);
		target.pathname = url.pathname; target.search = url.search;
		const body = req.method === "GET" || req.method === "HEAD" ? undefined : await req.arrayBuffer();
		return realFetch(target.href, { method: req.method, headers: req.headers, body, redirect: "manual", signal: AbortSignal.timeout(10000) });
	}
	return new Response("vUpload is not bound\n", { status: 502, headers: { "content-type": "text/plain; charset=utf-8" } });
}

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
		if (url.hostname === "vuploadmany.internal") {
			// What vUpload knows of many files, ten at a time: one after another is most of the wait while opening after a move.
			const ids = JSON.parse(typeof init.body === "string" ? init.body : await new Response(init.body ?? input.body).text());
			const authorization = new Headers(init.headers ?? input.headers).get("authorization") ?? "";
			const answers = new Array(ids.length);
			let next = 0;
			await Promise.all(Array.from({ length: 10 }, async () => {
				while (next < ids.length) {
					const i = next++;
					try {
						const res = await askVupload(new Request(`http://vupload/v1/files/${encodeURIComponent(ids[i])}`, { headers: { authorization, accept: "application/json" } }), realFetch);
						answers[i] = { status: res.status, body: await res.text() };
					} catch { answers[i] = { status: 0, body: "" }; }
				}
			}));
			return Response.json(answers);
		}
		if (url.hostname === "vupload.internal") {
			return askVupload(typeof input === "string" || input instanceof URL ? new Request(`http://vupload${url.pathname}${url.search}`, init) : new Request(input, init), realFetch);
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

// --- S11 nightly export (common/backup/FORMAT.md): one D1 statement snapshots every table
// and sqlite_sequence, bounded NDJSON pieces are read back, manifest and latest.json last, and
// this app's own retention keeps 30 days plus the newest three verified runs.
const EXPORT_NIGHTLY_CRON = "0 3 * * *";
const EXPORT_PIECE_BYTES = 1048576;
const EXPORT_PAGE_ROWS = 200;
const EXPORT_ROW_SEED = "vHub rows v1\n";
const EXPORT_RETENTION_MS = 30 * 86400 * 1000;
const EXPORT_TABLES = [
	{ table: "users_user", columns: ["id", "password", "last_login", "is_superuser", "username", "first_name", "last_name", "email", "is_staff", "is_active", "date_joined"], order: "id" },
	{ table: "socialaccount_socialaccount", columns: ["id", "provider", "uid", "last_login", "date_joined", "extra_data", "user_id"], order: "id" },
	{ table: "account_emailaddress", columns: ["id", "email", "verified", "primary", "user_id"], order: "id" },
	{ table: "households_household", columns: ["id", "name", "slug", "timezone", "vtodo_workspace_id", "vtodo_chore_project_ids", "created_at", "fahrenheit", "latitude", "longitude", "place_name"], order: "id" },
	{ table: "households_householdmember", columns: ["id", "household_id", "user_id", "display_name", "color", "role", "vtodo_assignee_id", "sort_order"], order: "id" },
	{ table: "households_householdlist", columns: ["id", "household_id", "vjournal_list_id", "title_override", "sort_order", "is_hidden"], order: "id" },
	{ table: "households_householdinvite", columns: ["id", "household_id", "member_id", "display_name", "email", "role", "token", "invited_by_id", "created_at", "expires_at", "emailed_at", "accepted_at", "accepted_by_id"], order: "id" },
	{ table: "photos_slideshowconfig", columns: ["household_id", "idle_after_seconds", "photo_interval_seconds", "night_start", "night_end"], order: "household_id" },
	{ table: "photos_slideshowphoto", columns: ["id", "household_id", "uploaded_by_id", "file_id", "width", "height", "size", "is_hidden", "created_at"], order: "id" },
	{ table: "devices_hubdevice", columns: ["id", "household_id", "name", "token_hash", "approved_by_id", "approved_at", "last_seen_at", "revoked_at"], order: "id" },
	{ table: "boards_board", columns: ["id", "household_id", "title", "revision", "updated_at", "sort_order"], order: "id" },
	{ table: "boards_stroke", columns: ["id", "board_id", "client_id", "points", "color", "width", "rev", "deleted_rev", "deleted_at", "clear_batch", "created_at", "member_id", "device_id"], order: "id" },
	{ table: "calendars_calendarsource", columns: ["id", "household_id", "name", "url", "member_id", "created_at"], order: "id" },
	{ table: "django_session", columns: ["session_key", "session_data", "expire_date"], order: "session_key" },
	{ table: "devices_pairingrequest", columns: ["id", "device_code_hash", "user_code", "status", "pending_token", "device_id", "created_at", "expires_at"], order: "id" },
	{ table: "pair_failures", columns: ["user_id", "failures", "expires_at"], order: "user_id" },
	{ table: "src_cache_entries", columns: ["key", "value", "present", "fresh_until", "keep_until", "failed_until", "refresh_until", "refresh_token", "expires_at", "updated_at"], order: "key" },
	{ table: "src_cache_generations", columns: ["household_id", "generation"], order: "household_id" },
	{ table: "src_fixture_task_overrides", columns: ["household_id", "task_id", "status", "completed_today"], order: "household_id, task_id" },
	{ table: "src_fixture_item_checked", columns: ["household_id", "list_id", "item_id", "checked"], order: "household_id, list_id, item_id" },
	{ table: "src_fixture_added_items", columns: ["household_id", "list_id", "item_id", "text", "sort_order"], order: "household_id, list_id, item_id" },
	{ table: "vhub_move_state", columns: ["id", "status", "run", "manifest_hash", "tables_json", "detail", "updated_at"], order: "id" },
	{ table: "vhub_move_account_map", columns: ["account_id", "kind", "issuer", "sub", "updated_at"], order: "account_id" },
];
const EXPORT_SEQUENCE_TABLES = [
	"users_user", "socialaccount_socialaccount", "account_emailaddress", "households_household",
	"households_householdmember", "households_householdlist", "households_householdinvite",
	"photos_slideshowphoto", "devices_hubdevice", "boards_board", "boards_stroke",
	"calendars_calendarsource", "devices_pairingrequest",
];
const EXPORT_TABLE_NAMES = [...EXPORT_TABLES.map((t) => t.table), "sequences"];
const textEncoder = new TextEncoder();

function exportSqlText(value) {
	return "'" + String(value).replace(/'/g, "''") + "'";
}

async function sha256Hex(data) {
	const bytes = typeof data === "string" ? textEncoder.encode(data) : data;
	const digest = await crypto.subtle.digest("SHA-256", bytes);
	return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function bytesEqual(a, b) {
	if (a.length !== b.length) return false;
	for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
	return true;
}

async function dbAll(db, sql, ...params) {
	const out = await db.prepare(sql).bind(...params).all();
	if (!out || !Array.isArray(out.results)) throw new Error("D1 query returned no result rows array");
	return out.results;
}

async function r2List(env, prefix) {
	const keys = [];
	let cursor = "";
	for (let pages = 0; pages < 10000; pages++) {
		const page = await env.FILES.list({ prefix, ...(cursor ? { cursor } : {}), limit: 1000 }); // R2 refuses an empty cursor (10023)
		if (!page || !Array.isArray(page.objects)) throw new Error(`R2 list ${prefix} returned no objects array`);
		for (const obj of page.objects) if (obj && typeof obj.key === "string") keys.push(obj.key);
		if (!page.truncated) return keys;
		if (!page.cursor || page.cursor === cursor) throw new Error(`R2 list ${prefix} truncated without a new cursor`);
		cursor = page.cursor;
	}
	throw new Error(`R2 list ${prefix} exceeded page limit`);
}

async function exportDeletePrefix(env, prefix) {
	for (const key of await r2List(env, prefix)) {
		try { await env.FILES.delete(key); } catch {}
	}
}

function exportSnapshotStatements(run) {
	const stmts = [];
	for (const spec of EXPORT_TABLES) {
		const pairs = spec.columns.map((c) => `'${c}', "${c}"`).join(", ");
		stmts.push(`INSERT INTO vhub_export_snapshot_rows (run, tbl, ord, row_json) SELECT ${exportSqlText(run)}, ${exportSqlText(spec.table)}, row_number() OVER (ORDER BY ${spec.order}), json_object(${pairs}) FROM "${spec.table}"`);
	}
	for (let i = 0; i < EXPORT_SEQUENCE_TABLES.length; i++) {
		const table = EXPORT_SEQUENCE_TABLES[i];
		const name = `${table}_id_seq`;
		stmts.push(`INSERT INTO vhub_export_snapshot_rows (run, tbl, ord, row_json) SELECT ${exportSqlText(run)}, 'sequences', ${i + 1}, json_object(` +
			`'name', ${exportSqlText(name)}, ` +
			`'last_value', CASE WHEN COALESCE((SELECT seq FROM sqlite_sequence WHERE name = ${exportSqlText(table)}), 0) > 0 THEN COALESCE((SELECT seq FROM sqlite_sequence WHERE name = ${exportSqlText(table)}), 0) ELSE 1 END, ` +
			`'is_called', CASE WHEN COALESCE((SELECT seq FROM sqlite_sequence WHERE name = ${exportSqlText(table)}), 0) > 0 THEN json('true') ELSE json('false') END)`);
	}
	return stmts;
}
async function exportPutPiece(env, run, table, idx, content, rows) {
	const key = `exports/${run}/${table}.${idx}.ndjson`;
	const bytes = textEncoder.encode(content);
	const sha = await sha256Hex(bytes);
	await env.FILES.put(key, bytes, { httpMetadata: { contentType: "application/x-ndjson" } });
	const got = await env.FILES.get(key);
	if (!got) throw new Error(`piece readback missing ${key}`);
	const back = new Uint8Array(await got.arrayBuffer());
	if (back.length !== bytes.length || !bytesEqual(back, bytes) || (await sha256Hex(back)) !== sha) {
		throw new Error(`piece readback mismatch ${key}`);
	}
	return { key, rows, bytes: bytes.length, file_sha256: sha };
}

async function exportVerifyRun(env, run, prefix) {
	const mkey = `${prefix}${run}/manifest.json`;
	const mobj = await env.FILES.get(mkey);
	if (!mobj) return null;
	let manifest;
	try {
		const raw = await mobj.text();
		manifest = JSON.parse(raw);
		if (!manifest || manifest.version !== 2 || manifest.run !== run || typeof manifest.created_at !== "string" || !manifest.created_at) return null;
	} catch { return null; }
	const createdMs = Date.parse(manifest.created_at);
	if (!Number.isFinite(createdMs)) return null;
	if (!Array.isArray(manifest.tables)) return null;
	let total = 0;
	for (const t of manifest.tables) {
		if (!t || typeof t.table !== "string" || !Number.isInteger(t.rows) || t.rows < 0) return null;
		if (typeof t.row_digest !== "string" || !/^[0-9a-f]{64}$/.test(t.row_digest)) return null;
		if (!Array.isArray(t.pieces) || (t.rows > 0 && t.pieces.length === 0)) return null;
		let sum = 0;
		for (const p of t.pieces) {
			if (!p || typeof p.key !== "string" || !p.key.startsWith(`${prefix}${run}/`) || !Number.isInteger(p.rows) || p.rows < 0 || !Number.isInteger(p.bytes) || p.bytes < 0) return null;
			if (typeof p.file_sha256 !== "string" || !/^[0-9a-f]{64}$/.test(p.file_sha256)) return null;
			const obj = await env.FILES.get(p.key);
			if (!obj) return null;
			let bytes;
			try { bytes = new Uint8Array(await obj.arrayBuffer()); } catch { return null; }
			if (bytes.length !== p.bytes || (await sha256Hex(bytes)) !== p.file_sha256) return null;
			let text;
			try { text = new TextDecoder("utf-8", { fatal: true }).decode(bytes); } catch { return null; }
			let count = 0;
			for (const line of text.split("\n")) {
				if (!line.trim()) continue;
				try { JSON.parse(line); } catch { return null; }
				count++;
			}
			if (count !== p.rows) return null;
			sum += p.rows;
		}
		if (sum !== t.rows) return null;
		total += t.rows;
	}
	if (manifest.rows !== undefined && manifest.rows !== total) return null;
	return { createdMs, manifest };
}

async function runNightlyExport(env, nowMs = Date.now()) {
	const run = (() => {
		const stamp = new Date(nowMs).toISOString().replace(/[-:]/g, "").replace(/\.\d{3}Z$/, "Z");
		const rand = crypto.randomUUID().replace(/-/g, "").slice(0, 8);
		return `${stamp}-${rand}`;
	})();
	const created_at = new Date(nowMs).toISOString().replace(/\.\d{3}Z$/, "Z");
	const prefix = `exports/${run}/`;
	let written = [];
	let published = false;
	try {
		await env.DB.prepare("DELETE FROM vhub_export_snapshot_rows WHERE run = ?").bind(run).run();
		const snapStmts = exportSnapshotStatements(run).map((sql) => env.DB.prepare(sql));
		const snapResults = await env.DB.batch(snapStmts);
		if (!Array.isArray(snapResults) || snapResults.length !== snapStmts.length) throw new Error("export snapshot batch did not complete");
		for (const res of snapResults) if (!res || res.success === false) throw new Error("export snapshot statement failed");
		await pauseExportDev(env, "after-snapshot");
		const countRows = await dbAll(env.DB, "SELECT tbl, COUNT(*) AS n FROM vhub_export_snapshot_rows WHERE run = ? GROUP BY tbl", run);
		const expectedCounts = new Map(countRows.map((r) => [String(r.tbl), Number(r.n)]));
		const tables = [];
		let totalRows = 0;
		for (const table of EXPORT_TABLE_NAMES) {
			const expected = expectedCounts.get(table) ?? 0;
			if (!Number.isInteger(expected) || expected < 0) throw new Error(`bad snapshot count for ${table}`);
			let after = 0;
			let emitted = 0;
			let piece = "";
			let pieceBytes = 0;
			let pieceRows = 0;
			let pieceIdx = 0;
			const pieces = [];
			let digestText = EXPORT_ROW_SEED;
			const flush = async () => {
				if (!piece) return;
				const meta = await exportPutPiece(env, run, table, pieceIdx, piece, pieceRows);
				written.push(meta.key);
				pieces.push(meta);
				piece = "";
				pieceBytes = 0;
				pieceRows = 0;
				pieceIdx++;
			};
			while (emitted < expected) {
				const rows = await dbAll(env.DB,
					"SELECT ord, row_json FROM vhub_export_snapshot_rows WHERE run = ? AND tbl = ? AND ord > ? ORDER BY ord LIMIT ?",
					run, table, after, EXPORT_PAGE_ROWS);
				if (rows.length === 0) throw new Error(`missing snapshot rows for ${table}: ${emitted}/${expected}`);
				for (const row of rows) {
					const ord = Number(row.ord);
					const rowJson = String(row.row_json);
					if (!Number.isInteger(ord) || ord <= after) throw new Error(`snapshot cursor did not advance for ${table}`);
					after = ord;
					const line = rowJson + "\n";
					const lineBytes = textEncoder.encode(line).length;
					if (piece && pieceBytes + lineBytes > EXPORT_PIECE_BYTES) await flush();
					piece += line;
					pieceBytes += lineBytes;
					pieceRows++;
					digestText += line;
					emitted++;
					if (emitted > expected) throw new Error(`snapshot returned extra rows for ${table}`);
				}
				await pauseExportDev(env, "page");
			}
			await flush();
			if (emitted !== expected) throw new Error(`snapshot rows mismatch for ${table}: ${emitted}/${expected}`);
			const row_digest = await sha256Hex(digestText);
			tables.push({ table, rows: emitted, row_digest, pieces });
			totalRows += emitted;
		}
		const manifest = { version: 2, run, created_at, rows: totalRows, tables };
		const manifestText = JSON.stringify(manifest);
		const manifestBytes = textEncoder.encode(manifestText);
		const manifestKey = `${prefix}manifest.json`;
		const manifestSha = await sha256Hex(manifestBytes);
		await env.FILES.put(manifestKey, manifestBytes, { httpMetadata: { contentType: "application/json" } });
		written.push(manifestKey);
		const mback = await env.FILES.get(manifestKey);
		if (!mback) throw new Error("manifest readback missing");
		const mbackBytes = new Uint8Array(await mback.arrayBuffer());
		if (!bytesEqual(mbackBytes, manifestBytes)) throw new Error("manifest readback mismatch");
		const latestKey = "exports/latest.json";
		const prevLatest = await env.FILES.get(latestKey);
		const prevBytes = prevLatest ? new Uint8Array(await prevLatest.arrayBuffer()) : null;
		const latestText = JSON.stringify({ version: 1, run, manifest: manifestKey, manifest_sha256: manifestSha, created_at });
		const latestBytes = textEncoder.encode(latestText);
		await env.FILES.put(latestKey, latestBytes, { httpMetadata: { contentType: "application/json" } });
		const lback = await env.FILES.get(latestKey);
		let latestOk = false;
		if (lback) {
			const lb = new Uint8Array(await lback.arrayBuffer());
			latestOk = bytesEqual(lb, latestBytes);
		}
		if (!latestOk) {
			try {
				if (prevBytes) await env.FILES.put(latestKey, prevBytes, { httpMetadata: { contentType: "application/json" } });
				else await env.FILES.delete(latestKey);
			} catch {}
			throw new Error("latest readback mismatch");
		}
		published = true;
		await env.DB.prepare("DELETE FROM vhub_export_snapshot_rows WHERE run = ?").bind(run).run();
		let pruned = 0;
		try {
			pruned = await pruneExports(env, nowMs, "exports/");
		} catch (e) {
			console.error("vhub: export retention failed:", e?.message ?? e);
			throw e;
		}
		return { run, rows: totalRows, tables: tables.length, manifest: manifestKey, manifest_sha256: manifestSha, pruned };
	} catch (e) {
		if (!published) {
			for (const key of written) {
				try { await env.FILES.delete(key); } catch {}
			}
			await exportDeletePrefix(env, prefix);
			try { await env.DB.prepare("DELETE FROM vhub_export_snapshot_rows WHERE run = ?").bind(run).run(); } catch {}
		}
		throw e;
	}
}

// The timer's export and one that the operator asked for (/_load/export_now) both come through here, and never run together.
async function exportOnce(env, nowMs) {
	const now = Date.now();
	const mine = await env.DB.prepare("INSERT INTO vhub_export_job (id, state, started_ms) VALUES (1, 'running', ?) ON CONFLICT(id) DO UPDATE SET state = 'running', asked = 0, started_ms = excluded.started_ms, error = '' WHERE NOT (state = 'running' AND started_ms > ?)").bind(now, now - 960_000).run();
	if (mine.meta.changes === 0) { console.log("vhub: an export is running already"); return; }
	const ended = (state, error) => env.DB.prepare("UPDATE vhub_export_job SET state = ?, error = ? WHERE id = 1 AND started_ms = ?").bind(state, error, now).run();
	try {
		const result = await runNightlyExport(env, nowMs);
		await ended("done", "");
		console.log(`vhub: nightly export ${result.run} tables=${result.tables} rows=${result.rows} pruned=${result.pruned}`);
	} catch (e) {
		try { await ended("failed", String(e?.message ?? e).slice(0, 200)); } catch {}
		throw e;
	}
}

// Dev-only deterministic pause hook for rehearsal: export_pause=ms makes one 0..2s wait after
// the snapshot and after each page so a concurrent write can be shown not to change the export.
async function pauseExportDev(env, where) {
	if (env?.DEV !== "1") return;
	const raw = env.EXPORT_PAUSE_MS;
	const ms = Math.max(0, Math.min(2000, Number(raw) || 0));
	if (!ms) return;
	void where;
	await new Promise((resolve) => setTimeout(resolve, ms));
}

async function pruneExports(env, nowMs, prefix) {
	const keys = await r2List(env, prefix);
	const runs = new Map();
	for (const key of keys) {
		if (key === `${prefix}latest.json`) continue;
		const rest = key.slice(prefix.length);
		const slash = rest.indexOf("/");
		if (slash <= 0) continue;
		const run = rest.slice(0, slash);
		if (!runs.has(run)) runs.set(run, []);
		runs.get(run).push(key);
	}
	let currentLatest = null;
	try {
		const lobj = await env.FILES.get(`${prefix}latest.json`);
		if (lobj) {
			const parsed = JSON.parse(await lobj.text());
			if (parsed && typeof parsed.run === "string") currentLatest = parsed.run;
		}
	} catch {}
	const cutoff = nowMs - EXPORT_RETENTION_MS;
	const manifestTimes = new Map();
	const valid = [];
	for (const run of runs.keys()) {
		let createdMs = null;
		try {
			const mobj = await env.FILES.get(`${prefix}${run}/manifest.json`);
			if (mobj) {
				const parsed = JSON.parse(await mobj.text());
				if (parsed && typeof parsed.created_at === "string") {
					const t = Date.parse(parsed.created_at);
					if (Number.isFinite(t)) createdMs = t;
				}
			}
		} catch {}
		if (createdMs !== null) manifestTimes.set(run, createdMs);
		const verified = await exportVerifyRun(env, run, prefix);
		if (verified) valid.push({ run, createdMs: verified.createdMs });
	}
	const keep = new Set();
	for (const v of valid) if (v.createdMs >= cutoff) keep.add(v.run);
	const newest = [...valid].sort((a, b) => b.createdMs - a.createdMs).slice(0, 3);
	for (const v of newest) keep.add(v.run);
	if (currentLatest) keep.add(currentLatest);
	let deleted = 0;
	for (const [run, runKeys] of runs) {
		if (keep.has(run)) continue;
		const createdMs = manifestTimes.get(run);
		if (createdMs === null || createdMs === undefined || createdMs >= cutoff) continue;
		for (const key of runKeys) {
			try { await env.FILES.delete(key); deleted++; } catch {}
		}
	}
	return deleted;
}

async function runScheduled(env, ctx, opts = {}) {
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
			const res = await app.fetch(new Request(`${env.MAIN_ORIGIN}${path}`, { method: "POST", headers: { "x-vhub-internal": "1", "x-vhub-now": String(Math.floor((opts.nowMs ?? Date.now()) / 1000)), "content-type": "application/json" }, body: "{}" }), env, ctx);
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
	const wantExport = opts.export === true || (opts.cron && opts.cron === EXPORT_NIGHTLY_CRON)
		|| (await env.DB.prepare("SELECT asked FROM vhub_export_job WHERE id = 1").first())?.asked === 1;
	if (wantExport) await exportOnce(env, opts.nowMs ?? Date.now());
	// Last: a small job that fails must not cost the night its export.
	if (failed.length) throw new Error(`vHub scheduled jobs failed: ${failed.join(", ")}`);
}

// While vHub is closed. A page has to come back by itself: the kitchen screen's app only tries again when it can't connect,
// so with an answer that doesn't reload it would stay on it until somebody walks up to it.
function closedAnswer(request, text) {
	const headers = { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff", "retry-after": "60" };
	const page = (request.method === "GET" || request.method === "HEAD") && (request.headers.get("accept") || "").includes("text/html");
	if (!page) return new Response(text + "\n", { status: 503, headers });
	const [first, ...rest] = text.split(/(?<=\.) /);
	const body = PAGE_500.replace("vHub: something went wrong", "vHub: back soon").replace("vHub hit a problem.", first)
		.replace("Trying again in a moment…", [...rest, "This page tries again by itself."].join(" "));
	return new Response(request.method === "HEAD" ? null : body, { status: 503, headers: { ...headers, "content-type": "text/html; charset=utf-8" } });
}

async function moveRefusal(env, request, pathname) {
	if (pathname === "/healthz" || pathname === "/_dev/scheduled" || pathname.startsWith("/static/") || pathname.startsWith("/_load/") || pathname.startsWith("/_export/") || pathname.startsWith("/_ops/") || pathname.startsWith("/__internal/")) return null;
	try {
		const row = await env.DB.prepare("SELECT status FROM vhub_move_state WHERE id = 1").first();
		if (!row && env.DEV === "1") {
			// Only local development starts without a load. Anywhere else no row means: not loaded yet.
			await env.DB.prepare("INSERT OR IGNORE INTO vhub_move_state (id, status, run, manifest_hash, tables_json, detail, updated_at) VALUES (1, 'open', '', '', '[]', '', ?)").bind(new Date().toISOString()).run();
			const again = await env.DB.prepare("SELECT status FROM vhub_move_state WHERE id = 1").first();
			if (again && again.status === "open") return null;
		} else if (row?.status === "open") {
			return null;
		}
	} catch (e) {
		console.error("vhub: move gate failed:", e?.message ?? e);
		return closedAnswer(request, "vHub is not ready.");
	}
	return closedAnswer(request, "vHub is being moved. Try again shortly.");
}

async function handle(request, env, ctx) {
	envSingleton = env;
	const refused = configRefusal(env, "request");
	if (refused) return refused;
	const url = new URL(request.url);
	const moving = await moveRefusal(env, request, url.pathname);
	if (moving) return moving;
	if (env.DEV === "1" && request.method === "POST" && url.pathname === "/_dev/scheduled") {
		try {
			let body = {};
			try { body = request.body ? await request.clone().json() : {}; } catch {}
			await runScheduled(env, ctx, { export: !body.cron, cron: body.cron, nowMs: Number(body.now_ms) > 0 ? Number(body.now_ms) : undefined });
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
		const cron = String(event?.cron ?? "");
		const nowMs = event?.scheduledTime ? new Date(event.scheduledTime).getTime() : Date.now();
		await runScheduled(env, ctx, { cron, export: !cron || cron === EXPORT_NIGHTLY_CRON, nowMs });
	},
};
