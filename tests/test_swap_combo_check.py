"""Step 10 of the owner's swap process: piece count, outcome alone,
bracket verdict and label per combo, and its place in the bracket audit.

Decks are real Archidekt lists from ``win_routes_corpus.json``; combos
are the repo's Commander Spellbook capture (``data/combos_top1500.json``);
card text comes from capture-lane oracle fixtures.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from commander_builder import bracket_audit as ba, swap_process
from commander_builder.swap_combo_check import combo_report

pytestmark = pytest.mark.usefixtures("offline_scryfall", "offline_game_changers")

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures"
CORPUS = json.loads((FIX / "win_routes_corpus.json").read_text("utf-8"))["decks"]
ORACLE = json.loads(gzip.open(FIX / "win_routes_oracle.json.gz").read())["cards"]
ORACLE.update(json.loads((FIX / "oracle_swap_process_2026-12-25.json").read_text("utf-8"))["cards"])
COMBOS = json.loads((ROOT / "src" / "commander_builder" / "data" / "combos_top1500.json").read_text("utf-8"))["combos"]


def text(key):
    e = CORPUS[key]
    return ("[Commander]\n" + "".join(f"1 {c}\n" for c in e["commanders"]) + "[Main]\n"
            + "".join(f"1 {c}\n" for c in e["cards"]))


def rows(key):
    return {tuple(r["cards"]): r for r in combo_report(text(key), combos=COMBOS,
                                                         lookup=ORACLE.get)}


def test_gitrog_and_dakmor_is_the_owners_gray_area_case():
    """Szarel's list runs both cards in the 99, and Splendid Reclamation."""
    r = rows("arch:14397447")[("The Gitrog Monster", "Dakmor Salvage")]
    assert (r["piece_count"], r["outcome_alone"], r["verdict_label"]) == (2, "loop_no_win", "gray_area")
    assert r["bracket_floor"] == 4 and r["known_case"]
    assert r["becomes_win_with_in_deck"] == ["Splendid Reclamation"]
    assert r["line"] == (
        "The Gitrog Monster + Dakmor Salvage: 2 pieces, outcome alone loop_no_win, "
        "lowest bracket 4 (rules of 2026-12-14), label gray_area, flag for rule zero; "
        "becomes a win with Splendid Reclamation (in this deck)")


def test_commander_plus_one_card_is_common_reading():
    r = rows("arch:18520785")[("Heliod, Sun-Crowned", "Walking Ballista")]
    assert (r["piece_count"], r["outcome_alone"], r["verdict_label"]) == (2, "wins", "common_reading")
    assert r["commander_piece"]


def test_a_required_extra_piece_counts_and_makes_it_common_reading():
    r = rows("arch:1017047")[("Mikaeus, the Unhallowed", "Ashnod's Altar")]
    assert r["piece_count"] == 3 and r["verdict_label"] == "common_reading"


def test_three_card_combo_floor_is_flagged_as_heuristic():
    r = rows("arch:60036")[("Krenko, Mob Boss", "Skirk Prospector", "Goblin Warchief")]
    assert r["verdict_label"] == "official_text" and r["outcome_alone"] == "wins"
    assert "repo heuristic for 3+ card combos, not a WotC rule" in r["bracket_verdict"]


def test_lock_combo_reads_locks():
    r = rows("arch:60036")[("Krenko, Mob Boss", "Thornbite Staff", "Goblin Trashmaster")]
    assert r["outcome_alone"] == "locks"


def test_known_case_spellbook_does_not_list_becomes_a_row():
    """Homer, the Hermit + Hedge Shredder is not in the top-1,500 capture.
    No real Homer list is in the repo, so the deck here is just the two
    real cards of the owner's case."""
    deck = "[Commander]\n1 Homer, the Hermit\n[Main]\n1 Hedge Shredder\n"
    (r,) = combo_report(deck, combos=COMBOS, lookup=ORACLE.get)
    assert r["source"] == "known_case"
    assert (r["outcome_alone"], r["verdict_label"], r["bracket_floor"]) == ("wins", "common_reading", 4)


def test_every_line_follows_the_style_rule():
    for key in ("arch:14397447", "arch:60036", "arch:1017047"):
        for r in rows(key).values():
            assert swap_process.breaks_style(r["line"]) == []


# --- the audit ---------------------------------------------------------------

def test_audit_carries_step_10_and_the_rule_zero_flag(tmp_path, monkeypatch):
    monkeypatch.setattr("commander_builder.combo_detection.load_combos",
                        lambda force_fallback=False: COMBOS)
    path = tmp_path / "[USER] Szarel [B3].dck"
    path.write_text(text("arch:14397447"), encoding="utf-8")
    report = ba.audit_dir([tmp_path])
    (f,) = report["findings"]
    assert any(r["verdict_label"] == "gray_area" for r in f["combo_check"])
    assert f["rule_zero_flags"] and "flag for rule zero" in f["rule_zero_flags"][0]
    out = ba.format_text(report)
    assert ("Rule zero flags (swap process step 10: gray_area cases, and combos that "
            "need a third card and so set no two-card floor):") in out
    assert "step 10: The Gitrog Monster + Dakmor Salvage" in out


def test_audit_floors_a_known_case_combo_at_the_owners_bracket(tmp_path, monkeypatch):
    monkeypatch.setattr("commander_builder.combo_detection.load_combos",
                        lambda force_fallback=False: COMBOS)
    path = tmp_path / "[USER] Homer [B3].dck"
    path.write_text("[Commander]\n1 Homer, the Hermit\n[Main]\n1 Hedge Shredder\n",
                    encoding="utf-8")
    f = ba.audit_deck(path)
    assert f["contradicted"] and f["floor"] == 4
    assert f["reasons"] == [
        "known case (owner's swap_process.yaml): Homer, the Hermit + Hedge Shredder: "
        "2 pieces, outcome alone wins, lowest bracket 4 (rules of 2026-12-14), "
        "label common_reading"]
    assert ba.audit_deck(path, against=4)["contradicted"] is False
