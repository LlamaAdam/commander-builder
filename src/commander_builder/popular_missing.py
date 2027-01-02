"""Popular cards the deck does not run.

Owner rule (2026-12-29): a card that 60% or more of the decks for this
commander play "should be highly considered", and must "at least be
mentioned as popular cards missing from the deck".

So this list is a DISCLOSURE, not a filter result. It is computed straight
from the EDHREC commander page and the deck, and nothing downstream may
shorten it: not the add limit, not the role-saturation guard, not the
universal-staple skip (a deck without Sol Ring is told so), not owned-only
mode. Whether the advisor also recommends the card is reported per entry
(``in_recommendations``) so a reader can see which ones were passed over.

Only two things are left out: cards already in the deck, and basic lands
(EDHREC lists Forest at 99% for a green commander; that is not a card
suggestion). "In the deck" includes the command zone: callers pass the
commander(s) with the main cards, so a partner listed at 74% on the other
partner's page is not reported as missing.

RECOMMENDED, NOT JUST LISTED (2026-12-29, made airtight 2027-01-01). Every
card on this list is also an add recommendation. Only two filters may take
one away, and each says so on the entry (``why_not_recommended``):
owned-only mode, and the commander's colour identity. The role-saturation
guard and every budget trim leave a popular add alone.
``in_recommendations`` is always read off the FINAL recommendation list
(:func:`reconcile_with_recommendations` after any trim).

Pure data: no network, no Scryfall lookups beyond the role classifier's
own cache-only path.
"""

from __future__ import annotations

from typing import Iterable, Optional

from .collection import match_key
from .edhrec_client import CardEntry, CommanderPage
from .staples import is_basic_land

#: Share of this commander's decks at or above which a missing card is
#: always reported. The owner's figure.
POPULAR_INCLUSION_PCT = 60.0

_GAME_CHANGERS_SECTION = "Game Changers"


def is_popular(inclusion_pct: Optional[float]) -> bool:
    """True for a real percentage at or above the owner's threshold.

    EDHREC's ``/top`` views report a raw deck count in the same field, so
    anything above 100 is a count, not a share, and never qualifies.
    """
    if inclusion_pct is None:
        return False
    return POPULAR_INCLUSION_PCT <= inclusion_pct <= 100.0


def _page_entries(page: CommanderPage) -> Iterable[tuple[str, CardEntry]]:
    for entry in page.top_cards:
        yield "Top Cards", entry
    for entry in page.high_synergy_cards:
        yield "High Synergy Cards", entry
    for entry in page.new_cards:
        yield "New Cards", entry
    for section, entries in (page.category_lists or {}).items():
        for entry in entries:
            yield section, entry


def _whole(pct: float) -> int:
    return int(f"{pct:.0f}")


def _shown_pct(entry: dict) -> int:
    whole = entry.get("inclusion_whole")
    return whole if isinstance(whole, int) else _whole(entry["inclusion_pct"])


def popular_keys(
    deck_cards: Iterable[str], edhrec_page: Optional[CommanderPage],
) -> set[str]:
    """``match_key`` of every popular card the deck lacks."""
    return {match_key(e["card"])
            for e in find_popular_missing(deck_cards, edhrec_page)}


def _role(card_name: str) -> str:
    try:
        from ._advisor_role_helpers import _role_for_card
        return _role_for_card(card_name) or "unknown"
    except Exception:  # noqa: BLE001 - a label must never fail the report
        return "unknown"


def find_popular_missing(
    deck_cards: Iterable[str],
    edhrec_page: Optional[CommanderPage],
    recommended_adds: Iterable[str] = (),
) -> list[dict]:
    """Cards in 60%+ of this commander's decks that the deck lacks.

    Each entry: ``{card, inclusion_pct, synergy_pct, role, game_changer,
    in_recommendations}``, most played first (name breaks ties); the
    advisor then adds ``why_not_recommended`` (:func:`explain_passed_over`).
    ``recommended_adds`` are the advisor's final add names; an entry whose
    card is among them has ``in_recommendations`` true.

    ``edhrec_page`` of ``None`` (commander unknown to EDHREC, fetch
    failed) gives an empty list.
    """
    if edhrec_page is None:
        return []
    deck_keys = {match_key(name) for name in deck_cards}
    recommended_keys = {match_key(name) for name in recommended_adds}
    game_changer_keys = {
        match_key(entry.name)
        for entry in (edhrec_page.category_lists or {}).get(
            _GAME_CHANGERS_SECTION, [])
    }

    best: dict[str, CardEntry] = {}
    for _section, entry in _page_entries(edhrec_page):
        if not is_popular(entry.inclusion_pct):
            continue
        key = match_key(entry.name)
        if key in deck_keys or is_basic_land(entry.name):
            continue
        held = best.get(key)
        if held is None or entry.inclusion_pct > held.inclusion_pct:
            best[key] = entry

    ordered = sorted(
        best.items(), key=lambda kv: (-kv[1].inclusion_pct, kv[1].name))
    return [
        {
            "card": entry.name,
            "inclusion_pct": round(entry.inclusion_pct, 1),
            # Whole-number share as every rationale prints it. Formatting
            # the 1-decimal value above could print one point more than
            # the heuristic's own line for the same card (67.46 -> 67.5
            # -> "68" against "67").
            "inclusion_whole": _whole(entry.inclusion_pct),
            "synergy_pct": round(entry.synergy_pct, 1),
            "role": _role(entry.name),
            "game_changer": key in game_changer_keys,
            "in_recommendations": key in recommended_keys,
        }
        for key, entry in ordered
    ]


def popular_add_recommendations(
    deck_cards: Iterable[str],
    edhrec_page: Optional[CommanderPage],
    existing_adds: Iterable[str] = (),
) -> list:
    """Add recommendations for every popular missing card that
    ``existing_adds`` does not already cover.

    The backstop that makes the owner rule hold for every advice source:
    the Claude analyst and the bracket-peers source build their own add
    lists and can leave a 60%+ card out (bracket-peers skips universal
    staples outright). Returned in most-played-first order, shaped like
    the heuristic's own popular adds.
    """
    from ._advisor_models import SwapRecommendation
    return [
        SwapRecommendation(
            card=entry["card"],
            action="add",
            reason=(f"EDHREC popular_cards: in {_shown_pct(entry)}% "
                    f"of decks - popular: most decks for this commander "
                    f"run it"),
            evidence={
                "inclusion_pct": entry["inclusion_pct"],
                "synergy_pct": entry["synergy_pct"],
                "source": "edhrec.popular_cards",
                "role": entry["role"],
                "trending": False,
                "popular": True,
            },
        )
        for entry in find_popular_missing(
            deck_cards, edhrec_page, recommended_adds=existing_adds)
        if not entry["in_recommendations"]
    ]


OFF_COLOUR_REASON = "outside the commander's colours"
UNOWNED_REASON = "not owned (owned-only mode)"
TRIMMED_REASON = "trimmed from the recommendations"


def explain_passed_over(
    entries: list[dict],
    skipped_for_saturation: Iterable[dict] = (),
    skipped_for_ownership: Iterable[dict] = (),
    skipped_for_colour: Iterable[str] = (),
    skipped_for_rules: Iterable[dict] = (),
) -> list[dict]:
    """Copies of ``entries`` with ``why_not_recommended`` filled in for
    each card the advisor did not also recommend.

    The two filters that are ALLOWED to drop a popular add are owned-only
    mode and the commander's colour identity (``skipped_for_colour``: the
    names the colour filter removed). The saturation and rule records are
    read too, so that if either ever drops one the entry still says why
    instead of showing no reason."""
    saturated = {match_key(s.get("card", "")): s for s in skipped_for_saturation}
    unowned = {match_key(s.get("card", "")) for s in skipped_for_ownership}
    off_colour = {match_key(name) for name in skipped_for_colour}
    ruled = {match_key(s.get("card", "")): s for s in skipped_for_rules
             if s.get("action") == "add"}
    out: list[dict] = []
    for entry in entries:
        why: Optional[str] = None
        key = match_key(entry["card"])
        if not entry.get("in_recommendations"):
            if key in unowned:
                why = UNOWNED_REASON
            elif key in off_colour:
                why = OFF_COLOUR_REASON
            elif key in saturated:
                skip = saturated[key]
                why = (f"deck already has {skip.get('deck_count')} "
                       f"{skip.get('role')} cards")
            elif key in ruled:
                why = ruled[key].get("reason")
        out.append({**entry, "why_not_recommended": why})
    return out


def reconcile_with_recommendations(
    entries: Iterable[dict], recommendations: Iterable,
    reason: str = TRIMMED_REASON,
) -> list[dict]:
    """Copies of ``entries`` whose ``in_recommendations`` is read off
    ``recommendations`` as they stand NOW.

    The list is first built inside ``advise()``. A budget trim or a
    verdict trim runs after that, on the CLI and in the web payload; any
    surface that changes the recommendation list calls this afterwards so
    the two can never disagree. (The trims keep popular adds, so this
    normally changes nothing; it is the guarantee, not the mechanism.)
    An entry that was recommended and no longer is gets ``reason`` as its
    ``why_not_recommended``; an existing reason is kept.
    """
    final = {
        match_key(getattr(rec, "card", "") or "")
        for rec in recommendations
        if getattr(rec, "action", None) == "add"
    }
    out: list[dict] = []
    for entry in entries or []:
        present = match_key(entry.get("card", "")) in final
        why = entry.get("why_not_recommended")
        if present:
            why = None
        elif not why:
            why = reason if entry.get("in_recommendations") else None
        out.append({**entry, "in_recommendations": present,
                    "why_not_recommended": why})
    return out


def format_popular_missing(entries: list[dict]) -> list[str]:
    """Plain-text lines for the advice report; empty for no entries."""
    if not entries:
        return []
    lines = [
        f"Popular cards missing ({len(entries)}) - in "
        f"{POPULAR_INCLUSION_PCT:.0f}%+ of decks for this commander:"
    ]
    for entry in entries:
        notes = []
        if entry.get("game_changer"):
            notes.append("Game Changer")
        if not entry.get("in_recommendations"):
            notes.append(entry.get("why_not_recommended")
                         or "not in the adds above")
        tail = f"  [{'; '.join(notes)}]" if notes else ""
        lines.append(
            f"  ! {entry['card']}  ({_shown_pct(entry)}% of decks, "
            f"{entry.get('role', 'unknown')}){tail}"
        )
    return lines
