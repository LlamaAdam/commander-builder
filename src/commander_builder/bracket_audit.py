"""Read-only audit: decks whose declared ``[B<n>]`` tag the bracket rules
of 2026-12-14 contradict.

WHY THIS MODULE (2026-12-20, owner decision BR-D2: "list them, never
rename"). WotC's update changed what Brackets 3, 4 and 5 mean, so a deck
that was a correct ``[B3]`` list on 2026-12-13 can break Bracket 3 today
without having changed: a Permanent Fast Mana Game Changer, a late-game
two-card combo, two extra-turn spells. The owner wants to SEE those
decks, with the reason in plain words, and decide per deck. This module
only reads: it never writes, renames or retags a file.

WHAT "CONTRADICT" MEANS. A deck is listed when a countable RULE puts its
floor above the declared bracket (``bracket_estimator``'s hard floor,
which reads the one table in ``bracket_rules``). The weighted estimate
merely disagreeing with the tag is a heuristic opinion, not a
contradiction; it is reported beside each deck (with the estimator's own
confidence and "insufficient signal" state) and counted in the summary,
but never the reason a deck is listed.

OFFLINE BY DEFAULT. The Game Changers list is read from the on-disk
cache or the bundled copy, card data from the local oracle snapshots
only, and the report says what it could not check (cards missing from
the oracle cache, an absent salt cache, a bundled Game Changers list).
``online=True`` lets the estimator's context lookups use the network.

BANNED CARDS (2026-12-26). Every deck is also checked against the
Commander ban list (``ban_list``: the local oracle snapshots, and a
dated list captured from Scryfall for cards without one). A banned card
is its own line under its own heading. It does NOT move the bracket
floor and does not make a deck "contradicted": a ban is not a bracket
rule, a deck holding a banned card is not a legal Commander deck at any
bracket, and the floor still says what the rest of the list is. So a
``[B3]`` deck with Mana Crypt and nothing else wrong is listed under
"Banned in Commander", not under the bracket contradictions.

SECOND OPINION (2026-12-26, opt-in). ``--spellbook`` asks Commander
Spellbook's bracket estimator about each deck (``spellbook_bracket``) and
shows where it and this tool disagree. It is a flag for the owner to look
at: it never changes ``floor``, ``contradicted`` or any reason line.

BUILD SHAPE (2026-12-26, report only). Four lines per deck from
``build_shape``: land count, draw with the looting counted out, nonland
cards of mana value 6 or more, win routes. They sit beside comparison
numbers that are not the owner's rules; they never change ``floor``,
``contradicted`` or a reason line, and no guard reads them. Printed for
the decks the report already lists (``--shape`` prints every deck);
``--json`` carries them for every deck.

POSSIBLE BASIC PADDING (2026-12-27, report only). A fifth build shape
line for a list that looks filled with basic lands (``basic_padding``):
the file records added basics, a `` v<N>`` copy beside it has clearly
fewer, or it has 44 lands or more. A deck carrying it is shown in the
section even when nothing else lists it, and the section ends with how
many decks carry it.

The pool re-curation script (``scripts/recurate_bracket_pools.py``,
decision BR-D3) reuses :func:`audit_deck` so both tools give one deck
one answer.

Core-layer module: no web imports.
"""
from __future__ import annotations
from .dck_utils import list_deck_files

import argparse
import json
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from . import bracket_rules as _rules

_BRACKET_TAG = re.compile(r"\[B([1-5])\]")
_NUMBER_WORDS = {0: "zero", 1: "one", 2: "two", 3: "three", 4: "four",
                 5: "five", 6: "six"}


def declared_bracket(filename: str) -> Optional[int]:
    """The ``[B<n>]`` tag in a deck filename, or None when untagged."""
    m = _BRACKET_TAG.search(filename)
    return int(m.group(1)) if m else None


@contextmanager
def offline_game_changers() -> Iterator[bool]:
    """Make ``load_game_changers`` serve the offline list for the block.

    WHY: the estimator calls ``load_game_changers``, which refreshes a
    stale cache over the network — right for a dashboard, wrong for a
    report that promised to stay offline. Pinning the loader's own
    process memo to ``game_changers.offline_game_changers()`` is the one
    seam that does not change the estimator's signature for every other
    caller. Yields True when the BUNDLED list (not a trusted cache) is
    what got pinned. The previous memo is restored on exit.
    """
    from . import game_changers as gc

    names = gc.offline_game_changers()
    bundled = bool(gc._FALLBACK_USED)
    saved = gc._MEMO
    gc._MEMO = (time.monotonic(), frozenset(names), float("inf"))
    try:
        yield bundled
    finally:
        gc._MEMO = saved


def _display_names(deck_text: str) -> dict[str, str]:
    """lowercase -> the spelling the deck file uses (signals are lowercase)."""
    from .deck_library_analyzer import iter_deck_cards
    out: dict[str, str] = {}
    for _qty, name in iter_deck_cards(deck_text or ""):
        out.setdefault(name.lower(), name)
    return out


def _word(n: int) -> str:
    return _NUMBER_WORDS.get(n, str(n))


def rule_reasons(deck_text: str, declared: int, estimate: dict) -> list[str]:
    """Why the rules of 2026-12-14 do not admit this deck at ``declared``,
    one plain sentence per broken rule. Empty when the deck fits.

    Built from the estimator's own signals, so the audit can never
    disagree with the floor it reports.
    """
    signals = estimate.get("signals") or {}
    shown = _display_names(deck_text)
    name = lambda low: shown.get(str(low).lower(), str(low))  # noqa: E731
    rule = _rules.BRACKETS.get(declared)
    if rule is None:
        return []
    reasons: list[str] = []

    # Names are joined with "; ": a card name can hold a comma, and the
    # owner's first run read "4 Game Changers ... (Ad Nauseam, Demonic
    # Consultation, Narset, Parter of Veils, Thassa's Oracle)" as five.
    gcs = list(signals.get("game_changers") or [])
    fast = list(signals.get("permanent_fast_mana") or [])
    cap = rule.max_game_changers
    if cap is not None and len(gcs) > cap:
        if cap == 0:
            reasons.append(
                f"{len(gcs)} Game Changer{'s' if len(gcs) != 1 else ''} "
                f"({'; '.join(gcs)}) - Bracket {declared} allows none"
            )
        else:
            reasons.append(
                f"{len(gcs)} Game Changers exceeds Bracket {declared}'s "
                f"{_word(cap)} ({'; '.join(gcs)})"
            )
    fast_cap = rule.max_permanent_fast_mana
    if fast_cap == 0 and cap:
        reasons.extend(
            f"{card} is {_rules.PERMANENT_FAST_MANA} - not allowed in "
            f"Bracket {declared}" for card in fast
        )
    elif fast_cap and len(fast) > fast_cap:
        reasons.append(
            f"{len(fast)} {_rules.PERMANENT_FAST_MANA} Game Changers "
            f"exceeds Bracket {declared}'s {_word(fast_cap)} "
            f"({'; '.join(fast)})"
        )

    from .bracket_estimator import _detect_game_ending_combos
    from .combo_detection import combo_piece_count
    for combo in _detect_game_ending_combos(deck_text):
        cards = [name(c) for c in combo.get("cards") or []]
        floor = int(combo.get("bracket_floor") or 1)
        if floor <= declared:
            continue
        needs = ""
        if combo.get("requires_state") == "unchecked":
            pieces = ", ".join(d["name"] for d in combo.get("requires_detail") or []
                               if d.get("state") == "unchecked")
            needs = f" (also needs {pieces}; not checked)"
        elif combo.get("requires_state") == "met":
            have = ", ".join(c for d in combo.get("requires_detail") or []
                             for c in d.get("cards") or [])
            needs = f" (with {have})"
        pieces = combo_piece_count(combo)
        if pieces <= 2:
            kind = "two-card lock combo" if combo.get("lock_only") else "two-card combo"
            reasons.append(
                f"{kind} {' + '.join(cards)} floors at {floor}{needs}"
            )
        else:
            # 2026-12-27: two names plus a required third card count as a
            # three-card line (``combo_detection.combo_piece_count``).
            reasons.append(
                f"{pieces}-card game-ending combo {' + '.join(cards)}{needs} "
                f"floors at {floor} (repo heuristic, not a WotC rule)"
            )

    turns = [name(c) for c in signals.get("extra_turn_cards") or []]
    engines = [name(c) for c in
               signals.get("extra_turn_repeatable_enablers") or []]
    if not rule.multiple_extra_turns:
        if len(turns) >= 2:
            reasons.append(
                f"{len(turns)} extra-turn cards ({'; '.join(turns)}) - "
                f"Bracket {declared} expects at most one"
            )
        elif turns and engines:
            reasons.append(
                f"1 extra-turn card ({turns[0]}) with a repeatable "
                f"recursion engine ({'; '.join(engines[:3])}) - built to "
                f"take more than one extra turn"
            )
    if signals.get("mld_cards") and not rule.mass_land_denial:
        reasons.append(
            f"mass land denial ({'; '.join(_with_why(signals, 'mld_cards', 'mld_shapes', name))}) "
            f"- only Bracket 5 allows it"
        )
    return _dedupe([_plain(r) for r in reasons])


def _plain(text: str) -> str:
    """The owner's style rule (no em dash, en dash or curly quotes)."""
    from .swap_process import plain
    return plain(text)


def _dedupe(lines: list[str]) -> list[str]:
    return list(dict.fromkeys(lines))


def _refresh_command() -> str:
    from .game_changers import REFRESH_COMMAND
    return REFRESH_COMMAND


def is_owner_deck(filename: str) -> bool:
    """``--mine``: the owner's own decks. File names starting ``[USER]``,
    without the generated ``__tier3_*`` variants the pipeline writes
    beside them."""
    name = Path(filename).name
    return name.startswith("[USER]") and "__tier3_" not in name


def step10_adds_something(row: dict, reasons: list[str]) -> bool:
    """Is a step-10 row worth its own line under a listed deck?

    The reasons above it already name every combo that floors the deck,
    so by default a row is printed only when it says something they do
    not: its label is ``common_reading`` or ``gray_area`` (a reading, not
    the official text), or it is a two-card combo no reason names.
    ``--step10`` prints every row; ``--json`` always carries all of them.
    """
    if row.get("verdict_label") in ("common_reading", "gray_area"):
        return True
    cards = row.get("cards") or []
    if len(cards) != 2:
        return False
    pair = " + ".join(cards).lower()
    flipped = " + ".join(reversed(cards)).lower()
    return not any(pair in r.lower() or flipped in r.lower() for r in reasons)


def _with_why(signals: dict, cards_key: str, shapes_key: str, name) -> list[str]:
    """``Card: what its text does`` for each counted card, so the line
    says why the card is in the class (``bracket_card_rules.SHAPES``)."""
    from .bracket_card_rules import SHAPES
    shapes = signals.get(shapes_key) or {}
    return [f"{name(c)}: {SHAPES[shapes[c]]}" if shapes.get(c) in SHAPES else name(c)
            for c in signals.get(cards_key) or []]


def not_counted_notes(deck_text: str, signals: dict) -> list[str]:
    """Cards a rule looked at and set aside: an extra turn or land denial
    that sits on a planeswalker's last loyalty ability, or an extra turn
    handed to an opponent. Shown so the owner sees they were read; they
    floor nothing."""
    from .bracket_card_rules import SHAPES
    shown = _display_names(deck_text)
    notes = []
    for key in ("extra_turn_shapes", "mld_shapes"):
        for card, shape in (signals.get(key) or {}).items():
            if shape in SHAPES and "not counted" in SHAPES[shape]:
                notes.append(f"{shown.get(str(card).lower(), card)}: {SHAPES[shape]}")
    return notes


def _ban_check(deck_text: str, online: bool) -> dict:
    """``ban_list.check_banned`` over the deck's cards. Offline it reads
    local snapshots only; ``online`` lets a missing card be fetched."""
    from .ban_list import check_banned
    from .deck_library_analyzer import iter_deck_cards
    names = [name for _qty, name in iter_deck_cards(deck_text or "")]
    lookup = None
    if online:
        from datetime import datetime, timezone
        from .scryfall_client import lookup_card
        today = datetime.now(timezone.utc).date()

        def lookup(card: str):
            data = lookup_card(card)
            return data, (today if data else None)
    try:
        return check_banned(names, lookup=lookup)
    except Exception as exc:  # noqa: BLE001 - the audit must not fail on it
        return {"banned": [], "not_in_format": [], "as_of": None, "checked": 0,
                "from_snapshots": 0, "from_list": 0, "unknown": len(names),
                "notes": [f"ban check not run ({type(exc).__name__}: {exc})"]}


def _estimate(deck_text: str, declared: Optional[int], path: Optional[Path],
              online: bool) -> tuple[dict, list[str]]:
    """``(estimate, unchecked)`` — the estimator's result plus what the
    offline run could not look at for this deck."""
    from .bracket_estimator import derive_signals, estimate_bracket
    from .scryfall_client import lookup_card

    missing: list[str] = []

    def cached(card: str):
        data = lookup_card(card, cache_only=not online)
        if not data:
            missing.append(card)
        return data

    avg_cmc, archetype = derive_signals(deck_text, path, lookup=cached)
    result = estimate_bracket(
        deck_text, declared=declared, avg_cmc=avg_cmc, archetype=archetype,
    )
    unchecked: list[str] = []
    if missing:
        where = "Scryfall" if online else "the local oracle cache"
        unchecked.append(
            f"curve: {len(missing)} card(s) not in {where}"
            + (" - average mana value unavailable" if avg_cmc is None
               else " - average mana value is partial")
        )
    if (result.get("signals") or {}).get("salt_count") is None:
        unchecked.append("salt: no local EDHREC salt cache")
    return result, unchecked


def audit_deck(
    path: Path, *, against: Optional[int] = None, online: bool = False,
    spellbook=None,
) -> dict:
    """One deck's finding. Never raises on a readable file; never writes.

    ``against`` checks the deck against that bracket instead of its
    filename tag (the pool re-curation asks "does this deck fit the
    Bracket 4 POOL", whatever its tag says).

    ``contradicted`` is True when a rule floors the deck above its tag.
    ``state`` is ``"contradicted"``, ``"ok"``, ``"untagged"``,
    ``"unreadable"`` or ``"not_checked"`` (a rule check failed and nothing
    it did manage to check floors the deck above its tag: ``errors`` says
    what failed; such a deck is never reported as fitting its tag); ``estimate_note`` carries the estimator's
    confidence, including its "insufficient signal" state.

    ``spellbook`` (True, or a ``spellbook_bracket.SecondOpinion``) adds
    ``finding["spellbook"]``: Commander Spellbook's estimate beside this
    one. It uses the network (one request per deck, cached on disk) and
    changes no other field.
    """
    finding = _audit_deck(path, against=against, online=online)
    if spellbook and finding["state"] != "unreadable":
        finding["spellbook"] = _second_opinion(finding, spellbook)
    finding.pop("_signals", None)
    return finding


def _second_opinion(finding: dict, spellbook) -> dict:
    """Commander Spellbook's estimate beside ``finding``. Never raises."""
    from .swap_process import plain
    try:
        from . import spellbook_bracket as sb
        from .dck_utils import read_deck_text
        asker = spellbook if isinstance(spellbook, sb.SecondOpinion) else sb.SecondOpinion()
        text = read_deck_text(Path(finding["path"]), warn=False)
        return sb.compare(
            asker.ask(text), deck_text=text, declared=finding["declared"],
            floor=finding["floor"], estimate=finding["estimate"],
            signals=finding.get("_signals"), tool_combos=finding["combo_check"],
            banned=finding.get("banned"))
    except Exception as exc:  # noqa: BLE001 - a second opinion must not fail the audit
        reason = f"internal error ({type(exc).__name__}: {exc})"
        return {"state": "not_checked", "reason": reason, "agrees": None,
                "lines": [plain(f"Spellbook: not checked ({reason})")]}


def _audit_deck(path: Path, *, against: Optional[int], online: bool) -> dict:
    from .dck_utils import read_deck_text

    path = Path(path)
    declared = against if against is not None else declared_bracket(path.name)
    finding: dict = {
        "deck": path.name, "path": str(path), "declared": declared,
        "floor": None, "estimate": None, "confidence": None,
        "mismatch_level": None, "contradicted": False, "reasons": [],
        "unchecked": [], "state": "ok", "estimate_note": "",
        # What failed, when a rule check could not run at all (the combo
        # detector or the estimator raised). Not empty: the deck is "not
        # checked", whatever floor was computed from the rest.
        "errors": [],
        "combos_not_counted": [],
        # 2026-12-26: the owner's swap process step 10, one row per combo
        # (``swap_combo_check``): piece count, outcome alone, bracket
        # verdict, label. ``rule_zero_flags`` are its gray_area lines.
        "combo_check": [], "rule_zero_flags": [],
        # 2026-12-26: Commander Spellbook's estimate, only with --spellbook.
        "spellbook": None,
        # 2026-12-26: banned cards (``ban_list``). Their own line; they
        # never move ``floor`` or ``contradicted`` (module docstring).
        "banned": [], "ban_check": None,
        # 2026-12-26: cards the extra-turn / land-denial rules read and
        # set aside (a planeswalker's last ability, an opponent's turn).
        "not_counted": [],
        # 2026-12-26: four report-only lines (``build_shape``). They never
        # move ``floor`` or ``contradicted`` and no guard reads them.
        "build_shape": None,
    }
    try:
        text = read_deck_text(path, warn=False)
    except OSError as exc:
        finding.update(state="unreadable",
                       unchecked=[f"file could not be read ({exc})"])
        return finding
    result, unchecked = _estimate(text, declared, path, online)
    finding["errors"] = _dedupe([_plain(e) for e in result.get("errors") or []])
    finding["build_shape"] = _build_shape(text, online)
    # 2026-12-27: "possible basic padding" (``basic_padding``), a fifth
    # build shape line for a list that looks filled with basics.
    if isinstance(finding["build_shape"], dict):
        _basic_padding(finding["build_shape"], text, path, online)
    from .combo_detection import combos_missing_a_piece
    try:
        lacking = combos_missing_a_piece(text)
    except Exception as exc:  # noqa: BLE001 - reported as "not checked" below
        lacking = []
        finding["errors"] = _dedupe(finding["errors"] + [
            _plain(f"combo check failed ({type(exc).__name__}: {exc})")])
    finding["combos_not_counted"] = [
        f"{' + '.join(c.get('cards') or [])}: needs "
        + "; ".join(f"{d['name']}" + (f" x{d['need']}" if d.get("need", 1) > 1 else "")
                    for d in c.get("requires_detail") or [] if d.get("state") == "missing")
        + " - none in the deck"
        for c in lacking
    ]
    finding["combos_not_counted"] = _dedupe(
        [_plain(c) for c in finding["combos_not_counted"]])
    finding["ban_check"] = _ban_check(text, online)
    finding["banned"] = [b["card"] for b in finding["ban_check"]["banned"]]
    finding["not_counted"] = not_counted_notes(text, result.get("signals") or {})
    finding["combo_check"], case_lines = _combo_check(text, unchecked)
    # 2026-12-27: also the combos that need a third card and so are not
    # counted as two-card combos (``swap_combo_check.not_two_card_flag``).
    finding["rule_zero_flags"] = _dedupe(
        [r["line"] for r in finding["combo_check"] if r["verdict_label"] == "gray_area"]
        + [r["flag"] for r in finding["combo_check"] if r.get("flag")])
    finding.update(
        floor=result["floor"], estimate=result["estimate"],
        confidence=result["confidence"],
        mismatch_level=result.get("mismatch_level"), unchecked=unchecked,
        _signals=result.get("signals") or {},
    )
    if result.get("mismatch_level") == "low_signal":
        finding["estimate_note"] = (
            f"estimates B{result['estimate']}? - insufficient signal "
            f"(low confidence)"
        )
    else:
        # 2026-12-27: an estimate above the rules floor is the weighted
        # heuristics talking, so the line names the three largest ("fits
        # B3 (estimates B5 (high confidence))" told the owner nothing).
        why = result.get("above_floor") or []
        finding["estimate_note"] = _plain(
            f"estimates B{result['estimate']} "
            f"({result['confidence']} confidence"
            + (f"; heuristic, above the rules floor on {'; '.join(why[:3])}"
               if why else "") + ")"
        )
        finding["estimate_why"] = why
    if declared is None:
        finding["state"] = "untagged"
        return finding
    finding = _audit_against_tag(finding, text, declared, result, case_lines)
    if finding["errors"] and not finding["contradicted"]:
        # A failed check found nothing because it did not look. "ok" here
        # would tell the owner the deck fits its tag.
        finding["state"] = "not_checked"
    return finding


def _audit_against_tag(finding: dict, text: str, declared: int, result: dict,
                       case_lines: list[tuple[int, str]]) -> dict:
    """Set ``contradicted`` / ``reasons`` / ``floor`` for a tagged deck."""
    # A known case of the owner's that Spellbook does not list (Homer, the
    # Hermit + Hedge Shredder) floors the deck at the bracket he wrote.
    case_floor = max([r["bracket_floor"] for r in finding["combo_check"]
                      if r["source"] == "known_case"] or [1])
    if case_floor > declared:
        finding["floor"] = max(result["floor"], case_floor)
        if result["floor"] <= declared:
            finding["reasons"] = [line for floor, line in case_lines if floor > declared]
            finding["contradicted"] = True
            finding["state"] = "contradicted"
            return finding
    if result["floor"] > declared:
        reasons = rule_reasons(text, declared, result)
        # The floor is authoritative; if no sentence was built for it
        # (a rule added to the estimator but not here), fall back to the
        # estimator's own floor lines rather than list a deck silently.
        finding["reasons"] = reasons or [
            _plain(r) for r in result["reasons"] if r.startswith("floor")
        ]
        finding["reasons"] += [line for floor, line in case_lines if floor > declared]
        finding["contradicted"] = True
        finding["state"] = "contradicted"
    return finding


def _build_shape(text: str, online: bool) -> dict:
    """``build_shape.build_shape`` over the deck, reading the same card
    data as the rest of the audit (local snapshots unless ``online``).
    Never raises."""
    try:
        from .build_shape import build_shape
        from .scryfall_client import lookup_card
        return build_shape(
            text, lambda card: lookup_card(card, cache_only=not online))
    except Exception as exc:  # noqa: BLE001 - a report line must not fail the audit
        line = _plain(f"build shape: not checked: {type(exc).__name__}: {exc}")
        return {"lines": [line]}


def _basic_padding(shape: dict, text: str, path: Path, online: bool) -> None:
    """``build_shape.add_basic_padding`` with the audit's card data.
    Never raises."""
    try:
        from .build_shape import add_basic_padding
        from .scryfall_client import lookup_card
        add_basic_padding(
            shape, text, lambda card: lookup_card(card, cache_only=not online),
            path)
    except Exception as exc:  # noqa: BLE001 - a report line must not fail the audit
        shape["basic_padding"] = {"flagged": False, "signal": None, "line": None,
                                  "error": f"{type(exc).__name__}: {exc}"}


def padded_decks(report: dict) -> list[dict]:
    """The findings whose list looks padded with basics, in scan order."""
    return [f for f in report.get("findings") or []
            if ((f.get("build_shape") or {}).get("basic_padding") or {}).get("flagged")]


def listed_decks(report: dict) -> list[dict]:
    """The findings the text report names under any heading (a broken
    bracket rule, a banned card, a rule zero flag, a combo not counted),
    in scan order, each once."""
    named = {id(f) for key in ("contradicted", "with_banned_cards",
                               "ok_with_combos_not_counted")
             for f in report.get(key) or []}
    return [f for f in report.get("findings") or []
            if id(f) in named or f.get("rule_zero_flags")]


def _build_shape_lines(report: dict, *, every: bool) -> list[str]:
    """The build shape section. Plain ASCII punctuation (the owner's
    style rule); every line goes through ``swap_process.plain``."""
    from .build_shape import COMPARISON_SOURCE
    readable = [f for f in report.get("findings") or [] if f.get("build_shape")]
    padded = padded_decks(report)
    if every:
        shown = readable
    else:
        # The decks named above, and any deck carrying the padding
        # warning: it would otherwise only be seen with --shape.
        keep = {id(f) for f in listed_decks(report)} | {id(f) for f in padded}
        shown = [f for f in readable if id(f) in keep]
    if not readable:
        return []
    lines = [
        "",
        "  Build shape (report only: blocks no swap, moves no floor; the "
        "comparison numbers are not the owner's rules)",
        f"    {COMPARISON_SOURCE}",
    ]
    for f in shown:
        lines.append(f"  {f['deck']}")
        lines.extend(f"      - {line}" for line in f["build_shape"]["lines"])
    if not every:
        lines.append(
            f"  build shape: {len(shown)} of {len(readable)} deck(s) shown "
            f"(the decks listed above"
            + (", and the decks with possible basic padding" if padded else "")
            + "); --shape prints every deck")
    if padded:
        lines.append(
            f"  possible basic padding: {len(padded)} of {len(readable)} "
            f"deck(s): " + "; ".join(f["deck"] for f in padded))
    else:
        lines.append(
            f"  possible basic padding: none of {len(readable)} deck(s)")
    return [_plain(line) for line in lines]


def _combo_check(text: str, unchecked: list[str]) -> tuple[list[dict], list[tuple[int, str]]]:
    """Step-10 rows for one deck, plus the reason lines of the owner's
    known-case combos Spellbook does not list. Never raises: a broken
    swap process file becomes an ``unchecked`` line."""
    try:
        from .swap_combo_check import combo_report
        rows = combo_report(text)
    except Exception as exc:  # noqa: BLE001 - the audit must not fail on it
        unchecked.append(f"swap process step 10 not run ({exc})")
        return [], []
    cases = [(r["bracket_floor"],
              f"known case (owner's swap_process.yaml): {r['line']}")
             for r in rows if r["source"] == "known_case"]
    return rows, cases


def audit_dir(deck_dirs: list[Path], *, online: bool = False,
              spellbook=None, mine: bool = False) -> dict:
    """Audit every ``*.dck`` directly inside each of ``deck_dirs``.

    ``mine`` audits only the owner's decks (:func:`is_owner_deck`); the
    others are not read at all (and, with ``spellbook``, not asked about)
    and are counted in ``hidden_not_mine``.

    ``spellbook`` (True, or a ``spellbook_bracket.SecondOpinion``) adds
    Commander Spellbook's estimate to every finding; see :func:`audit_deck`.
    """
    if spellbook is True:
        from .spellbook_bracket import SecondOpinion
        spellbook = SecondOpinion()
    findings: list[dict] = []
    missing_dirs: list[str] = []
    global_unchecked: list[str] = []
    hidden = [0]

    def _wanted(deck_dir: Path) -> list[Path]:
        # By NAME, not by Path: WindowsPath compares case-folded, which put
        # "[USER] ..." ahead of "Hakbal ..." on Windows and after it on
        # Linux, so the same folder printed in two orders.
        paths = sorted(list_deck_files(deck_dir), key=lambda p: p.name)
        if not mine:
            return paths
        keep = [p for p in paths if is_owner_deck(p.name)]
        hidden[0] += len(paths) - len(keep)
        return keep

    def _run() -> None:
        todo: list[Path] = []
        for deck_dir in deck_dirs:
            deck_dir = Path(deck_dir)
            if not deck_dir.is_dir():
                missing_dirs.append(str(deck_dir))
                continue
            todo.extend(_wanted(deck_dir))
        if spellbook is not None and getattr(spellbook, "total", 0) is None:
            spellbook.total = len(todo)  # for the progress line of a long run
        for path in todo:
            findings.append(audit_deck(path, online=online, spellbook=spellbook))

    if online:
        _run()
    else:
        with offline_game_changers() as bundled:
            if bundled:
                global_unchecked.append(
                    "Game Changers: no trusted local cache - the bundled "
                    "list was used (to refresh it, with internet:  "
                    + _refresh_command() + ")"
                )
            _run()
    tagged = [f for f in findings if f["declared"] is not None]
    contradicted = [f for f in findings if f["contradicted"]]
    return {
        "rules_as_of": _rules.RULES_AS_OF,
        "online": online,
        "mine": mine,
        "hidden_not_mine": hidden[0],
        "deck_dirs": [str(d) for d in deck_dirs],
        "missing_dirs": missing_dirs,
        "decks_scanned": len(findings),
        "decks_tagged": len(tagged),
        "untagged": sum(1 for f in findings if f["state"] == "untagged"),
        "unreadable": sum(1 for f in findings if f["state"] == "unreadable"),
        "contradicted": contradicted,
        # Decks a rule check failed on (the combo detector or the estimator
        # raised) and that nothing else floors above their tag, tagged or
        # not. Never counted as fitting their tag.
        "not_checked": [f for f in findings
                        if f.get("errors") and not f["contradicted"]],
        # Decks that fit their tag but hold a named combo pair whose
        # required extra piece is missing: shown so the owner sees why the
        # pair did not count (2026-12-22).
        "ok_with_combos_not_counted": [
            f for f in tagged if not f["contradicted"] and f.get("combos_not_counted")
        ],
        # 2026-12-26: decks holding a banned card, tagged or not. Apart
        # from ``contradicted`` on purpose: a ban is not a bracket rule.
        "with_banned_cards": [f for f in findings if f.get("banned")],
        "ban_list_as_of": next((f["ban_check"]["as_of"] for f in findings
                                if f.get("ban_check")), None),
        # Heuristic disagreement only (the weighted estimate differs but
        # no rule is broken): counted, never listed as a contradiction.
        "estimate_differs_only": sum(
            1 for f in tagged
            if not f["contradicted"]
            and f["mismatch_level"] in ("check", "mismatch")
        ),
        "insufficient_signal": sum(
            1 for f in tagged if f["mismatch_level"] == "low_signal"
        ),
        "unchecked": global_unchecked,
        "decks_with_unchecked": sum(1 for f in findings if f["unchecked"]),
        "spellbook": _spellbook_summary(findings) if spellbook else None,
        # 2026-12-26: where the build shape comparison numbers come from
        # (each finding carries its own ``build_shape``).
        "build_shape_source": _build_shape_source(),
        # 2026-12-27: decks whose list looks padded with basics (file
        # names; each finding's ``build_shape.basic_padding`` has the detail).
        "possible_basic_padding": [
            f["deck"] for f in findings
            if ((f.get("build_shape") or {}).get("basic_padding") or {}).get("flagged")],
        "findings": findings,
    }


def _build_shape_source() -> str:
    from .build_shape import COMPARISON_SOURCE
    return COMPARISON_SOURCE


def _spellbook_summary(findings: list[dict]) -> dict:
    """Counts for the second-opinion section. ``label`` is the owner's
    caveat (``brackets.spellbook.status`` in swap_process.yaml)."""
    from .spellbook_bracket import lag_label, tag_to_bracket
    asked = [f["spellbook"] for f in findings if f.get("spellbook")]
    _map, status, problem = tag_to_bracket()
    return {
        "label": lag_label(status, _rules.RULES_AS_OF),
        "source": "Commander Spellbook, https://commanderspellbook.com",
        "problem": problem,
        "checked": sum(1 for s in asked if s["state"] == "checked"),
        "from_cache": sum(1 for s in asked if s.get("from_cache")),
        "disagree": sum(1 for s in asked if s.get("agrees") is False),
        "agree": sum(1 for s in asked if s.get("agrees") is True),
        "not_checked": sum(1 for s in asked if s["state"] == "not_checked"),
        "not_understood": sum(1 for s in asked if s["state"] == "not_understood"),
        "rate_limited": any(s.get("rate_limited") for s in asked),
    }


def _spellbook_lines(report: dict) -> list[str]:
    """The second-opinion section. Plain ASCII punctuation only (the
    owner's style rule); every line goes through ``swap_process.plain``."""
    from .swap_process import plain
    summary = report["spellbook"]
    lines = [
        "",
        f"  Spellbook second opinion ({summary['label']})",
        "    Commander Spellbook's own bracket estimate, mapped to a bracket "
        "by swap_process.yaml.",
        "    A flag to look at only: it changes no floor, verdict or tag above.",
    ]
    if summary["problem"]:
        lines.append(f"    WARNING: {summary['problem']}")
    for f in report["findings"]:
        second = f.get("spellbook")
        if not second:
            continue
        lines.append(f"  {f['deck']}")
        for i, line in enumerate(second["lines"]):
            lines.append(("    " if i == 0 else "      - ") + line)
    lines.append(
        f"  Spellbook: {summary['checked']} checked "
        f"({summary['from_cache']} from the local cache), "
        f"{summary['agree']} agree, {summary['disagree']} disagree, "
        f"{summary['not_checked']} not checked, "
        f"{summary['not_understood']} not understood")
    if summary["rate_limited"]:
        lines.append("  Spellbook: rate limited (HTTP 429). Decks already "
                     "answered are cached; run again in a few minutes for the rest.")
    return [plain(line) for line in lines]


def _banned_lines(report: dict) -> list[str]:
    """The banned-card section. Plain ASCII punctuation (the owner's
    style rule); every line goes through ``swap_process.plain``."""
    from .swap_process import plain
    decks = report.get("with_banned_cards") or []
    as_of = report.get("ban_list_as_of")
    notes = sorted({n for f in report.get("findings") or []
                    for n in (f.get("ban_check") or {}).get("notes") or []})
    if not decks and not notes:
        return []
    lines = [""]
    if decks:
        lines.append(
            "  Banned in Commander (not legal at any bracket; the bracket "
            "floor is worked out as if the card were allowed"
            + (f"; ban list as of {as_of}" if as_of else "") + "):")
    for f in decks:
        lines.append(f"  {f['deck']}")
        lines.extend(f"      - {b['card']} ({b['source']})"
                     for b in f["ban_check"]["banned"])
    lines.extend(f"  ban check: {n}" for n in notes)
    return [plain(line) for line in lines]


def format_text(report: dict, *, step10: bool = False,
                shape_all: bool = False) -> str:
    """The report as text. ``step10`` prints every step-10 row under a
    listed deck; by default only the rows that add something to the
    reasons above them (:func:`step10_adds_something`). ``shape_all``
    prints the build shape lines of every deck, not only the listed ones."""
    step10_hidden = 0
    lines = [
        f"Bracket audit - decks whose [B<n>] tag the rules of "
        f"{report['rules_as_of']} contradict",
        f"  mode: {'online' if report['online'] else 'offline (local caches only)'}"
        f"   read-only: nothing is written, renamed or retagged",
        f"  scanned: {report['decks_scanned']} deck(s), "
        f"{report['decks_tagged']} tagged, {report['untagged']} untagged, "
        f"{report['unreadable']} unreadable",
    ]
    if report.get("mine"):
        lines.append(
            f"  --mine: only decks whose file name starts [USER] (generated "
            f"__tier3_ variants left out); {report.get('hidden_not_mine', 0)} "
            f"other deck(s) hidden")
    for d in report["missing_dirs"]:
        lines.append(f"  WARNING: deck directory not found: {d}")
    lines.append("")
    hits = report["contradicted"]
    failed = report.get("not_checked") or []
    if not hits and failed:
        lines.append(
            f"  No deck that could be checked breaks its declared bracket's "
            f"rules; {len(failed)} deck(s) were NOT checked (listed below).")
    elif not hits:
        lines.append("  No tagged deck breaks its declared bracket's rules.")
    for f in hits:
        lines.append(
            f"  {f['deck']}\n"
            f"    declares B{f['declared']}, rules floor B{f['floor']}; "
            f"{f['estimate_note']}"
        )
        lines.extend(f"      - {r}" for r in f["reasons"])
        lines.extend(f"      (not checked: {u})" for u in f["unchecked"])
        lines.extend(f"      (not counted: {c})" for c in f.get("combos_not_counted") or [])
        lines.extend(f"      (not counted: {c})" for c in f.get("not_counted") or [])
        seen_lines: set[str] = set()
        for r in f.get("combo_check") or []:
            if r["bracket_floor"] <= 1 or r["line"] in seen_lines:
                continue
            seen_lines.add(r["line"])
            if step10 or step10_adds_something(r, f["reasons"]):
                lines.append(f"      step 10: {r['line']}")
            else:
                step10_hidden += 1
    if failed:
        lines += ["", "  Not checked (a rule check failed; these decks are not "
                      "confirmed to fit their tag):"]
        for f in failed:
            lines.append(f"  {f['deck']}")
            lines.extend(f"      - {e}" for e in f["errors"])
    lines += _banned_lines(report)
    flagged = [f for f in report["findings"] if f.get("rule_zero_flags")]
    if flagged:
        lines += ["", "  Rule zero flags (swap process step 10: gray_area cases, and combos "
                      "that need a third card and so set no two-card floor):"]
        for f in flagged:
            lines.append(f"  {f['deck']}")
            lines.extend(f"      - {line}" for line in f["rule_zero_flags"])
    spared = [f for f in report.get("ok_with_combos_not_counted") or []]
    if spared:
        lines += ["", "  Combos not counted because the deck lacks a piece they need:"]
        for f in spared:
            lines.append(f"  {f['deck']}")
            lines.extend(f"      - {c}" for c in f["combos_not_counted"])
    lines += [
        "",
        f"  listed: {len(hits)}   not checked: {len(failed)}   "
        f"estimate differs but no rule broken "
        f"(not listed): {report['estimate_differs_only']}   "
        f"insufficient signal: {report['insufficient_signal']}   "
        f"with a banned card: {len(report.get('with_banned_cards') or [])}",
    ]
    if step10_hidden:
        lines.append(
            f"  step 10: {step10_hidden} line(s) that only repeat a reason "
            f"above are not shown; --step10 prints them")
    for u in report["unchecked"]:
        lines.append(f"  not checked: {u}")
    if report["decks_with_unchecked"]:
        lines.append(
            f"  not checked: {report['decks_with_unchecked']} deck(s) had "
            f"cards missing from the local caches (curve / salt signals "
            f"only - the rule floors above are name-based and complete); "
            f"--json lists them per deck"
        )
    lines += _build_shape_lines(report, every=shape_all)
    if report.get("spellbook"):
        lines += _spellbook_lines(report)
    return "\n".join(_plain(line) for line in lines)


def main(argv: Optional[list[str]] = None) -> int:
    from .pool_curator import DECK_DIR

    ap = argparse.ArgumentParser(
        prog="commander-bracket-audit",
        description="List decks whose declared [B<n>] tag the Commander "
                    "bracket rules of 2026-12-14 contradict (read-only).",
    )
    ap.add_argument("--deck-dir", action="append", default=None,
                    help=f"directory of .dck files; repeatable "
                         f"(default: {DECK_DIR})")
    ap.add_argument("--json", action="store_true",
                    help="emit the full report as JSON")
    ap.add_argument("--online", action="store_true",
                    help="allow network lookups (default: offline, local "
                         "caches only)")
    ap.add_argument("--spellbook", action="store_true",
                    help="second opinion: also ask Commander Spellbook's "
                         "bracket estimator about each deck and show where "
                         "it disagrees (network; one request per deck, "
                         "about 3 s apart, a rate limit is waited out, "
                         "progress on stderr, answers cached under "
                         "data/spellbook_bracket/). Unofficial and may lag "
                         "the 2026-12-14 rules; changes no verdict")
    ap.add_argument("--spellbook-refresh", action="store_true",
                    help="with --spellbook: ignore cached answers and ask again")
    ap.add_argument("--mine", action="store_true",
                    help="only the owner's decks: file names starting [USER], "
                         "without the generated __tier3_ variants; the summary "
                         "says how many other decks were hidden")
    ap.add_argument("--step10", action="store_true",
                    help="print every swap-process step-10 line under a listed "
                         "deck (default: only the lines that add something to "
                         "the reasons above them)")
    ap.add_argument("--shape", action="store_true",
                    help="print the four report-only build shape lines (lands, "
                         "draw with looting counted out, mana value 6 or more, "
                         "win routes) for every deck scanned, not only the decks "
                         "the report lists. They block nothing and change no "
                         "verdict")
    args = ap.parse_args(argv)
    dirs = [Path(d) for d in (args.deck_dir or [DECK_DIR])]
    spellbook = None
    if args.spellbook or args.spellbook_refresh:
        from .spellbook_bracket import SecondOpinion
        spellbook = SecondOpinion(use_cache=not args.spellbook_refresh)
    report = audit_dir(dirs, online=args.online, spellbook=spellbook, mine=args.mine)
    print(json.dumps(report, indent=2) if args.json
          else format_text(report, step10=args.step10, shape_all=args.shape))
    if report["missing_dirs"] and not report["decks_scanned"]:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
