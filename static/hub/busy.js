// Every page: show that a tap was heard while the server answers. The thing
// tapped (a link, a button, a tile) gets .is-busy, which hub.css turns into a
// spinner after a moment, and a thin bar runs along the top of the screen.
// Background work (the hub's refresh, a chore's delayed save) shows nothing.
(() => {
  const bar = document.createElement("div");
  bar.className = "busy-bar";
  bar.setAttribute("aria-hidden", "true");
  let busyEls = [];
  // What gets a spinner (hub.css); anything else tapped (a text link) fades.
  const SPIN = "button, .button, .chip, .tabs a, .hub-back, .hub-menu, .week-step, .tile, .list-card, .agenda-link";

  const start = (el) => {
    if (!bar.isConnected) document.body.appendChild(bar);
    bar.classList.add("is-on");
    if (el && !busyEls.includes(el)) {
      el.classList.add("is-busy");
      if (el.matches(SPIN)) el.classList.add("busy-spin");
      el.setAttribute("aria-busy", "true");
      busyEls.push(el);
    }
  };
  const stop = () => {
    bar.classList.remove("is-on");
    busyEls.forEach((el) => {
      el.classList.remove("is-busy", "busy-spin");
      el.removeAttribute("aria-busy");
    });
    busyEls = [];
  };

  // The button that sent a form, or its first submit button.
  const submitterOf = (form, evt) =>
    (evt && evt.submitter) || form.querySelector("button:not([type=button]), [type=submit]") || form;

  // htmx requests (boosted links on the kitchen screen, the Add form, chips).
  document.addEventListener("htmx:beforeRequest", (e) => {
    const elt = e.detail.elt;
    if (elt.hasAttribute("data-refresh")) return;
    const trigger = e.detail.requestConfig && e.detail.requestConfig.triggeringEvent;
    start(elt.tagName === "FORM" ? submitterOf(elt, trigger) : elt);
  });
  // Swapped or failed: either way the wait is over.
  document.addEventListener("htmx:afterRequest", (e) => {
    if (!e.detail.elt.hasAttribute("data-refresh")) stop();
  });
  document.addEventListener("htmx:historyRestore", stop);

  // Ordinary navigation (the phone pages): a link or a form that loads a new page.
  document.addEventListener("click", (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest("a[href]");
    if (!a || a.target || a.hasAttribute("download")) return;
    const boost = a.closest("[hx-boost]");
    if (boost && boost.getAttribute("hx-boost") === "true") return; // htmx's, above
    const url = new URL(a.href, location.href);
    if (url.origin !== location.origin) return;
    if (url.pathname === location.pathname && url.search === location.search && url.hash) return; // in-page jump
    start(a);
  });
  document.addEventListener("submit", (e) => {
    // After the form's own onsubmit (a "Remove …?" confirm that was cancelled
    // has prevented it). htmx forms are covered by htmx:beforeRequest.
    if (e.defaultPrevented) return;
    const form = e.target;
    if (form.hasAttribute("hx-post") || form.hasAttribute("hx-get")) return;
    start(submitterOf(form, e));
  });
  // Back from the bfcache: the page is as it was left, spinners and all.
  addEventListener("pageshow", (e) => { if (e.persisted) stop(); });
})();
