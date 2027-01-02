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


# -- 2027-01-01: backups are never overwritten; double-faced names ----------

FIX = Path(__file__).parent / "fixtures"
GOBBY = FIX / "green_gobby_b4_2026-12-28.dck"


def _lookup():
    from commander_builder.oracle_file import lookup_from_files
    return lookup_from_files([FIX / "oracle_forge_names_2026-12-28.json"])


def _gobby_with_moxfield_tails() -> str:
    """The owner's real list with every ``|SET|NUM`` tail rewritten the way
    Moxfield's text export writes it (``(SET) NUM``): the shape this script
    repairs."""
    import re
    text = GOBBY.read_bytes().decode("utf-8").replace("\r\n", "\n")
    return re.sub(r"^(\d+ [^|\n]+)\|([^|\n]+)\|([^|\n]+)$", r"\1 (\2) \3",
                  text, flags=re.MULTILINE)


def test_double_faced_card_is_written_as_its_front_face():
    mod = _script()
    deck = _gobby_with_moxfield_tails()
    assert "1 Birgi, God of Storytelling // Harnfel, Horn of Bounty (KHM) 123" in deck
    unresolved: list = []
    new, changes = mod.repair_text(deck, _lookup(), unresolved)
    assert ("1 Birgi, God of Storytelling // Harnfel, Horn of Bounty (KHM) 123",
            "1 Birgi, God of Storytelling") in changes
    assert "1 Norman Osborn\n" in new and " // " not in new
    assert unresolved == []
    assert "(" not in new.split("[Main]")[1]          # every tail is gone


def test_split_card_keeps_both_halves_and_unknown_layout_is_reported():
    mod = _script()
    lookup = _lookup()
    cards = [c for c in ("Fire // Ice", "Wear // Tear", "Commit // Memory")
             if (lookup(c) or {}).get("layout") == "split"]
    if not cards:
        import pytest
        pytest.skip("the card-data fixture holds no split card")
    name = cards[0]
    new, changes = mod.repair_text(f"[Main]\n1 {name} (MH2) 290\n", lookup)
    assert new == f"[Main]\n1 {name}\n" and len(changes) == 1
    # a name the card data does not know stays as written and is listed
    unresolved: list = []
    new, _ = mod.repair_text("[Main]\n1 Not A Card // Nor This (XXX) 1\n",
                             lambda _name: None, unresolved)
    assert new == "[Main]\n1 Not A Card // Nor This\n"
    assert unresolved == ["Not A Card // Nor This"]


def test_apply_never_overwrites_an_existing_backup(tmp_path, capsys):
    mod = _script()
    d = tmp_path / "decks"
    d.mkdir()
    deck = d / "[USER] Green Gobby [B4].dck"
    current = _gobby_with_moxfield_tails()
    deck.write_text(current, encoding="utf-8", newline="")
    pristine = GOBBY.read_bytes()                       # an earlier repair's backup
    bak = d / (deck.name + ".bak")
    bak.write_bytes(pristine)
    assert mod.main(["--deck-dir", str(d), "--apply"], lookup=_lookup()) == 0
    assert bak.read_bytes() == pristine
    others = sorted(p.name for p in d.iterdir() if p.name not in (deck.name, bak.name))
    assert len(others) == 1 and others[0].startswith(deck.name + ".bak.")
    assert (d / others[0]).read_text(encoding="utf-8") == current
    assert f"backup: {others[0]}" in capsys.readouterr().out
    assert " // " not in deck.read_text(encoding="utf-8")
