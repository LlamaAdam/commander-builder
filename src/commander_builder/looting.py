"""Looting: a draw that comes with a discard and gains no card.

WHY THIS MODULE (2026-12-26). The owner decided that looting does not
count as card draw: only a card that nets at least one extra card counts
toward his draw floor (10) and target (12). Faithless Looting ("Draw two
cards, then discard two cards") is two cards in, two cards out and the
spell itself gone, so it leaves the hand one card SMALLER.

The reading was written for the build-shape report (``build_shape``,
report only, earlier the same day). It moved here so that ONE definition
serves both: ``staples.classify_role`` and
``swap_process_guards.role_tags`` leave a looting card out of the draw
tag, and the report line says how many cards were left out, so the count
and the report cannot disagree.

WHAT IS READ. Oracle text only, reminder text removed. Two shapes, both
described on :func:`filtering_draw`. Added with the move: a discard said
of the player who draws ("Target player draws two cards, then discards
two cards": Dack Fayden, Prismari Command; "Each player draws three
cards, then discards three cards at random": Burning Inquiry). The first
cut read only "discard", your own.

WHAT IS NOT LOOTING (conservative on purpose; each stays draw):

* a put-back (Brainstorm: the cards go to the library, not the graveyard);
* a discard "unless ..." (Thirst for Knowledge) and an "or discard" cost;
* a draw of a number this cannot read (X, "cards equal to"), and "draw
  that many cards plus one" (Chandra, Flamecaller); the one exception
  is "..., then discard a card for each card drawn this way" (Ancient
  Excavation), which is looting whatever the number;
* a discard you may decline after the draw ("Draw two cards. Then you may
  discard two cards", Ill-Timed Explosion);
* a wheel ("Each player discards their hand, then draws seven cards"):
  the hand is replaced, usually by a bigger one;
* another player's discard on a card whose draw is yours ("each opponent
  discards a card", "that player discards a card").

Core-layer module: imports only ``card_text`` from this package, no web
imports.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Optional

_REMINDER = re.compile(r"\([^)]*\)")
_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_COUNT = r"(?P<n>an?|one|two|three|four|five|six|seven|eight|nine|ten|\d+)"
#: "draw a card", "draw two cards", "draw an additional card", "Target
#: player draws two cards" and "Each player draws a card". Only cards the
#: draw patterns already match are read here, so a "draws" is the matched
#: draw or adds to the cards drawn, which can only make a card less
#: likely to read as looting. Not "draw cards equal to" (no number).
_DRAW = re.compile(rf"\bdraws? {_COUNT} (?:additional )?cards?\b")
_DRAW_ANY = re.compile(r"\bdraws? (?!step)")
#: "draw that many cards" after "discard any number of cards" / a hand.
#: Not "draw that many cards plus one" (Chandra, Flamecaller): one gained.
_DRAW_THAT_MANY = re.compile(r"\bdraw that many cards?\b(?! plus)")
#: Your own discard of a counted number of cards from hand. "discards"
#: (another player), "they discard", "each discard" and "or discard" (a
#: choice of cost) are not read as yours; "discard this card" (cycling,
#: channel) is not a card out of hand in exchange for a draw.
_DISCARD = re.compile(
    rf"(?<!they )(?<!each )(?<!or )\bdiscard {_COUNT} (?:\w+ )?cards?\b(?! unless)(?! or )")
#: The drawer's discard in the third person: "... draws two cards, then
#: discards two cards". Tied to "draws ..., then discards" inside one
#: sentence, so the player who discards is the player who drew. A bare
#: "that player discards a card" or "each opponent discards a card" is
#: somebody else's card and is not read.
_DISCARD_THIRD = re.compile(
    rf"\bdraws? [^.\n]*?,? then discards {_COUNT} (?:\w+ )?cards?\b(?! unless)")
_DISCARD_MANY = re.compile(
    r"(?<!they )(?<!each )(?<!or )\bdiscard (?:any number of cards|your hand|"
    r"all the cards in your hand|up to \w+ cards?)")
#: "Draw cards equal to ..., then discard a card for each card drawn this
#: way" (Ancient Excavation): as many out as in, whatever the number.
_DISCARD_EACH_DRAWN = re.compile(
    r"\bdraws? [^.\n]*?,? then discards? a card for each card drawn this way")
_IF_YOU_DO_DRAW = re.compile(r"\bif you do, (?:then )?(?:you )?draw\b")
_DISCARD_UNLESS = re.compile(r"\bdiscards? [^.\n]*? unless\b")
#: "Whenever you draw a card, ..." is a condition, not a draw.
_DRAW_CONDITION = re.compile(
    r"\b(?:whenever|when|if|as long as) (?:you|a player|an opponent|one or more players)"
    r"(?: would)? draws?[^,.\n]*[,.]")


def _number(word: str) -> int:
    return _NUM[word] if word in _NUM else int(word)


def _discards(text: str) -> int:
    """Cards the drawer discards in ``text`` (one ability, or a whole
    spell), first and third person."""
    if _DISCARD_UNLESS.search(text):
        return 0
    total = sum(_number(m.group("n")) for m in _DISCARD_THIRD.finditer(text))
    for m in _DISCARD.finditer(text):
        # A discard you MAY make counts only when the draw depends on it
        # ("you may discard a card. If you do, draw a card"). "Draw two
        # cards. Then you may discard two cards" (Ill-Timed Explosion)
        # keeps the cards if you like.
        if text[:m.start()].endswith("may ") and not _IF_YOU_DO_DRAW.search(text[m.end():]):
            continue
        total += _number(m.group("n"))
    return total


def _read_line(line: str) -> Optional[tuple[int, int, bool]]:
    """``(drawn, discarded, that_many)`` for one ability, or None when it
    draws nothing. ``drawn`` is -1 when it draws a number this cannot
    read (X, "cards equal to")."""
    line = _DRAW_CONDITION.sub(" ", line)
    if not _DRAW_ANY.search(line):
        return None
    draws = [_number(m.group("n")) for m in _DRAW.finditer(line)]
    that_many = bool(_DRAW_THAT_MANY.search(line))
    counted = len(draws) + (1 if that_many else 0)
    # "draw step" is not a draw (Anvil of Bogardan: "At the beginning of
    # each player's draw step, that player draws an additional card,
    # then discards a card").
    unreadable = len(_DRAW_ANY.findall(line)) > counted
    discarded = _discards(line)
    many = bool(_DISCARD_MANY.search(line))
    if that_many and many and not draws and not unreadable:
        return 0, 0, True            # discard N, draw N
    if unreadable or that_many or many:
        return -1, discarded, False
    return sum(draws), discarded, False


def filtering_draw(card: Optional[dict]) -> Optional[str]:
    """Why this card's draw gains no card, or None.

    Reads the oracle text only (reminder text removed). Two shapes:

    * an instant or sorcery: every card it draws, minus every card it
      makes the drawer discard, minus the spell itself, is zero or less,
      and it does make the drawer discard (Faithless Looting 2 - 2 - 1;
      Cathartic Reunion 3 - 2 - 1; Thrill of Possibility 2 - 1 - 1;
      Burning Inquiry 3 - 3 - 1). A plain cantrip has no discard and is
      not looting;
    * a permanent: EVERY ability that draws also discards at least as
      many ("{T}: Draw a card, then discard a card"; "you may discard a
      card. If you do, draw a card"; "+1: Target player draws two cards,
      then discards two cards"). One ability that draws without a
      discard makes the card real draw.

    Conservative on purpose: see the module docstring for what is never
    read as looting.
    """
    if not card:
        return None
    from .card_text import text_and_types   # all faces (no import cycle)
    return looting_reason(*text_and_types(card))


@lru_cache(maxsize=8192)
def looting_reason(oracle_text: str, type_line: str = "") -> Optional[str]:
    """:func:`filtering_draw` on bare text (what ``staples`` has)."""
    text = _REMINDER.sub(" ", (oracle_text or "").lower())
    front = (type_line or "").split("//")[0].lower()
    if _DISCARD_EACH_DRAWN.search(text) and len(_DRAW_ANY.findall(text)) == 1:
        return "discards a card for each card it draws"
    lines = [r for r in (_read_line(l) for l in text.split("\n")) if r]
    if not lines:
        return None
    if any(drawn < 0 for drawn, _d, _t in lines):
        return None
    if "instant" in front or "sorcery" in front:
        if any(t for _a, _b, t in lines):
            return "discards cards and draws that many"
        drawn = sum(a for a, _b, _t in lines)
        # Discards on a line that draws nothing (an additional cost) count.
        discarded = _discards(text)
        if discarded and drawn - discarded - 1 <= 0:
            return (f"draws {drawn}, discards {discarded}, and the spell "
                    f"itself is a card")
        return None
    if all(t or (b and a <= b) for a, b, t in lines):
        return "every draw comes with a discard of as many cards"
    return None


def is_looting(oracle_text: str, type_line: str = "") -> bool:
    return looting_reason(oracle_text, type_line) is not None
