"""Post-response curator filters used by ``proposer.auto_propose``.

The auto-curate pipeline chains several defensive filters over Claude's
candidate output so the resulting .dck file is legal in Commander format
regardless of what the model proposed. Each filter takes a list of card
names (typically curator adds) and returns ``(kept, dropped)``.

  ``enforce_bracket_caps``   — strip game-changers at B1/B2.
  ``enforce_color_identity`` — strip off-color adds.
  ``enforce_ownership``      — strip adds outside the user's
                               registered card collection (owned-only
                               mode; None collection = pass-through).

The matching ``dropped_for_protection`` and ``dropped_for_balance``
filters live inside the auto_propose pipeline because they need the
broader proposal state (protected_cards list, balance arithmetic
between adds and cuts). They share the ``(kept, dropped)`` shape so
the orchestrator can chain identically.

Split out of ``proposer.py`` on 2026-05-16 (Tier-3 refactor) to bring
the orchestrator under the 800-line guideline ceiling. Public symbols
are re-exported from ``proposer`` for back-compat with existing
imports.
"""
from __future__ import annotations

from typing import Optional


# Threshold below which game-changers get filtered out entirely. Comes
# from the WotC bracket guidelines: B1 (Exhibition), B2 (Battlecruiser)
# -- no game-changers allowed.
#
# 2026-12-19 (WotC Commander Brackets update of 2026-12-14): the caps
# above that are read from ``bracket_rules`` -- B3 (Clash) up to 3 and
# NONE from Permanent Fast Mana; B4 (High-Power) up to 6, at most 3
# Permanent Fast Mana; B5 (Unlimited) unbounded. Before that date this
# module capped B3 AND B4 at 3 with no fast-mana rule.
# ``_BRACKET_B3_B4_GAME_CHANGER_CAP`` keeps its name for importers and
# now holds only the B3 figure.
_BRACKET_NO_GAME_CHANGERS_THRESHOLD = 3
_BRACKET_B3_B4_GAME_CHANGER_CAP = 3


def _load_game_changers() -> set[str]:
    """Return the WotC-designated game-changers set.

    Wrapping ``game_changers.load_game_changers()`` here gives tests a
    proposer-local symbol to monkeypatch without depending on the
    game_changers module's HTTP cache lifecycle. Production calls fall
    through to the real loader (disk-cached scrape of WotC's bracket
    guidelines page)."""
    from .game_changers import load_game_changers
    return load_game_changers()


def _game_changer_names() -> dict[str, str]:
    """``{match_key: the list's own spelling}`` of the Game Changers.

    ``collection.match_key`` on both sides (2026-12-31, review F04): the
    list was compared with ``lower()`` alone, so a Game Changer spelled
    ``Tergrid, God of Fright // Tergrid's Lantern`` (the Scryfall and
    Moxfield spelling of a double-faced card) or with a typographic
    apostrophe (``Jeska\u2019s Will``) was not recognised and passed
    every bracket cap."""
    from .collection import match_key
    return {match_key(g): g for g in _load_game_changers()}


def game_changer_name(card: str, names: Optional[dict] = None) -> Optional[str]:
    """The Game Changers list's spelling of ``card``, or None when it is
    not on the list. Case, apostrophes, diacritics and a ``// Back`` face
    do not matter."""
    from .collection import match_key
    if names is None:
        names = _game_changer_names()
    return names.get(match_key(card))


def _is_fast_mana(card: str, names: Optional[dict] = None) -> bool:
    """``bracket_rules.is_permanent_fast_mana`` asked with the list's own
    spelling of ``card`` (that function folds case only)."""
    from . import bracket_rules
    from .collection import _APOSTROPHE_VARIANTS
    canonical = game_changer_name(card, names)
    if canonical is not None:
        return bracket_rules.is_permanent_fast_mana(canonical)
    plain = str(card).translate(_APOSTROPHE_VARIANTS).split(" // ", 1)[0].strip()
    return bracket_rules.is_permanent_fast_mana(plain)


def enforce_bracket_caps(
    adds: list[str], bracket: int,
    *,
    current_game_changer_count: Optional[int] = None,
    current_fast_mana_count: Optional[int] = None,
) -> tuple[list[str], list[str]]:
    """Split ``adds`` into (kept, dropped) by the bracket cap rule.

    Below B3 (i.e. B1 + B2), game-changers are stripped from adds and
    returned separately so the caller can log them.

    At B3 (Clash) the deck may hold 3 game-changers, at B4 (High-Power)
    6 (``bracket_rules``, WotC update of 2026-12-14). When
    ``current_game_changer_count`` is provided, the curator's proposed
    game-changer adds are limited to ``cap - current_game_changer_count``
    (clamped to 0) so the resulting deck doesn't exceed the cap.
    Non-game-changer adds always pass through. ``None`` (the legacy
    default) means "don't enforce the count cap" — used by callers that
    haven't been wired to count existing game-changers yet, preserving
    pre-2026-05-16 pass-through behavior.

    PERMANENT FAST MANA (2026-12-19). At B3 a Permanent Fast Mana
    game-changer add is ALWAYS dropped — the rule is "none", so no count
    is needed and the legacy ``None`` pass-through does not apply to it.
    At B4 at most 3 are allowed: enforced against
    ``current_fast_mana_count`` when provided (``None`` = not counted,
    pass-through, same contract as the count cap).

    At B5 (Unlimited), there is no cap; this function is a pass-through.

    Card-name comparison uses ``collection.match_key`` on both sides
    (``_game_changer_names``): case, typographic apostrophes, diacritics
    and a ``// Back`` face do not hide a Game Changer.
    """
    from . import bracket_rules
    gc_cap = bracket_rules.game_changer_cap(bracket)
    # B5 (Unlimited): unbounded.
    if gc_cap is None:
        return list(adds), []

    gc_names = _game_changer_names()

    # B1/B2: strip ALL game-changers.
    if bracket < _BRACKET_NO_GAME_CHANGERS_THRESHOLD:
        kept: list[str] = []
        dropped: list[str] = []
        for card in adds:
            if game_changer_name(card, gc_names) is not None:
                dropped.append(card)
            else:
                kept.append(card)
        return kept, dropped

    # B3/B4: the count cap applies only when the caller provided the
    # existing count; the Permanent Fast Mana rule is described above.
    fast_cap = bracket_rules.permanent_fast_mana_cap(bracket) or 0
    if fast_cap and current_fast_mana_count is None:
        fast_remaining = len(adds)          # B4, not counted: pass-through
    else:
        fast_remaining = max(0, fast_cap - int(current_fast_mana_count or 0))
    if current_game_changer_count is None:
        remaining = len(adds)
    else:
        remaining = max(0, gc_cap - int(current_game_changer_count))
    kept = []
    dropped = []
    used = 0
    for card in adds:
        if game_changer_name(card, gc_names) is not None:
            is_fast = _is_fast_mana(card, gc_names)
            if is_fast and fast_remaining <= 0:
                dropped.append(card)
            elif used < remaining:
                fast_remaining -= 1 if is_fast else 0
                kept.append(card)
                used += 1
            else:
                dropped.append(card)
        else:
            kept.append(card)
    return kept, dropped


def count_game_changers_in_deck(deck_text: str) -> int:
    """Count distinct game-changer cards in the [Main] section of a
    .dck blob. Used by the B3/B4 cap enforcement so the curator can
    only add as many game-changers as remain under the bracket's limit.

    Quantity-aware: ``2 Smothering Tithe`` counts as 2 against the cap,
    matching how WotC's deck-level audit reads the rule. Comparison
    is case-insensitive.
    """
    from .deck_health import _iter_main_cards
    gc_names = _game_changer_names()
    total = 0
    for qty, name in _iter_main_cards(deck_text):
        if game_changer_name(name, gc_names) is not None:
            total += qty
    return total


def count_fast_mana_in_deck(deck_text: str) -> int:
    """Count Permanent Fast Mana game-changers in the [Main] section
    (2026-12-19; the B4 "at most three" cap of the 2026-12-14 rules).
    Quantity-aware and case-insensitive like its sibling above."""
    from .deck_health import _iter_main_cards
    gc_names = _game_changer_names()
    return sum(
        qty for qty, name in _iter_main_cards(deck_text)
        if _is_fast_mana(name, gc_names)
    )


def enforce_ownership(
    adds: list[str], collection_keys: "Optional[frozenset[str]]",
) -> tuple[list[str], list[str]]:
    """Split ``adds`` into (kept, dropped) by collection ownership.

    ManaFoundry parity for the auto-curate pipeline: when the user
    runs owned-only curation, an add the user doesn't own would
    produce a deck they can't physically sleeve. The curator's
    candidate pool is already ownership-filtered upstream (the
    advisor's exclude mode), but Claude can propose cards OUTSIDE the
    candidate pool — this is the post-response safety net, exactly
    like ``enforce_color_identity`` catches off-color hallucinations.

    ``collection_keys`` semantics mirror
    ``collection.load_collection``:
      frozenset  -- registered collection; unowned adds are dropped.
                    Basic lands ALWAYS pass (everyone owns basics).
      None       -- no collection registered / owned-only not
                    requested. Pass-through — this filter must be a
                    byte-identical no-op for callers that never opted
                    in, matching enforce_color_identity's None
                    contract.

    Returns (kept, dropped) preserving input order — same shape as
    the sibling filters so the auto_propose pipeline chains them
    identically.
    """
    if collection_keys is None:
        return list(adds), []
    from .collection import owns
    kept: list[str] = []
    dropped: list[str] = []
    for card in adds:
        if owns(collection_keys, card):
            kept.append(card)
        else:
            dropped.append(card)
    return kept, dropped


def _safe_lookup_card(lookup_fn, name: str):
    """Wrap a scryfall_client.lookup_card call so a network blip on
    one card doesn't cascade into the broader curator pipeline.
    Returns the card dict or None on any failure."""
    try:
        return lookup_fn(name)
    except Exception:  # noqa: BLE001
        return None


def enforce_color_identity(
    adds: list[str], deck_color_identity: Optional[str],
) -> tuple[list[str], list[str]]:
    """Split ``adds`` into (kept, dropped) by the deck's color identity.

    Commander format requires every mainboard card's color identity
    to be a subset of the deck's commander color identity. A green
    creature in a mono-red Goblin deck is illegal; Forge refuses to
    load such decks. The curator system prompt asks for this rule
    explicitly, but Claude occasionally proposes off-color picks --
    especially at high model temperature or when the deck's CI is
    unusual (colorless, partner pairs).

    ``deck_color_identity`` semantics:
      "WUBRG"  -- five-color deck, anything goes
      "R"      -- mono-red, only red + colorless legal
      ""       -- colorless commander (e.g. Karn), only colorless OK
      None     -- COULDN'T RESOLVE the commander's identity. Skip the
                  filter entirely -- pass through all adds. Better
                  noisy than empty when we can't verify; this avoids
                  rejecting every add against a phantom "colorless"
                  deck when the commander isn't in Scryfall (typo,
                  test fixture, etc.).

    Lookups go through ``scryfall_client.lookup_card`` which is disk-
    cached, so a 5-add filter typically costs ~0 wall time on a warm
    cache. Cards Scryfall doesn't return (typos, custom cards) are
    treated as IN-color so a Scryfall outage doesn't strip every add
    -- we don't reject what we can't verify.

    Returns (kept, dropped) preserving input order. Same shape as
    ``enforce_bracket_caps`` so the auto_propose pipeline can chain
    the two filters identically.
    """
    if not adds:
        return [], []
    # None deck CI = couldn't resolve, skip filter entirely so
    # unverifiable decks don't strip everything.
    if deck_color_identity is None:
        return list(adds), []
    # Empty deck CI = colorless commander (e.g. Karn). Empty target
    # only permits cards that are themselves colorless. Build the
    # allowed-letter set from the WUBRG-ordered string.
    deck_set = set(deck_color_identity.upper()) if deck_color_identity else set()

    # Lazy import: scryfall_client.lookup_card has side effects (disk
    # cache) that we don't want firing on module-load test collection.
    from .scryfall_client import lookup_card

    kept: list[str] = []
    dropped: list[str] = []
    for card_name in adds:
        try:
            card = lookup_card(card_name)
        except Exception:  # noqa: BLE001 -- a Scryfall failure shouldn't
            # take down the whole curator call. Treat unverifiable cards
            # as in-color (better than rejecting everything on outage).
            kept.append(card_name)
            continue
        if card is None:
            # Scryfall 404 -- typo, custom card, or a name Claude
            # invented. Treat as in-color rather than rejecting silently;
            # the existing hallucination flag (name_known) catches this
            # category elsewhere in the response.
            kept.append(card_name)
            continue
        card_ci = {
            c.upper() for c in (card.get("color_identity") or [])
            if isinstance(c, str)
        }
        if card_ci.issubset(deck_set):
            kept.append(card_name)
        else:
            dropped.append(card_name)
    return kept, dropped
