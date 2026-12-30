"""Loopback-only local UI. No public account service or arbitrary file serving."""
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import errno
import json
import os
import socket
import sys
import threading
from urllib.parse import urlparse
import weakref
import webbrowser

from .cli import collect, geocode_listings, route, setup, state
from .config import load_config, save_config
from .ranking import WEIGHT_KEYS, WEIGHT_PRESETS, score_all
from .recheck import recheck_listings
from .share import render_share_html
from .store import PHOTO_HOSTS, export_csv, now

_FAVICON_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    b'<rect width="32" height="32" rx="8" fill="#0f2e66"/>'
    b'<circle cx="16" cy="16" r="9" fill="none" stroke="#ffffff" stroke-width="2"/>'
    b'<circle cx="16" cy="16" r="4" fill="#e9993c"/>'
    b'</svg>'
)


class _Stopped(BaseException):
    """Ends a running search at its next report. Not an Exception, so no stage mistakes it for a source that failed."""


class FindJob:
    """One search at a time, run in the background and polled by the interface."""

    def __init__(self):
        self._guard = threading.Lock()
        self._status = {"running": False, "stage": None, "stages": [], "log": [], "error": None, "result": None,
                        "workplaces": [], "needs_answer": False, "changes": 0, "first": False, "reading": False, "started_at": None, "finished_at": None}
        self._stop = threading.Event()
        self.reading = None  # Set while a search waits for sites open in the person's own Chrome.

    def status(self) -> dict:
        with self._guard:
            return json.loads(json.dumps(self._status))

    def stop(self) -> dict:
        self._stop.set()
        return self.status()

    def _progress(self, stage, status, message):
        if self._stop.is_set():
            raise _Stopped
        with self._guard:
            self._status["stage"] = stage
            for row in self._status["stages"]:
                if row["id"] == stage:
                    if status in ("running", "done", "skipped") and not (row["status"] == "warning" and status == "running"):
                        row["status"] = "warning" if status == "done" and row["warnings"] else status
                    if status == "note":
                        row["notes"].append(message)
                    elif status == "warning":
                        row["status"], row["warnings"] = "warning", row["warnings"] + [message]
                    else:
                        row["message"] = message
            self._status["log"] = (self._status["log"] + [message])[-200:]

    def heard_from(self, entry) -> None:
        """A page read in the person's own Chrome has been saved, so the list can show it."""
        with self._guard:
            self._status["changes"] += 1
            if entry["message"]:
                self._status["log"] = (self._status["log"] + [entry["message"]])[-200:]
                row = next(row for row in self._status["stages"] if row["id"] == "collect")
                row["warnings"].append(entry["message"])

    def start(self, store, ask, release) -> dict:
        """Start in a thread; ``release`` is called once when it ends."""
        from .find import STAGES, NeedsAnswer, run_find
        from .your_chrome import Reading
        self._stop.clear()
        ask = dict(ask)
        self.reading = reading = Reading(self._stop) if ask.pop("your_chrome", None) is True else None

        def report(stage, status, message):
            self._progress(stage, status, message)
            if stage == "collect" and reading and not reading.started:
                reading.start(store)
                with self._guard:
                    self._status["reading"] = True
            if stage in ("collect", "locate"):  # Another site has answered, so the page can show what is saved so far.
                with self._guard:
                    self._status["changes"] += 1
            if stage == "workplaces" and status in ("done", "warning"):  # Shown while the rest runs, so a wrong match is caught early.
                people = load_config(store.workspace)["people"]
                places = [{"name": p.get("name") or p["id"], "place": d.get("name"), "matched": d.get("matched_address"),
                           "lat": d.get("lat"), "lon": d.get("lon"), "cap": p.get("max_minutes"), "modes": p["modes"]} for p in people for d in p["destinations"][:1]]
                with self._guard:
                    self._status["workplaces"] = places

        first = store.is_empty()  # Nothing to show yet, so the page says so until a site answers.
        with self._guard:
            self._status = {"running": True, "stage": STAGES[0][0], "log": [], "error": None, "result": None, "workplaces": [], "needs_answer": False, "changes": 0, "first": first, "reading": False,
                            "stages": [{"id": key, "label": label, "status": "waiting", "message": "", "warnings": [], "notes": []} for key, label in STAGES],
                            "started_at": now(), "finished_at": None}

        def work():
            result = failure = None
            asks = False
            try:
                result = run_find(store, ask, report, **({"reading": reading} if reading else {}))
            except _Stopped:
                failure = "Stopped. Homes found so far are saved."
            except (ValueError, OSError, RuntimeError) as exc:
                failure, asks = str(exc), isinstance(exc, NeedsAnswer)
            except Exception as exc:  # Never leave the interface waiting for a job that has died.
                failure = f"{type(exc).__name__}: {exc}"
            finally:
                release()
                self.reading = None
                with self._guard:
                    self._status.update(running=False, reading=False, stage=None, error=failure, result=result, needs_answer=asks, finished_at=now())

        threading.Thread(target=work, daemon=True).start()
        return self.status()


class Handler(BaseHTTPRequestHandler):
    _jobs = weakref.WeakKeyDictionary()

    def __init__(self, *args, store, lock, **kwargs):
        self.store, self.lock = store, lock
        super().__init__(*args, **kwargs)

    def log_message(self, *args):
        pass  # Don't log user configuration or URLs.

    def send(self, code, content, content_type="application/json"):
        data = (
            content
            if isinstance(content, bytes)
            else json.dumps(content, allow_nan=False).encode()
            if content_type == "application/json"
            else content.encode()
        )
        self.send_response(code)
        if content_type.startswith(("image/", "font/")):
            self.send_header("Content-Type", content_type)
        else:
            self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https://tile.openstreetmap.org https://*.basemaps.cartocdn.com "
            + " ".join(f"https://{host}" for host in PHOTO_HOSTS) + "; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        if self.path == "/api/export.csv":
            self.send_header("Content-Disposition", 'attachment; filename="apartments.csv"')
        elif self.path == "/api/share.html":
            self.send_header("Content-Disposition", 'attachment; filename="goldblum-shortlist.html"')
        self.end_headers()
        self.wfile.write(data)

    def local_request(self):
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if self.headers.get("Host") not in allowed:
            return False
        origin = self.headers.get("Origin")
        return not origin or origin in {f"http://{host}" for host in allowed}

    def job(self) -> FindJob:
        return self._jobs.setdefault(self.server, FindJob())

    def your_chrome(self, body) -> dict:
        from . import your_chrome
        reading = self.job().reading
        if self.path == "/api/your-chrome/folder":
            return {"folder": str(your_chrome.extension_folder())}
        if self.path == "/api/your-chrome/switch":
            return your_chrome.switch(self.store, body.get("site"), body.get("on")) if isinstance(body, dict) else your_chrome.plan(self.store)
        if not reading:
            raise ValueError("No search is waiting for these pages")
        if self.path == "/api/your-chrome/page":
            entry = your_chrome.take(self.store, body)
            reading.beat()
            self.job().heard_from(entry)
            return entry
        reading.beat(finished=isinstance(body, dict) and body.get("finished") is True)
        return {"ok": True}

    def add_picks(self, body) -> dict:
        from .picks import read_message, save_picks
        if not isinstance(body, dict) or not isinstance(body.get("message"), str):
            raise ValueError("Expected {message: the text a roommate sent}")
        return {"saved": [save_picks(self.store, name, codes) for name, codes in read_message(body["message"])]}

    def do_GET(self):
        if not self.local_request():
            self.send(403, {"error": "Local requests only"})
            return
        try:
            path = urlparse(self.path).path
            if path == "/api/state":
                current = state(self.store)
                # The page needs the commutes ranked per home, not the raw trip rows: megabytes in a full search.
                current["routes"] = {k: v for k, v in current["routes"].items() if k != "results"}
                from .your_chrome import plan
                current["status"]["in_chrome"] = [row for row in plan(self.store)["sites"] if row["at"]]
                self.send(200, current)
            elif path == "/api/export.csv":
                self.send(200, export_csv(self.store.listings()), "text/csv")
            elif path == "/api/share.html":
                current = state(self.store)
                html = render_share_html(current["listings"], current["config"], current["rankings"], picks=current["picks"])
                self.send(200, html, "text/html")
            elif path == "/api/find/status":
                self.send(200, self.job().status())
            elif path == "/api/reach":
                if self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):  # Another page must not spend requests.
                    self.send(403, {"error": "Local requests only"})
                    return
                from .reach import reach
                self.send(200, reach(self.store.workspace, load_config(self.store.workspace)))
            elif path == "/api/your-chrome":
                from .your_chrome import plan
                self.send(200, plan(self.store))
            elif path == "/api/collection-plan":
                from .assisted import plan
                self.send(200, plan(self.store))
            elif path == "/favicon.ico":
                self.send(200, _FAVICON_SVG, "image/svg+xml")
            else:
                assets = {
                    "/": ("index.html", "text/html"),
                    "/index.html": ("index.html", "text/html"),
                    "/app.js": ("app.js", "text/javascript"),
                    "/rank.js": ("rank.js", "text/javascript"),
                    "/reach.js": ("reach.js", "text/javascript"),
                    "/your-chrome.js": ("your-chrome.js", "text/javascript"),
                    "/style.css": ("style.css", "text/css"),
                }
                for name in ("SchibstedGrotesk.woff2",):
                    assets["/fonts/" + name] = ("fonts/" + name, "font/woff2")
                for name, mime in (
                    ("leaflet.js", "text/javascript"),
                    ("leaflet.css", "text/css"),
                    ("images/marker-icon.png", "image/png"),
                    ("images/marker-icon-2x.png", "image/png"),
                    ("images/marker-shadow.png", "image/png"),
                    ("images/layers.png", "image/png"),
                    ("images/layers-2x.png", "image/png"),
                ):
                    assets["/vendor/leaflet/" + name] = ("vendor/leaflet/" + name, mime)
                for look in sorted(files("housing").joinpath("web", "looks").iterdir(), key=lambda f: f.name):
                    assets["/looks/" + look.name] = ("looks/" + look.name, {"css": "text/css", "js": "text/javascript", "webp": "image/webp", "avif": "image/avif", "woff2": "font/woff2"}[look.name.rsplit(".", 1)[1]])
                if path not in assets:
                    self.send(404, {"error": "Not found"})
                    return
                filename, mime = assets[path]
                self.send(200, files("housing").joinpath("web", filename).read_bytes(), mime)
        except (ValueError, OSError, RuntimeError) as exc:
            self.send(400, {"error": str(exc)})

    def do_POST(self):
        if not self.local_request():
            self.send(403, {"error": "Local requests only"})
            return
        if self.headers.get_content_type() != "application/json":
            self.send(415, {"error": "Send application/json"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 10 * 1024 * 1024:
                raise ValueError("JSON body must be 1 byte to 10 MB")
            body = json.loads(self.rfile.read(length))
            if self.path == "/api/find/stop":
                self.send(200, self.job().stop())
                return
            if self.path.startswith("/api/your-chrome"):  # These run beside a search, which holds the write lock.
                self.send(200, self.your_chrome(body))
                return
            # Shortlisting and tour notes are single database writes, so they stay available during a long search.
            if self.job().status()["running"] and self.path in ("/api/annotation", "/api/pipeline", "/api/picks"):
                if not isinstance(body, dict):
                    raise ValueError("Expected an object")
                if self.path == "/api/picks":
                    self.send(200, self.add_picks(body))
                    return
                if self.path == "/api/annotation":
                    self.send(200, self.store.annotate(body.get("id"), body.get("status", "none"), body.get("note", "")))
                else:
                    self.send(200, self.store.update_pipeline(body.get("id"), **{k: v for k, v in body.items() if k != "id"}))
                return
            if not self.lock.acquire(timeout=0.5):  # The last write answers a moment before it lets go.
                self.send(409, {"error": "Another write or route calculation is running"})
                return
            handed_over = False
            try:
                if self.path == "/api/config":
                    save_config(self.store.workspace, body)
                    self.send(200, {"saved": True})
                elif self.path == "/api/import":
                    if not isinstance(body, dict) or not isinstance(body.get("listings"), list):
                        raise ValueError("Expected {listings: [...]}")
                    self.send(200, self.store.import_rows(body["listings"]))
                elif self.path == "/api/picks":
                    self.send(200, self.add_picks(body))
                elif self.path == "/api/assisted-import":
                    from .assisted import ingest
                    self.send(200, ingest(self.store, body))
                elif self.path == "/api/routes":
                    self.send(200, route(self.store))
                elif self.path == "/api/collect":
                    only = body.get("source") if isinstance(body, dict) else None
                    self.send(200, collect(self.store, only=only))
                elif self.path == "/api/find":
                    if not isinstance(body, dict):
                        raise ValueError("Expected a search such as {city, beds, budget, work: [...]}")
                    status = self.job().start(self.store, body, self.lock.release)
                    handed_over = True  # The search holds the write lock until it ends.
                    self.send(202, status)
                elif self.path == "/api/setup":
                    if not isinstance(body, dict):
                        raise ValueError("Expected search setup")
                    self.send(
                        200,
                        setup(
                            self.store,
                            body.get("city", ""),
                            body.get("search", {}),
                            body.get("include_sources", True),
                            timezone=body.get("timezone"),
                            currency=body.get("currency"),
                        ),
                    )
                elif self.path == "/api/annotation":
                    if not isinstance(body, dict):
                        raise ValueError("Expected listing annotation")
                    self.send(200, self.store.annotate(body.get("id"), body.get("status", "none"), body.get("note", "")))
                elif self.path == "/api/pipeline":
                    if not isinstance(body, dict) or not body.get("id"):
                        raise ValueError("Expected {id, ...} pipeline update")
                    updates = {k: v for k, v in body.items() if k != "id"}
                    self.send(200, self.store.update_pipeline(body["id"], **updates))
                elif self.path == "/api/weights":
                    if not isinstance(body, dict):
                        raise ValueError("Expected weights object or preset")
                    cfg = load_config(self.store.workspace)
                    preset = body.get("preset")
                    if isinstance(preset, str) and preset in WEIGHT_PRESETS:
                        cfg["weights"] = dict(WEIGHT_PRESETS[preset])
                    else:
                        raw_w = body.get("weights", body)
                        cfg["weights"] = {k: float(raw_w[k]) for k in WEIGHT_KEYS if k in raw_w}
                    save_config(self.store.workspace, cfg)
                    current = state(self.store)
                    self.send(200, {"saved": True, "weights": cfg["weights"], "scored": current["scored"]})
                elif self.path == "/api/recheck":
                    ids = body.get("ids") if isinstance(body, dict) else None
                    limit = int(body.get("limit", 20)) if isinstance(body, dict) else 20
                    self.send(200, recheck_listings(self.store, listing_ids=ids, limit=limit))
                elif self.path == "/api/sources/add":
                    if not isinstance(body, dict):
                        raise ValueError("Expected source object")
                    cfg = load_config(self.store.workspace)
                    source = {
                        "id": str(body.get("id") or "").strip(),
                        "name": str(body.get("name") or body.get("id") or "").strip(),
                        "adapter": str(body.get("adapter") or "").strip().lower(),
                        "url": str(body.get("url") or "").strip(),
                        "enabled": bool(body.get("enabled", True)),
                        "permission_note": str(body.get("permission_note") or "User-added public rental source; use at your own risk.").strip(),
                        "max_pages": int(body.get("max_pages", 1)),
                        "max_listings": int(body.get("max_listings", 150)),
                        "max_requests": int(body.get("max_requests", 4)),
                        "search": body.get("search") if isinstance(body.get("search"), dict) else {},
                    }
                    existing = [s for s in cfg.get("sources", []) if s.get("id") != source["id"]]
                    cfg["sources"] = existing + [source]
                    save_config(self.store.workspace, cfg)
                    self.send(200, {"saved": True, "source": source, "sources": cfg["sources"]})
                elif self.path == "/api/sources/switch":
                    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
                        raise ValueError("Expected {id, enabled: true or false}")
                    cfg = load_config(self.store.workspace)
                    source = next((s for s in cfg.get("sources", []) if s["id"] == body.get("id")), None)
                    if source is None:
                        raise ValueError(f"Unknown source: {body.get('id')}")
                    source["enabled"] = body["enabled"]
                    save_config(self.store.workspace, cfg)
                    self.send(200, {"saved": True, "source": source})
                elif self.path == "/api/geocode-listings":
                    if not isinstance(body, dict):
                        raise ValueError("Expected geocode options")
                    self.send(200, geocode_listings(self.store, body.get("limit", 25), provider=body.get("provider", "auto")))
                elif self.path == "/api/geocode":
                    from .find import look_up
                    if not isinstance(body, dict):
                        raise ValueError("Expected an address object")
                    self.send(200, look_up(body.get("address"), self.store, load_config(self.store.workspace)))
                else:
                    self.send(404, {"error": "Not found"})
            finally:
                if not handed_over:
                    self.lock.release()
        except (ValueError, OSError, RuntimeError) as exc:
            self.send(400, {"error": str(exc)})


class _Server(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR lets a second server bind a port that is already serving, so a busy port would be
    # shared instead of refused. Ask for the port exclusively there instead.
    if os.name == "nt":
        allow_reuse_address = False

        def server_bind(self):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()


def _bind_server(store, port):
    handler = partial(Handler, store=store, lock=threading.Lock())
    last_error = None
    candidates = [port] if port == 0 else list(range(port, port + 20))
    for candidate in candidates:
        try:
            return _Server(("127.0.0.1", candidate), handler)
        except OSError as exc:
            last_error = exc
            if exc.errno not in (errno.EADDRINUSE, 48, 98, 10048):
                raise
    raise OSError(f"Ports {port}..{port + 19} are all in use") from last_error


def can_open_browser() -> bool:
    """False over SSH or without a display, where opening a browser would fail or take over the terminal."""
    if os.environ.get("GOLDBLUM_NO_OPEN") or os.environ.get("SSH_CONNECTION"):
        return False
    return sys.platform in ("darwin", "win32") or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def serve(store, port, open_browser=False):
    server = _bind_server(store, port)
    note = f" (port {port} was busy)" if port and server.server_port != port else ""
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Goldblum: {url}{note} (Ctrl-C to stop)", flush=True)
    if open_browser and can_open_browser():
        # The port is already listening, so the page simply waits for the loop below to start.
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
