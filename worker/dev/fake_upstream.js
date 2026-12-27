// Local stand-ins for the services vHub calls, for checks and later slices. One Node HTTP server;
// no network. Usage: node dev/fake_upstream.js --port 8795 [--fixture ../apps/sources/fixtures/cpu.json]
// Routes: POST /emails (Resend), /api/v1/statuses|tasks|workspaces|projects|assignees (vTodo),
// /api/v1/lists (vJournal), /v1/uploads|files (vUpload), /v1/forecast, /v1/search (Open-Meteo).
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const args = process.argv.slice(2);
const opt = (k, d = "") => { const i = args.indexOf(k); return i >= 0 ? args[i + 1] : d; };
const port = Number(opt("--port", "8795"));
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const fixture = JSON.parse(fs.readFileSync(opt("--fixture", path.join(root, "apps/sources/fixtures/cpu.json")), "utf8"));
const log = [];
const uploads = new Map();
const files = new Map();
const now = () => Math.floor(Date.now() / 1000);
const json = (res, status, value) => { const b = Buffer.from(JSON.stringify(value)); res.writeHead(status, { "content-type": "application/json", "content-length": b.length, "cache-control": "no-store" }); res.end(b); };
const readBody = async (req) => { const chunks = []; for await (const c of req) chunks.push(c); return Buffer.concat(chunks); };

const server = http.createServer(async (req, res) => {
	const url = new URL(req.url, `http://127.0.0.1:${port}`);
	const body = await readBody(req);
	let data = null;
	if (body.length && (req.headers["content-type"] ?? "").includes("json")) { try { data = JSON.parse(body.toString()); } catch {} }
	log.push({ method: req.method, path: url.pathname + url.search, headers: req.headers, body: body.toString() });
	if (req.method === "POST" && url.pathname === "/emails") return json(res, 200, { id: "fake-email" });
	if (url.pathname === "/_log") return json(res, 200, log);
	if (url.pathname.startsWith("/api/v1/")) {
		const p = url.pathname.slice(7);
		if (p === "statuses" || p === "statuses/") return json(res, 200, fixture.statuses);
		if (p === "workspaces" || p === "workspaces/") return json(res, 200, [{ id: fixture.workspace_id, name: "Household" }]);
		if (p === "projects" || p === "projects/") return json(res, 200, [{ id: 1, name: "Chores", color: "#0F766E" }]);
		if (p === "assignees" || p === "assignees/") return json(res, 200, fixture.assignees.map((a) => ({ ...a, kind: "person" })));
		if (p === "tasks" || p === "tasks/") {
			const tasks = fixture.tasks.map((t) => ({
				id: t.id, title: t.title, status: t.status, assignee: t.assignee,
				due_date: t.due_offset === undefined || t.due_offset === null ? null : new Date(Date.now() + t.due_offset * 86400000).toISOString().slice(0, 10),
				completed_at: t.completed_today ? new Date().toISOString() : null, is_archived: false,
				recurrence_days: t.recurrence_days ?? null, recurrence_from: t.recurrence_from ?? "",
			}));
			return json(res, 200, tasks);
		}
		const patch = /^tasks\/(\d+)\/$/.exec(p);
		if (patch && req.method === "PATCH") return json(res, 200, { id: Number(patch[1]), ...(data || {}) });
		const list = /^lists\/([^/]+)$/.exec(p);
		if (p === "lists" || p === "lists/") return json(res, 200, { lists: fixture.lists.map((l) => ({ id: l.id, path: "/" + l.title + ".list", owner: "fake" })) });
		if (list) {
			const l = fixture.lists.find((x) => x.id === decodeURIComponent(list[1]));
			if (!l) return json(res, 404, { error: { code: "not_found", message: "no list" } });
			if (req.method === "GET") return json(res, 200, { id: l.id, title: l.title, revision: 1, items: l.items });
			if (req.method === "POST" && p.endsWith("/ops")) return json(res, 200, { id: l.id, title: l.title, revision: 2, items: l.items, results: [{ id: "fake-item" }] });
		}
	}
	if (url.pathname === "/v1/uploads" && req.method === "POST") {
		const id = "11111111-1111-4111-8111-" + String(uploads.size + 1).padStart(12, "0");
		uploads.set(id, { ...(data || {}), created_at: new Date().toISOString() });
		return json(res, 201, { file: { id, owner: data?.owner, filename: data?.filename, content_type: data?.content_type, size: data?.size, status: "pending", created_at: new Date().toISOString(), completed_at: null }, upload_url: `http://127.0.0.1:${port}/fake-put/${id}`, upload_method: "PUT", upload_headers: { "Content-Type": data?.content_type }, expires_at: new Date(Date.now() + 900000).toISOString() });
	}
	const put = /^\/fake-put\/(.+)$/.exec(url.pathname);
	if (put && req.method === "PUT") { files.set(put[1], { body, type: req.headers["content-type"] }); res.writeHead(200); return res.end(); }
	const comp = /^\/v1\/files\/([^/]+)\/complete$/.exec(url.pathname);
	if (comp && req.method === "POST" && uploads.has(comp[1])) { uploads.get(comp[1]).status = "ready"; return json(res, 200, { file: uploads.get(comp[1]) }); }
	const get = /^\/v1\/files\/([^/]+)$/.exec(url.pathname);
	if (get && req.method === "GET" && uploads.has(get[1])) return json(res, 200, { file: uploads.get(get[1]) });
	if (get && req.method === "DELETE" && uploads.has(get[1])) { uploads.delete(get[1]); files.delete(get[1]); res.writeHead(204); return res.end(); }
	const furl = /^\/v1\/files\/([^/]+)\/url$/.exec(url.pathname);
	if (furl && uploads.has(furl[1])) return json(res, 200, { url: `http://127.0.0.1:${port}/fake-get/${furl[1]}`, disposition: url.searchParams.get("disposition") || "attachment", expires_at: new Date(Date.now() + 300000).toISOString() });
	const fget = /^\/fake-get\/(.+)$/.exec(url.pathname);
	if (fget && files.has(fget[1])) { const f = files.get(fget[1]); res.writeHead(200, { "content-type": f.type || "application/octet-stream", "content-length": f.body.length }); return res.end(f.body); }
	if (url.pathname === "/v1/forecast") return json(res, 200, { current: { temperature_2m: 70, weather_code: 0, is_day: 1 }, daily: { weather_code: [0], temperature_2m_max: [75], temperature_2m_min: [55] } });
	if (url.pathname === "/v1/search") return json(res, 200, { results: [{ name: "Denver", admin1: "Colorado", country_code: "US", latitude: 39.7392, longitude: -104.9903, timezone: "America/Denver" }] });
	if (url.pathname === "/healthz") return json(res, 200, { status: "ok", now: now() });
	json(res, 404, { error: { code: "not_found", message: "no such fake endpoint" } });
});
server.listen(port, "127.0.0.1", () => console.log(`fake upstreams on http://127.0.0.1:${port}`));
