// Node test for the Board's save outbox (static/hub/board.js) with a fake clock:
// - outages (503/502/504/429/52x/no connection, or 500 for everything) keep every stroke in
//   order and retry for as long as needed;
// - only repeated 500s for one job, with the server still answering a harmless read after at
//   least a minute, put that job aside visibly so later strokes save;
// - a delete is never sent before its add was answered.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const source = fs.readFileSync(path.join(here, "..", "static/hub/board.js"), "utf8");

function harness(fetchImpl) {
  const messages = [];
  let clock = 0;
  let nextTimer = 1;
  const timers = [];
  const sandbox = {
    console,
    Date: { now: () => clock },
    document: { querySelector: () => null, addEventListener: () => {}, getElementById: () => null, documentElement: {} },
    window: { vHub: { message: (t) => messages.push(t), later() {} } },
    addEventListener: () => {},
    navigator: { sendBeacon: () => true },
    crypto: globalThis.crypto,
    FormData: class { constructor() { this.fields = {}; } append(k, v) { this.fields[k] = v; } },
    setTimeout: (fn, ms) => {
      const id = nextTimer++;
      timers.push({ id, at: clock + Math.max(0, Number(ms) || 0), fn });
      return id;
    },
    clearTimeout: (id) => {
      const i = timers.findIndex((t) => t.id === id);
      if (i >= 0) timers.splice(i, 1);
    },
    fetch: (...a) => fetchImpl(...a),
    __vhubBoardTest: {},
  };
  sandbox.globalThis = sandbox;
  vm.runInNewContext(source, sandbox, { filename: "board.js" });
  const hook = sandbox.__vhubBoardTest;
  assert.equal(typeof hook.enqueue, "function", "test hook exists");
  const settle = async () => {
    for (let i = 0; i < 30; i++) await Promise.resolve();
    await new Promise((r) => setImmediate(r));
    for (let i = 0; i < 30; i++) await Promise.resolve();
  };
  const advance = async (ms) => {
    const end = clock + ms;
    for (;;) {
      let pick = -1;
      for (let i = 0; i < timers.length; i++) {
        if (timers[i].at <= end && (pick < 0 || timers[i].at < timers[pick].at || (timers[i].at === timers[pick].at && timers[i].id < timers[pick].id))) pick = i;
      }
      if (pick < 0) break;
      const [t] = timers.splice(pick, 1);
      clock = Math.max(clock, t.at);
      await t.fn();
      await settle();
    }
    clock = end;
    await settle();
  };
  return { hook, messages, timers, clock: () => clock, settle, advance };
}

function response(status, body = "") {
  return { status, ok: status >= 200 && status < 300, text: async () => body };
}

const strokeId = (init) => {
  if (init?.body?.fields?.stroke) return JSON.parse(init.body.fields.stroke).id;
  return init?.body?.fields?.ids ?? "";
};

// 1. Five minutes of 503 with 30 queued strokes, then 200: all 30 saved in order.
{
  let outage = true;
  const recovered = [];
  const done = [];
  const h = harness(async (url, init = {}) => {
    if (outage) return response(503, "closed for the move");
    if (url === "/add") recovered.push(strokeId(init));
    return response(200, '{"rev":1}');
  });
  for (let i = 0; i < 30; i++) {
    const id = `stroke-${i}`;
    h.hook.enqueue("/add", { stroke: JSON.stringify({ id }) }, { addId: id, onDone: () => done.push(id) });
  }
  await h.settle();
  await h.advance(5 * 60 * 1000);
  assert.equal(done.length, 0, "nothing saved while 503");
  assert.equal(h.hook.outbox.length, 30, "all 30 strokes still queued after 5 minutes of 503");
  outage = false;
  await h.advance(60000);
  assert.deepEqual(done, Array.from({ length: 30 }, (_, i) => `stroke-${i}`), "all 30 saved in order after recovery");
  assert.deepEqual(recovered, Array.from({ length: 30 }, (_, i) => `stroke-${i}`), "requests sent in order");
  assert.equal(h.hook.outbox.length, 0);
}

// 2. Five minutes of 500 for everything, then 200: an outage, so all 30 saved in order.
{
  let outage = true;
  const recovered = [];
  const rejects = [];
  const done = [];
  const h = harness(async (url, init = {}) => {
    if (outage) return response(500, "everything is down");
    if (url === "/add") recovered.push(strokeId(init));
    return response(200, '{"rev":1}');
  });
  for (let i = 0; i < 30; i++) {
    const id = `all500-${i}`;
    h.hook.enqueue("/add", { stroke: JSON.stringify({ id }) }, {
      addId: id, onReject: () => rejects.push(id), onDone: () => done.push(id),
    });
  }
  await h.settle();
  await h.advance(5 * 60 * 1000);
  assert.equal(done.length, 0, "nothing saved while 500");
  assert.equal(rejects.length, 0, "a 500 outage never puts a job aside");
  assert.equal(h.hook.outbox.length, 30, "all 30 strokes still queued");
  outage = false;
  await h.advance(60000);
  assert.deepEqual(done, Array.from({ length: 30 }, (_, i) => `all500-${i}`), "all 30 saved in order after 500 outage");
  assert.deepEqual(recovered, Array.from({ length: 30 }, (_, i) => `all500-${i}`), "requests after recovery in order");
  assert.equal(rejects.length, 0);
}

// 3. One job that always gets 500 between good ones: after at least a minute and several
//    tries, with /healthz answering, it is reported and put aside; the others save.
{
  const order = [];
  const done = [];
  const rejects = [];
  let badTries = 0;
  const h = harness(async (url, init = {}) => {
    if (url === "/healthz") return response(200, "ok");
    const id = strokeId(init);
    order.push(id);
    if (id === "bad") { badTries += 1; return response(500, "bad job"); }
    return response(200, '{"rev":1}');
  });
  h.hook.enqueue("/add", { stroke: JSON.stringify({ id: "good-1" }) }, { addId: "good-1", onDone: () => done.push("good-1") });
  h.hook.enqueue("/add", { stroke: JSON.stringify({ id: "bad" }) }, { addId: "bad", onReject: (s) => rejects.push(s), onDone: () => done.push("bad") });
  h.hook.enqueue("/add", { stroke: JSON.stringify({ id: "good-2" }) }, { addId: "good-2", onDone: () => done.push("good-2") });
  await h.settle();
  await h.advance(59000);
  assert.deepEqual(done, ["good-1"], "bad job is still being retried before a minute");
  assert.equal(rejects.length, 0, "not put aside before at least a minute");
  assert.ok(badTries >= 3, "several tries before putting it aside");
  await h.advance(1000);
  assert.deepEqual(rejects, [500], "bad job reported after a minute with server healthy");
  assert.deepEqual(done, ["good-1", "good-2"], "later good stroke saved");
  assert.deepEqual(order, ["good-1", "bad", "bad", "bad", "bad", "bad", "bad", "good-2"], "bad retried several times, then good-2 sent");
  assert.equal(h.hook.outbox.length, 0);
}

// 4. Add, then erase of the same stroke during an outage: delete waits until the add answered.
{
  let outage = true;
  const calls = [];
  const done = [];
  const h = harness(async (url, init = {}) => {
    calls.push({ url, at: h.clock(), id: strokeId(init), outage });
    if (outage) return response(503, "down");
    return response(200, '{"rev":1}');
  });
  h.hook.enqueue("/add", { stroke: JSON.stringify({ id: "s1", p: [1, 2] }) }, { addId: "s1", onDone: () => done.push("add") });
  h.hook.enqueue("/delete", { ids: "s1" }, { onDone: () => done.push("delete") });
  await h.settle();
  await h.advance(5 * 60 * 1000);
  assert.ok(!calls.some((c) => c.url === "/delete"), "never send the delete during the outage before the add answered");
  assert.equal(done.length, 0);
  assert.equal(h.hook.outbox.length, 2);
  outage = false;
  await h.advance(60000);
  assert.deepEqual(done, ["add", "delete"], "add answered before delete");
  const okCalls = calls.filter((c) => !c.outage);
  assert.deepEqual(okCalls.map((c) => c.url), ["/add", "/delete"]);
  assert.ok(okCalls[0].at <= okCalls[1].at, "add sent no later than its delete");
}

// 5. An add that always gets 500 is put aside; its later erase is never sent for the missing stroke.
{
  const calls = [];
  const rejects = [];
  const h = harness(async (url, init = {}) => {
    if (url === "/healthz") return response(200, "ok");
    calls.push({ url, id: strokeId(init) });
    if (url === "/add") return response(500, "bad stroke");
    return response(200, '{"rev":1}');
  });
  h.hook.enqueue("/add", { stroke: JSON.stringify({ id: "never" }) }, { addId: "never", onReject: (s) => rejects.push(s) });
  h.hook.enqueue("/delete", { ids: "never" }, { onDone: () => { throw new Error("delete should not run"); } });
  await h.settle();
  await h.advance(61000);
  assert.deepEqual(rejects, [500], "bad add reported");
  assert.ok(!calls.some((c) => c.url === "/delete"), "delete for a failed add is not sent");
  assert.equal(h.hook.outbox.length, 0);
}

// 6. A connection that is down for five minutes keeps everything too.
{
  let offline = true;
  const done = [];
  const recovered = [];
  const h = harness(async (url, init = {}) => {
    if (offline) throw new Error("no connection");
    if (url === "/add") recovered.push(strokeId(init));
    return response(200, '{"rev":1}');
  });
  for (let i = 0; i < 5; i++) {
    const id = `net-${i}`;
    h.hook.enqueue("/add", { stroke: JSON.stringify({ id }) }, { addId: id, onDone: () => done.push(id) });
  }
  await h.settle();
  await h.advance(5 * 60 * 1000);
  assert.equal(done.length, 0);
  assert.equal(h.hook.outbox.length, 5);
  offline = false;
  await h.advance(60000);
  assert.deepEqual(done, ["net-0", "net-1", "net-2", "net-3", "net-4"]);
  assert.deepEqual(recovered, ["net-0", "net-1", "net-2", "net-3", "net-4"]);
}

// 7. The other "not now" answers keep everything too, "too many requests" among them.
for (const status of [429, 502, 504, 520]) {
  let outage = true;
  const done = [];
  const rejects = [];
  const h = harness(async () => (outage ? response(status, "not now") : response(200, '{"rev":1}')));
  for (let i = 0; i < 3; i++) {
    h.hook.enqueue("/add", { stroke: JSON.stringify({ id: `n${i}` }) }, { addId: `n${i}`, onDone: () => done.push(i), onReject: () => rejects.push(i) });
  }
  await h.settle();
  await h.advance(5 * 60 * 1000);
  assert.equal(h.hook.outbox.length, 3, `${status}: all still queued`);
  outage = false;
  await h.advance(60000);
  assert.deepEqual(done, [0, 1, 2], `${status}: all saved in order`);
  assert.equal(rejects.length, 0);
}

// 8. Erasing several strokes, one of which was never saved, still erases the others.
{
  const deletes = [];
  const h = harness(async (url, init = {}) => {
    if (url === "/healthz") return response(200, "ok");
    if (url === "/add" && strokeId(init) === "never") return response(500, "bad stroke");
    if (url === "/delete") deletes.push(strokeId(init));
    return response(200, '{"rev":1}');
  });
  for (const id of ["a", "never", "b"]) h.hook.enqueue("/add", { stroke: JSON.stringify({ id }) }, { addId: id, onReject: () => {} });
  h.hook.enqueue("/delete", { ids: "a,never,b" });
  await h.settle();
  await h.advance(120000);
  assert.deepEqual(deletes, ["a,b"], "the saved strokes are erased");
  assert.equal(h.hook.outbox.length, 0);
}

console.log("board.js outbox checks passed");
