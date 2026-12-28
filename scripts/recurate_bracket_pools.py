"""One-off maintenance: re-curate the opponent pools against the Commander
bracket rules of 2026-12-14 (owner decision BR-D3, 2026-12-20).

WHY: ``_pools/B4.json`` / ``_pools/B5.json`` (and any other ``B<n>.json``)
were curated when Bracket 4 meant "no restrictions short of cEDH". Since
2026-12-14 Bracket 4 has limits (six Game Changers, three Permanent Fast
Mana, no mass land denial), and Bracket 3 lost fast mana and two-card
combos. A pool deck that breaks its pool's bracket under the new table is
a stronger table than the bracket it is meant to stand for: the owner
chose to re-curate rather than grandfather.

WHAT IT CHECKS - every deck named in a pool's ``pool_a`` / ``pool_b``,
with the same rule floor ``commander-bracket-audit`` uses
(``bracket_audit.audit_deck``): a deck whose floor is ABOVE its pool's
bracket is proposed for the pool of its floor (an old Bracket 4 deck over
the new Bracket 4 limits belongs in the Bracket 5 pool). The ``[REF]`` /
``[CONTROL]`` / ``[PREMADE]`` sets are deck FILES, not pool members, so
they are checked and REPORTED only - their bracket is the filename tag,
and this script never renames a file.

WHAT ``--apply`` CHANGES - pool JSON membership only:
  * the deck's filename leaves its pool's ``pool_a`` / ``pool_b``;
  * it joins the shorter slice of the target bracket's pool JSON, if that
    pool exists (a missing target pool is NOT created - a one-deck pool is
    worse than none, because ``commander-match`` falls back to on-disk
    opponents only when no pool exists; the report says to curate it);
  * both JSONs gain a ``recurated`` entry recording the move and reason.
``scores`` / ``rejected`` are left as measured. Each JSON that changes is
first copied beside itself (``B4.json.bak-<UTC timestamp>``) and then
replaced atomically. Deck files are never touched.

Dry-run by default, with a per-deck reason; pass ``--apply`` on the PC
that holds the pools. Offline: local caches only. Idempotent - a second
run finds nothing to move.

Usage:
    python scripts/recurate_bracket_pools.py                 # dry-run
    python scripts/recurate_bracket_pools.py --apply         # write
    python scripts/recurate_bracket_pools.py --deck-dir D --pool-dir D/_pools
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from commander_builder.atomic_io import atomic_write_text  # noqa: E402
from commander_builder.dck_utils import list_deck_files  # noqa: E402
from commander_builder.bracket_audit import (  # noqa: E402
    audit_deck,
    offline_game_changers,
)
from commander_builder.bracket_rules import RULES_AS_OF  # noqa: E402

_POOL_NAME = re.compile(r"^B([1-5])\.json$")
REFERENCE_PREFIXES = ("[REF]", "[CONTROL]", "[PREMADE]")
SLICES = ("pool_a", "pool_b")
#: ``commander-match`` refuses a pool with fewer opponents than this.
MIN_POOL_SIZE = 3


def _load_pools(pool_dir: Path) -> tuple[dict[int, dict], list[str]]:
    pools: dict[int, dict] = {}
    problems: list[str] = []
    for path in sorted(pool_dir.glob("B*.json")):
        m = _POOL_NAME.match(path.name)
        if not m:
            continue  # B4_analysis.json and friends
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{path.name}: unreadable ({exc}) - skipped")
            continue
        if not isinstance(data, dict):
            problems.append(f"{path.name}: not a pool object - skipped")
            continue
        pools[int(m.group(1))] = data
    return pools, problems


def plan(deck_dir: Path, pool_dir: Path) -> dict:
    """Read everything, change nothing. Returns the proposed moves, the
    report-only reference findings and what could not be checked."""
    pools, problems = _load_pools(pool_dir)
    moves: list[dict] = []
    kept = 0
    unchecked: list[dict] = []
    reference: list[dict] = []
    with offline_game_changers() as bundled:
        if bundled:
            problems.append(
                "Game Changers: no trusted local cache - the bundled list "
                "was used"
            )
        for bracket, data in sorted(pools.items()):
            for slice_name in SLICES:
                for deck in list(data.get(slice_name) or []):
                    path = deck_dir / deck
                    if not path.is_file():
                        unchecked.append({
                            "deck": deck, "pool": bracket,
                            "why": "deck file not found in the deck "
                                   "directory - left in its pool",
                        })
                        continue
                    # Against the POOL's bracket, not the filename tag:
                    # the question is whether the deck fits this table.
                    found = audit_deck(path, against=bracket)
                    if found["state"] == "unreadable":
                        unchecked.append({
                            "deck": deck, "pool": bracket,
                            "why": found["unchecked"][0]
                                   + " - left in its pool",
                        })
                        continue
                    if found["state"] == "not_checked":
                        # A rule check failed for this deck, so "it fits"
                        # is not known. Leave it where it is and say so.
                        unchecked.append({
                            "deck": deck, "pool": bracket,
                            "why": "bracket check failed ("
                                   + "; ".join(found.get("errors") or ["no detail"])
                                   + ") - left in its pool",
                        })
                        continue
                    if not found["contradicted"]:
                        kept += 1
                        continue
                    moves.append({
                        "deck": deck, "from": bracket,
                        "to": min(found["floor"], 5),
                        "slice": slice_name,
                        "reasons": found["reasons"],
                        "estimate_note": found["estimate_note"],
                        "target_pool_exists": min(found["floor"], 5) in pools,
                    })
        for path in list_deck_files(deck_dir):
            if not path.name.startswith(REFERENCE_PREFIXES):
                continue
            found = audit_deck(path)
            if found["contradicted"]:
                reference.append({
                    "deck": path.name, "declared": found["declared"],
                    "floor": found["floor"], "reasons": found["reasons"],
                    "estimate_note": found["estimate_note"],
                })
    sizes_after = {
        b: sum(len(d.get(s) or []) for s in SLICES) for b, d in pools.items()
    }
    for mv in moves:
        sizes_after[mv["from"]] -= 1
        if mv["target_pool_exists"]:
            already = any(
                mv["deck"] in (pools[mv["to"]].get(s) or []) for s in SLICES
            )
            if not already:
                sizes_after[mv["to"]] += 1
    return {
        "rules_as_of": RULES_AS_OF,
        "deck_dir": str(deck_dir), "pool_dir": str(pool_dir),
        "pools": {b: sum(len(d.get(s) or []) for s in SLICES)
                  for b, d in pools.items()},
        "sizes_after": sizes_after,
        "moves": moves, "kept": kept, "unchecked": unchecked,
        "reference": reference, "problems": problems,
        "applied": False, "backups": [],
    }


def apply(summary: dict, pool_dir: Path, *, now: Optional[datetime] = None) -> dict:
    """Write the planned moves: pool JSON membership only, backup first."""
    if not summary["moves"]:
        return summary
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    pools, _ = _load_pools(pool_dir)
    touched: set[int] = set()
    for mv in summary["moves"]:
        src = pools[mv["from"]]
        for slice_name in SLICES:
            members = src.get(slice_name) or []
            if mv["deck"] in members:
                members.remove(mv["deck"])
        entry = {
            "date": now.date().isoformat(), "rules_as_of": RULES_AS_OF,
            "deck": mv["deck"], "from": mv["from"], "to": mv["to"],
            "reasons": mv["reasons"],
            "joined_target_pool": False,
        }
        touched.add(mv["from"])
        dst = pools.get(mv["to"])
        if dst is not None:
            if not any(mv["deck"] in (dst.get(s) or []) for s in SLICES):
                shorter = min(SLICES, key=lambda s: len(dst.setdefault(s, [])))
                dst[shorter].append(mv["deck"])
            entry["joined_target_pool"] = True
            dst.setdefault("recurated", []).append(dict(entry))
            touched.add(mv["to"])
        src.setdefault("recurated", []).append(entry)
    backups: list[str] = []
    for bracket in sorted(touched):
        path = pool_dir / f"B{bracket}.json"
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        shutil.copy2(path, backup)
        backups.append(str(backup))
        atomic_write_text(path, json.dumps(pools[bracket], indent=2))
    summary["applied"] = True
    summary["backups"] = backups
    return summary


def print_report(summary: dict) -> None:
    mode = ("APPLIED" if summary["applied"]
            else "DRY-RUN (pass --apply to write)")
    print(f"recurate_bracket_pools - {mode}")
    print(f"  rules of {summary['rules_as_of']}; scope: pool JSON membership "
          f"only - deck files are never renamed or edited")
    print(f"  pools: " + (", ".join(
        f"B{b} ({n} decks)" for b, n in sorted(summary["pools"].items())
    ) or "none found") + f"   in {summary['pool_dir']}")
    for p in summary["problems"]:
        print(f"  WARNING: {p}")
    print(f"  within their pool's rules: {summary['kept']}   "
          f"to move: {len(summary['moves'])}   "
          f"could not check: {len(summary['unchecked'])}")
    for mv in summary["moves"]:
        tail = ("" if mv["target_pool_exists"] else
                f" - no B{mv['to']}.json on disk: the deck only LEAVES "
                f"B{mv['from']}; run `commander-curate --bracket {mv['to']}`")
        print(f"\n  {mv['deck']}\n    B{mv['from']} pool -> B{mv['to']} pool"
              f"{tail}   ({mv['estimate_note']})")
        for r in mv["reasons"]:
            print(f"      - {r}")
    for u in summary["unchecked"]:
        print(f"\n  NOT CHECKED: {u['deck']} (B{u['pool']} pool): {u['why']}")
    if summary["moves"]:
        print()
        for b, n in sorted(summary["sizes_after"].items()):
            warn = ""
            if n < MIN_POOL_SIZE:
                warn = (f"   WARNING: below the {MIN_POOL_SIZE} opponents "
                        f"commander-match needs - re-run `commander-curate "
                        f"--bracket {b}`")
            print(f"  B{b} pool after: {n} deck(s){warn}")
    print(f"\n  reference sets ({' / '.join(REFERENCE_PREFIXES)}) - report "
          f"only, nothing is changed: {len(summary['reference'])} deck(s) "
          f"break their tag's rules")
    for ref in summary["reference"]:
        print(f"    {ref['deck']}: declares B{ref['declared']}, rules floor "
              f"B{ref['floor']} ({ref['estimate_note']})")
        for r in ref["reasons"]:
            print(f"      - {r}")
    for b in summary["backups"]:
        print(f"  backup written: {b}")


def main(argv: Optional[list[str]] = None) -> int:
    from commander_builder.pool_curator import DECK_DIR

    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--deck-dir", default=None,
                    help=f"directory of .dck files (default: {DECK_DIR})")
    ap.add_argument("--pool-dir", default=None,
                    help="directory of B<n>.json pools "
                         "(default: <deck-dir>/_pools)")
    ap.add_argument("--apply", action="store_true",
                    help="rewrite pool membership (default: dry-run)")
    ap.add_argument("--json", action="store_true",
                    help="emit the summary as JSON")
    args = ap.parse_args(argv)

    deck_dir = Path(args.deck_dir) if args.deck_dir else DECK_DIR
    pool_dir = Path(args.pool_dir) if args.pool_dir else deck_dir / "_pools"
    if not pool_dir.is_dir():
        print(f"ERROR: pool directory not found: {pool_dir}", file=sys.stderr)
        return 2
    summary = plan(deck_dir, pool_dir)
    if args.apply:
        summary = apply(summary, pool_dir)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print_report(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
