"""Card analysis counts: thirteen readings that put a card in the wrong
category or gave a wrong number (2026-12-28).

Every assertion runs on real oracle text. Nothing is written by hand:

* the Scryfall pools and oracle captures already in ``tests/fixtures``
  (capture lane);
* ``oracle_card_analysis_counts_2026-12-28.json``: five cards those do
  not hold, copied whole from the local Scryfall snapshot cache (its
  ``_provenance`` key says which files and which shape each has).

The owner's categories (docs/HANDOFF-2026-12-28.md): draw excludes
looting; ramp includes mana rocks; removal answers a permanent; a wipe
clears a board.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from commander_builder import commander_reading as cr
from commander_builder import consistency
from commander_builder import corpus_themes
from commander_builder import deck_health
from commander_builder import goldfish as gf
from commander_builder import staples
from commander_builder.deck_builder_manabase import land_color_sources
from commander_builder.interaction import oracle_categories
from commander_builder.oracle_file import lookup_from_files

FIXTURES = Path(__file__).parent / "fixtures"


def _gz(name: str) -> dict:
    return json.loads(gzip.open(FIXTURES / name).read().decode("utf-8"))["cards"]


def _plain(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text("utf-8"))["cards"]


_SOURCES = (
    _plain("oracle_card_analysis_counts_2026-12-28.json"),
    _plain("oracle_mana_artifacts_that_draw_2026-12-28.json"),
    _plain("oracle_miku_lists_2026-12-20.json"),
    _plain("oracle_swap_process_2026-12-25.json"),
    _plain("oracle_looting_2026-12-26.json"),
    _gz("scryfall_role_tag_pools_2026-12-26.json.gz"),
    _gz("win_routes_oracle.json.gz"),
    _gz("scryfall_bracket_card_pools_2026-12-26.json.gz"),
    _gz("scryfall_owner_decision_pools_2026-12-26.json.gz"),
)

#: Full records (layout, produced_mana, colour identity, mana cost).
LOOKUP = lookup_from_files([
    FIXTURES / "oracle_card_analysis_counts_2026-12-28.json",
    FIXTURES / "oracle_miku_lists_2026-12-20.json",
    FIXTURES / "oracle_swap_process_2026-12-25.json",
    FIXTURES / "oracle_third_list_2026-12-28.json",
    FIXTURES / "oracle_looting_2026-12-26.json",
    FIXTURES / "oracle_combo_requires_2026-12-22.json",
])

EMERIA = "Emeria's Call // Emeria, Shattered Skyclave"
WITCH = "Witch Enchanter // Witch-Blessed Meadow"
OJER_TAQ = "Ojer Taq, Deepest Foundation // Temple of Civilization"


def card(name: str) -> dict:
    for source in _SOURCES:
        if name in source:
            return source[name]
    raise KeyError(name)


def role(name: str) -> str:
    c = card(name)
    return staples.classify_role(c["oracle_text"], c["type_line"])


def interaction(name: str) -> set:
    c = card(name)
    return oracle_categories(c["oracle_text"], c["type_line"])


def spell(name: str, identity: str = "WUBRG") -> gf._GCard:
    return gf._classify_spell(name, card(name), frozenset(identity),
                              staples.classify_role_extended)


def land(name: str, identity: str = "GW") -> gf._GCard:
    basic = staples.is_basic_land(name)
    return gf._classify_land(name, None if basic else LOOKUP(name),
                             frozenset(identity), LOOKUP)


# --------------------------------------------------------------------------- #
# 1. Mana rocks: every Add line, less the activation cost
# --------------------------------------------------------------------------- #

def test_a_talisman_makes_either_colour_not_only_colourless():
    assert "{T}: Add {C}.\n{T}: Add {U} or {B}." in card("Talisman of Dominance")["oracle_text"]
    talisman = spell("Talisman of Dominance", "UB")
    assert talisman.ramp == "rock"
    assert talisman.mana == (frozenset("UB"),)


def test_a_signet_nets_one_mana():
    assert card("Dimir Signet")["oracle_text"] == "{1}, {T}: Add {U}{B}."
    signet = spell("Dimir Signet", "UB")
    assert signet.ramp == "rock"
    assert signet.mana == (frozenset("UB"),)


def test_rocks_with_one_free_ability_are_unchanged():
    assert spell("Sol Ring").mana == (frozenset(), frozenset())
    assert spell("Arcane Signet", "GW").mana == (frozenset("GW"),)
    assert spell("Mind Stone").mana == (frozenset(),)      # the sacrifice line adds nothing
    assert spell("Llanowar Elves").ramp == "dork"
    assert spell("Llanowar Elves").mana == (frozenset("G"),)


def test_a_later_conditional_ability_does_not_raise_the_count():
    text = card("Fanatic of Rhonas")["oracle_text"]
    assert "{T}: Add {G}.\n" in text and "{T}: Add {G}{G}{G}{G}. Activate only if" in text
    assert spell("Fanatic of Rhonas").mana == (frozenset("G"),)


# --------------------------------------------------------------------------- #
# 2. Rocks that stay tapped give their mana once
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", ["Mana Vault", "Grim Monolith", "Basalt Monolith"])
def test_a_rock_that_does_not_untap_is_marked(name):
    assert "doesn't untap during your untap step" in card(name)["oracle_text"]
    rock = spell(name)
    assert rock.ramp == "rock" and rock.rock_once is True
    assert rock.mana == (frozenset(),) * 3
    assert spell("Sol Ring").rock_once is False


def test_mana_vault_mana_comes_once_in_a_game():
    forest = land("Forest")
    assert LOOKUP("Mana Vault")["mana_cost"] == "{1}"
    vault = gf._classify_spell("Mana Vault", LOOKUP("Mana Vault"), frozenset("G"),
                               staples.classify_role_extended)
    # No spell to spend on: unused mana is the whole pool at end of turn.
    game = gf._play_game([forest] * 10, [forest, vault], None, turns=3)
    assert [r["unused"] for r in game["rows"]] == [3, 2, 3]
    # Sol Ring keeps giving: the Ring's two on turn 1, then 2 + 2, 3 + 2.
    sol_ring = gf._classify_spell("Sol Ring", LOOKUP("Sol Ring"), frozenset("G"),
                                  staples.classify_role_extended)
    ring = gf._play_game([forest] * 10, [forest, sol_ring], None, turns=3)
    assert [r["unused"] for r in ring["rows"]] == [2, 4, 5]


# --------------------------------------------------------------------------- #
# 3. Looting gains no card
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", ["Faithless Looting", "Careful Study", "Frantic Search"])
def test_looting_draws_nothing_in_the_goldfish(name):
    assert "discard" in card(name)["oracle_text"]
    assert spell(name).draws == 0


def test_a_real_draw_spell_still_draws():
    assert spell("Night's Whisper").draws == 2
    assert spell("Sign in Blood").draws == 0   # "target player draws": never was read


# --------------------------------------------------------------------------- #
# 4. An Aura with no land to enchant does not hold the commander back
# --------------------------------------------------------------------------- #

def test_uncastable_utopia_sprawl_does_not_block_the_commander():
    sprawl = spell("Utopia Sprawl", "GW")
    assert sprawl.ramp == "aura" and sprawl.needs_land_type == "forest"
    tower = land("Command Tower")
    assert "forest" not in tower.land_types and "G" in tower.sources
    rhys = LOOKUP("Rhys the Redeemed")
    pips, generic, has_x = gf._parse_cost(rhys["mana_cost"])
    commander = gf._GCard(name="Rhys the Redeemed", pips=pips, generic=generic,
                          has_x=has_x, mv=1.0, is_commander=True)
    plains = land("Plains")
    game = gf._play_game([plains] * 10, [tower, sprawl], commander, turns=3,
                         commander_first=False)
    assert game["commander_cast"] == 1
    assert game["first_ramp"] is None          # no Forest ever arrives


def test_castable_ramp_still_goes_before_the_commander():
    sprawl = spell("Utopia Sprawl", "GW")
    forest = land("Forest")
    rhys = LOOKUP("Rhys the Redeemed")
    pips, generic, has_x = gf._parse_cost(rhys["mana_cost"])
    commander = gf._GCard(name="Rhys the Redeemed", pips=pips, generic=generic,
                          has_x=has_x, mv=1.0, is_commander=True)
    game = gf._play_game([forest] * 10, [forest, sprawl], commander, turns=3,
                         commander_first=False)
    assert game["first_ramp"] == 1 and game["commander_cast"] == 2


# --------------------------------------------------------------------------- #
# 5. "Front // Back" MDFC lands in a deck file
# --------------------------------------------------------------------------- #

def _deck(*lines: str, commander: str = "Trostani, Selesnya's Voice") -> str:
    return "\n".join(["[metadata]", "Name=test", "[Commander]", f"1 {commander}",
                      "[Main]", *lines]) + "\n"


MDFC_DECK = _deck(f"1 {EMERIA}", f"1 {WITCH}", f"1 {OJER_TAQ}",
                  "1 Temple Garden", "20 Forest", "16 Plains")


def test_one_definition_of_an_mdfc_land():
    assert LOOKUP(EMERIA)["layout"] == "modal_dfc"
    assert LOOKUP(OJER_TAQ)["layout"] == "transform"
    for name in (EMERIA, "Emeria's Call", WITCH):
        assert deck_health.is_mdfc_land(name, LOOKUP(name)) is True
        assert gf._is_mdfc_land(name, LOOKUP(name)) is True
    # A transforming card cannot be played as its land face.
    assert deck_health.is_mdfc_land(OJER_TAQ, LOOKUP(OJER_TAQ)) is False
    assert deck_health.is_mdfc_land("Temple Garden", LOOKUP("Temple Garden")) is False


def test_deck_health_counts_mdfc_lands_written_with_both_faces():
    signal = deck_health._mana_health_signal(MDFC_DECK, lookup=LOOKUP)
    assert signal["lands"] == 37
    assert signal["mdfc_spell_fronts"] == 2
    assert signal["effective_lands"] == 38.0
    # The curated-name tile: Emeria's Call is on the list, by front name.
    assert deck_health.count_mdfc_lands(MDFC_DECK) == {"count": 1, "cards": [EMERIA]}


def test_consistency_counts_mdfc_lands_written_with_both_faces():
    stats = consistency.opening_hand_stats(MDFC_DECK, trials=50, lookup=LOOKUP)
    assert stats["land_count"] == 37
    assert stats["mdfc_land_count"] == 2
    front_names = _deck("1 Emeria's Call", "1 Witch Enchanter", f"1 {OJER_TAQ}",
                        "1 Temple Garden", "20 Forest", "16 Plains")
    assert consistency.opening_hand_stats(
        front_names, trials=50, lookup=LOOKUP)["mdfc_land_count"] == 2


# --------------------------------------------------------------------------- #
# 6. Lands that fetch a basic are a source of every colour they can find
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", [
    "Evolving Wilds", "Terramorphic Expanse", "Fabled Passage", "Prismatic Vista",
    "Myriad Landscape",
])
def test_basic_fetch_lands_are_sources_of_the_whole_identity(name):
    assert "basic land card" in LOOKUP(name)["oracle_text"]
    assert land_color_sources(name, {"G", "W"}, LOOKUP) == {"G", "W"}
    assert land_color_sources(name, {"U", "B", "R"}, LOOKUP) == {"U", "B", "R"}


def test_other_lands_keep_their_sources():
    assert land_color_sources("Temple Garden", {"G", "W", "U"}, LOOKUP) == {"G", "W"}
    assert land_color_sources("Command Tower", {"G", "W"}, LOOKUP) == {"G", "W"}
    assert land_color_sources("Forest", {"G", "W"}, LOOKUP) == {"G"}
    # A colourless land that fetches nothing is still no coloured source.
    assert LOOKUP("Ancient Tomb")["produced_mana"] == ["C"]
    assert land_color_sources("Ancient Tomb", {"G", "W"}, LOOKUP) == set()


# --------------------------------------------------------------------------- #
# 7. Two commanders: both identities, both curve turns
# --------------------------------------------------------------------------- #

PARTNER_DECK = "\n".join([
    "[metadata]", "Name=test", "[Commander]",
    "1 Haldan, Avid Arcanist", "1 Pako, Arcane Retriever",
    "[Main]", "1 Command Tower", "1 Evolving Wilds", "12 Island", "12 Mountain",
    "12 Forest", "60 Wastes"]) + "\n"


def test_partner_identities_are_united():
    assert LOOKUP("Haldan, Avid Arcanist")["color_identity"] == ["U"]
    assert LOOKUP("Pako, Arcane Retriever")["color_identity"] == ["G", "R"]
    commanders, identity = consistency._resolve_commanders(PARTNER_DECK, None, LOOKUP)
    assert identity == {"U", "R", "G"}
    assert [(c["name"], c["mana_value"], c["turn"]) for c in commanders] == [
        ("Haldan, Avid Arcanist", 3.0, 3), ("Pako, Arcane Retriever", 5.0, 5)]
    built = consistency._build_deck(PARTNER_DECK, identity, LOOKUP)
    sources = {c.name: c.sources for c in built["cards"]}
    assert sources["Command Tower"] == frozenset("URG")
    assert sources["Evolving Wilds"] == frozenset("URG")


def test_each_commander_gets_its_own_curve_number():
    stats = consistency.opening_hand_stats(PARTNER_DECK, trials=300, lookup=LOOKUP)
    assert stats["commander"] == "Haldan, Avid Arcanist"
    assert stats["commander_turn"] == 3
    haldan, pako = stats["commanders"]
    assert (haldan["name"], haldan["turn"]) == ("Haldan, Avid Arcanist", 3)
    assert (pako["name"], pako["turn"]) == ("Pako, Arcane Retriever", 5)
    assert haldan["on_play"] == stats["on_play"]["p_commander_on_curve"]
    # Pako needs five lands and both red and green: harder than Haldan.
    assert 0.0 < pako["on_play"] < haldan["on_play"]
    assert pako["on_play"] <= pako["on_draw"]
    report = consistency.format_consistency_report(stats)
    assert "Commander: Pako, Arcane Retriever  (mana value 5)" in report
    assert "    Pako, Arcane Retriever" in report


def test_a_single_commander_is_one_entry():
    stats = consistency.opening_hand_stats(MDFC_DECK, trials=50, lookup=LOOKUP)
    assert [c["name"] for c in stats["commanders"]] == ["Trostani, Selesnya's Voice"]
    assert stats["commanders"][0]["on_play"] == stats["on_play"]["p_commander_on_curve"]


# --------------------------------------------------------------------------- #
# 8. "Exile target": not your own flicker, not a graveyard card
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", ["Cloudshift", "Ephemerate", "Essence Flux"])
def test_a_flicker_of_your_own_creature_is_not_removal(name):
    assert card(name)["oracle_text"].startswith("Exile target creature you control, then return")
    assert role(name) != "removal"
    assert "creature_removal" not in interaction(name)


@pytest.mark.parametrize("name", ["Scavenging Ooze", "Cremate", "Withered Wretch"])
def test_exiling_a_graveyard_card_is_graveyard_hate_not_removal(name):
    assert "card from a graveyard" in card(name)["oracle_text"]
    assert role(name) != "removal"
    assert interaction(name) == {"graveyard_hate"}


@pytest.mark.parametrize("name", [
    "Swords to Plowshares", "Path to Exile", "Anguished Unmaking", "Banishing Light"])
def test_exile_of_a_permanent_is_still_removal(name):
    assert role(name) == "removal"
    assert "creature_removal" in interaction(name)


# --------------------------------------------------------------------------- #
# 9. Damage to players and an exiled graveyard answer no permanent
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name, phrase", [
    ("Lava Spike", "deals 3 damage to target player or planeswalker"),
    ("Blightning", "deals 3 damage to target player or planeswalker"),
    ("Boros Charm", "deals 4 damage to target player or planeswalker"),
])
def test_burn_aimed_at_a_player_is_not_removal(name, phrase):
    assert phrase in card(name)["oracle_text"]
    assert role(name) != "removal"


@pytest.mark.parametrize("name, phrase", [
    ("Lightning Bolt", "deals 3 damage to any target"),
    ("Incendiary Command", "deals 2 damage to each creature"),
])
def test_burn_that_can_hit_a_creature_is_still_counted(name, phrase):
    assert phrase in card(name)["oracle_text"]
    assert role(name) in ("removal", "wipe")


@pytest.mark.parametrize("name, phrase", [
    ("Flame Rift", "deals 4 damage to each player."),
    ("Descent into Avernus", "deals X damage to each player,"),
    ("Soul-Guide Lantern", "Exile each opponent's graveyard."),
    ("Espers to Magicite", "Exile each opponent's graveyard."),
])
def test_damage_to_players_and_graveyard_exile_are_not_wipes(name, phrase):
    assert phrase in card(name)["oracle_text"]
    assert role(name) != "wipe"
    assert "board_wipe" not in interaction(name)


def test_graveyard_exile_is_still_graveyard_hate():
    assert "graveyard_hate" in interaction("Soul-Guide Lantern")
    assert "graveyard_hate" in interaction("Espers to Magicite")


@pytest.mark.parametrize("name, phrase", [
    ("Earthquake", "deals X damage to each creature without flying and each player"),
    ("Slagstorm", "deals 3 damage to each creature"),
    ("Blasphemous Act", "deals 13 damage to each creature"),
    ("Farewell", "Exile all creatures"),
])
def test_wipes_that_clear_a_board_are_still_wipes(name, phrase):
    assert phrase in card(name)["oracle_text"]
    assert role(name) == "wipe"
    assert "board_wipe" in interaction(name)


# --------------------------------------------------------------------------- #
# 10. A mana rock that can be cashed in for a card is ramp
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", ["Mind Stone", "Commander's Sphere", "Hedron Archive"])
def test_a_tap_for_mana_artifact_is_ramp_not_draw(name):
    text = card(name)["oracle_text"]
    assert "{T}: Add" in text and "Sacrifice this artifact: Draw" in text
    assert role(name) == "ramp"
    assert staples.classify_role_extended(text, card(name)["type_line"]) == "ramp"


@pytest.mark.parametrize("name", ["The Great Henge", "Coveted Jewel", "Dragon's Hoard"])
def test_a_mana_artifact_that_draws_without_being_sacrificed_is_draw(name):
    """Owner decision 2026-12-28: read the card. The Great Henge draws on
    every creature, Coveted Jewel draws three on entering, Dragon's Hoard
    draws for a counter; only a rock cashed in once (Mind Stone) is ramp."""
    c = card(name)
    assert "{T}: Add" in c["oracle_text"]
    assert role(name) == "draw"
    assert staples.classify_role_extended(c["oracle_text"], c["type_line"]) == "draw"


def test_draw_artifacts_without_a_mana_ability_stay_draw():
    assert role("Skullclamp") == "draw"
    assert role("Soul-Guide Lantern") == "draw"


# --------------------------------------------------------------------------- #
# 11. A card is a land when its FRONT face is one
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name, type_line, expected", [
    (EMERIA, "Sorcery // Land", "protection"),
    (WITCH, "Creature — Human Warlock // Land", "removal"),
    # "other" until 2027-01-01. Its front face reads "look at the top
    # four cards of your library. You may reveal a creature card from
    # among them and put it into your hand": a card from the top of the
    # library to your hand, which the owner counts as draw. Still not a
    # land and not ramp (that is the point of this test).
    ("Growing Rites of Itlimoc // Itlimoc, Cradle of the Sun",
     "Legendary Enchantment // Legendary Land", "draw"),
])
def test_spell_front_cards_keep_their_role(name, type_line, expected):
    c = LOOKUP(name) or card(name)
    assert c["type_line"] == type_line
    assert staples.classify_role(c["oracle_text"], c["type_line"]) == expected
    assert staples.classify_role_extended(c["oracle_text"], c["type_line"]) != "land"


def test_the_back_face_land_text_is_not_read_as_ramp():
    emeria = LOOKUP(EMERIA)
    assert "{T}: Add {W}." in emeria["oracle_text"].split("\n//\n")[1]
    assert staples.classify_role(emeria["oracle_text"], emeria["type_line"]) != "ramp"


def test_real_lands_are_still_lands():
    garden = LOOKUP("Temple Garden")
    assert staples.classify_role(garden["oracle_text"], garden["type_line"]) == "land"
    assert staples.classify_role_extended(garden["oracle_text"], garden["type_line"]) == "land"
    wilds = LOOKUP("Evolving Wilds")
    assert staples.classify_role(wilds["oracle_text"], wilds["type_line"]) == "ramp"


def test_corpus_profile_counts_spell_front_cards_as_spells():
    facts = corpus_themes._facts(
        [(1, EMERIA), (1, WITCH), (1, "Temple Garden"), (3, "Forest")], LOOKUP)
    assert facts["land_count"] == 4
    assert facts["role_counts"] == {"protection": 1, "removal": 1}
    assert facts["tribes"] == {"Human": 1, "Warlock": 1}


# --------------------------------------------------------------------------- #
# 12. A first name that is the card's own creature type is not an alias
# --------------------------------------------------------------------------- #

def test_sliver_hivelord_reads_as_a_sliver_commander():
    hivelord = LOOKUP("Sliver Hivelord")
    assert hivelord["type_line"] == "Legendary Creature — Sliver"
    assert cr.normalise(hivelord).startswith("sliver creatures you control have indestructible")
    reading = cr.read_commander(hivelord, "Sliver Hivelord")
    assert reading.understood
    assert reading.types == ("Sliver",) and reading.unread == ()


def test_a_first_name_that_is_not_a_subtype_is_still_an_alias():
    rhys = LOOKUP("Rhys the Redeemed")
    assert "Rhys" not in rhys["type_line"].split("—")[1]
    assert "rhys" not in cr.normalise(rhys)
    trostani = LOOKUP("Trostani, Selesnya's Voice")
    assert "trostani" not in cr.normalise(trostani)


# --------------------------------------------------------------------------- #
# 13. "Exile all artifacts / enchantments" answers them
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", ["Farewell", "Merciless Eviction"])
def test_exile_all_is_an_artifact_and_enchantment_answer(name):
    text = card(name)["oracle_text"]
    assert "Exile all artifacts." in text and "Exile all enchantments." in text
    assert {"artifact_enchantment", "board_wipe"} <= interaction(name)
