"""Which cards are "extra turn" and "mass land denial" cards, read from
their oracle text.

WHY THIS MODULE (2026-12-26). The bracket estimator knew these two card
classes only from two short hand-kept name lists (13 extra-turn cards, 16
mass-land-denial cards, seeded from an audit prompt). Compared with
Commander Spellbook's replies on fourteen real decks, the lists missed
Final Fortune, Last Chance and Warrior's Oath, and every one of twelve
land-denial cards in one list: the lists held only "destroy all lands"
style spells, while WotC's own definition is much wider. A list typed by
hand cannot keep up with the card pool, so the class is now DERIVED: a
small set of named oracle-text shapes, each tied to a phrase of the
official wording, applied to every card.

THE OFFICIAL WORDING THE SHAPES IMPLEMENT.

  Mass land denial ("Introducing Commander Brackets Beta", pinned by
  ``tests/fixtures/wotc_mass_land_denial_definition_2026-12-26.txt``):
  "These cards regularly destroy, exile, and bounce other lands, keep
  lands tapped, or change what mana is produced by four or more lands per
  player without replacing them. Examples in this category are Armageddon,
  Ruination, Sunder, Winter Orb, and Blood Moon." Barred in Brackets 1 to
  4 since 2026-12-14 (``bracket_rules``).

  Extra turns (update of 2026-12-14, pinned by
  ``tests/fixtures/wotc_brackets_announcement_2026-12-14.txt``): "Do you
  intend to take more than one additional turn?", "you really shouldn't
  have more than one flat extra-turn effect per deck", and, as the
  fallback, "no more than one extra-turn card per deck". The same text
  uses Ral Zarek (whose last loyalty ability "could theoretically take up
  to five additional turns even though it's quite unlikely he'll ever
  ultimate") as the example of a card that should not be read as a plan.

WHAT A VERDICT LOOKS LIKE. :func:`extra_turn` and
:func:`mass_land_denial` return None, or a :class:`Verdict` with

  ``counted``  True when the card counts toward the bracket rule;
  ``shape``    which rule fired (a key of :data:`SHAPES`);
  ``why``      the same in plain words, for the audit line.

``counted`` is False for the two cases the official text itself sets
aside, and the card is then shown but floors nothing:

  * the effect sits on a loyalty ability that costs six or more loyalty
    (a planeswalker's last ability: WotC's Ral Zarek example);
  * the extra turn goes to an opponent (Emrakul, the Promised End).

WHAT IS DELIBERATELY NOT MASS LAND DENIAL HERE (each is a test):

  * one land at a time by target (Strip Mine, Wasteland, a repeatable
    "destroy target land"): not "four or more lands per player";
  * Vorinclex, Voice of Hunger: WotC says it "doesn't fully fit our
    description given" and put it on the Game Changers list instead;
  * a choice that need not be a land ("sacrifices a creature or land",
    "sacrifices half the permanents they control of their choice");
  * "all permanents" narrowed to permanents a land is not (added
    2026-12-26 after the owner's first real run floored Eldrazi decks at
    Bracket 5): All Is Dust ("that are one or more colors"; lands are
    colourless), Ravnica at War ("multicolored"), Season of Gathering
    ("of the chosen type", artifact or enchantment), Cataclysmic Gearhulk
    and Ajani, Nacatl Avenger ("from among the nonland permanents");
  * effects on lands YOU control only, and lands that are replaced
    ("search their library for a basic land": "without replacing them").

HOW IT WAS CHECKED. The shapes were written against, and are pinned by,
real Scryfall card objects captured 2026-12-26 through the capture lane
(``tests/fixtures/scryfall_bracket_card_pools_2026-12-26.json``): every
card whose text mentions an extra turn (62), every card Scryfall's
community tags call ``extra-turn`` (59) or ``mass-land-denial`` (117),
and 890 more cards from broad land-text searches as the negative pool.
A second pool, captured the same day after the owner's first run
(``tests/fixtures/scryfall_all_permanents_pool_2026-12-26.json.gz``),
holds what the first one lacked: every card that removes "all ...
permanents" (71) and every "chooses ... sacrifices the rest" card (18).
The first pool's searches all named a land word, so a card that says only
"permanents" was never in it and the shape for it was never tested
against a card it should NOT match.
Scryfall's tags and Commander Spellbook's flags are a reference, not the
rule: where they are wider than the official wording the difference is
listed card by card in that fixture's test.

The name lists in ``data/bracket_card_lists.json`` are this module's
output over that pool, kept so a machine with no oracle cache gives the
same answer; ``scripts/refresh_card_lists.py`` re-derives them from the
local oracle snapshots.

Core-layer module: pure functions, no I/O, no web imports.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

#: shape key -> the plain-words reason shown beside a card.
SHAPES: dict[str, str] = {
    # extra turns
    "extra_turn": "gives its controller an extra turn",
    "extra_turn_ultimate": (
        "extra turn only from a loyalty ability costing six or more "
        "(not counted: WotC's Ral Zarek example)"),
    "extra_turn_opponent": "the extra turn goes to an opponent (not counted)",
    # mass land denial, by the phrase of the official definition
    "removes_all_lands": "destroys, exiles, bounces or takes all lands",
    "removes_lands_of_a_type": "destroys or bounces every land of one basic type",
    "removes_many_lands": "makes players lose four or more lands, or all but a few",
    "recurring_land_loss": "takes a land from players turn after turn",
    "keeps_lands_tapped": "keeps lands tapped",
    "changes_mana": "changes what mana lands produce",
    "land_denial_ultimate": (
        "land denial only from a loyalty ability costing six or more "
        "(not counted)"),
}

#: A loyalty ability costing this much or more is a planeswalker's last
#: ability and is not counted (the smallest in the captured pool is
#: Liliana of the Veil's 6; Ral Zarek, WotC's own example, is 7).
ULTIMATE_LOYALTY_COST = 6


@dataclass(frozen=True)
class Verdict:
    counted: bool
    shape: str

    @property
    def why(self) -> str:
        return SHAPES[self.shape]


def oracle_text(card: Optional[dict]) -> str:
    """Lowercased oracle text of a card and its faces, reminder text
    (the parenthesised parts) removed. Accepts a full Scryfall object or
    the trimmed ``{name, oracle_text, ...}`` rows of the oracle fixtures
    (which join faces with ``//``)."""
    card = card or {}
    parts = [str(card.get("oracle_text") or "")]
    for face in card.get("card_faces") or []:
        if isinstance(face, dict):
            parts.append(str(face.get("oracle_text") or ""))
    text = "\n".join(p for p in parts if p).lower()
    text = text.replace("\u2212", "-").replace("\u2014", "-").replace("\u2019", "'")
    return re.sub(r"\([^()]*\)", "", text)


_LOYALTY_COST = re.compile(r"^\W*\[?-(\d+)\]?:")
_GRANTED_LOYALTY = re.compile(r"\"\[-(\d+)\]:[^\"]*$")


def _is_ultimate(text: str, start: int) -> bool:
    """Is the match at ``start`` inside a loyalty ability costing
    :data:`ULTIMATE_LOYALTY_COST` or more? Covers a planeswalker's own
    line ("-7: ...") and a granted one (Ichormoon Gauntlet's
    ``"[-12]: Take an extra turn"``)."""
    line_start = text.rfind("\n", 0, start) + 1
    line = text[line_start:start]
    m = _LOYALTY_COST.match(line) or _GRANTED_LOYALTY.search(line)
    return bool(m) and int(m.group(1)) >= ULTIMATE_LOYALTY_COST


# --------------------------------------------------------------------------- #
# Extra turns
# --------------------------------------------------------------------------- #
# "Take an extra turn after this one" / "target player takes two extra
# turns" / "you take an extra turn" / "takes X extra turns". Anchored on
# take(s), so text that only PREVENTS extra turns ("If a player would
# begin an extra turn, that player skips that turn instead": Stranglehold,
# Trouble in Pairs) never matches.
_EXTRA_TURN = re.compile(
    r"(?P<who>target opponent |that player |they )?"
    r"\btakes? (?:an|two|three|x|\d+) extra turns?\b")


def extra_turn(card: Optional[dict]) -> Optional[Verdict]:
    """The card's extra-turn verdict, or None when it grants none.

    Counted: any card that can give its controller an extra turn, also
    one that then loses the game (Final Fortune still takes the turn) and
    one with a condition (Seedtime, Stitch in Time): the official fallback
    is "no more than one extra-turn card per deck".
    """
    text = oracle_text(card)
    grants = list(_EXTRA_TURN.finditer(text))
    if not grants:
        # Perch Protection: the keyword line itself names the receiver.
        return (Verdict(False, "extra_turn_opponent")
                if "gift an extra turn" in text else None)
    own = [m for m in grants if not m.group("who")]
    if not own:
        return Verdict(False, "extra_turn_opponent")
    if all(_is_ultimate(text, m.start()) for m in own):
        return Verdict(False, "extra_turn_ultimate")
    return Verdict(True, "extra_turn")


# --------------------------------------------------------------------------- #
# Mass land denial
# --------------------------------------------------------------------------- #
_TYPE = r"(?:plains|islands|swamps|mountains|forests)"
_FOUR_UP = r"(?:four|five|six|seven|eight|nine|ten|x|[4-9]|\d\d)"
#: The word "lands" in an object list ("nonland" has no word break before
#: "land", so it never matches).
_LANDS_WORD = re.compile(r"\blands\b")
_SELF_ONLY = re.compile(r"\b(?:lands|permanents) you (?:control|own)\b")
#: "all ... permanents" takes in the lands only when nothing narrows it to
#: permanents a land is not. Read from the real cards the owner's first
#: audit run was wrong about (2026-12-26), each a negative test:
#:   words BEFORE "permanents" must all be from this short list. A colour
#:   ("destroy all white permanents": Anarchy), "multicolored" (Ravnica at
#:   War), "nonland", "nontoken" (Thieves' Auction, a redistribution) and
#:   "but that many" (Choice of Damnations) are not on it; lands are
#:   colourless.
_KEEPS_LANDS_BEFORE = re.compile(
    r"^(?:(?:other|nonartifact|noncreature|nonenchantment|nonplaneswalker) )*$")
#:   words AFTER "permanents" must not narrow it either: "that are one or
#:   more colors" (All Is Dust), "of the chosen type" (Season of Gathering:
#:   artifact or enchantment), "of the color of your choice" (Wash Out),
#:   "named ..." (Wirefly Hive), "with that name / that spell's mana value"
#:   (Eye of Singularity, Celestial Kirin), "attached to creatures" (End
#:   Hostilities).
_NARROWED_AFTER = re.compile(
    r"^ (?:(?:they|you|that player|target \w+|your opponents) controls? )?"
    r"(?:that are\b|that's\b|that aren't\b|of the\b|of that\b|named\b|"
    r"with\b|attached\b)")
#: "of the chosen type" does take lands when land is one of the choices.
_CHOSEN_TYPE = re.compile(r"^ of (?:the chosen|that) type\b")
_LAND_IS_A_CHOICE = re.compile(r"\bchooses? [^.\n]*\bland\b")
#: Urza's Sylex ("Each player chooses six lands they control. Destroy all
#: other permanents"): every player keeps six lands, the same as Planetary
#: Annihilation below, and Scryfall does not tag either.
_KEEPS_SIX_LANDS = re.compile(
    r"chooses (?:six|seven|eight|nine|ten) lands they control\. $")


def _object_list_takes_lands(what: str, text: str) -> bool:
    """Does the object list after "destroy all" (``what``, one sentence)
    take in lands in general? ``text`` is the whole card, for a chosen
    type."""
    if _SELF_ONLY.search(what):
        return False
    if _LANDS_WORD.search(what):
        return True
    for m in re.finditer(r"\bpermanents\b", what):
        # The words of this list item only: back to the last "," / "and".
        before = re.split(r",\s*|\band\b\s*|\bor\b\s*|\ball\b\s*", what[:m.start()])[-1]
        after = what[m.end():]
        if not _KEEPS_LANDS_BEFORE.match(before):
            continue
        if _CHOSEN_TYPE.match(after):
            if _LAND_IS_A_CHOICE.search(text):
                return True
            continue
        if _NARROWED_AFTER.match(after):
            continue
        return True
    return False


# [^.\n] keeps every shape inside one sentence.
_ALL_OBJECTS = re.compile(
    r"\b(?:destroys?|exiles?|returns?|sacrifices?|gains? control of) all "
    r"(?P<what>[^.\n]*)")
_ALL_OF_TYPE = re.compile(
    r"\b(?:destroys?|exiles?|returns?) all " + _TYPE + r"\b(?! you control)")
_ONE_OFFS_ALL = tuple(re.compile(p) for p in (
    # Cleansing
    r"for each land, destroy that land",
    # Wake of Destruction
    r"all other lands with the same name",
    # Sway of the Stars
    r"shuffles [^.\n]*all permanents they own into",
))
_MANY = tuple(re.compile(p) for p in (
    # Wildfire, Destructive Force, Death Cloud, Tectonic Break, Epicenter,
    # Keldon Firebombers ("all lands they control except for three")
    r"each (?:player|opponent) [^.\n]*sacrifices (?:" + _FOUR_UP + r"|all) (?:\w+ )?lands\b",
    # Pox
    r"sacrifices (?:a third|half) of the lands\b",
    # Thoughts of Ruin
    r"each (?:player|opponent) sacrifices a land [^.\n]*for each\b",
    # Cataclysm, Global Ruin, Balance, Limited Resources (keeps five),
    # Razia's Purification. "From among the NONLAND permanents they
    # control" (Cataclysmic Gearhulk, Mythos of Snapdax, Ajani, Nacatl
    # Avenger's -4) touches no land and does not match: "nonland" has no
    # word break before "land", and "permanents" must not follow
    # "nonland ". NOT Planetary Annihilation ("chooses six
    # lands"): it leaves every player six lands, WotC printed it in a
    # preconstructed deck (World Shaper, 2025) and Scryfall does not tag it.
    r"each (?:player|opponent) chooses (?!(?:six|seven|eight|nine|ten) lands)"
    r"[^.\n]*(?:\blands?\b|(?<!nonland )\bpermanents\b)"
    r"[^.\n]*sacrifices the rest",
    # Burning of Xinye, Avalanche, Rumbling Crescendo
    r"\bdestroys? (?:up to )?" + _FOUR_UP + r" (?:target )?(?:\w+ )?lands\b",
))
_RECURRING = tuple(re.compile(p) for p in (
    # Mana Vortex, Destructive Flow, Stoneshaker Shaman, Desolation,
    # Burning Sands, Earthlink, Mana Breach, Overburden. "a creature or
    # land" (Tainted Aether) is a choice and does not match; a
    # combat-damage trigger (Destructive Urge) hits one player a land at
    # a time and does not match either.
    r"(?:at the beginning of each|whenever) (?:(?!combat damage)[^.\n])*, "
    r"(?:that player|each player[^.\n]*?|that creature's controller|its controller) "
    r"(?:sacrifices|returns) an? (?:\w+ )?land\b(?! or\b)",
    # Land Equilibrium
    r"would put a land onto the battlefield, [^.\n]*sacrifices a land\b",
    # Price of Glory, Storm Cauldron
    r"whenever a (?:player taps a land|land is tapped) for mana, [^.\n]*"
    r"(?:destroy that land|return it to its owner's hand)",
))
_TAPPED = tuple(re.compile(p) for p in (
    # Back to Basics, Rising Waters, Hokori, Choke, Mist of Stagnation.
    # "Nonland permanents don't untap" (Embargo) does not match.
    r"(?<!nonland )(?<!snow )\b(?:lands|" + _TYPE + r") don't untap during "
    r"their controllers' untap steps",
    # Mist of Stagnation: bare "Permanents don't untap", at the start of a
    # sentence, so no qualifier in front can narrow it away from lands.
    r"(?m)(?:^|(?<=\. ))permanents don't untap during their controllers' untap steps",
    # Winter Orb, Winter Moon, Static Orb
    r"can't untap more than (?:one|two) (?:nonbasic )?(?:lands?|permanents) during "
    r"their untap steps",
    # Stasis
    r"\bplayers skip their untap steps",
))
_MANA = tuple(re.compile(p) for p in (
    # Blood Moon, Magus of the Moon, Harbinger of the Seas; Conversion and
    # Glaciers ("All Mountains are Plains"). "Each land is a Swamp in
    # addition to its other land types" (Urborg) does not match.
    r"\b(?:nonbasic lands|all lands|all " + _TYPE + r") are " + _TYPE + r"\b(?! in addition)",
    # Contamination, Infernal Darkness, Ritual of Subdual, Naked
    # Singularity, Reality Twist, Hall of Gemstone, Pale Moon
    r"tap(?:s|ped)? (?P<what>[^.\n]*)for mana,? [^.\n]*produces? [^.\n]*"
    r"instead of any other (?:type|color)",
    r"lands tapped for mana produce [^.\n]*instead of any other",
))
#: "without replacing them": the players get basic lands back.
_REPLACED = re.compile(
    r"search(?:es)? (?:their|that player's|its controller's) library for "
    r"[^.\n]*basic land")
#: Not a change to everyone's mana: Damping Sphere (only lands that make
#: two or more mana), your own lands (Pulse of Llanowar, Harvest Mage).
_NARROW_MANA = re.compile(r"for two or more mana|you control|\byou tap\b")
_EXCEPT = re.compile(r"\bexcept\b.*")


def _line_of(text: str, pos: int) -> str:
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    return text[start:end if end != -1 else len(text)]


def _sentence_of(text: str, pos: int) -> str:
    line_start = text.rfind("\n", 0, pos) + 1
    start = max(line_start, text.rfind(". ", 0, pos) + 1)
    ends = [e for e in (text.find(".", pos), text.find("\n", pos)) if e != -1]
    return text[start:min(ends) if ends else len(text)]


def _land_denial_matches(text: str):
    """Yield ``(shape, match)`` for every land-denial shape in ``text``."""
    for m in _ALL_OBJECTS.finditer(text):
        # "Destroy all permanents except for artifacts and lands"
        # (Scourglass) spares the lands: read only what comes before.
        spared = _EXCEPT.search(m.group("what"))
        if spared and re.search(r"\blands\b", spared.group(0)):
            continue
        what = _EXCEPT.sub("", m.group("what"))
        if _KEEPS_SIX_LANDS.search(text[:m.start()]):
            continue
        if _object_list_takes_lands(what, text):
            yield "removes_all_lands", m
    for pattern in _ONE_OFFS_ALL:
        for m in pattern.finditer(text):
            yield "removes_all_lands", m
    for m in _ALL_OF_TYPE.finditer(text):
        yield "removes_lands_of_a_type", m
    for shape, patterns in (("removes_many_lands", _MANY),
                            ("recurring_land_loss", _RECURRING),
                            ("keeps_lands_tapped", _TAPPED)):
        for pattern in patterns:
            for m in pattern.finditer(text):
                yield shape, m
    for pattern in _MANA:
        for m in pattern.finditer(text):
            line = _line_of(text, m.start())
            sentence = _sentence_of(text, m.start())
            if _NARROW_MANA.search(sentence):
                continue
            # One turn only (Pale Moon) is not "regularly"; the same words
            # inside an every-upkeep trigger (Hall of Gemstone) are.
            if "until end of turn" in sentence and "at the beginning of each" not in line:
                continue
            yield "changes_mana", m


def mass_land_denial(card: Optional[dict]) -> Optional[Verdict]:
    """The card's mass-land-denial verdict, or None. See the module
    docstring for the official wording each shape implements."""
    text = oracle_text(card)
    if not text or _REPLACED.search(text):
        return None
    found = list(_land_denial_matches(text))
    if not found:
        return None
    for shape, m in found:
        if not _is_ultimate(text, m.start()):
            return Verdict(True, shape)
    return Verdict(False, "land_denial_ultimate")
