import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from housing import wholecity
from housing.cli import main, state
from housing.store import Store

SQUARE = [[[-88.0, 41.0], [-87.0, 41.0], [-87.0, 42.0], [-88.0, 42.0], [-88.0, 41.0]],
          [[-87.6, 41.4], [-87.4, 41.4], [-87.4, 41.6], [-87.6, 41.6], [-87.6, 41.4]]]


def row(number, source, **more):
    return {"id": f"{source}:{number}", "source": source, "source_id": str(number), "url": f"https://x.test/{source}/{number}", "title": "Call Pat 555-0100",
            "address": "12 Oak St #2, Chicago, IL 60601", "unit": "2", "grain": "unit", "rent": 1500, "total_monthly_cost": None, "bedrooms": 1, "bathrooms": 1,
            "lat": 41.2, "lon": -87.2, "sqft": None, "available_date": None, "pets": None, "parking": None, "observed_at": "2026-12-28T00:00:00+00:00", **more}


class SnapshotTests(unittest.TestCase):
    def test_limits_leave_out_the_town_the_city_surrounds(self) -> None:
        self.assertEqual([wholecity.inside(41.2, -87.2, SQUARE), wholecity.inside(41.5, -87.5, SQUARE), wholecity.inside(43, -87.2, SQUARE)], [True, False, False])
        self.assertIsNone(wholecity.in_city({"address": "Lakeview"}, "Chicago, IL", SQUARE))

    def test_one_home_on_two_sites_counts_once_keeps_both_links_and_only_facts(self) -> None:
        rows = [row(1, "domu-chicago-il"), row(2, "zumper-chicago-il", sqft=700), row(3, "domu-chicago-il", lat=43.0), row(4, "x-appfolio", unit="9", address="12 Oak St #9, Chicago, IL 60601")]
        homes, summary = wholecity.snapshot(rows, "Chicago, IL", SQUARE)
        self.assertEqual((summary["rows_in_city"], summary["unique"], summary["on_more_than_one_site"]), (3, 2, 1))
        both = next(home for home in homes if len(home["links"]) == 2)
        self.assertEqual(({link["site"] for link in both["links"]}, both["sqft"]), ({"Domu", "Zumper"}, 700))
        self.assertNotIn("Pat", str(homes))

    def test_a_home_only_on_a_site_with_old_ads_is_counted_apart(self) -> None:
        rows = [row(1, "domu-chicago-il"), row(2, "affordablehousing-chicago-il"), row(3, "affordablehousing-chicago-il", unit="9", address="40 Elm St #9, Chicago, IL 60601")]
        homes, summary = wholecity.snapshot(rows, "Chicago, IL", SQUARE)
        self.assertEqual((len(homes), summary["unique"], summary["maybe_old"], summary["by_site"]["AffordableHousing.com"]), (2, 1, 1, {"homes": 2, "only_here": 1}))

    def test_the_command_leaves_a_search_the_app_can_open(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, mock.patch.object(wholecity, "collect_city", lambda store, city: store.import_rows([row(1, "domu-chicago-il")]) and {}), \
                mock.patch.object(wholecity, "city_limits", lambda *_: SQUARE), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(main(["--workspace", folder, "city", "Chicago, IL"]), 0)
            seen = state(Store(Path(folder)))
            self.assertEqual((seen["config"]["city"], len(seen["listings"]), seen["listings"][0]["search"]["eligible"]), ("Chicago, IL", 1, True))
            self.assertEqual(main(["--workspace", folder, "city", "Austin, TX"]), 1)
        self.assertIn("1 different listings in Chicago, IL", said.getvalue())


if __name__ == "__main__":
    unittest.main()
