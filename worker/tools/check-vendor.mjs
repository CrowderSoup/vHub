// Fails if an app's vendored copy of vsuite was edited, had files added/removed, or (with
// --source) differs from this common checkout. Usage: node tools/check-vendor.mjs <worker-dir> [--source]
import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const args = process.argv.slice(2);
const source = args.includes("--source");
const worker = path.resolve(args.find((a) => !a.startsWith("--")) ?? ".");
const dest = path.join(worker, "vendor", "vsuite");
const lockPath = path.join(worker, "vendor", "vsuite.lock.json");
const problems = [];
if (!existsSync(lockPath)) {
	console.error(`check-vendor: ${lockPath} is missing; run vendor.mjs`);
	process.exit(1);
}
const lock = JSON.parse(readFileSync(lockPath, "utf8"));
if (lock.package !== "vsuite" || lock.arteryWorkers !== "0.3.0" || lock.blood !== "0.0.19") {
	problems.push(`lock pins package=${lock.package} artery-workers=${lock.arteryWorkers} blood=${lock.blood}, expected vsuite / 0.3.0 / 0.0.19`);
}
const actual = {};
function walk(dir, rel = "") {
	if (!existsSync(dir)) return;
	for (const name of readdirSync(dir).sort()) {
		const full = path.join(dir, name);
		const relPath = rel ? `${rel}/${name}` : name;
		if (statSync(full).isDirectory()) walk(full, relPath);
		else actual[relPath] = createHash("sha256").update(readFileSync(full)).digest("hex");
	}
}
walk(dest);
for (const [rel, want] of Object.entries(lock.files ?? {})) {
	if (!(rel in actual)) problems.push(`missing ${rel}`);
	else if (actual[rel] !== want) problems.push(`edited ${rel}`);
}
for (const rel of Object.keys(actual)) if (!(rel in (lock.files ?? {}))) problems.push(`unexpected ${rel}`);
if (source) {
	const srcDir = path.join(here, "vsuite");
	const expected = {};
	const walkSrc = (dir, rel = "") => {
		for (const name of readdirSync(dir).sort()) {
			const full = path.join(dir, name);
			const relPath = rel ? `${rel}/${name}` : name;
			if (statSync(full).isDirectory()) walkSrc(full, relPath);
			else if (!name.endsWith("_tests.blood") && !name.startsWith(".")) expected[relPath] = createHash("sha256").update(readFileSync(full)).digest("hex");
		}
	};
	walkSrc(srcDir);
	for (const [rel, want] of Object.entries(expected)) {
		if (actual[rel] !== want) problems.push(`differs from common source: ${rel}`);
	}
	for (const rel of Object.keys(actual)) if (!(rel in expected)) problems.push(`extra vs common source: ${rel}`);
}
if (problems.length) {
	console.error(`check-vendor: ${worker}: vendored vsuite FAILED:\n  ${problems.join("\n  ")}`);
	process.exit(1);
}
console.log(`check-vendor: ${worker}: vendored vsuite matches lock (${Object.keys(actual).length} files)`);
