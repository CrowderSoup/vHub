// GlitchTip/Sentry error reporting, matching observability/__init__.py in Django:
// off unless SENTRY_DSN is set, environment and release from the same settings, and
// no request headers, cookies, bodies, IPs or user data are sent. Text fields are
// scrubbed of email addresses, URLs, IPs and token-like strings before sending.

export function safePath(pathname) {
	let p = String(pathname ?? "/").split("?")[0].split("#")[0];
	p = p
		.replace(/\/invite\/[^/]+/g, "/invite/:token")
		.replace(/\/pair\/[^/]+/g, "/pair/:token")
		.replace(/\/photos\/[^/]+/g, "/photos/:file")
		.replace(/\/hub\/day\/[^/]+/g, "/hub/day/:member")
		.replace(/\/hub\/lists\/[^/]+/g, "/hub/lists/:list")
		.replace(/\/[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}/g, "/:uuid")
		.replace(/\/\d+/g, "/:n");
	return sanitize(p).slice(0, 300);
}

export function sanitize(value) {
	let s = String(value ?? "");
	s = s.replace(/[\w.!#$%&'*+/=?^`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+/g, "[email]");
	s = s.replace(/\b(?:https?|webcal):\/\/[^\s"'<>)]+/gi, "[url]");
	s = s.replace(/\b(?:\d{1,3}\.){3}\d{1,3}\b/g, "[address]");
	s = s.replace(/\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{0,4}\b/g, "[address]");
	s = s.replace(/\b(Bearer|Token)\s+[A-Za-z0-9._~+/=-]+/gi, "$1 [token]");
	s = s.replace(/\bre_[A-Za-z0-9_]+\b/g, "[token]");
	s = s.replace(/\b[A-Za-z0-9_-]{32,}\b/g, "[token]");
	return s;
}

export function parseDsn(dsn) {
	try {
		const u = new URL(String(dsn).trim());
		if (u.protocol !== "https:" && u.protocol !== "http:") return null;
		const key = decodeURIComponent(u.username || "");
		const project = u.pathname.replace(/^\/+|\/+$/g, "").split("/").pop() || "";
		if (!key || !project) return null;
		return { dsn: String(dsn).trim(), key, project, ingest: `${u.protocol}//${u.host}/api/${project}/envelope/` };
	} catch {
		return null;
	}
}

function stackFrames(stack) {
	const frames = [];
	for (const line of String(stack ?? "").split("\n").slice(0, 40)) {
		const m = line.match(/^\s*at\s+(?:(.+?)\s+\()?([^()]+?):(\d+):(\d+)\)?$/);
		if (!m) continue;
		const file = String(m[2]).split(/[\\/]/).pop() || "worker.js";
		frames.push({
			filename: sanitize(file).slice(0, 120),
			function: sanitize(m[1] || "<anonymous>").slice(0, 120),
			lineno: Number(m[3]) || 0,
			colno: Number(m[4]) || 0,
			in_app: true,
		});
	}
	return frames.reverse();
}

export async function reportError(env, info, fetchImpl) {
	try {
		const parsed = parseDsn(env?.SENTRY_DSN ?? "");
		if (!parsed) return false;
		const fetch = fetchImpl ?? globalThis.fetch;
		const now = new Date();
		const eventId = (globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`).replace(/-/g, "").replace(/[^0-9a-f]/gi, "").padEnd(32, "0").slice(0, 32);
		const err = info?.error;
		const source = info?.source || "worker";
		const component = source === "request" ? "web" : source === "job" ? "scheduled" : source === "live" ? "live" : "worker";
		const message = err?.message ?? info?.message ?? (info?.status ? `HTTP ${info.status}` : "Unknown error");
		const type = err?.name ?? (info?.status ? "HTTPError" : "Error");
		const frames = err?.stack ? stackFrames(err.stack) : [];
		const method = String(info?.method ?? "").toUpperCase();
		let transaction = info?.transaction;
		if (!transaction && info?.path) transaction = source === "job" ? `job ${safePath(info.path)}` : `${method || "GET"} ${safePath(info.path)}`;
		const event = {
			event_id: eventId,
			timestamp: now.toISOString(),
			platform: "javascript",
			level: "error",
			environment: env?.SENTRY_ENVIRONMENT || "production",
			tags: { component },
			exception: {
				values: [{
					type: sanitize(type).slice(0, 120),
					value: sanitize(message).slice(0, 2000),
					...(frames.length ? { stacktrace: { frames } } : {}),
				}],
			},
		};
		if (env?.SENTRY_RELEASE) event.release = String(env.SENTRY_RELEASE);
		if (transaction) event.transaction = sanitize(transaction).slice(0, 300);
		if (info?.status) event.contexts = { response: { status_code: Number(info.status) } };
		const envelope = [
			JSON.stringify({ event_id: eventId, dsn: parsed.dsn, sent_at: now.toISOString() }),
			JSON.stringify({ type: "event", content_type: "application/json" }),
			JSON.stringify(event),
		].join("\n") + "\n";
		const res = await fetch(parsed.ingest, {
			method: "POST",
			headers: {
				"content-type": "application/x-sentry-envelope",
				"x-sentry-auth": `Sentry sentry_version=7, sentry_client=vhub-worker/0.1, sentry_key=${parsed.key}`,
			},
			body: envelope,
			redirect: "manual",
			signal: AbortSignal.timeout(4000),
		});
		return res.status >= 200 && res.status < 300;
	} catch {
		return false;
	}
}
