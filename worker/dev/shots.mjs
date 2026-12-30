// Capture PNG screenshots with Playwright at fixed browser time and timezone.
// Usage: node dev/shots.mjs <config.json>
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const PW = "/home/crowdersoup/.local/share/mise/installs/npm-playwright/1.65.0/node_modules/playwright";
const { chromium } = require(PW);
const EXE = "/home/crowdersoup/.cache/ms-playwright/chromium-1255/chrome-linux-arm64/chrome";
const cfg = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const browser = await chromium.launch({ executablePath: EXE, args: ["--no-sandbox", "--disable-dev-shm-usage"] });
for (const job of cfg.jobs) {
  const ctx = await browser.newContext({
    viewport: { width: job.width, height: job.height },
    deviceScaleFactor: 1,
    timezoneId: "America/Denver",
    locale: "en-US",
    colorScheme: "light",
    reducedMotion: "reduce",
  });
  for (const c of job.cookies || []) await ctx.addCookies([{ name: c.name, value: c.value, url: job.base }]);
  const page = await ctx.newPage();
  await page.clock.install({ time: new Date(cfg.fixed_ms) });
  await page.clock.pauseAt(new Date(cfg.fixed_ms));
  await page.goto(job.base + job.path, { waitUntil: "load", timeout: 30000 });
  await page.evaluate(() => document.fonts && document.fonts.ready);
  await page.waitForTimeout(job.path.includes("/hub/board/") ? 500 : 250);
  fs.mkdirSync(path.dirname(job.out), { recursive: true });
  await page.screenshot({ path: job.out, fullPage: false, animations: "disabled", caret: "hide" });
  await ctx.close();
}
await browser.close();
