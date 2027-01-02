"""Which cards of a deck are banned in Commander, with the date the
answer is good for.

WHY THIS MODULE (2026-12-26). The bracket audit checked Game Changers,
combos, extra turns and land denial but never the ban list: Commander
Spellbook's second opinion was the only thing that noticed Mana Crypt and
Flash in a real list. ``deck_legality.scan_banned`` already reads
``legalities.commander`` from the local oracle snapshots, but it answers
"unverified" for every card on a machine without snapshots (a fresh
clone, CI), and a snapshot written before a ban keeps saying "legal"
forever (snapshots have no expiry). An audit needs an answer on any
machine, and needs to say how old it is.

TWO SOURCES, THE NEWER ONE WINS PER CARD.

  * the local oracle snapshot of the card (``legalities.commander``),
    read cache-only, dated by the file's modification time;
  * ``data/commander_banned.json``: every card Scryfall marked banned in
    Commander on its ``as_of`` date, captured through the CI capture lane
    and checked against WotC's own Banned and Restricted page captured in
    the same run (its 40 named cards are all in it). Never typed by hand.

A snapshot newer than the list is trusted as it reads (a card banned or
unbanned after the list's date). A snapshot older than the list, or no
snapshot, is answered from the list: on it means banned, not on it means
not banned as of that date. So a stale snapshot can neither hide a ban
(Mana Crypt, banned 2024-09) nor keep one alive (Griselbrand, unbanned
2026-12-14).

WHAT IT DOES NOT COVER. Lutri, the Spellchaser is banned only as a
companion and a ``.dck`` file has no companion slot; it is named in
``notes`` when present and never reported as banned. Cards that are
simply not legal in the format (silver border, Conspiracy draft cards
Scryfall marks ``not_legal``) are reported apart from banned ones, and
only a snapshot can know them.

Core-layer module: no web imports, no network.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

BUNDLED_PATH = Path(__file__).parent / "data" / "commander_banned.json"
#: Past this age the report says the bundled list may have missed a ban
#: announcement (same figure, same reasoning, as
#: ``deck_legality.STALE_SNAPSHOT_DAYS``).
STALE_LIST_DAYS = 45
_COMPANION_ONLY = "lutri, the spellchaser"

# name -> (card dict or None, the date its data is from or None).
DatedLookup = Callable[[str], tuple[Optional[dict], Optional[date]]]


def _front(name: str) -> str:
    return str(name).split(" // ")[0].strip().lower()


# path -> ((mtime_ns, size), (as_of, names)). ``check_banned`` runs once per
# deck and an audit reads hundreds of decks; the file is parsed again only
# when its stamp changes.
_BUNDLED_CACHE: dict[str, tuple[tuple[int, int], tuple[Optional[date], dict[str, str]]]] = {}


def load_bundled(path: Optional[Path] = None) -> tuple[Optional[date], dict[str, str]]:
    """``(as_of, {lowercase front-face name: display name})`` from the
    bundled list; ``(None, {})`` when the file cannot be read. The dict is
    a fresh copy on every call."""
    target = path or BUNDLED_PATH
    try:
        stat = target.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None, {}
    cached = _BUNDLED_CACHE.get(str(target))
    if cached is not None and cached[0] == stamp:
        return cached[1][0], dict(cached[1][1])
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        as_of = date.fromisoformat(str(data["as_of"]))
        listed = {_front(n): str(n) for n in data["banned"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None, {}
    _BUNDLED_CACHE[str(target)] = (stamp, (as_of, listed))
    return as_of, dict(listed)


def card_legality(card: Optional[dict]) -> Optional[str]:
    """``legalities.commander`` of a Scryfall object, or ``legal_commander``
    of the trimmed oracle rows the capture lane writes. None when absent."""
    if not isinstance(card, dict):
        return None
    legalities = card.get("legalities")
    value = legalities.get("commander") if isinstance(legalities, dict) else None
    if value is None:
        value = card.get("legal_commander")
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def snapshot_lookup(name: str) -> tuple[Optional[dict], Optional[date]]:
    """The local oracle snapshot of ``name`` and the date it was written.
    Cache-only: never fetches. ``(None, None)`` on a miss."""
    try:
        from .scryfall_client import _cache_path
        path = _cache_path(name)
        stamp = path.stat().st_mtime
        card = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - a missing or broken snapshot is "unknown"
        return None, None
    return card, datetime.fromtimestamp(stamp, tz=timezone.utc).date()


def check_banned(names: Iterable[str], *, lookup: Optional[DatedLookup] = None,
                 bundled_path: Optional[Path] = None,
                 today: Optional[date] = None) -> dict:
    """Ban check over ``names`` (a deck's commander and main cards).

    Returns::

        {"banned": [{"card", "source"}],        # banned in Commander
         "not_in_format": [{"card", "source"}], # never legal (snapshot only)
         "notes": [str],                        # Lutri; a stale list
         "as_of": "2026-12-26" | None,          # the bundled list's date
         "from_snapshots": int, "from_list": int, "unknown": int,
         "checked": int}

    ``unknown`` counts cards with no answer at all, which can only happen
    when the bundled list is unreadable and the card has no snapshot.
    Never raises.
    """
    lookup = lookup or snapshot_lookup
    as_of, listed = load_bundled(bundled_path)
    today = today or datetime.now(timezone.utc).date()
    out: dict = {"banned": [], "not_in_format": [], "notes": [],
                 "as_of": as_of.isoformat() if as_of else None,
                 "from_snapshots": 0, "from_list": 0, "unknown": 0, "checked": 0}
    seen: set[str] = set()
    for name in names:
        key = _front(name)
        if not key or key in seen:
            continue
        seen.add(key)
        out["checked"] += 1
        try:
            card, written = lookup(name)
        except Exception:  # noqa: BLE001 - one bad lookup must not end the check
            card, written = None, None
        legality = card_legality(card)
        # A snapshot with no date (an injected lookup) is taken as current.
        fresh = legality is not None and (
            as_of is None or written is None or written >= as_of)
        if key == _COMPANION_ONLY:
            out["notes"].append(
                f"{name} is banned only as a companion; a deck file has no "
                f"companion slot, so this is not checked")
        if fresh:
            out["from_snapshots"] += 1
            source = ("local oracle snapshot"
                      + (f" of {written.isoformat()}" if written else ""))
            if legality == "banned":
                out["banned"].append({"card": str(name), "source": source})
            elif legality == "not_legal":
                out["not_in_format"].append({"card": str(name), "source": source})
            continue
        if as_of is None:
            out["unknown"] += 1
            continue
        out["from_list"] += 1
        if key in listed:
            out["banned"].append({
                "card": str(name),
                "source": f"Scryfall's Commander ban list of {as_of.isoformat()}"})
        elif legality == "not_legal":
            # The list holds bans only; an old snapshot is still the only
            # thing that knows a card was never legal.
            out["not_in_format"].append({
                "card": str(name),
                "source": f"local oracle snapshot of {written.isoformat()}"})
    if as_of and out["from_list"] and (today - as_of).days > STALE_LIST_DAYS:
        out["notes"].append(
            f"the bundled ban list is from {as_of.isoformat()} "
            f"({(today - as_of).days} days old) and answered for "
            f"{out['from_list']} card(s); a ban announced since then is "
            f"missed. Refresh the oracle snapshots "
            f"(commander-oracle-refresh --from-bulk --everything)")
    if as_of is None:
        out["notes"].append("the bundled ban list could not be read")
    return out
