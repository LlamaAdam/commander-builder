"""The per-swap checklist the advisor may attach to its reply.

2026-12-19 (handoff tasks 1-2). The owner's rules say every add and
every cut gets every column of the swap ledger filled. The judgement
columns — the four quadrants for the card coming in and the card going
out, role-for-role, dead-in-hand, the oracle read against the commander,
known gaps, and a confidence label — cannot be computed; the advisor is
the only thing in the pipeline that can write them. This module is the
contract for that: the prompt text that asks for it, a parser that
never fails the audit, and the mapping onto ledger columns.

WHY OPTIONAL AND TOLERANT. The advisor's existing reply contract
(``rationale`` / ``added`` / ``removed``) is what every caller reads and
what the heuristic fallback protects. A checklist is extra evidence, so
a reply without one — or with a mangled one — must still be a
successful audit: the parser drops what it cannot read and returns
what it can, down to an empty list. It never raises.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

QUADRANTS = ("developing", "ahead", "parity", "behind")
RATINGS = ("Good", "OK", "Weak")
CONFIDENCE = ("High", "Medium-high", "Medium", "Low")

_RATING_BY_KEY = {r.lower(): r for r in RATINGS}
_CONFIDENCE_BY_KEY = {
    "".join(ch for ch in c.lower() if ch.isalpha()): c for c in CONFIDENCE
}
_TEXT_FIELDS = ("role_for_role", "dead_in_hand", "oracle_vs_commander", "known_gaps")

#: Appended to the advisor system prompt after the user-rules block.
CHECKLIST_PROMPT = """\
Optional, and wanted whenever you can fill it honestly: add a `swaps`
list to the JSON, one entry per swap you would pair up, so the owner's
ledger can show WHY next to what the simulation says:

  "swaps": [{
    "card_in": "Card A", "card_out": "Card X",
    "role": "short role label, e.g. Token maker (early)",
    "checklist": {
      "in":  {"developing": "Good|OK|Weak", "ahead": "Good|OK|Weak", "parity": "Good|OK|Weak", "behind": "Good|OK|Weak"},
      "out": {"developing": "Good|OK|Weak", "ahead": "Good|OK|Weak", "parity": "Good|OK|Weak", "behind": "Good|OK|Weak"},
      "role_for_role": "what job for what job",
      "dead_in_hand": "floor of the new card vs the old",
      "oracle_vs_commander": "what the oracle text does with this commander",
      "known_gaps": "which gap this opens or closes, or None",
      "confidence": "High|Medium-high|Medium|Low"
    }
  }]

`added` and `removed` stay required and stay the source of truth; a
card named in `swaps` must also be in them. Leave a field out rather
than guess. Omit `swaps` entirely if you cannot rate the cards.
"""


@dataclass(frozen=True)
class SwapChecklist:
    card_in: str
    card_out: str
    role: str = ""
    quadrants_in: dict[str, str] = field(default_factory=dict)
    quadrants_out: dict[str, str] = field(default_factory=dict)
    role_for_role: str = ""
    dead_in_hand: str = ""
    oracle_vs_commander: str = ""
    known_gaps: str = ""
    confidence: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def ledger_columns(self) -> dict[str, str]:
        """This checklist as swap-ledger cells (only the non-empty ones)."""
        cols = {
            "role": self.role,
            "confidence": self.confidence,
            "role_for_role": self.role_for_role,
            "dead_in_hand": self.dead_in_hand,
            "oracle_vs_commander": self.oracle_vs_commander,
            "known_gaps": self.known_gaps,
        }
        for q in QUADRANTS:
            cols[f"in_{q}"] = self.quadrants_in.get(q, "")
            cols[f"out_{q}"] = self.quadrants_out.get(q, "")
        return {k: v for k, v in cols.items() if v}


def _text(value: Any) -> str:
    """A one-line string, or '' for anything that is not plain text."""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    return " ".join(str(value).split())


def _prose(value: Any) -> str:
    """``_text`` folded to plain ASCII: for the free-text cells a model
    writes (never for card names, which are matched as written)."""
    from ._llm_json import ascii_fold
    return ascii_fold(_text(value))


def _rating(value: Any) -> str:
    return _RATING_BY_KEY.get(_text(value).lower(), "")


def _confidence(value: Any) -> str:
    key = "".join(ch for ch in _text(value).lower() if ch.isalpha())
    return _CONFIDENCE_BY_KEY.get(key, "")


def _quadrants(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    lowered = {str(k).lower(): v for k, v in value.items()}
    out = {}
    for q in QUADRANTS:
        rating = _rating(lowered.get(q))
        if rating:
            out[q] = rating
    return out


def from_dict(entry: Any) -> Optional[SwapChecklist]:
    """One ``swaps`` entry -> ``SwapChecklist``, or None when it names no
    pair. Unknown ratings / labels become blanks, never errors. Also
    accepts the ``to_dict`` shape, so a checklist stored in a manifest
    or an advice report round-trips."""
    if not isinstance(entry, dict):
        return None
    card_in, card_out = _text(entry.get("card_in")), _text(entry.get("card_out"))
    if not card_in or not card_out:
        return None
    body = entry.get("checklist")
    body = body if isinstance(body, dict) else entry
    return SwapChecklist(
        card_in=card_in,
        card_out=card_out,
        role=_prose(entry.get("role")),
        quadrants_in=_quadrants(body.get("in", body.get("quadrants_in"))),
        quadrants_out=_quadrants(body.get("out", body.get("quadrants_out"))),
        confidence=_confidence(body.get("confidence")),
        **{f: _prose(body.get(f)) for f in _TEXT_FIELDS},
    )


def parse_checklists(reply: Any) -> list[SwapChecklist]:
    """Every readable checklist in an advisor reply (the parsed JSON
    object). Absent or malformed -> ``[]``. Never raises."""
    try:
        swaps = reply.get("swaps") if isinstance(reply, dict) else None
        if not isinstance(swaps, list):
            return []
        return [c for c in (from_dict(e) for e in swaps) if c is not None]
    except Exception:  # noqa: BLE001 - extra evidence must never fail an audit
        return []
