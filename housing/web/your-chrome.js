/* Reading Zillow and the others in the Chrome the person already uses. The extension opens the tabs; this page asks it
 * for one address at a time, hands what it read to Goldblum, and shows where each site has got to. */
window.GoldblumChrome = (() => {
  "use strict";
  const installed = () => document.documentElement.dataset.goldblumChrome || "";
  const send = (message) => window.postMessage({ to: "goldblum-extension", ...message }, location.origin);
  const BEAT = 10e3;

  /* Read every site that is on, then tell the search it can go on. changed(rows) runs whenever a row does. */
  function read({ api, post, changed }) {
    const rows = [];
    let over = false;
    let lastBeat = 0;
    let lost = 0;
    const row = (site) => rows.find((r) => r.site === site);
    const show = () => changed(rows, over);
    const ask = (r) => { r.state = "reading"; send({ type: "read", site: r.site, url: r.url }); };

    const finish = async () => {
      if (over || rows.some((r) => r.state !== "done")) return;
      over = true;
      stop();
      show();
      await post("/api/your-chrome/beat", { finished: true }).catch(() => {}); // the search may have ended first
    };

    const hear = async (event) => {
      if (event.source !== window || !event.data || event.data.from !== "goldblum-extension") return;
      const { type, site, url, page } = event.data;
      const r = row(site);
      if (type === "waiting" && r) { r.state = "waiting"; show(); }
      if (type === "still-waiting" && Date.now() - lastBeat > BEAT) {
        lastBeat = Date.now();
        post("/api/your-chrome/beat", {}).catch(() => {});
      }
      if (type === "gone") {
        lost += 1;
        const left = rows.filter((x) => x.state !== "done");
        if (lost === 1) left.forEach(ask); // Chrome may have put the extension to sleep
        else left.forEach((x) => { x.state = "done"; x.message = "The extension stopped answering"; });
        show();
        finish();
      }
      if (type !== "page" || !r || url !== r.url) return;
      try {
        Object.assign(r, await post("/api/your-chrome/page", { site, url, page }));
      } catch (error) { Object.assign(r, { url: null, message: error.message }); }
      if (over) return;
      if (r.url && r.status === "running") ask(r);
      else { r.state = "done"; send({ type: "finish", site }); }
      show();
      finish();
    };

    function stop() {
      window.removeEventListener("message", hear);
      send({ type: "stop" });
    }

    window.addEventListener("message", hear);
    api("/api/your-chrome").then((plan) => {
      if (over) return;
      rows.push(...plan.sites.filter((s) => s.on).map((s) => ({ ...s, state: "done" })));
      rows.filter((r) => r.url && ["ready", "running"].includes(r.status)).forEach(ask);
      show();
      finish();
    }).catch(() => { over = true; stop(); });

    return {
      stop() { if (!over) { over = true; stop(); show(); } },
      show: (site) => send({ type: "show", site }),
      skip: (site) => send({ type: "skip", site }),
    };
  }

  /* Ask the extension to load the newer files in its folder, then load this page again so it finds the new one. Extensions
   * before 1.2 don't know how, so the answer is whether it was asked at all. */
  function update(version) {
    const tried = `goldblum-update-${version}`;
    if (parseFloat(installed()) < 1.2 || sessionStorage.getItem(tried)) return false;
    sessionStorage.setItem(tried, "1");
    send({ type: "update" });
    setTimeout(() => location.reload(), 1500);
    return true;
  }

  return { installed, read, update };
})();
