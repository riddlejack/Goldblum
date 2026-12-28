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
from urllib.parse import urlsplit

from . import collectors as base

PACE = (3.0, 5.0)
WAIT_FOR_PERSON = 15 * 60
SITES = ("redfin", "apartments", "rentcafe", "zillow", "zumper", "realtor")
SITE_NAMES = {"redfin": "Redfin", "apartments": "Apartments.com", "rentcafe": "RentCafe", "zillow": "Zillow", "zumper": "Zumper", "realtor": "Realtor.com"}
# How each site writes its later pages. RentCafe's and Realtor.com's are not known yet, so only their first page is read.
_LATER = {"redfin": "{}/page-{}", "apartments": "{}{}/", "zillow": "{}{}_p/", "zumper": "{}?page={}"}
_PLACES = {
    "darwin": ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"],
    "win32": [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe", r"%LocalAppData%\Google\Chrome\Application\chrome.exe"],
}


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

    def __init__(self, profile: Path, chrome: str | None = None, extra: tuple[str, ...] = ()):
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        port_file = profile / "DevToolsActivePort"
        port_file.unlink(missing_ok=True)
        self.process = subprocess.Popen(
            [chrome or find_chrome(), f"--user-data-dir={profile}", "--remote-debugging-port=0", "--no-first-run",
             "--no-default-browser-check", "--mute-audio", "--window-size=1200,850", *extra, "about:blank"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 30
            while not (port_file.exists() and len(port_file.read_text().split()) == 2):
                if time.monotonic() > deadline or self.process.poll() is not None:
                    raise NoChrome("Chrome opened but did not answer. Close Goldblum's Chrome window and try again.")
                time.sleep(0.2)
            port, path = port_file.read_text().split()
            self.number, self.socket = 0, _Socket(f"ws://127.0.0.1:{port}{path}")
            page = next(t for t in self._ask("Target.getTargets")["targetInfos"] if t["type"] == "page")
            self.session = self._ask("Target.attachToTarget", {"targetId": page["targetId"], "flatten": True})["sessionId"]
        except BaseException:
            self.process.terminate()
            raise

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

    def close(self) -> None:
        try:
            self._ask("Browser.close")
        except (OSError, RuntimeError):
            pass
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.terminate()


def read_page(window: Window) -> dict:
    return window.run(files("housing").joinpath("site_reader.js").read_text(encoding="utf-8")) or {"check": False, "homes": []}


def read_pages(window: Window, urls: list[str], on_page: Callable[[str, dict, list[str]], None], say: Callable[[str], None] = print,
               more: Callable[[str, dict], list[str]] = lambda url, page: [], wait_for_person: float = WAIT_FOR_PERSON,
               pace: tuple[float, float] = PACE) -> dict:
    """Read each address in turn, telling ``on_page`` what it held and what is left. Stops at a refusal or an unanswered check."""
    queue, seen, done, empty = list(urls), set(), 0, 0
    while queue:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        window.open(url)
        time.sleep(random.uniform(*pace))
        page = read_page(window)
        site = urlsplit(url).hostname
        if page.get("refused"):
            return {"status": "refused", "pages": done, "left": [url, *queue], "message": f"{site} refused, so Goldblum left it alone"}
        if page.get("check"):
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
            if not page.get("homes"):  # Answering often lands on another page, so ask for the one that was wanted.
                window.open(url)
                time.sleep(random.uniform(*pace))
                page = read_page(window)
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
    if number > 1:
        return _LATER[site].format(known[site], number) if site in known and site in _LATER else None
    return known.get(site)


def read_city(window: Window, city: str, sites: list[str], pages: int, folder: Path, save: Callable[[list[dict]], None],
              say: Callable[[str], None] = print, pace: tuple[float, float] = PACE) -> dict:
    """Read up to ``pages`` result pages of each site, saving homes page by page, with each page kept in ``folder`` so its layout can be checked."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    report = {}
    for site in sites:
        said = {"homes": 0, "site_total": None}
        read: list[str] = []

        def more(url, page):
            last = min(pages, page.get("pages") or pages)
            following = city_page(city, site, len(read) + 2) if len(read) + 1 < last and page.get("homes") else None
            return [following] if following else []

        def keep(url, page, left):
            read.append(url)
            (folder / f"{site}-{len(read)}.html").write_text(window.run("document.documentElement.outerHTML") or "", encoding="utf-8")
            homes = page.get("homes") or []
            if homes:
                save(to_rows(site, homes, f"{site}-window", datetime.now(timezone.utc).isoformat()))
            said["homes"] += len(homes)
            said["site_total"] = page.get("total") or said["site_total"]

        first = city_page(city, site)
        result = read_pages(window, [first], keep, say, more, pace=pace) if first else {"status": "no page for this city", "pages": 0, "message": ""}
        report[site] = {**said, **{key: result[key] for key in ("status", "pages", "message")}}
        say(f"{SITE_NAMES[site]}: {result['pages']} pages, {said['homes']} homes, {said['site_total'] or 'unknown'} on the site ({result['status']})")
    return report


def _low(text: object):
    text = str(text or "").strip().lower()
    return 0 if text.startswith("studio") else base._number((re.match(r"[\d,.]+", text) or [None])[0])


def to_rows(site: str, homes: list[dict], source: str, observed_at: str) -> list[dict]:
    """The reader's homes as Goldblum listings: a building with prices per size becomes one row for each size."""
    rows = []
    for home in homes:
        address, unit = base._extract_unit(home.get("address") or None)
        sizes = home.get("sizes") or []
        ranged = "-" in str(home.get("beds") or "") or home.get("building")
        for beds, rent in sizes or [(_low(home.get("beds")) if home.get("beds") else None, base._money(home.get("price") or ""))]:
            plan = bool(sizes) or bool(ranged)
            lowest = None
            if ranged and not sizes:
                # Only a range is known, so no one size may be claimed, nor the smallest home's price for a larger one.
                beds, rent, lowest = None, None, rent
            row = base._listing(
                source=source, provider_id=f"{home['id']}-{beds}bed" if sizes else str(home["id"]), url=home.get("url"), title=home.get("name") or None,
                address=address, unit=None if plan else unit, grain="floorplan" if sizes else "property" if plan else "unit", rent=rent or None,
                bedrooms=beds, bathrooms=None if plan or "-" in str(home.get("baths")) else _low(home.get("baths")) or None,
                sqft=None if plan or "-" in str(home.get("sqft")) else _low(home.get("sqft")) or None, pets=home.get("pets"), parking=home.get("parking"),
                available_date=str(home.get("available") or "")[:10] or None, property_type="apartment", observed_at=observed_at,
                notes="Lowest price for this size" if sizes else f"The site shows only a range for this building: {home.get('beds')} beds" + (f", from ${lowest:,.0f}" if lowest else "") if plan else None)
            row["lat"], row["lon"] = home.get("lat"), home.get("lon")
            row["parser_version"] = f"{site}-window-v1"
            rows.append(row)
    return rows


__all__ = ["NoChrome", "SITES", "Window", "city_page", "find_chrome", "read_city", "read_pages", "to_rows"]
