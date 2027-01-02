"""Tests for scripts/calibration_check.py (the A/B harness canary).

No Forge: ``run_ab_simulation`` and the control-deck builder are replaced
with fakes. The canary must judge FINISHED games only
(``sim_outcomes.scored_wins``): a game ended by the clock gives no credit.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import calibration_check as cc  # noqa: E402


def _result(**over):
    base = dict(status="done", wins_a=0, wins_b=0, games=4, error=None,
                timeouts=0, timeout_wins_a=0, timeout_wins_b=0,
                clock_draw_wins_a=0, clock_draw_wins_b=0)
    return SimpleNamespace(**{**base, **over})


@pytest.fixture
def run(monkeypatch, capsys):
    monkeypatch.delenv("COMMANDER_BUILDER_NO_RESULT_SCORING", raising=False)
    monkeypatch.setattr(
        cc, "_build_controls",
        lambda good, n: [Path("[CONTROL] %d.dck" % i) for i in range(n)])

    def _run(result):
        monkeypatch.setattr(cc, "run_ab_simulation", lambda **kw: result)
        code = cc.main(["--good", "x.dck", "--games", "4"])
        return code, capsys.readouterr().out
    return _run


def test_all_games_timed_out_is_inconclusive_not_pass(run):
    code, out = run(_result(wins_a=4, timeouts=4, timeout_wins_a=4))
    assert code == 2
    assert "RESULT: INCONCLUSIVE" in out
    assert "PASS" not in out


def test_timeout_credit_to_control_is_not_a_fail(run):
    # 3 finished wins for the good deck; the control's only "win" is a
    # timeout credit, which is not a finished game.
    code, out = run(_result(wins_a=3, wins_b=1, timeouts=1, timeout_wins_b=1))
    assert code == 0
    assert "RESULT: PASS" in out
    assert "3 of 3 finished games" in out


def test_clock_draw_credit_is_not_counted(run):
    code, out = run(_result(wins_a=2, wins_b=0, clock_draw_wins_a=2))
    assert code == 2
    assert "RESULT: INCONCLUSIVE" in out


def test_finished_wins_for_good_deck_pass(run):
    code, out = run(_result(wins_a=4))
    assert code == 0
    assert "RESULT: PASS" in out


def test_finished_win_for_control_fails(run):
    code, out = run(_result(wins_a=3, wins_b=1))
    assert code == 1
    assert "RESULT: FAIL" in out


def test_sim_not_done_is_inconclusive(run):
    code, out = run(_result(status="error", error="boom"))
    assert code == 2
    assert "INCONCLUSIVE" in out


def test_docstring_describes_only_real_options():
    assert "--max-control-wins" not in cc.__doc__
    assert "strictly more" not in cc.__doc__


def test_output_is_ascii(run):
    _, out = run(_result(wins_a=4, timeouts=4, timeout_wins_a=4))
    out.encode("ascii")
