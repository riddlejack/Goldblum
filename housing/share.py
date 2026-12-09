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
    """A bar in its band's colour against a dark limit tick, the same mark the local UI draws."""
    parts = []
    if limit is not None:
        parts.append(f'<span class="past" style="left:{_pct(limit, scale)}"></span>')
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
    scored = score_all(listings, safe_config, commute_rankings)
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

    cards_html: list[str] = []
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
                    note = mode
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

        reasons_html = "".join(f"<li>{escape(r)}</li>" for r in item["reasons"])
        warnings_html = "".join(f'<li class="warn">{escape(w)}</li>' for w in item["warnings"])
        link_html = (
            f'<a class="open" href="{escape(row["url"])}" target="_blank" rel="noopener noreferrer">Open listing</a>'
            if row.get("url")
            else ""
        )
        note_html = ""
        if include_notes and (row.get("annotation") or {}).get("note"):
            note_html = f'<p class="note">Note: {escape(str(row["annotation"]["note"]))}</p>'
        tour = pipe.get("tour_time")
        top = item["rank"] == 1

        cards_html.append(f"""
        <article class="row{" top" if top else ""}">
          <div class="rank"><span class="plate">{item["rank"]}</span><span class="score">{item["score"]}</span><span class="unit">score</span></div>
          <div class="main">
            <h2>{escape(name)}{f' <span class="hood">{escape(hood)}</span>' if hood else ""}</h2>
            <p class="addr">{addr}</p>
            <p class="specs">{escape(beds)} · {escape(baths)} · {escape(sqft)}</p>
            <ul class="notes">{reasons_html}{warnings_html}</ul>
            {note_html}
          </div>
          {commute_html or '<div class="legs"></div>'}
          <div class="price-col">
            <div class="price">{per_p}<span class="mo"> each</span></div>
            <div class="total">{eff}/mo total</div>
            {rent_html}
            {link_html}
          </div>
          <p class="status"><i class="dot dot-{escape(tier)}"></i>{escape(tier_label)}<span class="stage">{escape(stage_label.capitalize())}</span>{f'<span class="tour">Tour {escape(str(tour))}</span>' if tour else ""}</p>
        </article>""")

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
    :root {{ --band:#0f2e66; --bg:#eef1f6; --panel:#ffffff; --tint:#f6f8fa; --ink:#151b24; --ink-2:#555b65; --ink-3:#686e77; --rule:#dde2ea; --rule-soft:#ebeef3; --b50:#f2f7ff; --b100:#e5eeff; --b150:#d4e4ff; --b400:#6091e7; --b600:#265bb9; --b700:#19479a; --b800:#12387d; --under:#3870d4; --tight:#c88008; --over:#c0262d; --tight-text:#975d03; --over-text:#b32228; --over-past:#f8dcdc; --lamp:#e9993c; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; background:var(--bg); color:var(--ink); font:400 14px/1.5 "Schibsted Grotesk", ui-sans-serif, system-ui, -apple-system, "Helvetica Neue", sans-serif; -webkit-font-smoothing:antialiased; font-variant-numeric:tabular-nums; }}
    .band {{ background:var(--band); color:#fff; }}
    .band-inner {{ max-width:1040px; margin:0 auto; padding:14px 20px; display:flex; align-items:center; justify-content:space-between; gap:16px; }}
    .mark {{ display:inline-flex; align-items:center; gap:9px; font-size:19px; font-weight:650; letter-spacing:-0.02em; }}
    .mark i {{ width:18px; height:18px; border-radius:50%; border:1.5px solid #fff; display:inline-grid; place-items:center; }}
    .mark i::after {{ content:""; width:7px; height:7px; border-radius:50%; background:var(--lamp); }}
    .band-date {{ color:rgba(255,255,255,0.78); font-size:13px; }}
    main {{ max-width:1040px; margin:0 auto; padding:24px 20px 56px; }}
    header {{ margin-bottom:16px; padding:20px 22px; background:var(--panel); border:1px solid var(--rule); border-radius:14px; box-shadow:0 1px 2px rgba(15,46,102,0.06); }}
    h1 {{ margin:0 0 6px; font-size:28px; line-height:1.15; font-weight:650; letter-spacing:-0.024em; }}
    .sub {{ margin:0; color:var(--ink-2); font-size:14px; }}
    .key {{ display:flex; flex-wrap:wrap; gap:6px 16px; margin-top:12px; font-size:12.5px; color:var(--ink-2); }}
    .key span {{ display:inline-flex; align-items:center; gap:6px; }}
    .key i {{ width:14px; height:8px; border-radius:4px; display:inline-block; }}
    .row {{ position:relative; display:grid; grid-template-columns:52px minmax(0,1fr) 270px 170px; gap:8px 22px; margin-bottom:10px; padding:16px 20px 0; background:var(--panel); border:1px solid var(--rule); border-radius:12px; box-shadow:0 1px 2px rgba(15,46,102,0.06); overflow:hidden; }}
    .row.top::before {{ content:""; position:absolute; left:0; top:0; bottom:0; width:3px; background:var(--band); }}
    .rank {{ display:flex; flex-direction:column; align-items:center; }}
    .plate {{ display:inline-grid; place-items:center; width:32px; height:32px; border-radius:8px; background:var(--b50); box-shadow:inset 0 0 0 1px var(--b150); color:var(--b800); font-size:16px; font-weight:650; }}
    .top .plate {{ background:var(--band); color:#fff; box-shadow:none; }}
    .score {{ margin-top:8px; font-size:15px; font-weight:600; line-height:18px; }}
    .unit {{ font-size:12px; color:var(--ink-3); line-height:14px; }}
    .main {{ min-width:0; }}
    h2 {{ display:flex; flex-wrap:wrap; align-items:center; gap:4px 8px; margin:0; font-size:18px; line-height:24px; font-weight:600; letter-spacing:-0.014em; }}
    .hood {{ display:inline-flex; align-items:center; height:22px; padding:0 8px; border-radius:6px; background:var(--b50); box-shadow:inset 0 0 0 1px var(--b100); color:var(--b800); font-size:12.5px; font-weight:500; letter-spacing:0; }}
    .addr {{ margin:3px 0 0; color:var(--ink-3); font-size:12.5px; }}
    .specs {{ margin:8px 0 0; font-size:13.5px; }}
    .notes {{ margin:7px 0 0; padding:0; list-style:none; font-size:13px; color:var(--ink-2); display:flex; flex-wrap:wrap; gap:3px 14px; }}
    .notes li::before {{ content:"✓"; margin-right:5px; color:var(--under); font-weight:600; }}
    .notes li.warn {{ color:var(--tight-text); font-weight:500; }}
    .notes li.warn::before {{ content:"!"; color:var(--tight); }}
    .legs {{ display:flex; flex-direction:column; gap:7px; padding-top:3px; }}
    .leg {{ display:grid; grid-template-columns:62px minmax(0,1fr) 44px 74px; align-items:center; gap:8px; font-size:13px; }}
    .who {{ color:var(--ink-2); font-weight:500; white-space:nowrap; }}
    .min {{ text-align:right; font-weight:600; white-space:nowrap; }}
    .note {{ color:var(--ink-3); font-size:12.5px; white-space:nowrap; }}
    .leg[data-band="tight"] .note {{ color:var(--tight-text); font-weight:500; }}
    .leg[data-band="over"] .min, .leg[data-band="over"] .note {{ color:var(--over-text); font-weight:600; }}
    .meter {{ position:relative; display:block; height:8px; border-radius:4px; background:#ebeef3; }}
    .meter .past {{ position:absolute; top:0; right:0; bottom:0; border-radius:0 4px 4px 0; background:var(--over-past); opacity:0.7; }}
    .meter .fill {{ position:absolute; left:0; top:0; bottom:0; border-radius:4px; background:var(--under); }}
    .meter[data-band="tight"] .fill {{ background:var(--tight); }}
    .meter[data-band="over"] .fill {{ background:var(--over); }}
    .meter .cap {{ position:absolute; top:-3px; bottom:-3px; width:2px; margin-left:-1px; border-radius:1px; background:var(--ink); box-shadow:0 0 0 1px #fff; }}
    .price-col {{ display:flex; flex-direction:column; align-items:flex-end; text-align:right; }}
    .price {{ font-size:22px; line-height:26px; font-weight:650; letter-spacing:-0.02em; white-space:nowrap; }}
    .mo {{ font-size:13px; font-weight:500; letter-spacing:0; color:var(--ink-2); }}
    .total {{ font-size:13px; color:var(--ink-2); }}
    .rent {{ display:flex; flex-direction:column; gap:4px; width:100%; margin-top:9px; }}
    .rent .meter {{ height:6px; border-radius:3px; }}
    .rent-note {{ font-size:12.5px; font-weight:500; color:var(--b700); }}
    .rent[data-band="tight"] .rent-note {{ color:var(--tight-text); }}
    .rent[data-band="over"] .rent-note {{ color:var(--over-text); font-weight:600; }}
    .open {{ display:inline-block; margin-top:8px; font-size:13px; font-weight:500; color:var(--b600); text-decoration:underline; text-decoration-color:rgba(38,91,185,0.35); text-underline-offset:0.22em; }}
    .status {{ grid-column:1 / -1; display:flex; flex-wrap:wrap; align-items:center; gap:6px 12px; margin:6px -20px 0; padding:9px 20px 9px 94px; border-top:1px solid var(--rule-soft); background:var(--tint); font-size:13px; font-weight:500; }}
    .stage {{ color:var(--ink-2); font-weight:400; }}
    .tour {{ padding:1px 8px; border-radius:6px; background:var(--b50); box-shadow:inset 0 0 0 1px var(--b150); color:var(--b800); font-weight:600; }}
    .dot {{ display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:-4px; background:#81868f; }}
    .dot-contact_now {{ background:var(--b600); box-shadow:0 0 0 3px var(--b150); }}
    .dot-strong_next {{ background:var(--b400); }}
    p.note {{ margin:8px 0 0; font-size:13px; color:var(--ink-2); }}
    .empty {{ color:var(--ink-2); padding:24px; background:var(--panel); border:1px solid var(--rule); border-radius:12px; }}
    footer {{ margin-top:20px; font-size:13px; color:var(--ink-2); }}
    ::selection {{ background:var(--b600); color:#fff; }}
    @media (max-width:860px) {{ .row {{ grid-template-columns:36px minmax(0,1fr); }} .legs, .price-col {{ grid-column:2; }} .price-col {{ align-items:flex-start; text-align:left; }} .rent {{ max-width:260px; }} .status {{ padding-left:20px; }} .plate {{ width:28px; height:28px; font-size:14px; }} }}
  </style>
</head>
<body>
  <div class="band"><div class="band-inner"><div class="mark"><i></i>Goldblum</div><span class="band-date">Exported {generated}</span></div></div>
  <main>
    <header>
      <h1>{escape(city)} shortlist</h1>
      <p class="sub">{len(shown)} {"apartment" if len(shown) == 1 else "apartments"} still in the running{budget_line}. Where everyone works and any private notes are left out.</p>
      <div class="key"><span><i style="background:var(--under)"></i>Under the limit</span><span><i style="background:var(--tight)"></i>Within 10% of it</span><span><i style="background:var(--over)"></i>Over it</span><span>Dark tick: each person’s cap, or the budget each</span></div>
    </header>
    {body}
    <footer>Made on one roommate’s computer with Goldblum. Shared pages never include exact destinations.</footer>
  </main>
</body>
</html>
"""


__all__ = ["render_share_html"]
