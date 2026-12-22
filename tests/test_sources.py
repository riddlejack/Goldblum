from __future__ import annotations

import unittest

from housing.portals import browser_search
from housing.sources import default_sources, source_catalog


class SourceCatalogTests(unittest.TestCase):
    def test_chicago_has_runnable_breadth_and_visible_gaps(self) -> None:
        catalog = source_catalog("Chicago, IL")
        enabled = [source for source in catalog if source["enabled"]]
        self.assertGreaterEqual(len(enabled), 6)
        self.assertGreaterEqual(len({source["adapter"] for source in enabled}), 4)
        self.assertTrue(all(source["catalog_source"] is True for source in catalog))
        self.assertTrue(all({"id", "adapter", "permission_note", "max_pages", "max_listings", "search"} <= source.keys() for source in catalog))
        gaps = {source["id"] for source in catalog if source["adapter"] == "assisted"}
        self.assertTrue({"rentcafe-chicago-assisted", "domu-assisted", "apartment-list-assisted", "compass-assisted"} <= gaps)

    def test_default_sources_overlay_search_without_mutating_catalog(self) -> None:
        defaults = default_sources("Chicago", {"max_rent": 3000, "min_sqft": 900})
        self.assertTrue(defaults)
        self.assertTrue(all(source["search"]["max_rent"] == 3000 for source in defaults))
        self.assertTrue(all(source["search"]["min_sqft"] == 900 for source in defaults))
        self.assertTrue(all("max_rent" not in source["search"] for source in source_catalog("Chicago")))

    def test_unknown_city_does_not_block_custom_source_setup(self) -> None:
        catalog = source_catalog("Zzyzxville Nowhere")
        self.assertEqual(default_sources("Zzyzxville Nowhere"), [])
        self.assertEqual({source["adapter"] for source in catalog}, {"homeharvest", "assisted"})
        self.assertEqual(catalog[0]["search"]["location"], "Zzyzxville Nowhere")

    def test_every_us_city_lists_the_browser_portals_at_its_own_address(self) -> None:
        pages = {s["browser_recipe"]: s["url"] for s in source_catalog("Austin, TX") if s.get("browser_recipe")}
        self.assertEqual(pages, {
            "zillow": "https://www.zillow.com/austin-tx/rentals/",
            "redfin": "https://www.redfin.com/city/30818/TX/Austin/rentals",
            "apartments": "https://www.apartments.com/austin-tx/",
            "rentcafe": "https://www.rentcafe.com/apartments-for-rent/austin-tx/",
            "compass": "https://www.compass.com/for-rent/austin-tx/",
        })
        chicago = [s.get("browser_recipe") for s in source_catalog("Chicago, IL")]
        self.assertEqual([chicago.count(r) for r in ("zillow", "redfin", "apartments", "rentcafe", "compass")], [1] * 5)
        self.assertIn("https://www.zillow.com/saint-louis-mo/rentals/", {s.get("url") for s in source_catalog("St. Louis, MO")})
        self.assertFalse([s for s in source_catalog("Leeds, UK") if s.get("browser_recipe")])
        # A town Redfin has no known number for gets no guessed Redfin address.
        self.assertNotIn("redfin", {s.get("browser_recipe") for s in source_catalog("Nowhereville, KS")})

    def test_browser_addresses_carry_the_brief_and_leave_a_users_own_filters_alone(self) -> None:
        brief = {"min_bedrooms": 3, "max_rent": 3300}
        for recipe, url, wanted in (
            ("zillow", "https://www.zillow.com/austin-tx/rentals/", "https://www.zillow.com/austin-tx/rentals/3-_beds/"),
            ("apartments", "https://www.apartments.com/austin-tx/", "https://www.apartments.com/austin-tx/min-3-bedrooms-under-3300/"),
            ("redfin", "https://www.redfin.com/city/30818/TX/Austin/rentals",
             "https://www.redfin.com/city/30818/TX/Austin/rentals/filter/min-beds=3,max-price=3300"),
        ):
            filled, limits = browser_search(recipe, url, brief)
            self.assertEqual(filled, wanted)
            self.assertEqual(limits["min_bedrooms"], 3)
            self.assertEqual(browser_search(recipe, url, {}), (url, {}))
            self.assertEqual(browser_search(recipe, wanted, {"min_bedrooms": 1}), (wanted, {}))


if __name__ == "__main__":
    unittest.main()
