"""Flow report + the opt-in patched-Forge switch (2026-12-19).

WHY these tests use the two ``forge_*_game_2026-12-19.txt`` fixtures: they
are real Forge output cut from the ``forge-build`` lane's job log (see the
provenance header in each file) — one game with ``-Dcb.flow=1`` and one
without. The ``Flow:`` line shape is never written by hand here, so a
schema change in the patch shows up as a failing test rather than as a
report quietly built on a format Forge no longer emits.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from commander_builder import flow_report, forge_runner
from commander_builder.cli import BY_NAME
from commander_builder.game_analyzer import analyze
from commander_builder.log_parser import parse
from commander_builder.replay_timeline import parse_timeline, split_games

FIXTURES = Path(__file__).parent / "fixtures"
FLOW_LOG = (FIXTURES / "forge_flow_game_2026-12-19.txt").read_text(encoding="utf-8")
STOCK_LOG = (FIXTURES / "forge_stock_game_2026-12-19.txt").read_text(encoding="utf-8")
CARDS = FIXTURES / "forge_cardsfolder_2.0.16"
DECK = "Ai(1)-[USER] Miku Current [B3]"
# The owner's list is read-only input elsewhere; the tests need only a few
# names from it, so they carry their own small list.
DECKLIST = {"commanders": ["Trostani, Selesnya's Voice"],
            "main": ["Cultivate", "Aura Shards", "Kwia Vigorbloom", "Farseek",
                     "Halo Fountain", "Phyrexian Processor", "Rhys the Redeemed"]}


@pytest.fixture(scope="module")
def flow():
    return flow_report.build_report([FLOW_LOG], decklist=DECKLIST)


@pytest.fixture(scope="module")
def stock():
    return flow_report.build_report([STOCK_LOG], decklist=DECKLIST)


# -- the real line shape -------------------------------------------------

def test_fixture_flow_lines_parse_and_carry_the_schema():
    lines = [l for l in FLOW_LOG.splitlines() if l.startswith("Flow: ")]
    assert len(lines) == 31
    first = flow_report.parse_flow_line(lines[0])
    assert first["v"] == 1 and first["game"] == 1 and first["turn"] == 1
    assert first["player"] == DECK
    for key in ("end", "land_played", "lands_played", "casts", "abilities", "mana_spent",
                "off_turn_casts", "off_turn_mana", "to_hand", "hand", "hand_cards",
                "lands_in_hand", "drawn", "lands", "untapped_lands", "mana_available",
                "mana_unused", "permanents", "creatures", "library", "life",
                "commanders", "hand_end"):
        assert key in first, key
    assert {"name", "id", "mv", "land"} <= set(first["hand_cards"][0])
    assert first["commanders"][0]["name"] == "Trostani, Selesnya's Voice"


def test_stock_game_has_no_flow_lines():
    assert "Flow: " not in STOCK_LOG


def test_parse_flow_line_rejects_non_flow_and_truncated_lines():
    assert flow_report.parse_flow_line("Turn: Turn 1 (Ai(1)-X)") is None
    real = next(l for l in FLOW_LOG.splitlines() if l.startswith("Flow: "))
    assert flow_report.parse_flow_line(real[: len(real) // 2]) is None


# -- report from Flow lines ----------------------------------------------

def test_flow_report_headline(flow):
    assert flow["deck"] == DECK
    assert flow["games"] == 1 and flow["complete_games"] == 1
    assert flow["has_flow"] is True and flow["own_turns"] == 6
    assert flow["results"] == {"wins": 0, "losses": 1, "cut_off": 0,
                               "loss_reasons": {"life total reached 0": 1},
                               "avg_own_turns": 6.0}
    assert flow["mulligans"] == {"games_with_mulligan": 0, "kept_sizes": [7]}
    assert flow["per_game"] == [{"game": [0, 1], "turns": 6, "cards_seen": 13,
                                 "spells_cast": 7, "lands_played": 4}]


def test_flow_report_missed_land_drop_knows_the_hand_was_empty_of_lands(flow):
    turn4 = flow["by_turn"][3]
    assert turn4["own_turn"] == 4
    assert turn4["missed_land"] == 1 and turn4["missed_with_land_in_hand"] == 0
    assert turn4["avg_lands"] == 4.0 and turn4["avg_mana_unused"] == 0.0
    assert turn4["avg_hand"] == 5.0
    assert any(s.startswith("Turn 4: land drop missed in 1 of 1 game(s) (no land in hand)")
               for s in flow["summary"])


def test_flow_report_mana_values_and_commander(flow):
    assert flow["first_cast_by_mv"] == {
        "1": {"games": 1, "avg_own_turn": 1.0}, "2": {"games": 1, "avg_own_turn": 2.0},
        "3": {"games": 1, "avg_own_turn": 6.0}, "4": {"games": 1, "avg_own_turn": 3.0}}
    assert flow["commander"]["first_cast_turns"] == [3]
    assert flow["dead_turns"]["count"] == 0
    assert flow["clogged_turns"] == []


def test_flow_report_card_table(flow):
    cards = {c["name"]: c for c in flow["cards"]}
    cultivate = cards["Cultivate"]
    # In the opening hand, never cast, affordable on 5 of the 6 turns held.
    assert cultivate["avg_seen_turn"] == 0.0 and cultivate["games_cast"] == 0
    assert cultivate["turns_held"] == 6 and cultivate["turns_held_castable"] == 5
    rhys = cards["Rhys the Redeemed"]
    assert rhys["avg_seen_turn"] == 1.0 and rhys["avg_cast_turn"] == 1.0
    assert cards["Forest"]["land"] is True and cards["Forest"]["avg_cast_turn"] == 1.0
    assert flow["cards"][0]["name"] == "Cultivate"  # sorted by held-while-affordable
    assert flow["drawn_never_cast"] == ["Aura Shards", "Cultivate", "Kwia Vigorbloom"]
    assert set(flow["never_cast"]) == {"Aura Shards", "Cultivate", "Kwia Vigorbloom",
                                       "Halo Fountain", "Phyrexian Processor"}


def test_small_samples_are_called_anecdotes(flow):
    assert flow["summary"][0].startswith("Only 1 game(s)")


# -- report from the stock log alone -------------------------------------

def test_stock_report_works_without_the_patch(stock):
    assert stock["deck"] == DECK and stock["has_flow"] is False
    assert stock["results"]["wins"] == 1 and stock["own_turns"] == 8
    assert stock["per_game"] == [{"game": [0, 1], "turns": 8, "cards_seen": None,
                                  "spells_cast": 9, "lands_played": 7}]
    assert [r["land_played_pct"] for r in stock["by_turn"][:3]] == [100.0, 100.0, 100.0]
    assert stock["commander"]["first_cast_turns"] == [5]
    cards = {c["name"]: c for c in stock["cards"]}
    assert cards["Sakura-Tribe Elder"]["activations"] == 1
    assert cards["Bloombrute"]["avg_cast_turn"] == 3.0


def test_stock_report_says_what_it_cannot_know(stock):
    assert stock["clogged_turns"] is None and stock["drawn_never_cast"] is None
    row = stock["by_turn"][0]
    assert row["avg_hand"] is None and row["avg_mana_unused"] is None
    assert row["missed_with_land_in_hand"] is None
    assert any("No Flow lines" in s for s in stock["summary"])


def test_in_play_block_names_cards_seen_in_play_without_a_cast():
    # Real stock log, seat 3 (Filler Ezuri): Natural Order fetched Regal
    # Force. Its enters trigger went on the stack under seat 3 and it was
    # later assigned to block; no "cast Regal Force" line exists.
    r = flow_report.build_report(
        [STOCK_LOG], deck="Ai(3)-",
        decklist={"commanders": [], "main": ["Regal Force", "Natural Order"]})
    assert r["in_play"]["Regal Force"] == {
        "games": 1, "games_not_cast": 1, "triggers": 1, "combat": 1}
    # A card that was cast and then fought: in play, but not "not cast".
    assert r["in_play"]["Craterhoof Behemoth"]["games_not_cast"] == 0
    assert r["never_cast"] == ["Regal Force"]
    assert r["in_play_never_cast"] == ["Regal Force"]
    assert "Never cast, but seen in play" in flow_report.render_text(r)
    # The card table is unchanged by it: no row for a card that never
    # reached the hand and was never cast.
    assert "Regal Force" not in {c["name"] for c in r["cards"]}


def test_in_play_block_is_per_seat_and_needs_a_decklist_for_the_list(stock):
    assert "Regal Force" not in stock["in_play"]        # seat 1's report
    assert stock["in_play_never_cast"] == []             # seat 1 cast all it had in play
    bare = flow_report.build_report([STOCK_LOG], deck="Ai(3)-")
    assert bare["in_play_never_cast"] is None            # no decklist given
    assert bare["in_play"]["Regal Force"]["games_not_cast"] == 1


def test_stock_casts_are_priced_through_the_lookup():
    priced = flow_report.build_report(
        [STOCK_LOG], mv_lookup={"Llanowar Elves": 1.0, "Bloombrute": 3.0}.get)
    assert priced["first_cast_by_mv"] == {"1": {"games": 1, "avg_own_turn": 1.0},
                                          "3": {"games": 1, "avg_own_turn": 3.0}}


def test_ai_marker_real_wording_is_counted(stock):
    # The 2.0.16 wording ("default (ie. inherited from base class)
    # implementation of confirmAction is used by ...") on stderr.
    assert stock["ai_markers"] == {"Ezuri, Renegade Leader": 1}


def test_two_logs_are_two_games_and_keep_their_own_numbers():
    both = flow_report.build_report([FLOW_LOG, STOCK_LOG])
    assert both["games"] == 2 and both["own_turns"] == 14
    assert both["results"]["wins"] == 1 and both["results"]["losses"] == 1
    assert both["by_turn"][0]["games"] == 2
    assert [g["game"] for g in both["per_game"]] == [[0, 1], [1, 1]]


def test_deck_selection():
    assert flow_report.pick_player([FLOW_LOG]) == DECK
    assert flow_report.pick_player([FLOW_LOG], "ezuri") == "Ai(3)-Filler Ezuri 1 [B3]"
    assert flow_report.pick_player([FLOW_LOG], "Muxus") is None  # two seats match
    report = flow_report.build_report([FLOW_LOG], "no such deck")
    assert report["games"] == 0 and "no single deck" in report["error"]
    assert flow_report.render_text(report).startswith("flow report: no single deck")


def test_render_text_has_every_section(flow):
    text = flow_report.render_text(flow)
    for heading in ("Flow report - " + DECK, "Where it stalls", "By turn",
                    "First turn each mana value was cast", "Per game", "Cards (sorted",
                    "Drawn at least once but never cast or played (3)",
                    "In the list but never cast or played in any game (5"):
        assert heading in text, heading
    assert flow_report.render_text(flow, max_cards=2).count("more (use --json") == 1


# -- Forge's own AI flags -------------------------------------------------

def test_ai_hints_missing_res_dir_means_no_flags():
    hints = flow_report.read_ai_hints(
        DECKLIST["commanders"] + DECKLIST["main"], CARDS.parent / "_res_dir_shim")
    assert hints == {}  # a missing res dir is "no flags known", not a crash


def test_ai_hints_read_the_real_script_format(tmp_path):
    res = tmp_path / "res"
    (res / "cardsfolder").mkdir(parents=True)
    for sub in ("f", "h", "p", "t"):
        (res / "cardsfolder" / sub).mkdir()
        for src in (CARDS / sub).glob("*.txt"):
            (res / "cardsfolder" / sub / src.name).write_bytes(src.read_bytes())
    names = DECKLIST["commanders"] + DECKLIST["main"]
    expected = {"Farseek": "Random", "Phyrexian Processor": "All"}
    assert flow_report.read_ai_hints(names, res) == expected
    # Release bundles ship the same tree inside cardsfolder.zip.
    bundle = tmp_path / "bundle" / "cardsfolder"
    bundle.mkdir(parents=True)
    with zipfile.ZipFile(bundle / "cardsfolder.zip", "w") as zf:
        for src in CARDS.glob("*/*.txt"):
            zf.write(src, f"{src.parent.name}/{src.name}")
    assert flow_report.read_ai_hints(names, bundle.parent) == expected
    report = flow_report.build_report([FLOW_LOG], decklist=DECKLIST, ai_hints=expected)
    assert report["ai_flagged"] == expected
    assert {c["name"]: c["ai_hint"] for c in report["cards"]}["Farseek"] == "Random"
    assert "Phyrexian Processor: AI:RemoveDeck:All" in flow_report.render_text(report)


# -- existing parsers ignore Flow lines ----------------------------------

def _without_flow(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.startswith("Flow: "))


def test_existing_parsers_ignore_flow_lines():
    stripped = _without_flow(FLOW_LOG)
    assert stripped != FLOW_LOG
    assert parse(FLOW_LOG) == parse(stripped)
    assert parse(FLOW_LOG).games_completed == 1
    assert analyze(FLOW_LOG) == analyze(stripped)
    with_flow, without = split_games(FLOW_LOG), split_games(stripped)
    assert len(with_flow) == len(without) == 1
    assert parse_timeline(with_flow[0]["text"]) == parse_timeline(without[0]["text"])


# -- runner switch --------------------------------------------------------

def _fake_install(tmp_path, monkeypatch):
    vendor = tmp_path / "forge"
    vendor.mkdir()
    (vendor / "forge-gui-desktop-2.0.14-jar-with-dependencies.jar").write_bytes(b"")
    monkeypatch.setattr(forge_runner, "VENDOR_FORGE", vendor)
    monkeypatch.setattr(forge_runner, "VENDOR_JRE", tmp_path / "jre")
    monkeypatch.setattr(forge_runner.shutil, "which", lambda _name: "/usr/bin/java")
    return vendor


def _captured_cmd(monkeypatch, runner):
    seen = {}

    def fake_run(cmd, timeout, cwd):
        seen["cmd"], seen["cwd"] = cmd, cwd
        return "", "", 0, False, None

    monkeypatch.setattr(forge_runner, "_run_blocking", fake_run)
    runner.run(deck_filenames=["a.dck", "b.dck", "c.dck", "d.dck"], num_games=1)
    return seen


def test_runner_default_is_stock(tmp_path, monkeypatch):
    vendor = _fake_install(tmp_path, monkeypatch)
    monkeypatch.delenv(forge_runner.FORGE_JAR_ENV, raising=False)
    monkeypatch.delenv(forge_runner.FORGE_FLOW_ENV, raising=False)
    runner = forge_runner.ForgeRunner.locate()
    assert runner.forge_dir == vendor and runner.forge_jar.parent == vendor
    seen = _captured_cmd(monkeypatch, runner)
    assert seen["cmd"][1:3] == ["-jar", str(runner.forge_jar)]
    assert not any(part.startswith("-D") for part in seen["cmd"])


def test_runner_uses_the_patched_jar_and_its_directory(tmp_path, monkeypatch):
    _fake_install(tmp_path, monkeypatch)
    patched = tmp_path / "forge-patched"
    patched.mkdir()
    jar = patched / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar"
    jar.write_bytes(b"")
    monkeypatch.setenv(forge_runner.FORGE_JAR_ENV, str(jar))
    monkeypatch.setenv(forge_runner.FORGE_FLOW_ENV, "1")
    runner = forge_runner.ForgeRunner.locate()
    assert runner.forge_jar == jar.resolve() and runner.forge_dir == patched.resolve()
    seen = _captured_cmd(monkeypatch, runner)
    assert seen["cmd"][1:4] == ["-Dcb.flow=1", "-jar", str(jar.resolve())]
    assert seen["cwd"] == str(patched.resolve())


def test_runner_missing_override_fails_loudly(tmp_path, monkeypatch):
    _fake_install(tmp_path, monkeypatch)
    monkeypatch.setenv(forge_runner.FORGE_JAR_ENV, str(tmp_path / "nope.jar"))
    with pytest.raises(FileNotFoundError, match=forge_runner.FORGE_JAR_ENV):
        forge_runner.ForgeRunner.locate()


@pytest.mark.parametrize("value,expected", [("1", True), ("true", True), ("on", True),
                                            ("0", False), ("", False), ("no", False)])
def test_flow_flag_values(monkeypatch, value, expected):
    monkeypatch.setenv(forge_runner.FORGE_FLOW_ENV, value)
    assert forge_runner.flow_logging_enabled() is expected


# -- CLI ------------------------------------------------------------------

def test_cli_text_and_json(tmp_path, capsys):
    log = tmp_path / "game.txt"
    log.write_text(FLOW_LOG, encoding="utf-8")
    assert flow_report.main([str(log)]) == 0
    assert "Where it stalls" in capsys.readouterr().out
    assert flow_report.main([str(log), "--json", "--deck", "Miku"]) == 0
    assert json.loads(capsys.readouterr().out)["own_turns"] == 6


def test_cli_errors(tmp_path, capsys):
    assert flow_report.main([str(tmp_path / "missing.txt")]) == 2
    log = tmp_path / "game.txt"
    log.write_text(FLOW_LOG, encoding="utf-8")
    assert flow_report.main([str(log), "--deck", "nobody"]) == 1
    assert "no single deck" in capsys.readouterr().err


def test_cli_reads_a_deck_file_and_forge_res(tmp_path, capsys):
    log = tmp_path / "game.txt"
    log.write_text(FLOW_LOG, encoding="utf-8")
    deck = tmp_path / "deck.dck"
    deck.write_text("[metadata]\nName=T\n[Commander]\n1 Trostani, Selesnya's Voice\n"
                    "[Main]\n1 Cultivate\n1 Phyrexian Processor\n", encoding="utf-8")
    res = tmp_path / "res" / "cardsfolder" / "p"
    res.mkdir(parents=True)
    (res / "phyrexian_processor.txt").write_bytes(
        (CARDS / "p" / "phyrexian_processor.txt").read_bytes())
    assert flow_report.main([str(log), "--deck-file", str(deck),
                             "--forge-res", str(tmp_path / "res")]) == 0
    out = capsys.readouterr().out
    assert "Phyrexian Processor: AI:RemoveDeck:All" in out
    assert "Drawn at least once but never cast or played (1)" in out


def test_registered_under_the_umbrella_cli():
    assert BY_NAME["flow"].script == "commander-flow"


# -- abilities activated on another player's turn ---------------------------

def test_an_ability_activated_on_an_opponents_turn_is_recorded():
    """Filler Muxus 2 activates Goblin Trashmaster once, during Filler
    Muxus 1's turn. A card only used off-turn must not read never used."""
    lines = FLOW_LOG.splitlines()
    (hit,) = [i for i, l in enumerate(lines)
              if "Ai(4)-Filler Muxus 2 [B3] activated Goblin Trashmaster" in l]
    last_turn = [l for l in lines[:hit] if l.startswith("Turn: ")][-1]
    assert "Ai(4)-Filler Muxus 2" not in last_turn       # not its own turn
    games, _ = flow_report.parse_games([FLOW_LOG], "Ai(4)-Filler Muxus 2 [B3]")
    assert games[0].off_turn_abilities == ["Goblin Trashmaster"]
    report = flow_report.build_report([FLOW_LOG], deck="Filler Muxus 2")
    cards = {c["name"]: c for c in report["cards"]}
    assert cards["Goblin Trashmaster"]["activations"] == 1


# -- a card played as its other face (2027-01-01) ---------------------------

def _rewrite_flow_lines(log, change):
    """The real fixture log with ``change(flow_dict)`` applied to each Flow
    payload of the deck under test; every other byte is kept."""
    out = []
    for line in log.splitlines():
        if line.startswith(flow_report.FLOW_PREFIX):
            d = json.loads(line[len(flow_report.FLOW_PREFIX):])
            if d.get("player") == DECK:
                change(d)
                line = flow_report.FLOW_PREFIX + json.dumps(d, separators=(",", ":"))
        out.append(line)
    return "\n".join(out) + "\n"


def _first_cast_and_land(report_log):
    cast = land = None
    for line in report_log.splitlines():
        if not line.startswith(flow_report.FLOW_PREFIX):
            continue
        d = json.loads(line[len(flow_report.FLOW_PREFIX):])
        if d.get("player") != DECK:
            continue
        if cast is None and d.get("casts"):
            cast = d["casts"][0]
        if land is None and d.get("land_played"):
            land = d["land_played"]
    return cast, land


def test_a_spell_cast_as_its_other_face_counts_for_the_card_in_the_list():
    # Forge logs the cast under the face that was cast; the hand (and the
    # deck list) carry the front name. Same card id in both places.
    cast, _ = _first_cast_and_land(FLOW_LOG)
    front, card_id = cast["name"], cast["id"]

    def as_back_face(d):
        for c in d.get("casts", []):
            if c.get("id") == card_id:
                c["name"] = "Some Back Face"

    log = _rewrite_flow_lines(FLOW_LOG, as_back_face)
    decklist = {"commanders": DECKLIST["commanders"], "main": [front]}
    before = flow_report.build_report([FLOW_LOG], decklist=decklist)
    after = flow_report.build_report([log], decklist=decklist)
    assert before["never_cast"] == []
    assert after["never_cast"] == [] and after["drawn_never_cast"] == []
    assert "Some Back Face" not in {row["name"] for row in after["cards"]}


def test_front_field_of_a_newer_jar_wins_over_the_played_face():
    cast, land = _first_cast_and_land(FLOW_LOG)
    front = cast["name"]

    def newer_jar(d):
        for c in d.get("casts", []):
            if c["name"] == front:
                c["name"], c["front"] = "Some Back Face", front
                c.pop("id", None)          # proves the field alone is enough
        if d.get("land_played") == land:
            d["land_played"], d["land_front"], d["land_id"] = "Some Land Face", land, 1

    log = _rewrite_flow_lines(FLOW_LOG, newer_jar)
    decklist = {"commanders": DECKLIST["commanders"], "main": [front, land]}
    report = flow_report.build_report([log], decklist=decklist)
    assert report["never_cast"] == []
    names = {row["name"] for row in report["cards"]}
    assert "Some Back Face" not in names and "Some Land Face" not in names


def test_truncation_marker_of_the_decision_log_is_not_a_verdict():
    # The patched jar ends a game's block with this line when it dropped
    # verdicts at its cap; it has no "player" and must not be counted.
    marker = 'AiDecision: {"v":1,"truncated":true,"kept":20000}'
    base = flow_report.parse_decisions([FLOW_LOG], DECK)
    assert flow_report.parse_decisions([FLOW_LOG + marker + "\n"], DECK) == base
