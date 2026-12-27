import csv
import io
import pytest
from housing.search import approximate, assess, might_fit, summarize, validate_search
from housing.store import Store, duplicate_groups, export_csv, validate_listing


def test_unknown_size_is_pending_but_known_mismatch_is_excluded():
    search = validate_search({"residents": 3, "budget_per_person": 1000, "min_bedrooms": 3, "min_sqft": 1200})
    assert search["max_rent"] == 3000
    row = {"rent": 2900, "bedrooms": 3, "sqft": None}
    assert assess(row, search) == {"eligible": True, "passes": False, "excluded": [], "needs_check": ["sqft"]}
    row["sqft"] = 900
    assert assess(row, search)["excluded"] == ["sqft"]
    with pytest.raises(ValueError):
        validate_search({"residents": 0})


def test_a_home_fits_only_when_the_ad_answers_every_limit():
    search = {"max_rent": 3000, "min_bedrooms": 3, "move_in_date": "2027-02-01"}
    row = {"id": "a", "rent": 2900, "bedrooms": 3}
    assert assess(row, search)["passes"]  # Few result pages give a date, so a missing one is only pointed out.
    doubtful = [{**row, "rent": None}, {**row, "bedrooms": None}, {**row, "amenities": ["Waiting list"]}, {**row, "amenities": ["Income-restricted"]}]
    for other in doubtful:
        verdict = assess(other, search)
        assert verdict["eligible"] and not verdict["passes"] and might_fit(verdict)
        assert not might_fit(assess(other, search, {"complete": False}))  # Not timed yet comes first.
    assert assess(doubtful[2], {**search, "income_restricted": "include"})["passes"]
    counts = summarize([row, *doubtful], search)
    assert (counts["matching"], counts["to_check"], counts["untimed"]) == (1, 4, 0)


def test_a_pin_without_a_street_is_approximate():
    pin = {"lat": 30.3, "lon": -97.7}
    assert approximate({**pin, "address": "Austin, TX"}) and approximate({**pin, "address": None})
    assert not approximate({**pin, "address": "1200 Invented Ln, Austin, TX"}) and not approximate({"lat": None, "address": "Austin, TX"})


def test_extended_facts_csv_roundtrip():
    row = validate_listing({"id": "a", "sqft": 1400, "pets": False, "parking": True,
                            "amenities": ["Laundry", "Balcony"], "monthly_fees": 45})
    parsed = validate_listing(next(csv.DictReader(io.StringIO(export_csv([row])))))
    for field in ("sqft", "pets", "parking", "amenities", "monthly_fees"):
        assert parsed[field] == row[field]


def test_refresh_changes_and_private_notes_survive(tmp_path):
    store = Store(tmp_path)
    row = {"id": "a", "rent": 2500, "observed_at": "2026-07-01T00:00:00Z"}
    store.import_rows([row])
    store.annotate("import:a", "shortlist", "Private tour notes")
    store.import_rows([{**row, "rent": 2400, "observed_at": "2026-07-02T00:00:00Z"}])
    current = store.review_listings()[0]
    assert current["annotation"]["status"] == "shortlist"
    assert current["change"]["kind"] == "changed"
    assert current["change"]["previous_rent"] == 2500
    assert "Private tour notes" not in export_csv(store.listings())
    store.import_rows([{**row, "rent": 2400, "observed_at": "2026-07-03T00:00:00Z"}])
    assert store.review_listings()[0]["change"]["kind"] == "unchanged"


def test_duplicate_suggestions_do_not_merge_other_units():
    a = {"id": "one:a", "grain": "unit", "address": "1 Example St", "unit": "2A"}
    rows = [a, {**a, "id": "two:b"}, {**a, "id": "three:c", "unit": "2B"},
            {**a, "id": "four:d", "unit": None}]
    assert duplicate_groups(rows) == [["one:a", "two:b"]]
