"""Stop Forge when the app stops.

A web sim runs Forge (a Java process per pod) from a daemon thread.
Nothing stopped those processes when the desktop window or the server
was closed: the JVMs kept running, the staged ``*_proposed_*.dck`` files
stayed on disk and the profile lock files stayed in place, so every
later sim was refused until the lock aged out (six hours). A daemon
thread's ``finally`` blocks do not run at interpreter exit, so the
cleanup the sim code has never happened.

This module is the one place that knows how to end a sim from outside:

* ``shutdown()`` kills the Forge processes this process started, releases
  the profile locks it holds and runs the registered clean-ups (staged
  deck files). It is called by the desktop window's ``closing`` event, by
  an ``atexit`` hook and by the termination signals ``install`` wires up.
* On Windows a job object marked "kill on close" backs that up for the
  cases no Python code runs in (Task Manager, a closed console window):
  while a sim is running, a small watcher puts each Forge process into
  the job, and Windows ends every process in the job when this process
  dies, however it dies.

Forge is found by walking this process's own child tree for ``java`` /
``javaw`` images, so nothing here depends on how ``forge_runner`` starts
it. No new dependency: ``ctypes`` on Windows, ``ps`` elsewhere.

Not covered: a hard kill leaves the profile LOCK FILES behind (only the
processes are ended by the job). They age out by the stale policy in
``forge_batch``.
"""
from __future__ import annotations

import atexit
import os
import signal
import subprocess
import sys
import threading
from typing import Callable, Optional

#: Image names of a Forge process (Forge is started as ``java -jar ...``).
_FORGE_IMAGES = frozenset({"java", "java.exe", "javaw", "javaw.exe"})

#: How often the watcher looks for new Forge processes while a sim runs.
_WATCH_INTERVAL_SEC = 1.0

_mu = threading.RLock()
_installed = False
_shutdown_done = False
_active_sims = 0
_watcher: Optional[threading.Thread] = None
_watch_wake = threading.Event()
_cleanups: "dict[int, Callable[[], None]]" = {}
_next_cleanup_id = 0
_job_handle = None  # Windows job object handle, created on first use
_adopted: "set[int]" = set()


# --------------------------------------------------------------------------- #
# Process tree
# --------------------------------------------------------------------------- #

def _process_table() -> "list[tuple[int, int, str]]":
    """``(pid, parent pid, image name)`` for every process, best effort.

    An empty list when the table cannot be read; callers then simply find
    no Forge process."""
    if os.name == "nt":
        return _process_table_windows()
    return _process_table_posix()


def _process_table_posix() -> "list[tuple[int, int, str]]":
    try:
        out = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid=,comm="],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            rows.append((int(parts[0]), int(parts[1]),
                         os.path.basename(parts[2].strip())))
        except ValueError:
            continue
    return rows


def _process_table_windows() -> "list[tuple[int, int, str]]":
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    TH32CS_SNAPPROCESS = 0x00000002
    invalid = wintypes.HANDLE(-1).value
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == invalid:
        return []
    rows = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            rows.append((int(entry.th32ProcessID),
                         int(entry.th32ParentProcessID),
                         str(entry.szExeFile)))
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return rows


def _started_after_us(pid: int) -> bool:
    """Windows only: was ``pid`` created after this process?

    A parent pid in the process table is just a number; Windows reuses
    pids, so a process whose real parent died long ago can appear to be
    our child. A real child cannot be older than its parent. Anything
    that cannot be checked counts as "not ours" (nothing is killed on a
    guess)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    def created(process_id: int) -> Optional[int]:
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel32.GetProcessTimes(
                    handle, *[ctypes.byref(t) for t in times]):
                return None
            return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        finally:
            kernel32.CloseHandle(handle)

    ours, theirs = created(os.getpid()), created(pid)
    return ours is not None and theirs is not None and theirs >= ours


def forge_children(root_pid: Optional[int] = None) -> "list[int]":
    """Pids of the Forge (``java``) processes in ``root_pid``'s child
    tree (this process's by default). Best effort, never raises."""
    root = os.getpid() if root_pid is None else root_pid
    try:
        table = _process_table()
    except Exception:  # noqa: BLE001 - a broken table means "none found"
        return []
    children: "dict[int, list[tuple[int, str]]]" = {}
    for pid, ppid, image in table:
        if pid != ppid:
            children.setdefault(ppid, []).append((pid, image))
    found: "list[int]" = []
    seen = {root}
    stack = [root]
    while stack:
        for pid, image in children.get(stack.pop(), []):
            if pid in seen:
                continue
            if os.name == "nt":
                try:
                    if not _started_after_us(pid):
                        continue
                except Exception:  # noqa: BLE001
                    continue
            seen.add(pid)
            stack.append(pid)
            if image.lower() in _FORGE_IMAGES:
                found.append(pid)
    return found


def _kill(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        PROCESS_TERMINATE = 0x0001
        handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if not handle:
            return False
        try:
            return bool(kernel32.TerminateProcess(handle, 1))
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, signal.SIGKILL)
        return True
    except OSError:
        return False


def kill_forge_children() -> int:
    """End every Forge process this process started. Returns how many
    were ended."""
    return sum(1 for pid in forge_children() if _kill(pid))


# --------------------------------------------------------------------------- #
# Windows job object ("kill on close")
# --------------------------------------------------------------------------- #

def _job():
    """The process-wide job object, or None (not Windows / cannot be
    created). Every process assigned to it is ended by Windows when the
    last handle to the job closes, which is when this process ends."""
    global _job_handle
    if os.name != "nt":
        return None
    with _mu:
        if _job_handle is not None:
            return _job_handle or None
        import ctypes
        from ctypes import wintypes

        class BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in (
                "ReadOperationCount", "WriteOperationCount",
                "OtherOperationCount", "ReadTransferCount",
                "WriteTransferCount", "OtherTransferCount")]

        class EXTENDED(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.CreateJobObjectW.argtypes = [
                ctypes.c_void_p, wintypes.LPCWSTR]
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                _job_handle = 0
                return None
            info = EXTENDED()
            info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
            JobObjectExtendedLimitInformation = 9
            if not kernel32.SetInformationJobObject(
                    handle, JobObjectExtendedLimitInformation,
                    ctypes.byref(info), ctypes.sizeof(info)):
                kernel32.CloseHandle(wintypes.HANDLE(handle))
                _job_handle = 0
                return None
            _job_handle = handle
        except Exception:  # noqa: BLE001 - the job is a backstop, not a must
            _job_handle = 0
            return None
        return _job_handle


def _assign_to_job(pid: int) -> bool:
    job = _job()
    if not job:
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    PROCESS_SET_QUOTA, PROCESS_TERMINATE = 0x0100, 0x0001
    handle = kernel32.OpenProcess(
        PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
    if not handle:
        return False
    try:
        return bool(kernel32.AssignProcessToJobObject(job, handle))
    finally:
        kernel32.CloseHandle(handle)


def adopt_forge_children() -> int:
    """Put every Forge process not yet in the job into it. Windows only;
    returns how many were added."""
    if os.name != "nt":
        return 0
    added = 0
    for pid in forge_children():
        with _mu:
            if pid in _adopted:
                continue
        if _assign_to_job(pid):
            with _mu:
                _adopted.add(pid)
            added += 1
    return added


def _watch() -> None:
    global _watcher
    while True:
        with _mu:
            if _active_sims <= 0 or _shutdown_done:
                _watcher = None
                return
        try:
            adopt_forge_children()
        except Exception:  # noqa: BLE001 - never let the watcher die loudly
            pass
        _watch_wake.wait(_WATCH_INTERVAL_SEC)
        _watch_wake.clear()


class sim_running:
    """Context manager around one Forge sim.

    While at least one is open (and ``install`` has been called, on
    Windows) the watcher thread keeps adding new Forge processes to the
    kill-on-close job. ``cleanup`` is called by ``shutdown`` if the app
    stops before the sim ends; it is dropped again on a normal exit."""

    def __init__(self, cleanup: Optional[Callable[[], None]] = None) -> None:
        self._cleanup = cleanup
        self._cleanup_id: Optional[int] = None

    def __enter__(self) -> "sim_running":
        global _active_sims, _watcher, _next_cleanup_id
        with _mu:
            _active_sims += 1
            if self._cleanup is not None:
                _next_cleanup_id += 1
                self._cleanup_id = _next_cleanup_id
                _cleanups[self._cleanup_id] = self._cleanup
            if (_installed and os.name == "nt" and _watcher is None
                    and not _shutdown_done):
                _watcher = threading.Thread(
                    target=_watch, name="forge-process-guard", daemon=True)
                _watcher.start()
        return self

    def __exit__(self, *exc) -> bool:
        global _active_sims
        with _mu:
            _active_sims = max(0, _active_sims - 1)
            if self._cleanup_id is not None:
                _cleanups.pop(self._cleanup_id, None)
        _watch_wake.set()
        return False


def is_shutting_down() -> bool:
    return _shutdown_done


# --------------------------------------------------------------------------- #
# Shutdown
# --------------------------------------------------------------------------- #

def release_profile_locks() -> int:
    """Release every Forge profile lock this process holds. Returns how
    many were released. ``ProfileLock.release`` only removes a lock file
    that still carries this process's own payload."""
    try:
        from .. import forge_batch
        locks = forge_batch._LOCK_HEARTBEAT.tracked()
    except Exception:  # noqa: BLE001
        return 0
    released = 0
    for lock in locks:
        try:
            lock.release()
            released += 1
        except Exception:  # noqa: BLE001 - release() promises not to raise
            pass
    return released


def shutdown(*, exiting: bool = True) -> dict:
    """End running sims: kill Forge, release profile locks, run the
    registered clean-ups. Safe to call more than once and from any
    thread; later calls sweep again (a sim thread may have started one
    more Forge process in between).

    ``exiting=True`` (the default, and what every real caller means)
    additionally puts THIS process into the kill-on-close job on Windows,
    so a Forge process started after this sweep still dies with us. Pass
    False only when the process is going to keep running (tests).

    Returns ``{"killed", "locks_released", "cleanups"}`` counts.
    """
    global _shutdown_done
    with _mu:
        _shutdown_done = True
        cleanups = list(_cleanups.values())
        _cleanups.clear()
    _watch_wake.set()
    if exiting and os.name == "nt":
        try:
            _assign_to_job(os.getpid())
        except Exception:  # noqa: BLE001
            pass
    try:
        killed = kill_forge_children()
    except Exception:  # noqa: BLE001
        killed = 0
    locks = release_profile_locks()
    ran = 0
    for fn in cleanups:
        try:
            fn()
            ran += 1
        except Exception:  # noqa: BLE001 - one failed clean-up, not all
            pass
    return {"killed": killed, "locks_released": locks, "cleanups": ran}


def reset_for_tests() -> None:
    """Forget a previous ``shutdown`` so later sims in the same process
    are guarded again. Test seam only."""
    global _shutdown_done, _active_sims
    with _mu:
        _shutdown_done = False
        _active_sims = 0
        _cleanups.clear()
        _adopted.clear()


def install() -> None:
    """Wire ``shutdown`` to process exit. Idempotent.

    * ``atexit`` covers a normal exit and Ctrl-C (KeyboardInterrupt out
      of the server loop).
    * SIGTERM, and SIGBREAK on Windows (Ctrl-Break, and what
      ``taskkill`` without ``/F`` and service managers send), run the
      same sweep and then exit. Signals can only be set from the main
      thread; anywhere else that step is skipped.
    * The Windows job object covers a hard kill (see the module notes).
    """
    global _installed
    with _mu:
        if _installed:
            return
        _installed = True
    atexit.register(shutdown)
    _job()

    def _on_signal(signum, _frame):
        shutdown()
        # The conventional "killed by signal" exit status.
        sys.exit(128 + int(signum))

    for name in ("SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _on_signal)
        except (ValueError, OSError):
            # Not the main thread, or not settable here.
            pass
