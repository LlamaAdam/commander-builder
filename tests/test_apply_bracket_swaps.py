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


def _fixture_cards(*names):
    import json
    cards: dict = {}
    for name in names:
        cards.update(json.loads((REPO / "tests" / "fixtures" / name)
                                .read_text(encoding="utf-8"))["cards"])
    return cards


# Real card rows only (capture lane fixtures, plus two files copied from
# the local snapshot cache on 2026-12-28; see each file's _provenance).
CARDS = _fixture_cards(
    "oracle_swap_process_2026-12-25.json", "oracle_third_list_2026-12-28.json",
    "oracle_miku_lists_2026-12-20.json", "oracle_audit_run_2026-12-26.json",
    "oracle_banned_card_2026-12-28.json")


def card_lookup(name):
    return CARDS.get(name) or next(
        (c for n, c in CARDS.items() if n.split(" // ")[0] == name), None)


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
    assert mod.main([str(swaps), "--deck-dir", str(d)], card_lookup=card_lookup) == 0
    out = capsys.readouterr().out
    assert "after the swaps: fits B3" in out and "REFUSED: deck file not found" in out
    assert deck.read_text(encoding="utf-8") == DECK
    assert mod.main([str(swaps), "--deck-dir", str(d), "--apply"],
                    card_lookup=card_lookup) == 0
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
    assert mod.main([str(listing), "--deck-dir", str(tmp_path)],
                    card_lookup=card_lookup) == 0
    assert deck.exists() and "written as [USER] T [B2].dck" in capsys.readouterr().out
    assert mod.main([str(listing), "--deck-dir", str(tmp_path), "--apply"],
                    card_lookup=card_lookup) == 0
    new = tmp_path / "[USER] T [B2].dck"
    assert new.exists() and not deck.exists()
    assert (tmp_path / "[USER] T [B4].dck.bak").exists()
    assert "Goblin Bushwhacker" in new.read_text(encoding="utf-8")


# --- 2026-12-28: quantities, backups, protected cards, incoming checks, CSV ---

MIKU = (REPO / "tests" / "fixtures" / "miku_current_2026-12-19.dck").read_text(encoding="utf-8")


def _run(mod, tmp_path, rows, *extra, deck_text=MIKU, name="[USER] Miku [B3].dck",
         header="deck,card_out,card_in"):
    d = tmp_path / "decks"
    d.mkdir(exist_ok=True)
    deck = d / name
    if not deck.exists():
        deck.write_text(deck_text, encoding="utf-8")
    listing = tmp_path / "s.csv"
    listing.write_text(header + "\n" + "".join(f"{name},{r}\n" for r in rows),
                       encoding="utf-8")
    rc = mod.main([str(listing), "--deck-dir", str(d), *extra], card_lookup=card_lookup)
    return rc, deck


def test_cutting_one_copy_of_a_stack_lowers_the_quantity_by_one():
    """``36 Forest``: one Forest out is 35 Forest, not no Forest. The
    printing suffix stays and the new card gets its own line."""
    mod = _script()
    deck = "[Commander]\n1 Giada, Font of Hope\n[Main]\n36 Forest|ELD|266\n1 Sol Ring|C21|263\n"
    new, problems = mod.apply_to_text(deck, [("Forest", "Mind Stone")])
    assert problems == []
    assert new == ("[Commander]\n1 Giada, Font of Hope\n[Main]\n35 Forest|ELD|266\n"
                   "1 Mind Stone\n1 Sol Ring|C21|263\n")
    assert mod.card_total(new) == mod.card_total(deck) == 38
    # Two cuts from the same stack, and a basic coming in keeps its suffix.
    new, problems = mod.apply_to_text(
        "[Main]\n3 Forest|ELD|266\n2 Swamp|ELD|258\n",
        [("Forest", "Mind Stone"), ("Forest", "Swamp")])
    assert problems == []
    assert new == "[Main]\n1 Forest|ELD|266\n1 Mind Stone\n3 Swamp|ELD|258\n"
    # The last copy of a stack: the line goes, as before.
    new, _ = mod.apply_to_text("[Main]\n1 Forest\n2 Swamp\n", [("Forest", "Swamp")])
    assert new == "[Main]\n3 Swamp\n"
    # One card on two lines (two printings) can be cut twice; a sideboard
    # line is never touched.
    new, problems = mod.apply_to_text(
        "[Main]\n1 Forest|A|1\n1 Forest|B|2\n[Sideboard]\n1 Forest\n",
        [("Forest", "Mind Stone"), ("Forest", "Swamp")])
    assert problems == []
    assert new == "[Main]\n1 Mind Stone\n1 Swamp\n[Sideboard]\n1 Forest\n"


def test_apply_keeps_the_card_count_of_a_real_deck(tmp_path, capsys):
    mod = _script()
    plains = next(l for l in MIKU.splitlines() if l.split(" ", 1)[-1].split("|")[0] == "Plains")
    qty = int(plains.split()[0])
    assert qty > 1
    rc, deck = _run(mod, tmp_path, ["Plains,Forest"], "--apply")
    assert rc == 0
    after = deck.read_text(encoding="utf-8")
    assert mod.card_total(after) == mod.card_total(MIKU)
    assert plains.replace(str(qty), str(qty - 1), 1) in after.splitlines()


def test_a_backup_is_never_overwritten(tmp_path, capsys):
    """Two --apply runs: the first original stays in .bak; the second
    run's original goes to .bak.<UTC time>."""
    from datetime import datetime, timezone
    mod = _script()
    # The owner's rules refuse both swaps (engine piece, draw floor); the
    # override is given because the backups are what is under test.
    flags = ("--apply", "--override-owner-rules")
    rc, deck = _run(mod, tmp_path, ["Soul Warden,Harmonize"], *flags)
    assert rc == 0
    bak = deck.with_name(deck.name + ".bak")
    assert bak.read_text(encoding="utf-8") == MIKU
    after_first = deck.read_text(encoding="utf-8")
    rc, deck = _run(mod, tmp_path, ["Boon Reflection,Beast Within"], *flags)
    assert rc == 0
    assert bak.read_text(encoding="utf-8") == MIKU            # the first original
    stamped = [p for p in deck.parent.iterdir() if p.name.startswith(deck.name + ".bak.")]
    assert len(stamped) == 1
    assert stamped[0].read_text(encoding="utf-8") == after_first
    assert "original kept as " + stamped[0].name in capsys.readouterr().out
    now = datetime(2026, 12, 28, 9, 30, 0, tzinfo=timezone.utc)
    assert mod.backup_path(deck, now=now).name == deck.name + ".bak.20261228T093000Z"
    (deck.parent / (deck.name + ".bak.20261228T093000Z")).write_text("x", encoding="utf-8")
    assert mod.backup_path(deck, now=now).name == deck.name + ".bak.20261228T093000Z-2"


def test_a_protected_card_is_not_cut(tmp_path, capsys):
    mod = _script()
    text = MIKU.replace("[Commander]", "Protect=Soul Warden\n[Commander]", 1)
    rc, deck = _run(mod, tmp_path, ["Soul Warden,Harmonize"], "--apply", deck_text=text)
    out = capsys.readouterr().out
    assert rc == 0
    assert "OWNER RULE: protected_cards: Soul Warden is on the deck's protect list" in out
    assert deck.read_text(encoding="utf-8") == text
    assert not deck.with_name(deck.name + ".bak").exists()


def test_an_incoming_card_that_is_banned_off_colour_or_unknown_is_refused(tmp_path, capsys):
    """Trostani is green and white. Channel is banned in Commander (the
    bundled list), Counterspell is blue, and a name that resolves to
    nothing cannot be checked at all."""
    mod = _script()
    rc, deck = _run(mod, tmp_path, ["Soul Warden,Channel"], "--apply")
    out = capsys.readouterr().out
    assert "REFUSED: Channel is banned in Commander" in out and "fits B3" not in out
    rc, deck = _run(mod, tmp_path, ["Soul Warden,Counterspell"], "--apply")
    out = capsys.readouterr().out
    assert ("REFUSED: Counterspell is outside the commander's colour identity (GW): "
            "it adds U") in out
    rc, deck = _run(mod, tmp_path, ["Soul Warden,No Such Card Here"], "--apply")
    out = capsys.readouterr().out
    assert "REFUSED: No Such Card Here could not be resolved from the local card cache" in out
    assert deck.read_text(encoding="utf-8") == MIKU and "refused 1" in out
    # The escape hatch says what was not checked and goes on.
    rc, deck = _run(mod, tmp_path, ["Soul Warden,No Such Card Here"], "--allow-unresolved")
    out = capsys.readouterr().out
    assert "not checked: No Such Card Here could not be resolved" in out
    assert "REFUSED" not in out


def test_swap_list_with_a_byte_order_mark_a_bad_header_or_a_blank_cell(tmp_path, capsys):
    mod = _script()
    good = tmp_path / "bom.csv"
    good.write_bytes("\ufeffdeck,card_out,card_in\nA [B3].dck,Soul Warden,Harmonize\n"
                     .encode("utf-8"))
    assert mod.read_swaps(good) == {"A [B3].dck": [("Soul Warden", "Harmonize")]}
    assert mod.read_targets(good) == {}

    import pytest
    typo = tmp_path / "typo.csv"
    typo.write_text("deck,cardout,card_in\nA [B3].dck,Soul Warden,Harmonize\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing column"):
        mod.read_swaps(typo)
    blank = tmp_path / "blank.csv"
    blank.write_text("deck,card_out,card_in\nA [B3].dck,Soul Warden,Harmonize\n"
                     "A [B3].dck,,Cultivate\n,Boon Reflection,Farseek\n", encoding="utf-8")
    with pytest.raises(ValueError, match="line 3: blank card_out; line 4: blank deck"):
        mod.read_swaps(blank)
    # The command says so, writes nothing and exits 2.
    d = tmp_path / "decks"
    d.mkdir()
    assert mod.main([str(blank), "--deck-dir", str(d), "--apply"], card_lookup=card_lookup) == 2
    assert "swap list not usable, nothing done" in capsys.readouterr().err


def test_swap_list_that_cuts_sol_ring_is_refused_in_one_colour(tmp_path, capsys):
    """Krenko is mono red: the fixing-rock rule does not apply, the
    standing Sol Ring rule does."""
    mod = _script()
    deck = "[metadata]\nName=T\n[Commander]\n1 Krenko, Mob Boss\n[Main]\n1 Sol Ring\n98 Mountain\n"
    rc, path = _run(mod, tmp_path, ["Sol Ring,Mind Stone"], "--apply", deck_text=deck,
                    name="[USER] T [B4].dck")
    out = capsys.readouterr().out
    assert "OWNER RULE: sol_ring: Sol Ring is never cut" in out
    assert path.read_text(encoding="utf-8") == deck


# --- review round 5 (2026-12-31): F11, F19 -----------------------------------

_KRENKO = ("[metadata]\nName=T\n[Commander]\n1 Krenko, Mob Boss\n[Main]\n"
           "1 Sol Ring\n98 Mountain\n")


def test_sol_ring_is_not_cut_from_a_deck_with_no_bracket_tag(tmp_path, capsys):
    """Every owner rule was skipped for a file without ``[B<n>]``."""
    mod = _script()
    rc, path = _run(mod, tmp_path, ["Sol Ring,Mind Stone"], "--apply",
                    deck_text=_KRENKO, name="[USER] T.dck")
    out = capsys.readouterr().out
    assert rc == 0 and "OWNER RULE: sol_ring: Sol Ring is never cut" in out
    assert path.read_text(encoding="utf-8") == _KRENKO


def test_the_override_flag_does_not_lift_the_sol_ring_rule(tmp_path, capsys):
    mod = _script()
    rc, path = _run(mod, tmp_path, ["Sol Ring,Mind Stone"], "--apply",
                    "--override-owner-rules", deck_text=_KRENKO,
                    name="[USER] T [B4].dck")
    out = capsys.readouterr().out
    assert "no flag lifts this rule" in out and "refused 1" in out
    assert path.read_text(encoding="utf-8") == _KRENKO


def test_a_protected_card_is_not_cut_untagged_or_overridden(tmp_path, capsys):
    mod = _script()
    text = MIKU.replace("[Commander]", "Protect=Soul Warden\n[Commander]", 1)
    for name, flags in (("[USER] Miku.dck", ()),
                        ("[USER] Miku [B3].dck", ("--override-owner-rules",))):
        rc, deck = _run(mod, tmp_path, ["Soul Warden,Harmonize"], "--apply", *flags,
                        deck_text=text, name=name)
        out = capsys.readouterr().out
        assert rc == 0
        assert "OWNER RULE: protected_cards: Soul Warden is on the deck's protect list" in out
        assert deck.read_text(encoding="utf-8") == text


def test_the_override_flag_says_which_rule_it_overrode(tmp_path, capsys):
    mod = _script()
    rc, _deck = _run(mod, tmp_path, ["Soul Warden,Harmonize"], "--apply",
                     "--override-owner-rules")
    out = capsys.readouterr().out
    assert rc == 0 and "wrote 1 deck(s)" in out
    assert "OVERRIDDEN by --override-owner-rules: " in out


def test_a_deck_that_is_not_utf8_is_refused_and_left_as_it_is(tmp_path, capsys):
    """A cp1252 file: the accented byte was read as U+FFFD and written back."""
    mod = _script()
    d = tmp_path / "decks"
    d.mkdir()
    deck = d / "[USER] T [B4].dck"
    raw = (_KRENKO.replace("98 Mountain", "1 Lim-D\u00fbl's Vault\n97 Mountain")
           .encode("cp1252"))
    deck.write_bytes(raw)
    listing = tmp_path / "s.csv"
    listing.write_text(f"deck,card_out,card_in\n{deck.name},Mountain,Mind Stone\n",
                       encoding="utf-8")
    rc = mod.main([str(listing), "--deck-dir", str(d), "--apply"],
                  card_lookup=card_lookup)
    assert rc == 0 and "not valid UTF-8" in capsys.readouterr().out
    assert deck.read_bytes() == raw
    assert not list(d.glob("*.bak*"))


def test_apply_keeps_the_files_own_line_ends(tmp_path):
    mod = _script()
    for eol in ("\n", "\r\n"):
        d = tmp_path / ("lf" if eol == "\n" else "crlf")
        d.mkdir()
        deck = d / "[USER] T [B4].dck"
        deck.write_bytes(_KRENKO.replace("\n", eol).encode("utf-8"))
        listing = d / "s.csv"
        listing.write_text(f"deck,card_out,card_in\n{deck.name},Mountain,Mind Stone\n",
                           encoding="utf-8")
        # A land for a spell breaks an owner rule; the override is given
        # because the line ends are what is under test.
        assert mod.main([str(listing), "--deck-dir", str(d), "--apply",
                         "--override-owner-rules"], card_lookup=card_lookup) == 0
        written = deck.read_bytes()
        assert b"1 Mind Stone" in written
        assert written.count(b"\r\n") == (0 if eol == "\n" else written.count(b"\n"))
