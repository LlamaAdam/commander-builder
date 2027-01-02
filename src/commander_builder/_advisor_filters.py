"""Post-recommendation filters for the deck improvement advisor.

Two filters that run AFTER a source (heuristic / bracket_peers /
claude) produces its recommendations:

- ``_filter_for_saturation``: drops add candidates whose role bucket
  is already saturated in the user's deck. Real failure mode (Ur-
  Dragon B4 audit, 2026-05-13): the heuristic and bracket-peers
  sources both rank "what other decks have a lot of" without
  checking what the user's deck already has. A deck running 13
  ramp pieces doesn't need a 14th suggested.

- ``_validate_card_names``: cross-checks each rec's card name
  against the Scryfall cache. Catches Claude hallucinations
  (plausible-sounding fake cards) before the audit pipeline passes
  them to Forge, which would silently reject the deck.

- ``_filter_for_ownership``: ManaFoundry-parity collection filter.
  When the user has registered a card collection
  (``collection.load_collection``), either drops unowned add
  candidates ('exclude' mode) or annotates them ('flag' mode) so
  the UI can render a "not owned" badge. Inert when no collection
  is registered.

- ``_filter_for_politics`` (2026-08-17, decision C2): drops CUT
  candidates the Forge AI cannot value — goad / monarch / vote /
  tempting-offer / Rhystic-tax / pillow-fort cards. The source-
  agnostic half of the politics guard: ``_advisor_heuristic``
  shields its own cut loop in place, but the Claude and
  bracket-peers backends propose cuts this module never sees
  otherwise.

Extracted from ``improvement_advisor.py`` as part of the per-source
module split. External code keeps importing from
``commander_builder.improvement_advisor``.
"""

from __future__ import annotations

from typing import Optional

from ._advisor_models import SwapRecommendation
from .staples import (
    POLITICS_SHIELD_REASON,
    ROLE_SATURATION_THRESHOLDS,
    is_role_saturated,
    politics_guard_enabled,
    politics_tags_for_name,
)


def _filter_for_saturation(
    recs: list[SwapRecommendation],
    role_counts: dict,
) -> tuple[list[SwapRecommendation], list[dict]]:
    """Drop add candidates whose role bucket is already saturated in
    the user's deck.

    Real failure mode this addresses (Ur-Dragon B4 audit,
    2026-05-13): the EDHREC heuristic and bracket-peers source both
    rank "what other decks have a lot of" without checking what the
    user's deck already has. A deck running 13 ramp pieces doesn't
    need a 14th suggested; recommending one would either get
    applied (replacing a stronger non-ramp card) or get balanced
    out by ``_apply_swaps_to_dck``'s adds==cuts rule, wasting a
    slot.

    Returns ``(kept_recs, skipped_records)``. Each skipped record:
    ``{card, role, deck_count, threshold}``. Cuts are never
    filtered (they're already in the deck — removing a 13th ramp
    piece IS the user's decision). Recs without ``evidence.role``
    bucket as ``"other"`` which never saturates, so legacy stubs
    pass through untouched.
    """
    kept: list[SwapRecommendation] = []
    skipped: list[dict] = []
    for rec in recs:
        if rec.action != "add":
            kept.append(rec)
            continue
        role = (rec.evidence or {}).get("role", "other") or "other"
        deck_count = int(role_counts.get(role, 0))
        # A card in 60%+ of this commander's decks is never dropped as
        # "one too many" of its role (owner rule, 2026-12-29): the role
        # count says the deck has enough draw, not that it has the draw
        # most decks for this commander chose.
        if (rec.evidence or {}).get("popular"):
            kept.append(rec)
            continue
        if is_role_saturated(role, deck_count):
            threshold = ROLE_SATURATION_THRESHOLDS.get(role, 0)
            skipped.append({
                "card": rec.card,
                "role": role,
                "deck_count": deck_count,
                "threshold": threshold,
            })
            continue
        kept.append(rec)
    return kept, skipped


def _filter_for_ownership(
    recs: list[SwapRecommendation],
    collection_keys: Optional[frozenset[str]],
    mode: str,
) -> tuple[list[SwapRecommendation], list[dict]]:
    """Apply the user's card collection to add candidates.

    ManaFoundry parity: a user who registers what they own wants the
    advisor to respect that — either by hiding cards they'd have to
    buy, or by labeling them so the "buy vs. proxy vs. skip" decision
    is visible in the UI. Two modes:

    - ``"exclude"`` — drop unowned adds entirely. Returns them as
      skipped records ``{card, reason: "not owned"}`` so the report
      (and UI) can say "skipped 4 adds you don't own" instead of
      silently producing a short list — the same disclosure contract
      as ``_filter_for_saturation``'s skipped records.
    - ``"flag"``   — keep everything, annotate each add's evidence
      with ``owned: True/False``. Annotating via the evidence dict
      (not a new dataclass field) follows the existing precedent for
      per-source metadata (``evidence["source"]``,
      ``evidence["price_usd"]``) and flows to the web payload without
      touching ``asdict`` consumers.

    ``collection_keys is None`` means "no collection registered" —
    fully inert pass-through in EITHER mode, so users who never touch
    the feature get byte-identical behavior (pinned by test). An
    EMPTY frozenset is a real (empty) collection and marks every
    non-basic add unowned — see ``collection.load_collection``'s
    None-vs-empty contract.

    Cuts are NEVER filtered or annotated: a cut candidate is by
    definition already in the user's deck, so ownership is moot.
    Basic lands always count as owned (``collection.owns``) — the
    manabase safety net must keep suggesting basics regardless of
    what the user typed into their collection.

    Mutates flag-mode recs in place (evidence dict update) and
    returns ``(kept_recs, skipped_records)``; skipped is always
    empty in flag mode.
    """
    if collection_keys is None:
        return recs, []
    from .collection import owns

    kept: list[SwapRecommendation] = []
    skipped: list[dict] = []
    for rec in recs:
        if rec.action != "add":
            kept.append(rec)
            continue
        owned = owns(collection_keys, rec.card)
        if mode == "exclude" and not owned:
            skipped.append({"card": rec.card, "reason": "not owned"})
            continue
        # Annotate in BOTH modes: exclude-mode survivors are all
        # owned, and stamping owned=True keeps the payload shape
        # uniform for UIs that branch on the field's presence.
        if rec.evidence is None:
            rec.evidence = {}
        rec.evidence["owned"] = owned
        kept.append(rec)
    return kept, skipped


def _filter_for_politics(
    recs: list[SwapRecommendation],
    deck_text: str = "",
    lookup=None,
) -> tuple[list[SwapRecommendation], list[dict]]:
    """Drop CUT candidates the Forge AI structurally cannot value.

    Decision C2 (2026-08-17). The A/B loop's margin is measured against
    Forge's AI, which does not negotiate, does not pick an archenemy and
    does not model an opponent's incentive to pay a tax. So goad, the
    monarch, votes, tempting offers, Rhystic taxes and pillow-fort
    deterrents all read to the sim as no-ops — and a loop that cuts what
    doesn't move the margin will "empirically" cut exactly the cards that
    define multiplayer Commander. A near-zero margin on one of these is
    not evidence against the card; it is evidence the instrument is
    blind to it, so these cards are exempted from margin-driven cuts
    rather than merely down-ranked. (Same refusal-not-preference
    semantics as ``card_score.cut_candidates``' guard rails.)

    Scope, deliberately narrow:

    - **Cuts only.** An ADD rec for a politics card is untouched — the
      guard shields, it never promotes. Nothing here makes a politics
      card more likely to be recommended.
    - **Per-deck opt-out honored.** ``PoliticsGuard=off`` in the deck's
      ``[metadata]`` block makes this a pass-through (see
      ``staples.politics_guard_enabled``). ``deck_text=""`` — a caller
      that doesn't hold the file — keeps the guard ON, matching the
      default.

    Returns ``(kept_recs, skipped_records)``; each skipped record is
    ``{card, reason, politics_tags}`` with ``reason`` set to the shared
    ``staples.POLITICS_SHIELD_REASON`` sentence, so the report and UI
    disclose the refusal in the project's voice instead of silently
    shipping a shorter cut list — the same disclosure contract
    ``_filter_for_saturation`` and ``_filter_for_ownership`` honor.

    ``lookup`` is the injectable Scryfall-shaped resolver; tests and
    cache-only callers pass their own so this never touches the network.
    """
    if not politics_guard_enabled(deck_text):
        return recs, []
    kept: list[SwapRecommendation] = []
    skipped: list[dict] = []
    for rec in recs:
        if rec.action != "cut":
            kept.append(rec)
            continue
        tags = politics_tags_for_name(rec.card, lookup)
        if not tags:
            kept.append(rec)
            continue
        skipped.append({
            "card": rec.card,
            "reason": POLITICS_SHIELD_REASON,
            "politics_tags": list(tags),
        })
    return kept, skipped


def _dedupe_adds(recs: list[SwapRecommendation]) -> list[SwapRecommendation]:
    """One add per card, first wins; cuts pass through.

    Keyed by ``collection.match_key`` (2027-01-01): EDHREC names a
    double-faced card ``A // B`` and the lift corpus names it ``A``, so a
    ``.lower()`` key let both through and the proposed list held the card
    twice.
    """
    from .collection import match_key
    seen: set[str] = set()
    out: list[SwapRecommendation] = []
    for rec in recs:
        if rec.action == "add":
            key = match_key(rec.card)
            if key in seen:
                continue
            seen.add(key)
        out.append(rec)
    return out


def _flag_popular_adds(
    recs: list[SwapRecommendation], popular_keys: set[str],
) -> None:
    """Stamp ``evidence["popular"] = True`` on every add whose card is in
    ``popular_keys`` (the ``match_key`` of each card 60%+ of this
    commander's decks run and the deck lacks).

    Owner rule (2026-12-29): such a card is always recommended. Only the
    heuristic's own popular bucket and the backstop set the flag before
    2027-01-01, so the same card suggested by bracket-peers, the average
    deck, a tag page, the manabase list or the lift corpus had no flag and
    the role-saturation guard and the budget trims dropped it. The flag is
    now set here, once, on the whole list, BEFORE any filter runs.
    """
    if not popular_keys:
        return
    from .collection import match_key
    for rec in recs:
        if rec.action != "add" or match_key(rec.card) not in popular_keys:
            continue
        if rec.evidence is None:
            rec.evidence = {}
        rec.evidence["popular"] = True


def is_popular_add(rec) -> bool:
    """True for an add the 60% rule protects from every trim."""
    return (getattr(rec, "action", None) == "add"
            and bool((getattr(rec, "evidence", None) or {}).get("popular")))


def _popular_adds_first(
    recs: list[SwapRecommendation],
) -> list[SwapRecommendation]:
    """Order the adds: an LLM's own paired adds, then popular adds, then
    everything else. Stable inside each group; cuts and other actions keep
    their places after the adds they followed.

    Owner decision 2027-01-01: a card 60%+ of this commander's decks run
    comes BEFORE a manabase-essential land when the proposed list is
    built. The manabase lands used to be prepended to the whole list, so
    with few cuts on offer they took every cut and the popular card was
    recommended but never applied. The LLM source's adds carry
    ``evidence["pair_index"]`` (add *i* was meant for cut *i*); those
    stay in front so the model's pairing is applied as it was given,
    then the popular adds, then the manabase lands.
    """
    def rank(rec: SwapRecommendation) -> int:
        if isinstance((rec.evidence or {}).get("pair_index"), int):
            return 0
        return 1 if is_popular_add(rec) else 2

    adds = sorted((r for r in recs if r.action == "add"), key=rank)
    rest = [r for r in recs if r.action != "add"]
    return adds + rest


#: Why a popular land is recommended and not applied.
LAND_ADD_HELD = ("a land is applied only in exchange for a land, and lands "
                 "are never cut candidates: recommended, not applied "
                 "(swapping it for a spell would raise the land count)")


def hold_reason(rec) -> Optional[str]:
    """Why the apply step must leave this add out, or None."""
    value = (getattr(rec, "evidence", None) or {}).get("hold_reason")
    return value if isinstance(value, str) and value else None


def _hold_popular_lands(recs: list[SwapRecommendation], is_land) -> None:
    """Stamp ``evidence["hold_reason"]`` on every popular add that is a
    land (note X-15, owner decision 2027-01-01).

    The 60% rule puts Command Tower or Exotic Orchard at the head of the
    adds. The apply step pairs adds with cuts by position and a land is
    never a cut candidate, so such a land always took a SPELL's place and
    the deck's land count went up by one per popular land. It is still
    recommended and still listed; it is not applied, and the reason rides
    on the recommendation, whichever source suggested it. A land that is
    NOT popular (a curated manabase land below 60%) is applied as before.

    ``is_land(name)`` is the caller's land test; a card it cannot read is
    not held.
    """
    for rec in recs:
        if not is_popular_add(rec):
            continue
        try:
            land = bool(is_land(rec.card))
        except Exception:  # noqa: BLE001 - unreadable: not held
            land = False
        if land:
            rec.evidence["hold_reason"] = LAND_ADD_HELD


_QUOTED_ENTRY_RE = None


def protected_keys(deck_text: str) -> set[str]:
    """``match_key`` of every ``[metadata] Protect=`` card in the deck
    text, in either spelling the web layer accepts: one card per line
    (commas literal) or a line of double-quoted names."""
    import re

    from .card_score import protected_from_deck_text
    from .collection import match_key
    global _QUOTED_ENTRY_RE
    if _QUOTED_ENTRY_RE is None:
        _QUOTED_ENTRY_RE = re.compile(r'"([^"]+)"')
    keys: set[str] = set()
    for entry in protected_from_deck_text(deck_text or ""):
        quoted = _QUOTED_ENTRY_RE.findall(entry) if entry.startswith('"') else []
        for name in (quoted or [entry]):
            if name.strip():
                keys.add(match_key(name))
    return keys


SOL_RING_RULE = "Sol Ring is never cut (the owner's standing rule)"
LAND_RULE = "lands are never cut candidates"
#: Kept for readers of older reports. Since 2027-01-01 no cut is refused
#: under this sentence: only Sol Ring, Arcane Signet and Command Tower
#: are protected (``staples.protected_staple_reason``).
STAPLE_RULE = "universal staples are never cut"
PROTECT_RULE = "protected by Protect= in the deck file"
NOT_IN_DECK_RULE = "not in the deck, so it cannot be cut"
ALREADY_IN_DECK_RULE = "already in the deck"
COMMANDER_RULE = "is a commander of this deck"
ADD_AND_CUT_RULE = "suggested as both an add and a cut"


def _filter_for_deck_rules(
    recs: list[SwapRecommendation],
    main_cards,
    commanders,
    deck_text: str = "",
) -> tuple[list[SwapRecommendation], list[dict]]:
    """Enforce the owner's standing rules on every source's output.

    The heuristic and bracket-peers sources apply most of these while they
    build their lists. The LLM source was only TOLD them in its prompt,
    and its reply went to the report, the manifest and the web page's
    proposed deck unchecked (2027-01-01). Model output is validated here,
    in code, for every source alike:

    cuts
      - Sol Ring, Arcane Signet and Command Tower are never cut (the
        other universal staples may be, owner decision 2027-01-01);
      - a land is never a cut candidate (basic, dual, fetch, MDFC);
      - a ``Protect=`` card is never cut (card score on or off);
      - a card that is not in ``[Main]`` cannot be cut;
      - the same card is cut once.
    adds
      - a commander of the deck is not an add;
      - a non-basic card the deck already holds is not an add;
      - a card is never both added and cut (both are dropped: the advice
        contradicts itself).

    Every comparison uses ``collection.match_key``. Returns ``(kept,
    dropped)``; each dropped record is ``{card, action, reason, source}``
    so the report says what was refused instead of showing a shorter list.
    """
    from .collection import match_key
    from .staples import (
        is_basic_land, is_land, is_protected_staple, protected_staple_reason,
    )

    main_keys = {match_key(c) for c in main_cards}
    commander_keys = {match_key(c) for c in commanders}
    protected = protected_keys(deck_text)
    dropped: list[dict] = []

    def _drop(rec: SwapRecommendation, reason: str) -> None:
        dropped.append({
            "card": rec.card, "action": rec.action, "reason": reason,
            "source": (rec.evidence or {}).get("source"),
        })

    def _cut_refusal(rec: SwapRecommendation) -> Optional[str]:
        key = match_key(rec.card)
        if is_protected_staple(rec.card):
            return protected_staple_reason(rec.card)
        if key in protected:
            return PROTECT_RULE
        if key not in main_keys:
            return NOT_IN_DECK_RULE
        if is_basic_land(rec.card) or is_land(rec.card):
            return LAND_RULE
        return None

    def _add_refusal(rec: SwapRecommendation) -> Optional[str]:
        key = match_key(rec.card)
        if key in commander_keys:
            return COMMANDER_RULE
        if key in main_keys and not is_basic_land(rec.card):
            return ALREADY_IN_DECK_RULE
        return None

    add_keys = {match_key(r.card) for r in recs if r.action == "add"}
    cut_keys = {match_key(r.card) for r in recs if r.action == "cut"}
    both = add_keys & cut_keys

    kept: list[SwapRecommendation] = []
    seen_cuts: set[str] = set()
    for rec in recs:
        if rec.action not in ("add", "cut"):
            kept.append(rec)
            continue
        key = match_key(rec.card)
        if rec.action == "cut":
            if key in seen_cuts:
                continue
            seen_cuts.add(key)
            reason = _cut_refusal(rec)
        else:
            reason = _add_refusal(rec)
        if reason is None and key in both:
            reason = ADD_AND_CUT_RULE
        if reason is not None:
            _drop(rec, reason)
            continue
        kept.append(rec)
    return kept, dropped


def _keep_pairs_aligned(
    recs: list[SwapRecommendation],
) -> list[SwapRecommendation]:
    """Reorder so an LLM's surviving add/cut pairs still line up.

    The apply step pairs adds with cuts by POSITION. The LLM source marks
    each of its recommendations with ``evidence["pair_index"]`` (add *i*
    was meant for cut *i*). When a filter drops one side of a pair (the
    cut was Sol Ring, the add was off-colour), every later pair used to
    shift by one and the model's add for card X was applied against card
    Y. Here the pairs with BOTH sides left come first, in the model's
    order; a recommendation whose partner was dropped follows them; every
    other source's recommendations keep their relative order after that.

    A list with no ``pair_index`` (heuristic, bracket-peers) is returned
    unchanged.
    """
    def _index(rec: SwapRecommendation):
        value = (rec.evidence or {}).get("pair_index")
        return value if isinstance(value, int) else None

    paired = {
        action: {_index(r) for r in recs
                 if r.action == action and _index(r) is not None}
        for action in ("add", "cut")
    }
    if not paired["add"] and not paired["cut"]:
        return recs
    intact = paired["add"] & paired["cut"]

    def _ordered(action: str) -> list[SwapRecommendation]:
        mine = [r for r in recs if r.action == action]
        whole = sorted((r for r in mine if _index(r) in intact), key=_index)
        orphans = [r for r in mine
                   if _index(r) is not None and _index(r) not in intact]
        rest = [r for r in mine if _index(r) is None]
        return whole + orphans + rest

    others = [r for r in recs if r.action not in ("add", "cut")]
    return _ordered("add") + _ordered("cut") + others


def _validate_card_names(recs: list[SwapRecommendation]) -> None:
    """Mutate each rec's ``name_known`` flag based on Scryfall lookup.

    Defense against Claude analyst hallucinations: when the LLM
    invents a plausible-sounding card name (e.g. "Accursed
    Marauder"), the audit pipeline would otherwise pass it down to
    Forge, which then rejects the deck silently. Cross-checking
    against the Scryfall cache catches it early so the UI can mark
    the recommendation with a warning pill.

    Three terminal states for each rec:

    - ``True``  — Scryfall returned a card dict; the name is real.
    - ``False`` — Scryfall returned ``None`` (HTTP 404); the name
      is fake.
    - ``None``  — lookup raised (network, cache corruption); we
      couldn't check. **Never** flag a legitimate card as fake on
      transient failure.

    Heuristic recs come from EDHREC and should always resolve;
    running them through the validator is cheap (cache hit) and
    uniform so callers don't need to special-case the source.

    ``lookup_card`` is imported lazily from the orchestrator so
    test monkeypatches at
    ``commander_builder.improvement_advisor.lookup_card`` still
    intercept calls made from this module.
    """
    from .improvement_advisor import lookup_card
    for rec in recs:
        try:
            card = lookup_card(rec.card)
        except Exception:
            rec.name_known = None
            continue
        rec.name_known = card is not None
