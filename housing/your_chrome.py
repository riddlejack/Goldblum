"""Read the sites that ask whether you're human in the Chrome you already use, through a small extension.

The extension (housing/extension) opens one tab for each site and hands back the listings a result page shows. The
Goldblum page passes them here, and this decides which page comes next. When a site refuses, that is written down and
Goldblum doesn't ask it again until the person turns it back on.
"""
from __future__ import annotations

from datetime import datetime, timezone
from importlib.resources import files
import json
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

from .chrome import SITE_NAMES, city_page, later_page, to_rows
from .config import load_config
from .portals import browser_search

SITES = ("zillow", "realtor", "redfin", "rentcafe", "zumper")  # Apartments.com refused, and its terms name browser extensions.
MOST_PAGES = 25  # for each site in one search
MOST_HOMES = 500  # more than any site puts on a page
FOLDER = "Goldblum for Chrome"
_FILES = ("manifest.json", "background.js", "bridge.js")
_lock = threading.Lock()


def extension_folder(home: Path | None = None) -> Path:
    """Put the extension where Chrome's folder picker can reach it, and return that folder. It is rewritten only when it changed."""
    folder = (home or Path.home()) / FOLDER
    folder.mkdir(exist_ok=True)
    package = files("housing")
    for name in (*_FILES, "site_reader.js"):
        text = (package.joinpath(name) if name == "site_reader.js" else package.joinpath("extension", name)).read_text(encoding="utf-8")
        place = folder / name
        if not place.exists() or place.read_text(encoding="utf-8") != text:
            place.write_text(text, encoding="utf-8")
    return folder


def version() -> str:
    return json.loads(files("housing").joinpath("extension", "manifest.json").read_text(encoding="utf-8"))["version"]


def _path(store) -> Path:
    return store.workspace / "your-chrome.json"


def _load(store) -> dict:
    try:
        saved = json.loads(_path(store).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    return {"sites": {}, "off": [], **(saved if isinstance(saved, dict) else {})}


def _save(store, saved: dict) -> None:
    from .cli import _write_private
    _write_private(_path(store), saved)


def _address(config: dict, site: str, number: int) -> str | None:
    first = city_page(str(config.get("city") or ""), site)
    if not first:
        return None
    return later_page(site, browser_search(site, first, config.get("search") or {})[0], number)


def _answers_without(store, config: dict, site: str) -> bool:
    """Whether Goldblum already reads this site with plain requests, as it does Zumper on most days."""
    sources = [source["id"] for source in config.get("sources") or [] if source.get("enabled") and source.get("adapter") == site]
    latest = {}
    for run in store.status()["runs"] if sources else []:
        latest.setdefault(run.get("source"), run.get("status"))
    return any(latest.get(source) not in ("error", "blocked") for source in sources)


def _public(store, config: dict, saved: dict) -> list[dict]:
    rows = []
    for site in SITES:
        if _answers_without(store, config, site):
            continue
        entry = saved["sites"].get(site) or {}
        number = entry.get("next_page", 1)
        refused = entry.get("status") == "refused"
        url = _address(config, site, number) if number and not refused else None
        if url or entry or _address(config, site, 1):
            rows.append({"site": site, "name": SITE_NAMES[site], "on": site not in saved["off"], "status": entry.get("status") or "ready",
                         "pages": entry.get("pages", 0), "of": entry.get("of"), "homes": entry.get("homes", 0), "message": entry.get("message") or "",
                         "at": entry.get("at"), "url": url if site not in saved["off"] else None})
    return rows


def plan(store) -> dict:
    """Every site this city has a page on, and the next address to open on each. None means there is nothing to open."""
    with _lock:
        return {"version": version(), "sites": _public(store, load_config(store.workspace), _load(store))}


def begin(store) -> None:
    """Start each site at its first page again, except one that refused."""
    with _lock:
        saved = _load(store)
        saved["sites"] = {site: entry for site, entry in saved["sites"].items() if entry.get("status") == "refused"}
        _save(store, saved)


def switch(store, site: object, on: object) -> dict:
    """Turn one site on or off. Turning a site on again is also how the person asks one that refused."""
    if site not in SITES or not isinstance(on, bool):
        raise ValueError("Expected {site, on: true or false}")
    with _lock:
        saved = _load(store)
        saved["off"] = sorted({*saved["off"], site} - ({site} if on else set()))
        if on and (saved["sites"].get(site) or {}).get("status") == "refused":
            del saved["sites"][site]
        _save(store, saved)
        return {"version": version(), "sites": _public(store, load_config(store.workspace), saved)}


def _homes(page: dict, site: str) -> list[dict]:
    """Only cards that link to the site they came from, with the fields the reader gives."""
    host = {"zillow": "zillow.com", "realtor": "realtor.com", "redfin": "redfin.com", "rentcafe": "rentcafe.com", "zumper": "zumper.com"}[site]
    homes = [home for home in page["homes"][:MOST_HOMES] if isinstance(home, dict) and home.get("id")]
    return [home for home in homes if (urlsplit(str(home.get("url") or "")).hostname or "").removeprefix("www.") == host]


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def take(store, body: object) -> dict:
    """Save what one page showed and say which page of that site comes next."""
    if not isinstance(body, dict) or body.get("site") not in SITES or not isinstance(body.get("page"), dict):
        raise ValueError("Expected {site, url, page}")
    site, page, name = body["site"], body["page"], SITE_NAMES[body["site"]]
    with _lock:
        config, saved = load_config(store.workspace), _load(store)
        entry = saved["sites"].get(site) or {"status": "running", "pages": 0, "homes": 0, "of": None, "next_page": 1, "message": ""}
        number = entry.get("next_page")
        if entry.get("status") == "refused" or not number or body.get("url") != _address(config, site, number):
            raise ValueError(f"{name} was not waiting for that page")
        homes = _homes(page, site) if isinstance(page.get("homes"), list) and not page.get("refused") else []
        now = datetime.now(timezone.utc).isoformat()
        following, status, message = None, "done", ""
        if page.get("refused"):
            status, message = "refused", f"{name} refused, so Goldblum left it alone. Turn it back on to ask again another day."
        elif page.get("skipped") or page.get("closed"):
            status, message = "stopped", f"{name}: you {'skipped it' if page.get('skipped') else 'closed its tab'}"
        elif page.get("keeps_asking"):
            status, message = "stopped", f"{name} kept asking whether you're human, so Goldblum stopped"
        elif page.get("unanswered") or page.get("check"):
            status, message = "stopped", f"{name} asked whether you're human and nobody answered"
        elif page.get("problem"):
            status, message = "stopped", f"{name}: {str(page['problem'])[:200]}"
        elif homes:
            store.import_rows(to_rows(site, homes, f"{site}-window", now))
            last = _count(page.get("pages"))
            entry.update(pages=entry["pages"] + 1, homes=entry["homes"] + len(homes), of=min(last, MOST_PAGES) if last else None)
            if (last is None or number < last) and number < MOST_PAGES and _address(config, site, number + 1):
                following, status = number + 1, "running"
            elif last and last > MOST_PAGES:
                message = f"{name} has {last} pages. Goldblum read the first {MOST_PAGES}, so tighter limits would find more."
        elif number == 1 and _count(page.get("total")):
            status, message = "stopped", f"{name} says it has results but showed none, so its page may have changed"
        elif number == 1:
            message = f"{name} showed no apartments for this search"
        entry.update(status=status, message=message, next_page=following, at=now)
        saved["sites"][site] = entry
        _save(store, saved)
        return next(row for row in _public(store, config, saved) if row["site"] == site)


class Reading:
    """What a running search knows about the Goldblum page reading sites beside it."""

    QUIET = 60  # seconds without a word before the page counts as closed

    def __init__(self, stop: threading.Event):
        self.heard, self.finished, self.stop, self.started = time.monotonic(), threading.Event(), stop, False

    def start(self, store) -> None:
        """The search and its city are saved now, so the page can ask where to begin."""
        begin(store)
        self.heard, self.started = time.monotonic(), True

    def beat(self, finished: bool = False) -> None:
        self.heard = time.monotonic()
        if finished:
            self.finished.set()

    def wait(self) -> bool:
        """Wait until the page has read every site. False when it went quiet, for example because it was closed."""
        while not self.finished.wait(0.2) and not self.stop.is_set():
            if time.monotonic() - self.heard > self.QUIET:
                return False
        return True


__all__ = ["MOST_PAGES", "Reading", "SITES", "begin", "extension_folder", "plan", "switch", "take", "version"]
