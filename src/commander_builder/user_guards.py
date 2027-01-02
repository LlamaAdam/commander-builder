"""The deck owner's guards, enforced on swap pairs.

2026-12-19 (handoff task 1). ``data/user_rules.yaml`` lists seven
guards: rules that REFUSE a swap before any simulation runs. Four of
them can be checked from a decklist and are enforced here; three need a
reading of the cards that code cannot do and reach the advisor as
prompt text only (``user_rules.advisor_block``). Nothing here pretends
to check those three.

  enforced in code (``CODE_ENFORCED``)
    bracket_legal      delegated to ``_proposer_filters.enforce_bracket_caps``
                       (which reads ``bracket_rules``) against the deck as
                       it stands after the cut — the bracket table is not
                       re-encoded here.
    no_land_for_spell  a land may leave only for another land. Cutting a
                       land for a spell is refused. The owner's "unless
                       the land count is genuinely too high" exception
                       needs a judgement about curve and ramp, so it is
                       NOT automated: the default stays "never cut a
                       land for a spell", and that exception is his to
                       make by hand (a hand-edited deck and a ledger row).
    protected_cards    the existing ``Protect=`` / ``--protect-from``
                       list, compared with ``collection.match_key``.
    combo_check        ``combo_detection`` over the FULL post-swap deck
                       (commander included, so commander + one card
                       counts). A game-ending two-card combo that the
                       swap introduces is refused below the bracket that
                       permits it (B1-B3 under the 2026-12-14 rules).

  advisor prompt only (``ADVISOR_ONLY``)
    no_gift_removal, no_sidegrades, engine_pieces

  the owner's swap process (2026-12-26, ``data/swap_process.yaml``)
    ``SPEC_GUARDS`` (category_floor, fixing_rock, multi_role_cut,
    engine_cut, legend_rule_copy) run in the same pipeline, after the four
    above, through ``swap_process_guards.SpecChecker``. They read oracle
    text through ``card_lookup`` (default: the local snapshots only) and
    file a "not checked" note, never a guess, when a card cannot be read
    (``GuardOutcome.not_checked``). ``DEFAULT_GUARDS`` is all nine.

WHY PAIRS. The rules speak about a swap — one card in, one card out —
and two of the guards (land-for-land, the post-swap combo check) are
only defined on a pair. The proposer's lists are index-paired at apply
time, so ``filter_swaps`` works on the same pairing and returns lists
that are still index-aligned.

  standing guards (2026-12-31, ``STANDING_GUARDS``)
    ``sol_ring`` (Sol Ring, Arcane Signet and Command Tower are never
    cut: ``staples.PROTECTED_STAPLES``) and the three questions of
    ``swap_legality`` about the card coming in: ``unknown_card`` (the
    name resolves to a real card), ``banned`` (not on the Commander ban
    list) and ``off_colour`` (inside the commander's colour identity).
    They are not selectable: they run whatever ``guards`` is, because
    they are what makes a deck legal, and the deck writer is the one
    place every path into a deck file passes.

A SIM GAIN NEVER OVERRIDES A GUARD (the owner's ``sim_is_not_the_table``
rule). That holds structurally: nothing in this module accepts a
simulation result, and the proposer calls it before any sim is run and
again when the deck file is written.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Callable, Iterable, Optional

from .collection import match_key
from .staples import is_protected_staple, protected_staple_reason

CODE_ENFORCED = ("bracket_legal", "no_land_for_spell", "protected_cards", "combo_check")
ADVISOR_ONLY = ("no_gift_removal", "no_sidegrades", "engine_pieces")
#: Guards from the owner's swap process file (``swap_process_guards``).
SPEC_GUARDS = ("category_floor", "fixing_rock", "multi_role_cut",
               "engine_cut", "legend_rule_copy")
DEFAULT_GUARDS = CODE_ENFORCED + SPEC_GUARDS

#: The owner's standing rule (handoff 2026-12-28): Sol Ring is never cut.
#: Since 2027-01-01 the rule covers the three protected staples
#: (``staples.PROTECTED_STAPLES``: Sol Ring, Arcane Signet, Command
#: Tower) and nothing else: the other universal staples may be cut.
#: Not one of the selectable guards: it runs whatever ``guards`` is, in
#: every colour count, and is filed as guard ``sol_ring`` (the id is
#: kept so stored refusals still read) when no other guard already
#: refused the swap.
SOL_RING_GUARD = "sol_ring"


#: Guards that run on every swap, whatever ``guards`` was narrowed to.
#: The last three are ``swap_legality.GUARDS``.
STANDING_GUARDS = (SOL_RING_GUARD, "unknown_card", "banned", "off_colour")


def cuts_protected_staple(cut: Optional[str]) -> bool:
    """True when ``cut`` is Sol Ring, Arcane Signet or Command Tower."""
    return is_protected_staple(cut)


#: The name this check had while Sol Ring was the only protected card.
cuts_sol_ring = cuts_protected_staple


def _sol_ring_refusal(add: Optional[str], cut: str) -> "Refusal":
    return Refusal(SOL_RING_GUARD, add, cut, protected_staple_reason(cut))

#: True / False, or None for "cannot tell" (see ``default_is_land``).
IsLand = Callable[[str], Optional[bool]]


@dataclass(frozen=True)
class Refusal:
    """One refused swap. ``add`` / ``cut`` are None when only one side
    is involved (a land cut that had no land to trade for)."""
    guard: str
    add: Optional[str]
    cut: Optional[str]
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class GuardOutcome:
    adds: list[str] = field(default_factory=list)
    cuts: list[str] = field(default_factory=list)
    refusals: list[Refusal] = field(default_factory=list)
    #: ``swap_process_guards.NotChecked`` notes: checks that could not be
    #: made for a swap because a card could not be read.
    not_checked: list = field(default_factory=list)

    def refused(self, guard: str) -> list[Refusal]:
        return [r for r in self.refusals if r.guard == guard]


def default_is_land(name: str) -> Optional[bool]:
    """Front-face land test from the LOCAL card snapshot only: True,
    False, or None when the card is not snapshotted.

    Cache-only on purpose: this runs inside the unattended propose loop
    and in the deck writer, where a networked lookup per card would add
    a timeout-capable round trip to every round.

    WHY THREE ANSWERS. "Not snapshotted" is not "not a land", and the
    two callers want opposite readings of it for the card coming IN:

      * the curator path (``auto_propose``) is strict — an add it cannot
        show to be a land does not buy a land's slot. Its adds were
        resolved by the colour-identity filter moments earlier, so
        "unknown" there means Scryfall was unreachable, and "never cut a
        land" is the default to fall back on;
      * the deck writer is lenient (``unknown_add_may_be_land``) — the
        manabase rebuild sends it real lands (Bayou, Verdant Catacombs)
        that a cold cache has never seen, and refusing a deliberate
        land-for-land plan because of a cache miss would be the repo's
        "we don't reject what we can't verify" rule broken.

    A CUT that cannot be shown to be a land is never treated as one.
    """
    from .staples import is_basic_land
    if is_basic_land(name):
        return True
    try:
        from .scryfall_client import lookup_card
        card = lookup_card(name, cache_only=True)
    except Exception:  # noqa: BLE001 - a broken cache must not break a propose
        card = None
    type_line = (card or {}).get("type_line")
    if not type_line:
        return None
    # FRONT face decides (``card_score._is_land_card``): a
    # "Creature // Land" is a spell you sometimes play as a land.
    return "land" in str(type_line).split("//")[0].lower()


def _deck_names(deck_text: str) -> list[str]:
    """One entry per COPY (``12 Forest`` is twelve entries).

    2026-12-26: this returned one entry per line, which was the same
    thing for every count the guards made (a Commander deck holds one of
    each nonbasic card) until the owner's land floor of 35: a deck's
    lands are mostly basics, several copies to a line, and one entry per
    line would have read 36 lands as about 20. ``_swap`` removes one
    entry, so cutting a basic removes one copy.
    """
    from .deck_library_analyzer import iter_deck_cards
    out: list[str] = []
    for qty, name in iter_deck_cards(deck_text):
        out.extend([name] * max(1, min(int(qty), 100)))
    return out


def _names_as_deck(names: Iterable[str]) -> str:
    """A minimal deck blob for the detectors, which read deck TEXT."""
    return "[Main]\n" + "\n".join(f"1 {n}" for n in names) + "\n"


def _swap(names: list[str], add: Optional[str], cut: Optional[str]) -> list[str]:
    out = list(names)
    if cut:
        key = match_key(cut)
        for i, name in enumerate(out):
            if match_key(name) == key:
                del out[i]
                break
    if add:
        out.append(add)
    return out


def _forbidden_combos(names: list[str], bracket: int, combos) -> dict[frozenset, dict]:
    """Game-ending two-card combos in ``names`` that ``bracket`` bars,
    keyed by their card set. The floor comes from ``combo_detection``
    (and through it ``bracket_rules``) — not from a number written here."""
    from .combo_detection import (
        combo_bracket_floor, detect_combos_in_deck, is_two_card_combo)
    found = detect_combos_in_deck(_names_as_deck(names), combos)
    out: dict[frozenset, dict] = {}
    for combo in found:
        cards = combo.get("cards") or []
        if is_two_card_combo(combo) and combo_bracket_floor(combo) > bracket:
            out[frozenset(c.lower() for c in cards)] = combo
    return out


def _bracket_refusal(names_after_cut: list[str], add: str, bracket: int) -> Optional[str]:
    """Why ``add`` breaks the bracket's Game Changer limits, or None."""
    from . import _proposer_filters as pf
    from . import bracket_rules
    deck = _names_as_deck(names_after_cut)
    _kept, dropped = pf.enforce_bracket_caps(
        [add], bracket,
        current_game_changer_count=pf.count_game_changers_in_deck(deck),
        current_fast_mana_count=pf.count_fast_mana_in_deck(deck),
    )
    if not dropped:
        return None
    gc_names = pf._game_changer_names()
    have = [gc_names[match_key(n)] for n in names_after_cut
            if match_key(n) in gc_names]
    return bracket_rules.adding_breaks_cap(add, bracket, have) or (
        f"{add} is a Game Changer that bracket {bracket} does not allow"
    )


def check_swap(
    deck_text: str,
    add: str,
    cut: str,
    *,
    bracket: int,
    protected: Iterable[str] = (),
    is_land: Optional[IsLand] = None,
    combos: Optional[list[dict]] = None,
    guards: Iterable[str] = DEFAULT_GUARDS,
    unknown_add_may_be_land: bool = False,
    card_lookup=None,
    network: bool = False,
    legality=None,
) -> list[Refusal]:
    """Every code-enforced guard this ONE swap breaks against
    ``deck_text`` (commander + main). Empty list = allowed.

    ``network``: may the standing legality questions ask Scryfall about
    an add this machine has no snapshot of (``swap_legality``)?
    ``legality`` injects a ``swap_legality.LegalityChecker``."""
    guards = frozenset(guards)
    return _check(_deck_names(deck_text), add, cut, bracket=bracket,
                  protected_keys={match_key(p) for p in protected},
                  is_land=_two_valued(is_land, unknown_add_may_be_land),
                  combos=combos, guards=guards,
                  spec=_spec_checker(deck_text, bracket, guards, card_lookup, combos),
                  legality=legality or _legality_checker(deck_text, network))[0]


def _legality_checker(deck_text: str, network: bool):
    from .swap_legality import LegalityChecker
    return LegalityChecker(deck_text, network=network)


def _spec_checker(deck_text: str, bracket: int, guards: frozenset, card_lookup,
                  combos=None):
    """A ``SpecChecker`` when any swap-process guard is asked for, else
    None. A broken swap process file raises (loud, like user_rules)."""
    if not guards & set(SPEC_GUARDS):
        return None
    from .dck_utils import section_card_names
    from .swap_process import load_swap_process
    from .swap_process_guards import SpecChecker
    try:
        from . import _proposer_filters as pf
        gcs = pf._load_game_changers()
    except Exception:  # noqa: BLE001 - no list: no bracket-forced exemption
        gcs = None
    return SpecChecker(load_swap_process(), section_card_names(deck_text, "Commander"),
                       bracket=bracket, lookup=card_lookup, game_changers=gcs,
                       combos=combos)


def _two_valued(is_land: Optional[IsLand], lenient: bool):
    """``(name, side) -> bool`` over a three-valued land test. Unknown
    is a land only for an ADD and only when ``lenient``."""
    probe = is_land or default_is_land

    def decided(name: str, side: str) -> bool:
        kind = probe(name)
        if kind is None:
            return lenient and side == "add"
        return bool(kind)
    # For the "not checked" note (review X05): was the answer a guess?
    decided.unknown = lambda name: probe(name) is None
    return decided


def _legality(legality, add, cut) -> tuple[list[Refusal], list]:
    """The standing questions about the add (``swap_legality``) as
    refusals and "not checked" notes for this pair."""
    if legality is None or not add:
        return [], []
    from .swap_process_guards import NotChecked
    found = legality.check(add)
    return ([Refusal(guard, add, cut, reason) for guard, reason in found.refusals],
            [NotChecked(guard, add, cut, reason) for guard, reason in found.notes])


def _check(names, add, cut, *, bracket, protected_keys, is_land, combos,
           guards, spec=None, legality=None) -> tuple[list[Refusal], list]:
    out, legality_notes = _legality(legality, add, cut)
    notes: list = []
    if spec is not None:
        spec_refusals, notes = spec.check(names, add, cut, guards)
    else:
        spec_refusals = []
    notes = legality_notes + list(notes)
    if "protected_cards" in guards and match_key(cut) in protected_keys:
        out.append(Refusal("protected_cards", add, cut,
                           f"{cut} is on the deck's protect list"))
    if ("no_land_for_spell" in guards and is_land(cut, "cut")
            and not is_land(add, "add")):
        out.append(Refusal(
            "no_land_for_spell", add, cut,
            f"{cut} is a land and {add} is not; land swaps are land for land only",
        ))
    elif ("no_land_for_spell" in guards and cut and add
            and getattr(is_land, "unknown", lambda _n: False)(cut)
            and not is_land(add, "add")):
        # A cut that cannot be read is taken as "not a land" (see
        # ``default_is_land``). That is a guess, and it is said (review
        # X05, 2026-12-31): on a cold cache a land could leave for a spell
        # with nothing on the record.
        from .swap_process_guards import NotChecked
        notes = list(notes) + [NotChecked(
            "no_land_for_spell", add, cut,
            f"{cut} is not in the local card data, so it was not checked "
            f"that a land is not leaving for {add}")]
    after_cut = _swap(names, None, cut)
    why = _bracket_refusal(after_cut, add, bracket) if "bracket_legal" in guards else None
    if why:
        out.append(Refusal("bracket_legal", add, cut, why))
    if "combo_check" not in guards:
        return _with_sol_ring(out + spec_refusals, add, cut), notes
    before = _forbidden_combos(names, bracket, combos)
    after = _forbidden_combos(after_cut + [add], bracket, combos)
    for key, combo in after.items():
        if key not in before:
            cards = " + ".join(combo.get("cards") or [])
            out.append(Refusal(
                "combo_check", add, cut,
                f"new two-card combo {cards} ({combo.get('produces', '?')}); "
                f"not allowed in bracket {bracket}",
            ))
    return _with_sol_ring(out + spec_refusals, add, cut), notes


def _with_sol_ring(refusals: list[Refusal], add, cut) -> list[Refusal]:
    if cuts_sol_ring(cut) and not refusals:
        return [_sol_ring_refusal(add, cut)]
    return refusals


def _applier_view(deck_text: str):
    """``(main_qty, commander_keys, key, is_basic)`` as the deck writer
    (``web.deck_text_ops._apply_swaps_to_dck``) inventories the deck, so
    the guards can tell which pairs the writer will drop."""
    from collections import Counter

    from .dck_utils import parse_card_line
    from .web.deck_text_ops import _dck_name_key, _is_basic_land_name

    main_qty: Counter = Counter()
    commander_keys: set[str] = set()
    section = ""
    for raw in (deck_text or "").splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line.lower()
            continue
        if section not in ("[main]", "[commander]"):
            continue
        parsed = parse_card_line(line)
        if not parsed or not parsed[1]:
            continue
        qty, name = parsed[0], parsed[1]
        if section == "[main]":
            main_qty[_dck_name_key(name)] += max(1, int(qty or 1))
        else:
            commander_keys.add(_dck_name_key(name))
    return main_qty, commander_keys, _dck_name_key, _is_basic_land_name


def filter_swaps(
    deck_text: str,
    adds: list[str],
    cuts: list[str],
    *,
    bracket: int,
    protected: Iterable[str] = (),
    is_land: Optional[IsLand] = None,
    combos: Optional[list[dict]] = None,
    guards: Iterable[str] = DEFAULT_GUARDS,
    unknown_add_may_be_land: bool = False,
    card_lookup=None,
    network: bool = False,
    legality=None,
) -> GuardOutcome:
    """Apply the code-enforced guards to a proposal's adds and cuts.

    PAIRING. The model's two lists are not reliably aligned, and a land
    cut listed third must not be refused merely because the land add is
    listed fifth. So land cuts are paired with land adds first (land for
    land); a land cut with no land add left is refused on its own and
    costs no add. Everything else pairs in order. Accepted swaps are
    applied to a running copy of the deck, so a combo completed by two
    adds of the same batch is caught on the second one.

    The returned ``adds`` / ``cuts`` are index-aligned accepted pairs
    followed by any unpaired surplus, untouched — the apply step's
    balance rule already owns the surplus. (A surplus cut of Sol Ring is
    the one exception: it is refused, not passed on.)

    PAIRS THE WRITER WILL DROP (2026-12-28). The deck writer drops a pair
    whose cut is not in [Main], whose add is the commander, or whose
    non-basic add is already in the deck. Such a pair used to be counted
    here as applied, so a later pair was judged against a deck that never
    existed and a category floor could be left broken. Those pairs are
    now recognised (same inventory and name key as the writer). They are
    still judged, so a refusal is still said; one that no guard refuses
    is handed on for the writer to report under its own reason and is
    NOT applied to the running copy of the deck.

    ``guards`` narrows which guards run (default: ``DEFAULT_GUARDS``,
    the four above plus the swap-process guards). The deck
    writer passes the three that read only local data; see its comment.
    ``unknown_add_may_be_land``: see ``default_is_land``.

    THE STANDING GUARDS (``STANDING_GUARDS``) run whatever ``guards`` is:
    Sol Ring is never cut, and the card coming in must be a real card,
    not banned, and inside the commander's colour identity
    (``swap_legality``). ``network`` lets those questions ask Scryfall
    about an add with no local snapshot; ``legality`` injects the checker.
    """
    guards = frozenset(guards)
    is_land = _two_valued(is_land, unknown_add_may_be_land)
    protected_keys = {match_key(p) for p in protected}
    outcome = GuardOutcome()

    # Work on indices so a name listed twice cannot confuse the pairing.
    land_add_idx = [i for i, a in enumerate(adds) if is_land(a, "add")]
    land_cut_idx = [i for i, c in enumerate(cuts) if is_land(c, "cut")]
    k = min(len(land_add_idx), len(land_cut_idx))
    pairs: list[tuple[str, str]] = [
        (adds[i], cuts[j]) for i, j in zip(land_add_idx[:k], land_cut_idx[:k])
    ]
    used_adds = set(land_add_idx[:k])
    used_cuts = set(land_cut_idx[:k])
    if "no_land_for_spell" in guards:
        for j in land_cut_idx[k:]:
            used_cuts.add(j)
            outcome.refusals.append(Refusal(
                "no_land_for_spell", None, cuts[j],
                f"{cuts[j]} is a land and no land was proposed in exchange; "
                "land swaps are land for land only",
            ))
    other_adds = [a for i, a in enumerate(adds) if i not in used_adds]
    other_cuts = [c for j, c in enumerate(cuts) if j not in used_cuts]
    n = min(len(other_adds), len(other_cuts))
    pairs += list(zip(other_adds[:n], other_cuts[:n]))

    names = _deck_names(deck_text)
    spec = _spec_checker(deck_text, bracket, guards, card_lookup, combos)
    legality = legality or _legality_checker(deck_text, network)
    main_qty, commander_keys, key_of, is_basic = _applier_view(deck_text)
    remaining = dict(main_qty)
    accepted_add_keys: set[str] = set()
    for add, cut in pairs:
        cut_key, add_key = key_of(cut), key_of(add)
        writer_drops = (
            remaining.get(cut_key, 0) <= 0
            or add_key in commander_keys
            or (not is_basic(add) and (main_qty.get(add_key, 0) > 0
                                       or add_key in accepted_add_keys)))
        refusals, notes = _check(names, add, cut, bracket=bracket,
                                 protected_keys=protected_keys, is_land=is_land,
                                 combos=combos, guards=guards, spec=spec,
                                 legality=legality)
        outcome.not_checked.extend(notes)
        if refusals:
            outcome.refusals.extend(refusals)
            continue
        if writer_drops and main_qty:
            # Allowed, but the writer will drop it: hand it on for the
            # writer's own report and leave the running deck as it is.
            outcome.adds.append(add)
            outcome.cuts.append(cut)
            continue
        names = _swap(names, add, cut)
        remaining[cut_key] = remaining.get(cut_key, 0) - 1
        if not is_basic(add):
            accepted_add_keys.add(add_key)
        outcome.adds.append(add)
        outcome.cuts.append(cut)
    outcome.adds += other_adds[n:]
    for cut in other_cuts[n:]:
        if cuts_sol_ring(cut):
            outcome.refusals.append(_sol_ring_refusal(None, cut))
        else:
            outcome.cuts.append(cut)
    return outcome


def record_refusals(proposal, refusals: Iterable[Refusal]) -> None:
    """File refusals on a ``Proposal`` so each lands in ONE bucket:

      off_colour         -> ``dropped_for_color_identity`` (the add's name)
      bracket_legal      -> ``dropped_for_bracket``     (the add's name)
      protected_cards    -> ``dropped_for_protection``  (the cut's name)
      unknown_card,
      banned,
      no_land_for_spell,
      combo_check, and
      the swap-process
      guards             -> ``dropped_for_user_guard``  (guard id + pair +
                            reason; these had no bucket before)

    A swap refused by several guards is filed under the first, in the
    order unknown_card, banned, off_colour, bracket_legal,
    protected_cards, then the rest — the "exactly one reason" invariant the dropped_*
    fields document. Idempotent, because the proposer runs the guards at
    propose time and again when the deck is written.
    """
    order = {"unknown_card": -3, "banned": -2, "off_colour": -1,
             "bracket_legal": 0, "protected_cards": 1}
    first: dict[tuple, Refusal] = {}
    for r in refusals:
        key = (r.add, r.cut)
        if key not in first or order.get(r.guard, 2) < order.get(first[key].guard, 2):
            first[key] = r
    for r in first.values():
        if r.guard == "off_colour":
            if r.add and r.add not in proposal.dropped_for_color_identity:
                proposal.dropped_for_color_identity.append(r.add)
        elif r.guard == "bracket_legal":
            if r.add and r.add not in proposal.dropped_for_bracket:
                proposal.dropped_for_bracket.append(r.add)
        elif r.guard == "protected_cards":
            if r.cut and r.cut not in proposal.dropped_for_protection:
                proposal.dropped_for_protection.append(r.cut)
        else:
            entry = r.to_dict()
            if entry not in proposal.dropped_for_user_guard:
                proposal.dropped_for_user_guard.append(entry)


def record_not_checked(proposal, notes) -> None:
    """File swap-process "not checked" notes on a ``Proposal``
    (``guard_not_checked``), deduplicated, so the owner sees which checks
    could not be made and for which card. Idempotent."""
    for n in notes:
        entry = n.to_dict()
        if entry not in proposal.guard_not_checked:
            proposal.guard_not_checked.append(entry)


class ProtectFileError(ValueError):
    """A ``--protect-from`` file that cannot be used."""


def read_protect_file(path) -> list[str]:
    """Card names from a ``--protect-from`` file: one per line, blank
    lines dropped.

    ONE reader for every strategy (2026-12-31, review F07 / F08). A path
    that does not exist raises ``ProtectFileError``: the swap search and
    the bandit used to skip a mistyped path in silence and run a whole
    night with no file protection. The file is read as ``utf-8-sig``: a
    byte order mark (PowerShell 5.1 ``Set-Content -Encoding utf8``, old
    Notepad) was kept as part of the first name, which then protected
    nothing.
    """
    from pathlib import Path
    target = Path(path)
    if not target.is_file():
        raise ProtectFileError(f"--protect-from file not found: {target}")
    try:
        text = target.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProtectFileError(
            f"--protect-from file could not be read as UTF-8 text: "
            f"{target} ({type(exc).__name__}: {exc})") from exc
    return [line.strip() for line in text.splitlines() if line.strip()]
