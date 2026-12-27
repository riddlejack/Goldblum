"""Put the public page together: python site/build.py [OUT] (default dist/site). Add --serve to look at it on 127.0.0.1:8899."""

import functools
import http.server
import json
import shutil
import sys
import tempfile
from pathlib import Path

SITE = Path(__file__).parent
WEB = SITE.parent / "housing" / "web"
SHARED = ["reach.js", "fonts", "vendor/leaflet"]  # the app's own copies, so there is one of each in the repo
REPO = "https://github.com/riddlejack/Goldblum"
DEMO_BAR = f"""<aside class="demo-bar" aria-label="About this demo"><p><b>App demo.</b> Every apartment here is invented, the photos are <a href="photos/CREDITS.txt">stock pictures</a> of other buildings, and nothing you change is saved.
      <a href="{REPO}#readme">Install Goldblum</a> to search real listings. Not sure where to look? The <a href="../index.html">commute map</a> shows which areas suit you, in any city.</p></aside>"""
PHOTOS = {  # Stock pictures, credited in demo/photos/CREDITS.txt. The rest say "No photo", as some real ads do.
    "example-manager:south-loop-4b": "brandon-griggs-wR11KBaB86U", "example-managebuilding:chinatown-4n": "krzysztof-hepner-978RAXoXnH4",
    "example-showmojo:river-west-2b": "bernard-hermant-CLKGGwIBTaY", "example-appfolio:loop-2207": "saru-robert-9rP3mxf8qWI",
    "example-craigslist:little-italy-2w-board": "phil-hearing-IYfp2Ixe9nM", "example-showmojo:bronzeville-2c": "i-do-nothing-but-love-lAyXdl1-Wmc",
}
SKIP = shutil.ignore_patterns("build.py", "make-examples.mjs", "__pycache__", ".*")


def build(out: Path) -> Path:
    shutil.copytree(SITE, out, ignore=SKIP, dirs_exist_ok=True)
    for name in SHARED:
        source, target = WEB / name, out / name
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        else:
            shutil.copy2(source, target)
    build_demo(out / "demo")
    return out


def build_demo(out: Path) -> None:
    """The app itself on the bundled invented apartments, with its server's answers saved to a file."""
    sys.path.insert(0, str(SITE.parent))
    from housing.cli import seed_demo, state
    from housing.picks import code_of
    from housing.share import render_share_html
    from housing.store import Store, export_csv

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        store = Store(Path(folder) / "demo")
        seed_demo(store)
        current = state(store)
        table = export_csv(store.listings())
    page = render_share_html(current["listings"], current["config"], current["rankings"], picks=current["picks"])
    current["routes"].pop("results")
    current["pick_codes"] = {code_of(row["id"]): row["id"] for row in current["listings"]}
    for row in current["listings"]:
        if row["id"] in PHOTOS:
            row["photo_url"] = f"photos/{PHOTOS[row['id']]}.jpg"
    (out / "state.json").write_text(json.dumps(current, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out / "shortlist.html").write_text(page, encoding="utf-8")
    (out / "apartments.csv").write_text(table, encoding="utf-8")

    html = (WEB / "index.html").read_text(encoding="utf-8")
    for old, new in (
        ('"/vendor/', '"../vendor/'), ('"/fonts/', '"../fonts/'), ('"/reach.js"', '"../reach.js"'), ('"/favicon.ico"', '"../icon.svg"'),
        ('"/style.css">', '"style.css">\n    <link rel="stylesheet" href="demo.css">'), ('"/rank.js"', '"rank.js"'),
        ('<script src="/app.js"', '<script src="demo.js" defer></script>\n    <script src="app.js"'),
        ('"/api/share.html"', '"shortlist.html"'), ('"/api/export.csv"', '"apartments.csv"'),
        ("<title>Goldblum</title>", "<title>Goldblum demo: rank apartments by everyone's commute</title>"),
        ("    </header>\n\n    <main", f"    </header>\n    {DEMO_BAR}\n\n    <main"),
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
