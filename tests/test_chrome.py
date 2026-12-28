"""The Chrome window, driven for real against made-up pages on this computer. Skipped where there is no Chrome to use."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from housing import chrome

TEST_CHROME = Path.home() / ".local/share/chrome-agents/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"


class RowTests(unittest.TestCase):
    def test_sizes_become_rows_and_a_bare_range_claims_no_size(self) -> None:
        homes = [{"id": "a", "address": "1 Elm St, Chicago, IL 60601", "sizes": [[0, 1100], [1, 1400]], "beds": "studio"},
                 {"id": "b", "address": "2 Elm St #3, Chicago, IL 60601", "sizes": [], "beds": "2", "baths": "1", "sqft": "0", "price": "$2,000"},
                 {"id": "c", "address": "3 Elm St, Chicago, IL 60601", "sizes": [], "beds": "1-3", "baths": "1-2", "sqft": "574-1,095", "price": "$3,163"}]
        rows = chrome.to_rows("redfin", homes, "redfin", "2026-12-28T00:00:00+00:00")
        self.assertEqual([(r["source_id"], r["grain"], r["bedrooms"], r["rent"], r["unit"], r["sqft"]) for r in rows], [
            ("a-0bed", "floorplan", 0, 1100, None, None), ("a-1bed", "floorplan", 1, 1400, None, None),
            ("b", "unit", 2, 2000, "3", None), ("c", "property", None, None, None, None)])


class PageTests(unittest.TestCase):
    def test_every_site_has_a_chicago_page(self) -> None:
        self.assertEqual({site: chrome.city_page("Chicago, IL", site, 2) or chrome.city_page("Chicago, IL", site) for site in chrome.SITES}, {
            "redfin": "https://www.redfin.com/city/29470/IL/Chicago/rentals/page-2", "apartments": "https://www.apartments.com/chicago-il/2/",
            "rentcafe": "https://www.rentcafe.com/apartments-for-rent/chicago-il/", "zillow": "https://www.zillow.com/chicago-il/rentals/2_p/",
            "zumper": "https://www.zumper.com/apartments-for-rent/chicago-il?page=2", "realtor": "https://www.realtor.com/apartments/Chicago_IL"})
        self.assertIsNone(chrome.city_page("Leeds, UK", "zillow"))


@unittest.skipUnless(TEST_CHROME.exists() or os.environ.get("GOLDBLUM_CHROME"), "no Chrome for tests")
class WindowTests(unittest.TestCase):
    def setUp(self) -> None:
        answered = self.answered = threading.Event()

        class Pages(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/no":
                    body = "<title>Access Denied</title>You don't have permission to access this page"
                elif self.path == "/check" and not answered.is_set():
                    body = "<title>Access to this page has been denied</title>Press & Hold to confirm you are a human<script>setTimeout(()=>location.reload(),300)</script>"
                else:
                    body = "<title>Homes</title>Plenty of homes"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Pages)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.site = f"http://127.0.0.1:{self.server.server_port}"
        self.folder = tempfile.TemporaryDirectory()
        self.window = chrome.Window(Path(self.folder.name) / "p", os.environ.get("GOLDBLUM_CHROME") or str(TEST_CHROME), ("--headless=new",))

    def tearDown(self) -> None:
        self.window.close()
        self.server.shutdown()
        self.server.server_close()
        self.folder.cleanup()

    def test_it_waits_for_the_person_then_carries_on(self) -> None:
        said, pages = [], []

        def say(text):
            said.append(text)
            threading.Timer(1, self.answered.set).start()  # The person answers a second later.

        result = chrome.read_pages(self.window, [f"{self.site}/check", f"{self.site}/two"], lambda url, page, left: pages.append((url.rsplit("/", 1)[1], len(left))),
                                   say, wait_for_person=20, pace=(0, 0.1))
        self.assertEqual((result["status"], pages), ("done", [("check", 1), ("two", 0)]))
        self.assertIn("asking for a person", said[0])

    def test_an_unanswered_check_stops_the_site_and_keeps_its_place(self) -> None:
        result = chrome.read_pages(self.window, [f"{self.site}/check", f"{self.site}/two"], lambda *_: self.fail("read past a check"),
                                   lambda _: None, wait_for_person=1, pace=(0, 0.1))
        self.assertEqual((result["status"], [u.rsplit("/", 1)[1] for u in result["left"]]), ("waiting", ["check", "two"]))

    def test_a_refusal_is_final(self) -> None:
        result = chrome.read_pages(self.window, [f"{self.site}/no", f"{self.site}/two"], lambda *_: self.fail("read past a refusal"),
                                   lambda _: self.fail("nobody was asked anything"), pace=(0, 0.1))
        self.assertEqual((result["status"], result["pages"]), ("refused", 0))

    def test_a_site_is_read_page_by_page_and_its_pages_are_kept(self) -> None:
        rows, kept = [], Path(self.folder.name) / "kept"
        homes = {"check": False, "pages": 2, "total": 2, "homes": [{"id": "a", "address": "1 Elm St, Chicago, IL 60601", "beds": "2", "price": "$2,000"}]}
        with mock.patch.object(chrome, "city_page", lambda city, site, number=1: f"{self.site}/{number}"), mock.patch.object(chrome, "read_page", lambda window: homes):
            report = chrome.read_city(self.window, "Chicago, IL", ["zillow"], 9, kept, rows.extend, lambda _: None, (0, 0.1))
        self.assertEqual((report["zillow"]["status"], report["zillow"]["pages"], report["zillow"]["homes"], len(rows)), ("done", 2, 2, 2))
        self.assertIn("Plenty of homes", (kept / "zillow-2.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
