// Runs in the Goldblum page and passes its requests to the extension. It ignores every other page on this computer.
(() => {
  if (!document.querySelector('meta[name="application-name"][content="Goldblum"]') || document.documentElement.dataset.goldblumChrome) return;
  let port = null;
  const tell = (message) => window.postMessage({ from: "goldblum-extension", ...message }, location.origin);
  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data || event.data.to !== "goldblum-extension") return;
    const { type, site, url } = event.data;
    if (type === "stop") {
      if (port) port.disconnect();
      port = null;
      return;
    }
    try {
      if (!port) {
        const own = port = chrome.runtime.connect({ name: "goldblum" });
        own.onMessage.addListener(tell);
        own.onDisconnect.addListener(() => { if (port === own) { port = null; tell({ type: "gone" }); } });
      }
      port.postMessage({ type, site, url });
    } catch { // The extension was removed or updated while this page was open.
      port = null;
      tell({ type: "gone" });
    }
  });
  document.documentElement.dataset.goldblumChrome = chrome.runtime.getManifest().version;
  tell({ type: "ready" });
})();
