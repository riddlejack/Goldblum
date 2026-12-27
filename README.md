# Goldblum

**Find apartments that work for every roommate's commute.** Goldblum pulls rentals from many sites, times the door-to-door trip for each person, and shows what fits everyone's commute, rent and size. It's free, it runs on your computer, and there's no account.

*Life, uh, finds a lease.*

[![Dragging one roommate's commute limit on a map of Chicago. The blue area, where all three roommates' commutes fit, grows and shrinks as the limit moves.](docs/assets/map.gif)](https://riddlejack.github.io/Goldblum/)

**[Open the commute map](https://riddlejack.github.io/Goldblum/)** to see which areas suit all of you. Nothing to install.
**[Try the app](https://riddlejack.github.io/Goldblum/demo/)** on invented Chicago apartments, also in your browser.

## Search your own city

**With Claude Code**, install the plug-in and say you're looking for an apartment. Claude asks who's moving in and where everyone works, fills in the form, and opens it in your browser:

```
/plugin install goldblum --marketplace riddlejack/Goldblum
```

It needs Claude Code 2.1.275 or later. Ask it to "make a link for my roommates" and they can open the list, without an account, and tap the ones they like.

**Without it**, install [uv](https://docs.astral.sh/uv/getting-started/installation/), which also takes care of Python:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh                                         # Mac, Linux
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"      # Windows
```

Open a new terminal window, so it can find `uv`. Then install Goldblum and tell it who's moving in:

```sh
uv tool install git+https://github.com/riddlejack/Goldblum

goldblum find "Austin, TX" --beds 3 --baths 2 --budget 1100 \
  --work "Alex: Texas State Capitol, 40 min, transit" \
  --work "Sam: University of Texas at Austin, 25 min, bike" \
  --work "Jo: Austin Central Library, 45 min, transit"
```

`--budget` is per person. The first run takes a few minutes, then opens the list in your browser at `localhost:8765`, or the next free number if that one is taken. The page works for as long as the terminal is running; press Ctrl-C to stop it, and run `goldblum` in the same folder to open it again. If you'd rather fill in a form, run `goldblum` on its own.

That exact search, on December 27, 2026, took 4 minutes 11 seconds from a fresh install. It came to 648 apartments: 10 fit every limit, and 12 might, because the ad left something out or had an income limit or a waiting list. Another 57 had no commute time.

![The app: limits for rent, bedrooms and each person's commute along the top, apartments that fit on the left with a photo, rent and everyone's minutes, and a map of them on the right.](docs/assets/app.png)

*Invented apartments, stock photos ([credits](site/demo/photos/CREDITS.txt)).*

## Why I built it

I was apartment hunting in Chicago with three roommates and three different commutes. Every site lets you sort by one address. Free months were buried on one listing, fees on another, and places that looked close on the map had terrible transfers.

So I collected everything I could find: 32,242 listing captures, which came down to 16,581 records, with commutes timed from 7,013 locations. The apartment we signed was on page 13 of Redfin's recommended sort. I live there now. [How those numbers were counted](docs/case-study.md).

## What it does

**Everyone's commute, both ways.** Each person has their own workplace, limit and way of travelling: transit, bike, walk or drive. Goldblum checks several departure times, so you see a typical trip and a bad day rather than one lucky connection. Change a limit and the list updates at once.

**What it really costs.** Rent is worked out after free months and monthly fees, for the whole place and for each of you. Places up to 10% over your limit are kept as close calls, so $50 more for a much shorter trip doesn't disappear.

**Fewer bad leads.** The same apartment on several sites, or posted again and again on one, becomes one row. An ad for a single room is marked as one. You're told when another apartment beats this one on everything known, and when a rent is low enough to check for a scam. When an ad leaves something out, the place is listed under "might fit" with what to ask. When an ad gives no street address, its commutes say "about".

**It keeps looking.** Get a message when a new apartment fits everyone's limits or a price drops:

```sh
goldblum watch --every 30m --notify https://ntfy.sh/your-secret-topic
```

ntfy, Discord, Slack, Telegram and plain webhooks are supported.

**The rest of the hunt.** Compare up to four finalists side by side and track tours from first message to signed lease.

**Roommates join in without installing anything.** Send them one page. They tap the ones they like and paste their picks back to you, and everyone's likes show on your list. The page leaves out workplaces and your notes, and it doesn't say whose commute is whose unless you ask it to.

![The page roommates open: saved apartments with rent, minutes for each person and a Like button.](docs/assets/roommates.png)

## Does it work in my city?

These are real first runs from December 22, 2026, with no setup beyond the city and the brief. Counts are listings before merging duplicates. They come from separate runs that only collected, so Austin's differs by two from the search above.

| City | 3-bed search | 1-bed search | Sources |
|---|---:|---:|---|
| Austin | 708 | 1,291 | Craigslist, Apartment List, Rentable, AffordableHousing.com |
| New York | 667 | 749 | same |
| Seattle | 601 | 1,117 | same |
| Columbus, OH | 585 | 1,064 | same |
| Chicago | 522 | 695 | same, plus local property managers |
| Toronto | 328 | 356 | Craigslist, Kijiji |
| London | 227 | 223 | Rightmove, Craigslist |
| Bloomington, IN | 189 | 184 | Craigslist, Apartment List, Rentable, AffordableHousing.com |

Any US city should work the same way. Elsewhere you may only get Craigslist, plus whatever you add. If your city comes back thin, [open an issue](https://github.com/riddlejack/Goldblum/issues) and name the site locals use.

**More sources.** Realtor.com works through [HomeHarvest](https://github.com/ZacharyHampton/HomeHarvest): install with `uv tool install "goldblum[collect] @ git+https://github.com/riddlejack/Goldblum"`. You can add AppFolio, ManageBuilding and ShowMojo property managers or any JSON feed by pasting a link. Zillow, Redfin, Apartments.com, RentCafe, Compass, Domu and others are read through your own browser. [All sources](docs/collection.md).

**Commutes** work wherever [Transitous](https://transitous.org/sources/) has timetables, which covers much of North America and Europe and parts of the rest of the world.

## With Codex or another agent

You don't need one. If you use one, it can hunt down local property managers and read the browser-only sites for you. In Claude Code this comes on top of the plug-in:

```sh
mkdir my-search && cd my-search && goldblum skills install
```

Then ask it to *use setup-search to find us a 3-bedroom in Austin*. Agents draft messages to landlords; they don't send them.

## How the commute maths works

Asking a router for one trip at a time means apartments × people × directions. For 300 apartments and three people that is 1,800 requests, more than twice the daily amount Transitous asks projects to stay under.

Goldblum asks the reverse question instead: from this workplace, how long to each of these 100-odd apartments? That took 96 requests for the same 300, including several departure times. Answers are cached, so new listings only cost what's new. Against individual trip plans, typical times were off by 1.3 minutes on average, both on 45 random points in Chicago and on 15 in London. The worst was 6.5 minutes, and about one trip in twelve in Chicago was off by more than 3.

The map uses one request per workplace, which returns the travel time to every stop in reach. The overlap is worked out in your browser, so dragging a limit needs no server. [Routing details](docs/routing.md), including how to run your own router.

These are timetable estimates. Driving times ignore traffic. Check your finalists in the app you normally use.

## Privacy and scraping

Your search lives in a `.goldblum/` folder on your computer. Rounded coordinates go to the routing service and addresses to the geocoder; nothing goes to me. Photos load from the rental site that has the ad, so that site sees your computer asking for them; Goldblum keeps the link, not the picture. The map keeps workplaces in the part of the link after `#`, which browsers don't send to the site, but anyone you share the link with can see them.

By default the collectors read `robots.txt`, go slowly, and stop when a site says no. Craigslist's results leave out photos and addresses, so Goldblum also opens up to 40 of the ads that fit or might, three seconds apart. Checking whether a saved ad is still up follows the same rules. The optional HomeHarvest source makes its own requests and does not check `robots.txt`. Some sites' terms ban automated reading, [Craigslist's](https://www.craigslist.org/about/terms.of.use.html) and [Rightmove's](https://www.rightmove.co.uk/c/terms-of-use/) among them, and a site could block you for it. Both are on by default, and whether to take that risk is your call: switch any source on or off in the app under **Brief & sources**. The rest of the settings are [documented here](docs/collection.md).

## Commands

```sh
goldblum                         # open the app
goldblum find "City, ST" ...     # search, time commutes, rank
goldblum find                    # refresh the saved search
goldblum watch --notify URL      # tell me about new matches
goldblum recheck                 # are my saved apartments still listed?
goldblum share --output list.html
goldblum demo --serve            # invented apartments, nothing fetched
goldblum doctor                  # what's installed and working
```

## Contributing

The most useful thing you can add is a source for your city. Each one is a small parser with an invented test page; [housing/portals.py](housing/portals.py) has several to copy.

```sh
git clone https://github.com/riddlejack/Goldblum.git && cd Goldblum
uv sync --locked
uv run pytest
node --test tests/site.test.mjs
```

Python standard library only, no build step. [Architecture](docs/architecture.md).

MIT licence. Travel times from [Transitous](https://transitous.org/) and [its sources](https://transitous.org/sources/), run by volunteers who [take donations](https://transitous.org/donate/). Map data © OpenStreetMap contributors. Listings belong to their sources.
