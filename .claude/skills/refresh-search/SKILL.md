---
name: refresh-search
description: Refresh configured apartment sources, recheck shortlisted listing URLs, update rankings, and report actionable changes without sending external messages.
---

Use this skill for routine check-ins on an active Goldblum apartment search.

1. **Inspect current state.** Run `goldblum status --json` and `goldblum sources check`.
2. **Refresh sources with bounded requests.** Run `goldblum find --json`, which collects, places new homes, times only those, and reranks. Never treat missing rows after a failed or partial run as off-market. If browser gap work is authorized, run `goldblum assisted plan` and resume saved pages before opening new sources.
3. **Recheck the active shortlist.** Run `goldblum recheck` to verify live URLs on shortlisted, contacted, and tour-stage listings.
4. **Rerank.** Run `goldblum rank` to inspect updated scores, effective rents, and tiers. Run `goldblum route` only to time every home again from scratch.
5. **Report only what changed.** Highlight: new `contact_now` / `strong_next` matches, price drops or new concessions, shortlisted listings flagged `unavailable` by recheck, and upcoming tours or overdue follow-ups. Update stages with `goldblum pipeline <id> --stage ...` when the user reports replies or tours.

Rule: Draft landlord follow-ups or tour requests when helpful, but never send emails, submit forms, or book tours on the user's behalf. Use `--workspace PATH` before the subcommand when needed.

To keep checking without an agent, the user can run `goldblum watch --every 30m --notify URL` (ntfy topic, Discord or Slack webhook, Telegram sendMessage link, or any JSON endpoint), or `goldblum watch --once` from cron. The first run is silent; later runs report only new homes that pass every limit and price drops on passing homes. Treat the notify URL as a secret.
