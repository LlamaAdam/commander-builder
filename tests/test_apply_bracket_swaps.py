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
    lists = sorted((REPO / "scripts").glob("bracket_downswaps_*.csv"))
    assert [p.name for p in lists] == ["bracket_downswaps_2026-12-22.csv",
                                       "bracket_downswaps_2026-12-27.csv",
                                       "bracket_downswaps_2026-12-28.csv"]
    for path, decks, rows in zip(lists, (8, 7, 9), (11, 10, 115)):
        swaps = mod.read_swaps(path)
        outs = {o for pairs in swaps.values() for o, _ in pairs}
        assert "Sol Ring" not in outs, path.name
        assert len(swaps) == decks and sum(map(len, swaps.values())) == rows, path.name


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


def test_owner_rules_refuse_sol_ring_for_a_spell_and_allow_a_rock_for_a_rock():
    """Real deck (Atraxa, Archidekt corpus) and captured oracle data: the
    swap that started this (cut Sol Ring for a non-ramp card in a 4-colour
    deck) is named as an owner-rule break; Mind Stone for Sol Ring is not."""
    import json
    mod = _script()
    fix = REPO / "tests" / "fixtures"
    cards = json.loads((fix / "oracle_swap_process_2026-12-25.json").read_text("utf-8"))["cards"]
    e = json.loads((fix / "win_routes_corpus.json").read_text("utf-8"))["decks"]["arch:3949764"]
    text = ("[Commander]\n" + "".join(f"1 {c}\n" for c in e["commanders"]) + "[Main]\n"
            + "".join(f"1 {c}\n" for c in e["cards"]))

    def lookup(name):
        return cards.get(name) or next(
            (c for n, c in cards.items() if n.split(" // ")[0] == name), None)

    broken, _ = mod.owner_rule_findings(text, [("Sol Ring", "Rhystic Study")], 5, card_lookup=lookup)
    assert any(b.startswith("fixing_rock:") for b in broken), broken
    broken, _ = mod.owner_rule_findings(text, [("Sol Ring", "Mind Stone")], 5, card_lookup=lookup)
    assert not any(b.startswith("fixing_rock:") for b in broken), broken


# --- third list (2026-12-28): Bracket 4 decks brought inside Bracket 4,
# Dog Moves brought to Bracket 2 --------------------------------------------

THIRD = REPO / "scripts" / "bracket_downswaps_2026-12-28.csv"


def _third_cards():
    import json
    return json.loads((REPO / "tests/fixtures/oracle_third_list_2026-12-28.json")
                      .read_text(encoding="utf-8"))["cards"]


def test_third_list_replacements_are_legal_in_colour_and_no_game_changer():
    """Real rows (capture lane, 55 of 55 found). The owner's decks are not
    in the repo; this says only that each card coming in is Commander-legal,
    not a Game Changer, not banned, and inside the commander's colours."""
    import csv
    from commander_builder import ban_list, game_changers as gc
    cards = _third_cards()
    _as_of, banned = ban_list.load_bundled()
    banned = {b.lower() for b in banned}
    bundled = {g.lower() for g in gc._FALLBACK}
    identity = {
        "Green Gobby": set(cards["Norman Osborn // Green Goblin"]["color_identity"]),
        "Black Mage Blitz": set(cards["Vivi Ornitier"]["color_identity"]),
        "Wyrm Sovereign": set(cards["The Ur-Dragon"]["color_identity"]),
        "Goblin": set(cards["Krenko, Mob Boss"]["color_identity"]),
        "Dog Moves": (set(cards["Pako, Arcane Retriever"]["color_identity"])
                      | set(cards["Haldan, Avid Arcanist"]["color_identity"])),
    }
    assert identity["Green Gobby"] == set("UBR") and identity["Dog Moves"] == set("URG")
    rows = list(csv.DictReader(THIRD.open(encoding="utf-8")))
    assert len(rows) == 115
    for row in rows:
        card = cards[row["card_in"]]
        key = next(k for k in identity if k in row["deck"])
        assert card["legal_commander"] == "legal", row
        assert card["game_changer"] is False and row["card_in"].lower() not in bundled, row
        assert row["card_in"].lower() not in banned, row
        assert set(card["color_identity"]) <= identity[key], row
        assert row["card_out"] != "Sol Ring" and row["card_in"] != "Sol Ring", row


def test_target_bracket_column_retags_the_written_deck(tmp_path, capsys):
    """Dog Moves is tagged B4 and wanted at B2: the swaps are judged against
    the target and --apply writes the retagged file, old file kept as .bak."""
    mod = _script()
    assert mod.read_targets(THIRD) == {"[USER] Dog Moves [B4].dck": 2,
                                       "[USER] Dog Moves v2 [B4].dck": 2}
    assert (mod.retagged_name("[USER] Dog Moves v2 [B4].dck", 2)
            == "[USER] Dog Moves v2 [B2].dck")
    deck = tmp_path / "[USER] T [B4].dck"
    deck.write_text("[metadata]\nName=T\n[Commander]\n1 Krenko, Mob Boss\n[Main]\n"
                    "1 Blood Moon\n98 Mountain\n", encoding="utf-8")
    listing = tmp_path / "s.csv"
    listing.write_text("deck,card_out,card_in,confidence,why,target_bracket\n"
                       "[USER] T [B4].dck,Blood Moon,Goblin Bushwhacker,High,test,2\n",
                       encoding="utf-8")
    assert mod.main([str(listing), "--deck-dir", str(tmp_path)]) == 0
    assert deck.exists() and "written as [USER] T [B2].dck" in capsys.readouterr().out
    assert mod.main([str(listing), "--deck-dir", str(tmp_path), "--apply"]) == 0
    new = tmp_path / "[USER] T [B2].dck"
    assert new.exists() and not deck.exists()
    assert (tmp_path / "[USER] T [B4].dck.bak").exists()
    assert "Goblin Bushwhacker" in new.read_text(encoding="utf-8")
