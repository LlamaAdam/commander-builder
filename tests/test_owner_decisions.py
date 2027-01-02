"""The owner's four decisions of 2026-12-26, checked on real oracle text.

WHY. After the build shape comparison the owner answered four questions
about his swap process (``data/swap_process.yaml``, header note):

1. looting stops counting as draw: only a card that nets at least one
   extra card counts toward the draw floor (10) and target (12);
2. ramp also counts extra land drops, mana doublers and untappers;
3. removal also counts bounce, library tucks, -1/-1 counters and
   pacifying Auras; board wipes also count one-sided wipes, -1/-1
   counters on each creature and mass artifact / enchantment removal
   (never "destroy all lands");
4. a land floor of 35 (target 37): a swap that would leave the deck with
   fewer lands is refused like any other category floor.

Real data only, nothing here reaches the network:

* ``fixtures/scryfall_owner_decision_pools_2026-12-26.json.gz``: 20
  Scryfall oracle-text searches (every commander-legal card that says
  "additional land", "untap all lands", "-1/-1 counter", "then discards"
  and so on) and 121 named cards, fetched by the capture lane for this
  change;
* the role tag pools, the 58 primer decks' cards, the looting list, the
  bracket pools and the swap process, Miku and audit-run oracle files
  for cards that file does not hold;
* the Miku deck lists (``fixtures/miku_*.dck``) for the land floor: they
  hold basics several copies to a line, which is what the floor must
  count.

Every case names the phrase of the card that the tag reads or refuses,
and asserts the phrase is in the card's text first.
"""
from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path

import pytest

from commander_builder import build_shape as bs
from commander_builder import looting
from commander_builder import staples
from commander_builder import swap_process
from commander_builder import swap_process_guards as guards
from commander_builder import user_guards
from commander_builder.interaction import oracle_categories

pytestmark = pytest.mark.usefixtures("offline_scryfall", "offline_game_changers")

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


def _gz(name: str) -> dict:
    return json.loads(gzip.open(FIXTURES / name).read().decode("utf-8"))


def _js(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text("utf-8"))


_DECISIONS = _gz("scryfall_owner_decision_pools_2026-12-26.json.gz")
POOL = _DECISIONS["cards"]
SEARCHES = [s["q"] for s in _DECISIONS["_provenance"]["searches"]]
_SOURCES = (
    POOL,
    _gz("scryfall_role_tag_pools_2026-12-26.json.gz")["cards"],
    _gz("win_routes_oracle.json.gz")["cards"],
    _js("oracle_looting_2026-12-26.json")["cards"],
    _gz("scryfall_bracket_card_pools_2026-12-26.json.gz")["cards"],
    _js("oracle_swap_process_2026-12-25.json")["cards"],
    _js("oracle_miku_lists_2026-12-20.json")["cards"],
    _js("oracle_audit_run_2026-12-26.json")["cards"],
)
SPEC = swap_process.load_swap_process()


def card(name: str) -> dict:
    for source in _SOURCES:
        if name in source:
            return source[name]
    for source in _SOURCES:
        for full, row in source.items():
            if full.split(" // ")[0] == name:
                return row
    raise KeyError(name)


def lookup(name: str):
    try:
        return card(name)
    except KeyError:
        return None


def tags(name: str) -> frozenset:
    return guards.role_tags(card(name))


def role(name: str) -> str:
    c = card(name)
    return staples.classify_role(c["oracle_text"], c["type_line"])


def in_search(q: str) -> list[dict]:
    i = SEARCHES.index(q)
    return [c for c in POOL.values() if i in c["in"] and not guards.is_land_card(c)]


def tagged(q: str, tag: str) -> list[str]:
    return [c["name"] for c in in_search(q) if tag in guards.role_tags(c)]


def test_the_capture_is_what_its_provenance_says():
    prov = _DECISIONS["_provenance"]
    assert len(POOL) == 1251 and prov["named_cards_kept"] == 121
    assert len(SEARCHES) == 20
    assert sum(1 for c in POOL.values() if not c["in"]) == 121
    for row in POOL.values():
        assert set(row) == {"name", "type_line", "oracle_text", "cmc", "in"}


# --------------------------------------------------------------------------- #
# 1. Looting is not draw
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name, phrase", [
    # the three the owner was asked about
    ("Faithless Looting", "Draw two cards, then discard two cards."),
    ("Frantic Search", "Draw two cards, then discard two cards."),
    ("Careful Study", "Draw two cards, then discard two cards."),
    # the discard said of the player who draws: the gap closed here
    ("Dack Fayden", "Target player draws two cards, then discards two cards."),
    ("Prismari Command", "Target player draws two cards, then discards two cards."),
    ("Burning Inquiry", "Each player draws three cards, then discards three cards"),
    ("Cephalid Broker", "Target player draws two cards, then discards two cards."),
    ("Reckless Scholar", "Target player draws a card, then discards a card."),
    ("Lore Broker", "Each player draws a card, then discards a card."),
    ("Wistful Thinking", "Target player draws two cards, then discards four cards."),
    ("Anvil of Bogardan", "that player draws an additional card, then discards a card"),
    # card for card, and the spell itself is a card
    ("Thrill of Possibility", "discard a card.\nDraw two cards."),
    ("Tormenting Voice", "discard a card.\nDraw two cards."),
    ("Merfolk Looter", "{T}: Draw a card, then discard a card."),
    ("Tolarian Winds", "Discard all the cards in your hand, then draw that many cards."),
])
def test_looting_is_no_longer_draw(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert looting.filtering_draw(c)
    assert bs.filtering_draw(c) == looting.filtering_draw(c)   # one reading
    assert "draw" not in guards.role_tags(c)
    assert role(name) != "draw"
    assert staples.looting_left_out(c["oracle_text"], c["type_line"])


@pytest.mark.parametrize("name, phrase", [
    # a put-back is not a discard
    ("Brainstorm", "put two cards from your hand on top of your library"),
    # a discard "unless"
    ("Thirst for Knowledge", "Then discard two cards unless you discard an artifact card."),
    ("Compulsive Research", "discards two cards unless they discard a land card"),
    ("Chart a Course", "Then discard a card unless you attacked this turn."),
    # more drawn than discarded, on a permanent or after the spell
    ("Sift", "Draw three cards, then discard a card."),
    ("Noggle Ransacker", "each player draws two cards, then discards a card at random"),
    # a stated seven
    ("Wheel of Fortune", "Each player discards their hand, then draws seven cards."),
    # no discard of the drawer's at all
    ("Night's Whisper", "You draw two cards and lose 2 life."),
    ("Sign in Blood", "Target player draws two cards and loses 2 life."),
    ("Syphon Mind", "Each other player discards a card. You draw a card"),
    ("Rhystic Study", "you may draw a card unless that player pays {1}"),
    # one card gained, and a discard you may decline
    ("Chandra, Flamecaller", "then draw that many cards plus one"),
    ("Ill-Timed Explosion", "Draw two cards. Then you may discard two cards."),
])
def test_draw_that_nets_a_card_is_still_draw(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert looting.filtering_draw(c) is None
    assert "draw" in guards.role_tags(c)
    assert not staples.looting_left_out(c["oracle_text"], c["type_line"])


@pytest.mark.parametrize("name, phrase", [
    # discards with no draw: never draw, and nothing was left out
    ("Stupor", "Target opponent discards a card at random, then discards a card."),
    ("Mind Rot", "Target player discards two cards."),
    ("Tourach's Canticle", "That player discards that card, then discards a card at random."),
])
def test_a_discard_spell_is_neither_draw_nor_looting(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "draw" not in guards.role_tags(c)
    assert not staples.looting_left_out(c["oracle_text"], c["type_line"])


def test_then_discards_search_reads_every_third_person_looter():
    """All 30 commander-legal cards that say "then discards" (28 are not
    lands): the 13 below draw and then discard as many or more, and are
    not draw."""
    pool = in_search('f:commander o:"then discards"')
    assert len(pool) == 28
    assert sorted(c["name"] for c in pool
                  if staples.looting_left_out(c["oracle_text"], c["type_line"])) == [
        "Anvil of Bogardan", "Burning Inquiry", "Cephalid Broker",
        "Cephalid Looter", "Dack Fayden", "Lore Broker", "Lumengrid Augur",
        "Prismari Command", "Reckless Scholar", "Urza's Guilt",
        "Wesley Crusher, Starfleet Cadet", "Whirlwind Technique", "Wistful Thinking",
    ]
    # Balor ("Target opponent draws three cards, then discards three
    # cards at random") was never draw: the cards are an opponent's.
    assert "draw" not in tags("Balor")


def test_a_looting_card_keeps_its_other_roles():
    """Only the card-draw patterns are skipped. Prismari Command is still
    removal, and Big Score's two Treasures make it ramp."""
    assert tags("Prismari Command") == {"removal"}
    assert role("Big Score") == "ramp"
    assert "discard a card" in card("Big Score")["oracle_text"]


def test_the_report_and_the_floor_count_the_same_draw():
    """One definition: the build shape line's first number is the number
    ``SpecChecker.count`` gives the draw floor."""
    text = (FIXTURES / "miku_current_2026-12-19.dck").read_text("utf-8")
    names = user_guards._deck_names(text)
    counted, unknown = guards.SpecChecker(
        SPEC, ["Trostani, Selesnya's Voice"], lookup=lookup).count(
            "draw", list(dict.fromkeys(names)))
    line = bs.draw_line(text, lookup)
    # 8 until 2027-01-01: Break Down's only card was in the Junk token's
    # reminder text, which is no longer read as rules text.
    assert unknown == 0 and line["tagged"] == counted == 7
    assert line["line"] == "draw: 7 (no looting cards left out)"


def test_a_checker_reads_each_cards_tags_once_and_keeps_the_same_answer():
    """``SpecChecker.tags`` keeps its answer per name for the batch. The
    kept answer must be the answer a fresh read gives, and a second
    checker (another deck, another lookup) must not see the first one's."""
    text = (FIXTURES / "miku_current_2026-12-19.dck").read_text("utf-8")
    names = list(dict.fromkeys(user_guards._deck_names(text)))
    checker = guards.SpecChecker(SPEC, ["Trostani, Selesnya's Voice"], lookup=lookup)
    fresh = {n: checker._tags_uncached(n) for n in names}
    first = {n: checker.tags(n) for n in names}
    second = {n: checker.tags(n) for n in names}
    assert first == second == fresh
    assert all(first[n] is second[n] for n in names)
    assert checker.count("draw", names) == checker.count("draw", names) == (7, 0)

    blind = guards.SpecChecker(SPEC, ["Trostani, Selesnya's Voice"],
                               lookup=lambda name: None)
    assert blind.tags("Prismari Command") is None
    assert checker.tags("Prismari Command") == {"removal"}


# --------------------------------------------------------------------------- #
# 2. Ramp: extra land drops, mana doublers, untappers
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name, phrase", [
    # extra land drops
    ("Exploration", "You may play an additional land on each of your turns."),
    ("Azusa, Lost but Seeking", "You may play two additional lands on each of your turns."),
    ("Oracle of Mul Daya", "You may play an additional land on each of your turns."),
    ("Summer Bloom", "You may play up to three additional lands this turn."),
    ("Explore", "You may play an additional land this turn."),
    ("Fastbond", "You may play any number of lands on each of your turns."),
    ("Burgeoning", "you may put a land card from your hand onto the battlefield"),
    # mana doublers
    ("Mana Reflection", "it produces twice as much of that mana instead"),
    ("Nyxbloom Ancient", "it produces three times as much of that mana instead"),
    ("Zendikar Resurgent", "Whenever you tap a land for mana, add one mana of any type"),
    ("Mirari's Wake", "Whenever you tap a land for mana, add one mana of any type"),
    ("Caged Sun", "add an additional one mana of that color"),
    ("Gauntlet of Power", "its controller adds an additional one mana of that color"),
    ("Doubling Cube", "Double the amount of each type of unspent mana you have."),
    # untappers of your lands, of all your permanents, of a land or
    # permanent you choose
    ("Seedborn Muse", "Untap all permanents you control during each other player's untap step."),
    ("Wilderness Reclamation", "untap all lands you control"),
    ("Sword of Feast and Famine", "you untap all lands you control"),
    ("Bear Umbra", "untap all lands you control"),
    ("Dramatic Reversal", "Untap all nonland permanents you control."),
    ("Kiora's Follower", "{T}: Untap another target permanent."),
    ("Voyaging Satyr", "{T}: Untap target land."),
    ("Arbor Elf", "{T}: Untap target Forest."),
    ("Garruk Wildspeaker", "Untap two target lands."),
    ("Candelabra of Tawnos", "Untap X target lands."),
    ("Early Harvest", "untaps all basic lands they control"),
    ("Awakening", "untap all creatures and lands"),
])
def test_ramp_the_owner_now_counts(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "ramp" in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    # a second combat, no mana
    ("Aggravated Assault", "Untap all creatures you control."),
    ("Hellkite Charger", "untap all attacking creatures"),
    ("Relentless Assault", "Untap all creatures that attacked this turn."),
    ("Vitalize", "Untap all creatures you control."),
    # one creature, or creatures only
    ("Reconnaissance", "Remove target attacking creature you control from combat and untap it."),
    ("Drumbellower", "Untap all creatures you control during each other player's untap step."),
    ("Pemmin's Aura", "{U}: Untap enchanted creature."),
    ("Freed from the Real", "{U}: Untap enchanted creature."),
    # artifacts only, and "tap or untap"
    ("Unwinding Clock", "Untap all artifacts you control"),
    ("Voltaic Key", "Untap target artifact."),
    ("Pestermite", "you may tap or untap target permanent"),
    # stealing it is not ramp
    ("Word of Seizing", "Untap target permanent and gain control of it"),
    # the cost paid back, with no land of your choice named as a target
    ("Frantic Search", "Untap up to three lands."),
    ("Turnabout", "untap all tapped permanents of that type that player controls"),
    # "doesn't untap" and the tax pieces
    ("Winter Orb", "players can't untap more than one land during their untap steps"),
    ("Static Orb", "players can't untap more than two permanents during their untap steps"),
    ("Stasis", "Players skip their untap steps."),
    ("Claustrophobia", "Enchanted creature doesn't untap during its controller's untap step."),
    # vigilance is not an untap
    ("Vigilance", "Enchanted creature has vigilance."),
])
def test_untap_and_land_text_that_is_not_ramp(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "ramp" not in guards.role_tags(c)


def test_ramp_against_the_searches():
    """Nonland cards of each search the ramp tag reads."""
    extra = in_search('f:commander o:"additional land"')
    assert (len(extra), len(tagged('f:commander o:"additional land"', "ramp"))) == (42, 42)
    assert (len(in_search('f:commander o:"untap all lands"')),
            len(tagged('f:commander o:"untap all lands"', "ramp"))) == (12, 12)
    assert (len(in_search('f:commander o:"untap target land"')),
            len(tagged('f:commander o:"untap target land"', "ramp"))) == (17, 17)
    # "untap target permanent": the "tap or untap" tricks and Word of
    # Seizing are the ones left out.
    q = 'f:commander o:"untap target permanent"'
    left = sorted(c["name"] for c in in_search(q) if "ramp" not in guards.role_tags(c))
    assert len(in_search(q)) == 33 and len(left) == 16
    assert all("tap or untap" in card(n)["oracle_text"]
               or n == "Word of Seizing" for n in left), left
    # "untap all": creatures, artifacts and typed untaps are left out.
    q = 'f:commander o:"untap all"'
    assert len(in_search(q)) == 91
    assert sorted(tagged(q, "ramp")) == [
        "Awakening", "Bear Umbra", "Beledros Witherbloom", "Bumi, Unleashed",
        "Curse of Bounty", "Dramatic Reversal", "Emrakul, the Exigent Doom",
        # Great Train Heist: since 2027-01-01 (Treasure that enters tapped).
        "Fiery Gambit", "Great Train Heist", "Hunting Wilds", "Innocuous Researcher",
        "Intellectual Offering", "Llanowar Druid", "Nature's Will",
        "Patron of the Orochi", "Reset", "Rude Awakening", "Seedborn Muse",
        "Sword of Feast and Famine", "Teferi, Who Slows the Sunset",
        "Unstoppable Plan", "Wilderness Reclamation", "Woodland Guidance",
        "Zacama, Primal Calamity",
    ]


# --------------------------------------------------------------------------- #
# 3a. Removal: bounce, tucks, -1/-1 counters, pacifying Auras
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name, phrase", [
    # bounce of a permanent that may be an opponent's
    ("Chain of Vapor", "Return target nonland permanent to its owner's hand."),
    ("Capsize", "Return target permanent to its owner's hand."),
    ("Vapor Snag", "Return target creature to its owner's hand."),
    ("Reflector Mage", "return target creature an opponent controls to its owner's hand"),
    ("Venser, Shaper Savant", "return target spell or permanent to its owner's hand"),
    ("Cyclonic Rift", "Return target nonland permanent you don't control to its owner's hand."),
    ("Sea God's Revenge", "Return up to three target creatures your opponents control to their owners' hands."),
    # library tucks and the shuffle-away answers
    ("Chaos Warp", "The owner of target permanent shuffles it into their library"),
    ("Oblation", "The owner of target nonland permanent shuffles it into their library"),
    ("Condemn", "Put target attacking creature on the bottom of its owner's library."),
    ("Unexpectedly Absent", "Put target nonland permanent into its owner's library"),
    ("Oust", "Put target creature into its owner's library second from the top."),
    ("Temporal Spring", "Put target permanent on top of its owner's library."),
    ("Reality Shift", "Exile target creature."),
    ("Beast Within", "Destroy target permanent."),
    # -1/-1 counters on a creature you choose
    ("Skinrender", "put three -1/-1 counters on target creature"),
    ("Contagion Clasp", "put a -1/-1 counter on target creature"),
    ("Yawgmoth, Thran Physician", "Put a -1/-1 counter on up to one target creature"),
    # pacifying Auras
    ("Pacifism", "Enchanted creature can't attack or block."),
    ("Arrest", "Enchanted creature can't attack or block"),
    ("Faith's Fetters", "Enchanted permanent can't attack or block"),
    ("Darksteel Mutation", "it loses all other abilities, card types, and creature types"),
    ("Imprisoned in the Moon", "loses all other card types and abilities"),
    ("Kenrith's Transformation", "Enchanted creature loses all abilities"),
    ("Lignify", "loses all abilities"),
    ("Song of the Dryads", "Enchanted permanent is a colorless Forest land."),
])
def test_removal_the_owner_now_counts(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "removal" in guards.role_tags(c)


@pytest.mark.parametrize("name, phrase", [
    # saving your own card
    ("Rescue", "Return target permanent you control to its owner's hand."),
    ("Kor Skyfisher", "return a permanent you control to its owner's hand"),
    ("Whitemane Lion", "return a creature you control to its owner's hand"),
    ("Nightscape Apprentice", "Put target creature you control on top of its owner's library."),
    # a spell alone: no permanent leaves
    ("Reprieve", "Return target spell to its owner's hand."),
    # a land alone
    ("Aven Fogbringer", "return target land to its owner's hand"),
    ("Uproot", "Put target land on top of its owner's library."),
    # a graveyard card
    ("Noxious Revival", "Put target card from a graveyard on top of its owner's library."),
    # a -1/-1 counter on your own creature, as a cost
    ("Devoted Druid", "Put a -1/-1 counter on this creature: Untap this creature."),
    # an Aura that does less than pacify
    ("Vow of Duty", "can't attack you or planeswalkers you control"),
    ("Claustrophobia", "Enchanted creature doesn't untap during its controller's untap step."),
    ("Guard Duty", "Enchanted creature has defender."),
    # the same words off an Aura
    ("Humility", "All creatures lose all abilities and have base power and toughness 1/1."),
    ("Oko, Thief of Crowns", "Target artifact or creature loses all abilities"),
    ("Wayward Swordtooth", "This creature can't attack or block unless you have the city's blessing."),
])
def test_bounce_tuck_and_aura_text_that_is_not_removal(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "removal" not in guards.role_tags(c)


def test_removal_against_the_searches():
    """Pacifying Auras: all 74 Auras that say "can't attack"; the 27 not
    read say less than "can't attack or block" (it still blocks, it may
    still attack someone else, or the Aura sits on your own creature),
    but for the conditional one named below."""
    q = 'f:commander t:aura o:"can\'t attack"'
    pool = in_search(q)
    assert len(pool) == 74 and len(tagged(q, "removal")) == 47
    conditional = []
    for c in pool:
        if "removal" not in guards.role_tags(c):
            text = c["oracle_text"]
            if not ("can't attack or block" not in text
                    or "can't attack or block unless" in text
                    or "nchant creature you control" in text):
                conditional.append(c["name"])
    # "Enchanted creature gets +2/+2 as long as it's a Human. Otherwise,
    # it can't attack or block": a pump half the time; not read.
    assert conditional == ["Bonds of Faith"]
    # Bounce: all 285 cards that say "return target" and "owner's hand"
    # (282 are not lands). The 43 not read return your own permanent, a
    # card from a graveyard, a spell alone or a land alone.
    q = 'f:commander o:"return target" o:"owner\'s hand"'
    assert len(in_search(q)) == 282
    assert len(tagged(q, "removal")) == 239


# --------------------------------------------------------------------------- #
# 3b. Board wipes: one-sided, -1/-1 counters, artifacts and enchantments
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name, phrase", [
    # one-sided
    ("Cyclonic Rift", "Overload {6}{U}"),
    ("In Garruk's Wake", "Destroy all creatures you don't control"),
    ("Plague Wind", "Destroy all creatures you don't control."),
    ("Ruinous Ultimatum", "Destroy all nonland permanents your opponents control."),
    ("Massacre Wurm", "creatures your opponents control get -2/-2 until end of turn"),
    ("Elesh Norn, Grand Cenobite", "Creatures your opponents control get -2/-2."),
    ("River's Rebuke", "Return all nonland permanents target player controls to their owner's hand."),
    ("Aetherize", "Return all attacking creatures to their owner's hand."),
    ("Settle the Wreckage", "Exile all attacking creatures target player controls."),
    ("Scourge of Fleets", "return each creature your opponents control with toughness X or less to its owner's hand"),
    # -1/-1 counters on each creature
    ("Black Sun's Zenith", "Put X -1/-1 counters on each creature."),
    ("Carnifex Demon", "Put a -1/-1 counter on each other creature."),
    ("Midnight Banshee", "put a -1/-1 counter on each nonblack creature"),
    ("Archfiend of Ifnir", "put a -1/-1 counter on each creature your opponents control"),
    ("Contagion Engine", "put a -1/-1 counter on each creature target player controls"),
    # mass removal of artifacts and enchantments
    ("Bane of Progress", "destroy all artifacts and enchantments"),
    ("Shatterstorm", "Destroy all artifacts."),
    ("Tranquility", "Destroy all enchantments."),
    ("Back to Nature", "Destroy all enchantments."),
    ("Fracturing Gust", "Destroy all artifacts and enchantments."),
    # all creatures to their owners' libraries
    ("Terminus", "Put all creatures on the bottom of their owners' libraries."),
    ("Hallowed Burial", "Put all creatures on the bottom of their owners' libraries."),
])
def test_wipes_the_owner_now_counts(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "wipe" in guards.role_tags(c)
    # ``interaction`` reads the same wipe patterns: its row agrees.
    assert "board_wipe" in oracle_categories(c["oracle_text"], c["type_line"])


@pytest.mark.parametrize("name, phrase", [
    # mass land denial is not a board wipe
    ("Armageddon", "Destroy all lands."),
    ("Ravages of War", "Destroy all lands."),
    ("Impending Disaster", "destroy all lands"),
    ("Boom // Bust", "Destroy all lands."),
    ("Tsunami", "Destroy all Islands."),
    # one-sided, but too small to clear a board
    ("Cower in Fear", "Creatures your opponents control get -1/-1 until end of turn."),
    ("Hysterical Blindness", "Creatures your opponents control get -4/-0 until end of turn."),
    ("Plague Engineer", "Creatures of the chosen type your opponents control get -1/-1."),
    # tapping is not removing
    ("Sleep", "Tap all creatures target player controls."),
    # a counter on your own creature, or on one creature
    ("Skinrender", "put three -1/-1 counters on target creature"),
    ("Lockjaw Snapper", "put a -1/-1 counter on each creature with a -1/-1 counter on it"),
])
def test_mass_text_that_is_not_a_wipe(name, phrase):
    c = card(name)
    assert phrase in c["oracle_text"]
    assert "wipe" not in guards.role_tags(c)


def test_destroy_all_lands_search_is_never_a_wipe_for_the_lands():
    """All 11 commander-legal cards that say "destroy all lands". The one
    tagged wipe removes the creatures too."""
    q = 'f:commander o:"destroy all lands"'
    assert len(in_search(q)) == 11
    assert tagged(q, "wipe") == ["Decree of Annihilation"]
    assert "Exile all artifacts, creatures, and lands" in card(
        "Decree of Annihilation")["oracle_text"]
    # Jokulhaups and Obliterate say "Destroy all artifacts, creatures,
    # and lands": the creatures make them wipes.
    for name in ("Jokulhaups", "Obliterate"):
        assert "Destroy all artifacts, creatures, and lands" in card(name)["oracle_text"]
        assert "wipe" in tags(name)


def test_wipes_against_the_searches():
    q = 'f:commander o:"destroy all artifacts"'
    assert (len(in_search(q)), len(tagged(q, "wipe"))) == (33, 33)
    q = 'f:commander o:"destroy all enchantments"'
    assert (len(in_search(q)), len(tagged(q, "wipe"))) == (18, 18)
    q = 'f:commander o:"each creature" o:"-1/-1 counter"'
    # Not read: counters each creature ENTERS with (Canker Abomination,
    # Pyrrhic Revival), on creatures that already have one (Lockjaw
    # Snapper) and Heartmender's "remove a -1/-1 counter".
    assert sorted(c["name"] for c in in_search(q) if "wipe" not in guards.role_tags(c)) == [
        "Canker Abomination", "Heartmender", "Lockjaw Snapper", "Pyrrhic Revival",
    ]
    # One-sided shrinks: 49 cards; the 7 read are -2/-2 or more.
    q = 'f:commander o:"your opponents control get -"'
    assert len(in_search(q)) == 49
    assert sorted(tagged(q, "wipe")) == [
        "Archfiend of Sorrows", "Bite of the Black Rose",
        "Elesh Norn, Grand Cenobite", "Golden Demise", "Massacre Wurm",
        "Sandman's Quicksand", "Sephiroth, Planet's Heir",
    ]


# --------------------------------------------------------------------------- #
# Sol Ring, and the classifier
# --------------------------------------------------------------------------- #
def test_sol_ring_is_ramp_and_nothing_here_suggests_cutting_it():
    assert tags("Sol Ring") == {"ramp"}
    assert staples.is_universal_staple("Sol Ring")


def test_the_classifier_reads_the_same_table():
    assert role("Exploration") == "ramp"
    assert role("Seedborn Muse") == "ramp"
    assert role("Pacifism") == "removal"
    assert role("Chain of Vapor") == "removal"
    assert role("Black Sun's Zenith") == "wipe"
    assert role("Tranquility") == "wipe"
    assert role("Armageddon") == "other"
    assert role("Faithless Looting") == "other"


# --------------------------------------------------------------------------- #
# 4. Land floor of 35
# --------------------------------------------------------------------------- #
MIKU_35 = "miku_sim_current_2026-12-20.dck"     # 35 lands
MIKU_38 = "miku_current_2026-12-19.dck"         # 38 lands
MIKU_33 = "miku_sim_target_2026-12-20.dck"      # 33 lands: already under


def _deck(name: str) -> str:
    return (FIXTURES / name).read_text("utf-8")


def _lands(text: str) -> int:
    names = user_guards._deck_names(text)
    counted, unknown = guards.SpecChecker(
        SPEC, ["Trostani, Selesnya's Voice"], lookup=lookup).count("land", names)
    assert unknown == 0
    return counted


def _is_land(name: str):
    """What ``user_guards.default_is_land`` answers on the owner's PC,
    from the fixtures instead of the local snapshot cache."""
    if staples.is_basic_land(name):
        return True
    row = lookup(name)
    return None if row is None else guards.is_land_card(row)


def _floor_refusals(text: str, add: str, cut: str) -> list:
    """The category floor alone (the other guards switched off)."""
    out = user_guards.filter_swaps(text, [add], [cut], bracket=3, card_lookup=lookup,
                                   is_land=_is_land, guards=("category_floor",))
    assert all(r.guard == "category_floor" for r in out.refusals)
    return out.refusals


def _all_refusals(text: str, add: str, cut: str) -> list[str]:
    """Every guard, as the propose loop and apply_bracket_swaps run them."""
    out = user_guards.filter_swaps(text, [add], [cut], bracket=3, card_lookup=lookup,
                                   is_land=_is_land)
    return [r.guard for r in out.refusals]


def test_the_file_carries_the_land_floor():
    assert SPEC.floors["lands"] == 35 and SPEC.targets["lands"] == 37
    assert swap_process.FLOOR_CATEGORY_TAG["lands"] == "land"
    header = (REPO / "src/commander_builder/data/swap_process.yaml").read_text("utf-8")
    assert "a land floor of 35 (target 37)" in header
    assert "- lands: target 37, floor 35" in swap_process.advisor_block(SPEC)


def test_the_land_count_is_the_health_grades_count_one_per_copy():
    """Basics come several copies to a line ("7 Forest"): each copy is a
    land. The count is the one ``deck_health`` and the build shape line
    give (front face decides)."""
    from commander_builder.deck_health import _mana_health_signal
    for name, lands in ((MIKU_35, 35), (MIKU_38, 38), (MIKU_33, 33)):
        text = _deck(name)
        assert "7 Forest" in text or "11 Forest" in text
        assert _lands(text) == lands
        assert _mana_health_signal(text, lookup=bs._with_basics(lookup))["lands"] == lands
        assert bs.lands_line(text, bs._with_basics(lookup))["count"] == lands


def test_a_swap_that_leaves_34_lands_is_refused():
    text = _deck(MIKU_35)
    refused = _floor_refusals(text, "Rampant Growth", "Temple Garden")
    assert [r.reason for r in refused] == [
        "Temple Garden is a land; cutting it for Rampant Growth leaves lands at 34, "
        "below the floor of 35 (target 37) (lands are counted by front face; a "
        "spell-front MDFC land is not counted)"]
    assert swap_process.breaks_style(refused[0].reason) == []
    assert swap_process.plain(refused[0].reason) == refused[0].reason


def test_cutting_one_copy_of_a_basic_counts_as_one_land():
    refused = _floor_refusals(_deck(MIKU_35), "Rampant Growth", "Forest")
    assert len(refused) == 1 and "leaves lands at 34" in refused[0].reason


def test_land_for_land_is_never_a_floor_refusal():
    for name in (MIKU_35, MIKU_38, MIKU_33):
        assert _floor_refusals(_deck(name), "Gavony Township", "Temple Garden") == []
        assert _floor_refusals(_deck(name), "Swamp", "Temple Garden") == []
        assert _all_refusals(_deck(name), "Gavony Township", "Temple Garden") == []


def test_a_deck_with_lands_to_spare_is_not_refused_by_the_floor():
    """38 lands: a land for a spell leaves 37, and the floor is silent.
    The land-for-spell protection refuses it all the same."""
    text = _deck(MIKU_38)
    assert _floor_refusals(text, "Rampant Growth", "Temple Garden") == []
    assert _all_refusals(text, "Rampant Growth", "Temple Garden") == ["no_land_for_spell"]


def test_a_deck_already_under_the_floor_may_not_get_worse():
    """33 lands, like every other category floor: a swap that keeps the
    count (land for land, spell for spell) is not refused for the deck
    being under the floor already; a land for a spell is."""
    text = _deck(MIKU_33)
    assert _floor_refusals(text, "Gavony Township", "Temple Garden") == []
    assert _floor_refusals(text, "Rampant Growth", "Cultivate") == []
    refused = _floor_refusals(text, "Rampant Growth", "Temple Garden")
    assert len(refused) == 1 and "leaves lands at 32" in refused[0].reason


def test_a_spell_for_a_land_raises_the_count_and_is_not_refused():
    assert _floor_refusals(_deck(MIKU_33), "Gavony Township", "Cultivate") == []


def test_the_land_for_spell_protection_stays_and_answers_first():
    """With every guard on, a land cut for a spell is stopped by the older
    ``no_land_for_spell`` guard before the swap process checks run, so
    its refusal is the one the owner reads. The land floor is the second
    line: it speaks when that guard is switched off or cannot tell the
    card is a land, and it would hold if the "land count genuinely high"
    exception of step 5 were ever coded."""
    assert _all_refusals(_deck(MIKU_35), "Rampant Growth", "Temple Garden") == [
        "no_land_for_spell"]
    # The older guard cannot read Temple Garden (cold snapshot cache);
    # the swap process lookup can: the floor refuses.
    out = user_guards.filter_swaps(
        _deck(MIKU_35), ["Rampant Growth"], ["Temple Garden"], bracket=3,
        card_lookup=lookup, is_land=lambda name: None)
    assert "category_floor" in [r.guard for r in out.refusals]
    assert any("leaves lands at 34" in r.reason for r in out.refusals)


# --------------------------------------------------------------------------- #
# The eleven shipped bracket swaps
# --------------------------------------------------------------------------- #
def test_no_shipped_swap_loses_a_floor_category_it_did_not_lose_before():
    """``scripts/bracket_downswaps_2026-12-22.csv``. The owner's decks are
    on his PC, so the counts cannot be checked here; what can be is which
    floor category each swap gives up (card out has it, card in does
    not), since a floor refuses nothing else. Two swaps give up ramp, as
    they did before these decisions; none gives up draw, removal, a wipe
    or a land."""
    rows = list(csv.DictReader(
        (REPO / "scripts/bracket_downswaps_2026-12-22.csv").open(encoding="utf-8")))
    assert len(rows) == 11
    floor_tags = set(swap_process.FLOOR_CATEGORY_TAG.values())
    gives_up = {}
    for row in rows:
        out_tags = guards.SpecChecker(SPEC, [], lookup=lookup).tags(row["card_out"])
        in_tags = guards.SpecChecker(SPEC, [], lookup=lookup).tags(row["card_in"])
        assert out_tags is not None and in_tags is not None, row
        lost = (out_tags - in_tags) & floor_tags
        if lost:
            gives_up[(row["card_out"], row["card_in"])] = lost
        assert row["card_out"] != "Sol Ring"
    assert gives_up == {
        ("Mana Drain", "Counterspell"): {"ramp"},
        ("Phyrexian Altar", "Woe Strider"): {"ramp"},
    }
    # The three land swaps are land for land.
    for out, add in (("Gaea's Cradle", "Gavony Township"),
                     ("Ancient Tomb", "Jungle Shrine"), ("Gemstone Caverns", "Swamp")):
        checker = guards.SpecChecker(SPEC, [], lookup=lookup)
        assert checker.tags(out) == checker.tags(add) == {"land"}


def test_no_swap_of_the_second_list_loses_a_floor_category_but_ramp():
    """``scripts/bracket_downswaps_2026-12-27.csv``, the same check as the
    first list. Its rows name cards the first list did not (Sylvan Tutor,
    Fraying Sanity, Innkeeper's Talent, Branching Evolution); their rows
    are in ``fixtures/oracle_three_card_2026-12-27.json``, the capture
    made for that list. Two swaps give up ramp (Mana Drain twice); none
    gives up draw, removal, a wipe, graveyard hate or a land."""
    second = _js("oracle_three_card_2026-12-27.json")["cards"]

    def look(name: str):
        return second.get(name) or lookup(name)

    rows = list(csv.DictReader(
        (REPO / "scripts/bracket_downswaps_2026-12-27.csv").open(encoding="utf-8")))
    assert len(rows) == 10
    floor_tags = set(swap_process.FLOOR_CATEGORY_TAG.values())
    gives_up = []
    for row in rows:
        checker = guards.SpecChecker(SPEC, [], lookup=look)
        out_tags, in_tags = checker.tags(row["card_out"]), checker.tags(row["card_in"])
        assert out_tags is not None and in_tags is not None, row
        lost = (out_tags - in_tags) & floor_tags
        if lost:
            gives_up.append((row["deck"], row["card_out"], row["card_in"], lost))
        assert row["card_out"] != "Sol Ring"
    assert gives_up == [
        ("[USER] First Sliver Fun v2 [B3].dck", "Mana Drain", "Arcane Denial", {"ramp"}),
        ("[USER] Mothy [B3].dck", "Mana Drain", "Counterspell", {"ramp"}),
    ]
    # The two land swaps are land for land.
    for out, add in (("Gaea's Cradle", "Gavony Township"), ("Gemstone Caverns", "Swamp")):
        checker = guards.SpecChecker(SPEC, [], lookup=look)
        assert checker.tags(out) == checker.tags(add) == {"land"}
