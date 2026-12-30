# Listing Collection & Sources

Goldblum keeps all listing observations in an append-only SQLite store (`.goldblum/housing.sqlite`). Failed or partial runs never delete prior inventory, and unknown fields stay `null` rather than being guessed or silently excluded.

## What a city gets on the first collect
`goldblum setup --city "Columbus, OH"` picks the sources; no agent or account is needed. Your bedrooms and budget are added to each search when you collect, so changing the brief changes the next search.

| Where | Sources |
| --- | --- |
| Any US city | Craigslist, Apartment List, Rentable, Zumper, AffordableHousing.com |
| UK | Craigslist, Rightmove |
| Canada | Craigslist, Kijiji |
| Elsewhere | Craigslist, where it has an area within 100 km |

Realtor.com joins the US and Canadian list when its optional extra is installed (`uv sync --extra collect`). A city can also have a shared list of local property managers in [housing/cities/managers](../housing/cities/managers), one per line. [How to add one](../README.md#add-your-city). `goldblum sources test` opens every link in those lists and says which are broken, empty or in another city. Chicago has an older list of its own.

## Supported HTTP adapters
**City portals**
- **`craigslist`** — search pages with map coordinates, within 12 miles of the city center. A full page is split by price to reach more posts. Older `https://<city>.craigslist.org/search/apa` links still work. The result pages leave out photos and street addresses, so after ranking, Goldblum opens up to 40 ads that fit or might fit, three seconds apart and once each, and stops at the first refusal.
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

Apartment List, Rentable, AffordableHousing.com and US property managers give street addresses without coordinates, so their addresses are sent to the free US Census geocoder in one batch. Addresses it cannot match stay unplaced; `goldblum geocode-listings` can try them again.

## Sites that answer only a real browser
Zillow, Realtor.com, Redfin and RentCafe mostly refuse a plain request, and so does Zumper at times. A small extension reads them in the Chrome you already use, in US cities.

- **Adding it.** Press **Read them in my Chrome** on the search form or under **Brief & sources**. Goldblum puts a folder called `Goldblum for Chrome` in your home folder and shows three steps to load it. Remove it at `chrome://extensions` whenever you like.
- **What it does.** During a search it opens one tab for each site, goes to your search and turns the pages, three seconds apart and at most 60 pages a site. Your bedrooms and rent go into the address where the site has a way to say them, so it reads only what could fit. Listings appear as each page is read, and the tabs close by themselves.
- **When a site checks for a person,** its tab comes forward and waits up to 15 minutes for you. The extension never answers a check. After three checks from one site it stops there.
- **When a site refuses,** Goldblum stops reading it, in later searches too, until you turn it back on under **Brief & sources**.
- **What it can reach.** Only those five sites and Goldblum's own page. It refuses any address that isn't a rental search page. What it reads goes to Goldblum on your computer and nowhere else.
- **The risk.** It uses the browser you're signed in with, does not check `robots.txt`, and several of these sites ban automated reading. A site could block you.

## Reading a whole city
- `goldblum city "Chicago, IL"` reads each plain site to its end, with no size or rent limit. It saves as it goes, so running it again within a day carries on. It writes `listings.json`, one record per home with facts and a link to every site it was on, and `summary.json` with the counts. Homes outside the city's legal boundary (from the US Census) are left out, and rooms in shared homes are counted apart from apartments.
- `goldblum window "Chicago, IL"` reads Redfin, Zillow, Zumper, Apartments.com, RentCafe and Realtor.com, which mostly answer only a real browser. It opens your installed Chrome as a separate window with an empty profile, never your own tabs or accounts, and loads one page every few seconds. If a site asks whether you are human, you answer in that window and the search carries on. If a site refuses, Goldblum leaves it alone. This window does not check `robots.txt`. RentCafe and Realtor.com pages are saved but not read into listings yet.
- `python site/make_snapshot.py FOLDER` turns a city's `listings.json` into the data behind the hosted demo.

## Prices that are not open to everybody
- **Income limits and waiting lists.** Homes marked Income Restricted or Waiting List on AffordableHousing.com are tagged, and so is any US home whose street address is in [HUD's low-income housing tax credit list](https://www.huduser.gov/portal/datasets/lihtc/property.html), since many ads never say so. HUD is asked for the area around the city, never for an address. The list is a guide: ask the building for its limit. `goldblum find --income-restricted include|flag|exclude` (saved as `search.income_restricted`) ranks these homes with the rest, after the rest with a warning (the default), or leaves them out.
- **Room ads.** When an ad's title offers one room ("room for rent", "roommate wanted", "share expenses", "individual bedroom"), the rent of the home is left unknown and the room's price goes in the notes. Reposts of that ad at the same pin and price are marked too. Only titles are read, so a vague one can slip through; the warning about unusually low rents is the backstop.
- **Reposts.** Ads on one site with the same pin, bedrooms and rent become one row that links to the others, unless a unit, floor, house number, size or bath count differs. Slightly different rents need similar titles as well. Craigslist puts ads without an address on one pin for the whole area, so two different homes there can share a row.
- **Prices that are not rents.** A price under 100 a month is treated as unknown, for every source.

## Browser-assisted portals (`adapter: "assisted"`)
Read-only DOM extraction recipes (`goldblum assisted script --recipe ...`) cover **Zillow, Redfin, Apartments.com, RentCafe, Compass, Domu, Apartment List, and generic custom selectors**. `goldblum assisted plan` lists the first five for any US city, each with a search address for your brief. Pair with the bundled `collect-browser` skill (`goldblum skills install`) so your AI agent captures pages in batches and saves resumable pagination progress.

## Adding local sources
Add local property managers using AppFolio, ManageBuilding, ShowMojo, or JSON feeds directly in the **Brief & sources** tab, or ask your agent to run `setup-search`.

City names, coordinates and time zones come from a bundled [GeoNames](https://www.geonames.org) extract (CC BY 4.0), so setup works offline. Redfin's city numbers come from page addresses in the public Common Crawl index. `housing/cities/build_data.py` rebuilds both.

## Operational boundaries (use at your own risk)
- Collectors check `robots.txt`, respect `Crawl-delay` (up to 10 s), wait at least a second between pages, stay on one site, enforce strict page/listing/request caps, and stop immediately on HTTP 401/403/429 or human-verification pages. Redirects are followed only within the same site, after checking the new host's `robots.txt`. Wildcards in `robots.txt` count, and the longest matching rule wins. Rechecking saved ads follows the same rules.
- The Chrome extension, the separate Chrome window (`goldblum window`) and the optional HomeHarvest source do not check `robots.txt`.
- The optional HomeHarvest source sends its own requests.
- `respect_robots` (default `true`) and `user_agent` can be set on any source, or for the whole workspace under `collection` in `config.json`.
- Goldblum never logs in, solves CAPTCHAs, or routes through proxies.
- Website terms of service vary by operator and change over time; scraping is provided strictly use-at-your-own-risk for personal apartment hunting. Craigslist's and Rightmove's terms ban automated reading.
- Any source can be switched off, and back on, in the app under **Brief & sources**. Saving or refreshing the search keeps the choice.
