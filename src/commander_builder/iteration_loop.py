"""Phase 2 orchestrator: propose → simulate → analyze → commit/revert.

Glues the existing pieces together in one repeatable cycle:

    1. snapshot_deck(deck, version=v_n)              — freeze baseline
    2. (LLM proposer)                                — produce audit_manifest
       — Today: Moxfield audit prompt in a Claude session.
       — Phase 2 v1: programmatic Claude call replacing the manual paste.
    3. moxfield_import.import_deck(...)              — re-pull post-audit deck
    4. snapshot_deck(deck, version=v_n+1)            — freeze post-audit
    5. compare_versions.compare(v_n, v_n+1, ...)     — empirical sim
    6. analyst.analyze(...)                          — verdict
    7. knowledge_log.record_iteration(...)           — persist row
    8. If verdict == "reverted":
        — restore v_n on Moxfield (manual paste via moxfield_push.prepare_push)
        — log the revert
       Else: continue to next iteration.

This module wires it together. The LLM proposer step (2) is currently a
hand-off to the user — they paste the audit prompt and produce a manifest
JSON we ingest. Replace `_user_provided_manifest` with a programmatic Claude
call when ready.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .analyst import AnalystConfig, AnalystInput, Verdict, analyze
from .compare_versions import ComparisonReport, compare
# Deck identity moved to ``deck_identity`` (2026-09-03, R3 C-08): the
# resolver used to read only ``Moxfield=`` and fall back to the RAW stem,
# so every non-Moxfield deck got a fresh ``deck_id`` per version. Re-
# exported under its old name — ``improve``, ``_proposer_sim``, the web
# dashboard and the tests all import ``iteration_loop.resolve_deck_id``.
from .deck_identity import resolve_deck_id, stable_deck_stem  # noqa: F401
from .forge_names import ForgeNameError, check_sim_decks
from .forge_runner import VENDOR_FORGE
# ``db_path=None`` defaults below defer to knowledge_log's call-time
# resolver — a ``= DEFAULT_DB_PATH`` def-time default would freeze the
# production path and bypass the test suite's isolation patch.
from .knowledge_log import (
    SIM_REPORT_VERDICT_PARAMS_KEY,
    Iteration,
    decisive_margin,
    decisive_win_rate,
    record_iteration,
    verdict_provenance,
)
from .proposer import ProposerConfig, ProposerInput, propose
from .snapshot_deck import snapshot

DECK_DIR = VENDOR_FORGE / "userdata" / "decks" / "commander"


@dataclass
class IterationResult:
    iteration_id: int
    verdict: Verdict
    comparison: ComparisonReport
    next_action: str         # "continue" | "revert" | "stop"


def _materialize_proposed_deck(
    old_path: Path,
    new_path: Path,
    manifest: dict,
    bracket: Optional[int] = None,
) -> None:
    """Apply ``manifest``'s added/removed lists to ``old_path`` and write
    the result to ``new_path``.

    Routes through ``proposer.apply_proposal_to_deck`` so the
    auto-propose path enforces the SAME deck-legality invariants as
    commander-auto-curate (add/cut balancing, per-pair decklist
    validation, basic-land padding, the final mainboard-count guard).
    The applier derives its own output name by bumping ``old_path``'s
    version — which need not equal the caller's ``--new`` filename, and
    could name an unrelated sibling .dck — so it runs against a copy of
    the old deck in a temp dir; the result lands at ``new_path`` with
    its ``Name=`` restamped to the REAL output stem (the dck_meta
    invariant: Forge reports Name=, so a stale stem makes the two
    compared decks indistinguishable in the match log).

    Mutates ``manifest`` in place to record what actually LANDED:
    ``added``/``removed`` become the applied lists — the on-disk diff
    the sim will measure — while the LLM's full intent is preserved
    under ``requested_adds``/``requested_cuts``. Same convention as
    ``_proposer_sim._log_auto_curate_iteration``, and the reason the
    knowledge-log row's manifest now matches the simmed diff.
    """
    import shutil
    import tempfile

    from .dck_meta import rewrite_name
    from .proposer import Proposal, apply_proposal_to_deck

    proposal = Proposal(
        adds=[str(c) for c in manifest.get("added", [])],
        cuts=[str(c) for c in manifest.get("removed", [])],
        rationale=str(manifest.get("rationale", "")),
        source=str(manifest.get("source", "manual")),
    )
    requested_adds = list(proposal.adds)
    requested_cuts = list(proposal.cuts)

    with tempfile.TemporaryDirectory() as td:
        tmp_src = Path(td) / old_path.name
        shutil.copy2(old_path, tmp_src)
        # ``bracket``: the bracket this iteration was asked for. The
        # deck writer runs the owner's guards and would otherwise judge
        # against the file name's [B<n>] tag (None = use the tag).
        tmp_out = apply_proposal_to_deck(tmp_src, proposal, bracket=bracket)
        proposed_text = tmp_out.read_text(encoding="utf-8")

    from .forge_names import forge_deck_text
    from .proposer import _write_new_file
    # Exclusive create (review X13): the caller checked that --new does
    # not exist, and a file that appeared since is not replaced.
    _write_new_file(
        new_path, forge_deck_text(rewrite_name(proposed_text, new_path.stem)))

    manifest["added"] = list(proposal.applied_adds)
    manifest["removed"] = list(proposal.applied_cuts)
    manifest["requested_adds"] = requested_adds
    manifest["requested_cuts"] = requested_cuts
    # Apply-time telemetry (same key names as _proposer_sim.
    # _log_auto_curate_iteration, the other writer of this manifest
    # shape): which pairs the applier dropped and why, plus the
    # basic-land padding synthesized for short source decks. Without
    # these the persisted manifest under-describes the on-disk diff —
    # padded basics appear in the deck but nowhere in the manifest,
    # breaking the manifest↔diff invariant this function exists to keep.
    manifest["dropped_for_bracket"] = list(proposal.dropped_for_bracket)
    manifest["dropped_for_protection"] = list(proposal.dropped_for_protection)
    # Politics-shielded cuts (decision C2 / R2-P09, 2026-08-20) — same
    # key the other manifest writer (_proposer_sim._log_auto_curate_
    # iteration) uses, so both writers keep producing one manifest shape.
    manifest["dropped_for_politics"] = list(proposal.dropped_for_politics)
    manifest["dropped_for_color_identity"] = list(
        proposal.dropped_for_color_identity)
    manifest["dropped_for_balance"] = list(proposal.dropped_for_balance)
    manifest["dropped_unmatched_cut"] = list(proposal.dropped_unmatched_cut)
    manifest["dropped_duplicate_add"] = list(proposal.dropped_duplicate_add)
    manifest["dropped_commander_add"] = list(proposal.dropped_commander_add)
    manifest["padded_count"] = proposal.padded_count
    manifest["padded_breakdown"] = dict(proposal.padded_breakdown)
    # Guard refusals and "not checked" notes (2026-12-31, review F01).
    manifest["dropped_basic_for_spell"] = list(proposal.dropped_basic_for_spell)
    manifest["dropped_for_user_guard"] = list(proposal.dropped_for_user_guard)
    manifest["guard_not_checked"] = list(proposal.guard_not_checked)


def propose_then_iterate(
    deck_filename: str,
    new_deck_filename: str,
    bracket: int,
    *,
    parent_iteration_id: Optional[int] = None,
    games_per_pod: int = 10,
    filler_pairs: int = 2,
    db_path: Optional[Path] = None,
    analyst_config: Optional[AnalystConfig] = None,
    proposer_config: Optional[ProposerConfig] = None,
) -> "IterationResult":
    """Convenience wrapper: pull the manifest via `propose()` against the
    OLD deck, materialize the proposed deck at `new_deck_filename`, then
    run one iteration. Closes the manual paste loop — when
    `proposer_config.use_claude` is True (and the SDK is wired), the
    audit happens programmatically. Otherwise falls back to reading a
    manifest file (`<old deck>.audit_manifest.json` by convention).

    The pre-2026-08-13 wiring called `propose()` with deck_path=new_path
    (a file this function never wrote) and then simmed the two
    PRE-EXISTING files — so the recorded manifest and the simmed diff
    were unrelated, poisoning the knowledge log. The proposal is now
    applied to disk (see `_materialize_proposed_deck`) so the deck the
    sim measures IS the deck the manifest describes.

    Raises:
      FileNotFoundError — `deck_filename` doesn't exist; there is
        nothing to propose against.
      FileExistsError   — `new_deck_filename` already exists. Refusing
        beats silently comparing a stale pre-existing file against the
        old deck (exactly the bug above). Checked BEFORE `propose()` so
        no LLM spend is wasted on a run that can't land.
      RuntimeError      — apply-time validation dropped every proposed
        pair, so the materialized deck is content-identical to the old
        one. The file is deleted and the sim refused — comparing a deck
        against itself for 10+ games records nothing but noise.
    """
    proposer_config = proposer_config or ProposerConfig()
    old_path = DECK_DIR / deck_filename
    new_path = DECK_DIR / new_deck_filename
    if not old_path.exists():
        raise FileNotFoundError(
            f"old deck not found: {old_path} - auto-propose needs the "
            f"baseline deck to audit and apply the proposal to."
        )
    # Before the (paid) proposal and before --new is written: the sim
    # would refuse a baseline holding a card line Forge drops, and the
    # written --new would then block the re-run (2026-12-28).
    check_sim_decks([old_path])
    if new_path.exists():
        raise FileExistsError(
            f"new deck already exists: {new_path}. Auto-propose "
            f"materializes the new deck FROM the LLM proposal; running "
            f"against a pre-existing file would sim a diff unrelated to "
            f"the recorded manifest and poison the knowledge log. "
            f"Delete/rename the file or pass a fresh --new filename."
        )
    proposer_input = ProposerInput(
        deck_path=old_path,
        bracket=bracket,
        deck_id=resolve_deck_id(
            old_path, fallback=stable_deck_stem(deck_filename),
        ),
    )
    manifest = propose(proposer_input, proposer_config).to_dict()
    _materialize_proposed_deck(old_path, new_path, manifest, bracket=bracket)
    # No-op-swap guard: if apply-time validation dropped EVERY proposed
    # pair (unmatched cuts, duplicate adds, balance slicing, ...), the
    # materialized deck is content-identical to the old one. Simming it
    # would burn 10+ Forge games comparing a deck against itself and
    # record a pure-noise row in the knowledge log. Delete the
    # just-written file (so a re-run doesn't trip the FileExistsError
    # guard on a stale artifact) and refuse loudly BEFORE compare().
    if not manifest["added"] and not manifest["removed"]:
        new_path.unlink(missing_ok=True)
        raise RuntimeError(
            f"no proposed swap survived apply-time validation "
            f"(requested adds: {manifest.get('requested_adds', [])}, "
            f"requested cuts: {manifest.get('requested_cuts', [])}; "
            f"dropped pairs: "
            f"unmatched_cut={manifest.get('dropped_unmatched_cut', [])}, "
            f"duplicate_add={manifest.get('dropped_duplicate_add', [])}, "
            f"commander_add={manifest.get('dropped_commander_add', [])}, "
            f"balance={manifest.get('dropped_for_balance', [])}). "
            f"The materialized deck would be content-identical to "
            f"{deck_filename}, so simming it would only record noise. "
            f"{new_path.name} was deleted; fix the proposal (check the "
            f"cut names against the actual decklist) and re-run."
        )
    return run_one_iteration(
        deck_filename=deck_filename,
        new_deck_filename=new_deck_filename,
        bracket=bracket,
        audit_manifest=manifest,
        parent_iteration_id=parent_iteration_id,
        games_per_pod=games_per_pod,
        filler_pairs=filler_pairs,
        db_path=db_path,
        analyst_config=analyst_config,
    )


def run_one_iteration(
    deck_filename: str,
    bracket: int,
    audit_manifest: dict,
    new_deck_filename: str,
    *,
    parent_iteration_id: Optional[int] = None,
    games_per_pod: int = 10,
    filler_pairs: int = 2,
    db_path: Optional[Path] = None,
    analyst_config: Optional[AnalystConfig] = None,
) -> IterationResult:
    """Run one full propose→simulate→analyze cycle for a deck.

    Caller is responsible for:
      - snapshotting `deck_filename` to a versioned path BEFORE running the
        Moxfield audit (so the v1 baseline is preserved)
      - re-importing the post-audit deck (overwrites `deck_filename`)
      - snapshotting again to `new_deck_filename` (the v2 path)

    This function takes those two snapshot paths plus the audit manifest, runs
    `compare()`, asks the analyst, persists to the knowledge log, and returns
    a recommendation."""
    old_path = DECK_DIR / deck_filename
    new_path = DECK_DIR / new_deck_filename

    # Step 5: head-to-head sim.
    cmp_report = compare(
        old_deck=deck_filename,
        new_deck=new_deck_filename,
        bracket=bracket,
        games_per_pod=games_per_pod,
        filler_pairs=filler_pairs,
    )

    # Step 6: verdict.
    #
    # Guard ("no silent failures"): if every pod failed — JVM crash,
    # timeout with nothing salvageable — compare() returns total_games=0.
    # The old code divided by max(1, total - draws) and recorded
    # win_rate_old=0.0 / win_rate_new=0.0, a FABRICATED "empirical
    # neutral" that poisoned the knowledge log as if 0-0 had actually
    # been observed at the table. Refuse to render an empirical verdict
    # on zero attributed games: record the row as 'pending' (the same
    # label _proposer_sim._verdict_from_ab uses for skipped/failed sims)
    # with NULL win rates, so the iteration can be re-run later and no
    # analyst/LLM wastes a call on an empty sim.
    # Head-to-head decisive count (2026-07-20 convention, see
    # knowledge_log's schema docstring): games one of the TWO COMPARED
    # VERSIONS actually won. The previous denominator, total_games -
    # draws (611feff), also counted FILLER-won pod games — games the
    # old/new pair can never win, but which fillers take roughly half
    # the time in a 4-player pod — so this writer's rates sat ~2x lower
    # than the AB-shaped writers' (wins_a + wins_b) for the same
    # outcome. wins_old + wins_new is the quantity every verdict gate
    # counts and every writer can compute, so it is THE convention.
    decisive = cmp_report.old_stats.wins + cmp_report.new_stats.wins
    sim_report_row = cmp_report.to_dict()
    from ._proposer_sim import cards_forge_dropped
    dropped_cards = cards_forge_dropped(cmp_report)
    if cmp_report.total_games == 0 or dropped_cards:
        if dropped_cards:
            # Review F02 (2026-12-31): a compared deck played short.
            reason = (
                f"Forge did not load {', '.join(dropped_cards)} from a "
                f"compared deck, so that deck was played short - no "
                f"empirical verdict recorded")
        else:
            reason = (
                f"sim produced no attributed games "
                f"({cmp_report.failed_pods}/{cmp_report.pods_planned or len(cmp_report.pods)} "
                f"pod(s) failed, {cmp_report.excluded_games} unattributed game(s) "
                f"discarded) - no empirical verdict recorded"
            )
        print(f"WARNING: {reason}", flush=True)
        verdict = Verdict(
            label="pending",
            confidence=0.0,
            reasoning=reason,
            lessons=[],
            source="harness",
        )
        win_rate_old = None
        win_rate_new = None
        margin = None
    else:
        analyst_cfg = analyst_config or AnalystConfig()
        verdict = analyze(
            AnalystInput(
                deck_name=deck_filename,
                bracket=bracket,
                audit_manifest=audit_manifest,
                sim_report=cmp_report.to_dict(),
            ),
            config=analyst_cfg,
        )
        # Verdict provenance (2026-09-03, R3 C-09). This was one of two
        # verdict writers still stamping nothing (the other is
        # improve_search's round), so an analyst row scored under an
        # AnalystConfig override was indistinguishable from a default
        # row. The analyst has no --sim-margin pre-filter, so ``margin``
        # is the no-op 1 the other writers default to; ``rule`` names
        # the analyst path that rendered the label (heuristic, or the
        # LLM rung when one is wired) so an audit can tell them apart.
        sim_report_row[SIM_REPORT_VERDICT_PARAMS_KEY] = verdict_provenance(
            margin=1,
            alpha=analyst_cfg.alpha,
            min_decisive=analyst_cfg.min_decisive_games,
            rule=(f"analyst.{verdict.source}: binomial_two_sided_p < alpha "
                  f"over >= min_decisive decisive"),
        )
        # Added card never played in the sims (sim_card_use, 2026-12-26):
        # a 'reverted' / 'neutral' label is stored as 'inconclusive' (the
        # verdict column's vocabulary is closed) and said to be "not
        # tested"; the label the maths gave stays in the report block.
        # Its lessons are dropped: they would be lessons about a card
        # the pilot never played. Numbers below are unchanged.
        from .sim_card_use import REPORT_KEY as _USE_KEY, stamp_verdict
        _stored = stamp_verdict(sim_report_row, verdict.label)
        if _stored != verdict.label:
            verdict.reasoning = (
                f"{sim_report_row[_USE_KEY]['text']} On the numbers alone the "
                f"verdict was '{verdict.label}': {verdict.reasoning}"
            )
            verdict.label = _stored
            verdict.lessons = []
        # Draws AND filler wins are excluded from the denominator. If
        # every attributed game drew or went to a filler there is no
        # head-to-head sample — record NULL win rates rather than a fake
        # 0.0/0.0 (the old max(1, ...) clamp did exactly that; NULL-when-
        # zero follows 1ae44f9). decisive_win_rate is the shared
        # convention helper ALL knowledge_log win-rate writers route
        # through — same denominator rule, same rounding — so the columns
        # stay comparable across writers.
        win_rate_old = decisive_win_rate(cmp_report.old_stats.wins, decisive)
        win_rate_new = decisive_win_rate(cmp_report.new_stats.wins, decisive)
        # One margin convention (2026-09-03, R3 C-14): NULL when no game
        # was decisive, through the shared helper every writer uses.
        # This writer used to store new - old = 0 whenever total_games >
        # 0, while the web writer and the backfill stored NULL for the
        # same outcome — two meanings for one column inside one era.
        margin = decisive_margin(
            cmp_report.old_stats.wins, cmp_report.new_stats.wins,
        )

    # Step 7: persist.
    snapshot_text = new_path.read_text(encoding="utf-8") if new_path.exists() else None
    # What a revert needs (2026-12-31, review F05 / F06). ``deck_name``
    # below is the OLD file and ``deck_snapshot`` the NEW deck, so the row
    # alone could not say which file the snapshot belongs to, and no row
    # held the list as it stood before the change. Additive keys on a
    # copy; the caller's manifest is not touched.
    from ._proposer_sim import read_source_snapshot
    audit_manifest = dict(audit_manifest)
    audit_manifest.setdefault("deck_file", new_deck_filename)
    audit_manifest.setdefault("src_deck", deck_filename)
    audit_manifest.setdefault("src_deck_snapshot", read_source_snapshot(old_path))
    # Use the provenance id from the .dck metadata as the durable deck_id.
    # Either side of the v1/v2 pair carries the same id, so old_path is
    # the canonical source. The fallback is the VERSION-STRIPPED stem
    # (2026-09-03, R3 C-08): the raw filename used to be passed here, so
    # a legacy deck's v1->v2 row and its v2->v3 row were two "decks".
    deck_id = resolve_deck_id(
        old_path, fallback=stable_deck_stem(deck_filename),
    )
    iteration_id = record_iteration(
        Iteration(
            deck_id=deck_id,
            deck_name=deck_filename,
            bracket=bracket,
            parent_id=parent_iteration_id,
            audit_version=audit_manifest.get("audit_version", "v3"),
            audit_manifest=audit_manifest,
            sim_report=sim_report_row,
            verdict=verdict.label,
            verdict_notes=verdict.reasoning,
            win_rate_old=win_rate_old,
            win_rate_new=win_rate_new,
            margin=margin,
            deck_snapshot=snapshot_text,
        ),
        db_path=db_path,
    )

    next_action = {
        "kept": "continue",
        "reverted": "revert",
        "neutral": "stop",  # User decides; loop pauses by default.
        # Below the decisive floor (2026-09-03, R3 C-01): the analyst now
        # labels a sub-floor sim 'inconclusive' — the schema's own word
        # for "measured, not decided" — instead of a trustworthy-looking
        # 'neutral'. Nothing to iterate on; stop and let the user rerun
        # with more games.
        "inconclusive": "stop",
        # Sim failed outright (zero attributed games) — nothing empirical
        # happened, so the only sane move is to stop and let the user
        # investigate/re-run. Continuing would iterate on unverified data.
        "pending": "stop",
    }[verdict.label]

    return IterationResult(
        iteration_id=iteration_id,
        verdict=verdict,
        comparison=cmp_report,
        next_action=next_action,
    )


def main(argv: Optional[list[str]] = None) -> int:
    """Single-iteration CLI.

    Two modes:
      --manifest <path>       (manual)  Pre-built manifest from the audit prompt.
      --auto-propose          (claude)  Programmatic Claude proposer call.
                                        Requires ANTHROPIC_API_KEY + `pip install anthropic`.
    """
    p = argparse.ArgumentParser(prog="iteration_loop")
    p.add_argument("--old", required=True, help="v_n filename (pre-audit snapshot).")
    p.add_argument("--new", required=True,
                   help="v_(n+1) filename. Manual mode: the post-audit "
                        "snapshot, which must already exist. "
                        "--auto-propose mode: WRITTEN by applying the "
                        "proposal to --old; must NOT already exist.")
    p.add_argument("--bracket", type=int, required=True)
    p.add_argument("--manifest", help="Path to audit_manifest.json (manual mode).")
    p.add_argument("--auto-propose", action="store_true",
                   help="Invoke proposer.propose() with use_claude=True instead of "
                        "reading a manifest file. Falls back to manual if Claude unwired.")
    p.add_argument("--games", type=int, default=10)
    p.add_argument("--filler-pairs", type=int, default=2)
    p.add_argument("--parent-id", type=int, default=None,
                   help="ID of the previous iteration of this deck, if any.")
    args = p.parse_args(argv)

    if args.auto_propose:
        try:
            result = propose_then_iterate(
                deck_filename=args.old,
                new_deck_filename=args.new,
                bracket=args.bracket,
                parent_iteration_id=args.parent_id,
                games_per_pod=args.games,
                filler_pairs=args.filler_pairs,
                proposer_config=ProposerConfig(use_claude=True),
            )
        except (FileExistsError, FileNotFoundError, RuntimeError,
                ForgeNameError) as exc:
            # Pre-flight guards: --new already on disk (simming it would
            # record a manifest unrelated to the tested diff), --old
            # missing, or every proposed pair dropped at apply time (the
            # materialized deck would be content-identical to --old).
            # Actionable message, clean exit — not a traceback.
            print(f"ERROR: {exc}", flush=True)
            return 2
    else:
        if not args.manifest:
            p.error("Either --manifest <path> or --auto-propose is required.")
        try:
            # utf-8-sig: a hand-saved manifest may carry a byte order mark
            # (review X04); a file that is missing or not JSON is one
            # error line, not a traceback.
            manifest_text = Path(args.manifest).read_text(encoding="utf-8-sig")
            manifest = json.loads(manifest_text)
        except (OSError, ValueError) as exc:
            print(f"ERROR: manifest {args.manifest} could not be read: {exc}",
                  flush=True)
            return 2
        try:
            result = run_one_iteration(
                deck_filename=args.old,
                new_deck_filename=args.new,
                bracket=args.bracket,
                audit_manifest=manifest,
                parent_iteration_id=args.parent_id,
                games_per_pod=args.games,
                filler_pairs=args.filler_pairs,
            )
        except ForgeNameError as exc:
            print(f"ERROR: {exc}", flush=True)
            return 2

    print(f"\nIteration #{result.iteration_id} - verdict: {result.verdict.label} "
          f"(confidence {result.verdict.confidence:.2f}, source {result.verdict.source})")
    print(f"  Reasoning: {result.verdict.reasoning}")
    if result.verdict.lessons:
        print(f"  Lessons:")
        for lesson in result.verdict.lessons:
            print(f"    - {lesson}")
    print(f"  Recommended action: {result.next_action.upper()}")
    if result.next_action == "revert":
        # The row's snapshot is the REJECTED deck; undoing it restores the
        # list as it stood before (revert_to, review F06).
        print(f"  To undo it: commander-revert --undo-iteration "
              f"{result.iteration_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
