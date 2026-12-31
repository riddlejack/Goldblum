// Opens the result pages Goldblum asks for, one tab for each site, and hands back the listings they show.
//
// It only opens the search pages below. It never clicks, types, signs in or touches a human check, and scrolls only
// Zumper, whose pages hold half their homes back until then. When a site asks
// whether you're human, its tab comes to the front and waits for you. When a site refuses, it closes the tab.

const PAGES = {
  zillow: /^https:\/\/www\.zillow\.com\/[a-z0-9-]+\/rentals\/(?:\d+_p\/)?(?:\?searchQueryState=[\w%.~-]+)?$/,
  realtor: /^https:\/\/www\.realtor\.com\/apartments\/[A-Za-z-]+_[A-Z]{2}(?:\/[\w-]+)*$/,
  redfin: /^https:\/\/www\.redfin\.com\/city\/\d+\/[A-Z]{2}\/[\w-]+\/apartments-for-rent(?:\/[\w=,.-]+)*$/,
  rentcafe: /^https:\/\/www\.rentcafe\.com\/[a-z0-9-]*apartments-for-rent\/[a-z0-9-]+\/(?:[a-z0-9-]+\/)*(?:\?[\w=&-]*)?$/,
  zumper: /^https:\/\/www\.zumper\.com\/apartments-for-rent\/[a-z0-9-]+(?:\/[a-z0-9-]+)*(?:\?[\w=&-]*)?$/,
};
const PACE = 3000;              // after each page has loaded, before it is read
const LOOK_AGAIN = 2000;        // while a check waits for you
const LONGEST_WAIT = 15 * 60e3;
const MOST_LOOKS = 6;           // at a page that is still fetching its other half
const MOST_CHECKS = 3;          // a site that keeps asking is saying no

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "goldblum" || !/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(port.sender.origin || "")) { port.disconnect(); return; }
  const home = port.sender.tab;
  const tabs = new Map();       // site: its tab
  const checks = new Map();     // site: how often it has asked
  const skipped = new Set();
  let open = true;
  let front = Promise.resolve(); // one site at a time may ask for you

  const close = (site) => {
    if (tabs.has(site)) chrome.tabs.remove(tabs.get(site)).catch(() => {});
    tabs.delete(site);
  };
  const live = (site) => open && !skipped.has(site);
  const look = async (site) => {
    // Zumper keeps half of each page in its own data, which only a script in the page's world can see.
    const [answer] = await chrome.scripting.executeScript({ target: { tabId: tabs.get(site) }, files: ["site_reader.js"], world: site === "zumper" ? "MAIN" : "ISOLATED" });
    return answer.result || { check: false, homes: [] };
  };
  const load = async (site, url) => {
    if (tabs.has(site)) await chrome.tabs.update(tabs.get(site), { url });
    else tabs.set(site, (await chrome.tabs.create({ url, active: false, windowId: home.windowId, index: home.index + 1 })).id);
    await sleep(500);
    for (let waited = 0; live(site) && waited < 25000 && (await chrome.tabs.get(tabs.get(site))).status !== "complete"; waited += 250) await sleep(250);
    await sleep(PACE);
  };

  // Brings the site's tab to the front and looks again until the check is gone. It does nothing to the check itself.
  const waitForPerson = (site) => {
    const turn = front.then(async () => {
      if (!live(site)) return { check: true };
      port.postMessage({ type: "waiting", site });
      await chrome.tabs.update(tabs.get(site), { active: true });
      await chrome.windows.update(home.windowId, { focused: true });
      let page = { check: true };
      for (const until = Date.now() + LONGEST_WAIT; page.check && live(site) && Date.now() < until;) {
        await sleep(LOOK_AGAIN);
        port.postMessage({ type: "still-waiting", site });
        page = await look(site).catch(() => ({ check: true })); // between two pages there is nothing to read
        if (page.check) await chrome.tabs.get(tabs.get(site)); // fails once you close the tab
      }
      await chrome.tabs.update(home.id, { active: true }).catch(() => {});
      return page;
    });
    front = turn.catch(() => {});
    return turn;
  };

  const read = async (site, url) => {
    if (!PAGES[site] || !PAGES[site].test(url)) return { problem: "That address is not a search page Goldblum may open" };
    await load(site, url);
    let page = await look(site);
    while (page.check && live(site)) {
      checks.set(site, (checks.get(site) || 0) + 1);
      if (checks.get(site) > MOST_CHECKS) return { keeps_asking: true };
      page = await waitForPerson(site);
      if (page.check) return { unanswered: true };
      if (page.refused || !live(site)) break;
      await load(site, url); // an answered check can land on another page
      page = await look(site);
    }
    for (let n = 1; page.short && live(site) && n < MOST_LOOKS; n += 1) {
      await sleep(LOOK_AGAIN);
      page = await look(site);
    }
    return page;
  };

  port.onDisconnect.addListener(() => { open = false; [...tabs.keys()].forEach(close); });
  port.onMessage.addListener(async ({ type, site, url }) => {
    if (type === "update") chrome.runtime.reload(); // Goldblum put newer files in the folder; this makes Chrome read them
    if (type === "finish") close(site);
    if (type === "skip") { skipped.add(site); close(site); }
    if (type === "show" && tabs.has(site)) chrome.tabs.update(tabs.get(site), { active: true }).catch(() => {});
    if (type !== "read") return;
    let page;
    try {
      page = await read(site, url);
    } catch {
      const there = tabs.has(site) && await chrome.tabs.get(tabs.get(site)).catch(() => null);
      page = there ? { problem: "The site opened a page Goldblum can’t read" } : { closed: true };
      if (!there) tabs.delete(site);
    }
    if (skipped.has(site)) page = { skipped: true };
    if (!open) return;
    if (!page.homes || page.refused) close(site);
    port.postMessage({ type: "page", site, url, page });
  });
});

// So a Goldblum page that was already open works without a reload.
chrome.runtime.onInstalled.addListener(async () => {
  for (const tab of await chrome.tabs.query({ url: ["http://127.0.0.1/*", "http://localhost/*"] })) {
    chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["bridge.js"] }).catch(() => {});
  }
});
