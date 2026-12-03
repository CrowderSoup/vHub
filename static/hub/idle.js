// The idle screen: a photo every N seconds, a clock, and any touch goes home.
(() => {
  const screen = document.querySelector(".idle-screen");
  if (!screen) return;
  const home = () => (location.href = screen.dataset.home);

  // Night: the shell (vHub's Android app) turns the backlight right down;
  // a touch goes home, where hub.js turns it back up. Day: the system level.
  const shell = window.vHubShell;
  if (shell && shell.setBrightness) shell.setBrightness(screen.dataset.night === "1" ? 0.01 : -1);
  addEventListener("pointerdown", home);
  addEventListener("keydown", home);

  // The household's time zone, not the device's: a screen left on UTC still shows local time.
  const TZ = screen.dataset.tz || undefined;
  const clock = document.querySelector("[data-clock]");
  const date = document.querySelector("[data-date]");
  const tick = () => {
    const now = new Date();
    clock.textContent = now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZone: TZ }).replace(/\s?[AP]M$/i, "");
    date.textContent = now.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric", timeZone: TZ });
  };
  tick();
  setInterval(tick, 10_000);

  // Reload now and then for new photos, the night switch and Next up.
  setTimeout(() => location.reload(), 10 * 60 * 1000);

  // Photos, and the board (a div) when it was drawn on lately.
  const slides = [...document.querySelectorAll("[data-slides] > *")];
  if (slides.length < 2) return;
  const interval = (Number(screen.dataset.interval) || 15) * 1000;
  let current = 0;
  const load = (img) => {
    if (img.dataset.src && !img.getAttribute("src")) img.src = img.dataset.src;
  };
  load(slides[1]);
  setInterval(() => {
    const next = (current + 1) % slides.length;
    load(slides[next]);
    slides[current].classList.remove("is-on");
    slides[next].classList.add("is-on");
    current = next;
    // Fetch the one after, so it's decoded before its turn.
    load(slides[(next + 1) % slides.length]);
  }, interval);
})();
