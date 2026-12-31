"""Read sites that only answer a real browser, in a separate Chrome window the person can see.

Goldblum opens the Chrome already on this computer with its own empty profile, so nobody's sign-ins or tabs are touched.
It loads result pages one at a time at a human pace and reads what they show. It does not hide that it is a program, and
when a site asks for a human it stops there and waits for the person to answer in that window.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from importlib.resources import files
import json
import os
from pathlib import Path
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
from typing import Callable
from urllib.parse import parse_qsl, urlsplit

from . import collectors as base
from .adverts import mark_room_ad

PACE = (3.0, 5.0)
WAIT_FOR_PERSON = 15 * 60
SITES = ("redfin", "apartments", "rentcafe", "zillow", "zumper", "realtor")
SITE_NAMES = {"redfin": "Redfin", "apartments": "Apartments.com", "rentcafe": "RentCafe", "zillow": "Zillow", "zumper": "Zumper", "realtor": "Realtor.com"}
# How each site writes its later pages.
_LATER = {"redfin": "{}/page-{}", "apartments": "{}{}/", "zillow": "{}{}_p/", "zumper": "{}?page={}", "rentcafe": "{}?page={}", "realtor": "{}/pg-{}"}
_PLACES = {
    "darwin": ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"],
    "win32": [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe", r"%LocalAppData%\Google\Chrome\Application\chrome.exe"],
}


def _same_page(expected: str, actual: str) -> bool:
    wanted, shown = urlsplit(expected), urlsplit(actual)
    hosts = ((part.hostname or "").removeprefix("www.") for part in (wanted, shown))
    first, second = hosts
    return (first == second and wanted.path.rstrip("/") == shown.path.rstrip("/")
            and set(parse_qsl(wanted.query, keep_blank_values=True)) <= set(parse_qsl(shown.query, keep_blank_values=True)))


class NoChrome(RuntimeError):
    pass


def find_chrome() -> str:
    given = os.environ.get("GOLDBLUM_CHROME")
    for place in [given] if given else _PLACES.get(sys.platform, []):
        path = os.path.expanduser(os.path.expandvars(place))
        if os.path.exists(path):
            return path
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        if found := shutil.which(name):
            return found
    raise NoChrome("Goldblum could not find Google Chrome. Install it, or set GOLDBLUM_CHROME to where it is.")


class _Socket:
    """The few parts of WebSocket that Chrome's local debugging port needs."""

    def __init__(self, url: str, timeout: float = 60):
        parts = urlsplit(url)
        self.sock = socket.create_connection((parts.hostname, parts.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {parts.path} HTTP/1.1\r\nHost: {parts.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.file = self.sock.makefile("rb")
        if b" 101 " not in self.file.readline():
            raise ConnectionError("Chrome refused the local connection")
        while self.file.readline().strip():
            pass

    def _exactly(self, size: int) -> bytes:
        data = self.file.read(size)
        if len(data) != size:
            raise ConnectionError("The Chrome window was closed")
        return data

    def send(self, text: str, kind: int = 1) -> None:
        data, mask = text.encode(), os.urandom(4)
        size = len(data)
        head = bytes([0x80 | kind]) + (bytes([0x80 | size]) if size < 126 else b"\xfe" + struct.pack(">H", size) if size < 65536
                                       else b"\xff" + struct.pack(">Q", size))
        self.sock.sendall(head + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(data)))

    def receive(self) -> str:
        message = b""
        while True:
            first, second = self._exactly(2)
            size = second & 127
            size = struct.unpack(">H", self._exactly(2))[0] if size == 126 else struct.unpack(">Q", self._exactly(8))[0] if size == 127 else size
            data = self._exactly(size)
            if first & 15 == 8:
                raise ConnectionError("The Chrome window was closed")
            if first & 15 == 9:
                self.send(data.decode("latin-1"), 10)
            elif first & 15 in (0, 1):
                message += data
                if first & 0x80:
                    return message.decode("utf-8", "replace")


class Window:
    """One visible Chrome window with a profile of its own, kept between runs so an answered check stays answered."""

    def __init__(self, profile: Path, chrome: str | None = None, extra: tuple[str, ...] = (), *, reuse: bool = False):
        self.keep_open = False
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        port_file = profile / "DevToolsActivePort"
        if reuse and port_file.exists():
            try:
                self._connect(port_file)
            except (OSError, ValueError):
                pass  # A previous Chrome process can leave its port file behind.
            else:
                self.process = None
                self.new_tab()
                return
        port_file.unlink(missing_ok=True)
        self.process = subprocess.Popen(
            [chrome or find_chrome(), f"--user-data-dir={profile}", "--remote-debugging-port=0", "--no-first-run",
             "--no-default-browser-check", "--mute-audio", "--window-size=1200,850", *extra, "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 30
            while not self._ready(port_file):
                if time.monotonic() > deadline or self.process.poll() is not None:
                    raise NoChrome("Chrome opened but did not answer. Close Goldblum's Chrome window and try again.")
                time.sleep(0.2)
            self._connect(port_file)
            page = next(t for t in self._ask("Target.getTargets")["targetInfos"] if t["type"] == "page")
            self._attach(page["targetId"])
        except BaseException:
            self.process.terminate()
            raise

    @staticmethod
    def _ready(port_file: Path) -> bool:
        try:
            return len(port_file.read_text().split()) == 2
        except (FileNotFoundError, PermissionError):  # Windows refuses to read it while Chrome is still writing it.
            return False

    def _connect(self, port_file: Path) -> None:
        port, path = port_file.read_text().split()
        self.number, self.socket = 0, _Socket(f"ws://127.0.0.1:{port}{path}")

    def _ask(self, method: str, params: dict | None = None, session: str | None = None) -> dict:
        self.number += 1
        number = self.number
        self.socket.send(json.dumps({"id": number, "method": method, "params": params or {}, **({"sessionId": session} if session else {})}))
        while True:
            answer = json.loads(self.socket.receive())
            if answer.get("id") == number:
                if "error" in answer:
                    raise RuntimeError(answer["error"].get("message"))
                return answer["result"]

    def _attach(self, target_id: str) -> None:
        self.target_id = target_id
        self.session = self._ask("Target.attachToTarget", {"targetId": target_id, "flatten": True})["sessionId"]

    def new_tab(self) -> None:
        self._attach(self._ask("Target.createTarget", {"url": "about:blank"})["targetId"])

    def run(self, script: str):
        result = self._ask("Runtime.evaluate", {"expression": script, "returnByValue": True}, self.session)
        if "exceptionDetails" in result:
            raise RuntimeError("The page could not be read")
        return result["result"].get("value")

    def open(self, url: str, wait: float = 25) -> None:
        self._ask("Page.navigate", {"url": url}, self.session)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            time.sleep(0.5)
            try:
                if self.run("document.readyState") == "complete" and self.run("location.href") != "about:blank":
                    return
            except RuntimeError:
                pass  # Between two pages there is nothing to ask.

    def verified_page(self, url: str) -> dict | None:
        """Read a previously challenged tab only if the person has reached the requested results."""
        original = self.target_id
        for target in self._ask("Target.getTargets")["targetInfos"]:
            if target["type"] != "page" or not _same_page(url, target["url"]):
                continue
            self._attach(target["targetId"])
            try:
                page = read_page(self)
            except RuntimeError:
                self._attach(original)
                continue
            if page.get("homes") and not (page.get("check") or page.get("refused")):
                return page
            self._attach(original)
        return None

    def shows(self, url: str) -> bool:
        return any(target["type"] == "page" and _same_page(url, target["url"]) for target in self._ask("Target.getTargets")["targetInfos"])

    def close(self) -> None:
        if self.process is None:
            try:
                self._ask("Target.closeTarget", {"targetId": self.target_id})
            except (OSError, RuntimeError):
                pass
            return
        try:
            self._ask("Browser.close")
        except (OSError, RuntimeError):
            pass
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.terminate()


def read_page(window: Window) -> dict:
    script = files("housing").joinpath("site_reader.js").read_text(encoding="utf-8")
    for _ in range(6):
        page = window.run(script) or {"check": False, "homes": []}
        if not page.get("short"):
            break
        time.sleep(1.5)  # the page is still fetching its other half
    return page


def read_pages(window: Window, urls: list[str], on_page: Callable[[str, dict, list[str]], None], say: Callable[[str], None] = print,
               more: Callable[[str, dict], list[str]] = lambda url, page: [], wait_for_person: float = WAIT_FOR_PERSON,
               pace: tuple[float, float] = PACE, initial_page: dict | None = None) -> dict:
    """Read each address in turn, telling ``on_page`` what it held and what is left. Stops at a refusal or an unanswered check."""
    queue, seen, done, empty = list(urls), set(), 0, 0
    while queue:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        if initial_page is None:
            window.open(url)
            time.sleep(random.uniform(*pace))
            page = read_page(window)
        else:
            page, initial_page = initial_page, None
        site = urlsplit(url).hostname
        had_check = bool(page.get("check"))
        if had_check:
            say(f"{site} is asking for a person. Please answer it in the Goldblum Chrome window; the search carries on by itself.")
            deadline = time.monotonic() + wait_for_person
            while page.get("check") and time.monotonic() < deadline:
                time.sleep(min(2, max(0.05, wait_for_person / 10)))
                try:
                    page = read_page(window)
                except RuntimeError:
                    continue
            if page.get("check"):
                return {"status": "waiting", "pages": done, "left": [url, *queue], "message": f"{site} is still waiting for a person"}
            if not page.get("refused") and (not page.get("homes") or not _same_page(url, window.run("location.href") or "")):
                # Verification sometimes redirects to the city landing page.
                window.open(url)
                time.sleep(random.uniform(*pace))
                page = read_page(window)
        if page.get("refused"):
            return {"status": "refused", "pages": done, "left": [url, *queue], "message": f"{site} refused, so Goldblum left it alone"}
        if page.get("check"):
            return {"status": "waiting", "pages": done, "left": [url, *queue], "message": f"{site} is still waiting for a person"}
        if had_check and not _same_page(url, window.run("location.href") or ""):
            return {"status": "stopped", "pages": done, "left": [url, *queue], "message": f"{site} returned a different page after verification"}
        empty = 0 if page.get("homes") else empty + 1
        if empty >= 3:
            return {"status": "stopped", "pages": done, "left": [url, *queue], "message": "Three pages in a row showed no homes, so the site may have changed or refused"}
        done += 1
        queue[:0] = more(url, page)
        on_page(url, page, list(queue))
    return {"status": "done", "pages": done, "left": [], "message": ""}


def city_page(city: str, site: str, number: int = 1) -> str | None:
    """The address of one of a site's result pages for a city, or None where it has none that we know."""
    from .cities_meta import resolve_city_meta
    from .portals import automatic_sources, browser_pages
    meta = resolve_city_meta(city)
    if meta["country"] != "US" or not meta["region"]:
        return None
    known = {recipe: url for _, _, recipe, url in browser_pages(meta["name"], meta["region"])}
    known |= {source["adapter"]: source["url"] for source in automatic_sources(city)}
    known["realtor"] = f"https://www.realtor.com/apartments/{re.sub(r'[^A-Za-z]+', '-', meta['name'])}_{meta['region']}"
    return later_page(site, known[site], number) if site in known else None


def later_page(site: str, first: str, number: int) -> str | None:
    """A later page of the same results, or the first one itself."""
    if number == 1:
        return first
    return _LATER[site].format(first, number) if site in _LATER else None


def read_city(window: Window, city: str, sites: list[str], pages: int, folder: Path, save: Callable[[list[dict]], None],
              say: Callable[[str], None] = print, pace: tuple[float, float] = PACE, *, progress: dict | None = None,
              checkpoint: Callable[[dict], None] = lambda _: None) -> dict:
    """Save each page and its next page number before loading more results."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    report = progress if progress is not None else {}
    leave_check_open = False

    def finish_page(entry):
        pending = entry["pending"]
        if pending["rows"]:
            save(pending["rows"])
        entry.update(pending["progress"])
        del entry["pending"]
        checkpoint(report)

    for site in sites:
        if site not in report:
            report[site] = {"homes": 0, "site_total": None, "pages": 0, "next_page": 1, "status": "running", "message": ""}
        entry = report[site]
        if "pending" in entry:
            finish_page(entry)
        number = entry["next_page"]
        if entry["status"] == "refused":
            say(f"{SITE_NAMES[site]} refused earlier, so Goldblum left it alone. To ask again another day, use a new workspace.")
            continue
        if number is None or number > pages:
            continue
        first = city_page(city, site, number)
        if not first:
            entry.update(status="no page for this city", next_page=None)
            checkpoint(report)
            continue
        initial_page = None
        if entry["status"] == "waiting":
            initial_page = window.verified_page(first)
            if initial_page is None and window.shows(first):
                say(f"{SITE_NAMES[site]} is still waiting for a person in the Goldblum Chrome window.")
                window.keep_open = True
                continue  # With that window closed there is nothing left to answer, so the page is opened again.
        elif leave_check_open:
            window.new_tab()
        leave_check_open = False
        following, empty_result = None, False

        def more(url, page):
            nonlocal following
            current = entry["next_page"]
            site_pages = page.get("pages")
            following = (current + 1 if page.get("homes") and (site_pages is None or current < site_pages)
                         and city_page(city, site, current + 1) else None)
            return [city_page(city, site, following)] if following is not None and following <= pages else []

        def keep(url, page, left):
            nonlocal empty_result
            homes = page.get("homes") or []
            empty_result = not homes and bool(page.get("total") or entry["site_total"])
            if empty_result:
                (folder / f"{site}-empty-{entry['next_page']}.html").write_text(
                    window.run("document.documentElement.outerHTML") or "", encoding="utf-8")
                return
            saved_page = folder / f"{site}-{entry['next_page']}.html"
            temp = saved_page.with_suffix(".tmp")
            temp.write_text(window.run("document.documentElement.outerHTML") or "", encoding="utf-8")
            temp.replace(saved_page)
            observed = datetime.fromtimestamp(saved_page.stat().st_mtime, timezone.utc).isoformat()
            entry["pending"] = {
                "rows": to_rows(site, homes, f"{site}-window", observed),
                "progress": {"pages": entry["pages"] + 1, "homes": entry["homes"] + len(homes),
                             "site_total": page.get("total") if page.get("total") is not None else entry["site_total"],
                             "next_page": following},
            }
            checkpoint(report)
            finish_page(entry)

        entry.update(status="running", message="")
        checkpoint(report)
        result = read_pages(window, [first], keep, say, more, pace=pace, initial_page=initial_page)
        entry.update(status="stopped" if empty_result else result["status"],
                     message="The site reported results but returned no listing cards on this page" if empty_result else result["message"])
        checkpoint(report)
        if result["status"] in ("waiting", "refused"):
            (folder / f"{site}-{result['status']}.html").write_text(
                window.run("document.documentElement.outerHTML") or "", encoding="utf-8")
        leave_check_open = result["status"] == "waiting"
        if leave_check_open:
            window.keep_open = True
        say(f"{SITE_NAMES[site]}: {entry['pages']} pages, {entry['homes']} homes, "
            f"{entry['site_total'] or 'unknown'} on the site ({entry['status']})")
    return report


def _low(text: object):
    text = str(text or "").strip().lower()
    return 0 if text.startswith("studio") else base._number((re.match(r"[\d.]+", text.replace(",", "")) or [None])[0])


_KIND = re.compile(r"(?:(?:active|apartment|building|condo|house|home|townhouse|townhome|unit|room|studio|multi-?family)s?(?: building)? )?for (?:rent|lease)", re.I)  # says nothing the list doesn't


def to_rows(site: str, homes: list[dict], source: str, observed_at: str) -> list[dict]:
    """The reader's homes as Goldblum listings: a building with prices per size becomes one row for each size."""
    rows = []
    for home in homes:
        address, unit = base._extract_unit(home.get("address") or None)
        # Zillow lists some sizes in a building under an id of its own, "#Ed609cd90", where the unit would be.
        invented = bool(unit and re.fullmatch(r"(?=.*\d)(?=.*[a-f])[0-9a-f]{8,}", unit, re.I))
        if invented:
            address, unit = re.sub(rf"\s*(?:#|unit|apt)\s*{unit}\b", "", address, flags=re.I), None
        sizes = home.get("sizes") or []
        bed_label = str(home.get("beds") or "")
        bed_range = "-" in bed_label or "–" in bed_label or bed_label.endswith("+")
        ranged = bed_range or home.get("building")
        property_facts = home.get("property_facts")
        baths, sqft = str(home.get("baths") or ""), str(home.get("sqft") or "")
        bath_range, sqft_range = re.search(r"[-–+]", baths), re.search(r"[-–+]", sqft)
        for beds, rent in sizes or [(_low(home.get("beds")) if home.get("beds") else None, base._money(home.get("price") or ""))]:
            plan = bool(sizes) or bool(ranged)
            lowest = None
            if (bed_range or ranged and not property_facts) and not sizes:
                # Only a range is known, so no one size may be claimed, nor the smallest home's price for a larger one.
                beds, rent, lowest = None, None, rent
            if sizes:
                notes = "Lowest price for this size" if rent is not None else None
            else:
                notes = f"The site shows only a range for this building: {bed_label or 'several'} beds" + (f", from ${lowest:,.0f}" if lowest else "") if beds is None and plan else None
            if property_facts:
                notes = ". ".join(filter(None, (
                    notes, f"Advertised rent {home['price_label']}" if home.get("price_label") else None,
                    f"Advertised bathrooms {baths}" if bath_range else None,
                    f"Advertised square feet {sqft}" if sqft_range else None,
                ))) or None
            row = base._listing(
                source=source, provider_id=f"{home['id']}-{beds}bed" if sizes else str(home["id"]), url=home.get("url"), title=None if _KIND.fullmatch(home.get("name") or "") else home.get("name") or None,
                address=address, unit=None if plan else unit, grain="floorplan" if sizes or invented else "property" if plan else "unit", rent=rent or None,
                bedrooms=beds, bathrooms=None if (plan and not property_facts) or bath_range else _low(baths) or None,
                sqft=None if (plan and not property_facts) or sqft_range else _low(sqft) or None,
                photo_url=home.get("photo"), pets=home.get("pets"), parking=home.get("parking"),
                available_date=str(home.get("available") or "")[:10] or None, property_type="apartment", observed_at=observed_at,
                notes=notes)
            row["lat"], row["lon"] = home.get("lat"), home.get("lon")
            row["parser_version"] = f"{site}-window-v1"
            row["photos"] = home.get("photos")
            if home.get("room"):  # Said in the title, which is where saved rows are read again for it.
                row["title"] = f"Room for rent: {home.get('name') or address}"
                mark_room_ad(row)
            rows.append(row)
    return rows


__all__ = ["NoChrome", "SITES", "Window", "city_page", "find_chrome", "later_page", "read_city", "read_pages", "to_rows"]
