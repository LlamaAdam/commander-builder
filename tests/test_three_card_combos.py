"""A combo that needs a third card is not a "two-card combo" (2026-12-27).

The owner's real audit run printed, for ``[USER] Hash [B3]``:

    declares B3, rules floor B4; estimates B5 (high confidence)
      - two-card combo Hullbreaker Horror + Sol Ring floors at 4 (with The Underworld Cookbook)
      step 10: Hullbreaker Horror + Sol Ring: 3 pieces (...), outcome alone loop_no_win, ...

Three pieces and a "two-card combo" in the same breath. His decision:
two named cards plus a required third card are a three-card combo, which
WotC's sentence ("No two-card combos that create a loop, lock, or win")
does not reach. It sets no Bracket 4 floor, forces no cut, and is said as
a rule zero flag.

Card data, all real: ``fixtures/oracle_three_card_2026-12-27.json`` (32
cards from Scryfall's bulk oracle file through the capture lane's
``oracle-names:`` form), the 2026-12-22 and 2026-12-26 captures other
tests use, and the two shipped Commander Spellbook combo lists. The
owner's own deck lists are on his PC only: the decks here are short lists
of the real cards his run named. Nothing reaches the network.
"""
from __future__ import annotations

import csv
import importlib.util
import json
from pathlib import Path

import pytest

from commander_builder import ban_list
from commander_builder import bracket_audit as ba
from commander_builder import bracket_estimator as be
from commander_builder import combo_detection as cd
from commander_builder import game_changers as gc_mod
from commander_builder import swap_combo_check, swap_process, user_guards
from commander_builder.swap_process_guards import SpecChecker

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


def _cards(name):
    return json.loads((FIXTURES / name).read_text("utf-8"))["cards"]


THREE = _cards("oracle_three_card_2026-12-27.json")
# Two replacements changed after the owner's dry run refused the first picks
# (already in his decks): their rows are a second capture, kept whole.
THREE = {**THREE, **_cards("oracle_swap_fix_2026-12-27.json")}
RUN = _cards("oracle_audit_run_2026-12-26.json")
REQUIRES = _cards("oracle_combo_requires_2026-12-22.json")
TOP = json.loads((REPO / "src/commander_builder/data/combos_top1500.json").read_text("utf-8"))["combos"]
SUPPLEMENT = json.loads(
    (REPO / "src/commander_builder/data/combos_two_card_supplement.json").read_text("utf-8"))["combos"]
SPEC = swap_process.load_swap_process()

HASH = ["Hashaton, Scarab's Fist", "Hullbreaker Horror", "Sol Ring",
        "The Underworld Cookbook", "Island", "Swamp"]
FLAG = ("three-card loop, not counted as a two-card combo: Hullbreaker Horror + Sol Ring "
        "with The Underworld Cookbook (loop, does not win alone)")


def lookup(name):
    front = name.split(" // ")[0]
    for pool in (THREE, RUN, REQUIRES):
        if name in pool or front in pool:
            return pool.get(name) or pool.get(front)
    return None


def _combo(*names, pool=TOP):
    return next(c for c in pool if set(c["cards"]) == set(names))


def _deck(cards):
    return "[Commander]\n1 " + cards[0] + "\n[Main]\n" + "".join(f"1 {c}\n" for c in cards[1:])


@pytest.fixture
def real_data(monkeypatch):
    monkeypatch.setattr(cd, "_cached_scryfall", lookup)
    monkeypatch.setattr(cd, "load_combos", lambda force_fallback=False: list(TOP))


def _audit(tmp_path, name, cards):
    path = tmp_path / name
    path.write_text(_deck(cards), encoding="utf-8")
    with ba.offline_game_changers():
        return ba.audit_deck(path), ba.audit_dir([tmp_path])


# --------------------------------------------------------------------------- #
# The boundary: pieces are named cards plus required cards, nothing else
# --------------------------------------------------------------------------- #
def test_piece_count_is_named_cards_plus_required_cards():
    horror = _combo("Hullbreaker Horror", "Sol Ring")
    assert horror["requires"][0]["name"] == "Permanent Castable for {C}"
    assert cd.combo_piece_count(horror) == 3 and not cd.is_two_card_combo(horror)
    assert cd.combo_bracket_floor(horror) == 3
    # A quantity of two is two cards: four pieces.
    tide = _combo("Inexorable Tide", "Evolution Witness")
    assert tide["requires"][0]["quantity"] == 2 and cd.combo_piece_count(tide) == 4
    for pair in (("Gravecrawler", "Phyrexian Altar"), ("Bloodchief Ascension", "Mindcrank"),
                 ("Old Gnawbone", "Hellkite Charger")):
        combo = _combo(*pair)
        assert "requires" not in combo
        assert cd.combo_piece_count(combo) == 2 and cd.is_two_card_combo(combo)
        assert cd.combo_bracket_floor(combo) == 4, pair


def test_a_game_state_is_not_a_piece():
    """Spellbook's ``prerequisites`` text is a state of the game (mana, a
    permanent in play), not a card. 248 two-card combos of the two lists
    carry one and no required card: every one still floors at 4."""
    state_only = [c for c in TOP + SUPPLEMENT
                  if c.get("prerequisites") and not c.get("requires")
                  and len(c["cards"]) == 2 and (cd.is_game_ending(c) or cd.creates_lock(c))]
    assert len(state_only) == 248
    assert all(cd.combo_piece_count(c) == 2 and cd.combo_bracket_floor(c) == 4
               for c in state_only)


def test_how_many_shipped_combos_change_status():
    """Two names plus a required card, and a loop, lock or win: Bracket 4
    floor before, repo heuristic floor 3 now. 130 of the top 1,500 and 233
    of the 1,011 supplement rows; every other row is as it was."""
    def third(pool):
        return [c for c in pool if len(c["cards"]) == 2 and c.get("requires")]

    top, sup = third(TOP), third(SUPPLEMENT)
    assert (len(top), len(sup)) == (130, 233)
    assert {cd.combo_bracket_floor(c) for c in top + sup} == {3}
    outcomes = [swap_combo_check.outcome_alone(c) for c in top + sup]
    assert (outcomes.count("loop_no_win"), outcomes.count("wins"),
            outcomes.count("locks")) == (270, 93, 0)
    two_card = [c for c in TOP + SUPPLEMENT if cd.is_two_card_combo(c)]
    assert len(two_card) == 622 + 778
    assert sum(1 for c in two_card if cd.combo_bracket_floor(c) == 4) == 605 + 778


# --------------------------------------------------------------------------- #
# The Hash deck
# --------------------------------------------------------------------------- #
def test_the_cookbook_is_the_third_card(real_data):
    cookbook = THREE["The Underworld Cookbook"]
    assert cookbook["mana_cost"] == "{1}" and cookbook["type_line"] == "Artifact \u2014 Book"
    (found,) = cd.detect_combos_in_deck(_deck(HASH), TOP, lookup=lookup)
    assert found["requires_state"] == "met"
    assert found["requires_detail"][0]["cards"] == ["The Underworld Cookbook"]


def test_hash_at_bracket_3_has_no_two_card_floor_and_shows_the_flag(tmp_path, real_data):
    finding, report = _audit(tmp_path, "[USER] Hash [B3].dck", HASH)
    assert not finding["contradicted"] and finding["state"] == "ok"
    assert finding["floor"] == 3 and finding["reasons"] == []
    assert finding["rule_zero_flags"] == [FLAG]
    (row,) = finding["combo_check"]
    assert row["piece_count"] == 3 and row["not_two_card"] and row["flag"] == FLAG
    assert row["bracket_floor"] == 3 and row["verdict_label"] == "common_reading"
    text = ba.format_text(report)
    assert "No tagged deck breaks its declared bracket's rules." in text
    assert f"      - {FLAG}" in text
    assert "two-card combo Hullbreaker Horror" not in text
    assert swap_process.breaks_style(text) == []
    # The estimator counts no two-card combo, and says the floor is the
    # 3+ card heuristic.
    with ba.offline_game_changers():
        result = be.estimate_bracket(_deck(HASH), declared=3)
    assert result["signals"]["n_two_card_combos"] == 0
    assert result["signals"]["n_game_ending_combos"] == 1
    assert any(r.startswith("floor B3: 1 game-ending combo(s), all 3+-card lines")
               for r in result["reasons"])


def test_below_bracket_3_the_heuristic_names_three_cards(tmp_path, real_data):
    """The repo's own floor of 3 for a 3+ card game-ending line is kept,
    and the reason no longer calls it a two-card combo."""
    finding, _report = _audit(tmp_path, "[USER] Hash [B2].dck", HASH)
    assert finding["contradicted"] and finding["floor"] == 3
    assert finding["reasons"] == [
        "3-card game-ending combo Hullbreaker Horror + Sol Ring (with The Underworld "
        "Cookbook) floors at 3 (repo heuristic, not a WotC rule)"]


@pytest.mark.parametrize("cards, pair", [
    (["Sephiroth, Fabled SOLDIER", "Gravecrawler", "Phyrexian Altar", "Swamp"],
     "Gravecrawler + Phyrexian Altar"),
    (["The Wise Mothman", "Bloodchief Ascension", "Mindcrank", "Swamp"],
     "Bloodchief Ascension + Mindcrank"),
])
def test_a_true_two_card_combo_still_floors_at_4(tmp_path, real_data, cards, pair):
    finding, _report = _audit(tmp_path, "[USER] Pair [B3].dck", cards)
    assert finding["contradicted"] and finding["floor"] == 4
    assert finding["reasons"] == [f"two-card combo {pair} floors at 4"]
    assert finding["rule_zero_flags"] == []
    (row,) = finding["combo_check"]
    assert row["piece_count"] == 2 and not row["not_two_card"]
    assert row["verdict_label"] == "official_text"


def test_a_three_card_win_is_flagged_loudly(real_data):
    """Mikaeus, the Unhallowed + Goblin Bombardment with a persist
    creature deals infinite damage. Three cards, so no two-card floor
    (the WotC sentence says two-card); it wins alone, so the flag is in
    upper case and asks for it to be said at the table."""
    combo = _combo("Mikaeus, the Unhallowed", "Goblin Bombardment")
    assert combo["requires"][0]["name"] == "Persist Creature"
    assert "Infinite damage" in combo["produces"]
    assert REQUIRES["Kitchen Finks"]["keywords"] == ["Persist"]
    deck = _deck(["Mikaeus, the Unhallowed", "Goblin Bombardment", "Kitchen Finks"])
    (row,) = swap_combo_check.combo_report(deck, combos=[combo], lookup=REQUIRES.get)
    assert (row["piece_count"], row["outcome_alone"], row["bracket_floor"]) == (3, "wins", 3)
    assert row["flag"] == (
        "THREE-CARD WIN, not counted as a two-card combo: Mikaeus, the Unhallowed + "
        "Goblin Bombardment with Kitchen Finks (wins by itself; the rule names two-card "
        "combos only, tell the table)")
    assert swap_process.breaks_style(row["flag"]) == []


# --------------------------------------------------------------------------- #
# The guards follow the same definition
# --------------------------------------------------------------------------- #
def test_no_forced_cut_and_no_refusal_for_a_three_card_combo():
    for bracket in (2, 3):
        checker = SpecChecker(SPEC, [HASH[0]], bracket=bracket, lookup=lookup, combos=TOP)
        assert checker._forbidden_two_card_combos(HASH) == {}
        _refused, notes = checker.check(HASH, "Counterspell", "Hullbreaker Horror")
        assert not [n for n in notes if n.guard == "bracket_forced"]
        # Sol Ring is never suggested as a cut, by any note.
        assert not any("cutting Sol Ring" in n.reason for n in notes)
    assert user_guards._forbidden_combos(HASH, 3, TOP) == {}
    # Adding the last piece of the three-card loop is not a new two-card combo.
    without = [n for n in HASH if n != "Sol Ring"] + ["Mind Stone"]
    outcome = user_guards.filter_swaps(
        _deck(without), ["Sol Ring"], ["Mind Stone"], bracket=3, card_lookup=lookup,
        combos=TOP, guards=("combo_check",))
    assert not [r for r in outcome.refusals if r.guard == "combo_check"]


def test_a_two_card_combo_still_forces_its_cut():
    sephiroth = ["Sephiroth, Fabled SOLDIER", "Gravecrawler", "Phyrexian Altar", "Swamp"]
    checker = SpecChecker(SPEC, [sephiroth[0]], bracket=3, lookup=lookup, combos=TOP)
    assert list(checker._forbidden_two_card_combos(sephiroth)) == [
        frozenset({"gravecrawler", "phyrexian altar"})]
    _refused, notes = checker.check(sephiroth, "Woe Strider", "Phyrexian Altar")
    assert "Gravecrawler + Phyrexian Altar" in next(
        n.reason for n in notes if n.guard == "bracket_forced")
    assert len(user_guards._forbidden_combos(sephiroth, 3, TOP)) == 1


# --------------------------------------------------------------------------- #
# "estimates B5 (high confidence)" on a deck that breaks no rule
# --------------------------------------------------------------------------- #
FILLER = [f"Filler Card {i}" for i in range(20)]  # names only: no list holds them
GCS = ["Rhystic Study", "Cyclonic Rift", "Smothering Tithe"]
TUTORS = ["Sylvan Tutor", "Diabolic Tutor", "Fabricate", "Idyllic Tutor"]


def test_a_fired_rule_vouches_for_the_floor_not_for_an_estimate_above_it():
    with ba.offline_game_changers():
        at_floor = be.estimate_bracket(_deck(["X"] + GCS + FILLER), declared=3)
        above = be.estimate_bracket(_deck(["X"] + GCS + TUTORS + FILLER), declared=3)
        far = be.estimate_bracket(
            _deck(["X"] + GCS + TUTORS + ["Dark Ritual", "Lotus Petal"] + FILLER), declared=3)
    # Three Game Changers: floor 3, estimate 3. The rule decides: high.
    assert (at_floor["floor"], at_floor["estimate"], at_floor["confidence"]) == (3, 3, "high")
    assert at_floor["above_floor"] == []
    # Two heuristics lift it to 4. It used to read "high" for the floor alone.
    assert (above["floor"], above["estimate"], above["confidence"]) == (3, 4, "medium")
    assert above["above_floor"] == ["+1.2 3 Game Changer(s)", "+1.0 4 tutors"]
    # Three agreeing heuristics are still "high", and the line says which.
    assert (far["floor"], far["estimate"], far["confidence"]) == (3, 5, "high")
    assert far["above_floor"] == ["+1.2 3 Game Changer(s)", "+1.0 4 tutors",
                                  "+0.6 2 fast-mana card(s)"]


def test_the_audit_line_says_what_drove_an_estimate_above_the_floor(tmp_path):
    cards = ["X"] + GCS + TUTORS + ["Dark Ritual", "Lotus Petal"] + FILLER
    finding, _report = _audit(tmp_path, "[USER] Tuned [B3].dck", cards)
    assert not finding["contradicted"] and finding["floor"] == 3
    # The audit also derives the archetype from the card names; here the
    # tutors and rituals read as "combo", one more point of heuristic.
    assert finding["estimate_note"] == (
        "estimates B5 (high confidence; heuristic, above the rules floor on "
        "+1.2 3 Game Changer(s); +1.0 4 tutors; +1.0 combo archetype)")
    assert finding["estimate_why"][3:] == ["+0.6 2 fast-mana card(s)"]
    assert swap_process.breaks_style(finding["estimate_note"]) == []
    plain, _report = _audit(tmp_path, "[USER] Plain [B3].dck", ["X"] + GCS + FILLER)
    assert plain["estimate_note"] == "estimates B3 (high confidence)"


# --------------------------------------------------------------------------- #
# The second swap list (scripts/bracket_downswaps_2026-12-27.csv)
# --------------------------------------------------------------------------- #
SECOND_LIST = REPO / "scripts" / "bracket_downswaps_2026-12-27.csv"
#: The commander each deck file name points at, where the name says it.
#: "Mothy" is read as The Wise Mothman (the first list's Mothy v2 rows are
#: the same blue and black cards); "Celestial Tribunal" names no card.
COMMANDER = {
    "BlackPanther": "Black Panther, Wakandan King",
    "First Sliver": "The First Sliver",
    "Jodah": "Jodah, the Unifier",
    "Sep EDHREC": "Sephiroth, Fabled SOLDIER",
    "Mothy": "The Wise Mothman",
    "The Wise Mothman": "The Wise Mothman",
}


def _rows():
    return list(csv.DictReader(SECOND_LIST.open(encoding="utf-8")))


def test_second_swap_list_holds_the_rows_the_owner_asked_for():
    got = {}
    for row in _rows():
        got.setdefault(row["deck"], []).append((row["card_out"], row["card_in"]))
    assert got == {
        "[USER] BlackPanther v2 [B3].dck": [("Gaea's Cradle", "Gavony Township")],
        "[USER] Celestial Tribunal v2 [B3].dck": [("Mox Amber", "Mind Stone")],
        "[USER] First Sliver Fun v2 [B3].dck": [("Mana Drain", "Arcane Denial")],
        "[USER] Jodah POP v2 [B3].dck": [("Mystical Tutor", "Sylvan Tutor")],
        "[USER] Mothy [B3].dck": [
            ("Gemstone Caverns", "Swamp"), ("Mana Vault", "Mind Stone"),
            ("Mana Drain", "Counterspell"), ("Bloodchief Ascension", "Fraying Sanity")],
        "[USER] The Wise Mothman POP [B3].dck": [
            ("Innkeeper's Talent", "Ozolith, the Shattered Spire")],
        "[USER] The Wise Mothman POP v2 [B3].dck": [
            ("Innkeeper's Talent", "Ozolith, the Shattered Spire")],
    }
    for row in _rows():
        assert swap_process.breaks_style(",".join(row.values())) == [], row


def test_every_replacement_is_legal_in_colour_and_no_game_changer():
    """Against real card rows. The owner's decks are not in the repo, so
    nothing here says a row fits his list: only that the card coming in is
    Commander-legal, not banned, not a Game Changer, and inside the colour
    identity of the commander the file name points at."""
    _as_of, banned = ban_list.load_bundled()
    bundled_gcs = {g.lower() for g in gc_mod._FALLBACK}
    assert len(banned) > 40 and len(bundled_gcs) > 40
    checked_colour = 0
    for row in _rows():
        out, add = THREE[row["card_out"]], THREE[row["card_in"]]
        assert row["card_out"] != "Sol Ring" and row["card_in"] != row["card_out"]
        assert add["legal_commander"] == "legal", row
        assert add["game_changer"] is False and row["card_in"].lower() not in bundled_gcs, row
        assert row["card_in"].lower() not in {b.lower() for b in banned}, row
        assert out["legal_commander"] == "legal"
        commander = next((c for key, c in COMMANDER.items() if key in row["deck"]), None)
        if commander is None:
            assert add["color_identity"] == [], row  # colourless fits any deck
            continue
        identity = set(THREE[commander]["color_identity"])
        assert set(add["color_identity"]) <= identity, (row, identity)
        checked_colour += 1
    assert checked_colour == 9
    assert THREE["The Wise Mothman"]["color_identity"] == ["B", "G", "U"]
    assert THREE["Ozolith, the Shattered Spire"]["color_identity"] == ["G"]
    # Jodah, Archmage Eternal is five colours too, whichever Jodah it is.
    assert len(THREE["Jodah, Archmage Eternal"]["color_identity"]) == 5


def test_each_cut_is_a_game_changer_or_a_piece_of_a_two_card_combo():
    bundled_gcs = {g.lower() for g in gc_mod._FALLBACK}
    in_pairs = {n.lower() for c in TOP + SUPPLEMENT
                if cd.is_two_card_combo(c) and cd.combo_bracket_floor(c) == 4
                for n in c["cards"]}
    why = {}
    for row in _rows():
        name = row["card_out"].lower()
        assert name in bundled_gcs or name in in_pairs, row
        why[row["card_out"]] = "game changer" if name in bundled_gcs else "combo piece"
    assert why == {
        "Gaea's Cradle": "game changer", "Mox Amber": "game changer",
        "Mana Drain": "game changer", "Mystical Tutor": "game changer",
        "Gemstone Caverns": "game changer", "Mana Vault": "game changer",
        "Bloodchief Ascension": "combo piece",
        "Innkeeper's Talent": "combo piece",
    }
    assert all(THREE[c]["game_changer"] is (kind == "game changer") for c, kind in why.items())


def test_the_script_prints_the_rule_zero_flag_after_a_swap(tmp_path, capsys, real_data):
    spec = importlib.util.spec_from_file_location(
        "apply_bracket_swaps", REPO / "scripts" / "apply_bracket_swaps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    decks = tmp_path / "decks"
    decks.mkdir()
    (decks / "[USER] Hash [B3].dck").write_text(_deck(HASH + ["Mox Amber"]), encoding="utf-8")
    swaps = tmp_path / "s.csv"
    swaps.write_text("deck,card_out,card_in\n[USER] Hash [B3].dck,Mox Amber,Mind Stone\n",
                     encoding="utf-8")
    # card_lookup: since 2026-12-28 the script refuses a card coming in that
    # it cannot resolve; the real rows this module already reads are given.
    assert mod.main([str(swaps), "--deck-dir", str(decks), "--override-owner-rules"],
                    card_lookup=lookup) == 0
    out = capsys.readouterr().out
    assert "after the swaps: fits B3" in out
    assert f"    rule zero: {FLAG}" in out
