"""Sites read in the person's own Chrome: what each answer leads to, then the real extension against made-up sites."""
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import shutil
import ssl
import subprocess
import threading
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from housing import chrome, cli, your_chrome
from housing.collectors import _extract_unit
from housing.config import default_config, load_config, save_config
from housing.server import Handler
from housing.store import Store


def home(number, **extra):
    return {"id": str(number), "url": f"https://www.zillow.com/homedetails/{number}", "name": "", "address": f"{number} N Clark St, Chicago, IL 60610", "lat": 41.9, "lon": -87.63,
            "sizes": [], "price": "$2,000", "beds": "3 bds", "baths": "2", "sqft": "900", **extra}


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "workspace")
    save_config(store.workspace, default_config("Chicago, IL"))
    cli.setup(store, "Chicago, IL", {"min_bedrooms": 3, "max_rent": 3900})
    return store


def first(store, site):
    return next(row for row in your_chrome.plan(store)["sites"] if row["site"] == site)


CITY = {"regionSelection": [{"regionId": 17426, "regionType": 6}], "mapBounds": {"west": -88.1, "east": -87.3, "south": 41.5, "north": 42.1}}


def asked(url):
    """The limits and place a Zillow address holds."""
    state = json.loads(parse_qs(urlsplit(url).query)["searchQueryState"][0])
    return state["filterState"].get("beds"), state["filterState"].get("mp"), state.get("regionSelection"), state["pagination"]


def test_each_page_is_saved_and_leads_to_the_next(store):
    take = lambda url, **page: your_chrome.take(store, {"site": "zillow", "url": url, "page": page})
    ready = first(store, "zillow")
    assert ready["url"] == "https://www.zillow.com/chicago-il/rentals/" and ready["status"] == "ready"
    # The city's own page says which city it is, and the searches with limits follow.
    after = take(ready["url"], homes=[home(1), home(2), home(3, url="https://elsewhere.test/3")], total=9000, pages=20, search=CITY)
    assert (after["homes"], after["pages"], after["of"]) == (0, 1, None)  # that page was not the search
    assert after["url"].startswith("https://www.zillow.com/chicago-il/rentals/?searchQueryState=")
    assert asked(after["url"]) == ({"min": 3}, {"max": 3900}, CITY["regionSelection"], {})
    assert {row["source_id"] for row in store.listings()} == {"1", "2"}
    with pytest.raises(ValueError, match="was not waiting"):  # a second tab, or a page asked for twice
        take(ready["url"], homes=[home(9)])
    second = take(after["url"], homes=[home(4)], total=50, pages=2)
    assert second["url"].startswith("https://www.zillow.com/chicago-il/rentals/2_p/?") and asked(second["url"])[1:] == ({"max": 3900}, CITY["regionSelection"], {"currentPage": 2})
    assert (second["pages"], second["of"]) == (2, 3)
    end = take(second["url"], homes=[home(5)], total=50, pages=2)
    assert (end["status"], end["url"], end["homes"]) == ("done", None, 2)
    assert (end["found"], end["all_read"]) == (50, True)
    your_chrome.begin(store)
    assert first(store, "zillow") == ready


def test_a_page_that_held_homes_back_is_never_called_complete(store):
    url = first(store, "zumper")["url"] if any(row["site"] == "zumper" for row in your_chrome.plan(store)["sites"]) else None
    if url is None:  # Zumper is read with plain requests until they are refused.
        store.record_run(next(s["id"] for s in load_config(store.workspace)["sources"] if s["adapter"] == "zumper"), {"status": "blocked", "listings": [], "message": "403"})
        url = first(store, "zumper")["url"]
    for short in (True, False, False):  # one page for each size
        end = your_chrome.take(store, {"site": "zumper", "url": url, "page": {"homes": [home(1, url="https://www.zumper.com/listings/1")], "total": 2, "pages": 1, "short": short}})
        url = end["url"]
    assert (end["status"], end["all_read"], end["message"]) == ("done", False, "Zumper held back part of some pages")


def test_more_than_zillow_shows_is_asked_for_in_two_halves(store):
    take = lambda url, **page: your_chrome.take(store, {"site": "zillow", "url": url, "page": page})
    after = take(first(store, "zillow")["url"], homes=[home(1)], pages=20, search=CITY)
    prices = [home(n, price=f"${1000 + 200 * n:,}") for n in range(1, 13)]
    low = take(after["url"], homes=prices, total=1900, pages=20)
    assert asked(low["url"])[1] == {"max": 2400}
    high = take(low["url"], homes=[home(30)], total=1, pages=1)
    assert asked(high["url"])[1] == {"min": 2401, "max": 3900}
    end = take(high["url"], homes=[home(31), home(30)], total=2, pages=1)
    assert (end["status"], end["homes"], end["found"]) == ("done", 14, 1900)  # each listing once, against the whole search


def test_a_listing_keeps_its_photo_and_loses_an_empty_title(store):
    url = first(store, "zillow")["url"]
    photo = "https://photos.zillowstatic.com/fp/1.jpg"
    your_chrome.take(store, {"site": "zillow", "url": url, "page": {"homes": [home(1, name="Apartment for rent", photo=photo), home(2, name="Dwight Lofts", photo="https://elsewhere.test/2.jpg")]}})
    rows = {row["source_id"]: row for row in store.listings()}
    assert (rows["1"]["title"], rows["1"]["photo_url"]) == (None, photo)
    assert (rows["2"]["title"], rows["2"]["photo_url"]) == ("Dwight Lofts", None)


def test_a_listing_keeps_every_photo_apart_from_what_the_page_loads(store):
    url = first(store, "zillow")["url"]
    many = [f"https://photos.zillowstatic.com/fp/{n}-p_e.jpg" for n in range(60)]
    homes = [home(1, photo=many[0], photos=[many[0], *many, "https://elsewhere.test/x.jpg"]), home(2, photo=many[1], photos=many[1:2])]
    your_chrome.take(store, {"site": "zillow", "url": url, "page": {"homes": homes}})
    ids = {row["source_id"]: row["id"] for row in store.listings()}
    assert store.photos([ids["1"], ids["2"], "none"]) == {ids["1"]: many[:40]}  # one photo is already on the card
    assert "photos" not in store.listings()[0]  # a whole city of galleries would be megabytes in every load


def test_a_street_named_stewart_is_not_a_suite():
    assert _extract_unit("7643 S Stewart Ave, Chicago, IL")[1] is None
    assert [_extract_unit(f"1 S Stewart Ave {unit}")[1] for unit in ("#2", "Ste 200", "ste. B", "Apt4", "Unit #3B")] == ["2", "200", "B", "4", "3B"]


def test_a_site_that_ignores_the_limits_is_stopped(store):
    url = first(store, "realtor")["url"]
    homes = [home(n, url=f"https://www.realtor.com/{n}", beds="1 bed") for n in range(8)]
    after = your_chrome.take(store, {"site": "realtor", "url": url, "page": {"homes": homes, "pages": 30}})
    assert not store.listings()  # one-bedrooms, in a search for three
    assert after["status"] == "stopped" and "ignored your limits" in after["message"] and after["url"] is None


def test_the_limits_go_into_every_address_the_extension_may_open(store):
    allowed = (your_chrome.files("housing") / "extension/background.js").read_text(encoding="utf-8")
    config = load_config(store.workspace)
    firsts = {site: [your_chrome._address(site, search, {}) for search in your_chrome._searches(config, site)] for site in your_chrome.SITES}
    assert firsts["realtor"] == ["https://www.realtor.com/apartments/Chicago_IL/beds-3/price-na-3900"]
    assert firsts["redfin"] == ["https://www.redfin.com/city/29470/IL/Chicago/apartments-for-rent/filter/min-beds=3,max-price=3.9k"]
    assert firsts["rentcafe"] == [f"https://www.rentcafe.com/apartments-for-rent/chicago-il/{n}-bedroom/" for n in (3, 4)]
    assert firsts["zumper"] == [f"https://www.zumper.com/apartments-for-rent/chicago-il/{n}-beds/under-3900" for n in (3, 4, 5)]
    for search in ({}, {"min_bedrooms": 2}, {"max_rent": 1950}, {"min_bedrooms": 6, "max_rent": 9000}):
        for site in your_chrome.SITES:
            pattern = re.search(rf"^  {site}: /(.+)/,$", allowed, re.M).group(1).replace("\\/", "/")
            for asking in your_chrome._searches({**config, "search": search}, site):
                for number in (1, 2):
                    assert re.fullmatch(pattern, your_chrome._address(site, {**asking, "page": number}, {"place": CITY})), (site, search)


def test_a_site_that_refuses_is_left_alone_until_the_person_turns_it_on(store):
    url = first(store, "realtor")["url"]
    after = your_chrome.take(store, {"site": "realtor", "url": url, "page": {"refused": True, "homes": []}})
    assert after["status"] == "refused" and after["url"] is None and "left it alone" in after["message"]
    your_chrome.begin(store)  # the next search
    assert first(store, "realtor")["url"] is None
    with pytest.raises(ValueError):
        your_chrome.take(store, {"site": "realtor", "url": url, "page": {"homes": [home(1)]}})
    your_chrome.switch(store, "realtor", True)
    assert first(store, "realtor")["url"] == url
    your_chrome.switch(store, "realtor", False)
    assert first(store, "realtor")["url"] is None and not first(store, "realtor")["on"]


@pytest.mark.parametrize("page, words", [
    ({"unanswered": True}, "nobody answered"), ({"keeps_asking": True}, "kept asking"), ({"closed": True}, "closed its tab"), ({"skipped": True}, "skipped"),
    ({"homes": [], "total": 900}, "showed none"), ({"homes": [], "total": None}, "no apartments"), ({"problem": "odd"}, "odd"),
])
def test_anything_else_ends_that_site_and_says_why(store, page, words):
    after = your_chrome.take(store, {"site": "zillow", "url": first(store, "zillow")["url"], "page": page})
    assert after["url"] is None and words in after["message"] and not store.listings()


def test_sites_goldblum_should_not_open(store):
    assert "apartments" not in your_chrome.SITES  # it refused, and its terms name browser extensions
    manifest = json.loads((your_chrome.files("housing") / "extension/manifest.json").read_text(encoding="utf-8"))
    assert manifest["permissions"] == ["scripting"] and not any("apartments.com" in host or "*." in host for host in manifest["host_permissions"])
    assert "zumper" not in {row["site"] for row in your_chrome.plan(store)["sites"]}  # it answers plain requests
    config = load_config(store.workspace)
    zumper = next(s for s in config["sources"] if s["adapter"] == "zumper")
    store.record_run(zumper["id"], {"status": "blocked", "listings": [], "message": "403"})
    assert first(store, "zumper")["url"].startswith("https://www.zumper.com/apartments-for-rent/chicago-il")


def test_the_folder_is_written_once(tmp_path):
    folder = your_chrome.extension_folder(tmp_path)
    assert sorted(path.name for path in folder.iterdir()) == ["background.js", "bridge.js", "manifest.json", "site_reader.js"]
    before = {path: path.stat().st_mtime_ns for path in folder.iterdir()}
    your_chrome.extension_folder(tmp_path)
    assert before == {path: path.stat().st_mtime_ns for path in folder.iterdir()}


# --- The extension itself, in a real Chrome -----------------------------------------------------------------------------

def zillow_page(homes, pages):
    results = [{"zpid": h, "detailUrl": f"/homedetails/{h}", "address": f"{h} N Clark, {h} N Clark St #{h}, Chicago, IL 60610", "price": "$2,000/mo", "statusText": "Apartment for rent", "imgSrc": f"https://photos.zillowstatic.com/fp/{h}.jpg", "carouselPhotosComposable": {"baseUrl": "https://photos.zillowstatic.com/fp/{photoKey}-p_e.jpg", "photoData": [{"photoKey": f"{h}a"}, {"photoKey": f"{h}b"}]}, "beds": 3, "baths": 2, "area": 900,
                "latLong": {"latitude": 41.9, "longitude": -87.63}} for h in homes]
    data = {"props": {"pageProps": {"searchPageState": {"queryState": CITY, "cat1": {"searchList": {"totalResultCount": 3, "totalPages": pages}, "searchResults": {"listResults": results}}}}}}
    return f'<title>Rentals</title><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script><p>3 rentals</p>'


@pytest.fixture
def sites(tmp_path):
    """Made-up Zillow, Realtor.com, Redfin and RentCafe, answering at the real addresses inside the test's own Chrome."""
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=test", "-keyout", tmp_path / "key", "-out", tmp_path / "cert"],
                   check=True, capture_output=True)
    visits, person = [], threading.Event()

    class Sites(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            host = self.headers["Host"]
            if not self.path.startswith("/favicon"):
                visits.append((host, self.path))
            if host == "www.zillow.com":
                second = "/2_p/" in self.path
                page = ('<title>Zillow</title><meta http-equiv="refresh" content="1"><p>Press & Hold to confirm you are a human</p>' if second and not person.is_set()
                        else zillow_page(["3"] if second else ["1", "2"] if "17426" in self.path else ["1"], 2))
            else:
                page = "<title>Access denied</title><p>Access to this page has been denied</p>" if host == "www.realtor.com" else "<title>Rentals</title><p>Nothing here</p>"
            data = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Sites)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert", tmp_path / "key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port, visits, person
    server.shutdown()
    server.server_close()


@pytest.mark.skipif(not (os.environ.get("GOLDBLUM_CHROME") and shutil.which("openssl")), reason="set GOLDBLUM_CHROME to a Chromium that loads extensions")
def test_the_extension_reads_waits_for_the_person_and_stops_at_a_refusal(store, sites, tmp_path, monkeypatch):
    port, visits, person = sites
    monkeypatch.setattr(cli, "collect", lambda *_, **__: None)
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, store=store, lock=threading.Lock()))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    folder = your_chrome.extension_folder(tmp_path)
    window = chrome.Window(tmp_path / "profile", extra=(
        "--headless=new", "--no-sandbox", "--no-proxy-server", "--ignore-certificate-errors", f"--load-extension={folder}", f"--disable-extensions-except={folder}",
        f"--host-resolver-rules=MAP www.*.com:443 127.0.0.1:{port}, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"))

    def until(script, what, seconds=25):
        deadline = time.monotonic() + seconds
        while not (answer := window.run(script)):
            assert time.monotonic() < deadline, (what, window.run("document.querySelector('#run').innerText"), visits)
            time.sleep(0.2)
        return answer

    try:
        window.open(f"http://127.0.0.1:{server.server_port}/")
        until("document.documentElement.dataset.goldblumChrome", "the extension")
        until("!document.querySelector('#top-refresh-btn').disabled && document.querySelector('#header-city').textContent.includes('Chicago')", "the app")
        window.run("document.querySelector('#top-refresh-btn').click()")
        said = until("(document.querySelector('#run-chrome li[data-state=waiting]') || {}).innerText", "the check")
        assert "Zillow" in said and "asking whether you’re human" in said and "Go to it" in said
        front = [t for t in window._ask("Target.getTargets")["targetInfos"] if "zillow" in t["url"]]
        assert len(front) == 1 and window.run("document.visibilityState") == "hidden"  # Zillow's tab is the one in front
        asked = len([v for v in visits if v[0] == "www.realtor.com"])
        assert asked == 1 and {row["source_id"] for row in store.listings()} == {"1", "2"}  # the first page is already in the list
        person.set()
        until("document.querySelector('#run').classList.contains('is-done')", "the end")
        assert window.run("document.visibilityState") == "visible"
        assert {row["source_id"] for row in store.listings()} == {"1", "2", "3"}
        kept = next(row for row in store.listings() if row["source_id"] == "3")
        assert (kept["title"], kept["address"], kept["photo_url"]) == (None, "3 N Clark St #3, Chicago, IL 60610", "https://photos.zillowstatic.com/fp/3.jpg")
        assert store.photos([kept["id"]])[kept["id"]] == [f"https://photos.zillowstatic.com/fp/3{n}-p_e.jpg" for n in "ab"]
        until("(document.querySelector('#gaps').open = true, document.querySelector('#early-line').innerText).includes('Zillow: all 3 of its listings that match were read.')", "the count")
        assert first(store, "realtor")["status"] == "refused" and len([v for v in visits if v[0] == "www.realtor.com"]) == 1
        time.sleep(1)
        assert not [t for t in window._ask("Target.getTargets")["targetInfos"] if t["type"] == "page" and "127.0.0.1" not in t["url"]]  # its tabs are closed
        # An address that is not a search page is never opened, whoever asks.
        window.run("""window.got = null; window.addEventListener("message", (e) => { if (e.data.type === "page") window.got = e.data.page; });
          window.postMessage({ to: "goldblum-extension", type: "read", site: "zillow", url: "https://www.zillow.com/myzillow/profile" }, location.origin)""")
        assert "not a search page" in until("window.got && window.got.problem", "the refusal")
        assert not any("myzillow" in path for _, path in visits)
    finally:
        window.close()
        server.shutdown()
        server.server_close()
