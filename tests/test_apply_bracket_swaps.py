"""scripts/apply_bracket_swaps.py: swaps applied with refusals, re-audited before writing."""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _script():
    spec = importlib.util.spec_from_file_location(
        "apply_bracket_swaps", REPO / "scripts" / "apply_bracket_swaps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DECK = ("[metadata]\nName=Test\n[Commander]\n1 Giada, Font of Hope\n[Main]\n"
        "1 Mox Amber\n1 Sol Ring|C21|263\n10 Plains\n")


def test_apply_to_text_swaps_one_line_each():
    mod = _script()
    new, problems = mod.apply_to_text(DECK, [("Mox Amber", "Mind Stone")])
    assert problems == []
    assert new == DECK.replace("1 Mox Amber\n", "1 Mind Stone\n")


def test_refuses_missing_out_and_duplicate_in():
    mod = _script()
    _, problems = mod.apply_to_text(DECK, [("Mana Drain", "Counterspell")])
    assert problems == ["Mana Drain is not in the deck"]
    _, problems = mod.apply_to_text(DECK, [("Mox Amber", "Sol Ring")])
    assert problems == ["Sol Ring is already in the deck"]


def test_shipped_swap_list_never_cuts_sol_ring():
    mod = _script()
    swaps = mod.read_swaps(REPO / "scripts" / "bracket_downswaps_2026-12-22.csv")
    outs = {o for pairs in swaps.values() for o, _ in pairs}
    assert "Sol Ring" not in outs and len(swaps) == 8


def test_dry_run_then_apply(tmp_path, capsys):
    mod = _script()
    d = tmp_path / "decks"
    d.mkdir()
    deck = d / "[USER] Test [B3].dck"
    deck.write_text(DECK, encoding="utf-8")
    swaps = tmp_path / "s.csv"
    swaps.write_text("deck,card_out,card_in\n[USER] Test [B3].dck,Mox Amber,Mind Stone\n"
                     "[USER] Missing [B3].dck,Mox Amber,Mind Stone\n", encoding="utf-8")
    assert mod.main([str(swaps), "--deck-dir", str(d)]) == 0
    out = capsys.readouterr().out
    assert "after the swaps: fits B3" in out and "REFUSED: deck file not found" in out
    assert deck.read_text(encoding="utf-8") == DECK
    assert mod.main([str(swaps), "--deck-dir", str(d), "--apply"]) == 0
    assert "1 Mind Stone" in deck.read_text(encoding="utf-8")
    assert (d / "[USER] Test [B3].dck.bak").read_text(encoding="utf-8") == DECK


def test_basic_land_in_adds_to_the_existing_line():
    mod = _script()
    deck = "[Main]\n1 Gemstone Caverns\n12 Swamp\n1 Sol Ring\n"
    new, problems = mod.apply_to_text(deck, [("Gemstone Caverns", "Swamp")])
    assert problems == []
    assert new == "[Main]\n13 Swamp\n1 Sol Ring\n"
