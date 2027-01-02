"""Command-line entry point commander-auto-curate.

End-to-end unattended pipeline: advisor -> Claude curator -> apply ->
optional Forge A/B sim -> knowledge_log row. Split out of proposer
on 2026-05-16 (Tier-3 refactor); re-exported from proposer for
back-compat.

Batch mode (added 2026-05-19, AGENT_BACKLOG #011): passing ``--batch
<glob>`` resolves the glob to multiple .dck files and runs the
single-deck pipeline over each in sequence. JSON output is forced
on per deck and the run aggregates everything into one NDJSON stream
(one JSON object per line). Already-versioned decks are skipped
unless ``--force`` is passed so a re-run picks up where the previous
batch left off without redoing API spend.

``--run-sim`` defaults to the VERDICT FLOOR (2026-08-17): ``--sim-games``
now defaults to ``_proposer_sim.min_sim_games_for_verdict()`` (40 total
pod games = the 20-decisive gate at the repo's 0.5 expected-decisive
fraction) instead of the historical 5. At 5 the flagship close-the-loop
flag could only ever record 'inconclusive' -- it was structurally unable
to close the loop it exists for. The cheap old behaviour survives as an
explicit opt-in, ``--smoke``, which says up front that its verdict will
be 'inconclusive'; ``--sim-games N`` remains the exact override.
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path
from typing import Optional

from .dck_utils import ascii_text as _ascii
from .dck_utils import read_deck_text  # tolerant (R4-FU B-02 sweep)
from .proposer import (
    auto_propose,
    apply_proposal_to_deck,
)
from ._proposer_sim import (
    EXPECTED_DECISIVE_FRACTION,
    MIN_DECISIVE_GAMES_FOR_VERDICT,
    _log_auto_curate_iteration,
    _run_sim_and_record,
    min_sim_games_for_verdict,
)


# Pod games a ``--smoke`` run plays: the historical ``--sim-games``
# default, demoted to a named opt-in on 2026-08-17. 5 total games is ~2
# expected decisive, so the verdict is 'inconclusive' by construction --
# useful as "does the whole pipeline run end to end on this deck?", never
# as evidence about the swap. Naming it makes that a choice the operator
# makes rather than a default they inherit.
SMOKE_SIM_GAMES = 5

# Rough wall-clock per 4-player pod game, used ONLY for the up-front cost
# line. Phase 1B clocked B3-B5 pod games at 96-120s each (see
# forge_runner.DEFAULT_TIMEOUT_PER_GAME_SEC's comment) and
# run_ab_simulation plays a run's games serially in one JVM, so 100s sits
# in the middle of the measured band. Deliberately an ESTIMATE shown to
# the operator before the spend, not a budget anything enforces.
_APPROX_SECONDS_PER_POD_GAME = 100


def _estimate_sim_minutes(games: int) -> int:
    """Minutes a ``games``-game A/B sim is expected to take (rounded up,
    floor of 1).

    Operator-facing estimate only -- see ``_APPROX_SECONDS_PER_POD_GAME``
    for the measurement it is derived from and why it is approximate.
    """
    import math
    return max(1, math.ceil(games * _APPROX_SECONDS_PER_POD_GAME / 60))


def _print_sim_cost_line(args) -> None:
    """Tell the operator what ``--run-sim`` is about to cost, BEFORE the
    advisor/curator/Forge spend starts.

    Added 2026-08-17 alongside the ``--sim-games`` default move to the
    verdict floor: the new default is ~8x the old one in Forge time, so a
    silent bump would be the kind of surprise this project's warnings
    exist to prevent. Two shapes, because the two runs mean different
    things -- a verdict-grade run states the cost and points at
    ``--smoke``; a sub-floor run states, up front, that the row it writes
    will say 'inconclusive'.

    Goes to stderr under ``--json`` (stdout must stay machine-parseable
    for batch drivers and commander-improve's per-round capture), stdout
    otherwise -- the same channel rule the ``--mode auto`` disclosure and
    the sub-threshold warning already follow.
    """
    stream = sys.stderr if args.json else sys.stdout
    minutes = _estimate_sim_minutes(args.sim_games)
    floor = min_sim_games_for_verdict()
    if args.sim_games >= floor:
        print(
            f"[sim] running {args.sim_games} pod games (~{minutes} min) -- "
            f"the minimum for a statistically meaningful verdict "
            f"({MIN_DECISIVE_GAMES_FOR_VERDICT} decisive games, and the 2 "
            f"filler seats win ~half the pod games); pass --smoke for a "
            f"{SMOKE_SIM_GAMES}-game sanity check.",
            file=stream, flush=True,
        )
        return
    expected_decisive = int(args.sim_games * EXPECTED_DECISIVE_FRACTION)
    print(
        f"[sim] running {args.sim_games} pod games (~{minutes} min) -- a "
        f"sanity check, NOT a verdict: ~{expected_decisive} expected "
        f"decisive games is below the {MIN_DECISIVE_GAMES_FOR_VERDICT}-"
        f"decisive gate, so this iteration will record 'inconclusive'. "
        f"Pass --sim-games {floor} (the default) for a verdict.",
        file=stream, flush=True,
    )


def auto_curate_main(argv: Optional[list[str]] = None) -> int:
    """Entry point for ``commander-auto-curate``.

    End-to-end unattended pipeline:
      1. Run the improvement advisor on the deck (sync EDHREC fetch).
      2. Hand the AdviceReport to ``auto_propose()`` so Claude curates
         it down to a small, applicable proposal.
      3. Apply the proposal to a new versioned .dck file (or print it
         under ``--dry-run`` and leave disk untouched).
      4. Print a summary the user can scan when the overnight batch
         lands.

    Exits non-zero with a clear message on missing key, missing SDK,
    or unparseable Claude response so a batch driver can skip the
    deck rather than misinterpret silent zero-changes as success.
    """
    import argparse

    p = argparse.ArgumentParser(
        prog="commander-auto-curate",
        # No abbreviations (review X08): the batch rewriter strips exactly
        # "--batch" / "--force", so "--batc" would reach every per-deck
        # call and fail each deck.
        allow_abbrev=False,
        description=(
            "Run advisor -> Claude curator -> apply, all in one go. "
            "Designed for unattended overnight batch refinement."
        ),
    )
    # ``deck_path`` is optional so ``--batch <glob>`` can substitute
    # for a single positional path. Exactly one of the two MUST be
    # supplied; validated below after argparse.
    p.add_argument("deck_path", type=Path, nargs="?", default=None,
                   help="Path to the .dck file to audit. Omit when "
                        "using --batch.")
    p.add_argument("--bracket", type=int, required=True,
                   help="Target bracket (1-5). Drives game-changer enforcement.")
    p.add_argument("--batch", default=None, metavar="GLOB",
                   help="Run the pipeline over every .dck file matching "
                        "the glob (e.g. 'vendor/forge/userdata/decks/"
                        "commander/[USER]*[B4].dck'). Forces --json on; "
                        "emits one JSON object per line on stdout, plus "
                        "a final summary record under key 'batch_summary'. "
                        "Already-versioned decks (those whose 'v<N+1>' "
                        "sibling exists) are skipped unless --force is "
                        "passed -- safe to re-run an interrupted batch "
                        "without redoing API spend. Per-deck failures "
                        "are caught and recorded; one bad deck doesn't "
                        "abort the rest.")
    p.add_argument("--force", action="store_true",
                   help="In --batch mode, re-curate decks that already "
                        "have a versioned sibling. Default: skip them "
                        "so an interrupted batch resumes cleanly.")
    p.add_argument("--parallelism", type=int, default=1,
                   help="Batch-mode worker count (default 1 = sequential). "
                        "When > 1, runs that many decks through the "
                        "pipeline concurrently via a ThreadPoolExecutor. "
                        "Each worker spawns its own Forge JVM for "
                        "--run-sim - verified safe via the 2026-05-19 "
                        "feasibility spike (see scripts/_spike_concurrent_"
                        "forge.py): two JVMs co-exist in the same Forge "
                        "install cwd with no lock contention. A 2-deck "
                        "batch ran in 41%% less wall time than sequential "
                        "in the spike. Anthropic curator calls also run "
                        "in parallel; their rate-limit is high enough "
                        "that 2-4 workers is comfortable. Per-thread "
                        "stdout is serialized so the NDJSON stream "
                        "stays parseable.")
    p.add_argument(
        "--mode",
        choices=["polish", "overhaul", "free", "rebuild", "auto"],
        default="polish",
        help=(
            "Curation intensity preset (default 'polish'). "
            "polish=5 adds + 5 cuts (safe for unattended overnight runs). "
            "overhaul=15 + 15 (deliberate major revision). "
            "free=unbounded (trust Claude to pick the right count). "
            "rebuild=30 + 30 plus an optional Karsten manabase rebuild "
            "(see --no-manabase-rebuild). "
            "auto=resolve the tier from the deck's 0-100 health score "
            "at run time (>=75 keep, 55-74 polish, 35-54 overhaul, "
            "<35 rebuild; score unavailable falls back to polish). "
            "Auto is opt-in, NOT the default: escalating the budget "
            "multiplies curator + Forge A/B cost, and that spend is "
            "the operator's call. The score only sizes the budget - "
            "what stays is still decided by the A/B verdict. "
            "Override individual caps with --max-adds / --max-cuts."
        ),
    )
    p.add_argument(
        "--no-manabase-rebuild", action="store_true",
        help=(
            "In the 'rebuild' tier (explicit or auto-resolved), skip "
            "the Karsten manabase-rebuild step. The step is ON by "
            "default for rebuild only: it recomputes the land mix via "
            "the FP-014 per-CMC model and stages the land swaps "
            "through the same legality + A/B path as every other "
            "change. No effect in other modes."
        ),
    )
    # Defaults are None so we can tell whether the user passed an
    # explicit cap (which overrides the mode preset) or left it at
    # the mode's recommended value. argparse-of-the-classics: a
    # sentinel beats reading sys.argv directly.
    p.add_argument("--max-adds", type=int, default=None,
                   help="Hard cap on returned adds. Overrides --mode's "
                        "add cap when set. Default: preset value for "
                        "the active --mode (polish=5, overhaul=15, "
                        "free=999).")
    p.add_argument("--max-cuts", type=int, default=None,
                   help="Hard cap on returned cuts. Same override "
                        "semantics as --max-adds.")
    p.add_argument("--source", default="heuristic",
                   choices=["heuristic", "bracket_peers", "claude"],
                   help="Advisor backend (default heuristic).")
    p.add_argument("--model", default="claude-sonnet-4-5",
                   help="Anthropic model id for the curator step.")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the proposal but don't write the new .dck.")
    p.add_argument("--allow-basic-padding", action="store_true",
                   help="Write the new .dck even when more than two basic "
                        "lands must be added to fill a short source list "
                        "(refused by default; the file then records "
                        "BasicsPadded= in its [metadata]).")
    p.add_argument("--json", action="store_true",
                   help="Emit the proposal as JSON on stdout instead "
                        "of human-readable summary.")
    p.add_argument("--no-log", action="store_true",
                   help="Skip writing the iteration to knowledge_log "
                        "(default: persist a pending iteration row).")
    p.add_argument("--db-path",
                   help="Override the knowledge_log SQLite path "
                        "(default: vendor/knowledge_log.sqlite).")
    p.add_argument("--protect", action="append", default=[],
                   metavar="CARD",
                   help="Lock a card against cuts. Repeatable. Unioned "
                        "with [metadata] Protect= entries in the .dck "
                        "and any --protect-from file.")
    p.add_argument("--protect-from", default=None, metavar="PATH",
                   help="Path to a file with one card name per line, "
                        "all protected against cuts. Unioned with "
                        "--protect and [metadata] Protect=.")
    p.add_argument("--collection", default=None, metavar="PATH",
                   help="Path to your card-collection file (one card "
                        "name per line; '<qty> Name' also accepted). "
                        "Default: the registered collection at "
                        "~/.commander-builder/collection.txt (or "
                        "$COMMANDER_BUILDER_COLLECTION).")
    p.add_argument("--owned-only", action="store_true",
                   help="Restrict curation to cards in your collection "
                        "(basic lands always count as owned): the "
                        "advisor drops unowned candidates and any "
                        "unowned add Claude proposes anyway is "
                        "post-filtered to dropped_for_unowned. "
                        "Requires a registered collection file - "
                        "inert with a warning otherwise.")
    p.add_argument("--run-sim", action="store_true",
                   help="After applying the proposal, run a Forge A/B "
                        "head-to-head between the old and new deck and "
                        "record the verdict in the knowledge_log. "
                        "Closes the loop -- the iteration row's verdict "
                        "reflects empirical sim results, not a "
                        "permanent 'pending'. Honesty note: a "
                        "kept/reverted/neutral verdict needs >= 20 "
                        "DECISIVE games (won by the old or new deck "
                        "itself -- the 2 filler seats win ~half the pod "
                        "games, so budget ~2x that in total games); "
                        "since 2026-08-17 --sim-games therefore "
                        "defaults to that floor (40 total) so this flag "
                        "can actually close the loop. Pass --smoke for "
                        "the old cheap 5-game signal, which records "
                        "'inconclusive'. Skipped automatically under "
                        "--dry-run or --no-log (no row to update).")
    # 2026-08-17: --smoke carries the cheap old behaviour so the default
    # could move to the verdict floor without deleting the "just prove
    # the pipeline runs" mode operators actually used it for.
    p.add_argument("--smoke", action="store_true",
                   help=f"Cheap sanity check instead of a verdict-grade "
                        f"sim: run {SMOKE_SIM_GAMES} pod games (the "
                        f"pre-2026-08-17 --sim-games default) to prove "
                        f"the pipeline runs end to end. Says so up "
                        f"front, because ~{int(SMOKE_SIM_GAMES * EXPECTED_DECISIVE_FRACTION)} "
                        f"expected decisive games is far below the "
                        f"{MIN_DECISIVE_GAMES_FOR_VERDICT}-decisive gate "
                        f"-- the iteration row WILL record "
                        f"'inconclusive', never kept/reverted/neutral. "
                        f"An explicit --sim-games N overrides this.")
    # Default is the VERDICT FLOOR, resolved from the constants rather
    # than hardcoded (see _proposer_sim.min_sim_games_for_verdict). The
    # sentinel None distinguishes "operator picked a number" from "took
    # the default", which is what makes --smoke's cheaper default and
    # the explicit-override precedence expressible. Before 2026-08-17
    # this defaulted to 5, ~2 expected decisive: --run-sim -- the
    # flagship close-the-loop flag -- could then only ever write
    # 'inconclusive', so the loop it exists to close structurally never
    # closed. UNITS in the help text below: this flag is TOTAL
    # 4-player-pod games; the 20-game verdict gate counts DECISIVE games
    # (head-to-head wins only, ~half the total because the two filler
    # seats win the rest) -- hence a 40-game floor for a 20-decisive gate.
    p.add_argument("--sim-games", type=int, default=None,
                   help=f"TOTAL 4-player pod games per A/B sim (default "
                        f"{min_sim_games_for_verdict()} -- the smallest "
                        f"budget whose EXPECTED decisive count reaches "
                        f"the verdict gate). Verdicts need >= "
                        f"{MIN_DECISIVE_GAMES_FOR_VERDICT} DECISIVE "
                        f"games, i.e. games won by the old or new deck "
                        f"itself; the 2 filler seats win ~half the pod "
                        f"games, so expect decisive ~= total/2. Below "
                        f"the default the run records 'inconclusive' "
                        f"(see --smoke). "
                        "The harness alternates seat order "
                        "per game, so total games = 2 * this number "
                        "isn't quite right -- it's exactly this "
                        "number, near-half with old in seat 1 "
                        "(exactly half only for even counts; an odd "
                        "count gives the old deck one extra seat-1 "
                        "game).")
    p.add_argument("--sim-fillers", default=None,
                   help="Comma-separated filenames (relative to "
                        "deck_dir) of filler decks for the 4-player "
                        "Commander pod. Default: auto-pick 2 from the "
                        "opponent pool (non-[USER] .dck files in "
                        "deck_dir).")
    p.add_argument("--sim-margin", type=int, default=_DEFAULT_SIM_MARGIN,
                   help="Minimum (wins_new - wins_old) margin to call "
                        "'kept'. Mirrored for 'reverted'. Within "
                        "margin = neutral. Default 1.")
    # Intent-theme bias (FP-012 Slice A soft-bias finish).
    # Comma-separated EDHREC tag-page slugs that the deck's intent
    # identified as its themes (e.g. "tokens,aristocrats").  When
    # provided, these slugs are prepended to the tag-page fetch list
    # inside the advisor so candidates sourced from those archetype
    # pages are ranked first.  Empty / absent = no bias (identical
    # behavior to today).  The flag is additive: auto-detected themes
    # from oracle-text scanning still run after these.
    p.add_argument("--intent-themes", default=None, metavar="SLUGS",
                   help="Comma-separated EDHREC tag-page slugs from the "
                        "deck's learned intent (e.g. 'tokens,aristocrats'). "
                        "Soft-biases candidate adds toward those archetypes. "
                        "Empty / absent = no bias.")
    # R3 F-03 (2026-09-03): slugs the intent's FREE TEXT mentions travel
    # on their own flag so the advisor can fetch them as EXTRA pages
    # (never evicting the tribe / derived-theme pages) and keep them out
    # of cut-protection.
    p.add_argument("--free-text-themes", default=None, metavar="SLUGS",
                   help="Comma-separated EDHREC tag-page slugs the deck's "
                        "primer / pilot preferences mention. Fetched in "
                        "addition to --intent-themes; ranks adds only, "
                        "never protects cuts.")
    args = p.parse_args(argv)

    # Resolve --sim-games from its sentinel (2026-08-17). Precedence:
    # explicit --sim-games N > --smoke > the verdict floor. An explicit
    # number wins over --smoke deliberately -- the operator who typed a
    # game count meant it -- but say so on stderr rather than silently
    # honouring one of two flags that disagree.
    if args.sim_games is None:
        args.sim_games = (
            SMOKE_SIM_GAMES if args.smoke else min_sim_games_for_verdict()
        )
    elif args.smoke:
        print(
            f"[sim] --smoke and --sim-games {args.sim_games} both given; "
            f"the explicit game count wins.",
            file=sys.stderr, flush=True,
        )

    # Exactly one of {deck_path, --batch} must be provided. Reject
    # both-set and neither-set up front so the user gets a clean
    # error instead of a confused single-deck attempt with batch
    # flags hanging around (or vice versa).
    if (args.deck_path is None) == (args.batch is None):
        print(
            "ERROR: pass either a deck_path positional OR --batch <glob>, "
            "not both / neither.",
            flush=True,
        )
        return 2

    # Load the external credentials file (~/.commander-builder/credentials
    # or $COMMANDER_BUILDER_CREDENTIALS) BEFORE any code reads
    # os.environ["ANTHROPIC_API_KEY"]. Shell env wins if both are set,
    # so production deployments using container secrets are unaffected.
    # Silent when no file exists (some users prefer shell-only); a hint
    # surfaces to stderr only if they later hit a "key missing" error.
    from ._secrets import load_credentials
    load_credentials(quiet=True)

    # Bracket validation applies to both modes (single + batch).
    if not (1 <= args.bracket <= 5):
        print(f"ERROR: bracket must be 1-5, got {args.bracket}", flush=True)
        return 2

    # Batch mode short-circuits here: dispatch to the loop and exit.
    # The loop calls back into auto_curate_main for each resolved deck
    # so the per-deck pipeline is unchanged.
    if args.batch is not None:
        return _run_batch(args, p, argv or sys.argv[1:])

    # Resolve to absolute path BEFORE handing to the advisor. The
    # advisor treats relative paths as deck_dir-relative and prepends
    # its own deck_dir, which double-prefixes when the user passes a
    # path already inside vendor/forge/userdata/decks/commander/.
    # Same fix as scripts/compare_curator_modes.py — keeps both paths
    # consistent.
    args.deck_path = args.deck_path.resolve()
    if not args.deck_path.exists():
        print(f"ERROR: deck not found: {args.deck_path}", flush=True)
        return 2

    # Up-front sim cost, printed BEFORE the advisor + curator spend so
    # the operator can still Ctrl-C. Only when the sim will actually run:
    # --run-sim is ignored under --dry-run / --no-log (there is no row to
    # update), and quoting a Forge bill that is never charged would be
    # its own kind of dishonesty.
    if args.run_sim and not args.dry_run and not args.no_log:
        _print_sim_cost_line(args)

    # Adaptive change budget (--mode auto): resolve the tier from the
    # deck's health score BEFORE the caps below, so the rest of the
    # pipeline sees a concrete mode. The score only sizes the budget;
    # the A/B verdict still decides what stays (change_budget module
    # docstring). Score unavailable -> polish fallback with a printed
    # note, never a crash. The disclosure line goes to stderr under
    # --json so the NDJSON stream on stdout stays parseable.
    requested_mode = args.mode
    auto_tier = None
    if args.mode == "auto":
        from .change_budget import format_auto_mode_line, resolve_tier_for_deck
        auto_tier = resolve_tier_for_deck(
            read_deck_text(args.deck_path),  # tolerant (R4-FU B-02 sweep)
        )
        args.mode = auto_tier.mode
        print(
            f"      {format_auto_mode_line(auto_tier)}",
            file=sys.stderr if args.json else sys.stdout, flush=True,
        )

    # Resolve effective caps from the mode preset + any explicit
    # overrides. The preset is the discoverable default ("I want a
    # polish run / overhaul / let Claude decide") and the explicit
    # flags are the fine-tune for users who want a specific number.
    # Cap values live in change_budget.TIER_CAPS (single source of
    # truth shared with --mode auto resolution and the web audit's
    # suggested-mode tile); polish/overhaul/free are byte-identical
    # to the historical presets.
    from .change_budget import TIER_CAPS as _MODE_CAPS
    preset_adds, preset_cuts = _MODE_CAPS[args.mode]
    effective_max_adds = args.max_adds if args.max_adds is not None else preset_adds
    effective_max_cuts = args.max_cuts if args.max_cuts is not None else preset_cuts
    if effective_max_adds < 0 or effective_max_cuts < 0:
        print(
            f"ERROR: --max-adds / --max-cuts must be non-negative, "
            f"got adds={effective_max_adds} cuts={effective_max_cuts}",
            flush=True,
        )
        return 2
    if not args.json:
        if (args.max_adds is None and args.max_cuts is None):
            print(
                f"      mode={args.mode!r} -> up to {effective_max_adds} "
                f"adds and {effective_max_cuts} cuts",
                flush=True,
            )
        else:
            print(
                f"      mode={args.mode!r} + overrides -> "
                f"max adds={effective_max_adds}, max cuts={effective_max_cuts}",
                flush=True,
            )

    # Step 1: advisor. Imported lazily so the CLI startup stays cheap when
    # the user only wanted --help.
    from .improvement_advisor import advise
    if not args.json:
        print(f"[1/3] Running advisor on {args.deck_path.name} (B{args.bracket})...",
              flush=True)
    # Parse --intent-themes into a slug list (comma-separated, stripped).
    # Empty string / absent flag both produce an empty list so no-bias
    # path is identical to the pre-FP-012-slice-A behavior.
    _raw_intent_themes = args.intent_themes or ""
    _intent_themes: list[str] = [
        s.strip() for s in _raw_intent_themes.split(",") if s.strip()
    ]
    _free_text_themes: list[str] = [
        s.strip() for s in (args.free_text_themes or "").split(",")
        if s.strip()
    ]

    # Ownership resolution (ManaFoundry parity). Load ONCE here and
    # thread to both pipeline stages: the advisor (owned_only=True →
    # exclude mode, so the candidate pool Claude curates from is
    # already ownership-clean) and auto_propose (collection_keys →
    # post-response safety net for adds Claude invents outside the
    # pool). Warn — don't fail — when --owned-only finds no
    # collection: an unattended overnight batch shouldn't die over a
    # missing optional file, and unfiltered curation is still useful.
    from .collection import load_collection
    _coll_path = Path(args.collection) if args.collection else None
    collection_keys = None
    if args.owned_only:
        collection_keys = load_collection(_coll_path)
        if collection_keys is None:
            print(
                "WARN: --owned-only requested but no collection file "
                "found - curating without ownership filtering. "
                "Register one via the web Settings panel or pass "
                "--collection.",
                file=sys.stderr, flush=True,
            )

    report = advise(
        deck_path=args.deck_path,
        bracket=args.bracket,
        source=args.source,
        intent_themes=_intent_themes if _intent_themes else None,
        collection_path=_coll_path,
        owned_only=collection_keys is not None,
        free_text_themes=_free_text_themes if _free_text_themes else None,
    )
    # FP-015 verdict pass (flag-gated, fail-quiet — same contract as the
    # commander-advise and web-audit wirings): when the card-score flag
    # is on, attach the whole-deck verdict and trim the advisor's
    # candidates to the change budget BEFORE the curator prompt is
    # built, so the curator works from the budgeted set instead of a
    # forced swap count. Any failure leaves the report exactly as
    # advise() produced it.
    deck_verdict: Optional[dict] = None
    from .card_score import is_enabled as _card_score_on
    if _card_score_on():
        try:
            from . import bubble_analysis as _bubble
            _corpus = None
            if report.commander_names:
                _corpus = _bubble.build_reference_corpus(
                    " // ".join(report.commander_names),
                    bracket=args.bracket,
                )
            report = _bubble.apply_verdict_to_report(
                report,
                deck_text=read_deck_text(args.deck_path),
                corpus=_corpus,
                bracket=args.bracket,
            )
            deck_verdict = report.deck_score
        except Exception:  # noqa: BLE001 — curation proceeds regardless
            deck_verdict = None

    advice_dict = report.to_manifest()
    candidate_add_count = len(advice_dict.get("added", []))
    candidate_cut_count = len(advice_dict.get("removed", []))
    if not args.json:
        print(f"      advisor produced {candidate_add_count} candidate adds, "
              f"{candidate_cut_count} candidate cuts", flush=True)
    if deck_verdict and not args.json:
        _vb = deck_verdict.get("change_budget") or [0, 0]
        print(f"      deck verdict: {deck_verdict.get('total')}/100 -> "
              f"{deck_verdict.get('verdict')} "
              f"(budget {_vb[0]}-{_vb[1]} changes)", flush=True)

    # Resolve the protected-cards set from all three sources:
    #   - [metadata] Protect= entries in the .dck (persistent, per-deck)
    #   - --protect CLI flag (repeatable, ad-hoc override)
    #   - --protect-from <file> (bulk reusable list)
    # Order-preserving union so the prompt + summary read in a stable
    # order; case-insensitive dedup.
    from .web._helpers import read_protected_cards
    protected_combined: list[str] = []
    seen_lower: set[str] = set()
    def _add_protected(name: str) -> None:
        n = name.strip()
        if not n:
            return
        key = n.lower()
        if key in seen_lower:
            return
        seen_lower.add(key)
        protected_combined.append(n)

    deck_text_for_protect = read_deck_text(args.deck_path)
    for c in read_protected_cards(deck_text_for_protect):
        _add_protected(c)
    for c in args.protect:
        _add_protected(c)
    if args.protect_from:
        from .user_guards import ProtectFileError, read_protect_file
        try:
            for line in read_protect_file(args.protect_from):
                _add_protected(line)
        except ProtectFileError as exc:
            print(f"ERROR: {exc}", flush=True)
            return 2

    if not args.json and protected_combined:
        print(f"      {len(protected_combined)} protected cards locked "
              f"against cuts", flush=True)

    # Step 2: curator.
    if not args.json:
        print(f"[2/3] Curating via {args.model}...", flush=True)
    try:
        proposal = auto_propose(
            deck_path=args.deck_path,
            bracket=args.bracket,
            advice_report=advice_dict,
            max_adds=effective_max_adds,
            max_cuts=effective_max_cuts,
            model=args.model,
            protected_cards=protected_combined,
            mode=args.mode,
            collection_keys=collection_keys,
        )
    except RuntimeError as exc:
        print(f"ERROR: {exc}", flush=True)
        return 3

    # Rebuild tier: optional Karsten manabase-rebuild step (default ON
    # for rebuild only; --no-manabase-rebuild opts out). The plan's
    # balanced land swaps are appended to the curator's proposal so
    # they ride the SAME legality path (apply_proposal_to_deck) and the
    # same A/B verdict as every other change. Fail-quiet: a plan that
    # can't be made (outage, unresolvable identity) skips the step with
    # a note rather than sinking the curation run.
    manabase_rebuild: Optional[dict] = None
    if args.mode == "rebuild" and not args.no_manabase_rebuild:
        try:
            from .change_budget import plan_manabase_rebuild
            _mb_plan = plan_manabase_rebuild(
                read_deck_text(args.deck_path),
            )
        except Exception:  # noqa: BLE001 — the step is optional by design
            _mb_plan = None
        if _mb_plan and _mb_plan["adds"]:
            proposal.adds.extend(_mb_plan["adds"])
            proposal.cuts.extend(_mb_plan["cuts"])
            manabase_rebuild = {
                "adds": _mb_plan["adds"], "cuts": _mb_plan["cuts"],
            }
            if not args.json:
                print(
                    f"      manabase rebuild: staged "
                    f"{len(_mb_plan['adds'])} land swap(s) via the "
                    f"Karsten per-CMC model", flush=True,
                )
        elif not args.json:
            print(
                "      manabase rebuild: no land changes planned "
                "(already at target, or land data unavailable)",
                flush=True,
            )

    # Step 3: apply (or dry-run).
    if not args.json:
        verb = "would write" if args.dry_run else "writing"
        print(f"[3/3] {verb} new .dck...", flush=True)
    from .basic_padding import BasicPaddingRefused
    try:
        # The keyword only when the flag was given: callers that replace
        # the applier (tests, wrappers) keep its two-argument shape.
        _pad_kw = ({"allow_basic_padding": True}
                   if getattr(args, "allow_basic_padding", False) else {})
        # The deck writer runs every owner guard (2026-12-28). It reads
        # the bracket from the file name's [B<n>] tag and the protected
        # cards from the deck's own Protect= lines, so it is told when
        # this run differs from either: --bracket is not the tag (a swap
        # the curator made for bracket 4 must not be refused as bracket
        # 3), or names were protected by --protect / --protect-from (the
        # manabase rebuild's land swaps are appended after the curator
        # and were never checked against those). Same "keyword only when
        # needed" rule as the padding flag above.
        from .web._helpers import _bracket_from_filename
        if _bracket_from_filename(Path(args.deck_path).name) != args.bracket:
            _pad_kw["bracket"] = args.bracket
        _own_protect = {c.strip().lower()
                        for c in read_protected_cards(deck_text_for_protect)}
        if any(c.strip().lower() not in _own_protect for c in protected_combined):
            _pad_kw["protected"] = list(protected_combined)
        out_path = apply_proposal_to_deck(
            args.deck_path, proposal, dry_run=args.dry_run, **_pad_kw,
        )
    except BasicPaddingRefused as exc:
        # Not a crash: the source list is short. One plain line, exit 1
        # (a batch records it for this deck and goes on to the next).
        raise SystemExit(str(exc)) from exc

    # Step 3b: persist iteration to knowledge_log. Skipped on dry-run
    # (no actual deck to point at) and on --no-log (opt-out). Failures
    # to write the log are NON-fatal -- the .dck is already on disk;
    # the user shouldn't lose that work because of a knowledge_log
    # quirk. Surface the failure in the summary instead.
    iteration_id: Optional[int] = None
    log_error: Optional[str] = None
    # No swap applied: no file was written (``out_path`` is the source
    # deck) and there is no change to log a row for (review F15).
    nothing_written = bool(getattr(proposal, "nothing_written", False))
    if not args.dry_run and not args.no_log and not nothing_written:
        try:
            iteration_id = _log_auto_curate_iteration(
                src_deck_path=args.deck_path,
                new_deck_path=out_path,
                bracket=args.bracket,
                proposal=proposal,
                db_path=Path(args.db_path) if args.db_path else None,
            )
        except Exception as exc:  # noqa: BLE001
            log_error = f"{type(exc).__name__}: {exc}"

    # Step 4: optional Forge A/B sim. Closes the loop -- the iteration
    # row we just wrote has verdict='pending'; this fills it in with
    # the actual head-to-head result. Skipped under --dry-run (no
    # row exists), --no-log (we'd have nowhere to write), and the
    # bare default (opt-in via --run-sim). When the user opts in,
    # this can take 5-15 minutes depending on game count.
    sim_result_payload = None
    sim_error: Optional[str] = None
    sim_verdict: Optional[str] = None
    # No swap applied (2026-12-28): every proposed pair was refused or
    # dropped, so the "new" deck is the old deck. Simulating it measured
    # the deck against itself and wrote a verdict (now and then even
    # 'kept') for a change that was never made. The sim is skipped and no
    # verdict is recorded; the iteration row keeps its 'pending'.
    # A deck that was only padded with basics is a changed deck.
    nothing_applied = not (list(getattr(proposal, "applied_adds", None) or [])
                           or list(getattr(proposal, "applied_cuts", None) or [])
                           or getattr(proposal, "padded_count", 0))
    if (args.run_sim and nothing_applied
            and not args.dry_run and not args.no_log):
        sim_error = ("skipped: no swap was applied, so the new deck is the "
                     "old deck and there is nothing to test")
        if not args.json:
            print(f"[sim] {sim_error}.", flush=True)
    elif (args.run_sim
            and not args.dry_run
            and not args.no_log
            and iteration_id is not None):
        sim_result_payload, sim_error, sim_verdict = _run_sim_and_record(
            args=args,
            out_path=out_path,
            iteration_id=iteration_id,
            db_path=Path(args.db_path) if args.db_path else None,
        )
    elif (args.run_sim and not args.dry_run and not args.no_log
            and iteration_id is None):
        # The knowledge-log row could not be written, so there is no row
        # to put a result on. This used to skip the sim with no message
        # and a null sim_error (review X01).
        sim_error = ("skipped: the knowledge-log row could not be written"
                     + (f" ({log_error})" if log_error else "")
                     + ", so there is no row to record a result on")
        if not args.json:
            print(f"[sim] {sim_error}.", flush=True)
    elif args.run_sim and args.dry_run and not args.json:
        print("[sim] --run-sim ignored under --dry-run (no deck on disk "
              "to test).", flush=True)
    elif args.run_sim and args.no_log and not args.json:
        print("[sim] --run-sim ignored under --no-log (no iteration row "
              "to update with the result).", flush=True)

    if args.json:
        # Adaptive-budget keys are CONDITIONAL, not always-present-null:
        # the feature's contract is that default runs (no --mode auto /
        # rebuild) stay byte-identical, and an always-present key would
        # change every existing consumer's bytes. Additive only when
        # the feature actually ran.
        _budget_keys: dict = {}
        if requested_mode == "auto":
            _budget_keys["requested_mode"] = "auto"
            _budget_keys["auto_health_score"] = (
                auto_tier.health_score if auto_tier else None
            )
        if args.mode == "rebuild":
            # None when the step was skipped (--no-manabase-rebuild) or
            # produced no plan; the adds/cuts lists when it staged swaps.
            _budget_keys["manabase_rebuild"] = manabase_rebuild
        print(json.dumps({
            "input_deck": str(args.deck_path),
            "output_deck": str(out_path),
            # True when no swap was applied: no file was written and
            # output_deck is the input deck (additive, 2026-12-31).
            "nothing_written": nothing_written,
            "dry_run": args.dry_run,
            "mode": args.mode,
            **_budget_keys,
            # FP-015 whole-deck verdict. The key is ALWAYS present —
            # null when COMMANDER_BUILDER_CARD_SCORE is off or the
            # verdict pass failed. Flag-off gating is behavioral, not
            # schematic (see AdviceReport.deck_score for the rationale).
            "deck_score": deck_verdict,
            "max_adds": effective_max_adds,
            "max_cuts": effective_max_cuts,
            "proposal": proposal.to_dict(),
            "iteration_id": iteration_id,
            "log_error": log_error,
            # Sim block. ``sim_run=True`` only when --run-sim AND the
            # sim actually executed (not dry-run, not no-log, has
            # fillers). verdict is the kept/reverted/neutral/pending
            # outcome; sim_report carries the ABResult dict for
            # downstream analysis.
            "sim_run": sim_result_payload is not None or sim_error is not None,
            "sim_verdict": sim_verdict,
            "sim_report": sim_result_payload,
            "sim_error": sim_error,
        }, indent=2))
        return 0

    print()
    # Surface what Claude REQUESTED vs what actually LANDED. The two
    # can differ when adds and cuts are unbalanced -- apply_proposal_
    # to_deck slices both to min() so the deck stays the right size.
    print(f"Adds requested ({len(proposal.adds)}) -> applied ({len(proposal.applied_adds)}):")
    for c in proposal.applied_adds:
        print(f"  + {c}")
    print(f"Cuts requested ({len(proposal.cuts)}) -> applied ({len(proposal.applied_cuts)}):")
    for c in proposal.applied_cuts:
        print(f"  - {c}")
    if proposal.dropped_for_bracket:
        print(f"Dropped for B{args.bracket} (game-changers): "
              f"{len(proposal.dropped_for_bracket)}")
        for c in proposal.dropped_for_bracket:
            print(f"  ! {c}")
    if proposal.dropped_for_protection:
        print(f"Dropped because protected (user-locked): "
              f"{len(proposal.dropped_for_protection)}")
        for c in proposal.dropped_for_protection:
            print(f"  [LOCKED] {c}")
    if proposal.dropped_for_politics:
        # Decision C2 / R2-P09 (2026-08-20). Printed with the shared
        # shield sentence so the CLI, the advisor's skip records and any
        # UI pill all disclose the same refusal in the same words —
        # the guard removing a cut has to be visible, not silent.
        from .staples import POLITICS_SHIELD_REASON
        print(f"Dropped by the politics guard: "
              f"{len(proposal.dropped_for_politics)}")
        print(f"  ({POLITICS_SHIELD_REASON})")
        for c in proposal.dropped_for_politics:
            print(f"  [POLITICS] {c}")
    if proposal.dropped_for_color_identity:
        print(f"Dropped for color identity (off-color): "
              f"{len(proposal.dropped_for_color_identity)}")
        for c in proposal.dropped_for_color_identity:
            print(f"  ! {c}")
    if proposal.dropped_for_unowned:
        print(f"Dropped because not in your collection (--owned-only): "
              f"{len(proposal.dropped_for_unowned)}")
        for c in proposal.dropped_for_unowned:
            print(f"  ! {c}")
    if proposal.dropped_for_balance:
        print(f"Dropped to keep deck size legal "
              f"(adds/cuts unbalanced): {len(proposal.dropped_for_balance)}")
        for c in proposal.dropped_for_balance:
            print(f"  ~ {c}")
    # Pair-drops from apply-time decklist validation. Each entry is a
    # {"cut": ..., "add": ...} dict — the pair was dropped as a unit so
    # the deck stays at a legal 99 mainboard (see apply_proposal_to_deck).
    if proposal.dropped_unmatched_cut:
        print(f"Dropped swap pairs (cut not found in decklist): "
              f"{len(proposal.dropped_unmatched_cut)}")
        for pair in proposal.dropped_unmatched_cut:
            print(f"  ~ -{pair['cut']} / +{pair['add']}")
    if proposal.dropped_duplicate_add:
        print(f"Dropped swap pairs (add already in deck, singleton rule): "
              f"{len(proposal.dropped_duplicate_add)}")
        for pair in proposal.dropped_duplicate_add:
            print(f"  ~ -{pair['cut']} / +{pair['add']}")
    if proposal.dropped_commander_add:
        print(f"Dropped swap pairs (add is the commander): "
              f"{len(proposal.dropped_commander_add)}")
        for pair in proposal.dropped_commander_add:
            print(f"  ~ -{pair['cut']} / +{pair['add']}")
    if getattr(proposal, "dropped_basic_for_spell", None):
        print(f"Dropped swap pairs (a basic land in place of a card that is "
              f"not a land): {len(proposal.dropped_basic_for_spell)}")
        for pair in proposal.dropped_basic_for_spell:
            print(f"  ~ -{pair['cut']} / +{pair['add']}")
    # The owner's guards and the legality guards (a banned card, a name
    # that is no card, a land cut for a spell, ...). Until 2026-12-31
    # these refusals were in the JSON only, so a swap could vanish from
    # the printed summary with no reason given (review F01).
    if getattr(proposal, "dropped_for_user_guard", None):
        print(f"Refused by a guard: {len(proposal.dropped_for_user_guard)}")
        for entry in proposal.dropped_for_user_guard:
            pair = " / ".join(x for x in (
                f"-{entry['cut']}" if entry.get("cut") else "",
                f"+{entry['add']}" if entry.get("add") else "") if x)
            print(_ascii(f"  ! [{entry.get('guard')}] {pair}: {entry.get('reason')}"))
    if getattr(proposal, "guard_not_checked", None):
        print(f"Checks that could not be made: {len(proposal.guard_not_checked)}")
        for entry in proposal.guard_not_checked:
            print(_ascii(f"  ? [{entry.get('guard')}] {entry.get('reason')}"))
    if proposal.padded_count:
        breakdown_str = ", ".join(
            f"{n}x {b}" for b, n in proposal.padded_breakdown.items()
        )
        print(f"Padded with basics: +{proposal.padded_count} ({breakdown_str})")
        print("  WARNING: the source list was short; these basics fill the "
              "gap and the new file records them as BasicsPadded= in its "
              "[metadata].")
    print()
    print(_ascii(f"Rationale: {proposal.rationale}"))
    print()
    if nothing_written:
        print("No swap was applied, so no new deck was written and nothing "
              "was logged.")
    elif args.dry_run:
        print(f"DRY RUN -- would have written: {out_path}")
    else:
        print(f"Wrote: {out_path}")
        if iteration_id is not None:
            initial_verdict = sim_verdict or "pending"
            print(f"Logged iteration #{iteration_id} ({initial_verdict})")
        elif args.no_log:
            print("(skipped knowledge_log per --no-log)")
        elif log_error:
            # Non-fatal: deck is on disk, history just lost this row.
            print(f"WARN: knowledge_log write failed: {log_error}")

        # Sim summary block. Only print when the sim actually ran or
        # was attempted -- silence when --run-sim wasn't passed at all.
        if sim_result_payload is not None or sim_error is not None:
            print()
            if sim_error:
                print(f"A/B sim: {sim_error}")
            else:
                # Scored wins: the pair the verdict below was computed
                # from (``sim_outcomes.scored_wins``), not the stored one.
                from .sim_outcomes import scored_wins

                wa, wb = scored_wins(sim_result_payload)
                games = sim_result_payload.get("games", 0)
                status = sim_result_payload.get("status", "?")
                avg_a = sim_result_payload.get("avg_turns_a", 0)
                avg_b = sim_result_payload.get("avg_turns_b", 0)
                print(f"A/B sim ({status}): old={wa} wins, new={wb} wins "
                      f"({games} games)")
                if avg_a or avg_b:
                    print(f"  avg-turns-to-win: old={avg_a}, new={avg_b}")
                from .sim_outcomes import outcome_lines

                for line in outcome_lines(sim_result_payload):
                    print(f"  {line}")
                from .sim_evidence import caution_lines

                for line in caution_lines(sim_result_payload.get("evidence_caution")):
                    print(f"  {line}")
                from .sim_card_use import REPORT_KEY, card_use_lines

                card_use = sim_result_payload.get(REPORT_KEY)
                for line in card_use_lines(card_use):
                    print(f"  {line}")
                if sim_verdict:
                    shown = (card_use or {}).get("verdict_reported") or sim_verdict
                    if shown != sim_verdict:
                        # Added card never played (sim_card_use): the log
                        # stores 'inconclusive'; say what it means here.
                        print(f"  verdict: not tested (stored as {sim_verdict}; "
                              f"the maths alone said "
                              f"{card_use.get('verdict_before')})")
                    else:
                        print(f"  verdict: {sim_verdict}")
    return 0


# ---------------------------------------------------------------------------
# Batch mode (AGENT_BACKLOG #011) -- iterate over a glob of decks
# ---------------------------------------------------------------------------

def _already_versioned(deck_path: Path) -> bool:
    """Return True when ``<deck_path>``'s next-version sibling already
    exists on disk (e.g. ``v2 [B4].dck`` exists alongside ``[B4].dck``).

    Used by batch mode to skip decks that a prior run already curated,
    so a re-invocation of the same ``--batch`` command resumes cleanly
    instead of redoing API spend on already-done decks. The user can
    force re-curation with ``--force``.
    """
    from .proposer import _bump_version_filename
    next_name = _bump_version_filename(deck_path.name)
    return (deck_path.parent / next_name).exists()


def _earlier_output_of(deck_path: Path) -> Optional[Path]:
    """The unversioned deck ``deck_path`` is a version OF, when that file
    sits beside it; else None.

    ``[USER]*[B4].dck`` matches ``Foo v2 [B4].dck`` as well as ``Foo
    [B4].dck``. ``_already_versioned`` only looks for the NEXT version,
    so a re-run of the same ``--batch`` skipped Foo and curated Foo v2
    into v3, paying the API and Forge again and adding a generation on
    every re-run (2026-12-31, review F12). A versioned file whose base is
    in the same folder is an earlier output and is skipped too. A lone
    ``Foo v2`` with no base beside it is a deck in its own right."""
    from .proposer import _VERSION_BRACKET_RE, _VERSION_NO_BRACKET_RE
    m = _VERSION_BRACKET_RE.match(deck_path.name)
    if m and m.group("ver"):
        base = deck_path.parent / f"{m.group('base')} [B{m.group('bracket')}].dck"
    elif not m:
        m = _VERSION_NO_BRACKET_RE.match(deck_path.name)
        if not (m and m.group("ver")):
            return None
        base = deck_path.parent / f"{m.group('base')}.dck"
    else:
        return None
    return base if base.is_file() else None


def _resolve_batch_glob(pattern: str) -> list[Path]:
    """Expand a batch glob into a sorted list of .dck paths.

    Uses ``glob.glob`` with ``recursive=True`` so users can pass
    ``**/*.dck``-style patterns. Filters to .dck files only (the
    pipeline can't audit anything else) and resolves to absolute
    paths up front so the per-deck argv is unambiguous.

    **Bracket-literal handling**: this project's deck filenames use
    ``[USER]`` and ``[B<N>]`` markers liberally, which collide with
    glob's character-class syntax (``[USER]`` would match a single
    char from {U,S,E,R}, not the literal string). We split the
    pattern on ``*``/``?`` wildcards, escape literal segments via
    ``glob.escape`` so brackets become ``[[]USER[]]`` (glob's
    documented literal-bracket form), then rejoin. The wildcards
    are preserved because they're isolated in odd-indexed split
    pieces.
    """
    import re as _re
    parts = _re.split(r"([*?])", pattern)
    escaped = "".join(
        glob.escape(part) if i % 2 == 0 else part
        for i, part in enumerate(parts)
    )
    matched = [
        Path(p).resolve() for p in glob.glob(escaped, recursive=True)
        if p.lower().endswith(".dck")
    ]
    matched.sort()
    return matched


def _value_taking_flags(parser) -> frozenset[str]:
    """Return every option string of ``parser`` that consumes a
    following value token (``--flag value`` form).

    Derived from ``parser._actions`` instead of a hardcoded list so a
    newly added flag can never silently rot the batch argv rewriter
    (the original hardcode-free motivation: ``_build_per_deck_argv``
    must know which flags take values to avoid mistaking a flag's
    VALUE for the deck positional). ``_actions`` is argparse's
    stable-in-practice internal — every action added via
    ``add_argument`` lands there with its ``option_strings`` and
    ``nargs`` intact.

    ``nargs == 0`` covers store_true/store_false/count/help — flags
    that consume NO value. Everything else (nargs None = exactly one
    value, and any explicit nargs) consumes at least the next token,
    which is all the rewriter needs to know.
    """
    flags: set[str] = set()
    for action in parser._actions:
        if not action.option_strings:
            continue  # positional (deck_path) — not a flag
        if action.nargs == 0:
            continue  # store_true-style: no value token follows
        flags.update(action.option_strings)
    return frozenset(flags)


def _build_per_deck_argv(
    deck_path: Path, batch_argv: list[str], value_flags: frozenset[str],
) -> list[str]:
    """Construct the argv for a single-deck recursive call by stripping
    batch-only flags from the batch invocation and substituting the
    resolved deck path.

    Strips: ``--batch <glob>`` (and its value), ``--force``. Leaves
    every other flag intact (--bracket, --mode, --run-sim, --max-adds,
    --max-cuts, --source, --model, --dry-run, --no-log, --db-path,
    --protect*, --sim-*).

    ``value_flags`` (from :func:`_value_taking_flags`) makes the walk
    flag-AWARE: when a flag that takes a value appears in the
    ``--flag value`` two-token form, the value token is copied through
    verbatim rather than being considered as a positional candidate.
    Without this, flag values that happen to end in ``.dck`` — e.g.
    ``--sim-fillers "PodA.dck,PodB.dck"`` (the documented value shape)
    or ``--protect-from list.dck`` — were stripped as "the positional
    deck token", leaving a dangling flag that argparse then fed the
    NEXT unrelated token (or errored on).
    """
    out: list[str] = []
    i = 0
    saw_positional = False
    while i < len(batch_argv):
        tok = batch_argv[i]
        if tok == "--batch":
            i += 2  # skip the flag + its value
            continue
        if tok.startswith("--batch="):
            i += 1
            continue
        if tok == "--force":
            i += 1
            continue
        if tok.startswith("-") and tok != "-":
            # Flag token. The '--flag=value' one-token form carries its
            # value inline, so copying the single token is always safe.
            # The '--flag value' two-token form must copy BOTH tokens
            # here so the value is never examined by the positional
            # check below (a value ending in .dck is NOT the deck).
            out.append(tok)
            if "=" not in tok and tok in value_flags and i + 1 < len(batch_argv):
                out.append(batch_argv[i + 1])
                i += 2
                continue
            i += 1
            continue
        # Non-flag token: the batch invocation's own positional? In
        # batch mode the user shouldn't have passed one (we validated
        # above), but defensively skip the first .dck-looking token.
        if not saw_positional and tok.lower().endswith(".dck"):
            saw_positional = True
            i += 1
            continue
        out.append(tok)
        i += 1
    # Prepend the resolved per-deck path as the positional.
    return [str(deck_path), *out]


# Thread-local stdout router for batch-mode parallel dispatch.
# ``contextlib.redirect_stdout`` patches the PROCESS-GLOBAL sys.stdout
# which races catastrophically across worker threads (workers stomp
# each other's writes, NDJSON output gets corrupted). We swap sys.stdout
# once at the top of _run_batch with this proxy that dispatches each
# ``write`` / ``flush`` to a per-thread buffer if one is set,
# otherwise to the original stdout. Workers set the buffer just
# before calling auto_curate_main and clear it after — same shape as
# redirect_stdout but thread-safe.
_BATCH_THREAD_LOCAL = __import__("threading").local()


class _ThreadLocalStdoutProxy:
    """sys.stdout proxy that dispatches to a per-thread buffer when set.

    ``attr`` names the thread-local slot to consult, so the same class
    doubles as the sys.stderr proxy (slot "errbuf") — parallel workers
    need stderr captured per-thread too, because argparse writes its
    parse-error message to stderr before raising SystemExit and the
    per-deck failure record wants that message.
    """

    def __init__(self, default, attr: str = "buf"):
        self._default = default
        self._attr = attr

    def _target(self):
        return getattr(_BATCH_THREAD_LOCAL, self._attr, None) or self._default

    def write(self, s):
        return self._target().write(s)

    def flush(self):
        return self._target().flush()

    def __getattr__(self, name):
        return getattr(self._target(), name)


def _process_one_deck(
    deck_path: Path, batch_argv: list[str], force: bool,
    value_flags: frozenset[str],
) -> dict:
    """Run the per-deck pipeline once and return the NDJSON record.

    Capture strategy depends on whether a per-thread buffer is in
    scope (set by the parallel dispatcher) — falls back to in-process
    ``contextlib.redirect_stdout`` for the sequential path where
    sys.stdout isn't proxied. Both paths produce the same record
    shape, so callers don't care which was used.

    ``value_flags`` comes from :func:`_value_taking_flags` on the batch
    parser and is threaded through to :func:`_build_per_deck_argv` so
    the argv rewrite is flag-aware.

    Returns one of three record shapes:
      ``{deck, status: 'skipped', reason}`` — already-versioned and
        --force not passed.
      ``{deck, status: 'ok'|'failed', rc, result}`` — pipeline ran;
        ``result`` is the per-deck JSON payload parsed back from stdout.
      ``{deck, status: 'error', rc: None, exception}`` — pipeline
        raised; one bad deck doesn't kill the rest of the batch.
    """
    import contextlib as _ctx
    import io as _io
    import sys as _sys

    if not force and _already_versioned(deck_path):
        return {
            "deck": str(deck_path),
            "status": "skipped",
            "reason": "already-versioned (use --force to re-curate)",
        }
    earlier_of = None if force else _earlier_output_of(deck_path)
    if earlier_of is not None:
        return {
            "deck": str(deck_path),
            "status": "skipped",
            "reason": (f"a version of {earlier_of.name}, which is in the "
                       f"same folder (use --force to curate it anyway)"),
        }

    per_deck_argv = _build_per_deck_argv(deck_path, batch_argv, value_flags)
    buf = _io.StringIO()
    # stderr is captured alongside stdout so that when argparse rejects
    # a per-deck argv (it prints the error to stderr, then raises
    # SystemExit) the failure record can carry the actual message.
    errbuf = _io.StringIO()
    is_thread_local_stdout = isinstance(_sys.stdout, _ThreadLocalStdoutProxy)
    try:
        if is_thread_local_stdout:
            # Parallel path: set this thread's per-thread buffers so
            # the proxies route writes here. ``auto_curate_main``'s
            # print() calls land in ``buf``, isolated from sibling
            # workers' writes; stderr writes land in ``errbuf``.
            _BATCH_THREAD_LOCAL.buf = buf
            _BATCH_THREAD_LOCAL.errbuf = errbuf
            try:
                rc = auto_curate_main(per_deck_argv)
            finally:
                _BATCH_THREAD_LOCAL.buf = None
                _BATCH_THREAD_LOCAL.errbuf = None
        else:
            # Sequential path: redirect_* is safe (single thread).
            with _ctx.redirect_stdout(buf), _ctx.redirect_stderr(errbuf):
                rc = auto_curate_main(per_deck_argv)
    except SystemExit as exc:
        # argparse errors exit via SystemExit, which inherits
        # BaseException — the ``except Exception`` isolation clause
        # below never sees it, so pre-fix one deck's parse error
        # aborted the entire overnight batch. Convert it to a recorded
        # per-deck failure like any other error. Deliberately narrow:
        # KeyboardInterrupt (also BaseException) must still propagate
        # so Ctrl-C actually stops the batch.
        #
        # code 0 / None is a SUCCESSFUL exit (e.g. ``--help`` sneaking
        # into the per-deck argv makes argparse print usage and raise
        # SystemExit(0)) — recording it as status "error" made the
        # batch summary count a clean exit as a failure. Record it as
        # "ok" with rc 0 and a note; ``_tally`` reads status "ok" as
        # succeeded, everything else (bar "skipped") as failed.
        if exc.code in (0, None):
            return {
                "deck": str(deck_path),
                "status": "ok",
                "rc": 0,
                "result": {},
                "note": "pipeline exited early via SystemExit(0) "
                        "(e.g. --help); no per-deck JSON payload",
            }
        # Trim the embedded stderr to a cap: the full text is already
        # replayed verbatim to the real stderr in the ``finally`` block
        # below, so the record only needs enough to identify the error
        # without bloating the NDJSON stream.
        err_text = errbuf.getvalue().strip()
        if len(err_text) > 1000:
            # Keep the TAIL as well as the head (2026-09-03): argparse
            # prints usage first and the actual "error: unrecognized
            # arguments: ..." line LAST, so a head-only cut dropped the
            # one line that identifies the failure once the usage text
            # grew past the cap (it did, with the round-3 flags).
            err_text = (err_text[:650] + " ...[truncated; full text on stderr]... "
                        + err_text[-300:])
        return {
            "deck": str(deck_path),
            "status": "error",
            "rc": None,
            "exception": (
                f"SystemExit(code={exc.code})"
                + (f": {err_text}" if err_text else "")
            ),
        }
    except Exception as exc:  # noqa: BLE001 -- per-deck isolation
        return {
            "deck": str(deck_path),
            "status": "error",
            "rc": None,
            "exception": f"{type(exc).__name__}: {exc}",
        }
    finally:
        # Replay captured stderr onto the real stream so warnings the
        # pipeline emitted stay visible — the capture exists only so a
        # SystemExit record can include argparse's message, not to
        # swallow diagnostics. By the time this runs, the sequential
        # redirect has exited and the parallel thread-local slot is
        # cleared, so ``_sys.stderr`` resolves to the real stream.
        _captured_err = errbuf.getvalue()
        if _captured_err:
            _sys.stderr.write(_captured_err)
            _sys.stderr.flush()

    raw = buf.getvalue().strip()
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        payload = {"raw_stdout": raw}
    return {
        "deck": str(deck_path),
        "status": "ok" if rc == 0 else "failed",
        "rc": rc,
        "result": payload,
    }


def _run_batch(args, parser, batch_argv: list[str]) -> int:
    """Iterate ``args.batch`` glob, run auto_curate_main per deck.

    JSON output is forced on so the run produces an NDJSON stream
    (one JSON object per line) plus a final ``batch_summary`` record.
    Per-deck failures are caught and recorded; one bad deck doesn't
    abort the rest.

    ``args.parallelism > 1`` dispatches per-deck work to a
    ThreadPoolExecutor. The 2026-05-19 feasibility spike
    (scripts/experiments/_spike_concurrent_forge.py) confirmed two Forge JVMs
    co-exist in the same install cwd with zero lock contention, so no
    cwd isolation is required. Per-thread stdout writes are
    serialized through a Lock so the NDJSON stream stays parseable
    even when records complete concurrently. Record order in the
    output reflects completion order, NOT glob order — downstream
    consumers should treat the stream as a multiset, not a sequence.

    Returns 0 when at least one deck succeeded (or all skipped);
    2 only when EVERY processed deck failed.
    """
    paths = _resolve_batch_glob(args.batch)
    if not paths:
        print(json.dumps({
            "batch_summary": {
                "glob": args.batch,
                "matched": 0,
                "error": "no .dck files matched",
            },
        }))
        return 2

    # Force --json on for the per-deck calls so we capture structured
    # output. If the user already passed --json, this is a no-op.
    if "--json" not in batch_argv:
        batch_argv = [*batch_argv, "--json"]

    parallelism = max(1, int(getattr(args, "parallelism", 1) or 1))

    # UX hint: when --batch resolves to >1 deck AND --run-sim is on AND
    # parallelism is the default 1, suggest bumping. Sequential Forge
    # sims dominate wall time on multi-deck overnight runs; the spike
    # showed 2-way parallelism cuts ~41% wall time with no contention.
    # One-line stderr note; no behavior change.
    if (
        len(paths) > 1
        and getattr(args, "run_sim", False)
        and parallelism == 1
    ):
        print(
            f"[batch] tip: {len(paths)} decks queued with --run-sim and "
            f"--parallelism 1. Pass --parallelism 2 (or higher) to halve "
            f"wall time - Forge JVMs co-exist safely (verified via "
            f"2026-05-19 feasibility spike).",
            file=sys.stderr,
            flush=True,
        )

    # Derive the value-taking flag set ONCE from the live parser (the
    # same object that parsed the batch argv) so the per-deck argv
    # rewrite can't mistake a flag's value for the deck positional.
    # Deriving here — rather than hardcoding flag names inside
    # _build_per_deck_argv — means a future add_argument() call is
    # automatically covered.
    value_flags = _value_taking_flags(parser)

    n_skipped = 0
    n_failed = 0
    n_succeeded = 0

    def _tally(record: dict) -> None:
        nonlocal n_skipped, n_failed, n_succeeded
        status = record.get("status")
        if status == "skipped":
            n_skipped += 1
        elif status == "ok":
            n_succeeded += 1
        else:  # failed, error
            n_failed += 1

    if parallelism == 1:
        # Sequential fast path — preserves the pre-2026-05-19 NDJSON
        # ordering contract (records emit in glob order) for users
        # who haven't opted into parallelism.
        for deck_path in paths:
            record = _process_one_deck(
                deck_path, batch_argv, args.force, value_flags,
            )
            _tally(record)
            print(json.dumps(record), flush=True)
    else:
        import concurrent.futures as _cf
        import sys as _sys
        import threading as _threading

        emit_lock = _threading.Lock()
        # Capture the REAL stdout (before the proxy swap) so the
        # batch coordinator can emit NDJSON records that bypass the
        # per-thread routing. Without this, our own _emit() writes
        # would land in a worker's thread-local buffer if a worker
        # accidentally ran on the coordinator thread.
        real_stdout = _sys.stdout
        real_stderr = _sys.stderr

        def _emit(record: dict) -> None:
            with emit_lock:
                real_stdout.write(json.dumps(record) + "\n")
                real_stdout.flush()

        # Install the thread-local stdout/stderr proxies for the
        # duration of the pool. Workers will set _BATCH_THREAD_LOCAL
        # .buf / .errbuf inside _process_one_deck so their
        # auto_curate_main writes land in per-thread buffers instead
        # of corrupting each other. stderr is proxied for the same
        # reason stdout is, plus one more: argparse writes its
        # parse-error message to stderr right before raising
        # SystemExit, and the per-deck failure record includes that
        # message — only possible when the worker's stderr is
        # per-thread capturable.
        _sys.stdout = _ThreadLocalStdoutProxy(real_stdout)
        _sys.stderr = _ThreadLocalStdoutProxy(real_stderr, attr="errbuf")
        try:
            # ThreadPoolExecutor over the deck paths. Workers block on
            # the Forge subprocess (when --run-sim is on) and on the
            # Anthropic API (when the curator runs); both are IO-bound
            # so threads are the right tool. max_workers is capped at
            # len(paths) to avoid spinning up idle workers for tiny
            # batches.
            with _cf.ThreadPoolExecutor(
                max_workers=min(parallelism, len(paths)),
            ) as pool:
                futures = [
                    pool.submit(
                        _process_one_deck, deck_path, batch_argv, args.force,
                        value_flags,
                    )
                    for deck_path in paths
                ]
                for fut in _cf.as_completed(futures):
                    record = fut.result()
                    _tally(record)
                    _emit(record)
        finally:
            _sys.stdout = real_stdout
            _sys.stderr = real_stderr

    summary = {
        "batch_summary": {
            "glob": args.batch,
            "matched": len(paths),
            "succeeded": n_succeeded,
            "skipped": n_skipped,
            "failed": n_failed,
            "parallelism": parallelism,
        },
    }
    print(json.dumps(summary), flush=True)

    # Non-zero exit iff EVERYTHING failed (with no successes); a
    # mixed batch returns 0 since the per-deck records carry the
    # individual failure info.
    if n_failed > 0 and n_succeeded == 0:
        return 2
    return 0


# ---------------------------------------------------------------------------
# Forge A/B-sim integration -- closes the loop the project's mission
# statement rests on. The advisor + curator produce a proposed deck;
# without empirically validating that the new deck wins MORE games than
# the old one, the recommendations are just untested suggestions. This
# block wires ``commander-auto-curate --run-sim`` into ``run_ab_sim
# ulation`` so each iteration row lands with a real verdict + win rates
# attached, not a permanent ``verdict='pending'``.


# A/B sim + knowledge_log writer helpers live in ``_proposer_sim`` so
# the orchestrator stays focused. Re-exported here for back-compat
# with existing tests that import _verdict_from_ab, _pick_filler_decks,
# etc. directly from ``commander_builder.proposer``.
from ._proposer_sim import (  # noqa: E402
    _DEFAULT_SIM_MARGIN,
    _ab_to_iteration_fields,
    _log_auto_curate_iteration,
    _pick_filler_decks,
    _run_sim_and_record,
    _verdict_from_ab,
)
