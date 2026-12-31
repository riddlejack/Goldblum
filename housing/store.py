"""Small append-only observation store with pipeline stages, tour tracking, and event log."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from statistics import median
from urllib.parse import urlparse

from .adverts import BY_BED_TAG, near_rent, room_price, same_pin, tag, tidy, unknown_rents
from .search import approximate, averaged_monthly_cost, effective_monthly_cost, listing_flags

FIELDS = (
    "id", "source", "source_id", "url", "title", "address", "unit", "grain",
    "rent", "total_monthly_cost", "bedrooms", "bathrooms", "lat", "lon",
    "observed_at", "historical", "synthetic", "notes",
    "parser_version", "source_content_sha256",
    "sqft", "available_date", "property_type", "amenities", "pets", "parking",
    "monthly_fees", "one_time_fees", "lease_months",
    "concession_months", "concession_text", "photo_url",
)

# The only places a photo is shown from. Goldblum keeps the ad's own link and never copies the picture.
PHOTO_HOSTS = ("cdn.apartmentlist.com", "images.rentable.co", "photouploader.affordablehousing.com", "images.craigslist.org",
               "photos.zillowstatic.com", "ar.rdcpix.com", "ap.rdcpix.com", "nh.rdcpix.com", "ssl.cdn-redfin.com",
               "cdngeneral.rentcafe.com", "img.zumpercdn.com", "images.cdn.appfolio.com", "content.domu.com")

MOST_PHOTOS = 40  # of one listing


def shown_photos(urls) -> list[str]:
    """The photo links Goldblum will show, each once: only from the sites' own picture hosts."""
    kept = []
    for url in urls if isinstance(urls, list) else []:
        link = urlparse(url) if isinstance(url, str) and len(url) < 500 else None
        if link and link.scheme == "https" and link.netloc in PHOTO_HOSTS and url not in kept:
            kept.append(url)
    return kept[:MOST_PHOTOS]


PIPELINE_STAGES = (
    "found",
    "verified",
    "contacted",
    "replied",
    "tour_booked",
    "toured",
    "applied",
    "signed",
    "dropped",
)

PIPELINE_TIERS = ("auto", "contact_now", "strong_next", "watch", "ruled_out")

LIVE_STATUSES = ("unknown", "active", "changed", "unavailable", "blocked", "error")


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_listing(row):
    if not isinstance(row, dict):
        raise ValueError("Each listing must be an object")
    result = {k: row.get(k) for k in FIELDS}
    raw_source = row.get("source")
    if raw_source is None or raw_source == "":
        raw_source = "import"
    raw_source_id = row.get("source_id")
    if raw_source_id is None or raw_source_id == "":
        raw_source_id = row.get("id")
    if raw_source_id is None:
        raw_source_id = ""
    if not isinstance(raw_source, str) or not isinstance(raw_source_id, str):
        raise ValueError("source and source_id must be strings")
    source = raw_source.strip() or "import"
    source_id = raw_source_id.strip()
    if not source_id:
        raise ValueError("Every listing needs an id or source_id stable across imports")
    if len(source) > 1000 or len(source_id) > 1000:
        raise ValueError("source and source_id must be 1000 characters or fewer")
    result["source"] = source
    result["source_id"] = source_id
    # Source-scoped identity prevents two managers' '123' records being merged.
    result["id"] = f"{source}:{source_id}"
    for field in (
        "title", "address", "unit", "notes", "url", "parser_version",
        "source_content_sha256", "available_date", "property_type", "concession_text",
    ):
        if result[field] is not None:
            result[field] = str(result[field])[:10000] or None
    result["grain"] = row.get("grain") or "unknown"
    if result["grain"] not in ("unit", "floorplan", "property", "unknown"):
        raise ValueError("grain must be unit, floorplan, property or unknown")
    for field in (
        "rent", "total_monthly_cost", "bedrooms", "bathrooms", "lat", "lon",
        "sqft", "monthly_fees", "one_time_fees", "lease_months", "concession_months",
    ):
        value = row.get(field)
        if value is None or value == "":
            result[field] = None
            continue
        if isinstance(value, bool):
            raise ValueError(f"{field} must be numeric or null")
        try:
            number = float(value)
        except (ValueError, TypeError):
            raise ValueError(f"{field} must be numeric or null") from None
        if not math.isfinite(number) or (field not in ("lat", "lon") and number < 0):
            raise ValueError(f"Invalid {field}")
        if field == "lat" and not -90 <= number <= 90 or field == "lon" and not -180 <= number <= 180:
            raise ValueError(f"Invalid {field}")
        result[field] = number
    if (result["lat"] is None) != (result["lon"] is None):
        raise ValueError("Provide both lat and lon or neither")
    for field in ("pets", "parking"):
        value = row.get(field)
        if value in (None, ""):
            result[field] = None
        elif isinstance(value, bool):
            result[field] = value
        elif isinstance(value, str) and value.lower() in ("true", "false", "1", "0"):
            result[field] = value.lower() in ("true", "1")
        else:
            raise ValueError(f"{field} must be true, false or null")
    amenities = row.get("amenities") or []
    if isinstance(amenities, str):
        amenities = json.loads(amenities) if amenities.strip().startswith("[") else amenities.split(";")
    if not isinstance(amenities, list) or any(not isinstance(x, str) for x in amenities):
        raise ValueError("amenities must be an array of strings")
    result["amenities"] = sorted(set(x.strip()[:200] for x in amenities if x.strip()))[:100]
    if result["url"]:
        parsed_url = urlparse(result["url"])
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            raise ValueError("Listing URLs must be absolute http or https URLs")
    photo = urlparse(str(result["photo_url"] or ""))
    if photo.scheme != "https" or photo.netloc not in PHOTO_HOSTS:
        result["photo_url"] = None
    for field in ("historical", "synthetic"):
        value = row.get(field, False)
        if isinstance(value, str):
            if value.lower() not in ("true", "false", "1", "0", ""):
                raise ValueError(f"{field} must be boolean")
            value = value.lower() in ("true", "1")
        elif not isinstance(value, bool):
            raise ValueError(f"{field} must be boolean")
        result[field] = value
    timestamp = row.get("observed_at") or now()
    try:
        dt = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError()
        result["observed_at"] = dt.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError):
        raise ValueError("observed_at must be an ISO timestamp with timezone") from None
    unknown_rents(result)
    return result


def read_listings(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        data = list(csv.DictReader(f)) if str(path).lower().endswith(".csv") else json.load(f)
    if isinstance(data, dict):
        data = data.get("listings")
    if not isinstance(data, list):
        raise ValueError("Expected a JSON array, {listings: [...]} or CSV with a header")
    return data


def _default_pipeline():
    return {
        "stage": "found",
        "tier": "auto",
        "next_action": "",
        "follow_up_due": None,
        "tour_time": None,
        "contact_name": "",
        "contact_channel": "",
        "live_status": "unknown",
        "last_checked_at": None,
        "updated_at": None,
    }


class Store:
    def __init__(self, workspace):
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.workspace / "housing.sqlite"
        with self.connect() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS observations (
                seq INTEGER PRIMARY KEY, listing_id TEXT NOT NULL, observed_at TEXT NOT NULL,
                digest TEXT NOT NULL UNIQUE, data TEXT NOT NULL);
              CREATE INDEX IF NOT EXISTS observation_identity ON observations(listing_id, observed_at);
              CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY, source TEXT NOT NULL, captured_at TEXT NOT NULL,
                status TEXT NOT NULL, count INTEGER NOT NULL, message TEXT, requests INTEGER);
              CREATE TABLE IF NOT EXISTS annotations (
                listing_id TEXT PRIMARY KEY, status TEXT NOT NULL, note TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS pipeline (
                listing_id TEXT PRIMARY KEY,
                stage TEXT NOT NULL DEFAULT 'found',
                tier TEXT NOT NULL DEFAULT 'auto',
                next_action TEXT NOT NULL DEFAULT '',
                follow_up_due TEXT,
                tour_time TEXT,
                contact_name TEXT NOT NULL DEFAULT '',
                contact_channel TEXT NOT NULL DEFAULT '',
                live_status TEXT NOT NULL DEFAULT 'unknown',
                last_checked_at TEXT,
                updated_at TEXT NOT NULL
              );
              CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL,
                listing_id TEXT,
                event_type TEXT NOT NULL,
                summary TEXT NOT NULL,
                payload_json TEXT NOT NULL
              );
              CREATE INDEX IF NOT EXISTS events_time ON events(occurred_at DESC);
              CREATE TABLE IF NOT EXISTS ad_pages (
                listing_id TEXT PRIMARY KEY, opened_at TEXT NOT NULL, address TEXT, pin_accuracy REAL, photo_url TEXT);
              CREATE TABLE IF NOT EXISTS photos (listing_id TEXT PRIMARY KEY, urls TEXT NOT NULL);
              PRAGMA user_version=3;
            """)
            if "details" not in {row[1] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN details TEXT")
        if os.name == "posix":
            self.path.chmod(0o600)

    def connect(self):
        return sqlite3.connect(self.path, timeout=30)

    def record_event(self, event_type: str, summary: str, *, listing_id: str | None = None, payload: dict | None = None):
        with self.connect() as db:
            db.execute(
                "INSERT INTO events(occurred_at, listing_id, event_type, summary, payload_json) VALUES(?,?,?,?,?)",
                (now(), listing_id, str(event_type)[:100], str(summary)[:500], json.dumps(payload or {}, allow_nan=False)),
            )

    def events(self, listing_id: str | None = None, limit: int = 50) -> list[dict]:
        with self.connect() as db:
            if listing_id:
                rows = db.execute(
                    "SELECT id, occurred_at, listing_id, event_type, summary, payload_json FROM events WHERE listing_id=? ORDER BY id DESC LIMIT ?",
                    (listing_id, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT id, occurred_at, listing_id, event_type, summary, payload_json FROM events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [
            {
                "id": r[0],
                "occurred_at": r[1],
                "listing_id": r[2],
                "event_type": r[3],
                "summary": r[4],
                "payload": json.loads(r[5] or "{}"),
            }
            for r in rows
        ]

    def import_rows(self, rows):
        normalized = [validate_listing(row) for row in rows]
        inserted = 0
        with self.connect() as db:
            for row in normalized:
                cursor = db.execute(
                    "INSERT OR IGNORE INTO observations(listing_id,observed_at,digest,data) VALUES(?,?,?,?)",
                    (row["id"], row["observed_at"], digest(row), json.dumps(row, allow_nan=False)),
                )
                inserted += cursor.rowcount
            # Kept apart from the sightings: a gallery is long, changes order, and is only read when a home is on screen.
            galleries = [(row["id"], shown_photos(raw.get("photos"))) for row, raw in zip(normalized, rows)]
            db.executemany("INSERT OR REPLACE INTO photos VALUES(?,?)", [(key, json.dumps(urls)) for key, urls in galleries if len(urls) > 1])
        return {"received": len(normalized), "observations_added": inserted, "listings": len(self.listings())}

    def save_ad_page(self, listing_id: str, *, address: str | None = None, pin_accuracy: float | None = None, photo_url: str | None = None, photos: list[str] | None = None) -> None:
        """Keep what an ad's own page says. It stays apart from the sightings, which come from result pages that say less."""
        photo = urlparse(photo_url or "")
        if photo.scheme != "https" or photo.netloc not in PHOTO_HOSTS:
            photo_url = None
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO ad_pages VALUES(?,?,?,?,?)", (listing_id, now(), address, pin_accuracy, photo_url))
            if len(shown_photos(photos)) > 1:
                db.execute("INSERT OR REPLACE INTO photos VALUES(?,?)", (listing_id, json.dumps(shown_photos(photos))))

    def photos(self, listing_ids: list[str]) -> dict[str, list[str]]:
        """Every photo of the listings asked for that have more than the one on the card."""
        ids = [str(key) for key in listing_ids][:500]
        with self.connect() as db:
            found = db.execute(f"SELECT listing_id,urls FROM photos WHERE listing_id IN ({','.join('?' * len(ids))})", ids).fetchall()
        return {key: json.loads(urls) for key, urls in found}

    def _add_ad_pages(self, rows: list[dict]) -> list[dict]:
        with self.connect() as db:
            pages = {r[0]: r[1:] for r in db.execute("SELECT listing_id,address,pin_accuracy,photo_url FROM ad_pages")}
        for row in rows:
            if row["id"] in pages:
                address, accuracy, photo = pages[row["id"]]
                row["ad_opened"], row["pin_accuracy"] = True, accuracy
                row["photo_url"] = row.get("photo_url") or photo
                area = str(row.get("address") or "")
                if address and address.casefold() not in area.casefold():
                    row["address"] = f"{area} {address}".strip() if re.fullmatch(r"\d{5}(?:-\d{4})?", address) else ", ".join(filter(None, (address, area)))
        return rows

    def listings(self, *, ad_pages: bool = True):
        """The latest sighting of every ad, with what its own page added unless ``ad_pages`` is off."""
        with self.connect() as db:
            rows = db.execute("""SELECT data FROM (SELECT data, listing_id,
                ROW_NUMBER() OVER (PARTITION BY listing_id ORDER BY observed_at DESC,seq DESC) rn
                FROM observations) WHERE rn=1 ORDER BY listing_id""").fetchall()
        rows = tidy([json.loads(row[0]) for row in rows])
        if not ad_pages:
            return rows
        return self._mark_bed_prices(borrow_pins(self._add_ad_pages(rows)))

    @staticmethod
    def _mark_bed_prices(rows):
        cheap = priced_by_bed(rows)
        for row in rows:
            if row["id"] in cheap:
                tag(row, BY_BED_TAG, "Smaller apartments at this address cost far more, so this may be the price of one bed")
        return rows

    def is_empty(self) -> bool:
        with self.connect() as db:
            return db.execute("SELECT 1 FROM observations LIMIT 1").fetchone() is None

    def annotate(self, listing_id, status="none", note=""):
        if status not in ("none", "shortlist", "rejected") or not isinstance(note, str) or len(note) > 10000:
            raise ValueError("Use shortlist, rejected or none, and a note of at most 10000 characters")
        timestamp = now()
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM observations WHERE listing_id=? LIMIT 1", (listing_id,)).fetchone():
                raise ValueError("Unknown listing")
            db.execute(
                "INSERT INTO annotations VALUES(?,?,?) ON CONFLICT(listing_id) DO UPDATE SET status=excluded.status,note=excluded.note",
                (listing_id, status, note),
            )
            existing = db.execute("SELECT stage, tier FROM pipeline WHERE listing_id=?", (listing_id,)).fetchone()
            if status == "rejected":
                db.execute(
                    """INSERT INTO pipeline(listing_id, stage, tier, updated_at) VALUES(?, 'dropped', 'ruled_out', ?)
                       ON CONFLICT(listing_id) DO UPDATE SET stage='dropped', tier='ruled_out', updated_at=excluded.updated_at""",
                    (listing_id, timestamp),
                )
            elif status == "shortlist" and existing and existing[0] == "dropped":
                db.execute(
                    "UPDATE pipeline SET stage='verified', tier='auto', updated_at=? WHERE listing_id=?",
                    (timestamp, listing_id),
                )
        return {"id": listing_id, "status": status, "note": note}

    def update_pipeline(self, listing_id: str, **updates) -> dict:
        timestamp = now()
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM observations WHERE listing_id=? LIMIT 1", (listing_id,)).fetchone():
                raise ValueError("Unknown listing")
            row = db.execute(
                "SELECT stage, tier, next_action, follow_up_due, tour_time, contact_name, contact_channel, live_status, last_checked_at, updated_at FROM pipeline WHERE listing_id=?",
                (listing_id,),
            ).fetchone()
            current = (
                dict(zip(
                    ("stage", "tier", "next_action", "follow_up_due", "tour_time", "contact_name", "contact_channel", "live_status", "last_checked_at", "updated_at"),
                    row,
                ))
                if row
                else _default_pipeline()
            )
            if "stage" in updates and updates["stage"] is not None:
                if updates["stage"] not in PIPELINE_STAGES:
                    raise ValueError(f"stage must be one of: {', '.join(PIPELINE_STAGES)}")
                current["stage"] = updates["stage"]
            if "tier" in updates and updates["tier"] is not None:
                if updates["tier"] not in PIPELINE_TIERS:
                    raise ValueError(f"tier must be one of: {', '.join(PIPELINE_TIERS)}")
                current["tier"] = updates["tier"]
            if "live_status" in updates and updates["live_status"] is not None:
                if updates["live_status"] not in LIVE_STATUSES:
                    raise ValueError(f"live_status must be one of: {', '.join(LIVE_STATUSES)}")
                current["live_status"] = updates["live_status"]
            for text_field in ("next_action", "contact_name", "contact_channel"):
                if text_field in updates and updates[text_field] is not None:
                    if not isinstance(updates[text_field], str) or len(updates[text_field]) > 1000:
                        raise ValueError(f"{text_field} must be text of at most 1000 characters")
                    current[text_field] = updates[text_field].strip()
            for opt_field in ("follow_up_due", "tour_time", "last_checked_at"):
                if opt_field in updates:
                    val = updates[opt_field]
                    if val in (None, ""):
                        current[opt_field] = None
                    elif isinstance(val, str) and len(val) <= 100:
                        current[opt_field] = val.strip()
                    else:
                        raise ValueError(f"{opt_field} must be text or null")
            current["updated_at"] = timestamp
            db.execute(
                """INSERT INTO pipeline(listing_id, stage, tier, next_action, follow_up_due, tour_time, contact_name, contact_channel, live_status, last_checked_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(listing_id) DO UPDATE SET
                     stage=excluded.stage, tier=excluded.tier, next_action=excluded.next_action,
                     follow_up_due=excluded.follow_up_due, tour_time=excluded.tour_time,
                     contact_name=excluded.contact_name, contact_channel=excluded.contact_channel,
                     live_status=excluded.live_status, last_checked_at=excluded.last_checked_at,
                     updated_at=excluded.updated_at""",
                (
                    listing_id, current["stage"], current["tier"], current["next_action"],
                    current["follow_up_due"], current["tour_time"], current["contact_name"],
                    current["contact_channel"], current["live_status"], current["last_checked_at"],
                    current["updated_at"],
                ),
            )
            # Keep annotations synced cleanly with pipeline stage
            ann = db.execute("SELECT status, note FROM annotations WHERE listing_id=?", (listing_id,)).fetchone()
            note = updates.get("note") if isinstance(updates.get("note"), str) else (ann[1] if ann else "")
            if current["stage"] == "dropped":
                ann_status = "rejected"
            elif current["stage"] in ("contacted", "replied", "tour_booked", "toured", "applied", "signed"):
                ann_status = "shortlist"
            else:
                ann_status = ann[0] if ann and ann[0] != "rejected" else "none"
            db.execute(
                "INSERT INTO annotations VALUES(?,?,?) ON CONFLICT(listing_id) DO UPDATE SET status=excluded.status,note=excluded.note",
                (listing_id, ann_status, note[:10000]),
            )
            db.execute(
                "INSERT INTO events(occurred_at, listing_id, event_type, summary, payload_json) VALUES(?,?,?,?,?)",
                (
                    timestamp,
                    listing_id,
                    "pipeline_updated",
                    f"Stage: {current['stage']}" + (f" · Tour: {current['tour_time']}" if current["tour_time"] else ""),
                    json.dumps({k: v for k, v in updates.items() if k != "note"}, allow_nan=False),
                ),
            )
        return {"id": listing_id, **current, "annotation": {"status": ann_status, "note": note}}

    def marks(self, listing_id: str) -> dict:
        """What a person has recorded about one listing, as review_listings gives it, and the latest events."""
        with self.connect() as db:
            ann = db.execute("SELECT status, note FROM annotations WHERE listing_id=?", (listing_id,)).fetchone() or ("none", "")
            names = tuple(_default_pipeline())
            row = db.execute(f"SELECT {', '.join(names)} FROM pipeline WHERE listing_id=?", (listing_id,)).fetchone()
        pipe = dict(zip(names, row)) if row else {**_default_pipeline(), **({"stage": "dropped", "tier": "ruled_out"} if ann[0] == "rejected" else {})}
        return {"annotation": {"status": ann[0], "note": ann[1]}, "pipeline": pipe, "events": self.events(limit=40)}

    def review_listings(self):
        with self.connect() as db:
            annotations = {r[0]: {"status": r[1], "note": r[2]} for r in db.execute("SELECT * FROM annotations")}
            pipelines = {
                r[0]: dict(zip(
                    ("stage", "tier", "next_action", "follow_up_due", "tour_time", "contact_name", "contact_channel", "live_status", "last_checked_at", "updated_at"),
                    r[1:],
                ))
                for r in db.execute(
                    "SELECT listing_id, stage, tier, next_action, follow_up_due, tour_time, contact_name, contact_channel, live_status, last_checked_at, updated_at FROM pipeline"
                )
            }
            history = db.execute("""SELECT listing_id,data FROM (SELECT listing_id,data,
                ROW_NUMBER() OVER(PARTITION BY listing_id ORDER BY observed_at DESC,seq DESC) rn
                FROM observations) WHERE rn<=2 ORDER BY listing_id,rn""").fetchall()
        versions = {}
        for listing_id, raw in history:
            versions.setdefault(listing_id, []).append(json.loads(raw))
        # Older sightings are read by today's rules too, among today's ads, so a new rule does not look like a new price.
        tidy([rows[1] for rows in versions.values() if len(rows) > 1] + [dict(rows[0]) for rows in versions.values()])
        tidy([rows[0] for rows in versions.values()])
        result = []
        ignored = {"observed_at", "source_content_sha256", "parser_version", "photo_url"}
        for listing_id, rows in versions.items():
            row = rows[0]
            previous = rows[1] if len(rows) > 1 else None
            fields = [key for key in FIELDS if key not in ignored and previous is not None and row.get(key) != previous.get(key)]
            ann = annotations.get(listing_id, {"status": "none", "note": ""})
            pipe = pipelines.get(listing_id) or _default_pipeline()
            if listing_id not in pipelines and ann["status"] == "rejected":
                pipe = {**pipe, "stage": "dropped", "tier": "ruled_out"}
            row["annotation"] = ann
            row["pipeline"] = pipe
            row["change"] = {
                "kind": "new" if previous is None else "changed" if fields else "unchanged",
                "fields": fields,
                "previous_rent": previous.get("rent") if previous else None,
            }
            result.append(row)
        return self._mark_bed_prices(borrow_pins(self._add_ad_pages(result)))

    def record_run(self, source, result):
        with self.connect() as db:
            details = {k: v for k, v in result.items() if k not in ("listings", "status", "message", "requests")}
            db.execute(
                "INSERT INTO runs(source,captured_at,status,count,message,requests,details) VALUES(?,?,?,?,?,?,?)",
                (
                    source, now(), result["status"], len(result.get("listings", [])),
                    result.get("message", ""), result.get("requests", 0),
                    json.dumps(details, allow_nan=False),
                ),
            )

    def status(self):
        with self.connect() as db:
            total = db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
            recent = db.execute("SELECT source,captured_at,status,count,message,requests,details FROM runs ORDER BY id DESC LIMIT 20").fetchall()
            latest = db.execute("""SELECT source,details FROM (SELECT source,details,
                ROW_NUMBER() OVER (PARTITION BY source ORDER BY id DESC) rn FROM runs WHERE count>0) WHERE rn=1""").fetchall()
            pipeline_counts = dict(db.execute("SELECT stage, COUNT(*) FROM pipeline GROUP BY stage").fetchall())
        rows = self.listings()
        exceptions = []
        for row in rows:
            missing = [k for k in ("rent", "bedrooms", "bathrooms", "lat", "lon") if row[k] is None]
            if missing or row["grain"] in ("unknown", "property"):
                exceptions.append({"listing_id": row["id"], "missing": missing, "grain": row["grain"]})
        runs = [dict(zip(("source", "captured_at", "status", "count", "message", "requests"), r[:6])) | json.loads(r[6] or "{}") for r in recent]
        return {
            "listings": len(rows),
            "observations": total,
            "synthetic": sum(r["synthetic"] for r in rows),
            "historical": sum(r["historical"] for r in rows),
            "review_count": len(exceptions),
            "review": exceptions[:20],
            "pipeline_stages": pipeline_counts,
            "recent_runs": runs,
            "runs": runs,
            # Sites that had more ads than one search reads, so the list is not everything they carry.
            "stopped_early": sorted(source for source, details in latest if json.loads(details or "{}").get("stopped_early")),
            # Ads each site showed last time that were far outside the limits, so they were counted and not saved.
            "not_saved": {source: n for source, details in latest
                          if (n := (json.loads(details or "{}").get("coverage") or {}).get("filtered_known_mismatches"))},
        }


def export_csv(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FIELDS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        # Avoid formulas when users open untrusted provider text in a spreadsheet.
        safe = {
            k: (
                json.dumps(v) if isinstance(v, (list, dict))
                else "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                else v
            )
            for k, v in row.items()
        }
        writer.writerow(safe)
    return output.getvalue()


_UNIT_WORD = r"(?:apartment|apt|unit|suite|ste|flat)"
_UNIT_IN_ADDRESS = re.compile(rf"(?:\b{_UNIT_WORD}\b\.?\s*#?\s*|#\s*)(\d[a-z0-9-]*|[a-z]-?\d*[a-z]?|garden|gdn|bsmt|basement|coach|rear)(?![a-z0-9])")
_UNIT_AFTER_DASH = re.compile(r"\s-\s+(?:(\d+)\s*-\s*)?(\d[a-z0-9-]{0,7}|[a-z]\d{0,4}|garden|gdn|bsmt|basement|coach|rear)\s*(?=,|$)")  # "- 1F" or "- 952-505"
_UNIT_ALONE = re.compile(r"\d{1,4}[a-z]{0,2}|[a-z](?:\d{3,4})?|garden|gdn|bsmt|basement|coach|rear")  # "Oak St, 2E, Chicago", but not "Oak Rd, E1, London"
_STREET_TYPES = {
    "street": "st", "avenue": "ave", "av": "ave", "road": "rd", "boulevard": "blvd", "drive": "dr", "lane": "ln",
    "court": "ct", "place": "pl", "terrace": "ter", "parkway": "pkwy", "square": "sq", "circle": "cir", "trail": "trl",
}
_DIRECTIONS = {
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northeast": "ne", "northwest": "nw", "southeast": "se", "southwest": "sw",
}
_COUNTRY_WORDS = {"usa", "united", "states", "kingdom", "canada"}


def _norm_unit(value: str) -> str:
    cleaned = re.sub(rf"^(?:{_UNIT_WORD}\b\.?|#)\s*#?", "", str(value).strip(), flags=re.I)
    cleaned = re.sub(r"(?<![0-9a-z])0+(?=[0-9a-z])", "", cleaned.lower())  # Sites pad numbers: "0917" is 917 and "06-506" is 6-506.
    return re.sub(r"[^a-z0-9]", "", cleaned)


def _is_street_line(words, first) -> bool:
    """Tell "1400 Example Ave" and "Examplestrasse 12" from a postcode with its town ("10115 Berlin", "E99 9XX")."""
    if len(words) < 2:
        return False
    if not words[0][0].isdigit():
        return words[0].isalpha() and re.fullmatch(r"\d{1,4}[a-z]?", words[-1]) is not None
    if len(words[0]) < 4 or any(_STREET_TYPES.get(w, w) in _STREET_TYPES.values() for w in words[2:]):
        return True
    return first and not (len(words[0]) == 5 and len(words) == 2)


def _parse_address(raw) -> dict:
    return dict(_address_parts(raw))


@lru_cache(maxsize=100_000)
def _address_parts(raw) -> dict:
    """Split an address into a comparable street line, a unit, a postcode and the remaining place words.

    ``street`` stays empty without a house number, because a street name alone does not identify a home.
    """
    empty = {"street": "", "unit": "", "postcode": "", "place": frozenset()}
    if not raw:
        return empty
    text = unicodedata.normalize("NFKD", str(raw).casefold())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    found = _UNIT_IN_ADDRESS.search(text)
    unit = _norm_unit(found.group(1)) if found else ""
    text = _UNIT_IN_ADDRESS.sub(" ", text)
    if not unit and (dashed := _UNIT_AFTER_DASH.search(text)):
        door, unit = dashed.groups()
        unit = _norm_unit(unit if not door or text.lstrip().startswith(door) else f"{door}-{unit}")
        text = _UNIT_AFTER_DASH.sub(" ", text, count=1)
    parts = [re.findall(r"\w+", part) for part in text.split(",")]
    parts = [part for part in parts if part]
    at = next((i for i, part in enumerate(parts) if _is_street_line(part, first=i == 0)), None)
    if at is None:
        return {**empty, "unit": unit}
    typed = [i for i in range(at, len(parts)) if parts[i][0][0].isdigit() and any(_STREET_TYPES.get(w, w) in _STREET_TYPES.values() for w in parts[i][2:])]
    if typed:  # "731 Plymouth by 3L Living, 731 S Plymouth Ct": the building's name can start with a number too.
        at = typed[0]
    words = [_STREET_TYPES.get(w, _DIRECTIONS.get(w, w)) for w in parts[at]]
    rest = [w for part in parts[at + 1:] for w in part]
    end = max((i for i, w in enumerate(words) if i >= 2 and w in _STREET_TYPES.values()), default=None)
    if end is not None:
        # "Park Ave S" is a different street from "Park Ave", so a trailing direction stays.
        if end + 1 < len(words) and words[end + 1] in _DIRECTIONS.values():
            end += 1
        tail, words = words[end + 1:], words[: end + 1]
        if not unit and len(tail) == 1 and re.fullmatch(r"\d{1,4}[a-z]?|[a-z]\d{1,3}", tail[0]):
            unit, tail = tail[0], []
        elif not unit and at + 2 < len(parts) and len(parts[at + 1]) == 1 and _UNIT_ALONE.fullmatch(parts[at + 1][0]):
            unit, rest = parts[at + 1][0], rest[1:]
        rest = tail + rest
    return {
        "street": " ".join(words),
        "unit": unit,
        "postcode": next((w for w in rest if re.fullmatch(r"\d{5}", w)), ""),
        "place": frozenset(w for w in rest if len(w) > 2 and w.isalpha() and w not in _COUNTRY_WORDS),
    }


def _home_facts(row) -> dict:
    facts = _parse_address(row.get("address"))
    if row.get("unit"):
        door = facts["street"].split(" ")[0]
        named = re.fullmatch(rf"\s*{re.escape(door)}\s*-\s*(\w.*)", str(row["unit"])) if door else None  # "952-505" at number 952
        facts["unit"] = _norm_unit(named.group(1) if named else row["unit"]) or facts["unit"]
    elif row.get("grain") == "property":
        facts["unit"] = ""  # An ad for a whole building names no home in it.
    row_id = str(row["id"])
    facts["source"] = str(row.get("source") or row_id.split(":", 1)[0])
    facts["grain"], facts["title"] = row.get("grain"), row.get("title")
    facts["single"] = row.get("grain") not in ("floorplan", "property")
    rents = {row.get("rent"), row.get("total_monthly_cost"), effective_monthly_cost(row), averaged_monthly_cost(row)}
    facts["rents"] = [float(r) for r in rents if r]
    facts["asked"] = row.get("rent") or row.get("total_monthly_cost") or room_price(row)  # What reposts are compared on.
    if not facts["unit"]:  # Many ads name the unit or floor only in the title.
        title = str(row.get("title") or "").casefold()
        found = _UNIT_IN_ADDRESS.search(title)
        floor = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\s+fl(?:oor|r)?\b", title)
        code = re.match(r"\W*([a-z]{1,2}\d{1,4})\b", title)  # "A69 | Spacious 3BR": the manager's own number for the home.
        facts["titled_unit"] = (_norm_unit(found.group(1)) if found else f"floor{floor.group(1)}" if floor else code.group(1) if code else "")
    else:
        facts["titled_unit"] = facts["unit"]
    named = re.match(r"[^\w$£€]*(\d{1,5})\s+(?!(?:bed|br|bd|bath|ba|room|month|week|min|sq|x)[a-z]*\b)([a-z]{3,})", str(row.get("title") or "").casefold())
    priced = named and facts["asked"] and float(named.group(1)) == round(facts["asked"])
    facts["titled_street"] = facts["street"] or (" ".join(named.groups()) if named and not priced else "")
    for key in ("bedrooms", "bathrooms", "sqft", "lat", "lon"):
        facts[key] = row.get(key)
    return facts


def _within(a, b, share) -> bool | None:
    """Whether two numbers agree to within a share of the larger; None when either is unknown."""
    if a is None or b is None:
        return None
    return abs(a - b) <= share * max(abs(a), abs(b))


def _rent_within(a, b, share) -> bool | None:
    if not a["rents"] or not b["rents"]:
        return None
    return any(_within(x, y, share) for x in a["rents"] for y in b["rents"])


def _metres_apart(a, b) -> float | None:
    if None in (a["lat"], a["lon"], b["lat"], b["lon"]):
        return None
    north = (a["lat"] - b["lat"]) * 111_320
    east = (a["lon"] - b["lon"]) * 111_320 * math.cos(math.radians(a["lat"]))
    return math.hypot(north, east)


def _same_place(a, b) -> bool | None:
    """Whether equal street lines are in the same town: True, False, or None when nothing says either way."""
    apart = _metres_apart(a, b)
    if apart is not None and apart > 2000:
        return False
    if a["postcode"] and b["postcode"]:  # Sites do disagree on a building's postcode; its pins settle it.
        return a["postcode"] == b["postcode"] or apart is not None and apart <= 150
    if a["place"] and b["place"] and (a["place"] <= b["place"] or b["place"] <= a["place"]):
        return True
    if apart is not None:
        return apart <= 300
    return False if a["place"] and b["place"] else None


def _repost(a, b) -> bool:
    """Whether one site carries the same home twice: one pin, equal bedrooms, nearly the same rent.

    Two units of one building share all three, so anything that tells them apart keeps them apart: another unit or
    floor, another house number, or a different size or bath count.
    """
    if a["source"] != b["source"] or not same_pin(a, b) or not near_rent(a["asked"], b["asked"], (a["title"], b["title"])):
        return False
    if a["titled_unit"] != b["titled_unit"] and a["titled_unit"] and b["titled_unit"]:
        return False
    if a["titled_street"] and b["titled_street"] and a["titled_street"] != b["titled_street"] and not (
        a["titled_street"].startswith(b["titled_street"]) or b["titled_street"].startswith(a["titled_street"])
    ):
        return False
    return (_within(a["bedrooms"], b["bedrooms"], 0) is True and _within(a["bathrooms"], b["bathrooms"], 0) is not False
            and _within(a["sqft"], b["sqft"], 0.02) is not False)


def _conflict(a, b) -> bool:
    """Known facts that two copies of one home cannot disagree on."""
    if a["unit"] and b["unit"] and a["unit"] != b["unit"]:
        return True
    if a["source"] == b["source"] and (a["grain"] == "floorplan") == (b["grain"] == "floorplan") and not (a["unit"] and a["unit"] == b["unit"]) and not _repost(a, b):
        return True
    return _within(a["bedrooms"], b["bedrooms"], 0) is False or _rent_within(a, b, 0.20) is False


def duplicate_groups(rows):
    """Group listings that are the same home, as lists of ids. Deliberately misses some rather than merging two homes.

    Eight kinds of evidence count, strongest first:

    1. The same street address and the same named unit, with bedrooms that agree and rents within 20%.
       A copy at a much lower rent stays separate, because a cloned advert is how rental scams work.
    2. The same address on two different sites where one or both omit the unit, with equal bedrooms,
       agreeing baths and size, and rents within 2%. When the building shows more than one home on any site or
       under any unit name, the baths must be stated and the rents equal: towers rent identical floorplans at identical
       prices, so an ad that fits two of its homes joins neither.
    3. One of them has no street address: pins within 60 m, equal beds and baths, matching known size and equal rent.

    4. The same site carrying one home several times: exactly the same pin, equal bedrooms and nearly equal rents (see
       adverts.near_rent), with nothing (unit, floor, house number, size, baths) that differs.
    5. The same street address and bedrooms, where one ad is for all the building's homes of that size and the other names
       no unit of its own. On two sites baths agree and rents are within 20%, or one gives none. On one site both are
       such ads, at the same pin and rent.
    6. An ad for all the building's homes of one size, when a home of that size with a unit of its own is listed there within
       2% of its price: the ad is already covered by that home, and joins the one nearest in price.
    7. One page read twice, as a building with a range of sizes and again size by size: the range joins its cheapest size.
    8. One home's page read in two ways, such as once by Goldblum and once in your Chrome. It needs no street number.

    For 2, 3 and 5 the match has to be the only candidate on that site, and 3 also skips buildings with several homes.
    Floorplans group only by 5 and 6, and whole buildings only by 4, 5 and 7.
    """
    ids = [row["id"] for row in rows]
    facts = [_home_facts(row) for row in rows]
    cluster = {i: [i] for i in range(len(rows))}

    def join(i, j):
        a, b = cluster[i], cluster[j]
        if a is b or any(_conflict(facts[x], facts[y]) for x in a for y in b):
            return
        a.extend(b)
        for x in b:
            cluster[x] = a

    pins: dict = {}
    for i, home in enumerate(facts):
        if home["grain"] != "floorplan" and home["lat"] is not None and home["asked"]:
            pins.setdefault((home["source"], home["bedrooms"], round(home["lat"], 4), round(home["lon"], 4)), []).append(i)
    for members in pins.values():  # Cheapest first, so a chain of small steps cannot link two far-apart rents.
        members.sort(key=lambda i: (facts[i]["asked"], str(ids[i])))
        for x, j in enumerate(members):
            for i in members[:x]:
                if cluster[i][0] == i and cluster[i] is not cluster[j] and _repost(facts[i], facts[j]):
                    join(i, j)
                    if cluster[i] is cluster[j]:
                        break

    streets: dict = {}
    for i, home in enumerate(facts):
        if home["single"] and home["street"]:
            streets.setdefault(home["street"], []).append(i)

    edges = []
    shared_buildings: set = set()
    for members in streets.values():
        by_unit: dict = {}
        for i in members:
            by_unit.setdefault(facts[i]["unit"], []).append(i)
        for unit, same in by_unit.items():
            if unit:
                for x, i in enumerate(same):
                    for j in same[x + 1:]:
                        if _same_place(facts[i], facts[j]) is not False:
                            join(i, j)
        per_source: dict = {}
        for i in members:
            per_source.setdefault(facts[i]["source"], set()).add(facts[i]["unit"] or f"ad {cluster[i][0]}")
        several = len(by_unit.keys() - {""}) >= 2 or any(len(homes) >= 2 for homes in per_source.values())
        if several:
            shared_buildings.update(members)
        for i in by_unit.get("", []):
            for j in members:
                a, b = facts[i], facts[j]
                if i == j or (not b["unit"] and j < i) or a["source"] == b["source"]:
                    continue
                if not _within(a["bedrooms"], b["bedrooms"], 0) or not _rent_within(a, b, 0.0 if several else 0.02):
                    continue
                if several and not (_within(a["bathrooms"], b["bathrooms"], 0) or _within(a["sqft"], b["sqft"], 0)):
                    continue  # Equal baths, or exactly the same square feet where one site leaves the baths out.
                if _within(a["bathrooms"], b["bathrooms"], 0) is False or _within(a["sqft"], b["sqft"], 0.02) is False:
                    continue
                if _same_place(a, b):
                    edges.append((i, j))

    # One size of home in a building, advertised as a floorplan. Two sites often spell the building's name differently.
    plans: dict = {}
    for i, home in enumerate(facts):
        if home["street"] and home["bedrooms"] is not None and not home["unit"]:
            plans.setdefault((home["street"], home["bedrooms"]), []).append(i)
    for members in plans.values():
        for x, i in enumerate(members):
            for j in members[x + 1:]:
                a, b = facts[i], facts[j]
                if a["source"] == b["source"] and a["grain"] == b["grain"] == "floorplan" and a["asked"] == b["asked"] and _repost(a, b):
                    join(i, j)
                if a["source"] == b["source"] or "floorplan" not in (a["grain"], b["grain"]):
                    continue
                if _rent_within(a, b, 0.20) is not False and _within(a["bathrooms"], b["bathrooms"], 0) is not False and _same_place(a, b):
                    edges.append((i, j))

    # Listings without a street address, matched on their pin and an otherwise identical set of facts.
    shapes: dict = {}
    for i, home in enumerate(facts):
        if home["single"] and home["rents"] and None not in (home["bedrooms"], home["bathrooms"], home["sqft"], home["lat"], home["lon"]):
            shapes.setdefault((home["bedrooms"], home["bathrooms"]), []).append(i)
    for members in shapes.values():
        for i in members:
            if facts[i]["street"]:
                continue
            for j in members:
                a, b = facts[i], facts[j]
                if i == j or (not b["street"] and j < i) or a["source"] == b["source"] or j in shared_buildings:
                    continue
                if _within(a["sqft"], b["sqft"], 0.02) and _rent_within(a, b, 0.0) and _metres_apart(a, b) <= 60:
                    edges.append((i, j))

    matches: dict = {}
    for i, j in edges:
        matches.setdefault((i, facts[j]["source"]), []).append(j)
        matches.setdefault((j, facts[i]["source"]), []).append(i)

    def only_match(i, j):
        return all(cluster[other] is cluster[j] for other in matches[(i, facts[j]["source"])])

    for i, j in [edge for edge in edges if only_match(*edge) and only_match(edge[1], edge[0])]:
        join(i, j)

    named: dict = {}
    for i, home in enumerate(facts):
        if home["single"] and home["street"] and home["unit"] and home["asked"] and home["bedrooms"] is not None:
            named.setdefault((home["street"], home["bedrooms"]), []).append(i)
    for key, members in plans.items():
        for i in members:
            if facts[i]["grain"] != "floorplan" or not facts[i]["asked"] or any(facts[x]["unit"] for x in cluster[i]):
                continue
            near = [j for j in named.get(key, []) if _rent_within(facts[i], facts[j], 0.02) and _same_place(facts[i], facts[j])
                    and _within(facts[i]["bathrooms"], facts[j]["bathrooms"], 0) is not False]
            for j in sorted(near, key=lambda j: (abs(facts[i]["asked"] - facts[j]["asked"]), str(ids[j]))):
                join(i, j)
                if cluster[i] is cluster[j]:
                    break

    pages: dict = {}
    for i, home in enumerate(facts):
        if home["grain"] in ("floorplan", "property") and rows[i].get("url"):
            pages.setdefault((home["source"], rows[i]["url"]), {}).setdefault(home["grain"], []).append(i)
    for page in pages.values():
        sizes = sorted(page.get("floorplan", []), key=lambda j: (facts[j]["asked"] or math.inf, str(ids[j])))
        for i in page.get("property", []):
            if sizes and facts[i]["bedrooms"] is None:
                join(sizes[0], i)

    ads: dict = {}
    for i, home in enumerate(facts):
        if home["single"] and rows[i].get("url"):
            ads.setdefault((str(rows[i]["url"]).split("?")[0], home["bedrooms"], home["unit"]), []).append(i)
    for same in ads.values():
        if len(same) > 1 and len({facts[i]["source"] for i in same}) == len(same):  # A building's page can hold several homes.
            for i in same[1:]:
                join(same[0], i)

    groups, seen = [], set()
    for i in range(len(rows)):
        members = cluster[i]
        if len(members) > 1 and id(members) not in seen:
            seen.add(id(members))
            groups.append([ids[x] for x in sorted(members)])
    return groups


# An ad asking at most this share of what the same address asks on another site is worth a warning.
CHEAPER_ELSEWHERE_SHARE = 0.70


def borrow_pins(rows):
    """Place homes whose site gives no map position where another ad places the same street address.

    Realtor.com's results carry no position for a home. An address is one spot whoever advertises it, so this needs no
    lookup. The ads that place it have to agree, and an ad whose own pin is loose places nothing but itself.
    """
    lost = {}
    for row in rows:
        if row.get("lat") is None and (home := _parse_address(row.get("address")))["street"]:
            lost.setdefault(home["street"], []).append((row, {**home, "lat": None, "lon": None}))
    placed: dict = {}
    for row in rows if lost else ():
        if row.get("lat") is not None and not row.get("synthetic") and approximate(row) is None:
            home = _parse_address(row.get("address"))
            if home["street"] in lost:
                placed.setdefault(home["street"], []).append({**home, "lat": row["lat"], "lon": row["lon"]})
    for street, pins in placed.items():
        for row, home in lost[street]:
            here = [pin for pin in pins if _same_place(home, pin)]
            if here and all(_metres_apart(here[0], pin) <= 300 for pin in here):
                row["lat"], row["lon"] = here[0]["lat"], here[0]["lon"]
    return rows


SAME_SPOT_METRES = 60


def share_baths(rows, groups):
    """Fill a bathroom count one ad leaves out from the other ads for the same home, where all that give it agree.

    Realtor.com's list often leaves it out, and a home whose baths are unknown can only be said to might fit.
    """
    by_id = {row["id"]: row for row in rows}
    for ids in groups:
        copies = [by_id[i] for i in ids if by_id[i].get("grain") != "property"]  # a building's own ad speaks for many homes
        said = {row["bathrooms"] for row in copies if row.get("bathrooms") is not None}
        if len(said) == 1:
            for row in copies:
                if row.get("bathrooms") is None:
                    row["bathrooms"] = next(iter(said))
    return rows


def share_photos(rows, groups):
    """Give a home with no photo on any site one from the same page or the same street address, kept apart as ``building_photo``.

    Many are whole buildings a site names without a price, and another listing there has a picture. The app says whose it is.
    """
    def places(row):
        at = _parse_address(row.get("address"))
        return [str(row["url"]).split("?")[0] if row.get("url") else None, (at["street"], at["postcode"]) if at["street"] and at["postcode"] else None]

    photos: dict = {}
    for row in sorted(rows, key=lambda row: str(row.get("observed_at") or "")):  # the newest stays
        if row.get("photo_url"):
            photos.update({place: row["photo_url"] for place in places(row) if place})
    shown = {row["id"] for row in rows if row.get("photo_url")}
    shown |= {i for ids in groups if shown.intersection(ids) for i in ids}
    for row in rows:
        if row["id"] not in shown and (photo := next((photos[place] for place in places(row) if place in photos), None)):
            row["building_photo"] = photo
    return rows


def share_trips(rows, results, groups, failed):
    """Give an ad with no commute times those of another ad for the same home at the same spot.

    A home seen on one more site gets a new ad, often the one shown, and its commutes are already known. ``failed`` is the
    reason a request that got no answer carries: such a trip is not known, so it is not passed on.
    """
    trips: dict = {}
    for result in results:
        trips.setdefault(str(result["listing_id"]), []).append(result)
    known = {ident for ident, own in trips.items() if not any(r.get("unavailable_reason") == failed for r in own)}
    by_id = {row["id"]: row for row in rows}
    extra = []
    for ids in groups:
        timed = [by_id[i] for i in ids if str(i) in known]
        for row in (by_id[i] for i in ids if str(i) not in trips and by_id[i].get("lat") is not None) if timed else ():
            near = [(apart, str(other["id"])) for other in timed if (apart := _metres_apart(row, other)) is not None and apart <= SAME_SPOT_METRES]
            if near:
                extra += [{**result, "listing_id": str(row["id"])} for result in trips[min(near)[1]]]
    return [*results, *extra] if extra else results


def priced_by_bed(rows) -> set:
    """Apartments of two bedrooms or more that ask far less than smaller ones at the same address: their ids.

    Buildings that let by the bed often advertise a four-bedroom apartment at the price of one of its beds. Only an ad for
    one size in a building counts, because an old or modest building can hold a single cheap unit beside dear small ones.
    The middle price of the smaller homes decides, so one odd ad among them doesn't. Asking less than every home of two or
    more smaller sizes says the same, by however little: rent that falls as bedrooms are added is rent for a bed.
    """
    places: dict = {}
    for row in rows:
        asked = row.get("rent") or row.get("total_monthly_cost")
        if asked and row.get("bedrooms") is not None and row.get("grain") != "property" and not listing_flags(row):
            home = {**_parse_address(row.get("address")), "asked": asked, **{key: row.get(key) for key in ("bedrooms", "lat", "lon", "grain")}}
            if home["street"]:
                places.setdefault(home["street"], []).append((row["id"], home))
    found = set()
    for homes in places.values():
        for ident, home in homes:
            if home["bedrooms"] < 2 or home["grain"] != "floorplan":
                continue
            smaller = [(other["asked"], other["bedrooms"]) for _, other in homes if other["bedrooms"] < home["bedrooms"] and _same_place(home, other)]
            asked = [rent for rent, _ in smaller]
            if asked and (home["asked"] <= CHEAPER_ELSEWHERE_SHARE * median(asked) or home["asked"] < min(asked) and len({beds for _, beds in smaller}) > 1):
                found.add(ident)
    return found


def cheaper_than_elsewhere(rows, home_of) -> dict:
    """Ads that ask far less than another site asks for the same address: {id: the id of the other site's ad}.

    ``home_of`` gives each listing's home, so copies already joined as one home are not compared with each other. Two ads
    that name the same unit are compared directly. Otherwise a building can hold a cheap unit and a dear one, so an ad has
    to be far below every other ad there with as many bedrooms, on its own site too. Ads for a whole building are left
    out, and an ad for one size, which gives its lowest price, is only compared with other such ads.
    """
    places: dict = {}
    for row in rows:
        home = _home_facts(row)
        if home["street"] and home["asked"] and home["bedrooms"] is not None and home["grain"] != "property":
            places.setdefault((home["street"], home["bedrooms"]), []).append((row["id"], home))
    found = {}
    for ads in places.values():
        if len({home["source"] for _, home in ads}) < 2:
            continue
        for ident, home in ads:
            others = [(other["asked"], other["source"] == home["source"], str(key), key, other) for key, other in ads
                      if home_of[key] != home_of[ident] and (home["single"] or not other["single"]) and _same_place(home, other)]
            same_unit = [ad for ad in others if home["unit"] and ad[4]["unit"] == home["unit"] and not ad[1]]
            compared = same_unit or [ad for ad in others if _within(home["bathrooms"], ad[4]["bathrooms"], 0) is not False]
            elsewhere = [ad for ad in compared if not ad[1] and (same_unit or not (home["unit"] and ad[4]["unit"]))]
            if elsewhere and home["asked"] <= CHEAPER_ELSEWHERE_SHARE * min(ad[0] for ad in compared):
                found[ident] = min(elsewhere, key=lambda ad: ad[:3])[3]
    return found
