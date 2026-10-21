# One local pipeline

```text
JSON / CSV / configured source page
  -> validated, source-scoped listing observation
  -> SQLite append-only history and latest-observation projection
  -> optional OSM + GTFS route computation and cache
  -> household comparison in the local web interface
  -> CSV / JSON listing export
```

`search.py` owns saved requirements and three-way matching: matching, excluded, or needs checking. `sources.py` reads city catalogs; unknown cities can use custom source configurations. `network.py` downloads public Chicago routing inputs on request. `store.py` owns validation, observation persistence, private shortlist notes and exports. `collectors.py` owns fetching and parsing. `routing.py` owns route requests, cache validation and household ranking. `cli.py` composes those capabilities; `server.py` exposes the same operations on loopback. `web/` is a small bundled interface with no build system.

Listing IDs are namespaced by source. Identical imports with identical timestamps are idempotent. Later captures append observations; current state selects the latest observed timestamp. Importing an older snapshot cannot overwrite a newer observation. Different units and sources are not automatically merged. A price change is an observation, not a new apartment. Provider ID reuse and ambiguous duplicates still require review.

Unknown values remain null. Property/floorplan/unit grain is preserved and exposed. Collection errors and review counts are machine-readable. Source page omissions do not prove unavailability. This intentionally favors visible uncertainty over false completeness.

Routing is separate from listing acquisition and preferences. Cached numerical routes can be reused; changed origins, destinations, departure settings or network inputs must invalidate their relevant results. Ranking keeps per-person constraints and incomplete coverage visible. Weekly totals use user-supplied destination frequencies, not an assumed five-day office week.

## Current limits

- USD listings. Explicit coordinates work globally; optional user-triggered Census address lookup is US-specific.
- Supported property-manager pages and file imports; no universal scraper or ongoing citywide coverage guarantee.
- Conservative source identity; no fuzzy entity-resolution service.
- Local use only, without logins, cross-device synchronization, accounts or alerts.
- Optional r5r routing environment; explicit Chicago network downloads, but no hosted route API.
- Departure scenarios only; no guarantee of arrival by a deadline, no empirical transit delay prediction, no traffic-aware driving.
- No claim that Windows or every transit network has been validated merely because Python installs there.
- **Broader reliable coverage.** Browser recipes require an agent or user-controlled browser and do not guarantee token-free refresh. Baird's verified generic extraction reports numeric rent, beds, baths, and square feet, but its results mix Chicago-area cities and need explicit geography review plus manual pagination. POST Chicago's Entrata floorplans are accessible rather than blocked, but the page repeats carousel floorplans, mixes per-bed coliving ranges such as `$1,414 to $1,939` with separate full-unit offers, and lacks a verified recipe that preserves price scope and availability grain. SabbaticalHomes still returns human verification to ordinary requests. HomeHarvest/Realtor remains optional and subject to upstream access failure, not proven incremental coverage.
- **Another city's verified catalog.** Adapters are reusable; a new city's source selection, geography and transit inputs still need validation. No nationwide coverage claim.
- **Typical traffic-aware driving.** R5 driving is uncongested. Free Chicago traffic observations have road, date and licensing gaps; no blanket multiplier or false rush-hour estimate. Paid providers remain optional candidates, not a requirement or an activated service.
- **Arrival deadlines and richer time sampling.** Current times are departure scenarios. A departure-time route is not an arrival-by guarantee. Transit estimates use schedules, not measured reliability.

New cities should require configuration and source/OSM/GTFS inputs, not edits to household logic. A shared parser's existence does not establish collection coverage in another city. A second-city integration should be verified before advertising city support.
