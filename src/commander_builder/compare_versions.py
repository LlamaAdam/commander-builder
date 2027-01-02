"""Old-vs-new deck comparison.

Phase 2 prep: when you iterate a deck, you want to know "did this version
actually improve?". Self-play vs opponent pool (run_match) catches absolute
performance, but variance washes out small swap-level deltas. This module runs
both versions at the *same table* with the same fillers — so a card swap
shows up directly as relative wins.

Default mode (recommended for Commander):

    [old_deck, new_deck, filler1, filler2]

Both versions sit in one 4-player pod, facing the same opposition simultaneously.
Cheaper than 1v1 series (1 sim run vs N) and preserves multiplayer dynamics
(political AI, archenemy targeting). Run N games at this single pod composition
for a clean wins-per-version count.

Seat order alternates across pods (even pod index: old in seat 1; odd: new in
seat 1) because Forge keeps seat 1 on the play for every game of an
invocation — same first-player-bias reasoning as
``forge_runner.run_ab_simulation``, which alternates per game. See the
alternation block in ``compare()``.

Filler-pair rotation: with `--filler-pairs 2`, the comparison runs twice with
two different filler pairs from the bracket pool. Counters the bias of any
single filler choice. Aggregates wins across both runs.

Pure 1v1 mode (`--mode 1v1`) uses Forge's constructed format with 2 decks. This
sidesteps the commander 4-deck requirement but gives up multiplayer signal.
Useful for fast efficiency tests (e.g. "does this combo line race the old
combo line"). Singleton/color-identity rules are not enforced by constructed
format — both decks are the same skeleton with swaps, so this is fine, but
the AI's piloting heuristics may differ slightly between formats.

CLI:

    python -m commander_builder.compare_versions \\
        --old "[USER] My Deck v1 [B3].dck" \\
        --new "[USER] My Deck v2 [B3].dck" \\
        --bracket 3 \\
        --games 10 \\
        --filler-pairs 2

Persists `_compare/<old-stem>__vs__<new-stem>_<timestamp>.json`.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from . import dck_utils
from .forge_runner import (
    FORGE_JAR_ENV,
    ForgeRunner,
    VENDOR_FORGE,
    deck_dir_kwargs,
    flow_logging_enabled,
    no_game_error,
    # Per-worker Forge-profile provisioning (recommendation #3). These are the
    # SAME helpers run_ab_parallel / run_ab_batch use to discover the host's
    # cwd-isolated profiles (vendor/forge, forge2..N) and bind a ForgeRunner to
    # each — imported (not duplicated) so both parallel dispatch paths agree on
    # what a profile is. Re-exported from forge_runner, so tests can
    # monkeypatch these module-level names the same way they patch
    # ThreadPoolExecutor / _load_pool.
    _discover_profiles,
    _runner_for,
)
# Cross-invocation profile locking (2026-08-16). Imported from forge_batch
# itself rather than through forge_runner's re-export tail: forge_runner is
# already fully loaded by the import above (it re-exports forge_batch at its
# tail), so this cannot re-enter a partially-initialized module. compare()'s
# isolated pool is a profile CHECKOUT exactly like run_ab_parallel's, and the
# web UI runs it on a background thread (/api/propose_swap_async) — so a second
# job must not be handed a profile this one is already simulating in.
from .forge_batch import (
    _AB_MAX_CONSECUTIVE_TIMEOUTS,
    ProfileLockError,  # noqa: F401 — re-exported for callers/tests
    _all_locked_message,
    _try_acquire_profile,
    acquire_profile_pool,
    is_profile_locked,
    release_profile_pool,
)
from .dck_meta import check_compare_name_alignment
from .filler_policy import describe_exclusions, partition_filler_candidates
from .game_analyzer import analyze
from .log_parser import (
    FORCED_END_MIN_WINNERS,
    _OUTCOME_WON,
    _normalize,
    _parse_match_payload,
    parse,
)
from .run_match import (
    _fallback_opponents,
    _load_pool,
    assert_no_name_collision,
    drop_name_collisions,
)

DECK_DIR = VENDOR_FORGE / "userdata" / "decks" / "commander"
COMPARE_OUT_DIR = DECK_DIR / "_compare"

# Default filler pairs per comparison run. Two pairs averages out single-pair
# bias (an unlucky filler choice that happens to counter one version).
DEFAULT_FILLER_PAIRS = 2


def auto_filler_pairs() -> int:
    """Sprint 1E — pick a filler-pair count that scales with the host's
    CPU. Pods run in parallel (Sprint 1A) so spawning N JVMs on an N-core
    box is roughly the same wall-time as 1 JVM. Bump the default to 4
    on 4+ core systems for tighter verdicts; cap there because extra
    pods past the core count just queue up.

    Bottom-clamped at 2 so single-/dual-core users keep at least one
    extra pod for filler-pair averaging."""
    cores = os.cpu_count() or 2
    return max(2, min(4, cores))
# Default games per pod. Ten is the realistic floor for swap-level signal —
# below that, variance from the other 2 seats drowns the comparison.
DEFAULT_GAMES_PER_POD = 10


@dataclass
class VersionStats:
    """Per-version aggregate across all comparison games."""
    deck_filename: str
    games: int = 0
    wins: int = 0
    avg_ending_life: float = 0.0
    avg_damage_taken: float = 0.0
    avg_turns_when_won: float = 0.0
    avg_turns_when_lost: float = 0.0
    fastest_elimination_turn: Optional[int] = None
    eliminations: int = 0


@dataclass
class ComparisonReport:
    old_deck: str
    new_deck: str
    bracket: int
    timestamp: str
    mode: str                        # "pod" or "1v1"
    games_per_pod: int
    filler_pairs_used: list[list[str]] = field(default_factory=list)
    total_games: int = 0
    draws: int = 0
    old_stats: VersionStats = field(default_factory=lambda: VersionStats(deck_filename=""))
    new_stats: VersionStats = field(default_factory=lambda: VersionStats(deck_filename=""))
    pods: list[dict] = field(default_factory=list)
    card_diff: dict[str, list[str]] = field(default_factory=dict)
    # Sprint 1B — adaptive early-stop. When a pod completes and the
    # cumulative margin is so large that the remaining pods can't
    # possibly flip the verdict, we skip dispatching them. Reports
    # ``stopped_early=True`` and ``pods_completed < len(pods_planned)``.
    # ``pods_planned`` is the number we *would* have run; ``pods``'
    # length is what actually ran.
    stopped_early: bool = False
    pods_planned: int = 0
    # Pod-failure telemetry ("no silent failures"). A pod whose JVM
    # crashed at startup, or that timed out with nothing attributable,
    # is EXCLUDED from total_games / win aggregation — folding its
    # unattributed games in would dilute both versions' win rates
    # toward zero with no warning. These fields let downstream
    # consumers (iteration_loop, web dashboard, _format_summary) see
    # that the verdict rests on fewer games than were requested.
    #   failed_pods       — pods excluded entirely (crash / dead timeout)
    #   timed_out_pods    — pods that hit the watchdog but whose finished
    #                       games WERE salvaged and counted (truncated,
    #                       not discarded)
    #   excluded_games    — per-game results observed in failed pods that
    #                       we threw away because no winner was attributable
    #   pod_failures      — one dict per failed pod: index, decks, reason,
    #                       returncode, timed_out, unattributed_games
    failed_pods: int = 0
    timed_out_pods: int = 0
    excluded_games: int = 0
    pod_failures: list[dict] = field(default_factory=list)
    # Draw-policy label (2026-07-19): turn-cap draws stay counted in
    # ``draws`` and are excluded from decisive stats — never resolved to a
    # surviving life leader the way forge_runner's A/B harness does
    # ('resolve_survivor_leader'). Label only, so downstream analysis can
    # tell the two report populations apart; no behavior change.
    draw_policy: str = "plain_draw"
    # Games Forge's own clock stopped ("Stopping slow match as draw"),
    # 2026-12-26. A subset of ``draws``: log_parser takes the win Forge
    # names for a clock-stopped game back out of the tally, so such a game
    # is a draw here and never a head-to-head win. ``clock_named_wins`` is
    # how many such wins were removed from the old / new deck's count (the
    # raw Forge tally for a version = its wins + this).
    clock_draws: int = 0
    clock_named_wins: dict[str, int] = field(
        default_factory=lambda: {"old": 0, "new": 0}
    )
    # Weak-evidence caution (2026-12-26, sim_evidence.weak_evidence): set
    # when either list is combo / control flavoured or the swap touches a
    # combo piece, counterspell or board wipe — Forge's AI plays those
    # badly, so the delta is weak evidence. Advisory; never used in maths.
    # None when the deck files could not be read.
    evidence_caution: Optional[dict] = None
    # Was each ADDED card actually played by the new list? (2026-12-26,
    # sim_card_use.) Per added card: games drawn / cast over the logged
    # games of the counted pods, and ``not_tested`` when a non-land added
    # card was never cast. Advisory data: wins and margins never read it;
    # it only relabels a "worse" / "no difference" result as "not tested"
    # where the result is shown. None when no game log was parsed or the
    # deck files could not be read (old reports: "not tracked").
    added_card_use: Optional[dict] = None
    # Absorbed-set seat balance (round 3). The odd-pod-count note keys off
    # the PLANNED pod list, but the set of pods that actually contributed
    # games can differ from the plan: parallel early-stop cancels queued
    # pods, sequential early-stop breaks out, and failed pods are excluded
    # outright. Any of those can leave the ABSORBED subset seat-imbalanced
    # with no planned-parity warning (e.g. 4 planned = 2/2, early stop
    # absorbs 3 = 2 old-first / 1 new-first). Counted over non-failed
    # absorbed pods only — a failed pod contributed zero attributed games,
    # so its seat order is irrelevant to the verdict's first-player tilt.
    h2h_seat_balance: dict[str, int] = field(
        default_factory=lambda: {"old_first": 0, "new_first": 0}
    )
    # Cards Forge refused to load (2026-12-28, forge_names). ADDITIVE.
    # Forge prints "An unsupported card was requested" and plays the deck
    # WITHOUT the card; until this date nothing looked at that line here.
    # One dict per card: {"card", "decks": [file names], "compared": True
    # when one of the two compared decks lists it}. A result with a
    # compared entry is suspect.
    unsupported_cards: list[dict] = field(default_factory=list)
    # 2026-12-30, ADDITIVE. Games with no result that are inside ``draws``:
    # ``crashed_games`` were ended by Forge after an exception inside the
    # game (the winner Forge named is not counted; ``crash_named_wins`` is
    # how many such wins were taken out of the old / new count) and
    # ``true_draws`` are Forge's own "ended in a Draw!" games.
    crashed_games: int = 0
    crash_named_wins: dict[str, int] = field(
        default_factory=lambda: {"old": 0, "new": 0}
    )
    true_draws: int = 0
    # Pre-run name check: {"filler_dropped": {file: [names]},
    # "unresolved": {file: [names]}}. A compared deck with a name Forge
    # would drop never gets this far (compare() raises ForgeNameError).
    forge_name_check: dict = field(default_factory=dict)

    @property
    def clock_draw_rate(self) -> Optional[float]:
        """Clock draws / counted games; None when no game was counted."""
        if not self.total_games:
            return None
        return round(self.clock_draws / self.total_games, 4)

    @property
    def winner(self) -> str:
        """Which version won more head-to-head. Reports 'tie' on equal wins."""
        if self.old_stats.wins > self.new_stats.wins:
            return "old"
        if self.new_stats.wins > self.old_stats.wins:
            return "new"
        return "tie"

    @property
    def margin(self) -> int:
        """Absolute win delta (always >= 0). Direction lives in ``winner`` /
        ``signed_margin`` — consumers that need "which way did it go" must
        NOT read this field alone (a model shown "margin: 6" on a 6-game
        regression writes confidently wrong lessons)."""
        return abs(self.new_stats.wins - self.old_stats.wins)

    @property
    def signed_margin(self) -> int:
        """Signed win delta: new_wins - old_wins. Positive = new improved."""
        return self.new_stats.wins - self.old_stats.wins

    @property
    def h2h_decisive(self) -> int:
        """Head-to-head decisive games: old_wins + new_wins. Draws and
        filler-seat wins are excluded — this is the sample size every
        verdict gate / significance test counts (knowledge_log's
        2026-07-20 win-rate convention)."""
        return self.old_stats.wins + self.new_stats.wins

    def to_dict(self) -> dict:
        # ADD-ONLY contract: this dict is persisted to _compare/*.json and
        # into knowledge_log sim_report blobs, and parsed by the web layer
        # and analysts. Never rename or remove keys; new derived fields
        # (signed_margin, h2h_decisive — 2026-08-14) are appended only.
        d = asdict(self)
        d["winner"] = self.winner
        d["margin"] = self.margin
        d["signed_margin"] = self.signed_margin
        d["h2h_decisive"] = self.h2h_decisive
        # Appended 2026-12-26: share of counted games the clock stopped.
        d["clock_draw_rate"] = self.clock_draw_rate
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


def _read_main_section(deck_path: Path) -> list[str]:
    """Return the lines under [Main] in a Forge .dck. Used for card-level diff.

    Thin wrapper over ``dck_utils.iter_section_lines``."""
    if not deck_path.exists():
        return []
    text = dck_utils.read_deck_text(deck_path)  # tolerant (R4-FU B-02)
    return list(dck_utils.iter_section_lines(text, "Main"))


def _main_lines_from_text(text: str) -> list[str]:
    """Parse [Main] lines out of a .dck blob string. Same logic as
    `_read_main_section` but takes the raw text instead of a path —
    useful for diffing snapshots stored in knowledge_log without
    materializing temp files.

    Thin wrapper over ``dck_utils.iter_section_lines``."""
    return list(dck_utils.iter_section_lines(text, "Main"))


def diff_decks(old_path: Path, new_path: Path) -> dict[str, list[str]]:
    """Compute the card-level delta between two .dck files.

    Returns `{"added": [...], "removed": [...], "unchanged": [...]}`. Cards are
    keyed by their full Forge line (`<qty> <Name>|<SET>|<CN>`) so quantity and
    printing changes both surface as add+remove pairs."""
    return _diff_lines(_read_main_section(old_path),
                       _read_main_section(new_path))


def _line_key(line: str) -> str:
    """A [Main] line with a ``Front // Back`` name cut to its front face,
    so a double-faced card written both ways in the two decks is one
    card (2026-12-28: deck files now carry the front face, the name Forge
    accepts; older files carry both). Any other line is its own key."""
    m = dck_utils.CARD_LINE_RE.match(line)
    if not m or " // " not in m.group(2):
        return line
    front = m.group(2).split(" // ", 1)[0].strip()
    return f"{m.group(1)} {front}{m.group(3) or ''}"


def _diff_lines(old: list[str], new: list[str]) -> dict[str, list[str]]:
    old_lines, new_lines = set(old), set(new)
    old_keys = {_line_key(ln) for ln in old_lines}
    new_keys = {_line_key(ln) for ln in new_lines}
    return {
        "added": sorted(ln for ln in new_lines if _line_key(ln) not in old_keys),
        "removed": sorted(ln for ln in old_lines if _line_key(ln) not in new_keys),
        "unchanged_count": [str(len(old_keys & new_keys))],
    }


def diff_deck_text(old_text: str, new_text: str) -> dict[str, list[str]]:
    """Same as `diff_decks` but for in-memory .dck blobs. Used by the
    Flask `/api/compare` endpoint to diff iteration snapshots without
    writing temp files."""
    return _diff_lines(_main_lines_from_text(old_text),
                       _main_lines_from_text(new_text))


def _pick_filler_pairs(
    bracket: int,
    exclude: list[str],
    num_pairs: int,
) -> list[list[str]]:
    """Pick `num_pairs` distinct pairs of fillers from the curated pool (or
    fallback). Same-bracket only — cross-bracket fillers add noise.

    Strategy: load the candidate pool, exclude the two versions under test,
    then walk the list with stride 2 to spread across the alphabetical / pool
    order. Two pairs from a pool of >= 6 always returns disjoint pairs.

    Filler eligibility (2026-09-03, R3 C-03): the curated pool is a
    CANDIDATE list — ``pool_curator`` deliberately keeps ``[REF]`` decks
    in it because a ranked seat is a different job from a filler seat —
    so it is filtered through ``filler_policy`` here, the same list
    ``_proposer_sim._pick_filler_decks`` and ``run_match.
    _fallback_opponents`` apply. Until now this path seated the pool
    verbatim, so every ``compare()`` caller (web A/B, commander-compare,
    commander-iterate, meta_test) could seat a ``[REF]`` filler — or,
    from a hand-edited pool JSON, a do-nothing ``[CONTROL]`` — while the
    changelog said decision C1 was done. Exclusions are printed, and a
    pool that cannot seat a pod after them raises naming the counts by
    prefix: never a silent seat."""
    source = "curated pool"
    candidates = _load_pool(bracket)
    if not candidates:
        # Fallback expects a single exclude string; pass the first version and
        # let the caller's de-dup in-loop drop the second.
        source = "fallback (no curated pool)"
        candidates = _fallback_opponents(bracket, exclude=exclude[0], n=num_pairs * 2 + 4)
    # Drop both versions if either snuck into the pool, then every deck
    # decision C1 keeps out of filler seats.
    candidates, excluded = partition_filler_candidates(candidates, exclude)
    if excluded:
        print(
            f"NOTE: {sum(excluded.values())} B{bracket} {source} deck(s) "
            f"excluded from filler seats by prefix "
            f"({describe_exclusions(excluded)}); decision C1 - a filler "
            f"seat is never ranked, so [REF]/[PREMADE]/[CONTROL]/[USER] "
            f"decks may not sit in one.",
            flush=True,
        )
    # Wins are attributed by normalised deck name, so a filler whose name
    # equals the old or new deck's once prefix and bracket tag are
    # stripped would have its wins credited to that version (2026-12-28).
    candidates, collisions = drop_name_collisions(candidates, exclude)
    if collisions:
        print(
            f"NOTE: {len(collisions)} B{bracket} {source} deck(s) left out of "
            f"filler seats because their name equals a compared deck's once "
            f"prefix and bracket tag are stripped (their wins would be "
            f"credited to it): {', '.join(collisions)}",
            flush=True,
        )
    if len(candidates) < 2:
        raise RuntimeError(
            f"need at least 2 filler candidates at B{bracket}, got "
            f"{len(candidates)} from the {source} after excluding "
            f"{sum(excluded.values())} by prefix "
            f"({describe_exclusions(excluded)}). Fillers must be untagged "
            f"opponent-pool decks: harvest some (commander-import "
            f"--harvest {bracket}) or re-curate the pool."
        )
    pairs: list[list[str]] = []
    n = len(candidates)
    # The stride-2 modulo walk below yields n//2 distinct pairs on an
    # even-sized pool; on an odd pool the wrap lands on shifted offsets
    # each lap, so every adjacent (cyclic) pair is eventually produced —
    # n distinct pairs. Beyond that the walk repeats pairs verbatim.
    # Duplicated filler pairs are harmless (they just re-run the same
    # matchup) but they silently reduce opponent diversity, so warn —
    # behavior itself is unchanged.
    distinct_pairs = n if n % 2 else n // 2
    if num_pairs > distinct_pairs:
        print(
            f"WARNING: requested {num_pairs} filler pairs but only "
            f"{distinct_pairs} distinct pair(s) exist in the B{bracket} "
            f"pool ({n} candidates); some pairs will repeat.",
            flush=True,
        )
    for i in range(num_pairs):
        # Stride spreads pair selection. With n=6, num_pairs=2: pairs are
        # (0,1) and (2,3). With n=4, num_pairs=2: pairs are (0,1) and (2,3).
        # Wraps gracefully if num_pairs * 2 > n.
        a = (i * 2) % n
        b = (i * 2 + 1) % n
        if a == b:  # n == 1, degenerate
            b = (b + 1) % n
        pairs.append([candidates[a], candidates[b]])
    return pairs


def _aggregate_pod(
    stats_old: VersionStats,
    stats_new: VersionStats,
    parsed,
    ma,
    old_norm: str,
    new_norm: str,
    won_turns: dict[str, list[int]],
    lost_turns: dict[str, list[int]],
    ending_lives: dict[str, list[int]],
    damages: dict[str, list[int]],
    *,
    pod: Optional[list[str]] = None,
) -> None:
    """Fold one pod's parsed result + match analysis into both VersionStats.

    ``pod`` is the list of deck filenames seated in the pod. A Match Result
    line rebuilt for a killed pod (timeout salvage, intra-pod abort) names
    only the seats that WON a game, so a compared deck with no win is
    missing from ``parsed.deck_results``. It still played every finished
    game: with ``pod`` given, a seated compared deck that the match line
    does not name gets the pod's game count (and no win). Without ``pod``
    only the decks the match line names are counted, as before.

    2026-12-30: with ``pod`` the two versions are found by SEAT (Forge
    seats decks in command-line order, so seat N is ``pod[N-1]``), never
    by the name Forge prints. Forge names a player after the deck's
    ``Name=`` line, which need not match the file name, and a filler
    whose ``Name=`` equals a compared deck's used to have its wins added
    to that version."""
    old_seat, new_seat = _h2h_seats(pod, old_norm, new_norm)

    def _side(seat: int, name: str) -> Optional[str]:
        if pod:
            return ("old" if seat == old_seat
                    else "new" if seat == new_seat else None)
        norm = _normalize(name)
        return "old" if norm == old_norm else "new" if norm == new_norm else None

    # Wins come from log_parser (the authoritative match line).
    named: set[str] = set()
    for d in parsed.deck_results:
        side = _side(d.seat, d.name)
        if side is None or side in named:
            continue
        stats = stats_old if side == "old" else stats_new
        stats.wins += d.wins
        stats.games += parsed.games_completed
        named.add(side)
    for side, seat, stats in (("old", old_seat, stats_old),
                              ("new", new_seat, stats_new)):
        if seat is not None and side not in named:
            stats.games += parsed.games_completed

    # Per-game telemetry from game_analyzer.
    for game in ma.games:
        for d in game.deck_stats:
            target = _side(d.seat, d.name)
            if target is None:
                continue
            stats = stats_old if target == "old" else stats_new
            norm = d.seat
            if d.ending_life is not None:
                ending_lives[target].append(d.ending_life)
            damages[target].append(d.damage_taken)
            if d.eliminated:
                stats.eliminations += 1
                if d.eliminated_turn is not None:
                    cur = stats.fastest_elimination_turn
                    stats.fastest_elimination_turn = (
                        d.eliminated_turn if cur is None
                        else min(cur, d.eliminated_turn)
                    )
            if game.winner_seat == norm and game.end_turn is not None:
                won_turns[target].append(game.end_turn)
            elif (
                game.winner_seat is not None
                and game.winner_seat != norm
                and game.end_turn is not None
            ):
                lost_turns[target].append(game.end_turn)


def _h2h_seats(pod: Optional[list[str]], old_norm: str,
               new_norm: str) -> "tuple[Optional[int], Optional[int]]":
    """1-based seats of the old and the new deck in ``pod`` (None when a
    deck is not seated). ``pod`` holds file names; the first seat whose
    normalised FILE name equals the deck's is taken, so a filler can never
    stand in for a compared deck that is seated."""
    old_seat = new_seat = None
    for seat, deck in enumerate(pod or [], start=1):
        norm = _normalize(deck)
        if old_seat is None and norm == old_norm:
            old_seat = seat
        elif new_seat is None and norm == new_norm:
            new_seat = seat
    return old_seat, new_seat


def _is_decisive(
    old_wins: int,
    new_wins: int,
    games_remaining: int,
) -> bool:
    """Could ``games_remaining`` more games swing the current margin
    enough to flip or tie the verdict? If not, the current winner is
    locked in and we can stop running pods.

    Examples (games_remaining=10):
      old=11 new=0 → margin 11 > 10 remaining, can't even be tied →
                     decisive (True)
      old=10 new=0 → margin 10: ten straight new-wins ends 10-10, a
                     tie — the winner can still change, so NOT
                     decisive (False)
      old=6  new=4 → margin 2, could swing 10 → not decisive (False)
      old=8  new=2 → margin 6, max swing 10 → not decisive (the
                     remaining games could go 10-0 for new, ending
                     6-12 → margin 6 the other way, so still
                     NOT decisive)

    The conservative rule: decisive iff
      |margin| > games_remaining
    (strictly greater, so a tie remains in play if equal).
    """
    if games_remaining <= 0:
        return True
    margin = abs(new_wins - old_wins)
    return margin > games_remaining


_PER_GAME_WIN_RE = re.compile(
    r"^Game Result:\s*Game\s+(\d+)\s+ended in\s+\d+\s*ms\.\s*"
    r"Ai\((\d+)\)-(.+?)\s+has won!\s*$",
    re.IGNORECASE,
)


# Any game-end line, with or without a named winner (a clock-stopped game
# may print none).
# Forge's true-draw form ("ended in a Draw! Took N ms.") counts as well.
_PER_GAME_END_RE = re.compile(
    r"^Game Result:\s*Game\s+\d+\s+ended in\s+(?:a Draw!\s+Took\s+)?\d+\s*ms\b",
    re.IGNORECASE,
)
# Forge prints this when its own game clock fires, BEFORE that game's
# Game Result line. log_parser scores such a game as a draw.
_CLOCK_STOP_RE = re.compile(r"^Stopping slow match as draw\b", re.IGNORECASE)


class _CrossPodLead:
    """Final old / new wins of the pods already absorbed by ``compare()``,
    shared with every pod's abort check (thread-safe).

    WHY: the verdict sums ALL pods, so a pod may stop early only when no
    game still unplayed ANYWHERE could change the overall winner. A pod's
    check therefore adds its own running count to the finished pods' final
    tallies and treats every other unfinished pod as fully unplayed. Only
    absorbed tallies are used for other pods (never their live stream): a
    pod that later fails is excluded from the report, so its streamed wins
    must not lock anything.
    """

    def __init__(self, total_pods: int, games_per_pod: int,
                 old_deck: str, new_deck: str) -> None:
        self.total_pods = total_pods
        self.games_per_pod = games_per_pod
        self.old_deck = old_deck
        self.new_deck = new_deck
        self._lock = threading.Lock()
        self._old_wins = 0
        self._new_wins = 0
        self._pods_done = 0

    def update(self, old_wins: int, new_wins: int, pods_done: int) -> None:
        with self._lock:
            self._old_wins, self._new_wins = old_wins, new_wins
            self._pods_done = pods_done

    def snapshot(self) -> "tuple[int, int, int]":
        """(old wins, new wins, games other unfinished pods may still play)."""
        with self._lock:
            others = max(0, self.total_pods - self._pods_done - 1)
            return self._old_wins, self._new_wins, others * self.games_per_pod


def _make_pod_abort_check(
    pod: list[str],
    old_deck: str,
    new_deck: str,
    games_per_pod: int,
    lead: "Optional[_CrossPodLead]" = None,
):
    """Build the abort-check callback for one pod (Sprint 1C).

    Forge emits one ``Game Result: Game N ended... Ai(X)-Name has won!``
    per game. We parse those incrementally to track old vs new wins
    within this pod; once the in-pod margin exceeds the remaining
    games, the pod's verdict is locked and we kill the JVM. Filler
    decks' wins are tracked so we know when "remaining games in this
    pod" reaches zero, but they don't contribute to the abort margin.

    Returns ``(abort_check, state)`` so the caller can read the final
    counts after the run (used to synthesize a Match Result line if
    Forge was killed before printing its own).

    Note: the abort decision uses only the ABSOLUTE margin
    ``|new_wins - old_wins|``, which is symmetric — so callers may pass
    the head-to-head pair in either order (seat-order alternation puts
    NEW in seat 1 on odd pods). The ``old_wins``/``new_wins`` labels in
    ``state`` then follow the order passed, not the report's old/new;
    nothing downstream reads them for attribution (``wins_by_seat_name``
    carries the synthesis data, keyed by seat+name).

    Two rules added 2026-12-28:

    * A game Forge's clock stopped ("Stopping slow match as draw") is a
      draw to the parser, which discards the winner Forge names for it.
      Such a game moves the game count but never the margin. The named
      win stays in ``wins_by_seat_name`` because Forge's own Match Result
      line carries it too and the parser takes it back out of that line.
    * With ``lead`` (several pods), the margin is the lead across all
      pods and it must exceed every game still unplayed in ANY pod; pass
      the true old / new decks then. Without ``lead`` the pod stands
      alone, which is the same rule for a one-pod run.
    """
    old_norm = _normalize(old_deck)
    new_norm = _normalize(new_deck)
    # By seat when both decks sit in this pod (2026-12-30): Forge prints
    # the deck's Name= line, which need not match the file name.
    old_seat, new_seat = _h2h_seats(pod, old_norm, new_norm)
    by_seat = old_seat is not None and new_seat is not None
    state = {
        # "has won" outcome lines since the last Game Result line: two or
        # more without a clock stop is a game that crashed inside Forge,
        # which the parser scores as a draw too (log_parser).
        "outcome_winners": 0,
        "crashed_games": 0,
        "old_wins": 0,
        "new_wins": 0,
        # Wins by normalized deck name → seat number map (for synthesizing
        # a Match Result line if we kill the subprocess before Forge prints
        # its own).
        "wins_by_seat_name": {},   # (seat:int, name:str) -> int
        "games_seen": 0,
        # Games of this pod that timed out and will not be played (set by
        # ``_run_pod_games``): no longer games "still to play".
        "games_dropped": 0,
        "clock_draws": 0,
        "clock_stop_pending": False,
        "aborted": False,
    }

    def abort_check(line: str) -> bool:
        line = line.strip()
        if _CLOCK_STOP_RE.match(line):
            state["clock_stop_pending"] = True
            return False
        if _OUTCOME_WON.match(line):
            state["outcome_winners"] += 1
            return False
        if not _PER_GAME_END_RE.match(line):
            return False
        state["games_seen"] += 1
        clock_stopped = state["clock_stop_pending"]
        state["clock_stop_pending"] = False
        crashed = (not clock_stopped
                   and state["outcome_winners"] >= FORCED_END_MIN_WINNERS)
        state["outcome_winners"] = 0
        if clock_stopped:
            state["clock_draws"] += 1
        elif crashed:
            state["crashed_games"] += 1
        m = _PER_GAME_WIN_RE.match(line)
        if m:
            seat = int(m.group(2))
            name = m.group(3).strip()
            norm = _normalize(name)
            key = (seat, name)
            state["wins_by_seat_name"][key] = (
                state["wins_by_seat_name"].get(key, 0) + 1)
            is_old = seat == old_seat if by_seat else norm == old_norm
            is_new = seat == new_seat if by_seat else norm == new_norm
            if clock_stopped or crashed:
                pass    # a draw: the parser discards this named winner
            elif is_old:
                state["old_wins"] += 1
            elif is_new:
                state["new_wins"] += 1
            # Otherwise: a filler deck won this game; doesn't affect the
            # old-vs-new margin but it is one game further along.
        games_remaining = (games_per_pod - state["games_seen"]
                           - state["games_dropped"])
        # Only fire when there's still a game we could skip; the
        # last-game case naturally satisfies margin > 0 with
        # games_remaining == 0, but there's nothing left to abort.
        if games_remaining <= 0:
            return False
        old_total, new_total = state["old_wins"], state["new_wins"]
        if lead is not None:
            done_old, done_new, other_pods_unplayed = lead.snapshot()
            old_total += done_old
            new_total += done_new
            games_remaining += other_pods_unplayed
        margin = abs(new_total - old_total)
        if margin > games_remaining:
            state["aborted"] = True
            return True
        return False

    return abort_check, state


def _synthesize_match_result(state: dict) -> str:
    """When we abort a pod mid-flight, Forge doesn't print its trailing
    ``Match Result:`` summary line that ``log_parser.parse()`` keys on.
    Build one ourselves from the per-game winners we observed so the
    downstream parser sees the same shape it normally would.
    """
    if not state["wins_by_seat_name"]:
        return ""
    # Stable order: sort by seat.
    parts = []
    for (seat, name), wins in sorted(
        state["wins_by_seat_name"].items(), key=lambda kv: kv[0][0],
    ):
        parts.append(f"Ai({seat})-{name}: {wins}")
    return "Match Result: " + " ".join(parts) + "\n"


def _salvage_wins_from_stdout(stdout: str) -> dict:
    """Post-hoc scan of a killed pod's stdout for per-game winner lines.

    Returns the same ``state`` shape ``_make_pod_abort_check`` builds, so
    ``_synthesize_match_result`` can consume it. Used on the TIMEOUT path
    (and by ``run_match``): when the watchdog kills Forge before the
    trailing ``Match Result:`` summary, ``log_parser.parse()`` still
    counts every streamed ``Game Result:`` line into ``games_completed``
    but leaves ``deck_results`` EMPTY — those N finished games would then
    enter the totals with 0 wins for every seat and silently dilute win
    rates. Re-scanning stdout recovers the per-game winners that Forge
    already told us about, exactly like the intra-pod-abort path does
    with its incrementally-built state.
    """
    state: dict = {"wins_by_seat_name": {}, "games_seen": 0}
    for line in stdout.splitlines():
        m = _PER_GAME_WIN_RE.match(line.strip())
        if not m:
            continue
        seat = int(m.group(2))
        name = m.group(3).strip()
        key = (seat, name)
        state["wins_by_seat_name"][key] = state["wins_by_seat_name"].get(key, 0) + 1
        state["games_seen"] += 1
    return state



_MATCH_RESULT_LINE_RE = re.compile(r"^Match Result:\s*(.+)$")


def _pod_crash_reason(result, aborted: bool) -> Optional[str]:
    """Why a Forge call counts as crashed, or None. A timeout is not a
    crash, and neither is the non-zero exit of our own intra-pod abort."""
    if result.error and not result.timed_out:
        return result.error
    if (result.returncode not in (0, None) and not aborted
            and not result.timed_out):
        return f"Forge exited with code {result.returncode}"
    return None


def _merge_pod_segments(segments: list):
    """One SimResult for a pod played in several Forge calls.

    The game logs are joined in order and ONE ``Match Result:`` line is
    written for the whole pod: the sum of each call's own line, or, for a
    call that was killed before printing one, of its per-game winner lines
    (``_salvage_wins_from_stdout``, the same rebuild a single killed pod
    gets). The sum is Forge's raw tally, so a clock-stopped game's named
    winner is taken back out by ``log_parser.parse`` exactly as it is for
    a single call. Returns ``(result, salvaged)``; ``salvaged`` is True
    when the rebuilt line names at least one seat.

    A timed-out call was killed inside a game. Whatever that game had
    printed (a "Stopping slow match as draw" line, turn lines) is cut off
    after the call's last ``Game Result:`` line: left in, it would be read
    as the start of the NEXT call's first game and turn that game into a
    clock draw."""
    import copy

    tallies: dict = {}
    bodies: list[str] = []
    for seg in segments:
        payload = None
        kept: list[str] = []
        seg_lines = (seg.stdout or "").splitlines()
        if seg.timed_out:
            last_end = max((i for i, line in enumerate(seg_lines)
                            if _PER_GAME_END_RE.match(line.strip())), default=-1)
            if last_end < 0:
                # Nothing finished: only the deck-load lines that say a
                # card was refused are kept (they hold no game text).
                seg_lines = [line for line in seg_lines
                             if "An unsupported card was requested" in line]
            else:
                seg_lines = seg_lines[:last_end + 1]
        for line in seg_lines:
            m = _MATCH_RESULT_LINE_RE.match(line.strip())
            if m:
                payload = m.group(1).strip()
                continue
            kept.append(line)
        if kept:
            bodies.append("\n".join(kept) + "\n")
        if payload is not None:
            wins = {(d.seat, d.name): d.wins
                    for d in _parse_match_payload(payload)}
        else:
            wins = _salvage_wins_from_stdout(
                "\n".join(seg_lines))["wins_by_seat_name"]
        for key, n in wins.items():
            tallies[key] = tallies.get(key, 0) + n
    merged = copy.copy(segments[-1])
    merged.stdout = "".join(bodies) + _synthesize_match_result(
        {"wins_by_seat_name": tallies})
    merged.stderr = "".join(seg.stderr or "" for seg in segments)
    merged.duration_sec = sum(seg.duration_sec for seg in segments)
    merged.timed_out = any(seg.timed_out for seg in segments)
    merged.error = next((seg.error for seg in segments if seg.error), None)
    return merged, bool(tallies)


def _run_pod_games(runner, pod: list[str], games: int, run_kwargs: dict,
                   abort_state: Optional[dict] = None, label: str = "Pod"):
    """Play one pod's ``games``, going on after a game that timed out.

    2026-12-28. WHY: all games of a pod were ONE Forge call, so the first
    game that hung ended the pod: the games not yet started were never
    played, and a pod that hung in its first game was lost whole. Same
    rule as ``forge_batch.run_ab_simulation`` now: the timed-out game is
    dropped (it gets no credit: finished games only), the remaining games
    are played in a new Forge call, and ``_AB_MAX_CONSECUTIVE_TIMEOUTS``
    timeouts in a row stop the pod.

    A pod with no timeout is one Forge call and its result is returned
    untouched. A follow-up call that crashes adds nothing (a crash is
    never salvaged) and ends the pod with what the earlier calls finished.

    Returns ``(result, info)``; ``info`` holds ``games_requested``,
    ``timeouts``, ``stopped_on_timeouts``, ``forge_calls``,
    ``continuation_error`` and ``salvaged``."""
    info = {"games_requested": games, "timeouts": 0,
            "stopped_on_timeouts": False, "forge_calls": 0,
            "continuation_error": None, "salvaged": False}
    segments: list = []
    remaining = games
    streak = 0
    while True:
        result = runner.run(pod, num_games=remaining, **run_kwargs)
        info["forge_calls"] += 1
        aborted = bool(abort_state and abort_state.get("aborted"))
        if segments:
            crash = _pod_crash_reason(result, aborted)
            if crash:
                info["continuation_error"] = crash
                print(f"WARNING: {label}: the follow-up Forge call after a "
                      f"timeout failed ({crash}); keeping the games finished "
                      f"before it.", flush=True)
                break
        segments.append(result)
        if not result.timed_out or aborted:
            break
        info["timeouts"] += 1
        finished = sum(1 for line in (result.stdout or "").splitlines()
                       if _PER_GAME_END_RE.match(line.strip()))
        streak = 1 if finished else streak + 1
        remaining -= finished + 1
        if abort_state is not None:
            abort_state["games_dropped"] = abort_state.get("games_dropped", 0) + 1
            # A stop line of the dropped game must not mark the next
            # call's first game as clock-stopped.
            abort_state["clock_stop_pending"] = False
        if remaining <= 0:
            break
        if streak >= _AB_MAX_CONSECUTIVE_TIMEOUTS:
            info["stopped_on_timeouts"] = True
            print(f"--- {label}: stopped after {streak} timeouts in a row; "
                  f"{remaining} game(s) not played ---", flush=True)
            break
        print(f"--- {label}: a game timed out after {finished} finished "
              f"game(s); playing the remaining {remaining} ---", flush=True)
    if len(segments) == 1:
        return segments[0], info
    merged, info["salvaged"] = _merge_pod_segments(segments)
    return merged, info


def _run_one_pod(
    runner: ForgeRunner,
    pod: list[str],
    mode: str,
    games_per_pod: int,
    pod_index: int,
    total_pods: int,
    *,
    intra_pod_abort: bool = True,
    pod_lead: "Optional[_CrossPodLead]" = None,
    deck_dir: Optional[Path] = None,
) -> dict:
    """Worker: run one Forge sim, parse, return a structured pod result.

    Pulled out of ``compare()``'s loop so the same code path can serve
    both sequential and threaded execution. Decks and cache are only READ
    during a sim. Forge appends to its profile's ``userdata/forge.log``
    during every sim, which is one reason ``compare()`` never lets two
    pods run in one profile at the same time: every pod has its profile
    to itself, so ``SimResult.forge_log_tail`` is always this pod's own.

    ``intra_pod_abort`` (Sprint 1C, default True) enables per-game
    abort: as soon as the in-pod margin exceeds the games left in this
    pod, the JVM is killed. We then synthesize the ``Match Result``
    line from observed per-game winners so log_parser can score the
    truncated run.
    """
    print(
        f"--- Pod {pod_index + 1}/{total_pods} starting: {pod} ---",
        flush=True,
    )
    abort_check = None
    abort_state = None
    if intra_pod_abort and len(pod) >= 2:
        # Seats 1+2 always hold the head-to-head pair, but on odd pods
        # the seat-order alternation puts them in [new, old] order — so
        # pod[0] is NOT necessarily the old deck. The abort math only
        # uses the ABSOLUTE margin |a - b| (symmetric), so passing the
        # pair in seat order is correct regardless of orientation.
        h2h_a, h2h_b = pod[0], pod[1]
        if pod_lead is not None:
            # The cross-pod lead is signed (old vs new summed over pods),
            # so here the pair must be passed in its true orientation.
            h2h_a, h2h_b = pod_lead.old_deck, pod_lead.new_deck
        abort_check, abort_state = _make_pod_abort_check(
            pod, h2h_a, h2h_b, games_per_pod, lead=pod_lead,
        )
    run_kwargs: dict = {"abort_check": abort_check}
    if mode == "1v1":
        run_kwargs["game_format"] = "constructed"
    # Point Forge at the folder the decks are in when that is not the
    # profile's own (empty for the default layout and for test doubles).
    # The compared pair is in ``deck_dir``; the fillers come from the pool
    # under DECK_DIR, which is another folder when the caller staged the
    # pair elsewhere (the web app's deck folder). Forge gets both.
    run_kwargs.update(deck_dir_kwargs(
        runner, [deck_dir, DECK_DIR] if deck_dir is not None else None,
        run_kwargs.get("game_format", "commander")))
    # One Forge call unless a game times out (see _run_pod_games).
    result, run_info = _run_pod_games(
        runner, pod, games_per_pod, run_kwargs, abort_state,
        label=f"Pod {pod_index + 1}/{total_pods}",
    )
    stdout = result.stdout
    pod_aborted = bool(abort_state and abort_state.get("aborted"))
    timeout_salvaged = False
    if pod_aborted and "Match Result:" not in stdout:
        # The abort killed Forge before its trailing summary fired.
        # Stitch in a synthetic one so log_parser can attribute wins.
        stdout = stdout + _synthesize_match_result(abort_state)
    elif result.timed_out and "Match Result:" not in stdout:
        # TIMEOUT path — mirror the abort path above. The watchdog killed
        # Forge before the trailing summary, but any game that DID finish
        # already printed its "Game Result: ... has won!" line. Without
        # synthesis those N games would land in totals as games_completed=N
        # with deck_results=[] — 0 wins for both versions, silently
        # diluting the comparison. Salvage what actually finished.
        salvaged = _salvage_wins_from_stdout(stdout)
        if salvaged["wins_by_seat_name"]:
            stdout = stdout + _synthesize_match_result(salvaged)
            timeout_salvaged = True
    if run_info["salvaged"]:
        timeout_salvaged = True
    parsed = parse(stdout)
    ma = analyze(stdout)
    # What each of the head-to-head pair (always seats 1 and 2) drew /
    # cast / activated, for the "was the added card played?" check
    # (sim_card_use; never raises, None when there is no game log).
    from .sim_card_use import tally_log
    card_use = {seat: tally_log(stdout, seat) for seat in (1, 2)}

    # Failure classification ("no silent failures"). SimResult never
    # raises — it CARRIES the failure in error/returncode/timed_out and
    # it is on us, the consumer, to inspect them. Rules:
    #   - error without timeout        → subprocess never ran / blew up
    #   - nonzero exit (not our abort  → JVM crashed on its own; a real
    #     kill, not a timeout)           crash is not salvageable data
    #     (same policy as forge_runner's A/B path: don't rescue crashes)
    #   - timed out with NOTHING       → pod hung before any game
    #     attributable                   finished; nothing to count
    # A nonzero returncode caused by OUR intra-pod-abort kill is expected
    # and is NOT a failure — the synthesized Match Result covers it.
    pod_failed = False
    failure_reason: Optional[str] = _pod_crash_reason(result, pod_aborted)
    if failure_reason:
        pod_failed = True
    elif result.timed_out and not parsed.deck_results:
        pod_failed = True
        failure_reason = result.error or "timed out with no attributable game results"
    elif not parsed.games_completed and not pod_aborted:
        # Forge ended by itself without playing (a deck it could not
        # load, exit code 0): a failed pod, not "0 games, no error".
        pod_failed = True
        failure_reason = (no_game_error(result.stdout or "", result.stderr or "")
                          or "Forge played no game")

    print(
        f"--- Pod {pod_index + 1}/{total_pods} done in "
        f"{result.duration_sec:.1f}s"
        + (f" (intra-pod abort, {abort_state['games_seen']}/{games_per_pod} games)"
           if pod_aborted else "")
        + (f" (FAILED: {failure_reason})" if pod_failed else "")
        + " ---",
        flush=True,
    )
    return {
        "pod_index": pod_index,
        "pod": pod,
        "duration_sec": round(result.duration_sec, 1),
        "returncode": result.returncode,
        "timed_out": result.timed_out,
        "error": result.error,
        "intra_pod_aborted": pod_aborted,
        # Failure surface for the aggregator + persisted report: the
        # aggregator uses pod_failed to EXCLUDE this pod's games, and the
        # JSON keeps the reason so a post-mortem doesn't need the console.
        "pod_failed": pod_failed,
        "failure_reason": failure_reason,
        "timeout_salvaged": timeout_salvaged,
        # Additive (2026-12-28): how the pod's games were run. A pod with
        # no timeout is one Forge call; each timeout drops the hung game
        # and plays the rest in a new call (see _run_pod_games).
        "games_requested": run_info["games_requested"],
        "timeouts": run_info["timeouts"],
        "stopped_on_timeouts": run_info["stopped_on_timeouts"],
        "forge_calls": run_info["forge_calls"],
        "continuation_error": run_info["continuation_error"],
        "games_actually_played": (
            abort_state["games_seen"] if abort_state else games_per_pod
        ),
        "match": ma.to_dict(),
        # Keep parsed + analyzer outputs around so the parent can run
        # the per-pod aggregator without re-parsing.
        "_parsed": parsed,
        "_analyzed": ma,
        "_card_use": card_use,
    }


def _lock_runner_profile(runner) -> list:
    """Take the profile lock behind ``runner`` for a run that uses that one
    runner for every pod (the one-runner path of a ``parallel=True``
    call; its pods run one after another). Returns the held locks, for
    ``release_profile_pool``.

    WHY: only the isolated parallel path used to lock, so a one-pod or
    ``parallel=False`` compare() and a second sim job could both write the
    same profile. A runner with no ``forge_dir`` (a test double) has no
    profile to fence and gets no lock; a profile another run holds raises
    ``ProfileLockError`` instead of being shared."""
    forge_dir = getattr(runner, "forge_dir", None)
    if forge_dir is None:
        return []
    lock = _try_acquire_profile(forge_dir)
    if lock is None:
        raise ProfileLockError(_all_locked_message([Path(forge_dir)]))
    return [lock]


def _checkout_sequential_runner(runner, is_default: bool) -> "tuple[object, list]":
    """``(runner to use, held locks)`` for the sequential path.

    The runner's own profile is locked when it is free. When another run
    holds it and the runner is the default one (nothing was injected), a
    free profile is taken instead; an injected runner is never swapped, so
    a busy profile raises ``ProfileLockError`` for it."""
    forge_dir = getattr(runner, "forge_dir", None)
    if forge_dir is None:
        return runner, []
    lock = _try_acquire_profile(forge_dir)
    if lock is not None:
        return runner, [lock]
    profiles = [Path(forge_dir)]
    if is_default:
        profiles += [p for p in _discover_profiles(skip_locked=False)
                     if Path(p) != Path(forge_dir)]
    if len(profiles) < 2:
        raise ProfileLockError(_all_locked_message(profiles))
    try:
        locks = acquire_profile_pool(profiles[1:], 1)
    except ProfileLockError:
        raise ProfileLockError(_all_locked_message(profiles)) from None
    try:
        return _runner_for(locks[0].profile), locks
    except BaseException:
        release_profile_pool(locks)
        raise


def compare(
    old_deck: str,
    new_deck: str,
    bracket: int,
    games_per_pod: int = DEFAULT_GAMES_PER_POD,
    filler_pairs: int = DEFAULT_FILLER_PAIRS,
    mode: str = "pod",
    runner: Optional[ForgeRunner] = None,
    out_dir: Path = COMPARE_OUT_DIR,
    deck_dir: Optional[Path] = None,
    parallel: bool = True,
    max_workers: Optional[int] = None,
    early_stop: bool = True,
    seat_parity: int = 0,
    suppress_seat_note: bool = False,
    progress_cb: Optional["Callable[[int, int], None]"] = None,
    runner_profile_locked: bool = False,
) -> ComparisonReport:
    """Run the head-to-head comparison and persist the report.

    ``deck_dir`` overrides the default Commander ``DECK_DIR`` for path
    resolution. Use it when the staged files live elsewhere (e.g. the
    web endpoint's 1v1 mode stages converted decks under
    ``userdata/decks/constructed/`` so Forge's ``-f constructed``
    can find them).

    ``runner`` (default None) injects the ForgeRunner used for every pod;
    None locates the repo-local install. An injected runner is ALWAYS
    honored: parallel dispatch only replaces it with the per-worker
    isolated-profile pool when the runner is a DEFAULT runner for one of
    the discovered vendor profiles — same ``java_path`` and ``forge_jar``
    as ``ForgeRunner.locate()`` / ``for_profile`` would build for that
    profile — i.e. when the pool reproduces it exactly. The pool is then
    rotated to START at that runner's profile, so a deliberate
    ``for_profile(vendor/forgeN)`` choice (e.g. steering clear of
    vendor/forge while a soak occupies it) is respected rather than
    silently mapped back to vendor/forge. Any other runner (a test
    double, a custom java/pinned-jar runner, a custom-profile runner)
    forces the one-runner path, where the pods run one after another on
    that runner, so caller-configured behavior is never silently
    discarded and two Forge processes never share its profile.

    ``parallel`` (default True) dispatches multi-pod runs concurrently
    when the host has a Forge profile for each concurrent pod; with one
    profile (or a caller-configured runner) the pods run one after another.
    Pods are I/O-bound (each spawns a Forge JVM as a subprocess) so a
    threaded executor is sufficient; the GIL is released while the
    subprocess executes. With 2 filler pairs on a 4-core machine,
    expect ~2× wall-clock improvement on pod-mode A/B sims. Pass
    ``parallel=False`` to force the sequential path (used by tests
    that need deterministic logging or by callers that want stable
    progress output).

    ``max_workers`` caps the threadpool size; defaults to
    ``min(len(pods), os.cpu_count() or 4)`` which avoids spawning more
    JVMs than there are CPU cores.

    ``early_stop`` (default True) skips remaining pods once the
    cumulative margin is too large for them to possibly flip the
    verdict (see ``_is_decisive``). Under parallel dispatch only
    NOT-YET-STARTED pods are skipped; pods already in flight run to
    completion (their JVM cost is paid either way) and their games ARE
    absorbed into the report. With the default 2 filler pairs
    the saving is small because both pods already run in parallel;
    the value grows once ``filler_pairs`` is bumped above the core
    count or sequential mode is forced.

    ``seat_parity`` (default 0) shifts the seat-order alternation
    phase: pods whose ``(index + seat_parity)`` is even seat OLD in
    seat 1, odd pods seat NEW in seat 1 (see the alternation block
    below). Callers that run SEVERAL compare() calls with a single pod
    each (meta_test with ``filler_pairs=1``) pass their own call index
    here so the head-to-head seat-1 share still balances across the
    whole batch even though no single call has two pods to alternate.

    ``suppress_seat_note`` (default False) silences the two seat-balance
    console notes (odd-pod-count residual, absorbed-set imbalance) WITHOUT
    touching the report fields. For a direct compare() the notes are the
    only surface a human sees, so they stay on by default. Batch drivers
    that make many single-pod calls (meta_test with filler_pairs=1) would
    otherwise print the odd-pod note once per call — pure spam, since each
    call's "residual" is by design and cancels across the batch. Those
    callers pass True and print ONE aggregate line themselves from the
    ``h2h_seat_balance`` fields.

    ``progress_cb`` (default None) is an optional ``(pods_done,
    pods_total)`` callback fired once per absorbed pod. It exists for the
    web async-sim job registry so a polling client can render
    'running (pod 2/4)…'; it is best-effort telemetry (wrapped so an
    exception in the callback can never break or slow the sim) and has no
    effect on the report.

    ``runner_profile_locked`` (default False): the caller already holds the
    profile lock of the injected ``runner`` (a batch driver that checked
    out one profile per worker, such as meta_test). compare() then runs
    every pod through that runner, one after another whatever ``parallel``
    says, and does not take the lock again (the locks are not
    re-entrant). Leave it False otherwise: compare() then takes the locks
    it needs itself and releases them on every exit.
    """
    if mode not in {"pod", "1v1"}:
        raise ValueError(f"mode must be 'pod' or '1v1', got {mode!r}")
    injected_runner = runner
    if runner is None:
        _refuse_jar_override_outside_vendor()
    runner = runner or ForgeRunner.locate()

    resolved_deck_dir = deck_dir or DECK_DIR
    old_path = resolved_deck_dir / old_deck
    new_path = resolved_deck_dir / new_deck
    if not old_path.exists():
        raise FileNotFoundError(f"old deck not found: {old_deck}")
    if not new_path.exists():
        raise FileNotFoundError(f"new deck not found: {new_deck}")
    if old_deck == new_deck:
        raise ValueError("old and new must be different decks")
    # Sim-time guard on the Name=/stem invariant this function's win
    # attribution depends on (2026-09-03, R3 C-04). Every in-tree writer
    # restamps Name=, but a hand-copied pair (cp v1.dck v2.dck) shares
    # one Name=, and this used to spend the whole run printing
    # "OLD 0 - 0 NEW (TIE)" with nothing said. Raises with the remedy;
    # a deck with no Name= at all only warns (it cannot be verified).
    # 2026-12-30: wins are now attributed by SEAT (see _aggregate_pod), so
    # a Name= that differs from the file name, or one shared by both
    # files, no longer loses or mixes up a win and is no reason to refuse
    # the run (128 of the owner's 506 decks have such a Name=). Said, not
    # raised; the check itself is unchanged for other callers.
    try:
        for note in check_compare_name_alignment(old_path, new_path):
            print(f"NOTE: {note.split(';')[0]}; wins are attributed by seat, "
                  f"so the result is not affected.", flush=True)
    except ValueError as exc:
        print(f"NOTE: {str(exc).split(' - ')[0]}. Wins are attributed by "
              f"seat, so the result is not affected; the per-deck flow "
              f"report follows the printed name and may be incomplete.",
              flush=True)
    # Fail before any game when a compared deck holds a card line Forge
    # would drop (a double-faced card written "Front // Back"): the run
    # would compare lists that are not the ones on disk (2026-12-28).
    from . import forge_names
    compared_name_check = forge_names.check_sim_decks([old_path, new_path])

    old_norm = _normalize(old_deck)
    new_norm = _normalize(new_deck)

    report = ComparisonReport(
        old_deck=old_deck,
        new_deck=new_deck,
        bracket=bracket,
        timestamp=datetime.now(timezone.utc).isoformat(),
        mode=mode,
        games_per_pod=games_per_pod,
        old_stats=VersionStats(deck_filename=old_deck),
        new_stats=VersionStats(deck_filename=new_deck),
    )
    report.card_diff = diff_decks(old_path, new_path)
    from .sim_evidence import weak_evidence_for_paths
    report.evidence_caution = weak_evidence_for_paths(old_path, new_path)

    won_turns: dict[str, list[int]] = {"old": [], "new": []}
    lost_turns: dict[str, list[int]] = {"old": [], "new": []}
    ending_lives: dict[str, list[int]] = {"old": [], "new": []}
    damages: dict[str, list[int]] = {"old": [], "new": []}

    if mode == "1v1":
        pods = [[old_deck, new_deck]]
        report.filler_pairs_used = []
    else:
        pairs = _pick_filler_pairs(bracket, exclude=[old_deck, new_deck], num_pairs=filler_pairs)
        report.filler_pairs_used = pairs
        pods = [[old_deck, new_deck, *pair] for pair in pairs]
    # Fail loudly rather than seat a filler whose FILE name equals a
    # compared deck's once prefix and bracket tag are stripped (see
    # run_match.drop_name_collisions): reports and records key on it.
    for pod in pods:
        assert_no_name_collision(pod, [old_deck, new_deck])
    # Filler seats get the same name check, as a warning: the run goes on.
    # A filler is read from the compared pair's folder when it is there,
    # else from the pool's folder (DECK_DIR), the same order Forge is given.
    filler_paths = [
        (resolved_deck_dir / name if (resolved_deck_dir / name).is_file()
         or not (DECK_DIR / name).is_file() else DECK_DIR / name)
        for pod in pods for name in pod
        if name not in (old_deck, new_deck)]
    report.forge_name_check = forge_names.check_sim_decks([], filler_paths)
    report.forge_name_check["unresolved"] = {
        **compared_name_check["unresolved"],
        **report.forge_name_check["unresolved"],
    }
    unsupported_raw: list[str] = []

    # Seat-order alternation — first-player-bias fix. Forge does NOT
    # randomize turn order by seat: seat 1 is on the play for every game
    # of an invocation. forge_runner.run_ab_simulation established the
    # precedent — it explicitly alternates the head-to-head pair per game
    # ("Alternate seat order — even iters: A first; odd iters: B first")
    # for exactly this reason. compare() can't do per-game alternation
    # because all games_per_pod games of a pod share ONE Forge invocation
    # with one fixed seat order, so pod-level parity is the correct
    # granularity here: even (index + seat_parity) seats OLD first, odd
    # seats NEW first. With an even pod count the first-player advantage
    # cancels exactly. The filler pair stays in seats 3+4 either way,
    # matching run_ab_simulation ("The filler pair stays in seats 3+4 in
    # both cases; only the head-to-head pair flips").
    #
    # Without this, the old deck sat in seat 1 for EVERY game of EVERY
    # pod, tilting every compare()-based verdict (iteration_loop, web
    # propose_swap) toward "reverted" by pure turn-order advantage.
    #
    # Attribution is unaffected by the flip: _aggregate_pod keys on
    # normalized deck NAMES from the Match Result / Game Result lines,
    # never on seat number. We flip the pod lists in place BEFORE
    # dispatch so every downstream record of the pod (the runner call,
    # pr["pod"], report.pods, pod_failures) reads the true seat order.
    for i, pod in enumerate(pods):
        if (i + seat_parity) % 2 == 1:
            pod[0], pod[1] = pod[1], pod[0]
    if len(pods) % 2 == 1 and not suppress_seat_note:
        # Odd pod count: alternation can't cancel exactly — one side gets
        # ceil(n/2) seat-1 pods, the other floor(n/2). Surface the
        # residual so a razor-thin verdict can be read with that grain
        # of salt (a single pod, e.g. 1v1 or filler_pairs=1, is the
        # degenerate case: the noted deck holds seat 1 for the whole run).
        # Batch drivers that intentionally make many single-pod calls
        # (meta_test) suppress this per-call note and print one aggregate
        # line instead — see the suppress_seat_note docstring.
        extra_label, extra_deck = (
            ("OLD", old_deck) if seat_parity % 2 == 0 else ("NEW", new_deck)
        )
        print(
            f"NOTE: odd pod count ({len(pods)}) - seat-order alternation "
            f"leaves {extra_label} ({extra_deck}) with the extra seat-1 "
            f"(first-player) pod.",
            flush=True,
        )

    # Dispatch pods. With parallel=True and a Forge profile per worker we
    # run pods concurrently in a threadpool — each one spawns its own
    # Forge subprocess so the GIL doesn't bottleneck. With one profile,
    # parallel=False or len(pods)==1 the pods run one after another.
    #
    # Aggregation happens as each pod completes (instead of in a
    # second pass after all pods finish) so the early-stop check can
    # see cumulative wins after every pod and skip remaining work.
    report.pods_planned = len(pods)
    completed_pods: dict[int, dict] = {}
    # Running per-card tally of the NEW list over the counted pods
    # (sim_card_use); a one-slot list so _absorb can rebind it.
    from .sim_card_use import merge_tallies as _merge_card_use
    new_use: list = [None]
    # A caller that holds the runner's profile lock gets every pod on that
    # one runner, one after another: the parallel paths would either check
    # out other profiles (and trip over the caller's own lock) or run
    # several Forge processes in the one profile.
    use_parallel = parallel and len(pods) > 1 and not runner_profile_locked

    # Finished pods' final tallies, read by every running pod's abort
    # check: a pod stops early only when the lead across ALL pods exceeds
    # all games still unplayed across ALL pods (2026-12-28).
    pod_lead = _CrossPodLead(len(pods), games_per_pod, old_deck, new_deck)

    def _absorb(pr: dict) -> None:
        """Absorb one pod, then publish the new totals to ``pod_lead``."""
        _absorb_pod(pr)
        pod_lead.update(report.old_stats.wins, report.new_stats.wins,
                        len(completed_pods))

    def _absorb_pod(pr: dict) -> None:
        """Apply one pod result to the cumulative report. Returns nothing
        — mutates `report`, `won_turns`, `lost_turns`, `ending_lives`,
        `damages` in place."""
        parsed = pr.pop("_parsed")
        ma = pr.pop("_analyzed")
        card_use = pr.pop("_card_use", None) or {}
        unsupported_raw.extend(parsed.unsupported_cards)
        pr["pod_index"] = pr["pod_index"] + 1   # display is 1-based
        # Seat-order provenance: pr["pod"] already lists the TRUE seat
        # order (pods are flipped in place before dispatch), but make
        # the head-to-head orientation explicit so post-mortems don't
        # have to compare pod[0] against the report header to know who
        # was on the play.
        pr["h2h_seat_order"] = (
            "new_first" if pr["pod"] and pr["pod"][0] == new_deck else "old_first"
        )
        completed_pods[pr["pod_index"] - 1] = pr
        if pr["pod_failed"]:
            # No silent failures: a crashed or dead-timed-out pod must not
            # contribute to total_games. parse() counts per-game lines into
            # games_completed even when no Match Result attributed a winner
            # (deck_results=[] → draws property reads 0), so folding the pod
            # in would add N games with 0 wins for BOTH versions — silently
            # dragging both win rates toward zero. Exclude it, record the
            # failure on the report, and warn loudly.
            report.failed_pods += 1
            report.excluded_games += parsed.games_completed
            report.pod_failures.append({
                "pod_index": pr["pod_index"],
                "pod": pr["pod"],
                "reason": pr["failure_reason"],
                "returncode": pr["returncode"],
                "timed_out": pr["timed_out"],
                "unattributed_games": parsed.games_completed,
            })
            print(
                f"WARNING: pod {pr['pod_index']}/{len(pods)} FAILED and is "
                f"EXCLUDED from the comparison: {pr['failure_reason']} "
                f"({parsed.games_completed} unattributed game(s) discarded).",
                flush=True,
            )
            return
        if pr["timed_out"]:
            # The pod hit the watchdog but finished games WERE attributed
            # (either a synthesized Match Result or Forge's own trailing
            # line made it out). Those results are real — count them — but
            # flag the truncation so the verdict isn't mistaken for a
            # full-length run.
            report.timed_out_pods += 1
            print(
                f"WARNING: pod {pr['pod_index']}/{len(pods)} TIMED OUT "
                f"mid-run; salvaged {parsed.games_completed} finished "
                f"game(s) of {games_per_pod} requested.",
                flush=True,
            )
        report.total_games += parsed.games_completed
        report.draws += parsed.draws
        report.clock_draws += parsed.clock_draws
        report.crashed_games += getattr(parsed, "crashed_games", 0)
        report.true_draws += getattr(parsed, "true_draws", 0)
        if getattr(parsed, "crashed_games", 0):
            print(
                f"WARNING: pod {pr['pod_index']}/{len(pods)}: "
                f"{parsed.crashed_games} game(s) crashed inside Forge (ended "
                f"with every remaining player marked as the winner). They "
                f"are counted as draws; the winner Forge named gets no win.",
                flush=True,
            )
        if new_deck in pr["pod"]:
            # Seat of the NEW list in this pod (pods alternate the pair).
            new_use[0] = _merge_card_use(
                new_use[0], card_use.get(pr["pod"].index(new_deck) + 1))
        old_seat, new_seat = _h2h_seats(pr["pod"], old_norm, new_norm)
        for d in parsed.deck_results:
            side = ("old" if d.seat == old_seat
                    else "new" if d.seat == new_seat else None)
            if side is None:
                continue
            report.clock_named_wins[side] += parsed.clock_draw_named_wins.get(d.seat, 0)
            report.crash_named_wins[side] += getattr(
                parsed, "crash_named_wins", {}).get(d.seat, 0)
        # Forge refused a card of a compared deck (seen only once it has
        # loaded the decks): the pod played another list than the one on
        # disk, so nothing is comparable. Same refusal as the pre-run
        # name check, which raises before any game.
        pod_unsupported = forge_names.unsupported_report(
            parsed.unsupported_cards, [old_path, new_path],
            compared=[old_deck, new_deck])
        if any(row.get("compared") for row in pod_unsupported):
            for line in forge_names.unsupported_lines(pod_unsupported):
                print(line, flush=True)
            raise forge_names.ForgeNameError(
                "not comparable: Forge refused "
                + "; ".join(f"{r['card']} ({', '.join(r['decks'])})"
                            for r in pod_unsupported if r.get("compared"))
                + " and played the deck without it. No verdict is written. "
                "Remove or fix the card(s) (a 'Front // Back' name: "
                f"{forge_names.REPAIR_COMMAND} --apply) and run again.")
        _aggregate_pod(
            report.old_stats, report.new_stats,
            parsed, ma, old_norm, new_norm,
            won_turns, lost_turns, ending_lives, damages,
            pod=pr["pod"],
        )

    def _check_early_stop() -> bool:
        """True if the verdict is locked in and no remaining pod could
        flip it. Skipped on the first pod to avoid early-stopping on
        a single noisy result."""
        if not early_stop:
            return False
        if len(completed_pods) <= 1:
            return False
        remaining = len(pods) - len(completed_pods)
        games_remaining = remaining * games_per_pod
        return _is_decisive(
            report.old_stats.wins, report.new_stats.wins, games_remaining,
        )

    def _fire_progress() -> None:
        """Report coarse pod-completion progress to an optional caller
        (the web async-sim job registry, 2026-07-21). Fires once per
        absorbed pod with (pods_done, pods_total). Wrapped so a buggy
        callback can never break — or even slow — the simulation: progress
        reporting is strictly best-effort telemetry."""
        if progress_cb is None:
            return
        try:
            progress_cb(len(completed_pods), len(pods))
        except Exception:  # noqa: BLE001 - telemetry must never break a sim
            pass

    def _run_pods_in_turn(seq_runner) -> None:
        """Run every pod on ``seq_runner``, one after another, stopping
        once the verdict is locked in. The caller holds the profile lock."""
        for i, pod in enumerate(pods):
            _absorb(
                _run_one_pod(seq_runner, pod, mode, games_per_pod, i, len(pods),
                             pod_lead=pod_lead, deck_dir=resolved_deck_dir),
            )
            _fire_progress()
            remaining = len(pods) - len(completed_pods)
            # Only flag early-stop when there are still pods we can
            # actually skip; otherwise the decisive check just
            # confirms we ran the planned number.
            if remaining > 0 and _check_early_stop():
                report.stopped_early = True
                print(
                    f"--- Early stop: verdict locked in, "
                    f"skipped {remaining} remaining pod(s) ---",
                    flush=True,
                )
                break

    if use_parallel:
        workers = max_workers or min(len(pods), os.cpu_count() or 4)
        # PER-WORKER FORGE PROFILES (recommendation #3): pods run at the
        # same time only when each has a Forge profile of its own.
        #
        # run_ab_batch / run_ab_parallel already refuse to let two Forge
        # instances share a profile ("they'd collide on the deck dir, cache,
        # and forge.log" — ForgeRunner.for_profile) and hand each worker its
        # own cwd-isolated vendor/forge{N} profile. compare() historically ran
        # EVERY pod inside the one shared profile and accepted that collision.
        # Re-examining the three surfaces with the fix in hand:
        #   - deck dir: always safe — compare() writes nothing during dispatch;
        #     every pod only READS .dck files staged before the first submit.
        #   - cache: read-mostly in headless sim (card DB/pics warmed long
        #     before any compare()); isolated profiles remove even the cold-
        #     start race since each has its own userdata/.
        #   - forge.log: the ONLY genuinely unavoidable collision under a
        #     shared profile — every JVM appends to the one userdata/forge.log,
        #     making a per-pod tail an unattributable interleaving. Giving each
        #     worker its own profile removes it: nobody else writes this
        #     profile's forge.log while the pod runs, so the REAL tail is
        #     attributable again.
        #
        # We reuse forge_batch's OWN discovery (_discover_profiles: vendor/
        # forge, forge2..N) rather than duplicate it, so this dispatch and
        # run_ab_parallel agree on what a profile is and where it lives.
        #
        # RAW layout on purpose (skip_locked=False, 2026-12-28). Discovery
        # that hides busy profiles made two things go wrong here: an
        # injected default runner whose profile another job holds was no
        # longer "in" the list, so every pod fell back to running UNLOCKED
        # in that busy profile while free ones sat idle; and the "all
        # profiles locked" error could never fire. acquire_profile_pool
        # below is the fence: it skips busy profiles and raises when none
        # is free.
        profiles = _discover_profiles(skip_locked=False)
        # An explicitly injected ``runner`` may only be superseded by the
        # per-worker profile pool when the pool actually REPRODUCES it — a
        # forge_dir that happens to match a discovered profile is NOT enough.
        # Coverage requires the injection to be a DEFAULT runner for that
        # profile: same java_path and forge_jar as _runner_for
        # (ForgeRunner.locate() / for_profile) would build for it. A runner
        # carrying a custom java or a caller-pinned jar — like any test
        # double, or a runner bound to a profile outside the vendor/ layout —
        # embodies caller behavior the pool cannot reproduce and must never
        # be silently ignored: take the one-runner fallback so every pod
        # runs through it, one after another.
        #
        # When the injection IS a default runner for a NON-primary profile
        # (for_profile(vendor/forgeN) — e.g. deliberately steering clear of
        # vendor/forge while a soak occupies it), the caller's PROFILE choice
        # is part of that behavior too: rotate the discovered list so the
        # pool (profiles[:workers]) starts at the injected profile instead of
        # defaulting back to vendor/forge. For the primary profile
        # (ForgeRunner.locate(), forge_dir == vendor/forge — the web path)
        # the rotation is the identity, so that caller keeps the exact
        # per-worker pool it gets today.
        runner_is_pool_covered = injected_runner is None
        if not runner_is_pool_covered:
            injected_dir = getattr(injected_runner, "forge_dir", None)
            if injected_dir in profiles:
                try:
                    default_runner = _runner_for(injected_dir)
                except Exception:
                    # Can't even build the default runner for this profile —
                    # then the pool certainly can't reproduce the injection.
                    default_runner = None
                if default_runner is not None and (
                    getattr(injected_runner, "java_path", None)
                    == getattr(default_runner, "java_path", None)
                    and getattr(injected_runner, "forge_jar", None)
                    == getattr(default_runner, "forge_jar", None)
                ):
                    runner_is_pool_covered = True
                    pivot = profiles.index(injected_dir)
                    profiles = profiles[pivot:] + profiles[:pivot]
        isolated = len(profiles) >= 2 and runner_is_pool_covered
        if (
            runner_is_pool_covered and len(profiles) == 1
            and is_profile_locked(profiles[0])
        ):
            # One profile on this host and another sim is in it: say so
            # instead of writing into a live JVM's profile.
            raise ProfileLockError(_all_locked_message(profiles))
        free_runners: "Optional[queue.Queue]" = None
        profile_locks: list = []
        if isolated:
            # WORKER-vs-POD assignment (think carefully — this is the crux).
            # A profile may be used by at most ONE pod at a time: concurrent
            # writers to its forge.log is precisely the collision we are
            # removing. So we assign a profile PER CONCURRENT WORKER, never per
            # pod. Cap the pool at the profiles the host actually has (mirroring
            # run_ab_parallel's "cap concurrency at len(profiles)" — it never
            # synthesizes profiles it lacks) and hand out one runner per profile
            # through a queue. Because max_workers == len(pool_runners), the
            # executor runs at most that many pods at once, so free_runners.get()
            # always finds a runner and every IN-FLIGHT pod holds a DISTINCT
            # profile. When pods > profiles the surplus pods queue in the
            # executor; a runner returned to the queue by a finished pod is
            # safely REUSED serially by the next waiting pod — the prior pod's
            # Forge process has already exited and is done writing that profile's
            # forge.log, so there is no live overlap. (Same free-queue pattern as
            # run_ab_batch, which multiplexes many ABJobs over few profile-bound
            # runners.)
            workers = min(workers, len(profiles))
            # CROSS-PROCESS FENCE. The free-runner queue below only fences the
            # pods of THIS compare() call — a second background sim job (the
            # web UI launches them) or a concurrent CLI run re-enumerates the
            # same vendor/forge* dirs and would happily pick the profile whose
            # forge.log a live JVM here is writing. Take the advisory lock on
            # each pooled profile and hold it until the dispatch below is done;
            # profiles another process owns are skipped (we simply run
            # narrower), and if EVERY profile is busy acquire_profile_pool
            # raises ProfileLockError with an actionable message rather than
            # letting two sims collide (or queueing behind a multi-hour soak).
            profile_locks = acquire_profile_pool(profiles, workers)
            try:
                pool_profiles = [lk.profile for lk in profile_locks]
                workers = len(pool_profiles)
                pool_runners = [_runner_for(p) for p in pool_profiles]
            except BaseException:
                # Pool construction failed AFTER we took the locks (e.g.
                # _runner_for can't find the jar) — drop them before the
                # exception leaves, or the profiles stay fenced for 6h.
                release_profile_pool(profile_locks)
                raise
            free_runners = queue.Queue()
            for _pooled in pool_runners:
                free_runners.put(_pooled)
            print(
                f"\n--- Dispatching {len(pods)} pods in parallel "
                f"(workers={workers}, {len(pool_runners)} isolated Forge "
                f"profile(s)) ---",
                flush=True,
            )
        else:
            # FALLBACK: a single Forge profile on this host (the common
            # single-install box, and every offline test), OR an injected
            # runner the pool can't reproduce (see runner_is_pool_covered
            # above). There is one runner, so one profile, and two Forge
            # processes must never share a profile: the pods run one after
            # another on ``runner`` (2026-12-28; they used to run at the
            # same time inside that profile). With one profile
            # run_ab_parallel likewise runs a single serial chunk.
            #
            # The profile is fenced against OTHER runs for the whole
            # dispatch (released by the ``finally`` below).
            if not runner_profile_locked:
                profile_locks = _lock_runner_profile(runner)
            print(
                f"\n--- Running {len(pods)} pods one after another "
                f"(one Forge profile for this run) ---",
                flush=True,
            )

        def _run_pod_isolated(i: int, pod: list[str]) -> dict:
            """Isolated-mode worker: borrow a free profile-bound runner for the
            WHOLE sim, then return it. Bracketing get()/put() around the entire
            _run_one_pod call keeps the profile exclusively held across its full
            lifetime — deck read -> forge.log write -> tail read — so no sibling
            pod ever touches this forge.log concurrently, and the tail this
            pod reads is its own."""
            assert free_runners is not None  # only called on the isolated path
            pooled = free_runners.get()
            try:
                return _run_one_pod(
                    pooled, pod, mode, games_per_pod, i, len(pods),
                    pod_lead=pod_lead, deck_dir=resolved_deck_dir,
                )
            finally:
                free_runners.put(pooled)

        try:
            if not isolated:
                _run_pods_in_turn(runner)
            else:
                with ThreadPoolExecutor(max_workers=workers) as ex:
                    # Each pod takes its own profile from the free-runner queue
                    # inside _run_pod_isolated (one profile per worker, real tail).
                    futures = {
                        ex.submit(_run_pod_isolated, i, pod): i
                        for i, pod in enumerate(pods)
                    }
                    # `stop_decided` latches the first decisive verdict so late
                    # absorptions can't re-trigger (or un-trigger) the early-stop
                    # decision: after the cancel sweep every future is done,
                    # running, or cancelled — there is nothing left to cancel, and
                    # nothing restarts a cancelled future.
                    stop_decided = False
                    for fut in as_completed(futures):
                        if fut.cancelled():
                            # Cancelled == never started (Future.cancel() only
                            # succeeds on not-yet-running futures), so there is no
                            # result to absorb — and .result() would raise
                            # CancelledError. Skipping here can't misalign the
                            # report: _absorb keys completed_pods on each result's
                            # OWN pod_index, so absent indices simply don't appear.
                            continue
                        _absorb(fut.result())
                        _fire_progress()
                        if stop_decided or not _check_early_stop():
                            continue
                        # Verdict locked in. Cancel any still-QUEUED pods —
                        # already-running pods can't be interrupted (the Forge
                        # subprocess won't honor a thread cancel), so their full
                        # wall-clock cost is paid regardless of what we do next.
                        # That is exactly why we do NOT `break` here: the old
                        # break-out still blocked on the executor's shutdown join
                        # for as long as the in-flight JVMs took, but silently
                        # threw their fully-played games away. Keep draining
                        # as_completed instead and absorb in-flight pods through
                        # the same _absorb path (same failure classification, same
                        # seat/pod-index bookkeeping) when they land.
                        stop_decided = True
                        canceled = sum(1 for f in futures if f.cancel())
                        if canceled:
                            report.stopped_early = True
                            print(
                                f"--- Early stop: verdict locked in, canceled "
                                f"{canceled} pending pod(s); draining pods already "
                                f"in flight ---",
                                flush=True,
                            )
        finally:
            # Release on EVERY exit path — clean finish, early-stop
            # cancel sweep, or an exception out of a pod — so a crashed
            # run can never brick a profile for the next sim.
            release_profile_pool(profile_locks)
    else:
        # Same fence as the parallel paths: hold the profile lock while the
        # pods run, release it on every exit.
        seq_locks: list = []
        if not runner_profile_locked:
            runner, seq_locks = _checkout_sequential_runner(
                runner, injected_runner is None)
        try:
            _run_pods_in_turn(runner)
        finally:
            release_profile_pool(seq_locks)

    # Order completed pods by their original index so the report's
    # `pods` list lines up with `filler_pairs_used`.
    for idx in sorted(completed_pods):
        report.pods.append(completed_pods[idx])

    # Absorbed-set seat balance. The odd-pod-count note above reasons
    # about the PLANNED pod list; the pods that actually fed the verdict
    # can be a different set — early-stop (parallel cancel or sequential
    # break) drops trailing pods and failed pods are excluded — so an
    # even PLAN can still yield an imbalanced ABSORBED set with no
    # warning. Count the head-to-head orientation of every non-failed
    # absorbed pod (h2h_seat_order is stamped in _absorb from the true,
    # already-flipped seat list) and surface the residual when it can
    # actually color the verdict.
    for pr in report.pods:
        if not pr["pod_failed"]:
            report.h2h_seat_balance[pr["h2h_seat_order"]] += 1
    from .sim_card_use import added_card_use_for_paths
    report.added_card_use = added_card_use_for_paths(new_use[0], old_path, new_path)
    bal_old = report.h2h_seat_balance["old_first"]
    bal_new = report.h2h_seat_balance["new_first"]
    # Planned split under the same parity, for the "differs from plan"
    # check: even (i + seat_parity) pods seat OLD first (the alternation
    # loop above), so the plan gives OLD first in ceil-or-floor(n/2) pods
    # depending on the phase.
    planned_old = sum(
        1 for i in range(report.pods_planned) if (i + seat_parity) % 2 == 0
    )
    planned_new = report.pods_planned - planned_old
    # Two triggers, matching how the imbalance arises:
    #   |old - new| > 1  — a residual of 1 is unavoidable for any odd
    #                      absorbed count and (when planned) is already
    #                      covered by the odd-pod-count note; >1 means
    #                      one side got at least two extra on-the-play
    #                      pods, which alternation can never produce.
    #   absorbed != plan — early-stop/failures changed the set, so the
    #                      planned-parity reasoning (and the note above,
    #                      or its silence) no longer describes reality.
    # (bal_old or bal_new) guard: when EVERY pod failed nothing was
    # absorbed at all — the verdict is already loudly flagged as built on
    # zero games, and a "0/0 seat split" note would be noise on top.
    if not suppress_seat_note and (bal_old or bal_new) and (
        abs(bal_old - bal_new) > 1
        or (bal_old, bal_new) != (planned_old, planned_new)
    ):
        print(
            f"NOTE: absorbed-pod seat balance - OLD on the play in "
            f"{bal_old} pod(s), NEW in {bal_new} (planned "
            f"{planned_old}/{planned_new}); early stop and/or excluded "
            f"pods changed the seat-1 split, so read a razor-thin margin "
            f"with the first-player residual in mind.",
            flush=True,
        )

    # Finalize derived averages.
    for stats, target in [(report.old_stats, "old"), (report.new_stats, "new")]:
        if ending_lives[target]:
            stats.avg_ending_life = round(sum(ending_lives[target]) / len(ending_lives[target]), 1)
        if damages[target]:
            stats.avg_damage_taken = round(sum(damages[target]) / len(damages[target]), 1)
        if won_turns[target]:
            stats.avg_turns_when_won = round(sum(won_turns[target]) / len(won_turns[target]), 1)
        if lost_turns[target]:
            stats.avg_turns_when_lost = round(sum(lost_turns[target]) / len(lost_turns[target]), 1)

    # Surface pod failures one more time at the end — per-pod warnings can
    # scroll away under parallel pod output, and this is the last thing the
    # user reads before the verdict line.
    if report.failed_pods:
        print(
            f"\nWARNING: {report.failed_pods}/{report.pods_planned or len(report.pods)} "
            f"pod(s) failed and were excluded "
            f"({report.excluded_games} unattributed game(s) discarded). "
            f"The verdict is based on {report.total_games} attributed game(s) only.",
            flush=True,
        )

    # Cards Forge refused to load: said, and kept in the report.
    report.unsupported_cards = forge_names.unsupported_report(
        unsupported_raw, [old_path, new_path, *filler_paths],
        compared=[old_deck, new_deck],
    )
    for line in forge_names.unsupported_lines(report.unsupported_cards):
        print(line, flush=True)

    # Persist.
    out_dir.mkdir(parents=True, exist_ok=True)
    old_stem = re.sub(r"[^\w-]+", "_", Path(old_deck).stem).strip("_") or "old"
    new_stem = re.sub(r"[^\w-]+", "_", Path(new_deck).stem).strip("_") or "new"
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = out_dir / f"{old_stem}__vs__{new_stem}_B{bracket}_{ts}.json"
    out_path.write_text(report.to_json(), encoding="utf-8")
    print(f"\nWrote comparison report: {out_path}", flush=True)
    return report


def _refuse_jar_override_outside_vendor() -> None:
    """Fail early when the jar override points outside ``vendor/forge``.

    2026-12-20. WHY: the override moves Forge's working directory to the
    jar's own folder, but the pair, the filler pool and the report all live
    under ``vendor/forge/userdata``. Forge would then start in a directory
    with none of the decks and every pod would end as a start-up exit. To
    compare on the patched build, build it INTO ``vendor/forge`` (the
    patched-forge action's ``dest``) and keep the override pointed at the
    jar there: it is what stamps the rows as patched games."""
    override = os.environ.get(FORGE_JAR_ENV, "").strip()
    if not override:
        return
    if Path(override).expanduser().resolve().parent != VENDOR_FORGE.resolve():
        raise RuntimeError(
            f"{FORGE_JAR_ENV} selects a jar outside {VENDOR_FORGE}; commander-compare "
            "keeps its decks there. Build or copy the patched Forge (jar and res/) into "
            f"{VENDOR_FORGE} and keep {FORGE_JAR_ENV} pointed at the jar inside it."
        )


def _flow_reports(old_deck: str, new_deck: str, log_dir: Path, deck_dir: Path = DECK_DIR,
                  forge_res: Optional[Path] = None, max_cards: int = 40) -> str:
    """``commander-flow`` reports for both versions, from the saved game logs.

    2026-12-20. WHY: an A/B result says which version wins; with the patched
    build it should also say how each version played (commander turn, mana
    left unused, cards held) so a win-rate change can be read against it.
    Both decks sit at the same tables, so one set of logs serves both."""
    from . import flow_report

    texts = []
    for path in sorted(log_dir.glob("game_*.log"),
                       key=lambda p: int(re.sub(r"\D", "", p.stem) or 0)):
        texts.append(path.read_text(encoding="utf-8", errors="replace"))
    out: list[str] = []
    for label, deck in (("old", old_deck), ("new", new_deck)):
        stem = Path(deck).stem
        out.append(f"== FLOW REPORT BEGIN ({label}: {stem}) ==")
        if not texts:
            out.append(f"no saved game logs under {log_dir}")
        else:
            decklist = None
            hints = None
            deck_path = deck_dir / deck
            if deck_path.is_file():
                decklist = flow_report.read_decklist(deck_path)
                if forge_res is not None and forge_res.is_dir():
                    hints = flow_report.read_ai_hints(
                        decklist["commanders"] + decklist["main"], forge_res)
            # Seats alternate between pods; follow the deck, not the seat.
            report = flow_report.build_report(flow_report.unify_seat(texts, stem), deck=stem,
                                              decklist=decklist, ai_hints=hints)
            if report.get("error"):
                out.append(f"no flow report: {report['error']}")
            else:
                out.append(flow_report.render_text(report, max_cards))
        out.append(f"== FLOW REPORT END ({label}) ==")
    return "\n".join(out)


def _format_summary(report: ComparisonReport) -> str:
    lines = []
    lines.append(f"=== Comparison: B{report.bracket} | mode={report.mode} ===")
    lines.append(f"Old: {report.old_deck}")
    lines.append(f"New: {report.new_deck}")
    lines.append(f"Pods: {len(report.pods)} x {report.games_per_pod} games = {report.total_games} total ({report.draws} draws)")
    rate = report.clock_draw_rate
    lines.append(
        f"Stopped by Forge's clock: {report.clock_draws} of {report.total_games} games"
        + (f" ({rate * 100:.0f}%)" if rate is not None else "")
        + " - counted as draws, not wins"
        + (f" (Forge named a winner in {sum(report.clock_named_wins.values())}: "
           f"old {report.clock_named_wins['old']}, new {report.clock_named_wins['new']}, "
           f"the rest filler seats or none)"
           if report.clock_draws else "")
    )
    lines.append(
        f"Head-to-head: OLD {report.old_stats.wins} - {report.new_stats.wins} NEW  "
        f"(winner: {report.winner.upper()}, margin {report.margin})"
    )
    # Failure telemetry belongs right under the verdict line — a verdict
    # built on half the requested pods reads very differently.
    if report.failed_pods or report.timed_out_pods:
        lines.append(
            f"!! {report.failed_pods} failed pod(s) EXCLUDED "
            f"({report.excluded_games} unattributed game(s) discarded), "
            f"{report.timed_out_pods} timed-out pod(s) truncated."
        )
        for f in report.pod_failures:
            lines.append(f"!!   pod {f['pod_index']}: {f['reason']}")
    from .forge_names import unsupported_lines
    lines.extend("!! " + ln for ln in unsupported_lines(
        getattr(report, "unsupported_cards", None)))
    from .sim_evidence import caution_lines
    lines.extend(caution_lines(report.evidence_caution))
    # Added card never played: a NEW loss or a tie is "not tested", not a
    # mark against the card (sim_card_use). The numbers above stand.
    from .sim_card_use import card_use_lines, is_not_tested
    use = getattr(report, "added_card_use", None)
    if is_not_tested(use) and report.winner != "new":
        lines.append("Read this result as NOT TESTED, not as "
                     + ("\"the new list is worse\"." if report.winner == "old"
                        else "\"no difference\"."))
    lines.extend(card_use_lines(use))
    lines.append("")
    lines.append("Per-version detail:")
    for label, stats in [("old", report.old_stats), ("new", report.new_stats)]:
        lines.append(f"  {label}: {stats.wins}W / {stats.eliminations}E / "
                     f"avg_life={stats.avg_ending_life}, avg_dmg={stats.avg_damage_taken}, "
                     f"avg_turns_won={stats.avg_turns_when_won}, "
                     f"avg_turns_lost={stats.avg_turns_when_lost}, "
                     f"fastest_elim={stats.fastest_elimination_turn}")
    if report.card_diff.get("added") or report.card_diff.get("removed"):
        lines.append("")
        lines.append("Card delta:")
        for c in report.card_diff.get("removed", []):
            lines.append(f"  - {c}")
        for c in report.card_diff.get("added", []):
            lines.append(f"  + {c}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="compare_versions")
    p.add_argument("--old", required=True, help="Filename of the OLD deck version (.dck under commander/).")
    p.add_argument("--new", required=True, help="Filename of the NEW deck version.")
    p.add_argument("--bracket", type=int, required=True)
    p.add_argument("--games", type=int, default=DEFAULT_GAMES_PER_POD,
                   help=f"Games per pod (default {DEFAULT_GAMES_PER_POD}).")
    p.add_argument("--filler-pairs", type=int, default=DEFAULT_FILLER_PAIRS,
                   help=f"Number of filler-pair pods to run (default {DEFAULT_FILLER_PAIRS}).")
    p.add_argument("--mode", choices=["pod", "1v1"], default="pod",
                   help="'pod' = 4-player same-table comparison (default); '1v1' = Forge constructed 2-deck.")
    p.add_argument(
        "--keep-logs", action="store_true",
        help="Persist each game's raw Forge log under "
             "~/.commander-builder/replays/ for the web Replays viewer "
             "(FP-016; same as COMMANDER_BUILDER_KEEP_GAME_LOGS=1).",
    )
    p.add_argument("--flow-cards", type=int, default=40,
                   help="Card rows per flow report (only with COMMANDER_BUILDER_FORGE_FLOW=1 "
                        "on the patched Forge).")
    args = p.parse_args(argv)

    # Flow logging on the patched build implies keeping the per-game logs:
    # the flow reports printed below are built from them (2026-12-20).
    flow = flow_logging_enabled()
    if args.keep_logs or flow:
        # The recorder reads the env at record time (forge_runner seam), so
        # flipping it here covers every pod this invocation dispatches —
        # including the threaded parallel path.
        os.environ["COMMANDER_BUILDER_KEEP_GAME_LOGS"] = "1"

    from .forge_names import ForgeNameError
    try:
        report = compare(
            old_deck=args.old,
            new_deck=args.new,
            bracket=args.bracket,
            games_per_pod=args.games,
            filler_pairs=args.filler_pairs,
            mode=args.mode,
        )
    except ForgeNameError as exc:
        # A compared deck holds a card line Forge would drop: the message
        # names the repair command. Clean exit, not a traceback.
        print(f"ERROR: {exc}", flush=True)
        return 2
    summary = _format_summary(report)
    try:
        print("\n" + summary)
    except UnicodeEncodeError:
        import sys
        sys.stdout.buffer.write(("\n" + summary + "\n").encode("utf-8", errors="replace"))
    if flow:
        from . import replay_store
        text = _flow_reports(args.old, args.new, replay_store._get_process_run().dir,
                             forge_res=VENDOR_FORGE / "res", max_cards=args.flow_cards)
        try:
            print("\n" + text)
        except UnicodeEncodeError:
            import sys
            sys.stdout.buffer.write(("\n" + text + "\n").encode("utf-8", errors="replace"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
