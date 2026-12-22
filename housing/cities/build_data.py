"""Rebuild the offline place data shipped beside this file (maintainers only).

    python housing/cities/build_data.py

places.tsv.gz   GeoNames cities1000 (CC BY 4.0): name, country, region, lat, lon, timezone
craigslist.json Craigslist's public area list: host, country, region, lat, lon
redfin.tsv.gz   the number Redfin gives each US city, read from page addresses in Common Crawl's public index: state, name, number
"""

from collections import Counter
import gzip
import io
import json
import re
from pathlib import Path
from urllib.request import Request, urlopen
import zipfile
import zlib

HERE = Path(__file__).resolve().parent
GEONAMES = "https://download.geonames.org/export/dump/"
# Small towns matter most where sources exist; elsewhere keep larger places.
MINIMUM = {"US": 1000, "CA": 1000, "GB": 2000, "IE": 2000}
ELSEWHERE = 25_000
CANADA = {"01": "AB", "02": "BC", "03": "MB", "04": "NB", "05": "NL", "07": "NS", "08": "ON",
          "09": "PE", "10": "QC", "11": "SK", "12": "YT", "13": "NT", "14": "NU"}


def fetch(url, first=None, last=None):
    part = {} if first is None else {"Range": f"bytes={first}-{last}"}
    with urlopen(Request(url, headers={"User-Agent": "goldblum data build", **part}), timeout=180) as response:
        return response.read()


def places():
    archive = zipfile.ZipFile(io.BytesIO(fetch(GEONAMES + "cities1000.zip")))
    rows = [line.split("\t") for line in archive.read("cities1000.txt").decode("utf-8").splitlines()]
    # PPLX is a neighbourhood, not a city.
    rows = [r for r in rows if r[7] != "PPLX" and int(r[14]) >= MINIMUM.get(r[8], ELSEWHERE)]
    rows.sort(key=lambda r: -int(r[14]))  # the first match is the largest place of that name
    zones = sorted({r[17] for r in rows})
    lines = ["\t".join(zones)]
    for r in rows:
        region = CANADA.get(r[10], "") if r[8] == "CA" else r[10] if r[8] in ("US", "GB") else ""
        lines.append("\t".join((r[2] or r[1], r[8], region, f"{float(r[4]):.3f}", f"{float(r[5]):.3f}",
                                str(zones.index(r[17])))))
    (HERE / "places.tsv.gz").write_bytes(gzip.compress("\n".join(lines).encode("utf-8"), 9, mtime=0))
    return len(rows)


def craigslist():
    areas = json.loads(fetch("https://reference.craigslist.org/Areas"))
    rows = sorted([a["Hostname"], a["Country"], a["Region"], round(a["Latitude"], 3), round(a["Longitude"], 3)]
                  for a in areas)
    text = "[\n" + ",\n".join(json.dumps(row) for row in rows) + "\n]\n"
    (HERE / "craigslist.json").write_text(text, encoding="utf-8")
    return len(rows)


def redfin(crawls=25):
    """A Redfin city address needs Redfin's own number, as in /city/30818/TX/Austin. One crawl holds only some cities."""
    seen = Counter()
    prefix = "com,redfin)/city/"
    for crawl in json.loads(fetch("https://index.commoncrawl.org/collinfo.json"))[1:crawls + 1]:
        base = f"https://data.commoncrawl.org/cc-index/collections/{crawl['id']}/indexes/"
        with urlopen(Request(base + "cluster.idx", method="HEAD")) as response:
            low, high = 0, int(response.headers["Content-Length"])
        while high - low > 100_000:  # The index is sorted, so look for the first Redfin city line by halves.
            middle = (low + high) // 2
            line = fetch(base + "cluster.idx", middle, middle + 3000).decode("utf-8", "replace").split("\n")[1]
            low, high = (middle, high) if line < prefix else (low, middle)
        lines = fetch(base + "cluster.idx", max(0, low - 3000), high + 100_000).decode("utf-8", "replace").split("\n")[1:-1]
        ours = [i for i, line in enumerate(lines) if line.startswith(prefix)]
        for line in lines[max(0, ours[0] - 1):ours[-1] + 1] if ours else []:
            _, name, start, length, *_ = line.split("\t")
            block = zlib.decompress(fetch(base + name, int(start), int(start) + int(length) - 1), 31).decode("utf-8", "replace")
            seen.update(re.findall(r"^com,redfin\)/city/(\d+)/([a-z]{2})/([a-z][a-z.'-]*)(?=[/ ?])", block, re.M))
    best = {}
    for (number, state, name), _ in seen.most_common():  # Mistyped links exist; the commonest number is the right one.
        best.setdefault((state.upper(), name), number)
    text = "\n".join("\t".join((*key, number)) for key, number in sorted(best.items()))
    (HERE / "redfin.tsv.gz").write_bytes(gzip.compress(text.encode("utf-8"), 9, mtime=0))
    return len(best)


if __name__ == "__main__":
    print(f"{places()} places, {craigslist()} Craigslist areas, {redfin()} Redfin cities")
