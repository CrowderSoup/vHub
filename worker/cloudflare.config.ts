import { bindings, defineConfig, exports } from "cf/config";

// Addresses are settings, never code: vHub moves to hub.crowder.cloud with hub.crowdersoup.com kept as the old address.
const dev = process.env.VHUB_DEV === "1";
const main = process.env.VHUB_MAIN_ORIGIN || (dev ? "http://localhost:8790" : "https://hub.crowder.cloud");
const old = process.env.VHUB_OLD_ORIGIN || (dev ? "http://localhost:8790" : "https://hub.crowdersoup.com");
const issuer = process.env.VHUB_ISSUER || (dev ? "http://localhost:8791" : "https://id.crowder.cloud");
const hubSource = process.env.HUB_SOURCE || (dev ? "fixture" : "");
const signupOpen = process.env.VHUB_SIGNUP_OPEN ?? "1";
if (!dev && hubSource !== "live") throw new Error("HUB_SOURCE must be live outside development");
if (signupOpen !== "0" && signupOpen !== "1") throw new Error("VHUB_SIGNUP_OPEN must be 0 or 1");

// The addresses: names that are this Worker's own, and old names (pattern as in "old.example/*") that only reach it once their DNS goes through Cloudflare.
const list = (s?: string) => (s || "").split(/[\s,]+/).filter(Boolean);
const domains = list(process.env.VHUB_DOMAINS), routes = list(process.env.VHUB_ROUTES);

export default defineConfig({
	worker: {
		name: process.env.VHUB_WORKER || "vhub",
		compatibilityDate: "2026-12-22",
		entrypoint: "./worker.js",
		// One Durable Object per household for live fingerprints/SSE; exported class name Live.
		exports: { HubLive: exports.durableObject({ storage: "sqlite" }) },
		...(domains.length ? { domains } : {}),
		triggers: [
			...routes.map((pattern) => ({ type: "fetch" as const, pattern })),
			{ type: "scheduled", schedule: "* * * * *" },
			{ type: "scheduled", schedule: "0 3 * * *" },
		],
		workersDev: false,
		previewUrls: false,
		env: {
			DB: bindings.d1({ name: process.env.VHUB_D1_NAME || "vhub", id: process.env.VHUB_D1_ID ?? "00000000-0000-4000-8000-000000000000" }),
			FILES: bindings.r2({ name: process.env.VHUB_BUCKET || "vhub-files" }),
			VUPLOAD: bindings.worker({ worker: process.env.VHUB_VUPLOAD_WORKER || "vupload" }),
			VUPLOAD_APP_KEY: bindings.secret(),
			IMAGES: bindings.images({}),
			MAIN_ORIGIN: bindings.text(main),
			OLD_ORIGIN: bindings.text(old),
			ISSUER: bindings.text(issuer),
			OIDC_CLIENT_ID: bindings.text(process.env.VHUB_CLIENT_ID || "vhub"),
			OIDC_CLIENT_SECRET: bindings.secret(),
			SIGNING_KEY: bindings.secret(),
			RESEND_KEY: bindings.secret(),
			MAIL_FROM: bindings.text(process.env.VHUB_MAIL_FROM || "vHub <hub@email.crowder.cloud>"),
			SIGNUP_OPEN: bindings.text(signupOpen),
			HUB_SOURCE: bindings.text(hubSource),
			VTODO_API_URL: bindings.text(process.env.VTODO_API_URL || "https://vtodo.crowdersoup.com"),
			VTODO_API_TOKEN: bindings.secret(),
			VJOURNAL_API_URL: bindings.text(process.env.VJOURNAL_API_URL || "https://vjournal.crowdersoup.com"),
			VJOURNAL_API_TOKEN: bindings.secret(),
			SENTRY_DSN: bindings.secret(),
			SENTRY_ENVIRONMENT: bindings.text(process.env.SENTRY_ENVIRONMENT || (dev ? "development" : "production")),
			SENTRY_RELEASE: bindings.text(process.env.SENTRY_RELEASE || ""),
			LOADER_TOKEN: bindings.secret(),
			OPS_KEY: bindings.secret(),
			...(dev ? {
				DEV: bindings.text("1"),
				VHUB_MAIL_KEPT: bindings.text("1"),
				SIGNING_KEY: bindings.text("ZGV2ZWxvcG1lbnQtb25seS1rZXktMzItYnl0ZXMhISE="),
				OIDC_CLIENT_SECRET: bindings.text("dev-secret"),
				RESEND_KEY: bindings.text("re_dev"),
				VUPLOAD_APP_KEY: bindings.text(process.env.VUPLOAD_APP_KEY || "dev-vupload-key"),
				SENTRY_DSN: bindings.text(process.env.SENTRY_DSN || ""),
				LOADER_TOKEN: bindings.text(process.env.LOADER_TOKEN || ""),
				OPS_KEY: bindings.text(process.env.OPS_KEY || ""),
				FIXED_NOW: bindings.text(process.env.FIXED_NOW || ""),
				VTODO_API_TOKEN: bindings.text(process.env.VTODO_API_TOKEN || ""),
				VJOURNAL_API_TOKEN: bindings.text(process.env.VJOURNAL_API_TOKEN || ""),
			} : {}),
		},
	},
});
