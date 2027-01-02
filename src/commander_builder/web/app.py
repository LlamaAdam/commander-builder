"""FP-006 Flask scaffold — serves the deck-dashboard JSON feed and a
placeholder root page.

Routes:
    GET  /                          -> placeholder HTML (no design yet)
    GET  /api/health                -> {"status": "ok"}
    GET  /api/decks                 -> {"decks": [{"id", "name", "path", "type"}, ...]}
    GET  /api/dashboard?deck=<id>   -> DashboardData JSON for that deck
    GET  /api/dashboard?path=<p>    -> DashboardData JSON for an explicit path
    GET  /api/iterations            -> recent iterations across all decks
    GET  /api/iterations?deck=<id>  -> iteration history for one deck

Notes:
- The deck index is built from a single ``deck_dir`` configured at
  app-create time. Pass ``deck_dir=Path(...)`` to ``create_app`` or set
  the ``COMMANDER_BUILDER_DECK_DIR`` env var. Falls back to CWD/decks.
- The Flask import is deferred so this module is harmless to import
  when the ``[web]`` extra is missing — only ``create_app`` raises.
- All paths are validated against ``deck_dir`` to prevent traversal.
- Every request must arrive with a loopback ``Host`` header (2026-08-17
  DNS-rebinding gate, see ``_is_loopback_host``) AND from a loopback
  peer address (``_is_loopback_peer``); anything else 403s. The one
  exception is an explicit ``--allow-lan`` / ``create_app(allow_lan=True)``.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

# ``detect_forge_version`` is still needed at app boot for the
# Forge-jar staleness check that prints to stdout. The per-blueprint
# route modules import the rest of the heavyweight deps themselves
# (build_dashboard, knowledge_log functions, etc.) so they don't
# need re-importing here.
from ..forge_runner import detect_forge_version
# Module import (not ``from ..knowledge_log import DEFAULT_DB_PATH``) so the
# default DB path is read at app-creation time — a from-import would freeze
# the value at import time and bypass the test suite's isolation patch.
from .. import knowledge_log as _knowledge_log
from ..dck_utils import list_deck_files, sweep_stale_probes

# Pure helpers extracted to ``_helpers.py`` as part of the
# 2026-05-13 blueprint refactor (tier-3 issue #3.1). Re-exported
# here so tests + external callers that imported them via
# ``commander_builder.web.app`` keep working unchanged.
from ._helpers import (  # noqa: F401
    _apply_swaps_to_dck,
    _bracket_from_filename,
    _build_suggested_adds,
    _format_added_line,
    _iteration_to_dict,
    _match_pct_from_evidence,
    _normalize_pasted_deck,
    _pad_main_to_99,
    _pad_main_to_target,
    _resolve_deck_path,
    _to_constructed_format,
)


def _cleanup_stale_staged_files(
    deck_dir: Path, age_threshold_sec: int = 60,
) -> int:
    """Sweep stale ``*_proposed_<ts>.dck`` / ``*_converted_<ts>.dck``
    files left behind by interrupted propose-swap runs (Ctrl-C, server
    crash, network failure).

    Only files older than ``age_threshold_sec`` are removed — protects
    against deleting files an in-flight Forge process is still
    reading. Returns the number of files deleted. Best-effort: never
    raises; logs failures for the caller to surface if it cares.
    """
    import re as _re
    import time as _time
    if not deck_dir.exists():
        return 0
    # Staged names are `<stem>_proposed_<ts>_<uid8>.dck` — the trailing
    # 8-hex uid is routes_sim's per-request uniquifier (prevents
    # same-second clobber races between concurrent A/B sims). The uid
    # group is OPTIONAL so leftovers staged by pre-uid builds (bare
    # `_proposed_<ts>.dck`) still get swept instead of orphaned.
    pattern = _re.compile(
        r"_(proposed|converted)_\d{8}_\d{6}(_[0-9a-f]{8})?\.dck$"
    )
    now = _time.time()
    deleted = 0
    # Sweep the commander folder + the parallel constructed folder
    # used by 1v1 mode.
    candidates = []
    for sub in (deck_dir, deck_dir.parent / "constructed"):
        if sub.exists() and sub.is_dir():
            candidates.extend(sub.glob("*.dck"))
    for p in candidates:
        if not pattern.search(p.name):
            continue
        try:
            age = now - p.stat().st_mtime
        except OSError:
            continue
        if age < age_threshold_sec:
            continue
        try:
            p.unlink()
            deleted += 1
        except OSError:
            pass
    # Probe decks a crashed search / bandit run left behind
    # (``dck_utils.PROBE_TAG``). They have their own, much longer, age
    # limit: a probe of a run that is still going must stay.
    deleted += len(sweep_stale_probes(deck_dir))
    return deleted


# Host headers the server answers to. Anything else is treated as a
# rebinding attempt — see ``_is_loopback_host`` and the before_request
# gate in ``create_app``. ``localhost`` is here because that's what
# Flask's own test client sends (and what most people type); the
# bracketed and bare IPv6 loopback forms are both accepted because
# browsers and curl disagree about which one lands in the header.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})

#: ``--host`` values that bind loopback only.
_LOOPBACK_BIND_HOSTS = ("127.0.0.1", "localhost", "::1")

#: See the ``MAX_CONTENT_LENGTH`` note in ``create_app`` (R3 W-05).
MAX_REQUEST_BYTES = 8 * 1024 * 1024


def _is_loopback_host(host_header: Optional[str]) -> bool:
    """True when a ``Host`` header names a loopback address (any port).

    Accepts ``127.0.0.1``, ``localhost``, ``::1`` and ``[::1]``, each
    with an optional ``:<digits>`` port suffix. Everything else —
    including a missing/empty header, a non-numeric port, and any
    attacker-controlled DNS name — is False.

    Split from the request hook so the parsing is unit-testable
    without a live app: the port-stripping is the only fiddly part
    (an IPv6 literal is full of colons, so a naive ``split(":")[0]``
    would turn ``[::1]:5000`` into ``[``).
    """
    if not host_header:
        return False
    host = host_header.strip().lower()
    if host.startswith("["):
        # Bracketed IPv6 literal: the port (if any) follows the "]".
        closing = host.find("]")
        if closing < 0:
            return False
        hostname, port = host[:closing + 1], host[closing + 1:]
    elif host.count(":") == 1:
        hostname, _sep, rest = host.partition(":")
        port = ":" + rest
    else:
        # No colon (bare name) or many (a bare IPv6 literal, which
        # cannot carry a port without brackets).
        hostname, port = host, ""
    if port and not port[1:].isdigit():
        return False
    return hostname in _LOOPBACK_HOSTS


def _is_loopback_peer(remote_addr: Optional[str]) -> bool:
    """True when the TCP peer address is a loopback address.

    The ``Host`` header is chosen by the client, so on its own it proves
    nothing about where a request came from: with the server bound to
    ``0.0.0.0`` any machine on the network could send ``Host: localhost``
    and pass the Host check. The peer address is taken from the socket
    and cannot be chosen that way.

    Accepts ``127.0.0.0/8``, ``::1`` and the IPv4-mapped form
    ``::ffff:127.0.0.1`` (what a dual-stack listener reports for an IPv4
    loopback client). A missing or unparseable address is False.
    """
    if not remote_addr:
        return False
    import ipaddress
    try:
        # Drop an IPv6 zone id ("::1%lo0") before parsing.
        ip = ipaddress.ip_address(remote_addr.split("%", 1)[0].strip())
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return ip.is_loopback


def _is_ip_literal_host(host_header: Optional[str]) -> bool:
    """True when a ``Host`` header is an IP address literal (any port).

    Used only in LAN mode. DNS rebinding needs a NAME the attacker
    controls; an address literal cannot be rebound, so accepting
    ``192.168.1.5:5000`` keeps that protection while ``evil.example``
    is still refused.
    """
    if not host_header:
        return False
    import ipaddress
    host = host_header.strip().lower()
    if host.startswith("["):
        closing = host.find("]")
        if closing < 0:
            return False
        literal, port = host[1:closing], host[closing + 1:]
    elif host.count(":") == 1:
        literal, _sep, rest = host.partition(":")
        port = ":" + rest
    else:
        literal, port = host, ""
    if port and not (port.startswith(":") and port[1:].isdigit()):
        return False
    try:
        ipaddress.ip_address(literal)
    except ValueError:
        return False
    return True


def _list_decks(deck_dir: Path, user_only: bool = True) -> list[dict]:
    """Enumerate ``.dck`` files under ``deck_dir`` (non-recursive).

    By default returns only ``[USER] *.dck`` and ``[PREMADE] *.dck``
    files — the decks under active iteration plus the popularity-ranked
    premades imported by ``premade_import`` (distinguishable via the
    ``type`` field: ``"user"`` / ``"premade"``). Set ``user_only=False``
    to also list filler / pool decks (``type: "pool"`` — used by
    curation commands).

    Always hides ``*_proposed_<timestamp>.dck`` files. Those are
    transient working copies the propose-swap A/B-sim flow stages
    while running Forge; they shouldn't pollute the sidebar.
    """
    if not deck_dir.exists() or not deck_dir.is_dir():
        return []
    out: list[dict] = []
    import re as _re
    resolved_dir = deck_dir.resolve()
    for p in list_deck_files(deck_dir):
        # A symlink pointing OUTSIDE the deck dir is listed here but 404s
        # in ``_resolve_deck_path`` (R3 W-04, 2026-09-03): skip it so the
        # sidebar never offers a deck no route can open.
        try:
            p.resolve().relative_to(resolved_dir)
        except (ValueError, OSError):
            continue
        if p.stem.startswith("[USER]"):
            role = "user"
        elif p.stem.startswith("[PREMADE]"):
            role = "premade"
        else:
            role = "pool"
        if user_only and role == "pool":
            continue
        # Skip transient propose-swap working copies regardless of mode.
        # The optional trailing 8-hex uid matches routes_sim's per-request
        # uniquifier (same-second collision fix); the bare-timestamp form
        # is kept so leftovers from pre-uid builds stay hidden too.
        if _re.search(
            r"_(proposed|converted)_\d{8}_\d{6}(_[0-9a-f]{8})?$", p.stem,
        ):
            continue
        display = _re.sub(r"^\[(USER|PREMADE)\]\s*", "", p.stem)
        out.append({
            "id": p.stem,
            "name": display,
            "path": str(p),
            "type": role,
        })
    return out


def create_app(
    deck_dir: Optional[Path] = None,
    knowledge_db: Optional[Path] = None,
    allow_lan: bool = False,
):
    """Build the Flask app. Imports flask lazily so the rest of
    commander_builder works without the ``[web]`` extra installed.

    ``allow_lan`` (default False) is the owner's explicit opt-in to
    serving other machines: it lifts the loopback-peer requirement and
    accepts an IP-literal ``Host``. Nothing else turns it on -- no
    environment variable, no config key."""
    try:
        from flask import Flask
    except ImportError as exc:
        raise RuntimeError(
            "flask is required for the web scaffold. "
            "Install with: pip install commander-builder[web]"
        ) from exc

    if deck_dir is None:
        env_dir = os.environ.get("COMMANDER_BUILDER_DECK_DIR")
        if env_dir:
            deck_dir = Path(env_dir)
        else:
            # Canonical location every other module reads/writes from.
            # Forge's `sim` mode requires decks live under
            # `userdata/decks/commander/`; pointing the web app
            # elsewhere split the world (import would land in
            # CWD/decks/ but compare/audit would look here).
            from ..forge_runner import VENDOR_FORGE
            deck_dir = VENDOR_FORGE / "userdata" / "decks" / "commander"
    deck_dir = deck_dir.resolve()

    if knowledge_db is None:
        env_db = os.environ.get("COMMANDER_BUILDER_KNOWLEDGE_DB")
        knowledge_db = Path(env_db) if env_db else _knowledge_log.DEFAULT_DB_PATH
    knowledge_db = Path(knowledge_db)

    # Sweep transient propose-swap staging files left over from
    # interrupted prior runs. Stale-by-definition: their filenames
    # carry timestamps so a fresh run never collides with live work.
    try:
        _stale_swept = _cleanup_stale_staged_files(deck_dir)
        if _stale_swept:
            print(
                f"[startup] swept {_stale_swept} stale staging file(s)",
                flush=True,
            )
    except Exception:  # noqa: BLE001
        pass

    # Forge jar version + age check. New MTG sets ship every 4-6 weeks;
    # errata-sensitive cards (Sephiroth, Vivi) silently misbehave on
    # old jars. Surface the version at boot so the operator can decide
    # whether to grab a fresh build from github.com/Card-Forge/forge/
    # releases. Best-effort: never raises.
    try:
        _forge_info = detect_forge_version()
        if _forge_info.version:
            age_str = (
                f"{_forge_info.age_days}d old"
                if _forge_info.age_days is not None
                else "age unknown"
            )
            if _forge_info.is_stale:
                print(
                    f"[startup] WARN: Forge jar {_forge_info.version} is "
                    f"{age_str} - consider updating from "
                    f"github.com/Card-Forge/forge/releases",
                    flush=True,
                )
            else:
                print(
                    f"[startup] Forge jar {_forge_info.version} ({age_str})",
                    flush=True,
                )
        else:
            print(
                "[startup] WARN: no Forge jar found in vendor/forge/",
                flush=True,
            )
    except Exception:  # noqa: BLE001
        pass

    app = Flask(__name__)
    app.config["DECK_DIR"] = deck_dir
    app.config["KNOWLEDGE_DB"] = knowledge_db
    app.config["ALLOW_LAN"] = bool(allow_lan)

    # --- Request gate: Host validation + cross-origin mutation gate ---
    #
    # HOST CHECK (2026-08-17). The server binds loopback by default, but
    # "binds loopback" is not "only reachable from this machine": a page
    # the user visits can point a hostname it controls at 127.0.0.1 (DNS
    # rebinding), and the browser then treats
    # ``http://evil.example:5000`` as SAME-ORIGIN with this server. The
    # mutation gate below doesn't help there — a same-origin fetch may
    # set any Content-Type it likes, READ the response, and drive
    # ``GET /api/decks`` or ``PUT /api/config`` (which holds the
    # Anthropic token) at will.
    #
    # The Host header is the one thing that still names the ORIGINAL
    # hostname the page asked for, so rejecting every Host that isn't a
    # loopback name kills the rebinding path outright. No env var and
    # no allowlist: nothing to get wrong.
    #
    # PEER CHECK. The Host header is written by the client. With
    # ``--host 0.0.0.0`` a machine on the network could send
    # ``Host: localhost`` and pass the Host check, so the Host check
    # alone never refused LAN requests (an earlier version of this
    # comment said it did). The peer address from the socket
    # (``request.remote_addr``) must be loopback too. This API has no
    # authentication: it deletes decks, stores and spends the Anthropic
    # key and starts Forge.
    #
    # LAN MODE. ``--allow-lan`` (``create_app(allow_lan=True)``) is the
    # only way to serve other machines. It accepts any peer and a Host
    # that is a loopback name or an IP address literal. A DNS NAME is
    # still refused, because rebinding needs a name. Everything a LAN
    # client can reach is unauthenticated; the flag's help text says so.
    #
    # --- Cross-origin mutation gate (2026-07-19 adversarial review) ---
    # Every mutating endpoint used ``request.get_json(force=True)``,
    # which happily parses a ``text/plain`` body as JSON. A text/plain
    # POST is a CORS "simple request" — the browser sends it cross-
    # origin WITHOUT a preflight, so any web page the user visits could
    # drive this localhost server (start hours-long Forge sims, write
    # decks, spam logs) via plain ``fetch()`` or DNS rebinding. The
    # browser can't read the response, but the side effects land anyway.
    #
    # Requiring ``Content-Type: application/json`` on every mutating
    # method makes such requests "non-simple": the browser sends an
    # OPTIONS preflight first, we never answer it with CORS-allow
    # headers, and the browser refuses to send the actual request.
    # DELETE/PUT/PATCH are already non-simple methods, but they're
    # gated too for defense-in-depth and a uniform contract.
    #
    # ``request.mimetype`` is the media type with any parameters
    # (e.g. ``; charset=utf-8``) already stripped and lowercased, so
    # charset-suffixed headers pass the check.
    from flask import jsonify as _jsonify, request as _request

    def _host_allowed(host_header) -> bool:
        if _is_loopback_host(host_header):
            return True
        return allow_lan and _is_ip_literal_host(host_header)

    @app.before_request
    def _gate_request():
        # Host first: a rebound request is hostile regardless of method,
        # and GET routes leak deck contents + the redacted config.
        # ``request.host`` is the Host header verbatim (Werkzeug only
        # falls back to SERVER_NAME when the header is absent, which
        # this rejects anyway).
        if not _host_allowed(_request.host):
            return _jsonify({
                "error": (
                    "Host header must be 127.0.0.1 / localhost / [::1] "
                    "(with an optional port) - this server is "
                    "loopback-only"
                ),
                "received": _request.host or None,
            }), 403
        # The peer address, from the socket. See the PEER CHECK note.
        if not allow_lan and not _is_loopback_peer(_request.remote_addr):
            return _jsonify({
                "error": (
                    "this server only answers requests from this "
                    "computer (start it with --allow-lan to serve "
                    "other machines)"
                ),
            }), 403
        # R3 W-02 (2026-09-03): the method gate left GET side effects
        # open — ``/api/audit?source=claude`` (spends the stored key),
        # ``/api/audit/stream``, ``/api/verify_against_source`` and
        # ``/api/card_image`` (upstream fetch + disk write), the
        # dashboard's marker-clearing rewrite — reachable from any page
        # via ``<img src="http://127.0.0.1:5000/api/...">``, which carries
        # the accepted Host. Browsers stamp every request with
        # ``Sec-Fetch-Site``; the page's own fetches are ``same-origin``
        # and a typed URL is ``none``. Anything else on ``/api/`` is a
        # cross-site request and is refused. Non-browser clients (curl,
        # the test client) send no header and pass — the gate exists for
        # drive-by pages, not for the operator's own tools.
        fetch_site = (_request.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if (_request.path.startswith("/api/")
                and fetch_site not in ("", "same-origin", "none")):
            return _jsonify({
                "error": "cross-site requests to /api/ are refused "
                         "(Sec-Fetch-Site must be same-origin or none)",
                "received": fetch_site,
            }), 403
        # Belt to that brace: a scripted cross-origin fetch carries an
        # ``Origin`` header even when a client omits Sec-Fetch-Site. Only
        # a loopback origin may talk to /api/.
        origin = (_request.headers.get("Origin") or "").strip()
        if _request.path.startswith("/api/") and origin and origin.lower() != "null":
            from urllib.parse import urlsplit
            if not _host_allowed(urlsplit(origin).netloc):
                return _jsonify({
                    "error": "cross-origin requests to /api/ are refused",
                    "received": origin,
                }), 403
        if _request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return None
        if _request.mimetype != "application/json":
            return _jsonify({
                "error": "Content-Type must be application/json",
                "received": _request.mimetype or None,
            }), 415
        return None

    # Cache-buster: a fresh token per process boot so static assets
    # are never served from a stale browser cache after a restart.
    # Without this, app.js / app.css edits ship to GitHub but the
    # browser keeps the old copy and the user sees stale UI behavior
    # (e.g. a missing Mode radio while the template clearly has it).
    import secrets as _secrets
    _ASSET_VERSION = _secrets.token_hex(4)

    # Request-body ceiling (R3 W-05, 2026-09-03): it was None (unbounded).
    # The largest legitimate body is a pasted collection (tens of
    # thousands of lines, ~2 MB); 8 MB leaves headroom and turns a
    # runaway paste into a clean 413 instead of an exhausted worker.
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES

    # Per-process SECRET_KEY: nothing uses sessions/signed cookies today,
    # but Flask's default is None — any future flash()/CSRF addition
    # would be silently forgeable without this. Env override keeps it
    # stable across restarts when an operator needs that.
    app.config["SECRET_KEY"] = (
        os.environ.get("COMMANDER_BUILDER_SECRET_KEY")
        or _secrets.token_hex(32)
    )

    # --- JSON errors for the API ---------------------------------------
    # A wrong-typed request field raises ``BadField`` (see ``_http``): a
    # client error, answered as a JSON 400. Any other exception out of an
    # /api/ route used to render Flask's HTML 500 page, which the page's
    # ``fetch().json()`` cannot read; it is now a JSON 500. The body
    # names the exception TYPE only. The message and traceback go to the
    # server log, never to the client (a message can quote a path or a
    # request value).
    from werkzeug.exceptions import HTTPException as _HTTPException
    from ._http import BadField as _BadField

    @app.errorhandler(_BadField)
    def _bad_field(exc):
        return _jsonify({"error": str(exc)}), 400

    @app.errorhandler(Exception)
    def _unhandled(exc):
        if isinstance(exc, _HTTPException):
            return exc
        if not _request.path.startswith("/api/"):
            raise exc
        app.logger.exception("unhandled error in %s %s",
                             _request.method, _request.path)
        return _jsonify({
            "error": "internal server error",
            "detail": type(exc).__name__,
        }), 500

    @app.after_request
    def _security_headers(response):
        # Defense-in-depth for the localhost UI (and anyone who opts
        # into --allow-lan): no framing, no MIME sniffing, no
        # referrer leakage.
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    # Register modular route blueprints. As of the 2026-05-13 tier-3
    # blueprint refactor (issue #3.1), route groups live in
    # ``routes_<group>.py`` modules and are wired in here. The
    # remaining inline routes are being migrated incrementally.
    from .routes_audit import make_audit_blueprint
    from .routes_cards import make_cards_blueprint
    from .routes_config import make_config_blueprint
    from .routes_dashboard import make_dashboard_blueprint
    from .routes_decks import make_decks_blueprint
    from .routes_library import make_library_blueprint
    from .routes_meta import make_meta_blueprint
    from .routes_oracle import make_oracle_blueprint
    from .routes_replays import make_replays_blueprint
    from .routes_rules import make_rules_blueprint
    from .routes_sim import make_sim_blueprint
    app.register_blueprint(make_audit_blueprint(deck_dir))
    app.register_blueprint(make_dashboard_blueprint(
        deck_dir, knowledge_db, _list_decks,
    ))
    app.register_blueprint(make_decks_blueprint(deck_dir))
    # FP-007 slice 2: cross-deck library search (which decks run a card?).
    app.register_blueprint(make_library_blueprint(deck_dir))
    app.register_blueprint(
        make_meta_blueprint(deck_dir, _list_decks, _ASSET_VERSION),
    )
    # FP-009: oracle-text presentation endpoint backing the audit
    # panel's hover tooltip + click-to-expand side panel.
    app.register_blueprint(make_oracle_blueprint())
    # FP-007 (unified app, slice 1): card-reference panel — richer
    # projection (identity / legality / price / printing) behind the
    # topbar "Cards" search box.
    app.register_blueprint(make_cards_blueprint())
    # FP-007 slice 3: combo + bracket rules lookup.
    app.register_blueprint(make_rules_blueprint())
    # FP-011: per-user config (redacted GET / restricted PUT) backing
    # the Settings panel — BYO Anthropic token + app preferences.
    app.register_blueprint(make_config_blueprint())
    # FP-016 replay-lite: browse persisted Forge game logs (read-only;
    # capture itself is the opt-in COMMANDER_BUILDER_KEEP_GAME_LOGS=1).
    app.register_blueprint(make_replays_blueprint())
    app.register_blueprint(make_sim_blueprint(deck_dir, knowledge_db))


    return app


# NOTE — the pure helpers that used to live here (everything from
# ``_bracket_from_filename`` through ``_iteration_to_dict``, plus the
# ``_BASIC_LANDS`` constant) were extracted to ``web/_helpers.py`` as
# part of the 2026-05-13 blueprint refactor (tier-3 issue #3.1).
# They're re-exported above so tests and external callers that
# import them via ``commander_builder.web.app`` keep working.
#
# The route handlers themselves now live in the per-group blueprint
# modules: ``routes_audit.py``, ``routes_sim.py``, ``routes_decks.py``.
# ``_BRACKET_NAMES`` (used only by deck_audit) moved with that route
# group into ``routes_decks.py`` and, on 2026-12-19, to ``bracket_rules``.



def main() -> int:
    """Entry point: ``python -m commander_builder.web``."""
    import argparse
    ap = argparse.ArgumentParser(prog="commander-builder-web")
    ap.add_argument(
        "--deck-dir", type=Path, default=None,
        help="Directory containing .dck files (default: $COMMANDER_BUILDER_DECK_DIR or ./decks)",
    )
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--debug", action="store_true")
    ap.add_argument(
        "--allow-lan", action="store_true",
        help="Answer requests from OTHER machines on the network. Off by "
             "default: without it every request must come from this "
             "computer, whatever --host says. The API has no login: "
             "anyone who can reach the port can read, change and delete "
             "decks, replace or spend the stored Anthropic key and start "
             "Forge. Use only on a network you trust. Needs a "
             "non-loopback --host (for example 0.0.0.0) to have any "
             "effect.",
    )
    args = ap.parse_args()

    # The Werkzeug debugger is arbitrary code execution from the browser.
    # Refuse the footgun combination outright rather than warn-and-hope.
    if args.debug and args.host not in _LOOPBACK_BIND_HOSTS:
        ap.error(
            "--debug exposes the Werkzeug debugger (remote code "
            "execution); it is only allowed with a loopback --host."
        )

    is_loopback_bind = args.host in _LOOPBACK_BIND_HOSTS
    if args.allow_lan and args.debug:
        ap.error("--allow-lan cannot be combined with --debug.")
    if not is_loopback_bind and not args.allow_lan:
        print(
            f"[startup] WARN: --host {args.host} binds a network address, "
            f"but requests from other machines are REFUSED (403) unless "
            f"you also pass --allow-lan.",
            flush=True,
        )
    if args.allow_lan:
        print(
            "[startup] WARN: --allow-lan is on. This API has no login: any "
            "machine that can reach this port can read, change and delete "
            "decks, use the stored Anthropic key and start Forge.",
            flush=True,
        )

    app = create_app(deck_dir=args.deck_dir, allow_lan=args.allow_lan)
    # Stop Forge and release its profile locks when the server stops
    # mid-sim (Ctrl-C, SIGTERM, a closed console). See process_guard.
    from . import process_guard
    process_guard.install()
    app.run(host=args.host, port=args.port, debug=args.debug)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
