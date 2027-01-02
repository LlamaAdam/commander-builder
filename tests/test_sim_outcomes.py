"""Timeouts and Forge clock draws are their own A/B outcome (2026-12-26).

Game logs here are the repo's real Forge captures (see each fixture's
PROVENANCE header); the timed-out game is the real cut-off game's log
truncated at a Turn line, which is what a killed process leaves behind.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from commander_builder import compare_versions, game_analyzer, log_parser, sim_outcomes
from commander_builder._proposer_sim import _ab_to_iteration_fields, _verdict_from_ab
from commander_builder.forge_batch import (
    ABResult,
    GauntletResult,
    run_ab_simulation,
    run_gauntlet_simulation,
)
from commander_builder.forge_runner import SimResult

FIXTURES = Path(__file__).parent / "fixtures"
# Forge 2.0.16, stopped by its own clock; seats: 1 Miku Current, 2 Miku
# Batch1, 3/4 fillers. Forge names seat 2 the winner and adds it to the
# Match Result even though the game was stopped as a draw.
CUT_OFF = (FIXTURES / "forge_cut_off_game_2026-12-20.txt").read_text(encoding="utf-8")
# Played out: seat 1 (Miku Current) wins.
SEAT1_WINS = (FIXTURES / "forge_stock_game_2026-12-19.txt").read_text(encoding="utf-8")
# Played out: seat 2 (Filler Muxus 1) wins.
SEAT2_WINS = (FIXTURES / "forge_flow_game_2026-12-19.txt").read_text(encoding="utf-8")
# Older log shape: the stop line sits inside game 2, no winner named, and
# the Life lines make seat 1 (39 life) the sole life leader.
_MULTI = (FIXTURES / "replays" / "multi_game.log").read_text(encoding="utf-8").splitlines()
_G1_END = next(i for i, l in enumerate(_MULTI) if l.startswith("Game Result: Game 1"))
_G2_END = next(i for i, l in enumerate(_MULTI) if l.startswith("Game Result: Game 2"))
# Forge logs Life only on a change, so a seat with no Life line is still at
# the starting 40 and would be the leader. Seat 4 has none in that game;
# its real Life line from the same capture (game 3) is added so that seat 1
# (39) stays the sole leader this test is about.
_SEAT4_LIFE = "Life: Life: Ai(4)-Delta Combo [B3] 40 > 37"
assert _SEAT4_LIFE in _MULTI
_GAME2 = _MULTI[_G1_END + 1:_G2_END + 1]
CLOCK_DRAW_SEAT1_LEADS = "\n".join([_GAME2[0], _SEAT4_LIFE, *_GAME2[1:]]) + "\n"


def _killed_mid_game(active_seat: int) -> str:
    """The cut-off game's log up to the last Turn line of ``active_seat``,
    without the stop / result lines: a game killed while that seat acted."""
    lines = [l for l in CUT_OFF.splitlines() if not l.startswith("Stopping slow")]
    last = max(i for i, l in enumerate(lines)
               if l.startswith("Turn:") and f"(Ai({active_seat})-" in l)
    return "\n".join(lines[:last + 1]) + "\n"


def _ok(stdout: str) -> SimResult:
    return SimResult(cmd=["forge"], returncode=0, duration_sec=1.0,
                     stdout=stdout, stderr="", timed_out=False, error=None)


def _timed_out(stdout: str) -> SimResult:
    return SimResult(cmd=["forge"], returncode=None, duration_sec=360.0,
                     stdout=stdout, stderr="", timed_out=True,
                     error="Timed out after 360s")


class _SeqRunner:
    def __init__(self, sims):
        self.sims = list(sims)

    def run(self, deck_filenames, num_games, **kwargs):
        return self.sims.pop(0)


def _ab(tmp_path, sims, games=None):
    a = tmp_path / "[USER] Miku Current [B3].dck"
    b = tmp_path / "[USER] Miku Batch1 [B3].dck"
    for p in (a, b):
        p.write_text("[Main]\n", encoding="utf-8")
    return run_ab_simulation(a, b, games=games or len(sims), runner=_SeqRunner(sims),
                             fillers=["Filler Ezuri 1 [B3].dck", "Filler Ezuri 2 [B3].dck"])


# -- parsers: a clock-stopped game is a draw, whatever Forge names ----------

def test_parser_takes_the_clock_named_win_back_out():
    assert "Ai(2)-[USER] Miku Batch1 [B3]: 1" in CUT_OFF  # Forge's raw tally
    parsed = log_parser.parse(CUT_OFF)
    assert parsed.games_completed == 1
    assert [d.wins for d in parsed.deck_results] == [0, 0, 0, 0]
    assert parsed.clock_draws == 1 and parsed.draws == 1
    assert parsed.clock_draw_named_wins == {2: 1}
    assert parsed.to_dict()["clock_draws"] == 1


def test_parser_leaves_played_games_alone():
    parsed = log_parser.parse(SEAT1_WINS)
    assert [d.wins for d in parsed.deck_results] == [1, 0, 0, 0]
    assert parsed.clock_draws == 0 and parsed.clock_draw_named_wins == {}


def test_parser_counts_only_the_stopped_game_in_a_multi_game_log():
    parsed = log_parser.parse(SEAT1_WINS + CUT_OFF + SEAT2_WINS)
    assert parsed.games_completed == 3 and parsed.clock_draws == 1


def test_analyzer_sees_a_stop_line_printed_before_the_game_log():
    (game,) = game_analyzer.analyze(CUT_OFF).games
    assert game.is_draw is True
    assert game.winner_seat is None and game.winner_name is None
    assert game.clock_named_winner_seat == 2
    assert game.resolved_winner_seat is None  # fixture has no Life lines
    (played,) = game_analyzer.analyze(SEAT1_WINS).games
    assert played.is_draw is False and played.winner_seat == 1
    assert played.clock_named_winner_seat is None


# -- A/B harness ------------------------------------------------------------

def test_clock_draw_is_counted_and_is_not_a_win(tmp_path):
    # Game 2 seats are [B, A, ...]: Forge's named seat 2 is deck A. Before
    # 2026-12-26 this run read wins_a == 2.
    res = _ab(tmp_path, [_ok(SEAT1_WINS), _ok(CUT_OFF)])
    assert res.status == "done" and res.games == 2
    assert (res.wins_a, res.wins_b) == (1, 0)
    assert res.clock_draws == 1 and res.timeouts == 0
    assert (res.clock_draw_wins_a, res.clock_draw_wins_b) == (0, 0)
    out = res.to_dict()["outcomes"]
    assert out["clock_draw_rate"] == 0.5 and out["timeout_rate"] == 0.0
    assert out["played_wins_a"] == 1


def test_clock_draw_life_leader_credit_is_kept_and_labelled(tmp_path):
    # Operator policy point 1 still applies: the sole life leader (seat 1 =
    # deck A in game 1) is credited, and the credit is now visible.
    res = _ab(tmp_path, [_ok(CLOCK_DRAW_SEAT1_LEADS)])
    assert (res.wins_a, res.wins_b) == (1, 0)
    assert res.clock_draws == 1 and res.clock_draw_wins_a == 1
    assert sim_outcomes.scored_wins(res, "credit") == (1, 0)
    assert sim_outcomes.scored_wins(res, "no_timeout_wins") == (1, 0)
    assert sim_outcomes.scored_wins(res, "played_only") == (0, 0)


def test_timeout_is_counted_and_the_policy_credit_is_kept(tmp_path):
    # Game 1 seats are [A, B, ...]; the process is killed on seat 2's turn.
    res = _ab(tmp_path, [_timed_out(_killed_mid_game(2))])
    assert res.status == "done" and res.games == 1
    assert (res.wins_a, res.wins_b) == (0, 1)  # policy point 2, unchanged
    assert res.timeouts == 1
    assert (res.timeout_wins_a, res.timeout_wins_b) == (0, 1)
    assert res.timeout_policy == "credit_active_seat"
    out = res.to_dict()["outcomes"]
    assert out["timeout_rate"] == 1.0
    assert (out["played_wins_a"], out["played_wins_b"]) == (0, 0)
    assert sim_outcomes.scored_wins(res, "played_only") == (0, 0)
    assert sim_outcomes.scored_wins(res, "no_timeout_wins") == (0, 0)


def test_timeout_on_a_filler_seat_is_still_counted(tmp_path):
    res = _ab(tmp_path, [_ok(SEAT1_WINS), _timed_out(_killed_mid_game(4))])
    assert (res.wins_a, res.wins_b) == (1, 0)
    assert res.timeouts == 1
    assert (res.timeout_wins_a, res.timeout_wins_b) == (0, 0)
    assert res.to_dict()["outcomes"]["timeout_rate"] == 0.5


# -- verdict ------------------------------------------------------------------

def _result(**kw):
    return ABResult(status="done", **kw)


def test_default_scoring_counts_only_played_out_games(monkeypatch):
    """Owner decision 2026-12-26: timeouts and clock draws give nobody a
    win by default; the 2026-05 crediting policy is opt-in."""
    monkeypatch.delenv(sim_outcomes.NO_RESULT_SCORING_ENV, raising=False)
    res = _result(games=50, wins_a=5, wins_b=20, timeouts=10, timeout_wins_b=10)
    assert sim_outcomes.scoring_mode() == "played_only"
    assert _verdict_from_ab(res) == "inconclusive"
    monkeypatch.setenv(sim_outcomes.NO_RESULT_SCORING_ENV, "credit")
    assert _verdict_from_ab(res) == "kept"  # 20-5 under the old policy
    # ...but only 10 of those 20 were played out: 10-5 over 15 decisive
    # games is below the 20-game floor.
    assert _verdict_from_ab(res, scoring="played_only") == "inconclusive"
    fields = _ab_to_iteration_fields(res)
    assert fields["margin"] == 15
    assert fields["sim_report"]["verdict_if_played_only"] == "inconclusive"
    assert fields["sim_report"]["verdict_depends_on_no_result_credit"] is True
    assert fields["sim_report"]["outcomes"]["timeout_rate"] == 0.2


def test_played_only_setting_changes_the_verdict_maths(monkeypatch):
    monkeypatch.setenv(sim_outcomes.NO_RESULT_SCORING_ENV, "played_only")
    res = _result(games=50, wins_a=5, wins_b=20, timeouts=10, timeout_wins_b=10)
    assert _verdict_from_ab(res) == "inconclusive"
    fields = _ab_to_iteration_fields(res)
    assert fields["margin"] == 5
    assert fields["win_rate_new"] == pytest.approx(10 / 15, abs=1e-4)
    assert fields["sim_report"]["wins_b"] == 20  # stored counts untouched
    assert fields["sim_report"]["verdict_depends_on_no_result_credit"] is False


def test_a_run_without_no_result_games_reads_the_same_in_every_mode():
    res = _result(games=60, wins_a=5, wins_b=25)
    for mode in sim_outcomes.SCORING_MODES:
        assert sim_outcomes.scored_wins(res, mode) == (5, 25)
        assert _verdict_from_ab(res, scoring=mode) == "kept"
    assert _ab_to_iteration_fields(res)["sim_report"][
        "verdict_depends_on_no_result_credit"] is False


def test_unknown_scoring_setting_raises(monkeypatch):
    monkeypatch.setenv(sim_outcomes.NO_RESULT_SCORING_ENV, "whatever")
    with pytest.raises(ValueError, match="expected one of"):
        sim_outcomes.scoring_mode()


def test_rows_written_before_the_counters_still_read():
    # The shape of an ABResult.to_dict() stored before 2026-12-26, and the
    # attribute doubles other modules pass to the verdict.
    old_row = {"wins_a": 9, "wins_b": 14, "games": 45, "status": "done"}
    assert sim_outcomes.scored_wins(old_row, "played_only") == (9, 14)
    assert sim_outcomes.outcome_breakdown(old_row)["tracked"] is False
    assert sim_outcomes.outcome_lines(old_row) == []
    assert sim_outcomes.outcome_note(old_row) == ""
    double = SimpleNamespace(status="done", wins_a=4, wins_b=21)
    assert _verdict_from_ab(double) == "kept"


def test_outcome_lines_under_the_old_policy_say_so(monkeypatch):
    monkeypatch.setenv(sim_outcomes.NO_RESULT_SCORING_ENV, "credit")
    lines = sim_outcomes.outcome_lines(
        _result(games=40, wins_a=10, wins_b=12, timeouts=4, timeout_wins_b=3))
    assert "2026-05 policy" in lines[2]


def test_outcome_lines_say_the_rate_and_what_was_credited(monkeypatch):
    monkeypatch.delenv(sim_outcomes.NO_RESULT_SCORING_ENV, raising=False)
    clean = sim_outcomes.outcome_lines(_result(games=40, wins_a=10, wins_b=12))
    assert clean == ["timeouts: 0 of 40 games (0%); Forge clock draws: 0 of 40 (0%)"]
    lines = sim_outcomes.outcome_lines(
        _result(games=40, wins_a=10, wins_b=12, timeouts=4, timeout_wins_b=3,
                clock_draws=2, clock_draw_wins_a=1))
    assert lines[0] == "timeouts: 4 of 40 games (10%); Forge clock draws: 2 of 40 (5%)"
    assert "old=9, new=9" in lines[1]
    assert "timeouts old=0 new=3, clock draws old=1 new=0" in lines[1]
    assert "scoring mode played_only" in lines[2]


# -- a timed-out game no longer ends the batch (2026-12-28) ------------------
# Each game starts its own JVM, so the games after a hung one still run. The
# batch stops only after three timeouts in a row.

def test_ab_batch_goes_on_after_a_timed_out_game(tmp_path):
    # Game 1 [A, B, ..] is killed on seat 2's turn (credited to B by policy);
    # game 2 [B, A, ..] is played out and seat 1 (deck B) wins.
    runner_sims = [_timed_out(_killed_mid_game(2)), _ok(SEAT1_WINS)]
    res = _ab(tmp_path, runner_sims)
    assert res.status == "done" and res.games == 2
    assert res.games_requested == 2 and res.stopped_on_timeouts is False
    assert res.timeouts == 1 and (res.timeout_wins_a, res.timeout_wins_b) == (0, 1)
    assert (res.wins_a, res.wins_b) == (0, 2)
    assert sim_outcomes.scored_wins(res, "played_only") == (0, 1)
    assert "loop at game 1" in res.error and "stopped" not in res.error
    assert len(res.seat_orders) == 2


def test_ab_batch_stops_after_three_timeouts_in_a_row(tmp_path):
    sims = [_ok(SEAT1_WINS)] + [_timed_out("") for _ in range(3)] + [_ok(SEAT1_WINS)]
    runner = _SeqRunner(sims)
    a = tmp_path / "[USER] Miku Current [B3].dck"
    b = tmp_path / "[USER] Miku Batch1 [B3].dck"
    for p in (a, b):
        p.write_text("[Main]\n", encoding="utf-8")
    res = run_ab_simulation(a, b, games=10, runner=runner,
                            fillers=["Filler Ezuri 1 [B3].dck", "Filler Ezuri 2 [B3].dck"])
    assert len(runner.sims) == 1                 # the 5th queued game never ran
    assert res.status == "done" and res.games == 4 and res.timeouts == 3
    assert res.games_requested == 10 and res.stopped_on_timeouts is True
    assert (res.wins_a, res.wins_b) == (1, 0)
    assert "stopped after 3 consecutive timeouts (4 of 10 games run)" in res.error
    assert res.error.isascii()
    row = res.to_dict()
    assert row["games_requested"] == 10 and row["stopped_on_timeouts"] is True


def test_ab_timeouts_that_are_not_consecutive_do_not_stop_the_batch(tmp_path):
    sims = [_timed_out(""), _timed_out(""), _ok(SEAT1_WINS),
            _timed_out(""), _timed_out(""), _ok(SEAT1_WINS)]
    res = _ab(tmp_path, sims)
    assert res.games == 6 and res.timeouts == 4
    assert res.stopped_on_timeouts is False


def test_ab_three_timeouts_ending_exactly_at_the_last_game_is_not_a_cut(tmp_path):
    res = _ab(tmp_path, [_timed_out("") for _ in range(3)])
    assert res.games == 3 and res.timeouts == 3
    assert res.stopped_on_timeouts is False and "stopped" not in res.error


def test_gauntlet_batch_goes_on_after_an_unattributable_timeout(tmp_path):
    # Game 1 (test seat 1) wins; game 2 hangs with nothing to attribute and
    # is left out; game 3 (test seat 3) is played and seat 1 wins: a loss.
    res = _gauntlet(tmp_path, [_ok(SEAT1_WINS), _timed_out(""), _ok(SEAT1_WINS)])
    assert res.status == "loop_unattributed"       # still a short row
    assert res.games == 2 and res.games_requested == 3
    assert (res.wins, res.losses, res.draws) == (1, 1, 0)
    assert res.timeouts == 1 and res.timeouts_excluded == 1
    assert res.stopped_on_timeouts is False
    assert "loop at game 2" in res.error and "kept 1 completed games" in res.error
    out = sim_outcomes.gauntlet_outcome_breakdown(res)
    assert out["attempted"] == 3


def test_gauntlet_batch_goes_on_after_a_credited_timeout(tmp_path):
    # Game 1 (test seat 1) is killed on seat 2's turn: a credited loss.
    res = _gauntlet(tmp_path, [_timed_out(_killed_mid_game(2)), _ok(SEAT1_WINS)])
    assert res.status == "done" and res.games == 2
    assert res.timeouts == 1 and res.timeout_losses == 1
    assert (res.wins, res.losses) == (0, 2)


def test_gauntlet_batch_stops_after_three_timeouts_in_a_row(tmp_path):
    sims = [_ok(SEAT1_WINS)] + [_timed_out("") for _ in range(3)] + [_ok(SEAT1_WINS)]
    runner = _SeqRunner(sims)
    test = tmp_path / "[USER] Miku Current [B3].dck"
    test.write_text("[Main]\n", encoding="utf-8")
    res = run_gauntlet_simulation(
        test, ["Filler Muxus 1 [B3].dck", "Filler Ezuri 1 [B3].dck", "Filler Muxus 2 [B3].dck"],
        games=8, runner=runner)
    assert len(runner.sims) == 1
    assert res.status == "loop_unattributed" and res.games == 1
    assert res.timeouts == 3 and res.timeouts_excluded == 3
    assert res.games_requested == 8 and res.stopped_on_timeouts is True
    assert "stopped after 3 consecutive timeouts (4 of 8 games run)" in res.error


# -- gauntlet -----------------------------------------------------------------

def _gauntlet(tmp_path, sims):
    test = tmp_path / "[USER] Miku Current [B3].dck"
    test.write_text("[Main]\n", encoding="utf-8")
    return run_gauntlet_simulation(
        test, ["Filler Muxus 1 [B3].dck", "Filler Ezuri 1 [B3].dck", "Filler Muxus 2 [B3].dck"],
        games=len(sims), runner=_SeqRunner(sims))


def test_gauntlet_counts_clock_draws_and_timeouts(tmp_path):
    # Game 1: test deck in seat 1 wins. Game 2 (test seat 2): clock draw,
    # nobody credited. Game 3 (test seat 3): killed on seat 2's turn.
    res = _gauntlet(tmp_path, [_ok(SEAT1_WINS), _ok(CUT_OFF), _timed_out(_killed_mid_game(2))])
    assert isinstance(res, GauntletResult) and res.status == "done"
    assert (res.wins, res.losses, res.draws, res.games) == (1, 1, 1, 3)
    assert res.clock_draws == 1 and res.clock_draw_wins == 0 and res.clock_draw_losses == 0
    assert res.timeouts == 1 and res.timeout_losses == 1 and res.timeouts_excluded == 0
    out = sim_outcomes.gauntlet_outcome_breakdown(res)
    assert out["played_wins"] == 1 and out["played_losses"] == 0
    assert out["timeout_rate"] == pytest.approx(1 / 3, abs=1e-4)


def test_gauntlet_unattributable_timeout_is_in_the_rate(tmp_path):
    res = _gauntlet(tmp_path, [_ok(SEAT1_WINS), _timed_out("")])
    assert res.status == "loop_unattributed" and res.games == 1
    assert res.timeouts == 1 and res.timeouts_excluded == 1
    out = sim_outcomes.gauntlet_outcome_breakdown(res)
    assert out["attempted"] == 2 and out["timeout_rate"] == 0.5


# -- compare report -------------------------------------------------------------

def test_compare_summary_reports_the_clock_draw_rate():
    report = compare_versions.ComparisonReport(
        old_deck="old.dck", new_deck="new.dck", bracket=3,
        timestamp="2026-12-26T00:00:00Z", mode="pod", games_per_pod=5)
    report.total_games, report.draws, report.clock_draws = 20, 5, 4
    report.clock_named_wins = {"old": 1, "new": 2}
    assert report.to_dict()["clock_draw_rate"] == 0.2
    text = compare_versions._format_summary(report)
    assert "Stopped by Forge's clock: 4 of 20 games (20%) - counted as draws, not wins" in text
    assert "old 1, new 2" in text
