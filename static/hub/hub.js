// The kitchen screen: clock, idle timer, chore taps with Undo, and keeping
// the refresh from undoing what's on screen.
//
// Runs once per full page load. Moving between the hub's screens is boosted
// (hx-boost in _hub_base.html): htmx swaps the body and this keeps running,
// so it looks the page's elements up each time rather than holding on to them.
(() => {
  const hubEl = () => document.querySelector(".hub");
  const first = hubEl();
  if (!first) return;
  const undoSeconds = Number(first.dataset.undoSeconds) || 10;
  const csrf = first.dataset.csrf;
  const data = (name, fallback) => {
    const hub = hubEl();
    return (hub && hub.dataset[name]) || fallback;
  };

  // Back to normal brightness (the idle screen dims it at night).
  if (window.vHubShell && window.vHubShell.setBrightness) window.vHubShell.setBrightness(-1);

  // Clock
  // The household's time zone, not the device's: a screen left on UTC still shows local time.
  const tick = () => {
    const TZ = data("tz", undefined);
    const clock = document.querySelector("[data-clock]");
    const date = document.querySelector("[data-date]");
    const now = new Date();
    if (clock) clock.textContent = now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZone: TZ }).replace(/\s?[AP]M$/i, "");
    if (date) date.textContent = now.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric", timeZone: TZ });
  };
  tick();
  setInterval(tick, 10_000);

  // Light by day, dark from the end of dusk to dawn (apps/hub/daylight.py
  // sends today's and tomorrow's daylight as [start, end] in ms).
  const applyTheme = () => {
    let lightSpans = [];
    try { lightSpans = JSON.parse(data("light", "[]")); } catch (e) { lightSpans = []; }
    if (!lightSpans.length) return;
    const now = Date.now();
    const light = lightSpans.some(([a, b]) => a <= now && now < b);
    document.documentElement.dataset.theme = light ? "light" : "dark";
  };
  applyTheme();
  setInterval(applyTheme, 60_000);

  // Idle: no touch for idleAfter seconds goes to the slideshow.
  let idleTimer;
  const resetIdle = () => {
    clearTimeout(idleTimer);
    const idleAfter = Number(data("idleAfter", 0)) || 300;
    idleTimer = setTimeout(() => {
      if (pending.size === 0) location.href = data("idleUrl", "/hub/idle/");
      else resetIdle();
    }, idleAfter * 1000);
  };
  ["pointerdown", "keydown", "scroll"].forEach((e) => addEventListener(e, resetIdle, { passive: true }));

  // Chores: a tap shows the chore done straight away, with Undo. Only when
  // Undo has run out does it reach vTodo, because completing a recurring
  // chore makes next week's copy and can't be cleanly taken back. A tap
  // stays pending across moving to another screen and back.
  // The Board's Clear (static/hub/board.js) waits out the same Undo, through
  // window.vHub.later: its entries have a label and their own undo.
  const pending = new Map(); // chore id (or a later() key) -> { url, timer, label?, undo? }
  const toast = () => document.querySelector("[data-toast]");
  let toastTimer;

  const send = (url) => {
    const body = new FormData();
    body.append("csrfmiddlewaretoken", csrf);
    return fetch(url, { method: "POST", body, credentials: "same-origin", headers: { "X-CSRFToken": csrf } });
  };

  // A later() entry's url can be a function, worked out when it's sent.
  const urlOf = (entry) => (typeof entry.url === "function" ? entry.url() : entry.url);

  const commit = async (id) => {
    const entry = pending.get(id);
    if (!entry) return;
    pending.delete(id);
    updateToast();
    try {
      const resp = await send(urlOf(entry));
      if (!resp.ok) throw new Error(resp.status);
    } catch (err) {
      if (entry.undo) {
        entry.undo();
        showMessage("That didn't save. Try again.");
        return;
      }
      const card = document.querySelector(`[data-chore="${id}"]`);
      if (card) {
        card.classList.remove("is-done");
        card.disabled = false;
      }
      showMessage("That didn't save. Tap it again.");
    }
  };

  const updateToast = () => {
    const t = toast();
    if (!t) return;
    clearTimeout(toastTimer);
    if (pending.size === 0) {
      t.hidden = true;
      return;
    }
    const entries = [...pending.values()];
    const chores = entries.filter((e) => !e.label).length;
    const parts = entries.filter((e) => e.label).map((e) => e.label);
    if (chores) parts.unshift(chores === 1 ? "Done!" : `${chores} done!`);
    t.querySelector("[data-toast-text]").textContent = parts.join(" · ");
    t.querySelector("[data-toast-undo]").hidden = false;
    t.hidden = false;
  };

  const showMessage = (text) => {
    const t = toast();
    if (!t) return;
    t.querySelector("[data-toast-text]").textContent = text;
    t.querySelector("[data-toast-undo]").hidden = true;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (t.hidden = true), 4000);
  };

  const celebrateIfDone = () => {
    const day = document.querySelector("[data-day]");
    if (!day) return;
    const cards = day.querySelectorAll(".chore");
    const done = day.querySelectorAll(".chore.is-done");
    const party = day.querySelector("[data-celebrate]");
    if (party) party.hidden = !(cards.length && cards.length === done.length);
  };

  // New content on screen (another screen, or a refresh): taps still waiting
  // out their Undo show as done, and the clock and theme catch up at once.
  const afterSwap = () => {
    for (const id of pending.keys()) {
      const c = document.querySelector(`[data-chore="${id}"]`);
      if (c) c.classList.add("is-done");
    }
    tick();
    applyTheme();
    updateToast();
    celebrateIfDone();
  };

  document.addEventListener("click", (e) => {
    const card = e.target.closest("[data-chore]");
    if (card && !card.classList.contains("is-done")) {
      const id = card.dataset.chore;
      card.classList.add("is-done");
      const timer = setTimeout(() => commit(id), undoSeconds * 1000);
      pending.set(id, { url: card.dataset.url, timer });
      updateToast();
      celebrateIfDone();
      return;
    }
    if (e.target.closest("[data-toast-undo]")) {
      // Undo takes back every tap still waiting.
      for (const [id, entry] of pending) {
        clearTimeout(entry.timer);
        if (entry.undo) { entry.undo(); continue; }
        const c = document.querySelector(`[data-chore="${id}"]`);
        if (c) c.classList.remove("is-done");
      }
      pending.clear();
      updateToast();
      celebrateIfDone();
    }
  });

  // For board.js: something done now on screen, sent once its Undo has run
  // out (to `url`, a POST), or taken back with the toast's Undo.
  window.vHub = {
    csrf,
    message: (text) => showMessage(text),
    later(key, url, label, undo) {
      const old = pending.get(key);
      if (old) clearTimeout(old.timer);
      const timer = setTimeout(() => commit(key), undoSeconds * 1000);
      pending.set(key, { url, timer, label, undo });
      updateToast();
    },
    // Takes one back, as its Undo would.
    cancel(key) {
      const entry = pending.get(key);
      if (!entry) return;
      clearTimeout(entry.timer);
      pending.delete(key);
      if (entry.undo) entry.undo();
      updateToast();
    },
  };

  // Leaving the page (or the WebView reloading) sends what's waiting now
  // rather than losing it.
  addEventListener("pagehide", () => {
    for (const [, entry] of pending) {
      clearTimeout(entry.timer);
      const body = new FormData();
      body.append("csrfmiddlewaretoken", csrf);
      navigator.sendBeacon(urlOf(entry), body);
    }
    pending.clear();
  });

  // Refreshing #main: when the server says the hub changed (live updates
  // over SSE), and every 5 minutes as a fallback. Either waits while a tap
  // is pending or someone is typing, and runs once they're done.
  let refreshWanted = false;
  // The Board keeps itself up to date (board.js); a refresh would wipe it.
  const busy = () =>
    pending.size > 0 || data("screen", "") === "board" ||
    (document.activeElement && document.activeElement.matches("input, textarea"));
  const refresh = () => {
    if (busy()) { refreshWanted = true; return; }
    refreshWanted = false;
    const main = document.getElementById("main");
    if (main && window.htmx) htmx.trigger(main, "refresh");
  };
  setInterval(() => { if (refreshWanted) refresh(); }, 2000);
  document.addEventListener("htmx:beforeRequest", (e) => {
    if (!e.detail.elt.hasAttribute("data-refresh")) return;
    if (busy()) { refreshWanted = true; e.preventDefault(); }
  });
  if (window.EventSource && first.dataset.events) {
    const events = new EventSource(first.dataset.events);
    events.addEventListener("changed", refresh);
  }
  document.addEventListener("htmx:afterSettle", afterSwap);
  // Back/forward: htmx puts the page back (historyCacheSize is 0, so it
  // fetches it again) without a swap event of its own.
  document.addEventListener("htmx:historyRestore", afterSwap);

  resetIdle();
})();
