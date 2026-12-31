"""Turn what `goldblum city` saved into the demo's data: python site/make_snapshot.py FOLDER_WITH_LISTINGS_JSON [ESTIMATE]

Adds the example people from housing/examples and times their commutes with Transitous, then writes site/snapshot.json.gz.
It holds facts and links only: no ad text, photos or contact details. Homes found only on a site that leaves old ads up
are left out, and so are single rooms. Apartments inside the example limits get exact commutes, and the rest a rough figure the app shows as "about".
ESTIMATE is how many different listings there are once repeats found by hand are taken off, such as 28000. The demo then says "about 28,000".
"""

import gzip
import json
import sys
import tempfile
from pathlib import Path

SITE = Path(__file__).parent
sys.path[:0] = [str(SITE), str(SITE.parent)]


def commutes(store) -> dict:
    from housing.cli import _worth_timing
    from housing.config import load_config
    from housing.routing import compute_routes
    config, listings = load_config(store.workspace), store.listings()
    exact = {row["id"] for row in listings if _worth_timing(row, config["search"])}
    routes = compute_routes(listings, config, SITE.parent / "dist/snapshot-routing", exact=exact)  # Kept, so a second run asks only what is missing.
    print(f"{len(exact):,} homes timed exactly, with {routes['engine']['metadata']['requests_made']} requests to Transitous")
    return routes


def make(folder: Path, out: Path, timed=commutes, estimate: int | None = None) -> dict:
    from build import open_snapshot
    from housing.store import Store
    from housing.adverts import ROOM_TAG
    from housing.wholecity import often_old
    homes = [home for home in json.loads((folder / "listings.json").read_text(encoding="utf-8")) if not often_old(home) and ROOM_TAG not in home["flags"]]
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    summary["estimate"] = estimate
    config = json.loads((SITE.parent / "housing/examples/household.json").read_text(encoding="utf-8"))
    config["city"] = summary["city"]
    config["search"]["min_sqft"] = None  # Only about a quarter of real ads give a size, so asking for one would hide most of them.
    config["routing"]["max_origins"] = 50_000
    saved = {"homes": homes, "summary": summary, "config": config}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as place:
        store = Store(Path(place) / "snapshot")
        open_snapshot(store, saved)
        saved["routes"] = timed(store)
    out.write_bytes(gzip.compress(json.dumps(saved, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9, mtime=0))
    return saved


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    done = make(Path(sys.argv[1]), SITE / "snapshot.json.gz", estimate=int(sys.argv[2]) if len(sys.argv) == 3 else None)
    print(f"Saved {len(done['homes']):,} homes and {len(done['routes'].get('results') or []):,} trips. Look at it with: python site/build.py --serve")
