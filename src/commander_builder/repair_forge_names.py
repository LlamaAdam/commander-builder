"""Rewrite deck files so every card line carries the name Forge accepts.

WHY (2026-12-28). Deck files written before this date name a
double-faced card ``Front // Back`` (``1 Norman Osborn // Green
Goblin|SPM|39``). Forge logs ``An unsupported card was requested`` for
such a line and plays the deck WITHOUT the card. Forge wants the front
face; only real split cards (``Fire // Ice``) keep both halves. See
``forge_names``.

Dry run by default: prints each file with its old and new lines.
``--apply`` rewrites only the affected lines. Everything else in the
file stays byte for byte: line endings, the ``|SET|num`` suffix, the
foil marker, quantities, comments and metadata. The original is kept
beside the deck as ``<file>.bak`` (``<file>.bak.<UTC time>`` when a
``.bak`` is already there; nothing is ever overwritten).

    commander-repair-forge-names                    # dry run, the Forge deck folder
    commander-repair-forge-names --apply
    commander-repair-forge-names <deck dir> [--apply] [--recursive]
    python scripts/repair_dck_forge_names.py ...    # the same command

Skipped: temporary probe decks (``TMP-PROBE`` in the name), backups, and
files that are not valid UTF-8 (named in the output). A two-part name
with no entry in the local card cache is left as written and listed as
unresolved: refresh the cache (``commander-oracle-refresh``) and run
this again. The ``_pools`` JSON files hold deck FILE names, not card
names, and are not touched.

Exit code: 0 when nothing is left to do or everything was handled, 1
when unresolved names remain or a file could not be handled, 2 when the
deck folder is missing.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Optional

from . import forge_names
from .atomic_io import atomic_write_text
from .dck_utils import backup_path, is_probe_name


def deck_files(deck_dir: Path, recursive: bool = False) -> list[Path]:
    """The ``.dck`` files to look at, sorted, without probe decks."""
    pattern = "**/*.dck" if recursive else "*.dck"
    try:
        paths = sorted(p for p in Path(deck_dir).glob(pattern) if p.is_file())
    except OSError:
        return []
    return [p for p in paths if not is_probe_name(p.name)]


def repair_bytes(raw: bytes, lookup: Optional[forge_names.Lookup] = None):
    """``(new_bytes, NameFix)`` for one deck file's bytes. Raises
    ``UnicodeDecodeError`` for a file that is not UTF-8: such a file is
    not rewritten, a replaced character would not be the owner's byte."""
    text = raw.decode("utf-8")
    fix = forge_names.forge_names_text(text, lookup)
    return (fix.text.encode("utf-8") if fix.changed else raw), fix


def repair_file(path: Path, *, apply: bool = False,
                lookup: Optional[forge_names.Lookup] = None) -> dict:
    """Check (and with ``apply`` rewrite) one deck file.

    Returns ``{"changes": [(old, new)], "unresolved": [names], "backup":
    Path | None, "error": str | None}``.
    """
    out: dict = {"changes": [], "unresolved": [], "backup": None, "error": None}
    try:
        raw = path.read_bytes()
    except OSError as exc:
        out["error"] = f"not readable ({exc})"
        return out
    try:
        new_raw, fix = repair_bytes(raw, lookup)
    except UnicodeDecodeError as exc:
        if b" // " in raw:
            out["error"] = (f"not valid UTF-8 (byte {exc.start}); left alone. "
                            f"Re-save it as UTF-8 and run this again")
        return out
    out["changes"] = list(fix.changes)
    out["unresolved"] = list(fix.unresolved)
    if not apply or not fix.changed:
        return out
    if new_raw.count(b"\n") != raw.count(b"\n"):  # cannot happen; never write if it does
        out["error"] = "the line count would change; left alone"
        return out
    try:
        backup = backup_path(path)
        shutil.copy2(path, backup)
        atomic_write_text(path, new_raw.decode("utf-8"))
    except OSError as exc:
        out["error"] = f"not written ({exc})"
        return out
    out["backup"] = backup
    return out


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog=forge_names.REPAIR_COMMAND,
        description="Rewrite deck files so every card line carries the "
                    "name Forge accepts (front face of a double-faced "
                    "card). Dry run unless --apply.",
    )
    ap.add_argument("deck_dir", nargs="?", default=None,
                    help="directory of .dck files (default: the Forge deck folder)")
    ap.add_argument("--deck-dir", dest="deck_dir_opt", default=None,
                    help="same as the positional directory")
    ap.add_argument("--apply", action="store_true",
                    help="write the repaired decks (the original is kept as "
                         ".bak; an existing .bak is never overwritten)")
    ap.add_argument("--recursive", action="store_true",
                    help="also repair .dck files in subfolders")
    return ap


def main(argv: Optional[list[str]] = None, *,
         lookup: Optional[forge_names.Lookup] = None) -> int:
    """``lookup(name)`` supplies card data; default: the local card cache."""
    args = _parser().parse_args(argv)
    chosen = args.deck_dir or args.deck_dir_opt
    if chosen:
        deck_dir = Path(chosen)
    else:
        from .pool_curator import DECK_DIR
        deck_dir = DECK_DIR
    if not deck_dir.is_dir():
        print(f"ERROR: deck directory not found: {deck_dir}", file=sys.stderr)
        return 2

    mode = "APPLY" if args.apply else "dry run (nothing written; --apply to write)"
    print(f"{forge_names.REPAIR_COMMAND} -- {mode}\n  deck dir: {deck_dir}")
    paths = deck_files(deck_dir, args.recursive)
    files = lines = errors = 0
    unresolved: dict[str, list[str]] = {}
    for path in paths:
        result = repair_file(path, apply=args.apply, lookup=lookup)
        shown = str(path.relative_to(deck_dir))
        for name in result["unresolved"]:
            unresolved.setdefault(name, []).append(shown)
        if result["error"]:
            errors += 1
            print(f"\n{shown}\n    SKIPPED: {result['error']}")
            continue
        if not result["changes"]:
            continue
        files += 1
        lines += len(result["changes"])
        print(f"\n{shown}: {len(result['changes'])} line(s)")
        for old, new in result["changes"]:
            print(f"    {old}  ->  {new}")
        if result["backup"] is not None:
            print(f"    original kept as {result['backup'].name}")

    verb = "repaired" if args.apply else "would repair"
    print(f"\n{verb} {lines} line(s) in {files} deck(s); "
          f"looked at {len(paths)} deck file(s)"
          + (f"; skipped {errors}" if errors else ""))
    if unresolved:
        print(f"\nunresolved: {len(unresolved)} two-part name(s) with no "
              f"entry in the local card cache, left as written. Forge "
              f"drops such a card unless it is a split card. Refresh the "
              f"cache (commander-oracle-refresh), then run this again:")
        for name in sorted(unresolved, key=str.lower):
            where = unresolved[name]
            more = f" and {len(where) - 3} more" if len(where) > 3 else ""
            print(f"    {name}  ({'; '.join(where[:3])}{more})")
    else:
        print("unresolved: none")
    return 1 if (unresolved or errors) else 0


if __name__ == "__main__":
    raise SystemExit(main())
