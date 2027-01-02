"""Parse Forge `sim` stdout into structured results.

Phase 1A captured the actual log format. The authoritative anchors:

  Match Result: Ai(N)-<deck>: <wins> ...   ← per-deck match record (use this)
  Game Result: Game N ended in <ms>         ← per-game wall time
  Game Result: Game N ended in a Draw! Took <ms> ms.   ← a true draw

Bugs to ignore:
  Game Outcome: ...                          ← 4-player attribution is broken;
                                                often marks all 4 as "won".

Quality signals (count and surface; not failures by themselves):
  An unsupported card was requested:         ← Forge DB gap
  default implementation of confirmAction is used by <card>
                                             ← AI struggle marker

This module returns plain dicts, not opinions. Callers (curator, run_match,
analyst) decide what to do with the numbers.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Optional

# Match Result lines vary slightly by version; the wins counter is the bit we
# care about. Examples seen in Phase 1A captures:
#   "Match Result: Ai(1)-DeckName: 2 Ai(2)-OtherDeck: 1"
#   "Match Result: Ai(1)-A: 1 Ai(2)-B: 0 Ai(3)-C: 0 Ai(4)-D: 2"
# Parsing: split the payload on "Ai(N)-" boundaries first, then peel the
# trailing ": <wins>" off each chunk. Splitting first makes the parse robust
# to colons inside deck names ("Kinnan Midrange Control: With Primer").
_MATCH_LINE = re.compile(r"^Match Result:\s*(.+)$")
_AI_SPLIT = re.compile(r"\s*Ai\((\d+)\)-")
_TRAILING_WINS = re.compile(r"^(.*?):\s*(\d+)\s*$", re.DOTALL)

# Forge prints one of two Game Result lines per game (SimulateMatch.java:
#   "Game Result: Game %d ended in %d ms. %s has won!"
#   "Game Result: Game %d ended in a Draw! Took %d ms."
# The second is a TRUE draw (every remaining player lost at once, a
# mandatory loop, a draw effect). Until 2026-12-30 only the first form was
# matched, so a drawn game was not counted and its lines ran into the next
# game. Group 1 is the duration in ms for either form; ``GAME_RESULT_RE``
# is the shared "this line ends a game" test for every module.
_GAME_END = re.compile(
    r"^Game Result:.*ended in\s+(?:a Draw!\s+Took\s+)?(\d+)\s*ms", re.IGNORECASE)
GAME_RESULT_RE = _GAME_END
_TRUE_DRAW = re.compile(
    r"^Game Result:.*ended in\s+a Draw!\s+Took\s+\d+\s*ms", re.IGNORECASE)
# Forge's per-game clock (``sim -c <seconds>``) stops a slow game with this
# line. Real 2.0.16 output (tests/fixtures/forge_cut_off_game_2026-12-20.txt)
# then logs EVERY surviving player as "has won", names one of them in the
# Game Result line ("... Ai(2)-<deck> has won!") and adds that seat to the
# Match Result tally. That win is an artifact of the clock, not a result.
_CLOCK_STOP = re.compile(r"^Stopping slow match as draw\b", re.IGNORECASE)
_GAME_END_NAMED = re.compile(
    r"^Game Result:.*ended in\s+\d+\s*ms\.\s*Ai\((\d+)\)-.+?\s+has won!\s*$",
    re.IGNORECASE,
)

# A game that did not play out. SimulateMatch ends every game with
# ``setGameOver(Draw)``; when the game had not ended by itself (its clock
# fired, or an exception was thrown inside it) Player.onGameOver marks
# EVERY player still in the game as the winner, so the Game Outcome block
# carries two or more "has won" lines and the Game Result line names one
# of them. A game that ended by itself has exactly one "has won" line
# (34 of 34 such games in the local forge*.log files, 2026-12-30). With
# the "Stopping slow match as draw" line it is a clock draw; WITHOUT it
# the game crashed inside Forge (the trace is on stderr only). Neither is
# a result: the named win is an artifact.
_OUTCOME_WON = re.compile(r"^Game Outcome:\s+Ai\(\d+\)-.+\s+has won\b", re.IGNORECASE)
FORCED_END_MIN_WINNERS = 2

_UNSUPPORTED = re.compile(r"An unsupported card was requested:\s*(.+)", re.IGNORECASE)
# AI struggle marker. Two real wordings (2026-12-20):
#   old:    "... default implementation of confirmAction is used by <card>"
#   2.0.16: "Warning: default (ie. inherited from base class) implementation
#            of confirmAction is used by <card> for <AI class>. Consider
#            declaring an overloaded method"   (written to STDERR)
# WHY both: the old pattern needed "default implementation" adjacent, so on
# 2.0.16 the count read zero even when the line was present. Group 1 is the
# card alone in either wording (the " for <class>..." tail is dropped).
_CONFIRM_ACTION = re.compile(
    r"default (?:\([^)]*\) )?implementation of confirmAction is used by\s*"
    r"(.+?)(?: for [\w.$]+\.(?: Consider .*)?)?\s*$",
    re.IGNORECASE,
)
# forge_runner copies the stderr markers into stdout under this header.
# They are not interleaved with the game log, so nothing after the header
# may be attributed to "the deck that was active".
_STDERR_MARKER_HEADER = re.compile(r"^== AI markers from Forge stderr")
# Phase: Ai(N)-DeckName <PhaseType>  → tells us who the active player is.
# Used to attribute confirmAction events to a specific deck instead of dividing
# evenly across the pod (the prior stopgap in pool_curator).
_PHASE = re.compile(r"^Phase:\s+Ai\((\d+)\)-(.+?)\s+\w+\s*$")


def _normalize(name: str) -> str:
    """Strip [USER] prefix and [Bn] suffix so result names match query names
    regardless of whether the caller passes a filename or the deck's internal
    Name= field.

    Order matters: filenames look like `[USER] Foo [B3].dck`, so we strip the
    `.dck` extension before the `[B<n>]` suffix — otherwise the `$` anchor on
    the bracket regex never matches and the bracket remains in the output."""
    s = name.strip()
    s = re.sub(r"^\[USER\]\s*", "", s)
    s = re.sub(r"\.dck$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*\[B[0-9?]\]$", "", s)
    return s.strip()


@dataclass
class DeckResult:
    seat: int
    name: str
    wins: int

    @property
    def normalized_name(self) -> str:
        return _normalize(self.name)


@dataclass
class ParsedSim:
    deck_results: list[DeckResult] = field(default_factory=list)
    games_completed: int = 0
    total_game_ms: int = 0
    unsupported_cards: list[str] = field(default_factory=list)
    confirm_action_cards: list[str] = field(default_factory=list)
    raw_match_line: Optional[str] = None
    # confirmAction events attributed to the deck whose Phase line was most
    # recent when the event fired. Keyed by *normalized* deck name (so callers
    # can look up by filename or internal Name=). May be empty if Forge omitted
    # Phase markers. Markers copied in from Forge's stderr (2.0.16) are counted
    # in confirm_action_cards but NOT here: stderr carries no turn order, so
    # the sum of this dict can be lower than len(confirm_action_cards).
    confirm_action_by_deck: dict[str, int] = field(default_factory=dict)
    # Games Forge's own clock stopped ("Stopping slow match as draw").
    # 2026-12-26: such a game is a CLOCK DRAW, never a win. Where Forge
    # named a "winner" for it anyway, that win is taken back out of
    # ``deck_results`` (so ``draws`` counts the game) and remembered here
    # by seat, so nothing is hidden: raw Forge tally for a seat =
    # deck_results wins + clock_draw_named_wins[seat].
    clock_draws: int = 0
    clock_draw_named_wins: dict[int, int] = field(default_factory=dict)
    # 2026-12-30, ADDITIVE. Games that crashed inside Forge (two or more
    # "has won" outcome lines and no clock-stop line, see _OUTCOME_WON):
    # no result, handled like a clock draw: the named win is taken out of
    # ``deck_results`` and kept here by seat. ``true_draws`` counts Forge's
    # own "ended in a Draw!" games. Both are inside ``draws``.
    crashed_games: int = 0
    crash_named_wins: dict[int, int] = field(default_factory=dict)
    true_draws: int = 0

    @property
    def avg_game_sec(self) -> float:
        if not self.games_completed:
            return 0.0
        return (self.total_game_ms / self.games_completed) / 1000.0

    @property
    def confirm_action_per_game(self) -> float:
        if not self.games_completed:
            return 0.0
        return len(self.confirm_action_cards) / self.games_completed

    @property
    def draws(self) -> int:
        """Games that ended with no winner attributed (clock stop, mutual
        elimination). Inferred from games_completed minus total wins.
        Includes every clock draw (``clock_draws``), because the win Forge
        names for a clock-stopped game is removed from ``deck_results``."""
        if not self.deck_results or not self.games_completed:
            return 0
        return max(0, self.games_completed - sum(d.wins for d in self.deck_results))

    def winner(self) -> Optional[DeckResult]:
        if not self.deck_results:
            return None
        return max(self.deck_results, key=lambda d: d.wins)

    def win_rate(self, deck_name: str) -> Optional[float]:
        """Win rate for `deck_name` (wins / decisive_games). Draws excluded
        from the denominator — counting draws as losses penalizes control
        decks unfairly. Match against raw or normalized name on either side."""
        target = _normalize(deck_name)
        for d in self.deck_results:
            if d.name == deck_name or d.normalized_name == target:
                decisive = self.games_completed - self.draws
                if decisive <= 0:
                    return 0.0
                return d.wins / decisive
        return None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["draws"] = self.draws
        d["avg_game_sec"] = self.avg_game_sec
        d["confirm_action_per_game"] = self.confirm_action_per_game
        return d

    def to_json(self, **kwargs) -> str:
        return json.dumps(self.to_dict(), **kwargs)


def _parse_match_payload(payload: str) -> list[DeckResult]:
    """Split a Match Result payload like
        "Ai(1)-A: 0 Ai(2)-B: 1 Ai(3)-C: 0 Ai(4)-D: 1"
    into DeckResult records. Tolerates colons inside deck names by anchoring
    on the `Ai(N)-` boundary first and only stripping the trailing `: <wins>`."""
    parts = _AI_SPLIT.split(payload)
    # split returns [pre, seat1, chunk1, seat2, chunk2, ...]; drop pre.
    if not parts:
        return []
    iter_parts = iter(parts[1:])
    out: list[DeckResult] = []
    for seat in iter_parts:
        chunk = next(iter_parts, "")
        m = _TRAILING_WINS.match(chunk)
        if not m:
            continue
        name, wins = m.group(1), m.group(2)
        try:
            out.append(DeckResult(seat=int(seat), name=name.strip(), wins=int(wins)))
        except ValueError:
            continue
    return out


def parse(stdout: str) -> ParsedSim:
    result = ParsedSim()
    if not stdout:
        return result

    # Track the most recent active player from `Phase: Ai(N)-Name ...` lines.
    # When a confirmAction line fires, we attribute it to whoever was active.
    active_normalized: Optional[str] = None
    # True from a "Stopping slow match as draw" line until the Game Result
    # line that closes that game. Forge prints the stop line when the clock
    # fires, i.e. before the stopped game's log and result lines.
    clock_stop_pending = False
    # "has won" outcome lines seen since the last Game Result line.
    outcome_winners = 0

    for raw_line in stdout.splitlines():
        line = raw_line.rstrip()

        # Forge prints a cumulative Match Result line after EVERY game (it
        # is a game-log entry, printed before that game's Game Result
        # line), in every format. The LAST one is the final tally, so
        # always overwrite with the most recent.
        m = _MATCH_LINE.match(line)
        if m:
            result.raw_match_line = m.group(1).strip()
            result.deck_results = _parse_match_payload(result.raw_match_line)
            continue

        if _CLOCK_STOP.match(line):
            clock_stop_pending = True
            continue

        if _OUTCOME_WON.match(line):
            outcome_winners += 1
            continue

        gm = _GAME_END.search(line)
        if gm:
            result.games_completed += 1
            try:
                result.total_game_ms += int(gm.group(1))
            except ValueError:
                pass
            forced = outcome_winners >= FORCED_END_MIN_WINNERS
            outcome_winners = 0
            named = _GAME_END_NAMED.match(line)
            if _TRUE_DRAW.match(line):
                result.true_draws += 1
            if clock_stop_pending:
                clock_stop_pending = False
                result.clock_draws += 1
                if named:
                    seat = int(named.group(1))
                    result.clock_draw_named_wins[seat] = (
                        result.clock_draw_named_wins.get(seat, 0) + 1
                    )
            elif forced:
                result.crashed_games += 1
                if named:
                    seat = int(named.group(1))
                    result.crash_named_wins[seat] = (
                        result.crash_named_wins.get(seat, 0) + 1
                    )
            continue

        pm = _PHASE.match(line)
        if pm:
            active_normalized = _normalize(pm.group(2).strip())
            continue

        if _STDERR_MARKER_HEADER.match(line):
            active_normalized = None
            continue

        um = _UNSUPPORTED.search(line)
        if um:
            result.unsupported_cards.append(um.group(1).strip())
            continue

        cm = _CONFIRM_ACTION.search(line)
        if cm:
            result.confirm_action_cards.append(cm.group(1).strip())
            if active_normalized:
                result.confirm_action_by_deck[active_normalized] = (
                    result.confirm_action_by_deck.get(active_normalized, 0) + 1
                )
            continue

    # A clock-stopped game is a draw: take the win Forge named for it back
    # out of the match tally (never below zero — an older Forge build that
    # did not add the win leaves nothing to remove).
    # The same goes for a game that crashed inside Forge.
    removed: dict[int, int] = {}
    removed_crash: dict[int, int] = {}
    for d in result.deck_results:
        take = min(d.wins, result.clock_draw_named_wins.get(d.seat, 0))
        if take:
            d.wins -= take
            removed[d.seat] = take
        take = min(d.wins, result.crash_named_wins.get(d.seat, 0))
        if take:
            d.wins -= take
            removed_crash[d.seat] = take
    if result.deck_results:
        result.clock_draw_named_wins = removed
        result.crash_named_wins = removed_crash

    # Cross-check: if Match Result reported wins but no Game Result lines
    # showed up (some Forge builds quiet them), back-fill from sum of wins.
    if not result.games_completed and result.deck_results:
        total_wins = sum(d.wins for d in result.deck_results)
        if total_wins > 0:
            result.games_completed = total_wins

    return result
