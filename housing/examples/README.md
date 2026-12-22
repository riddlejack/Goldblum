# Example data and attribution

`listings.json` contains 42 invented listings of 38 invented homes: made-up streets, rents and facts. Three homes are listed on more than one site, one is priced far too low on purpose, and some are beaten by a better home in the same list. `household.json` contains invented people who commute to public landmarks. These authored examples use the repository's MIT license.

`routes.json` holds estimated commutes for those homes on Tuesday, January 5, 2027. Transit minutes start from one real timetable answer per workplace from [Transitous](https://transitous.org/sources/), fetched on December 22, 2026 and turned into door-to-door minutes with the same arithmetic as the map (`housing/web/reach.js`). Walking and cycling come from straight-line distance. **The bad-day minutes are invented** to show the feature. None of this predicts a current journey.

Route inputs and attribution:

- Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), under ODbL.
- Timetables through Transitous, which lists every agency's feed and licence on [its sources page](https://transitous.org/sources/). For Chicago these include the Chicago Transit Authority, Metra and Pace.

No transit agency sponsors, operates, or endorses this project, and no raw timetable files are included. The source providers retain their rights; the software license does not relicense their data.

The request fingerprint in `routes.json` ties the times to the bundled homes and household, so changing a workplace marks them out of date.
