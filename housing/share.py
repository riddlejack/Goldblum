"""Generate a privacy-safe, self-contained HTML shortlist for sharing with roommates."""

from __future__ import annotations

import base64
import math
from datetime import datetime, timezone
from html import escape
from importlib.resources import files
from typing import Any

from .ranking import limit_band, score_all


def _currency_symbol(code: str) -> str:
    return {"USD": "$", "CAD": "C$", "AUD": "A$", "GBP": "£", "EUR": "€", "JPY": "¥"}.get(code.upper(), f"{code.upper()} ")


def _fmt_money(amount: float | None, currency: str) -> str:
    if amount is None:
        return "Unknown"
    return f"{_currency_symbol(currency)}{round(amount):,}"


def _font_faces() -> str:
    """Embed the UI's sans so the single-file page looks like Goldblum offline; system fallbacks otherwise."""
    try:
        data = base64.b64encode(files("housing").joinpath("web", "fonts", "SchibstedGrotesk.woff2").read_bytes()).decode()
    except (OSError, FileNotFoundError):
        return ""
    return (
        f"@font-face {{ font-family:'Schibsted Grotesk'; src:url(data:font/woff2;base64,{data}) format('woff2'); "
        "font-weight:400 900; font-style:normal; font-display:swap; }"
    )


def _pct(value: float, scale: float) -> str:
    return f"{max(0.0, min(100.0, value / scale * 100)):.1f}%"


def _meter(value: float | None, limit: float | None, scale: float, band: str | None) -> str:
    """A bar against a dark limit tick, grey under the limit, amber within 10% of it, red past it: the local UI's mark."""
    parts = []
    if value is not None:
        parts.append(f'<span class="fill" style="width:{_pct(value, scale)}"></span>')
    if limit is not None:
        parts.append(f'<span class="cap" style="left:{_pct(limit, scale)}"></span>')
    return f'<span class="meter" data-band="{band or "under"}">{"".join(parts)}</span>'


def render_share_html(
    listings: list[dict[str, Any]],
    config: dict[str, Any],
    commute_rankings: list[dict[str, Any]] | None = None,
    *,
    include_notes: bool = False,
    include_destinations: bool = False,
    max_items: int = 25,
) -> str:
    """Build a standalone HTML shortlist with private coordinates, destinations, and notes stripped by default."""
    currency = str(config.get("currency") or "USD").upper()
    city_full = str(config.get("city") or "Apartment search")
    city = city_full.split(" (")[0]
    people = config.get("people") or []
    person_labels = {
        str(p.get("id")): f"Person {idx + 1}" if not include_destinations else str(p.get("name") or p.get("id"))
        for idx, p in enumerate(people)
    }
    safe_config = dict(config)
    if not include_destinations:
        safe_config["people"] = [
            {
                **p,
                "name": person_labels[str(p.get("id"))],
                "destinations": [{**d, "name": f"Destination {j + 1}"} for j, d in enumerate(p.get("destinations") or [])],
            }
            for p in people
        ]
    scored = score_all(listings, safe_config, commute_rankings, one_per_home=True)
    by_id = {str(row["id"]): row for row in listings}
    commute_by_id = {str(r["listing_id"]): r for r in (commute_rankings or []) if isinstance(r, dict)}
    shown = [item for item in scored if item["tier"] != "ruled_out"][:max_items]
    now = datetime.now(timezone.utc)
    generated = f"{now:%B} {now.day}, {now.year}"

    search = config.get("search") or {}
    residents = search.get("residents") or len(people) or 1
    budget_each = search.get("budget_per_person")
    if budget_each is None and search.get("max_rent"):
        budget_each = search["max_rent"] / residents
    worst_seen = [
        p.get("worst_leg_minutes")
        for item in shown
        for p in (commute_by_id.get(item["listing_id"]) or {}).get("people") or []
        if isinstance(p.get("worst_leg_minutes"), (int, float))
    ]
    scale = max(60.0, math.ceil(max(worst_seen, default=0) / 10) * 10)

    source_names = {s.get("id"): s.get("name") for s in config.get("sources") or []}
    cards_html: list[str] = []
    notes_shown = False
    for item in shown:
        row = by_id.get(item["listing_id"], {})
        pipe = row.get("pipeline") or {}
        commute = commute_by_id.get(item["listing_id"])
        full_title = str(row.get("title") or row.get("address") or "Untitled listing")
        name, _, hood = full_title.partition(" · ")
        addr = escape(str(row.get("address") or "Address not listed"))
        tier = str(item["tier"])
        tier_label = tier.replace("_", " ").capitalize()
        stage_label = str(pipe.get("stage") or "found").replace("_", " ")
        tier_label = {"contact_now": "Contact now", "strong_next": "Strong next", "watch": "Watch", "ruled_out": "Ruled out"}.get(tier, tier_label)
        eff = _fmt_money(item["effective_monthly_cost"], currency)
        per_p = _fmt_money(item["cost_per_person"], currency)
        beds = f"{row['bedrooms']:g} bd" if row.get("bedrooms") is not None else "Beds unknown"
        baths = f"{row['bathrooms']:g} ba" if row.get("bathrooms") is not None else "baths unknown"
        sqft = f"{round(row['sqft']):,} sq ft" if row.get("sqft") is not None else "sq ft unknown"

        commute_html = ""
        if commute and commute.get("people"):
            lines = []
            for p_res in commute["people"]:
                label = escape(person_labels.get(str(p_res.get("person_id")), "Person"))
                worst = p_res.get("worst_leg_minutes")
                cap = p_res.get("max_minutes")
                mode = escape(str(p_res.get("best_mode") or ""))
                known = isinstance(worst, (int, float))
                band = limit_band(worst, cap) if known else None
                if band == "over":
                    note = f"{round(worst - cap)} min over"
                elif band == "tight":
                    spare = round(cap - worst)
                    note = "at the cap" if spare <= 0 else f"{spare} min spare"
                else:
                    note = mode if known else "no trip found" if p_res.get("status") == "no_trip" else "not timed"
                lines.append(
                    f'<div class="leg" data-band="{band or "none"}"><span class="who">{label}</span>'
                    f'{_meter(worst if known else None, cap, scale, band)}'
                    f'<span class="min">{f"{round(worst)} min" if known else "—"}</span><span class="note">{escape(note)}</span></div>'
                )
            commute_html = f'<div class="legs">{"".join(lines)}</div>'

        rent_html = ""
        cpp = item["cost_per_person"]
        if cpp is not None and budget_each:
            band = limit_band(cpp, budget_each)
            diff = round(budget_each - cpp)
            note = f"{_fmt_money(diff, currency)} under budget" if diff > 0 else "right at budget" if diff == 0 else f"{_fmt_money(-diff, currency)} over budget"
            rent_html = (
                f'<div class="rent" data-band="{band}">{_meter(cpp, budget_each, max(budget_each * 1.25, cpp * 1.04), band)}'
                f'<span class="rent-note">{note}</span></div>'
            )

        reasons_html = f'<p class="why">{" · ".join(escape(r) for r in item["reasons"])}</p>' if item["reasons"] else ""
        warnings = [w for w in item["warnings"] if not (item["price_flag"] and w.startswith("Check this price"))]
        warnings_html = f'<p class="warn">{" · ".join(escape(w) for w in warnings)}</p>' if warnings else ""
        link_html = (
            f'<a class="open" href="{escape(row["url"])}" target="_blank" rel="noopener noreferrer">Open the listing</a>'
            if row.get("url")
            else ""
        )
        also_html = ""
        elsewhere = [copy for copy in item["also_on"] if copy["source"] != row.get("source")]
        reposts = len(item["also_on"]) - len(elsewhere)
        if elsewhere:
            copies = []
            for copy in elsewhere:
                rent = copy["rent"] if copy["rent"] is not None else copy["effective_monthly_cost"]
                text = escape(source_names.get(copy["source"]) or str(copy["source"] or "another site")) + (f" {_fmt_money(rent, currency)}" if rent is not None else "")
                copies.append(f'<a href="{escape(copy["url"])}" target="_blank" rel="noopener noreferrer">{text}</a>' if copy["url"] else text)
            also_html = f'<p class="also">Also on {", ".join(copies)}</p>'
        if reposts:
            also_html += f'<p class="also">Posted {reposts + 1} times on {escape(source_names.get(row.get("source")) or str(row.get("source") or "this site"))}</p>'
        flag_html = f'<p class="warn">{escape(item["price_flag"]["note"])}</p>' if item["price_flag"] else ""
        bad_days = [
            f'{escape(person_labels.get(str(p.get("person_id")), "Person"))} {round(p["bad_day_leg_minutes"])}'
            for p in (commute or {}).get("people") or []
            if p.get("bad_day_leg_minutes") is not None and p.get("worst_leg_minutes") is not None and round(p["bad_day_leg_minutes"]) > round(p["worst_leg_minutes"])
        ]
        if commute_html and bad_days:
            commute_html = commute_html.removesuffix("</div>") + f'<div class="bad">Bad day: {", ".join(bad_days)} min</div></div>'
        note_html = ""
        if include_notes and (row.get("annotation") or {}).get("note"):
            notes_shown = True
            note_html = f'<p class="note">Note: {escape(str(row["annotation"]["note"]))}</p>'
        tour = pipe.get("tour_time")
        stage = str(pipe.get("stage") or "found")
        if stage == "tour_booked" and tour:
            stage_words = f"tour booked for {escape(str(tour))}"
        else:
            stage_words = " · ".join(
                part for part in (stage_label if stage != "found" else "", f"tour {escape(str(tour))}" if tour else "") if part
            )

        cards_html.append(f"""
        <article class="row" data-tier="{escape(tier)}">
          <div class="rank"><span class="n">{item["rank"]}</span><span class="score" title="Score {item["score"]} of 100">{item["score"]}</span></div>
          <div class="main">
            <h2>{escape(name)}{f' <span class="hood">{escape(hood)}</span>' if hood else ""}</h2>
            <p class="addr">{addr}</p>{also_html}
            <p class="specs">{escape(beds)} · {escape(baths)} · {escape(sqft)}</p>
            {reasons_html}{flag_html}{warnings_html}{note_html}
          </div>
          {commute_html or '<div class="legs"></div>'}
          <div class="price-col">
            <div class="price">{per_p}<span class="mo"> each</span></div>
            <div class="total">{eff}/mo in all</div>
            {rent_html}
            {link_html}
          </div>
          <p class="status"><b>{escape(tier_label)}</b>{f" · {stage_words}" if stage_words else ""}</p>
        </article>""")

    left_out = ("Where everyone works is left out. Private notes on these homes are included." if notes_shown
                else "Where everyone works and any private notes are left out.")
    body = "".join(cards_html) if cards_html else '<p class="empty">No active listings in this shortlist yet.</p>'
    budget_line = f" · {_fmt_money(budget_each, currency)} each" if budget_each else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(city)} shortlist · Goldblum</title>
  <style>
    {_font_faces()}
    :root {{ --navy:#0f2e66; --bg:#ffffff; --ink:#151b24; --ink-2:#4f5660; --ink-3:#656c76; --rule:#e1e5ea; --rule-strong:#c5cbd3; --track:#e9ecf0; --under:#7b879b; --tight:#c88008; --over:#c0262d; --tight-text:#975d03; --over-text:#b32228; --link:#1d4a9e; --lamp:#e9993c; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; background:var(--bg); color:var(--ink); font:400 14px/1.5 "Schibsted Grotesk", ui-sans-serif, system-ui, -apple-system, "Helvetica Neue", sans-serif; -webkit-font-smoothing:antialiased; font-variant-numeric:tabular-nums; }}
    .band {{ background:var(--navy); color:#fff; }}
    .band-inner {{ max-width:1100px; margin:0 auto; padding:14px 24px; display:flex; align-items:center; justify-content:space-between; gap:16px; }}
    .mark {{ display:inline-flex; align-items:center; gap:9px; font-size:19px; font-weight:600; letter-spacing:-0.02em; }}
    .mark i {{ width:18px; height:18px; border-radius:50%; border:1.5px solid #fff; display:inline-grid; place-items:center; }}
    .mark i::after {{ content:""; width:7px; height:7px; border-radius:50%; background:var(--lamp); }}
    .band-date {{ color:rgba(255,255,255,0.72); font-size:13.5px; }}
    main {{ max-width:1100px; margin:0 auto; padding:36px 24px 56px; }}
    h1 {{ margin:0; font-size:28px; line-height:1.18; font-weight:600; letter-spacing:-0.022em; }}
    .sub {{ margin:10px 0 0; color:var(--ink-2); font-size:15px; }}
    .key {{ margin:4px 0 0; color:var(--ink-3); font-size:13.5px; }}
    .head-row, .row {{ display:grid; grid-template-columns:32px minmax(0,1fr) 340px 168px; column-gap:28px; }}
    .head-row {{ margin-top:32px; padding:0 0 8px; border-bottom:1px solid var(--rule-strong); color:var(--ink-3); font-size:12.5px; }}
    .head-row span:last-child {{ text-align:right; }}
    .row {{ padding:18px 0 14px; border-bottom:1px solid var(--rule); }}
    .rank {{ display:flex; flex-direction:column; }}
    .rank .n {{ font-size:17px; line-height:24px; font-weight:600; }}
    .rank .score {{ font-size:13px; line-height:18px; color:var(--ink-3); }}
    .main {{ min-width:0; }}
    h2 {{ display:flex; flex-wrap:wrap; align-items:baseline; gap:2px 10px; margin:0; font-size:17px; line-height:24px; font-weight:600; letter-spacing:-0.012em; }}
    .hood {{ font-size:14px; font-weight:400; letter-spacing:0; color:var(--ink-2); }}
    .addr {{ margin:2px 0 0; color:var(--ink-3); font-size:13px; }}
    .also {{ margin:2px 0 0; color:var(--ink-2); font-size:13px; }}
    .also a {{ color:var(--link); }}
    .bad {{ font-size:12.5px; color:var(--ink-3); }}
    .specs {{ margin:8px 0 0; font-size:14px; }}
    .why {{ margin:6px 0 0; font-size:13.5px; color:var(--ink-2); }}
    .warn {{ margin:4px 0 0; font-size:13.5px; color:var(--tight-text); }}
    .legs {{ display:flex; flex-direction:column; gap:6px; padding-top:2px; }}
    .leg {{ display:grid; grid-template-columns:62px minmax(0,1fr) 50px 80px; align-items:center; gap:10px; font-size:13.5px; }}
    .who {{ color:var(--ink-2); white-space:nowrap; }}
    .min {{ text-align:right; font-weight:600; white-space:nowrap; }}
    .note {{ color:var(--ink-3); font-size:12.5px; white-space:nowrap; }}
    .leg[data-band="tight"] .note {{ color:var(--tight-text); }}
    .leg[data-band="over"] .min, .leg[data-band="over"] .note {{ color:var(--over-text); }}
    .meter {{ position:relative; display:block; height:4px; border-radius:2px; background:var(--track); }}
    .meter .fill {{ position:absolute; left:0; top:0; bottom:0; border-radius:2px; background:var(--under); }}
    .meter[data-band="tight"] .fill {{ background:var(--tight); }}
    .meter[data-band="over"] .fill {{ background:var(--over); }}
    .meter .cap {{ position:absolute; top:-4px; bottom:-4px; width:2px; margin-left:-1px; background:var(--ink); }}
    .price-col {{ display:flex; flex-direction:column; align-items:flex-end; text-align:right; }}
    .price {{ font-size:20px; line-height:24px; font-weight:600; letter-spacing:-0.015em; white-space:nowrap; }}
    .mo {{ font-size:13.5px; font-weight:400; letter-spacing:0; color:var(--ink-2); }}
    .total {{ margin-top:2px; font-size:13px; color:var(--ink-3); }}
    .rent {{ display:flex; flex-direction:column; gap:5px; width:100%; margin-top:10px; }}
    .rent-note {{ font-size:13px; color:var(--ink-3); }}
    .rent[data-band="tight"] .rent-note {{ color:var(--tight-text); }}
    .rent[data-band="over"] .rent-note {{ color:var(--over-text); }}
    .open {{ display:inline-block; margin-top:8px; font-size:13.5px; color:var(--link); text-decoration:underline; text-decoration-color:rgba(29,74,158,0.35); text-underline-offset:0.22em; }}
    .status {{ grid-column:2 / -1; margin:12px 0 0; font-size:13.5px; color:var(--ink-2); }}
    .status b {{ color:var(--ink); font-weight:600; }}
    .row[data-tier="watch"] .status b {{ color:var(--ink-2); font-weight:400; }}
    p.note {{ margin:6px 0 0; font-size:13.5px; color:var(--ink-2); white-space:normal; }}
    .empty {{ color:var(--ink-2); padding:32px 0; }}
    footer {{ margin-top:28px; font-size:13px; color:var(--ink-3); }}
    ::selection {{ background:#cfdaf0; color:var(--ink); }}
    @media (max-width:900px) {{
      .head-row {{ display:none; }}
      .row {{ grid-template-columns:22px minmax(0,1fr); column-gap:10px; row-gap:14px; }}
      .rank .score {{ display:none; }}
      .legs, .price-col {{ grid-column:2; }}
      .price-col {{ align-items:flex-start; text-align:left; }}
      .rent {{ max-width:300px; }}
      .status {{ grid-column:2; margin-top:0; }}
      main {{ padding:24px 16px 48px; }} .band-inner {{ padding:14px 16px; }}
      h1 {{ font-size:24px; }}
    }}
  </style>
</head>
<body>
  <div class="band"><div class="band-inner"><div class="mark"><i></i>Goldblum</div><span class="band-date">Exported {generated}</span></div></div>
  <main>
    <header>
      <h1>{escape(city)} shortlist</h1>
      <p class="sub">{len(shown)} {"apartment" if len(shown) == 1 else "apartments"} still in the running{budget_line}. {left_out}</p>
      <p class="key">Each bar runs to that person’s commute cap, or to the budget each: the dark tick. Amber is within 10% of it, red is past it.</p>
    </header>
    <div class="head-row" aria-hidden="true"><span>Rank</span><span>Apartment</span><span>Worst commute against each cap</span><span>Rent each against budget</span></div>
    {body}
    <footer>Made on one roommate’s computer with Goldblum. Shared pages never include exact destinations.</footer>
  </main>
</body>
</html>
"""


__all__ = ["render_share_html"]
