import json
import unittest
from unittest.mock import patch

from housing import collectors, feeds

ZUMPER = "https://www.zumper.com/apartments-for-rent/springfield-il"
DOMU = "https://www.domu.com/chicago-il/apartments"


def zumper_home(number, **more):
    return {"listing_id": number, "listing_status": 1, "address": f"{number} Oak St #2", "city": "Springfield", "state": "IL",
            "zipcode": "62701", "lat": 39.8, "lng": -89.6, "min_bedrooms": 1, "max_bedrooms": 1, "min_bathrooms": 1, "min_price": 1000 + number,
            "min_square_feet": 600, "max_square_feet": 600, "url": f"/listings/{number}p", "floorplan_count": 1, "building_id": None, **more}


def zumper_page(homes, matching):
    state = {"currentSearch": {"listables": {"featured": [], "listables": homes, "matching": matching}}}
    return f"<html><script>window.__PRELOADED_STATE__ = {json.dumps(state)};\n</script></html>"


def domu_page(homes):
    return json.dumps({"markers": [{"rent": home} for home in homes], "query": []})


def domu_home(number, price, **more):
    return {"nid": str(number), "type": "listing", "status": "published", "title": f"{number} W Oak St #3", "price": f"${price:,}",
            "address": f"{number} W Oak St #3, Chicago, IL 60610", "bedroom_formatted": "2 Bedroom", "bathroom_formatted": "1",
            "area": "0", "address_lat": "41.9", "address_lng": "-87.6", "features_amenities_pets": "Cats Allowed", **more}


class FeedTests(unittest.TestCase):
    def test_zumper_building_is_one_row_per_size_and_a_mixed_card_waits_for_its_size(self) -> None:
        building = zumper_home(9, building_id=7, floorplan_count=4, building_name="The Elm")
        mixed = zumper_home(10, building_id=8, floorplan_count=4, max_bedrooms=3)
        rows = feeds.parse_zumper(zumper_page([zumper_home(1), building, mixed], 3), ZUMPER, "z", "2026-12-28T00:00:00+00:00")
        self.assertEqual([(r["source_id"], r["grain"]) for r in rows], [("1", "unit"), ("b7-1bed", "floorplan")])
        self.assertEqual((rows[0]["address"], rows[0]["unit"], rows[0]["rent"], rows[0]["lat"]), ("1 Oak St #2, Springfield, IL 62701", "2", 1001, 39.8))

    def test_zumper_asks_for_every_page_and_splits_a_list_past_its_depth(self) -> None:
        self.assertEqual(feeds.more_urls("zumper", zumper_page([zumper_home(n) for n in range(1, 26)], 60), f"{ZUMPER}/1-beds", []),
                         ([f"{ZUMPER}/1-beds?page=2", f"{ZUMPER}/1-beds?page=3"], False))
        urls, lost = feeds.more_urls("zumper", zumper_page([zumper_home(1)], 9000), f"{ZUMPER}/1-beds", [{"rent": 1500}, {"rent": 1700}])
        self.assertEqual((urls, lost), ([f"{ZUMPER}/1-beds/price-0,1700", f"{ZUMPER}/1-beds/price-1701,1000000"], False))
        self.assertEqual(feeds.more_urls("zumper", zumper_page([zumper_home(1)], 9000), f"{ZUMPER}/1-beds?page=2", []), ([], False))

    def test_domu_size_in_place_of_a_unit_is_not_a_home_of_its_own(self) -> None:
        homes = [domu_home(n, 1800, address=f"{n} W Oak St #{unit}, Chicago, IL 60610") for n, unit in ((1, "2/1.5"), (2, "1/1 + DEN"), (3, "STUDIO"), (4, "2F"))]
        rows = feeds.parse_domu(domu_page(homes), DOMU, "d", "2026-12-28T00:00:00+00:00")
        self.assertEqual([(r["address"], r["unit"], r["grain"]) for r in rows], [
            ("1 W Oak St, Chicago, IL 60610", None, "floorplan"), ("2 W Oak St, Chicago, IL 60610", None, "floorplan"),
            ("3 W Oak St, Chicago, IL 60610", None, "floorplan"), ("4 W Oak St #2F, Chicago, IL 60610", "2F", "unit")])

    def test_zumper_unknown_size_is_left_out(self) -> None:
        home = zumper_home(1, min_square_feet=9223372036854775807, max_square_feet=9223372036854775807)
        self.assertIsNone(feeds.parse_zumper(zumper_page([home], 1), ZUMPER, "z", "2026-12-28T00:00:00+00:00")[0]["sqft"])

    def test_every_photo_in_the_answer_is_kept(self) -> None:
        links = [f"https://content.domu.com/styles/full/s3/{n}.jpg.webp" for n in (1, 2)]
        home = domu_home(1, 1800, carousel_images=",".join(f"{link}?itok=a" for link in links))
        with_photos, without = feeds.parse_domu(domu_page([home, domu_home(2, 1800)]), DOMU, "d", "2026-12-28T00:00:00+00:00")
        self.assertEqual((with_photos["photos"], with_photos["photo_url"], without["photo_url"]), (links, links[0], None))
        row = feeds.parse_zumper(zumper_page([zumper_home(1, image_ids=[7, 8])], 1), ZUMPER, "z", "2026-12-28T00:00:00+00:00")[0]
        self.assertEqual((row["photo_url"], len(row["photos"])), ("https://img.zumpercdn.com/7/1280x960", 2))

    def test_domu_rows_and_split(self) -> None:
        building = {**domu_home(5, 1500), **dict(type="building", title="The Oak", bedroom="Studio", price="$1,500+", unit_count="3", address="The Oak, Chicago, IL 60610")}
        rows = feeds.parse_domu(domu_page([domu_home(1, 1800), building]), DOMU, "d", "2026-12-28T00:00:00+00:00")
        self.assertEqual([(r["address"], r["unit"], r["rent"], r["bedrooms"], r["sqft"], r["pets"], r["grain"]) for r in rows], [
            ("1 W Oak St #3, Chicago, IL 60610", "3", 1800, 2, None, True, "unit"),
            ("The Oak, Chicago, IL 60610", None, 1500, 0, None, True, "floorplan")])
        first = feeds.start_urls("domu", DOMU, {}, True)[0]
        full = domu_page([domu_home(n, 1000 + n) for n in range(300)])
        urls, lost = feeds.more_urls("domu", full, first, [])
        self.assertFalse(lost)
        self.assertIn("domu_rentalprice_max=1150", urls[0])
        self.assertIn("domu_rentalprice_min=1151", urls[1])
        same = first.replace("max=1000000", "max=900").replace("min=0", "min=900")
        self.assertEqual(feeds.more_urls("domu", full, same, []), ([], True))

    def test_whole_city_reads_past_one_failed_page_ignores_limits_and_can_carry_on(self) -> None:
        source = {"id": "z", "adapter": "zumper", "url": ZUMPER, "enabled": True, "permission_note": "x", "search": {"max_rent": 1}, "max_pages": 1}

        def fetch(url, timeout, **_):
            if "page=2" in url:
                return collectors._Fetch(500, url, b"", "text/html")
            number = 100 * feeds.ZUMPER_SIZES.index(url.split("?")[0].split("/")[-1]) + (3 if "page=3" in url else 1)
            return collectors._Fetch(200, url, zumper_page([zumper_home(number)], 3 if "/studios" in url else 1).encode(), "text/html")

        seen = []
        settings = {"respect_robots": False}
        with patch.object(collectors, "_fetch_url", side_effect=fetch), patch.object(collectors, "_sleep"):
            result = collectors.collect_source(source, settings=settings, whole_city=True, on_page=lambda rows, left: seen.append((len(rows), len(left))))
            self.assertEqual(len(result["listings"]), 7)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(seen[-1], (1, 0))
            rest = collectors.collect_source(source, settings=settings, whole_city=True, pending=[f"{ZUMPER}/5-beds"])
        self.assertEqual([r["source_id"] for r in rest["listings"]], ["501"])

    def test_a_browser_check_is_never_taken_for_the_end_of_the_list(self) -> None:
        source = {"id": "z", "adapter": "zumper", "url": ZUMPER, "enabled": True, "permission_note": "x", "search": {}}

        def fetch(url, timeout, **_):
            body = zumper_page([zumper_home(1)], 3) if "page" not in url else "<html><title>Client Challenge</title></html>"
            return collectors._Fetch(200, url, body.encode(), "text/html")

        with patch.object(collectors, "_fetch_url", side_effect=fetch) as asked, patch.object(collectors, "_sleep"):
            result = collectors.collect_source(source, settings={"respect_robots": False}, whole_city=True)
        self.assertEqual((result["status"], len(result["listings"]), asked.call_count), ("partial", 1, 2))
        self.assertIn("human-verification", result["errors"][-1])


if __name__ == "__main__":
    unittest.main()
