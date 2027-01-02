"""Read what the commander does, and how each card in the 99 meets it.

WHY (2026-12-20, blind-spots survey gap 1). Until this module the only
thing the tool read from a commander's oracle text was a creature type.
Every card in the 99 was graded on generic signals (EDHREC inclusion, a
role bucket), so the tool could not tell a token doubler from a vanilla
body in a populate deck, would have argued against cutting the most
"on-page" card regardless of what it did with the commander, and left
five of the owner's rules blind: ``engine_pieces`` ("read oracle text
and check its interaction with the commander's trigger"), ``traps``,
``self_target_ok``, ``synergy_over_power`` and the ledger's
``oracle_vs_commander`` column.

WHAT IT DOES. Two readings, both from real oracle text and nothing else:

1. ``read_commander`` turns the commander's text into a small structure:
   the events it TRIGGERS on, what its abilities PRODUCE, what its
   abilities NEED to do anything (creature tokens for populate, an untap
   for a ``{T}`` ability, fodder for a sacrifice), and the creature
   types it names.
2. ``read_card`` reads one card against that structure and returns
   named relations, each with the clause of the card that produced it:

     enabler     the card causes an event the commander triggers on
     multiplier  the card multiplies what the commander makes, or makes
                 its triggered ability trigger again
     fuel        the card supplies what a commander ability needs
     payoff      the card rewards something the commander produces
     copy        the card makes copies of the commander
     type        the card is, or cares about, a type the commander names
     trap        the card works against the commander's own mechanic

   and one tier per card:

     trap     works against the commander's mechanic
     engine   the code's reading of the owner's "engine piece": a
              multiplier, a copy of the commander, or an untap / haste
              for its tap ability (his own examples are of this kind:
              Roaming Throne with Zada, Helm of the Host with Yennett)
     feeder   a permanent that keeps enabling or fuelling the commander
              turn after turn (a repeatable token maker in a populate
              deck)
     synergy  any other relation read from the card's text
     body     counts only by its type line (a creature, for a commander
              that triggers on creatures entering)
     none     no interaction read

WHAT IT IS NOT. A rules engine. It is a fixed vocabulary of patterns
(the tables below) over oracle text. Three consequences, all reported
rather than hidden:

* A commander line no pattern recognises is listed under ``unread``.
  When NOTHING is recognised, ``understood`` is False and every card is
  tiered ``unknown`` — never ``none``, because "the tool could not read
  the commander" must not look like "this card does nothing".
* ``none`` means "no interaction READ". The owner's rule says low
  synergy on a generic staple is not a weakness; a Sol Ring is ``none``
  in every deck and that is correct.
* It reads the front face only and one commander at a time (partners
  are read separately and their relations merged).

NO GRADE CHANGES. Nothing here feeds an existing score. Three consumers
use the reading, and only when ``COMMANDER_BUILDER_COMMANDER_READING``
is set (see ``is_enabled``); with it unset each is byte-identical to
before:

* the Claude advisor's request gains a ``commander_interaction`` key;
* the deck judge's prompt gains a block reading each changed card
  against the commander;
* the heuristic advisor stops offering engine pieces and feeders as
  "off-theme" cuts (``shielded_names``).

Core module: no web imports, no network of its own. Every card comes
through an injected ``lookup`` (default: the disk-cached Scryfall
client, as in ``consistency``).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import dck_utils

__all__ = [
    "CardReading",
    "CommanderReading",
    "DeckReading",
    "ENV_VAR",
    "Relation",
    "advisor_payload",
    "engine_piece_names",
    "format_report",
    "is_enabled",
    "ledger_text",
    "main",
    "prompt_block",
    "read_card",
    "read_commander",
    "read_deck",
    "read_names",
    "shielded_names",
]

#: Opt-in for the advisor / deck-judge prompts (same convention as
#: ``COMMANDER_BUILDER_CARD_SCORE``). Unset: prompts are unchanged.
ENV_VAR = "COMMANDER_BUILDER_COMMANDER_READING"

Lookup = Callable[[str], Optional[dict]]

TIERS = ("trap", "engine", "feeder", "synergy", "body", "none", "unknown")
RELATION_KINDS = ("enabler", "multiplier", "fuel", "payoff", "copy", "type", "trap")

#: Event ids, with the words used for them in reports.
EVENT_LABELS = {
    "creature_enters": "a creature entering under your control",
    "type_enters": "a permanent of a named type entering",
    "token_created": "a token being created",
    "landfall": "a land entering under your control",
    "life_gain": "you gaining life",
    "spell_cast": "you casting a spell",
    "self_target_spell": "an instant or sorcery that targets only the commander",
    "attack": "attacking",
    "creature_dies": "a creature of yours dying",
    "sacrifice": "you sacrificing a permanent",
    "draw": "you drawing a card",
    "counters": "+1/+1 counters being placed",
}


def is_enabled() -> bool:
    """True when ``COMMANDER_BUILDER_COMMANDER_READING`` opts this run in."""
    return os.environ.get(ENV_VAR, "").strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Trigger:
    """One event a text triggers on. ``qualifier`` narrows it ("nontoken",
    "power 3 or greater", "instant or sorcery", a creature type)."""
    event: str
    qualifier: str = ""
    clause: str = ""
    #: True when the triggering permanent may be anyone's ("another
    #: creature enters"), not only yours.
    any_controller: bool = False


@dataclass(frozen=True)
class CommanderReading:
    name: str
    type_line: str = ""
    triggers: tuple[Trigger, ...] = ()
    #: Events the commander's own abilities produce.
    produces: tuple[str, ...] = ()
    #: What its abilities need: "creature_token", "untap", "fodder",
    #: "counters".
    needs: tuple[str, ...] = ()
    #: Creature types the commander's text names.
    types: tuple[str, ...] = ()
    #: "toughness" / "power" when a trigger's effect scales with the
    #: entering creature's stat.
    scales_with: str = ""
    #: One sentence per recognised clause, for the report.
    reads: tuple[str, ...] = ()
    #: Lines of the commander's text no pattern recognised.
    unread: tuple[str, ...] = ()
    resolved: bool = True

    @property
    def understood(self) -> bool:
        return bool(self.triggers or self.produces or self.needs or self.types)

    def trigger_events(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(t.event for t in self.triggers))


@dataclass(frozen=True)
class Relation:
    kind: str
    #: The event or need this relation is about.
    about: str
    note: str
    #: The clause of the CARD that produced the relation ("" for a
    #: relation that comes from the card's type line alone).
    evidence: str = ""
    #: True when the relation comes only from what the card IS (a
    #: creature, a Goblin, an instant) rather than from what it says.
    body_only: bool = False
    repeatable: bool = False


@dataclass(frozen=True)
class CardReading:
    name: str
    tier: str
    relations: tuple[Relation, ...] = ()
    resolved: bool = True

    def kinds(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r.kind for r in self.relations))


@dataclass
class DeckReading:
    commanders: list[CommanderReading] = field(default_factory=list)
    cards: list[CardReading] = field(default_factory=list)
    lookup_failures: int = 0

    @property
    def understood(self) -> bool:
        return any(c.understood for c in self.commanders)

    def by_tier(self, tier: str) -> list[CardReading]:
        return [c for c in self.cards if c.tier == tier]

    def get(self, name: str) -> Optional[CardReading]:
        key = name.strip().lower()
        for card in self.cards:
            if card.name.strip().lower() == key:
                return card
        return None

    def counts(self) -> dict[str, int]:
        return {t: len(self.by_tier(t)) for t in TIERS if self.by_tier(t)}

    def to_dict(self) -> dict:
        return {
            "commanders": [asdict(c) | {"understood": c.understood} for c in self.commanders],
            "understood": self.understood,
            "counts": self.counts(),
            "lookup_failures": self.lookup_failures,
            "cards": [asdict(c) for c in self.cards],
        }


# ---------------------------------------------------------------------------
# Text preparation
# ---------------------------------------------------------------------------

_REMINDER = re.compile(r"\([^)]*\)")
_SELF_WORDS = (r"(?:~|this (?:creature|artifact|enchantment|land|permanent|aura|"
               r"equipment|vehicle|class|saga|planeswalker|token|spell|card))")


def _front(value: Optional[str], sep: str) -> str:
    return (value or "").split(sep, 1)[0]


def front_name(card: dict) -> str:
    return _front(card.get("name"), " // ").strip()


def front_type_line(card: dict) -> str:
    type_line = card.get("type_line") or ""
    if not type_line:
        faces = card.get("card_faces") or []
        type_line = (faces[0] or {}).get("type_line", "") if faces else ""
    return _front(type_line, " // ").strip()


def front_oracle(card: dict) -> str:
    """Front-face oracle text. Handles Scryfall's own shape (per-face
    text under ``card_faces``) and the capture lane's (faces joined with
    a ``//`` line)."""
    text = card.get("oracle_text")
    if text is None:
        faces = card.get("card_faces") or []
        text = (faces[0] or {}).get("oracle_text", "") if faces else ""
    return re.split(r"\n//\n", text or "", maxsplit=1)[0]


def normalise(card: dict) -> str:
    """Lowercased front-face text with reminder text removed and the
    card's own name replaced by ``~`` (full name, the part before a
    comma, and a legendary's first name: "Whenever Edgar attacks", unless
    that word is one of the card's subtypes: "Sliver creatures")."""
    text = front_oracle(card)
    name = front_name(card)
    names = [name]
    if "," in name:
        names.append(name.split(",", 1)[0].strip())
    first = name.split(" ", 1)[0].strip(",")
    type_line = front_type_line(card)
    # Not a first word that is one of the card's own subtypes: Sliver
    # Hivelord's "Sliver creatures you control" speaks of Slivers, not of
    # the card, and "~ creatures you control" reads as nothing.
    subtypes = {t.lower() for t in _own_subtypes(type_line)}
    if "legendary" in type_line.lower() and len(first) >= 4 \
            and first.lower() not in subtypes:
        names.append(first)
    for alias in names:
        if alias:
            text = re.sub(rf"\b{re.escape(alias)}(?![\w'])", "~", text)
    text = _REMINDER.sub("", text)
    return text.lower()


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.split("\n") if ln.strip()]


def _clip(clause: str, limit: int = 160) -> str:
    clause = " ".join(clause.split())
    return clause if len(clause) <= limit else clause[: limit - 3].rstrip() + "..."


def _sentence_with(text: str, match: "re.Match[str]") -> str:
    """The line of ``text`` that contains ``match`` (the evidence clause)."""
    start = text.rfind("\n", 0, match.start()) + 1
    end = text.find("\n", match.end())
    return _clip(text[start: end if end != -1 else len(text)])


# ---------------------------------------------------------------------------
# Vocabulary: triggers
# ---------------------------------------------------------------------------

_ENTERS = re.compile(
    r"when(?:ever)? (?P<subj>[^,.:\n]*?) enters?(?: the battlefield)?"
    r"(?: or attacks?)?(?: under your control)?(?=[,. ])")
_CAST = re.compile(
    r"whenever you cast (?:a |an |another |your (?:first|second|third) )?"
    r"(?P<what>[^,.\n]*?)\s*spell(?P<rest>[^,.\n]*)")
_ATTACK = re.compile(
    r"whenever (?P<subj>[^,.\n]*?)(?: enters or)? attacks?\b")
_DIES = re.compile(
    r"whenever (?P<subj>[^,.\n]*?) (?:dies|is put into (?:a|your) graveyard from the battlefield)")
_SIMPLE_TRIGGERS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("life_gain", re.compile(r"whenever you gain life")),
    ("sacrifice", re.compile(r"whenever you sacrifice")),
    ("draw", re.compile(r"whenever you draw")),
    ("counters", re.compile(
        r"whenever (?:one or more )?\+1/\+1 counters? (?:is|are) put")),
    ("token_created", re.compile(r"whenever you create (?:a|one or more) ")),
)
_STOP = frozenset(
    "a an another one or more other you control and nontoken permanent "
    "permanents enters the with under your that this ~".split())
_CARD_TYPES = frozenset(
    "creature artifact enchantment land planeswalker instant sorcery battle".split())


def _subject_types(subj: str) -> list[str]:
    """The type words of a trigger subject ("another angel or cleric you
    control" -> ["angel", "cleric"])."""
    words = re.findall(r"[a-z][a-z'-]+", subj)
    return [w for w in words if w not in _STOP and w not in _CARD_TYPES
            and w not in ("token", "tokens", "creatures", "lands")]


def _qualifier(subj: str) -> str:
    parts = []
    if "nontoken" in subj:
        parts.append("nontoken")
    m = re.search(r"with (power|toughness|mana value) (\d+) or (greater|less)", subj)
    if m:
        parts.append(f"{m.group(1)} {m.group(2)} or {m.group(3)}")
    return ", ".join(parts)


def read_triggers(text: str) -> list[Trigger]:
    """Every trigger the vocabulary recognises in normalised ``text``."""
    out: list[Trigger] = []
    for m in _ENTERS.finditer(text):
        subj = m.group("subj").strip()
        clause = _sentence_with(text, m)
        if "opponent" in subj:
            continue
        own = re.fullmatch(_SELF_WORDS, subj)
        if own:
            continue  # the card's own enters trigger is not an event to feed
        anyone = "you control" not in subj and "your control" not in m.group(0)
        if re.search(r"\btokens?\b", subj):
            out.append(Trigger("token_created", _qualifier(subj), clause, anyone))
            if "creature" in subj:
                out.append(Trigger("creature_enters", "token", clause, anyone))
        elif re.search(r"\bcreatures?\b", subj):
            out.append(Trigger("creature_enters", _qualifier(subj), clause, anyone))
        elif re.search(r"\blands?\b", subj):
            out.append(Trigger("landfall", "", clause, anyone))
        else:
            types = _subject_types(subj)
            if types:
                out.append(Trigger("type_enters", " or ".join(types), clause, anyone))
    for m in _CAST.finditer(text):
        clause = _sentence_with(text, m)
        what = m.group("what").strip()
        if re.search(r"that targets only (?:~|this creature)", m.group("rest")):
            out.append(Trigger("self_target_spell", what, clause))
        else:
            out.append(Trigger("spell_cast", what, clause))
    for m in _ATTACK.finditer(text):
        subj = m.group("subj").strip()
        if "opponent" in subj or "enchanted" in subj or "equipped" in subj:
            continue
        own = bool(re.fullmatch(_SELF_WORDS, subj))
        out.append(Trigger("attack", "self" if own else "", _sentence_with(text, m)))
    for m in _DIES.finditer(text):
        subj = m.group("subj").strip()
        if "opponent" in subj or re.fullmatch(_SELF_WORDS, subj) or "equipped" in subj:
            continue
        if "creature" in subj or _subject_types(subj):
            out.append(Trigger("creature_dies", _qualifier(subj), _sentence_with(text, m),
                               "you control" not in subj))
    for event, pattern in _SIMPLE_TRIGGERS:
        for m in pattern.finditer(text):
            out.append(Trigger(event, "", _sentence_with(text, m)))
    if re.search(r"\blandfall\b", text) and not any(t.event == "landfall" for t in out):
        out.append(Trigger("landfall", "", _clip(text)))
    return out


# ---------------------------------------------------------------------------
# Vocabulary: what a text produces
# ---------------------------------------------------------------------------

_NUM = r"(?:a|an|one|two|three|four|five|six|seven|x|\d+|that many|up to \w+)"
_TOKEN_CREATE = re.compile(r"\bcreates?\b[^.\n]*?\btokens?\b|\btoken cop(?:y|ies)\b")
_CREATURE_TOKEN = re.compile(
    r"\bcreates?\b[^.\n]*?\bcreature tokens?\b"
    r"|\bcreates?\b[^.\n]*?tokens? that(?:'s| are) (?:a )?cop(?:y|ies) of [^.\n]*?creature"
    r"|\bcreates?\b[^.\n]*?tokens? that(?:'s| are) (?:a )?cop(?:y|ies) of (?:it|~|this creature)\b"
    r"|\btoken cop(?:y|ies)\b")
_TOKEN_PT = re.compile(
    rf"\bcreates? (?:{_NUM} )?(?:tapped (?:and attacking )?)?(?P<pt>\d+/\d+|x/x)\b")
_POPULATE = re.compile(r"\bpopulate\b")
_SAC_TOKEN = re.compile(r"\b(treasure|food|clue|blood|map|junk|lotus|powerstone) tokens?\b")
_PRODUCES: dict[str, "re.Pattern[str]"] = {
    "life_gain": re.compile(
        r"\byou (?:may )?gain\b[^.\n]*?\blife\b|\blifelink\b"),
    "counters": re.compile(
        r"\b(?:put|puts|distribute|move)\b[^.\n]*?\+1/\+1 counters?|\bproliferate\b"),
    "draw": re.compile(rf"\bdraws? (?:{_NUM}|cards equal)\b[^.\n]*?\bcards?\b|\bdraw a card\b"),
    "sacrifice": re.compile(
        rf"\bsacrifice (?:{_NUM}|another) (?:other |untapped )?"
        rf"(?:[a-z]+ )?(?:creatures?|artifacts?|permanents?|tokens?|lands?|goblins?|[a-z]+s?)\b"
        rf"|\bsacrifice {_SELF_WORDS}"),
    "landfall": re.compile(
        r"\bsearch your library for [^.\n]*?\b(?:land|forest|plains|island|swamp|mountain)\b"
        r"[^.\n]*?\b(?:onto|on) the battlefield\b"
        r"|\bplay (?:an|two|three|\w+) additional lands?\b"
        r"|\bput (?:a|up to \w+|that|those) lands? cards?[^.\n]*?onto the battlefield\b"),
    "attack": re.compile(r"\badditional combat phase\b"),
}
_REANIMATE = re.compile(
    r"\b(?:return|put)\b[^.\n]*?\bcreature cards?\b[^.\n]*?\b(?:to|onto) the battlefield\b"
    r"|\bcreature cards?\b[^.\n]*?\bput (?:it|them|that card)\b[^.\n]*?\bonto the battlefield\b")
_SAC_OUTLET = re.compile(
    rf"\bsacrifice (?:{_NUM}|another) (?:other )?(?:[a-z]+ )?(?:creatures?|goblins?|permanents?)\b[^.\n]*?:")

# Payoffs: a card that rewards an event (beyond a plain "whenever").
_PAYOFF_EXTRA: dict[str, "re.Pattern[str]"] = {
    "life_gain": re.compile(
        r"\bif you(?:'ve)? gained [^.\n]*?life this turn\b"
        r"|\blife you(?:'ve)? gained this turn\b"
        r"|\blife more than your starting life total\b"
        r"|\b\d+ or more life\b"
        r"|\bpay \d\d+ life\b"),
    "token_created": re.compile(
        r"\bfor each (?:creature )?token you control\b"
        r"|\bcreated a token this turn\b"
        r"|\bnumber of (?:creature )?tokens you control\b"),
    "counters": re.compile(
        r"\bfor each \+1/\+1 counter\b|\bwith a \+1/\+1 counter on (?:it|them)\b"),
}

# Multipliers.
_MULTIPLIERS: dict[str, "re.Pattern[str]"] = {
    "token_created": re.compile(
        r"(?:twice|three times) that many of those tokens"
        r"|that many plus (?:one|two|\d+) [^.\n]*?tokens"
        r"|those tokens plus"),
    "life_gain": re.compile(
        r"if you would gain life, you gain (?:twice that much|that much life plus)"),
    "counters": re.compile(
        r"(?:twice|three times) that many of those counters"
        r"|that many plus (?:one|two|\d+) \+1/\+1 counters"
        r"|that many \+1/\+1 counters plus"),
}
_EXTRA_TRIGGER = re.compile(r"triggers an additional time")
_ENTER_EVENTS = ("creature_enters", "type_enters", "token_created", "landfall")

# Fuel.
_UNTAP = re.compile(
    r"\buntap all (?:permanents|creatures|nonland permanents) you control\b"
    r"|\buntap (?:another |up to \w+ )?target (?:creature|permanent|legendary)"
    r"|\buntap (?:a|an|two|three|\w+) tapped creatures? you control\b"
    r"|\buntap each (?:other )?creature you control\b"
    # 2026-12-31: "untap equipped creature" (Umbral Mantle), "untap
    # enchanted creature" (Freed from the Real), an untap the Equipment
    # gives its wearer ('Equipped creature has ... "Whenever a creature
    # dies, untap this creature."', Thornbite Staff), "untap all
    # creatures" (Awakening, Intruder Alarm).
    r"|\buntap (?:equipped|enchanted) creature\b"
    r"|\b(?:equipped|enchanted) creature has [^.\n]*\buntap this creature\b"
    r"|\buntap all creatures\b(?! (?:target|that|an|each) (?:player|opponent))")
_HASTE = re.compile(
    r"\b(?P<who>(?:other )?[a-z]+(?: creatures)?) you control (?:get [^.\n]*? and )?"
    r"(?:have|gain) haste\b"
    # Haste after other keywords: "Equipped creature has hexproof and
    # haste" (Swiftfoot Boots), "has haste and shroud" is the first form.
    r"|\b(?:equipped|enchanted) creature (?:gets [^.\n]*? and )?has "
    r"(?:[a-z ]+?(?:, | and ))*haste\b")
_COPY_COMMANDER = re.compile(
    r"token that's a copy of (?:equipped creature|enchanted creature|"
    r"(?:another |up to one )?target (?P<restr>[a-z ]*?)creature you control)")
_TARGET_OWN = re.compile(r"\btarget creature\b(?! (?:an opponent|you don't|that player))")
_HARMS_TARGET = re.compile(
    r"\b(?:destroy|exile|sacrifice|tap|fights?) target creature\b"
    r"|damage to target creature\b|target creature gets -"
    r"|target creature[^.\n]*?(?:its controller|its owner)")
_EACH_OTHER = re.compile(r"\beach other creature\b|\bto each creature\b")
_STAT_REF = re.compile(r"that creature's (power|toughness)")
_ACTIVATED = re.compile(r"^(?:[a-z ]+— )?(?P<cost>[^:\"\n]{1,120}?):\s")


def _token_sizes(text: str) -> list[str]:
    return list(dict.fromkeys(m.group("pt") for m in _TOKEN_PT.finditer(text)))


def _is_type(type_line: str, word: str) -> bool:
    return bool(re.search(rf"\b{re.escape(word)}\b", type_line.lower()))


def _is_permanent(type_line: str) -> bool:
    low = type_line.lower()
    return bool(low) and "instant" not in low and "sorcery" not in low


_ONE_SHOT = re.compile(rf"\bsacrifice {_SELF_WORDS}|\bexile {_SELF_WORDS}|^when {_SELF_WORDS} enters")


def _repeats(type_line: str, clause: str) -> bool:
    """Can the clause happen turn after turn? Only on a permanent, and
    not when the clause is the card's own enters trigger or costs the
    card itself."""
    return _is_permanent(type_line) and not _ONE_SHOT.search(clause)


def _haste_for(text: str, commander_type_line: str) -> Optional["re.Match[str]"]:
    """A static haste grant that reaches the commander: "creatures you
    control have haste", or a typed grant ("Goblins you control") when
    the commander has that type."""
    for m in _HASTE.finditer(text):
        who = (m.group("who") or "").replace("other ", "").replace(" creatures", "").strip()
        if not who or who in ("creatures", "creature", "permanents"):
            return m
        if _is_type(commander_type_line, who.rstrip("s")) or _is_type(commander_type_line, who):
            return m
    return None


# ---------------------------------------------------------------------------
# Commander
# ---------------------------------------------------------------------------

def _own_subtypes(type_line: str) -> list[str]:
    for sep in ("—", "--"):
        if sep in type_line:
            return [t for t in type_line.split(sep, 1)[1].split() if t.isalpha()]
    return []


def _named_types(card: dict, text: str) -> list[str]:
    """Creature types the commander's text names: its own subtypes when
    its text refers to them ("the number of Goblins you control"), and
    any type its triggers are restricted to."""
    out: list[str] = []
    for subtype in _own_subtypes(front_type_line(card)):
        # Not "non-Human" (Kinnan, Bonder Prodigy): that names every
        # type BUT this one.
        if re.search(rf"(?<!non-)\b{re.escape(subtype.lower())}s?\b", text):
            out.append(subtype)
    return out


def read_commander(card: Optional[dict], name: str = "") -> CommanderReading:
    """The commander's text as triggers / products / needs / types.

    ``card`` is the commander's oracle dict (``None`` when it could not
    be looked up: the reading is then empty and ``resolved`` is False).
    """
    if not card:
        return CommanderReading(name=name, resolved=False)
    text = normalise(card)
    display = front_name(card) or name
    triggers = read_triggers(text)
    produces: list[str] = []
    needs: list[str] = []
    reads: list[str] = []
    seen_lines: set[str] = set()

    def mark(clause: str) -> None:
        seen_lines.add(clause)

    for trig in triggers:
        label = EVENT_LABELS.get(trig.event, trig.event)
        qual = f" ({trig.qualifier})" if trig.qualifier and trig.qualifier != "self" else ""
        reads.append(f"triggers on {label}{qual}: \"{trig.clause}\"")
        mark(trig.clause)
    for event, pattern in _PRODUCES.items():
        m = pattern.search(text)
        if m and event not in ("landfall", "sacrifice", "attack"):
            produces.append(event)
            mark(_sentence_with(text, m))
    m = _TOKEN_CREATE.search(text) or _POPULATE.search(text)
    if m:
        produces.append("token_created")
        if _CREATURE_TOKEN.search(text) or _POPULATE.search(text):
            produces.append("creature_enters")
        mark(_sentence_with(text, m))
    m = _POPULATE.search(text)
    if m:
        needs.append("creature_token")
        reads.append(f"populates, so it needs a creature token to copy: "
                     f"\"{_sentence_with(text, m)}\"")
    if re.search(r"\bproliferate\b", text):
        needs.append("counters")
        reads.append("proliferates, so it needs permanents that already have counters")
    for line in _lines(text):
        m = _ACTIVATED.match(line)
        if not m:
            continue
        cost = m.group("cost")
        if "{t}" in cost:
            needs.append("untap")
            reads.append(f"has a tap ability, so an untap or haste gives it more uses: "
                         f"\"{_clip(line)}\"")
            mark(_clip(line))
        if "sacrifice" in cost and not re.search(rf"sacrifice {_SELF_WORDS}", cost):
            needs.append("fodder")
            reads.append(f"sacrifices as a cost, so it needs fodder: \"{_clip(line)}\"")
            mark(_clip(line))
    m = re.search(r"\bsacrifice (?:another|a|an) (?:other )?(?:creature|permanent|artifact)\b", text)
    if m and "fodder" not in needs:
        needs.append("fodder")
        reads.append(f"makes you sacrifice, so it needs fodder: \"{_sentence_with(text, m)}\"")
        mark(_sentence_with(text, m))
    types = _named_types(card, text)
    for trig in triggers:
        if trig.event == "type_enters":
            types += [w.capitalize() for w in trig.qualifier.split(" or ")]
        if trig.event == "spell_cast":
            types += [w.capitalize() for w in _subject_types(trig.qualifier)
                      if w not in ("noncreature", "historic", "legendary", "multicolored",
                                   "colorless", "kicked")]
    types = list(dict.fromkeys(types))
    if types:
        reads.append("names the type" + ("s " if len(types) > 1 else " ") + ", ".join(types))
    stat = _STAT_REF.search(text)
    produced = tuple(dict.fromkeys(produces))
    if produced:
        reads.append("its abilities produce: " + ", ".join(
            EVENT_LABELS.get(e, e) for e in produced))
    unread = []
    for line in _lines(text):
        clipped = _clip(line)
        if clipped in seen_lines:
            continue
        if re.fullmatch(r"[a-z ,{}\d/—-]+", line) and ":" not in line and len(line) < 60 \
                and not line.startswith(("when", "at the", "if ")):
            continue  # a keyword line ("flying, vigilance, menace")
        if types and any(re.search(rf"\b{t.lower()}s?\b", line) for t in types):
            continue
        unread.append(clipped)
    return CommanderReading(
        name=display,
        type_line=front_type_line(card),
        triggers=tuple(triggers),
        produces=produced,
        needs=tuple(dict.fromkeys(needs)),
        types=tuple(types),
        scales_with=stat.group(1) if stat else "",
        reads=tuple(dict.fromkeys(reads)),
        unread=tuple(unread),
    )


# ---------------------------------------------------------------------------
# One card against the commander
# ---------------------------------------------------------------------------

def _stat(card: dict, which: str) -> str:
    value = card.get(which)
    return str(value) if value not in (None, "") else ""


def _passes_qualifier(card: dict, qualifier: str) -> bool:
    """Does this CARD (as a creature entering) satisfy a trigger
    qualifier such as "power 3 or greater"? Unknown stats pass."""
    m = re.search(r"(power|toughness|mana value) (\d+) or (greater|less)", qualifier)
    if not m:
        return True
    raw = card.get("cmc") if m.group(1) == "mana value" else card.get(m.group(1))
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return True
    bound = float(m.group(2))
    return value >= bound if m.group(3) == "greater" else value <= bound


def _matches_spell(type_line: str, what: str) -> bool:
    """Is a card with ``type_line`` a spell of kind ``what`` ("instant or
    sorcery", "noncreature", "vampire", "" for any)?"""
    low = type_line.lower()
    if "land" in low.split("—")[0] and "creature" not in low:
        return False
    words = [w for w in re.findall(r"[a-z]+", what) if w not in ("or", "and", "a", "an")]
    if not words:
        return True
    for word in words:
        if word == "noncreature":
            if "creature" not in low:
                return True
        elif word == "historic":
            if "legendary" in low or "artifact" in low or "saga" in low:
                return True
        elif _is_type(low, word):
            return True
    return False


def _enabler_relations(card: dict, text: str, type_line: str,
                       cmd: CommanderReading) -> list[Relation]:
    out: list[Relation] = []
    low_type = type_line.lower()
    permanent = _is_permanent(type_line)
    creature_tokens = _CREATURE_TOKEN.search(text)
    sizes = _token_sizes(text)
    for trig in cmd.triggers:
        ev = trig.event
        if ev == "creature_enters":
            if "creature" in low_type and trig.qualifier != "token" \
                    and _passes_qualifier(card, trig.qualifier):
                stat = _stat(card, cmd.scales_with) if cmd.scales_with else ""
                note = "enters as a creature"
                if stat:
                    note += f" ({cmd.scales_with} {stat})"
                out.append(Relation("enabler", ev, note, body_only=True))
            if creature_tokens and "nontoken" not in trig.qualifier:
                size = f" ({', '.join(sizes)})" if sizes else ""
                out.append(Relation(
                    "enabler", ev, f"makes creature tokens{size} that enter",
                    _sentence_with(text, creature_tokens),
                    repeatable=_repeats(type_line, _sentence_with(text, creature_tokens))))
            m = _POPULATE.search(text)
            if m and "nontoken" not in trig.qualifier and not creature_tokens:
                out.append(Relation("enabler", ev, "populates: a creature token enters",
                                    _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
            m = _REANIMATE.search(text)
            if m:
                out.append(Relation("enabler", ev, "puts a creature card onto the battlefield",
                                    _sentence_with(text, m), repeatable=False))
        elif ev == "type_enters":
            kinds = trig.qualifier.split(" or ")
            if any(_is_type(low_type, k) for k in kinds) and _is_permanent(type_line):
                out.append(Relation("enabler", ev, f"enters as a {trig.qualifier}",
                                    body_only=True))
            for k in kinds:
                m = re.search(rf"\bcreates?\b[^.\n]*?\b{re.escape(k)}\b[^.\n]*?tokens?", text)
                if m:
                    out.append(Relation("enabler", ev, f"makes {k.capitalize()} tokens",
                                        _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
        elif ev == "token_created":
            m = _TOKEN_CREATE.search(text) or _POPULATE.search(text)
            if m:
                out.append(Relation("enabler", ev, "creates tokens",
                                    _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
        elif ev == "landfall":
            m = _PRODUCES["landfall"].search(text)
            if m:
                out.append(Relation("enabler", ev, "puts extra lands onto the battlefield",
                                    _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
            elif "land" in low_type.split("—")[0]:
                out.append(Relation("enabler", ev, "is a land drop", body_only=True))
        elif ev == "spell_cast":
            if _matches_spell(type_line, trig.qualifier):
                kind = trig.qualifier or "any"
                out.append(Relation("enabler", ev, f"is a spell the trigger counts ({kind})",
                                    body_only=True))
        elif ev == "self_target_spell":
            if ("instant" in low_type or "sorcery" in low_type) \
                    and len(re.findall(r"\btarget\b", text)) == 1 \
                    and _TARGET_OWN.search(text):
                m = _TARGET_OWN.search(text)
                if _EACH_OTHER.search(text):
                    out.append(Relation(
                        "trap", ev,
                        "copied for each of your creatures, and each copy hits the others",
                        _sentence_with(text, m)))
                elif not _HARMS_TARGET.search(text):
                    out.append(Relation(
                        "enabler", ev,
                        "one-target spell that can target the commander: copied for "
                        "each other creature you control",
                        _sentence_with(text, m)))
        elif ev == "attack":
            m = _PRODUCES["attack"].search(text)
            if m:
                out.append(Relation("enabler", ev, "gives an extra combat",
                                    _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
        elif ev in ("sacrifice", "creature_dies"):
            m = _SAC_OUTLET.search(text) if ev == "creature_dies" else _PRODUCES["sacrifice"].search(text)
            if m:
                out.append(Relation("enabler", ev, "sacrifices on demand",
                                    _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
            m = _SAC_TOKEN.search(text) if ev == "sacrifice" else None
            if m:
                out.append(Relation("enabler", ev,
                                    f"makes {m.group(1).capitalize()} tokens to sacrifice",
                                    _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
        elif ev in _PRODUCES:
            m = _PRODUCES[ev].search(text)
            if m:
                out.append(Relation("enabler", ev,
                                    f"causes {EVENT_LABELS.get(ev, ev)}",
                                    _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
    return out


def _multiplier_relations(text: str, cmd: CommanderReading) -> list[Relation]:
    out: list[Relation] = []
    for event, pattern in _MULTIPLIERS.items():
        m = pattern.search(text)
        if m and event in cmd.produces:
            what = {"token_created": "the tokens", "life_gain": "the life",
                    "counters": "the counters"}[event]
            out.append(Relation("multiplier", event,
                                f"multiplies {what} the commander makes",
                                _sentence_with(text, m), repeatable=True))
    m = _EXTRA_TRIGGER.search(text)
    if m and cmd.triggers:
        clause = _sentence_with(text, m)
        events = set(cmd.trigger_events())
        applies = True
        if re.search(r"entering[^.\n]*?causes", clause):
            applies = bool(events & set(_ENTER_EVENTS))
            if applies and "artifact or creature" in clause:
                applies = bool(events & {"creature_enters", "type_enters"})
        elif re.search(r"dying[^.\n]*?causes", clause):
            applies = "creature_dies" in events
        elif re.search(r"attacking[^.\n]*?causes", clause):
            applies = "attack" in events
        if applies:
            out.append(Relation("multiplier", "trigger",
                                "makes the commander's triggered ability trigger again",
                                clause, repeatable=True))
    return out


def _fuel_relations(text: str, type_line: str, cmd: CommanderReading) -> list[Relation]:
    out: list[Relation] = []
    permanent = _is_permanent(type_line)
    if "creature_token" in cmd.needs:
        m = _CREATURE_TOKEN.search(text)
        if m and not (_POPULATE.search(text) and not _TOKEN_PT.search(text)):
            sizes = _token_sizes(text)
            size = f" ({', '.join(sizes)})" if sizes else ""
            out.append(Relation("fuel", "creature_token",
                                f"makes a creature token{size} for populate to copy",
                                _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
    if "untap" in cmd.needs:
        m = _UNTAP.search(text)
        if m:
            out.append(Relation("fuel", "untap", "untaps the commander for another activation",
                                _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
        m = _haste_for(text, cmd.type_line) if permanent else None
        if m:
            out.append(Relation("fuel", "untap",
                                "gives haste, so the tap ability works the turn it arrives",
                                _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
    elif any(t.event == "attack" for t in cmd.triggers):
        m = _haste_for(text, cmd.type_line) if permanent else None
        if m:
            out.append(Relation("fuel", "attack", "gives haste, so the attack trigger comes a turn sooner",
                                _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
    if "fodder" in cmd.needs:
        m = _CREATURE_TOKEN.search(text) or _SAC_TOKEN.search(text)
        if m:
            out.append(Relation("fuel", "fodder", "makes tokens to sacrifice",
                                _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
    if "counters" in cmd.needs:
        m = _PRODUCES["counters"].search(text)
        if m and not re.search(r"\bproliferate\b", m.group(0)) \
                and not _MULTIPLIERS["counters"].search(text):
            out.append(Relation("fuel", "counters", "puts counters down for proliferate to grow",
                                _sentence_with(text, m),
                                    repeatable=_repeats(type_line, _sentence_with(text, m))))
        elif "planeswalker" in type_line.lower():
            out.append(Relation("fuel", "counters", "a planeswalker: loyalty counters to proliferate",
                                body_only=True))
    return out


def _payoff_relations(text: str, cmd: CommanderReading) -> list[Relation]:
    out: list[Relation] = []
    produced = set(cmd.produces)
    seen: set[tuple[str, str]] = set()
    shared = set(cmd.trigger_events())
    for trig in read_triggers(text):
        if (trig.event, trig.clause) in seen:
            continue
        label = EVENT_LABELS.get(trig.event, trig.event)
        if trig.event in shared and trig.event not in ("spell_cast", "self_target_spell"):
            seen.add((trig.event, trig.clause))
            out.append(Relation("payoff", trig.event,
                                f"triggers on the same event as the commander ({label})",
                                trig.clause, repeatable=True))
        elif trig.event in produced:
            if trig.event == "creature_enters" and "nontoken" in trig.qualifier \
                    and "creature_token" in cmd.needs:
                continue  # the commander only makes tokens; a nontoken trigger never sees them
            seen.add((trig.event, trig.clause))
            out.append(Relation("payoff", trig.event,
                                f"triggers on {label}, which the commander produces",
                                trig.clause, repeatable=True))
    for event, pattern in _PAYOFF_EXTRA.items():
        m = pattern.search(text)
        if m and event in produced:
            clause = _sentence_with(text, m)
            if (event, clause) not in seen:
                seen.add((event, clause))
                out.append(Relation("payoff", event,
                                    f"rewards {EVENT_LABELS.get(event, event)}, "
                                    f"which the commander produces",
                                    clause, repeatable=True))
    return out


def _copy_relations(text: str, cmd: CommanderReading) -> list[Relation]:
    m = _COPY_COMMANDER.search(text)
    if not m or not (cmd.triggers or cmd.needs or cmd.produces):
        return []
    if "nonlegendary" in (m.group("restr") or ""):
        return []
    return [Relation("copy", "commander", "can make token copies of the commander",
                     _sentence_with(text, m), repeatable=True)]


def _type_relations(text: str, type_line: str, cmd: CommanderReading) -> list[Relation]:
    out: list[Relation] = []
    for wanted in cmd.types:
        low = wanted.lower()
        m = re.search(rf"(?<!non-)\b{re.escape(low)}s?\b", text)
        if m:
            out.append(Relation("type", wanted, f"cares about {wanted}s",
                                _sentence_with(text, m), repeatable=True))
        elif _is_type(type_line, low):
            out.append(Relation("type", wanted, f"is a {wanted}", body_only=True))
        m = re.search(r"\bchoose a creature type\b", text)
        if m and not any(r.kind == "type" and not r.body_only for r in out):
            out.append(Relation("type", wanted, f"can name {wanted}",
                                _sentence_with(text, m), repeatable=True))
    return out


def _tier(relations: Iterable[Relation]) -> str:
    rels = list(relations)
    if any(r.kind == "trap" for r in rels):
        return "trap"
    if not rels:
        return "none"
    for r in rels:
        if r.kind in ("multiplier", "copy"):
            return "engine"
        if r.kind == "fuel" and r.about in ("untap", "attack") and not r.body_only:
            return "engine"
    if any(r.kind in ("enabler", "fuel") and r.repeatable and not r.body_only for r in rels):
        return "feeder"
    if all(r.body_only for r in rels):
        return "body"
    return "synergy"


def read_card(card: Optional[dict], commander: CommanderReading, name: str = "") -> CardReading:
    """Read one card against one commander reading."""
    display = (front_name(card) if card else "") or name
    if not card:
        return CardReading(display, "unknown", resolved=False)
    if not commander.understood:
        return CardReading(display, "unknown")
    text = normalise(card)
    type_line = front_type_line(card)
    relations: list[Relation] = []
    relations += _enabler_relations(card, text, type_line, commander)
    relations += _multiplier_relations(text, commander)
    relations += _fuel_relations(text, type_line, commander)
    relations += _payoff_relations(text, commander)
    relations += _copy_relations(text, commander)
    relations += _type_relations(text, type_line, commander)
    unique: list[Relation] = []
    seen: set[tuple] = set()
    for rel in relations:
        key = (rel.kind, rel.about, rel.note)
        if key not in seen:
            seen.add(key)
            unique.append(rel)
    return CardReading(display, _tier(unique), tuple(unique))


def _merge(readings: list[CardReading]) -> CardReading:
    """One card's readings against several commanders (partners), merged."""
    if len(readings) == 1:
        return readings[0]
    rels: list[Relation] = []
    for r in readings:
        rels += [x for x in r.relations if x not in rels]
    if all(r.tier == "unknown" for r in readings):
        return CardReading(readings[0].name, "unknown", resolved=readings[0].resolved)
    return CardReading(readings[0].name, _tier(rels), tuple(rels))


# ---------------------------------------------------------------------------
# A whole deck
# ---------------------------------------------------------------------------

def _default_lookup(name: str) -> Optional[dict]:
    from .deck_health import _lookup_card_safe
    return _lookup_card_safe(name)


def cache_only_lookup(name: str) -> Optional[dict]:
    """The on-disk oracle snapshots only; never the network."""
    try:
        from .scryfall_client import lookup_card
        return lookup_card(name, cache_only=True)
    except Exception:  # noqa: BLE001 - a broken cache must not break a read
        return None


def read_deck(deck_text: str, *, lookup: Optional[Lookup] = None,
              commander: Optional[str] = None) -> Optional[DeckReading]:
    """Read every card of ``deck_text`` against its commander(s).

    Returns ``None`` when the deck has no commander to read against.
    Cards that cannot be looked up are kept, tiered ``unknown``, and
    counted in ``lookup_failures``; basic lands are skipped (they have
    no text to read).
    """
    from .staples import is_basic_land
    fn = lookup or _default_lookup
    cache: dict[str, Optional[dict]] = {}

    def get(card_name: str) -> Optional[dict]:
        key = card_name.strip().lower()
        if key not in cache:
            try:
                cache[key] = fn(card_name)
            except Exception:  # noqa: BLE001
                cache[key] = None
        return cache[key]

    names = [commander] if commander else dck_utils.section_card_names(deck_text, "Commander")
    names = [n for n in names if n]
    if not names:
        return None
    reading = DeckReading(commanders=[read_commander(get(n), n) for n in names])
    commander_keys = {n.strip().lower() for n in names}
    seen: set[str] = set()
    for _qty, card_name in dck_utils.iter_main_cards(deck_text):
        key = card_name.strip().lower()
        if key in seen or key in commander_keys or is_basic_land(card_name):
            continue
        seen.add(key)
        card = get(card_name)
        if card is None:
            reading.lookup_failures += 1
        reading.cards.append(_merge(
            [read_card(card, cmd, card_name) for cmd in reading.commanders]))
    return reading


def read_names(commander: str, card_names: Iterable[str], *,
               lookup: Optional[Lookup] = None) -> Optional[DeckReading]:
    """``read_deck`` for callers that hold names rather than deck text
    (the advisor has a commander name and a set of card names)."""
    if not commander:
        return None
    body = "\n".join(f"1 {n}" for n in sorted(set(card_names)))
    return read_deck(f"[Commander]\n1 {commander}\n[Main]\n{body}\n", lookup=lookup)


def shielded_names(reading: Optional[DeckReading]) -> frozenset[str]:
    """Lowercased names an opted-in advisor must not offer as cuts:
    engine pieces and feeders. The owner's rules: "never cut an engine
    piece" and "a niche card that triggers the commander or fuels the
    theme beats generic goodstuff". Empty when nothing was understood."""
    if reading is None or not reading.understood:
        return frozenset()
    return frozenset(c.name.strip().lower()
                     for c in reading.cards if c.tier in ("engine", "feeder"))


def engine_piece_names(reading: Optional[DeckReading]) -> list[str]:
    """Names the reading tiers ``engine`` — the code's answer to the
    owner's ``engine_pieces`` guard. Empty when the commander was not
    understood (nothing is claimed)."""
    if reading is None or not reading.understood:
        return []
    return [c.name for c in reading.by_tier("engine")]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def ledger_text(card: Optional[CardReading]) -> str:
    """One cell for the swap ledger's ``oracle_vs_commander`` column."""
    if card is None or card.tier == "unknown":
        return ""
    if not card.relations:
        return "no interaction read"
    parts = []
    for rel in card.relations:
        parts.append(f"{rel.kind}: {rel.note}")
    return f"{card.tier} - " + "; ".join(dict.fromkeys(parts))


def _card_line(card: CardReading, width: int) -> list[str]:
    """A card's relations, one per line, then each distinct clause of
    the card that produced them (quoted once)."""
    lines = []
    quotes: list[str] = []
    first = True
    textual = any(not r.body_only for r in card.relations)
    for rel in card.relations:
        if rel.body_only and textual:
            continue
        head = card.name.ljust(width) if first else " " * width
        lines.append(f"  {head}  {rel.kind}: {rel.note}")
        if rel.evidence and rel.evidence not in quotes:
            quotes.append(rel.evidence)
        first = False
    lines += [f"  {' ' * width}      \"{q}\"" for q in quotes]
    return lines


def format_report(reading: Optional[DeckReading], *, verbose: bool = True) -> str:
    if reading is None:
        return "commander-reading: the deck has no [Commander] section to read against."
    out: list[str] = []
    for cmd in reading.commanders:
        out.append(f"Commander reading - {cmd.name}")
        if not cmd.resolved:
            out.append("  oracle text not available for the commander; nothing was read.")
            continue
        for sentence in cmd.reads:
            out.append(f"  reads: {sentence}")
        for line in cmd.unread:
            out.append(f"  NOT read (no pattern for it): \"{line}\"")
        if not cmd.understood:
            out.append("  Nothing in this commander's text matched the vocabulary. "
                       "Cards are not tiered against it.")
    if not reading.understood:
        return "\n".join(out)
    width = max((len(c.name) for c in reading.cards), default=10)
    width = min(width, 34)
    sections = (
        ("trap", "Traps - work against the commander's own mechanic"),
        ("engine", "Engine pieces - multiply the commander, copy it, or untap it"),
        ("feeder", "Feeders - permanents that keep enabling or fuelling the commander"),
        ("synergy", "Synergy - other interaction with the commander's text"),
    )
    for tier, title in sections:
        cards = reading.by_tier(tier)
        if not cards and tier == "trap":
            continue
        out += ["", f"{title} ({len(cards)})"]
        for card in cards:
            out += _card_line(card, width) if verbose else [f"  {card.name}"]
    body = reading.by_tier("body")
    out += ["", f"Body only - counts for the commander by its type line, not its text ({len(body)})"]
    if body:
        out.append("  " + ", ".join(c.name for c in body))
    none = reading.by_tier("none")
    out += ["", f"No interaction read ({len(none)}) - generic cards; not a weakness by itself"]
    if none:
        out.append("  " + ", ".join(c.name for c in none))
    unknown = reading.by_tier("unknown")
    if unknown:
        out += ["", f"Not read - no oracle text available ({len(unknown)})",
                "  " + ", ".join(c.name for c in unknown)]
    return "\n".join(out)


def advisor_payload(reading: Optional[DeckReading]) -> Optional[dict]:
    """Compact form for an LLM prompt: what the commander does, and the
    non-trivial cards by tier with one line each. ``None`` when there is
    nothing honest to say (no commander, or text not understood)."""
    if reading is None or not reading.understood:
        return None

    def rows(tier: str) -> list[dict]:
        return [{"card": c.name, "why": ledger_text(c).split(" - ", 1)[-1]}
                for c in reading.by_tier(tier)]

    return {
        "note": ("Computed from oracle text with a fixed pattern vocabulary. "
                 "'none' means no interaction was READ, not that the card is weak."),
        "commander": [{"name": c.name, "reads": list(c.reads), "not_read": list(c.unread)}
                      for c in reading.commanders],
        "engine_pieces": rows("engine"),
        "feeders": rows("feeder"),
        "traps": rows("trap"),
        "synergy": rows("synergy"),
        "body_only": [c.name for c in reading.by_tier("body")],
        "no_interaction_read": [c.name for c in reading.by_tier("none")],
    }


def prompt_block(cards: Iterable[CardReading], commanders: Iterable[CommanderReading]) -> str:
    """Plain-text block for the deck judge: what the commander's text
    does, then one line per given card."""
    lines = []
    for cmd in commanders:
        for sentence in cmd.reads:
            lines.append(f"  {cmd.name}: {sentence}")
    for card in cards:
        cell = ledger_text(card) or "not read (no oracle text)"
        lines.append(f"  - {card.name}: {cell}")
    return "\n".join(lines) if lines else "  (nothing read)"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_lookup(oracle_files: Optional[list[Path]], *, cache_only: bool) -> Lookup:
    """The CLI's lookup: any ``--oracle-json`` files first, then the
    local snapshots (and the network unless ``cache_only``)."""
    from .oracle_file import chain, lookup_from_files
    files = lookup_from_files(oracle_files) if oracle_files else None
    return chain(files, cache_only_lookup if cache_only else _default_lookup)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="commander-reading",
        description="Read what the commander's oracle text does and how each card in "
                    "the 99 interacts with it (engine pieces, synergy, traps). Offline; "
                    "pattern-based, and it says what it could not read.")
    ap.add_argument("deck", type=Path, help="a Forge .dck file")
    ap.add_argument("--card", action="append", default=[], metavar="NAME",
                    help="also read this card against the commander (e.g. a candidate "
                         "add that is not in the deck); repeatable")
    ap.add_argument("--oracle-json", action="append", type=Path, default=[], metavar="FILE",
                    help="an oracle capture file to read card text from (repeatable); "
                         "used before the local snapshots")
    ap.add_argument("--cache-only", action="store_true",
                    help="never use the network; cards not snapshotted are listed as not read")
    ap.add_argument("--names-only", action="store_true", help="list card names without the clauses")
    ap.add_argument("--json", action="store_true", help="print the reading as JSON")
    args = ap.parse_args(argv)
    try:
        deck_text = dck_utils.read_deck_text(args.deck)
        lookup = build_lookup(args.oracle_json, cache_only=args.cache_only)
    except (OSError, ValueError) as exc:
        print(f"commander-reading: {exc}", file=sys.stderr)
        return 2
    reading = read_deck(deck_text, lookup=lookup)
    if reading is None:
        print("commander-reading: the deck has no [Commander] section.", file=sys.stderr)
        return 1
    extra = [_merge([read_card(lookup(n), cmd, n) for cmd in reading.commanders])
             for n in args.card]
    if args.json:
        doc = reading.to_dict()
        if extra:
            doc["extra_cards"] = [asdict(c) for c in extra]
        print(json.dumps(doc, indent=2, ensure_ascii=False))
        return 0
    print(format_report(reading, verbose=not args.names_only))
    if extra:
        print("\nAsked about (--card)")
        for card in extra:
            print(f"  {card.name}: {ledger_text(card) or 'not read (no oracle text)'}")
    return 0 if reading.understood else 1


if __name__ == "__main__":
    raise SystemExit(main())
