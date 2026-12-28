from __future__ import annotations

from io import BytesIO
import json
import unittest
from unittest.mock import patch

from housing import adverts, collectors, portals, store
from housing.cities_meta import resolve_city_meta
from housing.sources import default_sources, source_catalog

SEEN = "2026-12-22T12:00:00Z"
ROBOTS = "User-agent: *\nAllow: /\n"


def fetched(url: str, body: str = "", status: int = 200, *, to: str | None = None, kind: str = "text/html"):
    return collectors._Fetch(status, url, body.encode(), kind, None if status == 200 else f"HTTP {status}", to)


def craigslist_page(postings: list[dict]) -> str:
    items = [{"item": {
        "@type": "Apartment", "name": p["name"], "numberOfBedrooms": p.get("beds", 2), "numberOfBathroomsTotal": 1,
        "latitude": p["lat"], "longitude": p["lon"], "address": {"addressLocality": "Sampleton", "addressRegion": "TX"},
    }} for p in postings]
    cards = "".join(
        f'<li class="cl-static-search-result" title="{p["name"]}"><a href="https://www.craigslist.org/view/d/sample/{p["id"]}">'
        f'<div class="title">{p["name"]}</div><div class="price">${p["price"]:,}</div></a></li>'
        for p in postings
    )
    return (f'<script type="application/ld+json" id="ld_searchpage_results">{json.dumps({"itemListElement": items})}</script>'
            f"<ol>{cards}</ol>")


def postings(count: int, prefix: str, first_price: int = 1000) -> list[dict]:
    return [{"id": f"{prefix}{n:010d}", "name": f"Sample home {prefix}{n}", "price": first_price + n,
             "lat": 30.1 + n / 1000, "lon": -97.7} for n in range(count)]


def next_data(page_props: dict) -> str:
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps({"props": {"pageProps": page_props}})}</script>'


class CityTests(unittest.TestCase):
    def test_qualified_names_beat_the_famous_city(self) -> None:
        expected = {
            "Portland": ("US", "OR"), "Portland, ME": ("US", "ME"), "London": ("GB", "ENG"),
            "London, Ontario": ("CA", "ON"), "Bloomington, IL": ("US", "IL"), "Toronto, CA": ("CA", "ON"),
            "Vancouver, WA": ("US", "WA"), "Columbus OH": ("US", "OH"), "Paris, TX": ("US", "TX"), "NYC": ("US", "NY"),
        }
        for city, place in expected.items():
            meta = resolve_city_meta(city)
            self.assertEqual((meta["country"], meta["region"]), place, city)
            self.assertIsNotNone(meta["lat"], city)
        self.assertEqual(resolve_city_meta("St. Louis, MO")["lat"], resolve_city_meta("Saint Louis, MO")["lat"])

    def test_unknown_places_are_not_guessed(self) -> None:
        self.assertFalse(resolve_city_meta("Zzyzxville Nowhere")["matched"])
        small = resolve_city_meta("Zzyzxville, MT")
        self.assertEqual((small["timezone"], small["lat"]), ("America/Denver", None))

    def test_every_supported_country_gets_runnable_sources(self) -> None:
        adapters = {city: [s["adapter"] for s in portals.automatic_sources(city)]
                    for city in ("Austin, TX", "Bloomington, IN", "Leeds, UK", "Mississauga, ON", "Berlin")}
        us = ["craigslist", "apartmentlist", "rentable", "affordablehousing", "zumper"]
        self.assertEqual(adapters["Austin, TX"], us)
        self.assertEqual(adapters["Bloomington, IN"], us)
        self.assertEqual(adapters["Leeds, UK"], ["craigslist", "rightmove"])
        self.assertEqual(adapters["Mississauga, ON"], ["craigslist", "kijiji"])
        self.assertEqual(adapters["Berlin"], ["craigslist"])
        naperville = portals.automatic_sources("Naperville, IL")[0]["url"]
        self.assertIn("/search/area/chicago?", naperville)
        self.assertIn("st-paul-mn", portals.automatic_sources("Saint Paul, MN")[2]["url"])

    def test_city_catalog_adds_to_automatic_portals_without_doubling(self) -> None:
        enabled = [s["adapter"] for s in default_sources("Chicago, IL")]
        self.assertEqual(enabled.count("craigslist"), 1)
        self.assertIn("apartmentlist", enabled)
        self.assertIn("appfolio", enabled)

    def test_homeharvest_turns_on_only_when_installed(self) -> None:
        for spec, expected in ((None, False), (object(), True)):
            with patch("housing.sources.importlib.util.find_spec", return_value=spec):
                found = [s["enabled"] for s in source_catalog("Austin, TX") if s["adapter"] == "homeharvest"]
            self.assertEqual(found, [expected])


class SearchUrlTests(unittest.TestCase):
    BRIEF = {"min_bedrooms": 3, "residents": 3, "budget_per_person": 1000}

    def test_brief_becomes_each_portals_own_filter(self) -> None:
        cases = {
            ("craigslist", "https://www.craigslist.org/search/area/austin?cat=apa"):
                "https://www.craigslist.org/search/area/austin?cat=apa&min_bedrooms=3&max_price=3300",
            ("craigslist", "https://austin.craigslist.org/search/apa?availabilityMode=0"):
                "https://www.craigslist.org/search/area/austin?cat=apa&availabilityMode=0&min_bedrooms=3&max_price=3300",
            ("rentable", "https://www.rentable.co/austin-tx"):
                "https://www.rentable.co/austin-tx/3-bedroom-apartments-for-rent",
            ("affordablehousing", "https://www.affordablehousing.com/austin-tx/"):
                "https://www.affordablehousing.com/austin-tx/3-bed/",
            ("kijiji", "https://www.kijiji.ca/b-apartments-condos/city-of-toronto/c37l1700273"):
                "https://www.kijiji.ca/b-apartments-condos/city-of-toronto/3+bedrooms__3+bedroom+den__"
                "4+bedrooms__4+bedroom+den__5+bedrooms/c37l1700273a27949001",
        }
        for (adapter, url), expected in cases.items():
            self.assertEqual(portals.search_url(adapter, url, self.BRIEF), expected)

    def test_a_filter_the_user_typed_wins(self) -> None:
        url = "https://www.craigslist.org/search/area/austin?cat=apa&max_price=1800"
        self.assertIn("max_price=1800", portals.search_url("craigslist", url, self.BRIEF))
        self.assertNotIn("max_price=3300", portals.search_url("craigslist", url, self.BRIEF))


class PortalParseTests(unittest.TestCase):
    def test_craigslist_never_borrows_another_postings_location(self) -> None:
        homes = postings(2, "aaaa")
        homes[1]["price"] = 1
        page = craigslist_page(homes)
        # Drop the first structured record so the two lists no longer line up.
        document = json.loads(page.split(">", 1)[1].split("</script>")[0])
        broken = page.replace(json.dumps(document), json.dumps({"itemListElement": document["itemListElement"][1:]}))
        rows = collectors.parse("craigslist", broken, "https://www.craigslist.org/search/area/austin", "cl", SEEN)
        self.assertEqual([row["lat"] for row in rows], [None, homes[1]["lat"]])
        self.assertEqual(rows[0]["source_id"], homes[0]["id"])
        self.assertIsNone(rows[1]["rent"], "a $1 placeholder is not a rent")

    def test_apartment_list_prices_each_size_separately(self) -> None:
        flight = (
            'x:{"listing":{"rental_id":"p1","slug":"/tx/sampleton/sample-court","display_name":"Sample Court"}}'
            '{"p1":[{"unitType":"Studio","price":900,"unitTitle":"Unit 1","availableNow":true,"isTotalPrice":false},'
            '{"unitType":"3 Bed","price":2100,"unitTitle":"Unit 9","availableNow":false,'
            '"availableWhen":"2027-02-01T00:00:00.000Z","leaseLength":12,"isTotalPrice":true}]}'
        )
        packed = json.dumps([1, flight], separators=(",", ":"))
        page = (f'<script>self.__next_f.push({packed})</script>'
                '<a href="/tx/sampleton/sample-court">Sample Court</a><address>1 Sample St, Sampleton, TX 70000</address>')
        studio, three = collectors.parse("apartmentlist", page, "https://www.apartmentlist.com/tx/sampleton", "al", SEEN)
        self.assertEqual((studio["bedrooms"], studio["rent"], studio["grain"]), (0, 900, "floorplan"))
        self.assertEqual((three["rent"], three["total_monthly_cost"]), (None, 2100), "an all-in price is not base rent")
        self.assertEqual(three["address"], "1 Sample St, Sampleton, TX 70000")
        self.assertEqual(three["available_date"], "2027-02-01")
        for limit, expected in ((2000, (2, 0)), (1900, (1, 1))):
            kept, dropped = collectors._filter_listings([studio, three], {"max_rent": limit})
            self.assertEqual((len(kept), dropped), expected, "an all-in price counts, and up to a tenth over is kept as a close call")

    def test_rentable_uses_a_range_only_for_one_size(self) -> None:
        def tile(number: int, price: str, sizes: str) -> str:
            return (f'<div id="serp-item-property-id-{number}" class="property-tile">'
                    f'<div class="rent-range-item">{price}</div><a href="/x">Sample Flats</a>'
                    f'<div class="property-address">{number} Sample St Round Rock, TX</div>'
                    f'<div class="property-details-section">{sizes} | Available Now</div>'
                    f'<a class="prop-page-link" href="/round-rock-tx/sample-{number}"></a></div>')

        page = tile(11, "$1,700 - 1,830", "3 BR") + tile(12, "$999 - 1,599", "Studio - 2 BR") + tile(13, "$950 PER ROOM", "3 BR")
        one, many, room = collectors.parse("rentable", page, "https://www.rentable.co/round-rock-tx", "r", SEEN)
        self.assertEqual((one["bedrooms"], one["rent"], one["address"]), (3, 1700, "11 Sample St, Round Rock, TX"))
        self.assertEqual((many["bedrooms"], many["rent"], many["grain"]), (None, None, "property"))
        self.assertIn("$999 - 1,599", many["notes"])
        self.assertIsNone(room["rent"], "a per-room price is not the home's rent")
        named = collectors.parse("rentable", tile(15, "$1,800", "2 BR").replace("15 Sample St", "15 Sample St Unit 2D"), "https://www.rentable.co/x", "r", SEEN)[0]
        self.assertEqual((named["unit"], named["grain"]), ("2D", "unit"))
        for title, address in (("347 E 48th St", "347 E 48th St, Chicago, IL"), ("2 Bedroom Flat", "Chicago, IL")):
            page = tile(14, "$900", "1 BR").replace("Sample Flats", title).replace("14 Sample St Round Rock, TX", "Chicago, IL")
            self.assertEqual(collectors.parse("rentable", page, "https://www.rentable.co/x", "r", SEEN)[0]["address"], address)

    def test_affordable_housing_keeps_mixed_size_prices_unknown(self) -> None:
        def card(number: int, price: str, details: str) -> str:
            return (f'<div class="premiumcard--dataholder"><div class="premiumcard--price">{price}</div>'
                    f'<span>Total Monthly Price</span><div class="premiumcard--details">{details}</div>'
                    f'<a class="listing-card--stretched-link" href="https://www.affordablehousing.com/x/s-{number}/"></a>'
                    f'<div class="tnresult--propertyaddress">{number} Sample St, 2B, Sampleton, TX 70000</div>'
                    "Section 8 welcome</div>")

        page = card(21, "$1,200", "3 beds | 2 baths | 900 sqft | Apartment") + card(22, "$700 - $1,500", "1-3 beds | 1-2 baths")
        one, many = collectors.parse(
            "affordablehousing", page, "https://www.affordablehousing.com/x/3-bed/", "ah", SEEN)
        self.assertEqual((one["total_monthly_cost"], one["unit"], one["sqft"], one["grain"]), (1200, "2B", 900, "unit"))
        self.assertIn("Section 8", one["notes"])
        self.assertEqual((many["bedrooms"], many["rent"], many.get("total_monthly_cost")), (3, None, None))

    def test_each_card_keeps_its_own_photo_link_and_nothing_else(self) -> None:
        flight = ('x:{"listing":{"rental_id":"p1","slug":"/tx/sampleton/a","display_name":"A","first_photo":[{"id":"abc123"}]}}'
                  '{"listing":{"rental_id":"p2","slug":"/tx/sampleton/b","display_name":"B","first_photo":[]}}'
                  '{"p1":[{"unitType":"3 Bed","price":2100}],"p2":[{"unitType":"3 Bed","price":2200}]}')
        page = f'<script>self.__next_f.push({json.dumps([1, flight], separators=(",", ":"))})</script>'
        with_photo, without = collectors.parse("apartmentlist", page, "https://www.apartmentlist.com/tx/sampleton", "al", SEEN)
        self.assertTrue(with_photo["photo_url"].startswith("https://cdn.apartmentlist.com/image/upload/"))
        self.assertTrue(with_photo["photo_url"].endswith("/abc123.jpg"))
        self.assertIsNone(without["photo_url"])

        tile = ('<div id="serp-item-property-id-{0}" class="property-tile"><img src="/logo.png">{1}<a href="/x">Flats</a>'
                '<a class="prop-page-link" href="/x/sample-{0}"></a></div>')
        page = tile.format(1, '<amp-img src="https://images.rentable.co/1/front.jpg"></amp-img>') + tile.format(2, "")
        first, second = collectors.parse("rentable", page, "https://www.rentable.co/x", "r", SEEN)
        self.assertEqual((first["photo_url"], second["photo_url"]), ("https://images.rentable.co/1/front.jpg", None))

        card = ('<article><img src="https://photouploader.affordablehousing.com/{0}.jpg"><div class="premiumcard--dataholder">'
                '<a class="listing-card--stretched-link" href="https://www.affordablehousing.com/x/s-{0}/"></a></div></article>')
        rows = collectors.parse("affordablehousing", card.format(1) + card.format(2), "https://www.affordablehousing.com/x/", "ah", SEEN)
        self.assertEqual([row["photo_url"][-5:] for row in rows], ["1.jpg", "2.jpg"])

    def test_photos_only_come_from_the_sites_own_hosts(self) -> None:
        row = {"source": "s", "source_id": "1"}
        for url, kept in (("https://images.rentable.co/a.jpg", True), ("http://images.rentable.co/a.jpg", False),
                          ("https://images.rentable.co.example.com/a.jpg", False), ("javascript:alert(1)", False), ("https://tracker.example/a.gif", False)):
            self.assertEqual(bool(store.validate_listing({**row, "photo_url": url})["photo_url"]), kept, url)

    def test_affordable_housing_badges_become_warnings(self) -> None:
        def card(number: int, badge: str, when: str = "Available Now") -> str:
            return (f'<article><div class="premiumcard--dataholder"><div class="premiumcard--price">$1,200<i class="ic--go8--badge"></i></div>'
                    f'<span>{when}</span><div class="premiumcard--details">3 beds | 2 baths</div>'
                    f'<a class="listing-card--stretched-link" href="https://www.affordablehousing.com/x/s-{number}/"></a>'
                    f'<div class="tnresult--propertyaddress">{number} Sample St, Sampleton, TX 70000</div></div>'
                    f'<div class="premiumcard--bottom">{badge}</div></article>')

        page = card(1, "<span>Income Restricted</span>") + card(2, "", "Waiting List") + card(3, "")
        limited, waiting, plain = collectors.parse("affordablehousing", page, "https://www.affordablehousing.com/x/", "ah", SEEN)
        self.assertEqual((limited["amenities"], waiting["amenities"]), (["Income-restricted"], ["Waiting list"]))
        self.assertIn("cannot rent it", limited["notes"])
        self.assertIsNone(waiting["available_date"])
        self.assertFalse(plain["amenities"])
        self.assertIn("voucher holders", plain["notes"])

    def test_room_ads_never_price_the_whole_home(self) -> None:
        for title in ("Room for rent in 4br house", "Looking for a roommate", "$900/room 4 bed 2 bath", "Private room near campus",
                      "3 bed, leased by the bedroom", "Rooms available in shared house", "I'm looking a roommate to rent a room 850 only"):
            self.assertTrue(adverts.is_room_ad(title), title)
        for title in ("4 Bedroom House for Rent", "Bonus Room for a Studio or Office, 4 Bed", "Roommate-Friendly 2 Bed 2 Bath",
                      "Room for Two: 2 Bed 2 Bath", "3 bedroom available now", "2 BED ROOMS for rent", "Private Yard and Game Room, 3 Bed",
                      "Hardwood Floors and a Shared Back Yard", "2x1 Now available, Room to grow", None):
            self.assertFalse(adverts.is_room_ad(title), title)
        page = ('<ol><li class="cl-static-search-result" title="Room for rent, 3br"><a href="https://austin.craigslist.org/apa/d/x/123.html">'
                '<div class="title">Room for rent, 3br</div><div class="price">$950</div></a></li></ol>')
        room = collectors.parse("craigslist", page, "https://austin.craigslist.org/search/apa", "cl", SEEN)[0]
        self.assertIsNone(room["rent"])
        self.assertEqual(room["amenities"], ["Room in a shared home"])
        self.assertIn("950 a month for the room", room["notes"])

    def test_rightmove_and_kijiji_facts(self) -> None:
        rightmove = next_data({"searchResults": {"resultCount": "1", "properties": [{
            "id": 5, "bedrooms": 2, "bathrooms": 1, "displayAddress": "Sample Road, Sampleton",
            "location": {"latitude": 51.5, "longitude": -0.1}, "propertySubType": "Flat", "displaySize": "700 sq. ft.",
            "price": {"amount": 300, "frequency": "weekly"}}]}})
        flat = collectors.parse("rightmove", rightmove, "https://www.rightmove.co.uk/x", "rm", SEEN)[0]
        self.assertEqual((flat["rent"], flat["sqft"], flat["lat"]), (1300, 700, 51.5))
        kijiji = next_data({"__APOLLO_STATE__": {"RealEstateListing:7": {
            "id": "7", "url": "https://www.kijiji.ca/v-apartments-condos/x/sample/7", "title": "Sample suite",
            "price": {"type": "FIXED", "amount": 185000}, "location": {"address": "1 Sample St, Toronto, ON",
            "coordinates": {"latitude": 43.7, "longitude": -79.4}}, "attributes": {"all": [
                {"canonicalName": "numberbedrooms", "canonicalValues": ["1.5"]},
                {"canonicalName": "numberbathrooms", "canonicalValues": ["15"]},
                {"canonicalName": "petsallowed", "canonicalValues": ["0"]}]}}}})
        suite = collectors.parse("kijiji", kijiji, "https://www.kijiji.ca/x", "kj", SEEN)[0]
        self.assertEqual((suite["rent"], suite["bedrooms"], suite["bathrooms"], suite["pets"]), (1850, 1, 1.5, False))
        self.assertIn("den", suite["notes"])


class PortalCollectionTests(unittest.TestCase):
    AREA = "https://www.craigslist.org/search/area/austin?cat=apa&lat=30.1&lon=-97.7&search_distance=12"
    CITY = "https://www.craigslist.org/search/city/austin-tx?cat=apa&lat=30.1&lon=-97.7&radius=12"

    def source(self, **changes) -> dict:
        return {"id": "cl", "adapter": "craigslist", "url": self.AREA, "enabled": True, "max_pages": 3,
                "permission_note": "Public test", **changes}

    def run_with(self, source: dict, responses: list, **kwargs) -> tuple[dict, list[str]]:
        with patch.object(collectors, "_fetch_url", side_effect=responses) as fetch, patch.object(collectors, "_sleep"):
            result = collectors.collect_source(source, **kwargs)
        self.calls = fetch.call_args_list
        return result, [call.args[0] for call in fetch.call_args_list]

    def test_redirect_is_followed_and_a_full_page_is_split_by_price(self) -> None:
        result, urls = self.run_with(self.source(), [
            fetched("https://www.craigslist.org/robots.txt", ROBOTS, kind="text/plain"),
            fetched(self.AREA, status=301, to=self.CITY),
            fetched(self.CITY, craigslist_page(postings(200, "aaaa"))),
            fetched(self.CITY + "&max_price=1099", craigslist_page(postings(120, "bbbb"))),
            fetched(self.CITY + "&min_price=1100", craigslist_page(postings(90, "cccc"))),
        ])
        self.assertEqual((result["status"], len(result["listings"]), result["requests"]), ("success", 410, 5))
        self.assertEqual(urls[1:], [self.AREA, self.CITY, self.CITY + "&max_price=1099", self.CITY + "&min_price=1100"])

    def test_redirects_stay_on_site_and_obey_the_new_hosts_robots(self) -> None:
        away, urls = self.run_with(self.source(), [
            fetched("https://www.craigslist.org/robots.txt", ROBOTS, kind="text/plain"),
            fetched(self.AREA, status=302, to="https://elsewhere.example/search"),
        ])
        self.assertEqual((away["status"], len(urls)), ("blocked", 2))
        closed, urls = self.run_with(self.source(), [
            fetched("https://www.craigslist.org/robots.txt", ROBOTS, kind="text/plain"),
            fetched(self.AREA, status=302, to="https://closed.craigslist.org/search/apa"),
            fetched("https://closed.craigslist.org/robots.txt", "User-agent: *\nDisallow: /\n", kind="text/plain"),
        ])
        self.assertEqual((closed["status"], len(urls)), ("blocked", 3))
        self.assertFalse(collectors._same_site("https://b.co.uk/x", "https://a.co.uk/x"))
        self.assertFalse(collectors._same_site("http://www.a.com/x", "https://www.a.com/x"))
        self.assertFalse(collectors._same_site("https://other.appfolio.com/x", "https://sample.appfolio.com/x"))
        self.assertTrue(collectors._same_site("https://b.a.co.uk/x", "https://www.a.co.uk/x"))

    def test_access_settings_are_the_users_choice(self) -> None:
        page = fetched(self.AREA, craigslist_page(postings(1, "aaaa")))
        workspace = {"respect_robots": False, "user_agent": "my-reader/1.0"}
        result, urls = self.run_with(self.source(), [page], settings=workspace)
        self.assertEqual((result["status"], urls), ("success", [self.AREA]))
        self.assertEqual(self.calls[0].kwargs["user_agent"], "my-reader/1.0")
        # The source's own choice wins over the workspace.
        result, urls = self.run_with(self.source(respect_robots=True), [
            fetched("https://www.craigslist.org/robots.txt", "User-agent: *\nDisallow: /\n", kind="text/plain"),
        ], settings=workspace)
        self.assertEqual((result["status"], len(urls)), ("blocked", 1))
        bad, urls = self.run_with(self.source(user_agent="two\nlines"), [])
        self.assertEqual((bad["status"], urls), ("error", []))

    def test_a_contact_form_captcha_is_not_mistaken_for_a_challenge(self) -> None:
        robots = fetched("https://www.craigslist.org/robots.txt", ROBOTS, kind="text/plain")
        page = craigslist_page(postings(1, "aaaa")) + "<form class='g-recaptcha'>"
        listed, _ = self.run_with(self.source(), [robots, fetched(self.AREA, page)])
        challenged, _ = self.run_with(self.source(), [robots, fetched(self.AREA, "<p>Solve this captcha</p>")])
        self.assertEqual((listed["status"], challenged["status"]), ("success", "blocked"))

    def test_portal_without_this_city_is_empty_not_broken(self) -> None:
        source = self.source(adapter="rentable", url="https://www.rentable.co/zzyzxville-mt")
        result, _ = self.run_with(source, [
            fetched("https://www.rentable.co/robots.txt", ROBOTS, kind="text/plain"), fetched(source["url"], status=404),
        ])
        self.assertEqual(result["status"], "empty")
        self.assertIn("may not cover", result["message"])

    def test_census_batch_places_only_matched_street_addresses(self) -> None:
        class Response:
            def __enter__(self): return self
            def __exit__(self, *_): return False
            def read(self, _): return b'"0","1 Sample St, Sampleton, TX","Match","Exact","1 SAMPLE ST","-97.5,30.5","1","L"\n"1","x","No_Match"\n'

        rows = [{"address": "1 Sample St, Apt 4, Sampleton, TX 70000", "lat": None}, {"address": "2 Sample St, Sampleton, TX", "lat": None},
                {"address": "Sampleton, TX", "lat": None}]
        with patch.object(portals.request, "urlopen", return_value=Response()) as call:
            self.assertEqual(portals.locate_us_rows(rows), 1)
        self.assertEqual((rows[0]["lat"], rows[0]["lon"], rows[1]["lat"], rows[2]["lat"]), (30.5, -97.5, None, None))
        self.assertIn(b"1 Sample St,Sampleton,TX,70000", call.call_args.args[0].data)

    def test_hud_list_tags_income_limited_buildings_by_address(self) -> None:
        def project(name, address, total, limited, **more):
            return {"attributes": {"PROJECT": name, "STD_ADDR": address, "N_UNITS": total, "LI_UNITS": limited, **more},
                    "geometry": {"x": -97.5, "y": 30.5}}

        answer = {"features": [
            project("SAMPLE COURTS", "10 E 2nd St", 80, 80), project("MIXED PLACE", "20 E Mlk Jr Blvd", 100, 20),
            project("LEFT THE PROGRAM", "30 Sample Ave", 50, 50, NONPROG="1")]}

        def home(address, lat=30.5):
            return {"address": address, "lat": lat, "lon": -97.5, "amenities": None, "notes": None}

        rows = [home("10 East 2nd Street, Sampleton, TX 70000"), home("20 E Martin Luther King Jr Blvd, Sampleton, TX"),
                home("30 Sample Ave, Sampleton, TX"), home("10 W 2nd St, Sampleton, TX"), home("10 E 2nd St, Elsewhere, TX", 30.7),
                home("10 High Street, Leeds LS1 4AA")]
        portals._tax_credit_homes.cache_clear()
        with patch.object(portals.request, "urlopen", return_value=BytesIO(json.dumps(answer).encode())) as call:
            self.assertEqual(portals.mark_income_limits(rows), 1)
        self.assertEqual(rows[0]["amenities"], ["Income-restricted"])
        self.assertIn("80 of its 80 homes", rows[0]["notes"])
        self.assertIsNone(rows[1]["amenities"])
        self.assertIn("20 of its 100 homes", rows[1]["notes"])
        self.assertTrue(all(row["notes"] is None for row in rows[2:]))
        self.assertNotIn("Sample", call.call_args.args[0].full_url)
        portals._tax_credit_homes.cache_clear()
        with patch.object(portals.request, "urlopen", side_effect=OSError("offline")):
            self.assertEqual(portals.mark_income_limits([home("10 E 2nd St, Sampleton, TX")]), 0)
        portals._tax_credit_homes.cache_clear()


if __name__ == "__main__":
    unittest.main()
