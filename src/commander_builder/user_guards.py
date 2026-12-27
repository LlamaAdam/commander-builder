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

A SIM GAIN NEVER OVERRIDES A GUARD (the owner's ``sim_is_not_the_table``
rule). That holds structurally: nothing in this module accepts a
simulation result, and the proposer calls it before any sim is run and
again when the deck file is written.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Callable, Iterable, Optional

from .collection import match_key

CODE_ENFORCED = ("bracket_legal", "no_land_for_spell", "protected_cards", "combo_check")
ADVISOR_ONLY = ("no_gift_removal", "no_sidegrades", "engine_pieces")
#: Guards from the owner's swap process file (``swap_process_guards``).
SPEC_GUARDS = ("category_floor", "fixing_rock", "multi_role_cut",
               "engine_cut", "legend_rule_copy")
DEFAULT_GUARDS = CODE_ENFORCED + SPEC_GUARDS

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
    gc_lower = {g.lower() for g in pf._load_game_changers()}
    have = [n for n in names_after_cut if n.lower() in gc_lower]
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
) -> list[Refusal]:
    """Every code-enforced guard this ONE swap breaks against
    ``deck_text`` (commander + main). Empty list = allowed."""
    guards = frozenset(guards)
    return _check(_deck_names(deck_text), add, cut, bracket=bracket,
                  protected_keys={match_key(p) for p in protected},
                  is_land=_two_valued(is_land, unknown_add_may_be_land),
                  combos=combos, guards=guards,
                  spec=_spec_checker(deck_text, bracket, guards, card_lookup, combos))[0]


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
    return decided


def _check(names, add, cut, *, bracket, protected_keys, is_land, combos,
           guards, spec=None) -> tuple[list[Refusal], list]:
    out: list[Refusal] = []
    notes: list = []
    if spec is not None:
        spec_refusals, notes = spec.check(names, add, cut, guards)
    else:
        spec_refusals = []
    if "protected_cards" in guards and match_key(cut) in protected_keys:
        out.append(Refusal("protected_cards", add, cut,
                           f"{cut} is on the deck's protect list"))
    if ("no_land_for_spell" in guards and is_land(cut, "cut")
            and not is_land(add, "add")):
        out.append(Refusal(
            "no_land_for_spell", add, cut,
            f"{cut} is a land and {add} is not; land swaps are land for land only",
        ))
    after_cut = _swap(names, None, cut)
    why = _bracket_refusal(after_cut, add, bracket) if "bracket_legal" in guards else None
    if why:
        out.append(Refusal("bracket_legal", add, cut, why))
    if "combo_check" not in guards:
        return out + spec_refusals, notes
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
    return out + spec_refusals, notes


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
    balance rule already owns the surplus.

    ``guards`` narrows which guards run (default: ``DEFAULT_GUARDS``,
    the four above plus the swap-process guards). The deck
    writer passes the three that read only local data; see its comment.
    ``unknown_add_may_be_land``: see ``default_is_land``.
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
    for add, cut in pairs:
        refusals, notes = _check(names, add, cut, bracket=bracket,
                                 protected_keys=protected_keys, is_land=is_land,
                                 combos=combos, guards=guards, spec=spec)
        outcome.not_checked.extend(notes)
        if refusals:
            outcome.refusals.extend(refusals)
            continue
        names = _swap(names, add, cut)
        outcome.adds.append(add)
        outcome.cuts.append(cut)
    outcome.adds += other_adds[n:]
    outcome.cuts += other_cuts[n:]
    return outcome


def record_refusals(proposal, refusals: Iterable[Refusal]) -> None:
    """File refusals on a ``Proposal`` so each lands in ONE bucket:

      bracket_legal      -> ``dropped_for_bracket``     (the add's name)
      protected_cards    -> ``dropped_for_protection``  (the cut's name)
      no_land_for_spell,
      combo_check, and
      the swap-process
      guards             -> ``dropped_for_user_guard``  (guard id + pair +
                            reason; these had no bucket before)

    A swap refused by several guards is filed under the first, in the
    order above — the "exactly one reason" invariant the dropped_*
    fields document. Idempotent, because the proposer runs the guards at
    propose time and again when the deck is written.
    """
    order = {"bracket_legal": 0, "protected_cards": 1}
    first: dict[tuple, Refusal] = {}
    for r in refusals:
        key = (r.add, r.cut)
        if key not in first or order.get(r.guard, 2) < order.get(first[key].guard, 2):
            first[key] = r
    for r in first.values():
        if r.guard == "bracket_legal":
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
