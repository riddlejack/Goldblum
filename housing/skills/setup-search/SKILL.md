---
name: setup-search
description: Set up a private apartment search in any city using Goldblum — household brief, local source discovery, zero-key multi-roommate commutes, and reasoned ranking.
---

Use this skill when someone wants to find an apartment in any city (solo, couple, roommates, or family) using Goldblum.

1. **Check the install and gather the household brief.** Run `goldblum doctor --json`. Ask only what is missing: city, number of residents, budget per person (or max total rent), bedrooms, bathrooms, minimum sq ft, move-in date, pets/parking needs, and each person's destinations, travel modes (`walk`, `bike`, `transit`, `drive`), days per week, and max one-way commute in minutes. Keep skipped fields as `null` rather than guessing.
2. **Run the whole search.** `goldblum find "<City>" --beds B --baths BA --budget X --work "Name: address, 35 min, transit" --work "Name: address, 25 min, bike" --json` saves the brief, matches each workplace, collects from the starter sources, places and times every home, and ranks them. `--budget` is per person; use `--max-rent` for the whole home and `--people` when the rent is not split one person per bedroom. A place can be an address, a name or `lat,lon`. Progress goes to stderr and the result to stdout.
   - Read `workplaces[].matched` back to the user. A wrong match makes every commute wrong; correct it by running `find` again with a fuller address or `lat,lon` for that name.
   - Read `problems`. A failed source or router leaves the other results usable, so say what is missing rather than starting again.
   - Running `goldblum find --json` again keeps every saved answer and times only new homes. Use a separate `--workspace` for a second city.
3. **Discover local sources in any city.** Run `goldblum sources check`. If the city has few starter sources, do brief web discovery for local property managers using **AppFolio** (`*.appfolio.com/listings/listings`), **ManageBuilding** (`*.managebuilding.com/Resident/public/rentals`), **ShowMojo** (`showmojo.com/*/l`), **Craigslist**, or local JSON feeds and rental portals. Add validated manager URLs to `.goldblum/config.json` (or via the UI's Brief & Sources tab) with an honest `permission_note` noting personal use-at-your-own-risk. Never log in, solve CAPTCHAs, or bypass access controls. For browser-rendered portals, follow `collect-browser`.
4. **Fold in the new sources.** Run `goldblum find --json` again. By default Goldblum uses **Transitous** (public MOTIS, zero API keys, worldwide OSM/GTFS transit + walk + bike), run by volunteers, so do not loop it. For local private routing, switch `routing.engine` to `motis` (local MOTIS URL) or `r5r` (optional R/Java) and run `goldblum route`.
5. **Rank and review.** Run `goldblum rank` to inspect the sieve breakdown, effective rent (including free-month concessions), per-person commute caps, and plain-English reasons/warnings. Tell the user to run `goldblum` for the interactive Shortlist, Map, Compare, and Tour Pipeline UI, and offer `goldblum watch --notify URL` for messages about new homes.

Rules: Keep `.goldblum/` out of Git. Never invent listings or facts; unknown fields stay `null` and appear under `needs_check`. Draft outreach messages if asked, but never send emails or submit forms without the user's explicit action. Use `--workspace PATH` before the subcommand when customizing the folder.
