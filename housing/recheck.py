"""Bounded live-status recheck for shortlisted and active apartment listings."""

from __future__ import annotations

import re
from typing import Any
from urllib import error, request
from urllib.parse import urlsplit

from . import __version__
from .store import now

USER_AGENT = f"goldblum/{__version__} (local personal listing recheck)"
MAX_CHECK_BYTES = 512 * 1024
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


def _fetch_check(url: str, timeout: int = 15) -> tuple[int, str]:
    req = request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.5"})
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(MAX_CHECK_BYTES).decode("utf-8", errors="replace")
            return resp.status, body
    except error.HTTPError as exc:
        body = exc.read(MAX_CHECK_BYTES).decode("utf-8", errors="replace") if exc.fp else ""
        return exc.code, body
    except (error.URLError, TimeoutError, OSError) as exc:
        return 0, str(exc)


def check_listing_url(url: str, *, timeout: int = 15) -> dict[str, Any]:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"live_status": "error", "http_status": 0, "detail": "Invalid HTTP(S) URL"}
    status, body = _fetch_check(url, timeout=timeout)
    low = " ".join(body.lower().split())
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
    """Recheck live URLs for active/shortlisted listings and record events in the store."""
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

    checked_at = now()
    results: list[dict[str, Any]] = []
    for row in targets:
        outcome = check_listing_url(row["url"], timeout=timeout)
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


__all__ = ["check_listing_url", "recheck_listings"]
