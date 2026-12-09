---
name: refresh-search
description: Refresh configured apartment sources, recheck shortlisted listing URLs, update rankings, and report actionable changes without sending external messages.
---

Use this skill for routine check-ins on an active Goldblum apartment search.

1. **Inspect current state.** Run `goldblum status --json` and `goldblum sources check`.
2. **Refresh sources with bounded requests.** Run `goldblum refresh`. Never treat missing rows after a failed or partial run as off-market. If browser gap work is authorized, run `goldblum assisted plan` and resume saved pages before opening new sources.
3. **Fill missing coordinates and recheck active shortlist.** Run `goldblum geocode-listings --limit 25` if new listings lack coordinates, then run `goldblum recheck` to verify live URLs on shortlisted, contacted, and tour-stage listings.
4. **Reroute only if needed, then rerank.** Run `goldblum route` only when new geocoded listings or destination changes made routes stale. Run `goldblum rank` to inspect updated scores, effective rents, and tiers.
5. **Report only what changed.** Highlight: new `contact_now` / `strong_next` matches, price drops or new concessions, shortlisted listings flagged `unavailable` by recheck, and upcoming tours or overdue follow-ups. Update stages with `goldblum pipeline <id> --stage ...` when the user reports replies or tours.

Rule: Draft landlord follow-ups or tour requests when helpful, but never send emails, submit forms, or book tours on the user's behalf. Use `--workspace PATH` before the subcommand when needed.
