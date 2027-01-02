"""Explainable Commander-bracket estimator (ManaFoundry parity).

Estimates a deck's WotC Commander bracket (1-5) from its list alone and
surfaces estimated-vs-declared so mislabeled decks get flagged before
they poison sim pools or mislead the dashboard.

WHERE THE RULES COME FROM — this module deliberately invents nothing.
Every hard bound and weighted signal cites an existing encoding of the
official bracket rules already in this repo. As of 2026-12-19 the
rules are WotC's Commander Brackets Beta Update of 2026-12-14 (it
superseded the 2025-10-21 reading this module used before):

  * ``bracket_rules`` — THE table (2026-12-14): B1/B2 allow ZERO Game
    Changers; B3 a MAX of 3 and NONE from Permanent Fast Mana; B4 a
    max of 6, at most 3 Permanent Fast Mana; B5 no restrictions.
    Two-card combos and multiple extra turns need B4; mass land
    denial needs B5. ``prompts/moxfield_audit_v3.md`` transcribes it.
  * The same prompt's "Auto-Bracket Bumper Heuristic" reference data —
    its LAND DESTRUCTION/MLD and EXTRA TURNS lists seeded the two card
    classes; since 2026-12-26 both are derived from oracle text by
    ``bracket_card_rules`` (see the comment above ``card_classes``). NOTE the prompt's "stacking 4+
    tutors auto-bumps" rule transcribed a pre-Oct-2025 beta
    restriction that the 2025-10-21 update REPEALED — tutor caps left
    the official bracket rules entirely; the Game Changers list is
    what carries the efficient tutors now. Tutor density therefore
    survives here only as a clearly-labeled power-level HEURISTIC
    (weighted signal), never a rule citation — see DEFAULT_WEIGHTS.
  * ``game_changers.py`` — the official Game Changers list
    (``load_game_changers``), dynamic-fetch + offline fallback.
  * ``combo_detection.py`` — ``combo_bracket_floor``: a game-ending
    two-card combo floors at B4 whatever its speed (the 2026-12-14
    update dropped "before turn six"); a 3+-card game-ending combo
    floors at B3 (repo heuristic). This module defers to that
    per-combo floor verbatim. See the combo floor comment in
    ``_estimate_bracket_inner``.
  * ``deck_dashboard._power_bracket`` — the pre-existing nudge
    heuristic whose curve bands (<=2.6 tight / >3.4 high) and
    combo/stax archetype nudges the weighted signals mirror.
  * ``web/deck_insights._SALT_WARN_THRESHOLD`` (1.5) — the salt
    cut-off reused for the salt signal (redefined locally because a
    core module must not import from the web layer).

DESIGN — hard bounds first, weighted signals inside them:

  1. HARD FLOORS. Rule violations that make a lower bracket
     impossible BY DEFINITION set a floor. Nothing sets a hard
     ceiling: a precon-level list with one Game Changer is still a
     B3 deck by rule, so the floor is the only bound.
  2. WEIGHTED SIGNALS. Inside the bounds, a score starting at the
     B2 precon-level baseline accumulates per-signal contributions
     (weights live in ``DEFAULT_WEIGHTS``, one documented dict).
     The rounded score, clamped to ``[floor, 5]``, is the estimate.

Everything is OFFLINE-SAFE: card lists are name-based (the extra-turn
and mass-land-denial classes also read the local oracle snapshot of a
card the bundled list does not hold, cache-only), the
GC list degrades to its bundled fallback, salt comes from the EDHREC
disk cache only (never fetched here), and the whole estimator is
wrapped so it NEVER raises on weird decks (empty, no commander,
all-lands, binary garbage) — it degrades to a low-confidence B2 guess.

MODULE PLACEMENT — this is a core-layer module (sibling of
``combo_detection`` / ``game_changers``), NOT part of
``web/deck_insights``: pool_curator and meta_test are non-web callers,
and importing the web package from them would invert the repo's
layering (web imports core, never the reverse).

Public API:

    from commander_builder.bracket_estimator import (
        derive_signals, estimate_bracket, mismatch_warning,
    )

    avg_cmc, archetype = derive_signals(deck_text, deck_path)
    result = estimate_bracket(deck_text, declared=3,
                              avg_cmc=avg_cmc, archetype=archetype)
    # -> {"estimate": 3, "floor": 3, "confidence": "high",
    #     "reasons": [...], "signals": {...}, "declared": 3,
    #     "mismatch": False, "mismatch_level": None}
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Optional

from . import bracket_rules as _rules
from .card_text import card_type_line
from .collection import match_key

# Resolves a card name to its Scryfall dict (or None when unknown). The
# injectable seam every derivation here routes through, so callers with an
# existing cached lookup reuse it and tests stay offline.
CardLookup = Callable[[str], Optional[dict]]

# ---------------------------------------------------------------------------
# Rule data — name-based card lists, each citing its repo source
# ---------------------------------------------------------------------------

# Mass land denial and extra-turn cards (2026-12-26). Both classes are
# DERIVED from oracle text by ``bracket_card_rules`` (named shapes, each
# tied to WotC's own wording), not kept by hand. Until this date they
# were two hand-typed lists seeded from prompts/moxfield_audit_v3.md
# (16 land-denial and 13 extra-turn names); measured against Commander
# Spellbook's replies on fourteen real decks those lists found 0 of 12
# land-denial cards and 2 of 5 extra-turn cards.
#
# Two sources, same rule:
#   * ``data/bracket_card_lists.json``: the rule's output over a captured
#     Scryfall pool (every extra-turn card, Scryfall's whole
#     mass-land-denial tag, and broad land-text searches), so a machine
#     with no oracle cache gives the same answer;
#   * the local oracle snapshot of any deck card NOT in that file, read
#     cache-only and run through the same rule (a card printed after the
#     capture). See :func:`card_classes`.
#
# BRACKET READING (2026-12-14 rules). Mass land denial is barred in
# Brackets 1-4, so any counted card is a hard B5 floor. B1-B3 expect
# "0 - 1 intentional extra turns" with "no more than one extra-turn card
# per deck" as WotC's own heuristic; B4+ allow them. The floors live in
# ``_estimate_bracket_inner``.
_CARD_LISTS_PATH = Path(__file__).parent / "data" / "bracket_card_lists.json"
#: Shapes that are shown but floor nothing (see bracket_card_rules).
_NOT_COUNTED_SHAPES = frozenset({
    "extra_turn_ultimate", "extra_turn_opponent", "land_denial_ultimate",
})


def _load_card_lists() -> dict[str, dict[str, str]]:
    """``{"extra_turn": {name: shape}, "mass_land_denial": {...}}`` from
    the bundled file; empty maps when it cannot be read (the estimator
    must not raise, and the snapshot path below still works)."""
    try:
        data = json.loads(_CARD_LISTS_PATH.read_text(encoding="utf-8"))
        return {key: {str(k).lower(): str(v) for k, v in (data.get(key) or {}).items()}
                for key in ("extra_turn", "mass_land_denial")}
    except (OSError, ValueError, AttributeError):
        return {"extra_turn": {}, "mass_land_denial": {}}


_CARD_LISTS = _load_card_lists()
#: Counted names only. Kept under their old names because
#: ``card_score`` and ``scripts/refresh_card_lists.py`` read them.
_MLD_CARDS = frozenset(
    n for n, shape in _CARD_LISTS["mass_land_denial"].items()
    if shape not in _NOT_COUNTED_SHAPES)
_EXTRA_TURN_CARDS = frozenset(
    n for n, shape in _CARD_LISTS["extra_turn"].items()
    if shape not in _NOT_COUNTED_SHAPES)

# (snapshot path, mtime) -> {"extra_turn": shape|None, "mass_land_denial": ...}
_SNAPSHOT_VERDICTS: dict[tuple[str, int], dict[str, Optional[str]]] = {}


def _snapshot_shapes(name: str) -> dict[str, Optional[str]]:
    """Both rules applied to the local oracle snapshot of ``name``.
    Cache-only (never fetches); an absent or unreadable snapshot reads as
    "no verdict". Memoised per file and mtime, because the estimator
    runs once per deck inside pool and steering loops."""
    empty: dict[str, Optional[str]] = {"extra_turn": None, "mass_land_denial": None}
    try:
        from .scryfall_client import _cache_path
        path = _cache_path(name)
        key = (str(path), path.stat().st_mtime_ns)
    except Exception:  # noqa: BLE001 - no snapshot, or no cache dir at all
        return empty
    hit = _SNAPSHOT_VERDICTS.get(key)
    if hit is not None:
        return hit
    try:
        from .bracket_card_rules import extra_turn, mass_land_denial
        card = json.loads(path.read_text(encoding="utf-8"))
        turn, land = extra_turn(card), mass_land_denial(card)
        out = {"extra_turn": turn.shape if turn else None,
               "mass_land_denial": land.shape if land else None}
    except Exception:  # noqa: BLE001 - estimator must not raise
        out = empty
    if len(_SNAPSHOT_VERDICTS) > 50_000:
        _SNAPSHOT_VERDICTS.clear()
    _SNAPSHOT_VERDICTS[key] = out
    return out


def card_classes(names_lc, lookup: Optional[CardLookup] = None) -> dict:
    """Which of ``names_lc`` are extra-turn or mass-land-denial cards.

    Returns ``{"extra_turn": {name: shape}, "mass_land_denial": {name:
    shape}}`` holding every card a rule has a verdict on; the shape says
    whether it counts (``bracket_card_rules.SHAPES``). A name in the
    bundled list is answered from it; any other name is read from
    ``lookup`` when one is given, else from the local oracle snapshot.
    Offline and never raises.
    """
    out: dict[str, dict[str, str]] = {"extra_turn": {}, "mass_land_denial": {}}
    for name in names_lc:
        key = str(name).split(" // ")[0].strip().lower()
        shapes: Optional[dict] = None
        for cls in out:
            shape = _CARD_LISTS[cls].get(key)
            if shape is None and key not in _CARD_LISTS["extra_turn"] \
                    and key not in _CARD_LISTS["mass_land_denial"]:
                if shapes is None:
                    shapes = _lookup_shapes(name, lookup) if lookup else _snapshot_shapes(name)
                shape = shapes.get(cls)
            if shape:
                out[cls][str(name)] = shape
    return out


def _lookup_shapes(name: str, lookup: CardLookup) -> dict[str, Optional[str]]:
    try:
        from .bracket_card_rules import extra_turn, mass_land_denial
        card = lookup(name)
        turn, land = extra_turn(card), mass_land_denial(card)
        return {"extra_turn": turn.shape if turn else None,
                "mass_land_denial": land.shape if land else None}
    except Exception:  # noqa: BLE001 - estimator must not raise
        return {"extra_turn": None, "mass_land_denial": None}


# Recursion / copy pieces that turn a "low quantity" of extra-turn
# spells into a CHAIN: rebuy the spell from the graveyard or copy it
# on the stack. Curated (oracle text can't cleanly separate "returns
# instants/sorceries" recursion aimed at time magic from generic value
# recursion — human judgment stays in the loop, same stance as the
# tutor list).
#
# SPLIT BY REPEATABILITY (round-2 bracket-floor correctness pass;
# written against the 2025-10-21 "CHAINED OR LOOPED" wording — the
# 2026-12-14 use of the split is in the last paragraph). A chain/loop needs an engine that rebuys or copies turn
# spells REPEATEDLY — a ONE-SHOT rebuy (Eternal Witness returning one
# Time Warp, Fork copying one) yields exactly one additional turn and
# then is spent: that is "low quantities plus value", not a chain, and
# hard-flooring it at B4 slammed ordinary B3 lists. The one axis that
# separates the buckets is: after the enabler does its thing once, can
# it do it again without outside help?
#
#   * REPEATABLE (hard B4 floor next to any extra-turn card): the enabler
#     survives its own use or rebuys spells en masse — buyback returns
#     the copy engine to hand every cast (Reiterate); a permanent
#     copies every turn spell you cast, forever (Mirari); a mass rebuy
#     hands the whole graveyard back (Timetwister, Underworld Breach,
#     Past in Flames).
#   * ONE-SHOT (weighted signal, never a floor by itself): single rebuys and
#     single copies — Eternal Witness / Regrowth / Mystic Retrieval
#     (one card back, once), Snapcaster Mage / Torrential Gearhulk
#     (one flashback / one free cast), Twincast / Fork (one copy),
#     Narset's Reversal (copies AND rebounds the turn spell, but
#     spends ITSELF — the loop dies without a second Reversal),
#     Dualcaster Mage (one ETB copy), and the bare ETB-recursion
#     creatures Archaeomancer / Mnemonic Wall / Scholar of the Ages:
#     repeating those requires a blink engine, which is out of static
#     name-list reach, so the bare creatures stay one-shot.
#
# Used by the extra-turn floor below. 2026-12-19: under the 2026-12-14
# rules 2+ extra-turn cards floor at B4 on their own, so this split now
# decides the ONE-card case: one extra-turn card plus a REPEATABLE
# engine is a plan to take it again (hard B4 floor); one card with only
# one-shot rebuys stays a weighted nudge
# (see DEFAULT_WEIGHTS["extra_turn_oneshot_rebuy"]).
_EXTRA_TURN_REPEATABLE_ENABLERS = frozenset(c.lower() for c in (
    # Buyback / permanent copy engines
    "Reiterate", "Mirari",
    # Mass rebuy
    "Timetwister", "Underworld Breach", "Past in Flames",
))

_EXTRA_TURN_ONESHOT_REBUYS = frozenset(c.lower() for c in (
    # Single graveyard rebuy
    "Archaeomancer", "Mnemonic Wall", "Scholar of the Ages",
    "Eternal Witness", "Regrowth", "Mystic Retrieval",
    "Snapcaster Mage", "Torrential Gearhulk",
    # 2026-12-26, moved here from the repeatable list after the owner's
    # first real audit ("1 extra-turn card (Notorious Throng) with a
    # repeatable recursion engine (Mystic Sanctuary)" floored a deck at
    # B4). Its text is one enters trigger: "When this land enters
    # untapped, you may put target instant or sorcery card from your
    # graveyard on top of your library." One card back, once, the same as
    # Archaeomancer; doing it again needs a way to replay the land, which
    # a name list cannot see. WotC's wording is "a single Time Warp in
    # your deck that contains A LOT OF WAYS to recur instants and
    # sorceries": one land is not that.
    "Mystic Sanctuary",
    # Single stack copy
    "Narset's Reversal", "Twincast", "Fork", "Dualcaster Mage",
))

# Tutors, for the density signal. HEURISTIC ONLY as of the 2025-10-21
# rules update: WotC removed tutor restrictions from the brackets (the
# audit prompt's "stacking 4+ tutors auto-bumps" rule transcribed the
# repealed beta text), and the Game Changers list is the official
# carrier of the efficient tutors now. Tutor density is still a real
# consistency/power signal, so the list stays — as a weighted
# heuristic, never a rule citation. Kept CURATED by hand: oracle text
# can't cleanly separate tutors from fetches/ramp, so no snapshot
# refresh path exists for this list. Sources:
#   * the Game-Changer tutors from game_changers._FALLBACK (Demonic /
#     Vampiric / Mystical / Worldly / Enlightened Tutor, Imperial Seal,
#     Gamble) — they also count in the GC signal, which is correct:
#     they carry both kinds of bracket pressure;
#   * the prompt's "TUTORS (mass)" list (Diabolic Intent, Grim Tutor,
#     Personal Tutor, Sylvan Tutor);
#   * a handful of ubiquitous non-GC tutors so a tutor-dense deck
#     that avoids the GC list still reads as tutor-dense. Name-based
#     (not oracle-text ``classify_role``) so the count is deterministic
#     offline — staples.classify_role needs a Scryfall lookup per card.
_TUTOR_CARDS = frozenset(c.lower() for c in (
    # Game-Changer tutors (game_changers.py fallback list)
    "Demonic Tutor", "Vampiric Tutor", "Imperial Seal",
    "Mystical Tutor", "Worldly Tutor", "Enlightened Tutor", "Gamble",
    # prompt "TUTORS (mass)" auto-bumper list
    "Diabolic Intent", "Grim Tutor", "Personal Tutor", "Sylvan Tutor",
    # Common non-GC tutors (widely-played, name-stable)
    "Diabolic Tutor", "Green Sun's Zenith", "Chord of Calling",
    "Finale of Devastation", "Eladamri's Call", "Idyllic Tutor",
    "Fabricate", "Whir of Invention", "Tinker", "Solve the Equation",
    "Steelshaper's Gift", "Open the Armory", "Fauna Shaman",
    "Sidisi, Undead Vizier", "Rune-Scarred Demon",
))

# Fast mana, for the density signal. Restricted to NON-Game-Changer
# entries: GC-listed fast mana (the Permanent Fast Mana category — see
# game_changers._FALLBACK_BY_CATEGORY) is already counted by the GC
# signal, and counting it twice would double-charge one card. Mox Opal
# and Mox Amber left this list on 2026-12-19 for exactly that reason
# (they joined the Game Changers on 2026-12-14). Mana Crypt / Jeweled
# Lotus / Dockside are Commander-BANNED (web/routes_decks._CORE_BANS)
# but old deck files still carry them — if present they are exactly the
# power signal this estimator exists to catch, so they stay listed.
_FAST_MANA_CARDS = frozenset(c.lower() for c in (
    "Mana Crypt", "Jeweled Lotus", "Lotus Petal",
    "Dark Ritual", "Cabal Ritual", "Rite of Flame",
    "Pyretic Ritual", "Desperate Ritual", "Seething Song",
    "Simian Spirit Guide", "Elvish Spirit Guide", "Culling the Weak",
))

# Salt threshold: mirrors web/deck_insights._SALT_WARN_THRESHOLD
# ("noticeable salt" on EDHREC's 0..5 color scale). Redefined here
# because core modules must not import from the web layer.
_SALT_THRESHOLD = 1.5

# How many salt-listed cards it takes before the deck "leans salty".
# Mirrors the audit prompt's stance that salt is a lower-bracket
# mismatch signal in AGGREGATE (one Rhystic Study is normal; a pile of
# top-salt picks reads as a tuned table-unfriendly list).
_SALT_COUNT_TRIGGER = 5

# ---------------------------------------------------------------------------
# Weighted-signal weights — ONE documented dict (the tuning surface)
# ---------------------------------------------------------------------------

# The score starts at 2.0 = B2 (the precon-level baseline per the
# prompt's bracket table: a stock precon is the definitional B2 deck).
# Each signal ADDS its weight x its (capped) count; the rounded sum,
# clamped to [hard floor, 5], is the estimate.
DEFAULT_WEIGHTS: dict[str, float] = {
    # Per Game Changer (capped at 5 counted). 0.4 x 3 GCs = +1.2 puts a
    # 3-GC deck at ~B3 even before the floor — consistent with the
    # prompt table (B3 = "Max 3" GCs). Mirrors the dominant role the GC
    # count plays in deck_dashboard._power_bracket.
    "game_changer": 0.4,
    # Tutor density — power-level HEURISTIC, not a rule (the official
    # "stacking 4+ tutors auto-bumps" step was repealed 2025-10-21;
    # the GC list carries efficient tutors now). The step shape is
    # kept from the old rule because it still models consistency well:
    # 4+ tutors = full signal, 2-3 = half.
    "tutors_4_plus": 1.0,
    "tutors_2_3": 0.5,
    # Per non-GC fast-mana rock/ritual (capped at 4 counted). Fast mana
    # compresses the early game the same direction a tight curve does.
    "fast_mana": 0.3,
    # Archetype nudges — same direction and spirit as
    # deck_dashboard._power_bracket ("combo decks are almost always at
    # least bracket 3"; stax pressures the table up a bracket).
    "archetype_combo": 1.0,
    "archetype_stax": 0.5,
    # Per detected game-ending combo beyond what the floor already
    # charges (capped at 2 counted) — a deck with several combo lines
    # is more committed than one accidental pairing.
    "combo_line": 0.25,
    # The ONE extra-turn card B1-B3 allow (2026-12-14: "0 - 1
    # intentional extra turns"). Two or more, or one plus a repeatable
    # engine, is a hard B4 floor instead, so this weight only ever
    # fires for a single card.
    "extra_turn_single": 0.25,
    # Per ONE-SHOT rebuy/copy piece (capped at 2 counted) alongside
    # that single extra-turn card. One-shot rebuys (Eternal Witness,
    # Fork, ...) are the same generic value they are for any spell, so
    # they are a power nudge — same magnitude per card as
    # extra_turn_single — never a floor. WHY it fires at ONE card now
    # (it used to need 2+): since 2026-12-14 a deck "where you plan to
    # recur" its extra-turn card is the stated concern, and 2+ cards
    # no longer reach the weighted signals at all.
    "extra_turn_oneshot_rebuy": 0.25,
    # Curve bands from _power_bracket: <=2.6 avg CMC reads "tuned low
    # curve"; >=3.8 reads "casual battlecruiser" and pulls DOWN.
    "curve_tight": 0.5,
    "curve_high": -0.5,
    # Salt pile (>= _SALT_COUNT_TRIGGER cards over threshold, from the
    # OFFLINE EDHREC cache only).
    "salty_pile": 0.5,
}

# Mismatch policy (documented choice): |estimate - declared| >= 1 flags
# a soft "check" (brackets are fuzzy; one step of disagreement is
# normal heuristic noise), >= 2 flags a hard "mismatch" (two steps
# means the deck is playing a different game than its label — the
# pool-poisoning case pool_curator/meta_test warn about). The boolean
# ``mismatch`` field is True only at the hard >= 2 level.
#
# CONFIDENCE GATE: both levels require the estimate to be better than
# "low" confidence. A low-confidence estimate means NOTHING fired — the
# deck hit none of the name lists and no context signal (avg_cmc /
# archetype / salt cache) was available — so the "estimate" is just the
# untouched B2 baseline. That is evidence of signal starvation, not of
# mislabeling: a genuinely casual list and an un-classifiable powerful
# list look identical to it. Such estimates report the distinct
# "low_signal" level instead (mismatch stays False) so consumers can
# say "insufficient signal" rather than accuse the declared tag.
_MISMATCH_HARD_DIFF = 2


# ---------------------------------------------------------------------------
# Signal collection helpers (each fails soft — see estimate_bracket)
# ---------------------------------------------------------------------------

def _deck_card_names(deck_text: str) -> list[str]:
    """Lowercase card names from [Commander] + [Main] (dedup'd, order
    kept). Reuses deck_library_analyzer.iter_deck_cards — the same
    parser combo_detection trusts — so section/edition-tail handling
    stays single-sourced."""
    from .deck_library_analyzer import iter_deck_cards
    seen: set[str] = set()
    out: list[str] = []
    for _qty, name in iter_deck_cards(deck_text or ""):
        low = name.lower()
        if low not in seen:
            seen.add(low)
            out.append(low)
    return out


def _count_game_changers(names_lc: set[str]) -> tuple[int, list[str]]:
    """Count Game Changers in the deck, minus universal staples.

    Mirrors deck_dashboard._count_game_changers exactly: the GC list
    comes from game_changers.load_game_changers (bundled fallback on
    any failure) and UNIVERSAL_STAPLES_LC entries (Sol Ring, Arcane
    Signet, ...) are excluded because they're baseline ramp in
    essentially every deck, not "this deck is powered up" signal.
    """
    try:
        from .game_changers import load_game_changers
        gc_set = load_game_changers()
    except Exception:  # noqa: BLE001 — estimator must not raise
        return 0, []
    try:
        from .staples import UNIVERSAL_STAPLES_LC
        staples_lc = set(UNIVERSAL_STAPLES_LC)
    except Exception:  # noqa: BLE001
        staples_lc = set()
    # 2026-12-26: a deck file may spell a double-faced card in full
    # ("Tergrid, God of Fright // Tergrid's Lantern"); the Game Changers
    # list holds the front face. Without this the card was not counted
    # (Commander Spellbook flagged it in a real list; the tool did not).
    # 2026-12-31: compared by ``collection.match_key`` (front face,
    # apostrophes, accents), so a hand-typed "Jeska\u2019s Will" counts.
    have = {match_key(n) for n in names_lc}
    staples_keys = {match_key(n) for n in staples_lc}
    hits = sorted(
        g for g in gc_set
        if match_key(g) in have and match_key(g) not in staples_keys
    )
    return len(hits), hits


def _detect_game_ending_combos(deck_text: str) -> list[dict]:
    """:func:`_game_ending_combos_checked` without the error: ``[]`` when
    the detector failed. Use the checked form wherever "no combos" and
    "could not look" must not read the same."""
    return _game_ending_combos_checked(deck_text)[0]


def _game_ending_combos_checked(deck_text: str) -> tuple[list[dict], Optional[str]]:
    """``(combos, error)``. ``error`` is None when the detector ran, else
    ``"<ExceptionType>: <message>"`` with an empty list: the deck's combos
    are NOT known, which is not the same as the deck having none.

    Combos present in the deck that the bracket rules care about, each
    annotated with its bracket floor: every game-ending combo (a loop or
    a win) and, since 2026-12-26, every two-card LOCK ("No two-card
    combos that create a loop, lock, or win"). A lock row carries
    ``lock_only: True``. Thin wrapper over combo_detection (offline:
    cached data/combos.json or the shipped top 1,500), which already
    leaves out a pair whose required extra piece the deck lacks."""
    try:
        from .combo_detection import (
            combo_bracket_floor, detect_combos_in_deck, is_game_ending,
        )
        out = []
        for c in detect_combos_in_deck(deck_text):
            floor = combo_bracket_floor(c)
            if is_game_ending(c):
                out.append({**c, "bracket_floor": floor})
            elif floor > 1:
                out.append({**c, "bracket_floor": floor, "lock_only": True})
        return out, None
    except Exception as exc:  # noqa: BLE001 — estimator must not raise
        return [], f"{type(exc).__name__}: {exc}"


def _offline_salt_count(names_lc: set[str]) -> Optional[int]:
    """Count deck cards at/above the salt threshold using ONLY the
    EDHREC disk cache (.cache/edhrec_salt/top-salt.json — the file
    edhrec_client.fetch_salt_list persists). Never fetches: this runs
    inside pool_curator loops over dozens of decks, where a per-deck
    network timeout would be unacceptable. Returns None when the cache
    is absent/unreadable so the signal reads "unavailable", not 0.
    """
    try:
        from .edhrec_client import CACHE_DIR
        cache_path = CACHE_DIR.parent / "edhrec_salt" / "top-salt.json"
        if not cache_path.exists():
            return None
        salt_map = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(salt_map, dict) or not salt_map:
            return None
        return sum(
            1 for n in names_lc
            if float(salt_map.get(n, 0) or 0) >= _SALT_THRESHOLD
        )
    except Exception:  # noqa: BLE001 — estimator must not raise
        return None


# ---------------------------------------------------------------------------
# Context derivation — the shared entry point for callers WITHOUT context
# ---------------------------------------------------------------------------

def derive_signals(
    deck_text: str,
    deck_path: Optional[Path] = None,
    lookup: Optional[CardLookup] = None,
) -> tuple[Optional[float], Optional[str]]:
    """Derive ``(avg_cmc, archetype)`` for a deck — the two context signals
    :func:`estimate_bracket` cannot compute for itself.

    WHY THIS EXISTS: ``estimate_bracket`` takes ``avg_cmc`` / ``archetype``
    as OPTIONAL pre-computed context because deriving them costs a Scryfall
    lookup per card, which the estimator's offline/never-blocks contract
    forbids it from doing implicitly. The consequence was that only the
    dashboard — which happens to compute both for its own stat tiles — ever
    passed them; ``commander-advise`` and ``commander-build``'s bracket
    STEERING LOOP passed nothing, so ``curve_tight`` (+0.5),
    ``curve_high`` (-0.5), ``archetype_combo`` (+1.0) and
    ``archetype_stax`` (+0.5) could never fire in the very code path whose
    job is to steer a deck to a target bracket. Up to 1.5 points of signal
    silently missing is a whole bracket. This helper is the one place that
    derivation lives so all three call sites get identical treatment.

    ``deck_path`` is optional. When given, archetype comes from the repo's
    canonical ``archetype.classify`` (filename hint first — a deck the user
    named "Storm Combo" is telling us the strategy outright). When absent —
    the steering loop scores rendered text that has no file yet — we fall
    back to the same module's card-NAME content scan.

    ``lookup`` resolves a card name to its Scryfall dict (needs ``cmc`` and
    ``type_line``); defaults to ``scryfall_client.lookup_card`` for parity
    with the dashboard's own avg-CMC computation, and is injectable both for
    tests and so callers that already have a cached/instrumented lookup
    (deck_builder does) reuse it instead of doubling the traffic.

    FAIL-QUIET, AND NEVER FABRICATE. Either element is ``None`` when it
    could not be derived — an unreadable deck, a Scryfall outage, an
    all-lands list, an archetype scan with no winner. ``None`` means "signal
    unavailable" and leaves the corresponding weight silent. In particular
    avg_cmc is NEVER returned as ``0.0`` on failure: ``0.0`` is a real curve
    value that would look like the tightest possible deck. (The weight logic
    also guards with ``avg_cmc > 0``; this helper keeps that guard
    redundant rather than load-bearing.) This function never raises.

    HOT LOOPS: derivation is O(deck) Scryfall lookups. Callers that
    re-estimate repeatedly over near-identical lists (the steering loop)
    should derive ONCE and reuse — a handful of swapped cards moves avg CMC
    by hundredths, far less than the 2.6/3.8 band edges.
    """
    avg_cmc: Optional[float] = None
    archetype: Optional[str] = None
    try:
        avg_cmc = _derive_avg_cmc(deck_text, lookup)
    except Exception:  # noqa: BLE001 — context is a bonus, never a blocker
        avg_cmc = None
    try:
        archetype = _derive_archetype(deck_text, deck_path)
    except Exception:  # noqa: BLE001
        archetype = None
    return avg_cmc, archetype


def _derive_avg_cmc(
    deck_text: str, lookup: Optional[CardLookup] = None,
) -> Optional[float]:
    """Average mana value of the deck's NON-LAND cards, or None.

    Mirrors ``deck_dashboard``'s stat-tile computation (``round(sum/len,
    2)``, quantity-weighted, lands excluded) so the same deck produces the
    same number on both surfaces and the shared 2.6/3.8 curve bands mean the
    same thing. Cards Scryfall can't resolve are SKIPPED, not counted as 0 —
    a partial resolve yields the average of what we know, and a total
    failure yields None rather than a fabricated 0.0.
    """
    from .deck_library_analyzer import iter_deck_cards
    if lookup is None:
        from .scryfall_client import lookup_card as lookup
    cmcs: list[float] = []
    for qty, name in iter_deck_cards(deck_text or ""):
        try:
            data = lookup(name)
        except Exception:  # noqa: BLE001 — one bad card must not sink the lot
            continue
        if not data:
            continue
        # A land by its FRONT face (``staples.front_types``): "Sorcery //
        # Land" is a spell with a mana value and is counted.
        if "land" in card_type_line(data).split("//", 1)[0].lower():
            continue
        cmc = data.get("cmc")
        if cmc is None:
            continue
        try:
            cmc_val = float(cmc)
        except (TypeError, ValueError):
            continue
        cmcs.extend([cmc_val] * max(1, qty))
    if not cmcs:
        return None
    return round(sum(cmcs) / len(cmcs), 2)


def _derive_archetype(
    deck_text: str, deck_path: Optional[Path] = None,
) -> Optional[str]:
    """Archetype label for the deck, or None when unclassifiable.

    Path present -> ``archetype.classify`` (the canonical ladder: filename
    hint, then content scan, then its ``"midrange"`` default). Path absent
    or missing on disk -> the content scan alone, and NO default: a scan
    with no winner returns None ("unavailable") rather than inventing
    ``"midrange"``. Only ``combo`` / ``stax`` carry weight in the estimator,
    so a missing label costs nothing while a fabricated one would be a lie
    in the ``signals`` payload the UI renders.
    """
    if deck_path is not None:
        p = Path(deck_path)
        if p.exists():
            from .archetype import classify
            return classify(p)
    from . import dck_utils
    from .archetype import _content_scan
    winner, _score = _content_scan(dck_utils.main_card_names(deck_text or ""))
    return winner


# ---------------------------------------------------------------------------
# The estimator
# ---------------------------------------------------------------------------

def estimate_bracket(
    deck_text: str,
    declared: Optional[int] = None,
    *,
    avg_cmc: Optional[float] = None,
    archetype: Optional[str] = None,
    weights: Optional[dict[str, float]] = None,
) -> dict:
    """Estimate a deck's Commander bracket from its list.

    ``declared`` is the user's declared bracket (the ``[Bn]`` filename
    tag / dashboard query param); pass None when unknown. ``avg_cmc``
    and ``archetype`` are optional pre-computed context; the
    corresponding signals simply stay silent when absent. They are never
    recomputed HERE because that would need per-card Scryfall lookups,
    which would break this function's offline/never-blocks contract —
    callers that don't already have them should derive them once via
    :func:`derive_signals` and pass the result in.

    Returns (always — this function NEVER raises)::

        {
          "estimate": int,        # 1..5
          "floor": int,           # 1..5, the hard rule-derived bound
          "confidence": str,      # "low" | "medium" | "high"
          "reasons": [str],       # every rule/signal that fired, with
                                  # its contribution — the explainable
                                  # part of "explainable estimator"
          "signals": {..},        # raw signal values for programmatic
                                  # consumers / the UI details pane
          "declared": int|None,
          "mismatch": bool,       # |est - declared| >= 2 AND the
                                  # confidence is better than "low"
          "mismatch_level": None | "check" | "mismatch" | "low_signal",
          "errors": [str],        # empty when every rule check ran. Not
                                  # empty: ``floor`` is NOT a finding, a
                                  # check failed (the combo detector, or
                                  # the whole estimator). A caller must
                                  # say "not checked", never "ok".
        }

    ``"low_signal"`` replaces both other levels whenever the estimate
    is low-confidence (nothing fired / tiny list): the estimator has
    insufficient signal to dispute the declared bracket, so consumers
    should render "estimate unavailable/low-signal", never a mismatch
    warning.
    """
    try:
        return _estimate_bracket_inner(
            deck_text, declared,
            avg_cmc=avg_cmc, archetype=archetype,
            weights=weights,
        )
    except Exception as exc:  # noqa: BLE001 — the never-raise contract
        # Degenerate fallback: B2 precon baseline, zero confidence.
        # Reached only if the inner pipeline has a bug — every signal
        # helper already fails soft individually. ``errors`` says so:
        # floor 1 here means "nothing was checked", not "no rule fired".
        return {
            "estimate": declared if declared in (1, 2, 3, 4, 5) else 2,
            "floor": 1,
            "confidence": "low",
            "reasons": ["estimator error: defaulted to declared/baseline"],
            "signals": {},
            "declared": declared,
            "mismatch": False,
            "mismatch_level": None,
            "errors": [f"estimator failed ({type(exc).__name__}: {exc})"],
        }


def _above_floor(estimate: int, floor: int, reasons: list[str]) -> list[str]:
    """The weighted reasons ("+1.2: 3 Game Changer(s) ...") behind an
    estimate that sits above the rules floor, largest contribution first,
    each cut at its first bracket or dash so a report line stays short."""
    if estimate <= floor:
        return []
    scored = []
    for r in reasons:
        head, sep, text = r.partition(": ")
        if not sep or not head.startswith("+"):
            continue
        try:
            pts = float(head)
        except ValueError:
            continue
        short = text.split(" (")[0].split(" - ")[0].strip()
        scored.append((pts, f"{head} {short}"))
    scored.sort(key=lambda t: -t[0])
    return [text for _pts, text in scored]


def _estimate_bracket_inner(
    deck_text: str,
    declared: Optional[int],
    *,
    avg_cmc: Optional[float],
    archetype: Optional[str],
    weights: Optional[dict[str, float]],
) -> dict:
    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update(weights)

    names = _deck_card_names(deck_text)
    names_set = set(names)

    reasons: list[str] = []

    # --- signal collection --------------------------------------------------
    n_gc, gc_names = _count_game_changers(names_set)
    combos, combo_error = _game_ending_combos_checked(deck_text)
    errors: list[str] = []
    if combo_error:
        errors.append(f"combo check failed ({combo_error})")
        reasons.append(
            "combo check failed: the deck's combos are not known, so the "
            "floor leaves out any combo rule")
    # 2026-12-27: "two-card" counts pieces, so two named cards plus a
    # required third card are not in this number (combo_piece_count).
    from .combo_detection import is_two_card_combo
    n_two_card_combos = sum(1 for c in combos if is_two_card_combo(c))
    classes = card_classes(names)
    mld_hits = sorted(n for n, shape in classes["mass_land_denial"].items()
                      if shape not in _NOT_COUNTED_SHAPES)
    extra_turn_hits = sorted(n for n, shape in classes["extra_turn"].items()
                             if shape not in _NOT_COUNTED_SHAPES)
    extra_turn_repeatable_hits = sorted(
        names_set & _EXTRA_TURN_REPEATABLE_ENABLERS
    )
    extra_turn_oneshot_hits = sorted(names_set & _EXTRA_TURN_ONESHOT_REBUYS)
    tutor_hits = sorted(names_set & _TUTOR_CARDS)
    fast_mana_hits = sorted(names_set & _FAST_MANA_CARDS)
    salt_count = _offline_salt_count(names_set)

    # --- HARD FLOORS (official rules; floors only, never ceilings) ----------
    floor = 1
    # Game Changer floors — bracket_rules is the one table (2026-12-19,
    # WotC update of 2026-12-14): any GC -> B3; any Permanent Fast Mana
    # GC or 4+ GCs -> B4; 7+ GCs or 4+ Permanent Fast Mana -> B5.
    gc_floor, gc_reasons = _rules.game_changer_floor(gc_names)
    fast_mana_gcs = _rules.fast_mana_among(gc_names)
    floor = max(floor, gc_floor)
    reasons.extend(gc_reasons)
    if combos:
        # Defer to combo_detection.combo_bracket_floor per combo (the
        # ``bracket_floor`` annotation each entry already carries).
        # WHY NO SPEED TEST ANY MORE (2026-12-19): WotC's update of
        # 2026-12-14 removed "before turn six" — "If you want two-card
        # combos, you need to move up to Bracket 4." So every
        # game-ending two-card combo floors at B4, including the
        # late-game pairs (Exquisite Blood + Sanguine Bond) that the
        # 2025-10-21 rules let a B3 deck run. A 3+-card game-ending
        # line still floors at B3: the announcement bars only two-card
        # combos, so that floor stays the repo heuristic it always was
        # (bracket_rules.MULTI_CARD_COMBO_FLOOR).
        combo_floor = max(
            int(c.get("bracket_floor") or 1) for c in combos
        )
        if combo_floor >= _rules.TWO_CARD_COMBO_FLOOR:
            floor = max(floor, combo_floor)
            n_locks = sum(1 for c in combos if c.get("lock_only"))
            if n_two_card_combos - n_locks:
                reasons.append(
                    f"floor B4: {n_two_card_combos - n_locks} two-card "
                    f"game-ending combo(s) detected (B1-B3 bar two-card "
                    f"combos outright since {_rules.RULES_AS_OF} - no "
                    f"turn-six allowance)"
                )
            if n_locks:
                reasons.append(
                    f"floor B4: {n_locks} two-card lock combo(s) detected "
                    f"(B1-B3: \"No two-card combos that create a loop, "
                    f"lock, or win\")"
                )
        elif combo_floor >= _rules.MULTI_CARD_COMBO_FLOOR:
            floor = max(floor, combo_floor)
            reasons.append(
                f"floor B3: {len(combos)} game-ending combo(s), all "
                f"3+-card lines (heuristic - the bracket rules bar only "
                f"two-card combos)"
            )
    if mld_hits:
        # Mass land denial: only Bracket 5 has no restrictions (the
        # 2026-12-14 Bracket 4 keeps "No mass land denial"; under the
        # 2025-10-21 rules this was a B4 floor).
        floor = max(floor, _rules.MASS_LAND_DENIAL_FLOOR)
        reasons.append(
            f"floor B5: mass land denial present ({', '.join(mld_hits)}) "
            f"- barred in Brackets 1-4 since {_rules.RULES_AS_OF}"
        )
    # Extra turns (2026-12-19). The 2026-12-14 rules replaced "chained
    # or looped" with one question: "Do you intend to take more than
    # one additional turn?" B1-B3 expect "0 - 1 intentional extra
    # turns"; B4+ allow them. OPERATIONALIZATION, from a static list:
    # (a) 2+ extra-turn cards — WotC's own heuristic ("no more than
    # one extra-turn card per deck"); the old 3+ density bar and the
    # 2-card "low quantities" allowance are both gone; or (b) ONE
    # extra-turn card alongside a REPEATABLE rebuy/copy engine
    # (_EXTRA_TURN_REPEATABLE_ENABLERS) — the announcement's "a single
    # Time Warp in your deck that contains a lot of ways to recur
    # instants and sorceries, is not fine". ONE-SHOT rebuys
    # (_EXTRA_TURN_ONESHOT_REBUYS — Eternal Witness, Fork, bare
    # Archaeomancer, ...) next to a single card stay a weighted nudge:
    # one Regrowth is generic value, not "a lot of ways", and flooring
    # on it would put every blue-green goodstuff list at B4.
    extra_turns_chain = (
        len(extra_turn_hits) >= 2
        or (len(extra_turn_hits) >= 1 and extra_turn_repeatable_hits)
    )
    if extra_turns_chain:
        floor = max(floor, _rules.MULTIPLE_EXTRA_TURNS_FLOOR)
        if len(extra_turn_hits) >= 2:
            reasons.append(
                f"floor B4: {len(extra_turn_hits)} extra-turn cards - "
                f"more than one reads as intent to take multiple extra "
                f"turns (B1-B3 expect 0-1 since {_rules.RULES_AS_OF})"
            )
        else:
            reasons.append(
                f"floor B4: {len(extra_turn_hits)} extra-turn card "
                f"plus repeatable recursion/copy engine "
                f"({', '.join(extra_turn_repeatable_hits[:3])}) - "
                f"built to take it more than once (B1-B3 expect 0-1 "
                f"intentional extra turns since {_rules.RULES_AS_OF})"
            )

    # --- WEIGHTED SIGNALS inside the bounds ---------------------------------
    # Base = 2.0: the stock-precon B2 baseline (prompt table).
    score = 2.0
    fired = 0  # distinct weighted signals that contributed

    if n_gc:
        pts = w["game_changer"] * min(n_gc, 5)
        score += pts
        fired += 1
        reasons.append(
            f"+{pts:.1f}: {n_gc} Game Changer(s) ({', '.join(gc_names[:5])}"
            f"{'...' if len(gc_names) > 5 else ''})"
        )
    if len(tutor_hits) >= 4:
        score += w["tutors_4_plus"]
        fired += 1
        reasons.append(
            f"+{w['tutors_4_plus']:.1f}: {len(tutor_hits)} tutors - "
            f"tutor-dense (consistency heuristic; not an official "
            f"bracket rule since the 2025-10-21 update)"
        )
    elif len(tutor_hits) >= 2:
        score += w["tutors_2_3"]
        fired += 1
        reasons.append(
            f"+{w['tutors_2_3']:.1f}: {len(tutor_hits)} tutors"
        )
    if fast_mana_hits:
        pts = w["fast_mana"] * min(len(fast_mana_hits), 4)
        score += pts
        fired += 1
        reasons.append(
            f"+{pts:.1f}: {len(fast_mana_hits)} fast-mana card(s) "
            f"({', '.join(fast_mana_hits[:4])})"
        )
    arch = (archetype or "").lower()
    if "combo" in arch:
        score += w["archetype_combo"]
        fired += 1
        reasons.append(
            f"+{w['archetype_combo']:.1f}: combo archetype "
            f"(_power_bracket nudge: combo decks are at least B3)"
        )
    elif "stax" in arch:
        score += w["archetype_stax"]
        fired += 1
        reasons.append(f"+{w['archetype_stax']:.1f}: stax archetype")
    if combos:
        pts = w["combo_line"] * min(len(combos), 2)
        score += pts
        fired += 1
        reasons.append(
            f"+{pts:.1f}: {len(combos)} game-ending combo line(s)"
        )
    if extra_turn_hits and not extra_turns_chain:
        # The single extra-turn card B1-B3 allow: a weighted nudge,
        # not a floor (2+ cards never reach here since 2026-12-14).
        pts = w["extra_turn_single"] * min(len(extra_turn_hits), 2)
        score += pts
        fired += 1
        reasons.append(
            f"+{pts:.1f}: {len(extra_turn_hits)} single "
            f"extra-turn card(s) ({', '.join(extra_turn_hits[:2])})"
        )
        if extra_turn_oneshot_hits:
            # One-shot rebuys/copies alongside the one extra-turn card:
            # generic value, not a plan — a nudge, never a floor (see
            # the repeatability split).
            pts = w["extra_turn_oneshot_rebuy"] * min(
                len(extra_turn_oneshot_hits), 2
            )
            score += pts
            fired += 1
            reasons.append(
                f"+{pts:.1f}: {len(extra_turn_oneshot_hits)} one-shot "
                f"extra-turn rebuy/copy piece(s) "
                f"({', '.join(extra_turn_oneshot_hits[:2])}) - single "
                f"rebuys, not a plan (no B4 floor)"
            )
    if avg_cmc is not None and avg_cmc > 0:
        # Curve bands lifted from deck_dashboard._power_bracket:
        # <=2.6 = tight/tuned, >3.4 = high-curve casual (we use >=3.8
        # for the penalty so the 3.4-3.8 middle stays neutral).
        if avg_cmc <= 2.6:
            score += w["curve_tight"]
            fired += 1
            reasons.append(
                f"+{w['curve_tight']:.1f}: tight curve "
                f"(avg CMC {avg_cmc:.2f} <= 2.6)"
            )
        elif avg_cmc >= 3.8:
            score += w["curve_high"]
            fired += 1
            reasons.append(
                f"{w['curve_high']:.1f}: high curve "
                f"(avg CMC {avg_cmc:.2f} >= 3.8)"
            )
    if salt_count is not None and salt_count >= _SALT_COUNT_TRIGGER:
        score += w["salty_pile"]
        fired += 1
        reasons.append(
            f"+{w['salty_pile']:.1f}: {salt_count} cards at/above "
            f"EDHREC salt {_SALT_THRESHOLD} (offline cache)"
        )

    estimate = int(round(score))
    estimate = max(floor, min(5, max(1, estimate)))

    # --- confidence ---------------------------------------------------------
    # "high": a hard rule fired (definitional, not statistical) or 3+
    # independent weighted signals agree. "low": the list is too small
    # to mean anything (< 20 cards — partial paste / all-lands stub)
    # or nothing fired at all. Else "medium".
    #
    # 2026-12-27: a fired rule vouches for the FLOOR, not for an estimate
    # the weighted signals put above it. The owner's audit printed "fits
    # B3 (estimates B5 (high confidence))" for decks with no broken rule:
    # one Game Changer set floor 3, and that alone read "high" whatever
    # the heuristics added on top. Above the floor, "high" now needs the
    # 3+ agreeing signals like any other estimate.
    if (floor > 1 and estimate == floor) or fired >= 3:
        confidence = "high"
    elif len(names) < 20 or fired == 0:
        confidence = "low"
    else:
        confidence = "medium"
    if len(names) < 20:
        # Tiny lists can't be high-confidence no matter what fired.
        confidence = "low"

    # --- declared-vs-estimated ----------------------------------------------
    # Confidence-gated (see _MISMATCH_HARD_DIFF policy comment): a
    # low-confidence estimate is signal starvation, not evidence, so
    # any disagreement reports "low_signal" instead of check/mismatch
    # and the boolean stays False.
    mismatch_level: Optional[str] = None
    if declared is not None:
        diff = abs(estimate - declared)
        if diff >= 1 and confidence == "low":
            mismatch_level = "low_signal"
        elif diff >= _MISMATCH_HARD_DIFF:
            mismatch_level = "mismatch"
        elif diff >= 1:
            mismatch_level = "check"

    return {
        "estimate": estimate,
        "floor": floor,
        "confidence": confidence,
        "reasons": reasons,
        # 2026-12-27: what put the estimate above the rules floor, largest
        # first (empty when the floor alone sets it). Heuristics, no rule.
        "above_floor": _above_floor(estimate, floor, reasons),
        "signals": {
            "n_game_changers": n_gc,
            "game_changers": gc_names,
            # 2026-12-19: the Permanent Fast Mana subset (none allowed
            # in B3, at most three in B4 — rules of 2026-12-14).
            "permanent_fast_mana": fast_mana_gcs,
            "n_game_ending_combos": len(combos),
            "n_two_card_combos": n_two_card_combos,
            "mld_cards": mld_hits,
            "extra_turn_cards": extra_turn_hits,
            # 2026-12-26: every card either rule has a verdict on, with
            # the shape that fired (bracket_card_rules.SHAPES). Includes
            # the not-counted ones (a planeswalker's last ability, an
            # extra turn handed to an opponent), which the two lists
            # above leave out.
            "mld_shapes": dict(sorted(classes["mass_land_denial"].items())),
            "extra_turn_shapes": dict(sorted(classes["extra_turn"].items())),
            # Split by repeatability: only the repeatable engines
            # participate in the one-card B4 floor (2026-12-14 rules).
            # "extra_turn_chain_enablers" keeps the pre-split key name
            # for payload consumers and now carries the floor-relevant
            # (repeatable) hits.
            "extra_turn_chain_enablers": extra_turn_repeatable_hits,
            "extra_turn_repeatable_enablers": extra_turn_repeatable_hits,
            "extra_turn_oneshot_rebuys": extra_turn_oneshot_hits,
            "tutor_count": len(tutor_hits),
            "tutors": tutor_hits,
            "fast_mana_count": len(fast_mana_hits),
            "fast_mana": fast_mana_hits,
            "avg_cmc": avg_cmc,
            "archetype": archetype,
            "salt_count": salt_count,
            "score_raw": round(score, 2),
            "card_count": len(names),
        },
        "declared": declared,
        "mismatch": mismatch_level == "mismatch",
        "mismatch_level": mismatch_level,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Pool-hygiene helper — shared by pool_curator + meta_test
# ---------------------------------------------------------------------------

def mismatch_warning(
    filename: str,
    deck_text: str,
    declared: Optional[int],
) -> Optional[str]:
    """One-line WARN string when a deck's estimated bracket differs
    from its declared ``[Bn]`` tag by >= 2 — or None when it doesn't.

    Print-only by contract: mislabeled decks poison sim pools (a B4
    list tagged [B2] farms wins off genuine B2 decks), but the
    estimator is a heuristic, so callers WARN and never reject.
    Shared by pool_curator's candidate listing and meta_test's
    reference importer so both surfaces phrase the warning identically.
    Never raises (estimate_bracket guarantees it).

    Confidence-aware: when the estimate is LOW-confidence and would
    have flagged (diff >= 2), the return is a NOTE line saying the
    estimate is low-signal — distinct copy, so a starved estimator
    never accuses a declared tag it has no evidence against. Diff-1
    disagreements stay silent at every confidence (soft "check" is
    dashboard territory).
    """
    if declared is None or declared == 0:
        return None
    result = estimate_bracket(deck_text, declared=declared)
    if result.get("mismatch"):
        return (
            f"WARN: {filename} declares B{declared} but estimates "
            f"B{result['estimate']} ({result['confidence']} confidence) - "
            f"mislabeled decks poison sim pools. "
            f"Top reason: {result['reasons'][0] if result['reasons'] else 'n/a'}"
        )
    if (
        result.get("mismatch_level") == "low_signal"
        and abs(result["estimate"] - declared) >= _MISMATCH_HARD_DIFF
    ):
        return (
            f"NOTE: {filename} declares B{declared}; bracket estimate "
            f"unavailable/low-signal: B{result['estimate']}? "
            f"(insufficient signal - not flagged as mismatch)"
        )
    return None
