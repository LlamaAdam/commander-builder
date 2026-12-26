"""Weak-evidence caution for combo / control decks and cards in A/B sims.

WHY this module exists. Every A/B verdict here comes from Forge's AI
piloting both decks. Forge's own AI wiki rates that pilot "Best with Aggro
and midrange decks", "Poor to Ok in control decks" and "Pretty bad for most
combo decks", and adds that "the AI is still the AI, and it's limitations
exist even against itself". So when the deck under test — or the very card
being swapped — is combo or control flavoured, a win-rate delta mostly
measures how badly the AI plays that card, not how good the card is. This
module attaches a plain-language caution (and a machine-readable field) to
such a result so the delta alone is not read as proof.

It is ADVISORY ONLY: it never touches wins, losses, margins or verdicts.

THE RULE (exactly; nothing else fires the label). No new classifier is
introduced — every signal is one the repo already derives:

Deck rule — the caution fires when the OLD or the NEW deck is:

* ``combo``   — its PRIMARY win route is combo:
  ``win_routes.detect_win_routes(deck).primary == "combo"`` (the route the
  deck leans on most; a deck that merely contains an incidental infinite
  next to a combat plan does not fire);
* ``control`` — the deck passes ``archetype``'s own control test on the
  signals from ``archetype.derive_archetype_signals``:
  ``MIN_CONTROL_STACK``+ counterspells plus either ``MIN_CONTROL_WIPES``+
  board wipes or an instant-speed share of ``MIN_CONTROL_INSTANT_SHARE``+;
* ``stax``    — ``archetype.MIN_STAX_CARDS``+ resource-denial cards (a
  lock-piece prison deck is a control strategy, so it is grouped here).

The control / stax test is ``archetype``'s ladder applied WITHOUT its
combo rungs, so a deck can be both combo and control here (the archetype
label itself lets combo outrank control and would hide the second).

Card rule — the caution fires when a card that differs between the two
lists (added or removed) is:

* a piece of a game-ending combo that is complete in the deck it sits in
  (``combo_detection.detect_combos_in_deck`` + ``is_game_ending``), or
* a counterspell or board wipe: ``interaction.oracle_categories`` puts it
  in the ``stack`` or ``board_wipe`` row.

A deck whose oracle text could not be read (cold card cache) is reported
as ``checked: False`` rather than as "not combo/control": the deck rule
and the counterspell/wipe rule need oracle text, and silence there must
not read as a clean bill.

OFFLINE: card data comes from the injected ``lookup`` or, by default, the
local Scryfall disk cache (never the network), the same as ``archetype``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

#: Resolves a card name to its Scryfall-shaped dict (or None).
CardLookup = Callable[[str], Optional[dict]]

#: Deck flavours that fire the deck rule (see module docstring).
WEAK_EVIDENCE_ARCHETYPES = ("combo", "control", "stax")

#: ``interaction.oracle_categories`` rows that make a swapped card
#: "control flavoured".
CONTROL_CARD_CATEGORIES = ("stack", "board_wipe")

FORGE_AI_NOTE = (
    "Forge's own AI guide rates its pilot \"Best with Aggro and midrange "
    "decks\", \"Poor to Ok in control decks\" and \"Pretty bad for most "
    "combo decks\"."
)


def _names(deck_text: str) -> "list[str]":
    """Card names of [Commander] + [Main], one per copy-line, in order."""
    from .win_routes import _split_deck

    commanders, cards = _split_deck(deck_text or "")
    return commanders + cards


def _default_lookup(name: str) -> Optional[dict]:
    from .archetype import _cached_scryfall

    return _cached_scryfall(name)


def _oracle_and_type(data: Optional[dict]) -> "tuple[str, str]":
    if not data:
        return "", ""
    text = data.get("oracle_text") or ""
    type_line = data.get("type_line") or ""
    if not text and data.get("card_faces"):
        faces = data["card_faces"]
        text = "\n".join((f.get("oracle_text") or "") for f in faces)
        type_line = type_line or " // ".join((f.get("type_line") or "") for f in faces)
    return text, type_line


def _game_ending_combo_pieces(deck_text: str, lookup: CardLookup) -> "dict[str, str]":
    """lower-cased card name -> what its (most popular) game-ending combo
    produces, for every combo complete in this deck."""
    from .combo_detection import detect_combos_in_deck, is_game_ending

    out: dict[str, str] = {}
    try:
        combos = detect_combos_in_deck(deck_text or "", lookup=lookup)
    except Exception:  # noqa: BLE001 — a caution must never break a sim report
        return out
    for combo in combos:
        if not is_game_ending(combo):
            continue
        for card in combo.get("cards") or []:
            out.setdefault(str(card).lower(), str(combo.get("produces") or ""))
    return out


def _deck_flavours(deck_text: str, lookup: CardLookup) -> "tuple[list[str], bool]":
    """(flavours among combo / control / stax, oracle text was readable)."""
    from .archetype import _label_from_signals, derive_archetype_signals
    from .win_routes import detect_win_routes

    flavours: list[str] = []
    try:
        routes = detect_win_routes(deck_text or "", lookup=lookup)
        if routes.primary == "combo":
            flavours.append("combo")
    except Exception:  # noqa: BLE001
        pass
    try:
        signals = derive_archetype_signals(deck_text or "", lookup=lookup)
    except Exception:  # noqa: BLE001
        return flavours, False
    # archetype's ladder with its combo rungs switched off.
    label = _label_from_signals({**signals, "game_ending_combos": 0, "tutors": 0})
    if label in ("control", "stax"):
        flavours.append(label)
    return flavours, bool(signals.get("oracle_available"))


def weak_evidence(
    old_deck_text: str,
    new_deck_text: Optional[str] = None,
    *,
    lookup: Optional[CardLookup] = None,
) -> dict:
    """The caution for one A/B (old list vs new list), or for one deck when
    ``new_deck_text`` is None. See the module docstring for the rule.

    Returns a JSON-ready dict::

        {"weak_evidence": True,
         "checked": True,             # oracle text readable for every deck
         "reasons": ["deck_combo", "card_combo_piece"],
         "deck_flavours": {"old": ["combo"], "new": ["combo"]},
         "flagged_cards": [{"card": "...", "change": "added",
                            "why": "combo_piece", "detail": "..."}],
         "rule": "...",               # the rule, in one sentence
         "text": "..."}               # plain-language caution, or None

    Never raises.
    """
    resolve = lookup or _default_lookup
    decks = {"old": old_deck_text or ""}
    if new_deck_text is not None:
        decks["new"] = new_deck_text

    labels: dict[str, list[str]] = {}
    checked = True
    for side, text in decks.items():
        labels[side], readable = _deck_flavours(text, resolve)
        checked = checked and readable

    reasons: list[str] = []
    for label in WEAK_EVIDENCE_ARCHETYPES:
        if any(label in found for found in labels.values()):
            reasons.append(f"deck_{label}")

    flagged: list[dict] = []
    if new_deck_text is not None:
        from .interaction import oracle_categories

        old_names = _names(decks["old"])
        new_names = _names(decks["new"])
        old_set = {n.lower() for n in old_names}
        new_set = {n.lower() for n in new_names}
        changes = (
            [(n, "added", "new") for n in dict.fromkeys(new_names) if n.lower() not in old_set]
            + [(n, "removed", "old") for n in dict.fromkeys(old_names) if n.lower() not in new_set]
        )
        pieces = {side: _game_ending_combo_pieces(text, resolve)
                  for side, text in decks.items()}
        for name, change, side in changes:
            produces = pieces[side].get(name.lower())
            if produces is not None:
                flagged.append({"card": name, "change": change,
                                "why": "combo_piece", "detail": produces})
                continue
            try:
                oracle, type_line = _oracle_and_type(resolve(name))
                rows = oracle_categories(oracle, type_line)
            except Exception:  # noqa: BLE001
                rows = set()
            hit = [c for c in CONTROL_CARD_CATEGORIES if c in rows]
            if hit:
                flagged.append({"card": name, "change": change,
                                "why": "control_card", "detail": ", ".join(hit)})
        if any(f["why"] == "combo_piece" for f in flagged):
            reasons.append("card_combo_piece")
        if any(f["why"] == "control_card" for f in flagged):
            reasons.append("card_control")

    weak = bool(reasons)
    return {
        "weak_evidence": weak,
        "checked": checked,
        "reasons": reasons,
        "deck_flavours": labels,
        "flagged_cards": flagged,
        "rule": RULE_TEXT,
        "text": _caution_text(labels, flagged) if weak else None,
    }


RULE_TEXT = (
    "Fires when the old or new deck's primary win route is combo "
    "(win_routes.detect_win_routes), or the deck passes archetype's own "
    "control or stax test (archetype.derive_archetype_signals, combo rungs "
    "off), or when a card that differs between the lists is a piece of a "
    "game-ending combo complete in its deck (combo_detection) or a "
    "counterspell / board wipe (interaction.oracle_categories rows "
    "'stack' / 'board_wipe'). Advisory only; changes no win/loss maths."
)


def _caution_text(labels: dict, flagged: "list[dict]") -> str:
    parts: list[str] = []
    deck_bits = sorted({lab for found in labels.values() for lab in found})
    if deck_bits:
        described = " / ".join("lock-piece (stax) control" if b == "stax" else b
                               for b in deck_bits)
        parts.append(f"this deck reads as {described}")
    combo_cards = [f["card"] for f in flagged if f["why"] == "combo_piece"]
    control_cards = [f["card"] for f in flagged if f["why"] == "control_card"]
    if combo_cards:
        parts.append("the swap touches combo piece(s): " + ", ".join(combo_cards))
    if control_cards:
        parts.append("the swap touches counterspell / board-wipe card(s): "
                     + ", ".join(control_cards))
    return (
        "CAUTION, weak evidence: " + "; ".join(parts) + ". " + FORGE_AI_NOTE
        + " A simulated win-rate difference here mostly shows how the AI "
        "handles these cards, so do not read it as proof on its own; "
        "weigh it with the deck's plan and real games."
    )


def weak_evidence_for_paths(old_path, new_path=None, *,
                            lookup: Optional[CardLookup] = None) -> Optional[dict]:
    """``weak_evidence`` for deck files. Returns None when a file cannot be
    read (the caller then simply omits the field). Never raises."""
    from .dck_utils import read_deck_text

    try:
        old_text = read_deck_text(Path(old_path))
        new_text = read_deck_text(Path(new_path)) if new_path is not None else None
    except (OSError, ValueError):
        return None
    try:
        return weak_evidence(old_text, new_text, lookup=lookup)
    except Exception:  # noqa: BLE001 — advisory text must never break a sim
        return None


def caution_lines(caution: Optional[dict]) -> "list[str]":
    """Lines a CLI prints for a caution dict: the text when the label
    fires, a one-line "not checked" note when the card cache was cold,
    otherwise nothing."""
    if not caution:
        return []
    if caution.get("weak_evidence") and caution.get("text"):
        return [caution["text"]]
    if not caution.get("checked"):
        return ["(combo/control caution not checked: card text for this "
                "deck is not in the local cache)"]
    return []
