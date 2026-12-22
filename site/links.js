/* Pure helpers for the public page: rental-site links, the ready-made command, the share fragment, time zones.
 * Loads as a plain script (window.GoldblumLinks) or with require(). */
(function (root) {
  "use strict";

  const KM_PER_MILE = 1.609344;

  /* Rental sites that can open on one spot, checked by hand in December 2026. `rent` is for the whole home.
   * area = {lat, lon, name, city, country}; want = {beds, rent, km}; redfin = "29470/IL/Chicago" where we know it. */
  function rentalLinks(area, want) {
    const { lat, lon } = area;
    const km = want.km || 1.6;
    const dLat = km / 111.32;
    const dLon = dLat / Math.cos((lat * Math.PI) / 180);
    const [south, north] = [lat - dLat, lat + dLat].map((v) => Number(v.toFixed(4)));
    const [west, east] = [lon - dLon, lon + dLon].map((v) => Number(v.toFixed(4)));
    const beds = Number(want.beds) || 0;
    const rent = Math.round(Number(want.rent)) || 0;
    const links = [];

    const craigslist = new URLSearchParams({ cat: "apa", lat: lat.toFixed(4), lon: lon.toFixed(4), radius: (km / KM_PER_MILE).toFixed(1) });
    if (rent) craigslist.set("max_price", rent);
    if (beds) craigslist.set("min_bedrooms", beds);
    links.push({ name: "Craigslist", url: `https://www.craigslist.org/search/apa?${craigslist}` });

    if (area.country === "US" || area.country === "CA") {
      const off = { value: false };
      const filterState = { fr: { value: true }, fsba: off, fsbo: off, nc: off, cmsn: off, auc: off, fore: off };
      if (rent) filterState.mp = { max: rent };
      if (beds) filterState.beds = { min: beds };
      const state = { isMapVisible: true, mapBounds: { west, east, south, north }, filterState, isListVisible: true };
      links.unshift({ name: "Zillow", url: `https://www.zillow.com/homes/for_rent/?searchQueryState=${encodeURIComponent(JSON.stringify(state))}` });
    }
    if (area.redfin) {
      const filters = [];
      if (beds) filters.push(`min-beds=${beds}`);
      if (rent) filters.push(`max-price=${rent / 1000}k`);
      filters.push(`viewport=${north}:${south}:${east}:${west}`);
      links.splice(1, 0, { name: "Redfin", url: `https://www.redfin.com/city/${area.redfin}/apartments-for-rent/filter/${filters.join(",")}` });
    }
    if (area.country === "GB" && area.name) {
      const q = new URLSearchParams({ term: [area.name, area.city].filter(Boolean).join(", ") });
      if (rent) q.set("prices_max", rent);
      if (beds) q.set("bedrooms_min", beds);
      links.unshift({ name: "OpenRent", url: `https://www.openrent.co.uk/properties-to-rent/?${q}` });
    }
    if (area.country === "DE") {
      const q = new URLSearchParams({
        centerofsearchaddress: `${area.city || area.name || ""};;;;;`,
        geocoordinates: `${lat.toFixed(4)};${lon.toFixed(4)};${km.toFixed(1)}`,
      });
      if (rent) q.set("price", `-${rent}.0`);
      if (beds) q.set("numberofrooms", `${beds}.0-`);
      links.unshift({ name: "ImmoScout24", url: `https://www.immobilienscout24.de/Suche/radius/wohnung-mieten?${q}` });
    }
    return links;
  }

  /* Text typed by a visitor, or carried in by a shared link, ends up in a command someone pastes into a shell. Keep
   * only what a name or an address needs, so nothing in it can close the quote or start another command. */
  function shellSafe(text) {
    return String(text || "").replace(/[^\p{L}\p{M}\p{N} .,'#&/()+-]/gu, " ").replace(/\s+/g, " ").trim().slice(0, 120);
  }

  function findCommand(city, people, want) {
    const parts = [`goldblum find "${shellSafe(city) || "Your city"}"`];
    if (want.beds) parts.push(`--beds ${Number(want.beds)}`);
    if (want.budget) parts.push(`--budget ${Math.round(Number(want.budget))}`);
    if (people.length !== Number(want.beds)) parts.push(`--people ${people.length}`);
    people.forEach((person, i) => {
      // a colon ends the name and a comma ends the place, so neither may appear inside them
      const name = shellSafe(person.name).replace(/,/g, " ").trim() || `Person ${i + 1}`;
      const place = shellSafe(person.place) || "work address";
      parts.push(`--work "${name}: ${place}, ${Math.round(person.cap)} min, ${person.mode}"`);
    });
    return parts.join(" \\\n  ");
  }

  /* The command for what is typed right now. The city is only known once every workplace has been looked up: until then
   * it may be the city of a workplace that has since been typed over, so the command asks for it instead. */
  function commandFor(state) {
    const typed = (p) => String(p.place || "").trim();
    const settled = (p) => !typed(p) || typed(p) === String(p.asked || "").trim();
    const people = state.people.map((p) => {
      const place = typed(p);
      const city = settled(p) && p.city && !place.toLowerCase().includes(p.city.toLowerCase()) ? p.city : "";
      return { ...p, place: place && city ? `${place}, ${city}` : place };
    });
    const city = state.people.every(settled) ? [state.city, state.region].filter(Boolean).join(", ") : "";
    return findCommand(city, people, { beds: state.beds, budget: state.budget });
  }

  /* The whole page state after the # of its own address. Browsers never send that part to a server. */
  function toFragment(state) {
    const q = new URLSearchParams();
    if (state.city) q.set("city", state.city);
    if (state.country) q.set("cc", state.country);
    if (state.region) q.set("st", state.region);
    for (const p of state.people) {
      const at = Number.isFinite(p.lat) ? `${p.lat.toFixed(4)},${p.lon.toFixed(4)}` : "";
      q.append("p", [p.name, p.place, at, p.cap, p.mode].map((v) => String(v).replace(/~/g, "-")).join("~"));
    }
    if (state.beds) q.set("beds", state.beds);
    if (state.budget) q.set("budget", state.budget);
    if (state.spot) q.set("at", `${state.spot.lat.toFixed(4)},${state.spot.lon.toFixed(4)}`);
    return q.toString();
  }

  const point = (text) => {
    const [lat, lon] = String(text || "").split(",").map(Number);
    return text && Math.abs(lat) <= 85 && Math.abs(lon) <= 180 ? { lat, lon } : null;
  };

  function fromFragment(text) {
    const q = new URLSearchParams(String(text || "").replace(/^#/, ""));
    const people = q.getAll("p").slice(0, 6).map((row) => {
      const [name = "", place = "", at = "", cap = "", mode = ""] = row.split("~");
      return {
        name: name.slice(0, 40), place: place.slice(0, 160), ...point(at),
        cap: Math.min(75, Math.max(10, Math.round(Number(cap)) || 40)),
        mode: ["transit", "bike", "walk"].includes(mode) ? mode : "transit",
      };
    });
    if (!people.length) return null;
    const whole = (key) => Math.max(0, Math.round(Number(q.get(key))) || 0);
    return {
      city: (q.get("city") || "").slice(0, 80), country: (q.get("cc") || "").slice(0, 2).toUpperCase(),
      region: (q.get("st") || "").slice(0, 60), people, beds: Math.min(9, whole("beds")), budget: Math.min(1e6, whole("budget")), spot: point(q.get("at")),
    };
  }

  /* "9:00" needs the workplace's time zone and the geocoder does not give one. Countries with one zone, then states
   * by their main zone, then the sun: 15 degrees an hour. An hour's error still lands in the morning peak. */
  const COUNTRY_ZONES = {
    GB: "Europe/London", IE: "Europe/Dublin", PT: "Europe/Lisbon", DE: "Europe/Berlin", FR: "Europe/Paris", ES: "Europe/Madrid",
    IT: "Europe/Rome", NL: "Europe/Amsterdam", BE: "Europe/Brussels", CH: "Europe/Zurich", AT: "Europe/Vienna", PL: "Europe/Warsaw",
    CZ: "Europe/Prague", SK: "Europe/Bratislava", HU: "Europe/Budapest", DK: "Europe/Copenhagen", SE: "Europe/Stockholm",
    NO: "Europe/Oslo", FI: "Europe/Helsinki", EE: "Europe/Tallinn", LV: "Europe/Riga", LT: "Europe/Vilnius", GR: "Europe/Athens",
    RO: "Europe/Bucharest", BG: "Europe/Sofia", HR: "Europe/Zagreb", SI: "Europe/Ljubljana", RS: "Europe/Belgrade",
    LU: "Europe/Luxembourg", UA: "Europe/Kyiv", TR: "Europe/Istanbul", IL: "Asia/Jerusalem", JP: "Asia/Tokyo", KR: "Asia/Seoul",
    SG: "Asia/Singapore", HK: "Asia/Hong_Kong", TW: "Asia/Taipei", IN: "Asia/Kolkata", TH: "Asia/Bangkok", NZ: "Pacific/Auckland",
    ZA: "Africa/Johannesburg", AR: "America/Argentina/Buenos_Aires", CO: "America/Bogota", PE: "America/Lima", CL: "America/Santiago",
  };
  const STATE_ZONES = { // [zone, state codes, state names]
    US: [
      ["America/New_York", "ct dc de fl ga in ky me md ma mi nh nj ny nc oh pa ri sc vt va wv", "connecticut|district of columbia|delaware|florida|georgia|indiana|kentucky|maine|maryland|massachusetts|michigan|new hampshire|new jersey|new york|north carolina|ohio|pennsylvania|rhode island|south carolina|vermont|virginia|west virginia"],
      ["America/Chicago", "al ar il ia ks la mn ms mo ne nd ok sd tn tx wi", "alabama|arkansas|illinois|iowa|kansas|louisiana|minnesota|mississippi|missouri|nebraska|north dakota|oklahoma|south dakota|tennessee|texas|wisconsin"],
      ["America/Denver", "co id mt nm ut wy", "colorado|idaho|montana|new mexico|utah|wyoming"],
      ["America/Phoenix", "az", "arizona"],
      ["America/Los_Angeles", "ca nv or wa", "california|nevada|oregon|washington"],
      ["Pacific/Honolulu", "hi", "hawaii"],
      ["America/Anchorage", "ak", "alaska"],
    ],
    CA: [
      ["America/Toronto", "on qc", "ontario|quebec|qu\u00e9bec"],
      ["America/Vancouver", "bc", "british columbia"],
      ["America/Edmonton", "ab", "alberta"],
      ["America/Winnipeg", "mb", "manitoba"],
      ["America/Regina", "sk", "saskatchewan"],
      ["America/Halifax", "ns nb pe", "nova scotia|new brunswick|prince edward island"],
    ],
    AU: [
      ["Australia/Sydney", "nsw act", "new south wales|australian capital territory"],
      ["Australia/Melbourne", "vic", "victoria"],
      ["Australia/Brisbane", "qld", "queensland"],
      ["Australia/Adelaide", "sa", "south australia"],
      ["Australia/Perth", "wa", "western australia"],
      ["Australia/Hobart", "tas", "tasmania"],
    ],
  };

  function zoneFor(country, state, lon) {
    if (COUNTRY_ZONES[country]) return COUNTRY_ZONES[country];
    const wanted = String(state || "").toLowerCase();
    for (const [zone, codes, names] of STATE_ZONES[country] || []) {
      if (codes.split(" ").includes(wanted) || names.split("|").includes(wanted)) return zone;
    }
    const hours = Math.round(lon / 15);
    return hours ? `Etc/GMT${hours > 0 ? "-" : "+"}${Math.abs(hours)}` : "Etc/GMT"; // the Etc names run backwards
  }

  const api = { rentalLinks, shellSafe, findCommand, commandFor, toFragment, fromFragment, zoneFor };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.GoldblumLinks = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
