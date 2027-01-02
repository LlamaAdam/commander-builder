"""Where does a deck stall? A per-deck "flow" report from Forge sim logs.

WHY (2026-12-19): the owner's complaint about auto-built decks is that they
"don't flow right", and win rate alone cannot say why. This module reads
game logs and answers the mechanical questions: which land drops were
missed, which turns did nothing, when each mana value first got cast, when
the commander came down, and which cards were held or never used.

Two sources, merged per turn:

* The STOCK Forge sim log already carries ``Turn:``, ``Land: <player>
  played <card>``, ``Add To Stack: <player> cast|activated <card>``,
  ``Mulligan:`` and ``Game Outcome:`` lines. That is enough for land drops,
  spells per turn, dead turns, commander timing and how the game ended, so
  the report works with no patched build at all. Stock output also shows
  a card in play that was never cast (put there by another card): ``Add To
  Stack: <player> triggered <card>`` and ``Combat: <player> assigned <card>
  (id) ... to attack|block``; those feed the report's ``in_play`` block.
  It prints no line for a card merely entering the battlefield.
* The opt-in patched build (see forge-patches/) adds one ``Flow: {json}``
  line per turn with what stock cannot give: hand contents, mana left
  unused, lands held but not played, cards that reached the hand. Sections
  that need it say so instead of guessing when it is absent.

Pure: no network, no subprocess. The CLI at the bottom is the only part
that touches the filesystem.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

FLOW_PREFIX = "Flow: "
MAX_TURN_ROWS = 12

_TURN = re.compile(r"^Turn:\s+Turn\s+(\d+)\s+\((Ai\(\d+\)-.+)\)\s*$")
_LAND = re.compile(r"^Land:\s+(Ai\(\d+\)-.+?) played (.+?)(?: \(\d+\))?\s*$")
_STACK = re.compile(
    r"^Add To Stack:\s+(Ai\(\d+\)-.+?) (cast|activated) (.+?)(?: targeting \[.*)?\s*$")
# Lines that show a card IN PLAY under a player's control without saying how
# it got there (2026-12-26, for sim_card_use: a card put onto the battlefield
# by another card is never "cast"). Both are stock Forge output and both name
# the controlling player: a triggered ability going on the stack, and the
# creatures a player assigns to attack or block.
_TRIGGER = re.compile(
    r"^Add To Stack:\s+(Ai\(\d+\)-.+?) triggered (.+?)(?: targeting \[.*)?\s*$")
# One Combat entry can span several lines; only the first carries "Combat:".
_COMBAT = re.compile(
    r"^(?:Combat:\s+)?(Ai\(\d+\)-.+?) assigned (.+?) to (?:attack|block) ")
_COMBAT_CARD = re.compile(r"(.+?) \(\d+\)(?:, | and |$)")
_MULLIGAN = re.compile(
    r"^Mulligan:\s+(Ai\(\d+\)-.+?) has (?:kept a hand of|mulliganed down to) (\d+) cards")
_OUTCOME = re.compile(r"^Game Outcome:\s+(Ai\(\d+\)-.+?) has (won|lost) because (.+?)\s*$")
_GAME_RESULT = re.compile(r"^Game Result: Game \d+ ended")
# Printed by Forge's sim when a game exceeds its time limit (120 s).
_CUT_OFF = "Stopping slow match as draw"
# The real 2.0.16 wording is "default (ie. inherited from base class)
# implementation of confirmAction is used by <card> for <AI class>", and it
# goes to STDERR. Tolerant on purpose so older wordings still count.
_AI_MARKER = re.compile(
    r"implementation of (\w+) is used by (.+?)(?: for (\S+?))?(?:\. Consider.*)?\s*$")
_AI_HINT = re.compile(r"^AI:RemoveDeck:(\w+)\s*$", re.MULTILINE)


@dataclass
class TurnRec:
    """One turn of the tracked deck. ``flow`` is the parsed Flow payload."""
    game: tuple[int, int]
    turn: int
    own_turn: int = 0
    land: Optional[str] = None
    casts: list[dict] = field(default_factory=list)      # {"name", "mv"}
    abilities: list[str] = field(default_factory=list)
    flow: Optional[dict] = None


@dataclass
class GameRec:
    game: tuple[int, int]
    turns: dict[int, TurnRec] = field(default_factory=dict)
    off_turn_casts: list[tuple[int, str]] = field(default_factory=list)
    # Abilities this player activated on ANOTHER player's turn (2026-12-28).
    # They used to be dropped, so a card only ever used off-turn read as
    # never used and its swap as "not tested".
    off_turn_abilities: list[str] = field(default_factory=list)
    kept: Optional[int] = None
    mulligans: int = 0
    won: Optional[bool] = None
    reason: Optional[str] = None
    complete: bool = False
    # Forge stopped the game at its own time limit (2026-12-20). WHY it is
    # kept apart: Forge then logs EVERY player as "has won because all
    # opponents have lost", so counting those lines credited a win to each
    # deck at the table.
    cut_off: bool = False
    # Cards seen IN PLAY under this player's control on any turn (own or
    # not): name -> times one of its abilities triggered / times it was
    # assigned to attack or block. See ``_TRIGGER`` / ``_COMBAT``.
    triggers: Counter = field(default_factory=Counter)
    combat: Counter = field(default_factory=Counter)

    def ordered(self) -> list[TurnRec]:
        out = [self.turns[k] for k in sorted(self.turns)]
        for i, t in enumerate(out, 1):
            t.own_turn = i
        return out


def parse_flow_line(line: str) -> Optional[dict]:
    """Payload of one ``Flow:`` line, or None when it is not one / is cut."""
    if not line.startswith(FLOW_PREFIX):
        return None
    try:
        data = json.loads(line[len(FLOW_PREFIX):])
    except ValueError:
        return None  # a killed sim can leave a half-written last line
    return data if isinstance(data, dict) and "player" in data else None


def pick_player(texts: Iterable[str], deck: Optional[str] = None) -> Optional[str]:
    """Resolve which ``Ai(N)-<name>`` to report on.

    ``deck`` is a case-insensitive substring of the player name; with no
    hint the single ``[USER]`` deck is used. Returns None when the choice
    is ambiguous or nothing matches, so the caller can say so.
    """
    names: list[str] = []
    for text in texts:
        for line in text.splitlines():
            m = _TURN.match(line)
            name = m.group(2) if m else (parse_flow_line(line) or {}).get("player")
            if name and name not in names:
                names.append(name)
    needle = (deck or "[USER]").lower()
    hits = [n for n in names if needle in n.lower()]
    return hits[0] if len(hits) == 1 else None


def unify_seat(texts: Iterable[str], deck_name: str) -> list[str]:
    """Rewrite ``Ai(N)-<deck_name>`` to ``Ai(0)-<deck_name>`` in every log.

    2026-12-20. WHY: commander-compare alternates seat order between pods,
    so one deck is ``Ai(1)-X`` in some games and ``Ai(2)-X`` in others. The
    report follows one player name; without this a compare run would be
    "two decks" and get no report. Seat 0 never occurs in Forge output, so
    the rewritten name cannot collide with another player.
    """
    pattern = re.compile(r"Ai\(\d+\)-" + re.escape(deck_name))
    return [pattern.sub(f"Ai(0)-{deck_name}", text) for text in texts]


def parse_games(texts: Iterable[str], player: str) -> tuple[list[GameRec], Counter]:
    """Per-game turn records for ``player`` plus AI-marker counts per card."""
    games: list[GameRec] = []
    markers: Counter = Counter()
    for src, text in enumerate(texts):
        index = 1
        game = GameRec(game=(src, index))
        active: Optional[str] = None
        current: Optional[TurnRec] = None
        touched = False
        outcome_winners = 0
        for raw in text.splitlines():
            line = raw.rstrip()
            if _GAME_RESULT.match(line):
                game.complete = True
                # Two or more "has won" outcome lines: Forge ended the game
                # itself (its clock, or an exception inside the game), so
                # it did not play out (log_parser.FORCED_END_MIN_WINNERS).
                if outcome_winners >= 2:
                    game.cut_off = True
                outcome_winners = 0
                games.append(game)
                index += 1
                game, active, current, touched = GameRec(game=(src, index)), None, None, False
                continue
            if line.startswith("Game Outcome: ") and " has won" in line:
                outcome_winners += 1     # counted only; handled below
            if line.startswith(_CUT_OFF):
                game.cut_off = True
                touched = True
                continue
            marker = _AI_MARKER.search(line)
            if marker and "is used by" in line:
                markers[marker.group(2).strip()] += 1
                continue
            flow = parse_flow_line(line)
            if flow is not None:
                if flow["player"] == player:
                    touched = True
                    rec = game.turns.setdefault(
                        int(flow["turn"]), TurnRec(game=game.game, turn=int(flow["turn"])))
                    rec.flow = flow
                continue
            m = _TURN.match(line)
            if m:
                touched = True
                active = m.group(2)
                current = None
                if active == player:
                    n = int(m.group(1))
                    current = game.turns.setdefault(n, TurnRec(game=game.game, turn=n))
                continue
            m = _LAND.match(line)
            if m:
                if m.group(1) == player and current is not None and current.land is None:
                    current.land = m.group(2)
                continue
            m = _TRIGGER.match(line)
            if m:
                if m.group(1) == player:
                    game.triggers[m.group(2)] += 1
                continue
            m = _COMBAT.match(line)
            if m:
                if m.group(1) == player:
                    for name in _COMBAT_CARD.findall(m.group(2)):
                        game.combat[name] += 1
                continue
            m = _STACK.match(line)
            if m:
                if m.group(1) != player:
                    continue
                if current is None:
                    if m.group(2) == "cast":
                        game.off_turn_casts.append((len(game.turns), m.group(3)))
                    else:
                        game.off_turn_abilities.append(m.group(3))
                elif m.group(2) == "cast":
                    current.casts.append({"name": m.group(3), "mv": None})
                else:
                    current.abilities.append(m.group(3))
                continue
            m = _MULLIGAN.match(line)
            if m and m.group(1) == player:
                if "kept" in line:
                    game.kept = int(m.group(2))
                else:
                    game.mulligans += 1
                continue
            m = _OUTCOME.match(line)
            if m and m.group(1) == player:
                game.won = m.group(2) == "won"
                game.reason = m.group(3)
        if touched and game.turns:
            games.append(game)  # trailing partial game (timeout / kill)
    return games, markers


DECISION_PREFIX = "AiDecision: "


def parse_decisions(texts: Iterable[str], player: str) -> dict[str, Counter]:
    """What the AI answered each time it considered casting one of ``player``'s cards.

    2026-12-20. WHY: "held 27 turns while affordable" does not say whether
    the AI refused the card, could not pay, or never got to it. The patched
    build logs the verdict of every considered play (``AiDecision:`` lines,
    one per turn/phase/card/verdict). Only spells on the player's own turn
    are counted, keyed ``<phase>:<verdict>`` for the two main phases and
    ``other:<verdict>`` elsewhere. A card with no line on a turn was not
    reached: a play earlier in the AI's order was approved first.
    """
    out: dict[str, Counter] = defaultdict(Counter)
    for text in texts:
        for line in text.splitlines():
            if not line.startswith(DECISION_PREFIX):
                continue
            try:
                d = json.loads(line[len(DECISION_PREFIX):])
            except ValueError:
                continue
            if (not isinstance(d, dict) or d.get("player") != player
                    or d.get("kind") != "spell" or not d.get("own_turn")):
                continue
            phase = d.get("phase") if d.get("phase") in ("MAIN1", "MAIN2") else "other"
            out[str(d.get("card"))][f"{phase}:{d.get('verdict')}"] += 1
    return dict(out)


def _merge_flow(rec: TurnRec, mv_lookup: Optional[Callable[[str], Optional[float]]]) -> None:
    """Prefer the Flow payload (it has mana values); else price via lookup."""
    if rec.flow is not None:
        f = rec.flow
        # A card played as its other face (the land side of a modal
        # double-faced card, a back-face spell) is logged under that face;
        # the deck list and the hand carry the front name. Newer patched
        # jars send it ("land_front", "front"); see _front_names for casts
        # of older logs.
        rec.land = f.get("land_front") or f.get("land_played") or rec.land
        rec.casts = [{"name": c.get("front") or c["name"], "mv": c.get("mv"), "id": c.get("id")}
                     for c in f.get("casts", [])]
        rec.abilities = [a["name"] for a in f.get("abilities", [])]
    elif mv_lookup is not None:
        for c in rec.casts:
            if c["mv"] is None:
                c["mv"] = mv_lookup(c["name"])


def _front_names(turns: list[TurnRec]) -> None:
    """Rename each cast of ONE game to the name its card had in the hand.

    2027-01-01. WHY: Forge logs a cast under the face that was cast
    ("Tibalt, Cosmic Impostor"), the hand and the deck list under the front
    face ("Valki, God of Lies"), so the deck-list card was reported "never
    cast" while the back face got a row of its own. The card id is the
    same in both places, so the hand name wins. A land play carries no id
    in logs of jars built before "land_front" existed; those stay under
    the played face.
    """
    by_id: dict = {}
    for t in turns:
        f = t.flow
        if f is None:
            continue
        for c in list(f.get("to_hand", [])) + list(f.get("hand_cards", [])):
            if c.get("id") is not None and c.get("name"):
                by_id.setdefault(c["id"], c["name"])
        for c in t.casts:
            if c.get("id") in by_id:
                c["name"] = by_id[c["id"]]


def _avg(values: list) -> Optional[float]:
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _pct(part: int, whole: int) -> Optional[float]:
    return round(100.0 * part / whole, 1) if whole else None


def _card_events(turns: list[TurnRec]) -> dict[str, dict]:
    """Per-card facts for ONE game: seen / cast turn, held-castable, uses."""
    cards: dict[str, dict] = defaultdict(
        lambda: {"seen": None, "cast": None, "held": 0, "held_castable": 0,
                 "activations": 0, "land": False})
    for t in turns:
        f = t.flow
        if f is not None:
            in_hand = {c.get("id") for c in f.get("hand_cards", [])}
            used = {c.get("id") for c in t.casts}
            gained = f.get("to_hand", [])
            if t.own_turn == 1:
                # The first line holds every hand dealt, mulligans included;
                # keep only cards that were actually kept (still held, cast,
                # or the land played).
                gained = [g for g in gained
                          if g.get("id") in in_hand or g.get("id") in used
                          or g.get("name") == t.land]
            drawn = int(f.get("drawn") or 0)
            for i, g in enumerate(gained):
                opening = t.own_turn == 1 and i < len(gained) - drawn
                seen = 0 if opening else t.own_turn
                card = cards[g["name"]]
                card["seen"] = seen if card["seen"] is None else min(card["seen"], seen)
            avail = f.get("mana_available")
            for c in f.get("hand_cards", []):
                card = cards[c["name"]]
                card["land"] = card["land"] or bool(c.get("land"))
                if card["seen"] is None:
                    card["seen"] = t.own_turn
                card["held"] += 1
                if not c.get("land") and avail is not None and c.get("mv", 99) <= avail:
                    card["held_castable"] += 1
        if t.land:
            card = cards[t.land]
            card["land"] = True
            card["cast"] = t.own_turn if card["cast"] is None else card["cast"]
        for c in t.casts:
            card = cards[c["name"]]
            card["cast"] = t.own_turn if card["cast"] is None else card["cast"]
        for name in t.abilities:
            cards[name]["activations"] += 1
    return cards


def _clogged(t: TurnRec) -> Optional[dict]:
    """A turn that ended with spells in hand and nothing cast, and why."""
    f = t.flow
    if f is None or t.casts:
        return None
    spells = [c for c in f.get("hand_cards", []) if not c.get("land")]
    if len(spells) < 3:
        return None
    avail = f.get("mana_available") or 0
    cheapest = min(c.get("mv", 0) for c in spells)
    if cheapest > avail:
        reason = f"cheapest spell in hand costs {cheapest}, only {avail} mana available"
    elif (f.get("mana_unused") or 0) >= 2:
        reason = (f"{f.get('mana_unused')} mana left unused with a castable spell in hand "
                  "(pilot held it, or colours did not line up)")
    else:
        return None
    return {"game": list(t.game), "own_turn": t.own_turn, "hand": f.get("hand"),
            "spells_in_hand": len(spells), "lands": f.get("lands"),
            "mana_available": avail, "mana_unused": f.get("mana_unused"), "reason": reason}


def build_report(
    texts: Iterable[str],
    deck: Optional[str] = None,
    *,
    decklist: Optional[dict] = None,
    mv_lookup: Optional[Callable[[str], Optional[float]]] = None,
    ai_hints: Optional[dict[str, str]] = None,
) -> dict:
    """Aggregate every game in ``texts`` into one report dict for one deck.

    ``decklist`` is ``{"commanders": [...], "main": [...]}`` and unlocks the
    "never cast in any game" list; ``mv_lookup`` prices stock-only casts;
    ``ai_hints`` maps card name -> Forge's own ``AI:RemoveDeck`` flag.
    """
    texts = list(texts)
    player = pick_player(texts, deck)
    if player is None:
        return {"error": f"no single deck matches {deck or '[USER]'!r} in the given logs",
                "games": 0}
    games, markers = parse_games(texts, player)
    has_flow = False
    per_turn: dict[int, list[TurnRec]] = defaultdict(list)
    dead: list[dict] = []
    clogged: list[dict] = []
    first_mv: dict[int, list[int]] = defaultdict(list)
    cmd_names = set((decklist or {}).get("commanders", []))
    cmd_first: list[int] = []
    seen_cast: list[dict] = []
    card_rows: dict[str, dict] = {}
    lands_at: dict[int, list[int]] = defaultdict(list)
    in_play: dict[str, dict] = {}
    for g in games:
        turns = g.ordered()
        mv_seen: dict[int, int] = {}
        cmd_turn: Optional[int] = None
        land_count = 0
        cast_total = len(g.off_turn_casts)
        for t in turns:
            _merge_flow(t, mv_lookup)
        _front_names(turns)
        for t in turns:
            f = t.flow
            has_flow = has_flow or f is not None
            if f is not None:
                cmd_names.update(c["name"] for c in f.get("commanders", []))
                cast_total += len(f.get("off_turn_casts", [])) if not g.off_turn_casts else 0
            per_turn[t.own_turn].append(t)
            land_count += 1 if t.land else 0
            lands_at[t.own_turn].append(f["lands"] if f is not None else land_count)
            cast_total += len(t.casts)
            if not t.land and not t.casts and not t.abilities:
                dead.append({"game": list(g.game), "own_turn": t.own_turn})
            clog = _clogged(t)
            if clog:
                clogged.append(clog)
            for c in t.casts:
                if c["mv"] is not None:
                    mv_seen.setdefault(min(int(c["mv"]), 7), t.own_turn)
                if c["name"] in cmd_names and cmd_turn is None:
                    cmd_turn = t.own_turn
        for mv, turn in mv_seen.items():
            first_mv[mv].append(turn)
        if cmd_turn is not None:
            cmd_first.append(cmd_turn)
        events = _card_events(turns)
        for own, name in g.off_turn_casts:
            ev = events[name]
            ev["cast"] = max(own, 1) if ev["cast"] is None else ev["cast"]
        # The Flow payload lists own-turn abilities only, so these are
        # never counted twice.
        for name in g.off_turn_abilities:
            events[name]["activations"] += 1
        for name in set(g.triggers) | set(g.combat):
            row = in_play.setdefault(name, {"games": 0, "games_not_cast": 0,
                                            "triggers": 0, "combat": 0})
            row["games"] += 1
            # In play in a game where this player neither cast it nor played
            # it as a land: another card put it there.
            row["games_not_cast"] += 0 if events.get(name, {}).get("cast") is not None else 1
            row["triggers"] += g.triggers[name]
            row["combat"] += g.combat[name]
        seen = sum(1 for e in events.values() if e["seen"] is not None)
        seen_cast.append({"game": list(g.game), "turns": len(turns),
                          "cards_seen": seen if has_flow else None,
                          "spells_cast": cast_total, "lands_played": land_count})
        for name, ev in events.items():
            row = card_rows.setdefault(name, {
                "name": name, "land": False, "games_seen": 0, "games_cast": 0,
                "seen_turns": [], "cast_turns": [], "turns_held": 0,
                "turns_held_castable": 0, "activations": 0})
            row["land"] = row["land"] or ev["land"]
            row["games_seen"] += 1 if (ev["seen"] is not None or ev["cast"] is not None
                                       or ev["activations"]) else 0
            row["games_cast"] += 1 if ev["cast"] is not None else 0
            if ev["seen"] is not None:
                row["seen_turns"].append(ev["seen"])
            if ev["cast"] is not None:
                row["cast_turns"].append(ev["cast"])
            row["turns_held"] += ev["held"]
            row["turns_held_castable"] += ev["held_castable"]
            row["activations"] += ev["activations"]

    by_turn = []
    for own in sorted(per_turn)[:MAX_TURN_ROWS]:
        recs = per_turn[own]
        flows = [t.flow for t in recs if t.flow is not None]
        missed = [t for t in recs if not t.land]
        by_turn.append({
            "own_turn": own, "games": len(recs),
            "land_played_pct": _pct(len(recs) - len(missed), len(recs)),
            "missed_land": len(missed),
            "missed_with_land_in_hand": (
                sum(1 for t in missed if t.flow and (t.flow.get("lands_in_hand") or 0) > 0)
                if flows else None),
            "avg_lands": _avg(lands_at[own]),
            "avg_spells_cast": _avg([len(t.casts) for t in recs]),
            "dead_pct": _pct(sum(1 for t in recs if not t.land and not t.casts
                                 and not t.abilities), len(recs)),
            "avg_mana_spent": _avg([f.get("mana_spent") for f in flows]),
            "avg_mana_unused": _avg([f.get("mana_unused") for f in flows]),
            "avg_hand": _avg([f.get("hand") for f in flows]),
        })
    stuck = []
    for turn, cap in ((4, 2), (6, 3), (8, 4)):
        vals = lands_at.get(turn, [])
        if vals:
            stuck.append({"own_turn": turn, "lands_at_most": cap, "games": len(vals),
                          "stuck_games": sum(1 for v in vals if v <= cap),
                          "share_pct": _pct(sum(1 for v in vals if v <= cap), len(vals))})
    cards = []
    for row in card_rows.values():
        row["avg_seen_turn"] = _avg(row.pop("seen_turns"))
        row["avg_cast_turn"] = _avg(row.pop("cast_turns"))
        row["ai_markers"] = markers.get(row["name"], 0)
        row["ai_hint"] = (ai_hints or {}).get(row["name"])
        cards.append(row)
    cards.sort(key=lambda r: (-r["turns_held_castable"], -r["turns_held"], r["name"]))
    main = list((decklist or {}).get("main", []))
    never_cast = sorted(n for n in main if card_rows.get(n, {}).get("games_cast", 0) == 0)
    # Only Flow lines know what was drawn; without them the split is unknowable.
    drawn_never_cast = (sorted(n for n in never_cast
                               if card_rows.get(n, {}).get("games_seen", 0) > 0)
                        if has_flow else None)
    total_turns = sum(len(g.turns) for g in games)
    losses = Counter(g.reason for g in games if g.won is False and g.reason)
    report = {
        "deck": player, "games": len(games),
        "complete_games": sum(1 for g in games if g.complete),
        "has_flow": has_flow, "own_turns": total_turns,
        "results": {"wins": sum(1 for g in games if g.won and not g.cut_off),
                    "losses": sum(1 for g in games if g.won is False and not g.cut_off),
                    "cut_off": sum(1 for g in games if g.cut_off),
                    "loss_reasons": dict(losses),
                    "avg_own_turns": _avg([len(g.turns) for g in games])},
        "mulligans": {"games_with_mulligan": sum(1 for g in games if g.mulligans),
                      "kept_sizes": [g.kept for g in games if g.kept is not None]},
        "by_turn": by_turn, "land_stuck": stuck,
        "dead_turns": {"count": len(dead), "share_pct": _pct(len(dead), total_turns),
                       "turns": dead},
        "clogged_turns": clogged if has_flow else None,
        "first_cast_by_mv": {str(mv): {"games": len(v), "avg_own_turn": _avg(v)}
                             for mv, v in sorted(first_mv.items())},
        "commander": {"names": sorted(cmd_names), "games_cast": len(cmd_first),
                      "avg_first_cast_turn": _avg(cmd_first), "first_cast_turns": cmd_first},
        "per_game": seen_cast, "cards": cards,
        # Cards seen in play under this deck's control (an ability of theirs
        # triggered, or they attacked / blocked), tokens included. Separate
        # from ``cards`` on purpose: those rows are about the hand and
        # casting. ``games_not_cast`` > 0 = put into play by another card.
        "in_play": {k: in_play[k] for k in sorted(in_play)},
        "in_play_never_cast": (sorted(n for n in never_cast if n in in_play)
                               if decklist else None),
        "never_cast": never_cast if decklist else None,
        "drawn_never_cast": drawn_never_cast if decklist else None,
        "ai_markers": dict(markers),
        "ai_decisions": {k: dict(v) for k, v in sorted(parse_decisions(texts, player).items())},
        "ai_flagged": {n: h for n, h in sorted((ai_hints or {}).items())},
    }
    report["summary"] = summarize(report)
    return report


def summarize(r: dict) -> list[str]:
    """Plain-language "where it stalls" lines, each with its numbers."""
    out: list[str] = []
    n = r["games"]
    if n < 5:
        out.append(f"Only {n} game(s) - treat every line below as an anecdote, not a rate.")
    for row in r["by_turn"]:
        if row["own_turn"] <= 5 and row["missed_land"]:
            held = row["missed_with_land_in_hand"]
            extra = (f" ({held} of those with a land in hand)" if held else
                     " (no land in hand)" if held == 0 else "")
            out.append(f"Turn {row['own_turn']}: land drop missed in {row['missed_land']} of "
                       f"{row['games']} game(s){extra}.")
    for s in r["land_stuck"]:
        if s["stuck_games"]:
            out.append(f"Stuck on {s['lands_at_most']} or fewer lands at turn {s['own_turn']} "
                       f"in {s['stuck_games']} of {s['games']} game(s) ({s['share_pct']}%).")
    d = r["dead_turns"]
    if d["count"]:
        out.append(f"Dead turns (no land, no spell, no ability): {d['count']} of "
                   f"{r['own_turns']} turns ({d['share_pct']}%).")
    if r["clogged_turns"]:
        short = sum(1 for c in r["clogged_turns"] if c["reason"].startswith("cheapest"))
        out.append(f"Clogged hand (3+ spells held, none cast): {len(r['clogged_turns'])} "
                   f"turn(s); {short} because nothing in hand was affordable.")
    unused = [(row["own_turn"], row["avg_mana_unused"]) for row in r["by_turn"]
              if row["avg_mana_unused"] is not None and row["avg_mana_unused"] >= 2]
    if unused:
        out.append("Mana left unused, average per turn: "
                   + ", ".join(f"T{t}: {v}" for t, v in unused) + ".")
    c = r["commander"]
    if c["names"]:
        if c["games_cast"]:
            out.append(f"Commander first cast on turn {c['avg_first_cast_turn']} on average "
                       f"({c['games_cast']} of {n} game(s)).")
        else:
            out.append(f"Commander was never cast in {n} game(s).")
    held = [x for x in r["cards"] if x["turns_held_castable"] >= 3 and not x["land"]][:5]
    if held:
        out.append("Held longest while affordable: " + ", ".join(
            f"{x['name']} ({x['turns_held_castable']} turns)" for x in held) + ".")
    if r["drawn_never_cast"]:
        out.append(f"Drawn but never cast or played in any game: {len(r['drawn_never_cast'])} "
                   f"card(s) - {', '.join(r['drawn_never_cast'][:8])}"
                   f"{', ...' if len(r['drawn_never_cast']) > 8 else ''}.")
    elif r["never_cast"] and not r["has_flow"]:
        out.append(f"{len(r['never_cast'])} card(s) in the list were never cast or played "
                   "(without Flow lines it is unknown how many were ever drawn).")
    if r["ai_flagged"]:
        out.append("Forge's own scripts flag these as badly piloted by its AI: " + ", ".join(
            f"{k} ({v})" for k, v in r["ai_flagged"].items()) + ".")
    if not r["has_flow"]:
        out.append("No Flow lines in these logs: hand contents, unused mana and held cards "
                   "need the patched build (COMMANDER_BUILDER_FORGE_FLOW=1).")
    return out


def _fmt(v) -> str:
    return "-" if v is None else str(v)


def render_text(r: dict, max_cards: int = 40) -> str:
    """Human-readable report (also what the CI lane prints)."""
    if r.get("error"):
        return f"flow report: {r['error']}"
    res = r["results"]
    lines = [
        f"Flow report - {r['deck']}",
        f"games: {r['games']} ({r['complete_games']} complete)   wins: {res['wins']}   "
        f"losses: {res['losses']}   avg own turns: {_fmt(res['avg_own_turns'])}   "
        f"source: {'stock log + Flow lines' if r['has_flow'] else 'stock log only'}",
    ]
    if res["loss_reasons"]:
        lines.append("lost because: " + "; ".join(f"{k} x{v}" for k, v in res["loss_reasons"].items()))
    if res.get("cut_off"):
        lines.append(f"stopped by Forge's time limit: {res['cut_off']} game(s) - counted as neither "
                     "win nor loss (Forge logs every player as the winner of such a game)")
    m = r["mulligans"]
    lines.append(f"mulligans: {m['games_with_mulligan']} game(s); kept hand sizes {m['kept_sizes']}")
    lines += ["", "Where it stalls"]
    lines += [f"  - {s}" for s in r["summary"]] or ["  - nothing stood out"]
    lines += ["", "By turn (the deck's own turns)",
              "  turn games land%  missed(held) lands spells dead%  spent unused hand"]
    for row in r["by_turn"]:
        missed = f"{row['missed_land']}({_fmt(row['missed_with_land_in_hand'])})"
        lines.append(
            f"  {row['own_turn']:>4} {row['games']:>5} {_fmt(row['land_played_pct']):>5} "
            f"{missed:>12} {_fmt(row['avg_lands']):>5} {_fmt(row['avg_spells_cast']):>6} "
            f"{_fmt(row['dead_pct']):>5} {_fmt(row['avg_mana_spent']):>6} "
            f"{_fmt(row['avg_mana_unused']):>6} {_fmt(row['avg_hand']):>4}")
    if r["first_cast_by_mv"]:
        lines += ["", "First turn each mana value was cast (average over games that cast one)"]
        lines.append("  " + "   ".join(
            f"MV{mv if mv != '7' else '7+'}: T{v['avg_own_turn']} ({v['games']}g)"
            for mv, v in r["first_cast_by_mv"].items()))
    lines += ["", "Per game"]
    for g in r["per_game"]:
        lines.append(f"  game {g['game'][1]}: {g['turns']} turns, {g['spells_cast']} spells cast, "
                     f"{g['lands_played']} lands played, cards seen {_fmt(g['cards_seen'])}")
    if r["clogged_turns"]:
        lines += ["", "Clogged turns"]
        lines += [f"  game {c['game'][1]} turn {c['own_turn']}: hand {c['hand']} "
                  f"({c['spells_in_hand']} spells), {c['lands']} lands - {c['reason']}"
                  for c in r["clogged_turns"]]
    lines += ["", "Cards (sorted by turns held while affordable; AI = struggle markers / script flag)",
              "  seen cast  T.seen T.cast held afford uses AI  card"]
    for c in r["cards"][:max_cards]:
        ai = f"{c['ai_markers'] or ''}{'!' + c['ai_hint'] if c['ai_hint'] else ''}" or "-"
        lines.append(
            f"  {c['games_seen']:>4} {c['games_cast']:>4}  {_fmt(c['avg_seen_turn']):>6} "
            f"{_fmt(c['avg_cast_turn']):>6} {c['turns_held']:>4} {c['turns_held_castable']:>6} "
            f"{c['activations']:>4} {ai:<3} {c['name']}{' (land)' if c['land'] else ''}")
    if len(r["cards"]) > max_cards:
        lines.append(f"  ... {len(r['cards']) - max_cards} more (use --json for all)")
    decisions = r.get("ai_decisions") or {}
    held = [c for c in r["cards"] if c["turns_held_castable"] > 0 and c["name"] in decisions]
    if held:
        lines += ["", "What the AI answered when it considered the held cards "
                      "(own turns; <phase>:<verdict> x times; no line = not reached that turn)"]
        for c in held[:max_cards]:
            verdicts = ", ".join(f"{k} x{v}" for k, v in
                                 sorted(decisions[c["name"]].items(), key=lambda kv: (-kv[1], kv[0])))
            lines.append(f"  {c['name']}: {verdicts}")
    if r["never_cast"] is not None:
        if r["drawn_never_cast"] is not None:
            lines += ["", f"Drawn at least once but never cast or played ({len(r['drawn_never_cast'])}):",
                      "  " + (", ".join(r["drawn_never_cast"]) or "none")]
        lines += ["", f"In the list but never cast or played in any game ({len(r['never_cast'])}, "
                      "includes cards never drawn):",
                  "  " + (", ".join(r["never_cast"]) or "none")]
    if r.get("in_play_never_cast"):
        lines += ["", "Never cast, but seen in play (an ability triggered, or it attacked or "
                      f"blocked; put there by another card) ({len(r['in_play_never_cast'])}):",
                  "  " + ", ".join(r["in_play_never_cast"])]
    if r["ai_markers"]:
        lines += ["", "AI struggle markers in these logs (all decks):"]
        lines += [f"  {v:>3}  {k}" for k, v in sorted(r["ai_markers"].items(), key=lambda kv: -kv[1])]
    if r["ai_flagged"]:
        lines += ["", "Forge's own scripts say the AI cannot pilot this "
                      "(All = cannot play it, Random = plays it poorly):"]
        lines += [f"  {k}: AI:RemoveDeck:{v}" for k, v in r["ai_flagged"].items()]
    return "\n".join(lines)


def read_ai_hints(names: Iterable[str], forge_res: Path) -> dict[str, str]:
    """``AI:RemoveDeck:All`` / ``:Random`` flags from Forge's card scripts.

    ``All`` is upstream saying the AI cannot play the card at all;
    ``Random`` keeps it out of AI-generated decks because the AI uses it
    poorly. Other values (``NonCommander``) are deck-building hints, not
    piloting statements, and are ignored.

    ``forge_res`` is a Forge ``res`` directory; scripts live either loose
    under ``cardsfolder/<letter>/<slug>.txt`` (source tree, patched build)
    or inside ``cardsfolder/cardsfolder.zip`` (release bundle). A card with
    several flags reports ``All`` first — it is the stronger statement.
    """
    def slug(name: str) -> str:
        s = re.sub(r"[^a-z0-9]+", "_", name.lower().replace("'", "")).strip("_")
        return f"{s[0]}/{s}.txt" if s else ""

    folder = Path(forge_res) / "cardsfolder"
    archive = folder / "cardsfolder.zip"
    zf = zipfile.ZipFile(archive) if archive.is_file() else None
    out: dict[str, str] = {}
    try:
        for name in names:
            rel = slug(name.split(" // ")[0])
            if not rel:
                continue
            try:
                text = (zf.read(rel).decode("utf-8", "replace") if zf is not None
                        else (folder / rel).read_text(encoding="utf-8", errors="replace"))
            except (KeyError, OSError):
                continue
            flags = [f for f in _AI_HINT.findall(text) if f in ("All", "Random")]
            if flags:
                out[name] = "All" if "All" in flags else flags[0]
    finally:
        if zf is not None:
            zf.close()
    return out


def read_decklist(path: Path) -> dict:
    """``{"commanders": [...], "main": [...]}`` from a Forge ``.dck``."""
    from .dck_utils import main_card_names, read_deck_text, section_card_names
    text = read_deck_text(path, warn=False)
    return {"commanders": section_card_names(text, "Commander"),
            "main": main_card_names(text)}


def _cached_mana_value(name: str) -> Optional[float]:
    """Mana value from the local oracle snapshots only (never the network)."""
    from .scryfall_client import lookup_card
    card = lookup_card(name, cache_only=True)
    cmc = card.get("cmc") if card else None
    return float(cmc) if isinstance(cmc, (int, float)) else None


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="commander-flow",
        description="Where a deck stalls, from Forge sim logs (stock, or with Flow lines "
                    "from the patched build).")
    ap.add_argument("logs", nargs="+", type=Path,
                    help="game log files (Forge sim stdout; replay logs work too)")
    ap.add_argument("--deck", help="substring of the deck's name in the log "
                                   "(default: the single [USER] deck)")
    ap.add_argument("--deck-file", type=Path,
                    help=".dck of the deck: enables the never-cast list and AI flags")
    ap.add_argument("--forge-res", type=Path,
                    help="Forge res/ directory, to read AI:RemoveDeck flags for --deck-file")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    ap.add_argument("--max-cards", type=int, default=40)
    args = ap.parse_args(argv)
    texts = []
    for path in args.logs:
        try:
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            print(f"commander-flow: cannot read {path}: {exc}", file=sys.stderr)
            return 2
    decklist = read_decklist(args.deck_file) if args.deck_file else None
    hints = None
    if decklist and args.forge_res:
        hints = read_ai_hints(decklist["commanders"] + decklist["main"], args.forge_res)
    report = build_report(texts, args.deck, decklist=decklist,
                          mv_lookup=_cached_mana_value, ai_hints=hints)
    if report.get("error"):
        print(f"commander-flow: {report['error']}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2) if args.json else render_text(report, args.max_cards))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
