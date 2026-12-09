# Multi-Roommate Commute Routing

Goldblum compares outbound and return commutes separately for every person in the household, enforces per-person one-way caps (`max_minutes`), and never pairs a personal vehicle one way with transit the other.

## Engines

### 1. Transitous (default — any city, zero setup)
- Uses the community-run public MOTIS API (`https://api.transitous.org/api/v1/plan`) backed by OpenStreetMap and open GTFS transit feeds worldwide.
- Requires **zero API keys**, **zero Java/R installation**, and **zero manual GTFS downloads**.
- Coordinates are rounded (`routing.round_coords = 4`, ~11 m) before querying, requests are paced politely, and every `(origin, destination, mode, time)` pair is cached privately under `.goldblum/routing/motis/` (`0600` on POSIX).
- Note: Public Transitous is volunteer-run; keep batches reasonable (e.g., shortlist or filtered candidates) and rely on the local cache.

### 2. Self-hosted MOTIS (`engine: "motis"`)
- Point `routing.motis_url` to your own local MOTIS instance (e.g., `http://127.0.0.1:8080/api/v1/plan`) for full privacy and high-volume runs with the exact same API.

### 3. Local R5 via `r5r` (`engine: "r5r"`, optional)
- Best when you want full departure-window percentiles (e.g., median vs 80th percentile over a 10–30 minute window) across thousands of origins completely offline.
- Requires R (`Rscript`), JDK 21, and R packages `r5r` + `data.table`.
- For Chicago, `goldblum network --download --city Chicago` fetches public OSM + CTA/Metra/Pace GTFS files into `.goldblum/network/`. For any other city, drop its `.osm.pbf` and GTFS `.zip` feeds into one folder and set `routing.network_dir`.

## Household ranking rules
- **Walk & transit** legs can mix freely outbound vs return (e.g., walk in the morning, bus home).
- **Bike & drive** require a valid round trip in the same mode so your bike or car comes home with you.
- **Driving** requires `routing.drive_enabled: true`, uses uncongested OSM speeds (no rush-hour traffic), and adds `drive_parking_minutes` per leg.
- **Missing routes** remain `null` and are never treated as zero minutes.
- Editing caps (`max_minutes`) or `days_per_week` re-ranks immediately from cached geometry without re-querying any routing engine.
