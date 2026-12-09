---
name: setup-search
description: Set up a private apartment search in any city using Goldblum — household brief, local source discovery, zero-key multi-roommate commutes, and reasoned ranking.
---

Use this skill when someone wants to find an apartment in any city (solo, couple, roommates, or family) using Goldblum.

1. **Check the install and gather the household brief.** Run `goldblum doctor`. Ask only what is missing: city, number of residents, budget per person (or max total rent), bedrooms, bathrooms, minimum sq ft, move-in date, pets/parking needs, and each person's destinations, travel modes (`walk`, `bike`, `transit`, `drive`), days per week, and max one-way commute in minutes. Keep skipped fields as `null` rather than guessing.
2. **Initialize the city search.** Run `goldblum setup --city "<City>" --residents N --budget-per-person X --bedrooms B --bathrooms BA` (add `--timezone` or `--currency` if needed; common cities auto-detect timezone and currency).
3. **Discover local sources in any city.** Run `goldblum sources check`. If the city has few starter sources, do brief web discovery for local property managers using **AppFolio** (`*.appfolio.com/listings/listings`), **ManageBuilding** (`*.managebuilding.com/Resident/public/rentals`), **ShowMojo** (`showmojo.com/*/l`), **Craigslist**, or local JSON feeds and rental portals. Add validated manager URLs to `.goldblum/config.json` (or via the UI's Brief & Sources tab) with an honest `permission_note` noting personal use-at-your-own-risk. Never log in, solve CAPTCHAs, or bypass access controls.
4. **Collect, geocode, and compute commutes.**
   - Run `goldblum collect` for configured HTTP sources. For browser-rendered portals, follow `collect-browser`.
   - Run `goldblum geocode-listings --limit 50` to fill missing coordinates (US Census + worldwide OpenStreetMap Nominatim).
   - Geocode each person's destinations (`goldblum geocode "<address>"`), save them in `.goldblum/config.json` under `people`, and run `goldblum route`. By default Goldblum uses **Transitous** (public MOTIS, zero API keys, worldwide OSM/GTFS transit + walk + bike). For local private routing, switch `routing.engine` to `motis` (local MOTIS URL) or `r5r` (optional R/Java).
5. **Rank and review.** Run `goldblum rank` to inspect the sieve breakdown, effective rent (including free-month concessions), per-person commute caps, and plain-English reasons/warnings. Open `goldblum review` for the interactive Shortlist, Map, Compare, and Tour Pipeline UI.

Rules: Keep `.goldblum/` out of Git. Never invent listings or facts; unknown fields stay `null` and appear under `needs_check`. Draft outreach messages if asked, but never send emails or submit forms without the user's explicit action. Use `--workspace PATH` before the subcommand when customizing the folder.
