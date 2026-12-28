"""What an advert's own words change about its facts: one room sold as a home, and prices that are not rents.

Collectors use this on new ads. ``tidy`` applies the same rules to homes saved by an earlier version.
"""

from __future__ import annotations

import re

ROOM_TAG = "Room in a shared home"
SHORT_STAY_TAG = "Furnished short stay"
BY_BED_TAG = "Price may be per bed"
INCOME_TAG = "Income-restricted"

# No home rents for less than this a month in any currency we search. Sites use 0 or 1 for "ask us".
LOWEST_RENT = 100


def join_notes(*parts: str | None) -> str | None:
    cleaned = [part.strip() for part in parts if isinstance(part, str) and part.strip()]
    return "; ".join(cleaned) or None


def tag(row: dict, name: str, note: str) -> None:
    """Record a fact the shortlist must warn about (see search.LISTING_FLAGS) and say it in the notes."""
    row["amenities"] = [*(row.get("amenities") or []), *([] if name in (row.get("amenities") or []) else [name])]
    row["notes"] = join_notes(note, row.get("notes"))


def unknown_rents(row: dict) -> None:
    """A price of 0, or one too low to be a month's rent, means the ad does not say."""
    for key in ("rent", "total_monthly_cost"):
        value = row.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < LOWEST_RENT and not row.get("synthetic"):
            row[key] = None
            note = f"The ad's price of {value:,g} is not a real rent, so the rent is unknown"
            if note not in (row.get("notes") or ""):
                row["notes"] = join_notes(note, row.get("notes"))


# "Game room", "bed room" and "room for two" describe a home, so they are blanked before looking for a room ad.
_HOME_ROOMS = re.compile(
    r"\b(?:bonus|breakfast|class|club|community|craft|dining|entertainment|exercise|family|fitness|flex|front|game|great|guest|gym|"
    r"laundry|living|media|mud|play|powder|reading|rec|recreation|storage|sun|theater|theatre|tv|utility|work|yoga)[- ]?rooms?\b"
    r"|\broom for (?:two|a|an|your|every|the)\b|\broom ?mate[- ](?:friendly|floor\w*|layout\w*|style)"
    r"|\b(?:\d+|one|two|three|four|five|six)[- ]rooms?\s+(?:apartment|apt|flat|unit|home|house|condo|duplex|suite)\b", re.I)
_ROOM = r"(?:bed)?rooms?"
_MATE = r"(?:room ?m?ates?|roomies?|house ?mates?|flat ?mates?)"
_HOME = r"(?:house|home|apartment|apt|flat|condo|townhouse|townhome|place)"
# Words that only ever sell one room, whatever size of home the title goes on to describe.
_ROOM_AD = re.compile(
    rf"\brooms?\s+(?:for|to|4)\s+(?:rent|lease|let)\b|\brooms?\s+(?:is\s+|are\s+|now\s+)?(?:available|avail|open(?:ing)?)\b"
    rf"|\b(?:private|furnished|unfurnished|furn|cozy|sunny|single|upstairs|downstairs|affordable)\s+(?:private\s+)?rooms?\b"
    rf"|\bprivate\s+bedrooms?\s+(?:for|in|available|w/|with\s+(?:shared|private))|\bindividual\s+(?:private\s+)?bedroom\b"
    rf"|^unit private(?: at\b|$)"  # How Apartments.com names a private bedroom in a building let by the bed.
    rf"|^(?:\$\s?\d+\s+)?(?:a\s+)?bedroom\s+(?:is\s+)?(?:available|open|in|for)\b"
    rf"|\b(?:a|my|our|spare|extra|furnished|unfurnished)\s+bedroom\s+(?:is\s+)?(?:available|for\s+rent)\b"
    rf"|\b(?:master|primary)\s+bedroom\s+(?:(?:and|&|\+)\s+bath(?:room)?\s+)?(?:is\s+)?(?:available|for\s+rent)\b"
    rf"|\bsober\s+(?:living|home)\b|\brecovery\s+home\b|\b(?:rooming|boarding)\s+house\b|\bcuarto\b"
    rf"|\bshar(?:e|ed|ing)\s+(?:(?:the|all|our|my|in)\s+)*(?:living\s+)?(?:expenses?|rent|bills|costs?)\b"
    rf"|\bshared\s+housing\b|\b{_HOME}\s+to\s+share\b"
    rf"|\b(?:house|home|flat|apartment)[\s-]?shar(?:e|ing)\b"
    rf"|\b(?:fe)?male\s+(?:\w+\s+)?{_MATE}\b"
    rf"|\broom\s+(?:in|near)\s+(?:a|an|my|our|the|shared|north|south|east|west|n\.?|s\.?|e\.?|w\.?|\d+)\b"
    rf"|\b(?:per|by\s+the)\s+(?:{_ROOM}|bed|person)\b|\$\s?[\d,]+\s*(?:/|an?\s|each\s)\s*(?:{_ROOM}|bed|person)\b|/\s?rooms?\b"
    rf"|\b{_MATE}\s+(?:wanted|needed)\b|\b(?:need|needs|seeks?|seeking|wanted|looking)\s+(?:for\s+)?(?:an?\s+)?(?:\w+\s+){{0,2}}{_MATE}\b"
    rf"|\broom\s+(?:w/|with)\s*(?:\w+\s+){{0,3}}bed\b"
    rf"|\bshared\s+(?:{_HOME}|living|room|bedroom)\b|\bco-?living\b|\broom\s?share\b", re.I)
# Words a whole home uses too, so they count only when the title does not offer two bedrooms or more.
_MAYBE_ROOM = re.compile(
    rf"\b(?:available|renting|rent|rents|lease|sublet)\s+(?:out\s+)?(?:a\s+|an\s+|my\s+|one\s+|1\s+)?(?:[a-z]+\s+)?room\b"
    rf"|\bshared\s+bath(?:room)?\b|^\W*(?:roomm?ate|housemate|flatmate)\b|\bindividual\s+leases?\b"
    rf"|\bsplit(?:ting)?\s+(?:the\s+)?(?:expenses?|rent|bills)\b", re.I)
_SEVERAL_BEDS = re.compile(
    r"\b(?:[2-9]|two|three|four|five|six)[\s-]*(?:bd|bds|br|brs|bdr|bdrm|bdrms|bed|beds|bed[\s-]?rooms?)\b|\b[2-9]\s?[x/]\s?[1-9](?:\.5)?\b", re.I)


def is_room_ad(text: str | None) -> bool:
    """Whether an ad's title offers one room in a shared home rather than the home itself."""
    plain = re.sub(r"\bbed\s+(rooms?)\b", r"bed\1", str(text or ""), flags=re.I)
    words = _HOME_ROOMS.sub(" ", plain)
    return bool(_ROOM_AD.search(words) or _MAYBE_ROOM.search(words) and not _SEVERAL_BEDS.search(words))


_ROOM_NOTE = "The ad is for one room, not the whole home"
_SAVED_ROOM_NOTE = re.compile(re.escape(_ROOM_NOTE) + r"(?:; it asks ([\d,]+(?:\.\d+)?(?:e\+?\d+)?) a month for the room)?(?:; |$)")


def _tag_room(row: dict) -> None:
    """One room's price must not stand as the rent of the whole home."""
    price = next((row[key] for key in ("rent", "total_monthly_cost") if row.get(key) is not None), None)
    row["rent"] = None
    if "total_monthly_cost" in row:
        row["total_monthly_cost"] = None
    tag(row, ROOM_TAG, _ROOM_NOTE + (f"; it asks {round(price):,} a month for the room" if price else ""))


def mark_room_ad(row: dict) -> None:
    if is_room_ad(row.get("title")):
        _tag_room(row)


def room_price(row: dict) -> float | None:
    """What a room ad asks for its room, from the note that mark_room_ad left."""
    found = _SAVED_ROOM_NOTE.search(row.get("notes") or "")
    return float(found.group(1).replace(",", "")) if found and found.group(1) else None


# Blueground, which lets furnished homes by the month, numbers them like "#CHI-1234" and advertises the price of one length of stay.
_SHORT_STAY = re.compile(r"\bblueground\b|#\s?[A-Z]{3}-\d{2,}\b|(?<!no )\bshort[- ](?:term|stay)\s+(?:furnished\s+)?(?:rental|sublet|stay|let)\b|\bcorporate\s+(?:housing|rental)\b", re.I)
# Chicago's Affordable Requirements Ordinance: managers put it in the number of the homes it covers, as in "609-ARO".
_ARO = re.compile(r"\bARO\b")


def mark_terms(row: dict) -> None:
    """Tag a home whose advertised price only holds for a short stay, or only for renters under an income limit."""
    words, tags = " ".join(str(row.get(key) or "") for key in ("title", "address", "unit")), row.get("amenities") or []
    if SHORT_STAY_TAG not in tags and _SHORT_STAY.search(words):
        tag(row, SHORT_STAY_TAG, "The ad is for a furnished short stay")
    if INCOME_TAG not in tags and _ARO.search(words):
        tag(row, INCOME_TAG, "The unit number says ARO, Chicago's income-limited homes")


def same_pin(a: dict, b: dict) -> bool:
    """Exactly one spot on the map, give or take a metre of rounding."""
    return a.get("lat") is not None and b.get("lat") is not None and abs(a["lat"] - b["lat"]) < 2e-5 and abs(a["lon"] - b["lon"]) < 2e-5


def _words(title: str | None) -> set[str]:
    return set(re.findall(r"[^\W_]+", str(title or "").casefold()))


def near_rent(a: float | None, b: float | None, titles: tuple[str | None, str | None] = (None, None)) -> bool:
    """Whether two ads at one pin ask the same rent: equal, or within 5% when half their title's words are shared.

    Craigslist puts ads without an address on one pin for the whole area, so a similar rent alone does not make two
    differently worded ads the same home.
    """
    if not a or not b:
        return False
    gap, (one, two) = abs(a - b) / max(a, b), map(_words, titles)
    return gap <= 0.002 or (gap <= 0.05 and bool(one) and len(one & two) * 2 >= len(one | two))


def tidy(rows: list[dict]) -> list[dict]:
    """Read saved homes with today's rules, so an update also corrects what an older version stored.

    A landlord often posts one room many times, and only some of the titles say it is a room. An ad on the same
    site, at the same pin, with the same bedrooms and the same price as an admitted room is that room again.
    """
    rooms: dict[tuple, list[tuple[dict, float]]] = {}
    plain = []
    for row in rows:
        if row.get("synthetic"):
            continue
        unknown_rents(row)
        mark_terms(row)
        if not row.get("parser_version") or row["parser_version"].startswith("json"):
            continue
        noted = _SAVED_ROOM_NOTE.search(row.get("notes") or "")
        if noted and not is_room_ad(row.get("title")):  # Tagged by an older, broader rule.
            row["rent"] = room_price(row)
            row["notes"] = join_notes(_SAVED_ROOM_NOTE.sub("", row["notes"], count=1))
            row["amenities"] = [name for name in row.get("amenities") or [] if name != ROOM_TAG]
        elif not noted:
            mark_room_ad(row)
        price = room_price(row)
        if price is not None:
            rooms.setdefault((row.get("source"), row.get("bedrooms")), []).append((row, price))
        elif ROOM_TAG not in (row.get("amenities") or []):
            plain.append(row)
    for row in plain:
        asked = row.get("total_monthly_cost") if row.get("rent") is None else row["rent"]
        if any(same_pin(row, room) and near_rent(asked, price, (row.get("title"), room.get("title"))) for room, price in rooms.get((row.get("source"), row.get("bedrooms")), [])):
            _tag_room(row)
    return rows


__all__ = ["BY_BED_TAG", "INCOME_TAG", "LOWEST_RENT", "ROOM_TAG", "SHORT_STAY_TAG", "is_room_ad", "join_notes", "mark_room_ad", "mark_terms", "near_rent", "room_price", "same_pin", "tag", "tidy", "unknown_rents"]
