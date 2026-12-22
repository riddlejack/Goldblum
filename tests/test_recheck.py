import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from housing import collectors, recheck
from housing.config import default_config, load_config, save_config
from housing.store import Store


@pytest.mark.parametrize("rules,path,allowed", [
    ("Disallow: /*rentals", "/public/rentals", False),
    ("Disallow: /*.json$", "/a.json", False),
    ("Disallow: /*.json$", "/a.json?x=1", True),
    ("Disallow: /homes\nAllow: /homes/for-rent", "/homes/for-rent/1", True),
    ("Allow: /\nDisallow: /homes", "/homes/1", False),
    ("Disallow: /a\nAllow: /a", "/a", True),
    ("Disallow:", "/anything", True),
    ("Disallow: /search?*page=", "/search?beds=2&page=3", False),
    ("Disallow: /caf%C3%A9", "/café", False),
])
def test_robots_wildcards_and_the_longest_rule(rules, path, allowed):
    assert collectors.Robots(f"User-agent: *\n{rules}\n").can_fetch("goldblum/1", "https://homes.example" + path) is allowed


def test_a_group_naming_us_replaces_the_general_one():
    robots = collectors.Robots("User-agent: *\nDisallow: /\nCrawl-delay: 9\n\nUser-agent: other\nUser-agent: Goldblum\nCrawl-delay: 2\nDisallow: /x\n")
    assert robots.can_fetch("goldblum/1 (me)", "https://h.example/homes") and not robots.can_fetch("goldblum/1", "https://h.example/x")
    assert robots.crawl_delay("goldblum/1") == "2" and robots.crawl_delay("someone") == "9"


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A local site with a robots.txt, five shortlisted ads on it, and a record of every request and pause."""
    log, pauses, robots = [], [], {"text": "User-agent: *\nDisallow: /private\n"}

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            log.append((self.path, self.headers["User-Agent"]))
            self.send_response(302 if self.path == "/ad/moved" else 200)
            if self.path == "/ad/moved":
                self.send_header("Location", "https://elsewhere.example/")
            self.end_headers()
            self.wfile.write(robots["text"].encode() if self.path == "/robots.txt" else b"A home")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(collectors, "_sleep", pauses.append)
    store = Store(tmp_path)
    save_config(tmp_path, default_config())

    def shortlist(*paths):
        store.import_rows([{"source": "s", "source_id": str(i), "url": f"http://127.0.0.1:{server.server_port}{p}"} for i, p in enumerate(paths)])
        for row in store.listings():
            store.annotate(row["id"], "shortlist")

    yield store, shortlist, log, pauses, robots
    server.shutdown()
    server.server_close()


def test_recheck_obeys_robots_and_waits_between_pages(site):
    store, shortlist, log, pauses, _ = site
    shortlist("/ad/1", "/private/2", "/ad/3", "/ad/moved")
    result = recheck.recheck_listings(store)
    assert [path for path, _ in log] == ["/robots.txt", "/ad/1", "/ad/3", "/ad/moved"]
    assert len(pauses) == 3 and min(pauses) >= collectors.PAGE_DELAY
    assert [r["live_status"] for r in result["results"]] == ["active", "blocked", "active", "blocked"]
    assert "robots.txt" in result["results"][1]["detail"] and "another site" in result["results"][3]["detail"]


def test_recheck_uses_the_workspace_settings(site):
    store, shortlist, log, _, robots = site
    robots["text"] = "User-agent: *\nDisallow: /\n"
    shortlist("/ad/1")
    config = load_config(store.workspace)
    config["collection"] = {"respect_robots": False, "user_agent": "my-agent/2"}
    save_config(store.workspace, config)
    assert recheck.recheck_listings(store)["active"] == 1
    assert log == [("/ad/1", "my-agent/2")]
