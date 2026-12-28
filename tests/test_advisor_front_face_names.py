"""The advisor compares deck names with EDHREC / reference names by
front face (2026-12-28).

EDHREC and Moxfield name a two-part card ``A // B``; a ``.dck`` written by
the importers names it ``A``. Compared by lowercase name the two never
matched, so the advisor offered a card the deck already holds as an add
and, in the same report, the deck's copy of it as a cut.

Real data only:
  * ``fixtures/edhrec_page_cache_hakbal_2026-12-28.json``: the tool's own
    cached EDHREC page for Hakbal of the Surging Soul, copied whole from
    the owner's PC (see its ``_provenance``). It lists ``Commit // Memory``.
  * ``fixtures/win_routes_corpus.json``: a real Moxfield list (Sephiroth)
    whose names carry both faces.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import _advisor_bracket_peers as peers
from commander_builder import _advisor_heuristic as heuristic
from commander_builder import edhrec_client
from commander_builder.collection import match_key

pytestmark = pytest.mark.usefixtures("offline_scryfall")

FIXTURES = Path(__file__).parent / "fixtures"
HAKBAL = json.loads((FIXTURES / "edhrec_page_cache_hakbal_2026-12-28.json")
                    .read_text(encoding="utf-8"))["page"]
SEPHIROTH = json.loads((FIXTURES / "win_routes_corpus.json").read_text(encoding="utf-8"))[
    "decks"]["mox:LYykXgfH5k2TEntKKQzIGQ"]


def test_heuristic_does_not_cut_a_card_edhrec_lists_under_both_faces():
    page = edhrec_client._page_from_dict(HAKBAL)
    assert "commit // memory" in page.all_known_cards()
    assert "commit" not in page.all_known_cards()
    recs = heuristic._heuristic_swap_recommendations(
        deck_cards={"Commit"}, edhrec_page=page, add_limit=500, cut_limit=500)
    touched = [(r.action, r.card) for r in recs if match_key(r.card) == "commit"]
    assert touched == []
    # A card EDHREC does not list at all is still offered as a cut.
    recs = heuristic._heuristic_swap_recommendations(
        deck_cards={"Commit", "Storm Crow"}, edhrec_page=page, cut_limit=500)
    assert [r.card for r in recs if r.action == "cut"] == ["Storm Crow"]


def test_bracket_peers_do_not_add_and_cut_the_same_two_faced_card(monkeypatch):
    """The reference is the real Moxfield list; the deck is the same list
    as a .dck names it (front faces). Nothing is missing and nothing is
    extra, so there is nothing to add or cut."""
    reference = list(SEPHIROTH["cards"])
    two_faced = [n for n in reference if " // " in n]
    assert len(two_faced) >= 3
    deck_cards = {n.split(" // ")[0] for n in reference}
    monkeypatch.setattr(
        "commander_builder.improvement_advisor.find_top_liked_decks_for_commander",
        lambda commander, bracket=None, n=None: ["reference list"])
    monkeypatch.setattr(peers, "_extract_main_cards_from_moxfield_json",
                        lambda deck: reference)
    recs, total = peers._bracket_peers_recommendations(
        SEPHIROTH["commanders"][0], 4, deck_cards, min_refs=1,
        add_limit=500, cut_limit=500)
    assert total == 1
    assert [(r.action, r.card) for r in recs] == []

    # One card really missing from the deck and one really extra.
    missing = next(n for n in reference if " // " not in n
                   and not peers.is_universal_staple(n) and not peers.is_basic_land(n))
    recs, _ = peers._bracket_peers_recommendations(
        SEPHIROTH["commanders"][0], 4, (deck_cards - {missing}) | {"Storm Crow"},
        min_refs=1, add_limit=500, cut_limit=500)
    assert [r.card for r in recs if r.action == "add"] == [missing]
    assert [r.card for r in recs if r.action == "cut"] == ["Storm Crow"]
