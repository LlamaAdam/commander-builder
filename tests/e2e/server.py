"""Test-only Flask launcher for the Playwright web smokes.

NOT imported by production code and NOT part of the pytest suite. It is
spawned by ``playwright.config.js`` (the ``webServer`` block) and does
three things before handing control to Flask:

1. **Isolate all on-disk state.** A temp state dir holds the deck
   directory (``COMMANDER_BUILDER_DECK_DIR``), the knowledge database
   (``COMMANDER_BUILDER_KNOWLEDGE_DB``) and the user config home
   (``COMMANDER_BUILDER_CONFIG``, which is also where
   ``routes_meta._js_error_log_path`` puts ``_js_errors.log``). Nothing
   the smokes do can touch a developer's real decks or knowledge log.

2. **Cut the network.** Scryfall / EDHREC lookups are replaced with a
   tiny local fake, and every non-loopback ``socket.connect`` raises. A
   smoke that accidentally reaches for the internet fails loudly and
   immediately instead of hanging for 20s on a urlopen timeout. NO Forge
   is involved: most specs intercept ``/api/propose_swap_async`` +
   ``/api/sim_job/*`` in the browser and hand back a prepared report
   (see ``tests/e2e/fixtures.js``). One spec (``sim-notes.spec.js``)
   does call the real sim routes; the Forge process behind them is
   replaced by a replay of real, committed Forge output (see "The real
   A/B replay" below).

3. **Seed deterministic content.** Five decks plus knowledge-log rows,
   including one deck whose rows deliberately straddle measurement eras
   3 and 4 so the verdict-breakdown era sub-line has something to
   render.

Production code is untouched: everything here is monkeypatching from the
outside, exactly as ``tests/test_web_app.py``'s fixtures do.

Usage::

    python tests/e2e/server.py --port 5199 --state-dir /tmp/cb-web-smokes
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


# ---------------------------------------------------------------------------
# Deck fixtures
# ---------------------------------------------------------------------------

#: Deck stems seeded into the temp deck dir. The ``[USER]`` prefix is
#: what ``_list_decks`` uses to decide a deck is user-owned (and so
#: shown in the sidebar by default); the ``[B3]`` suffix is what
#: ``_bracket_from_filename`` reads, and is the trigger for the
#: ``bracket_tag_unverified`` hint on a mainboard-changing PUT (and the
#: ``BracketUnverified=`` [metadata] marker that now persists it).
DECKS = {
    # Verdict / save-flow subject.
    "[USER] Smoke Alpha [B3]": "Test Cmdr",
    # Deck-editor subject WITH a bracket tag -> exercises the
    # bracket_tag_unverified save-status warning.
    "[USER] Smoke Bravo [B3]": "Test Cmdr",
    # Second bracket-tagged subject. The warning is now a DURABLE
    # ``BracketUnverified=`` marker in the deck's [metadata] rather than
    # a per-response flag, so a spec that raises it leaves state behind:
    # the reopen-the-editor spec needs a deck no other spec has marked,
    # or it would pass without proving anything.
    "[USER] Smoke Delta [B3]": "Test Cmdr",
    # Deck-editor subject WITHOUT a bracket tag -> plain "Saved." path,
    # and the Name= restamp subject.
    "[USER] Smoke Charlie": "Test Cmdr",
    # Verdict-breakdown subjects.
    "[USER] Era Mix [B3]": "Test Cmdr",
    "[USER] Era Pure [B3]": "Test Cmdr",
    # Bracket-rules subject (2026-12-19): a [B3] deck holding a Permanent
    # Fast Mana Game Changer, which WotC's update of 2026-12-14 bars from
    # Bracket 3. Read-only — no spec edits it. See ``_deck_body``.
    "[USER] Smoke Cradle [B3]": "Test Cmdr",
}

#: Extra mainboard cards for a seeded deck, replacing that many Cultivates
#: so the deck stays at 100. Names the bundled Game Changers list knows.
EXTRA_CARDS = {
    "[USER] Smoke Cradle [B3]": ("Gaea's Cradle", "Rhystic Study"),
}


def _deck_body(stem: str, commander: str, forests: int = 60) -> str:
    """A minimally valid .dck: metadata + commander + a 99-card main."""
    extras = EXTRA_CARDS.get(stem, ())
    cultivates = 99 - forests - len(extras)
    return (
        "[metadata]\n"
        f"Name={stem}\n\n"
        "[Commander]\n"
        f"1 {commander}\n\n"
        "[Main]\n"
        f"{forests} Forest\n"
        f"{cultivates} Cultivate\n"
        + "".join(f"1 {card}\n" for card in extras)
    )


# ---------------------------------------------------------------------------
# The real A/B replay (2026-12-26): one deck whose sim is NOT mocked
# ---------------------------------------------------------------------------
#
# WHY. The other smokes intercept the two sim endpoints in the browser, so
# they never show whether a real compare result reaches the page. The
# result panel must show three notes that only real route code produces:
# the Forge-clock-draw row, the weak-evidence caution (sim_evidence) and
# the "NOT TESTED" / added-card-use note (sim_card_use). For this one deck
# the browser talks to the REAL /api/propose_swap_async + /api/sim_job
# routes, which run the REAL compare(); only the Forge process is replaced,
# by a runner that replays real Forge output committed under
# tests/fixtures (provenance header in each file).
#
# Everything is real data: the seeded deck is the owner's real "[REF]
# Trostani Big Token Target" list, the list the spec proposes is his real
# "Miku Current" list, and card text comes from the committed Scryfall
# capture for those lists. WHAT IS NOT REAL, said plainly: the replayed
# games were not played by this pairing (they are single real games of the
# Miku Current list against other decks), so the win counts mean nothing.
# The smoke asserts on what is rendered, not on who won.

FIXTURES = REPO / "tests" / "fixtures"
#: The seeded deck of the un-mocked sim. Keep in sync with fixtures.js.
REPLAY_DECK = "[USER] Sim Notes [B3]"
REPLAY_OLD_LIST = FIXTURES / "miku_sim_target_2026-12-20.dck"
REPLAY_NEW_LIST = FIXTURES / "miku_sim_current_2026-12-20.dck"
#: Real game, Flow lines on; the Miku Current list sits in seat 1.
REPLAY_GAME_NEW_FIRST = FIXTURES / "forge_flow_game_2026-12-19.txt"
#: Real game Forge's own clock stopped ("Stopping slow match as draw").
REPLAY_GAME_CLOCK_STOP = FIXTURES / "forge_cut_off_game_2026-12-20.txt"


REPLAY_FILLERS = ("Filler Muxus 1 [B3]", "Filler Ezuri 1 [B3]")


class ReplayRunner:
    """Stands in for ``ForgeRunner``: returns real, committed Forge output
    instead of starting a JVM.

    compare() seats the proposed list first in one pod and second in the
    other. When it is first, the real game in which that list (Miku
    Current) held seat 1 is replayed; otherwise the real clock-stopped
    game. One game per pod, whatever was asked for.
    """

    def run(self, deck_filenames, num_games=1, **_kwargs):
        from commander_builder.forge_runner import SimResult

        proposed_first = "_proposed_" in str(deck_filenames[0])
        log = REPLAY_GAME_NEW_FIRST if proposed_first else REPLAY_GAME_CLOCK_STOP
        return SimResult(cmd=["replay", log.name], returncode=0, duration_sec=0.1,
                         stdout=log.read_text(encoding="utf-8"), stderr="",
                         timed_out=False, error=None)


def _install_real_sim_replay(deck_dir: Path, state: Path) -> None:
    """Seed the replay deck and point the sim route's Forge at the replay.

    Card text for the weak-evidence and added-card-use notes comes from
    the committed Scryfall capture of the two lists (both modules read
    the local card cache by default, which is empty here).
    """
    from commander_builder import compare_versions, forge_runner, run_match
    from commander_builder import sim_card_use, sim_evidence
    from commander_builder.dck_meta import rewrite_name

    old_text = REPLAY_OLD_LIST.read_text(encoding="utf-8")
    (deck_dir / f"{REPLAY_DECK}.dck").write_text(
        rewrite_name(old_text, REPLAY_DECK), encoding="utf-8")
    # compare() needs two opponent decks on disk to fill the pod. The
    # names are the two filler seats of the replayed games; the files are
    # placeholders (those lists are not in the repo) and are never played,
    # because no Forge runs. No [USER] prefix, so the sidebar hides them.
    for filler in REPLAY_FILLERS:
        (deck_dir / f"{filler}.dck").write_text(
            _deck_body(filler, "Test Cmdr"), encoding="utf-8")
    # The list the spec pastes into the propose box.
    (state / "sim-notes-proposed.dck.txt").write_text(
        REPLAY_NEW_LIST.read_text(encoding="utf-8"), encoding="utf-8")

    cards = {k.lower(): v for k, v in json.loads(
        (FIXTURES / "oracle_miku_lists_2026-12-20.json").read_text(
            encoding="utf-8"))["cards"].items()}
    for name, card in list(cards.items()):
        cards.setdefault(name.split(" // ")[0], card)

    def _real_card(name):
        return cards.get(str(name).lower())

    sim_evidence._default_lookup = _real_card
    sim_card_use._default_lookup = _real_card
    forge_runner.ForgeRunner.locate = classmethod(lambda cls, *a, **kw: ReplayRunner())
    # compare()'s no-pool fallback lists opponents from run_match.DECK_DIR
    # (the vendored Forge dir), not from the server's deck dir; point it
    # here, as the pytest fixtures do.
    run_match.DECK_DIR = deck_dir
    # Two pods on every host (the default scales with the CPU count), so
    # the page shows the same numbers on a laptop and on the CI runner.
    compare_versions.auto_filler_pairs = lambda: 2


# ---------------------------------------------------------------------------
# Offline stubs
# ---------------------------------------------------------------------------

def _fake_lookup_card(name, *_args, **_kwargs):
    """Local stand-in for ``scryfall_client.lookup_card``.

    Same shape as the fake in ``tests/test_web_app.py``'s ``client``
    fixture so the dashboard renders realistic tiles (CMC, colors,
    prices) with zero network.
    """
    if "Forest" in name:
        return {
            "name": "Forest",
            "type_line": "Basic Land — Forest",
            "oracle_text": "({T}: Add {G}.)",
            "cmc": 0.0,
            "mana_cost": "",
            "color_identity": ["G"],
            "colors": [],
            "prices": {"usd": "0.05"},
            "legalities": {"commander": "legal"},
        }
    if "Cultivate" in name:
        return {
            "name": "Cultivate",
            "type_line": "Sorcery",
            "oracle_text": (
                "Search your library for up to two basic land cards..."
            ),
            "cmc": 3.0,
            "mana_cost": "{2}{G}",
            "color_identity": ["G"],
            "colors": ["G"],
            "prices": {"usd": "1.50"},
            "legalities": {"commander": "legal"},
        }
    return {
        "name": name,
        "type_line": "Legendary Creature — Elder Dragon",
        "oracle_text": "",
        "cmc": 5.0,
        "mana_cost": "{3}{G}{G}",
        "color_identity": ["G"],
        "colors": ["G"],
        "prices": {"usd": "10.00"},
        "legalities": {"commander": "legal"},
    }


class NetworkBlocked(RuntimeError):
    """Raised when a smoke run reaches for a non-loopback address."""


def _block_outbound_network() -> None:
    """Make every non-loopback TCP connect raise.

    Belt-and-braces on top of the lookup stubs: if a future dashboard
    section grows a new HTTP call, the smokes surface it as a hard,
    instantly-visible failure instead of a 20-second urlopen stall that
    reads like flakiness.
    """
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def _allowed(address) -> bool:
        if not isinstance(address, tuple) or not address:
            return True  # AF_UNIX and friends — not our concern.
        host = str(address[0])
        return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "")

    def guarded_connect(self, address):
        if not _allowed(address):
            raise NetworkBlocked(
                f"outbound network blocked in the e2e fixture server: "
                f"{address!r}"
            )
        return real_connect(self, address)

    def guarded_connect_ex(self, address):
        if not _allowed(address):
            raise NetworkBlocked(
                f"outbound network blocked in the e2e fixture server: "
                f"{address!r}"
            )
        return real_connect_ex(self, address)

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex


def _install_offline_stubs() -> None:
    """Point every card/meta lookup at the local fake.

    ``deck_dashboard`` did ``from .scryfall_client import lookup_card``
    at module scope, so it holds its own reference — both names have to
    be patched, same as the pytest fixtures do.
    """
    from commander_builder import deck_dashboard, edhrec_client, scryfall_client

    scryfall_client.lookup_card = _fake_lookup_card
    scryfall_client.lookup_card_prints = lambda name, **_kw: None
    deck_dashboard.lookup_card = _fake_lookup_card
    # Salt list is a live EDHREC fetch inside build_dashboard's
    # fail-quiet block; stub it so the block never even tries.
    edhrec_client.fetch_salt_list = lambda *_a, **_kw: {}
    # Game Changers (2026-12-19): the WotC scrape must fail HERE, not at
    # the socket. WHY: the socket guard allows loopback, and an HTTPS
    # proxy on loopback would carry the fetch out — the bracket-rules
    # smoke would then assert on whatever list WotC serves that day (and
    # write it to the developer's .cache). A failed fetch degrades to
    # the bundled list, and the cache path points at nothing.
    import urllib.error

    from commander_builder import game_changers

    def _wotc_down(url, timeout=20):
        raise urllib.error.URLError("web smokes are offline")

    game_changers._http_get_text = _wotc_down
    game_changers.CACHE_PATH = Path(__file__).with_name("no-such-game-changers-cache.json")


# ---------------------------------------------------------------------------
# Knowledge-log seeding
# ---------------------------------------------------------------------------

def _seed_knowledge_log(db_path: Path) -> None:
    """Write the iteration rows the verdict-breakdown smokes read.

    ``Era Mix`` gets rows in measurement era 3 AND era 4; ``Era Pure``
    gets rows in the comparable era only (era 6 since 2027-01-01).
    ``measurement_era`` is passed explicitly —
    ``Iteration.to_row`` documents that a caller-set era wins over the
    created_at-derived default — so the seeding needs no raw SQL and no
    clock games.
    """
    from commander_builder.knowledge_log import (
        MIN_COMPARABLE_VERDICT_ERA, Iteration, record_iteration,
    )

    def _row(deck_stem, verdict, era, version="v4"):
        return Iteration(
            deck_id=deck_stem,
            deck_name=deck_stem.replace("[USER] ", ""),
            bracket=3,
            audit_version=version,
            audit_manifest={"added": [], "removed": []},
            sim_report={"old_wins": 10, "new_wins": 14},
            verdict=verdict,
            measurement_era=era,
        )

    mix = "[USER] Era Mix [B3]"
    # Era 3 (|margin| >= 4 rule) — two kept, one reverted.
    for verdict in ("kept", "kept", "reverted"):
        record_iteration(_row(mix, verdict, 3), db_path=db_path)
    # Era 4 (significance-tested) — one kept, one neutral.
    for verdict in ("kept", "neutral"):
        record_iteration(_row(mix, verdict, 4), db_path=db_path)

    # Five rows minimum on BOTH decks: renderDashboard only fetches the
    # breakdown once a deck has >= 5 iterations, so a four-row deck
    # would make the "no era sub-line" assertion pass for the wrong
    # reason (no panel at all).
    pure = "[USER] Era Pure [B3]"
    for verdict in ("kept", "kept", "reverted", "neutral", "pending"):
        record_iteration(_row(pure, verdict, MIN_COMPARABLE_VERDICT_ERA),
                         db_path=db_path)


# ---------------------------------------------------------------------------
# Sim-report fixtures (written for the browser-side route mocks)
# ---------------------------------------------------------------------------

def _write_sim_fixtures(out_path: Path) -> None:
    """Emit the mocked ``/api/sim_job`` reports the specs replay.

    The ``suggested_verdict`` block inside each fixture is produced by
    the REAL server helper (``web._helpers.suggested_verdict``) rather
    than hand-written, so the p-values the UI is asserted against are
    the ones production computes. If that rule ever changes, the
    fixture changes with it and the spec's expectations fail loudly
    instead of quietly testing a stale copy of the old rule.
    """
    from commander_builder.web._helpers import suggested_verdict

    def _report(old_wins, new_wins, deck, failed_pods=0, excluded_games=0):
        decisive = old_wins + new_wins
        # A partial run (2027-01-01): the real helper turns the
        # suggestion into "pending" with the reason.
        suggestion = suggested_verdict(
            old_wins, new_wins,
            failed_pods=failed_pods, excluded_games=excluded_games,
        )
        return {
            "old_deck": f"{deck}.dck",
            "new_deck": f"{deck}_proposed.dck",
            "diff": {"added": ["Cultivate"], "removed": ["Forest"]},
            "games_per_pod": 10,
            "mode": "pod",
            "bracket": 3,
            # ComparisonReport.winner is the ANY-lead field — the very
            # thing the browser must no longer derive its default from.
            # Kept truthful to the split so a regression that re-reads
            # it shows up as a wrong radio.
            "winner": "new" if new_wins > old_wins else "old",
            "old_wins": old_wins,
            "new_wins": new_wins,
            "old_games": decisive + 4,
            "new_games": decisive + 4,
            "draws": 2,
            "margin": abs(new_wins - old_wins),
            "total_games": decisive + 10,
            "timestamp": "2026-08-20T12:00:00+00:00",
            "suggested_verdict": suggestion,
            "pods_completed": 4 - failed_pods,
            "pods_planned": 4,
            "stopped_early": False,
            "failed_pods": failed_pods,
            "timed_out_pods": 0,
            "excluded_games": excluded_games,
            "pod_failures": [],
            "pod_summaries": [],
        }

    alpha = "[USER] Smoke Alpha [B3]"
    out_path.write_text(
        json.dumps(
            {
                # 21-20 over 41 decisive games: an ANY-lead read says
                # "old deck won"; the binomial test says near-tie.
                "split_21_20": _report(21, 20, alpha),
                # 15-30: a real, significant lead for the new list.
                "split_15_30": _report(15, 30, alpha),
                # The same significant split from a run that lost a pod:
                # nothing may be pre-selected as a verdict.
                "partial_15_30": _report(
                    15, 30, alpha, failed_pods=1, excluded_games=3),
            },
            indent=2,
        ),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=5199)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument(
        "--state-dir", required=True,
        help="Temp dir for decks / knowledge db / config home. WIPED on boot.",
    )
    args = ap.parse_args()

    state = Path(args.state_dir).resolve()
    if state.exists():
        shutil.rmtree(state)
    deck_dir = state / "decks"
    config_home = state / "config"
    deck_dir.mkdir(parents=True)
    config_home.mkdir(parents=True)
    db_path = state / "knowledge_log.sqlite"

    for stem, commander in DECKS.items():
        (deck_dir / f"{stem}.dck").write_text(
            _deck_body(stem, commander), encoding="utf-8",
        )

    # Same env vars the pytest suite uses. Set before create_app so the
    # app + every call-time path resolver reads them.
    os.environ["COMMANDER_BUILDER_DECK_DIR"] = str(deck_dir)
    os.environ["COMMANDER_BUILDER_KNOWLEDGE_DB"] = str(db_path)
    os.environ["COMMANDER_BUILDER_CONFIG"] = str(config_home / "config.json")

    _install_offline_stubs()
    _install_real_sim_replay(deck_dir, state)
    _seed_knowledge_log(db_path)
    _write_sim_fixtures(state / "sim-fixtures.json")
    _block_outbound_network()

    from commander_builder.web.app import create_app

    app = create_app(deck_dir=deck_dir, knowledge_db=db_path)
    print(
        f"[e2e] serving http://{args.host}:{args.port} "
        f"(state={state})",
        flush=True,
    )
    app.run(host=args.host, port=args.port, debug=False, use_reloader=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
