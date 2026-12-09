# Listing Collection & Sources

Goldblum keeps all listing observations in an append-only SQLite store (`.goldblum/housing.sqlite`). Failed or partial runs never delete prior inventory, and unknown fields stay `null` rather than being guessed or silently excluded.

## Supported HTTP adapters
- **`appfolio`** — public AppFolio manager vacancy pages (`https://<manager>.appfolio.com/listings/listings`)
- **`managebuilding`** — Buildium / ManageBuilding public rental pages (`https://<manager>.managebuilding.com/Resident/public/rentals`)
- **`showmojo`** — public ShowMojo rental galleries (`https://showmojo.com/<id>/l`)
- **`craigslist`** — public static Craigslist apartment search pages (`https://<city>.craigslist.org/search/apa`)
- **`sabbaticalhomes`** — public single-page city rental listings
- **`json`** — normalized JSON apartment feeds
- **`homeharvest`** — optional Realtor.com rental adapter (`uv sync --extra collect`)

## Browser-assisted portals (`adapter: "assisted"`)
Read-only DOM extraction recipes (`goldblum assisted script --recipe ...`) cover **Zillow, Apartments.com, RentCafe, Compass, Domu, Apartment List, and generic custom selectors**. Pair with the bundled `collect-browser` skill (`goldblum skills install`) so your AI agent captures pages in batches and saves resumable pagination progress.

## Any-city discovery
Chicago ships with a starter catalog (`housing/cities/chicago.json`). Other major cities receive a starter Craigslist source (where applicable) plus discovery guidance. Add local property managers using AppFolio, ManageBuilding, ShowMojo, or JSON feeds directly in the **Brief & sources** tab, or ask your agent to run `setup-search`.

## Operational boundaries (use at your own risk)
- Collectors check `robots.txt`, respect `Crawl-delay` (up to 10 s), stay on one host, enforce strict page/listing/request caps, and stop immediately on HTTP 401/403/429 or human-verification pages.
- Goldblum never logs in, solves CAPTCHAs, or routes through proxies.
- Website terms of service vary by operator and change over time; scraping is provided strictly use-at-your-own-risk for personal apartment hunting.
