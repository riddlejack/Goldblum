// Two trial looks beside the one Goldblum has, to switch between while choosing. Not part of the app.
(() => {
  const LOOKS = [["now", "Now"], ["flat", "The flat"], ["building", "The building"]];
  const read = () => { try { return localStorage.getItem("goldblum-look"); } catch { return null; } };
  const asked = new URLSearchParams(location.search).get("look");
  let look = LOOKS.some(([id]) => id === asked) ? asked : read() || "now";
  const sheet = document.createElement("link");
  sheet.rel = "stylesheet";
  document.head.append(sheet);
  const wear = (id) => {
    look = id;
    try { localStorage.setItem("goldblum-look", id); } catch { /* private window */ }
    document.documentElement.dataset.look = id;
    if (id === "now") sheet.removeAttribute("href"); else sheet.href = `/looks/${id}.css`;
    document.querySelectorAll(".look-pick button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.id === id)));
    setTimeout(() => window.dispatchEvent(new Event("resize")), 250); // the map measures itself again
  };
  wear(look);

  // The building's shades: each window's goes up once, the first time its photo is seen
  const up = new Set();
  const seen = new IntersectionObserver((rows) => rows.forEach(({ isIntersecting, target }, i) => {
    if (!isIntersecting) return;
    seen.unobserve(target);
    const card = target.closest(".home");
    if (card) up.add(card.dataset.listing);
    const raise = () => setTimeout(() => target.classList.add("is-up"), 90 * (i % 9));
    const img = target.querySelector("img");
    if (!img || img.complete) raise(); else { img.addEventListener("load", raise, { once: true }); img.addEventListener("error", raise, { once: true }); }
  }), { threshold: 0.2 });
  const watch = () => document.querySelectorAll(".home > .photo:not(.is-seen)").forEach((box) => {
    box.classList.add("is-seen");
    const card = box.closest(".home");
    if (up.has(card.dataset.listing)) box.classList.add("is-up", "was-up"); else seen.observe(box);
  });

  document.addEventListener("DOMContentLoaded", () => {
    const pick = document.createElement("div");
    pick.className = "look-pick";
    pick.setAttribute("role", "group");
    pick.setAttribute("aria-label", "Look");
    LOOKS.forEach(([id, name]) => {
      const b = document.createElement("button");
      b.type = "button";
      b.dataset.id = id;
      b.textContent = name;
      b.addEventListener("click", () => wear(id));
      pick.append(b);
    });
    const css = document.createElement("style");
    css.textContent = `.look-pick{position:fixed;z-index:2000;left:16px;bottom:16px;display:flex;gap:2px;padding:4px;border-radius:9px;background:#14181f;box-shadow:0 4px 16px #0006;font:600 13px/1 system-ui,sans-serif}
      @media (max-width:720px){.look-pick{bottom:64px}}
      .look-pick button{padding:9px 12px;border:0;border-radius:6px;background:none;color:#c9ced6;cursor:pointer}.look-pick button[aria-pressed=true]{background:#fff;color:#14181f}`;
    document.head.append(css);
    document.body.append(pick);
    wear(look);
    watch();
    new MutationObserver(watch).observe(document.querySelector("main"), { childList: true, subtree: true });
  });
})();
