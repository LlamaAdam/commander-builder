"""The owner's 60% rule, end to end (2027-01-01).

Any card that 60% or more of a commander's EDHREC decks run and the deck
lacks must be (1) listed in ``popular_missing`` and (2) RECOMMENDED as an
add, for every advice source, and stay recommended through every budget
trim. Only owned-only mode and the commander's colour identity may take
one away, each with its reason shown.

Every test drives the real ``advise()`` pipeline over captured data (see
``tests/advisor_real_data.py``): the owner's two Hakbal lists, the whole
Hakbal EDHREC page of 2026-12-29, the top-liked Moxfield decks for Hakbal
and Scryfall records for every card those name.
"""

import json

import pytest

from commander_builder import improvement_advisor as ia
from commander_builder import staples
from commander_builder._advisor_filters import (
    _dedupe_adds,
    _flag_popular_adds,
    _filter_for_saturation,
)
from commander_builder._advisor_models import SwapRecommendation
from commander_builder.change_budget import TIER_CAPS, trim_recommendations
from commander_builder.collection import match_key
from commander_builder.popular_missing import (
    OFF_COLOUR_REASON,
    UNOWNED_REASON,
    find_popular_missing,
    reconcile_with_recommendations,
)
from tests import advisor_real_data as rd

pytestmark = [
    pytest.mark.slow,
    pytest.mark.usefixtures(
        "offline_scryfall", "offline_edhrec", "offline_moxfield",
        "offline_game_changers",
    ),
]

ORIGINAL = "hakbal_original_2026-12-27.dck"
V2 = "hakbal_v2_2026-12-27.dck"
DECK_NAME = "[USER] Hakbal of the Surging Soul [B3].dck"

#: What the original list lacks from the 60%+ cards of the captured page.
ORIGINAL_POPULAR = [
    "Cold-Eyed Selkie", "Seafloor Oracle", "Reliquary Tower",
    "Ripples of Potential", "Path of Ancestry", "Tatyova, Benthic Druid",
    "Zegana, Utopian Speaker", "Vineglimmer Snarl", "Beast Within",
    "Unclaimed Territory",
]


def _setup(monkeypatch, tmp_path, fixture=ORIGINAL, *, text=None, **kwargs):
    kwargs.setdefault("commander_page", rd.hakbal_page())
    rd.install(monkeypatch, **kwargs)
    deck_dir = tmp_path / "decks"
    deck = rd.write_deck(deck_dir, DECK_NAME,
                         text if text is not None else rd.deck_text(fixture))
    return deck, deck_dir


def _advise(deck, deck_dir, **kwargs):
    return ia.advise(deck, 3, deck_dir=deck_dir,
                     match_dir=deck_dir / "_matches", **kwargs)


def _assert_rule_holds(report, expected=None):
    """Every listed card is an add, is flagged, and says so."""
    listed = [e["card"] for e in report.popular_missing]
    if expected is not None:
        assert listed == expected
    assert listed, "the deck lacks popular cards; the list must not be empty"
    added = {match_key(n) for n in rd.adds(report)}
    for entry in report.popular_missing:
        assert match_key(entry["card"]) in added, entry
        assert entry["in_recommendations"] is True, entry
        assert entry["why_not_recommended"] is None, entry
    flagged = {match_key(r.card) for r in report.recommendations
               if r.action == "add" and r.evidence.get("popular")}
    assert {match_key(n) for n in listed} <= flagged
    assert not any(match_key(s["card"]) in flagged
                   for s in report.skipped_for_saturation)


# --- every source ---------------------------------------------------------

def test_heuristic_recommends_every_popular_card(monkeypatch, tmp_path):
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    report = _advise(deck, deck_dir, source="heuristic")
    assert report.source == "heuristic"
    _assert_rule_holds(report, ORIGINAL_POPULAR)
    # Basic lands are at 99% on the page and are never listed.
    assert not {"Island", "Forest"} & {e["card"] for e in report.popular_missing}


def test_bracket_peers_popular_card_survives_a_saturated_role(
        monkeypatch, tmp_path):
    """Beast Within is suggested BY THE PEER DECKS (not by the backstop),
    and the deck's removal count is at the saturation line. Before
    2027-01-01 only the backstop's own recs carried the flag, so this one
    was dropped as "one removal spell too many"."""
    deck, deck_dir = _setup(monkeypatch, tmp_path,
                            peer_decks=rd.hakbal_peer_decks())
    main = set(ia.dck_utils.main_card_names(rd.deck_text(ORIGINAL)))
    removal = staples.count_deck_roles(main)["removal"]
    # The saturation line is put AT the deck's own removal count for this
    # test, so "a saturated role" holds whatever the owner's numbers are
    # (the line moved from 8 to 10 on 2026-12-31 and this deck has 9) and
    # however the role classifier counts the deck.
    assert removal > 0
    monkeypatch.setitem(staples.ROLE_SATURATION_THRESHOLDS, "removal", removal)
    assert staples.is_role_saturated("removal", removal)

    report = _advise(deck, deck_dir, source="bracket_peers")
    assert report.source == "bracket_peers"
    beast = next(r for r in report.recommendations if r.card == "Beast Within")
    assert beast.evidence["source"] == "bracket_peers"
    assert beast.evidence["role"] == "removal"
    assert beast.evidence["popular"] is True
    _assert_rule_holds(report, ORIGINAL_POPULAR)


def test_llm_source_recommends_every_popular_card_and_keeps_its_pairs(
        monkeypatch, tmp_path):
    """The model suggests one popular card itself (Beast Within, into a
    saturated role) and one card of its own; the backstop adds the rest
    AFTER the model's adds, so the model's pairs are what gets applied."""
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    rd.llm_reply(monkeypatch, {
        "rationale": "Trade two off-theme cards for interaction.",
        "added": ["Beast Within", "Quandrix Command"],
        "removed": ["Mana Leak", "Veil of Summer"],
    })
    report = _advise(deck, deck_dir, source="claude")
    assert report.source == "claude" and report.fallback_reason is None
    _assert_rule_holds(report, ORIGINAL_POPULAR)

    added = rd.adds(report)
    assert added[:2] == ["Beast Within", "Quandrix Command"]
    assert rd.cuts(report) == ["Mana Leak", "Veil of Summer"]
    beast = next(r for r in report.recommendations if r.card == "Beast Within")
    assert beast.evidence["source"] == "claude"

    from commander_builder.web.deck_text_ops import _apply_swaps_to_dck
    _text, applied_adds, applied_cuts, _kept = _apply_swaps_to_dck(
        rd.deck_text(ORIGINAL), report.recommendations)
    assert applied_adds == ["Beast Within", "Quandrix Command"]
    assert applied_cuts == ["Mana Leak", "Veil of Summer"]


def test_llm_fallback_still_recommends_every_popular_card(
        monkeypatch, tmp_path):
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    rd.llm_reply(monkeypatch, "I could not decide on any swaps today.")
    report = _advise(deck, deck_dir, source="claude")
    assert report.source == "heuristic" and report.fallback_reason
    _assert_rule_holds(report, ORIGINAL_POPULAR)


def test_streamed_phases_end_in_the_same_rule(monkeypatch, tmp_path):
    deck, deck_dir = _setup(monkeypatch, tmp_path, V2)
    phases = list(ia._advise_steps(
        deck, 3, deck_dir=deck_dir, match_dir=deck_dir / "_matches"))
    assert [p.phase for p in phases] == [
        "diagnosis", "manabase", "primary", "complete"]
    _assert_rule_holds(phases[-1].data["report"], [
        "Kopala, Warden of Waves", "Merfolk Sovereign", "Mist Dancer",
        "Zegana, Utopian Speaker", "Deeproot Pilgrimage",
        "Vineglimmer Snarl", "Rapid Hybridization", "Deeproot Historian",
    ])


# --- every trim -----------------------------------------------------------

@pytest.mark.parametrize("mode", sorted(TIER_CAPS))
@pytest.mark.parametrize("source", ["heuristic", "bracket_peers", "claude"])
def test_budget_trim_keeps_every_popular_add(monkeypatch, tmp_path,
                                             mode, source):
    deck, deck_dir = _setup(monkeypatch, tmp_path,
                            peer_decks=rd.hakbal_peer_decks())
    rd.llm_reply(monkeypatch, {
        "rationale": "r", "added": ["Quandrix Command"],
        "removed": ["Mana Leak"]})
    report = _advise(deck, deck_dir, source=source)
    assert report.source == source
    max_adds, max_cuts = TIER_CAPS[mode]

    report.recommendations = trim_recommendations(
        report.recommendations, max_adds, max_cuts)
    report.popular_missing = report.popular_missing_now()

    _assert_rule_holds(report, ORIGINAL_POPULAR)
    optional = [r for r in report.recommendations
                if r.action == "add" and not r.evidence.get("popular")]
    assert len(optional) <= max_adds
    assert len(rd.cuts(report)) <= max_cuts


def test_even_a_zero_budget_keeps_the_popular_adds(monkeypatch, tmp_path):
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    report = _advise(deck, deck_dir)
    kept = trim_recommendations(report.recommendations, 0, 0)
    assert sorted(r.card for r in kept) == sorted(ORIGINAL_POPULAR)


def test_trim_does_not_mutate_and_non_popular_adds_still_cap():
    recs = [SwapRecommendation(f"Card {i}", "add", "r") for i in range(4)]
    recs.insert(3, SwapRecommendation("Popular", "add", "r",
                                      {"popular": True}))
    before = list(recs)
    kept = trim_recommendations(recs, 2, 0)
    assert [r.card for r in kept] == ["Card 0", "Card 1", "Popular"]
    assert recs == before


def test_verdict_trim_keeps_every_popular_add(monkeypatch, tmp_path):
    """The card-score verdict trim ("keep": at most 2 changes)."""
    from types import SimpleNamespace

    from commander_builder import bubble_analysis
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    report = _advise(deck, deck_dir)
    verdict = {"total": 82, "verdict": "keep", "change_budget": [0, 2]}

    trimmed = bubble_analysis.apply_verdict_to_report(
        report, ctx=SimpleNamespace(),
        score_fn=lambda **kw: verdict, bubble_fn=lambda **kw: [])

    assert trimmed.deck_score == verdict
    _assert_rule_holds(trimmed, ORIGINAL_POPULAR)
    optional = [r for r in trimmed.recommendations
                if r.action == "add" and not r.evidence.get("popular")
                and not str(r.evidence.get("source", "")).endswith("_essentials")]
    assert len(optional) <= 2 and len(rd.cuts(trimmed)) <= 2
    # the input report is untouched
    assert len(report.recommendations) > len(trimmed.recommendations)


def test_reconcile_reads_the_final_list_and_gives_a_reason():
    entries = [
        {"card": "Beast Within", "in_recommendations": True,
         "why_not_recommended": None},
        {"card": "Seafloor Oracle", "in_recommendations": False,
         "why_not_recommended": UNOWNED_REASON},
        {"card": "Cold-Eyed Selkie", "in_recommendations": False,
         "why_not_recommended": None},
    ]
    final = [SwapRecommendation("Cold-Eyed Selkie", "add", "r"),
             SwapRecommendation("Beast Within", "cut", "r")]
    out = {e["card"]: e for e in reconcile_with_recommendations(
        entries, final, reason="trimmed by the change budget")}
    assert out["Beast Within"]["in_recommendations"] is False
    assert out["Beast Within"]["why_not_recommended"] == (
        "trimmed by the change budget")
    assert out["Seafloor Oracle"]["why_not_recommended"] == UNOWNED_REASON
    assert out["Cold-Eyed Selkie"]["in_recommendations"] is True
    assert entries[0]["in_recommendations"] is True   # input untouched


# --- every surface --------------------------------------------------------

@pytest.mark.parametrize("mode", ["polish", "auto", None])
def test_cli_text_and_manifest_agree_after_the_trim(
        monkeypatch, tmp_path, capsys, mode):
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(ia, "DECK_DIR", deck_dir)
    monkeypatch.setattr(ia, "MATCH_DIR", deck_dir / "_matches")
    out = tmp_path / "advice.json"
    argv = ["--user", DECK_NAME, "--bracket", "3", "--output", str(out)]
    if mode:
        argv += ["--mode", mode]

    assert ia.main(argv) == 0

    text = capsys.readouterr().out
    assert text.isascii()
    assert f"Popular cards missing ({len(ORIGINAL_POPULAR)})" in text
    assert "not in the adds above" not in text and "trimmed" not in text
    manifest = json.loads(out.read_text(encoding="utf-8"))
    assert [e["card"] for e in manifest["popular_missing"]] == ORIGINAL_POPULAR
    added = {match_key(n) for n in manifest["added"]}
    for entry in manifest["popular_missing"]:
        assert entry["in_recommendations"] is True
        assert match_key(entry["card"]) in added
    for name in ORIGINAL_POPULAR:
        assert f"+ {name}  (" in text


def test_manifest_popular_list_follows_a_later_change(monkeypatch, tmp_path):
    """``to_manifest`` reads the list against the recommendations as they
    are when it is rendered, so no caller can make the two disagree."""
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    report = _advise(deck, deck_dir)
    report.recommendations = [r for r in report.recommendations
                              if r.card != "Beast Within"]
    manifest = report.to_manifest()
    entry = next(e for e in manifest["popular_missing"]
                 if e["card"] == "Beast Within")
    assert "Beast Within" not in manifest["added"]
    assert entry["in_recommendations"] is False
    assert entry["why_not_recommended"]


@pytest.mark.parametrize("mode", ["polish", "overhaul", "rebuild", "free",
                                  "auto", None])
def test_web_audit_payload_agrees_after_the_trim(monkeypatch, tmp_path, mode):
    from commander_builder.web import routes_audit
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(routes_audit, "audit_pricing_fields",
                        lambda *a, **k: {})
    monkeypatch.setattr(routes_audit, "fetch_salt_list", lambda: {})
    report = _advise(deck, deck_dir)

    payload = routes_audit._build_audit_payload(
        report, original=rd.deck_text(ORIGINAL), deck_id=DECK_NAME,
        bracket=3, requested="heuristic", byo_key="", mode=mode)

    assert [e["card"] for e in payload["popular_missing"]] == ORIGINAL_POPULAR
    added = {match_key(e["card"]) for e in payload["added"]}
    for entry in payload["popular_missing"]:
        assert entry["in_recommendations"] is True
        assert match_key(entry["card"]) in added
    assert payload["skipped_for_rules"] == []
    json.dumps(payload["popular_missing"])


def test_api_advise_payload_lists_the_popular_cards(monkeypatch, tmp_path):
    from commander_builder.web import deck_insights
    deck, _deck_dir = _setup(monkeypatch, tmp_path)
    payload = deck_insights._build_advise_payload(deck, 3)
    assert [e["card"] for e in payload["popular_missing"]] == ORIGINAL_POPULAR
    suggested = {s["card"]: s for s in payload["suggestions"]}
    for name in ORIGINAL_POPULAR:
        assert suggested[name]["popular"] is True
    assert all(e["in_recommendations"] for e in payload["popular_missing"])
    # the older helper keeps its shape (a list of adds)
    assert deck_insights._build_suggested_adds(deck, 3) == payload["suggestions"]


# --- what the deck "has" --------------------------------------------------

def test_a_commander_is_never_reported_missing_or_added(monkeypatch, tmp_path):
    """Kopala is on 88% of Hakbal decks and the v2 list does not run it.
    Put in the command zone beside Hakbal it is a card the deck HAS."""
    text = rd.with_commanders(
        rd.deck_text(V2), [rd.HAKBAL, "Kopala, Warden of Waves"])
    deck, deck_dir = _setup(monkeypatch, tmp_path, text=text)
    for source in ("heuristic", "bracket_peers"):
        report = _advise(deck, deck_dir, source=source)
        assert "Kopala, Warden of Waves" not in rd.adds(report)
        listed = [e["card"] for e in report.popular_missing]
        assert "Kopala, Warden of Waves" not in listed
        assert "Merfolk Sovereign" in listed
        _assert_rule_holds(report)


def test_llm_add_of_a_commander_is_refused(monkeypatch, tmp_path):
    text = rd.with_commanders(
        rd.deck_text(V2), [rd.HAKBAL, "Kopala, Warden of Waves"])
    deck, deck_dir = _setup(monkeypatch, tmp_path, text=text)
    rd.llm_reply(monkeypatch, {
        "rationale": "r",
        "added": ["Kopala, Warden of Waves", "Merfolk Sovereign"],
        "removed": []})
    report = _advise(deck, deck_dir, source="claude")
    assert "Kopala, Warden of Waves" not in rd.adds(report)
    refused = {(s["card"], s["reason"]) for s in report.skipped_for_rules}
    assert ("Kopala, Warden of Waves",
            "is a commander of this deck") in refused


# --- the two filters that may drop a popular add --------------------------

def test_off_colour_popular_card_says_why(monkeypatch, tmp_path):
    """A mono-blue commander read against the (green-blue) Hakbal page:
    the green 60% cards are listed, not recommended, and say why."""
    text = rd.with_commanders(
        rd.without_cards(rd.deck_text(V2), ["Kopala, Warden of Waves"]),
        ["Kopala, Warden of Waves"])
    deck, deck_dir = _setup(monkeypatch, tmp_path, text=text)
    report = _advise(deck, deck_dir)

    by_card = {e["card"]: e for e in report.popular_missing}
    records = rd.card_records()
    off_colour = [name for name in by_card
                  if "G" in records[match_key(name)]["color_identity"]]
    assert "Zegana, Utopian Speaker" in off_colour
    for name in off_colour:
        assert name not in rd.adds(report)
        assert by_card[name]["in_recommendations"] is False
        assert by_card[name]["why_not_recommended"] == OFF_COLOUR_REASON
        assert OFF_COLOUR_REASON == "outside the commander's colours"
    in_colour = [n for n in by_card if n not in off_colour]
    assert "Merfolk Sovereign" in in_colour
    for name in in_colour:
        assert name in rd.adds(report)
        assert by_card[name]["in_recommendations"] is True
    text_out = ia._format_report_text(report)
    assert ("Zegana, Utopian Speaker  (73% of decks, draw)  "
            "[outside the commander's colours]") in text_out


@pytest.mark.parametrize("source", ["heuristic", "bracket_peers"])
def test_owned_only_mode_drops_an_unowned_popular_card_and_says_why(
        monkeypatch, tmp_path, source):
    deck, deck_dir = _setup(monkeypatch, tmp_path,
                            peer_decks=rd.hakbal_peer_decks())
    owned = [n for n in ORIGINAL_POPULAR if n != "Seafloor Oracle"]
    collection = tmp_path / "collection.txt"
    collection.write_text("\n".join(owned) + "\n", encoding="utf-8")

    report = _advise(deck, deck_dir, source=source,
                     collection_path=collection, owned_only=True)

    by_card = {e["card"]: e for e in report.popular_missing}
    assert list(by_card) == ORIGINAL_POPULAR          # never shortened
    assert "Seafloor Oracle" not in rd.adds(report)
    assert by_card["Seafloor Oracle"]["in_recommendations"] is False
    assert by_card["Seafloor Oracle"]["why_not_recommended"] == UNOWNED_REASON
    for name in owned:
        assert name in rd.adds(report)
        assert by_card[name]["in_recommendations"] is True
    assert "Seafloor Oracle  (79% of decks, draw)  [not owned (owned-only mode)]" \
        in ia._format_report_text(report)


def test_flag_mode_keeps_an_unowned_popular_card(monkeypatch, tmp_path):
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    collection = tmp_path / "collection.txt"
    collection.write_text("Beast Within\n", encoding="utf-8")
    report = _advise(deck, deck_dir, collection_path=collection)
    _assert_rule_holds(report, ORIGINAL_POPULAR)
    oracle = next(r for r in report.recommendations
                  if r.card == "Seafloor Oracle")
    assert oracle.evidence["owned"] is False


# --- the flag itself ------------------------------------------------------

def test_flag_is_set_for_any_source_before_the_saturation_guard():
    page = rd.hakbal_page()
    keys = {match_key(e["card"]) for e in find_popular_missing(set(), page)}
    recs = [
        SwapRecommendation("Beast Within", "add", "r",
                           {"source": "edhrec.average_deck", "role": "removal"}),
        SwapRecommendation("Seafloor Oracle", "add", "r",
                           {"source": "lift", "role": "draw"}),
        SwapRecommendation("Reliquary Tower", "add", "r",
                           {"source": "manabase_essentials", "role": "land"}),
        SwapRecommendation("Quandrix Command", "add", "r",
                           {"source": "bracket_peers", "role": "removal"}),
        SwapRecommendation("Beast Within", "cut", "r", {}),
    ]
    _flag_popular_adds(recs, keys)
    assert [bool(r.evidence.get("popular")) for r in recs] == [
        True, True, True, False, False]
    full = {role: limit + 5
            for role, limit in staples.ROLE_SATURATION_THRESHOLDS.items()}
    kept, skipped = _filter_for_saturation(recs, full)
    assert [s["card"] for s in skipped] == ["Quandrix Command"]
    assert {"Beast Within", "Seafloor Oracle"} <= {r.card for r in kept}


def test_final_dedupe_treats_both_spellings_of_a_double_faced_card_as_one(
        monkeypatch, tmp_path):
    """The model names the card as EDHREC does, the lift corpus by its
    front face. One add, and the first spelling wins."""
    full = "Hadana's Climb // Winged Temple of Orazca"
    assert match_key(full) in rd.card_records()
    deck, deck_dir = _setup(monkeypatch, tmp_path)
    from commander_builder import lift_analysis
    monkeypatch.setattr(
        lift_analysis, "lift_recommendations",
        lambda *a, **k: [SwapRecommendation(
            "Hadana's Climb", "add", "Lift Web: pairs with the deck",
            {"source": "lift", "role": "other"})])
    rd.llm_reply(monkeypatch, {"rationale": "r", "added": [full],
                               "removed": ["Mana Leak"]})
    report = _advise(deck, deck_dir, source="claude")
    spellings = [n for n in rd.adds(report)
                 if match_key(n) == match_key(full)]
    assert spellings == [full]

    recs = [SwapRecommendation(full, "add", "a"),
            SwapRecommendation("hadana's climb", "add", "b"),
            SwapRecommendation("Hadana's Climb", "cut", "c")]
    assert [r.reason for r in _dedupe_adds(recs)] == ["a", "c"]
