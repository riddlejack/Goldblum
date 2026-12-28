// Reads the result page a person's own browser is showing, for sites that only answer a browser. Page data only:
// it never clicks, signs in or touches a human check. Returns {check, refused, total, pages, homes:[...]}.
(() => {
  const clean = (v) => String(v ?? "").replace(/\s+/g, " ").trim();
  const host = location.hostname.replace(/^www\./, "");
  const text = document.body ? document.body.innerText.slice(0, 1500) : "";
  const shown = document.title + " " + text;
  if (/press & hold|are you a (robot|human)|might be a robot|verify (that )?you are|attention required|client challenge|unusual (traffic|activity)/i.test(shown)) return { check: true, homes: [] };
  if (/access denied|have been blocked/i.test(shown)) return { refused: true, homes: [] };   // Nobody is being asked anything, so there is nothing to wait for.
  const homes = [], pins = {};
  const key = (u) => { try { return new URL(u, location.href).pathname.replace(/\/$/, ""); } catch { return ""; } };
  const walk = (v) => {
    if (!v || typeof v !== "object") return;
    const at = v.url || v["@id"];   // Apartments.com names the home only in @id
    if (at && v.geo && v.geo.latitude) pins[key(at)] = [Number(v.geo.latitude), Number(v.geo.longitude), v.address || {}];
    Object.values(v).forEach(walk);
  };
  document.querySelectorAll('script[type="application/ld+json"]').forEach((s) => { try { walk(JSON.parse(s.textContent)); } catch { /* not data */ } });
  // "Studio: $1,119", "1 Bed $1,620+", "2 bds $3,525+": every size with its own starting price.
  const sizes = (words) => [...words.matchAll(/(studio|\d+)\s*(?:beds?|bds?|br)?\s*:?\s*\$([\d,]+)/gi)].map((m) => [/studio/i.test(m[1]) ? 0 : Number(m[1]), Number(m[2].replace(/,/g, ""))]);
  const add = (id, url, name, address, words, at, rows, extra) => homes.push({
    id, url: new URL(url, location.href).href.split("#")[0], name: clean(name), address: clean(address), lat: at ? at[0] : null, lon: at ? at[1] : null, sizes: rows,
    price: (words.replace(/\$[\d,]+\s*off\b/gi, "").match(/\$[\d,]+/) || [""])[0], beds: (words.match(/studio(?:\s*-\s*\d+)?|\d+(?:\s*-\s*\d+)?(?=\s*(?:beds?|bds?|br)\b)/i) || [""])[0],
    baths: (words.match(/[\d.]+(?:\s*-\s*[\d.]+)?(?=\s*(?:baths?|ba)\b)/i) || [""])[0], sqft: (words.match(/[\d,]+(?:\s*-\s*[\d,]+)?(?=\s*sq\.? ?ft)/i) || [""])[0], ...extra,
  });
  let total = null, pages = null;
  if (host === "redfin.com") {
    total = (text.match(/([\d,]+) rentals?/) || [])[1];
    // The page links only reach a few pages ahead; "Viewing page 2 of 149" is the real count.
    pages = Number((clean(document.body.innerText).match(/Viewing page \d+ of (\d+)/) || [])[1]) || Math.max(1, ...[...document.querySelectorAll('a[href*="/page-"]')].map((a) => Number((a.href.match(/page-(\d+)/) || [])[1]) || 1));
    const seen = new Set();
    document.querySelectorAll(".bp-Homecard,.HomeCardContainer").forEach((card) => {
      const link = card.querySelector('a[href*="/apartment/"],a[href*="/home/"],a[href*="/unit-"]');
      if (!link || seen.has(key(link.href))) return;
      seen.add(key(link.href));
      // The card opens with badges and the advert's own words, which can name a parking fee; the facts start at the price line.
      const lines = card.innerText.split("\n"), start = lines.findIndex((l) => /^\s*(?:(?:studio|\d+ bds?): |\$[\d,]+\+?(?:\/mo)?\s*$|\$[\d,]+\+?\/mo|contact for price)/i.test(l));
      const words = clean(lines.slice(Math.max(0, start)).join("\n")).replace(/ABOUT THIS HOME.*?\.\.\. ?/, ""), at = pins[key(link.href)];
      const where = at && at[2].streetAddress ? `${at[2].streetAddress}, ${at[2].addressLocality}, ${at[2].addressRegion} ${at[2].postalCode}` : "";
      add(key(link.href).split("/").pop(), link.href, (words.match(/(?:sq ft|\$[\d,]+)\s+([^|$]{3,80})\s\|/) || [])[1], where, words, at, sizes(words.split(" | ")[0].replace(/\$[\d,]+\+?\/mo/g, "")), { pets: /pets welcome|cats welcome|dogs welcome/i.test(words) || null });
    });
  } else if (host === "apartments.com") {
    total = (document.title.match(/([\d,]+) rentals/i) || [])[1] || (clean(document.querySelector('script[type="application/ld+json"]')?.textContent).match(/See all ([\d,]+)/) || [])[1];
    pages = Number((clean(document.querySelector(".pageRange")?.textContent).match(/of (\d+)/) || [])[1]) || 1;
    const seen = new Set();
    document.querySelectorAll("article.placard[data-listingid]").forEach((card) => {
      const link = card.querySelector("a.property-link");
      if (!link || seen.has(card.dataset.listingid)) return;
      seen.add(card.dataset.listingid);
      // Cards off the screen are not drawn yet, so innerText is empty there and textContent is not.
      const words = clean(card.innerText) || clean(card.textContent), address = card.querySelector(".property-address")?.getAttribute("title") || card.querySelector(".property-address")?.textContent;
      const boxes = [...card.querySelectorAll(".bedRentBox")].flatMap((b) => sizes(clean(b.innerText) || clean(b.textContent)));
      const name = card.querySelector(".property-title")?.getAttribute("title");
      // A single unit's card has no address line; its title is the address.
      add(card.dataset.listingid, link.href, name, address || (/^\d.*, [A-Z]{2} \d{5}$/.test(clean(name)) ? name : ""), words, pins[key(link.href)], boxes, {});
    });
  } else if (host === "zumper.com") {
    const lists = window.__PRELOADED_STATE__?.currentSearch?.listables;
    if (lists) {
      total = lists.matching; pages = Math.ceil(lists.matching / (lists.listables.length || 25));
      [...(lists.featured || []), ...lists.listables].forEach((h) => {
        const building = Boolean(h.building_id) && h.floorplan_count > 1;
        homes.push({ id: building ? "b" + h.building_id : String(h.listing_id), url: new URL(h.url, location.href).href, name: clean(h.building_name), building,
          address: `${h.address}, ${h.city}, ${h.state} ${h.zipcode || ""}`.trim(), lat: h.lat, lon: h.lng, sizes: building && h.min_bedrooms === h.max_bedrooms ? [[h.min_bedrooms, h.min_price]] : [],
          price: h.min_price ? "$" + h.min_price : "", beds: h.min_bedrooms === h.max_bedrooms ? String(h.min_bedrooms) : `${h.min_bedrooms}-${h.max_bedrooms}`,
          baths: h.min_bathrooms ? String(h.min_bathrooms + 0.5 * ((h.min_all_bathrooms || [])[1] || 0)) : "", sqft: h.min_square_feet && h.min_square_feet === h.max_square_feet ? String(h.min_square_feet) : "",
          available: h.date_available, parking: (h.building_amenity_tags || []).some((t) => /parking/i.test(t)) || null, pet_codes: h.pets });
      });
    }
  } else if (host === "zillow.com") {
    try {
      const state = JSON.parse(document.getElementById("__NEXT_DATA__").textContent).props.pageProps.searchPageState.cat1;
      total = state.searchList.totalResultCount; pages = state.searchList.totalPages;
      state.searchResults.listResults.forEach((h) => add(String(h.zpid || h.lotId), h.detailUrl, h.buildingName || h.statusText, [h.address, h.addressZipcode && !String(h.address).includes(h.addressZipcode) ? h.addressZipcode : ""].join(" "),
        `${h.price || ""} ${h.beds === 0 ? "studio" : h.beds ? h.beds + " bds" : ""} ${h.baths ? h.baths + " ba" : ""} ${h.area ? h.area + " sqft" : ""}`,
        h.latLong && h.latLong.latitude ? [h.latLong.latitude, h.latLong.longitude] : null,
        (h.units || []).filter((u) => !u.roomForRent && u.price).map((u) => [Number(u.beds) || 0, Number(String(u.price).replace(/[^\d]/g, ""))]), {}));
    } catch { /* the caller reports a page with no homes */ }
  }
  return { check: false, total: Number(String(total || "").replace(/,/g, "")) || null, pages, homes };
})()
