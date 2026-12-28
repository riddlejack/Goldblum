"""Keep checking a saved search and send a message only when there is something worth reading."""
from __future__ import annotations

from datetime import datetime
import json
import math
import os
import re
import time
from http.client import HTTPException
from urllib import error, request
from urllib.parse import parse_qs, urlsplit, urlunsplit

from . import __version__, cli
from .config import load_config
from .find import _plural, gather, home_rows, might_fit_too, not_timed_yet, repost_key, tally
from .ranking import _fmt_money
from .store import now

USER_AGENT = f"goldblum/{__version__} (+https://github.com/riddlejack/goldblum)"
MIN_INTERVAL_SECONDS = 600
MAX_MESSAGE_CHARS = 1800  # Discord stops at 2,000 characters, ntfy at 4,096 bytes.
_sleep = time.sleep


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):  # A message must only go to the address the person typed.
        return None


def parse_interval(text: str) -> int:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(m|min|minutes?|h|hours?|d|days?)?\s*", str(text).lower())
    if not match:
        raise ValueError("Write the interval like 30m, 2h or 1d")
    seconds = float(match.group(1)) * {"m": 60, "h": 3600, "d": 86400}[(match.group(2) or "m")[0]]
    if not MIN_INTERVAL_SECONDS <= seconds <= 7 * 86400:
        raise ValueError("Check between every 10m and every 7d; more often is unkind to the sites and gets you blocked")
    return int(seconds)


# --- Messages ---------------------------------------------------------------------------------------------------------

def describe_home(event: dict) -> str:
    """Rent each, everyone's commute and the link. Never where anyone works."""
    home = event["home"]

    def figure(value):
        return "?" if value is None else f"{value:g}"

    facts = [f"{_fmt_money(home['rent_each'], home['currency'])} each"]
    if event["kind"] == "price_drop":
        facts[0] += f" (was {_fmt_money(event['previous_rent_each'], home['currency'])})"
    if home["bedrooms"] is not None:
        facts.append(f"{figure(home['bedrooms'])} bed" + (f" / {figure(home['bathrooms'])} bath" if home["bathrooms"] is not None else ""))
    lines = [("Price drop: " if event["kind"] == "price_drop" else "New: ") + " ".join(str((home["address"] if cli.names_a_street(home["address"]) else home["title"] or home["address"]) or "Apartment").split())[:160],
             ", ".join(facts)]
    trips = [f"{c['name']} {'about ' if home['approximate'] or c.get('rough') else ''}{c['minutes']} min" + (f" {c['mode']}" if c["mode"] else "") for c in home["commutes"] if c["minutes"] is not None]
    if trips:
        lines.append(", ".join(trips))
    if home["unknown"]:
        lines.append("Ask about: " + ", ".join({"income_restricted": "income limits or a waiting list", "short_stay": "the price of a longer lease", "per_bed": "whether the price is for one bed"}.get(x) or x.replace("_", " ") for x in home["unknown"]))
    if home["url"]:
        lines.append(home["url"])
    return "\n".join(lines)


def notify_target(url: str) -> tuple[str, str]:
    """Return (service, address), accepting ntfy://host/topic for a self-hosted ntfy server."""
    url = url.strip()
    if not url.isascii() or not url.isprintable() or " " in url:
        raise ValueError("The --notify address has a space or an unusual character in it. Copy it again; the address is not repeated here because it is a secret.")
    try:
        parts = urlsplit(url)
        parts.port
    except ValueError:  # Python's own message would quote the address.
        raise ValueError("The --notify address is not a valid link") from None
    if parts.scheme in ("ntfy", "ntfys"):
        path = parts.path.strip("/")
        # ntfy://topic means ntfy.sh, ntfy://host/topic any other server.
        url = f"https://{parts.netloc}/{path}" if path else f"https://ntfy.sh/{parts.netloc}"
        parts = urlsplit(url)
        service = "ntfy"
    else:
        host = (parts.hostname or "").lower()
        service = ("ntfy" if host == "ntfy.sh" or host.startswith("ntfy.")
                   else "discord" if host in ("discord.com", "discordapp.com", "canary.discord.com", "ptb.discord.com")
                   else "slack" if host in ("hooks.slack.com", "hooks.slack-gov.com")
                   else "telegram" if host == "api.telegram.org" else "webhook")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("The --notify address must be a full link, such as https://ntfy.sh/your-secret-topic")
    if service == "ntfy" and (not parts.path.strip("/") or "/" in parts.path.strip("/")):
        raise ValueError("An ntfy address needs one topic, such as https://ntfy.sh/your-secret-topic")
    if service == "telegram" and (not re.fullmatch(r"/bot[^/]+/sendMessage", parts.path) or not parse_qs(parts.query).get("chat_id")):
        raise ValueError("Telegram needs https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=<ID>")
    return service, url


def payload_for(service: str, url: str, title: str, text: str, events: list[dict]) -> tuple[str, dict]:
    parts = urlsplit(url)
    link = next((e["home"]["url"] for e in events if e["home"]["url"]), None) if len(events) == 1 else None
    if service == "ntfy":
        body = {"topic": parts.path.strip("/"), "title": title, "message": text, "tags": ["house"]}
        return urlunsplit((parts.scheme, parts.netloc, "/", parts.query, "")), body | ({"click": link} if link else {})
    if service == "discord":  # Listing text is written by strangers, so it may not ping anyone.
        return url, {"content": f"**{title}**\n{text}", "allowed_mentions": {"parse": []}}
    if service == "slack":
        safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return url, {"text": f"*{title}*\n{safe}"}
    if service == "telegram":
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")), {
            "chat_id": parse_qs(parts.query)["chat_id"][0], "text": f"{title}\n\n{text}", "disable_web_page_preview": True}
    keep = ("id", "title", "address", "url", "currency", "rent_each", "rent_total", "bedrooms", "bathrooms", "score", "commutes", "unknown")
    return url, {"app": "goldblum", "title": title, "text": text, "homes": [
        {"kind": e["kind"], "previous_rent_each": e.get("previous_rent_each"), **{k: e["home"][k] for k in keep}} for e in events]}


def send(url: str, title: str, text: str, events: list[dict] | None = None) -> None:
    """Post one message. Errors never repeat the address, because it usually contains a secret."""
    service, address = notify_target(url)
    target, body = payload_for(service, address, title, text, events or [])
    req = request.Request(target, data=json.dumps(body, allow_nan=False).encode(), method="POST",
                          headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with request.build_opener(_NoRedirect()).open(req, timeout=20) as response:
            response.read(64 * 1024)
    except error.HTTPError as exc:
        raise RuntimeError(f"{service} refused the message (HTTP {exc.code})") from None
    except (error.URLError, HTTPException, ValueError, OSError):
        raise RuntimeError(f"{service} could not be reached") from None


# --- What has changed -------------------------------------------------------------------------------------------------

def _read(path) -> dict:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        saved = None
    except (OSError, ValueError):
        raise RuntimeError(f"{path} is unreadable. Delete it to start watching afresh.") from None
    return saved if isinstance(saved, dict) and saved.get("version") == 1 else {"version": 1, "started_at": None, "sources": [], "homes": {}, "sent": []}


def _write(path, value) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
    if os.name == "posix":
        temp.chmod(0o600)
    temp.replace(path)


def verdict(home: dict) -> bool | None:
    """True if the home is worth a message, False if it breaks a limit, None while a deciding fact is missing.

    A missing bathroom count or pet policy doesn't hold a message back, and the message says what the ad leaves out."""
    if home["over_limits"] or home["ruled_out"]:
        return False
    unknown = set(home["unknown"])
    if home["rent_each"] is None or home["untimed"] or "bedrooms" in unknown:
        return None
    return True


def compare(memory: dict, homes: list[dict], sources_ok: set[str], configured: set[str]) -> list[dict]:
    """Update ``memory`` for homes with nothing to say and return events for the rest, best first.

    A source is silent the first time it answers, so one that was down during the first run does not flood the phone.
    """
    known, fresh = set(memory["sources"]), []
    first_run = memory["started_at"] is None
    seen_keys = set(memory["sent"])
    for home in homes:
        saved = memory["homes"].get(home["id"])
        passes, cost, key = verdict(home), home["rent_total"], repost_key(home)
        baseline = first_run or (home["source"] in configured and home["source"] not in known)
        if saved is None and baseline and home["untimed"]:  # Not judged yet, so it is not old news either.
            memory["homes"][home["id"]] = {"low": cost, "state": "waiting"}
        elif saved is None and baseline:
            memory["homes"][home["id"]] = {"low": cost, "state": "seen"}
            if key:
                seen_keys.add(key)
        elif home["copy_of"]:
            continue  # The same home on another site; its leading listing speaks for it.
        elif saved is None or saved["state"] == "waiting":
            known_elsewhere = any(memory["homes"].get(c["id"], {}).get("state") == "seen" for c in home["also_on"])
            if passes and not known_elsewhere and (key is None or key not in seen_keys):
                fresh.append({"kind": "new", "home": home, "key": key})
                if key:
                    seen_keys.add(key)
                memory["homes"][home["id"]] = {"low": cost, "state": "waiting"}  # Until the message has really gone.
            else:
                memory["homes"][home["id"]] = {"low": cost, "state": "waiting" if passes is None else "seen"}
        elif cost is not None and saved["low"] is not None and cost <= saved["low"] - 1:
            if passes:
                fresh.append({"kind": "price_drop", "home": home, "key": key,
                              "previous_rent_each": round(saved["low"] * home["rent_each"] / cost, 2) if cost else saved["low"]})
            elif passes is False:
                saved["low"] = cost
        elif saved["low"] is None:
            saved["low"] = cost
    memory["sources"] = sorted(known | sources_ok)
    memory["sent"] = sorted((seen_keys - {e["key"] for e in fresh}) - {None})
    return sorted(fresh, key=lambda e: -(e["home"]["score"] or 0))


def messages(events: list[dict]) -> list[tuple[str, str, list[dict]]]:
    """Group events into as few messages as fit."""
    groups: list[list[tuple[dict, str]]] = []
    for event in events:
        text = describe_home(event)[:MAX_MESSAGE_CHARS]
        if not groups or sum(len(t) + 2 for _, t in groups[-1]) + len(text) > MAX_MESSAGE_CHARS:
            groups.append([])
        groups[-1].append((event, text))
    result = []
    for group in groups:
        found = [e for e, _ in group]
        new, drops = sum(e["kind"] == "new" for e in found), sum(e["kind"] == "price_drop" for e in found)
        title = " and ".join(x for x in (_plural(new, "new home") if new else "", _plural(drops, "price drop") if drops else "") if x)
        result.append((title, "\n\n".join(t for _, t in group), found))
    return result


def check(store, notify: str | None, say) -> dict:
    """One round: collect, time what is new, compare with last time, send."""
    path = store.workspace / "watch.json"
    memory = _read(path)
    outcome = gather(store, lambda stage, status, message: say("  ! " + message) if status == "warning" else None)
    value = cli.state(store)
    config, homes = value["config"], home_rows(value)
    configured = {s["id"] for s in config.get("sources", []) if s.get("enabled")}
    first = memory["started_at"] is None
    if first and configured and not outcome["sources_ok"]:
        say("No source answered, so there is nothing to compare with yet. The next run starts the watch.")
        return {"homes": len(homes), "events": [], "sent": 0, "baseline": False}
    if first and value.get("commute_problem") and not any(c["minutes"] is not None for h in homes for c in h["commutes"]):
        say(f"{value['commute_problem']} There is nothing to compare with yet. The next run starts the watch.")
        return {"homes": len(homes), "events": [], "sent": 0, "baseline": False}
    events = compare(memory, homes, outcome["sources_ok"], configured)
    if first:
        memory["started_at"] = now()
    _write(path, memory)
    counts = tally(homes)
    summary = f"{counts['passing']:,} of {_plural(counts['homes'], 'apartment')} fit every limit"
    if counts["to_check"]:
        summary += f", {might_fit_too(counts['to_check'])}"
    if counts["untimed"]:
        summary += f", {not_timed_yet(counts['untimed'])}"
    if first:
        say(f"Watching from here: {summary}. You will hear about new ones and price drops.")
        return {"homes": len(homes), "events": [], "sent": 0, "baseline": True}
    sent, failure = 0, None
    for title, text, group in messages(events):
        if notify:
            try:
                send(notify, title, text, group)
            except RuntimeError as exc:
                failure = str(exc)
                say(f"  ! {exc}. These apartments will be sent again next time.")
                break
        else:
            say(f"{title}\n{text}")
        for event in group:  # Remember each message as soon as it has gone, so a crash cannot repeat it.
            memory["homes"][event["home"]["id"]] = {"low": event["home"]["rent_total"], "state": "seen"}
            if event["key"]:
                memory["sent"] = sorted({*memory["sent"], event["key"]})
        _write(path, memory)
        sent += len(group)
    say(f"{summary}, {len(events)} to tell you about" + (f", {sent} sent." if notify else "."))
    return {"homes": len(homes), "events": events, "sent": sent, "baseline": False, "error": failure}


def watch(store, every: str = "30m", notify: str | None = None, once: bool = False, say=print) -> int:
    pause = parse_interval(every)
    if notify:
        notify_target(notify)
    load_config(store.workspace)
    if not notify:
        say("No --notify address, so news is only printed here.")

    def stamped(message):
        say(f"{datetime.now():%b %d %H:%M}  {message}")

    while True:
        failed = False
        try:
            failed = bool(check(store, notify, stamped).get("error"))
        except (ValueError, OSError, RuntimeError) as exc:  # A bad round must not end an overnight watch.
            failed = True
            stamped(f"! This round failed: {exc}")
        if once:
            return 1 if failed else 0
        stamped(f"Next check in {math.ceil(pause / 60)} minutes (Ctrl-C to stop)")
        _sleep(pause)


def test_message(store, notify: str) -> None:
    """Send one invented home, so people know the address works before waiting for a real one."""
    names = [str(p.get("name") or p["id"]) for p in load_config(store.workspace).get("people", [])] or ["Alex"]
    home = {"id": "test", "title": "Test message from Goldblum", "address": "Test message from Goldblum, not a real home",
            "url": "https://github.com/riddlejack/goldblum", "currency": load_config(store.workspace)["currency"], "rent_each": 1000, "rent_total": 1000 * len(names),
            "bedrooms": len(names), "bathrooms": 1, "score": 100, "unknown": [],
            "commutes": [{"name": n, "minutes": 20, "mode": "transit", "cap": 30, "over": False} for n in names]}
    event = {"kind": "new", "home": home}
    send(notify, "Goldblum can reach you", describe_home(event), [event])


__all__ = ["check", "compare", "describe_home", "messages", "parse_interval", "send", "test_message", "watch"]
