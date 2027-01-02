"""Roll back a deck to a state the knowledge log recorded.

WHAT A ROW HOLDS. Every writer of an iteration row stores the PROPOSED
deck as ``deck_snapshot``: the list as it stood AFTER that row's change,
whether the change was later kept, rejected or never tested. Since
2026-12-31 the row's manifest also holds ``src_deck_snapshot`` (the list
BEFORE the change), ``src_deck`` and ``deck_file`` (the two file names).
Older rows have only the proposed deck. (This docstring used to say the
snapshot "is exactly the v1 .dck text"; no writer ever stored that, and
``--to-deck ... --version 1`` wrote a rejected candidate over the live
deck. Review round 5, F05 / F06.)

WHAT CAN BE RESTORED.

  the deck AFTER iteration N    ``--to-iteration N``, or
                                ``--to-deck ID --version K`` (K >= 1, the
                                K-th recorded iteration). Only when that
                                iteration's verdict is 'kept': a rejected
                                or untested candidate is never written
                                over a deck.
  the deck BEFORE iteration N   ``--undo-iteration N`` (what to run when
                                the loop says "Recommended action:
                                REVERT"), or ``--to-deck ID --version 0``
                                (the original baseline: the list before
                                the first recorded iteration). Needs
                                ``src_deck_snapshot``; a row written
                                before 2026-12-31 has none and the
                                command says so and stops.

WHERE IT IS WRITTEN. Into an existing ``.dck`` file only, found from the
row (``_resolve_target``); a name that cannot be matched to a file is an
error, never a new file. ``[metadata] Name=`` is restamped to the
destination stem (see ``dck_meta``). The file being replaced is copied
aside first, and the write is atomic.

The restored list still has to be pasted into Moxfield (manual push); a
clipboard-ready blob is produced through ``moxfield_push``.

CLI:

    commander-revert --undo-iteration 7
    commander-revert --to-iteration 6
    commander-revert --to-deck <deck id> --version 0
"""

from __future__ import annotations

import argparse
import shutil
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from .atomic_io import atomic_write_text
from .dck_meta import read_name, rewrite_name
from .forge_runner import VENDOR_FORGE
# ``db_path=None`` defaults below defer to knowledge_log's call-time
# resolver — a ``= DEFAULT_DB_PATH`` def-time default would freeze the
# production path and bypass the test suite's isolation patch.
from .knowledge_log import (
    Iteration,
    get_iteration,
    iterations_for_deck,
    record_iteration,
)
from .moxfield_import import _existing_moxfield_ids, _moxfield_id_from_text
from .moxfield_push import dck_to_textarea, prepare_push

DECK_DIR = VENDOR_FORGE / "userdata" / "decks" / "commander"


@dataclass
class RevertResult:
    iteration_id: int                # The iteration we reverted TO
    restored_path: Path              # On-disk .dck overwritten with the snapshot
    push_blob: str                   # Moxfield-textarea blob for manual push
    revert_iteration_id: Optional[int] = None  # New row recording this revert
    # Copy of the pre-revert on-disk file, or None when no backup was needed
    # (file absent, or already identical to the restored snapshot).
    backup_path: Optional[Path] = None
    error: Optional[str] = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["restored_path"] = str(self.restored_path)
        d["backup_path"] = str(self.backup_path) if self.backup_path else None
        d.pop("push_blob")  # Not interesting in the structured output.
        return d


def _backup_destination(out_path: Path) -> Path:
    """Pick a free sibling path for the pre-revert backup.

    Shape: ``<stem>.pre-revert-<YYYYMMDD_HHMMSS>.dck.bak`` (timestamp format
    matches routes_sim's staged-file convention). The ``.bak`` FINAL suffix is
    load-bearing: every deck-listing consumer (status._count_decks,
    moxfield_import._existing_moxfield_ids, the web app's deck routes) globs
    ``*.dck``, so a backup ending in ``.bak`` can never pollute deck listings
    or get picked up as a playable deck — even though the name still carries
    ``.dck`` internally so a human can tell what it is and rename it back.

    The timestamp granularity is 1 second, so two reverts in the same second
    would collide and the second backup would overwrite the first — exactly
    the data loss this module is trying to prevent. Uniquify with a small
    counter loop (same idea as moxfield_import._uniquify, but local: pulling
    that helper across modules just for this would couple the two for no
    gain)."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = out_path.with_name(f"{out_path.stem}.pre-revert-{ts}.dck.bak")
    n = 2
    while candidate.exists():
        candidate = out_path.with_name(
            f"{out_path.stem}.pre-revert-{ts}-{n}.dck.bak"
        )
        n += 1
    return candidate


def _backup_current_file(out_path: Path, snapshot: str) -> Optional[Path]:
    """Copy the live deck file aside before it gets overwritten.

    The knowledge log only holds states that went through record_iteration.
    If the on-disk file was hand-edited (or re-pulled outside the loop), its
    content exists NOWHERE else — overwriting it in revert_to_iteration would
    destroy it unrecoverably. Hence: unconditional copy-aside first.

    Returns the backup path, or None when nothing needed saving:
      - file doesn't exist (nothing to lose), or
      - current content already equals the snapshot being restored (no
        information would be lost by overwriting).

    The "already equals" check compares via read_text, not raw bytes, because
    the restore below goes through write_text — which maps "\\n" to the
    platform line separator on the way out while read_text's universal-newline
    mode maps it back. Comparing decoded text is therefore exactly the
    "would the restore change anything observable?" question. If the file
    isn't valid UTF-8 at all, we can't answer that question — treat it as
    different and back it up (erring toward keeping data)."""
    if not out_path.exists():
        return None
    try:
        if out_path.read_text(encoding="utf-8") == snapshot:
            return None
    except (UnicodeDecodeError, OSError):
        pass  # Unreadable-as-text ≠ safe to discard: fall through and back up.
    backup = _backup_destination(out_path)
    # copy2 preserves the original bytes AND mtime — the mtime is a forensic
    # clue about when the lost-to-the-log edit was actually made.
    shutil.copy2(out_path, backup)
    return backup


#: Manifest keys the iteration writers add for this module (additive).
SRC_SNAPSHOT_KEY = "src_deck_snapshot"
SRC_FILE_KEY = "src_deck"
DECK_FILE_KEY = "deck_file"
#: The only verdict whose proposed deck may be written over a deck file.
KEPT = "kept"


def _bare_file_name(value) -> Optional[str]:
    """``value`` as a plain file name, or None when it is empty or names
    a path (a separator, a drive, ``..``): a row's text never chooses a
    directory."""
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or name in (".", ".."):
        return None
    if any(ch in name for ch in ("/", "\\", ":")):
        return None
    return name


def _resolve_target(deck_dir: Path, text: str, deck_name: Optional[str],
                    recorded_file: Optional[str]) -> Path:
    """The existing ``.dck`` file ``text`` belongs in.

    Tried in order, and the first that names a real file wins:

      1. ``recorded_file``: the file name the row's writer stored
         (``deck_file`` / ``src_deck``);
      2. the text's own ``Name=`` + ``.dck``: every deck writer stamps
         ``Name=`` with the stem of the file it writes, so this is the
         file the text was read from;
      3. ``deck_name`` when it already ends in ``.dck`` (the iterate
         loop and the tests store a file name there). A recorded file
         name is used even when the file is gone, as it always was;
      4. ``deck_name`` + ``.dck`` (auto-curate and the bandit store the
         stem). ``+ ".dck"``, never ``with_suffix``: a name with a dot
         in it ("Dr. Strange") must not lose its tail.

    Nothing else is guessed. Before 2026-12-31 the target was
    ``deck_dir / deck_name`` as stored, so a stem-only row wrote an
    extensionless file beside the deck and reported success.
    """
    tried: list[str] = []
    stamped = _bare_file_name(read_name(text or "") or "")
    for candidate in (_bare_file_name(recorded_file),
                      f"{stamped}.dck" if stamped else None):
        if candidate and candidate.lower().endswith(".dck"):
            tried.append(candidate)
            if (deck_dir / candidate).is_file():
                return deck_dir / candidate
    name = _bare_file_name(deck_name)
    if name and name.lower().endswith(".dck"):
        return deck_dir / name
    if name:
        tried.append(f"{name}.dck")
        if (deck_dir / f"{name}.dck").is_file():
            return deck_dir / f"{name}.dck"
    raise ValueError(
        f"cannot tell which deck file this iteration belongs to: none of "
        f"{tried or [deck_name]} exists in {deck_dir}. Nothing was written. "
        f"Pass the deck file explicitly (--deck-file).")


def revert_to_iteration(
    iteration_id: int,
    deck_path: Optional[Path] = None,
    db_path: Optional[Path] = None,
    record_revert: bool = True,
    *,
    before: bool = False,
) -> RevertResult:
    """Restore a deck file from the row of ``iteration_id``.

    ``before=False``: the deck as it stood AFTER that iteration (its
    ``deck_snapshot``). Refused unless the iteration's verdict is 'kept':
    the snapshot of a rejected or untested round is a candidate, and a
    candidate is never written over a deck.

    ``before=True``: the deck as it stood BEFORE that iteration (its
    ``src_deck_snapshot``), which is what undoing a rejected change
    means. Refused for a row that has none.

    ``deck_path`` overrides where the text is written (it must end in
    ``.dck``); by default the file is found from the row
    (``_resolve_target``) in ``DECK_DIR``."""
    target = get_iteration(iteration_id, db_path=db_path)
    if target is None:
        raise ValueError(f"iteration {iteration_id} not found")
    manifest = target.audit_manifest if isinstance(target.audit_manifest, dict) else {}
    if before:
        snapshot = manifest.get(SRC_SNAPSHOT_KEY)
        if not isinstance(snapshot, str) or not snapshot.strip():
            raise ValueError(
                f"iteration {iteration_id} holds no copy of the deck as it "
                f"stood before its change (rows written before 2026-12-31 "
                f"stored only the proposed deck) - there is no original to "
                f"restore from this row. Nothing was written.")
        recorded_file = manifest.get(SRC_FILE_KEY)
        state = f"the deck before iteration {iteration_id}"
    else:
        snapshot = target.deck_snapshot
        if not snapshot:
            raise ValueError(
                f"iteration {iteration_id} has no deck_snapshot - cannot reconstruct .dck"
            )
        if target.verdict != KEPT:
            raise ValueError(
                f"iteration {iteration_id} has verdict "
                f"{target.verdict or 'none'!r}: its snapshot is a proposed "
                f"deck that was not kept, and a rejected or untested "
                f"candidate is never written over a deck. To undo that "
                f"iteration (restore the deck as it stood before it) use "
                f"--undo-iteration {iteration_id}. Nothing was written.")
        recorded_file = manifest.get(DECK_FILE_KEY)
        state = f"iteration {iteration_id}"

    if deck_path is not None:
        out_path = Path(deck_path)
    else:
        out_path = _resolve_target(DECK_DIR, snapshot, target.deck_name,
                                   recorded_file)
    if out_path.suffix.lower() != ".dck":
        raise ValueError(
            f"refusing to write {out_path.name}: a deck file ends in .dck. "
            f"Nothing was written.")

    # --- resolve-by-id when bracket drift renamed the deck ------------------
    # The iteration row records the deck_name FROM WHEN the snapshot was taken.
    # But moxfield_import._rename_for_bracket_drift can rename the live file
    # since — e.g. "Foo [B3].dck" -> "Foo [B4].dck" when the deck's Moxfield
    # bracket changed on a later re-pull. Reverting a PRE-drift iteration by
    # that stale name would rewrite the OLD "Foo [B3].dck" filename, leaving
    # TWO same-role UNVERSIONED files that both record the same Moxfield= id —
    # which _existing_moxfield_ids treats as a genuine same-rank ambiguity
    # (two would-be BASE files of one lineage; version-lineage resolution
    # only silences base + ` v<N>` snapshot groups) and WARNs on, while
    # bracket filters double-count until someone cleans up by hand.
    #
    # The stable identity across a rename is the Moxfield= publicId, not the
    # filename. So: if the snapshot carries an id AND a DIFFERENT same-role
    # file currently records that id, that different file IS this deck (post
    # rename) — restore into IT, not the stale name. Parse the id from the
    # snapshot TEXT (the on-disk file at out_path may not exist, or may be the
    # stale copy) via the same reader moxfield_import uses. Scope the lookup to
    # is_user=True: the revert target is always a user deck ([USER]-prefixed),
    # and a same-id opponent-pool copy is a different ROLE we must not touch.
    # The id map is version-lineage aware: when frozen ` v<N>` snapshot
    # copies of this deck also record the id (they do — the version writers
    # preserve metadata by design), the lookup returns the BASE, so a revert
    # restores into the live file and never into a frozen snapshot — even
    # when a drift rename left the base's bracket tag out of step with a
    # stale-named v2 sibling (lineage roots strip both the version token
    # and the bracket tag, so the pair still groups as one deck).
    snapshot_id = _moxfield_id_from_text(snapshot)
    if snapshot_id:
        # out_path.parent is the deck dir for both the CLI (DECK_DIR) and the
        # explicit-path callers (tests point it at their tmp dir).
        live = _existing_moxfield_ids(out_path.parent, is_user=True).get(snapshot_id)
        # Redirect only when a live file OTHER than out_path owns the id. This
        # covers both drift shapes — the recorded name no longer exists, or it
        # exists as a stale sibling of the renamed file — while leaving the
        # common no-drift case byte-for-byte unchanged (there the id resolves
        # to out_path itself, so live == out_path and we don't move). When the
        # snapshot has no id we can't resolve, so we fall through to by-name.
        if live is not None and live != out_path:
            print(
                f"deck was renamed since this iteration; "
                f"restoring into {live.name}"
            )
            out_path = live

    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Restamp Name= to the DESTINATION stem before writing. iteration_loop
    # records deck_snapshot by reading the on-disk v2 FILE, and since every
    # deck writer stamps Name=<its own filename stem> (the dck_meta
    # invariant), a snapshot of "[USER] My Deck v2 [B3].dck" carries
    # Name=[USER] My Deck v2 [B3]. Writing that blob VERBATIM over the base
    # filename would deterministically re-create the exact mismatch dck_meta
    # exists to fix: Forge's Match Result lines report "My Deck v2" while
    # run_match / compare_versions key on _normalize("[USER] My Deck [B3]")
    # — the reverted deck scores 0 wins and every decisive game books as a
    # loss for it.
    #
    # rewrite_name, NOT stamp_name_preserving_display, deliberately: the
    # stale Name= here is a machine stem inherited from a versioned
    # filename, not a pretty name worth keeping. stamp_… would move it into
    # a synthesized DisplayName= ("DisplayName=[USER] My Deck v2 [B3]"),
    # which status would then show forever and _merge_local_metadata would
    # carry across every future re-import as if the user had chosen it.
    # rewrite_name touches only the first Name= line, so a REAL
    # DisplayName= present in the snapshot passes through untouched — same
    # choice as the other splice-existing-.dck writers (snapshot_deck,
    # proposer, meta_test, routes_sim staging).
    restored_text = rewrite_name(snapshot, out_path.stem)
    # A snapshot taken before 2026-12-28 can name a double-faced card
    # "Front // Back", which Forge drops; restore it under the name
    # Forge accepts.
    from .forge_names import forge_deck_text
    restored_text = forge_deck_text(restored_text)
    # Save the current file BEFORE overwriting — see _backup_current_file for
    # why (un-logged on-disk state is otherwise gone forever). Compare
    # against restored_text (what will actually be written), not the raw
    # snapshot, so "already identical → skip backup" answers the real
    # question about the post-restamp bytes.
    backup_path = _backup_current_file(out_path, restored_text)
    try:
        previous_text: Optional[str] = out_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        previous_text = None
    # Atomic (a crash mid-write leaves the old file), written byte for
    # byte: the snapshot's own line ends, not the platform's.
    atomic_write_text(out_path, restored_text)

    blob = dck_to_textarea(out_path)

    revert_id: Optional[int] = None
    if record_revert:
        # Log the revert as its own iteration so the chain stays auditable.
        # parent_id points back at the iteration we reverted FROM, not TO,
        # because that's the most recent state in the history.
        recent = iterations_for_deck(target.deck_id, db_path=db_path)
        latest = recent[-1].id if recent else None
        revert_id = record_iteration(
            Iteration(
                deck_id=target.deck_id,
                deck_name=target.deck_name,
                bracket=target.bracket,
                parent_id=latest,
                audit_version="revert",
                audit_manifest={
                    "added": [],
                    "removed": [],
                    "rationale": f"Reverted to {state}.",
                    "audit_version": "revert",
                    "reverted_to_iteration_id": iteration_id,
                    "reverted_to_state": "before" if before else "after",
                    # So this revert can itself be undone.
                    DECK_FILE_KEY: out_path.name,
                    SRC_FILE_KEY: out_path.name,
                    SRC_SNAPSHOT_KEY: previous_text,
                },
                # Snapshot the RESTAMPED text — the knowledge log's contract
                # (followed by iteration_loop) is "deck_snapshot mirrors the
                # on-disk file for this iteration", and that is now the
                # restamped bytes. A later revert TO this row then restores
                # identical bytes instead of re-deriving them.
                deck_snapshot=restored_text,
                verdict="kept",  # the revert action itself is "kept"
                verdict_notes=f"Reverted to {state}.",
            ),
            db_path=db_path,
        )

    return RevertResult(
        iteration_id=iteration_id,
        restored_path=out_path,
        push_blob=blob,
        revert_iteration_id=revert_id,
        backup_path=backup_path,
    )


def revert_deck_to_version(
    deck_id: str,
    version: int,
    deck_path: Optional[Path] = None,
    db_path: Optional[Path] = None,
    record_revert: bool = True,
) -> RevertResult:
    """Revert a deck by its place in the recorded history.

    ``version`` 0 is the ORIGINAL BASELINE: the list as it stood before
    the first recorded iteration. ``version`` K >= 1 is the deck after
    the K-th recorded iteration, and is refused unless that iteration
    was kept (``revert_to_iteration``).

    Until 2026-12-31 this said "pass 1 for the original baseline", which
    was never true: version 1 was the first PROPOSED deck, kept or not."""
    history = iterations_for_deck(deck_id, db_path=db_path)
    if not history:
        raise ValueError(f"no iteration history for deck_id={deck_id!r}")
    if version < 0 or version > len(history):
        raise ValueError(
            f"version {version} out of range - deck has {len(history)} "
            f"recorded iteration(s); 0 is the original baseline"
        )
    row = history[0] if version == 0 else history[version - 1]
    if row.id is None:
        raise ValueError(f"iteration at index {max(version - 1, 0)} has no id")
    return revert_to_iteration(
        row.id,
        deck_path=deck_path,
        db_path=db_path,
        record_revert=record_revert,
        before=(version == 0),
    )


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="commander-revert",
                                description="Roll back a deck to a logged iteration.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--to-iteration", type=int,
                   help="Restore the deck as it stood AFTER this iteration "
                        "(knowledge_log id). Only for an iteration that was "
                        "kept.")
    g.add_argument("--undo-iteration", type=int,
                   help="Restore the deck as it stood BEFORE this iteration: "
                        "undo a rejected change. Needs a row written on or "
                        "after 2026-12-31.")
    g.add_argument("--to-deck",
                   help="Deck id as the knowledge log stores it: the "
                        "Moxfield / Archidekt id of the deck, or for a deck "
                        "with neither its file name without the version, "
                        "bracket tag and .dck. Use with --version.")
    p.add_argument("--version", type=int, default=None,
                   help="With --to-deck: 0 = the original baseline (the list "
                        "before the first recorded iteration); K >= 1 = the "
                        "deck after the K-th recorded iteration, which must "
                        "have been kept. Required with --to-deck.")
    p.add_argument("--deck-file",
                   help="Write into this .dck file (a name in the deck "
                        "folder, or a path) when the row cannot be matched "
                        "to a file.")
    p.add_argument("--no-clipboard", action="store_true",
                   help="Skip clipboard write of the Moxfield push blob.")
    p.add_argument("--no-record", action="store_true",
                   help="Don't record the revert as a new iteration.")
    args = p.parse_args(argv)

    deck_path: Optional[Path] = None
    if args.deck_file:
        given = Path(args.deck_file)
        deck_path = given if given.parent != Path(".") else DECK_DIR / given.name
    if args.to_deck is not None and args.version is None:
        print("ERROR: --to-deck needs --version: 0 for the original baseline, "
              "K >= 1 for the deck after the K-th recorded iteration.")
        return 2
    try:
        if args.to_iteration is not None or args.undo_iteration is not None:
            undo = args.undo_iteration is not None
            result = revert_to_iteration(
                args.undo_iteration if undo else args.to_iteration,
                deck_path=deck_path,
                record_revert=not args.no_record,
                before=undo,
            )
        else:
            undo = args.version == 0
            result = revert_deck_to_version(
                args.to_deck,
                version=args.version,
                deck_path=deck_path,
                record_revert=not args.no_record,
            )
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}")
        return 1

    print(f"Restored the deck as it stood "
          f"{'before' if undo else 'after'} iteration {result.iteration_id}")
    print(f"  Restored: {result.restored_path}")
    # Always tell the user where their previous state went — the whole point
    # of the backup is recoverability, and a backup nobody knows about is not
    # recoverable in practice.
    if result.backup_path:
        print(f"  Previous file backed up to: {result.backup_path}")
    else:
        print("  No backup needed (previous file was absent or identical to the snapshot)")
    if result.revert_iteration_id:
        print(f"  Revert recorded as iteration #{result.revert_iteration_id}")
    print()
    print("Push to Moxfield by pasting the textarea blob - generating now:")
    prepare_push(result.restored_path, copy_to_clipboard=not args.no_clipboard)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
