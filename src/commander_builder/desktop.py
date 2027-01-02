"""FP-010 -- desktop wrapper for the web app.

Runs the existing Flask app (``web.app.create_app``) in-process on a
background thread and shows it in a native OS window via **pywebview**, so
the whole tool ships as a double-click EXE instead of "open a terminal, run
the server, open a browser". Packaged with PyInstaller -- see
``packaging/commander-builder.spec`` + ``scripts/build_desktop.py``.

Design notes:
- **No browser, no manual server.** One process: Flask thread + a webview
  window pointed at ``http://127.0.0.1:<free-port>/``.
- **Heavy data is NOT bundled.** Forge's JAR (~120 MB), the JRE, and the
  ``mtg_cards/`` image/oracle cache (~180 MB) are far too big for a tidy
  EXE. The app locates them on disk like the dev setup does and degrades
  gracefully when absent (Forge-dependent audit/sim calls error per-request,
  exactly as on a dev box without Forge).
- **pywebview is an optional dep** (``[desktop]`` extra). Importing this
  module is harmless without it; only ``launch()`` raises a clear message.
- ``launch()`` takes injectable ``webview`` / ``serve`` / ``_acquire_lock``
  hooks so the wiring is unit-testable without spawning a real native window.

Window chrome (FP-010 slice 3):
- **App icon** -- ``_icon_path()`` resolves the bundled PNG (next to the
  package's ``data/`` dir) and is passed to ``webview.start()`` as its
  ``icon=`` kwarg (corrected 2026-08-20, R2-P23: it is NOT a
  ``create_window`` parameter — passing it there raises TypeError on a real
  window). Falls back to ``None`` (no icon) when the file is absent; never
  crashes.
- **Single-instance guard** -- ``_acquire_instance_lock()`` writes a
  lock-file (``%LOCALAPPDATA%/commander-builder/instance.lock`` on Windows,
  ``~/.commander-builder/instance.lock`` elsewhere) and attempts a
  non-blocking exclusive lock via ``msvcrt.locking`` (Windows) or
  ``fcntl.flock`` (POSIX). Returns a context-manager-like object; raises
  ``SingleInstanceError`` when a second instance is detected. Injectable
  via ``_acquire_lock`` kwarg for tests.
- **Graceful shutdown** -- ``_default_serve()`` returns a ``_ServerHandle``
  that exposes a ``shutdown()`` method; ``launch()`` registers a pywebview
  ``closing`` event handler that calls it so the Flask thread drains
  cleanly instead of being forcibly killed when the OS window is closed.
"""
from __future__ import annotations

import os
import socket
import threading
import time
from pathlib import Path
from typing import Callable, Optional

APP_TITLE = "Commander Builder"
DEFAULT_HOST = "127.0.0.1"
_ICON_FILENAME = "commander_builder_icon.png"

#: How long ``launch`` waits for the server to accept a connection before
#: giving up (see ``wait_until_up``). Named so the failure message and the
#: probe can never quote different numbers at the user.
SERVER_START_TIMEOUT_SEC = 15.0


# --------------------------------------------------------------------------- #
# Single-instance guard
# --------------------------------------------------------------------------- #

class SingleInstanceError(RuntimeError):
    """Raised when a second instance of the desktop app is detected."""


class ServerStartError(RuntimeError):
    """Raised when the local web server never came up, so no window opened.

    Added 2026-08-20 (R2-P23): ``launch`` used to discard
    ``wait_until_up``'s boolean and open the window anyway, showing the
    user a connection-refused page instead of an explanation.
    """


#: Windows only: the byte ``msvcrt.locking`` locks. A Windows byte-range lock
#: is mandatory, so no other handle can READ a locked byte; locking byte 0
#: made the pid payload unreadable to the very user it is written for
#: (PermissionError on open-and-read). Windows permits a lock past the end of
#: the file, so the lock sits far beyond any payload and the pid stays
#: readable while the lock is held.
_WINDOWS_LOCK_OFFSET = 1 << 30


class _InstanceLock:
    """Holds an open lock-file; released on close() or context exit."""

    def __init__(self, path: Path, fh):  # fh: open file handle
        self._path = path
        self._fh = fh

    def close(self):
        try:
            if os.name == "nt":
                import msvcrt
                # Unlock the same byte that was locked.
                os.lseek(self._fh.fileno(), _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl  # type: ignore[import]
                fcntl.flock(self._fh, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                self._fh.close()
            except OSError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _is_windows() -> bool:
    """Platform check with a test seam (path layout only — the msvcrt vs
    fcntl locking branches below must follow the REAL os.name). Tests
    patch THIS, not ``os.name``: patching the global breaks pathlib on
    POSIX (WindowsPath NotImplementedError) and killed the Linux CI run."""
    return os.name == "nt"


def _lock_file_path() -> Path:
    """Return the instance-lock file path (mirrors config_store layout)."""
    env_dir = os.environ.get("COMMANDER_BUILDER_LOCK_DIR")
    if env_dir:
        return Path(env_dir) / "instance.lock"
    localappdata = os.environ.get("LOCALAPPDATA")
    if _is_windows() and localappdata:
        return Path(localappdata) / "commander-builder" / "instance.lock"
    return Path.home() / ".commander-builder" / "instance.lock"


def _acquire_instance_lock(lock_path: Optional[Path] = None) -> _InstanceLock:
    """Attempt a non-blocking exclusive lock on the instance lock-file.

    Raises ``SingleInstanceError`` when another instance already holds it.
    The returned ``_InstanceLock`` must be closed (or used as a context
    manager) to release the lock on exit.

    Implementation note: Windows ``msvcrt.locking`` requires a C-runtime file
    descriptor opened in binary mode. POSIX uses ``fcntl.flock``. Both paths
    are the same file; the locking semantics are:
      Windows: LK_NBLCK on one byte past the payload raises OSError when
        another fd holds it.
      POSIX: LOCK_EX|LOCK_NB raises BlockingIOError when already locked.

    OPEN NON-TRUNCATING, STAMP AFTER LOCKING (round-2 review 2026-08-20,
    R2-P23). The modes here used to be ``"w+b"``/``"w"``, which truncate AT
    OPEN — so a second instance blanked the FIRST instance's pid before its
    own lock attempt failed, destroying the one diagnostic a user has when
    the app says "already running" and no window is visible (a crashed or
    headless instance whose lock the OS still holds). Append modes never
    truncate, and the pid is rewritten only once this process owns the lock.
    """
    path = lock_path or _lock_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    def _stamp_pid(handle, binary: bool) -> None:
        """Replace the payload with our pid. Called only AFTER locking."""
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()).encode() if binary
                     else str(os.getpid()))
        handle.flush()

    try:
        if os.name == "nt":
            import msvcrt
            # Binary for msvcrt.locking's CRT fd; append so the existing
            # payload survives a failed attempt.
            fh = open(path, "a+b")  # noqa: WPS515
            # LK_NBLCK: non-blocking exclusive lock on 1 byte from the fd's
            # current position. That byte is past the payload on purpose
            # (see _WINDOWS_LOCK_OFFSET), so the pid stays readable.
            os.lseek(fh.fileno(), _WINDOWS_LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            _stamp_pid(fh, binary=True)
        else:
            import fcntl  # type: ignore[import]
            fh = open(path, "a+", encoding="ascii")  # noqa: WPS515
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _stamp_pid(fh, binary=False)
    except (OSError, PermissionError) as exc:
        try:
            fh.close()  # type: ignore[possibly-undefined]
        except Exception:  # noqa: BLE001
            pass
        raise SingleInstanceError(
            "Commander Builder is already running. "
            "Only one instance can be open at a time."
        ) from exc
    return _InstanceLock(path, fh)


# --------------------------------------------------------------------------- #
# Icon resolution
# --------------------------------------------------------------------------- #

def _icon_path() -> Optional[Path]:
    """Resolve the app icon PNG path.

    Looks for the icon next to the ``commander_builder`` package -- the same
    base directory where ``data/`` lives. Inside a PyInstaller bundle this
    resolves correctly via ``sys._MEIPASS``; in a dev tree it resolves via
    ``__file__``. Returns ``None`` when the file is absent (never crashes).
    """
    import sys
    # PyInstaller sets _MEIPASS; fall back to the source package dir.
    base: Path
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        base = Path(meipass) / "commander_builder"
    else:
        base = Path(__file__).parent
    candidate = base / "data" / _ICON_FILENAME
    return candidate if candidate.exists() else None


# --------------------------------------------------------------------------- #
# Flask server handle + graceful shutdown
# --------------------------------------------------------------------------- #

class _ServerHandle:
    """Wraps the Flask WSGI server thread and exposes a ``shutdown()`` method
    for graceful stop on window-close."""

    def __init__(self, thread: threading.Thread, shutdown_fn: Callable[[], None]):
        self.thread = thread
        self._shutdown_fn = shutdown_fn

    def shutdown(self) -> None:
        """Signal the Flask server to stop and wait briefly for it to drain."""
        try:
            self._shutdown_fn()
        except Exception:  # noqa: BLE001
            pass
        if self.thread.is_alive():
            self.thread.join(timeout=3.0)


# --------------------------------------------------------------------------- #
# Core helpers
# --------------------------------------------------------------------------- #

def find_free_port(host: str = DEFAULT_HOST) -> int:
    """Bind an ephemeral port and return it. The OS guarantees uniqueness
    at bind time; the tiny race before the Flask server re-binds is
    acceptable for a single-user localhost app."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def wait_until_up(
    host: str, port: int, timeout: float = SERVER_START_TIMEOUT_SEC,
) -> bool:
    """Poll until the server accepts a TCP connection (or timeout). Returns
    True once reachable so the window doesn't open on a blank/refused page."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _default_serve(deck_dir: Optional[str], host: str, port: int) -> _ServerHandle:
    """Build the Flask app and run it on a daemon thread. Returns a
    ``_ServerHandle`` so ``launch()`` can request a graceful shutdown when
    the window closes.

    Daemon so the process exits cleanly when the webview window closes even
    if shutdown() was not called. No reloader -- it double-spawns and breaks
    inside a PyInstaller bundle.
    """
    from werkzeug.serving import make_server  # type: ignore[import]
    from .web.app import create_app
    app = create_app(deck_dir=Path(deck_dir) if deck_dir else None)

    # make_server returns a standard-library wsgiref-compatible server;
    # shutdown() sets an internal flag checked in serve_forever().
    srv = make_server(host, port, app, threaded=True)

    def _run() -> None:
        srv.serve_forever()

    def _stop() -> None:
        srv.shutdown()

    t = threading.Thread(target=_run, name="commander-builder-web", daemon=True)
    t.start()
    return _ServerHandle(t, _stop)


def _resolve_deck_dir(deck_dir: Optional[str]) -> Optional[str]:
    """Resolve the effective deck directory for launch().

    ``deck_dir`` (CLI arg or explicit kwarg) wins; otherwise fall back to
    ``config_store.get_deck_dir()`` so the configured / default value is
    used when launching via the packaged EXE with no CLI flag.
    """
    if deck_dir is not None:
        return deck_dir
    try:
        from .config_store import get_deck_dir
        return str(get_deck_dir())
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------- #
# Main entry point
# --------------------------------------------------------------------------- #

def launch(
    deck_dir: Optional[str] = None,
    host: str = DEFAULT_HOST,
    port: Optional[int] = None,
    *,
    webview=None,
    serve: Optional[Callable[[Optional[str], str, int], _ServerHandle]] = None,
    _acquire_lock: Optional[Callable[[], _InstanceLock]] = None,
    _stop_sims: Optional[Callable[[], object]] = None,
) -> str:
    """Start the app server and open a native window at its URL.

    Blocks until the window is closed (``webview.start()`` runs the GUI
    loop). Returns the served URL -- handy for tests that inject a non-
    blocking fake ``webview``. ``serve`` and ``_acquire_lock`` are injectable
    so tests can avoid spinning a real Flask server or touching the filesystem.

    ``deck_dir`` is resolved via ``_resolve_deck_dir``: an explicit value
    wins; otherwise ``config_store.get_deck_dir()`` supplies the persisted
    or platform-default location.

    Raises ``ServerStartError`` when the server never accepts a connection
    within ``wait_until_up``'s timeout: opening a window onto a refused page
    is exactly what that helper exists to prevent (corrected 2026-08-20,
    R2-P23 — its boolean used to be discarded). The server thread and the
    instance lock are torn down first, so a retry can succeed.

    Window chrome:
    - The app icon is resolved via ``_icon_path()`` and passed to
      ``webview.start()`` — NOT to ``create_window``, which raises TypeError
      on an ``icon=`` kwarg (see the note at the call site).
    - A single-instance lock is acquired before the window opens; a second
      launch raises ``SingleInstanceError`` (injectable via ``_acquire_lock``
      for tests).
    - A ``closing`` event on the webview window signals the Flask server to
      shut down gracefully before the process exits.
    - The same event first stops any running Forge sim (``_stop_sims``,
      by default ``web.process_guard.shutdown``): it ends the Forge
      processes, releases their profile locks and removes the staged
      decks. Without it, closing the window mid-sim left Forge running
      and every later sim refused until the lock aged out. With the real
      pywebview the exit hooks are registered as well
      (``process_guard.install``), so a window that goes away without a
      ``closing`` event is covered too. Injectable for tests.
    """
    is_real_window = webview is None
    if webview is None:
        try:
            import webview as _wv  # type: ignore
        except ImportError as exc:  # pragma: no cover - exercised via message
            raise RuntimeError(
                "pywebview is required for the desktop app. "
                "Install with: pip install commander-builder[desktop]"
            ) from exc
        webview = _wv

    # --- single-instance guard ---
    acquire = _acquire_lock or _acquire_instance_lock
    instance_lock = acquire()

    if _stop_sims is None:
        from .web import process_guard
        if is_real_window:
            # Exit hooks and signal handlers belong to the real app only;
            # a caller that injects its own webview (tests) keeps its
            # process untouched.
            process_guard.install()
        _stop_sims = process_guard.shutdown

    serve_fn = serve or _default_serve
    if port is None:
        port = find_free_port(host)

    effective_deck_dir = _resolve_deck_dir(deck_dir)
    server_handle = serve_fn(effective_deck_dir, host, port)

    # First-run dependency check -- warn (never block).
    try:
        from .bootstrap import check_dependencies
        status = check_dependencies()
        if status.missing:
            print(f"[desktop] missing dependencies: {', '.join(status.missing)} "
                  f"-- run `commander-builder-bootstrap` for details", flush=True)
    except Exception:  # noqa: BLE001
        pass

    # Branch on the readiness probe (R2-P23, 2026-08-20). Before this, the
    # return value was discarded and the window opened regardless — on a
    # slow or failed server start the user got a native window showing
    # ERR_CONNECTION_REFUSED, which reads as "the app is broken" rather than
    # "the server didn't come up". Tear down in reverse order so a retry
    # isn't blocked by our own single-instance lock.
    if not wait_until_up(host, port):
        if hasattr(server_handle, "shutdown"):
            try:
                server_handle.shutdown()
            except Exception:  # noqa: BLE001 — cleanup must not mask the cause
                pass
        instance_lock.close()
        raise ServerStartError(
            f"The Commander Builder server did not start on "
            f"http://{host}:{port}/ within {SERVER_START_TIMEOUT_SEC:.0f}s. "
            f"Nothing was opened. Check the console output above for a "
            f"Flask/werkzeug traceback, then retry; if the port is in use "
            f"by another program, re-run and a free port will be picked."
        )
    url = f"http://{host}:{port}/"

    win = webview.create_window(APP_TITLE, url, width=1280, height=860)

    # Graceful Flask shutdown on window close.
    def _on_closing():
        # Forge first: the server thread is a daemon and the sim threads
        # are too, so nothing else ends the Java processes they started.
        try:
            _stop_sims()
        except Exception:  # noqa: BLE001 - closing must always complete
            pass
        if hasattr(server_handle, "shutdown"):
            server_handle.shutdown()
        instance_lock.close()

    if win is not None and hasattr(win, "events") and hasattr(win.events, "closing"):
        win.events.closing += _on_closing

    # pywebview's window/app icon is a `webview.start()` kwarg -- NOT a
    # create_window() param (passing icon= to create_window raises TypeError
    # on a real window). Only pass it when an icon asset is actually present.
    icon = _icon_path()
    if icon is not None:
        webview.start(icon=str(icon))
    else:
        webview.start()
    return url


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="commander-builder-desktop",
        description="Run Commander Builder as a native desktop window.",
    )
    ap.add_argument("--deck-dir", default=None,
                    help="Directory of .dck files. Overrides the persisted "
                         "deck_dir config setting. If neither is set, uses "
                         "%%USERPROFILE%%\\Documents\\CommanderBuilder\\decks "
                         "(Windows) or ~/Documents/CommanderBuilder/decks.")
    args = ap.parse_args(argv)
    try:
        launch(deck_dir=args.deck_dir)
    except SingleInstanceError as exc:
        print(f"[desktop] {exc}")
        return 1
    except ServerStartError as exc:
        # 2026-08-20 (R2-P23): a server that never came up is a normal
        # operational failure, not a bug — report it like the
        # single-instance case (message + non-zero exit) instead of
        # dumping a traceback on a double-clicked EXE.
        print(f"[desktop] {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
