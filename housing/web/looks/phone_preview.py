"""A light, look-only copy of the Goldblum page for a phone. It sits in front of the full app and never starts a search.

    python3 phone_preview.py --app http://127.0.0.1:8900 --port 8901 --name HOST:PORT --photos DOMAIN...

The full page loads every listing in the city, over 100 MB. This one passes on the homes that fit, might fit or are not
timed yet, the ruled-out ones that came closest, and only a position and a count for the rest.
"""
import argparse
import gzip
import json
import threading
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

CLOSEST = 1200
SAVES = ("/api/annotation", "/api/pipeline")  # Save, "Not for us" and notes go through to the real list
PRETEND = ("/api/config", "/api/weights")  # limits moved on the phone change the page, never the saved search
SAY_NO = "This is a preview for your phone, so searching and settings are off here. Use Goldblum on your Mac for that."

PATCHES = {
    "/app.js": [
        ("listings: payload.listings || [],", "listings: payload.listings || [], rest: payload.rest || { n: 0, copies: 0, why: {}, at: [] },"),
        ("[scored.length, `listings ", "[scored.length + state.rest.n, `listings "),
        ("> scored.length;", "> scored.length + state.rest.n;"),
        ('[count((x) => !x.eligible), "ruled out"]', '[count((x) => !x.eligible) + state.rest.n, "ruled out"]'),
        ("const copies = state.listings.length - scored.length;", "const copies = state.listings.length - scored.length + state.rest.copies;"),
        ("[words, out.filter((x) => x.excluded.includes(f)).length]", "[words, out.filter((x) => x.excluded.includes(f)).length + (state.rest.why[f] || 0)]"),
        ("`See all ${out.length.toLocaleString()} that were ruled out`", "`See the ${out.length.toLocaleString()} that came closest`"),
        ("`All ${missed.length.toLocaleString()} that were ruled out`", "`The ${missed.length.toLocaleString()} that came closest`"),
        ("`See all ${missed.length.toLocaleString()} ruled out`", "`See the ${missed.length.toLocaleString()} that came closest`"),
        ("      homes.forEach((x) => {\n        if (!test(x)) return;",
         "      (test({ eligible: false }) ? homes.concat((state.rest ? state.rest.at : []).map(([lat, lon]) => ({ eligible: false, listing: { lat, lon } }))) : homes).forEach((x) => {\n        if (!test(x)) return;"),
    ],
    "/looks/look.js": [("", "\ntry { localStorage.setItem('goldblum-map', '1'); } catch { /* private browsing */ }\n")],
    "/style.css": [("", "\n#top-refresh-btn, #new-search-btn, #locate-listings-btn, #recheck-btn, #edit-search-btn, #route-btn, #run-collect-btn, #import-btn, #save-config-btn, #add-person-btn, #map-tools { display: none !important; }\n")],
}


class Light:
    """The state of the full app, cut down once and kept until it is asked to be read again."""

    def __init__(self, app):
        self.app, self.lock, self.value, self.at = app, threading.Lock(), None, 0

    def ask(self, method, path, body=None):
        link = HTTPConnection(self.app.hostname, self.app.port, timeout=180)
        try:
            link.request(method, path, body, {"Content-Type": "application/json"} if body is not None else {})
            answer = link.getresponse()
            return answer.status, answer.getheader("Content-Type"), answer.read()
        finally:
            link.close()

    def state(self):
        with self.lock:
            if self.value is None:
                status, _, data = self.ask("GET", "/api/state")
                if status != 200:
                    raise RuntimeError("The full page did not answer")
                self.value = cut(json.loads(data))
            return json.dumps(self.value, separators=(",", ":")).encode()

    def mark(self, ident, marks):
        with self.lock:
            for row in self.value["listings"] if self.value else ():
                if str(row["id"]) == str(ident):
                    row.update(annotation=marks["annotation"], pipeline=marks["pipeline"])


def cut(full):
    rows = {str(row["id"]): row for row in full["listings"]}
    trips = {str(row["listing_id"]): row for row in full["rankings"]}
    limit = (full["config"].get("search") or {}).get("max_rent")
    leads = [item for item in full["scored"] if item["group_lead"] == item["listing_id"]]

    def touched(item):
        row = rows[str(item["listing_id"])]
        return ((row.get("annotation") or {}).get("status") or "none") != "none" or ((row.get("pipeline") or {}).get("stage") or "found") != "found"

    def gap(item):
        far = 0
        for field in item["excluded"]:
            if field == "rent" and limit and item["effective_monthly_cost"]:
                far += abs(item["effective_monthly_cost"] / limit - 1)
            elif field == "commute":
                people = (trips.get(str(item["listing_id"])) or {}).get("people") or []
                far += sum(p["worst_leg_minutes"] / p["max_minutes"] - 1 for p in people if p.get("over_cap") and p.get("worst_leg_minutes")) or 2
            else:
                far += 0.25
        return len(item["excluded"]), far

    keep = [item for item in leads if item["eligible"] or touched(item)]
    kept = {id(item) for item in keep}
    out = sorted((item for item in leads if id(item) not in kept), key=gap)
    keep += out[:CLOSEST]
    rest = out[CLOSEST:]
    ids = {str(i) for item in keep for i in (item["listing_id"], *(copy["listing_id"] for copy in item["also_on"]))}
    sites, why = {}, {}
    for row in rows.values():
        sites[row["source"]] = sites.get(row["source"], 0) + 1
    for item in rest:
        for field in item["excluded"]:
            why[field] = why.get(field, 0) + 1
    at = [[round(row["lat"], 4), round(row["lon"], 4)] for row in (rows[str(item["listing_id"])] for item in rest) if row.get("lat") is not None and row.get("lon") is not None]
    drop = ("notes", "parser_version", "source_content_sha256")
    light = {**full, "listings": [{k: v for k, v in row.items() if k not in drop} for ident, row in rows.items() if ident in ids],
             "rankings": [row for ident, row in trips.items() if ident in ids],
             "scored": [item for item in full["scored"] if str(item["listing_id"]) in ids],
             "duplicate_groups": [], "collection_plan": {},
             "rest": {"n": len(rest), "copies": len(rows) - len(leads) - (len(ids) - len(keep)), "why": why, "at": at}}
    light["status"] = {**full["status"], "ads": full["status"].get("ads") or dict(sorted(sites.items(), key=lambda pair: -pair[1])), "running": False}
    return light


class Handler(BaseHTTPRequestHandler):
    light = names = policy = None

    def log_message(self, *args):
        pass

    def say(self, code, data, kind="application/json"):
        data = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind if "charset" in kind or kind.startswith(("image/", "font/")) else kind + "; charset=utf-8")
        if len(data) > 2000 and "gzip" in (self.headers.get("Accept-Encoding") or "") and not kind.startswith(("image/", "font/")):
            data = gzip.compress(data, 5)
            self.send_header("Content-Encoding", "gzip")
        for name, value in (("Content-Length", str(len(data))), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                            ("X-Robots-Tag", "noindex"), ("Content-Security-Policy", self.policy)):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def ours(self):
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in self.names and (not origin or urlsplit(origin).netloc in self.names)

    def do_GET(self):
        path = urlsplit(self.path).path
        if not self.ours():
            return self.say(403, {"error": "Not for this address"})
        try:
            if path == "/api/state":
                return self.say(200, self.light.state())
            if path == "/api/your-chrome":
                return self.say(200, {"sites": [], "version": None})
            if path.startswith("/api/") and path not in ("/api/photos", "/api/find/status"):
                return self.say(403, {"error": SAY_NO})
            status, kind, data = self.light.ask("GET", self.path)
            for old, new in PATCHES.get(path, ()) if status == 200 else ():
                text = data.decode()
                if old and text.count(old) != 1:
                    raise RuntimeError(f"The page changed: {old[:50]}")
                data = (text.replace(old, new) if old else text + new).encode()
            self.say(status, data, kind)
        except (OSError, RuntimeError, ValueError) as exc:
            self.say(502, {"error": str(exc)})

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if not self.ours() or size > 100_000:
            return self.say(403, {"error": "Not for this address"})
        body = self.rfile.read(size)
        try:
            if self.path in PRETEND:
                return self.say(200, {"saved": False})
            if self.path not in SAVES:
                return self.say(403, {"error": SAY_NO})
            status, kind, data = self.light.ask("POST", self.path, body)
            if status == 200:
                self.light.mark(json.loads(body).get("id"), json.loads(data)["marks"])
            self.say(status, data, kind)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            self.say(502, {"error": str(exc)})


def main():
    asks = argparse.ArgumentParser()
    asks.add_argument("--app", default="http://127.0.0.1:8900")
    asks.add_argument("--port", type=int, default=8901)
    asks.add_argument("--name", action="append", default=[])
    asks.add_argument("--photos", nargs="*", default=[])
    given = asks.parse_args()
    Handler.light = Light(urlsplit(given.app))
    Handler.names = {f"127.0.0.1:{given.port}", f"localhost:{given.port}", *given.name}
    Handler.policy = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https://tile.openstreetmap.org "
                      + " ".join(f"https://{host}" for host in given.photos) + "; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'")
    started = time.time()
    print(f"{len(Handler.light.state()) / 1e6:.1f} MB for the phone, ready in {time.time() - started:.0f} s", flush=True)
    ThreadingHTTPServer(("127.0.0.1", given.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
