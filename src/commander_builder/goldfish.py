"""Goldfish the deck's opening turns: lands, ramp, commander, hand, mana.

WHY (2026-12-20, blind-spots survey gap 2). The owner's complaint about
auto-built decks is that they "don't flow". The repo could see that in
one place only: ``commander-flow``, which reads Forge game logs — forty
minutes of simulation, a patched Forge build, and a pilot (Forge's AI)
whose own habits are mixed into every number. ``consistency`` answers a
narrower question offline (lands only; "ramp is NOT modelled") and feeds
nothing.

This module plays the list by itself — no opponents, no blockers, no
interaction — for the first turns of a few thousand shuffled games and
reports, per turn: lands on the battlefield, land drops missed, mana
available / spent / left unused, cards in hand, and when ramp and the
commander come down. It runs in well under a second, before and after
any swap, with no Forge.

WHAT A GOLDFISH IS, AND IS NOT. It is the list's own speed with a pilot
that plays a land every turn it can and spends its mana. It is NOT a
prediction of a real game: nobody attacks it, nothing it plays is
removed, and it never holds a card for a better moment except the ones
named below. Read it as "what the list can do undisturbed". When a
Forge flow report disagrees, the difference is the pilot or the table,
and that is itself information (the 2026-12-19 Forge runs cast the
owner's four-mana commander on turn 6; this model says the lists can
cast it on turn 3 or 4 — the Forge AI fixes of 2026-12-20 found the
same thing from the other side).

THE MODEL (every simplification, in one place)

* Deal: 7 cards, the mulligan policy of ``consistency`` (keep 2-5
  lands; one free mulligan; London bottoming), reused not re-derived.
* Every turn, including the first, draws a card (multiplayer Commander:
  nobody skips the first draw).
* One land per turn when the hand has one. A spell-front modal
  double-faced card with a land on the back is played as a land (after
  any real land), never cast. A land that says it enters
  tapped, with no condition, gives no mana that turn. Conditional
  tapped lands ("unless you control two or more other lands") are
  treated as untapped: an optimistic simplification. Each land taps for
  one mana of the colours ``deck_builder_manabase.land_color_sources``
  gives it (Gaea's Cradle counts as one).
* Ramp, read from oracle text:
    - land ramp ("search your library for ... land ... onto the
      battlefield"): the lands come out of the library, tapped or not
      as printed; Cultivate-style spells also put one in hand; a
      rebound spell (Terramorph) fetches again the next turn.
    - mana rocks (noncreature artifact with a mana ability): mana the
      turn they are cast; Sol Ring counts two. Every "{T}: Add" line is
      read and the colours merged (a Talisman makes either colour); mana
      in the activation cost is taken off (a Signet nets one); a rock
      that "doesn't untap during your untap step" (Mana Vault, Grim
      Monolith) gives its mana once, the turn it is cast.
    - mana creatures: mana from the following turn.
    - land auras (Wild Growth, Utopia Sprawl) and "whenever you tap a
      land for mana, add one" permanents: extra mana from the following
      turn.
  One-shot mana (Treasures, rituals) is not modelled.
* Spending. If a commander is castable and has not been cast, it is
  cast first (``commander_first=False`` / ``--ramp-before-commander``
  casts castable ramp ahead of it instead: a turn later for the
  commander, more lands). With two commanders (partners, or a commander
  and its Background) both wait in the command zone: the first listed
  is cast as soon as it can be paid, and the second whenever it can be
  paid and the first cannot, or has been cast. Otherwise ramp first while fewer than
  ``RAMP_FIRST_UNTIL_LANDS`` lands are in play (the most expensive
  castable ramp piece, so the mana is used), then the most expensive
  castable spell, repeated until nothing more is castable. Coloured
  costs are paid from sources that make the colour; a hybrid symbol
  takes either colour.
* Held cards. Instants and sorceries the role classifier calls removal,
  a wipe or protection are never cast (a goldfish has nothing to answer
  and nothing to protect from). They stay in hand and are counted.
* Card draw. A one-shot "draw N cards" (or "draw a card") on a spell or
  on a permanent's own enters trigger is drawn. Looting (a draw with a
  discard of as many, ``looting.is_looting``) draws nothing: the card
  count is right, the card quality is not modelled. Repeatable draw
  (Elemental Bond, Skullclamp) and "draw a card for each" are not
  modelled, so cards in hand is a FLOOR for a deck with draw engines.
* Costs are the printed mana cost. Alternative and reduced costs
  (warp, foretell, miracle, convoke, "without paying its mana cost")
  are not used. An ``{X}`` spell is cast with X = 1 and then takes all
  the mana left.
* Hand size is cut to seven at end of turn.
* Only the first cast of each commander is modelled. Commander tax is
  counted per commander, and nothing here ever sends a commander back
  to the command zone, so neither is cast twice and no tax is paid.
  The headline commander numbers are the first commander listed; a
  second commander is reported beside them (``partner``,
  ``partner_timing``, ``partner_cast_pct``), and only when the deck has
  one.

DESIGN CONTRACT (the same as ``consistency``): offline through an
injected ``lookup``; deterministic for a given seed; pure stdlib; and
``None`` rather than a number when the deck is empty or a majority of
its cards cannot be looked up. Unresolved cards stay in the library as
uncastable non-lands, so they can only make the numbers worse.

EXACT MANA STATISTICS (2026-12-26). Beside the simulated games, the
result carries ``mana_stats``: probabilities computed exactly from the
hypergeometric distribution (``exact_mana_stats``), not averaged from the
seeded games — land count of the 7-card opener, land drops on turns 1-4,
and the share of nonland cards castable on curve. They use the deck's
land count only: no ramp, no card draw, no colours. Definitions and
assumptions are in ``exact_mana_stats``'s docstring and are repeated in
the output's ``assumptions`` list.

NO GRADE CHANGES. Nothing here feeds an existing score or signal. With
``COMMANDER_BUILDER_GOLDFISH`` set, the Claude advisor's request gains
a ``goldfish`` key and the deck judge's prompt gains a per-deck block;
unset, both are byte-identical to before.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from . import dck_utils, mana_cost as _mana_cost
from .consistency import (
    FREE_MULLIGANS,
    KEEPABLE_LAND_MAX,
    KEEPABLE_LAND_MIN,
    MAX_MULLIGANS,
    OPENING_HAND_SIZE,
    _bottom_hand,
    _card_identity,
    _front_mana_cost,
    _front_type_line,
    _keepable,
    _make_lookup_cache,
)
from .deck_builder_manabase import land_color_sources
from .looting import is_looting
from .staples import is_basic_land

__all__ = [
    "DEFAULT_TRIALS",
    "DEFAULT_TURNS",
    "ENV_VAR",
    "MAX_TURNS",
    "advisor_payload",
    "compare",
    "exact_mana_stats",
    "flags",
    "format_comparison",
    "format_report",
    "goldfish",
    "is_enabled",
    "main",
    "prompt_block",
]

#: Opt-in for the advisor / deck-judge prompts.
ENV_VAR = "COMMANDER_BUILDER_GOLDFISH"

#: Turns reported by default: the survey's "first six turns".
DEFAULT_TURNS = 6
#: Longest horizon offered. Past this, an undisturbed goldfish says
#: nothing a real game would recognise.
MAX_TURNS = 10
#: 2,000 games put the standard error of a 50% rate near 1.1 points and
#: of an average land count near 0.03, and run in about a second.
DEFAULT_TRIALS = 2000
#: Ramp is cast before other spells while fewer lands than this are in
#: play; from then on the most expensive castable spell goes first.
RAMP_FIRST_UNTIL_LANDS = 5
#: Maximum hand size at end of turn.
MAX_HAND = 7
#: Roles (``staples.classify_role_extended``) whose instants and
#: sorceries a goldfish never casts.
HELD_ROLES = frozenset({"removal", "wipe", "protection"})

# Thresholds for the plain-language flags. Named here, not buried.
FLAG_MISSED_DROP_PCT = 25.0      # a land drop missed this often is a flag
FLAG_MISSED_DROP_BY_TURN = 4
FLAG_NO_EARLY_PLAY_PCT = 25.0    # no spell at all on turns 1-3
FLAG_COMMANDER_LATE_PCT = 50.0   # commander not cast by its mana value + 1
FLAG_EMPTY_HAND = 2.0            # average castable cards in hand at or below this ...
FLAG_UNUSED_MANA = 2.0           # ... with this much mana left unused

Lookup = Callable[[str], Optional[dict]]

_WUBRG = "WUBRG"
_BASIC_TYPES = ("plains", "island", "swamp", "mountain", "forest")


def is_enabled() -> bool:
    """True when ``COMMANDER_BUILDER_GOLDFISH`` opts this run in."""
    return os.environ.get(ENV_VAR, "").strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Card model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _GCard:
    name: str
    is_land: bool = False
    resolved: bool = True
    # -- as a land --------------------------------------------------------
    sources: frozenset = frozenset()     # colours it taps for
    enters_tapped: bool = False
    basic: bool = False
    land_types: frozenset = frozenset()  # "forest", "plains", ...
    mdfc: bool = False                   # spell-front MDFC, played here as a land
    # -- as a spell -------------------------------------------------------
    mv: float = 0.0                      # also read by the mulligan policy
    pips: tuple = ()                     # each a frozenset of colours that pay it
    generic: int = 0
    has_x: bool = False
    held: bool = False
    is_commander: bool = False
    #: "" | "land" | "rock" | "dork" | "aura" | "doubler"
    ramp: str = ""
    mana: tuple = ()                     # colour sets of the mana a rock / dork / aura adds
    rock_tapped: bool = False
    rock_once: bool = False              # "doesn't untap during your untap step"
    fetch_count: int = 0                 # lands a land-ramp spell puts onto the battlefield
    fetch_to_hand: int = 0
    fetch_tapped: bool = False
    fetch_basic_only: bool = True
    fetch_types: frozenset = frozenset()
    needs_land_type: str = ""            # "forest" for Utopia Sprawl
    rebound: bool = False                # resolves again, free, next turn
    draws: int = 0


_SYMBOL = re.compile(r"\{([^}]+)\}")
_REMINDER = re.compile(r"\([^)]*\)")
_NUMBER = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def _parse_cost(mana_cost: str) -> tuple[tuple, int, bool]:
    """``(coloured pips, generic, has_x)`` for a printed mana cost.

    Unlike ``deck_builder_manabase._parse_cost`` (a fixing signal, where
    a hybrid symbol counts for both colours) this is a PAYMENT model: a
    hybrid ``{G/W}`` is one pip that either colour pays; ``{2/W}`` is
    paid as that colour; a Phyrexian ``{W/P}`` demands no colour (life
    can pay it) and is counted as one mana of any type. Only the front
    half of an adventure / split cost is read. The rules live in
    ``mana_cost.payment_cost``, shared with the opening-hand model.
    """
    return _mana_cost.payment_cost(mana_cost)


def _cost_fields(cost: str) -> dict:
    """The cost fields of a ``_GCard`` for a printed (front-face) cost."""
    pips, generic, has_x = _parse_cost(cost)
    return dict(pips=pips, generic=generic, has_x=has_x,
                mv=float(_mana_cost.mana_value(cost)))


def _oracle(card: dict) -> str:
    """Front-face oracle text, lowercased, reminder text removed."""
    text = card.get("oracle_text")
    if text is None:
        faces = card.get("card_faces") or []
        text = (faces[0] or {}).get("oracle_text", "") if faces else ""
    text = re.split(r"\n//\n", text or "", maxsplit=1)[0]
    return _REMINDER.sub("", text).lower()


#: One mana ability that taps the card: its whole cost and what it adds.
_ADD = re.compile(r"(?P<cost>[^:\n]*\{t\}[^:\n]*): add (?P<what>[^.\n]*)")
_STAYS_TAPPED = re.compile(r"doesn't untap during your untap step")
_SEARCH_LAND = re.compile(
    r"search your library for (?P<what>[^.\n]*?) cards?(?P<mid>[^.\n]*?)"
    r"put (?P<which>[^.\n]*?) onto the battlefield(?P<tapped> tapped)?")
_DRAW = re.compile(r"\bdraw (?P<n>a|an|one|two|three|four|five) cards?\b(?! for each)")
_ETB_SELF = re.compile(r"^when (?:~|this \w+) enters")
_LAND_AURA = re.compile(r"enchant (?P<what>land|forest)\b[\s\S]*?adds? an additional")
_LAND_DOUBLER = re.compile(r"whenever you tap a land for mana, add one mana")
_ANY_COLOUR = re.compile(
    r"any color|any one color|any type|any combination of colors"
    r"|different colors")
_MANA_COUNT = re.compile(r"\b(?P<n>one|two|three|four|five) mana\b")
#: A land-ramp card that also gives up a land ("As an additional cost to
#: cast this spell, sacrifice a land", "Sacrifice a land. Search ...").
_SACRIFICE_LAND = re.compile(r"\bsacrifice (?:a|another) land\b")
_SPREE_LAND = re.compile(r"\+ (?P<cost>(?:\{[^}]+\})+) — search your library")


def _mana_from(what: str, identity: frozenset) -> tuple:
    """Colour sets for the mana one activation of "Add <what>" makes."""
    symbols = _SYMBOL.findall(what.upper())
    if symbols and not re.search(r"\bfor each\b|\bx\b", what):
        first = what.split(" or ")[0].split(",")[0]
        count = len(_SYMBOL.findall(first)) or 1
        colours = frozenset(ch for s in symbols for ch in s if ch in _WUBRG)
        return tuple([colours] * count)
    if _ANY_COLOUR.search(what):
        # "Add three mana of any one color" (Gilded Lotus), "two mana in
        # any combination of colors": the number word is the count. A
        # scaling amount ("for each", "X") stays one, a floor.
        count = 1
        number = _MANA_COUNT.search(what)
        if number and not re.search(r"\bfor each\b|\bx\b", what):
            count = _NUMBER.get(number.group("n"), 1)
        return tuple([identity] * count)
    colours = frozenset(ch for s in symbols for ch in s if ch in _WUBRG)
    return (colours,)


def _cost_mana(cost: str) -> int:
    """Mana in an activation cost: "{1}, {T}" is 1, "{T}" is 0."""
    total = 0
    for token in _SYMBOL.findall(cost.upper()):
        if token.isdigit():
            total += int(token)
        elif token not in ("T", "Q", "X", "E"):
            total += 1
    return total


def _tap_mana(text: str, identity: frozenset, skip_sacrifice: bool) -> tuple:
    """Colour sets for the mana a rock or a mana creature nets per turn.

    Every "{T}: Add ..." line is read, not only the first. Each ability
    nets what it adds minus the mana in its own cost (a Signet's "{1},
    {T}: Add {U}{B}" nets one). The card taps once a turn, so the count
    is that of the first ability that nets any mana, and the colours of
    the later ones are merged into it, position by position (a
    Talisman's "{T}: Add {C}" and "{T}: Add {U} or {B}" make one mana
    that can be blue or black). A later ability never raises the count:
    it is often conditional (Fanatic of Rhonas, "Ferocious - {T}: Add
    {G}{G}{G}{G}").

    Not read: a mana ability inside quotes (one the card gives a token)
    and, with ``skip_sacrifice``, one that sacrifices the card.
    """
    merged: Optional[list] = None
    for add in _ADD.finditer(text):
        if '"' in text[text.rfind("\n", 0, add.start()) + 1:add.start()] \
                or '"' in add.group("cost"):
            continue                  # a mana ability of a TOKEN the card makes
        if skip_sacrifice and "sacrifice" in add.group("cost"):
            continue
        made = _mana_from(add.group("what"), identity)
        net = made[:max(0, len(made) - _cost_mana(add.group("cost")))]
        if merged is None:
            if net:
                merged = list(net)
            continue
        for i, colours in enumerate(net[:len(merged)]):
            merged[i] = merged[i] | colours
    return tuple(merged or ())


def _activation_cost(text: str, at: int) -> str:
    """Mana symbols of the activation cost when position ``at`` sits in
    an activated ability ("{2}, {T}, Sacrifice this artifact: Search
    ..."), else "". A quoted ability (one given to a token) is not the
    card's own."""
    line = text[text.rfind("\n", 0, at) + 1:at]
    if ":" not in line or '"' in line:
        return ""
    cost = line.rsplit(":", 1)[0]
    return "".join("{%s}" % s for s in _SYMBOL.findall(cost)
                   if s.upper() not in ("T", "Q", "E"))


def _classify_spell(name: str, card: dict, identity: frozenset, role_of) -> _GCard:
    type_line = _front_type_line(card)
    text = _oracle(card)
    raw = re.split(r"\n//\n", card.get("oracle_text") or "", maxsplit=1)[0]
    fields: dict = dict(name=name, **_cost_fields(_front_mana_cost(card)))
    pips, generic = fields["pips"], fields["generic"]
    nonpermanent = "instant" in type_line or "sorcery" in type_line
    if nonpermanent and role_of(raw or text, type_line) in HELD_ROLES:
        fields["held"] = True
    # -- ramp -------------------------------------------------------------
    m = _SEARCH_LAND.search(text)
    land_words = ("land",) + _BASIC_TYPES
    if m and any(w in m.group("what") for w in land_words) \
            and "opponent" not in text[:m.start()] and "its controller" not in text[:m.start()]:
        what = m.group("what")
        count = 2 if re.search(r"\bup to two\b|\btwo\b", what) else 1
        to_hand = 0
        if re.search(r"\bone\b", m.group("which")) and "the other into your hand" in text:
            count, to_hand = 1, 1
        if "and a" in what and "card and a" in text[m.start():m.end()]:
            count = 2
        types = frozenset(t for t in _BASIC_TYPES if t in what)
        if _SACRIFICE_LAND.search(text):
            # Harrow, Roiling Regrowth: two lands in, one land out is ONE
            # more land. Crop Rotation nets none and is not ramp at all.
            count -= 1
        activation = _activation_cost(text, m.start())
        if activation:
            # Wayfarer's Bauble ({1}, then {2} to use), Burnished Hart
            # ({3}, then {3}): the land costs the card AND the ability.
            extra_pips, extra_generic, _ = _parse_cost(activation)
            pips, generic = pips + extra_pips, generic + extra_generic
            fields.update(pips=pips, generic=generic)
        if count <= 0 and not to_hand:
            fields["draws"] = 0
            return _GCard(**fields)
        fields.update(ramp="land", fetch_count=count, fetch_to_hand=to_hand,
                      rebound=bool(re.search(r"(?:^|\n)rebound\b", text)),
                      fetch_tapped=bool(m.group("tapped")),
                      fetch_basic_only="basic" in what, fetch_types=types)
        spree = _SPREE_LAND.search(text)
        if spree:
            extra_pips, extra_generic, _ = _parse_cost(spree.group("cost"))
            fields["pips"] = pips + extra_pips
            fields["generic"] = generic + extra_generic
            fields["mv"] = float(len(fields["pips"]) + fields["generic"])
    else:
        aura = _LAND_AURA.search(text)
        if aura:
            what = text[aura.end():].split(".")[0]
            symbols = frozenset(ch for s in _SYMBOL.findall(what.upper()) for ch in s if ch in _WUBRG)
            fields.update(ramp="aura", mana=(symbols or identity,),
                          needs_land_type="forest" if aura.group("what") == "forest" else "")
        elif _LAND_DOUBLER.search(text):
            fields.update(ramp="doubler")
        elif "creature" in type_line:
            mana = _tap_mana(text, identity, skip_sacrifice=False)
            if mana:
                fields.update(ramp="dork", mana=mana)
        elif "artifact" in type_line:
            mana = _tap_mana(text, identity, skip_sacrifice=True)
            if mana:
                fields.update(ramp="rock", mana=mana,
                              rock_tapped=bool(re.search(r"(?:~|this artifact) enters tapped", text)),
                              rock_once=bool(_STAYS_TAPPED.search(text)))
    # -- one-shot draw ----------------------------------------------------
    # Looting ("Draw two cards, then discard two cards") gains no card:
    # the same reading the draw count uses (``looting.is_looting``). The
    # spell leaves the hand and nothing is added.
    draws = 0
    looting = is_looting(raw, card.get("type_line") or type_line)
    for line in () if looting else text.split("\n"):
        dm = _DRAW.search(line)
        if not dm:
            continue
        if nonpermanent and ":" not in line.split("draw")[0] \
                and not line.startswith(("whenever", "at the beginning")):
            draws += _NUMBER.get(dm.group("n"), 1)
        elif not nonpermanent and _ETB_SELF.match(line) and ", if " not in line.split("draw")[0]:
            draws += _NUMBER.get(dm.group("n"), 1)
    fields["draws"] = draws
    return _GCard(**fields)


def _is_mdfc_land(name: str, card: Optional[dict]) -> bool:
    """A spell on the front, a land on the back, playable as either.
    The one definition lives in ``deck_health.is_mdfc_land`` so that the
    land count, the consistency check and this model agree."""
    from .deck_health import is_mdfc_land
    return is_mdfc_land(name, card)


def _classify_land(name: str, card: Optional[dict], identity: frozenset,
                   lookup: Lookup, mdfc: bool = False) -> _GCard:
    sources = frozenset(land_color_sources(name, set(identity), lookup))
    text = _oracle(card) if card else ""
    type_line = _front_type_line(card) if card else "basic land"
    basic = is_basic_land(name)
    types = frozenset(t for t in _BASIC_TYPES if t in type_line or (basic and t in name.lower()))
    fetch = _SEARCH_LAND.search(text)
    # Unconditional only: "This land enters tapped." as its own sentence.
    # "If you don't, this land enters tapped" is a condition (untapped here).
    tapped = bool(re.search(r"(?:^|\n)(?:~|this land) enters tapped\.", text)) or \
        bool(fetch and fetch.group("tapped"))
    if fetch and not sources:
        sources = identity            # a fetch land becomes the land it finds
    return _GCard(name=name, is_land=True, sources=sources, enters_tapped=tapped,
                  basic=basic, land_types=types, mdfc=mdfc)


def _command_zone_card(name: Optional[str], lookup: Lookup) -> Optional[_GCard]:
    """A commander as a castable card (its printed cost), or ``None``
    when there is no name or no oracle data for it."""
    card = lookup(name) if name else None
    if not card:
        return None
    return _GCard(name=name, is_commander=True,
                  **_cost_fields(_front_mana_cost(card)))


def _build(deck_text: str, lookup: Lookup, commander_name: Optional[str],
           identity: frozenset, partner_name: Optional[str] = None) -> Optional[dict]:
    from .staples import classify_role_extended
    cards: list[_GCard] = []
    lines = failed = 0
    not_modelled: dict[str, str] = {}
    for qty, name in dck_utils.iter_main_cards(deck_text):
        lines += 1
        if qty <= 0:
            continue
        basic = is_basic_land(name)
        card = None if basic else lookup(name)
        if not basic and card is None:
            failed += 1
            cards.extend([_GCard(name=name, resolved=False, held=True)] * qty)
            continue
        front = "land" if basic else _front_type_line(card or {})
        mdfc = "land" not in front and _is_mdfc_land(name, card)
        if "land" in front or mdfc:
            entry = _classify_land(name, card, identity, lookup, mdfc)
        else:
            entry = _classify_spell(name, card or {}, identity, classify_role_extended)
            text = _oracle(card or {})
            if re.search(r"\b(?:warp|foretell|miracle|convoke|evoke|without paying its mana cost)\b", text):
                not_modelled[name] = "alternative or reduced cost"
            elif _SACRIFICE_LAND.search(text) and _SEARCH_LAND.search(text) \
                    and not entry.ramp:
                not_modelled[name] = "trades a land for a land, no land gained"
            elif re.search(r"\btreasure tokens?\b|\badd three mana\b", text) and not entry.ramp:
                not_modelled[name] = "one-shot mana"
            elif re.search(r"\bdraw\b", text) and not entry.draws:
                not_modelled[name] = (
                    "looting (draw then discard), no card gained"
                    if is_looting(re.split(r"\n//\n", (card or {}).get("oracle_text") or "",
                                           maxsplit=1)[0], (card or {}).get("type_line") or "")
                    else "repeatable or scaling card draw")
        cards.extend([entry] * qty)
    if not lines or failed * 2 > lines:
        return None
    return {"cards": cards, "lines": lines, "failed": failed,
            "commander": _command_zone_card(commander_name, lookup),
            "partner": _command_zone_card(partner_name, lookup),
            "not_modelled": not_modelled}


# ---------------------------------------------------------------------------
# Paying for things
# ---------------------------------------------------------------------------

def _pay(card: _GCard, pool: list) -> Optional[list]:
    """Pay ``card`` from ``pool`` (a list of colour sets, one per mana).

    Returns the pool that is left, or ``None`` when the card cannot be
    paid. Coloured pips are assigned by matching (``mana_cost.
    match_pips``, the same matcher the opening-hand model uses), so the
    answer does not depend on the order the lands were played in: a
    greedy pass used to reject ``{W}{U}`` from a W/U land and a W/B land
    when the W/U land happened to come first. Sources are offered least
    flexible first, and generic is paid from the least flexible sources
    left. An ``{X}`` card needs one extra mana (X = 1) and then takes
    everything.
    """
    need = len(card.pips) + card.generic + (1 if card.has_x else 0)
    if need > len(pool):
        return None
    left = sorted(pool, key=len)
    used = _mana_cost.match_pips(sorted(card.pips, key=len), left)
    if used is None:
        return None
    taken = set(used)
    left = [source for i, source in enumerate(left) if i not in taken]
    spend = card.generic + (1 if card.has_x else 0)
    left = left[spend:]
    return [] if card.has_x else left


# ---------------------------------------------------------------------------
# One game
# ---------------------------------------------------------------------------

#: Seed tag of the generator that shuffles after a land search.
_SEARCH_SHUFFLE_SEED = "goldfish-search-shuffle"


def _take_land(library: list, start: int, spell: _GCard) -> Optional[_GCard]:
    """Remove and return the first land in ``library[start:]`` that a
    land-ramp spell may fetch (a basic, or a land with a named type)."""
    for i in range(start, len(library)):
        c = library[i]
        if not c.is_land:
            continue
        if spell.fetch_types:           # "a Forest card", "a Plains, Island, ... card"
            ok = bool(c.land_types & spell.fetch_types) and (c.basic or not spell.fetch_basic_only)
        else:                           # "a basic land card"
            ok = c.basic
        if ok:
            return library.pop(i)
    return None


def _aura_has_land(card: _GCard, lands: list) -> bool:
    """False for a land Aura with no land in play it can enchant (Utopia
    Sprawl with no Forest): it cannot be cast. True for any other card."""
    if card.ramp != "aura":
        return True
    return any((not card.needs_land_type) or card.needs_land_type in l.land_types
               for l in lands)


def _play_game(library: list, hand: list, commander: Optional[_GCard],
               turns: int, commander_first: bool = True,
               partner: Optional[_GCard] = None,
               shuffle_rng: Optional[random.Random] = None) -> dict:
    """Goldfish one kept hand for ``turns`` turns. ``library`` is the
    rest of the deck in draw order (mutated: ramp takes lands out, and a
    search shuffles what is left).

    ``shuffle_rng`` shuffles the undrawn library after every land
    search. It is separate from the dealing generator so a deck with no
    land search draws exactly the cards it always did. Without the
    shuffle every card between the top and the fetched land was known
    not to be a fetchable land, and later draws ran land-poor (a deck of
    12 Rampant Growth and 37 Forest missed its turn-6 land drop 60% of
    the time; the true figure is about 45%).

    ``partner`` is a second commander (a partner, or a Background): it
    waits in the command zone beside ``commander`` and is cast by the
    same rule, after it in priority."""
    hand = list(hand)
    lands: list[_GCard] = []          # on the battlefield
    extra: list[frozenset] = []       # rocks, creatures, auras: one colour set per mana
    pending: list[frozenset] = []     # extra mana that starts next turn
    doublers = pending_doublers = 0
    tapped_idx: set[int] = set()      # lands (by index) that arrived tapped this turn
    drawn = 0
    # The command zone, in listed order, and the turn each was cast.
    # Tax is per commander (two generic for each earlier cast of that
    # one); a goldfish never loses a commander, so each is cast once.
    zone = [c for c in (commander, partner) if c is not None]
    zone_cast: list[Optional[int]] = [None] * len(zone)
    first_spell: Optional[int] = None
    first_ramp: Optional[int] = None
    rows = []
    any_colour = frozenset(_WUBRG)
    rebounds: list[_GCard] = []       # land ramp that resolves again next turn
    if shuffle_rng is None:
        shuffle_rng = random.Random(_SEARCH_SHUFFLE_SEED)

    def fetch(spell: _GCard, pool: Optional[list]) -> None:
        """Resolve a land-ramp spell. ``pool`` is the mana pool of a
        spell cast mid-turn (an untapped land adds to it), or ``None``
        for a rebound at upkeep (the pool is built afterwards)."""
        for _ in range(spell.fetch_count):
            got = _take_land(library, drawn, spell)
            if got is None:
                break
            lands.append(got)
            if spell.fetch_tapped:
                tapped_idx.add(len(lands) - 1)
            elif pool is not None:
                pool.append(got.sources)
                pool.extend([any_colour] * doublers)
        for _ in range(spell.fetch_to_hand):
            got = _take_land(library, drawn, spell)
            if got is not None:
                hand.append(got)
        # "... then shuffle": once, after everything has been found.
        rest = library[drawn:]
        shuffle_rng.shuffle(rest)
        library[drawn:] = rest

    def draw(n: int = 1) -> None:
        nonlocal drawn
        for _ in range(n):
            if drawn < len(library):
                hand.append(library[drawn])
                drawn += 1

    for turn in range(1, turns + 1):
        extra += pending
        pending = []
        doublers += pending_doublers
        pending_doublers = 0
        tapped_idx.clear()              # everything untaps
        for spell in rebounds:          # upkeep, before the draw
            fetch(spell, None)
        rebounds = []
        draw()
        # -- land drop ----------------------------------------------------
        in_play_colours = set().union(*(l.sources for l in lands)) if lands else set()
        land_idx = None
        best = None
        for i, c in enumerate(hand):
            if not c.is_land:
                continue
            # A real land before a spell-front MDFC, then new colours,
            # then an untapped land, then hand order.
            key = (0 if c.mdfc else 1, len(c.sources - in_play_colours),
                   0 if c.enters_tapped else 1, -i)
            if best is None or key > best:
                best, land_idx = key, i
        land_played = land_idx is not None
        if land_played:
            land = hand.pop(land_idx)
            lands.append(land)
            if land.enters_tapped:
                tapped_idx.add(len(lands) - 1)
        # -- mana ---------------------------------------------------------
        # Lands that arrived tapped this turn give no mana.
        pool: list = [l.sources for i, l in enumerate(lands) if i not in tapped_idx]
        pool += [any_colour] * (doublers * len(pool))
        pool += extra
        spells = 0
        spent = 0
        # -- spend --------------------------------------------------------
        while True:
            choice = None
            zone_idx = None
            waiting = [i for i, turn_cast in enumerate(zone_cast) if turn_cast is None]
            if waiting and (
                    commander_first or not any(
                        c.ramp and not c.is_land and _aura_has_land(c, lands)
                        and _pay(c, pool) is not None for c in hand)):
                for i in waiting:
                    rest = _pay(zone[i], pool)
                    if rest is not None:
                        choice, after, zone_idx = zone[i], rest, i
                        break
            if choice is None:
                options = []
                for i, c in enumerate(hand):
                    if c.is_land or c.held or not c.resolved:
                        continue
                    if not _aura_has_land(c, lands):
                        continue
                    rest = _pay(c, pool)
                    if rest is None:
                        continue
                    ramp_first = bool(c.ramp) and len(lands) < RAMP_FIRST_UNTIL_LANDS
                    # Ramp first, then the most expensive castable card
                    # (so the turn's mana is used); land ramp before other
                    # ramp of the same cost; hand order breaks ties.
                    key = (1 if ramp_first else 0, c.mv, 1 if c.ramp == "land" else 0, -i)
                    options.append((key, i, c, rest))
                if not options:
                    break
                _key, idx, choice, after = max(options, key=lambda o: o[0])
                hand.pop(idx)
            spent += len(pool) - len(after)
            pool = after
            spells += 1
            if first_spell is None:
                first_spell = turn
            if zone_idx is not None:
                zone_cast[zone_idx] = turn
                continue
            if choice.ramp and first_ramp is None:
                first_ramp = turn
            if choice.ramp == "land":
                fetch(choice, pool)
                if choice.rebound:
                    rebounds.append(choice)
            elif choice.ramp == "rock":
                if choice.rock_once:
                    # Mana Vault, Grim Monolith: it stays tapped, so the
                    # mana comes once (the untap cost is not paid).
                    if not choice.rock_tapped:
                        pool += list(choice.mana)
                elif choice.rock_tapped:
                    pending += list(choice.mana)
                else:
                    extra += list(choice.mana)
                    pool += list(choice.mana)
            elif choice.ramp in ("dork", "aura"):
                pending += list(choice.mana)
            elif choice.ramp == "doubler":
                pending_doublers += 1
            if choice.draws:
                draw(choice.draws)
        unused = len(pool)
        while len(hand) > MAX_HAND:
            # Discard the most expensive spell (a land only if nothing else).
            spell_idx = [i for i, c in enumerate(hand) if not c.is_land]
            drop = max(spell_idx, key=lambda i: hand[i].mv) if spell_idx else 0
            hand.pop(drop)
        rows.append({
            "lands": len(lands), "land_played": land_played,
            "spent": spent, "unused": unused, "hand": len(hand),
            "hand_lands": sum(1 for c in hand if c.is_land),
            "hand_held": sum(1 for c in hand if c.held and not c.is_land),
            "spells": spells,
        })
    cast_turns = iter(zone_cast)        # same order as ``zone``
    return {"rows": rows,
            "commander_cast": next(cast_turns) if commander is not None else None,
            "partner_cast": next(cast_turns) if partner is not None else None,
            "first_spell": first_spell, "first_ramp": first_ramp}


# ---------------------------------------------------------------------------
# Public entry
# ---------------------------------------------------------------------------

def _deal(cards: list, rng: random.Random) -> tuple[list, list, int]:
    """Shuffle and mulligan (``consistency``'s policy) -> ``(kept hand,
    library in draw order, mulligans taken)``."""
    depth_paid = 0
    taken = 0
    while True:
        order = list(cards)
        rng.shuffle(order)
        opener = order[:OPENING_HAND_SIZE]
        lands = sum(1 for c in opener if c.is_land)
        hand_size = OPENING_HAND_SIZE - depth_paid
        last = taken >= FREE_MULLIGANS + MAX_MULLIGANS
        if last or _keepable(lands, depth_paid, hand_size):
            kept = _bottom_hand(opener, depth_paid)
            bottomed = list(opener)
            for c in kept:              # multiset difference (basics repeat)
                bottomed.remove(c)
            return kept, order[OPENING_HAND_SIZE:] + bottomed, taken
        taken += 1
        if taken > FREE_MULLIGANS:
            depth_paid += 1


def _avg(values: list) -> float:
    return round(sum(values) / len(values), 3) if values else 0.0


def _pct(count: int, total: int) -> float:
    return round(100.0 * count / total, 1) if total else 0.0


# ---------------------------------------------------------------------------
# Exact mana statistics (hypergeometric; no simulation)
# ---------------------------------------------------------------------------

#: Land drops are reported for turns 1..this.
LAND_DROP_TURNS = 4


def _hypergeom_pmf(population: int, successes: int, draws: int, k: int) -> float:
    """P(exactly ``k`` successes in ``draws`` cards drawn without
    replacement from ``population`` cards holding ``successes``)."""
    if k < 0 or k > draws or k > successes or draws - k > population - successes:
        return 0.0
    return (math.comb(successes, k) * math.comb(population - successes, draws - k)
            / math.comb(population, draws))


def _lands_seen_dist(population: int, lands: int, cards: int) -> list:
    """Distribution of lands among the top ``cards`` cards: index = lands."""
    cards = min(cards, population)
    return [_hypergeom_pmf(population, lands, cards, k) for k in range(cards + 1)]


def _p_drops_given_hand(population: int, lands: int, hand_lands: int, turn: int) -> float:
    """P(at least ``turn`` lands among the 7-card hand plus the next
    ``turn`` draws), given the hand holds ``hand_lands`` lands."""
    need = turn - hand_lands
    rest, rest_lands = population - OPENING_HAND_SIZE, lands - hand_lands
    if need <= 0:
        return 1.0
    return sum(_hypergeom_pmf(rest, rest_lands, turn, k) for k in range(need, turn + 1))


def exact_mana_stats(deck_size: int, land_count: int, nonland_mana_values: list,
                     *, turns: int = DEFAULT_TURNS) -> Optional[dict]:
    """Exact (hypergeometric) mana statistics for a library of
    ``deck_size`` cards holding ``land_count`` lands.

    ``nonland_mana_values`` is one entry per nonland card (per copy): its
    mana value, or ``None`` for a card with no oracle text (counted as
    never castable). Returns ``None`` when the library has fewer than
    ``OPENING_HAND_SIZE + LAND_DROP_TURNS`` cards.

    DEFINITIONS (all probabilities are fractions 0-1, rounded to 4 places)

    * ``opening_hand.land_distribution`` — P(exactly k lands in 7 cards
      dealt from the library), k = 0..7: C(L,k)·C(N-L,7-k)/C(N,7).
    * ``opening_hand.mean_lands`` — 7·L/N.
    * ``opening_hand.p_2_to_4_lands`` — sum of the distribution for
      k = 2, 3, 4. ``p_keepable`` is the same sum over the range the
      goldfish's mulligan policy keeps (2 to 5).
    * ``land_drops`` — one row per turn t = 1..4, for a player who draws
      a card every turn including the first (multiplayer Commander: the
      first player draws too, so "on the play" sees 7 + t cards by
      turn t) and plays one land per turn when able:
        - ``p_every_drop_no_mulligan``: P(a land drop is made on EVERY
          turn 1..t) when the first 7 cards are kept whatever they are.
          This equals P(at least t lands among the first 7 + t cards),
          a plain hypergeometric tail: one card arrives per turn, so
          having t lands by turn t means having had t - 1 by turn
          t - 1 as well.
        - ``p_every_drop_free_mulligan``: the same with the Commander
          free mulligan, under this stated simplification: the first 7
          are kept when they hold 2 to 5 lands; otherwise the hand is
          shuffled back and a fresh 7 is drawn free and always kept.
          (The simulated games use ``consistency``'s fuller policy,
          which may mulligan again and bottom cards.)
    * ``expected_lands_in_play`` — per turn t = 1..``turns``:
      E[min(t, lands among the first 7 + t cards)], lands from land
      drops only (no ramp), no mulligan.
    * ``castable_on_curve`` — per turn t, of the deck's NONLAND cards
      (every copy counted, the commander not included):
        - ``share_mv_le_expected_lands``: the share whose mana value is
          <= ``expected_lands_in_play`` for that turn (so a turn with
          2.8 expected lands counts mana value 0-2).
        - ``expected_share_castable``: the share with mana value <= the
          lands actually in play, averaged over the exact distribution
          of lands in play that turn.
      Mana value is the printed cost (X counts 0); colour requirements,
      ramp, cost reductions and mana rocks are ignored, so this is a
      lands-only floor.
    """
    n, lands = int(deck_size), int(land_count)
    if n < OPENING_HAND_SIZE + LAND_DROP_TURNS or lands < 0 or lands > n:
        return None
    turns = max(1, min(int(turns), MAX_TURNS))
    hand = _lands_seen_dist(n, lands, OPENING_HAND_SIZE)
    p_keep = sum(hand[KEEPABLE_LAND_MIN:KEEPABLE_LAND_MAX + 1])

    drops = []
    for turn in range(1, LAND_DROP_TURNS + 1):
        per_hand = [_p_drops_given_hand(n, lands, k, turn) if hand[k] > 0.0 else 0.0
                    for k in range(OPENING_HAND_SIZE + 1)]
        no_mull = sum(hand[k] * per_hand[k] for k in range(OPENING_HAND_SIZE + 1))
        kept_first = sum(hand[k] * per_hand[k]
                         for k in range(KEEPABLE_LAND_MIN, KEEPABLE_LAND_MAX + 1))
        drops.append({
            "turn": turn,
            "cards_seen": OPENING_HAND_SIZE + turn,
            "p_every_drop_no_mulligan": round(no_mull, 4),
            "p_every_drop_free_mulligan": round(kept_first + (1.0 - p_keep) * no_mull, 4),
        })

    mvs = list(nonland_mana_values)
    nonland = len(mvs)
    expected, curve = [], []
    for turn in range(1, turns + 1):
        seen = _lands_seen_dist(n, lands, OPENING_HAND_SIZE + turn)
        in_play = [0.0] * (turn + 1)            # index = lands in play (0..turn)
        for k, p in enumerate(seen):
            in_play[min(turn, k)] += p
        exp_lands = sum(k * p for k, p in enumerate(in_play))
        expected.append({"turn": turn, "lands": round(exp_lands, 4)})

        def share(limit: float) -> float:
            if not nonland:
                return 0.0
            return sum(1 for mv in mvs if mv is not None and mv <= limit) / nonland

        curve.append({
            "turn": turn,
            "share_mv_le_expected_lands": round(share(exp_lands), 4),
            "expected_share_castable": round(
                sum(p * share(k) for k, p in enumerate(in_play)), 4),
        })

    return {
        "method": "exact hypergeometric (no simulation)",
        "deck_size": n,
        "land_count": lands,
        "nonland_count": nonland,
        "opening_hand": {
            "cards": OPENING_HAND_SIZE,
            "land_distribution": [{"lands": k, "p": round(p, 4)} for k, p in enumerate(hand)],
            "mean_lands": round(OPENING_HAND_SIZE * lands / n, 4),
            "p_2_to_4_lands": round(sum(hand[2:5]), 4),
            "p_keepable": round(p_keep, 4),
            "keepable_range": [KEEPABLE_LAND_MIN, KEEPABLE_LAND_MAX],
        },
        "land_drops": drops,
        "expected_lands_in_play": expected,
        "castable_on_curve": curve,
        "assumptions": [
            "Counts are for the main deck (the commander is not in the library); a "
            "spell-front double-faced card with a land on the back counts as a land, "
            "as the goldfish plays it.",
            "One card is drawn every turn including turn 1 (multiplayer Commander: the "
            "first player draws too), so 7 + t cards are seen by turn t.",
            "Opening-hand numbers are for the first 7 cards dealt, before any mulligan.",
            "Free-mulligan land-drop numbers assume: keep the first 7 with "
            f"{KEEPABLE_LAND_MIN} to {KEEPABLE_LAND_MAX} lands, otherwise take the one "
            "free Commander mulligan and keep the new 7 whatever it holds.",
            "Lands only: no ramp, mana rocks, card draw, colour requirements or cost "
            "reductions. Mana value is the printed cost with X as 0; a card with no "
            "oracle text counts as never castable.",
        ],
    }


def goldfish(
    deck_text: str,
    *,
    commander: Optional[str] = None,
    turns: int = DEFAULT_TURNS,
    trials: int = DEFAULT_TRIALS,
    seed: int = 0,
    lookup: Optional[Lookup] = None,
    commander_first: bool = True,
) -> Optional[dict]:
    """Goldfish ``deck_text`` for ``turns`` turns over ``trials`` seeded
    games. Returns ``None`` on the outage contract (empty deck, or most
    cards unresolved), else a JSON-ready dict::

        {
          "trials", "seed", "turns", "commander", "commander_mana_value",
          "deck_size", "land_count", "ramp_count", "held_count",
          "lookup_failures", "mulligan_rate", "avg_opening_hand_size",
          "by_turn": [ {"turn", "lands", "land_drop_pct", "mana_available",
                        "mana_spent", "mana_unused", "hand", "hand_lands",
                        "hand_held", "spells", "commander_cast_pct"} ... ],
          "p_spell_by_turn_3", "p_ramp_by_turn_2", "p_ramp_by_turn_3",
          "commander": {"p_cast_by_curve", "p_cast_by_curve_plus_1",
                        "p_curve_with_followup", "avg_first_cast_turn",
                        "p_cast_within_horizon"}  (None without a commander),
          "ramp_cards", "held_cards", "not_modelled", "flags",
          "mana_stats": exact hypergeometric numbers, see ``exact_mana_stats``,
        }

    A deck with a second commander (a partner, a Background) also gets
    ``"partner"`` (its name), ``"partner_mana_value"``,
    ``"partner_timing"`` (``curve_turn``, ``p_cast_by_curve``,
    ``p_cast_by_curve_plus_1``, ``avg_first_cast_turn``,
    ``p_cast_within_horizon``; ``None`` when it has no oracle data) and a
    ``"partner_cast_pct"`` in every ``by_turn`` row. A deck with one
    commander has none of these keys, and neither does a run with an
    explicit ``commander`` argument (that card is the only one cast).

    ``commander_first=False`` casts a castable ramp piece before the
    commander (the other common line; see the module docstring).

    Rates are percentages (0-100). ``avg_first_cast_turn`` averages only
    the games that cast the commander within the horizon, as
    ``commander-flow`` does.
    """
    turns = max(1, min(int(turns), MAX_TURNS))
    trials = max(1, int(trials))
    cached = _make_lookup_cache(lookup)
    names = dck_utils.section_card_names(deck_text, "Commander")
    commander_name = commander or (names[0] if names else None)
    commander_card = cached(commander_name) if commander_name else None
    identity = frozenset(_card_identity(commander_card))
    extra_names = names[1:] if not commander else []
    for extra_name in extra_names:
        identity |= frozenset(_card_identity(cached(extra_name)))
    partner_name = extra_names[0] if extra_names else None
    deck = _build(deck_text, cached, commander_name, identity, partner_name)
    if deck is None:
        return None
    cards = deck["cards"]
    cmd = deck["commander"]
    partner = deck["partner"]
    rng = random.Random(seed)
    shuffle_rng = random.Random(
        None if seed is None else f"{_SEARCH_SHUFFLE_SEED}:{seed}")
    per_turn = [dict(lands=[], land=0, available=[], spent=[], unused=[], hand=[],
                     hand_lands=[], hand_held=[], spells=[], cmd=0, partner=0)
                for _ in range(turns)]
    mulligans = 0
    opening_sizes = []
    spell_by_3 = ramp_by_2 = ramp_by_3 = 0
    cmd_turns: list[int] = []
    by_curve = by_curve_1 = followup = 0
    curve = int(cmd.mv) if cmd is not None else None
    partner_curve = int(partner.mv) if partner is not None else None
    partner_turns: list[int] = []
    partner_by_curve = partner_by_curve_1 = 0
    horizon_plays = max(turns, (curve or 0) + 1) if cmd is not None else turns
    if partner_curve is not None:       # long enough for its curve numbers too
        horizon_plays = max(horizon_plays, partner_curve + 1)
    horizon_plays = min(horizon_plays, MAX_TURNS)
    for _ in range(trials):
        hand, library, taken = _deal(cards, rng)
        mulligans += 1 if taken else 0
        opening_sizes.append(len(hand))
        game = _play_game(library, hand, cmd, horizon_plays, commander_first, partner,
                          shuffle_rng=shuffle_rng)
        partner_cast = game["partner_cast"]
        for t in range(turns):
            row = game["rows"][t]
            agg = per_turn[t]
            agg["lands"].append(row["lands"])
            agg["land"] += 1 if row["land_played"] else 0
            agg["unused"].append(row["unused"])
            agg["spent"].append(row["spent"])
            agg["available"].append(row["spent"] + row["unused"])
            agg["hand"].append(row["hand"])
            agg["hand_lands"].append(row["hand_lands"])
            agg["hand_held"].append(row["hand_held"])
            agg["spells"].append(row["spells"])
            cast = game["commander_cast"]
            agg["cmd"] += 1 if cast is not None and cast <= t + 1 else 0
            agg["partner"] += 1 if partner_cast is not None and partner_cast <= t + 1 else 0
        if game["first_spell"] is not None and game["first_spell"] <= 3:
            spell_by_3 += 1
        if game["first_ramp"] is not None:
            ramp_by_2 += 1 if game["first_ramp"] <= 2 else 0
            ramp_by_3 += 1 if game["first_ramp"] <= 3 else 0
        cast = game["commander_cast"]
        if cast is not None and curve is not None:
            if cast <= turns:
                cmd_turns.append(cast)
            if cast <= curve:
                by_curve += 1
                nxt = game["rows"][cast] if cast < len(game["rows"]) else None
                if nxt is not None and nxt["spells"] > 0:
                    followup += 1
            if cast <= curve + 1:
                by_curve_1 += 1
        if partner_cast is not None and partner_curve is not None:
            if partner_cast <= turns:
                partner_turns.append(partner_cast)
            partner_by_curve += 1 if partner_cast <= partner_curve else 0
            partner_by_curve_1 += 1 if partner_cast <= partner_curve + 1 else 0
    by_turn = []
    for t, agg in enumerate(per_turn, start=1):
        by_turn.append({
            "turn": t,
            "lands": _avg(agg["lands"]),
            "land_drop_pct": _pct(agg["land"], trials),
            "mana_available": _avg(agg["available"]),
            "mana_spent": _avg(agg["spent"]),
            "mana_unused": _avg(agg["unused"]),
            "hand": _avg(agg["hand"]),
            "hand_lands": _avg(agg["hand_lands"]),
            "hand_held": _avg(agg["hand_held"]),
            "spells": _avg(agg["spells"]),
            "commander_cast_pct": _pct(agg["cmd"], trials) if cmd is not None else None,
        })
        if partner_name:
            by_turn[-1]["partner_cast_pct"] = (
                _pct(agg["partner"], trials) if partner is not None else None)
    unique: dict[str, _GCard] = {}
    for c in cards:
        unique.setdefault(c.name, c)
    result = {
        "trials": trials,
        "seed": seed,
        "turns": turns,
        "policy": "commander first" if commander_first else "ramp before commander",
        "commander": commander_name,
        "commander_mana_value": cmd.mv if cmd is not None else None,
        "deck_size": len(cards),
        "land_count": sum(1 for c in cards if c.is_land),
        "ramp_count": sum(1 for c in cards if c.ramp),
        "held_count": sum(1 for c in cards if c.held and c.resolved),
        "lookup_failures": deck["failed"],
        "mulligan_rate": _pct(mulligans, trials),
        "avg_opening_hand_size": _avg(opening_sizes),
        "by_turn": by_turn,
        "p_spell_by_turn_3": _pct(spell_by_3, trials),
        "p_ramp_by_turn_2": _pct(ramp_by_2, trials),
        "p_ramp_by_turn_3": _pct(ramp_by_3, trials),
        "commander_timing": None if cmd is None or curve is None else {
            "curve_turn": curve,
            "p_cast_by_curve": _pct(by_curve, trials),
            "p_cast_by_curve_plus_1": _pct(by_curve_1, trials),
            "p_curve_with_followup": _pct(followup, trials),
            "avg_first_cast_turn": round(sum(cmd_turns) / len(cmd_turns), 2) if cmd_turns else None,
            "p_cast_within_horizon": _pct(len(cmd_turns), trials),
        },
        "ramp_cards": {kind: sorted(n for n, c in unique.items() if c.ramp == kind)
                       for kind in ("land", "rock", "dork", "aura", "doubler")
                       if any(c.ramp == kind for c in unique.values())},
        "held_cards": sorted(n for n, c in unique.items() if c.held and c.resolved),
        "not_modelled": dict(sorted(deck["not_modelled"].items())),
    }
    if partner_name:
        result["partner"] = partner_name
        result["partner_mana_value"] = partner.mv if partner is not None else None
        result["partner_timing"] = None if partner is None or partner_curve is None else {
            "curve_turn": partner_curve,
            "p_cast_by_curve": _pct(partner_by_curve, trials),
            "p_cast_by_curve_plus_1": _pct(partner_by_curve_1, trials),
            "avg_first_cast_turn": (round(sum(partner_turns) / len(partner_turns), 2)
                                    if partner_turns else None),
            "p_cast_within_horizon": _pct(len(partner_turns), trials),
        }
    result["flags"] = flags(result)
    # Exact numbers, appended after the flags so nothing above reads them.
    result["mana_stats"] = exact_mana_stats(
        len(cards), result["land_count"],
        [(c.mv if c.resolved else None) for c in cards if not c.is_land],
        turns=turns,
    )
    return result


# ---------------------------------------------------------------------------
# Reading the numbers
# ---------------------------------------------------------------------------

def flags(result: Optional[dict]) -> list[str]:
    """Plain sentences for what the numbers say is wrong, or ``[]``.
    Thresholds are the ``FLAG_*`` constants at the top of the module."""
    if not result:
        return []
    out: list[str] = []
    rows = result["by_turn"]
    for row in rows:
        missed = round(100.0 - row["land_drop_pct"], 1)
        if row["turn"] <= FLAG_MISSED_DROP_BY_TURN and missed >= FLAG_MISSED_DROP_PCT:
            out.append(f"Land drop missed on turn {row['turn']} in {missed}% of games "
                       f"({result['land_count']} lands in {result['deck_size']} cards).")
    if len(rows) >= 3 and 100.0 - result["p_spell_by_turn_3"] >= FLAG_NO_EARLY_PLAY_PCT:
        out.append(f"No spell cast in the first three turns in "
                   f"{round(100.0 - result['p_spell_by_turn_3'], 1)}% of games.")
    timing = result.get("commander_timing")
    if timing and timing["curve_turn"] + 1 <= len(rows):
        late = round(100.0 - timing["p_cast_by_curve_plus_1"], 1)
        if late >= FLAG_COMMANDER_LATE_PCT:
            out.append(f"{result['commander']} (mana value {timing['curve_turn']}) is not "
                       f"cast by turn {timing['curve_turn'] + 1} in {late}% of games.")
    for row in rows:
        castable = row["hand"] - row["hand_lands"] - row["hand_held"]
        if castable <= FLAG_EMPTY_HAND and row["mana_unused"] >= FLAG_UNUSED_MANA:
            out.append(
                f"Runs out of things to cast by turn {row['turn']}: {castable:.1f} "
                f"castable cards in hand on average with {row['mana_unused']:.1f} mana unused "
                f"(repeatable card draw is not modelled, so this is the floor).")
            break
    return out


def _format_mana_stats(m: Optional[dict]) -> list[str]:
    """The exact-probability block of the text report (``[]`` when the
    stats are absent, e.g. a result built by an older version)."""
    if not m:
        return []
    oh = m["opening_hand"]
    lo, hi = oh["keepable_range"]

    def pc(p: float) -> str:
        return f"{100 * p:.1f}%"

    out = ["", f"Mana, exact probabilities (hypergeometric, not simulated): "
               f"{m['land_count']} lands in {m['deck_size']} cards",
           "  lands in the 7-card opening hand (before any mulligan): "
           + "  ".join(f"{row['lands']}: {pc(row['p'])}" for row in oh["land_distribution"]),
           f"  mean {oh['mean_lands']:.2f} lands;  2 to 4 lands: {pc(oh['p_2_to_4_lands'])};  "
           f"{lo} to {hi} (a keep): {pc(oh['p_keepable'])}",
           "  land drops, drawing a card every turn including the first "
           "(multiplayer: the first player draws too):",
           "    turn  cards seen  every drop made so far  with the free mulligan"]
    for row in m["land_drops"]:
        out.append(f"    {row['turn']:>4}  {row['cards_seen']:>10}  "
                   f"{pc(row['p_every_drop_no_mulligan']):>22}  "
                   f"{pc(row['p_every_drop_free_mulligan']):>22}")
    out += [f"    (free mulligan here: keep the first 7 with {lo} to {hi} lands, "
            "otherwise one free new 7, kept whatever it holds)",
            f"  nonland cards castable on curve, lands only (no ramp, no colours; "
            f"{m['nonland_count']} nonland cards):",
            "    turn  expected lands  mana value <= expected lands  averaged over lands in play"]
    for exp, row in zip(m["expected_lands_in_play"], m["castable_on_curve"]):
        out.append(f"    {row['turn']:>4}  {exp['lands']:>14.2f}  "
                   f"{pc(row['share_mv_le_expected_lands']):>28}  "
                   f"{pc(row['expected_share_castable']):>27}")
    return out


def _format_partner(r: dict) -> list[str]:
    """The second commander's block of the text report (``[]`` for a
    deck with one commander)."""
    if not r.get("partner"):
        return []
    timing = r.get("partner_timing")
    if not timing:
        return ["", f"Second commander: {r['partner']}: no oracle text available; "
                    "not cast, timing not measured."]
    first = timing["avg_first_cast_turn"]
    cast_by = "  ".join(f"t{row['turn']} {row['partner_cast_pct']:.1f}%" for row in r["by_turn"])
    return ["", f"Second commander: {r['partner']} (mana value {timing['curve_turn']})",
            f"  cast by turn {timing['curve_turn']}: {timing['p_cast_by_curve']}%   "
            f"by turn {timing['curve_turn'] + 1}: {timing['p_cast_by_curve_plus_1']}%",
            f"  first cast on turn {first if first is not None else '-'} on average "
            f"({timing['p_cast_within_horizon']}% of games cast it within {r['turns']} turns)",
            f"  cast by: {cast_by}"]


def format_report(result: Optional[dict], *, title: str = "") -> str:
    if result is None:
        return ("commander-goldfish: nothing to measure (empty deck, or most of its "
                "cards have no oracle text available).")
    r = result
    out = [f"Goldfish - {title or r['commander'] or 'deck'}",
           f"{r['trials']} games, seed {r['seed']}, first {r['turns']} turns, no opponents, "
           f"policy: {r['policy']}. "
           f"What the list can do undisturbed; not a prediction of a real game.",
           f"{r['deck_size']} cards: {r['land_count']} lands, {r['ramp_count']} ramp, "
           f"{r['held_count']} held (removal / protection, never cast here). "
           f"Mulligans: {r['mulligan_rate']}% of games; kept hand {r['avg_opening_hand_size']:.2f} cards."]
    if r["lookup_failures"]:
        out.append(f"WARNING: {r['lookup_failures']} card(s) had no oracle text and were "
                   f"played as uncastable non-lands; every number below is pessimistic.")
    out += ["", "By turn",
            "  turn  lands  land%  mana  spent  unused  spells  hand (lands/held)  commander%"]
    for row in r["by_turn"]:
        cmd = "-" if row["commander_cast_pct"] is None else f"{row['commander_cast_pct']:.1f}"
        out.append(
            f"  {row['turn']:>4}  {row['lands']:>5.2f}  {row['land_drop_pct']:>5.1f}  "
            f"{row['mana_available']:>4.2f}  {row['mana_spent']:>5.2f}  {row['mana_unused']:>6.2f}  "
            f"{row['spells']:>6.2f}  {row['hand']:>4.2f} ({row['hand_lands']:.2f}/{row['hand_held']:.2f})"
            f"  {cmd:>10}")
    out += ["", "Early game",
            f"  a spell cast by turn 3: {r['p_spell_by_turn_3']}% of games",
            f"  a ramp piece cast by turn 2: {r['p_ramp_by_turn_2']}%   by turn 3: {r['p_ramp_by_turn_3']}%"]
    timing = r.get("commander_timing")
    if timing:
        first = timing["avg_first_cast_turn"]
        out += ["", f"Commander - {r['commander']} (mana value {timing['curve_turn']})",
                f"  cast by turn {timing['curve_turn']}: {timing['p_cast_by_curve']}%   "
                f"by turn {timing['curve_turn'] + 1}: {timing['p_cast_by_curve_plus_1']}%",
                f"  cast by turn {timing['curve_turn']} AND a spell the turn after: "
                f"{timing['p_curve_with_followup']}%",
                f"  first cast on turn {first if first is not None else '-'} on average "
                f"({timing['p_cast_within_horizon']}% of games cast it within {r['turns']} turns)"]
    elif r["commander"]:
        out += ["", f"Commander - {r['commander']}: no oracle text available; timing not measured."]
    out += _format_partner(r)
    out += _format_mana_stats(r.get("mana_stats"))
    out += ["", "Flags"]
    out += [f"  - {f}" for f in r["flags"]] or ["  (none at these thresholds)"]
    if r["ramp_cards"]:
        out += ["", "Ramp the model recognised"]
        labels = {"land": "land ramp", "rock": "mana rocks", "dork": "mana creatures",
                  "aura": "land auras", "doubler": "land-mana doublers"}
        for kind, names in r["ramp_cards"].items():
            out.append(f"  {labels[kind]} ({len(names)}): {', '.join(names)}")
    if r["held_cards"]:
        out += ["", f"Held, never cast ({len(r['held_cards'])}): {', '.join(r['held_cards'])}"]
    if r["not_modelled"]:
        out += ["", "Not modelled (the numbers ignore these effects)"]
        by_reason: dict[str, list[str]] = {}
        for name, reason in r["not_modelled"].items():
            by_reason.setdefault(reason, []).append(name)
        for reason, names in by_reason.items():
            out.append(f"  {reason}: {', '.join(names)}")
    return "\n".join(out)


def compare(before: Optional[dict], after: Optional[dict]) -> Optional[dict]:
    """Per-turn differences ``after - before`` for the headline columns
    (``None`` when either side could not be measured)."""
    if before is None or after is None:
        return None
    turns = min(len(before["by_turn"]), len(after["by_turn"]))
    cols = ("lands", "land_drop_pct", "mana_spent", "mana_unused", "hand", "commander_cast_pct")
    rows = []
    for i in range(turns):
        b, a = before["by_turn"][i], after["by_turn"][i]
        row = {"turn": b["turn"]}
        for col in cols:
            if b[col] is None or a[col] is None:
                row[col] = None
            else:
                row[col] = {"before": b[col], "after": a[col], "delta": round(a[col] - b[col], 3)}
        rows.append(row)
    return {
        "by_turn": rows,
        "p_ramp_by_turn_3": {"before": before["p_ramp_by_turn_3"], "after": after["p_ramp_by_turn_3"]},
        "p_spell_by_turn_3": {"before": before["p_spell_by_turn_3"], "after": after["p_spell_by_turn_3"]},
        "commander_avg_first_cast": {
            "before": (before.get("commander_timing") or {}).get("avg_first_cast_turn"),
            "after": (after.get("commander_timing") or {}).get("avg_first_cast_turn")},
        "note": ("Same seed and trial count on both sides, but the two lists shuffle "
                 "differently: with 2,000 games, differences under about 0.05 lands or "
                 "2 percentage points are noise."),
    }


def format_comparison(diff: Optional[dict], *, before: str = "before", after: str = "after") -> str:
    if diff is None:
        return "commander-goldfish: one of the two decks could not be measured."
    out = [f"Goldfish comparison - {before}  ->  {after}", "",
           "  turn  lands            land%            unused mana      hand             commander%"]

    def cell(c) -> str:
        if c is None:
            return "-".ljust(15)
        return f"{c['before']:.2f}->{c['after']:.2f}".ljust(15)

    for row in diff["by_turn"]:
        out.append(f"  {row['turn']:>4}  {cell(row['lands'])}  {cell(row['land_drop_pct'])}  "
                   f"{cell(row['mana_unused'])}  {cell(row['hand'])}  {cell(row['commander_cast_pct'])}")
    r3, s3, c = diff["p_ramp_by_turn_3"], diff["p_spell_by_turn_3"], diff["commander_avg_first_cast"]
    out += ["",
            f"  ramp by turn 3: {r3['before']}% -> {r3['after']}%   "
            f"a spell by turn 3: {s3['before']}% -> {s3['after']}%",
            f"  commander first cast (avg turn): {c['before']} -> {c['after']}",
            "", "  " + diff["note"]]
    return "\n".join(out)


def advisor_payload(result: Optional[dict]) -> Optional[dict]:
    """Compact form for an LLM prompt (``None`` when nothing was measured)."""
    if result is None:
        return None
    payload = {
        "note": ("Offline goldfish of the list: no opponents, a pilot that spends its "
                 "mana. What the list can do undisturbed, not a game prediction. "
                 "Repeatable card draw, one-shot mana and alternative costs are not modelled."),
        "trials": result["trials"],
        "lands_in_deck": result["land_count"],
        "ramp_in_deck": result["ramp_count"],
        "by_turn": [{k: row[k] for k in ("turn", "lands", "land_drop_pct", "mana_unused",
                                          "hand", "commander_cast_pct")}
                    for row in result["by_turn"]],
        "p_spell_by_turn_3": result["p_spell_by_turn_3"],
        "p_ramp_by_turn_3": result["p_ramp_by_turn_3"],
        "commander_timing": result["commander_timing"],
        "flags": result["flags"],
    }
    if result.get("partner"):
        payload["partner"] = result["partner"]
        payload["partner_timing"] = result.get("partner_timing")
    return payload


def prompt_block(result: Optional[dict]) -> str:
    """A short plain-text block for the deck judge (one deck)."""
    if result is None:
        return "  (not measured: oracle text unavailable)"
    rows = result["by_turn"]
    lines = ["  turn: lands on battlefield / land drop made % / mana unused / cards in hand"]
    for row in rows:
        lines.append(f"  {row['turn']}: {row['lands']:.2f} / {row['land_drop_pct']:.0f}% / "
                     f"{row['mana_unused']:.2f} / {row['hand']:.2f}")
    timing = result.get("commander_timing")
    if timing:
        lines.append(f"  commander cast by turn {timing['curve_turn']}: {timing['p_cast_by_curve']}%; "
                     f"by turn {timing['curve_turn'] + 1}: {timing['p_cast_by_curve_plus_1']}%")
    partner_timing = result.get("partner_timing")
    if partner_timing:
        lines.append(
            f"  second commander cast by turn {partner_timing['curve_turn']}: "
            f"{partner_timing['p_cast_by_curve']}%; by turn {partner_timing['curve_turn'] + 1}: "
            f"{partner_timing['p_cast_by_curve_plus_1']}%")
    lines.append(f"  ramp by turn 3: {result['p_ramp_by_turn_3']}%; "
                 f"a spell by turn 3: {result['p_spell_by_turn_3']}%")
    for flag in result["flags"]:
        lines.append(f"  flag: {flag}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="commander-goldfish",
        description="Goldfish a deck's opening turns offline: lands, ramp, commander "
                    "timing, mana left unused and cards in hand, per turn. No Forge; "
                    "about a second. What the list can do undisturbed, not a game prediction.")
    ap.add_argument("deck", type=Path, help="a Forge .dck file")
    ap.add_argument("--compare", type=Path, metavar="DECK",
                    help="a second .dck (e.g. the list after a swap): print both side by side")
    ap.add_argument("--turns", type=int, default=DEFAULT_TURNS,
                    help=f"turns to report (default {DEFAULT_TURNS}, max {MAX_TURNS})")
    ap.add_argument("--trials", type=int, default=DEFAULT_TRIALS,
                    help=f"games to play (default {DEFAULT_TRIALS})")
    ap.add_argument("--seed", type=int, default=0, help="random seed (default 0)")
    ap.add_argument("--ramp-before-commander", action="store_true",
                    help="cast castable ramp before the commander (default: the "
                         "commander is cast as soon as it can be)")
    ap.add_argument("--oracle-json", action="append", type=Path, default=[], metavar="FILE",
                    help="an oracle capture file to read card text from (repeatable); "
                         "used before the local snapshots")
    ap.add_argument("--cache-only", action="store_true",
                    help="never use the network; cards not snapshotted play as unknown cards")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    args = ap.parse_args(argv)
    if not 1 <= args.turns <= MAX_TURNS:
        print(f"commander-goldfish: --turns must be 1..{MAX_TURNS}", file=sys.stderr)
        return 2
    if args.trials < 1:
        print("commander-goldfish: --trials must be at least 1", file=sys.stderr)
        return 2
    try:
        from .commander_reading import build_lookup
        lookup = build_lookup(args.oracle_json, cache_only=args.cache_only)
        texts = [dck_utils.read_deck_text(args.deck)]
        if args.compare:
            texts.append(dck_utils.read_deck_text(args.compare))
    except (OSError, ValueError) as exc:
        print(f"commander-goldfish: {exc}", file=sys.stderr)
        return 2
    results = [goldfish(t, turns=args.turns, trials=args.trials, seed=args.seed, lookup=lookup,
                        commander_first=not args.ramp_before_commander)
               for t in texts]
    if results[0] is None or (args.compare and results[1] is None):
        print(format_report(None), file=sys.stderr)
        return 1
    if args.json:
        doc = results[0] if not args.compare else {
            "before": results[0], "after": results[1], "diff": compare(*results)}
        print(json.dumps(doc, indent=2, ensure_ascii=False))
        return 0
    print(format_report(results[0], title=args.deck.stem))
    if args.compare:
        print()
        print(format_report(results[1], title=args.compare.stem))
        print()
        print(format_comparison(compare(*results), before=args.deck.stem, after=args.compare.stem))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
