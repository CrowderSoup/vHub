// Applies the shared vsuite patch (Artery 0.3.0 + WebCrypto/HMAC) to this app's artery-workers.
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
const here = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const pkg = path.join(here, "node_modules", "artery-workers");
const patch = path.resolve(here, "..", "..", "vSuite-blood", "common", "patches", "artery-crypto.patch");
if (!existsSync(pkg)) { console.error("vhub patch: run npm install first"); process.exit(1); }
const host = path.join(pkg, "artery_host", "host.blood");
if (!existsSync(path.join(pkg, "artery", "crypto.blood")) || !readFileSync(host, "utf8").includes("artery.Crypto.Live") || !readFileSync(path.join(pkg, "artery", "crypto.blood"), "utf8").includes("wait_ms") || !readFileSync(path.join(pkg, "js", "shim.mjs"), "utf8").includes("async wait")) {
	execFileSync("patch", ["-p1", "-d", pkg, "-i", patch], { stdio: "inherit" });
}
if (!readFileSync(host, "utf8").includes("artery.Crypto.Live") || !readFileSync(path.join(pkg, "artery", "crypto.blood"), "utf8").includes("wait_ms") || !readFileSync(path.join(pkg, "js", "shim.mjs"), "utf8").includes("async wait")) { console.error("vhub patch: crypto patch failed"); process.exit(1); }
