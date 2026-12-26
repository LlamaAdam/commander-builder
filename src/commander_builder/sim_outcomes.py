"""No-result games (timeouts and clock draws) as their own A/B outcome.

WHY this module exists. A Forge A/B run has two ways to end a game without
anybody actually winning it:

* TIMEOUT — our own per-game wall timeout kills the Forge process
  (``forge_batch._AB_TIMEOUT_PER_GAME_SEC``). Almost always a looping or
  stalling deck, or an AI hang.
* CLOCK DRAW — Forge's own sim clock (``sim -c <seconds>``, see
  ``forge_runner.forge_game_clock_sec``) stops the game and prints
  "Stopping slow match as draw".

The operator verdict-scoring policy (2026-05) scores both as wins:
point 2 credits a timed-out game to the ACTIVE seat (the "timeout
salvage"), point 1 credits a clock draw to the surviving life leader.
That keeps the sample large, but it also lets a deck that loops or stalls
earn "wins" nobody played out, and the credited wins were indistinguishable
from real ones in every stored number.

Since 2026-12-26 the harness COUNTS those games separately (additive
fields on ``ABResult`` / ``GauntletResult``), and this module turns the
counts into:

* ``outcome_breakdown`` — played wins, timeout and clock-draw counts and
  rates, plus the head-to-head split under each scoring mode;
* ``scored_wins`` — the (wins_a, wins_b) pair the verdict maths should
  use under the chosen scoring mode;
* ``outcome_lines`` — the plain-text lines the CLIs print.

The DEFAULT scoring mode is ``played_only`` since 2026-12-26: the owner
decided that a timed-out game gives nobody a win and that a clock-stopped
game is neither a win nor a loss (as his 2026-12-20 flow report already
counted them). That replaces points 1 and 2 of the 2026-05 policy; the
old scoring stays available. ``COMMANDER_BUILDER_NO_RESULT_SCORING``
switches it:

    credit           the 2026-05 policy: timeouts and clock draws are
                     credited as wins (policy points 1 and 2)
    no_timeout_wins  timed-out games are no-results; clock draws still go
                     to the life leader
    played_only      (default) only games somebody actually won count; timeouts and
                     clock draws are both no-results

Every helper accepts an ``ABResult``, any object with the same attribute
names, or the ``ABResult.to_dict()`` blob stored in a knowledge-log
``sim_report`` — rows written before these fields existed simply read as
zero timeouts / zero clock draws (unknown, not "none happened": see
``outcome_breakdown``'s ``tracked`` flag).

Pure functions, no I/O beyond reading the environment variable.
"""

from __future__ import annotations

import os
from typing import Any, Optional

#: Environment switch for the scoring mode (see module docstring).
NO_RESULT_SCORING_ENV = "COMMANDER_BUILDER_NO_RESULT_SCORING"

SCORING_CREDIT = "credit"
SCORING_NO_TIMEOUT_WINS = "no_timeout_wins"
SCORING_PLAYED_ONLY = "played_only"
SCORING_MODES = (SCORING_CREDIT, SCORING_NO_TIMEOUT_WINS, SCORING_PLAYED_ONLY)


def scoring_mode(mode: Optional[str] = None) -> str:
    """The scoring mode in force: ``mode`` if given, else the environment
    variable, else ``played_only`` (the owner's decision of 2026-12-26). An unknown value raises rather than silently
    scoring some other way."""
    raw = mode if mode is not None else os.environ.get(NO_RESULT_SCORING_ENV, "")
    raw = (raw or "").strip().lower()
    if not raw:
        return SCORING_PLAYED_ONLY
    if raw not in SCORING_MODES:
        raise ValueError(
            f"{NO_RESULT_SCORING_ENV}={raw!r}: expected one of "
            f"{', '.join(SCORING_MODES)}."
        )
    return raw


def _get(result: Any, name: str) -> int:
    """Integer field from an object or a dict; missing / None reads as 0."""
    if isinstance(result, dict):
        value = result.get(name)
    else:
        value = getattr(result, name, None)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _has(result: Any, name: str) -> bool:
    if isinstance(result, dict):
        return name in result
    return hasattr(result, name)


def scored_wins(result: Any, mode: Optional[str] = None) -> "tuple[int, int]":
    """(wins_a, wins_b) under the scoring mode.

    ``credit`` returns the stored ``wins_a`` / ``wins_b`` unchanged. The
    other modes subtract the wins that were credited for timed-out games
    (and, for ``played_only``, for clock draws). Never negative.
    """
    m = scoring_mode(mode)
    wins_a = _get(result, "wins_a")
    wins_b = _get(result, "wins_b")
    if m == SCORING_CREDIT:
        return wins_a, wins_b
    wins_a -= _get(result, "timeout_wins_a")
    wins_b -= _get(result, "timeout_wins_b")
    if m == SCORING_PLAYED_ONLY:
        wins_a -= _get(result, "clock_draw_wins_a")
        wins_b -= _get(result, "clock_draw_wins_b")
    return max(0, wins_a), max(0, wins_b)


def _rate(count: int, total: int) -> Optional[float]:
    return round(count / total, 4) if total > 0 else None


def outcome_breakdown(result: Any) -> dict:
    """Per-outcome counts for one A/B result (A = old deck, B = new deck).

    Keys:

    ``tracked``            False when the result predates the counters
                           (no ``timeouts`` field): the zeros below then
                           mean "not recorded", not "none happened".
    ``games``              games the run counted.
    ``played_wins_a/b``    games the deck actually won (no timeout credit,
                           no clock-draw credit).
    ``timeouts``           games killed by the per-game wall timeout.
    ``timeout_wins_a/b``   of those, credited as a win to that deck by the
                           timeout-salvage policy.
    ``clock_draws``        games Forge's own clock stopped.
    ``clock_draw_wins_a/b`` of those, credited to that deck as life leader.
    ``timeout_rate`` / ``clock_draw_rate`` / ``no_result_rate``
                           share of ``games`` (None when games == 0).
    ``scoring``            the scoring mode in force.
    ``scored_wins_a/b``    the pair the verdict uses under that mode.
    ``credited_no_result_wins`` timeout + clock-draw wins inside the
                           stored ``wins_a + wins_b``.
    """
    games = _get(result, "games")
    wins_a = _get(result, "wins_a")
    wins_b = _get(result, "wins_b")
    t_a = _get(result, "timeout_wins_a")
    t_b = _get(result, "timeout_wins_b")
    c_a = _get(result, "clock_draw_wins_a")
    c_b = _get(result, "clock_draw_wins_b")
    timeouts = _get(result, "timeouts")
    clock_draws = _get(result, "clock_draws")
    scored_a, scored_b = scored_wins(result)
    return {
        "tracked": _has(result, "timeouts"),
        "games": games,
        "played_wins_a": max(0, wins_a - t_a - c_a),
        "played_wins_b": max(0, wins_b - t_b - c_b),
        "timeouts": timeouts,
        "timeout_wins_a": t_a,
        "timeout_wins_b": t_b,
        "clock_draws": clock_draws,
        "clock_draw_wins_a": c_a,
        "clock_draw_wins_b": c_b,
        "timeout_rate": _rate(timeouts, games),
        "clock_draw_rate": _rate(clock_draws, games),
        "no_result_rate": _rate(timeouts + clock_draws, games),
        "scoring": scoring_mode(),
        "scored_wins_a": scored_a,
        "scored_wins_b": scored_b,
        "credited_no_result_wins": t_a + t_b + c_a + c_b,
    }


def _pct(rate: Optional[float]) -> str:
    return "n/a" if rate is None else f"{rate * 100:.0f}%"


def outcome_lines(result: Any, *, label_a: str = "old", label_b: str = "new") -> "list[str]":
    """Plain-text timeout / clock-draw lines for a CLI summary.

    Always returns at least the rate line for a result that carries the
    counters, so a run with zero timeouts says so. Returns ``[]`` for a
    result that predates them (nothing honest to print).
    """
    b = outcome_breakdown(result)
    if not b["tracked"]:
        return []
    games = b["games"]
    lines = [
        f"timeouts: {b['timeouts']} of {games} games ({_pct(b['timeout_rate'])}); "
        f"Forge clock draws: {b['clock_draws']} of {games} "
        f"({_pct(b['clock_draw_rate'])})"
    ]
    if b["credited_no_result_wins"]:
        lines.append(
            f"wins actually played out: {label_a}={b['played_wins_a']}, "
            f"{label_b}={b['played_wins_b']}; credited without a played "
            f"result: timeouts {label_a}={b['timeout_wins_a']} "
            f"{label_b}={b['timeout_wins_b']}, clock draws "
            f"{label_a}={b['clock_draw_wins_a']} {label_b}={b['clock_draw_wins_b']}"
        )
        if b["scoring"] == SCORING_CREDIT:
            lines.append(
                "those credited games count as wins in the totals above "
                f"({NO_RESULT_SCORING_ENV}=credit, the 2026-05 policy; the "
                "default scores only played-out wins)"
            )
        else:
            lines.append(
                f"scoring mode {b['scoring']}: the verdict uses "
                f"{label_a}={b['scored_wins_a']}, {label_b}={b['scored_wins_b']}"
            )
    return lines


def outcome_note(result: Any) -> str:
    """``outcome_lines`` as one suffix for a free-text note ("; ..."), or
    an empty string when the result carries no counters."""
    lines = outcome_lines(result)
    return ("; " + "; ".join(lines)) if lines else ""


def gauntlet_outcome_breakdown(result: Any) -> dict:
    """The same accounting for a ``GauntletResult`` (one test deck).

    ``attempted`` = counted games plus timed-out games that could not be
    attributed to a seat and were left out of ``games``; the rates use it
    so an excluded hung game still shows up in the timeout rate.
    """
    games = _get(result, "games")
    excluded = _get(result, "timeouts_excluded")
    attempted = games + excluded
    timeouts = _get(result, "timeouts")
    clock_draws = _get(result, "clock_draws")
    t_w = _get(result, "timeout_wins")
    c_w = _get(result, "clock_draw_wins")
    return {
        "tracked": _has(result, "timeouts"),
        "games": games,
        "attempted": attempted,
        "played_wins": max(0, _get(result, "wins") - t_w - c_w),
        "played_losses": max(
            0, _get(result, "losses") - _get(result, "timeout_losses")
            - _get(result, "clock_draw_losses")),
        "timeouts": timeouts,
        "timeout_wins": t_w,
        "timeout_losses": _get(result, "timeout_losses"),
        "timeouts_excluded": excluded,
        "clock_draws": clock_draws,
        "clock_draw_wins": c_w,
        "clock_draw_losses": _get(result, "clock_draw_losses"),
        "timeout_rate": _rate(timeouts, attempted),
        "clock_draw_rate": _rate(clock_draws, attempted),
    }
