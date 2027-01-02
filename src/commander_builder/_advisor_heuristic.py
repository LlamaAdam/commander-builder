"""EDHREC-heuristic recommender for the deck improvement advisor.

The default (no-LLM, no Moxfield-peer) recommender. Pulls
high-synergy + top-cards lists from a fetched EDHREC commander
page, filters universal staples, applies role-tag re-ranking from
the deck's diagnosis (if present), and emits SwapRecommendations
for adds + cuts.

Extracted from ``improvement_advisor.py`` as part of the per-source
module split. External code keeps importing from
``commander_builder.improvement_advisor``.
"""

from __future__ import annotations

import json
import re
from typing import Optional

from ._advisor_models import DeckDiagnosis, SwapRecommendation
from ._advisor_role_helpers import _role_for_card
from .edhrec_client import AverageDeck, CardEntry, CommanderPage
from .staples import (
    is_land,
    is_politics_card_name,
    is_universal_staple,
    politics_guard_enabled,
)


# ---------------------------------------------------------------------------
# Tribal-bypass helpers: avoid recommending cuts of cards that share the
# commander's tribal subtype (Angel, Dragon, Goblin, ...) just because
# EDHREC's commander-specific lists are thin. CACHE-ONLY -- never touches the
# network -- so cold/uncached cards quietly fall through to the existing cut
# behavior instead of stalling the audit on a Scryfall fetch.
# ---------------------------------------------------------------------------

def _cached_scryfall(card_name: str) -> Optional[dict]:
    """Return the on-disk Scryfall snapshot for ``card_name`` or ``None``.
    No network. Mirrors ``scryfall_client.lookup_card``'s cache-read step."""
    from .scryfall_client import _cache_path
    try:
        p = _cache_path(card_name)
    except Exception:  # noqa: BLE001
        return None
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _commander_tribal_subtype(commander_name: str) -> Optional[str]:
    """If the commander has a creature subtype that its own oracle text
    references (e.g. ``Legendary Creature -- Angel`` + oracle text mentioning
    "Angels"), return that subtype as the deck's tribal theme. Returns
    ``None`` for non-tribal commanders or on a Scryfall-cache miss."""
    data = _cached_scryfall(commander_name)
    if not data:
        return None
    from .card_text import card_type_line, rules_text
    type_line = card_type_line(data)
    oracle = rules_text(data).lower()
    if "—" not in type_line and "--" not in type_line:
        # Multi-face / split cards may concatenate; pick the first face.
        return None
    # First face only -- DFC / split cards join faces with " // ".
    first_face = type_line.split(" // ", 1)[0]
    # Subtypes live after the em-dash (or ASCII "--" on some snapshots).
    sep = "—" if "—" in first_face else "--"
    parts = first_face.split(sep, 1)
    if len(parts) < 2:
        return None
    subtype_tokens = [t for t in parts[1].split() if t.isalpha()]
    for st in subtype_tokens:
        st_lc = st.lower()
        # Match singular OR plural occurrence: "Angel" / "Angels".
        if re.search(rf"\b{re.escape(st_lc)}s?\b", oracle):
            return st
    return None


def _card_has_subtype(card_name: str, subtype: str) -> bool:
    """True iff ``card_name``'s cached type line contains ``subtype``."""
    data = _cached_scryfall(card_name)
    if not data:
        return False
    type_line = (data.get("type_line") or "").lower()
    return subtype.lower() in type_line


# How many candidate adds + cuts to recommend. Bumped from 8 → 12
# on 2026-05-14 when the heuristic gained two additional add
# buckets (new_cards from EDHREC's "New Cards" section + average-
# deck cards from EDHREC's bracket-specific sample build). With
# 4 buckets feeding candidates_for_add the old 8-card cap was
# trimming most of the average-deck pool — and average_deck is
# the highest-confidence signal we have for "cards a tuned deck
# of this commander runs."
_DEFAULT_ADD_LIMIT = 12
_DEFAULT_CUT_LIMIT = 8

# Inclusion% threshold below which a card is unlikely to be a top add.
MIN_INCLUSION_PCT_FOR_ADD = 30.0

# Synergy% threshold for the "high synergy" buckets — these get
# prioritized even if their inclusion is moderate.
MIN_SYNERGY_PCT = 25.0

# Minimum combined size of EDHREC's recognized cards below which
# we don't emit cut recommendations. Originally introduced
# 2026-05-14 when the parser only captured 25 cards/commander
# (top + high_synergy + new); follow-up investigation revealed
# EDHREC actually ships 200+ cards per commander across 14
# sections, and the parser was discarding 90%. The expanded
# parser (commit f8e9b7f) now feeds the full ~200-card pool
# into ``edhrec_page.all_known_cards()``, so this threshold
# returns to its original safety-net role: catch genuinely-
# broken pages (commander too obscure for EDHREC to have data),
# not papering over a parser bug.
#
# 50 is a conservative floor — the typical commander has 200+
# cards, so anything below 50 indicates a fundamentally degraded
# page response and we shouldn't emit cuts.
MIN_EDHREC_SIGNAL_FOR_CUTS = 50


# Map diagnosis weakness keywords to the role buckets that address them.
# Order in each tuple matters — leftmost role is the strongest match
# for that weakness, used to break ties in priority ranking.
#
# Both ``finisher`` and ``win_condition`` are listed together for
# closer-related diagnoses because they're synonyms from the user's
# perspective ("this deck can't close games"). Before the
# 2026-05-13 role-classifier consolidation only the base
# ``finisher`` taxonomy was in play; after consolidation cards
# like Coalition Victory / Insurrection / Triumph of the Hordes
# now tag as ``win_condition`` and would have been ignored by the
# rerank if we listed only ``finisher`` here.
_SIGNAL_TO_ROLES: list[tuple[str, tuple[str, ...]]] = [
    # "no closer / finisher" → bring in finishers/wincons, then wipes
    ("closer", ("finisher", "win_condition", "wipe")),
    ("finisher", ("finisher", "win_condition", "wipe")),
    # "low win rate" → assume offense problem; finishers + draw to dig
    ("low win rate", ("finisher", "win_condition", "draw", "tutor")),
    # "offense, not defense" → finisher + draw (survives, just doesn't close)
    ("offense, not defense", ("finisher", "win_condition", "tutor", "draw")),
    # "defense / sustain is weak" → wipe (clear board) + protection
    ("defense", ("wipe", "protection", "removal")),
    # "early aggression / no T1-T3 interaction" → cheap removal + ramp + protection
    ("early aggression", ("removal", "ramp", "protection")),
    ("T1-T3", ("removal", "ramp", "protection")),
    # "high draw rate" (signal text) → finisher / closer
    ("high draw rate", ("finisher", "win_condition", "wipe", "tutor")),
]


def _signals_to_priority_roles(signals: list[str]) -> list[str]:
    """Translate weakness-signal phrases into a deduplicated,
    priority-ordered role list. The earliest match in each signal
    contributes the strongest role, with later signals adding
    progressively lower-priority roles.

    Returns at most 4 unique roles. Empty signals → empty list (no
    re-ranking, fall back to default ordering).
    """
    out: list[str] = []
    for signal in signals:
        lc = signal.lower()
        for keyword, roles in _SIGNAL_TO_ROLES:
            if keyword in lc:
                for r in roles:
                    if r not in out:
                        out.append(r)
                break
    return out[:4]


# ---------------------------------------------------------------------------
# FP-015 CardScore adapters (opt-in, default OFF).
#
# These translate between what this module already has in scope at its two
# ranking seams and ``card_score``'s API. They are deliberately thin and
# fail-quiet: with the flag off none of them run, and with the flag on a
# failure inside any of them falls back to the pre-FP-015 ordering rather
# than taking down an audit. ``CardScore`` is a ranking prior, not a power
# rating — no string produced here presents a score as card quality.
# ---------------------------------------------------------------------------

def _commander_reading_shield(deck_cards, commander_name: str) -> frozenset:
    """Lowercased names the commander reading shields from absence cuts;
    empty unless ``COMMANDER_BUILDER_COMMANDER_READING`` is set. Cache-only
    and fail-quiet, like the tribal and politics shields."""
    try:
        from . import commander_reading as cr
        if not cr.is_enabled():
            return frozenset()
        return cr.shielded_names(cr.read_names(
            commander_name, deck_cards, lookup=cr.cache_only_lookup))
    except Exception:  # noqa: BLE001 - a shield must never fail an audit
        return frozenset()


def _card_score_enabled() -> bool:
    """True when ``COMMANDER_BUILDER_CARD_SCORE`` opts this run in."""
    try:
        from .card_score import is_enabled
        return is_enabled()
    except Exception:  # noqa: BLE001
        return False


def _card_score_context(deck_cards, edhrec_page, average_deck,
                        deck_text="", commander_names=None):
    """Build the ``card_score.DeckContext`` for this audit.

    Uses ``_cached_scryfall`` (cache-only, no network) as the lookup, so
    every card_score derivation that honors the injected seam stays off
    the wire. (``role_fit`` still routes through ``staples.lookup_card``,
    which this cannot inject — see ``card_score``'s module docstring.)
    The bracket comes from EDHREC's average-deck slug when we fetched one —
    that is the only bracket signal in scope at these seams; without it
    the bracket-dependent gate/modifiers simply don't fire.

    ``deck_text`` is the raw ``.dck`` blob when the caller holds it, and
    it MATTERS: the context's text-derived math (``manabase``,
    ``effective_lands``) reads quantities off the text, so without it a
    stacked ``27 Mountain`` line collapses to 1 Mountain, ``mana_fit``
    reports every color massively short, and every mana producer gets
    inflated by up to the component's full weight. ``deck_cards`` still
    supplies the (sorted, deterministic) name list the per-name
    derivations iterate.
    """
    from . import card_score
    from .edhrec_client import bracket_from_slug
    bracket = bracket_from_slug(getattr(average_deck, "bracket_slug", None))
    # ALL the deck's commanders when the caller knows them (2027-01-01):
    # with only the page's one name, a partner deck's colour identity was
    # the first partner's alone and every add in the second partner's
    # colour was gated to a score of 0.
    commander = getattr(edhrec_page, "commander_name", "") or ""
    names = [n for n in (commander_names or []) if n] or (
        [commander] if commander else [])
    return card_score.deck_context(
        deck_text=deck_text or "",
        deck_cards=sorted(deck_cards),
        commander_names=names,
        bracket=bracket,
        lookup=_cached_scryfall,
    )


def _score_add(rec: SwapRecommendation, ctx):
    """Score one add rec, reusing the numbers already in its evidence.

    ``inclusion_pct``, ``synergy_pct`` and ``role`` were written into
    ``evidence`` a few lines above; passing them through means the
    scorer re-derives nothing. The breakdown is written BACK into
    ``evidence["card_score"]`` — that dict already flows to the UI, so
    the component breakdown surfaces with no schema change.
    """
    from . import card_score
    ev = rec.evidence or {}
    inclusion, synergy = ev.get("inclusion_pct"), ev.get("synergy_pct")
    # EDHREC's average-deck endpoint returns names only, so its entries
    # carry 0.0 / 0.0. That is "not measured", and the scorer treats only
    # None as missing: passed through as numbers, the strongest bucket
    # was scored DOWN as zero-synergy (2027-01-01).
    if ev.get("source") == "edhrec.average_deck" or (
            not inclusion and not synergy):
        inclusion = synergy = None
    try:
        result = card_score.score_card(
            rec.card, ctx,
            inclusion_pct=inclusion,
            synergy_pct=synergy,
            role=ev.get("role"),
        )
    except Exception:  # noqa: BLE001 — a bad card must not stop the audit
        return card_score.CardScore(card=rec.card, total=0.0, base=0.0,
                                    components={})
    rec.evidence["card_score"] = result.as_evidence()
    return result


def _card_score_cut_order(deck_cards, edhrec_page, average_deck, fallback,
                          deck_text="", commander_names=None):
    """Cut iteration order by ``100 - CardScore(card | deck - card)``.

    Guard-railed names (``Protect=``, role floors, the 33 effective-land
    floor, in-deck combo pieces) never appear. An EMPTY result is a real
    answer ("every card is protected, propose no cuts"), not a failure —
    only an exception falls back to the caller's alphabetical order,
    because silently reverting on empty would hand the alphabetical loop
    exactly the cards the guard rails just refused.
    """
    try:
        from . import card_score
        ctx = _card_score_context(deck_cards, edhrec_page, average_deck,
                                  deck_text=deck_text,
                                  commander_names=commander_names)
        return card_score.cut_order(sorted(deck_cards), ctx)
    except Exception:  # noqa: BLE001
        return fallback


def _heuristic_swap_recommendations(
    deck_cards: set[str],
    edhrec_page: CommanderPage,
    add_limit: int = _DEFAULT_ADD_LIMIT,
    cut_limit: int = _DEFAULT_CUT_LIMIT,
    diagnosis: Optional[DeckDiagnosis] = None,
    average_deck: Optional[AverageDeck] = None,
    tag_pages: Optional[list[CommanderPage]] = None,
    # Backward compat for callers that still pass ``tag_page=`` —
    # promoted to a list internally. Drop in a future version.
    tag_page: Optional[CommanderPage] = None,
    # Recency signal: lowercased names of cards currently trending on
    # EDHREC's time-windowed ``/top`` view (``edhrec_client.fetch_top_cards``).
    # A candidate add that is ALSO trending gets floated up in the ranking
    # and annotated — a card spiking this month is a stronger add than a
    # stale all-time staple. Only *re-ranks existing commander-relevant
    # candidates*; it never introduces off-archetype/off-color cards, so a
    # bad/empty fetch can only fail to boost, never add noise.
    trending: Optional[set[str]] = None,
    # Raw ``.dck`` text of the deck under audit. The heuristic itself
    # only needs the name set, but the FP-015 scoring seam derives
    # manabase + effective-land counts from deck TEXT — without the real
    # text every stacked line ("27 Mountain") collapses to 1x and
    # ``mana_fit`` reports phantom color deficits. Callers holding the
    # file should always pass it; ``None`` keeps the synthesized-1x
    # behavior for name-set-only callers.
    deck_text: Optional[str] = None,
    # Every commander of the deck (a partner pair has two). Used for the
    # card-score context's colour identity and so a commander is never
    # offered as an add. ``None`` keeps the page's single name.
    commander_names: Optional[list[str]] = None,
) -> list[SwapRecommendation]:
    """Pure-data swap proposals from EDHREC inclusion-% deltas.

    Adds: cards EDHREC ranks high (top_cards or high_synergy) that
    are NOT already in the deck. Cuts: cards in the deck that
    AREN'T in EDHREC's top-cards list (likely off-archetype). No
    LLM, no card-text reasoning — just statistical co-inclusion.

    If ``edhrec_page`` is ``None`` (commander missing from EDHREC,
    network blip, slug mismatch), returns an empty list rather than
    crashing the audit. The caller still produces a valid
    AdviceReport with zero swaps, which the UI surfaces as "no
    audit suggestions available."

    ``average_deck`` (optional) is EDHREC's bracket-specific sample
    build for this commander — a coherent 73-98 card reference
    deck. When provided:
      - Cards in the average deck join ``edhrec_known`` for the
        cut decision (high-confidence "this DOES belong here"
        signal — EDHREC built a deck containing it).
      - Cards in the average deck but NOT in the user's deck
        surface as a new add bucket (``source: edhrec.average_deck``).
    """
    if edhrec_page is None:
        return []
    # Normalize ``tag_pages``: accept either the plural list-form
    # or the singular ``tag_page`` form (back-compat for early
    # callers + the 2-phase tag/themes wiring). After this block
    # ``tag_pages`` is always a list (possibly empty).
    if tag_pages is None:
        tag_pages = [tag_page] if tag_page else []
    elif tag_page is not None and tag_page not in tag_pages:
        tag_pages = list(tag_pages) + [tag_page]
    recs: list[SwapRecommendation] = []
    # FRONT-FACE KEYS (2026-12-28). EDHREC names a double-faced card
    # ``A // B``; a .dck names it ``A``. Compared by lowercase name the two
    # never matched, so a DFC already in the deck was suggested as an add
    # AND, being "absent from EDHREC", as a cut: the same card on both
    # lists. ``collection.match_key`` (case-folded front face) is used on
    # both sides of every deck-versus-EDHREC comparison below.
    from .collection import match_key
    deck_card_keys = {match_key(c) for c in deck_cards}
    # The command zone is part of what the deck has.
    held_keys = deck_card_keys | {match_key(c) for c in (commander_names or [])}

    # Adds — pull from high-synergy first (commander-specific signal),
    # then top cards (color staples), then new cards (recent
    # printings that EDHREC's "New Cards" section surfaces for this
    # commander). The 2026-05-14 audit revealed ``new_cards`` was
    # parsed but never used in recommendations — surfacing it
    # closes the gap for recently-printed archetype additions.
    #
    # Track which candidate came from which bucket so we can label
    # the rationale string honestly ("new printing" vs "high
    # synergy") and so the audit log can disambiguate sources.
    candidates_for_add: list[CardEntry] = []
    candidate_bucket: dict[str, str] = {}  # card_name_lc → bucket label
    seen: set[str] = set()
    for c in edhrec_page.high_synergy_cards:
        if c.synergy_pct >= MIN_SYNERGY_PCT and match_key(c.name) not in seen:
            candidates_for_add.append(c)
            candidate_bucket[match_key(c.name)] = "high_synergy"
            seen.add(match_key(c.name))
    for c in edhrec_page.top_cards:
        if c.inclusion_pct >= MIN_INCLUSION_PCT_FOR_ADD and match_key(c.name) not in seen:
            candidates_for_add.append(c)
            candidate_bucket[match_key(c.name)] = "top_cards"
            seen.add(match_key(c.name))
    # Owner rule (2026-12-29): a card in 60%+ of this commander's decks
    # is always a candidate, wherever EDHREC lists it. ``top_cards`` holds
    # only the first handful; the rest sit in the per-type sections
    # (Creatures, Enchantments, ...), which were never read for adds.
    from .popular_missing import is_popular
    from .staples import is_basic_land
    for section_entries in (edhrec_page.category_lists or {}).values():
        for c in section_entries:
            if (is_popular(c.inclusion_pct) and match_key(c.name) not in seen
                    and not is_basic_land(c.name)):
                candidates_for_add.append(c)
                candidate_bucket[match_key(c.name)] = "popular_cards"
                seen.add(match_key(c.name))
    # Average-deck candidates BEFORE new_cards: average_deck is a
    # coherent sample build for this commander at this bracket —
    # every card was deliberately included, the strongest possible
    # "tuned decks run this" signal. New cards are interesting
    # but lower-confidence (early-adopter inclusion data).
    if average_deck:
        for c in average_deck.cards:
            # Basics are listed in the sample deck; "add Plains" to a
            # deck that runs only Island is not advice.
            if is_basic_land(c.name):
                continue
            if match_key(c.name) not in seen:
                candidates_for_add.append(c)
                candidate_bucket[match_key(c.name)] = "average_deck"
                seen.add(match_key(c.name))
    # Tag-page candidates: each EDHREC ``/tags/<slug>`` page (one
    # per detected tribe + detected theme) surfaces the BROADER
    # archetype pool for that slug. We only pull top +
    # high_synergy (not the per-category lists) to avoid flooding
    # the candidate list — those are reserved for the cut-decision
    # known-set fold-in below.
    #
    # Each tag-page rec is annotated with the source slug so the
    # rationale can disambiguate ("from EDHREC tokens archetype"
    # vs "from EDHREC dragons archetype").
    candidate_tag_slug: dict[str, str] = {}  # card_lc → source slug
    for tp in tag_pages:
        for c in tp.high_synergy_cards:
            if c.synergy_pct >= MIN_SYNERGY_PCT and match_key(c.name) not in seen:
                candidates_for_add.append(c)
                candidate_bucket[match_key(c.name)] = "tag_high_synergy"
                candidate_tag_slug[match_key(c.name)] = tp.slug
                seen.add(match_key(c.name))
        for c in tp.top_cards:
            if c.inclusion_pct >= MIN_INCLUSION_PCT_FOR_ADD and match_key(c.name) not in seen:
                candidates_for_add.append(c)
                candidate_bucket[match_key(c.name)] = "tag_top_cards"
                candidate_tag_slug[match_key(c.name)] = tp.slug
                seen.add(match_key(c.name))
    # New-card candidates: EDHREC's "New Cards" section ships the
    # 5 most-recently-printed cards that have already accumulated
    # inclusion data for this commander. They're often interesting
    # adds because the meta hasn't fully absorbed them — early-
    # adopter signal. No inclusion floor (these are new, the
    # numbers haven't matured); just dedupe against earlier
    # buckets.
    for c in edhrec_page.new_cards:
        if match_key(c.name) not in seen:
            candidates_for_add.append(c)
            candidate_bucket[match_key(c.name)] = "new_cards"
            seen.add(match_key(c.name))

    # Build the full add-recommendation list first, then re-rank.
    add_recs: list[SwapRecommendation] = []
    for c in candidates_for_add:
        if match_key(c.name) in held_keys:
            continue
        # Skip universal staples - they're noise in the must-add list.
        # NOT when 60%+ of this commander's decks run the card (owner,
        # 2026-12-29: leaving Arcane Signet at 80% unrecommended was a
        # grading error, not a judgement call the tool should make).
        if is_universal_staple(c.name) and not is_popular(c.inclusion_pct):
            continue
        # Pull the bucket we recorded when this candidate was
        # added — preserves the new_cards distinction (which the
        # heuristic-after-the-fact ``high_synergy if synergy_pct``
        # check would have mislabeled as top_cards for any
        # zero-synergy new card).
        bucket = candidate_bucket.get(match_key(c.name), "top_cards")
        # Categorize the recommendation by role so the advice
        # surface can group adds by ramp/draw/removal/finisher
        # rather than show a flat list.
        role = _role_for_card(c.name)
        # `inclusion_pct` from EDHREC is actually a raw deck count
        # (e.g. 30627 — "this card appears in 30627 decks"), not a
        # percentage. Render it as a count so the rationale doesn't
        # read "in 30627% of decks". If the value is small (≤100)
        # we treat it as a real percentage; otherwise format as a
        # deck count.
        if 0 < c.inclusion_pct <= 100:
            inclusion_phrase = f"{c.inclusion_pct:.0f}% of decks"
        elif c.inclusion_pct > 100:
            inclusion_phrase = f"{int(c.inclusion_pct):,} decks"
        else:
            # 0.0 is "EDHREC gave no figure" (new printings, tag pages
            # without one), not "in 0 decks".
            inclusion_phrase = "its lists (no deck share given)"
        # New-card rationale gives the user a reason to consider
        # an unfamiliar pick: "recently printed for this commander."
        # EDHREC ranks new_cards by early-inclusion signal, so the
        # cards here aren't random — they're cards the meta is
        # actively trying.
        if bucket == "new_cards":
            reason_text = (
                f"EDHREC new printing: in {inclusion_phrase}"
                + (f", synergy {c.synergy_pct:.0f}%" if c.synergy_pct else "")
                + " - recently added to the meta for this commander"
            )
        elif bucket == "average_deck":
            # Average-deck cards don't carry inclusion%/synergy
            # numbers (the endpoint returns just names), so the
            # rationale leans on the bracket context instead.
            bracket_label = (
                (average_deck.bracket_slug or "average").replace("-", " ")
                if average_deck else "average"
            )
            reason_text = (
                f"in EDHREC's {bracket_label} sample deck for this "
                f"commander"
            )
        elif bucket.startswith("tag_"):
            # Tag-page sourced. Use the per-card source slug map so
            # the rationale carries the SPECIFIC archetype the rec
            # came from (e.g. "dragons" vs "tokens" — a deck with
            # multiple detected themes may pull from both).
            archetype_label = candidate_tag_slug.get(
                match_key(c.name), "archetype",
            ).replace("-", " ")
            sub_bucket = bucket[len("tag_"):]
            reason_text = (
                f"EDHREC {archetype_label} archetype "
                f"{sub_bucket.replace('_', ' ')}: in "
                f"{inclusion_phrase}"
                + (f", synergy {c.synergy_pct:.0f}%"
                   if c.synergy_pct else "")
            )
        else:
            reason_text = (
                f"EDHREC {bucket}: in {inclusion_phrase}"
                + (f", synergy {c.synergy_pct:.0f}%" if c.synergy_pct else "")
            )
        is_trending = bool(trending) and c.name.lower() in trending
        if is_trending:
            reason_text += " - trending now on EDHREC /top"
        add_recs.append(SwapRecommendation(
            card=c.name,
            action="add",
            reason=reason_text,
            evidence={
                "inclusion_pct": c.inclusion_pct,
                "synergy_pct": c.synergy_pct,
                "source": f"edhrec.{bucket}",
                "role": role,
                "trending": is_trending,
            },
        ))

    # Re-rank by diagnosis priority roles (primary) then trending status
    # (secondary). Adds whose role is in the priority list float to the top
    # in listed order; within the same role-rank, cards currently trending
    # on EDHREC /top come first. When there's no diagnosis, role-rank is
    # constant so trending becomes the primary key (a recency boost over the
    # default synergy-then-top order). Stable sort preserves intra-key order.
    #
    # FP-015 SEAM. When the operator opts into ``CardScore``
    # (``COMMANDER_BUILDER_CARD_SCORE``, default OFF), the per-card score
    # becomes the primary key and this ``(role_rank, trending_rank)``
    # tuple demotes to the tiebreak. The score is a RANKING PRIOR, not a
    # power rating — see ``card_score``'s module docstring — so it ships
    # opt-in until the FP-015 tier-3 A/B sim reads positive. With the
    # flag off, this block behaves exactly as it did pre-FP-015.
    _score_ranking = _card_score_enabled()
    if _score_ranking or (diagnosis and diagnosis.priority_roles) or trending:
        priority_index = (
            {r: i for i, r in enumerate(diagnosis.priority_roles)}
            if diagnosis else {}
        )
        def _rank(r: SwapRecommendation) -> tuple[int, int]:
            role = r.evidence.get("role", "unknown")
            role_rank = priority_index.get(role, len(priority_index) + 1)
            trending_rank = 0 if r.evidence.get("trending") else 1
            return (role_rank, trending_rank)
        if _score_ranking:
            _score_ctx = _card_score_context(
                deck_cards, edhrec_page, average_deck,
                deck_text=deck_text or "",
                commander_names=commander_names,
            )
            # ``inclusion_pct`` / ``synergy_pct`` / ``role`` are already in
            # ``evidence`` (lines 383-389) — the scorer reuses them rather
            # than re-fetching anything.
            _scores = {
                id(r): _score_add(r, _score_ctx) for r in add_recs
            }
            add_recs.sort(key=lambda r: (-_scores[id(r)].total, _rank(r)))
        else:
            add_recs.sort(key=_rank)

    # Split adds into two pools:
    #
    #   - **Core** (high_synergy, top_cards, new_cards): the
    #     commander-page sourced picks. Cap with ``add_limit``
    #     because these are flat-ranked and we don't want to
    #     flood the UI with every EDHREC top-100 card.
    #
    #   - **Supplemental** (average_deck + tag_* buckets):
    #     coherent reference-build sources. These produce 50-100
    #     cards each — capping at 12 silently dropped most of them
    #     pre-2026-05-15. The UI now splits results into "applied"
    #     vs "Also suggested" lists (commit b5ab5ea), so the
    #     suggested panel can absorb a large rec count without
    #     cluttering the main view.
    #
    # This split lets users browse the full archetype pool while
    # keeping the "Cards to add" header sensibly short.
    _CORE_BUCKETS = {"high_synergy", "top_cards", "new_cards", "popular_cards"}
    core_recs = [
        r for r in add_recs
        if candidate_bucket.get(match_key(r.card), "") in _CORE_BUCKETS
    ]
    supplemental_recs = [
        r for r in add_recs
        if candidate_bucket.get(match_key(r.card), "") not in _CORE_BUCKETS
    ]
    # Owner rule (2026-12-29): a card in 60%+ of this commander's decks
    # is "highly considered". Those lead the core list, most played
    # first, and ``add_limit`` never trims one (see ``popular_missing``).
    # They are extra to the limit, so they cannot crowd out the synergy
    # and trending picks the limit was sized for.
    popular_recs = sorted(
        (r for r in core_recs if is_popular(r.evidence.get("inclusion_pct"))),
        key=lambda r: (-r.evidence["inclusion_pct"], r.card),
    )
    for r in popular_recs:
        r.evidence["popular"] = True
        r.reason += " - popular: most decks for this commander run it"
    popular_ids = {id(r) for r in popular_recs}
    other_core = [r for r in core_recs if id(r) not in popular_ids]
    recs.extend(popular_recs)
    recs.extend(other_core[:add_limit])
    recs.extend(supplemental_recs)

    # Cuts — cards in deck not present anywhere on EDHREC's page
    # for this commander. Uses ``all_known_cards()`` which folds
    # together every section (top_cards + high_synergy + new_cards
    # + per-category lists Creatures/Instants/Sorceries/Lands/Mana
    # Artifacts/Game Changers/...). Typical commander has 200+
    # cards in this pool — comparable to the deck size, so
    # absence is a real signal rather than the 20-card spotlight
    # the original parser produced.
    #
    # Average-deck cards (when available) join the known set as
    # the strongest possible signal: EDHREC built a coherent
    # sample build containing them. A card in the average deck
    # is by construction archetype-appropriate; never recommend
    # cutting one even if it doesn't appear in the page's flat
    # category lists.
    edhrec_known = edhrec_page.all_known_cards()
    # Safety net, checked on the COMMANDER PAGE ALONE (2027-01-01). It
    # used to be checked after the average deck and the tag pages were
    # merged in, so an empty commander page (a 200-OK challenge page, an
    # obscure commander) plus one 60-card tag page passed the floor and
    # every deck card missing from that tag page was cut as "off-theme
    # for this commander". Absence from this commander's lists is the
    # only cut signal here; with too few of them there is no signal.
    if len(edhrec_known) < MIN_EDHREC_SIGNAL_FOR_CUTS or cut_limit <= 0:
        return recs
    if average_deck:
        for c in average_deck.cards:
            edhrec_known.add(c.name.lower())
    # Tag-page cards join the known set too — tribal lords,
    # token spawners, Spellslinger payoffs, etc. that the
    # commander page might not list as commander-specific picks
    # but ARE archetype-appropriate for the deck. Without this,
    # the cut path would flag niche tribal/theme cards as
    # off-archetype. One iteration per tag page (tribe + themes).
    # Free-text pages (``soft_bias`` — R3 F-03, 2026-09-03) are skipped
    # here on purpose: they were fetched because a primer or the pilot
    # SAID a theme, not because the list shows it, and letting them
    # exempt cards from absence-cuts would turn prose into protection.
    for tp in tag_pages:
        if getattr(tp, "soft_bias", False):
            continue
        for c in tp.all_known_cards():
            edhrec_known.add(c)

    # Front-face keys of everything EDHREC knows (see ``deck_card_keys``).
    edhrec_known_keys = {match_key(n) for n in edhrec_known}

    # Tribal-theme bypass. When the commander has a creature subtype its
    # oracle text references (Giada -> Angel, Krenko -> Goblin, Edgar ->
    # Vampire, ...), don't recommend cutting cards that share that subtype
    # just because they aren't on EDHREC's commander-specific top/high-
    # synergy lists -- EDHREC's lists skew toward the most-played builds
    # and miss in-tribe but less-popular options (Glorious Protector in a
    # Giada deck, for instance). Cache-only detection -- no network.
    commander_tribal = _commander_tribal_subtype(edhrec_page.commander_name)

    # Politics guard (decision C2, 2026-08-17). EDHREC absence is the only
    # cut signal this loop has, and it is a POPULARITY signal — the cards
    # this project would otherwise validate an absence-cut against are
    # judged by Forge's AI, which cannot goad, cannot race the monarch,
    # cannot bargain in a vote and pays a Rhystic tax without noticing.
    # So the sim can never produce evidence FOR keeping one of these, and
    # the A/B margin can never produce honest evidence against it either.
    # Shield rather than down-rank, matching how ``card_score``'s cut
    # rails treat a guard rail as a refusal. ON by default; one deck opts
    # out with ``PoliticsGuard=off`` in its ``[metadata]``.
    #
    # Cache-only lookup, exactly like the tribal bypass above: a cold card
    # falls through to the existing cut behavior instead of stalling the
    # audit on a Scryfall fetch.
    politics_guard = politics_guard_enabled(deck_text or "")

    # Commander-reading shield (2026-12-20, opt-in). EDHREC absence is a
    # popularity signal, so this loop cuts niche cards first — the wrong
    # direction for the owner's ``engine_pieces`` and
    # ``synergy_over_power`` rules. With
    # ``COMMANDER_BUILDER_COMMANDER_READING`` set, a card whose oracle
    # text multiplies, copies, untaps or keeps feeding the commander
    # (``commander_reading`` tiers ``engine`` / ``feeder``) is skipped.
    # Flag off = an empty set = unchanged cuts.
    engine_shield = _commander_reading_shield(deck_cards, edhrec_page.commander_name)

    # ``deck_cards`` is a set, and with more absence-candidates than
    # ``cut_limit`` the truncation below would otherwise keep whichever
    # cards happened to iterate first — set order varies per process
    # (PYTHONHASHSEED), so two identical advisor runs could recommend
    # DIFFERENT cuts. Cut candidacy is pure absence (no per-card score
    # exists at this point), so plain name order is the deterministic
    # tiebreak: same deck + same EDHREC page → same cut list, always.
    #
    # FP-015 SEAM. With ``COMMANDER_BUILDER_CARD_SCORE`` on, a per-card
    # score DOES exist at this point, so the loop walks
    # ``100 - CardScore(card | deck_without_card)`` descending instead
    # (still name-tiebroken, so the determinism argument above survives)
    # and drops cards a cut guard rail protects. Flag off = unchanged
    # alphabetical order.
    _cut_iteration_order = sorted(deck_cards)
    if _card_score_enabled():
        _cut_iteration_order = _card_score_cut_order(
            deck_cards, edhrec_page, average_deck, _cut_iteration_order,
            deck_text=deck_text or "",
            commander_names=commander_names,
        )
    # ``Protect=`` cards are never cut, card score on or off (2027-01-01:
    # with it off nothing read the line and a protected card was listed
    # and removed). Skipped in-loop so they take no ``cut_limit`` slot.
    from ._advisor_filters import protected_keys
    from .staples import is_protected_staple
    protected = protected_keys(deck_text or "")
    for card in _cut_iteration_order:
        # Sol Ring, Arcane Signet and Command Tower are never cut. The
        # other universal staples may be (owner decision 2027-01-01).
        if is_protected_staple(card) or match_key(card) in protected:
            continue
        # Don't recommend cutting any land (basic, dual, fetch,
        # shock, MDFC, utility). The manabase is a deliberate
        # construction; a missing reference doesn't mean the user
        # should pull a $200 ABU dual.
        if is_land(card):
            continue
        if match_key(card) not in edhrec_known_keys:
            if commander_tribal and _card_has_subtype(card, commander_tribal):
                # In-tribe card -- preserve it even though EDHREC's
                # commander page didn't list it.
                continue
            if card.lower() in engine_shield:
                continue
            if politics_guard and is_politics_card_name(card,
                                                        _cached_scryfall):
                # Sim-invisible (goad / monarch / vote / tempting offer /
                # Rhystic tax / pillow fort). Skipped in-loop rather than
                # filtered afterwards so the shield doesn't eat one of the
                # ``cut_limit`` slots -- same treatment as the is_land /
                # protected-staple skips above.
                continue
            recs.append(SwapRecommendation(
                card=card,
                action="cut",
                # Rephrased: was "not in EDHREC's top-cards or high-synergy
                # lists for this commander", which read like a card-quality
                # claim. It is really an off-theme signal (the card doesn't
                # appear on this commander's signature lists), so the
                # wording now reflects that.
                reason=("off-theme for this commander "
                        "(not in its EDHREC top/high-synergy lists)"),
                evidence={"source": "edhrec.absence"},
            ))
            if sum(1 for r in recs if r.action == "cut") >= cut_limit:
                break

    return recs
