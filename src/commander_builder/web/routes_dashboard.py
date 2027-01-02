"""Dashboard + deck-list + iteration-history routes for the web layer.

Five routes live here, all centered on read-only deck data and
historical iteration metadata:

- ``GET /api/decks``               (list .dck files in deck_dir)
- ``GET /api/dashboard``           (full dashboard payload)
- ``GET /api/dashboard/core``      (fast subset — no slow sections)
- ``GET /api/dashboard/section/<name>``  (one slow section, on demand)
- ``GET /api/iterations``          (recent iterations list)
- ``GET /api/pricing_series``      (deck-cost time series)
- ``GET /api/verdict_breakdown``   (per-audit-version kept/reverted)

PROGRESSIVE LOAD (2026-08). A cold premade deck used to sit on a bare
"Loading…" for up to ~90s because ``/api/dashboard`` did every piece of
work serially before its single response: the ``build_dashboard`` core
(Scryfall oracle lookups, usually warm because import populates that
cache), then the printing-savings probe (``lookup_card_prints`` — a
SEPARATE, usually-cold per-card cache, so ~100 network round-trips),
then the lift-picks corpus scan.

The split: ``/api/dashboard/core`` returns everything except those two
slow attachments, and ``/api/dashboard/section/<name>`` computes exactly
one of them. The UI paints core immediately and fills the slow tiles
from skeletons.

``/api/dashboard`` is UNCHANGED and still returns the union — the
payload contract other consumers (tests, the bracket-override refetch,
any external script) rely on keeps working. All three routes share the
``_pricing_section`` / ``_lift_section`` helpers, so the two shapes can
never drift.

SIM COVERAGE (2026-08, roadmap #4). Both dashboard payloads additionally
carry an additive ``sim_coverage`` key — cards the vendored Forge build
has no script for (see ``_sim_coverage``). Forge sims silently omit
such cards ("An unsupported card was requested" in the logs, which
``log_parser`` counts but nothing ever showed a user), so the dashboard
now flags the gap before anyone trusts a sim verdict built on them.

BRACKET RE-VERIFICATION (2026-08-20). The dashboard is otherwise
read-only, with ONE deliberate exception: when its bracket estimate
agrees with the filename's ``[B<n>]`` tag, it retires the deck's
``BracketUnverified=`` marker (written by the deck-editor PUT — see
``routes_decks`` and ``dck_meta``). This is the only place in the app
that recomputes a bracket rather than reading one, so it is the only
place that can honestly say the tag has a measurement behind it again.
See ``_clear_verified_bracket_marker`` for the exact conditions.

Built via ``make_dashboard_blueprint(deck_dir, knowledge_db,
list_decks, resolve_deck_path)``. The two helper functions are
passed in (rather than imported) because they're still defined in
``web/app.py`` at module scope and we want to avoid circular
imports.

Extracted from ``web/app.py`` as part of the 2026-05-13 blueprint
refactor (tier-3 issue #3.1).
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from flask import Blueprint, current_app, jsonify, request

from ..dck_utils import read_deck_text
from ..deck_dashboard import build_dashboard
from ..deck_identity import candidate_deck_ids
from ..knowledge_stamps import stamp_summary
from ..knowledge_log import (
    MIN_COMPARABLE_VERDICT_ERA,
    audit_card_diff,
    get_iteration,
    iteration_graph_for_deck,
    iterations_for_deck,
    pricing_series_for_deck,
    recent_iterations,
    set_milestone,
    update_verdict,
    verdict_breakdown_for_deck,
)
from ._helpers import (
    _bracket_from_filename,
    _build_suggested_adds,
    _iteration_to_dict,
    _resolve_deck_path,
    atomic_write_text,
    deck_lock,
)
from .deck_pricing import printing_savings_for_deck_text

# --- Deferred (slow) dashboard sections --------------------------------
#
# Each entry maps a section name to a builder that returns
# ``(payload_dict, ok)``. ``payload_dict`` uses the SAME keys the full
# ``/api/dashboard`` payload uses, so the client can splice a section
# response straight into its dashboard model. ``ok=False`` means the
# section is unavailable (network/corpus failure) — the client renders
# the established inline "unavailable" state for that tile only and the
# rest of the page is untouched.
#
# The fallback dicts are byte-identical to what ``/api/dashboard`` has
# always emitted on failure, so an unavailable section degrades exactly
# the way the monolithic route already did.


def _pricing_section(path: Path, deck_dir: Path, bracket: Optional[int]):
    """Cheaper-printing savings (ManaFoundry parity).

    The expensive one: ``lookup_card_prints`` has its own per-card disk
    cache which is cold for a freshly imported deck, so this is ~1
    network round-trip per distinct card.
    """
    try:
        return {
            "printing_savings": printing_savings_for_deck_text(
                read_deck_text(path),
            ),
        }, True
    except Exception as exc:  # noqa: BLE001 — dashboard must render regardless
        current_app.logger.warning("printing savings failed: %s", exc)
        return {
            "printing_savings": {"total": 0.0, "count": 0, "suggestions": []},
        }, False


def _lift_section(path: Path, deck_dir: Path, bracket: Optional[int]):
    """Lift picks — co-occurrence scan over the harvested deck corpus.

    Cost scales with the number of .dck files in ``deck_dir`` (hundreds
    on a real install), so it is deferred alongside pricing even though
    it never touches the network.
    """
    try:
        from ..lift_analysis import lift_picks_payload
        return {
            "lift_picks": lift_picks_payload(
                path, deck_dir=deck_dir, bracket=bracket,
            ),
        }, True
    except Exception as exc:  # noqa: BLE001 — dashboard must render regardless
        current_app.logger.warning("lift picks failed: %s", exc)
        return {
            "lift_picks": {
                "corpus_size": 0, "band": "overall", "picks": [],
                "reason": "unavailable",
            },
        }, False


_DEFERRED_SECTIONS = {
    "pricing": _pricing_section,
    "lift_picks": _lift_section,
}


# Empty/unavailable sim-coverage shape. ``available: False`` means "the
# vendored Forge corpus could not be consulted" — a fresh checkout with
# no vendor/forge, or a read error — which is NOT the same statement as
# "every card is supported"; the UI hides the tile instead of showing a
# confident zero (the fail-quiet convention every other probe follows).
_SIM_COVERAGE_UNAVAILABLE = {
    "available": False,
    "checked_count": 0,
    "unsupported_count": 0,
    "unsupported_names": [],
}


# --- Memoized Forge corpus loader (M1 fix, 2026-08) --------------------
#
# ``_sim_coverage`` used to construct a fresh ``CardsLoader`` per request
# and throw it away. Any deck containing an MDFC front-face reference (or
# any unsupported card) misses the direct slug lookup and falls through
# to the loader's DFC index — a full ~32k-file corpus scan (~1-2s) —
# which the next dashboard load then paid AGAIN on a brand-new instance.
#
# The fix: one long-lived ``CardsLoader`` shared at module level, keyed
# on a cheap corpus signature (path + mtime of whichever layout
# ``CardsLoader.locate`` would pick). A Forge upgrade — new
# ``cardsfolder.zip`` or refreshed unzipped tree — changes the signature
# and transparently rebuilds the loader on the next request. The DFC
# index is warmed at build time, so request threads only ever do O(1)
# lookups.
#
# Thread-safety: ``_CORPUS_LOCK`` serializes cache check + build (Flask's
# threaded server plus the routes_decks/routes_sim background job threads
# can hit this concurrently); the loader itself is also internally locked
# (see forge_cards_loader) so sharing one instance across threads is
# safe. An evicted loader is deliberately NOT ``close()``d — another
# request thread may still be reading from it; its zip handle is
# reclaimed with the object (one dangling handle per Forge upgrade, at
# most).
_CORPUS_LOCK = threading.Lock()
_CORPUS_LOADER = None  # Optional[CardsLoader], but keep import lazy
_CORPUS_SIG: Optional[tuple] = None


def _corpus_signature() -> Optional[tuple]:
    """Cheap identity of the vendored Forge card corpus, or None when
    no corpus is present on disk.

    Mirrors ``CardsLoader.locate``'s preference order (unzipped letter
    tree first, then the zip bundle) so the signature tracks the same
    source the loader would read. mtime granularity is enough for the
    case that matters: a Forge upgrade ships a new ``cardsfolder.zip``
    (mtime + size both move) or re-extracts the tree (the cardsfolder
    dir's own mtime moves as its letter subdirs are recreated).

    Deliberately NOT a content hash. Known blind spot: editing a single
    card script in place under ``cardsfolder/<letter>/`` leaves the
    parent dir's mtime untouched, so the memo survives. That is a
    hand-editing-Forge-internals scenario, not a supported upgrade path,
    and paying a 32k-file hash on every dashboard request to catch it
    would reintroduce exactly the cost this memo removes. Restart the
    server (or bump the cardsfolder dir) after such an edit.
    """
    from ..forge_runner import VENDOR_FORGE

    base = Path(VENDOR_FORGE) / "res" / "cardsfolder"
    zip_path = base / "cardsfolder.zip"
    try:
        if base.is_dir() and any(p.is_dir() for p in base.iterdir()):
            return ("directory", str(base), base.stat().st_mtime_ns)
        if zip_path.is_file():
            st = zip_path.stat()
            return ("zip", str(zip_path), st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    return None


def _corpus_loader():
    """Return the shared, memoized ``CardsLoader`` for the vendored
    Forge corpus, (re)building it when the corpus signature changed.

    When no corpus signature is computable (fresh checkout, CI), this
    falls through to a plain ``CardsLoader.locate`` call — uncached —
    which raises ``FileNotFoundError`` exactly like before, preserving
    ``_sim_coverage``'s fail-quiet unavailable contract (and letting
    tests that monkeypatch ``locate`` keep their per-request fakes).
    """
    global _CORPUS_LOADER, _CORPUS_SIG
    from ..forge_cards_loader import CardsLoader
    from ..forge_runner import VENDOR_FORGE

    sig = _corpus_signature()
    if sig is None:
        return CardsLoader.locate(VENDOR_FORGE)
    with _CORPUS_LOCK:
        if _CORPUS_SIG == sig and _CORPUS_LOADER is not None:
            return _CORPUS_LOADER
        loader = CardsLoader.locate(VENDOR_FORGE)
        # Pay the one-time DFC scan HERE, inside the build lock, so no
        # request thread ever trips the lazy 1-2s scan mid-response.
        # getattr-guarded: test fakes only need load_one().
        warm = getattr(loader, "warm", None)
        if callable(warm):
            warm()
        _CORPUS_LOADER = loader
        _CORPUS_SIG = sig
        return loader


def _reset_corpus_cache() -> None:
    """Drop the memoized corpus loader. Test hook — production code
    never needs it (signature comparison handles invalidation)."""
    global _CORPUS_LOADER, _CORPUS_SIG
    with _CORPUS_LOCK:
        _CORPUS_LOADER = None
        _CORPUS_SIG = None


def _sim_coverage(path: Path) -> dict:
    """Forge sim coverage for one deck: which cards the vendored Forge
    build has NO card script for.

    WHY (2026-08, roadmap #4): ``log_parser`` has always extracted
    Forge's "An unsupported card was requested" lines, but that parse
    result is folded away inside ``compare_versions`` and never reaches
    a web response — so a deck full of cards Forge can't simulate runs
    its A/B sims as silently-partial data (Forge just plays on without
    those cards). This probe surfaces the same DB gap *before* any sim,
    by checking every [Commander]/[Main] card name against the vendored
    Forge card-script corpus (``forge_cards_loader`` — the exact corpus
    whose misses produce the log line at sim time).

    Purely local + offline (zip/directory lookups, no network, no JVM),
    fast enough to ride inline on the core dashboard payload. Additive:
    a new ``sim_coverage`` key, nothing renamed or removed.

    Returns ``{available, checked_count, unsupported_count,
    unsupported_names}``; the unavailable shape (``available: False``)
    on any failure — never a 500, never a fabricated all-clear.
    """
    try:
        from .. import dck_utils

        text = read_deck_text(path)
        names: list[str] = []
        seen: set[str] = set()
        for section in ("Commander", "Main"):
            for name in dck_utils.section_card_names(text, section):
                key = name.strip().lower()
                if key and key not in seen:
                    seen.add(key)
                    names.append(name.strip())
        if not names:
            return dict(_SIM_COVERAGE_UNAVAILABLE)
        # Shared memoized loader (M1 fix) — NOT a context manager here:
        # the instance outlives the request, so closing it would break
        # every other in-flight and future dashboard load.
        loader = _corpus_loader()
        unsupported = sorted(
            n for n in names if loader.load_one(n) is None
        )
        return {
            "available": True,
            "checked_count": len(names),
            "unsupported_count": len(unsupported),
            "unsupported_names": unsupported,
        }
    except FileNotFoundError:
        # No vendor/forge (fresh checkout, CI) — expected, not an error.
        return dict(_SIM_COVERAGE_UNAVAILABLE)
    except Exception as exc:  # noqa: BLE001 — dashboard must render regardless
        current_app.logger.warning("sim coverage probe failed: %s", exc)
        return dict(_SIM_COVERAGE_UNAVAILABLE)


# --- Bracket re-verification (2026-08-20) ------------------------------
#
# THE OTHER HALF of the ``BracketUnverified=`` marker the deck-editor PUT
# writes (``routes_decks.deck_text`` / ``dck_meta``). A marker that only
# ever gets set is a permanent scold, so it needs the one place where the
# declared bracket genuinely regains a measurement.
#
# WHERE THAT IS. ``build_dashboard`` runs ``bracket_estimator`` over the
# deck text as it exists on disk RIGHT NOW and reports estimate-versus-
# declared — it is what renders the Bracket tile's "Estimated bracket: 3
# — declared 3 ✓". That IS the re-estimation the editor's warning asks
# for ("Re-estimate the bracket before using it as a bracket-tagged
# reference deck"), and there is no other endpoint that computes a
# bracket rather than reading the filename (``/api/deck_audit`` and
# ``/api/audit`` both take the declared bracket as INPUT).
#
# WHY ONLY AGREEMENT CLEARS IT. A mismatch/check verdict is the estimator
# saying the tag is wrong — clearing on that would delete the warning
# precisely when it was right. And a ``low_signal`` verdict is the
# module's own name for signal starvation, not evidence, so it cannot
# retire anything either: decks the estimator can't read are exactly the
# ones a false all-clear would hurt. Only ``mismatch_level is None``
# (estimate == declared) counts.
#
# WHY THE FILENAME, NOT THE REQUEST'S BRACKET. ``?bracket=`` is the tile's
# override dropdown — a what-if, not a re-declaration. Verifying against
# an overridden bracket would let "show me this as a B5" clear a [B3]
# deck's marker.

def _card_signature(deck_text: str) -> tuple:
    """What a bracket estimate depends on: the commander(s) and the
    mainboard quantities. Two texts with the same signature estimate the
    same; metadata-only differences do not change it."""
    from .. import dck_utils
    return (
        tuple(sorted(n.lower() for n in dck_utils.section_card_names(
            deck_text, "Commander"))),
        tuple(sorted(dck_utils.main_card_quantities(deck_text).items())),
    )


def _clear_verified_bracket_marker(
    path: Path, estimate: Optional[dict], basis: Optional[tuple] = None,
) -> None:
    """Drop the ``BracketUnverified=`` marker when ``estimate`` confirms.

    ``basis`` is the ``_card_signature`` of the deck text the caller read
    BEFORE the estimate was computed. The estimate describes that text.
    Building the dashboard takes a while (the sim-coverage probe alone can
    take seconds), and a save that lands in that time may add stronger
    cards and set the marker again; clearing it then would retire a
    warning the estimate never looked at. So the marker is cleared only
    when the deck on disk still has that signature, and the
    check-and-write runs under the deck's lock so no save can land
    between the two. ``basis=None`` skips the comparison (callers that
    hold no pre-image).

    No-ops unless all of: the filename carries a ``[B<n>]`` tag, the deck
    actually holds a marker for THAT bracket, and ``estimate`` is an
    agreeing verdict computed against the same declared bracket. So the
    common case (no marker) costs one metadata scan of text already read.

    Fail-quiet by contract: this is a side effect of a read-only route,
    and a read-only deck directory or a lost race with a concurrent save
    must degrade to "the warning persists", never to a dashboard 500.
    """
    declared = _bracket_from_filename(path.name)
    if declared is None or not estimate:
        return
    if estimate.get("declared") != declared:
        return
    if estimate.get("estimate") != declared:
        return
    if estimate.get("mismatch_level") is not None:
        return
    try:
        from .. import dck_meta
        with deck_lock(path):
            text = read_deck_text(path)
            if dck_meta.read_bracket_unverified(text) != declared:
                return
            if basis is not None and _card_signature(text) != basis:
                # The deck changed after the estimate was taken: the
                # estimate says nothing about what is on disk now.
                return
            atomic_write_text(path, dck_meta.clear_bracket_unverified(text))
    except Exception as exc:  # noqa: BLE001 — never break a dashboard load
        current_app.logger.warning(
            "bracket marker clear failed for %s: %s", path.name, exc,
        )


def _merge_breakdown(into: dict, other: dict) -> None:
    """Sum a ``verdict_breakdown_for_deck`` result into ``into`` (R4
    A-02, 2026-09-16): per-version counters and their ``by_era`` buckets
    add elementwise so the pills see rows under both deck ids."""
    for version, bucket in other.items():
        dst = into.setdefault(version, {"by_era": {}})
        for key, val in bucket.items():
            if key == "by_era":
                for era, era_bucket in val.items():
                    era_dst = dst["by_era"].setdefault(era, {})
                    for k2, v2 in era_bucket.items():
                        era_dst[k2] = era_dst.get(k2, 0) + v2
            else:
                dst[key] = dst.get(key, 0) + val


def make_dashboard_blueprint(
    deck_dir: Path,
    knowledge_db: Optional[Path],
    list_decks,
) -> Blueprint:
    """Build a Flask Blueprint for the dashboard + history route group.

    ``list_decks`` is still passed in because it lives in
    ``web/app.py`` (depends on the same deck-dir + user-only flag
    contract). ``_resolve_deck_path`` is imported directly from
    ``_helpers.py`` (was a constructor parameter before the
    2026-05-14 cleanup).
    """
    bp = Blueprint("dashboard", __name__)

    def _ids_for_stem(deck_id: str) -> list[str]:
        # The stem the browser posts plus the stable id rows are keyed
        # under (R4 A-02, 2026-09-16; see deck_identity.candidate_deck_ids).
        # The file is located through _resolve_deck_path so a stem with
        # path separators can never name a .dck outside the deck dir; an
        # unknown stem resolves to the posted id alone.
        deck_file = _resolve_deck_path(deck_dir, deck_id, None)
        if deck_file is None:
            return [deck_id]
        return candidate_deck_ids(deck_id, deck_file)

    @bp.route("/api/decks")
    def decks():
        # Default: only [USER] decks. Pass ?all=1 to include filler/pool.
        all_flag = request.args.get("all", "").lower() in ("1", "true", "yes")
        return jsonify({
            "decks": list_decks(deck_dir, user_only=not all_flag),
        })

    def _resolve_request():
        """Shared arg parsing for the three dashboard routes.

        Returns ``(path, bracket, error_response)`` — exactly one of
        ``path`` / ``error_response`` is None. Keeping this in one place
        is what lets ``/api/dashboard``, ``/api/dashboard/core`` and
        ``/api/dashboard/section/<name>`` agree on which deck (and which
        declared bracket) a given query string names; a client that
        splices a section response into a core payload MUST have both
        computed against the same deck.
        """
        deck_id = request.args.get("deck")
        explicit = request.args.get("path")
        try:
            bracket_raw = request.args.get("bracket")
            bracket = int(bracket_raw) if bracket_raw else None
        except ValueError:
            return None, None, (
                jsonify({"error": "bracket must be an integer 1..5"}), 400
            )
        # Enforce the range the error message above already promises —
        # an out-of-range bracket (9, -1) would flow into the power-
        # bracket heuristic and render nonsense tiles.
        if bracket is not None and bracket not in (1, 2, 3, 4, 5):
            return None, None, (
                jsonify({"error": "bracket must be an integer 1..5"}), 400
            )
        # Default to the [B?] suffix in the filename when the request
        # didn't explicitly pass a bracket — the filename is the user's
        # declared bracket and should beat the heuristic.
        if bracket is None:
            bracket = _bracket_from_filename(deck_id)

        path = _resolve_deck_path(deck_dir, deck_id, explicit)
        if path is None:
            return None, None, (
                jsonify({
                    "error": "deck not found",
                    "deck": deck_id,
                    "path": explicit,
                }), 404
            )
        return path, bracket, None

    def _core_payload(path: Path, bracket: Optional[int]) -> dict:
        """The fast dashboard body: everything ``build_dashboard``
        produces, with no deferred section attached."""
        with_advise = request.args.get("advise", "").lower() in (
            "1", "true", "yes",
        )
        suggested = None
        if with_advise:
            try:
                suggested = _build_suggested_adds(path, bracket or 3)
            except Exception as exc:
                # advise() can fail for many reasons (missing EDHREC,
                # missing commander, network); the dashboard still
                # renders without suggestions.
                suggested = None
                current_app.logger.warning("advise failed: %s", exc)

        # The card content the estimate below is about, read BEFORE the
        # dashboard is built (see _clear_verified_bracket_marker). None
        # when the deck cannot be read: then nothing is cleared.
        try:
            basis = _card_signature(read_deck_text(path))
        except OSError:
            basis = None

        data = build_dashboard(path, bracket=bracket, suggested=suggested)
        payload = data.to_dict()
        # Forge sim coverage (roadmap #4): additive key on BOTH the full
        # and the core payloads — fast, offline, fail-quiet, so it needs
        # no deferred-section round trip.
        payload["sim_coverage"] = _sim_coverage(path)
        # build_dashboard just re-estimated the bracket from the CURRENT
        # deck text; if it agrees with the filename tag, the tag has a
        # measurement behind it again. That is the re-verification the
        # editor's "NOT re-verified" warning asks for, so retire the
        # marker here (see _clear_verified_bracket_marker).
        if basis is not None:
            _clear_verified_bracket_marker(
                path, payload.get("bracket_estimate"), basis,
            )
        return payload

    @bp.route("/api/dashboard")
    def dashboard():
        """Full payload — core PLUS every deferred section inlined.

        Unchanged contract: kept for consumers that want one blocking
        request (the test suite, scripts, and any client that predates
        the progressive split). The web UI uses ``/api/dashboard/core``
        + per-section fetches instead.
        """
        path, bracket, err = _resolve_request()
        if err is not None:
            return err
        payload = _core_payload(path, bracket)
        # Cheaper-printing savings + lift picks (ManaFoundry parity).
        # Both are computed in the core layer (deck_pricing /
        # lift_analysis — pricing and stats logic never live in routes)
        # and attached fail-quiet: a network or corpus failure degrades
        # to the empty shape, never a dashboard 500. Same contract as
        # the legality/salt probes inside build_dashboard.
        for builder in (_pricing_section, _lift_section):
            section, _ok = builder(path, deck_dir, bracket)
            payload.update(section)
        return jsonify(payload)

    @bp.route("/api/dashboard/core")
    def dashboard_core():
        """Fast dashboard subset — the progressive-load first paint.

        Same keys as ``/api/dashboard`` MINUS ``printing_savings`` and
        ``lift_picks``, plus a ``deferred_sections`` list naming the
        sections the client must fetch separately. Clients that see an
        unknown name in that list can simply skip it (forward-compatible
        by construction), which is why the names are advertised rather
        than hardcoded on both sides.
        """
        path, bracket, err = _resolve_request()
        if err is not None:
            return err
        payload = _core_payload(path, bracket)
        payload["deferred_sections"] = sorted(_DEFERRED_SECTIONS)
        return jsonify(payload)

    @bp.route("/api/dashboard/section/<name>")
    def dashboard_section(name: str):
        """One deferred dashboard section, computed on demand.

        Returns ``{section, status, data, reason}`` where ``status`` is
        ``"ok"`` or ``"unavailable"`` and ``data`` carries the same keys
        the full payload uses (``printing_savings`` / ``lift_picks``),
        so the client splices it in without a per-section translation
        table. ``unavailable`` still ships the empty fallback shape in
        ``data`` so a client that ignores ``status`` renders an empty
        tile rather than crashing on undefined.

        404 for an unknown section name or an unresolvable deck. A
        failing section is deliberately NOT a 5xx: it is an expected,
        per-tile outage, and the page it belongs to has already
        painted.
        """
        builder = _DEFERRED_SECTIONS.get(name)
        if builder is None:
            return jsonify({
                "error": f"unknown dashboard section: {name!r}",
                "sections": sorted(_DEFERRED_SECTIONS),
            }), 404
        path, bracket, err = _resolve_request()
        if err is not None:
            return err
        data, ok = builder(path, deck_dir, bracket)
        return jsonify({
            "section": name,
            "status": "ok" if ok else "unavailable",
            "data": data,
            "reason": None if ok else "section computation failed",
        })

    @bp.route("/api/iterations")
    def iterations():
        deck_id = request.args.get("deck")
        try:
            limit = int(request.args.get("limit", "50"))
        except ValueError:
            return jsonify({"error": "limit must be an integer"}), 400
        limit = max(1, min(limit, 500))

        try:
            if deck_id:
                # The frontend keys decks by filename stem, but auto-curate
                # writes rows keyed by the Moxfield publicId from the .dck
                # metadata. Query under BOTH ids and merge so iteration
                # history shows up regardless of whether the deck was
                # Moxfield-imported (publicId-keyed rows) or hand-built
                # locally (stem-keyed rows). The two ID schemes never
                # collide so duplicate-row risk is zero. See
                # ``iteration_loop.resolve_deck_id`` for the publicId
                # lookup contract.
                # 2026-09-16 (R4 A-02): the stem/stable-id pair comes
                # from one helper shared with pricing_series and
                # verdict_breakdown, which used to query the raw stem
                # only and went blank after the C-08 backfill.
                rows = []
                seen: set = set()
                for cand_id in _ids_for_stem(deck_id):
                    for r in iterations_for_deck(cand_id, db_path=knowledge_db):
                        if r.id not in seen:
                            rows.append(r)
                            seen.add(r.id)
                # Merge by id, preserving chronological order
                # (iterations_for_deck returns oldest-first).
                rows.sort(key=lambda r: r.created_at or "")
            else:
                rows = recent_iterations(limit=limit, db_path=knowledge_db)
        except Exception as exc:  # pragma: no cover - sqlite errors
            return jsonify({"error": str(exc)}), 500

        return jsonify({
            "iterations": [_iteration_to_dict(r) for r in rows],
            "deck_id": deck_id,
            "count": len(rows),
        })

    @bp.route("/api/pricing_series")
    def pricing_series_route():
        """Time-series of total deck cost across one deck's iteration
        chain. Powers the dashboard sparkline that surfaces cost
        evolution over time.

        Returns ``{deck_id, count, points: [{iteration_id, captured_at,
        total_price_usd}, ...]}``. Empty points list when the deck
        has no iterations OR none of them captured a pricing snapshot.
        """
        deck_id = request.args.get("deck")
        if not deck_id:
            return jsonify({"error": "deck is required"}), 400
        try:
            # R4 A-02 (2026-09-16): rows keyed under the stable id (CLI
            # writers, the web writer, the backfill) AND the raw stem
            # (pre-backfill web rows) both belong to this sparkline.
            points = []
            seen_ids: set = set()
            for cand_id in _ids_for_stem(deck_id):
                for pt in pricing_series_for_deck(cand_id, db_path=knowledge_db):
                    if pt["iteration_id"] not in seen_ids:
                        points.append(pt)
                        seen_ids.add(pt["iteration_id"])
            points.sort(key=lambda pt: pt["iteration_id"])
        except Exception as exc:  # pragma: no cover - sqlite errors
            return jsonify({"error": str(exc)}), 500
        return jsonify({
            "deck_id": deck_id,
            "count": len(points),
            "points": points,
        })

    @bp.route("/api/iteration_graph")
    def iteration_graph_route():
        """Nodes + edges projection of one deck's iteration chain.

        Returns the shape from ``iteration_graph_for_deck``:

            {
              "deck_id": str,
              "nodes": [{id, iteration_n, bracket, verdict,
                         created_at, card_count, price_usd,
                         audit_version, milestone}, ...],
              "edges": [{from_id, to_id, applied_adds, applied_cuts,
                         rationale, price_delta_usd, bracket_delta}, ...]
            }

        Empty nodes/edges arrays when the deck has no iterations —
        client hides the "View graph" panel rather than crashing
        on null.
        """
        deck_id = request.args.get("deck")
        if not deck_id:
            return jsonify({"error": "deck is required"}), 400
        # Same filename-stem / publicId resolution as /api/iterations:
        # auto-curate writes rows under the Moxfield publicId; the
        # frontend queries by filename stem. Resolve the .dck's
        # publicId and prefer that when it has data, so the verdict
        # UI panel actually surfaces pending rows for Moxfield decks.
        try:
            graph = iteration_graph_for_deck(deck_id, db_path=knowledge_db)
            if not graph.get("nodes"):
                candidate = _resolve_deck_path(deck_dir, deck_id, None)
                if candidate is not None:
                    from ..iteration_loop import resolve_deck_id
                    try:
                        public_id = resolve_deck_id(
                            candidate, fallback=None,
                        )
                    except Exception:
                        public_id = None
                    if public_id and public_id != deck_id:
                        graph = iteration_graph_for_deck(
                            public_id, db_path=knowledge_db,
                        )
        except Exception as exc:  # pragma: no cover - sqlite errors
            return jsonify({"error": str(exc)}), 500
        return jsonify({
            "deck_id": deck_id,
            **graph,
        })

    _VALID_VERDICTS = {"kept", "reverted", "neutral", "inconclusive", "pending"}

    @bp.route("/api/iterations/<int:iteration_id>/verdict", methods=["PATCH"])
    def update_iteration_verdict(iteration_id: int):
        """Mark a manual web iteration's verdict (Tier-1.3 fix).

        Before this endpoint existed, the CLI's ``--run-sim`` path was the
        only writer for the verdict column on knowledge_log iteration
        rows. Manual web iterations (audit → propose → apply without a
        Forge sim) landed with ``verdict='pending'`` and stayed pending
        forever, leaving the iteration-graph badges and
        ``/api/verdict_breakdown`` numbers permanently incomplete.

        Body: JSON with ``verdict`` (required, one of
        kept/reverted/neutral/pending) and optional ``notes`` free-text.
        Returns ``{ok: true, iteration_id, verdict}`` on success.

        Errors:
          400  verdict missing or not in the allowed set
          404  no iteration has this id
          500  sqlite update failed (rare; surfaced for debugging)

        ``notes``: a string replaces the stored notes, ``null`` clears
        them, and leaving the key out keeps them as they are.

        Idempotent — calling with the same verdict twice is a no-op
        at the SQL level (single UPDATE row write). 'pending' is
        accepted explicitly so the UI can clear a verdict that was
        set by mistake.
        """
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            # Missing, malformed or non-object body: nothing to read a
            # verdict from (a JSON array used to raise into an HTML 500).
            body = {}
        verdict = body.get("verdict")
        if not isinstance(verdict, str) or verdict not in _VALID_VERDICTS:
            return jsonify({
                "error": "verdict must be one of kept/reverted/neutral/inconclusive/pending",
            }), 400
        notes = body.get("notes")
        if notes is not None and not isinstance(notes, str):
            return jsonify({"error": "notes must be a string"}), 400
        try:
            # NOTES. ``update_verdict`` always writes the notes column,
            # so a body without a ``notes`` key (the iteration graph's
            # "Kept" button sends only the verdict) erased the notes the
            # user had saved with the iteration. An ABSENT key now keeps
            # the stored notes; an explicit ``"notes": null`` still
            # clears them, and a string replaces them.
            #
            # UNKNOWN ID. The row is read first, so an id that names no
            # iteration is a 404 instead of a 200 that changed nothing.
            current = get_iteration(iteration_id, db_path=knowledge_db)
            if current is None:
                return jsonify({
                    "error": "iteration not found",
                    "iteration_id": iteration_id,
                }), 404
            if "notes" not in body:
                notes = current.verdict_notes
            update_verdict(
                iteration_id, verdict=verdict, notes=notes,
                db_path=knowledge_db,
            )
        except Exception as exc:  # pragma: no cover - sqlite errors
            return jsonify({"error": str(exc)}), 500
        return jsonify({
            "ok": True,
            "iteration_id": iteration_id,
            "verdict": verdict,
        })

    @bp.route("/api/iterations/<int:iteration_id>/milestone", methods=["PATCH"])
    def update_iteration_milestone(iteration_id: int):
        """Tag (or clear) an iteration with a milestone label
        (AGENT_BACKLOG #012). Mirrors the verdict PATCH endpoint
        shape so the frontend's PATCH handlers can share code.

        Body: JSON with ``milestone`` (string or null/empty to
        clear). Max 64 chars; longer values truncate silently.

        Returns ``{ok: true, iteration_id, milestone}`` on success
        (with ``milestone`` echoing the normalized stored value —
        useful for the UI to display the clipped form when the
        user pasted too much).

        Errors:
          400  milestone wrong type (must be string or null)
          500  sqlite update failed (rare; surfaced for debugging)

        Idempotent. Unknown iteration_id returns 200 silently —
        same fail-quiet contract as ``update_verdict``.
        """
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            body = {}
        if "milestone" not in body:
            return jsonify({"error": "milestone field required"}), 400
        label = body.get("milestone")
        if label is not None and not isinstance(label, str):
            return jsonify({
                "error": "milestone must be a string or null",
            }), 400
        try:
            set_milestone(iteration_id, label, db_path=knowledge_db)
        except Exception as exc:  # pragma: no cover - sqlite errors
            return jsonify({"error": str(exc)}), 500
        # Echo the normalized stored value (truncated, stripped).
        if label is None or not label.strip():
            stored = None
        else:
            stored = label.strip()[:64]
        return jsonify({
            "ok": True,
            "iteration_id": iteration_id,
            "milestone": stored,
        })

    @bp.route("/api/verdict_breakdown")
    def verdict_breakdown_route():
        """Per-audit-version verdict counts for one deck, split by era.

        Returns ``{deck_id, total_iterations, comparable_era,
        spans_multiple_eras, breakdown: {<version>: {kept, reverted,
        neutral, inconclusive, pending, total, by_era: {<era>: {...}}}}}``.
        UI consumes this to show "kept 4/5 v3 swaps, kept 2/3 v4 swaps"
        when the deck has accumulated enough iterations to be meaningful
        (≥5).

        2026-08-20: the per-version totals still pool every measurement
        era (kept for back-compat with the dashboard's existing pills),
        but ``by_era`` now travels with them and the two scalars say
        outright when the pooled number mixes label conventions —
        an era-3 'kept' means |margin| >= 4, an era-4 'kept' means a
        significant binomial test. ``comparable_era`` is the era whose
        verdicts mean what the current pipeline writes (6 since
        2027-01-01: see ``knowledge_log.MEASUREMENT_ERAS``).
        """
        deck_id = request.args.get("deck")
        if not deck_id:
            return jsonify({"error": "deck is required"}), 400
        try:
            # R4 A-02 (2026-09-16): sum the per-version buckets across
            # the stem and the stable id (see _ids_for_stem).
            breakdown = {}
            for cand_id in _ids_for_stem(deck_id):
                _merge_breakdown(breakdown, verdict_breakdown_for_deck(
                    cand_id, db_path=knowledge_db,
                ))
        except Exception as exc:  # pragma: no cover - sqlite errors
            return jsonify({"error": str(exc)}), 500
        total = sum(b.get("total", 0) for b in breakdown.values())
        eras_seen: set[str] = set()
        for b in breakdown.values():
            eras_seen.update((b.get("by_era") or {}).keys())
        return jsonify({
            "deck_id": deck_id,
            "total_iterations": total,
            "comparable_era": MIN_COMPARABLE_VERDICT_ERA,
            "eras_present": sorted(eras_seen),
            "spans_multiple_eras": len(eras_seen) > 1,
            "breakdown": breakdown,
            # 2026-12-20 (BR-D1): the counts are unchanged; ``stamps``
            # says whether they pool rows across the 2026-12-14 bracket
            # update or across Forge pilots (``notes`` is the sentence).
            "stamps": stamp_summary(
                knowledge_db, deck_ids=_ids_for_stem(deck_id),
            ),
        })

    @bp.route("/api/audit_diff")
    def audit_diff_route():
        """Card-level delta between two iteration versions (#013).

        ``GET /api/audit_diff?from_id=&to_id=`` -> ``{from, to, diff}`` where
        ``diff`` is added / removed / unchanged cards between the two
        snapshots' [Main] sections (see ``audit_card_diff``). Powers the
        compare-two-versions view in the iteration-history panel.
        """
        def _meta(it):
            return {
                "id": it.id,
                "deck_id": it.deck_id,
                "audit_version": it.audit_version,
                "verdict": it.verdict,
                "milestone": it.milestone,
                "created_at": it.created_at,
            }

        try:
            from_id = int(request.args["from_id"])
            to_id = int(request.args["to_id"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": "from_id and to_id are required integers"}), 400

        a = get_iteration(from_id, db_path=knowledge_db)
        b = get_iteration(to_id, db_path=knowledge_db)
        missing = [str(i) for i, it in ((from_id, a), (to_id, b)) if it is None]
        if missing:
            return jsonify({"error": f"iteration(s) not found: {', '.join(missing)}"}), 404

        return jsonify({
            "from": _meta(a),
            "to": _meta(b),
            "diff": audit_card_diff(a.deck_snapshot, b.deck_snapshot),
        })

    return bp
