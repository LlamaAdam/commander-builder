"""The card coming in must be a real card, not banned, inside the
commander's colour identity and under the bracket's Game Changer cap, on
every path into a deck file (review round 5: F01, F02, F03, F04, F09).

Card data is real: ``fixtures/oracle_swap_legality_2026-12-31.json``
(Scryfall objects copied from the local snapshot cache; its _provenance
block lists file and sha256 per card). The deck is
``fixtures/e2e_walkthrough_muxus.dck`` (mono-red, 99 cards). The ban list
and the Game Changers list are the bundled ones.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from commander_builder import _proposer_filters as pf
from commander_builder import scryfall_client, swap_legality, user_guards
from commander_builder.oracle_file import lookup_from_files
from commander_builder.proposer import Proposal, apply_proposal_to_deck

pytestmark = pytest.mark.usefixtures("offline_game_changers")

FIX = Path(__file__).parent / "fixtures"
MUXUS = (FIX / "e2e_walkthrough_muxus.dck").read_text(encoding="utf-8")
CARDS = lookup_from_files([FIX / "oracle_swap_legality_2026-12-31.json"])

TERGRID_DFC = "Tergrid, God of Fright // Tergrid's Lantern"
CURLY = "\u2019"


@pytest.fixture
def cards(monkeypatch):
    """The fixture cards are the whole card database: a name outside it
    is a name Scryfall answers "no such card" for. The unresolved-name
    override the suite sets by default is taken away."""
    def lookup(name, cache=True, cache_only=False, **_kw):
        return CARDS(name)
    monkeypatch.setattr(scryfall_client, "lookup_card", lookup)
    monkeypatch.delenv(swap_legality.ALLOW_UNRESOLVED_ENV, raising=False)
    return lookup


def _deck(tmp_path, bracket=3) -> Path:
    path = tmp_path / f"[USER] Muxus Goblins E2E [B{bracket}].dck"
    path.write_text(MUXUS, encoding="utf-8")
    return path


def _guards(refusals) -> list[str]:
    return [r.guard for r in refusals]


def _main_names(path: Path) -> list[str]:
    from commander_builder.dck_utils import main_card_names
    return main_card_names(path.read_text(encoding="utf-8"))


# --- F01: the ban list -------------------------------------------------------

def test_a_banned_add_is_refused_by_the_guards(cards):
    out = user_guards.filter_swaps(
        MUXUS, ["Dockside Extortionist"], ["Goblin Matron"], bracket=4)
    assert out.adds == [] and out.cuts == []
    assert _guards(out.refusals) == ["banned"]
    assert "banned in Commander" in out.refusals[0].reason


def test_a_banned_add_is_not_written_and_its_cut_stays(cards, tmp_path):
    src = _deck(tmp_path, bracket=4)
    proposal = Proposal(adds=["Dockside Extortionist"], cuts=["Goblin Matron"])
    out = apply_proposal_to_deck(src, proposal)
    assert proposal.applied_adds == [] and proposal.applied_cuts == []
    names = _main_names(out)
    assert "Dockside Extortionist" not in names and "Goblin Matron" in names
    assert [d["guard"] for d in proposal.dropped_for_user_guard] == ["banned"]


def test_a_banned_name_with_a_typographic_apostrophe_is_still_banned(cards):
    refused = user_guards.check_swap(
        MUXUS, f"Yawgmoth{CURLY}s Bargain", "Goblin Matron", bracket=5)
    assert "banned" in _guards(refused)


def test_the_standing_guards_run_when_the_guard_list_is_narrowed(cards):
    refused = user_guards.check_swap(
        MUXUS, "Dockside Extortionist", "Goblin Matron", bracket=5, guards=())
    assert _guards(refused) == ["banned"]


# --- F02: a name that is no card ---------------------------------------------

def test_a_name_scryfall_does_not_know_is_refused(cards, tmp_path):
    src = _deck(tmp_path)
    proposal = Proposal(adds=["Totally Invented Card"], cuts=["Goblin Matron"])
    out = apply_proposal_to_deck(src, proposal)
    assert proposal.applied_adds == []
    assert "Totally Invented Card" not in out.read_text(encoding="utf-8")
    assert "Goblin Matron" in _main_names(out)
    entry = proposal.dropped_for_user_guard[0]
    assert entry["guard"] == "unknown_card"
    assert "Scryfall has no card of that name" in entry["reason"]


def test_a_name_that_could_not_be_looked_up_is_refused(monkeypatch):
    monkeypatch.delenv(swap_legality.ALLOW_UNRESOLVED_ENV, raising=False)

    def down(name, cache=True, cache_only=False, **_kw):
        if cache_only:
            return None
        raise OSError("no route to host")
    monkeypatch.setattr(scryfall_client, "lookup_card", down)
    assert swap_legality.resolve_card("Impact Tremors", network=True) == (
        swap_legality.UNVERIFIED, None)
    refused = user_guards.check_swap(
        MUXUS, "Valakut, the Molten Pinnacle", "Mountain", bracket=3,
        network=True)
    assert "unknown_card" in _guards(refused)
    assert "was not reached" in refused[0].reason


def test_without_the_network_a_cache_miss_is_refused_not_guessed(monkeypatch):
    monkeypatch.delenv(swap_legality.ALLOW_UNRESOLVED_ENV, raising=False)
    calls = []

    def cache_only_lookup(name, cache=True, cache_only=False, **_kw):
        calls.append(cache_only)
        return None
    monkeypatch.setattr(scryfall_client, "lookup_card", cache_only_lookup)
    refused = user_guards.check_swap(
        MUXUS, "Totally Invented Card", "Goblin Matron", bracket=3)
    assert _guards(refused)[0] == "unknown_card"
    assert calls and all(calls)            # never asked the network


def test_the_override_writes_an_unresolved_name_and_says_so(cards, monkeypatch,
                                                            tmp_path):
    monkeypatch.setenv(swap_legality.ALLOW_UNRESOLVED_ENV, "1")
    src = _deck(tmp_path)
    proposal = Proposal(adds=["Totally Invented Card"], cuts=["Goblin Matron"])
    apply_proposal_to_deck(src, proposal)
    assert proposal.applied_adds == ["Totally Invented Card"]
    notes = [n for n in proposal.guard_not_checked if n["guard"] == "unknown_card"]
    assert notes and swap_legality.ALLOW_UNRESOLVED_ENV in notes[0]["reason"]


def test_a_basic_land_always_resolves(cards):
    assert user_guards.check_swap(MUXUS, "Mountain", "Mountain", bracket=3) == []


# --- F03: colour identity in the shared writer -------------------------------

def test_an_off_colour_add_is_not_written(cards, tmp_path):
    src = _deck(tmp_path)
    proposal = Proposal(adds=["Cultivate"], cuts=["Goblin Matron"])
    out = apply_proposal_to_deck(src, proposal)
    assert proposal.applied_adds == []
    assert proposal.dropped_for_color_identity == ["Cultivate"]
    names = _main_names(out)
    assert "Cultivate" not in names and "Goblin Matron" in names


def test_an_in_colour_add_is_written(cards, tmp_path):
    src = _deck(tmp_path)
    proposal = Proposal(adds=["Valakut, the Molten Pinnacle"], cuts=["Mountain"])
    out = apply_proposal_to_deck(src, proposal)
    assert proposal.applied_adds == ["Valakut, the Molten Pinnacle"]
    assert "Valakut, the Molten Pinnacle" in _main_names(out)
    assert proposal.dropped_for_user_guard == []


def test_iterate_auto_propose_does_not_write_an_off_colour_add(cards, tmp_path):
    from commander_builder.iteration_loop import _materialize_proposed_deck
    old = _deck(tmp_path)
    new = tmp_path / "[USER] Muxus Goblins E2E v2 [B3].dck"
    manifest = {"added": ["Cultivate"], "removed": ["Goblin Matron"]}
    _materialize_proposed_deck(old, new, manifest, bracket=3)
    assert manifest["added"] == [] and manifest["removed"] == []
    assert manifest["dropped_for_color_identity"] == ["Cultivate"]
    assert "Cultivate" not in new.read_text(encoding="utf-8")


def test_an_unreadable_commander_is_a_note_not_a_refusal(cards):
    deck = "[Commander]\n1 Totally Invented Commander\n[Main]\n1 Sol Ring\n1 Skullclamp\n"
    out = user_guards.filter_swaps(deck, ["Cultivate"], ["Skullclamp"],
                                   bracket=5, guards=())
    assert out.adds == ["Cultivate"] and out.refusals == []
    assert [n.guard for n in out.not_checked] == ["off_colour"]


# --- F04: Game Changers, whatever the spelling -------------------------------

@pytest.mark.parametrize("spelling", [
    "Tergrid, God of Fright",
    TERGRID_DFC,
    f"Tergrid, God of Fright // Tergrid{CURLY}s Lantern",
    f"Jeska{CURLY}s Will",
    "JESKA'S WILL",
])
def test_a_game_changer_is_stripped_below_bracket_three(spelling):
    assert pf.enforce_bracket_caps([spelling], 2) == ([], [spelling])


@pytest.mark.parametrize("spelling", ["Gaea's Cradle", f"Gaea{CURLY}s Cradle"])
def test_permanent_fast_mana_is_never_added_at_bracket_three(spelling):
    assert pf.enforce_bracket_caps(
        [spelling], 3, current_game_changer_count=0) == ([], [spelling])


def test_game_changers_in_a_deck_are_counted_whatever_the_spelling():
    deck = (f"[Main]\n1 {TERGRID_DFC}\n1 Jeska{CURLY}s Will\n"
            f"1 Gaea{CURLY}s Cradle\n1 Sol Ring\n")
    assert pf.count_game_changers_in_deck(deck) == 3
    assert pf.count_fast_mana_in_deck(deck) == 1


def test_the_guards_refuse_a_game_changer_spelled_as_a_double_faced_name(cards):
    refused = user_guards.check_swap(MUXUS, TERGRID_DFC, "Goblin Matron", bracket=2)
    assert "bracket_legal" in _guards(refused)


# --- F09: one copy of a card, whatever the spelling --------------------------

class _Rec:
    def __init__(self, card, action):
        self.card, self.action = card, action


def _apply(deck, add, cut, monkeypatch):
    from commander_builder.web import deck_text_ops
    monkeypatch.setattr(deck_text_ops, "_format_added_line",
                        lambda name, qty=1: f"{qty} {name}")
    report: dict = {}
    text, added, removed, _kept = deck_text_ops._apply_swaps_to_dck(
        deck, [_Rec(add, "add"), _Rec(cut, "cut")], drop_report=report)
    return text, added, removed, report


@pytest.mark.parametrize("held, proposed", [
    ("Sensei's Divining Top", f"Sensei{CURLY}s Divining Top"),
    ("Lim-D\u00fbl's Vault", "Lim-Dul's Vault"),
    ("Jeska's Will", "JESKA`S  WILL"),
])
def test_a_second_spelling_of_a_held_card_is_a_duplicate(held, proposed,
                                                         monkeypatch):
    deck = f"[Commander]\n1 Muxus, Goblin Grandee\n[Main]\n1 {held}\n1 Skullclamp\n"
    text, added, removed, report = _apply(deck, proposed, "Skullclamp", monkeypatch)
    assert added == [] and removed == []
    assert report["dropped_duplicate_add"] == [
        {"cut": "Skullclamp", "add": proposed}]
    assert proposed not in text and "Skullclamp" in text


def test_a_cut_spelled_with_a_typographic_apostrophe_matches_its_line(monkeypatch):
    text, added, removed, report = _apply(
        MUXUS, "Valakut, the Molten Pinnacle", f"Jeska{CURLY}s Will", monkeypatch)
    assert added == ["Valakut, the Molten Pinnacle"]
    assert removed == [f"Jeska{CURLY}s Will"]
    assert "Jeska's Will" not in text and report["dropped_unmatched_cut"] == []


def test_an_added_line_is_written_with_a_plain_apostrophe(cards, tmp_path):
    src = _deck(tmp_path)
    proposal = Proposal(adds=[f"Sensei{CURLY}s Divining Top"], cuts=["Goblin Matron"])
    out = apply_proposal_to_deck(src, proposal)
    text = out.read_text(encoding="utf-8")
    assert "1 Sensei's Divining Top" in text and CURLY not in text


# --- F02: a deck Forge played short gets no verdict --------------------------

def _ab(**kw):
    from commander_builder.forge_batch import ABResult
    return ABResult(status="done", games=60, **kw)


def test_a_sim_where_forge_dropped_a_compared_card_is_never_kept():
    from commander_builder._proposer_sim import _verdict_from_ab
    clean = _ab(wins_a=5, wins_b=35)
    assert _verdict_from_ab(clean) == "kept"
    short = _ab(wins_a=5, wins_b=35, unsupported_cards=[
        {"card": "Totally Invented Card", "decks": ["new"], "compared": True}])
    assert _verdict_from_ab(short) == "pending"


def test_a_card_dropped_from_a_filler_deck_does_not_void_the_verdict():
    from commander_builder._proposer_sim import _verdict_from_ab
    filler = _ab(wins_a=5, wins_b=35, unsupported_cards=[
        {"card": "Some Filler Card", "decks": ["filler"], "compared": False}])
    assert _verdict_from_ab(filler) == "kept"


# --- F15: nothing applied, nothing written -----------------------------------

def test_a_proposal_that_applies_nothing_writes_no_new_version(cards, tmp_path):
    src = _deck(tmp_path)
    proposal = Proposal(adds=["Dockside Extortionist"], cuts=["Goblin Matron"])
    out = apply_proposal_to_deck(src, proposal)
    assert out == src and proposal.nothing_written is True
    assert [p.name for p in tmp_path.iterdir()] == [src.name]
    assert src.read_text(encoding="utf-8") == MUXUS


def test_an_applied_swap_still_writes_the_next_version(cards, tmp_path):
    src = _deck(tmp_path)
    proposal = Proposal(adds=["Valakut, the Molten Pinnacle"], cuts=["Mountain"])
    out = apply_proposal_to_deck(src, proposal)
    assert out.name == "[USER] Muxus Goblins E2E v2 [B3].dck" and out.exists()
    assert proposal.nothing_written is False


def test_a_failed_write_leaves_no_partial_version_file(tmp_path, monkeypatch):
    """X13: a write that dies part way must not leave half a deck."""
    import os
    from commander_builder import proposer

    def full_disk(_fd):
        raise OSError("no space left on device")
    monkeypatch.setattr(os, "fsync", full_disk)
    target = tmp_path / "[USER] Muxus Goblins E2E v2 [B3].dck"
    with pytest.raises(OSError):
        proposer._write_new_file(target, MUXUS)
    assert not target.exists()
    monkeypatch.undo()
    target.write_text("mine", encoding="utf-8")
    with pytest.raises(RuntimeError, match="refusing to overwrite"):
        proposer._write_new_file(target, MUXUS)
    assert target.read_text(encoding="utf-8") == "mine"


# --- X05, X04 ---------------------------------------------------------------

def test_an_unreadable_cut_is_said_not_silently_taken_as_a_spell(cards):
    """The land test has no data for the cut: the swap goes ahead, as it
    did, but the missing land-for-spell check is on the record."""
    def is_land(name):
        return None if name == "Valakut, the Molten Pinnacle" else False
    deck = MUXUS.replace("23 Mountain", "1 Valakut, the Molten Pinnacle\n22 Mountain")
    out = user_guards.filter_swaps(
        deck, ["Sensei's Divining Top"], ["Valakut, the Molten Pinnacle"],
        bracket=3, guards=("no_land_for_spell",), is_land=is_land)
    assert out.adds == ["Sensei's Divining Top"] and out.refusals == []
    assert [(n.guard, n.cut) for n in out.not_checked] == [
        ("no_land_for_spell", "Valakut, the Molten Pinnacle")]


def test_a_manifest_saved_with_a_byte_order_mark_is_read(tmp_path):
    from commander_builder.proposer import ProposerConfig, ProposerInput, propose
    deck = _deck(tmp_path)
    manifest = tmp_path / (deck.name + ".audit_manifest.json")
    manifest.write_bytes(
        b'\xef\xbb\xbf{"added": ["Valakut, the Molten Pinnacle"], '
        b'"removed": ["Mountain"], "rationale": "r"}')
    out = propose(ProposerInput(deck_path=deck, bracket=3, deck_id="x"),
                  ProposerConfig())
    assert out.added == ["Valakut, the Molten Pinnacle"]
