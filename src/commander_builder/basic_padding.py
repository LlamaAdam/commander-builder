"""Basic lands added to fill a short list: say so at write time, record
it in the deck file, and flag lists that look padded.

WHY THIS MODULE (2026-12-27). Several of the owner's ` v2` deck files hold
far more lands than the lists they sit beside: one Hakbal of the Surging
Soul copy has 30 basics and 49 lands where its unversioned copy has 18
basics and 33 lands, and four more decks show the same sign (44 lands
against 33, 41 against 29, 42 against 34, and one at 46). A 100-card list
with 49 lands loads in Forge and passes every size check, so nothing in
the tool said anything.

The tool does add basics on purpose. ``web/deck_text_ops._pad_main_to_target``
tops a short [Main] up to ``100 - commanders`` so Forge will load the
deck, and the write path (``proposer.apply_proposal_to_deck``) reported the
count on the proposal and in one CLI line, but wrote nothing into the
file. A deck padded with 12 basics was, a week later, indistinguishable
from a deck that was built with them.

WHAT THIS MODULE DOES

1. A limit. ``check_write`` refuses (``BasicPaddingRefused``) when a write
   would add more than ``PADDING_REFUSE_ABOVE`` basics, unless the caller
   passes ``allow=True`` or the environment variable
   ``COMMANDER_BUILDER_ALLOW_BASIC_PADDING`` is set to 1. One or two
   basics is the size of an import that dropped a card; a dozen means the
   source list is not the deck.
2. A record. ``stamp_record`` writes ``BasicsPadded=12 (Forest 6, Island
   6)`` into the file's ``[metadata]``. Forge ignores metadata keys it
   does not know: ``Moxfield=``, ``Archidekt=``, ``Protect=``,
   ``DisplayName=`` and ``BracketUnverified=`` are written the same way
   (``moxfield_import.to_dck``, ``dck_meta``). A copy of the file carries
   the record with it; a second padding adds to it.
3. A report-only warning. ``check`` reads one deck and says "possible
   basic padding" from what is on disk:
   (c) the record above;
   (d) basics on lines with no printing in a list whose other lines
       carry one (``15 Forest|J25|95`` beside a bare ``6 Forest``). That
       is the form ``_pad_main_to_target`` has written since it was
       added (2026-05-12): it appends ``<n> <basic>`` lines of its own
       and never touches the list's existing basic line. It is how a
       file padded before the record existed can still be told;
   (a) a sibling file whose name differs only by the `` v<N>`` token
       before the ``[B<n>]`` tag, in the same directory, when this copy
       has at least ``SIBLING_BASICS_MORE`` more basics and fewer nonland
       cards;
   (b) otherwise ``LANDS_HIGH`` lands or more, or basics making up half
       the list in a deck with two or more basic land types.
   It moves no bracket floor and blocks nothing; ``build_shape`` prints
   it and ``commander-bracket-audit --json`` carries it.

WHAT IT CANNOT SAY. A flagged list may be exactly what its owner wants
(a landfall deck with 44 lands). The warning says "possible" and names
the numbers it compared.

Core-layer module: no web imports.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable, Optional

Lookup = Callable[[str], Optional[dict]]

#: A write that would add more basics than this is refused without an
#: explicit override.
PADDING_REFUSE_ABOVE = 2
ALLOW_ENV = "COMMANDER_BUILDER_ALLOW_BASIC_PADDING"
META_KEY = "BasicsPadded"

#: Sibling signal: this copy has at least this many more basics.
SIBLING_BASICS_MORE = 4
#: Absolute signal: this many lands or more.
LANDS_HIGH = 44

_RECORD_LINE = re.compile(
    r"^" + META_KEY + r"=[ \t]*(?P<count>\d+)[ \t]*(?:\((?P<parts>[^)\r\n]*)\))?"
    r"[^\r\n]*(?=\r?$)", re.MULTILINE)
_PART = re.compile(r"^(?P<name>.+?)\s+(?P<n>\d+)$")
_METADATA_HEADER = re.compile(r"^\[metadata\][^\n]*(?:\n|$)",
                              re.IGNORECASE | re.MULTILINE)
_BRACKET_TAG = re.compile(r"^(?P<base>.*?)(?P<tag>\s*\[B[0-9?]\])$", re.IGNORECASE)
_VERSION_TOKEN = re.compile(r"^(?P<root>.+) v(?P<ver>\d+)$")
_BASIC_TYPES = ("plains", "island", "swamp", "mountain", "forest")


class BasicPaddingRefused(RuntimeError):
    """A write would have added more basics than ``PADDING_REFUSE_ABOVE``."""


def _plain(text: str) -> str:
    from .swap_process import plain
    return plain(text)


# --------------------------------------------------------------------------- #
# The record in [metadata]
# --------------------------------------------------------------------------- #
def format_breakdown(breakdown: dict) -> str:
    """``{"Forest": 6, "Island": 6}`` -> ``Forest 6, Island 6``."""
    return ", ".join(f"{name} {n}" for name, n in sorted(breakdown.items()) if n)


def format_record(count: int, breakdown: dict) -> str:
    """The value written after ``BasicsPadded=``."""
    parts = format_breakdown(breakdown)
    return f"{count} ({parts})" if parts else str(count)


def read_record(deck_text: Optional[str]) -> Optional[dict]:
    """The file's ``BasicsPadded=`` record as ``{"count", "breakdown",
    "value"}``, or None when it has none."""
    m = _RECORD_LINE.search(deck_text or "")
    if not m:
        return None
    breakdown: dict[str, int] = {}
    for part in (m.group("parts") or "").split(","):
        pm = _PART.match(part.strip())
        if pm:
            breakdown[pm.group("name")] = int(pm.group("n"))
    count = int(m.group("count"))
    return {"count": count, "breakdown": breakdown,
            "value": format_record(count, breakdown)}


def stamp_record(deck_text: str, count: int, breakdown: dict) -> str:
    """Return ``deck_text`` with ``BasicsPadded=`` recording ``count`` more
    basics. A record already in the file (copied from the list this one
    was written from) is added to, not replaced: those basics are still
    in the list. ``count`` of 0 returns the text unchanged."""
    if count <= 0:
        return deck_text
    old = read_record(deck_text)
    total = count + (old["count"] if old else 0)
    merged = dict(old["breakdown"]) if old else {}
    for name, n in (breakdown or {}).items():
        merged[name] = merged.get(name, 0) + int(n)
    line = f"{META_KEY}={format_record(total, merged)}"
    if old:
        return _RECORD_LINE.sub(lambda _m: line, deck_text, count=1)
    from .dck_meta import line_ending
    nl = line_ending(deck_text)
    m = _METADATA_HEADER.search(deck_text)
    if not m:
        return f"[metadata]{nl}{line}{nl}" + deck_text
    # Right below Name= when the section has one (Name= stays the first
    # key), else right below the header.
    at = m.end()
    nm = re.compile(r"^Name=[^\r\n]*\r?(?:\n|$)", re.MULTILINE).search(deck_text, m.end())
    nxt = re.compile(r"^\[", re.MULTILINE).search(deck_text, m.end())
    if nm and (nxt is None or nm.start() < nxt.start()):
        at = nm.end()
    head = deck_text[:at]
    if head and not head.endswith("\n"):
        head += nl
    return head + line + nl + deck_text[at:]


def allowed_by_env() -> bool:
    return os.environ.get(ALLOW_ENV, "").strip().lower() in ("1", "true", "yes")


def check_write(count: int, breakdown: dict, *, deck_name: str,
                source_main: Optional[int] = None,
                target_main: Optional[int] = None,
                allow: bool = False) -> None:
    """Raise ``BasicPaddingRefused`` when a write would add more than
    ``PADDING_REFUSE_ABOVE`` basics and nobody allowed it."""
    if allow or allowed_by_env():
        return
    # A list with no basic land at all makes the padder fall back to
    # Wastes, which make only colourless mana (2026-12-27: two of the
    # owner's decks were filled with 12 Wastes this way, one of them a
    # five-colour deck). Any such fill is refused, whatever its size.
    wastes_only = count > 0 and set(k for k, v in breakdown.items() if v) == {"Wastes"}
    if count <= PADDING_REFUSE_ABOVE and not wastes_only:
        return
    if wastes_only and count <= PADDING_REFUSE_ABOVE:
        raise BasicPaddingRefused(_plain(
            f"refusing to write {deck_name}: it would be filled with {count} "
            f"Wastes to reach a legal size. Wastes are what the padding falls "
            f"back to when the list has no basic land to copy, and they make "
            f"only colourless mana; fix the source list first. To write it "
            f"anyway pass --allow-basic-padding (or allow_basic_padding=True), "
            f"or set {ALLOW_ENV}=1."))
    short = ""
    if source_main is not None and target_main is not None:
        short = (f" The list it is written from has {source_main} cards in "
                 f"[Main], not {target_main}.")
    raise BasicPaddingRefused(_plain(
        f"refusing to write {deck_name}: it would be filled with {count} "
        f"basic lands ({format_breakdown(breakdown)}) to reach a legal "
        f"size.{short} More than {PADDING_REFUSE_ABOVE} added basics means "
        f"the source list is short (an import that dropped cards, or a "
        f"deck still being built); re-import or finish the source list "
        f"first. To write it anyway pass --allow-basic-padding (or "
        f"allow_basic_padding=True), or set {ALLOW_ENV}=1; the file will "
        f"then record {META_KEY}={format_record(count, breakdown)}."))


# --------------------------------------------------------------------------- #
# The report-only warning
# --------------------------------------------------------------------------- #
def version_siblings(path: Path) -> list[Path]:
    """Files beside ``path`` whose names differ from it only by the
    `` v<N>`` token before the ``[B<n>]`` tag: ``[USER] Foo [B3].dck``,
    ``[USER] Foo v2 [B3].dck``, ``[USER] Foo v3 [B3].dck``. A different
    bracket tag, prefix or any other difference in the name is another
    deck. The unversioned file comes first, then versions ascending."""
    path = Path(path)

    def key(p: Path) -> tuple[str, str, Optional[int]]:
        stem = p.stem
        m = _BRACKET_TAG.match(stem)
        base, tag = (m.group("base"), m.group("tag").strip().lower()) if m else (stem, "")
        vm = _VERSION_TOKEN.match(base)
        if vm:
            return vm.group("root"), tag, int(vm.group("ver"))
        return base, tag, None

    root, tag, _ver = key(path)
    out: list[tuple[int, Path]] = []
    try:
        candidates = sorted(path.parent.glob("*.dck"))
    except OSError:
        return []
    for other in candidates:
        if other.name == path.name:
            continue
        o_root, o_tag, o_ver = key(other)
        if o_root == root and o_tag == tag:
            out.append((-1 if o_ver is None else o_ver, other))
    return [p for _rank, p in sorted(out, key=lambda t: (t[0], t[1].name))]


def counts(deck_text: str, lookup: Optional[Lookup] = None) -> dict:
    """[Main] counts for one list: ``cards``, ``basics``, ``basic_types``
    (how many of the five basic land types it holds), and ``lands`` with
    ``lands_unread`` when ``lookup`` could read the list (``lands`` is
    None when more than half the cards have no card row)."""
    from .dck_utils import iter_main_cards
    from .staples import is_basic_land
    cards = basics = 0
    types: set[str] = set()
    for qty, name in iter_main_cards(deck_text or ""):
        cards += qty
        if is_basic_land(name):
            basics += qty
            low = name.lower().strip()
            for t in _BASIC_TYPES:
                if low == t or low.endswith(" " + t):
                    types.add(t)
    out = {"cards": cards, "basics": basics, "basic_types": len(types),
           "lands": None, "lands_unread": None}
    if lookup is not None and cards:
        try:
            from .deck_health import _mana_health_signal
            signal = _mana_health_signal(deck_text, lookup=lookup)
        except Exception:  # noqa: BLE001 - a report line must not fail the audit
            signal = None
        if signal is not None:
            out["lands"] = signal["lands"]
            out["lands_unread"] = signal["lookup_failures"]
    return out


def bare_basic_lines(deck_text: str) -> dict:
    """Basics in [Main] on lines with no ``|SET|CN`` printing, when at
    least half of the list's other card lines carry one: the form the
    tool's own padding writes. ``{"count", "breakdown"}``; count 0 when
    the list has no printings to stand out against (a pasted list)."""
    from .dck_utils import iter_section_lines, parse_card_line
    from .staples import is_basic_land
    bare: dict[str, int] = {}
    others = with_printing = 0
    for line in iter_section_lines(deck_text or "", "Main"):
        parsed = parse_card_line(line)
        if parsed is None or not parsed[1]:
            continue
        qty, name = parsed
        printed = "|" in line
        if is_basic_land(name) and not printed:
            bare[name] = bare.get(name, 0) + qty
        else:
            others += 1
            with_printing += printed
    if not bare or not others or with_printing * 2 < others:
        return {"count": 0, "breakdown": {}}
    return {"count": sum(bare.values()), "breakdown": bare}


def _counts_text(c: dict) -> str:
    text = f"{c['basics']} basics"
    if c["lands"] is not None:
        text += f" and {'at least ' if c['lands_unread'] else ''}{c['lands']} lands"
    return text


def check(deck_text: str, lookup: Optional[Lookup] = None,
          path: Optional[Path] = None) -> dict:
    """Does this list look padded with basics? Report only; never raises.

    Returns ``{"flagged", "signal", "line", "basics", "lands", "cards",
    "recorded", "sibling"}``. ``signal`` is ``"recorded"``, ``"bare_lines"``,
    ``"sibling"``, ``"absolute"`` or None; ``line`` is the one printed line, or None.
    """
    here = counts(deck_text, lookup)
    out: dict = {"flagged": False, "signal": None, "line": None,
                 "basics": here["basics"], "lands": here["lands"],
                 "lands_unread": here["lands_unread"], "cards": here["cards"],
                 "recorded": None, "sibling": None}

    def flag(signal: str, line: str) -> dict:
        out.update(flagged=True, signal=signal,
                   line=_plain(f"possible basic padding: {line}"))
        return out

    record = read_record(deck_text)
    if record:
        out["recorded"] = record
        return flag("recorded", (
            f"the file records {record['count']} basic land"
            f"{'s' if record['count'] != 1 else ''} added to fill a short "
            f"list ({META_KEY}={record['value']}); it has "
            f"{_counts_text(here)} now"))

    bare = bare_basic_lines(deck_text)
    out["bare_basic_lines"] = bare
    if bare["count"] > PADDING_REFUSE_ABOVE:
        return flag("bare_lines", (
            f"{bare['count']} basics on lines with no printing "
            f"({format_breakdown(bare['breakdown'])}) in a list whose other "
            f"lines have one, the form this tool's padding writes; it has "
            f"{_counts_text(here)}"))

    siblings = version_siblings(path) if path is not None else []
    best: Optional[tuple[Path, dict]] = None
    for other in siblings:
        try:
            from .dck_utils import read_deck_text
            theirs = counts(read_deck_text(other, warn=False), lookup)
        except Exception:  # noqa: BLE001 - an unreadable sibling is no evidence
            continue
        if not theirs["cards"]:
            continue
        if here["basics"] - theirs["basics"] < SIBLING_BASICS_MORE:
            continue
        if here["lands"] is not None and theirs["lands"] is not None:
            fewer_nonland = (here["cards"] - here["lands"]
                             < theirs["cards"] - theirs["lands"])
        else:
            # No land count on one side: cards that are not basics.
            fewer_nonland = (here["cards"] - here["basics"]
                             < theirs["cards"] - theirs["basics"])
        if not fewer_nonland:
            continue
        if best is None or theirs["basics"] < best[1]["basics"]:
            best = (other, theirs)
    if best is not None:
        other, theirs = best
        out["sibling"] = {"deck": other.name, "basics": theirs["basics"],
                          "lands": theirs["lands"],
                          "lands_unread": theirs["lands_unread"],
                          "cards": theirs["cards"]}
        both = here["lands"] is not None and theirs["lands"] is not None
        if not both:
            here = dict(here, lands=None)
            theirs = dict(theirs, lands=None)
        line = (f"{_counts_text(here)} here, {_counts_text(theirs)} in "
                f"\"{other.name}\"")
        if not both:
            line += " (land counts not checked: card rows missing)"
        return flag("sibling", line + "; this copy may have been written "
                                      "from a short list")

    alone = ("" if siblings else
             "; no other copy of this deck is beside it to compare")
    if here["lands"] is not None and here["lands"] >= LANDS_HIGH:
        return flag("absolute", (
            f"{'at least ' if here['lands_unread'] else ''}{here['lands']} "
            f"lands ({here['basics']} basics), which is {LANDS_HIGH} or "
            f"more{alone}"))
    if (here["cards"] and here["basic_types"] >= 2
            and here["basics"] * 2 >= here["cards"]):
        return flag("absolute", (
            f"{here['basics']} basics of {here['basic_types']} types in a "
            f"{here['cards']}-card [Main], which is half the list or "
            f"more{alone}"))
    return out
