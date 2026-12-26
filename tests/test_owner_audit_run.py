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
SHIPPED_COMBOS = json.loads((REPO / "data/combos_top1500.json").read_text("utf-8"))["combos"]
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
    broken = checker._combo_forced(with_memnite, after + ["Memnite"], "Hullbreaker Horror")
    assert [c["cards"] for c in broken] == [["Hullbreaker Horror", "Sol Ring"]]
    # The owner's rule, pinned elsewhere too: nothing here suggests Sol
    # Ring as the cut; the note only says which piece COULD go instead.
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
