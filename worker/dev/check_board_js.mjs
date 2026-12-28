// Node test for the Board's save outbox (static/hub/board.js): 4xx answers and repeated
// same-5xx answers must be rejected visibly, must not block later strokes, and must not be
// silently dropped. Fails on the old outbox (4xx without a handler was silent; 5xx retried
// forever and held the queue).
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const source = fs.readFileSync(path.join(here, "..", "static/hub/board.js"), "utf8");

function harness(fetchImpl) {
  const messages = [];
  const timers = [];
  const sandbox = {
    console,
    document: { querySelector: () => null, addEventListener: () => {}, getElementById: () => null, documentElement: {} },
    window: { vHub: { message: (t) => messages.push(t), later() {} } },
    addEventListener: () => {},
    navigator: { sendBeacon: () => true },
    crypto: globalThis.crypto,
    FormData: class { constructor() { this.fields = {}; } append(k, v) { this.fields[k] = v; } },
    setTimeout: (fn, ms) => { timers.push(fn); return timers.length; },
    clearTimeout: () => {},
    fetch: (...a) => fetchImpl(...a),
    __vhubBoardTest: {},
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(source, sandbox, { filename: "board.js" });
  const hook = sandbox.__vhubBoardTest;
  assert.equal(typeof hook.enqueue, "function", "test hook exists");
  const flush = async (n = 12) => { for (let i = 0; i < n; i++) await Promise.resolve(); };
  const runTimers = async () => {
    const due = timers.splice(0);
    for (const fn of due) fn();
    await flush();
    return due.length;
  };
  return { hook, messages, timers, flush, runTimers };
}

function response(status, body = "") {
  return { status, ok: status >= 200 && status < 300, text: async () => body, json: async () => JSON.parse(body || "{}") };
}

// 1. A 4xx is permanent: it is rejected, later strokes are sent, and a job with no handler
//    still says something instead of failing silently.
{
  const calls = [];
  const h = harness(async (url) => {
    calls.push(url);
    if (url === "/bad") return response(400, "Not a stroke.");
    return response(200, '{"rev":2}');
  });
  const rejects = [];
  const done = [];
  h.hook.enqueue("/bad", {}, { onReject: (s) => rejects.push(s) });
  h.hook.enqueue("/after", {}, { onDone: () => done.push("after") });
  await h.flush(30);
  assert.deepEqual(calls, ["/bad", "/after"], "later stroke is sent after a 4xx");
  assert.deepEqual(rejects, [400], "4xx reaches onReject");
  assert.deepEqual(done, ["after"], "later stroke succeeds");
  assert.equal(h.hook.outbox.length, 0, "queue is empty");

  const calls2 = [];
  const h2 = harness(async (url) => { calls2.push(url); return url === "/silent" ? response(403, "no") : response(200, "{}"); });
  h2.hook.enqueue("/silent", {});
  h2.hook.enqueue("/next", {}, { onDone: () => calls2.push("done") });
  await h2.flush(30);
  assert.deepEqual(calls2, ["/silent", "/next", "done"], "a rejected job without a handler does not block the next");
  assert.equal(h2.messages.length, 1, "a rejected job without a handler is not silent");
  assert.match(h2.messages[0], /save/i);
}

// 2. The same 5xx repeated is permanent too: after three tries it is rejected, the queue
//    moves on, and the user is told; later strokes are still sent and kept.
{
  const calls = [];
  const h = harness(async (url) => {
    calls.push(url);
    if (url === "/flaky") return response(503, "down");
    return response(200, '{"rev":9}');
  });
  const rejects = [];
  const done = [];
  h.hook.enqueue("/flaky", {}, { onReject: (s) => rejects.push(s) });
  h.hook.enqueue("/next", {}, { onDone: () => done.push("next") });
  await h.flush(30);
  assert.equal(calls.filter((u) => u === "/flaky").length, 1, "first 503 waits for retry");
  assert.deepEqual(calls.filter((u) => u === "/next"), [], "later stroke waits briefly, not forever");
  await h.runTimers(); // second try
  await h.runTimers(); // third try -> rejects and moves on
  assert.equal(calls.filter((u) => u === "/flaky").length, 3, "three same-503 tries");
  assert.deepEqual(rejects, [503], "repeated same 5xx reaches onReject");
  assert.deepEqual(done, ["next"], "later stroke is sent and succeeds");
  assert.ok(calls.includes("/next"), "later stroke request was made");
  assert.equal(h.hook.outbox.length, 0, "queue drains after the rejection");
}

// 3. A single transient 5xx or network trouble still retries and succeeds.
{
  let tries = 0;
  const h = harness(async (url) => {
    if (url === "/once") { tries += 1; return tries === 1 ? response(502, "blip") : response(200, '{"rev":3}'); }
    return response(200, "{}");
  });
  const done = [];
  h.hook.enqueue("/once", {}, { onDone: () => done.push("ok") });
  await h.flush(30);
  assert.equal(tries, 1);
  await h.runTimers();
  assert.equal(tries, 2);
  assert.deepEqual(done, ["ok"], "a transient 502 still succeeds on retry");
}

console.log("board.js outbox checks passed");
