"""The four gaps Commander Spellbook's second opinion showed in the tool's
own bracket checks (2026-12-26): mass land denial, extra turns, the ban
list, and lock combos.

Every card text and reply here is REAL:

* ``fixtures/scryfall_bracket_card_pools_2026-12-26.json.gz``: 1,117
  Scryfall card objects (every extra-turn card, Scryfall's whole
  mass-land-denial tag, broad land-text searches, and named controls),
  captured through the CI capture lane;
* ``fixtures/wotc_mass_land_denial_definition_2026-12-26.txt`` and
  ``fixtures/wotc_banned_restricted_commander_2026-12-26.txt``: verbatim
  segments of WotC's own pages, same capture run;
* ``fixtures/spellbook_bracket_2026-12-26.json``: nine real Spellbook
  replies, with ``fixtures/win_routes_oracle.json.gz`` for those decks'
  oracle text;
* ``data/combos_top1500.json`` and ``data/combos_two_card_supplement.json``:
  Commander Spellbook's combo data.

Nothing here reaches the network.
"""
from __future__ import annotations

import gzip
import html
import json
import re
from datetime import date
from pathlib import Path

import pytest

from commander_builder import ban_list
from commander_builder import bracket_audit as ba
from commander_builder import bracket_card_rules as rules
from commander_builder import bracket_estimator as be
from commander_builder import combo_detection as cd
from commander_builder import spellbook_bracket as sb
from commander_builder import swap_process
from commander_builder._card_list_refresh import bracket_lists_from_cards

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
POOL_FILE = json.loads(gzip.open(
    FIXTURES / "scryfall_bracket_card_pools_2026-12-26.json.gz").read().decode("utf-8"))
POOL = POOL_FILE["cards"]
SEARCHES = [s["q"] for s in POOL_FILE["_provenance"]["searches"]]
DECK_ORACLE = json.loads(gzip.open(
    FIXTURES / "win_routes_oracle.json.gz").read().decode("utf-8"))["cards"]
SPELLBOOK = json.loads(
    (FIXTURES / "spellbook_bracket_2026-12-26.json").read_text("utf-8"))["decks"]
KEY = {"yuriko": "a01ea461eff56f88", "atraxa": "a13cd7aceb65b673",
       "rograkh": "f697fd5b706fc5c5", "hearthhull": "fcae28235249fd4a",
       "atogatog": "3aef8859d3ade851", "sisay": "991201aed65bec91",
       "szarel": "59212fc24cd18337", "silverquill": "8a2630085a52ce88"}
SHIPPED = REPO / "src" / "commander_builder" / "data" / "combos_top1500.json"


def _git_ignores(path) -> bool:
    import shutil
    import subprocess
    if not shutil.which("git"):
        pytest.skip("git is not on PATH")
    return subprocess.run(["git", "check-ignore", "-q", str(path)],
                          cwd=REPO).returncode == 0
SUPPLEMENT = REPO / "src" / "commander_builder" / "data" / "combos_two_card_supplement.json"


def _tagged(query: str) -> set[str]:
    index = SEARCHES.index(query)
    return {name for name, card in POOL.items() if index in card["in"]}


def _counted(rule) -> set[str]:
    return {n for n, c in POOL.items() if (v := rule(c)) and v.counted}


def _shape(rule, name: str):
    verdict = rule(POOL[name])
    return verdict.shape if verdict else None


def _deck_text(which: str) -> str:
    req = SPELLBOOK[KEY[which]]["request"]
    return "\n".join(
        ["[metadata]", f"Name={which}", "[Commander]"]
        + [f"{c['quantity']} {c['card']}" for c in req["commanders"]]
        + ["[Main]"] + [f"{c['quantity']} {c['card']}" for c in req["main"]]) + "\n"


def _deck(*cards: str, commander: str = "Trostani, Selesnya's Voice") -> str:
    return (f"[metadata]\nName=t\n[Commander]\n1 {commander}\n[Main]\n"
            + "".join(f"1 {c}\n" for c in cards))


def _oracle(name: str) -> dict:
    return DECK_ORACLE.get(name) or DECK_ORACLE[name.split(" // ")[0]]


@pytest.fixture(autouse=True)
def offline_game_changers():
    """The estimator refreshes a stale Game Changers cache over the
    network; pin it to the offline list, as the audit itself does."""
    with ba.offline_game_changers():
        yield


@pytest.fixture
def real_combos(monkeypatch):
    """The shipped combo list and its two-card supplement (conftest pins
    every other test to the 20-entry fallback)."""
    monkeypatch.setattr(cd, "SHIPPED_COMBO_PATH", SHIPPED)
    monkeypatch.setattr(cd, "SUPPLEMENT_COMBO_PATH", SUPPLEMENT)
    monkeypatch.setattr(cd, "_COMBOS_CACHE", None)


@pytest.fixture
def deck_snapshots(tmp_path, monkeypatch):
    """A local oracle snapshot store holding the real oracle rows of the
    captured decks' cards, so the estimator's snapshot path runs."""
    import commander_builder.scryfall_client as sc
    store = tmp_path / "oracle_snapshots"
    store.mkdir()
    monkeypatch.setattr(sc, "CACHE_DIR", store)
    monkeypatch.setattr(be, "_SNAPSHOT_VERDICTS", {})
    for name, card in DECK_ORACLE.items():
        for alias in {name, name.split(" // ")[0]}:
            sc._cache_path(alias).write_text(json.dumps(card), encoding="utf-8")
    return store


# --------------------------------------------------------------------------- #
# The official wording the rules implement
# --------------------------------------------------------------------------- #
def test_the_official_definition_is_pinned_and_its_five_examples_count():
    text = (FIXTURES / "wotc_mass_land_denial_definition_2026-12-26.txt").read_text("utf-8")
    assert ("These cards regularly destroy, exile, and bounce other lands, keep "
            "lands tapped, or change what mana is produced by four or more lands "
            "per player without replacing them.") in text
    examples = re.findall(r"<auto-card>(.*?)</auto-card>", text)
    assert examples == ["Armageddon", "Ruination", "Sunder", "Winter Orb", "Blood Moon"]
    assert {name: _shape(rules.mass_land_denial, name) for name in examples} == {
        "Armageddon": "removes_all_lands", "Ruination": "removes_all_lands",
        "Sunder": "removes_all_lands", "Winter Orb": "keeps_lands_tapped",
        "Blood Moon": "changes_mana"}


def test_the_old_hand_lists_missed_most_of_it():
    """Why the lists were replaced: what the two hand-kept lists (16 and
    13 names, as they stood on master at 1397f77) covered."""
    old_mld = {"Armageddon", "Ravages of War", "Catastrophe", "Cataclysm",
               "Wildfire", "Obliterate", "Jokulhaups", "Decree of Annihilation",
               "Sunder", "Fall of the Thran", "Global Ruin", "Impending Disaster",
               "Keldon Firebombers", "Epicenter", "Burning of Xinye", "Death Cloud"}
    old_turns = {"Time Warp", "Temporal Manipulation", "Walk the Aeons",
                 "Time Stretch", "Nexus of Fate", "Expropriate", "Alrund's Epiphany",
                 "Temporal Mastery", "Part the Waterveil", "Capture of Jingzhou",
                 "Temporal Trespass", "Karn's Temporal Sundering", "Savor the Moment"}
    # Nothing the old lists held was dropped ...
    assert old_mld <= _counted(rules.mass_land_denial)
    assert old_turns <= _counted(rules.extra_turn)
    # ... and three of WotC's own five examples were not on the old list.
    assert {"Ruination", "Winter Orb", "Blood Moon"} & old_mld == set()
    assert len(_counted(rules.mass_land_denial)) == 95
    assert len(_counted(rules.extra_turn)) == 51


# --------------------------------------------------------------------------- #
# Extra turns
# --------------------------------------------------------------------------- #
def test_extra_turns_over_every_card_that_mentions_one():
    """All 62 cards whose text says "extra turn", and Scryfall's 59-card
    extra-turn tag: the rule counts the tag minus exactly eight cards, and
    nothing the tag leaves out."""
    tagged = _tagged("otag:extra-turn")
    mentions = _tagged('o:"extra turn"')
    assert (len(tagged), len(mentions)) == (59, 62)
    counted = _counted(rules.extra_turn)
    assert counted <= tagged
    assert {n: _shape(rules.extra_turn, n) for n in sorted(tagged - counted)} == {
        # The turn goes to an opponent.
        "Emrakul, the Promised End": "extra_turn_opponent",
        "Eon Frolicker": "extra_turn_opponent",
        "Perch Protection": "extra_turn_opponent",
        # Only from a loyalty ability costing six or more (WotC's Ral
        # Zarek example: "quite unlikely he'll ever ultimate").
        "Ichormoon Gauntlet": "extra_turn_ultimate",
        "Mu Yanling": "extra_turn_ultimate",
        "Ral Zarek": "extra_turn_ultimate",
        "Teferi, Master of Time": "extra_turn_ultimate",
        "Teferi, Timebender": "extra_turn_ultimate",
    }
    # Text that only PREVENTS extra turns is no verdict at all.
    for name in sorted(mentions - tagged):
        assert rules.extra_turn(POOL[name]) is None, name
    assert sorted(mentions - tagged) == [
        "Gerrard's Hourglass Pendant", "Stranglehold", "Trouble in Pairs"]


def test_an_extra_turn_that_loses_the_game_is_still_an_extra_turn():
    """The Rograkh / Silas list: Final Fortune, Last Chance and Warrior's
    Oath were not on the old list."""
    for name in ("Final Fortune", "Last Chance", "Warrior's Oath", "Chance for Glory"):
        assert "you lose the game" in POOL[name]["oracle_text"]
        assert _shape(rules.extra_turn, name) == "extra_turn", name
    assert rules.SHAPES["extra_turn"] == "gives its controller an extra turn"


def test_the_ral_zarek_wording_is_in_the_pinned_announcement():
    text = (FIXTURES / "wotc_brackets_announcement_2026-12-14.txt").read_text("utf-8")
    assert "quite unlikely he'll ever ultimate" in text
    assert "no more than one extra-turn card per deck" in text
    assert "−7" in POOL["Ral Zarek"]["oracle_text"]  # the cost the rule reads


# --------------------------------------------------------------------------- #
# Mass land denial
# --------------------------------------------------------------------------- #
#: Cards Scryfall's community tag (and Commander Spellbook, which flags
#: the same cards) calls mass land denial and the rule does not count,
#: each with the reason. Changing the rule changes this table.
TAG_ONLY = {
    # A planeswalker's last loyalty ability: shown, not counted.
    "Ajani Vengeant": "land_denial_ultimate",
    "Dovin Baan": "land_denial_ultimate",
    "Gideon, Champion of Justice": "land_denial_ultimate",
    "Liliana of the Veil": "land_denial_ultimate",
    # Also last abilities, of permanents in general (no land is named).
    "Liliana, Dreadhorde General": None,
    "Nicol Bolas, Planeswalker": None,
    # The player chooses which permanents to give up; lands are not named.
    "Curse of the Cabal": None, "Pox Plague": None, "Rakdos the Defiler": None,
    "Whims of the Fates": None,
    # A choice that need not be a land ("a creature or land", "an Island
    # or blue permanent").
    "Tainted Aether": None, "Nature's Wrath": None,
    # One land, once, or one land at a time by target.
    "Razing Snidd": None, "Shivan Harvest": None, "Volcanic Awakening": None,
    "Break the Ice": None,
    # A narrow class of lands or a colour tax, not lands in general.
    "Drought": None, "Freyalise's Radiance": None, "Tsabo's Web": None,
    "Illusionary Terrain": None,
    # Arguable, no shape written: one land a turn that still makes mana
    # (Quicksilver Fountain), phasing (Equipoise), counters that stop an
    # untap (Temporal Distortion), a redistribution (Thieves' Auction).
    "Quicksilver Fountain": None, "Equipoise": None,
    "Temporal Distortion": None, "Thieves' Auction": None,
    # Not a Magic effect on lands at all (an Un-card, tagged in error).
    "Number Crunch": None,
}
#: Counted by the rule, not tagged by Scryfall.
RULE_ONLY = {
    # "Destroy X target lands": the same shape as the tagged Avalanche.
    "Orcish Settlers": "removes_many_lands", "Scorched Earth": "removes_many_lands",
    # An Un-card (not legal in Commander): "Exile all lands", then deals them back.
    "Gerrymandering": "removes_all_lands",
}


def test_mass_land_denial_against_scryfalls_tag_card_by_card():
    tagged = _tagged("otag:mass-land-denial")
    counted = _counted(rules.mass_land_denial)
    assert len(tagged) == 117 and len(POOL) == 1117
    assert len(tagged & counted) == 92
    assert {n: _shape(rules.mass_land_denial, n) for n in sorted(tagged - counted)} == \
        dict(sorted(TAG_ONLY.items()))
    assert {n: _shape(rules.mass_land_denial, n) for n in sorted(counted - tagged)} == \
        dict(sorted(RULE_ONLY.items()))


@pytest.mark.parametrize("name, shape", [
    ("Armageddon", "removes_all_lands"), ("Jokulhaups", "removes_all_lands"),
    ("Worldfire", "removes_all_lands"), ("Upheaval", "removes_all_lands"),
    ("Boom // Bust", "removes_all_lands"), ("Wake of Destruction", "removes_all_lands"),
    ("Boil", "removes_lands_of_a_type"), ("Raiding Party", "removes_lands_of_a_type"),
    ("Wildfire", "removes_many_lands"), ("Cataclysm", "removes_many_lands"),
    ("Pox", "removes_many_lands"), ("Burning of Xinye", "removes_many_lands"),
    ("Mana Vortex", "recurring_land_loss"), ("Destructive Flow", "recurring_land_loss"),
    ("Stoneshaker Shaman", "recurring_land_loss"), ("Desolation", "recurring_land_loss"),
    ("Burning Sands", "recurring_land_loss"), ("Mana Breach", "recurring_land_loss"),
    ("Price of Glory", "recurring_land_loss"), ("Storm Cauldron", "recurring_land_loss"),
    ("Winter Orb", "keeps_lands_tapped"), ("Static Orb", "keeps_lands_tapped"),
    ("Stasis", "keeps_lands_tapped"), ("Back to Basics", "keeps_lands_tapped"),
    ("Rising Waters", "keeps_lands_tapped"), ("Hokori, Dust Drinker", "keeps_lands_tapped"),
    ("Blood Moon", "changes_mana"), ("Magus of the Moon", "changes_mana"),
    ("Harbinger of the Seas", "changes_mana"), ("Contamination", "changes_mana"),
    ("Ritual of Subdual", "changes_mana"), ("Naked Singularity", "changes_mana"),
    ("Hall of Gemstone", "changes_mana"),
])
def test_each_shape_on_real_cards(name, shape):
    assert _shape(rules.mass_land_denial, name) == shape


@pytest.mark.parametrize("name, why", [
    ("Strip Mine", "one land by target"),
    ("Wasteland", "one land by target"),
    ("Smallpox", "one land each, once"),
    ("Vorinclex, Voice of Hunger", "WotC: 'doesn't fully fit our description'"),
    ("Urborg, Tomb of Yawgmoth", "lands gain a type, they lose nothing"),
    ("Yavimaya, Cradle of Growth", "lands gain a type, they lose nothing"),
    ("Damping Sphere", "only lands that make two or more mana"),
    ("Root Maze", "lands enter tapped; they untap normally"),
    ("Kismet", "lands enter tapped; they untap normally"),
    ("Pale Moon", "one turn only"),
    ("Pulse of Llanowar", "your own lands"),
    ("Harvest Mage", "your own lands"),
    ("Scourglass", "'except for artifacts and lands'"),
    ("Elspeth Tirel", "'except for lands and tokens'"),
    ("Cyclone Summoner", "'except for Giants, Wizards, and lands'"),
    ("Return of the Nightstalkers", "'destroy all Swamps you control'"),
    ("Destructive Urge", "a combat-damage trigger on one player"),
    ("Tangle Wire", "taps permanents of the player's choice"),
    ("Smokestack", "sacrifices permanents of the player's choice"),
    ("Sol Ring", "not a land card at all"),
])
def test_what_is_not_mass_land_denial(name, why):
    assert rules.mass_land_denial(POOL[name]) is None, why


def test_planetary_annihilation_is_not_counted():
    """It is in a WotC preconstructed deck (the World Shaper list of the
    capture) and leaves every player six lands; Limited Resources, which
    leaves five, is counted (and banned)."""
    card = DECK_ORACLE["Planetary Annihilation"]
    assert card["oracle_text"].startswith("Each player chooses six lands they control")
    assert rules.mass_land_denial(card) is None
    assert _shape(rules.mass_land_denial, "Limited Resources") == "removes_many_lands"


def test_vorinclex_is_named_by_wotc_as_not_fitting():
    # The sentence is in the page the definition fixture was cut from; the
    # card stays out of this class and is a Game Changer instead.
    assert "doesn't untap during its controller's next untap step" in \
        POOL["Vorinclex, Voice of Hunger"]["oracle_text"]
    assert rules.mass_land_denial(POOL["Vorinclex, Voice of Hunger"]) is None


def test_bundled_lists_are_the_rules_output_over_the_captured_pool():
    bundled = json.loads((REPO / "src/commander_builder/data/bracket_card_lists.json")
                         .read_text("utf-8"))
    fresh = bracket_lists_from_cards(POOL.values())
    assert bundled["extra_turn"] == fresh["extra_turn"]
    assert bundled["mass_land_denial"] == fresh["mass_land_denial"]
    assert bundled["_provenance"]["shapes"] == rules.SHAPES
    assert (len(be._EXTRA_TURN_CARDS), len(be._MLD_CARDS)) == (51, 95)
    assert "ral zarek" not in be._EXTRA_TURN_CARDS and "final fortune" in be._EXTRA_TURN_CARDS
    assert "sol ring" not in be._MLD_CARDS | be._EXTRA_TURN_CARDS


# --------------------------------------------------------------------------- #
# The estimator and the audit read the rules
# --------------------------------------------------------------------------- #
def test_two_lose_the_game_turns_floor_at_four():
    result = be.estimate_bracket(_deck("Final Fortune", "Last Chance"), declared=3)
    assert result["floor"] == 4
    assert result["signals"]["extra_turn_cards"] == ["final fortune", "last chance"]


def test_one_extra_turn_card_plus_ral_zarek_is_still_one():
    result = be.estimate_bracket(_deck("Time Warp", "Ral Zarek"), declared=3)
    assert result["signals"]["extra_turn_cards"] == ["time warp"]
    assert result["signals"]["extra_turn_shapes"] == {
        "ral zarek": "extra_turn_ultimate", "time warp": "extra_turn"}
    assert result["floor"] == 1
    assert ba.not_counted_notes(_deck("Time Warp", "Ral Zarek"), result["signals"]) == [
        "Ral Zarek: extra turn only from a loyalty ability costing six or more "
        "(not counted: WotC's Ral Zarek example)"]


@pytest.mark.parametrize("card", ["Winter Orb", "Blood Moon", "Mana Vortex", "Boil"])
def test_land_denial_beyond_the_old_list_floors_at_five(card):
    result = be.estimate_bracket(_deck(card), declared=4)
    assert result["floor"] == 5 and result["signals"]["mld_cards"] == [card.lower()]


def test_a_card_missing_from_the_bundled_list_is_read_from_its_snapshot(
        tmp_path, monkeypatch):
    """A card printed after the capture: the same rule, applied to the
    local oracle snapshot. Simulated by emptying the bundled list and
    writing the real Winter Orb and Final Fortune rows as snapshots."""
    import commander_builder.scryfall_client as sc
    monkeypatch.setattr(sc, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(be, "_CARD_LISTS", {"extra_turn": {}, "mass_land_denial": {}})
    monkeypatch.setattr(be, "_SNAPSHOT_VERDICTS", {})
    assert be.card_classes(["winter orb", "final fortune"]) == {
        "extra_turn": {}, "mass_land_denial": {}}  # no snapshot, no verdict
    for name in ("Winter Orb", "Final Fortune", "Strip Mine"):
        sc._cache_path(name).write_text(json.dumps(POOL[name]), encoding="utf-8")
    assert be.card_classes(["winter orb", "final fortune", "strip mine"]) == {
        "extra_turn": {"final fortune": "extra_turn"},
        "mass_land_denial": {"winter orb": "keeps_lands_tapped"}}
    # A broken snapshot is "no verdict", never an exception.
    sc._cache_path("Stasis").write_text("{not json", encoding="utf-8")
    assert be.card_classes(["stasis"]) == {"extra_turn": {}, "mass_land_denial": {}}


def test_audit_line_says_what_the_card_does(tmp_path):
    (tmp_path / "Moon [B3].dck").write_text(_deck("Blood Moon", "Winter Orb"), "utf-8")
    finding = ba.audit_deck(tmp_path / "Moon [B3].dck")
    assert finding["floor"] == 5 and finding["contradicted"]
    assert finding["reasons"] == [
        "mass land denial (Blood Moon: changes what mana lands produce; "
        "Winter Orb: keeps lands tapped) - only Bracket 5 allows it"]


# --------------------------------------------------------------------------- #
# Against Commander Spellbook's flags on the captured decks
# --------------------------------------------------------------------------- #
def _spellbook_flagged(field: str) -> dict[str, set[str]]:
    return {which: {c["card"]["name"] for c in SPELLBOOK[key]["response"]["cards"]
                    if c[field]} for which, key in KEY.items()}


def test_extra_turn_recall_and_precision_on_the_captured_decks():
    theirs = _spellbook_flagged("extraTurn")
    assert theirs["rograkh"] == {"Final Fortune", "Last Chance", "Warrior's Oath"}
    assert theirs["yuriko"] == {"Karn's Temporal Sundering", "Temporal Trespass"}
    for which, key in KEY.items():
        names = [c["card"]["name"] for c in SPELLBOOK[key]["response"]["cards"]]
        mine = {n for n in names
                if (v := rules.extra_turn(_oracle(n))) and v.counted}
        assert mine == theirs[which], which  # 5 of 5 found, nothing extra


def test_land_denial_on_the_atogatog_list_card_by_card():
    theirs = _spellbook_flagged("massLandDenial")
    assert len(theirs["atogatog"]) == 12
    assert all(not cards for which, cards in theirs.items() if which != "atogatog")
    verdicts = {n: ((v.shape, v.counted) if (v := rules.mass_land_denial(_oracle(n)))
                    else None) for n in sorted(theirs["atogatog"])}
    assert verdicts == {
        "Burning Sands": ("recurring_land_loss", True),
        "Contamination": ("changes_mana", True),
        "Desolation": ("recurring_land_loss", True),
        "Destructive Flow": ("recurring_land_loss", True),
        "Mana Vortex": ("recurring_land_loss", True),
        "Raiding Party": ("removes_lands_of_a_type", True),
        "Stoneshaker Shaman": ("recurring_land_loss", True),
        # Where Spellbook is wider than the official wording (see TAG_ONLY):
        "Liliana of the Veil": ("land_denial_ultimate", False),
        "Liliana, Dreadhorde General": None,
        "Nature's Wrath": None,
        "Rakdos the Defiler": None,
        "Tainted Aether": None,
    }
    # Nothing in any of the captured decks is counted that Spellbook left out.
    for which, key in KEY.items():
        for c in SPELLBOOK[key]["response"]["cards"]:
            name = c["card"]["name"]
            verdict = rules.mass_land_denial(_oracle(name))
            assert not (verdict and verdict.counted) or c["massLandDenial"], name


def test_the_estimator_finds_them_through_the_snapshot_store(deck_snapshots):
    result = be.estimate_bracket(_deck_text("atogatog"))
    assert result["floor"] == 5
    assert result["signals"]["mld_cards"] == [
        "burning sands", "contamination", "desolation", "destructive flow",
        "mana vortex", "raiding party", "stoneshaker shaman"]
    assert result["signals"]["mld_shapes"]["liliana of the veil"] == "land_denial_ultimate"
    rograkh = be.estimate_bracket(_deck_text("rograkh"))
    assert rograkh["signals"]["extra_turn_cards"] == [
        "final fortune", "last chance", "warrior's oath"]


# --------------------------------------------------------------------------- #
# The ban list
# --------------------------------------------------------------------------- #
def _official_banned() -> tuple[list[str], list[str]]:
    text = (FIXTURES / "wotc_banned_restricted_commander_2026-12-26.txt").read_text("utf-8")
    assert "<h3>Commander Banned Cards</h3>" in text
    items = [html.unescape(re.sub(r"<[^>]+>", "", item)).strip()
             for item in re.findall(r"<li>(.*?)</li>", text, re.S)]
    groups = [i for i in items if "Click" in i]
    return [i for i in items if "Click" not in i], groups


def test_bundled_ban_list_matches_wotcs_page_of_the_same_day():
    named, groups = _official_banned()
    assert len(named) == 40 and len(groups) == 4
    assert groups[0].startswith("25 cards with the Card Type")
    assert groups[1].startswith('9 cards that reference "playing for ante."')
    assert groups[3].startswith("Lutri, the Spellchaser - only banned as a companion")
    data = json.loads(ban_list.BUNDLED_PATH.read_text("utf-8"))
    assert data["as_of"] == "2026-12-26" and len(data["banned"]) == 81
    kinds: dict[str, list[str]] = {}
    for name, kind in data["banned"].items():
        kinds.setdefault(kind, []).append(name.split(" // ")[0])
    assert sorted(kinds["named"]) == sorted(named)
    assert {k: len(v) for k, v in kinds.items()} == {
        "named": 40, "conspiracy": 25, "ante": 9, "offensive": 7}
    # The list is Scryfall's answer of that day, not typed: the same 81
    # names are the ``banned:commander`` search of the card pool capture.
    assert set(data["banned"]) == _tagged("banned:commander")
    assert all(POOL[n]["legal_commander"] == "banned" for n in data["banned"])
    for name in ("Mana Crypt", "Dockside Extortionist", "Jeweled Lotus",
                 "Nadu, Winged Wisdom", "Flash"):
        assert name in data["banned"]
    # Sol Ring is legal, and so are the cards unbanned on 2026-12-14.
    for name in ("Sol Ring", "Griselbrand", "Sylvan Primordial",
                 "Lutri, the Spellchaser"):
        assert name not in data["banned"]


def _names(which: str) -> list[str]:
    req = SPELLBOOK[KEY[which]]["request"]
    return [c["card"] for zone in ("commanders", "main") for c in req[zone]]


def test_the_sisay_list_with_no_snapshots_at_all():
    report = ban_list.check_banned(_names("sisay"), lookup=lambda n: (None, None),
                                   today=date(2026, 12, 26))
    assert [b["card"] for b in report["banned"]] == ["Mana Crypt", "Flash"]
    assert report["banned"][0]["source"] == "Scryfall's Commander ban list of 2026-12-26"
    assert report["as_of"] == "2026-12-26" and report["unknown"] == 0
    assert report["from_list"] == report["checked"] == 100
    assert report["notes"] == []
    theirs = _spellbook_flagged("banned")
    assert theirs["sisay"] == {"Mana Crypt", "Flash"}
    for which in KEY:
        mine = ban_list.check_banned(_names(which), lookup=lambda n: (None, None))
        assert {b["card"] for b in mine["banned"]} == theirs[which], which


def test_the_newer_source_wins_per_card(tmp_path):
    crypt, ring = POOL["Mana Crypt"], POOL["Sol Ring"]
    assert (crypt["legal_commander"], ring["legal_commander"]) == ("banned", "legal")
    said_legal = {**crypt, "legal_commander": "legal"}  # a snapshot from before the ban

    def at(card, when):
        return lambda name: (card, when)
    # Older than the list: the list answers, so the ban is not hidden.
    old = ban_list.check_banned(["Mana Crypt"], lookup=at(said_legal, date(2024, 1, 5)))
    assert [b["card"] for b in old["banned"]] == ["Mana Crypt"] and old["from_list"] == 1
    # Newer than the list: the snapshot answers (a later unban).
    new = ban_list.check_banned(["Mana Crypt"], lookup=at(said_legal, date(2027, 3, 1)))
    assert new["banned"] == [] and new["from_snapshots"] == 1
    # A fresh snapshot naming a ban the list does not hold yet.
    later = {**ring, "name": "Sol Ring", "legal_commander": "banned"}
    assert ban_list.check_banned(["Sol Ring"], lookup=at(ring, date(2027, 3, 1)))["banned"] == []
    hit = ban_list.check_banned(["Some New Card"], lookup=at(later, date(2027, 3, 1)))
    assert hit["banned"] == [{"card": "Some New Card",
                              "source": "local oracle snapshot of 2027-03-01"}]
    # An old snapshot that still says banned, for a card the newer list no
    # longer holds (the Griselbrand case): not banned. The list here is a
    # copy of the bundled one without Mana Crypt, dated later.
    data = json.loads(ban_list.BUNDLED_PATH.read_text("utf-8"))
    del data["banned"]["Mana Crypt"]
    data["as_of"] = "2027-06-01"
    path = tmp_path / "later_list.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    freed = ban_list.check_banned(["Mana Crypt"], lookup=at(crypt, date(2026, 12, 26)),
                                  bundled_path=path)
    assert freed["banned"] == [] and freed["as_of"] == "2027-06-01"


def test_full_scryfall_objects_and_real_snapshot_files_are_read(tmp_path, monkeypatch):
    import commander_builder.scryfall_client as sc
    monkeypatch.setattr(sc, "CACHE_DIR", tmp_path)
    assert ban_list.snapshot_lookup("Mana Crypt") == (None, None)
    sc._cache_path("Mana Crypt").write_text(
        json.dumps({"name": "Mana Crypt", "legalities": {"commander": "banned"}}), "utf-8")
    card, written = ban_list.snapshot_lookup("Mana Crypt")
    assert ban_list.card_legality(card) == "banned" and isinstance(written, date)
    assert ban_list.card_legality({"name": "x"}) is None
    assert ban_list.card_legality(POOL["Phone a Friend"]) == "not_legal"


def test_not_legal_stale_list_lutri_and_an_unreadable_list(tmp_path):
    def lookup(name):
        return POOL.get(name), date(2027, 3, 1)
    report = ban_list.check_banned(
        ["Phone a Friend", "Lutri, the Spellchaser", "Time Walk"], lookup=lookup)
    assert [b["card"] for b in report["not_in_format"]] == ["Phone a Friend"]
    assert [b["card"] for b in report["banned"]] == ["Time Walk"]
    assert report["notes"] == [
        "Lutri, the Spellchaser is banned only as a companion; a deck file has "
        "no companion slot, so this is not checked"]
    stale = ban_list.check_banned(["Mana Crypt"], lookup=lambda n: (None, None),
                                  today=date(2027, 3, 1))
    assert len(stale["notes"]) == 1 and "65 days old" in stale["notes"][0]
    broken = ban_list.check_banned(["Mana Crypt"], lookup=lambda n: (None, None),
                                   bundled_path=tmp_path / "missing.json")
    assert broken["banned"] == [] and broken["unknown"] == 1
    assert broken["notes"] == ["the bundled ban list could not be read"]

    def boom(name):
        raise RuntimeError("disk")
    assert ban_list.check_banned(["Flash"], lookup=boom)["banned"][0]["card"] == "Flash"


def test_audit_lists_banned_cards_on_their_own_and_leaves_the_floor(tmp_path):
    folder = tmp_path / "decks"
    folder.mkdir()
    (folder / "Sisay [B4].dck").write_text(_deck_text("sisay"), "utf-8")
    clean = _deck_text("sisay").replace("1 Mana Crypt\n", "").replace("1 Flash\n", "")
    (folder / "Sisay clean [B4].dck").write_text(clean, "utf-8")
    (folder / "Crypt only [B2].dck").write_text(_deck("Mana Crypt", "Forest"), "utf-8")
    report = ba.audit_dir([folder])
    by = {f["deck"]: f for f in report["findings"]}
    sisay, crypt = by["Sisay [B4].dck"], by["Crypt only [B2].dck"]
    assert sisay["banned"] == ["Mana Crypt", "Flash"]
    assert by["Sisay clean [B4].dck"]["banned"] == []
    assert report["ban_list_as_of"] == "2026-12-26"
    assert [f["deck"] for f in report["with_banned_cards"]] == [
        "Crypt only [B2].dck", "Sisay [B4].dck"]
    # A ban is not a bracket rule: a [B2] list whose only problem is Mana
    # Crypt is not a bracket contradiction, and its floor stays 1.
    assert (crypt["floor"], crypt["contradicted"], crypt["state"]) == (1, False, "ok")
    assert crypt["reasons"] == []
    text = ba.format_text(report)
    assert ("  Banned in Commander (not legal at any bracket; the bracket floor is "
            "worked out as if the card were allowed; ban list as of 2026-12-26):") in text
    assert "      - Mana Crypt (Scryfall's Commander ban list of 2026-12-26)" in text
    assert "with a banned card: 2" in text
    section = text[text.index("  Banned in Commander"):].split("\n\n")[0]
    assert section == swap_process.plain(section)
    json.dumps(report)  # the whole report stays JSON-ready


def test_spellbook_and_the_ban_check_name_the_same_cards():
    result = sb.parse_estimate(SPELLBOOK[KEY["sisay"]]["response"])
    with_check = sb.compare(result, deck_text=_deck_text("sisay"), declared=4, floor=5,
                            estimate=5, banned=["Mana Crypt", "Flash"])
    assert with_check["only_spellbook"]["banned"] == []
    assert with_check["only_tool"]["banned"] == []
    assert with_check["agrees"] is False  # the Banned tag is not a bracket
    assert with_check["lines"][0].endswith(
        "DISAGREES with the tag (the tool's ban check names the same cards)")
    assert not any("banned" in line for line in with_check["lines"][1:])
    partial = sb.compare(result, deck_text=_deck_text("sisay"), declared=4, floor=5,
                         estimate=5, banned=["Mana Crypt", "Sol Ring"])
    assert partial["only_spellbook"]["banned"] == ["Flash"]
    assert partial["only_tool"]["banned"] == ["Sol Ring"]
    assert "Spellbook only: banned Flash" in partial["lines"]
    not_run = sb.compare(result, deck_text=_deck_text("sisay"), declared=4, floor=5,
                         estimate=5)
    assert "Spellbook only: banned Mana Crypt, Flash (the ban check was not run)" \
        in not_run["lines"]


# --------------------------------------------------------------------------- #
# Lock combos, "loses the game", and the popularity cut-off
# --------------------------------------------------------------------------- #
def _shipped() -> list[dict]:
    return json.loads(SHIPPED.read_text("utf-8"))["combos"]


def _combo(rows: list[dict], *names: str) -> dict:
    return next(c for c in rows if set(c["cards"]) == set(names))


def test_a_two_card_lock_floors_at_four_and_a_longer_lock_does_not():
    rows = _shipped()
    chasm = _combo(rows, "Glacial Chasm", "Icetill Explorer")
    assert chasm["produces"] == "Prevent all damage that would be dealt to you; Lock"
    assert cd.creates_lock(chasm) and not cd.is_game_ending(chasm)
    assert cd.combo_bracket_floor(chasm) == 4
    three = _combo(rows, "Glacial Chasm", "Exploration", "Crucible of Worlds")
    assert cd.creates_lock(three) and cd.combo_bracket_floor(three) == 1
    # "Lock" is matched as a whole feature, never as part of a word.
    assert not cd.creates_lock({"cards": ["a", "b"], "produces": "Unlock a door; Block"})
    assert not cd.creates_lock({"cards": ["a", "b"]})


def test_how_many_shipped_two_card_combos_the_two_fixes_reach():
    rows = [c for c in _shipped() if len(c["cards"]) == 2]
    locks = [c for c in rows if cd.creates_lock(c) and not cd.is_game_ending(c)]
    loses = [c for c in rows if "loses the game" in c["produces"].lower()
             and not any(t in c["produces"].lower()
                         for t in ("win the game", "win ", "infinite", "mill out",
                                   "lose the game"))]
    assert (len(locks), len(loses)) == (31, 14)
    assert all(cd.combo_bracket_floor(c) == 4 for c in locks + loses)
    kaalia = _combo(rows, "Kaalia of the Vast", "Master of Cruelties")
    assert kaalia["produces"] == "Target opponent loses the game"
    assert cd.is_game_ending(kaalia) and cd.combo_outcome(kaalia)[0] == "kill"
    # "Draw the game" is neither a win nor a lock.
    draw = _combo(rows, "Stuffy Doll", "Pariah")
    assert draw["produces"] == "Draw the game" and cd.combo_bracket_floor(draw) == 1
    # Three-card locks: 58 in the file, none floors anything.
    long_locks = [c for c in _shipped() if len(c["cards"]) > 2 and cd.creates_lock(c)
                  and not cd.is_game_ending(c)]
    assert long_locks and all(cd.combo_bracket_floor(c) == 1 for c in long_locks)


def test_hearthhull_lock_is_counted_and_named(real_combos, tmp_path):
    text = _deck_text("hearthhull")
    locks = [c for c in be._detect_game_ending_combos(text) if c.get("lock_only")]
    assert [sorted(c["cards"]) for c in locks] == [["Glacial Chasm", "Icetill Explorer"]]
    result = be.estimate_bracket(text, declared=3)
    assert any(r.startswith("floor B4: 1 two-card lock combo(s) detected")
               for r in result["reasons"])
    (tmp_path / "Hearthhull [B3].dck").write_text(text, "utf-8")
    finding = ba.audit_deck(tmp_path / "Hearthhull [B3].dck")
    assert "two-card lock combo Glacial Chasm + Icetill Explorer floors at 4" \
        in finding["reasons"]
    row = next(r for r in finding["combo_check"]
               if set(r["cards"]) == {"Glacial Chasm", "Icetill Explorer"})
    assert (row["outcome_alone"], row["bracket_floor"]) == ("locks", 4)
    # Spellbook lists nine lock combos here; eight of them have three cards
    # and floor nothing, with or without being in the file.
    theirs = sb.parse_estimate(SPELLBOOK[KEY["hearthhull"]]["response"])["combo_flags"]["lock"]
    assert sorted(len(c["cards"]) for c in theirs) == [2, 3, 3, 3, 3, 3, 3, 3, 3]


def test_a_lock_alone_only_floors_a_deck_that_holds_both_cards(real_combos):
    # Glacial Chasm is itself a Game Changer (floor 3 on its own); the
    # lock adds the step to 4 only when both cards are there.
    assert be.estimate_bracket(_deck("Glacial Chasm", "Icetill Explorer"))["floor"] == 4
    assert be.estimate_bracket(_deck("Glacial Chasm"))["floor"] == 3
    # The three-card Chasm locks are no bracket combo at all.
    three = _deck("Glacial Chasm", "Exploration", "Crucible of Worlds")
    assert be._detect_game_ending_combos(three) == []
    assert be.estimate_bracket(three)["floor"] == 3


def test_the_required_extra_piece_rule_still_decides(real_combos):
    """Owner's rule from PR #91: a pair counts only when the deck holds
    Spellbook's required extra piece. Moxite Refinery + Magistrate's
    Scepter (Infinite turns; Lock) needs a Spacecraft."""
    combo = _combo(_shipped(), "Moxite Refinery", "Magistrate's Scepter")
    assert combo["requires"][0]["query"] == "t:spacecraft" and cd.creates_lock(combo)
    cards = {"Moxite Refinery": {"name": "Moxite Refinery", "type_line": "Artifact"},
             "Magistrate's Scepter": POOL["Magistrate's Scepter"],
             "Sol Ring": POOL["Sol Ring"],
             "H.M.S. Bounty, Unlikely Timeship": POOL["H.M.S. Bounty, Unlikely Timeship"]}
    assert "Spacecraft" in cards["H.M.S. Bounty, Unlikely Timeship"]["type_line"]
    without = _deck("Moxite Refinery", "Magistrate's Scepter", "Sol Ring",
                    commander="Sol Ring")
    assert cd.detect_combos_in_deck(without, [combo], lookup=cards.get) == []
    assert [m["requires_state"] for m in
            cd.combos_missing_a_piece(without, [combo], lookup=cards.get)] == ["missing"]
    with_piece = without + "1 H.M.S. Bounty, Unlikely Timeship\n"
    found = cd.detect_combos_in_deck(with_piece, [combo], lookup=cards.get)
    assert [f["requires_state"] for f in found] == ["met"]
    # 2026-12-27: with the Spacecraft it is a three-card combo, which the
    # two-card sentence does not reach (repo heuristic floor 3).
    assert cd.combo_piece_count(found[0]) == 3
    assert cd.combo_bracket_floor(found[0]) == 3


def test_supplement_holds_the_two_card_combos_the_cut_off_hid():
    data = json.loads(SUPPLEMENT.read_text("utf-8"))
    rows, shipped = data["combos"], _shipped()
    assert data["count"] == len(rows) == 1011
    have = {frozenset(c["cards"]) for c in shipped}
    assert all(len(c["cards"]) == 2 and frozenset(c["cards"]) not in have for c in rows)
    # 2026-12-27: the 233 rows that need a third card (Spellbook
    # ``requires``) are three-card combos and set no two-card floor.
    third = [c for c in rows if c.get("requires")]
    assert len(third) == 233 and all(cd.combo_piece_count(c) >= 3 for c in third)
    assert all(cd.combo_bracket_floor(c) == 4 for c in rows if not c.get("requires"))
    assert {cd.combo_bracket_floor(c) for c in third} <= {1, 3}
    assert all(set(c) <= {"cards", "produces", "popularity", "identity", "requires",
                          "prerequisites"} for c in rows)
    assert "Commander Spellbook" in data["_provenance"]["attribution"]
    # In today's top 1,500 but not in the file of 2026-09-26.
    snap = _combo(rows, "Snap", "Dualcaster Mage")
    assert snap["popularity"] == 37599
    # The two Sisay pairs Spellbook called two-card and the tool did not know.
    assert _combo(rows, "Vigean Graftmage", "Incubation Druid")["popularity"] == 3527
    assert _combo(rows, "Vigean Graftmage", "Bloom Tender")["popularity"] == 1144
    assert min(c["popularity"] for c in rows) >= data["_provenance"]["popularity_floor"] == 995
    # Since 2027-01-01 the file lives in the package (so an installed copy
    # has it); it must be a file git keeps.
    assert not _git_ignores(SUPPLEMENT)


def test_load_combos_merges_the_supplement_once(real_combos, tmp_path, monkeypatch):
    merged = cd.load_combos()
    assert len(merged) == 1500 + 1011
    assert cd.load_combos() == merged  # served from the cache

    def distinct(rows):
        return len({frozenset(n.lower() for n in c["cards"]) for c in rows})
    # The top-1,500 file holds four card sets twice (two variants of one
    # pair); the supplement adds 1,011 new card sets and repeats none.
    assert distinct(merged[:1500]) == 1496 and distinct(merged) == 1496 + 1011
    # A refreshed local file that already holds a pair does not get it twice.
    local = tmp_path / "combos.json"
    pair = _combo(merged, "Snap", "Dualcaster Mage")
    local.write_text(json.dumps({"combos": [pair, merged[0]]}), "utf-8")
    monkeypatch.setattr(cd, "COMBO_DATA_PATH", local)
    assert len(cd.load_combos()) == 2 + 1010
    # No supplement file: the list is what it was.
    monkeypatch.setattr(cd, "SUPPLEMENT_COMBO_PATH", tmp_path / "none.json")
    assert len(cd.load_combos()) == 2
    assert len(cd.load_combos(force_fallback=True)) == 20


def test_sisay_pairs_floor_through_the_supplement(real_combos):
    text = _deck_text("sisay")
    pairs = {frozenset(c["cards"]) for c in be._detect_game_ending_combos(text)
             if len(c["cards"]) == 2}
    assert frozenset({"Vigean Graftmage", "Incubation Druid"}) in pairs
    assert frozenset({"Vigean Graftmage", "Bloom Tender"}) in pairs


# --------------------------------------------------------------------------- #
# The second opinion after the fixes: what is still "Spellbook only"
# --------------------------------------------------------------------------- #
def test_spellbook_only_after_the_fixes(real_combos, deck_snapshots, tmp_path):
    class Recorded:
        def __call__(self, url, body, headers):
            sent = json.loads(body)
            key = sb.deck_key(*[[(c["quantity"], c["card"]) for c in sent[z]]
                                for z in ("commanders", "main")])
            return 200, {}, json.dumps(SPELLBOOK[key]["response"]).encode("utf-8")

    folder = tmp_path / "decks"
    folder.mkdir()
    for which in KEY:
        (folder / f"{which}.dck").write_text(_deck_text(which), "utf-8")
    asker = sb.SecondOpinion(opener=Recorded(), cache_dir=tmp_path / "cache",
                             sleep=lambda s: None)
    report = ba.audit_dir([folder], spellbook=asker)
    only = {f["deck"][:-4]: {k: v for k, v in f["spellbook"]["only_spellbook"].items() if v}
            for f in report["findings"]}
    assert only["rograkh"] == {} and only["yuriko"] == {}  # extra turns: all found
    assert only["sisay"] == {"two_card_combos": [
        # A five-card pile Spellbook calls "definitely two-card"; popularity 0.
        "Flash + Protean Hulk + Vigean Graftmage + Incubation Druid + Torch Courier "
        "(definitely two-card)"]}
    assert only["hearthhull"] == {"lock_combos": [
        # Three cards each: ranks 1,654 and 2,181 by popularity; no floor.
        "Glacial Chasm + Exploration + Mole Man, Moloid Master",
        "Glacial Chasm + Oracle of Mul Daya + Mole Man, Moloid Master"]}
    assert only["atogatog"] == {
        "mass_land_denial": ["Liliana of the Veil", "Liliana, Dreadhorde General",
                             "Nature's Wrath", "Rakdos the Defiler", "Tainted Aether"],
        # Popularity 141 and 40: far below rank 5,000.
        "two_card_combos": [
            "Sekki, Seasons' Guide + Blasting Station (arguably two-card)",
            "Sekki, Seasons' Guide + Goblin Bombardment (arguably two-card)"]}
    assert only["atraxa"] == {} and only["szarel"] == {} and only["silverquill"] == {}
    by = {f["deck"][:-4]: f for f in report["findings"]}
    assert by["sisay"]["banned"] == ["Mana Crypt", "Flash"]
    assert by["atogatog"]["floor"] == 5 and by["atraxa"]["floor"] == 4
    assert by["atogatog"]["not_counted"] == [
        "Liliana of the Veil: land denial only from a loyalty ability costing six "
        "or more (not counted)"]
    for f in report["findings"]:
        for line in f["spellbook"]["lines"]:
            assert line == swap_process.plain(line)


# --- the bundled ban list is read once per file stamp (2026-12-28) ----------

def test_bundled_ban_list_is_cached_by_file_stamp(tmp_path, monkeypatch):
    import os

    from commander_builder import ban_list

    # A copy of the shipped list, so the real file is never touched.
    path = tmp_path / "commander_banned.json"
    path.write_bytes(ban_list.BUNDLED_PATH.read_bytes())
    as_of, listed = ban_list.load_bundled(path)
    assert (as_of, listed) == ban_list.load_bundled(ban_list.BUNDLED_PATH)

    reads = []
    real_read = type(path).read_text

    def counting(self, *a, **kw):
        reads.append(self)
        return real_read(self, *a, **kw)

    monkeypatch.setattr(type(path), "read_text", counting)
    again = ban_list.load_bundled(path)
    assert again == (as_of, listed) and reads == []
    # A caller may change its copy without changing the next answer.
    again[1].clear()
    assert ban_list.load_bundled(path)[1] == listed and reads == []

    # A changed file is read again.
    data = json.loads(real_read(path, encoding="utf-8"))
    data["banned"] = dict(list(data["banned"].items())[:3])
    path.write_text(json.dumps(data), encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert len(ban_list.load_bundled(path)[1]) == 3 and len(reads) == 1
    # An unreadable file is still (None, {}).
    assert ban_list.load_bundled(tmp_path / "absent.json") == (None, {})
