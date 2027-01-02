"""Make a scripted Forge output seat its decks the way Forge does.

Forge seats decks in command-line order: ``Ai(N)`` is the N-th deck after
``-d`` (SimulateMatch.java, the loop over ``params.get("d")``). Since
2026-12-30 the sim code attributes results by that seat, not by the name
Forge prints. Many older tests script one fixed output ("Ai(1)-Old ...
Ai(2)-New ...") and return it for every pod, whatever order the decks
were passed in; real Forge would have printed the seats in the order of
that call. ``seat_like_forge`` renumbers the ``Ai(N)-`` tags of such an
output to the order of the pod it is returned for, so the scripted output
says what Forge would have said. Names are not touched. An output whose
names cannot be matched one-to-one to the pod's files is returned as is.
"""
from __future__ import annotations

import copy
import re

from commander_builder.log_parser import _normalize

_TAG = re.compile(r"Ai\((\d+)\)-")
_NAME_END = re.compile(
    r"(: \d+(?= Ai\(|\s*$)| has won\b| has lost\b|\)\s*$| \d+ > -?\d+\s*$| \w+\s*$)")


def _names_by_seat(stdout: str) -> dict:
    names: dict = {}
    for line in stdout.splitlines():
        parts = _TAG.split(line)
        for seat, rest in zip(parts[1::2], parts[2::2]):
            m = _NAME_END.search(rest)
            name = (rest[:m.start()] if m else rest).strip()
            if name:
                names.setdefault(int(seat), set()).add(_normalize(name))
    return names


def seat_map(stdout: str, pod: list) -> dict:
    """{seat in ``stdout``: seat Forge would have used for ``pod``}; empty
    when the output already matches or cannot be matched."""
    by_file = {_normalize(name): i + 1 for i, name in enumerate(pod)}
    mapping: dict = {}
    for seat, names in _names_by_seat(stdout or "").items():
        targets = {by_file[n] for n in names if n in by_file}
        if len(targets) == 1:
            mapping[seat] = targets.pop()
    if not mapping or all(k == v for k, v in mapping.items()):
        return {}
    if len(set(mapping.values())) != len(mapping):
        return {}
    # Seats with an unknown name keep their number when it is still free,
    # else take the lowest free one.
    used = set(mapping.values())
    free = [s for s in range(1, len(pod) + 1) if s not in used]
    seen = {int(s) for s in _TAG.findall(stdout)}
    for seat in sorted(seen - set(mapping)):
        if seat not in used:
            mapping[seat] = seat
            used.add(seat)
            if seat in free:
                free.remove(seat)
        elif free:
            mapping[seat] = free.pop(0)
            used.add(mapping[seat])
    return mapping


def apply_seat_map(text: str, mapping: dict) -> str:
    if not mapping:
        return text
    return _TAG.sub(lambda m: f"Ai({mapping.get(int(m.group(1)), int(m.group(1)))})-", text)


def seat_like_forge(stdout: str, pod: list) -> str:
    return apply_seat_map(stdout, seat_map(stdout, pod))


class ForgeSeatedRunner:
    """Wraps a scripted runner: what it returns (and what it feeds to
    ``abort_check`` / ``on_line``) is renumbered to the order of the pod
    of that call. Everything else passes through."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def run(self, pod, *args, **kwargs):
        pod_list = list(pod)
        # Lines streamed to abort_check arrive before the whole output is
        # known: derive the map from the line itself when it names decks.
        def _wrap_stream(cb):
            if cb is None:
                return None

            def _cb(line):
                return cb(seat_like_forge_line(line, pod_list))
            return _cb

        for key in ("abort_check", "on_line"):
            if key in kwargs:
                kwargs[key] = _wrap_stream(kwargs[key])
        result = self._inner.run(pod, *args, **kwargs)
        out = getattr(result, "stdout", None)
        if isinstance(out, str):
            fixed = seat_like_forge(out, pod_list)
            if fixed != out:
                result = copy.copy(result)
                result.stdout = fixed
        return result


def seat_like_forge_line(line: str, pod: list) -> str:
    """One streamed line renumbered on its own evidence: each ``Ai(N)-name``
    whose name is a file of ``pod`` gets that file's seat."""
    by_file = {_normalize(name): i + 1 for i, name in enumerate(pod)}
    parts = _TAG.split(line)
    if len(parts) < 3:
        return line
    out = [parts[0]]
    for seat, rest in zip(parts[1::2], parts[2::2]):
        m = _NAME_END.search(rest)
        name = _normalize((rest[:m.start()] if m else rest).strip())
        out.append(f"Ai({by_file.get(name, int(seat))})-{rest}")
    return "".join(out)
