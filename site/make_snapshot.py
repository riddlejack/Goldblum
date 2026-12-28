"""Turn what `goldblum city` saved into the demo's data: python site/make_snapshot.py FOLDER_WITH_LISTINGS_JSON

Adds the example people from housing/examples and times their commutes with Transitous, then writes site/snapshot.json.gz.
It holds facts and links only: no ad text, photos or contact details.
"""

import gzip
import json
import sys
import tempfile
from pathlib import Path

SITE = Path(__file__).parent
sys.path[:0] = [str(SITE), str(SITE.parent)]


def make(folder: Path, out: Path, timed=None) -> dict:
    from build import open_snapshot
    from housing.cli import route
    from housing.store import Store
    homes = json.loads((folder / "listings.json").read_text(encoding="utf-8"))
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    config = json.loads((SITE.parent / "housing/examples/household.json").read_text(encoding="utf-8"))
    config["city"] = summary["city"]
    config["routing"]["max_origins"] = 20_000
    saved = {"homes": homes, "summary": summary, "config": config}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as place:
        store = Store(Path(place) / "snapshot")
        open_snapshot(store, saved)
        saved["routes"] = (timed or route)(store)
    out.write_bytes(gzip.compress(json.dumps(saved, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 9, mtime=0))
    return saved


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    done = make(Path(sys.argv[1]), SITE / "snapshot.json.gz")
    print(f"Saved {len(done['homes']):,} homes and {len(done['routes'].get('results') or []):,} trips. Look at it with: python site/build.py --serve")
