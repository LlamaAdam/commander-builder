"""Real card and EDHREC data for the round-5 deck-maths tests.

Everything comes from ``fixtures/oracle_deckmath_r5_2027-01-01.json.gz``
(see its ``_provenance``): Scryfall records copied from the local
snapshot cache and EDHREC average decks / one commander page copied from
the tool's own cache. Nothing here is hand-written card data.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Optional

from commander_builder.edhrec_client import AverageDeck, CardEntry, CommanderPage

_PATH = Path(__file__).parent / "fixtures" / "oracle_deckmath_r5_2027-01-01.json.gz"
_DOC = json.loads(gzip.decompress(_PATH.read_bytes()).decode("ascii"))
CARDS: dict = _DOC["cards"]
_BY_KEY: dict = {}
for _name, _card in CARDS.items():
    for _alias in (_name, _card.get("name") or _name,
                   (_card.get("name") or _name).split(" // ")[0]):
        _BY_KEY.setdefault(_alias.strip().lower(), _card)


def lookup(name: str, *_args, **_kwargs) -> Optional[dict]:
    """Offline lookup over the fixture (exact name or front-face name)."""
    card = _BY_KEY.get((name or "").strip().lower())
    return dict(card) if card else None


def card(name: str) -> dict:
    found = lookup(name)
    assert found is not None, f"{name} is not in the fixture"
    return found


def average_deck(key: str) -> AverageDeck:
    d = _DOC["edhrec"]["average_decks"][key]
    return AverageDeck(d["commander_name"], d["slug"], d["url"],
                       d.get("bracket_slug"), d.get("budget_slug"),
                       [CardEntry(**c) for c in d["cards"]])


def commander_page(slug: str) -> CommanderPage:
    d = _DOC["edhrec"]["commander_pages"][slug]

    def entries(rows):
        return [CardEntry(**c) for c in rows]

    return CommanderPage(
        d.get("commander_name", slug), slug, "",
        top_cards=entries(d.get("top_cards", [])),
        high_synergy_cards=entries(d.get("high_synergy_cards", [])),
        new_cards=entries(d.get("new_cards", [])),
        category_lists={k: entries(v) for k, v in d["category_lists"].items()},
    )
