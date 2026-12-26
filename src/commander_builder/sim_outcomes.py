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
* ``outcome_lines`` — the plain-text lines the CLIs print;
* ``gauntlet_scored`` / ``sum_gauntlet_outcomes`` /
  ``gauntlet_summary_lines`` — the same for gauntlet results and the soak
  rows built from them (``scripts/merge_soak.py``,
  ``scripts/margin_analysis.py``);
* ``pod_outcome_line`` — the clock-draw / timed-out-pod line of the
  pod-based CLIs (``commander-match``, ``commander-meta-test``).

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


def gauntlet_scored(result: Any, mode: Optional[str] = None) -> "tuple[int, int]":
    """(wins, losses) of one gauntlet result or soak gauntlet row under the
    scoring mode: ``scored_wins`` for the gauntlet shape.

    ``credit`` returns the stored pair. The other modes take out the wins
    and losses credited for timed-out games (and, for ``played_only``, for
    clock draws). A row written before the counters existed has nothing to
    take out and comes back unchanged — its credits are unknown, which
    ``sum_gauntlet_outcomes`` reports as ``rows_untracked``. Never negative.
    """
    m = scoring_mode(mode)
    wins = _get(result, "wins")
    losses = _get(result, "losses")
    if m == SCORING_CREDIT:
        return wins, losses
    wins -= _get(result, "timeout_wins")
    losses -= _get(result, "timeout_losses")
    if m == SCORING_PLAYED_ONLY:
        wins -= _get(result, "clock_draw_wins")
        losses -= _get(result, "clock_draw_losses")
    return max(0, wins), max(0, losses)


def _row_tracked(row: Any) -> bool:
    """True when a result / soak row RECORDS the counters. A soak row
    written for a failed sim carries the keys with a null value, which is
    'not recorded', not zero."""
    if isinstance(row, dict):
        return row.get("timeouts") is not None
    return getattr(row, "timeouts", None) is not None


#: Summed by ``sum_gauntlet_outcomes`` over the rows that record them.
GAUNTLET_COUNTERS = ("timeouts", "timeout_wins", "timeout_losses",
                     "timeouts_excluded", "clock_draws", "clock_draw_wins",
                     "clock_draw_losses")


def sum_gauntlet_outcomes(rows: Any) -> dict:
    """Timeout / clock-draw totals over many gauntlet results or soak
    gauntlet rows (``scripts/soak_pool.py``; used by ``merge_soak`` and
    ``margin_analysis``).

    Rows from before 2026-12-26 carry no counters. They are counted in
    ``rows_untracked`` / ``games_untracked`` and left OUT of every counter
    and rate, so the rates describe only the rows that recorded them
    (unknown is not zero).

    ``attempted`` = ``games`` + ``timeouts_excluded`` of the tracked rows:
    a hung game nobody could be credited for is not in ``games`` but did
    happen, so the rates divide by ``attempted``.
    """
    out: dict = {"rows_tracked": 0, "rows_untracked": 0, "games": 0,
                 "games_untracked": 0, "attempted": 0,
                 "played_wins": 0, "played_losses": 0}
    out.update({k: 0 for k in GAUNTLET_COUNTERS})
    for row in rows:
        if not _row_tracked(row):
            out["rows_untracked"] += 1
            out["games_untracked"] += _get(row, "games")
            continue
        b = gauntlet_outcome_breakdown(row)
        out["rows_tracked"] += 1
        out["games"] += b["games"]
        out["attempted"] += b["attempted"]
        out["played_wins"] += b["played_wins"]
        out["played_losses"] += b["played_losses"]
        for key in GAUNTLET_COUNTERS:
            out[key] += b[key]
    out["timeout_rate"] = _rate(out["timeouts"], out["attempted"])
    out["clock_draw_rate"] = _rate(out["clock_draws"], out["attempted"])
    out["no_result_rate"] = _rate(out["timeouts"] + out["clock_draws"],
                                  out["attempted"])
    return out


def gauntlet_summary_lines(total: dict) -> "list[str]":
    """Plain-text lines for a ``sum_gauntlet_outcomes`` total. ``[]`` when
    no row recorded the counters and there is nothing honest to print
    beyond that fact, which the first line states when rows exist."""
    tracked, untracked = total["rows_tracked"], total["rows_untracked"]
    if not tracked:
        return ([f"timeouts / Forge clock draws: not recorded in these "
                 f"{untracked} gauntlet row(s) (written before 2026-12-26)"]
                if untracked else [])
    att = total["attempted"]
    lines = [
        f"timeouts: {total['timeouts']} of {att} games "
        f"({_pct(total['timeout_rate'])}), of which {total['timeouts_excluded']} "
        f"could not be credited to a seat and are in no win/loss count; "
        f"Forge clock draws: {total['clock_draws']} of {att} "
        f"({_pct(total['clock_draw_rate'])})",
        f"credited without a played result: timeouts "
        f"wins={total['timeout_wins']} losses={total['timeout_losses']}, "
        f"clock draws wins={total['clock_draw_wins']} "
        f"losses={total['clock_draw_losses']}; played out: "
        f"wins={total['played_wins']} losses={total['played_losses']}",
    ]
    if untracked:
        lines.append(
            f"{untracked} older row(s) ({total['games_untracked']} games) "
            f"carry no counters and are not in these figures")
    return lines


def pod_outcome_line(*, clock_draws: int, games: int, timed_out_pods: int,
                     failed_pods: int, pods: int) -> str:
    """The one clock-draw / timeout line for the pod-based CLIs
    (``commander-match``, ``commander-meta-test``).

    Those run several games per Forge process, so a wall timeout cuts a
    whole POD short rather than one game: the timeout rate is per pod.
    ``games`` is the attributed games (failed pods are excluded from it).
    """
    return (
        f"Stopped by Forge's clock: {clock_draws} of {games} games"
        f" ({_pct(_rate(clock_draws, games))}) — counted as draws, not wins;"
        f" timed-out pods: {timed_out_pods} of {pods}"
        f" ({_pct(_rate(timed_out_pods, pods))}) cut short,"
        f" {failed_pods} failed and excluded"
    )
