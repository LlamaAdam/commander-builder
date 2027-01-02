"""Forge headless `sim` invocation wrapper.

Single responsibility: run one Forge sim and return (stdout, stderr, returncode,
duration). Does NOT parse — `log_parser.py` owns parsing. Does NOT pick decks —
the caller (curator, run_match) owns selection.

Hard requirements pinned by Phase 1A discovery:
  - cwd MUST be the install dir (where forge.profile.properties lives) or
    Forge crashes during init with ExceptionInInitializerError.
  - Decks are passed as filenames (with .dck). Without a deck folder Forge
    looks in its own `<userDir>/decks/commander/`. `run(deck_dir=...)`
    adds `-D <directory>` when the decks live elsewhere; stock 2.0.12
    ignores `-D` outside tournament mode (its deckFromCommandLineParameter
    takes no directory), 2.0.16 honours it (SimulateMatch.java:428-443).
  - All decks go after a single `-d` flag. Multiple `-d` flags break it.
  - Forge reads every argument that starts with "-" as a new option, so a
    deck file named "-Foo.dck" is passed as "./-Foo.dck".

Usage:

    from commander_builder.forge_runner import ForgeRunner
    runner = ForgeRunner.locate()
    result = runner.run(
        deck_filenames=["A.dck", "B.dck", "C.dck", "D.dck"],
        num_games=3,
    )
    print(result.returncode, result.duration_sec)
    print(result.stdout)
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
VENDOR_JRE = REPO_ROOT / "vendor" / "jre"
VENDOR_FORGE = REPO_ROOT / "vendor" / "forge"

# Phase 1B test sims clocked B3-B5 4-player games at 96-120s each. 180s/game
# gives ~50% headroom and surfaces hung sims faster than the old 240s budget.
#
# 2026-12-20 (owner decision): Forge's own sim clock is raised from its
# default 120 s to 300 s (see FORGE_GAME_CLOCK_SEC below), so the process
# budget per game must sit above it or the outer kill would fire first.
FORGE_GAME_CLOCK_SEC = 300
FORGE_CLOCK_ENV = "COMMANDER_BUILDER_FORGE_CLOCK"
DEFAULT_TIMEOUT_PER_GAME_SEC = FORGE_GAME_CLOCK_SEC + 60
MIN_TIMEOUT_SEC = 300


def forge_game_clock_sec() -> int:
    """Seconds Forge may spend on one game before it calls it a draw.

    Forge's ``sim -c <seconds>`` flag; its default of 120 stopped 10 to 19
    of about 75 four-player compare games on 2026-12-20 ("Stopping slow
    match as draw", after which Forge logs every player as the winner).
    ``COMMANDER_BUILDER_FORGE_CLOCK`` overrides the 300 s default; a value
    that is not a positive whole number raises rather than silently
    running a different clock.
    """
    raw = os.environ.get(FORGE_CLOCK_ENV, "").strip()
    if not raw:
        return FORGE_GAME_CLOCK_SEC
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        raise ValueError(f"{FORGE_CLOCK_ENV}={raw!r}: expected seconds, a whole number >= 1.")
    return value

# Stall watchdog (2026-12-28).
# WHY: a sim of several games has one timeout for the whole run (games *
# per-game budget), so a game that hangs at the start of a ten-game pod
# held its Forge profile for an hour. Forge prints a game's log when the
# game ends and its own clock ends a game after FORGE_GAME_CLOCK_SEC, so
# a healthy run never goes longer than one game's budget without output.
# A streamed multi-game run that does is killed and reported as timed out
# (the output printed so far is kept, so finished games are salvaged as
# for any timeout). COMMANDER_BUILDER_FORGE_STALL sets the limit in
# seconds; 0 switches the watchdog off.
FORGE_STALL_ENV = "COMMANDER_BUILDER_FORGE_STALL"
_STALL_POLL_SEC = 1.0


def forge_stall_limit_sec(num_games: int, clock: int) -> Optional[int]:
    """Seconds without output after which a streamed sim is killed, or
    None for no watchdog (a one-game run, whose limit would equal its own
    timeout, or the environment switch set to 0)."""
    raw = os.environ.get(FORGE_STALL_ENV, "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = -1
        if value < 0:
            raise ValueError(
                f"{FORGE_STALL_ENV}={raw!r}: expected seconds, a whole number >= 0.")
        return value or None
    if num_games < 2:
        return None
    return clock + 60


# Anthropic credential vars that must NEVER reach a child process spawned
# here. `_secrets.load_credentials()` exports ANTHROPIC_API_KEY into
# os.environ for the SDK's benefit, and subprocesses inherit the parent env
# by default — meaning every Forge JVM would silently hold a live Anthropic
# credential. A card-game simulator has no business with that key (least
# privilege; a JVM crash dump or Forge log must never be able to contain
# it). The subscription-billing invariant for the `claude` CLI (never
# inherit ANTHROPIC_API_KEY or it flips from subscription to API billing)
# is enforced separately at its own launch site in proposer.py.
_ANTHROPIC_CREDENTIAL_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

# Opt-in patched Forge (2026-12-19).
# WHY: stock Forge's sim log carries land plays and casts but not hand
# contents, unspent mana or draws, so "where does the deck stall" needs
# the patched jar built from forge-patches/. Stock stays the default:
# with both variables unset, locate() and the command line are exactly
# what they were.
#   COMMANDER_BUILDER_FORGE_JAR  - path to a Forge fat jar to use instead
#       of vendor/forge. Its directory becomes the cwd, so it must hold
#       the matching res/ (the build action lays it out that way).
#   COMMANDER_BUILDER_FORGE_FLOW - "1" adds -Dcb.flow=1, which makes the
#       patched jar print one `Flow: {json}` line per turn. Stock Forge
#       ignores the property, so setting it without the patched jar is
#       harmless and simply yields no Flow lines.
FORGE_JAR_ENV = "COMMANDER_BUILDER_FORGE_JAR"
FORGE_FLOW_ENV = "COMMANDER_BUILDER_FORGE_FLOW"
FLOW_JVM_FLAG = "-Dcb.flow=1"
# AI fixes of the patch series (2026-12-20).
# WHY: the flow data showed the stock AI sitting on a token deck's
# doublers and its commander, so sims understated the deck. The fixes
# live in the patched jar behind -Dcb.ai, separate from the logging
# flag, so ONE jar can play "logging only" (the baseline) and "logging
# plus fixes": that is what makes a before/after honest.
#   COMMANDER_BUILDER_FORGE_AI - "1" turns every fix on (-Dcb.ai=1); a
#       comma list of fix names ("engines,commander") turns on only
#       those, to measure one fix alone. Unset/"0" = stock decisions.
#       Stock Forge ignores the property.
#   COMMANDER_BUILDER_FORGE_AI_ONLY - optional text; the fixes then apply
#       only to players whose name contains it (-Dcb.ai.only=...), e.g.
#       "[USER]" pilots the deck under test with the fixes and leaves its
#       opponents on stock decisions. Unset = every seat.
FORGE_AI_ENV = "COMMANDER_BUILDER_FORGE_AI"
FORGE_AI_ONLY_ENV = "COMMANDER_BUILDER_FORGE_AI_ONLY"
_AI_FIX_NAMES_RE = re.compile(r"^[a-z][a-z0-9]*(,[a-z][a-z0-9]*)*$")
#: The fix names the patched jar knows: every ``CbAi.fix("<name>", ...)``
#: call of forge-patches/0004-0008 (CbAi.FIXES is just the split of the
#: property value, so Java accepts ANY word and silently does nothing for
#: an unknown one). Add a name here when a patch adds a fix.
AI_FIX_NAMES = ("engines", "commander", "paylife", "plan", "combo")
_TRUTHY = ("1", "true", "yes", "on")


def flow_logging_enabled() -> bool:
    """True when the caller asked for per-turn Flow lines."""
    return os.environ.get(FORGE_FLOW_ENV, "").strip().lower() in _TRUTHY


def ai_fixes_flag() -> Optional[str]:
    """The ``-Dcb.ai=...`` JVM flag the environment asks for, or None.

    A value that is neither a switch nor a clean list of fix names raises:
    a typo must not silently run stock decisions under an "AI fixes on"
    label."""
    raw = os.environ.get(FORGE_AI_ENV, "").strip().lower()
    if raw in ("", "0", "false", "no", "off"):
        return None
    if raw in _TRUTHY:
        return "-Dcb.ai=1"
    names = raw.replace(" ", "")
    if not _AI_FIX_NAMES_RE.match(names):
        raise ValueError(
            f"{FORGE_AI_ENV}={raw!r}: expected 1/0 or a comma list of fix names "
            f"({', '.join(AI_FIX_NAMES)})."
        )
    unknown = [n for n in names.split(",") if n not in AI_FIX_NAMES]
    if unknown:
        # Java would take the word and switch nothing on, and the rows
        # would still be stamped as AI-fix games.
        raise ValueError(
            f"{FORGE_AI_ENV}={raw!r}: unknown AI fix name(s) "
            f"{', '.join(unknown)}. Known: {', '.join(AI_FIX_NAMES)}; "
            f"1 = the default set."
        )
    return f"-Dcb.ai={names}"


def ai_fixes_jvm_flags() -> list[str]:
    """Every JVM flag the AI-fix environment asks for (empty = stock)."""
    flag = ai_fixes_flag()
    if flag is None:
        return []
    only = os.environ.get(FORGE_AI_ONLY_ENV, "").strip()
    return [flag, f"-Dcb.ai.only={only}"] if only else [flag]


# Forge 2.0.16 prints its "AI used a base-class default" warning to STDERR
# (2026-12-20). WHY merge: every parser downstream reads stdout only, so
# the AI-struggle count had been zero since the line moved. The lines are
# copied into stdout under a header, placed before the sim's last
# "Game Result:" line so the per-game replay split keeps them. stderr is
# not interleaved with the game log, so they cannot be tied to a turn or
# a deck: the header tells log_parser to count them without attributing.
AI_MARKER_HEADER = "== AI markers from Forge stderr (not tied to a turn or deck) =="
_STDERR_AI_MARKER_RE = re.compile(r"implementation of \w+ is used by ")


# Forge prints "An unsupported card was requested" to STDERR too
# (CardPool.java:127, System.err; both the 2.0.12 and the 2.0.16 jar), once
# per deck load, before any game. Every parser reads stdout, so until
# 2026-12-30 the line was never seen and a deck played without the card
# with nothing said. The lines are copied to the TOP of stdout under a
# header (where they sit in a combined console capture, ahead of the
# first game, so the per-game split is untouched).
UNSUPPORTED_HEADER = "== Unsupported cards from Forge stderr (deck load) =="
_STDERR_UNSUPPORTED_RE = re.compile(r"An unsupported card was requested:")


def unsupported_lines_from_stderr(stderr: str) -> list[str]:
    """Forge's "An unsupported card was requested" lines in ``stderr``."""
    if not stderr or "unsupported card" not in stderr:
        return []
    return [ln.rstrip() for ln in stderr.splitlines()
            if _STDERR_UNSUPPORTED_RE.search(ln)]


def merge_forge_stderr(stdout: str, stderr: str) -> str:
    """``stdout`` with the stderr lines the parsers need copied in: the
    unsupported-card lines at the top, the AI markers before the last
    Game Result line (``merge_ai_markers``). Byte-identical to ``stdout``
    when stderr carries neither."""
    merged = merge_ai_markers(stdout, stderr)
    unsupported = unsupported_lines_from_stderr(stderr)
    if not unsupported:
        return merged
    return "\n".join([UNSUPPORTED_HEADER, *unsupported]) + "\n" + merged


# Lines Forge prints (stdout) when it ends without playing: kept in the
# error of a run that played no game.
_NO_GAME_REASON_RE = re.compile(
    r"^(Could not load deck|No deck found in|Unknown AI profile|"
    r"Unknown value for|Illegal parameter|Error at argument|Syntax: forge)")
_GAME_RESULT_LINE_RE = re.compile(r"^Game Result:", re.MULTILINE)


def no_game_error(stdout: str, stderr: str, deck_dir_arg: Optional[str] = None,
                  own_deck_dir: Optional[Path] = None) -> Optional[str]:
    """The error text for a Forge call that ended by itself without
    printing one ``Game Result:`` line, or None when it printed one.

    WHY (2026-12-30): SimulateMatch prints "Could not load deck - X,
    match cannot start", returns, and Main exits 0. Every consumer read
    that as a finished run with zero games (A/B: "done, 0-0")."""
    if _GAME_RESULT_LINE_RE.search(stdout or ""):
        return None
    reasons = [ln.strip() for ln in (stdout or "").splitlines()
               if _NO_GAME_REASON_RE.match(ln.strip())]
    if not reasons:
        tail = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
        reasons = tail[-1:] if tail else ["no output from Forge"]
    text = "Forge played no game: " + "; ".join(dict.fromkeys(reasons))
    if any(r.startswith(("Could not load deck", "No deck found")) for r in reasons):
        if deck_dir_arg:
            text += (f". The decks were requested from {deck_dir_arg} (-D); a "
                     f"Forge build that ignores -D (stock 2.0.12 does) only "
                     f"reads {own_deck_dir}.")
        elif own_deck_dir is not None:
            text += f". Forge looked in {own_deck_dir}."
    return text


def own_deck_dir(forge_dir: "Path | str", game_format: str = "commander") -> Path:
    """Where the Forge profile at ``forge_dir`` looks for decks by itself
    (our profiles set ``userDir=./userdata``)."""
    sub = "commander" if game_format == "commander" else "constructed"
    return Path(forge_dir) / "userdata" / "decks" / sub


def _same_dir(a: "Path | str", b: "Path | str") -> bool:
    try:
        return (os.path.normcase(str(Path(a).resolve()))
                == os.path.normcase(str(Path(b).resolve())))
    except OSError:
        return os.path.normcase(str(a)) == os.path.normcase(str(b))


def _deck_dir_list(deck_dir) -> list[Path]:
    if deck_dir is None:
        return []
    if isinstance(deck_dir, (list, tuple)):
        return [Path(d) for d in deck_dir if d is not None]
    return [Path(deck_dir)]


def resolve_deck_args(deck_filenames: list[str], deck_dir,
                      own_dir: Path) -> "tuple[list[str], Optional[str], list[Path]]":
    """How to name the decks on Forge's command line:
    ``(deck arguments, -D value or None, deck file paths)``.

    ``deck_dir`` is one folder or a search list of folders (the first
    that holds a file wins; a file found nowhere is taken to be in the
    first). Forge builds each file path as ``<-D folder> + <argument>``
    (SimulateMatch.java:438), so:

    * every deck in the profile's own folder (or no ``deck_dir``): bare
      names and no ``-D``, the command line it always was;
    * every deck in one other folder: bare names and ``-D <that folder>``;
    * decks in different folders (a staged pair in the app's deck folder,
      its fillers in Forge's): ``-D <their common parent>`` and each deck
      as a path relative to it. Folders on different drives have no
      common parent and raise ValueError.

    An argument that would start with "-" gets "./" in front
    (``forge_deck_arg``)."""
    dirs = _deck_dir_list(deck_dir)
    if not dirs:
        return ([forge_deck_arg(n) for n in deck_filenames], None,
                [Path(own_dir) / n for n in deck_filenames])
    files: list[Path] = []
    for name in deck_filenames:
        home = next((d for d in dirs if (d / name).is_file()), dirs[0])
        files.append(home / name)
    homes = [f.parent for f in files]
    if all(_same_dir(h, homes[0]) for h in homes):
        arg = None if _same_dir(homes[0], own_dir) else str(homes[0].resolve())
        return [forge_deck_arg(n) for n in deck_filenames], arg, files
    resolved = [f.parent.resolve() / f.name for f in files]
    try:
        common = os.path.commonpath([str(r.parent) for r in resolved])
    except ValueError as exc:
        raise ValueError(
            "the decks of this pod are in folders on different drives "
            f"({sorted({str(r.parent) for r in resolved})}); Forge takes one "
            "deck folder. Put the decks on one drive."
        ) from exc
    args = [forge_deck_arg(os.path.relpath(str(r), common)) for r in resolved]
    return args, common, files


def deck_dir_kwargs(runner, deck_dir, game_format: str = "commander") -> dict:
    """``{"deck_dir": <dir or list of dirs>}`` for ``runner.run`` when the
    decks are NOT (all) in the runner's own Forge deck folder, else ``{}``.

    WHY (2026-12-30): every harness passed bare file names, so Forge only
    ever looked in its own ``userdata/decks/commander``; a deck folder
    elsewhere (the desktop app's Documents folder, ``--deck-dir``,
    ``COMMANDER_BUILDER_DECK_DIR``) made every pod play zero games. Empty
    for a runner with no ``forge_dir`` (a test double) and for the
    default layout, so those calls are exactly what they were."""
    forge_dir = getattr(runner, "forge_dir", None)
    dirs = _deck_dir_list(deck_dir)
    if not dirs or forge_dir is None:
        return {}
    own = own_deck_dir(forge_dir, game_format)
    # One entry per distinct folder, in the order given.
    distinct: list[Path] = []
    for d in dirs:
        if not any(_same_dir(d, seen) for seen in distinct):
            distinct.append(d)
    if len(distinct) == 1:
        return {} if _same_dir(distinct[0], own) else {"deck_dir": distinct[0]}
    return {"deck_dir": distinct}


def forge_deck_arg(name: str) -> str:
    """A deck file name as it is passed to Forge. SimulateMatch treats
    every argument whose first character is "-" as a new option, which
    took a deck called "-Foo.dck" and every deck after it out of the pod;
    "./-Foo.dck" names the same file (Forge appends it to the deck folder,
    SimulateMatch.java:438)."""
    return "./" + name if str(name).startswith("-") else str(name)


_AI_WITHOUT_PATCH_WARNED: set[str] = set()


def _read_player_name(deck_file: Path, fallback: str) -> str:
    """The name Forge gives the deck's player: ``[metadata] Name=``, else
    the file name without extension."""
    try:
        from .dck_meta import read_name
        from .dck_utils import read_deck_text

        return read_name(read_deck_text(deck_file, warn=False)) or fallback
    except Exception:  # noqa: BLE001 - only used for a stamp
        return fallback


def merge_ai_markers(stdout: str, stderr: str) -> str:
    """Return ``stdout`` with stderr's AI-marker lines copied in.

    Byte-identical to ``stdout`` when stderr carries no marker."""
    if not stderr or "is used by" not in stderr:
        return stdout
    markers = [ln.rstrip() for ln in stderr.splitlines() if _STDERR_AI_MARKER_RE.search(ln)]
    if not markers:
        return stdout
    block = "\n".join([AI_MARKER_HEADER, *markers]) + "\n"
    cut = stdout.rfind("\nGame Result:")
    if cut < 0:
        return stdout + ("" if stdout.endswith("\n") or not stdout else "\n") + block
    return stdout[:cut + 1] + block + stdout[cut + 1:]


def scrubbed_child_env() -> dict[str, str]:
    """Copy of os.environ with Anthropic credential vars removed.

    Passed as ``env=`` to every Forge JVM launch (blocking + streaming
    paths, and verify_forge's probes). Everything else is inherited
    unchanged — Forge needs PATH/JAVA_HOME/LOCALAPPDATA etc."""
    return {
        k: v for k, v in os.environ.items()
        if k not in _ANTHROPIC_CREDENTIAL_VARS
    }


def coerce_output_text(data: "str | bytes | None") -> str:
    """Normalize a captured subprocess stream to ``str``.

    With ``encoding=`` set on ``subprocess.run``, a CompletedProcess always
    carries str streams — but ``TimeoutExpired.stdout``/``.stderr`` are NOT
    guaranteed to be: CPython's POSIX implementation re-raises the timeout
    with the raw *bytes* read so far (the text decode happens only on the
    successful CompletedProcess path), and both attributes are None when
    nothing was captured before the kill. Downstream consumers
    (``Path.write_text``, the log_parser regexes over ``SimResult.stdout``)
    hard-require str, so every timeout handler funnels through here:

      - None  -> ""  (nothing captured)
      - bytes -> UTF-8 decode with replacement — Forge emits UTF-8 (deck
        names carry emoji/non-Latin characters in practice), and replacement
        keeps a partial capture usable instead of raising mid-error-path
      - str   -> unchanged
    """
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def _utcnow(tz=timezone.utc):
    """Indirection so tests can pin "now" deterministically."""
    # Stays here (not forge_version.py) because tests patch
    # commander_builder.forge_runner._utcnow; forge_version's
    # detect_forge_version late-binds it through this module.
    return datetime.now(tz)


@dataclass
class SimResult:
    cmd: list[str]
    returncode: Optional[int]
    duration_sec: float
    stdout: str
    stderr: str
    timed_out: bool
    error: Optional[str]
    # Forge writes a separate forge.log next to forge.profile.properties. It
    # often contains stack traces that never reach stdout (DB load failures,
    # rules-engine NPEs). Capture it so post-mortem analysis has the full
    # picture without re-running the sim.
    forge_log_tail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self, **kwargs) -> str:
        return json.dumps(self.to_dict(), default=str, **kwargs)


def _run_blocking(
    cmd: list[str],
    timeout: int,
    cwd: str,
) -> tuple[str, str, Optional[int], bool, Optional[str]]:
    """Battle-tested blocking subprocess.run path. Returns the captured
    streams + status flags. Used when the caller doesn't need streaming."""
    stdout = ""
    stderr = ""
    returncode: Optional[int] = None
    timed_out = False
    error: Optional[str] = None
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            encoding="utf-8",
            errors="replace",
            # Never hand the Forge JVM an Anthropic credential — see
            # scrubbed_child_env() for the least-privilege rationale.
            env=scrubbed_child_env(),
        )
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        returncode = proc.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        # exc.stdout/.stderr can be bytes (POSIX re-raises the raw pipe
        # contents) or None even though encoding= was set above — normalize
        # so SimResult.stdout is always the str the parsers expect. See
        # coerce_output_text for the full rationale.
        stdout = coerce_output_text(exc.stdout)
        stderr = coerce_output_text(exc.stderr)
        error = f"Timed out after {timeout}s"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    return stdout, stderr, returncode, timed_out, error


def _run_streaming(
    cmd: list[str],
    timeout: int,
    cwd: str,
    *,
    stream: bool = True,
    on_line: Optional[Callable[[str], None]] = None,
    abort_check: Optional[Callable[[str], bool]] = None,
    stall_timeout: Optional[float] = None,
) -> tuple[str, str, Optional[int], bool, Optional[str]]:
    """Streaming variant: spawn the process with `Popen`, read stdout
    line-by-line on a worker thread, optionally echoing each line to stdout
    or feeding it to `on_line`. The full captured output is returned at the
    end so downstream parsers (log_parser, game_analyzer) see exactly what
    they would have seen from the blocking path.

    ``abort_check`` (Sprint 1C) lets a caller terminate the subprocess
    based on the streaming output. Called once per stdout line; when it
    returns True the worker thread kills the Forge subprocess and exits.
    The captured stdout is whatever was emitted up to the abort point;
    callers downstream are expected to handle a partial sim (e.g. by
    synthesizing a Match Result from per-game winner lines).

    Stderr is captured to a separate buffer in the same thread so we don't
    deadlock on a full pipe. Timeout enforcement uses `proc.wait(timeout=)`
    after EOF — the streaming path doesn't add anything timeout-wise.

    ``stall_timeout`` (seconds, default None = off) is the stall watchdog:
    when no stdout line has arrived for that long the process is killed
    and the run is reported as timed out, with the output so far kept.
    The whole-run ``timeout`` applies as before."""
    stdout_lines: list[str] = []
    stderr_buf: list[str] = []
    returncode: Optional[int] = None
    timed_out = False
    error: Optional[str] = None

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,  # line-buffered
            # Never hand the Forge JVM an Anthropic credential — see
            # scrubbed_child_env() for the least-privilege rationale.
            env=scrubbed_child_env(),
        )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        return "", "", None, False, error

    aborted = {"flag": False}
    # Time of the last stdout line (the start counts as one), read by the
    # stall watchdog below.
    last_output = [time.monotonic()]

    def _consume_stdout():
        for line in proc.stdout:  # type: ignore[union-attr]
            stdout_lines.append(line)
            last_output[0] = time.monotonic()
            if stream:
                # Re-encode for the terminal — Windows cp1252 chokes on emoji
                # in some Forge log lines. Match the buffer write convention
                # used elsewhere in the project.
                try:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                except UnicodeEncodeError:
                    sys.stdout.buffer.write(line.encode("utf-8", errors="replace"))
                    sys.stdout.flush()
            stripped = line.rstrip("\n")
            if on_line is not None:
                try:
                    on_line(stripped)
                except Exception:  # noqa: BLE001
                    # Don't let a buggy callback take down the sim.
                    pass
            if abort_check is not None and not aborted["flag"]:
                try:
                    if abort_check(stripped):
                        aborted["flag"] = True
                        # Kill the JVM child. The pipe will EOF and the
                        # outer wait() will return.
                        try:
                            proc.kill()
                        except Exception:  # noqa: BLE001
                            pass
                        # Don't break — drain the rest of the pipe so the
                        # buffered lines emitted before kill() took effect
                        # land in stdout_lines for downstream parsing.
                except Exception:  # noqa: BLE001
                    pass

    def _consume_stderr():
        for line in proc.stderr:  # type: ignore[union-attr]
            stderr_buf.append(line)

    t_out = threading.Thread(target=_consume_stdout, daemon=True)
    t_err = threading.Thread(target=_consume_stderr, daemon=True)
    t_out.start()
    t_err.start()

    if stall_timeout is None:
        try:
            returncode = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            error = f"Timed out after {timeout}s"
    else:
        # Same wait, in short slices, so silence can be noticed.
        deadline = time.monotonic() + timeout
        while True:
            if proc.poll() is not None:
                # Ended between two waits: finished, not timed out.
                returncode = proc.returncode
                break
            now = time.monotonic()
            idle = now - last_output[0]
            if now >= deadline:
                timed_out = True
                error = f"Timed out after {timeout}s"
                break
            if idle >= stall_timeout:
                timed_out = True
                error = (f"Timed out: no output for {int(stall_timeout)}s "
                         f"(stalled; the run's limit was {timeout}s)")
                break
            wait_for = min(deadline - now, stall_timeout - idle, _STALL_POLL_SEC)
            try:
                returncode = proc.wait(timeout=max(wait_for, 0.01))
                break
            except subprocess.TimeoutExpired:
                continue
    if timed_out:
        proc.kill()
        try:
            returncode = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass

    # Drain the consumer threads so we don't lose trailing lines.
    t_out.join(timeout=5)
    t_err.join(timeout=5)

    return "".join(stdout_lines), "".join(stderr_buf), returncode, timed_out, error


_RES_WARNED: set[str] = set()


def _link_patched_res(patched_dir: Path, profile_dir: Path) -> None:
    """Give a profile dir the ``res/`` that belongs to the override jar.

    2026-12-20. WHY: Forge reads card scripts from ``<cwd>/res``. A
    concurrent profile dir (vendor/forge2..N) run with the override jar
    and no ``res`` of its own is a start-up exit, so it gets a link to the
    jar's (a copy where links are not permitted). A profile that already
    has its own ``res`` keeps it: the patch series changes Java only, so
    the scripts of the same Forge version are the same files. That stops
    being true the day a patch edits a card script, hence one warning per
    profile naming both directories."""
    src = patched_dir / "res"
    if not src.is_dir():
        return
    dst = profile_dir / "res"
    if dst.exists():
        if dst.resolve() != src.resolve() and str(dst) not in _RES_WARNED:
            _RES_WARNED.add(str(dst))
            print(
                f"[forge_runner] {profile_dir} runs the jar from {patched_dir} with its own "
                f"res/ ({dst}), not the jar's ({src}). Fine while both are the same Forge "
                "version and no patch edits card scripts.",
                file=sys.stderr,
            )
        return
    profile_dir.mkdir(parents=True, exist_ok=True)
    try:
        dst.symlink_to(src, target_is_directory=True)
    except OSError:
        shutil.copytree(src, dst)


@dataclass
class ForgeRunner:
    java_path: Path
    forge_jar: Path
    forge_dir: Path

    @classmethod
    def locate(cls) -> "ForgeRunner":
        """Resolve repo-local Java + Forge or raise. No system fallback here —
        the verifier (Phase 1A) handles that case; the runner assumes the
        repo-local install succeeded."""
        java = VENDOR_JRE / "bin" / "java.exe"
        if not java.exists():
            java_alt = VENDOR_JRE / "bin" / "java"
            if java_alt.exists():
                java = java_alt
            else:
                sys_java = shutil.which("java")
                if not sys_java:
                    raise FileNotFoundError(
                        "Java not found. Expected vendor/jre/bin/java[.exe] or `java` on PATH."
                    )
                java = Path(sys_java)
        # Opt-in jar override (2026-12-19): the patched build lives in its
        # own directory with its own res/, so both the jar AND the cwd
        # follow the variable. A set-but-missing path fails loudly rather
        # than silently falling back to stock and reporting stock numbers
        # as if they came from the patched build.
        override = os.environ.get(FORGE_JAR_ENV, "").strip()
        if override:
            jar_override = Path(override).expanduser().resolve()
            if not jar_override.is_file():
                raise FileNotFoundError(
                    f"{FORGE_JAR_ENV} points at {jar_override}, which is not a file."
                )
            return cls(java_path=java, forge_jar=jar_override,
                       forge_dir=jar_override.parent)
        # Rank candidates by PARSED version (semver-ish), preferring the
        # fat ("jar-with-dependencies") jar within a version. Lexicographic
        # sort would put "2.0.10" before "2.0.12" because "0" < "2" at the
        # relevant position, so the prior `sorted(...)[0]` picked the
        # OLDER jar when a user kept both around after an upgrade. Mirrors
        # the fix already in `detect_forge_version`.
        candidates: list[tuple[tuple[int, ...], bool, Path]] = []
        for jar_path in VENDOR_FORGE.glob("forge-gui-desktop-*.jar"):
            m = _FORGE_JAR_VERSION_RE.search(jar_path.name)
            if not m:
                continue
            try:
                version_tuple = tuple(int(p) for p in m.group(1).split("."))
            except ValueError:
                continue
            is_fat = "jar-with-dependencies" in jar_path.name
            candidates.append((version_tuple, is_fat, jar_path))
        if not candidates:
            raise FileNotFoundError(
                f"Forge jar not found in {VENDOR_FORGE}. Expected forge-gui-desktop-*.jar."
            )
        # highest version first; within a version, fat jar first
        candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)
        jar = candidates[0][2]
        return cls(java_path=java, forge_jar=jar, forge_dir=VENDOR_FORGE)

    @classmethod
    def for_profile(cls, forge_dir: "Path | str") -> "ForgeRunner":
        """Build a runner that shares the located java + jar but runs in a
        different cwd-isolated profile dir (FP-003 concurrent sims).

        The jar/java are resolved by ``locate()`` (absolute paths, shared by
        every profile); only ``forge_dir`` — the subprocess cwd — differs.
        Each profile must have its own ``forge.profile.properties`` +
        ``userdata/`` so the two Forge instances don't collide on the deck
        dir, cache, or forge.log."""
        base = cls.locate()
        forge_dir = Path(forge_dir)
        if os.environ.get(FORGE_JAR_ENV, "").strip():
            _link_patched_res(base.forge_dir, forge_dir)
        return cls(java_path=base.java_path, forge_jar=base.forge_jar,
                   forge_dir=forge_dir)

    def run(
        self,
        deck_filenames: list[str],
        num_games: int,
        game_format: str = "commander",
        timeout_sec: Optional[int] = None,
        stream: bool = False,
        on_line: Optional["Callable[[str], None]"] = None,
        abort_check: Optional["Callable[[str], bool]"] = None,
        keep_partial_output: bool = False,
        seed: Optional[int] = None,
        stall_timeout_sec: Optional[int] = None,
        deck_dir: "Optional[Path | str | list]" = None,
    ) -> SimResult:
        """Run one Forge sim. Returns a SimResult with full stdout captured.

        `stream=True` prints sim progress to stdout as it arrives (one line at
        a time) instead of waiting for the full sim to finish — useful for
        long curations where the user wants to see something happening. Costs
        a thread to consume the pipe; otherwise behavior is identical to the
        blocking path.

        `on_line` is an optional callback invoked once per stdout line as it
        arrives. Use this to drive a progress bar or log to a file without
        echoing to the terminal.

        `abort_check` (Sprint 1C) is invoked per stdout line; when it
        returns True the worker thread kills the Forge subprocess. Used by
        compare_versions to terminate a pod early when its in-pod margin
        becomes uncatchable. Implies the streaming path.

        `keep_partial_output=True` routes through the streaming reader
        (without echoing to the terminal) so stdout emitted before a timeout
        kill survives in the SimResult. The blocking `subprocess.run` path
        loses the buffered output when the process is killed, which made the
        timeout-salvage looper-credit in forge_batch a no-op ("credited to
        none (no Turn line found)"). Set this whenever the caller inspects
        stdout after a timeout.

        `seed` (2026-12-20) passes Forge's own ``-s <seed>`` RNG seed.
        WHY: a before/after of an AI change should start both arms from the
        same shuffles. It fixes the starting randomness only: games diverge
        as soon as the two arms decide differently. None = Forge's default.

        `stall_timeout_sec` (2026-12-28) is the stall watchdog of the
        streaming path: seconds without a stdout line after which the
        process is killed and the sim reported as timed out (output so far
        kept). None = the default from `forge_stall_limit_sec` (one game's
        budget for a run of several games, none for a one-game run); 0 =
        off. The blocking path has no watchdog.

        `deck_dir` (2026-12-30) is the folder the deck files are in, or a
        search list of folders. It is passed to Forge as ``-D <dir>``
        unless every deck is in this profile's own deck folder (then, and
        with None, the command is what it always was); see
        ``resolve_deck_args`` and, for the caller side, ``deck_dir_kwargs``.

        A call that ends by itself without one ``Game Result:`` line (a
        deck Forge could not load) comes back with ``error`` set.

        When none of `stream` / `on_line` / `abort_check` /
        `keep_partial_output` is set, falls back to the battle-tested
        `subprocess.run` path."""
        if not deck_filenames:
            raise ValueError("deck_filenames must contain at least 2 decks.")
        if game_format == "commander" and len(deck_filenames) != 4:
            # Forge's commander sim expects a 4-player pod. 2/3-player works in
            # constructed but not commander; fail loud rather than produce
            # confusing results.
            raise ValueError(
                f"commander format expects exactly 4 decks, got {len(deck_filenames)}."
            )
        if num_games < 1:
            raise ValueError("num_games must be >= 1.")

        ai_flags = ai_fixes_jvm_flags()
        clock = forge_game_clock_sec()
        own_dir = own_deck_dir(self.forge_dir, game_format)
        deck_args, deck_dir_arg, deck_files = resolve_deck_args(
            list(deck_filenames), deck_dir, own_dir)
        self._note_launch(deck_files, bool(ai_flags))
        cmd = [
            str(self.java_path),
            # JVM properties must precede -jar; empty unless opted in.
            *([FLOW_JVM_FLAG] if flow_logging_enabled() else []),
            *ai_flags,
            "-jar",
            str(self.forge_jar),
            "sim",
            "-f",
            game_format,
            "-n",
            str(num_games),
            "-d",
            # Never a bare argument that starts with "-" (forge_deck_arg).
            *deck_args,
            *(["-D", deck_dir_arg] if deck_dir_arg else []),
            *(["-s", str(int(seed))] if seed is not None else []),
            "-c",
            str(clock),
        ]

        timeout = timeout_sec or max(MIN_TIMEOUT_SEC, num_games * (clock + 60))
        started = time.monotonic()

        if (stream or on_line is not None or abort_check is not None
                or keep_partial_output):
            stall = (forge_stall_limit_sec(num_games, clock)
                     if stall_timeout_sec is None else (stall_timeout_sec or None))
            # Passed only when set: a limit at or past the run's own
            # timeout adds nothing.
            stall_kw = ({"stall_timeout": stall}
                        if stall is not None and stall < timeout else {})
            stdout, stderr, returncode, timed_out, error = _run_streaming(
                cmd, timeout, str(self.forge_dir),
                stream=stream, on_line=on_line, abort_check=abort_check,
                **stall_kw,
            )
        else:
            stdout, stderr, returncode, timed_out, error = _run_blocking(
                cmd, timeout, str(self.forge_dir),
            )

        duration = (time.monotonic() - started)
        if error is None and not timed_out and returncode in (0, None):
            # Forge ended by itself: it must have played at least one game.
            error = no_game_error(stdout, stderr, deck_dir_arg, own_dir)
        result = SimResult(
            cmd=cmd,
            returncode=returncode,
            duration_sec=duration,
            stdout=merge_forge_stderr(stdout, stderr),
            stderr=stderr,
            timed_out=timed_out,
            error=error,
            forge_log_tail=self._read_forge_log_tail(),
        )
        # FP-016 replay-lite: opt-in raw game-log persistence. Default OFF
        # (COMMANDER_BUILDER_KEEP_GAME_LOGS=1 enables); with the flag unset
        # this is a single env lookup and NOTHING else — sim behavior stays
        # byte-identical. This is the one seam every harness (A/B, gauntlet,
        # compare, run_match, web sims) funnels through, so hooking here
        # covers them all. Best-effort: recording must never break a sim.
        try:
            from .replay_store import maybe_record_sim
            maybe_record_sim(
                result.stdout,
                deck_filenames=list(deck_filenames),
                game_format=game_format,
                sim_duration_sec=duration,
                source="forge_runner",
            )
        except Exception:  # noqa: BLE001 — replay capture is best-effort
            pass
        return result

    def _note_launch(self, deck_files: list[Path], ai_on: bool) -> None:
        """Tell ``knowledge_stamps`` what this launch really is: whether
        the jar holds the patch, and whether the ``..._AI_ONLY`` text
        matches a seated player (``Ai(N)-<Name=>``). Warns once when the AI
        switch is set for a jar without the patch. Never raises."""
        try:
            from . import knowledge_stamps as _ks

            patched = _ks.jar_is_patched(self.forge_jar)
            only = os.environ.get(FORGE_AI_ONLY_ENV, "").strip()
            matched = False
            if ai_on and only:
                for seat, deck_file in enumerate(deck_files, start=1):
                    player = f"Ai({seat})-" + _read_player_name(
                        deck_file, deck_file.stem)
                    if only in player:
                        matched = True
                        break
            _ks.note_forge_launch(jar_patched=patched, only_matched=matched)
            key = str(self.forge_jar)
            if ai_on and patched is False and key not in _AI_WITHOUT_PATCH_WARNED:
                _AI_WITHOUT_PATCH_WARNED.add(key)
                print(
                    f"[forge_runner] WARNING: {FORGE_AI_ENV} is set but {self.forge_jar} "
                    f"is a stock Forge jar (no {_ks.PATCH_MARKER_CLASS}): it ignores "
                    f"the switch, the games use stock AI decisions and rows are "
                    f"stamped 'stock'. Point {FORGE_JAR_ENV} at the patched jar.",
                    file=sys.stderr,
                )
        except Exception:  # noqa: BLE001 - bookkeeping must never sink a sim
            pass

    @staticmethod
    def _find_forge_log(forge_dir: Path) -> Optional[Path]:
        """Locate the forge.log for a profile rooted at ``forge_dir``.

        Forge writes its log under ``userDir`` (our profiles set
        ``userDir=./userdata``), i.e. ``forge_dir/userdata/forge.log`` — NOT
        the program-dir root, despite the SimResult docstring's old claim.
        We check ``userdata/forge.log`` first, then fall back to the root for
        any profile that left userDir at the default. Returns the first that
        exists, else None."""
        for candidate in (forge_dir / "userdata" / "forge.log",
                          forge_dir / "forge.log"):
            if candidate.exists():
                return candidate
        return None

    @staticmethod
    def _read_forge_log_tail_impl(forge_dir: Path, max_bytes: int = 64 * 1024) -> str:
        """Read the tail of forge.log. Static helper so the streaming runner
        path doesn't need a ForgeRunner instance to call it."""
        log_path = ForgeRunner._find_forge_log(forge_dir)
        if log_path is None:
            return ""
        try:
            size = log_path.stat().st_size
            with log_path.open("rb") as f:
                if size > max_bytes:
                    f.seek(size - max_bytes)
                data = f.read()
            return data.decode("utf-8", errors="replace")
        except OSError:
            return ""

    def _read_forge_log_tail(self, max_bytes: int = 64 * 1024) -> str:
        """Return the last ~64KB of this profile's forge.log if present.

        Forge appends across runs, so the full file is unbounded; the tail is
        what's relevant to the just-finished sim. Best-effort — a missing or
        unreadable log returns empty rather than crashing the run."""
        return self._read_forge_log_tail_impl(self.forge_dir, max_bytes)


# ---------------------------------------------------------------------------
# Re-exports (2026-06-12 module split).
#
# detect_forge_version + ForgeVersionInfo moved to forge_version.py; the
# A/B + gauntlet + parallel orchestration harnesses moved to forge_batch.py.
# Every moved name is re-exported here so ALL existing importers keep working
# unchanged, e.g. `from commander_builder.forge_runner import
# run_gauntlet_simulation` (scripts/soak_pool.py), VENDOR_FORGE consumers
# (knowledge_log.py and friends), tests/, and the web routes.
#
# These imports MUST stay at the END of the module: forge_version and
# forge_batch import VENDOR_FORGE / ForgeRunner from this module at import
# time, so importing them any earlier would hit a partially-initialized
# forge_runner.
# ---------------------------------------------------------------------------
from .forge_version import (  # noqa: E402,F401
    FORGE_STALE_AGE_DAYS,
    ForgeVersionInfo,
    _FORGE_JAR_VERSION_RE,
    detect_forge_version,
)
from .forge_batch import (  # noqa: E402,F401
    ABJob,
    ABResult,
    GauntletResult,
    _AB_STATUS_DONE,
    _AB_STATUS_FAILED,
    _AB_STATUS_LOOP_UNATTRIBUTED,
    _AB_STATUS_PENDING,
    _AB_STATUS_RUNNING,
    _AB_STATUS_SKIPPED,
    _AB_TIMEOUT_PER_GAME_SEC,
    _AB_TURN_LINE,
    _default_max_workers,
    _discover_profiles,
    _even_chunks,
    _last_active_seat,
    _runner_for,
    run_ab_batch,
    run_ab_parallel,
    run_ab_simulation,
    run_gauntlet_simulation,
)


if __name__ == "__main__":
    # Smoke entry point: `python -m commander_builder.forge_runner deck1.dck ...`
    import sys
    if len(sys.argv) < 5:
        print("Usage: forge_runner.py <deck1.dck> <deck2.dck> <deck3.dck> <deck4.dck> [num_games=2]")
        sys.exit(2)
    decks = sys.argv[1:5]
    n = int(sys.argv[5]) if len(sys.argv) > 5 else 2
    r = ForgeRunner.locate().run(decks, num_games=n)
    print(f"returncode={r.returncode} duration={r.duration_sec:.1f}s timed_out={r.timed_out}")
    if r.error:
        print(f"error: {r.error}")
    print("--- stdout (last 30 lines) ---")
    print("\n".join(r.stdout.splitlines()[-30:]))
