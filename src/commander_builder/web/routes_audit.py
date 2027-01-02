"""Audit + advise routes for the commander-builder web layer.

Three routes live here, all variations on "run the improvement
advisor and project its output for the UI":

- ``GET /api/audit`` — synchronous full-report endpoint. Returns
  the proposed deck text + the added/removed payload in one
  response. Blocks for ~6-8s on the Claude path.
- ``GET /api/audit/stream`` — SSE variant emitting phase events
  (diagnosis → manabase → primary → complete) so the UI can
  render progressive results. Same query params + final payload
  shape as the sync endpoint.
- ``GET /api/advise`` — lightweight variant returning just the
  ``suggested_adds`` projection. Used by the dashboard panel
  when it wants advice without the full proposed-deck assembly.

The blueprint is built via ``make_audit_blueprint(deck_dir)`` so
it closes over the deck directory the app was started with.
Tests can mock ``commander_builder.improvement_advisor.advise``
or ``_advise_steps`` to drive the routes offline.

Extracted from ``web/app.py`` as part of the 2026-05-13 blueprint
refactor (tier-3 issue #3.1).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from flask import Blueprint, Response, jsonify, request, stream_with_context

# BYO-key handling (2026-07-19 rework): the per-request Anthropic key is
# threaded EXPLICITLY through ``advise(..., api_key=...)`` down to the
# Anthropic client constructor. The old approach staged the key in the
# process-global ``os.environ`` (with a lock + restore-in-finally), which
# (a) serialized all Claude requests behind one env window, and (b) was
# one missed code path away from concurrent requests reading each other's
# keys or wiping one mid-API-call. The web layer must NEVER write
# per-request secrets into ``os.environ``.

from ..dck_utils import read_deck_text
from ..edhrec_client import fetch_salt_list
from ._helpers import (
    _apply_swaps_to_dck,
    _bracket_from_filename,
    _build_suggested_adds,
    _match_pct_from_evidence,
    _pad_main_to_target,
    _resolve_deck_path,
    audit_pricing_fields,
    project_average_deck_preview,
    project_salt_warning,
    read_protected_cards,
)


# Human-readable backend names for warning text — underscore IDs
# read awkwardly in user-facing prose ("bracket_peers backend fell
# back" → "Bracket-peers backend fell back").
_SOURCE_LABEL = {
    "heuristic": "EDHREC heuristic",
    "claude": "Claude analyst",
    "bracket_peers": "Bracket-peers",
}

# Valid ``?mode=`` values for the adaptive change budget (mirrors the
# commander-auto-curate --mode choices; "keep" is auto-resolved only,
# never requested directly). Client-side mirror: app.js
# _AUDIT_MODE_OPTIONS.
_AUDIT_MODE_OPTIONS = frozenset(
    {"polish", "overhaul", "free", "rebuild", "auto"},
)


def _resolve_byo_key(header_value: str) -> str:
    """Resolve the effective BYO Anthropic key for an audit request.

    Single source of truth, in precedence order (FP-011 unification):
      1. ``X-Anthropic-API-Key`` request header — an ephemeral per-request
         override (rarely used now the Settings panel exists).
      2. ``config.json``'s ``anthropic_api_key`` — what the Settings panel
         writes; the durable per-user key.
    Returns ``""`` when neither is set, in which case the caller passes
    ``api_key=None`` to the advisor so a deployment-level
    ``ANTHROPIC_API_KEY`` (credentials file / container secret) still
    applies. The resolved key is only ever threaded as an explicit
    parameter — never written into ``os.environ`` (see module docstring
    note on the 2026-07-19 BYO-key rework).
    """
    header_value = (header_value or "").strip()
    if header_value:
        # Validate the header against the same key-shape regex the
        # Settings PUT path enforces. A garbage value would otherwise be
        # staged into os.environ and surface (possibly echoed back in an
        # SDK error message) instead of failing cleanly to the fallback.
        try:
            from .. import config_store
            if config_store._ANTHROPIC_KEY_RE.match(header_value):
                return header_value
        except Exception:  # noqa: BLE001 — config must never break an audit
            pass
        return ""
    try:
        from .. import config_store
        return (config_store.load_config().get("anthropic_api_key") or "").strip()
    except Exception:  # noqa: BLE001 — config must never break an audit
        return ""


# Empty shape for deck_health when computation fails entirely. The UI
# renders tiles based on key presence; missing keys would crash the
# renderer, so we always ship the full structure even on failure.
_EMPTY_DECK_HEALTH = {
    "mdfc": {"count": 0, "cards": []},
    "spell_density": {
        "non_permanent_count": 0,
        "total_main_count": 0,
        "ratio": None,
    },
    "mana_sinks": {"count": 0, "cards": []},
    "wincon_protection": {"count": 0, "cards": []},
    "self_mill": {"count": 0, "cards": []},
    # Win routes (FP-020): None is the "unavailable" shape, as for
    # consistency below.
    "win_routes": None,
    "role_targets": {"roles": {}, "under_built": []},
    # Consistency's unavailable shape IS None (the outage contract, same
    # as spell_density/mana_sinks when their lookups fail) -- the UI
    # renders an explicit "unavailable" tile for it.
    "consistency": None,
}


def _count_main_lines(deck_text: str) -> int:
    """Sum quantity prefixes across the [Main] section.

    Counts what's ACTUALLY in the deck text, not derived from
    recommendation list lengths. The pre-fix headline math was
    ``kept + len(added_payload) + padded_count`` which counted
    every recommendation including the ones that balancing /
    protection / bracket-cap dropped -- producing a misleading
    main_count (e.g. 143 on a deck whose proposed_text was 99
    cards). This helper walks proposed_text once and sums the
    qty prefixes the way Forge actually parses them.

    Thin wrapper over ``dck_utils.count_main_cards``.
    """
    from ..dck_utils import count_main_cards
    return count_main_cards(deck_text)


def _compute_deck_health_safe(deck_text: str) -> dict:
    """Wrap ``deck_health.compute_deck_health`` so a Scryfall outage
    or unexpected parse failure doesn't take down the whole audit
    response. Returns the empty-shape dict on any exception."""
    try:
        from ..deck_health import compute_deck_health
        return compute_deck_health(deck_text)
    except Exception:  # noqa: BLE001 -- defensive at the route layer
        return dict(_EMPTY_DECK_HEALTH)


# Failure shape for the health grade. 'N/A' (never 'F') mirrors
# compute_health_grade's own all-unavailable contract: a route-layer
# exception is an availability problem, not a deck-construction one.
_EMPTY_HEALTH_GRADE = {
    "grade": "N/A", "score": None, "reasons": [], "components": {},
}


def _compute_health_grade_safe(deck_text: str, health_signals: dict) -> dict:
    """Wrap ``deck_health.compute_health_grade`` so grade aggregation
    can never take down the audit. Reuses the already-computed
    ``deck_health`` signals dict (avoids a second Scryfall walk for
    the signal-derived components)."""
    try:
        from ..deck_health import compute_health_grade
        return compute_health_grade(deck_text, health=health_signals)
    except Exception:  # noqa: BLE001 -- defensive at the route layer
        return dict(_EMPTY_HEALTH_GRADE)


_EMPTY_COMBO_ASSESSMENT = {
    "combos": [], "recommended_bracket": 1, "violations": [],
    "within_bracket": True,
}


def _assess_combos_safe(deck_text: str, bracket: int) -> dict:
    """Wrap ``combo_detection.assess_deck_brackets`` so a combo-DB read or
    parse failure can't take down the audit. Surfaces detected infinite/win
    combos and whether they push the deck above its declared bracket."""
    try:
        from ..combo_detection import assess_deck_brackets
        return assess_deck_brackets(deck_text, bracket)
    except Exception:  # noqa: BLE001 -- defensive at the route layer
        return dict(_EMPTY_COMBO_ASSESSMENT)


def _fallback_warning(
    requested: str,
    actual_source: str,
    fallback_reason,
    byo_key: str,
) -> "str | None":
    """The fall-back warning shared by both audit endpoints.

    advise() silently degrades to the EDHREC heuristic when the
    requested backend can't run (no Claude key, no bracket peers, a
    network blip). Three branches, in priority order, tell the user
    exactly why so they can fix it or accept the degraded source:
      1. a concrete fallback_reason from advise()
      2. the specific "no API key" guidance (claude requested, no key
         anywhere) — this branch was MISSING on the SSE path before
         the two endpoints were unified here
      3. a generic "requested but unavailable" message
    Returns None when the effective source matches what was requested.
    """
    if actual_source == requested:
        return None
    requested_label = _SOURCE_LABEL.get(requested, requested)
    if fallback_reason:
        return (
            f"{requested_label} fell back to EDHREC heuristic. "
            f"Reason: {fallback_reason}"
        )
    if (requested == "claude"
            and not byo_key
            and not os.environ.get("ANTHROPIC_API_KEY")):
        return (
            "Claude analyst was requested but no API key was provided. "
            "Open Settings and set your Anthropic API key (sk-ant-…), "
            "then try again."
        )
    return (
        f"{requested_label} was requested but unavailable - "
        "falling back to EDHREC heuristic."
    )


def _guard_recommendations(original: str, recommendations, bracket):
    """Run ``user_guards.filter_swaps`` over the recommendations' adds and
    cuts and return ``(recs_to_apply, refusals, not_checked, error)``.

    ``recs_to_apply`` holds the accepted adds and cuts in the guard's own
    pair order (the writer pairs by position) plus the adds the advisor
    holds back, which the writer lists and does not apply. When the guard
    step itself fails nothing is applied and ``error`` says why: a page
    that cannot check a swap must not write it.
    """
    from types import SimpleNamespace

    from .._advisor_filters import hold_reason
    from ..bracket_audit import offline_game_changers
    from ..user_guards import filter_swaps
    recs = list(recommendations or [])
    held = [r for r in recs if r.action == "add" and hold_reason(r)]
    adds = [r.card for r in recs if r.action == "add" and not hold_reason(r)]
    cuts = [r.card for r in recs if r.action == "cut"]
    if not adds and not cuts:
        return held, [], [], None
    try:
        with offline_game_changers():
            guarded = filter_swaps(
                original, adds, cuts,
                bracket=int(bracket) if bracket else 5,
                protected=read_protected_cards(original),
                # Lenient about an add this machine has no snapshot of,
                # as the deck writer is: the manabase lands come through
                # here (``user_guards.default_is_land``).
                unknown_add_may_be_land=True,
                # The advisor already resolved every name it recommends.
                network=True,
            )
    except Exception as exc:  # noqa: BLE001 - fail closed, and say so
        return held, [], [], f"{type(exc).__name__}: {exc}"
    to_apply = ([SimpleNamespace(card=a, action="add", evidence=None)
                 for a in guarded.adds]
                + [SimpleNamespace(card=c, action="cut", evidence=None)
                   for c in guarded.cuts]
                + held)
    refusals = [r.to_dict() for r in guarded.refusals]
    notes = [n.to_dict() if hasattr(n, "to_dict") else {"reason": str(n)}
             for n in guarded.not_checked]
    return to_apply, refusals, notes, None


def _build_audit_payload(
    report,
    *,
    original: str,
    deck_id,
    bracket: int,
    requested: str,
    byo_key: str,
    mode: "str | None" = None,
) -> dict:
    """Assemble the full audit response shared by the sync ``/api/audit``
    endpoint and the SSE ``/api/audit/stream`` ``complete`` event.

    Single source of truth for proposed-text assembly, pricing, salt
    annotations, and the fall-back warning. The two endpoints used to
    carry near-identical copies of this (~160 lines each) that had
    drifted: the stream path omitted the "no API key" warning branch and
    mis-named the diagnosis field ``rationale`` (the UI reads
    ``diagnosis`` on both paths, so the streamed diagnosis never
    rendered). Both bugs are fixed by routing both endpoints through here.

    ``mode`` (optional, validated at the endpoints): adaptive change
    budget. When set, the report's recommendations are capped to the
    tier's add/cut budget before proposed-text assembly; ``"auto"``
    resolves the tier from the deck's health score (the same one the
    payload's ``health_grade`` carries). ``None`` (default) = no
    capping — payload lists identical to previous behavior.
    """
    # Health signals + grade, computed up front (pure functions of the
    # original text) so the adaptive-budget resolution below and the
    # payload's health_grade/suggested_mode fields share one reading.
    health_signals = _compute_deck_health_safe(original)
    health_grade = _compute_health_grade_safe(original, health_signals)
    from ..change_budget import suggested_mode_payload
    suggested_mode = suggested_mode_payload(health_grade.get("score"))
    # FP-015 verdict pass (flag-gated, fail-quiet). Living HERE — not in
    # the endpoints — keeps the sync and SSE payloads identical (the
    # 2026-06 warning-asymmetry lesson). When COMMANDER_BUILDER_CARD_SCORE
    # is on, the report gains deck_score/bubble_cards and its
    # recommendations are trimmed to the change budget BEFORE
    # proposed-text assembly, so the applied swaps, pricing, and payload
    # lists all reflect the trimmed set. Any failure (network, cache)
    # leaves the report exactly as advise() produced it.
    try:
        from ..card_score import is_enabled as _card_score_on
        if _card_score_on():
            from .. import bubble_analysis as _bubble
            _corpus = None
            if getattr(report, "commander_names", None):
                _corpus = _bubble.build_reference_corpus(
                    " // ".join(report.commander_names), bracket=bracket,
                )
            report = _bubble.apply_verdict_to_report(
                report, deck_text=original, corpus=_corpus,
                bracket=bracket,
            )
    except Exception:  # noqa: BLE001 — the audit must render regardless
        pass
    # Adaptive change budget: cap the recommendation lists to the
    # requested tier BEFORE proposed-text assembly so the applied
    # swaps, pricing, and payload lists all reflect the budgeted set
    # (the same ordering contract as the FP-015 verdict trim above).
    # "auto" uses the health-derived suggestion computed up top.
    applied_mode = None
    if mode:
        try:
            from ..change_budget import TIER_CAPS, trim_recommendations
            applied_mode = (
                suggested_mode["mode"] if mode == "auto" else mode
            )
            _max_adds, _max_cuts = TIER_CAPS[applied_mode]
            report.recommendations = trim_recommendations(
                report.recommendations, _max_adds, _max_cuts,
            )
        except Exception:  # noqa: BLE001 — the audit must render regardless
            applied_mode = None
    # 60% rule: both trims above keep popular adds, and the payload's
    # ``popular_missing`` is read against the list AS TRIMMED, so
    # ``in_recommendations`` always matches ``added`` below.
    try:
        from ..popular_missing import reconcile_with_recommendations
        popular_missing = reconcile_with_recommendations(
            getattr(report, "popular_missing", []) or [],
            report.recommendations,
            reason="trimmed by the change budget",
        )
    except Exception:  # noqa: BLE001 — the audit must render regardless
        popular_missing = list(getattr(report, "popular_missing", []) or [])
    # ``is_land``: a basic land is not put in a spell's place
    # (2026-12-28, see ``_apply_swaps_to_dck``); the refused pairs are in
    # the payload as ``basic_for_spell_refused``.
    from ..user_guards import default_is_land
    swap_drops: dict = {}
    # THE OWNER'S GUARDS (2027-01-01). The proposed deck on this page was
    # written from the recommendations with none of ``user_guards`` run:
    # the propose loop and the swap-list script refused a swap that broke
    # a category floor, cut a protected card or brought in a banned or
    # unverifiable card, and this page applied it. Same call, same
    # guards, before the writer. Refusals and "not checked" notes are in
    # the payload (``guard_refusals`` / ``guard_not_checked``).
    recs_to_apply, guard_refusals, guard_not_checked, guard_error = (
        _guard_recommendations(original, report.recommendations, bracket))
    proposed_text, added, removed, kept = _apply_swaps_to_dck(
        original, recs_to_apply, drop_report=swap_drops,
        is_land=default_is_land,
    )
    held_reasons = {str(h.get("add", "")).lower(): h.get("reason")
                    for h in swap_drops.get("held_adds", [])}
    # Pad sub-100 source decks with basics mirroring the deck's color
    # distribution so Forge will load the proposed deck; ``kept`` stays
    # truthful and ``padded_count`` is surfaced separately. The padder
    # reads its target off the deck's own [Commander] section (99 for
    # a single commander, 98 for partners).
    post_swap_main = kept + len(added)
    proposed_text, padded_count, padded_breakdown = _pad_main_to_target(
        proposed_text, post_swap_main,
    )
    # 2026-12-27: the text carries its own record of the padding
    # (``BasicsPadded=`` in [metadata], ``basic_padding``), so a deck
    # saved from this preview still says so later. Nothing is refused
    # here: this is a preview, and the page shows the padded count.
    if padded_count:
        from ..basic_padding import stamp_record
        proposed_text = stamp_record(proposed_text, padded_count, padded_breakdown)
    # Totals + delta + the unpriced cards on each side (2026-09-09).
    pricing_fields = audit_pricing_fields(original, proposed_text)
    # EDHREC salt list once per audit (cached 7 days). Best-effort:
    # empty dict on fetch failure → no salt annotations, no warning.
    try:
        salt_map = fetch_salt_list()
    except Exception:  # noqa: BLE001
        salt_map = {}
    # Surface ALL recommendations, not just those that landed in
    # proposed_text after adds==cuts balancing; ``applied`` flags which
    # are in the Forge-ready text vs loose suggestions. (Live-audit
    # 2026-05-14: the cut-gate emits zero cuts on sparse EDHREC data,
    # which previously dropped every add silently.)
    applied_add_set = {n.lower() for n in added}
    applied_cut_set = {n.lower() for n in removed}
    added_payload = [
        {
            "card": rec.card,
            "rationale": rec.reason or "",
            "match_pct": _match_pct_from_evidence(rec.evidence),
            "price_usd": (rec.evidence or {}).get("price_usd"),
            "name_known": getattr(rec, "name_known", True),
            "source": (rec.evidence or {}).get("source"),
            "applied": rec.card.lower() in applied_add_set,
            # Why a recommended add is not in the proposed deck, when the
            # advisor held it back (a popular land). Additive key.
            "unapplied_reason": held_reasons.get(rec.card.lower()),
            "salt": salt_map.get(rec.card.lower()),
            # Ownership flag from the collection filter: True/False
            # when a collection is registered (flag mode annotates
            # every add), absent → None when the feature isn't in use.
            # The UI renders a "not owned" badge only on explicit
            # False, so legacy/no-collection payloads render unchanged.
            "owned": (rec.evidence or {}).get("owned"),
        }
        for rec in report.recommendations
        if rec.action == "add"
    ]
    removed_payload = [
        {
            "card": rec.card,
            "rationale": rec.reason or "",
            "name_known": getattr(rec, "name_known", True),
            "applied": rec.card.lower() in applied_cut_set,
            "salt": salt_map.get(rec.card.lower()),
        }
        for rec in report.recommendations
        if rec.action == "cut"
    ]
    unknown_card_count = sum(
        1 for entry in added_payload + removed_payload
        if entry["name_known"] is False
    )
    actual_source = getattr(report, "source", "heuristic")
    fallback_reason = getattr(report, "fallback_reason", None)
    warning = _fallback_warning(
        requested, actual_source, fallback_reason, byo_key,
    )
    # health_signals / health_grade were computed at the top of this
    # function (one reading shared with the suggested-mode resolution).
    return {
        "deck": deck_id,
        "bracket": bracket,
        "proposed_text": proposed_text,
        "added": added_payload,
        "removed": removed_payload,
        "kept_count": kept,
        # Count quantity-prefixed [Main] lines directly so the headline
        # matches what Forge will load (not derived from rec-list sizes).
        "main_count": _count_main_lines(proposed_text),
        "diagnosis": getattr(report.diagnosis, "pattern_summary", "") or "",
        "weakness_signals": list(
            getattr(report.diagnosis, "weakness_signals", []) or []
        ),
        "source": actual_source,
        # Older clients read ``requested_llm``; newer read
        # ``requested_source``. Both populated for transition.
        "requested_llm": requested,
        "requested_source": requested,
        "warning": warning,
        "basics_padded": padded_count,
        "basic_for_spell_refused": list(
            swap_drops.get("dropped_basic_for_spell", [])),
        "basics_padded_breakdown": padded_breakdown,
        # Swaps the owner's guards refused before the proposed deck was
        # written ({guard, add, cut, reason}), the checks that could not
        # be made, adds recommended but held back, and the guard step's
        # own failure (then no swap is applied). Additive keys.
        "guard_refusals": guard_refusals,
        "guard_not_checked": guard_not_checked,
        "held_adds": list(swap_drops.get("held_adds", [])),
        "guard_error": guard_error,
        "unknown_card_count": unknown_card_count,
        "skipped_for_saturation": list(
            getattr(report, "skipped_for_saturation", []) or []
        ),
        # Adds hidden by owned-only mode — same disclosure contract as
        # skipped_for_saturation (a short list must read as filtered,
        # not as "the advisor found nothing").
        "skipped_for_ownership": list(
            getattr(report, "skipped_for_ownership", []) or []
        ),
        "bracket_peer_ref_count": int(
            getattr(report, "bracket_peer_ref_count", 0) or 0,
        ),
        # Cards in 60%+ of this commander's decks that the deck lacks
        # (owner rule, 2026-12-29). Never filtered; additive key.
        "popular_missing": popular_missing,
        # Recommendations the owner's standing rules refused, from any
        # source: {card, action, reason, source}. Additive key.
        "skipped_for_rules": list(
            getattr(report, "skipped_for_rules", []) or []
        ),
        **pricing_fields,
        "average_deck_preview": project_average_deck_preview(
            getattr(report, "average_deck", None),
            getattr(report, "edhrec_categories", {}) or {},
            original,
        ),
        "salt_warning": project_salt_warning(original, salt_map, bracket),
        "protected_cards": read_protected_cards(original),
        "deck_health": health_signals,
        # At-a-glance letter grade over the deck_health signals
        # (ManaFoundry parity). Rendered as the tile row's header.
        "health_grade": health_grade,
        # Adaptive change budget: the tier the health score suggests
        # ({"mode", "health_score", "fallback"} — always present) and
        # the tier actually APPLIED to this payload's lists (None
        # unless the request passed ?mode=...). The score only sizes
        # the budget; the A/B verdict still decides what stays.
        "suggested_mode": suggested_mode,
        "curation_mode": applied_mode,
        "combo_assessment": _assess_combos_safe(original, bracket),
        # FP-015 whole-deck verdict + bubble cards. The keys are ALWAYS
        # present — None/[] unless the card-score flag is on and the
        # verdict pass above succeeded. Flag-off gating is behavioral,
        # not schematic (see AdviceReport.deck_score): stripping the
        # keys now would change the shipped shape a second time.
        "deck_score": getattr(report, "deck_score", None),
        "bubble_cards": list(getattr(report, "bubble_cards", []) or []),
    }


def make_audit_blueprint(deck_dir: Path) -> Blueprint:
    """Build a Flask Blueprint for the audit/advise route group.

    Closes over ``deck_dir`` so route handlers don't need to query
    Flask's app context for it. ``_resolve_deck_path`` is imported
    from ``_helpers.py`` directly (no longer threaded through the
    constructor — moved there in the 2026-05-14 cleanup).
    """
    bp = Blueprint("audit", __name__)

    @bp.route("/api/audit")
    def audit_route():
        """Run the improvement advisor and return a **full proposed
        deck** (the user's current deck with the recommended swaps
        applied), not just the list of changes.

        This matches the intent of prompts/moxfield_audit_v3.md:
        produce the ideal version of the deck, then surface the diff.
        The web client takes the `proposed_text` field and drops it
        into the Edit modal so the user can preview / tweak before
        running the A/B sim.

        Returns::

            {
              "deck": "<id>", "bracket": int,
              "proposed_text": "<full .dck blob>",
              "added": [{"card", "rationale", "match_pct", "price"}, ...],
              "removed": [{"card", "rationale"}, ...],
              "kept_count": int,
              "main_count": int,
            }
        """
        deck_id = request.args.get("deck")
        explicit = request.args.get("path")
        try:
            bracket_raw = request.args.get("bracket")
            bracket = int(bracket_raw) if bracket_raw else None
        except ValueError:
            return jsonify({"error": "bracket must be int"}), 400
        # Range check for parity with the other bracket-accepting
        # routes — an out-of-range bracket (9, -1) would steer the
        # advisor's bracket-targeted suggestions into nonsense.
        if bracket is not None and bracket not in (1, 2, 3, 4, 5):
            return jsonify({"error": "bracket must be 1..5"}), 400
        # Filename bracket is the default when not overridden.
        if bracket is None:
            bracket = _bracket_from_filename(deck_id) or 3

        path = _resolve_deck_path(deck_dir, deck_id, explicit)
        if path is None:
            return jsonify({"error": "deck not found"}), 404

        # Backend selection. Two query params, listed in priority order:
        #   ?source=heuristic|claude|bracket_peers  (preferred)
        #   ?llm=heuristic|claude                   (legacy alias)
        # ``source`` is the newer, more expressive parameter; if both
        # are passed, source wins (it can name the bracket_peers backend
        # that llm can't). Defaults to heuristic — no token cost,
        # always available.
        source = (request.args.get("source") or "").strip().lower()
        llm = (request.args.get("llm") or "heuristic").strip().lower()
        if source:
            if source not in ("heuristic", "claude", "bracket_peers"):
                return jsonify({
                    "error": "source must be 'heuristic', 'claude', or 'bracket_peers'",
                }), 400
            requested = source
        else:
            if llm not in ("heuristic", "claude"):
                return jsonify({
                    "error": "llm must be 'heuristic' or 'claude'",
                }), 400
            requested = llm
        use_claude = requested == "claude"
        byo_key = _resolve_byo_key(request.headers.get("X-Anthropic-API-Key", ""))
        # Budget mode skips ABU duals + fetches from the manabase
        # essentials safety net. Truthy query values: 1, true, yes.
        budget_raw = (request.args.get("budget") or "").strip().lower()
        budget = budget_raw in ("1", "true", "yes")
        # Owned-only mode: drop adds outside the user's registered
        # collection. Same truthy-value convention as ``budget``. The
        # collection itself is server-side state (the user-dir file the
        # Settings panel writes) so only the mode toggle rides the
        # query string. With a collection registered but no flag, the
        # advisor's flag mode still annotates each add's ``owned``
        # field; with no collection at all the param is inert.
        owned_raw = (request.args.get("owned_only") or "").strip().lower()
        owned_only = owned_raw in ("1", "true", "yes")
        # Optional model override. Accepts any string the SDK accepts;
        # defaults to whatever DEFAULT_CLAUDE_MODEL is set to in
        # improvement_advisor (Sonnet today). Most-cost-effective
        # value: "claude-haiku-4-5" (~3-5x cheaper than Sonnet).
        claude_model = (request.args.get("model") or "").strip() or None
        # Adaptive change budget (?mode=...). Optional; absent = no
        # capping (previous behavior). Whitelist mirrors the CLI's
        # --mode choices; "auto" resolves from the health score inside
        # _build_audit_payload.
        mode = (request.args.get("mode") or "").strip().lower() or None
        if mode and mode not in _AUDIT_MODE_OPTIONS:
            return jsonify({
                "error": "mode must be one of "
                         + ", ".join(sorted(_AUDIT_MODE_OPTIONS)),
            }), 400

        try:
            from ..improvement_advisor import advise as _advise, DEFAULT_CLAUDE_MODEL
            # BYO key rides the explicit api_key parameter (None → the
            # advisor uses the deployment-level env/credentials key).
            # Concurrent requests each carry their own key on their own
            # stack — no process-global state, no cross-request races.
            report = _advise(
                path, bracket=bracket,
                source=requested,
                use_claude=use_claude,
                claude_model=claude_model or DEFAULT_CLAUDE_MODEL,
                budget=budget,
                api_key=(byo_key or None) if use_claude else None,
                owned_only=owned_only,
            )
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({
                "error": "audit failed",
                "detail": f"{type(exc).__name__}: {exc}",
            }), 503

        original = read_deck_text(path)
        return jsonify(_build_audit_payload(
            report,
            original=original,
            deck_id=deck_id,
            bracket=bracket,
            requested=requested,
            byo_key=byo_key,
            mode=mode,
        ))

    @bp.route("/api/audit/stream")
    def audit_stream_route():
        """Server-Sent Events variant of ``/api/audit``.

        Streams audit progress as four event types so the UI can
        render partial results while the slow source-specific
        recommender (Claude can take 6-8s) is still running:

        - ``event: diagnosis`` (~10ms) — commanders + DeckDiagnosis
          so the UI shows the weakness/category panel immediately.
        - ``event: manabase`` (~50ms) — curated manabase essentials
          (shocks / fetches / bond / tribal lands) for the deck's
          color identity.
        - ``event: primary`` (100ms-8s) — the source-specific recs
          (heuristic / bracket_peers / claude) with effective source
          + fallback_reason populated.
        - ``event: complete`` — the final assembled payload (same
          shape as ``/api/audit``) ready to drop into the existing
          UI render code.
        - ``event: error`` — emitted on input-validation failure or
          unrecoverable mid-stream exception. Carries
          ``{error, detail}``.

        Query params and headers mirror ``/api/audit`` so the client
        can switch endpoints by URL alone. Default Cache-Control: no
        — SSE responses should never be cached.
        """
        # --- Parse query params (same shape as the sync endpoint) ----
        deck_id = request.args.get("deck")
        explicit = request.args.get("path")
        try:
            bracket_raw = request.args.get("bracket")
            bracket = int(bracket_raw) if bracket_raw else None
        except ValueError:
            return jsonify({"error": "bracket must be int"}), 400
        # Range check for parity with the other bracket-accepting routes.
        if bracket is not None and bracket not in (1, 2, 3, 4, 5):
            return jsonify({"error": "bracket must be 1..5"}), 400
        if bracket is None:
            bracket = _bracket_from_filename(deck_id) or 3

        path = _resolve_deck_path(deck_dir, deck_id, explicit)
        if path is None:
            return jsonify({"error": "deck not found"}), 404

        source = (request.args.get("source") or "").strip().lower()
        llm = (request.args.get("llm") or "heuristic").strip().lower()
        if source:
            if source not in ("heuristic", "claude", "bracket_peers"):
                return jsonify({
                    "error": (
                        "source must be 'heuristic', 'claude', "
                        "or 'bracket_peers'"
                    ),
                }), 400
            requested = source
        else:
            if llm not in ("heuristic", "claude"):
                return jsonify({
                    "error": "llm must be 'heuristic' or 'claude'",
                }), 400
            requested = llm
        use_claude = requested == "claude"
        byo_key = _resolve_byo_key(request.headers.get("X-Anthropic-API-Key", ""))
        budget_raw = (request.args.get("budget") or "").strip().lower()
        budget = budget_raw in ("1", "true", "yes")
        # Same owned-only semantics as the sync endpoint (see comment
        # there) — params mirror so the client can switch endpoints by
        # URL alone.
        owned_raw = (request.args.get("owned_only") or "").strip().lower()
        owned_only = owned_raw in ("1", "true", "yes")
        claude_model = (request.args.get("model") or "").strip() or None
        # Adaptive change budget — same param + whitelist as the sync
        # endpoint so the client can switch endpoints by URL alone.
        mode = (request.args.get("mode") or "").strip().lower() or None
        if mode and mode not in _AUDIT_MODE_OPTIONS:
            return jsonify({
                "error": "mode must be one of "
                         + ", ".join(sorted(_AUDIT_MODE_OPTIONS)),
            }), 400

        # --- Stream generator -----------------------------------------
        def event_stream():
            """Drive ``_advise_steps()`` and emit one SSE block per
            phase. The complete-phase block carries the same payload
            shape the sync ``/api/audit`` endpoint returns so the
            client can reuse its render code with no further branching.
            """
            from ..improvement_advisor import (
                _advise_steps, DEFAULT_CLAUDE_MODEL,
            )

            def _sse(event_name: str, payload: dict) -> str:
                # SSE wire format: "event: <name>\ndata: <json>\n\n".
                # Splitting data on newlines is the spec — we always
                # emit one ``data:`` line (single-line JSON) so the
                # client's EventSource can parse it cleanly.
                return (
                    f"event: {event_name}\n"
                    f"data: {json.dumps(payload)}\n\n"
                )

            # BYO key rides the explicit api_key parameter for the whole
            # generator lifetime — it lives on this generator's stack, not
            # in os.environ. The old approach held an env mutation (plus a
            # global lock) across the entire SSE stream, which both
            # serialized all Claude requests and widened the window in
            # which other threads could observe the wrong key.
            # CLIENT DISCONNECT. When the browser closes the stream (tab
            # closed, audit cancelled) the WSGI server closes this
            # generator, which raises GeneratorExit at the ``yield`` it is
            # parked on. The ``finally`` below closes the advisor's own
            # generator right then, so the audit stops at its current step
            # and never goes on to the next one (the Claude call is the
            # expensive one) for a reader that is gone. Without the
            # explicit close that only happened whenever the garbage
            # collector got to the abandoned generator.
            steps = _advise_steps(
                path, bracket=bracket,
                source=requested,
                use_claude=use_claude,
                claude_model=claude_model or DEFAULT_CLAUDE_MODEL,
                budget=budget,
                api_key=(byo_key or None) if use_claude else None,
                owned_only=owned_only,
            )
            try:
                for phase in steps:
                    if phase.phase == "error":
                        yield _sse("error", {
                            "error": phase.data.get("reason", "unknown"),
                            "detail": phase.data.get("type", "RuntimeError"),
                            "where": phase.data.get("where"),
                        })
                        return
                    if phase.phase == "complete":
                        # Drop-in payload identical to the sync endpoint —
                        # both paths go through _build_audit_payload so the
                        # warning logic + field names never diverge again.
                        report = phase.data["report"]
                        original = read_deck_text(path)
                        yield _sse("complete", _build_audit_payload(
                            report,
                            original=original,
                            deck_id=deck_id,
                            bracket=bracket,
                            requested=requested,
                            byo_key=byo_key,
                            mode=mode,
                        ))
                        continue
                    # Intermediate phases (diagnosis / manabase / primary)
                    # — emit the phase's data dict as-is. The client
                    # branches on the event name. Keep these payloads
                    # JSON-serializable (they already are because
                    # _advise_steps asdict'd the dataclasses).
                    yield _sse(phase.phase, phase.data)
            except Exception as exc:  # noqa: BLE001
                # Last-ditch — generator raised after work began. The
                # client treats this the same as the input-validation
                # error phase (close the stream, show the message).
                yield _sse("error", {
                    "error": "audit failed",
                    "detail": f"{type(exc).__name__}: {exc}",
                })
            finally:
                close_steps = getattr(steps, "close", None)
                if close_steps is not None:
                    close_steps()

        return Response(
            stream_with_context(event_stream()),
            mimetype="text/event-stream",
            headers={
                # Disable proxy buffering so events flush to the client
                # as soon as ``yield`` runs. Without this, nginx /
                # Apache will batch the response and the streaming
                # benefit disappears.
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @bp.route("/api/advise")
    def advise_route():
        """Standalone advise endpoint — same shape as /api/dashboard's
        suggested_adds but doesn't require a full dashboard rebuild."""
        deck_id = request.args.get("deck")
        explicit = request.args.get("path")
        try:
            bracket_raw = request.args.get("bracket")
            bracket = int(bracket_raw) if bracket_raw else None
        except ValueError:
            return jsonify({"error": "bracket must be an integer 1..5"}), 400
        # Enforce the range the error message above already promises.
        if bracket is not None and bracket not in (1, 2, 3, 4, 5):
            return jsonify({"error": "bracket must be an integer 1..5"}), 400
        if bracket is None:
            bracket = _bracket_from_filename(deck_id) or 3

        path = _resolve_deck_path(deck_dir, deck_id, explicit)
        if path is None:
            return jsonify({
                "error": "deck not found",
                "deck": deck_id,
                "path": explicit,
            }), 404

        popular_missing: list = []
        try:
            from .deck_insights import _build_advise_payload
            advised = _build_advise_payload(path, bracket)
            suggested = advised["suggestions"]
            popular_missing = advised["popular_missing"]
        except Exception as exc:
            return jsonify({
                "error": "advise unavailable",
                "detail": f"{type(exc).__name__}: {exc}",
            }), 503

        return jsonify({
            "deck": deck_id, "bracket": bracket,
            "suggestions": suggested,
            # Additive: cards in 60%+ of this commander's decks that the
            # deck lacks, each saying whether it is among ``suggestions``.
            "popular_missing": popular_missing,
        })

    return bp
