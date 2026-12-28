"""Code-enforced checks from the owner's swap process (steps 3 to 6).

2026-12-26. ``data/swap_process.yaml`` (loaded by ``swap_process``) asks
for twelve steps on every swap. Some of them can be decided from a
decklist plus oracle text, and are enforced here as guards that REFUSE a
swap before any simulation runs, exactly like ``user_guards`` (which
calls this module from its pipeline). The rest need judgement and reach
the advisor as text only. Nothing here pretends to check those.

  enforced in code (``CODE_ENFORCED``), each its own guard id
    category_floor    step 4: a cut that drops a role count below its
                      floor (ramp 8, draw 10, removal 8, wipes 2,
                      graveyard hate 1, and since the owner's decision
                      of 2026-12-26 lands 35). A swap is refused only
                      when the card going out has the role, the card
                      coming in does not, and the count after the swap
                      is below the floor; so a deck already below a
                      floor may still swap like for like (land for
                      land), and may not get worse. ``names`` must hold
                      one entry per COPY: lands are mostly basics.
    fixing_rock       step 5 rule 1: a mana rock of mana value <= 2 in a
                      3+ colour deck may leave only for ramp, and only
                      while ramp stays >= 10. Sol Ring and Arcane Signet
                      are mana rocks here (the owner's "fixing rock";
                      his Sol Ring case is the reason this rule exists).
    multi_role_cut    step 5 rule 3: a card with 2+ role tags may not
                      leave for a card with fewer than 2.
    engine_cut        step 5 rule 4: never cut an engine card. Engine =
                      ``commander_reading`` tier engine or feeder, or a
                      repeatable payoff for what the commander produces
                      (the file's "makes, uses, or triggers the
                      commander's resource").
    legend_rule_copy  step 6 trap ``legend_rule_on_copy_effects``: an add
                      that copies a creature without dropping the
                      legendary supertype, in a deck whose commander is a
                      legendary creature and with no "legend rule doesn't
                      apply" permanent.

  already enforced by ``user_guards`` (``REUSED``)
    step 5 land-for-spell -> no_land_for_spell, step 5 protected cards
    -> protected_cards, step 6 breaks_deck_rules -> bracket_legal and
    combo_check. Not duplicated here.

  advisor prompt only (``ADVISOR_ONLY``): see the tuple below.

NEVER GUESS. Every check reads card data through an injected lookup
(default: the local oracle snapshots, never the network). When a card a
check needs cannot be read, the check does not refuse and does not pass
silently either: it files a "not checked" note naming the card. A role
count with unreadable cards in it refuses only when the deck would be
below the floor even if every unreadable card had that role.

BRACKET-FORCED CUTS. A cut that removes a Game Changer from a deck that
breaks its bracket's Game Changer limits is the owner's ``bracket_legal``
guard at work. The three "never cut this card" rules (fixing_rock,
multi_role_cut, engine_cut) are not applied to such a cut, so they can
never refuse the swap that makes a deck legal; the category floor still
is (pick a replacement of the same role). A note says so.

The same holds, since 2026-12-26, for a cut that removes one piece of a
two-card combo the deck's bracket forbids. The owner's first real run of
``scripts/apply_bracket_swaps.py`` refused Hellkite Charger -> Thundermaw
Hellkite in his Bracket 3 Ur-Dragon deck ("never cut an engine piece")
although the cut exists to break Old Gnawbone + Hellkite Charger, and the
same for Phyrexian Altar (Gravecrawler + Phyrexian Altar). The combo must
be detected in the deck before the cut (the detection the bracket floor
uses, including Spellbook's required extra piece) and be gone after the
swap. The note names the combo and says the other piece could go instead.

"Two-card" means two cards in all (2026-12-27, tool reading, owner not yet asked): a pair
that needs a third card from the deck (Hullbreaker Horror + Sol Ring with
The Underworld Cookbook) is a three-card combo
(``combo_detection.combo_piece_count``). Bracket 3 does not forbid it, so
cutting one of its pieces is an ordinary cut and the engine rule applies.

STYLE. Every reason and note goes through ``swap_process.plain``.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Callable, Iterable, Optional

from .collection import match_key
from .swap_process import FLOOR_CATEGORY_TAG, SwapProcess, plain, protection_rule_id

CODE_ENFORCED = ("category_floor", "fixing_rock", "multi_role_cut",
                 "engine_cut", "legend_rule_copy")
#: Spec item -> the existing ``user_guards`` guard that enforces it.
REUSED = {"land_for_spell": "no_land_for_spell", "protected_cards": "protected_cards",
          "breaks_deck_rules": "bracket_legal"}
ADVISOR_ONLY = (
    "load_commander", "read_cards", "bad_interaction_with_commander_trigger",
    "gives_opponents_resources", "exact_trigger_condition_met_in_practice",
    "value_math", "quadrant_theory", "data_filter", "bracket_ownership_price",
    "verdict",
)

Lookup = Callable[[str], Optional[dict]]


@dataclass(frozen=True)
class NotChecked:
    """A check that could not be made for one swap, and why."""
    guard: str
    add: Optional[str]
    cut: Optional[str]
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


def default_lookup(name: str) -> Optional[dict]:
    """Local oracle snapshots only (the propose loop must not hang)."""
    try:
        from .scryfall_client import lookup_card
        return lookup_card(name, cache_only=True)
    except Exception:  # noqa: BLE001 - a broken cache must not break a propose
        return None


# ---------------------------------------------------------------------------
# Reading one card
# ---------------------------------------------------------------------------

# 2026-12-28: a double-faced, split or adventure card can come from
# Scryfall with NO top-level ``oracle_text`` (and sometimes no top-level
# ``type_line``): the text lives in ``card_faces``. Read from the top
# level alone, such a card had no roles at all, so cutting it broke no
# floor and it was never a fixing rock or an engine piece. Every reader
# below goes through ``face_readings``.

def _faces(card: dict) -> list[dict]:
    faces = card.get("card_faces")
    return [f for f in faces if isinstance(f, dict)] if isinstance(faces, list) else []


def face_readings(card: dict) -> Optional[list[tuple[str, str]]]:
    """``[(oracle_text, type_line), ...]`` for the card, or None when its
    text cannot be read at all.

    A top-level ``oracle_text`` is one reading (an empty string is a
    real answer: a vanilla creature). Without it, each face that carries
    an ``oracle_text`` is a reading with its own type line. Neither:
    None, which callers must report as "not checked".
    """
    top = card.get("oracle_text")
    faces = [(str(f["oracle_text"]), str(f.get("type_line") or ""))
             for f in _faces(card) if f.get("oracle_text") is not None]
    # An empty top-level string beside faces that do carry text is a
    # card stored without its merged text, not a vanilla card.
    if top is not None and (str(top).strip() or not any(t.strip() for t, _ in faces)):
        return [(str(top), str(card.get("type_line") or ""))]
    return faces or None


def text_readable(card: Optional[dict]) -> bool:
    return bool(card) and face_readings(card) is not None


def merged_card(card: Optional[dict]) -> Optional[dict]:
    """``card`` with ``oracle_text`` / ``type_line`` filled from its faces
    when the top level has none (faces joined the way the capture lane
    writes them), for readers that only know the top-level fields."""
    if not card or str(card.get("oracle_text") or "").strip():
        return card
    readings = face_readings(card)
    if readings is None:
        return card
    out = dict(card)
    out["oracle_text"] = "\n//\n".join(text for text, _ in readings)
    if not out.get("type_line"):
        out["type_line"] = " // ".join(t for _, t in readings if t)
    return out


def _type_line(card: dict) -> str:
    top = card.get("type_line")
    if top:
        return str(top)
    return " // ".join(str(f.get("type_line") or "") for f in _faces(card)
                       if f.get("type_line"))


def _front_type(card: dict) -> str:
    return _type_line(card).split("//")[0].strip().lower()


def _text(card: dict) -> str:
    """All readable text of the card, lowercased ('' when none)."""
    return "\n//\n".join(text for text, _ in face_readings(card) or []).lower()


def _front_text(card: dict) -> str:
    readings = face_readings(card)
    return readings[0][0].lower() if readings else ""


def _spell_readings(card: dict) -> list[tuple[str, str]]:
    """The readings whose face is not a land (a land back face is under
    the land rules, not a role of the spell on the front)."""
    readings = face_readings(card) or []
    if len(readings) == 1:
        return readings
    return [(text, types) for text, types in readings
            if "land" not in types.split("//")[0].lower()]


def is_land_card(card: dict) -> bool:
    return "land" in _front_type(card)


_MANA_ABILITY = re.compile(r"\{t\}[^:\n]*:\s*add\b")


def is_mana_rock(card: dict) -> bool:
    """A noncreature, nonland artifact with a tap-for-mana ability: Sol
    Ring, Arcane Signet, Mind Stone, Talismans, Mox Amber."""
    types = _front_type(card)
    return ("artifact" in types and "creature" not in types and "land" not in types
            and bool(_MANA_ABILITY.search(_front_text(card))))


_ANY_COLOUR = re.compile(r"\badd [^.\n]*mana of any (?:one )?colou?r")
_TWO_SYMBOLS = re.compile(r"\badd \{([wubrg])\}(?:,? or | or )\{([wubrg])\}")
_BASIC_SEARCH = re.compile(r"search your library for [^.\n]*basic land cards?")


def is_fixing(card: dict) -> bool:
    """Makes coloured mana of more than one colour, or fetches any basic
    land. Reads Scryfall's ``produced_mana`` when present."""
    if is_land_card(card):
        return False
    produced = card.get("produced_mana")
    # ``produced_mana`` covers every face: with a land on the back it
    # says what the LAND makes, so there the faces' text decides.
    has_land_face = any("land" in str(f.get("type_line") or "").lower()
                        for f in _faces(card))
    if (not has_land_face and isinstance(produced, list)
            and len({p for p in produced if p in "WUBRG"}) >= 2):
        return True
    return any(_ANY_COLOUR.search(text) or _TWO_SYMBOLS.search(text)
               or _BASIC_SEARCH.search(text)
               for text in (t.lower() for t, _ in _spell_readings(card)))


def mana_value(card: dict) -> Optional[float]:
    for key in ("cmc", "mana_value"):
        try:
            if card.get(key) is not None:
                return float(card[key])
        except (TypeError, ValueError):
            pass
    return None


_SECONDARY_MIN_SCORE = 50
_PLAN_ROLES = ("finisher", "win_condition")


def role_tags(card: Optional[dict], *, engine: bool = False) -> Optional[frozenset[str]]:
    """The spec's role tags for one card, or None when it cannot be read.

    Built from the repo's own classifiers, not new patterns:
      * the primary ``staples.role_bucket`` (ramp / draw / removal / wipe /
        protection; finisher and win_condition read as ``plan``);
      * any other ``staples`` role pattern of score >= 50 (a strong
        signal), so a card that draws AND ramps carries both;
      * ``fixing`` (``is_fixing``) and ``graveyard_hate``
        (``interaction.oracle_categories``);
      * ``engine`` when the caller's commander reading says so.

    A land is tagged ``land`` only: the land rules (agreed count, land
    for land) govern lands, so a dual is never a "multi-role" cut.

    A card whose text lives in ``card_faces`` is read face by face (each
    nonland face with its own type line) and carries the roles of every
    face. A card with no readable text at all is None ("not checked"),
    never an empty role set.
    """
    if not card:
        return None
    if is_land_card(card):
        return frozenset({"land"})
    if face_readings(card) is None:
        return None
    from . import staples
    from .interaction import oracle_categories
    tags: set[str] = set()
    for oracle, type_line in _spell_readings(card):
        text, types = oracle.lower(), type_line.split("//")[0].strip().lower()
        primary = staples.role_bucket(oracle, type_line)
        if primary in _PLAN_ROLES:
            tags.add("plan")
        elif primary in ("ramp", "draw", "removal", "wipe", "protection"):
            tags.add(primary)
        for role, patterns in staples._ROLE_PATTERNS_COMPILED:
            if role not in ("ramp", "draw", "removal", "wipe", "protection"):
                continue
            for pattern, type_req, score in patterns:
                if score >= _SECONDARY_MIN_SCORE and (not type_req or type_req in types) \
                        and pattern.search(text) and not staples.looting_skips(
                            role, pattern, oracle, type_line):
                    tags.add(role)
                    break
        if "graveyard_hate" in oracle_categories(oracle, type_line):
            tags.add("graveyard_hate")
    if is_fixing(card):
        tags.add("fixing")
    if engine:
        tags.add("engine")
    return frozenset(tags)


# ---------------------------------------------------------------------------
# Legend rule on copy effects (step 6)
# ---------------------------------------------------------------------------

_COPY = re.compile(
    r"\b(?:enters? as a copy of|tokens? that'?s? (?:is )?a copy of|tokens? that are copies of"
    r"|becomes? a copy of)\s+(?P<obj>[^.\n]*)")
_ESCAPE = re.compile(r"(?:isn't|aren't|is not|are not) legendary|nonlegendary")
_LEGEND_OFF = re.compile(r"\"?legend rule\"? doesn't apply")


def copy_keeps_legendary(card: dict) -> Optional[str]:
    """The copy clause of ``card`` when it can copy one of YOUR creatures
    (so your legendary commander) and keeps the legendary supertype;
    None otherwise."""
    text = _text(card)
    if _LEGEND_OFF.search(text):
        return None
    for m in _COPY.finditer(text):
        obj = m.group("obj")
        if "creature" not in obj or _ESCAPE.search(obj):
            continue
        if "opponent controls" in obj or "you don't control" in obj:
            continue
        sentence = text[m.start():].split(".")[0]
        if _ESCAPE.search(text[m.start():]):
            continue
        return sentence
    return None


def turns_legend_rule_off(card: Optional[dict]) -> bool:
    return text_readable(card) and bool(_LEGEND_OFF.search(_text(card)))


# ---------------------------------------------------------------------------
# The deck being changed
# ---------------------------------------------------------------------------

def _fixing_rule_numbers(spec: SwapProcess) -> Optional[tuple[float, int, int]]:
    """(max mana value, min colours, ramp needed) from the owner's own
    step-5 rule text, so an edit to his numbers reaches the check."""
    for rule in spec.protections:
        if protection_rule_id(rule) != "fixing_rock":
            continue
        mv = re.search(r"mana_value\s*<=\s*(\d+)", rule)
        cols = re.search(r"colou?rs\s*>=\s*(\d+)", rule)
        ramp = re.search(r"ramp_after\s*<\s*(\d+)", rule)
        if mv and cols and ramp:
            return float(mv.group(1)), int(cols.group(1)), int(ramp.group(1))
    return None


class SpecChecker:
    """Steps 4 to 6 against one deck, one swap at a time.

    ``commanders`` are the deck's [Commander] names. Card data is read
    once per name through ``lookup`` and cached for the batch.
    """

    def __init__(self, spec: SwapProcess, commanders: Iterable[str], *,
                 bracket: Optional[int] = None, lookup: Optional[Lookup] = None,
                 game_changers: Optional[Iterable[str]] = None,
                 combos: Optional[list[dict]] = None):
        from . import commander_reading as cr
        self.spec = spec
        self.bracket = bracket
        self._lookup = lookup or default_lookup
        self._cards: dict[str, Optional[dict]] = {}
        #: ``tags`` answers, by the name as asked (see ``tags``).
        self._tags: dict[str, Optional[frozenset[str]]] = {}
        self.commanders = [c for c in commanders if c]
        self._readings = []
        for name in self.commanders:
            self._readings.append(cr.read_commander(merged_card(self.card(name)), name))
        self.commander_understood = bool(self._readings) and all(
            r.understood for r in self._readings)
        colours: Optional[set[str]] = set()
        for name in self.commanders:
            card = self.card(name)
            ci = (card or {}).get("color_identity")
            if not isinstance(ci, list):
                colours = None
                break
            colours |= set(ci)
        self.colours = colours if self.commanders else None
        self.legendary_commander = next(
            (n for n in self.commanders
             if self.card(n) and "legendary" in _front_type(self.card(n))
             and "creature" in _front_type(self.card(n))), None)
        self.fixing_rule = _fixing_rule_numbers(spec)
        self.multi_role_rule = any(protection_rule_id(r) == "multi_role" for r in spec.protections)
        self.engine_rule = any(protection_rule_id(r) == "engine" for r in spec.protections)
        self.legend_trap = "legend_rule_on_copy_effects" in spec.trap_checks
        self._gc = {match_key(g) for g in game_changers} if game_changers is not None else None
        #: Combo rows for the forbidden-combo exemption; None = the
        #: detector's own offline data.
        self._combos = combos

    # -- card facts ----------------------------------------------------------
    def card(self, name: str) -> Optional[dict]:
        key = match_key(name)
        if key not in self._cards:
            try:
                self._cards[key] = self._lookup(name)
            except Exception:  # noqa: BLE001
                self._cards[key] = None
        return self._cards[key]

    def engine_note(self, name: str) -> Optional[str]:
        """Why ``name`` is an engine card for the commander, or None.
        Only meaningful when ``commander_understood``."""
        from . import commander_reading as cr
        card = merged_card(self.card(name))
        if not text_readable(card) or not self.commander_understood:
            return None
        for cmd in self._readings:
            reading = cr.read_card(card, cmd, name)
            if reading.tier in ("engine", "feeder"):
                rel = next((r for r in reading.relations if not r.body_only), None)
                return f"{reading.tier} for {cmd.name}" + (f": {rel.note}" if rel else "")
            payoff = next((r for r in reading.relations if r.kind == "payoff"
                           and r.repeatable and not r.body_only), None)
            if payoff:
                return f"uses {cmd.name}'s resource: {payoff.note}"
        return None

    def tags(self, name: str) -> Optional[frozenset[str]]:
        """Role tags for ``name``, read once per name for the batch.

        ``count`` asks for the tags of every card in the deck once per
        category floor per swap, so the same ~100 names come round
        dozens of times. The answer depends only on the name, this
        checker's own card cache and its commander readings, all fixed
        once the checker is built, so it is kept on the instance. The
        value is a frozenset (or None) and cannot be changed by a caller.
        """
        try:
            return self._tags[name]
        except KeyError:
            tags = self._tags[name] = self._tags_uncached(name)
            return tags

    def _tags_uncached(self, name: str) -> Optional[frozenset[str]]:
        card = self.card(name)
        if card is None:
            from .staples import is_basic_land
            return frozenset({"land"}) if is_basic_land(name) else None
        engine = self.commander_understood and self.engine_note(name) is not None
        return role_tags(card, engine=engine)

    def count(self, tag: str, names: Iterable[str]) -> tuple[int, int]:
        """(cards known to carry ``tag``, cards whose roles are unreadable)."""
        known = unknown = 0
        for n in names:
            t = self.tags(n)
            if t is None:
                unknown += 1
            elif tag in t:
                known += 1
        return known, unknown

    def _bracket_forced(self, names: list[str], cut: str) -> bool:
        from . import bracket_rules
        if self._gc is None or self.bracket is None or match_key(cut) not in self._gc:
            return False
        have = [n for n in names if match_key(n) in self._gc]
        return bool(bracket_rules.game_changer_violations(self.bracket, have))

    def _forbidden_two_card_combos(self, names: list[str]) -> dict[frozenset, dict]:
        """Two-card combos in ``names`` that ``self.bracket`` bars, keyed
        by their lowercased card pair. Same detection as the bracket
        floor (``combo_detection``), with this checker's card lookup for
        Spellbook's required extra piece. Never raises."""
        if self.bracket is None:
            return {}
        try:
            from .combo_detection import (
                combo_bracket_floor, detect_combos_in_deck, is_two_card_combo)
            text = "[Main]\n" + "\n".join(f"1 {n}" for n in names) + "\n"
            out: dict[frozenset, dict] = {}
            for combo in detect_combos_in_deck(text, self._combos, lookup=self.card):
                cards = combo.get("cards") or []
                if is_two_card_combo(combo) and combo_bracket_floor(combo) > self.bracket:
                    out.setdefault(frozenset(match_key(c) for c in cards), combo)
            return out
        except Exception:  # noqa: BLE001 - no combo data: no exemption
            return {}

    def _combo_forced(self, names: list[str], after: list[str], cut: str) -> list[dict]:
        """The forbidden two-card combos this cut breaks: present before
        the cut, holding ``cut``, and gone after the swap."""
        key = match_key(cut)
        before = {pair: c for pair, c in self._forbidden_two_card_combos(names).items()
                  if key in pair}
        if not before:
            return []
        still = self._forbidden_two_card_combos(after)
        return [c for pair, c in before.items() if pair not in still]

    # -- the checks ----------------------------------------------------------
    def check(self, names: list[str], add: str, cut: str,
              guards: Iterable[str] = CODE_ENFORCED) -> tuple[list, list[NotChecked]]:
        """``(refusals, not_checked)`` for one swap against ``names`` (the
        deck before the swap, commander included, one entry per copy so
        that the land floor counts every basic). Refusals are
        ``user_guards.Refusal``."""
        from .user_guards import Refusal
        guards = frozenset(guards)
        refusals: list[Refusal] = []
        notes: list[NotChecked] = []

        def refuse(guard: str, why: str) -> None:
            refusals.append(Refusal(guard, add, cut, plain(why)))

        def note(guard: str, why: str) -> None:
            notes.append(NotChecked(guard, add, cut, plain(why)))

        after = list(names)
        key = match_key(cut)
        for i, n in enumerate(after):
            if match_key(n) == key:
                del after[i]
                break
        after.append(add)
        cut_tags, add_tags = self.tags(cut), self.tags(add)
        forced = self._bracket_forced(names, cut)
        if forced:
            note("bracket_forced", f"{cut} leaves to bring the deck within Bracket "
                 f"{self.bracket}; fixing_rock, multi_role_cut and engine_cut are not "
                 f"applied to this cut")
        else:
            broken = self._combo_forced(names, after, cut)
            if broken:
                forced = True
                parts = []
                for combo in broken:
                    cards = list(combo.get("cards") or [])
                    other = next((c for c in cards if match_key(c) != key), "the other piece")
                    # Never suggest cutting Sol Ring (the owner's rule) or any
                    # other universal staple: there the note names no
                    # alternative cut.
                    from .staples import is_universal_staple
                    if is_universal_staple(other):
                        parts.append(" + ".join(cards))
                    else:
                        parts.append(f"{' + '.join(cards)} (cutting {other} instead "
                                     f"would break it too)")
                note("bracket_forced",
                     f"{cut} leaves to break the two-card combo "
                     f"{'; '.join(parts)}, which Bracket {self.bracket} does not allow; "
                     f"fixing_rock, multi_role_cut and engine_cut are not applied to "
                     f"this cut")

        if "category_floor" in guards:
            if cut_tags is None:
                note("category_floor", f"roles of {cut} could not be read (not in the "
                     f"local oracle cache); category floors not checked")
            else:
                for cat, floor in self.spec.floors.items():
                    tag = FLOOR_CATEGORY_TAG[cat]
                    if tag not in cut_tags or (add_tags and tag in add_tags):
                        continue
                    known, unknown = self.count(tag, after)
                    if known >= floor:
                        continue
                    target = self.spec.targets.get(cat)
                    if known + unknown < floor:
                        # Lands are counted the way the health grade and
                        # the build shape line count them: by front face,
                        # one per copy.
                        how = (" (lands are counted by front face; a spell-front "
                               "MDFC land is not counted)" if tag == "land" else "")
                        refuse("category_floor",
                               f"{cut} is {'a land' if tag == 'land' else tag}; cutting "
                               f"it for {add} leaves {cat} at {known}, below the floor "
                               f"of {floor} (target {target}){how}")
                    else:
                        note("category_floor",
                             f"{cat} after cutting {cut}: {known} known plus {unknown} "
                             f"card(s) whose roles could not be read; floor {floor} not checked")

        if "fixing_rock" in guards and self.fixing_rule and not forced:
            mv_max, min_cols, ramp_need = self.fixing_rule
            card = self.card(cut)
            if not text_readable(card):
                note("fixing_rock", f"{cut} could not be read; fixing rock rule not checked")
            elif is_mana_rock(card):
                mv = mana_value(card)
                if mv is None:
                    note("fixing_rock", f"mana value of {cut} unknown; fixing rock rule not checked")
                elif mv <= mv_max:
                    if self.colours is None:
                        note("fixing_rock", "commander colour identity unknown; fixing rock "
                             "rule not checked")
                    elif len(self.colours) >= min_cols:
                        n_col = len(self.colours)
                        if add_tags is None:
                            note("fixing_rock", f"roles of {add} could not be read; fixing "
                                 f"rock rule not checked")
                        elif "ramp" not in add_tags:
                            refuse("fixing_rock",
                                   f"{cut} is a fixing rock (mana value {mv:g}) in a "
                                   f"{n_col}-colour deck, and {add} is not ramp")
                        else:
                            known, unknown = self.count("ramp", after)
                            if known < ramp_need:
                                if known + unknown < ramp_need:
                                    refuse("fixing_rock",
                                           f"{cut} is a fixing rock (mana value {mv:g}) in a "
                                           f"{n_col}-colour deck; after the swap ramp is "
                                           f"{known}, below {ramp_need}")
                                else:
                                    note("fixing_rock", f"ramp after cutting {cut}: {known} "
                                         f"known plus {unknown} unreadable; not checked")

        if "multi_role_cut" in guards and self.multi_role_rule and not forced:
            if cut_tags is not None and len(cut_tags) >= 2:
                if add_tags is None:
                    note("multi_role_cut", f"roles of {add} could not be read; multi-role "
                         f"rule not checked")
                elif len(add_tags) < 2:
                    refuse("multi_role_cut",
                           f"{cut} has {len(cut_tags)} roles ({', '.join(sorted(cut_tags))}) "
                           f"and {add} has {len(add_tags)} "
                           f"({', '.join(sorted(add_tags)) or 'none read'})")
            elif cut_tags is None:
                note("multi_role_cut", f"roles of {cut} could not be read; multi-role "
                     f"rule not checked")

        if "engine_cut" in guards and self.engine_rule and not forced:
            if not self.commander_understood:
                note("engine_cut", "the commander's text could not be read; engine "
                     "rule not checked")
            elif not text_readable(self.card(cut)):
                note("engine_cut", f"{cut} could not be read; engine rule not checked")
            else:
                why = self.engine_note(cut)
                if why:
                    refuse("engine_cut", f"{cut} is an engine card ({why}); never cut an "
                           f"engine piece")

        if "legend_rule_copy" in guards and self.legend_trap and self.legendary_commander:
            card = self.card(add)
            if not text_readable(card):
                note("legend_rule_copy", f"{add} could not be read; legend rule trap "
                     f"not checked")
            elif not any(turns_legend_rule_off(self.card(n)) for n in after):
                clause = copy_keeps_legendary(card)
                if clause:
                    refuse("legend_rule_copy",
                           f"{add} copies a creature and the copy stays legendary "
                           f"(\"{clause}\"); copying {self.legendary_commander} makes you "
                           f"put one of the two into the graveyard (legend rule)")
        return refusals, notes
