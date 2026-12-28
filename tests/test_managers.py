"""Shared lists of local property managers. Every list in the repository is checked here without the network."""

from importlib.resources import files
from pathlib import Path

import pytest

from housing import cli
from housing.managers import check_list, city_file, local_managers, read_link, read_list, without_other_cities
from housing.sources import default_sources

LISTS = sorted(Path(str(files("housing").joinpath("cities", "managers"))).glob("*"))


@pytest.mark.parametrize("path", LISTS, ids=lambda path: path.name)
def test_every_list_in_the_repository_is_readable(path):
    assert city_file(path.stem.replace("-", " ")) == path.name
    sources, problems = read_list(path.read_text(encoding="utf-8"))
    assert sources and not problems


def test_a_city_is_found_however_it_is_written():
    assert {city_file(c) for c in ("Columbus, OH", "columbus ohio", "Columbus", "Columbus OH USA")} == {"columbus-oh.txt"}
    assert city_file("Columbus, GA") == "columbus-ga.txt"
    assert city_file("Saint Louis, MO") == city_file("St. Louis") == "st-louis-mo.txt"
    assert city_file("Montréal") == "montreal-qc.txt"
    assert city_file("Leeds, UK") == "leeds-gb.txt"
    assert city_file("Zzyzxville Nowhere") is None and local_managers("Zzyzxville Nowhere") == []


def test_any_page_of_a_managers_site_leads_to_its_list():
    assert read_link("https://Acme.appfolio.com/listings?filters%5Bcities%5D=x")[:2] == ("appfolio", "https://acme.appfolio.com/listings/listings")
    assert read_link("https://acme.managebuilding.com/Resident/Public/Home")[1] == "https://acme.managebuilding.com/Resident/public/rentals"
    assert read_link("https://showmojo.com/0e761160d2/listings/mapsearch")[1] == "https://showmojo.com/0e761160d2/l"


def test_a_bad_line_is_explained_and_the_good_ones_still_work():
    sources, problems = read_list("\n".join([
        "# Added by a neighbor", "",
        "Acme Rentals, https://acme.appfolio.com/listings",
        "https://other.managebuilding.com",
        "Acme again https://acme.appfolio.com",
        "Just a name",
        "Zillow https://www.zillow.com/columbus-oh/rentals/",
        "One apartment https://showmojo.com/l/168d8d9042/1607-roxbury-rd",
        "Fake https://appfolio.com.example.org/listings",
    ]))
    assert [(s["name"], s["adapter"]) for s in sources] == [("Acme Rentals", "appfolio"), ("other.managebuilding.com", "managebuilding")]
    assert [p.split(":")[0] for p in problems] == ["line 5", "line 6", "line 7", "line 8", "line 9"]
    assert "already on line 3" in problems[0] and "www.zillow.com" in problems[2]


def _row(address):
    return {"address": address, "lat": None, "lon": None}


def test_the_live_check_catches_broken_and_wrong_city_links(tmp_path):
    answers = {
        "good-appfolio": {"status": "success", "listings": [_row("1 High St, Columbus, OH 43201"), _row("2 Main St, Fort Wayne, IN 46802")]},
        "empty-appfolio": {"status": "empty", "listings": []},
        "georgia-appfolio": {"status": "success", "listings": [_row("3 Broad St, Columbus, GA 31901")]},
        "gone-appfolio": {"status": "blocked", "message": "HTTP 404", "listings": []},
    }

    def run(name, *tenants):
        path, said = tmp_path / name, []
        path.write_text("\n".join(f"https://{t}.appfolio.com" for t in tenants), encoding="utf-8")
        return check_list(path, said.append, lambda source: answers[source["id"]]), "\n".join(said)

    assert run("columbus-oh.txt", "good", "empty")[0]
    ok, said = run("columbus-oh.txt", "good", "georgia", "gone")
    assert not ok and "2 listings, 1 in or near Columbus" in said
    assert "none within 60 km of Columbus" in said and "HTTP 404" in said
    ok, said = run("Columbus.txt", "good")
    assert not ok and "columbus-oh.txt" in said


def test_apartments_in_a_managers_other_cities_are_left_out(monkeypatch):
    rows = [_row("1 High St, Columbus, OH 43201"), _row("9 Oak St Westerville OH 43081"), _row("5 E Columbus Ave, Indianapolis, IN 46201"),
            _row("7 Elm St"), {"address": None, "lat": 40.0, "lon": -83.0}, {"address": None, "lat": 41.8, "lon": -87.6}]
    assert without_other_cities(rows, "Columbus, OH") == [rows[0], rows[1], rows[3], rows[4]]
    monkeypatch.setattr("housing.collectors.collect_source", lambda source, settings=None: {"status": "success", "listings": rows})
    placed = []
    monkeypatch.setattr("housing.portals.locate_us_rows", placed.append)
    assert len(cli._collect_one({"id": "a", "near_city": "Columbus, OH"})["listings"]) == 4
    assert len(cli._collect_one({"id": "a"})["listings"]) == 6 and not placed
    cli._collect_one({"id": "a", "adapter": "appfolio", "near_city": "Columbus, OH"})
    assert len(placed[0]) == 4  # All addresses go to the Census in one request, without the other cities'.


def test_a_search_adds_the_citys_managers_to_the_big_sites(monkeypatch):
    monkeypatch.setattr("housing.managers._bundled", lambda name: {
        "columbus-oh.txt": "Acme https://acme.appfolio.com\nbroken line",
        "chicago-il.txt": "Six Zero Six again https://sixzerosixrealty.appfolio.com\nNew https://new.appfolio.com",
    }.get(name, ""))
    columbus = [s["id"] for s in default_sources("Columbus, OH")]
    assert columbus[0].startswith("craigslist") and columbus[-1] == "acme-appfolio"
    chicago = [s["url"] for s in default_sources("Chicago, IL")]
    assert chicago.count("https://sixzerosixrealty.appfolio.com/listings/listings") == 1
    assert "https://new.appfolio.com/listings/listings" in chicago
    assert "acme-appfolio" not in [s["id"] for s in default_sources("Columbus, GA")]


def test_the_command_reports_and_fails_on_a_bad_list(tmp_path, capsys):
    path = tmp_path / "columbus-oh.txt"
    path.write_text("Zillow https://www.zillow.com", encoding="utf-8")
    assert cli.main(["sources", "test", str(path)]) == 1
    assert "FIX  line 1" in capsys.readouterr().out
