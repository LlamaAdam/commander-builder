"""Readers give the same answer whichever way the deck file names a
double-faced card (2026-12-28): the front face (what Forge accepts and
what deck files now hold) or ``Front // Back`` (card data, older files).

Real deck: miku_sim_target_2026-12-20.dck (three such lines) with
oracle_miku_lists_2026-12-20.json; the owner's Green Gobby file with
oracle_forge_names_2026-12-28.json.
"""
import dataclasses
import json
from pathlib import Path

import pytest

from commander_builder import forge_names as fn
from commander_builder.oracle_file import lookup_from_files

FIX = Path(__file__).parent / "fixtures"
MIKU = FIX / "miku_sim_target_2026-12-20.dck"
GOBBY = FIX / "green_gobby_b4_2026-12-28.dck"
RENAMED = [
    ("Emeria's Call // Emeria, Shattered Skyclave", "Emeria's Call"),
    ("Ojer Taq, Deepest Foundation // Temple of Civilization",
     "Ojer Taq, Deepest Foundation"),
    ("Witch Enchanter // Witch-Blessed Meadow", "Witch Enchanter"),
]


@pytest.fixture(scope="module")
def lookup():
    return lookup_from_files([FIX / "oracle_miku_lists_2026-12-20.json",
                              FIX / "oracle_forge_names_2026-12-28.json"])


@pytest.fixture(scope="module")
def both(lookup):
    """``(as written, with Forge names)`` of the real deck."""
    text = MIKU.read_text(encoding="utf-8")
    fix = fn.forge_names_text(text, lookup)
    assert [(o.split(" ", 1)[1], n.split(" ", 1)[1]) for o, n in fix.changes] \
        == RENAMED
    return text, fix.text


def _flat(obj) -> str:
    """JSON text of a result with the long names cut to the front face,
    so the two forms compare equal when the reader treats them alike."""
    text = json.dumps(
        obj, sort_keys=True,
        default=lambda o: dataclasses.asdict(o)
        if dataclasses.is_dataclass(o) else str(o))
    for old, new in RENAMED:
        for a, b in ((old, new), (old.lower(), new.lower())):
            text = text.replace(json.dumps(a)[1:-1], json.dumps(b)[1:-1])
    return text


def test_legality_and_colour_identity(both, lookup):
    from commander_builder.deck_legality import validate_deck
    old, new = (validate_deck(t, lookup=lookup) for t in both)
    assert new.lookup_failures == 0
    assert (new.legal, new.card_count, new.commander_count) == \
        (old.legal, old.card_count, old.commander_count)
    assert _flat(new.violations) == _flat(old.violations)
    assert _flat(new.unverified) == _flat(old.unverified)


def test_build_shape_categories(both, lookup):
    from commander_builder.build_shape import build_shape
    old, new = (build_shape(t, lookup) for t in both)
    assert _flat(new) == _flat(old)
    assert new["lands"]["unread"] == 0


def test_manabase_counts_the_modal_lands(both, lookup):
    from commander_builder.deck_builder_manabase import manabase_report
    old, new = (manabase_report(t, lookup=lookup) for t in both)
    assert new is not None and _flat(new) == _flat(old)


def test_mdfc_land_list_is_keyed_by_front_face(both):
    from commander_builder.deck_health import count_mdfc_lands
    old, new = (count_mdfc_lands(t) for t in both)
    assert new["count"] == old["count"] >= 1
    assert "Emeria's Call" in new["cards"]


def test_bracket_card_classes(both, lookup):
    from commander_builder.bracket_estimator import card_classes
    from commander_builder.dck_utils import main_card_names
    old, new = (card_classes([n.lower() for n in main_card_names(t)], lookup)
                for t in both)
    assert _flat(new) == _flat(old)


def test_bracket_estimate(both, monkeypatch, lookup):
    from commander_builder import bracket_estimator, scryfall_client
    monkeypatch.setattr(scryfall_client, "lookup_card",
                        lambda name, **_: lookup(name))
    from commander_builder.bracket_audit import offline_game_changers
    with offline_game_changers():
        old, new = [bracket_estimator.estimate_bracket(t, declared=3)
                    for t in both]
    assert _flat(new) == _flat(old)


def test_combo_and_game_changer_keys_match_either_form():
    from commander_builder import combo_detection, game_changers
    keys = combo_detection.deck_name_keys(["Valakut Awakening", "Sol Ring"])
    assert combo_detection.in_deck_keys(
        "Valakut Awakening // Valakut Stoneforge", keys)
    keys = combo_detection.deck_name_keys(
        ["Valakut Awakening // Valakut Stoneforge"])
    assert combo_detection.in_deck_keys("Valakut Awakening", keys)
    from commander_builder.bracket_audit import offline_game_changers
    with offline_game_changers():
        listed = sorted(game_changers.load_game_changers())
        assert listed
        for name in listed[:5]:
            assert game_changers.is_game_changer(name)
            assert game_changers.is_game_changer(name.upper())
        if "Tergrid, God of Fright" in listed:
            assert game_changers.is_game_changer(
                "Tergrid, God of Fright // Tergrid's Lantern")
        assert not game_changers.is_game_changer("Not A Card // " + listed[0])


def test_commander_colour_identity_from_the_front_face(tmp_path, monkeypatch, lookup):
    from commander_builder import scryfall_client
    monkeypatch.setattr(scryfall_client, "lookup_card",
                        lambda name, **_: lookup(name))
    as_written = tmp_path / "a.dck"
    as_written.write_bytes(GOBBY.read_bytes())
    fixed = tmp_path / "b.dck"
    fixed.write_bytes(
        fn.forge_deck_text(GOBBY.read_bytes().decode("utf-8"), lookup)
        .encode("utf-8"))
    assert scryfall_client.color_identity_for_commander(fixed) == \
        scryfall_client.color_identity_for_commander(as_written) == "UBR"


def test_moxfield_push_line_for_a_front_face():
    from commander_builder.moxfield_push import to_moxfield_line
    assert to_moxfield_line("1 Norman Osborn|SPM|39") == "1 Norman Osborn (SPM) 39"
    assert to_moxfield_line("1 Fire // Ice|MH2|290") == "1 Fire // Ice (MH2) 290"


def test_moxfield_push_textarea_of_the_repaired_real_deck(tmp_path, lookup):
    from commander_builder.moxfield_push import dck_to_textarea
    deck = tmp_path / "[USER] Green Gobby [B4].dck"
    deck.write_bytes(
        fn.forge_deck_text(GOBBY.read_bytes().decode("utf-8"), lookup)
        .encode("utf-8"))
    lines = dck_to_textarea(deck).splitlines()
    assert lines[0] == "1 Norman Osborn (SPM) 39"
    assert "1 Birgi, God of Storytelling (KHM) 123" in lines
    assert len(lines) == 100 and not any(" // " in ln for ln in lines)


# --- deck-to-deck differences ----------------------------------------

def test_renaming_alone_is_no_card_difference(both):
    from commander_builder import knowledge_log
    from commander_builder._deck_judge_prompt import changed_cards
    from commander_builder.compare_versions import diff_deck_text
    old, new = both
    for a, b in ((old, new), (new, old)):
        diff = diff_deck_text(a, b)
        assert diff["added"] == [] and diff["removed"] == []
        audit = knowledge_log.audit_card_diff(a, b)
        assert audit["added"] == [] and audit["removed"] == []
        assert audit["from_total"] == audit["to_total"]
        only_a, only_b, _shared = changed_cards(a, b)
        assert only_a == [] and only_b == []


def test_a_real_swap_still_shows_next_to_renamed_lines(both):
    from commander_builder import knowledge_log
    from commander_builder.compare_versions import diff_deck_text
    old, new = both
    swapped = new.replace("1 Witch Enchanter\n", "1 Disenchant\n")
    assert swapped != new
    diff = diff_deck_text(old, swapped)
    assert diff["added"] == ["1 Disenchant"]
    assert diff["removed"] == ["1 Witch Enchanter // Witch-Blessed Meadow"]
    audit = knowledge_log.audit_card_diff(old, swapped)
    assert [c["name"] for c in audit["added"]] == ["Disenchant"]
    assert [c["name"] for c in audit["removed"]] == [
        "Witch Enchanter // Witch-Blessed Meadow"]


# --- was the added card played? (Forge logs one face's name) ----------

def _tally(**cards):
    return {"games_logged": 4, "games_with_draws": 0, "cards": {
        name.lower(): {"name": name, "seen": n, "cast": n, "drawn": 0,
                       "activations": 0, "land": land, "triggers": 0,
                       "combat": 0}
        for name, (n, land) in cards.items()}}


def test_added_cards_ignores_a_renamed_card():
    from commander_builder.sim_card_use import added_cards
    old = {"commanders": ["Norman Osborn // Green Goblin"],
           "main": ["Valakut Awakening // Valakut Stoneforge", "Sol Ring"]}
    new = {"commanders": ["Norman Osborn"],
           "main": ["Valakut Awakening", "Sol Ring", "Witch Enchanter"]}
    assert added_cards(old, new) == ["Witch Enchanter"]
    assert added_cards(new, old) == []


def test_added_card_use_finds_the_front_face_cast(lookup):
    from commander_builder.sim_card_use import added_card_use
    block = added_card_use(_tally(**{"Witch Enchanter": (2, False)}),
                           ["Witch Enchanter"], lookup=lookup)
    assert block["cards"][0]["games_cast"] == 2
    assert block["not_tested"] is False


def test_added_card_use_finds_the_card_played_as_its_other_face(lookup):
    """The deck file says "Witch Enchanter"; Forge logs the land face it
    was played as under that face's own name."""
    from commander_builder.sim_card_use import added_card_use
    block = added_card_use(_tally(**{"Witch-Blessed Meadow": (3, True)}),
                           ["Witch Enchanter"], lookup=lookup)
    row = block["cards"][0]
    assert row["card"] == "Witch Enchanter"
    assert row["land"] is True and row["tested"] is True


def test_added_card_use_never_cast_is_still_not_tested(lookup):
    from commander_builder.sim_card_use import added_card_use
    block = added_card_use(_tally(**{"Sol Ring": (4, False)}),
                           ["Witch Enchanter"], lookup=lookup)
    assert block["not_tested"] is True
    assert block["not_tested_cards"] == ["Witch Enchanter"]
