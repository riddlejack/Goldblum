"""Ranking rules a sceptical roommate would test: own caps, hours, dollars, dominance, price checks, one row per home."""
import random
import time

import pytest

from housing.ranking import fair_rent_split, score_all, score_listing
from housing.search import validate_search
from housing.store import _parse_address, duplicate_groups, share_photos


def trip(person, minutes, cap, days=5):
    return {
        "person_id": person, "complete": True, "daily_minutes": minutes * 2, "weekly_minutes": minutes * 2 * days,
        "worst_leg_minutes": minutes, "max_minutes": cap, "over_cap": minutes > cap,
        "destinations": [{"destination_id": "work", "days_per_week": days}],
    }


def commute(listing_id, *people):
    over = [p["person_id"] for p in people if p["over_cap"]]
    return {"listing_id": listing_id, "complete": True, "people": list(people), "over_cap_people": over, "over_cap_count": len(over)}


def home(listing_id, **facts):
    return {
        "id": listing_id, "source": listing_id.split(":")[0], "grain": "unknown", "synthetic": True, "rent": 3000,
        "bedrooms": 3, "bathrooms": 2, "sqft": 1200, "address": f"{listing_id.split(':')[1]} Example St, Springfield", **facts,
    }


CONFIG = {
    "people": [{"id": "ana", "name": "Ana"}, {"id": "ben", "name": "Ben"}],
    "search": {"residents": 2, "budget_per_person": 2000},
}


def commute_score(*people):
    return score_listing(home("a:1"), CONFIG, commute("a:1", *people))["components"]["commute"]


def test_each_person_is_judged_against_their_own_cap():
    # Ben is content with an hour. Ana's 20-minute cap used to be applied to him as well.
    alone = commute_score(trip("ana", 10, 20))
    relaxed = commute_score(trip("ana", 10, 20), trip("ben", 30, 60))
    assert relaxed == alone
    assert commute_score(trip("ana", 10, 20), trip("ben", 30, 32)) < relaxed


def test_days_per_week_weigh_a_commute():
    often = commute_score(trip("ana", 38, 40, days=5), trip("ben", 10, 40, days=1))
    seldom = commute_score(trip("ana", 38, 40, days=1), trip("ben", 10, 40, days=5))
    assert seldom > often + 15


def test_a_shorter_trip_for_anyone_never_lowers_the_score():
    for other in (8, 20, 35, 55):
        scores = [commute_score(trip("ana", minutes, 40), trip("ben", other, 60)) for minutes in range(60, 0, -3)]
        assert scores == sorted(scores)


def test_over_cap_warning_quotes_that_persons_own_trip():
    result = score_listing(home("a:1"), CONFIG, commute("a:1", trip("ana", 25, 20), trip("ben", 50, 60)))
    assert "Over commute cap for Ana (25 min)" in result["warnings"]


def test_hours_and_true_cost_come_from_weekly_minutes_and_stay_unknown_when_they_are():
    rank = commute("a:1", trip("ana", 30, 40, days=3), trip("ben", 30, 40, days=5))
    result = score_listing(home("a:1"), CONFIG, rank)
    assert result["commute_hours_by_person"] == {"ana": 13.0, "ben": 21.7}
    assert result["commute_hours_month"] == 34.7
    assert result["true_monthly_cost"] is None and result["rent_split"] is None
    priced = {**CONFIG, "search": {**CONFIG["search"], "value_of_time_per_hour": 10}}
    result = score_listing(home("a:1"), priced, rank)
    assert result["true_monthly_cost"] == 3347.0
    assert result["rent_split"] == {"ana": 1543.5, "ben": 1456.5}
    rank["complete"] = rank["people"][1]["complete"] = False
    result = score_listing(home("a:1"), priced, rank)
    assert result["commute_hours_by_person"] == {"ana": 13.0}
    assert result["commute_hours_month"] is None and result["true_monthly_cost"] is None


def test_value_of_time_is_validated():
    assert validate_search({})["value_of_time_per_hour"] is None
    assert validate_search({"value_of_time_per_hour": 18.5})["value_of_time_per_hour"] == 18.5
    for bad in (-1, "18", True):
        with pytest.raises(ValueError):
            validate_search({"value_of_time_per_hour": bad})


def test_rent_split_sums_exactly_and_longer_commutes_pay_less():
    assert fair_rent_split(3000, {"a": 10, "b": 20, "c": 30}, 10) == {"a": 1100, "b": 1000, "c": 900}
    assert fair_rent_split(1000, {"a": 5, "b": 50, "c": 9}, None) == {"a": 333.34, "b": 333.33, "c": 333.33}
    assert fair_rent_split(900, {"a": 0, "b": 5, "c": 200}, 20) == {"a": 500, "b": 400, "c": 0}
    pick = random.Random(7)
    for _ in range(500):
        rent = round(pick.uniform(0, 9000), 2)
        hours = {str(n): round(pick.uniform(0, 80), 1) for n in range(pick.randint(1, 6))}
        shares = fair_rent_split(rent, hours, pick.choice([0, 7.25, 40, 200]))
        assert sum(round(s * 100) for s in shares.values()) == round(rent * 100)
        assert min(shares.values()) >= 0
        ordered = [shares[pid] for pid in sorted(hours, key=hours.get)]
        assert all(near >= far - 0.011 for near, far in zip(ordered, ordered[1:]))
    with pytest.raises(ValueError):
        fair_rent_split(1000, {"a": None}, 10)


def ranked(homes, ranks, config=CONFIG, **options):
    return {r["listing_id"]: r for r in score_all(homes, config, ranks, **options)}


def test_beaten_by_names_the_better_home_and_what_it_saves():
    homes = [home("a:1", rent=2700), home("a:2")]
    ranks = [commute("a:1", trip("ana", 20, 40), trip("ben", 30, 40)), commute("a:2", trip("ana", 32, 40), trip("ben", 30, 40))]
    result = ranked(homes, ranks)
    assert result["a:1"]["beaten_by"] is None
    beaten = result["a:2"]["beaten_by"]
    assert beaten["listing_id"] == "a:1" and beaten["better_on"] == ["rent", "commute"]
    assert beaten["sentence"].startswith("1 Example St costs $300 less a month and saves Ana 12 min each way")


@pytest.mark.parametrize("change", [
    {"rent": None}, {"bedrooms": None}, {"bathrooms": None},  # unknown on the home being judged
])
def test_an_unknown_fact_is_never_a_loss(change):
    ranks = [commute(i, trip("ana", 20, 40), trip("ben", 20, 40)) for i in ("a:1", "a:2")]
    assert ranked([home("a:1", rent=2000), home("a:2", **change)], ranks)["a:2"]["beaten_by"] is None


def test_an_ad_far_cheaper_than_the_same_address_on_another_site_is_marked():
    config = {"people": [], "search": {"residents": 1}, "sources": [{"id": "zil", "name": "Zillow"}]}
    street = {"address": "1400 S Example Ave, Springfield", "grain": "unit"}
    dear, cheap = home("zil:1", **street, unit="4B", rent=2300), home("cl:2", **street, unit="4B", rent=1200)
    flags = lambda *rows: {key: row["price_flag"] for key, row in ranked(rows, [], config).items() if row["price_flag"]}
    found = flags(dear, cheap)
    assert list(found) == ["cl:2"] and found["cl:2"]["elsewhere"]["listing_id"] == "zil:1"
    assert found["cl:2"]["short"] == "Check this: $1,200 here, $2,300 on Zillow" and "the same unit at $2,300" in found["cl:2"]["note"]
    assert "the same address at $2,300" in flags(dear, {**cheap, "unit": None})["cl:2"]["note"]
    # A smaller gap, another unit, another size, another town, the same site, or a price that isn't for everybody.
    for change in ({"rent": 1700}, {"unit": "9C"}, {"bedrooms": 1}, {"address": "1400 S Example Ave, Shelbyville"}, {"source": "zil"},
                   {"amenities": ["Income-restricted"]}, {"amenities": ["Room in a shared home"]}, {"grain": "property"}, {"grain": "floorplan", "unit": None}):
        assert flags(dear, {**cheap, **change}) == {}, change
    # A building with other homes at about the low price is a building with a range of prices.
    assert flags({**dear, "unit": None}, cheap, home("cl:3", **street, unit="2A", rent=1250)) == {}


def test_beaten_by_holds_back_when_the_other_home_is_not_provably_better():
    same = [commute(i, trip("ana", 20, 40), trip("ben", 20, 40)) for i in ("a:1", "a:2")]
    # Its own size is unknown, somebody travels a minute longer, it is off the market, or the gain is trivial.
    assert ranked([home("a:1", rent=2000, sqft=None), home("a:2")], same)["a:2"]["beaten_by"] is None
    longer = [commute("a:1", trip("ana", 20, 40), trip("ben", 21, 40)), same[1]]
    assert ranked([home("a:1", rent=2000), home("a:2")], longer)["a:2"]["beaten_by"] is None
    gone = home("a:1", rent=2000, pipeline={"live_status": "unavailable"})
    assert ranked([gone, home("a:2")], same)["a:2"]["beaten_by"] is None
    assert ranked([home("a:1", rent=2980), home("a:2")], same)["a:2"]["beaten_by"] is None
    # No route for one home: nobody can say whose commute is shorter.
    assert ranked([home("a:1", rent=2000), home("a:2")], same[:1])["a:2"]["beaten_by"] is None
    # An unlisted size is said out loud.
    beaten = ranked([home("a:1", rent=2000), home("a:2", sqft=None)], same)["a:2"]["beaten_by"]
    assert "size is not listed" in beaten["sentence"]


def test_price_flag_needs_a_sample_and_a_real_gap():
    typical = [home(f"a:{n}", rent=2900 + 25 * n) for n in range(1, 10)]
    cheap = home("b:50", rent=1200)
    result = ranked([*typical, cheap], [])
    flag = result["b:50"]["price_flag"]
    assert flag["sample"] == 9 and flag["share_of_typical"] < 0.45 and "Check this price: $1,200" in flag["note"]
    assert result["b:50"]["warnings"][0].startswith("Check this price")
    assert not any(result[row["id"]]["price_flag"] for row in typical)
    assert ranked([*typical[:7], cheap], [])["b:50"]["price_flag"] is None
    assert ranked([*typical, {**cheap, "rent": 2300}], [])["b:50"]["price_flag"] is None
    assert ranked([*typical, {**cheap, "bedrooms": 1}], [])["b:50"]["price_flag"] is None
    # A suspicious price is never held up as the better choice.
    no_commutes = {"people": [], "search": {"residents": 2}}
    assert all((r["beaten_by"] or {}).get("listing_id") != "b:50" for r in ranked([*typical, cheap], [], no_commutes).values())


def ids(*rows):
    return [sorted(group) for group in duplicate_groups(rows)]


def test_same_home_is_recognised_across_address_styles():
    a = home("zil:1", address="1400 South Example Avenue, Springfield, IL 60000", unit="Apt 4B", grain="unit")
    b = home("cl:2", address="1400 S. Example Ave #4b, Springfield, IL")
    c = home("apts:3", address="1400 S Example Ave Unit 4B, Springfield, IL 60000", rent=3100)
    assert ids(a, b, c) == [["apts:3", "cl:2", "zil:1"]]
    flat = home("uk:1", address="Flat 3, 12 Example Road, London", rent=1500)
    assert ids(flat, home("ru:2", address="12 Example Rd, London", unit="3", rent=1500)) == [["ru:2", "uk:1"]]


def test_one_ad_read_two_ways_is_one_home_even_without_a_street_number():
    ad = {"url": "https://rentals.example/listings/7", "address": "N Oak St #0303, Springfield, IL 62701", "unit": "0303", "grain": "unit", "rent": 3000, "bedrooms": 3, "bathrooms": 2}
    rows = [{**ad, "id": "a:7", "source": "a"}, {**ad, "id": "a-window:7", "source": "a-window", "url": ad["url"] + "?ref=1", "rent": 2950}]
    assert duplicate_groups(rows) == [["a:7", "a-window:7"]]
    # A building's page can hold several homes of one size, and without a unit the link alone says nothing
    unnamed = [{**row, "unit": None, "address": "N Oak St, Springfield, IL 62701"} for row in rows]
    assert duplicate_groups([*unnamed, {**unnamed[0], "id": "a:8", "rent": 2900}]) == []


def test_a_building_named_by_a_number_still_gives_its_street_address():
    assert _parse_address("731 Oak by Sample Living, 731 S Oak Ct APT 710, Springfield, IL 62701")["street"] == "731 s oak ct"


def test_a_home_without_a_photo_borrows_one_from_its_building_and_keeps_it_apart():
    row = {"url": None, "observed_at": "2026-12-28", "photo_url": None}
    rows = [{**row, "id": "a", "address": "12 S Oak Ct, Springfield, IL 62701"},
            {**row, "id": "b", "address": "12 S Oak Ct APT 4, Springfield, IL 62701", "photo_url": "https://images.rentable.co/b.jpg"},
            {**row, "id": "c", "address": "12 S Oak Ct, Riverton, IL 62561"}, {**row, "id": "d", "address": "Oak Ct, Springfield, IL 62701"},
            {**row, "id": "e", "address": "12 S Oak Ct APT 4, Springfield, IL 62701"}]
    share_photos(rows, [["b", "e"]])
    assert [r.get("building_photo") for r in rows] == ["https://images.rentable.co/b.jpg", None, None, None, None]
    assert rows[0]["photo_url"] is None


def test_a_postcode_is_not_a_street_address():
    for text in ("Examplestrasse, 10115 Berlin", "Example House, Docklands, E99 9XX", "Example Ave, Toronto, M0X 0X0", "10115 Berlin"):
        assert _parse_address(text)["street"] == ""
    assert _parse_address("Examplestr. 12, 10115 Berlin")["street"] == "examplestr 12"
    assert _parse_address("The Lofts, 1400 Example Ave, Austin, TX 78700") == {
        "street": "1400 example ave", "unit": "", "postcode": "78700", "place": frozenset({"austin"})}


def test_unit_missing_on_one_site_groups_only_when_unambiguous():
    street = "1400 S Example Ave, Springfield"
    named = home("zil:1", address=street, unit="1", grain="unit")
    bare = home("cl:2", address=street)
    assert ids(named, bare) == [["cl:2", "zil:1"]]
    # A second home in the building, on either site, makes the bare listing ambiguous.
    assert ids(named, bare, home("zil:3", address=street, unit="2", grain="unit")) == []
    assert ids(named, bare, home("cl:4", address=street)) == []
    # Unless only one of them has its exact rent, and its baths or its exact square feet agree.
    dearer = home("zil:3", address=street, unit="2", grain="unit", rent=named["rent"] + 40)
    assert ids(named, bare, dearer) == [["cl:2", "zil:1"]]
    assert ids(named, {**bare, "bathrooms": None}, dearer) == [["cl:2", "zil:1"]]
    assert ids(named, {**bare, "bathrooms": None, "sqft": None}, dearer) == []


def test_a_unit_number_with_padding_is_the_same_unit():
    street = "1400 S Example Ave, Springfield"
    for one, two in (("0917", "917"), ("03S", "3S"), ("06-506", "6-506")):
        assert ids(home("zil:1", address=street, unit=one, grain="unit"), home("cl:2", address=street, unit=two, grain="unit")) == [["cl:2", "zil:1"]]
    assert ids(home("zil:1", address=street, unit="100", grain="unit"), home("cl:2", address=street, unit="1", grain="unit")) == []


def test_the_rest_of_a_building_still_needs_the_same_rent():
    street = "1400 S Example Ave, Springfield"
    named, bare = home("zil:1", address=street, unit="1", grain="unit"), home("cl:2", address=street)
    assert ids(named, {**bare, "rent": 3300}) == []
    assert ids(named, {**bare, "bedrooms": None}) == []
    # An ad for every home of this size is covered by the nearest priced one, and never joins two homes together.
    size = {**bare, "grain": "floorplan"}
    assert ids(named, size) == [["cl:2", "zil:1"]]
    assert ids(named, size, home("zil:3", address=street, unit="2", grain="unit", rent=named["rent"] * 1.01)) == [["cl:2", "zil:1"]]
    assert ids(named, {**size, "rent": named["rent"] * 1.1}) == []


def test_a_unit_that_repeats_the_house_number_is_the_same_unit():
    street = "952 W Example Ave, Chicago, IL 60640"
    plain = home("domu:1", address=street, unit="505", grain="unit")
    assert ids(plain, home("af:2", address="952 W. Example Ave. - 952-505, Chicago, IL 60640", grain="unit")) == [["af:2", "domu:1"]]
    assert ids(plain, home("af:2", address=street, unit="952-505", grain="unit")) == [["af:2", "domu:1"]]
    assert ids(plain, home("af:2", address=street, unit="952-506", grain="unit")) == []
    for address, unit in (("7612 S Example Ave, 2E, Chicago, IL 60649", "2e"), ("5527 S. Example Ave - 1F, Chicago, IL", "1f"),
                          ("6700 S Example Ave Apt GDN, Chicago, IL", "gdn"), ("7201 S Example Dr - 409-1, Chicago, IL", "4091"),
                          ("10 Example Rd, E1, London", ""), ("1204 W Example St, Chicago, IL", "")):
        assert _parse_address(address)["unit"] == unit


def test_a_postcode_two_sites_disagree_on_is_settled_by_the_pins():
    one = home("domu:1", address="6343 N Example Ave, Chicago, IL 60645", unit="3E", grain="unit", lat=41.9972, lon=-87.6883)
    two = home("redfin:2", address="6343 N Example Ave, Chicago, IL 60659", unit="3E", grain="unit", lat=41.9972, lon=-87.6884)
    assert ids(one, two) == [["domu:1", "redfin:2"]]
    assert ids(one, {**two, "lat": 42.01}) == []


def test_one_building_on_two_sites_is_one_home_per_size():
    street = "1200 Invented Ln, Austin, TX"
    one = home("rentable:1", address=street, title="Loft", grain="floorplan", bathrooms=None)
    two = home("aptlist:2", address="1200 Invented Lane, Austin, TX 78757", title="Loft Apartments", grain="floorplan")
    assert ids(one, two) == [["aptlist:2", "rentable:1"]]
    assert ids(one, {**two, "rent": None}) == [["aptlist:2", "rentable:1"]]
    assert ids(one, {**two, "grain": "unit", "title": street, "unit": None}) == [["aptlist:2", "rentable:1"]]
    for other in ({"rent": one["rent"] * 1.5}, {"bedrooms": 9}, {"address": "1202 Invented Ln, Austin, TX"}, {"grain": "unit", "unit": "204", "rent": one["rent"] * 1.1}, {"source": "rentable"}):
        assert ids(one, {**two, **other}) == []


def test_one_building_advertised_twice_on_one_site():
    pin = {"address": "1200 Invented Ln, Austin, TX", "grain": "floorplan", "bathrooms": None, "sqft": None, "rent": 1681, "lat": 30.3, "lon": -97.7}
    one, two = home("rentable:1099-3bed", title="Loft", **pin), home("rentable:1147-3bed", title="Loft Apartments", **pin)
    assert ids(one, two) == [["rentable:1099-3bed", "rentable:1147-3bed"]]
    other_site = home("aptlist:9", title="Loft Apartments", **{**pin, "rent": 1750, "bathrooms": 2})
    assert ids(one, two, other_site) == [["aptlist:9", "rentable:1099-3bed", "rentable:1147-3bed"]]
    for other in ({"rent": 1700}, {"bedrooms": 2}, {"lat": 30.4}, {"address": "1202 Invented Ln, Austin, TX"}):
        assert ids(one, {**two, **other}) == []


def test_a_whole_building_ad_with_no_rent_is_its_floorplan_on_another_site():
    plan = home("aptlist:1", address="1200 W Invented Ln, Austin, TX 78756", title="June Loft", grain="floorplan", rent=1928)
    whole = home("affordable:2", address="1200 W Invented Ln, 101, Austin, TX 78756", title="1200 W Invented Ln, 101", grain="property", rent=None, bathrooms=None, sqft=None)
    assert ids(plan, whole) == [["affordable:2", "aptlist:1"]]
    assert ids(plan, {**whole, "bedrooms": None}) == [] and ids(plan, {**whole, "rent": 900}) == []


def test_look_alikes_stay_separate():
    a = home("zil:1", address="100 Park Ave, Springfield", unit="2A", grain="unit")
    assert ids(a, {**a, "id": "cl:2", "source": "cl", "address": "100 Park Ave S, Springfield"}) == []
    assert ids(a, {**a, "id": "cl:2", "source": "cl", "address": "100 Park Ave, Shelbyville"}) == []
    assert ids(a, {**a, "id": "cl:2", "source": "cl", "address": "Park Ave, Springfield", "unit": None}) == []
    # A copy of a real advert at a fraction of its rent is how scams work, so it keeps its own row.
    assert ids(a, {**a, "id": "cl:2", "source": "cl", "rent": 1400}) == []


def test_pins_group_only_with_every_other_fact_equal():
    a = home("zil:1", address="9 Example St, Springfield", lat=41.0, lon=-87.0)
    b = home("cl:2", address="Near the park", lat=41.0002, lon=-87.0002)
    assert ids(a, b) == [["cl:2", "zil:1"]]
    assert ids(a, {**b, "sqft": None}) == []
    assert ids(a, {**b, "lat": 41.002}) == []
    assert ids(a, {**b, "rent": 3050}) == []


def test_one_row_per_home_and_also_on():
    street = {"address": "1400 S Example Ave, Springfield", "unit": "4B", "grain": "unit"}
    rich = home("zil:1", **street, rent=3100, url="https://example.test/1", pets=True, parking=True)
    cheap = home("cl:2", **street, sqft=None)
    other = home("cl:9")
    rows = ranked([rich, cheap, other], [])
    assert len(rows) == 3 and rows["cl:2"]["group_lead"] == "zil:1" and rows["cl:9"]["also_on"] == []
    assert rows["cl:2"]["also_on"] == [
        {"listing_id": "zil:1", "source": "zil", "url": "https://example.test/1", "rent": 3100, "effective_monthly_cost": 3100.0}
    ]
    grouped = score_all([rich, cheap, other], CONFIG, [], one_per_home=True)
    assert {r["listing_id"] for r in grouped} == {"zil:1", "cl:9"} and [r["rank"] for r in grouped] == [1, 2]
    assert "cl:2" in ranked([rich, cheap, other], [], one_per_home=True, lead="cheapest")
    # Dropping one copy drops the home, rather than letting the other site's copy take its place.
    dropped = {**cheap, "pipeline": {"stage": "dropped", "tier": "ruled_out"}}
    lead = ranked([rich, dropped], [], one_per_home=True)
    assert list(lead) == ["cl:2"] and lead["cl:2"]["tier"] == "ruled_out"
    with pytest.raises(ValueError):
        score_all([], CONFIG, lead="newest")


def test_two_thousand_listings_rank_quickly():
    pick = random.Random(3)
    homes, ranks = [], []
    for n in range(2000):
        homes.append(home(f"s{n % 4}:{n}", rent=pick.randint(1500, 4000), sqft=pick.randint(600, 1600), bathrooms=pick.choice([1, 2, 3])))
        ranks.append(commute(f"s{n % 4}:{n}", *(trip(p, pick.randint(5, 40), 40) for p in ("ana", "ben"))))
    started = time.perf_counter()
    result = score_all(homes, CONFIG, ranks)
    assert time.perf_counter() - started < 3  # about 0.2 s on a laptop; the margin is for slow CI
    assert any(r["beaten_by"] for r in result)


def test_income_limited_homes_rank_after_open_ones_unless_asked():
    def home(key, rent, *tags):
        return {"id": key, "source": "x", "address": f"{key} Invented St", "rent": rent, "bedrooms": 2, "bathrooms": 1, "amenities": list(tags)}
    homes = [home("1", 900, "Income-restricted"), home("2", 1900)]
    config = {"search": {"residents": 2, "budget_per_person": 1000, "max_rent": 2000, "min_bedrooms": 2}, "people": []}
    flagged = score_all(homes, config)
    assert [r["listing_id"] for r in flagged] == ["2", "1"] and flagged[1]["held"] and flagged[1]["eligible"]
    assert flagged[0]["beaten_by"] is None
    config["search"]["income_restricted"] = "include"
    assert [r["listing_id"] for r in score_all(homes, config)] == ["1", "2"]
    config["search"]["income_restricted"] = "exclude"
    assert [r["eligible"] for r in score_all(homes, config)] == [True, False]


def test_a_page_read_as_a_range_and_by_size_does_not_count_the_building_again():
    page = {"address": "1200 Invented Ln, Austin, TX", "url": "https://x.test/loft", "bathrooms": None, "sqft": None}
    whole = home("rentable:7", **page, grain="property", bedrooms=None, rent=None)
    one, two = home("rentable:7-1bed", **page, grain="floorplan", bedrooms=1, rent=1500), home("rentable:7-2bed", **page, grain="floorplan", bedrooms=2, rent=1900)
    assert ids(whole, one, two) == [["rentable:7", "rentable:7-1bed"]]
    assert ids({**whole, "url": "https://x.test/other"}, one, two) == []
