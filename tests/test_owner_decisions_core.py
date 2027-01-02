"""The owner's decisions of 2027-01-01, pinned on real cards.

1. Protected from cuts: Sol Ring, Arcane Signet, Command Tower. Nothing
   else. The other universal staples (Fellwar Stone, Mind Stone, Thought
   Vessel, the boots ...) may be cut when the data supports it.
2. Draw is real card advantage. Cycling is not draw; card selection
   (look at N, put one in hand) and named-card digs are not draw; a
   cantrip that literally draws still is; advantage worded without "draw"
   still is.
3. A floor blocks a cut (ramp 8, draw 10, removal 8, wipes 2, graveyard
   hate 1, lands 35). The targets (10 / 12 / 10 / 3 / 1 / 37) are what
   adds aim at.
4. One source for the numbers: ``staples``.
5. Popular adds come before manabase lands; the LLM's own pairs stay in
   front for that source; a popular land is recommended and not applied.
6. The web audit runs the owner's guards before it writes a deck.

Card records: ``oracle_owner_decisions_core_2027-01-01.json``, copied
whole from the local Scryfall snapshot cache (see its ``_provenance``).
The advisor tests run the real ``advise()`` over the captured Hakbal
data of ``tests/advisor_real_data.py``.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from commander_builder import card_score as cs
from commander_builder import card_text, staples, user_guards
from commander_builder import improvement_advisor as ia
from commander_builder._advisor_filters import (
    LAND_ADD_HELD,
    _filter_for_deck_rules,
    hold_reason,
    is_popular_add,
)
from commander_builder._advisor_models import SwapRecommendation
from commander_builder._llm_json import LLMJsonError
from commander_builder.collection import match_key
from commander_builder.swap_process_guards import role_tags
from tests import advisor_real_data as rd

FIXTURES = Path(__file__).parent / "fixtures"
CARDS = json.loads((FIXTURES / "oracle_owner_decisions_core_2027-01-01.json")
                   .read_text("utf-8"))["cards"]
BY_KEY = {match_key(name): record for name, record in CARDS.items()}

PROTECTED = ("Sol Ring", "Arcane Signet", "Command Tower")
#: Universal staples that are NOT protected any more.
CUTTABLE_STAPLES = ("Fellwar Stone", "Mind Stone", "Thought Vessel",
                    "Skullclamp", "Swiftfoot Boots", "Lightning Greaves")

pytestmark = pytest.mark.usefixtures(
    "offline_scryfall", "offline_edhrec", "offline_moxfield",
    "offline_game_changers")


def lookup(name, *args, **kwargs):
    return BY_KEY.get(match_key(name))


@pytest.fixture(autouse=True)
def _fixture_cards(monkeypatch):
    # ``staples.count_deck_roles`` / ``is_land`` resolve names through
    # ``staples.lookup_card``. The advisor tests install the Hakbal
    # records over this (``rd.install``).
    monkeypatch.setattr(staples, "lookup_card", lookup)


def card(name: str) -> dict:
    record = lookup(name)
    assert record is not None, name
    return record


def role(name: str) -> str:
    return staples.role_bucket(*card_text.text_and_types(card(name)))


def tags(name: str) -> frozenset:
    return role_tags(card(name))


# --------------------------------------------------------------------------- #
# 1. Protected from cuts: three cards
# --------------------------------------------------------------------------- #

def test_the_protected_set_is_exactly_three_cards():
    assert staples.PROTECTED_STAPLES == PROTECTED
    assert staples.PROTECTED_STAPLES_LC == {"sol ring", "arcane signet",
                                            "command tower"}
    for name in PROTECTED:
        assert card(name)["name"] == name
        assert staples.is_protected_staple(name)
        assert staples.is_universal_staple(name)


@pytest.mark.parametrize("spelling", [
    "sol ring", "SOL RING", "  Sol  Ring ", "Arcane  signet",
    "command tower", "Command Tower // Command Tower",
])
def test_protected_staples_match_spelling_variants(spelling):
    assert staples.is_protected_staple(spelling)
    assert user_guards.cuts_protected_staple(spelling)


@pytest.mark.parametrize("name", CUTTABLE_STAPLES + ("Exotic Orchard",))
def test_the_other_universal_staples_are_not_protected(name):
    assert card(name)["name"] == name
    assert staples.is_universal_staple(name)      # still add-list noise
    assert not staples.is_protected_staple(name)
    assert not user_guards.cuts_protected_staple(name)


def test_empty_and_unknown_names_are_not_protected():
    assert not staples.is_protected_staple("")
    assert not staples.is_protected_staple(None)
    assert not staples.is_protected_staple("Sol Talisman")


def test_the_old_name_of_the_guard_is_the_same_check():
    assert user_guards.cuts_sol_ring is user_guards.cuts_protected_staple


def _cut(name):
    return SwapRecommendation(name, "cut", "test", {"source": "test"})


def test_advisor_rule_filter_refuses_the_three_and_lets_the_others_go():
    names = list(PROTECTED) + list(CUTTABLE_STAPLES)
    kept, dropped = _filter_for_deck_rules(
        [_cut(n) for n in names], names + ["Island"], ["Talrand, Sky Summoner"])
    assert [r.card for r in kept] == list(CUTTABLE_STAPLES)
    assert {d["card"]: d["reason"] for d in dropped} == {
        "Sol Ring": "Sol Ring is never cut (the owner's standing rule)",
        "Arcane Signet": "Arcane Signet is never cut (the owner's standing rule)",
        "Command Tower": "Command Tower is never cut (the owner's standing rule)",
    }
    assert not any("universal staple" in d["reason"] for d in dropped)


def test_card_score_cut_rail_holds_the_three_only():
    rocks = ["Fellwar Stone", "Mind Stone", "Thought Vessel", "Cultivate",
             "Rampant Growth"]
    ctx = _ctx(["Island"] * 37 + list(PROTECTED) + rocks)
    for name in PROTECTED:
        cut = cs.cut_score(name, ctx)
        assert cut.blocked
        assert cut.block_reason == (
            f"{name} is never cut (the owner's standing rule)")
    for name in ("Fellwar Stone", "Mind Stone", "Thought Vessel"):
        assert "never cut" not in cs.cut_score(name, ctx).block_reason


def test_build_assist_cut_list_skips_the_three_only():
    from commander_builder import build_assist
    names = list(PROTECTED[:2]) + ["Fellwar Stone", "Mind Stone"]
    cuts = build_assist.score_cuts(None, {}, names)
    assert sorted(r.name for r in cuts) == ["Fellwar Stone", "Mind Stone"]


def test_builder_hard_guard_holds_the_three_only():
    from commander_builder import deck_builder_personalize as personalize
    for name in PROTECTED:
        assert personalize.never_cut(name)
    for name in CUTTABLE_STAPLES:
        assert not personalize.never_cut(name)
        assert personalize.never_cut(name, lambda n: n == name)   # ``keep``


class _Legal:
    """The add was already checked (the fixture cards are real)."""

    def check(self, _add):
        from commander_builder.swap_legality import Finding
        return Finding()


def _talrand(main):
    body = "".join(f"1 {n}\n" for n in main)
    return ("[metadata]\nName=Talrand\n[Commander]\n1 Talrand, Sky Summoner\n"
            f"[Main]\n35 Island\n{body}")


def test_swap_guards_refuse_a_cut_of_each_protected_card_and_no_other():
    text = _talrand(list(PROTECTED) + ["Fellwar Stone", "Counterspell"])
    for name in ("Sol Ring", "Arcane Signet"):
        out = user_guards.filter_swaps(
            text, ["Mind Stone"], [name], bracket=5, card_lookup=lookup,
            guards=user_guards.CODE_ENFORCED, is_land=_is_land,
            legality=_Legal())
        assert [(r.guard, r.reason) for r in out.refusals] == [
            ("sol_ring", f"{name} is never cut (the owner's standing rule)")]
        assert (out.adds, out.cuts) == ([], [])
    # Command Tower: even land for land.
    tower = user_guards.filter_swaps(
        text, ["Exotic Orchard"], ["Command Tower"], bracket=5,
        card_lookup=lookup, guards=user_guards.CODE_ENFORCED,
        is_land=_is_land, legality=_Legal())
    assert [r.guard for r in tower.refusals] == ["sol_ring"]
    # A surplus cut with no add to pair with is refused too.
    surplus = user_guards.filter_swaps(
        text, [], ["Arcane Signet"], bracket=5, card_lookup=lookup,
        guards=user_guards.CODE_ENFORCED, is_land=_is_land, legality=_Legal())
    assert [r.guard for r in surplus.refusals] == ["sol_ring"]
    assert surplus.cuts == []
    # Fellwar Stone is an ordinary cut.
    stone = user_guards.filter_swaps(
        text, ["Mind Stone"], ["Fellwar Stone"], bracket=5, card_lookup=lookup,
        guards=user_guards.CODE_ENFORCED, is_land=_is_land, legality=_Legal())
    assert stone.refusals == []
    assert (stone.adds, stone.cuts) == (["Mind Stone"], ["Fellwar Stone"])


def _is_land(name):
    record = lookup(name)
    if record is None:
        return None
    return "land" in staples.front_types(card_text.card_type_line(record))


def test_swap_list_script_refuses_the_three():
    spec = importlib.util.spec_from_file_location(
        "apply_bracket_swaps_core",
        Path(__file__).parent.parent / "scripts" / "apply_bracket_swaps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = _talrand(list(PROTECTED) + ["Fellwar Stone"])
    found = mod.never_cut_findings(
        text, [("Sol Ring", "Mind Stone"), ("Arcane Signet", "Mind Stone"),
               ("Command Tower", "Exotic Orchard"),
               ("Fellwar Stone", "Mind Stone")])
    assert found == [
        "sol_ring: Sol Ring is never cut (the owner's standing rule)",
        "sol_ring: Arcane Signet is never cut (the owner's standing rule)",
        "sol_ring: Command Tower is never cut (the owner's standing rule)",
    ]


# --- the three advice sources, on the real Hakbal data ---------------------

ORIGINAL = "hakbal_original_2026-12-27.dck"
DECK_NAME = "[USER] Hakbal of the Surging Soul [B3].dck"


def _hakbal_with_stones() -> str:
    """The owner's Hakbal list with two of its off-theme cards replaced by
    Fellwar Stone and Mind Stone (neither is on Hakbal's EDHREC page)."""
    text = rd.deck_text(ORIGINAL)
    for old, new in (("Mana Leak", "Fellwar Stone"),
                     ("Veil of Summer", "Mind Stone")):
        line = next(ln for ln in text.splitlines()
                    if ln.startswith(f"1 {old}"))
        text = text.replace(line, f"1 {new}", 1)
    return text


def _advise(monkeypatch, tmp_path, text, source, **install):
    install.setdefault("commander_page", rd.hakbal_page())
    rd.install(monkeypatch, **install)
    deck_dir = tmp_path / "decks"
    deck = rd.write_deck(deck_dir, DECK_NAME, text)
    return ia.advise(deck, 3, deck_dir=deck_dir,
                     match_dir=deck_dir / "_matches", source=source)


def test_heuristic_may_cut_fellwar_stone_and_mind_stone_never_the_three(
        monkeypatch, tmp_path):
    text = _hakbal_with_stones()
    main = ia.dck_utils.main_card_names(text)
    assert set(PROTECTED) <= set(main)
    report = _advise(monkeypatch, tmp_path, text, "heuristic")
    assert report.source == "heuristic"
    cuts = rd.cuts(report)
    assert {"Fellwar Stone", "Mind Stone"} <= set(cuts)
    assert not set(PROTECTED) & set(cuts)
    assert report.skipped_for_rules == []


def test_bracket_peers_may_cut_mind_stone_never_the_three(
        monkeypatch, tmp_path):
    """No captured peer deck runs Mind Stone; two run Fellwar Stone, so
    the peers keep that one on the data, not on a rule."""
    report = _advise(monkeypatch, tmp_path, _hakbal_with_stones(),
                     "bracket_peers", peer_decks=rd.hakbal_peer_decks())
    assert report.source == "bracket_peers"
    cuts = rd.cuts(report)
    assert "Mind Stone" in cuts
    assert not set(PROTECTED) & set(cuts)


def test_llm_reply_that_cuts_the_three_is_refused_and_the_stones_pass(
        monkeypatch, tmp_path):
    rd.llm_reply(monkeypatch, {
        "rationale": "Trim the mana rocks.",
        "added": ["Beast Within", "Quandrix Command", "Seafloor Oracle",
                  "Cold-Eyed Selkie", "Ripples of Potential"],
        "removed": ["Sol Ring", "Fellwar Stone", "Arcane Signet",
                    "Mind Stone", "Command Tower"],
    })
    report = _advise(monkeypatch, tmp_path, _hakbal_with_stones(), "claude")
    assert report.source == "claude" and report.fallback_reason is None
    assert rd.cuts(report) == ["Fellwar Stone", "Mind Stone"]
    refused = {d["card"]: d["reason"] for d in report.skipped_for_rules}
    assert refused == {
        name: f"{name} is never cut (the owner's standing rule)"
        for name in PROTECTED}
    # The pairs that kept both sides still line up: add 2 with cut 2, add
    # 4 with cut 4.
    assert rd.adds(report)[:2] == ["Quandrix Command", "Cold-Eyed Selkie"]


# --------------------------------------------------------------------------- #
# 2. Draw is real card advantage
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("name", [
    "Impulse",                 # look at four, put one into your hand
    "Sleight of Hand",         # look at two, put one into your hand
    "Anticipate",              # look at three, put one into your hand
    "Forbidden Alchemy",       # one to hand, the rest to the graveyard
    "Once Upon a Time",        # look at five, a creature or land to hand
    "Demonic Consultation",    # exile until the named card
    "Tainted Pact",            # exile until you keep one
])
def test_card_selection_and_named_card_digs_are_not_draw(name):
    text, types = card_text.text_and_types(card(name))
    assert staples.is_card_selection(text, types)
    assert role(name) != "draw"
    assert "draw" not in tags(name)
    assert "draw" not in staples.strong_roles(text, types, min_score=0)


def test_street_wraith_and_cycling_are_not_draw():
    wraith = card("Street Wraith")
    assert "Cycling" in wraith["oracle_text"] and "(" in wraith["oracle_text"]
    assert "draw a card" in wraith["oracle_text"].lower()      # reminder only
    assert role("Street Wraith") != "draw"
    assert "draw" not in tags("Street Wraith")


@pytest.mark.parametrize("name", [
    "Ponder", "Brainstorm", "Preordain",          # cantrips that say "draw"
    "Divination", "Harmonize", "Night's Whisper", "Sign in Blood",
    "Read the Bones", "Painful Truths",
    "Rhystic Study", "Phyrexian Arena", "Mystic Remora", "Sylvan Library",
])
def test_a_card_that_literally_draws_is_still_draw(name):
    text, types = card_text.text_and_types(card(name))
    assert not staples.is_card_selection(text, types)
    assert role(name) == "draw"
    assert "draw" in tags(name)


@pytest.mark.parametrize("name", [
    "Necropotence",           # exile the top card, put it into your hand
    "Dark Confidant",         # reveal the top card and put it into your hand
    "Fact or Fiction",        # a pile of cards for one spell
    "Dig Through Time",       # two cards for one spell
    "Ad Nauseam",             # the one-card process, repeated at will
    "Sword-Point Diplomacy",  # up to three cards for one spell
    "Coiling Oracle",         # a body and a card
])
def test_card_advantage_worded_without_draw_still_counts(name):
    text, types = card_text.text_and_types(card(name))
    assert "draw a card" not in card_text.strip_reminder(text).lower()
    assert not staples.is_card_selection(text, types)
    assert role(name) == "draw"
    assert "draw" in tags(name)


def test_selection_is_decided_by_the_count_and_the_card_type():
    """One card to hand on an instant or sorcery is selection; the same
    words on a permanent (it stays, or repeats) are advantage."""
    assert card("Impulse")["type_line"] == "Instant"
    assert card("Dark Confidant")["type_line"].startswith("Creature")
    assert "into your hand" in card("Impulse")["oracle_text"]
    assert "into your hand" in card("Dark Confidant")["oracle_text"]
    assert staples.is_card_selection(*card_text.text_and_types(card("Impulse")))
    assert not staples.is_card_selection(
        *card_text.text_and_types(card("Dark Confidant")))


# --------------------------------------------------------------------------- #
# 3. Floors block a cut, targets do not
# --------------------------------------------------------------------------- #

DRAW = ["Divination", "Harmonize", "Night's Whisper", "Sign in Blood",
        "Read the Bones", "Painful Truths", "Phyrexian Arena",
        "Sylvan Library", "Fact or Fiction", "Necropotence", "Brainstorm"]


def _ctx(deck_cards, **kwargs) -> cs.DeckContext:
    kwargs.setdefault("commander_names", ["Talrand, Sky Summoner"])
    kwargs.setdefault("lookup", lookup)
    kwargs.setdefault("combos", [])
    kwargs.setdefault("salt_scores", {})
    kwargs.setdefault("game_changers", [])
    return cs.deck_context(deck_cards=list(deck_cards), **kwargs)


def test_the_numbers():
    assert staples.ROLE_FLOORS == {"ramp": 8, "draw": 10, "removal": 8,
                                   "wipe": 2, "graveyard_hate": 1, "land": 35}
    assert staples.CATEGORY_TARGETS == {"ramp": 10, "draw": 12, "removal": 10,
                                        "wipes": 3, "graveyard_hate": 1,
                                        "lands": 37}
    assert (staples.LAND_FLOOR, staples.LAND_TARGET) == (35, 37)
    assert cs.EFFECTIVE_LAND_FLOOR == 35


def test_a_cut_that_leaves_draw_at_the_floor_passes():
    assert all(role(n) == "draw" for n in DRAW) and len(DRAW) == 11
    ctx = _ctx(["Island"] * 37 + DRAW)
    assert ctx.role_report["roles"]["draw"]["count"] == 11
    # 11 is below the TARGET of 12, which blocked this cut until 2027-01-01.
    assert ctx.role_report["roles"]["draw"]["base_target"] == 12
    cut = cs.cut_score("Divination", ctx)
    assert not cut.blocked and cut.block_reason == ""
    assert "Divination" in cs.cut_order(ctx.deck_cards, ctx)


def test_a_cut_that_leaves_draw_below_the_floor_is_refused():
    ctx = _ctx(["Island"] * 37 + DRAW[:10])
    assert ctx.role_report["roles"]["draw"]["count"] == 10
    cut = cs.cut_score("Divination", ctx)
    assert cut.blocked
    assert cut.block_reason == (
        "cutting Divination drops draw to 9, below its floor of 10")
    assert "Divination" not in cs.cut_order(ctx.deck_cards, ctx)


def test_targets_still_steer_the_adds():
    # A role is full at its target, not at its floor.
    assert not staples.is_role_saturated("draw", 11)
    assert staples.is_role_saturated("draw", 12)
    assert not staples.is_role_saturated("ramp", 9)
    assert staples.is_role_saturated("ramp", 10)
    # And the health report still measures against the target.
    assert staples.ROLE_TARGETS["draw"] == 12
    assert staples.ROLE_TARGETS["removal"] == 10


def test_swap_process_file_floors_agree_with_staples():
    from commander_builder.swap_process import load_swap_process
    process = load_swap_process()
    assert dict(process.floors) == staples.CATEGORY_FLOORS
    assert dict(process.targets) == staples.CATEGORY_TARGETS


# --------------------------------------------------------------------------- #
# 4. One source for the numbers
# --------------------------------------------------------------------------- #

def test_the_builder_reads_its_numbers_from_staples():
    from commander_builder import deck_builder as db
    targets, floors = db._build_quotas()
    assert targets == {"ramp": 10, "draw": 12, "removal": 10, "wipe": 3,
                       "protection": 4, "finisher": 3, "graveyard_hate": 1,
                       "land": 37}
    assert floors == {"ramp": 8, "draw": 10, "removal": 8, "wipe": 2,
                      "graveyard_hate": 1, "land": 35}
    assert db.DEFAULT_LAND_TARGET == staples.LAND_TARGET
    assert db._land_floor() == staples.LAND_FLOOR


def test_the_builder_does_not_read_the_swap_process_file(monkeypatch):
    """The file is the owner's to edit for the swap guards; the builder's
    quotas come from ``staples`` whatever the file says or fails to say."""
    from commander_builder import deck_builder as db
    from commander_builder import swap_process

    def boom(*a, **k):
        raise AssertionError("the builder read swap_process.yaml")
    monkeypatch.setattr(swap_process, "load_swap_process", boom)
    assert db._build_quotas()[1]["land"] == 35


def test_a_fallback_build_fills_the_targets_and_holds_the_land_floor(
        monkeypatch):
    from collections import Counter

    from commander_builder import deck_builder as db
    from commander_builder.dck_utils import main_card_quantities
    from commander_builder.interaction import oracle_categories

    from ._deckmath_fixture import commander_page
    from ._deckmath_fixture import lookup as deck_lookup
    monkeypatch.setattr("commander_builder.scryfall_client.lookup_card",
                        deck_lookup)
    result = db._assemble(
        "Giada, Font of Hope", 3, fetch_avg=lambda c, b: None,
        fetch_page=lambda c: commander_page("giada-font-of-hope"),
        lookup=deck_lookup, enable_lift=False, enable_steer=False,
        enable_corpus_norms=False)
    assert result.source == "commander-page fallback"
    counts: Counter = Counter()
    lands = 0
    for name, qty in main_card_quantities(result.text).items():
        text, types = card_text.text_and_types(deck_lookup(name))
        if "land" in staples.front_types(types):
            lands += qty
            continue
        counts[staples.role_bucket(text, types)] += 1
        if "graveyard_hate" in oracle_categories(text, types):
            counts["graveyard_hate"] += 1
    assert counts["ramp"] >= 10
    assert counts["draw"] >= 12
    assert counts["removal"] >= 10
    assert counts["wipe"] >= 3
    assert counts["graveyard_hate"] >= 1
    assert lands == result.land_count >= 35


# --------------------------------------------------------------------------- #
# 5. Add order, and a popular land is not traded for a spell
# --------------------------------------------------------------------------- #

def _adds(report):
    return [r for r in report.recommendations if r.action == "add"]


@pytest.mark.parametrize("source", ["heuristic", "bracket_peers"])
def test_popular_adds_come_before_manabase_lands(monkeypatch, tmp_path, source):
    report = _advise(monkeypatch, tmp_path, rd.deck_text(ORIGINAL), source,
                     peer_decks=rd.hakbal_peer_decks())
    assert report.source == source
    adds = _adds(report)
    popular = [i for i, r in enumerate(adds) if is_popular_add(r)]
    manabase = [i for i, r in enumerate(adds)
                if r.evidence.get("source") == "manabase_essentials"
                and not is_popular_add(r)]
    assert popular and manabase
    assert popular == list(range(len(popular)))       # the whole front
    assert max(popular) < min(manabase)
    assert {adds[i].card for i in manabase} >= {"Misty Rainforest"}


def test_llm_pairs_first_then_popular_then_manabase(monkeypatch, tmp_path):
    rd.llm_reply(monkeypatch, {
        "rationale": "Trade two off-theme cards for interaction.",
        "added": ["Quandrix Command", "Beast Within"],
        "removed": ["Mana Leak", "Veil of Summer"],
    })
    report = _advise(monkeypatch, tmp_path, rd.deck_text(ORIGINAL), "claude")
    assert report.source == "claude"
    adds = _adds(report)
    assert [r.card for r in adds[:2]] == ["Quandrix Command", "Beast Within"]
    assert [r.evidence.get("pair_index") for r in adds[:2]] == [0, 1]
    rest = adds[2:]
    popular = [i for i, r in enumerate(rest) if is_popular_add(r)]
    manabase = [i for i, r in enumerate(rest)
                if r.evidence.get("source") == "manabase_essentials"
                and not is_popular_add(r)]
    assert popular and manabase and max(popular) < min(manabase)
    assert rd.cuts(report) == ["Mana Leak", "Veil of Summer"]

    from commander_builder.web.deck_text_ops import _apply_swaps_to_dck
    _text, applied_adds, applied_cuts, _kept = _apply_swaps_to_dck(
        rd.deck_text(ORIGINAL), report.recommendations)
    assert applied_adds == ["Quandrix Command", "Beast Within"]
    assert applied_cuts == ["Mana Leak", "Veil of Summer"]


def test_a_popular_land_is_recommended_and_not_applied(monkeypatch, tmp_path):
    from commander_builder.web.deck_text_ops import _apply_swaps_to_dck
    report = _advise(monkeypatch, tmp_path, rd.deck_text(ORIGINAL), "heuristic")
    records = rd.card_records()

    def land(name):
        return "Land" in records[match_key(name)]["type_line"].split("//")[0]

    adds = _adds(report)
    popular_lands = [r.card for r in adds if is_popular_add(r) and land(r.card)]
    assert {"Reliquary Tower", "Path of Ancestry"} <= set(popular_lands)
    for rec in adds:
        held = is_popular_add(rec) and land(rec.card)
        assert (hold_reason(rec) == LAND_ADD_HELD) is held, rec.card

    original = rd.deck_text(ORIGINAL)
    drops: dict = {}
    text, applied_adds, applied_cuts, _kept = _apply_swaps_to_dck(
        original, report.recommendations, drop_report=drops)
    assert not set(popular_lands) & set(applied_adds)
    assert [h["add"] for h in drops["held_adds"]] == popular_lands
    assert all(h["reason"] == LAND_ADD_HELD for h in drops["held_adds"])
    # Every cut went to a spell: the popular nonland adds come first.
    assert applied_cuts and len(applied_adds) == len(applied_cuts)
    assert not any(land(name) for name in applied_adds[:len(applied_cuts)]
                   if is_popular_add(next(r for r in adds if r.card == name)))
    # The held lands are still in the report and in the popular list.
    listed = {e["card"] for e in report.popular_missing
              if e["in_recommendations"]}
    assert set(popular_lands) <= listed


# --------------------------------------------------------------------------- #
# 6. The web audit runs the owner's guards before it writes
# --------------------------------------------------------------------------- #

def _payload(monkeypatch, report, text):
    from commander_builder.web import routes_audit
    monkeypatch.setattr(routes_audit, "audit_pricing_fields", lambda *a, **k: {})
    monkeypatch.setattr(routes_audit, "fetch_salt_list", lambda: {})
    return routes_audit._build_audit_payload(
        report, original=text, deck_id=DECK_NAME, bracket=3,
        requested="heuristic", byo_key="")


def test_web_audit_payload_carries_the_guard_results(monkeypatch, tmp_path):
    text = rd.deck_text(ORIGINAL)
    report = _advise(monkeypatch, tmp_path, text, "heuristic")
    payload = _payload(monkeypatch, report, text)
    for key in ("guard_refusals", "guard_not_checked", "held_adds"):
        assert isinstance(payload[key], list), key
    assert payload["guard_error"] is None
    held = {h["add"] for h in payload["held_adds"]}
    assert {"Reliquary Tower", "Path of Ancestry"} <= held
    for entry in payload["added"]:
        if entry["card"] in held:
            assert entry["applied"] is False
            assert entry["unapplied_reason"] == LAND_ADD_HELD
        else:
            assert entry["unapplied_reason"] is None
    json.dumps(payload["guard_refusals"])
    # A refused swap is not in the proposed deck.
    applied = {e["card"] for e in payload["added"] if e["applied"]}
    refused = {r["add"] for r in payload["guard_refusals"] if r["add"]}
    assert not applied & refused


def test_web_audit_refuses_a_swap_the_guards_refuse(monkeypatch, tmp_path):
    """A report that cuts a Protect= card and Sol Ring (as a stale or
    hand-edited report could): the page used to write both swaps."""
    text = rd.with_metadata(rd.deck_text(ORIGINAL), "Protect=Mana Leak")
    report = _advise(monkeypatch, tmp_path, text, "heuristic")
    report.recommendations = [
        SwapRecommendation("Beast Within", "add", "t", {"source": "test"}),
        SwapRecommendation("Seafloor Oracle", "add", "t", {"source": "test"}),
        SwapRecommendation("Cold-Eyed Selkie", "add", "t", {"source": "test"}),
        SwapRecommendation("Mana Leak", "cut", "t", {}),
        SwapRecommendation("Sol Ring", "cut", "t", {}),
        SwapRecommendation("Guardian Project", "cut", "t", {}),
    ]
    payload = _payload(monkeypatch, report, text)
    guards = {(r["guard"], r["cut"]) for r in payload["guard_refusals"]}
    assert ("protected_cards", "Mana Leak") in guards
    assert any(cut == "Sol Ring" for _g, cut in guards)
    assert "1 Mana Leak" in payload["proposed_text"]
    assert "1 Sol Ring" in payload["proposed_text"]
    removed = {e["card"]: e["applied"] for e in payload["removed"]}
    assert removed["Mana Leak"] is False and removed["Sol Ring"] is False
    # The third pair breaks no rule (a draw card for a draw card).
    assert removed["Guardian Project"] is True
    assert "Guardian Project" not in payload["proposed_text"]
    assert "Cold-Eyed Selkie" in payload["proposed_text"]


def test_web_audit_applies_nothing_when_the_guard_step_fails(
        monkeypatch, tmp_path):
    text = rd.deck_text(ORIGINAL)
    report = _advise(monkeypatch, tmp_path, text, "heuristic")

    def boom(*a, **k):
        raise RuntimeError("swap process file is broken")
    monkeypatch.setattr(user_guards, "filter_swaps", boom)
    payload = _payload(monkeypatch, report, text)
    assert payload["guard_error"] == "RuntimeError: swap process file is broken"
    assert not any(e["applied"] for e in payload["added"])
    assert not any(e["applied"] for e in payload["removed"])


# --------------------------------------------------------------------------- #
# Leftover a: rules text is read through card_text everywhere
# --------------------------------------------------------------------------- #

FACES_ONLY = ("Bonecrusher Giant // Stomp", "Murderous Rider // Swift End",
              "Fire // Ice", "Valakut Awakening // Valakut Stoneforge")


def test_fixture_multi_face_records_have_no_top_level_text():
    for name in FACES_ONLY:
        assert "oracle_text" not in CARDS[name], name
        assert CARDS[name]["card_faces"]


def test_swap_process_guards_reexport_the_one_reader():
    from commander_builder import swap_process_guards as guards
    assert guards.face_readings is card_text.face_readings
    assert guards.merged_card is card_text.merged_card


def test_advisor_role_helper_reads_the_faces(monkeypatch):
    from commander_builder import _advisor_role_helpers as helpers
    monkeypatch.setattr(ia, "lookup_card", lookup)
    # Read from the top level alone both were "threat" / "other".
    assert helpers._role_for_card("Murderous Rider") == "removal"   # Swift End
    assert helpers._role_for_card("Fire // Ice") == "draw"          # Ice draws


def test_builder_readers_see_every_face():
    from commander_builder import deck_builder as db
    assert "Stomp deals 2 damage" in db._oracle_of("Bonecrusher Giant", lookup)
    assert "Ice" not in db._oracle_of("Fire // Ice", lookup).split("\n//\n")[0]
    assert "Draw a card" in db._oracle_of("Fire // Ice", lookup)
    assert not db._is_land("Valakut Awakening", lookup)       # Instant // Land
    assert db._is_land("Command Tower", lookup)
    # A double-faced commander's pairing text is judged, not "unknown".
    status, _card = db._partner_status(
        "Birgi, God of Storytelling // Harnfel, Horn of Bounty", lookup)
    assert status == "no"


def test_build_assist_role_label_reads_the_faces(monkeypatch):
    from commander_builder import build_assist, scryfall_client
    monkeypatch.setattr(scryfall_client, "lookup_card", lookup)
    assert build_assist._cached_role("Murderous Rider") == "removal"


def test_adopt_resolves_and_classifies_a_faces_only_card():
    from commander_builder import adopt
    assert adopt._readable(card("Fire // Ice"))
    assert not adopt._readable({})
    assert not adopt._readable({"name": "Nothing"})


def test_judge_prompt_shows_a_faces_only_card():
    from commander_builder import _deck_judge_prompt as prompt
    text = prompt._oracle_block(["Murderous Rider"], lookup)
    assert "Destroy target creature or planeswalker" in text
    assert "{1}{B}{B}" in text and "// {1}{B}{B}" not in text


# --------------------------------------------------------------------------- #
# Leftover b: a malformed model reply is not a proposal
# --------------------------------------------------------------------------- #

def _input(tmp_path):
    from commander_builder.proposer import ProposerInput
    deck = tmp_path / DECK_NAME
    deck.write_text(rd.deck_text(ORIGINAL), encoding="utf-8")
    return ProposerInput(deck_path=deck, bracket=3)


def test_claude_propose_reads_a_well_formed_reply(monkeypatch, tmp_path):
    from commander_builder.proposer import ProposerConfig, claude_propose
    rd.llm_reply(monkeypatch, {"added": ["Beast Within"],
                               "removed": ["Mana Leak"], "rationale": "ok"})
    out = claude_propose(_input(tmp_path), ProposerConfig(use_claude=True))
    assert (out.added, out.removed) == (["Beast Within"], ["Mana Leak"])


@pytest.mark.parametrize("reply", [
    {"added": "Rhystic Study", "removed": ["Mana Leak"]},      # a string
    {"added": ["Beast Within"]},                               # a key missing
    {"swap": {"in": "Beast Within", "out": "Mana Leak"}},      # an inner object
])
def test_claude_propose_refuses_a_malformed_reply(monkeypatch, tmp_path, reply):
    from commander_builder.proposer import ProposerConfig, claude_propose
    rd.llm_reply(monkeypatch, reply)
    with pytest.raises(LLMJsonError, match="malformed or truncated"):
        claude_propose(_input(tmp_path), ProposerConfig(use_claude=True))


def test_claude_propose_refuses_a_reply_cut_off_at_the_token_limit(
        monkeypatch, tmp_path):
    from commander_builder.proposer import ProposerConfig, claude_propose
    rd.llm_reply(monkeypatch, {"added": ["Beast Within"],
                               "removed": ["Mana Leak"]},
                 stop_reason="max_tokens")
    with pytest.raises(LLMJsonError, match="cut off at max_tokens"):
        claude_propose(_input(tmp_path), ProposerConfig(use_claude=True))


def _auto(monkeypatch, tmp_path, reply, **kwargs):
    from commander_builder import proposer
    rd.install(monkeypatch, commander_page=rd.hakbal_page())
    rd.llm_reply(monkeypatch, reply, **kwargs)
    deck = _input(tmp_path).deck_path
    return proposer.auto_propose(
        deck, 3, {"added": ["Beast Within"], "removed": ["Mana Leak"],
                  "rationale": ""})


@pytest.mark.parametrize("reply", [
    {"adds": "Beast Within", "cuts": ["Mana Leak"], "rationale": ""},
    {"adds": ["Beast Within"], "rationale": ""},
    {"pair": {"add": "Beast Within", "cut": "Mana Leak"}},
])
def test_auto_propose_refuses_a_malformed_reply(monkeypatch, tmp_path, reply):
    with pytest.raises(RuntimeError, match="malformed or truncated"):
        _auto(monkeypatch, tmp_path, reply)


def test_auto_propose_refuses_a_reply_cut_off_at_the_token_limit(
        monkeypatch, tmp_path):
    with pytest.raises(RuntimeError, match="cut off at max_tokens"):
        _auto(monkeypatch, tmp_path,
              {"adds": ["Beast Within"], "cuts": ["Mana Leak"]},
              stop_reason="max_tokens")


# --------------------------------------------------------------------------- #
# Leftover d: the dashboard's mana value and curve
# --------------------------------------------------------------------------- #

def _dashboard(monkeypatch, tmp_path, main):
    from commander_builder import deck_dashboard as dash
    monkeypatch.setattr(dash, "lookup_card", lookup)
    body = "".join(f"{qty} {name}\n" for name, qty in main)
    deck = tmp_path / "[USER] Talrand [B3].dck"
    deck.write_text("[metadata]\nName=Talrand\n[Commander]\n"
                    f"1 Talrand, Sky Summoner\n[Main]\n{body}", encoding="utf-8")
    return dash.build_dashboard(deck)


def test_dashboard_counts_a_spell_with_a_land_on_the_back(monkeypatch, tmp_path):
    restoration = card("Sea Gate Restoration")
    assert card_text.card_type_line(restoration) == "Sorcery // Land"
    assert restoration["cmc"] == 7.0 and card("Ponder")["cmc"] == 1.0
    data = _dashboard(monkeypatch, tmp_path, [
        ("Island", 35), ("Sea Gate Restoration", 1), ("Ponder", 1)])
    tiles = data.to_dict()["stat_tiles"] if hasattr(data, "to_dict") else None
    tiles = tiles or data.stat_tiles
    assert tiles["lands"] == 35            # the spell is not a 36th land
    assert tiles["avg_cmc"] == 4.0         # (7 + 1) / 2


def test_dashboard_reads_the_front_cost_of_adventure_and_split_cards(
        monkeypatch, tmp_path):
    """Scryfall's ``cmc`` is the card's own mana value: the creature's for
    an adventure card (Murderous Rider 3, not 6) and both halves for a
    split card off the stack (Fire // Ice 4, rule 709.4b)."""
    rider = card("Murderous Rider")
    assert rider["mana_cost"] == "{1}{B}{B} // {1}{B}{B}" and rider["cmc"] == 3.0
    assert card("Fire // Ice")["cmc"] == 4.0
    data = _dashboard(monkeypatch, tmp_path, [
        ("Island", 35), ("Murderous Rider", 1), ("Ponder", 1)])
    tiles = data.to_dict()["stat_tiles"] if hasattr(data, "to_dict") else None
    tiles = tiles or data.stat_tiles
    assert tiles["avg_cmc"] == 2.0


def test_dashboard_falls_back_to_the_front_cost_when_no_mana_value(
        monkeypatch, tmp_path):
    from commander_builder import deck_dashboard as dash
    stripped = {k: v for k, v in card("Murderous Rider").items() if k != "cmc"}
    table = dict(BY_KEY)
    table[match_key("Murderous Rider")] = stripped
    data_lookup = lambda name, *a, **k: table.get(match_key(name))  # noqa: E731
    monkeypatch.setattr(dash, "lookup_card", data_lookup)
    deck = tmp_path / "[USER] Talrand [B3].dck"
    deck.write_text("[Commander]\n1 Talrand, Sky Summoner\n[Main]\n35 Island\n"
                    "1 Murderous Rider\n1 Ponder\n", encoding="utf-8")
    data = dash.build_dashboard(deck)
    tiles = data.to_dict()["stat_tiles"] if hasattr(data, "to_dict") else None
    tiles = tiles or data.stat_tiles
    assert tiles["avg_cmc"] == 2.0         # {1}{B}{B} is 3, not 6

