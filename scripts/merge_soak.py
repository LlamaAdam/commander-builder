"""Merge soak JSONL outputs from one or more machines — separate *and* together.

Each machine writes its own ``soak_throughput.jsonl`` (so the sets are
inherently tracked separately, per file). This tool combines them into one
dataset while **preserving provenance**: every row is tagged with a
``source`` label, and the run prints a per-source breakdown plus the
grand total — so you see machine-1 vs machine-2 counts AND the sum.

Label each input explicitly with ``LABEL=PATH`` (recommended), or pass a
bare path (source = the file's stem). Rows are independent samples, so
combining is concatenation; byte-identical lines are de-duplicated
(guards against passing the same file twice).

Usage:
  python scripts/merge_soak.py box1=C:/soak/box1_throughput.jsonl box2=D:/in/box2.jsonl
  python scripts/merge_soak.py *.jsonl --to-knowledge-log
"""
from __future__ import annotations

import argparse
import glob
import json
from collections import defaultdict
from pathlib import Path


def _parse_input(arg: str) -> tuple[str | None, str]:
    """``LABEL=PATH`` -> (LABEL, PATH); bare ``PATH`` -> (None, PATH).

    Splits on the FIRST ``=`` only. Windows drive paths use ``:`` (e.g.
    ``C:/Users/...``), not ``=``, so this never mis-splits a path."""
    if "=" in arg:
        label, _, pat = arg.partition("=")
        if label and pat:
            return label, pat
    return None, arg


def load_tagged(inputs: list[str]) -> list[dict]:
    """Load rows from all inputs, tagging each with a ``source`` label
    (explicit LABEL > file stem). Keeps any embedded ``host`` the soak
    wrote. De-dups byte-identical lines across all inputs."""
    seen: set[str] = set()
    rows: list[dict] = []
    for arg in inputs:
        label, pat = _parse_input(arg)
        matched = glob.glob(pat)
        if not matched:
            print(f"WARNING: no files matched {pat!r}")
        for path in matched:
            src = label or Path(path).stem
            try:
                text = Path(path).read_text(encoding="utf-8")
            except OSError as exc:
                print(f"WARNING: cannot read {path}: {exc}")
                continue
            for line in text.splitlines():
                line = line.strip()
                if not line or line in seen:
                    continue
                seen.add(line)
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                r.setdefault("host", None)   # soak_pool may embed this
                r["source"] = src            # explicit per-file provenance
                rows.append(r)
    return rows


def report(rows: list[dict]) -> dict:
    """Print per-source rows/done/games + the combined TOTAL."""
    agg: dict[str, dict] = defaultdict(lambda: {"rows": 0, "done": 0, "games": 0})
    for r in rows:
        a = agg[r["source"]]
        a["rows"] += 1
        # loop_unattributed = an honest short row (batch cut by an
        # unattributable looping game); its games all completed, so it
        # counts as data alongside 'done' rows.
        if r.get("status") in ("done", "loop_unattributed"):
            a["done"] += 1
            a["games"] += r.get("games") or 0
    print(f"{'source':<28}{'rows':>7}{'done':>7}{'games':>9}")
    print("-" * 51)
    tot = {"rows": 0, "done": 0, "games": 0}
    for src in sorted(agg):
        a = agg[src]
        print(f"{src:<28}{a['rows']:>7}{a['done']:>7}{a['games']:>9}")
        for k in tot:
            tot[k] += a[k]
    print("-" * 51)
    print(f"{'TOTAL':<28}{tot['rows']:>7}{tot['done']:>7}{tot['games']:>9}")
    return tot


# No-result counters an A/B soak row carries since 2026-12-26 (written by
# soak_pool._record from ABResult; see sim_outcomes).
_AB_OUTCOME_KEYS = ("timeouts", "timeout_wins_a", "timeout_wins_b",
                    "clock_draws", "clock_draw_wins_a", "clock_draw_wins_b")


def no_result_report(rows: list[dict]) -> dict:
    """Per-source timeout / Forge-clock-draw totals for the gauntlet rows,
    printed under the row table (2026-12-26).

    Gauntlet rows written since 2026-12-26 carry ``timeouts``,
    ``timeouts_excluded``, ``clock_draws`` and the credited win/loss
    counters; ``report`` above counted only rows and games, so a file full
    of hung games looked the same as a clean one. Rows from before carry
    no counters: they are counted as "not recorded" and left out of the
    rates (unknown is not zero). Summed by
    ``sim_outcomes.sum_gauntlet_outcomes``.

    Also counts the v2 rows whose added cards were never played
    (``added_card_use``, sim_card_use): tracked / not tested / not tracked.

    Returns ``{"by_source": {source: totals}, "total": totals}`` and
    prints nothing when the inputs hold no completed gauntlet row.
    """
    from commander_builder.sim_outcomes import (
        gauntlet_summary_lines, sum_gauntlet_outcomes,
    )

    done = [r for r in rows if _is_gauntlet_row(r)
            and r.get("status") in ("done", "loop_unattributed")]
    by_source: dict[str, list[dict]] = defaultdict(list)
    for r in done:
        by_source[r["source"]].append(r)

    def _totals(group: list[dict]) -> dict:
        t = sum_gauntlet_outcomes(group)
        use = [r.get("added_card_use") for r in group if r.get("role") == "v2"]
        t["v2_rows"] = len(use)
        t["v2_rows_card_use_tracked"] = sum(1 for u in use if isinstance(u, dict))
        t["v2_rows_not_tested"] = sum(
            1 for u in use if isinstance(u, dict) and u.get("not_tested"))
        return t

    out = {"by_source": {src: _totals(g) for src, g in sorted(by_source.items())},
           "total": _totals(done)}
    if not done:
        return out
    print("\nGauntlet rows: games that ended without a played result")
    print(f"{'source':<28}{'rows':>6}{'no ctr':>7}{'games':>8}{'timeout':>8}"
          f"{'excl':>6}{'clock':>7}{'t/o %':>7}{'clk %':>7}")
    print("-" * 84)

    def _pct(rate) -> str:
        return "n/a" if rate is None else f"{rate * 100:.1f}"

    for label, t in list(out["by_source"].items()) + [("TOTAL", out["total"])]:
        if label == "TOTAL":
            print("-" * 84)
        print(f"{label:<28}{t['rows_tracked']:>6}{t['rows_untracked']:>7}"
              f"{t['attempted']:>8}{t['timeouts']:>8}{t['timeouts_excluded']:>6}"
              f"{t['clock_draws']:>7}{_pct(t['timeout_rate']):>7}"
              f"{_pct(t['clock_draw_rate']):>7}")
    print("  rows = rows that record the counters; no ctr = older rows "
          "without them (not in the other columns);")
    print("  games = counted games plus hung games no seat could be "
          "credited for (excl), which the rates divide by.")
    for line in gauntlet_summary_lines(out["total"]):
        print("  " + line)
    t = out["total"]
    if t["v2_rows"]:
        print(f"  added-card use (v2 rows): {t['v2_rows_card_use_tracked']} of "
              f"{t['v2_rows']} tracked, {t['v2_rows_not_tested']} NOT TESTED "
              f"(an added card was never played in that row's games); "
              f"{t['v2_rows'] - t['v2_rows_card_use_tracked']} not tracked")
    return out


def _is_gauntlet_row(r: dict) -> bool:
    """True for rows written by ``soak_pool._record_gauntlet``.

    Gauntlet-mode soak rows are a SEPARATE experiment with a SEPARATE
    schema (one test deck vs a FIXED 3-deck field): they carry
    ``mode="gauntlet"``, ``test_deck``/``role``/``pair_base``, and
    per-deck ``wins``/``losses``/``draws`` — and NO ``deck_a``/``deck_b``
    or ``wins_a``/``wins_b``. They still have ``status='done'``, so
    before this check the AB fold below happily "folded" them: every
    field lookup missed, producing a bogus ``deck_id='?'`` 0-0 neutral
    iteration per gauntlet row. Those rows must be skipped, never
    shoehorned into the AB iteration shape.

    The explicit ``mode`` tag is the primary signal; the shape check is
    belt-and-suspenders for a hand-edited row that lost the tag (per-deck
    ``wins``/``losses`` present while the AB pair field is absent can
    only be the gauntlet shape).
    """
    if r.get("mode") == "gauntlet":
        return True
    return ("wins" in r or "losses" in r) and "deck_b" not in r


def _soak_identity(*, deck_a, deck_b, ts, host, games, wins_a, wins_b) -> str:
    """Content-identity hash for one folded soak row.

    Why not export.py's natural key (deck_id, created_at, deck_name)?
    Soak JSONL rows have no ``created_at`` — knowledge_log stamps that at
    record time, so it differs on every fold and would defeat dedupe.
    Mutable DB columns (``verdict`` can be PATCHed later; the verdict/
    margin policy is a --margin flag) must not participate either, or a
    refold after an edit would re-insert. Identity is therefore the
    STABLE FACTS of the sim itself:

      * the two decks (deck_a/deck_b),
      * the score (games/wins_a/wins_b),
      * the provenance stamps soak_pool wrote into the row (``ts`` is
        stamped once at sim completion and carried verbatim through
        merge, so two sims of the same pair that happen to land the same
        score still hash differently; ``host`` separates machines).

    The merge-time ``source`` label is deliberately EXCLUDED: it names
    the file/label a row arrived through, not the sim — the same row
    re-merged under a different label (e.g. a combined output re-fed
    alongside its originals) is still the same sim and must dedupe.

    Hashing goes through ``knowledge_log.canonical_content_hash`` — the
    exact canonicalization export.py's import dedupe uses (promoted out
    of export.py so this fold doesn't copy-paste it).

    Invariant: the same JSONL row folded twice -> one DB row. Rows folded
    by the pre-fix code lack ``ts`` in their manifest, so they hash
    differently and are NOT retro-deduped — this is fix-forward only (the
    pre-fix rows are already potentially double-counted; nothing recorded
    then can distinguish a true duplicate from a coincidental rematch).
    """
    from commander_builder.knowledge_log import canonical_content_hash
    return canonical_content_hash({
        "deck_a": deck_a, "deck_b": deck_b, "ts": ts, "host": host,
        "games": games, "wins_a": wins_a, "wins_b": wins_b,
    })


def fold_to_knowledge_log(rows: list[dict], db_path, margin: int) -> dict:
    """Write completed AB sims to knowledge_log. ``source``/``host``/``ts``
    are carried into each row's audit_manifest so the machines stay
    distinguishable while all counting toward one dataset.

    Returns counters ``{"written", "skipped_duplicate", "skipped_gauntlet"}``.

    IDEMPOTENT (2026-07-19): this fold used to re-INSERT every 'done' row
    on every run — ``record_iteration`` is append-only and nothing
    deduped — so re-running the same merge silently double-counted the
    dataset the FP-002/FP-013 row gates read. Candidate rows are now
    hashed over their stable facts (see ``_soak_identity``) and skipped
    when an identical soak-ab row already exists.

    Gauntlet-mode rows are SKIPPED, not folded — separate schema, see
    ``_is_gauntlet_row``.
    """
    from types import SimpleNamespace

    from commander_builder._proposer_sim import (
        MIN_DECISIVE_GAMES_FOR_VERDICT, VERDICT_ALPHA, _verdict_from_ab,
    )
    from commander_builder.deck_identity import stable_deck_stem
    from commander_builder.knowledge_stamps import carried_stamps
    from commander_builder.knowledge_log import (
        MIN_COMPARABLE_VERDICT_ERA, SIM_REPORT_VERDICT_PARAMS_KEY, Iteration,
        _resolve_db_path, all_iterations, decisive_margin, decisive_win_rate,
        era_for_new_row, record_iteration, verdict_provenance,
    )

    def _fold_era(ts) -> int:
        """Measurement era of a folded row: the era of the moment the sim
        RAN (the soak row's own ``ts``), not of the moment it is folded
        (2027-01-01). The log stamps a row by its ``created_at``, which
        for a fold is now, so a soak run from before 2027-01-01 (wins
        still mapped by the deck's Name= line) folded today would carry
        era 6 and join the comparable figures. A row whose ``ts`` is
        missing or cannot be classified cannot be shown to be era 6, so
        it gets the era before the comparable one: stored, and out of
        every comparable figure. A fold under credit scoring is never
        stamped the comparable era (``era_for_new_row``)."""
        era = era_for_new_row(ts if isinstance(ts, str) else None)
        return era if era is not None else MIN_COMPARABLE_VERDICT_ERA - 1
    from commander_builder.sim_card_use import REPORT_KEY as USE_KEY, stamp_verdict
    from commander_builder.sim_outcomes import scored_wins
    from commander_builder.web._helpers import _bracket_from_filename

    # _resolve_db_path (not a copy of DEFAULT_DB_PATH) so the default DB
    # is looked up at call time — the test suite's autouse isolation
    # fixture monkeypatches knowledge_log.DEFAULT_DB_PATH.
    db = Path(db_path) if db_path else _resolve_db_path(None)

    # Pre-scan the destination ONCE and index existing soak-fold rows by
    # content identity. Only audit_version='soak-ab' rows are indexed:
    # they're the only rows this fold can collide with, and their
    # audit_manifest/sim_report carry exactly the fields _soak_identity
    # reads. Personal-project scale (thousands of rows, not millions)
    # makes one in-memory set far simpler than per-row SQL lookups, and
    # it lets rows inserted BY THIS fold participate in dedupe too.
    seen: set[str] = set()
    for it in all_iterations(db_path=db):
        if it.audit_version != "soak-ab":
            continue
        m = it.audit_manifest or {}
        s = it.sim_report or {}
        seen.add(_soak_identity(
            deck_a=m.get("deck_a"), deck_b=m.get("deck_b"),
            ts=m.get("ts"), host=m.get("host"),
            # `or 0` mirrors the write-side normalization below, so a
            # None-vs-0 representation difference can't defeat the match.
            games=s.get("games") or 0,
            wins_a=s.get("wins_a") or 0, wins_b=s.get("wins_b") or 0,
        ))

    written = 0
    skipped_duplicate = 0
    skipped_gauntlet = 0
    for r in rows:
        if r.get("status") != "done":
            continue
        if _is_gauntlet_row(r):
            skipped_gauntlet += 1
            continue
        wa = r.get("wins_a") or 0
        wb = r.get("wins_b") or 0
        g = r.get("games") or 0
        # Normalize deck_b BEFORE hashing: the identity must match what
        # the manifest stores (the DB-side pre-scan reads the manifest,
        # which holds the normalized value).
        deck_b = r.get("deck_b") or "?.dck"
        identity = _soak_identity(
            deck_a=r.get("deck_a"), deck_b=deck_b, ts=r.get("ts"),
            host=r.get("host"), games=g, wins_a=wa, wins_b=wb,
        )
        if identity in seen:
            skipped_duplicate += 1
            continue
        # Win-rate convention (2026-07-19, knowledge_log schema docstring):
        # wins / DECISIVE games. For AB-shaped soak rows the attributed-
        # winner count is wa + wb (games includes filler-won / unresolved-
        # draw games) — same denominator _ab_to_iteration_fields uses, so
        # soak-fold rows stay comparable with every other writer's rows.
        #
        # 2026-12-26: the pair that is SCORED follows the no-result scoring
        # mode (sim_outcomes; default 'played_only'), exactly as
        # _ab_to_iteration_fields does for every other writer. Only rows
        # that carry the counters (soak rows written since 2026-12-26) can
        # differ; an older row has no credits recorded and scores on its
        # stored pair as before. The stored sim_report keeps the credited
        # wa / wb (the identity hash above reads those) plus the counters.
        outcome_keys = {k: r[k] for k in _AB_OUTCOME_KEYS if r.get(k) is not None}
        scored_a, scored_b = scored_wins({"wins_a": wa, "wins_b": wb, **outcome_keys})
        decisive = scored_a + scored_b
        # The verdict rule every other writer uses (2026-12-30): at least
        # MIN_DECISIVE_GAMES_FOR_VERDICT decisive games AND an exact
        # two-sided binomial p < VERDICT_ALPHA, with ``margin`` as a
        # minimum-effect pre-filter. Until now this fold wrote
        # kept/reverted for ANY non-tied split (a 40-game row that ended
        # 0-1 was stored as 'kept'). _verdict_from_ab reads attributes, so
        # it is given an object, not a dict.
        verdict = _verdict_from_ab(
            SimpleNamespace(status="done", wins_a=wa, wins_b=wb, **outcome_keys),
            margin=margin)
        sim_report = {"wins_a": wa, "wins_b": wb, "games": g, **outcome_keys,
                      SIM_REPORT_VERDICT_PARAMS_KEY: verdict_provenance(
                          margin=margin, alpha=VERDICT_ALPHA,
                          min_decisive=MIN_DECISIVE_GAMES_FOR_VERDICT)}
        # Added card never played in this row's games (sim_card_use): a
        # 'reverted' / 'neutral' verdict is stored as 'inconclusive', as
        # every other writer does. Rows without the block are unchanged.
        if isinstance(r.get(USE_KEY), dict):
            sim_report[USE_KEY] = dict(r[USE_KEY])
            verdict = stamp_verdict(sim_report, verdict)
        it = Iteration(
            # The version-stripped stem, as every other writer's fallback
            # id ("[USER] Foo v2 [B3]" -> "[USER] Foo [B3]"), so a folded
            # row joins the deck's other iterations. The refold dedupe
            # reads the manifest, not this id.
            deck_id=stable_deck_stem(deck_b),
            deck_name=Path(deck_b).stem,
            bracket=_bracket_from_filename(deck_b) or 3,
            audit_version="soak-ab",
            audit_manifest={"deck_a": r.get("deck_a"), "deck_b": deck_b,
                            "source": r.get("source"), "host": r.get("host"),
                            # ts anchors content identity for refold
                            # dedupe (see _soak_identity) AND is useful
                            # provenance: when the sim actually ran, not
                            # just when it was folded.
                            "ts": r.get("ts"),
                            "games": g},
            sim_report=sim_report,
            verdict=verdict,
            win_rate_old=decisive_win_rate(scored_a, decisive),
            win_rate_new=decisive_win_rate(scored_b, decisive),
            # NULL when neither version won a scored game (one convention
            # for the column, knowledge_log.decisive_margin).
            margin=decisive_margin(scored_a, scored_b),
            measurement_era=_fold_era(r.get("ts")),
            # 2026-12-20: the stamps the soak row itself carries (soak
            # writers stamp new rows); a row from before that stays
            # unstamped — this fold did not run the games.
            **carried_stamps(r),
        )
        record_iteration(it, db_path=db)
        # Register the fresh row immediately so a duplicate later in this
        # same batch (same row arriving through two differently-labeled
        # input files — load_tagged's byte-dedupe misses those because
        # the `source` tag differs) also collapses to one insert.
        seen.add(identity)
        written += 1
    return {"written": written, "skipped_duplicate": skipped_duplicate,
            "skipped_gauntlet": skipped_gauntlet}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="merge_soak")
    ap.add_argument("inputs", nargs="+",
                    help="JSONL paths or LABEL=PATH (globs ok).")
    ap.add_argument("--out", type=Path, default=Path("combined_soak.jsonl"))
    ap.add_argument("--to-knowledge-log", action="store_true",
                    help="Also fold completed sims into knowledge_log.")
    ap.add_argument("--db-path", default=None)
    ap.add_argument("--margin", type=int, default=1)
    args = ap.parse_args(argv)

    rows = load_tagged(args.inputs)
    if not rows:
        raise SystemExit("no rows loaded")
    args.out.write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    print(f"combined -> {args.out}\n")
    report(rows)
    no_result_report(rows)
    if args.to_knowledge_log:
        res = fold_to_knowledge_log(rows, args.db_path, args.margin)
        print(f"\nwrote {res['written']} iterations to knowledge_log "
              f"(audit_version='soak-ab'; source/host/ts in manifest)")
        # Always print the dedupe count (even 0) so a re-run visibly
        # reports itself as a no-op instead of looking like it did work.
        print(f"skipped {res['skipped_duplicate']} already-folded rows "
              f"(content-identity dedupe; re-running the same merge is a no-op)")
        if res["skipped_gauntlet"]:
            print(f"skipped {res['skipped_gauntlet']} gauntlet-mode rows: "
                  f"separate schema (test deck vs fixed gauntlet, wins/losses"
                  f") - not foldable into the AB iteration shape")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
