"""The category tags the swap process floors count (draw, ramp, removal,
wipe, graveyard hate), checked against real oracle text, 2026-12-26.

WHY. The draw tag read "draw a card / two cards / three cards / one
digit / x cards / cards equal" and nothing else, so Goblin Lore ("Draw
four cards"), Sign in Blood ("Target player draws two cards") and Wheel
of Fortune ("Each player discards their hand, then draws seven cards")
were not draw, and the owner's draw floor (10) read low. The same table
also counted text that gives you no card: "If you would draw a card",
"Whenever you draw a card", the gift reminder's "they draw a card".

Real data only, nothing here reaches the network:

* ``fixtures/scryfall_role_tag_pools_2026-12-26.json.gz``: the most
  played commander-legal cards under each of Scryfall's function tags
  (draw, wheel, ramp, removal, board-wipe, graveyard-hate) and every
  commander-legal card that says "draw" without a draw tag, fetched by
  the capture lane for this change;
* ``fixtures/win_routes_oracle.json.gz`` (the 58 primer decks' cards),
  ``fixtures/oracle_looting_2026-12-26.json`` and
  ``fixtures/scryfall_bracket_card_pools_2026-12-26.json.gz`` for cards
  the pools do not hold.

Every case names the phrase of the card that the tag reads or refuses,
and asserts the phrase is in the card's text first.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from commander_builder import build_shape as bs
from commander_builder import staples
from commander_builder import swap_process
from commander_builder import swap_process_guards as guards
from commander_builder.interaction import oracle_categories

FIXTURES = Path(__file__).parent / "fixtures"
_POOLS = json.loads(gzip.open(
    FIXTURES / "scryfall_role_tag_pools_2026-12-26.json.gz").read().decode("utf-8"))
POOL = _POOLS["cards"]
SEARCHES = [s["q"] for s in _POOLS["_provenance"]["searches"]]
CORPUS = json.loads(
    (FIXTURES / "win_routes_corpus.json").read_text("utf-8"))["decks"]
CORPUS_ORACLE = json.loads(gzip.open(
    FIXTURES / "win_routes_oracle.json.gz").read().decode("utf-8"))["cards"]
LOOTING = json.loads(
    (FIXTURES / "oracle_looting_2026-12-26.json").read_text("utf-8"))["cards"]
BRACKET_POOLS = json.loads(gzip.open(
    FIXTURES / "scryfall_bracket_card_pools_2026-12-26.json.gz").read().decode("utf-8"))["cards"]


def card(name: str) -> dict:
    for source in (POOL, CORPUS_ORACLE, LOOTING, BRACKET_POOLS):
        if name in source:
            return source[name]
    raise KeyError(name)


def tags(name: str) -> frozenset:
    return guards.role_tags(card(name))


def in_search(q: str) -> list[dict]:
    """The nonland cards one search returned, in EDHREC order."""
    i = SEARCHES.index(q)
    return [c for c in POOL.values() if i in c["in"] and not guards.is_land_card(c)]


def tagged(q: str, tag: str) -> int:
    return sum(1 for c in in_search(q) if tag in guards.role_tags(c))


# --------------------------------------------------------------------------- #
# Draw: what is counted now
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name, phrase", [
    # number words past "three"
    # ("Goblin Lore", "Draw four cards") stood here. The pattern still
    # reads it; the card is looting (four drawn, three discarded, the
    # spell gone) and is not draw since the owner's decision of
    # 2026-12-26: see test_looting_is_no_longer_draw below.
    ("Into the Story", "Draw four cards"),
    ("Will of the Jeskai", "draw five cards"),
    ("Asmodeus the Archfiend", "Draw seven cards"),
    ("Jin-Gitaxias, Core Augur", "draw seven cards"),
    ("Blood for the Blood God!", "draw eight cards"),
    # "that many", "half X", "up to four"
    ("Vilis, Broker of Blood", "draw that many cards"),
    ("Niv-Mizzet, Visionary", "you draw that many cards"),
    ("Hydroid Krasis", "draw half X cards"),
    ("Trade Secrets", "you draw up to four cards"),
    # a player you choose draws
    ("Sign in Blood", "Target player draws two cards"),
    ("Compulsive Research", "Target player draws three cards"),
    ("Stroke of Genius", "Target player draws X cards"),
    ("Peer into the Abyss", "Target player draws cards equal to"),
    ("Bloodgift Demon", "target player draws a card"),
    ("Everything Pizza", "Target player gains 3 life and draws a card"),
    # every player draws, you included
    ("Temple Bell", "Each player draws a card"),
    ("Jace Beleren", "Each player draws a card"),
    ("Prosperity", "Each player draws X cards"),
    ("Rankle, Master of Pranks", "Each player loses 1 life and draws a card"),
    ("Kwain, Itinerant Meddler", "Each player may draw a card"),
    ("Wheel of Fortune", "Each player discards their hand, then draws seven cards"),
    ("Timetwister", "then draws seven cards"),
    ("Windfall", "then draws cards equal to"),
    ("Molten Psyche", "then draws that many cards"),
    # every player's step, yours included (repeatable)
    ("Howling Mine", "that player draws an additional card"),
    ("Font of Mythos", "that player draws two additional cards"),
    ("Nekusar, the Mindrazer", "that player draws an additional card"),
    ("Seizan, Perverter of Truth", "that player loses 2 life and draws two cards"),
    ("Fevered Visions", "that player draws a card"),
])
def test_draw_shapes_that_are_counted_now(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "draw" in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase, beside", [
    # A real draw clause beside a condition or a replacement still counts.
    ("Niv-Mizzet, Parun", "Whenever you draw a card", "draw a card"),
    ("Teferi's Ageless Insight", "If you would draw a card", "draw two cards instead"),
    ("Notion Thief", "If an opponent would draw a card", "you draw a card"),
    ("Consecrated Sphinx", "Whenever an opponent draws a card", "you may draw two cards"),
    ("Spiteful Visions", "Whenever a player draws a card",
     "that player draws an additional card"),
    # You are one of the two.
    ("Secret Rendezvous", "You and target opponent each draw three cards",
     "each draw three cards"),
])
def test_a_real_draw_beside_a_condition_still_counts(name, phrase, beside):
    c = card(name)
    assert phrase in c["oracle_text"] and beside in c["oracle_text"]
    assert "draw" in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    ("Selvala, Heart of the Wilds", "its controller may draw a card"),
    ("Edric, Spymaster of Trest", "its controller may draw a card"),
    ("Fecundity", "that creature's controller may draw a card"),
    # The price of that rule: an opponent's spell.
    ("Vex", "That spell's controller may draw a card"),
])
def test_its_controller_may_draw_is_left_counted(name, phrase):
    """Decision, unchanged from before: the controller is you whenever
    the creature is yours, so the form stays counted. "Its controller
    draws" (no "may") was never counted and is not now; see below."""
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "draw" in guards.role_tags(c)


# --------------------------------------------------------------------------- #
# Draw: what is deliberately not counted
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name, phrase", [
    # another player's card
    ("Baleful Mastery", "an opponent draws a card"),
    ("Master of the Feast", "each opponent draws a card"),
    ("Deadpool, Trading Card", "Each other player draws a card"),
    ("Zenith Chronicler", "each other player draws a card"),
    ("Phelddagrif", "Target opponent may draw a card"),
    ("Kuroki, Thief of Talents", "target opponent may draw four cards"),
    ("Sibilant Spirit", "defending player may draw a card"),
    ("Soldevi Sentry", "that player may draw a card"),
    ("Indentured Djinn", "each other player may draw up to three cards"),
    ("Communal Brewing", "any number of target opponents each draw a card"),
    ("Alania, Divergent Storm", "have target opponent draw a card"),
    # a drawback on your removal
    ("Ertai Resurrected", "Its controller draws a card"),
    ("Ob Nixilis, the Hate-Twisted", "Its controller draws two cards"),
    ("Oblation", "then draws two cards"),
    # "that player", "they": whose card it is depends on the trigger
    ("Horn of Greed", "that player draws a card"),
    ("Breena, the Demagogue", "that attacking player draws a card"),
    ("Gix, Yawgmoth Praetor", "they draw a card"),
    ("Mishra's Command", "they draw a card"),
    # replacement effects
    ("Laboratory Maniac", "If you would draw a card"),
    ("Underrealm Lich", "If you would draw a card"),
    ("Possessed Portal", "If a player would draw a card"),
    ("Words of Wind", "The next time you would draw a card"),
    ("Zur's Weirding", "If a player would draw a card"),
    # conditions
    ("Psychosis Crawler", "Whenever you draw a card"),
    ("Sheoldred, the Apocalypse", "Whenever you draw a card"),
    ("Smothering Tithe", "Whenever an opponent draws a card"),
    ("Orcish Bowmasters", "whenever an opponent draws a card"),
    # reminder text
    ("Golgari Thug", "(If you would draw a card, you may mill four cards instead."),
    ("Dawn's Truce", "they draw a card before its other effects"),
    ("Terminus", "when you draw it"),
    ("Binding the Old Gods", "after your draw step"),
    # "can't draw more than one card" (Narset, Parter of Veils) and "Skip
    # your draw step" (Necropotence) stood here as "no card at all" until
    # 2027-01-01. Both cards put cards from the top of the library into
    # your hand, which the owner counts as draw:
    # test_card_advantage_worded_without_draw below.
    # a condition you may not meet
    ("Shatter the Sky", "Each player who controls a creature with power 4 or greater draws a card"),
    ("Wheel of Misfortune", "Each player who didn't choose the lowest number discards"),
    # a count the pattern does not read
    ("Mathemagics", "Target player draws 2"),
    ("Eventide's Shadow", "You draw cards and lose life equal"),
])
def test_draw_shapes_that_are_not_counted(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "draw" not in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    ("Narset, Parter of Veils", "reveal a noncreature, nonland card from among them and put it into your hand"),
    ("Necropotence", "Put that card into your hand at the beginning of your next end step"),
    ("Coiling Oracle", "Otherwise, put that card into your hand"),
    ("Darkstar Augur", "put that card into your hand"),
])
def test_card_advantage_worded_without_draw(name, phrase):
    """Owner's definition, 2027-01-01: draw includes real card advantage
    worded without the word (Necropotence, Fact or Fiction, Dark
    Confidant). The words these two said about drawing are not what is
    read."""
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "draw" in guards.role_tags(c)


def test_the_classifier_agrees_with_the_tag():
    """``classify_role`` reads the same table: the bucket moves too."""
    for name in ("Into the Story", "Sign in Blood", "Wheel of Fortune", "Windfall",
                 "Compulsive Research", "Howling Mine"):
        c = card(name)
        assert staples.classify_role(c["oracle_text"], c["type_line"]) == "draw", name
    for name in ("Sheoldred, the Apocalypse", "Possessed Portal", "Phelddagrif"):
        c = card(name)
        assert staples.classify_role(c["oracle_text"], c["type_line"]) != "draw", name


# --------------------------------------------------------------------------- #
# Draw: the systematic check against Scryfall's tags
# --------------------------------------------------------------------------- #
def test_draw_tag_against_scryfalls_draw_tag():
    """The 1050 most played commander-legal cards Scryfall tags draw: 970
    are not lands; the tag read 814 of them before this change and 922
    after it. Since the owner's decision of 2026-12-26 (looting is not
    draw) 82 of those 922 are left out as looting, which leaves 840.

    2027-01-01: 798. Reminder text is no longer read, so a card whose
    only "draw" was in a reminder is not draw: cycling (Shark Typhoon,
    Cast Out, Street Wraith), connive (Ledger Shredder, Raffine), a
    Blood token (Voldaren Epicure), ravenous (Sporocyst), casualty. A
    mana rock that draws only by sacrificing itself is ramp and not also
    draw (Mind Stone, Commander's Sphere, Hedron Archive, Dreamstone
    Hedron, Blitzball). Four more cards read as looting ("discard up to
    two cards, then draw that many": Cathartic Pyre, Daretti, Joshua,
    Fable of the Mirror-Breaker). Two are new (Coiling Oracle, Darkstar
    Augur: the top card of your library goes to your hand)."""
    pool = in_search("f:commander otag:draw")
    assert len(pool) == 970
    assert tagged("f:commander otag:draw", "draw") == 798
    looting = [c["name"] for c in pool
               if staples.looting_left_out(c["oracle_text"], c["type_line"])]
    assert len(looting) == 86
    assert {"Cathartic Pyre", "Daretti, Scrap Savant"} <= set(looting)
    assert all(bs.filtering_draw(card(n)) for n in looting)
    assert {"Faithless Looting", "Frantic Search", "Careful Study",
            "Prismari Command", "Burning Inquiry"} <= set(looting)
    missed = [c["name"] for c in pool
              if "draw" not in guards.role_tags(c) and c["name"] not in looting]
    # What is left is not a draw clause the table could read: becoming
    # the monarch (21 cards), another player's draw, "that player
    # draws", cards put into your hand without the word draw.
    monarch = [n for n in missed if "the monarch" in card(n)["oracle_text"]]
    assert (len(missed), len(monarch)) == (86, 21)
    # Until 2027-01-01 this list also held Coiling Oracle and Darkstar
    # Augur (now draw). The cards added that day are the reminder-text
    # and self-sacrificing-rock cards the docstring describes.
    reminder_only_or_rock = {
        "Agonasaur Rex", "All-Fates Scroll", "Archfiend of Ifnir", "Blitzball",
        "Cast Out", "Cloud of Faeries", "Commander's Sphere", "Copycrook",
        "Dismantling Wave", "Dreamstone Hedron", "Fractured Sanity",
        "Glass-Cast Heart", "Hedron Archive", "Ivora, Insatiable Heir",
        "Jacked Rabbit", "Ledger Shredder", "Lethal Scheme",
        "Magmakin Artillerist", "Marauding Mako", "Migration Path",
        "Mind Stone", "Norman Osborn // Green Goblin", "Ominous Seas",
        "Ozolith, the Shattered Spire", "Raffine, Scheming Seer",
        "Rhet-Tomb Mystic", "Shark Typhoon", "Sporocyst", "Starstorm",
        "Stonespeaker Crystal", "Street Wraith", "Tamiyo's Journal",
        "The Balrog of Moria", "The Queen of Dale", "Titanoth Rex",
        "Treasure Map // Treasure Cove", "Unearth", "Vizier of Tumbling Sands",
        "Voldaren Epicure", "Waxen Shapethief",
    }
    assert sorted(n for n in missed
                  if n not in monarch and n not in reminder_only_or_rock) == [
        "Bounty Board", "Breena, the Demagogue",
        "Deadpool, Trading Card", "Elder Brain",
        "Ertai Resurrected", "Genesis Ultimatum", "Gix, Yawgmoth Praetor",
        "Heartwood Storyteller", "Horn of Greed", "In the Darkness Bind Them",
        "Mathemagics", "Norn's Decree", "Ob Nixilis, the Hate-Twisted",
        "Oblation", "Old Rutstein", "Praetor's Counsel", "Scroll Rack",
        "Shadow of the Second Sun", "Sokrates, Athenian Teacher",
        "Sphinx of the Second Sun", "Stargaze", "Tivit, Seller of Secrets",
        "Transmutation Font", "Wheel of Misfortune", "Zenith Chronicler",
    ]
    assert reminder_only_or_rock <= set(missed)


def test_wheels_are_draw():
    """Scryfall's wheel tag, all 140 commander-legal cards (139 are not
    lands): 43 were draw before this change, 126 after it. Twelve of
    those trade the hand card for card ("Discard all the cards in your
    hand, then draw that many cards", Tolarian Winds) and are looting
    since the owner's decision of 2026-12-26; a wheel that draws a
    stated seven (Wheel of Fortune) is still draw."""
    pool = in_search("f:commander otag:wheel")
    assert len(pool) == 139
    # 114 until 2027-01-01: Ancient Excavation ("Draw cards equal to the
    # number of cards in your hand, then discard a card for each card
    # drawn this way") is read as looting.
    assert tagged("f:commander otag:wheel", "draw") == 113
    assert sorted(c["name"] for c in pool
                  if staples.looting_left_out(c["oracle_text"], c["type_line"])) == [
        "Ancient Excavation", "Book Devourer", "Cavalier of Flame", "Decaying Time Loop",
        "Fateful Showdown", "Forgotten Creation", "Illuminate History",
        "Leave // Chance", "Neheb, Dreadhorde Champion", "Queen Kayla bin-Kroog",
        "Shattered Perception", "Soratami Seer", "Tolarian Winds",
    ]
    assert "draw" in tags("Wheel of Fortune")


def test_cards_that_say_draw_and_scryfall_does_not_tag_draw():
    """All 202 commander-legal cards whose text says draw and that carry
    neither Scryfall's draw nor its card-advantage tag. The tag counted
    61 of them before; the ones left are listed here, each a real draw
    for you or the documented controller form."""
    q = "f:commander o:draw -otag:draw -otag:card-advantage"
    pool = in_search(q)
    assert len(pool) == 202
    assert sorted(c["name"] for c in pool if "draw" in guards.role_tags(c)) == [
        "Commence the Endgame", "Fasting", "In Too Deep", "Scion of Halaster",
        "Serum Powder", "Sunscape Battlemage", "Vex",
    ]


# --------------------------------------------------------------------------- #
# Draw: the 58 primer decks
# --------------------------------------------------------------------------- #
def _corpus_counts(tag: str) -> dict[str, int]:
    table = dict(CORPUS_ORACLE)
    for c in CORPUS_ORACLE.values():
        table.setdefault(c["name"], c)
        table.setdefault(c["name"].split(" // ")[0], c)
    spec = swap_process.load_swap_process()
    out = {}
    for key, deck in CORPUS.items():
        names = deck["commanders"] + deck["cards"]
        counted, unknown = guards.SpecChecker(
            spec, deck["commanders"], lookup=table.get).count(tag, names)
        assert unknown == 0
        out[key] = counted
    return out


def test_draw_counts_of_the_58_primer_decks():
    """Before the draw tag fix 25 of the 58 were under the draw floor of
    10. Three crossed it upward (Gobs of Goblins 7 to 10, Wilhelt 9 to
    10, Rograkh Silas storm 6 to 10), which left 22.

    Owner decision 2026-12-26, looting is not draw: 20 decks count fewer
    draw cards, the mean goes from 11.3 to 10.6, and one deck crosses
    the floor downward (Fire Lord Azula, 12 to 7: Faithless Looting,
    Thrill of Possibility and the like), which makes 23 under it."""
    counts = _corpus_counts("draw")
    assert len(counts) == 58
    # 2027-01-01, the rules review: the counts moved both ways and 23
    # decks were under the floor. Down: scry alone, a draw that was only
    # reminder text (cycling, connive, Blood), a rock that draws by
    # sacrificing itself. Up: the top of the library put into your hand
    # (Dark Confidant, Necropotence, Fact or Fiction). Mean 10.6 -> 10.8.
    #
    # 2027-01-01, the owner's decision the same day: card selection is
    # not draw (Impulse, Sleight of Hand, Demonic Consultation, Tainted
    # Pact: one card to hand for the spell). 24 decks are under the floor
    # (was 23) and the mean is back at 10.6. The list before it was
    # [3,3,3,3,3,4,5,5,6,6,6,7,7,7,7,7,8,8,9,9,9,9,9,10,10,10,10,10,10,
    #  11,11,11,11,11,11,12,12,12,12,12,12,12,13,14,14,14,14,14,14,14,14,
    #  14,16,17,19,24,26,33].
    assert sum(1 for n in counts.values() if n < 10) == 24
    assert sorted(counts.values()) == [
        3, 3, 3, 3, 3, 4, 5, 5, 6, 6, 6, 6, 7, 7, 7, 7, 7, 8, 9, 9, 9, 9, 9,
        9, 10, 10, 10, 10, 10, 11, 11, 11, 11, 11, 11, 11, 12, 12, 12, 12,
        12, 12, 12, 13, 13, 13, 13, 14, 14, 14, 14, 14, 16, 17, 17, 24, 25,
        33,
    ]
    by_name = {CORPUS[k]["name"]: n for k, n in counts.items()}
    # 8 for part of 2027-01-01, while a one-card dig counted as draw.
    assert by_name["The Cold-Blooded Flame | Fire Lord Azula"] == 7
    # 10 until 2027-01-01 (Herald's Horn puts the top card into your hand).
    assert by_name["Gobs of Goblins"] == 11
    # 10 until 2027-01-01: Commander's Sphere is ramp only (owner's rule).
    assert by_name["Upping the Average - Wilhelt, the Rotcleaver"] == 9
    # 10 until 2027-01-01: Ad Nauseam and Necropotence put cards into the
    # hand without the word "draw". It read 14 while Demonic Consultation
    # and Tainted Pact counted too; the owner's decision takes those out.
    assert by_name["[cEDH] Rograkh Silas Storm Combo"] == 12


def test_newly_tagged_looting_is_still_read_as_looting():
    """The build shape line reads the new draw the same way it read the
    old: a discard that leaves no card gained is looting, and a "draws"
    is now a number it can read."""
    assert bs.filtering_draw(card("Goblin Lore")) == (
        "draws 4, discards 3, and the spell itself is a card")
    assert bs.filtering_draw(card("Sazacap's Brew")) == (
        "draws 2, discards 1, and the spell itself is a card")
    assert bs.filtering_draw(card("Tolarian Winds")) == (
        "discards cards and draws that many")
    for name in ("Sign in Blood", "Wheel of Fortune", "Windfall",
                 "Compulsive Research", "Howling Mine"):
        assert bs.filtering_draw(card(name)) is None, name


# --------------------------------------------------------------------------- #
# The other tags: the same class of miss
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name, phrase", [
    ("Crypt Ghast", "add an additional {B}"),
    ("Caged Sun", "add an additional one mana of that color"),
    ("Karametra's Acolyte", "Add an amount of {G} equal to"),
    ("Mana Drain", "add an amount of {C} equal to"),
    ("Neheb, Dreadhorde Champion", "add that much {R}"),
    ("Wild Growth", "is tapped for mana, its controller adds an additional {G}"),
    ("Utopia Sprawl", "is tapped for mana, its controller adds an additional one mana"),
    ("Mana Flare", "taps a land for mana, that player adds one mana"),
    ("Fertilid", "Target player searches their library for a basic land card"),
])
def test_ramp_shapes_that_are_counted_now(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "ramp" in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    # the other player's land
    ("Path to Exile", "Its controller may search their library for a basic land card"),
    ("Settle the Wreckage", "That player may search their library"),
    # Exploration ("You may play an additional land") and Arbor Elf
    # ("Untap target Forest") stood here "for the owner". He decided on
    # 2026-12-26 that both count: tests/test_owner_decisions.py.
    ("Risen Reef", "you may put it onto the battlefield tapped"),
])
def test_ramp_shapes_that_are_not_counted(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "ramp" not in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    ("Force of Vigor", "Destroy up to two target artifacts"),
    ("Noxious Gearhulk", "destroy another target creature"),
    ("Curtains' Call", "Destroy two target creatures"),
    ("Grasp of Fate", "exile up to one target nonland permanent"),
    ("Curse of the Swine", "Exile X target creatures"),
    ("Banefire", "deals X damage to any target"),
    ("Hell to Pay", "deals X damage to target creature"),
    ("Chainsaw", "deals 3 damage to up to one target creature"),
    ("Faerie Fencing", "Target creature gets -X/-X"),
    ("Liliana, Dreadhorde General", "Each player sacrifices two creatures"),
    ("Blasphemous Edict", "Each player sacrifices thirteen creatures"),
    ("Accursed Marauder", "each player sacrifices a nontoken creature"),
    ("Grave Pact", "each other player sacrifices a creature"),
])
def test_removal_shapes_that_are_counted_now(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "removal" in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    # a flicker of your own card
    ("Ghostly Flicker", "Exile two target artifacts, creatures, and/or lands you control"),
    ("Aminatou, the Fateshifter", "Exile another target permanent you own"),
    ("Eerie Interlude", "Exile any number of target creatures you control"),
    # a card in a graveyard is no permanent
    ("Lara Croft, Tomb Raider", "exile up to one target legendary artifact card"),
    # "all" is not a number: this is a wipe, read by the wipe table or not at all
    ("Living Death", "then sacrifices all creatures they control"),
])
def test_removal_shapes_that_are_not_counted(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "removal" not in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    ("The Meathook Massacre", "each creature gets -X/-X"),
    ("Massacre Girl", "each other creature gets -1/-1"),
    ("Olivia's Wrath", "Each non-Vampire creature gets -X/-X"),
    ("Demon of Dark Schemes", "all other creatures get -2/-2"),
    ("Noxious Ghoul", "all non-Zombie creatures get -1/-1"),
    ("Raging Swordtooth", "deals 1 damage to each other creature"),
    ("Desolation of Smaug", "deals 3 damage to each non-Dragon creature"),
    ("Delete", "deals X damage to each nonartifact creature"),
])
def test_wipe_shapes_that_are_counted_now(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "wipe" in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    # Massacre Wurm (one-sided) and Black Sun's Zenith (-1/-1 counters)
    # stood here "for the owner"; he decided on 2026-12-26 that both
    # count: tests/test_owner_decisions.py.
    # Cataclysmic Gearhulk ("then sacrifices the rest") stood here as
    # "still not read" until 2027-01-01. The owner counts Tragic
    # Arrogance, which has the same words, as a wipe; the Gearhulk moved
    # to test_keep_some_lose_the_rest_is_a_wipe below. Land denial is
    # what is never a wipe:
    ("Sunder", "Return all lands to their owners' hands"),
    ("Omen of Fire", "Return all Islands to their owners' hands"),
])
def test_wipe_shapes_that_are_not_counted(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "wipe" not in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    ("Cataclysmic Gearhulk", "then sacrifices the rest"),
    ("Tragic Arrogance", "sacrifices all other nonland permanents"),
    ("Duneblast", "Destroy the rest"),
    ("Slaughter the Strong", "sacrifices all other creatures"),
    ("Living Death", "then sacrifices all creatures they control"),
    ("Wave of Reckoning", "Each creature deals damage to itself"),
])
def test_keep_some_lose_the_rest_is_a_wipe(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "wipe" in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    ("Release to Memory", "Exile target opponent's graveyard"),
    ("Stonespeaker Crystal", "Exile any number of target players' graveyards"),
    ("Unlicensed Hearse", "Exile up to two target cards from a single graveyard"),
    ("General Kudro of Drannith", "exile target card from an opponent's graveyard"),
    ("Erebos's Intervention", "target cards from graveyards"),
    ("Ashiok, Dream Render", "exile each opponent's graveyard"),
    ("Death in Heaven", "then exiles their graveyard"),
    ("Strategic Betrayal", "exiles a creature they control and their graveyard"),
    ("Leyline of the Void", "into an opponent's graveyard from anywhere, exile it instead"),
    ("Dauthi Voidwalker", "into an opponent's graveyard from anywhere, instead exile it"),
    ("Grafdigger's Cage", "Creature cards in graveyards and libraries can't"),
])
def test_graveyard_hate_shapes_that_are_counted_now(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "graveyard_hate" in oracle_categories(c["oracle_text"], c["type_line"])
    assert "graveyard_hate" in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    # its own trip to the graveyard
    ("Ugin's Nexus", "would be put into a graveyard from the battlefield, instead exile it"),
    # not the class fixed here
    ("Kalitas, Traitor of Ghet", "would die, instead exile that card"),
    ("Endurance", "puts all the cards from their graveyard on the bottom of their library"),
])
def test_graveyard_hate_shapes_that_are_not_counted(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "graveyard_hate" not in guards.role_tags(c)


def test_other_tags_against_scryfalls_tags():
    """Nonland cards of each pool the tag reads, before -> after the tag
    fix -> after the owner's decisions of 2026-12-26 (extra land drops,
    doublers, untappers; bounce, tucks, -1/-1 counters, pacifying Auras;
    one-sided wipes, counters on each creature, mass artifact and
    enchantment removal): ramp 501 -> 524 -> 566 of 661, removal 334 ->
    387 -> 426 of 684, wipe 212 -> 226 -> 254 of 347, graveyard hate 173
    -> 230 (unchanged) of 344. What is still unread is listed in
    docs/CHANGELOG.md."""
    assert len(in_search("f:commander otag:ramp")) == 661
    # 566 until 2027-01-01. Reminder text is no longer read and a land
    # back face is no longer read for the spell on the front, the same
    # rule for every record shape: 24 cards are no longer tagged ramp
    # (a Treasure beside another role, which scores under the tag's bar:
    # Deadly Dispute, Prizefight, Spell Swindle; an enchantment or
    # artifact that transforms into a land: Search for Azcanta, Legion's
    # Landing, Dowsing Dagger; firebending; Imprisoned in the Moon, whose
    # mana belongs to the creature it removes) and 3 are new (Treasure
    # that enters tapped: Gala Greeters, Great Train Heist, Magda).
    assert tagged("f:commander otag:ramp", "ramp") == 545
    assert len(in_search("f:commander otag:removal")) == 684
    # 426 until 2026-12-28. Three cards whose only "removal" was damage
    # aimed at a player are no longer counted: Boros Charm ("deals 4
    # damage to target player or planeswalker"), Ral, Storm Conduit
    # ("to target opponent or planeswalker") and Urabrask ("to target
    # opponent").
    # 423 until the flicker fix of the same day. Two cards whose only
    # "removal" was an exile that returns the card are no longer counted:
    # Eldrazi Confluence ("Exile target nonland permanent, then return it
    # to the battlefield") and The Eternal Wanderer ("Exile up to one
    # target artifact or creature. Return that card to the battlefield").
    # 421 until 2027-01-01 (divided burn, Oubliette's phase-out).
    assert tagged("f:commander otag:removal", "removal") == 424
    assert len(in_search("f:commander otag:board-wipe")) == 347
    # 254 until 2027-01-01: "destroy the rest", "sacrifices the rest",
    # "sacrifices all other creatures", "each creature deals damage to
    # itself" (Divine Reckoning, Tragic Arrogance, Slaughter the Strong,
    # Duneblast, Living Death, Wave of Reckoning and their kin).
    assert tagged("f:commander otag:board-wipe", "wipe") == 272
    assert len(in_search("f:commander otag:graveyard-hate")) == 344
    assert tagged("f:commander otag:graveyard-hate", "graveyard_hate") == 230
