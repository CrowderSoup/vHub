// Puts static/ in one module served by worker.js at both addresses, as vPages does.
import { createHash } from "node:crypto";
import { mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
const types = { css: "text/css", js: "text/javascript", woff2: "font/woff2", svg: "image/svg+xml", png: "image/png", json: "application/json", webmanifest: "application/manifest+json", md: "text/markdown; charset=utf-8" };
const files = {}, all = createHash("sha256");
for (const name of readdirSync("static", { recursive: true }).sort()) {
	const ext = String(name).split(".").pop();
	const type = types[ext];
	if (!type) continue;
	const bytes = readFileSync(`static/${name}`);
	all.update(name).update(bytes);
	files[name] = [type, bytes.toString("base64")];
}
mkdirSync("build", { recursive: true });
writeFileSync("build/static.js", `export const version = ${JSON.stringify(all.digest("hex").slice(0, 12))};\nexport const files = ${JSON.stringify(files)};\n`);
