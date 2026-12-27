/* The page sent to roommates. Everything readable is already in the HTML; this adds liking.
 *
 * As a plain file or on any web host, likes stay with the person and "Copy my picks" makes a message to send back.
 * As a Claude artifact whose owner declared `db` and `user`, the likes of people allowed to save show up for everyone. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const { city, likes: given } = JSON.parse($("data").textContent);
  const cards = [...document.querySelectorAll(".card")];
  if (!cards.length) return;

  const KEY = `goldblum-picks-${city}`;
  const mine = { name: "", likes: [] };
  try { Object.assign(mine, JSON.parse(localStorage.getItem(KEY) || "{}")); } catch { /* storage is off here; likes last until the page closes */ }
  const keep = () => { try { localStorage.setItem(KEY, JSON.stringify(mine)); } catch { /* as above */ } };

  let live = null; // {save, id} once this person's likes are saved for everyone
  let others = []; // [{id, name, likes}] that other people saved
  let only = "all";

  const same = (a, b) => a.trim().toLowerCase() === b.trim().toLowerCase();
  const fansOf = (code) => {
    const now = others.filter((o) => !live || o.id !== live.id);
    const names = now.filter((o) => o.likes.includes(code)).map((o) => o.name || "Someone");
    // What someone saved here replaces what they once sent in a message.
    const known = [...now.map((o) => o.name), mine.name].filter(Boolean);
    (given[code] || []).forEach((name) => { if (!known.some((k) => same(k, name))) names.push(name); });
    if (mine.likes.includes(code)) names.unshift("you");
    return names;
  };
  function draw() {
    let shown = 0;
    cards.forEach((card) => {
      const { code, name } = card.dataset;
      const on = mine.likes.includes(code);
      const fans = fansOf(code);
      const like = card.querySelector(".like");
      like.hidden = false;
      like.textContent = on ? "Liked" : "Like";
      like.setAttribute("aria-pressed", String(on));
      like.setAttribute("aria-label", `${on ? "Stop liking" : "Like"} ${name}`);
      card.classList.toggle("is-mine", on);
      card.querySelector(".fans").textContent = fans.length ? `Liked by ${fans.join(", ")}` : "";
      card.hidden = only === "liked" && !fans.length;
      shown += !card.hidden;
    });
    $("none-liked").hidden = shown > 0;
    const count = cards.filter((c) => mine.likes.includes(c.dataset.code)).length;
    $("say").textContent = !count ? "Tap Like on the ones you’d live in."
      : live ? `You like ${count}. Saved for everyone.`
      : `You like ${count}. Copy them and send them back.`;
    $("copy").hidden = !count;
  }

  let queue = Promise.resolve();
  function changed() {
    keep();
    draw();
    if (!live) return;
    const doc = { name: mine.name.trim(), likes: [...mine.likes] };
    queue = queue.then(() => live && live.save(doc)).catch(() => { live = null; draw(); }); // not allowed to save: back to copying
  }
  document.addEventListener("click", (e) => {
    const like = e.target.closest(".like");
    const show = e.target.closest("[data-show]");
    if (like) {
      const { code } = like.closest(".card").dataset;
      mine.likes = mine.likes.includes(code) ? mine.likes.filter((c) => c !== code) : [...mine.likes, code];
      changed();
    } else if (show) {
      only = show.dataset.show;
      document.querySelectorAll("[data-show]").forEach((b) => b.setAttribute("aria-pressed", String(b === show)));
      draw();
    }
  });
  $("name").value = mine.name;
  $("name").addEventListener("change", () => {
    const before = mine.name;
    mine.name = $("name").value;
    // Someone who sent picks last time starts from those, since what they send next replaces them.
    if (!before) cards.forEach(({ dataset: { code } }) => { if (!mine.likes.includes(code) && (given[code] || []).some((n) => same(n, mine.name))) mine.likes.push(code); });
    changed();
  });

  $("copy").addEventListener("click", async () => {
    mine.name = $("name").value.trim();
    if (!mine.name) { $("say").textContent = "Add your name first, so they know whose picks these are."; $("name").focus(); return; }
    keep();
    const lines = cards.filter((c) => mine.likes.includes(c.dataset.code)).map((c) => `- ${c.dataset.name}, ${c.dataset.price} [${c.dataset.code}]`);
    const text = `${mine.name}'s picks\n${lines.join("\n")}`;
    try {
      await navigator.clipboard.writeText(text);
    } catch { // some pages may not touch the clipboard directly
      const box = Object.assign(document.createElement("textarea"), { value: text });
      document.body.append(box);
      box.select();
      const ok = document.execCommand("copy");
      box.remove();
      if (!ok) { // so show the message for them to copy by hand
        const byHand = $("text");
        byHand.value = text;
        byHand.hidden = false;
        byHand.select();
        $("say").textContent = "Copy this and send it back.";
        return;
      }
    }
    $("say").textContent = "Copied. Paste it in your group chat.";
  });

  async function connect() {
    if (!window.claude || !window.claude.use) return;
    const [db, user] = await Promise.all([window.claude.use("db"), window.claude.use("user")]);
    if (!db) return;
    const id = user ? await user.id() : null;
    let first = true;
    db.collection("picks").onSnapshot((snap) => {
      others = snap.docs.map((d) => ({ id: d.id, ...d.data() }))
        .map((d) => ({ id: d.id, name: String(d.name || "").slice(0, 40), likes: Array.isArray(d.likes) ? d.likes : [] }));
      const saved = first && !snap.metadata?.fromCache && others.find((o) => o.id === id);
      if (saved && !mine.likes.length) { mine.likes = saved.likes; mine.name = mine.name || saved.name; $("name").value = mine.name; }
      if (!snap.metadata?.fromCache) first = false;
      draw();
    }, () => {});
    if (id && (await user.can("data.write")) !== false) {
      live = { id, save: (doc) => db.doc(`picks/${id}`).set(doc) };
      draw();
    }
  }

  $("bar").hidden = $("show").hidden = false;
  draw();
  connect().catch(() => {});
})();
