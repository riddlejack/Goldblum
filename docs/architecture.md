# One local pipeline

```text
JSON / CSV / configured source page
  -> validated, source-scoped listing observation
  -> SQLite append-only history and latest-observation projection
  -> optional OSM + GTFS route computation and cache
  -> household comparison in the local web interface
  -> CSV / JSON listing export
```

`find.py` runs the whole pipeline for `goldblum find` and the first-run form; `watch.py` repeats it and sends messages. `search.py` owns saved requirements and three-way matching: matching, excluded, or needs checking. `sources.py` reads city catalogs; unknown cities can use custom source configurations. `network.py` downloads public Chicago routing inputs on request. `store.py` owns validation, observation persistence, private shortlist notes and exports. `collectors.py` owns fetching and most parsing, `portals.py` the larger listing sites. `matrix.py` times many homes per request; `reach.py` serves the commute zones that `web/reach.js` draws, in the app and on the hosted map alike. `ranking.py` scores, compares and prices homes. `routing.py` owns route requests, cache validation and household ranking. `cli.py` composes those capabilities; `server.py` exposes the same operations on loopback. `web/` is a small bundled interface with no build system.

Listing IDs are namespaced by source. Identical imports with identical timestamps are idempotent. Later captures append observations; current state selects the latest observed timestamp. Importing an older snapshot cannot overwrite a newer observation. Every source's copy of a listing is stored separately. Ranking then groups copies of the same home by address, unit or bedrooms, position and rent, and errs towards leaving them apart. A price change is an observation, not a new apartment. Provider ID reuse and ambiguous duplicates still require review.

Unknown values remain null. Property/floorplan/unit grain is preserved and exposed. Collection errors and review counts are machine-readable. Source page omissions do not prove unavailability. This intentionally favors visible uncertainty over false completeness.

Routing is separate from listing acquisition and preferences. Cached numerical routes can be reused; changed origins, destinations, departure settings or network inputs must invalidate their relevant results. Ranking keeps per-person constraints and incomplete coverage visible. Weekly totals use user-supplied destination frequencies, not an assumed five-day office week.

## Current limits

- **Coverage is broad, never complete.** No source list covers a whole city, and sites change their pages without notice. Collectors report failures; they don't hide them.
- **Browser-only sites need you or an agent.** Zillow, Redfin, Apartments.com and similar refuse plain requests, so they are read from pages your own browser has open.
- **Outside the US, UK and Canada** the built-in sources are thin. Commutes still work wherever Transitous has timetables.
- **Commutes are timetable estimates.** They don't measure delays, and driving ignores traffic. The bad-day figure is the slowest of several departure times, not a record of late trains.
- **Grouping the same home across sites** was measured on synthetic listings only. It misses copies that give no unit number in a large building.
- **Scam and bargain notes** compare rent by bedroom count across your whole search, not by neighbourhood.
- **One household per folder.** Roommates get a shared file, not live sync.

New cities should require configuration and source/OSM/GTFS inputs, not edits to household logic. A shared parser's existence does not establish collection coverage in another city. A second-city integration should be verified before advertising city support.
