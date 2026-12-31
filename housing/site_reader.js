// Reads the result page a person's own browser is showing, for sites that only answer a browser. Page data only:
// it never clicks, signs in or touches a human check. Returns {check, refused, total, pages, homes:[...]}.
(() => {
  const clean = (v) => String(v ?? "").replace(/\s+/g, " ").trim();
  const host = location.hostname.replace(/^www\./, "");
  const text = document.body ? (document.body.innerText || "").slice(0, 1500) : "";
  const shown = document.title + " " + text;
  if (/press & hold|are you a (robot|human)|might be a robot|verify (that )?you are|attention required|client challenge|unusual (traffic|activity)/i.test(shown)) return { check: true, homes: [] };
  if (/access (?:to this (?:page|site) (?:has been |is )?)?denied|have been blocked|403 forbidden|do not have permission to access/i.test(shown)) return { refused: true, homes: [] };   // Nobody is being asked anything, so there is nothing to wait for.
  if (host === "realtor.com" && document.querySelector('.disclaimer')?.textContent.includes("unblockrequest@realtor.com")) return { refused: true, homes: [] };
  const homes = [], pins = {};
  let short = false; // whether the page shows more homes than it has loaded so far
  const zumperStore = () => {
    const root = [...document.querySelectorAll("*")].find((e) => Object.keys(e).some((k) => k.startsWith("__reactContainer")));
    const queue = root ? [root[Object.keys(root).find((k) => k.startsWith("__reactContainer"))]] : [];
    for (let n = 0; queue.length && n < 2000; n += 1) {
      const at = queue.shift();
      const store = at?.memoizedProps?.store || at?.memoizedProps?.value?.store;
      if (store?.getState) return store.getState();
      if (at) queue.push(at.child, at.sibling);
    }
    return null;
  };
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
  // The picture the site itself put on the card. Pages draw some of them only once they scroll into view.
  const photosIn = (card) => [...new Set([...(card?.querySelectorAll("img") || [])].map((img) => img.currentSrc || img.src || img.dataset.src || "").filter((src) => /^https:/.test(src) && !/\.svg(?:\?|$)/.test(src)))];
  let total = null, pages = null, next = null, search = null;
  if (host === "redfin.com") {
    total = (text.match(/([\d,]+) rentals?/) || [])[1];
    // The page links only reach a few pages ahead; "Viewing page 2 of 149" is the real count.
    pages = Number((clean(document.body.innerText).match(/Viewing page \d+ of (\d+)/) || [])[1]) || Math.max(1, ...[...document.querySelectorAll('a[href*="/page-"]')].map((a) => Number((a.href.match(/page-(\d+)/) || [])[1]) || 1));
    // Redfin's cards draw three photos, but its page data says how many each home has, and their addresses only differ by a number.
    const ranges = {};
    for (const script of document.scripts) {
      if (!script.textContent.includes("photoRanges")) continue;
      const data = script.textContent.replace(/\\n/g, " ").replace(/\\"/g, '"');
      for (const [, list, id] of data.matchAll(/"photoRanges":\s*(\[[^\]]*\])(?:(?!"photoRanges")[^])*?"rentalId":\s*"([0-9a-f-]{36})"/g)) {
        try { ranges[id] = JSON.parse(list); } catch { /* not data */ }
      }
    }
    const redfinPhotos = (card) => {
      const drawn = photosIn(card);
      const id = (drawn.join(" ").match(/\/photo\/rent\/([0-9a-f-]{36})\//) || [])[1];
      const every = (ranges[id] || []).flatMap((r) => Array.from({ length: Math.max(0, Math.min(40, r.endPos - r.startPos + 1)) || 0 }, (_, n) => `https://ssl.cdn-redfin.com/photo/rent/${id}/islphoto/genIsl.${r.startPos + n}_${r.version}.webp`));
      return every.length > drawn.length ? every : drawn;
    };
    const seen = new Set();
    document.querySelectorAll(".bp-Homecard,.HomeCardContainer").forEach((card) => {
      const link = card.querySelector('a[href*="/apartment/"],a[href*="/home/"],a[href*="/unit-"]');
      if (!link || seen.has(key(link.href))) return;
      seen.add(key(link.href));
      // The card opens with badges and the advert's own words, which can name a parking fee; the facts start at the price line.
      const lines = card.innerText.split("\n"), start = lines.findIndex((l) => /^\s*(?:(?:studio|\d+ bds?): |\$[\d,]+\+?(?:\/mo)?\s*$|\$[\d,]+\+?\/mo|contact for price)/i.test(l));
      const words = clean(lines.slice(Math.max(0, start)).join("\n")).replace(/ABOUT THIS HOME.*?\.\.\. ?/, ""), at = pins[key(link.href)];
      const where = at && at[2].streetAddress ? `${at[2].streetAddress}, ${at[2].addressLocality}, ${at[2].addressRegion} ${at[2].postalCode}` : "";
      add(key(link.href).split("/").pop(), link.href, (words.match(/(?:sq ft|\$[\d,]+)\s+([^|$]{3,80})\s\|/) || [])[1], where, words, at, sizes(words.split(" | ")[0].replace(/\$[\d,]+\+?\/mo/g, "")), { pets: /pets welcome|cats welcome|dogs welcome/i.test(words) || null, photo: photosIn(card)[0] || null, photos: redfinPhotos(card) });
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
      add(card.dataset.listingid, link.href, name, address || (/^\d.*, [A-Z]{2} \d{5}$/.test(clean(name)) ? name : ""), words, pins[key(link.href)], boxes, {room: /\broom for rent\b/i.test(words)});
    });
  } else if (host === "realtor.com") {
    total = clean(document.querySelector('[data-testid="total-results"]')?.textContent);
    const pager = document.querySelector('[data-testid="pagination"]');
    const links = [...(pager?.querySelectorAll('a[href]') || [])];
    const current = Number((location.pathname.match(/\/pg-(\d+)$/) || [])[1]) || 1;
    pages = Math.max(current, ...links.map((a) => Number((a.getAttribute("href").match(/\/pg-(\d+)$/) || [])[1]) || 1));
    next = links.find((a) => a.getAttribute("aria-label") === "Go to next page")?.href || null;
    const records = new Map();
    document.querySelectorAll('script[type="application/ld+json"]').forEach((script) => {
      try {
        const payload = JSON.parse(script.textContent);
        const entry = (Array.isArray(payload) ? payload : [payload]).find((item) => item["@type"] === "CollectionPage");
        for (const item of entry?.mainEntity?.itemListElement || []) {
          if (item.url) records.set(key(item.url), {item, url: item.url});
        }
      } catch { /* another script may contain the list */ }
    });
    document.querySelectorAll('[data-testid="property-list"] [data-testid="property-card"]').forEach((card) => {
      const link = card.querySelector('a[href^="/rentals/details/"],a[href*="realtor.com/rentals/details/"]');
      if (!link) return;
      const path = key(link.href);
      records.set(path, {...records.get(path), card, url: link.href});
    });
    for (const [path, {item, card, url}] of records) {
      const entity = item?.mainEntity;
      const lines = [...(card?.querySelectorAll('[class*="tov_ellipsis"][class*="max-w_100%"]') || [])]
        .map((line) => clean(line.textContent)).filter(Boolean);
      const last = lines.at(-1) || "";
      const building = /,\s*[A-Z]{2}(?:\s+\d{5})?$/.test(last) && last.split(",").length >= 3;
      const address = item?.name || (building ? last : lines.slice(-2).join(", "));
      const meta = (field) => clean(card?.querySelector(`[data-testid="property-meta-${field}"] [data-testid="meta-value"]`)?.textContent);
      const finite = (v) => /^(?:\d+|\d*\.\d+)$/.test(clean(v)) ? clean(v) : "";
      const priceField = clean(card?.querySelector('[data-rui="Price"]')?.textContent);
      const price = (priceField.match(/\$[\d,]+/) || [])[0] || (finite(item?.offers?.price) ? `$${item.offers.price}` : "");
      const priceLabel = priceField && priceField !== price ? priceField : "";
      const facts = entity?.floorSize;
      add(path.split("_").at(-1), url, building ? lines.at(-2) : "", address, "", pins[path], [], {
        building, property_facts: true, price, price_label: priceLabel,
        // The page's own list names a thumbnail for every home; the cards show the same picture at this size.
        photo: String([].concat(item?.image || [])[0] || "").replace(/s\.jpg$/, "od-w480_h360.webp") || photosIn(card)[0] || null,
        photos: photosIn(card),
        beds: meta("beds") || finite(entity?.numberOfBedrooms),
        baths: meta("baths") || finite(entity?.numberOfBathroomsTotal),
        sqft: meta("sqft") || (facts?.unitCode === "FTK" ? finite(facts.value) : ""),
      });
    }
  } else if (host === "rentcafe.com") {
    const label = document.querySelector(".rental-count")?.textContent || document.querySelector("#searchResultTitle")?.getAttribute("aria-label");
    total = (clean(label).match(/([\d,]+) Rentals? Available/i) || [])[1];
    pages = Math.max(1, ...[...document.querySelectorAll('#paginationContainer a[aria-label^="Page "]')]
      .map((a) => Number(a.getAttribute("aria-label").slice(5)) || 1));
    const seen = new Set();
    document.querySelectorAll("#listings article.listing-details").forEach((card) => {
      const link = card.querySelector(".listing-name a[href]");
      const id = card.dataset.value;
      if (!link || !id || seen.has(id)) return;
      seen.add(id);
      const address = card.querySelector(".listing-address");
      const part = (name) => clean(address?.querySelector(`[itemprop="${name}"]`)?.textContent);
      const cityState = [part("addressRegion"), part("postalCode")].filter(Boolean).join(" ");
      const where = [part("streetAddress"), part("addressLocality"), cityState].filter(Boolean).join(", ");
      const prices = [...card.querySelectorAll(".listing-bed-price .listing-bed")].flatMap((bed) => {
        const label = clean(bed.textContent);
        const number = label.match(/^(\d+)\s*(?:bds?|beds?)$/i);
        const amount = clean(bed.parentElement.querySelector(".listing-price")?.textContent).match(/^\$([\d,]+)/);
        if (!/^studio$/i.test(label) && !number) return [];
        return [[number ? Number(number[1]) : 0, amount ? Number(amount[1].replace(/,/g, "")) : null]];
      });
      const priceText = clean(card.querySelector(".listing-bed-price")?.textContent);
      add(id, link.href, link.textContent, where, prices.length ? "" : priceText, pins[key(link.href)], prices, {building: true, photo: photosIn(card)[0] || null, photos: photosIn(card)});
    });
  } else if (host === "zumper.com") {
    let lists = window.__PRELOADED_STATE__?.currentSearch?.listables;
    if (!lists) {
      // A read-only browser bridge can see the inline search data, but not the site's JavaScript globals.
      const prefix = "window.__PRELOADED_STATE__ = ";
      const script = [...document.scripts].find((s) => s.textContent.includes(prefix));
      const payload = script?.textContent.split(prefix)[1]?.split(/;\s*window\./)[0].replace(/;\s*$/, "");
      try { lists = JSON.parse(payload).currentSearch?.listables; } catch { /* no listing state */ }
    }
    if (lists) {
      total = lists.matching;
      const current = Number(new URLSearchParams(location.search).get("page")) || 1;
      const showing = clean(document.body.innerText).match(/Showing ([\d,]+)\s*[-–]\s*([\d,]+) of [\d,]+ results/i);
      const count = (v) => Number(v.replace(/,/g, ""));
      const pageSize = showing && (current === 1 ? count(showing[2]) : (count(showing[1]) - 1) / (current - 1));
      // The page arrives with its first 25 homes and fetches the rest at the first scroll. Those are only in its own data store.
      const due = pageSize ? Math.min(pageSize, lists.matching - pageSize * (current - 1)) : 0;
      if (lists.listables.length < due) {
        const full = zumperStore()?.currentSearch?.listables;
        if (full?.listables?.length > lists.listables.length) lists = { ...lists, featured: full.featured, listables: full.listables };
      }
      short = lists.listables.length < due * 0.9; // homes let in the last minute leave a page a little under
      if (short) window.dispatchEvent(new Event("scroll")); // so that the next look finds them
      pages = Math.ceil(lists.matching / (pageSize || lists.listables.length || 25));
      [...(lists.featured || []), ...lists.listables].forEach((h) => {
        const building = Boolean(h.building_id) && h.floorplan_count > 1;
        homes.push({ id: building ? "b" + h.building_id : String(h.listing_id), url: new URL(h.url, location.href).href, name: clean(h.building_name), building,
          address: `${h.address}, ${h.city}, ${h.state} ${h.zipcode || ""}`.trim(), lat: h.lat, lon: h.lng, sizes: building && h.min_bedrooms === h.max_bedrooms ? [[h.min_bedrooms, h.min_price]] : [],
          price: h.min_price ? "$" + h.min_price : "", beds: h.min_bedrooms === h.max_bedrooms ? String(h.min_bedrooms) : `${h.min_bedrooms}-${h.max_bedrooms}`,
          baths: h.min_bathrooms ? String(h.min_bathrooms + 0.5 * ((h.min_all_bathrooms || [])[1] || 0)) : "", sqft: h.min_square_feet && h.min_square_feet === h.max_square_feet ? String(h.min_square_feet) : "",
          available: h.date_available, parking: (h.building_amenity_tags || []).some((t) => /parking/i.test(t)) || null, pet_codes: h.pets, photo: (h.media || []).find((m) => m.mediaType === 1)?.url || (h.image_ids?.[0] ? `https://img.zumpercdn.com/${h.image_ids[0]}/1280x960` : null),
          photos: (h.image_ids || []).map((id) => `https://img.zumpercdn.com/${id}/1280x960`) });
      });
    }
  } else if (host === "zillow.com") {
    try {
      const { cat1: state, queryState } = JSON.parse(document.getElementById("__NEXT_DATA__").textContent).props.pageProps.searchPageState;
      if (queryState) search = { regionSelection: queryState.regionSelection, mapBounds: queryState.mapBounds };
      total = state.searchList.totalResultCount; pages = state.searchList.totalPages;
      state.searchResults.listResults.forEach((h) => {
        // "Dwight Lofts, 626 S Clark St, Chicago" names the building first, and "1860 S Komensky, 1860 S Komensky Ave, Chicago" says the street twice.
        const [, first, street] = clean(h.address).match(/^([^,]+),\s*(\d+ [^,]+,.*)$/) || [null, "", clean(h.address)];
        add(String(h.zpid || h.lotId), h.detailUrl, h.buildingName || (street.startsWith(first) ? "" : first), [street, h.addressZipcode && !street.includes(h.addressZipcode) ? h.addressZipcode : ""].join(" "),
        `${h.price || ""} ${h.beds === 0 ? "studio" : h.beds ? h.beds + " bds" : ""} ${h.baths ? h.baths + " ba" : ""} ${h.area ? h.area + " sqft" : ""}`,
        h.latLong && h.latLong.latitude ? [h.latLong.latitude, h.latLong.longitude] : null,
        (h.units || []).filter((u) => !u.roomForRent && u.price).map((u) => [Number(u.beds) || 0, Number(String(u.price).replace(/[^\d]/g, ""))]), { photo: h.imgSrc || null,
          photos: (h.carouselPhotosComposable?.photoData || []).map((p) => String(h.carouselPhotosComposable.baseUrl || "").replace("{photoKey}", p.photoKey)).filter((u) => /^https:/.test(u)) });
      });
    } catch { /* the caller reports a page with no homes */ }
  }
  return { check: false, ...(short && {short}), total: Number(String(total || "").replace(/,/g, "")) || null, pages, homes, ...(next && {next}), ...(search && {search}) };
})()
