"""Calibration canary: prove the A/B harness detects an obvious problem.

Runs a known-good deck against a pod of three do-nothing controls (99
Wastes each, see make_control_decks.py) and checks that the good deck
wins. This is a sanity check on the *measurement*: base-vs-v2 sims are
noise-dominated, so if you ever doubt a verdict, run this. A PASS means
the pipeline can resolve a clear difference; a FAIL means the harness or
the scoring is broken, independent of any deck-quality question.

Only FINISHED games count (``sim_outcomes.scored_wins``, the project's
played-only default). A game ended by the per-game timeout or by the
clock gives no credit to either deck.

Exit codes:
  0 PASS          the controls won 0 finished games and the good deck won
                  at least 1.
  1 FAIL          a do-nothing control won a finished game.
  2 INCONCLUSIVE  the sim did not complete, or no game finished with a
                  winner among the two measured decks (every game timed
                  out or was drawn). Raise --timeout or --games.

Options: --good, --games, --timeout (see --help).

Usage:
  python scripts/calibration_check.py --good "<good.dck>" --games 6
  python scripts/calibration_check.py            # auto-pick a good deck + build a control
"""
from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

from commander_builder.forge_runner import VENDOR_FORGE, run_ab_simulation
from commander_builder._proposer_sim import _pick_filler_decks
from commander_builder.dck_utils import list_deck_files
from commander_builder.sim_outcomes import scored_wins
from commander_builder.web._helpers import _bracket_from_filename

DECK_DIR = VENDOR_FORGE / "userdata" / "decks" / "commander"


def _build_controls(good_path: Path, n: int) -> list[Path]:
    """Build ``n`` distinct do-nothing controls (different commanders, so
    Forge accepts them as separate decks) matching the good deck's bracket.
    These fill the whole rest of the pod so the good deck faces ONLY broken
    opponents and should win ~every game."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from make_control_decks import make_do_nothing
    b = _bracket_from_filename(good_path.name) or 3
    # Borrow commanders from distinct [USER] decks for variety/legality.
    srcs = [p for p in list_deck_files(DECK_DIR, "[[]USER[]]*.dck")
            if " v2 " not in p.name and "-detune" not in p.name
            and "SPDET" not in p.name and p != good_path]
    out: list[Path] = []
    for i in range(n):
        src = srcs[i % len(srcs)] if srcs else good_path
        p = DECK_DIR / f"[CONTROL] do-nothing calib{i} [B{b}].dck"
        p.write_text(make_do_nothing(src.read_text(encoding="utf-8"),
                                     f"CONTROL do-nothing calib{i} [B{b}]"),
                     encoding="utf-8")
        out.append(p)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="calibration_check")
    ap.add_argument("--good", default=None, help="Known-good .dck (deck A).")
    ap.add_argument("--games", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=360)
    args = ap.parse_args(argv)

    if args.good:
        good = Path(args.good)
    else:
        cand = [p for p in list_deck_files(DECK_DIR, "[[]USER[]]*.dck")
                if " v2 " not in p.name and "-detune" not in p.name
                and "SPDET" not in p.name]
        if not cand:
            raise SystemExit("no [USER] decks to use as the good deck")
        good = cand[0]

    # Pod = good deck + 3 do-nothing controls. The only functional deck is
    # ``good``, so it should win ~every game and the broken decks win 0 —
    # an unambiguous signal that isolates harness correctness from filler
    # strength (the bug in the first version of this check).
    controls = _build_controls(good, 3)
    control_b, fillers = controls[0], [c.name for c in controls[1:]]

    print(f"calibration: GOOD={good.name}  vs a pod of 3 do-nothing controls")
    print(f"  control(deck B)={control_b.name}  fillers={fillers}")
    print(f"  {args.games} games", flush=True)
    res = run_ab_simulation(deck_a_path=good, deck_b_path=control_b,
                            games=args.games, fillers=fillers,
                            timeout_per_game=args.timeout)
    print(f"  status={res.status} good(a)={res.wins_a} control(b)={res.wins_b} "
          f"games={res.games} err={res.error}")

    if res.status != "done":
        print("RESULT: INCONCLUSIVE (sim did not complete)")
        return 2
    code, message = judge(res)
    print(message)
    return code


def judge(res) -> tuple[int, str]:
    """(exit code, RESULT line) for a completed sim, on finished games only.

    ``res.wins_a`` / ``res.wins_b`` may include wins credited for games the
    clock ended; ``scored_wins`` removes them, so a pod that only timed out
    is INCONCLUSIVE rather than a PASS, and a credit to a do-nothing
    control is not a FAIL.
    """
    good, control = scored_wins(res)
    finished = good + control
    credited = (int(res.wins_a or 0) + int(res.wins_b or 0)) - finished
    note = (f" ({credited} win(s) credited for games the clock ended are "
            f"not counted.)" if credited > 0 else "")
    if finished == 0:
        return 2, (f"RESULT: INCONCLUSIVE - no finished game was won by the "
                   f"good deck or the control in {res.games} game(s).{note} "
                   f"Try a higher --timeout or more --games.")
    # The broken deck must win 0 finished games; if a do-nothing deck ever
    # wins one, the scoring is broken.
    if control == 0:
        return 0, (f"RESULT: PASS - broken decks won 0; the good deck won "
                   f"{good} of {finished} finished games "
                   f"({res.games} played).{note} The harness clearly "
                   f"resolves an obviously-broken deck.")
    return 1, (f"RESULT: FAIL - expected the broken deck to win 0 finished "
               f"games. Got good={good}, control={control}.{note} "
               f"Measurement suspect (scoring bug).")


if __name__ == "__main__":
    raise SystemExit(main())
