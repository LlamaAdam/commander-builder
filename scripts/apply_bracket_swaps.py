"""Apply card swaps to .dck files, then re-check each deck against its bracket.

WHY (2026-12-22): after WotC's bracket update of 2026-12-14 the owner's
``commander-bracket-audit`` listed several of his own decks above the
bracket in their ``[B<n>]`` tag. He chose to swap a few cards so each deck
fits its tag again, then carry on from there. This applies a list of
swaps (``deck,card_out,card_in`` CSV, extra columns ignored) and, before
anything is written, runs the same audit on the result, so the report
says per deck whether it now fits its bracket and, if not, why not.

Safety, in order:

* Dry run by default: nothing is written without ``--apply``.
* A swap is refused, and its deck left untouched, if the card going out
  is not in the deck's [Commander]/[Main] section, or the card coming in
  is already there (singleton).
* The owner's own swap rules (``data/user_rules.yaml`` guards and the
  swap process steps 4 to 6: role floors, fixing rocks, multi-role cards,
  engine pieces, legend-rule copies) run on every swap. A swap that
  breaks one is printed as ``OWNER RULE`` with the reason and its deck is
  left untouched, unless ``--override-owner-rules`` is given (the rules
  are his, and a bracket fix can be a judgment call against them).
* ``--apply`` writes only decks whose every swap applied, keeps
  ``<deck>.dck.bak`` beside each one, and changes one line per swap; all
  other lines are kept byte for byte.

    python scripts/apply_bracket_swaps.py scripts/bracket_downswaps_2026-12-22.csv
    python scripts/apply_bracket_swaps.py scripts/bracket_downswaps_2026-12-27.csv
    python scripts/apply_bracket_swaps.py <swaps.csv> --apply
    python scripts/apply_bracket_swaps.py <swaps.csv> --deck-dir D [--apply]
"""
from __future__ import annotations

import argparse
import csv
import shutil
import sys
import tempfile
from collections import OrderedDict
from pathlib import Path

from commander_builder.dck_utils import parse_card_line, read_deck_text

CARD_SECTIONS = ("[commander]", "[main]")

#: Basic lands are exempt from the singleton rule: bringing one in adds
#: to its existing line instead of being refused (2026-12-22: the owner's
#: dry run refused "Swamp is already in the deck").
BASICS = {"plains", "island", "swamp", "mountain", "forest", "wastes"} | {
    f"snow-covered {b}" for b in ("plains", "island", "swamp", "mountain", "forest", "wastes")}


def _key(name: str) -> str:
    return name.split("//")[0].strip().lower()


def apply_to_text(text: str, swaps: list[tuple[str, str]]) -> tuple[str, list[str]]:
    """Return ``(new_text, problems)``; ``problems`` empty means every swap applied."""
    lines = text.splitlines()
    problems: list[str] = []
    present: dict[str, int] = {}
    in_cards = False
    for i, raw in enumerate(lines):
        s = raw.strip()
        if s.startswith("[") and s.endswith("]"):
            in_cards = s.lower() in CARD_SECTIONS
            continue
        if in_cards:
            parsed = parse_card_line(s)
            if parsed and parsed[1]:
                present.setdefault(_key(parsed[1]), i)
    for out, add in swaps:
        basic = _key(add) in BASICS
        if _key(add) in present and not basic:
            problems.append(f"{add} is already in the deck")
            continue
        idx = present.pop(_key(out), None)
        if idx is None:
            problems.append(f"{out} is not in the deck")
            continue
        if basic and _key(add) in present:
            j = present[_key(add)]
            qty, name = parse_card_line(lines[j].strip())
            lines[j] = f"{qty + 1} {name}"
            lines[idx] = None
        else:
            lines[idx] = f"1 {add}"
            present[_key(add)] = idx
    trailing = "\n" if text.endswith("\n") else ""
    return "\n".join(l for l in lines if l is not None) + trailing, problems


def owner_rule_findings(text: str, swaps: list[tuple[str, str]], bracket: int,
                        *, card_lookup=None) -> tuple[list[str], list[str]]:
    """``(refusals, not_checked)`` from the owner's guards, one swap at a
    time on a running copy of the deck (so the second swap is judged
    against the deck as the first one left it)."""
    from commander_builder import user_guards
    from commander_builder.bracket_audit import offline_game_changers

    refusals: list[str] = []
    notes: list[str] = []
    running = text
    with offline_game_changers():
        for out, add in swaps:
            outcome = user_guards.filter_swaps(
                running, [add], [out], bracket=bracket, card_lookup=card_lookup)
            for r in outcome.refusals:
                refusals.append(f"{r.guard}: {r.reason}")
            for n in outcome.not_checked:
                d = n.to_dict() if hasattr(n, "to_dict") else {"reason": str(n)}
                notes.append(f"{d.get('guard', 'check')}: {d.get('reason', d)}")
            running, _ = apply_to_text(running, [(out, add)])
    return refusals, notes


def read_swaps(path: Path) -> "OrderedDict[str, list[tuple[str, str]]]":
    by_deck: "OrderedDict[str, list[tuple[str, str]]]" = OrderedDict()
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            deck, out, add = (row.get(k, "").strip() for k in ("deck", "card_out", "card_in"))
            if deck and out and add:
                by_deck.setdefault(deck, []).append((out, add))
    return by_deck


def read_targets(path: Path) -> dict[str, int]:
    """Optional ``target_bracket`` column (2026-12-28): the bracket the
    owner wants a deck to END at when that differs from the ``[B<n>]`` in
    its file name (Dog Moves: tagged B4, wanted at B2). The swaps are then
    judged against the target, and ``--apply`` writes the deck under the
    retagged name, keeping the old file as ``<old name>.bak``."""
    targets: dict[str, int] = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            deck = (row.get("deck") or "").strip()
            raw = (row.get("target_bracket") or "").strip()
            if deck and raw:
                value = int(raw)
                if not 1 <= value <= 5:
                    raise ValueError(f"target_bracket must be 1 to 5, got {raw!r} for {deck}")
                if targets.setdefault(deck, value) != value:
                    raise ValueError(f"two different target_bracket values for {deck}")
    return targets


def retagged_name(name: str, bracket: int) -> str:
    """``[USER] Dog Moves [B4].dck`` at 2 is ``[USER] Dog Moves [B2].dck``."""
    import re
    new, n = re.subn(r"\[B[1-5]\](?=\.dck$)", f"[B{bracket}]", name)
    if n != 1:
        raise ValueError(f"no [B<n>] tag before .dck in {name!r}")
    return new


def main(argv: list[str] | None = None) -> int:
    from commander_builder.bracket_audit import audit_deck, offline_game_changers
    from commander_builder.pool_curator import DECK_DIR

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("swaps", help="CSV with deck, card_out, card_in columns")
    ap.add_argument("--deck-dir", default=None, help=f"directory of .dck files (default: {DECK_DIR})")
    ap.add_argument("--apply", action="store_true", help="write the decks (a .bak is kept beside each)")
    ap.add_argument("--override-owner-rules", action="store_true",
                    help="apply swaps even when one breaks the owner's own swap rules")
    args = ap.parse_args(argv)
    deck_dir = Path(args.deck_dir) if args.deck_dir else DECK_DIR
    if not deck_dir.is_dir():
        print(f"ERROR: deck directory not found: {deck_dir}", file=sys.stderr)
        return 2

    mode = "APPLY" if args.apply else "dry run (nothing written; --apply to write)"
    print(f"apply_bracket_swaps -- {mode}\n  deck dir: {deck_dir}")
    written = refused = still_over = 0
    targets = read_targets(Path(args.swaps))
    for deck, swaps in read_swaps(Path(args.swaps)).items():
        path = deck_dir / deck
        print(f"\n{deck}")
        target = targets.get(deck)
        out_name = retagged_name(deck, target) if target else deck
        if out_name != deck:
            print(f"    target: Bracket {target}; written as {out_name}")
        for out, add in swaps:
            print(f"    OUT {out}  ->  IN {add}")
        if not path.is_file():
            print("    REFUSED: deck file not found")
            refused += 1
            continue
        text = read_deck_text(path, warn=False)
        new_text, problems = apply_to_text(text, swaps)
        if problems:
            for p in problems:
                print(f"    REFUSED: {p}")
            print("    deck left unchanged")
            refused += 1
            continue
        from commander_builder.bracket_audit import declared_bracket
        declared = declared_bracket(out_name)
        if declared is not None:
            broken, notes = owner_rule_findings(text, swaps, declared)
            for b in broken:
                print(f"    OWNER RULE: {b}")
            for n in notes:
                print(f"    owner rule not checked: {n}")
            if broken and not args.override_owner_rules:
                print("    deck left unchanged (--override-owner-rules to apply anyway)")
                refused += 1
                continue
        with tempfile.TemporaryDirectory() as tmp, offline_game_changers():
            probe = Path(tmp) / out_name
            probe.write_text(new_text, encoding="utf-8")
            finding = audit_deck(probe)
        if finding["contradicted"]:
            still_over += 1
            print(f"    after the swaps: still above B{finding['declared']} "
                  f"(rules floor B{finding['floor']}):")
            for r in finding["reasons"]:
                print(f"      - {r}")
        else:
            print(f"    after the swaps: fits B{finding['declared']} ({finding['estimate_note']})")
        # 2026-12-27: a combo that needs a third card sets no two-card
        # floor; it is still said, so the owner can raise it at the table.
        for flag in finding.get("rule_zero_flags") or []:
            print(f"    rule zero: {flag}")
        for u in finding["unchecked"]:
            print(f"    not checked: {u}")
        if args.apply:
            dest = path.with_name(out_name)
            if dest != path and dest.exists():
                print(f"    REFUSED: {out_name} already exists; deck left unchanged")
                refused += 1
                continue
            shutil.copy2(path, path.with_name(path.name + ".bak"))
            dest.write_text(new_text, encoding="utf-8")
            if dest != path:
                path.unlink()
        written += 1
    verb = "wrote" if args.apply else "would write"
    print(f"\n{verb} {written} deck(s){'' if args.apply else ' (dry run, nothing written)'}; "
          f"refused {refused}; still above their bracket after swaps: {still_over}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
