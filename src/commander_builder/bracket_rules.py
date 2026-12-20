"""WotC Commander Brackets — the ONE table every bracket rule reads.

WHY THIS MODULE (2026-12-19). Until now the bracket rules were encoded
separately in ``bracket_estimator`` (floors), ``combo_detection`` (combo
floor), ``card_score`` / ``deck_builder_personalize`` / ``_proposer_filters``
(Game Changer caps), ``deck_dashboard`` and ``web/routes_decks`` (names and
audit warnings) and three UI files (labels). WotC's Commander Brackets Beta
Update of 2026-12-14 changed nearly every one of those facts at once, and
several of the copies had already drifted from each other (the deck audit
said Bracket 3 "expects 0 Game Changers" while the estimator allowed
three). One frozen table, read by all of them, is the fix.

SOURCE. https://magic.wizards.com/en/news/announcements/commander-brackets-beta-update-december-14-2026
and the maintained https://magic.wizards.com/en/formats/commander page,
both pinned by verbatim fixtures (``tests/fixtures/
wotc_brackets_announcement_2026-12-14.txt`` and
``wotc_commander_page_2026-12-19.txt``; see ``tests/test_bracket_rules.py``).

THE RULES AS OF 2026-12-14 ("unless agreed upon" — brackets are
expectations, not law; this module only encodes the countable parts):

  ==  ============  =====  ============================  =====  =====  ===
  B   name          turns  Game Changers                 2-card extra  MLD
                                                         combo  turns
  ==  ============  =====  ============================  =====  =====  ===
  1   Exhibition    ~9     none                          no     0-1    no
  2   Battlecruiser ~8     none                          no     0-1    no
  3   Clash         ~7     0-3, NONE Permanent Fast Mana no     0-1    no
  4   High-Power    ~5     0-6, at most 3 Permanent      yes    yes    no
                           Fast Mana
  5   Unlimited     any    no restrictions               yes    yes    yes
  ==  ============  =====  ============================  =====  =====  ===

WHAT CHANGED versus the 2025-10-21 rules this repo encoded before:

  * names: 2 Core -> Battlecruiser, 3 Upgraded -> Clash, 4 Optimized ->
    High-Power, 5 cEDH -> Unlimited (cEDH is now a subset of Bracket 5,
    and the old Brackets 4 and 5 were merged into the new 5);
  * Game Changers carry a CATEGORY; the Permanent Fast Mana category is
    barred from Bracket 3 and capped at three in Bracket 4;
  * Bracket 4 gained a Game Changer cap (six) — it had none;
  * "no two-card combos before turn six" lost its "before turn six":
    Bracket 3 bars intended two-card combos outright;
  * "chained extra turns" became "do you intend to take more than one
    additional turn?", with "no more than one extra-turn card per deck"
    as the stated heuristic;
  * mass land denial is barred in Bracket 4 as well (the new 4 keeps
    that line; only Bracket 5 has no restrictions).

WHAT A STORED ``[B4]`` / ``[B5]`` TAG MEANS NOW: see
``docs/bracket-rules-2026-12-14.md``. Tags are never rewritten here.

Core-layer module: no web imports, no network. The Game Changers list
and its categories come from ``game_changers`` (lazy import, so this
module stays importable in a cold environment).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

#: Effective date of the rules encoded below, and where they come from.
RULES_AS_OF = "2026-12-14"
SOURCE_URL = (
    "https://magic.wizards.com/en/news/announcements/"
    "commander-brackets-beta-update-december-14-2026"
)

#: The category WotC's bracket rules single out (mirrors
#: ``game_changers.PERMANENT_FAST_MANA``; redefined so the table below
#: reads on its own).
PERMANENT_FAST_MANA = "Permanent Fast Mana"


@dataclass(frozen=True)
class BracketRule:
    """One bracket's countable expectations. ``None`` caps mean "no cap"."""

    number: int
    name: str
    #: "Around N turns of setup before losing"; None = "any turn".
    turns: Optional[int]
    max_game_changers: Optional[int]
    max_permanent_fast_mana: Optional[int]
    two_card_combos: bool
    multiple_extra_turns: bool
    mass_land_denial: bool


BRACKETS: dict[int, BracketRule] = {
    1: BracketRule(1, "Exhibition", 9, 0, 0, False, False, False),
    2: BracketRule(2, "Battlecruiser", 8, 0, 0, False, False, False),
    3: BracketRule(3, "Clash", 7, 3, 0, False, False, False),
    4: BracketRule(4, "High-Power", 5, 6, 3, True, True, False),
    5: BracketRule(5, "Unlimited", None, None, None, True, True, True),
}

BRACKET_NAMES: dict[int, str] = {n: r.name for n, r in BRACKETS.items()}

#: The names the same numbers carried before 2026-12-14. Display-only:
#: lets docs and tooltips explain an old label; nothing matches on it.
LEGACY_BRACKET_NAMES: dict[int, str] = {
    1: "Exhibition", 2: "Core", 3: "Upgraded", 4: "Optimized", 5: "cEDH",
}

#: Lowest bracket that permits each non-Game-Changer rule breach.
TWO_CARD_COMBO_FLOOR = 4
MULTIPLE_EXTRA_TURNS_FLOOR = 4
MASS_LAND_DENIAL_FLOOR = 5
#: Heuristic, NOT a WotC rule: the announcement bars only TWO-card
#: combos. A deliberate 3+-card game-ending line still reads as "at
#: least Clash" — the floor this repo has used since the 2025-10-21
#: rules, kept unchanged because the 2026-12-14 text says nothing
#: about longer combos.
MULTI_CARD_COMBO_FLOOR = 3


def bracket_name(bracket: Optional[int], default: str = "?") -> str:
    try:
        return BRACKET_NAMES.get(int(bracket), default)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def game_changer_cap(bracket: int) -> Optional[int]:
    """Max Game Changers at ``bracket`` (None = no cap / unknown bracket)."""
    rule = BRACKETS.get(int(bracket))
    return rule.max_game_changers if rule else None


def permanent_fast_mana_cap(bracket: int) -> Optional[int]:
    """Max Permanent Fast Mana Game Changers at ``bracket`` (None = no cap)."""
    rule = BRACKETS.get(int(bracket))
    return rule.max_permanent_fast_mana if rule else None


def _fast_mana_keys() -> frozenset[str]:
    try:
        from .game_changers import permanent_fast_mana
        return frozenset(n.casefold() for n in permanent_fast_mana())
    except Exception:  # noqa: BLE001 — rules helpers never raise
        return frozenset()


def is_permanent_fast_mana(name: str) -> bool:
    """Is ``name`` a Game Changer in the Permanent Fast Mana category?
    Case-insensitive. Sol Ring is NOT (WotC: "Sol Ring is not a Game
    Changer and is not counted as Permanent Fast Mana")."""
    return str(name).casefold() in _fast_mana_keys()


def fast_mana_among(game_changers: Iterable[str]) -> list[str]:
    """The Permanent Fast Mana cards among ``game_changers`` (order kept)."""
    keys = _fast_mana_keys()
    return [n for n in game_changers if str(n).casefold() in keys]


def category_of(name: str) -> Optional[str]:
    """The Game Changer category of ``name`` (case-insensitive), or None
    when it is not a categorised Game Changer."""
    try:
        from .game_changers import game_changer_categories
        folded = {n.casefold(): c for n, c in game_changer_categories().items()}
    except Exception:  # noqa: BLE001 — rules helpers never raise
        return None
    return folded.get(str(name).casefold())


def legality_fields(
    bracket: Optional[int], in_deck_game_changers: Iterable[str],
) -> dict:
    """The Game Changer fields every audit surface reports the same way
    (dashboard legality banner, ``/api/deck_audit``): each in-deck Game
    Changer's category, the Permanent Fast Mana subset, and the declared
    bracket's breaches by name."""
    names = list(in_deck_game_changers)
    return {
        "game_changer_categories": {n: category_of(n) for n in names},
        "permanent_fast_mana": fast_mana_among(names),
        "bracket_warnings": game_changer_violations(bracket, names),
    }


def lowest_bracket_for(n_game_changers: int, n_fast_mana: int) -> int:
    """Lowest bracket whose Game Changer limits admit these counts."""
    for number in sorted(BRACKETS):
        rule = BRACKETS[number]
        if (rule.max_game_changers is not None
                and n_game_changers > rule.max_game_changers):
            continue
        if (rule.max_permanent_fast_mana is not None
                and n_fast_mana > rule.max_permanent_fast_mana):
            continue
        return number
    return max(BRACKETS)


def game_changer_floor(game_changers: Iterable[str]) -> tuple[int, list[str]]:
    """``(floor, reasons)`` for a deck holding these Game Changers.

    The estimator's hard-floor source. Each reason names the rule that
    set the floor and — for fast mana — the cards, so the explanation
    never has to be re-derived by a consumer.
    """
    names = list(game_changers)
    fast = fast_mana_among(names)
    n, n_fast = len(names), len(fast)
    floor = lowest_bracket_for(n, n_fast)
    reasons: list[str] = []
    if n >= 1:
        reasons.append(
            f"floor B3: {n} Game Changer(s) present "
            f"(B1/B2 allow zero — bracket rules table)"
        )
    if n_fast >= 1:
        reasons.append(
            f"floor B4: {n_fast} Permanent Fast Mana Game Changer(s) "
            f"({', '.join(fast)}) — not allowed in Bracket 3 since "
            f"{RULES_AS_OF}"
        )
    if n > 3:
        reasons.append(
            f"floor B4: {n} Game Changers exceeds B3's max of 3 "
            f"(bracket rules table)"
        )
    if n_fast > 3:
        reasons.append(
            f"floor B5: {n_fast} Permanent Fast Mana Game Changers "
            f"exceeds B4's max of 3 (rules of {RULES_AS_OF})"
        )
    if n > 6:
        reasons.append(
            f"floor B5: {n} Game Changers exceeds B4's max of 6 "
            f"(rules of {RULES_AS_OF})"
        )
    return floor, reasons


def game_changer_violations(
    bracket: Optional[int], game_changers: Iterable[str],
) -> list[str]:
    """Human-readable breaches of ``bracket``'s Game Changer limits.

    One line per breach; Permanent Fast Mana breaches name EACH card
    ("Gaea's Cradle is Permanent Fast Mana — not allowed in Bracket 3
    since 2026-12-14") because that is the line a deck owner acts on.
    Empty when within limits or when ``bracket`` is unknown.
    """
    rule = BRACKETS.get(bracket) if isinstance(bracket, int) else None
    if rule is None:
        return []
    names = list(game_changers)
    fast = fast_mana_among(names)
    out: list[str] = []
    label = f"Bracket {rule.number} ({rule.name})"
    cap = rule.max_game_changers
    if cap is not None and len(names) > cap:
        allows = "no" if cap == 0 else f"up to {cap}"
        out.append(
            f"{label} allows {allows} Game Changers; deck contains "
            f"{len(names)}."
        )
    fast_cap = rule.max_permanent_fast_mana
    if fast_cap == 0 and cap:
        # Only Bracket 3 reaches here (B1/B2 already bar every Game
        # Changer, so the count line above covers them).
        out.extend(
            f"{card} is {PERMANENT_FAST_MANA} — not allowed in Bracket "
            f"{rule.number} since {RULES_AS_OF}"
            for card in fast
        )
    elif fast_cap and len(fast) > fast_cap:
        out.append(
            f"{label} allows up to {fast_cap} {PERMANENT_FAST_MANA} Game "
            f"Changers; deck contains {len(fast)} ({', '.join(fast)})."
        )
    return out


def adding_breaks_cap(
    card: str, bracket: Optional[int], deck_game_changers: Iterable[str],
) -> Optional[str]:
    """Why adding Game Changer ``card`` would exceed ``bracket``'s limits
    given the Game Changers already in the deck, or None when it fits.
    The caller has already established that ``card`` IS a Game Changer
    and is not yet in the deck."""
    rule = BRACKETS.get(bracket) if isinstance(bracket, int) else None
    if rule is None:
        return None
    have = list(deck_game_changers)
    cap = rule.max_game_changers
    if cap is not None and len(have) >= cap:
        return (
            f"{card} is a Game Changer and bracket {rule.number} allows "
            f"{cap} (deck already has {len(have)})"
        )
    fast_cap = rule.max_permanent_fast_mana
    if fast_cap is not None and is_permanent_fast_mana(card):
        n_fast = len(fast_mana_among(have))
        if n_fast >= fast_cap:
            return (
                f"{card} is {PERMANENT_FAST_MANA} and bracket "
                f"{rule.number} allows {fast_cap} (deck already has "
                f"{n_fast}; rules of {RULES_AS_OF})"
            )
    return None


def _gc_text(rule: BracketRule) -> str:
    if rule.max_game_changers is None:
        return "No restrictions"
    if rule.max_game_changers == 0:
        return "None"
    fast = rule.max_permanent_fast_mana
    tail = (f"none from {PERMANENT_FAST_MANA}" if not fast
            else f"up to {fast} from {PERMANENT_FAST_MANA}")
    return f"0-{rule.max_game_changers}, {tail}"


def rules_table() -> list[dict]:
    """The table as JSON-ready rows (the web rules view and the docs)."""
    return [
        {
            "bracket": r.number,
            "name": r.name,
            "legacy_name": LEGACY_BRACKET_NAMES[r.number],
            "turns": r.turns,
            "max_game_changers": r.max_game_changers,
            "max_permanent_fast_mana": r.max_permanent_fast_mana,
            "game_changers": _gc_text(r),
            "two_card_combos": r.two_card_combos,
            "multiple_extra_turns": r.multiple_extra_turns,
            "mass_land_denial": r.mass_land_denial,
        }
        for r in BRACKETS.values()
    ]
