// Trial only: three looks of the same app, switched at the bottom left.
(() => {
  const LOOKS = [["city", "The whole city"], ["sheet", "Contact sheet"], ["times", "Timetable"]];
  const asked = new URLSearchParams(location.search).get("look");
  let look = asked;
  try { look = look || localStorage.getItem("goldblum-look-2"); } catch { /* private window */ }
  if (!LOOKS.some(([id]) => id === look)) look = "city";
  try { localStorage.setItem("goldblum-look-2", look); } catch { /* private window */ }
  document.documentElement.dataset.look = look;
  addEventListener("DOMContentLoaded", () => {
    const bar = document.createElement("nav");
    bar.className = "look-switch";
    bar.setAttribute("aria-label", "Look");
    LOOKS.forEach(([id, name]) => {
      const a = document.createElement("a");
      a.textContent = name;
      a.href = `?look=${id}${location.hash}`;
      a.addEventListener("click", () => { a.href = `?look=${id}${location.hash}`; });
      if (id === look) a.setAttribute("aria-current", "true");
      bar.append(a);
    });
    document.body.append(bar);
  });
})();
