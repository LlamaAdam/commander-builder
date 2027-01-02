"""Export the knowledge log as a portable JSON file.

Personal-project scope: this is for **backup and sharing** between machines
or sessions, not for an open-data ecosystem. The shape mirrors the SQLite
schema so re-importing is a straightforward rebuild.

Use cases:
  - Snapshot the log before a risky migration
  - Move the log between dev machines
  - Share a deck's iteration history (filter by deck_id)
  - Archive completed iteration chains so the live DB stays small

Public API:

    from commander_builder.export import export_knowledge_log

    export_knowledge_log(out_path="kl_backup.json")
    export_knowledge_log(out_path="atraxa_only.json", deck_id="abc-XYZ")

CLI:

    commander-export --output kl_backup.json
    commander-export --output atraxa.json --deck-id abc-XYZ
    commander-export --output recent.json --recent 50
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ``_resolve_db_path`` (not a from-import of DEFAULT_DB_PATH) so the default
# database is looked up at call time — a module-level constant copy would
# bypass the test suite's DEFAULT_DB_PATH isolation patch.
from .atomic_io import atomic_write_text
from .knowledge_stamps import STAMP_COLUMNS, carried_stamps
from .knowledge_log import (
    Iteration,
    _resolve_db_path,
    all_iterations,
    canonical_content_hash,
    iterations_for_deck,
    recent_iterations,
    stats_summary,
)


SCHEMA_VERSION = 1


def _iteration_to_export(it: Iteration) -> dict:
    """Round-trippable dict per iteration — same shape as the row."""
    d = asdict(it)
    return d


def export_knowledge_log(
    out_path: Path,
    deck_id: Optional[str] = None,
    recent: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> dict:
    """Write the log (or a filtered slice) to `out_path` as JSON.

    Filter precedence: `deck_id` (single deck's full chain) > `recent`
    (cross-deck most-recent N) > full dump.

    Returns the in-memory export dict so callers can pipe / verify without
    re-reading the file."""
    # Resolved eagerly (rather than passed through as None) because the
    # payload's ``source_db`` field records the concrete path exported from.
    db_path = _resolve_db_path(db_path)
    if deck_id:
        rows = iterations_for_deck(deck_id, db_path=db_path)
        scope = f"deck_id={deck_id}"
    elif recent:
        rows = recent_iterations(limit=recent, db_path=db_path)
        scope = f"recent={recent}"
    else:
        # "All" means ALL. This used to be recent_iterations(limit=10_000),
        # which silently truncated any log past 10k rows while the export
        # still reported success — a backup that quietly loses the oldest
        # history is worse than no backup. git history shows the cap was
        # never protecting anything (it was just a lazy way to spell
        # "everything" via the recent-N query), so it's simply removed.
        # all_iterations() returns id-ASC, so v1 → vN order is preserved
        # on re-import without an extra sort.
        rows = all_iterations(db_path=db_path)
        scope = "all"

    payload = {
        "format": "commander_builder.knowledge_log_export",
        "schema_version": SCHEMA_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "source_db": str(db_path),
        "scope": scope,
        "stats_at_export": stats_summary(db_path=db_path),
        "iterations": [_iteration_to_export(r) for r in rows],
    }

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic: a full disk or a kill part-way through used to leave a
    # truncated file where the previous good backup had been.
    atomic_write_text(out_path, json.dumps(payload, indent=2))
    return payload


# Columns that never participate in content identity:
#   id        — autoincrement, machine-local. Two machines both start at 1,
#               so ids from different DBs collide on UNRELATED rows.
#   parent_id — a reference to one of those machine-local ids; meaningful
#               only within the DB it was written in. It is remapped (not
#               compared) on import.
_LOCAL_ONLY_COLUMNS = frozenset({"id", "parent_id"})


def _identity_key(row: dict) -> tuple:
    """Natural key for "is this the same iteration?" across machines.

    (deck_id, created_at, deck_name): created_at is a microsecond-precision
    ISO timestamp stamped once at record time and carried verbatim through
    export/import, so two independently-created iterations essentially never
    share a key, while the SAME iteration exported at different times (or
    after a later verdict/milestone PATCH) always does. deck_id + deck_name
    guard the astronomically-unlikely timestamp tie and make the key
    self-describing in debug output.
    """
    return (row.get("deck_id"), row.get("created_at"), row.get("deck_name"))


def _moved_key(row: dict) -> tuple:
    """Fallback identity for a row whose ``deck_id`` was rewritten.

    ``migrate_legacy_deck_ids`` replaces a filename-style ``deck_id``
    with the deck's Moxfield id, so a backup taken BEFORE that migration
    no longer matches its own rows by ``_identity_key`` and every
    migrated row used to be inserted a second time (verdicts counted
    twice). The migration touches ``deck_id`` and nothing else, so the
    same iteration still has the same record timestamp, the same deck
    name and the same stored deck list.
    """
    return (row.get("created_at"), row.get("deck_name"),
            row.get("deck_snapshot"))


def _content_hash(row: dict) -> str:
    """Canonical hash of a row's semantic columns (everything except the
    machine-local id/parent_id). Used to distinguish "byte-for-byte the
    same iteration" from "same iteration, but verdict/sim/milestone fields
    have since diverged".

    The canonicalization itself (sort_keys so nested audit_manifest /
    sim_report dicts can't break equality on key order) lives in
    ``knowledge_log.canonical_content_hash`` — promoted there 2026-07-19
    so ``scripts/merge_soak.py``'s fold dedupe shares the identical hash
    instead of copy-pasting it. This wrapper just binds export/import's
    identity choice: everything semantic, minus the machine-local ids."""
    # 2026-12-20: an export taken before the provenance stamps existed
    # has no stamp keys; the same row read locally has them as None.
    # Absent and None are the same fact ("unstamped"), so they must
    # hash alike or every pre-stamp backup re-imports as a "variant".
    row = {**{col: None for col in STAMP_COLUMNS}, **row}
    return canonical_content_hash(row, _LOCAL_ONLY_COLUMNS)


def import_knowledge_log(
    in_path: Path,
    db_path: Optional[Path] = None,
    skip_existing: bool = True,
) -> dict:
    """Re-ingest a previously exported log. Useful for restoring backups or
    merging another machine's iterations.

    Dedupe is by CONTENT IDENTITY, never by autoincrement id. The old
    implementation skipped any imported row whose ``id`` already existed
    locally — but when merging another machine's log both DBs start ids
    at 1, so nearly every imported row collided with an UNRELATED local
    row and was silently dropped while the summary claimed success.

    With ``skip_existing=True`` (default), each imported row is matched
    against local rows by natural key (deck_id, created_at, deck_name):

      * identical content (canonical hash over all semantic columns)
        → skipped, counted in ``skipped_identical``;
      * same natural key but differing mutable fields (verdict,
        sim_report, milestone — the PATCH-endpoint fields) → treated as
        the same iteration exported at a different time; skipped, local
        row wins, counted in ``skipped_existing_variant``. Tradeoff: we
        could merge "newer non-null verdict" into the local row, but
        picking a winner needs a reliable per-field timestamp we don't
        store — silently overwriting local verdicts on import would be
        its own data-loss bug, so we keep the conservative skip;
      * no match on that key, but a local row with the same
        ``created_at``, ``deck_name`` and stored deck list under a
        DIFFERENT ``deck_id`` → the same iteration after
        ``migrate_legacy_deck_ids`` rewrote its id (or before, when the
        export is the newer side); skipped, local row wins, counted in
        ``skipped_deck_id_migrated``;
      * no local match → INSERTED with a FRESH sqlite-assigned id
        (never the source id), counted in ``inserted`` and, when the
        assigned id differs from the source id, in ``id_remapped``.

    ``parent_id`` is remapped through the source-id → local-id map built
    during the import (rows are processed in source-id order, so parents
    resolve before children). A parent that isn't in the export and can't
    be matched locally becomes NULL rather than a dangling/foreign id —
    counted in ``unresolved_parents``.

    Set ``skip_existing=False`` to force-insert every row as new (still
    with fresh ids and remapped parents).

    ALL OR NOTHING: the scan of the local log and every insert share one
    write transaction, so a row that cannot be built part-way through
    the file rolls the whole import back instead of leaving half of it,
    and no other writer can add a row between the scan and the inserts.

    A column this version does not know (an export from a newer version)
    is left out, not an error; the summary names each in
    ``ignored_columns``."""
    from .knowledge_log import (
        _begin_write, _connect_ready, _insert_iteration)

    in_path = Path(in_path)
    # Resolve once so the pre-scan and the per-row inserts hit the SAME DB
    # even if DEFAULT_DB_PATH is monkeypatched mid-call (test isolation).
    db_path = _resolve_db_path(db_path)
    payload = json.loads(in_path.read_text(encoding="utf-8"))
    rows = payload.get("iterations", [])

    # Pre-scan the destination once and index it by natural key. Personal-
    # project scale (thousands of rows, not millions) makes an in-memory
    # index far simpler than per-row SQL lookups, and it also lets rows
    # inserted BY THIS import participate in dedupe (a file containing the
    # same row twice still dedupes to one).
    known_columns = {f.name for f in fields(Iteration)}
    ignored_columns = sorted(
        {k for row in rows for k in row} - known_columns)

    # Process in source-id order so a chain's parent is imported (and its
    # new local id recorded) before any child that references it.
    rows = sorted(rows, key=lambda r: (r.get("id") is None, r.get("id") or 0))

    id_map: dict[int, int] = {}  # source id -> local id (inserted OR matched)
    inserted = 0
    id_remapped = 0
    skipped_identical = 0
    skipped_existing_variant = 0
    skipped_deck_id_migrated = 0
    unresolved_parents = 0

    with _connect_ready(db_path) as conn:
        _begin_write(conn)
        by_key: dict[tuple, list[tuple[int, str]]] = {}
        by_moved: dict[tuple, list[tuple[int, Optional[str]]]] = {}
        cur = conn.execute("SELECT * FROM iterations ORDER BY id ASC")
        for db_row in cur.fetchall():
            it = Iteration.from_row(db_row)
            local = asdict(it)
            by_key.setdefault(_identity_key(local), []).append(
                (it.id, _content_hash(local))
            )
            by_moved.setdefault(_moved_key(local), []).append(
                (it.id, it.deck_id)
            )
        for row in rows:
            source_id = row.get("id")
            key = _identity_key(row)
            row_hash = _content_hash(row)
            matches = by_key.get(key, [])

            if skip_existing and matches:
                exact = next((lid for lid, lhash in matches if lhash == row_hash), None)
                if exact is not None:
                    skipped_identical += 1
                    matched_local_id = exact
                else:
                    # Same iteration identity, but mutable fields drifted
                    # (e.g. local verdict was PATCHed after the export was
                    # taken). Local wins — see docstring for the tradeoff.
                    skipped_existing_variant += 1
                    matched_local_id = matches[0][0]
                # Even skipped rows enter the id map: a child in this export
                # may name this row as its parent, and the local match is the
                # correct target for that edge.
                if source_id is not None:
                    id_map[source_id] = matched_local_id
                continue

            moved = by_moved.get(_moved_key(row), []) if skip_existing else []
            if moved and row.get("created_at"):
                # Same iteration, deck_id rewritten on one side by
                # migrate_legacy_deck_ids (see ``_moved_key``). Local
                # wins; nothing is inserted, updated or deleted.
                skipped_deck_id_migrated += 1
                if source_id is not None:
                    id_map[source_id] = moved[0][0]
                continue

            # Insert path: strip the machine-local columns; sqlite assigns a
            # fresh id. NEVER insert with the source id — on a merge it very
            # likely belongs to an unrelated local row.
            row_copy = {
                k: v for k, v in row.items()
                if k not in _LOCAL_ONLY_COLUMNS and k in known_columns
            }
            source_parent = row.get("parent_id")
            if source_parent is not None:
                if source_parent in id_map:
                    row_copy["parent_id"] = id_map[source_parent]
                else:
                    # Parent isn't in this export and didn't match anything
                    # local. Carrying the foreign id over would point the FK
                    # at whatever unrelated local row happens to own that
                    # number — NULL (chain root) is the honest fallback.
                    row_copy["parent_id"] = None
                    unresolved_parents += 1
            # 2026-12-20: carry the source's stamps verbatim — a row from
            # another machine was not piloted by THIS process's Forge, and an
            # unstamped row must stay unstamped (owner decision BR-D1).
            row_copy.update(carried_stamps(row))
            new_id = _insert_iteration(conn, Iteration(**row_copy))
            inserted += 1
            if source_id is not None:
                id_map[source_id] = new_id
                if new_id != source_id:
                    id_remapped += 1
            # Register the fresh row so a duplicate later in this same file
            # dedupes against it.
            by_key.setdefault(key, []).append((new_id, row_hash))
            by_moved.setdefault(_moved_key(row), []).append(
                (new_id, row.get("deck_id")))

    return {
        "imported_from": str(in_path),
        "rows_in_export": len(rows),
        "inserted": inserted,
        "id_remapped": id_remapped,
        "skipped_identical": skipped_identical,
        "skipped_existing_variant": skipped_existing_variant,
        "skipped_deck_id_migrated": skipped_deck_id_migrated,
        # Legacy aggregate kept so older callers/scripts reading "skipped"
        # keep working; it is the sum of the skip reasons, so
        # ``inserted + skipped == rows_in_export`` still holds.
        "skipped": (skipped_identical + skipped_existing_variant
                    + skipped_deck_id_migrated),
        "unresolved_parents": unresolved_parents,
        "ignored_columns": ignored_columns,
        "schema_version": payload.get("schema_version"),
    }


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="commander-export",
        description="Export / import the knowledge log as JSON.",
    )
    sub = p.add_subparsers(dest="cmd", required=False)

    # Default: export.
    p.add_argument("--output", help="Path to write JSON dump.")
    p.add_argument("--deck-id", help="Export only this deck's iterations.")
    p.add_argument("--recent", type=int,
                   help="Export only the most recent N iterations.")
    p.add_argument("--import-from",
                   help="Import a previously exported file instead of exporting.")
    p.add_argument("--no-skip-existing", action="store_true",
                   help="On import, insert every row as a new iteration even if "
                        "identical content already exists locally.")
    args = p.parse_args(argv)

    if args.import_from:
        result = import_knowledge_log(
            args.import_from,
            skip_existing=not args.no_skip_existing,
        )
        print(json.dumps(result, indent=2))
        return 0

    if not args.output:
        p.error("--output is required for export (or use --import-from).")

    payload = export_knowledge_log(
        Path(args.output),
        deck_id=args.deck_id,
        recent=args.recent,
    )
    print(f"Wrote {args.output}")
    print(f"  iterations: {len(payload['iterations'])}")
    print(f"  scope: {payload['scope']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
