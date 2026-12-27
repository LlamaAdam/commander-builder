"""Step 10 of the owner's swap process: a report row per combo.

2026-12-26. ``data/swap_process.yaml`` step 10 asks, for every combo in
the full list after a swap: ``piece_count``, ``outcome_alone`` (wins /
locks / loop_no_win), ``bracket_verdict`` and a ``verdict_label``
(official_text / common_reading / gray_area). This module builds those
rows from code the repo already has, and adds the owner's ``known_cases``:

  pieces        ``combo_detection.detect_combos_in_deck`` (Commander
                Spellbook data, with ``combo_requires`` deciding whether a
                required extra piece is in the deck). ``piece_count`` is
                the named cards plus the quantity of every required piece.
  outcome_alone ``combo_detection.combo_outcome``: ``kill`` -> wins; a
                ``value`` combo whose features say "Lock" -> locks; any
                other loop (an unbounded resource with no outlet in the
                combo itself, or value) -> loop_no_win.
  bracket       ``combo_detection.combo_bracket_floor`` (which reads
                ``bracket_rules``), dated with ``RULES_AS_OF``.
  label         first match wins:
                  1. a known case naming exactly these cards -> its label
                     (The Gitrog Monster + Dakmor Salvage: gray_area);
                  2. one of the two pieces is the deck's commander -> the
                     file's ``commander_plus_one_card.label``
                     (common_reading: "NOT official text; Spellbook
                     method");
                  3. two named cards plus a required extra piece
                     (Spellbook ``requires``) that would floor the deck
                     if it were a two-card combo -> common_reading (the
                     piece count rests on Spellbook's data);
                  4. otherwise official_text (WotC's own words: "no
                     two-card combos that create a loop, lock, or win";
                     a 3+ card combo is outside that sentence, and the
                     repo's B3 floor for it is flagged as a heuristic).

KNOWN CASES THAT ARE NOT IN SPELLBOOK'S TOP 1,500 (Homer, the Hermit +
Hedge Shredder) become rows of their own when every card is in the deck,
with the outcome, label and bracket the owner wrote. A known case's
``becomes_win_with`` cards that the deck holds are listed on the row.

THREE-CARD LOOPS (2026-12-27, owner decision). Two named cards plus a
required third card are a three-card combo
(``combo_detection.combo_piece_count``), which the WotC sentence about
two-card combos does not reach: the row sets no Bracket 4 floor. It
carries ``not_two_card: True`` and a ``flag`` sentence the audit prints
under its rule zero flags, louder when the combo wins by itself.

Every line goes through ``swap_process.plain`` (no em / en dashes, no
curly quotes). Core module: no web imports, no network.
"""
from __future__ import annotations

from typing import Callable, Optional

from .swap_process import SwapProcess, plain

Lookup = Callable[[str], Optional[dict]]


def _key(name: str) -> str:
    return str(name).split(" // ")[0].strip().lower()


def outcome_alone(combo: dict) -> str:
    from .combo_detection import combo_outcome
    kind, _needs = combo_outcome(combo)
    if kind == "kill":
        return "wins"
    features = [f.strip().lower() for f in str(combo.get("produces") or "").split(";")]
    if "lock" in features:
        return "locks"
    return "loop_no_win"


def _bracket_verdict(floor: int, pieces: int, rules_as_of: str) -> str:
    if floor <= 1:
        return f"no bracket pressure (rules of {rules_as_of})"
    if pieces > 2 and floor == 3:
        return (f"lowest bracket {floor}: repo heuristic for 3+ card combos, "
                f"not a WotC rule (rules of {rules_as_of})")
    return f"lowest bracket {floor} (rules of {rules_as_of})"


def _required_pieces_text(combo: dict, named: int) -> str:
    """`` (the 2 named cards plus ...)`` for a combo Spellbook lists with
    required extra pieces; empty when it has none. Each piece is shown
    with the deck card that fills it, or as not checked."""
    requires = combo.get("requires") or []
    if not requires:
        return ""
    detail = {d.get("name"): d for d in combo.get("requires_detail") or []}
    parts = []
    for req in requires:
        name = str(req.get("name") or "?")
        qty = int(req.get("quantity") or 1)
        label = name + (f" x{qty}" if qty > 1 else "")
        found = detail.get(req.get("name")) or {}
        if found.get("state") == "met" and found.get("cards"):
            parts.append(f"{label}: {', '.join(found['cards'])}")
        else:
            parts.append(f"{label}, not checked")
    return f" (the {named} named cards plus {'; '.join(parts)})"


_NUMBER = {3: "three", 4: "four", 5: "five", 6: "six"}


def not_two_card_flag(combo: dict, outcome: str) -> str:
    """The rule zero sentence for two named cards that need a third card:
    ``three-card loop, not counted as a two-card combo: A + B with C
    (loop, does not win alone)``. Upper case and a request to tell the
    table when the combo wins by itself."""
    from .combo_detection import combo_piece_count
    pieces = combo_piece_count(combo)
    count = _NUMBER.get(pieces, str(pieces))
    detail = {d.get("name"): d for d in combo.get("requires_detail") or []}
    extra = []
    for req in combo.get("requires") or []:
        name = str(req.get("name") or "?")
        qty = int(req.get("quantity") or 1)
        found = detail.get(req.get("name")) or {}
        if found.get("state") == "met" and found.get("cards"):
            extra.append(", ".join(found["cards"]))
        else:
            extra.append(f"{name}{f' x{qty}' if qty > 1 else ''} (not checked in this deck)")
    pair = " + ".join(combo.get("cards") or [])
    with_ = " and ".join(extra)
    if outcome == "wins":
        return plain(f"{count.upper()}-CARD WIN, not counted as a two-card combo: {pair} "
                     f"with {with_} (wins by itself; the rule names two-card combos "
                     f"only, tell the table)")
    kind = "lock" if outcome == "locks" else "loop"
    tail = "a lock, not a win" if outcome == "locks" else "loop, does not win alone"
    return plain(f"{count}-card {kind}, not counted as a two-card combo: {pair} "
                 f"with {with_} ({tail})")


def combo_report(deck_text: str, *, spec: Optional[SwapProcess] = None,
                 combos: Optional[list] = None,
                 lookup: Optional[Lookup] = None) -> list[dict]:
    """One row per combo in ``deck_text`` (commander + main)."""
    from . import bracket_rules
    from .combo_detection import (
        combo_bracket_floor, creates_lock, detect_combos_in_deck, is_game_ending)
    from .dck_utils import section_card_names
    from .deck_library_analyzer import iter_deck_cards
    from .swap_process import load_swap_process
    spec = spec if spec is not None else load_swap_process()
    have = {_key(n) for _q, n in iter_deck_cards(deck_text)}
    commanders = {_key(n) for n in section_card_names(deck_text, "Commander")}
    cases = {frozenset(_key(c) for c in case.combo): case for case in spec.combo_cases()}
    rows: list[dict] = []
    seen: set[frozenset] = set()

    def row(cards: list[str], produces: str, pieces: int, outcome: str, floor: int,
            label: str, source: str, requires_state: str = "", case=None,
            extra: str = "", flag: str = "") -> dict:
        wins_with = [c for c in (case.becomes_win_with if case else ()) if _key(c) in have]
        verdict = _bracket_verdict(floor, pieces, bracket_rules.RULES_AS_OF)
        # ``extra`` says what the pieces beyond the named cards are. Without
        # it the owner's first run read "Emiel the Blessed + Enduring
        # Vitality: 4 pieces" beside two names (2026-12-26).
        line = (f"{' + '.join(cards)}: {pieces} pieces{extra}, outcome alone {outcome}, "
                f"{verdict}, label {label}")
        if case and case.action:
            line += f", {case.action.replace('_', ' ')}"
        if wins_with:
            line += f"; becomes a win with {', '.join(wins_with)} (in this deck)"
        return {"cards": list(cards), "produces": produces, "piece_count": pieces,
                "outcome_alone": outcome, "bracket_floor": floor,
                "bracket_verdict": verdict, "verdict_label": label,
                "commander_piece": any(_key(c) in commanders for c in cards),
                "requires_state": requires_state, "source": source,
                "known_case": bool(case), "becomes_win_with_in_deck": wins_with,
                # 2026-12-27: two named cards plus a required third card.
                "not_two_card": bool(flag), "flag": flag,
                "line": plain(line)}

    for combo in detect_combos_in_deck(deck_text, combos, lookup=lookup):
        cards = list(combo.get("cards") or [])
        keyset = frozenset(_key(c) for c in cards)
        seen.add(keyset)
        required = sum(int(r.get("quantity") or 1) for r in combo.get("requires") or [])
        pieces = len(cards) + required
        case = cases.get(keyset)
        floor = combo_bracket_floor(combo)
        # Two names that would be a barred two-card combo (a loop, lock or
        # win) if Spellbook did not require a third card for them.
        needs_third = bool(required and len(cards) <= 2
                           and (is_game_ending(combo) or creates_lock(combo)))
        if case and case.bracket:
            floor = max(floor, case.bracket)
        if case and case.label:
            label = case.label
        elif len(cards) == 2 and any(_key(c) in commanders for c in cards):
            label = spec.commander_plus_one_label
        elif needs_third:
            label = "common_reading"
        else:
            label = "official_text"
        outcome = case.outcome_alone if case and case.outcome_alone else outcome_alone(combo)
        rows.append(row(cards, str(combo.get("produces") or ""), pieces, outcome, floor,
                        label, "spellbook", str(combo.get("requires_state") or ""), case,
                        extra=_required_pieces_text(combo, len(cards)),
                        flag=not_two_card_flag(combo, outcome) if needs_third else ""))

    for keyset, case in cases.items():
        if keyset in seen or not keyset <= have:
            continue
        floor = case.bracket or (bracket_rules.TWO_CARD_COMBO_FLOOR
                                 if case.outcome_alone in ("wins", "locks") and len(keyset) == 2
                                 else 1)
        rows.append(row(list(case.combo), "", len(case.combo),
                        case.outcome_alone or "loop_no_win", floor,
                        case.label or "common_reading", "known_case", case=case))
    return rows
