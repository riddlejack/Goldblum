"""Sites read in the person's own Chrome: what each answer leads to, then the real extension against made-up sites."""
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import ssl
import subprocess
import threading
import time

import pytest

from housing import chrome, cli, your_chrome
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


def test_each_page_is_saved_and_leads_to_the_next(store):
    ready = first(store, "zillow")
    assert ready["url"] == "https://www.zillow.com/chicago-il/rentals/3-_beds/" and ready["status"] == "ready"
    after = your_chrome.take(store, {"site": "zillow", "url": ready["url"], "page": {"homes": [home(1), home(2), home(3, url="https://elsewhere.test/3")], "total": 3, "pages": 2}})
    assert (after["homes"], after["pages"], after["of"], after["url"]) == (2, 1, 2, "https://www.zillow.com/chicago-il/rentals/3-_beds/2_p/")
    assert {row["source_id"] for row in store.listings()} == {"1", "2"}
    with pytest.raises(ValueError, match="was not waiting"):  # a second tab, or a page asked for twice
        your_chrome.take(store, {"site": "zillow", "url": ready["url"], "page": {"homes": [home(9)]}})
    end = your_chrome.take(store, {"site": "zillow", "url": after["url"], "page": {"homes": [home(4)], "pages": 2}})
    assert (end["status"], end["url"], end["homes"]) == ("done", None, 3)
    your_chrome.begin(store)
    assert first(store, "zillow") == ready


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
    results = [{"zpid": h, "detailUrl": f"/homedetails/{h}", "address": f"{h} N Clark St, Chicago, IL 60610", "price": "$2,000/mo", "beds": 3, "baths": 2, "area": 900,
                "latLong": {"latitude": 41.9, "longitude": -87.63}} for h in homes]
    data = {"props": {"pageProps": {"searchPageState": {"cat1": {"searchList": {"totalResultCount": 3, "totalPages": pages}, "searchResults": {"listResults": results}}}}}}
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
                second = self.path.endswith("/2_p/")
                page = ('<title>Zillow</title><meta http-equiv="refresh" content="1"><p>Press & Hold to confirm you are a human</p>' if second and not person.is_set()
                        else zillow_page(["3"] if second else ["1", "2"], 2))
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
