"""Round-5 review fixes of the Forge sim pipeline (2026-12-30).

Forge output used here is REAL, from the captures under tests/fixtures:

  forge_stock_game_2026-12-19.txt     one played-out game, seat 1 wins
  forge_cut_off_game_2026-12-20.txt   one game Forge's clock stopped
  forge_unsupported_dfc_2026-12-28.txt  a console capture (stdout and
      stderr together) with "An unsupported card was requested" lines
  replays/multi_game.log              a pod log cut off in game 3

Three shapes have no capture and are built from a capture plus a line
whose format is taken from the Forge source (each test says so):

  * the true-draw Game Result line, SimulateMatch.java:291
        "Game Result: Game %d ended in a Draw! Took %d ms."
  * a game that crashed inside Forge: SimulateMatch.java:260-266 prints
    the trace on stderr and ends the game with setGameOver(Draw), the
    same call the clock stop makes, so stdout is the clock-stopped
    capture WITHOUT its "Stopping slow match as draw" line
  * "Could not load deck - <deck>, match cannot start" / "No deck found
    in <dir>", SimulateMatch.java:164 and :440
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from commander_builder import forge_batch as fb
from commander_builder import forge_runner as fr
from commander_builder import game_analyzer, log_parser
from commander_builder import knowledge_stamps as ks
from commander_builder.forge_runner import SimResult

FIX = Path(__file__).parent / "fixtures"
STOCK = (FIX / "forge_stock_game_2026-12-19.txt").read_text(encoding="utf-8")
CUT_OFF = (FIX / "forge_cut_off_game_2026-12-20.txt").read_text(encoding="utf-8")
UNSUPPORTED = (FIX / "forge_unsupported_dfc_2026-12-28.txt").read_text(encoding="utf-8")
MULTI = (FIX / "replays" / "multi_game.log").read_text(encoding="utf-8")

# Seats of the two Miku captures (Forge's own names).
MIKU = ["[USER] Miku Current [B3].dck", "[USER] Miku Batch1 [B3].dck",
        "Filler Ezuri 1 [B3].dck", "Filler Ezuri 2 [B3].dck"]
STOCK_SEATS = ["[USER] Miku Current [B3].dck", "Filler Muxus 1 [B3].dck",
               "Filler Ezuri 1 [B3].dck", "Filler Muxus 2 [B3].dck"]

#: SimulateMatch.java:291 (format from source, not a capture).
DRAW_LINE = "Game Result: Game 1 ended in a Draw! Took 5000 ms."
#: A crashed game's stdout (see the module docstring; not a capture).
CRASHED = "\n".join(l for l in CUT_OFF.splitlines()
                    if not l.startswith("Stopping slow match")) + "\n"
#: SimulateMatch.java:440 and :164 (format from source, not a capture).
NO_DECK = ("Simulation mode\nNo deck found in C:\\x\\userdata\\decks\\commander\\\n"
           "Could not load deck - typo.dck, match cannot start\n")


def _ok(stdout, stderr=""):
    return SimResult(cmd=["forge"], returncode=0, duration_sec=1.0,
                     stdout=stdout, stderr=stderr, timed_out=False, error=None)


class _SeqRunner:
    """Returns scripted results in order (the last repeats)."""

    def __init__(self, sims):
        self.sims = list(sims)
        self.calls = []

    def run(self, deck_filenames, num_games, **kwargs):
        self.calls.append((list(deck_filenames), num_games, kwargs))
        return self.sims[min(len(self.calls), len(self.sims)) - 1]


def _decks(folder: Path, names, body="[Main]\n1 Forest\n", name_line=True):
    folder.mkdir(parents=True, exist_ok=True)
    for n in names:
        meta = f"[metadata]\nName={Path(n).stem}\n" if name_line else ""
        (folder / n).write_text(meta + body, encoding="utf-8")
    return [folder / n for n in names]


def _real_runner(tmp_path, monkeypatch, stdout, stderr="", returncode=0, jar=None):
    """A real ForgeRunner whose process launch is stubbed; returns
    ``(runner, seen)`` where ``seen["cmd"]`` is the last command line."""
    seen: dict = {}

    def _fake(cmd, timeout, cwd, **kwargs):
        seen["cmd"] = list(cmd)
        seen["timeout"] = timeout
        return stdout, stderr, returncode, False, None

    monkeypatch.setattr(fr, "_run_blocking", _fake)
    monkeypatch.setattr(fr, "_run_streaming", _fake)
    forge_dir = tmp_path / "forge"
    forge_dir.mkdir(exist_ok=True)
    return fr.ForgeRunner(Path("java"), jar or forge_dir / "x.jar", forge_dir), seen


def _forge_params(cmd):
    """Forge's own argument rule (SimulateMatch.java:56-75) applied to a
    command line: {flag: [values]}."""
    args = cmd[cmd.index("sim") + 1:]
    params: dict = {}
    cur = None
    for a in args:
        if a[0] == "-":
            cur = params.setdefault(a[1:], [])
        else:
            cur.append(a)
    return params


# ---------------------------------------------------------------------------
# SIM-06: the true-draw line
# ---------------------------------------------------------------------------

def _draw_then_win():
    """Game 1 of the multi-game capture ending in a true draw, then the
    real played-out stock game as game 2."""
    g1 = MULTI.splitlines()
    end = next(i for i, l in enumerate(g1) if l.startswith("Game Result: Game 1"))
    body = [l for l in g1[1:end] if not l.startswith("Game Outcome: Ai(")]
    return "\n".join(body + [DRAW_LINE]) + "\n" + STOCK


def test_true_draw_is_a_game_with_no_winner():
    log = _draw_then_win()
    parsed = log_parser.parse(log)
    assert parsed.games_completed == 2
    assert parsed.true_draws == 1 and parsed.draws == 1
    assert parsed.clock_draws == 0 and parsed.crashed_games == 0
    games = game_analyzer.analyze(log).games
    assert len(games) == 2
    draw, played = games
    assert draw.is_draw and draw.true_draw
    assert draw.winner_seat is None and draw.resolved_winner_seat is None
    assert draw.duration_ms == 5000
    # Game 2's winner is not marked eliminated by game 1's deaths.
    assert played.winner_seat == 1
    assert not next(d for d in played.deck_stats if d.seat == 1).eliminated


def test_true_draw_gives_no_credit_in_ab_and_gauntlet(tmp_path):
    a, b = _decks(tmp_path, ["Alpha Ramp [B3].dck", "Beta Control [B3].dck"])
    g1 = _draw_then_win().split(DRAW_LINE)[0] + DRAW_LINE + "\n"
    res = fb.run_ab_simulation(a, b, games=1, runner=_SeqRunner([_ok(g1)]),
                               fillers=["f1.dck", "f2.dck"])
    assert res.status == "done" and res.games == 1
    assert (res.wins_a, res.wins_b, res.true_draws, res.clock_draws) == (0, 0, 1, 0)
    g = fb.run_gauntlet_simulation(a, ["b.dck", "c.dck", "d.dck"], games=1,
                                   runner=_SeqRunner([_ok(g1)]))
    assert (g.wins, g.losses, g.draws, g.true_draws) == (0, 0, 1, 1)


def test_pod_abort_check_counts_a_drawn_game():
    from commander_builder.compare_versions import _make_pod_abort_check
    check, state = _make_pod_abort_check(["a.dck", "b.dck"], "a.dck", "b.dck", 5)
    assert check(DRAW_LINE) is False
    assert state["games_seen"] == 1 and state["old_wins"] == state["new_wins"] == 0


# ---------------------------------------------------------------------------
# SIM-04: a game that crashed inside Forge
# ---------------------------------------------------------------------------

def test_every_real_played_out_game_has_one_winner_line():
    """The signal: a game that ended by itself has exactly one "has won"
    outcome line; only a game Forge ended has more."""
    assert sum(1 for l in STOCK.splitlines()
               if log_parser._OUTCOME_WON.match(l)) == 1
    assert sum(1 for l in CUT_OFF.splitlines()
               if log_parser._OUTCOME_WON.match(l)) == 4


def test_crashed_game_is_not_a_win():
    assert "has won!" in CRASHED
    assert not [l for l in CRASHED.splitlines() if l.startswith("Stopping slow")]
    parsed = log_parser.parse(CRASHED)
    assert parsed.games_completed == 1 and parsed.crashed_games == 1
    assert parsed.clock_draws == 0 and parsed.draws == 1
    assert [d.wins for d in parsed.deck_results] == [0, 0, 0, 0]
    assert parsed.crash_named_wins == {2: 1}
    (game,) = game_analyzer.analyze(CRASHED).games
    assert game.crashed and game.is_draw
    assert game.winner_seat is None and game.resolved_winner_seat is None
    assert game.crash_named_winner_seat == 2


def test_crashed_game_gives_no_credit_and_is_counted(tmp_path):
    a, b = _decks(tmp_path, MIKU[:2])
    # Game 2 seats are [B, A]: Forge's named seat 2 would be deck A.
    res = fb.run_ab_simulation(a, b, games=2, fillers=MIKU[2:],
                               runner=_SeqRunner([_ok(STOCK), _ok(CRASHED)]))
    assert res.status == "done" and res.games == 2
    assert (res.wins_a, res.wins_b) == (1, 0)
    assert res.crashed_games == 1 and res.clock_draws == 0
    assert res.to_dict()["crashed_games"] == 1


def test_played_out_and_clock_stopped_games_are_unchanged():
    assert log_parser.parse(STOCK).crashed_games == 0
    cut = log_parser.parse(CUT_OFF)
    assert (cut.clock_draws, cut.crashed_games) == (1, 0)


# ---------------------------------------------------------------------------
# SIM-09: a seat with no Life line is at the starting life
# ---------------------------------------------------------------------------

def test_untouched_seat_leads_a_clock_stopped_game():
    """Game 2 of the multi-game capture: seats 1-3 lost life (39, 33, 28),
    seat 4 has no Life line. Forge logs Life only on a change, so seat 4
    is at 40 and is the leader; it used to be left out and seat 1 (39)
    was credited."""
    lines = MULTI.splitlines()
    g1 = next(i for i, l in enumerate(lines) if l.startswith("Game Result: Game 1"))
    g2 = next(i for i, l in enumerate(lines) if l.startswith("Game Result: Game 2"))
    game2 = "\n".join(lines[g1 + 1:g2 + 1]) + "\n"
    assert "Ai(4)-Delta Combo [B3] 40 >" not in game2
    (game,) = game_analyzer.analyze(game2).games
    seat4 = next(d for d in game.deck_stats if d.seat == 4)
    assert seat4.ending_life == 40 and seat4.starting_life == 40
    assert game.is_draw and game.resolved_winner_seat == 4


def test_no_life_line_at_all_leaves_the_life_unknown():
    (game,) = game_analyzer.analyze(CUT_OFF).games
    if not any(l.startswith("Life:") for l in CUT_OFF.splitlines()):
        assert all(d.ending_life is None for d in game.deck_stats)
        assert game.resolved_winner_seat is None


# ---------------------------------------------------------------------------
# SIM-01: unsupported-card lines are on stderr
# ---------------------------------------------------------------------------

def _split_capture():
    """The combined capture split the way Forge writes it: the
    unsupported-card lines (and the confirmAction warning) on stderr."""
    err = [l for l in UNSUPPORTED.splitlines()
           if "An unsupported card was requested" in l or "is used by" in l]
    out = [l for l in UNSUPPORTED.splitlines() if l not in err]
    return "\n".join(out) + "\n", "\n".join(err) + "\n"


def test_runner_reads_unsupported_cards_from_stderr(tmp_path, monkeypatch):
    out, err = _split_capture()
    assert "unsupported" not in out and "unsupported" in err
    out_with_game = out + STOCK
    assert log_parser.parse(out_with_game).unsupported_cards == []   # the bug
    for streamed in (False, True):
        runner, _seen = _real_runner(tmp_path, monkeypatch, out_with_game, err)
        result = runner.run(["a.dck", "b.dck", "c.dck", "d.dck"], num_games=1,
                            keep_partial_output=streamed)
        parsed = log_parser.parse(result.stdout)
        assert len(parsed.unsupported_cards) == 6          # each card twice
        assert any("Virtue of Courage" in c for c in parsed.unsupported_cards)
        # The per-game split is untouched: still one game, same winner.
        assert parsed.games_completed == 1
        assert game_analyzer.analyze(result.stdout).games[0].winner_seat == 1
        assert result.error is None


def test_stderr_without_those_lines_leaves_stdout_byte_identical():
    assert fr.merge_forge_stderr(STOCK, "some JVM warning\n") == STOCK
    assert fr.merge_forge_stderr(STOCK, "") == STOCK


def test_ab_run_with_a_refused_card_of_deck_b_is_not_comparable(
        tmp_path, monkeypatch, capsys):
    out, err = _split_capture()
    a, b = _decks(tmp_path / "decks", MIKU[:1], "[Main]\n1 Forest\n") + _decks(
        tmp_path / "decks", MIKU[1:2],
        "[Main]\n1 Virtue of Courage // Embereth Blaze|PWOE|157\n")
    _decks(tmp_path / "decks", MIKU[2:])
    runner, _seen = _real_runner(tmp_path, monkeypatch, out + STOCK, err)
    res = fb.run_ab_simulation(a, b, games=4, runner=runner, fillers=MIKU[2:])
    assert res.status == "failed" and "not comparable" in res.error
    assert res.games == 1                                  # stopped at once
    assert res.unsupported_cards[0]["compared"] is True
    assert "WARNING: Forge refused" in capsys.readouterr().out
    from commander_builder._proposer_sim import _verdict_from_ab
    assert _verdict_from_ab(res) == "pending"              # no verdict


def test_gauntlet_run_with_a_refused_card_of_the_test_deck_fails(
        tmp_path, monkeypatch):
    out, err = _split_capture()
    (test,) = _decks(tmp_path / "decks", STOCK_SEATS[:1],
                     "[Main]\n1 Stump Stomp // Burnwillow Clearing|MH3|259\n")
    _decks(tmp_path / "decks", STOCK_SEATS[1:])
    runner, _seen = _real_runner(tmp_path, monkeypatch, out + STOCK, err)
    res = fb.run_gauntlet_simulation(test, STOCK_SEATS[1:], games=2, runner=runner)
    assert res.status == "failed" and "not comparable" in res.error
    assert res.unsupported_cards[0]["card"].startswith("Stump Stomp")


def test_curator_preflight_rejects_the_candidate_that_lists_the_card(
        tmp_path, monkeypatch):
    import commander_builder.pool_curator as pc
    out, err = _split_capture()
    deck_dir = tmp_path / "decks"
    _decks(deck_dir, ["Cand [B3].dck"],
           "[Main]\n1 Bridgeworks Battle // Tanglespan Bridgeworks|MH3|249\n")
    _decks(deck_dir, ["F1 [B3].dck", "F2 [B3].dck", "F3 [B3].dck"])
    monkeypatch.setattr(pc, "DECK_DIR", deck_dir)
    runner, _seen = _real_runner(tmp_path, monkeypatch, out + STOCK, err)
    pre = pc.preflight_candidate(
        runner, "Cand [B3].dck", ["F1 [B3].dck", "F2 [B3].dck", "F3 [B3].dck"])
    # Its own card, plus the two cards no deck of the pod lists (pod-wide,
    # as before); each card once although Forge prints it twice.
    assert pre.unsupported == 3
    assert pc._preflight_failure_reason(pre) == "unsupported_cards=3"
    # A filler of that pod is charged only the two pod-wide cards... and a
    # clean stderr charges nobody.
    runner, _seen = _real_runner(tmp_path, monkeypatch, out + STOCK, "")
    clean = pc.preflight_candidate(
        runner, "F1 [B3].dck", ["F2 [B3].dck", "F3 [B3].dck", "Cand [B3].dck"])
    assert clean.unsupported == 0 and pc._preflight_failure_reason(clean) is None


def test_killed_segment_keeps_its_unsupported_lines():
    from commander_builder.compare_versions import _merge_pod_segments
    _out, err = _split_capture()
    head = fr.merge_forge_stderr("Simulation mode\n", err)
    killed = SimResult(cmd=["x"], returncode=None, duration_sec=1.0, stdout=head,
                       stderr=err, timed_out=True, error="Timed out after 1s")
    merged, _salvaged = _merge_pod_segments([killed, _ok(STOCK)])
    parsed = log_parser.parse(merged.stdout)
    assert parsed.games_completed == 1 and len(parsed.unsupported_cards) == 6


# ---------------------------------------------------------------------------
# SIM-02: a deck file name starting with "-"
# ---------------------------------------------------------------------------

def test_dash_deck_name_stays_in_the_deck_list(tmp_path, monkeypatch):
    runner, seen = _real_runner(tmp_path, monkeypatch, STOCK)
    pod = ["[USER] Anything [B3].dck", "$20 Ovika [B3].dck",
           "-Marchesa d'Amati, First of her Name [B3].dck", "100 Dollar [B3].dck"]
    runner.run(pod, num_games=3)
    params = _forge_params(seen["cmd"])
    assert len(params["d"]) == 4                 # it was 2: two seats lost
    assert params["d"][2] == "./" + pod[2]
    assert set(params) == {"f", "n", "d", "c"}   # no deck read as a flag
    assert not [a for a in seen["cmd"][seen["cmd"].index("-d") + 1:
                                       seen["cmd"].index("-c")]
                if a.startswith("-")]


def test_safe_filename_never_starts_with_a_dash():
    from commander_builder.moxfield_import import safe_filename
    assert safe_filename("\U0001F451-Marchesa d'Amati") == "Marchesa d'Amati"
    assert safe_filename("- - Foo") == "Foo"
    assert safe_filename("Foo - Bar") == "Foo - Bar"
    assert safe_filename("---") == "deck"


def test_verify_forge_passes_a_dash_name_safely():
    assert fr.forge_deck_arg("-x [B3].dck") == "./-x [B3].dck"
    assert fr.forge_deck_arg("x [B3].dck") == "x [B3].dck"


# ---------------------------------------------------------------------------
# (a): decks outside Forge's own folder
# ---------------------------------------------------------------------------

def test_default_layout_command_line_is_unchanged(tmp_path, monkeypatch):
    runner, seen = _real_runner(tmp_path, monkeypatch, STOCK)
    own = fr.own_deck_dir(runner.forge_dir)
    pod = ["a.dck", "b.dck", "c.dck", "d.dck"]
    runner.run(pod, num_games=1)
    plain = list(seen["cmd"])
    runner.run(pod, num_games=1, deck_dir=own)
    assert seen["cmd"] == plain and "-D" not in plain
    assert fr.deck_dir_kwargs(runner, own) == {}
    assert fr.deck_dir_kwargs(object(), tmp_path) == {}      # a test double


def test_decks_in_another_folder_are_passed_with_D(tmp_path, monkeypatch):
    runner, seen = _real_runner(tmp_path, monkeypatch, STOCK)
    docs = tmp_path / "Documents" / "CommanderBuilder" / "decks"
    pod = ["a.dck", "b.dck", "c.dck", "d.dck"]
    _decks(docs, pod)
    assert fr.deck_dir_kwargs(runner, docs) == {"deck_dir": docs}
    runner.run(pod, num_games=1, deck_dir=docs)
    params = _forge_params(seen["cmd"])
    assert params["D"] == [str(docs.resolve())]
    assert params["d"] == pod


def test_pair_and_fillers_in_different_folders(tmp_path, monkeypatch):
    """The web app stages the compared pair in its own deck folder; the
    fillers come from the pool under Forge's folder. Forge takes one
    folder and appends each deck argument to it."""
    runner, seen = _real_runner(tmp_path, monkeypatch, STOCK)
    docs = tmp_path / "Documents" / "decks"
    pool = tmp_path / "vendor" / "commander"
    _decks(docs, ["old.dck", "new.dck"])
    _decks(pool, ["f1.dck", "-f2.dck"])
    pod = ["old.dck", "new.dck", "f1.dck", "-f2.dck"]
    runner.run(pod, num_games=1, deck_dir=[docs, pool])
    params = _forge_params(seen["cmd"])
    (base,) = params["D"]
    assert len(params["d"]) == 4
    for name, arg in zip(pod, params["d"]):
        assert (Path(base) / arg).resolve().is_file(), (name, arg)
        assert (Path(base) / arg).name == name


def test_ab_and_gauntlet_point_forge_at_the_decks_folder(tmp_path, monkeypatch):
    runner, seen = _real_runner(tmp_path, monkeypatch, STOCK)
    decks = tmp_path / "elsewhere"
    a, b = _decks(decks, MIKU[:2])
    _decks(decks, MIKU[2:] + STOCK_SEATS[1:])
    fb.run_ab_simulation(a, b, games=1, runner=runner, fillers=MIKU[2:])
    assert _forge_params(seen["cmd"])["D"] == [str(decks.resolve())]
    fb.run_gauntlet_simulation(a, STOCK_SEATS[1:], games=1, runner=runner)
    assert _forge_params(seen["cmd"])["D"] == [str(decks.resolve())]


def test_compare_passes_both_folders(tmp_path, monkeypatch):
    from commander_builder import compare_versions as cv
    runner, seen = _real_runner(tmp_path, monkeypatch, STOCK)
    stage = tmp_path / "stage"
    pool = tmp_path / "pool"
    _decks(stage, MIKU[:2])
    _decks(pool, MIKU[2:])
    monkeypatch.setattr(cv, "DECK_DIR", pool)
    monkeypatch.setattr(cv, "_pick_filler_pairs",
                        lambda bracket, exclude, num_pairs: [MIKU[2:]])
    cv.compare(old_deck=MIKU[0], new_deck=MIKU[1], bracket=3, games_per_pod=1,
               filler_pairs=1, runner=runner, out_dir=tmp_path / "_compare",
               deck_dir=stage, parallel=False, suppress_seat_note=True)
    params = _forge_params(seen["cmd"])
    (base,) = params["D"]
    assert [(Path(base) / arg).resolve() for arg in params["d"]] == [
        (stage / MIKU[0]).resolve(), (stage / MIKU[1]).resolve(),
        (pool / MIKU[2]).resolve(), (pool / MIKU[3]).resolve()]


# ---------------------------------------------------------------------------
# SIM-05: a Forge call that plays no game
# ---------------------------------------------------------------------------

def test_runner_sets_an_error_when_forge_played_nothing(tmp_path, monkeypatch):
    runner, _seen = _real_runner(tmp_path, monkeypatch, NO_DECK)
    result = runner.run(["typo.dck", "b.dck", "c.dck", "d.dck"], num_games=3)
    assert result.returncode == 0
    assert "Forge played no game" in result.error
    assert "Could not load deck - typo.dck" in result.error
    # A real game, and a true draw, are not errors.
    runner, _seen = _real_runner(tmp_path, monkeypatch, STOCK)
    assert runner.run(["a.dck"] * 4, num_games=1).error is None
    runner, _seen = _real_runner(tmp_path, monkeypatch, DRAW_LINE + "\n")
    assert runner.run(["a.dck"] * 4, num_games=1).error is None


def test_no_game_is_a_failure_in_every_harness(tmp_path, monkeypatch, capsys):
    """Through a runner that does NOT set the error itself (a stand-in, or
    an older runner): each consumer must still not report success."""
    a, b = _decks(tmp_path / "d", ["a [B3].dck", "b [B3].dck"])
    _decks(tmp_path / "d", ["f [B3].dck", "g [B3].dck", "h [B3].dck", "typo [B3].dck"])
    ab = fb.run_ab_simulation(a, b, games=6, runner=_SeqRunner([_ok(NO_DECK)]),
                              fillers=["typo [B3].dck", "f [B3].dck"])
    assert ab.status == "failed" and "Could not load deck" in ab.error
    assert (ab.wins_a, ab.wins_b) == (0, 0)
    g = fb.run_gauntlet_simulation(
        a, ["typo [B3].dck", "f [B3].dck", "g [B3].dck"], games=6,
        runner=_SeqRunner([_ok(NO_DECK)]))
    assert g.status == "failed" and g.draws == 0

    from commander_builder import compare_versions as cv
    from commander_builder import run_match as rm
    monkeypatch.setattr(cv, "DECK_DIR", tmp_path / "d")
    monkeypatch.setattr(cv, "_pick_filler_pairs",
                        lambda bracket, exclude, num_pairs: [["typo [B3].dck", "f [B3].dck"]])
    report = cv.compare(old_deck="a [B3].dck", new_deck="b [B3].dck", bracket=3,
                        games_per_pod=3, filler_pairs=1,
                        runner=_SeqRunner([_ok(NO_DECK)]),
                        out_dir=tmp_path / "_c", parallel=False,
                        suppress_seat_note=True)
    assert report.failed_pods == 1 and report.total_games == 0
    assert "Could not load deck" in report.pod_failures[0]["reason"]

    monkeypatch.setattr(rm, "DECK_DIR", tmp_path / "d")
    monkeypatch.setattr(rm, "_load_pool",
                        lambda bracket: ["typo [B3].dck", "f [B3].dck", "g [B3].dck"])
    match = rm.run_matchup("a [B3].dck", 3, games_per_pod=3, num_pods=1,
                           runner=_SeqRunner([_ok(NO_DECK)]),
                           out_dir=tmp_path / "_m")
    assert match.failed_pods == 1 and match.games_played == 0


# ---------------------------------------------------------------------------
# SIM-03: results are attributed by seat, not by Name=
# ---------------------------------------------------------------------------

def _named(stdout, mapping):
    """The capture with Forge's player names replaced (what Forge prints
    for decks carrying those Name= lines)."""
    for old, new in mapping.items():
        stdout = stdout.replace(old, new)
    return stdout


def test_run_match_counts_a_user_deck_whose_name_is_not_its_file_name(
        tmp_path, monkeypatch):
    """128 of the owner's 506 decks have a Name= that does not match the
    file name, e.g. "[USER] Choco POP [B3].dck" with Name=Choco, Seeker of
    Paradise. Such a deck winning every game was reported 0 wins, all
    losses, and listed as its own opponent."""
    from commander_builder import run_match as rm
    deck_dir = tmp_path / "decks"
    user = "[USER] Choco POP [B3].dck"
    opps = ["A_ One [B3].dck", "Bee [B3].dck", "Cee [B3].dck"]
    _decks(deck_dir, [user, *opps])
    monkeypatch.setattr(rm, "DECK_DIR", deck_dir)
    monkeypatch.setattr(rm, "_load_pool", lambda bracket: list(opps))
    stdout = _named(STOCK, {
        "[USER] Miku Current [B3]": "Choco, Seeker of Paradise",
        "Filler Muxus 1 [B3]": "A: One",
        "Filler Ezuri 1 [B3]": "Bee [B3]", "Filler Muxus 2 [B3]": "Cee [B3]"})
    assert "Ai(1)-Choco, Seeker of Paradise has won!" in stdout
    report = rm.run_matchup(user, 3, games_per_pod=1, num_pods=1,
                            runner=_SeqRunner([_ok(stdout)]),
                            out_dir=tmp_path / "_m")
    assert (report.user_wins, report.user_losses, report.games_played) == (1, 0, 1)
    assert report.per_opponent_record == {
        "A_ One": {"games": 1, "wins_vs_user": 0},
        "Bee": {"games": 1, "wins_vs_user": 0},
        "Cee": {"games": 1, "wins_vs_user": 0}}
    assert report.avg_turns_when_won > 0


def test_curator_scores_a_candidate_whose_name_was_sanitised(tmp_path):
    """"A: One" became "A_ One [B3].dck" on import; Forge prints the
    Name=. Matched by name the candidate's games and wins were dropped."""
    import commander_builder.pool_curator as pc
    pod = ["A_ One [B3].dck", "Bee [B3].dck", "Cee [B3].dck", "Dee [B3].dck"]
    stdout = _named(STOCK, {
        "[USER] Miku Current [B3]": "A: One", "Filler Muxus 1 [B3]": "Bee",
        "Filler Ezuri 1 [B3]": "Cee", "Filler Muxus 2 [B3]": "Dee"})
    assert pc._filename_for_match("A: One", pod) is None        # the old way
    scores = {f: pc.CandidateScore(filename=f) for f in pod}
    pc._score_qualifier_pod(log_parser.parse(stdout), pod, pod, scores)
    assert (scores[pod[0]].wins, scores[pod[0]].games_played) == (1, 1)
    assert all(scores[f].games_played == 1 for f in pod[1:])


def test_match_summary_keeps_two_seats_with_one_name_apart():
    stdout = _named(STOCK, {"Filler Muxus 1 [B3]": "[USER] Miku Current [B3]"})
    summary = game_analyzer.analyze(stdout).per_deck_summary()
    assert summary["Miku Current (seat 1)"]["wins"] == 1
    assert summary["Miku Current (seat 2)"]["wins"] == 0


# ---------------------------------------------------------------------------
# SIM-14 / SIM-10: the curator
# ---------------------------------------------------------------------------

def _curator_world(tmp_path, monkeypatch, names, bodies=None):
    import commander_builder.pool_curator as pc
    deck_dir = tmp_path / "decks"
    for n in names:
        _decks(deck_dir, [n], (bodies or {}).get(n, "[Main]\n1 Forest\n"))
    monkeypatch.setattr(pc, "DECK_DIR", deck_dir)
    monkeypatch.setattr(pc, "_read_color_identity", lambda path: "")
    return pc


class _PodRunner:
    """Plays the real stock game with the pod's own names in its seats;
    ``crash_multi`` makes every multi-game (qualifier) call exit 1 after
    printing a game."""

    def __init__(self, crash_multi=False):
        self.crash_multi = crash_multi
        self.pods = []

    def run(self, pod, num_games, **kwargs):
        self.pods.append(list(pod))
        stdout = STOCK
        for old, new in zip(STOCK_SEATS, pod):
            stdout = stdout.replace(Path(old).stem, Path(new).stem)
        rc = 1 if (self.crash_multi and num_games > 1) else 0
        return SimResult(cmd=["x"], returncode=rc, duration_sec=1.0, stdout=stdout,
                         stderr="", timed_out=False, error=None)


def test_curator_does_not_count_a_crashed_qualifier_pod(tmp_path, monkeypatch, capsys):
    names = [f"D{i} [B3].dck" for i in range(4)]
    pc = _curator_world(tmp_path, monkeypatch, names)
    pool = pc.curate_bracket(3, names, games_per_pod=2, pods_per_deck=1,
                             classifier=lambda p: "midrange",
                             runner=_PodRunner(crash_multi=True),
                             pool_dir=tmp_path / "_pools")
    # Forge printed a Match Result with a win before it exited 1; nothing
    # of that pod may be counted.
    assert all(s.games_played == 0 and s.wins == 0 for s in pool.scores)
    analysis = json.loads((tmp_path / "_pools" / "B3_analysis.json").read_text("utf-8"))
    assert all(p["pod_failed"] and "code 1" in p["failure_reason"]
               for p in analysis["pods"])
    assert "FAILED and adds nothing" in capsys.readouterr().out


def test_curator_rejects_a_name_forge_drops_before_any_game(
        tmp_path, monkeypatch, capsys):
    from commander_builder import forge_names as fn
    from commander_builder.oracle_file import lookup_from_files
    monkeypatch.setattr(fn, "cache_lookup", lookup_from_files(
        [FIX / "oracle_forge_names_2026-12-28.json"]))
    names = [f"D{i} [B3].dck" for i in range(5)]
    bad = names[0]
    pc = _curator_world(tmp_path, monkeypatch, names, {
        bad: "[Main]\n1 Valakut Awakening // Valakut Stoneforge|ZNR|174\n"})
    runner = _PodRunner()
    pool = pc.curate_bracket(3, names, games_per_pod=2, pods_per_deck=1,
                             classifier=lambda p: "midrange", runner=runner,
                             pool_dir=tmp_path / "_pools")
    rejected = {s.filename: s.rejected_reason for s in pool.rejected}
    assert rejected[bad].startswith("forge_drops_names: Valakut Awakening // Valakut Stoneforge")
    assert "commander-repair-forge-names" in rejected[bad]
    # No game was spent on it, as candidate or as a pod-mate.
    assert not [pod for pod in runner.pods if bad in pod]
    assert bad not in pool.pool_a + pool.pool_b
    assert "REJECTED before any game" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# SIM-11 / SIM-12 / SIM-07 (hook): A/B and gauntlet
# ---------------------------------------------------------------------------

def test_kill_timeout_follows_the_configured_forge_clock(tmp_path, monkeypatch):
    a, b = _decks(tmp_path, MIKU[:2])
    monkeypatch.setenv(fr.FORGE_CLOCK_ENV, "600")
    runner = _SeqRunner([_ok(STOCK)])
    fb.run_ab_simulation(a, b, games=1, runner=runner, fillers=MIKU[2:])
    assert runner.calls[0][2]["timeout_sec"] >= 660
    runner = _SeqRunner([_ok(STOCK)])
    fb.run_gauntlet_simulation(a, STOCK_SEATS[1:], games=1, runner=runner)
    assert runner.calls[0][2]["timeout_sec"] >= 660
    monkeypatch.delenv(fr.FORGE_CLOCK_ENV)
    runner = _SeqRunner([_ok(STOCK)])
    fb.run_ab_simulation(a, b, games=1, runner=runner, fillers=MIKU[2:])
    assert runner.calls[0][2]["timeout_sec"] == 360
    # A malformed clock is a failed result, never an exception.
    monkeypatch.setenv(fr.FORGE_CLOCK_ENV, "soon")
    res = fb.run_ab_simulation(a, b, games=1, runner=_SeqRunner([_ok(STOCK)]),
                               fillers=MIKU[2:])
    assert res.status == "failed" and fr.FORGE_CLOCK_ENV in res.error


def test_runner_less_run_outside_vendor_locks_its_folder(tmp_path, monkeypatch):
    """A jar override outside vendor/forge*: the games run in the jar's
    folder, which another run may hold."""
    jar_dir = tmp_path / "patched"
    jar_dir.mkdir()
    located = fr.ForgeRunner(Path("java"), jar_dir / "forge.jar", jar_dir)
    monkeypatch.setattr(fr.ForgeRunner, "locate", classmethod(lambda cls: located))
    monkeypatch.setattr(fr, "VENDOR_FORGE", tmp_path / "vendor" / "forge")
    monkeypatch.setattr(fr, "_run_streaming",
                        lambda cmd, timeout, cwd, **kw: (STOCK, "", 0, False, None))
    a, b = _decks(tmp_path / "decks", MIKU[:2])
    held = fb._try_acquire_profile(jar_dir)
    try:
        res = fb.run_ab_simulation(a, b, games=2, fillers=MIKU[2:])
        assert res.status == "failed" and "all locked" in res.error
        g = fb.run_gauntlet_simulation(a, STOCK_SEATS[1:], games=2)
        assert g.status == "failed" and "all locked" in g.error
    finally:
        held.release()
    res = fb.run_ab_simulation(a, b, games=2, fillers=MIKU[2:])
    assert res.status == "done" and res.games == 2
    assert not (jar_dir / fb._PROFILE_LOCK_NAME).exists()    # released


def test_should_stop_ends_a_batch_between_games(tmp_path):
    a, b = _decks(tmp_path, MIKU[:2])
    runner = _SeqRunner([_ok(STOCK)])
    res = fb.run_ab_simulation(a, b, games=40, runner=runner, fillers=MIKU[2:],
                               should_stop=lambda: len(runner.calls) >= 2)
    assert res.status == "done" and res.games == 2 and res.games_requested == 40
    assert res.stopped_by_request is True
    runner = _SeqRunner([_ok(STOCK)])
    g = fb.run_gauntlet_simulation(a, STOCK_SEATS[1:], games=40, runner=runner,
                                   should_stop=lambda: len(runner.calls) >= 3)
    assert g.games == 3 and g.stopped_by_request is True


# ---------------------------------------------------------------------------
# Profile locks: a lock whose process is gone is stale at once
# ---------------------------------------------------------------------------

def _write_lock(profile: Path, *, pid=None, host=None, acquired=None, raw=None):
    profile.mkdir(parents=True, exist_ok=True)
    import socket
    text = raw if raw is not None else (
        f"pid={pid}\nhost={host or socket.gethostname()}\nlock_id=abc\n"
        f"acquired_at=x\nacquired_epoch={acquired if acquired is not None else time.time():.0f}\n")
    path = profile / fb._PROFILE_LOCK_NAME
    path.write_text(text, encoding="utf-8")
    return path


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_lock_of_a_process_that_has_ended_is_taken_over(tmp_path):
    profile = tmp_path / "forge"
    _write_lock(profile, pid=_dead_pid())
    assert fb.is_profile_locked(profile) is False
    lock = fb._try_acquire_profile(profile)
    assert lock is not None and lock.reclaimed_stale
    lock.release()


def test_lock_rules_that_keep_a_fresh_lock_live(tmp_path):
    # This process (another thread holds it).
    assert fb.is_profile_locked(_write_lock(tmp_path / "a", pid=os.getpid()).parent)
    # Another host: its processes cannot be seen from here.
    assert fb.is_profile_locked(
        _write_lock(tmp_path / "b", pid=_dead_pid(), host="another-pc").parent)
    # No pid in the file (an older version, a half-written file).
    assert fb.is_profile_locked(_write_lock(tmp_path / "c", raw="").parent)
    assert fb.is_profile_locked(
        _write_lock(tmp_path / "d", raw="acquired_at=2026-08-16\n").parent)
    assert fb._try_acquire_profile(tmp_path / "c") is None


def test_pid_reused_by_a_younger_process_does_not_keep_the_lock(tmp_path):
    """The recorded pid is alive, but that process started long after the
    lock was taken: it is another program with the same number."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        if fb._process_start_time(child.pid)[1] is None:
            pytest.skip("this platform gives no process start time; a live "
                        "pid then keeps its lock, which is the safe reading")
        old = _write_lock(tmp_path / "old", pid=child.pid, acquired=time.time() - 3600)
        assert fb.is_profile_locked(old.parent) is False
        # Taken after the process started: that process is the owner.
        time.sleep(0.1)
        live = _write_lock(tmp_path / "live", pid=child.pid, acquired=time.time() + 5)
        assert fb.is_profile_locked(live.parent) is True
    finally:
        child.kill()
        child.wait()


# ---------------------------------------------------------------------------
# (b): the AI switch is checked against the known fix names
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["engine", "all", "engines,comander", "plans"])
def test_unknown_ai_fix_name_fails_loudly(monkeypatch, value):
    monkeypatch.setenv(fr.FORGE_AI_ENV, value)
    with pytest.raises(ValueError, match="unknown AI fix name"):
        fr.ai_fixes_flag()


@pytest.mark.parametrize("value, flag", [
    ("1", "-Dcb.ai=1"), ("engines", "-Dcb.ai=engines"),
    ("paylife, plan ,combo", "-Dcb.ai=paylife,plan,combo"), ("0", None)])
def test_known_ai_switch_values(monkeypatch, value, flag):
    monkeypatch.setenv(fr.FORGE_AI_ENV, value)
    assert fr.ai_fixes_flag() == flag


def test_known_fix_names_are_the_ones_the_patches_use():
    """Authoritative list: every CbAi.fix("<name>", ...) call of the patch
    series (CbAi.FIXES itself is just the split of the property value)."""
    import re
    names = set()
    for patch in (Path(__file__).parents[1] / "forge-patches").glob("*.patch"):
        names |= set(re.findall(r'fix\("([a-z0-9]+)"', patch.read_text("utf-8")))
    assert names == set(fr.AI_FIX_NAMES)


# ---------------------------------------------------------------------------
# (c): the pilot stamp says what ran
# ---------------------------------------------------------------------------

def _jar(path: Path, patched: bool) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("forge/view/Main.class", b"x")
        if patched:
            zf.writestr(ks.PATCH_MARKER_CLASS, b"x")
    return path


def test_jar_is_patched_reads_the_jar(tmp_path):
    assert ks.jar_is_patched(_jar(tmp_path / "p.jar", True)) is True
    assert ks.jar_is_patched(_jar(tmp_path / "s.jar", False)) is False
    assert ks.jar_is_patched(tmp_path / "missing.jar") is None


def test_stock_jar_with_the_ai_variable_is_stamped_stock():
    env = {"COMMANDER_BUILDER_FORGE_AI": "1", "COMMANDER_BUILDER_FORGE_JAR": "x.jar"}
    assert ks.current_sim_pilot(env, jar_patched=False) == "stock"
    assert ks.current_sim_pilot(env, jar_patched=True) == "patched+ai"
    assert ks.current_sim_pilot({}, jar_patched=True) == "patched"


def test_fix_order_gives_one_stamp_and_old_stamps_still_read():
    a = ks.current_sim_pilot({"COMMANDER_BUILDER_FORGE_AI": "engines,commander"},
                             jar_patched=True)
    b = ks.current_sim_pilot({"COMMANDER_BUILDER_FORGE_AI": "commander, engines"},
                             jar_patched=True)
    assert a == b == "patched+ai(commander,engines)"
    old = "patched+ai(engines,commander; only=[USER])"
    assert ks.canonical_sim_pilot(old) == "patched+ai(commander,engines; only=[USER])"
    for same in (None, "stock", "patched", "patched+ai", "patched+ai(only=[USER])"):
        assert ks.canonical_sim_pilot(same) == same
    rows = [{"bracket": 3, "sim_pilot": old},
            {"bracket": 3, "sim_pilot": "patched+ai(commander,engines; only=[USER])"}]
    assert ks.summarize(rows)["by_sim_pilot"] == {
        "patched+ai(commander,engines; only=[USER])": 2}
    assert ks.summarize(rows)["mixes_sim_pilots"] is False


def test_only_filter_that_matched_no_seat_is_not_claimed(tmp_path, monkeypatch):
    jar = _jar(tmp_path / "forge.jar", True)
    monkeypatch.setenv(fr.FORGE_AI_ENV, "1")
    monkeypatch.setenv(fr.FORGE_AI_ONLY_ENV, "[USER]")
    runner, _seen = _real_runner(tmp_path, monkeypatch, STOCK, jar=jar)
    decks = tmp_path / "decks"
    # File name carries [USER]; the Name= Forge uses for the player does not.
    _decks(decks, ["a.dck", "b.dck", "c.dck", "d.dck"])
    (decks / "[USER] Mine [B3].dck").write_text(
        "[metadata]\nName=Mine\n[Main]\n1 Forest\n", encoding="utf-8")
    runner.run(["[USER] Mine [B3].dck", "b.dck", "c.dck", "d.dck"], num_games=1,
               deck_dir=decks)
    assert ks.current_sim_pilot() == "patched"
    (decks / "[USER] Mine [B3].dck").write_text(
        "[metadata]\nName=[USER] Mine [B3]\n[Main]\n1 Forest\n", encoding="utf-8")
    runner.run(["[USER] Mine [B3].dck", "b.dck", "c.dck", "d.dck"], num_games=1,
               deck_dir=decks)
    assert ks.current_sim_pilot() == "patched+ai(only=[USER])"


def test_live_stamp_follows_the_jar_that_was_launched(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(fr.FORGE_AI_ENV, "1")
    monkeypatch.delenv(fr.FORGE_AI_ONLY_ENV, raising=False)
    runner, _seen = _real_runner(tmp_path, monkeypatch, STOCK,
                                 jar=_jar(tmp_path / "stock.jar", False))
    runner.run(["a.dck", "b.dck", "c.dck", "d.dck"], num_games=1)
    assert ks.current_sim_pilot() == "stock"
    assert "stock Forge jar" in capsys.readouterr().err       # said once
    ks.reset_forge_launches()
    runner, _seen = _real_runner(tmp_path, monkeypatch, STOCK,
                                 jar=_jar(tmp_path / "patched.jar", True))
    runner.run(["a.dck", "b.dck", "c.dck", "d.dck"], num_games=1)
    assert ks.current_sim_pilot() == "patched+ai"


# ---------------------------------------------------------------------------
# (d) / SIM-17: doctor, forge_version and verify_forge use the runner's jar
# ---------------------------------------------------------------------------

def test_verify_picks_the_jar_the_runner_uses(tmp_path):
    from commander_builder import verify_forge as vf
    for name in ("forge-gui-desktop-2.0.12-jar-with-dependencies.jar",
                 "forge-gui-desktop-2.0.16-jar-with-dependencies.jar",
                 "forge-gui-desktop-2.0.16.jar",
                 "forge-gui-desktop-2.0.9-jar-with-dependencies.jar"):
        (tmp_path / name).write_bytes(b"")
    assert vf.find_forge_jar(tmp_path).name == \
        "forge-gui-desktop-2.0.16-jar-with-dependencies.jar"


def test_verify_counts_a_sim_that_did_not_run_as_failed():
    from commander_builder import verify_forge as vf
    assert vf.sim_failed({"error": "Timed out after 600s", "returncode": None})
    assert vf.sim_failed({"error": None, "returncode": 1})
    assert vf.sim_failed({"error": None, "returncode": 0, "played_a_game": False})
    assert not vf.sim_failed({"error": None, "returncode": 0, "played_a_game": True})
    assert not vf.sim_failed({"skipped": True, "reason": "no decks"})
    assert not vf.sim_failed(None)


def test_verify_main_returns_non_zero_when_a_sim_fails(tmp_path, monkeypatch, capsys):
    from commander_builder import verify_forge as vf
    install = tmp_path / "forge"
    jar = install / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar"
    decks = install / "userdata" / "decks"
    _decks(decks / "commander", ["a.dck", "b.dck", "c.dck", "d.dck"])
    jar.write_bytes(b"")
    monkeypatch.setenv(vf.FORGE_JAR_ENV, str(jar))
    monkeypatch.setattr(vf, "find_java", lambda: ("java", "openjdk 17"))
    monkeypatch.setattr(vf, "OUTPUT_DIR", tmp_path / "out", raising=False)
    calls = []

    def _run_sim(**kw):
        calls.append(kw)
        out = tmp_path / f"{kw['label']}.txt"
        out.write_text(NO_DECK, encoding="utf-8")
        return {"label": kw["label"], "returncode": 0, "error": None,
                "played_a_game": False, "duration_sec": 1.0,
                "stdout_path": str(out), "stderr_path": str(out)}

    monkeypatch.setattr(vf, "run_sim", _run_sim)
    code = vf.main()
    assert calls and all(kw["jar"] == jar for kw in calls)     # the override
    assert code == 1
    assert "FAILED: the commander sim did not run cleanly" in capsys.readouterr().out


def test_forge_version_reports_the_override_jar(tmp_path, monkeypatch):
    from commander_builder.forge_version import detect_forge_version
    vendor = tmp_path / "vendor" / "forge"
    vendor.mkdir(parents=True)
    (vendor / "forge-gui-desktop-2.0.12-jar-with-dependencies.jar").write_bytes(b"")
    monkeypatch.setattr(fr, "VENDOR_FORGE", vendor)
    monkeypatch.delenv(fr.FORGE_JAR_ENV, raising=False)
    assert detect_forge_version().version == "2.0.12"
    patched = tmp_path / "patched" / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar"
    patched.parent.mkdir()
    patched.write_bytes(b"")
    monkeypatch.setenv(fr.FORGE_JAR_ENV, str(patched))
    info = detect_forge_version()
    assert info.version == "2.0.16" and info.jar_path == patched.resolve()
    # An explicit folder is still read as given.
    assert detect_forge_version(vendor).version == "2.0.12"
    monkeypatch.setenv(fr.FORGE_JAR_ENV, str(tmp_path / "nope.jar"))
    assert detect_forge_version().jar_path is None


def test_doctor_names_the_jar_the_sims_use(tmp_path, monkeypatch):
    from commander_builder import doctor
    vendor = tmp_path / "vendor" / "forge"
    vendor.mkdir(parents=True)
    _jar(vendor / "forge-gui-desktop-2.0.12-jar-with-dependencies.jar", False)
    _jar(vendor / "forge-gui-desktop-2.0.16-jar-with-dependencies.jar", True)
    monkeypatch.setattr(doctor, "VENDOR_FORGE", vendor)
    monkeypatch.delenv(fr.FORGE_JAR_ENV, raising=False)
    result = doctor._check_forge()
    assert result.status == doctor.GREEN
    assert "2.0.16" in result.message and "patched build" in result.message
    other = _jar(tmp_path / "forge-gui-desktop-2.0.14-jar-with-dependencies.jar", False)
    monkeypatch.setenv(fr.FORGE_JAR_ENV, str(other))
    result = doctor._check_forge()
    assert "2.0.14" in result.message and "stock build" in result.message
    monkeypatch.setenv(fr.FORGE_JAR_ENV, str(tmp_path / "gone.jar"))
    assert doctor._check_forge().status == doctor.RED


# ---------------------------------------------------------------------------
# SIM-13: two-faced card scripts
# ---------------------------------------------------------------------------

def test_two_faced_script_keeps_the_front_oracle_text():
    """The real Bala Ged Recovery script from Forge's cardsfolder.zip
    (2.0.12 install, copied 2026-12-30)."""
    from commander_builder.forge_script_parser import parse_card_script_file
    card = parse_card_script_file(
        FIX / "forge_scripts" / "bala_ged_recovery_bala_ged_sanctuary.txt")
    assert card.name == "Bala Ged Recovery"
    assert card.oracle.startswith("Return target card")
    assert card.alternate_mode == "Modal"
    assert [f.name for f in card.faces] == ["Bala Ged Sanctuary"]
    assert card.faces[0].oracle.startswith("Bala Ged Sanctuary enters tapped")
    assert card.raw_unparsed_lines == [] and card.faces[0].raw_unparsed_lines == []


# ---------------------------------------------------------------------------
# SIM-07 / SIM-15: the soak
# ---------------------------------------------------------------------------

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import soak_pool  # noqa: E402


def test_soak_waits_for_its_workers_before_releasing_the_locks(tmp_path, monkeypatch):
    order = []
    gate = threading.Event()
    soak = object.__new__(soak_pool.Soak)
    soak.lock = threading.Lock()
    soak.stop = threading.Event()
    soak.workers = {}

    def _worker():
        gate.wait(5)                       # a batch still playing its game
        order.append("row written")

    def _run_locked():
        t = threading.Thread(target=_worker, daemon=True)
        soak.workers[tmp_path] = {"thread": t, "retire": False}
        t.start()
        threading.Timer(0.3, gate.set).start()
        # The control loop ends here (the deadline).

    soak._run_locked = _run_locked
    soak._lock_profiles = lambda: ["lock"]
    monkeypatch.setattr(fb, "release_profile_pool",
                        lambda locks: order.append("locks released"))
    soak.run()
    assert order == ["row written", "locks released"]
    assert soak.stop.is_set()


def test_soak_releases_the_locks_after_the_workers_on_an_error(tmp_path, monkeypatch):
    order = []
    soak = object.__new__(soak_pool.Soak)
    soak.lock = threading.Lock()
    soak.stop = threading.Event()
    soak.workers = {}

    def _run_locked():
        t = threading.Thread(target=lambda: (time.sleep(0.2), order.append("row")),
                             daemon=True)
        soak.workers[tmp_path] = {"thread": t, "retire": False}
        t.start()
        raise KeyboardInterrupt

    soak._run_locked = _run_locked
    soak._lock_profiles = lambda: []
    monkeypatch.setattr(fb, "release_profile_pool", lambda locks: order.append("released"))
    with pytest.raises(KeyboardInterrupt):
        soak.run()
    assert order == ["row", "released"]


def test_refused_pair_is_not_a_launch_failure(tmp_path, monkeypatch):
    from commander_builder import forge_names as fn
    from commander_builder.oracle_file import lookup_from_files
    monkeypatch.setattr(fn, "cache_lookup", lookup_from_files(
        [FIX / "oracle_forge_names_2026-12-28.json"]))
    (a,) = _decks(tmp_path, ["a.dck"])
    (b,) = _decks(tmp_path, ["b.dck"],
                  "[Main]\n1 Valakut Awakening // Valakut Stoneforge|ZNR|174\n")
    refused = fb.run_ab_simulation(a, b, games=4, runner=_SeqRunner([_ok(STOCK)]),
                                   fillers=["f1.dck", "f2.dck"])
    assert refused.status == "failed" and soak_pool._never_launched(refused)
    assert soak_pool._forge_drops(b) == ["Valakut Awakening // Valakut Stoneforge"]
    assert soak_pool._forge_drops(a) == []
    breaker = soak_pool.StormBreaker(log=lambda m: None)
    for _ in range(soak_pool.BREAKER_OPEN_AFTER + 2):
        breaker.record(tmp_path, ok=False, duration_sec=(
            None if soak_pool._never_launched(refused) else 0.0))
    assert breaker.is_open is False
    # A launch that really failed at once still opens it.
    launched = fb.ABResult(status="failed", seat_orders=[["a", "b", "c", "d"]])
    assert not soak_pool._never_launched(launched)
    for _ in range(soak_pool.BREAKER_OPEN_AFTER):
        breaker.record(tmp_path, ok=False, duration_sec=0.0)
    assert breaker.is_open is True
