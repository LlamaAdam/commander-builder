"""Build shape: four report-only lines per deck for the bracket audit
(and, since 2026-12-27, a fifth when a list looks padded with basics).

WHY THIS MODULE (2026-12-26). The owner looked at a published deckbuilding
method (source below) and wanted its numeric targets beside his own decks
as a COMPARISON, the way the EDHREC card-frequency data was used: land
count, how much of the "draw" is really looting, how many expensive cards,
and how many ways to win. This module prints those four numbers.

REPORT ONLY. Nothing here refuses a swap, is a guard, moves a bracket
floor or changes a category count. (The owner later took two of these
lines into his own rules, 2026-12-26: looting no longer counts as draw,
and his swap process has a land floor of 35. Those live in ``looting``,
``staples`` and ``swap_process_guards``, not here.) The owner's own rules live in
``data/swap_process.yaml`` and are not touched or overridden: the numbers
below are somebody else's, shown for comparison, and say so.

NO SECOND CLASSIFIER. Each line reuses what the repo already has:

* lands: ``deck_health._mana_health_signal`` (the health grade's land
  counter). It counts a card as a land when its FRONT face is a land. A
  spell-front modal double-faced land (Bala Ged Recovery) is not counted
  as a land; the health grade counts each as half a land, and the line
  says how many the deck has.
* draw: ``swap_process_guards.role_tags``, the tags the swap process
  category floors count, and ``looting.filtering_draw`` (re-exported
  here), which says whether a card's draw comes with a discard that
  leaves no card gained. Such a card is not tagged draw.
* mana value 6 or more: ``swap_process_guards.mana_value`` and
  ``is_land_card``.
* win routes: ``win_routes.detect_win_routes``.

WHAT THE DRAW TAG DOES WITH LOOTING. Until the owner's decision of
2026-12-26 the tag counted Faithless Looting ("Draw two cards, then
discard two cards"), Frantic Search, Cathartic Reunion and Thrill of
Possibility as draw, and this line reported ``draw 12 (3 are looting,
net 9)``. He decided looting does not count: the reading moved to
``looting`` and the tag (``staples``) leaves those cards out. The line
now reads ``draw: 9 (3 looting cards not counted: ...)``; the first
number is the count the draw floor uses.

WHY WIN ROUTES ARE NOT COMPARED. The comparison number (3 to 4) counts
single win-condition CARDS. ``win_routes`` detects KINDS of win (nine
routes) and whether each clears its own bar; it does not count closers.
Measured on the 58 primer decks of ``tests/fixtures/win_routes_corpus.json``
with their real oracle text: 47 of 58 have fewer than three routes that
clear their bar (7 with none, 22 with one, 18 with two). A "fewer than 3"
note on routes would fire on four in five of the best-liked lists, so the
line prints the route count and says the closers are not counted.

POSSIBLE BASIC PADDING (2026-12-27). ``add_basic_padding`` appends one
more line to a deck's lines when ``basic_padding.check`` flags it: the
file records added basics, a `` v<N>`` sibling beside it has clearly
fewer basics and more nonland cards, or the list has 44 lands or more.
Report only, like the four lines. The numbers and the reason for them
are in ``basic_padding``.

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
# The reading lives in ``looting`` since 2026-12-26: the owner decided that
# looting does not count as draw, so the draw tag itself (``staples``) uses
# it and this report only says how many cards it left out. Re-exported
# here because the report's callers and tests know it by this name.
from .card_text import text_and_types  # noqa: E402
from .looting import filtering_draw  # noqa: E402,F401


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
    """The draw count the swap process floor uses, and the looting cards
    it leaves out.

    Owner decision 2026-12-26: looting does not count as draw. ``tagged``
    is the number of cards tagged draw (looting is not among them; it is
    the floor's own count), ``filtering_cards`` the looting cards left
    out. ``net`` equals ``tagged`` and is kept for readers of the first
    version of this line, where looting was still counted.
    """
    from . import staples
    from .deck_library_analyzer import iter_deck_cards
    from .swap_process_guards import is_land_card, role_tags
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
        if "draw" in tags:
            tagged += 1
        if not is_land_card(card) and staples.looting_left_out(
                *text_and_types(card)):
            looting.append(name)
    if not names or unread * 2 > len(names):
        out["unread"] = unread
        out["line"] = (f"draw: not checked: {unread} of {len(names)} cards are "
                       f"not in the local oracle cache")
        return out
    out.update(state="partial" if unread else "checked", tagged=tagged,
               filtering=len(looting), net=tagged,
               filtering_cards=looting, unread=unread)
    line = f"draw: {'at least ' if unread else ''}{tagged}"
    if looting:
        line += (f" ({len(looting)} looting card{'s' if len(looting) != 1 else ''} "
                 f"not counted: {'; '.join(looting)})")
    else:
        line += " (no looting cards left out)"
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


def add_basic_padding(shape: dict, deck_text: str,
                      lookup: Optional[Lookup] = None, path=None) -> dict:
    """Add ``shape["basic_padding"]`` (``basic_padding.check``) and, when
    the list is flagged, its line to ``shape["lines"]``. ``path`` is the
    deck file, so a `` v<N>`` sibling beside it can be compared; without
    it only the file's own record and its own counts are read. Report
    only. Never raises."""
    try:
        from .basic_padding import check
        result = check(deck_text, _with_basics(lookup or default_lookup), path)
    except Exception as exc:  # noqa: BLE001 - a report line must not fail the audit
        result = {"flagged": False, "signal": None, "line": None,
                  "error": f"{type(exc).__name__}: {exc}"}
    shape["basic_padding"] = result
    if result.get("flagged") and result.get("line"):
        shape.setdefault("lines", []).append(result["line"])
    return shape
