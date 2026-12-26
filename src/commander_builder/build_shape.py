"""Build shape: four report-only lines per deck for the bracket audit.

WHY THIS MODULE (2026-12-26). The owner looked at a published deckbuilding
method (source below) and wanted its numeric targets beside his own decks
as a COMPARISON, the way the EDHREC card-frequency data was used: land
count, how much of the "draw" is really looting, how many expensive cards,
and how many ways to win. This module prints those four numbers.

REPORT ONLY. Nothing here refuses a swap, is a guard, moves a bracket
floor or changes a category count. The owner's own rules live in
``data/swap_process.yaml`` and are not touched or overridden: the numbers
below are somebody else's, shown for comparison, and say so.

NO SECOND CLASSIFIER. Each line reuses what the repo already has:

* lands: ``deck_health._mana_health_signal`` (the health grade's land
  counter). It counts a card as a land when its FRONT face is a land. A
  spell-front modal double-faced land (Bala Ged Recovery) is not counted
  as a land; the health grade counts each as half a land, and the line
  says how many the deck has.
* draw: ``swap_process_guards.role_tags``, the tags the swap process
  category floors count. The one new reading is :func:`filtering_draw`,
  which looks at the oracle text of a card ALREADY tagged draw and says
  whether its draw comes with a discard that leaves no card gained.
* mana value 6 or more: ``swap_process_guards.mana_value`` and
  ``is_land_card``.
* win routes: ``win_routes.detect_win_routes``.

WHAT THE DRAW TAG DOES WITH LOOTING (read 2026-12-26). The tag comes from
``staples`` role patterns; "draw two cards" matches whatever follows it,
so Faithless Looting ("Draw two cards, then discard two cards"), Frantic
Search, Cathartic Reunion and Thrill of Possibility are all tagged draw
and count toward the draw floor. That counting is left as it is. The
audit line reports it: ``draw 12 (3 are looting, net 9)``.

WHY WIN ROUTES ARE NOT COMPARED. The comparison number (3 to 4) counts
single win-condition CARDS. ``win_routes`` detects KINDS of win (nine
routes) and whether each clears its own bar; it does not count closers.
Measured on the 58 primer decks of ``tests/fixtures/win_routes_corpus.json``
with their real oracle text: 47 of 58 have fewer than three routes that
clear their bar (7 with none, 22 with one, 18 with two). A "fewer than 3"
note on routes would fire on four in five of the best-liked lists, so the
line prints the route count and says the closers are not counted.

MISSING DATA. A card that is not in the local oracle cache is never
guessed at: the line says ``at least N`` with the number of cards that
could not be read, or ``not checked: <why>`` when more than half could
not. A list that is not 100 cards says so beside its land count.

Core-layer module: no web imports. Never raises on a readable deck text.
"""
from __future__ import annotations

import re
from typing import Callable, Optional

Lookup = Callable[[str], Optional[dict]]

# --------------------------------------------------------------------------- #
# Comparison numbers. NOT the owner's rules (those are swap_process.yaml).
#
# Provenance: comparison numbers from guuse/claude-mtg-skills mtg-edh-build
# references/methodology.md and rating.md (MIT), commit e85412a, read
# 2026-12-26; EDHREC 2022 card-frequency mean land count 35.9.
# --------------------------------------------------------------------------- #
COMPARISON_SOURCE = (
    "comparison numbers from guuse/claude-mtg-skills mtg-edh-build "
    "references/methodology.md and rating.md (MIT), commit e85412a, read "
    "2026-12-26; EDHREC 2022 card-frequency mean land count 35.9"
)
#: Lands: "37-38", "36 ok with a low curve + cheap draw", "<=34" a miss.
LANDS_TARGET = (37, 38)
LANDS_FINE = 36
LANDS_LOW = 34            # note when the count is this or fewer
EDHREC_MEAN_LANDS = 35.9
#: Curve: "only 3-4 cards at MV 6+".
DECK_SIZE = 100           # a shorter list is said so beside its land count
HIGH_MV = 6
HIGH_MV_COMPARISON = (3, 4)   # note when the count is above the upper end
#: Win conditions: "3-4". Printed, not compared (module docstring).
WIN_CONDITIONS_COMPARISON = (3, 4)


# --------------------------------------------------------------------------- #
# Looting: a draw that comes with a discard and gains no card
# --------------------------------------------------------------------------- #
_REMINDER = re.compile(r"\([^)]*\)")
_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_COUNT = r"(?P<n>an?|one|two|three|four|five|six|seven|eight|nine|ten|\d+)"
#: "draw a card", "draw two cards", "draw an additional card", and since
#: the draw tag reads them (2026-12-26) "Target player draws two cards"
#: and "Each player draws a card". Only cards already tagged draw are
#: read here, so a "draws" is the tagged draw or adds to the cards drawn,
#: which can only make a card less likely to read as looting. Not "draw
#: cards equal to" (no number).
_DRAW = re.compile(rf"\bdraws? {_COUNT} (?:additional )?cards?\b")
_DRAW_ANY = re.compile(r"\bdraws? (?!step)")
#: "draw that many cards" after "discard any number of cards" / a hand.
_DRAW_THAT_MANY = re.compile(r"\bdraw that many cards?\b")
#: Your own discard of a counted number of cards from hand. "discards"
#: (another player), "they discard", "each discard" and "or discard" (a
#: choice of cost) are not read as yours; "discard this card" (cycling,
#: channel) is not a card out of hand in exchange for a draw.
_DISCARD = re.compile(
    rf"(?<!they )(?<!each )(?<!or )\bdiscard {_COUNT} (?:\w+ )?cards?\b(?! unless)(?! or )")
_DISCARD_MANY = re.compile(
    r"(?<!they )(?<!each )(?<!or )\bdiscard (?:any number of cards|your hand|"
    r"all the cards in your hand)")
_DISCARD_UNLESS = re.compile(r"\bdiscard [^.\n]*? unless\b")
#: "Whenever you draw a card, ..." is a condition, not a draw.
_DRAW_CONDITION = re.compile(
    r"\b(?:whenever|when|if|as long as) (?:you|a player|an opponent|one or more players)"
    r"(?: would)? draws?[^,.\n]*[,.]")


def _number(word: str) -> int:
    return _NUM[word] if word in _NUM else int(word)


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
    unreadable = len(re.findall(r"\bdraws? ", line)) > counted
    discarded = 0
    if not _DISCARD_UNLESS.search(line):
        discarded = sum(_number(m.group("n")) for m in _DISCARD.finditer(line))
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
      makes you discard, minus the spell itself, is zero or less, and it
      does make you discard (Faithless Looting 2 - 2 - 1; Cathartic
      Reunion 3 - 2 - 1; Thrill of Possibility 2 - 1 - 1). A plain
      cantrip has no discard and is not looting;
    * a permanent: EVERY ability that draws also discards at least as
      many ("{T}: Draw a card, then discard a card"; "you may discard a
      card. If you do, draw a card"). One ability that draws without a
      discard makes the card real draw.

    Conservative on purpose: a draw of a number this cannot read (X,
    "cards equal to"), a discard "unless ...", another player's discard
    and an "or discard" cost are not counted as looting. Put-back
    effects (Brainstorm) are not discards and are not counted either.
    """
    if not card:
        return None
    text = _REMINDER.sub(" ", str(card.get("oracle_text") or "").lower())
    front = str(card.get("type_line") or "").split("//")[0].lower()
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
        discarded = 0
        if not _DISCARD_UNLESS.search(text):
            discarded = sum(_number(m.group("n")) for m in _DISCARD.finditer(text))
        if discarded and drawn - discarded - 1 <= 0:
            return (f"draws {drawn}, discards {discarded}, and the spell "
                    f"itself is a card")
        return None
    if all(t or (b and a <= b) for a, b, t in lines):
        return "every draw comes with a discard of as many cards"
    return None


# --------------------------------------------------------------------------- #
# The four lines
# --------------------------------------------------------------------------- #
def _plain(text: str) -> str:
    from .swap_process import plain
    return plain(text)


def default_lookup(name: str) -> Optional[dict]:
    """Local oracle snapshots only."""
    try:
        from .scryfall_client import lookup_card
        return lookup_card(name, cache_only=True)
    except Exception:  # noqa: BLE001 - a broken cache is "not checked"
        return None


def _with_basics(lookup: Lookup) -> Lookup:
    """``lookup`` that also knows a basic land by name, as
    ``user_guards.default_is_land`` does: a cold cache holding no row for
    Forest must not turn every land count into "not checked"."""
    from .staples import is_basic_land

    def look(name: str) -> Optional[dict]:
        try:
            card = lookup(name) or lookup(name.split(" // ")[0].strip())
        except Exception:  # noqa: BLE001
            card = None
        if card is None and is_basic_land(name):
            return {"name": name, "type_line": "Basic Land", "oracle_text": "", "cmc": 0.0}
        return card
    return look


def _cards_unread(n: int) -> str:
    return f"{n} card{'s' if n != 1 else ''} not in the local oracle cache"


def _deck_size(deck_text: str) -> int:
    from .deck_library_analyzer import iter_deck_cards
    return sum(qty for qty, _name in iter_deck_cards(deck_text or ""))


def lands_line(deck_text: str, lookup: Lookup) -> dict:
    from .deck_health import _mana_health_signal
    out: dict = {"state": "not_checked", "count": None, "mdfc_spell_fronts": None,
                 "effective": None, "unread": None, "note": None,
                 "comparison": f"{LANDS_TARGET[0]}-{LANDS_TARGET[1]}"}
    try:
        signal = _mana_health_signal(deck_text, lookup=lookup)
    except Exception as exc:  # noqa: BLE001
        out["line"] = _plain(f"lands: not checked: {type(exc).__name__}: {exc}")
        return out
    if signal is None:
        out["line"] = ("lands: not checked: more than half the deck's cards are "
                       "not in the local oracle cache (or the deck has no [Main])")
        return out
    count, mdfc, unread = signal["lands"], signal["mdfc_spell_fronts"], signal["lookup_failures"]
    out.update(count=count, mdfc_spell_fronts=mdfc, unread=unread,
               effective=signal["effective_lands"])
    compare = (f"comparison {LANDS_TARGET[0]}-{LANDS_TARGET[1]}, {LANDS_FINE} fine")
    if unread:
        out["state"] = "partial"
        line = (f"lands: at least {count} ({_cards_unread(unread)}, so not "
                f"compared; {compare})")
    else:
        out["state"] = "checked"
        if count <= LANDS_LOW:
            out["note"] = "low"
            line = f"lands: {count}, which is {LANDS_LOW} or fewer ({compare})"
        else:
            line = f"lands: {count} ({compare})"
    size = _deck_size(deck_text)
    out["deck_cards"] = size
    if size != DECK_SIZE:
        line += f"; the list has {size} cards, not {DECK_SIZE}"
    if mdfc:
        line += (f"; plus {mdfc} spell-front MDFC land{'s' if mdfc != 1 else ''} "
                 f"not counted as lands (front face counts; the health grade "
                 f"counts each as half: {signal['effective_lands']:g})")
    out["line"] = _plain(line)
    return out


def draw_line(deck_text: str, lookup: Lookup) -> dict:
    from .deck_library_analyzer import iter_deck_cards
    from .swap_process_guards import role_tags
    out: dict = {"state": "not_checked", "tagged": None, "filtering": None,
                 "net": None, "filtering_cards": [], "unread": None}
    names = list(dict.fromkeys(name for _q, name in iter_deck_cards(deck_text or "")))
    tagged = unread = 0
    looting: list[str] = []
    for name in names:
        card = lookup(name)
        try:
            tags = role_tags(card)
        except Exception:  # noqa: BLE001
            tags = None
        if tags is None:
            unread += 1
            continue
        if "draw" not in tags:
            continue
        tagged += 1
        if filtering_draw(card):
            looting.append(name)
    if not names or unread * 2 > len(names):
        out["unread"] = unread
        out["line"] = (f"draw: not checked: {unread} of {len(names)} cards are "
                       f"not in the local oracle cache")
        return out
    out.update(state="partial" if unread else "checked", tagged=tagged,
               filtering=len(looting), net=tagged - len(looting),
               filtering_cards=looting, unread=unread)
    line = f"draw: {'at least ' if unread else ''}{tagged}"
    if looting:
        line += (f" ({len(looting)} {'is' if len(looting) == 1 else 'are'} looting, "
                 f"net {tagged - len(looting)}: {'; '.join(looting)})")
    else:
        line += " (none are looting)"
    if unread:
        line += f"; {_cards_unread(unread)}"
    out["line"] = _plain(line)
    return out


def high_mv_line(deck_text: str, lookup: Lookup) -> dict:
    from .dck_utils import iter_main_cards
    from .swap_process_guards import is_land_card, mana_value
    lo, hi = HIGH_MV_COMPARISON
    out: dict = {"state": "not_checked", "count": None, "cards": [], "unread": None,
                 "note": None, "comparison": f"{lo} to {hi}"}
    count = unread = seen = 0
    cards: list[str] = []
    for qty, name in iter_main_cards(deck_text or ""):
        seen += 1
        card = lookup(name)
        if card is None:
            unread += 1
            continue
        if is_land_card(card):
            continue
        value = mana_value(card)
        if value is None:
            unread += 1
            continue
        if value >= HIGH_MV:
            count += qty
            cards.append(name)
    label = f"mana value {HIGH_MV} or more (nonland, [Main])"
    if not seen or unread * 2 > seen:
        out["unread"] = unread
        out["line"] = (f"{label}: not checked: {unread} of {seen} cards have no "
                       f"mana value in the local oracle cache")
        return out
    out.update(state="partial" if unread else "checked", count=count, cards=cards,
               unread=unread)
    if unread:
        line = (f"{label}: at least {count} ({unread} card{'s' if unread != 1 else ''} "
                f"with no mana value in the local oracle cache; comparison {lo} to {hi})")
        if count > hi:
            out["note"] = "high"
    elif count > hi:
        out["note"] = "high"
        line = f"{label}: {count}, above the comparison's {lo} to {hi}"
    else:
        line = f"{label}: {count} (comparison {lo} to {hi})"
    out["line"] = _plain(line)
    return out


def win_routes_line(deck_text: str, lookup: Lookup) -> dict:
    from . import win_routes as wr
    lo, hi = WIN_CONDITIONS_COMPARISON
    out: dict = {"state": "not_checked", "verdict": None, "present": None,
                 "thin": None, "present_kinds": [], "thin_kinds": [],
                 "win_conditions": None, "compared": False,
                 "comparison": f"{lo} to {hi} win conditions"}
    result = wr.detect_win_routes(deck_text, lookup=lookup)
    out["verdict"] = result.verdict
    if result.verdict == "unknown":
        why = "; ".join(result.notes) or (
            f"only {result.oracle_coverage:.0%} of the deck's card text is in "
            f"the local oracle cache")
        out["line"] = _plain(f"win routes: not checked: {why}")
        return out
    present = [r.kind for r in result.routes if not r.thin]
    thin = [r.kind for r in result.routes if r.thin]
    out.update(state="checked", present=len(present), thin=len(thin),
               present_kinds=present, thin_kinds=thin)
    label = lambda kinds: "; ".join(wr.ROUTE_LABELS.get(k, k) for k in kinds)  # noqa: E731
    if present:
        line = (f"win routes: {len(present)} "
                + ("clears its bar" if len(present) == 1 else "clear their bars")
                + f" ({label(present)})")
    else:
        line = "win routes: none clears its bar"
    if thin:
        line += f", {len(thin)} thin ({label(thin)})"
    line += (f". Single win-condition cards: not counted (the comparison's {lo} "
             f"to {hi} counts cards; this tool finds kinds of win)")
    out["line"] = _plain(line)
    return out


def build_shape(deck_text: str, lookup: Optional[Lookup] = None) -> dict:
    """The four report-only lines for one deck. Never raises.

    ``lookup`` maps a card name to its oracle row (``type_line``,
    ``oracle_text``, ``cmc``), or None when the card is not known; the
    default reads the local oracle snapshots only.
    """
    look = _with_basics(lookup or default_lookup)
    out: dict = {}
    for key, fn in (("lands", lands_line), ("draw", draw_line),
                    ("high_mana_value", high_mv_line), ("win_routes", win_routes_line)):
        try:
            out[key] = fn(deck_text, look)
        except Exception as exc:  # noqa: BLE001 - a report line must not fail the audit
            out[key] = {"state": "not_checked", "line": _plain(
                f"{key.replace('_', ' ')}: not checked: {type(exc).__name__}: {exc}")}
    out["lines"] = [out[k]["line"] for k in
                    ("lands", "draw", "high_mana_value", "win_routes")]
    return out
