"""The rules and classification review of 2027-01-01, pinned on real cards.

The owner's definitions (decisions already made; the code must match):

* draw excludes looting (draw then discard, connive, Blood tokens,
  "discard up to N, then draw that many") and plain scry; it includes
  card advantage worded without "draw" (Necropotence, Fact or Fiction,
  Dark Confidant).
* ramp includes extra land drops, mana doublers and untappers. A mana
  artifact is ramp unless it draws other than by sacrificing itself.
* removal includes bounce, tucks, -1/-1 counters and pacifying Auras,
  not flicker.
* wipes include one-sided wipes and mass artifact / enchantment removal,
  never land destruction.
* graveyard hate is its own category.

Every card is real: ``oracle_rules_review_2027-01-01.json`` holds
snapshots copied whole from the local Scryfall cache (its ``_provenance``
key names the file each came from). Double-faced, split and adventure
records there have NO top-level ``oracle_text``, as Scryfall sends them.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import card_text, staples
from commander_builder import commander_reading as cr
from commander_builder import deck_legality as dl
from commander_builder.archetype import stax_categories
from commander_builder.interaction import (
    interaction_report, is_instant_speed, oracle_categories,
)
from commander_builder.looting import filtering_draw, is_looting
from commander_builder.swap_process_guards import role_tags

FIXTURES = Path(__file__).parent / "fixtures"
ORACLE = FIXTURES / "oracle_rules_review_2027-01-01.json"
CARDS = json.loads(ORACLE.read_text("utf-8"))["cards"]
FRONT = {name.split(" // ")[0]: name for name in CARDS}


def card(name: str) -> dict:
    return CARDS[FRONT[name]]


def lookup(name: str):
    return CARDS.get(FRONT.get(name.split(" // ")[0], ""))


def role(name: str) -> str:
    return staples.role_bucket(*card_text.text_and_types(card(name)))


def tags(name: str) -> frozenset:
    return role_tags(card(name))


def rows(name: str) -> set:
    return oracle_categories(*card_text.text_and_types(card(name)))


# --------------------------------------------------------------------------- #
# The shared text reader
# --------------------------------------------------------------------------- #

def test_fixture_multi_face_records_have_no_top_level_text():
    for name in ("Bonecrusher Giant", "Witch Enchanter", "Fire",
                 "Esika, God of the Tree", "Valakut Awakening"):
        assert "oracle_text" not in card(name), name
        assert card(name)["card_faces"]


def test_rules_text_reads_every_face_and_drops_reminder_text():
    text = card_text.rules_text(card("Bonecrusher Giant"))
    assert "deals 2 damage to any target" in text           # Stomp, the adventure
    assert "Whenever this creature becomes the target" in text
    ledger = card_text.rules_text(card("Ledger Shredder"))
    assert "connives" in ledger and "Draw a card" not in ledger
    assert "Draw a card" in card_text.rules_text(card("Ledger Shredder"),
                                                 keep_reminder=True)


def test_merged_card_does_not_change_the_record_it_is_given():
    raw = card("Fire")
    merged = card_text.merged_card(raw)
    assert "oracle_text" not in raw
    assert "\n//\n" in merged["oracle_text"]
    assert card_text.merged_card(card("Sol Ring")) is card("Sol Ring")


# --------------------------------------------------------------------------- #
# The owner's definitions
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", [
    "Sol Ring", "Arcane Signet", "Cultivate", "Rampant Growth", "Nature's Lore",
    "Birds of Paradise", "Llanowar Elves", "Smothering Tithe",
    "Exploration", "Azusa, Lost but Seeking",        # extra land drops
    "Mana Reflection", "Crypt Ghast",                # doublers
    "Seedborn Muse", "Wilderness Reclamation",       # untappers
    # Roles that were visible only in reminder text until 2027-01-01.
    "Tireless Provisioner", "Curse of Opulence", "Horizon Explorer",
    "Urza, Powerstone Prodigy", "Gala Greeters", "Diamond Pick-Axe",
])
def test_ramp(name):
    assert role(name) == "ramp"
    assert "ramp" in tags(name)


@pytest.mark.parametrize("name", ["Mind Stone", "Commander's Sphere", "Hedron Archive"])
def test_a_rock_that_draws_only_by_sacrificing_itself_is_ramp_only(name):
    assert role(name) == "ramp"
    assert "ramp" in tags(name) and "draw" not in tags(name)


@pytest.mark.parametrize("name", ["The Great Henge", "Coveted Jewel", "Dragon's Hoard"])
def test_a_mana_artifact_that_keeps_drawing_is_draw(name):
    assert role(name) == "draw"
    assert "draw" in tags(name)


@pytest.mark.parametrize("name", [
    "Rhystic Study", "Phyrexian Arena", "Harmonize", "Brainstorm",
    "Sylvan Library", "Mystic Remora", "Night's Whisper", "Preordain",
    "L\u00f3rien Revealed",          # was ramp through its landcycling reminder
    # Card advantage worded without "draw". Impulse stood here until the
    # owner's decision of 2027-01-01 (card selection is not draw): see
    # test_not_draw and tests/test_owner_decisions_core.py.
    "Necropotence", "Fact or Fiction", "Dark Confidant",
    "Obsessive Pursuit",             # a Clue every turn
])
def test_draw(name):
    assert role(name) == "draw"
    assert "draw" in tags(name)


@pytest.mark.parametrize("name", [
    "Faithless Looting", "Careful Study", "Frantic Search",
    "Ledger Shredder",        # connive
    "Voldaren Epicure",       # a Blood token
    "Viscera Seer",           # scry
    "Cathartic Pyre", "Daretti, Scrap Savant",   # discard up to N, then draw that many
    "Ancient Excavation",     # discard a card for each card drawn
    "Shark Typhoon",          # cycling reminder only
    "Jace, Vryn's Prodigy",   # a looter
    "Impulse",                # look at four, put one in hand: selection
])
def test_not_draw(name):
    assert role(name) != "draw"
    assert "draw" not in tags(name)


@pytest.mark.parametrize("name", [
    "Cathartic Pyre", "Daretti, Scrap Savant", "Ancient Excavation",
    "Faithless Looting", "Careful Study",
])
def test_looting_is_read(name):
    assert is_looting(*card_text.text_and_types(card(name)))
    assert filtering_draw(card(name))


def test_looting_is_read_on_a_card_whose_text_is_in_its_faces():
    assert filtering_draw(card("Jace, Vryn's Prodigy"))


@pytest.mark.parametrize("name", ["Rhystic Study", "Brainstorm", "Harmonize",
                                  "Necropotence"])
def test_real_draw_is_not_looting(name):
    assert not is_looting(*card_text.text_and_types(card(name)))


@pytest.mark.parametrize("name", [
    "Swords to Plowshares", "Path to Exile", "Beast Within", "Chaos Warp",
    "Boomerang", "Capsize",                         # bounce
    "Unexpectedly Absent", "Condemn",               # tucks
    "Skinrender",                                   # -1/-1 counters
    "Pacifism", "Darksteel Mutation", "Song of the Dryads",
    "Imprisoned in the Moon", "Kenrith's Transformation", "Lignify",
    "Oubliette", "Parting Gust", "Reflector Mage", "Grave Pact",
    "Counterspell", "Muddle the Mixture", "Cathartic Pyre",
    "Bonecrusher Giant", "Witch Enchanter",         # text in card_faces
    "Desecrate Reality", "Prophetic Bolt",
])
def test_removal(name):
    assert role(name) == "removal"
    assert "removal" in tags(name)


@pytest.mark.parametrize("name", ["Flickerwisp", "Eldrazi Displacer",
                                  "Cloudshift", "Ephemerate"])
def test_flicker_is_not_removal(name):
    assert role(name) != "removal"
    assert "removal" not in tags(name)
    assert not rows(name)


def test_power_only_shrink_is_not_removal():
    assert "gets -2/-0" in card_text.rules_text(card("Jace, Vryn's Prodigy"))
    assert role("Jace, Vryn's Prodigy") == "threat"
    assert not rows("Jace, Vryn's Prodigy")


@pytest.mark.parametrize("name", [
    "Wrath of God", "Blasphemous Act", "Cyclonic Rift", "Toxic Deluge",
    "Farewell", "Bane of Progress", "Plague Wind",
    "Divine Reckoning", "Tragic Arrogance", "Slaughter the Strong",
    "Duneblast", "Living Death", "Wave of Reckoning", "Out of Time",
])
def test_wipe(name):
    assert role(name) == "wipe"
    assert "wipe" in tags(name)
    assert "board_wipe" in rows(name)


@pytest.mark.parametrize("name", [
    "Armageddon", "Ravages of War", "Sunder", "Omen of Fire",   # land denial
    "Opposition Agent",          # "they exile each card they find"
    "Hellcarver Demon",          # your own board
    "Natural Balance", "Limited Resources",                     # lands only
    "Liliana, Dreadhorde General",   # a planeswalker's last ability
])
def test_not_a_wipe(name):
    assert role(name) != "wipe"
    assert "wipe" not in tags(name)
    assert "board_wipe" not in rows(name)


@pytest.mark.parametrize("name", ["Bojuka Bog", "Rest in Peace", "Soul-Guide Lantern",
                                  "Relic of Progenitus", "Scavenging Ooze"])
def test_graveyard_hate_is_its_own_category(name):
    assert "graveyard_hate" in rows(name)
    assert rows(name) == {"graveyard_hate"}
    if name != "Bojuka Bog":                      # a land is tagged land only
        assert "graveyard_hate" in tags(name)


@pytest.mark.parametrize("name", [
    "Swiftfoot Boots", "Lightning Greaves", "Heroic Intervention",
    "Teferi's Protection", "Avacyn, Angel of Hope", "Flawless Maneuver",
])
def test_protection_is_a_grant(name):
    assert role(name) == "protection"
    assert "protection" in tags(name)


@pytest.mark.parametrize("name", [
    "Darksteel Colossus", "Blightsteel Colossus", "Progenitus",   # own keywords
    "Oubliette", "Out of Time",           # somebody else's creatures phased out
    "Darksteel Mutation",                 # indestructible given to the victim
    "Adrix and Nev, Twincasters",         # own ward
])
def test_own_keywords_and_enemy_phasing_are_not_protection(name):
    assert role(name) != "protection"
    assert "protection" not in tags(name)


@pytest.mark.parametrize("name", ["Imprisoned in the Moon", "Darksteel Mutation"])
def test_what_a_pacifying_aura_gives_its_victim_is_not_a_role(name):
    assert tags(name) == {"removal"}


@pytest.mark.parametrize("name", [
    "Demonic Tutor", "Mystical Tutor", "Green Sun's Zenith", "Natural Order",
    "Stoneforge Mystic",
    "Dimir House Guard",        # transmute, whose search is reminder text
])
def test_tutor(name):
    assert role(name) == "tutor"


@pytest.mark.parametrize("name", ["Cultivate", "Rampant Growth", "Nature's Lore"])
def test_a_land_search_is_ramp_not_a_tutor(name):
    assert role(name) == "ramp"


def test_a_planeswalker_keeps_the_role_of_what_it_does_every_turn():
    assert role("Kaito Shizuki") == "draw"      # its last ability searches


@pytest.mark.parametrize("name,expected", [
    ("Melira, Sylvok Outcast", "threat"),     # "lose infect", "can't get poison counters"
    ("Blind Obedience", "other"),             # extort reminder only
    ("Crypt Ghast", "ramp"),                  # extort reminder only
    ("Bloated Contaminator", "win_condition"),   # toxic
    ("Virulent Sliver", "win_condition"),        # poisonous
    ("Craterhoof Behemoth", "win_condition"),
    ("Blightsteel Colossus", "finisher"),        # infect
])
def test_finisher_and_win_condition(name, expected):
    assert role(name) == expected


# --------------------------------------------------------------------------- #
# Cards whose text is in card_faces (R01)
# --------------------------------------------------------------------------- #

def test_count_deck_roles_reads_card_faces(monkeypatch):
    monkeypatch.setattr(staples, "lookup_card", lookup)
    counts = staples.count_deck_roles(
        ["Bonecrusher Giant", "Witch Enchanter", "Fire // Ice", "Valakut Awakening"])
    assert counts == {"removal": 2, "draw": 2}


def test_commander_role_credit_reads_card_faces(monkeypatch):
    monkeypatch.setattr(staples, "lookup_card", lookup)
    assert staples.commander_role_credits(["Esika, God of the Tree"]) == {
        "ramp": staples.COMMANDER_ROLE_CREDIT}
    assert staples.commander_role_credits(["Birgi, God of Storytelling"]) == {
        "draw": staples.COMMANDER_ROLE_CREDIT}


def test_interaction_report_reads_card_faces():
    deck = "[Main]\n1 Bonecrusher Giant\n1 Witch Enchanter\n1 Fire // Ice\n"
    report = interaction_report(deck, lookup=lookup)
    assert report["interaction_total"] == 3
    assert "Bonecrusher Giant" in report["categories"]["creature_removal"]["cards"]
    assert "Fire // Ice" in report["categories"]["creature_removal"]["cards"]
    assert "Witch Enchanter" in report["categories"]["artifact_enchantment"]["cards"]


def test_interaction_report_does_not_load_forge_unless_asked(monkeypatch):
    from commander_builder import interaction

    def boom():
        raise AssertionError("the Forge corpus was loaded without being asked for")
    monkeypatch.setattr(interaction, "_default_loader", boom)
    assert interaction_report("[Main]\n1 Swords to Plowshares\n", lookup=lookup)


# --------------------------------------------------------------------------- #
# Interaction rows (R03, R11, R20)
# --------------------------------------------------------------------------- #

def test_ward_reminder_is_not_a_counterspell():
    assert "counter it unless" in card("Adrix and Nev, Twincasters")["oracle_text"]
    assert rows("Adrix and Nev, Twincasters") == set()
    assert rows("Counterspell") == {"stack"}
    assert rows("Muddle the Mixture") == {"stack"}


def test_desecrate_reality_is_still_removal_without_its_reminder():
    assert {"creature_removal", "artifact_enchantment"} <= rows("Desecrate Reality")


@pytest.mark.parametrize("name,expected", [
    ("Boomerang", {"creature_removal", "artifact_enchantment"}),
    ("Capsize", {"creature_removal", "artifact_enchantment"}),
    ("Into the Roil", {"creature_removal", "artifact_enchantment"}),
    ("Unexpectedly Absent", {"creature_removal", "artifact_enchantment"}),
    ("Song of the Dryads", {"creature_removal", "artifact_enchantment"}),
    ("Condemn", {"creature_removal"}),
    ("Pacifism", {"creature_removal"}),
    ("Darksteel Mutation", {"creature_removal"}),
    ("Kenrith's Transformation", {"creature_removal"}),
    ("Lignify", {"creature_removal"}),
    ("Imprisoned in the Moon", {"creature_removal"}),
    ("Oubliette", {"creature_removal"}),
    ("Skinrender", {"creature_removal"}),
    ("Grave Pact", {"creature_removal"}),
    ("Reflector Mage", {"creature_removal"}),
])
def test_bounce_tucks_counters_and_pacifying_auras_are_in_the_matrix(name, expected):
    assert rows(name) == expected


def test_flashback_is_not_flash():
    for name in ("Silent Departure", "Rite of Oblivion"):
        text, types = card_text.text_and_types(card(name))
        assert "Flashback" in text and "Sorcery" in types
        assert not is_instant_speed(text, types)
    assert is_instant_speed(*card_text.text_and_types(card("Ambush Viper")))   # Flash
    assert is_instant_speed(*card_text.text_and_types(card("Counterspell")))


# --------------------------------------------------------------------------- #
# Stax (R26), commander eligibility (R06), commander reading (R23, R24)
# --------------------------------------------------------------------------- #

def test_split_second_reminder_is_not_stax():
    grip = card("Krosan Grip")["oracle_text"]
    assert "players can't cast spells" in grip
    assert stax_categories(grip) == set()


def test_grist_is_an_eligible_commander():
    grist = card("Grist, the Hunger Tide")
    assert "Creature" not in grist["type_line"]
    assert "can be your commander" not in grist["oracle_text"].lower()
    assert dl.is_eligible_commander(grist) is True


def test_grist_deck_is_legal():
    grist = card("Grist, the Hunger Tide")
    bog = card("Bojuka Bog")

    def find(name):
        return grist if name.startswith("Grist") else card("Sol Ring") \
            if name == "Sol Ring" else bog
    report = dl.validate_deck(
        "[Commander]\n1 Grist, the Hunger Tide\n[Main]\n1 Sol Ring\n", lookup=find)
    assert "COMMANDER_INELIGIBLE" not in report.codes()


@pytest.mark.parametrize("name", ["Kaito Shizuki", "Counterspell",
                                  "Oubliette", "Sol Ring"])
def test_other_noncreatures_are_still_not_commanders(name):
    assert dl.is_eligible_commander(card(name)) is False


def test_non_human_does_not_name_human():
    kinnan = cr.read_commander(card("Kinnan, Bonder Prodigy"),
                               "Kinnan, Bonder Prodigy")
    assert "non-Human" in card("Kinnan, Bonder Prodigy")["oracle_text"]
    assert "Human" not in kinnan.types
    sentinel = cr.read_card(card("Esper Sentinel"), kinnan, "Esper Sentinel")
    assert not [r for r in sentinel.relations if r.kind == "type"]
    assert staples.detect_tribal_type(
        card("Kinnan, Bonder Prodigy")["oracle_text"], "") != "Human"


def test_haste_and_untap_wordings_are_read_for_krenko():
    krenko = cr.read_commander(card("Krenko, Mob Boss"), "Krenko, Mob Boss")
    for name in ("Swiftfoot Boots", "Lightning Greaves", "Thornbite Staff"):
        reading = cr.read_card(card(name), krenko, name)
        assert reading.tier == "engine", name
        assert any(r.kind == "fuel" for r in reading.relations), name


# --------------------------------------------------------------------------- #
# Targets and floors (R05): ONE place
# --------------------------------------------------------------------------- #

def test_owner_targets_and_floors():
    assert staples.CATEGORY_TARGETS == {
        "ramp": 10, "draw": 12, "removal": 10, "wipes": 3,
        "graveyard_hate": 1, "lands": 37}
    assert staples.CATEGORY_FLOORS == {
        "ramp": 8, "draw": 10, "removal": 8, "wipes": 2,
        "graveyard_hate": 1, "lands": 35}
    assert staples.ROLE_FLOORS == {
        "ramp": 8, "draw": 10, "removal": 8, "wipe": 2,
        "graveyard_hate": 1, "land": 35}
    assert (staples.LAND_TARGET, staples.LAND_FLOOR) == (37, 35)
    assert (staples.GRAVEYARD_HATE_TARGET, staples.GRAVEYARD_HATE_FLOOR) == (1, 1)
    assert {r: staples.ROLE_TARGETS[r] for r in ("ramp", "draw", "removal", "wipe")} == {
        "ramp": 10, "draw": 12, "removal": 10, "wipe": 3}


def test_bundled_swap_process_agrees_with_staples():
    from commander_builder.swap_process import (
        DEFAULT_SPEC_PATH, FLOOR_CATEGORY_TAG, load_swap_process,
    )
    spec = load_swap_process(DEFAULT_SPEC_PATH)
    assert dict(spec.targets) == staples.CATEGORY_TARGETS
    assert dict(spec.floors) == staples.CATEGORY_FLOORS
    assert dict(FLOOR_CATEGORY_TAG) == staples.CATEGORY_ROLE


def test_a_role_is_full_at_its_target_never_below_it():
    for category, target in staples.CATEGORY_TARGETS.items():
        role_name = staples.CATEGORY_ROLE[category]
        ceiling = staples.ROLE_SATURATION_THRESHOLDS.get(role_name)
        if ceiling is not None:
            assert ceiling >= target, role_name
            assert not staples.is_role_saturated(role_name, target - 1)
    assert not staples.is_role_saturated("draw", 11)
    assert staples.is_role_saturated("draw", 12)
    assert not staples.is_role_saturated("removal", 9)
    assert staples.is_role_saturated("removal", 10)
    for role_name, floor in staples.ROLE_FLOORS.items():
        if role_name in staples.ROLE_TARGETS:
            assert floor <= staples.ROLE_TARGETS[role_name]


# --------------------------------------------------------------------------- #
# The Forge-script reading (R18), real scripts
# --------------------------------------------------------------------------- #

FORGE_SCRIPTS = FIXTURES / "forge_scripts_rules_review_2027-01-01"


def _forge(name: str) -> set:
    from commander_builder.forge_script_parser import parse_card_script
    from commander_builder.interaction import forge_categories
    return forge_categories(parse_card_script(
        (FORGE_SCRIPTS / f"{name}.txt").read_text("utf-8")))


@pytest.mark.parametrize("script,expected", [
    ("armageddon", set()),                    # land denial is never a wipe
    ("flame_rift", set()),                    # damage to players only
    ("abrupt_decay", {"creature_removal", "artifact_enchantment"}),   # not a counterspell
    ("supreme_verdict", {"board_wipe"}),      # not a counterspell
    ("cloudshift", set()),                    # a flicker of your own creature
    ("wrath_of_god", {"board_wipe"}),
    ("counterspell", {"stack"}),
    # 2027-01-01: a flicker of ANY permanent is not removal either; an
    # exile followed by something else (life gain) still is.
    ("eldrazi_displacer", set()),
    ("swords_to_plowshares", {"creature_removal"}),
])
def test_forge_script_categories(script, expected):
    assert _forge(script) == expected


def test_forge_adds_to_the_text_reading_and_never_replaces_it():
    """Cyclonic Rift read from a script without its overload SVar was
    single-target removal only; the text shows the wipe."""
    from commander_builder.forge_script_parser import parse_card_script
    from commander_builder.interaction import classify_interaction
    text, types = card_text.text_and_types(card("Cyclonic Rift"))
    script = parse_card_script((FORGE_SCRIPTS / "cloudshift.txt").read_text("utf-8"))
    assert "board_wipe" in classify_interaction(text, types, script=script)


# --------------------------------------------------------------------------- #
# Game Changers: an expired cache and a failed fetch (R16)
# --------------------------------------------------------------------------- #

def test_expired_cache_is_kept_when_the_fetch_fails(tmp_path, monkeypatch):
    import os
    import time
    import commander_builder.game_changers as gc

    removed = "Gamble"
    assert removed in gc._FALLBACK
    cache = tmp_path / "gc.json"
    cache.write_text(json.dumps({"cards": sorted(gc._FALLBACK - {removed}),
                                 "categories": {}}), encoding="utf-8")
    old = time.time() - 8 * 86400
    os.utime(cache, (old, old))
    monkeypatch.setattr(gc, "CACHE_PATH", cache)

    def down(*_a, **_k):
        raise OSError("network down")
    monkeypatch.setattr(gc, "_http_get_text", down)
    gc.clear_memo()
    try:
        assert not gc._cache_is_fresh(cache)
        loaded = gc.load_game_changers()
        assert removed not in loaded
        assert loaded == gc.offline_game_changers()
        assert gc._LAST_FETCH_DEGRADED is True      # the next call retries
        assert json.loads(cache.read_text("utf-8"))["categories"] == {}   # not rewritten
    finally:
        gc.clear_memo()


def test_failed_fetch_without_a_cache_still_gives_the_bundled_list(tmp_path, monkeypatch):
    import commander_builder.game_changers as gc
    monkeypatch.setattr(gc, "CACHE_PATH", tmp_path / "missing.json")

    def down(*_a, **_k):
        raise OSError("network down")
    monkeypatch.setattr(gc, "_http_get_text", down)
    gc.clear_memo()
    try:
        assert gc.fetch_game_changers() == set(gc._FALLBACK)
    finally:
        gc.clear_memo()


def test_untrusted_expired_cache_is_not_served(tmp_path, monkeypatch):
    import os
    import time
    import commander_builder.game_changers as gc
    cache = tmp_path / "gc.json"
    cache.write_text(json.dumps({"cards": ["Sol Ring", "Gamble"]}), encoding="utf-8")
    old = time.time() - 8 * 86400
    os.utime(cache, (old, old))
    monkeypatch.setattr(gc, "CACHE_PATH", cache)

    def down(*_a, **_k):
        raise OSError("network down")
    monkeypatch.setattr(gc, "_http_get_text", down)
    gc.clear_memo()
    try:
        assert gc.fetch_game_changers() == set(gc._FALLBACK)
    finally:
        gc.clear_memo()


# --------------------------------------------------------------------------- #
# Names: combos and Game Changers use collection.match_key (R22, X2)
# --------------------------------------------------------------------------- #

def test_combo_is_found_when_the_deck_spells_a_name_without_its_accent():
    from commander_builder.combo_detection import detect_combos_in_deck
    accented = card("Gilraen, D\u00fanedain Protector")["name"]
    assert "\u00fa" in accented
    # The real row, copied whole on 2027-01-01 from the committed
    # data/combos_top1500.json (the suite pins ``load_combos`` to the
    # 20-entry fallback, which does not hold it).
    rows = [{
        "cards": ["Gilraen, D\u00fanedain Protector", "Village Bell-Ringer"],
        "produces": ("Infinite creature ETB; Infinite creature LTB; Infinite mana "
                     "creatures you control can produce; Infinite untap of "
                     "creatures you control"),
        "popularity": 5696, "identity": "W",
    }]
    with_accent = detect_combos_in_deck(
        f"[Main]\n1 Village Bell-Ringer\n1 {accented}\n", rows, lookup=lookup)
    plain = detect_combos_in_deck(
        "[Main]\n1 Village Bell-Ringer\n1 Gilraen, Dunedain Protector\n", rows,
        lookup=lookup)
    assert len(with_accent) == 1
    assert [c["cards"] for c in plain] == [c["cards"] for c in with_accent]


def test_combo_name_keys_fold_apostrophes_and_faces():
    from commander_builder.combo_detection import deck_name_keys, in_deck_keys
    keys = deck_name_keys(["Jeska\u2019s Will", "Valakut Awakening"])
    assert in_deck_keys("Jeska's Will", keys)
    assert in_deck_keys("Valakut Awakening // Valakut Stoneforge", keys)
    assert not in_deck_keys("Sol Ring", keys)


def test_game_changer_is_counted_with_a_typographic_apostrophe():
    from commander_builder.bracket_audit import offline_game_changers
    from commander_builder.bracket_estimator import _count_game_changers
    assert card("Jeska's Will")["name"] == "Jeska's Will"
    with offline_game_changers():
        assert _count_game_changers({"jeska's will"})[1] == ["Jeska's Will"]
        assert _count_game_changers({"jeska\u2019s will"})[1] == ["Jeska's Will"]
        assert _count_game_changers({"sol ring"}) == (0, [])


# --------------------------------------------------------------------------- #
# Average mana value counts a spell with a land on the back (X3)
# --------------------------------------------------------------------------- #

def test_average_mana_value_counts_a_spell_front_mdfc():
    from commander_builder.bracket_estimator import _derive_avg_cmc
    restoration = card("Sea Gate Restoration")
    assert restoration["type_line"] == "Sorcery // Land" and restoration["cmc"] == 7.0
    assert card("Llanowar Elves")["cmc"] == 1.0
    deck = "[Main]\n1 Sea Gate Restoration\n1 Llanowar Elves\n1 Bojuka Bog\n"
    assert _derive_avg_cmc(deck, lookup) == 4.0


# --------------------------------------------------------------------------- #
# A commander's name is not an archetype hint (R17)
# --------------------------------------------------------------------------- #

def test_filename_hint_ignores_words_of_the_commanders_name(tmp_path):
    from commander_builder.archetype import _filename_hint, classify
    assert card("Etali, Primal Storm")["name"] == "Etali, Primal Storm"
    name = "[USER] Etali, Primal Storm [B3].dck"
    assert _filename_hint(name) == "combo"                        # no deck read
    assert _filename_hint(name, ["Etali, Primal Storm"]) is None
    assert _filename_hint("[USER] She-Hulk [B3].dck",
                          ["She-Hulk, Jennifer Walters"]) is None
    assert _filename_hint("[USER] Kolaghan Storm's Fury [B3].dck",
                          ["Kolaghan, the Storm's Fury"]) is None
    assert _filename_hint("[USER] Leela [B3].dck", ["Leela, Sevateem Warrior"]) is None
    # A hint word that is not part of the name still counts.
    assert _filename_hint("[USER] Etali Storm Combo [B4].dck",
                          ["Etali, Primal Storm"]) == "combo"
    assert _filename_hint("[USER] Storm Combo [B4].dck", ["Kess, Dissident Mage"]) == "combo"

    deck = tmp_path / name
    deck.write_text("[Commander]\n1 Etali, Primal Storm\n[Main]\n99 Mountain\n",
                    encoding="utf-8")
    assert classify(deck) != "combo"
    combo = tmp_path / "[USER] Etali Storm Combo [B4].dck"
    combo.write_text("[Commander]\n1 Etali, Primal Storm\n[Main]\n99 Mountain\n",
                     encoding="utf-8")
    assert classify(combo) == "combo"


# --------------------------------------------------------------------------- #
# Never cut Sol Ring: the corpus-norms steer (R04, the stage in this lane)
# --------------------------------------------------------------------------- #

def test_norms_steer_never_swaps_out_sol_ring_or_arcane_signet():
    from commander_builder import corpus_themes as ct
    ramp = ["Cultivate", "Kodama's Reach", "Farseek", "Rampant Growth",
            "Arcane Signet", "Fellwar Stone", "Thought Vessel", "Mind Stone",
            "Commander's Sphere", "Worn Powerstone", "Nature's Lore",
            "Three Visits", "Sol Ring", "Skyshroud Claim"]
    roles = {n: "ramp" for n in ramp}
    roles["Bident of Thassa"] = "draw"
    mv = {n: 3.0 for n in ramp}
    mv.update({"Sol Ring": 1.0, "Arcane Signet": 2.0, "Mind Stone": 2.0,
               "Fellwar Stone": 2.0, "Thought Vessel": 2.0})
    cluster = {"signature_cards": [{"card": "Bident of Thassa"}],
               "cmc_mean_median": 3.1, "role_medians": {"ramp": 10, "draw": 10}}
    new, notes = ct.norms_steer(
        list(ramp), label="tokens-go-wide", cluster=cluster, role_of=roles.get,
        ci_ok=lambda n: True, reserved_keys=set(), mv_of=mv.get)
    assert notes and "Bident of Thassa" in new      # the steer still happens
    # Owner decision 2027-01-01: only Sol Ring, Arcane Signet and Command
    # Tower are held. Until then this loop also named Mind Stone, Fellwar
    # Stone and Thought Vessel, which the steer may now shed.
    for staple in ("Sol Ring", "Arcane Signet"):
        assert staple in new, staple
    assert "Sol Ring" not in notes[0]
