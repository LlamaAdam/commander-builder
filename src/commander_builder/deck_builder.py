"""FP-014 — build-from-scratch deck assembly (commander → legal 99).

commander-builder is deliberately an *iteration engine* everywhere else: it
improves an EXISTING deck. This module is the first vertical slice of the
opposite direction (FP-014, docs/future-plans.md) — take a commander + a
target bracket and emit a complete, legal Commander deck: exactly 99 main +
1 commander, in-color, singleton.

WHERE THE COHERENCE COMES FROM (read this before trusting the output).
==============================================================
This first cut does NOT invent synergy. Its coherence is *borrowed* from
EDHREC's community aggregate:

  * Preferred path — ``edhrec_client.fetch_average_deck`` returns EDHREC's
    auto-generated "average deck" for the commander+bracket: a real,
    already-coherent ~99 assembled from thousands of published lists. We
    take its nonland cards verbatim as the deck's spine. THAT aggregate is
    the coherence — not anything computed here.

  * Fallback path — when no average deck is published (true for many
    commanders), we assemble a shell from the commander PAGE's top +
    high-synergy cards, filling toward ``staples.ROLE_TARGETS`` counts.
    This is a defensible pile, NOT a coherent deck — exactly the
    "legal-but-mediocre" first cut the FP-014 plan calls out. The
    downstream ``commander-improve`` loop is where that pile gets measured.

WHAT THE MANABASE DOES (FP-014.2 — the "hard 20%").
===================================================
  The manabase is color-source-aware (``deck_builder_manabase.py``). It
  KEEPS the seed average deck's own dual/fetch/utility lands (they're tuned
  for this commander), tops up fixing from the improvement-advisor's land
  tiers, and fills the rest with basics sized to hit a per-color SOURCE
  target derived from the spells' pip requirements (a Karsten-anchored
  model — see that module). The land COUNT comes from the curve, reconciled
  against the seed's own count. When card/land data can't be resolved the
  manabase degrades to a basics-only base (the FP-014.1 behavior).

WHAT IS DELIBERATELY DEFERRED.
==============================
  * FP-014.3 (owned-card preference): when a collection is supplied we apply
    only a MINIMAL owned-bias (keep owned cards first when we have to trim).
    Full owned-aware fill/substitution is future work.

The assembler reuses the shipped, tested substrate rather than re-deriving
it: ``enforce_color_identity`` for legality, ``count_main_cards`` +
``_pad_main_to_target`` for the main-size guard, ``dck_meta.rewrite_name`` for
the name-stamp invariant, and ``moxfield_import``'s filename/section
conventions so the dashboard/improve loop accept the output unchanged.

Fetchers and resolvers are injectable so tests run fully offline.
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import (
    corpus_themes,
    dck_meta,
    deck_builder_personalize as personalize,
    lift_analysis,
    staples as _staples,
)
from ._proposer_filters import enforce_color_identity
from .bracket_estimator import derive_signals, estimate_bracket
from .collection import load_collection, name_key, owns, parse_collection_lines
from .dck_utils import COMMANDER_DECK_SIZE, count_main_cards, main_target
from .edhrec_client import commander_slug
from .deck_builder_manabase import (
    ManabaseSummary,
    _parse_cost,
    build_manabase,
    pip_stats,
    target_land_count,
)
from .edhrec_client import fetch_average_deck, fetch_commander_page
from .mana_cost import front_mana_cost
from .moxfield_import import DECK_OUT_DIR, safe_filename
from .scryfall_client import lookup_card, normalize_color_identity
from .staples import (
    ROLE_TARGETS,
    classify_role_extended,
    detect_tribal_type,
    front_types,
    is_basic_land,
    role_bucket,
)
from .web.deck_text_ops import _pad_main_to_target

# Commander decks are exactly 100 cards TOTAL: the command zone plus the
# mainboard, i.e. the mainboard target is ``100 - commander_count`` — 99
# for a single commander, 98 for a partner pair. The assembler now handles
# BOTH: ``_assemble`` derives its per-build ``main_size`` from how many
# commanders it was given (``COMMANDER_DECK_SIZE - len(commanders)``), the
# same ``100 - commanders`` rule ``dck_utils.main_target`` reads off a
# rendered [Commander] section — the two derivations are cross-checked at
# emit time so a mis-rendered command zone can never ship. MAIN_SIZE stays
# as the module-level single-commander constant because that is what every
# pre-partner import site (and the CLI-summary tests) mean by it.
MAIN_SIZE = COMMANDER_DECK_SIZE - 1

# Land-count target when we can't read one off a seed. 37 is the midpoint of
# the 36-38 band the FP-014 plan cites for a "normal" two/three-color deck.
# When we seed from an average deck we instead MATCH that deck's own land
# count (see ``_count_lands``), which is a better per-commander signal than
# any fixed number.
DEFAULT_LAND_TARGET = 37

# WUBRG pip letter → the basic land that produces it. Colorless decks get
# Wastes (see ``_distribute_basics_by_pips``).
_BASIC_FOR_COLOR: dict[str, str] = {
    "W": "Plains",
    "U": "Island",
    "B": "Swamp",
    "R": "Mountain",
    "G": "Forest",
}

# Pull WUBRG symbols out of a Scryfall ``mana_cost`` string like
# ``{2}{W}{U}`` or the hybrid ``{W/U}``. A hybrid pip counts for BOTH of its
# colors — a coarse-but-honest weight for the basics split.
_PIP_RE = re.compile(r"[WUBRG]")


@dataclass
class BuildResult:
    """Everything ``main`` needs to report — text plus the provenance the
    ``.dck`` itself doesn't carry (which path built it, what got dropped)."""

    text: str
    name: str
    stem: str
    colors: str  # WUBRG string, "" colorless, or "?" when unresolved
    nonland_count: int
    land_count: int
    source: str  # "average-deck seed" | "commander-page fallback"
    dropped_off_color: list[str]
    manabase: ManabaseSummary  # per-color sources vs target (FP-014.2)

    # ---- FP-014 second cut: partner pairs ---------------------------------
    # None for a classic single-commander build (the overwhelmingly common
    # case — every pre-partner caller constructs BuildResult without this and
    # the default keeps them working). When set, the deck's command zone has
    # TWO cards and the mainboard target was 98, not 99.
    partner: Optional[str] = None

    # ---- FP-014.3 personalization provenance -----------------------------
    # Each is empty/None when its stage was disabled or made no change, so a
    # plain FP-014.1/2 build reports exactly as before. ``field`` defaults
    # keep the dataclass constructible without the new args (older callers
    # and the tests that build BuildResult by hand).
    bracket_target: int = 0             # the requested bracket.
    bracket_estimate: Optional[int] = None  # steer's final estimate (or None).
    lift_swaps: list[str] = field(default_factory=list)   # rationale strings.
    lift_skipped: Optional[str] = None  # why the lift stage was skipped.
    steer_notes: list[str] = field(default_factory=list)  # steer actions.
    owned_swaps: list[str] = field(default_factory=list)  # owned-bias trades.
    buy_list: list[str] = field(default_factory=list)     # still-unowned cards.

    # ---- Corpus-norms provenance (corpus_themes, flag-gated) -------------
    # None/empty when the COMMANDER_BUILDER_CORPUS_NORMS flag is off, no
    # mined norms artifact exists, or the shell matched no measured
    # cluster — the absent-data path is a clean no-op by contract.
    corpus_cluster: Optional[str] = None
    corpus_notes: list[str] = field(default_factory=list)
    # ---- 2027-01-01: what the build had to give up or make up -------------
    # Basics added because the source had too few spells for the land
    # plan (a thin commander page). 0 for a normal build. The same count
    # is stamped into the file as ``BasicsPadded=``.
    padded_basics: int = 0
    # Plain-ASCII lines the CLI prints after the summary.
    warnings: list[str] = field(default_factory=list)
    # Cards trimmed to fit the nonland budget, lowest priority first.
    trimmed: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# Card classification helpers (all go through the injected ``lookup`` so a
# test can drive them from a canned card dict without any network).
# --------------------------------------------------------------------------


def _resolve_ci_via_lookup(
    commander: str, lookup: Callable[[str], Optional[dict]],
) -> Optional[str]:
    """Resolve a commander's color identity to a WUBRG string.

    Returns ``""`` for a genuinely colorless commander (Scryfall found the
    card, its identity is empty) and ``None`` when the card can't be
    resolved at all (typo, custom card, Scryfall outage). The two are
    distinct downstream: ``enforce_color_identity`` treats ``""`` as
    colorless-only and ``None`` as "skip the filter", mirroring how the
    advisor degrades (improvement_advisor.color_identity_for_commander).
    """
    try:
        card = lookup(commander)
    except Exception:  # noqa: BLE001 — a Scryfall blip must not crash a build.
        return None
    if not card:
        return None
    return normalize_color_identity(card.get("color_identity") or [])


def _is_land(name: str, lookup: Callable[[str], Optional[dict]]) -> bool:
    """True for any land — basic or nonbasic. Mirrors ``staples.is_land``
    but routes through the injected ``lookup`` so tests stay offline.

    Basics short-circuit before any lookup. Unknown cards resolve to False:
    over-keeping a mystery card as a nonland is the safer failure than
    silently dropping it into the (discarded) land pile.
    """
    if is_basic_land(name):
        return True
    try:
        card = lookup(name)
    except Exception:  # noqa: BLE001
        return False
    if not card:
        return False
    # FRONT face decides (``staples.front_types``): "Sorcery // Land"
    # (Bala Ged Recovery) is a spell you may play as a land and
    # "Legendary Enchantment // Legendary Land" (Search for Azcanta)
    # enters as an enchantment. Reading the whole type line filed both
    # under lands: they took a land slot on the seed path and were
    # dropped outright on the commander-page fallback.
    type_line = card.get("type_line") or ""
    if not type_line:
        faces = card.get("card_faces") or []
        type_line = ((faces[0] or {}).get("type_line") or "") if faces else ""
    return "land" in front_types(type_line)


def _pip_weights(
    names, lookup: Callable[[str], Optional[dict]],
) -> dict[str, int]:
    """Sum WUBRG pips across ``names`` → ``{color: pip_count}``.

    The weight the basics split reads: a deck whose nonland spells are
    two-thirds red pips wants roughly two-thirds Mountains. Cards Scryfall
    can't resolve contribute nothing (no cost = no pip signal), which is
    fine — they're a minority and the split degrades gracefully.
    """
    weights: dict[str, int] = {c: 0 for c in "WUBRG"}
    for nm in names:
        try:
            card = lookup(nm)
        except Exception:  # noqa: BLE001
            continue
        if not card:
            continue
        cost = front_mana_cost(card)   # front face / front half only
        for letter in _PIP_RE.findall(cost.upper()):
            weights[letter] += 1
    return weights


def _count_lands(names, lookup: Callable[[str], Optional[dict]]) -> int:
    """How many of ``names`` are lands (basic or nonbasic)."""
    return sum(1 for nm in names if _is_land(nm, lookup))


def _distribute_basics_by_pips(
    colors: list[str], weights: dict[str, int], total: int,
) -> dict[str, int]:
    """Split ``total`` basic-land slots across ``colors`` by pip weight.

    THIS IS THE FP-014.1 "SIMPLE MANABASE". It is basics-only on purpose —
    real color-source counting and nonbasic-land selection are FP-014.2. The
    algorithm:

      * colorless deck (no colors) → all ``Wastes`` (legal in any identity);
      * otherwise give each color a floor of 1 basic (when we have enough
        slots) so no color in the identity is left with zero sources, then
        hand out the remainder in proportion to pip weight using the
        largest-remainder method — the same exact-sum distribution
        ``edhrec_client.AverageDeck.to_moxfield_shape`` and
        ``deck_text_ops._pad_main_to_target`` already use, so the counts always
        sum to ``total`` with no drift.

    Returns ``{basic_land_name: quantity}`` (zero-quantity entries omitted).
    """
    if total <= 0:
        return {}
    if not colors:
        # Colorless identity (e.g. Karn) — Wastes is the only legal basic.
        return {"Wastes": total}

    counts: dict[str, int] = {c: 0 for c in colors}
    remaining = total
    # Floor of one source per color, budget permitting.
    if total >= len(colors):
        for c in colors:
            counts[c] = 1
            remaining -= 1

    if remaining > 0:
        wsum = sum(weights.get(c, 0) for c in colors)
        if wsum <= 0:
            # No pip signal at all (e.g. an all-colorless-cost shell): even
            # split, remainder to the earliest colors in WUBRG order.
            base, rem = divmod(remaining, len(colors))
            for i, c in enumerate(colors):
                counts[c] += base + (1 if i < rem else 0)
        else:
            exact = {c: remaining * weights.get(c, 0) / wsum for c in colors}
            floored = {c: int(exact[c]) for c in colors}
            leftover = remaining - sum(floored.values())
            # Largest fractional parts collect the rounding leftover.
            for c in sorted(colors, key=lambda c: exact[c] - floored[c],
                            reverse=True)[:leftover]:
                floored[c] += 1
            for c in colors:
                counts[c] += floored[c]

    return {
        _BASIC_FOR_COLOR[c]: n for c, n in counts.items() if n > 0
    }


# --------------------------------------------------------------------------
# Targets, land counting, priority, trimming
# --------------------------------------------------------------------------

#: Oracle wording of a card the singleton rule does not bind.
_ANY_NUMBER = "a deck can have any number of cards named"


def _build_quotas() -> tuple[dict[str, int], dict[str, int]]:
    """``(targets, floors)`` the builder fills toward, read at call time.

    Nothing is restated here. Role targets are ``staples.ROLE_TARGETS``.
    Floors (and the land numbers, under the key ``"land"``) come from
    ``staples`` when it exposes a ``ROLE_FLOORS`` table, else from the
    owner's ``swap_process.yaml`` step 4 (``category_floors``), which is
    where the owner's floors of ramp 8 / draw 10 / removal 8 / wipes 2 /
    graveyard hate 1 / lands 35 are written down. A read failure gives
    empty tables, i.e. no floor is enforced rather than a made-up one.
    """
    targets = dict(getattr(_staples, "ROLE_TARGETS", {}) or {})
    floors = dict(getattr(_staples, "ROLE_FLOORS", {}) or {})
    try:
        from .swap_process import FLOOR_CATEGORY_TAG, load_swap_process
        process = load_swap_process()
        for category, value in process.targets.items():
            targets.setdefault(FLOOR_CATEGORY_TAG.get(category, category), value)
        for category, value in process.floors.items():
            floors.setdefault(FLOOR_CATEGORY_TAG.get(category, category), value)
    except Exception:  # noqa: BLE001 - quotas are guidance; a build must not die.
        pass
    for table in (targets, floors):
        if "lands" in table:                 # either spelling of the key
            table.setdefault("land", table["lands"])
    return targets, floors


def _land_floor() -> int:
    """The fewest lands a build may have (the owner's land floor)."""
    _targets, floors = _build_quotas()
    return int(floors.get("land", 0) or 0)


def _oracle_of(name: str, lookup) -> str:
    try:
        card = lookup(name) or {}
    except Exception:  # noqa: BLE001
        return ""
    text = card.get("oracle_text")
    if text is None:
        faces = card.get("card_faces") or []
        text = ((faces[0] or {}).get("oracle_text") or "") if faces else ""
    return text or ""


def _is_any_number_card(name: str, lookup) -> bool:
    """Rat Colony, Relentless Rats: the deck may run any number."""
    return _ANY_NUMBER in _oracle_of(name, lookup).lower()


def _seed_land_count(
    raw_names: list[str], cmdr_keys: set[str], main_size: int, lookup,
) -> Optional[int]:
    """How many LAND CARDS the average deck runs - copies, not names.

    EDHREC lists each basic once with no quantity, so counting names read
    a 35-land Krenko deck as 6 lands and none of the 26 cached average
    decks was counted right. The rule is the one
    ``edhrec_client.AverageDeck.to_moxfield_shape`` already uses: every
    nonbasic entry is one card, and the basics make up whatever is left
    of the main deck. When the list names no basic at all nothing fills
    the rest, and only the nonbasic lands are counted.

    None when the list holds an "any number of copies" card: its real
    quantity is not in the data, so the remainder cannot be attributed
    to basics (the curve model sets the land count instead).
    """
    nonbasic: list[str] = []
    seen: set[str] = set()
    basics_listed = False
    for nm in raw_names:
        if not nm or not nm.strip():
            continue
        if is_basic_land(nm):
            basics_listed = True
            continue
        k = name_key(nm)
        if k in cmdr_keys or k in seen:
            continue
        seen.add(k)
        nonbasic.append(nm)
    if any(_is_any_number_card(nm, lookup) for nm in nonbasic):
        return None
    lands = _count_lands(nonbasic, lookup)
    if basics_listed:
        lands += max(0, main_size - len(nonbasic))
    return lands


class _PagePriority:
    """How many decks of this commander run a card (EDHREC's commander
    page), fetched at most once and only when something asks.

    WHY THE PAGE: an average deck's own entries carry no inclusion data
    (``inclusion_pct`` and ``num_decks`` are 0 on every one), and its
    ORDER is by card type then alphabet. Trimming "the tail" therefore
    removed planeswalkers, then enchantments from the bottom of the
    alphabet: Giada lost Land Tax, Smothering Tithe and Serra the
    Benevolent. The page is the only ranking there is.
    """

    def __init__(self, fetch_page, commander: str, page=None):
        self._fetch = fetch_page
        self._commander = commander
        self._page = page
        self._rank: Optional[dict] = None
        self._tried = page is not None

    def _table(self) -> dict:
        if self._rank is not None:
            return self._rank
        if not self._tried:
            self._tried = True
            try:
                self._page = self._fetch(self._commander)
            except Exception:  # noqa: BLE001 - no page means no ranking.
                self._page = None
        rank: dict[str, tuple] = {}
        page = self._page
        if page is not None:
            buckets = [getattr(page, "top_cards", None) or [],
                       getattr(page, "high_synergy_cards", None) or [],
                       getattr(page, "new_cards", None) or []]
            buckets += list((getattr(page, "category_lists", None) or {}).values())
            for bucket in buckets:
                for entry in bucket:
                    score = (float(getattr(entry, "inclusion_pct", 0) or 0),
                             int(getattr(entry, "num_decks", 0) or 0))
                    key = name_key(entry.name)
                    if score > rank.get(key, (-1.0, -1)):
                        rank[key] = score
        self._rank = rank
        return rank

    def available(self) -> bool:
        """True when the page has inclusion numbers to rank by."""
        return any(score > (0.0, 0) for score in self._table().values())

    def of(self, name: str) -> tuple:
        """Sort key, larger = run by more decks; a card the page does
        not list ranks below every card it does."""
        return self._table().get(name_key(name), (-1.0, -1))

    def scorer(self) -> Optional[Callable[[str], tuple]]:
        return self.of if self.available() else None


def _trim_to_budget(
    nonlands: list[str],
    budget: int,
    priority_of: Optional[Callable[[str], tuple]] = None,
    keep: Optional[Callable[[str], bool]] = None,
    owned: Optional[Callable[[str], bool]] = None,
) -> tuple[list[str], list[str]]:
    """Cut ``nonlands`` down to ``budget`` cards; returns (kept, dropped).

    The cards dropped are the LOWEST PRIORITY ones: unowned before owned
    (when a collection is registered), then the fewest decks running
    them, then the later list position. Without a ranking it is the tail
    of the list, as before. Survivors keep their order. Universal
    staples (Sol Ring) and anything ``keep`` names are never dropped
    (``personalize.never_cut``) unless nothing else is left to drop.
    """
    over = len(nonlands) - max(0, budget)
    if over <= 0:
        return list(nonlands), []
    eligible = [i for i, nm in enumerate(nonlands)
                if not personalize.never_cut(nm, keep)]
    if len(eligible) < over:
        eligible = list(range(len(nonlands)))
    if priority_of is None:
        drop = eligible[-over:]
    else:
        def key(i: int) -> tuple:
            nm = nonlands[i]
            return (1 if (owned is not None and owned(nm)) else 0,
                    priority_of(nm), -i)
        drop = sorted(eligible, key=key)[:over]
    gone = set(drop)
    kept = [nm for i, nm in enumerate(nonlands) if i not in gone]
    return kept, [nonlands[i] for i in sorted(drop, key=lambda i: -i)]


def _quota_first(
    nonlands: list[str], lookup, quotas: dict[str, int],
    priority_of: Optional[Callable[[str], tuple]] = None,
) -> list[str]:
    """Reorder a commander-PAGE pool so role quotas are filled first.

    A commander page lists its "Creatures" section (50 cards) ahead of
    everything else, so the first 62 cards of the pool were a creature
    pile: Giada built with 52 creatures, 3 ramp and 2 removal. Here the
    pool is first ranked (by how many decks run each card, when the page
    says; otherwise in the order given), then each role in ``quotas``
    (``staples.ROLE_TARGETS``) takes its best-ranked cards up to its
    target, and everything else follows in rank order. The caller trims
    the tail, so the quota cards survive. Roles are read with
    ``staples.role_bucket``, the taxonomy the role targets are defined
    in (a ``win_condition`` counts toward ``finisher``).
    """
    order = {name_key(nm): i for i, nm in enumerate(nonlands)}
    ranked = list(nonlands)
    if priority_of is not None:
        ranked.sort(key=lambda nm: (tuple(-x for x in priority_of(nm)),
                                    order[name_key(nm)]))
    picked: list[str] = []
    taken: set[str] = set()
    counts: dict[str, int] = {}
    for nm in ranked:
        try:
            card = lookup(nm) or {}
        except Exception:  # noqa: BLE001
            card = {}
        role = role_bucket(_oracle_of(nm, lookup), card.get("type_line") or "")
        role = "finisher" if role == "win_condition" else role
        want = quotas.get(role)
        if want is None or counts.get(role, 0) >= want:
            continue
        counts[role] = counts.get(role, 0) + 1
        taken.add(name_key(nm))
        picked.append(nm)
    return picked + [nm for nm in ranked if name_key(nm) not in taken]


def _padding_breakdown(planned: dict, actual: dict, count: int) -> dict:
    """Which basics the ``count`` padded slots became: the per-name
    excess of the built manabase over the planned one."""
    extra = {name: n - planned.get(name, 0) for name, n in actual.items()
             if n - planned.get(name, 0) > 0}
    if sum(extra.values()) != count:
        return {}
    return extra


# --------------------------------------------------------------------------
# Seed / fallback card sourcing
# --------------------------------------------------------------------------


def _page_has_cards(page) -> bool:
    """True when a commander page carries at least one usable card."""
    return bool(
        page.top_cards
        or page.high_synergy_cards
        or page.new_cards
        or page.category_lists
    )


def _fallback_candidates(page) -> list[str]:
    """Ordered nonland-candidate names from a commander PAGE (no average deck).

    This is only the candidate ORDER the page gives (``top_cards``, the
    commander's ``high_synergy_cards``, then the per-category sections,
    "Creatures" first). It is not a priority order and it is not used as
    one: ``_assemble`` re-ranks the legal pool and fills the role quotas
    of ``staples.ROLE_TARGETS`` first (``_quota_first``), because taking
    this order as it comes built a creature pile.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    buckets = [page.top_cards, page.high_synergy_cards]
    buckets.extend(page.category_lists.values())
    for bucket in buckets:
        for entry in bucket:
            k = entry.name.strip().lower()
            if not k or k in seen:
                continue
            seen.add(k)
            ordered.append(entry.name)
    return ordered


def _score_ordered_fallback(
    raw_names: list[str],
    commander: str,
    bracket: Optional[int],
) -> list[str]:
    """FP-015 seam #4 — upgrade the fallback pool when the flag is on.

    The commander-page fallback is FP-014's acknowledged weak spot ("a
    *defensible pile*, not a coherent deck"): bucket insertion order
    literally decides which cards make the 99. With
    ``COMMANDER_BUILDER_CARD_SCORE`` enabled this (1) augments the pool
    with the reference corpus' high-consensus cards — what the top
    Moxfield/Archidekt builds run that the EDHREC page missed — and
    (2) orders the merged pool by ``CardScore`` against a
    commander-only context, so role-filling, on-color, curve-sane cards
    rise before trivia. Ties keep the original bucket order (stable).

    Flag off → input returned unchanged (byte-identical legacy path).
    Any failure (network, cache, scoring) also returns the input
    unchanged — the fallback build must never get WORSE than the pile.
    """
    from .card_score import is_enabled
    if not is_enabled():
        return raw_names
    try:
        from . import bubble_analysis as _bubble
        from .card_score import deck_context, score_card
        pool = list(raw_names)
        seen = {n.strip().lower() for n in pool}
        corpus = _bubble.build_reference_corpus(commander, bracket=bracket)
        if corpus is not None:
            for cand in corpus.replacement_pool(frozenset()):
                k = cand.strip().lower()
                if k not in seen:
                    seen.add(k)
                    pool.append(cand)
        ctx = deck_context(commander_names=[commander], deck_cards=[],
                           bracket=bracket)
        order = {n.strip().lower(): i for i, n in enumerate(pool)}

        def _key_for(name: str):
            try:
                total = float(score_card(name, ctx).total)
            except Exception:  # noqa: BLE001 — unscorable sinks, not dies
                total = 0.0
            return (-total, order[name.strip().lower()])

        return sorted(pool, key=_key_for)
    except Exception:  # noqa: BLE001 — never worse than the plain pile
        return list(raw_names)


# --------------------------------------------------------------------------
# Partner-pair support (FP-014 second cut)
# --------------------------------------------------------------------------
#
# OFFLINE-VALIDATION HONESTY POLICY (read before touching _partner_status).
# =========================================================================
# Whether two legends may legally share a command zone is oracle-text
# knowledge ("Partner", "Partner with <name>", "Friends forever", "Doctor's
# companion", "Choose a Background" + a Background). The ONLY local source
# for that text is the Scryfall snapshot cache the existing card-resolution
# already reads (``lookup_card`` → oracle_snapshots/<slug>.json). We refuse
# to add network calls to the build hot path for validation — the cache
# either has the card (with oracle_text/keywords) or it doesn't. That gives
# three honest outcomes, NOT two:
#
#   * both commanders POSITIVELY carry a pairing ability  → proceed silently;
#   * detection UNAVAILABLE (card unresolved, or the cached dict carries
#     neither ``oracle_text`` nor ``keywords`` to judge from) → proceed WITH
#     A PRINTED WARNING — we will not block a legal pair we merely cannot
#     verify, and Forge (the ground truth) will reject an illegal one at
#     load time anyway;
#   * a commander POSITIVELY detected as lacking every pairing ability
#     (card resolved, oracle data present, no marker) → HARD ERROR. This is
#     the one case where silence would guarantee an illegal deck.
#
# We deliberately do NOT try to fully adjudicate "Partner with" pairings
# offline (nicknames/DFC faces make name matching fuzzy); a detected
# mismatch downgrades to the same printed warning, never a hard error.

# Keyword markers Scryfall puts in ``keywords`` / phrases in oracle text for
# every pairing mechanic printed to date. Lowercase; matched as substrings
# of lowercased keywords ("Partner with Haldan..." contains "partner").
_PAIRING_PHRASES = (
    "partner",              # Partner AND Partner with — substring covers both.
    "friends forever",
    "doctor's companion",
    "choose a background",
)
# Word-boundary regex for oracle text: "partner" must be its own word so a
# hypothetical card whose flavor text says "counterpart" can't false-match.
_PARTNER_WORD_RE = re.compile(r"\bpartner\b")


def _partner_status(
    name: str, lookup: Callable[[str], Optional[dict]],
) -> tuple[str, Optional[dict]]:
    """Classify ``name``'s pairing ability from LOCAL data only.

    Returns ``(status, card)`` where status is:
      * ``"yes"``     — a pairing marker was found (Partner / Partner with /
                        Friends forever / Doctor's companion / Choose a
                        Background, or the card IS a Background);
      * ``"no"``      — the card resolved AND carries judgeable oracle data
                        (``keywords`` or ``oracle_text`` present) AND no
                        marker was found — a POSITIVE absence;
      * ``"unknown"`` — the card didn't resolve, or the cached dict has
                        neither field to judge from (e.g. a price-only
                        snapshot). Unknown is NOT "no" — see the policy note.
    """
    try:
        card = lookup(name)
    except Exception:  # noqa: BLE001 — a lookup blip must not crash a build.
        return "unknown", None
    if not card:
        return "unknown", None
    keywords = card.get("keywords")
    oracle = card.get("oracle_text")
    if keywords is None and oracle is None:
        # Card resolved but the local snapshot carries no ability data at
        # all — we genuinely cannot judge, and claiming "no" here would
        # hard-fail legal pairs on thin caches. Honesty: unknown.
        return "unknown", card
    kw_blob = " ".join(
        k.lower() for k in (keywords or []) if isinstance(k, str)
    )
    text = (oracle or "").lower()
    type_line = (card.get("type_line") or "").lower()
    has_marker = (
        any(p in kw_blob for p in _PAIRING_PHRASES)
        or _PARTNER_WORD_RE.search(text) is not None
        or any(p in text for p in _PAIRING_PHRASES[1:])
        # A Background pairs with a "Choose a Background" commander; the
        # Background card itself carries no Partner keyword, its TYPE is
        # the marker.
        or "background" in type_line
    )
    return ("yes" if has_marker else "no"), card


def _validate_partner_pair(
    commander: str, partner: str, lookup: Callable[[str], Optional[dict]],
) -> None:
    """Enforce the offline-validation policy documented above.

    Raises ``ValueError`` only on POSITIVE detection of a missing pairing
    ability; prints (never raises) for everything we cannot verify offline.
    """
    status_a, card_a = _partner_status(commander, lookup)
    status_b, card_b = _partner_status(partner, lookup)
    for nm, status in ((commander, status_a), (partner, status_b)):
        if status == "no":
            raise ValueError(
                f"cannot build: {nm!r} has no Partner-style pairing ability "
                f"(Partner / Partner with / Friends forever / Doctor's "
                f"companion / Background) - two commanders would be an "
                f"illegal command zone"
            )
    if "unknown" in (status_a, status_b):
        print(
            "[build] WARNING: cannot verify Partner ability offline for "
            f"{commander!r} + {partner!r} - proceeding, but Forge will "
            "reject an illegal pairing at load time.",
            flush=True,
        )
        return
    # Both positively paired. Best-effort "Partner with" cross-check: when a
    # commander names its partner explicitly, the OTHER commander's front
    # face should appear in that oracle text. Name matching across DFC faces
    # and nicknames is fuzzy, so a miss is a warning, never an error (policy).
    for card, other in ((card_a, partner), (card_b, commander)):
        text = ((card or {}).get("oracle_text") or "").lower()
        if "partner with" in text:
            other_front = other.split("//")[0].strip().lower()
            if other_front and other_front not in text:
                print(
                    f"[build] WARNING: a commander reads 'Partner with' but "
                    f"its text does not name {other!r} - the pairing may be "
                    f"illegal (Forge will reject it if so).",
                    flush=True,
                )


def _fetch_partner_seed(
    fetch_avg: Callable, commander: str, partner: str, bracket: int,
):
    """Fetch the EDHREC average deck for a PARTNER PAIR.

    EDHREC hosts partner pages under a COMBINED slug — the two individual
    commander slugs joined with a hyphen, e.g.
    ``pako-arcane-retriever-haldan-avid-arcanist``. The pair's canonical
    order is EDHREC's editorial choice, NOT derivable from
    ``commander_slug`` (Pako/Haldan proves it isn't alphabetical: 'h' < 'p'
    yet Pako leads). So we cheaply try BOTH orderings — ``fetch_avg``
    returns None on a 404, so a wrong-order miss costs one request and is
    silent. ``fetch_average_deck`` slugifies its first argument via
    ``commander_slug``, which is idempotent on an already-hyphenated slug,
    so passing the combined slug through the normal entry point is safe.

    Falls back to the PRIMARY commander's own average deck with a printed
    note — a half-right coherence source beats no seed, and the union-CI
    filter downstream keeps whatever we take legal for the pair.
    """
    slug_a = commander_slug(commander)
    slug_b = commander_slug(partner)
    for combined in (f"{slug_a}-{slug_b}", f"{slug_b}-{slug_a}"):
        try:
            avg = fetch_avg(combined, bracket)
        except Exception:  # noqa: BLE001 — a fetch failure just means no seed.
            avg = None
        if avg is not None and getattr(avg, "cards", None):
            return avg
    print(
        f"[build] note: no combined EDHREC average deck for "
        f"{commander!r} + {partner!r} (tried both slug orders) - seeding "
        f"from {commander!r}'s own page instead.",
        flush=True,
    )
    try:
        return fetch_avg(commander, bracket)
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------
# Core assembler
# --------------------------------------------------------------------------


def _assemble(
    commander: str,
    bracket: int,
    collection_path: Optional[Path] = None,
    *,
    partner: Optional[str] = None,
    fetch_avg: Optional[Callable] = None,
    fetch_page: Optional[Callable] = None,
    resolve_ci: Optional[Callable[[str], Optional[str]]] = None,
    lookup: Optional[Callable[[str], Optional[dict]]] = None,
    name: Optional[str] = None,
    # ---- FP-014.3 personalization toggles + injectables ------------------
    # Each stage is on by default (personalization is the point of a
    # from-scratch build); a caller/CLI flag turns it off. The remaining
    # kwargs are injectable seams so tests drive every stage from canned
    # data with no network — they default to the real corpus/estimator/
    # game-changer entry points, resolved at CALL time like the fetchers.
    enable_lift: bool = True,
    enable_steer: bool = True,
    owned_bias: bool = True,
    enable_corpus_norms: bool = True,
    deck_dir: Optional[Path] = None,
    lift_matrix: Optional[dict] = None,
    corpus_norms: Optional[dict] = None,
    estimate_fn: Optional[Callable[[str], dict]] = None,
    is_game_changer: Optional[Callable[[str], bool]] = None,
    is_fast_mana: Optional[Callable[[str], bool]] = None,
    power_pool: Optional[list[str]] = None,
    owned_names: Optional[list[str]] = None,
) -> BuildResult:
    """Assemble a legal main deck for ``commander`` at ``bracket``.

    See the module docs. With ``partner`` set the command zone gets BOTH
    legends, the mainboard target drops to 98 (``100 - 2``, the same rule
    ``dck_utils.main_target`` applies), and the color identity is the UNION
    of both commanders' identities (rule 903.4: a deck's identity is the
    combined identity of everything in its command zone).

    The fetchers/resolvers are injectable so tests run fully offline; they
    default to the real EDHREC/Scryfall entry points. Defaults resolve at
    CALL time (not def time) so ``main`` — which passes none of them — still
    honors a test's ``monkeypatch.setattr`` on the module-level names (the
    same def-time-binding hazard the conftest documents for DEFAULT_DB_PATH).

    Returns a ``BuildResult`` (text + provenance). ``build_deck`` is the
    text-only public wrapper; ``main`` uses the full result for its summary.
    Raises ``ValueError`` for bad input, when EDHREC has no data at all, or
    when a partner is POSITIVELY detected as un-pairable (see the
    offline-validation policy above ``_partner_status``).
    """
    if not commander or not commander.strip():
        raise ValueError("commander is required")
    if bracket not in (1, 2, 3, 4, 5):
        raise ValueError(f"bracket must be an integer 1-5, got {bracket!r}")
    commander = commander.strip()
    partner = partner.strip() if partner and partner.strip() else None
    if fetch_avg is None:
        fetch_avg = fetch_average_deck
    if fetch_page is None:
        fetch_page = fetch_commander_page
    if lookup is None:
        lookup = lookup_card
    if resolve_ci is None:
        resolve_ci = lambda nm: _resolve_ci_via_lookup(nm, lookup)  # noqa: E731

    # ---- 0. PARTNER PAIR: validate + derive the pair-wide invariants ------
    if partner is not None and name_key(partner) == name_key(commander):
        raise ValueError("partner must be a different card from the commander")
    if partner is not None:
        # Offline Partner-ability detection — hard error ONLY on positive
        # absence; unverifiable pairs proceed with a printed warning (the
        # honesty policy documented above _partner_status).
        _validate_partner_pair(commander, partner, lookup)
    commanders = [commander] + ([partner] if partner is not None else [])
    # The mainboard target is 100 minus the command zone — 99 or 98. This
    # is the SAME derivation dck_utils.main_target reads off the rendered
    # [Commander] section; the two are cross-checked at emit time below.
    main_size = COMMANDER_DECK_SIZE - len(commanders)

    if partner is None:
        ci = resolve_ci(commander)  # WUBRG string, "" colorless, or None.
    else:
        # UNION-CI RULE (rule 903.4): with two commanders the deck may run
        # anything inside the COMBINED identity — Pako (URG) + Haldan (U)
        # is a URG deck. We union the two resolved identities in WUBRG
        # order so the string stays canonical for enforce_color_identity.
        # If EITHER side fails to resolve we degrade to ci=None (filter
        # pass-through, warned below) rather than filtering on the half we
        # do know — filtering on one commander's identity would wrongly
        # strip cards that are legal only through the OTHER commander.
        ci_a = resolve_ci(commander)
        ci_b = resolve_ci(partner)
        if ci_a is None or ci_b is None:
            ci = None
        else:
            union = set(ci_a) | set(ci_b)
            ci = "".join(c for c in "WUBRG" if c in union)

    # ---- 1. SEED from the EDHREC average deck (the coherence source) -----
    # Partner pairs seed from EDHREC's COMBINED partner page (both slug
    # orders tried, then the primary commander's page — see
    # _fetch_partner_seed). The partner=None branch is byte-for-byte the
    # pre-partner call shape: same fetcher, same arguments — pinned by
    # test_partner_none_path_byte_identical_to_golden.
    avg = None
    if partner is None:
        try:
            avg = fetch_avg(commander, bracket)
        except Exception:  # noqa: BLE001 — a fetch failure just means no seed.
            avg = None
    else:
        avg = _fetch_partner_seed(fetch_avg, commander, partner, bracket)

    cmdr_keys = {name_key(c) for c in commanders}
    seed_land_count: Optional[int] = None
    warnings: list[str] = []
    # The commander page's inclusion numbers: the only card ranking there
    # is. Fetched lazily (first use), so a build that neither trims nor
    # steers a power card in makes no extra request.
    priority = _PagePriority(fetch_page, commander)
    if avg is not None and getattr(avg, "cards", None):
        source = "average-deck seed"
        # The average deck IS the coherence for this first cut — take its
        # cardlist verbatim as the base (commanders + lands stripped below).
        raw_names = [c.name for c in avg.cards]
        # Match the seed's own land ratio rather than a fixed target:
        # counted in CARDS (a basic is listed once but stands for many).
        seed_land_count = _seed_land_count(
            raw_names, cmdr_keys, main_size, lookup)
    else:
        # ---- 2. FALLBACK — no published average deck for this commander --
        # For a partner pair this is the PRIMARY commander's page: EDHREC's
        # per-pair commander pages are sparse, and the primary's page is the
        # better-populated coherence source (noted to the user by
        # _fetch_partner_seed's fallback print above).
        page = None
        try:
            page = fetch_page(commander)
        except Exception:  # noqa: BLE001
            page = None
        if page is None or not _page_has_cards(page):
            # Neither source available: a clean, caller-printable error —
            # never a stacktrace to the user.
            raise ValueError(
                f"cannot build: no EDHREC data for {commander}"
            )
        source = "commander-page fallback"
        priority = _PagePriority(fetch_page, commander, page=page)
        raw_names = _score_ordered_fallback(
            _fallback_candidates(page), commander, bracket,
        )

    # ---- 3. LEGALITY: split commander / seed lands / spells, singleton ----
    # FP-014.2: unlike FP-014.1 (which discarded every land), we KEEP the
    # seed's own NONBASIC lands — an average deck's dual/fetch/utility base
    # is tuned for this commander and is real fixing. Basic lands are still
    # dropped and recomputed (their counts are what we tune to hit the source
    # targets). We only keep lands on the seed path; the commander-page
    # fallback has no tuned base to preserve, so its lands are dropped (they
    # get rebuilt from the tiers + basics like FP-014.1).
    keep_seed_lands = source == "average-deck seed"
    seen: set[str] = set()
    nonlands: list[str] = []
    seed_lands: list[str] = []
    for nm in raw_names:
        if not nm or not nm.strip():
            continue
        k = name_key(nm)
        if k in cmdr_keys:
            continue  # commanders live in the command zone, not [Main].
        if _is_land(nm, lookup):
            if keep_seed_lands and not is_basic_land(nm) and k not in seen:
                seen.add(k)
                seed_lands.append(nm)  # KEEP tuned nonbasic fixing.
            continue  # basics + fallback lands are rebuilt in step 4.
        if k in seen:
            continue  # singleton: no duplicate nonbasics.
        seen.add(k)
        nonlands.append(nm)

    # Color-identity legality over BOTH the spells and the kept lands. ``ci
    # is None`` makes this a pass-through (can't verify → don't strip
    # everything) — the advisor degrades the same way; warn so it's not
    # silent. Colorless lands (Command Tower) pass every identity.
    nonlands, dropped_off_color = enforce_color_identity(nonlands, ci)
    seed_lands, dropped_lands = enforce_color_identity(seed_lands, ci)
    dropped_off_color = dropped_off_color + dropped_lands
    if ci is None:
        # For a pair this also covers the "one side unresolved" degrade —
        # the union can't be computed, so the filter passes through.
        who = " + ".join(repr(c) for c in commanders)
        print(
            f"[build] WARNING: could not resolve color identity for "
            f"{who} - skipping the color-identity filter "
            f"(cards may be off-color).",
            flush=True,
        )

    # ---- 3b. COLLECTION: minimal owned-bias (FP-014.3 = full preference)--
    # When a collection is registered, keep owned cards first so that if we
    # have to trim the nonland list to hit the land target, the cards we
    # drop are the ones the user doesn't own. Stable sort preserves EDHREC
    # priority within each group. Basics always count as owned. This is the
    # ONLY owned-awareness in this slice — real owned-aware fill is deferred.
    coll = load_collection(collection_path) if collection_path else None
    if not keep_seed_lands:
        # FALLBACK PATH: fill the role quotas before anything else, so the
        # trim below (which drops this list's tail) cannot leave a
        # creature pile. With CardScore ordering on, its order is the
        # ranking; otherwise the page's inclusion numbers are.
        from .card_score import is_enabled as _card_score_on
        role_targets, _floors = _build_quotas()
        nonlands = _quota_first(
            nonlands, lookup,
            {r: n for r, n in role_targets.items() if r != "land"},
            None if _card_score_on() else priority.scorer(),
        )
    if coll is not None:
        nonlands.sort(key=lambda nm: 0 if owns(coll, nm) else 1)

    # ---- 3c. CORPUS NORMS (mined population norms; flag-gated) -----------
    # Resolve the mined theme-cluster norms for THIS shell (corpus_themes).
    # ``corpus_norms`` is the injectable test seam (like ``lift_matrix``);
    # production reads the data/corpus_theme_norms.v1.json artifact ONLY
    # when the COMMANDER_BUILDER_CORPUS_NORMS env flag is set — the
    # default build stays byte-identical. Absent artifact / no matched
    # cluster / any failure → clean no-op (label None, no notes).
    corpus_label: Optional[str] = None
    corpus_cluster: Optional[dict] = None
    corpus_notes: list[str] = []
    if enable_corpus_norms:
        try:
            _norms = corpus_norms
            if _norms is None and corpus_themes.is_enabled():
                _norms = corpus_themes.load_norms()
            if _norms:
                corpus_label, corpus_cluster = corpus_themes.cluster_for_shell(
                    _norms, commanders, nonlands, lookup,
                )
                if corpus_label:
                    corpus_notes.append(
                        f"shell matched corpus cluster {corpus_label!r} "
                        f"({corpus_cluster.get('n_decks', 0)} measured decks)"
                    )
        except Exception:  # noqa: BLE001 — norms are advisory, never fatal.
            corpus_label, corpus_cluster, corpus_notes = None, None, []

    # ---- 4. MANABASE (color-source-aware, FP-014.2) + exact-size budget --
    # The land BUDGET and the main-size invariant (99 single / 98 partner)
    # live HERE (deck_builder owns them); WHICH lands fill the budget lives
    # in deck_builder_manabase — that module never sees a commander count,
    # it just fills the ``land_slots`` handed to it, so the partner budget
    # flows through untouched.
    #
    # Land count: from the curve model, reconciled against the seed's own
    # count (the seed wins when it's plausible — it's community-tuned). See
    # ``target_land_count``. We compute pip/curve stats once and reuse them
    # for both the count and the per-color source targets.
    stats = pip_stats(nonlands, lookup)
    # Spell-front modal lands among the spells (Bala Ged Recovery) stand
    # in for half a land each in the curve model, as the health grade
    # counts them.
    from .deck_health import is_mdfc_land as _is_mdfc_land
    mdfc_fronts = 0
    for nm in nonlands:
        try:
            if _is_mdfc_land(nm, lookup(nm)):
                mdfc_fronts += 1
        except Exception:  # noqa: BLE001
            continue
    land_target = target_land_count(
        stats.avg_mana_value, seed_land_count, mdfc_spell_fronts=mdfc_fronts,
    )
    # Corpus-norms curve/land steering: blend the model's land count 50/50
    # with the matched cluster's measured median (corpus_themes documents
    # the blend rationale). Only when a measured cluster matched above.
    if corpus_cluster is not None:
        _blended = corpus_themes.blended_land_target(
            land_target, corpus_cluster,
        )
        if _blended != land_target:
            corpus_notes.append(
                f"land target {land_target} -> {_blended} (blend with "
                f"cluster median {corpus_cluster.get('land_median')})"
            )
            land_target = _blended

    # Trim spells to the nonland budget, then read the ACTUAL land count off
    # what's left (when a seed has few spells, the spare slots become lands —
    # exactly the FP-014.1 behavior). Never trim below the kept lands: the
    # tuned base is not up for negotiation, so widen the land budget if the
    # kept lands alone already exceed it.
    # THE LAND FLOOR (owner's rule, read from the targets table): no build
    # goes below it, whether the count came from the seed (an average
    # deck with 33 lands used to be trusted as-is), the curve model, or
    # the corpus blend.
    land_floor = _land_floor()
    if land_floor and land_target < land_floor:
        if corpus_cluster is not None:
            corpus_notes.append(
                f"land target {land_target} held at the land floor "
                f"{land_floor}")
        land_target = land_floor
    nonland_target = main_size - land_target
    if len(seed_lands) > land_target:
        # Kept base is bigger than the budget — keep it all, shed spells.
        nonland_target = main_size - len(seed_lands)

    # "Any number of copies" cards (Rat Colony): the list names the card
    # once, so the slots the average deck leaves unaccounted for are its
    # copies, not basic lands.
    any_number = [nm for nm in nonlands if _is_any_number_card(nm, lookup)]
    any_keys = {name_key(nm) for nm in any_number}

    def keep(nm: str) -> bool:
        return name_key(nm) in any_keys

    # Trim spells to the nonland budget by PRIORITY (how many decks of
    # this commander run the card), never by list position: an average
    # deck is listed by card type, then alphabet. The fallback pool is
    # already in priority order with its role quotas first, so its tail
    # is the right thing to drop. Sol Ring and the other universal
    # staples are never trimmed.
    trimmed: list[str] = []
    if len(nonlands) > nonland_target:
        scorer = priority.scorer() if keep_seed_lands else None
        nonlands, trimmed = _trim_to_budget(
            nonlands, nonland_target, scorer, keep,
            (lambda nm: owns(coll, nm)) if coll is not None else None,
        )
        if not keep_seed_lands:
            trimmed = []  # a page pool is a candidate list, not a deck.
    copies: dict[str, int] = {}
    spare = nonland_target - len(nonlands)
    if spare > 0 and any_number:
        copies[any_number[0]] = 1 + spare
        spare = 0
    # Read the ACTUAL land count off what's left. A source with too few
    # spells leaves ``spare`` slots that can only become basic lands;
    # that is padding, and it is recorded and warned about below.
    spell_cards = len(nonlands) + sum(n - 1 for n in copies.values())
    land_slots = main_size - spell_cards
    # One or two spare slots is ordinary slack (a card dropped for colour
    # identity); more than ``basic_padding.PADDING_REFUSE_ABOVE`` is the
    # size at which the write path itself calls a list padded.
    from .basic_padding import PADDING_REFUSE_ABOVE
    padded_basics = spare if spare > PADDING_REFUSE_ABOVE else 0

    # Colors to fix for: the commander's identity. When identity is
    # unresolved or colorless, fall back to the colors that actually appear
    # in the spells' costs (so a mono-pip pile still gets the right basics).
    ci_colors = [c for c in "WUBRG" if ci and c in ci]
    if not ci_colors:
        ci_colors = [c for c in "WUBRG" if stats.weights.get(c, 0) > 0]

    # Tribal utility lands (Cavern of Souls etc.) apply when a commander's
    # oracle text reads tribal — the same detector the advisor uses. Best-
    # effort: no oracle text → no tribe → no tribal lands. For a partner
    # pair we check the primary first, then the partner (first hit wins —
    # a pair with two different tribes is rare enough that picking the
    # primary's tribe is the sane default).
    tribe = None
    for cmdr_name in commanders:
        try:
            cmdr_card = lookup(cmdr_name)
            if cmdr_card:
                tribe = detect_tribal_type(
                    cmdr_card.get("oracle_text") or "",
                    cmdr_card.get("type_line") or "",
                )
        except Exception:  # noqa: BLE001 — tribal detection is a nicety, not load-bearing.
            tribe = None
        if tribe:
            break

    manabase = build_manabase(
        ci_colors, nonlands, seed_lands, land_slots,
        lookup=lookup, tribe=tribe, stats=stats,
        collection=coll,  # FP-014.3 hook — accepted, not yet consumed.
        # A colourless commander (ci == "") is a resolved identity: its
        # utility lands are kept and nothing is "degraded".
        identity_resolved=ci is not None,
    )
    padding_breakdown: dict[str, int] = {}
    if padded_basics:
        planned = build_manabase(
            ci_colors, nonlands, seed_lands, land_slots - padded_basics,
            lookup=lookup, tribe=tribe, stats=stats, collection=coll,
            identity_resolved=ci is not None,
        )
        padding_breakdown = _padding_breakdown(
            planned.basics, manabase.basics, padded_basics)
        warnings.append(
            f"WARNING: the {source} gave only {len(nonlands)} usable "
            f"nonland cards for a plan of {nonland_target}; the other "
            f"{padded_basics} slots were filled with basic lands "
            f"({manabase.summary.land_count} lands in all). This is a "
            f"padded list, not a tuned deck."
        )

    # ---- 4b. PERSONALIZATION (FP-014.3) ----------------------------------
    # Three independent, individually-toggleable passes over the NONLAND
    # spell list, applied in the order lift → steer → collection (rationale
    # in deck_builder_personalize's module docstring). Each is a net-zero
    # swap engine (remove one, add one) that never touches the manabase, so
    # the exactly-99 budget computed above survives untouched; singleton and
    # color-identity are re-checked on every incoming card via the closures
    # below. The whole block is wrapped stage-by-stage so a personalization
    # failure degrades to "no personalization", never a failed build.
    (
        nonlands,
        lift_swap_notes,
        lift_skipped,
        steer_notes,
        owned_swaps,
        bracket_estimate,
        buy_list,
        corpus_swap_notes,
    ) = _personalize(
        commanders, bracket, nonlands, manabase, ci, lookup, cmdr_keys,
        priority=priority, keep=keep, copies=copies,
        coll=coll,
        collection_path=collection_path,
        enable_lift=enable_lift,
        enable_steer=enable_steer,
        owned_bias=owned_bias,
        deck_dir=deck_dir,
        lift_matrix=lift_matrix,
        estimate_fn=estimate_fn,
        is_game_changer=is_game_changer,
        is_fast_mana=is_fast_mana,
        power_pool=power_pool,
        owned_names=owned_names,
        corpus_label=corpus_label,
        corpus_cluster=corpus_cluster,
    )
    corpus_notes.extend(corpus_swap_notes)

    # ---- 5. OUTPUT + INVARIANT -------------------------------------------
    if name:
        display_name = name
    elif partner is not None:
        display_name = f"{commander} + {partner} Build"
    else:
        display_name = f"{commander} Build"
    # Stem the dashboard/improve loop and the win-attribution pipeline key
    # on: "[USER] <name> [B<n>]". Name= is stamped to match it (dck_meta).
    stem = f"[USER] {safe_filename(display_name)} [B{bracket}]"
    text = _render_dck(commanders, nonlands, manabase.lands, manabase.basics,
                       copies)
    text = dck_meta.rewrite_name(text, stem)
    if padded_basics:
        from .basic_padding import stamp_record as _stamp_padding
        text = _stamp_padding(text, padded_basics, padding_breakdown)

    # Guarantee exactly ``main_size``. The manabase sums to ``land_slots``
    # and ``land_slots + len(nonlands) == main_size`` by construction, so we
    # should be exact; ``_pad_main_to_target`` is the belt-and-suspenders
    # backstop (reuses the shipped guard — it reads its target off the
    # rendered text's own [Commander] section via dck_utils.main_target,
    # which is 99 for one commander line and 98 for the partner pair we
    # just rendered, i.e. it agrees with ``main_size`` BY CONSTRUCTION).
    # ``main_target(text)`` is cross-checked against our arithmetic first:
    # if the two derivations of "how big is a legal main" ever disagree, we
    # mis-rendered the command zone and must not emit. Overshoot is a real
    # bug — raise rather than emit an illegal deck.
    if main_target(text) != main_size:
        raise RuntimeError(
            f"rendered [Commander] section implies a {main_target(text)}-card "
            f"main but the assembler budgeted {main_size} for "
            f"{' + '.join(commanders)}; refusing to emit an illegal deck"
        )
    main = count_main_cards(text)
    if main < main_size:
        text, _added, _breakdown = _pad_main_to_target(text, main)
        # The backstop should never fire; when it does the file says so
        # (``BasicsPadded=``, ``basic_padding``, 2026-12-27).
        from .basic_padding import stamp_record
        text = stamp_record(text, _added, _breakdown)
        main = count_main_cards(text)
    if main != main_size:
        raise RuntimeError(
            f"assembler produced {main} main cards for {commander!r} "
            f"(expected {main_size}); refusing to emit an illegal deck"
        )

    return BuildResult(
        text=text,
        name=display_name,
        stem=stem,
        colors=(ci if ci is not None else "?"),
        nonland_count=spell_cards,
        land_count=manabase.summary.land_count,
        padded_basics=padded_basics,
        warnings=warnings,
        trimmed=trimmed,
        source=source,
        dropped_off_color=dropped_off_color,
        manabase=manabase.summary,
        partner=partner,
        bracket_target=bracket,
        bracket_estimate=bracket_estimate,
        lift_swaps=lift_swap_notes,
        lift_skipped=lift_skipped,
        steer_notes=steer_notes,
        owned_swaps=owned_swaps,
        buy_list=buy_list,
        corpus_cluster=corpus_label,
        corpus_notes=corpus_notes,
    )


def _revalidate_swaps(prev, new, reserved_keys, ci_ok, is_land=None,
                      keep=None):
    """Re-check the invariants after a personalization stage.

    On top of the three below, THE HARD GUARD (``personalize.never_cut``
    / ``is_incoming_land``): the stage is discarded if it removed a
    universal staple (Sol Ring) or a card ``keep`` names, or if a card
    it added is a land - a land in the nonland list raises the deck's
    land count above the plan.

    A stage is *supposed* to make net-zero, in-color, singleton swaps — but
    "supposed to" is not "the emitted file may break it". This guard proves
    the post-stage list still (a) has the same length (exactly-99 budget
    intact), (b) is a genuine singleton (no key repeated, none colliding with
    a committed land/basic/commander), and (c) is entirely in color identity.
    If any check fails we DISCARD the stage's output and keep the pre-stage
    list — a personalization bug degrades to "no personalization", it never
    emits an illegal deck. Returns ``(list_to_use, ok)``.
    """
    if len(new) != len(prev):
        return prev, False
    if any(personalize.never_cut(nm, keep)
           for nm in personalize.removed_cards(prev, new)):
        return prev, False
    if is_land is not None and any(
            is_land(nm) for nm in personalize.removed_cards(new, prev)):
        return prev, False
    seen: set[str] = set()
    for nm in new:
        k = name_key(nm)
        if k in reserved_keys or k in seen:
            return prev, False
        seen.add(k)
        if not ci_ok(nm):
            return prev, False
    return new, True


def _personalize(
    commanders, bracket, nonlands, manabase, ci, lookup, cmdr_keys,
    *, priority=None, keep=None, copies=None,
    coll, collection_path, enable_lift, enable_steer, owned_bias,
    deck_dir, lift_matrix, estimate_fn, is_game_changer, is_fast_mana,
    power_pool, owned_names, corpus_label=None, corpus_cluster=None,
):
    """Run the FP-014.3 stages over ``nonlands``; return the provenance.

    ``commanders`` is the full command zone (one name, or two for a partner
    pair) — every stage treats ALL of them as reserved (a swap may never
    collide with either commander) and scores synergy against the whole
    zone (a card that pairs with the PARTNER is exactly as deck-relevant as
    one that pairs with the primary).

    ``corpus_label``/``corpus_cluster`` (both None unless the flag-gated
    corpus-norms resolution in ``_assemble`` matched a measured cluster)
    enable the corpus-norms role/curve steer between the lift and bracket
    stages — see the stage comment for why that slot.

    Returns ``(nonlands, lift_notes, lift_skipped, steer_notes, owned_swaps,
    bracket_estimate, buy_list, corpus_swap_notes)``. Every stage is wrapped
    so its failure is contained, and every stage's output is re-validated by
    ``_revalidate_swaps`` before it's accepted.
    """
    lift_notes: list[str] = []
    lift_skipped: Optional[str] = None
    steer_notes: list[str] = []
    owned_swaps: list[str] = []
    bracket_estimate: Optional[int] = None
    buy_list: list[str] = []
    corpus_swap_notes: list[str] = []

    # Keys a swap candidate must never collide with: EVERY commander in the
    # command zone and every land/basic already committed (personalization
    # only trades nonlands).
    reserved: set[str] = set(cmdr_keys)
    reserved |= {name_key(land) for land in manabase.lands}
    reserved |= {name_key(b) for b in manabase.basics}

    # --- shared closures (all route through the injected ``lookup``) -------
    _land_cache: dict[str, bool] = {}

    def is_land(nm: str) -> bool:
        # The hard guard's land test (front face): no stage may put a
        # land into the nonland list.
        k = name_key(nm)
        if k not in _land_cache:
            _land_cache[k] = _is_land(nm, lookup)
        return _land_cache[k]

    def revalidate(prev, new):
        return _revalidate_swaps(prev, new, reserved, ci_ok, is_land, keep)

    _role_cache: dict[str, str] = {}

    def role_of(nm: str) -> str:
        k = name_key(nm)
        if k not in _role_cache:
            try:
                card = lookup(nm) or {}
            except Exception:  # noqa: BLE001
                card = {}
            _role_cache[k] = classify_role_extended(
                card.get("oracle_text", "") or "",
                card.get("type_line", "") or "",
            )
        return _role_cache[k]

    _corpus_role_cache: dict[str, str] = {}

    def corpus_role_of(nm: str) -> str:
        # Corpus-taxonomy twin of ``role_of``, for the norms steer ONLY.
        # The mined cluster medians are computed with ``staples.
        # role_bucket`` (base taxonomy + the documented win_condition
        # promotion), so the steer must count THIS shell with the same
        # rule — see norms_steer's taxonomy contract. Feeding it
        # ``classify_role_extended`` filed lands-matter payoffs under a
        # ``land_payoff`` bucket the corpus side doesn't have: the shell
        # read phantom draw deficits and preferentially evicted its own
        # on-theme cards.
        k = name_key(nm)
        if k not in _corpus_role_cache:
            try:
                card = lookup(nm) or {}
            except Exception:  # noqa: BLE001
                card = {}
            _corpus_role_cache[k] = role_bucket(
                card.get("oracle_text", "") or "",
                card.get("type_line", "") or "",
            )
        return _corpus_role_cache[k]

    def ci_ok(nm: str) -> bool:
        # ci is None → identity unresolved → enforce_color_identity passes
        # everything through (same degrade as the base assembler).
        if ci is None:
            return True
        kept, _dropped = enforce_color_identity([nm], ci)
        return bool(kept)

    def mv_of(nm: str) -> Optional[float]:
        try:
            card = lookup(nm)
        except Exception:  # noqa: BLE001
            return None
        if not card:
            return None
        cost = front_mana_cost(card)
        if not cost.strip() and "land" not in front_types(
                card.get("type_line") or ""):
            return None  # cost unresolved: unknown, not free.
        _pips, mv = _parse_cost(cost)
        return mv

    # Resolve the lift matrix once (both lift + steer read it). None when
    # personalization is off / no corpus is available.
    matrix = lift_matrix
    if matrix is None and deck_dir is not None and (enable_lift or enable_steer):
        try:
            matrix = lift_analysis.load_or_build_matrix(Path(deck_dir))
        except Exception:  # noqa: BLE001 — a corpus read blip disables lift.
            matrix = None

    # quality = lift deck-synergy over the ORIGINAL shell (built before any
    # swaps so all stages score against the same baseline fabric). Both
    # commanders of a pair are part of the fabric being scored against.
    base_deck_keys = set(cmdr_keys) | {name_key(n) for n in nonlands}
    quality_of = personalize.synergy_scorer(matrix, bracket, base_deck_keys)

    # --- STAGE 1: LIFT SWAPS ----------------------------------------------
    if enable_lift:
        try:
            new, lift_notes, lift_skipped = personalize.lift_swaps(
                nonlands, commander=commanders[0], bracket=bracket,
                matrix=matrix, partner=(
                    commanders[1] if len(commanders) > 1 else None
                ),
                reserved_keys=reserved, role_of=role_of, ci_ok=ci_ok,
                protect=keep, is_land=is_land,
            )
            nonlands, ok = revalidate(nonlands, new)
            if not ok:
                lift_notes = []
                lift_skipped = "lift swaps discarded (invariant re-check)"
        except Exception:  # noqa: BLE001
            lift_skipped = "lift stage error"

    # --- STAGE 1b: CORPUS-NORMS ROLE/CURVE STEER (flag-gated) -------------
    # Between lift and bracket-steer on purpose: it reshapes the ROLE MIX
    # (which lift deliberately holds fixed), and the bracket estimate must
    # be read off the settled list. Same net-zero-swap + revalidate
    # contract as every other stage; a failure or an invariant break
    # degrades to "no corpus steering", never a failed build.
    if corpus_label is not None and corpus_cluster is not None:
        try:
            new, corpus_swap_notes = corpus_themes.norms_steer(
                nonlands, label=corpus_label, cluster=corpus_cluster,
                role_of=corpus_role_of, ci_ok=ci_ok, reserved_keys=reserved,
                mv_of=mv_of, is_land=is_land, keep=keep,
            )
            nonlands, ok = revalidate(nonlands, new)
            if not ok:
                corpus_swap_notes = [
                    "corpus norms steer discarded (invariant re-check)"
                ]
        except Exception:  # noqa: BLE001
            corpus_swap_notes = []

    # --- STAGE 2: BRACKET STEERING ----------------------------------------
    if enable_steer:
        try:
            # The steering loop re-estimates after every swap, so it is THE
            # code path where the estimator's curve/archetype weights matter
            # most — and it was the one passing neither, leaving
            # curve_tight/curve_high (+/-0.5) and archetype_combo/stax
            # (+1.0/+0.5) permanently silent while steering. derive_signals
            # supplies both, routed through the injected ``lookup`` so we
            # reuse this build's Scryfall traffic instead of doubling it.
            #
            # Derived ONCE, lazily, from the first list the loop renders,
            # then reused: a steer swaps a handful of the 99, which moves
            # avg CMC by hundredths — nowhere near the 2.6/3.8 band edges —
            # and cannot change the name-based archetype scan's winner.
            # Re-deriving per iteration would cost a deck of lookups per
            # swap for no decision change. No deck_path exists yet (the file
            # is written after the build), so archetype comes from the
            # content scan.
            _steer_signals: list = []

            def _estimate_with_context(t: str) -> dict:
                if not _steer_signals:
                    _steer_signals.append(derive_signals(t, lookup=lookup))
                _avg_cmc, _archetype = _steer_signals[0]
                return estimate_bracket(
                    t, declared=bracket,
                    avg_cmc=_avg_cmc, archetype=_archetype,
                )

            _estimate = estimate_fn or _estimate_with_context
            _is_gc = is_game_changer or _default_is_game_changer()
            _is_fm = is_fast_mana or _default_is_fast_mana()
            pool = power_pool
            if pool is None:
                # Corpus-sourced power candidates: the lift picks for this
                # command-zone+shell that happen to be power cards belong to
                # THIS deck (unlike a generic "all Game Changers" list).
                pool = _default_power_pool(matrix, commanders, nonlands, bracket)

            def render_fn(nl):
                return _render_dck(
                    commanders, nl, manabase.lands, manabase.basics, copies,
                )

            class _LazyScorer:
                """The page ranking, resolved the first time the steer
                stage actually has to give a card up."""

                def __call__(self, nm):
                    scorer = priority.scorer() if priority else None
                    return scorer(nm) if scorer else ()

            new, steer_notes, bracket_estimate = personalize.steer_bracket(
                nonlands, target=bracket, render_fn=render_fn,
                estimate_fn=_estimate, is_game_changer=_is_gc,
                is_fast_mana=_is_fm, candidate_pool=pool,
                reserved_keys=reserved, ci_ok=ci_ok,
                gc_cap=personalize.GC_CAP_BY_BRACKET.get(bracket, 10 ** 9),
                is_land=is_land, keep=keep,
                priority_of=_LazyScorer() if priority is not None else None,
            )
            nonlands, ok = revalidate(nonlands, new)
            if not ok:
                steer_notes = ["bracket steer discarded (invariant re-check)"]
        except Exception:  # noqa: BLE001
            steer_notes = []

    # --- STAGE 3: COLLECTION BIAS -----------------------------------------
    if coll is not None and owned_bias:
        try:
            names = owned_names
            if names is None and collection_path is not None:
                try:
                    names = parse_collection_lines(
                        Path(collection_path).read_text(encoding="utf-8")
                    )
                except OSError:
                    names = []
            names = names or []
            _is_gc = is_game_changer or _default_is_game_changer()
            _is_fm = is_fast_mana or _default_is_fast_mana()
            # Never trade away a power card the steer stage placed — that
            # would silently re-open the bracket gap.
            protect = lambda nm: (  # noqa: E731
                _is_gc(nm) or _is_fm(nm) or bool(keep and keep(nm)))
            new, owned_swaps = personalize.apply_collection_bias(
                nonlands, collection=coll, owned_pool=names, ci_ok=ci_ok,
                role_of=role_of, mv_of=mv_of, quality_of=quality_of,
                reserved_keys=reserved, protect=protect, is_land=is_land,
            )
            nonlands, ok = revalidate(nonlands, new)
            if not ok:
                owned_swaps = []
        except Exception:  # noqa: BLE001
            owned_swaps = []

    # --- BUY-LIST: still-unowned cards in the FINAL 99 --------------------
    # Only meaningful when a collection is registered AND owned-bias is on
    # (the buy-list is the collection feature's report; --no-owned-bias
    # turns the whole feature, buy-list included, off). Basics are always
    # "owned" (owns() short-circuits them), so they never appear.
    if coll is not None and owned_bias:
        unowned = [n for n in nonlands if not owns(coll, n)]
        unowned += [land for land in manabase.lands if not owns(coll, land)]
        buy_list = sorted(dict.fromkeys(unowned))

    return (
        nonlands, lift_notes, lift_skipped, steer_notes, owned_swaps,
        bracket_estimate, buy_list, corpus_swap_notes,
    )


def _default_is_game_changer() -> Callable[[str], bool]:
    """Production Game-Changer predicate: name is on the official GC list
    (offline fallback on any failure — a GC-list blip must not crash steer).
    """
    try:
        from .game_changers import load_game_changers
        gc = {g.lower() for g in load_game_changers()}
    except Exception:  # noqa: BLE001
        gc = set()
    return lambda nm: name_key(nm) in gc


def _default_is_fast_mana() -> Callable[[str], bool]:
    """Production fast-mana predicate: reuse bracket_estimator's own
    fast-mana list so 'power' means the same thing the estimator scores."""
    try:
        from .bracket_estimator import _FAST_MANA_CARDS
        fm = set(_FAST_MANA_CARDS)
    except Exception:  # noqa: BLE001
        fm = set()
    return lambda nm: name_key(nm) in fm


def _default_power_pool(matrix, commanders, nonlands, bracket) -> list[str]:
    """Corpus-sourced candidate power cards for the steer stage.

    ``commanders`` is the full command zone (one or two names — a partner
    pair contributes BOTH to the deck-key set, so candidates that pair with
    the partner rank just as they should). The lift candidates for this
    zone+shell are, by construction, cards the harvested community pairs
    with THIS deck — so when some of them are Game Changers / fast mana
    they're commander-appropriate power to add (far better than a blind
    'every GC in-color' list). Empty when there's no usable corpus: without
    a source we can only soften, never add — the honest limit, reported in
    the steer notes.
    """
    if not matrix or matrix.get("too_small"):
        return []
    deck_keys = {name_key(c) for c in commanders} | {
        name_key(n) for n in nonlands
    }
    try:
        cands = lift_analysis.lift_candidates(
            matrix, deck_keys, bracket=bracket, limit=30,
        )
    except Exception:  # noqa: BLE001
        return []
    return [c["card"] for c in cands]


def _backup_existing(out_path: Path, new_text: str) -> Optional[Path]:
    """Keep the file a build is about to replace.

    ``commander-build`` writes ``[USER] <name> [B<n>].dck``; building the
    same commander twice used to overwrite the first file with no copy,
    hand edits included. The old file is copied to
    ``dck_utils.backup_path`` (``<name>.bak``, or a timestamped name when
    that is taken) unless its content is identical to the new build.
    Returns the backup path, or None when nothing was backed up.
    """
    from .dck_utils import backup_path
    try:
        if not out_path.exists():
            return None
        old = out_path.read_bytes()
        if old == new_text.encode("utf-8"):
            return None
        target = backup_path(out_path)
        target.write_bytes(old)
        return target
    except OSError:
        return None


def _render_dck(
    commanders: list[str],
    nonlands: list[str],
    lands: list[str],
    basics: dict[str, int],
    copies: Optional[dict[str, int]] = None,
) -> str:
    """Render the Forge ``.dck`` text: [metadata]/[Commander]/[Main].

    ``copies`` gives the quantity of an "any number of copies" card
    (``{"Rat Colony": 24}``); every other nonland is one copy.

    ``commanders`` is the full command zone — one line per commander, so a
    partner pair renders TWO ``1 <name>`` lines under [Commander] (which is
    exactly what makes ``dck_utils.main_target`` read 98 back off the file:
    the section IS the source of truth for the main-size invariant).

    Matches ``moxfield_import.to_dck``'s section layout so the dashboard and
    improve loop accept the file unchanged. ``lands`` are the singleton
    nonbasic lands (kept-from-seed + topped-up fixing); ``basics`` is the
    basic-land multiset. Card lines are name-only (no ``|SET|CN`` edition
    tail) — Forge falls back to any printing, and resolving an exact printing
    per card would mean a Scryfall round-trip for the whole main. The
    ``Name=`` here is a placeholder; the caller stamps the real stem via
    ``dck_meta.rewrite_name``.
    """
    lines = ["[metadata]", "Name=", "[Commander]"]
    lines.extend(f"1 {nm}" for nm in commanders)
    lines.append("[Main]")
    copies = copies or {}
    lines.extend(f"{copies.get(nm, 1)} {nm}" for nm in nonlands)
    lines.extend(f"1 {nm}" for nm in lands)  # singleton nonbasic lands.
    lines.extend(f"{qty} {basic}" for basic, qty in basics.items() if qty > 0)
    # EDHREC and Scryfall name a double-faced card "Front // Back";
    # Forge drops such a line and wants the front face (2026-12-28).
    from .forge_names import forge_deck_text
    return forge_deck_text("\n".join(lines) + "\n")


def build_deck(
    commander: str,
    bracket: int,
    collection_path: Optional[Path] = None,
    *,
    partner: Optional[str] = None,
    fetch_avg: Optional[Callable] = None,
    fetch_page: Optional[Callable] = None,
    resolve_ci: Optional[Callable[[str], Optional[str]]] = None,
    lookup: Optional[Callable[[str], Optional[dict]]] = None,
    name: Optional[str] = None,
    enable_lift: bool = True,
    enable_steer: bool = True,
    owned_bias: bool = True,
    enable_corpus_norms: bool = True,
    deck_dir: Optional[Path] = None,
    **personalize_kwargs,
) -> str:
    """Build a legal Commander deck (99 main for one commander, 98 + two
    [Commander] lines when ``partner`` is given) and return the Forge
    ``.dck`` TEXT (the caller decides where to write it).

    Thin wrapper over ``_assemble`` — see that function and the module
    docstring for the full contract and the honest scope notes (including
    the partner offline-validation policy). The FP-014.3 toggles +
    injectable seams pass straight through (``**personalize_kwargs``
    forwards the lift-matrix / estimator / power-pool test hooks).
    """
    return _assemble(
        commander,
        bracket,
        collection_path,
        partner=partner,
        fetch_avg=fetch_avg,
        fetch_page=fetch_page,
        resolve_ci=resolve_ci,
        lookup=lookup,
        name=name,
        enable_lift=enable_lift,
        enable_steer=enable_steer,
        owned_bias=owned_bias,
        enable_corpus_norms=enable_corpus_norms,
        deck_dir=deck_dir,
        **personalize_kwargs,
    ).text


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main(argv=None) -> int:
    """``commander-build`` — assemble a from-scratch deck for a commander.

    Writes ``[USER] <name> [B<n>].dck`` into the deck dir and prints the
    path plus a one-line summary. EDHREC-unavailable errors print cleanly
    (no stacktrace).
    """
    parser = argparse.ArgumentParser(
        prog="commander-build",
        description=(
            "Build a legal 99-card Commander deck from a commander + target "
            "bracket. Coherence is seeded from EDHREC's average deck (see "
            "FP-014); the manabase is basics-only in this first cut."
        ),
    )
    parser.add_argument("--commander", required=True,
                        help="Commander card name (e.g. \"Krenko, Mob Boss\").")
    parser.add_argument("--partner", default=None, metavar="NAME",
                        help="Second commander for a partner pair (e.g. "
                             "\"Haldan, Avid Arcanist\"). The deck gets two "
                             "[Commander] lines, a 98-card main, and the "
                             "UNION of both color identities. Partner "
                             "legality is checked from local card data when "
                             "available (see the build module's policy).")
    parser.add_argument("--bracket", type=int, default=3,
                        help="Target power bracket 1-5 (default 3 = Clash).")
    parser.add_argument("--deck-dir", "--out", dest="deck_dir", default=None,
                        help="Directory to write the .dck into "
                             "(default: the project's commander deck dir).")
    parser.add_argument("--collection", default=None,
                        help="Path to a collection file. Enables owned-card "
                             "bias (FP-014.3) unless --no-owned-bias is set.")
    # FP-014.3 personalization toggles — each stage is ON by default (it is
    # the point of a from-scratch build); these turn a stage off.
    parser.add_argument("--no-lift", dest="enable_lift", action="store_false",
                        help="Disable lift-driven synergy swaps (FP-014.3).")
    parser.add_argument("--no-steer", dest="enable_steer", action="store_false",
                        help="Disable bracket steering (FP-014.3).")
    parser.add_argument("--no-owned-bias", dest="owned_bias",
                        action="store_false",
                        help="Disable owned-card bias even when a "
                             "--collection is given (FP-014.3).")
    parser.add_argument("--no-corpus-norms", dest="enable_corpus_norms",
                        action="store_false",
                        help="Disable mined corpus-norms steering even when "
                             f"the {corpus_themes.FLAG_ENV} flag is set "
                             "(corpus_themes).")
    parser.set_defaults(enable_lift=True, enable_steer=True, owned_bias=True,
                        enable_corpus_norms=True)
    # FP-014.4 HAND-OFF (the validation moat): after building, optionally
    # hand the fresh .dck straight to commander-improve so the from-scratch
    # pile gets MEASURED (Forge A/B sims) and tuned. Gated behind explicit
    # opt-in because it costs real Forge wall-time AND Anthropic tokens — a
    # from-scratch build must never silently trigger that. ``--improve`` with
    # no value runs a sensible default number of rounds; ``--improve N`` sets
    # the round budget.
    parser.add_argument(
        "--improve", dest="improve_rounds", nargs="?", type=int,
        const=3, default=None, metavar="ROUNDS",
        help="After building, hand the deck to commander-improve for ROUNDS "
             "greedy Forge-sim tuning rounds (default 3). Costs Forge time + "
             "Anthropic tokens - opt-in only.",
    )
    args = parser.parse_args(argv)

    if args.bracket not in (1, 2, 3, 4, 5):
        parser.error(f"--bracket must be 1-5, got {args.bracket}")

    collection_path = Path(args.collection) if args.collection else None
    deck_dir = Path(args.deck_dir) if args.deck_dir else DECK_OUT_DIR
    try:
        result = _assemble(
            args.commander,
            args.bracket,
            collection_path,
            partner=args.partner,
            # The corpus lift matrix is read from the deck dir the build
            # writes into — the same pool the harvester/improve loop use.
            deck_dir=deck_dir,
            enable_lift=args.enable_lift,
            enable_steer=args.enable_steer,
            owned_bias=args.owned_bias,
            enable_corpus_norms=args.enable_corpus_norms,
        )
    except ValueError as exc:
        # Clean, user-facing message (e.g. "cannot build: no EDHREC data
        # for <commander>") — never a stacktrace.
        print(str(exc))
        return 1

    deck_dir.mkdir(parents=True, exist_ok=True)
    out_path = deck_dir / f"{result.stem}.dck"
    backup = _backup_existing(out_path, result.text)
    out_path.write_text(result.text, encoding="utf-8")

    colors = result.colors or "colorless"
    print(f"Wrote {out_path}")
    if backup is not None:
        print(f"  the previous file was kept as {backup.name}")
    # Partner pair: name both commanders + the UNION identity explicitly —
    # the single-commander summary line below stays untouched so existing
    # output (and anything scraping it) is unchanged when --partner is off.
    if result.partner:
        print(
            f"  commanders: {args.commander} + {result.partner}   "
            f"union identity: {colors}   main target: 98"
        )
    print(
        f"  name: {result.name}   colors: {colors}   "
        f"nonland: {result.nonland_count}   land: {result.land_count}   "
        f"source: {result.source}"
    )
    # FP-014.2 manabase quality: per-color sources vs target so the manabase
    # is inspectable at a glance (not just a land count).
    for line in result.manabase.format_lines():
        print(line)
    if result.dropped_off_color:
        print(f"  dropped off-color: {', '.join(result.dropped_off_color)}")
    if result.trimmed:
        print(f"  trimmed to fit ({len(result.trimmed)}, least-played "
              f"first): {', '.join(result.trimmed)}")
    for line in result.warnings:
        print(f"  {line}")

    # ---- FP-014.3 personalization summary --------------------------------
    if result.lift_swaps:
        print(f"  lift swaps ({len(result.lift_swaps)}):")
        for note in result.lift_swaps:
            print(f"    - {note}")
    elif result.lift_skipped:
        print(f"  lift swaps: skipped - {result.lift_skipped}")
    if result.corpus_cluster:
        print(f"  corpus norms: cluster {result.corpus_cluster}")
        for note in result.corpus_notes:
            print(f"    - {note}")
    if result.bracket_estimate is not None:
        verdict = (
            "meets target" if result.bracket_estimate == result.bracket_target
            else ("below target" if result.bracket_estimate <
                  result.bracket_target else "above target")
        )
        print(
            f"  bracket: estimate B{result.bracket_estimate} vs "
            f"target B{result.bracket_target} ({verdict})"
        )
        for note in result.steer_notes:
            print(f"    - {note}")
    if result.owned_swaps:
        print(f"  owned-bias swaps ({len(result.owned_swaps)}):")
        for note in result.owned_swaps:
            print(f"    - {note}")
    if collection_path is not None and args.owned_bias:
        print(f"  buy-list (still unowned): {len(result.buy_list)} card(s)")

    # ---- FP-014.4 HAND-OFF to commander-improve (explicit opt-in) --------
    # We DELEGATE to improve_main rather than re-implement the loop: it owns
    # deck resolution, bracket inference, the sub-threshold sim-games warning,
    # intent learning, and the greedy keep-if-better contract. Passing the
    # freshly-written stem + the same deck-dir + bracket means improve reads
    # exactly the file we just wrote (Name= stamped, dashboard-loadable). Its
    # exit code is returned so a failed tuning run is visible to the caller.
    if args.improve_rounds is not None:
        print(
            f"\n[build] handing {result.stem!r} to commander-improve for "
            f"{args.improve_rounds} round(s) (Forge + Anthropic time)...",
            flush=True,
        )
        from .improve import improve_main
        return improve_main([
            "--deck", result.stem,
            "--deck-dir", str(deck_dir),
            "--bracket", str(args.bracket),
            "--rounds", str(args.improve_rounds),
        ])
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
