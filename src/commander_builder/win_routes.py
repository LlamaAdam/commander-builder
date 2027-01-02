"""Win routes (FP-020): how does this deck end the game, and how sure is that?

WHY THIS EXISTS. The owner's premise: "every deck needs a win on either an
infinite combo or some other way." Until this module the only "can it win?"
measure was ``ROLE_TARGETS["finisher"] = 3`` — a count of cards whose oracle
text matches a finisher / win-condition pattern. The research behind FP-020
(mtga-advisor ``WINCON_RESEARCH.md``: the 58 most-liked primer decks, real
oracle text, the Commander Spellbook top-1,500) showed that count is a
drain-and-infect detector: 45 of 58 decks fail it, 19 with zero, every cEDH
combo list among them. Decks win by ROUTES, and seven of the nine routes
have no card whose text says "win".

WHAT A ROUTE IS. One of nine kinds — the words primers already use:

    combo  alt_win  drain  burn  poison  mill
    combat_wide  combat_voltron  combat_big

Each detected route is ``present`` or ``thin``:

* ``present`` clears that route's own bar (owner decision FP20-D2,
  2026-12-20: per-route bars, not one global rule — a voltron deck needs 8
  pieces of gear, a drain deck 3 triggers; they are not commensurable).
* ``thin`` is evidence short of the bar: one alt-win card with no backup,
  a single kill combo and nothing else, a count route at two-thirds of its
  bar — or a resource LOOP with no outlet this tool recognises (FP20-D1:
  "engine present, the tool cannot see the last step" is reported as
  ``thin``, never as ``none``; telling a pilot with a working Protean Hulk
  line that they cannot win would be a false statement about the deck).

The deck verdict is ``present`` (some route clears its bar), ``thin`` (only
thin routes), ``none`` (nothing — the "value pile with no closer" the
premise is about), or ``unknown`` (the oracle-outage contract: under
``archetype.MIN_ORACLE_COVERAGE`` the card text was not readable, and
"could not read the deck" must never serialize the same as "the deck has
no way to win").

A LOCK IS NOT A ROUTE (FP20-D5). Stax pieces are counted and reported so a
lock deck with no closer says so, but a lock needs one of the nine to end
the game and never changes the verdict.

NOTHING HERE PROPOSES A CARD (FP20-D3). ``candidates`` lists what would
count — the deck's own nearest routes and the kill combos it is one card
short of — for a human to choose from. ``improve`` prints them and adds
nothing until gate G2 passes on the owner's own decks.

PURE: the oracle lookup and the combo list are injected; the defaults are
the cache-only Scryfall snapshot reader ``archetype`` uses and
``combo_detection.load_combos``. No network, no web imports, never raises
on a malformed deck.

HONEST LIMITS (carried from the research, not hidden):
* the count bars were tuned on the corpus they are measured on;
* combo coverage is the Spellbook top-1,500 by popularity — a deck's real
  line may be an unpopular variant this file does not hold;
* combat routes are the weakest detectors (``combat_big`` reads printed
  power, or toughness when the deck runs a toughness-matters enabler);
* a commander that IS the win (Vivi as the damage source) is credited by
  weight, not understood.
"""
from __future__ import annotations
from .dck_utils import list_deck_files

import math
import re
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

CardLookup = Callable[[str], Optional[dict]]

# --------------------------------------------------------------------------- #
# The taxonomy and the bars — ONE documented block (the tuning surface)
# --------------------------------------------------------------------------- #

#: The nine routes, in reporting order.
ROUTE_KINDS: tuple[str, ...] = (
    "combo", "alt_win", "drain", "burn", "poison", "mill",
    "combat_wide", "combat_voltron", "combat_big",
)

#: Plain-language name per route (CLI, tile, improve flag).
ROUTE_LABELS: dict[str, str] = {
    "combo": "combo",
    "alt_win": "alternate win card",
    "drain": "drain / life loss",
    "burn": "burn / direct damage",
    "poison": "poison",
    "mill": "mill",
    "combat_wide": "go-wide combat",
    "combat_voltron": "voltron",
    "combat_big": "big-creature combat",
}

#: What the pieces of each count route are called, for "2 of 3 <noun>".
ROUTE_NOUNS: dict[str, str] = {
    "alt_win": "win cards",
    "drain": "drain pieces",
    "burn": "damage pieces",
    "poison": "poison cards",
    "mill": "mill cards",
    "combat_voltron": "auras / equipment",
    "combat_big": "creatures with power 5+",
}

#: Pieces needed for ``present`` on the count routes (FP20-D2; the numbers
#: are the research prototype's table). ``alt_win`` is 2 because the
#: research's thin cases were exactly the single-card ones (Yuriko with one
#: Thassa's Oracle and no Consultation; Kilo with one Darksteel Reactor).
PRESENT_BARS: dict[str, int] = {
    "alt_win": 2,
    "drain": 3,
    "burn": 3,
    "poison": 5,
    "mill": 4,
    "combat_voltron": 8,
    "combat_big": 10,
}

#: ``combat_big`` also clears with fewer bodies when the deck carries a
#: closer for them (an extra-combat card or an overrun).
BIG_WITH_CLOSER_BAR = 7

#: ``combat_wide`` is a composite: enough token makers AND a way to make
#: the tokens lethal — one overrun, or three anthems.
WIDE_TOKEN_MAKERS_BAR = 4
WIDE_ANTHEMS_BAR = 3
#: Token makers alone, with no anthem or overrun at all, still read as a
#: thin go-wide plan at this density (Marneus Calgar in the research: 25
#: token makers, no finisher card).
WIDE_TOKENS_ONLY_THIN = 8

#: A count route below its bar is ``thin`` from this share of the bar up
#: (rounded up): drain 2/3, poison 4/5, mill 3/4, voltron 6/8, big 7/10.
#: One rule for every count route rather than nine hand-set numbers.
THIN_FRACTION = 2 / 3

#: A commander that is itself a route piece counts this many times: it is
#: available every game, where a card in the 99 is drawn in a minority of
#: them. Same reasoning and same size as ``staples.COMMANDER_ROLE_CREDIT``.
COMMANDER_PIECE_WEIGHT = 2

#: Kill combos needed for the combo route to be ``present`` on its own.
#: One kill is ``present`` only with another detected route beside it or
#: with the commander as one of its pieces; otherwise it is ``thin``.
COMBO_KILLS_BAR = 2

#: Verdict vocabulary.
VERDICTS: tuple[str, ...] = ("present", "thin", "none", "unknown")


def thin_bar(kind: str) -> int:
    """Lowest count that reads ``thin`` for a count route.

    ``alt_win`` is the exception to the two-thirds rule: ONE card that
    says "you win the game" is already a route — a thin one.
    """
    if kind == "alt_win":
        return 1
    return max(1, math.ceil(PRESENT_BARS[kind] * THIN_FRACTION))


# --------------------------------------------------------------------------- #
# Oracle-text patterns. Matched on lowercased text with reminder text
# (parenthesised) removed, so "Storm (… copy it for each spell cast …)" or
# infect's "(… poison counters …)" cannot match a rule they only explain.
# --------------------------------------------------------------------------- #

_REMINDER = re.compile(r"\([^)]*\)")

#: An opponent takes damage or loses life. Shared by the route patterns and
#: by every combo outlet, so "what counts as hurting the table" has one
#: definition. ``loses?`` covers "you may have target opponent lose 1 life".
_HURTS = (
    r"(?:deals? [^.]{0,60}?damage to (?:each opponent|any target|target player"
    r"|target opponent|each player|each other player|that player"
    r"|target player or planeswalker|any other target|up to one target"
    r"|each foe)"
    r"|(?:each opponent|target opponent|target player|each other player"
    r"|each player|that player) loses? [^.]{0,24}?life)"
)

_ALT_WIN = re.compile(
    r"\byou win the game\b"
    r"|\b(?:target|each|that) (?:opponent|player) loses the game\b"
)
_DRAIN = re.compile(
    r"(?:whenever|when|at the beginning of)[^.]*?"
    r"(?:each opponent|target opponent|target player|each other player"
    r"|each player) loses? [^.]{0,24}?life"
    r"|each opponent loses (?:x|\d+) life"
    r"|opponent loses life equal to"
)
_BURN = re.compile(
    r"deals? (?:\d+|x|that much) damage to each (?:opponent|player|other player)"
    r"|deals? damage equal to [^.]*? to each (?:opponent|player|other player)"
    r"|deals? \d+ damage to each creature and each player"
    r"|deals? x damage to (?:any target|target player|each opponent)"
    r"|(?:whenever|at the beginning of)[^.]*?deals? (?:\d+|x|that much) damage to"
    r" (?:any target|target player|target opponent|target player or planeswalker)"
)
_BURN_X_SPELL = re.compile(r"deals? x damage|x damage divided")
# Not "lose infect" / "can't get poison counters" (Melira, Sylvok Outcast).
_POISON = re.compile(r"(?<!lose )(?<!loses )\binfect\b|\b(?:toxic|poisonous) \d"
                     r"|(?<!can't get )poison counter")
_MILL = re.compile(
    r"(?:target player|each opponent|target opponent|each player|that player)"
    r" mills"
    r"|puts? the top [^.]*? of (?:their|his or her) library into"
    r" (?:their|his or her) graveyard"
)
_TOKEN_MAKER = re.compile(
    r"creates? (?:a|an|one|two|three|four|five|six|x|that many|\d+|a number of)"
    r" [^.]*?creature tokens?"
)
_MASS_BUFF_SUBJECT = re.compile(
    r"creatures you control (?:get \+|gain|have)|creature tokens you control"
    r" (?:get \+|gain|have)"
)
#: What makes a team pump an OVERRUN rather than a combat trick: the pump
#: comes with a way through blockers, or it scales with the board. A bare
#: "+X/+0 until end of turn" (Surge to Victory) does not qualify.
_MASS_BUFF_EFFECT = re.compile(
    r"trample|double strike|infect|flying|menace|can't be blocked"
    r"|for each creature you control|\+x/\+x"
)
_ANTHEM = re.compile(
    r"creatures you control get \+\d+/\+\d+"
    r"|creature tokens you control get \+\d+/\+\d+"
    r"|other [a-z' -]{2,30}s? you control get \+\d+/\+\d+"
    r"|creatures you control have double strike"
)
#: Gear that makes ONE creature a threat: a real power/toughness bonus,
#: double strike, or a way past blockers. Utility equipment (Skullclamp,
#: Lightning Greaves, Basilisk Collar) is deliberately not counted — every
#: creature deck runs it, and six of them is not a voltron plan.
_GEAR_BUFF = re.compile(
    r"(?:enchanted|equipped) creature (?:gets \+[\dx]+/\+[\dx]+"
    r"|can't be blocked"
    r"|(?:has|gains) [^.]*?(?:double strike|flying|trample|menace|fear"
    r"|intimidate|shadow|horsemanship|landwalk|protection from))"
)
_GEAR_AURA_HOSTILE = re.compile(
    r"enchant creature an opponent controls|enchanted creature can't"
    r"|enchanted creature loses|enchanted creature doesn't untap"
    r"|enchanted creature gets -"
)
_EXTRA_COMBAT = re.compile(r"additional combat phase")
_TOUGHNESS_MATTERS = re.compile(
    r"assigns? combat damage equal to (?:its|their) toughness"
)

#: Outlet kind -> the oracle shape that turns that unbounded resource into
#: a win. Matched ONE STEP only ("infinite landfall -> land tokens ->
#: needs haste" is reported as an engine with no recognised kill, not
#: chased). ``untap``-only loops have no entry on purpose.
_OUTLET_SOURCES: dict[str, str] = {
    "etb": (r"whenever (?:a|an|another|one or more)(?: nontoken| other)?"
            r" creatures? (?:you control )?enters?[^.]*?" + _HURTS),
    "death": (r"whenever [^.]*?(?:creature|permanent)[^.]*?(?:dies|is put into"
              r" a graveyard|sacrifices?)[^.]*?" + _HURTS),
    "ltb": (r"whenever [^.]*?(?:creature|permanent)[^.]*?(?:dies|is put into"
            r" a graveyard|leaves the battlefield|sacrifices?)[^.]*?" + _HURTS),
    "tokens": (r"creatures you control (?:have|gain) haste"
               r"|creature tokens you control[^.]*?haste"
               r"|whenever (?:a|an|another|one or more)(?: nontoken| other)?"
               r" creatures? (?:you control )?enters?[^.]*?" + _HURTS +
               r"|sacrifice a(?:nother)? creature: [^.]*?" + _HURTS),
    "storm": (r"(?m)^storm\b"
              r"|for each (?:other )?spell (?:you've )?cast (?:before it )?this turn"),
    "draw": (r"whenever you draw a card[^.]*?" + _HURTS +
             r"|library has no cards in it, you win the game"),
    "mana": (r"deals? x damage|x damage divided"
             r"|(?:each opponent|target opponent|target player) loses x life"
             r"|\{[^}]+\}[^.:\n]*: [^.\n]*?" + _HURTS +
             r"|remove a \+1/\+1 counter from [^:\n]*: [^.\n]*?deals? 1 damage"),
    "lifegain": (r"whenever you gain life[^.]*?" + _HURTS +
                 r"|pay 50 life:"
                 r"|you have \d+ or more life[^.]*?you win the game"),
    "landfall": (r"(?:landfall|whenever a land (?:you control )?enters)[^.]*?"
                 + _HURTS),
    "artifact_etb": (r"whenever (?:an|another|one or more)(?: nontoken)?"
                     r" artifacts? (?:you control )?enters?[^.]*?" + _HURTS),
    "artifact_death": (r"whenever [^.]*?artifact[^.]*?(?:is put into a graveyard"
                       r"|sacrifices?|leaves the battlefield)[^.]*?" + _HURTS),
    "magecraft": (r"(?:magecraft|whenever you cast or copy an instant or sorcery"
                  r" spell|whenever you cast (?:a noncreature|an instant or"
                  r" sorcery) spell)[^.]*?" + _HURTS),
    "big_creature": (r"deals damage equal to (?:its|that creature's|the sacrificed"
                     r" creature's) power to (?:any target|each opponent"
                     r"|target player|target opponent)"),
}
_OUTLETS: dict[str, re.Pattern[str]] = {
    kind: re.compile(src) for kind, src in _OUTLET_SOURCES.items()
}

#: What an outlet for each resource kind looks like, in words — printed
#: when a loop has none, so the report says what would count.
OUTLET_HINTS: dict[str, str] = {
    "etb": "a creature-enters damage trigger (Impact Tremors class)",
    "death": "a creature-dies drain trigger (Blood Artist class)",
    "ltb": "a creature-dies / leaves drain trigger",
    "tokens": "mass haste, an enters-damage trigger or a sacrifice-for-damage outlet",
    "storm": "a storm finisher",
    "draw": "a draw-damage trigger or an empty-library win",
    "mana": "an X-damage spell or a mana-activated damage ability",
    "lifegain": "a lifegain-to-lifeloss trigger (Sanguine Bond class)",
    "landfall": "a landfall damage trigger",
    "artifact_etb": "an artifact-enters damage trigger",
    "artifact_death": "an artifact-leaves drain trigger",
    "magecraft": "a spell-cast damage trigger",
    "big_creature": "a way to throw the creature's power at a player",
    "untap": "something to spend the untaps on",
}


# --------------------------------------------------------------------------- #
# Result types
# --------------------------------------------------------------------------- #

@dataclass
class WinRoute:
    """One detected route.

    ``pieces`` are the cards that make the route exist; ``outlets`` (combo
    only) are the cards that turn a resource loop into a kill — part of
    the win, and the part an advisor is most likely to cut as "low
    impact". ``strength`` is the weighted piece count for count routes
    and the number of kill combos for ``combo``; ``bar`` is what
    ``present`` requires. ``note`` says why a route is thin.
    """
    kind: str
    status: str                      # "present" | "thin"
    pieces: list[str] = field(default_factory=list)
    outlets: list[str] = field(default_factory=list)
    strength: int = 0
    bar: int = 0
    note: str = ""

    @property
    def thin(self) -> bool:
        return self.status == "thin"

    def to_dict(self) -> dict:
        return {
            "kind": self.kind, "label": ROUTE_LABELS.get(self.kind, self.kind),
            "status": self.status, "pieces": list(self.pieces),
            "outlets": list(self.outlets), "strength": self.strength,
            "bar": self.bar, "note": self.note,
        }


@dataclass
class WinRoutes:
    """Deck-level result. See the module docstring for the verdicts."""
    verdict: str
    routes: list[WinRoute] = field(default_factory=list)
    primary: Optional[str] = None
    oracle_coverage: float = 0.0
    kill_combos: list[dict] = field(default_factory=list)
    loops_without_outlet: list[dict] = field(default_factory=list)
    lock_pieces: list[str] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    signals: dict[str, int] = field(default_factory=dict)

    def route(self, kind: str) -> Optional[WinRoute]:
        for r in self.routes:
            if r.kind == kind:
                return r
        return None

    def kinds(self, *, include_thin: bool = True) -> list[str]:
        return [r.kind for r in self.routes if include_thin or not r.thin]

    @property
    def summary(self) -> str:
        return summarize(self)

    def to_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "primary": self.primary,
            "summary": self.summary,
            "routes": [r.to_dict() for r in self.routes],
            "oracle_coverage": round(self.oracle_coverage, 3),
            "kill_combos": [dict(c) for c in self.kill_combos],
            "loops_without_outlet": [dict(c) for c in self.loops_without_outlet],
            "lock_pieces": list(self.lock_pieces),
            "candidates": [dict(c) for c in self.candidates],
            "notes": list(self.notes),
            "signals": dict(self.signals),
        }


# --------------------------------------------------------------------------- #
# Card reading
# --------------------------------------------------------------------------- #

def _front(name: str) -> str:
    return name.split(" // ", 1)[0].strip()


def _clean_text(data: dict) -> str:
    from .archetype import _oracle_of
    return _REMINDER.sub("", _oracle_of(data).lower())


def _type_line(data: dict) -> str:
    from .archetype import _type_line_of
    return _type_line_of(data).lower()


def _stat(data: dict, key: str) -> Optional[int]:
    """Printed power/toughness as an int; ``*`` and friends read as 0.

    None when the snapshot carries no value at all. Many local snapshots
    are slim (no ``power`` / ``toughness`` keys), and reading those as 0
    made every creature of such a deck "small": not known is not zero."""
    raw = data.get(key)
    if raw is None:
        faces = data.get("card_faces") or []
        if faces and isinstance(faces[0], dict):
            raw = faces[0].get(key)
    if raw is None:
        return None
    try:
        return int(str(raw))
    except (TypeError, ValueError):
        return 0


def _resolve(name: str, lookup: CardLookup) -> Optional[dict]:
    for candidate in dict.fromkeys((name, _front(name))):
        try:
            data = lookup(candidate)
        except Exception:  # noqa: BLE001 — an injected lookup may raise
            data = None
        if isinstance(data, dict) and data:
            return data
    return None


def _default_lookup(name: str) -> Optional[dict]:
    from .archetype import _cached_scryfall
    return _cached_scryfall(name)


def _is_mass_buff_until_eot(text: str) -> bool:
    """An overrun: a temporary team-wide pump / trample / double strike."""
    for sentence in re.split(r"[.\n]", text):
        if ("until end of turn" in sentence
                and _MASS_BUFF_SUBJECT.search(sentence)
                and _MASS_BUFF_EFFECT.search(sentence)):
            return True
    return False


def _is_anthem(text: str) -> bool:
    """A standing team-wide pump (the buff is not "until end of turn")."""
    for sentence in re.split(r"[.\n]", text):
        if _ANTHEM.search(sentence) and "until end of turn" not in sentence:
            return True
    return False


def _is_gear(text: str, type_line: str) -> bool:
    if "equipment" in type_line:
        return bool(_GEAR_BUFF.search(text))
    if "aura" in type_line and "enchant creature" in text:
        return bool(_GEAR_BUFF.search(text)) and not _GEAR_AURA_HOSTILE.search(text)
    return False


# --------------------------------------------------------------------------- #
# Detection
# --------------------------------------------------------------------------- #

def _weighted(pieces: list[str], commanders: set[str]) -> int:
    return sum(COMMANDER_PIECE_WEIGHT if p.lower() in commanders else 1
               for p in pieces)


def _count_route(kind: str, pieces: list[str], commanders: set[str]) -> Optional[WinRoute]:
    bar = PRESENT_BARS[kind]
    strength = _weighted(pieces, commanders)
    if strength >= bar:
        return WinRoute(kind, "present", pieces, strength=strength, bar=bar)
    if strength >= thin_bar(kind):
        return WinRoute(
            kind, "thin", pieces, strength=strength, bar=bar,
            note=f"{strength} of {bar} {ROUTE_NOUNS[kind]}",
        )
    return None


def win_routes_for_cards(
    commanders: Iterable[str],
    cards: Iterable[str],
    *,
    lookup: Optional[CardLookup] = None,
    combos: Optional[list[dict]] = None,
) -> WinRoutes:
    """Detect win routes from card-name lists (commander zone + the 99).

    The core entry: ``detect_win_routes`` is this with a ``.dck`` parsed in
    front of it. ``lookup`` resolves a name to a Scryfall-shaped dict
    (``oracle_text``, ``type_line``, ``power``, ``toughness``, optional
    ``card_faces``); ``combos`` is a ``load_combos``-shaped list. Never
    raises.
    """
    from .archetype import MIN_ORACLE_COVERAGE, MIN_STAX_CARDS, stax_categories
    from .combo_detection import combo_outcome, load_combos

    lookup = lookup or _default_lookup
    cmd_list = [str(c).strip() for c in (commanders or []) if str(c).strip()]
    names = list(dict.fromkeys(
        cmd_list + [str(c).strip() for c in (cards or []) if str(c).strip()]))
    cmd_keys = {c.lower() for c in cmd_list} | {_front(c).lower() for c in cmd_list}

    texts: dict[str, str] = {}
    types: dict[str, str] = {}
    data_by_name: dict[str, dict] = {}
    for name in names:
        data = _resolve(name, lookup)
        if data is None:
            continue
        data_by_name[name] = data
        texts[name] = _clean_text(data)
        types[name] = _type_line(data)
    coverage = (len(data_by_name) / len(names)) if names else 0.0
    oracle_ok = bool(names) and coverage >= MIN_ORACLE_COVERAGE

    # ---- per-card signals -------------------------------------------------
    sig: dict[str, list[str]] = {k: [] for k in (
        "alt_win", "drain", "burn", "poison", "mill", "overrun", "anthem",
        "tokens", "gear", "extra_combat", "big", "lock")}
    toughness_matters = any(_TOUGHNESS_MATTERS.search(t) for t in texts.values())
    unsized: list[str] = []  # creatures whose snapshot has no power printed
    for name in names:
        if name not in texts:
            continue
        t, ty = texts[name], types[name]
        if _ALT_WIN.search(t):
            sig["alt_win"].append(name)
        if _DRAIN.search(t):
            sig["drain"].append(name)
        if _BURN.search(t) or (
                _BURN_X_SPELL.search(t) and ("sorcery" in ty or "instant" in ty)):
            sig["burn"].append(name)
        if _POISON.search(t):
            sig["poison"].append(name)
        if _MILL.search(t):
            sig["mill"].append(name)
        if _is_mass_buff_until_eot(t):
            sig["overrun"].append(name)
        if _is_anthem(t):
            sig["anthem"].append(name)
        if _TOKEN_MAKER.search(t):
            sig["tokens"].append(name)
        if _is_gear(t, ty):
            sig["gear"].append(name)
        if _EXTRA_COMBAT.search(t):
            sig["extra_combat"].append(name)
        if "creature" in ty:
            sizes = [_stat(data_by_name[name], "power")]
            if toughness_matters:
                sizes.append(_stat(data_by_name[name], "toughness"))
            known = [v for v in sizes if v is not None]
            if known and max(known) >= 5:
                sig["big"].append(name)
            elif len(known) < len(sizes):
                unsized.append(name)
        try:
            if stax_categories(_oracle_of_raw(data_by_name[name])):
                sig["lock"].append(name)
        except Exception:  # noqa: BLE001 — a lock count must not sink the scan
            pass

    outlets: dict[str, list[str]] = {
        kind: [n for n in names if n in texts and rx.search(texts[n])]
        for kind, rx in _OUTLETS.items()
    }

    # ---- combos -----------------------------------------------------------
    from .combo_requires import check_requirements
    pool = combos if combos is not None else load_combos()
    # One name test with ``combo_detection`` (front face, accents and
    # apostrophes folded).
    from .combo_detection import deck_name_keys, in_deck_keys
    have = deck_name_keys(names)

    def _in_deck(card: str) -> bool:
        return in_deck_keys(card, have)

    kills: list[dict] = []
    loops: list[dict] = []
    one_away: list[dict] = []
    seen: set[frozenset] = set()
    for combo in pool:
        ccards = [str(c) for c in (combo.get("cards") or [])]
        if len(ccards) < 2:
            continue
        missing = [c for c in ccards if not _in_deck(c)]
        if len(missing) > 1:
            continue
        key = frozenset(c.lower() for c in ccards)
        if key in seen:
            continue
        row = {"cards": ccards, "produces": combo.get("produces", ""),
               "popularity": combo.get("popularity", 0) or 0}
        if not missing and combo.get("requires"):
            # A required extra card (Narset's Reversal + Isochron Scepter
            # needs an extra-turn spell) the deck verifiably lacks: this is
            # not a combo here. "unchecked" keeps it, as the bracket floor
            # does. Not marked seen: another variant of the same cards may
            # need nothing.
            try:
                state = check_requirements(combo, names, data_by_name.get)["state"]
            except Exception:  # noqa: BLE001 - the scan must not raise
                state = "unchecked"
            if state == "missing":
                continue
            row["requires_state"] = state
        seen.add(key)
        kind, needs = combo_outcome(combo)
        if missing:
            if kind == "kill":
                one_away.append({**row, "missing": missing[0]})
            continue
        if kind == "kill":
            kills.append({**row, "via": [], "outlets": []})
        elif kind == "resource":
            # An outlet that is itself a piece of the loop does not count
            # twice: the loop's own cards are already spent making it.
            via, used = [], []
            for need in sorted(needs):
                found = [o for o in outlets.get(need, [])
                         if o.lower() not in key and _front(o).lower() not in key]
                if found:
                    via.append(need)
                    used.extend(found)
            if via and oracle_ok:
                kills.append({**row, "via": via,
                              "outlets": list(dict.fromkeys(used))})
            else:
                loops.append({**row, "needs": sorted(needs)})
        # value combos (blink, scry, a lock) are not routes — FP20-D5.
    for bucket in (kills, loops, one_away):
        bucket.sort(key=lambda r: r["popularity"], reverse=True)

    # ---- routes -----------------------------------------------------------
    routes: list[WinRoute] = []
    notes: list[str] = []
    if oracle_ok:
        for kind, key in (("alt_win", "alt_win"), ("drain", "drain"),
                          ("burn", "burn"), ("poison", "poison"),
                          ("mill", "mill"), ("combat_voltron", "gear")):
            r = _count_route(kind, sig[key], cmd_keys)
            if r is not None:
                routes.append(r)
        wide = _wide_route(sig)
        if wide is not None:
            routes.append(wide)
        big = _big_route(sig, cmd_keys, toughness_matters)
        if big is not None:
            routes.append(big)

    # "One kill plus another route" (FP20-D2): any other detected route
    # counts as the backup, thin or not — a single kill pair beside one
    # Thassa's Oracle is two ways to end the game.
    other_route = bool(routes)
    combo_route = _combo_route(kills, loops, cmd_keys, other_route, oracle_ok)
    if combo_route is not None:
        routes.append(combo_route)
    routes.sort(key=lambda r: ROUTE_KINDS.index(r.kind))

    # ---- verdict ----------------------------------------------------------
    if any(not r.thin for r in routes):
        verdict = "present"
    elif not oracle_ok:
        # Combos need no oracle text, so a kill pair found during an outage
        # is still a fact; everything else is unreadable, not absent.
        verdict = "unknown"
        notes.append(
            f"card text readable for {coverage:.0%} of the deck (needs "
            f"{MIN_ORACLE_COVERAGE:.0%}) - routes other than known kill "
            "combos could not be checked")
    elif routes:
        verdict = "thin"
    else:
        verdict = "none"

    if oracle_ok and unsized:
        basis = "power or toughness" if toughness_matters else "power"
        notes.append(
            f"{len(unsized)} creature(s) have no {basis} in the local card "
            "data, so the count of creatures with 5+ may be low")

    lock = sig["lock"]
    if oracle_ok and len(lock) >= MIN_STAX_CARDS and verdict in ("thin", "none"):
        notes.append(
            f"{len(lock)} lock pieces and no closer that clears its bar - a "
            "lock is not a win route; it still needs one of the nine to end "
            "the game")

    result = WinRoutes(
        verdict=verdict, routes=routes, primary=_primary(routes),
        oracle_coverage=coverage, kill_combos=kills,
        loops_without_outlet=loops, lock_pieces=lock, notes=notes,
        signals={k: len(v) for k, v in sig.items()} | {
            "kill_combos": len(kills), "loops_without_outlet": len(loops),
            "kill_combos_one_card_away": len(one_away),
            "creatures_not_sized": len(unsized)},
    )
    if verdict in ("thin", "none"):
        result.candidates = _candidates(sig, cmd_keys, one_away, routes)
    return result


def _oracle_of_raw(data: dict) -> str:
    from .archetype import _oracle_of
    return _oracle_of(data)


def _wide_route(sig: dict[str, list[str]]) -> Optional[WinRoute]:
    tokens, overruns, anthems = sig["tokens"], sig["overrun"], sig["anthem"]
    closers = list(dict.fromkeys(overruns + anthems))
    pieces = list(dict.fromkeys(closers + tokens))
    if len(tokens) >= WIDE_TOKEN_MAKERS_BAR and (
            overruns or len(anthems) >= WIDE_ANTHEMS_BAR):
        return WinRoute("combat_wide", "present", pieces,
                        strength=len(tokens), bar=WIDE_TOKEN_MAKERS_BAR)
    if len(tokens) >= WIDE_TOKEN_MAKERS_BAR and anthems:
        return WinRoute(
            "combat_wide", "thin", pieces, strength=len(tokens),
            bar=WIDE_TOKEN_MAKERS_BAR,
            note=(f"{len(tokens)} token makers but only {len(anthems)} anthem(s) "
                  f"and no overrun (needs one overrun or {WIDE_ANTHEMS_BAR} anthems)"))
    if len(tokens) >= WIDE_TOKENS_ONLY_THIN:
        return WinRoute(
            "combat_wide", "thin", pieces, strength=len(tokens),
            bar=WIDE_TOKEN_MAKERS_BAR,
            note=(f"{len(tokens)} token makers and no anthem or overrun - "
                  "a wide board with no card that makes it lethal"))
    return None


def _big_route(sig: dict[str, list[str]], commanders: set[str],
               toughness_matters: bool) -> Optional[WinRoute]:
    big = sig["big"]
    closers = list(dict.fromkeys(sig["extra_combat"] + sig["overrun"]))
    strength = _weighted(big, commanders)
    bar = PRESENT_BARS["combat_big"]
    basis = "toughness" if toughness_matters else "power"
    if strength >= bar:
        return WinRoute("combat_big", "present", list(big), strength=strength,
                        bar=bar,
                        note=("sized by toughness (the deck runs a "
                              "toughness-matters card)" if toughness_matters else ""))
    if strength >= BIG_WITH_CLOSER_BAR and closers:
        return WinRoute("combat_big", "present",
                        list(dict.fromkeys(closers + big)), strength=strength,
                        bar=BIG_WITH_CLOSER_BAR)
    if strength >= thin_bar("combat_big"):
        return WinRoute(
            "combat_big", "thin", list(big), strength=strength, bar=bar,
            note=(f"{strength} of {bar} creatures with {basis} 5+ and no "
                  "extra-combat or overrun card"))
    return None


def _combo_route(kills: list[dict], loops: list[dict], commanders: set[str],
                 other_route: bool, oracle_ok: bool) -> Optional[WinRoute]:
    if kills:
        pieces = list(dict.fromkeys(c for k in kills for c in k["cards"]))
        outs = list(dict.fromkeys(o for k in kills for o in k["outlets"]))
        n = len(kills)
        cmd_piece = any(
            c.lower() in commanders or _front(c).lower() in commanders
            for k in kills for c in k["cards"])
        if n >= COMBO_KILLS_BAR or other_route or cmd_piece:
            return WinRoute("combo", "present", pieces, outs, strength=n,
                            bar=COMBO_KILLS_BAR)
        return WinRoute(
            "combo", "thin", pieces, outs, strength=n, bar=COMBO_KILLS_BAR,
            note="one kill combo and no second kill or other route behind it")
    if loops:
        pieces = list(dict.fromkeys(c for k in loops for c in k["cards"]))
        needs = sorted({n for k in loops for n in k["needs"]})
        hint = "; ".join(OUTLET_HINTS.get(n, n) for n in needs[:3])
        if oracle_ok:
            note = (f"engine present, kill not recognised: {len(loops)} loop(s) "
                    "with no outlet this tool recognises - it cannot see the "
                    f"last step (would count: {hint})")
        else:
            note = (f"{len(loops)} loop(s) found, but the card text needed to "
                    "look for an outlet was not readable")
        return WinRoute("combo", "thin", pieces, strength=0,
                        bar=COMBO_KILLS_BAR, note=note)
    return None


def _primary(routes: list[WinRoute]) -> Optional[str]:
    """The route the deck leans on most: a present route before a thin
    one, then the largest margin over its own bar, then reporting order."""
    if not routes:
        return None

    def rank(r: WinRoute) -> tuple:
        margin = (r.strength / r.bar) if r.bar else 0.0
        return (0 if not r.thin else 1, -margin, ROUTE_KINDS.index(r.kind))

    return sorted(routes, key=rank)[0].kind


def _candidates(sig: dict[str, list[str]], commanders: set[str],
                one_away: list[dict], routes: list[WinRoute]) -> list[dict]:
    """What would count, for a human to choose from (FP20-D3: flag only).

    Two kinds of row, nearest first: the deck's own count routes that are
    part-way to a bar (``{"type": "route", ...}``), and kill combos it is
    exactly one card short of (``{"type": "combo", "bracket_floor": n}``
    — the floor the deck would take on, so a caller can hide combo rows
    from a deck whose bracket bars them). ``one_piece_away`` being dense
    (55 of 58 research decks) is why this is a suggestion list and never
    a route.
    """
    from .combo_detection import combo_bracket_floor
    out: list[dict] = []
    for kind, key in (("alt_win", "alt_win"), ("drain", "drain"),
                      ("burn", "burn"), ("poison", "poison"), ("mill", "mill"),
                      ("combat_voltron", "gear"), ("combat_big", "big")):
        have = _weighted(sig[key], commanders)
        bar = PRESENT_BARS[kind]
        if 0 < have < bar:
            out.append({"type": "route", "kind": kind,
                        "label": ROUTE_LABELS[kind], "have": have, "bar": bar,
                        "pieces": list(sig[key][:6]),
                        "text": f"{ROUTE_LABELS[kind]}: {have} of {bar} "
                                f"{ROUTE_NOUNS[kind]}"})
    tokens = len(sig["tokens"])
    wide = next((r for r in routes if r.kind == "combat_wide"), None)
    if tokens and (wide is None or wide.thin):
        out.append({"type": "route", "kind": "combat_wide",
                    "label": ROUTE_LABELS["combat_wide"], "have": tokens,
                    "bar": WIDE_TOKEN_MAKERS_BAR,
                    "pieces": list(sig["tokens"][:6]),
                    "text": (f"{ROUTE_LABELS['combat_wide']}: {tokens} token "
                             f"makers, {len(sig['anthem'])} anthem(s), "
                             f"{len(sig['overrun'])} overrun(s) (needs "
                             f"{WIDE_TOKEN_MAKERS_BAR} makers plus one overrun "
                             f"or {WIDE_ANTHEMS_BAR} anthems)")})
    out.sort(key=lambda c: -(c["have"] / c["bar"]))
    for row in one_away[:5]:
        try:
            floor = combo_bracket_floor(row)
        except Exception:  # noqa: BLE001
            floor = None
        have_cards = [c for c in row["cards"] if c != row["missing"]]
        out.append({"type": "combo", "kind": "combo", "label": "combo",
                    "missing": row["missing"], "have_cards": have_cards,
                    "produces": row["produces"], "bracket_floor": floor,
                    "text": (f"combo: add {row['missing']} to "
                             f"{' + '.join(have_cards)} ({row['produces']})"
                             + (f" - would floor the deck at bracket {floor}"
                                if floor else ""))})
    return out


def detect_win_routes(
    deck_text: str,
    *,
    lookup: Optional[CardLookup] = None,
    combos: Optional[list[dict]] = None,
) -> WinRoutes:
    """Win routes of a ``.dck`` text ([Commander] + [Main]). Never raises:
    a deck that cannot be parsed reads ``unknown``."""
    try:
        commanders, cards = _split_deck(deck_text or "")
        return win_routes_for_cards(commanders, cards, lookup=lookup, combos=combos)
    except Exception as exc:  # noqa: BLE001 — a tile must degrade, not break
        return WinRoutes(verdict="unknown",
                         notes=[f"win-route scan failed: {type(exc).__name__}: {exc}"])


def _split_deck(deck_text: str) -> tuple[list[str], list[str]]:
    from .dck_utils import CARD_LINE_RE
    commanders: list[str] = []
    cards: list[str] = []
    section = ""
    for raw in deck_text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith("[") and s.endswith("]"):
            section = s.lower()
            continue
        if section not in ("[commander]", "[main]"):
            continue
        m = CARD_LINE_RE.match(s)
        if not m:
            continue
        name = m.group(2).strip()
        if name:
            (commanders if section == "[commander]" else cards).append(name)
    return commanders, cards


# --------------------------------------------------------------------------- #
# Wording — one place, shared by the CLI, the tile and the improve flag
# --------------------------------------------------------------------------- #

def summarize(wr: WinRoutes) -> str:
    """One line a pilot can read without knowing this module's vocabulary.

    A ``none`` deck is told "no closer detected" and what would count —
    never "bad deck": precons read ``none`` correctly, and a new user who
    imports one meets this line first.
    """
    present = [ROUTE_LABELS[r.kind] for r in wr.routes if not r.thin]
    thin = [ROUTE_LABELS[r.kind] for r in wr.routes if r.thin]
    if wr.verdict == "present":
        line = "wins by " + ", ".join(present)
        if thin:
            line += " (thin: " + ", ".join(thin) + ")"
        return line
    if wr.verdict == "thin":
        return ("thin: " + ", ".join(thin) + " found, but nothing clears its "
                "bar - one removal or one missing card away from no closer")
    if wr.verdict == "none":
        return ("no closer detected: no combo kill, alternate win, drain, "
                "burn, poison, mill or combat plan found")
    return "unavailable: the deck's card text could not be read"


def candidate_lines(wr: WinRoutes, *, max_bracket: Optional[int] = None,
                    limit: int = 5) -> list[str]:
    """Candidate texts, with combo rows hidden when completing the combo
    would floor the deck above ``max_bracket``."""
    lines: list[str] = []
    for c in wr.candidates:
        if (c.get("type") == "combo" and max_bracket is not None
                and c.get("bracket_floor") and c["bracket_floor"] > max_bracket):
            continue
        lines.append(c["text"])
        if len(lines) >= limit:
            break
    return lines


def improve_flag(wr: WinRoutes, *, max_bracket: Optional[int] = None) -> Optional[str]:
    """The line ``improve`` prints when a deck has no route or only thin
    ones — and ``None`` when there is nothing to flag (``present``, or
    ``unknown``: an outage is not a finding).

    FLAG ONLY (owner decision FP20-D3, 2026-12-20). Adding a win condition
    is the largest identity change a deck can take; until gate G2 passes
    on the owner's own decks this names candidates and adds nothing.
    """
    if wr.verdict not in ("none", "thin"):
        return None
    head = ("no closer detected" if wr.verdict == "none"
            else "win route is thin (" + ", ".join(
                ROUTE_LABELS[r.kind] for r in wr.routes) + ")")
    cands = candidate_lines(wr, max_bracket=max_bracket, limit=4)
    tail = ("; candidates: " + " | ".join(cands)) if cands else \
        "; no near candidates in the current list"
    return (f"[win-routes] {head}{tail}. Nothing was added - choosing a "
            "win condition is yours.")


def protect_pieces(wr: WinRoutes, commanders: Iterable[str] = (),
                   *, max_combos: int = 3, limit: int = 12) -> list[str]:
    """The cards an improver must not cut if the deck is to keep its win.

    The pieces AND OUTLETS of the most popular kill combos, plus any
    alternate-win cards. The outlet is the point: protecting a loop's two
    cards while cutting Impact Tremors as "low impact" leaves the loop
    and deletes the kill. Count routes (drain, voltron, go-wide …) are
    deliberately NOT protected card by card — locking 39 auras would
    freeze a Light-Paws list; their protection is the bar itself.
    Commanders are omitted (they cannot be cut). Capped at ``limit``.
    """
    skip = {str(c).lower() for c in commanders or ()}
    skip |= {_front(str(c)).lower() for c in commanders or ()}
    out: list[str] = []

    def take(name: str) -> None:
        if name.lower() not in skip and _front(name).lower() not in skip \
                and name not in out:
            out.append(name)

    for combo in wr.kill_combos[:max_combos]:
        for card in combo.get("cards", []):
            take(card)
        for card in combo.get("outlets", [])[:2]:
            take(card)
    alt = wr.route("alt_win")
    if alt is not None:
        for card in alt.pieces:
            take(card)
    return out[:limit]


# --------------------------------------------------------------------------- #
# Stated routes — the nine words, read out of a primer
# --------------------------------------------------------------------------- #

_STATED_SOURCES: tuple[tuple[str, str], ...] = (
    ("combo", r"\b(?:infinite|combos?|loops?)\b"),
    ("alt_win", r"\balt(?:ernate|ernative)?[- ]win(?:con|s| condition)?\b"),
    ("drain", r"\b(?:drain(?:s|ing)?|aristocrats?|life ?loss)\b"),
    ("burn", r"\b(?:burn(?:s|ing)?|ping(?:s|ing|ers?)?|direct damage)\b"),
    ("poison", r"\b(?:poison|infect|toxic)\b"),
    ("mill", r"\bmill(?:s|ing)? (?:out |them|opponents|the table|everyone)"
             r"|\bmill (?:win|plan|strategy|deck)\b|\bdeck(?:ing)? (?:them|opponents)\b"),
    ("combat_wide", r"\b(?:go(?:es|ing)?[- ]wide|swarm|token army|overrun)\b"),
    ("combat_voltron", r"\b(?:voltron|commander damage)\b"),
    ("combat_big", r"\b(?:beat ?down|beats|stompy|big creatures|fatties|battlecruiser)\b"),
)
_STATED: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(src, re.IGNORECASE)) for kind, src in _STATED_SOURCES)
_NEGATION = re.compile(
    r"\b(?:no|not|non|never|without|isn't|aren't|doesn't|don't|avoid(?:s|ing)?"
    r"|zero|free of|instead of)\b[^.!?\n]{0,40}$", re.IGNORECASE)


#: A negated mention followed by a restrictive clause is neither a claim
#: nor a disclaimer: "doesn't include any combo pieces THAT don't
#: synergise" (a real primer line) says the deck HAS combo pieces.
_QUALIFIED = re.compile(r"^[^.!?\n]{0,30}\b(?:that|which|unless|except)\b",
                        re.IGNORECASE)


def stated_routes(primer_text: str,
                  ignore_names: Iterable[str] = ()) -> dict[str, list[str]]:
    """Routes a primer NAMES, and routes it DISCLAIMS.

    Returns ``{"stated": [...], "disclaimed": [...]}`` in ``ROUTE_KINDS``
    order. A mention is a disclaimer when a negation word sits in the 40
    characters before it in the same sentence ("no infinite combos",
    "this is not a voltron deck"); a route both named and disclaimed
    counts as stated. ``ignore_names`` are card names removed before
    matching — "Zimone, Infinite Analyst" and "Elsha of the Infinite"
    are commanders, not claims of a combo. Stated routes steer ATTENTION
    only — a primer that says "combo" makes the tool look for one; it
    does not make one exist.
    """
    text = primer_text or ""
    for name in ignore_names or ():
        for part in dict.fromkeys((str(name), _front(str(name)))):
            if part:
                text = re.sub(re.escape(part), " ", text, flags=re.IGNORECASE)
    stated: set[str] = set()
    disclaimed: set[str] = set()
    for kind, rx in _STATED:
        for m in rx.finditer(text):
            before = text[max(0, m.start() - 60):m.start()]
            before = re.split(r"[.!?\n]", before)[-1]
            if not _NEGATION.search(before):
                stated.add(kind)
            elif not _QUALIFIED.search(text[m.end():m.end() + 40]):
                disclaimed.add(kind)
    disclaimed -= stated
    return {"stated": [k for k in ROUTE_KINDS if k in stated],
            "disclaimed": [k for k in ROUTE_KINDS if k in disclaimed]}


def compare_stated(wr: WinRoutes, primer_text: str,
                   ignore_names: Iterable[str] = ()) -> dict:
    """Stated vs detected — the cross-check ``adopt`` prints.

    ``missing`` (the primer names a route the cards do not show) is the
    highest-value line: "primer says combo; no combo found in the 99".
    ``contradicted`` is a detected, non-thin route the primer disclaims.
    """
    s = stated_routes(primer_text, ignore_names)
    detected = wr.kinds()
    solid = wr.kinds(include_thin=False)
    return {
        "stated": s["stated"], "disclaimed": s["disclaimed"],
        "detected": detected,
        "agreed": [k for k in s["stated"] if k in detected],
        "missing": [k for k in s["stated"] if k not in detected],
        "contradicted": [k for k in s["disclaimed"] if k in solid],
    }


# --------------------------------------------------------------------------- #
# CLI — `commander win-routes`
# --------------------------------------------------------------------------- #

def format_report(name: str, wr: WinRoutes, *, max_bracket: Optional[int] = None,
                  verbose: bool = False) -> str:
    lines = [f"{name}", f"  verdict: {wr.verdict}", f"  {wr.summary}"]
    for r in wr.routes:
        mark = "present" if not r.thin else "thin   "
        shown = r.pieces if verbose else r.pieces[:6]
        more = "" if verbose or len(r.pieces) <= 6 else f" +{len(r.pieces) - 6} more"
        line = (f"  [{mark}] {ROUTE_LABELS[r.kind]}"
                + (f" ({r.strength}/{r.bar})" if r.bar else "")
                + ": " + ", ".join(shown) + more)
        lines.append(line)
        if r.outlets:
            lines.append("            outlets: " + ", ".join(
                r.outlets if verbose else r.outlets[:6]))
        if r.note:
            lines.append("            " + r.note)
    if wr.primary:
        lines.append(f"  primary: {ROUTE_LABELS[wr.primary]}")
    for note in wr.notes:
        lines.append(f"  note: {note}")
    if wr.verdict in ("none", "thin"):
        cands = candidate_lines(wr, max_bracket=max_bracket)
        if cands:
            lines.append("  what would count (nothing is added for you):")
            lines.extend(f"    - {c}" for c in cands)
    if wr.verdict != "unknown":
        lines.append(f"  card text read for {wr.oracle_coverage:.0%} of the deck")
    return "\n".join(lines)


def _bracket_from_name(name: str) -> Optional[int]:
    m = re.search(r"\[B([1-5])\]", name)
    return int(m.group(1)) if m else None


def main(argv: Optional[list[str]] = None) -> int:
    """``commander win-routes <deck.dck | directory> [...]``.

    Exit code 0 always for a readable input (a ``none`` verdict is a
    finding, not an error); 2 for no readable deck. ``--fail-on-none``
    turns a ``none`` verdict into exit 1 — that is gate G2's check when
    pointed at a directory of decks the owner considers finished.
    """
    import argparse
    import json
    from pathlib import Path

    p = argparse.ArgumentParser(
        prog="commander-win-routes",
        description=("How does each deck end the game? Reports the win routes "
                     "found (combo, alternate win, drain, burn, poison, mill, "
                     "go-wide, voltron, big creatures) as present / thin / none. "
                     "Reads card text from the local Scryfall cache; nothing "
                     "is fetched unless --fetch is given, and nothing is ever "
                     "changed in the deck."))
    p.add_argument("paths", nargs="+", help=".dck files or directories of them")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--verbose", "-v", action="store_true",
                   help="list every route piece instead of the first six")
    p.add_argument("--fetch", action="store_true",
                   help="look up uncached cards on Scryfall (network)")
    p.add_argument("--fail-on-none", action="store_true",
                   help="exit 1 if any deck reads 'none' (gate G2)")
    args = p.parse_args(argv)

    lookup: Optional[CardLookup] = None
    if args.fetch:
        def lookup(name: str) -> Optional[dict]:  # noqa: F811
            from .scryfall_client import lookup_card
            try:
                return lookup_card(name)
            except Exception:  # noqa: BLE001
                return None

    decks: list[Path] = []
    for raw in args.paths:
        path = Path(raw)
        if path.is_dir():
            decks.extend(list_deck_files(path))
        elif path.is_file():
            decks.append(path)
        else:
            print(f"not found: {raw}")
    if not decks:
        print("no .dck files to read")
        return 2

    results: list[tuple[Path, WinRoutes]] = []
    for deck in decks:
        try:
            text = deck.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            print(f"cannot read {deck}: {exc}")
            continue
        results.append((deck, detect_win_routes(text, lookup=lookup)))
    if not results:
        return 2

    if args.json:
        print(json.dumps({str(d): wr.to_dict() for d, wr in results}, indent=1))
    else:
        for deck, wr in results:
            print(format_report(deck.name, wr,
                                max_bracket=_bracket_from_name(deck.name),
                                verbose=args.verbose))
            print()
        if len(results) > 1:
            tally = {v: sum(1 for _d, w in results if w.verdict == v)
                     for v in VERDICTS}
            print(f"{len(results)} decks: " + ", ".join(
                f"{n} {v}" for v, n in tally.items()))
            for v in ("none", "unknown"):
                names = [d.name for d, w in results if w.verdict == v]
                if names:
                    print(f"  {v}: " + "; ".join(names))
        if any(w.verdict == "unknown" for _d, w in results) and not args.fetch:
            print("Some decks read 'unknown': their cards are not in the local "
                  "Scryfall cache. Re-run with --fetch, or run "
                  "`commander oracle-refresh` first.")
    if args.fail_on_none and any(w.verdict == "none" for _d, w in results):
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
