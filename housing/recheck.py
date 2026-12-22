"""Bounded live-status recheck for shortlisted and active apartment listings."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from . import collectors
from .config import load_config
from .store import now

MAX_CHECK_CHARS = 512 * 1024
UNAVAILABLE_MARKERS = (
    "no longer available",
    "listing has been removed",
    "listing is no longer active",
    "off market",
    "this property is not available",
    "this posting has expired",
    "this posting has been deleted",
    "page not found",
)
BLOCKED_MARKERS = (
    "verify you are human",
    "attention required! | cloudflare",
    "captcha",
    "access denied",
)


class Visitor:
    """Opens ad pages under the collectors' rules: robots.txt, the chosen user agent and a pause between requests to a site."""

    def __init__(self, config: dict[str, Any] | None = None, timeout: int = 15) -> None:
        config = config or {}
        self.settings = config.get("collection")
        self.sources = {source["id"]: source for source in config.get("sources") or []}
        self.timeout = timeout
        self.robots: dict[str, collectors.Robots] = {}
        self.visited: set[str] = set()

    def _pause(self, site: str, delay: float = 0.0) -> None:
        if site in self.visited:
            collectors._sleep(max(delay, collectors.PAGE_DELAY))
        self.visited.add(site)

    def fetch(self, url: str, source_id: str | None = None) -> tuple[int, str]:
        """Return the page's status and text, or status 0 with the reason it was not opened."""
        respect, agent = collectors._access_settings(self.sources.get(source_id) or {}, self.settings)
        for _ in range(collectors.MAX_REDIRECTS + 1):
            site, delay = urlsplit(url).netloc.lower(), 0.0
            if respect:
                if site not in self.robots:
                    self._pause(site)
                allowed, message, _used, delay = collectors._robots_permission(url, self.timeout, agent, self.robots)
                if not allowed:
                    return 0, f"Not opened: {message}"
            self._pause(site, delay)
            page = collectors._fetch_url(url, self.timeout, accept="text/html,*/*;q=0.5", user_agent=agent)
            if not (page.location and 300 <= page.status < 400):
                return page.status, page.body.decode("utf-8", errors="replace")[:MAX_CHECK_CHARS] if page.status else page.error
            if not collectors._same_site(page.location, url):
                return 0, "Not opened: the ad now redirects to another site"
            url = page.location
        return 0, "Not opened: too many redirects"


def check_listing_url(url: str, *, visitor: Visitor | None = None, source_id: str | None = None) -> dict[str, Any]:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"live_status": "error", "http_status": 0, "detail": "Invalid HTTP(S) URL"}
    status, body = (visitor or Visitor()).fetch(url, source_id)
    low = " ".join(body.lower().split())
    if status == 0 and body.startswith("Not opened: "):
        return {"live_status": "blocked", "http_status": 0, "detail": body}
    if status in (404, 410):
        return {"live_status": "unavailable", "http_status": status, "detail": f"Listing returned HTTP {status}"}
    if status in (401, 403, 429) or any(marker in low for marker in BLOCKED_MARKERS):
        return {"live_status": "blocked", "http_status": status, "detail": f"Blocked or human-check (HTTP {status}); no bypass attempted"}
    if status == 0 or status >= 500:
        return {"live_status": "error", "http_status": status, "detail": f"Network or server error (HTTP {status})"}
    if any(marker in low for marker in UNAVAILABLE_MARKERS):
        return {"live_status": "unavailable", "http_status": status, "detail": "Page text indicates listing is no longer available"}
    return {"live_status": "active", "http_status": status, "detail": "Listing page responded HTTP 200"}


def recheck_listings(store, *, listing_ids: list[str] | None = None, limit: int = 20, timeout: int = 15) -> dict[str, Any]:
    """Recheck live URLs for active/shortlisted listings and record events in the store.

    Obeys the same robots.txt, user agent and pacing settings as collecting does.
    """
    all_rows = store.review_listings()
    if listing_ids:
        target_set = set(listing_ids)
        targets = [r for r in all_rows if r["id"] in target_set]
    else:
        active_stages = {"verified", "contacted", "replied", "tour_booked", "toured", "applied"}
        targets = [
            r for r in all_rows
            if r.get("url") and (
                (r.get("annotation") or {}).get("status") == "shortlist"
                or (r.get("pipeline") or {}).get("stage") in active_stages
            )
        ]
    targets = [r for r in targets if r.get("url")][: max(1, min(limit, 50))]

    visitor = Visitor(load_config(store.workspace), timeout)
    checked_at = now()
    results: list[dict[str, Any]] = []
    for row in targets:
        outcome = check_listing_url(row["url"], visitor=visitor, source_id=row.get("source"))
        store.update_pipeline(
            row["id"],
            live_status=outcome["live_status"],
            last_checked_at=checked_at,
        )
        store.record_event(
            "recheck",
            f"Recheck: {outcome['live_status']} ({outcome['detail']})",
            listing_id=row["id"],
            payload=outcome,
        )
        results.append({"listing_id": row["id"], "title": row.get("title"), "url": row["url"], **outcome})

    unavailable = sum(r["live_status"] == "unavailable" for r in results)
    active = sum(r["live_status"] == "active" for r in results)
    blocked = sum(r["live_status"] == "blocked" for r in results)
    return {
        "checked_at": checked_at,
        "checked": len(results),
        "active": active,
        "unavailable": unavailable,
        "blocked": blocked,
        "results": results,
        "message": (
            "No shortlisted or active listings have a live URL to recheck."
            if not results
            else f"Rechecked {len(results)} listing(s): {active} active, {unavailable} unavailable, {blocked} blocked."
        ),
    }


__all__ = ["Visitor", "check_listing_url", "recheck_listings"]
