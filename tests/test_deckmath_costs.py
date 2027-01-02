"""Round-5 deck-maths fixes: casting costs, payment, and the two hand
simulations (DM-07, DM-08, DM-09, DM-11, DM-13, DM-14, DM-15).

Card data is real (``_deckmath_fixture``)."""
from __future__ import annotations

import pytest

from commander_builder import consistency, goldfish as gf, mana_cost
from commander_builder.deck_builder_manabase import (
    _parse_cost,
    karsten_sources,
    manabase_report,
    pip_stats,
)
from commander_builder.staples import classify_role_extended

from ._deckmath_fixture import card, lookup

ALL = frozenset("WUBRG")


# --- the shared cost reader ------------------------------------------------

@pytest.mark.parametrize("name, cost, mv, pips", [
    # adventure: Scryfall's top-level cost holds BOTH halves
    ("Murderous Rider", "{1}{B}{B}", 3.0, {"B": 2}),
    ("Brazen Borrower", "{1}{U}{U}", 3.0, {"U": 2}),
    ("Bonecrusher Giant", "{2}{R}", 3.0, {"R": 1}),
    ("Lovestruck Beast", "{2}{G}", 3.0, {"G": 1}),
    # split card: the front half is what the curve sees
    ("Fire // Ice", "{1}{R}", 2.0, {"R": 1}),
    # modal / transforming double-faced: cost only on the front face
    ("Sephiroth, Fabled SOLDIER", "{2}{B}", 3.0, {"B": 1}),
    ("Esika, God of the Tree", "{1}{G}{G}", 3.0, {"G": 2}),
    ("Valki, God of Lies", "{1}{B}", 2.0, {"B": 1}),
    ("Bala Ged Recovery", "{2}{G}", 3.0, {"G": 1}),
])
def test_front_face_cost(name, cost, mv, pips):
    front = mana_cost.front_mana_cost(card(name))
    assert front == cost
    assert _parse_cost(front) == (pips, mv)
    assert mana_cost.mana_value(front) == mv


def test_murderous_rider_raw_cost_is_the_two_halves():
    # The defect's input: both halves in one string, cmc 3.
    rider = card("Murderous Rider")
    assert rider["mana_cost"] == "{1}{B}{B} // {1}{B}{B}" and rider["cmc"] == 3.0
    assert _parse_cost(rider["mana_cost"]) == ({"B": 2}, 3.0)


def test_symbol_rules():
    # {2/W} is worth 2 (Spectral Procession is a six-drop, not a three).
    procession = card("Spectral Procession")["mana_cost"]
    assert procession == "{2/W}{2/W}{2/W}"
    assert mana_cost.mana_value(procession) == 6.0
    assert _parse_cost(procession) == ({"W": 3}, 6.0)
    assert mana_cost.payment_cost(procession) == ((frozenset("W"),) * 3, 0, False)
    # hybrid: one pip, either colour; the fixing signal counts both.
    rhys = card("Rhys the Redeemed")["mana_cost"]
    assert rhys == "{G/W}"
    assert mana_cost.payment_cost(rhys) == ((frozenset("GW"),), 0, False)
    assert _parse_cost(rhys) == ({"W": 1, "G": 1}, 1.0)
    # Phyrexian: mana value 1 each, no colour demanded (life can pay).
    dismember = card("Dismember")["mana_cost"]
    assert dismember == "{1}{B/P}{B/P}"
    assert mana_cost.mana_value(dismember) == 3.0
    assert mana_cost.payment_cost(dismember) == ((), 3, False)
    # X is 0 off the stack.
    assert mana_cost.mana_value("{X}{X}{G}") == 1.0
    assert mana_cost.payment_cost("{X}{X}{G}") == ((frozenset("G"),), 0, True)
    assert mana_cost.front_mana_cost(None) == ""


def test_karsten_demand_of_an_adventure_card():
    stats = pip_stats(["Murderous Rider"], lookup)
    assert stats.table_scored == 1 and stats.fallback_scored == 0
    # BB three-drop: 28 sources (it read as BBBB at six mana: 36).
    assert stats.table_demands["B"] == (28, "Murderous Rider", 3, 2)
    assert karsten_sources(3, 2) == 28 and karsten_sources(6, 4) == 36
    assert pip_stats(["Bonecrusher Giant"], lookup).table_demands["R"][0] == 18


def test_double_faced_cards_count_in_pip_and_curve_math():
    for name, colour in [("Sephiroth, Fabled SOLDIER", "B"),
                         ("Esika, God of the Tree", "G"),
                         ("Valki, God of Lies", "B")]:
        stats = pip_stats([name], lookup)
        assert (stats.table_scored, stats.fallback_scored) == (1, 0), name
        assert colour in stats.table_demands, name
    assert pip_stats(["Esika, God of the Tree"], lookup).avg_mana_value == 3.0


def test_manabase_report_black_target_with_murderous_rider():
    deck = ("[Commander]\n1 Sephiroth, Fabled SOLDIER\n[Main]\n"
            "1 Murderous Rider\n30 Swamp\n")
    black = manabase_report(deck, lookup=lookup)["per_color"]["B"]
    assert black["target"] == 28
    assert black["sources"] == 30 and black["deficit"] == 0


# --- consistency: hybrid pips, multiplayer draw ----------------------------

def _deck(commander, lands, filler="Grizzly Bears"):
    count = sum(n for n, _ in lands)
    body = "".join(f"{n} {name}\n" for n, name in lands)
    return f"[Commander]\n1 {commander}\n[Main]\n{body}{99 - count} {filler}\n"


@pytest.mark.parametrize("lands", [
    [(20, "Plains"), (20, "Forest")], [(40, "Plains")], [(40, "Forest")]])
def test_rhys_the_redeemed_is_castable_on_curve(lands):
    stats = consistency.opening_hand_stats(
        _deck("Rhys the Redeemed", lands), lookup=lookup, trials=2000, seed=1)
    assert stats["commander_mana_value"] == 1.0
    # A one-drop with 40 lands: it read 0.0 when {G/W} meant G AND W.
    assert stats["p_commander_on_curve"] > 0.9


def test_hybrid_pips_match_either_colour():
    plains, forest, mountain = frozenset("W"), frozenset("G"), frozenset("R")
    rhys = mana_cost.payment_cost(card("Rhys the Redeemed")["mana_cost"])[0]
    assert consistency._pips_payable(rhys, [plains]) is True
    assert consistency._pips_payable(rhys, [forest]) is True
    assert consistency._pips_payable(rhys, [mountain]) is False
    # Wort, the Raidmother {4}{R/G}{R/G}: any two red-or-green sources.
    wort = mana_cost.payment_cost(card("Wort, the Raidmother")["mana_cost"])[0]
    assert wort == (frozenset("RG"),) * 2
    assert consistency._pips_payable(wort, [mountain, mountain]) is True
    assert consistency._pips_payable(wort, [forest, mountain]) is True
    assert consistency._pips_payable(wort, [mountain, plains]) is False
    # the older (colour, count) spelling still works
    assert consistency._pips_payable((("W", 1), ("G", 1)), [plains, forest])


def test_wort_needs_two_red_or_green_not_two_of_each():
    deck = _deck("Wort, the Raidmother", [(19, "Mountain"), (19, "Forest")])
    stats = consistency.opening_hand_stats(deck, lookup=lookup, trials=4000, seed=3)
    only_red = consistency.opening_hand_stats(
        _deck("Wort, the Raidmother", [(38, "Mountain")]),
        lookup=lookup, trials=4000, seed=3)
    # Colour is no constraint for {R/G}{R/G} in a red-green deck: the
    # two-colour and the mono-red manabase give the same answer.
    assert stats["p_commander_on_curve"] == only_red["p_commander_on_curve"]
    assert stats["p_commander_on_curve"] > 0.4


def test_headline_numbers_are_the_drawing_ones():
    deck = _deck("Krenko, Mob Boss", [(37, "Mountain")])
    stats = consistency.opening_hand_stats(deck, lookup=lookup, trials=4000, seed=5)
    assert consistency.CONVENTION == "on_draw" == stats["convention"]
    for key in ("p_3_lands_by_t3", "p_5_lands_by_t5", "p_commander_on_curve"):
        assert stats[key] == stats["on_draw"][key]
        assert stats["on_draw"][key] > stats["on_play"][key]
    report = consistency.format_consistency_report(stats)
    assert "quoted on the draw" in report and report.isascii()


# --- goldfish: payment, costs, ramp, shuffle -------------------------------

def _spell(name):
    return gf._classify_spell(name, card(name), ALL, classify_role_extended)


def test_goldfish_payment_does_not_depend_on_land_order():
    charm = _spell("Azorius Charm")                     # {W}{U}
    wu, wb = frozenset("WU"), frozenset("WB")
    assert gf._pay(charm, [wu, wb]) == []
    assert gf._pay(charm, [wb, wu]) == []
    assert gf._pay(charm, [wb, wb]) is None
    # generic is paid from the least flexible sources that are left
    rider = _spell("Murderous Rider")
    assert gf._pay(rider, [ALL, frozenset("B"), frozenset("B"), frozenset()]) == [ALL]


def test_goldfish_reads_front_face_costs():
    giant = _spell("Bonecrusher Giant")
    assert (giant.mv, len(giant.pips), giant.generic) == (3.0, 1, 2)
    rider = _spell("Murderous Rider")
    assert (rider.mv, len(rider.pips), rider.generic) == (3.0, 2, 1)
    assert _spell("Spectral Procession").mv == 6.0
    assert gf._parse_cost("{G/W}") == ((frozenset("GW"),), 0, False)


@pytest.mark.parametrize("name, lands, mana_to_get_them", [
    ("Rampant Growth", 1, 2),
    ("Harrow", 1, 3),              # two lands in, one sacrificed
    ("Roiling Regrowth", 1, 3),
    ("Wayfarer's Bauble", 1, 3),   # {1} to cast, {2} to use
    ("Burnished Hart", 2, 6),      # {3} to cast, {3} to use
    ("Cultivate", 1, 3),           # one to the battlefield, one to hand
])
def test_land_ramp_is_counted_for_what_it_nets(name, lands, mana_to_get_them):
    spell = _spell(name)
    assert spell.ramp == "land"
    assert spell.fetch_count == lands
    assert len(spell.pips) + spell.generic == mana_to_get_them


def test_crop_rotation_is_not_ramp():
    rotation = _spell("Crop Rotation")
    assert not rotation.ramp and rotation.fetch_count == 0
    deck = ("[Commander]\n1 Rhys the Redeemed\n[Main]\n1 Crop Rotation\n"
            "38 Forest\n60 Grizzly Bears\n")
    result = gf.goldfish(deck, lookup=lookup, trials=50, turns=4)
    assert result["not_modelled"]["Crop Rotation"] == (
        "trades a land for a land, no land gained")


def test_gilded_lotus_makes_three():
    lotus = _spell("Gilded Lotus")
    assert lotus.ramp == "rock" and lotus.mana == (ALL, ALL, ALL)
    assert _spell("Sol Ring").mana == (frozenset(), frozenset())
    assert len(_spell("Arcane Signet").mana) == 1


def _growth_deck():
    return ("[Commander]\n1 Rhys the Redeemed\n[Main]\n12 Rampant Growth\n"
            "37 Forest\n50 Grizzly Bears\n")


def test_library_is_shuffled_after_a_land_search():
    result = gf.goldfish(_growth_deck(), lookup=lookup, trials=4000, turns=8, seed=0)
    drops = [row["land_drop_pct"] for row in result["by_turn"]]
    # Unshuffled, the cards above the fetched Forest were known not to be
    # Forests and turn 6 read 39.5%; a shuffled library gives about 55.
    assert drops[5] == pytest.approx(55.5, abs=3.0)
    assert drops[3] == pytest.approx(78.8, abs=3.0)
    assert result["by_turn"][7]["lands"] == pytest.approx(7.5, abs=0.15)
    assert not any(f.startswith("Land drop missed on turn 4") for f in result["flags"])


def test_search_shuffle_is_seeded_and_leaves_other_decks_alone():
    a = gf.goldfish(_growth_deck(), lookup=lookup, trials=300, seed=7)
    b = gf.goldfish(_growth_deck(), lookup=lookup, trials=300, seed=7)
    assert a == b
    # no land search in the deck: the shuffle generator is never drawn on
    plain = ("[Commander]\n1 Rhys the Redeemed\n[Main]\n37 Forest\n"
             "62 Grizzly Bears\n")
    calls = []

    class Spy(gf.random.Random):
        def shuffle(self, x):
            calls.append(1)
            return super().shuffle(x)

    forest = gf._classify_land("Forest", None, ALL, lookup)
    bear = _spell("Grizzly Bears")
    gf._play_game([forest, bear] * 20, [forest] * 3 + [bear] * 4, None, 6,
                  shuffle_rng=Spy(1))
    assert calls == []
    growth = _spell("Rampant Growth")
    gf._play_game([forest, bear] * 20, [forest] * 3 + [growth] * 4, None, 6,
                  shuffle_rng=Spy(1))
    assert calls
    assert gf.goldfish(plain, lookup=lookup, trials=50)["by_turn"]


# --- deck health: channel lands are not modal double-faced cards ------------

def test_channel_lands_are_not_counted_as_mdfc_lands():
    from commander_builder import deck_health
    names = ["Boseiju, Who Endures", "Eiganjo, Seat of the Empire",
             "Otawara, Soaring City", "Sokenzan, Crucible of Defiance",
             "Takenuma, Abandoned Mire", "Argoth, Sanctum of Nature"]
    for name in names:
        record = card(name)
        assert "card_faces" not in record or name.startswith("Argoth")
        assert "Land" in record["type_line"].split("//")[0]
    deck = "[Main]\n" + "".join(f"1 {n}\n" for n in names)
    assert deck_health.count_mdfc_lands(deck) == {"count": 0, "cards": []}
    both = deck + "1 Bala Ged Recovery\n1 Valakut Awakening\n"
    assert deck_health.count_mdfc_lands(both)["count"] == 2
