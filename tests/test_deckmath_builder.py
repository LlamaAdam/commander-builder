"""Round-5 deck-builder fixes (DM-01..05, DM-12, DM-22, DM-25) and the
hard guard: Sol Ring is never cut, a land never takes a spell's slot.

Card data, average decks and the commander page are real
(``_deckmath_fixture``); the lift matrix is stubbed at its three entry
points because the corpus is not a fixture."""
from __future__ import annotations

from collections import Counter

import pytest

from commander_builder import (
    corpus_themes,
    deck_builder as db,
    deck_builder_personalize as personalize,
    lift_analysis,
)
from commander_builder.collection import name_key
from commander_builder.dck_utils import count_main_cards, main_card_quantities
from commander_builder.deck_builder_manabase import build_manabase
from commander_builder.edhrec_client import AverageDeck, CardEntry, CommanderPage
from commander_builder.staples import (
    ROLE_TARGETS,
    classify_role_extended,
    is_basic_land,
    is_universal_staple,
    role_bucket,
)

from ._deckmath_fixture import average_deck, card, commander_page, lookup

pytestmark = pytest.mark.usefixtures("offline_game_changers")


@pytest.fixture(autouse=True)
def _fixture_lookup(monkeypatch):
    # enforce_color_identity reaches for scryfall_client.lookup_card.
    monkeypatch.setattr("commander_builder.scryfall_client.lookup_card", lookup)


def is_land(name):
    return db._is_land(name, lookup)


def role_of(name):
    record = lookup(name) or {}
    return classify_role_extended(record.get("oracle_text", "") or "",
                                  record.get("type_line", "") or "")


def build(commander, deck=None, page=None, bracket=3, **kw):
    opts = dict(
        fetch_avg=(lambda c, b: average_deck(deck)) if deck else (lambda c, b: None),
        fetch_page=(lambda c: commander_page(page)) if page else (lambda c: None),
        lookup=lookup, enable_lift=False, enable_steer=False,
        enable_corpus_norms=False,
    )
    opts.update(kw)
    return db._assemble(commander, bracket, **opts)


def main_of(result):
    return main_card_quantities(result.text)


def land_cards(result):
    return sum(q for n, q in main_of(result).items() if is_land(n))


def assert_legal(result, identity):
    """Exactly 100 cards, singleton, on colour."""
    main = main_of(result)
    assert count_main_cards(result.text) == 99
    for name, qty in main.items():
        record = lookup(name)
        assert record is not None, name
        if qty > 1:
            assert is_basic_land(name), name
        assert set(record.get("color_identity") or []) <= set(identity), name


def stub_lift(monkeypatch, candidates, scores):
    """Make the lift stage propose ``candidates`` with synergy ``scores``
    (a card not listed scores 0, as a card outside the vocabulary does)."""
    monkeypatch.setattr(lift_analysis, "lift_candidates", lambda *a, **k: [
        {"card": n, "key": name_key(n), "score": 3.0, "rationale": "lift"}
        for n in candidates])
    monkeypatch.setattr(lift_analysis, "_section_for", lambda m, b: ({}, None))
    table = {name_key(n): v for n, v in scores.items()}
    monkeypatch.setattr(
        lift_analysis, "lift_value",
        lambda section, a, b: (1.0 + table[a]) if table.get(a) else None)


LIFT = dict(commander="Giada, Font of Hope", bracket=3,
            matrix={"n_decks": 500}, reserved_keys=set(), role_of=role_of,
            ci_ok=lambda n: True)


# --- the hard guard ---------------------------------------------------------

def test_sol_ring_is_a_universal_staple_and_a_ramp_card():
    assert is_universal_staple("Sol Ring")
    assert role_of("Sol Ring") == role_of("Nature's Lore") == "ramp"
    assert personalize.never_cut("Sol Ring")
    assert not personalize.never_cut("Rampant Growth")
    assert personalize.never_cut("Rampant Growth", lambda n: True)


def test_lift_stage_never_swaps_sol_ring_out(monkeypatch):
    # The reproduced defect: "swapped Sol Ring for Nature's Lore". Sol
    # Ring is outside the lift vocabulary, so it scores 0, the lowest
    # score in the deck, and was the same-role card traded away.
    stub_lift(monkeypatch, ["Nature's Lore"],
              {"Nature's Lore": 2.0, "Rampant Growth": 1.0})
    deck = ["Sol Ring", "Rampant Growth", "Grizzly Bears"]
    out, notes, skipped = personalize.lift_swaps(deck, **LIFT)
    assert "Sol Ring" in out and skipped is None
    assert notes == ["swapped Rampant Growth for Nature's Lore - lift"]
    # Sol Ring the only ramp card: no swap at all, rather than Sol Ring.
    only = ["Sol Ring", "Grizzly Bears"]
    out, notes, _ = personalize.lift_swaps(only, **LIFT)
    assert out == only and notes == []
    # every other universal staple with a ramp role is held the same way
    rocks = ["Arcane Signet", "Mind Stone", "Fellwar Stone", "Thought Vessel"]
    out, notes, _ = personalize.lift_swaps(rocks, **LIFT)
    assert out == rocks and notes == []


def test_lift_stage_never_swaps_a_land_in(monkeypatch):
    # A fetch land classifies as "ramp" and costs 0.
    assert role_of("Arid Mesa") == "ramp" and is_land("Arid Mesa")
    stub_lift(monkeypatch, ["Arid Mesa", "Windswept Heath"],
              {"Arid Mesa": 5.0, "Windswept Heath": 5.0})
    deck = ["Rampant Growth", "Grizzly Bears"]
    out, notes, _ = personalize.lift_swaps(deck, is_land=is_land, **LIFT)
    assert out == deck and notes == []
    # without the guard's land test the swap is what used to happen
    out, _notes, _ = personalize.lift_swaps(deck, **LIFT)
    assert out == ["Arid Mesa", "Grizzly Bears"]


def _bias(deck, owned, **kw):
    owned_keys = frozenset(name_key(n) for n in owned)
    return personalize.apply_collection_bias(
        deck, collection=owned_keys, owned_pool=owned, ci_ok=lambda n: True,
        role_of=role_of, mv_of=lambda n: card(n)["cmc"],
        quality_of=lambda n: 0.0, reserved_keys=set(), **kw)


def test_collection_bias_never_swaps_a_land_in_or_sol_ring_out():
    owned = ["Evolving Wilds", "Terramorphic Expanse", "Prismatic Vista",
             "Fabled Passage"]
    deck = ["Birds of Paradise", "Mox Jasper", "Sol Ring", "Rampant Growth"]
    out, notes = _bias(deck, owned, is_land=is_land)
    assert out == deck and notes == []
    # an owned ramp SPELL may replace an unowned one, but never Sol Ring
    out, notes = _bias(["Sol Ring", "Rampant Growth"], ["Nature's Lore"],
                       is_land=is_land)
    assert out == ["Sol Ring", "Nature's Lore"]
    out, notes = _bias(["Sol Ring"], ["Nature's Lore"], is_land=is_land)
    assert out == ["Sol Ring"] and notes == []


def _steer(deck, pool, estimates, **kw):
    seen = iter(estimates)
    last = [None]

    def estimate(_text):
        last[0] = next(seen, last[0])
        return {"estimate": last[0]}

    opts = dict(target=3, render_fn=lambda names: "|".join(names),
                estimate_fn=estimate,
                is_game_changer=lambda n: n in ("Ancient Tomb", "Mana Vault"),
                is_fast_mana=lambda n: n in ("Sol Ring", "Mana Vault"),
                candidate_pool=pool, reserved_keys=set(),
                ci_ok=lambda n: True, gc_cap=3, fast_mana_gc_cap=3)
    opts.update(kw)
    return personalize.steer_bracket(deck, **opts)


def test_steer_never_adds_a_land_and_never_softens_sol_ring_away():
    deck = ["Grizzly Bears", "Rampant Growth", "Cultivate"]
    out, notes, _ = _steer(deck, ["Ancient Tomb"], [2, 2], is_land=is_land)
    assert out == deck
    assert any("no in-cap power card" in n for n in notes)
    # softening: Sol Ring is fast mana, and it stays.
    soft = ["Sol Ring", "Grizzly Bears"]
    out, notes, _ = _steer(soft, ["Llanowar Elves"], [4, 4], is_land=is_land)
    assert out == soft
    assert any("no power cards to trim" in n for n in notes)
    # a power card that is not a staple is still trimmed
    out, _notes, _ = _steer(["Sol Ring", "Mana Vault"], ["Llanowar Elves"],
                            [4, 3], is_land=is_land)
    assert out == ["Sol Ring", "Llanowar Elves"]


def test_steer_gives_up_the_least_played_card_not_the_last_one():
    deck = ["Rampant Growth", "Cultivate", "Sol Ring", "Kodama's Reach"]
    rank = {"Rampant Growth": (10.0, 100), "Cultivate": (60.0, 600),
            "Kodama's Reach": (50.0, 500)}
    out, _notes, _ = _steer(deck, ["Mana Vault"], [2, 3],
                            priority_of=lambda n: rank.get(n, (-1.0, -1)))
    assert out == ["Mana Vault", "Cultivate", "Sol Ring", "Kodama's Reach"]
    # no ranking: the tail, skipping Sol Ring wherever it sits
    out, _notes, _ = _steer(["Rampant Growth", "Cultivate", "Sol Ring"],
                            ["Mana Vault"], [2, 3])
    assert out == ["Rampant Growth", "Mana Vault", "Sol Ring"]


def test_corpus_norms_stage_keeps_sol_ring_and_refuses_lands():
    cluster = {"n_decks": 50, "role_medians": {"draw": 3},
               "signature_cards": [{"card": "Arid Mesa"},
                                   {"card": "Sign in Blood"}]}

    def bucket(name):
        record = lookup(name) or {}
        return role_bucket(record.get("oracle_text", "") or "",
                           record.get("type_line", "") or "")

    deck = ["Sol Ring", "Arcane Signet", "Mind Stone", "Grizzly Bears"]
    out, notes = corpus_themes.norms_steer(
        deck, label="test", cluster=cluster, role_of=bucket,
        ci_ok=lambda n: True, reserved_keys=set(),
        mv_of=lambda n: card(n)["cmc"], is_land=is_land)
    assert {"Sol Ring", "Arcane Signet", "Mind Stone"} <= set(out)
    assert "Arid Mesa" not in out
    assert all("Sol Ring" not in n.split(" for ")[0] for n in notes)


def test_revalidation_rejects_a_stage_that_broke_the_guard():
    prev = ["Sol Ring", "Rampant Growth"]
    ok = lambda n: True  # noqa: E731
    assert db._revalidate_swaps(
        prev, ["Nature's Lore", "Rampant Growth"], set(), ok, is_land
    ) == (prev, False)                                   # Sol Ring removed
    assert db._revalidate_swaps(
        prev, ["Sol Ring", "Arid Mesa"], set(), ok, is_land
    ) == (prev, False)                                   # a land came in
    good = ["Sol Ring", "Nature's Lore"]
    assert db._revalidate_swaps(prev, good, set(), ok, is_land) == (good, True)


def test_trim_drops_the_least_played_cards_and_never_sol_ring():
    deck = ["Birds of Paradise", "Cultivate", "Sol Ring", "Rampant Growth"]
    rank = {"Birds of Paradise": (5.0, 50), "Cultivate": (70.0, 700),
            "Rampant Growth": (40.0, 400)}
    score = lambda n: rank.get(n, (-1.0, -1))  # noqa: E731
    # Sol Ring is not on the page at all (lowest rank) and still stays.
    kept, dropped = db._trim_to_budget(deck, 2, score)
    assert kept == ["Cultivate", "Sol Ring"]
    assert dropped == ["Rampant Growth", "Birds of Paradise"] or \
        set(dropped) == {"Rampant Growth", "Birds of Paradise"}
    # no ranking: the tail goes, Sol Ring excepted
    kept, _ = db._trim_to_budget(["Cultivate", "Rampant Growth", "Sol Ring"], 2)
    assert kept == ["Cultivate", "Sol Ring"]
    # unowned cards go before owned ones
    kept, _ = db._trim_to_budget(deck, 3, score,
                                 owned=lambda n: n == "Birds of Paradise")
    assert kept == ["Birds of Paradise", "Cultivate", "Sol Ring"]


# --- DM-12: the land test reads the front face ------------------------------

@pytest.mark.parametrize("name, type_line", [
    ("Bala Ged Recovery", "Sorcery // Land"),
    ("Valakut Awakening", "Instant // Land"),
    ("Search for Azcanta", "Legendary Enchantment // Legendary Land"),
    ("Sea Gate Restoration", "Sorcery // Land"),
])
def test_spell_front_cards_are_not_lands(name, type_line):
    assert card(name)["type_line"] == type_line
    assert db._is_land(name, lookup) is False


def test_real_lands_are_lands():
    for name in ("Command Tower", "Ancient Tomb", "Arid Mesa", "Forest",
                 "Boseiju, Who Endures"):
        assert db._is_land(name, lookup) is True
    assert db._is_land("No Such Card", lookup) is False


# --- DM-02: seed land count is in cards, not names --------------------------

@pytest.mark.parametrize("deck, commander, real", [
    ("the_ur_dragon_upgraded", "The Ur-Dragon", 36),
    ("zhulodok_void_gorger_optimized", "Zhulodok, Void Gorger", 35),
    ("giada_font_of_hope", "Giada, Font of Hope", 34),
])
def test_seed_land_count_counts_copies(deck, commander, real):
    names = [c.name for c in average_deck(deck).cards]
    # the old count: one per NAME (a basic is listed once)
    by_name = db._count_lands(
        [n for n in names if name_key(n) != name_key(commander)], lookup)
    assert by_name < real - 2
    assert db._seed_land_count(names, {name_key(commander)}, 99, lookup) == real


# --- whole builds from real average decks -----------------------------------

def test_ur_dragon_build_keeps_its_land_plan_with_every_stage_on(monkeypatch):
    owned = ["Evolving Wilds", "Terramorphic Expanse", "Prismatic Vista",
             "Fabled Passage"]
    monkeypatch.setattr(db, "load_collection",
                        lambda p: frozenset(name_key(n) for n in owned))
    stub_lift(monkeypatch, ["Arid Mesa", "Windswept Heath", "Bloodstained Mire"],
              {"Arid Mesa": 9.0, "Windswept Heath": 9.0, "Bloodstained Mire": 9.0})
    result = build("The Ur-Dragon", "the_ur_dragon_upgraded",
                   collection_path="unused", owned_names=owned,
                   enable_lift=True, lift_matrix={"n_decks": 500},
                   enable_steer=True, power_pool=["Ancient Tomb"],
                   estimate_fn=lambda t: {"estimate": 2},
                   is_game_changer=lambda n: n == "Ancient Tomb",
                   is_fast_mana=lambda n: False)
    assert_legal(result, "WUBRG")
    main = main_of(result)
    assert main.get("Sol Ring") == 1
    assert main.get("Mox Jasper") == 1     # was swapped for a fetch land
    # 36 lands in the average deck, 36 planned, 36 in the file
    assert result.land_count == 36 == land_cards(result)
    assert result.nonland_count == 63
    assert result.lift_swaps == [] and result.owned_swaps == []
    assert not any("Ancient Tomb" in n and "added" in n for n in result.steer_notes)
    for name in owned + ["Arid Mesa", "Ancient Tomb"]:
        # a land may be in the deck only as one of its planned lands
        assert name not in result.text or is_land(name)


def test_builds_are_deterministic():
    first = build("The Ur-Dragon", "the_ur_dragon_upgraded")
    again = build("The Ur-Dragon", "the_ur_dragon_upgraded")
    assert first.text == again.text
    assert build("Giada, Font of Hope", page="giada-font-of-hope").text == \
        build("Giada, Font of Hope", page="giada-font-of-hope").text


def test_colorless_commander_keeps_its_utility_lands():
    result = build("Zhulodok, Void Gorger", "zhulodok_void_gorger_optimized",
                   bracket=4)
    assert_legal(result, "")
    main = main_of(result)
    for land in ("Ancient Tomb", "Eldrazi Temple"):
        assert main.get(land) == 1
    assert result.manabase.kept_seed_lands == 29      # every nonbasic land
    assert result.manabase.degraded is False
    assert result.land_count == 35 == land_cards(result)
    assert main.get("Wastes") == 35 - 29
    assert not any("unavailable" in l for l in result.manabase.format_lines())


def test_colorless_manabase_unit():
    kept = ["Ancient Tomb", "Eldrazi Temple"]
    mb = build_manabase([], [], kept, 37, lookup=lookup)
    assert mb.lands == kept and mb.basics == {"Wastes": 35}
    assert mb.summary.degraded is False and mb.summary.kept_seed_lands == 2
    assert mb.summary.land_count == 37
    # identity unresolved: the seed lands are still kept, and it says so
    mb = build_manabase([], [], kept, 37, lookup=lookup, identity_resolved=False)
    assert mb.lands == kept and mb.summary.degraded is True


def test_land_floor_is_read_from_the_targets_table_and_enforced():
    targets, floors = db._build_quotas()
    assert floors["land"] == db._land_floor() == 35
    assert targets["land"] == 37
    assert targets["ramp"] == ROLE_TARGETS["ramp"]
    # Giada's average deck runs 34 lands: the build holds 35.
    result = build("Giada, Font of Hope", "giada_font_of_hope",
                   "giada-font-of-hope")
    assert_legal(result, "W")
    assert result.land_count == 35 == land_cards(result)


def test_trim_uses_the_commander_page_not_the_alphabet():
    # One card has to go (34 -> 35 lands). The list ends "... Serra the
    # Benevolent" (planeswalkers last), which is what the tail-trim cut.
    names = [c.name for c in average_deck("giada_font_of_hope").cards]
    spells = [n for n in names if not is_land(n)]
    assert spells[-1] == "Serra the Benevolent"
    result = build("Giada, Font of Hope", "giada_font_of_hope",
                   "giada-font-of-hope")
    page = db._PagePriority(None, "Giada, Font of Hope",
                            page=commander_page("giada-font-of-hope"))
    assert page.available()
    least = min((n for n in spells if not is_universal_staple(n)),
                key=lambda n: (page.of(n), -spells.index(n)))
    assert result.trimmed == [least] == ["Brave the Elements"]
    main = main_of(result)
    for keeper in ("Serra the Benevolent", "Land Tax", "Smothering Tithe",
                   "Luminarch Ascension", "Sol Ring"):
        assert main.get(keeper) == 1
    # no page: the old order is the fallback, and Sol Ring still stays
    no_page = build("Giada, Font of Hope", "giada_font_of_hope")
    assert no_page.trimmed == ["Serra the Benevolent"]


# --- DM-04: the commander-page fallback -------------------------------------

def _role_counts(result):
    counts = Counter()
    for name in main_of(result):
        if is_land(name):
            continue
        record = lookup(name)
        role = role_bucket(record.get("oracle_text", "") or "",
                           record.get("type_line", "") or "")
        counts["finisher" if role == "win_condition" else role] += 1
        if "Creature" in record["type_line"].split("//")[0]:
            counts["_creatures"] += 1
    return counts


def test_fallback_build_fills_role_quotas_before_creatures():
    result = build("Giada, Font of Hope", page="giada-font-of-hope")
    assert result.source == "commander-page fallback"
    assert_legal(result, "W")
    counts = _role_counts(result)
    # It was 52 creatures, 3 ramp, 2 removal.
    for role in ("ramp", "draw", "removal", "wipe"):
        assert counts[role] >= ROLE_TARGETS[role], (role, dict(counts))
    assert counts["_creatures"] <= 35
    assert result.padded_basics == 0 and result.warnings == []
    assert result.trimmed == []
    assert main_of(result).get("Sol Ring") == 1
    assert result.land_count == land_cards(result) >= 35


def test_thin_page_is_stamped_and_warned_about():
    full = commander_page("giada-font-of-hope")
    thin = CommanderPage("Giada, Font of Hope", "giada-font-of-hope", "",
                         top_cards=full.category_lists["Creatures"][:20])
    result = db._assemble(
        "Giada, Font of Hope", 3, fetch_avg=lambda c, b: None,
        fetch_page=lambda c: thin, lookup=lookup, enable_lift=False,
        enable_steer=False, enable_corpus_norms=False)
    assert_legal(result, "W")
    assert result.nonland_count == 20 and result.land_count == 79
    # a 40-land plan leaves 59 spell slots; the page filled 20 of them
    assert result.padded_basics == 39
    assert f"BasicsPadded={result.padded_basics} (Plains {result.padded_basics})" \
        in result.text
    assert len(result.warnings) == 1
    assert "filled with basic lands" in result.warnings[0]
    assert result.warnings[0].isascii()


# --- DM-25: "any number of copies" ------------------------------------------

def test_any_number_card_gets_the_spare_slots_not_basics():
    assert "A deck can have any number of cards named Rat Colony" in \
        card("Rat Colony")["oracle_text"]
    spells = ["Rat Colony", "Sol Ring", "Thrumming Stone", "Dark Ritual",
              "Sign in Blood", "Go for the Throat", "Toxic Deluge",
              "Reanimate", "Mind Stone", "Swamp"]
    seed = AverageDeck("Marrow-Gnawer", "marrow-gnawer", "u", None, None,
                       [CardEntry(n) for n in spells])
    result = db._assemble(
        "Marrow-Gnawer", 3, fetch_avg=lambda c, b: seed,
        fetch_page=lambda c: None, lookup=lookup, enable_lift=False,
        enable_steer=False, enable_corpus_norms=False)
    main = main_of(result)
    assert count_main_cards(result.text) == 99
    lands = main["Swamp"]
    assert 35 <= lands <= 40 and result.land_count == lands
    assert main["Rat Colony"] == 99 - lands - 8        # it was 1 (+ 89 Swamp)
    assert result.padded_basics == 0
    assert all(q == 1 for n, q in main.items()
               if n not in ("Rat Colony", "Swamp"))


def test_adopt_never_suggests_a_land_for_a_spell(monkeypatch):
    from commander_builder import adopt
    stub_lift(monkeypatch, ["Arid Mesa"], {"Arid Mesa": 5.0})
    deck = ("[Commander]\n1 Rhys the Redeemed\n[Main]\n1 Rampant Growth\n"
            "1 Grizzly Bears\n1 Forest\n")
    out = adopt.personalize_suggestions(
        deck, preferences=None, protected=[], lookup=lookup,
        matrix={"n_decks": 500})
    assert out["suggestions"] == []


def test_manabase_report_counts_basics_without_a_lookup():
    from commander_builder.deck_builder_manabase import manabase_report

    def no_basics(name):
        return None if is_basic_land(name) else lookup(name)

    deck = ("[Commander]\n1 Rhys the Redeemed\n[Main]\n1 Grizzly Bears\n"
            "20 Forest\n17 Plains\n")
    report = manabase_report(deck, lookup=no_basics)
    assert report["land_count"] == 37 and report["lookup_failures"] == 0
    assert report["per_color"]["G"]["land_sources"] == 20
    assert report["per_color"]["W"]["land_sources"] == 17
