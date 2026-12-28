# Goldblum

**Find an apartment that works for everyone's commute.**

[![Goldblum's app. One roommate's commute limit is dragged from 50 minutes down to 40 and up to 60, and the list goes from 11 apartments to 6 to 15.](docs/assets/app.gif)](https://riddlejack.github.io/Goldblum/demo/)

Rental sites sort by one address. I had three roommates and we had three different commutes, so I built this. It reads the rental sites for you, times the door-to-door trip for each person, and shows the apartments that fit everyone's commute, rent and size.

The apartment we signed was on page 13 of Redfin's recommended sort. I live there now.

**[Try it in your browser](https://riddlejack.github.io/Goldblum/demo/)** with made-up Chicago apartments. Free, open source, no account. It runs on your computer.

*Life, uh, finds a lease.*

## Search your own city

**With Claude Code** (2.1.275 or later):

```
/plugin install goldblum --marketplace riddlejack/Goldblum
```

Then say "find us an apartment". Claude asks who's moving in and where everyone works, fills in the form and opens it in your browser. Press **Find apartments**.

**Without it**, install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```sh
uv tool install git+https://github.com/riddlejack/Goldblum

goldblum find "Austin, TX" --beds 3 --baths 2 --budget 1100 \
  --work "Alex: Texas State Capitol, 40 min, transit" \
  --work "Sam: University of Texas at Austin, 25 min, bike" \
  --work "Jo: Austin Central Library, 45 min, transit"
```

Some rental sites forbid automated reading, so [read this first](#before-you-use-it). `--budget` is per person. Prefer a form? Run `goldblum` on its own.

**That exact search, run on December 27, 2026 from a fresh install, took 4 minutes 11 seconds. It went through 648 apartments and found 10 that fit every limit.** Another 12 might fit, because the ad left something out or had an income limit or a waiting list, and 57 had no commute time.

## What you get

- **Everyone's commute, both ways.** Each person has their own workplace, limit and way of getting there: transit, bike, walk or drive. You see a typical trip and a bad day.
- **What it really costs.** Rent and monthly fees, for the whole place and for each of you. Free months are shown, but never make a place look like it fits.
- **Fewer bad leads.** The same apartment on several sites is one row. Single rooms posing as apartments are marked, and so are rents low enough to be a scam, such as an ad asking far less than another site asks for the same address.
- **Close calls.** Places up to 10% over a limit are kept to one side, so $50 more for a much shorter trip doesn't disappear.
- **Your roommates get a say.** Send them one page. They tap the ones they like, with nothing to install. Ask Claude to "make a link for my roommates", or run `goldblum share`.
- **It keeps looking.** `goldblum watch` runs in a terminal and messages you on Discord, Slack, Telegram or ntfy when a new place fits or a price drops.

![The page roommates open: saved apartments with rent, minutes for each person and a Like button.](docs/assets/roommates.png)

*The pictures show made-up apartments with stock photos ([credits](site/demo/photos/CREDITS.txt)).*

## Not sure which neighborhoods?

Start with the **[commute map](https://riddlejack.github.io/Goldblum/)**. Put in where each of you works and the longest trip you'd accept, and it shades where all of you could live. Nothing to install.

[![Dragging one roommate's commute limit on a map of Chicago. The blue area, where all three roommates' commutes fit, grows and shrinks as the limit moves.](docs/assets/map.gif)](https://riddlejack.github.io/Goldblum/)

## Does it work in my city?

Any US city should work. Elsewhere you may only get Craigslist, plus whatever you add. These are real first runs from December 22, 2026, with nothing set up beyond the city and the search. Counts are listings before duplicates are merged.

| City | 3-bed search | 1-bed search | Where from |
|---|---:|---:|---|
| Austin | 708 | 1,291 | Craigslist, Apartment List, Rentable, AffordableHousing.com |
| New York | 667 | 749 | same |
| Seattle | 601 | 1,117 | same |
| Columbus, OH | 585 | 1,064 | same |
| Chicago | 522 | 695 | same, plus local property managers |
| Toronto | 328 | 356 | Craigslist, Kijiji |
| London | 227 | 223 | Rightmove, Craigslist |
| Bloomington, IN | 189 | 184 | same as Austin |

If your city comes back thin, [add its property managers](#add-your-city). Zillow, Redfin and Apartments.com are read through your own browser: [how, and every other source](docs/collection.md).

## Add your city

Local property managers often list on their own sites. Every city can have a short list of them, and you can make one in your browser, with no code:

1. **Find them.** Search the web for `site:appfolio.com Columbus OH rentals`, with your city. Do the same for `managebuilding.com` and `showmojo.com`.
2. **Open each one** and check that its apartments are in your city.
3. **[Start a list](https://github.com/riddlejack/Goldblum/new/main/housing/cities/managers?filename=your-city-st.txt)** named like `columbus-oh.txt`. Put one manager on each line, name first and then the link, [like this](housing/cities/managers/columbus-oh.txt). If the page doesn't say the manager's name, the link alone is fine. If your city already has a list, add to that one.
4. **Propose it.** Press **Commit changes**, **Propose changes**, then **Create pull request**. A check opens every link and says which ones work and which to fix.

Once it's merged, everyone who searches your city gets those apartments too.

## Before you use it

- **Some rental sites forbid automated reading** and could block you for it. Craigslist and Rightmove are two, and both are on by default. Switch any site off under **Brief & sources**.
- **Commutes are timetable estimates.** Driving times ignore traffic. Check your finalists in the app you normally use.
- **Nothing goes to me.** Your search stays on your computer. [What gets sent where](docs/guide.md#privacy-and-scraping).

## How the commute math works

Timing 300 apartments for three people, one trip at a time, takes 1,800 requests. Goldblum asks from each workplace instead, about 100 apartments at once, and needs 96.

On 20 fresh test points in Chicago, typical times were off by 1.3 minutes on average and 6.5 at worst. [The details](docs/routing.md).

## More

- [Every command, and the rest of the settings](docs/guide.md)
- [The search that started it](docs/case-study.md): 32,242 listing captures, and how they were counted
- [Using it with Codex or another agent](docs/guide.md#with-codex-or-another-agent)

**Want to help?** The most useful thing you can do is [add your city](#add-your-city). If you write code, you can also [teach Goldblum a new site](docs/guide.md#working-on-the-code).

If Goldblum helps you find a place, a star helps the next person find Goldblum.

MIT license. Travel times from [Transitous](https://transitous.org/) and [its sources](https://transitous.org/sources/), run by volunteers who [take donations](https://transitous.org/donate/). Map data © OpenStreetMap contributors. Listings belong to their sources.
