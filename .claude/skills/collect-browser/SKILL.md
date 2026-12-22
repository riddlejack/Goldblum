---
name: collect-browser
description: Collect apartment result cards from public browser-rendered portals and local manager pages in any city into Goldblum's private assisted ledger.
---

Read `docs/browser-collection.md`, then run `goldblum assisted plan` in the user's private workspace. Resume saved pagination first; otherwise choose an untouched browser source (portal or local property manager) that adds coverage in the user's city.

1. **Open the public search page and apply visible filters.** Open the entry's `resume_url`: it holds only the limits in `source.filters_in_url`, so set the rest on the page. Record only filters you visibly verified in `criteria`, or use `{"scope":"unfiltered"}`.
2. **Extract cards in one DOM batch.** Run `goldblum assisted script --source ID --recipe domu|compass|apartments|zillow|apartmentlist|rentcafe|redfin|generic --search-url ORIGINAL_URL --options OPTIONS.json`. Evaluate the emitted pure DOM function on the rendered page and save the returned JSON locally. For any local portal or manager site without a built-in recipe, inspect its DOM once and pass selectors in `OPTIONS.json` with `--recipe generic`.
3. **Import and resume.** Keep the original filtered `search_url` and `criteria` across pages; record the exact visited URL in `pages_visited`. Import with `goldblum assisted import capture.json`, re-run `goldblum assisted plan`, and continue from `next_url`.
4. **Preserve honest grain and unknowns.** Leave unknown fields `null`. A rent range or "starting at" price is not exact unit rent. Record concessions (`concession_months`, `concession_text`) only when explicitly stated on the page. Leave status `partial` while pages or lazy-loaded cards remain; never claim citywide completeness.
5. **Respect access boundaries.** Never log in, solve CAPTCHAs, or bypass human-verification checks. Record a status-only `blocked` capture when stopped. Existing inventory survives every failure.
