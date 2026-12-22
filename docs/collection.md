# Listing Collection & Sources

Goldblum keeps all listing observations in an append-only SQLite store (`.goldblum/housing.sqlite`). Failed or partial runs never delete prior inventory, and unknown fields stay `null` rather than being guessed or silently excluded.

## What a city gets on the first collect
`goldblum setup --city "Columbus, OH"` picks the sources; no agent or account is needed. Your bedrooms and budget are added to each search when you collect, so changing the brief changes the next search.

| Where | Sources |
| --- | --- |
| Any US city | Craigslist, Apartment List, Rentable, AffordableHousing.com |
| UK | Craigslist, Rightmove |
| Canada | Craigslist, Kijiji |
| Elsewhere | Craigslist, where it has an area within 100 km |

Realtor.com joins the US and Canadian list when its optional extra is installed (`uv sync --extra collect`). Chicago also has a hand-made list of local managers.

## Supported HTTP adapters
**City portals**
- **`craigslist`** — search pages with map coordinates, within 12 miles of the city center. A full page is split by price to reach more posts. Older `https://<city>.craigslist.org/search/apa` links still work.
- **`apartmentlist`** (US) — one row per building and bedroom count, priced by that size's own listed home. When the site shows an all-in price it is saved as the total monthly cost, not as base rent.
- **`rentable`** (US) — building cards. A price range is used only when the card covers a single bedroom count; the starting price is saved and the range is kept in the notes.
- **`affordablehousing`** (US) — low-rent, income-restricted and voucher-friendly homes. Buildings that show one price range across several sizes keep the price unknown.
- **`rightmove`** (UK) and **`kijiji`** (Canada) — individual homes with coordinates.

**Property managers and feeds**
- **`appfolio`** — public AppFolio manager vacancy pages (`https://<manager>.appfolio.com/listings/listings`)
- **`managebuilding`** — Buildium / ManageBuilding public rental pages (`https://<manager>.managebuilding.com/Resident/public/rentals`)
- **`showmojo`** — public ShowMojo rental galleries (`https://showmojo.com/<id>/l`)
- **`sabbaticalhomes`** — public single-page city rental listings
- **`json`** — normalized JSON apartment feeds
- **`homeharvest`** — optional Realtor.com rental adapter

Apartment List, Rentable and AffordableHousing.com give street addresses without coordinates, so their addresses are sent to the free US Census geocoder in one batch. Addresses it cannot match stay unplaced; `goldblum geocode-listings` can try them again.

## Browser-assisted portals (`adapter: "assisted"`)
Read-only DOM extraction recipes (`goldblum assisted script --recipe ...`) cover **Zillow, Apartments.com, RentCafe, Compass, Domu, Apartment List, and generic custom selectors**. Pair with the bundled `collect-browser` skill (`goldblum skills install`) so your AI agent captures pages in batches and saves resumable pagination progress.

## Adding local sources
Add local property managers using AppFolio, ManageBuilding, ShowMojo, or JSON feeds directly in the **Brief & sources** tab, or ask your agent to run `setup-search`.

City names, coordinates and time zones come from a bundled [GeoNames](https://www.geonames.org) extract (CC BY 4.0), so setup works offline. `housing/cities/build_data.py` rebuilds it.

## Operational boundaries (use at your own risk)
- Collectors check `robots.txt`, respect `Crawl-delay` (up to 10 s), wait at least a second between pages, stay on one site, enforce strict page/listing/request caps, and stop immediately on HTTP 401/403/429 or human-verification pages. Redirects are followed only within the same site, after checking the new host's `robots.txt`.
- `respect_robots` (default `true`) and `user_agent` can be set on any source, or for the whole workspace under `collection` in `config.json`.
- Goldblum never logs in, solves CAPTCHAs, or routes through proxies.
- Website terms of service vary by operator and change over time; scraping is provided strictly use-at-your-own-risk for personal apartment hunting.
