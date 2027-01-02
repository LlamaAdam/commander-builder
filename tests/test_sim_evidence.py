"""Weak-evidence caution for combo / control decks and cards.

Decks: the 58 real primer lists in ``win_routes_corpus.json`` with their
real oracle text (``win_routes_oracle.json.gz``), and the owner's two Miku
lists in ``sims/miku/`` with ``oracle_miku_lists_2026-12-20.json``. No card
data is written by hand; "swaps" are made by dropping a real card from a
real list.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from commander_builder import combo_detection, compare_versions, sim_evidence
from commander_builder._proposer_sim import _ab_to_iteration_fields
from commander_builder.forge_batch import ABResult

FIXTURES = Path(__file__).parent / "fixtures"
REPO = Path(__file__).resolve().parents[1]
CORPUS = json.loads((FIXTURES / "win_routes_corpus.json").read_text(encoding="utf-8"))["decks"]
with gzip.open(FIXTURES / "win_routes_oracle.json.gz", "rt", encoding="utf-8") as fh:
    _ORACLE = {k.lower(): v for k, v in json.load(fh)["cards"].items()}
_MIKU = {k.lower(): v for k, v in json.loads(
    (FIXTURES / "oracle_miku_lists_2026-12-20.json").read_text(encoding="utf-8"))["cards"].items()}
for _name, _card in list(_MIKU.items()):
    _MIKU.setdefault(_name.split(" // ")[0], _card)

SHIPPED_COMBOS = REPO / "src" / "commander_builder" / "data" / "combos_top1500.json"


@pytest.fixture(autouse=True)
def _shipped_combos(monkeypatch):
    """Use the committed Commander Spellbook list (conftest pins the
    20-entry fallback for the rest of the suite)."""
    monkeypatch.setattr(combo_detection, "SHIPPED_COMBO_PATH", SHIPPED_COMBOS)


GOBLINS = "arch:60036"      # Krenko: primary win route is combo
YURIKO = "arch:639285"      # counterspells + wipes: control
LATHRIL = "arch:1173110"    # elf tribal: neither
STORM = "mox:79hYZQUBdUaA9xD8zLX4vQ"  # cEDH storm with lock pieces


def lookup(name):
    return _ORACLE.get(name.lower()) or _ORACLE.get(name.split(" // ")[0].lower())


def miku_lookup(name):
    return _MIKU.get(name.lower())


def deck(key, drop=()):
    d = CORPUS[key]
    assert all(c in d["cards"] for c in drop)
    return ("[Commander]\n" + "".join(f"1 {c}\n" for c in d["commanders"])
            + "[Main]\n" + "".join(f"1 {c}\n" for c in d["cards"] if c not in drop))


def test_combo_deck_fires_the_caution():
    out = sim_evidence.weak_evidence(deck(GOBLINS), lookup=lookup)
    assert out["weak_evidence"] is True and out["checked"] is True
    assert out["reasons"] == ["deck_combo"]
    assert out["deck_flavours"] == {"old": ["combo"]}
    assert out["text"].startswith("CAUTION, weak evidence: this deck reads as combo.")
    assert "Pretty bad for most combo decks" in out["text"]
    assert "do not read it as proof on its own" in out["text"]


def test_control_deck_fires_the_caution():
    out = sim_evidence.weak_evidence(deck(YURIKO), lookup=lookup)
    assert out["reasons"] == ["deck_control"]
    assert "this deck reads as control" in out["text"]


def test_a_deck_can_be_both_combo_and_lock_piece_control():
    out = sim_evidence.weak_evidence(deck(STORM), lookup=lookup)
    assert out["deck_flavours"] == {"old": ["combo", "stax"]}
    assert out["reasons"] == ["deck_combo", "deck_stax"]
    assert "combo / lock-piece (stax) control" in out["text"]


def test_aggro_deck_gets_no_caution():
    out = sim_evidence.weak_evidence(deck(LATHRIL), deck(LATHRIL), lookup=lookup)
    assert out["weak_evidence"] is False and out["checked"] is True
    assert out["reasons"] == [] and out["flagged_cards"] == [] and out["text"] is None
    assert sim_evidence.caution_lines(out) == []


def test_swapping_a_combo_piece_is_flagged():
    out = sim_evidence.weak_evidence(
        deck(GOBLINS), deck(GOBLINS, drop=("Kiki-Jiki, Mirror Breaker",)), lookup=lookup)
    assert out["reasons"] == ["deck_combo", "card_combo_piece"]
    (flag,) = out["flagged_cards"]
    assert flag["card"] == "Kiki-Jiki, Mirror Breaker" and flag["change"] == "removed"
    assert flag["why"] == "combo_piece" and "Infinite" in flag["detail"]
    assert "the swap touches combo piece(s): Kiki-Jiki, Mirror Breaker" in out["text"]


def test_swapping_a_board_wipe_is_flagged_even_in_an_aggro_deck():
    # Golgari Charm ("All creatures get -1/-1 until end of turn") is in
    # interaction's board_wipe row; the deck itself is neither flavour.
    out = sim_evidence.weak_evidence(
        deck(LATHRIL, drop=("Golgari Charm",)), deck(LATHRIL), lookup=lookup)
    assert out["deck_flavours"] == {"old": [], "new": []}
    assert out["reasons"] == ["card_control"]
    (flag,) = out["flagged_cards"]
    assert (flag["card"], flag["change"], flag["why"]) == ("Golgari Charm", "added", "control_card")
    assert "board_wipe" in flag["detail"]
    assert "counterspell / board-wipe card(s): Golgari Charm" in out["text"]


def test_the_miku_lists_get_no_caution():
    old = (REPO / "sims" / "miku" / "[USER] Miku Current [B3].dck").read_text(encoding="utf-8")
    new = (REPO / "sims" / "miku" / "[USER] Miku Batch1 [B3].dck").read_text(encoding="utf-8")
    out = sim_evidence.weak_evidence(old, new, lookup=miku_lookup)
    assert out["checked"] is True
    assert out["weak_evidence"] is False and out["flagged_cards"] == []


def test_unreadable_card_text_is_reported_as_not_checked():
    out = sim_evidence.weak_evidence(deck(YURIKO), lookup=lambda name: None)
    assert out["weak_evidence"] is False and out["checked"] is False
    assert sim_evidence.caution_lines(out) == [
        "(combo/control caution not checked: card text for this deck is not "
        "in the local cache)"]


def test_the_rule_is_stated_in_the_result():
    out = sim_evidence.weak_evidence(deck(LATHRIL), lookup=lookup)
    assert out["rule"] == sim_evidence.RULE_TEXT
    assert "Advisory only; changes no win/loss maths." in out["rule"]


def test_caution_never_changes_the_recorded_maths(tmp_path, monkeypatch):
    old, new = tmp_path / "old.dck", tmp_path / "new.dck"
    old.write_text(deck(GOBLINS), encoding="utf-8")
    new.write_text(deck(GOBLINS, drop=("Kiki-Jiki, Mirror Breaker",)), encoding="utf-8")
    monkeypatch.setattr(sim_evidence, "_default_lookup", lookup)
    res = ABResult(status="done", games=60, wins_a=6, wins_b=24)
    plain = _ab_to_iteration_fields(res)
    with_caution = _ab_to_iteration_fields(res, old_deck=old, new_deck=new)
    caution = with_caution["sim_report"].pop("evidence_caution")
    assert caution["weak_evidence"] is True
    assert caution["reasons"] == ["deck_combo", "card_combo_piece"]
    assert with_caution == plain  # margin, win rates, sim_report: identical
    assert "evidence_caution" not in plain["sim_report"]


def test_missing_deck_file_omits_the_field(tmp_path):
    assert sim_evidence.weak_evidence_for_paths(tmp_path / "nope.dck") is None
    fields = _ab_to_iteration_fields(ABResult(status="done", games=4, wins_a=1, wins_b=2),
                                     old_deck=tmp_path / "nope.dck")
    assert "evidence_caution" not in fields["sim_report"]


def test_compare_summary_prints_the_caution():
    report = compare_versions.ComparisonReport(
        old_deck="old.dck", new_deck="new.dck", bracket=3,
        timestamp="2026-12-26T00:00:00Z", mode="pod", games_per_pod=5)
    assert "CAUTION" not in compare_versions._format_summary(report)
    report.evidence_caution = sim_evidence.weak_evidence(deck(YURIKO), lookup=lookup)
    text = compare_versions._format_summary(report)
    assert "CAUTION, weak evidence: this deck reads as control." in text
    assert report.to_dict()["evidence_caution"]["reasons"] == ["deck_control"]
