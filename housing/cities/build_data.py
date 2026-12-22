"""Rebuild the offline place data shipped beside this file (maintainers only).

    python housing/cities/build_data.py

places.tsv.gz   GeoNames cities1000 (CC BY 4.0): name, country, region, lat, lon, timezone
craigslist.json Craigslist's public area list: host, country, region, lat, lon
"""

import gzip
import io
import json
from pathlib import Path
from urllib.request import Request, urlopen
import zipfile

HERE = Path(__file__).resolve().parent
GEONAMES = "https://download.geonames.org/export/dump/"
# Small towns matter most where sources exist; elsewhere keep larger places.
MINIMUM = {"US": 1000, "CA": 1000, "GB": 2000, "IE": 2000}
ELSEWHERE = 25_000
CANADA = {"01": "AB", "02": "BC", "03": "MB", "04": "NB", "05": "NL", "07": "NS", "08": "ON",
          "09": "PE", "10": "QC", "11": "SK", "12": "YT", "13": "NT", "14": "NU"}


def fetch(url):
    with urlopen(Request(url, headers={"User-Agent": "goldblum data build"}), timeout=180) as response:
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


if __name__ == "__main__":
    print(f"{places()} places, {craigslist()} Craigslist areas")
