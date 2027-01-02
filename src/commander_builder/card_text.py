"""One way to read a card's rules text.

WHY THIS MODULE (2026-12-31). Two reading mistakes were made in many
places at once:

* A double-faced, split, adventure, flip or room card comes from Scryfall
  with NO top-level ``oracle_text``: the text lives in ``card_faces``. A
  reader that asked for ``card.get("oracle_text")`` saw a card with no
  text, so Bonecrusher Giant was a vanilla creature and Fire // Ice did
  nothing.
* Reminder text (the words in parentheses) explains a keyword; it is not
  an effect of the card. Read as rules text, ward's reminder ("counter it
  unless that player pays") made a creature a counterspell, connive's
  ("Draw a card, then discard a card") made a looter card draw, and split
  second's made a removal spell a stax piece.

Every classifier and reader goes through the helpers below, so the two
mistakes are fixed once.

Core-layer module: no imports from this package, no web imports.
"""
from __future__ import annotations

import re
from typing import Optional

#: Faces are joined by this line, the shape the capture lane writes and
#: the one ``staples._role_text`` splits on to drop a land back face.
FACE_SEPARATOR = "\n//\n"

#: Parenthesised text. Oracle text does not nest parentheses.
_REMINDER = re.compile(r"[ \t]*\([^()]*\)")


def strip_reminder(text: Optional[str]) -> str:
    """``text`` without reminder text (anything in parentheses)."""
    if not text:
        return ""
    if "(" not in text:
        return text
    return _REMINDER.sub("", text)


def card_faces(card: dict) -> list[dict]:
    faces = card.get("card_faces")
    return [f for f in faces if isinstance(f, dict)] if isinstance(faces, list) else []


def face_readings(card: dict) -> Optional[list[tuple[str, str]]]:
    """``[(oracle_text, type_line), ...]`` for the card, or None when its
    text cannot be read at all.

    A top-level ``oracle_text`` is one reading (an empty string is a
    real answer: a vanilla creature). Without it, each face that carries
    an ``oracle_text`` is a reading with its own type line. Neither:
    None, which callers must report as "not checked".
    """
    top = card.get("oracle_text")
    faces = [(str(f["oracle_text"]), str(f.get("type_line") or ""))
             for f in card_faces(card) if f.get("oracle_text") is not None]
    # An empty top-level string beside faces that do carry text is a
    # card stored without its merged text, not a vanilla card.
    if top is not None and (str(top).strip() or not any(t.strip() for t, _ in faces)):
        return [(str(top), str(card.get("type_line") or ""))]
    return faces or None


def merged_card(card: Optional[dict]) -> Optional[dict]:
    """``card`` with ``oracle_text`` / ``type_line`` filled from its faces
    when the top level has none (faces joined the way the capture lane
    writes them), for readers that only know the top-level fields. The
    record passed in is never changed."""
    if not card or str(card.get("oracle_text") or "").strip():
        return card
    readings = face_readings(card)
    if readings is None:
        return card
    out = dict(card)
    out["oracle_text"] = FACE_SEPARATOR.join(text for text, _ in readings)
    if not out.get("type_line"):
        out["type_line"] = " // ".join(t for _, t in readings if t)
    return out


def card_type_line(card: Optional[dict]) -> str:
    """The card's type line, built from its faces when the top level has
    none."""
    if not card:
        return ""
    top = card.get("type_line")
    if top:
        return str(top)
    return " // ".join(str(f.get("type_line") or "") for f in card_faces(card)
                       if f.get("type_line"))


def rules_text(card: Optional[dict], *, keep_reminder: bool = False) -> str:
    """The text of every face of ``card`` ('' when it has none), faces
    joined by ``FACE_SEPARATOR``, reminder text removed unless
    ``keep_reminder``. Case is kept."""
    if not card:
        return ""
    readings = face_readings(card)
    if not readings:
        return ""
    text = FACE_SEPARATOR.join(text for text, _ in readings)
    return text if keep_reminder else strip_reminder(text)


def text_and_types(card: Optional[dict]) -> tuple[str, str]:
    """``(oracle text of all faces with reminder text kept, type line)``:
    the two strings the ``staples`` and ``interaction`` classifiers take
    (they remove reminder text themselves)."""
    return rules_text(card, keep_reminder=True), card_type_line(card)
