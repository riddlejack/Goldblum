import json
import threading
from functools import partial
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from housing.config import default_config, save_config
from housing.server import Handler
from housing.store import Store


def test_local_api_protects_configuration_and_imports(tmp_path):
    store = Store(tmp_path)
    save_config(tmp_path, default_config())
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, store=store, lock=threading.Lock()))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        assert json.load(urlopen(url + "/api/state"))["listings"] == []
        for headers in ({"Host": "untrusted.example"}, {"Origin": "https://untrusted.example"}):
            try:
                urlopen(Request(url + "/api/state", headers=headers))
                raise AssertionError("Non-local read accepted")
            except HTTPError as exc:
                assert exc.code == 403
        body = json.dumps({"listings": [{"id": "test", "rent": 2000}]}).encode()
        request = Request(url + "/api/import", data=body, headers={"Content-Type": "application/json", "Origin": "https://untrusted.example"})
        try:
            urlopen(request)
            raise AssertionError("Cross-origin write accepted")
        except HTTPError as exc:
            assert exc.code == 403
        assert store.listings() == []
        request.remove_header("Origin")
        assert json.load(urlopen(request))["observations_added"] == 1
        setup = {"city": "Chicago", "search": {"residents": 3, "budget_per_person": 1100, "min_sqft": 900}}
        post = lambda path, value: json.load(urlopen(Request(url + path, data=json.dumps(value).encode(), headers={"Content-Type": "application/json"})))
        assert post("/api/setup", setup)["config"]["search"]["max_rent"] == 3300
        post("/api/annotation", {"id": "import:test", "status": "shortlist", "note": "Visit Saturday"})
        current = json.load(urlopen(url + "/api/state"))
        assert current["listings"][0]["annotation"]["status"] == "shortlist"
        assert current["listings"][0]["search"]["needs_check"] == ["sqft"]
        exported = urlopen(url + "/api/export.csv").read().decode()
        assert "Visit Saturday" not in exported
        try:
            urlopen(url + "/../config.json")
            raise AssertionError("Private configuration served as static file")
        except HTTPError as exc:
            assert exc.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_interface_assets_and_fonts_are_served_from_the_package(tmp_path):
    store = Store(tmp_path)
    save_config(tmp_path, default_config())
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, store=store, lock=threading.Lock()))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        page = urlopen(url + "/").read().decode()
        for ref in ("/style.css", "/app.js", "/fonts/SchibstedGrotesk.woff2", 'id="filters"', 'id="listing-stack"', 'id="saved-groups"', 'id="compare-wrap"'):
            assert ref in page
        css = urlopen(url + "/style.css").read().decode()
        assert "font-variant-numeric: tabular-nums" in css
        # One sans, no serif display face and no monospace; the site's ink leads
        assert "Spectral" not in page + css and "monospace" not in css
        assert "--accent: " in css
        response = urlopen(url + "/fonts/SchibstedGrotesk.woff2")
        assert response.headers["Content-Type"] == "font/woff2"
        assert response.read(4) == b"wOF2"
        for name in ("Spectral-Regular.woff2", "OFL-SchibstedGrotesk.txt"):
            try:
                urlopen(url + "/fonts/" + name)
                raise AssertionError("Unlisted file served")
            except HTTPError as exc:
                assert exc.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_saving_an_apartment_works_while_commutes_are_timed(tmp_path):
    store, busy = Store(tmp_path), threading.Lock()
    save_config(tmp_path, default_config())
    listing_id = store.import_rows([{"id": "test", "rent": 2000}]) and store.listings()[0]["id"]
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, store=store, lock=busy))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    post = lambda path, value: json.load(urlopen(Request(f"http://127.0.0.1:{server.server_port}{path}", data=json.dumps(value).encode(), headers={"Content-Type": "application/json"})))
    try:
        with busy:  # as a route calculation holds it
            assert post("/api/annotation", {"id": listing_id, "status": "shortlist"})["marks"]["annotation"]["status"] == "shortlist"
            assert post("/api/pipeline", {"id": listing_id, "stage": "contacted"})["marks"]["pipeline"]["stage"] == "contacted"
    finally:
        server.shutdown()
        server.server_close()
