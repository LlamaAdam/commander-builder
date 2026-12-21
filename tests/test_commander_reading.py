"""commander_reading: what the commander's text does, and how the 99 meets it.

Every assertion here runs on real oracle text:

* ``oracle_miku_lists_2026-12-20.json`` — Scryfall bulk oracle data for
  every card in the owner's three Trostani lists (capture lane).
* ``oracle_commander_reading_cases_2026-12-20.json`` — the cards his own
  rule file uses as examples (Roaming Throne with Zada, Helm of the Host
  with Yennett, Chandra's Ignition with Zada) plus a few commanders of
  other kinds, same source.

No oracle text is written by hand in this file.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from commander_builder import commander_reading as cr
from commander_builder import dck_utils
from commander_builder.oracle_file import chain, lookup_from_files

FIXTURES = Path(__file__).parent / "fixtures"
MIKU_ORACLE = FIXTURES / "oracle_miku_lists_2026-12-20.json"
CASES_ORACLE = FIXTURES / "oracle_commander_reading_cases_2026-12-20.json"
CURRENT = FIXTURES / "miku_sim_current_2026-12-20.dck"
BATCH1 = FIXTURES / "miku_sim_batch1_2026-12-20.dck"
TARGET = FIXTURES / "miku_sim_target_2026-12-20.dck"
TROSTANI = "Trostani, Selesnya's Voice"

LOOKUP = lookup_from_files([MIKU_ORACLE, CASES_ORACLE])


def _deck(path: Path) -> cr.DeckReading:
    reading = cr.read_deck(path.read_text("utf-8"), lookup=LOOKUP)
    assert reading is not None
    return reading


def _one(commander: str, card: str) -> cr.CardReading:
    cmd = cr.read_commander(LOOKUP(commander), commander)
    assert cmd.resolved, commander
    assert LOOKUP(card) is not None, card
    return cr.read_card(LOOKUP(card), cmd, card)


# --------------------------------------------------------------------------- #
# Fixtures are what they say they are
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("path", [CURRENT, BATCH1, TARGET])
def test_every_card_in_the_three_lists_has_real_oracle_text(path):
    text = path.read_text("utf-8")
    names = dck_utils.section_card_names(text, "Commander") + dck_utils.main_card_names(text)
    missing = [n for n in names if LOOKUP(n) is None]
    assert missing == []


def test_fixtures_carry_scryfall_provenance():
    for path in (MIKU_ORACLE, CASES_ORACLE):
        prov = json.loads(path.read_text("utf-8"))["_provenance"]
        assert prov["source"] == "scryfall bulk oracle_cards"
        assert "data.scryfall.io" in prov["download_uri"]


def test_front_face_names_resolve():
    card = LOOKUP("Ojer Taq, Deepest Foundation")
    assert card and card["name"].endswith("// Temple of Civilization")
    assert cr.front_oracle(card).startswith("Vigilance")
    assert "Transform this land" not in cr.front_oracle(card)


# --------------------------------------------------------------------------- #
# The commander
# --------------------------------------------------------------------------- #

def test_trostani_is_read_in_full():
    cmd = cr.read_commander(LOOKUP(TROSTANI), TROSTANI)
    assert cmd.understood
    assert cmd.trigger_events() == ("creature_enters",)
    assert set(cmd.produces) == {"life_gain", "token_created", "creature_enters"}
    assert set(cmd.needs) == {"creature_token", "untap"}
    assert cmd.scales_with == "toughness"
    assert cmd.unread == ()


@pytest.mark.parametrize("name, events, needs, types", [
    ("Zada, Hedron Grinder", ("self_target_spell",), (), ()),
    ("Yennett, Cryptic Sovereign", ("attack",), (), ()),
    ("Krenko, Mob Boss", (), ("untap",), ("Goblin",)),
    ("Korvold, Fae-Cursed King", ("attack", "sacrifice"), ("fodder",), ()),
    ("Tatyova, Benthic Druid", ("landfall",), (), ()),
    ("Atraxa, Praetors' Voice", (), ("counters",), ()),
    ("Edgar Markov", ("spell_cast", "attack"), (), ("Vampire",)),
])
def test_other_commanders(name, events, needs, types):
    cmd = cr.read_commander(LOOKUP(name), name)
    assert cmd.understood
    assert cmd.trigger_events() == events
    assert cmd.needs == needs
    assert cmd.types == types


def test_a_commander_outside_the_vocabulary_is_reported_not_guessed():
    """Vorinclex's text (mana doubling, opposing lands stay tapped) has no
    pattern. The reading must say so and tier nothing."""
    name = "Vorinclex, Voice of Hunger"
    cmd = cr.read_commander(LOOKUP(name), name)
    assert not cmd.understood
    assert len(cmd.unread) == 2 and "whenever you tap a land for mana" in cmd.unread[0]
    card = cr.read_card(LOOKUP("Anointed Procession"), cmd)
    assert card.tier == "unknown" and card.relations == ()
    reading = cr.read_deck(f"[Commander]\n1 {name}\n[Main]\n1 Sol Ring\n1 Seedborn Muse\n",
                           lookup=LOOKUP)
    assert reading.counts() == {"unknown": 2}
    assert cr.engine_piece_names(reading) == []
    assert cr.shielded_names(reading) == frozenset()
    assert cr.advisor_payload(reading) is None
    assert "NOT read" in cr.format_report(reading)


def test_unresolved_commander_and_cards():
    reading = cr.read_deck("[Commander]\n1 No Such Commander\n[Main]\n1 Sol Ring\n",
                           lookup=LOOKUP)
    assert reading.commanders[0].resolved is False and not reading.understood
    reading = cr.read_deck(f"[Commander]\n1 {TROSTANI}\n[Main]\n1 No Such Card\n1 Sol Ring\n",
                           lookup=LOOKUP)
    assert reading.lookup_failures == 1
    assert reading.get("No Such Card").tier == "unknown"
    assert reading.get("Sol Ring").tier == "none"
    assert cr.read_deck("[Main]\n1 Sol Ring\n", lookup=LOOKUP) is None


# --------------------------------------------------------------------------- #
# The owner's Trostani lists
# --------------------------------------------------------------------------- #

def test_batch1_engine_pieces():
    reading = _deck(BATCH1)
    assert sorted(cr.engine_piece_names(reading)) == [
        "Anointed Procession", "Cleric Class", "Doubling Season",
        "Elspeth, Storm Slayer", "Exalted Sunborn", "Halo Fountain",
        "Mondrak, Glory Dominus", "Ojer Taq, Deepest Foundation",
        "Parallel Lives", "Seedborn Muse",
    ]
    assert reading.lookup_failures == 0
    assert "unknown" not in reading.counts()


def test_engine_pieces_are_engines_for_the_stated_reason():
    reading = _deck(BATCH1)
    by = {c.name: c for c in reading.cards}
    assert {r.about for r in by["Anointed Procession"].relations} == {"token_created"}
    assert by["Anointed Procession"].kinds() == ("multiplier",)
    # Seedborn Muse and Halo Fountain untap Trostani for another populate.
    assert ("fuel", "untap") in {(r.kind, r.about) for r in by["Seedborn Muse"].relations}
    assert ("fuel", "untap") in {(r.kind, r.about) for r in by["Halo Fountain"].relations}
    # Cleric Class: "you gain that much life plus 1" multiplies Trostani's life.
    assert ("multiplier", "life_gain") in {(r.kind, r.about) for r in by["Cleric Class"].relations}
    # Every relation that comes from text quotes the clause it came from.
    for card in reading.cards:
        for rel in card.relations:
            assert rel.body_only or rel.evidence, (card.name, rel)


def test_the_batch1_swaps_read_the_way_the_second_read_did():
    """MIKU_GRADING_COMPARISON.md: three adds are clear upgrades; Boon
    Reflection "does nothing to the board" overstated it; Accord for
    Lathiel rests on the theme argument alone."""
    current, batch1 = _deck(CURRENT), _deck(BATCH1)
    tier_out = {n: current.get(n).tier for n in (
        "Black Panther, Wakandan King", "Boon Reflection", "Omnipresence",
        "Lathiel, the Bounteous Dawn")}
    tier_in = {n: batch1.get(n).tier for n in (
        "Ocelot Pride", "Exalted Sunborn", "Ojer Taq, Deepest Foundation", "Angelic Accord")}
    assert tier_in == {"Ocelot Pride": "feeder", "Exalted Sunborn": "engine",
                       "Ojer Taq, Deepest Foundation": "engine", "Angelic Accord": "feeder"}
    assert tier_out == {"Black Panther, Wakandan King": "synergy",
                        "Boon Reflection": "engine",          # the cut worth a second look
                        "Omnipresence": "none",
                        "Lathiel, the Bounteous Dawn": "synergy"}
    accord = batch1.get("Angelic Accord")
    assert {r.kind for r in accord.relations} == {"enabler", "fuel", "payoff"}
    assert any("4/4" in r.note for r in accord.relations)


def test_generic_cards_read_as_no_interaction_not_as_weak():
    reading = _deck(CURRENT)
    for name in ("Sol Ring", "Swords to Plowshares", "Cultivate", "Heroic Intervention",
                 "Omnipresence", "Command Tower"):
        assert reading.get(name).tier == "none", name
    assert "not a weakness by itself" in cr.format_report(reading)


def test_body_only_cards_and_the_scaling_stat():
    reading = _deck(CURRENT)
    elves = reading.get("Llanowar Elves")
    assert elves.tier == "body"
    assert elves.relations[0].note == "enters as a creature (toughness 1)"
    assert reading.get("Craterhoof Behemoth").relations[0].note.endswith("(toughness 5)")


def test_basics_are_skipped_and_cards_are_unique():
    reading = _deck(CURRENT)
    names = [c.name for c in reading.cards]
    assert "Plains" not in names and "Forest" not in names
    assert len(names) == len(set(names))
    assert TROSTANI not in names


def test_target_list_has_fewer_engine_pieces_but_is_read_completely():
    reading = _deck(TARGET)
    assert reading.lookup_failures == 0
    assert set(cr.engine_piece_names(reading)) >= {"Anointed Procession", "Parallel Lives"}


# --------------------------------------------------------------------------- #
# The rule file's own examples
# --------------------------------------------------------------------------- #

def test_engine_pieces_rule_examples():
    """engine_pieces: "Roaming Throne naming Goblin with Zada, Helm of
    the Host with Yennett"."""
    throne = _one("Zada, Hedron Grinder", "Roaming Throne")
    assert throne.tier == "engine" and throne.kinds() == ("multiplier",)
    helm = _one("Yennett, Cryptic Sovereign", "Helm of the Host")
    assert helm.tier == "engine" and helm.kinds() == ("copy",)


def test_traps_rule_example():
    """traps: "Chandra's Ignition copied by Zada kills his own creatures"."""
    ignition = _one("Zada, Hedron Grinder", "Chandra's Ignition")
    assert ignition.tier == "trap"
    assert "each other creature" in ignition.relations[0].evidence
    # Not a trap for a commander that does not copy it.
    assert _one(TROSTANI, "Chandra's Ignition").tier == "none"


def test_self_target_ok_rule_example():
    """self_target_ok: one-target spells are strong with copy commanders."""
    for name in ("Expedite", "Fists of Flame"):
        card = _one("Zada, Hedron Grinder", name)
        assert card.tier == "synergy" and card.kinds() == ("enabler",), name
    # Removal also says "target creature", but nobody aims it at Zada.
    assert _one("Zada, Hedron Grinder", "Swords to Plowshares").tier == "none"
    assert _one("Zada, Hedron Grinder", "Blasphemous Act").tier == "none"


def test_copy_effects_respect_nonlegendary():
    """Kiki-Jiki copies "target nonlegendary creature": never a commander."""
    assert _one("Yennett, Cryptic Sovereign", "Kiki-Jiki, Mirror Breaker").tier == "none"
    assert _one("Krenko, Mob Boss", "Kiki-Jiki, Mirror Breaker").tier == "body"  # a Goblin


def test_extra_trigger_effects_are_scoped_to_what_they_double():
    """Panharmonicon doubles triggers caused by an artifact or creature
    ENTERING: Trostani's yes, Zada's cast trigger no, Krenko has none."""
    assert _one(TROSTANI, "Panharmonicon").tier == "engine"
    assert _one("Zada, Hedron Grinder", "Panharmonicon").tier == "none"
    assert _one("Krenko, Mob Boss", "Panharmonicon").tier == "none"


def test_typed_haste_reaches_only_a_commander_of_that_type():
    chieftain = _one("Krenko, Mob Boss", "Goblin Chieftain")
    assert chieftain.tier == "engine"
    assert ("fuel", "untap") in {(r.kind, r.about) for r in chieftain.relations}
    assert _one("Yennett, Cryptic Sovereign", "Goblin Chieftain").tier == "none"
    assert _one("Krenko, Mob Boss", "Seedborn Muse").tier == "engine"
    assert _one("Krenko, Mob Boss", "Parallel Lives").tier == "engine"


def test_one_shot_and_repeatable_enablers_differ():
    assert _one("Korvold, Fae-Cursed King", "Viscera Seer").tier == "feeder"
    assert _one("Korvold, Fae-Cursed King", "Sakura-Tribe Elder").tier == "synergy"
    assert _one("Tatyova, Benthic Druid", "Exploration").tier == "feeder"
    assert _one("Tatyova, Benthic Druid", "Cultivate").tier == "synergy"
    assert _one("Tatyova, Benthic Druid", "Command Tower").tier == "body"
    assert _one("Tatyova, Benthic Druid", "Sol Ring").tier == "none"


def test_counter_and_type_commanders():
    assert _one("Atraxa, Praetors' Voice", "Hardened Scales").kinds() == ("multiplier",)
    assert _one("Atraxa, Praetors' Voice", "Doubling Season").tier == "engine"
    seer = _one("Edgar Markov", "Viscera Seer")
    assert seer.tier == "body" and {r.kind for r in seer.relations} == {"enabler", "type"}
    assert _one("Edgar Markov", "Sol Ring").tier == "none"


# --------------------------------------------------------------------------- #
# Output forms
# --------------------------------------------------------------------------- #

def test_ledger_text_fills_the_oracle_vs_commander_cell():
    reading = _deck(BATCH1)
    assert cr.ledger_text(reading.get("Parallel Lives")) == (
        "engine — multiplier: multiplies the tokens the commander makes")
    assert cr.ledger_text(reading.get("Sol Ring")) == "no interaction read"
    assert cr.ledger_text(None) == ""
    assert cr.ledger_text(cr.CardReading("X", "unknown")) == ""


def test_advisor_payload_is_compact_and_says_what_it_is():
    payload = cr.advisor_payload(_deck(BATCH1))
    assert "fixed pattern vocabulary" in payload["note"]
    assert [row["card"] for row in payload["engine_pieces"]][:2] == [
        "Anointed Procession", "Cleric Class"]
    assert payload["traps"] == []
    assert "Sol Ring" in payload["no_interaction_read"]
    assert len(json.dumps(payload)) < 12_000


def test_report_and_json_agree():
    reading = _deck(BATCH1)
    text = cr.format_report(reading)
    assert "Engine pieces" in text and "Feeders" in text
    doc = reading.to_dict()
    assert doc["counts"]["engine"] == 10
    assert doc["understood"] is True
    json.dumps(doc)


def test_read_names_matches_read_deck():
    text = BATCH1.read_text("utf-8")
    by_names = cr.read_names(TROSTANI, dck_utils.main_card_names(text), lookup=LOOKUP)
    assert cr.shielded_names(by_names) == cr.shielded_names(_deck(BATCH1))
    assert cr.read_names("", ["Sol Ring"], lookup=LOOKUP) is None


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def test_cli_text_and_json(capsys):
    args = [str(BATCH1), "--oracle-json", str(MIKU_ORACLE), "--cache-only"]
    assert cr.main(args + ["--card", "Boon Reflection", "--card", "Omnipresence"]) == 0
    out = capsys.readouterr().out
    assert "Commander reading — Trostani, Selesnya's Voice" in out
    assert "Boon Reflection: engine — multiplier: multiplies the life the commander makes" in out
    assert "Omnipresence: no interaction read" in out
    assert cr.main(args + ["--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["counts"]["engine"] == 10


def test_cli_errors(tmp_path, capsys):
    assert cr.main([str(tmp_path / "missing.dck")]) == 2
    bad = tmp_path / "bad.json"
    bad.write_text("{}", "utf-8")
    assert cr.main([str(BATCH1), "--oracle-json", str(bad)]) == 2
    no_cmd = tmp_path / "no.dck"
    no_cmd.write_text("[Main]\n1 Sol Ring\n", "utf-8")
    assert cr.main([str(no_cmd), "--cache-only"]) == 1
    capsys.readouterr()


# --------------------------------------------------------------------------- #
# Opt-in only: nothing existing changes unless the variable is set
# --------------------------------------------------------------------------- #

def test_is_enabled_reads_the_environment(monkeypatch):
    monkeypatch.delenv(cr.ENV_VAR, raising=False)
    assert cr.is_enabled() is False
    for value in ("1", "true", "ON"):
        monkeypatch.setenv(cr.ENV_VAR, value)
        assert cr.is_enabled() is True
    monkeypatch.setenv(cr.ENV_VAR, "0")
    assert cr.is_enabled() is False


def test_judge_prompt_is_unchanged_without_the_opt_in(monkeypatch):
    from commander_builder import _deck_judge_prompt as jp
    a, b = CURRENT.read_text("utf-8"), BATCH1.read_text("utf-8")
    monkeypatch.delenv(cr.ENV_VAR, raising=False)
    off = jp.build_judge_prompt(deck_a_text=a, deck_b_text=b, lookup=LOOKUP)
    assert "COMMANDER INTERACTION" not in off
    assert jp._commander_reading_block([TROSTANI], ["Omnipresence"], ["Ocelot Pride"], LOOKUP) == ""
    # The tail of the prompt is exactly the pre-existing text.
    assert off.endswith(
        "\n\nBoth decks are otherwise the same list. Judge the difference above\n"
        "against the stated intent, score the five dimensions, and return the\n"
        "strict JSON object. No outcome claims.\n")
    monkeypatch.setenv(cr.ENV_VAR, "1")
    on = jp.build_judge_prompt(deck_a_text=a, deck_b_text=b, lookup=LOOKUP)
    block = jp._commander_reading_block(
        [TROSTANI], *jp.changed_cards(a, b)[:2], LOOKUP)
    assert block and on.replace(block, "") == off
    assert "  - Boon Reflection: engine — multiplier: multiplies the life the commander makes" in on
    assert "  - Omnipresence: no interaction read" in on
    assert "  - Exalted Sunborn: engine" in on
    # Blinding: the block names positions only, never a file or deck name.
    assert "Miku" not in block and ".dck" not in block


def test_claude_advisor_request_gains_a_key_only_when_opted_in(monkeypatch):
    from commander_builder import _advisor_claude as ac
    deck = set(dck_utils.main_card_names(BATCH1.read_text("utf-8")))
    monkeypatch.setattr(cr, "cache_only_lookup", LOOKUP)
    monkeypatch.delenv(cr.ENV_VAR, raising=False)
    assert ac._optional_signals(TROSTANI, deck) == {}
    monkeypatch.setenv(cr.ENV_VAR, "1")
    extra = ac._optional_signals(TROSTANI, deck)
    assert list(extra) == ["commander_interaction"]
    assert len(extra["commander_interaction"]["engine_pieces"]) == 10
    # A commander the cache has never seen adds nothing rather than failing.
    assert ac._optional_signals("No Such Commander", deck) == {}


@pytest.fixture
def trostani_page(monkeypatch, offline_scryfall):
    """The real Trostani EDHREC page (trimmed fixture, 43 cards) with every
    card lookup served from the oracle fixture (names the fixture does not
    hold — the page's candidate adds — miss instantly, offline)."""
    from commander_builder import _advisor_heuristic as ah
    from commander_builder import edhrec_client, scryfall_client, staples
    payload = json.loads((FIXTURES / "edhrec_commander_page_trostani_regular_2026-12-19.json")
                         .read_text("utf-8"))
    served = chain(LOOKUP)
    for module in (scryfall_client, staples):
        monkeypatch.setattr(module, "lookup_card",
                            lambda name, cache=True, cache_only=False: served(name))
    monkeypatch.setattr(ah, "_cached_scryfall", served)
    monkeypatch.setattr(cr, "cache_only_lookup", served)
    # The checked-in page is a trimmed capture; its 43 names are below the
    # advisor's 50-name floor for emitting cuts. Lower the floor for this
    # test only so the cut loop runs on the real page.
    monkeypatch.setattr(ah, "MIN_EDHREC_SIGNAL_FOR_CUTS", 40)
    return edhrec_client._page_from_payload(TROSTANI, "trostani-selesnyas-voice", payload)


def test_heuristic_cuts_are_unchanged_without_the_opt_in(monkeypatch, trostani_page):
    from commander_builder import _advisor_heuristic as ah
    text = CURRENT.read_text("utf-8")
    deck = set(dck_utils.main_card_names(text))

    def cuts():
        recs = ah._heuristic_swap_recommendations(
            deck_cards=deck, edhrec_page=trostani_page, deck_text=text)
        return [r.card for r in recs if r.action == "cut"]

    monkeypatch.delenv(cr.ENV_VAR, raising=False)
    assert ah._commander_reading_shield(deck, TROSTANI) == frozenset()
    off = cuts()
    # The default cut order offers a token doubler in a populate deck as
    # "off-theme" — the survey's "wrong direction" finding, reproduced.
    assert "Anointed Procession" in off
    monkeypatch.setenv(cr.ENV_VAR, "1")
    on = cuts()
    shield = ah._commander_reading_shield(deck, TROSTANI)
    assert "anointed procession" in shield and "sol ring" not in shield
    assert not {c.lower() for c in on} & shield
    assert "Anointed Procession" not in on
    # Cards the reading does not shield keep their place and order.
    assert [c for c in off if c.lower() not in shield] == on[:len(
        [c for c in off if c.lower() not in shield])]
    monkeypatch.delenv(cr.ENV_VAR)
    assert cuts() == off
