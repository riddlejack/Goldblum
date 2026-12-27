"""Which apartments each roommate likes, as they send it back from the shared page."""

from __future__ import annotations

import hashlib
import json
import re

from .store import now

_HEADER = re.compile(r"^\W*(.{1,60}?)['’]s picks\b", re.M)
_CODE = re.compile(r"\[([0-9a-f]{6})\]")


def code_of(listing_id: str) -> str:
    """A short name for one listing that stays the same each time the page is made, and says nothing about the source."""
    return hashlib.sha256(str(listing_id).encode()).hexdigest()[:6]


def _path(store):
    return store.workspace / "picks.json"


def load_picks(store) -> dict[str, list[str]]:
    """{name: [listing ids]}, in the order people first sent theirs."""
    try:
        saved = json.loads(_path(store).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {name: entry["likes"] for name, entry in saved.get("people", {}).items()}


def save_picks(store, name: str, codes: list[str]) -> dict:
    """Replace one person's picks. A code for an apartment that is gone is counted and left out."""
    name = " ".join(str(name).split())[:40]
    if not name:
        raise ValueError("Whose picks are these? Give a name.")
    by_code = {code_of(row["id"]): str(row["id"]) for row in store.review_listings()}
    known = [by_code[code] for code in dict.fromkeys(codes) if code in by_code]
    path = _path(store)
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"people": {}}
    # "sam" and "Sam" are one person.
    name = next((old for old in saved["people"] if old.casefold() == name.casefold()), name)
    saved["people"][name] = {"likes": known, "at": now()}
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(saved, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    draft.replace(path)
    return {"name": name, "likes": len(known), "not_found": len(set(codes)) - len(known)}


def read_message(text: str) -> list[tuple[str, list[str]]]:
    """The names and codes in one or more messages copied from the shared page."""
    text = str(text)[:200_000]
    heads = list(_HEADER.finditer(text))
    if not heads:
        raise ValueError("That doesn't look like picks from the shared page. They start with a line such as \"Sam's picks\".")
    ends = [head.start() for head in heads[1:]] + [len(text)]
    return [(head[1], _CODE.findall(text[head.end():end])) for head, end in zip(heads, ends)]


__all__ = ["code_of", "load_picks", "read_message", "save_picks"]
