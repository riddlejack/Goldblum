"""The Chrome window, driven for real against made-up pages on this computer. Skipped where there is no Chrome to use."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from housing import chrome
from housing.adverts import ROOM_TAG, tidy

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

    def test_an_id_the_site_made_up_is_not_a_unit(self) -> None:
        homes = [{"id": n, "address": f"633 S Elm St {unit}, Chicago, IL 60605", "beds": "4", "price": "$1,645"} for n, unit in enumerate(("#Ed609cd90", "#1204", "Unit 12345678"))]
        rows = chrome.to_rows("zillow", homes, "s", "2026-12-28T00:00:00+00:00")
        self.assertEqual([(r["address"], r["unit"], r["grain"]) for r in rows], [
            ("633 S Elm St, Chicago, IL 60605", None, "floorplan"), ("633 S Elm St #1204, Chicago, IL 60605", "1204", "unit"), ("633 S Elm St Unit 12345678, Chicago, IL 60605", "12345678", "unit")])

    def test_a_room_ad_does_not_price_the_whole_home(self) -> None:
        row, = chrome.to_rows("apartments", [{"id": "r", "name": "5 Elm St", "address": "5 Elm St, Chicago, IL 60601", "beds": "4", "price": "$950", "room": True}],
                              "s", "2026-01-01T00:00:00+00:00")
        again, = tidy([dict(row)])
        self.assertEqual((again["rent"], again["amenities"]), (None, [ROOM_TAG]))

    def test_an_unanswered_check_is_opened_again_only_once_its_window_is_gone(self) -> None:
        homes = {"check": False, "pages": 1, "total": 1, "homes": [{"id": "a", "address": "1 Elm St"}]}
        for still_open in (True, False):
            window = mock.Mock(verified_page=mock.Mock(return_value=None), shows=mock.Mock(return_value=still_open), run=mock.Mock(return_value="<html>"))
            progress = {"zillow": {"homes": 0, "site_total": None, "pages": 0, "next_page": 1, "status": "waiting", "message": ""}}
            with tempfile.TemporaryDirectory() as folder, mock.patch.object(chrome, "read_page", return_value=homes):
                report = chrome.read_city(window, "Chicago, IL", ["zillow"], 1, Path(folder), lambda rows: None, lambda text: None, (0, 0), progress=progress)
            self.assertEqual((window.open.called, report["zillow"]["pages"]), (not still_open, 0 if still_open else 1))

    def test_resuming_never_asks_a_site_that_refused(self) -> None:
        window, said = mock.Mock(), []
        progress = {"zillow": {"homes": 0, "site_total": None, "pages": 0, "next_page": 1, "status": "refused", "message": ""}}
        with tempfile.TemporaryDirectory() as folder:
            chrome.read_city(window, "Chicago, IL", ["zillow"], 5, Path(folder), lambda rows: None, said.append, (0, 0), progress=progress)
        self.assertFalse(window.open.called)
        self.assertIn("refused", said[0])


class StartTests(unittest.TestCase):
    def test_a_port_file_chrome_is_still_writing_is_read_again_later(self) -> None:
        file = mock.Mock()
        file.read_text.side_effect = [FileNotFoundError(), PermissionError(), "9222", "9222\n/devtools/browser/a"]
        self.assertEqual([chrome.Window._ready(file) for _ in range(4)], [False, False, False, True])


class PageTests(unittest.TestCase):
    def test_every_site_has_a_chicago_page(self) -> None:
        self.assertEqual({site: chrome.city_page("Chicago, IL", site, 2) or chrome.city_page("Chicago, IL", site) for site in chrome.SITES}, {
            "redfin": "https://www.redfin.com/city/29470/IL/Chicago/rentals/page-2", "apartments": "https://www.apartments.com/chicago-il/2/",
            "rentcafe": "https://www.rentcafe.com/apartments-for-rent/chicago-il/?page=2", "zillow": "https://www.zillow.com/chicago-il/rentals/2_p/",
            "zumper": "https://www.zumper.com/apartments-for-rent/chicago-il?page=2", "realtor": "https://www.realtor.com/apartments/Chicago_IL/pg-2"})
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
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # on Windows, Chrome holds its files a moment longer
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

    def read_markup(self, host, markup):
        self.window.run(f"document.body.innerHTML = {json.dumps(markup)}")
        reader = files("housing").joinpath("site_reader.js").read_text(encoding="utf-8")
        return self.window.run(reader.replace('location.hostname.replace(/^www\\./, "")', json.dumps(host), 1))

    def test_rentcafe_reads_building_cards_without_guessing_unit_facts(self):
        page = self.read_markup("rentcafe.com", """
          <span class="rental-count">1,234 Rentals Available</span>
          <div id="paginationContainer"><a aria-label="Page 20" href="?page=20">20</a></div>
          <div id="listings">
            <article class="listing-details" data-value="12"><img src="https://cdngeneral.rentcafe.com/2/1.jpg?width=480">
              <div class="listing-name"><a href="https://www.rentcafe.com/apartments/example/">Birch Court</a></div>
              <div class="listing-address"><span itemprop="streetAddress">10 Birch Ct</span>
                <span itemprop="addressLocality">Chicago</span><span itemprop="addressRegion">IL</span>
                <span itemprop="postalCode">60601</span></div>
              <div class="listing-bed-price">
                <div><span class="listing-bed">Studio</span><span class="listing-price">$1,840+</span></div>
                <div><span class="listing-bed">2 bd</span><span class="listing-price">Ask for pricing</span></div>
              </div>
            </article>
            <article class="listing-details" id="12-clone" data-value="12">
              <div class="listing-name"><a href="https://www.rentcafe.com/apartments/example/">Birch Court</a></div>
            </article>
            <article class="listing-details" data-value="13">
              <div class="listing-name"><a href="https://www.rentcafe.com/housing/example/">Oak Flats</a></div>
              <div class="listing-bed-price"><span class="listing-price">Ask for pricing</span></div>
            </article>
          </div>""")
        self.assertEqual((page["total"], page["pages"], len(page["homes"])), (1234, 20, 2))
        rows = chrome.to_rows("rentcafe", page["homes"], "rentcafe-window", "2026-12-28T00:00:00+00:00")
        self.assertEqual([(r["source_id"], r["bedrooms"], r["rent"], r["bathrooms"], r["sqft"]) for r in rows],
                         [("12-0bed", 0, 1840, None, None), ("12-2bed", 2, None, None, None), ("13", None, None, None, None)])
        self.assertEqual(rows[0]["address"], "10 Birch Ct, Chicago, IL 60601")
        self.assertEqual(rows[0]["url"], "https://www.rentcafe.com/apartments/example/")
        self.assertEqual([r["photo_url"] for r in rows], ["https://cdngeneral.rentcafe.com/2/1.jpg?width=480"] * 2 + [None])

    def test_realtor_combines_card_facts_with_the_public_listing_list(self):
        page = self.read_markup("realtor.com", """
          <span data-testid="total-results">1,800</span>
          <nav data-testid="pagination">
            <a href="/apartments/Chicago_IL/pg-2" aria-label="Go to next page">Next</a>
            <a href="/apartments/Chicago_IL/pg-30">30</a>
          </nav>
          <script type="application/ld+json">[{"@type":"CollectionPage","mainEntity":{"itemListElement":[
            {"url":"https://www.realtor.com/rentals/details/birch_M12345-67890","name":"21 Birch Ct, Chicago, IL 60601","image":"https://ar.rdcpix.com/1c-f2s.jpg"},
            {"url":"https://www.realtor.com/rentals/details/oak_M11111-22222","name":"11 Oak Pl Unit 3, Chicago, IL 60602",
             "offers":{"price":"1234"},"mainEntity":{"numberOfBedrooms":0,"floorSize":{"value":580,"unitCode":"FTK"}}}
          ]}}]</script>
          <div data-testid="property-list">
            <div data-testid="property-card">
              <a href="https://www.realtor.com/rentals/details/birch_M12345-67890">Birch</a>
              <div data-rui="Price">$1,500 - $2,000</div>
              <div data-testid="property-meta-beds"><span data-testid="meta-value">1 - 2</span></div>
              <div data-testid="property-meta-baths"><span data-testid="meta-value">1.5</span></div>
              <div data-testid="property-meta-sqft"><span data-testid="meta-value">800 - 900</span></div>
              <div class="tov_ellipsis max-w_100%">Birch Flats</div>
              <div class="tov_ellipsis max-w_100%">21 Birch Ct, Chicago, IL 60601</div>
            </div>
          </div>""")
        self.assertEqual((page["total"], page["pages"], len(page["homes"])), (1800, 30, 2))
        self.assertTrue(page["next"].endswith("/apartments/Chicago_IL/pg-2"))
        rows = chrome.to_rows("realtor", page["homes"], "realtor-window", "2026-12-28T00:00:00+00:00")
        self.assertEqual([(r["source_id"], r["bedrooms"], r["rent"], r["bathrooms"], r["sqft"]) for r in rows],
                         [("M12345-67890", None, None, 1.5, None), ("M11111-22222", 0, 1234, None, 580)])
        self.assertEqual(rows[0]["address"], "21 Birch Ct, Chicago, IL 60601")
        self.assertEqual([r["photo_url"] for r in rows], ["https://ar.rdcpix.com/1c-f2od-w480_h360.webp", None])
        self.assertIn("$1,500 - $2,000", rows[0]["notes"])
        self.assertIn("800 - 900", rows[0]["notes"])
        self.assertEqual(chrome.to_rows("realtor", [page["homes"][1] | {"sqft": "1,200"}],
                                        "realtor-window", "2026-12-28T00:00:00+00:00")[0]["sqft"], 1200)

    def test_zumper_photo_comes_from_either_form_of_its_page_data(self):
        listing = {"address": "1 Elm St", "city": "Chicago", "state": "IL", "zipcode": "60601", "lat": 41.9, "lng": -87.6, "min_price": 2000,
                   "min_bedrooms": 2, "max_bedrooms": 2, "url": "https://www.zumper.com/listings/1p"}
        homes = [listing | {"listing_id": 1, "image_ids": [7, 8]}, listing | {"listing_id": 2}, listing | {
            "listing_id": 3, "media": [{"mediaType": 2, "url": "https://img.zumpercdn.com/video"}, {"mediaType": 1, "url": "https://img.zumpercdn.com/9/1280x960"}]}]
        state = json.dumps({"currentSearch": {"listables": {"matching": 3, "featured": [], "listables": homes}}})
        page = self.read_markup("zumper.com", f"<script>window.__PRELOADED_STATE__ = {state};</script>")
        rows = chrome.to_rows("zumper", page["homes"], "zumper-window", "2026-12-28T00:00:00+00:00")
        self.assertEqual([r["photo_url"] for r in rows], ["https://img.zumpercdn.com/7/1280x960", None, "https://img.zumpercdn.com/9/1280x960"])
        self.assertEqual([len(r["photos"]) for r in rows], [2, 0, 0])

    def test_redfin_photos_are_all_named_from_its_page_data(self):
        home = "0a1b2c3d-0000-1111-2222-333344445555"
        photo = f"https://ssl.cdn-redfin.com/photo/rent/{home}/islphoto/genIsl"
        data = json.dumps({"homeData": {"photosInfo": {"photoRanges": [{"startPos": 0, "endPos": 1, "version": "2"}, {"startPos": 2, "endPos": 4, "version": "3"}]}}, "rentalExtension": {"rentalId": home}}, indent=1)
        card = f'<div class="bp-Homecard"><a href="https://www.redfin.com/IL/Chicago/1-Elm-St/home/{{}}">1 Elm St</a>{{}}<p>$2,000/mo</p></div>'
        page = self.read_markup("redfin.com", card.format(1, f'<img src="{photo}.0_2.webp">') + card.format(2, "") + f"<script>x({json.dumps(data)})</script>")
        self.assertEqual([h["photos"] for h in page["homes"]], [[f"{photo}.{n}_{2 if n < 2 else 3}.webp" for n in range(5)], []])

    def test_zumper_half_pages_are_completed_from_the_pages_own_store(self):
        homes = [{"listing_id": n, "address": f"{n} Elm St", "city": "Chicago", "state": "IL", "url": f"https://www.zumper.com/listings/{n}p"} for n in range(1, 51)]
        lists = {"matching": 90, "featured": [], "listables": homes[:25]}
        markup = f"<div id=app>Showing 1 - 50 of 90 results</div><script>window.__PRELOADED_STATE__ = {json.dumps({'currentSearch': {'listables': lists}})};</script>"
        self.window.run("window.scrolls = 0; window.addEventListener('scroll', () => { window.scrolls += 1; })")
        page = self.read_markup("zumper.com", markup)
        self.assertEqual((len(page["homes"]), page["pages"], page["short"]), (25, 2, True))
        self.assertEqual(self.window.run("window.scrolls"), 1)  # the page fetches its other half at the first scroll
        full = {"currentSearch": {"listables": {**lists, "listables": homes}}}
        self.window.run("document.querySelector('#app').__reactContainer$x = {memoizedProps: {}, child: {memoizedProps: {store: {getState: () => (" + json.dumps(full) + ")}}}}")
        reader = files("housing").joinpath("site_reader.js").read_text(encoding="utf-8")
        page = self.window.run(reader.replace('location.hostname.replace(/^www\\./, "")', '"zumper.com"', 1))
        self.assertEqual((len(page["homes"]), page["pages"], page["total"]), (50, 2, 90))
        self.assertNotIn("short", page)

    def test_realtor_unblock_page_is_a_refusal(self):
        page = self.read_markup("realtor.com", """
          <h1>This is taking longer than usual</h1>
          <div class="disclaimer"><a href="mailto:unblockrequest@realtor.com">Contact us</a>
            at unblockrequest@realtor.com</div>""")
        self.assertEqual(page, {"refused": True, "homes": []})

    def test_a_larger_page_limit_resumes_at_the_next_unread_page(self):
        rows, progress = [], {}
        kept = Path(self.folder.name) / "resume"
        homes = {"check": False, "pages": 3, "total": 3,
                 "homes": [{"id": "a", "address": "1 Elm St, Chicago, IL 60601", "beds": "2", "price": "$2,000"}]}
        with mock.patch.object(chrome, "city_page", lambda city, site, number=1: f"{self.site}/{number}"), mock.patch.object(chrome, "read_page", return_value=homes):
            chrome.read_city(self.window, "Chicago, IL", ["zillow"], 1, kept, rows.extend,
                             lambda _: None, (0, 0), progress=progress)
            self.assertEqual(progress["zillow"]["next_page"], 2)
            chrome.read_city(self.window, "Chicago, IL", ["zillow"], 3, kept, rows.extend,
                             lambda _: None, (0, 0), progress=progress)
        self.assertEqual((progress["zillow"]["pages"], progress["zillow"]["next_page"], len(rows)), (3, None, 3))

    def test_resume_replays_a_prepared_page_without_opening_it_again(self):
        kept = Path(self.folder.name) / "interrupted"
        progress, loaded = {}, []
        homes = {"check": False, "pages": 2, "total": 2, "homes": [{"id": "a", "address": "1 Elm St"}]}

        def interrupted(_):
            raise RuntimeError("stopped during import")

        with mock.patch.object(chrome, "city_page", lambda city, site, number=1: f"{self.site}/{number}"), mock.patch.object(chrome, "read_page", return_value=homes):
            with mock.patch.object(self.window, "open", wraps=self.window.open) as open_page:
                with self.assertRaisesRegex(RuntimeError, "stopped during import"):
                    chrome.read_city(self.window, "Chicago, IL", ["zillow"], 2, kept, interrupted,
                                     lambda _: None, (0, 0), progress=progress)
                prepared = progress["zillow"]["pending"]["rows"]
                chrome.read_city(self.window, "Chicago, IL", ["zillow"], 2, kept, loaded.extend,
                                 lambda _: None, (0, 0), progress=progress)
                self.assertEqual([call.args[0] for call in open_page.call_args_list], [f"{self.site}/1", f"{self.site}/2"])
        self.assertEqual(loaded[0], prepared[0])
        self.assertEqual(progress["zillow"]["pages"], 2)

    def test_empty_response_with_results_keeps_the_current_page(self):
        kept = Path(self.folder.name) / "empty"
        progress, rows = {}, []
        empty = {"check": False, "pages": 1, "total": 1, "homes": []}
        filled = empty | {"homes": [{"id": "a", "address": "1 Elm St"}]}
        with mock.patch.object(chrome, "city_page", lambda city, site, number=1: f"{self.site}/{number}"), mock.patch.object(chrome, "read_page", side_effect=[empty, filled]):
            chrome.read_city(self.window, "Chicago, IL", ["zillow"], 1, kept, rows.extend,
                             lambda _: None, (0, 0), progress=progress)
            self.assertEqual((progress["zillow"]["status"], progress["zillow"]["next_page"]), ("stopped", 1))
            chrome.read_city(self.window, "Chicago, IL", ["zillow"], 1, kept, rows.extend,
                             lambda _: None, (0, 0), progress=progress)
        self.assertEqual((progress["zillow"]["status"], progress["zillow"]["next_page"], len(rows)), ("done", None, 1))

    def test_a_site_is_read_page_by_page_and_its_pages_are_kept(self) -> None:
        rows, kept = [], Path(self.folder.name) / "kept"
        homes = {"check": False, "pages": 2, "total": 2, "homes": [{"id": "a", "address": "1 Elm St, Chicago, IL 60601", "beds": "2", "price": "$2,000"}]}
        with mock.patch.object(chrome, "city_page", lambda city, site, number=1: f"{self.site}/{number}"), mock.patch.object(chrome, "read_page", lambda window: homes):
            report = chrome.read_city(self.window, "Chicago, IL", ["zillow"], 9, kept, rows.extend, lambda _: None, (0, 0.1))
        self.assertEqual((report["zillow"]["status"], report["zillow"]["pages"], report["zillow"]["homes"], len(rows)), ("done", 2, 2, 2))
        self.assertIn("Plenty of homes", (kept / "zillow-2.html").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
