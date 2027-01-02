"""Deck-editing + deck-info routes for the web layer.

Seven routes live here, all centered on reading/writing .dck
files and answering questions about deck contents:

- ``/api/deck_text``               (GET / PUT / DELETE)
- ``/api/import_deck``             (POST — Moxfield URL or paste)
- ``/api/deck_source``             (GET / PUT — Moxfield= metadata)
- ``/api/verify_against_source``   (GET — diff vs. live Moxfield)
- ``/api/moxfield_format``         (GET — Moxfield-paste-ready text)
- ``/api/game_changers``           (GET — Wizards' GC list)
- ``/api/deck_audit``              (GET — legality + GC scan)

Built via ``make_decks_blueprint(deck_dir, resolve_deck_path)``.

Extracted from ``web/app.py`` as part of the 2026-05-13 blueprint
refactor (tier-3 issue #3.1).
"""

from __future__ import annotations

import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import uuid4

from flask import Blueprint, current_app, jsonify, request

from ..dck_meta import line_ending
from ..dck_utils import read_deck_text

from ._helpers import (
    _bracket_from_filename,
    _normalize_pasted_deck,
    _resolve_deck_path,
    atomic_write_text,
    deck_lock,
    deck_text_version,
)
from ._http import json_object, optional_text_field, text_field
from .routes_sim import evict_finished_jobs, note_job_finished


# ---------------------------------------------------------------------------
# .dck write primitives (M2 fix, 2026-08) — see the deck_text PUT docstring
# for the WHY. The atomic writer moved to ``_helpers.atomic_write_text`` on
# 2026-08-20 when ``routes_dashboard`` became a second (marker-clearing)
# writer; the shape gate below is still specific to this blueprint, which
# remains the only route that takes raw user-pasted deck text.
# ---------------------------------------------------------------------------

def _has_main_section(text: str) -> bool:
    """True when ``text`` contains a ``[Main]`` section header.

    Header matching mirrors ``dck_utils.iter_section_lines``: the line is
    stripped and compared case-insensitively against the whole bracket
    token, so ``[MAIN]`` counts and ``[Maindeck]`` does not. Deliberately
    checks for the HEADER, not for card lines under it — an intentionally
    emptied mainboard is a legal (if bad) deck, whereas a body with no
    ``[Main]`` at all is a partial paste or a wholly different file
    format, which is what this gate is here to reject.
    """
    return any(
        line.strip().lower() == "[main]" for line in text.splitlines()
    )


#: The largest quantity one card line may carry. A Commander deck is 100
#: cards, so no real line exceeds this. Anything larger is a typo or a
#: hostile paste ("999999999 Sol Ring"): several analysis passes expand a
#: line into one entry per copy, so an unchecked quantity became a
#: multi-gigabyte allocation the next time the deck was opened.
MAX_CARD_QUANTITY = 100


def oversized_quantity_lines(
    deck_text: str, limit: int = MAX_CARD_QUANTITY,
) -> list[str]:
    """Card lines of ``deck_text`` whose quantity exceeds ``limit``.

    Every section except ``[metadata]`` is checked, through the shared
    card-line parser. Each returned line is clipped for display."""
    from ..dck_utils import parse_card_line, strip_bom
    bad: list[str] = []
    in_metadata = False
    for raw in strip_bom(deck_text).splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            in_metadata = line.lower() == "[metadata]"
            continue
        if in_metadata:
            continue
        parsed = parse_card_line(line)
        if parsed is not None and parsed[0] > limit:
            bad.append(line[:80])
    return bad


def _quantity_error(deck_text: str) -> Optional[dict]:
    """The JSON error body for a deck text with an over-limit quantity,
    or None when every line is within ``MAX_CARD_QUANTITY``."""
    bad = oversized_quantity_lines(deck_text)
    if not bad:
        return None
    return {
        "error": (f"card quantity too large (max {MAX_CARD_QUANTITY} "
                  f"per line)"),
        "lines": bad[:5],
    }


def write_built_deck(target: Path, text: str, overwrite: bool) -> None:
    """Write a freshly built deck to ``target``.

    ``overwrite=False`` creates the file EXCLUSIVELY and raises
    ``FileExistsError`` when something is already there. The build worker
    used to test ``target.exists()`` and then call the atomic writer,
    which replaces: a deck imported (or built) under the same name between
    the test and the write was silently replaced. ``overwrite=True``
    replaces atomically, as before. Serialised with the other writers of
    this deck through ``deck_lock``."""
    with deck_lock(target):
        if overwrite:
            atomic_write_text(target, text)  # R3 W-09
            return
        with open(target, "x", encoding="utf-8", newline="") as fh:
            fh.write(text)


def _bracket_tag_unverified(path: Path, text: str) -> bool:
    """Does ``path``'s ``[B<n>]`` filename tag still lack a measurement?

    True only when the deck carries a ``BracketUnverified=`` marker whose
    digit MATCHES the bracket the filename currently declares. The match
    requirement is what honors a retag without a rename route existing:
    a user who answers the warning with "you're right, it's a B4 deck"
    renames the file, the stored ``=3`` stops describing anything, and
    the warning stops — while a marker for the bracket still on the
    filename keeps flagging for as long as it is there.

    An untagged filename has nothing to be unverified about and is always
    False, marker or not. See the ``deck_text`` PUT docstring for the
    lifecycle and ``dck_meta`` for the on-disk format.
    """
    declared = _bracket_from_filename(path.name)
    if declared is None:
        return False
    from ..dck_meta import read_bracket_unverified
    return read_bracket_unverified(text) == declared


# ---------------------------------------------------------------------------
# FP-014.4 — async "Build from scratch" jobs.
#
# WHY ASYNC (the timing decision, documented):
#   build_deck (deck_builder._assemble) is NOT a cheap call. Its critical
#   path is:
#     1. fetch_average_deck / fetch_commander_page — one or two live EDHREC
#        HTTP round-trips (seconds each, and slower on a cold cache);
#     2. the lift stage — reads/builds the deck-corpus synergy matrix;
#     3. the bracket-steer loop — re-renders the deck and re-estimates the
#        bracket on EACH swap iteration, and every estimate resolves cards
#        through Scryfall (more cached I/O per card).
#   Individually any one is fine; stacked, a real build routinely exceeds the
#   3-5s a synchronous POST can safely hold before a browser or reverse-proxy
#   read-timeout risks silently dropping the response — the exact failure the
#   propose-swap async migration (#43) was built to avoid. So the build runs
#   on a background thread: POST returns a job_id immediately, the browser
#   polls a cheap GET. This mirrors routes_sim's sim-job contract.
#
# WHY A SEPARATE REGISTRY (not routes_sim's generalized one):
#   The sim-job registry carries sim-specific machinery (a disk sidecar so a
#   done REPORT survives a server restart, pod-progress plumbing) and a large
#   test surface. A build is short-lived and its result is a freshly-written
#   .dck the dashboard reloads anyway — page-reload recovery buys nothing, so
#   there's no disk sidecar here. Keeping this registry independent means the
#   sim-job tests stay untouched and green, and neither feature's failure mode
#   can leak into the other. It's the same shape (a Lock-guarded module dict),
#   just leaner.
#
# The registry is process-global (shared across Flask's threaded worker
# threads) but NOT persisted across a restart — acceptable for a single-user
# local tool, and documented.
# ---------------------------------------------------------------------------

# job_id -> {status, created_at, result, error}. status is one of
# queued|running|done|failed. ``result`` is None until done, then the JSON
# body the poll returns (deck id/name + the BuildResult summary).
_BUILD_JOBS: dict[str, dict] = {}
# One coarse lock guards every read/write of _BUILD_JOBS. Critical sections
# are tiny dict ops, so there's no meaningful contention — a poll GET waits
# microseconds at most behind a status update.
_BUILD_JOBS_LOCK = threading.Lock()
# job_id -> time.monotonic() at which the job finished. Finished jobs are
# dropped an hour later, the next time a build starts (a queued or running
# job never is). Guarded by _BUILD_JOBS_LOCK; kept beside the registry so
# the JSON the poll returns is unchanged.
_BUILD_JOBS_FINISHED: dict[str, float] = {}


def _new_build_job() -> str:
    """Register a fresh queued build job and return its uuid4-hex id."""
    job_id = uuid4().hex
    with _BUILD_JOBS_LOCK:
        evict_finished_jobs(_BUILD_JOBS, _BUILD_JOBS_FINISHED)
        _BUILD_JOBS[job_id] = {
            "status": "queued",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "result": None,
            "error": None,
        }
    return job_id


def _set_build_job(job_id: str, **fields) -> None:
    """Merge ``fields`` into a build job's record under the lock.

    No-ops on an unknown id so a late thread update can never KeyError and
    kill the worker (same guard as routes_sim._set_job)."""
    with _BUILD_JOBS_LOCK:
        rec = _BUILD_JOBS.get(job_id)
        if rec is not None:
            rec.update(fields)
            note_job_finished(job_id, rec, _BUILD_JOBS_FINISHED)


def _get_build_job(job_id: str) -> Optional[dict]:
    """Return a COPY of a build job's record, or None if unknown. A copy so
    the caller can serialize it without holding the lock or racing a worker."""
    with _BUILD_JOBS_LOCK:
        rec = _BUILD_JOBS.get(job_id)
        return dict(rec) if rec is not None else None


def _build_summary(result) -> dict:
    """Project a ``deck_builder.BuildResult`` into the JSON summary the UI
    renders after a build.

    Keeps the wire shape flat and self-describing: the manabase block carries
    the per-color have/target source counts (so the UI can show fixing
    coverage per color, not just a land total), and the personalization
    provenance (lift swaps, bracket estimate-vs-target, owned swaps, buy-list)
    is surfaced so the "building… done" state can explain WHAT the build did,
    not merely THAT it finished. All fields degrade to empty/zero when a stage
    was disabled or made no change, mirroring the CLI's summary."""
    mb = result.manabase
    # human-readable per-color "have/target" pairs, WUBRG-ordered, only for
    # colors the manabase actually targets (mono-color decks stay terse).
    coverage = {
        c: {"have": mb.sources.get(c, 0), "target": mb.targets.get(c, 0)}
        for c in "WUBRG" if c in mb.targets
    }
    return {
        "source": result.source,
        "colors": result.colors,
        "nonland_count": result.nonland_count,
        "land_count": result.land_count,
        "dropped_off_color": result.dropped_off_color,
        "manabase": {
            "land_count": mb.land_count,
            "fixing_land_count": mb.fixing_land_count,
            "basic_count": mb.basic_count,
            "kept_seed_lands": mb.kept_seed_lands,
            "degraded": mb.degraded,
            "coverage": coverage,
        },
        "bracket_target": result.bracket_target,
        "bracket_estimate": result.bracket_estimate,
        "lift_swaps": result.lift_swaps,
        "lift_skipped": result.lift_skipped,
        "steer_notes": result.steer_notes,
        "owned_swaps": result.owned_swaps,
        "buy_list": result.buy_list,
    }



def _store_import_primer(target: Path, deck_json: Optional[dict],
                         public_id: Optional[str]) -> Optional[dict]:
    """Write the primer sidecar for a URL import (R4 B-12) and describe the
    outcome for the JSON reply: ``{action, path, words, warning}`` or
    ``None`` when the import was a paste (no description to store)."""
    if not deck_json or not deck_json.get("description"):
        return None
    from ..primer import (
        primer_word_count, read_primer_sidecar, store_primer_sidecar,
    )
    warning: Optional[str] = None
    try:
        outcome = store_primer_sidecar(
            target, deck_json.get("description"), source_id=public_id or None,
        )
    except OSError as exc:
        warning = (f"primer sidecar could not be written "
                   f"({type(exc).__name__}: {exc}); the deck imported fine.")
        print(f"[import] WARN: {warning}", file=sys.stderr, flush=True)
        return {"action": "error", "path": None, "words": 0, "warning": warning}
    if outcome.action == "refused":
        warning = f"primer sidecar NOT written - {outcome.reason}"
        print(f"[import] WARN: {warning}", file=sys.stderr, flush=True)
    words = 0
    if outcome.path is not None and outcome.action != "refused":
        words = primer_word_count(read_primer_sidecar(target) or "")
    return {
        "action": outcome.action,
        "path": str(outcome.path) if outcome.path is not None else None,
        "words": words,
        "warning": warning,
    }


def _backup_before_refresh(existing: Path) -> Path:
    """Copy ``existing`` to its backup name (``dck_utils.backup_path``,
    never an existing file) and return that path. The backup does not end
    in ``.dck``, so no deck listing shows it."""
    import shutil
    from ..dck_utils import backup_path
    backup = backup_path(existing)
    shutil.copy2(existing, backup)
    return backup


def _bulk_import_each(urls: list[str], deck_dir: Path, is_user: bool,
                      result, *, id_of, label: str,
                      refresh: bool = False) -> None:
    """Import each URL through ``moxfield_import.import_deck`` and add its
    outcome to ``result`` (a ``BulkImportResult``), in the same per-URL
    shape ``bulk_import`` uses.

    ``id_of(url)`` gives the deck's stored source id (``archidekt:<n>``
    or a Moxfield public id). ``label`` names the site in messages.

    ALREADY ON DISK. ``import_deck`` replaces the card list of a deck
    that was imported before (the documented single re-pull). In a bulk
    run that silently discarded local edits: the Moxfield lane reported
    such a deck as a duplicate and left it, the Archidekt lane overwrote
    it and reported success. Both lanes now behave the same:

    - default: a deck already on disk is a skipped DUPLICATE (no fetch);
    - ``refresh=True``: it is re-imported, and the file as it was is
      copied to a backup first (``backup_path`` in the success entry).

    One failure never stops the batch. A URL repeated within the batch is
    reported as a duplicate and fetched once. Fetches are spaced by the
    importer's own politeness delay."""
    import time
    from .. import moxfield_import
    seen: set[str] = set()
    fetched = 0
    for url in urls:
        try:
            deck_id = id_of(url)
            if deck_id in seen:
                result.duplicates.append({
                    "url": url, "deck_id": deck_id,
                    "reason": "duplicate URL within this batch",
                })
                continue
            seen.add(deck_id)
            # One scan per URL: an earlier import in this batch may have
            # written (or renamed) a file.
            existing = moxfield_import._existing_moxfield_ids(
                deck_dir, is_user=is_user,
            ).get(deck_id)
            if existing is not None and not refresh:
                result.duplicates.append({
                    "url": url, "deck_id": deck_id,
                    "existing_path": str(existing),
                    "reason": f"same {label} deck already on disk",
                })
                continue
            if fetched:
                time.sleep(moxfield_import.FETCH_SLEEP_SEC)
            fetched += 1
            entry = {"url": url, "deck_id": deck_id}
            with deck_lock(existing if existing is not None else deck_dir):
                if existing is not None:
                    entry["refreshed"] = True
                    entry["backup_path"] = str(
                        _backup_before_refresh(existing))
                path = moxfield_import.import_deck(
                    url, out_dir=deck_dir, is_user=is_user,
                )
            entry["path"] = str(path)
            result.successes.append(entry)
        except Exception as exc:  # noqa: BLE001 - one bad URL, not the batch
            result.failures.append({
                "url": url, "error": f"{type(exc).__name__}: {exc}",
            })


def _bulk_import_archidekt(urls: list[str], deck_dir: Path, is_user: bool,
                           result, refresh: bool = False) -> None:
    """The Archidekt lane of a bulk import (see ``_bulk_import_each``)."""
    from .. import archidekt_client
    _bulk_import_each(
        urls, deck_dir, is_user, result,
        id_of=lambda u: f"archidekt:{archidekt_client.parse_deck_id(u)}",
        label="Archidekt", refresh=refresh,
    )


def make_decks_blueprint(deck_dir: Path) -> Blueprint:
    """Build a Flask Blueprint for the deck-edit / deck-info route
    group.

    Closes over ``deck_dir``. ``_resolve_deck_path`` is imported
    from ``_helpers.py`` directly (was a constructor parameter
    before the 2026-05-14 cleanup).
    """
    bp = Blueprint("decks", __name__)

    @bp.route("/api/deck_text", methods=["GET", "PUT", "DELETE"])
    def deck_text():
        """Read / overwrite / delete a .dck file by id.

        - GET   → {"deck", "path", "text"} for the file
        - PUT   body {"text": ...} overwrites in place
        - DELETE removes the file

        PUT hardening (M2 fix, 2026-08). This route used to be the ONE
        deck writer that did a bare ``path.write_text(new_text)``:

        - No ``Name=`` restamp: pasting deck A's text into deck B's
          editor stored ``Name=A`` under B's filename — the exact
          filename↔``Name=`` win-attribution invariant ``dck_meta``
          exists to protect (Forge reports match wins by ``Name=``;
          every aggregation queries by filename stem). Every other
          writer (import, build, snapshot, proposer) restamps; now this
          one does too, via ``dck_meta.rewrite_name(text, path.stem)``.
          ``rewrite_name`` rather than ``stamp_name_preserving_display``
          deliberately: an editor PUT edits an EXISTING deck whose
          identity is its filename — promoting a foreign pasted
          ``Name=`` into ``DisplayName=`` would relabel deck B with
          deck A's pretty name in every display surface. A
          ``DisplayName=`` already in the body passes through untouched.
        - No shape check: any non-empty string was accepted, so garbage
          (or a partial paste with no ``[Main]`` section) silently
          replaced a working deck. Now 400 with a clear message. The
          frontend always PUTs the full .dck it fetched via GET (see
          app.js runProposeSwap save path), which always carries
          ``[Main]`` — legitimate saves are unaffected.
        - No atomicity: a crash mid-``write_text`` truncated the deck.
          Now writes go to a temp file in the same directory followed by
          ``os.replace`` (atomic on POSIX and Windows within one
          filesystem). The temp name does not end in ``.dck`` so deck
          enumeration / the stale-file sweep can never see a partial
          file.

        Additive response field ``bracket_tag_unverified`` (on GET and
        PUT alike): true while the filename's ``[B<n>]`` bracket tag has
        no measurement behind it — a hand-edit can silently push a de
        facto B4 deck around under a ``[B3]`` filename, and re-estimating
        the bracket is too costly for a synchronous PUT, so the UI gets a
        hint to offer re-validation instead.

        PERSISTENCE (2026-08-20). This used to be computed fresh per
        request as "did THIS save change the mainboard?", which made it
        true for exactly one response: the user clicked "Save changes" a
        second time without touching anything, the route compared the
        just-written text against itself, answered false, and the warning
        disappeared while the tag stayed just as unverified — the
        pool-poisoning path the hint exists to close, reopened by the
        most natural next click (Playwright smoke, 2026-08-20). The state
        now outlives the request in the deck's own ``[metadata]`` block
        as ``BracketUnverified=<n>`` (see ``dck_meta``), so every later
        GET/PUT reports it regardless of what that request changed. It is
        cleared by the flow that actually re-verifies the bracket — the
        dashboard's ``bracket_estimate`` agreeing with the declared tag
        (``routes_dashboard._clear_verified_bracket_marker``) — or by the
        user renaming the file to a different ``[B<n>]``, which makes the
        stored digit stale by construction.

        The marker is read from the ON-DISK text, not from the submitted
        body: the editor round-trips the file through a textarea, so a
        user who deletes the line by hand would otherwise dismiss a
        safety warning by editing around it. It is re-stamped into the
        text being written, so it survives the save.
        """
        deck_id = request.args.get("deck")
        explicit = request.args.get("path")
        path = _resolve_deck_path(deck_dir, deck_id, explicit)
        if path is None:
            return jsonify({
                "error": "deck not found",
                "deck": deck_id, "path": explicit,
            }), 404

        if request.method == "GET":
            try:
                text = read_deck_text(path)
            except OSError as exc:
                return jsonify({"error": str(exc)}), 500
            return jsonify({
                "deck": deck_id,
                "path": str(path),
                "text": text,
                "bracket_tag_unverified": _bracket_tag_unverified(
                    path, text,
                ),
                # Additive: fingerprint of ``text``. Send it back as
                # ``base_version`` on PUT to have a save refused (409)
                # when the file changed since this read.
                "version": deck_text_version(text),
            })

        if request.method == "PUT":
            # silent=True (not force=True): the app-level before_request
            # gate already guarantees Content-Type: application/json for
            # mutating methods, so parsing honors the header; a malformed
            # body surfaces as None -> 400 rather than an exception.
            payload, bad_body = json_object()
            if bad_body is not None:
                return bad_body
            new_text = text_field(payload, "text")
            base_version = optional_text_field(payload, "base_version")
            if not new_text.strip():
                return jsonify({"error": "text is empty"}), 400
            if not _has_main_section(new_text):
                return jsonify({
                    "error": (
                        "deck text has no [Main] section - refusing to "
                        "overwrite the deck with what looks like a "
                        "partial paste"
                    ),
                }), 400
            too_many = _quantity_error(new_text)
            if too_many is not None:
                return jsonify(too_many), 400

            from ..dck_meta import rewrite_name

            # THE restamp. Pasted text carries whatever deck's Name= it
            # was copied from; the file's identity is its filename.
            new_text = rewrite_name(new_text, path.stem)

            # Card names as Forge accepts them (2026-12-28). A pasted or
            # hand-typed "Front // Back" line makes Forge drop the card,
            # so the save writes the front face (a split card keeps both
            # halves) and the response says which lines changed and
            # which two-part names had no card data to decide by.
            from ..forge_names import forge_names_text
            name_fix = forge_names_text(new_text)
            new_text = name_fix.text

            # Bonus hint (additive, never blocks the save): a
            # bracket-tagged filename whose mainboard just changed may
            # no longer match its declared bracket. Comparing two
            # {name: qty} maps is pure string work — no Scryfall, no
            # bracket re-estimation on the request path. Only pays the
            # pre-image read when the filename actually carries a tag,
            # and a read failure degrades to "no hint", never a 500.
            #
            # The verdict is the OR of "this save changed the mainboard"
            # and "a previous save already marked the tag unverified and
            # nothing has re-verified it since" — the second half is what
            # survives a no-op re-save. When neither holds we actively
            # strip any marker still in the text, which is how a marker
            # left behind by a tag rename (stored digit != current tag)
            # gets swept.
            #
            # The whole read-compare-write runs under the deck's lock
            # (``deck_lock``), so a concurrent writer of the same file
            # (another save, the Moxfield-source line, the dashboard's
            # marker clear) cannot land in between and be reverted.
            #
            # STALE-EDITOR CHECK (additive). GET returns a ``version``
            # fingerprint; a PUT that sends it back as ``base_version``
            # is refused with 409 when the file on disk no longer matches
            # (changed in a second tab, by a re-import, a build, the CLI).
            # Without the field the save is last-writer-wins as before,
            # which keeps scripted callers working. A deck DELETED since
            # it was opened is a 404 either way; the save used to
            # recreate it.
            from .. import dck_meta, dck_utils
            from ..dck_utils import strip_bom
            bracket_tag_unverified = False
            declared = _bracket_from_filename(path.name)
            with deck_lock(path):
                try:
                    old_text = read_deck_text(path)
                except FileNotFoundError:
                    return jsonify({
                        "error": "deck not found",
                        "deck": deck_id, "path": explicit,
                    }), 404
                except OSError:
                    old_text = None
                if (base_version is not None and old_text is not None
                        and deck_text_version(old_text) != base_version):
                    return jsonify({
                        "error": (
                            "the deck changed on disk after it was "
                            "loaded; nothing was saved. Reload the deck "
                            "and apply the edit again."
                        ),
                        "deck": deck_id,
                        "current_version": deck_text_version(old_text),
                    }), 409
                if declared is not None:
                    # The pre-image goes through the same name fix, so a
                    # save that only renames "Front // Back" lines is not
                    # a mainboard change.
                    changed = old_text is not None and (
                        dck_utils.main_card_quantities(
                            forge_names_text(old_text).text)
                        != dck_utils.main_card_quantities(new_text)
                    )
                    still_marked = (
                        dck_meta.read_bracket_unverified(old_text) == declared
                    )
                    bracket_tag_unverified = changed or still_marked
                    new_text = (
                        dck_meta.set_bracket_unverified(new_text, declared)
                        if bracket_tag_unverified
                        else dck_meta.clear_bracket_unverified(new_text)
                    )

                try:
                    atomic_write_text(path, new_text)
                except OSError as exc:
                    return jsonify({"error": str(exc)}), 500
            return jsonify({
                "deck": deck_id,
                "path": str(path),
                "saved": True,
                "bracket_tag_unverified": bracket_tag_unverified,
                # Additive: fingerprint of the text now on disk, the
                # ``base_version`` for the editor's next save.
                "version": deck_text_version(strip_bom(new_text)),
                # Additive (2026-12-28): what the Forge-name fix did.
                "forge_names": {
                    "changed": [
                        {"old": old, "new": new}
                        for old, new in name_fix.changes
                    ],
                    "unresolved": list(name_fix.unresolved),
                },
            })

        # DELETE (under the deck's lock: never between another writer's
        # read and its write, which would recreate the file).
        try:
            with deck_lock(path):
                path.unlink()
        except OSError as exc:
            return jsonify({"error": str(exc)}), 500
        # The primer sidecar goes with its deck (R3 F-07, 2026-09-03): an
        # orphaned `<stem>.primer.md` used to be inherited by whatever
        # deck next landed under the same stem.
        from ..primer import primer_sidecar_path
        sidecar = primer_sidecar_path(path)
        sidecar_deleted = False
        if sidecar.exists():
            try:
                sidecar.unlink()
                sidecar_deleted = True
            except OSError as exc:
                current_app.logger.warning(
                    "primer sidecar for %s not deleted: %s", path.name, exc,
                )
        return jsonify({"deck": deck_id, "deleted": True,
                        "sidecar_deleted": sidecar_deleted})

    @bp.route("/api/import_deck", methods=["POST"])
    def import_deck():
        """Create a new .dck under deck_dir from either a Moxfield URL
        or a paste of the deck text.

        Body: ``{"name": "<display>", "moxfield_url": "<url>"}``  OR
              ``{"name": "<display>", "paste_text": "<.dck, MTGA
              export, CSV, or plain card lines>"}``

        Filename is derived from ``name`` with a ``[USER]`` prefix and
        ``[B?]`` suffix so the deck shows up in the user-only sidebar.
        """
        # silent=True (not force=True): the app-level before_request gate
        # already guarantees Content-Type: application/json here, so
        # parsing honors the header; malformed JSON -> None -> 400.
        payload, bad_body = json_object()
        if bad_body is not None:
            return bad_body

        name = text_field(payload, "name").strip()
        url = text_field(payload, "moxfield_url").strip()
        paste = text_field(payload, "paste_text").strip()
        # Bracket must be a valid Commander bracket (1..5). The value
        # is baked into the filename as a "[B<n>]" suffix, and
        # ``_bracket_from_filename`` downstream only recognizes
        # single-digit 1..5 — an unvalidated "[B9]" (or "[B-1]")
        # filename would silently break bracket resolution for the
        # deck's whole lifetime. Absent/empty means "not specified"
        # and defaults to 3 (Clash); an explicitly-provided bad
        # value is a client error and gets a 400.
        bracket_raw = payload.get("bracket")
        if bracket_raw in (None, ""):
            bracket = 3
        else:
            try:
                bracket = int(bracket_raw)
            except (TypeError, ValueError):
                return jsonify({
                    "error": "bracket must be an integer 1..5",
                }), 400
            if bracket not in (1, 2, 3, 4, 5):
                return jsonify({
                    "error": "bracket must be an integer 1..5",
                }), 400

        if not url and not paste:
            return jsonify({
                "error": "need moxfield_url (a Moxfield or Archidekt URL) or paste_text",
            }), 400

        deck_text_out: str
        derived_name = name
        deck_json: Optional[dict] = None
        public_id: Optional[str] = None
        if url:
            # Host-dispatched (2026-10-02, see _helpers.fetch_deck_from_url):
            # an Archidekt URL used to be read as a Moxfield id.
            from ._helpers import fetch_deck_from_url
            source_label = "Moxfield"
            try:
                from ..moxfield_import import _insert_metadata_lines, to_dck
                try:
                    deck_json, public_id, provenance, source_label = (
                        fetch_deck_from_url(url))
                except ValueError as exc:
                    # R3 W-06: not a deck URL / id — a client error,
                    # never a fetch of a nonsense path.
                    return jsonify({"error": str(exc)}), 400
                deck_text_out = _insert_metadata_lines(to_dck(deck_json), provenance)
                if not derived_name:
                    derived_name = deck_json.get("name", "Imported")
            except Exception as exc:
                return jsonify({
                    "error": f"{source_label} fetch failed",
                    "detail": f"{type(exc).__name__}: {exc}",
                }), 502
        else:
            # Paste path. `_normalize_pasted_deck` auto-detects and
            # accepts .dck format (with [Main] sections), MTGA/Arena
            # exports, CSV card lists, and the plain Moxfield
            # bulk-paste line list — all converge on the same .dck
            # intermediate the writers below consume.
            from ..import_formats import ImportFormatError
            try:
                deck_text_out = _normalize_pasted_deck(paste)
            except ImportFormatError as exc:
                # A paste positively detected as Arena/CSV had a bad
                # line. The error message names the offending line —
                # surface it as a client error, never a stacktrace.
                return jsonify({
                    "error": "could not parse pasted deck list",
                    "detail": str(exc),
                }), 400
            if not derived_name:
                derived_name = "Pasted Deck"

        # A quantity no deck can hold ("999999999 Sol Ring") is refused
        # here, before the deck exists (see MAX_CARD_QUANTITY).
        too_many = _quantity_error(deck_text_out)
        if too_many is not None:
            return jsonify(too_many), 400

        # Filename: [USER] <name> [B<bracket>].dck. ONE sanitizer with
        # the CLI importer (R3 W-05, 2026-09-03): the route's own regex
        # let newlines, tabs, control bytes and RTL overrides into
        # filenames (a newline split ``Name=`` across two lines), and a
        # NUL / 300-char name reached ``exists()`` / ``write_text`` and
        # rendered as an HTML 500. Those two are client errors.
        import re as _re
        from ..moxfield_import import _MAX_STEM_LEN, safe_filename
        if "\x00" in derived_name:
            return jsonify({"error": "name contains a NUL byte"}), 400
        if len(derived_name) > _MAX_STEM_LEN:
            return jsonify({
                "error": f"name too long ({len(derived_name)} chars; "
                         f"max {_MAX_STEM_LEN})",
            }), 400
        safe = safe_filename(derived_name)
        if not safe.lower().startswith("[user]"):
            safe = f"[USER] {safe}"
        if not _re.search(r"\[B\d\]$", safe):
            safe = f"{safe} [B{bracket}]"
        filename = f"{safe}.dck"
        target = deck_dir / filename

        if target.exists():
            return jsonify({
                "error": "deck with this name already exists",
                "filename": filename,
            }), 409
        # (The exists() check above is advisory; the ``open(..., "x")``
        # below is the real guard — R3 W-09 closed the exists→write race.)
        # Stamp Name= from the final filename stem so Forge's deck picker
        # and every name-keyed pipeline (compare_versions, pool_curator)
        # can map this file back to itself even when the sanitizer above
        # rewrote characters the Moxfield name contained (':', emoji, ...).
        # The pretty name is preserved as DisplayName= for the status CLI;
        # bare pastes with no Name= get one synthesized from the stem.
        from ..dck_meta import stamp_name_preserving_display
        deck_text_out = stamp_name_preserving_display(
            deck_text_out, target.stem,
        )
        try:
            # Defensive: a fresh checkout or first-run-after-config-change
            # may not have created the deck dir yet. Create parents so
            # the import doesn't fail with ENOENT on a missing parent.
            target.parent.mkdir(parents=True, exist_ok=True)
            # Exclusive create: two concurrent imports of one name cannot
            # both pass ``exists()`` and then both write (R3 W-09).
            with open(target, "x", encoding="utf-8", newline="") as fh:
                fh.write(deck_text_out)
        except FileExistsError:
            return jsonify({
                "error": "deck with this name already exists",
                "filename": filename,
            }), 409
        except OSError as exc:
            return jsonify({"error": str(exc)}), 500
        # Primer sidecar for the UI import lane (R4 B-12, 2026-09-16): the
        # CLI's Moxfield and Archidekt lanes have written one since R3
        # F-06, but this route dropped ``deck_json["description"]`` on the
        # floor, so every desktop-imported deck answered ``commander
        # adopt`` with "no primer sidecar found — common (~75 %)" and had
        # no ``stated`` intent. Same WARN-on-refused handling as the CLI;
        # a sidecar I/O failure never unwinds the import that succeeded.
        primer_info = _store_import_primer(target, deck_json, public_id)
        return jsonify({
            "id": target.stem,
            "name": _re.sub(r"^\[USER\]\s*", "", target.stem),
            "filename": filename,
            "path": str(target),
            "primer": primer_info,
        })

    @bp.route("/api/build_deck", methods=["POST"])
    def build_deck_route():
        """FP-014.4 — build a legal 99 from a commander + target bracket.

        Body::

            {"commander": "Krenko, Mob Boss", "bracket": 3,
             "partner": "optional second commander (partner pair)",
             "overwrite": false,
             "options": {"no_lift": false, "no_steer": false,
                         "owned_bias": true}}

        A build whose name and bracket match a deck already on disk is
        refused with 409 unless ``overwrite`` is true: the filename is
        derived from the name and bracket alone, so "build Krenko B3
        again" used to replace a deck the user had since edited by hand.

        ASYNC (see the module-level rationale): a real build hits EDHREC plus
        the lift/steer loops and can outlast a synchronous POST's safe
        connection window. So validation happens HERE, on the request thread
        (bad commander/bracket -> immediate 4xx), and only the long
        _assemble() call moves to a background thread. Returns ``{"job_id"}``
        (HTTP 202); the client polls ``GET /api/build_job/<id>``.

        The written .dck goes through the SAME contract the import path uses —
        ``deck_dir / f"{result.stem}.dck"`` where the stem is
        ``[USER] <name> [B<n>]`` and ``Name=`` is already stamped to match it
        (deck_builder stamps it) — so the dashboard sidebar, bracket
        resolution, and the improve loop all accept the output unchanged.
        """
        # silent=True: the app-wide before_request gate already guarantees
        # Content-Type: application/json for POST, so a malformed body
        # surfaces as None -> 400 rather than an exception.
        payload, bad_body = json_object()
        if bad_body is not None:
            return bad_body

        commander = text_field(payload, "commander").strip()
        if not commander:
            return jsonify({"error": "commander is required"}), 400

        # Optional partner (FP-014 second cut). Validated LIKE commander —
        # when the key is present it must be a non-empty string; absent/None
        # means a classic single-commander build (byte-identical path in the
        # assembler). Partner-ABILITY legality is the assembler's job (its
        # offline-detection policy), but "same card twice" is a plain client
        # error we can reject synchronously here, matching the endpoint's
        # validate-on-request-thread contract.
        partner_raw = payload.get("partner")
        partner = None
        if partner_raw is not None:
            if not isinstance(partner_raw, str) or not partner_raw.strip():
                return jsonify({
                    "error": "partner must be a non-empty string when present",
                }), 400
            partner = partner_raw.strip()
            if partner.lower() == commander.lower():
                return jsonify({
                    "error": "partner must be a different card from commander",
                }), 400

        # Bracket 1..5. Absent/empty defaults to 3 (Clash) — matches the
        # import route and the CLI default. An explicitly-bad value is a
        # client error (a nonsense bracket would steer the build into a
        # meaningless target), so 400 it rather than silently coercing.
        bracket_raw = payload.get("bracket")
        if bracket_raw in (None, ""):
            bracket = 3
        else:
            try:
                bracket = int(bracket_raw)
            except (TypeError, ValueError):
                return jsonify({"error": "bracket must be an integer 1..5"}), 400
            if bracket not in (1, 2, 3, 4, 5):
                return jsonify({"error": "bracket must be an integer 1..5"}), 400

        # Options: each toggle is a bool with a build-appropriate default.
        # Personalization is the POINT of a from-scratch build, so lift + steer
        # are ON unless the user opts out; owned-bias is ON but only bites when
        # a collection is actually registered (resolved in the worker).
        opts = payload.get("options") or {}
        if not isinstance(opts, dict):
            return jsonify({"error": "options must be an object"}), 400
        no_lift = bool(opts.get("no_lift", False))
        no_steer = bool(opts.get("no_steer", False))
        owned_bias = bool(opts.get("owned_bias", True))
        # Optional display name; defaults inside _assemble to "<commander>
        # Build". Kept here so the UI can offer a rename field later without
        # an API change.
        display_name = text_field(payload, "name").strip() or None

        overwrite = payload.get("overwrite", False)
        if not isinstance(overwrite, bool):
            return jsonify({"error": "overwrite must be a boolean"}), 400
        if not overwrite:
            # Same stem rule as deck_builder._assemble. The worker checks
            # the stem the build actually produced as well, so this is the
            # early, synchronous answer and not the only guard.
            from ..moxfield_import import safe_filename
            if display_name:
                predicted_name = display_name
            elif partner is not None:
                predicted_name = f"{commander} + {partner} Build"
            else:
                predicted_name = f"{commander} Build"
            predicted = f"[USER] {safe_filename(predicted_name)} [B{bracket}].dck"
            try:
                taken = (deck_dir / predicted).exists()
            except (OSError, ValueError):
                taken = False
            if taken:
                return jsonify({
                    "error": "deck with this name already exists",
                    "filename": predicted,
                    "hint": "send overwrite: true to replace it, or "
                            "choose another name",
                }), 409

        job_id = _new_build_job()

        def _worker():
            # Runs on a background daemon thread. EVERY path MUST land the job
            # in a terminal state (done/failed) — a thread that died without
            # updating the registry would leave the client polling forever.
            _set_build_job(job_id, status="running")
            try:
                # Import at call time (not module load) so a test's
                # monkeypatch of commander_builder.deck_builder._assemble is
                # honored — re-reading the attribute here resolves the patched
                # object. _assemble (not build_deck) because we need the full
                # BuildResult for the summary, not just the .dck text.
                from .. import deck_builder
                from .. import collection as collection_store

                # Owned-bias only means anything with a registered collection.
                # load_collection() returns None when unconfigured, so pass a
                # path only when one exists AND the toggle is on — otherwise
                # the whole owned-aware stage (and its buy-list) stays inert,
                # exactly as --no-owned-bias would leave it.
                coll_path = None
                if owned_bias and collection_store.load_collection() is not None:
                    coll_path = collection_store.collection_path()

                result = deck_builder._assemble(
                    commander,
                    bracket,
                    coll_path,
                    partner=partner,
                    name=display_name,
                    enable_lift=not no_lift,
                    enable_steer=not no_steer,
                    owned_bias=owned_bias,
                    # Read the lift corpus from the same dir we write into —
                    # the pool the harvester/improve loop share (mirrors the
                    # commander-build CLI).
                    deck_dir=deck_dir,
                )

                # Write via the import path's invariant: stem-named file, Name=
                # already stamped to the stem inside _assemble. An existing
                # deck is replaced only when the request asked for it; the
                # request thread answered 409 for the predicted name, and
                # this covers a deck that appeared while the build ran or a
                # stem that differs from the prediction.
                deck_dir.mkdir(parents=True, exist_ok=True)
                target = deck_dir / f"{result.stem}.dck"
                # ``write_built_deck`` creates exclusively unless the
                # request asked to overwrite, so a deck that appears
                # between any check and the write is never replaced.
                try:
                    write_built_deck(target, result.text, overwrite)
                except FileExistsError:
                    _set_build_job(
                        job_id, status="failed",
                        error=f"{target.name} already exists. Nothing was "
                              f"written. Build again with overwrite to "
                              f"replace it, or choose another name.",
                    )
                    return

                import re as _re
                _set_build_job(job_id, status="done", result={
                    "id": target.stem,
                    "name": _re.sub(r"^\[USER\]\s*", "", target.stem),
                    "filename": target.name,
                    "path": str(target),
                    "summary": _build_summary(result),
                })
            except ValueError as exc:
                # Clean, user-facing build error (e.g. "cannot build: no
                # EDHREC data for <commander>", or a bad bracket that slipped
                # past validation). Surface the message, no stacktrace.
                _set_build_job(job_id, status="failed", error=str(exc))
            except Exception as exc:  # noqa: BLE001 — never die silently
                _set_build_job(
                    job_id, status="failed",
                    error=f"{type(exc).__name__}: {exc}",
                )

        # daemon=True: a build thread must never keep the process alive at
        # shutdown. Losing an in-flight build on restart is acceptable (the
        # user just rebuilds); nothing persistent is at stake.
        threading.Thread(
            target=_worker, name=f"build-{job_id[:8]}", daemon=True,
        ).start()
        return jsonify({"job_id": job_id}), 202

    @bp.route("/api/build_job/<job_id>", methods=["GET"])
    def build_job(job_id: str):
        """Poll a background build job's status.

        GET (exempt from the JSON content-type gate, which only guards
        mutating methods). Returns::

            {"job_id", "status": queued|running|done|failed,
             "created_at", "result": {...}|null, "error": str|null}

        ``result`` is the deck id/name + BuildResult summary, embedded once
        ``status == "done"``. Unknown id -> 404. Unlike sim jobs there's no
        disk re-attach: a build is short-lived and its output is the .dck
        itself, so a lost in-memory record just means "rebuild".
        """
        rec = _get_build_job(job_id)
        if rec is None:
            return jsonify({"error": "job not found", "job_id": job_id}), 404
        body = dict(rec)
        body["job_id"] = job_id
        return jsonify(body)

    @bp.route("/api/bulk_import", methods=["POST"])
    def bulk_import_route():
        """Import many Moxfield or Archidekt URLs at once.

        Body: ``{"urls": ["https://moxfield.com/decks/a", ...],
                 "is_user": true, "refresh": false}``

        A deck that is already on disk (same Moxfield or Archidekt id) is
        reported under ``duplicates`` and left untouched. ``refresh: true``
        re-imports it instead; the file as it was is copied to a backup
        first and the success entry carries ``refreshed`` and
        ``backup_path``.

        An Archidekt URL goes through ``moxfield_import.import_deck``, the
        same host dispatch the single import uses. ``bulk_import`` itself
        reads every URL as a Moxfield id, so an Archidekt URL used to
        fetch the Moxfield deck that happened to share its number.

        Wraps the same ``bulk_import`` library function the
        ``commander-bulk-import`` CLI uses, so the politeness contract
        (FETCH_SLEEP_SEC between requests) and dedup behavior are
        shared. Response is the JSON form of ``BulkImportResult``:

            {
              "successes": [{url, deck_id, path}, ...],
              "duplicates": [{url, deck_id, existing_path, reason}, ...],
              "failures":  [{url, error}, ...],
              "total": int, "success_count": int,
              "duplicate_count": int, "failure_count": int
            }

        Status code is 200 even with partial failures — the per-URL
        outcomes tell the UI what to render. 400 only on bad input.
        502 when EVERY url failed (likely network down).
        """
        # silent=True (not force=True): the app-level before_request gate
        # already guarantees Content-Type: application/json here, so
        # parsing honors the header; malformed JSON -> None -> 400.
        payload, bad_body = json_object()
        if bad_body is not None:
            return bad_body

        urls = payload.get("urls")
        if not isinstance(urls, list) or not all(
            isinstance(u, str) for u in urls
        ):
            return jsonify({
                "error": "urls must be a list of strings",
            }), 400

        is_user = bool(payload.get("is_user", True))
        # ``refresh`` (optional, default false): re-import decks that are
        # already on disk instead of skipping them. Each refreshed deck
        # is backed up first. Strictly a boolean: a truthy string must
        # not switch on the one mode that overwrites.
        refresh = payload.get("refresh", False)
        if not isinstance(refresh, bool):
            return jsonify({"error": "refresh must be a boolean"}), 400

        # Hard cap to keep the request bounded — a 1000-URL paste at
        # 1s/fetch would block the worker for ~17 min. Surface the
        # cap to the client rather than silently truncating.
        MAX_BULK_URLS = 50
        if len(urls) > MAX_BULK_URLS:
            return jsonify({
                "error": f"too many urls - max {MAX_BULK_URLS} per request",
                "received": len(urls),
            }), 400

        from .. import moxfield_import as _mox
        from ..archidekt_client import is_archidekt_url
        archidekt_urls = [u.strip() for u in urls if is_archidekt_url(u)]
        moxfield_urls = [u for u in urls if not is_archidekt_url(u)]
        # With ``refresh``, Moxfield decks already on disk leave the
        # ``bulk_import`` lane (which always skips them) and are
        # re-imported one by one, with a backup, like the Archidekt ones.
        refresh_urls: list[str] = []
        if refresh:
            on_disk = _mox._existing_moxfield_ids(deck_dir, is_user=is_user)
            keep: list[str] = []
            for u in moxfield_urls:
                try:
                    known = _mox.parse_deck_id(u.strip()) in on_disk
                except Exception:  # noqa: BLE001 - bulk_import reports it
                    known = False
                (refresh_urls if known else keep).append(u)
            moxfield_urls = keep
        result = _mox.bulk_import(
            moxfield_urls, out_dir=deck_dir, is_user=is_user,
        )
        _bulk_import_each(
            [u.strip() for u in refresh_urls], deck_dir, is_user, result,
            id_of=_mox.parse_deck_id, label="Moxfield", refresh=True,
        )
        _bulk_import_archidekt(
            archidekt_urls, deck_dir, is_user, result, refresh=refresh,
        )

        # If at least one URL was provided AND every one failed, surface
        # 502 so the UI can warn about network rather than just showing
        # an empty success table.
        if result.total > 0 and result.failure_count == result.total:
            return jsonify(result.to_dict()), 502
        return jsonify(result.to_dict())

    @bp.route("/api/deck_source", methods=["GET", "PUT"])
    def deck_source():
        """Get or set the Moxfield source URL attached to a deck.

        The deck's source URL is stored as a ``Moxfield=<publicId>``
        line in the [metadata] section of the .dck file (same shape
        moxfield_import already writes). This endpoint lets the UI:

        - GET: read the current source URL (None if unattached)
        - PUT: attach / update the source URL for an already-imported
          deck so future "verify against source" workflows can diff
          our local copy against the live Moxfield deck.
        """
        deck_id = request.args.get("deck")
        explicit = request.args.get("path")
        path = _resolve_deck_path(deck_dir, deck_id, explicit)
        if path is None:
            return jsonify({"error": "deck not found"}), 404

        import re as _re
        # ``[^\r\n]`` rather than ``.`` (R4 B-09, 2026-09-16): ``.``
        # matches a carriage return, so on a CRLF deck the replace ate
        # the CR and the clear left one bare-LF line -- the W-10 defect
        # ``dck_meta._NAME_LINE`` was rewritten to avoid; the inserted
        # line uses the file's own ending for the same reason.
        source_line = _re.compile(r"^Moxfield=([^\r\n]+)(?=\r?$)", _re.MULTILINE)

        if request.method == "GET":
            try:
                text = read_deck_text(path)
            except OSError as exc:
                return jsonify({"error": str(exc)}), 500
            existing = source_line.search(text)
            mox_id = existing.group(1).strip() if existing else None
            return jsonify({
                "deck": deck_id,
                "moxfield_id": mox_id,
                "moxfield_url": (
                    f"https://moxfield.com/decks/{mox_id}"
                    if mox_id else None
                ),
            })

        # PUT -- update / clear the Moxfield URL.
        #
        # The request is parsed and validated BEFORE the deck is read, and
        # the read-modify-write then runs under the deck's lock. The file
        # used to be read first, so an editor save landing between that
        # read and the write below was reverted to the older text.
        payload, bad_body = json_object()
        if bad_body is not None:
            return bad_body

        url = text_field(payload, "moxfield_url").strip()
        mox_id = None
        if url:
            # R3 W-01 (2026-09-03): the value used to land in [metadata]
            # verbatim -- a multi-line payload wrote Protect= /
            # PoliticsGuard=off / a second [Main] section, and any pasted
            # URL without /decks/<id> became ``Moxfield=<raw url>``.
            # ``parse_deck_id`` now accepts only a Moxfield URL or an id
            # of the shape ``[A-Za-z0-9_-]+`` (ValueError otherwise).
            # An Archidekt URL also has a /decks/<id> path, so
            # ``parse_deck_id`` read it as a Moxfield id and the deck was
            # stamped ``Moxfield=<archidekt number>``. This line only ever
            # holds a Moxfield id.
            from ..archidekt_client import is_archidekt_url
            if is_archidekt_url(url):
                return jsonify({
                    "error": "this is an Archidekt URL; the deck source "
                             "takes a Moxfield deck URL or id",
                }), 400
            try:
                from ..moxfield_import import parse_deck_id
                mox_id = parse_deck_id(url)
            except Exception as exc:
                return jsonify({
                    "error": "could not parse Moxfield URL",
                    "detail": str(exc),
                }), 400

        with deck_lock(path):
            try:
                text = read_deck_text(path)
            except FileNotFoundError:
                return jsonify({"error": "deck not found"}), 404
            except OSError as exc:
                return jsonify({"error": str(exc)}), 500
            existing = source_line.search(text)

            if mox_id is not None:
                new_meta = f"Moxfield={mox_id}"
                nl = line_ending(text)  # R4 B-09
                if existing:
                    text = _re.sub(
                        r"^Moxfield=[^\r\n]*(?=\r?$)", new_meta, text,
                        count=1, flags=_re.MULTILINE,
                    )
                else:
                    # Insert under [metadata]; create the section if
                    # missing.
                    if "[metadata]" in text.lower():
                        text = _re.sub(
                            r"(\[metadata\][^\n]*\n)",
                            lambda m: f"{m.group(1)}{new_meta}{nl}", text,
                            count=1, flags=_re.IGNORECASE,
                        )
                    else:
                        text = f"[metadata]{nl}{new_meta}{nl}{nl}" + text
                try:
                    atomic_write_text(path, text)  # R3 W-09
                except OSError as exc:
                    return jsonify({"error": str(exc)}), 500
                return jsonify({
                    "deck": deck_id, "moxfield_id": mox_id,
                    "moxfield_url": f"https://moxfield.com/decks/{mox_id}",
                })

            # Empty URL -> clear the metadata line.
            if existing:
                text = _re.sub(
                    r"^Moxfield=[^\r\n]*\r?\n?", "", text, count=1,
                    flags=_re.MULTILINE,
                )
                try:
                    atomic_write_text(path, text)  # R3 W-09
                except OSError as exc:
                    return jsonify({"error": str(exc)}), 500
        return jsonify({
            "deck": deck_id, "moxfield_id": None, "moxfield_url": None,
        })

    @bp.route("/api/verify_against_source")
    def verify_against_source():
        """Diff the local deck against the live Moxfield deck it was
        imported from. Surfaces any drift so the user can sync back.

        Returns:
            {
              "deck": "<id>",
              "source_url": "...",
              "in_local_only": [...],   # cards in our copy, not Moxfield
              "in_remote_only": [...],  # cards on Moxfield, not local
              "matched": int,
              "commander_changed": bool,  # [Commander] section drifted
              "local_commanders": [...],  # names in our [Commander]
              "remote_commanders": [...], # names in Moxfield's
            }

        The commander_* fields exist because ``diff_deck_text`` only
        reads the [Main] section — a commander swap on Moxfield (e.g.
        the user re-helmed the deck) used to report "no drift" here,
        which is exactly the change that invalidates every sim result
        and EDHREC recommendation downstream. Additive fields only, so
        pre-existing consumers of the response keep working.
        """
        deck_id = request.args.get("deck")
        explicit = request.args.get("path")
        path = _resolve_deck_path(deck_dir, deck_id, explicit)
        if path is None:
            return jsonify({"error": "deck not found"}), 404
        try:
            text = read_deck_text(path)
        except OSError as exc:
            return jsonify({"error": str(exc)}), 500
        import re as _re
        m = _re.search(r"^Moxfield=(.+)$", text, _re.MULTILINE)
        if not m:
            return jsonify({
                "error": "no Moxfield source attached",
                "hint": "PUT /api/deck_source first",
            }), 400
        mox_id = m.group(1).strip()
        from ..moxfield_import import MOXFIELD_ID_RE
        if not MOXFIELD_ID_RE.match(mox_id):
            # R3 W-06: a hand-edited Moxfield= line is not an id; it must
            # never be spliced into the upstream URL path.
            return jsonify({
                "error": "the deck's Moxfield= line is not a Moxfield id",
                "moxfield_id": mox_id,
                "hint": "PUT /api/deck_source with the deck's URL to fix it",
            }), 400
        try:
            from ..moxfield_import import fetch_deck, to_dck
            deck_json = fetch_deck(mox_id)
            remote_text = to_dck(deck_json)
        except Exception as exc:
            return jsonify({
                "error": "Moxfield fetch failed",
                "detail": f"{type(exc).__name__}: {exc}",
            }), 502

        from ..compare_versions import diff_deck_text
        diff = diff_deck_text(text, remote_text)

        # diff_deck_text is [Main]-only by design (it diffs the 99),
        # so compare the [Commander] section separately. Reuses
        # intent's parser — it already strips qty prefixes and
        # ``|SET|CN`` edition suffixes, so a reprint on Moxfield
        # doesn't false-positive as a commander swap; only a NAME
        # change does. Compare as case-folded sets: partner
        # commanders can legitimately appear in either order, and
        # to_dck vs. our importer may disagree on casing.
        from ..intent import _parse_commander_names
        local_commanders = _parse_commander_names(text)
        remote_commanders = _parse_commander_names(remote_text)
        commander_changed = (
            {c.casefold() for c in local_commanders}
            != {c.casefold() for c in remote_commanders}
        )

        return jsonify({
            "deck": deck_id,
            "source_url": f"https://moxfield.com/decks/{mox_id}",
            "in_local_only": diff["removed"],
            "in_remote_only": diff["added"],
            "matched": int(diff["unchanged_count"][0]) if diff["unchanged_count"] else 0,
            # Additive fields (2026-07 fix) — see docstring. Old and
            # new names ship alongside the bool so the UI can say
            # WHICH commander changed, not just that one did.
            "commander_changed": commander_changed,
            "local_commanders": local_commanders,
            "remote_commanders": remote_commanders,
        })

    @bp.route("/api/moxfield_format")
    def moxfield_format():
        """Return the deck rendered as a Moxfield-paste-ready string
        (newline-joined card lines). Excludes the [metadata] block."""
        deck_id = request.args.get("deck")
        explicit = request.args.get("path")
        path = _resolve_deck_path(deck_dir, deck_id, explicit)
        if path is None:
            return jsonify({"error": "deck not found"}), 404
        from ..moxfield_push import (
            dck_to_textarea, non_deck_note, non_deck_section_counts,
        )
        try:
            text = dck_to_textarea(path)
            left_out = non_deck_section_counts(path)
        except Exception as exc:  # pragma: no cover
            return jsonify({"error": str(exc)}), 500
        # 2027-01-01 (additive): the text holds only the commander(s) and
        # the main deck. ``left_out`` counts the sideboard / considering
        # lines that stayed behind ({} when none); ``left_out_note`` is
        # the sentence the page shows, or null.
        return jsonify({
            "deck": deck_id, "text": text,
            "left_out": left_out,
            "left_out_note": non_deck_note(left_out),
        })

    @bp.route("/api/game_changers")
    def game_changers_route():
        """Return the loaded Game Changers list. Used by the topbar
        Game Changers button + by the dashboard to flag in-deck cards."""
        from .. import bracket_rules
        from ..game_changers import load_game_changers
        try:
            cards = sorted(load_game_changers())
        except Exception as exc:  # pragma: no cover
            return jsonify({"error": str(exc)}), 500
        # ``categories`` (2026-12-19): card -> WotC category, for the modal.
        return jsonify({
            "cards": cards, "count": len(cards),
            "categories": {c: bracket_rules.category_of(c) for c in cards},
        })

    @bp.route("/api/deck_audit")
    def deck_audit():
        """Audit a deck against bracket-legality + Game Changers.

        Returns:
            {
              "deck_id": "...",
              "bracket": 3,
              "in_deck_game_changers": [...],
              "game_changer_categories": {name: category | null},
              "illegal_cards": [...],     # banned in Commander
              "unverified_cards": [...],  # ban status unknown
              "warnings": [...],
            }

        ``illegal_cards`` is Scryfall-backed (see
        ``deck_legality.scan_banned``) and carries only cards whose
        ``legalities.commander`` actually reads ``banned``.
        ``unverified_cards`` holds the names Scryfall couldn't answer
        for. The two lists are never merged: a Scryfall outage
        rendering as "your deck contains 41 banned cards" is far worse
        than the endpoint admitting it doesn't know.
        """
        deck_id = request.args.get("deck")
        explicit = request.args.get("path")
        path = _resolve_deck_path(deck_dir, deck_id, explicit)
        if path is None:
            return jsonify({"error": "deck not found"}), 404
        # Explicitly-provided brackets must be a real Commander bracket
        # (1..5) — silently falling back to the filename on garbage hid
        # client bugs and made the warnings below reflect a bracket the
        # caller never asked about. Absent means "use the filename".
        bracket_raw = request.args.get("bracket")
        if bracket_raw:
            try:
                bracket = int(bracket_raw)
            except ValueError:
                return jsonify({
                    "error": "bracket must be an integer 1..5",
                }), 400
            if bracket not in (1, 2, 3, 4, 5):
                return jsonify({
                    "error": "bracket must be an integer 1..5",
                }), 400
        else:
            bracket = None
        # Default to the deck filename's [B?] suffix.
        if bracket is None:
            bracket = _bracket_from_filename(deck_id)

        from ..game_changers import load_game_changers
        from ..deck_legality import scan_banned
        gc_set = load_game_changers()

        # Read deck card names.
        try:
            deck_text = read_deck_text(path)
        except OSError as exc:
            return jsonify({"error": str(exc)}), 500
        # Commander first, then the 99, through the shared card-line
        # parser. The hand-written regex that used to be here kept Forge's
        # foil marker on the name ("Rhystic Study+"), so a foil Game
        # Changer was not counted and its ban status could not be looked
        # up.
        from ..dck_utils import iter_section_lines, parse_card_line
        names: list[str] = []
        for section in ("Commander", "Main"):
            for line in iter_section_lines(deck_text, section):
                parsed = parse_card_line(line)
                if parsed is not None and parsed[1]:
                    names.append(parsed[1])

        # Cross-reference Game Changers list. Case-folded membership:
        # the GC list ships canonical casing but deck files are user-
        # or importer-authored ("Rhystic study" happens), and
        # deck_dashboard._count_game_changers already lower-cases —
        # exact-case matching here made the audit count disagree with
        # the dashboard tile for the same deck. Displayed names keep
        # the deck line's original casing.
        gc_lc = {g.lower() for g in gc_set}
        present_gc = sorted({n for n in names if n.lower() in gc_lc})

        # Banned-in-Commander list, read from Scryfall's
        # ``legalities.commander`` (disk-cached per card by
        # scryfall_client) rather than from a hand-typed set.
        #
        # This used to be a ~40-name ``_CORE_BANS`` frozenset, and it
        # was wrong in BOTH directions as of the 2026-02-09 B&R
        # update: it flagged Coalition Victory and Panoptic Mirror
        # (which are on the official *Game Changers* list, i.e.
        # LEGAL), along with Painter's Servant, Worldfire, Sway of
        # the Stars and Tempest Efreet, while missing Balance,
        # Fastbond, Flash, Golos, Griselbrand, Karakas, Leovold,
        # Paradox Engine, Rofellos and Tolarian Academy. It also
        # listed Time Vault twice. A list maintained by hand cannot
        # track a quarterly B&R; the cached Scryfall field can, and
        # already ships with every card we look up.
        #
        # ``scan_banned`` returns None when MORE than half the names
        # couldn't be resolved (deck_health's majority-failure outage
        # contract). In that case we report NOTHING as banned and put
        # every name under ``unverified_cards`` — an outage must never
        # render as a false accusation, and it must never render as a
        # reassuring empty list either.
        #
        # Snapshot-only lookup: this runs inside a synchronous web
        # request, and the default network-backed path costs a
        # rate-limit sleep plus an up-to-20s GET per uncached name,
        # serially — a cold cache means ~100 serial GETs before the
        # response renders, and a Scryfall outage used to mean one
        # 20s timeout PER CARD. So the audit vouches only for cards
        # already snapshotted on disk (anything this app has ever
        # looked up — i.e. every card of a deck it built); a
        # not-yet-cached name lands in ``unverified_cards``, which is
        # honest, fast, and already rendered by the outage contract
        # above.
        from ..scryfall_client import lookup_card

        def _snapshot_lookup(name: str):
            return lookup_card(name, cache_only=True)

        scan = scan_banned(names, lookup=_snapshot_lookup)
        if scan is None:
            banned: list[str] = []
            unverified: list[str] = sorted(set(names))
        else:
            banned = list(scan.banned)
            unverified = list(scan.unverified)

        # 2026-12-19: bracket_rules words these (rules of 2026-12-14). The
        # old "Bracket <= 3 expects 0 Game Changers" was wrong for B3; a
        # Permanent Fast Mana card in a [B3] deck is flagged BY NAME.
        from .. import bracket_rules
        gc_fields = bracket_rules.legality_fields(bracket or None, present_gc)
        warnings = list(gc_fields["bracket_warnings"])
        if banned:
            warnings.append(
                f"{len(banned)} card(s) are banned in Commander."
            )
        if unverified:
            warnings.append(
                f"Ban status could not be verified for {len(unverified)} "
                f"card(s) (Scryfall legality unavailable)."
            )

        return jsonify({
            "deck_id": deck_id,
            "bracket": bracket,
            "in_deck_game_changers": present_gc,
            "game_changer_categories": gc_fields["game_changer_categories"],
            "bracket_warnings": gc_fields["bracket_warnings"],
            "illegal_cards": banned,
            "unverified_cards": unverified,
            "warnings": warnings,
        })

    return bp
