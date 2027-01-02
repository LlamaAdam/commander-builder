"""The deck owner's guards, enforced on swap pairs (handoff task 1,
2026-12-19).

Card facts are real: type lines come from the Scryfall captures in
``fixtures/scryfall_named_miku_batch1_2026-12-19.json``, the decks are
the owner's own ``.dck`` files, the combos are entries of
``combo_detection``'s built-in list, and the Game Changers list is the
bundled one (the WotC page of 2026-12-14).
"""
from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from commander_builder import combo_detection, user_guards
from commander_builder.proposer import Proposal, apply_proposal_to_deck
from commander_builder.staples import is_basic_land
from commander_builder.user_guards import check_swap, filter_swaps

pytestmark = pytest.mark.usefixtures("offline_scryfall", "offline_game_changers")

FIXTURES = Path(__file__).parent / "fixtures"
CARDS = json.loads(
    (FIXTURES / "scryfall_named_miku_batch1_2026-12-19.json").read_text("utf-8")
)["cards"]
MIKU_CURRENT = (FIXTURES / "miku_current_2026-12-19.dck").read_text("utf-8")
MIKU_BATCH1 = (FIXTURES / "miku_batch1_2026-12-19.dck").read_text("utf-8")
COMBOS = combo_detection.load_combos(force_fallback=True)

# Lands of the owner's deck that are not in the Scryfall capture; listed
# by name because the land test under exercise is the pairing, not the
# type-line lookup (which ``test_front_face_decides`` covers).
_LANDS = {"gaea's cradle", "temple garden", "command tower"}


def is_land(name: str) -> bool:
    if is_basic_land(name) or name.lower() in _LANDS:
        return True
    card = CARDS.get(name) or next(
        (c for n, c in CARDS.items() if n.split(" // ")[0] == name), None)
    return bool(card) and "land" in card["type_line"].split("//")[0].lower()


def _guards(refusals) -> list[str]:
    return [r.guard for r in refusals]


# --- no_land_for_spell ------------------------------------------------------

def test_land_for_spell_is_refused_and_land_for_land_is_allowed():
    refused = check_swap(MIKU_CURRENT, "Ocelot Pride", "Temple Garden",
                         bracket=3, is_land=is_land, combos=COMBOS)
    assert _guards(refused) == ["no_land_for_spell"]
    assert "land for land only" in refused[0].reason
    # The owner's own batch-1 land swap: Plains in, Gaea's Cradle out.
    assert check_swap(MIKU_CURRENT, "Plains", "Gaea's Cradle",
                      bracket=3, is_land=is_land, combos=COMBOS) == []


def test_front_face_decides_what_a_land_is():
    """Ojer Taq is "Legendary Creature — God // Land": a spell. It may
    not take a land's slot."""
    assert CARDS["Ojer Taq, Deepest Foundation // Temple of Civilization"][
        "type_line"] == "Legendary Creature — God // Land"
    assert not is_land("Ojer Taq, Deepest Foundation")
    refused = check_swap(MIKU_CURRENT, "Ojer Taq, Deepest Foundation",
                         "Command Tower", bracket=3, is_land=is_land, combos=COMBOS)
    assert _guards(refused) == ["no_land_for_spell"]


def test_misaligned_lists_still_pair_land_with_land():
    """The land cut is listed first and the land add last; the pairing
    must find them, not refuse the swap for its position."""
    out = filter_swaps(
        MIKU_CURRENT,
        ["Ocelot Pride", "Exalted Sunborn", "Plains"],
        ["Gaea's Cradle", "Black Panther, Wakandan King", "Boon Reflection"],
        bracket=3, is_land=is_land, combos=COMBOS,
    )
    assert out.refusals == []
    assert list(zip(out.adds, out.cuts)) == [
        ("Plains", "Gaea's Cradle"),
        ("Ocelot Pride", "Black Panther, Wakandan King"),
        ("Exalted Sunborn", "Boon Reflection"),
    ]


def test_a_land_cut_with_no_land_to_trade_is_refused_alone():
    out = filter_swaps(
        MIKU_CURRENT, ["Ocelot Pride", "Exalted Sunborn"],
        ["Temple Garden", "Black Panther, Wakandan King"],
        bracket=3, is_land=is_land, combos=COMBOS,
    )
    (refusal,) = out.refusals
    assert (refusal.guard, refusal.add, refusal.cut) == (
        "no_land_for_spell", None, "Temple Garden")
    # It cost no add: the first add pairs with the remaining cut and the
    # second is unpaired surplus for the balance rule.
    assert out.cuts == ["Black Panther, Wakandan King"]
    assert out.adds == ["Ocelot Pride", "Exalted Sunborn"]


# --- protected_cards --------------------------------------------------------

def test_protected_card_is_never_cut_whatever_the_spelling():
    refused = check_swap(
        MIKU_CURRENT, "Ocelot Pride", "Black Panther, Wakandan King",
        bracket=3, protected=["black panther, wakandan king"],
        is_land=is_land, combos=COMBOS)
    assert _guards(refused) == ["protected_cards"]
    # Curly apostrophe in the protect list, straight one in the deck.
    refused = check_swap(
        MIKU_CURRENT, "Plains", "Gaea's Cradle", bracket=3,
        protected=["Gaea’s Cradle"], is_land=is_land, combos=COMBOS)
    assert _guards(refused) == ["protected_cards"]


# --- bracket_legal ----------------------------------------------------------

def test_permanent_fast_mana_cannot_come_back_into_a_bracket_3_deck():
    """Batch 1 took Gaea's Cradle out because it is Permanent Fast Mana;
    a swap that puts it back is refused at B3 and fine at B4."""
    refused = check_swap(MIKU_BATCH1, "Gaea's Cradle", "Plains",
                         bracket=3, is_land=is_land, combos=COMBOS)
    assert _guards(refused) == ["bracket_legal"]
    assert "Permanent Fast Mana" in refused[0].reason
    assert check_swap(MIKU_BATCH1, "Gaea's Cradle", "Plains",
                      bracket=4, is_land=is_land, combos=COMBOS) == []


def test_game_changer_count_is_checked_against_the_deck_after_the_cut():
    """Batch 1 holds two Game Changers (Aura Shards, Seedborn Muse). A
    third fits B3's cap of three; a fourth does not — unless the swap
    cuts one of the three."""
    third = filter_swaps(MIKU_BATCH1, ["Smothering Tithe"], ["Boon Reflection"],
                         bracket=3, is_land=is_land, combos=COMBOS)
    assert third.refusals == [] and third.adds == ["Smothering Tithe"]
    batch = filter_swaps(
        MIKU_BATCH1, ["Smothering Tithe", "Teferi's Protection"],
        ["Angelic Accord", "Exalted Sunborn"],
        bracket=3, is_land=is_land, combos=COMBOS)
    assert batch.adds == ["Smothering Tithe"]
    assert _guards(batch.refusals) == ["bracket_legal"]
    assert batch.refusals[0].add == "Teferi's Protection"
    trade = filter_swaps(
        MIKU_BATCH1, ["Smothering Tithe", "Teferi's Protection"],
        ["Angelic Accord", "Aura Shards"],
        bracket=3, is_land=is_land, combos=COMBOS)
    assert trade.refusals == []


# --- combo_check ------------------------------------------------------------

_HELIOD_DECK = (
    "[Commander]\n1 Heliod, Sun-Crowned\n[Main]\n1 Soul Warden\n"
    "1 Sanguine Bond\n1 Plains\n"
)


def test_commander_counts_as_one_of_the_two_combo_cards():
    assert {"cards": ["Walking Ballista", "Heliod, Sun-Crowned"],
            "produces": "Infinite damage"} in COMBOS
    refused = check_swap(_HELIOD_DECK, "Walking Ballista", "Soul Warden",
                         bracket=3, is_land=is_land, combos=COMBOS)
    assert _guards(refused) == ["combo_check"]
    assert "Walking Ballista + Heliod, Sun-Crowned" in refused[0].reason


@pytest.mark.parametrize("bracket, refused", [(1, True), (2, True), (3, True),
                                              (4, False), (5, False)])
def test_two_card_combo_is_barred_in_brackets_one_to_three(bracket, refused):
    got = check_swap(_HELIOD_DECK, "Exquisite Blood", "Soul Warden",
                     bracket=bracket, is_land=is_land, combos=COMBOS)
    assert (_guards(got) == ["combo_check"]) is refused


def test_only_a_combo_the_swap_introduces_refuses_it():
    """A combo already in the deck is the bracket estimator's business;
    it must not refuse an unrelated swap. And cutting a piece is fine."""
    deck = _HELIOD_DECK.replace("1 Soul Warden", "1 Exquisite Blood\n1 Soul Warden")
    assert check_swap(deck, "Ocelot Pride", "Soul Warden", bracket=3,
                      is_land=is_land, combos=COMBOS) == []
    assert check_swap(deck, "Ocelot Pride", "Exquisite Blood", bracket=3,
                      is_land=is_land, combos=COMBOS) == []


def test_combo_completed_by_two_adds_of_one_batch_is_caught_on_the_second():
    deck = "[Commander]\n1 Trostani, Selesnya's Voice\n[Main]\n1 Soul Warden\n1 Boon Reflection\n"
    out = filter_swaps(deck, ["Sanguine Bond", "Exquisite Blood"],
                       ["Soul Warden", "Boon Reflection"],
                       bracket=3, is_land=is_land, combos=COMBOS)
    assert out.adds == ["Sanguine Bond"] and out.cuts == ["Soul Warden"]
    assert _guards(out.refusals) == ["combo_check"]
    assert out.refusals[0].add == "Exquisite Blood"


def test_the_owners_batch_one_passes_every_guard():
    out = filter_swaps(
        MIKU_CURRENT,
        ["Ocelot Pride", "Exalted Sunborn", "Ojer Taq, Deepest Foundation",
         "Angelic Accord", "Plains"],
        ["Black Panther, Wakandan King", "Boon Reflection", "Omnipresence",
         "Lathiel, the Bounteous Dawn", "Gaea's Cradle"],
        bracket=3, is_land=is_land, combos=COMBOS)
    assert out.refusals == [] and len(out.adds) == len(out.cuts) == 5


# --- buckets, and "a sim gain never overrides a guard" ----------------------

def test_refusals_land_in_one_bucket_each_with_the_guard_id():
    out = filter_swaps(
        _HELIOD_DECK.replace("1 Plains", "1 Plains\n1 Boon Reflection\n1 Omnipresence"),
        ["Walking Ballista", "Gaea's Cradle", "Ocelot Pride"],
        ["Soul Warden", "Plains", "Boon Reflection"],
        bracket=3, protected=["Boon Reflection"], is_land=is_land, combos=COMBOS)
    proposal = Proposal(adds=out.adds, cuts=out.cuts, rationale="", source="test")
    user_guards.record_refusals(proposal, out.refusals)
    user_guards.record_refusals(proposal, out.refusals)       # idempotent
    assert proposal.dropped_for_bracket == ["Gaea's Cradle"]
    assert proposal.dropped_for_protection == ["Boon Reflection"]
    (entry,) = proposal.dropped_for_user_guard
    assert entry["guard"] == "combo_check"
    assert (entry["add"], entry["cut"]) == ("Walking Ballista", "Soul Warden")
    assert proposal.adds == [] and proposal.cuts == []


def _snapshot(name, cache=True, cache_only=False):
    """The captured Scryfall card for ``name`` (front-face match)."""
    return CARDS.get(name) or next(
        (c for n, c in CARDS.items() if n.split(" // ")[0] == name), None)


def test_unknown_add_strict_for_the_curator_lenient_for_the_deck_writer():
    """A cache miss is not "not a land". The curator path keeps "never
    cut a land" when it cannot tell; the deck writer, which the manabase
    rebuild feeds real lands, gives the unknown add the benefit."""
    unknown = lambda name: True if is_basic_land(name) else None
    strict = filter_swaps(MIKU_CURRENT, ["Bayou"], ["Plains"], bracket=3,
                          is_land=unknown, combos=COMBOS)
    assert _guards(strict.refusals) == ["no_land_for_spell"] and strict.cuts == []
    lenient = filter_swaps(MIKU_CURRENT, ["Bayou"], ["Plains"], bracket=3,
                           is_land=unknown, combos=COMBOS,
                           unknown_add_may_be_land=True)
    assert lenient.refusals == [] and lenient.adds == ["Bayou"]
    # Lenient never covers an add KNOWN to be a spell.
    known = filter_swaps(MIKU_CURRENT, ["Ocelot Pride"], ["Plains"], bracket=3,
                         is_land=is_land, combos=COMBOS, unknown_add_may_be_land=True)
    assert _guards(known.refusals) == ["no_land_for_spell"]


def test_a_sim_gain_never_overrides_a_guard(tmp_path, monkeypatch):
    """The owner's rule (``sim_is_not_the_table``). Two halves:

    1. the guards take no simulation input at all, so there is nothing
       a win rate could be passed through to switch one off;
    2. the deck WRITER re-runs them, so even a hand-built proposal — the
       shape a "the sim liked it, apply it anyway" path would have to
       produce — cannot write a land-for-spell cut or a new combo.
    """
    monkeypatch.setattr("commander_builder.scryfall_client.lookup_card", _snapshot)
    for fn in (user_guards.check_swap, user_guards.filter_swaps):
        params = set(inspect.signature(fn).parameters)
        assert params <= {"deck_text", "add", "cut", "adds", "cuts", "bracket",
                          "protected", "is_land", "combos", "guards",
                          "unknown_add_may_be_land", "card_lookup",
                          "network", "legality"}

    src = tmp_path / "[USER] Heliod [B3].dck"
    main = ["Soul Warden", "Sanguine Bond", "Boon Reflection"]
    src.write_text(
        "[metadata]\nName=[USER] Heliod [B3]\n[Commander]\n1 Heliod, Sun-Crowned\n"
        "[Main]\n" + "".join(f"1 {c}\n" for c in main) + "96 Plains\n",
        encoding="utf-8")
    land = Proposal(adds=["Ocelot Pride", "Angelic Accord"],
                    cuts=["Plains", "Boon Reflection"],
                    rationale="sim said +12 wins", source="test")
    written = apply_proposal_to_deck(src, land).read_text(encoding="utf-8")
    assert "96 Plains" in written                       # the land stayed
    # The land cut was refused on its own; the first add took the next cut.
    assert (land.applied_adds, land.applied_cuts) == (["Ocelot Pride"], ["Boon Reflection"])
    assert land.dropped_for_balance == ["Angelic Accord"]
    assert [(e["guard"], e["cut"]) for e in land.dropped_for_user_guard] == [
        ("no_land_for_spell", "Plains")]

    combo = Proposal(adds=["Walking Ballista"], cuts=["Soul Warden"],
                     rationale="sim said +12 wins", source="test")
    written = apply_proposal_to_deck(src, combo).read_text(encoding="utf-8")
    assert "Walking Ballista" not in written            # the combo never landed
    assert "1 Soul Warden" in written
    assert (combo.applied_adds, combo.applied_cuts) == ([], [])
    assert [e["guard"] for e in combo.dropped_for_user_guard] == ["combo_check"]

def test_auto_propose_files_a_land_cut_under_the_guard(tmp_path, monkeypatch):
    """The unattended curator path: a reply that cuts a land for a spell
    comes back without that cut, and the refusal is on the proposal."""
    import sys
    import types

    from commander_builder.proposer import auto_propose

    reply = json.dumps({"adds": ["Ocelot Pride", "Exalted Sunborn"],
                        "cuts": ["Plains", "Boon Reflection"], "rationale": "r"})

    class FakeClient:
        def __init__(self, **kw):
            pass

        @property
        def messages(self):
            class M:
                def create(self, **kw):
                    return types.SimpleNamespace(
                        content=[types.SimpleNamespace(text=reply)])
            return M()

    fake = types.ModuleType("anthropic")
    fake.Anthropic = FakeClient
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake")
    deck = tmp_path / "[USER] Miku Current [B3].dck"
    deck.write_text(MIKU_CURRENT, encoding="utf-8")
    proposal = auto_propose(
        deck_path=deck, bracket=3,
        advice_report={"added": [], "removed": [], "rationale": ""})
    assert proposal.cuts == ["Boon Reflection"]
    assert proposal.adds == ["Ocelot Pride", "Exalted Sunborn"]
    (entry,) = proposal.dropped_for_user_guard
    assert (entry["guard"], entry["add"], entry["cut"]) == (
        "no_land_for_spell", None, "Plains")
    assert "dropped_for_user_guard" in proposal.to_dict()


# --- 2026-12-28: the deck writer runs every guard ----------------------------

def _write_current(tmp_path, tag: str) -> Path:
    src = tmp_path / f"[USER] Miku {tag}.dck"
    src.write_text(MIKU_CURRENT, encoding="utf-8")
    return src


def test_the_writer_refuses_a_game_changer_in_a_bracket_two_deck(tmp_path):
    """The bandit, the swap search and the iteration loop build proposals
    by hand and reach the deck only through ``apply_proposal_to_deck``.
    It ran three guards; the bracket check was not one of them, so a Game
    Changer could be written into a [B2] deck. Owner's real list (the
    current one, three Game Changers), Smothering Tithe for Boon
    Reflection: refused at B2, written at B4."""
    def swap():
        return Proposal(adds=["Smothering Tithe"], cuts=["Boon Reflection"],
                        rationale="hand built", source="bandit-search")

    at_b2 = swap()
    written = apply_proposal_to_deck(_write_current(tmp_path, "[B2]"), at_b2)
    assert "Smothering Tithe" not in written.read_text(encoding="utf-8")
    assert (at_b2.applied_adds, at_b2.applied_cuts) == ([], [])
    assert at_b2.dropped_for_bracket == ["Smothering Tithe"]

    at_b4 = swap()
    written = apply_proposal_to_deck(_write_current(tmp_path, "[B4]"), at_b4)
    assert "1 Smothering Tithe" in written.read_text(encoding="utf-8")
    assert at_b4.dropped_for_bracket == []

    # The bracket argument wins over the file name's tag.
    told = swap()
    apply_proposal_to_deck(_write_current(tmp_path, "[B4]"), told, bracket=2, dry_run=True)
    assert told.dropped_for_bracket == ["Smothering Tithe"] and told.applied_adds == []


def test_the_writer_never_cuts_sol_ring_and_honours_extra_protected_names(tmp_path):
    src = _write_current(tmp_path, "[B3]")
    assert "1 Sol Ring" in MIKU_CURRENT
    ring = Proposal(adds=["Mind Stone"], cuts=["Sol Ring"], rationale="", source="test")
    written = apply_proposal_to_deck(src, ring)
    assert "1 Sol Ring" in written.read_text(encoding="utf-8")
    assert ring.applied_cuts == []
    assert [e["guard"] for e in ring.dropped_for_user_guard] == ["sol_ring"]

    locked = Proposal(adds=["Mind Stone"], cuts=["Boon Reflection"], rationale="",
                      source="test")
    written = apply_proposal_to_deck(src, locked, protected=["boon reflection"])
    assert "1 Boon Reflection" in written.read_text(encoding="utf-8")
    assert locked.applied_cuts == [] and locked.dropped_for_protection == ["Boon Reflection"]
