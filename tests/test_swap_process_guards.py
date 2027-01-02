"""Code-enforced checks of the owner's swap process (steps 4 to 6).

Real data only: oracle text from the capture-lane fixture
``oracle_swap_process_2026-12-25.json`` (and the Miku one for the
Trostani lists), decks from ``win_routes_corpus.json`` (real Archidekt
lists) and ``sims/miku/``. The Game Changers list is the bundled one.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import swap_process, swap_process_guards as spg, user_guards
from commander_builder.proposer import Proposal
from commander_builder.swap_process_guards import SpecChecker, role_tags

pytestmark = pytest.mark.usefixtures("offline_scryfall", "offline_game_changers")

ROOT = Path(__file__).resolve().parents[1]
FIX = Path(__file__).parent / "fixtures"
CARDS = json.loads((FIX / "oracle_swap_process_2026-12-25.json").read_text("utf-8"))["cards"]
MIKU_CARDS = json.loads((FIX / "oracle_miku_lists_2026-12-20.json").read_text("utf-8"))["cards"]
CORPUS = json.loads((FIX / "win_routes_corpus.json").read_text("utf-8"))["decks"]
SPEC = swap_process.load_swap_process()


def lookup(name):
    for pool in (CARDS, MIKU_CARDS):
        card = pool.get(name) or next(
            (c for n, c in pool.items() if n.split(" // ")[0] == name), None)
        if card:
            return card
    return None


def deck(key):
    e = CORPUS[key]
    return e["commanders"], e["commanders"] + e["cards"]


def deck_text(key):
    cmd, names = deck(key)
    return ("[Commander]\n" + "".join(f"1 {c}\n" for c in cmd) + "[Main]\n"
            + "".join(f"1 {c}\n" for c in names[len(cmd):]))


ATRAXA, HEARTHHULL, SZAREL = "arch:3949764", "mox:fRpNvS_9P0St1vOo88x7jg", "arch:14397447"


def check(key, add, cut, bracket=5):
    cmd, names = deck(key)
    return SpecChecker(SPEC, cmd, bracket=bracket, lookup=lookup).check(names, add, cut)


def guards(refusals):
    return [r.guard for r in refusals]


# --- role tags ---------------------------------------------------------------

def test_sol_ring_and_arcane_signet_resolve_as_fixing_rocks():
    for name in ("Sol Ring", "Arcane Signet", "Mox Amber", "Mind Stone"):
        assert spg.is_mana_rock(CARDS[name]), name
    assert role_tags(CARDS["Arcane Signet"]) == {"ramp", "fixing"}
    assert role_tags(CARDS["Sol Ring"]) == {"ramp"}
    assert role_tags(CARDS["Cultivate"]) == {"ramp", "fixing"}
    assert role_tags(CARDS["Dakmor Salvage"]) == {"land"}
    assert role_tags(None) is None


# --- step 5 rule 1: fixing rock ---------------------------------------------

def test_sol_ring_cut_for_a_spell_is_refused_in_a_four_colour_deck():
    """The recent bad suggestion: cut Sol Ring in a 3+ colour deck."""
    refused, _ = check(ATRAXA, "Rhystic Study", "Sol Ring")
    assert guards(refused) == ["fixing_rock"]
    assert refused[0].reason == ("Sol Ring is a fixing rock (mana value 1) in a "
                                 "4-colour deck, and Rhystic Study is not ramp")
    # Ramp for the rock, with ramp still >= 10 after (13 in this list): allowed.
    assert check(ATRAXA, "Mind Stone", "Sol Ring")[0] == []


def test_arcane_signet_is_protected_as_fixing_rock_and_multi_role():
    refused, _ = check(HEARTHHULL, "Rhystic Study", "Cultivate")
    assert guards(refused) == ["multi_role_cut"]
    refused, _ = check(SZAREL, "Rhystic Study", "Arcane Signet")
    assert guards(refused) == ["fixing_rock", "multi_role_cut"]


def test_two_colour_deck_is_outside_the_fixing_rock_rule():
    trostani = (ROOT / "sims/miku/[USER] Miku Current [B3].dck").read_text("utf-8")
    from commander_builder.deck_library_analyzer import iter_deck_cards
    names = [n for _q, n in iter_deck_cards(trostani)]
    checker = SpecChecker(SPEC, ["Trostani, Selesnya's Voice"], bracket=3, lookup=lookup)
    assert checker.colours == {"G", "W"}
    refused, _ = checker.check(names, "Anointed Procession", "Sol Ring")
    assert "fixing_rock" not in guards(refused)


# --- step 4: category floors -------------------------------------------------

def test_cut_that_drops_removal_below_its_floor_is_refused():
    refused, _ = check(ATRAXA, "Mind Stone", "Swords to Plowshares")
    assert guards(refused) == ["category_floor"]
    # 7, not 6, since the owner's decision of 2026-12-26: Cyclonic Rift
    # ("Return target nonland permanent you don't control to its owner's
    # hand") is bounce, and bounce counts as removal.
    assert "leaves removal at 7, below the floor of 8 (target 10)" in refused[0].reason
    # Removal for removal keeps the count: no floor refusal.
    assert "category_floor" not in guards(check(ATRAXA, "Counterspell", "Swords to Plowshares")[0])


def test_unreadable_cards_give_not_checked_never_a_guess():
    cmd, names = deck(ATRAXA)
    blind = lambda n: None if n in ("Swords to Plowshares", "Path to Exile") else lookup(n)  # noqa: E731
    refused, notes = SpecChecker(SPEC, cmd, lookup=blind).check(
        names, "Mind Stone", "Swords to Plowshares")
    assert refused == []
    assert any(n.guard == "category_floor" and "could not be read" in n.reason for n in notes)
    # Count side. Szarel's list has 12 removal cards (10 before
    # 2026-12-26, when "deals X damage to any target", Worldsoul's Rage,
    # and "Destroy up to X target artifacts", Pest Infestation, were not
    # read); hide four of them: 7 known after the cut + 4 unreadable
    # could still reach 8 -> not checked; hide none -> 11 known, allowed
    # outright.
    cmd, names = deck(SZAREL)
    full = SpecChecker(SPEC, cmd, lookup=lookup)
    removal = [n for n in names if "removal" in (full.tags(n) or ())]
    assert len(removal) == 12
    assert {"Worldsoul's Rage", "Pest Infestation"} <= set(removal)
    cut, hidden = removal[0], set(removal[1:5])
    blind2 = lambda n: None if n in hidden else lookup(n)  # noqa: E731
    refused, notes = SpecChecker(SPEC, cmd, lookup=blind2).check(names, "Mind Stone", cut)
    assert "category_floor" not in guards(refused)
    assert any("floor 8 not checked" in n.reason for n in notes)
    assert "category_floor" not in guards(full.check(names, "Mind Stone", cut)[0])


# --- step 5 rule 4: engine ---------------------------------------------------

def test_engine_cards_are_never_cut():
    refused, _ = check(HEARTHHULL, "Mind Stone", "Quirion Ranger")
    assert guards(refused) == ["engine_cut"]
    assert "untaps the commander" in refused[0].reason
    refused, _ = check(SZAREL, "Mind Stone", "World Breaker")
    assert "engine_cut" in guards(refused)        # the owner's known case


# --- step 6: legend rule on copy effects -------------------------------------

def test_copy_that_stays_legendary_is_a_trap_with_a_legendary_commander():
    refused, _ = check(ATRAXA, "Omni-Changeling", "Brokers Ascendancy")
    assert "legend_rule_copy" in guards(refused)
    assert "Atraxa, Praetors' Voice" in next(
        r.reason for r in refused if r.guard == "legend_rule_copy")
    for safe in ("Spark Double", "Helm of the Host", "Sakashima of a Thousand Faces"):
        assert spg.copy_keeps_legendary(CARDS[safe]) is None, safe
    assert spg.copy_keeps_legendary(CARDS["Clone"])
    # Hearthhull is a legendary ARTIFACT: no legend-rule trap from Clone.
    assert "legend_rule_copy" not in guards(check(HEARTHHULL, "Clone", "Mind Stone")[0])


# --- the pipeline ------------------------------------------------------------

def test_filter_swaps_runs_the_spec_guards_and_files_them():
    # Talisman of Dominance stood as Mind Stone until 2027-01-01. Mind
    # Stone is ramp ONLY now (owner's rule: a rock that draws only by
    # sacrificing itself is not also draw), so Arcane Signet (fixing,
    # ramp) for Mind Stone is a two-role card leaving for a one-role
    # card and the multi_role_cut guard refuses it:
    # test_mind_stone_for_arcane_signet_is_a_multi_role_cut below.
    # 2027-01-01: the second cut was Arcane Signet, which is now protected
    # like Sol Ring (owner decision); Chromatic Lantern is the deck's
    # other fixing rock and stands in for it.
    out = user_guards.filter_swaps(
        deck_text(ATRAXA), ["Rhystic Study", "Talisman of Dominance"],
        ["Sol Ring", "Chromatic Lantern"], bracket=5, card_lookup=lookup)
    assert [r.guard for r in out.refusals] == ["fixing_rock"]
    assert (out.adds, out.cuts) == (["Talisman of Dominance"], ["Chromatic Lantern"])
    proposal = Proposal(adds=out.adds, cuts=out.cuts, rationale="", source="test")
    user_guards.record_refusals(proposal, out.refusals)
    assert proposal.dropped_for_user_guard[0]["guard"] == "fixing_rock"
    # The four original guards alone do not refuse it; the standing "never
    # cut Sol Ring" rule (2026-12-28) does, whatever guards are selected.
    plain = user_guards.filter_swaps(
        deck_text(ATRAXA), ["Rhystic Study"], ["Sol Ring"], bracket=5,
        guards=user_guards.CODE_ENFORCED, card_lookup=lookup)
    assert [r.guard for r in plain.refusals] == ["sol_ring"]
    other = user_guards.filter_swaps(
        deck_text(ATRAXA), ["Mind Stone"], ["Chromatic Lantern"], bracket=5,
        guards=user_guards.CODE_ENFORCED, card_lookup=lookup)
    assert other.refusals == []
    # Arcane Signet is held by the same standing rule since 2027-01-01.
    signet = user_guards.filter_swaps(
        deck_text(ATRAXA), ["Mind Stone"], ["Arcane Signet"], bracket=5,
        guards=user_guards.CODE_ENFORCED, card_lookup=lookup)
    assert [(r.guard, r.reason) for r in signet.refusals] == [
        ("sol_ring", "Arcane Signet is never cut (the owner's standing rule)")]


def test_mind_stone_for_arcane_signet_is_a_multi_role_cut():
    assert role_tags(lookup("Mind Stone")) == {"ramp"}
    assert role_tags(lookup("Arcane Signet")) == {"fixing", "ramp"}
    out = user_guards.filter_swaps(
        deck_text(ATRAXA), ["Mind Stone"], ["Arcane Signet"], bracket=5,
        card_lookup=lookup)
    assert [r.guard for r in out.refusals] == ["multi_role_cut"]


def test_sol_ring_is_never_cut_in_a_mono_colour_deck():
    """Krenko (mono red, real Archidekt list, corpus key below) holds Sol
    Ring. The fixing-rock guard only speaks for three or more colours;
    the standing rule refuses the cut in one colour too, even rock for
    rock, and as an unpaired surplus cut."""
    key = next(k for k, e in CORPUS.items()
               if e["commanders"] == ["Krenko, Mob Boss"] and "Sol Ring" in e["cards"])
    text = deck_text(key)
    out = user_guards.filter_swaps(text, ["Mind Stone"], ["Sol Ring"], bracket=5,
                                   card_lookup=lookup)
    assert [r.guard for r in out.refusals] == ["sol_ring"]
    assert (out.adds, out.cuts) == ([], [])
    assert swap_process.breaks_style(out.refusals[0].reason) == []
    assert [r.guard for r in user_guards.check_swap(
        text, "Mind Stone", "sol ring", bracket=5, card_lookup=lookup)] == ["sol_ring"]
    surplus = user_guards.filter_swaps(text, [], ["Sol Ring"], bracket=5, card_lookup=lookup)
    assert surplus.cuts == [] and [r.guard for r in surplus.refusals] == ["sol_ring"]


def test_bracket_forced_cut_is_not_blocked_by_card_protections():
    """Atraxa's list holds three Game Changers (Cyclonic Rift, Demonic
    Tutor, Rhystic Study): fine at B3, over Bracket 2's cap of zero. At
    B2, cutting one is the bracket rule at work."""
    out = user_guards.filter_swaps(deck_text(ATRAXA), ["Mind Stone"], ["Demonic Tutor"],
                                   bracket=2, card_lookup=lookup,
                                   guards=user_guards.SPEC_GUARDS)
    assert any(n.guard == "bracket_forced" for n in out.not_checked)
    at_b3 = user_guards.filter_swaps(deck_text(ATRAXA), ["Mind Stone"], ["Demonic Tutor"],
                                     bracket=3, card_lookup=lookup,
                                     guards=user_guards.SPEC_GUARDS)
    assert not any(n.guard == "bracket_forced" for n in at_b3.not_checked)


def test_reasons_follow_the_style_rule():
    for key, add, cut in [(ATRAXA, "Rhystic Study", "Sol Ring"),
                          (ATRAXA, "Omni-Changeling", "Swords to Plowshares"),
                          (HEARTHHULL, "Mind Stone", "Quirion Ranger")]:
        refused, notes = check(key, add, cut)
        for item in refused + notes:
            assert swap_process.breaks_style(item.reason) == []


def test_coverage_names_every_code_guard():
    coded = {v.split(":", 1)[1] for v in swap_process.SPEC_COVERAGE.values()
             if v.startswith("code:")}
    assert set(spg.CODE_ENFORCED) <= coded
    assert set(user_guards.SPEC_GUARDS) == set(spg.CODE_ENFORCED)
    for reused in spg.REUSED.values():
        assert reused in user_guards.CODE_ENFORCED


# --- 2026-12-28: text that lives in card_faces --------------------------------
# Real Scryfall card objects, copied whole from the local snapshot cache
# (see the fixture's _provenance). None of them has a top-level oracle_text.

FACES = json.loads((FIX / "oracle_card_faces_2026-12-28.json").read_text("utf-8"))["cards"]


def test_face_only_cards_have_roles():
    assert all("oracle_text" not in c and c["card_faces"] for c in FACES.values())
    tags = {name: role_tags(card) for name, card in FACES.items()}
    assert "removal" in tags["Bonecrusher Giant // Stomp"]          # adventure
    assert "draw" in tags["Valakut Awakening // Valakut Stoneforge"]  # spell // land
    assert "fixing" in tags["Esika, God of the Tree // The Prismatic Bridge"]
    assert tags["Fire // Ice"]                                       # split
    # A spell-front MDFC is not a land, and its land back gives it no role.
    agadeem = FACES["Agadeem's Awakening // Agadeem, the Undercrypt"]
    assert not spg.is_land_card(agadeem)
    assert tags[agadeem["name"]] is not None and "land" not in tags[agadeem["name"]]
    assert not spg.is_fixing(agadeem) and not spg.is_mana_rock(agadeem)
    assert spg.is_fixing(FACES["Esika, God of the Tree // The Prismatic Bridge"])
    # The same rows stored with an EMPTY top-level text (set here, in
    # code) still read from their faces.
    for name, card in FACES.items():
        assert role_tags({**card, "oracle_text": ""}) == tags[name], name


def test_a_card_with_no_readable_text_is_not_checked_not_roleless():
    """The same real row with its text fields taken away (done here, in
    code): roles are None, and the swap files "not checked" notes."""
    real = FACES["Bonecrusher Giant // Stomp"]
    blind = {k: v for k, v in real.items() if k not in ("oracle_text", "card_faces")}
    assert role_tags(blind) is None and not spg.text_readable(blind)
    assert role_tags(real) is not None and spg.text_readable(real)

    def blind_lookup(name):
        return blind if name == "Bonecrusher Giant" else lookup(name)

    cmd, names = deck(ATRAXA)
    checker = SpecChecker(SPEC, cmd, bracket=5, lookup=blind_lookup)
    assert checker.tags("Bonecrusher Giant") is None
    refused, notes = checker.check(names + ["Bonecrusher Giant"], "Mind Stone",
                                   "Bonecrusher Giant")
    assert refused == []
    noted = {n.guard for n in notes}
    assert {"category_floor", "fixing_rock", "multi_role_cut", "engine_cut"} <= noted


def test_cutting_a_face_only_removal_card_counts_against_the_floor():
    """Before: Bonecrusher Giant read as roleless, so the removal floor
    never saw it leave. Now the count of removal drops by one."""
    def face_lookup(name):
        return next((c for n, c in FACES.items() if n.split(" // ")[0] == name), None) \
            or lookup(name)

    cmd, names = deck(ATRAXA)
    checker = SpecChecker(SPEC, cmd, bracket=5, lookup=face_lookup)
    with_giant = names + ["Bonecrusher Giant"]
    assert "removal" in checker.tags("Bonecrusher Giant")
    assert checker.count("removal", with_giant)[0] == checker.count("removal", names)[0] + 1


def test_a_pair_the_writer_will_drop_is_not_counted_as_applied():
    """2026-12-28. Szarel (real list) holds three wipes; the floor is two.
    Pair 1 adds Blasphemous Act, which is already in the deck: the deck
    writer drops that pair as a duplicate. The guards used to count it as
    a fourth wipe, so cutting two real wipes afterwards still read as
    "two left" and both cuts passed, leaving one wipe. Now the dropped
    pair is handed on untouched and the second wipe cut is refused."""
    text = deck_text(SZAREL)
    adds = ["Blasphemous Act", "Evolution Sage", "Flux Channeler"]
    cuts = ["Groundskeeper", "Gaze of Granite", "Planetary Annihilation"]
    out = user_guards.filter_swaps(text, adds, cuts, bracket=5, card_lookup=lookup,
                                   guards=("category_floor",))
    assert [(r.guard, r.cut) for r in out.refusals] == [
        ("category_floor", "Planetary Annihilation")]
    assert "leaves wipes at 1, below the floor of 2" in out.refusals[0].reason
    # The duplicate pair still reaches the writer, which reports it itself.
    assert (out.adds, out.cuts) == (["Blasphemous Act", "Evolution Sage"],
                                    ["Groundskeeper", "Gaze of Granite"])
    # A cut that is not in the deck is handed on the same way and is not
    # counted as having removed anything.
    out = user_guards.filter_swaps(text, ["Evolution Sage"], ["Wrath of God"], bracket=5,
                                   card_lookup=lookup, guards=("category_floor",))
    assert (out.adds, out.cuts, out.refusals) == (["Evolution Sage"], ["Wrath of God"], [])
