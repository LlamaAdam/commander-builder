"""Generate known-bad "control" decks for pipeline calibration.

The base-vs-v2 soak compares *similar* decks, so a single verdict is
noise-dominated and you can't tell a real signal from chance. Control
decks fix that: a deliberately-broken deck with a LARGE, known-direction
outcome. The headline control is a **do-nothing deck** — keep a real
commander but make the 99-card main all ``Wastes`` (colorless basics,
legal under any color identity). It can't even cast a colored commander,
so it does nothing and should lose ~every game.

Pairing a good deck against a control is a calibration canary: if the
harness can't show the good deck crushing an obviously-broken one, the
*measurement* is suspect (see calibration_check.py).

Dry run by default: prints what would be written. ``--apply`` writes. A
file that already exists is never replaced unless ``--force`` is given.

Usage:
  python scripts/make_control_decks.py                    # list the default set
  python scripts/make_control_decks.py --apply            # build it into the deck dir
  python scripts/make_control_decks.py --source "<deck.dck>" --out "<control.dck>" --apply
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# This checkout's package, not whichever one is installed: from a worktree
# the installed package is another checkout, with another deck folder.
REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from commander_builder.dck_utils import list_deck_files  # noqa: E402
from commander_builder.forge_runner import VENDOR_FORGE  # noqa: E402

DECK_DIR = VENDOR_FORGE / "userdata" / "decks" / "commander"
#: " v2 ", " v3 ": a curated version; the base deck lends the commander.
_VERSION_RE = re.compile(r"\sv\d+\s")


def _commander_block(deck_text: str) -> list[str]:
    """Extract the ``[Commander]`` section's card lines from a .dck."""
    lines = deck_text.splitlines()
    out: list[str] = []
    in_cmd = False
    for ln in lines:
        s = ln.strip()
        if s.lower() == "[commander]":
            in_cmd = True
            continue
        if in_cmd:
            if s.startswith("["):
                break
            if s:
                out.append(s)
    return out


def make_do_nothing(source_text: str, name: str) -> str:
    """Build a do-nothing control: source's commander + 99 Wastes main."""
    cmd = _commander_block(source_text)
    if not cmd:
        raise ValueError("source deck has no [Commander] section")
    return (
        "[metadata]\n"
        f"Name={name}\n"
        "[Commander]\n"
        + "\n".join(cmd) + "\n"
        "[Main]\n"
        "99 Wastes\n"
    )


def _bracket(name: str) -> str:
    import re
    m = re.search(r"\[B\d\]", name)
    return m.group(0) if m else "[B3]"


def write_control(out: Path, text: str, *, apply: bool, force: bool) -> str:
    """Write one control deck and return the line to print.

    2027-01-01. WHY: ``--out "<an existing deck>.dck"`` used to replace
    that deck with 99 Wastes, no backup, and a bare run wrote into the
    real deck folder at once. Now nothing is written without ``apply``,
    and an existing file is left alone unless ``force`` is given.
    Raises ``FileExistsError`` for an existing file without ``force``.
    """
    if out.exists() and not force:
        raise FileExistsError(str(out))
    if not apply:
        return f"would write {out.name}"
    with open(out, "w" if force else "x", encoding="utf-8", newline="") as fh:
        fh.write(text)
    return f"wrote {out.name}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="make_control_decks")
    ap.add_argument("--source", default=None,
                    help="Source .dck to borrow a commander from. Omit to "
                         "build the default set from a few existing decks.")
    ap.add_argument("--out", default=None, help="Output path (with --source).")
    ap.add_argument("--deck-dir", type=Path, default=DECK_DIR)
    ap.add_argument("--apply", action="store_true",
                    help="write the deck(s) (default: dry run, print what "
                         "would be written)")
    ap.add_argument("--force", action="store_true",
                    help="replace a file that already exists")
    args = ap.parse_args(argv)
    if not args.apply:
        print("make_control_decks -- dry run (nothing written; --apply to write)")

    if args.source:
        src = Path(args.source)
        out = Path(args.out) if args.out else (
            args.deck_dir / f"[CONTROL] do-nothing {_bracket(src.name)}.dck")
        text = make_do_nothing(src.read_text(encoding="utf-8"),
                               f"CONTROL do-nothing {_bracket(src.name)}")
        try:
            print(write_control(out, text, apply=args.apply, force=args.force))
        except FileExistsError:
            print(f"ERROR: {out} already exists; nothing written "
                  f"(--force replaces it).", file=sys.stderr)
            return 2
        return 0

    # Default set: one do-nothing control per bracket we have decks for,
    # borrowing a real commander so the deck loads in Forge.
    made = skipped = 0
    seen_brackets: set[str] = set()
    for p in list_deck_files(args.deck_dir, "[[]USER[]]*.dck"):
        if _VERSION_RE.search(p.name) or "-detune" in p.name or "SPDET" in p.name:
            continue
        b = _bracket(p.name)
        if b in seen_brackets:
            continue
        seen_brackets.add(b)
        out = args.deck_dir / f"[CONTROL] do-nothing {b}.dck"
        text = make_do_nothing(p.read_text(encoding="utf-8"), f"CONTROL do-nothing {b}")
        try:
            line = write_control(out, text, apply=args.apply, force=args.force)
        except FileExistsError:
            print(f"kept {out.name}: it already exists (--force replaces it)")
            skipped += 1
            continue
        print(f"{line}  (commander from {p.name})")
        made += 1
    verb = "created" if args.apply else "would create"
    print(f"{verb} {made} control deck(s); {skipped} already there")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
