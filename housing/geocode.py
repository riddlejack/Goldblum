"""Explicit, cached address geocoding via US Census (US) and OpenStreetMap Nominatim (worldwide)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time
from urllib import error, parse, request

from . import __version__
from .cities_meta import is_us_city


PROVIDER = "US Census"
BENCHMARK = "Public_AR_Current"
ENDPOINT = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
NOMINATIM_PROVIDER = "OpenStreetMap Nominatim"
NOMINATIM_ENDPOINT = "https://nominatim.openstreetmap.org/search"
TIMEOUT_SECONDS = 20
MAX_RESPONSE_BYTES = 1024 * 1024
USER_AGENT = f"goldblum/{__version__} (local personal apartment search geocoder; https://github.com/riddlejack/Goldblum)"
_last_nominatim_call = 0.0
_sleep = time.sleep


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _coordinate(value: object, name: str, provider: str = PROVIDER) -> float:
    if isinstance(value, bool):
        raise RuntimeError(f"{provider} response has invalid {name}")
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            raise RuntimeError(f"{provider} response has invalid {name}") from None
    if not isinstance(value, (int, float)):
        raise RuntimeError(f"{provider} response has invalid {name}")
    number = float(value)
    if not math.isfinite(number):
        raise RuntimeError(f"{provider} response has invalid {name}")
    return number


def _validated_matches(value: object, provider: str = PROVIDER) -> list[dict]:
    if not isinstance(value, list):
        raise RuntimeError(f"{provider} response is missing address matches")
    matches: list[dict] = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("address"), str) or not item["address"].strip():
            raise RuntimeError(f"{provider} response has an invalid matched address")
        lat = _coordinate(item.get("lat"), "latitude", provider)
        lon = _coordinate(item.get("lon"), "longitude", provider)
        if not -90 <= lat <= 90 or not -180 <= lon <= 180 or (lat == 0 and lon == 0):
            raise RuntimeError(f"{provider} response has invalid coordinates")
        matches.append({"address": item["address"].strip(), "lat": lat, "lon": lon})
    return matches


def _read_cache(path: Path, now: datetime, expected_provider: str, expected_benchmark: str | None = None) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        fetched_at = datetime.fromisoformat(payload["fetched_at"].replace("Z", "+00:00"))
        if fetched_at.tzinfo is None or payload.get("provider") != expected_provider:
            return None
        if expected_benchmark is not None and payload.get("benchmark") != expected_benchmark:
            return None
        matches = _validated_matches(payload.get("matches"), expected_provider)
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError, RuntimeError):
        return None
    age = max(0, int((now - fetched_at.astimezone(timezone.utc)).total_seconds()))
    result = {
        "matches": matches,
        "provider": expected_provider,
        "cached": True,
        "fetched_at": _timestamp(fetched_at.astimezone(timezone.utc)),
        "cache_age_seconds": age,
    }
    if expected_benchmark is not None:
        result["benchmark"] = expected_benchmark
    return result


def _write_cache(path: Path, payload: dict) -> None:
    fd, temporary = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=path.parent)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True, separators=(",", ":"), allow_nan=False)
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _validate_input(address: str) -> str:
    if not isinstance(address, str):
        raise ValueError("address must be a string")
    normalized = address.strip()
    if not normalized:
        raise ValueError("address is required")
    if len(normalized) > 500:
        raise ValueError("address must be 500 characters or fewer")
    return normalized


def geocode_address(address: str, cache_dir: Path) -> dict:
    """Geocode one explicitly submitted US address via US Census, using a private local cache."""

    normalized = _validate_input(address)
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache_key = hashlib.sha256(f"{BENCHMARK}\0{normalized}".encode("utf-8")).hexdigest()
    cache_path = cache_dir / f"census-{cache_key}.json"
    now = _now()
    if cache_path.is_file():
        cached = _read_cache(cache_path, now, PROVIDER, BENCHMARK)
        if cached is not None:
            return cached

    query = parse.urlencode({"address": normalized, "benchmark": BENCHMARK, "format": "json"})
    req = request.Request(f"{ENDPOINT}?{query}", headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except error.HTTPError as exc:
        raise RuntimeError(f"US Census geocoder request failed with HTTP {exc.code}") from None
    except (error.URLError, TimeoutError, OSError):
        raise RuntimeError("US Census geocoder request failed") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise RuntimeError("US Census geocoder response exceeded 1 MiB")

    try:
        document = json.loads(body)
        raw_matches = document["result"]["addressMatches"]
        if not isinstance(raw_matches, list):
            raise TypeError
        converted = []
        for item in raw_matches:
            if not isinstance(item, dict):
                raise TypeError
            coordinates = item.get("coordinates")
            converted.append({
                "address": item.get("matchedAddress"),
                "lat": coordinates.get("y") if isinstance(coordinates, dict) else None,
                "lon": coordinates.get("x") if isinstance(coordinates, dict) else None,
            })
        matches = _validated_matches(converted, PROVIDER)
    except (json.JSONDecodeError, KeyError, TypeError):
        raise RuntimeError("US Census geocoder returned an invalid response") from None

    fetched_at = _timestamp(_now())
    payload = {
        "matches": matches,
        "provider": PROVIDER,
        "benchmark": BENCHMARK,
        "fetched_at": fetched_at,
    }
    try:
        _write_cache(cache_path, payload)
    except OSError:
        raise RuntimeError("US Census geocode succeeded but its local cache could not be written") from None
    return {**payload, "cached": False, "cache_age_seconds": None}


def geocode_nominatim(address: str, cache_dir: Path) -> dict:
    """Geocode any worldwide address via OpenStreetMap Nominatim (polite 1 req/s, cached)."""
    global _last_nominatim_call

    normalized = _validate_input(address)
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache_key = hashlib.sha256(f"nominatim\0{normalized}".encode("utf-8")).hexdigest()
    cache_path = cache_dir / f"nominatim-{cache_key}.json"
    now = _now()
    if cache_path.is_file():
        cached = _read_cache(cache_path, now, NOMINATIM_PROVIDER)
        if cached is not None:
            return cached

    elapsed = time.monotonic() - _last_nominatim_call
    if _last_nominatim_call > 0 and elapsed < 1.05:
        _sleep(1.05 - elapsed)
    _last_nominatim_call = time.monotonic()

    query = parse.urlencode({"q": normalized, "format": "jsonv2", "limit": 3})
    req = request.Request(f"{NOMINATIM_ENDPOINT}?{query}", headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except error.HTTPError as exc:
        raise RuntimeError(f"Nominatim geocoder request failed with HTTP {exc.code}") from None
    except (error.URLError, TimeoutError, OSError):
        raise RuntimeError("Nominatim geocoder request failed") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise RuntimeError("Nominatim geocoder response exceeded 1 MiB")

    try:
        raw_matches = json.loads(body)
        if not isinstance(raw_matches, list):
            raise TypeError
        converted = []
        for item in raw_matches:
            if not isinstance(item, dict):
                raise TypeError
            converted.append({
                "address": item.get("display_name"),
                "lat": item.get("lat"),
                "lon": item.get("lon"),
            })
        matches = _validated_matches(converted, NOMINATIM_PROVIDER)
    except (json.JSONDecodeError, KeyError, TypeError):
        raise RuntimeError("Nominatim geocoder returned an invalid response") from None

    fetched_at = _timestamp(_now())
    payload = {
        "matches": matches,
        "provider": NOMINATIM_PROVIDER,
        "fetched_at": fetched_at,
    }
    try:
        _write_cache(cache_path, payload)
    except OSError:
        raise RuntimeError("Nominatim geocode succeeded but its local cache could not be written") from None
    return {**payload, "cached": False, "cache_age_seconds": None}


def geocode_any(address: str, cache_dir: Path, *, city: str = "", currency: str = "USD", provider: str = "auto") -> dict:
    """Worldwide geocoder: uses US Census for US cities with Nominatim fallback, Nominatim elsewhere."""
    if provider == "census":
        return geocode_address(address, cache_dir)
    if provider == "nominatim":
        return geocode_nominatim(address, cache_dir)
    if is_us_city(city, currency):
        try:
            result = geocode_address(address, cache_dir)
            if result.get("matches"):
                return result
        except RuntimeError:
            pass
    return geocode_nominatim(address, cache_dir)


__all__ = ["geocode_address", "geocode_any", "geocode_nominatim"]
