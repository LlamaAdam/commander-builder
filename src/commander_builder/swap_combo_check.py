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
                  3. the two-card reading rests on a required extra piece
                     (Spellbook ``requires``) -> common_reading;
                  4. otherwise official_text (WotC's own words: "no
                     two-card combos that create a loop, lock, or win";
                     a 3+ card combo is outside that sentence, and the
                     repo's B3 floor for it is flagged as a heuristic).

KNOWN CASES THAT ARE NOT IN SPELLBOOK'S TOP 1,500 (Homer, the Hermit +
Hedge Shredder) become rows of their own when every card is in the deck,
with the outcome, label and bracket the owner wrote. A known case's
``becomes_win_with`` cards that the deck holds are listed on the row.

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


def combo_report(deck_text: str, *, spec: Optional[SwapProcess] = None,
                 combos: Optional[list] = None,
                 lookup: Optional[Lookup] = None) -> list[dict]:
    """One row per combo in ``deck_text`` (commander + main)."""
    from . import bracket_rules
    from .combo_detection import combo_bracket_floor, detect_combos_in_deck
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
            extra: str = "") -> dict:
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
                "line": plain(line)}

    for combo in detect_combos_in_deck(deck_text, combos, lookup=lookup):
        cards = list(combo.get("cards") or [])
        keyset = frozenset(_key(c) for c in cards)
        seen.add(keyset)
        required = sum(int(r.get("quantity") or 1) for r in combo.get("requires") or [])
        pieces = len(cards) + required
        case = cases.get(keyset)
        floor = combo_bracket_floor(combo)
        if case and case.bracket:
            floor = max(floor, case.bracket)
        if case and case.label:
            label = case.label
        elif len(cards) == 2 and any(_key(c) in commanders for c in cards):
            label = spec.commander_plus_one_label
        elif required and len(cards) == 2 and floor >= bracket_rules.TWO_CARD_COMBO_FLOOR:
            label = "common_reading"
        else:
            label = "official_text"
        outcome = case.outcome_alone if case and case.outcome_alone else outcome_alone(combo)
        rows.append(row(cards, str(combo.get("produces") or ""), pieces, outcome, floor,
                        label, "spellbook", str(combo.get("requires_state") or ""), case,
                        extra=_required_pieces_text(combo, len(cards))))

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
