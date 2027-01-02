"""Small utility / meta routes for the web layer.

Five small routes that don't fit into the deck-edit / sim / audit
/ dashboard groups but are still useful for ops + the topbar:

- ``GET  /``                       (index HTML)
- ``GET  /api/health``             (liveness probe + deck count)
- ``GET  /api/forge_version``      (bundled Forge jar version + age)
- ``GET  /api/correlation_summary`` (forge_py↔Forge correlation log)
- ``POST /api/log_error``          (browser-side error sink)

Built via ``make_meta_blueprint(deck_dir, list_decks,
asset_version)``. ``asset_version`` is a process-local cache-bust
token created at boot so static assets are never served from a
stale browser cache after a restart.

Extracted from ``web/app.py`` as part of the 2026-05-13 blueprint
refactor (tier-3 issue #3.1).
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Optional

from flask import Blueprint, Response, jsonify, render_template, request

from ._http import json_object, text_field
from ._image_cache import ALLOWED_SIZES, serve_image


# Hard ceiling on the browser-error sink file (item: unbounded log
# sink). /api/log_error appends caller-supplied text; without a cap a
# hot error loop in the browser (or any local process spamming the
# endpoint) grows _js_errors.log without bound and eats the disk. Past
# the cap we silently stop writing — the endpoint is best-effort
# diagnostics, so the client still gets a 200 and keeps running; the
# operator truncates the file to resume logging. Module-level so tests
# can monkeypatch a tiny cap.
_JS_ERROR_LOG_MAX_BYTES = 5 * 1024 * 1024  # ~5 MB

# Tunable for tests: how long to back off before retrying a 429.
_CARD_IMAGE_429_RETRY_DELAY_SEC = 1.5

_JS_ERROR_LOG_NAME = "_js_errors.log"


def _js_error_log_path() -> Path:
    """Where the browser-error sink writes: ``<user config
    home>/_js_errors.log``.

    The sink used to live at ``deck_dir.parent.parent`` — two levels
    above the deck directory. With the default deck dir
    (``~/Documents/CommanderBuilder/decks``) that resolves to
    ``~/Documents``; inside a bundled install it lands in ``vendor/``,
    and with a deck dir the user picked (``/mnt/share/mtg/decks``) it
    drops an app-private log two levels up in territory the app does
    not own at all. The deck dir is user data whose ANCESTORS are not
    ours to write to.

    The user config home — ``~/.commander-builder`` (or
    ``%LOCALAPPDATA%\\commander-builder`` on Windows), the directory
    that already holds ``credentials``, ``config.json``, ``replays/``
    and ``collection.txt`` — is the one location the app definitively
    owns. Derived from ``config_store.config_path()`` rather than
    re-deriving the platform rules here, so the
    ``COMMANDER_BUILDER_CONFIG`` override (tests / CI / portable
    installs) relocates the sink with everything else.

    Resolved per call, never frozen at import/blueprint-build time —
    the same call-time-resolution rule the config/collection/knowledge-
    log paths follow so an env override set after import still wins.
    """
    from ..config_store import config_path
    return config_path().parent / _JS_ERROR_LOG_NAME


def make_meta_blueprint(
    deck_dir: Path,
    list_decks,
    asset_version: str,
) -> Blueprint:
    """Build a Flask Blueprint for the meta/utility route group.

    ``list_decks`` is the helper still living in ``web/app.py``;
    passed in to keep the blueprint stateless. ``asset_version``
    is the per-process cache-bust token.
    """
    bp = Blueprint("meta", __name__)

    # Legacy browser-error sink location (two levels above the deck
    # dir). Only read now — see ``_js_error_log_path`` for why the
    # sink moved to the user config home, and ``log_error`` for the
    # one-line breadcrumb left behind for anyone hunting old entries.
    legacy_js_error_log = deck_dir.parent.parent / _JS_ERROR_LOG_NAME

    @bp.route("/")
    def root():
        return render_template("index.html", asset_version=asset_version)

    @bp.route("/api/health")
    def health():
        return jsonify({
            "status": "ok",
            "deck_dir": str(deck_dir),
            "deck_count": len(list_decks(deck_dir)),
        })

    @bp.route("/api/forge_version")
    def forge_version_route():
        """Surface the bundled Forge jar's version + age so the UI can
        warn when the install is stale enough to misbehave on errata-
        sensitive cards. is_stale=False when age can't be determined
        (no build.txt) — don't alarm on unknowable state.

        ``detect_forge_version`` is resolved lazily through ``web.app``
        (which re-imports it at the top) so test monkeypatches at
        ``commander_builder.web.app.detect_forge_version`` keep
        intercepting calls made from this blueprint. Same lazy-import
        pattern used by ``_advisor_role_helpers`` to preserve test
        patches across the module split.
        """
        from . import app as _app_mod
        info = _app_mod.detect_forge_version()
        return jsonify({
            "version": info.version,
            "jar_path": str(info.jar_path) if info.jar_path else None,
            "build_date": (
                info.build_date.isoformat() if info.build_date else None
            ),
            "age_days": info.age_days,
            "is_stale": info.is_stale,
        })

    @bp.route("/api/correlation_summary")
    def correlation_summary_route():
        """Read the forge_py↔Forge correlation log and return summary
        stats. UI can show "forge_py agrees X% of the time across N
        runs" so the user knows the Track-2 dataset is growing."""
        from ..forge_py_correlation import correlation_summary
        log_path = deck_dir.parent.parent / "_forge_py_correlation.csv"
        try:
            stats = correlation_summary(log_path)
        except Exception as exc:  # noqa: BLE001
            return jsonify({
                "error": "could not read correlation log",
                "detail": f"{type(exc).__name__}: {exc}",
            }), 500
        stats["log_path"] = str(log_path)
        stats["enabled"] = bool(
            os.environ.get(
                "COMMANDER_BUILDER_CORRELATE_FORGE_PY", "",
            ).strip().lower() in ("1", "true", "yes"),
        )
        return jsonify(stats)

    @bp.route("/api/card_image/<size>/<path:name>")
    def card_image(size: str, name: str):
        """Serve a cached Scryfall card image, fetching on cache miss.

        Before this route existed, every <img> in the audit panel hit
        Scryfall's ``cards/named?format=image`` redirect endpoint
        directly. A 40-card advisor output cascaded into 40 round-trips
        + 40 follow-redirects, stalling Chrome for 30-60s. Now the
        browser only ever talks to this route; we hit Scryfall once
        per ``(name, size)`` pair and serve every subsequent request
        from disk.

        ``size`` must be one of Scryfall's published version strings
        (small / normal / large / png / art_crop / border_crop);
        anything else returns 400. Name is URL-path-encoded so
        ``//`` separators in double-faced card names round-trip
        cleanly.

        ``Cache-Control: public, max-age=604800, immutable`` so the
        browser caches aggressively too — Scryfall image art for a
        given printing doesn't change after release.
        """
        if size not in ALLOWED_SIZES:
            return jsonify({
                "error": "unsupported size",
                "detail": f"size must be one of {sorted(ALLOWED_SIZES)}",
            }), 400
        # Scryfall 404 (unknown card) vs. transient failure (timeout, 5xx,
        # 429) — both surface as fetch errors. urllib's HTTPError exposes
        # .code; everything else is treated as a transient upstream issue.
        #
        # Retry ONCE on 429 (rate-limited) with a short backoff; if it
        # still fails, return 429 + Retry-After to the client rather than
        # an opaque 502 (audit-panel bursts used to surface as 9-up 502s
        # when Scryfall throttled them).
        last_exc: Optional[Exception] = None
        for attempt in (0, 1):
            try:
                data, content_type = serve_image(name, size)
                break
            except Exception as exc:  # noqa: BLE001
                code = getattr(exc, "code", None)
                if code == 404:
                    return jsonify({
                        "error": "card image not found",
                        "name": name,
                        "size": size,
                    }), 404
                if code == 429 and attempt == 0:
                    time.sleep(_CARD_IMAGE_429_RETRY_DELAY_SEC)
                    last_exc = exc
                    continue
                if code == 429:
                    resp = jsonify({
                        "error": "scryfall rate-limited",
                        "detail": f"{type(exc).__name__}: {exc}",
                    })
                    # 5s is a reasonable client-side backoff hint;
                    # Scryfall's docs ask for ~50-100ms per request.
                    resp.headers["Retry-After"] = "5"
                    return resp, 429
                return jsonify({
                    "error": "scryfall image fetch failed",
                    "detail": f"{type(exc).__name__}: {exc}",
                }), 502
        else:
            # Loop exhausted without break — only reachable if both
            # attempts hit 429 (other errors return early above). The
            # in-loop 429 branch returns; this defends if someone
            # changes the loop structure later.
            assert last_exc is not None
            return jsonify({
                "error": "scryfall rate-limited",
                "detail": f"{type(last_exc).__name__}: {last_exc}",
            }), 429
        resp = Response(data, mimetype=content_type)
        resp.headers["Cache-Control"] = "public, max-age=604800, immutable"
        return resp

    @bp.route("/api/log_error", methods=["POST"])
    def log_error():
        # silent=True (not force=True): the app-level before_request gate
        # already guarantees Content-Type: application/json here, so
        # parsing honors the header; malformed JSON -> None -> 400.
        payload, bad_body = json_object()
        if bad_body is not None:
            return bad_body
        # Every field is free text from the browser; a non-string value
        # is a JSON 400 (BadField), never an HTML 500.
        msg = text_field(payload, "message").strip()
        if not msg:
            return jsonify({"error": "message is required"}), 400
        # Cap fields so a runaway browser doesn't bloat the log, and
        # strip newlines from the single-line fields so a crafted
        # payload can't forge fake log entries (log injection). The
        # multi-line stack keeps newlines but gets indented on write so
        # forged "---" separator lines can't masquerade as entries.
        def _one_line(value: str) -> str:
            return value.replace("\r", " ").replace("\n", " ")

        msg = _one_line(msg[:2000])
        url = _one_line(text_field(payload, "url")[:512])
        stack = text_field(payload, "stack")[:4000]
        ua = _one_line(text_field(payload, "user_agent")[:256])
        kind = _one_line((text_field(payload, "kind") or "error")[:40])
        from datetime import datetime as _dt, timezone as _tz
        ts = _dt.now(_tz.utc).isoformat()
        # Resolved per request (not at blueprint-build time) so an env
        # override applied after import still steers the write.
        js_error_log = _js_error_log_path()
        # Size cap: past _JS_ERROR_LOG_MAX_BYTES, skip the write but
        # still 200 — the endpoint is best-effort diagnostics and a
        # browser error-handler must never see its own error sink fail
        # (that would recurse). ``logged: false`` tells a curious
        # client why nothing landed. OSError on stat (racing rotate/
        # delete) falls through to the append attempt below.
        try:
            if (
                js_error_log.exists()
                and js_error_log.stat().st_size >= _JS_ERROR_LOG_MAX_BYTES
            ):
                return jsonify({"logged": False, "reason": "log full"}), 200
        except OSError:
            pass
        # One-time migration breadcrumb: if entries exist at the old
        # location and the new log hasn't been started yet, the first
        # write opens with a line pointing at the old file. The old
        # file is NEVER moved or deleted — it may sit in a directory
        # we don't own (that's the whole reason the sink moved), so
        # touching it is exactly the overreach being fixed; a reader
        # who finds the new log just needs to know where the earlier
        # entries went. Once the new file exists the condition is
        # false forever, so the note is written at most once.
        try:
            needs_migration_note = (
                legacy_js_error_log.exists() and not js_error_log.exists()
            )
        except OSError:
            needs_migration_note = False
        # Append-only; never read from this endpoint.
        try:
            js_error_log.parent.mkdir(parents=True, exist_ok=True)
            with js_error_log.open("a", encoding="utf-8") as f:
                if needs_migration_note:
                    f.write(
                        f"--- {ts} [migration] this log moved here from "
                        f"{legacy_js_error_log} - earlier entries are "
                        f"still in that file (left in place, not moved)\n"
                    )
                f.write(f"--- {ts} [{kind}] {url}\n")
                f.write(f"UA: {ua}\n")
                f.write(f"MSG: {msg}\n")
                if stack:
                    indented = "\n".join(
                        f"    {line}" for line in stack.splitlines()
                    )
                    f.write(f"STACK:\n{indented}\n")
                f.write("\n")
        except OSError as exc:
            return jsonify({
                "error": "could not write log",
                "detail": f"{type(exc).__name__}: {exc}",
            }), 500
        # Hand the user a short reference token they can copy into chat.
        # Format: ts + first 4 hex chars of message hash. Not crypto,
        # just a "this is the one I'm complaining about" handle.
        import hashlib as _hashlib
        ref = ts.replace(":", "").replace("-", "")[:14] + "-" + (
            _hashlib.sha1((msg + stack).encode("utf-8")).hexdigest()[:4]
        )
        return jsonify({"ok": True, "ref": ref})

    return bp
