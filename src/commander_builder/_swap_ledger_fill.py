"""Fill the computed cells of the swap ledger from the existing clients.

2026-12-19 (handoff task 2). ``swap_ledger`` owns the format and the
rules about who may write which cell; this module gathers the evidence:

  exp_/reg_ synergy + lift  EDHREC commander page, regular and expensive
                            (``edhrec_client.fetch_commander_page``)
  in_owned                  the collection (a ManaBox CSV or the
                            registered list), exact name through
                            ``collection.match_key``
  in_price                  Scryfall snapshot via ``price_status``; an
                            unpriced card stays BLANK, never 0
  bracket_gc_ok             ``bracket_rules`` over the deck's Game Changers
  combo_check               ``combo_detection`` over the full deck
  judgement columns         the advisor's checklist, into blank cells only
  sim_*                     the knowledge-log iteration, or a
                            ``commander-compare`` report, that contains
                            the swap

Every write goes through ``swap_ledger.set_cell``, so the hand-kept
columns cannot be reached from here and nothing is ever blanked.

WHY SIM NUMBERS CARRY A SOURCE. A sim compares two DECKS. When an
iteration (or a compare report) covers several swaps, each of its rows
gets the same four numbers, and ``sim_source`` says "batch of N — not
per-swap" so nobody reads a shared result as five separate measurements.
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Iterable, Optional

from .advisor_checklist import SwapChecklist, from_dict as checklist_from_dict
from .collection import match_key
from .swap_ledger import LedgerError, Row, SIM_COLUMNS, new_row, set_cell

CardLookup = Callable[[str], Optional[dict]]

_BRACKET_TAG_RE = re.compile(r"\[B(\d)\]")
#: Written when the only combo data on this machine is the short
#: built-in list: "none found" over 20 combos is not the Commander
#: Spellbook check the owner's rule asks for, and the cell says so.
BUILTIN_COMBO_NOTE = " (built-in list only; run commander-combos --refresh)"


@dataclass
class FillContext:
    regular: Optional[object] = None          # edhrec_client.CommanderPage
    expensive: Optional[object] = None
    #: ``match_key`` of every owned name; None = no collection given.
    owned_keys: Optional[frozenset] = None
    card_lookup: Optional[CardLookup] = None
    deck_text: Optional[str] = None
    bracket: Optional[int] = None
    combos: Optional[list] = None             # None = combo_detection's own
    #: None = the live Game Changers list; the CLI's --no-fetch passes
    #: the cached/bundled one so the run stays off the network.
    game_changers: Optional[frozenset] = None
    checklists: list[SwapChecklist] = field(default_factory=list)
    overwrite: bool = False
    #: Things the operator should know (a page that could not be
    #: fetched, a deck with no bracket). Printed by the CLI.
    notes: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Formatting
# --------------------------------------------------------------------------- #

def _fmt2(value: float) -> str:
    """Two decimals, and never a negative zero."""
    text = f"{value:.2f}"
    return "0.00" if text == "-0.00" else text


def _fmt_rate(value: Optional[float]) -> str:
    return "" if value is None else f"{value:.3f}"


def page_index(page) -> dict[str, object]:
    """``match_key(name) -> CardEntry`` over every list of a commander
    page (first occurrence wins; a card repeats across lists with the
    same figures)."""
    if page is None:
        return {}
    out: dict[str, object] = {}
    lists = [page.top_cards, page.high_synergy_cards, page.new_cards]
    lists += list((page.category_lists or {}).values())
    for entries in lists:
        for entry in entries or []:
            out.setdefault(match_key(entry.name), entry)
    return out


# --------------------------------------------------------------------------- #
# Per-row fills
# --------------------------------------------------------------------------- #

def _fill_edhrec(row: Row, ctx: FillContext, reg: dict, exp: dict) -> int:
    changed = 0
    for prefix, index in (("exp", exp), ("reg", reg)):
        for side in ("in", "out"):
            entry = index.get(match_key(row[f"card_{side}"]))
            if entry is None:
                continue  # not on the page: blank, as in the owner's file
            # ``synergy_pct`` is a percentage; the ledger keeps EDHREC's
            # own 0-1 figure, the way the owner wrote it down.
            changed += set_cell(row, f"{prefix}_synergy_{side}",
                                _fmt2(entry.synergy_pct / 100.0),
                                overwrite=ctx.overwrite)
            changed += set_cell(row, f"{prefix}_lift_{side}",
                                _fmt2(entry.lift), overwrite=ctx.overwrite)
    return changed


def _fill_owned_and_price(row: Row, ctx: FillContext) -> int:
    from .price_status import price_status
    from .staples import is_basic_land
    changed = 0
    card = row["card_in"]
    if ctx.owned_keys is not None:
        if is_basic_land(card):
            owned = "many"
        else:
            owned = "1" if match_key(card) in ctx.owned_keys else "0"
        changed += set_cell(row, "in_owned", owned, overwrite=ctx.overwrite)
    if ctx.card_lookup is not None:
        usd, _reason = price_status(ctx.card_lookup(card))
        if usd is not None:  # unpriced stays blank, never 0
            changed += set_cell(row, "in_price", _fmt2(usd),
                                overwrite=ctx.overwrite)
    return changed


def post_swap_names(deck_text: str, rows: Iterable[Row]) -> list[str]:
    """Commander + main names of ``deck_text`` with the rows' swaps
    applied where the deck has not had them yet — so the bracket and
    combo cells describe the deck AFTER the batch whether the file given
    is the old version or the new one.

    A row is applied as a SWAP or not at all (2026-12-31, review F14):
    only when its ``card_out`` is in the list and its ``card_in`` is not
    (a basic land may come in beside its own copies). The two halves used
    to be applied separately, so two rounds that both cut the same card
    turned ``{B, D}`` into ``{D, A, C}``: a deck one card larger that
    never existed, whose bracket and combo cells were then written to
    every row. The rows' sim verdicts are not consulted: the owner's
    hand-kept cells describe the deck the batch PROPOSES, whatever the
    sim later said of it."""
    from .deck_library_analyzer import iter_deck_cards
    from .staples import is_basic_land
    names = [name for _qty, name in iter_deck_cards(deck_text)]
    for row in rows:
        keys = [match_key(n) for n in names]
        out_key, in_key = match_key(row["card_out"]), match_key(row["card_in"])
        if out_key in keys and (in_key not in keys
                                or is_basic_land(row["card_in"])):
            names[keys.index(out_key)] = row["card_in"]
    return names


def deck_cells(names: list[str], bracket: int, combos: Optional[list],
               game_changers: Optional[Iterable[str]] = None) -> dict[str, str]:
    """``bracket_gc_ok`` and ``combo_check`` for one full deck."""
    from . import _proposer_filters as pf
    from . import bracket_rules, combo_detection
    if game_changers is None:
        game_changers = pf._load_game_changers()
    # ``match_key`` on both sides and the list's own spelling handed on
    # (review F04): a "Front // Back" or typographic-apostrophe spelling
    # in the deck is still a Game Changer, and ``bracket_rules`` folds
    # case only.
    gc_names = {match_key(g): g for g in game_changers}
    gcs = [gc_names[match_key(n)] for n in names if match_key(n) in gc_names]
    violations = bracket_rules.game_changer_violations(bracket, gcs)
    plural = "GC" if len(gcs) == 1 else "GCs"
    if violations:
        gc_cell = "No: " + "; ".join(violations)
    else:
        gc_cell = f"Yes ({len(gcs)} {plural})"

    deck = "[Main]\n" + "\n".join(f"1 {n}" for n in names) + "\n"
    found = [
        c for c in combo_detection.detect_combos_in_deck(deck, combos)
        if combo_detection.is_two_card_combo(c)
        and combo_detection.combo_bracket_floor(c) > bracket
    ]
    if found:
        combo_cell = "FOUND: " + "; ".join(
            " + ".join(c.get("cards") or []) for c in found)
    else:
        combo_cell = "None found"
        if combos is None and combo_detection.combo_source() == "fallback":
            combo_cell += BUILTIN_COMBO_NOTE
    return {"bracket_gc_ok": gc_cell, "combo_check": combo_cell}


def fill_rows(rows: list[Row], ctx: FillContext) -> int:
    """Fill every computed and checklist cell the context has evidence
    for. Returns the number of cells changed."""
    reg, exp = page_index(ctx.regular), page_index(ctx.expensive)
    by_pair = {(match_key(c.card_in), match_key(c.card_out)): c
               for c in ctx.checklists}
    deck = None
    if ctx.deck_text and ctx.bracket is not None and rows:
        deck = deck_cells(post_swap_names(ctx.deck_text, rows),
                          ctx.bracket, ctx.combos, ctx.game_changers)
    changed = 0
    for row in rows:
        changed += _fill_edhrec(row, ctx, reg, exp)
        changed += _fill_owned_and_price(row, ctx)
        if deck:
            for column, value in deck.items():
                changed += set_cell(row, column, value, overwrite=ctx.overwrite)
        chk = by_pair.get((match_key(row["card_in"]), match_key(row["card_out"])))
        if chk is not None:
            # Judgement cells: blank-only, whatever ``overwrite`` says.
            for column, value in chk.ledger_columns().items():
                changed += set_cell(row, column, value)
    return changed


# --------------------------------------------------------------------------- #
# Sim columns
# --------------------------------------------------------------------------- #

def _pairs(added: Iterable[str], removed: Iterable[str]) -> list[tuple[str, str]]:
    return [(match_key(a), match_key(r)) for a, r in zip(added, removed)]


def _batch_note(n: int) -> str:
    return "single swap" if n == 1 else f"batch of {n} - not per-swap"


def _covers(row: Row, added_keys: set[str], removed_keys: set[str]) -> bool:
    return (match_key(row["card_in"]) in added_keys
            and match_key(row["card_out"]) in removed_keys)


def _not_tested_view(row: Row, cells: dict[str, str], source: str,
                     block: object, maths_verdict: str) -> tuple[dict[str, str], str]:
    """Cells and source for ONE row, given the run's ``added_card_use``
    block (``sim_card_use``; None for a run that did not track it).

    2026-12-26. When the row's own ``card_in`` was never played in the
    sims (drawn and never cast, never drawn, or never cast with draws not
    logged), the sim says nothing about that card: a 'reverted' /
    'neutral' verdict is written as ``not_tested`` and the source says
    why. A 'kept' verdict stays, with the note. Win rates and margin are
    the run's numbers, unchanged. A run with no block writes the row
    exactly as before."""
    from .sim_card_use import VERDICT_NOT_TESTED, card_state, reported_verdict

    entry = card_state(block if isinstance(block, dict) else None, row["card_in"])
    if not entry or entry.get("tested", True):
        return cells, source
    out = dict(cells)
    shown = reported_verdict(maths_verdict, {"not_tested": True})
    if shown == VERDICT_NOT_TESTED:
        out["sim_verdict"] = VERDICT_NOT_TESTED
    return out, f"{source}; not tested: {entry.get('text')}"


def _write_sim(row: Row, cells: dict[str, str], source: str, overwrite: bool) -> int:
    # All four cells move together with their source: a row must never
    # show one run's win rates beside another run's verdict.
    if not overwrite and any(row.get(c, "") for c in SIM_COLUMNS):
        return 0
    changed = 0
    for column in SIM_COLUMNS:
        if row.get(column, "") != cells.get(column, ""):
            row[column] = cells.get(column, "")
            changed += 1
    if row.get("sim_source", "") != source:
        row["sim_source"] = source
        changed += 1
    return changed


def fill_sim_from_iterations(rows: list[Row], iterations: Iterable,
                             *, overwrite: bool = False) -> int:
    """Sim cells from the knowledge-log iteration whose
    ``audit_manifest.added`` / ``removed`` contain the row's swap. The
    LATEST measured iteration wins. Margin and rates follow the log's
    convention: NULL (zero decisive games) is a blank cell."""
    measured = []
    for it in iterations:
        manifest = it.audit_manifest or {}
        added = [str(x) for x in manifest.get("added") or []]
        removed = [str(x) for x in manifest.get("removed") or []]
        if not added or not removed or it.verdict == "pending":
            continue
        measured.append((it, {match_key(a) for a in added},
                         {match_key(r) for r in removed},
                         min(len(added), len(removed))))
    changed = 0
    for row in rows:
        for it, added_keys, removed_keys, n in reversed(measured):
            if not _covers(row, added_keys, removed_keys):
                continue
            cells = {
                "sim_winrate_old": _fmt_rate(it.win_rate_old),
                "sim_winrate_new": _fmt_rate(it.win_rate_new),
                "sim_margin": "" if it.margin is None else str(it.margin),
                "sim_verdict": it.verdict,
            }
            source = f"knowledge_log iteration {it.id}; {_batch_note(n)}"
            block = (it.sim_report or {}).get("added_card_use") \
                if isinstance(it.sim_report, dict) else None
            # The log stores 'inconclusive' for a relabelled verdict and
            # keeps what the maths said in the block.
            maths = (block or {}).get("verdict_before") or it.verdict
            cells, source = _not_tested_view(row, cells, source, block, maths)
            changed += _write_sim(row, cells, source, overwrite)
            break
    return changed


_QTY_PREFIX = re.compile(r"^\s*\d+x?\s+")


def _strip_qty(entry: str) -> str:
    """``"8 Plains"`` -> ``"Plains"`` (a deck-diff entry carries a count)."""
    return _QTY_PREFIX.sub("", entry, count=1)


def fill_sim_from_report(rows: list[Row], report: dict, *,
                         source_name: str = "compare report") -> int:
    """Sim cells from a ``commander-compare`` report (the JSON CI runs
    produce). Applies to the rows whose swap is in the report's
    ``card_diff``; an explicitly supplied report always replaces older
    sim cells. Rates and margin use the knowledge log's functions, so a
    run with zero decisive games writes blanks, not zeros."""
    from ._proposer_sim import _verdict_from_ab
    from .knowledge_log import decisive_margin, decisive_win_rate
    try:
        diff = report.get("card_diff") or {}
        added = [str(x) for x in diff.get("added") or []]
        removed = [str(x) for x in diff.get("removed") or []]
        wins_old = int((report.get("old_stats") or {}).get("wins") or 0)
        wins_new = int((report.get("new_stats") or {}).get("wins") or 0)
    except (AttributeError, TypeError, ValueError) as exc:
        raise LedgerError(
            f"{source_name}: not a commander-compare report ({exc})") from exc
    if not added or not removed:
        raise LedgerError(
            f"{source_name}: the report has no card_diff, so its result "
            "cannot be tied to any swap")
    decisive = wins_old + wins_new
    margin = decisive_margin(wins_old, wins_new)
    cells = {
        "sim_winrate_old": _fmt_rate(decisive_win_rate(wins_old, decisive)),
        "sim_winrate_new": _fmt_rate(decisive_win_rate(wins_new, decisive)),
        "sim_margin": "" if margin is None else str(margin),
        "sim_verdict": _verdict_from_ab(
            SimpleNamespace(status="done", wins_a=wins_old, wins_b=wins_new)),
    }
    n = min(len(added), len(removed))
    source = f"{source_name}; {_batch_note(n)}"
    # WHY (2026-12-19, found filling the owner's ledger from the first real
    # CI report): ``compare_versions.diff_decks`` writes each entry WITH its
    # quantity ("1 Ocelot Pride", "8 Plains"), so keying the raw strings
    # matched no ledger row and the command reported "matches no ledger
    # row" for a report that plainly covered all five swaps. The unit test
    # had built its report from bare names.
    added_keys = {match_key(_strip_qty(a)) for a in added}
    removed_keys = {match_key(_strip_qty(r)) for r in removed}
    block = report.get("added_card_use")
    changed = 0
    for row in rows:
        if not _covers(row, added_keys, removed_keys):
            continue
        row_cells, row_source = _not_tested_view(
            row, cells, source, block, cells["sim_verdict"])
        changed += _write_sim(row, row_cells, row_source, True)
    return changed


# --------------------------------------------------------------------------- #
# Rows and context from the knowledge log / the command line
# --------------------------------------------------------------------------- #

def iterations_for(deck_id: str) -> list:
    """The deck's iterations, oldest first; ``[]`` when the id is only a
    ledger label (no log rows) or the log cannot be read."""
    from . import knowledge_log
    try:
        its = knowledge_log.iterations_for_deck(deck_id)
    except Exception as exc:  # noqa: BLE001 - a missing log is not an error here
        print(f"note: knowledge log not read ({exc})", file=sys.stderr, flush=True)
        return []
    return sorted(its, key=lambda it: (it.created_at or "", it.id or 0))


def add_rows_from_iterations(rows: list[Row], iterations: Iterable,
                             label: str) -> int:
    """Append a row for every logged swap the ledger does not have yet
    (matched on deck + card_in + card_out, whatever its batch — a swap
    the owner already logged by hand is not duplicated). ``batch`` is
    the iteration's ordinal among the deck's swap-carrying iterations.
    New rows start in probation, per the owner's ``probation`` rule."""
    have = {(r["deck"].casefold(), match_key(r["card_in"]), match_key(r["card_out"]))
            for r in rows}
    added_rows = 0
    batch = 0
    for it in iterations:
        manifest = it.audit_manifest or {}
        added = [str(x) for x in manifest.get("added") or []]
        removed = [str(x) for x in manifest.get("removed") or []]
        if not added or not removed:
            continue
        batch += 1
        for card_in, card_out in zip(added, removed):
            key = (label.casefold(), match_key(card_in), match_key(card_out))
            if key in have:
                continue
            have.add(key)
            rows.append(new_row(
                deck=label, batch=str(batch), card_in=card_in,
                card_out=card_out, verdict="ADD",
                probation_status="in probation", games_played_since="0",
            ))
            added_rows += 1
    return added_rows


def checklists_from_manifests(iterations: Iterable) -> list[SwapChecklist]:
    out = []
    for it in iterations:
        for entry in (it.audit_manifest or {}).get("checklists") or []:
            chk = checklist_from_dict(entry)
            if chk is not None:
                out.append(chk)
    return out


def checklists_from_advice(path: Path) -> list[SwapChecklist]:
    """Checklists riding on an advisor report's recommendations
    (``evidence.checklist``), or a bare ``swaps`` list."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise LedgerError(f"--advice: cannot read {path} ({exc})") from exc
    from .advisor_checklist import parse_checklists
    out = parse_checklists(doc)
    for rec in (doc.get("recommendations") or []) if isinstance(doc, dict) else []:
        evidence = rec.get("evidence") if isinstance(rec, dict) else None
        chk = checklist_from_dict((evidence or {}).get("checklist"))
        if chk is not None:
            out.append(chk)
    return out


def owned_keys_from(path: Optional[str]) -> Optional[frozenset]:
    """Owned names as ``match_key``s: from a ManaBox CSV / plain list at
    ``path``, else the registered collection, else None (cell left blank)."""
    from . import collection
    if path:
        try:
            text = Path(path).read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise LedgerError(f"--collection: cannot read {path} ({exc})") from exc
        names = collection.parse_collection_text(text)
    else:
        target = collection.collection_path()
        if not target.exists():
            return None
        try:
            names = collection.parse_collection_lines(
                target.read_text(encoding="utf-8-sig"))
        except OSError:
            return None
    return frozenset(match_key(n) for n in names)


def _commander_of(deck_text: str) -> Optional[str]:
    from .dck_utils import section_card_names
    names = section_card_names(deck_text, "Commander")
    return names[0] if names else None


def build_context(rows: list[Row], *, iterations: list, dck_path: Optional[str],
                  commander: Optional[str], bracket: Optional[int],
                  collection_path: Optional[str], advice_path: Optional[str],
                  fetch: bool, overwrite: bool) -> FillContext:
    """Gather the evidence the command line points at. Anything that
    cannot be had (no deck, no network, no collection) leaves its cells
    blank and adds a note; it never fails the run."""
    from . import edhrec_client, scryfall_client
    ctx = FillContext(overwrite=overwrite)
    if not fetch:
        from .game_changers import offline_game_changers
        ctx.game_changers = offline_game_changers()
    ctx.owned_keys = owned_keys_from(collection_path)
    ctx.checklists = checklists_from_manifests(iterations)
    if advice_path:
        ctx.checklists += checklists_from_advice(Path(advice_path))

    if dck_path:
        path = Path(dck_path)
        if not path.exists():
            raise LedgerError(f"--dck: no such file: {path}")
        ctx.deck_text = path.read_text(encoding="utf-8-sig")
        tag = _BRACKET_TAG_RE.search(path.name)
        ctx.bracket = bracket or (int(tag.group(1)) if tag else None)
    elif iterations:
        latest = next((it for it in reversed(iterations) if it.deck_snapshot), None)
        ctx.deck_text = latest.deck_snapshot if latest else None
        ctx.bracket = bracket or iterations[-1].bracket
    else:
        ctx.bracket = bracket
    if ctx.deck_text is None:
        ctx.notes.append("no deck given (--dck) and none in the knowledge log: "
                         "bracket_gc_ok and combo_check left as they are")
    elif ctx.bracket is None:
        ctx.notes.append("no bracket (--bracket, or a [B<n>] tag in the deck "
                         "file name): bracket_gc_ok and combo_check left as they are")

    ctx.card_lookup = (
        (lambda name: _lookup(scryfall_client, name, cache_only=not fetch)))
    commander = commander or (_commander_of(ctx.deck_text) if ctx.deck_text else None)
    if not rows:
        return ctx
    if not commander:
        ctx.notes.append("no commander (--commander or a deck): EDHREC "
                         "synergy and lift left as they are")
        return ctx
    for attr, budget in (("regular", None), ("expensive", "expensive")):
        page = None
        try:
            if fetch:
                page = edhrec_client.fetch_commander_page(commander, budget=budget)
            elif _edhrec_cached(edhrec_client, commander, budget):
                # --no-fetch: whatever is cached, however old.
                page = edhrec_client.fetch_commander_page(
                    commander, budget=budget, ttl_hours=10 * 365 * 24)
        except Exception as exc:  # noqa: BLE001 - evidence, not a requirement
            ctx.notes.append(f"EDHREC {attr} page not read ({exc})")
        if page is None:
            ctx.notes.append(f"EDHREC {attr} page for {commander} unavailable: "
                             f"its synergy and lift cells left as they are")
        setattr(ctx, attr, page)
    return ctx


def _edhrec_cached(edhrec_client, commander: str, budget: Optional[str]) -> bool:
    slug = edhrec_client.commander_slug(commander)
    return edhrec_client._cache_path(
        f"{slug}__{budget}" if budget else slug).exists()


def _lookup(scryfall_client, name: str, *, cache_only: bool) -> Optional[dict]:
    try:
        return scryfall_client.lookup_card(name, cache_only=cache_only)
    except Exception:  # noqa: BLE001 - one unpriced card must not stop the ledger
        return None
