"""The kitchen screen's app only tries again when it can't connect. So a page that reloads itself while vHub is closed has to come back on
its own, in a real browser: open page -> vHub closes -> the page reloads -> vHub opens -> the page is there again, with nobody touching it."""
import json, os, subprocess, sys
import check_close_lock as c
PW = os.environ.get("PLAYWRIGHT", os.path.expanduser("~/.local/share/mise/installs/npm-playwright/1.65.0/node_modules/playwright/index.mjs"))
CHROME = os.environ.get("CHROME", "/usr/bin/google-chrome-stable")
JS = """
import { createInterface } from "node:readline"; const { chromium } = await import(process.env.PW);
const b = await chromium.launch({ executablePath: process.env.CHROME, headless: true }); const x = await b.newContext();
await x.addCookies([{ name: "sessionid", value: process.env.TOKEN, url: process.env.U }]); const p = await x.newPage();
const say = (o) => console.log(JSON.stringify(o)); const seen = async (r) => say({ status: r?.status() ?? 0, text: (await p.locator("body").innerText()).slice(0, 200) });
await seen(await p.goto(process.env.U + "/hub/idle/"));
for await (const l of createInterface({ input: process.stdin })) {
  if (l === "reload") await seen(await p.reload());
  else if (l === "wait") { const r = await p.waitForResponse((r) => r.request().isNavigationRequest(), { timeout: 45000 }).catch(() => null); await p.waitForLoadState().catch(() => {}); await seen(r); }
  else break;
}
await b.close();
"""
def main():
    c.wait_memory(); w = c.Server(port=8887, seed_sql=c.SEED, hold=True, loader_token="loadtok"); p = None
    def move(what): return subprocess.run([c.PYTHON, f"move/{what}.py", "--url", w.main], cwd=c.WORKER, env={**os.environ, "LOADER_TOKEN": "loadtok"}, capture_output=True, text=True, timeout=60)
    try:
        p = subprocess.Popen(["node", "--input-type=module", "-e", JS], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env={**os.environ, "PW": PW, "CHROME": CHROME, "TOKEN": c.TOKEN, "U": w.main})
        def ask(l=None):
            if l: p.stdin.write(l + "\n"); p.stdin.flush()
            return json.loads(p.stdout.readline())
        r = ask(); c.ok("the idle screen is there", r["status"] == 200, r)
        assert move("close").returncode == 0
        plain = w.request("GET", "/hub/today", headers={"accept": "*/*"}); c.ok("programs get plain text", plain.status == 503 and plain.body == "vHub is being moved. Try again shortly.\n", plain.body)
        r = ask("reload"); c.ok("closed: it says so", r["status"] == 503 and "vHub is being moved." in r["text"] and "by itself" in r["text"], r)
        r = ask("wait"); c.ok("still closed after 30 s: it tried again by itself", r["status"] == 503, r)
        assert move("reopen").returncode == 0
        r = ask("wait"); c.ok("open again: the idle screen is back without a touch", r["status"] == 200 and "being moved" not in r["text"], r)
    finally:
        if p: p.stdin.close(); p.wait(20)
        getattr(w, "stop", getattr(w, "close", lambda: None))()
    print("FAILED " + str(c.failed) if c.failed else "ALL PASS"); sys.exit(1 if c.failed else 0)
if __name__ == "__main__": main()
