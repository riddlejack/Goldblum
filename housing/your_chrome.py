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
from urllib.parse import quote, urlsplit

from .chrome import SITE_NAMES, city_page, later_page, to_rows
from .collectors import _filter_listings, max_rent
from .config import load_config
from .portals import _beds

SITES = ("zillow", "realtor", "redfin", "rentcafe", "zumper")  # Apartments.com refused, and its terms name browser extensions.
MOST_PAGES = 60  # for each site in one search
ZILLOW_SHOWS = 20  # pages of any one Zillow search, however many it has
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


def _searches(config: dict, site: str) -> list[dict]:
    """The searches that cover the brief on one site, using only address forms seen to work there.

    Each holds the limits its address carries, so what comes back can be checked against them. Zillow needs to be told
    the city by its own number, which its plain city page gives, so that page is read first.
    """
    first = city_page(str(config.get("city") or ""), site)
    if not first:
        return []
    search = config.get("search") or {}
    beds, rent = _beds(search), max_rent(search)
    rent = int(rent) if rent else None
    if site == "zillow":
        return [{"first": first}, {"first": first, "beds": beds, "rent": rent, "from": 0}] if beds or rent else [{"first": first}]
    if site == "realtor":
        limits = (f"/beds-{beds}" if beds else "") + (f"/price-na-{rent}" if rent else "")
        return [{"first": first + limits, "beds": beds, "rent": rent}]
    if site == "redfin":
        limits = ",".join(filter(None, (f"min-beds={beds}" if beds else "", f"max-price={rent / 1000:g}k" if rent else "")))
        first = first.removesuffix("/rentals") + "/apartments-for-rent"
        return [{"first": first + (f"/filter/{limits}" if limits else ""), "beds": beds, "rent": rent}]
    if site == "rentcafe":  # A page for each size, and none that also holds a rent.
        return [{"first": f"{first}{size}-bedroom/", "beds": size} for size in range(min(beds, 4), 5)] if beds else [{"first": first}]
    under = f"/under-{rent}" if rent else ""
    first = first.split("?")[0].rstrip("/")
    return [{"first": f"{first}/{size}-beds{under}", "beds": size, "rent": rent} for size in range(beds, beds + 3)] if beds else [{"first": first + under, "rent": rent}]


def _address(site: str, search: dict, entry: dict) -> str:
    number = search.get("page", 1)
    if site != "zillow":
        return later_page(site, search["first"], number)
    first = later_page(site, search["first"], number)
    if "from" not in search:
        return first
    # Zillow's own "next" link drops the limits, so every page's address carries the whole search.
    off = {"value": False}
    limits = {"sort": {"value": "priorityscore"}, "fr": {"value": True},
              **{name: off for name in ("fsba", "fsbo", "nc", "lsact", "lscmsn", "lszp", "auc", "fore", "mf", "land", "manu")}}
    if search.get("rent") or search["from"]:
        limits["mp"] = {**({"min": search["from"]} if search["from"] else {}), **({"max": search["rent"]} if search.get("rent") else {})}
    if search.get("beds"):
        limits["beds"] = {"min": search["beds"]}
    state = {"pagination": {"currentPage": number} if number > 1 else {}, "isMapVisible": True, **(entry.get("place") or {}), "filterState": limits, "isListVisible": True}
    return f"{first}?searchQueryState={quote(json.dumps(state, separators=(',', ':')), safe='')}"


def _place(found: object) -> dict:
    """The city as Zillow's page names it, with nothing else let through."""
    found = found if isinstance(found, dict) else {}
    number = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool)
    regions, bounds = found.get("regionSelection"), found.get("mapBounds")
    place = {}
    if isinstance(bounds, dict) and all(number(bounds.get(side)) for side in ("west", "east", "south", "north")):
        place["mapBounds"] = {side: bounds[side] for side in ("west", "east", "south", "north")}
    if isinstance(regions, list) and regions and all(isinstance(r, dict) and number(r.get("regionId")) for r in regions[:3]):
        place["regionSelection"] = [{name: r[name] for name in ("regionId", "regionType") if number(r.get(name))} for r in regions[:3]]
    return place


def _ignored(search: dict, rows: list[dict]) -> bool:
    """Whether most of a page breaks the limits its address held, so the site can't have read them."""
    homes = {}
    for row in rows:
        broken = [row["bedrooms"] < search["beds"]] if search.get("beds") and row.get("bedrooms") is not None else []
        broken += [row["rent"] > search["rent"]] if search.get("rent") and row.get("rent") else []
        if broken:
            homes.setdefault(row.get("url"), []).append(any(broken))
    return len(homes) >= 5 and sum(all(sizes) for sizes in homes.values()) > len(homes) / 2


def _split(search: dict, rows: list[dict]) -> list[dict]:
    """One Zillow search with more than it will show, as two by rent, parted at the middle rent on its first page."""
    low, high = search["from"], search.get("rent")
    rents = sorted(row["rent"] for row in rows if row.get("rent") and row["rent"] > low and (not high or row["rent"] < high))
    if not rents or (high and high - low < 100):
        return []
    middle = int(rents[len(rents) // 2])
    half = {**search, "part": True}
    return [{**half, "rent": middle}, {**half, "from": middle + 1}] if middle > low else []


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
        searches = entry.get("left") if entry else _searches(config, site)
        url = _address(site, searches[0], entry) if searches else None
        if url or entry:
            rows.append({"site": site, "name": SITE_NAMES[site], "on": site not in saved["off"], "status": entry.get("status") or "ready",
                         "pages": entry.get("pages", 0), "of": entry.get("of"), "homes": entry.get("homes", 0), "found": entry.get("found") or None,
                         "all_read": entry.get("status") == "done" and not entry.get("message"), "message": entry.get("message") or "",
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
        entry = saved["sites"].get(site) or {"status": "running", "pages": 0, "homes": 0, "of": None, "left": _searches(config, site), "message": ""}
        left = entry.get("left")
        if not left or body.get("url") != _address(site, left[0], entry):
            raise ValueError(f"{name} was not waiting for that page")
        homes = _homes(page, site) if isinstance(page.get("homes"), list) and not page.get("refused") else []
        now = datetime.now(timezone.utc).isoformat()
        search, left = left[0], left[1:]
        city_only = site == "zillow" and "from" not in search and left  # read for the city's number
        number, status, message = search.get("page", 1), "done", ""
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
            rows, last = to_rows(site, homes, f"{site}-window", now), _count(page.get("pages"))
            store.import_rows(_filter_listings(rows, config.get("search") or {})[0])  # as every other site's ads are
            if not city_only:
                entry["ids"] = sorted({*entry.get("ids", []), *(str(home["id"]) for home in homes)})
                if number == 1 and not search.get("part"):
                    entry["found"] = (entry.get("found") or 0) + (_count(page.get("total")) or 0)
            entry.update(pages=entry["pages"] + 1, homes=len(entry.get("ids", [])), short=entry.get("short", False) or page.get("short") is True)
            halves = []
            if city_only:
                entry["place"] = _place(page.get("search"))
                left = [] if last == 1 else left
            elif number == 1 and _ignored(search, rows):
                status, message = "stopped", f"{name} ignored your limits, so Goldblum stopped there"
            elif number == 1 and "from" in search and (last or 0) >= ZILLOW_SHOWS and (_count(page.get("total")) or 1e9) > last * len(homes):
                halves = _split(search, rows)
            if halves:
                left = halves + left
            elif not city_only and (last is None or number < last):
                left = [{**search, "page": number + 1, "of": last}, *left]
            if left and status == "done":
                if entry["pages"] < MOST_PAGES:
                    status = "running"
                else:
                    message = f"{name} has more. Goldblum read the first {MOST_PAGES} pages, so tighter limits would find the rest."
        elif number == 1 and _count(page.get("total")):
            status, message = "stopped", f"{name} says it has results but showed none, so its page may have changed"
        elif left and not city_only:
            status = "running"
        elif not entry["homes"]:
            message = f"{name} showed no apartments for this search"
        if status == "done" and not message and entry.get("short"):
            message = f"{name} held back part of some pages"
        left = left if status == "running" else []
        known = all(item.get("of") for item in left)
        entry.update(status=status, message=message, left=left, at=now,
                     of=min(MOST_PAGES, entry["pages"] + sum(item["of"] - item["page"] + 1 for item in left)) if known and entry["pages"] else None)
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
