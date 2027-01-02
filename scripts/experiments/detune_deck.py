"""Detune a deck: swap its strongest cards for basic lands.

Purpose: the curation knowledge_log is skewed -- every proposal on an
already-tuned deck loses or ties the Forge A/B sim ("reverted"/"neutral"),
so there are zero "kept" (winning-swap) examples to train an FP-002
classifier. Detuning manufactures positive examples: weaken a good deck,
then run commander-auto-curate on the detuned variant -- the curator's
restorative swaps should beat the crippled deck in sim -> "kept".

Strategy: remove N cards (game-changers first, since those are the deck's
real power; then other non-basic single-copies) and add N basic lands
(distributed across the basic types already in the deck). Card count is
preserved, color identity is unchanged (we only add colors already present),
so the deck stays legal for Forge.

A DETUNED LIST IS MARKED (2026-12-28). Five of the owner's `` v2`` deck
files turned out to be lists of this shape: the strongest 12 cards gone,
12 more basics on the lines that were already there (or ``12 Wastes``),
no mark in the file and a name that read as a curated version. So:

* the text records the basics it was given as ``BasicsPadded=<n> (...)``
  in ``[metadata]`` (``commander_builder.basic_padding``), which the
  bracket audit prints as "possible basic padding";
* ``--out`` must have ``-detune`` in its file name (the marker the other
  scripts skip), so the result cannot be written as a deck version;
* an existing file is never replaced.

SINCE 2027-01-01 (review of the 15 Forest / 15 Island lists):

* those two rules live in ``write_detuned``, not only in ``main``, so any
  caller that writes a detuned list goes through them;
* ``-n`` is bounded (``MAX_REMOVED``; ``--allow-large`` lifts it). With no
  bound, ``-n 30`` turned a deck into a pile of basics;
* the seed that chose the removed cards is printed and written to
  ``[metadata]`` as ``DetuneSeed=<seed>;n=<n>``, so the same list can be
  made again from the same source;
* a card line may carry either printing tail, ``|SET|NUM`` or
  ``(SET) NUM``. The second form used to hide the deck's basics, and all
  the padding went to a new ``Wastes`` line;
* no ``0 Wastes`` line when nothing was removed;
* a double-faced card written ``Front // Back`` is matched against the
  Game Changers list by its front face.

Usage:
    python scripts/experiments/detune_deck.py "<deck.dck>" --out "<deck>-detune [B3].dck" -n 12 [--seed 7]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from commander_builder.basic_padding import stamp_record
from commander_builder.dck_utils import parse_card_line
from commander_builder.game_changers import load_game_changers
from commander_builder.import_formats import strip_printing_tail

#: Required in the output file name; ``calibration_check``,
#: ``make_control_decks``, ``pull_popular_decks`` and
#: ``recurate_user_decks`` skip names that carry it.
DETUNE_MARKER = "-detune"

#: Most cards one detune may take out without ``allow_large``. Twelve is
#: what the FP-002 data set used; beyond it the list is mostly basics.
MAX_REMOVED = 12

#: ``[metadata]`` key that records how the list was made.
SEED_KEY = "DetuneSeed"

_BASICS = {"Forest", "Island", "Swamp", "Mountain", "Plains", "Wastes"}
_METADATA_HEADER = re.compile(r"^\[metadata\][^\r\n]*\r?\n", re.IGNORECASE | re.MULTILINE)
_SEED_LINE = re.compile(rf"^{SEED_KEY}=([^\r\n]*)", re.MULTILINE)


def _card_name(line: str) -> str:
    """Card name of a deck line, whichever printing tail it carries:
    '1 Cyclonic Rift|2XM|47' and '1 Cyclonic Rift (2XM) 47' -> 'Cyclonic Rift'."""
    parsed = parse_card_line(strip_printing_tail(line.strip()))
    return parsed[1] if parsed else ""


def _card_count(line: str) -> int:
    m = re.match(r"^(\d+)\s+", line.strip())
    return int(m.group(1)) if m else 1


def _is_basic(name: str) -> bool:
    return name.replace("Snow-Covered ", "") in _BASICS


def _is_game_changer(name: str, folded: set[str]) -> bool:
    """By full name or by front face: the list holds 'Tergrid, God of
    Fright', a deck line may say 'Tergrid, God of Fright // Tergrid's Lantern'."""
    low = name.lower()
    return low in folded or low.split(" // ")[0].strip() in folded


def _stamp_seed(text: str, seed: int, n: int) -> str:
    """Record ``seed`` and ``n`` in ``[metadata]``. A list detuned from a
    detuned list keeps the earlier record in front of the new one."""
    entry = f"{seed};n={n}"
    old = _SEED_LINE.search(text)
    if old:
        line = f"{SEED_KEY}={old.group(1).strip()} | {entry}"
        return text[:old.start()] + line + text[old.end():]
    line = f"{SEED_KEY}={entry}\n"
    m = _METADATA_HEADER.search(text)
    if not m:
        return f"[metadata]\n{line}" + text
    return text[:m.end()] + line + text[m.end():]


def detune(deck_text: str, n: int = 12, seed: int | None = None, *,
           allow_large: bool = False) -> tuple[str, list[str], int]:
    """Return (detuned_text, removed_card_names, n_basics_added).

    The removal selection is shuffled WITHIN power tiers (game-changers
    first, then other non-basics) so repeated detunes of the same deck
    remove a varied mix -- giving diverse positive examples -- while still
    biasing toward strong cards so the original reliably beats the detuned
    version in sim. ``seed`` fixes the shuffle; without one a fresh seed is
    drawn. Either way it is written to the text (``DetuneSeed=``), so the
    list can be made again.

    Raises ``ValueError`` for a negative ``n`` and for an ``n`` above
    ``MAX_REMOVED`` unless ``allow_large`` is set.
    """
    import random
    if n < 0:
        raise ValueError(f"n must not be negative (got {n})")
    if n > MAX_REMOVED and not allow_large:
        raise ValueError(
            f"n={n} is more than {MAX_REMOVED}: the result would be mostly "
            f"basic lands. Pass allow_large=True (--allow-large) if that is meant.")
    if seed is None:
        seed = random.SystemRandom().randrange(2 ** 31)
    rng = random.Random(seed)
    lines = deck_text.splitlines()

    # Locate [Main] section bounds.
    main_start = main_end = None
    for i, ln in enumerate(lines):
        if ln.strip().lower() == "[main]":
            main_start = i + 1
        elif main_start is not None and ln.strip().startswith("[") and main_end is None:
            main_end = i
    if main_start is None:
        raise ValueError("no [Main] section")
    if main_end is None:
        main_end = len(lines)

    main = lines[main_start:main_end]

    gc = {name.lower() for name in load_game_changers()}

    # Candidate removals: single-copy, non-basic cards. Game-changers first.
    removable_idx = [
        i for i, ln in enumerate(main)
        if ln.strip() and _card_name(ln) and _card_count(ln) == 1
        and not _is_basic(_card_name(ln))
    ]
    # Two power tiers: game-changers, then everything else. Shuffle within
    # each tier (seeded) for variety, then concatenate so GC are still
    # preferred for removal (keeps the power gap large enough to win).
    gc_tier = [i for i in removable_idx if _is_game_changer(_card_name(main[i]), gc)]
    other_tier = [i for i in removable_idx if not _is_game_changer(_card_name(main[i]), gc)]
    rng.shuffle(gc_tier)
    rng.shuffle(other_tier)
    removable_idx = gc_tier + other_tier

    to_remove = removable_idx[:n]
    removed_names = [_card_name(main[i]) for i in to_remove]
    n_removed = len(to_remove)

    # Existing basic-land print lines (to know how to pad mana).
    basic_lines = [i for i, ln in enumerate(main)
                   if ln.strip() and _is_basic(_card_name(ln))]
    if not basic_lines and n_removed:
        # Nonbasic-heavy manabase (no basics to bump). Add a Wastes line --
        # Wastes is a colorless basic, legal in EVERY Commander deck (no
        # color-identity violation) -- and pad into it. Only when there is
        # something to pad: a "0 Wastes" line is not a card line.
        main.append("0 Wastes")
        basic_lines = [len(main) - 1]

    # Remove (mark None), then distribute n_removed extra basics across the
    # existing basic-land lines round-robin (bump their counts). The rest
    # of each line (name and printing tail) is kept as written.
    for i in to_remove:
        main[i] = None  # type: ignore
    breakdown: dict[str, int] = {}
    for k in range(n_removed):
        bi = basic_lines[k % len(basic_lines)]
        cnt = _card_count(main[bi])
        rest = main[bi].strip()[len(str(cnt)):].lstrip()
        main[bi] = f"{cnt + 1} {rest}"
        basic = _card_name(main[bi])
        breakdown[basic] = breakdown.get(basic, 0) + 1

    new_main = [ln for ln in main if ln is not None]
    out = lines[:main_start] + new_main + lines[main_end:]
    text = "\n".join(out) + "\n"
    if n_removed:
        text = _stamp_seed(text, seed, n_removed)
    # The list says in its own text how many basics it was given.
    return stamp_record(text, n_removed, breakdown), removed_names, n_removed


def read_seed(deck_text: str) -> str | None:
    """The ``DetuneSeed=`` record of a list (``'<seed>;n=<n>'``), or None."""
    m = _SEED_LINE.search(deck_text)
    return m.group(1).strip() if m else None


def write_detuned(out: Path, text: str) -> None:
    """Write a detuned list. The only way this script writes one.

    Raises ``ValueError`` when the file name has no ``-detune`` marker (a
    deliberately weakened deck is not written under a name that reads as a
    real deck or a version of one) and ``FileExistsError`` when the file
    exists: nothing is ever replaced, a `` v2 `` least of all.
    """
    out = Path(out)
    if DETUNE_MARKER not in out.name:
        raise ValueError(
            f"{out.name} has no {DETUNE_MARKER} in its name. A detuned list is a "
            f"deliberately weakened deck and is not written under a name that "
            f"reads as a real deck or a version of one.")
    # "x": fails if the file exists, with no window between check and write.
    with open(out, "x", encoding="utf-8", newline="") as fh:
        fh.write(text)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("deck")
    ap.add_argument("--out", required=True,
                    help=f"output file; its name must contain {DETUNE_MARKER}")
    ap.add_argument("-n", type=int, default=12,
                    help=f"cards to remove (default 12, at most {MAX_REMOVED} "
                         f"without --allow-large)")
    ap.add_argument("--seed", type=int, default=None,
                    help="seed of the removal choice (default: a fresh one, "
                         "printed and written to the list)")
    ap.add_argument("--allow-large", action="store_true",
                    help=f"allow -n above {MAX_REMOVED}")
    args = ap.parse_args(argv)

    out = Path(args.out)
    import random
    seed = args.seed if args.seed is not None else random.SystemRandom().randrange(2 ** 31)
    try:
        text = Path(args.deck).read_text(encoding="utf-8")
        detuned, removed, n_added = detune(text, n=args.n, seed=seed,
                                           allow_large=args.allow_large)
        write_detuned(out, detuned)
    except FileExistsError:
        print(f"ERROR: {out.name} already exists; nothing written.", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"ERROR: {exc} Nothing written.", file=sys.stderr)
        return 2
    print(f"detuned {Path(args.deck).name}")
    print(f"  seed {seed} (same deck, same -n and --seed {seed} give this list again)")
    print(f"  removed {len(removed)} cards, added {n_added} basics")
    print(f"  removed: {', '.join(removed)}")
    print(f"  wrote: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
