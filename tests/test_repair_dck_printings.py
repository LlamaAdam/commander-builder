"""scripts/repair_dck_printings.py and the importer's finish-marker fix.

The card lines below are copied from the owner's
``commander-oracle-refresh --from-bulk --all`` output of 2026-12-22,
which listed them as "not in bulk data" because the saved .dck kept
Moxfield's printing tail in the card name.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from commander_builder.import_formats import (
    arena_to_dck,
    detect_paste_format,
    strip_printing_tail,
)
from commander_builder.web.deck_text_ops import _normalize_pasted_deck

REPO = Path(__file__).resolve().parents[1]


def _script():
    spec = importlib.util.spec_from_file_location(
        "repair_dck_printings", REPO / "scripts" / "repair_dck_printings.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REAL_LINES = {
    "1 Sol Ring (SOC) 427 *F*": "1 Sol Ring",
    "1 Bloom Tender (2X2) 458 *E*": "1 Bloom Tender",
    "1 Klauth, Unrivaled Ancient (PLST) AFC-50": "1 Klauth, Unrivaled Ancient",
    "1 Chronicle of Victory (PECL) 253p *F*": "1 Chronicle of Victory",
    "1 Summon: Bahamut (FIN) 1": "1 Summon: Bahamut",
    "1 Forest (TDM) 276 *F*": "1 Forest",
}


def test_strip_printing_tail_on_real_lines():
    for old, new in REAL_LINES.items():
        assert strip_printing_tail(old) == new
    for keep in ("1 Sol Ring", "4 Forest", "1 Sol Ring|C21|263", "1 ________ Goblin"):
        assert strip_printing_tail(keep) == keep


def test_arena_paste_with_foil_markers_keeps_clean_names():
    text = "\n".join(list(REAL_LINES)[:3])
    assert detect_paste_format(text) == "arena"
    assert arena_to_dck(text) == "[Main]\n1 Sol Ring\n1 Bloom Tender\n1 Klauth, Unrivaled Ancient\n"


def test_plain_paste_with_a_few_tails_strips_them():
    text = "1 Sol Ring (SOC) 427 *F*\n1 Arcane Signet\n1 Command Tower\n1 Cultivate"
    assert _normalize_pasted_deck(text) == (
        "[Main]\n1 Sol Ring\n1 Arcane Signet\n1 Command Tower\n1 Cultivate\n")


def test_repair_text_rewrites_and_merges_card_lines_only():
    mod = _script()
    deck = ("[metadata]\nName=Dragons (SOC) 1\n[Commander]\n1 The Ur-Dragon\n[Main]\n"
            "1 Sol Ring (SOC) 427 *F*\n10 Forest\n1 Forest (TDM) 276 *F*\n"
            "1 Forest (TDM) 291\n1 Arcane Signet|PIP|356\n")
    new, changes = mod.repair_text(deck)
    assert len(changes) == 3
    assert new == ("[metadata]\nName=Dragons (SOC) 1\n[Commander]\n1 The Ur-Dragon\n[Main]\n"
                   "1 Sol Ring\n12 Forest\n1 Arcane Signet|PIP|356\n")
    assert mod.repair_text(new)[1] == []


def test_repair_script_dry_run_then_apply(tmp_path, capsys):
    mod = _script()
    d = tmp_path / "decks"
    d.mkdir()
    deck = d / "[USER] Dragons [B3].dck"
    original = "[Main]\n1 Sol Ring (SOC) 427 *F*\n"
    deck.write_text(original, encoding="utf-8")
    assert mod.main(["--deck-dir", str(d)]) == 0
    assert deck.read_text(encoding="utf-8") == original
    assert "would repair 1 line(s) in 1 deck(s)" in capsys.readouterr().out
    assert mod.main(["--deck-dir", str(d), "--apply"]) == 0
    assert deck.read_text(encoding="utf-8") == "[Main]\n1 Sol Ring\n"
    assert (d / "[USER] Dragons [B3].dck.bak").read_text(encoding="utf-8") == original
