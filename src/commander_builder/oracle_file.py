"""Read a capture-lane oracle file as an offline card lookup.

WHY (2026-12-20). The capture lane's ``oracle-names:`` form writes real
Scryfall oracle data for a list of names as one compact JSON file
(``{"_provenance": ..., "cards": {name: {...}}}``; the per-card
``/cards/named`` captures use a ``cards`` LIST of the same kind of
entry). Those files are the only real oracle text a machine without
Scryfall access has, and the two offline readers added on this date
(``commander_reading``, ``goldfish``) need to run from them: in tests,
in CI, and on a box whose local snapshot cache is empty.

This module is the one loader. It returns a ``lookup(name) -> dict |
None`` with the same contract as ``scryfall_client.lookup_card``, so it
can be passed wherever those modules take a ``lookup``. It never
touches the network and never fills in a field the file does not have.

Names resolve case-insensitively, by full name or by FRONT-face name
(a decklist says "Ojer Taq, Deepest Foundation"; Scryfall's name is
"Ojer Taq, Deepest Foundation // Temple of Civilization").
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Iterable, Optional

Lookup = Callable[[str], Optional[dict]]


def _key(name: str) -> str:
    return " ".join(str(name).strip().lower().split())


def index_cards(cards: Iterable[dict]) -> dict[str, dict]:
    """``{folded name: card}`` with front-face aliases. A full-name entry
    always wins over a front-face alias of another card."""
    full: dict[str, dict] = {}
    front: dict[str, dict] = {}
    for card in cards:
        if not isinstance(card, dict):
            continue
        name = card.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        full.setdefault(_key(name), card)
        if " // " in name:
            front.setdefault(_key(name.split(" // ", 1)[0]), card)
    return {**front, **full}


def load_cards(path: Path) -> list[dict]:
    """Every card entry in one oracle file. Raises ``ValueError`` when the
    file is not one of the two capture shapes (a wrong file should be a
    sentence, not an empty lookup that makes every card "unknown")."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    cards = doc.get("cards") if isinstance(doc, dict) else doc
    if isinstance(cards, dict):
        out = []
        for key, card in cards.items():
            if isinstance(card, dict):
                out.append(card if card.get("name") else {**card, "name": key})
        return out
    if isinstance(cards, list):
        return [c for c in cards if isinstance(c, dict)]
    raise ValueError(f"{path}: not an oracle capture (no `cards` mapping or list)")


def lookup_from_files(paths: Iterable[Path]) -> Lookup:
    """A lookup over one or more oracle files (earlier files win)."""
    index: dict[str, dict] = {}
    for path in paths:
        for key, card in index_cards(load_cards(Path(path))).items():
            index.setdefault(key, card)

    def lookup(name: str) -> Optional[dict]:
        card = index.get(_key(name)) if name else None
        return dict(card) if card is not None else None

    return lookup


def chain(*lookups: Optional[Lookup]) -> Lookup:
    """First non-None answer from several lookups; an exception in one
    counts as a miss (same tolerance as ``deck_health._lookup_card_safe``)."""
    active = [fn for fn in lookups if fn is not None]

    def lookup(name: str) -> Optional[dict]:
        for fn in active:
            try:
                card = fn(name)
            except Exception:  # noqa: BLE001 - one bad source must not sink a read
                card = None
            if card is not None:
                return card
        return None

    return lookup
