"""Repair .dck card lines that still carry a Moxfield/Arena printing tail.

WHY (2026-12-22): Moxfield's text export writes ``1 Sol Ring (SOC) 427 *F*``.
Before the importer learned the ``*F*`` / ``*E*`` finish markers, lines
like that kept the whole tail in the card name, so the saved .dck holds a
name that neither Forge nor the oracle cache knows: Forge leaves the card
out of the deck it plays, and every offline signal skips it. The owner's
``commander-oracle-refresh --from-bulk --all`` on 2026-12-22 listed 100
such names across the library.

This rewrites each such line to ``<qty> <Name>`` (the printing is dropped,
as ``import_formats.arena_to_dck`` does; Forge picks a printing itself).
Lines for the same card that become identical are merged within their
section. Only ``[Commander]``, ``[Main]`` and ``[Sideboard]`` lines change;
metadata and every other line are kept byte for byte.

Dry run by default: prints what would change. ``--apply`` writes, keeping
``<file>.bak`` beside each changed deck.

    python scripts/repair_dck_printings.py
    python scripts/repair_dck_printings.py --apply
    python scripts/repair_dck_printings.py --deck-dir D [--apply]
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from commander_builder.dck_utils import list_deck_files, read_deck_text
from commander_builder.import_formats import strip_printing_tail

CARD_SECTIONS = ("[commander]", "[main]", "[sideboard]")


def repair_text(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Return ``(new_text, [(old_line, new_line), ...])``."""
    out: list[str] = []
    changes: list[tuple[str, str]] = []
    in_cards = False
    # Index into ``out`` of the line holding each name in this section,
    # so a repaired line can merge into an earlier one for the same card.
    seen: dict[str, int] = {}
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("[") and s.endswith("]"):
            in_cards = s.lower() in CARD_SECTIONS
            seen = {}
            out.append(raw)
            continue
        if not in_cards or not s or not s[0].isdigit():
            out.append(raw)
            continue
        new = strip_printing_tail(s)
        qty_str, _, name = new.partition(" ")
        key = name.strip().lower()
        if new != s:
            changes.append((s, new))
            if key in seen:
                prev = out[seen[key]].strip()
                pq, _, pn = prev.partition(" ")
                out[seen[key]] = f"{int(pq) + int(qty_str)} {pn}"
                continue
            seen[key] = len(out)
            out.append(new)
            continue
        if key and "|" not in name and key not in seen:
            seen[key] = len(out)
        out.append(raw)
    trailing = "\n" if text.endswith("\n") else ""
    return "\n".join(out) + trailing, changes


def main(argv: list[str] | None = None) -> int:
    from commander_builder.pool_curator import DECK_DIR

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--deck-dir", default=None,
                    help=f"directory of .dck files (default: {DECK_DIR})")
    ap.add_argument("--apply", action="store_true",
                    help="write the repaired decks (a .bak is kept beside each)")
    args = ap.parse_args(argv)
    deck_dir = Path(args.deck_dir) if args.deck_dir else DECK_DIR
    if not deck_dir.is_dir():
        print(f"ERROR: deck directory not found: {deck_dir}", file=sys.stderr)
        return 2

    mode = "APPLY" if args.apply else "dry run (nothing written; --apply to write)"
    print(f"repair_dck_printings -- {mode}\n  deck dir: {deck_dir}")
    files = lines = 0
    for path in list_deck_files(deck_dir):
        text = read_deck_text(path)
        new_text, changes = repair_text(text)
        if not changes:
            continue
        files += 1
        lines += len(changes)
        print(f"\n{path.name}: {len(changes)} line(s)")
        for old, new in changes:
            print(f"    {old}  ->  {new}")
        if args.apply:
            shutil.copy2(path, path.with_name(path.name + ".bak"))
            path.write_text(new_text, encoding="utf-8")
    verb = "repaired" if args.apply else "would repair"
    print(f"\n{verb} {lines} line(s) in {files} deck(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
