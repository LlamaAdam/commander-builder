"""Was the added card actually played? "Not tested" marking for A/B swaps.

WHY this module exists (owner decision, 2026-12-26: "Never-cast cards: a
swap whose new card was drawn but never cast gets marked 'not tested'").
Every A/B verdict here comes from Forge's AI piloting both lists. Forge's
developers say most of that AI is generic heuristics, with hand-written
logic only for some cards, so it plays some cards badly or never casts
them. A swap can therefore look worse, or no different, purely because the
AI never cast the new card. ``flow_report`` already works out from real
game logs which cards a deck drew and which it cast; until now that only
appeared in the flow report. This module ties it to the swap verdict.

It does NOT parse logs itself: every number comes from
``flow_report.build_report`` run on the game logs the A/B harness already
has in memory (``forge_batch.run_ab_simulation`` and
``compare_versions._run_one_pod`` tally the NEW list's seat per game).

THE RULE (exactly).

For each ADDED card (a name in the new list's main deck that is not in the
old list's main deck or command zone), over the games that produced a game
log ("logged games"; a game killed by the wall timeout prints no log):

* ``cast``             cast in at least one game (for a land: played —
                       ``flow_report`` records a land drop as the card
                       being used). A real test.
* ``used_not_cast``    never cast, but the log shows it being used: one
                       of its abilities was activated (cycling, channel,
                       anything from hand), or it was IN PLAY without
                       being cast (reanimated, put onto the battlefield by
                       another card) and one of its abilities triggered or
                       it was assigned to attack or block. Counted as
                       used: a real test.
* ``land``             a land that was never played. Lands are exempt: a
                       land is played, not cast, and is never flagged.
* ``drawn_never_cast`` drawn (reached the hand) in at least one game,
                       cast in none. NOT a real test.
* ``not_drawn``        not drawn in any logged game. NOT a real test.
* ``never_cast``       cast in none, and the logs cannot say whether it
                       was drawn: only the opt-in patched Forge build
                       (``Flow:`` lines) logs draws. It was either never
                       drawn or drawn and never cast; both are NOT a real
                       test.

The swap's evidence is ``not_tested`` when ANY added non-land card is in
one of the three "not a real test" states. The card is named.

HOW IT MEETS THE VERDICT. Win/loss counts, win rates, margins and the
significance maths are untouched. Only the label changes:

* a verdict of ``reverted`` or ``neutral`` on not-tested evidence is
  REPORTED as ``not_tested`` — the sims did not show the card is worse or
  no better, they never played it;
* ``kept`` stays ``kept`` (the list won anyway), with the note attached;
* ``inconclusive`` / ``pending`` are unchanged (they already count for
  nothing), with the note attached.

The knowledge log's ``verdict`` column accepts only kept / reverted /
neutral / inconclusive / pending, and old code on the owner's PC must keep
loading his log, so the column stores ``inconclusive`` for such a row (its
existing meaning: measured, not decided — every reader that tallies
kept / reverted / neutral already skips it, so nothing counts against the
card). The sim_report JSON keeps both the original verdict
(``verdict_before``) and the reported one (``verdict_reported``).

WHAT THE LOGS CANNOT TELL (said in the note text rather than guessed).
Forge prints no line for a card entering the battlefield. A card put into
play without being cast is therefore only visible through what it does
afterwards: ``Add To Stack: <player> triggered <card>`` and ``Combat:
<player> assigned <card> ... to attack|block`` (both in stock output, both
read by ``flow_report``; real examples in tests/fixtures: Regal Force
fetched by Natural Order, Goblin Dark-Dwellers and Pashalik Mons put in by
another Goblin). A card put into play that never triggers, never fights and
is never activated (a static enchantment, say) still reads as not cast. A
card whose type is not in the local card cache and that never showed up in
a log cannot be recognised as a land.

SEARCH PULLS (``commander-improve --strategy bandit`` and
``--search-budget``). Each pull is one A/B of a single swap, and its reward
feeds an arm's mean. A pull whose added card was never played, and whose
own verdict is not 'kept', says nothing about that card: scoring it would
push the arm's mean down (or, by luck, up) on games the card took no part
in, and the search would then drop a swap it never tried. Such a pull is
therefore treated as MISSING: no reward update (``pull_is_missing``). A
'kept' pull still counts, for the same reason a 'kept' verdict stays: the
list won anyway. What "missing" does in each search:

* ``--strategy bandit`` (``bandit.run_bandit``): the pull is a transient
  skip, reason ``added_card_not_tested``. The arm's count and mean do not
  move and the arm stays in play; the bandit's fairness rule keeps an arm
  that skips every time to about one pull in ``len(arms)``.
* ``--search-budget`` (``improve_search.run_swap_search``): as with every
  other no-signal pull there, the arm is marked dead for the rest of the
  round (``death_reason`` ``added_card_not_tested``) and cannot be applied.

Either way the pull still spends its budget unit and its Forge games.
``COMMANDER_BUILDER_NOT_TESTED_PULLS=score`` restores the behaviour before
2026-12-26 (every completed pull is scored on its margin).

ADDITIVE: the block is a new ``added_card_use`` key in sim_report /
compare-report JSON. Rows written before this module have no such key and
read as "not tracked" (``tracked_text(None)``).

Composes with ``sim_outcomes`` (which games count) and ``sim_evidence``
(combo / control caution) without touching either: those decide the
numbers and an advisory text; this only relabels the verdict afterwards.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Iterable, Optional

#: Resolves a card name to its Scryfall-shaped dict (or None).
CardLookup = Callable[[str], Optional[dict]]

#: The key of this module's block in a stored sim_report / compare report.
REPORT_KEY = "added_card_use"

STATE_CAST = "cast"
STATE_USED_NOT_CAST = "used_not_cast"
STATE_LAND = "land"
STATE_DRAWN_NEVER_CAST = "drawn_never_cast"
STATE_NOT_DRAWN = "not_drawn"
STATE_NEVER_CAST = "never_cast"

#: States that mean "the sims never really played this card".
NOT_TESTED_STATES = (STATE_DRAWN_NEVER_CAST, STATE_NOT_DRAWN, STATE_NEVER_CAST)

#: The label a verdict is reported under when the evidence is not tested.
VERDICT_NOT_TESTED = "not_tested"
#: Verdicts that are relabelled (a 'kept' verdict stays).
RELABELLED_VERDICTS = ("reverted", "neutral")
#: What the knowledge log's verdict column stores for a relabelled verdict.
STORED_VERDICT = "inconclusive"

NOT_TRACKED_TEXT = "added-card use: not tracked for this run"

RULE_TEXT = (
    "For each card added by the swap, counted over the games that produced "
    "a game log: 'not tested' when a non-land added card was cast in no "
    "game, none of its abilities was ever activated or triggered and it "
    "never attacked or blocked (drawn and never cast, never drawn, or "
    "never cast with draws not logged). Lands are "
    "exempt. A 'reverted' or 'neutral' verdict on such evidence is "
    "reported as 'not_tested' (stored as 'inconclusive'); 'kept' stays. "
    "Win/loss maths unchanged."
)

LIMITS_TEXT = (
    "The log shows casts, land drops, activated and triggered abilities "
    "and attackers / blockers only: a card put into play by another card "
    "that then did none of those would read the same way."
)


# --------------------------------------------------------------------------- #
# Tally: per-card use of ONE deck over the games the harness ran
# --------------------------------------------------------------------------- #

#: Per-card counters of a tally. ``triggers`` / ``combat`` were added after
#: the first tallies were written; a row without them reads as 0.
_COUNT_FIELDS = ("seen", "cast", "drawn", "activations", "triggers", "combat")


def tally_log(text: str, seat: int) -> Optional[dict]:
    """Per-card use of the deck in seat ``seat`` (1-based, Forge's
    ``Ai(N)-``) in one chunk of Forge sim output.

    Returns None when the text holds no game log for that seat (a game
    killed by the wall timeout prints none). Otherwise a JSON-ready tally::

        {"games_logged": 1, "games_with_draws": 0,
         "cards": {"farseek": {"name": "Farseek", "seen": 1, "cast": 1,
                               "drawn": 0, "activations": 0, "land": False,
                               "triggers": 0, "combat": 0}}}

    ``triggers`` / ``combat`` count the times the card was seen IN PLAY
    under this seat's control (an ability of it triggered; it was assigned
    to attack or block): ``flow_report``'s ``in_play`` block.

    ``drawn`` counts only games whose log carries ``Flow:`` lines (the
    patched build); stock logs cannot say what was drawn. Never raises.
    """
    from . import flow_report

    try:
        report = flow_report.build_report([text or ""], deck=f"Ai({int(seat)})-")
    except Exception:  # noqa: BLE001 — a tally must never break a sim
        return None
    games = int(report.get("games") or 0)
    if report.get("error") or games < 1:
        return None
    has_flow = bool(report.get("has_flow"))
    cards: dict[str, dict] = {}
    for row in report.get("cards") or []:
        name = str(row.get("name") or "")
        if not name:
            continue
        seen = int(row.get("games_seen") or 0)
        cards[name.lower()] = {
            "name": name,
            "seen": seen,
            "cast": int(row.get("games_cast") or 0),
            "drawn": seen if has_flow else 0,
            "activations": int(row.get("activations") or 0),
            "land": bool(row.get("land")),
            "triggers": 0,
            "combat": 0,
        }
    for name, seen_in_play in (report.get("in_play") or {}).items():
        row = cards.setdefault(str(name).lower(), {
            "name": str(name), "seen": 0, "cast": 0, "drawn": 0,
            "activations": 0, "land": False, "triggers": 0, "combat": 0})
        row["triggers"] = int(seen_in_play.get("triggers") or 0)
        row["combat"] = int(seen_in_play.get("combat") or 0)
    return {"games_logged": games,
            "games_with_draws": games if has_flow else 0,
            "cards": cards}


def merge_tallies(first: Optional[dict], second: Optional[dict]) -> Optional[dict]:
    """Sum two tallies (either may be None). Returns a new dict."""
    if not first and not second:
        return None
    out: dict = {"games_logged": 0, "games_with_draws": 0, "cards": {}}
    for tally in (first, second):
        if not tally:
            continue
        out["games_logged"] += int(tally.get("games_logged") or 0)
        out["games_with_draws"] += int(tally.get("games_with_draws") or 0)
        for key, row in (tally.get("cards") or {}).items():
            have = out["cards"].get(key)
            if have is None:
                out["cards"][key] = dict(row)
                continue
            for field in _COUNT_FIELDS:
                have[field] = int(have.get(field) or 0) + int(row.get(field) or 0)
            have["land"] = bool(have.get("land")) or bool(row.get("land"))
    return out


# --------------------------------------------------------------------------- #
# The block: added cards of one swap against a tally
# --------------------------------------------------------------------------- #

def added_cards(old_decklist: dict, new_decklist: dict) -> "list[str]":
    """Names in the new list's main deck that the old list does not hold
    (main deck or command zone), each once, in deck order. ``*_decklist``
    is ``flow_report.read_decklist``'s shape. A changed COUNT of a card
    both lists hold (8 Plains -> 9) adds no new card. Neither does a
    double-faced card one list names ``Front // Back`` and the other by
    its front face (2026-12-28: deck files now carry the front face, the
    name Forge accepts; older files and snapshots carry both)."""
    def key(name) -> str:
        return str(name).split(" // ", 1)[0].strip().lower()

    old = {key(n) for n in (old_decklist.get("main") or [])}
    old |= {key(n) for n in (old_decklist.get("commanders") or [])}
    out: list[str] = []
    for name in new_decklist.get("main") or []:
        if key(name) not in old and name not in out:
            out.append(str(name))
    return out


def _default_lookup(name: str) -> Optional[dict]:
    from .archetype import _cached_scryfall

    return _cached_scryfall(name)


def _type_line(data: Optional[dict]) -> str:
    """Type line of the card's FRONT face ('' when unknown)."""
    if not data:
        return ""
    line = str(data.get("type_line") or "")
    if not line and data.get("card_faces"):
        line = str((data["card_faces"][0] or {}).get("type_line") or "")
    return line.split("//")[0]


def _all_faces_name(name: str, data: Optional[dict]) -> str:
    """``Front // Back`` for a deck-list name that is the front face of a
    two-part card (deck files carry the front face, the name Forge
    accepts; Forge logs a card played as its other face under that
    face's name). ``name`` itself when the card data does not say so."""
    full = (data or {}).get("name")
    if (isinstance(full, str) and " // " not in name
            and full.lower().startswith(name.strip().lower() + " // ")):
        return full
    return name


def _tally_row(tally: dict, name: str) -> Optional[dict]:
    """The tally row for a deck-list name. Forge logs a two-faced card
    under one face's name, so every face of ``A // B`` is looked up and
    summed."""
    cards = tally.get("cards") or {}
    keys = [name.lower()] + [p.strip().lower() for p in name.split("//") if p.strip()]
    found = [cards[k] for k in dict.fromkeys(keys) if k in cards]
    if not found:
        return None
    row = dict(found[0])
    for extra in found[1:]:
        for field in _COUNT_FIELDS:
            row[field] = int(row.get(field) or 0) + int(extra.get(field) or 0)
        row["land"] = bool(row.get("land")) or bool(extra.get("land"))
    return row


def added_card_use(tally: Optional[dict], added: Iterable[str], *,
                   lookup: Optional[CardLookup] = None) -> Optional[dict]:
    """The ``added_card_use`` block for one swap, or None when there is
    nothing to say (no tally: the run kept no game log; or no added card).

    JSON-ready::

        {"tracked": True,
         "games_logged": 40,          # games with a game log
         "draws_tracked": False,      # True only when every logged game
                                      # carried Flow lines
         "cards": [{"card": "Cultivate", "state": "drawn_never_cast",
                    "games_drawn": 1,  # None when draws are not tracked
                    "games_cast": 0, "activations": 0,
                    "triggers": 0, "combat": 0,   # seen in play, not cast
                    "land": False,
                    "land_checked": True, "tested": False,
                    "text": "..."}],
         "not_tested": True,
         "not_tested_cards": ["Cultivate"],
         "rule": "...", "text": "..."}   # text None when all were tested

    Never raises.
    """
    names = [str(n) for n in added if str(n).strip()]
    if not tally or not names:
        return None
    resolve = lookup or _default_lookup
    games = int(tally.get("games_logged") or 0)
    if games < 1:
        return None
    draws_tracked = int(tally.get("games_with_draws") or 0) == games
    rows: list[dict] = []
    for name in names:
        try:
            data = resolve(name)
        except Exception:  # noqa: BLE001 — a lookup must never break a sim
            data = None
        row = _tally_row(tally, _all_faces_name(name, data))
        cast = min(games, int(row["cast"])) if row else 0
        activations = int(row["activations"]) if row else 0
        triggers = int(row.get("triggers") or 0) if row else 0
        combat = int(row.get("combat") or 0) if row else 0
        drawn = (min(games, int(row["drawn"])) if row else 0) if draws_tracked else None
        type_line = _type_line(data)
        land = bool(row and row.get("land")) or "Land" in type_line
        land_checked = bool(type_line) or bool(row)
        if cast > 0:
            state = STATE_CAST
        elif land:
            state = STATE_LAND
        elif activations > 0 or triggers > 0 or combat > 0:
            state = STATE_USED_NOT_CAST
        elif drawn is None:
            state = STATE_NEVER_CAST
        elif drawn > 0:
            state = STATE_DRAWN_NEVER_CAST
        else:
            state = STATE_NOT_DRAWN
        entry = {"card": name, "state": state, "games_drawn": drawn,
                 "games_cast": cast, "activations": activations,
                 "triggers": triggers, "combat": combat, "land": land,
                 "land_checked": land_checked,
                 "tested": state not in NOT_TESTED_STATES}
        entry["text"] = _card_text(entry, games)
        rows.append(entry)
    flagged = [r["card"] for r in rows if not r["tested"]]
    return {
        "tracked": True,
        "games_logged": games,
        "draws_tracked": draws_tracked,
        "cards": rows,
        "not_tested": bool(flagged),
        "not_tested_cards": flagged,
        "rule": RULE_TEXT,
        "text": _block_text(rows, games) if flagged else None,
    }


def added_card_use_for_paths(tally: Optional[dict], old_path, new_path, *,
                             lookup: Optional[CardLookup] = None) -> Optional[dict]:
    """``added_card_use`` for two deck files. None when a file cannot be
    read or there is no tally. Never raises."""
    if not tally or old_path is None or new_path is None:
        return None
    from . import flow_report

    try:
        old = flow_report.read_decklist(Path(old_path))
        new = flow_report.read_decklist(Path(new_path))
        return added_card_use(tally, added_cards(old, new), lookup=lookup)
    except Exception:  # noqa: BLE001 — advisory data must never break a sim
        return None


def _games(n: int) -> str:
    return f"{n} logged game" + ("" if n == 1 else "s")


def _card_text(entry: dict, games: int) -> str:
    card, state = entry["card"], entry["state"]
    if state == STATE_CAST:
        verb = "played" if entry["land"] else "cast"
        drawn = (f", drawn in {entry['games_drawn']}"
                 if entry["games_drawn"] is not None else "")
        return f"{card}: {verb} in {entry['games_cast']} of {_games(games)}{drawn}."
    if state == STATE_LAND:
        return f"{card}: a land, not played in {_games(games)} (lands are not flagged)."
    if state == STATE_USED_NOT_CAST:
        did: list[str] = []
        if entry.get("activations"):
            did.append(f"an ability of it was activated {entry['activations']} time(s)")
        if entry.get("triggers"):
            did.append(f"an ability of it triggered {entry['triggers']} time(s)")
        if entry.get("combat"):
            did.append(f"it attacked or blocked {entry['combat']} time(s)")
        how = (" (another card put it into play)"
               if entry.get("triggers") or entry.get("combat") else "")
        return (f"{card}: never cast in {_games(games)}, but "
                + " and ".join(did) + how + ", so it was used.")
    tail = ("" if entry["land_checked"] else
            " (Its card type is not in the local cache; if it is a land, ignore this.)")
    if state == STATE_DRAWN_NEVER_CAST:
        return (f"{card}: drawn in {entry['games_drawn']} of {_games(games)} "
                f"and never cast.{tail}")
    if state == STATE_NOT_DRAWN:
        return f"{card}: not drawn in {_games(games)}.{tail}"
    return (f"{card}: never cast in {_games(games)} (this Forge build does not "
            f"log draws, so it may also never have been drawn).{tail}")


def _block_text(rows: "list[dict]", games: int) -> str:
    flagged = [r for r in rows if not r["tested"]]
    parts: list[str] = []
    unknown_type = [r["card"] for r in flagged if not r["land_checked"]]
    for state in NOT_TESTED_STATES:
        group = [r for r in flagged if r["state"] == state]
        if not group:
            continue
        names = ", ".join(r["card"] for r in group)
        if state == STATE_DRAWN_NEVER_CAST:
            counts = ", ".join(str(r["games_drawn"]) for r in group)
            parts.append(f"{names}: drawn in {counts} of {_games(games)} "
                         f"and never cast")
        elif state == STATE_NOT_DRAWN:
            parts.append(f"{names}: not drawn in {_games(games)}")
        else:
            parts.append(f"{names}: never cast in {_games(games)} (this Forge "
                         f"build does not log draws, so it may also never "
                         f"have been drawn)")
    names_all = ", ".join(r["card"] for r in flagged)
    if (len(parts) == 1 and len(flagged) > 1
            and flagged[0]["state"] != STATE_DRAWN_NEVER_CAST):
        # Every flagged card is in the same state, with no per-card count
        # to pair up: say the names once (a large swap would otherwise
        # print a long list twice).
        lead = "All of them" + parts[0][len(names_all):]
    else:
        lead = "; ".join(parts)
    return (
        "NOT TESTED: the sims never played "
        + names_all + ". "
        + lead
        + ". So this result does not show whether "
        + ("that card is" if len(flagged) == 1 else "those cards are")
        + " good or bad: Forge's AI plays some cards badly or not at all. "
        + LIMITS_TEXT
        + ((" Card type not in the local cache for " + ", ".join(unknown_type)
            + "; if one is a land, ignore it here.") if unknown_type else "")
    )


# --------------------------------------------------------------------------- #
# Verdict interaction and display
# --------------------------------------------------------------------------- #

def is_not_tested(block: Optional[dict]) -> bool:
    return bool(isinstance(block, dict) and block.get("not_tested"))


def reported_verdict(verdict: str, block: Optional[dict]) -> str:
    """The label to SHOW: 'not_tested' in place of 'reverted' / 'neutral'
    when an added card was never played; every other verdict unchanged."""
    if is_not_tested(block) and verdict in RELABELLED_VERDICTS:
        return VERDICT_NOT_TESTED
    return verdict


def stored_verdict(verdict: str, block: Optional[dict]) -> str:
    """The label for the knowledge log's ``verdict`` column, whose
    vocabulary is closed: 'inconclusive' where ``reported_verdict`` says
    'not_tested'; every other verdict unchanged."""
    if reported_verdict(verdict, block) == VERDICT_NOT_TESTED:
        return STORED_VERDICT
    return verdict


def stamp_verdict(sim_report: Optional[dict], verdict: str) -> str:
    """Record, inside ``sim_report[REPORT_KEY]``, the verdict the maths
    gave (``verdict_before``) and the one reported (``verdict_reported``),
    and return the label to store in the verdict column. A sim_report with
    no block is left alone and ``verdict`` is returned unchanged."""
    block = sim_report.get(REPORT_KEY) if isinstance(sim_report, dict) else None
    if not isinstance(block, dict):
        return verdict
    block["verdict_before"] = verdict
    block["verdict_reported"] = reported_verdict(verdict, block)
    return stored_verdict(verdict, block)


#: Environment switch for how a search pull on not-tested evidence is
#: treated (see "SEARCH PULLS" in the module docstring).
NOT_TESTED_PULLS_ENV = "COMMANDER_BUILDER_NOT_TESTED_PULLS"
PULLS_MISSING = "missing"
PULLS_SCORE = "score"
PULL_MODES = (PULLS_MISSING, PULLS_SCORE)
#: The skip / death reason a missing pull is recorded under.
PULL_SKIP_REASON = "added_card_not_tested"


def not_tested_pull_mode(mode: Optional[str] = None) -> str:
    """``mode`` if given, else the environment variable, else 'missing'.
    An unknown value raises rather than silently picking one."""
    raw = mode if mode is not None else os.environ.get(NOT_TESTED_PULLS_ENV, "")
    raw = (raw or "").strip().lower()
    if not raw:
        return PULLS_MISSING
    if raw not in PULL_MODES:
        raise ValueError(
            f"{NOT_TESTED_PULLS_ENV}={raw!r}: expected one of "
            f"{', '.join(PULL_MODES)}.")
    return raw


def pull_is_missing(block: Optional[dict], verdict: str,
                    mode: Optional[str] = None) -> bool:
    """True when a search pull must give NO reward update: an added card
    was never played (``block['not_tested']``) and the pull's own verdict
    is not 'kept'. Always False for an untracked pull (no block) and in
    'score' mode."""
    return (is_not_tested(block) and verdict != "kept"
            and not_tested_pull_mode(mode) == PULLS_MISSING)


def pull_skip_reason(block: Optional[dict]) -> str:
    """``added_card_not_tested: <cards>`` for a missing pull (the leading
    token is what ``bandit.classify_skip_reason`` reads)."""
    names = ", ".join((block or {}).get("not_tested_cards") or [])
    return PULL_SKIP_REASON + (f": {names} never played in "
                               f"{_games(int((block or {}).get('games_logged') or 0))}"
                               if names else "")


def card_use_lines(block: Optional[dict]) -> "list[str]":
    """Lines a CLI prints under a verdict: the NOT TESTED text when it
    fires, otherwise one line per added card saying how often it was
    cast. Nothing for an untracked run (callers that want to say "not
    tracked" use ``tracked_text``)."""
    if not isinstance(block, dict) or not block.get("tracked"):
        return []
    if block.get("not_tested") and block.get("text"):
        return [str(block["text"])]
    lines = [str(c.get("text")) for c in block.get("cards") or [] if c.get("text")]
    return ["Added cards in the sims: " + " ".join(lines)] if lines else []


def tracked_text(block: Optional[dict]) -> str:
    """One line for any stored row, old ones included: the NOT TESTED
    text, the per-card counts, or "not tracked" when the row predates
    this module (or its run kept no game log)."""
    lines = card_use_lines(block)
    return lines[0] if lines else NOT_TRACKED_TEXT


def card_state(block: Optional[dict], card: str) -> Optional[dict]:
    """The block's entry for one added card (case-insensitive; a two-faced
    card matches on either face), or None."""
    if not isinstance(block, dict):
        return None
    want = {card.strip().lower()} | {p.strip().lower() for p in card.split("//")}
    for entry in block.get("cards") or []:
        name = str(entry.get("card") or "")
        have = {name.strip().lower()} | {p.strip().lower() for p in name.split("//")}
        if want & have:
            return entry
    return None
