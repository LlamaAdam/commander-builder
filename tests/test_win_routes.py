"""FP-020 win routes — pinned on REAL data, nothing synthesized.

Three real inputs, all with provenance blocks inside the files:

* ``tests/fixtures/win_routes_corpus.json`` — the 58 primer decks of the
  FP-018.4 harvest (card names from Archidekt / Moxfield through the
  capture lane) with the win routes each pilot's primer states.
* ``tests/fixtures/win_routes_oracle.json.gz`` — Scryfall oracle text for
  every card of that corpus, ``sims/miku/*.dck`` and the ``.dck``
  fixtures (capture lane, 2026-12-20, 3,106 cards).
* ``data/combos_top1500.json`` — the committed Commander Spellbook
  top-1,500 (owner decision FP20-D4).

The numbers pinned here are the gate readings the FP-020 scope
pre-registered (G1 corpus agreement, G3 finisher-deficit regression).
They were measured on the corpus the bars were tuned on — in-sample, as
the scope's risk section says; a new harvest batch must re-read them.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from commander_builder import combo_detection, win_routes
from commander_builder.combo_detection import combo_outcome
from commander_builder.win_routes import (
    ROUTE_KINDS, compare_stated, detect_win_routes, improve_flag,
    protect_pieces, stated_routes, win_routes_for_cards,
)

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures"
SHIPPED = REPO / "src" / "commander_builder" / "data" / "combos_top1500.json"


# --------------------------------------------------------------------------- #
# Real-data fixtures
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def oracle() -> dict:
    with gzip.open(FIXTURES / "win_routes_oracle.json.gz", "rt",
                   encoding="utf-8") as fh:
        return json.load(fh)["cards"]


@pytest.fixture(scope="module")
def lookup(oracle):
    by_front = {k.split(" // ")[0]: v for k, v in oracle.items()}

    def _lookup(name, **_kw):
        return oracle.get(name) or by_front.get(name.split(" // ")[0])
    return _lookup


@pytest.fixture(scope="module")
def combos() -> list:
    return json.loads(SHIPPED.read_text(encoding="utf-8"))["combos"]


@pytest.fixture(scope="module")
def corpus() -> dict:
    return json.loads(
        (FIXTURES / "win_routes_corpus.json").read_text(encoding="utf-8"))["decks"]


@pytest.fixture(scope="module")
def detected(corpus, lookup, combos) -> dict:
    return {key: win_routes_for_cards(d["commanders"], d["cards"],
                                      lookup=lookup, combos=combos)
            for key, d in corpus.items()}


def _dck(deck: dict, name: str = "Corpus deck") -> str:
    return ("[metadata]\nName=" + name + "\n[Commander]\n"
            + "".join(f"1 {c}\n" for c in deck["commanders"])
            + "[Main]\n" + "".join(f"1 {c}\n" for c in deck["cards"]))


# Corpus keys used by name below.
KRENKO = "arch:60036"
HELIOD = "arch:18520785"
ATRAXA = "arch:3949764"
LIGHT_PAWS = "mox:b7JEv8j9d06-BicRKi2Lwg"
BUMBLEFLOWER = "mox:V6TB_5VN4E2fFmajDMHgGg"
LUMRA = "mox:2MrG9ADf9km-Lg4hVDHweQ"
SHORIKAI = "arch:2498709"
AZULA_STORM = "mox:bN3w7aafZkqrrMLxjhoFiA"
ARCADES = "arch:1234196"
KILO = "arch:14420275"
JIN_SAKAI = "mox:6AR9GAj1bkW2zwOCvuyQ0Q"
ZIMONE = "arch:21319716"
MASTER = "arch:24364891"


# --------------------------------------------------------------------------- #
# The committed combos file (FP20-D4)
# --------------------------------------------------------------------------- #

def test_shipped_combos_file_carries_provenance_and_attribution():
    data = json.loads(SHIPPED.read_text(encoding="utf-8"))
    prov = data["_provenance"]
    assert "Commander Spellbook" in prov["source"]
    assert "Commander Spellbook" in prov["attribution"]
    assert prov["fetched_at"] == data["fetched_at"] == "2026-09-26T15:21:37.287042+00:00"
    assert data["count"] == len(data["combos"]) == 1500
    # Spellbook popularity order, as refresh_combos writes it.
    pops = [c["popularity"] for c in data["combos"]]
    assert pops == sorted(pops, reverse=True)
    assert data["combos"][0]["cards"] == ["Hullbreaker Horror", "Sol Ring"]
    assert set(data["combos"][0]) == {"cards", "produces", "popularity", "identity", "requires"}
    # 2026-12-22: Spellbook's required extra piece, kept so the pair is
    # not counted as a two-card combo in a deck without one.
    assert data["combos"][0]["requires"] == [{
        "name": "Permanent Castable for {C}",
        "query": "mv<=1 (mana={0} or mana={1} or mana={C}) is:permanent",
        "quantity": 1, "zones": ["H"]}]
    assert all(set(c) <= {"cards", "produces", "popularity", "identity",
                          "requires", "prerequisites"} for c in data["combos"])


def test_shipped_combos_file_is_not_gitignored():
    # Since 2027-01-01 the file lives in the package (so an installed copy
    # has it). Git must keep it there; repo-root data/ stays ignored.
    import shutil
    import subprocess
    if not shutil.which("git"):
        pytest.skip("git is not on PATH")

    def ignored(path):
        return subprocess.run(["git", "check-ignore", "-q", str(path)],
                              cwd=REPO).returncode == 0

    assert not ignored(SHIPPED)
    assert ignored(REPO / "data" / "combos.json")


def test_load_combos_tiers_refreshed_then_shipped_then_fallback(tmp_path, monkeypatch):
    # conftest pins both paths away; this test names each tier explicitly.
    assert combo_detection.combo_source() == "fallback"
    assert combo_detection.load_combos() == combo_detection._FALLBACK

    monkeypatch.setattr(combo_detection, "SHIPPED_COMBO_PATH", SHIPPED)
    assert combo_detection.combo_source() == "shipped"
    assert len(combo_detection.load_combos()) == 1500

    refreshed = tmp_path / "combos.json"
    refreshed.write_text(json.dumps(
        {"combos": [{"cards": ["X", "Y"], "produces": "z"}]}), encoding="utf-8")
    monkeypatch.setattr(combo_detection, "COMBO_DATA_PATH", refreshed)
    assert combo_detection.combo_source() == "refreshed"
    assert combo_detection.load_combos() == [{"cards": ["X", "Y"], "produces": "z"}]
    assert combo_detection.load_combos(force_fallback=True) == combo_detection._FALLBACK


# --------------------------------------------------------------------------- #
# combo_outcome — kill vs resource vs value, on the real produces strings
# --------------------------------------------------------------------------- #

def _combo(combos, *cards):
    want = {c.lower() for c in cards}
    return next(c for c in combos if {x.lower() for x in c["cards"]} == want)


def test_combo_outcome_split_of_the_top_1500(combos):
    tally = {"kill": 0, "resource": 0, "value": 0}
    for c in combos:
        tally[combo_outcome(c)[0]] += 1
    assert tally == {"kill": 524, "resource": 869, "value": 107}


def test_combo_outcome_real_examples(combos):
    assert combo_outcome(_combo(combos, "Demonic Consultation", "Thassa's Oracle")) \
        == ("kill", frozenset())
    kind, needs = combo_outcome(_combo(combos, "Hullbreaker Horror", "Sol Ring"))
    assert kind == "resource" and needs == {"mana", "storm"}


def test_combo_outcome_does_not_read_self_mill_or_a_lock_as_a_kill(combos):
    # A self-mill feature contributes nothing: dropping it from the real
    # produces string never changes the outcome.
    self_mill = [c for c in combos if "self-mill" in c["produces"].lower()]
    assert len(self_mill) >= 40
    for c in self_mill:
        rest = "; ".join(f for f in c["produces"].split(";")
                         if "self-mill" not in f.lower())
        assert combo_outcome(c)[0] == combo_outcome({**c, "produces": rest})[0]
    only = [c for c in self_mill
            if all("self-mill" in f.lower() for f in c["produces"].split(";"))]
    assert {combo_outcome(c)[0] for c in only} <= {"value"}
    # FP20-D5: a "Lock" feature is not a kill and not a resource either.
    locks = [c for c in combos
             if "Lock" in [f.strip() for f in c["produces"].split(";")]]
    assert len(locks) == 103
    for c in locks:
        rest = "; ".join(f for f in c["produces"].split(";") if f.strip() != "Lock")
        assert combo_outcome(c) == combo_outcome({**c, "produces": rest})
    assert sum(combo_outcome(c)[0] == "value" for c in locks) == 72


def test_is_game_ending_is_untouched_by_the_outcome_split(combos):
    # Bracket pressure still treats any infinite as game-ending.
    horror = _combo(combos, "Hullbreaker Horror", "Sol Ring")
    assert combo_detection.is_game_ending(horror) is True
    assert combo_outcome(horror)[0] == "resource"


def test_fallback_list_wording_is_classified():
    by_cards = {tuple(c["cards"]): combo_outcome(c)[0]
                for c in combo_detection._FALLBACK}
    assert by_cards[("Sanguine Bond", "Exquisite Blood")] == "kill"
    assert by_cards[("Kiki-Jiki, Mirror Breaker", "Zealous Conscripts")] == "kill"
    assert by_cards[("Basalt Monolith", "Rings of Brighthearth")] == "resource"


# --------------------------------------------------------------------------- #
# Per-deck readings on the corpus
# --------------------------------------------------------------------------- #

def test_krenko_kills_through_outlets_the_primer_names(detected):
    wr = detected[KRENKO]
    assert wr.verdict == "present"
    assert wr.kinds(include_thin=False) == ["combo", "burn", "combat_wide"]
    combo = wr.route("combo")
    assert combo.strength == 16
    # The outlets are part of the win (scope rule 2).
    assert {"Impact Tremors", "Purphoros, God of the Forge",
            "Goblin Bombardment"} <= set(combo.outlets)
    # Utility equipment (Skullclamp, Greaves, Boots) is not a voltron plan.
    assert wr.route("combat_voltron") is None


def test_single_theme_decks_read_their_route(detected):
    assert detected[HELIOD].kinds() == ["combo"]
    assert detected[LIGHT_PAWS].kinds() == ["combat_voltron"]
    assert detected[LIGHT_PAWS].route("combat_voltron").strength >= 30
    poison = detected[ATRAXA].route("poison")
    assert poison.status == "present" and poison.strength >= 30


def test_value_pile_reads_none_and_says_what_would_count(detected):
    wr = detected[BUMBLEFLOWER]
    assert wr.verdict == "none" and wr.routes == [] and wr.primary is None
    assert wr.summary.startswith("no closer detected")
    assert "bad" not in wr.summary
    assert wr.candidates, "a none verdict names what would count"


def test_d1_loop_without_outlet_is_thin_not_none(detected):
    # Shorikai + Intruder Alarm: a real loop, no outlet this tool knows.
    wr = detected[SHORIKAI]
    assert wr.verdict == "thin"
    combo = wr.route("combo")
    assert combo.status == "thin" and combo.strength == 0
    assert "engine present, kill not recognised" in combo.note
    assert "cannot see the last step" in combo.note
    assert wr.loops_without_outlet[0]["cards"] == [
        "Shorikai, Genesis Engine", "Intruder Alarm"]


def test_d1_lumra_landfall_loops_do_not_read_as_31_wins(detected):
    wr = detected[LUMRA]
    assert wr.kill_combos == []
    assert len(wr.loops_without_outlet) >= 20
    assert wr.route("combo").status == "thin"
    # ... and the deck's real route carries the verdict.
    assert wr.verdict == "present" and wr.primary == "combat_wide"


def test_d2_one_kill_combo_alone_is_thin(detected):
    wr = detected[AZULA_STORM]
    assert wr.verdict == "thin"
    combo = wr.route("combo")
    assert combo.strength == 1 and combo.bar == win_routes.COMBO_KILLS_BAR
    assert "one kill combo" in combo.note


def test_d2_bars_are_per_route():
    assert win_routes.PRESENT_BARS == {
        "alt_win": 2, "drain": 3, "burn": 3, "poison": 5, "mill": 4,
        "combat_voltron": 8, "combat_big": 10}
    assert [win_routes.thin_bar(k) for k in
            ("alt_win", "drain", "poison", "mill", "combat_voltron", "combat_big")] \
        == [1, 2, 4, 3, 6, 7]


def test_single_alt_win_card_is_thin(detected):
    alt = detected[KILO].route("alt_win")
    assert alt.status == "thin" and alt.pieces == ["Darksteel Reactor"]


def test_near_bar_routes_read_thin_where_the_pilot_states_them(detected):
    # Jin Sakai: "Hatred/Infect swings" — four poison cards, bar five.
    poison = detected[JIN_SAKAI].route("poison")
    assert poison.status == "thin" and poison.strength == 4
    # The Master: seven fatties, bar ten, no extra-combat card.
    big = detected[MASTER].route("combat_big")
    assert big.status == "thin" and big.strength == 7


def test_arcades_is_sized_by_toughness(detected):
    big = detected[ARCADES].route("combat_big")
    assert big is not None and big.status == "present"
    assert "toughness" in big.note


def test_commander_piece_counts_double(corpus, lookup, combos):
    # Yuriko's own trigger is the drain: one card, weight two — thin.
    key = "arch:639285"
    wr = win_routes_for_cards(corpus[key]["commanders"], corpus[key]["cards"],
                              lookup=lookup, combos=combos)
    drain = wr.route("drain")
    assert drain.pieces == ["Yuriko, the Tiger's Shadow"]
    assert drain.strength == win_routes.COMMANDER_PIECE_WEIGHT


def test_verdict_tally_on_the_58_deck_corpus(detected):
    tally = {v: sum(1 for w in detected.values() if w.verdict == v)
             for v in win_routes.VERDICTS}
    assert tally == {"present": 51, "thin": 6, "none": 1, "unknown": 0}
    assert all(w.oracle_coverage >= 0.9 for w in detected.values())


# --------------------------------------------------------------------------- #
# Gate G1 — agreement with what the pilots wrote (pre-registered)
# --------------------------------------------------------------------------- #

def test_gate_g1_corpus_agreement(corpus, detected):
    """G1: on the 29 stated-route decks keep >= 25 full-or-partial
    agreements and 0 contradictions. Reading of 2026-12-20: 24 full,
    4 partial, 1 miss (Zimone, whose stated plan — X-spells — is outside
    the nine routes), 0 contradictions."""
    full = partial = miss = contradictions = 0
    stated_decks = 0
    for key, deck in corpus.items():
        wr = detected[key]
        for kind in deck["pilot_disclaimed_routes"]:
            if kind in wr.kinds(include_thin=False):
                contradictions += 1
        stated = deck["pilot_stated_routes"]
        if not stated:
            continue
        stated_decks += 1
        hits = [k for k in stated if k in wr.kinds()]
        if len(hits) == len(stated):
            full += 1
        elif hits:
            partial += 1
        else:
            miss += 1
    assert stated_decks == 29
    assert (full, partial, miss) == (24, 4, 1)
    assert full + partial >= 25           # the gate
    assert contradictions == 0            # the gate
    assert detected[ZIMONE].kinds(include_thin=False) == []


def test_gate_g1_with_thin_routes_excluded_is_weaker_and_recorded(corpus, detected):
    # The same reading counting only routes that clear their bar: the
    # thin verdict is what carries four of the agreements.
    full = partial = 0
    for key, deck in corpus.items():
        stated = deck["pilot_stated_routes"]
        if not stated:
            continue
        hits = [k for k in stated if k in detected[key].kinds(include_thin=False)]
        full += len(hits) == len(stated)
        partial += 0 < len(hits) < len(stated)
    assert (full, partial) == (20, 5)


# --------------------------------------------------------------------------- #
# Gate G3 — the finisher target stops failing decks that can win
# --------------------------------------------------------------------------- #

def test_gate_g3_finisher_deficit_falls_below_ten(corpus, detected, lookup, monkeypatch):
    from commander_builder import staples
    monkeypatch.setattr(staples, "lookup_card", lookup)
    before = after = 0
    still_short = []
    for key, deck in corpus.items():
        verdict = detected[key].verdict
        old = staples.role_target_report(deck["cards"], deck["commanders"])
        new = staples.role_target_report(deck["cards"], deck["commanders"],
                                         win_route_verdict=verdict)
        before += old["roles"]["finisher"]["deficit"] > 0
        after += new["roles"]["finisher"]["deficit"] > 0
        if new["roles"]["finisher"]["deficit"] > 0:
            still_short.append(verdict)
    # The pattern count fails 46 of 58. It was 47 until 2026-12-28:
    # Deathrite Shaman ("Exile target instant or sorcery card from a
    # graveyard. Each opponent loses 2 life.") read as removal because of
    # the graveyard exile; it now reads as the finisher it is.
    # 45 since 2027-01-01: Etali, Primal Conqueror // Etali, Primal
    # Sickness counted as protection for its own keyword line (its back
    # face's indestructible); a card's own keywords are no longer
    # protection, so it reads as the poison win condition it is and the
    # Henzie list reaches three.
    assert before == 45
    assert after == 7            # G3: must fall below 10
    assert sorted(set(still_short)) == ["none", "thin"]


def test_role_target_report_satisfaction_rule(corpus, detected, lookup, monkeypatch):
    from commander_builder import staples
    monkeypatch.setattr(staples, "lookup_card", lookup)
    deck = corpus[KRENKO]
    plain = staples.role_target_report(deck["cards"], deck["commanders"])
    assert plain["roles"]["finisher"]["deficit"] > 0
    assert "satisfied_by" not in plain["roles"]["finisher"]
    for verdict in ("present", "unknown"):
        row = staples.role_target_report(
            deck["cards"], deck["commanders"],
            win_route_verdict=verdict)["roles"]["finisher"]
        assert row["deficit"] == 0 and row["satisfied_by"] == "win_route"
        assert row["count"] == plain["roles"]["finisher"]["count"]  # still reported
    for verdict in ("thin", "none", None):
        report = staples.role_target_report(
            deck["cards"], deck["commanders"], win_route_verdict=verdict)
        assert report["roles"]["finisher"] == plain["roles"]["finisher"]
        assert report["under_built"] == plain["under_built"]


# --------------------------------------------------------------------------- #
# D5 — a lock is not a route
# --------------------------------------------------------------------------- #

def test_d5_lock_pieces_never_make_a_route(corpus, oracle, lookup, combos):
    from commander_builder.archetype import MIN_STAX_CARDS, stax_categories
    # Real lock pieces out of the corpus decks' own oracle text.
    pool = sorted({c for d in corpus.values() for c in d["cards"]})
    locks = [c for c in pool
             if lookup(c) and stax_categories(lookup(c)["oracle_text"])
             and "Land" not in lookup(c)["type_line"]]
    locks = [c for c in locks if not win_routes_for_cards(
        [], [c] + ["Plains"] * 3, lookup=lookup, combos=combos).routes][:12]
    assert len(locks) >= MIN_STAX_CARDS
    wr = win_routes_for_cards(["Heliod, Sun-Crowned"], locks + ["Plains"] * 30,
                              lookup=lookup, combos=combos)
    assert wr.verdict == "none"
    assert len(wr.lock_pieces) >= MIN_STAX_CARDS
    assert any("a lock is not a win route" in n for n in wr.notes)
    assert improve_flag(wr).startswith("[win-routes] no closer detected")


# --------------------------------------------------------------------------- #
# Outage contract — unknown is not none
# --------------------------------------------------------------------------- #

def test_unreadable_deck_is_unknown_never_none(corpus, combos):
    deck = corpus[BUMBLEFLOWER]
    wr = win_routes_for_cards(deck["commanders"], deck["cards"],
                              lookup=lambda _n: None, combos=combos)
    assert wr.verdict == "unknown" and wr.oracle_coverage == 0.0
    assert wr.summary.startswith("unavailable")
    assert improve_flag(wr) is None          # an outage is not a finding
    assert wr.candidates == []


def test_kill_combos_survive_an_oracle_outage(corpus, combos):
    # Combos need no card text: Heliod's two kill pairs are still facts.
    deck = corpus[HELIOD]
    wr = win_routes_for_cards(deck["commanders"], deck["cards"],
                              lookup=lambda _n: None, combos=combos)
    assert wr.verdict == "present" and wr.kinds() == ["combo"]


def test_detect_win_routes_never_raises_on_garbage():
    assert detect_win_routes("").verdict == "unknown"
    assert detect_win_routes("not a deck at all\n\x00").verdict == "unknown"

    def boom(_name):
        raise RuntimeError("lookup exploded")
    assert detect_win_routes("[Main]\n1 Sol Ring\n", lookup=boom).verdict == "unknown"


def test_deck_health_tile_is_none_under_the_outage_contract(corpus, monkeypatch):
    from commander_builder import deck_health
    calls = []
    monkeypatch.setattr(deck_health, "_lookup_card_safe",
                        lambda n: calls.append(n))
    assert deck_health.win_routes_signal(_dck(corpus[BUMBLEFLOWER])) is None
    # The breaker: a dead Scryfall costs a handful of lookups, not ~100.
    assert len(calls) == deck_health._WIN_ROUTE_OUTAGE_MISSES


def test_deck_health_tile_shape(corpus, lookup, combos, monkeypatch):
    from commander_builder import deck_health
    monkeypatch.setattr(deck_health, "_lookup_card_safe", lookup)
    monkeypatch.setattr(combo_detection, "SHIPPED_COMBO_PATH", SHIPPED)
    tile = deck_health.win_routes_signal(_dck(corpus[KRENKO]))
    assert tile["verdict"] == "present" and tile["primary"] in ROUTE_KINDS
    assert {r["kind"] for r in tile["routes"]} == {"combo", "burn", "combat_wide"}
    assert set(tile) >= {"verdict", "primary", "summary", "routes", "candidates",
                         "notes", "oracle_coverage", "loops_without_outlet"}
    json.dumps(tile)  # the audit endpoint serializes it as-is


# --------------------------------------------------------------------------- #
# Real .dck files already in the repo
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("filename", [
    "[USER] Miku Current [B3].dck",
    "[USER] Miku Batch1 [B3].dck",
    "[REF] Trostani Big Token Target [B3].dck",
])
def test_miku_decks_win_by_going_wide(filename, lookup, combos):
    text = (REPO / "sims" / "miku" / filename).read_text(encoding="utf-8")
    wr = detect_win_routes(text, lookup=lookup, combos=combos)
    assert wr.oracle_coverage == 1.0
    assert wr.verdict == "present" and wr.primary == "combat_wide"
    wide = wr.route("combat_wide")
    assert "Akroma's Will" in wide.pieces
    assert wr.kill_combos == []            # a bracket-3 list: no kill combo
    assert improve_flag(wr, max_bracket=3) is None


def test_miku_current_single_alt_win_card_is_thin(lookup, combos):
    text = (REPO / "sims" / "miku" / "[USER] Miku Current [B3].dck").read_text(
        encoding="utf-8")
    alt = detect_win_routes(text, lookup=lookup, combos=combos).route("alt_win")
    assert alt.status == "thin" and alt.pieces == ["Halo Fountain"]


def test_e2e_muxus_goblins_fixture(lookup, combos):
    text = (FIXTURES / "e2e_walkthrough_muxus.dck").read_text(encoding="utf-8")
    wr = detect_win_routes(text, lookup=lookup, combos=combos)
    assert wr.kinds(include_thin=False) == ["combo", "burn", "combat_wide"]
    assert "Impact Tremors" in wr.route("burn").pieces


# --------------------------------------------------------------------------- #
# D3 — improve flags, and adds nothing
# --------------------------------------------------------------------------- #

def test_improve_flag_names_candidates_and_adds_nothing(detected):
    line = improve_flag(detected[BUMBLEFLOWER])
    assert line.startswith("[win-routes] no closer detected; candidates: ")
    assert line.endswith("Nothing was added - choosing a win condition is yours.")
    thin = improve_flag(detected[SHORIKAI])
    assert thin.startswith("[win-routes] win route is thin (combo)")
    assert improve_flag(detected[KRENKO]) is None


def test_combo_candidates_are_hidden_below_their_bracket_floor(detected):
    wr = detected[AZULA_STORM]
    combo_rows = [c for c in wr.candidates if c["type"] == "combo"]
    assert combo_rows and all(c["bracket_floor"] >= 3 for c in combo_rows)
    assert any(t.startswith("combo: add ") for t in win_routes.candidate_lines(wr))
    assert not any(t.startswith("combo: add ")
                   for t in win_routes.candidate_lines(wr, max_bracket=2))


def test_improve_prints_the_flag_and_changes_nothing(tmp_path, corpus, lookup,
                                                     monkeypatch, capsys):
    from commander_builder import improve
    monkeypatch.setattr(win_routes, "_default_lookup", lookup)
    monkeypatch.setattr(combo_detection, "SHIPPED_COMBO_PATH", SHIPPED)
    deck = tmp_path / "[USER] Bumbleflower [B2].dck"
    deck.write_text(_dck(corpus[BUMBLEFLOWER]), encoding="utf-8")
    before = deck.read_bytes()
    improve._print_win_route_flag(deck, 2)
    out = capsys.readouterr().out
    assert "[improve] [win-routes] no closer detected; candidates:" in out
    assert "combo: add" not in out          # bracket 2 bars the combo rows
    assert deck.read_bytes() == before      # flag only

    healthy = tmp_path / "[USER] Krenko [B4].dck"
    healthy.write_text(_dck(corpus[KRENKO]), encoding="utf-8")
    improve._print_win_route_flag(healthy, 4)
    assert capsys.readouterr().out == ""


def test_improve_flag_is_silent_when_card_text_is_not_cached(tmp_path, corpus,
                                                             monkeypatch, capsys):
    from commander_builder import improve
    monkeypatch.setattr(win_routes, "_default_lookup", lambda _n: None)
    deck = tmp_path / "[USER] Bumbleflower [B2].dck"
    deck.write_text(_dck(corpus[BUMBLEFLOWER]), encoding="utf-8")
    improve._print_win_route_flag(deck, 2)
    improve._print_win_route_flag(tmp_path / "missing.dck", 2)   # never raises
    assert capsys.readouterr().out == ""


# --------------------------------------------------------------------------- #
# Protection — the outlet is part of the win
# --------------------------------------------------------------------------- #

def test_protect_pieces_carry_combo_cards_and_outlets(corpus, detected):
    pieces = protect_pieces(detected[KRENKO], corpus[KRENKO]["commanders"])
    assert "Krenko, Mob Boss" not in pieces       # commanders cannot be cut
    assert "Skirk Prospector" in pieces
    assert len(pieces) <= 12
    heliod = protect_pieces(detected[HELIOD], corpus[HELIOD]["commanders"])
    assert "Walking Ballista" in heliod
    # Count routes are not protected card by card (39 auras would freeze
    # the list): Light-Paws adds nothing here.
    assert protect_pieces(detected[LIGHT_PAWS], corpus[LIGHT_PAWS]["commanders"]) == []


def test_learn_intent_adds_route_pieces_to_key_wincons(tmp_path, corpus, lookup,
                                                       combos):
    from commander_builder.intent import learn_intent
    deck = tmp_path / "[USER] Heliod [B4].dck"
    deck.write_text(_dck(corpus[HELIOD]), encoding="utf-8")

    def routes_fn(commanders, cards, lookup=None):
        return win_routes_for_cards(commanders, cards, lookup=lookup, combos=combos)

    intent = learn_intent(deck, lookup_fn=lookup, read_primer=False,
                          classify_fn=lambda _p: "combo", routes_fn=routes_fn)
    assert "Walking Ballista" in intent.key_wincons
    bare = learn_intent(deck, lookup_fn=lookup, read_primer=False,
                        classify_fn=lambda _p: "combo",
                        routes_fn=lambda *a, **k: (_ for _ in ()).throw(RuntimeError()))
    assert "Walking Ballista" not in bare.key_wincons   # failure adds nothing


# --------------------------------------------------------------------------- #
# Stated routes — real primer sentences
# --------------------------------------------------------------------------- #

# Verbatim from the captured Moxfield descriptions (FP-018.4 harvest).
JIN_PRIMER = (
    "Riding a line between voltron and midrange usually doesn't work too "
    "great, but Jin ties it together and lets you do both pretty damn well. "
    "You can win out of nowhere with Hatred/Infect swings and have the "
    "resilience and protection to grind out longer games. I'm purposefully "
    "not running any infinite combos/hard stax/universal tutors in this list.")
HEARTHHULL_PRIMER = (
    "Highly tuned, synergistic, and a beast in the sack this Hearthhull deck "
    "is capped at 3 game changers, doens't have black tutors and doesn't "
    "include any combo pieces that don't synergise.")
ELSHA_PRIMER = (
    "This is a Jeskai Breach deck that utilizes multiple lines like breach "
    "and Elsha Top plan to win the game.  It leverages Elsha's \"future "
    "sight\" ability to grant massive advantage as a game goes long with "
    "free spells and cheap interaction.")


def test_stated_routes_reads_claims_and_disclaimers():
    got = stated_routes(JIN_PRIMER)
    assert got == {"stated": ["poison", "combat_voltron"], "disclaimed": ["combo"]}


def test_stated_routes_qualified_negation_is_not_a_disclaimer():
    assert stated_routes(HEARTHHULL_PRIMER) == {"stated": [], "disclaimed": []}


def test_stated_routes_ignores_card_names_and_plain_win_the_game():
    assert stated_routes(ELSHA_PRIMER, ["Elsha of the Infinite"]) \
        == {"stated": [], "disclaimed": []}
    text = "Zimone, Infinite Analyst leads the deck."
    assert stated_routes(text)["stated"] == ["combo"]
    assert stated_routes(text, ["Zimone, Infinite Analyst"])["stated"] == []


def test_compare_stated_against_the_cards(detected):
    cmp_ = compare_stated(detected[JIN_SAKAI], JIN_PRIMER)
    assert cmp_["agreed"] == ["poison", "combat_voltron"]
    assert cmp_["missing"] == [] and cmp_["contradicted"] == []
    # The same words against a deck with no such cards: "primer says X;
    # not found" is the line adopt prints.
    other = compare_stated(detected[BUMBLEFLOWER], JIN_PRIMER)
    assert other["missing"] == ["poison", "combat_voltron"]


def test_adopt_reports_win_routes(tmp_path, corpus, lookup, monkeypatch):
    from commander_builder import adopt
    monkeypatch.setattr(combo_detection, "SHIPPED_COMBO_PATH", SHIPPED)
    deck = tmp_path / "[USER] Krenko [B4].dck"
    deck.write_text(_dck(corpus[KRENKO]), encoding="utf-8")
    payload = adopt.adopt_deck(deck, lookup=lookup, matrix={})
    assert payload["win_routes"]["verdict"] == "present"
    assert payload["win_routes"]["stated_vs_detected"] is None   # no primer
    text = adopt.render_adoption(payload)
    assert "-- How it wins (from the cards) --" in text
    assert "outlets: Impact Tremors" in text


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def test_cli_reports_a_directory_and_gate_g2_exit_code(tmp_path, corpus, lookup,
                                                       monkeypatch, capsys):
    monkeypatch.setattr(win_routes, "_default_lookup", lookup)
    monkeypatch.setattr(combo_detection, "SHIPPED_COMBO_PATH", SHIPPED)
    (tmp_path / "[USER] Krenko [B4].dck").write_text(
        _dck(corpus[KRENKO]), encoding="utf-8")
    assert win_routes.main([str(tmp_path), "--fail-on-none"]) == 0
    out = capsys.readouterr().out
    assert "verdict: present" in out and "outlets: Impact Tremors" in out

    (tmp_path / "[USER] Bumbleflower [B2].dck").write_text(
        _dck(corpus[BUMBLEFLOWER]), encoding="utf-8")
    assert win_routes.main([str(tmp_path)]) == 0          # a finding, not an error
    out = capsys.readouterr().out
    assert "2 decks: 1 present, 0 thin, 1 none, 0 unknown" in out
    assert "what would count (nothing is added for you):" in out
    assert win_routes.main([str(tmp_path), "--fail-on-none"]) == 1
    capsys.readouterr()

    assert win_routes.main([str(tmp_path), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert sorted(v["verdict"] for v in data.values()) == ["none", "present"]


def test_cli_cold_cache_says_how_to_fix_it(tmp_path, corpus, monkeypatch, capsys):
    monkeypatch.setattr(win_routes, "_default_lookup", lambda _n: None)
    (tmp_path / "deck.dck").write_text(_dck(corpus[BUMBLEFLOWER]), encoding="utf-8")
    assert win_routes.main([str(tmp_path / "deck.dck")]) == 0
    out = capsys.readouterr().out
    assert "verdict: unknown" in out and "--fetch" in out
    assert win_routes.main([str(tmp_path / "nope")]) == 2


def test_cli_is_registered_under_the_umbrella():
    from commander_builder import cli
    cmd = cli.BY_NAME["win-routes"]
    assert cmd.script == "commander-win-routes"
    assert cli.resolve("win-routes") is win_routes.main


# --------------------------------------------------------------------------- #
# Required third cards and unsized creatures (2026-12-28).
# Card data: the corpus oracle above (Narset's Reversal, Counterspell, Sol
# Ring), tests/fixtures/oracle_audit_run_2026-12-26.json (Time Warp) and
# tests/fixtures/oracle_local_snapshots_2026-12-28.json (Isochron Scepter,
# Kitchen Finks, Mikaeus, Goblin Bombardment), all real snapshots.
# --------------------------------------------------------------------------- #

@pytest.fixture(scope="module")
def wide_lookup(oracle):
    local = json.loads((FIXTURES / "oracle_local_snapshots_2026-12-28.json")
                       .read_text(encoding="utf-8"))["cards"]
    audit = json.loads((FIXTURES / "oracle_audit_run_2026-12-26.json")
                       .read_text(encoding="utf-8"))["cards"]

    def _lookup(name, **_kw):
        return local.get(name) or audit.get(name) or oracle.get(name)
    return _lookup


def test_a_combo_whose_required_third_card_is_missing_is_not_a_route(combos, wide_lookup):
    pair = [c for c in combos
            if set(c["cards"]) == {"Narset's Reversal", "Isochron Scepter"}]
    assert pair[0]["requires"][0]["name"] == "Extra Turn Spell"
    assert combo_outcome(pair[0])[0] == "kill"
    base = ["Narset's Reversal", "Isochron Scepter", "Counterspell", "Sol Ring"]

    without = win_routes_for_cards([], base, lookup=wide_lookup, combos=pair)
    assert without.kill_combos == []
    assert without.route("combo") is None
    assert without.signals["kill_combos"] == 0

    with_turn = win_routes_for_cards([], base + ["Time Warp"],
                                     lookup=wide_lookup, combos=pair)
    assert [k["cards"] for k in with_turn.kill_combos] == [pair[0]["cards"]]
    assert with_turn.kill_combos[0]["requires_state"] == "met"
    assert with_turn.route("combo") is not None


def test_a_required_card_that_cannot_be_read_keeps_the_combo(combos, wide_lookup):
    # Kitchen Finks here is a slim snapshot (no keywords): "Persist
    # Creature" cannot be checked, which is not the same as missing.
    pair = [c for c in combos
            if set(c["cards"]) == {"Mikaeus, the Unhallowed", "Goblin Bombardment"}]
    wr = win_routes_for_cards(
        ["Mikaeus, the Unhallowed"], ["Goblin Bombardment", "Kitchen Finks"],
        lookup=wide_lookup, combos=pair)
    assert [k["requires_state"] for k in wr.kill_combos] == ["unchecked"]


def test_a_creature_with_no_printed_power_is_unsized_not_small(wide_lookup):
    finks = wide_lookup("Kitchen Finks")
    assert "power" not in finks and "creature" in finks["type_line"].lower()
    assert win_routes._stat(finks, "power") is None
    assert win_routes._stat(wide_lookup("Mikaeus, the Unhallowed"), "power") == 5
    wr = win_routes_for_cards(
        ["Mikaeus, the Unhallowed"], ["Kitchen Finks", "Goblin Bombardment"],
        lookup=wide_lookup, combos=[])
    assert wr.signals["big"] == 1
    assert wr.signals["creatures_not_sized"] == 1
    assert any("1 creature(s) have no power in the local card data" in n
               for n in wr.notes)
