import pytest

from housing import collectors
from housing.adverts import is_room_ad, tidy
from housing.ranking import score_all
from housing.search import assess
from housing.store import Store, duplicate_groups, validate_listing


@pytest.mark.parametrize("title", [
    "Wow!! Share Expenses, Save Money", "Sharing rent near the park", "Shared Housing for Students", "Last Private, Individual Bedroom In Three Bedroom House",
    "Furnished bedroom available near campus", "House to share, garden", "Room for rent in 4br house", "Roommate wanted, 3 bed 2 bath", "$900/room 4 bed 2 bath",
    "Roommate for quiet flat",
    "Unit Private at Example Lofts, Springfield",
])
def test_one_room_is_recognised(title):
    assert is_room_ad(title)


@pytest.mark.parametrize("title", [
    "3BR/2BA, perfect for roommates by the park", "Roommates welcome! 3 bedroom near campus", "Available 5 room apartment on Example St",
    "Luxury 2x2 w/ individual leases", "Split the rent: 3 bed 2 bath", "1 bedroom for rent", "4 individual bedrooms, 2 baths", "Shared laundry, 2 bed",
])
def test_a_whole_home_sold_to_roommates_keeps_its_rent(title):
    assert not is_room_ad(title)


def listing(ident, **extra):
    return {"id": f"site:{ident}", "source": "site", "source_id": ident, "title": f"Invented flat {ident}", "address": "Springfield", "unit": None, "grain": "unknown",
            "rent": 750.0, "total_monthly_cost": None, "bedrooms": 1.0, "bathrooms": 1.0, "sqft": None, "lat": 40.123456, "lon": -80.123456, "amenities": [],
            "notes": None, "parser_version": "craigslist-static-html-v2", **extra}


def groups(*rows):
    return [sorted(i.split(":")[1] for i in ids) for ids in duplicate_groups(list(rows))]


def test_one_landlords_reposts_are_one_row_and_different_units_are_not():
    assert groups(listing("a"), listing("b", title="Best location"), listing("c", title="Wow")) == [["a", "b", "c"]]
    assert groups(listing("a", title="Sunny one bed by the park"), listing("b", title="Sunny one bed by the park!", rent=775.0)) == [["a", "b"]]
    apart = [dict(rent=780.0, title="Another home"), dict(bedrooms=2.0), dict(lat=40.1236), dict(bathrooms=2.0), dict(grain="floorplan")]
    for change in apart:
        assert groups(listing("a"), listing("b", **change)) == [], change
    for one, two in (({"unit": "1"}, {"unit": "2"}), ({"title": "One bed #4"}, {"title": "One bed #5"}), ({"title": "A12 | One bed"}, {"title": "B7 | One bed"}),
                     ({"title": "2nd floor flat"}, {"title": "3rd floor flat"}), ({"title": "10 Example St"}, {"title": "12 Example St"}),
                     ({"sqft": 500.0}, {"sqft": 640.0})):
        assert groups(listing("a", **one), listing("b", **two)) == [], (one, two)


def test_a_room_admitted_once_marks_its_reposts_and_an_old_wrong_tag_is_undone():
    old = listing("old", title="3BR/2BA perfect for roommates", rent=None, bedrooms=3.0, amenities=["Gym", "Room in a shared home"],
                  notes="The ad is for one room, not the whole home; it asks 2,400 a month for the room; Listed today")
    rows = tidy([listing("a", title="Share expenses, save money"), listing("b", title="Best location"), listing("far", lat=41.0), old])
    assert [("Room in a shared home" in r["amenities"], r["rent"]) for r in rows] == [(True, None), (True, None), (False, 750.0), (False, 2400.0)]
    assert rows[3]["amenities"] == ["Gym"] and rows[3]["notes"] == "Listed today" and "asks 750 a month" in rows[1]["notes"]
    scored = score_all(rows, {"search": {"max_rent": 1000}})
    assert sum(item["group_lead"] == item["listing_id"] for item in scored) == 3  # The two room ads are one home, though neither has a rent.


def test_a_short_stay_and_an_income_limited_unit_are_labelled_and_never_simply_fit():
    stay = {"title": None, "address": "740 N Example Ave #CHI-1234, Chicago, IL"}
    rows = tidy([listing("a"), listing("b", **stay), listing("c", title="Blueground | Loop studio"), listing("d", unit="609-ARO"),
                 listing("e", title="No short term rentals"), listing("f", title="Short term lease available", unit="CHI-2")])
    assert [r["amenities"] for r in rows] == [[], ["Furnished short stay"], ["Furnished short stay"], ["Income-restricted"], [], []]
    assert tidy([dict(rows[1])])[0]["notes"] == rows[1]["notes"]  # Reading it twice says it once.
    verdict = assess(rows[1], {"max_rent": 1000})
    assert assess(rows[0], {"max_rent": 1000})["passes"] and verdict["eligible"] and not verdict["passes"] and verdict["needs_check"] == ["short_stay"]


@pytest.mark.parametrize("price", [0, 1, 99])
def test_a_price_that_is_no_rent_is_unknown_for_every_source(tmp_path, price):
    fields = dict(source="s", provider_id="1", url=None, title=None, address=None, unit=None, grain="unit", bedrooms=1, bathrooms=1, observed_at="2026-01-01T00:00:00Z")
    assert collectors._listing(rent=price, **fields)["rent"] is None
    assert collectors._listing(rent=None, total_monthly_cost=price, **fields)["total_monthly_cost"] is None
    assert collectors._listing(rent=700, **fields)["rent"] == 700
    assert validate_listing({"id": "x", "rent": price})["rent"] is None
    saved = tidy([listing("saved", rent=float(price))])[0]
    assert saved["rent"] is None and "rent is unknown" in saved["notes"]
    store = Store(tmp_path)
    with store.connect() as db:  # As an older version stored it.
        import json
        db.execute("INSERT INTO observations(listing_id, observed_at, digest, data) VALUES('site:z','2026-01-01','d',?)", (json.dumps(listing("z", rent=float(price))),))
    assert store.listings()[0]["rent"] is None and store.review_listings()[0]["rent"] is None


def test_a_big_apartment_far_cheaper_than_small_ones_in_its_building_may_be_priced_by_the_bed(tmp_path):
    building = {"address": "626 S Example Ave, Springfield", "lat": None, "lon": None, "grain": "unit"}

    def tagged(name, *rows):
        store = Store(tmp_path / name)
        store.import_rows([listing(str(n), **{**building, **row}) for n, row in enumerate(rows)])
        found, shown = ([row["source_id"] for row in rows if "Price may be per bed" in row["amenities"]] for rows in (store.listings(), store.review_listings()))
        assert sorted(found) == sorted(shown)  # The app reads the second one.
        return found

    three, one = {"bedrooms": 3.0, "rent": 5299.0}, {"bedrooms": 1.0, "rent": 2100.0}
    four = {"bedrooms": 4.0, "rent": 1452.0, "grain": "floorplan"}
    assert tagged("both", three, one, four) == ["2"]
    assert tagged("one odd small ad", {**one, "rent": 900.0}, one, three, four) == ["3"]
    # A smaller gap, another building, one unit, a small home, one price for the whole building, or a price that isn't for everybody.
    for n, change in enumerate(({"rent": 2900.0}, {"grain": "unit"}, {"address": "628 S Example Ave, Springfield"}, {"bedrooms": 1.0}, {"grain": "property"}, {"amenities": ["Income-restricted"]})):
        assert tagged(f"other{n}", three, one, {**four, **change}) == [], change
    row = {**listing("4"), **four, "amenities": ["Price may be per bed"]}
    verdict = assess(row, {"min_bedrooms": 3, "max_rent": 4000})
    assert verdict["eligible"] and not verdict["passes"] and verdict["needs_check"] == ["per_bed"]
    falling = [{**one, "bedrooms": float(beds), "rent": rent, "grain": "floorplan"} for beds, rent in ((0, 2435.0), (2, 1995.0), (3, 1819.0), (4, 1645.0))]
    assert tagged("falling", *falling) == ["2", "3"]  # Each asks less than every smaller size.
    assert tagged("one smaller size", falling[1], falling[2]) == []


def test_a_home_without_a_map_position_borrows_the_one_another_ad_gives_its_address(tmp_path):
    def placed(name, address, *others):
        store = Store(tmp_path / name)
        store.import_rows([listing("0", address=address, lat=None, lon=None, unit="2"),
                           *(listing(str(n), address=where, lat=lat, lon=-87.6) for n, (where, lat) in enumerate(others, 1))])
        saved, shown = (next((row["lat"], row["lon"]) for row in rows if row["source_id"] == "0") for rows in (store.listings(), store.review_listings()))
        assert saved == shown  # The app reads the second one.
        return saved

    here = "12 Example St, Chicago, IL 60601"
    assert placed("same", here, ("12 Example Street, Chicago, IL 60601", 41.88), ("90 Other St, Chicago, IL 60601", 41.95)) == (41.88, -87.6)
    assert placed("next door", here, ("14 Example St, Chicago, IL 60601", 41.88)) == (None, None)
    assert placed("another town", here, ("12 Example St, Springfield, IL 62701", 39.8)) == (None, None)
    assert placed("they disagree", here, (here, 41.88), (here, 41.95)) == (None, None)
    assert placed("no number", "Example St, Chicago, IL", ("Example St, Chicago, IL", 41.88)) == (None, None)
