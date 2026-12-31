/* The daily limit for the public commute map.
 *
 * The map is a static page, so it cannot know what other visitors have asked. It asks here instead: a place anyone
 * looked up in the last two weeks is answered from a saved copy, and once DAILY_LIMIT new ones have gone to the
 * volunteer-run Transitous service in 24 hours, the answer is 429 and the page offers its saved example cities.
 *
 * Runs on Cloudflare's free plan. It keeps coordinates and stop times, never who asked. */

const UPSTREAM = "https://api.transitous.org/api/v1/one-to-all";
const AGENT = "goldblum-map/1.0 (+https://github.com/riddlejack/Goldblum)";
const KEEP_SECONDS = 14 * 86400;
const MAX_MINUTES = 75;

/* Only the one question the map asks: which stops reach this place by this time. Everything else is fixed here, so
 * this cannot be used as a general way into the service. */
export function question(url, now = Date.now()) {
  if (url.pathname !== "/api/v1/one-to-all") return null;
  const place = /^(-?\d{1,2}(?:\.\d{1,6})?),(-?\d{1,3}(?:\.\d{1,6})?)$/.exec(url.searchParams.get("one") || "");
  const time = url.searchParams.get("time") || "";
  const ahead = /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?(\.\d+)?Z$/.test(time) ? Date.parse(time) - now : NaN;
  if (!place || Math.abs(place[1]) > 85 || Math.abs(place[2]) > 180 || !(ahead > -86400e3 && ahead < 40 * 86400e3)) return null;
  return new URLSearchParams({
    one: `${Number(place[1]).toFixed(4)},${Number(place[2]).toFixed(4)}`, time, arriveBy: "true",
    maxTravelTime: String(MAX_MINUTES), maxPreTransitTime: "1200", maxPostTransitTime: "1200",
  }).toString();
}

/* The map asks about the next ordinary weekday, so the day moves on. A copy from last week answers just as well. */
export const savedName = (query) => {
  const asked = new URLSearchParams(query);
  return `stops:${asked.get("one")}:${asked.get("time").slice(11, 16)}`;
};

export default {
  async fetch(request, env, context) {
    const origin = request.headers.get("Origin") || "";
    const allowed = env.ORIGINS.split(" ").includes(origin);
    const headers = { "Access-Control-Allow-Origin": allowed ? origin : env.ORIGINS.split(" ")[0], Vary: "Origin", "Content-Type": "application/json" };
    const say = (status, error) => new Response(JSON.stringify({ error }), { status, headers });
    if (request.method !== "GET") return say(405, "method");
    if (!allowed) return say(403, "origin");
    const query = question(new URL(request.url));
    if (!query) return say(400, "question");

    const name = savedName(query);
    const saved = await env.SAVED.get(name, "stream");
    if (saved) return new Response(saved, { headers: { ...headers, "X-Saved": "1" } });

    const count = env.COUNT.get(env.COUNT.idFromName("transitous"));
    if (!await count.take(Number(env.DAILY_LIMIT))) return say(429, "daily-limit");
    let answer;
    try {
      answer = await fetch(`${env.UPSTREAM || UPSTREAM}?${query}`, { headers: { "User-Agent": AGENT, Accept: "application/json" }, signal: AbortSignal.timeout(40000) });
    } catch {
      return say(502, "no-answer");
    }
    if (!answer.ok) return say(answer.status === 429 ? 503 : 502, "no-answer");
    const [now, later] = answer.body.tee();
    context.waitUntil(new Response(later).arrayBuffer().then((body) => env.SAVED.put(name, body, { expirationTtl: KEEP_SECONDS })).catch(() => {}));
    return new Response(now, { headers });
  },
};

/* One counter for the whole world. It is asked before each request goes out, so the limit holds under a crowd. It adds
 * up the last 24 hours, not the calendar day, or a busy evening and a busy morning could reach twice the limit. */
export const counter = (Base) => class extends Base {
  async take(limit, now = Date.now()) {
    const hour = Math.floor(now / 3600e3);
    const saved = await this.ctx.storage.get("hours") || {};
    const recent = Object.fromEntries(Object.entries(saved).filter(([h]) => hour - h <= 24));
    if (Object.values(recent).reduce((sum, n) => sum + n, 0) >= limit) return false;
    await this.ctx.storage.put("hours", { ...recent, [hour]: (recent[hour] || 0) + 1 });
    return true;
  }
};
