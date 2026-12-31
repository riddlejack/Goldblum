"""Put the public page together: python site/build.py [OUT] (default dist/site). Add --serve to look at it on 127.0.0.1:8899."""

import functools
import gzip
import http.server
import json
import re
import shutil
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path

SITE = Path(__file__).parent
WEB = SITE.parent / "housing" / "web"
SHARED = ["reach.js", "fonts", "vendor/leaflet"]  # the app's own copies, so there is one of each in the repo
REPO = "https://github.com/riddlejack/Goldblum"
DEMO_BAR = f"""<aside class="demo-bar" aria-label="About this demo"><p><b>App demo.</b> Every apartment here is invented, the photos are <a href="photos/CREDITS.txt">stock pictures</a> of other buildings, and nothing you change is saved.
      <a href="{REPO}#readme">Install Goldblum</a> to search real listings. Not sure where to look? The <a href="../index.html">commute map</a> shows which areas suit you, wherever there are timetables.</p></aside>"""
MADE_UP = "try it with made-up listings"  # the front page's words for the demo, until it shows a real city
SNAPSHOT = SITE / "snapshot.json.gz"  # one city's real listings on one day, made by site/make_snapshot.py
SNAPSHOT_BAR = """<aside class="demo-bar" aria-label="About this demo"><p><b>{city}, {day}.</b> A saved copy of {homes} different listings from {sites} sites, not a live search, so some are gone by now.{repeats} Each one links to its own ad. The people are made up, and nothing you change is saved.
      <a href="{repo}#readme">Install Goldblum</a> for today's listings in your city.</p></aside>"""
PHOTOS = {  # Stock pictures, credited in demo/photos/CREDITS.txt. The rest say "No photo", as some real ads do.
    "example-manager:south-loop-4b": "brandon-griggs-wR11KBaB86U", "example-managebuilding:chinatown-4n": "krzysztof-hepner-978RAXoXnH4",
    "example-showmojo:river-west-2b": "bernard-hermant-CLKGGwIBTaY", "example-appfolio:loop-2207": "saru-robert-9rP3mxf8qWI",
    "example-craigslist:little-italy-2w-board": "phil-hearing-IYfp2Ixe9nM", "example-showmojo:bronzeville-2c": "i-do-nothing-but-love-lAyXdl1-Wmc",
}
SKIP = shutil.ignore_patterns("build.py", "make_snapshot.py", "snapshot.json.gz", "make-examples.mjs", "__pycache__", ".*")


def build(out: Path) -> Path:
    shutil.copytree(SITE, out, ignore=SKIP, dirs_exist_ok=True)
    for name in SHARED:
        source, target = WEB / name, out / name
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        else:
            shutil.copy2(source, target)
    if SNAPSHOT.exists():
        front = out / "index.html"
        page = front.read_text(encoding="utf-8")
        assert MADE_UP in page
        front.write_text(page.replace(MADE_UP, "browse a day of real listings"), encoding="utf-8")
    build_demo(out / "demo", SNAPSHOT if SNAPSHOT.exists() else None)
    return out


def open_snapshot(store, saved: dict) -> None:
    """Put a saved city into an empty workspace: its listings, the example people and their commutes."""
    from housing.config import save_config
    from housing.wholecity import app_rows
    sites = {link["source"]: link for home in saved["homes"] for link in home["links"]}
    named = [{"id": source, "name": link["site"], "adapter": "json", "url": link["url"], "enabled": False} for source, link in sorted(sites.items())]
    save_config(store.workspace, {**saved["config"], "sources": named})
    store.import_rows(app_rows(saved["homes"]))
    if saved.get("routes"):
        (store.workspace / "routes.json").write_text(json.dumps(saved["routes"]), encoding="utf-8")


def one_row_each(current: dict, homes: list[dict]) -> None:
    """The snapshot already has one row for each home, so its own links say where else each was listed."""
    links = {home["id"]: home["links"] for home in homes}
    for item in current["scored"]:
        item["group_lead"] = item["listing_id"]
        item["also_on"] = [{"listing_id": item["listing_id"], "source": link["source"], "url": link["url"], "rent": link["rent"], "effective_monthly_cost": link["rent"]}
                           for link in links[item["listing_id"]][1:]]
    current["duplicate_groups"] = []
    ads = Counter(link["source"] for home in homes for link in home["links"])
    current["status"]["ads"] = dict(ads.most_common())
    current["config"]["sources"] = [{"id": source["id"], "name": source["name"]} for source in current["config"]["sources"]]


def slim(current: dict) -> None:
    """Leave out what the page never reads, so a city of 15,000 listings opens on a phone. The page works scores out again itself."""
    code = "".join(path.read_text(encoding="utf-8") for path in (WEB / "app.js", WEB / "rank.js", SITE / "demo/demo.js"))
    read = set(re.findall(r"\w+", code))
    base = {"listing_id", *re.findall(r"\bbase\.(\w+)", (WEB / "rank.js").read_text(encoding="utf-8"))}

    def keep(value):
        if isinstance(value, dict):
            return {key: keep(inner) for key, inner in value.items() if key in read}
        return [keep(inner) for inner in value] if isinstance(value, list) else value

    current["listings"], current["rankings"] = keep(current["listings"]), keep(current["rankings"])
    current["scored"] = [{key: value for key, value in item.items() if key in base and value not in (None, False, [])} for item in current["scored"]]


def build_demo(out: Path, snapshot: Path | None = None) -> None:
    """The app itself on a saved city, or on the bundled invented apartments, with its server's answers saved to a file."""
    sys.path.insert(0, str(SITE.parent))
    from housing.cli import seed_demo, state
    from housing.picks import code_of
    from housing.share import render_share_html
    from housing.store import Store, export_csv

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        store = Store(Path(folder) / "demo")
        saved = json.loads(gzip.decompress(snapshot.read_bytes())) if snapshot else None
        if saved:
            open_snapshot(store, saved)
        else:
            seed_demo(store)
        current = state(store)
        bar = DEMO_BAR
        if saved:
            if not current["routes"].get("results"):
                raise SystemExit("The snapshot's commutes no longer match its homes. Run site/make_snapshot.py again.")
            one_row_each(current, saved["homes"])
            day = datetime.fromisoformat(max(home["last_seen"] for home in saved["homes"]))
            sites = {link["source"] for home in saved["homes"] for link in home["links"]}
            estimate = saved["summary"].get("estimate")
            homes = f"about {estimate:,}" if estimate else f"{saved['summary']['unique']:,}"
            repeats = f" It shows {len(saved['homes']):,} rows, because some repeats are still in it." if estimate else ""
            bar = SNAPSHOT_BAR.format(city=saved["config"]["city"].split(",")[0], day=f"{day:%B} {day.day}, {day.year}", homes=homes, repeats=repeats, sites=len(sites), repo=REPO)
        table = export_csv(store.listings())
    page = render_share_html(current["listings"], current["config"], current["rankings"], picks=current["picks"])
    current["routes"].pop("results")
    current["pick_codes"] = {code_of(row["id"]): row["id"] for row in current["listings"]}
    for row in current["listings"]:
        if row["id"] in PHOTOS:
            row["photo_url"] = f"photos/{PHOTOS[row['id']]}.jpg"
    if saved:
        current["config"]["saved_copy"] = True  # Its rows still hold a few repeats, so the page doesn't call them all apartments.
        slim(current)
    (out / "state.json").unlink(missing_ok=True)  # An older build's copy, many times the size.
    # Packed here, because not every host compresses a file this size on the way out.
    (out / "state.bin").write_bytes(gzip.compress(json.dumps(current, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9, mtime=0))
    (out / "shortlist.html").write_text(page, encoding="utf-8")
    (out / "apartments.csv").write_text(table, encoding="utf-8")

    html = (WEB / "index.html").read_text(encoding="utf-8")
    for old, new in (
        ('"/vendor/', '"../vendor/'), ('"/fonts/', '"../fonts/'), ('"/reach.js"', '"../reach.js"'), ('    <script src="/your-chrome.js" defer></script>\n', ""), ('"/favicon.ico"', '"../icon.svg"'),
        ('    <link rel="stylesheet" href="/looks/looks.css">\n    <script src="/looks/look.js"></script>\n', ''),  # trial only
        ('"/style.css">', '"style.css">\n    <link rel="stylesheet" href="demo.css">'), ('"/rank.js"', '"rank.js"'),
        ('<script src="/app.js"', '<script src="demo.js" defer></script>\n    <script src="app.js"'),
        ('"/api/share.html"', '"shortlist.html"'), ('"/api/export.csv"', '"apartments.csv"'),
        ("<title>Goldblum</title>", "<title>Goldblum demo: rank apartments by everyone's commute</title>"),
        ("    </header>\n\n    <main", f"    </header>\n    {bar}\n\n    <main"),
        ("Goldblum runs on this computer. Where everyone commutes stays in <code>.goldblum/</code>.",
         f'<a href="{REPO}">Goldblum</a> is free and open source, and runs on your own computer.'),
    ):
        if old not in html:
            raise SystemExit(f"housing/web/index.html no longer contains {old!r}, which the demo page replaces")
        html = html.replace(old, new)
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / "style.css").write_text((WEB / "style.css").read_text(encoding="utf-8").replace('url("/fonts/', 'url("../fonts/'), encoding="utf-8")
    for name in ("app.js", "rank.js"):
        shutil.copy2(WEB / name, out / name)


if __name__ == "__main__":
    args = [arg for arg in sys.argv[1:] if arg != "--serve"]
    folder = build(Path(args[0] if args else "dist/site"))
    print(f"Built {folder}")
    if "--serve" in sys.argv:
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(folder))
        print("http://127.0.0.1:8899")
        http.server.ThreadingHTTPServer(("127.0.0.1", 8899), handler).serve_forever()
