"""meta_test tests — pure-helpers verified directly, run_meta_test mocked
at the network + Forge boundary."""
import json
from pathlib import Path

import pytest

from commander_builder.meta_test import (
    CardDiffReport,
    ReferenceDeck,
    _parse_main_card_names,
    _ref_destination,
    compute_card_diff,
    fetch_reference_decks,
    format_report_text,
)

# Offline at the module seams (audit open bug 3, 2026-09-09): under the suite-
# wide network block the pipelines these tests drive were reaching EDHREC and
# the WotC scrape behind degrade guards. The shared fixtures make those
# upstreams miss instantly; a test wanting a specific answer patches over
# them.
pytestmark = pytest.mark.usefixtures("offline_edhrec", "offline_game_changers")


# --- _ref_destination ------------------------------------------------------

def test_ref_destination_uses_REF_prefix(tmp_path):
    p = _ref_destination("moxfield_top_likes", "Some Deck Name", 3, base=tmp_path)
    assert p.name.startswith("[REF] moxfield-top-likes ")
    assert p.name.endswith("[B3].dck")


def test_ref_destination_unknown_bracket(tmp_path):
    p = _ref_destination("edhrec_average", "Foo", 0, base=tmp_path)
    assert "[B0]" in p.name


# --- _import_reference — Name= alignment (regression) ----------------------

def test_import_reference_rewrites_name_to_ref_filename_stem(tmp_path):
    """Regression: ``to_dck`` stamps the raw Moxfield/EDHREC deck name into
    Name= while the file lands as ``[REF] <tag> <name> [Bn].dck``.
    ``log_parser._normalize`` never strips the '[REF] <tag>' prefix, so the
    normalized filename could never equal the normalized Name= — Forge's
    Match Result wins for the reference were attributed to nobody, every
    reference scored 0, and meta-test systematically flattered the user
    deck. The importer must stamp the on-disk Name= to the filename stem."""
    import re

    from commander_builder.log_parser import _normalize
    from commander_builder.meta_test import _import_reference

    deck_json = {
        "name": "Cool Reference Deck", "publicId": "mx-9", "bracket": 3,
        "boards": {
            "commanders": {"cards": {
                "k1": {"quantity": 1, "card": {"name": "Hakbal"}},
            }},
            "mainboard": {"cards": {
                "k2": {"quantity": 1, "card": {"name": "Sol Ring"}},
            }},
        },
    }
    ref = _import_reference(deck_json, "moxfield_top_likes", deck_dir=tmp_path)
    path = tmp_path / ref.deck_filename
    text = path.read_text(encoding="utf-8")

    m = re.search(r"^Name=(.+)$", text, re.MULTILINE)
    assert m, "reference deck must carry a Name= line"
    # Forge reports Name=; compare_versions queries by filename. The two
    # must normalize identically or the reference's wins vanish.
    assert m.group(1) == path.stem
    assert _normalize(m.group(1)) == _normalize(path.stem)
    assert len(re.findall(r"^Name=", text, re.MULTILINE)) == 1
    # Display name (used in the report header) keeps the human label.
    assert ref.name == "Cool Reference Deck"
    # Card content unaffected by the rewrite.
    assert "Sol Ring" in text


# --- _parse_main_card_names ------------------------------------------------

def test_parse_main_card_names_strips_qty_and_set(tmp_path):
    p = tmp_path / "x.dck"
    p.write_text(
        "[Commander]\n1 Atraxa\n[Main]\n1 Sol Ring|CMM|1\n4 Forest|UNF|451\n",
        encoding="utf-8",
    )
    cards = _parse_main_card_names(p)
    assert "Sol Ring" in cards
    assert "Forest" in cards


# --- compute_card_diff -----------------------------------------------------

def _ref(cards: list[str]) -> ReferenceDeck:
    return ReferenceDeck(
        source="test", moxfield_id="x", name="x", bracket=3,
        deck_filename="x.dck", main_cards=cards,
    )


def test_compute_card_diff_empty_when_no_references():
    diff = compute_card_diff(["A", "B"], [])
    assert diff.user_cards == ["A", "B"]
    assert diff.must_add == []
    assert diff.consider == []


def test_must_add_is_intersection_minus_user():
    """Cards in EVERY reference, not in user → must-add."""
    user = ["UserOnly"]
    refs = [_ref(["X", "Y", "Z"]), _ref(["Y", "Z", "W"])]
    diff = compute_card_diff(user, refs)
    # Y and Z are in both refs but not user.
    must_add_cards = sorted(s.card for s in diff.must_add)
    assert must_add_cards == ["Y", "Z"]
    # Each suggestion is in BOTH refs.
    for s in diff.must_add:
        assert s.in_n_references == 2
        assert s.total_references == 2
        assert s.confidence == "ALL"


def test_consider_is_in_some_refs_not_all():
    user = ["UserOnly"]
    refs = [_ref(["X", "Y"]), _ref(["Y", "Z"])]
    diff = compute_card_diff(user, refs)
    must_add_cards = sorted(s.card for s in diff.must_add)
    consider_cards = sorted(s.card for s in diff.consider)
    assert must_add_cards == ["Y"]
    assert consider_cards == ["X", "Z"]
    for s in diff.consider:
        assert s.in_n_references == 1
        assert s.total_references == 2
        assert s.confidence == "1/2"


def test_card_suggestion_frequency_label_unanimous():
    from commander_builder.meta_test import CardSuggestion
    s = CardSuggestion(card="Cyclonic Rift", in_n_references=5, total_references=5)
    assert s.frequency_label == "unanimous (5/5 refs)"
    assert s.confidence_tier == 3


def test_card_suggestion_frequency_label_majority():
    from commander_builder.meta_test import CardSuggestion
    s = CardSuggestion(card="Smothering Tithe", in_n_references=3, total_references=5)
    assert s.frequency_label == "majority (3/5 refs)"
    assert s.confidence_tier == 2


def test_card_suggestion_frequency_label_minority():
    from commander_builder.meta_test import CardSuggestion
    s = CardSuggestion(card="Niche Card", in_n_references=1, total_references=5)
    assert s.frequency_label == "minority (1/5 refs)"
    assert s.confidence_tier == 1


def test_off_meta_is_user_minus_any_ref():
    user = ["UserOnly", "Shared", "AlsoUserOnly"]
    refs = [_ref(["Shared", "OtherRef"])]
    diff = compute_card_diff(user, refs)
    assert sorted(diff.off_meta) == ["AlsoUserOnly", "UserOnly"]


def test_shared_with_user_appears_in_both():
    user = ["A", "B", "C"]
    refs = [_ref(["A", "B"])]
    diff = compute_card_diff(user, refs)
    assert sorted(diff.shared_with_user) == ["A", "B"]


def test_diff_is_case_insensitive_for_set_math():
    """User says 'Sol Bling', ref says 'sol bling' — they should match.
    (Using a non-staple name so the universal-staple filter doesn't drop it.)"""
    user = ["Sol Bling"]
    refs = [_ref(["sol bling", "Other"])]
    diff = compute_card_diff(user, refs)
    assert "Sol Bling" not in diff.off_meta  # ref has it (case-insensitive)
    must_add_cards = {s.card for s in diff.must_add}
    consider_cards = {s.card for s in diff.consider}
    assert "Other" in must_add_cards or "Other" in consider_cards


def test_diff_drops_universal_staples_from_must_add(tmp_path):
    """GAP-029 fix: Sol Ring etc. shouldn't appear in must-add even if the
    user is missing them, because every Commander deck has them anyway."""
    user = ["UserOnly"]
    refs = [_ref(["Sol Ring", "Arcane Signet", "Forest", "Coat of Arms"])]
    diff = compute_card_diff(user, refs)
    must_add_cards = {s.card for s in diff.must_add}
    assert "Sol Ring" not in must_add_cards
    assert "Arcane Signet" not in must_add_cards
    assert "Forest" not in must_add_cards
    # Non-staple still surfaces.
    assert "Coat of Arms" in must_add_cards
    # Excluded list captures the staples we dropped.
    excluded_lc = {c.lower() for c in diff.excluded_universal_staples}
    assert "sol ring" in excluded_lc


def test_diff_drops_universal_staples_from_off_meta():
    """If the user has Sol Ring and the reference doesn't (rare/synthesized
    reference), Sol Ring still shouldn't appear in off-meta."""
    user = ["Sol Ring", "Off-Card"]
    refs = [_ref(["Other"])]   # ref doesn't have Sol Ring or Off-Card
    diff = compute_card_diff(user, refs)
    assert "Sol Ring" not in diff.off_meta
    assert "Off-Card" in diff.off_meta


def test_must_add_sorted_by_frequency_then_name():
    """Higher-frequency suggestions come first; ties break alphabetically."""
    user = []
    refs = [
        _ref(["B", "C", "Y"]),
        _ref(["B", "C", "Z"]),
        _ref(["C", "Z", "A"]),
    ]
    diff = compute_card_diff(user, refs)
    cards_in_order = [s.card for s in diff.must_add]
    # C is in all 3; B in 2; rest in 1. Within ties, alphabetical.
    # Note: only "in ALL refs" goes to must_add, so just C.
    assert cards_in_order == ["C"]


def test_consider_sorted_by_frequency_desc():
    """The 'consider' list (in some refs, not all) ranks by how many refs
    each card is in — highest first."""
    user = []
    refs = [
        _ref(["A", "B"]),
        _ref(["A", "C"]),
        _ref(["A", "D"]),  # A is universal, B/C/D each appear once
    ]
    diff = compute_card_diff(user, refs)
    # A is in all 3 → must_add. B/C/D each in 1 → consider, alphabetical.
    consider_freqs = [s.in_n_references for s in diff.consider]
    # All "consider" entries should have the same frequency (1) here.
    assert all(f == 1 for f in consider_freqs)


def test_must_add_by_role_groups_correctly():
    """Suggestions tagged by role: tutors → tutor bucket, finishers → finisher
    bucket, etc."""
    user = []
    refs = [_ref(["Demonic Tutor", "Craterhoof Behemoth", "Random Card"])]
    diff = compute_card_diff(user, refs)
    groups = diff.must_add_by_role()
    # Each group key maps to a list of CardSuggestion.
    tutor_cards = [s.card for s in groups.get("tutor", [])]
    finisher_cards = [s.card for s in groups.get("finisher", [])]
    other_cards = [s.card for s in groups.get("other", [])]
    assert "Demonic Tutor" in tutor_cards
    assert "Craterhoof Behemoth" in finisher_cards
    assert "Random Card" in other_cards


# --- fetch_reference_decks (HTTP mocked) -----------------------------------

def test_fetch_reference_decks_pulls_top_likes_and_edhrec_avg(tmp_path, monkeypatch):
    """Both auto-references resolve cleanly."""
    fake_mox_top = {
        "name": "Top Likes Deck", "publicId": "mx-1", "bracket": 3,
        "boards": {
            "commanders": {"cards": {"k1": {"quantity": 1, "card": {"name": "Hakbal"}}}},
            "mainboard": {"cards": {
                "k2": {"quantity": 1, "card": {"name": "Coat of Arms", "set": "TSR"}},
                "k3": {"quantity": 1, "card": {"name": "Lord of Atlantis"}},
            }},
        },
    }
    fake_edhrec_avg_url = "https://moxfield.com/decks/edhrec-avg-id"
    fake_edhrec_avg = {
        "name": "EDHREC Average", "publicId": "edhrec-avg-id", "bracket": 3,
        "boards": {
            "commanders": {"cards": {"k1": {"quantity": 1, "card": {"name": "Hakbal"}}}},
            "mainboard": {"cards": {
                "k2": {"quantity": 1, "card": {"name": "Lord of Atlantis"}},
                "k3": {"quantity": 1, "card": {"name": "Kindred Discovery"}},
            }},
        },
    }

    monkeypatch.setattr(
        "commander_builder.meta_test.find_top_liked_deck_for_commander",
        lambda name, bracket=None, **kw: fake_mox_top,
    )

    class _FakePage:
        average_deck_url = fake_edhrec_avg_url
    monkeypatch.setattr(
        "commander_builder.meta_test.fetch_commander_page",
        lambda name, **kw: _FakePage(),
    )
    monkeypatch.setattr(
        "commander_builder.meta_test.fetch_deck",
        lambda deck_id: fake_edhrec_avg,
    )
    # Keep the suite offline: the EDHREC average-deck path calls
    # _fetch_edhrec_average_deck (edhrec_client under the hood), which
    # would otherwise hit the live network. Same stub seam the
    # missing-top-likes test uses.
    monkeypatch.setattr(
        "commander_builder.meta_test._fetch_edhrec_average_deck",
        lambda commander_name, bracket=None, **kw: fake_edhrec_avg,
    )

    refs = fetch_reference_decks(
        "Hakbal of the Surging Soul",
        bracket=3,
        deck_dir=tmp_path,
    )
    assert len(refs) == 2
    sources = {r.source for r in refs}
    assert "moxfield_top_likes" in sources
    assert "edhrec_average" in sources

    # Files written with [REF] prefix.
    files = list(tmp_path.glob("*.dck"))
    assert all(f.name.startswith("[REF]") for f in files)
    assert len(files) == 2


def test_fetch_reference_decks_handles_missing_top_likes(tmp_path, monkeypatch):
    """Moxfield search returns nothing → only EDHREC reference fetched."""
    monkeypatch.setattr(
        "commander_builder.meta_test.find_top_liked_deck_for_commander",
        lambda name, bracket=None, **kw: None,
    )
    # New EDHREC fetcher path: fake fetch_average_deck instead of
    # fetch_commander_page + fetch_deck.
    fake_avg_dict = {
        "name": "EDHREC Average — Foo", "publicId": None, "bracket": 3,
        "boards": {"commanders": {"cards": {}}, "mainboard": {"cards": {}}},
    }
    monkeypatch.setattr(
        "commander_builder.meta_test._fetch_edhrec_average_deck",
        lambda commander_name, bracket=None, **kw: fake_avg_dict,
    )
    refs = fetch_reference_decks("Foo", bracket=3, deck_dir=tmp_path)
    assert len(refs) == 1
    assert refs[0].source == "edhrec_average"


def test_fetch_reference_decks_handles_no_edhrec_url(tmp_path, monkeypatch):
    """EDHREC page has no average_deck_url → only Moxfield reference fetched."""
    monkeypatch.setattr(
        "commander_builder.meta_test.find_top_liked_deck_for_commander",
        lambda name, bracket=None, **kw: {
            "name": "Top", "publicId": "top", "bracket": 3,
            "boards": {"commanders": {"cards": {}}, "mainboard": {"cards": {}}},
        },
    )
    class _FakePage:
        average_deck_url = None
    monkeypatch.setattr(
        "commander_builder.meta_test.fetch_commander_page",
        lambda name, **kw: _FakePage(),
    )
    refs = fetch_reference_decks("Foo", deck_dir=tmp_path)
    assert len(refs) == 1
    assert refs[0].source == "moxfield_top_likes"


def test_fetch_reference_decks_includes_extra_urls(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "commander_builder.meta_test.find_top_liked_deck_for_commander",
        lambda name, bracket=None, **kw: None,
    )
    class _FakePage:
        average_deck_url = None
    monkeypatch.setattr(
        "commander_builder.meta_test.fetch_commander_page",
        lambda name, **kw: _FakePage(),
    )
    fake_manual = {
        "name": "Manual", "publicId": "manual", "bracket": 4,
        "boards": {"commanders": {"cards": {}}, "mainboard": {"cards": {}}},
    }
    monkeypatch.setattr(
        "commander_builder.meta_test.fetch_deck",
        lambda deck_id: fake_manual,
    )
    refs = fetch_reference_decks(
        "Foo",
        extra_urls=["https://moxfield.com/decks/whatever"],
        deck_dir=tmp_path,
    )
    assert len(refs) == 1
    assert refs[0].source == "manual"


# --- format_report_text ----------------------------------------------------

def test_format_report_text_includes_winner_framing():
    from commander_builder.meta_test import CardSuggestion, MetaTestReport
    diff = CardDiffReport(
        must_add=[
            CardSuggestion(card="X", in_n_references=1, total_references=1, role="other"),
            CardSuggestion(card="Y", in_n_references=1, total_references=1, role="other"),
        ],
        consider=[
            CardSuggestion(card="Z", in_n_references=1, total_references=2, role="other"),
        ],
        off_meta=["UserOnly"],
    )
    report = MetaTestReport(
        user_deck="user.dck", bracket=3, timestamp="2026-04-26T00:00:00",
        references=[_ref(["X", "Y", "Z"])],
        comparisons=[],
        card_diff=diff,
        # 3-17 over 20 decisive: exact binomial p ~= 0.0026 — a
        # statistically real loss, so the BEAT framing is earned.
        user_record={
            "user_wins": 3, "user_losses": 17, "draws": 0,
            "total_games": 20, "win_rate": 0.15,
        },
    )
    text = format_report_text(report)
    assert "Must-add" in text
    assert "X" in text and "Y" in text
    assert "BEAT your deck" in text  # significant losses > wins framing


def test_format_report_text_outperform_framing():
    from commander_builder.meta_test import MetaTestReport
    report = MetaTestReport(
        user_deck="user.dck", bracket=3, timestamp="x",
        references=[_ref(["X"])],
        card_diff=CardDiffReport(),
        # 16-4 over 20 decisive: p ~= 0.012 — a statistically real win.
        user_record={
            "user_wins": 16, "user_losses": 4, "draws": 0,
            "total_games": 20, "win_rate": 0.8,
        },
    )
    text = format_report_text(report)
    assert "OUTPERFORMED" in text


# --- verdict-language significance gating (2026-08-16) ----------------------

def test_format_report_no_beat_language_on_coin_flip_record():
    """The CLI default (2 games/reference) routinely produces records like
    1-2 — exact binomial p = 1.0, pure coin flip. The BEAT framing must
    NOT print; the honest not-distinguishable line (with the more-games
    guidance) must, and the card-diff sections stay intact — they are the
    real signal at low N."""
    from commander_builder.meta_test import CardSuggestion, MetaTestReport
    diff = CardDiffReport(
        must_add=[CardSuggestion(card="X", in_n_references=1,
                                 total_references=1, role="other")],
    )
    report = MetaTestReport(
        user_deck="user.dck", bracket=3, timestamp="x",
        references=[_ref(["X"])],
        card_diff=diff,
        user_record={
            "user_wins": 1, "user_losses": 2, "draws": 0,
            "total_games": 3, "win_rate": 1 / 3,
        },
    )
    text = format_report_text(report)
    assert "BEAT" not in text
    assert "OUTPERFORMED" not in text
    assert "not statistically distinguishable over 3 decisive games" in text
    # 3 decisive can never reach p < 0.05 (even 3-0 is p=0.25): the line
    # must say "more games", not name an impossible split.
    assert "6+ decisive" in text
    # Card diff untouched.
    assert "Must-add" in text
    assert "X" in text


def test_format_report_beat_language_allowed_when_significant():
    """4-16 over 20 decisive (p ~= 0.012 < 0.05): a real loss — the BEAT
    framing is allowed through the gate."""
    from commander_builder.meta_test import MetaTestReport
    report = MetaTestReport(
        user_deck="user.dck", bracket=3, timestamp="x",
        references=[_ref(["X"])],
        card_diff=CardDiffReport(),
        user_record={
            "user_wins": 4, "user_losses": 16, "draws": 0,
            "total_games": 20, "win_rate": 0.2,
        },
    )
    text = format_report_text(report)
    assert "BEAT your deck" in text


def test_format_report_names_needed_split_when_reachable():
    """8-2 over 10 decisive is NOT significant (p ~= 0.109); at 10 decisive
    the minimal significant split is 9-1, and the message should say so."""
    from commander_builder.meta_test import MetaTestReport
    report = MetaTestReport(
        user_deck="user.dck", bracket=3, timestamp="x",
        references=[_ref(["X"])],
        card_diff=CardDiffReport(),
        user_record={
            "user_wins": 8, "user_losses": 2, "draws": 0,
            "total_games": 10, "win_rate": 0.8,
        },
    )
    text = format_report_text(report)
    assert "OUTPERFORMED" not in text
    assert "not statistically distinguishable over 10 decisive games" in text
    assert "~9-1" in text


def test_min_significant_split_matches_exact_tails():
    from commander_builder.meta_test import _min_significant_split
    assert _min_significant_split(20) == 15   # p(15,20) ~= 0.041
    assert _min_significant_split(40) == 27   # p(27,40) ~= 0.038; 26-14 is 0.081
    assert _min_significant_split(6) == 6     # only the sweep clears at n=6
    assert _min_significant_split(5) is None  # 5-0 is p=0.0625 — unreachable
    assert _min_significant_split(3) is None


def test_format_report_text_all_draws_framing():
    """0-0-N (all draws) should explicitly say neither could close,
    not 'roughly even'."""
    from commander_builder.meta_test import MetaTestReport
    report = MetaTestReport(
        user_deck="user.dck", bracket=3, timestamp="x",
        references=[_ref(["X"])],
        card_diff=CardDiffReport(),
        user_record={
            "user_wins": 0, "user_losses": 0, "draws": 4,
            "total_games": 4, "win_rate": 0.0,
        },
    )
    text = format_report_text(report)
    assert "NEITHER deck could close" in text
    assert "add a finisher" in text


def test_extra_url_routes_edhrec_through_average_fetcher(tmp_path, monkeypatch):
    """--reference-url with an edhrec.com/average-decks/* URL should go
    through fetch_average_deck, not Moxfield's fetch_deck."""
    monkeypatch.setattr(
        "commander_builder.meta_test.find_top_liked_deck_for_commander",
        lambda name, bracket=None, **kw: None,
    )
    class _FakePage:
        average_deck_url = None
    monkeypatch.setattr(
        "commander_builder.meta_test.fetch_commander_page",
        lambda name, **kw: _FakePage(),
    )

    captured_routes: list[str] = []

    def fake_edhrec(url):
        captured_routes.append(("edhrec", url))
        return {
            "name": "From EDHREC", "publicId": None, "bracket": 3,
            "boards": {"commanders": {"cards": {}}, "mainboard": {"cards": {}}},
        }
    def fake_moxfield(deck_id):
        captured_routes.append(("moxfield", deck_id))
        raise AssertionError("EDHREC URL should not route through Moxfield fetch_deck")

    monkeypatch.setattr(
        "commander_builder.meta_test._fetch_edhrec_deck_by_url", fake_edhrec,
    )
    monkeypatch.setattr("commander_builder.meta_test.fetch_deck", fake_moxfield)

    refs = fetch_reference_decks(
        "Foo",
        extra_urls=["https://edhrec.com/average-decks/foo/upgraded/expensive"],
        deck_dir=tmp_path,
    )
    assert len(refs) == 1
    assert refs[0].source == "manual_edhrec"
    assert captured_routes[0][0] == "edhrec"


def test_extra_url_routes_moxfield_unchanged(tmp_path, monkeypatch):
    """Non-EDHREC URLs still go through Moxfield's fetch_deck."""
    monkeypatch.setattr(
        "commander_builder.meta_test.find_top_liked_deck_for_commander",
        lambda name, bracket=None, **kw: None,
    )
    class _FakePage:
        average_deck_url = None
    monkeypatch.setattr(
        "commander_builder.meta_test.fetch_commander_page",
        lambda name, **kw: _FakePage(),
    )
    monkeypatch.setattr(
        "commander_builder.meta_test.fetch_deck",
        lambda deck_id: {
            "name": "From Moxfield", "publicId": "abc", "bracket": 3,
            "boards": {"commanders": {"cards": {}}, "mainboard": {"cards": {}}},
        },
    )
    refs = fetch_reference_decks(
        "Foo",
        extra_urls=["https://moxfield.com/decks/abc"],
        deck_dir=tmp_path,
    )
    assert len(refs) == 1
    assert refs[0].source == "manual"


# --- run_meta_test — seat-parity alternation across references -------------

def test_run_meta_test_alternates_seat_parity_across_references(
    tmp_path, monkeypatch,
):
    """With the default filler_pairs=1 each comparison is a single pod, so
    compare()'s intra-call seat alternation has nothing to alternate — the
    user deck would sit in seat 1 (on the play, in Forge) for EVERY
    reference. run_meta_test therefore shifts compare()'s seat_parity by
    the reference index so the user's seat-1 share balances across the
    whole meta-test batch instead."""
    from commander_builder import meta_test as mt
    from commander_builder.compare_versions import ComparisonReport, VersionStats

    deck_dir = tmp_path / "decks"
    deck_dir.mkdir(parents=True)
    user = deck_dir / "[USER] Mine [B3].dck"
    user.write_text(
        "[metadata]\nName=Mine\n[Commander]\n1 Cmdr\n[Main]\n1 Forest\n",
        encoding="utf-8",
    )

    refs = [
        mt.ReferenceDeck(
            source="manual", moxfield_id=None, name=f"Ref{i}", bracket=3,
            deck_filename=f"[REF] Ref{i} [B3].dck", main_cards=["Forest"],
        )
        for i in range(3)
    ]
    monkeypatch.setattr(mt, "_parse_commander_names_from_dck", lambda p: ["Cmdr"])
    monkeypatch.setattr(mt, "fetch_reference_decks", lambda *a, **kw: refs)

    captured: list[dict] = []

    def fake_compare(**kwargs):
        captured.append(kwargs)
        return ComparisonReport(
            old_deck=kwargs["old_deck"], new_deck=kwargs["new_deck"],
            bracket=3, timestamp="x", mode="pod",
            games_per_pod=kwargs["games_per_pod"],
            old_stats=VersionStats(deck_filename=kwargs["old_deck"], wins=1),
            new_stats=VersionStats(deck_filename=kwargs["new_deck"], wins=1),
        )

    monkeypatch.setattr(mt, "compare", fake_compare)

    mt.run_meta_test(
        user_deck=user.name, bracket=3,
        out_dir=tmp_path / "_meta", deck_dir=deck_dir,
    )

    # One compare() per reference, parity alternating 0, 1, 0 — the user
    # deck (old_deck) is seated first on even parities only.
    assert [c["seat_parity"] for c in captured] == [0, 1, 0]
    assert all(c["old_deck"] == user.name for c in captured)


def test_run_meta_test_quiets_per_call_note_and_prints_one_aggregate(
    tmp_path, monkeypatch, capsys,
):
    """Round 3: with filler_pairs=1 every per-reference compare() is a
    single (odd) pod, so compare()'s odd-pod residual note would print once
    per reference — N copies of a warning about a residual that is
    deliberate and cancels across the batch. run_meta_test must (a) pass
    suppress_seat_note=True to every compare() call and (b) print exactly
    ONE aggregate seat-balance line built from the reports'
    h2h_seat_balance fields."""
    from commander_builder import meta_test as mt
    from commander_builder.compare_versions import ComparisonReport, VersionStats

    deck_dir = tmp_path / "decks"
    deck_dir.mkdir(parents=True)
    user = deck_dir / "[USER] Mine [B3].dck"
    user.write_text(
        "[metadata]\nName=Mine\n[Commander]\n1 Cmdr\n[Main]\n1 Forest\n",
        encoding="utf-8",
    )
    refs = [
        mt.ReferenceDeck(
            source="manual", moxfield_id=None, name=f"Ref{i}", bracket=3,
            deck_filename=f"[REF] Ref{i} [B3].dck", main_cards=["Forest"],
        )
        for i in range(3)
    ]
    monkeypatch.setattr(mt, "_parse_commander_names_from_dck", lambda p: ["Cmdr"])
    monkeypatch.setattr(mt, "fetch_reference_decks", lambda *a, **kw: refs)

    captured: list[dict] = []

    def fake_compare(**kwargs):
        captured.append(kwargs)
        # Mirror the real single-pod balance: even parity seats the user
        # (old) first, odd parity seats the reference (new) first.
        user_first = kwargs["seat_parity"] % 2 == 0
        return ComparisonReport(
            old_deck=kwargs["old_deck"], new_deck=kwargs["new_deck"],
            bracket=3, timestamp="x", mode="pod",
            games_per_pod=kwargs["games_per_pod"],
            old_stats=VersionStats(deck_filename=kwargs["old_deck"], wins=1),
            new_stats=VersionStats(deck_filename=kwargs["new_deck"], wins=1),
            h2h_seat_balance={
                "old_first": 1 if user_first else 0,
                "new_first": 0 if user_first else 1,
            },
        )

    monkeypatch.setattr(mt, "compare", fake_compare)

    mt.run_meta_test(
        user_deck=user.name, bracket=3,
        out_dir=tmp_path / "_meta", deck_dir=deck_dir,
    )

    # Every compare() call was told to hold the per-call note.
    assert all(c["suppress_seat_note"] is True for c in captured)
    out = capsys.readouterr().out
    # ONE aggregate line: parities 0,1,0 seat the user first in 2 of 3.
    assert out.count("seat balance") == 1
    assert "user deck took seat 1 (on the play) in 2 of 3" in out
    assert "across 3 reference(s)" in out


def test_run_meta_test_total_games_includes_filler_wins(tmp_path, monkeypatch):
    """Honest totals (2026-07-19): user_record.total_games is ALL attributed
    games played, not just user W + L + D — games a filler seat won used to
    vanish from the total ('over 11 games' for a 20-game run). filler_wins
    makes the arithmetic transparent: W + L + D + filler_wins == total."""
    from commander_builder import meta_test as mt
    from commander_builder.compare_versions import ComparisonReport, VersionStats

    deck_dir = tmp_path / "decks"
    deck_dir.mkdir(parents=True)
    user = deck_dir / "[USER] Mine [B3].dck"
    user.write_text(
        "[metadata]\nName=Mine\n[Commander]\n1 Cmdr\n[Main]\n1 Forest\n",
        encoding="utf-8",
    )
    refs = [
        mt.ReferenceDeck(
            source="manual", moxfield_id=None, name=f"Ref{i}", bracket=3,
            deck_filename=f"[REF] Ref{i} [B3].dck", main_cards=["Forest"],
        )
        for i in range(2)
    ]
    monkeypatch.setattr(mt, "_parse_commander_names_from_dck", lambda p: ["Cmdr"])
    monkeypatch.setattr(mt, "fetch_reference_decks", lambda *a, **kw: refs)

    def fake_compare(**kwargs):
        # Per comparison: 10 attributed games — user 3, ref 4, 1 draw,
        # and 2 won by the filler seats (10 - 3 - 4 - 1).
        return ComparisonReport(
            old_deck=kwargs["old_deck"], new_deck=kwargs["new_deck"],
            bracket=3, timestamp="x", mode="pod",
            games_per_pod=kwargs["games_per_pod"],
            total_games=10, draws=1,
            old_stats=VersionStats(deck_filename=kwargs["old_deck"], wins=3),
            new_stats=VersionStats(deck_filename=kwargs["new_deck"], wins=4),
        )

    monkeypatch.setattr(mt, "compare", fake_compare)

    report = mt.run_meta_test(
        user_deck=user.name, bracket=3,
        out_dir=tmp_path / "_meta", deck_dir=deck_dir,
    )

    rec = report.user_record
    assert rec["user_wins"] == 6
    assert rec["user_losses"] == 8
    assert rec["draws"] == 2
    assert rec["filler_wins"] == 4
    assert rec["total_games"] == 20  # the TRUE games-played count
    # W + L + D + filler == total: the arithmetic is transparent.
    assert (rec["user_wins"] + rec["user_losses"] + rec["draws"]
            + rec["filler_wins"]) == rec["total_games"]

    # The summary line is honest about the total and shows filler wins.
    text = format_report_text(report)
    assert "over 20 games" in text
    assert "4 won by filler seats" in text

    # Draw-policy label rides along in the persisted dict shape.
    assert report.to_dict()["draw_policy"] == "plain_draw"


def test_parse_main_card_names_tolerates_a_cp1252_deck(tmp_path, capsys):
    """R4-FU B-02 sweep (2026-10-02)."""
    from commander_builder.meta_test import _parse_main_card_names
    p = tmp_path / "x.dck"
    p.write_bytes("[Main]\n1 Sol Ring\n1 Jötun Grunt\n".encode("cp1252"))
    assert _parse_main_card_names(p)[0] == "Sol Ring"
    assert "not valid UTF-8" in capsys.readouterr().err


# --- references compared over the free Forge profiles (round 2) -------------

def _refs_world(tmp_path, monkeypatch, n_refs, n_profiles):
    """A user deck, ``n_refs`` references, ``n_profiles`` real profile dirs
    and a compare() stand-in that records how it was called. Returns
    ``(mt, user filename, deck_dir, profiles, calls)``."""
    import threading
    import time

    from commander_builder import forge_runner as fr
    from commander_builder import meta_test as mt
    from commander_builder.compare_versions import ComparisonReport, VersionStats
    from commander_builder.forge_batch import _PROFILE_LOCK_NAME

    deck_dir = tmp_path / "decks"
    deck_dir.mkdir(parents=True)
    user = deck_dir / "[USER] Mine [B3].dck"
    user.write_text(
        "[metadata]\nName=Mine\n[Commander]\n1 Cmdr\n[Main]\n1 Forest\n",
        encoding="utf-8")
    refs = [mt.ReferenceDeck(source="manual", moxfield_id=None, name=f"Ref{i}",
                             bracket=3, deck_filename=f"[REF] Ref{i} [B3].dck",
                             main_cards=["Forest"]) for i in range(n_refs)]
    monkeypatch.setattr(mt, "_parse_commander_names_from_dck", lambda p: ["Cmdr"])
    monkeypatch.setattr(mt, "fetch_reference_decks", lambda *a, **kw: refs)
    profiles = []
    for i in range(n_profiles):
        prof = tmp_path / "vendor" / ("forge" if i == 0 else f"forge{i + 1}")
        prof.mkdir(parents=True)
        profiles.append(prof)
    monkeypatch.setattr(fr, "VENDOR_FORGE", profiles[0])

    class ProfileRunner:
        def __init__(self, profile):
            self.forge_dir = profile

    monkeypatch.setattr(fr, "_runner_for", ProfileRunner)
    mu = threading.Lock()
    calls = []
    active = {}

    def fake_compare(**kwargs):
        runner = kwargs.get("runner")
        key = str(getattr(runner, "forge_dir", None))
        with mu:
            active[key] = active.get(key, 0) + 1
            calls.append({
                "kwargs": kwargs, "profile": getattr(runner, "forge_dir", None),
                "locked": (runner is not None
                           and (runner.forge_dir / _PROFILE_LOCK_NAME).exists()),
                "shared": active[key] > 1 and runner is not None,
            })
        time.sleep(0.05)
        with mu:
            active[key] -= 1
        # Reference i wins i games; the user always wins one.
        ref_wins = int(kwargs["new_deck"].split("Ref")[1].split(" ")[0])
        return ComparisonReport(
            old_deck=kwargs["old_deck"], new_deck=kwargs["new_deck"],
            bracket=3, timestamp="x", mode="pod",
            games_per_pod=kwargs["games_per_pod"], total_games=1 + ref_wins,
            old_stats=VersionStats(deck_filename=kwargs["old_deck"], wins=1),
            new_stats=VersionStats(deck_filename=kwargs["new_deck"], wins=ref_wins),
        )

    monkeypatch.setattr(mt, "compare", fake_compare)
    return mt, user.name, deck_dir, profiles, calls


def test_run_meta_test_spreads_references_over_free_profiles(tmp_path, monkeypatch):
    from commander_builder.forge_batch import _PROFILE_LOCK_NAME

    mt, user, deck_dir, profiles, calls = _refs_world(tmp_path, monkeypatch, 4, 2)
    report = mt.run_meta_test(user_deck=user, bracket=3, workers=0,
                              out_dir=tmp_path / "_meta", deck_dir=deck_dir)

    assert len(calls) == 4
    # Each compare ran in a profile this run had locked, alone in it, and
    # was told so; it must then keep to that one runner.
    assert {c["profile"] for c in calls} == set(profiles)
    assert all(c["locked"] and not c["shared"] for c in calls)
    assert all(c["kwargs"]["runner_profile_locked"] is True for c in calls)
    assert all(c["kwargs"]["parallel"] is False for c in calls)
    assert not any((p / _PROFILE_LOCK_NAME).exists() for p in profiles)
    # Seat parity still follows the reference's index, whatever order the
    # comparisons finished in, and the report lists them in that order.
    parity = {c["kwargs"]["new_deck"]: c["kwargs"]["seat_parity"] for c in calls}
    assert parity == {f"[REF] Ref{i} [B3].dck": i % 2 for i in range(4)}
    assert [c["new_deck"] for c in report.comparisons] == [
        f"[REF] Ref{i} [B3].dck" for i in range(4)]
    rec = report.user_record
    assert (rec["user_wins"], rec["user_losses"], rec["total_games"]) == (4, 6, 10)


def test_run_meta_test_prints_each_concurrent_comparison_whole(
        tmp_path, monkeypatch, capsys):
    """Two comparisons running at the same time print in turns; the
    console shows each comparison's lines together, header first."""
    import threading

    mt, user, deck_dir, _profiles, _calls = _refs_world(tmp_path, monkeypatch, 2, 2)
    inner = mt.compare
    both_started = threading.Barrier(2, timeout=10)
    turn = {"Ref0": threading.Event(), "Ref1": threading.Event()}

    def chatty_compare(**kwargs):
        name = kwargs["new_deck"].split("] ")[1].split(" [")[0]
        other = "Ref1" if name == "Ref0" else "Ref0"
        both_started.wait()
        if name == "Ref1":
            assert turn["Ref1"].wait(10)
        print(f"{name} pod starting")
        turn[other].set()
        if name == "Ref0":
            assert turn["Ref0"].wait(10)
        print(f"{name} pod done")
        return inner(**kwargs)

    monkeypatch.setattr(mt, "compare", chatty_compare)
    mt.run_meta_test(user_deck=user, bracket=3, workers=0,
                     out_dir=tmp_path / "_meta", deck_dir=deck_dir)

    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    for name in ("Ref0", "Ref1"):
        start = lines.index(f"--- Comparing user vs manual: {name} ---")
        assert lines[start + 1:start + 3] == [
            f"{name} pod starting", f"{name} pod done"]


def test_run_meta_test_default_is_one_reference_after_another(tmp_path, monkeypatch):
    """The function default (workers=1) is the path it always had: no
    runner is handed to compare() and no profile is checked out."""
    mt, user, deck_dir, profiles, calls = _refs_world(tmp_path, monkeypatch, 3, 3)
    mt.run_meta_test(user_deck=user, bracket=3,
                     out_dir=tmp_path / "_meta", deck_dir=deck_dir)
    assert [c["kwargs"]["seat_parity"] for c in calls] == [0, 1, 0]
    assert all(set(c["kwargs"]) == {
        "old_deck", "new_deck", "bracket", "games_per_pod", "filler_pairs",
        "seat_parity", "suppress_seat_note"} for c in calls)


@pytest.mark.parametrize("n_refs, n_profiles, busy", [(3, 1, 0), (1, 3, 0), (3, 3, 2)])
def test_run_meta_test_auto_workers_falls_back_to_sequential(
        tmp_path, monkeypatch, n_refs, n_profiles, busy):
    """One profile on the host, one reference, or one free profile: the
    references run one after another exactly as with workers=1."""
    from commander_builder.forge_batch import _PROFILE_LOCK_NAME

    mt, user, deck_dir, profiles, calls = _refs_world(
        tmp_path, monkeypatch, n_refs, n_profiles)
    for p in profiles[:busy]:
        (p / _PROFILE_LOCK_NAME).write_text("pid=999999\n", encoding="utf-8")
    mt.run_meta_test(user_deck=user, bracket=3, workers=0,
                     out_dir=tmp_path / "_meta", deck_dir=deck_dir)
    assert len(calls) == n_refs
    assert all("runner" not in c["kwargs"] for c in calls)
    # Nothing of ours is left behind; the other run's locks are untouched.
    assert [(p / _PROFILE_LOCK_NAME).exists() for p in profiles] == (
        [True] * busy + [False] * (n_profiles - busy))


def test_meta_test_cli_compares_references_over_free_profiles_by_default(monkeypatch):
    from commander_builder import meta_test as mt

    seen = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        raise SystemExit(0)

    monkeypatch.setattr(mt, "run_meta_test", fake_run)
    with pytest.raises(SystemExit):
        mt.main(["--user", "x.dck", "--bracket", "3"])
    assert seen["workers"] == 0
    seen.clear()
    with pytest.raises(SystemExit):
        mt.main(["--user", "x.dck", "--bracket", "3", "--workers", "1"])
    assert seen["workers"] == 1


@pytest.fixture(autouse=True)
def _no_jar_override(monkeypatch):
    """The pooled paths treat a jar override specially; a developer's own
    COMMANDER_BUILDER_FORGE_JAR must not steer these tests."""
    monkeypatch.delenv("COMMANDER_BUILDER_FORGE_JAR", raising=False)
