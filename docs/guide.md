# Using Goldblum

What the [README](../README.md) leaves out.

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

`goldblum watch` checks again as often as you say and sends a message when a new apartment fits everyone's limits or a price drops. ntfy, Discord, Slack, Telegram and plain webhooks are supported:

```sh
goldblum watch --every 30m --notify https://ntfy.sh/your-secret-topic
```

## Running it without Claude Code

If you don't have [uv](https://docs.astral.sh/uv/getting-started/installation/), this installs it. It takes care of Python too:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh                                         # Mac, Linux
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"      # Windows
```

Open a new terminal window, so it can find `uv`, before you install Goldblum.

The first run takes a few minutes, then opens the list in your browser at `localhost:8765`, or the next free number if that one is taken. The page works for as long as the terminal is running; press Ctrl-C to stop it, and run `goldblum` in the same folder to open it again.

## What it does, in full

**Everyone's commute, both ways.** Each person has their own workplace, limit and way of traveling: transit, bike, walk or drive. Goldblum checks several departure times, so you see a typical trip and a bad day rather than one lucky connection. Change a limit and the list updates at once.

**What it really costs.** Limits are held against what you pay each month, rent and monthly fees together, for the whole place and for each of you. If an ad offers free months, the average over the lease is shown beside it but never makes a place fit. Places up to 10% over your limit are kept as close calls, so $50 more for a much shorter trip doesn't disappear.

**Fewer bad leads.** The same apartment on several sites, or posted again and again on one, becomes one row. An ad for a single room is marked as one. You're told when another apartment beats this one on everything known, and when a rent is low enough to check for a scam: far below similar apartments, or far below what another site asks for the same address. When an ad leaves something out, the place is listed under "might fit" with what to ask. When an ad gives no street address, its commutes say "about".

**The rest of the hunt.** Compare up to four finalists side by side and track tours from first message to signed lease.

The map uses one request per workplace, which returns the travel time to every stop in reach. The overlap is worked out in your browser, so dragging a limit needs no server. [Routing details](routing.md).

## More sources

Realtor.com works through [HomeHarvest](https://github.com/ZacharyHampton/HomeHarvest): install with `uv tool install "goldblum[collect] @ git+https://github.com/riddlejack/Goldblum"`. You can add AppFolio, ManageBuilding and ShowMojo property managers or any JSON feed by pasting a link. Zillow, Realtor.com, Redfin and RentCafe can be read [in your own Chrome](collection.md#sites-that-answer-only-a-real-browser), and an agent can read Apartments.com, Compass, Domu and others from pages open in your browser. [All sources](collection.md).

**Commutes** work wherever [Transitous](https://transitous.org/sources/) has timetables, which covers much of North America and Europe and parts of the rest of the world. Some large US cities have none there, Columbus, Ohio among them (checked December 2026). Goldblum checks before it reads any rental site, and asks for bike, walk or drive instead. It also asks when a workplace has no exact match on the map, and shows the closest places to pick from.

## The roommate page

It leaves out workplaces and your notes, and it doesn't say whose commute is whose unless you ask it to. Every apartment you saved is on it, and one that misses a limit is marked in red with how far off it is. Your roommates tap the ones they like and paste their picks back to you, and everyone's likes show on your list.

## With Codex or another agent

You don't need one. If you use one, it can hunt down local property managers and read the browser-only sites for you. In Claude Code this comes on top of the plug-in:

```sh
mkdir my-search && cd my-search && goldblum skills install
```

Then ask it to *use setup-search to find us a 3-bedroom in Austin*. Agents draft messages to landlords; they don't send them.

## Privacy and scraping

**What leaves your computer**

- Rounded coordinates go to the routing service, and addresses to the geocoder. Nothing goes to me.
- Photos load from the rental site that has the ad, so that site sees your computer asking for them.
- The commute map keeps workplaces in the link itself, after the `#`. Browsers don't send that part to the site, but anyone you share the link with can see it.

Everything else stays in a `.goldblum/` folder on your computer.

**How it reads rental sites**

- It reads `robots.txt`, goes slowly, and stops when a site says no.
- It opens up to 40 Craigslist ads per search, three seconds apart, because the results page leaves out photos and addresses.
- The Chrome extension reads only if you add it. It never answers a check for you, does not check `robots.txt`, and uses the browser you're signed in with.
- The optional HomeHarvest source makes its own requests and does not check `robots.txt`.

**The risk:** some sites' terms ban automated reading, [Craigslist's](https://www.craigslist.org/about/terms.of.use.html) and [Rightmove's](https://www.rightmove.co.uk/c/terms-of-use/) among them, and a site could block you. Both are on by default. Switch any site off under **Brief & sources**. [Every other setting](collection.md).

## Working on the code

[Adding your city's property managers](../README.md#add-your-city) needs no code. To check a list on your own computer first, run `goldblum sources test path/to/columbus-oh.txt`.

To add a site Goldblum can't read yet, write a small parser with an invented test page; [housing/portals.py](../housing/portals.py) has several to copy.

```sh
git clone https://github.com/riddlejack/Goldblum.git && cd Goldblum
uv sync --locked
uv run pytest
node --test tests/site.test.mjs
```

Python standard library only, no build step. [Architecture](architecture.md).
