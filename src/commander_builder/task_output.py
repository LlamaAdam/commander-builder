"""Whole-block console output for tasks that run at the same time.

Several comparisons of a meta-test run in worker threads and every one
of them prints its own progress lines, so the console showed the lines
of all of them mixed together. ``whole_task_output`` collects what each
task prints and writes it in one piece when that task ends.

``contextlib.redirect_stdout`` cannot do this: it replaces ``sys.stdout``
for every thread at once. Here ``sys.stdout`` is replaced once, for the
length of the block, by a router that looks at the calling thread: a
thread running a wrapped task writes into that task's own buffer, every
other thread writes straight through.
"""
from __future__ import annotations

import sys
import threading
from contextlib import contextmanager
from functools import wraps
from typing import Callable, Iterator


class _ThreadOutputRouter:
    """A stand-in for ``sys.stdout`` that buffers per thread on request."""

    def __init__(self, target) -> None:
        self._target = target
        self._local = threading.local()
        self._write_lock = threading.Lock()

    def write(self, text: str) -> int:
        parts = getattr(self._local, "parts", None)
        if parts is not None:
            parts.append(text)
            return len(text)
        with self._write_lock:
            return self._target.write(text)

    def flush(self) -> None:
        if getattr(self._local, "parts", None) is None:
            self._target.flush()

    def __getattr__(self, name: str):
        # encoding, isatty, fileno and the rest: whatever the real one says.
        return getattr(self._target, name)

    def run_collected(self, fn: Callable, args: tuple, kwargs: dict):
        """Run ``fn`` with this thread's output collected; write it whole
        when ``fn`` returns or raises."""
        outer = getattr(self._local, "parts", None)
        self._local.parts = []
        try:
            return fn(*args, **kwargs)
        finally:
            text = "".join(self._local.parts)
            self._local.parts = outer
            if outer is not None:
                # A wrapped task inside a wrapped task: one block, the outer one.
                outer.append(text)
            elif text:
                with self._write_lock:
                    self._target.write(text)
                    self._target.flush()


@contextmanager
def whole_task_output() -> Iterator[Callable[[Callable], Callable]]:
    """Yield ``whole``: ``whole(fn)`` is ``fn`` with everything it prints
    (from the thread that calls it) held back and written in one piece
    when it ends, also when it raises. Output from any other code in the
    block is written at once. ``sys.stdout`` is put back on the way out."""
    target = sys.stdout
    router = _ThreadOutputRouter(target)

    def whole(fn: Callable) -> Callable:
        @wraps(fn)
        def collected(*args, **kwargs):
            return router.run_collected(fn, args, kwargs)
        return collected

    sys.stdout = router
    try:
        yield whole
    finally:
        # Leave a stdout someone else installed in the meantime alone; the
        # router passes through to the real one for every thread by then.
        if sys.stdout is router:
            sys.stdout = target
