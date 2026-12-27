import json

import pytest

from housing import watch
from housing.config import default_config, save_config
from housing.store import Store


def home(ident, rent=1000, source="s", **extra):
    row = {"id": ident, "source": source, "title": "Invented flat", "address": f"{ident} Invented St", "url": f"https://homes.example/{ident}",
            "currency": "USD", "rent_each": rent, "rent_total": rent * 2, "bedrooms": 2, "bathrooms": 1, "score": 70, "over_limits": [],
            "unknown": [], "ruled_out": False, "also_on": [], "copy_of": None, "commutes": [{"name": "Alex", "minutes": 20, "mode": "bike", "cap": 30, "over": False}], **extra}
    row["passes"] = not row["over_limits"] and "commute" not in row["unknown"]
    row["untimed"] = not row["over_limits"] and not row["passes"]
    row["to_check"], row["approximate"] = False, False
    return row


@pytest.fixture
def round_of(tmp_path, monkeypatch):
    """Run one check against the given homes and return the messages that went out."""
    config = default_config("Austin, TX")
    config["sources"] = [{"id": s, "adapter": "json", "url": "https://x.example", "enabled": True, "permission_note": "test"} for s in ("s", "late")]
    save_config(tmp_path, config)
    store = Store(tmp_path)
    monkeypatch.setattr(watch.cli, "state", lambda store: {"config": config})

    def run(homes, ok=("s",), fail=False):
        posted = []

        def send(url, title, text, events):
            if fail:
                raise RuntimeError("webhook could not be reached")
            posted.append((title, text))

        monkeypatch.setattr(watch, "gather", lambda store, progress: {"problems": [], "sources_ok": set(ok)})
        monkeypatch.setattr(watch, "home_rows", lambda value: homes)
        monkeypatch.setattr(watch, "send", send)
        watch.check(store, "https://hook.example/secret", lambda line: None)
        return posted

    return run


def test_only_new_passing_homes_and_price_drops_are_sent_once(round_of):
    a, b = home("1"), home("2", over_limits=["rent"])
    assert round_of([a, b]) == []  # Silent baseline.
    untimed = home("4", commutes=[{"name": "Alex", "minutes": None, "mode": None, "cap": 30, "over": False}], unknown=["commute"])
    (title, text), = round_of([a, b, home("3"), untimed, home("5", over_limits=["commute"]), home("6", ruled_out=True)])
    assert title == "1 new home" and "$1,000 each" in text and "Alex 20 min bike" in text and "https://homes.example/3" in text
    assert round_of([a, b, home("3"), untimed]) == []
    (title, text), = round_of([home("1", 900), home("2", 800, over_limits=["commute"]), home("3"), home("4")])
    assert title == "1 new home and 1 price drop" and "$900 each (was $1,000)" in text and "4 Invented St" in text
    assert round_of([home("1", 900), home("3"), home("4")]) == []
    assert round_of([home("1", 1000), home("3"), home("4")]) == []
    assert round_of([home("1", 900), home("3"), home("4")]) == []  # Back to a price already reported.


def test_a_failed_message_is_tried_again_and_reposts_are_not(round_of):
    round_of([home("1")])
    fresh = [home("1", 900), home("2")]
    assert round_of(fresh, fail=True) == []
    assert len(round_of(fresh)) == 1
    repost = {**home("99"), "address": "2 Invented St"}
    assert round_of([*fresh, repost]) == []


def test_a_source_that_was_down_at_the_start_does_not_flood(round_of):
    assert round_of([], ok=()) == []  # Nothing answered: not a baseline.
    assert round_of([home("1")]) == []
    assert round_of([home("1"), home("2", source="late"), home("3", source="late")], ok=("s", "late")) == []
    assert len(round_of([home("1"), home("2", source="late"), home("4", source="late")], ok=("s", "late"))) == 1


def test_a_known_home_listed_on_a_second_site_is_not_new(round_of):
    round_of([home("1")])
    second = home("2", 950, also_on=[{"id": "1"}])
    assert round_of([second, home("1", copy_of="2")]) == []
    pair = [home("3", also_on=[{"id": "4"}]), home("4", copy_of="3")]
    assert round_of(pair, fail=True) == []
    assert len(round_of(pair)) == 1 and round_of(pair) == []


def test_rent_split_changes_are_not_price_drops(round_of):
    round_of([home("1")])
    assert round_of([{**home("1"), "rent_each": 667, "rent_total": 2000}]) == []


def test_each_service_gets_its_own_shape():
    event = {"kind": "new", "home": home("1", title="<@everyone>")}

    def shape(url):
        service, address = watch.notify_target(url)
        return watch.payload_for(service, address, "One", "a <b> & c", [event])

    assert shape("https://ntfy.sh/topic") == ("https://ntfy.sh/", {"topic": "topic", "title": "One", "message": "a <b> & c", "tags": ["house"], "click": "https://homes.example/1"})
    assert shape("ntfy://topic")[0] == "https://ntfy.sh/" and shape("ntfy://push.example/topic")[0] == "https://push.example/"
    assert shape("https://discord.com/api/webhooks/1/x")[1] == {"content": "**One**\na <b> & c", "allowed_mentions": {"parse": []}}
    assert shape("https://hooks.slack.com/services/x")[1] == {"text": "*One*\na &lt;b&gt; &amp; c"}
    url, body = shape("https://api.telegram.org/botTOKEN/sendMessage?chat_id=42")
    assert url == "https://api.telegram.org/botTOKEN/sendMessage" and body["chat_id"] == "42"
    generic = shape("https://mine.example/hook")[1]
    assert generic["homes"][0]["rent_each"] == 1000 and json.dumps(generic)
    for bad in ("ntfy.sh/topic", "https://ntfy.sh/", "https://api.telegram.org/botT/sendMessage"):
        with pytest.raises(ValueError):
            watch.notify_target(bad)


def test_long_news_is_split_and_errors_hide_the_address(monkeypatch):
    groups = watch.messages([{"kind": "new", "home": home(str(i))} for i in range(40)])
    assert len(groups) > 1 and sum(len(g[2]) for g in groups) == 40 and all(len(g[1]) <= 1900 for g in groups)
    with pytest.raises(RuntimeError) as failure:
        watch.send("http://127.0.0.1:9/secret", "t", "x")
    assert "secret" not in str(failure.value)


def test_intervals_are_polite_and_a_bad_round_does_not_end_the_watch(tmp_path, monkeypatch):
    assert watch.parse_interval("30m") == 1800 and watch.parse_interval("2h") == 7200 and watch.parse_interval("45") == 2700
    for bad in ("1m", "soon", "30d"):
        with pytest.raises(ValueError):
            watch.parse_interval(bad)
    save_config(tmp_path, default_config("Austin, TX"))
    rounds, naps, said = [], [], []

    def check(store, notify, say):
        rounds.append(1)
        if len(rounds) == 1:
            raise RuntimeError("wifi dropped")
        return {}

    def nap(seconds):
        naps.append(seconds)
        if len(naps) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(watch, "check", check)
    monkeypatch.setattr(watch, "_sleep", nap)
    with pytest.raises(KeyboardInterrupt):
        watch.watch(Store(tmp_path), "30m", None, say=said.append)
    assert len(rounds) == 2 and naps == [1800, 1800] and any("wifi dropped" in line for line in said)


def test_a_home_without_a_commute_time_is_not_old_news(round_of):
    waiting = dict(unknown=["commute"], commutes=[{"name": "Alex", "minutes": None, "mode": None, "cap": 30, "over": False, "status": "unknown"}])
    assert round_of([home("1"), home("2", **waiting)]) == []  # The first run, with the router half down.
    assert round_of([home("1"), home("2", **waiting), home("3", **waiting)]) == []
    (title, text), = round_of([home("1"), home("2"), home("3")])
    assert title == "2 new homes" and "2 Invented St" in text and "3 Invented St" in text
    assert round_of([home("1"), home("2"), home("3")]) == []


@pytest.mark.parametrize("address", [
    "https://hooks.slack.example/services/T0/B0/SECRET key", "https://hooks.slack.example/SECRET\u00e9", "https://hooks.slack.example/SECRET\nx", "https://[SECRET/x",
    "https://hooks.slack.example:SECRET/x",
])
def test_a_bad_address_is_refused_without_repeating_it(address):
    for call in (lambda: watch.notify_target(address), lambda: watch.send(address, "t", "x")):
        with pytest.raises(ValueError) as caught:
            call()
        assert "SECRET" not in str(caught.value) and caught.value.__cause__ is None


def test_any_http_failure_stays_generic(monkeypatch):
    class Broken:
        def open(self, *a, **k):
            raise watch.HTTPException("https://x.example/SECRET")

    monkeypatch.setattr(watch.request, "build_opener", lambda *a: Broken())
    with pytest.raises(RuntimeError) as caught:
        watch.send("https://x.example/SECRET", "t", "x")
    assert "SECRET" not in str(caught.value)
