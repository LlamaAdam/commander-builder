"""Multi-sim Forge orchestration harnesses — extracted verbatim from
forge_runner.py on 2026-06-12 so forge_runner keeps its "spawn one Forge
sim" charter. Contains the A/B head-to-head harness, the gauntlet harness,
and the concurrent/parallel pool orchestrators built on top of them.

Canonical import path for downstream code remains
``commander_builder.forge_runner`` (which re-exports every name here) —
e.g. scripts/soak_pool.py's
``from commander_builder.forge_runner import run_gauntlet_simulation``.

ForgeRunner / VENDOR_FORGE are imported from forge_runner lazily inside the
functions that need them (never at module level): forge_runner re-exports
this module's names at its tail, so an eager import here would make
``import commander_builder.forge_batch`` blow up on the circular import
whenever forge_batch loads first.
"""

from __future__ import annotations

import os
import queue
import re
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

if TYPE_CHECKING:  # typing-only: "ForgeRunner" annotations stay resolvable
    from .forge_runner import ForgeRunner  # noqa: F401

# ---------------------------------------------------------------------------
# A/B simulation harness — old-deck vs new-deck head-to-head
# ---------------------------------------------------------------------------

# Sentinel statuses for ABResult.status. Plain strings (rather than an enum)
# so the dict round-trips cleanly through JSON for the iteration row and the
# UI's status pill can switch on them without an import.
_AB_STATUS_PENDING = "pending"
_AB_STATUS_RUNNING = "running"
_AB_STATUS_DONE = "done"
_AB_STATUS_SKIPPED = "skipped"
_AB_STATUS_FAILED = "failed"
# A gauntlet batch cut short by a looping game that could NOT be credited to
# any seat. Forge's SimulateMatch prints the game log (including every
# "Turn:" line) only AFTER a game completes — a hung/looping game leaves no
# Turn line in the partial stdout, so `_last_active_seat` has nothing to read
# and seat attribution is impossible BY CONSTRUCTION, no matter how faithfully
# the partial stdout was captured (keep_partial_output already routes the kill
# through the streaming reader). The games that DID complete are real data:
# consumers (soak_pool, margin_analysis, merge_soak) treat this status as a
# legitimate SHORT row — completed games count, the hung game is excluded —
# not as a failure.
_AB_STATUS_LOOP_UNATTRIBUTED = "loop_unattributed"

# Default per-game timeout for the A/B sim. Commander games can stall on
# board states that confuse the AI; cap each game at this many seconds so
# one bad game can't hang the whole 5-game batch indefinitely.
# Must sit above Forge's own per-game clock (forge_runner.FORGE_GAME_CLOCK_SEC,
# 300 s since 2026-12-20) plus JVM start-up, or this kill fires first and
# a game Forge would have finished is credited by the salvage policy.
_AB_TIMEOUT_PER_GAME_SEC = 360


def _per_game_timeout(timeout_per_game: Optional[int]) -> int:
    """The wall limit for one game's Forge call: the caller's, else the
    default raised to sit above the CONFIGURED Forge clock
    (``COMMANDER_BUILDER_FORGE_CLOCK``). With the clock at 600 s the fixed
    360 s used to kill every game Forge would have finished after 360 s.
    Raises ValueError for a malformed clock setting."""
    if timeout_per_game:
        return timeout_per_game
    from .forge_runner import forge_game_clock_sec

    return max(_AB_TIMEOUT_PER_GAME_SEC, forge_game_clock_sec() + 60)


def _deck_dir_kwargs(runner, deck_dir: Path, game_format: str) -> dict:
    """``deck_dir=`` for ``runner.run`` when the decks are not in the
    runner's own Forge folder (see ``forge_runner.deck_dir_kwargs``)."""
    from .forge_runner import deck_dir_kwargs

    return deck_dir_kwargs(runner, deck_dir, game_format)


def _no_game_reason(sim) -> str:
    from .forge_runner import no_game_error

    return (no_game_error(getattr(sim, "stdout", "") or "",
                          getattr(sim, "stderr", "") or "")
            or "Forge played no game")


def _not_comparable_error(unsupported: list) -> Optional[str]:
    """The error of a run whose deck under test was played WITHOUT a card
    Forge refused to load, else None. Such a run measured another list
    than the one on disk, so it is not a result (same rule as the
    pre-run name check, ``forge_names.check_sim_decks``)."""
    rows = [r for r in unsupported or [] if r.get("compared")]
    if not rows:
        return None
    cards = "; ".join(f"{r['card']} ({', '.join(r.get('decks') or [])})"
                      for r in rows)
    return (f"not comparable: Forge refused {len(rows)} card(s) of a deck "
            f"under test and played without them: {cards}. Remove or fix "
            f"the card(s) (a 'Front // Back' name: "
            f"commander-repair-forge-names --apply) and run again.")

# A timed-out game no longer ends its batch (2026-12-28): every game starts
# its own JVM, so the games after a hung one are unaffected by it. The
# timeout is recorded and the batch goes on; this many timeouts IN A ROW
# stop it, because a matchup that hangs every game would otherwise cost
# games * 360 s for nothing.
_AB_MAX_CONSECUTIVE_TIMEOUTS = 3


def _timeout_stop_note(consecutive: int, played: int, requested: int) -> str:
    return (f"stopped after {consecutive} consecutive timeouts "
            f"({played} of {requested} games run)")

# A timed-out game is almost always a combo loop or AI hang. We credit the
# game to the "active player" — the seat named in the LAST "Turn:" line of
# the captured stdout (whose turn it is when the loop happens). Matches the
# shape used by game_analyzer._TURN.
_AB_TURN_LINE = re.compile(r"^Turn:\s+Turn\s+(\d+)\s+\(Ai\((\d+)\)-(.+?)\)\s*$")


def _last_active_seat(stdout: str) -> Optional[int]:
    """Return the seat (1-based) named in the LAST 'Turn: Turn N (Ai(M)-...)'
    line of ``stdout``, or None if no Turn line is present. Used to attribute
    a timed-out (looping) game to whoever was the active player."""
    seat: Optional[int] = None
    for raw_line in stdout.splitlines():
        m = _AB_TURN_LINE.match(raw_line.rstrip())
        if m:
            seat = int(m.group(2))
    return seat


@dataclass
class ABResult:
    """Aggregate result of a head-to-head A/B Forge sim.

    Persisted into the iteration row's sim_report so the UI can render
    "Old: 3 wins / New: 2 wins (5 games)" alongside the audit history.
    ``status`` is the lifecycle pill:

    - ``pending`` — queued but not yet started
    - ``running`` — in flight on the background worker
    - ``done`` — completed; ``wins_a`` / ``wins_b`` are authoritative
    - ``skipped`` — Forge unreachable, missing fillers, etc.; no wins
    - ``failed`` — Forge ran but errored; ``error`` carries the reason
    """
    deck_a: str = ""
    deck_b: str = ""
    wins_a: int = 0
    wins_b: int = 0
    games: int = 0
    avg_turns_a: float = 0.0
    avg_turns_b: float = 0.0
    # How many games back each avg_turns_* mean: wins with a KNOWN
    # end_turn and resolved seat. Timeout-salvaged wins carry no end_turn,
    # so these can be smaller than wins_a/wins_b — run_ab_parallel must
    # weight chunk means by THESE counts (weighting by wins skewed the
    # recombined average whenever a chunk held salvaged wins).
    turn_samples_a: int = 0
    turn_samples_b: int = 0
    status: str = _AB_STATUS_PENDING
    error: Optional[str] = None
    duration_sec: float = 0.0
    # The per-game deck_filenames lists we sent to Forge — handy for
    # debugging seat-order alternation and for showing the user which
    # filler decks the harness picked.
    seat_orders: list[list[str]] = field(default_factory=list)
    # Draw-policy label (2026-07-19): this harness resolves turn-cap draws
    # to the surviving life leader and credits them as wins (operator
    # verdict-scoring policy point 1). Compare-based reports
    # (ComparisonReport / MatchupReport / meta_test) count 'plain_draw'
    # instead — the label lets downstream analysis tell the two apart.
    # Label only; no behavior change.
    draw_policy: str = "resolve_survivor_leader"
    # No-result accounting (2026-12-26, see sim_outcomes). ADDITIVE: wins_a
    # / wins_b keep their policy meaning (they still include the credits
    # below); these say how many of them nobody actually played out.
    #   timeouts            games killed by the per-game wall timeout
    #   timeout_wins_a/b    of those, credited to that deck (policy point 2)
    #   clock_draws         games Forge's own clock stopped
    #   clock_draw_wins_a/b of those, credited to that deck as the life
    #                       leader (policy point 1)
    timeouts: int = 0
    timeout_wins_a: int = 0
    timeout_wins_b: int = 0
    clock_draws: int = 0
    clock_draw_wins_a: int = 0
    clock_draw_wins_b: int = 0
    # Label for the timeout scoring behind wins_a/wins_b, like draw_policy.
    timeout_policy: str = "credit_active_seat"
    # 2026-12-28, ADDITIVE. Until now a timed-out game ended the batch, so
    # ``timeouts`` was 0 or 1 and a row with a timeout was always short.
    # Now the batch goes on, so ``timeouts`` can be any count and a row
    # with timeouts can be full length. ``games`` keeps its meaning (games
    # run, the timed-out ones included); ``games_requested`` is how many
    # were asked for (0 = not recorded, an older result), and
    # ``stopped_on_timeouts`` is True when the batch was cut short by
    # ``_AB_MAX_CONSECUTIVE_TIMEOUTS`` timeouts in a row.
    games_requested: int = 0
    stopped_on_timeouts: bool = False
    # Per-card use of deck B (the NEW list) over the games that printed a
    # game log (2026-12-26, see sim_card_use): which cards it drew, cast
    # and activated. Working data for the "was the added card ever
    # played?" check. NOT serialised by to_dict (it holds a row per card
    # of the deck); writers that know the two lists store the small
    # ``added_card_use`` block built from it instead.
    card_use_b: Optional[dict] = None
    # Cards Forge refused to load (2026-12-28, forge_names). ADDITIVE.
    # Forge prints "An unsupported card was requested" and plays the deck
    # WITHOUT the card. One dict per card: {"card", "decks": [file
    # names], "compared": True when deck A or deck B lists it}. A result
    # with a compared entry is suspect.
    unsupported_cards: list[dict] = field(default_factory=list)
    # 2026-12-30, ADDITIVE. Games that gave no result and no credit:
    #   crashed_games  ended by Forge after an exception inside the game
    #                  (log_parser: two or more "has won" outcome lines
    #                  and no clock-stop line); the winner Forge named is
    #                  not counted
    #   true_draws     Forge's own "ended in a Draw!" games
    # Both are inside ``games`` and in neither wins_a nor wins_b.
    # ``stopped_by_request`` is True when a ``should_stop`` hook ended the
    # batch between games (a short row; ``games_requested`` says so).
    crashed_games: int = 0
    true_draws: int = 0
    stopped_by_request: bool = False

    def to_dict(self) -> dict:
        from .sim_outcomes import outcome_breakdown

        d = asdict(self)
        d.pop("card_use_b", None)
        # Derived view (rates, played-out wins, the pair the verdict uses);
        # recomputable from the fields above, stored for readers of the
        # knowledge-log sim_report blob and the dashboard.
        d["outcomes"] = outcome_breakdown(self)
        return d


#: Set to 1 to keep ``run_ab_simulation`` on one profile even when several
#: are free (see ``_parallel_ab_profiles``).
AB_SERIAL_ENV = "COMMANDER_BUILDER_AB_SERIAL"


def _parallel_ab_profiles(
    games: int,
    fillers: Optional[list[str]],
    game_format: str,
    parallel: Optional[bool],
) -> "Optional[tuple[list[Path], Optional[int]]]":
    """How a runner-less ``run_ab_simulation`` checks out Forge profiles:
    ``(profiles, max_workers)`` for ``run_ab_parallel``, or None for the
    old path (the located runner, no lock).

    WHY: every production A/B caller (commander-improve, the proposer, the
    bandit, the calibration script) calls ``run_ab_simulation`` with no
    runner and so played every game on one core in ``vendor/forge``, with
    no profile lock, while ``run_ab_parallel`` sat unused. The games are
    independent, so with more than one free profile they are split over
    the free profiles (each locked for the run).

    With one free profile, a one-game run, ``parallel=False`` or
    ``COMMANDER_BUILDER_AB_SERIAL`` set, the games run one after another
    in ONE profile: the first free one, under its lock (``max_workers``
    1). When every profile is held by another run the result is ``failed``
    with the "all locked" message; a run never starts in a busy profile.

    None, i.e. the located runner with no lock exactly as before, when:
      * the run is about to be skipped (a commander run with fewer than
        two fillers) or has no game to play;
      * Forge cannot be located, or the located runner is not a plain
        ``ForgeRunner`` for one of the ``vendor/forge*`` profiles (a test
        or e2e stand-in, or a jar override outside ``vendor``).
    """
    if games < 1:
        return None
    serial = parallel is False or games < 2 or (
        parallel is None
        and os.environ.get(AB_SERIAL_ENV, "").strip().lower()
        in ("1", "true", "yes", "on"))
    if game_format == "commander" and (fillers is None or len(fillers) < 2):
        return None
    # Lazy and late-bound through forge_runner (see module docstring).
    from . import forge_runner as _fr

    try:
        located = _fr.ForgeRunner.locate()
    except Exception:  # noqa: BLE001 - the serial path reports the skip
        return None
    if not isinstance(located, _fr.ForgeRunner):
        return None
    try:
        every = _discover_profiles(skip_locked=False)
        if not _in_profiles(located.forge_dir, every):
            return None
        free = [p for p in every if not is_profile_locked(p)]
    except OSError:
        return None
    if not serial and len(free) >= 2:
        return free, None
    # One profile: the first that is free at acquisition (the full list is
    # passed so "every profile busy" is reported as such).
    return every, 1


def run_ab_simulation(
    deck_a_path: Path,
    deck_b_path: Path,
    games: int = 5,
    *,
    runner: Optional["ForgeRunner"] = None,
    fillers: Optional[list[str]] = None,
    game_format: str = "commander",
    timeout_per_game: Optional[int] = None,
    parallel: Optional[bool] = None,
    should_stop: "Optional[Callable[[], bool]]" = None,
) -> ABResult:
    """Run a head-to-head between two decks; see ``_run_ab_serial`` for how
    each game is played and scored.

    With an explicit ``runner`` the games run one after another through it,
    as they always did. With no runner (the production entry points) and
    more than one free Forge profile, the games are split over the free
    profiles by ``run_ab_parallel``: same scoring, same ``ABResult`` fields,
    one locked profile per worker. ``parallel=False`` (or
    ``COMMANDER_BUILDER_AB_SERIAL=1``) plays the games one after another
    in one locked free profile; see ``_parallel_ab_profiles``.

    Never raises: every failure lands in the returned ABResult.

    ``should_stop`` is asked before every game after the first; when it
    returns True the batch ends there with the games played so far (a
    short ``done`` row, ``stopped_by_request`` True).

    The deck files are read from ``deck_a_path``'s folder (fillers too):
    Forge is pointed there when it is not the profile's own deck folder.

    A run in which Forge refused to load a card of deck A or B (an
    "unsupported card" line) comes back ``failed``: it is not comparable.

    A compared deck holding a card line Forge would drop (a double-faced
    card written "Front // Back") fails here, before any game, with the
    repair command in ``error`` (2026-12-28, ``forge_names``).
    """
    refused = _refuse_dropped_names(deck_a_path, deck_b_path, games, fillers)
    if refused is not None:
        return refused
    result = _run_ab_checked(
        deck_a_path, deck_b_path, games, runner=runner, fillers=fillers,
        game_format=game_format, timeout_per_game=timeout_per_game,
        parallel=parallel, should_stop=should_stop,
    )
    from .forge_names import unsupported_lines
    for line in unsupported_lines(result.unsupported_cards):
        print(line, flush=True)
    return result


def _refuse_dropped_names(deck_a_path: Path, deck_b_path: Path, games: int,
                          fillers: Optional[list[str]]) -> Optional[ABResult]:
    """A failed ABResult when deck A or B holds a name Forge would drop,
    else None. Filler decks are only warned about. Never raises."""
    from . import forge_names
    try:
        deck_dir = Path(deck_a_path).parent
        forge_names.check_sim_decks(
            [deck_a_path, deck_b_path],
            [deck_dir / name for name in (fillers or [])],
        )
    except forge_names.ForgeNameError as exc:
        failed = ABResult(deck_a=Path(deck_a_path).name,
                          deck_b=Path(deck_b_path).name,
                          status=_AB_STATUS_FAILED, games_requested=games)
        failed.error = str(exc)
        print(f"ERROR: {exc}", flush=True)
        return failed
    except Exception:  # noqa: BLE001 - a check must never sink a sim
        return None
    return None


def _run_ab_checked(
    deck_a_path: Path,
    deck_b_path: Path,
    games: int,
    *,
    runner: Optional["ForgeRunner"],
    fillers: Optional[list[str]],
    game_format: str,
    timeout_per_game: Optional[int],
    parallel: Optional[bool],
    should_stop: "Optional[Callable[[], bool]]" = None,
) -> ABResult:
    """``run_ab_simulation`` after its name check."""
    stop_kw = {"should_stop": should_stop} if should_stop is not None else {}
    locks: "list[ProfileLock]" = []
    if runner is None:
        plan = _parallel_ab_profiles(games, fillers, game_format, parallel)
        if plan is not None:
            profiles, workers = plan
            try:
                return run_ab_parallel(
                    deck_a_path, deck_b_path, games,
                    fillers=fillers, game_format=game_format,
                    timeout_per_game=timeout_per_game, profiles=profiles,
                    max_workers=workers, _sim_fn=_run_ab_serial, **stop_kw,
                )
            except Exception as exc:  # noqa: BLE001 - never raise from background
                failed = ABResult(deck_a=deck_a_path.name, deck_b=deck_b_path.name,
                                  status=_AB_STATUS_FAILED, games_requested=games)
                failed.error = f"{type(exc).__name__}: {exc}"
                return failed
        # Not one of the vendor/forge* profiles (a jar override outside
        # vendor): the games run in the located runner's own folder. Lock
        # THAT folder, as compare() and run_match do, so a second run
        # cannot start a JVM in it (2026-12-30; it used to run unlocked).
        if not (game_format == "commander"
                and (fillers is None or len(fillers) < 2)) and games >= 1:
            try:
                runner, locks = _locate_and_lock()
            except ProfileLockError as exc:
                failed = ABResult(deck_a=deck_a_path.name, deck_b=deck_b_path.name,
                                  status=_AB_STATUS_FAILED, games_requested=games)
                failed.error = str(exc)
                return failed
    try:
        return _run_ab_serial(
            deck_a_path, deck_b_path, games, runner=runner, fillers=fillers,
            game_format=game_format, timeout_per_game=timeout_per_game,
            **stop_kw,
        )
    finally:
        release_profile_pool(locks)


def _locate_and_lock() -> "tuple[Optional[ForgeRunner], list[ProfileLock]]":
    """The located runner with its folder locked: ``(runner, locks)``.
    ``(None, [])`` when Forge cannot be located (the caller's serial path
    reports that). Raises ``ProfileLockError`` when another run holds the
    folder. A stand-in with no ``forge_dir`` gets no lock."""
    from . import forge_runner as _fr

    try:
        located = _fr.ForgeRunner.locate()
    except Exception:  # noqa: BLE001 - reported by the serial path
        return None, []
    usable, locks = _lock_runner_pool([located])
    return usable[0], locks


def _run_ab_serial(
    deck_a_path: Path,
    deck_b_path: Path,
    games: int = 5,
    *,
    runner: Optional["ForgeRunner"] = None,
    fillers: Optional[list[str]] = None,
    game_format: str = "commander",
    timeout_per_game: Optional[int] = None,
    should_stop: "Optional[Callable[[], bool]]" = None,
) -> ABResult:
    """Run a 5-game (configurable) head-to-head between two decks.

    Alternates seat order across games — game 1 puts ``deck_a`` in
    seat 1, game 2 puts ``deck_b`` in seat 1, … — so first-player
    advantage is balanced over an even number of games.

    Commander format expects a 4-player pod, so the caller must supply
    two filler deck filenames (already present in the Forge userdata
    commander/ directory). The harness skips with status='skipped'
    when fewer than 2 fillers are supplied; same for when ForgeRunner
    can't be located on the host.

    The function never raises — every failure mode lands in the
    returned ABResult so the background worker on /api/save_iteration
    can record it on the iteration row without try/except boilerplate.
    """
    # Lazy imports so a missing optional dep in log_parser/game_analyzer
    # doesn't break ``from forge_runner import ...`` at module import
    # time. (Both are local imports, so cost is one-time per call.)
    from .log_parser import parse as _parse_sim
    from .game_analyzer import analyze as _analyze_match
    from .sim_card_use import merge_tallies as _merge_card_use
    from .sim_card_use import tally_log as _tally_card_use
    # Lazy too — forge_runner re-exports this module, so a module-level
    # import here would be circular (see module docstring).
    from .forge_runner import ForgeRunner

    result = ABResult(
        deck_a=deck_a_path.name,
        deck_b=deck_b_path.name,
        games=0,
        status=_AB_STATUS_PENDING,
    )

    # Locate Forge first — if the host doesn't have it we bail before
    # touching the runner. The save-iteration HTTP response shouldn't
    # care whether Forge is reachable; the worker logs the skip and
    # the UI surfaces 'skipped' in the status pill.
    if runner is None:
        try:
            runner = ForgeRunner.locate()
        except (FileNotFoundError, OSError) as exc:
            result.status = _AB_STATUS_SKIPPED
            result.error = f"Forge not available: {exc}"
            return result

    if deck_a_path.name == deck_b_path.name:
        # Seats are found by file name: two decks with one name would
        # both be seat A and every win would go to deck A.
        result.status = _AB_STATUS_FAILED
        result.error = (f"deck A and deck B have the same file name "
                        f"({deck_a_path.name}); an A/B needs two files")
        return result

    if game_format == "commander":
        if fillers is None or len(fillers) < 2:
            result.status = _AB_STATUS_SKIPPED
            result.error = (
                "commander A/B sim needs at least 2 filler decks "
                "(got "
                + (str(len(fillers)) if fillers is not None else "0")
                + ")"
            )
            return result
        filler_a = fillers[0]
        filler_b = fillers[1]

    a_turns: list[int] = []
    b_turns: list[int] = []
    started = time.monotonic()
    result.games_requested = games
    try:
        per_game_timeout = _per_game_timeout(timeout_per_game)
    except ValueError as exc:
        result.status = _AB_STATUS_FAILED
        result.error = str(exc)
        return result
    deck_dir = Path(deck_a_path).parent
    dir_kw = _deck_dir_kwargs(runner, deck_dir, game_format)
    result.status = _AB_STATUS_RUNNING
    timeout_notes: list[str] = []
    consecutive_timeouts = 0

    for i in range(games):
        if should_stop is not None and i > 0 and _asked_to_stop(should_stop):
            result.stopped_by_request = True
            timeout_notes.append(
                f"stopped on request after {result.games} of {games} games")
            break
        # Alternate seat order — even iters: A first; odd iters: B first.
        # The filler pair stays in seats 3+4 in both cases; only the
        # head-to-head pair flips.
        if game_format == "commander":
            if i % 2 == 0:
                order = [deck_a_path.name, deck_b_path.name, filler_a, filler_b]
            else:
                order = [deck_b_path.name, deck_a_path.name, filler_a, filler_b]
        else:
            order = (
                [deck_a_path.name, deck_b_path.name]
                if i % 2 == 0
                else [deck_b_path.name, deck_a_path.name]
            )
        result.seat_orders.append(order)

        try:
            sim = runner.run(
                deck_filenames=order,
                num_games=1,
                game_format=game_format,
                timeout_sec=per_game_timeout,
                # Streaming capture: the timeout salvage below reads
                # sim.stdout for the last Turn line, which the blocking
                # path loses when the timed-out process is killed.
                keep_partial_output=True,
                **dir_kw,
            )
        except Exception as exc:  # noqa: BLE001 — never raise from background
            result.status = _AB_STATUS_FAILED
            result.error = f"{type(exc).__name__}: {exc}"
            result.duration_sec = (time.monotonic() - started)
            return result

        # Seat attribution is unambiguous: we built `order`, and Forge seats
        # decks in command-line order (Ai(1)=order[0]). Deck A and deck B
        # frequently share the same internal `Name=` field, so we must NEVER
        # attribute by name — seat only.
        seat_a = order.index(deck_a_path.name) + 1
        seat_b = order.index(deck_b_path.name) + 1

        # TIMEOUT SALVAGE (operator verdict-scoring policy point 2). A single
        # game hitting the per-game wall timeout is almost always a combo loop
        # or AI hang, not a Forge crash. Rather than discarding the whole
        # batch, credit the looping game to the ACTIVE player (the seat in the
        # last "Turn:" line). Games tallied earlier in the loop are kept.
        # 2026-12-28: the batch then GOES ON with the next game (each game
        # is its own JVM, so nothing of the hung one carries over); it
        # stops only after _AB_MAX_CONSECUTIVE_TIMEOUTS timeouts in a row.
        if sim.timed_out:
            active_seat = _last_active_seat(sim.stdout)
            # Counted as its own outcome whoever (if anyone) is credited.
            result.timeouts += 1
            if active_seat == seat_a:
                result.wins_a += 1
                result.timeout_wins_a += 1
                note = f"loop at game {i + 1} credited to active seat {active_seat}"
            elif active_seat == seat_b:
                result.wins_b += 1
                result.timeout_wins_b += 1
                note = f"loop at game {i + 1} credited to active seat {active_seat}"
            elif active_seat is not None:
                note = (
                    f"loop at game {i + 1} credited to filler seat {active_seat} "
                    f"(neither A nor B)"
                )
            else:
                note = f"loop at game {i + 1} credited to none (no Turn line found)"
            result.games = i + 1
            timeout_notes.append(note)
            consecutive_timeouts += 1
            if consecutive_timeouts >= _AB_MAX_CONSECUTIVE_TIMEOUTS:
                result.stopped_on_timeouts = result.games < games
                if result.stopped_on_timeouts:
                    timeout_notes.append(_timeout_stop_note(
                        consecutive_timeouts, result.games, games))
                break
            # The salvaged win credited above has NO end_turn (which is why
            # parallel recombination weights by turn samples, not wins).
            continue
        consecutive_timeouts = 0

        # Treat any non-zero exit OR captured (non-timeout) error as a genuine
        # failure for the batch — a real Forge crash / NPE is not a loop, so
        # don't salvage it; the dashboard banner is more useful with "failed
        # at game 2/5" than a noisy 1-of-5 partial.
        if sim.error or (sim.returncode is not None and sim.returncode != 0):
            result.status = _AB_STATUS_FAILED
            result.error = sim.error or f"Forge exited with code {sim.returncode}"
            result.duration_sec = (time.monotonic() - started)
            return result

        parsed = _parse_sim(sim.stdout)
        match = _analyze_match(sim.stdout)
        if not parsed.games_completed:
            # Forge ended by itself and played nothing (a deck it could
            # not load): a failure, never "done, 0-0".
            result.status = _AB_STATUS_FAILED
            result.error = _no_game_reason(sim)
            result.duration_sec = (time.monotonic() - started)
            return result
        if parsed.unsupported_cards:
            # Forge loaded a deck WITHOUT these cards: keep which and whose.
            from . import forge_names as _fn
            result.unsupported_cards = _fn.merge_unsupported(
                result.unsupported_cards,
                _fn.unsupported_report(
                    parsed.unsupported_cards,
                    [deck_a_path, deck_b_path,
                     *[deck_dir / name for name in (fillers or [])]],
                    compared=[Path(deck_a_path).name, Path(deck_b_path).name],
                ),
            )
            not_comparable = _not_comparable_error(result.unsupported_cards)
            if not_comparable:
                # Deck A or B was played without one of its cards: the
                # games measured another list. Stop; nothing is scored.
                result.status = _AB_STATUS_FAILED
                result.error = not_comparable
                result.games = i + 1
                result.duration_sec = (time.monotonic() - started)
                return result

        # What the NEW list drew / cast / activated this game, by SEAT for
        # the same reason as the wins (sim_card_use; never raises, None
        # when the output holds no game log).
        result.card_use_b = _merge_card_use(
            result.card_use_b, _tally_card_use(sim.stdout, seat_b))

        # Forge's own clock stopped this game ("Stopping slow match as
        # draw"). Counted as its own outcome. log_parser has already taken
        # the win Forge names for such a game out of deck_results, and
        # game_analyzer reports it as a draw, so the only way it can still
        # reach wins_a/wins_b is the life-leader policy below.
        result.clock_draws += parsed.clock_draws
        # A game that crashed inside Forge, and a true draw: no result,
        # no credit (log_parser / game_analyzer leave both without a
        # winner, so nothing below counts them).
        result.crashed_games += parsed.crashed_games
        result.true_draws += parsed.true_draws

        # Attribute wins by SEAT (see seat_a/seat_b above). log_parser's
        # deck_results carry the decisive per-seat wins.
        for d in parsed.deck_results:
            if d.seat == seat_a:
                result.wins_a += d.wins
            elif d.seat == seat_b:
                result.wins_b += d.wins

        # DRAW -> life/board leader (operator verdict-scoring policy point 1).
        # log_parser credits no seat for a turn-cap draw. game_analyzer now
        # resolves such draws to the unique highest-ending_life seat; credit
        # that seat as a win too so a draw won by deck_a's seat counts as a
        # deck_a win. Only games that are is_draw AND have a resolved leader
        # are added here (decisive games are already counted above).
        for g in match.games:
            if not g.is_draw or g.resolved_winner_seat is None:
                continue
            if g.resolved_winner_seat == seat_a:
                result.wins_a += 1
                result.clock_draw_wins_a += 1
            elif g.resolved_winner_seat == seat_b:
                result.wins_b += 1
                result.clock_draw_wins_b += 1

        # Per-game turn stats — also seat-based for the same reason. Tally
        # only the games each deck actually won so avg_turns_a reflects "how
        # fast does A close out games it wins", not the average of all games.
        for g in match.games:
            if g.end_turn is None or g.resolved_winner_seat is None:
                continue
            if g.resolved_winner_seat == seat_a:
                a_turns.append(g.end_turn)
            elif g.resolved_winner_seat == seat_b:
                b_turns.append(g.end_turn)

        result.games = i + 1

    if a_turns:
        result.avg_turns_a = round(sum(a_turns) / len(a_turns), 2)
    if b_turns:
        result.avg_turns_b = round(sum(b_turns) / len(b_turns), 2)
    result.turn_samples_a = len(a_turns)
    result.turn_samples_b = len(b_turns)
    result.status = _AB_STATUS_DONE
    if timeout_notes:
        result.error = "; ".join(timeout_notes)
    result.duration_sec = round((time.monotonic() - started), 2)
    return result


# ---------------------------------------------------------------------------
# Gauntlet simulation harness — ONE test deck vs a FIXED 3-deck gauntlet.
#
# run_ab_simulation seats the two decks under comparison in the SAME pod, so
# they race/target each other and the other two seats are random fillers — the
# "field" is neither controlled nor isolated from the comparison. This harness
# instead seats a single test deck against three FIXED gauntlet decks. To
# compare v1 vs v2 you run each against the IDENTICAL gauntlet and diff their
# win rates: the only thing that changes between the two runs is the deck under
# test, so the delta attributes cleanly to the deck edit (no cannibalization).
# Baseline win rate for a fair 4-player pod is 25%.
# ---------------------------------------------------------------------------


@dataclass
class GauntletResult:
    """One test deck played N games against a fixed 3-deck gauntlet.

    - ``wins``   — games the TEST seat won (decisive + timeout-salvage credited
      to its seat + turn-cap draws resolved to its seat as life leader).
    - ``losses`` — games a GAUNTLET seat won by the same three rules.
    - ``draws``  — games with no resolved winner (true turn-cap draw).

    wins + losses + draws == games for a ``done`` result, and also for a
    ``loop_unattributed`` one: when a looping game times out with no seat
    attributable from the partial stdout (Forge only prints the game log
    after a game completes), the hung game is EXCLUDED from every tally and
    the batch ends early with the completed games kept — an honest short row.
    """
    test_deck: str = ""
    gauntlet: list[str] = field(default_factory=list)
    games: int = 0
    wins: int = 0
    losses: int = 0
    draws: int = 0
    avg_turns_win: float = 0.0
    status: str = _AB_STATUS_PENDING
    error: Optional[str] = None
    duration_sec: float = 0.0
    seat_orders: list[list[str]] = field(default_factory=list)
    # Same draw-resolution policy label as ABResult — this harness also
    # resolves turn-cap draws to the surviving life leader ('draws' here
    # only counts games with NO resolvable leader). Label only.
    draw_policy: str = "resolve_survivor_leader"
    # No-result accounting (2026-12-26, see sim_outcomes). ADDITIVE: wins /
    # losses / draws keep their meaning; these say how many of them were a
    # timeout or a Forge clock draw rather than a played-out result.
    #   timeouts           games killed by the per-game wall timeout
    #   timeout_wins/losses of those, credited to the test seat / a
    #                      gauntlet seat (the active seat)
    #   timeouts_excluded  of those, not attributable to a seat and left
    #                      OUT of ``games`` (status loop_unattributed)
    #   clock_draws        games Forge's own clock stopped
    #   clock_draw_wins/losses of those, credited to the test seat / a
    #                      gauntlet seat as the life leader (the rest are
    #                      in ``draws``)
    timeouts: int = 0
    timeout_wins: int = 0
    timeout_losses: int = 0
    timeouts_excluded: int = 0
    clock_draws: int = 0
    clock_draw_wins: int = 0
    clock_draw_losses: int = 0
    timeout_policy: str = "credit_active_seat"
    # 2026-12-28, ADDITIVE (same change as ABResult): a timed-out game no
    # longer ends the batch, so ``timeouts`` / ``timeouts_excluded`` can
    # exceed 1 and a row with timeouts can be full length. ``games`` keeps
    # its meaning (games in wins + losses + draws; an excluded timeout is
    # not one of them). ``games_requested`` is how many were asked for
    # (0 = not recorded), ``stopped_on_timeouts`` is True when
    # ``_AB_MAX_CONSECUTIVE_TIMEOUTS`` timeouts in a row cut the batch.
    games_requested: int = 0
    stopped_on_timeouts: bool = False
    # WORKING DATA: per-card use of the TEST deck over the games that left
    # a game log (2026-12-26, see sim_card_use; same shape and meaning as
    # ``ABResult.card_use_b``). A gauntlet run holds one deck, so there is
    # no swap here: the caller that knows the base list (soak_pool's v2
    # rows) turns this into an ``added_card_use`` block. None when no game
    # left a log.
    card_use: Optional[dict] = None
    # 2026-12-30, ADDITIVE (same meaning as on ABResult).
    #   unsupported_cards  cards Forge refused to load, one dict per card
    #                      ({"card", "decks", "compared": True when the
    #                      TEST deck lists it}); a run with a compared
    #                      entry is ``failed`` (not comparable)
    #   crashed_games / true_draws  games with no result (inside ``draws``)
    #   stopped_by_request  a ``should_stop`` hook ended the batch
    unsupported_cards: list[dict] = field(default_factory=list)
    crashed_games: int = 0
    true_draws: int = 0
    stopped_by_request: bool = False


def _asked_to_stop(should_stop) -> bool:
    try:
        return bool(should_stop())
    except Exception:  # noqa: BLE001 - a broken hook must not end a batch
        return False


def run_gauntlet_simulation(
    test_deck_path: Path,
    gauntlet_filenames: "list[str]",
    games: int = 40,
    *,
    game_format: str = "commander",
    runner: "Optional[ForgeRunner]" = None,
    timeout_per_game: "Optional[int]" = None,
    should_stop: "Optional[Callable[[], bool]]" = None,
) -> GauntletResult:
    """Run ``games`` 4-player pods of ``test_deck`` vs a fixed gauntlet.

    With no ``runner`` the located runner's folder is locked for the run
    (released on every exit); when another run holds it the result is
    ``failed`` with the "all locked" message. ``should_stop`` is asked
    before every game after the first (see ``run_ab_simulation``).
    """
    locks: "list[ProfileLock]" = []
    if runner is None:
        try:
            runner, locks = _locate_and_lock()
        except ProfileLockError as exc:
            return GauntletResult(
                test_deck=test_deck_path.name, gauntlet=list(gauntlet_filenames),
                status=_AB_STATUS_FAILED, error=str(exc), games_requested=games)
    try:
        return _run_gauntlet(
            test_deck_path, gauntlet_filenames, games, game_format=game_format,
            runner=runner, timeout_per_game=timeout_per_game,
            should_stop=should_stop)
    finally:
        release_profile_pool(locks)


def _run_gauntlet(
    test_deck_path: Path,
    gauntlet_filenames: "list[str]",
    games: int = 40,
    *,
    game_format: str = "commander",
    runner: "Optional[ForgeRunner]" = None,
    timeout_per_game: "Optional[int]" = None,
    should_stop: "Optional[Callable[[], bool]]" = None,
) -> GauntletResult:
    """``run_gauntlet_simulation`` once the runner's folder is locked.

    ``gauntlet_filenames`` are three deck *filenames* already present in the
    Forge userdata commander/ dir. The test deck is rotated through all four
    seats across games (seat = i % 4 + 1) to cancel turn-order advantage; the
    gauntlet decks fill the remaining seats in fixed order.

    Per-game resolution mirrors run_ab_simulation exactly — timeout salvage to
    the active seat, genuine crash -> failed, decisive win by seat, turn-cap
    draw resolved to the highest-ending-life seat — but tallies from the single
    test seat's point of view. Never raises; failures land in the result.
    """
    from .log_parser import parse as _parse_sim
    from .game_analyzer import analyze as _analyze_match
    from .sim_card_use import merge_tallies as _merge_card_use
    from .sim_card_use import tally_log as _tally_card_use
    # Lazy too — forge_runner re-exports this module, so a module-level
    # import here would be circular (see module docstring).
    from .forge_runner import ForgeRunner

    result = GauntletResult(
        test_deck=test_deck_path.name,
        gauntlet=list(gauntlet_filenames),
        status=_AB_STATUS_PENDING,
    )

    if game_format == "commander" and len(gauntlet_filenames) != 3:
        result.status = _AB_STATUS_SKIPPED
        result.error = (
            f"commander gauntlet sim needs exactly 3 gauntlet decks "
            f"(got {len(gauntlet_filenames)})"
        )
        return result

    # A test deck holding a card line Forge would drop (a double-faced
    # card written "Front // Back") fails here, before any game; gauntlet
    # decks are only warned about (2026-12-28, forge_names).
    from . import forge_names as _fn
    try:
        _deck_dir = Path(test_deck_path).parent
        _fn.check_sim_decks(
            [test_deck_path], [_deck_dir / name for name in gauntlet_filenames])
    except _fn.ForgeNameError as exc:
        result.status = _AB_STATUS_FAILED
        result.error = str(exc)
        print(f"ERROR: {exc}", flush=True)
        return result
    except Exception:  # noqa: BLE001 - a check must never sink a sim
        pass

    if runner is None:
        try:
            runner = ForgeRunner.locate()
        except (FileNotFoundError, OSError) as exc:
            result.status = _AB_STATUS_SKIPPED
            result.error = f"Forge not available: {exc}"
            return result

    win_turns: list[int] = []
    started = time.monotonic()
    result.games_requested = games
    try:
        per_game_timeout = _per_game_timeout(timeout_per_game)
    except ValueError as exc:
        result.status = _AB_STATUS_FAILED
        result.error = str(exc)
        return result
    deck_dir = Path(test_deck_path).parent
    dir_kw = _deck_dir_kwargs(runner, deck_dir, game_format)
    result.status = _AB_STATUS_RUNNING
    timeout_notes: list[str] = []
    consecutive_timeouts = 0

    for i in range(games):
        if should_stop is not None and i > 0 and _asked_to_stop(should_stop):
            result.stopped_by_request = True
            timeout_notes.append(
                f"stopped on request after {i} of {games} games")
            break
        # Rotate the test deck through all four seats over every 4 games.
        seat_idx = i % 4
        order = list(gauntlet_filenames)
        order.insert(seat_idx, test_deck_path.name)
        result.seat_orders.append(order)
        test_seat = seat_idx + 1

        try:
            sim = runner.run(
                deck_filenames=order,
                num_games=1,
                game_format=game_format,
                timeout_sec=per_game_timeout,
                # Streaming capture — same reason as run_ab_simulation: the
                # salvage path needs the pre-kill stdout for seat attribution.
                keep_partial_output=True,
                **dir_kw,
            )
        except Exception as exc:  # noqa: BLE001 — never raise from a worker
            result.status = _AB_STATUS_FAILED
            result.error = f"{type(exc).__name__}: {exc}"
            result.duration_sec = (time.monotonic() - started)
            return result

        # TIMEOUT SALVAGE (same policy as run_ab_simulation): credit the
        # looping game to the active seat — win if that's the test seat, loss
        # if it's a gauntlet seat. When NO Turn line is present in the partial
        # stdout there is no seat to credit: Forge's SimulateMatch prints the
        # game log only after a game completes, so a hung game leaves nothing
        # to attribute (see _AB_STATUS_LOOP_UNATTRIBUTED). The old behavior
        # counted that unattributable game as a DRAW and reported "credited to
        # active seat None" — a misleading error on a phantom game. Now the
        # hung game is excluded entirely and the row is an honest short
        # 'loop_unattributed' row with the completed games kept.
        # 2026-12-28: the batch then GOES ON with the next game (each game
        # is its own JVM); it stops only after
        # _AB_MAX_CONSECUTIVE_TIMEOUTS timeouts in a row.
        if sim.timed_out:
            active_seat = _last_active_seat(sim.stdout)
            result.timeouts += 1
            if active_seat is None:
                result.timeouts_excluded += 1
                timeout_notes.append(
                    f"loop at game {i + 1}: no seat attributable from partial "
                    f"stdout (Forge prints the game log only after a game "
                    f"completes); kept {result.games} completed games"
                )
            else:
                if active_seat == test_seat:
                    result.wins += 1
                    result.timeout_wins += 1
                else:
                    result.losses += 1
                    result.timeout_losses += 1
                result.games += 1
                timeout_notes.append(
                    f"loop at game {i + 1} credited to active seat {active_seat}"
                )
            consecutive_timeouts += 1
            if consecutive_timeouts >= _AB_MAX_CONSECUTIVE_TIMEOUTS:
                result.stopped_on_timeouts = i + 1 < games
                if result.stopped_on_timeouts:
                    timeout_notes.append(_timeout_stop_note(
                        consecutive_timeouts, i + 1, games))
                break
            continue
        consecutive_timeouts = 0

        if sim.error or (sim.returncode is not None and sim.returncode != 0):
            result.status = _AB_STATUS_FAILED
            result.error = sim.error or f"Forge exited with code {sim.returncode}"
            result.duration_sec = (time.monotonic() - started)
            return result

        parsed = _parse_sim(sim.stdout)
        match = _analyze_match(sim.stdout)
        if not parsed.games_completed:
            # Forge ended by itself and played nothing (a deck it could
            # not load): a failure, never a draw.
            result.status = _AB_STATUS_FAILED
            result.error = _no_game_reason(sim)
            result.duration_sec = (time.monotonic() - started)
            return result
        if parsed.unsupported_cards:
            result.unsupported_cards = _fn.merge_unsupported(
                result.unsupported_cards,
                _fn.unsupported_report(
                    parsed.unsupported_cards,
                    [test_deck_path,
                     *[deck_dir / name for name in gauntlet_filenames]],
                    compared=[Path(test_deck_path).name],
                ),
            )
            not_comparable = _not_comparable_error(result.unsupported_cards)
            if not_comparable:
                result.status = _AB_STATUS_FAILED
                result.error = not_comparable
                result.duration_sec = (time.monotonic() - started)
                print(f"ERROR: {not_comparable}", flush=True)
                return result
        result.crashed_games += parsed.crashed_games
        result.true_draws += parsed.true_draws
        # Which cards the test deck cast in this game, by seat (never
        # raises; None when the output holds no game log). A timed-out
        # game returned above and adds nothing, as in run_ab_simulation.
        result.card_use = _merge_card_use(
            result.card_use, _tally_card_use(sim.stdout, test_seat))

        # Decisive winner: log_parser credits the winning seat with d.wins (==1
        # in a 1-game sim). Attribute by SEAT, never by name.
        resolved_seat = None
        end_turn = None
        clock_draw = parsed.clock_draws > 0
        if clock_draw:
            result.clock_draws += 1
        for d in parsed.deck_results:
            if d.wins:
                resolved_seat = d.seat
                break
        if resolved_seat is None:
            # No decisive win -> resolve a turn-cap draw to the life leader.
            for g in match.games:
                if g.is_draw and g.resolved_winner_seat is not None:
                    resolved_seat = g.resolved_winner_seat
                    end_turn = g.end_turn
                    break
        else:
            for g in match.games:
                if g.resolved_winner_seat == resolved_seat:
                    end_turn = g.end_turn
                    break

        if resolved_seat == test_seat:
            result.wins += 1
            if clock_draw:
                result.clock_draw_wins += 1
            if end_turn is not None:
                win_turns.append(end_turn)
        elif resolved_seat is not None:
            result.losses += 1
            if clock_draw:
                result.clock_draw_losses += 1
        else:
            result.draws += 1

        result.games += 1

    if win_turns:
        result.avg_turns_win = round(sum(win_turns) / len(win_turns), 2)
    # A batch that left a timed-out game out of every tally is a SHORT row
    # (games < games run): same status as before for that case.
    result.status = (_AB_STATUS_LOOP_UNATTRIBUTED if result.timeouts_excluded
                     else _AB_STATUS_DONE)
    if timeout_notes:
        result.error = "; ".join(timeout_notes)
    result.duration_sec = round((time.monotonic() - started), 2)
    return result


# ---------------------------------------------------------------------------
# CROSS-INVOCATION PROFILE LOCKING (2026-08-16)
#
# The pool orchestrators below guarantee that two chunks never share a Forge
# profile — they'd collide on the deck dir, cache and forge.log. But that
# guarantee only ever held WITHIN one invocation: the free-queue is a per-call
# local and profile discovery re-enumerates vendor/forge* every call. The web
# UI launches background sim jobs (/api/propose_swap_async), so a second web
# job — or a CLI run started while one is in flight — happily double-books the
# profile a live JVM is already writing.
#
# Fix: a per-profile ADVISORY lockfile, ``vendor/<profile>/.commander-builder
# .lock``, held for the whole duration of a run and released in a ``finally``
# on every exit path. Design notes, in the order they'll be questioned:
#
# * ATOMICITY PRIMITIVE — ``os.open(O_CREAT | O_EXCL)``. It is atomic on NTFS
#   and on every POSIX filesystem we care about, needs no third-party package,
#   and (unlike ``fcntl.flock``) EXISTS ON WINDOWS, which is this app's primary
#   desktop target. We deliberately do NOT use fcntl/msvcrt locking: those are
#   per-platform, and msvcrt's byte-range locks die with the owning handle,
#   which would make the lock invisible to a second process that merely wants
#   to *look* at whether a profile is busy.
#
# * WHY ADVISORY — nothing stops a rogue JVM from writing the profile anyway.
#   The lock coordinates OUR orchestrators with each other; that is the whole
#   double-booking failure mode we observed.
#
# * STALE POLICY — mtime, not pid liveness. A JVM that is SIGKILLed (or a box
#   that loses power) leaves the lockfile behind, and a profile bricked forever
#   is worse than an occasional double-book. Any lock whose mtime is older than
#   ``_PROFILE_LOCK_STALE_SEC`` is RENAMED to a unique name (the arbitration
#   step — ``_reclaim_stale_lock``) and the profile is then re-acquired through
#   the SAME O_EXCL create, so two runs reclaiming one abandoned lock still
#   can't both win. Corrected 2026-08-20 (R2-P15): the original reclaim
#   unlinked by PATH, which made that last sentence false — the loser's unlink
#   could delete the winner's fresh lock. Releasing verifies the payload for
#   the mirror-image failure (a reclaimed holder deleting its successor's
#   lock). We chose mtime over pid-liveness checks on purpose: psutil is not a
#   hard dependency here, os.kill(pid, 0) does not exist on Windows, and raw
#   pid checks are wrong after pid reuse anyway. The pid/host/timestamp payload
#   we write is DIAGNOSTICS for a human reading the file — never the policy.
#
#   Sizing: 6h, plus a heartbeat (2026-12-28). The window used to have to
#   exceed the longest legitimate hold, sized against a 180s/game cap. The
#   Forge game clock is now 300 s (360 s wall per game), a compare pod may
#   run for games * 360 s, and a lock is held across every pod or chunk
#   that reuses the profile, so no fixed window is safely "longer than the
#   longest run": a 100-game serial test is 10h. Instead a live holder
#   refreshes its lockfile's mtime every ``_PROFILE_LOCK_REFRESH_SEC`` from
#   a daemon thread (``_LOCK_HEARTBEAT``), so a lock goes stale only once
#   its process is gone (killed JVM host, power loss), which is the case
#   the stale policy exists for. The policy itself is unchanged: mtime.
#
# * NOT RE-ENTRANT, BY DESIGN — locking lives at the profile-CHECKOUT layer
#   (run_ab_batch / run_ab_parallel / any caller building a pool), never inside
#   run_ab_simulation or run_gauntlet_simulation. If a per-sim call also
#   locked, a parallel chunk would deadlock against the pool lock its own
#   parent already holds.
#
# * UNLOCKABLE PROFILE == UNFENCED, NOT UNUSABLE — a profile dir that does not
#   exist (every offline test's fake pool) or is read-only gets a no-op lock:
#   there is no live Forge there to collide with, and an unwritable vendor dir
#   must never take the whole sim offline. The intra-invocation free-queue
#   still fences those.
# ---------------------------------------------------------------------------

#: Lockfile basename, created inside the profile dir itself so the lock travels
#: with the profile (moving/deleting the profile disposes of its lock too).
_PROFILE_LOCK_NAME = ".commander-builder.lock"

#: Locks older than this are considered abandoned and reclaimed. Generous on
#: purpose — see the STALE POLICY note above.
_PROFILE_LOCK_STALE_SEC = 6 * 60 * 60

#: How often a live holder refreshes its lockfile's mtime. Far below the
#: stale window, so a few missed beats (a suspended laptop) cost nothing.
_PROFILE_LOCK_REFRESH_SEC = 5 * 60


class ProfileLockError(RuntimeError):
    """Every Forge profile on this host is locked by another live sim.

    Raised by :func:`acquire_profile_pool` instead of queueing forever, so a
    second web job / CLI run fails FAST with an actionable message rather than
    hanging on a profile that will not free up for an hour.
    """


@dataclass
class ProfileLock:
    """A held advisory lock on one Forge profile.

    ``path`` is None for a profile we could not create a lockfile in (missing
    or read-only dir) — the lock is then a no-op that still round-trips through
    every acquire/release path so callers need no special-casing.
    """
    profile: Path
    path: Optional[Path] = None
    #: True when this lock took over an abandoned (stale) lockfile.
    reclaimed_stale: bool = False
    released: bool = False
    #: The exact bytes WE wrote into the lockfile. ``release`` compares the
    #: file against this before unlinking, so a run that outlived the stale
    #: window (and was legitimately reclaimed) can no longer delete its
    #: SUCCESSOR's lock on the way out — see the R2-P15 note on ``release``.
    payload: Optional[str] = None

    def _file_is_ours(self) -> bool:
        """Does the lockfile still carry OUR payload?

        An unreadable or EMPTY file counts as ours: ``_create_lock_file``
        creates the file first and writes the payload second, and that write
        is allowed to fail (it is diagnostics, per the module notes).
        Treating empty as foreign would leak the lock for a full stale
        window on a filesystem that refused the write. Any OTHER content
        means a different run created the file after ours was reclaimed.
        """
        if self.path is None or self.payload is None:
            return True
        try:
            body = self.path.read_text(encoding="utf-8")
        except OSError:
            return True
        return body == "" or body == self.payload

    def refresh(self) -> bool:
        """Mark the lock as still held: set the lockfile's mtime to now.

        Returns False when there is nothing left to refresh (released, a
        no-op lock, the file gone, or the file now belongs to a run that
        reclaimed it), so the heartbeat can stop tracking this lock.
        Never raises.
        """
        if self.released or self.path is None:
            return False
        if not self._file_is_ours():
            return False
        try:
            os.utime(self.path, None)
        except OSError:
            return False
        return True

    def release(self) -> None:
        """Drop the lock. Idempotent, and never raises — a release that fails
        must not mask the exception that sent us into the ``finally``.

        Round-2 review 2026-08-20 (R2-P15): this used to unlink BY PATH with
        no ownership check. A run that outlives ``_PROFILE_LOCK_STALE_SEC``
        (a wedged JVM, or a fully serial sim past the 6h window) has its lock
        reclaimed by a second run, keeps going, and its ``finally`` then
        deleted the RECLAIMER's live lock — letting a third run in and
        double-booking the profile this mechanism exists to fence. The
        payload check closes that: we only ever delete the file we wrote.
        """
        if self.released:
            return
        self.released = True
        _LOCK_HEARTBEAT.discard(self)
        if self.path is None:
            return
        if not self._file_is_ours():
            # Our lock was stale-reclaimed while we ran. The file at this path
            # belongs to the run that reclaimed it; deleting it would unfence
            # a live sim.
            return
        try:
            os.unlink(self.path)
        except OSError:
            # Already gone (stale-reclaimed by someone else), or the dir went
            # read-only mid-run. Nothing useful to do; the mtime policy will
            # clear any leftover.
            pass

    def __enter__(self) -> "ProfileLock":
        return self

    def __exit__(self, *exc) -> bool:
        self.release()
        return False


class _LockHeartbeat:
    """Keeps the lockfiles of this process's held locks fresh.

    One daemon thread for the whole process, started with the first real
    lock and ended when none is left. Daemon on purpose: when the process
    dies the beats stop and the lock ages out through the normal stale
    policy. ``refresh_all`` is the whole beat and is callable directly
    (tests do; nothing here sleeps on the test path).
    """

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._locks: "list[ProfileLock]" = []
        self._thread: "Optional[threading.Thread]" = None
        self._wake = threading.Event()

    def add(self, lock: "ProfileLock") -> None:
        if lock.path is None:
            return
        with self._mu:
            self._locks.append(lock)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="profile-lock-heartbeat", daemon=True)
                self._thread.start()

    def discard(self, lock: "ProfileLock") -> None:
        with self._mu:
            self._locks = [lk for lk in self._locks if lk is not lock]

    def tracked(self) -> "list[ProfileLock]":
        with self._mu:
            return list(self._locks)

    def refresh_all(self) -> int:
        """Refresh every tracked lock; drop the ones that are gone.
        Returns how many were refreshed."""
        alive = 0
        for lock in self.tracked():
            if lock.refresh():
                alive += 1
            else:
                self.discard(lock)
        return alive

    def _run(self) -> None:
        while True:
            self._wake.wait(_PROFILE_LOCK_REFRESH_SEC)
            self.refresh_all()
            with self._mu:
                if not self._locks:
                    self._thread = None
                    return


_LOCK_HEARTBEAT = _LockHeartbeat()


def _held_lock(profile: Path, path: Path, payload: str,
               reclaimed_stale: bool = False) -> "ProfileLock":
    """A real (file-backed) lock we just created, with its heartbeat on."""
    lock = ProfileLock(profile=profile, path=path, payload=payload,
                       reclaimed_stale=reclaimed_stale)
    _LOCK_HEARTBEAT.add(lock)
    return lock


def _profile_lock_path(profile: "Path | str") -> Path:
    """Path of ``profile``'s advisory lockfile (may not exist)."""
    return Path(profile) / _PROFILE_LOCK_NAME


def _lock_payload() -> str:
    """Diagnostics written INSIDE the lockfile — for a human, never for STALE
    policy (that stays mtime-based; see the module notes).

    The ``lock_id`` line is the one non-diagnostic part: since 2026-08-20
    (R2-P15) ``ProfileLock.release`` compares the file against the payload it
    wrote before unlinking, and pid+host+second is NOT unique — the same
    process reclaiming a lock inside the same second would produce identical
    bytes and could then delete its successor's file, which is the exact bug
    the check exists to stop. A uuid4 makes each acquisition distinguishable.
    """
    return (
        f"pid={os.getpid()}\n"
        f"host={socket.gethostname()}\n"
        f"lock_id={uuid.uuid4().hex}\n"
        f"acquired_at={time.strftime('%Y-%m-%dT%H:%M:%S')}\n"
        f"acquired_epoch={time.time():.0f}\n"
    )


def _create_lock_file(
    lock_path: Path, payload: "Optional[str]" = None,
) -> "Optional[bool]":
    """Atomically create ``lock_path``, writing ``payload`` into it.

    Returns True when WE created it, False when it already existed (busy), and
    None when lockfiles are unusable at this path at all (dir missing,
    read-only, exotic FS) — the caller treats that as "unfenced but usable".

    ``payload`` defaults to a freshly generated one; callers that need to
    REMEMBER what they wrote (so ``ProfileLock.release`` can verify ownership
    — R2-P15) generate it themselves and pass it in.
    """
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    except OSError:
        return None
    try:
        os.write(fd, (payload or _lock_payload()).encode("utf-8"))
    except OSError:  # noqa: BLE001 — payload is diagnostics; the lock is the file
        pass
    finally:
        os.close(fd)
    return True


def _reclaim_stale_lock(
    lock_path: Path, *, stale_after: float = _PROFILE_LOCK_STALE_SEC,
) -> bool:
    """Take the abandoned lockfile at ``lock_path`` out of the way, atomically.

    Returns True when THIS caller removed a genuinely stale lock (the path is
    now the O_EXCL create's problem), False when it did not — because another
    reclaimer got there first, or because the file turned out to be live.

    Round-2 review 2026-08-20 (R2-P15). The old reclaim was
    ``stat -> os.unlink(lock_path) -> create``, which is a TOCTOU: unlink
    targets a PATH, not the specific stale file, so the interleaving
    ``A:stat, B:stat, A:unlink, A:create, B:unlink, B:create`` has B deleting
    A's FRESH lock and both runs believing they own the profile. The
    docstring's "exactly one of them wins" was false for that ordering.

    The arbitration primitive here is ``os.rename`` to a UNIQUE name: only
    one caller can rename a given file away, and the loser's rename fails
    with ENOENT instead of silently destroying the winner's new lock. Two
    checks make it safe end to end:

    1. After the rename we re-stat what we actually got. If it is FRESH, we
       renamed a live lock created between our stat and our rename — so we
       put it back (see ``_restore_lock``) and report failure.
    2. The caller still treats the following O_EXCL create as the real
       arbiter, exactly as before: winning the rename is permission to try,
       not the lock itself.

    Never raises — a failed reclaim degrades to "busy", which is the safe
    direction for a fence.
    """
    tmp = lock_path.with_name(
        f"{lock_path.name}.reclaim.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    )
    try:
        os.rename(str(lock_path), str(tmp))
    except OSError:
        # Gone, or another reclaimer renamed it first. Either way this caller
        # is not the one that cleared the path.
        return False

    age = _lock_age_sec(tmp)
    if age is None or age > stale_after or _lock_owner_is_dead(tmp):
        # Genuinely abandoned (or it vanished under us) — drop the corpse.
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return True

    # We grabbed a LIVE lock. Put it back and stand down.
    _restore_lock(tmp, lock_path)
    return False


def _restore_lock(tmp: Path, lock_path: Path) -> None:
    """Put a mistakenly-renamed live lockfile back, without clobbering.

    ``os.link`` (not ``os.replace``) on purpose: link FAILS when the
    destination exists, so if a third run has already created its own lock at
    ``lock_path`` in the microseconds we held the file, we leave that lock
    alone and discard our copy. The displaced owner is protected by the
    payload check in ``ProfileLock.release`` either way — it will decline to
    delete a file it did not write.
    """
    try:
        os.link(str(tmp), str(lock_path))
    except OSError:
        # Destination taken (a newer lock owns the path) or hardlinks are
        # unsupported here. Best effort: restore only if the path is free.
        if not lock_path.exists():
            try:
                os.rename(str(tmp), str(lock_path))
                return
            except OSError:
                pass
    try:
        os.unlink(tmp)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Dead-owner rule (2026-12-30).
#
# The stale policy above is mtime only, so after a hard kill of the app
# (its Forge children die with it through the job object) every lock it
# held stayed "live" until the 6-hour window ran out. The payload already
# records pid, host and acquisition time; they were diagnostics only. They
# now decide ONE case: a lock written on THIS host whose process is
# provably gone is stale at once. Everything else keeps the mtime rule:
#
# * no pid / host / time in the file (a lock written by an older version,
#   a half-written file), another host, or liveness that cannot be
#   determined -> mtime rule, as before;
# * pid reuse: a live process with that pid only counts as the owner when
#   it was started BEFORE the lock was acquired (the owner existed when it
#   wrote the file). A process started after the acquisition time is a
#   different program that got the number; the owner is gone. Without
#   a readable start time a live pid is taken as the owner (the safe
#   direction for a fence: busy);
# * this process's own pid is always alive (another thread here holds it).
# ---------------------------------------------------------------------------

#: Slack, in seconds, when comparing a process's start time with the
#: lock's acquisition time (clock granularity; the payload holds whole
#: seconds).
_PID_START_SLACK_SEC = 2.0


def _process_start_time(pid: int) -> "tuple[Optional[bool], Optional[float]]":
    """``(alive, start_epoch)`` for ``pid`` on this host. ``alive`` is None
    when it cannot be determined; ``start_epoch`` is None when unknown."""
    try:
        import psutil  # soft dependency (soak_pool uses it)
    except Exception:  # noqa: BLE001
        psutil = None
    if psutil is not None:
        try:
            proc = psutil.Process(pid)
            return True, float(proc.create_time())
        except psutil.NoSuchProcess:
            return False, None
        except Exception:  # noqa: BLE001 - access denied etc.: it exists
            try:
                return (True if psutil.pid_exists(pid) else False), None
            except Exception:  # noqa: BLE001
                return None, None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL,
                                             wintypes.DWORD)
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
            if not handle:
                err = ctypes.get_last_error()
                if err == 87:      # ERROR_INVALID_PARAMETER: no such pid
                    return False, None
                if err == 5:       # ERROR_ACCESS_DENIED: it exists
                    return True, None
                return None, None
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return None, None
                if code.value != 259:  # STILL_ACTIVE
                    return False, None
                created, exited, kern, user = (
                    wintypes.FILETIME(), wintypes.FILETIME(),
                    wintypes.FILETIME(), wintypes.FILETIME())
                start = None
                if kernel32.GetProcessTimes(
                        handle, ctypes.byref(created), ctypes.byref(exited),
                        ctypes.byref(kern), ctypes.byref(user)):
                    ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
                    start = ticks / 1e7 - 11644473600.0
                return True, start
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return None, None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False, None
    except PermissionError:
        return True, None
    except Exception:  # noqa: BLE001
        return None, None
    return True, _procfs_start_time(pid)


def _procfs_start_time(pid: int) -> Optional[float]:
    """Start time (epoch seconds) of ``pid`` from Linux ``/proc``, or None.

    Field 22 of ``/proc/<pid>/stat`` is the start time in clock ticks
    since boot; ``btime`` in ``/proc/stat`` is the boot time. The command
    name (field 2) may hold spaces and parentheses, so the fields are
    counted from the last ``)``."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8",
                                                    errors="replace")
        after_comm = stat.rsplit(")", 1)[1].split()
        ticks = int(after_comm[19])
        hz = os.sysconf("SC_CLK_TCK")
        for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "):
                return int(line.split()[1]) + ticks / hz
    except Exception:  # noqa: BLE001 - no procfs (macOS), race with exit
        return None
    return None


def _parse_lock_payload(text: str) -> dict:
    out: dict = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def _lock_owner_is_dead(lock_path: Path) -> bool:
    """True only when the lockfile names a process of THIS host that is
    provably gone (see the dead-owner rule above). Never raises; every
    doubt answers False, which leaves the mtime rule in charge."""
    try:
        fields = _parse_lock_payload(lock_path.read_text(encoding="utf-8"))
        pid = int(fields["pid"])
        host = fields["host"]
        acquired = float(fields["acquired_epoch"])
    except (OSError, KeyError, ValueError):
        return False
    if host != socket.gethostname() or pid <= 0:
        return False
    if pid == os.getpid():
        return False
    alive, started = _process_start_time(pid)
    if alive is False:
        return True
    if alive is None or started is None:
        return False
    # A live process that started after the lock was taken is not the one
    # that took it: the number was reused.
    return started > acquired + _PID_START_SLACK_SEC


def _lock_is_live(lock_path: Path, stale_after: float) -> "Optional[bool]":
    """None when there is no lockfile; True when it is held by a live run;
    False when it is stale (too old, or its owner is gone)."""
    age = _lock_age_sec(lock_path)
    if age is None:
        return None
    if age > stale_after:
        return False
    return not _lock_owner_is_dead(lock_path)


def _lock_age_sec(lock_path: Path) -> "Optional[float]":
    """Seconds since ``lock_path`` was last written, or None if it's gone."""
    try:
        return max(0.0, time.time() - lock_path.stat().st_mtime)
    except OSError:
        return None


def is_profile_locked(
    profile: "Path | str",
    *,
    stale_after: float = _PROFILE_LOCK_STALE_SEC,
) -> bool:
    """True when ``profile`` carries a LIVE (non-stale) lock.

    A cheap advisory peek for discovery/UI. It is NOT the fence — only
    :func:`_try_acquire_profile` is, since any check-then-act is racy.
    """
    return _lock_is_live(_profile_lock_path(profile), stale_after) is True


def _try_acquire_profile(
    profile: "Path | str",
    *,
    stale_after: float = _PROFILE_LOCK_STALE_SEC,
) -> "Optional[ProfileLock]":
    """Atomically take ``profile``'s lock; None when another sim holds it.

    Stale locks (mtime older than ``stale_after``) are RENAMED out of the way
    (``_reclaim_stale_lock`` — atomic arbitration between simultaneous
    reclaimers) and the profile is then re-acquired through the same O_EXCL
    create, which stays the real arbiter. Losing either step reports busy,
    which is the safe direction for a fence.
    """
    profile = Path(profile)
    if not profile.is_dir():
        # No profile dir -> no Forge instance to collide with (this is every
        # offline test's fake pool). Hand back a no-op lock.
        return ProfileLock(profile=profile, path=None)

    lock_path = _profile_lock_path(profile)
    payload = _lock_payload()
    state = _create_lock_file(lock_path, payload)
    if state is None:
        return ProfileLock(profile=profile, path=None)
    if state:
        return _held_lock(profile, lock_path, payload)

    # Busy. Stale? (Too old, or written by a process of this host that is
    # gone: see the dead-owner rule.)
    age = _lock_age_sec(lock_path)
    if age is not None and _lock_is_live(lock_path, stale_after) is not False:
        return None
    # age is None -> the holder released it between our create and our stat;
    # fall through and let the O_EXCL retry decide (it is the real arbiter).
    if age is not None and not _reclaim_stale_lock(
        lock_path, stale_after=stale_after,
    ):
        # Another reclaimer won the rename, or the lock turned out to be
        # live. Report busy rather than racing the winner: the previous code
        # retried the create here, which is how two runs could both end up
        # "holding" one profile (R2-P15).
        return None
    payload = _lock_payload()
    state = _create_lock_file(lock_path, payload)
    if state is None:
        return ProfileLock(profile=profile, path=None)
    if state:
        return _held_lock(profile, lock_path, payload,
                          reclaimed_stale=age is not None)
    return None


def _all_locked_message(
    profiles: "list[Path]",
    *,
    stale_after: float = _PROFILE_LOCK_STALE_SEC,
) -> str:
    """Actionable "everything is busy" text naming the OLDEST lock to inspect."""
    oldest_path: Optional[Path] = None
    oldest_age = -1.0
    for p in profiles:
        lp = _profile_lock_path(p)
        age = _lock_age_sec(lp)
        if age is not None and age > oldest_age:
            oldest_age, oldest_path = age, lp
    if oldest_path is None:
        where = "no lock file readable"
    else:
        where = f"oldest lock at {oldest_path} ({oldest_age / 60:.0f} min old)"
    return (
        f"{len(profiles)} Forge profile(s), all locked; another sim running? "
        f"{where}; delete if no sim is active. A running sim refreshes its "
        f"lock every {_PROFILE_LOCK_REFRESH_SEC // 60} min; locks untouched "
        f"for {stale_after / 3600:.0f}h, and locks whose process on this "
        f"PC has ended, are reclaimed automatically."
    )


def acquire_profile_pool(
    profiles: "list[Path]",
    count: Optional[int] = None,
    *,
    stale_after: float = _PROFILE_LOCK_STALE_SEC,
) -> "list[ProfileLock]":
    """Lock up to ``count`` FREE profiles from ``profiles``, in order.

    Profiles already locked by another process are skipped (busy — take the
    next free one), so a host with 12 profiles and one running sim still fans
    out across the other 11. Raises :class:`ProfileLockError` when NOTHING is
    free rather than blocking: a caller waiting on a profile that a multi-hour
    soak owns is indistinguishable from a hang.

    The returned locks are the caller's to release — always in a ``finally``.
    """
    profs = [Path(p) for p in profiles]
    if not profs:
        raise ProfileLockError(
            "no Forge profiles to lock (expected vendor/forge[, forge2..N])",
        )
    want = len(profs) if count is None else max(1, min(int(count), len(profs)))

    locked: "list[ProfileLock]" = []
    for p in profs:
        if len(locked) >= want:
            break
        lk = _try_acquire_profile(p, stale_after=stale_after)
        if lk is not None:
            locked.append(lk)
    if not locked:
        raise ProfileLockError(_all_locked_message(profs, stale_after=stale_after))
    return locked


def release_profile_pool(locks: "list[ProfileLock]") -> None:
    """Release every lock in ``locks``. Never raises (see ProfileLock.release)."""
    for lk in locks:
        lk.release()


# ---------------------------------------------------------------------------
# Concurrent A/B sims (FP-003) — run N head-to-heads across a pool of
# cwd-isolated Forge profiles, capping concurrency at the number of profiles.
# ---------------------------------------------------------------------------


@dataclass
class ABJob:
    """One head-to-head to run. ``deck_a``/``deck_b`` are deck file paths;
    ``fillers`` are the two filler deck *filenames* (commander pods need 4).
    ``games``/``game_format`` override the batch defaults per-job when set."""
    deck_a: Path
    deck_b: Path
    fillers: Optional[list[str]] = None
    games: Optional[int] = None
    game_format: Optional[str] = None


def run_ab_batch(
    jobs: "list[ABJob]",
    runners: "list[ForgeRunner]",
    *,
    games: int = 5,
    game_format: str = "commander",
    _sim_fn: "Callable[..., ABResult]" = run_ab_simulation,
) -> "list[ABResult]":
    """Run several A/B sims concurrently, one per cwd-isolated profile.

    ``runners`` is a pool of ForgeRunners, each pointing at a DISTINCT
    profile dir (see ForgeRunner.for_profile + the vendor/forge2 setup).
    Concurrency is capped at ``len(runners)`` and a runner is never handed
    to two jobs at once — that's the whole point, since two Forge instances
    in the same profile would collide on the deck dir, cache, and forge.log.

    Results are returned in the SAME ORDER as ``jobs`` (not completion
    order). Like ``run_ab_simulation``, individual jobs never raise — a
    failure lands in that job's ABResult; only a misconfigured pool (no
    runners) or a fully locked pool (ProfileLockError) raises.

    CROSS-PROCESS FENCE: the free-queue below only fences the jobs of THIS
    call, so before running anything we take each runner's profile lock (see
    the locking section above) and hold it for the whole batch. A runner whose
    profile another process already owns is dropped from the pool — the batch
    runs narrower rather than double-booking a live JVM's profile — and the
    locks are released in a ``finally`` on every exit path.

    ``_sim_fn`` is injectable so the pool logic can be unit-tested without
    Forge."""
    if not runners:
        raise ValueError("run_ab_batch needs at least one runner.")
    if not jobs:
        return []

    usable, locks = _lock_runner_pool(runners)
    try:
        free: "queue.Queue[ForgeRunner]" = queue.Queue()
        for r in usable:
            free.put(r)

        results: "list[Optional[ABResult]]" = [None] * len(jobs)

        def _do(idx: int, job: ABJob):
            runner = free.get()  # blocks until a profile is free (never, in practice,
            # since max_workers == len(usable), but keeps the invariant explicit)
            try:
                res = _sim_fn(
                    job.deck_a,
                    job.deck_b,
                    games=job.games if job.games is not None else games,
                    runner=runner,
                    fillers=job.fillers,
                    game_format=job.game_format or game_format,
                )
                results[idx] = res
            finally:
                free.put(runner)

        with ThreadPoolExecutor(max_workers=len(usable)) as ex:
            futures = [ex.submit(_do, i, job) for i, job in enumerate(jobs)]
            for f in futures:
                f.result()  # surface unexpected (non-ABResult) exceptions

        return results  # type: ignore[return-value]
    finally:
        release_profile_pool(locks)


def _lock_runner_pool(
    runners: "list[ForgeRunner]",
) -> "tuple[list[ForgeRunner], list[ProfileLock]]":
    """Take the profile lock behind every runner; drop the busy ones.

    Returns ``(usable_runners, locks)``. A runner with no ``forge_dir`` (every
    test double) is kept unfenced — there is no profile to collide over. Two
    runners pointing at the SAME profile are also deduplicated by this, since
    the second one sees our own lock and is dropped: exactly the "never hand
    one profile to two jobs" invariant, now enforced across processes too.

    Raises :class:`ProfileLockError` when every profile-bound runner is busy.
    """
    usable: "list[ForgeRunner]" = []
    locks: "list[ProfileLock]" = []
    busy: "list[Path]" = []
    try:
        for r in runners:
            forge_dir = getattr(r, "forge_dir", None)
            if forge_dir is None:
                usable.append(r)
                continue
            lk = _try_acquire_profile(forge_dir)
            if lk is None:
                busy.append(Path(forge_dir))
                continue
            locks.append(lk)
            usable.append(r)
        if not usable:
            raise ProfileLockError(_all_locked_message(busy))
    except BaseException:
        release_profile_pool(locks)
        raise
    return usable, locks


# ---------------------------------------------------------------------------
# Parallel single-matchup A/B (the "100-game commander test" speedup).
#
# run_ab_simulation runs its `games` serially in ONE Forge process per game,
# so a 100-game commander test pins a single core for ~an hour. The games are
# independent, so we can split them into chunks, run one chunk per cwd-isolated
# Forge profile concurrently, and sum the per-seat wins back into a single
# ABResult that's identical in shape to a serial run. On a box with P profiles
# and C cores this is a ~min(P, C)x wall-clock win (12 profiles here -> ~5 min).
# ---------------------------------------------------------------------------


def _discover_profiles(max_n: int = 64, *, skip_locked: bool = True) -> "list[Path]":
    """All existing cwd-isolated Forge profiles: vendor/forge, vendor/forge2..N.

    Mirrors the layout soak_pool.py relies on — vendor/forge is profile 1 and
    vendor/forge{i} (i>=2) are the extras. Only directories that actually exist
    are returned, so concurrency can never exceed the profiles on this host.

    ``skip_locked`` (default on) also hides profiles a DIFFERENT process is
    currently simulating in — see the cross-invocation locking section above.
    That keeps a second sim job from ever planning work on a busy profile;
    the acquisition in :func:`acquire_profile_pool` remains the authoritative
    fence, since any check-then-act peek is inherently racy. Pass
    ``skip_locked=False`` to enumerate the raw layout (used to tell "this host
    has no profiles at all" apart from "every profile is busy").
    """
    # Lazy — forge_runner re-exports this module (see module docstring).
    from .forge_runner import VENDOR_FORGE

    out = [VENDOR_FORGE]
    for i in range(2, max_n + 1):
        p = VENDOR_FORGE.parent / f"forge{i}"
        if p.is_dir():
            out.append(p)
    if skip_locked:
        out = [p for p in out if not is_profile_locked(p)]
    return out


def _in_profiles(forge_dir, profiles: "list[Path]") -> bool:
    """Is ``forge_dir`` one of ``profiles``? Compared as resolved paths:
    ``ForgeRunner.locate`` resolves an override jar's folder, so a
    ``vendor`` reached through a junction or a relative path would
    otherwise look like a folder outside the profiles."""
    def _norm(p) -> str:
        try:
            return os.path.normcase(str(Path(p).resolve()))
        except OSError:
            return os.path.normcase(str(p))

    target = _norm(forge_dir)
    return any(_norm(p) == target for p in profiles)


def _runner_for(profile: Path) -> "ForgeRunner":
    """ForgeRunner bound to ``profile``'s cwd (shares the located java + jar)."""
    # Lazy — forge_runner re-exports this module (see module docstring).
    from .forge_runner import ForgeRunner, VENDOR_FORGE

    return ForgeRunner.locate() if profile == VENDOR_FORGE else ForgeRunner.for_profile(profile)


def _default_max_workers() -> int:
    """Best default worker count for CPU-bound Forge sims: PHYSICAL cores.

    Benchmarked on a 12-core/24-thread Ryzen 9 3900X: 24 concurrent Forge JVMs
    finished a fixed workload no faster than 12 (293s vs 292s) because each game
    is CPU-bound and SMT/hyperthreads add ~nothing — past one JVM per physical
    core, every game just runs proportionally slower. So we cap at physical
    cores. Uses psutil (a project dependency) when present; falls back to
    logical//2 (the usual SMT ratio), then logical, when it can't be detected.
    Callers can always override with ``max_workers``.
    """
    try:
        import psutil  # project dep (soak_pool); soft-imported so the lib
        phys = psutil.cpu_count(logical=False)  # doesn't hard-require it here
        if phys:
            return phys
    except Exception:  # noqa: BLE001
        pass
    import os as _os
    logical = _os.cpu_count() or 1
    return max(1, logical // 2) if logical > 1 else 1


# ---------------------------------------------------------------------------
# Independent Forge runs over the free profiles (2026-12-28).
#
# run_match, pool_curator and meta_test each played their pods one after
# another through one runner while the other profiles sat idle. The pods
# are independent, so they are spread over the free profiles with the same
# rules as everything above: a profile is locked for as long as it is
# checked out, one worker per locked profile (never more workers than free
# profiles), and no two runs in one profile at a time.
# ---------------------------------------------------------------------------


@contextmanager
def checked_out_profile_runners(want: int, *, max_workers: Optional[int] = None):
    """Lock up to ``want`` free Forge profiles and yield one runner for each.

    The count is capped by the profiles on the host, by ``max_workers``
    (default: physical cores, see ``_default_max_workers``) and by the
    profiles no other run holds. Raises ``ProfileLockError`` when every
    profile is busy. The locks are released when the block is left, on
    every exit path."""
    # Late-bound through forge_runner (tests stub ``_runner_for`` there).
    from . import forge_runner as _fr

    profiles = _discover_profiles(skip_locked=False)
    # A jar override outside vendor/forge* makes the located runner work
    # in the jar's own folder, which is none of the profiles: locking and
    # pooling vendor/forge* would then fence the wrong folders and split
    # one job over different installs. Keep to that one runner, locked on
    # the folder it really uses (what these callers did before pooling).
    located = None
    if os.environ.get(_fr.FORGE_JAR_ENV, "").strip():
        try:
            located = _fr.ForgeRunner.locate()
        except Exception:  # noqa: BLE001 - _runner_for below reports it
            located = None
    if (isinstance(located, _fr.ForgeRunner)
            and not _in_profiles(located.forge_dir, profiles)):
        usable, own_locks = _lock_runner_pool([located])
        try:
            yield usable
        finally:
            release_profile_pool(own_locks)
        return
    cap = max(1, min(int(want), max_workers or _default_max_workers(),
                     len(profiles)))
    locks = acquire_profile_pool(profiles, cap)
    try:
        yield [_fr._runner_for(lk.profile) for lk in locks]
    finally:
        release_profile_pool(locks)


def map_over_runners(items: list, fn: "Callable", runners: list) -> list:
    """``fn(runner, item)`` for every item; results in ``items`` order.

    Each runner (one Forge profile) serves one item at a time and there is
    one worker thread per runner. With a single runner the items run one
    after another in the calling thread. An exception from ``fn`` is
    raised once every started item has finished."""
    if not runners:
        raise ValueError("map_over_runners needs at least one runner.")
    if not items:
        return []
    if len(runners) == 1 or len(items) == 1:
        return [fn(runners[0], item) for item in items]

    free: "queue.Queue" = queue.Queue()
    for r in runners:
        free.put(r)

    def _do(item):
        runner = free.get()
        try:
            return fn(runner, item)
        finally:
            free.put(runner)

    with ThreadPoolExecutor(max_workers=min(len(runners), len(items))) as ex:
        futures = [ex.submit(_do, item) for item in items]
        return [f.result() for f in futures]


@contextmanager
def profile_runner_pool(
    want: int,
    *,
    runner: "Optional[ForgeRunner]" = None,
    max_workers: Optional[int] = None,
):
    """Yield the runners a job may use, locked for the whole block.

    With an injected ``runner``: that one runner, under its profile lock
    (a runner with no ``forge_dir``, i.e. a test double, has no profile to
    lock). With none: up to ``want`` free Forge profiles (see
    ``checked_out_profile_runners``). Use with ``map_over_runners``; hold
    one pool across the stages of a job so another run cannot take the
    profiles between them."""
    if runner is not None:
        usable, locks = _lock_runner_pool([runner])
        try:
            yield usable
        finally:
            release_profile_pool(locks)
        return
    with checked_out_profile_runners(want, max_workers=max_workers) as runners:
        yield runners


def run_over_profiles(
    items: list,
    fn: "Callable",
    *,
    runner: "Optional[ForgeRunner]" = None,
    max_workers: Optional[int] = None,
) -> list:
    """``fn(runner, item)`` for every item; results in ``items`` order.

    With an injected ``runner`` every item runs through it, one after
    another, under that runner's profile lock. With no runner the items
    are spread over the free Forge profiles; on a host with one profile
    that is one locked profile and the items run one after another. See
    ``profile_runner_pool``."""
    if not items:
        return []
    with profile_runner_pool(len(items), runner=runner,
                             max_workers=max_workers) as runners:
        return map_over_runners(items, fn, runners)


def _even_chunks(total: int, parts: int) -> "list[int]":
    """Split ``total`` games into at most ``parts`` balanced, EVEN-sized chunks.

    Even sizes matter: run_ab_simulation alternates A-first/B-first by its
    internal game index, so an odd-sized chunk hands deck A one extra first-seat
    game. We split by A/B *pairs* (each pair = one A-first + one B-first game) so
    every chunk stays seat-balanced. For an odd ``total`` the single leftover
    game lands on the first chunk — an unavoidable 1-game seat skew, no worse
    than a serial odd-count run.
    """
    if total < 1:
        return []
    parts = max(1, min(parts, total))
    pairs, leftover = divmod(total, 2)  # leftover is 0 or 1
    base, extra = divmod(pairs, parts)
    sizes = [(base + (1 if k < extra else 0)) * 2 for k in range(parts)]
    if leftover:
        sizes[0] += 1
    return [s for s in sizes if s > 0]


def run_ab_parallel(
    deck_a_path: Path,
    deck_b_path: Path,
    games: int = 100,
    *,
    fillers: Optional[list[str]] = None,
    game_format: str = "commander",
    timeout_per_game: Optional[int] = None,
    max_workers: Optional[int] = None,
    profiles: "Optional[list[Path]]" = None,
    _sim_fn: "Callable[..., ABResult]" = run_ab_simulation,
    should_stop: "Optional[Callable[[], bool]]" = None,
) -> ABResult:
    """Run a single ``games``-game A/B matchup in parallel across Forge profiles.

    Drop-in faster replacement for ``run_ab_simulation`` when you want one big
    head-to-head (e.g. the 100-game commander test) to finish in wall-clock
    ``games / min(profiles, cores)`` time instead of running every game on one
    core. The games are split into even chunks (see ``_even_chunks``), each chunk
    runs as its own ``run_ab_simulation`` on a distinct cwd-isolated profile, and
    the per-seat wins / turn stats are summed back into ONE ABResult with the
    same fields a serial run would have produced.

    Auto-sizing: workers default to ``min(physical_cores, len(profiles),
    games)`` — physical, not logical, because SMT threads don't speed up these
    CPU-bound JVMs (benchmarked: 24 workers == 12 on a 12c/24t part). Pass
    ``max_workers`` to override. ``profiles`` defaults to every vendor/forge*
    profile on the host that no OTHER process is currently simulating in;
    two chunks never share a profile (they'd collide on the deck dir, cache, and
    forge.log). With a single profile this degenerates to one serial chunk.

    That last guarantee used to hold only WITHIN one invocation — a second web
    sim job or a concurrent CLI run could double-book a profile a live JVM was
    already writing. Each profile we use is now held under an advisory lockfile
    for the whole run (see the locking section above) and released in a
    ``finally``; when every profile is locked the result comes back ``failed``
    with the "all locked; oldest lock at <path> — delete if no sim is active"
    message rather than hanging.

    Like ``run_ab_simulation`` it never raises — per-chunk failures are folded
    into the aggregate ``status``/``error`` and the wins from completed chunks
    are still reported (a crash in chunk 3 doesn't discard 90 good games).
    """
    # Late-bound through forge_runner so tests that stub the runner pool via
    # monkeypatch.setattr("commander_builder.forge_runner._runner_for", ...)
    # keep working after the 2026-06-12 module split.
    from .forge_runner import _runner_for

    result = ABResult(
        deck_a=deck_a_path.name,
        deck_b=deck_b_path.name,
        games=0,
        status=_AB_STATUS_PENDING,
    )
    if games < 1:
        result.status = _AB_STATUS_SKIPPED
        result.error = "games must be >= 1"
        return result

    if profiles is None:
        profiles = _discover_profiles()
        if not profiles:
            # Discovery hides profiles another process is simulating in. Tell
            # "no Forge here" apart from "every profile is busy" — the second
            # one is an operator-actionable condition, not a missing install.
            raw = _discover_profiles(skip_locked=False)
            if raw:
                result.status = _AB_STATUS_FAILED
                result.error = _all_locked_message(raw)
                return result
    if not profiles:
        result.status = _AB_STATUS_SKIPPED
        result.error = "no Forge profiles found (expected vendor/forge[, forge2..N])"
        return result

    cap = min(_default_max_workers(), len(profiles), games)
    if max_workers is not None:
        # An explicit max_workers overrides the physical-core default but is
        # still bounded by available profiles and the game count.
        cap = max(1, min(max_workers, len(profiles), games))

    # CROSS-PROCESS FENCE — take the lock on each profile we intend to use and
    # hold it until every chunk has finished. A profile another sim owns is
    # skipped (we simply fan out narrower); if NOTHING is free we fail fast
    # with an actionable message instead of queueing behind a multi-hour soak.
    # run_ab_parallel never raises, so ProfileLockError lands in the result.
    try:
        locks = acquire_profile_pool(profiles, cap)
    except ProfileLockError as exc:
        result.status = _AB_STATUS_FAILED
        result.error = str(exc)
        return result

    try:
        held = [lk.profile for lk in locks]
        sizes = _even_chunks(games, len(held))
        parts = len(sizes)
        runners = [_runner_for(p) for p in held[:parts]]

        result.status = _AB_STATUS_RUNNING
        started = time.monotonic()

        # One chunk per runner — a dedicated profile each, so no queue/handoff
        # is needed (unlike run_ab_batch, which multiplexes many jobs over few
        # runners). Threads are fine: each chunk blocks in subprocess.run
        # waiting on its JVM, with the GIL released.
        chunk_results: "list[Optional[ABResult]]" = [None] * parts

        stop_kw = {"should_stop": should_stop} if should_stop is not None else {}

        def _do(idx: int, size: int, runner: "ForgeRunner"):
            chunk_results[idx] = _sim_fn(
                deck_a_path,
                deck_b_path,
                games=size,
                runner=runner,
                fillers=fillers,
                game_format=game_format,
                timeout_per_game=timeout_per_game,
                **stop_kw,
            )

        with ThreadPoolExecutor(max_workers=parts) as ex:
            futures = [ex.submit(_do, i, sz, runners[i]) for i, sz in enumerate(sizes)]
            for f in futures:
                f.result()  # surface unexpected (non-ABResult) exceptions
    finally:
        # EVERY exit path — clean finish, per-game timeout kill, an unexpected
        # exception out of _runner_for or a chunk future — drops the locks, so
        # a crash can never brick the profiles for the next run.
        release_profile_pool(locks)

    # --- aggregate the chunks back into one ABResult -----------------------
    from .sim_card_use import merge_tallies as _merge_card_use

    a_turn_weight = b_turn_weight = 0.0
    statuses: list[str] = []
    errors: list[str] = []
    for ci, res in enumerate(chunk_results):
        if res is None:  # _do always assigns, but stay defensive
            statuses.append(_AB_STATUS_FAILED)
            errors.append(f"chunk {ci}: no result")
            continue
        statuses.append(res.status)
        result.wins_a += res.wins_a
        result.wins_b += res.wins_b
        result.games += res.games
        result.timeouts += res.timeouts
        result.games_requested += getattr(res, "games_requested", 0) or 0
        result.stopped_on_timeouts = (
            result.stopped_on_timeouts
            or bool(getattr(res, "stopped_on_timeouts", False)))
        result.timeout_wins_a += res.timeout_wins_a
        result.timeout_wins_b += res.timeout_wins_b
        result.clock_draws += res.clock_draws
        result.clock_draw_wins_a += res.clock_draw_wins_a
        result.clock_draw_wins_b += res.clock_draw_wins_b
        result.crashed_games += getattr(res, "crashed_games", 0) or 0
        result.true_draws += getattr(res, "true_draws", 0) or 0
        result.stopped_by_request = (
            result.stopped_by_request
            or bool(getattr(res, "stopped_by_request", False)))
        if getattr(res, "unsupported_cards", None):
            from .forge_names import merge_unsupported
            result.unsupported_cards = merge_unsupported(
                result.unsupported_cards, res.unsupported_cards)
        result.card_use_b = _merge_card_use(
            result.card_use_b, getattr(res, "card_use_b", None))
        result.seat_orders.extend(res.seat_orders)
        result.turn_samples_a += res.turn_samples_a
        result.turn_samples_b += res.turn_samples_b
        # Weight each chunk's avg_turns by its turn-SAMPLE count — the games
        # that actually entered that chunk's mean (wins with a known
        # end_turn) — so the combined mean is a true per-sample average.
        # Weighting by wins was wrong: a timeout-salvaged win has NO
        # end_turn, so a chunk's wins can exceed its samples and its mean
        # got over-weighted (or, with avg_turns=0.0 from an all-salvage
        # chunk, dragged the combined mean toward zero).
        a_turn_weight += res.avg_turns_a * res.turn_samples_a
        b_turn_weight += res.avg_turns_b * res.turn_samples_b
        if res.error:
            errors.append(f"chunk {ci} ({res.status}): {res.error}")

    if result.turn_samples_a:
        result.avg_turns_a = round(a_turn_weight / result.turn_samples_a, 2)
    if result.turn_samples_b:
        result.avg_turns_b = round(b_turn_weight / result.turn_samples_b, 2)
    result.duration_sec = round((time.monotonic() - started), 2)

    # Status precedence: any genuine failure -> failed (wins from completed
    # chunks are still reported); else all-skipped -> skipped; else done.
    if _AB_STATUS_FAILED in statuses:
        result.status = _AB_STATUS_FAILED
    elif statuses and all(s == _AB_STATUS_SKIPPED for s in statuses):
        result.status = _AB_STATUS_SKIPPED
    else:
        result.status = _AB_STATUS_DONE
    if errors:
        result.error = "; ".join(errors)
    return result
