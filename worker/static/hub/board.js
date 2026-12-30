// The Board: a whiteboard everyone in the house shares (apps/boards).
//
// Loaded on every hub screen (_hub_base.html), because a boosted move to
// the Board swaps only the body. It wakes when a [data-board] shows up and
// stops when that's gone.
//
// Two canvases: "ink" holds the strokes already drawn and is redrawn only
// when they change; "live" holds the strokes being drawn, once per frame.
// Points are in board units (W x H) whatever the screen's size, so a stroke
// looks the same on the kitchen screen and a phone. Colours are names of
// vSuite tokens, read from the page's CSS, so the dark theme redraws ink light.
//
// A stroke is shown at once and sent from an outbox that keeps trying, in
// order, across moving to another screen; a send still waiting when the page
// goes away goes with sendBeacon. Other screens' strokes arrive by asking
// every few seconds what changed since the last revision seen. Clear waits
// out the hub's Undo toast (hub.js, window.vHub.later) before it's sent.
// Keep it working on Chrome 95 (the Skylight's WebView).
(() => {
  const W = 1600;
  const H = 1000;
  const WIDTHS = { pen: 6, marker: 18 };
  const ERASER = 22; // the eraser's reach, in board units
  const MAX_POINTS = 2000; // per stroke; a longer one carries on as a new stroke
  const POLL_MS = 2000;
  const TOKENS = {
    ink: "--ink", teal: "--teal", success: "--success",
    marigold: "--marigold", copper: "--copper", danger: "--danger",
  };

  const csrf = () => {
    const hub = document.querySelector(".hub");
    return (hub && hub.dataset.csrf) || "";
  };
  const say = (text) => window.vHub && window.vHub.message(text);
  const uuid = () =>
    window.crypto && crypto.randomUUID
      ? crypto.randomUUID()
      : "10000000-1000-4000-8000-100000000000".replace(/[018]/g, (c) =>
          (c ^ (crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (c / 4)))).toString(16));

  // What each stroke's server revision is, as far as we know (from a send
  // or a poll). Clear sends the newest one it cleared, so a stroke someone
  // draws on a phone meanwhile stays.
  const known = new Map();

  // Outbox

  const outbox = []; // { url, fields, addId?, onDone?, onReject? }
  const failedAdds = new Set();
  let sending = false;
  let retryPending = false;
  let retryMs = 2000;
  let failures = 0;
  const SEVERAL_500 = 3;
  const CHECK_500_AFTER_MS = 60000;

  const form = (fields) => {
    const body = new FormData();
    body.append("csrfmiddlewaretoken", csrf());
    Object.keys(fields).forEach((k) => body.append(k, fields[k]));
    return body;
  };

  const retryLater = () => {
    failures += 1;
    if (failures === 3) say("The board isn't saving yet. It'll keep trying.");
    retryPending = true;
    setTimeout(() => {
      retryPending = false;
      return pump();
    }, retryMs);
    retryMs = Math.min(retryMs * 2, 30000);
  };

  const reject = async (job, status, text) => {
    if (job.addId && status >= 400) failedAdds.add(job.addId);
    if (job.onReject) job.onReject(status, text);
    else say(status === 409 && text ? text : "That didn't save.");
  };

  // A 500 that only one job gets might be a bad request the server choked on; only trust that
  // when the server still answers something harmless at the same time.
  const serverAnswers = async () => {
    try {
      const resp = await fetch("/healthz", { method: "GET", credentials: "same-origin" });
      return !!(resp && resp.ok);
    } catch (err) {
      return false;
    }
  };

  const pump = async () => {
    if (sending || retryPending) return;
    sending = true;
    try {
      while (outbox.length) {
        const job = outbox[0];
        if (job.fields && typeof job.fields.ids === "string") {
          const ids = job.fields.ids.split(",").filter(Boolean);
          const known = ids.filter((id) => !failedAdds.has(id));
          if (known.length < ids.length) {
            // Strokes the server never took: leave them out, but still erase the others.
            if (!known.length) {
              outbox.shift();
              failures = 0;
              retryMs = 2000;
              continue;
            }
            job.fields.ids = known.join(",");
          }
        }
        let resp = null;
        try {
          resp = await fetch(job.url, {
            method: "POST", body: form(job.fields), credentials: "same-origin",
            headers: { "X-CSRFToken": csrf() },
          });
        } catch (err) {
          resp = null;
        }
        if (!resp || resp.status === 429 || resp.status > 500) {
          // Offline, closed for the move, overloaded or a gateway 5xx: not now. Keep everything
          // in order and try again for as long as it takes, with the growing pause.
          job.fail500Count = 0;
          job.fail500Since = null;
          retryLater();
          return;
        }
        if (resp.status === 500) {
          const now = Date.now();
          if (job.fail500Since === null || job.fail500Since === undefined) job.fail500Since = now;
          job.fail500Count = (job.fail500Count || 0) + 1;
          if (job.fail500Count >= SEVERAL_500 && now - job.fail500Since >= CHECK_500_AFTER_MS) {
            if (await serverAnswers()) {
              outbox.shift();
              failures = 0;
              retryMs = 2000;
              await reject(job, 500, await resp.text().catch(() => ""));
              continue;
            }
          }
          retryLater();
          return;
        }
        outbox.shift();
        failures = 0;
        retryMs = 2000;
        if (resp.ok) {
          if (job.addId) failedAdds.delete(job.addId);
          if (job.onDone) job.onDone(resp);
        } else {
          let text = "";
          try { text = await resp.text(); } catch (err) { /* fine */ }
          await reject(job, resp.status, text);
        }
      }
    } finally {
      sending = false;
    }
  };

  const enqueue = (url, fields, handlers) => {
    outbox.push(Object.assign({ url, fields }, handlers || {}));
    return pump();
  };

  addEventListener("pagehide", () => {
    while (outbox.length) {
      const job = outbox.shift();
      navigator.sendBeacon(job.url, form(job.fields));
    }
  });

  if (globalThis.__vhubBoardTest) {
    globalThis.__vhubBoardTest.enqueue = enqueue;
    globalThis.__vhubBoardTest.outbox = outbox;
    globalThis.__vhubBoardTest.pump = pump;
    globalThis.__vhubBoardTest.say = say;
  }

  // Drawing

  const palette = () => {
    const css = getComputedStyle(document.documentElement);
    const out = {};
    Object.keys(TOKENS).forEach((c) => (out[c] = css.getPropertyValue(TOKENS[c]).trim() || "#1D2630"));
    return out;
  };

  const drawStroke = (ctx, s, colors) => {
    const p = s.p;
    const color = colors[s.c] || colors.ink;
    const lw = WIDTHS[s.w] || WIDTHS.pen;
    if (p.length < 2) return;
    if (p.length === 2) {
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(p[0], p[1], lw / 2, 0, Math.PI * 2);
      ctx.fill();
      return;
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = lw;
    ctx.beginPath();
    ctx.moveTo(p[0], p[1]);
    // Through the midpoints, bending at each point: smooth without lag.
    const n = p.length / 2;
    for (let i = 1; i < n - 1; i++) {
      const x = p[i * 2], y = p[i * 2 + 1];
      ctx.quadraticCurveTo(x, y, (x + p[i * 2 + 2]) / 2, (y + p[i * 2 + 3]) / 2);
    }
    ctx.lineTo(p[p.length - 2], p[p.length - 1]);
    ctx.stroke();
  };

  // Ramer-Douglas-Peucker: drops points that don't change the line's shape.
  const simplify = (p, eps) => {
    const n = p.length / 2;
    if (n <= 2) return p;
    const keep = new Uint8Array(n);
    keep[0] = keep[n - 1] = 1;
    const stack = [[0, n - 1]];
    while (stack.length) {
      const [a, b] = stack.pop();
      const ax = p[a * 2], ay = p[a * 2 + 1], bx = p[b * 2], by = p[b * 2 + 1];
      const dx = bx - ax, dy = by - ay;
      const len = Math.hypot(dx, dy) || 1;
      let far = -1, farD = eps;
      for (let i = a + 1; i < b; i++) {
        const d = Math.abs(dy * p[i * 2] - dx * p[i * 2 + 1] + bx * ay - by * ax) / len;
        if (d > farD) { far = i; farD = d; }
      }
      if (far > 0) {
        keep[far] = 1;
        stack.push([a, far], [far, b]);
      }
    }
    const out = [];
    for (let i = 0; i < n; i++) if (keep[i]) out.push(Math.round(p[i * 2]), Math.round(p[i * 2 + 1]));
    return out;
  };

  const box = (s) => {
    if (!s._box) {
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      for (let i = 0; i < s.p.length; i += 2) {
        x0 = Math.min(x0, s.p[i]); x1 = Math.max(x1, s.p[i]);
        y0 = Math.min(y0, s.p[i + 1]); y1 = Math.max(y1, s.p[i + 1]);
      }
      s._box = [x0, y0, x1, y1];
    }
    return s._box;
  };

  const segDist = (x, y, ax, ay, bx, by) => {
    const dx = bx - ax, dy = by - ay;
    const l2 = dx * dx + dy * dy;
    const t = l2 ? Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / l2)) : 0;
    return Math.hypot(x - (ax + t * dx), y - (ay + t * dy));
  };

  const hits = (s, x, y) => {
    const r = ERASER + (WIDTHS[s.w] || 6) / 2;
    const [x0, y0, x1, y1] = box(s);
    if (x < x0 - r || x > x1 + r || y < y0 - r || y > y1 + r) return false;
    const p = s.p;
    if (p.length === 2) return Math.hypot(x - p[0], y - p[1]) <= r;
    for (let i = 0; i < p.length - 2; i += 2) {
      if (segDist(x, y, p[i], p[i + 1], p[i + 2], p[i + 3]) <= r) return true;
    }
    return false;
  };

  // One Board on screen

  const createBoard = (root) => {
    const $ = (sel) => root.querySelector(sel);
    const stage = $("[data-stage]");
    const paper = $("[data-paper]");
    const ink = $('[data-layer="ink"]');
    const live = $('[data-layer="live"]');
    const empty = $("[data-empty]");
    const bringBack = $("[data-restore-cleared]");
    const undoBtn = $("[data-undo]");
    const d = root.dataset;
    const urls = {
      add: d.urlAdd, delete: d.urlDelete, restore: d.urlRestore, clear: d.urlClear,
      restoreCleared: d.urlRestoreCleared, changes: d.urlChanges,
    };

    let initial = { revision: 0, strokes: [], restorable: false };
    try { initial = JSON.parse(document.getElementById("board-data").textContent); } catch (err) { /* empty board */ }

    const strokes = new Map(); // id -> { id, p, c, w, r }
    initial.strokes.forEach((s) => { strokes.set(s.id, s); known.set(s.id, s.r); });
    let rev = initial.revision;
    let restorable = initial.restorable;
    const gone = new Set(); // taken off here; a poll mustn't bring them back
    const undoStack = []; // { t: "add", ids } | { t: "erase", strokes }
    let color = "ink";
    let tool = "pen";
    let lastPen = "pen";
    let scale = 1;
    let colors = palette();
    let clearPending = false;

    // Size: the biggest W:H rectangle the stage holds.
    const fit = () => {
      const sw = stage.clientWidth, sh = stage.clientHeight;
      if (!sw || !sh) return;
      const w = Math.floor(Math.min(sw, (sh * W) / H));
      const h = Math.floor((w * H) / W);
      paper.style.width = `${w}px`;
      paper.style.height = `${h}px`;
      const dpr = window.devicePixelRatio || 1;
      [ink, live].forEach((c) => {
        c.width = Math.round(w * dpr);
        c.height = Math.round(h * dpr);
      });
      scale = ink.width / W;
      redraw();
    };

    const prep = (ctx) => {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
      ctx.setTransform(scale, 0, 0, scale, 0, 0);
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      return ctx;
    };

    const updateChrome = () => {
      empty.hidden = strokes.size > 0 || active.size > 0;
      bringBack.hidden = !(restorable && strokes.size === 0 && !clearPending);
      undoBtn.disabled = undoStack.length === 0;
    };

    const redraw = () => {
      const ctx = prep(ink.getContext("2d"));
      strokes.forEach((s) => drawStroke(ctx, s, colors));
      drawLive();
      updateChrome();
    };

    let redrawQueued = false;
    const redrawSoon = () => {
      if (redrawQueued) return;
      redrawQueued = true;
      requestAnimationFrame(() => { redrawQueued = false; redraw(); });
    };

    // Being drawn: pointer id -> stroke, or for the eraser -> { erased, x, y }.
    const active = new Map();
    let liveQueued = false;
    const drawLive = () => {
      const ctx = prep(live.getContext("2d"));
      active.forEach((a) => { if (a.p) drawStroke(ctx, a, colors); });
    };
    const drawLiveSoon = () => {
      if (liveQueued) return;
      liveQueued = true;
      requestAnimationFrame(() => { liveQueued = false; drawLive(); });
    };

    const at = (e) => {
      const rect = live.getBoundingClientRect();
      return [((e.clientX - rect.left) / rect.width) * W, ((e.clientY - rect.top) / rect.height) * H];
    };

    // Strokes

    const send = (s) => {
      enqueue(urls.add, { stroke: JSON.stringify({ id: s.id, p: s.p, c: s.c, w: s.w }) }, {
        addId: s.id,
        onDone: async (resp) => {
          try { known.set(s.id, (await resp.json()).rev); } catch (err) { /* fine */ }
        },
        onReject: (status, text) => {
          strokes.delete(s.id);
          redraw();
          say(status === 409 ? text : "That didn't save.");
        },
      });
    };

    const finish = (a) => {
      const s = { id: a.id, p: simplify(a.p, 0.8), c: a.c, w: a.w };
      strokes.set(s.id, s);
      drawStroke(prep2(), s, colors);
      undoStack.push({ t: "add", ids: [s.id], strokes: [s] });
      send(s);
    };
    // The ink layer with its transform, without clearing it.
    const prep2 = () => {
      const ctx = ink.getContext("2d");
      ctx.setTransform(scale, 0, 0, scale, 0, 0);
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      return ctx;
    };

    const eraseAt = (x, y, a) => {
      let any = false;
      strokes.forEach((s, id) => {
        if (hits(s, x, y)) {
          strokes.delete(id);
          gone.add(id);
          a.erased.push(s);
          any = true;
        }
      });
      if (any) redrawSoon();
    };

    const eraseAlong = (a, x, y) => {
      // Fast swipes: check along the way, not just where the events land.
      const d = Math.hypot(x - a.x, y - a.y);
      const steps = Math.max(1, Math.ceil(d / (ERASER * 0.75)));
      for (let i = 1; i <= steps; i++) eraseAt(a.x + ((x - a.x) * i) / steps, a.y + ((y - a.y) * i) / steps, a);
      a.x = x;
      a.y = y;
    };

    const onDown = (e) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      e.preventDefault();
      try { live.setPointerCapture(e.pointerId); } catch (err) { /* fine */ }
      const [x, y] = at(e);
      if (tool === "eraser") {
        const a = { erased: [], x, y };
        active.set(e.pointerId, a);
        eraseAt(x, y, a);
      } else {
        active.set(e.pointerId, { id: uuid(), p: [x, y], c: color, w: tool });
        drawLiveSoon();
      }
      updateChrome();
    };

    const onMove = (e) => {
      const a = active.get(e.pointerId);
      if (!a) return;
      const events = (e.getCoalescedEvents && e.getCoalescedEvents()) || [];
      (events.length ? events : [e]).forEach((ev) => {
        const [x, y] = at(ev);
        if (!a.p) return eraseAlong(a, x, y);
        const n = a.p.length;
        if (Math.hypot(x - a.p[n - 2], y - a.p[n - 1]) < 0.75) return;
        a.p.push(x, y);
        if (a.p.length >= MAX_POINTS * 2) {
          // Too long for one stroke: finish it and carry on from here.
          finish(a);
          a.id = uuid();
          a.p = [x, y];
        }
      });
      if (a.p) drawLiveSoon();
    };

    const onUp = (e) => {
      const a = active.get(e.pointerId);
      if (!a) return;
      active.delete(e.pointerId);
      if (a.p) {
        finish(a);
        drawLiveSoon();
      } else if (a.erased.length) {
        const erased = a.erased.slice();
        undoStack.push({ t: "erase", strokes: erased });
        enqueue(urls.delete, { ids: erased.map((s) => s.id).join(",") }, {
          onReject: (status, text) => {
            erased.forEach((s) => { strokes.set(s.id, s); gone.delete(s.id); });
            redraw();
            say(status === 409 && text ? text : "That didn't save.");
          },
        });
      }
      updateChrome();
    };

    live.addEventListener("pointerdown", onDown);
    live.addEventListener("pointermove", onMove);
    live.addEventListener("pointerup", onUp);
    live.addEventListener("pointercancel", onUp);

    // Tools

    const pick = (group, attr, value) => {
      root.querySelectorAll(`${group} [${attr}]`).forEach((b) => {
        b.setAttribute("aria-checked", String(b.getAttribute(attr) === value));
      });
    };
    const setTool = (t) => {
      tool = t;
      if (t !== "eraser") lastPen = t;
      root.dataset.mode = t; // not data-tool: that would match the tool buttons' closest()
      pick(".board-modes", "data-tool", t);
    };

    const undo = () => {
      const step = undoStack.pop();
      if (!step) return;
      if (step.t === "add") {
        step.ids.forEach((id) => { strokes.delete(id); gone.add(id); });
        enqueue(urls.delete, { ids: step.ids.join(",") }, {
          onReject: (status, text) => {
            (step.strokes || []).forEach((s) => { strokes.set(s.id, s); gone.delete(s.id); });
            redraw();
            say(status === 409 && text ? text : "That didn't save.");
          },
        });
      } else {
        step.strokes.forEach((s) => { strokes.set(s.id, s); gone.delete(s.id); });
        enqueue(urls.restore, { ids: step.strokes.map((s) => s.id).join(",") }, {
          onReject: (status, text) => {
            step.strokes.forEach((s) => { strokes.delete(s.id); gone.add(s.id); });
            redraw();
            say(status === 409 && text ? text : "That didn't save.");
          },
        });
      }
      redraw();
    };

    const clear = () => {
      if (!strokes.size || clearPending) return;
      const stash = [...strokes.values()];
      stash.forEach((s) => gone.add(s.id));
      strokes.clear();
      undoStack.length = 0;
      clearPending = true;
      const back = () => {
        clearPending = false;
        stash.forEach((s) => { gone.delete(s.id); if (!strokes.has(s.id)) strokes.set(s.id, s); });
        if (current && current.root === root) redraw();
      };
      // Sent when the Undo has run out: up to the newest stroke cleared.
      const url = () => {
        clearPending = false;
        restorable = true;
        let upto = 0;
        stash.forEach((s) => { upto = Math.max(upto, known.get(s.id) || rev); });
        if (current && current.root === root) updateChrome();
        return `${urls.clear}?upto=${upto}`;
      };
      redraw();
      if (window.vHub) window.vHub.later("board-clear", url, "Board cleared", back);
      else enqueue(url(), {}, {
        onReject: (status, text) => {
          back();
          say(status === 409 && text ? text : "That didn't clear.");
        },
      });
    };

    root.addEventListener("click", (e) => {
      const swatch = e.target.closest("[data-color]");
      if (swatch) {
        color = swatch.dataset.color;
        pick(".board-colors", "data-color", color);
        if (tool === "eraser") setTool(lastPen);
        return;
      }
      const t = e.target.closest("[data-tool]");
      if (t) return setTool(t.dataset.tool);
      if (e.target.closest("[data-undo]")) return undo();
      if (e.target.closest("[data-clear]")) return clear();
      if (e.target.closest("[data-restore-cleared]")) {
        restorable = false;
        updateChrome();
        enqueue(urls.restoreCleared, {}, {
          onDone: () => poll(),
          onReject: (status, text) => {
            restorable = true;
            updateChrome();
            say(status === 409 && text ? text : "That didn't come back. Try again.");
          },
        });
      }
    });

    // Other screens' changes

    let polling = false;
    const poll = async () => {
      if (polling || document.visibilityState !== "visible") return;
      polling = true;
      try {
        const resp = await fetch(`${urls.changes}?since=${rev}`, { credentials: "same-origin" });
        if (resp.status !== 200) return;
        const data = await resp.json();
        if (data.full) {
          strokes.clear();
          undoStack.length = 0;
        }
        data.deleted.forEach((id) => { strokes.delete(id); gone.delete(id); });
        data.added.forEach((s) => {
          known.set(s.id, s.r);
          if (!gone.has(s.id)) strokes.set(s.id, s);
        });
        rev = data.revision;
        restorable = data.restorable;
        redraw();
      } catch (err) {
        // Offline: the next one will catch up.
      } finally {
        polling = false;
      }
    };
    const pollTimer = setInterval(poll, POLL_MS);
    const onVisible = () => { if (document.visibilityState === "visible") poll(); };
    document.addEventListener("visibilitychange", onVisible);

    // Dark after dusk (hub.js sets data-theme): the same strokes, new colours.
    const themeWatch = new MutationObserver(() => { colors = palette(); redraw(); });
    themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const sizeWatch = window.ResizeObserver ? new ResizeObserver(fit) : null;
    if (sizeWatch) sizeWatch.observe(stage);
    else addEventListener("resize", fit);

    setTool("pen");
    fit();

    return {
      root,
      stop() {
        clearInterval(pollTimer);
        document.removeEventListener("visibilitychange", onVisible);
        themeWatch.disconnect();
        if (sizeWatch) sizeWatch.disconnect();
        else removeEventListener("resize", fit);
      },
    };
  };

  let current = null;
  const start = () => {
    const root = document.querySelector("[data-board]");
    if (current && current.root === root) return;
    if (current) { current.stop(); current = null; }
    if (root) current = createBoard(root);
  };
  document.addEventListener("htmx:afterSettle", start);
  document.addEventListener("htmx:historyRestore", start);
  start();
})();
