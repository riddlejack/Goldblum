# Goldblum

**The rental sites in your city, in one list you can actually filter.**

[![Goldblum's list and map of Chicago apartments, with filters for rent, bedrooms, bathrooms, square feet and commute across the top.](docs/assets/chicago.png)](https://riddlejack.github.io/Goldblum/demo/)

The apartment we signed was on page 13 of Redfin's recommended sort.

Looking for an apartment means searching the same city on eight sites, seeing the same places over and over, and still missing the one a small landlord only put on their own page. Goldblum reads the sites for you, merges the repeats, and puts everything in one list. Then you filter by what matters to you: rent, beds, baths, square feet, move-in date, or how long everyone's commute is.

**On December 28, 2026 it put together about 28,000 different listings in Chicago, from 11 kinds of source, including local property managers' own pages.** [Browse that day's list](https://riddlejack.github.io/Goldblum/demo/) in your browser, with nothing to install.

Free, open source, no account. It runs on your computer.

*Life, uh, finds a lease.*

## Search your city

**With Claude Code** (2.1.275 or later):

```
/plugin install goldblum --marketplace riddlejack/Goldblum
```

Then say "find me an apartment". Claude asks what you're looking for, fills in the form and opens it in your browser.

**Without it**, install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```sh
uv tool install git+https://github.com/riddlejack/Goldblum

goldblum find "Austin, TX" --beds 3 --budget 1100
```

It reads only what could fit your search, and apartments appear as each site answers. A search in Austin took 4 minutes 11 seconds on December 27, 2026. To read a whole city, whatever the size or rent, use `goldblum city "Chicago, IL"`. That takes much longer.

**Zillow, Realtor.com, Redfin and RentCafe** answer only a real browser. To include them, add the small Chrome extension Goldblum sets up for you: press **Read them in my Chrome** on the search form and follow three steps. It opens your search on each site and turns the pages. If one asks whether you're human, its tab comes forward, you answer, and the search carries on.

Some rental sites forbid automated reading, so [read this first](#before-you-use-it).

## What you get

- **One list.** The same apartment on three sites is one row, with a link to each listing and the price each one asks. In Chicago, about 10,000 of the listings were on more than one site.
- **The small landlords too.** Goldblum found apartments on 139 Chicago property managers' own sites. 846 listings were nowhere else.
- **Filters that say what they don't know.** If a listing leaves out the square feet, the apartment is marked "not stated" and not quietly dropped.
- **Everyone's commute.** Moving in with other people? Give each person a workplace and a limit, and see only the places that work for all of you.
- **A rent limit means what you pay each month.** Two free months don't make a $1,400 room fit a $1,300 limit. The average is shown, but it never decides anything.
- **Fewer bad leads.** You're told when a listing asks $1,200 and another site has the same address at $2,300. Single rooms, furnished short stays and prices that look like one bed in a four-bedroom are marked too.
- **It keeps looking.** `goldblum watch` messages you on Discord, Slack, Telegram or ntfy when a new place fits or a price drops.
- **Roommates get a say.** Send them one page. They tap the ones they like, with nothing to install.

![One Chicago apartment found on three sites, with a link to each listing.](docs/assets/three-sites.png)

## Does it really find everything?

No, and here is how close it gets. I picked 100 Chicago listings at random, 20 each from Craigslist, Redfin, Domu, Apartments.com and local managers' own pages, before looking at what Goldblum had found, and checked how many were in its list.

| | Found |
|---|---:|
| Before this version | 7 of 50 |
| Now, on the 50 used to find the gaps | 49 of 50 |
| **Now, on 50 fresh ones** | **46 of 50** |

So on listings it had never seen, it found 92%. With only 50 checked, the true figure could be anywhere from 81% to 97%. Two of the four misses were on managers' sites it doesn't read. The other two were probably mistakes in my own sample, and I counted them anyway. The test had no listings from Zillow, Realtor.com, Zumper or RentCafe, so it says nothing about those.

That day's pages from Zillow, Realtor.com, Zumper, RentCafe and Apartments.com were read in my own Chrome, over about three hours. A normal search reads far fewer. Two sites were only partly read: Apartments.com refused after 38 pages, and Realtor.com's rents above $2,500 are about half done.

What the count means:

- It counts different listings, not front doors. About a third are one size in a building, such as "1 bed from $1,900", which can stand for several apartments.
- The list itself has 30,657 rows. I checked samples by hand, found repeats Goldblum had missed, and took them off to get about 28,000. That's an estimate, likely between 26,500 and 29,500. I also marked 21 ads as single rooms by hand, because their buildings rent by the bed and Goldblum had missed it.
- Some are gone. Of 32 random listings checked by hand, all 32 were still up. Of 30 that only Rentable had, 4 had nothing open.
- 5,725 more are only on AffordableHousing.com. They are left out of the count, because 16 of 40 checked were posted over a year ago.

## Not sure which neighborhoods?

Start with the **[commute map](https://riddlejack.github.io/Goldblum/)**. Put in where each of you works and the longest trip you'd accept, and it shades where all of you could live. Nothing to install.

[![Dragging one roommate's commute limit on a map of Chicago. The blue area, where all three roommates' commutes fit, grows and shrinks as the limit moves.](docs/assets/map.gif)](https://riddlejack.github.io/Goldblum/)

## Does it work in my city?

Chicago is the only one I've measured in full. New York, San Francisco and Los Angeles are next.

**Listings:** US cities have the most sites: Craigslist, Apartment List, Rentable, Zumper and AffordableHousing.com, plus the ones read in your Chrome. On December 22, 2026, a first search with nothing set up found listings in all eight cities I tried: Austin, New York, Seattle, Columbus, Chicago, Toronto, London and Bloomington, Indiana. Toronto and London have fewer sites. If yours comes back thin, [add its property managers](#add-your-city).

**Bus and train times:** not everywhere. Columbus, Ohio had none when I checked on December 27, and some other large US cities are missing too. Goldblum checks before it searches, tells you, and offers bike, walk or drive instead.

## Add your city

Local property managers often list on their own sites. Every city can have a short list of them, and you can make one in your browser, with no code:

1. **Find them.** Search the web for `site:appfolio.com Columbus OH rentals`, with your city. Do the same for `managebuilding.com` and `showmojo.com`.
2. **Open each one** and check that its apartments are in your city.
3. **[Start a list](https://github.com/riddlejack/Goldblum/new/main/housing/cities/managers?filename=your-city-st.txt)** named like `columbus-oh.txt`. Put one manager on each line, name first and then the link, [like this](housing/cities/managers/columbus-oh.txt). If the page doesn't say the manager's name, the link alone is fine. If your city already has a list, add to that one.
4. **Propose it.** Press **Commit changes**, **Propose changes**, then **Create pull request**. A check opens every link and says which ones work and which to fix.

Once it's merged, everyone who searches your city gets those apartments too.

## Before you use it

- **Some rental sites forbid automated reading** and could block you for it. Craigslist and Rightmove are two, and both are on by default. Switch any site off under **Brief & sources**.
- **The Chrome extension reads in the browser you use every day,** so a site that objects could block that browser. It's off until you add it. It can open only those sites' search pages and Goldblum itself, and it never answers a check for you. If a site refuses, Goldblum leaves it alone.
- **Commutes are timetable estimates.** On 20 fresh test points in Chicago they were off by 1.3 minutes on average and 6.5 at worst. Driving times ignore traffic.
- **Nothing goes to me.** Your search stays on your computer. [What gets sent where](docs/guide.md#privacy-and-scraping).

## More

- [How each site is read](docs/collection.md) and [how commutes are timed](docs/routing.md)
- [Every command, and the rest of the settings](docs/guide.md)
- [The search that started it](docs/case-study.md)
- [Using it with Codex or another agent](docs/guide.md#with-codex-or-another-agent)

**Want to help?** The most useful thing you can do is [add your city](#add-your-city). If Goldblum helps you find a place, a star helps the next person find Goldblum.

MIT license. Travel times from [Transitous](https://transitous.org/) and [its sources](https://transitous.org/sources/), run by volunteers who [take donations](https://transitous.org/donate/). Map data © OpenStreetMap contributors. Listings belong to their sources.
