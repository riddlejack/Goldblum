# Goldblum

**The rental sites in your city, in one list you can actually filter.**

[![52 Chicago apartments that fit three people's limits: photos and prices on the left, all of them on a map on the right, and filters for rent, bedrooms, bathrooms and commute across the top.](docs/assets/chicago.png)](https://riddlejack.github.io/Goldblum/demo/)

The apartment we signed was on page 13 of Redfin's recommended sort.

Looking for an apartment means searching eight sites, seeing the same places over and over, and still missing the one a small landlord only put on their own page. Goldblum reads the sites for you, merges the repeats, and shows you one list. Then you filter by what matters: rent, beds, baths, move-in date, or how long everyone's commute is.

**On December 28, 2026 it found about 28,000 different listings in Chicago.** [Browse that day's list](https://riddlejack.github.io/Goldblum/demo/), with nothing to install. It has facts and links; the photos above appear when you run your own search.

Free, open source, no account. It runs on your own computer, Mac, Windows or Linux.

*Life, uh, finds a lease.*

## Search your city

**With Claude Code** (2.1.275 or later):

```
/plugin install goldblum --marketplace riddlejack/Goldblum
```

Then say "find me an apartment".

**Without it**, install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```sh
uv tool install git+https://github.com/riddlejack/Goldblum

goldblum find "Austin, TX" --beds 3 --budget 1100
```

Apartments appear as each site answers. That Austin search took about 4 minutes.

**Zillow, Realtor.com, Redfin and RentCafe** answer only a real browser. Press **Read them in my Chrome** on the search form and Goldblum sets up a small extension that turns their pages for you. If a site asks whether you're human, you answer, and the search carries on.

Some rental sites forbid automated reading, so [read this first](#before-you-use-it).

## What you get

- **One list.** The same apartment on four sites is one card, with a link to each.
- **The small landlords too.** Goldblum found apartments on 139 Chicago property managers' own sites. 850 of the listings were nowhere else.
- **Everyone's commute.** Give each roommate a workplace and a limit, and see only the places that work for all of you.
- **Fewer bad leads.** It marks single rooms, short stays, and prices far below what another site asks for the same address.
- **Honest gaps.** If a listing leaves out the bathrooms, it's kept under "might fit", with what to check.
- **It keeps looking.** `goldblum watch` messages you on Discord, Slack, Telegram or ntfy when a new place fits or a price drops.
- **Roommates get a say.** Send them one page. They tap the ones they like.

<img src="docs/assets/one-home.png" width="430" alt="One Chicago apartment found on four sites: twelve photos, the rent split three ways, and a link to each listing.">

## Does it really find everything?

No, but close. I picked 50 Chicago listings at random from Craigslist, Redfin, Domu, Apartments.com and managers' own sites, before looking at what Goldblum had found. **It had 46 of them.** With a sample that small, the true share could be anywhere from 81% to 97%, and the test had none from Zillow, Realtor.com, Zumper or RentCafe. [How I tested it, and what the 28,000 counts](docs/how-complete.md).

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
