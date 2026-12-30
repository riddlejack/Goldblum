"""One web page of apartments to send to roommates. Works as a file, on any host, and as a Claude artifact."""

from __future__ import annotations

import base64
import json
from datetime import date, datetime
from html import escape
from importlib.resources import files
from typing import Any
from urllib.parse import quote_plus

from .picks import code_of
from .ranking import limit_band, score_all, shown_minutes
from .search import APPROXIMATE, LISTING_FLAGS, listing_flags, move_in


def _currency_symbol(code: str) -> str:
    return {"USD": "$", "CAD": "C$", "AUD": "A$", "GBP": "£", "EUR": "€", "JPY": "¥"}.get(code.upper(), f"{code.upper()} ")


def _web(name: str) -> bytes:
    return files("housing").joinpath("web", name).read_bytes()


def _link(url: Any, text: str) -> str:
    """A link to an ad, or only its words when the address is not an ordinary web address."""
    if not str(url or "").startswith(("https://", "http://")):
        return escape(text)
    return f'<a href="{escape(str(url))}" target="_blank" rel="noopener noreferrer">{escape(text)}</a>'


def _commute(commute: dict[str, Any] | None, labels: dict[str, str], approximate: str | None = None) -> str:
    trips, bad = [], []
    for person in (commute or {}).get("people") or []:
        name = labels.get(str(person.get("person_id")), "Someone")
        worst, limit = person.get("worst_leg_minutes"), person.get("max_minutes")
        if not isinstance(worst, (int, float)):
            trips.append(f'<span data-band="over">{escape(name)} no trip</span>' if person.get("status") == "no_trip" else f"<span>{escape(name)} not timed</span>")
            continue
        band = limit_band(worst, limit) or "under"
        limit_words = f", limit {limit:g}" if band != "under" else ""
        trips.append(f'<span data-band="{band}">{escape(name)} {"about " if approximate or person.get("rough") else ""}<b>{shown_minutes(worst, limit)} min</b>{limit_words}</span>')
        slow = person.get("bad_day_leg_minutes")
        if slow is not None and limit is not None and worst <= limit < round(slow):  # a trip that only sometimes breaks the limit
            bad.append(f"{escape(name)} {round(slow)}")
    if not trips:
        return ""
    return f'<p class="trips">{"".join(trips)}</p>' + (f'<p class="warn">On a bad day: {", ".join(bad)} min</p>' if bad else "")


def _over(item: dict[str, Any], row: dict[str, Any], search: dict[str, Any], residents: int, money) -> list[str]:
    """Each limit this apartment breaks, in words. A commute past its limit is already said beside its minutes."""
    said = []
    for field in item["excluded"]:
        if field == "rent":
            cost, most = item["effective_monthly_cost"], search.get("max_rent")
            over = most is not None and cost > most
            gap = abs(cost - (most if over else search["min_rent"])) / residents
            said.append(f"{money(max(1, gap))}{' each' if residents > 1 else ''} {'over the rent limit' if over else 'under the lowest rent asked for'}")
        elif field in ("bedrooms", "bathrooms"):
            said.append(f"{row[field]:g} {'bed' if field == 'bedrooms' else 'bath'}, {search['min_' + field]:g} asked for")
        elif field == "sqft":
            said.append(f"{search['min_sqft'] - row['sqft']:,.0f} sq ft smaller than asked for")
        elif field == "available_date":
            free = date.fromisoformat(move_in(row))
            said.append(f"Not free until {free:%B} {free.day}")
        elif field in ("pets", "parking", "income_restricted"):
            said.append({"pets": "No pets", "parking": "No parking", "income_restricted": "Has income limits"}[field])
    return said


def render_share_html(
    listings: list[dict[str, Any]],
    config: dict[str, Any],
    commute_rankings: list[dict[str, Any]] | None = None,
    *,
    picks: dict[str, list[str]] | None = None,
    include_notes: bool = False,
    include_names: bool = False,
    max_items: int = 25,
) -> str:
    """Saved apartments first, then the best of the rest. Workplaces are never included; names and notes only when asked."""
    symbol = _currency_symbol(str(config.get("currency") or "USD"))
    money = lambda amount: "Rent not listed" if amount is None else f"{symbol}{round(amount):,}"  # noqa: E731
    city = str(config.get("city") or "Apartment search").split(" (")[0]
    people = config.get("people") or []
    labels = {str(p.get("id")): str(p.get("name") or p.get("id")) if include_names else f"Person {n}" for n, p in enumerate(people, 1)}
    safe = {**config, "people": [
        {**p, "name": labels[str(p.get("id"))], "destinations": [{**d, "name": f"Destination {n}"} for n, d in enumerate(p.get("destinations") or [], 1)]}
        for p in people
    ]}
    scored = score_all(listings, safe, commute_rankings, one_per_home=True)
    by_id = {str(row["id"]): row for row in listings}
    commutes = {str(r["listing_id"]): r for r in commute_rankings or [] if isinstance(r, dict)}
    sites = {s.get("id"): s.get("name") for s in config.get("sources") or []}

    def stage_of(item) -> str:
        return str((by_id[item["listing_id"]].get("pipeline") or {}).get("stage") or "found")

    def is_saved(item) -> bool:
        rows = [by_id[str(ident)] for ident in (item["listing_id"], *(copy["listing_id"] for copy in item["also_on"]))]
        if stage_of(item) in ("dropped", "rejected") or (rows[0].get("annotation") or {}).get("status") == "rejected":
            return False
        return any((row.get("annotation") or {}).get("status") == "shortlist"
                   or ((row.get("pipeline") or {}).get("stage") or "found") not in ("found", "dropped", "rejected") for row in rows)

    likes: dict[str, list[str]] = {}
    for name, ids in (picks or {}).items():
        for listing_id in ids:
            likes.setdefault(str(listing_id), []).append(name)
    liked_by = lambda item: list(dict.fromkeys(  # noqa: E731
        name for listing_id in [item["listing_id"], *(copy["listing_id"] for copy in item["also_on"])] for name in likes.get(str(listing_id), [])))

    # What you saved or someone picked stays on the page however far outside the limits it is, so nobody's choice vanishes.
    kept = lambda item: is_saved(item) or bool(liked_by(item))  # noqa: E731
    shown = [item for item in scored if item["tier"] != "ruled_out" or kept(item)]
    # Among the rest, the ones inside every limit come first. A near miss is still listed, and says what it misses.
    shown = sorted(shown, key=lambda item: (not is_saved(item), not liked_by(item), not item["eligible"]))[:max(max_items, sum(map(kept, scored)))]

    search = config.get("search") or {}
    residents = search.get("residents") or len(people) or 1
    cards, given, notes_shown = [], {}, False
    for item in shown:
        row = by_id[item["listing_id"]]
        code = code_of(item["listing_id"])
        given[code] = liked_by(item)
        name, _, hood = str(row.get("title") or row.get("address") or "Untitled listing").partition(" · ")
        address = str(row.get("address") or "")
        where = _link(f"https://www.google.com/maps/search/?api=1&query={quote_plus(address)}", address) if address else "Address not listed"
        size = lambda key, words, none: none if row.get(key) is None else f"{row[key]:,g} {words}"  # noqa: E731
        facts = " · ".join((size("bedrooms", "bed", "Beds not listed"), size("bathrooms", "bath", "baths not listed"), size("sqft", "sq ft", "size not listed")))
        stage = stage_of(item).replace("_", " ")
        standing = "" if not is_saved(item) else "Saved" if stage in ("found", "verified") else stage.capitalize()
        tour = (row.get("pipeline") or {}).get("tour_time")
        if tour and standing:
            standing += f", {tour}"
        over = _over(item, row, search, residents, money)
        if (row.get("pipeline") or {}).get("live_status") == "unavailable":
            over.insert(0, "The listing is gone")
        extra = []
        elsewhere = [copy for copy in item["also_on"] if copy["source"] != row.get("source")]
        if elsewhere:
            copies = []
            for copy in elsewhere:
                rent = copy["rent"] if copy["rent"] is not None else copy["effective_monthly_cost"]
                label = str(sites.get(copy["source"]) or copy["source"] or "another site") + (f" {money(rent)}" if rent is not None else "")
                copies.append(_link(copy["url"], label))
            extra.append(f'<p class="meta">Also on {", ".join(copies)}</p>')
        if item["approximate"]:
            extra.append(f'<p class="meta">{escape(APPROXIMATE[item["approximate"]])}</p>')
        unsaid = [{"bathrooms": "baths", "pets": "pet policy", "sqft": "size", "available_date": "move-in date"}.get(f, f)
                  for f in item["needs_check"] if f not in ("commute", "income_restricted", "short_stay", "per_bed")]
        doubts = [LISTING_FLAGS[tag] for tag in listing_flags(row)] + (["Doesn’t give the " + " or ".join(unsaid)] if unsaid else [])
        if doubts:
            extra.append(f'<p class="warn">{escape(". ".join(doubts))}</p>')
        if item["price_flag"]:
            extra.append(f'<p class="warn">{escape(item["price_flag"]["note"])}</p>')
        note = (row.get("annotation") or {}).get("note")
        if include_notes and note:
            notes_shown = True
            extra.append(f'<p class="meta">Note: {escape(str(note))}</p>')
        each, total = item["cost_per_person"], item["effective_monthly_cost"]
        split = f"<b>{money(each)}</b> each" if each is not None and residents > 1 else f"<b>{money(total)}</b>" + ("" if total is None else " a month")
        whole = f"<span>{money(total)} in all</span>" if each is not None and residents > 1 else ""
        cards.append(f"""
      <article class="card" data-code="{code}" data-name="{escape(name)}" data-price="{escape(money(each if residents > 1 else total))}">
        <div class="main">
          <h2>{escape(name)}{f' <span class="hood">{escape(hood)}</span>' if hood else ""}{f' <span class="standing">{escape(standing)}</span>' if standing else ""}</h2>
          <p class="where">{where}</p>
          <p class="facts">{facts}{" · " + _link(row.get("url"), "Photos and the listing" if row.get("photo_url") else "Open the listing") if row.get("url") else ""}</p>
          {f'<p class="over">{escape(". ".join(over))}</p>' if over else ""}
          {_commute(commutes.get(item["listing_id"]), labels, item["approximate"])}
          {"".join(extra)}
          <p class="fans">{escape("Liked by " + ", ".join(given[code])) if given[code] else ""}</p>
        </div>
        <div class="side">
          <p class="price">{split}{whole}</p>
          <button class="like" type="button" aria-pressed="false" hidden>Like</button>
        </div>
      </article>""")

    left_out = "Where everyone works is left out" + ("." if notes_shown else ", and so are private notes.")
    missed = sum(not item["eligible"] for item in shown)
    marked = f" {missed} {'misses' if missed == 1 else 'miss'} a limit, marked in red." if missed else ""
    now = datetime.now()  # the sender's own day, not UTC's
    data = json.dumps({"city": city, "likes": given}, ensure_ascii=False).replace("<", "\\u003c")
    font = base64.b64encode(_web("fonts/SchibstedGrotesk.woff2")).decode()
    count = f"{len(shown)} {'apartment' if len(shown) == 1 else 'apartments'}"
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex">
  <title>{escape(city)} apartments</title>
  <style>
@font-face {{ font-family: "Schibsted Grotesk"; src: url(data:font/woff2;base64,{font}) format("woff2"); font-weight: 400 900; font-display: swap; }}
{_web("share.css").decode()}
  </style>
</head>
<body>
  <header class="mast"><div><span class="mark"><i></i>Goldblum</span><span>Updated {now:%B} {now.day}</span></div></header>
  <main>
    <h1>{escape(city)} apartments</h1>
    <p class="sub">{count}, saved ones first.{marked} Minutes are each person’s longest commute. {left_out}</p>
    <div class="show" id="show" role="group" aria-label="Which apartments to show" hidden>
      <button type="button" data-show="all" aria-pressed="true">All</button><button type="button" data-show="liked" aria-pressed="false">Liked</button>
    </div>
    <div class="list">{"".join(cards) or '<p class="empty">Nothing on this list yet.</p>'}
    </div>
    <p class="empty" id="none-liked" hidden>Nobody has liked one yet.</p>
    <p class="end">Rents and dates come from the listings and change, so check the listing before you count on them.</p>
  </main>
  <div class="bar" id="bar" hidden><div>
    <label>Your name <input id="name" maxlength="40" autocomplete="given-name"></label>
    <p id="say" role="status"></p>
    <button id="copy" type="button">Copy my picks</button>
    <textarea id="text" rows="4" readonly aria-label="Your picks" hidden></textarea>
  </div></div>
  <script type="application/json" id="data">{data}</script>
  <script>
{_web("share.js").decode()}
  </script>
</body>
</html>
"""


__all__ = ["render_share_html"]
