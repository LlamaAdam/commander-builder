"""Popular cards missing from a deck (owner rule, 2026-12-29).

Every page here is a real EDHREC capture already in ``tests/fixtures``
(see each file's ``_provenance``): the Krenko, Mob Boss commander page of
2026-10-02, the Trostani, Selesnya's Voice page of 2026-12-19 and the whole
Hakbal of the Surging Soul page of 2026-12-29.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from commander_builder import _advisor_heuristic as heuristic
from commander_builder import edhrec_client
from commander_builder.improvement_advisor import _format_report_text
from commander_builder.popular_missing import (
    POPULAR_INCLUSION_PCT,
    explain_passed_over,
    popular_add_recommendations,
    find_popular_missing,
    format_popular_missing,
    is_popular,
)

pytestmark = pytest.mark.usefixtures("offline_scryfall")

FIXTURES = Path(__file__).parent / "fixtures"


def _page(filename: str, commander: str) -> edhrec_client.CommanderPage:
    payload = json.loads((FIXTURES / filename).read_text(encoding="utf-8"))
    return edhrec_client._page_from_payload(commander, "fixture", payload)


@pytest.fixture(scope="module")
def krenko() -> edhrec_client.CommanderPage:
    return _page("edhrec_commander_page_krenko_2026-10-02.json",
                 "Krenko, Mob Boss")


@pytest.fixture(scope="module")
def hakbal() -> edhrec_client.CommanderPage:
    return _page("edhrec_commander_page_hakbal_2026-12-29.json",
                 "Hakbal of the Surging Soul")


@pytest.fixture(scope="module")
def trostani() -> edhrec_client.CommanderPage:
    return _page("edhrec_commander_page_trostani_regular_2026-12-19.json",
                 "Trostani, Selesnya's Voice")


def test_threshold_is_the_owners_sixty_percent():
    assert POPULAR_INCLUSION_PCT == 60.0
    assert is_popular(60.0) and is_popular(100.0)
    assert not is_popular(59.9)
    assert not is_popular(None)
    # EDHREC /top puts a raw deck count in the same field.
    assert not is_popular(30627.0)


def test_lists_every_card_at_sixty_percent_or_more_most_played_first(krenko):
    found = find_popular_missing(set(), krenko)
    names = [e["card"] for e in found]
    assert names == [
        "Goblin Warchief", "Skirk Prospector", "Sol Ring", "Impact Tremors",
        "Goblin Matron", "Goblin Chieftain", "Goblin Bombardment",
        "Brightstone Ritual", "Pashalik Mons",
    ]
    assert all(e["inclusion_pct"] >= 60.0 for e in found)
    assert found[0]["inclusion_pct"] == 87.5


def test_a_missing_universal_staple_is_still_mentioned(krenko):
    assert heuristic.is_universal_staple("Sol Ring")
    assert "Sol Ring" in [e["card"] for e in find_popular_missing(set(), krenko)]


def test_cards_already_in_the_deck_are_left_out(krenko):
    found = find_popular_missing({"goblin warchief", "Sol Ring"}, krenko)
    names = [e["card"] for e in found]
    assert "Goblin Warchief" not in names and "Sol Ring" not in names
    assert "Skirk Prospector" in names


def test_basic_lands_are_never_suggested(trostani):
    names = [e["card"] for e in find_popular_missing(set(), trostani)]
    assert names == ["Command Tower", "Sol Ring", "Swords to Plowshares",
                     "Cultivate", "Path to Exile"]


def test_entry_says_whether_the_advisor_also_recommends_the_card(krenko):
    found = find_popular_missing(set(), krenko,
                                 recommended_adds=["Impact Tremors"])
    flags = {e["card"]: e["in_recommendations"] for e in found}
    assert flags["Impact Tremors"] is True
    assert flags["Goblin Matron"] is False


def test_game_changers_are_flagged_from_the_pages_own_section(krenko):
    listed = {c.name for c in krenko.category_lists["Game Changers"]}
    found = find_popular_missing(set(), krenko)
    assert all(e["game_changer"] == (e["card"] in listed) for e in found)


def test_no_edhrec_page_means_no_list():
    assert find_popular_missing({"Sol Ring"}, None) == []


def test_heuristic_puts_popular_cards_first_and_never_trims_them(krenko):
    recs = heuristic._heuristic_swap_recommendations(
        deck_cards=set(), edhrec_page=krenko, add_limit=2, cut_limit=0)
    adds = [r for r in recs if r.action == "add"]
    popular = [r.card for r in adds if r.evidence.get("popular")]
    # All nine, Sol Ring included: a popular universal staple is no
    # longer skipped.
    assert popular == [
        "Goblin Warchief", "Skirk Prospector", "Sol Ring", "Impact Tremors",
        "Goblin Matron", "Goblin Chieftain", "Goblin Bombardment",
        "Brightstone Ritual", "Pashalik Mons",
    ]
    assert [r.card for r in adds[:len(popular)]] == popular
    assert all("popular" in r.reason for r in adds[:len(popular)])


def test_heuristic_considers_popular_cards_outside_the_top_cards_list(hakbal):
    # Kindred Discovery (68%) is only in the page's Enchantments section,
    # which the heuristic never read for adds before 2026-12-29.
    listed_up_top = {c.name for c in hakbal.top_cards + hakbal.high_synergy_cards}
    assert "Kindred Discovery" not in listed_up_top
    recs = heuristic._heuristic_swap_recommendations(
        deck_cards=set(), edhrec_page=hakbal, add_limit=0, cut_limit=0)
    adds = {r.card: r for r in recs if r.action == "add"}
    discovery = adds["Kindred Discovery"]
    assert discovery.evidence["popular"] is True
    assert discovery.evidence["source"] == "edhrec.popular_cards"
    assert "68% of decks" in discovery.reason
    # Island and Forest are at 99% and are not card suggestions.
    assert "Island" not in adds and "Forest" not in adds
    # With add_limit=0 every add left is a popular one.
    assert adds and all(r.evidence.get("popular") for r in adds.values())


def test_whole_page_every_missing_popular_card_is_reported(hakbal):
    found = find_popular_missing({"Sol Ring", "Kindred Discovery"}, hakbal)
    names = [e["card"] for e in found]
    assert "Kindred Discovery" not in names and "Sol Ring" not in names
    assert {"Seafloor Oracle", "Arcane Signet", "Command Tower",
            "Hardened Scales"} <= set(names)
    assert "Island" not in names and "Forest" not in names
    shares = [e["inclusion_pct"] for e in found]
    assert shares == sorted(shares, reverse=True) and shares[-1] >= 60.0
    assert len(names) == len(set(names))


def test_report_text_names_the_popular_cards(krenko):
    entries = find_popular_missing(set(), krenko,
                                   recommended_adds=["Goblin Warchief"])
    lines = format_popular_missing(entries)
    assert lines[0].startswith("Popular cards missing (9)")
    assert any("Goblin Warchief" in ln and "87% of decks" in ln
               and "not in the adds" not in ln for ln in lines)
    assert any("Sol Ring" in ln and "not in the adds above" in ln
               for ln in lines)
    assert format_popular_missing([]) == []

    report = SimpleNamespace(
        deck_filename="x.dck", bracket=3, commander_names=["Krenko, Mob Boss"],
        source="heuristic", recommendations=[], popular_missing=entries,
        diagnosis=SimpleNamespace(pattern_summary="", weakness_signals=[],
                                  priority_roles=[]),
    )
    text = _format_report_text(report)
    assert "Popular cards missing (9)" in text
    assert text.index("Popular cards missing") < text.index("Recommended cuts")
    assert text.isascii()


def test_passed_over_cards_say_why(krenko):
    entries = find_popular_missing(set(), krenko,
                                   recommended_adds=["Goblin Warchief"])
    explained = {e["card"]: e["why_not_recommended"] for e in explain_passed_over(
        entries,
        skipped_for_saturation=[{"card": "Skirk Prospector", "role": "ramp",
                                 "deck_count": 13, "threshold": 12}],
        skipped_for_ownership=[{"card": "Goblin Matron", "reason": "unowned"}],
    )}
    assert explained["Goblin Warchief"] is None            # it is recommended
    assert explained["Skirk Prospector"] == "deck already has 13 ramp cards"
    assert explained["Goblin Matron"] == "not owned (owned-only mode)"
    assert explained["Sol Ring"] is None                   # reason unknown
    assert explained["Impact Tremors"] is None             # reason unknown
    assert "why_not_recommended" not in entries[0]         # input untouched


def test_popular_universal_staple_is_recommended_not_just_mentioned(hakbal):
    # The owner's example: Arcane Signet, in 80% of Hakbal decks.
    assert heuristic.is_universal_staple("Arcane Signet")
    recs = heuristic._heuristic_swap_recommendations(
        deck_cards={"Sol Ring"}, edhrec_page=hakbal, cut_limit=0)
    signet = next(r for r in recs if r.card == "Arcane Signet")
    assert signet.action == "add" and signet.evidence["popular"] is True
    assert "80% of decks" in signet.reason


def test_saturation_guard_keeps_a_popular_add(hakbal):
    from commander_builder._advisor_filters import _filter_for_saturation
    from commander_builder.staples import ROLE_SATURATION_THRESHOLDS
    recs = heuristic._heuristic_swap_recommendations(
        deck_cards=set(), edhrec_page=hakbal, cut_limit=0)
    full = {role: limit + 5 for role, limit in ROLE_SATURATION_THRESHOLDS.items()}
    kept, skipped = _filter_for_saturation(recs, full)
    kept_names = {r.card for r in kept}
    popular = {r.card for r in recs if r.evidence.get("popular")}
    assert popular and popular <= kept_names
    assert not any(s["card"] in popular for s in skipped)


def test_backstop_adds_cover_what_another_source_left_out(hakbal):
    extra = popular_add_recommendations(
        {"Sol Ring"}, hakbal, existing_adds=["Kindred Discovery"])
    names = [r.card for r in extra]
    assert "Arcane Signet" in names and "Seafloor Oracle" in names
    assert "Kindred Discovery" not in names and "Sol Ring" not in names
    assert "Island" not in names
    assert all(r.action == "add" and r.evidence["popular"] for r in extra)
    shares = [r.evidence["inclusion_pct"] for r in extra]
    assert shares == sorted(shares, reverse=True)
    assert popular_add_recommendations({"Sol Ring"}, None) == []
