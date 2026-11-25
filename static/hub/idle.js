// The idle screen: a photo every N seconds, a clock, and any touch goes home.
(() => {
  const screen = document.querySelector(".idle-screen");
  if (!screen) return;
  const home = () => (location.href = screen.dataset.home);
  addEventListener("pointerdown", home);
  addEventListener("keydown", home);

  const clock = document.querySelector("[data-clock]");
  const date = document.querySelector("[data-date]");
  const tick = () => {
    const now = new Date();
    clock.textContent = now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }).replace(/\s?[AP]M$/i, "");
    date.textContent = now.toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
  };
  tick();
  setInterval(tick, 10_000);

  // Reload now and then for new photos, the night switch and Next up.
  setTimeout(() => location.reload(), 10 * 60 * 1000);

  const slides = [...document.querySelectorAll("[data-slides] img")];
  if (slides.length < 2) return;
  const interval = (Number(screen.dataset.interval) || 15) * 1000;
  let current = 0;
  const load = (img) => {
    if (!img.getAttribute("src")) img.src = img.dataset.src;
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
