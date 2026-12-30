// Runs a command with ~/.blood/bin on PATH, so npm scripts work in a plain shell.
import { spawnSync } from "node:child_process";
import os from "node:os";
import path from "node:path";
const [cmd, ...args] = process.argv.slice(2);
if (!cmd) process.exit(2);
const env = { ...process.env, PATH: [path.join(os.homedir(), ".blood", "bin"), process.env.PATH ?? ""].filter(Boolean).join(path.delimiter) };
const r = spawnSync(cmd, args, { stdio: "inherit", env });
if (r.error) { console.error(r.error.message); process.exit(1); }
process.exit(r.status ?? 1);
