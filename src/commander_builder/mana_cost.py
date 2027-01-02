"""One place that reads a card's casting cost.

Three modules used to carry their own cost reader (the manabase's fixing
signal, the opening-hand simulation and the goldfish) and each was wrong
in a different way on the same cards. This leaf module (it imports
nothing from the package, so all three can use it) holds the shared
rules:

WHICH COST.
    The cost you pay to put the card on the stack is the FRONT face's.
    Scryfall stores it three ways:

    * ordinary card: top-level ``mana_cost``;
    * adventure and split cards: a top-level ``mana_cost`` holding BOTH
      halves, ``"{1}{B}{B} // {1}{B}{B}"`` (Murderous Rider). Reading
      every symbol made the Rider a six-mana BBBB card;
    * modal / transforming double-faced cards: no top-level cost at all,
      only ``card_faces[0]["mana_cost"]``.

    ``front_mana_cost`` returns the front half in all three cases.

MANA VALUE (rule 202.3).
    Digits count their number, ``{X}`` counts 0 off the stack, a coloured,
    hybrid, Phyrexian, colourless or snow symbol counts 1, and a
    monocoloured hybrid ``{2/W}`` counts 2.

PAYMENT (rule 107.4).
    ``{G/W}`` is ONE pip either colour pays. ``{2/W}`` is paid as its
    colour (one mana; paying {2} instead is legal and not modelled).
    A Phyrexian symbol can be paid with life, so it demands no colour:
    it is counted as one mana of any type, which is a floor (the model
    never spends life).
"""

from __future__ import annotations

import re
from typing import Iterable, Optional, Sequence

WUBRG = "WUBRG"
_SYMBOL = re.compile(r"\{([^}]+)\}")
_FACE_SPLIT = re.compile(r"\s+//\s+")


def front_mana_cost(card: Optional[dict]) -> str:
    """The front face's printed mana cost ("" when there is none)."""
    if not card:
        return ""
    cost = card.get("mana_cost") or ""
    if not cost.strip():
        faces = card.get("card_faces") or []
        cost = ((faces[0] or {}).get("mana_cost") or "") if faces else ""
    return _FACE_SPLIT.split(cost.strip(), maxsplit=1)[0] if cost else ""


def symbols(mana_cost: str) -> list[str]:
    """Upper-cased symbol bodies of the FRONT half of a cost string."""
    front = _FACE_SPLIT.split((mana_cost or "").strip(), maxsplit=1)[0]
    return [s.upper() for s in _SYMBOL.findall(front)]


def _is_phyrexian(token: str) -> bool:
    return "P" in token.split("/")


def _symbol_value(token: str) -> float:
    if token.isdigit():
        return float(token)
    if token in ("X", "Y", "Z"):
        return 0.0
    parts = token.split("/")
    digits = [int(p) for p in parts if p.isdigit()]
    if digits:
        return float(max(digits))          # {2/W} is worth 2
    if token.startswith("H") and len(token) == 2:
        return 0.5                          # half mana (un-cards)
    return 1.0


def mana_value(mana_cost: str) -> float:
    """Mana value of the front half of ``mana_cost`` (X counted as 0)."""
    return sum(_symbol_value(tok) for tok in symbols(mana_cost))


def color_pips(mana_cost: str) -> dict[str, int]:
    """FIXING signal: per-colour pip counts, a hybrid counting for BOTH.

    This is the manabase's "how much of each colour do the spells ask
    for" weight, not a payment model; ``payment_cost`` is that.
    """
    pips = {c: 0 for c in WUBRG}
    for token in symbols(mana_cost):
        if token.isdigit() or token in ("X", "Y", "Z"):
            continue
        for part in token.split("/"):
            if part in pips:
                pips[part] += 1
    return {c: n for c, n in pips.items() if n}


def payment_cost(mana_cost: str) -> tuple[tuple, int, bool]:
    """``(coloured pips, generic, has_x)`` for the front half of a cost.

    Each pip is a frozenset of the colours that can pay it.
    """
    pips: list[frozenset] = []
    generic = 0
    has_x = False
    for token in symbols(mana_cost):
        if token.isdigit():
            generic += int(token)
        elif token in ("X", "Y", "Z"):
            has_x = True
        elif _is_phyrexian(token):
            generic += 1                    # life can pay: no colour demand
        else:
            colours = frozenset(p for p in token.split("/") if p in WUBRG)
            if colours:
                pips.append(colours)
            else:
                generic += 1                # {C}, {S}: no colour demand
    return tuple(pips), generic, has_x


def match_pips(
    pips: Sequence, sources: Sequence,
) -> Optional[list[int]]:
    """Assign one distinct source to every coloured pip, or None.

    ``pips`` are colour sets a pip accepts; ``sources`` are colour sets a
    land or rock can make. A dual land pays one pip, not one of each of
    its colours, so this is a bipartite matching (Kuhn's augmenting
    paths; the graph is at most a dozen nodes a side). Returns the
    source index used for each pip, in pip order. The answer does not
    depend on the order the sources are listed in.
    """
    demands = [frozenset(p) for p in pips]
    if not demands:
        return []
    if len(demands) > len(sources):
        return None
    owner = [-1] * len(sources)             # source index -> pip index

    def _augment(pip_idx: int, seen: set) -> bool:
        for si, made in enumerate(sources):
            if si in seen or not (demands[pip_idx] & frozenset(made)):
                continue
            seen.add(si)
            if owner[si] < 0 or _augment(owner[si], seen):
                owner[si] = pip_idx
                return True
        return False

    for idx in range(len(demands)):
        if not _augment(idx, set()):
            return None
    used = [-1] * len(demands)
    for si, pip_idx in enumerate(owner):
        if pip_idx >= 0:
            used[pip_idx] = si
    return used


def pips_payable(pips: Iterable, sources: Sequence) -> bool:
    """Can ``sources`` pay every coloured pip at the same time?"""
    return match_pips(list(pips), sources) is not None
