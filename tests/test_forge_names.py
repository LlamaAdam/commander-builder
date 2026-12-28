"""Card names as Forge accepts them (2026-12-28).

Card data: tests/fixtures/oracle_forge_names_2026-12-28.json (whole
Scryfall objects). Deck: the owner's Green Gobby file, byte for byte.
"""
from pathlib import Path

import pytest

from commander_builder import forge_names as fn
from commander_builder.oracle_file import lookup_from_files

FIX = Path(__file__).parent / "fixtures"
ORACLE = FIX / "oracle_forge_names_2026-12-28.json"
GOBBY = FIX / "green_gobby_b4_2026-12-28.dck"


@pytest.fixture(scope="module")
def lookup():
    return lookup_from_files([ORACLE])


@pytest.mark.parametrize("name, want", [
    ("Norman Osborn // Green Goblin", "Norman Osborn"),
    ("Birgi, God of Storytelling // Harnfel, Horn of Bounty",
     "Birgi, God of Storytelling"),
    ("Valakut Awakening // Valakut Stoneforge", "Valakut Awakening"),
    ("Witch Enchanter // Witch-Blessed Meadow", "Witch Enchanter"),
    ("Virtue of Courage // Embereth Blaze", "Virtue of Courage"),
    ("Erayo, Soratami Ascendant // Erayo's Essence",
     "Erayo, Soratami Ascendant"),
    ("Akki Lavarunner // Tok-Tok, Volcano Born", "Akki Lavarunner"),
])
def test_non_split_two_part_name_becomes_the_front_face(lookup, name, want):
    assert fn.forge_card_name(name, lookup) == want


@pytest.mark.parametrize("name", [
    "Fire // Ice",                      # split
    "Commit // Memory",                 # aftermath, layout split
    "Bottomless Pool // Locker Room",   # Room, layout split
])
def test_split_layout_keeps_both_halves(lookup, name):
    assert fn.forge_card_name(name, lookup) == name


@pytest.mark.parametrize("name", [
    "Sol Ring", "Gisela, the Broken Blade", "Norman Osborn", "",
])
def test_name_without_separator_is_unchanged(lookup, name):
    unresolved = []
    assert fn.forge_card_name(name, lookup, unresolved=unresolved) == name
    assert unresolved == []


def test_unknown_layout_is_left_alone_and_reported():
    unresolved = []
    name = "Valakut Awakening // Valakut Stoneforge"
    assert fn.forge_card_name(name, lambda n: None,
                              unresolved=unresolved) == name
    assert unresolved == [name]
    assert fn.resolve(name, lambda n: None) == (name, fn.UNRESOLVED)


def test_card_data_without_a_layout_is_unresolved(lookup):
    def no_layout(name):
        card = lookup(name)
        if card:
            card.pop("layout", None)
        return card
    name = "Norman Osborn // Green Goblin"
    assert fn.resolve(name, no_layout) == (name, fn.UNRESOLVED)


def test_another_cards_data_never_answers_for_a_pair_label(lookup):
    # "A // B" can be a partner pair label; the front name alone finding
    # a card must not make it a double-faced card.
    name = "Norman Osborn // Sol Ring"
    assert fn.resolve(name, lookup) == (name, fn.UNRESOLVED)


def test_front_face_alias_lookup_is_enough(lookup):
    def front_only(name):
        return lookup(name) if " // " not in name else None
    assert fn.forge_card_name("Norman Osborn // Green Goblin",
                              front_only) == "Norman Osborn"


def test_layout_argument_needs_no_lookup():
    def boom(name):
        raise AssertionError("lookup must not be called")
    assert fn.forge_card_name("A // B", boom, layout="transform") == "A"
    assert fn.forge_card_name("A // B", boom, layout="split") == "A // B"


def test_lookup_error_is_a_miss():
    def boom(name):
        raise OSError("disk")
    assert fn.resolve("A // B", boom) == ("A // B", fn.UNRESOLVED)


# --- whole deck text -------------------------------------------------

def test_real_deck_changes_only_the_two_names(lookup):
    raw = GOBBY.read_bytes()
    text = raw.decode("utf-8")
    fix = fn.forge_names_text(text, lookup)
    assert fix.changes == [
        ("1 Norman Osborn // Green Goblin|SPM|39", "1 Norman Osborn|SPM|39"),
        ("1 Birgi, God of Storytelling // Harnfel, Horn of Bounty|KHM|123",
         "1 Birgi, God of Storytelling|KHM|123"),
    ]
    assert fix.unresolved == []
    old_lines = text.splitlines(keepends=True)
    new_lines = fix.text.splitlines(keepends=True)
    assert len(old_lines) == len(new_lines)
    differing = [(a, b) for a, b in zip(old_lines, new_lines) if a != b]
    assert len(differing) == 2
    assert all(b.endswith("\r\n") for _a, b in differing)
    assert "\r\n" in text and fix.text.count("\r\n") == text.count("\r\n")
    # a second pass has nothing left to do
    again = fn.forge_names_text(fix.text, lookup)
    assert again.text == fix.text and not again.changed


def test_tail_foil_marker_quantity_and_indent_are_kept(lookup):
    text = ("[metadata]\nName=A // B test\n3 Fire // Ice=x\n[Commander]\n"
            "1 Norman Osborn // Green Goblin+|SPM|39\n[Main]\n"
            "  2 Valakut Awakening // Valakut Stoneforge\n"
            "1 Fire // Ice|MH2|290\n"
            "# 1 Witch Enchanter // Witch-Blessed Meadow\n"
            "[Sideboard]\n1 Virtue of Courage // Embereth Blaze|WOE|157")
    fix = fn.forge_names_text(text, lookup)
    assert fix.text == (
        "[metadata]\nName=A // B test\n3 Fire // Ice=x\n[Commander]\n"
        "1 Norman Osborn+|SPM|39\n[Main]\n"
        "  2 Valakut Awakening\n"
        "1 Fire // Ice|MH2|290\n"
        "# 1 Witch Enchanter // Witch-Blessed Meadow\n"
        "[Sideboard]\n1 Virtue of Courage|WOE|157")
    assert len(fix.changes) == 3


def test_metadata_section_is_never_touched(lookup):
    text = "[metadata]\n1 Norman Osborn // Green Goblin\n[Main]\n1 Sol Ring\n"
    assert fn.forge_names_text(text, lookup).text == text


def test_unresolved_names_stay_and_are_listed_once(lookup):
    text = ("[Main]\n1 Mystery Front // Mystery Back|XXX|1\n"
            "1 Mystery Front // Mystery Back|XXX|2\n1 Sol Ring\n")
    fix = fn.forge_names_text(text, lookup)
    assert fix.text == text
    assert fix.unresolved == ["Mystery Front // Mystery Back"]


def test_deck_without_two_part_names_is_the_same_object(lookup):
    text = "[Main]\n1 Sol Ring\n"
    assert fn.forge_names_text(text, lookup).text is text
    assert fn.forge_deck_text(text, lookup) is text


def test_check_lists_what_forge_would_drop(lookup):
    text = GOBBY.read_bytes().decode("utf-8") + "1 Fire // Ice\n1 X // Y\n"
    check = fn.check_deck_text(text, lookup)
    assert check.dropped == [
        "Norman Osborn // Green Goblin",
        "Birgi, God of Storytelling // Harnfel, Horn of Bounty",
    ]
    assert check.unresolved == ["X // Y"]
    assert not check.ok
    assert fn.check_deck_text(fn.forge_deck_text(text, lookup), lookup).dropped == []


def test_default_lookup_is_the_local_cache_and_never_guesses():
    # tests/conftest.py points the cache at an empty folder.
    name = "Norman Osborn // Green Goblin"
    assert fn.resolve(name) == (name, fn.UNRESOLVED)


@pytest.mark.parametrize("a, b, want", [
    ("Valakut Awakening", "Valakut Awakening // Valakut Stoneforge", True),
    ("valakut awakening // valakut stoneforge", "Valakut Awakening", True),
    ("Fire // Ice", "Fire // Ice", True),
    ("Fire // Ice", "Fire // Water", False),
    ("Sol Ring", "Sol Talisman", False),
])
def test_same_card(a, b, want):
    assert fn.same_card(a, b) is want
