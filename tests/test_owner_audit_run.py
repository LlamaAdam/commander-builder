"""What the owner's first real audit run got wrong (2026-12-26).

He ran ``commander-bracket-audit``, ``commander-bracket-audit --spellbook``
and ``scripts/apply_bracket_swaps.py`` over 511 real decks with a full
oracle cache. Each test here pins one wrong line of that output against
REAL card data:

* ``fixtures/oracle_audit_run_2026-12-26.json``: 82 cards from Scryfall's
  bulk oracle file through the capture lane's ``oracle-names:`` form;
* ``fixtures/scryfall_all_permanents_pool_2026-12-26.json.gz``: 89 cards,
  two Scryfall searches through the same lane (every card that removes
  "all ... permanents", every "chooses ... sacrifices the rest" card);
* the fixtures ``tests/test_bracket_gaps.py`` already uses.

Nothing here reaches the network. No card text was typed by hand.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from commander_builder import bracket_card_rules as rules
from commander_builder import bracket_estimator as be

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
RUN_ORACLE = json.loads(
    (FIXTURES / "oracle_audit_run_2026-12-26.json").read_text("utf-8"))["cards"]
PERMANENTS_POOL = json.loads(gzip.open(
    FIXTURES / "scryfall_all_permanents_pool_2026-12-26.json.gz").read().decode("utf-8"))["cards"]
FIRST_POOL = json.loads(gzip.open(
    FIXTURES / "scryfall_bracket_card_pools_2026-12-26.json.gz").read().decode("utf-8"))["cards"]


# --------------------------------------------------------------------------- #
# Item 2: "all permanents" that are not lands is not mass land denial
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name, phrase", [
    # The run floored [USER] Eldrazi [B4] and [USER] Zhulodok POP [B4] at
    # Bracket 5 for this one. Lands are colourless.
    ("All Is Dust", "sacrifices all permanents they control that are one or more colors"),
    ("Ravnica at War", "Exile all multicolored permanents"),
    # "Choose artifact or enchantment": land is not one of the choices.
    ("Season of Gathering", "Destroy all permanents of the chosen type"),
    ("Cataclysmic Gearhulk", "from among the nonland permanents they control, then sacrifices the rest"),
    # The -4 of the back face; the run said "makes players lose four or
    # more lands, or all but a few".
    ("Ajani, Nacatl Pariah", "from among the nonland permanents they control, then sacrifices the rest"),
])
def test_the_five_cards_the_run_called_land_denial(name, phrase):
    card = RUN_ORACLE[name]
    assert phrase in card["oracle_text"]
    assert rules.mass_land_denial(card) is None


#: Every card of the second pool the rule counts, each read against its
#: text: all of them take lands in general. Nothing else in the pool may.
COUNTED_IN_PERMANENTS_POOL = {
    "Apocalypse": "removes_all_lands",            # Exile all permanents
    "Balance": "removes_many_lands",
    "Balancing Act": "removes_many_lands",        # keeps as many permanents as the fewest
    "Bearer of the Heavens": "removes_all_lands",  # destroy all permanents
    "Cataclysm": "removes_many_lands",            # keeps one land
    "Dimensional Breach": "removes_all_lands",
    "Global Ruin": "removes_many_lands",
    "Limited Resources": "removes_many_lands",
    "Magus of the Balance": "removes_many_lands",
    "Once More with Feeling": "removes_all_lands",
    "Razia's Purification": "removes_many_lands",  # keeps three permanents
    "Restore Balance": "removes_many_lands",
    "Soulscour": "removes_all_lands",             # all NONARTIFACT permanents: lands go
    "Upheaval": "removes_all_lands",
    "Worldfire": "removes_all_lands",
    "Worldpurge": "removes_all_lands",
    "Worldslayer": "removes_all_lands",
}


def test_the_all_permanents_pool_card_by_card():
    assert len(PERMANENTS_POOL) == 89
    verdicts = {n: v for n, c in PERMANENTS_POOL.items() if (v := rules.mass_land_denial(c))}
    assert {n: v.shape for n, v in verdicts.items() if v.counted} == COUNTED_IN_PERMANENTS_POOL
    # Last loyalty abilities: shown, never counted.
    assert {n for n, v in verdicts.items() if not v.counted} == {
        "Gideon, Champion of Justice", "Liliana of the Veil"}
    # Every counted card of this pool was already counted from the first
    # pool, so the bundled name list does not change.
    assert set(COUNTED_IN_PERMANENTS_POOL) <= set(FIRST_POOL)
    assert {n.lower() for n in COUNTED_IN_PERMANENTS_POOL} <= set(be._MLD_CARDS)


@pytest.mark.parametrize("name, why", [
    ("Anarchy", "'Destroy all white permanents': a colour"),
    ("Hibernation", "'all green permanents'"),
    ("Wash Out", "'all permanents of the color of your choice'"),
    ("Mythos of Snapdax", "'from among the nonland permanents'"),
    ("Tragic Arrogance", "'sacrifices all other nonland permanents'"),
    ("End Hostilities", "'all permanents attached to creatures'"),
    ("Wirefly Hive", "'all permanents named Wirefly'"),
    ("Celestial Kirin", "'all permanents with that spell's mana value'"),
    ("Eye of Singularity", "'all other permanents with that name'; basic lands are excepted"),
    ("Choice of Damnations", "one opponent keeps the permanents of their choice"),
    ("Rare-B-Gone", "'all permanents that are rare or mythic rare'"),
    ("Urza's Sylex", "every player keeps six lands (as Planetary Annihilation)"),
    ("Planar Cleansing", "'Destroy all nonland permanents'"),
    ("Cyclonic Rift", "nonland permanents you don't control"),
])
def test_all_permanents_narrowed_away_from_lands(name, why):
    card = PERMANENTS_POOL.get(name) or RUN_ORACLE[name]
    assert rules.mass_land_denial(card) is None, why


def test_the_bundled_land_denial_and_extra_turn_names_are_unchanged():
    """The five false positives were never in the bundled name list: they
    came from the rule being applied to the owner's oracle cache. All 95
    counted land-denial names and all 51 extra-turn names were re-read
    against their text on 2026-12-26; none has the narrowed-permanents
    error, so none was removed."""
    assert (len(be._MLD_CARDS), len(be._EXTRA_TURN_CARDS)) == (95, 51)
    for name in ("all is dust", "ravnica at war", "season of gathering",
                 "cataclysmic gearhulk", "ajani, nacatl pariah"):
        assert name not in be._MLD_CARDS


def test_winter_moon_pox_and_magus_of_the_balance_are_land_denial():
    """Checked for the owner (item 6 of the run notes) and right as printed.
    WotC: "keep lands tapped" and "destroy ... four or more lands per
    player"."""
    assert RUN_ORACLE["Winter Moon"]["oracle_text"] == (
        "Players can't untap more than one nonbasic land during their untap steps.")
    assert rules.mass_land_denial(RUN_ORACLE["Winter Moon"]).shape == "keeps_lands_tapped"
    assert "sacrifices a third of the lands they control" in RUN_ORACLE["Pox"]["oracle_text"]
    assert rules.mass_land_denial(RUN_ORACLE["Pox"]).shape == "removes_many_lands"
    assert ("equal to the number of lands controlled by the player who controls the fewest, "
            "then sacrifices the rest") in RUN_ORACLE["Magus of the Balance"]["oracle_text"]
    assert rules.mass_land_denial(RUN_ORACLE["Magus of the Balance"]).shape == "removes_many_lands"
    definition = (FIXTURES / "wotc_mass_land_denial_definition_2026-12-26.txt").read_text("utf-8")
    assert "keep lands tapped" in definition


# --------------------------------------------------------------------------- #
# Item 3: the owner's swap guard blocked his own bracket fix
# --------------------------------------------------------------------------- #
# The run printed, for [USER] Dragons [B3]:
#   OWNER RULE: engine_cut: Hellkite Charger is an engine card (feeder for
#   The Ur-Dragon: gives an extra combat); never cut an engine piece
# and the same for Phyrexian Altar in the Sephiroth deck. Both cuts are in
# scripts/bracket_downswaps_2026-12-22.csv to break a two-card combo
# Bracket 3 forbids. The decks below are short lists of real cards around
# the real commander (the owner's own lists exist only on his PC); every
# card is read from the capture.
import importlib.util

from commander_builder import combo_detection, swap_process
from commander_builder.swap_process_guards import SpecChecker

SPEC = swap_process.load_swap_process()
SHIPPED_COMBOS = json.loads((REPO / "src/commander_builder/data/combos_top1500.json").read_text("utf-8"))["combos"]
DRAGONS = ["The Ur-Dragon", "Old Gnawbone", "Hellkite Charger", "Dragon Tempest",
           "Scourge of Valkas", "Utvara Hellkite", "Terror of the Peaks",
           "Miirym, Sentinel Wyrm", "Savage Ventmaw", "Sol Ring", "Arcane Signet",
           "Command Tower"]
SEPHIROTH = ["Sephiroth, Fabled SOLDIER", "Gravecrawler", "Phyrexian Altar",
             "Carrion Feeder", "Viscera Seer", "Ashnod's Altar", "Sol Ring",
             "Arcane Signet", "Mind Stone", "Swamp"]


def run_lookup(name):
    return RUN_ORACLE.get(name) or RUN_ORACLE.get(name.split(" // ")[0])


def _checker(commander, bracket):
    return SpecChecker(SPEC, [commander], bracket=bracket, lookup=run_lookup,
                       combos=SHIPPED_COMBOS)


def _guards(refusals):
    return [r.guard for r in refusals]


def test_cutting_a_piece_of_a_forbidden_combo_is_not_an_engine_cut():
    refused, notes = _checker("The Ur-Dragon", 3).check(
        DRAGONS, "Thundermaw Hellkite", "Hellkite Charger")
    assert refused == []
    assert [n.reason for n in notes if n.guard == "bracket_forced"] == [
        "Hellkite Charger leaves to break the two-card combo Old Gnawbone + Hellkite "
        "Charger (cutting Old Gnawbone instead would break it too), which Bracket 3 "
        "does not allow; fixing_rock, multi_role_cut and engine_cut are not applied "
        "to this cut"]


def test_the_engine_rule_still_holds_when_no_forbidden_combo_is_broken():
    # Bracket 4 allows two-card combos: the cut is an ordinary engine cut.
    refused, notes = _checker("The Ur-Dragon", 4).check(
        DRAGONS, "Thundermaw Hellkite", "Hellkite Charger")
    assert _guards(refused) == ["engine_cut"] and notes == []
    assert refused[0].reason == (
        "Hellkite Charger is an engine card (feeder for The Ur-Dragon: gives an extra "
        "combat); never cut an engine piece")
    # Bracket 3 without Old Gnawbone: the combo is not in the deck.
    no_gnawbone = [n for n in DRAGONS if n != "Old Gnawbone"]
    refused, notes = _checker("The Ur-Dragon", 3).check(
        no_gnawbone, "Thundermaw Hellkite", "Hellkite Charger")
    assert _guards(refused) == ["engine_cut"]
    assert not any(n.guard == "bracket_forced" for n in notes)


def test_category_floors_still_apply_to_a_combo_breaking_cut():
    """Phyrexian Altar reads as ramp; in this ten-card list the ramp floor
    refuses the cut. The engine rule (the owner's printed refusal) does
    not, at Bracket 3; at Bracket 4 it does."""
    refused, notes = _checker("Sephiroth, Fabled SOLDIER", 3).check(
        SEPHIROTH, "Woe Strider", "Phyrexian Altar")
    assert _guards(refused) == ["category_floor"]
    assert "Gravecrawler + Phyrexian Altar (cutting Gravecrawler instead would break it too)" in \
        next(n.reason for n in notes if n.guard == "bracket_forced")
    refused, _ = _checker("Sephiroth, Fabled SOLDIER", 4).check(
        SEPHIROTH, "Woe Strider", "Phyrexian Altar")
    assert "engine_cut" in _guards(refused)


def test_a_combo_whose_required_piece_is_missing_forces_nothing():
    """Item 1's rule decides here too: with only lands beside it,
    Hullbreaker Horror + Sol Ring is not a combo in the deck, so cutting
    Hullbreaker Horror breaks nothing."""
    checker = _checker("The Ur-Dragon", 3)
    lands_only = ["The Ur-Dragon", "Hullbreaker Horror", "Sol Ring", "Island", "Command Tower"]
    after = [n for n in lands_only if n != "Hullbreaker Horror"] + ["Counterspell"]
    assert checker._combo_forced(lands_only, after, "Hullbreaker Horror") == []
    with_memnite = lands_only + ["Memnite"]
    # 2026-12-27 (owner decision): with Memnite the loop is real, but it
    # is three cards, so Bracket 3 does not forbid it and no cut is
    # "forced" by it: the engine rule applies to Hullbreaker Horror again.
    assert checker._combo_forced(with_memnite, after + ["Memnite"], "Hullbreaker Horror") == []
    assert checker._forbidden_two_card_combos(with_memnite) == {}
    _refused, notes = checker.check(with_memnite, "Counterspell", "Hullbreaker Horror")
    assert not [n for n in notes if n.guard == "bracket_forced"]
    assert not any("Sol Ring" in n.reason and "cutting" in n.reason for n in notes)
    assert checker._combo_forced(with_memnite, [n for n in with_memnite if n != "Memnite"],
                                 "Memnite") == []


def _apply_script():
    spec = importlib.util.spec_from_file_location(
        "apply_bracket_swaps", REPO / "scripts" / "apply_bracket_swaps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.usefixtures("offline_scryfall", "offline_game_changers")
def test_apply_bracket_swaps_no_longer_refuses_the_dragons_row(monkeypatch):
    monkeypatch.setattr(combo_detection, "load_combos",
                        lambda force_fallback=False: list(SHIPPED_COMBOS))
    monkeypatch.setattr(combo_detection, "_cached_scryfall", run_lookup)
    text = "[Commander]\n1 The Ur-Dragon\n[Main]\n" + "".join(
        f"1 {n}\n" for n in DRAGONS[1:])
    refusals, notes = _apply_script().owner_rule_findings(
        text, [("Hellkite Charger", "Thundermaw Hellkite")], 3, card_lookup=run_lookup)
    assert refusals == []
    assert any(n.startswith("bracket_forced: Hellkite Charger leaves to break the "
                            "two-card combo Old Gnawbone + Hellkite Charger") for n in notes)


# --------------------------------------------------------------------------- #
# Item 5: the audit text at 511 decks
# --------------------------------------------------------------------------- #
from commander_builder import bracket_audit as ba
from commander_builder import game_changers as gc_mod
from commander_builder import swap_combo_check
from commander_builder.swap_process import breaks_style


def _deck(*cards, commander="The Ur-Dragon"):
    return "[Commander]\n1 " + commander + "\n[Main]\n" + "".join(f"1 {c}\n" for c in cards)


@pytest.fixture
def real_combos(monkeypatch):
    monkeypatch.setattr(combo_detection, "_cached_scryfall", run_lookup)
    monkeypatch.setattr(combo_detection, "load_combos",
                        lambda force_fallback=False: list(SHIPPED_COMBOS))


@pytest.fixture
def owner_dir(tmp_path, real_combos):
    """Four decks named the way the owner's folder names them."""
    d = tmp_path / "decks"
    d.mkdir()
    (d / "[USER] Dragons [B3].dck").write_text(
        _deck("Old Gnawbone", "Hellkite Charger"), encoding="utf-8")
    (d / "[USER] Dragons [B3]__tier3_ab12.dck").write_text(
        _deck("Old Gnawbone", "Hellkite Charger"), encoding="utf-8")
    (d / "[USER] Hash [B3].dck").write_text(
        _deck("Hullbreaker Horror", "Sol Ring", "Memnite", "Island"), encoding="utf-8")
    (d / "Some Precon [B3].dck").write_text(
        _deck("Old Gnawbone", "Hellkite Charger"), encoding="utf-8")
    return d


def test_step_10_lines_print_only_when_they_add_something(owner_dir):
    report = ba.audit_dir([owner_dir])
    text = ba.format_text(report)
    gnawbone = ("step 10: Old Gnawbone + Hellkite Charger: 2 pieces, outcome alone wins, "
                "lowest bracket 4 (rules of 2026-12-14), label official_text")
    # The reason already names the pair; its official_text row repeats it.
    assert text.count("two-card combo Old Gnawbone + Hellkite Charger floors at 4") == 3
    assert gnawbone not in text
    assert ("  step 10: 3 line(s) that only repeat a reason above are not shown; "
            "--step10 prints them") in text
    # 2026-12-27: the Hash loop needs a third card (Memnite here), so the
    # deck is not listed as breaking Bracket 3; it gets a rule zero flag.
    assert "Hullbreaker Horror + Sol Ring floors at" not in text
    hash_flag = ("      - three-card loop, not counted as a two-card combo: Hullbreaker "
                 "Horror + Sol Ring with Memnite (loop, does not win alone)")
    assert text.count(hash_flag) == 1
    hash_row = next(f for f in report["findings"]
                    if f["deck"] == "[USER] Hash [B3].dck")["combo_check"][0]
    assert hash_row["line"] == (
        "Hullbreaker Horror + Sol Ring: 3 pieces (the 2 named cards plus "
        "Permanent Castable for {C}: Memnite), outcome alone loop_no_win, "
        "lowest bracket 3: repo heuristic for 3+ card combos, not a WotC rule "
        "(rules of 2026-12-14), label common_reading")
    # --step10 prints all of them, and says nothing about hidden lines.
    full = ba.format_text(report, step10=True)
    assert full.count(gnawbone) == 3 and "are not shown" not in full
    # --json is unchanged: every row is there whatever the text shows.
    dragons = next(f for f in report["findings"] if f["deck"] == "[USER] Dragons [B3].dck")
    assert [r["verdict_label"] for r in dragons["combo_check"]] == ["official_text"]
    assert ba.step10_adds_something({"verdict_label": "gray_area", "cards": ["A", "B", "C"]}, [])
    assert not ba.step10_adds_something({"verdict_label": "official_text",
                                         "cards": ["A", "B", "C"]}, [])
    assert ba.step10_adds_something({"verdict_label": "official_text", "cards": ["A", "B"]},
                                    ["3 Game Changers"])


def test_mine_lists_only_the_owners_decks_and_says_how_many_it_hid(owner_dir, capsys):
    report = ba.audit_dir([owner_dir], mine=True)
    assert [f["deck"] for f in report["findings"]] == [
        "[USER] Dragons [B3].dck", "[USER] Hash [B3].dck"]
    assert report["hidden_not_mine"] == 2 and report["decks_scanned"] == 2
    assert ("  --mine: only decks whose file name starts [USER] (generated __tier3_ "
            "variants left out); 2 other deck(s) hidden") in ba.format_text(report)
    assert ba.audit_dir([owner_dir])["hidden_not_mine"] == 0
    assert ba.is_owner_deck("[USER] Hash [B3].dck")
    assert not ba.is_owner_deck("[USER] Hash [B3]__tier3_x.dck")
    assert not ba.is_owner_deck("Hash [B3].dck")
    assert ba.main(["--deck-dir", str(owner_dir), "--mine", "--step10"]) == 0
    out = capsys.readouterr().out
    assert "2 other deck(s) hidden" in out and "Some Precon" not in out
    assert "label official_text" in out


def test_with_mine_spellbook_is_asked_about_the_owners_decks_only(owner_dir, tmp_path):
    from commander_builder import spellbook_bracket as sb
    asked = []

    def opener(url, body, headers):
        asked.append(json.loads(body)["main"][0]["card"])
        return 503, {}, b""
    asker = sb.SecondOpinion(opener=opener, cache_dir=tmp_path / "cache",
                             sleep=lambda s: None)
    ba.audit_dir([owner_dir], spellbook=asker, mine=True)
    assert len(asked) == 2 and asker.total == 2


@pytest.mark.usefixtures("real_combos")
def test_game_changer_names_are_joined_so_the_count_reads_right(tmp_path):
    """The run printed "4 Game Changers exceeds Bracket 3's three (Ad
    Nauseam, Demonic Consultation, Narset, Parter of Veils, Thassa's
    Oracle)". The count was right (four cards; one name holds a comma);
    the list now uses "; "."""
    deck = tmp_path / "[USER] Hash [B3].dck"
    four = ["Ad Nauseam", "Demonic Consultation", "Narset, Parter of Veils", "Thassa's Oracle"]
    deck.write_text(_deck(*four), encoding="utf-8")
    for name in four:
        assert RUN_ORACLE[name]["game_changer"] is True, name
    with ba.offline_game_changers():
        finding = ba.audit_deck(deck)
    assert ("4 Game Changers exceeds Bracket 3's three (Ad Nauseam; Demonic Consultation; "
            "Narset, Parter of Veils; Thassa's Oracle)") in finding["reasons"]


def test_audit_text_follows_the_owners_style_rule(owner_dir):
    for text in (ba.format_text(ba.audit_dir([owner_dir])),
                 ba.format_text(ba.audit_dir([owner_dir], mine=True), step10=True)):
        assert breaks_style(text) == []
    report = ba.audit_dir([owner_dir])
    for f in report["findings"]:
        for line in f["reasons"] + f["combos_not_counted"] + f["unchecked"] + [f["estimate_note"]]:
            assert breaks_style(line) == [], line


def test_the_bundled_list_warning_names_a_command_the_owner_can_run(tmp_path, monkeypatch, capsys):
    assert gc_mod.REFRESH_COMMAND == "python -m commander_builder.game_changers --refresh"
    monkeypatch.setattr(gc_mod, "CACHE_PATH", tmp_path / "absent.json")
    monkeypatch.setattr(gc_mod, "_FALLBACK_WARNED", set())
    gc_mod.offline_game_changers()
    err = capsys.readouterr().err
    assert "To refresh it from WotC's page (needs internet), run:  " + gc_mod.REFRESH_COMMAND in err
    assert "load_game_changers()" not in err and breaks_style(err) == []
    # The command is real: the module has a __main__ block that reads --refresh.
    source = Path(gc_mod.__file__).read_text("utf-8")
    assert 'if __name__ == "__main__":' in source
    assert 'load_game_changers(force_refresh="--refresh" in sys.argv)' in source


# --------------------------------------------------------------------------- #
# Item 6: other claims in the run's output
# --------------------------------------------------------------------------- #
@pytest.mark.usefixtures("offline_game_changers")
def test_one_mystic_sanctuary_is_not_a_recursion_engine():
    """The run: "1 extra-turn card (Notorious Throng) with a repeatable
    recursion engine (Mystic Sanctuary) - built to take more than one
    extra turn". The land's text is one enters trigger; WotC's wording is
    "a lot of ways to recur instants and sorceries"."""
    assert RUN_ORACLE["Mystic Sanctuary"]["oracle_text"].endswith(
        "When this land enters untapped, you may put target instant or sorcery card "
        "from your graveyard on top of your library.")
    assert "If this spell's prowl cost was paid, take an extra turn after this one." in \
        RUN_ORACLE["Notorious Throng"]["oracle_text"]
    announcement = (FIXTURES / "wotc_brackets_announcement_2026-12-14.txt").read_text("utf-8")
    assert "that contains a lot of ways to recur instants and sorceries, is not fine" in announcement
    result = be.estimate_bracket(_deck("Notorious Throng", "Mystic Sanctuary"), declared=3)
    assert result["floor"] == 1
    assert result["signals"]["extra_turn_cards"] == ["notorious throng"]
    assert result["signals"]["extra_turn_repeatable_enablers"] == []
    assert result["signals"]["extra_turn_oneshot_rebuys"] == ["mystic sanctuary"]
    assert ba.rule_reasons(_deck("Notorious Throng", "Mystic Sanctuary"), 3, result) == []
    # A real engine still floors: Mirari copies every cast.
    assert be.estimate_bracket(_deck("Notorious Throng", "Mirari"), declared=3)["floor"] == 4


def test_a_piece_count_says_what_the_extra_pieces_are():
    """The run: "Emiel the Blessed + Enduring Vitality: 4 pieces" beside
    two names. The other two are Spellbook's required pieces."""
    rows = swap_combo_check.combo_report(
        _deck("Emiel the Blessed", "Enduring Vitality"), combos=SHIPPED_COMBOS, lookup=run_lookup)
    assert [r["line"] for r in rows] == [
        'Emiel the Blessed + Enduring Vitality: 4 pieces (the 2 named cards plus Creature '
        'with "When this creature ETBs, create 2+ creature tokens", not checked; Haste '
        'Enabler, not checked), outcome alone wins, lowest bracket 3: repo heuristic for '
        '3+ card combos, not a WotC rule (rules of 2026-12-14), label common_reading']
    # 2026-12-27: four cards in all, so no two-card floor. It wins by
    # itself, so the rule zero flag is the loud one.
    assert rows[0]["bracket_floor"] == 3 and rows[0]["flag"] == (
        'FOUR-CARD WIN, not counted as a two-card combo: Emiel the Blessed + Enduring '
        'Vitality with Creature with "When this creature ETBs, create 2+ creature tokens" '
        '(not checked in this deck) and Haste Enabler (not checked in this deck) (wins by '
        'itself; the rule names two-card combos only, tell the table)')
    assert rows[0]["piece_count"] == 4 and rows[0]["cards"] == [
        "Emiel the Blessed", "Enduring Vitality"]


def test_a_combo_listed_twice_by_spellbook_is_one_row():
    """Springheart Nantuko + Lotus Cobra is in the 2026-12-22 capture
    twice, identical in every kept field; the run printed it twice."""
    twins = [c for c in SHIPPED_COMBOS
             if set(c["cards"]) == {"Springheart Nantuko", "Lotus Cobra"}]
    assert len(twins) == 2 and twins[0] == twins[1]
    text = _deck("Springheart Nantuko", "Lotus Cobra")
    assert len(combo_detection.detect_combos_in_deck(
        text, SHIPPED_COMBOS, lookup=run_lookup)) == 1
    rows = swap_combo_check.combo_report(text, combos=SHIPPED_COMBOS, lookup=run_lookup)
    assert len(rows) == 1 and rows[0]["line"].startswith(
        "Springheart Nantuko + Lotus Cobra: 3 pieces (the 2 named cards plus Man-Land "
        "that Enters Untapped, not checked)")
