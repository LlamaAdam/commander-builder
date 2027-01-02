"""goldfish: the deck's opening turns played offline.

Decks: the owner's three Trostani lists (``miku_sim_*_2026-12-20.dck``).
Oracle text: ``oracle_miku_lists_2026-12-20.json`` (Scryfall, capture
lane). Yardstick: ``miku_forge_flow_by_turn_2026-12-19.json``, the
per-turn tables of the 24-game Forge flow run on the same three lists.

The Forge comparison tests pin where the model agrees with the
measurement AND where it does not: a known gap is asserted as a gap, so
closing it (or widening it) shows up as a test change rather than
passing silently.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import goldfish as gf
from commander_builder.oracle_file import lookup_from_files

FIXTURES = Path(__file__).parent / "fixtures"
ORACLE = FIXTURES / "oracle_miku_lists_2026-12-20.json"
DECKS = {key: FIXTURES / f"miku_sim_{key}_2026-12-20.dck" for key in ("current", "batch1", "target")}
FORGE = json.loads((FIXTURES / "miku_forge_flow_by_turn_2026-12-19.json").read_text("utf-8"))["decks"]
TROSTANI = "Trostani, Selesnya's Voice"
GW = frozenset("GW")

LOOKUP = lookup_from_files([ORACLE])


@pytest.fixture(scope="module")
def results() -> dict:
    """Ten turns, 2,000 games, seed 0, default policy, for all three lists."""
    return {key: gf.goldfish(path.read_text("utf-8"), turns=10, lookup=LOOKUP)
            for key, path in DECKS.items()}


def _row(result: dict, turn: int) -> dict:
    return result["by_turn"][turn - 1]


def _forge(key: str, turn: int) -> dict:
    return FORGE[key]["turns"][turn - 1]


def _card(name: str) -> gf._GCard:
    from commander_builder.staples import classify_role_extended
    card = LOOKUP(name)
    assert card is not None, name
    front = card["type_line"].split(" // ")[0].lower()
    if "land" in front or gf._is_mdfc_land(name, card):
        return gf._classify_land(name, card, GW, LOOKUP, "land" not in front)
    return gf._classify_spell(name, card, GW, classify_role_extended)


# --------------------------------------------------------------------------- #
# Reading cards (real oracle text)
# --------------------------------------------------------------------------- #

def test_cost_parser_is_a_payment_model():
    assert gf._parse_cost("{G}{G}{W}{W}") == ((frozenset("G"),) * 2 + (frozenset("W"),) * 2, 0, False)
    # A hybrid symbol is ONE pip either colour pays (Rhys the Redeemed).
    assert gf._parse_cost("{G/W}") == ((frozenset("GW"),), 0, False)
    assert gf._parse_cost("{X}{X}{W}{W}{W}") == ((frozenset("W"),) * 3, 0, True)
    assert gf._parse_cost("{2}{G/W}{G/W}")[1] == 2
    assert gf._parse_cost("") == ((), 0, False)


def test_pay_respects_colours_and_hybrid():
    forest, plains, any_ = frozenset("G"), frozenset("W"), frozenset("GW")
    trostani = gf._GCard(name=TROSTANI, pips=gf._parse_cost("{G}{G}{W}{W}")[0])
    assert gf._pay(trostani, [forest, forest, plains, plains]) == []
    assert gf._pay(trostani, [forest, forest, forest, plains]) is None   # one W short
    assert gf._pay(trostani, [forest, any_, any_, plains]) == []
    rhys = _card("Rhys the Redeemed")
    assert gf._pay(rhys, [plains]) == [] and gf._pay(rhys, [forest]) == []
    assert gf._pay(rhys, [frozenset()]) is None                           # colourless cannot
    sol_ring = _card("Sol Ring")
    # Generic mana is paid from the least flexible source first.
    assert gf._pay(sol_ring, [any_, frozenset()]) == [any_]


@pytest.mark.parametrize("name, count, tapped, to_hand, types, basic_only", [
    ("Cultivate", 1, True, 1, frozenset(), True),
    ("Rampant Growth", 1, True, 0, frozenset(), True),
    ("Nature's Lore", 1, False, 0, frozenset({"forest"}), False),
    ("Farseek", 1, True, 0, frozenset({"plains", "island", "swamp", "mountain"}), False),
    ("Circuitous Route", 2, True, 0, frozenset(), True),
    ("Sakura-Tribe Elder", 1, True, 0, frozenset(), True),
    ("Shared Roots", 1, True, 0, frozenset(), True),
    ("Terramorph", 1, False, 0, frozenset(), True),
])
def test_land_ramp_is_read_from_oracle_text(name, count, tapped, to_hand, types, basic_only):
    card = _card(name)
    assert card.ramp == "land"
    assert (card.fetch_count, card.fetch_tapped, card.fetch_to_hand) == (count, tapped, to_hand)
    assert card.fetch_types == types and card.fetch_basic_only is basic_only


def test_special_ramp_cases():
    assert _card("Terramorph").rebound is True and _card("Cultivate").rebound is False
    # Spree: Dance of the Tumbleweeds costs {1}{G} plus {1} for the land mode.
    dance = _card("Dance of the Tumbleweeds")
    assert dance.ramp == "land" and dance.mv == 3.0
    sol = _card("Sol Ring")
    assert sol.ramp == "rock" and sol.mana == (frozenset(), frozenset())
    assert _card("Arcane Signet").mana == (GW,)
    assert _card("Llanowar Elves").ramp == "dork" and _card("Llanowar Elves").mana == (frozenset("G"),)
    assert _card("Birds of Paradise").mana == (GW,)
    assert _card("Wild Growth").ramp == "aura" and _card("Wild Growth").needs_land_type == ""
    assert _card("Utopia Sprawl").needs_land_type == "forest"
    assert _card("Mirari's Wake").ramp == "doubler"
    # A mana ability of a TOKEN the card makes is not the card's own.
    assert _card("Kwia Vigorbloom").ramp == ""
    # Not ramp: a tutor, a token maker with a tap ability, opponent's land (Path).
    for name in ("Eladamri's Call", "Rhys the Redeemed", "Path to Exile", "Finale of Devastation"):
        assert _card(name).ramp == "", name


def test_lands_tapped_untapped_and_fetch():
    assert _card("Temple of Plenty").enters_tapped is True
    assert _card("Krosan Verge").enters_tapped is True
    # Conditional tapped lands are treated as untapped (documented optimism).
    for name in ("Fortified Village", "Sunpetal Grove", "Canopy Vista", "Temple Garden"):
        assert _card(name).enters_tapped is False, name
    passage = _card("Fabled Passage")
    assert passage.enters_tapped is True and passage.sources == GW
    assert _card("Windswept Heath").enters_tapped is False
    assert _card("Temple Garden").land_types == frozenset({"forest", "plains"})


def test_mdfc_lands_and_transforming_cards():
    emeria = _card("Emeria's Call // Emeria, Shattered Skyclave")
    assert emeria.is_land and emeria.mdfc
    witch = _card("Witch Enchanter // Witch-Blessed Meadow")
    assert witch.is_land and witch.mdfc
    # Ojer Taq TRANSFORMS into a land; it cannot be played as one.
    ojer = _card("Ojer Taq, Deepest Foundation // Temple of Civilization")
    assert not ojer.is_land and ojer.mv == 6.0


def test_held_cards_are_reactive_instants_and_sorceries_only(results):
    assert results["current"]["held_cards"] == [
        "Akroma's Will", "Break Down", "Grand Crescendo", "Heroic Intervention",
        "Hour of Reckoning", "Path to Exile", "Rootborn Defenses", "Sundering Growth",
        "Swords to Plowshares"]
    # Permanents the role classifier files under removal / protection are cast.
    for name in ("Aura Shards", "Mondrak, Glory Dominus", "Elspeth, Storm Slayer"):
        assert _card(name).held is False, name


def test_one_shot_draw_only():
    assert _card("Shamanic Revelation").draws == 0          # "for each": not modelled
    assert _card("Elemental Bond").draws == 0               # repeatable: not modelled
    assert _card("Garruk's Uprising").draws == 0            # conditional enters trigger


def test_recognised_ramp_per_list(results):
    assert results["current"]["ramp_cards"] == {
        "land": ["Cultivate", "Farseek", "Nature's Lore", "Sakura-Tribe Elder"],
        "rock": ["Sol Ring"],
        "dork": ["Avacyn's Pilgrim", "Birds of Paradise", "Fanatic of Rhonas", "Llanowar Elves"],
        "doubler": ["Mirari's Wake", "Vorinclex, Voice of Hunger"],
    }
    target = results["target"]["ramp_cards"]
    assert len(target["land"]) == 9 and target["aura"] == ["Utopia Sprawl", "Wild Growth"]
    assert (results["current"]["land_count"], results["current"]["ramp_count"]) == (35, 11)
    assert (results["target"]["land_count"], results["target"]["ramp_count"]) == (35, 16)
    for r in results.values():
        assert r["deck_size"] == 99 and r["lookup_failures"] == 0


def test_not_modelled_effects_are_listed(results):
    nm = results["target"]["not_modelled"]
    assert nm["Exalted Sunborn"] == "alternative or reduced cost"          # warp
    assert nm["Flawless Maneuver"] == "alternative or reduced cost"
    assert nm["Elemental Bond"] == "repeatable or scaling card draw"
    assert results["current"]["not_modelled"]["Prosperous Innkeeper"] == "one-shot mana"


# --------------------------------------------------------------------------- #
# The simulation
# --------------------------------------------------------------------------- #

def test_same_seed_same_result_and_seed_matters():
    text = DECKS["current"].read_text("utf-8")
    a = gf.goldfish(text, trials=300, seed=7, lookup=LOOKUP)
    b = gf.goldfish(text, trials=300, seed=7, lookup=LOOKUP)
    c = gf.goldfish(text, trials=300, seed=8, lookup=LOOKUP)
    assert a == b and a != c
    json.dumps(a)


def test_structural_invariants(results):
    for r in results.values():
        rows = r["by_turn"]
        assert [row["turn"] for row in rows] == list(range(1, 11))
        assert rows[0]["lands"] <= 1.05                      # one land drop on turn 1
        for prev, row in zip(rows, rows[1:]):
            assert row["lands"] >= prev["lands"]             # lands never leave
            assert row["commander_cast_pct"] >= prev["commander_cast_pct"]
        for row in rows:
            assert row["mana_available"] == pytest.approx(row["mana_spent"] + row["mana_unused"], abs=0.002)
            assert 0 <= row["hand"] <= gf.MAX_HAND
            assert row["hand_lands"] + row["hand_held"] <= row["hand"] + 1e-9
        # Turn 1: seven cards (less mulligans) + a draw - a land - any one-drop.
        assert 6.0 < rows[0]["hand"] < 7.0
        timing = r["commander_timing"]
        assert timing["curve_turn"] == 4
        assert timing["p_curve_with_followup"] <= timing["p_cast_by_curve"] <= timing["p_cast_by_curve_plus_1"]
        assert r["p_ramp_by_turn_2"] <= r["p_ramp_by_turn_3"]


def test_a_deck_with_no_ramp_is_exactly_one_land_per_drop():
    """36 Forests and 63 four-mana creatures: lands on the battlefield is
    the number of land drops made, and nothing is cast before turn 4."""
    deck = f"[Commander]\n1 {TROSTANI}\n[Main]\n36 Forest\n63 Seedborn Muse\n"
    # (Not a legal deck; the model does not check legality.)
    r = gf.goldfish(deck, turns=5, trials=400, lookup=LOOKUP)
    assert r["ramp_count"] == 0 and r["land_count"] == 36
    drops = 0.0
    for row in r["by_turn"]:
        drops += row["land_drop_pct"] / 100.0
        assert row["lands"] == pytest.approx(drops, abs=0.005)
    assert [row["spells"] for row in r["by_turn"][:4]] == [0, 0, 0, 0]
    # Mono-green lands never make {W}: Trostani is never cast.
    assert r["by_turn"][-1]["commander_cast_pct"] == 0.0


def test_the_ramp_before_commander_policy_trades_commander_speed_for_lands():
    text = DECKS["target"].read_text("utf-8")
    first = gf.goldfish(text, turns=8, trials=1000, lookup=LOOKUP)
    ramp = gf.goldfish(text, turns=8, trials=1000, lookup=LOOKUP, commander_first=False)
    assert first["policy"] == "commander first" and ramp["policy"] == "ramp before commander"
    assert ramp["commander_timing"]["avg_first_cast_turn"] > first["commander_timing"]["avg_first_cast_turn"] + 0.3
    assert _row(ramp, 4)["lands"] > _row(first, 4)["lands"] + 0.1


def test_outage_contract_and_unresolved_cards():
    assert gf.goldfish("", lookup=LOOKUP) is None
    assert gf.goldfish("[Main]\n1 No Such Card\n1 Other Missing Card\n1 Forest\n", lookup=LOOKUP) is None
    text = DECKS["current"].read_text("utf-8").replace("1 Sol Ring", "1 Card That Does Not Exist")
    r = gf.goldfish(text, trials=200, lookup=LOOKUP)
    assert r["lookup_failures"] == 1 and r["deck_size"] == 99
    assert "pessimistic" in gf.format_report(r)
    # An unresolvable commander: timing is not measured rather than guessed.
    r = gf.goldfish(DECKS["current"].read_text("utf-8"), commander="No Such Commander",
                    trials=200, lookup=LOOKUP)
    assert r["commander_timing"] is None
    assert "timing not measured" in gf.format_report(r)


def test_turns_and_trials_are_clamped():
    text = DECKS["current"].read_text("utf-8")
    r = gf.goldfish(text, turns=99, trials=50, lookup=LOOKUP)
    assert r["turns"] == gf.MAX_TURNS and len(r["by_turn"]) == gf.MAX_TURNS
    assert gf.goldfish(text, turns=0, trials=0, lookup=LOOKUP)["turns"] == 1


# --------------------------------------------------------------------------- #
# Against the Forge flow run of 2026-12-19 (24 games per list)
# --------------------------------------------------------------------------- #

def test_forge_fixture_is_the_run_the_findings_quote():
    """FLOW_FINDINGS.md: lands at turn 5 were 4.67 / 4.79 / 6.00; commander
    first cast 5.95 / 6.22 / 5.00."""
    assert [_forge(k, 5)["lands"] for k in ("current", "batch1", "target")] == [4.67, 4.79, 6.0]
    assert [FORGE[k]["commander_first_cast"]["avg_turn"] for k in ("current", "batch1", "target")] == [5.95, 6.22, 5.0]
    assert all(_forge(k, 1)["games"] == 24 for k in FORGE)


@pytest.mark.parametrize("key", ["current", "batch1"])
def test_lands_match_forge_through_turn_six_for_the_owners_lists(results, key):
    """AGREES: within 0.16 of a land on every turn 1-6."""
    for turn in range(1, 7):
        assert _row(results[key], turn)["lands"] == pytest.approx(_forge(key, turn)["lands"], abs=0.16), turn


@pytest.mark.parametrize("key", ["current", "batch1", "target"])
def test_early_land_drops_match_forge(results, key):
    """AGREES: the share of games making the land drop on turns 1-3 is
    within 6 points (Forge: 24 games, so one game is 4 points)."""
    for turn in (1, 2, 3):
        assert _row(results[key], turn)["land_drop_pct"] == pytest.approx(
            _forge(key, turn)["land_pct"], abs=6.0), turn


def test_target_list_is_ahead_but_by_less_than_forge_measured(results):
    """PARTLY AGREES. The model puts the target list ahead of Current on
    lands from turn 2 (right direction), but by 0.46 at turn 5 where
    Forge measured 1.33: it under-predicts the target list by 0.6 to
    0.9 of a land on turns 4-6. Pinned as a gap."""
    for turn in (2, 3, 4, 5, 6):
        assert _row(results["target"], turn)["lands"] > _row(results["current"], turn)["lands"] + 0.1
    model_gap = _row(results["target"], 5)["lands"] - _row(results["current"], 5)["lands"]
    forge_gap = _forge("target", 5)["lands"] - _forge("current", 5)["lands"]
    assert model_gap == pytest.approx(0.46, abs=0.06) and forge_gap == pytest.approx(1.33, abs=0.01)
    for turn in (4, 5, 6):
        short = _forge("target", turn)["lands"] - _row(results["target"], turn)["lands"]
        assert 0.5 < short < 1.0, (turn, short)
    assert results["target"]["p_ramp_by_turn_3"] > results["current"]["p_ramp_by_turn_3"] + 8


def test_commander_timing_is_not_what_forge_measured(results):
    """DISAGREES, and should: the lists can cast a four-mana commander on
    turn 4 (model 3.97-4.09); Forge's stock pilot cast it on turn 5-6.
    The 2026-12-20 Forge AI work traced that to the AI's play order, not
    to the lists."""
    for key in ("current", "batch1", "target"):
        model = results[key]["commander_timing"]["avg_first_cast_turn"]
        assert 3.9 < model < 4.2
        assert FORGE[key]["commander_first_cast"]["avg_turn"] - model > 0.9


def test_late_turns_are_outside_what_the_model_explains(results):
    """DISAGREES. Batch 1 held 3.8 cards with 1.5 mana unused at turn 9 in
    Forge; the model, which sees the same 35 lands and 11 ramp cards in
    Current and Batch 1, gives the two lists the same numbers."""
    cur, b1 = _row(results["current"], 9), _row(results["batch1"], 9)
    assert cur["hand"] == pytest.approx(b1["hand"], abs=0.15)
    assert cur["mana_unused"] == pytest.approx(b1["mana_unused"], abs=0.3)
    assert _forge("batch1", 9)["hand"] - b1["hand"] > 1.0
    assert b1["mana_unused"] - _forge("batch1", 9)["unused"] > 3.0
    # Current and Target at turn 9 happen to land near Forge (unused mana
    # within about one, hand within 0.6 of a card; the target list's hand
    # moved from 2.1 to 1.9 when a land search started shuffling the
    # library, because it then keeps drawing lands it plays).
    for key in ("current", "target"):
        assert _row(results[key], 9)["mana_unused"] == pytest.approx(_forge(key, 9)["unused"], abs=1.2)
        assert _row(results[key], 9)["hand"] == pytest.approx(_forge(key, 9)["hand"], abs=0.6)


# --------------------------------------------------------------------------- #
# Flags, comparison, output
# --------------------------------------------------------------------------- #

def test_flags(results):
    # The target list (35 lands, 15 land-search spells) used to be flagged
    # "Land drop missed on turn 4 in 27.5% of games": the library was not
    # shuffled after a search, so the cards left on top were known not to
    # be basics. Shuffled, it misses 24%, under the 25% flag line.
    six = gf.goldfish(DECKS["target"].read_text("utf-8"), lookup=LOOKUP)
    assert six["flags"] == []
    assert six["by_turn"][3]["land_drop_pct"] == pytest.approx(76.0, abs=0.05)
    starved = f"[Commander]\n1 {TROSTANI}\n[Main]\n28 Forest\n71 Craterhoof Behemoth\n"
    assert any(f.startswith("Land drop missed on turn 4")
               for f in gf.goldfish(starved, lookup=LOOKUP, trials=300)["flags"])
    assert gf.goldfish(DECKS["current"].read_text("utf-8"), lookup=LOOKUP)["flags"] == []
    assert any(f.startswith("Runs out of things to cast by turn 7") for f in results["current"]["flags"])
    # A deck that cannot cast its commander or anything early is flagged for both.
    deck = f"[Commander]\n1 {TROSTANI}\n[Main]\n30 Forest\n69 Craterhoof Behemoth\n"
    flagged = gf.goldfish(deck, turns=6, trials=300, lookup=LOOKUP)["flags"]
    assert any("No spell cast in the first three turns" in f for f in flagged)
    assert any("is not cast by turn 5" in f for f in flagged)
    assert gf.flags(None) == []


def test_compare_and_formatting(results):
    diff = gf.compare(results["current"], results["target"])
    assert diff["by_turn"][4]["lands"]["delta"] == pytest.approx(0.46, abs=0.06)
    assert diff["p_ramp_by_turn_3"]["after"] > diff["p_ramp_by_turn_3"]["before"]
    text = gf.format_comparison(diff, before="Current", after="Target")
    assert "Current  ->  Target" in text and "noise" in text
    assert gf.compare(None, results["target"]) is None
    assert "could not be measured" in gf.format_comparison(None)
    report = gf.format_report(results["current"], title="Miku Current")
    for needle in ("Goldfish - Miku Current", "not a prediction of a real game", "By turn",
                   "Ramp the model recognised", "Held, never cast (9)", "Not modelled"):
        assert needle in report
    assert "nothing to measure" in gf.format_report(None)


def test_cli(capsys, tmp_path):
    base = [str(DECKS["current"]), "--oracle-json", str(ORACLE), "--cache-only", "--trials", "200"]
    assert gf.main(base) == 0
    assert "Goldfish - miku_sim_current_2026-12-20" in capsys.readouterr().out
    assert gf.main(base + ["--compare", str(DECKS["target"]), "--json", "--turns", "8"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert set(doc) == {"before", "after", "diff"} and len(doc["before"]["by_turn"]) == 8
    assert gf.main(base + ["--ramp-before-commander", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["policy"] == "ramp before commander"
    assert gf.main(base + ["--turns", "11"]) == 2
    assert gf.main(base + ["--trials", "0"]) == 2
    assert gf.main([str(tmp_path / "missing.dck"), "--cache-only"]) == 2
    empty = tmp_path / "empty.dck"
    empty.write_text("[Main]\n", "utf-8")
    assert gf.main([str(empty), "--cache-only"]) == 1
    capsys.readouterr()


# --------------------------------------------------------------------------- #
# Opt-in only
# --------------------------------------------------------------------------- #

def test_is_enabled(monkeypatch):
    monkeypatch.delenv(gf.ENV_VAR, raising=False)
    assert gf.is_enabled() is False
    monkeypatch.setenv(gf.ENV_VAR, "1")
    assert gf.is_enabled() is True


def test_judge_prompt_is_unchanged_without_the_opt_in(monkeypatch):
    from commander_builder import _deck_judge_prompt as jp
    from commander_builder import commander_reading as cr
    a, b = DECKS["current"].read_text("utf-8"), DECKS["batch1"].read_text("utf-8")
    monkeypatch.delenv(gf.ENV_VAR, raising=False)
    monkeypatch.delenv(cr.ENV_VAR, raising=False)
    off = jp.build_judge_prompt(deck_a_text=a, deck_b_text=b, lookup=LOOKUP)
    assert "OPENING TURNS" not in off and jp._goldfish_block(a, b, LOOKUP) == ""
    monkeypatch.setenv(gf.ENV_VAR, "1")
    on = jp.build_judge_prompt(deck_a_text=a, deck_b_text=b, lookup=LOOKUP)
    block = jp._goldfish_block(a, b, LOOKUP)
    assert block and on.replace(block, "") == off
    assert "not a game result" in block
    # Same seed per deck: swapping the order swaps the two sub-blocks and nothing else.
    swapped = jp._goldfish_block(b, a, LOOKUP)
    part_a = block.split("DECK A\n")[1].split("DECK B\n")[0]
    part_b = block.split("DECK B\n")[1]
    assert swapped.split("DECK A\n")[1].split("DECK B\n")[0] == part_b
    assert swapped.split("DECK B\n")[1] == part_a
    assert "Miku" not in block and ".dck" not in block


def test_claude_advisor_request_gains_a_key_only_when_opted_in(monkeypatch):
    from commander_builder import _advisor_claude as ac
    from commander_builder import commander_reading as cr
    text = DECKS["current"].read_text("utf-8")
    monkeypatch.setattr(cr, "cache_only_lookup", LOOKUP)
    monkeypatch.delenv(gf.ENV_VAR, raising=False)
    monkeypatch.delenv(cr.ENV_VAR, raising=False)
    assert ac._optional_signals(TROSTANI, set(), text) == {}
    monkeypatch.setenv(gf.ENV_VAR, "1")
    extra = ac._optional_signals(TROSTANI, set(), text)
    assert list(extra) == ["goldfish"]
    payload = extra["goldfish"]
    assert payload["lands_in_deck"] == 35 and len(payload["by_turn"]) == gf.DEFAULT_TURNS
    assert "not a game prediction" in payload["note"]
    assert len(json.dumps(payload)) < 3000
    # Without deck text (names only) there are no basic-land counts: skipped.
    assert ac._optional_signals(TROSTANI, set(), None) == {}


# --------------------------------------------------------------------------- #
# Exact mana statistics (hypergeometric) — 2026-12-26
# --------------------------------------------------------------------------- #
# The owner's real lists in sims/miku/ with the same captured oracle file.

SIM_DIR = Path(__file__).resolve().parents[1] / "sims" / "miku"
SIM_CURRENT = SIM_DIR / "[USER] Miku Current [B3].dck"
SIM_BATCH1 = SIM_DIR / "[USER] Miku Batch1 [B3].dck"


@pytest.fixture(scope="module")
def sim_current() -> dict:
    return gf.goldfish(SIM_CURRENT.read_text("utf-8"), lookup=LOOKUP)


def test_mana_stats_match_a_hand_calculation(sim_current):
    from math import comb

    m = sim_current["mana_stats"]
    # The list: 99 cards in the library, 35 of them lands.
    assert (m["deck_size"], m["land_count"], m["nonland_count"]) == (99, 35, 64)
    assert (sim_current["deck_size"], sim_current["land_count"]) == (99, 35)
    hand = {row["lands"]: row["p"] for row in m["opening_hand"]["land_distribution"]}
    # P(exactly 2 lands in 7) = C(35,2) * C(64,5) / C(99,7)
    #   = 595 * 7,624,512 / 14,887,031,544 = 0.3047
    assert comb(35, 2) == 595 and comb(64, 5) == 7_624_512 and comb(99, 7) == 14_887_031_544
    assert hand[2] == round(595 * 7_624_512 / 14_887_031_544, 4) == 0.3047
    # P(no land in 7) = C(64,7) / C(99,7) = 621,216,192 / 14,887,031,544 = 0.0417
    assert hand[0] == round(comb(64, 7) / comb(99, 7), 4) == 0.0417
    # Mean lands = 7 * 35 / 99 = 245 / 99 = 2.4747
    assert m["opening_hand"]["mean_lands"] == 2.4747
    assert sum(hand.values()) == pytest.approx(1.0, abs=5e-4)
    assert m["opening_hand"]["p_2_to_4_lands"] == pytest.approx(hand[2] + hand[3] + hand[4], abs=2e-4)
    assert m["opening_hand"]["p_2_to_4_lands"] == 0.7306
    assert m["opening_hand"]["p_keepable"] == 0.7746
    # Turn 1 land drop, no mulligan: at least one land in the 8 cards seen
    #   = 1 - C(64,8) / C(99,8) = 0.9741
    drops = {row["turn"]: row for row in m["land_drops"]}
    assert drops[1]["cards_seen"] == 8
    assert drops[1]["p_every_drop_no_mulligan"] == round(1 - comb(64, 8) / comb(99, 8), 4) == 0.9741
    # Turn 4: at least 4 lands in 11 cards.
    tail = sum(comb(35, k) * comb(64, 11 - k) for k in range(4, 12)) / comb(99, 11)
    assert drops[4]["p_every_drop_no_mulligan"] == round(tail, 4) == 0.5922


def test_mana_stats_free_mulligan_only_helps_and_drops_get_harder(sim_current):
    drops = sim_current["mana_stats"]["land_drops"]
    assert [row["turn"] for row in drops] == [1, 2, 3, 4]
    assert [row["p_every_drop_free_mulligan"] for row in drops] == [0.9942, 0.9762, 0.8669, 0.6927]
    for row in drops:
        assert row["p_every_drop_free_mulligan"] > row["p_every_drop_no_mulligan"]
    plain = [row["p_every_drop_no_mulligan"] for row in drops]
    assert plain == sorted(plain, reverse=True)


def test_mana_stats_free_mulligan_formula_by_hand():
    # A library small enough to enumerate by hand: 12 cards, 6 lands.
    # Turn 1 drop needs >= 1 land in 8 cards; missing it needs all 8 to be
    # nonlands, impossible with only 6 nonlands -> probability 1 either way.
    m = gf.exact_mana_stats(12, 6, [1] * 6)
    assert m["land_drops"][0]["p_every_drop_no_mulligan"] == 1.0
    assert m["land_drops"][0]["p_every_drop_free_mulligan"] == 1.0
    # P(k lands in 7 of 12 with 6 lands): k=1 -> C(6,1)*C(6,6)/C(12,7) = 6/792.
    hand = {row["lands"]: row["p"] for row in m["opening_hand"]["land_distribution"]}
    assert hand[0] == 0.0 and hand[1] == round(6 / 792, 4)
    assert m["opening_hand"]["mean_lands"] == 3.5


def test_mana_stats_castable_on_curve_definition(sim_current):
    m = sim_current["mana_stats"]
    cards = gf._build(SIM_CURRENT.read_text("utf-8"), LOOKUP, TROSTANI, GW)["cards"]
    mvs = [c.mv for c in cards if not c.is_land]
    assert len(mvs) == m["nonland_count"] == 64
    expected = {row["turn"]: row["lands"] for row in m["expected_lands_in_play"]}
    # Turn 1: expected lands in play = P(at least one land in 8 cards).
    assert expected[1] == m["land_drops"][0]["p_every_drop_no_mulligan"]
    assert [expected[t] for t in (1, 2, 3, 4)] == [0.9741, 1.8787, 2.678, 3.3604]
    for row in m["castable_on_curve"]:
        limit = expected[row["turn"]]
        assert row["share_mv_le_expected_lands"] == round(
            sum(1 for mv in mvs if mv <= limit) / 64, 4)
    by_turn = {row["turn"]: row for row in m["castable_on_curve"]}
    # 2.68 expected lands on turn 3 -> mana value 0 to 2: 25 of the 64.
    assert sum(1 for mv in mvs if mv <= 2) == 25
    assert by_turn[3]["share_mv_le_expected_lands"] == round(25 / 64, 4) == 0.3906
    shares = [row["expected_share_castable"] for row in m["castable_on_curve"]]
    assert shares == sorted(shares) and 0 < shares[0] < shares[-1] < 1


def test_mana_stats_are_exact_not_seeded():
    text = SIM_BATCH1.read_text("utf-8")
    a = gf.goldfish(text, lookup=LOOKUP, trials=50, seed=1)
    b = gf.goldfish(text, lookup=LOOKUP, trials=80, seed=7)
    assert a["by_turn"] != b["by_turn"]
    assert a["mana_stats"] == b["mana_stats"]
    assert a["mana_stats"]["method"] == "exact hypergeometric (no simulation)"
    assert len(a["mana_stats"]["assumptions"]) == 5


def test_mana_stats_too_small_a_library_is_none():
    assert gf.exact_mana_stats(10, 4, [1] * 6) is None
    assert gf.exact_mana_stats(99, 100, []) is None


def test_cli_prints_mana_stats_in_text_and_json(capsys):
    args = [str(SIM_CURRENT), "--oracle-json", str(ORACLE), "--cache-only", "--trials", "50"]
    assert gf.main(args) == 0
    text = capsys.readouterr().out
    assert "Mana, exact probabilities (hypergeometric, not simulated): 35 lands in 99 cards" in text
    assert "mean 2.47 lands;  2 to 4 lands: 73.1%;  2 to 5 (a keep): 77.5%" in text
    assert "2: 30.5%" in text and "with the free mulligan" in text
    assert "nonland cards castable on curve, lands only" in text
    assert gf.main(args + ["--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["mana_stats"]["opening_hand"]["p_2_to_4_lands"] == 0.7306
    assert doc["mana_stats"]["land_drops"][3]["p_every_drop_free_mulligan"] == 0.6927
