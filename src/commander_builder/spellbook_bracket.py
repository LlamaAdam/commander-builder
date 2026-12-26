"""Commander Spellbook's bracket estimate, as a second opinion.

WHY THIS MODULE (2026-12-26, owner-approved "Spellbook second opinion on
brackets"). The tool's own bracket floor comes from name lists and the
top-1,500 combo capture. Commander Spellbook runs its own estimate over
its whole combo database and classifies things the tool only partly
sees (lock, skip-turn and control-opponents combos, mass land denial,
extra turns). Asking it and showing where the two disagree gives the
owner a flag to look at. It never changes the tool's own verdict: the
owner's ``swap_process.yaml`` calls Spellbook's estimate
``unofficial_may_lag_rules``.

WHAT IS HERE. One POST per deck to ``/estimate-bracket`` (the request
half below is what the CI capture lane runs, so captured fixtures are
this code's own output), then a parser pinned against real captured
responses. The letter-to-bracket map is read from the owner's file
through ``swap_process``; there is no second copy here.

Core-layer module: no web imports. Nothing here raises on a network or
shape problem; the caller gets a "not checked" result with the reason.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from .combo_detection import USER_AGENT

ESTIMATE_URL = "https://backend.commanderspellbook.com/estimate-bracket"
REQUEST_TIMEOUT_SEC = 60
#: Pause between two requests (the audit sends one per deck). Raised from
#: 1.5 s on 2026-12-26: the owner's first run over 511 decks was answered
#: HTTP 429 after about 190 requests at 1.5 s.
REQUEST_SLEEP_SEC = 3.0
#: On an HTTP 429 with no usable ``Retry-After`` header, wait this long
#: before asking about the same deck again.
RATE_LIMIT_WAIT_SEC = 60.0
#: A ``Retry-After`` longer than this is not waited out; the run gives up.
RATE_LIMIT_MAX_WAIT_SEC = 900.0
#: Give up (answer the rest from the cache only) after this many HTTP 429
#: replies in a row with no good reply in between.
RATE_LIMIT_GIVE_UP_AFTER = 3
#: Print one progress line to stderr per this many decks asked.
PROGRESS_EVERY = 25

# (url, body bytes, headers) -> (status, response headers, body bytes).
# HTTP error statuses are RETURNED, not raised; only a transport failure
# (DNS, TLS, timeout) raises OSError.
Opener = Callable[[str, bytes, dict], tuple[int, dict, bytes]]


def split_deck(deck_text: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """``(commanders, main)`` as ``(quantity, name)`` pairs, in deck order."""
    from .dck_utils import iter_section_lines, parse_card_line

    def section(name: str) -> list[tuple[int, str]]:
        out = []
        for line in iter_section_lines(deck_text or "", name):
            parsed = parse_card_line(line)
            if parsed and parsed[1]:
                out.append(parsed)
        return out

    return section("Commander"), section("Main")


def deck_request(commanders: list[tuple[int, str]],
                 main: list[tuple[int, str]]) -> dict:
    """The ``DeckRequest`` body: two arrays of ``{card, quantity}``."""
    def rows(cards):
        return [{"card": name, "quantity": qty} for qty, name in cards]
    return {"commanders": rows(commanders), "main": rows(main)}


def deck_key(commanders: list[tuple[int, str]],
             main: list[tuple[int, str]]) -> str:
    """Stable id of a deck's card set (order and casing do not matter)."""
    def norm(cards):
        return sorted(f"{qty} {name.lower()}" for qty, name in cards)
    blob = json.dumps({"c": norm(commanders), "m": norm(main)},
                      separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _urllib_opener(url: str, body: bytes, headers: dict) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        # A refusal (401, 404, 429 ...) is an answer: hand it back.
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, exc.read()


def post_estimate(body: dict, *, url: str = ESTIMATE_URL,
                  opener: Optional[Opener] = None) -> dict:
    """POST one deck. Returns ``{url, status, headers, body, error,
    elapsed_sec}``; ``status`` is None and ``error`` set when the request
    never got an HTTP answer. Never raises."""
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json",
               "Content-Type": "application/json"}
    t0 = time.monotonic()
    out = {"url": url, "status": None, "headers": {}, "body": b"", "error": None}
    try:
        status, resp_headers, raw = (opener or _urllib_opener)(url, payload, headers)
        out.update(status=status, headers=resp_headers, body=raw)
    except Exception as exc:  # noqa: BLE001 - a second opinion must not raise
        out["error"] = f"{type(exc).__name__}: {exc}"
    out["elapsed_sec"] = round(time.monotonic() - t0, 2)
    return out


# --------------------------------------------------------------------------- #
# Parsing. Pinned against real replies captured 2026-12-26 (API 7.7.3):
# ``{bracketTag, cards[], combos[]}``; each card ``{card{name,...},
# quantity, banned, gameChanger, massLandDenial, extraTurn}``; each combo
# ``{combo{id, uses[], requires[], produces[], bracketTag, ...}, relevant,
# borderlineRelevant, arguablyTwoCard, definitelyTwoCard, speed,
# massLandDenial, extraTurn, lock, skipTurns, controlAllOpponents,
# controlSomeOpponents}``. Anything outside that is reported in
# ``not_understood`` rather than dropped.
# --------------------------------------------------------------------------- #
#: Spellbook's own names for its tags (its OpenAPI ``BracketTagEnum``).
#: The NUMBER each tag maps to is the owner's, read from swap_process.yaml.
TAG_NAMES = {"R": "Ruthless", "S": "Spicy", "P": "Powerful", "O": "Oddball",
             "C": "Core", "E": "Exhibition", "B": "Banned"}

_TOP_FIELDS = frozenset({"bracketTag", "cards", "combos"})
#: reply field -> result key, per flagged card.
CARD_FLAGS = {"banned": "banned", "gameChanger": "game_changer",
              "massLandDenial": "mass_land_denial", "extraTurn": "extra_turn"}
_CARD_FIELDS = frozenset(CARD_FLAGS) | {"card", "quantity"}
#: reply field -> result key, per flagged combo.
COMBO_FLAGS = {"lock": "lock", "skipTurns": "skip_turns",
               "controlAllOpponents": "control_all_opponents",
               "controlSomeOpponents": "control_some_opponents",
               "massLandDenial": "mass_land_denial", "extraTurn": "extra_turn"}
_COMBO_FIELDS = frozenset(COMBO_FLAGS) | {
    "combo", "relevant", "borderlineRelevant", "arguablyTwoCard",
    "definitelyTwoCard", "speed"}
FLAG_LABELS = {
    "banned": "banned", "game_changer": "Game Changer",
    "mass_land_denial": "mass land denial", "extra_turn": "extra turn",
    "lock": "lock", "skip_turns": "skip turns",
    "control_all_opponents": "control all opponents",
    "control_some_opponents": "control some opponents",
}


def tag_to_bracket() -> tuple[dict, str, str]:
    """``(map, status, problem)`` from the owner's swap_process.yaml
    (``brackets.spellbook``). ``problem`` is set, and the map empty, when
    the file cannot be read; that never raises here."""
    try:
        from .swap_process import load_swap_process
        block = load_swap_process().brackets.get("spellbook") or {}
        mapping = block.get("tag_to_bracket") or {}
        if not isinstance(mapping, dict) or not mapping:
            return {}, "", "swap_process.yaml has no brackets.spellbook.tag_to_bracket"
        return ({str(k): v for k, v in mapping.items()},
                str(block.get("status") or ""), "")
    except Exception as exc:  # noqa: BLE001 - the audit must not fail on it
        return {}, "", f"swap_process.yaml could not be read ({exc})"


def _not_checked(reason: str, **extra) -> dict:
    return {"state": "not_checked", "reason": reason, **extra}


def _names(items, key: str, inner: str) -> list[str]:
    out = []
    for item in items if isinstance(items, list) else []:
        obj = item.get(key) if isinstance(item, dict) else None
        name = obj.get(inner) if isinstance(obj, dict) else None
        if isinstance(name, str) and name:
            out.append(name)
    return out


def parse_estimate(payload, *, sent: Optional[list[str]] = None,
                   mapping: Optional[dict] = None) -> dict:
    """A decoded ``/estimate-bracket`` reply -> a plain result.

    ``state`` is ``"checked"``, or ``"not_understood"`` when the reply has
    no usable ``bracketTag`` / ``cards`` / ``combos``. ``bracket`` is the
    owner's mapped value for the tag (an int, or ``"banned"``), None when
    the tag is not in his map. ``not_understood`` lists every tag, field
    or value this parser has no reading for. ``sent`` (the card names
    posted) fills ``not_recognised``: names missing from the reply.
    """
    if mapping is None:
        mapping, _status, problem = tag_to_bracket()
    else:
        problem = ""
    odd: list[str] = [problem] if problem else []
    if not isinstance(payload, dict):
        return {"state": "not_understood",
                "reason": f"the reply is a {type(payload).__name__}, not an object",
                "not_understood": odd}
    tag, cards_in, combos_in = (payload.get("bracketTag"), payload.get("cards"),
                                payload.get("combos"))
    if not isinstance(tag, str) or not isinstance(cards_in, list) \
            or not isinstance(combos_in, list):
        return {"state": "not_understood",
                "reason": "the reply lacks bracketTag / cards / combos in the "
                          f"shape captured 2026-12-26 (keys: {sorted(map(str, payload))})",
                "not_understood": odd}
    for extra in sorted(set(payload) - _TOP_FIELDS):
        odd.append(f"reply field `{extra}` is new to this parser")
    if tag not in mapping:
        odd.append(f"tag `{tag}`" + (f" ({TAG_NAMES[tag]})" if tag in TAG_NAMES else "")
                   + " is not in swap_process.yaml's tag_to_bracket map")

    cards: dict[str, list[str]] = {v: [] for v in CARD_FLAGS.values()}
    extra_card_fields: dict[str, int] = {}
    echoed: set[str] = set()
    bad_cards = 0
    for entry in cards_in:
        name = (entry.get("card") or {}).get("name") if isinstance(entry, dict) \
            and isinstance(entry.get("card"), dict) else None
        if not isinstance(name, str) or not name:
            bad_cards += 1
            continue
        echoed.add(name.lower())
        for field, key in CARD_FLAGS.items():
            value = entry.get(field)
            if value is True:
                cards[key].append(name)
            elif value is not False:
                extra_card_fields[f"{field}={value!r}"] = \
                    extra_card_fields.get(f"{field}={value!r}", 0) + 1
        for field in set(entry) - _CARD_FIELDS:
            if entry[field] not in (False, None):
                extra_card_fields[field] = extra_card_fields.get(field, 0) + 1
    if bad_cards:
        odd.append(f"{bad_cards} card entr{'y' if bad_cards == 1 else 'ies'} without a card name")
    for field, n in sorted(extra_card_fields.items()):
        odd.append(f"card field `{field}` on {n} card(s) is new to this parser")

    combos: list[dict] = []
    extra_combo_fields: dict[str, int] = {}
    bad_combos = 0
    for entry in combos_in:
        inner = entry.get("combo") if isinstance(entry, dict) else None
        names = _names(inner.get("uses"), "card", "name") if isinstance(inner, dict) else []
        if not names:
            bad_combos += 1
            continue
        flags = []
        for field, key in COMBO_FLAGS.items():
            value = entry.get(field)
            if value is True:
                flags.append(key)
            elif value is not False:
                extra_combo_fields[f"{field}={value!r}"] = \
                    extra_combo_fields.get(f"{field}={value!r}", 0) + 1
        for field in set(entry) - _COMBO_FIELDS:
            if entry[field] not in (False, None):
                extra_combo_fields[field] = extra_combo_fields.get(field, 0) + 1
        ctag = inner.get("bracketTag")
        if isinstance(ctag, str) and ctag not in mapping:
            extra_combo_fields[f"combo tag {ctag}"] = \
                extra_combo_fields.get(f"combo tag {ctag}", 0) + 1
        requires = []
        for req in inner.get("requires") or []:
            template = req.get("template") if isinstance(req, dict) else None
            if isinstance(template, dict) and template.get("name"):
                requires.append(str(template["name"]))
        combos.append({
            "id": inner.get("id"), "cards": names, "requires": requires,
            "produces": _names(inner.get("produces"), "feature", "name"),
            "tag": ctag if isinstance(ctag, str) else None,
            "bracket": mapping.get(ctag) if isinstance(ctag, str) else None,
            "two_card": ("definitely" if entry.get("definitelyTwoCard") is True
                         else "arguably" if entry.get("arguablyTwoCard") is True
                         else ""),
            "relevant": entry.get("relevant") is True,
            "borderline_relevant": entry.get("borderlineRelevant") is True,
            "speed": entry.get("speed") if isinstance(entry.get("speed"), int) else None,
            "flags": flags,
        })
    if bad_combos:
        odd.append(f"{bad_combos} combo entr{'y' if bad_combos == 1 else 'ies'} without card names")
    for field, n in sorted(extra_combo_fields.items()):
        odd.append(f"combo field `{field}` on {n} combo(s) is new to this parser")

    missing = [n for n in (sent or [])
               if n.lower() not in echoed
               and n.split(" // ")[0].strip().lower() not in echoed]
    return {
        "state": "checked", "reason": "",
        "tag": tag, "tag_name": TAG_NAMES.get(tag, ""),
        "bracket": mapping.get(tag), "tag_understood": tag in mapping,
        "cards": cards, "combos": combos,
        "combo_flags": {key: [c for c in combos if key in c["flags"]]
                        for key in COMBO_FLAGS.values()},
        "not_recognised": missing, "not_understood": odd,
    }


# --------------------------------------------------------------------------- #
# One deck, politely: disk cache keyed by the card set, then one POST.
# --------------------------------------------------------------------------- #
CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "spellbook_bracket"
CACHE_MAX_AGE_DAYS = 7


def _cache_read(key: str, cache_dir: Path, max_age_days: float,
                now: float) -> Optional[dict]:
    try:
        doc = json.loads((cache_dir / f"{key}.json").read_text(encoding="utf-8"))
        if now - float(doc["fetched_unix"]) > max_age_days * 86400:
            return None
        return doc if isinstance(doc.get("response"), dict) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def retry_after_seconds(value, now_unix: float) -> Optional[float]:
    """Seconds to wait from a ``Retry-After`` header value: a number of
    seconds, or an HTTP date (RFC 9110 allows both). None when the header
    is absent or unreadable."""
    if value is None:
        return None
    text = str(value).strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        return max(0.0, parsedate_to_datetime(text).timestamp() - now_unix)
    except (TypeError, ValueError, IndexError):
        return None


def estimate_deck(deck_text: str, *, opener: Optional[Opener] = None,
                  cache_dir: Optional[Path] = None, use_cache: bool = True,
                  max_age_days: float = CACHE_MAX_AGE_DAYS,
                  now: Callable[[], float] = time.time,
                  skip_reason: str = "") -> dict:
    """Spellbook's estimate for one deck. Never raises.

    Returns :func:`parse_estimate`'s result plus ``from_cache``,
    ``fetched`` (UTC date of the reply) and ``deck_key``; or
    ``{"state": "not_checked", "reason": ...}`` with ``rate_limited: True``
    on HTTP 429. A good reply is cached on disk under the deck's card-set
    key, so re-running the audit sends nothing for an unchanged deck.
    ``skip_reason`` (set by :class:`SecondOpinion` after a rate limit or a
    dead connection) answers from the cache only and sends nothing.
    """
    try:
        commanders, main = split_deck(deck_text)
        if not commanders and not main:
            return _not_checked("the deck has no [Commander] or [Main] cards")
        key = deck_key(commanders, main)
        sent = [name for _qty, name in commanders + main]
        cache = Path(cache_dir) if cache_dir is not None else CACHE_DIR
        doc = _cache_read(key, cache, max_age_days, now()) if use_cache else None
        from_cache = doc is not None
        if doc is None:
            if skip_reason:
                return _not_checked(skip_reason, deck_key=key, skipped=True)
            reply = post_estimate(deck_request(commanders, main), opener=opener)
            status = reply["status"]
            if status is None:
                return _not_checked(
                    f"Commander Spellbook could not be reached ({reply['error']})",
                    deck_key=key, unreachable=True)
            if status == 429:
                wait = {k.lower(): v for k, v in reply["headers"].items()}.get("retry-after")
                return _not_checked(
                    "Commander Spellbook is rate limiting (HTTP 429)"
                    + (f", retry after {wait} s" if wait else "")
                    + "; wait a few minutes and run again",
                    deck_key=key, rate_limited=True,
                    retry_after=retry_after_seconds(wait, now()))
            if status != 200:
                head = reply["body"][:160].decode("utf-8", "replace").strip()
                return _not_checked(
                    f"Commander Spellbook answered HTTP {status}"
                    + (f": {head}" if head else ""), deck_key=key)
            try:
                response = json.loads(reply["body"].decode("utf-8"))
            except ValueError as exc:
                return {"state": "not_understood", "deck_key": key,
                        "reason": f"the reply is not JSON ({exc})",
                        "not_understood": []}
            doc = {"fetched_unix": now(), "deck_key": key, "response": response}
        result = parse_estimate(doc["response"], sent=sent)
        result.update(
            deck_key=key, from_cache=from_cache,
            fetched=time.strftime("%Y-%m-%d", time.gmtime(float(doc["fetched_unix"]))))
        if result["state"] == "checked" and not from_cache:
            try:
                cache.mkdir(parents=True, exist_ok=True)
                (cache / f"{key}.json").write_text(
                    json.dumps(doc, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8")
            except OSError:
                pass  # an unwritable cache only costs a repeat request
        return result
    except Exception as exc:  # noqa: BLE001 - a second opinion must not raise
        return _not_checked(f"internal error ({type(exc).__name__}: {exc})")


# --------------------------------------------------------------------------- #
# The second opinion: Spellbook's result beside the tool's own.
# --------------------------------------------------------------------------- #
_SHOW = 6  # items per printed line; --json always carries all of them


def _front(name: str) -> str:
    return str(name).split(" // ")[0].strip().lower()


def _combo_key(cards) -> frozenset:
    return frozenset(_front(c) for c in cards)


def _some(items: list[str]) -> str:
    shown = ", ".join(items[:_SHOW])
    more = len(items) - _SHOW
    return shown + (f", and {more} more (--json lists all)" if more > 0 else "")


def _relation(theirs, mine: Optional[int], top: int) -> str:
    """Spellbook's mapped bracket against one of the tool's numbers."""
    if mine is None or not isinstance(theirs, int):
        return "n/a"
    if theirs == mine or (theirs == top and mine > top):
        # Spellbook's highest tag maps to ``top``; it has nothing above
        # it, so it cannot contradict a higher number.
        return "same"
    return "higher" if theirs > mine else "lower"


def lag_label(status: str, rules_as_of: str) -> str:
    """The owner's caveat, in his words where the file uses them."""
    if status == "unofficial_may_lag_rules":
        return f"unofficial; may lag the rules of {rules_as_of}"
    return (status.replace("_", " ") or "unofficial") + f" (rules of {rules_as_of})"


def compare(result: dict, *, deck_text: str, declared: Optional[int],
            floor: Optional[int], estimate: Optional[int],
            signals: Optional[dict] = None,
            tool_combos: Optional[list[dict]] = None,
            banned: Optional[list[str]] = None) -> dict:
    """Put Spellbook's ``result`` beside the tool's own numbers.

    Read-only: returns a new dict and changes nothing it is given.
    ``agrees`` is None when there is nothing to compare (not checked,
    tag not understood, or the deck has no ``[B<n>]`` tag and no
    estimate); False when Spellbook's mapped bracket differs from the tag
    (or, for an untagged deck, from the tool's estimate) or the tag is
    Banned. ``only_spellbook`` / ``only_tool`` list what one side flagged
    and the other did not. ``banned`` is the audit's own ban check
    (``ban_list``); None means it was not run.
    """
    from . import bracket_rules as rules
    from .deck_library_analyzer import iter_deck_cards
    from .swap_process import plain

    mapping, status, _problem = tag_to_bracket()
    label = lag_label(status, rules.RULES_AS_OF)
    out: dict = {
        "state": result.get("state", "not_checked"),
        "reason": result.get("reason", ""), "label": label,
        "tag": result.get("tag"), "tag_name": result.get("tag_name", ""),
        "bracket": result.get("bracket"),
        "vs_tag": "n/a", "vs_floor": "n/a", "vs_estimate": "n/a",
        "agrees": None, "only_spellbook": {}, "only_tool": {},
        "not_recognised": list(result.get("not_recognised") or []),
        "not_understood": list(result.get("not_understood") or []),
        "from_cache": bool(result.get("from_cache")),
        "fetched": result.get("fetched"),
        "rate_limited": bool(result.get("rate_limited")), "lines": [],
    }
    if out["state"] != "checked":
        word = "not understood" if out["state"] == "not_understood" else "not checked"
        out["lines"] = [plain(f"Spellbook: {word} ({out['reason']})")]
        out["lines"] += [plain(f"not understood: {u}") for u in out["not_understood"]]
        return out

    tops = [v for v in mapping.values() if isinstance(v, int)]
    top = max(tops) if tops else 0
    theirs = out["bracket"]
    out["vs_tag"] = _relation(theirs, declared, top)
    out["vs_floor"] = _relation(theirs, floor, top)
    out["vs_estimate"] = _relation(theirs, estimate, top)
    name = f"{out['tag']} ({out['tag_name']})" if out["tag_name"] else str(out["tag"])
    mine = ", ".join(
        part for part in (
            f"tag [B{declared}]" if declared is not None else "no [B<n>] tag",
            f"tool floor B{floor}" if floor is not None else "",
            f"tool estimate B{estimate}" if estimate is not None else "") if part)
    if theirs == "banned":
        # The Banned tag is not a bracket, so it never agrees with a
        # [B<n>] tag. What it CAN agree with is the audit's own ban check.
        out["agrees"] = False
        same = bool(banned) and {_front(c) for c in banned} == {
            _front(c) for c in (result.get("cards") or {}).get("banned") or []}
        head = (f"Spellbook: {name}, the list holds a card Spellbook treats as "
                f"banned; {mine}: DISAGREES"
                + (" with the tag (the tool's ban check names the same cards)"
                   if same else ""))
    elif not isinstance(theirs, int):
        head = (f"Spellbook: {name}, a tag swap_process.yaml does not map to a "
                f"bracket; {mine}: not compared")
    else:
        basis, rel = (("the tag", out["vs_tag"]) if declared is not None
                      else ("the tool's estimate", out["vs_estimate"]))
        if rel == "n/a":
            verdict = "not compared"
        else:
            out["agrees"] = rel == "same"
            verdict = (f"agrees with {basis}" if rel == "same"
                       else f"DISAGREES (Spellbook is {rel} than {basis})")
        asides = [f"{rel} than the tool's {what}"
                  for what, rel in (("floor", out["vs_floor"]),
                                    ("estimate", out["vs_estimate"]))
                  if rel in ("higher", "lower")
                  and not (declared is None and what == "estimate")]
        head = (f"Spellbook: {name} = B{theirs} by the swap_process.yaml map; "
                f"{mine}: {verdict}" + (f"; {', '.join(asides)}" if asides else ""))
    lines = [head]

    shown = {}
    for _qty, card in iter_deck_cards(deck_text or ""):
        shown.setdefault(_front(card), card)
    signals = signals or {}
    theirs_cards = result.get("cards") or {}
    pairs = (("game_changer", "game_changers", "Game Changer"),
             ("mass_land_denial", "mld_cards", "mass land denial"),
             ("extra_turn", "extra_turn_cards", "extra turn"))
    only_sb: dict = {}
    only_tool: dict = {}
    for key, signal, _words in pairs:
        sb = {_front(c): c for c in theirs_cards.get(key) or []}
        tool = {_front(c): shown.get(_front(c), str(c)) for c in signals.get(signal) or []}
        only_sb[key] = [sb[k] for k in sb if k not in tool]
        only_tool[key] = [tool[k] for k in tool if k not in sb]
    tool_banned = {_front(c): shown.get(_front(c), str(c)) for c in banned or []}
    sb_banned = {_front(c): c for c in theirs_cards.get("banned") or []}
    only_sb["banned"] = [sb_banned[k] for k in sb_banned if k not in tool_banned]
    only_tool["banned"] = [tool_banned[k] for k in tool_banned if k not in sb_banned]

    rows = tool_combos or []
    tool_keys = {_combo_key(r.get("cards") or []): r for r in rows}
    sb_combos = result.get("combos") or []
    sb_keys = {_combo_key(c["cards"]) for c in sb_combos}

    def combo_text(c: dict) -> str:
        text = " + ".join(c["cards"])
        if c.get("requires"):
            text += f" (needs {', '.join(c['requires'])})"
        return text

    for key in COMBO_FLAGS.values():
        only_sb[f"{key}_combos"] = [
            combo_text(c) for c in sb_combos
            if key in c["flags"] and _combo_key(c["cards"]) not in tool_keys]
    only_sb["two_card_combos"] = [
        combo_text(c) + f" ({c['two_card']} two-card)" for c in sb_combos
        if c["two_card"] and _combo_key(c["cards"]) not in tool_keys]
    only_tool["combos"] = [
        " + ".join(r.get("cards") or [])
        + (f" ({r['outcome_alone']})" if r.get("outcome_alone") else "")
        for k, r in tool_keys.items() if k not in sb_keys]
    out["only_spellbook"], out["only_tool"] = only_sb, only_tool
    out["combos_listed"] = len(sb_combos)

    if only_sb["banned"]:
        lines.append(f"Spellbook only: banned {_some(only_sb['banned'])}"
                     + (" (the ban check was not run)" if banned is None else ""))
    if only_tool["banned"]:
        lines.append(f"tool only: banned {_some(only_tool['banned'])}")
    for key, _signal, words in pairs:
        if only_sb[key]:
            lines.append(f"Spellbook only: {words} {_some(only_sb[key])}")
    for key in COMBO_FLAGS.values():
        if only_sb[f"{key}_combos"]:
            lines.append(f"Spellbook only: {FLAG_LABELS[key]} combo "
                         f"{_some(only_sb[f'{key}_combos'])}")
    if only_sb["two_card_combos"]:
        lines.append(f"Spellbook only: two-card combo {_some(only_sb['two_card_combos'])}")
    for key, _signal, words in pairs:
        if only_tool[key]:
            lines.append(f"tool only: {words} {_some(only_tool[key])}")
    if only_tool["combos"]:
        lines.append(f"tool only: combo {_some(only_tool['combos'])}")
    if out["not_recognised"]:
        lines.append(f"not in Spellbook's reply: {_some(out['not_recognised'])}")
    lines += [f"not understood: {u}" for u in out["not_understood"]]
    out["lines"] = [plain(line) for line in lines]
    return out


class SecondOpinion:
    """Asks Spellbook once per deck across one audit run.

    Holds the politeness state:

    * a pause before every request after the first (cache hits cost no
      pause and no request);
    * on an HTTP 429, wait (the ``Retry-After`` header when it gives a
      usable time, otherwise :data:`RATE_LIMIT_WAIT_SEC`), say so in one
      line on stderr, and ask about the SAME deck again. Only after
      :data:`RATE_LIMIT_GIVE_UP_AFTER` 429s in a row is no further request
      sent; the remaining decks are then answered from the cache or
      reported "not checked". (Until 2026-12-26 the first 429 ended the
      run: the owner's 511-deck run lost its last 280 decks that way.)
    * after one request that got no answer at all (no network), no
      further request is sent either;
    * one progress line on stderr per :data:`PROGRESS_EVERY` decks, so a
      run of several hundred decks does not look hung. ``total`` (set by
      the audit) is shown when known.
    """

    def __init__(self, *, opener: Optional[Opener] = None,
                 cache_dir: Optional[Path] = None, use_cache: bool = True,
                 pause: Optional[float] = None,
                 sleep: Optional[Callable[[float], None]] = None,
                 rate_limit_wait: Optional[float] = None,
                 give_up_after: Optional[int] = None,
                 progress_every: Optional[int] = None,
                 total: Optional[int] = None) -> None:
        self.cache_dir, self.use_cache = cache_dir, use_cache
        self.pause = REQUEST_SLEEP_SEC if pause is None else pause
        self.rate_limit_wait = (RATE_LIMIT_WAIT_SEC if rate_limit_wait is None
                                else rate_limit_wait)
        self.give_up_after = (RATE_LIMIT_GIVE_UP_AFTER if give_up_after is None
                              else max(1, give_up_after))
        self.progress_every = PROGRESS_EVERY if progress_every is None else progress_every
        self.total = total
        self._sleep = sleep or time.sleep
        self.requests_sent = 0
        self.decks_asked = 0
        self.from_cache = 0
        self.rate_limit_waits = 0
        self.rate_limited = False
        self._in_a_row = 0
        self._skip_reason = ""
        self._inner = opener or _urllib_opener

    def _say(self, line: str) -> None:
        from .swap_process import plain
        try:
            print(plain(line), file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001 - a closed stderr must not stop the audit
            pass

    def _opener(self, url: str, body: bytes, headers: dict):
        if self.requests_sent:
            self._sleep(self.pause)
        self.requests_sent += 1
        return self._inner(url, body, headers)

    def _ask_once(self, deck_text: str) -> dict:
        return estimate_deck(deck_text, opener=self._opener,
                             cache_dir=self.cache_dir, use_cache=self.use_cache,
                             skip_reason=self._skip_reason)

    def ask(self, deck_text: str) -> dict:
        result = self._ask_once(deck_text)
        while result.get("rate_limited") and not result.get("skipped"):
            self._in_a_row += 1
            wait = result.get("retry_after")
            if wait is None or wait <= 0:
                wait = self.rate_limit_wait
            if self._in_a_row >= self.give_up_after or wait > RATE_LIMIT_MAX_WAIT_SEC:
                self.rate_limited = True
                self._skip_reason = (
                    "skipped: Commander Spellbook rate limited an earlier deck in "
                    "this run; run again later (decks already answered are cached)")
                why = (f"{self._in_a_row} times in a row" if self._in_a_row >= self.give_up_after
                       else f"and asks for a wait of {wait:.0f} s")
                self._say(f"Spellbook: rate limited (HTTP 429) {why}; giving up, the "
                          f"remaining decks are answered from the cache only")
                break
            self.rate_limit_waits += 1
            self._say(f"Spellbook: rate limited (HTTP 429) after {self.requests_sent} "
                      f"request(s); waiting {wait:.0f} s, then asking about the same "
                      f"deck again")
            self._sleep(wait)
            result = self._ask_once(deck_text)
        if result.get("skipped"):
            result["rate_limited"] = self.rate_limited
        elif result.get("unreachable"):
            self._skip_reason = ("skipped: Commander Spellbook could not be "
                                 "reached for an earlier deck in this run")
        elif not result.get("rate_limited") and not result.get("from_cache"):
            self._in_a_row = 0  # any other answer from the server ends the streak
        self.decks_asked += 1
        if result.get("from_cache"):
            self.from_cache += 1
        if self.progress_every and self.decks_asked % self.progress_every == 0:
            of = f" of {self.total}" if self.total else ""
            self._say(f"Spellbook: {self.decks_asked}{of} decks done "
                      f"({self.requests_sent} request(s) sent, {self.from_cache} from the cache)")
        return result


# --------------------------------------------------------------------------- #
# CI capture lane (`estimate-bracket:` form of
# .github/workflows/fetch-archidekt-capture.yml). The sandbox cannot reach
# commanderspellbook.com, so the lane runs THIS request code in a GitHub
# runner and saves what came back, byte for byte.
# --------------------------------------------------------------------------- #
def _deck_from_ref(ref: str) -> tuple[str, list[tuple[int, str]], list[tuple[int, str]]]:
    """``<path.dck>`` or ``<corpus.json>#<deck name substring>`` ->
    ``(label, commanders, main)``."""
    path, _, pick = ref.partition("#")
    p = Path(path.strip())
    if p.suffix.lower() == ".json":
        decks = json.loads(p.read_text(encoding="utf-8"))["decks"]
        decks = list(decks.values()) if isinstance(decks, dict) else decks
        hits = [d for d in decks if pick.strip().lower() in d["name"].lower()]
        if len(hits) != 1:
            raise SystemExit(f"{ref!r}: {len(hits)} corpus decks match, need exactly 1")
        deck = hits[0]
        return (deck["name"].strip(), [(1, c) for c in deck["commanders"]],
                [(1, c) for c in deck["cards"]])
    from .dck_utils import read_deck_text
    commanders, main = split_deck(read_deck_text(p, warn=False))
    return p.stem, commanders, main


def capture_requests(request_file: Path, out_dir: Path, *,
                     opener: Optional[Opener] = None,
                     sleep: Callable[[float], None] = time.sleep) -> int:
    """Run every ``estimate-bracket: <ref>`` line of ``request_file``.

    Per deck: ``spellbook_bracket_<key>.body`` (the response bytes,
    untouched) and ``spellbook_bracket_<key>.json`` (what was sent, the
    status, every response header). A refusal is captured like a success.
    If the bare URL answers 404/405/301/308 the trailing-slash form is
    tried once and both attempts are recorded.
    """
    refs = [line.split(":", 1)[1].strip()
            for line in request_file.read_text(encoding="utf-8").splitlines()
            if line.startswith("estimate-bracket:")]
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, ref in enumerate(refs):
        if i:
            sleep(REQUEST_SLEEP_SEC)
        label, commanders, main = _deck_from_ref(ref)
        body = deck_request(commanders, main)
        key = deck_key(commanders, main)
        attempts = [post_estimate(body, opener=opener)]
        if attempts[0]["status"] in (301, 308, 404, 405):
            sleep(REQUEST_SLEEP_SEC)
            attempts.append(post_estimate(body, url=ESTIMATE_URL + "/", opener=opener))
        final = attempts[-1]
        (out_dir / f"spellbook_bracket_{key}.body").write_bytes(final["body"])
        meta = {
            "ref": ref, "deck": label, "deck_key": key,
            "captured": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "request": {"method": "POST", "content_type": "application/json",
                        "user_agent": USER_AGENT, "auth": "none", "body": body},
            "attempts": [
                {"url": a["url"], "status": a["status"], "error": a["error"],
                 "elapsed_sec": a["elapsed_sec"], "bytes": len(a["body"]),
                 "headers": {k: v for k, v in a["headers"].items()
                             if k.lower() != "set-cookie"},
                 # A superseded attempt's body is small (an error page);
                 # keep its head so the refusal is on record.
                 **({"body_head": a["body"][:2000].decode("utf-8", "replace")}
                    if a is not final else {})}
                for a in attempts
            ],
        }
        (out_dir / f"spellbook_bracket_{key}.json").write_text(
            json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"{label}: status={final['status']} error={final['error']} "
              f"bytes={len(final['body'])} in {final['elapsed_sec']}s "
              f"({len(commanders)} commander(s), {len(main)} main) -> {key}")
        print("  head:", final["body"][:300].decode("utf-8", "replace"))
    return len(refs)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m commander_builder.spellbook_bracket",
        description="Capture Commander Spellbook /estimate-bracket replies "
                    "(CI capture lane).")
    ap.add_argument("--capture-request", type=Path, required=True,
                    help="request.txt holding `estimate-bracket: <ref>` lines")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    n = capture_requests(args.capture_request, args.out)
    print(f"estimate-bracket: {n} deck(s) captured")
    return 0


if __name__ == "__main__":
    sys.exit(main())
