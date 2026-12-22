"""Put the public page together: python site/build.py [OUT] (default dist/site). Add --serve to look at it on 127.0.0.1:8899."""

import functools
import http.server
import shutil
import sys
from pathlib import Path

SITE = Path(__file__).parent
WEB = SITE.parent / "housing" / "web"
SHARED = ["reach.js", "fonts", "vendor/leaflet"]  # the app's own copies, so there is one of each in the repo
SKIP = shutil.ignore_patterns("build.py", "make-examples.mjs", "__pycache__", ".*")


def build(out: Path) -> Path:
    shutil.copytree(SITE, out, ignore=SKIP, dirs_exist_ok=True)
    for name in SHARED:
        source, target = WEB / name, out / name
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        else:
            shutil.copy2(source, target)
    return out


if __name__ == "__main__":
    args = [arg for arg in sys.argv[1:] if arg != "--serve"]
    folder = build(Path(args[0] if args else "dist/site"))
    print(f"Built {folder}")
    if "--serve" in sys.argv:
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(folder))
        print("http://127.0.0.1:8899")
        http.server.ThreadingHTTPServer(("127.0.0.1", 8899), handler).serve_forever()
