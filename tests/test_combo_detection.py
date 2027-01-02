"""Tests for infinite-combo detection (F3)."""
from __future__ import annotations

import json

import pytest

from commander_builder import combo_detection
from commander_builder.combo_detection import (
    assess_deck_brackets, combo_bracket_floor, detect_combos_in_deck,
    is_game_ending, load_combos, one_piece_away, refresh_combos,
)


def _deck(*cards: str) -> str:
    body = "[metadata]\nName=T\n[Commander]\n1 Atraxa, Praetors' Voice\n[Main]\n"
    body += "".join(f"1 {c}\n" for c in cards)
    return body


def test_detects_combo_when_all_cards_present():
    deck = _deck("Thassa's Oracle", "Demonic Consultation", "Sol Ring")
    found = detect_combos_in_deck(deck, combos=combo_detection._FALLBACK)
    keys = [tuple(c["cards"]) for c in found]
    assert ("Thassa's Oracle", "Demonic Consultation") in keys


def test_no_combo_when_a_piece_is_missing():
    deck = _deck("Thassa's Oracle", "Sol Ring")  # missing Consultation
    found = detect_combos_in_deck(deck, combos=combo_detection._FALLBACK)
    assert all(set(c["cards"]) - {"Thassa's Oracle"} for c in found)
    assert not any(set(c["cards"]) <= {"thassa's oracle", "sol ring"} for c in found)


def test_detection_is_case_insensitive():
    deck = _deck("KIKI-JIKI, MIRROR BREAKER", "restoration angel")
    found = detect_combos_in_deck(deck, combos=combo_detection._FALLBACK)
    assert any(set(c["cards"]) == {"Kiki-Jiki, Mirror Breaker", "Restoration Angel"}
               for c in found)


def test_results_sorted_by_popularity():
    combos = [
        {"cards": ["A", "B"], "produces": "x", "popularity": 5},
        {"cards": ["C", "D"], "produces": "y", "popularity": 99},
    ]
    deck = _deck("A", "B", "C", "D")
    found = detect_combos_in_deck(deck, combos=combos)
    assert [c["popularity"] for c in found] == [99, 5]


def test_refresh_writes_compact_db(tmp_path):
    page1 = json.dumps({"results": [
        {"uses": [{"card": {"name": "Hullbreaker Horror"}}, {"card": {"name": "Sol Ring"}}],
         "produces": [{"feature": {"name": "Infinite colorless mana"}}],
         "popularity": 314670, "identity": "U"},
        {"uses": [{"card": {"name": "Solo Card"}}],  # <2 cards → skipped
         "produces": [], "popularity": 10},
    ], "next": "PAGE2"})
    page2 = json.dumps({"results": [
        {"uses": [{"card": {"name": "Kiki-Jiki, Mirror Breaker"}},
                  {"card": {"name": "Restoration Angel"}}],
         "produces": [{"feature": {"name": "Infinite creatures"}}],
         "popularity": 50000, "identity": "R/W"},
    ], "next": None})
    pages = {"PAGE2": page2}

    def fake_opener(url):
        return pages.get(url, page1)

    out = tmp_path / "combos.json"
    n = refresh_combos(top_n=100, page_size=2, out_path=out, _opener=fake_opener)
    assert n == 2  # the 1-card variant was skipped
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["count"] == 2
    assert data["combos"][0]["cards"] == ["Hullbreaker Horror", "Sol Ring"]
    assert data["combos"][0]["produces"] == "Infinite colorless mana"


def test_load_combos_prefers_written_db(tmp_path, monkeypatch):
    out = tmp_path / "combos.json"
    out.write_text(json.dumps({"combos": [{"cards": ["X", "Y"], "produces": "z"}]}),
                   encoding="utf-8")
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", out)
    combos = load_combos()
    assert combos == [{"cards": ["X", "Y"], "produces": "z"}]


def test_load_combos_falls_back_when_no_db(tmp_path, monkeypatch):
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", tmp_path / "nope.json")
    assert load_combos() == combo_detection._FALLBACK


# --------------------------------------------------------------------------- #
# bracket awareness
# --------------------------------------------------------------------------- #
def test_is_game_ending_matches_win_and_infinite():
    assert is_game_ending({"produces": "Win the game"})
    assert is_game_ending({"produces": "Infinite colorless mana"})
    assert not is_game_ending({"produces": "Card advantage"})


def test_combo_bracket_floor_two_card_infinite_is_b4():
    combo = {"cards": ["A", "B"], "produces": "Win the game"}
    assert combo_bracket_floor(combo) == 4


def test_combo_bracket_floor_three_card_infinite_is_b3():
    combo = {"cards": ["A", "B", "C"], "produces": "Win the game"}
    assert combo_bracket_floor(combo) == 3


def test_combo_bracket_floor_value_combo_is_b1():
    combo = {"cards": ["A", "B"], "produces": "Draw two cards"}
    assert combo_bracket_floor(combo) == 1


def test_assess_flags_two_card_combo_as_violation_below_b4():
    # Thassa's Oracle + Demonic Consultation = two-card win -> floor B4.
    deck = _deck("Thassa's Oracle", "Demonic Consultation")
    res = assess_deck_brackets(deck, bracket=2, combos=combo_detection._FALLBACK)
    assert res["recommended_bracket"] == 4
    assert not res["within_bracket"]
    assert any("Thassa's Oracle" in c["cards"] for c in res["violations"])
    # every detected combo is annotated with its floor + game_ending flag
    assert all("bracket_floor" in c and "game_ending" in c for c in res["combos"])


def test_assess_within_bracket_when_target_meets_floor():
    deck = _deck("Thassa's Oracle", "Demonic Consultation")
    res = assess_deck_brackets(deck, bracket=4, combos=combo_detection._FALLBACK)
    assert res["within_bracket"] and res["violations"] == []
    assert res["recommended_bracket"] == 4


def test_assess_clean_deck_has_no_pressure():
    deck = _deck("Sol Ring", "Llanowar Elves")
    res = assess_deck_brackets(deck, bracket=1, combos=combo_detection._FALLBACK)
    assert res["combos"] == [] and res["recommended_bracket"] == 1
    assert res["within_bracket"]


# --------------------------------------------------------------------------- #
# Combo SPEED, not card count (WotC B3: no *early-game* two-card infinites)
#
# The floor used to be 4 for every game-ending combo of <= 2 cards. That is a
# stricter rule than the real one: B3 "Upgraded" explicitly ALLOWS late-game
# two-card infinites, so the old behavior slammed ordinary upgraded decks to
# B4. Speed is proxied by the combo's combined mana value.
# --------------------------------------------------------------------------- #

def _mv_lookup(**mvs):
    """Build a Scryfall-shaped lookup over ``name -> cmc``. Unlisted names
    resolve to None (the cold-cache / unknown-card case)."""
    table = {k.replace("_", " "): v for k, v in mvs.items()}
    return lambda name: ({"cmc": table[name]} if name in table else None)


def test_cheap_two_card_combo_still_floors_4():
    """A 3-mana pair IS assemblable in the early game — the exact case the
    WotC rule restricts. Floor stays 4."""
    combo = {"cards": ["Thassa's Oracle", "Demonic Consultation"],
             "produces": "Win the game"}
    lookup = _mv_lookup(**{"Thassa's_Oracle": 2.0, "Demonic_Consultation": 1.0})
    assert combo_bracket_floor(combo, lookup=lookup) == 4


def test_expensive_two_card_combo_floors_3_not_4():
    """REPINNED 2026-12-19 (name kept so history stays greppable): floor
    4, not 3. Mikaeus + Triskelion is 12 total mana and the 2025-10-21
    rules ("no two-card combos before turn six") let B3 run it. WotC's
    Commander Brackets update of 2026-12-14 deleted "before turn six":
    "If you want two-card combos, you need to move up to Bracket 4."
    The pair is still DESCRIBED as late-game (is_late_game_combo); that
    no longer buys a lower floor."""
    from commander_builder.combo_detection import is_late_game_combo
    combo = {"cards": ["Mikaeus, the Unhallowed", "Triskelion"],
             "produces": "Infinite damage"}
    lookup = _mv_lookup(**{"Mikaeus,_the_Unhallowed": 6.0, "Triskelion": 6.0})
    assert combo_bracket_floor(combo, lookup=lookup) == 4
    assert is_late_game_combo(combo, lookup=lookup) is True


def test_late_game_threshold_is_inclusive():
    """Pin the documented constant's boundary: >= _LATE_GAME_COMBO_MV is
    late, one below it is early.

    REPINNED 2026-12-19: the boundary is asserted on the descriptive
    ``is_late_game_combo`` now. It used to be asserted through
    ``combo_bracket_floor`` (3 at the boundary, 4 below); since the
    2026-12-14 rules the floor is 4 on BOTH sides, which is asserted
    too so a speed exemption cannot quietly come back."""
    from commander_builder.combo_detection import (
        _LATE_GAME_COMBO_MV, is_late_game_combo,
    )
    at = {"cards": ["A", "B"], "produces": "Win the game"}
    late = _mv_lookup(A=_LATE_GAME_COMBO_MV - 1, B=1)
    early = _mv_lookup(A=_LATE_GAME_COMBO_MV - 2, B=1)
    assert is_late_game_combo(at, lookup=late) is True
    assert is_late_game_combo(at, lookup=early) is False
    assert is_late_game_combo(at, lookup=lambda n: None) is None
    assert combo_bracket_floor(at, lookup=late) == 4
    assert combo_bracket_floor(at, lookup=early) == 4


def test_unresolvable_combo_keeps_the_strict_floor_of_4():
    """Conservative on missing data. Over-flagging a late combo costs a deck
    one bracket of headroom; under-flagging an early one silently passes a
    deck that breaks the B3 rule."""
    combo = {"cards": ["A", "B"], "produces": "Win the game"}
    assert combo_bracket_floor(combo, lookup=lambda n: None) == 4


def test_partially_resolvable_combo_keeps_the_strict_floor_of_4():
    """A partial sum UNDERSTATES the cost, which would push an expensive
    combo below the threshold and produce the strict floor for the wrong
    reason. All-or-nothing: unknown is its own answer."""
    combo = {"cards": ["A", "B"], "produces": "Win the game"}
    # A alone already clears the late-game bar; B is unknown.
    assert combo_bracket_floor(combo, lookup=_mv_lookup(A=9)) == 4


def test_lookup_raising_keeps_the_strict_floor_of_4():
    """An injected lookup that blows up is missing data, not a crash."""
    def _boom(_name):
        raise RuntimeError("scryfall exploded")
    combo = {"cards": ["A", "B"], "produces": "Win the game"}
    assert combo_bracket_floor(combo, lookup=_boom) == 4


def test_combo_bracket_floor_is_backward_compatible_single_arg():
    """One-argument calls (bracket_estimator, assess_deck_brackets, and the
    pre-existing tests above) must keep working, and with no populated
    Scryfall cache they must keep returning the strict floor."""
    combo = {"cards": ["Nonexistent Card QQQ", "Nonexistent Card ZZZ"],
             "produces": "Win the game"}
    assert combo_bracket_floor(combo) == 4


def test_default_lookup_never_touches_the_network(monkeypatch):
    """The default resolver is CACHE-ONLY by contract: combo_bracket_floor
    runs per combo inside bracket_estimator, which runs per deck inside
    pool_curator loops and per iteration inside deck_builder's steer loop.
    A network round-trip in any of those is unacceptable."""
    from commander_builder import scryfall_client

    def _no_network(*a, **kw):
        raise AssertionError("combo_bracket_floor hit the network")

    def _no_fetching_lookup(*a, **kw):
        raise AssertionError("used the fetching lookup, not the cache reader")

    monkeypatch.setattr(scryfall_client.urllib.request, "urlopen", _no_network)
    monkeypatch.setattr(scryfall_client, "lookup_card", _no_fetching_lookup)
    combo = {"cards": ["Sol Ring", "Mana Crypt"], "produces": "Infinite mana"}
    assert combo_bracket_floor(combo) in (3, 4)


def test_cached_scryfall_reads_the_disk_snapshot(tmp_path, monkeypatch):
    """The cache-only reader resolves what ordinary lookup_card traffic has
    already persisted, and returns None (not a crash) for a cold entry."""
    from commander_builder import combo_detection as cd

    def _fake_cache_path(name):
        return tmp_path / f"{name.lower().replace(' ', '_')}.json"

    monkeypatch.setattr(
        "commander_builder.scryfall_client._cache_path", _fake_cache_path)
    (tmp_path / "warm_card.json").write_text(
        json.dumps({"cmc": 5.0}), encoding="utf-8")

    assert cd._cached_scryfall("Warm Card") == {"cmc": 5.0}
    assert cd._cached_scryfall("Cold Card") is None
    # A corrupt snapshot degrades to None rather than raising.
    (tmp_path / "bad_card.json").write_text("{not json", encoding="utf-8")
    assert cd._cached_scryfall("Bad Card") is None


def test_three_card_combo_floor_is_unaffected_by_speed():
    """3+ cards still floors at 3 on the setup heuristic — the MV rule only
    disambiguates the two-card case the WotC rule names."""
    cheap = {"cards": ["A", "B", "C"], "produces": "Win the game"}
    assert combo_bracket_floor(cheap, lookup=_mv_lookup(A=0, B=0, C=0)) == 3


def test_non_game_ending_combo_floor_is_1_without_any_lookup():
    """No bracket pressure means no reason to resolve mana values at all."""
    def _boom(_name):
        raise AssertionError("should not have resolved a value combo")
    combo = {"cards": ["A", "B"], "produces": "Draw two cards"}
    assert combo_bracket_floor(combo, lookup=_boom) == 1


# --------------------------------------------------------------------------- #
# Reanimation-aware speed pricing (round-2 bracket-floor correctness pass)
#
# Summing PRINTED mana values mis-priced reanimator combos: Worldgorger
# Dragon (6) + Animate Dead (2) summed to 8 >= _LATE_GAME_COMBO_MV and read
# as "late-game B3-legal", though the real line assembles for ~3 mana via
# the graveyard. Under-flagging early combos is the failure this module
# exists to prevent, so a creature partnered with a reanimation piece is
# priced at min(printed MV, reanimation MV). Oracle fixtures come from
# tests/fixtures/real_oracles.py per repo discipline — never synthesized.
# --------------------------------------------------------------------------- #

from tests.fixtures.real_oracles import ORACLES


def _scry(name: str, cmc: float) -> dict:
    """Scryfall-shaped dict: real oracle fixture + mana value."""
    return {"cmc": float(cmc), **ORACLES[name]}


_WORLDGORGER_COMBO = {"cards": ["Worldgorger Dragon", "Animate Dead"],
                      "produces": "Infinite mana/loops"}

_WORLDGORGER_LOOKUP_TABLE = {
    "Worldgorger Dragon": _scry("Worldgorger Dragon", 6.0),
    "Animate Dead": _scry("Animate Dead", 2.0),
}


def test_worldgorger_animate_dead_prices_early_and_floors_4():
    """THE regression pin. Printed sum is 8 (>= the late-game threshold of
    7) — the old printed-MV rule floored this at 3. Effective cost is
    Animate Dead (2) + min(Worldgorger 6, Animate Dead 2) = 4 -> early ->
    floor B4."""
    lookup = _WORLDGORGER_LOOKUP_TABLE.get
    assert combo_detection._combined_mana_value(
        _WORLDGORGER_COMBO, lookup) == 4.0
    assert combo_bracket_floor(_WORLDGORGER_COMBO, lookup=lookup) == 4


def test_reanimation_offline_fallback_works_without_oracle_text():
    """Cold snapshot cache offline path: the hard-tagged name set alone
    must reprice — lookup yields only cmc (no oracle_text, no type_line;
    unknown type reprices, the strict direction)."""
    table = {"Worldgorger Dragon": {"cmc": 6.0}, "Animate Dead": {"cmc": 2.0}}
    assert combo_bracket_floor(_WORLDGORGER_COMBO, lookup=table.get) == 4


def test_every_hard_tagged_reanimation_spell_is_recognized_by_name():
    """The offline fallback set covers the canonical reanimation package
    even with zero oracle data."""
    for name in ("Animate Dead", "Necromancy", "Dance of the Dead",
                 "Reanimate", "Persist", "Life // Death", "Victimize",
                 "Corpse Dance"):
        assert combo_detection._is_reanimation_spell(name, {}), name
        assert combo_detection._is_reanimation_spell(name.upper(), {}), name


def test_reanimation_patterns_match_real_oracle_text_without_the_tag():
    """The oracle-text patterns must classify unlisted cards with real
    reanimation wording (fixture texts under a name NOT in the hard set),
    so future reanimation printings are caught when snapshots exist."""
    for fixture in ("Animate Dead", "Dance of the Dead", "Necromancy",
                    "Reanimate", "Persist", "Corpse Dance"):
        assert combo_detection._is_reanimation_spell(
            "Untagged Future Spell", ORACLES[fixture]), fixture


def test_reanimation_patterns_reject_non_reanimation_recursion():
    """Hand recursion (Eternal Witness), small-permanent recursion (Sun
    Titan), and the reanimation TARGET itself (Worldgorger Dragon) must
    not classify — repricing on generic recursion would floor half of
    every graveyard deck's value combos at B4."""
    for fixture in ("Eternal Witness", "Sun Titan", "Worldgorger Dragon",
                    "Damnation"):
        assert not combo_detection._is_reanimation_spell(
            "Untagged Card", ORACLES[fixture]), fixture


def test_victimize_pattern_gap_is_carried_by_the_hard_tag():
    """Victimize's return clause names the creature cards a sentence
    earlier — out of clause-bound pattern reach. The hard tag carries it;
    this documents that an untagged copy of the text would NOT match (so
    the fixture keeps the gap visible if the patterns ever widen)."""
    assert combo_detection._is_reanimation_spell(
        "Victimize", ORACLES["Victimize"])
    assert not combo_detection._is_reanimation_spell(
        "Untagged Sac Reanimator", ORACLES["Victimize"])


def test_cheap_partner_keeps_its_printed_cost_under_the_min():
    """min(printed, reanimation MV): a partner CHEAPER than the
    reanimation spell is just cast — its printed MV stands. Reanimation
    piece 5 + creature partner 1 -> 5 + min(1, 5) = 6, not 10."""
    table = {
        "Pricey Reanimation": {"cmc": 5.0, **ORACLES["Reanimate"]},
        "Cheap Creature": {"cmc": 1.0,
                           "type_line": "Creature — Goblin",
                           "oracle_text": ""},
    }
    combo = {"cards": ["Pricey Reanimation", "Cheap Creature"],
             "produces": "Win the game"}
    assert combo_detection._combined_mana_value(combo, table.get) == 6.0


def test_non_creature_partner_is_never_repriced():
    """Reanimation cheats out CREATURE cards; a resolvable non-creature
    partner keeps its printed MV, so an expensive enchantment + Animate
    Dead stays a late-game pair.

    REPINNED 2026-12-19: the pricing half is unchanged; the floor half
    was 3 ("late-game pair") and is 4 since the 2026-12-14 rules bar
    every two-card combo below Bracket 4."""
    table = {
        "Animate Dead": _scry("Animate Dead", 2.0),
        "Huge Enchantment": {"cmc": 6.0, "type_line": "Enchantment",
                             "oracle_text": ""},
    }
    combo = {"cards": ["Huge Enchantment", "Animate Dead"],
             "produces": "Win the game"}
    assert combo_detection._combined_mana_value(combo, table.get) == 8.0
    assert combo_detection.is_late_game_combo(combo, lookup=table.get) is True
    assert combo_bracket_floor(combo, lookup=table.get) == 4


def test_unknown_partner_type_reprices_in_the_strict_direction():
    """No type_line -> treated as reanimation-eligible: repricing can only
    LOWER effective cost, i.e. floor B4 — conservative, never permissive."""
    table = {
        "Animate Dead": _scry("Animate Dead", 2.0),
        "Mystery Partner": {"cmc": 9.0},
    }
    combo = {"cards": ["Mystery Partner", "Animate Dead"],
             "produces": "Win the game"}
    assert combo_bracket_floor(combo, lookup=table.get) == 4


def test_reanimation_combo_with_unresolvable_piece_stays_floor_4():
    """Missing-data behavior unchanged: any unresolvable piece -> MV
    unknown -> the conservative B4 default (unknown -> early)."""
    table = {"Animate Dead": _scry("Animate Dead", 2.0)}
    combo = {"cards": ["Totally Unknown Dragon", "Animate Dead"],
             "produces": "Win the game"}
    assert combo_bracket_floor(combo, lookup=table.get) == 4


def test_non_reanimation_pairs_keep_the_printed_sum():
    """No reanimation piece -> the printed-MV sum is untouched.

    REPINNED 2026-12-19: Sanguine Bond + Exquisite Blood was "the
    canonical late-game B3 pair" and this asserted floor 3. It is the
    canonical casualty of WotC's update of 2026-12-14: an 11-mana
    two-card combo is still a two-card combo, so the floor is 4."""
    lookup = _mv_lookup(**{"Sanguine_Bond": 5.0, "Exquisite_Blood": 6.0})
    combo = {"cards": ["Sanguine Bond", "Exquisite Blood"],
             "produces": "Infinite life drain"}
    assert combo_detection._combined_mana_value(combo, lookup) == 11.0
    assert combo_bracket_floor(combo, lookup=lookup) == 4


def test_split_card_oracle_text_is_read_from_card_faces():
    """Life // Death keeps oracle text on card_faces (Scryfall split
    layout); _oracle_text must join faces so the Death half's real text
    ("Return all creature cards from your graveyard to the battlefield.")
    reaches the patterns. Face texts sourced verbatim from Scryfall —
    real_oracles.py's flat shape can't represent split cards."""
    life_death = {
        "cmc": 2.0,
        "type_line": "Sorcery // Sorcery",
        "card_faces": [
            {"name": "Life",
             "oracle_text": ("All lands you control become 1/1 creatures "
                             "until end of turn. They're still lands.")},
            {"name": "Death",
             "oracle_text": ("As an additional cost to cast this spell, "
                             "pay 1 life for each creature card in your "
                             "graveyard.\nReturn all creature cards from "
                             "your graveyard to the battlefield.")},
        ],
    }
    assert "Return all creature cards" in combo_detection._oracle_text(
        life_death)
    # Pattern path (untagged name) AND the hard tag both classify it.
    assert combo_detection._is_reanimation_spell("Untagged Split", life_death)
    assert combo_detection._is_reanimation_spell("Life // Death", {})


def test_one_piece_away_reprices_reanimation_completions():
    """The advisor row for completing Worldgorger + Animate Dead must
    carry the early-game B4 floor — a B2/B3 deck gets warned off adding
    the missing piece."""
    deck = _deck("Animate Dead")
    rows = one_piece_away(
        deck, combos=[_WORLDGORGER_COMBO],
        lookup=_WORLDGORGER_LOOKUP_TABLE.get)
    assert [r["missing"] for r in rows] == ["Worldgorger Dragon"]
    assert rows[0]["bracket_floor"] == 4


# --------------------------------------------------------------------------- #
# one_piece_away — "am I ONE card short?" (the actionable question)
# --------------------------------------------------------------------------- #

_OPA_COMBOS = [
    {"cards": ["Thassa's Oracle", "Demonic Consultation"],
     "produces": "Win the game", "popularity": 100},
    {"cards": ["Kiki-Jiki, Mirror Breaker", "Restoration Angel"],
     "produces": "Infinite creatures", "popularity": 900},
    {"cards": ["Underworld Breach", "Lion's Eye Diamond", "Brain Freeze"],
     "produces": "Win the game", "popularity": 500},
    {"cards": ["Sanguine Bond", "Exquisite Blood"],
     "produces": "Infinite life drain", "popularity": 700},
]


def test_one_piece_away_finds_the_single_missing_card():
    deck = _deck("Thassa's Oracle", "Sol Ring")
    rows = one_piece_away(deck, combos=_OPA_COMBOS)
    assert [r["missing"] for r in rows] == ["Demonic Consultation"]
    row = rows[0]
    assert row["have"] == ["Thassa's Oracle"]
    assert row["cards"] == ["Thassa's Oracle", "Demonic Consultation"]
    assert row["produces"] == "Win the game"
    assert row["popularity"] == 100


def test_one_piece_away_ignores_combos_the_deck_already_has():
    """A complete combo is detect_combos_in_deck's job — reporting it here
    too would tell the user to add a card they already run."""
    deck = _deck("Thassa's Oracle", "Demonic Consultation")
    assert one_piece_away(deck, combos=_OPA_COMBOS) == []


def test_one_piece_away_ignores_two_away_combos():
    """Two missing pieces is a rebuild suggestion, not a card
    recommendation — the whole point of the cut is actionability."""
    deck = _deck("Underworld Breach", "Sol Ring")  # 2 of 3 pieces missing
    assert one_piece_away(deck, combos=_OPA_COMBOS) == []


def test_one_piece_away_handles_three_card_combos():
    """Exactly-one-missing works at any combo size."""
    deck = _deck("Underworld Breach", "Lion's Eye Diamond")
    rows = one_piece_away(deck, combos=_OPA_COMBOS)
    assert [r["missing"] for r in rows] == ["Brain Freeze"]
    assert rows[0]["have"] == ["Underworld Breach", "Lion's Eye Diamond"]


def test_one_piece_away_is_sorted_by_popularity_desc():
    """Feeds a card-scoring formula: the most-played line comes first."""
    deck = _deck("Thassa's Oracle", "Kiki-Jiki, Mirror Breaker",
                 "Sanguine Bond")
    rows = one_piece_away(deck, combos=_OPA_COMBOS)
    assert [r["popularity"] for r in rows] == [900, 700, 100]


def test_one_piece_away_carries_the_bracket_floor_completion_would_create():
    """So a B2 deck gets WARNED off the same row a B4 deck gets tempted by.

    REPINNED 2026-12-19: both rows carry floor 4. The expensive pair
    (Sanguine Bond + Exquisite Blood, 11 mana) used to carry 3 under the
    2025-10-21 "before turn six" rule, which the 2026-12-14 update
    removed — completing EITHER two-card combo now takes a deck out of
    Bracket 3."""
    deck = _deck("Thassa's Oracle", "Sanguine Bond")
    lookup = _mv_lookup(**{
        "Thassa's_Oracle": 2, "Demonic_Consultation": 1,   # 3 total -> early
        "Sanguine_Bond": 5, "Exquisite_Blood": 6,          # 11 total -> late
    })
    floors = {r["missing"]: r["bracket_floor"]
              for r in one_piece_away(deck, combos=_OPA_COMBOS, lookup=lookup)}
    assert floors["Demonic Consultation"] == 4
    assert floors["Exquisite Blood"] == 4


def test_one_piece_away_matching_is_case_insensitive():
    deck = _deck("THASSA'S ORACLE")
    rows = one_piece_away(deck, combos=_OPA_COMBOS)
    assert [r["missing"] for r in rows] == ["Demonic Consultation"]


def test_one_piece_away_skips_malformed_single_card_entries():
    """A 1-card "combo" is a data artifact; "one away" from it is just "you
    don't own a card", which is not a combo suggestion."""
    deck = _deck("Sol Ring")
    combos = [{"cards": ["Some Card"], "produces": "Win the game"},
              {"cards": [], "produces": "Win the game"}]
    assert one_piece_away(deck, combos=combos) == []


def test_one_piece_away_defaults_to_the_bundled_combo_db(tmp_path, monkeypatch):
    """Called with no explicit DB it uses load_combos, same as detection."""
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", tmp_path / "none.json")
    deck = _deck("Sanguine Bond", "Sol Ring")
    rows = one_piece_away(deck)
    assert any(r["missing"] == "Exquisite Blood" for r in rows)


def test_one_piece_away_on_an_empty_deck_is_empty():
    assert one_piece_away("", combos=_OPA_COMBOS) == []


def test_load_combos_cache_invalidates_on_rewrite(tmp_path, monkeypatch):
    """The 2026-07-25 perf pass memoizes the parsed combos file keyed on
    (path, mtime, size) — a rewritten DB (e.g. --refresh) must be picked
    up without a process restart, and repeat loads must not re-parse."""
    import os
    out = tmp_path / "combos.json"
    out.write_text(
        json.dumps({"combos": [{"cards": ["A", "B"], "produces": "X"}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", out)
    first = combo_detection.load_combos()
    assert [c["produces"] for c in first] == ["X"]

    # Returned list is a defensive copy — mutating it must not poison
    # the cache for the next caller.
    first.append({"cards": ["Z"], "produces": "junk"})
    assert [c["produces"] for c in combo_detection.load_combos()] == ["X"]

    out.write_text(
        json.dumps({"combos": [{"cards": ["C", "D"], "produces": "Y"}]}),
        encoding="utf-8",
    )
    # Force a distinct mtime even on coarse-granularity filesystems.
    st = out.stat()
    os.utime(out, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert [c["produces"] for c in combo_detection.load_combos()] == ["Y"]


def test_load_combos_inner_dicts_are_shared_do_not_mutate(tmp_path, monkeypatch):
    """Pins load_combos's documented COPY CONTRACT: the returned LIST is
    fresh per call, but the combo dicts inside are the cached objects,
    shared process-wide (deep-copying a ~1,500-entry refreshed DB every
    call would claw back most of the cache's win). If a future caller
    starts mutating combo dicts, this test is the tripwire — either fix
    the caller or upgrade load_combos to per-call dict copies."""
    out = tmp_path / "combos.json"
    out.write_text(
        json.dumps({"combos": [{"cards": ["A", "B"], "produces": "X"}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", out)
    first = combo_detection.load_combos()
    # List-level mutation does NOT leak (fresh list per call)...
    first.append({"cards": ["C", "D"], "produces": "list-level junk"})
    second = combo_detection.load_combos()
    assert [c["produces"] for c in second] == ["X"]
    # ...but inner-dict mutation DOES — this is the documented sharing.
    second[0]["produces"] = "MUTATED"
    assert combo_detection.load_combos()[0]["produces"] == "MUTATED"
    # The fallback path shares its inner dicts the same way (module-level
    # _FALLBACK entries), so the same DO-NOT-MUTATE rule applies there.
    fb = combo_detection.load_combos(force_fallback=True)
    assert fb[0] is combo_detection._FALLBACK[0]


# --------------------------------------------------------------------------- #
# Double-faced names (2026-12-28). Combo data: the shipped
# data/combos_top1500.json, read whole. No card data is needed.
# --------------------------------------------------------------------------- #

def _shipped_combo(*names):
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "src" / "commander_builder" / "data" / "combos_top1500.json"
    combos = json.loads(path.read_text(encoding="utf-8"))["combos"]
    return next(c for c in combos if set(c["cards"]) == set(names))


def _dfc_deck(*cards):
    return "[Commander]\n1 Krenko, Mob Boss\n[Main]\n" + "".join(f"1 {c}\n" for c in cards)


def test_combo_with_a_double_faced_name_is_found_by_its_front_face():
    combo = _shipped_combo("Ondu Spiritdancer", "Secret Arcade // Dusty Parlor")
    assert not combo.get("requires")
    front = _dfc_deck("Ondu Spiritdancer", "Secret Arcade")
    full = _dfc_deck("Ondu Spiritdancer", "Secret Arcade // Dusty Parlor")
    for deck in (front, full):
        found = combo_detection.detect_combos_in_deck(deck, [combo])
        assert [c["cards"] for c in found] == [combo["cards"]]
    # The back face alone is not the card.
    assert combo_detection.detect_combos_in_deck(
        _dfc_deck("Ondu Spiritdancer", "Dusty Parlor"), [combo]) == []


def test_one_piece_away_reads_a_double_faced_piece_by_its_front_face():
    combo = _shipped_combo("Ondu Spiritdancer", "Secret Arcade // Dusty Parlor")
    rows = combo_detection.one_piece_away(_dfc_deck("Secret Arcade"), [combo])
    assert [(r["missing"], r["have"]) for r in rows] == [
        ("Ondu Spiritdancer", ["Secret Arcade // Dusty Parlor"])]
    # Holding both, the deck is not "one card short" of it.
    assert combo_detection.one_piece_away(
        _dfc_deck("Ondu Spiritdancer", "Secret Arcade"), [combo]) == []


# --------------------------------------------------------------------------- #
# The by-card index over the cached list. Combo data: the two shipped
# files, read through load_combos. Decks: the real fixture decks, plus
# name lists drawn from the combo data itself.
# --------------------------------------------------------------------------- #

def _use_shipped_files(monkeypatch):
    from pathlib import Path
    data = Path(__file__).resolve().parents[1] / "src" / "commander_builder" / "data"
    monkeypatch.setattr(combo_detection, "SHIPPED_COMBO_PATH",
                        data / "combos_top1500.json")
    monkeypatch.setattr(combo_detection, "SUPPLEMENT_COMBO_PATH",
                        data / "combos_two_card_supplement.json")


def _index_decks(pool):
    import random
    from pathlib import Path
    fixtures = Path(__file__).resolve().parent / "fixtures"
    decks = [p.read_text(encoding="utf-8") for p in sorted(fixtures.glob("*.dck"))]
    names = sorted({str(c) for combo in pool for c in combo.get("cards") or []})
    rng = random.Random(20261228)
    for _ in range(40):
        pick = rng.sample(names, rng.randint(5, 120))
        pick = [combo_detection.front_face(n) if rng.random() < 0.5 else n for n in pick]
        decks.append("[Main]\n" + "".join(f"1 {n}\n" for n in pick))
    return decks


def test_the_card_index_gives_the_scan_the_same_answers(monkeypatch):
    """The index only narrows which combos a scan looks at. Every answer
    must equal the whole-list scan's, row for row and in the same order."""
    _use_shipped_files(monkeypatch)
    pool = combo_detection.load_combos()
    assert len(pool) > 2000
    no_lookup = lambda name: None  # noqa: E731 - no card data in this test
    found = away = 0
    for deck in _index_decks(pool):
        with_index = (
            combo_detection.detect_combos_in_deck(deck, lookup=no_lookup),
            combo_detection.combos_missing_a_piece(deck, lookup=no_lookup),
            combo_detection.one_piece_away(deck, lookup=no_lookup),
        )
        assert combo_detection._COMBO_INDEX is not None
        with monkeypatch.context() as whole:
            whole.setattr(combo_detection, "_rows_sharing_a_card",
                          lambda pool, have, **_kw: pool)
            whole_list = (
                combo_detection.detect_combos_in_deck(deck, lookup=no_lookup),
                combo_detection.combos_missing_a_piece(deck, lookup=no_lookup),
                combo_detection.one_piece_away(deck, lookup=no_lookup),
            )
        assert with_index == whole_list
        found += len(with_index[0])
        away += len(with_index[2])
    assert found > 0 and away > 0  # the comparison was not of empty lists


def test_the_card_index_is_only_used_for_the_cached_list(monkeypatch):
    """A caller's own list, a filtered copy, or a reordered copy is
    scanned whole: the index belongs to the cached list alone."""
    _use_shipped_files(monkeypatch)
    pool = combo_detection.load_combos()
    have = combo_detection.deck_name_keys(["Sol Ring"])
    narrowed = combo_detection._rows_sharing_a_card(pool, have, every_card_needed=False)
    assert 0 < len(narrowed) < len(pool)
    for other in (pool[:-1], pool[::-1], [dict(c) for c in pool]):
        assert combo_detection._rows_sharing_a_card(
            other, have, every_card_needed=False) is other


def test_the_card_index_follows_a_rewritten_combo_file(tmp_path, monkeypatch):
    """A reload makes a new cached list; the old list's index is not used
    for it."""
    _use_shipped_files(monkeypatch)
    pair = next(c for c in combo_detection.load_combos()
                if len(c["cards"]) == 2 and not c.get("requires"))
    deck = "[Main]\n" + "".join(f"1 {n}\n" for n in pair["cards"])
    assert pair["cards"] in [c["cards"] for c in combo_detection.detect_combos_in_deck(deck)]
    out = tmp_path / "combos.json"
    out.write_text(json.dumps({"combos": [
        {"cards": ["Card One", "Card Two"], "produces": "X"}]}), encoding="utf-8")
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", out)
    monkeypatch.setattr(combo_detection, "SUPPLEMENT_COMBO_PATH", tmp_path / "none.json")
    assert combo_detection.detect_combos_in_deck(deck) == []
    assert [c["produces"] for c in combo_detection.detect_combos_in_deck(
        "[Main]\n1 Card One\n1 Card Two\n")] == ["X"]


# --------------------------------------------------------------------------- #
# 2027-01-01: the committed combo files ship with the package. They used to
# sit in the repo-root data/ folder, so a non-editable install and the
# desktop EXE loaded the 20-entry fallback.
# --------------------------------------------------------------------------- #

# Read at import time: the autouse fixture in conftest.py points these at
# missing files for the length of each test.
_REAL_SHIPPED = combo_detection.SHIPPED_COMBO_PATH
_REAL_SUPPLEMENT = combo_detection.SUPPLEMENT_COMBO_PATH


def test_committed_combo_files_live_inside_the_package():
    from pathlib import Path
    import commander_builder
    package_dir = Path(commander_builder.__file__).resolve().parent
    for path in (_REAL_SHIPPED, _REAL_SUPPLEMENT):
        assert path.is_file(), path
        assert package_dir in path.resolve().parents, path
        assert path.parent == package_dir / "data"


def test_combo_files_resolve_as_package_resources_and_are_declared():
    tomllib = pytest.importorskip("tomllib")  # Python 3.11+
    from importlib import resources
    from pathlib import Path
    data = resources.files("commander_builder.data")
    for name in ("combos_top1500.json", "combos_two_card_supplement.json"):
        assert data.joinpath(name).is_file(), name
    repo = Path(__file__).resolve().parents[1]
    pyproject = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = pyproject["tool"]["setuptools"]["package-data"]["commander_builder.data"]
    assert "*.json" in patterns
    # the desktop build bundles the same directory under the same path
    spec = (repo / "packaging" / "commander-builder.spec").read_text(encoding="utf-8")
    assert '(str(PKG / "data"), "commander_builder/data")' in spec


def test_full_combo_list_loads_without_the_repo_root_data_folder(tmp_path, monkeypatch):
    # What an installed copy sees: no repo-root data/ at all.
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", tmp_path / "data" / "combos.json")
    monkeypatch.setattr(combo_detection, "SHIPPED_COMBO_PATH", _REAL_SHIPPED)
    monkeypatch.setattr(combo_detection, "SUPPLEMENT_COMBO_PATH", _REAL_SUPPLEMENT)
    monkeypatch.setattr(combo_detection, "_COMBOS_CACHE", None)
    assert combo_detection.combo_source() == "shipped"
    combos = combo_detection.load_combos()
    assert len(combos) > 2000                      # 1,500 + the two-card supplement
    assert len(combos) > 100 * len(combo_detection._FALLBACK)
