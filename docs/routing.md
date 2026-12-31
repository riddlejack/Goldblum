# Multi-Roommate Commute Routing

Goldblum compares outbound and return commutes separately for every person in the household, enforces per-person one-way caps (`max_minutes`), and never pairs a personal vehicle one way with transit the other.

## Engines

### 1. Transitous (default, zero setup)
- Uses the community-run public [Transitous](https://transitous.org/) API, a MOTIS server built on OpenStreetMap and open transit timetables from around the world. No API key, Java, R or downloads.
- Coordinates are rounded (`routing.round_coords = 4`, about 11 m) before they leave your computer.
- One request times up to 128 homes against one workplace. 300 homes for three people took 96 requests and under 5 minutes; the old way needed 1,800 requests for transit alone. How long it takes depends on how busy the service is.
- With more than 128 homes left to time, a first look comes before the exact one. For each workplace and direction, three requests ask which stops are within 90 minutes, and each home gets a rough time from the stops near it. Homes that come out more than 10 minutes past the longest cap keep that rough time, shown as "about". The rest are timed exactly.
- Every home's answer is saved privately in `.goldblum/routing/motis/`, so adding ten homes only asks about those ten. A failed request is never saved as "no route"; run it again to fill the gap.
- Transitous is run by volunteers and asks for fewer than 720 requests a day. Goldblum stops at 700 in any 24 hours. The public commute map can sit behind the small relay in `relay/`, which passes on at most 500 requests in any 24 hours for all visitors together and keeps answers for two weeks. It also asks apps to link to its [data sources](https://transitous.org/sources/).
- A city's agencies have to be on [Transitous's list](https://github.com/public-transport/transitous/tree/main/feeds) for its buses and trains to be timed. A new search asks once whether anything local runs near the first workplace. If not, it stops before reading rental sites and asks for another way to travel.

### 2. Your own MOTIS (`engine: "motis"`)
- Point `routing.motis_url` at your server (e.g. `http://127.0.0.1:8080/api/v1/plan`). Same method, no daily limit, nothing leaves your network. Servers without the batch endpoints are asked one home at a time through `/plan`.

### 3. Local R5 via `r5r` (`engine: "r5r"`, optional)
- Best when you want full departure-window percentiles (e.g., median vs 80th percentile over a 10–30 minute window) across thousands of origins completely offline.
- Requires R (`Rscript`), JDK 21, and R packages `r5r` + `data.table`.
- For Chicago, `goldblum network --download --city Chicago` fetches public OSM + CTA/Metra/Pace GTFS files into `.goldblum/network/`. For any other city, drop its `.osm.pbf` and GTFS `.zip` feeds into one folder and set `routing.network_dir`.

## What the minutes mean (Transitous and MOTIS)

- **Be there by a time.** Set `arrive_by: "09:00"` on a destination, or `routing.arrive_by` for everyone. Without it, `outbound_time` is when you leave home; batches only accept a deadline, so that is timed as arriving 30 to 50 minutes later. `return_time` is always when you leave work.
- **Typical trip** (`outbound_minutes`, `return_minutes`): transit is timed at five clock times, five minutes apart, up to the arrival time in the morning and onward from the return time in the evening. The figure is the median door-to-door trip. Waiting is taken out, because you can time when you leave. Caps are judged on this figure.
- **Bad day** (`outbound_bad_day_minutes`, `return_bad_day_minutes`): the longest of the five with the waiting left in, for when you just miss one. It covers the timetable, not delays. Driving has none, since the speeds ignore traffic.
- **Rare service:** when one bus or train covers the whole 20 minutes, arriving early cannot be told apart from travelling, so the typical figure can read high.
- `routing.time_samples` and `routing.time_sample_minutes` change the sampling. Fewer samples mean fewer requests and rougher numbers.
- Without a `routing.date`, commutes use the coming Tuesday, skipping December 22 to January 3 when timetables are thin.

Checked against full `/plan` itineraries for typical trips, both directions:

| Points | Trips | Average error | Worst | Off by more than 3 min | Bias |
|---|---:|---:|---:|---:|---:|
| Chicago, 25 points the waiting correction was chosen on | 46 | 1.2 min | 3.5 | 2 | -0.1 |
| Chicago, 20 fresh points | 40 | 1.3 min | 6.5 | 5 | 0.0 |
| Chicago, both together | 86 | 1.3 min | 6.5 | 7 | 0.0 |

15 points in London, also used to choose the correction, were off by 1.3 minutes on average. The fresh points show no lean towards short or long trips, so nothing was adjusted after seeing them. The large misses were mostly morning trips that came out too long. Repeat it with `scripts/bench_commutes.py`; `--seed` picks new points.

## Household ranking rules
- **Walk & transit** legs can mix freely outbound vs return (e.g., walk in the morning, bus home).
- **Bike & drive** require a valid round trip in the same mode so your bike or car comes home with you.
- **Driving** requires `routing.drive_enabled: true`, uses uncongested OSM speeds (no rush-hour traffic), and adds `drive_parking_minutes` per leg.
- **Missing routes** remain `null` and are never treated as zero minutes. Each person stands in one of four places, the same in the app, the terminal and `watch`:
  - *timed*, within their cap;
  - *over* their cap;
  - *no trip found*: the router found trips to this workplace from other homes but none from this one, which rules the home out;
  - *not timed*: the request failed, the home could not be placed on the map, or there is no timetable for the workplace at all. These homes are listed after the timed ones and never count as passing.
- **Half an answer:** if one way of travelling failed and the others are over the cap, the person is not timed rather than over. The next `find`, `watch` or refresh asks again.
- Editing caps (`max_minutes`) or `days_per_week` re-ranks immediately from cached geometry without re-querying any routing engine.
