"""Build shape: the four report-only lines of ``commander-bracket-audit``
(lands, draw with the looting counted out, mana value 6 or more, win
routes), 2026-12-26.

Real data only:

* ``fixtures/oracle_looting_2026-12-26.json``: 30 cards from Scryfall's
  bulk oracle file, fetched by the capture lane for this change;
* ``fixtures/win_routes_corpus.json`` + ``win_routes_oracle.json.gz``: the
  58 primer decks and their oracle text (no mana values in that file);
* ``fixtures/oracle_swap_process_2026-12-25.json``: full rows, mana value
  included, for the Hearthhull list among others;
* ``fixtures/spellbook_bracket_2026-12-26.json``: the decks as they were
  sent to Commander Spellbook, quantities included;
* the owner's Miku lists under ``sims/miku`` (read only) with
  ``fixtures/oracle_miku_lists_2026-12-20.json``.

Nothing here reaches the network.
"""
from __future__ import annotations

import collections
import gzip
import json
from pathlib import Path

import pytest

from commander_builder import bracket_audit as ba
from commander_builder import bracket_estimator as be
from commander_builder import combo_detection as cd
from commander_builder import build_shape as bs
from commander_builder import staples
from commander_builder import swap_process
from commander_builder import swap_process_guards as guards
from commander_builder import win_routes

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
MIKU_DIR = REPO / "sims" / "miku"
LOOTING = json.loads(
    (FIXTURES / "oracle_looting_2026-12-26.json").read_text("utf-8"))["cards"]
CORPUS = json.loads(
    (FIXTURES / "win_routes_corpus.json").read_text("utf-8"))["decks"]
CORPUS_ORACLE = json.loads(gzip.open(
    FIXTURES / "win_routes_oracle.json.gz").read().decode("utf-8"))["cards"]
SWAP_ORACLE = json.loads(
    (FIXTURES / "oracle_swap_process_2026-12-25.json").read_text("utf-8"))["cards"]
MIKU_ORACLE = json.loads(
    (FIXTURES / "oracle_miku_lists_2026-12-20.json").read_text("utf-8"))["cards"]
SPELLBOOK = json.loads(
    (FIXTURES / "spellbook_bracket_2026-12-26.json").read_text("utf-8"))["decks"]
HEARTHHULL = "fcae28235249fd4a"
SISAY = "991201aed65bec91"
AZULA = "mox:bN3w7aafZkqrrMLxjhoFiA"
MIKU_CURRENT = "[USER] Miku Current [B3].dck"
MIKU_BATCH1 = "[USER] Miku Batch1 [B3].dck"
TROSTANI_REF = "[REF] Trostani Big Token Target [B3].dck"


def _by_front(cards: dict) -> dict:
    out = dict(cards)
    for card in cards.values():
        out.setdefault(card["name"], card)
        out.setdefault(card["name"].split(" // ")[0], card)
    return out


def _lookup(cards: dict):
    table = _by_front(cards)
    return table.get


def _sent_deck(key: str) -> str:
    req = SPELLBOOK[key]["request"]
    return "\n".join(
        ["[metadata]", "Name=t", "[Commander]"]
        + [f"{c['quantity']} {c['card']}" for c in req["commanders"]]
        + ["[Main]"] + [f"{c['quantity']} {c['card']}" for c in req["main"]]) + "\n"


def _corpus_deck(key: str) -> str:
    deck = CORPUS[key]
    return ("[metadata]\nName=t\n[Commander]\n"
            + "".join(f"1 {c}\n" for c in deck["commanders"])
            + "[Main]\n" + "".join(f"1 {c}\n" for c in deck["cards"]))


@pytest.fixture
def real_combos(monkeypatch):
    """The shipped combo list and its two-card supplement (conftest pins
    every other test to the 20-entry fallback)."""
    monkeypatch.setattr(cd, "SHIPPED_COMBO_PATH", REPO / "src" / "commander_builder" / "data" / "combos_top1500.json")
    monkeypatch.setattr(cd, "SUPPLEMENT_COMBO_PATH",
                        REPO / "src" / "commander_builder" / "data" / "combos_two_card_supplement.json")
    monkeypatch.setattr(cd, "_COMBOS_CACHE", None)


@pytest.fixture
def miku_snapshots(tmp_path, monkeypatch):
    """A local oracle snapshot store holding the real rows of the Miku
    lists' cards, so the audit reads them the way it does on the owner's
    PC (cache only)."""
    import commander_builder.scryfall_client as sc
    store = tmp_path / "oracle_snapshots"
    store.mkdir()
    monkeypatch.setattr(sc, "CACHE_DIR", store)
    monkeypatch.setattr(be, "_SNAPSHOT_VERDICTS", {})
    for name, card in _by_front(MIKU_ORACLE).items():
        sc._cache_path(name).write_text(json.dumps(card), encoding="utf-8")
    return store


# --------------------------------------------------------------------------- #
# Looting: read from real oracle text
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name, phrase", [
    ("Faithless Looting", "Draw two cards, then discard two cards."),
    ("Careful Study", "Draw two cards, then discard two cards."),
    ("Cathartic Reunion", "discard two cards.\nDraw three cards."),
    ("Thrill of Possibility", "discard a card.\nDraw two cards."),
    ("Frantic Search", "Draw two cards, then discard two cards."),
    ("Tormenting Voice", "discard a card.\nDraw two cards."),
    ("Wild Guess", "discard a card.\nDraw two cards."),
    ("Catalog", "Draw two cards, then discard a card."),
    ("Faithless Salvaging", "Discard a card, then draw a card."),
    ("Ideas Unbound", "Draw three cards. Discard three cards"),
    ("Pirate's Pillage", "discard a card.\nDraw two cards"),
    ("Merfolk Looter", "{T}: Draw a card, then discard a card."),
    ("Rummaging Goblin", "{T}, Discard a card: Draw a card."),
    ("Looter il-Kor", "draw a card, then discard a card."),
])
def test_looting_is_read_as_looting_and_is_not_tagged_draw(name, phrase):
    card = LOOTING[name]
    assert phrase in card["oracle_text"]
    assert bs.filtering_draw(card)
    # Owner decision 2026-12-26: looting does not count as draw. Until
    # then the swap process draw tag counted every one of these.
    assert "draw" not in guards.role_tags(card)
    assert staples.looting_left_out(card["oracle_text"], card["type_line"])


@pytest.mark.parametrize("name, phrase", [
    # Put-back is not a discard.
    ("Brainstorm", "put two cards from your hand on top of your library"),
    ("Night's Whisper", "You draw two cards and lose 2 life."),
    # A discard "unless" is not read as certain.
    ("Chart a Course", "Then discard a card unless you attacked this turn."),
    # The discard pays for a different ability than the draw.
    ("Key to the City", "you may pay {2}. If you do, draw a card."),
    ("Mind's Eye", "If you do, draw a card."),
    # Other players' discards.
    ("Wheel of Fortune", "Each player discards their hand, then draws seven cards."),
    ("Windfall", "Each player discards their hand"),
    ("Sign in Blood", "Target player draws two cards and loses 2 life."),
])
def test_draw_without_a_discard_of_yours_is_not_looting(name, phrase):
    card = LOOTING[name]
    assert phrase in card["oracle_text"]
    assert bs.filtering_draw(card) is None


def test_looting_cards_in_the_58_primer_decks():
    """Every card of the corpus the draw tag leaves out as looting, each
    checked against its text. Nothing else may be."""
    found = {name.split(" // ")[0] for name, card in CORPUS_ORACLE.items()
             if staples.looting_left_out(card["oracle_text"], card["type_line"])}
    for name, card in CORPUS_ORACLE.items():
        if name.split(" // ")[0] in found:
            assert "draw" not in guards.role_tags(card), name
    assert found == {
        "Artist's Talent", "Baral, Chief of Compliance", "Big Score",
        "Cathartic Reunion", "Conspiracy Theorist", "Cool but Rude",
        "Currency Converter", "Faithless Looting", "Frantic Search",
        "Izzet Charm", "Jace, Vryn's Prodigy", "Mirrodin Besieged",
        "Rydia, Summoner of Mist", "Seize the Spoils", "Smuggler's Copter",
        # Tagged draw since 2026-12-26 ("Target player draws two cards"
        # after a discard; "Discard all the cards in your hand, then
        # draw that many cards"), and read as looting.
        "Sazacap's Brew", "Fateful Showdown",
        # Read as looting since the owner's decision of 2026-12-26: the
        # discard is said of the player who draws ("Target player draws
        # two cards, then discards two cards").
        "Prismari Command", "Dack Fayden",
        "Soul of Windgrace", "The Locust God", "Three Steps Ahead",
        "Thrill of Possibility", "Transpose", "Traumatic Critique",
        "Troyan, Gutsy Explorer", "Unexpected Windfall", "Óin the Brave",
        # Read as looting since 2027-01-01: "discard up to two cards,
        # then draw that many cards".
        "Cathartic Pyre", "Daretti, Scrap Savant",
    }
    # Draws more than it discards, or an unreadable number, or a choice.
    for name in ("Relic of Sauron", "Shorikai, Genesis Engine", "Demand Answers",
                 "Pull from Tomorrow", "Greater Good", "Thirst for Knowledge",
                 "Psychic Frog", "Cryptbreaker", "Archon of Cruelty",
                 "Chemister's Insight", "Doom Foretold"):
        assert bs.filtering_draw(CORPUS_ORACLE[name]) is None, name


def test_how_many_corpus_decks_hold_looting_that_is_not_counted():
    look = _lookup(CORPUS_ORACLE)
    per_deck = [bs.draw_line(_corpus_deck(key), look)["filtering"] for key in CORPUS]
    # 20 decks and 43 cards until 2027-01-01: Cathartic Pyre and Daretti,
    # Scrap Savant ("discard up to two cards, then draw that many") are
    # read as looting.
    assert sum(1 for n in per_deck if n) == 21
    # 37 before Sazacap's Brew (2) and Fateful Showdown; 40 before the
    # third-person discards (Prismari Command in two decks, Dack Fayden).
    assert sum(per_deck) == 45
    assert max(per_deck) == 7


def test_draw_line_gives_the_count_and_names_the_looting_left_out():
    out = bs.draw_line(_corpus_deck(AZULA), _lookup(CORPUS_ORACLE))
    assert out["line"] == (
        # 11 until 2027-01-01: Narset, Parter of Veils puts a card from
        # the top four into your hand, which the owner counts as draw.
        "draw: 12 (7 looting cards not counted: Thrill of Possibility; Baral, "
        "Chief of Compliance; Unexpected Windfall; Frantic Search; Prismari "
        "Command; Sazacap's Brew; Big Score)")
    assert (out["tagged"], out["filtering"], out["net"]) == (12, 7, 12)
    assert out["state"] == "checked"


def test_the_draw_line_count_is_what_the_floors_count():
    """The first number IS the swap process count. Looting was in it (18)
    until the owner's decision of 2026-12-26; it is out now (11)."""
    text = _corpus_deck(AZULA)
    look = _lookup(CORPUS_ORACLE)
    deck = CORPUS[AZULA]
    names = deck["commanders"] + deck["cards"]
    spec = swap_process.load_swap_process()
    counted, unknown = guards.SpecChecker(
        spec, deck["commanders"], lookup=look).count("draw", names)
    # 14 before 2026-12-26: Prismari Command, Sazacap's Brew ("Target
    # player draws two cards"), Whispering Madness and Windfall ("Each
    # player discards their hand, then draws cards equal to ...") and
    # Will of the Jeskai ("draw five cards") were not counted, and Long
    # River's Pull (the gift reminder's "they draw a card") was.
    # 11 until 2027-01-01 (Narset, Parter of Veils: see above).
    assert (counted, unknown) == (12, 0)
    assert bs.draw_line(text, look)["tagged"] == counted


# --------------------------------------------------------------------------- #
# The four lines on real decks
# --------------------------------------------------------------------------- #
def test_miku_current_four_lines(miku_snapshots):
    text = (MIKU_DIR / MIKU_CURRENT).read_text("utf-8")
    shape = bs.build_shape(text)
    assert shape["lines"] == [
        "lands: 35 (comparison 37-38, 36 fine)",
        # 9 until 2027-01-01: Break Down's only card was in the Junk
        # token's reminder text, which is no longer read.
        "draw: 8 (no looting cards left out)",
        "mana value 6 or more (nonland, [Main]): 9, above the comparison's 3 to 4",
        "win routes: 1 clears its bar (go-wide combat), 1 thin (alternate win "
        "card). Single win-condition cards: not counted (the comparison's 3 to 4 "
        "counts cards; this tool finds kinds of win)",
    ]
    assert shape["lands"]["note"] is None
    assert shape["high_mana_value"]["note"] == "high"
    assert len(shape["high_mana_value"]["cards"]) == 9
    assert shape["win_routes"]["compared"] is False
    assert shape["win_routes"]["win_conditions"] is None


def test_the_trostani_reference_list_is_at_34_or_fewer(miku_snapshots):
    shape = bs.build_shape((MIKU_DIR / TROSTANI_REF).read_text("utf-8"))
    # The list writes its two spell-front MDFC lands with both faces
    # ("Emeria's Call // Emeria, Shattered Skyclave", "Witch Enchanter //
    # Witch-Blessed Meadow"). Until 2026-12-28 neither was matched, so
    # the line ended at "36 fine)" and they counted as no land at all.
    assert shape["lands"]["line"] == (
        "lands: 33, which is 34 or fewer (comparison 37-38, 36 fine); plus 2 "
        "spell-front MDFC lands not counted as lands (front face counts; the "
        "health grade counts each as half: 34)")
    assert shape["lands"]["note"] == "low"


def test_land_count_is_the_health_grades_counter(miku_snapshots):
    from commander_builder import deck_health
    text = (MIKU_DIR / MIKU_CURRENT).read_text("utf-8")
    signal = deck_health._mana_health_signal(text, lookup=_lookup(MIKU_ORACLE))
    assert bs.build_shape(text)["lands"]["count"] == signal["lands"] == 35


def test_hearthhull_as_sent_to_spellbook_is_a_short_list(real_combos):
    """94 cards were sent, so the land count is of a list that is not
    100 cards, and the line says so."""
    shape = bs.build_shape(_sent_deck(HEARTHHULL), _lookup(SWAP_ORACLE))
    assert shape["lines"][:3] == [
        "lands: 34, which is 34 or fewer (comparison 37-38, 36 fine); the list "
        "has 94 cards, not 100",
        "draw: 6 (1 looting card not counted: Rydia, Summoner of Mist)",
        "mana value 6 or more (nonland, [Main]): 2 (comparison 3 to 4)",
    ]
    assert shape["lines"][3].startswith(
        "win routes: 3 clear their bars (combo; drain / life loss; burn / "
        "direct damage). Single win-condition cards: not counted")
    assert shape["high_mana_value"]["note"] is None


def test_missing_mana_values_are_not_guessed():
    """The corpus oracle file carries no mana values: 100 real cards,
    text readable, so lands, draw and routes are checked and the mana
    value line is not."""
    shape = bs.build_shape(_sent_deck(SISAY), _lookup(CORPUS_ORACLE))
    assert shape["lands"]["state"] == "checked" and shape["lands"]["count"] == 31
    assert shape["draw"]["line"] == (
        # 15 until 2027-01-01: Dark Confidant and Narset, Parter of Veils
        # put cards into the hand without the word "draw" (and two more
        # cards the rules review of that day read). It said 19 while
        # Demonic Consultation and Tainted Pact counted too; the owner's
        # decision (card selection is not draw) takes those two out.
        "draw: 17 (2 looting cards not counted: Jace, Vryn's Prodigy // Jace, "
        "Telepath Unbound; Dack Fayden)")
    assert shape["high_mana_value"]["state"] == "not_checked"
    assert shape["high_mana_value"]["count"] is None
    assert shape["high_mana_value"]["line"] == (
        "mana value 6 or more (nonland, [Main]): not checked: 68 of 99 cards "
        "have no mana value in the local oracle cache")


def test_an_empty_cache_says_not_checked_on_every_line():
    text = (MIKU_DIR / MIKU_CURRENT).read_text("utf-8")
    shape = bs.build_shape(text, lambda name: None)
    for key in ("lands", "draw", "high_mana_value", "win_routes"):
        assert shape[key]["state"] == "not_checked", key
        assert "not checked: " in shape[key]["line"], key
    assert shape["lands"]["count"] is None
    assert shape["draw"]["tagged"] is None


def test_one_missing_card_reads_at_least(miku_snapshots):
    """Ojer Taq is in the Batch1 list; drop its row and no line guesses."""
    import commander_builder.scryfall_client as sc
    sc._cache_path("Ojer Taq, Deepest Foundation").unlink()
    sc._cache_path("Ojer Taq, Deepest Foundation // Temple of Civilization").unlink()
    look = lambda name: sc.lookup_card(name, cache_only=True)  # noqa: E731
    table = _lookup(MIKU_ORACLE)
    gone = lambda name: None if name.startswith("Ojer Taq") else table(name)  # noqa: E731
    shape = bs.build_shape((MIKU_DIR / MIKU_BATCH1).read_text("utf-8"), gone)
    assert look("Ojer Taq, Deepest Foundation") is None
    assert shape["lands"]["line"] == (
        "lands: at least 35 (1 card not in the local oracle cache, so not "
        "compared; comparison 37-38, 36 fine)")
    assert shape["lands"]["state"] == "partial" and shape["lands"]["note"] is None
    # 8 until 2027-01-01 (Break Down: see test_miku_current_four_lines).
    assert shape["draw"]["line"].startswith("draw: at least 7 (no looting cards left out); 1 card")
    assert shape["high_mana_value"]["line"].startswith(
        "mana value 6 or more (nonland, [Main]): at least 8 (1 card with no mana value")


def test_a_spell_front_mdfc_is_not_counted_as_a_land_and_the_line_says_so():
    """Bala Ged Recovery is a real card of the corpus ("Sorcery // Land").
    The health grade's counter reads the front face, so it is not a land;
    the line names the half-land reading instead of choosing silently."""
    card = CORPUS_ORACLE["Bala Ged Recovery"]
    assert card["type_line"] == "Sorcery // Land"
    key = "mox:PCJ2fiiIE0WpLJ6zJ8_Alg"
    assert "Bala Ged Recovery // Bala Ged Sanctuary" in CORPUS[key]["cards"]
    # A .dck names a card by its front face.
    text = _corpus_deck(key).replace(" // Bala Ged Sanctuary", "")
    out = bs.lands_line(text, bs._with_basics(_lookup(CORPUS_ORACLE)))
    assert out["mdfc_spell_fronts"] >= 1
    assert out["effective"] == out["count"] + 0.5 * out["mdfc_spell_fronts"]
    assert "spell-front MDFC land" in out["line"]
    assert "not counted as lands (front face counts; the health grade counts " \
           "each as half" in out["line"]


# --------------------------------------------------------------------------- #
# Win routes: counted as routes, not compared as closers
# --------------------------------------------------------------------------- #
def test_why_routes_are_not_compared_with_three_to_four_closers(real_combos):
    """47 of the 58 best-liked primer decks have fewer than three routes
    that clear their bar. A "fewer than 3" note on routes would fire on
    four in five of them, so the line counts routes and says the single
    win conditions are not counted."""
    look = _lookup(CORPUS_ORACLE)
    present = collections.Counter()
    for deck in CORPUS.values():
        routes = win_routes.win_routes_for_cards(
            deck["commanders"], deck["cards"], lookup=look)
        present[len(routes.kinds(include_thin=False))] += 1
    assert dict(present) == {0: 7, 1: 22, 2: 18, 3: 10, 5: 1}
    assert sum(n for k, n in present.items() if k < 3) == 47


def test_the_win_route_count_is_the_detectors_own(real_combos):
    text = _sent_deck(HEARTHHULL)
    look = bs._with_basics(_lookup(SWAP_ORACLE))
    routes = win_routes.detect_win_routes(text, lookup=look)
    out = bs.win_routes_line(text, look)
    assert out["present_kinds"] == routes.kinds(include_thin=False)
    assert out["present"] == 3 and out["thin"] == 0
    assert out["verdict"] == routes.verdict == "present"


# --------------------------------------------------------------------------- #
# In the audit: shown, report only, --mine, --json, style
# --------------------------------------------------------------------------- #
def test_audit_prints_the_lines_for_listed_decks_only(miku_snapshots):
    report = ba.audit_dir([MIKU_DIR])
    text = ba.format_text(report)
    assert ("  Build shape (report only: blocks no swap, moves no floor; the "
            "comparison numbers are not the owner's rules)") in text
    assert ("    comparison numbers from guuse/claude-mtg-skills mtg-edh-build "
            "references/methodology.md and rating.md (MIT), commit e85412a, read "
            "2026-12-26; EDHREC 2022 card-frequency mean land count 35.9") in text
    section = text.split("  Build shape (report only")[1]
    assert f"  {MIKU_CURRENT}\n      - lands: 35 (comparison 37-38, 36 fine)\n" \
           f"      - draw: 8 (no looting cards left out)\n" in section
    listed = [f["deck"] for f in ba.listed_decks(report)]
    assert listed == [MIKU_CURRENT]
    assert MIKU_BATCH1 not in section and TROSTANI_REF not in section
    assert ("  build shape: 1 of 3 deck(s) shown (the decks listed above); "
            "--shape prints every deck") in section


def test_shape_flag_prints_every_deck(miku_snapshots, capsys):
    assert ba.main(["--deck-dir", str(MIKU_DIR), "--shape"]) == 0
    section = capsys.readouterr().out.split("  Build shape (report only")[1]
    for deck in (MIKU_CURRENT, MIKU_BATCH1, TROSTANI_REF):
        assert f"  {deck}\n      - lands: " in section
    assert "--shape prints every deck" not in section


def test_mine_hides_the_other_decks_lines(miku_snapshots, capsys):
    assert ba.main(["--deck-dir", str(MIKU_DIR), "--mine", "--shape"]) == 0
    section = capsys.readouterr().out.split("  Build shape (report only")[1]
    assert MIKU_CURRENT in section and MIKU_BATCH1 in section
    assert TROSTANI_REF not in section
    report = ba.audit_dir([MIKU_DIR], mine=True)
    assert sorted(f["deck"] for f in report["findings"]) == [MIKU_BATCH1, MIKU_CURRENT]


def test_json_carries_the_lines_for_every_deck(miku_snapshots, capsys):
    assert ba.main(["--deck-dir", str(MIKU_DIR), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["build_shape_source"] == bs.COMPARISON_SOURCE
    by_name = {f["deck"]: f for f in report["findings"]}
    assert set(by_name) == {MIKU_CURRENT, MIKU_BATCH1, TROSTANI_REF}
    shape = by_name[TROSTANI_REF]["build_shape"]
    assert set(shape) == {"lands", "draw", "high_mana_value", "win_routes", "lines",
                          "basic_padding"}  # 2026-12-27: possible basic padding
    assert shape["lands"]["count"] == 33 and shape["lands"]["note"] == "low"
    assert shape["high_mana_value"]["count"] == 7
    assert shape["draw"]["tagged"] == 6 and shape["draw"]["filtering"] == 0
    assert len(shape["lines"]) == 4


def test_the_lines_change_no_verdict(miku_snapshots, monkeypatch):
    """Report only: with the build shape removed, every other field of
    every finding is the same."""
    with_shape = ba.audit_dir([MIKU_DIR])
    monkeypatch.setattr(ba, "_build_shape", lambda text, online: None)
    without = ba.audit_dir([MIKU_DIR])
    assert [f["deck"] for f in with_shape["contradicted"]] == \
           [f["deck"] for f in without["contradicted"]]
    for a, b in zip(with_shape["findings"], without["findings"]):
        assert a["build_shape"] is not None and b["build_shape"] is None
        assert {k: v for k, v in a.items() if k != "build_shape"} == \
               {k: v for k, v in b.items() if k != "build_shape"}
    # And the text report still prints without the section.
    assert "Build shape" not in ba.format_text(without)


def test_no_guard_and_no_floor_reads_the_comparison_numbers():
    """Nothing but the audit imports ``build_shape``; the owner's swap
    process file does not carry its numbers."""
    src = REPO / "src" / "commander_builder"
    users = sorted(p.name for p in src.rglob("*.py")
                   if "build_shape" in p.read_text("utf-8") and p.name != "build_shape.py")
    # looting.py and staples.py name it since 2026-12-26: the looting
    # reading moved OUT of build_shape into looting.py when the owner made
    # it a rule. They mention where it came from; they do not import it.
    # basic_padding.py (2026-12-27) names it too: build_shape prints its line.
    assert users == ["basic_padding.py", "bracket_audit.py", "deck_health.py",
                     "looting.py", "staples.py"]
    for name in ("basic_padding.py", "deck_health.py", "looting.py", "staples.py"):
        assert not any(
            "build_shape" in line and "import" in line
            for line in (src / name).read_text("utf-8").splitlines()), name
    spec = (src / "data" / "swap_process.yaml").read_text("utf-8")
    assert "build_shape" not in spec and "guuse" not in spec


def test_new_lines_follow_the_owners_style_rule(miku_snapshots):
    """No em dash, en dash or curly quotes in any build shape line."""
    lines: list[str] = []
    report = ba.audit_dir([MIKU_DIR])
    lines += ba._build_shape_lines(report, every=True)
    lines += ba._build_shape_lines(report, every=False)
    look = _lookup(CORPUS_ORACLE)
    for key in CORPUS:
        lines += bs.build_shape(_corpus_deck(key), look)["lines"]
    lines += bs.build_shape(_sent_deck(HEARTHHULL), _lookup(SWAP_ORACLE))["lines"]
    lines += bs.build_shape("[Main]\n1 Forest\n", lambda name: None)["lines"]
    lines.append(bs.COMPARISON_SOURCE)
    assert len(lines) > 240
    for line in lines:
        assert swap_process.breaks_style(line) == [], line
        assert swap_process.plain(line) == line, line
    # The check is real: the corpus has card names the rule would catch
    # if a line were not passed through plain().
    assert swap_process.breaks_style("lands \u2014 35") != []
