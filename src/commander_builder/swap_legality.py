"""Is the card coming IN a card this deck may hold at all?

2026-12-31 (review round 5, F01 / F02 / F03). Three questions were asked
on some paths into a deck file and not on others, so a swap built by the
bandit, the swap search or ``commander-iterate --auto-propose`` could
write a card that is banned in Commander, a card outside the commander's
colour identity, or a name that is no card at all (Forge then plays the
deck one card short). They are answered here, once, and
``user_guards`` asks them for every swap on every path:

  ``unknown_card``  the name resolves to a real card;
  ``banned``        the card is not banned in Commander (``ban_list``);
  ``off_colour``    its colour identity fits the commander's.

These are not selectable guards (``user_guards.STANDING_GUARDS``): they
run whatever guard list the caller narrowed to, like the Sol Ring rule.

WHAT "RESOLVES" MEANS. A local oracle snapshot of the name, else (when
the caller allows the network) Scryfall's exact-name lookup. Three
answers, because "Scryfall says there is no such card" and "this machine
could not ask" are different facts and the refusal says which:

  ``KNOWN``       a card object was read;
  ``MISSING``     Scryfall answered and has no card of that name;
  ``UNVERIFIED``  no local snapshot, and Scryfall was not asked or could
                  not be reached.

Both ``MISSING`` and ``UNVERIFIED`` are REFUSED: an unresolved name is
not written. ``COMMANDER_BUILDER_ALLOW_UNRESOLVED_CARDS=1`` is the
override for a machine that is offline with no card data; under it the
swap goes through and a "not checked" note is filed for it, so the pass
is never silent. Basic lands always resolve.

Core-layer module: no web imports.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional

from .collection import _APOSTROPHE_VARIANTS, match_key

UNKNOWN_CARD = "unknown_card"
BANNED = "banned"
OFF_COLOUR = "off_colour"
GUARDS = (UNKNOWN_CARD, BANNED, OFF_COLOUR)

KNOWN = "known"
MISSING = "missing"
UNVERIFIED = "unverified"

ALLOW_UNRESOLVED_ENV = "COMMANDER_BUILDER_ALLOW_UNRESOLVED_CARDS"
_SEPARATOR = " // "


def allow_unresolved() -> bool:
    return os.environ.get(ALLOW_UNRESOLVED_ENV, "").strip() == "1"


def plain_name(name: str) -> str:
    """``name`` with typographic apostrophes written as ASCII ``'`` and
    whitespace collapsed: the spelling Scryfall and Forge use, and the
    one a deck line is written in."""
    return " ".join(str(name or "").translate(_APOSTROPHE_VARIANTS).split())


def _queries(name: str) -> list[str]:
    plain = plain_name(name)
    out = [plain]
    if _SEPARATOR in plain:
        out.append(plain.split(_SEPARATOR, 1)[0].strip())
    return [q for q in out if q]


def _is_card(obj, name: str) -> bool:
    """A lookup answered with a card object for ``name``. A card whose own
    name is a different card (a fuzzy or stubbed answer) does not count
    when it carries a name at all."""
    if not isinstance(obj, dict) or not obj:
        return False
    own = obj.get("name")
    if not isinstance(own, str) or not own.strip():
        return True
    want = match_key(name)
    return match_key(own) == want or match_key(own.split(_SEPARATOR, 1)[0]) == want


def resolve_card(name: str, *, network: bool = False) -> tuple[str, Optional[dict]]:
    """``(KNOWN | MISSING | UNVERIFIED, card or None)`` for one name.

    The local snapshots are read first and never cost a request. With
    ``network`` a miss is asked of Scryfall; an exception, or an open
    network breaker (``scryfall_client.network_breaker_open``), is
    ``UNVERIFIED``, and only an answer of "no such card" is ``MISSING``.
    Never raises.
    """
    from . import scryfall_client as sc
    queries = _queries(name)
    if not queries:
        return MISSING, None
    for query in queries:
        try:
            card = sc.lookup_card(query, cache_only=True)
        except Exception:  # noqa: BLE001 - a broken cache is a miss
            card = None
        if _is_card(card, name):
            return KNOWN, card
    if not network:
        return UNVERIFIED, None
    for query in queries:
        if sc.network_breaker_open():
            return UNVERIFIED, None
        try:
            card = sc.lookup_card(query)
        except Exception:  # noqa: BLE001 - could not ask
            return UNVERIFIED, None
        if _is_card(card, name):
            return KNOWN, card
    if sc.network_breaker_open():
        return UNVERIFIED, None
    return MISSING, None


def _identity(card: Optional[dict]) -> Optional[frozenset]:
    """The card's colour identity, or None when the object does not say
    (a trimmed or stubbed record). A colourless card says ``[]``."""
    if not isinstance(card, dict) or "color_identity" not in card:
        return None
    value = card.get("color_identity")
    if isinstance(value, str):
        return frozenset(value.upper())
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(str(c).upper() for c in value)
    return None


@dataclass
class Finding:
    """What the three questions said about one incoming card."""
    refusals: list[tuple[str, str]] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)


class LegalityChecker:
    """Answers the three questions for the adds of ONE deck. The
    commander's colour identity is read once; each add is read once."""

    def __init__(self, deck_text: str, *, network: bool = False,
                 resolver=None, ban_check=None) -> None:
        self._deck_text = deck_text or ""
        self._network = network
        self._resolver = resolver or resolve_card
        self._ban_check = ban_check
        self._cache: dict[str, Finding] = {}
        self._deck_identity_read = False
        self._deck_identity: Optional[frozenset] = None
        self._deck_identity_note: Optional[str] = None

    # -- the deck's colour identity ---------------------------------------
    def _commander_identity(self) -> tuple[Optional[frozenset], Optional[str]]:
        if self._deck_identity_read:
            return self._deck_identity, self._deck_identity_note
        self._deck_identity_read = True
        from .dck_utils import section_card_names
        commanders = section_card_names(self._deck_text, "Commander")
        if not commanders:
            self._deck_identity_note = (
                "the deck names no commander, so colour identity was not checked")
            return None, self._deck_identity_note
        colours: set = set()
        for commander in commanders:
            _status, card = self._resolver(commander, network=self._network)
            identity = _identity(card)
            if identity is None:
                self._deck_identity_note = (
                    f"the commander {plain_name(commander)} could not be read "
                    f"from the card data, so colour identity was not checked")
                return None, self._deck_identity_note
            colours |= identity
        self._deck_identity = frozenset(colours)
        return self._deck_identity, None

    # -- one add ----------------------------------------------------------
    def check(self, add: Optional[str]) -> Finding:
        if not add:
            return Finding()
        key = match_key(add)
        if key not in self._cache:
            self._cache[key] = self._check(add)
        return self._cache[key]

    def _banned(self, name: str) -> Optional[str]:
        from . import ban_list
        check = self._ban_check or ban_list.check_banned
        try:
            report = check([name])
        except Exception:  # noqa: BLE001 - the check documents "never raises"
            return None
        for entry in report.get("banned") or []:
            return f"{name} is banned in Commander ({entry.get('source', 'ban list')})"
        for entry in report.get("not_in_format") or []:
            return (f"{name} is not legal in Commander "
                    f"({entry.get('source', 'card data')})")
        return None

    def _check(self, add: str) -> Finding:
        from .staples import is_basic_land
        found = Finding()
        name = plain_name(add)
        if is_basic_land(name):
            return found
        status, card = self._resolver(add, network=self._network)
        own = (card or {}).get("name") if isinstance(card, dict) else None
        banned = self._banned(own if isinstance(own, str) and own.strip() else name)
        if banned:
            found.refusals.append((BANNED, banned))
        if status != KNOWN:
            why = ("Scryfall has no card of that name" if status == MISSING else
                   "it is not in the local card data and Scryfall was not reached")
            if allow_unresolved():
                found.notes.append((
                    UNKNOWN_CARD,
                    f"{name} was not resolved to a card ({why}); written because "
                    f"{ALLOW_UNRESOLVED_ENV}=1"))
            else:
                found.refusals.append((
                    UNKNOWN_CARD,
                    f"{name} is not a card name that could be resolved ({why})"))
            return found
        deck_identity, note = self._commander_identity()
        card_identity = _identity(card)
        if deck_identity is None:
            found.notes.append((OFF_COLOUR, note or "colour identity was not checked"))
        elif card_identity is None:
            found.notes.append((
                OFF_COLOUR,
                f"the card data for {name} carries no colour identity, so it "
                f"was not checked against the commander's"))
        elif not card_identity <= deck_identity:
            extra = "".join(c for c in "WUBRG" if c in card_identity - deck_identity)
            have = "".join(c for c in "WUBRG" if c in deck_identity) or "colourless"
            found.refusals.append((
                OFF_COLOUR,
                f"{name} is outside the commander's colour identity "
                f"({extra} is not in {have})"))
        return found
