"""FP-006 backend prep — the data feed the eventual UI dashboard
consumes.

The user's UI mockup decomposes a deck-detail page into seven
panels (commander hero, stat tiles, mana curve, categories,
suggested adds, theme tags, deck progress). This module builds the
single dict the front-end will request — `build_dashboard(deck_path)`
returns everything panel-ready in one shot.

Public API:

    from commander_builder.deck_dashboard import build_dashboard

    data = build_dashboard(deck_path, bracket=3)
    # → {
    #     "commander": {"name": ..., "type_line": ..., "color_identity": [...]},
    #     "deck_progress": {"current": 99, "target": 100},
    #     "stat_tiles": {"avg_cmc": 2.84, "lands": 37,
    #                    "power_level": 7, "est_price_usd": 284.0,
    #                    "n_priced_cards": 60,   # NON-LAND cards priced
    #                    "n_unpriced_cards": 2,
    #                    "unpriced_cards": [{"name": ..., "qty": 1,
    #                                        "reason": ...}],
    #                    "price_partial": True},
    #     "mana_curve": [(0, 4), (1, 11), (2, 17), ...],
    #     "categories": {"ramp": 12, "draw": 10, "removal": 8, ...},
    #     "theme_tags": ["Landfall", "Counters"],
    #     "suggested_adds": [
    #         {"card": "Lotus Cobra", "match_pct": 98,
    #          "rationale": "Mana on landfall — accelerates Omnath...",
    #          "price_usd": 8.0},
    #         ...
    #     ],
    #   }

Backend prerequisites this module addresses (per FP-006 in
FUTURE_PLANS.md):

- Price field — projects ``prices.usd`` from Scryfall responses.
  Aggregated to ``est_price_usd`` for the deck-total stat tile.
- Expanded role taxonomy — adds ``land_payoff`` and ``win_condition``
  detection to the existing ``staples.classify_role`` set.
- Power-level heuristic — derived from average CMC + game-changer
  count + archetype + bracket fit.
- Match% on suggestions — combines synergy% + inclusion% from
  ``improvement_advisor`` into a single 0..100 score.

Honest scope: this is the *data shape*. The Flask routes that serve
it and the HTML/CSS that renders it are still future work
(remaining ~14h of FP-006 per the canonical spec).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from . import bracket_rules as _bracket_rules
from . import dck_utils  # R3 W-04: the one tolerant .dck reader
from .archetype import classify as _classify_archetype_path
from .card_text import text_and_types
from .mana_cost import front_mana_cost, mana_value as _cost_mana_value
from .price_status import REASON_NO_PRICES, price_status, report_unpriced
from .scryfall_client import lookup_card, _parse_commander_names_from_dck
from .staples import (
    UNIVERSAL_STAPLES_LC,
    # ``classify_role_extended`` and its underlying pattern lists are
    # the canonical role classifier — imported here so the dashboard
    # Categories panel and the advisor's role-tagger share one entry
    # point. Re-exported below for backward compat with tests that
    # imported these names directly from ``deck_dashboard``.
    classify_role_extended,
    _LAND_PAYOFF_PATTERNS,
    _WIN_CONDITION_PATTERNS,
    detect_tribal_type,
    front_types,
)


# Categories we surface in the UI's "Categories" panel, in display order.
DISPLAY_CATEGORIES = (
    "ramp", "draw", "removal", "wipe", "land_payoff", "win_condition",
)


# Re-exports so ``from commander_builder.deck_dashboard import
# classify_role_extended`` (the original location before the
# 2026-05-13 consolidation) keeps working. The canonical home is
# now ``commander_builder.staples``.
__all__ = [
    "classify_role_extended",
    "_LAND_PAYOFF_PATTERNS",
    "_WIN_CONDITION_PATTERNS",
    "DISPLAY_CATEGORIES",
]


# --- Price extraction --------------------------------------------------

def _extract_price_usd(card_data: dict | None) -> Optional[float]:
    """Pull ``prices.usd`` from a Scryfall card dict. Returns None when
    Scryfall didn't return a price (digital-only cards, just-released
    sets) — caller treats absent prices as 0 for aggregation.

    Delegates to ``price_status`` (2026-09-09) so the tile and the
    web pricing helpers agree on what "unpriced" means; the tile loop
    below reads the reason too so it can NAME the unpriced cards."""
    return price_status(card_data)[0]


# --- Power-level heuristic --------------------------------------------

# Game Changers from commander_builder.game_changers (rough proxy for
# strong cards). When present in the deck, push the power level up.
def _count_game_changers(card_names: list[str]) -> int:
    """Count how many of ``card_names`` appear on Wizards' Game
    Changers list.

    Earlier versions of this function tried to import a
    ``GAME_CHANGERS`` constant that doesn't exist on the module —
    the public API is ``load_game_changers()``, which returns a
    set. The old import-error path silently returned 0 for every
    deck, breaking the bracket heuristic + the dashboard tile.

    Also filters out universal staples (Sol Ring, Arcane Signet,
    Command Tower) which are GC-listed but appear in essentially
    every deck. Counting them produces noisy "3 game changers"
    readings on otherwise vanilla bracket-3 decks and breaks the
    bracket Game-Changer-cap warnings' signal-to-noise ratio.
    """
    try:
        from .game_changers import load_game_changers
        gc_set = load_game_changers()
    except Exception:
        return 0
    # Strip universal staples from the GC set used for counting —
    # they're on Wizards' list but represent baseline ramp/fixing,
    # not "this deck is powered up." UNIVERSAL_STAPLES_LC is the
    # canonical set already shared with improvement_advisor + meta_test.
    try:
        from .staples import UNIVERSAL_STAPLES_LC
        lc_filter = set(UNIVERSAL_STAPLES_LC)
    except Exception:
        lc_filter = set()
    counted = {gc for gc in gc_set if gc.lower() not in lc_filter}
    lower = {n.lower() for n in card_names}
    return sum(1 for gc in counted if gc.lower() in lower)


# Wizards' official Commander Bracket system (replaced the old 1-10
# power level scale). 2026-12-19: names and limits are read from
# ``bracket_rules`` (WotC update of 2026-12-14 — Exhibition /
# Battlecruiser / Clash / High-Power / Unlimited; before that date this
# dict said Core / Upgraded / Optimized / cEDH for 2-5).
BRACKET_NAMES = dict(_bracket_rules.BRACKET_NAMES)


def _power_bracket(
    avg_cmc: float,
    n_game_changers: int,
    bracket: Optional[int],
    archetype: Optional[str] = None,
    n_fast_mana: int = 0,
) -> int:
    """Heuristic Commander Bracket (1..5).

    Inputs:
    - avg_cmc — lower curves push toward higher brackets.
    - n_game_changers — count of cards on the official Game Changers
      list. Brackets 1-2 allow none, 3 up to three, 4 up to six, 5 is
      uncapped (``bracket_rules``, rules of 2026-12-14).
    - n_fast_mana — how many of those are Permanent Fast Mana (none
      allowed in bracket 3, three in bracket 4).
    - bracket — when explicitly set by the user, anchors the result.
    - archetype — combo / stax tendencies nudge the score.

    Returns an int in [1, 5]. Heuristic-only — Wizards' system has
    a hard "Game Changers" check the user is responsible for; we
    surface a best-guess so the dashboard tile is informative.
    """
    # Game-changer count is the dominant signal under the Wizards rules.
    # 0 GCs and reasonable curve → bracket 2-3.
    # 1+ GCs → the lowest bracket whose limits admit them (2026-12-19:
    # 1-3 → Clash; 4-6, or any Permanent Fast Mana → High-Power; 7+ or
    # 4+ fast mana → Unlimited. The old guess was "3+ GCs → bracket 4",
    # which contradicted the rule that three is a legal bracket-3 deck).
    if n_game_changers >= 1:
        guess = _bracket_rules.lowest_bracket_for(n_game_changers, n_fast_mana)
    elif avg_cmc <= 2.6:
        guess = 3  # tight curve, no GCs → upper Battlecruiser / lower Clash
    elif avg_cmc <= 3.4:
        guess = 2  # standard Battlecruiser deck
    else:
        guess = 1  # high-curve casual / Exhibition

    # Archetype nudges — only push UP, never down (combo decks are
    # almost always at least bracket 3 even without GCs in our list).
    if archetype:
        if "combo" in archetype.lower() and guess < 4:
            guess += 1
        elif "stax" in archetype.lower() and guess < 3:
            guess = 3

    # User-supplied bracket trumps the heuristic — this is the
    # bracket the deck declares it's playing at.
    if bracket and 1 <= bracket <= 5:
        return bracket

    return max(1, min(5, guess))


# --- Match% scoring for suggestions ------------------------------------

def match_score(
    inclusion_pct: float, synergy_pct: float = 0.0,
    rank_in_list: int = 0,
) -> int:
    """Combine inclusion% + synergy% into a single 0..100 match score
    for the UI's "Suggested adds" panel.

    Heuristic:
    - inclusion% is the base (50% inclusion → 50 base points)
    - synergy% is a bonus capped at +20pp
    - top-of-list bonus: rank 0 gets +5, rank 1 gets +3, etc.
      (encourages the UI to show a clear "best match" gradient)

    Returns an integer 1..100 for the green/yellow/amber pill display.
    """
    base = inclusion_pct  # 0..100
    syn = min(synergy_pct, 20.0)
    rank_bonus = max(0, 5 - rank_in_list) if rank_in_list >= 0 else 0
    raw = base + syn + rank_bonus
    return max(1, min(100, round(raw)))


# --- Deck reading helpers ----------------------------------------------

def _read_main_with_quantities(deck_path: Path) -> list[tuple[str, int]]:
    """Parse the [Main] section, returning (name, qty) pairs.

    Goes through the shared card-line parser (``dck_utils``). The regex
    that used to be here kept Forge's foil marker on the name
    (``Rhystic Study+``), so a foil card was never matched against the
    Game Changers list, the ban list, prices or card data."""
    if not deck_path.exists():
        return []
    return [
        (name, qty) for qty, name in
        dck_utils.iter_main_cards(dck_utils.read_deck_text(deck_path))
    ]


# --- Top-level dashboard builder --------------------------------------

@dataclass
class DashboardData:
    """The single dict the UI will consume per page load."""
    commander: dict = field(default_factory=dict)
    deck_progress: dict = field(default_factory=dict)
    stat_tiles: dict = field(default_factory=dict)
    mana_curve: list[tuple[int, int]] = field(default_factory=list)
    categories: dict[str, int] = field(default_factory=dict)
    theme_tags: list[str] = field(default_factory=list)
    suggested_adds: list[dict] = field(default_factory=list)
    # Per-deck legality + brackets-fit banner data. Lets the UI
    # surface "All cards legal in Commander" / "X illegal cards" /
    # "Y game changers (bracket 4+)" without an extra API call.
    legality: dict = field(default_factory=dict)
    # Moxfield URL parsed from the deck's `Moxfield=<publicId>`
    # metadata line. None when the deck wasn't imported from
    # Moxfield (manually pasted, etc).
    moxfield_url: Optional[str] = None
    # Explainable bracket estimate (ManaFoundry parity) — the
    # ``bracket_estimator.estimate_bracket`` result dict: estimate,
    # floor, confidence, reasons, signals, declared, mismatch. The UI
    # renders "Estimated bracket: N — declared M" with expandable
    # reasons under the Bracket tile. None only when the estimator's
    # inputs couldn't be assembled (fail-quiet, same contract as the
    # legality/salt probes).
    bracket_estimate: Optional[dict] = None

    def to_dict(self) -> dict:
        return asdict(self)


def build_dashboard(
    deck_path: Path,
    bracket: Optional[int] = None,
    suggested: Optional[list[dict]] = None,
) -> DashboardData:
    """Build the full UI-feed for one deck.

    ``suggested`` is the list of ``{card, inclusion_pct, synergy_pct,
    rationale, price_usd}`` dicts the advisor produced. When None,
    the suggested_adds panel comes back empty — the UI can then call
    ``improvement_advisor.advise()`` separately and re-merge.
    """
    main_with_qty = _read_main_with_quantities(deck_path)
    deck_card_names = [n for n, _ in main_with_qty]
    total_main = sum(q for _, q in main_with_qty)

    # Commander section. The lookup is guarded with the SAME degrade
    # contract the per-card loop below uses: a Scryfall outage (429,
    # 5xx, URLError) yields ``commander_data = None``, which downstream
    # renders the honest "name known, details unavailable" tile —
    # empty ``type_line`` / ``color_identity``, byte-identical to the
    # shape an unresolvable commander name has always produced. One
    # loud log line (same format as the legality / salt / bracket
    # probes) so an empty commander tile is traceable to its cause.
    # Before this guard the exception escaped ``build_dashboard`` and
    # turned /api/dashboard and /api/dashboard/core into a 500 — the
    # whole page died for one uncached card.
    commander_names = _parse_commander_names_from_dck(deck_path)
    primary_commander = commander_names[0] if commander_names else ""
    commander_data = None
    if primary_commander:
        try:
            commander_data = lookup_card(primary_commander)
        except Exception as exc:  # noqa: BLE001 — dashboard must not fail on commander lookup
            print(
                f"[dashboard] commander lookup failed for "
                f"{primary_commander!r} "
                f"({type(exc).__name__}: {exc}); skipping",
                flush=True,
            )
    color_identity = []
    if commander_data:
        color_identity = list(commander_data.get("color_identity") or [])

    # Stat tiles: avg_cmc, lands, power_level, est_price_usd.
    # The average mana value is a running sum and a count. It used to be
    # a list holding one entry per COPY, so a deck line such as
    # "999999999 Sol Ring" allocated a list of that length (gigabytes).
    cmc_sum = 0.0
    cmc_count = 0
    lands = 0
    total_price = 0.0
    cards_with_price = 0
    # Cards that contributed nothing to the total, with the reason —
    # surfaced on the tile as "N unpriced (partial)" so a snapshot
    # with no prices block (the shared dir's trimmed schema, audit open
    # bug 2) can no longer shorten the total silently. Lands are
    # excluded from the tile's price math above and are therefore not
    # counted here either.
    cards_without_price = 0
    unpriced_cards: list[dict] = []
    role_counts: dict[str, int] = {}
    curve_buckets: dict[int, int] = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0}
    # Per-deck creature-subtype frequency. We piggyback on the main
    # iteration so the tribal detection doesn't cost an extra
    # Scryfall round-trip. Each card's type_line contributes its
    # subtypes (Creature — Dragon Wizard → +1 to Dragon, +1 to
    # Wizard) so a deck with 20 Dragons surfaces "Dragon" even when
    # the commander itself isn't explicitly tribal (e.g. a 5-color
    # goodstuff commander running a Dragon package).
    subtype_counts: dict[str, int] = {}
    for name, qty in main_with_qty:
        try:
            data = lookup_card(name)
        except Exception:
            data = None
        # Lands count
        # Every face's text and a type line built from the faces when
        # the top level has none (``card_text``): a double-faced card
        # stored without merged text had no role here.
        oracle_text, type_line = text_and_types(data)
        # A card is a land when its FRONT face is one. "Sorcery // Land"
        # (Sea Gate Restoration) is a seven-mana spell: read as a land it
        # was left out of the average mana value and the curve.
        is_land = "land" in front_types(type_line)
        if is_land:
            lands += qty
            # R4-FU A-11 (2026-10-02): lands stay out of the tile's price
            # math (pricing them is a product change), but a land whose
            # snapshot carries NO prices block is the trimmed-schema
            # signal the partial flag exists for — before this it was
            # skipped here before the price step and ``price_partial``
            # read False "by construction" while ``price_deck_text``
            # (which prices lands) said partial for the same deck.
            land_price, land_reason = price_status(data)
            if land_price is None and land_reason == REASON_NO_PRICES:
                cards_without_price += qty
                unpriced_cards.append(
                    {"name": name, "qty": qty, "reason": land_reason},
                )
            continue
        # CMC bucketing for non-lands.
        cmc = (data or {}).get("cmc") if data else None
        if cmc is None and data and front_mana_cost(data):
            # No mana value on the record: count the front face's printed
            # cost with the shared reader (``mana_cost``).
            cmc = _cost_mana_value(front_mana_cost(data))
        if cmc is not None:
            try:
                cmc_val = float(cmc)
            except (TypeError, ValueError):
                cmc_val = 0.0
            cmc_sum += cmc_val * qty
            cmc_count += qty
            bucket = int(cmc_val) if cmc_val < 6 else 6
            curve_buckets[bucket] = curve_buckets.get(bucket, 0) + qty
        # Price.
        price, unpriced_reason = price_status(data)
        if price is not None:
            total_price += price * qty
            cards_with_price += qty
        else:
            cards_without_price += qty
            unpriced_cards.append(
                {"name": name, "qty": qty, "reason": unpriced_reason},
            )
        # Role classification.
        if not is_land:
            role = classify_role_extended(oracle_text, type_line)
            if role in DISPLAY_CATEGORIES:
                role_counts[role] = role_counts.get(role, 0) + qty
        # Tribal-subtype counting: extract creature subtypes from
        # the type_line. Scryfall renders these as "Creature —
        # Dragon Wizard"; everything after the em-dash is a list
        # of subtypes separated by spaces. We only count creatures
        # (and tribal-instant/sorcery cards) because their subtype
        # IS the tribe we care about. Non-creature types
        # (Artifact — Equipment, Enchantment — Aura) don't carry
        # tribal signal.
        if "creature" in (type_line or "").lower() and "—" in type_line:
            try:
                subtypes_raw = type_line.split("—", 1)[1].strip()
                for sub in subtypes_raw.split():
                    subtype_counts[sub] = subtype_counts.get(sub, 0) + qty
            except (IndexError, AttributeError):
                pass

    report_unpriced(unpriced_cards, where="dashboard tile")

    avg_cmc = round(cmc_sum / cmc_count, 2) if cmc_count else 0.0
    # The commander is part of the deck: a Game Changer in the command
    # zone counts toward the bracket limits like one in the 99. Counting
    # the mainboard alone under-read the bracket of exactly the decks
    # whose commander is the strongest card in them.
    gc_names = list(dict.fromkeys(list(commander_names) + deck_card_names))
    n_game_changers = _count_game_changers(gc_names)
    try:
        archetype = _classify_archetype_path(deck_path)
    except Exception:
        archetype = "unknown"

    # Theme tags — archetype + dominant tribal type (if any).
    theme_tags: list[str] = []
    if archetype and archetype != "unknown":
        theme_tags.append(archetype.title())
    # Tribal detection: prefer the commander's oracle-text signal
    # (Lathliss, The Ur-Dragon, Edgar Markov explicitly name their
    # tribe) and fall back to deck creature-subtype frequency for
    # generic commanders running tribal packages. The fallback
    # threshold (≥6 of the same subtype) is conservative — random
    # creature decks won't get spuriously tagged, but a real tribal
    # deck (typically 15-25 of one tribe) easily clears it.
    #
    # The 2026-05-13 chrome audit caught the Ur-Dragon deck showing
    # only "Aggro" in its theme pills, no "Dragon" — the dashboard's
    # theme aggregator only used the archetype classifier and
    # ignored the (already-implemented) ``detect_tribal_type``
    # helper. This wires it in.
    tribe: Optional[str] = None
    if commander_data:
        tribe = detect_tribal_type(*text_and_types(commander_data))
    if not tribe and subtype_counts:
        # Pick the canonical tribe with the most deck-creature
        # representation. Canonical-list filtering rules out
        # non-tribal subtype noise ("Bear", "Soldier" technically
        # match but rarely indicate intentional tribal builds).
        from .staples import _CANONICAL_TRIBAL_TYPES
        best_tribe = None
        best_count = 0
        for canonical in _CANONICAL_TRIBAL_TYPES:
            count = subtype_counts.get(canonical, 0)
            if count > best_count:
                best_count = count
                best_tribe = canonical
        if best_count >= 6:
            tribe = best_tribe
    if tribe:
        # Append as "<Tribe> tribal" so it's distinct from archetype
        # tags (Aggro / Combo / Control / Midrange). The UI styling
        # for tribal pills can branch on the trailing word if it
        # wants to highlight tribal decks specifically.
        theme_tags.append(f"{tribe} tribal")

    # Categories panel — guarantee every UI slot is present (zeros OK).
    categories = {cat: role_counts.get(cat, 0) for cat in DISPLAY_CATEGORIES}

    # Suggested adds — match% + price for each.
    sug: list[dict] = []
    if suggested:
        for i, s in enumerate(suggested):
            card_name = s.get("card", "")
            inclusion = float(s.get("inclusion_pct") or 0)
            synergy = float(s.get("synergy_pct") or 0)
            price = s.get("price_usd")
            if price is None:
                try:
                    data = lookup_card(card_name)
                    price = _extract_price_usd(data)
                except Exception:
                    price = None
            sug.append({
                "card": card_name,
                "match_pct": match_score(inclusion, synergy, rank_in_list=i),
                "rationale": s.get("rationale") or s.get("reason") or "",
                "price_usd": round(price, 2) if price is not None else None,
            })

    mana_curve = sorted(curve_buckets.items())

    # --- Legality banner data + Moxfield URL ----------------------------
    # Pull the (Moxfield publicId) metadata line if present.
    moxfield_url: Optional[str] = None
    try:
        text = dck_utils.read_deck_text(deck_path)
        m = re.search(r"^Moxfield=(.+)$", text, re.MULTILINE)
        if m:
            mox_id = m.group(1).strip()
            moxfield_url = f"https://moxfield.com/decks/{mox_id}"
    except OSError:
        pass

    # Cross-reference deck names against the Game Changers list and the
    # Commander ban status of each card.
    in_deck_gcs: list[str] = []
    illegal: list[str] = []
    # Cards whose ban status could not be read. Until proven otherwise
    # that is every card: "all legal" is only said of a deck that was
    # checked in full.
    legality_names = list(dict.fromkeys(list(commander_names) + deck_card_names))
    unverified_cards: list[str] = sorted(legality_names)
    try:
        from .game_changers import load_game_changers
        from .staples import UNIVERSAL_STAPLES_LC
        gc_set = load_game_changers()
        # Match the bracket-tile filter so the banner pill and the
        # bracket sub-line agree on the count. Membership is
        # case-folded to match _count_game_changers above — that
        # helper lower-cases both sides, so an exact-case check here
        # made the legality banner and the bracket tile disagree on
        # the same page whenever a deck line's casing differed from
        # the GC list's canonical casing. Displayed names keep the
        # deck line's original casing.
        gc_lc = {g.lower() for g in gc_set}
        in_deck_gcs = sorted({
            n for n in gc_names
            if n.lower() in gc_lc and n.lower() not in UNIVERSAL_STAPLES_LC
        })
    except Exception as exc:  # noqa: BLE001 — dashboard must not fail on legality probes
        # WotC game-changers CDN is occasionally flaky; logging
        # surfaces the cause when in_deck_gcs comes back empty
        # without forcing a dashboard 500.
        print(
            f"[dashboard] game-changers lookup failed "
            f"({type(exc).__name__}: {exc}); skipping",
            flush=True,
        )
    try:
        # The same check /api/deck_audit runs (web/routes_decks.py):
        # ``legalities.commander`` of each card's local snapshot, never the
        # network (this runs inside a web request). This used to read
        # ``doctor.BANNED_IN_COMMANDER``, a name that exists nowhere, so
        # the list was always empty and every deck read "all legal".
        from .deck_legality import scan_banned
        scan = scan_banned(
            legality_names,
            lookup=lambda card: lookup_card(card, cache_only=True))
        if scan is not None:
            illegal = list(scan.banned)
            unverified_cards = list(scan.unverified)
    except Exception as exc:  # noqa: BLE001 — dashboard must not fail on legality probes
        print(
            f"[dashboard] banned-list probe failed "
            f"({type(exc).__name__}: {exc}); skipping",
            flush=True,
        )
    # Salt-list cross-reference. EDHREC's /top/salt page ranks the
    # cards opponents most dislike seeing across the table (Smothering
    # Tithe, Rhystic Study, Stasis, …). A B1-B3 deck running many
    # top-salt picks is the kind of mismatch a quick glance should
    # catch — UI shows it as a pill below the categories grid.
    salt_in_deck: list[dict] = []
    try:
        from .edhrec_client import fetch_salt_list
        salt_map = fetch_salt_list()
        if salt_map:
            for n in deck_card_names:
                score = salt_map.get(n.lower())
                if score is not None:
                    salt_in_deck.append({"name": n, "score": score})
            salt_in_deck.sort(key=lambda r: r["score"], reverse=True)
    except Exception as exc:  # noqa: BLE001 — dashboard must not fail on salt probe
        print(
            f"[dashboard] salt-list probe failed "
            f"({type(exc).__name__}: {exc}); skipping",
            flush=True,
        )
    # Total cards = main + commander section. Commander legality
    # requires exactly 100. Surface deficits in the banner so the
    # user sees "deck is short by N" before running an audit /
    # propose-swap that would otherwise produce illegal A/B inputs.
    deck_total = total_main + len(commander_names)
    legality = {
        "in_deck_game_changers": in_deck_gcs,
        "n_game_changers": len(in_deck_gcs),
        # 2026-12-19 (rules of 2026-12-14): each in-deck Game Changer's
        # category, the Permanent Fast Mana subset, and the declared
        # bracket's breaches BY NAME ("Gaea's Cradle is Permanent Fast
        # Mana — not allowed in Bracket 3 since 2026-12-14").
        **_bracket_rules.legality_fields(bracket, in_deck_gcs),
        "illegal_cards": illegal,
        "n_illegal": len(illegal),
        # Cards with no readable ban status in the local snapshots. A deck
        # with any of these is not vouched for: ``all_legal`` is False.
        "unverified_cards": unverified_cards,
        "n_unverified": len(unverified_cards),
        "all_legal": not illegal and not unverified_cards,
        "deck_total": deck_total,
        "deck_target": 100,
        "deck_size_ok": deck_total == 100,
        "salt_cards_count": len(salt_in_deck),
        "salt_cards": salt_in_deck[:10],
    }

    # Explainable bracket estimate (ManaFoundry parity). Runs the
    # rule-based estimator with the context this builder already
    # computed (avg CMC + archetype) so the curve/archetype signals
    # fire without extra Scryfall round-trips. ``bracket`` here is the
    # user's DECLARED bracket (filename [Bn] tag or explicit query
    # param) — exactly what the estimator compares against for the
    # mismatch flag. Fail-quiet: estimate_bracket never raises by
    # contract, but the deck read is guarded anyway.
    bracket_estimate: Optional[dict] = None
    try:
        from .bracket_estimator import estimate_bracket
        bracket_estimate = estimate_bracket(
            dck_utils.read_deck_text(deck_path),
            declared=bracket,
            avg_cmc=avg_cmc or None,
            archetype=archetype if archetype != "unknown" else None,
        )
    except Exception as exc:  # noqa: BLE001 — dashboard must not fail on estimate
        print(
            f"[dashboard] bracket estimate failed "
            f"({type(exc).__name__}: {exc}); skipping",
            flush=True,
        )

    # One call per meaning, the same inputs for both. ``bracket`` used to
    # leave out the Permanent Fast Mana count that ``inferred_bracket``
    # passed, so an untagged deck could show two different guesses.
    n_fast_mana = len(legality["permanent_fast_mana"])
    tile_bracket = _power_bracket(
        avg_cmc, n_game_changers, bracket, archetype, n_fast_mana=n_fast_mana)
    inferred_bracket = _power_bracket(
        avg_cmc, n_game_changers, None, archetype, n_fast_mana=n_fast_mana)

    return DashboardData(
        commander={
            "name": primary_commander,
            "type_line": (commander_data or {}).get("type_line", ""),
            "color_identity": color_identity,
        },
        deck_progress={
            "current": total_main + len(commander_names),
            "target": 100,  # standard Commander 100-card constraint
        },
        stat_tiles={
            "avg_cmc": avg_cmc,
            "lands": lands,
            # Wizards' official Commander Bracket (1..5). Replaces the
            # old 1..10 power-level scale. Both keys are emitted for
            # backwards-compat with any client still reading
            # `power_level` — both contain the same bracket integer.
            "bracket": tile_bracket,
            "bracket_name": BRACKET_NAMES.get(tile_bracket, "Unknown"),
            "power_level": tile_bracket,
            # Heuristic guess in isolation — what the deck *looks like*
            # without the user's declared override. UI can compare to
            # `bracket` and warn if they diverge (e.g. user declared
            # B3 but the deck has 5 game-changers and goldfishes like
            # B4). Stable shape: always set, even when bracket is also
            # the heuristic's value.
            "inferred_bracket": inferred_bracket,
            "n_game_changers": n_game_changers,
            "est_price_usd": round(total_price, 2),
            # Non-land cards only (lands are excluded from the tile's price
            # math above); the UI labels it "N priced non-land cards".
            "n_priced_cards": cards_with_price,
            # Partial-total signal (2026-09-09): the UI labels the tile
            # "partial" and lists these names when any is unpriced.
            "n_unpriced_cards": cards_without_price,
            "unpriced_cards": unpriced_cards,
            "price_partial": cards_without_price > 0,
        },
        mana_curve=mana_curve,
        categories=categories,
        theme_tags=theme_tags,
        suggested_adds=sug,
        legality=legality,
        moxfield_url=moxfield_url,
        bracket_estimate=bracket_estimate,
    )
