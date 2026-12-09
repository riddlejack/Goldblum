# Goldblum

*Life, uh, finds a lease.*

**An open-source multi-site apartment search, multi-roommate commute ranker, and tour tracker that works in any city — locally, for free.**

Built while apartment hunting in Chicago with three roommates and three different commutes. Manual portal browsing was slow, every listing hid different trade-offs (concessions buried on one site, high fees on another, bad transit transfers), and the place we ended up signing was buried on page 13 of Redfin's recommended sort.

Goldblum packages both halves of what actually found our apartment:
1. **Multi-source collection** across direct property managers (AppFolio, ManageBuilding, ShowMojo), Craigslist, JSON feeds, HomeHarvest, and browser-assisted portal capture.
2. **The decision engine** — a household brief, hard-filter sieve that keeps unknown facts visible, concession-adjusted effective rent, multi-person door-to-door commutes, weighted ranking with plain-English reasons, live-URL rechecking, and a tour pipeline.

![Goldblum's Shortlist on the synthetic Chicago demo: the headline reads 5 of 12 apartments pass every limit, with 2 over budget, 1 short on specs and 4 over a commute cap, then four plain facts (lowest passing rent, shortest worst commute, most room each, next tour). On the left, ranking presets, a commute-cap plot per roommate with each apartment as a dot, and filters. On the right, a ruled ledger: each apartment's rank and score, name, address and facts, every roommate's worst commute and each person's rent drawn as a bar against a dark tick for their cap and the budget, grey with room to spare, amber within 10 percent and red when over, and its status in words.](docs/assets/demo-shortlist.png)

The original Chicago search took in 32,242 listing captures, consolidated them into 16,581 records, kept 2,930 for review, and modeled commutes from 7,013 locations across 672 weekly departure slots. Historical captures include repeats; the records are not all unique, available apartments. [Numbers and methods](docs/case-study.md).

---

## Try the interactive demo in 30 seconds

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/getting-started/installation/). Zero API keys, zero R/Java setup:

```sh
uv tool install git+https://github.com/riddlejack/goldblum
goldblum --workspace demo-search demo --serve
```

Open the printed `http://127.0.0.1:8765` link to explore 12 synthetic multi-roommate listings with live commute-cap sliders, priority presets (`Balanced`, `Commute`, `Space & baths`, `Lowest cost`), an interactive map, a side-by-side comparison of up to four finalists, and a tour tracker. Each view has its own link (`#shortlist`, `#map`, `#compare`, `#pipeline`, `#brief`).

---

## Run a real search in any city

### Option A: With an AI coding agent (Claude Code, Codex, Cursor, etc.)

Goldblum bundles its agent skills directly inside the package:

```sh
mkdir my-apartment-search && cd my-apartment-search
goldblum skills install
```

Open the folder in your AI agent and say:

> Use `setup-search` to set up my apartment search in Austin, TX (or London, Seattle, Chicago, etc.). Walk me through my household brief, find local property managers and portals, collect listings, time everyone's commutes, and rank the shortlist.

Your agent gets four bundled skills:
- **`setup-search`** — gathers your household brief, configures timezone & currency, discovers local AppFolio/ManageBuilding/ShowMojo/portal sources in your city, geocodes addresses, computes commutes, and ranks results.
- **`collect-browser`** — batch-extracts cards from browser-rendered portals (Zillow, Apartments.com, RentCafe, Compass, Domu, Apartment List, or any custom site) with resumable page tracking.
- **`refresh-search`** — refreshes sources, rechecks shortlisted live URLs, flags price drops or removed listings, and drafts outreach (you always send messages yourself).
- **`repair-source`** — diagnoses a broken source adapter with a minimal fixture and an end-to-end parser-to-store test.

### Option B: Standalone CLI + local web UI (no AI required)

```sh
goldblum setup --city "Seattle, WA" --residents 3 --budget-per-person 1300 --bedrooms 3 --bathrooms 2
goldblum start
```

- **Any city, any currency:** Timezone and currency auto-detect for major cities worldwide (or pass `--timezone Europe/London --currency GBP`).
- **Add local sources:** Add any property manager's AppFolio, ManageBuilding, ShowMojo, Craigslist, or JSON URL in the **Brief & sources** tab (Chicago ships with a ready-made starter catalog; other cities start with Craigslist where available plus one-click custom source setup).
- **Fill missing coordinates worldwide:** `goldblum geocode-listings` uses US Census in the US and falls back to OpenStreetMap Nominatim worldwide, with private local caching.

---

## Multi-roommate commutes anywhere (zero paid API keys)

A place farther away on a map is often faster door-to-door. Enter each person's destinations, schedule, allowed modes (`walk`, `bike`, `transit`, `drive`), and personal one-way commute cap (`max_minutes`):

- **Default: Transitous (MOTIS)** — works worldwide out of the box with zero paid API keys and zero extra software. Coordinates are rounded before querying and every leg is cached privately in `.goldblum/routing/`.
- **Local private routing (optional):** Point `routing.engine = "motis"` at a self-hosted MOTIS server, or use `routing.engine = "r5r"` with local OSM/GTFS feeds and R/Java for full departure-window percentiles. [Routing details](docs/routing.md).

Goldblum evaluates outbound and return trips separately, enforces same-mode custody for bikes/cars (never "bike there, bus home"), flags per-person cap breaches, and lets you test cap changes live in the browser without rerouting.

---

## Decision engine, recheck & roommate sharing

![Compare finalists for the top three demo listings in rank order: a ruled table of rent each against the budget, concessions and fees, rooms and floor area, each roommate's worst commute against their cap with out-and-back times, why each ranks where it does, and what to check on the tour. The best value in each row is set in a heavier weight with a word beside it (lowest, most baths, most room, shortest), and the two commutes within a minute or two of the cap are called out in amber.](docs/assets/demo-compare.png)

- **Hard-filter sieve:** Screens by effective rent, bedrooms, bathrooms, square footage, move-in date (`NOW`, `12/15/26`, `Oct 1`, ISO), pets, parking, and per-person commute caps — while keeping unknown fields visible under `Verify:` instead of silently discarding good apartments.
- **Concession math:** Accounts for monthly fees and free-month concessions (e.g., 2 months free on a 12-month lease) so you rank on true effective monthly cost.
- **Reasoned ranking:** Combines rent, multi-person commute (average, worst leg, roommate spread), bathrooms, space per person, and data completeness into a 0–100 score with plain-English reasons and tier suggestions (`contact_now`, `strong_next`, `watch`, `ruled_out`).
- **Live recheck & tour pipeline:** Run `goldblum recheck` to verify active/shortlisted URLs haven't gone 404/off-market, track stages from `found` to `signed` with tour times and next actions, and export a **privacy-safe single-file HTML shortlist** (`goldblum share --output shortlist.html`) that strips exact workplace coordinates and private notes by default.

---

## Scraping & privacy notes

- **Use at your own risk:** Goldblum ships bounded HTTP collectors (AppFolio, ManageBuilding, ShowMojo, Craigslist, SabbaticalHomes, optional HomeHarvest) and read-only browser recipes to give renters maximum utility on a budget. Collectors check `robots.txt`, honor `Crawl-delay`, enforce page/request caps, and never log in, solve CAPTCHAs, or bypass access controls. Site terms vary and may change; you are responsible for how you run collection. [Source details](docs/collection.md).
- **Local-first privacy:** Everything lives in `.goldblum/` (`0600` permissions on POSIX) and is ignored by Git. The web UI binds strictly to `127.0.0.1` with Host/Origin checks. CSV exports and default HTML share snapshots omit personal notes and household destinations.

---

<details>
<summary>CLI command reference & local development</summary>

```sh
goldblum doctor                                # Check install, bundled skills, routing
goldblum demo --serve                          # Launch 12-listing interactive demo
goldblum skills install                        # Install bundled agent skills in current folder
goldblum setup --city "London, UK" --residents 2 --budget-per-person 1400 --bedrooms 2
goldblum collect                               # Bounded HTTP collection
goldblum geocode-listings --limit 50           # Worldwide coordinate lookup
goldblum route                                 # Multi-person commutes (Transitous/MOTIS/R5)
goldblum rank --preset balanced                # Reasoned ranking + sieve breakdown
goldblum recheck                               # Live URL status check for shortlisted homes
goldblum pipeline <id> --stage tour_booked --tour-time "Sat 2:00 PM"
goldblum share --output shortlist.html         # Privacy-safe HTML shortlist for roommates
goldblum review                                # Open local web UI on 127.0.0.1
```

Local development:

```sh
git clone https://github.com/riddlejack/goldblum.git
cd goldblum
uv sync --locked
uv run pytest
```

Upgrading from an older `.housing/` workspace? Goldblum detects `.housing/` automatically and keeps the `housing` CLI alias working. [Architecture](docs/architecture.md) · [Browser workflow](docs/browser-collection.md)

</details>

Code: MIT. Map data © OpenStreetMap contributors. Listings and transit feeds retain their respective source terms.
