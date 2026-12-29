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
suggestion).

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
            reason=(f"EDHREC popular_cards: in {entry['inclusion_pct']:.0f}% "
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


def explain_passed_over(
    entries: list[dict],
    skipped_for_saturation: Iterable[dict] = (),
    skipped_for_ownership: Iterable[dict] = (),
) -> list[dict]:
    """Copies of ``entries`` with ``why_not_recommended`` filled in for
    each card the advisor did not also recommend, where the reason is
    known: the role-saturation guard or owned-only mode. (Since
    2026-12-29 neither the saturation guard nor the universal-staple skip
    drops a popular card, so the usual reason left is owned-only mode or
    the card being outside the commander's colours.)"""
    saturated = {match_key(s.get("card", "")): s for s in skipped_for_saturation}
    unowned = {match_key(s.get("card", "")) for s in skipped_for_ownership}
    out: list[dict] = []
    for entry in entries:
        why: Optional[str] = None
        key = match_key(entry["card"])
        if not entry.get("in_recommendations"):
            if key in saturated:
                skip = saturated[key]
                why = (f"deck already has {skip.get('deck_count')} "
                       f"{skip.get('role')} cards")
            elif key in unowned:
                why = "not owned (owned-only mode)"
        out.append({**entry, "why_not_recommended": why})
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
            f"  ! {entry['card']}  ({entry['inclusion_pct']:.0f}% of decks, "
            f"{entry.get('role', 'unknown')}){tail}"
        )
    return lines
