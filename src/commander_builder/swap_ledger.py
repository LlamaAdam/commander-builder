"""The swap ledger: one row per swap, why it was made next to what the sim said.

2026-12-19 (handoff task 2). The knowledge log records every iteration,
but as JSON blobs in SQLite — nothing a deck owner can open, read, sort
or correct. His own working record is a spreadsheet with one row per
swap pair: the judgement (quadrants, role for role, the oracle read
against the commander), the evidence (EDHREC synergy on the regular and
the expensive page, ownership, price, bracket, combos), the sim result,
and two columns he fills in after real games. This module is that
spreadsheet as a file format the tool reads and writes.

SCHEMA. ``BASE_COLUMNS`` are the 33 columns of the owner's
``swap_ledger_miku.csv`` — exactly, and in that order; a file with just
those columns round-trips byte for byte. ``EXTRA_COLUMNS`` are appended
by this tool and are ADDITIONS to his schema:

  exp_lift_in / exp_lift_out   EDHREC lift on the expensive page
  reg_lift_in / reg_lift_out   EDHREC lift on the regular page
        (lift separated cards that synergy did not — Boon Reflection
        and Angelic Accord in his batch 1)
  signal_conflict              computed, never typed: non-empty when the
        verdict is ADD but the card going OUT beats the card coming IN
        on expensive-page synergy, the signal his rules weight first
        (regular-page synergy when the expensive figure is missing).
        The row is not blocked; the contradiction is just no longer
        left for the reader to notice.
  sim_source                   where the four sim columns came from, and
        whether they are per-swap or shared by a whole batch.

WHO OWNS WHICH CELL.
  * ``probation_status`` and ``games_played_since`` are the owner's,
    edited by hand after real games. A refresh NEVER writes them.
  * The judgement columns are filled from the advisor's checklist only
    when blank; a hand-written cell is never replaced.
  * The computed columns are filled when blank; ``overwrite_computed``
    replaces them with fresh values (still never with a blank).
  * ``signal_conflict`` is recomputed on every save.

WHERE IT LIVES. One CSV for all decks, ``swap_ledger.csv`` beside the
knowledge log (``ledger_path()``; override with
``COMMANDER_BUILDER_LEDGER``). A CSV because the owner edits it in a
spreadsheet; beside the knowledge log because it is the same kind of
private, per-machine history, and like the log it is gitignored — it
never belongs in the repo.

Filling the computed cells is ``_swap_ledger_fill``; this module is the
format, the merge rules and the CLI.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
from pathlib import Path
from typing import Iterable, Optional

from .collection import match_key

BASE_COLUMNS: tuple[str, ...] = (
    "deck", "batch", "card_in", "card_out", "role", "verdict", "confidence",
    "in_developing", "in_ahead", "in_parity", "in_behind",
    "out_developing", "out_ahead", "out_parity", "out_behind",
    "role_for_role", "dead_in_hand", "oracle_vs_commander", "known_gaps",
    "bracket_gc_ok", "combo_check", "in_owned", "in_price",
    "exp_synergy_in", "exp_synergy_out", "reg_synergy_in", "reg_synergy_out",
    "sim_winrate_old", "sim_winrate_new", "sim_margin", "sim_verdict",
    "probation_status", "games_played_since",
)
EXTRA_COLUMNS: tuple[str, ...] = (
    "exp_lift_in", "exp_lift_out", "reg_lift_in", "reg_lift_out",
    "signal_conflict", "sim_source",
)
COLUMNS: tuple[str, ...] = BASE_COLUMNS + EXTRA_COLUMNS

KEY_COLUMNS = ("deck", "batch", "card_in", "card_out")
#: Edited by hand after real games. No refresh ever writes these.
HAND_KEPT = ("probation_status", "games_played_since")
#: Judgement cells: filled from the advisor's checklist when blank only.
JUDGEMENT_COLUMNS = (
    "role", "verdict", "confidence",
    "in_developing", "in_ahead", "in_parity", "in_behind",
    "out_developing", "out_ahead", "out_parity", "out_behind",
    "role_for_role", "dead_in_hand", "oracle_vs_commander", "known_gaps",
)
SIM_COLUMNS = ("sim_winrate_old", "sim_winrate_new", "sim_margin", "sim_verdict")

LEDGER_ENV_VAR = "COMMANDER_BUILDER_LEDGER"
LEDGER_FILENAME = "swap_ledger.csv"
XLSX_EXTRA_HINT = (
    'xlsx output needs the optional `ledger` extra: '
    'pip install "commander-builder[ledger]" (CSV output always works)'
)

Row = dict[str, str]


class LedgerError(ValueError):
    """A ledger file or request that cannot be honoured; the message is
    one line a person can act on."""


def ledger_path() -> Path:
    """The stored ledger. Resolved at CALL time from the knowledge log's
    CURRENT default path, so the test suite's isolation of that path
    isolates the ledger too."""
    override = os.environ.get(LEDGER_ENV_VAR)
    if override:
        return Path(override)
    from . import knowledge_log
    return knowledge_log.DEFAULT_DB_PATH.parent / LEDGER_FILENAME


def new_row(**cells: str) -> Row:
    row: Row = {c: "" for c in COLUMNS}
    for key, value in cells.items():
        if key not in row:
            raise LedgerError(f"swap ledger: unknown column `{key}`")
        row[key] = "" if value is None else str(value)
    return row


def row_key(row: Row) -> tuple[str, str, str, str]:
    """deck + batch + card_in + card_out, folded so a re-typed deck
    label or a curly apostrophe still names the same swap."""
    return (
        " ".join(row.get("deck", "").split()).casefold(),
        row.get("batch", "").strip(),
        match_key(row.get("card_in", "")),
        match_key(row.get("card_out", "")),
    )


# --------------------------------------------------------------------------- #
# signal_conflict
# --------------------------------------------------------------------------- #

def _num(cell: str) -> Optional[float]:
    try:
        return float(cell) if str(cell).strip() != "" else None
    except ValueError:
        return None


def signal_conflict(row: Row) -> str:
    """Non-empty when the row's verdict contradicts its own top-weighted
    signal: verdict ADD, yet the card going out has the HIGHER synergy.

    Expensive-page synergy decides (the owner's ``edhrec_synergy`` rule:
    "weight $$$ synergy first"); when either expensive figure is missing
    the regular page is compared instead. A side with no figure on
    either page is no evidence, so no conflict is claimed.
    """
    if not row.get("verdict", "").strip().upper().startswith("ADD"):
        return ""
    for label, col_in, col_out in (
        ("$$$", "exp_synergy_in", "exp_synergy_out"),
        ("regular", "reg_synergy_in", "reg_synergy_out"),
    ):
        s_in, s_out = _num(row.get(col_in, "")), _num(row.get(col_out, ""))
        if s_in is None or s_out is None:
            continue
        if s_out > s_in:
            return (
                f"verdict ADD but {label} synergy favours the card going out "
                f"({row.get('card_out', '')} {s_out:.2f} > "
                f"{row.get('card_in', '')} {s_in:.2f})"
            )
        return ""
    return ""


def recompute(rows: Iterable[Row]) -> None:
    for row in rows:
        row["signal_conflict"] = signal_conflict(row)


# --------------------------------------------------------------------------- #
# Read / write
# --------------------------------------------------------------------------- #

def parse_ledger(text: str, *, source: str = "ledger") -> list[Row]:
    """CSV text -> rows. Accepts the 33-column hand file and the full
    39-column file; a missing known column reads as blank, an unknown
    column is an error (a typo'd header would otherwise drop a whole
    column of hand-written cells without a word)."""
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff")))
    try:
        header = [h.strip() for h in next(reader)]
    except StopIteration:
        return []
    unknown = [h for h in header if h not in COLUMNS]
    if unknown:
        raise LedgerError(
            f"{source}: unknown column(s) {', '.join(unknown)}; "
            f"the ledger's columns are {', '.join(COLUMNS)}"
        )
    missing_keys = [k for k in KEY_COLUMNS if k not in header]
    if missing_keys:
        raise LedgerError(
            f"{source}: missing required column(s) {', '.join(missing_keys)}"
        )
    rows: list[Row] = []
    for line_no, values in enumerate(reader, start=2):
        if not any(v.strip() for v in values):
            continue
        if len(values) > len(header):
            raise LedgerError(
                f"{source}: line {line_no} has {len(values)} cells for "
                f"{len(header)} columns (an unquoted comma in a card name?)"
            )
        row = new_row()
        row.update(dict(zip(header, values)))
        if not row["card_in"].strip() or not row["card_out"].strip():
            raise LedgerError(
                f"{source}: line {line_no} names no swap "
                "(card_in and card_out are both required)"
            )
        rows.append(row)
    return rows


def read_ledger(path: Path) -> list[Row]:
    """Rows of the ledger at ``path``; a missing file is an empty ledger."""
    path = Path(path)
    if not path.exists():
        return []
    try:
        # open(), not Path.read_text(newline=...): that keyword only exists
        # from Python 3.13 and the project supports 3.10+ (CI caught it on
        # 3.10-3.12, 2026-12-19; the sandbox runs 3.13 and passed).
        with open(path, encoding="utf-8", newline="") as fh:
            text = fh.read()
    except OSError as exc:
        raise LedgerError(f"swap ledger: cannot read {path} ({exc})") from exc
    return parse_ledger(text, source=str(path))


def to_csv_text(rows: Iterable[Row], columns: tuple[str, ...] = COLUMNS) -> str:
    """Rows as CSV text. ``\\n`` line ends and minimal quoting — the
    dialect of the owner's file, so his 33 columns come back byte for
    byte (``columns=BASE_COLUMNS``)."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([row.get(c, "") for c in columns])
    return buf.getvalue()


def write_csv(rows: Iterable[Row], path: Path,
              columns: tuple[str, ...] = COLUMNS) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic (2026-12-31, review F16): the ledger is hand-kept data that
    # is rewritten in place, and a kill or a full disk during a plain
    # write_text truncated it. ``atomic_write_text`` writes byte for
    # byte, so the "\n" line ends above are kept.
    from .atomic_io import atomic_write_text
    text = to_csv_text(rows, columns)
    _keep_previous(path, text.encode("utf-8"))
    atomic_write_text(path, text)
    return path


def _keep_previous(path: Path, new_bytes: bytes) -> None:
    """Copy the ledger about to be replaced to ``<name>.bak`` (the one
    previous state; overwritten by the next changed write). Skipped when
    the file is absent or the write would change nothing."""
    import shutil
    try:
        if not path.is_file() or path.read_bytes() == new_bytes:
            return
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    except OSError as exc:
        raise OSError(f"could not keep a backup of {path.name} before "
                      f"rewriting it, so it was left as it is: {exc}") from exc


def write_xlsx(rows: Iterable[Row], path: Path,
               columns: tuple[str, ...] = COLUMNS) -> Path:
    """Rows as a one-sheet workbook. Needs ``openpyxl`` (the ``ledger``
    extra); without it this raises ``LedgerError`` with the one line
    that names the extra. Cells are written as text so ``0.00`` and a
    batch number survive exactly as the CSV has them."""
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise LedgerError(XLSX_EXTRA_HINT) from exc
    book = Workbook()
    sheet = book.active
    sheet.title = "swap ledger"
    sheet.append(list(columns))
    for row in rows:
        sheet.append([row.get(c, "") for c in columns])
    sheet.freeze_panes = "A2"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Saved beside the target and renamed over it, so a failed save
    # leaves the old workbook (review F16).
    import os
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        book.save(str(tmp))
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return path


def write_ledger(rows: list[Row], path: Path,
                 columns: tuple[str, ...] = COLUMNS) -> Path:
    """Write by extension: ``.xlsx`` -> workbook, anything else -> CSV."""
    recompute(rows)
    if Path(path).suffix.lower() == ".xlsx":
        return write_xlsx(rows, path, columns)
    return write_csv(rows, path, columns)


# --------------------------------------------------------------------------- #
# Merge
# --------------------------------------------------------------------------- #

def merge_import(existing: list[Row], imported: Iterable[Row]) -> list[Row]:
    """Merge a hand-filled file into the ledger, by deck + batch +
    card_in + card_out.

    The imported file is the hand-edited one, so a non-blank imported
    cell wins — including the two probation columns, which is how games
    played get recorded. A BLANK imported cell never erases anything.
    Rows the ledger did not have are appended in file order.
    """
    by_key = {row_key(r): r for r in existing}
    out = list(existing)
    for incoming in imported:
        key = row_key(incoming)
        target = by_key.get(key)
        if target is None:
            target = new_row(**{c: incoming.get(c, "") for c in COLUMNS})
            by_key[key] = target
            out.append(target)
            continue
        for col in COLUMNS:
            value = incoming.get(col, "")
            if value != "":
                target[col] = value
    recompute(out)
    return out


def set_cell(row: Row, column: str, value: Optional[str], *,
             overwrite: bool = False) -> bool:
    """The ONE writer a refresh uses. Refuses the hand-kept columns
    outright, never writes a blank over a value, and replaces a filled
    cell only when ``overwrite`` is set and the column is not a
    judgement column. Returns whether the cell changed."""
    if column in HAND_KEPT:
        raise LedgerError(
            f"swap ledger: `{column}` is edited by hand and is never "
            "written by a refresh"
        )
    if value is None or value == "":
        return False
    current = row.get(column, "")
    if current != "" and (not overwrite or column in JUDGEMENT_COLUMNS):
        return False
    if current == value:
        return False
    row[column] = value
    return True


def rows_for_deck(rows: Iterable[Row], *labels: str) -> list[Row]:
    wanted = {" ".join(lbl.split()).casefold() for lbl in labels if lbl}
    return [r for r in rows if row_key(r)[0] in wanted]


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="commander-ledger",
        description=(
            "Swap ledger: one row per swap, the reasons next to the sim "
            "result. Imports a hand-filled CSV, fills the computed columns "
            "(EDHREC synergy/lift on the regular and expensive pages, "
            "ownership, price, bracket, combos, sim numbers) and exports "
            "CSV or XLSX. probation_status and games_played_since are "
            "yours: a refresh never writes them."
        ),
    )
    p.add_argument("--deck", help="Knowledge-log deck id and/or the ledger's "
                   "deck label. Limits the export and picks the iterations "
                   "to read sim numbers from. Omit to work on every deck.")
    p.add_argument("--label", help="The ledger's `deck` label when it differs "
                   "from --deck (e.g. --deck <moxfield id> --label Miku).")
    p.add_argument("--import", dest="import_path", metavar="CSV",
                   help="Merge a hand-filled ledger CSV into the stored "
                   "ledger (by deck + batch + card_in + card_out).")
    p.add_argument("--out", metavar="PATH", help="Export to ledger.csv or "
                   "ledger.xlsx (xlsx needs the `ledger` extra).")
    p.add_argument("--sim-report", metavar="JSON", help="A commander-compare "
                   "report; fills the sim columns of the rows whose swaps it "
                   "contains (one result for the whole batch).")
    p.add_argument("--dck", metavar="PATH", help="The deck file to check "
                   "bracket and combos against, and to read the commander "
                   "from. Default: the deck's latest knowledge-log snapshot.")
    p.add_argument("--commander", help="Commander name for the EDHREC pages "
                   "(default: read from the deck).")
    p.add_argument("--bracket", type=int, help="Bracket for the Game Changer "
                   "and combo checks (default: the [B<n>] tag of --dck, or "
                   "the knowledge-log row).")
    p.add_argument("--collection", metavar="PATH", help="ManaBox CSV or a "
                   "plain collection list for the `in_owned` column "
                   "(default: the registered collection).")
    p.add_argument("--advice", metavar="JSON", help="An advisor report whose "
                   "recommendations carry checklists; fills blank judgement "
                   "cells.")
    p.add_argument("--no-fetch", action="store_true", help="Do not contact "
                   "EDHREC or Scryfall; use only what is cached.")
    p.add_argument("--refresh-computed", action="store_true", help="Replace "
                   "already-filled computed cells with fresh values (hand "
                   "and judgement cells are still never touched).")
    p.add_argument("--base-columns", action="store_true", help="Export only "
                   "the 33 hand-ledger columns.")
    p.add_argument("--ledger", metavar="PATH", help="Stored ledger to use "
                   f"(default: {LEDGER_FILENAME} beside the knowledge log, "
                   f"or ${LEDGER_ENV_VAR}).")
    return p


def run(args: argparse.Namespace) -> int:
    from . import _swap_ledger_fill as fill

    if args.out and Path(args.out).suffix.lower() == ".xlsx":
        # Fail before any work, not after the ledger has been refreshed.
        try:
            import openpyxl  # noqa: F401
        except ImportError as exc:
            raise LedgerError(XLSX_EXTRA_HINT) from exc
    store = Path(args.ledger) if args.ledger else ledger_path()
    rows = read_ledger(store)
    if args.import_path:
        src = Path(args.import_path)
        if not src.exists():
            raise LedgerError(f"--import: no such file: {src}")
        before = len(rows)
        rows = merge_import(rows, read_ledger(src))
        print(f"imported {src.name}: {len(rows) - before} new row(s), "
              f"{len(rows)} in the ledger", flush=True)

    labels = [x for x in (args.label, args.deck) if x]
    iterations = fill.iterations_for(args.deck) if args.deck else []
    if iterations:
        label = args.label or iterations[-1].deck_name or args.deck
        labels.append(label)
        added = fill.add_rows_from_iterations(rows, iterations, label)
        if added:
            print(f"added {added} row(s) from the knowledge log", flush=True)
    scope = rows_for_deck(rows, *labels) if labels else rows

    ctx = fill.build_context(
        scope, iterations=iterations, dck_path=args.dck,
        commander=args.commander, bracket=args.bracket,
        collection_path=args.collection, advice_path=args.advice,
        fetch=not args.no_fetch, overwrite=args.refresh_computed,
    )
    for note in ctx.notes:
        print(f"note: {note}", file=sys.stderr, flush=True)
    changed = fill.fill_rows(scope, ctx)
    changed += fill.fill_sim_from_iterations(
        scope, iterations, overwrite=args.refresh_computed)
    if args.sim_report:
        report_path = Path(args.sim_report)
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LedgerError(f"--sim-report: cannot read {report_path} ({exc})") from exc
        hit = fill.fill_sim_from_report(scope, report, source_name=report_path.name)
        if not hit:
            print("note: the sim report's card diff matches no ledger row; "
                  "no sim cells were written", file=sys.stderr, flush=True)
        changed += hit

    write_ledger(rows, store)
    print(f"ledger: {store} ({len(rows)} row(s), {changed} cell(s) filled)",
          flush=True)
    if args.out:
        columns = BASE_COLUMNS if args.base_columns else COLUMNS
        out = write_ledger(scope, Path(args.out), columns)
        print(f"wrote {out} ({len(scope)} row(s))", flush=True)
    flagged = [r for r in scope if r.get("signal_conflict")]
    for r in flagged:
        print(f"signal conflict: {r['card_in']} for {r['card_out']} - "
              f"{r['signal_conflict']}", flush=True)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return run(args)
    except LedgerError as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        return 2
    except OSError as exc:
        # A ledger open in Excel is locked on Windows: one line, not a
        # traceback. Nothing was changed (the write is atomic).
        print(f"ERROR: could not read or write a ledger file: {exc}",
              file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
