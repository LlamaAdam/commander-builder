"""Spellbook's required extra pieces (2026-12-22).

Card data: tests/fixtures/oracle_combo_requires_2026-12-22.json, Scryfall
bulk oracle_cards through the capture lane (oracle-names form). Combo
data: the shipped data/combos_top1500.json, whose `requires` came from the
capture lane's `combos: 1500` run of the same day.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import combo_detection
from commander_builder.combo_requires import Unsupported, check_requirements, compile_query

REPO = Path(__file__).resolve().parents[1]
ORACLE = json.loads((REPO / "tests/fixtures/oracle_combo_requires_2026-12-22.json")
                    .read_text(encoding="utf-8"))["cards"]
SHIPPED = json.loads((REPO / "src/commander_builder/data/combos_top1500.json").read_text(encoding="utf-8"))["combos"]


def lookup(name):
    return ORACLE.get(name)


def _deck(*cards, commander="Junji, the Midnight Sky"):
    return "[Commander]\n1 " + commander + "\n[Main]\n" + "".join(f"1 {c}\n" for c in cards)


def _combo(*names):
    return next(c for c in SHIPPED if set(c["cards"]) == set(names))


def test_hullbreaker_sol_ring_needs_a_cheap_colourless_permanent():
    combo = _combo("Hullbreaker Horror", "Sol Ring")
    assert combo["requires"][0]["name"] == "Permanent Castable for {C}"
    # The owner's Hash case: rocks that cost 2 do not loop.
    deck = _deck("Hullbreaker Horror", "Sol Ring", "Mind Stone", "Arcane Signet",
                 "Talisman of Dominance", "Gray Merchant of Asphodel")
    assert combo_detection.detect_combos_in_deck(deck, [combo], lookup=lookup) == []
    missing = combo_detection.combos_missing_a_piece(deck, [combo], lookup=lookup)
    assert [m["requires_state"] for m in missing] == ["missing"]
    # Sol Ring itself never fills its own combo's slot.
    assert check_requirements(combo, ["Hullbreaker Horror", "Sol Ring"], lookup)["state"] == "missing"
    for piece in ("Ornithopter", "Memnite", "Mox Amber"):
        found = combo_detection.detect_combos_in_deck(
            _deck("Hullbreaker Horror", "Sol Ring", piece), [combo], lookup=lookup)
        assert len(found) == 1 and found[0]["requires_state"] == "met", piece
        assert found[0]["requires_detail"][0]["cards"] == [piece]


def test_tide_witness_needs_two_zero_toughness_zero_mv_creatures():
    combo = _combo("Inexorable Tide", "Evolution Witness")
    one = _deck("Inexorable Tide", "Evolution Witness", "Walking Ballista")
    two = _deck("Inexorable Tide", "Evolution Witness", "Walking Ballista", "Hangarback Walker")
    assert combo_detection.detect_combos_in_deck(one, [combo], lookup=lookup) == []
    assert len(combo_detection.detect_combos_in_deck(two, [combo], lookup=lookup)) == 1


def test_combo_without_requires_is_unchanged():
    combo = {"cards": ["Sol Ring", "Mind Stone"], "produces": "x"}
    found = combo_detection.detect_combos_in_deck(_deck("Sol Ring", "Mind Stone"), [combo], lookup=lookup)
    assert found == [combo] and found[0] is combo


def test_unsupported_or_unknown_keeps_the_combo_and_says_so():
    combo = {"cards": ["Sol Ring", "Mind Stone"], "produces": "x",
             "requires": [{"name": "Mana Dork", "query": "otag:mana-dork", "quantity": 1}]}
    found = combo_detection.detect_combos_in_deck(_deck("Sol Ring", "Mind Stone"), [combo], lookup=lookup)
    assert found[0]["requires_state"] == "unchecked"
    blank = {**combo, "requires": [{"name": "Haste Enabler", "query": "", "quantity": 1}]}
    assert check_requirements(blank, ["Sol Ring"], lookup)["state"] == "unchecked"
    cold = {**combo, "requires": [{"name": "Persist Creature", "query": "keyword:persist t:creature"}]}
    assert check_requirements(cold, ["Sol Ring", "Mind Stone", "Not A Cached Card"], lookup)["state"] == "unchecked"
    with pytest.raises(Unsupported):
        compile_query("otag:mana-dork")


def test_the_queries_spellbook_uses_most_compile():
    for q in ("keyword:persist t:creature", "t:creature (keyword:persist or keyword:undying)",
              "kw:earthbend", 'o:"the Ring tempts you"', "keyword:persist t:creature c:g",
              "mv<=1 (mana={0} or mana={1} or mana={C}) is:permanent", "mv=0 tou=0 t:creature"):
        compile_query(q)
    persist = compile_query("keyword:persist t:creature")
    assert persist(ORACLE["Kitchen Finks"]) and not persist(ORACLE["Memnite"])


def test_bracket_audit_does_not_floor_hash_for_the_missing_piece(tmp_path, monkeypatch):
    from commander_builder import bracket_audit
    monkeypatch.setattr(combo_detection, "_cached_scryfall", lookup)
    monkeypatch.setattr(combo_detection, "load_combos", lambda force_fallback=False: list(SHIPPED))
    deck = tmp_path / "[USER] Hash [B3].dck"
    deck.write_text(_deck("Hullbreaker Horror", "Sol Ring", "Mind Stone", "Gray Merchant of Asphodel"),
                    encoding="utf-8")
    with bracket_audit.offline_game_changers():
        f = bracket_audit.audit_deck(deck)
    assert not f["contradicted"], f["reasons"]
    assert f["combos_not_counted"] == [
        "Hullbreaker Horror + Sol Ring: needs Permanent Castable for {C} - none in the deck"]
    deck.write_text(_deck("Hullbreaker Horror", "Sol Ring", "Ornithopter"), encoding="utf-8")
    with bracket_audit.offline_game_changers():
        f = bracket_audit.audit_deck(deck)
    # 2026-12-27 (owner decision): with the third card the loop is real,
    # and it is a THREE-card loop. No two-card floor; a rule zero flag.
    assert not f["contradicted"] and f["floor"] == 3
    assert f["rule_zero_flags"] == [
        "three-card loop, not counted as a two-card combo: Hullbreaker Horror + Sol Ring "
        "with Ornithopter (loop, does not win alone)"]


# --------------------------------------------------------------------------- #
# 2026-12-26: a land is not "castable" (the owner's first real audit run)
# --------------------------------------------------------------------------- #
# The run printed "two-card combo Hullbreaker Horror + Sol Ring floors at 4
# (with Island)", and "(with Command Tower)", "(with Urza's Saga)",
# "(with Godless Shrine)" for other decks. The tests above passed because
# none of their decks held a land. The land rows below are real: the
# 2026-12-25 oracle-names capture (tests/fixtures/
# oracle_swap_process_2026-12-25.json), where each has "mana_cost": "".
LANDS_FIXTURE = json.loads((REPO / "tests/fixtures/oracle_swap_process_2026-12-25.json")
                           .read_text(encoding="utf-8"))["cards"]
OWNER_RUN_LANDS = ("Island", "Command Tower", "Urza's Saga", "Godless Shrine")


def wide_lookup(name):
    return ORACLE.get(name) or LANDS_FIXTURE.get(name)


def test_a_land_never_fills_permanent_castable_for_c():
    combo = _combo("Hullbreaker Horror", "Sol Ring")
    for land in OWNER_RUN_LANDS:
        assert LANDS_FIXTURE[land]["mana_cost"] == "" and "Land" in LANDS_FIXTURE[land]["type_line"]
    deck = _deck("Hullbreaker Horror", "Sol Ring", "Mind Stone", *OWNER_RUN_LANDS)
    assert combo_detection.detect_combos_in_deck(deck, [combo], lookup=wide_lookup) == []
    res = check_requirements(combo, ["Hullbreaker Horror", "Sol Ring", "Mind Stone", *OWNER_RUN_LANDS],
                             wide_lookup)
    assert res["state"] == "missing" and res["details"][0]["cards"] == []
    # With a real {0} permanent beside the lands, that card is the one named.
    found = combo_detection.detect_combos_in_deck(
        _deck("Hullbreaker Horror", "Sol Ring", "Island", "Command Tower", "Memnite"),
        [combo], lookup=wide_lookup)
    assert found[0]["requires_detail"][0]["cards"] == ["Memnite"]


def test_mana_equals_matches_only_a_printed_cost():
    for q in ("mana={0}", "mana=0"):
        pred = compile_query(q)
        assert pred(ORACLE["Ornithopter"]) and pred(ORACLE["Memnite"]) and pred(ORACLE["Mox Amber"])
        for land in OWNER_RUN_LANDS:
            assert not pred(LANDS_FIXTURE[land]), (q, land)
    assert compile_query("mana={1}")(ORACLE["Sol Ring"])
    assert not compile_query("mana={1}")(LANDS_FIXTURE["Island"])


def test_no_shipped_template_is_filled_by_a_card_without_a_mana_cost():
    """Sweep of every `requires` query in both shipped combo files that
    names a mana cost or says "castable": over every real oracle row the
    repo holds with a mana_cost field, no card without a mana cost (the
    lands) may match. 58 distinct templates on 2026-12-26; the ones this
    evaluator cannot read stay `unchecked` and are skipped here."""
    supplement = json.loads((REPO / "src/commander_builder/data/combos_two_card_supplement.json")
                            .read_text(encoding="utf-8"))["combos"]
    templates = {(r.get("name") or "", (r.get("query") or "").strip())
                 for c in list(SHIPPED) + supplement for r in c.get("requires") or []}
    rows = {**LANDS_FIXTURE, **ORACLE}
    costless = [n for n, c in rows.items() if c.get("mana_cost") == ""]
    assert len(costless) >= 30 and set(OWNER_RUN_LANDS) <= set(costless)
    checked = 0
    for name, query in sorted(templates):
        if "mana=" not in query and "castable" not in name.lower():
            continue
        try:
            pred = compile_query(query)
        except Unsupported:
            continue
        checked += 1
        assert [n for n in costless if pred(rows[n])] == [], name
    assert checked >= 3


# --------------------------------------------------------------------------- #
# Slim snapshots and double-faced names (2026-12-28).
# Card data: tests/fixtures/oracle_local_snapshots_2026-12-28.json, copied
# whole from the local snapshot cache. Kitchen Finks there is a slim
# snapshot: no keywords, power or toughness.
# --------------------------------------------------------------------------- #

LOCAL = json.loads((REPO / "tests/fixtures/oracle_local_snapshots_2026-12-28.json")
                   .read_text(encoding="utf-8"))["cards"]


def test_the_slim_fixture_snapshot_really_is_slim():
    assert sorted(LOCAL["Kitchen Finks"]) == [
        "cmc", "color_identity", "colors", "mana_cost", "name", "oracle_text",
        "type_line"]


def test_a_slim_snapshot_leaves_the_requirement_unchecked_not_missing():
    combo = _combo("Mikaeus, the Unhallowed", "Goblin Bombardment")
    assert combo["requires"][0]["query"] == "keyword:persist t:creature"
    names = ["Mikaeus, the Unhallowed", "Goblin Bombardment", "Kitchen Finks"]
    check = check_requirements(combo, names, LOCAL.get)
    assert check["state"] == "unchecked"
    assert check["details"][0]["why"] == "1 card(s) not readable in the oracle cache"
    # The combo is kept (and said to be unchecked), not dropped.
    deck = _deck("Goblin Bombardment", "Kitchen Finks", commander="Mikaeus, the Unhallowed")
    found = combo_detection.detect_combos_in_deck(deck, [combo], lookup=LOCAL.get)
    assert [c["requires_state"] for c in found] == ["unchecked"]
    assert combo_detection.combos_missing_a_piece(deck, [combo], lookup=LOCAL.get) == []
    # The full snapshot of the same card (capture lane) still reads "met".
    full = {**LOCAL, "Kitchen Finks": ORACLE["Kitchen Finks"]}
    assert check_requirements(combo, names, full.get)["state"] == "met"


def test_a_term_is_unknown_only_when_the_answer_depends_on_it():
    from commander_builder.combo_requires import Unknown
    finks = LOCAL["Kitchen Finks"]
    for query in ("keyword:persist t:creature", "tou=0 t:creature", "-keyword:flying",
                  "t:land or pow>=3"):
        with pytest.raises(Unknown):
            compile_query(query)(finks)
    # Another term settles these without the missing field.
    assert compile_query("keyword:persist t:land")(finks) is False
    assert compile_query("mv=0 tou=0 t:creature")(finks) is False
    assert compile_query("t:creature or keyword:persist")(finks) is True
    # A full snapshot of a card with no power has the key: it is known.
    assert compile_query("pow>=1")(ORACLE["Sol Ring"]) is False
    assert compile_query("keyword:persist")(ORACLE["Sol Ring"]) is False


def test_a_double_faced_named_card_never_fills_its_own_combo():
    combo = _combo("Mikaeus, the Unhallowed", "Warren Soultrader",
                   "Sephiroth, Fabled SOLDIER // Sephiroth, One-Winged Angel")
    asked = []

    def recording(name):
        asked.append(name)
        return None

    # The deck writes the front face. All three names are the combo's own.
    check = check_requirements(
        combo, ["Mikaeus, the Unhallowed", "Warren Soultrader",
                "Sephiroth, Fabled SOLDIER"], recording)
    assert asked == []
    assert check["state"] == "missing"
