"""Three rule and category readings fixed on 2026-12-28.

1. A legendary Vehicle or legendary Spacecraft with a power/toughness
   box may be a commander (rule 903.3 since the Edge of Eternities
   update).
2. The goldfish casts both commanders of a pair, not the first only.
3. "Exile ... until this leaves the battlefield" permanents (Oblivion
   Ring and its kin) are removal in the interaction rows.

Every card is real: ``oracle_rules_categories_2026-12-28.json`` holds
snapshots copied whole from the local Scryfall cache (its
``_provenance`` key says which files and which shape each has).
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from commander_builder import deck_legality as dl
from commander_builder import goldfish as gf
from commander_builder import staples
from commander_builder.interaction import interaction_report, oracle_categories
from commander_builder.oracle_file import lookup_from_files

FIXTURES = Path(__file__).parent / "fixtures"
ORACLE = FIXTURES / "oracle_rules_categories_2026-12-28.json"
CARDS = json.loads(ORACLE.read_text("utf-8"))["cards"]
LOOKUP = lookup_from_files([ORACLE])

REMOVAL_ROWS = {"creature_removal", "artifact_enchantment"}


def card(name: str) -> dict:
    return CARDS[name]


# --------------------------------------------------------------------------- #
# 1. Legendary Vehicles and Spacecraft as commanders
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", [
    "Weatherlight",                 # legendary Vehicle, 4/5
    "Shorikai, Genesis Engine",     # legendary Vehicle, 8/8
    "Hearthhull, the Worldseed",    # legendary Spacecraft, 6/7
])
def test_legendary_vehicle_or_spacecraft_with_power_is_a_commander(name):
    assert "can be your commander" not in card(name)["oracle_text"].lower()
    assert dl.is_eligible_commander(card(name)) is True


@pytest.mark.parametrize("name", [
    "The Eternity Elevator",    # legendary Spacecraft, no power/toughness box
    "Smuggler's Copter",        # a Vehicle, not legendary
    "Uthros Research Craft",    # a Spacecraft with a box, not legendary
    "The Dominion Bracelet",    # legendary Equipment
])
def test_other_artifacts_are_not_commanders(name):
    assert dl.is_eligible_commander(card(name)) is False


@pytest.mark.parametrize("name", ["Parhelion II", "The Seriema"])
def test_short_record_of_a_legendary_vehicle_or_spacecraft_is_unverified(name):
    """The seven-field cache record has no power field at all, so whether
    the card has a power/toughness box cannot be read from it."""
    assert "power" not in card(name) and "layout" not in card(name)
    assert dl.is_eligible_commander(card(name)) is None


@pytest.mark.parametrize("name", [
    "Tymna the Weaver",             # full record
    "Wilson, Refined Grizzly",      # short record: the type line is enough
])
def test_legendary_creatures_are_still_commanders(name):
    assert dl.is_eligible_commander(card(name)) is True


def _report(commanders: list[str], main: str) -> dl.LegalityReport:
    deck = "[Commander]\n" + "".join(f"1 {n}\n" for n in commanders) + "[Main]\n" + main
    return dl.validate_deck(deck, lookup=LOOKUP)


def _unverified_codes(report: dl.LegalityReport) -> list[str]:
    return [v.code for v in report.unverified]


def test_deck_led_by_a_legendary_vehicle_has_an_eligible_commander():
    report = _report(["Shorikai, Genesis Engine"], "50 Plains\n49 Island\n")
    assert dl.CODE_COMMANDER_INELIGIBLE not in report.codes()
    assert dl.CODE_UNVERIFIED_COMMANDER not in _unverified_codes(report)


def test_deck_led_by_a_spacecraft_without_a_box_is_ineligible():
    report = _report(["The Eternity Elevator"], "99 Wastes\n")
    bad = [v for v in report.violations if v.code == dl.CODE_COMMANDER_INELIGIBLE]
    assert [v.cards for v in bad] == [("The Eternity Elevator",)]
    assert "Vehicle" in bad[0].message and "Spacecraft" in bad[0].message


def test_deck_led_by_a_short_record_vehicle_is_unverified_not_illegal():
    report = _report(["Parhelion II"], "99 Plains\n")
    assert dl.CODE_COMMANDER_INELIGIBLE not in report.codes()
    unverified = [v for v in report.unverified if v.code == dl.CODE_UNVERIFIED_COMMANDER]
    assert [v.cards for v in unverified] == [("Parhelion II",)]


def test_partner_and_background_pairs_are_still_legal():
    partners = _report(["Tymna the Weaver", "Thrasios, Triton Hero"],
                       "25 Plains\n25 Swamp\n24 Forest\n24 Island\n")
    background = _report(["Wilson, Refined Grizzly", "Raised by Giants"], "98 Forest\n")
    for report in (partners, background):
        assert report.codes() == []
        assert dl.CODE_UNVERIFIED_COMMANDER not in _unverified_codes(report)
        assert dl.CODE_UNVERIFIED_PAIR not in _unverified_codes(report)


def test_a_vehicle_does_not_make_an_illegal_pair_legal():
    report = _report(["Weatherlight", "Shorikai, Genesis Engine"], "49 Plains\n49 Island\n")
    assert dl.CODE_COMMANDER_PAIR in report.codes()
    assert dl.CODE_COMMANDER_INELIGIBLE not in report.codes()


# --------------------------------------------------------------------------- #
# 2. The goldfish casts both commanders
# --------------------------------------------------------------------------- #

TYMNA, THRASIOS = "Tymna the Weaver", "Thrasios, Triton Hero"
WILSON, GIANTS = "Wilson, Refined Grizzly", "Raised by Giants"
FOUR_COLOUR_LANDS = "25 Plains\n25 Swamp\n24 Forest\n24 Island\n"


def _land(colour: str) -> gf._GCard:
    return gf._GCard(name=colour, is_land=True, sources=frozenset(colour), basic=True)


def _commander(name: str) -> gf._GCard:
    pips, generic, has_x = gf._parse_cost(card(name)["mana_cost"])
    return gf._GCard(name=name, pips=pips, generic=generic, has_x=has_x,
                     mv=float(len(pips) + generic), is_commander=True)


def test_one_game_casts_each_commander_when_it_can_be_paid():
    # Forest, Island on turns 1-2, then Plains, Swamp, then more.
    hand = [_land(c) for c in "GUWBGUW"]
    game = gf._play_game([_land("G")] * 10, hand, _commander(TYMNA), 5,
                         partner=_commander(THRASIOS))
    # Thrasios ({G}{U}) on turn 2; Tymna ({1}{W}{B}) needs W and B: turn 4.
    assert game["partner_cast"] == 2
    assert game["commander_cast"] == 4
    # Each is cast once: 2 mana on turn 2, 3 on turn 4, nothing else to cast.
    assert [row["spent"] for row in game["rows"]] == [0, 2, 0, 3, 0]


def test_first_listed_commander_goes_first_when_both_can_be_paid():
    hand = [_land(c) for c in "GUGG"]
    thrasios, wilson = _commander(THRASIOS), _commander(WILSON)   # both cost two
    game = gf._play_game([_land("G")] * 10, list(hand), thrasios, 4, partner=wilson)
    assert (game["commander_cast"], game["partner_cast"]) == (2, 3)
    game = gf._play_game([_land("G")] * 10, list(hand), wilson, 4, partner=thrasios)
    assert (game["commander_cast"], game["partner_cast"]) == (2, 3)


def test_free_second_commander_is_cast_on_turn_one():
    rograkh = _commander("Rograkh, Son of Rohgahh")              # {0}
    game = gf._play_game([_land("G")] * 10, [_land(c) for c in "GUG"],
                         _commander(THRASIOS), 3, partner=rograkh)
    assert (game["commander_cast"], game["partner_cast"]) == (2, 1)
    assert game["rows"][0]["spells"] == 1 and game["rows"][0]["spent"] == 0


def test_one_game_without_a_partner_reports_none():
    game = gf._play_game([_land("G")] * 10, [_land(c) for c in "GUG"],
                         _commander(THRASIOS), 3)
    assert game["commander_cast"] == 2 and game["partner_cast"] is None


def test_partner_deck_reports_both_commanders():
    deck = f"[Commander]\n1 {TYMNA}\n1 {THRASIOS}\n[Main]\n{FOUR_COLOUR_LANDS}"
    r = gf.goldfish(deck, turns=6, trials=300, lookup=LOOKUP)
    assert r["commander"] == TYMNA and r["partner"] == THRASIOS
    assert r["commander_mana_value"] == 3.0 and r["partner_mana_value"] == 2.0
    assert r["commander_timing"]["p_cast_within_horizon"] > 80.0
    timing = r["partner_timing"]
    assert timing["curve_turn"] == 2
    assert timing["p_cast_within_horizon"] > 80.0
    assert 0.0 < timing["p_cast_by_curve"] <= timing["p_cast_by_curve_plus_1"]
    pcts = [row["partner_cast_pct"] for row in r["by_turn"]]
    assert pcts[0] == 0.0 and pcts == sorted(pcts) and pcts[-1] > 80.0
    text = gf.format_report(r)
    assert f"Second commander: {THRASIOS} (mana value 2)" in text
    assert "partner_timing" in gf.advisor_payload(r)
    assert "second commander cast by turn 2" in gf.prompt_block(r)


def test_background_is_cast_from_the_command_zone():
    deck = f"[Commander]\n1 {WILSON}\n1 {GIANTS}\n[Main]\n98 Forest\n"
    r = gf.goldfish(deck, turns=8, trials=200, lookup=LOOKUP)
    assert r["commander"] == WILSON and r["partner"] == GIANTS
    assert r["commander_timing"]["p_cast_by_curve"] == 100.0        # {1}{G}, all Forests
    assert r["partner_timing"]["curve_turn"] == 6
    assert r["partner_timing"]["p_cast_by_curve"] == 100.0
    assert r["by_turn"][4]["partner_cast_pct"] == 0.0
    assert r["by_turn"][5]["partner_cast_pct"] == 100.0


def test_games_run_long_enough_to_measure_the_second_commander():
    """Four turns are reported; the Background costs six. Its curve
    numbers are still measured, as the first commander's are."""
    deck = f"[Commander]\n1 {WILSON}\n1 {GIANTS}\n[Main]\n98 Forest\n"
    r = gf.goldfish(deck, turns=4, trials=100, lookup=LOOKUP)
    assert len(r["by_turn"]) == 4
    assert r["partner_timing"]["p_cast_by_curve"] == 100.0
    assert r["partner_timing"]["p_cast_within_horizon"] == 0.0     # not within 4 turns


def test_single_commander_result_has_no_partner_keys():
    deck = f"[Commander]\n1 {WILSON}\n[Main]\n99 Forest\n"
    r = gf.goldfish(deck, turns=6, trials=100, lookup=LOOKUP)
    assert not [k for k in r if "partner" in k]
    assert not [k for k in r["by_turn"][0] if "partner" in k]
    assert "Second commander" not in gf.format_report(r)
    assert "partner_timing" not in gf.advisor_payload(r)
    assert "second commander" not in gf.prompt_block(r)


def test_single_commander_numbers_do_not_move_when_a_partner_is_listed_but_unknown():
    """A second commander with no oracle text is named, not cast: the
    games are the single-commander games."""
    one = gf.goldfish(f"[Commander]\n1 {WILSON}\n[Main]\n98 Forest\n",
                      turns=6, trials=100, lookup=LOOKUP)
    two = gf.goldfish(f"[Commander]\n1 {WILSON}\n1 Card With No Snapshot\n[Main]\n98 Forest\n",
                      turns=6, trials=100, lookup=LOOKUP)
    assert two["partner"] == "Card With No Snapshot" and two["partner_timing"] is None
    assert {row["partner_cast_pct"] for row in two["by_turn"]} == {None}
    rows = [{k: v for k, v in row.items() if k != "partner_cast_pct"} for row in two["by_turn"]]
    assert rows == one["by_turn"]
    assert "not cast, timing not measured" in gf.format_report(two)
    assert two["commander_timing"] == one["commander_timing"]


def test_explicit_commander_argument_casts_that_card_only():
    deck = f"[Commander]\n1 {TYMNA}\n1 {THRASIOS}\n[Main]\n{FOUR_COLOUR_LANDS}"
    r = gf.goldfish(deck, commander=THRASIOS, turns=4, trials=50, lookup=LOOKUP)
    assert r["commander"] == THRASIOS and "partner" not in r


# --------------------------------------------------------------------------- #
# 3. Exile until this leaves the battlefield is removal
# --------------------------------------------------------------------------- #

OBLIVION_RINGS = [
    "Oblivion Ring",          # "exile another target nonland permanent"
    "Banishing Light",        # "exile target nonland permanent an opponent controls until"
    "Grasp of Fate",          # "exile up to one target nonland permanent that player controls"
    "Leyline Binding",
    "Borrowed Time",
    "Skyclave Apparition",    # "up to one target nonland, nontoken permanent you don't control"
]


@pytest.mark.parametrize("name", OBLIVION_RINGS)
def test_oblivion_ring_style_exile_is_removal(name):
    c = card(name)
    assert REMOVAL_ROWS <= oracle_categories(c["oracle_text"], c["type_line"])
    assert staples.classify_role(c["oracle_text"], c["type_line"]) == "removal"


def test_fiend_hunter_answers_a_creature_only():
    c = card("Fiend Hunter")     # "you may exile another target creature"
    cats = oracle_categories(c["oracle_text"], c["type_line"])
    assert "creature_removal" in cats and "artifact_enchantment" not in cats


@pytest.mark.parametrize("name", [
    "Flickerwisp",          # "exile another target permanent. Return that card ... next end step"
    "Phelia, Exuberant Shepherd",   # "... At the beginning of the next end step, return that card"
    "Eldrazi Displacer",    # "Exile another target creature, then return it"
    "Felidar Guardian",     # "another target permanent you control, then return"
    "Displacer Kitten",     # "up to one target nonland permanent you control, then return"
    "Ghostly Flicker",      # "Exile two target artifacts, creatures, and/or lands you control"
    "Restoration Angel",
    "Ephemerate",
    "Lara Croft, Tomb Raider",   # "exile up to one target ... card from a graveyard"
])
def test_blink_and_graveyard_exile_are_not_removal(name):
    c = card(name)
    assert not REMOVAL_ROWS & oracle_categories(c["oracle_text"], c["type_line"])


@pytest.mark.parametrize("name", [
    "Flickerwisp",                  # a later sentence returns the card
    "Phelia, Exuberant Shepherd",   # "At the beginning of the next end step, return that card"
    "Eldrazi Displacer",            # "..., then return it to the battlefield"
])
def test_flicker_of_any_permanent_is_not_the_removal_role(name):
    """``classify_role`` agrees with the interaction rows: an exile that
    returns the same card to the battlefield answers nothing."""
    c = card(name)
    assert "you control" not in c["oracle_text"].lower()
    assert staples.classify_role(c["oracle_text"], c["type_line"]) != "removal"


def test_fiend_hunter_is_still_the_removal_role():
    """Its return is a leaves-the-battlefield trigger, as on Oblivion Ring."""
    c = card("Fiend Hunter")
    assert staples.classify_role(c["oracle_text"], c["type_line"]) == "removal"


def test_swords_to_plowshares_is_still_the_removal_role():
    c = json.loads((FIXTURES / "oracle_miku_lists_2026-12-20.json").read_text(
        "utf-8"))["cards"]["Swords to Plowshares"]
    assert c["oracle_text"].startswith("Exile target creature.")
    assert staples.classify_role(c["oracle_text"], c["type_line"]) == "removal"


def _pool_card(fixture: str, name: str) -> dict:
    """A card from one of the gzipped Scryfall pools (real snapshots)."""
    raw = gzip.open(FIXTURES / fixture).read().decode("utf-8")
    return json.loads(raw)["cards"][name]


@pytest.mark.parametrize("name", [
    "The Eternal Wanderer",     # +1: "Exile up to one target ... Return that card"
    "Disorder in the Court",    # "Exile X target creatures ... Return the exiled cards"
])
def test_flicker_in_the_role_tag_pool_is_not_the_removal_role(name):
    c = _pool_card("scryfall_role_tag_pools_2026-12-26.json.gz", name)
    assert "to the battlefield" in c["oracle_text"]
    assert staples.classify_role(c["oracle_text"], c["type_line"]) != "removal"


def test_exile_that_returns_only_on_a_condition_is_still_removal():
    """Parting Gust: "If the gift wasn't promised, return that card". With
    the gift the creature stays exiled; the interaction rows count it."""
    c = _pool_card("scryfall_role_tag_pools_2026-12-26.json.gz", "Parting Gust")
    assert "creature_removal" in oracle_categories(c["oracle_text"], c["type_line"])
    assert staples.classify_role(c["oracle_text"], c["type_line"]) == "removal"


def test_journey_to_nowhere_is_still_the_removal_role():
    c = _pool_card("scryfall_owner_decision_pools_2026-12-26.json.gz",
                   "Journey to Nowhere")
    assert staples.classify_role(c["oracle_text"], c["type_line"]) == "removal"


def test_graveyard_exile_stays_graveyard_hate_only():
    c = card("Scavenging Ooze")
    assert oracle_categories(c["oracle_text"], c["type_line"]) == {"graveyard_hate"}


def test_interaction_report_counts_the_oblivion_rings():
    deck = "[Commander]\n1 Tymna the Weaver\n[Main]\n" + "".join(
        f"1 {n}\n" for n in OBLIVION_RINGS + ["Flickerwisp", "Felidar Guardian"])
    report = interaction_report(deck, bracket=3, lookup=LOOKUP, use_forge=False)
    for row in REMOVAL_ROWS:
        assert sorted(report["categories"][row]["cards"]) == sorted(OBLIVION_RINGS)
