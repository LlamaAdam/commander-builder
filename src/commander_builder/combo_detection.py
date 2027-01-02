"""Infinite-combo detection (FP / new capability).

Flags two/three-card infinite combos present in a deck. Useful for
bracket awareness (combos push a deck up brackets) and for surfacing
unintended combos in a build.

Data: the full Commander Spellbook export is ~500 MB / 89k variants —
far too big to bundle. So we keep a small **hand-curated fallback** of
well-known combos (works offline, zero deps), and an API-backed
``refresh_combos`` that pulls the top-N most *popular* combos from
Commander Spellbook's backend (paginated, ordering=-popularity) into a
compact ``data/combos.json``. Mirrors the game_changers.py pattern
(fallback set + cached/refreshable list).

A "combo present" = the deck's cards (Commander + Main) is a superset of
every card a combo uses (case-insensitive). ``one_piece_away`` answers the
complementary and more actionable question: which combos is this deck
exactly ONE card short of?
"""
from __future__ import annotations

import json
import operator
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

from .collection import match_key

# Resolves a card name to its Scryfall dict (or None when unknown) — the
# injectable seam the mana-value/speed rule reads through.
CardLookup = Callable[[str], Optional[dict]]

REPO_ROOT = Path(__file__).resolve().parents[2]
COMBO_DATA_PATH = REPO_ROOT / "data" / "combos.json"
# Where the committed combo files live: inside the package, beside the
# other shipped data. 2027-01-01: they used to sit in the repo-root
# ``data/`` folder, which only a source checkout has. A non-editable
# install and the desktop EXE therefore loaded the 20-entry ``_FALLBACK``
# and passed decks at Bracket 3 that a checkout flags (the 1,011 two-card
# combos the bracket rule bars were missing). ``package-data`` ("*.json")
# and the PyInstaller spec both ship this directory.
PACKAGE_DATA_DIR = Path(__file__).resolve().parent / "data"
# The COMMITTED top-1,500 capture (owner decision FP20-D4, 2026-12-20).
# Repo-root ``data/`` is gitignored, so before this file a fresh clone, CI
# and the sandbox saw only the 20-entry ``_FALLBACK`` — no combo routes at
# all for a new user. The file is Commander Spellbook's data, redistributed
# with attribution (see its ``_provenance`` block and the README); a locally
# refreshed ``data/combos.json`` still takes precedence over it.
SHIPPED_COMBO_PATH = PACKAGE_DATA_DIR / "combos_top1500.json"
# 2026-12-26: two-card loop / lock / win combos from the top 5,000 that the
# top-1,500 file does not hold (1,011 of them; see the file's
# ``_provenance``). The bracket rule bars EVERY such two-card combo, and a
# popularity cut at 1,500 hid them all: 31 are in today's top 1,500
# (the committed file is from 2026-09-26), the other 980 rank 1,501 to 5,000.
# Merged into whichever list ``load_combos`` reads.
SUPPLEMENT_COMBO_PATH = PACKAGE_DATA_DIR / "combos_two_card_supplement.json"
SPELLBOOK_API = "https://backend.commanderspellbook.com/variants/"
USER_AGENT = "commander-builder/0.2 (+https://github.com/LlamaAdam/commander-builder)"

# Hand-curated well-known infinite combos — the offline floor so detection
# works with no network / no refresh. Each: cards (all must be present) +
# what it produces. Kept short + iconic; refresh_combos expands this.
_FALLBACK: list[dict] = [
    {"cards": ["Thassa's Oracle", "Demonic Consultation"], "produces": "Win the game"},
    {"cards": ["Thassa's Oracle", "Tainted Pact"], "produces": "Win the game"},
    {"cards": ["Laboratory Maniac", "Demonic Consultation"], "produces": "Win the game"},
    {"cards": ["Isochron Scepter", "Dramatic Reversal"], "produces": "Infinite mana (with nonland mana rocks)"},
    {"cards": ["Mikaeus, the Unhallowed", "Triskelion"], "produces": "Infinite damage"},
    {"cards": ["Kiki-Jiki, Mirror Breaker", "Restoration Angel"], "produces": "Infinite creatures/attackers"},
    {"cards": ["Kiki-Jiki, Mirror Breaker", "Zealous Conscripts"], "produces": "Infinite creatures"},
    {"cards": ["Splinter Twin", "Deceiver Exarch"], "produces": "Infinite creatures"},
    {"cards": ["Walking Ballista", "Heliod, Sun-Crowned"], "produces": "Infinite damage"},
    {"cards": ["Devoted Druid", "Vizier of Remedies"], "produces": "Infinite green mana"},
    {"cards": ["Sanguine Bond", "Exquisite Blood"], "produces": "Infinite life drain"},
    {"cards": ["Basalt Monolith", "Rings of Brighthearth"], "produces": "Infinite colorless mana"},
    {"cards": ["Grand Architect", "Pili-Pala"], "produces": "Infinite mana"},
    {"cards": ["Midnight Guard", "Presence of Gond"], "produces": "Infinite tokens"},
    {"cards": ["Worldgorger Dragon", "Animate Dead"], "produces": "Infinite mana/loops"},
    {"cards": ["Aetherflux Reservoir", "Bolas's Citadel"], "produces": "Win the game"},
    {"cards": ["Food Chain", "Eternal Scourge"], "produces": "Infinite creature mana"},
    {"cards": ["Niv-Mizzet, the Firemind", "Curiosity"], "produces": "Win the game"},
    {"cards": ["Underworld Breach", "Lion's Eye Diamond", "Brain Freeze"], "produces": "Win the game"},
    {"cards": ["Dualcaster Mage", "Twinflame"], "produces": "Infinite creatures"},
]


# Cache of the parsed combos file, keyed on (path, mtime_ns, size) so a
# --refresh (or a test pointing COMBO_DATA_PATH elsewhere) is picked up
# without a process restart. estimate_bracket() loads the pool on every
# call — 4x per bracket-steer loop — and a refreshed combos.json runs to
# ~1,500 entries, so the re-parse is worth skipping.
_COMBOS_CACHE: tuple[tuple, list[dict]] | None = None


def _stat_key(path: Path) -> tuple:
    try:
        stat = path.stat()
        return (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (str(path), 0, 0)


def _with_supplement(combos: list[dict]) -> list[dict]:
    """``combos`` plus the entries of ``SUPPLEMENT_COMBO_PATH`` whose card
    set is not already in it. An absent or unreadable supplement adds
    nothing."""
    try:
        data = json.loads(SUPPLEMENT_COMBO_PATH.read_text(encoding="utf-8"))
        extra = data.get("combos") if isinstance(data, dict) else data
    except (OSError, ValueError):
        return combos
    have = {frozenset(str(n).lower() for n in c.get("cards") or []) for c in combos}
    out = list(combos)
    for combo in extra or []:
        key = frozenset(str(n).lower() for n in combo.get("cards") or [])
        if key and key not in have:
            have.add(key)
            out.append(combo)
    return out


def combo_source() -> str:
    """Which tier :func:`load_combos` reads right now: ``"refreshed"``
    (the owner's ``data/combos.json``), ``"shipped"`` (the committed
    top-1,500) or ``"fallback"`` (the 20 hand-curated entries). For
    callers that must say how thorough a "none found" was."""
    for label, path in (("refreshed", COMBO_DATA_PATH),
                        ("shipped", SHIPPED_COMBO_PATH)):
        try:
            if path.exists():
                return label
        except OSError:
            continue
    return "fallback"


def load_combos(force_fallback: bool = False) -> list[dict]:
    """Load the combo list: the refreshed ``data/combos.json`` if present,
    else the committed ``combos_top1500.json`` (package data), else the hand-curated
    fallback. A list read from a file also gets the two-card combos of
    ``combos_two_card_supplement.json`` (package data) it does not already hold
    (2026-12-26). Each combo is ``{cards, produces, [popularity], [identity]}``.

    COPY CONTRACT: every return hands back a fresh LIST (append/sort/del
    on it is safe), but the combo dicts INSIDE are the cached objects
    themselves, shared by every caller in the process — deep-copying a
    ~1,500-entry refreshed DB on each call would claw back most of what
    the mtime-keyed cache saves, and no caller mutates them today. DO
    NOT MUTATE a returned combo dict; copy it first. Pinned by
    ``test_load_combos_inner_dicts_are_shared_do_not_mutate``."""
    global _COMBOS_CACHE
    for path in (() if force_fallback else (COMBO_DATA_PATH, SHIPPED_COMBO_PATH)):
        try:
            if not path.exists():
                continue
            key = (_stat_key(path), _stat_key(SUPPLEMENT_COMBO_PATH))
            # One read of the global: another thread may swap the tuple
            # between a check and a use.
            cached = _COMBOS_CACHE
            if cached is not None and cached[0] == key:
                return list(cached[1])
            data = json.loads(path.read_text(encoding="utf-8"))
            combos = data.get("combos") if isinstance(data, dict) else data
            if combos:
                combos = _with_supplement(combos)
                _COMBOS_CACHE = (key, combos)
                return list(combos)
        except (OSError, ValueError):
            continue
    # Same zero-copy contract as above: fresh list, shared inner dicts
    # (here the module-level _FALLBACK entries).
    return list(_FALLBACK)


def front_face(name: str) -> str:
    """Front-face name of ``"A // B"``; any other name unchanged."""
    return str(name).split(" // ", 1)[0].strip()


def deck_name_keys(names: Iterable[str]) -> set[str]:
    """Lower-cased names a deck answers to: each name as written plus its
    front face.

    Commander Spellbook names a double-faced card ``"A // B"`` and a deck
    file usually holds only ``"A"`` (120 combos of the two shipped lists
    carry such a name). Compared whole, those combos were never found.
    Test membership with :func:`in_deck_keys`."""
    out: set[str] = set()
    for n in names:
        out.update(_card_keys(n))
    return out


def in_deck_keys(card: str, keys: set[str]) -> bool:
    """Is ``card`` (a combo's name for it) among :func:`deck_name_keys`?"""
    return any(key in keys for key in _card_keys(card))


# Index of the cached combo list by card name, so a deck scan looks at
# the combos that share a card with the deck and not at all ~2,500.
# ``(the cached list itself, by first card, by any card)``; each table
# maps a lower-cased name (as written, and its front face) to the
# positions in the list of the combos that hold it. Tied to the list
# OBJECT held in ``_COMBOS_CACHE``, so a reload (new list) or a cleared
# cache drops it with no reset hook of its own.
_COMBO_INDEX: tuple[list[dict], dict[str, list[int]], dict[str, list[int]]] | None = None


def _card_keys(card) -> tuple[str, str, str]:
    """The names :func:`in_deck_keys` tests ``card`` under: as written,
    its front face, and ``collection.match_key`` (front face with
    accents and apostrophes folded, 2026-12-31). A deck that spells
    "Gilraen, Dunedain Protector" without the accent, or a card with a
    typographic apostrophe, still finds its combos."""
    return str(card).lower(), front_face(card).lower(), match_key(str(card))


def _build_combo_index(pool: list[dict]) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    by_first: dict[str, list[int]] = {}
    by_any: dict[str, list[int]] = {}
    for pos, combo in enumerate(pool):
        cards = combo.get("cards") or []
        if len(cards) < 2:
            continue  # never a combo for either scan
        for key in set(_card_keys(next(iter(cards)))):
            by_first.setdefault(key, []).append(pos)
        for key in {k for card in cards for k in _card_keys(card)}:
            by_any.setdefault(key, []).append(pos)
    return by_first, by_any


def _rows_sharing_a_card(pool: list[dict], have: set[str], *,
                         every_card_needed: bool) -> list[dict]:
    """The combos of ``pool`` a scan against ``have`` has to look at, in
    pool order.

    Only a narrowing: the caller still tests every row it gets exactly
    as before. With ``every_card_needed`` (all of a combo's cards must be
    in the deck) a combo whose first card is absent is left out; without
    it, only combos that share no card with the deck are.

    The index serves the process's own cached list and nothing else,
    because that list's combo dicts are the ones :func:`load_combos`
    documents as never changed. ``pool`` is that list when it has the
    same dicts in the same order (the copies ``load_combos`` hands out
    do). Any other pool (a test's list, a filtered list, the 20-entry
    fallback) is returned whole and scanned as before.
    """
    cached = _COMBOS_CACHE
    if cached is None:
        return pool
    shared = cached[1]
    if len(pool) != len(shared) or not all(map(operator.is_, pool, shared)):
        return pool
    global _COMBO_INDEX
    index = _COMBO_INDEX
    if index is None or index[0] is not shared:
        index = _COMBO_INDEX = (shared, *_build_combo_index(shared))
    table = index[1] if every_card_needed else index[2]
    hits: set[int] = set()
    for key in have:
        rows = table.get(key)
        if rows:
            hits.update(rows)
    return [shared[pos] for pos in sorted(hits)]


def _split_by_requirements(deck_text: str, combos: list[dict] | None,
                           lookup: "CardLookup | None") -> tuple[list[dict], list[dict]]:
    """(counted, not_counted) combos whose named cards are all in the deck.

    2026-12-22: a combo Commander Spellbook lists with a REQUIRED extra
    piece (``requires``, e.g. "a permanent castable for {C}") is counted
    only when the deck holds that piece or the check cannot be made
    (``combo_requires`` says which). A combo whose piece the deck verifiably
    lacks is ``not_counted``: it is not a combo in this deck. Counted
    combos that carry ``requires`` are returned as COPIES annotated with
    ``requires_state`` / ``requires_detail`` (the cached dicts are shared,
    see :func:`load_combos`)."""
    from .combo_requires import check_requirements
    from .deck_library_analyzer import iter_deck_cards
    names = [name for _qty, name in iter_deck_cards(deck_text)]
    have = deck_name_keys(names)
    pool = combos if combos is not None else load_combos()
    resolver = lookup or _cached_scryfall
    counted: list[dict] = []
    not_counted: list[dict] = []
    seen_rows: set[tuple] = set()
    for combo in _rows_sharing_a_card(pool, have, every_card_needed=True):
        cards = combo.get("cards") or []
        if len(cards) < 2 or not all(in_deck_keys(c, have) for c in cards):
            continue
        # 2026-12-26: Spellbook lists some combos as two variants that are
        # identical in every field kept here (four card sets in the
        # 2026-12-22 top-1,500 capture, e.g. Springheart Nantuko + Lotus
        # Cobra), and the audit printed each twice. One row per distinct
        # (cards, result, required pieces).
        row_key = (frozenset(c.lower() for c in cards), str(combo.get("produces") or ""),
                   json.dumps(combo.get("requires") or [], sort_keys=True))
        if row_key in seen_rows:
            continue
        seen_rows.add(row_key)
        if not combo.get("requires"):
            counted.append(combo)
            continue
        check = check_requirements(combo, names, resolver)
        item = {**combo, "requires_state": check["state"],
                "requires_detail": check["details"]}
        (not_counted if check["state"] == "missing" else counted).append(item)
    key = lambda c: c.get("popularity", 0) or 0  # noqa: E731
    counted.sort(key=key, reverse=True)
    not_counted.sort(key=key, reverse=True)
    return counted, not_counted


def detect_combos_in_deck(deck_text: str, combos: list[dict] | None = None,
                          *, lookup: "CardLookup | None" = None) -> list[dict]:
    """Return combos whose EVERY card is present in the deck (Commander +
    Main), sorted by popularity desc. Each result carries its ``cards`` +
    ``produces``.

    A combo that needs an extra piece the deck verifiably lacks is left
    out (2026-12-22; see :func:`_split_by_requirements`). ``lookup`` reads
    card data for that check and defaults to the local oracle cache."""
    return _split_by_requirements(deck_text, combos, lookup)[0]


def combos_missing_a_piece(deck_text: str, combos: list[dict] | None = None,
                           *, lookup: "CardLookup | None" = None) -> list[dict]:
    """Combos whose named cards are all in the deck but whose required
    extra piece is not, each with ``requires_detail`` naming what is
    missing. Reported so a deck owner sees why a pair was not counted."""
    return _split_by_requirements(deck_text, combos, lookup)[1]


# --------------------------------------------------------------------------- #
# Bracket awareness — combos push a deck up the WotC bracket ladder.
# --------------------------------------------------------------------------- #
# WotC's Commander bracket guidelines single out **two-card combos** as the
# gating category. As of the Commander Brackets Beta Update of 2026-12-14
# (https://magic.wizards.com/en/news/announcements/commander-brackets-beta-update-december-14-2026)
# Brackets 1-3 (Exhibition / Battlecruiser / Clash) all say "No two-card
# combos that create a loop, lock, or win"; Brackets 4 (High-Power) and 5
# (Unlimited) allow them.
#
# WHY THE LATE-GAME ALLOWANCE IS GONE (2026-12-19). The 2025-10-21 rules
# read "no two-card combos BEFORE TURN SIX", so this module gated on combo
# SPEED: a pair whose combined mana value reached _LATE_GAME_COMBO_MV was
# B3-legal (Exquisite Blood + Sanguine Bond was the canonical B3 list).
# The 2026-12-14 announcement deletes that wording in so many words —
# "Gone is the 'before turn six' phrasing ... If you want two-card combos,
# you need to move up to Bracket 4." Every game-ending two-card combo
# therefore floors at B4 regardless of speed. The mana-value machinery
# below (_combined_mana_value and the reanimation repricing) is kept
# because it is still the only static measure of how FAST a line is — but
# it no longer feeds the floor, and nothing may reintroduce a speed
# exemption without a newer WotC rule to cite.
#
# INTENT. The same announcement says the bar is on combos you BUILT IN
# ("the implication there is that you intended for those combos to
# happen"). A decklist cannot show intent, so a detected combo is treated
# as intended — the conservative reading, and the one WotC recommends
# acting on ("replace them if you do find them").
#
# The mapping from a detected combo to the lowest bracket that permits it:
#   * game-ending, <=2 cards       -> floor 4  (barred in B1-B3, any speed)
#   * game-ending, 3+ cards        -> floor 3  (HEURISTIC, unchanged: the
#                                               announcement bars only
#                                               two-card combos and says
#                                               nothing about longer lines;
#                                               a deliberate combo finish
#                                               still reads as at least
#                                               Clash)
#   * a lock, <=2 cards            -> floor 4  (2026-12-26: the rule reads
#                                               "No two-card combos that
#                                               create a loop, lock, or
#                                               win"; see creates_lock)
#   * a lock, 3+ cards             -> floor 1  (the rule names two-card
#                                               combos only; no heuristic
#                                               floor is added for locks)
#   * not game-ending (value loop) -> floor 1  (no bracket pressure)
#
# "cards" above means PIECES since 2026-12-27 (combo_piece_count): the
# named cards plus every required extra card. Hullbreaker Horror + Sol
# Ring needs a third card from the deck, so it is a 3-card line.
#
# "loses the game" (2026-12-26). The token list held "lose the game", which
# is not a substring of Commander Spellbook's own wording "Target opponent
# loses the game" / "Each opponent loses the game". Fourteen two-card
# combos of the top 1,500 (Kaalia of the Vast + Master of Cruelties, Peer
# into the Abyss + Underworld Dreams, Blightsteel Colossus + Chandra's
# Ignition, ...) therefore read as "not game-ending" and floored nothing.
_GAME_ENDING_TOKENS = ("win the game", "win ", "infinite", "mill out",
                       "lose the game", "loses the game")
_COMBO_BRACKET_CEILING = 5  # B5 (Unlimited): unrestricted

# Combined mana value at or above which a two-card combo counted as
# "late-game" and therefore B3-legal UNDER THE 2025-10-21 RULES. Since
# 2026-12-14 it floors nothing (see the block comment above); it remains
# only as the threshold :func:`is_late_game_combo` describes speed with.
#
# WHY 7: seven total mana is two full turns of Commander ramp past the
# curve — you are not assembling it on turn 3, and in practice you cast the
# halves across two turns, giving the table a window to answer the first
# piece. It also lands cleanly between the archetypes: the combos WotC's
# rule is aimed at (Thassa's Oracle + Demonic Consultation = 3, Devoted
# Druid + Vizier of Remedies = 4, Kiki-Jiki + Restoration Angel = 9 —
# arguably the edge case) sit below it, while the durdly upgraded-deck pairs
# (Sanguine Bond + Exquisite Blood = 11, Mikaeus + Triskelion = 12) sit
# above. Tunable: raising it makes the estimator stricter, never unsafe.
_LATE_GAME_COMBO_MV = 7

# --------------------------------------------------------------------------- #
# Reanimation-aware speed pricing (round-2 bracket-floor correctness pass)
# --------------------------------------------------------------------------- #
# Summing PRINTED mana values mis-prices reanimator combos: Worldgorger
# Dragon (9) + Animate Dead (2) sums to 11 and read as "late-game
# B3-legal", but nobody hard-casts the Dragon — the real line is
# "Dragon in graveyard, cast Animate Dead" and assembles for ~3 mana on
# turn 2-3. Under-flagging an early combo is exactly the failure this
# module exists to prevent (see combo_bracket_floor), so when a combo
# piece is a REANIMATION effect, the creature it cheats out is priced at
# the reanimation spell's MV rather than its printed MV:
#
#   effective piece cost = min(printed MV, cheapest reanimation MV in
#                              the combo)          — for creature pieces
#   effective piece cost = printed MV              — for everything else
#
# Worldgorger + Animate Dead: 2 + min(9, 2) = 4 < 7 -> early -> floor B4.
# The min() keeps a partner that is genuinely cheaper than the
# reanimation spell priced at its cast cost (you'd just cast it).
#
# Classification is name-first, oracle-text-second:
#   * ``_REANIMATION_SPELLS`` — hard-tagged canonical reanimation
#     spells, so the fix works fully OFFLINE with a cold snapshot cache
#     (the same stance as game_changers' bundled fallback). Names alone
#     suffice; no oracle text needed.
#   * ``_REANIMATION_PATTERNS`` — regexes over the piece's oracle text
#     (from the local Scryfall snapshot store the default lookup
#     already reads) so unlisted reanimation spells are still caught
#     when their text is available. Written against REAL Scryfall
#     wording (see tests/fixtures/real_oracles.py), covering the three
#     shapes:
#       - "Return ... creature card ... from/of ... graveyard ... to
#         the battlefield"      (Persist, Corpse Dance, Life // Death)
#       - "Put ... creature card from a graveyard onto the battlefield"
#                               (Reanimate, Necromancy)
#       - "Enchant creature card in a graveyard"
#                               (Animate Dead, Dance of the Dead)
#     Victimize's return clause ("return the chosen cards to the
#     battlefield") names the creatures a sentence earlier, out of
#     pattern reach — it is carried by the hard-tagged set.
#
# Missing-data behavior is UNCHANGED and conservative: a piece whose MV
# can't be resolved still makes _combined_mana_value return None, which
# combo_bracket_floor treats as unknown -> early -> B4. A piece whose
# TYPE can't be resolved is treated as reanimation-eligible (repricing
# can only LOWER the effective cost, i.e. the strict direction).
_REANIMATION_SPELLS = frozenset(c.lower() for c in (
    "Animate Dead", "Necromancy", "Dance of the Dead", "Reanimate",
    "Persist", "Life // Death", "Victimize", "Corpse Dance",
))

_REANIMATION_PATTERNS = tuple(re.compile(p, re.IGNORECASE) for p in (
    # "Return target non-legendary creature card from your graveyard to
    # the battlefield" (Persist); "Return the top creature card of your
    # graveyard to the battlefield" (Corpse Dance); "Return all
    # creature cards from your graveyard to the battlefield" (Death
    # half of Life // Death). Clause-bounded ([^.\n]*) so a match never
    # spans sentences.
    r"return[^.\n]*creature card[^.\n]*(?:from|of)[^.\n]*graveyard"
    r"[^.\n]*to the battlefield",
    # "Put target creature card from a graveyard onto the battlefield
    # under your control" (Reanimate, Necromancy).
    r"put[^.\n]*creature card[^.\n]*from[^.\n]*graveyard"
    r"[^.\n]*onto the battlefield",
    # The graveyard-aura shape (Animate Dead, Dance of the Dead) — the
    # enchant line is the stable signature; the return clause lives in
    # an errata-prone replacement paragraph that varies by printing.
    r"enchant creature card in a graveyard",
))


def _oracle_text(data: dict) -> str:
    """Full oracle text of a Scryfall snapshot, joining ``card_faces``
    when the top level has none (split/adventure/MDFC layouts — e.g.
    Life // Death keeps its text on the faces)."""
    text = data.get("oracle_text")
    if text:
        return str(text)
    faces = data.get("card_faces") or []
    return "\n".join(
        str(f.get("oracle_text") or "") for f in faces if isinstance(f, dict)
    )


def _is_reanimation_spell(name: str, data: dict) -> bool:
    """True when the combo piece is a reanimation effect: hard-tagged
    name (the offline floor) or oracle text matching a reanimation
    shape (see _REANIMATION_PATTERNS)."""
    if name.lower() in _REANIMATION_SPELLS:
        return True
    text = _oracle_text(data)
    if not text:
        return False
    return any(p.search(text) for p in _REANIMATION_PATTERNS)


def _reanimation_eligible_target(data: dict) -> bool:
    """True when the piece could plausibly be cheated in by a
    reanimation spell: it's a creature, or its type is UNKNOWN —
    unknown reprices, which is the strict/conservative direction."""
    type_line = data.get("type_line")
    if type_line is None:
        return True
    return "creature" in str(type_line).lower()


def is_game_ending(combo: dict) -> bool:
    """True if the combo's ``produces`` text describes a win or an infinite
    loop (the bracket-gating category). Case-insensitive substring match.
    A lock is NOT game-ending (owner decision FP20-D5: a lock is not a
    win); for the bracket rule it is read by :func:`creates_lock`."""
    produces = str(combo.get("produces", "")).lower()
    return any(tok in produces for tok in _GAME_ENDING_TOKENS)


def creates_lock(combo: dict) -> bool:
    """True when one of the combo's ``produces`` features is exactly
    Commander Spellbook's "Lock" (103 combos of the top 1,500 carry it).

    WHY (2026-12-26). WotC's rule for Brackets 1 to 3 is "No two-card
    combos that create a loop, lock, or win". :func:`is_game_ending`
    covers the loop and the win; a combo whose features are only "Lock"
    plus what the lock does ("Prevent all damage that would be dealt to
    you; Lock": Glacial Chasm + Icetill Explorer) matched none of its
    tokens, so 31 two-card lock combos floored nothing. Matched per
    feature, split on ";", so "Unlock" or "Block" can never read as a
    lock.
    """
    produces = str(combo.get("produces", "") or "").lower()
    return any(f.strip() == "lock" for f in produces.split(";"))


# --------------------------------------------------------------------------- #
# Combo OUTCOME (FP-020) — does the loop itself end the game?
# --------------------------------------------------------------------------- #
# WHY THIS SITS BESIDE is_game_ending AND DOES NOT REPLACE IT.
# ``is_game_ending`` treats any "infinite" as game-ending. That is the right
# reading for BRACKET pressure — a deck with infinite mana is a B4 deck
# whether or not it holds a sink — and it stays untouched. It is the wrong
# reading for "can this deck WIN": the Commander Spellbook top-1,500 carries
# 641 "Infinite creature ETB" and 128 "Infinite colorless mana" combos that
# end nothing on their own. ``combo_outcome`` splits a combo three ways:
#
#   kill      the loop wins by itself (win the game / an opponent loses the
#             game / infinite damage, lifeloss, opponent mill, hasty tokens,
#             combat phases, turns)
#   resource  the loop makes an unbounded RESOURCE; ``needs`` names what kind
#             (etb, death, tokens, mana, draw, ...). It becomes a win only if
#             the deck also runs an OUTLET for that resource — matched in
#             ``win_routes``, which owns the oracle text.
#   value     everything else (blink, scry, Food, a lock). A lock is not a
#             win (owner decision FP20-D5, 2026-12-20).
#
# The tables read the ``produces`` FEATURE strings Commander Spellbook
# ships (290 distinct in the top-1,500 capture of 2026-09-26); they are
# matched per feature, split on ";", so "Infinite self-mill" never reads as
# "Infinite mill".

#: Feature substrings that are a kill on their own.
_KILL_FEATURES: tuple[str, ...] = (
    "win the game",
    "loses the game",
    "infinite damage", "near-infinite damage",
    "infinite combat damage", "near-infinite combat damage",
    "infinite lifeloss", "near-infinite lifeloss",
    "creature tokens with haste",
    "infinite combat phases", "near-infinite combat phases",
    "infinite turns",
    # Decking a single opponent: Spellbook words it as their draw.
    "card draw for target opponent", "draw triggers for target opponent",
    # Hand-written wording of the 20-entry ``_FALLBACK`` list (Spellbook
    # never uses these): Kiki-Jiki / Splinter Twin / Dualcaster copies are
    # hasty attackers, and Sanguine Bond + Exquisite Blood drains.
    "infinite creatures", "infinite life drain", "mill out",
)

#: Features that contain a kill substring but are not one.
_NOT_KILL_FEATURES: tuple[str, ...] = (
    "self-mill", "prevent all damage", "draw the game",
)

#: Resource feature substring -> the outlet KIND that turns it into a win.
#: Order matters only for readability; every match is collected.
_RESOURCE_FEATURES: tuple[tuple[str, str], ...] = (
    ("creature etb", "etb"),
    ("creature ltb", "ltb"),
    ("death triggers", "death"),
    ("creature sacrifice triggers", "death"),
    ("creature tokens", "tokens"),
    ("infinite tokens", "tokens"),  # _FALLBACK wording
    ("storm count", "storm"),
    ("card draw", "draw"),
    ("draw triggers", "draw"),
    ("mana", "mana"),
    ("treasure tokens", "mana"),
    ("lifegain", "lifegain"),
    ("landfall", "landfall"),
    ("land tokens", "landfall"),
    ("artifact etb", "artifact_etb"),
    ("artifact ltb", "artifact_death"),
    ("artifact sacrifice triggers", "artifact_death"),
    ("magecraft", "magecraft"),
    ("+1/+1 counters", "big_creature"),
    ("infinitely large creature", "big_creature"),
    ("infinite power", "big_creature"),
    ("infinitely powerful", "big_creature"),
)


def _is_opponent_mill(feature: str) -> bool:
    return ("infinite mill" in feature
            and "self-mill" not in feature)


def combo_outcome(combo: dict) -> tuple[str, frozenset]:
    """``("kill" | "resource" | "value", needs)`` for one combo.

    ``needs`` is the set of outlet kinds a ``resource`` combo could be
    closed by (empty for ``kill`` and ``value``). Pure string reading of
    ``produces``; never raises. See the block comment above for why this
    is separate from :func:`is_game_ending`.
    """
    produces = str(combo.get("produces", "") or "").lower()
    features = [f.strip() for f in produces.split(";") if f.strip()]
    needs: set[str] = set()
    for feat in features:
        if any(bad in feat for bad in _NOT_KILL_FEATURES):
            continue
        if any(tok in feat for tok in _KILL_FEATURES) or _is_opponent_mill(feat):
            return "kill", frozenset()
        for token, kind in _RESOURCE_FEATURES:
            if token in feat:
                needs.add(kind)
    if needs:
        return "resource", frozenset(needs)
    return "value", frozenset()


def _cached_scryfall(card_name: str) -> Optional[dict]:
    """On-disk Scryfall snapshot for ``card_name``, or None. NEVER fetches.

    Mirrors ``_advisor_heuristic._cached_scryfall``. Cache-only is a hard
    requirement here, not an optimization: ``combo_bracket_floor`` runs once
    per detected combo inside ``bracket_estimator`` — which itself runs per
    deck inside pool_curator/meta_test loops and per iteration inside
    deck_builder's steering loop — and the estimator's contract is that it
    is OFFLINE-SAFE and never blocks on the network. A cold cache therefore
    reads as "speed unknown", which floors conservatively at 4; the cache is
    populated as a side effect of the ordinary ``lookup_card`` traffic the
    dashboard and advisor already generate.
    """
    try:
        from .scryfall_client import _cache_path
        p = _cache_path(card_name)
    except Exception:  # noqa: BLE001 — bracket floors must not raise
        return None
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _combined_mana_value(combo: dict, lookup: CardLookup) -> Optional[float]:
    """EFFECTIVE combined mana value of every piece of ``combo``, or None
    if ANY piece can't be resolved.

    "Effective" (not "printed"): when the combo contains a reanimation
    spell (see _REANIMATION_SPELLS / _REANIMATION_PATTERNS), each
    creature piece is priced at ``min(printed MV, cheapest reanimation
    MV)`` — the real assembly path puts the creature in the graveyard
    and cheats it out for the reanimation spell's cost, so summing
    printed MVs would classify Worldgorger Dragon (9) + Animate Dead
    (2) as an 11-mana "late-game" line when it actually assembles for
    ~3-4 mana. Combos with no reanimation piece keep the plain printed
    sum.

    All-or-nothing on purpose: a partial sum understates the combo's cost,
    which would push it below the late-game threshold and produce the
    *stricter* floor for the wrong reason. "I don't know" must be a distinct
    answer from "it's cheap" so the caller can apply its own conservative
    default deliberately.
    """
    cards = combo.get("cards") or []
    if not cards:
        return None
    pieces: list[tuple[float, bool, dict]] = []  # (mv, is_reanim, data)
    for name in cards:
        try:
            data = lookup(name)
        except Exception:  # noqa: BLE001 — an injected lookup may raise
            return None
        if not data:
            return None
        cmc = data.get("cmc")
        if cmc is None:
            return None
        try:
            mv = float(cmc)
        except (TypeError, ValueError):
            return None
        pieces.append((mv, _is_reanimation_spell(name, data), data))

    reanim_mvs = [mv for mv, is_reanim, _d in pieces if is_reanim]
    if not reanim_mvs:
        return sum(mv for mv, _is_reanim, _d in pieces)
    cheapest_reanim = min(reanim_mvs)
    total = 0.0
    for mv, is_reanim, data in pieces:
        if not is_reanim and _reanimation_eligible_target(data):
            total += min(mv, cheapest_reanim)
        else:
            total += mv
    return total


def is_late_game_combo(
    combo: dict, lookup: Optional[CardLookup] = None,
) -> Optional[bool]:
    """Does the combo's effective combined mana value reach
    ``_LATE_GAME_COMBO_MV``? ``None`` when a piece can't be resolved.

    DESCRIPTIVE ONLY since 2026-12-19: this was the 2025-10-21 "before
    turn six" test, and it no longer changes any bracket floor.
    """
    total_mv = _combined_mana_value(combo, lookup or _cached_scryfall)
    if total_mv is None:
        return None
    return total_mv >= _LATE_GAME_COMBO_MV


def combo_piece_count(combo: dict) -> int:
    """How many specific cards the combo needs: its named cards plus the
    quantity of every required extra piece (Spellbook ``requires``).

    WHY (2026-12-27, owner decision). WotC's rule for Brackets 1 to 3 is
    "No two-card combos that create a loop, lock, or win". Commander
    Spellbook lists Hullbreaker Horror + Sol Ring by two names plus a
    required third card ("Permanent Castable for {C}", in the owner's Hash
    deck The Underworld Cookbook). The audit itself printed "3 pieces" and
    still floored the deck at Bracket 4 as a "two-card combo". A combo that
    cannot start without a third card from the deck is a three-card combo,
    so the two-card sentence does not reach it.

    THE BOUNDARY. Only ``requires`` rows count: each is a template for a
    CARD the deck must hold (363 two-name combos of the two shipped lists
    carry one; every template there describes a kind of card, such as
    "Persist Creature" or "Card That Gives Indestructible"). Spellbook's
    ``prerequisites`` text (mana available, a permanent already on the
    battlefield, the commander in play) is a game STATE, not a card, and
    adds nothing to the count. A required piece that could not be checked
    against the deck still counts: the combo needs it either way, and
    without it there is no combo at all.
    """
    cards = len(combo.get("cards") or [])
    required = 0
    for req in combo.get("requires") or []:
        try:
            required += max(1, int(req.get("quantity") or 1))
        except (AttributeError, TypeError, ValueError):
            required += 1
    return cards + required


def is_two_card_combo(combo: dict) -> bool:
    """True when the combo is at most two specific cards in all
    (:func:`combo_piece_count`): the only kind the WotC sentence bars."""
    return combo_piece_count(combo) <= 2


def combo_bracket_floor(
    combo: dict, lookup: Optional[CardLookup] = None,
) -> int:
    """Lowest WotC bracket that permits a deck containing this combo.

    See the module comment for the mapping rationale. Non-game-ending
    combos return 1 (no pressure); a game-ending two-card combo returns 4
    whatever its speed; a game-ending 3+-card combo returns 3; a two-card
    lock returns 4 and a longer lock 1.

    "Two-card" is read from :func:`combo_piece_count` since 2026-12-27:
    two named cards plus a required third card is a three-card combo.

    WHY SPEED NO LONGER MATTERS (2026-12-19): WotC's Commander Brackets
    update of 2026-12-14 removed "before turn six" from the two-card
    combo rule, so the late-game B3 allowance this function used to grant
    (combined mana value >= ``_LATE_GAME_COMBO_MV``) does not exist any
    more. ``lookup`` is accepted and ignored so existing callers keep
    working; a cold cache can no longer change the answer either.
    """
    from .bracket_rules import MULTI_CARD_COMBO_FLOOR, TWO_CARD_COMBO_FLOOR
    two_card = is_two_card_combo(combo)
    if not is_game_ending(combo):
        # 2026-12-26: a two-card LOCK is barred in Brackets 1-3 by the
        # same sentence as a loop or a win. A 3+-card lock floors
        # nothing: the sentence names two-card combos only.
        if creates_lock(combo) and two_card:
            return TWO_CARD_COMBO_FLOOR
        return 1
    if not two_card:
        return MULTI_CARD_COMBO_FLOOR
    return TWO_CARD_COMBO_FLOOR


def one_piece_away(deck_text: str, combos: list[dict] | None = None,
                   *, lookup: Optional[CardLookup] = None) -> list[dict]:
    """Combos the deck is EXACTLY one card short of, most popular first.

    WHY THIS EXISTS: ``detect_combos_in_deck`` answers "do I have this
    combo" — a fact about a deck that is already built. The actionable
    question for an advisor is "am I ONE CARD away", because that names a
    specific card to add (or, for a low-bracket deck, a specific card to
    keep OUT). Exactly-one-missing is the only useful cut: zero missing is
    already reported by ``detect_combos_in_deck``, and two-plus missing is a
    suggestion to rebuild, not a card recommendation.

    Each row is machine-readable and self-contained so a card-scoring
    formula can consume it without re-deriving anything::

        {
          "missing": "Demonic Consultation",   # the single card to add
          "have": ["Thassa's Oracle"],         # pieces already in the deck
          "cards": [...],                      # the full combo, as listed
          "produces": "Win the game",
          "popularity": 314670,                # 0 when the DB has none
          "bracket_floor": 4,                  # floor IF completed
        }

    ``bracket_floor`` is the floor the deck WOULD take on by adding
    ``missing`` — carried so a B2 deck gets warned ("this would floor you at
    B4") off the same row a B4 deck gets tempted by. It is computed by
    :func:`combo_bracket_floor` (speed-independent since 2026-12-19;
    ``lookup`` is passed through for signature compatibility only).

    Sorted by popularity descending (matching ``detect_combos_in_deck``) so
    the most-played, most-likely-intended lines surface first. Pure-offline;
    never raises on a weird decklist beyond what the deck parser does.
    """
    from .deck_library_analyzer import iter_deck_cards
    have = deck_name_keys(name for _qty, name in iter_deck_cards(deck_text))
    pool = combos if combos is not None else load_combos()
    resolver = lookup or _cached_scryfall
    out: list[dict] = []
    for combo in _rows_sharing_a_card(pool, have, every_card_needed=False):
        cards = combo.get("cards") or []
        # Same >= 2 guard detect_combos_in_deck applies: a 1-card "combo" is
        # a data artifact, and "one piece away" from it is just "you don't
        # own a card", which is not a combo suggestion.
        if len(cards) < 2:
            continue
        missing = [c for c in cards if not in_deck_keys(c, have)]
        if len(missing) != 1:
            continue
        out.append({
            "missing": missing[0],
            "have": [c for c in cards if in_deck_keys(c, have)],
            "cards": list(cards),
            "produces": combo.get("produces", "combo"),
            "popularity": combo.get("popularity", 0) or 0,
            "bracket_floor": combo_bracket_floor(combo, lookup=resolver),
        })
    out.sort(key=lambda r: r["popularity"], reverse=True)
    return out


def assess_deck_brackets(deck_text: str, bracket: int,
                         combos: list[dict] | None = None) -> dict:
    """Assess a deck's detected combos against a target ``bracket``.

    Returns:
      ``combos``               — every detected combo, each annotated with
                                 ``bracket_floor`` + ``game_ending``
      ``recommended_bracket``  — max floor across detected combos (1 if none);
                                 the lowest bracket the deck's combos justify
      ``violations``           — combos whose floor > target bracket (i.e. the
                                 combos that push the deck above its declared
                                 bracket); empty when the deck is within bracket
      ``within_bracket``       — True when there are no violations

    Pure-offline (uses the cached/fallback combo DB). The target bracket is
    typically the ``[B<n>]`` suffix the rest of the pipeline already parses.
    """
    found = detect_combos_in_deck(deck_text, combos=combos)
    annotated: list[dict] = []
    recommended = 1
    violations: list[dict] = []
    for c in found:
        floor = combo_bracket_floor(c)
        item = {**c, "bracket_floor": floor, "game_ending": is_game_ending(c)}
        annotated.append(item)
        recommended = max(recommended, floor)
        if floor > bracket:
            violations.append(item)
    return {
        "combos": annotated,
        "recommended_bracket": recommended,
        "violations": violations,
        "within_bracket": not violations,
    }


def refresh_combos(top_n: int = 1500, page_size: int = 500,
                   out_path: Path | None = None,
                   _opener=None) -> int:
    """Fetch the top-N most popular combos from Commander Spellbook's
    backend (paginated, ordering=-popularity) and write a compact
    ``data/combos.json``. Returns the count written. ``_opener`` is
    injectable for tests (defaults to urllib)."""
    def _default_opener(url: str) -> bytes:
        # Imported here, not at the top of the module: urllib.request
        # pulls in http.client, email and ssl (35 to 45 ms), and only a
        # --refresh ever makes a request from this module.
        import urllib.request
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT,
                          "Accept": "application/json"})
        # `with` so the response socket is closed promptly (the lambda
        # form leaked it until GC — every other urlopen here uses `with`).
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()

    opener = _opener or _default_opener
    url = f"{SPELLBOOK_API}?ordering=-popularity&limit={page_size}"
    collected: list[dict] = []
    while url and len(collected) < top_n:
        payload = json.loads(opener(url))
        for r in payload.get("results", []):
            cards = [u["card"]["name"] for u in (r.get("uses") or [])
                     if u.get("card", {}).get("name")]
            if len(cards) < 2:
                continue
            produces = [p["feature"]["name"] for p in (r.get("produces") or [])
                        if p.get("feature", {}).get("name")]
            entry = {
                "cards": cards,
                "produces": "; ".join(produces) or "combo",
                "popularity": r.get("popularity") or 0,
                "identity": r.get("identity"),
            }
            # 2026-12-22: Spellbook's "requires" are pieces the combo needs
            # beyond its named cards ("a permanent that can be cast using
            # {C}"). Dropping them made Hullbreaker Horror + Sol Ring look
            # like a two-card loop; it needs a third card in hand.
            requires = [
                {"name": t.get("name"),
                 "query": t.get("scryfallQuery") or "",
                 "quantity": q.get("quantity") or 1,
                 "zones": q.get("zoneLocations") or []}
                for q in (r.get("requires") or [])
                for t in [q.get("template") or {}] if t.get("name")
            ]
            if requires:
                entry["requires"] = requires
            pre = (r.get("easyPrerequisites") or "").strip()
            if pre:
                entry["prerequisites"] = pre
            collected.append(entry)
            if len(collected) >= top_n:
                break
        url = payload.get("next")
        time.sleep(0.3)

    out = out_path or COMBO_DATA_PATH
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "source": "commanderspellbook.com",
        "count": len(collected),
        "combos": collected,
    }), encoding="utf-8")
    return len(collected)


def main(argv=None) -> int:
    """``commander-combos`` — detect combos in a deck, or refresh the DB."""
    import argparse
    p = argparse.ArgumentParser(
        prog="commander-combos",
        description="Detect infinite combos in a .dck, or refresh the combo "
                    "DB from Commander Spellbook.")
    p.add_argument("--deck", type=Path, help="Detect combos in this .dck.")
    p.add_argument("--refresh", action="store_true",
                   help="Refresh data/combos.json from Commander Spellbook.")
    p.add_argument("--top-n", type=int, default=1500)
    args = p.parse_args(argv)

    if args.refresh:
        n = refresh_combos(top_n=args.top_n)
        print(f"refreshed combo DB: {n} combos -> {COMBO_DATA_PATH}")
        return 0
    if args.deck:
        if not args.deck.exists():
            print(f"ERROR: deck not found: {args.deck}")
            return 2
        from .dck_utils import read_deck_text
        found = detect_combos_in_deck(read_deck_text(args.deck))
        src = "data/combos.json" if COMBO_DATA_PATH.exists() else "fallback list"
        print(f"combos found in {args.deck.name} (DB: {src}): {len(found)}")
        for c in found:
            print(f"  - {' + '.join(c['cards'])}  =>  {c.get('produces','combo')}")
        return 0
    p.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
