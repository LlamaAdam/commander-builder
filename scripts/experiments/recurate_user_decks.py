"""Curate the next version of every [USER] base deck.

Uses commander-auto-curate's curator (in process). Each deck gets the next
free version beside it (`` v2 ``, or `` v3 `` when a `` v2 `` exists, ...;
``proposer.next_free_version_path``): nothing is overwritten.

DRY RUN BY DEFAULT (2027-01-01). A bare run lists the decks it would
curate and stops; ``--apply`` runs the curator. WHY: this works on the
owner's real deck folder, one curator call per deck, and used to start at
once with no listing. It also took its own output as input: only `` v2 ``
files were skipped, so a second run curated every `` v3 `` into a `` v4 ``.
Every versioned file (`` vN ``) is now left out, like the detuned, SPDET
and POP lists.

Mode default 'overhaul' (up to 15 swaps) so every deck gets a meaningfully
different version to test; pass 'polish' for the curator's conservative
call.

Usage:
  python scripts/experiments/recurate_user_decks.py [overhaul|polish|free]
  python scripts/experiments/recurate_user_decks.py overhaul --apply
  python scripts/experiments/recurate_user_decks.py --deck-dir D [--apply]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from commander_builder.forge_runner import VENDOR_FORGE  # noqa: E402
from commander_builder.proposer import auto_curate_main  # noqa: E402
from commander_builder.web._helpers import _bracket_from_filename  # noqa: E402

DECK_DIR = VENDOR_FORGE / "userdata" / "decks" / "commander"

MODES = ("overhaul", "polish", "free")
#: " v2 ", " v13 ": a curated version, never a base.
_VERSION_RE = re.compile(r"\sv\d+\s")
_SKIP_MARKERS = ("-detune", "SPDET", "POP")


def is_base_deck(name: str) -> bool:
    """A [USER] deck file that is not a version, a detuned list or a pool list."""
    return (name.startswith("[USER]") and name.endswith(".dck")
            and not _VERSION_RE.search(name)
            and not any(marker in name for marker in _SKIP_MARKERS))


def base_decks(deck_dir: Path) -> list[Path]:
    return [p for p in sorted(Path(deck_dir).glob("[[]USER[]]*.dck"))
            if is_base_deck(p.name)]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("mode", nargs="?", default="overhaul", choices=MODES)
    ap.add_argument("--apply", action="store_true",
                    help="run the curator (default: list the decks and stop)")
    ap.add_argument("--deck-dir", default=None,
                    help=f"directory of .dck files (default: {DECK_DIR})")
    args = ap.parse_args(argv)
    deck_dir = Path(args.deck_dir) if args.deck_dir else DECK_DIR
    if not deck_dir.is_dir():
        print(f"ERROR: deck directory not found: {deck_dir}", file=sys.stderr)
        return 2

    bases = base_decks(deck_dir)
    if not args.apply:
        print(f"recurate_user_decks -- dry run (nothing curated; --apply to run)\n"
              f"  deck dir: {deck_dir}\n  mode: {args.mode}", flush=True)
        for p in bases:
            print(f"  would curate: {p.name} (B{_bracket_from_filename(p.name) or 3})")
        print(f"\nwould curate {len(bases)} deck(s)", flush=True)
        return 0

    print(f"re-curating {len(bases)} decks in {args.mode} mode", flush=True)
    ok = fail = 0
    for p in bases:
        br = _bracket_from_filename(p.name) or 3
        print(f"\n=== {p.name} (B{br}) ===", flush=True)
        try:
            rc = auto_curate_main([str(p), "--bracket", str(br),
                                   "--mode", args.mode, "--no-log"])
        except Exception as exc:  # noqa: BLE001
            print(f"  EXC {type(exc).__name__}: {exc}", flush=True)
            fail += 1
            continue
        if rc == 0:
            ok += 1
        else:
            fail += 1
        print(f"  rc={rc}", flush=True)
    print(f"\ndone: {ok} curated, {fail} failed", flush=True)
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
