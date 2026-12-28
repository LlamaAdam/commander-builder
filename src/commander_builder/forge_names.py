"""Card names as Forge accepts them on a ``.dck`` card line.

WHY (2026-12-28). Scryfall, Moxfield and EDHREC name a two-part card
``Front // Back``. Forge takes that form only for real split cards
(``Fire // Ice``, aftermath and fuse cards, Rooms: Scryfall layout
``split``, Forge ``AlternateMode:Split``). Every other two-part card
(transform, modal double-faced, adventure, flip, prepare, ...) is known
to Forge by its FRONT face alone. A line such as

    1 Valakut Awakening // Valakut Stoneforge|ZNR|174

makes Forge log ``An unsupported card was requested`` and load the deck
WITHOUT the card. 386 of the owner's 506 deck files held such lines, one
of them a commander (Norman Osborn // Green Goblin), so sims before this
date ran without those cards.

This module is the one place that decides the name:

* :func:`forge_card_name`: one name.
* :func:`forge_names_text`: a whole deck text, changing only the name
  part of the affected card lines (line endings, ``|SET|num``, foil
  marker, quantities, comments and metadata are kept as they are).
* :func:`check_deck_text`: what Forge would drop from a deck text; the
  pre-sim guard and the web save response use it.

The layout comes from card data (``lookup(name) -> card dict | None``,
the ``scryfall_client.lookup_card`` contract). With no card data the
name is NOT guessed: ``//`` also joins a partner pair in EDHREC labels,
and cutting a split card to its first half would be a different error.
Such names stay as written and are reported as unresolved.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from .dck_utils import CARD_LINE_RE

Lookup = Callable[[str], Optional[dict]]

SEPARATOR = " // "

#: Scryfall layouts whose ``A // B`` name is also Forge's name.
SPLIT_LAYOUTS = frozenset({"split"})

#: Run this to fix deck files on disk; named in every message that
#: reports a line Forge would drop.
REPAIR_COMMAND = "commander-repair-forge-names"

#: Sections of a ``.dck`` that hold no card lines.
_NON_CARD_SECTIONS = frozenset({"[metadata]"})

RESOLVED_SAME = "same"
RESOLVED_FRONT = "front"
UNRESOLVED = "unresolved"


def _fold(name: str) -> str:
    return " ".join(str(name).lower().split())


def front_face(name: str) -> str:
    """The part of ``name`` before the first `` // `` (``name`` when it
    has none)."""
    return str(name).split(SEPARATOR, 1)[0].strip()


def cache_lookup(name: str) -> Optional[dict]:
    """The default card data: the local Scryfall snapshot cache, never
    the network. A read error is a miss."""
    from .scryfall_client import lookup_card

    try:
        return lookup_card(name, cache_only=True)
    except Exception:  # noqa: BLE001 - a bad snapshot is "no card data"
        return None


def _card_for(name: str, lookup: Lookup) -> Optional[dict]:
    """The card whose full name is ``name``, or None. The front-face
    alias is tried too, but only a card whose own name is ``name``
    counts: "Fire" alone must never answer for another card."""
    for query in (name, front_face(name)):
        try:
            card = lookup(query)
        except Exception:  # noqa: BLE001 - same tolerance as oracle_file.chain
            card = None
        if isinstance(card, dict) and _fold(card.get("name") or "") == _fold(name):
            return card
    return None


def resolve(name: str, lookup: Optional[Lookup] = None,
            layout: Optional[str] = None) -> tuple[str, str]:
    """``(forge_name, status)`` for one card name.

    ``status`` is ``"same"`` (no `` // ``, or a split card), ``"front"``
    (reduced to the front face) or ``"unresolved"`` (an ``A // B`` name
    with no known layout: returned unchanged). ``layout`` short-cuts the
    lookup when the caller already holds it (a Moxfield card entry).
    """
    text = str(name or "")
    if SEPARATOR not in text:
        return text, RESOLVED_SAME
    if not layout:
        card = _card_for(text.strip(), lookup or cache_lookup)
        layout = (card or {}).get("layout")
    if not layout or not isinstance(layout, str):
        return text, UNRESOLVED
    if layout.lower() in SPLIT_LAYOUTS:
        return text, RESOLVED_SAME
    return front_face(text), RESOLVED_FRONT


def forge_card_name(name: str, lookup: Optional[Lookup] = None, *,
                    layout: Optional[str] = None,
                    unresolved: Optional[list] = None) -> str:
    """The name Forge accepts for ``name``.

    A ``Front // Back`` name whose card layout is not ``split`` becomes
    the front face; everything else is returned unchanged. When the
    layout is unknown the name is returned unchanged and, if a list was
    passed as ``unresolved``, appended to it.
    """
    out, status = resolve(name, lookup, layout)
    if status == UNRESOLVED and unresolved is not None and out not in unresolved:
        unresolved.append(out)
    return out


@dataclass
class NameFix:
    """Result of :func:`forge_names_text`."""

    text: str
    #: ``(old_line, new_line)`` for every changed card line, in order.
    changes: list = field(default_factory=list)
    #: ``A // B`` names with no known layout, left as written.
    unresolved: list = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.changes)


def _card_lines(text: str):
    """Yield ``(index, body, start, end)`` for every card line of
    ``text`` split with ``keepends`` that holds `` // ``. ``body`` is the
    line without its ending; ``body[start:end]`` is the card name."""
    in_cards = False
    for i, raw in enumerate(text.splitlines(keepends=True)):
        body = raw.rstrip("\r\n")
        stripped = body.strip().lstrip("\ufeff")
        if stripped.startswith("[") and stripped.endswith("]"):
            in_cards = stripped.lower() not in _NON_CARD_SECTIONS
            continue
        if not in_cards or SEPARATOR not in body:
            continue
        indent = len(body) - len(body.lstrip())
        m = CARD_LINE_RE.match(body.strip())
        if m:
            yield i, body, indent + m.start(2), indent + m.end(2)


def forge_names_text(text: str, lookup: Optional[Lookup] = None) -> NameFix:
    """``text`` with every card line named the way Forge wants it.

    Only the name of an affected line changes: its quantity, foil
    marker, ``|SET|num`` tail, indentation and line ending stay, and so
    does every other line. A deck with nothing to fix comes back as the
    same string.
    """
    if not text or SEPARATOR not in text:
        return NameFix(text=text or "")
    lines = text.splitlines(keepends=True)
    fix = NameFix(text=text)
    memo: dict[str, tuple[str, str]] = {}
    for i, body, start, end in _card_lines(text):
        name = body[start:end]
        if name not in memo:
            memo[name] = resolve(name, lookup)
        new_name, status = memo[name]
        if status == UNRESOLVED:
            if name not in fix.unresolved:
                fix.unresolved.append(name)
            continue
        if status != RESOLVED_FRONT:
            continue
        new_body = body[:start] + new_name + body[end:]
        lines[i] = new_body + lines[i][len(body):]
        fix.changes.append((body.strip(), new_body.strip()))
    if fix.changes:
        fix.text = "".join(lines)
    return fix


def forge_deck_text(text: str, lookup: Optional[Lookup] = None) -> str:
    """:func:`forge_names_text` for a writer that only wants the text."""
    return forge_names_text(text, lookup).text


@dataclass
class NameCheck:
    """What Forge would do with the ``A // B`` lines of one deck."""

    #: Names Forge will drop: a non-split card written ``A // B``.
    dropped: list = field(default_factory=list)
    #: ``A // B`` names with no card data: cannot be told either way.
    unresolved: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.dropped


def check_deck_text(text: str, lookup: Optional[Lookup] = None) -> NameCheck:
    """Which card lines of ``text`` Forge would drop for their name."""
    fix = forge_names_text(text, lookup)
    dropped: list = []
    for old, _new in fix.changes:
        m = CARD_LINE_RE.match(old)
        name = m.group(2) if m else old
        if name not in dropped:
            dropped.append(name)
    return NameCheck(dropped=dropped, unresolved=list(fix.unresolved))


def same_card(a: str, b: str) -> bool:
    """True when two names can be the same card: equal, or one is the
    front face of the other (``Valakut Awakening`` in the deck file and
    in a Forge log, ``Valakut Awakening // Valakut Stoneforge`` in card
    data)."""
    fa, fb = _fold(a), _fold(b)
    if fa == fb:
        return True
    if SEPARATOR in fa and SEPARATOR not in fb:
        return _fold(front_face(fa)) == fb
    if SEPARATOR in fb and SEPARATOR not in fa:
        return _fold(front_face(fb)) == fa
    return False


# --------------------------------------------------------------------------- #
# Sim guard: before a run (names Forge will drop) and after it (names it did)
# --------------------------------------------------------------------------- #

class ForgeNameError(ValueError):
    """A compared deck holds a card line Forge would drop for its name."""


def _join(names) -> str:
    return "; ".join(str(n) for n in names)


def _read(path) -> Optional[str]:
    from .dck_utils import read_deck_text

    try:
        return read_deck_text(path, warn=False)
    except OSError:
        return None


def refusal_message(dropped: dict) -> str:
    """The fail-fast text for ``{deck file name: [names Forge drops]}``."""
    parts = [f"{deck}: {_join(names)}" for deck, names in dropped.items()]
    count = sum(len(names) for names in dropped.values())
    return (
        f"Forge would drop {count} card(s) written as 'Front // Back' "
        f"({' | '.join(parts)}). Forge knows a double-faced card by its "
        f"front face only, so the sim would run without them. Nothing was "
        f"run. Fix the deck files first: {REPAIR_COMMAND} (dry run), then "
        f"{REPAIR_COMMAND} --apply."
    )


def check_sim_decks(compared, others=(), lookup: Optional[Lookup] = None,
                    say=None) -> dict:
    """Check the decks of a sim for names Forge would drop.

    ``compared`` / ``others`` are deck file paths (the decks under test /
    the filler seats). Raises :class:`ForgeNameError` when a COMPARED
    deck holds such a line. A filler deck that does is reported with a
    printed warning and in the returned dict, and the run goes on.
    Returns ``{"filler_dropped": {file: [names]}, "unresolved": {file:
    [names]}}`` (both empty when there is nothing to say). An unreadable
    file is skipped here: the caller already reports a missing deck.
    """
    say = say or (lambda line: print(line, flush=True))
    out: dict = {"filler_dropped": {}, "unresolved": {}}
    refused: dict = {}
    seen: set = set()
    for path, is_compared in ([(p, True) for p in compared]
                              + [(p, False) for p in others]):
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        text = _read(path)
        if text is None or SEPARATOR not in text:
            continue
        check = check_deck_text(text, lookup)
        name = getattr(path, "name", None) or str(path)
        if check.unresolved:
            out["unresolved"][name] = list(check.unresolved)
        if not check.dropped:
            continue
        if is_compared:
            refused[name] = list(check.dropped)
        else:
            out["filler_dropped"][name] = list(check.dropped)
    if refused:
        raise ForgeNameError(refusal_message(refused))
    for name, names in out["filler_dropped"].items():
        say(f"WARNING: filler deck {name} will play without {len(names)} "
            f"card(s) Forge drops for their 'Front // Back' name: "
            f"{_join(names)}. Fix with {REPAIR_COMMAND} --apply.")
    for name, names in out["unresolved"].items():
        say(f"WARNING: {name}: no card data for {len(names)} two-part "
            f"name(s), so it is not known whether Forge loads them: "
            f"{_join(names)}.")
    return out


_UNSUPPORTED_ENTRY = re.compile(r'^"(?P<name>.*?)"\s+from\s+"[^"]*"\s*\.?\s*$')


def unsupported_name(entry: str) -> str:
    """The card name in what Forge printed after ``An unsupported card
    was requested:`` (``"Name" from "SET".`` in Forge 2.0.12 to 2.0.16;
    any other text is taken as the name itself)."""
    text = str(entry or "").strip()
    m = _UNSUPPORTED_ENTRY.match(text)
    return (m.group("name") if m else text).strip()


def _deck_names(text: str) -> list:
    names = []
    in_cards = False
    for raw in (text or "").splitlines():
        s = raw.strip().lstrip("\ufeff")
        if s.startswith("[") and s.endswith("]"):
            in_cards = s.lower() not in _NON_CARD_SECTIONS
            continue
        if in_cards:
            m = CARD_LINE_RE.match(s)
            if m and m.group(2).strip():
                names.append(m.group(2).strip())
    return names


def unsupported_report(entries, deck_paths, compared=()) -> list:
    """Which deck each card Forge refused belongs to.

    ``entries`` are ``log_parser``'s ``unsupported_cards`` strings,
    ``deck_paths`` the deck files of the run, ``compared`` the file names
    of the decks under test. Returns one dict per card, each once::

        {"card": "Valakut Awakening // Valakut Stoneforge",
         "decks": ["[USER] Deck [B3].dck"], "compared": True}

    Cards of a compared deck come first. ``decks`` is empty when no deck
    of the run lists the card under that name.
    """
    cards: list = []
    for entry in entries or ():
        name = unsupported_name(entry)
        if name and name not in cards:
            cards.append(name)
    if not cards:
        return []
    compared_names = {str(c) for c in compared}
    lists = []
    seen: set = set()
    for path in deck_paths:
        file_name = getattr(path, "name", None) or str(path)
        if file_name in seen:
            continue
        seen.add(file_name)
        text = _read(path)
        if text is not None:
            lists.append((file_name, [_fold(n) for n in _deck_names(text)]))
    out = []
    for card in cards:
        decks = [file_name for file_name, names in lists
                 if any(same_card(card, n) for n in names)]
        out.append({
            "card": card, "decks": decks,
            "compared": any(d in compared_names for d in decks),
        })
    out.sort(key=lambda row: not row["compared"])
    return out


def merge_unsupported(first, second) -> list:
    """Two :func:`unsupported_report` lists as one (a card once, its
    decks merged)."""
    merged: dict = {}
    for row in list(first or []) + list(second or []):
        have = merged.setdefault(row["card"], {
            "card": row["card"], "decks": [], "compared": False})
        for deck in row.get("decks") or []:
            if deck not in have["decks"]:
                have["decks"].append(deck)
        have["compared"] = have["compared"] or bool(row.get("compared"))
    return sorted(merged.values(), key=lambda row: not row["compared"])


def unsupported_lines(report) -> list:
    """Printed warning lines for an :func:`unsupported_report` list."""
    lines = []
    compared = [r for r in report or [] if r.get("compared")]
    others = [r for r in report or [] if not r.get("compared")]
    if compared:
        lines.append(
            f"WARNING: Forge refused {len(compared)} card(s) of a compared "
            f"deck and played WITHOUT them, so this result is suspect:")
        for row in compared:
            lines.append(f"  - {row['card']} ({_join(row['decks'])})")
        if any(SEPARATOR in r["card"] for r in compared):
            lines.append(f"  A 'Front // Back' name is fixed by "
                         f"{REPAIR_COMMAND} --apply.")
    if others:
        lines.append(
            f"NOTE: Forge refused {len(others)} card(s) of filler decks "
            f"(those seats played without them): "
            + _join(f"{r['card']}" + (f" ({_join(r['decks'])})" if r["decks"] else "")
                    for r in others))
    return lines
