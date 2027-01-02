"""A basic land is never written in place of a card that is not a land.

WHY THESE TESTS (2026-12-28). Five of the owner's `` v2`` deck files were
filled with basics. Where they came from:

* ``scripts/experiments/detune_deck.py`` takes a deck's 12 strongest
  cards out (Game Changers first) and raises the basic lines that are
  already there by 12, one line after the other, or writes ``12 Wastes``
  when the deck has no basics. That is the shape of the files that were
  found: Hakbal v2 lost every Game Changer and has 6 more Forest and 6
  more Island on its two printed basic lines; two other files hold
  12 Wastes. Its output carried no mark and could be written under any
  name, a `` v2`` name included.
* The deck writer itself had one way left to do the same thing: a swap
  that names a basic as the card coming in for a spell going out was
  applied as an ordinary swap (basics are exempt from the singleton
  check), so nothing was counted as padding.

Inputs, all real: the Hakbal list and its card rows
(``fixtures/hakbal_original_2026-12-27.dck``,
``fixtures/oracle_hakbal_pair_2026-12-27.json``).
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from commander_builder import basic_padding as bp
from commander_builder import build_shape as bs
from commander_builder.dck_utils import count_main_cards, main_card_quantities
from commander_builder.proposer import Proposal, apply_proposal_to_deck
from commander_builder.web.deck_text_ops import _apply_swaps_to_dck

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
CARDS = json.loads(
    (FIXTURES / "oracle_hakbal_pair_2026-12-27.json").read_text("utf-8"))["cards"]
ORIGINAL_TEXT = (FIXTURES / "hakbal_original_2026-12-27.dck").read_text("utf-8")
ORIGINAL = "[USER] Hakbal of the Surging Soul [B3].dck"
look = bs._with_basics(lambda name: CARDS.get(name.split(" // ")[0]))


def _is_land(name):
    card = look(name)
    if not card:
        return None
    return "land" in card["type_line"].split("//")[0].lower()


@pytest.fixture(autouse=True)
def real_rows_only(monkeypatch):
    """Card lookups answer from the fixture rows and nothing else."""
    import commander_builder.scryfall_client as sc
    monkeypatch.setattr(sc, "lookup_card", lambda name, *a, **k: look(name))
    monkeypatch.delenv(bp.ALLOW_ENV, raising=False)


@pytest.fixture
def source(tmp_path) -> Path:
    path = tmp_path / ORIGINAL
    path.write_text(ORIGINAL_TEXT, encoding="utf-8")
    return path


def _basics(text: str) -> dict:
    q = main_card_quantities(text)
    return {b: q.get(b, 0) for b in ("Forest", "Island")}


def _rec(card, action):
    from commander_builder._advisor_models import SwapRecommendation
    return SwapRecommendation(card=card, action=action, reason="t")


# --------------------------------------------------------------------------- #
# The shared swap applier
# --------------------------------------------------------------------------- #
def test_the_fixture_rows_say_what_the_tests_assume():
    assert _is_land("Mana Leak") is False
    assert _is_land("City of Brass") is True
    assert _is_land("Island") is True
    assert _basics(ORIGINAL_TEXT) == {"Forest": 9, "Island": 9}


def test_a_basic_for_a_spell_is_dropped_as_a_pair():
    report: dict = {}
    text, added, removed, kept = _apply_swaps_to_dck(
        ORIGINAL_TEXT, [_rec("Island", "add"), _rec("Mana Leak", "cut")],
        drop_report=report, is_land=_is_land)
    assert (added, removed) == ([], [])
    assert _basics(text) == {"Forest": 9, "Island": 9}
    assert "1 Mana Leak|2X2|58" in text
    assert kept == 99 == count_main_cards(text)
    assert report["dropped_basic_for_spell"] == [{"cut": "Mana Leak", "add": "Island"}]
    assert report["basic_for_unknown_cut"] == []


def test_a_basic_for_a_land_is_still_a_swap():
    report: dict = {}
    text, added, removed, _kept = _apply_swaps_to_dck(
        ORIGINAL_TEXT, [_rec("Forest", "add"), _rec("City of Brass", "cut")],
        drop_report=report, is_land=_is_land)
    assert (added, removed) == (["Forest"], ["City of Brass"])
    assert _basics(text) == {"Forest": 10, "Island": 9}
    assert report["dropped_basic_for_spell"] == []


def test_a_basic_for_a_basic_is_still_a_swap():
    text, added, removed, _kept = _apply_swaps_to_dck(
        ORIGINAL_TEXT, [_rec("Forest", "add"), _rec("Island", "cut")],
        is_land=_is_land)
    assert (added, removed) == (["Forest"], ["Island"])
    assert _basics(text) == {"Forest": 10, "Island": 8}


def test_a_cut_that_cannot_be_read_is_applied_and_named():
    report: dict = {}
    _text, added, _removed, _kept = _apply_swaps_to_dck(
        ORIGINAL_TEXT, [_rec("Island", "add"), _rec("Mana Leak", "cut")],
        drop_report=report, is_land=lambda name: None)
    assert added == ["Island"]
    assert report["basic_for_unknown_cut"] == [{"cut": "Mana Leak", "add": "Island"}]


def test_without_a_land_test_the_applier_is_unchanged():
    _text, added, _removed, _kept = _apply_swaps_to_dck(
        ORIGINAL_TEXT, [_rec("Island", "add"), _rec("Mana Leak", "cut")])
    assert added == ["Island"]


# --------------------------------------------------------------------------- #
# The deck writer
# --------------------------------------------------------------------------- #
def test_the_writer_refuses_a_basic_for_a_spell_and_keeps_the_real_swap(source):
    proposal = Proposal(adds=["Beast Within", "Island"],
                        cuts=["Mist Dancer", "Mana Leak"],
                        rationale="t", source="manual")
    out = apply_proposal_to_deck(source, proposal)
    text = out.read_text("utf-8")
    assert proposal.applied_adds == ["Beast Within"]
    assert proposal.applied_cuts == ["Mist Dancer"]
    assert proposal.dropped_basic_for_spell == [{"cut": "Mana Leak", "add": "Island"}]
    assert _basics(text) == {"Forest": 9, "Island": 9}
    assert "1 Mana Leak|2X2|58" in text
    assert count_main_cards(text) == 99
    assert proposal.padded_count == 0 and bp.read_record(text) is None


def test_twelve_basics_for_twelve_spells_changes_nothing(source):
    """The shape of the padded v2 files, asked for as swaps."""
    cuts = ["Mana Leak", "Aetherize", "Rapid Hybridization", "Merfolk Sovereign",
            "Kopala, Warden of Waves", "Realmwalker", "Adrix and Nev, Twincasters",
            "Court of Garenbrig", "Deeproot Pilgrimage", "Deepfathom Echo",
            "Deeproot Historian", "Mist Dancer"]
    proposal = Proposal(adds=["Forest", "Island"] * 6, cuts=cuts,
                        rationale="t", source="manual")
    out = apply_proposal_to_deck(source, proposal, dry_run=True)
    # Nothing applied: no new version is named at all (2026-12-31); the
    # source path comes back and the proposal says nothing was written.
    assert out == source and proposal.nothing_written
    assert [p.name for p in source.parent.glob("*.dck")] == [source.name]
    assert proposal.applied_adds == [] and proposal.applied_cuts == []
    refused = ({p["cut"] for p in proposal.dropped_basic_for_spell}
               | {d["cut"] for d in proposal.dropped_for_user_guard})
    assert refused == set(cuts)


def test_the_writer_still_swaps_a_land_for_a_basic(source):
    proposal = Proposal(adds=["Forest"], cuts=["City of Brass"],
                        rationale="t", source="manual")
    out = apply_proposal_to_deck(source, proposal)
    assert proposal.applied_adds == ["Forest"]
    assert proposal.dropped_basic_for_spell == []
    assert _basics(out.read_text("utf-8")) == {"Forest": 10, "Island": 9}


# --------------------------------------------------------------------------- #
# The detuner
# --------------------------------------------------------------------------- #
def _detuner(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "detune_deck", REPO / "scripts" / "experiments" / "detune_deck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from commander_builder import game_changers
    monkeypatch.setattr(mod, "load_game_changers",
                        lambda: set(game_changers._FALLBACK))
    return mod


def test_a_detuned_list_says_so_in_its_own_text(monkeypatch):
    mod = _detuner(monkeypatch)
    text, removed, added = mod.detune(ORIGINAL_TEXT, n=12, seed=1)
    assert added == 12 and len(removed) == 12
    assert {"Rhystic Study", "Force of Will", "Fierce Guardianship"} <= set(removed)
    assert _basics(text) == {"Forest": 15, "Island": 15}
    assert count_main_cards(text) == 99
    record = bp.read_record(text)
    assert (record["count"], record["breakdown"]) == (12, {"Forest": 6, "Island": 6})
    assert bp.check(text, look)["flagged"]


def test_the_detuner_writes_only_under_a_detune_name(monkeypatch, tmp_path, capsys):
    mod = _detuner(monkeypatch)
    src = tmp_path / ORIGINAL
    src.write_text(ORIGINAL_TEXT, encoding="utf-8")
    as_version = tmp_path / "[USER] Hakbal of the Surging Soul v2 [B3].dck"
    assert mod.main([str(src), "--out", str(as_version)]) == 2
    assert not as_version.exists()
    assert "-detune" in capsys.readouterr().err

    good = tmp_path / "[USER] Hakbal of the Surging Soul-detune [B3].dck"
    assert mod.main([str(src), "--out", str(good)]) == 0
    assert bp.read_record(good.read_text("utf-8"))["count"] == 12
    # An existing file is never replaced.
    assert mod.main([str(src), "--out", str(good)]) == 2


# --------------------------------------------------------------------------- #
# The swap list script
# --------------------------------------------------------------------------- #
def _swap_script():
    spec = importlib.util.spec_from_file_location(
        "apply_bracket_swaps", REPO / "scripts" / "apply_bracket_swaps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_swap_list_row_that_brings_a_basic_in_for_a_spell_is_refused(tmp_path, capsys):
    mod = _swap_script()
    refusals, notes = mod.incoming_findings(
        ORIGINAL_TEXT, [("Mana Leak", "Island")], card_lookup=look)
    assert refusals == [
        "Island is a basic land and Mana Leak is not a land: the swap would "
        "fill the deck with basics"]
    assert not any("replaces a land" in n for n in notes)

    (tmp_path / ORIGINAL).write_text(ORIGINAL_TEXT, encoding="utf-8")
    listing = tmp_path / "swaps.csv"
    listing.write_text(f"deck,card_out,card_in\n{ORIGINAL},Mana Leak,Island\n",
                       encoding="utf-8")
    assert mod.main([str(listing), "--deck-dir", str(tmp_path), "--apply"],
                    card_lookup=look) == 0
    out = capsys.readouterr().out
    assert "REFUSED: Island is a basic land and Mana Leak is not a land" in out
    assert "deck left unchanged" in out
    assert (tmp_path / ORIGINAL).read_text("utf-8") == ORIGINAL_TEXT


def test_a_swap_list_row_that_trades_a_land_for_a_basic_is_not_refused():
    mod = _swap_script()
    refusals, notes = mod.incoming_findings(
        ORIGINAL_TEXT, [("City of Brass", "Forest")], card_lookup=look)
    assert refusals == []
    assert not any("replaces a land" in n for n in notes)


def test_a_swap_list_row_whose_outgoing_card_cannot_be_read_is_named():
    mod = _swap_script()
    known = lambda name: None if name == "Mana Leak" else look(name)  # noqa: E731
    refusals, notes = mod.incoming_findings(
        ORIGINAL_TEXT, [("Mana Leak", "Island")], card_lookup=known)
    assert refusals == []
    assert ("Mana Leak could not be resolved from the local card cache, "
            "so it was not checked that Island replaces a land") in notes
