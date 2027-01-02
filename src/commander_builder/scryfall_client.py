"""Thin Scryfall API client for card metadata lookups.

Single responsibility: look up cards by name and return their relevant
Commander-format metadata — primarily color identity, primary type, and CMC.
Cached on disk so repeat lookups don't re-hit Scryfall.

Public API:

    from commander_builder.scryfall_client import lookup_card, color_identity_for_commander

    card = lookup_card("Atraxa, Praetors' Voice")
    # → {"name": "...", "color_identity": "BGUW", "type_line": "...", ...}

    ci = color_identity_for_commander("[USER] Atraxa Stuff [B4].dck")
    # → "BGUW"  (sorted, WUBRG-ordered)

Scryfall asks for ≥75ms between requests and a User-Agent. We sleep 100ms.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Optional

from . import dck_utils

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Canonical shared-cards location on the dev box. A module constant (not
#: a literal inside ``_resolve_cards_dir``) so tests can monkeypatch it to
#: a tmp path and exercise both resolution branches deterministically.
_CANONICAL_CARDS_DIR = Path("C:/dev/mtg_cards")


def _resolve_cards_dir() -> Path:
    """Resolve the shared mtg_cards directory.

    Order of precedence:
    1. ``MTG_CARDS_DIR`` environment variable (operator override / CI).
    2. ``C:\\dev\\mtg_cards`` if it exists (the canonical local path).
    3. Project-local ``.cache/`` fallback (legacy; keeps tests / fresh
       checkouts working on machines without the shared folder).

    The fallback case logs ONE stderr line saying where snapshots
    actually live — operators on machines without the shared folder were
    surprised to find a populated ``.cache/`` instead of ``mtg_cards``
    (2026-07 corpus-mining confusion), and silence made that a hunt.
    """
    env = os.environ.get("MTG_CARDS_DIR")
    if env:
        return Path(env)
    if _CANONICAL_CARDS_DIR.exists():
        return _CANONICAL_CARDS_DIR
    fallback = REPO_ROOT / ".cache"
    print(
        f"[scryfall] shared cards dir {_CANONICAL_CARDS_DIR} not found and "
        f"MTG_CARDS_DIR unset; falling back: oracle snapshots live under "
        f"{fallback / 'scryfall'}",
        file=sys.stderr, flush=True,
    )
    return fallback


_CARDS_DIR = _resolve_cards_dir()
CACHE_DIR = (
    _CARDS_DIR / "oracle_snapshots"
    if _CARDS_DIR.name == "mtg_cards"
    else _CARDS_DIR / "scryfall"
)
# All-printings snapshots live in a SIBLING dir, not inside CACHE_DIR:
# the oracle snapshots are one-file-per-name with a stable "this is THE
# card" contract that forge_py also reads — mixing multi-printing lists
# into the same dir would break that shared contract. Naming mirrors
# the CACHE_DIR convention above (mtg_cards gets the descriptive name,
# the legacy .cache/ fallback gets a scryfall_-prefixed one).
PRINTS_CACHE_DIR = (
    _CARDS_DIR / "prints_snapshots"
    if _CARDS_DIR.name == "mtg_cards"
    else _CARDS_DIR / "scryfall_prints"
)
SCRYFALL_BASE = "https://api.scryfall.com"
USER_AGENT = "commander-builder/0.1 (+https://github.com/LlamaAdam/commander-builder)"
REQUEST_SLEEP_SEC = 0.1   # Scryfall's published rate-limit floor is 50-100ms.

# WUBRG canonical ordering — used to render color identity strings consistently.
_WUBRG = "WUBRG"


def _slug(name: str) -> str:
    """Slugify a card name to a cache filename stem. Uses lowercase + safe
    chars only so cross-platform (Windows is the realistic target) doesn't
    break."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "unknown"


def _cache_path(name: str) -> Path:
    return CACHE_DIR / f"{_slug(name)}.json"


def _prints_cache_path(name: str) -> Path:
    return PRINTS_CACHE_DIR / f"{_slug(name)}.json"


def _http_get_json(url: str) -> dict:
    # Imported here, not at the top of the module: urllib.request pulls
    # in http.client, email and ssl (35 to 45 ms), and most commands
    # that load this module never make a request.
    import urllib.request
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def refresh_card(name: str, path: Optional[Path] = None) -> Optional[dict]:
    """Force-fetch ``name`` from Scryfall, bypassing the local cache.

    Use when you need guaranteed-current oracle text — for example, before
    classifying a card whose effect depends on errata-prone wording.
    Mirrors ``forge_py.cards.refresh``; the two projects independently
    write to the same shared snapshot dir.

    ``path`` is the snapshot file to rewrite. It defaults to the file
    ``name`` slugs to; the store walk passes the file it actually read,
    so an alias file (a front-face or accent-folded name) is rewritten
    in place instead of its full-name sibling."""
    if not name:
        return None
    target = path if path is not None else _cache_path(name)
    url = f"{SCRYFALL_BASE}/cards/named?{urllib.parse.urlencode({'exact': name})}"
    try:
        time.sleep(REQUEST_SLEEP_SEC)
        data = _http_get_json(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            # Scryfall disowned the name (card deleted or renamed). This
            # function's contract is guaranteed-current data, so BOTH stale
            # layers go: negative-memo the name (mirrors lookup_card's own
            # 404 handling) AND remove the disk snapshot. Keeping the
            # snapshot would let lookup_card — this process or the next —
            # keep resurrecting data Scryfall says doesn't exist, which is
            # exactly the staleness a refresh caller asked us to rule out.
            _memo_put(_memo_key(name), _LOOKUP_MISS)
            target.unlink(missing_ok=True)
            return None
        raise
    except _HARD_NETWORK_ERRORS as exc:
        # An explicit refresh always tries the network (it ignores the
        # cache-only window), but a failure here is the same outage the
        # plain lookups would hit: open the window for them.
        _note_network_failure(exc)
        raise
    reset_network_breaker()  # Scryfall answered: the outage is over.
    write_snapshot_text(target, json.dumps(data))
    # Keep the process memo coherent with the snapshot we just rewrote.
    _memo_put(_memo_key(name), data, target)
    return dict(data)  # top-level copy — see the memo contract note


def card_oracle_text(card: Optional[dict]) -> str:
    """All of a card's rules text: the top-level ``oracle_text`` and the
    text of every face.

    Scryfall keeps the text of transform, modal double-faced, split,
    adventure and flip cards in ``card_faces[].oracle_text`` and leaves
    the top-level field empty or absent, so a reader of the top-level
    field alone sees "" for both sides. Faces are joined with a line
    holding ``//``. A single-face card returns its text unchanged.
    """
    if not isinstance(card, dict):
        return ""
    parts: list[str] = []
    top = card.get("oracle_text")
    if isinstance(top, str) and top.strip():
        parts.append(top.strip())
    faces = card.get("card_faces")
    if isinstance(faces, list):
        for face in faces:
            text = face.get("oracle_text") if isinstance(face, dict) else None
            if isinstance(text, str) and text.strip() \
                    and text.strip() not in parts:
                parts.append(text.strip())
    return "\n//\n".join(parts)


def format_card_for_display(name: str) -> str:
    """Render a card from the cache as a plain-text reference block.

    Same shape as ``forge_py.cards.format_card_for_display`` so the
    two projects emit interchangeable card-reference output. Returns
    the empty string if the card can't be found locally.

    The format is intentionally plain-text — readable in CLI output,
    web panels, and LLM prompts identically. See
    [FUTURE_PLANS.md FP-009] for context: oracle text is
    authoritative, images are decorative.
    """
    card = lookup_card(name) if name else None
    if not card:
        return ""

    head_left = card.get("name") or name
    cost = card.get("mana_cost") or ""
    head = f"{head_left}   {cost}" if cost else head_left

    type_line = card.get("type_line") or ""
    pt = ""
    power = card.get("power")
    toughness = card.get("toughness")
    if power is not None and toughness is not None:
        pt = f"   {power}/{toughness}"

    oracle = (card.get("oracle_text") or "").rstrip()
    color_id = "".join(card.get("color_identity") or []) or "-"
    cmc = card.get("cmc")
    cmc_s = f"{cmc:g}" if isinstance(cmc, (int, float)) else "?"

    parts = [head, f"{type_line}{pt}", "----"]
    if oracle:
        parts.append(oracle)
    else:
        # Multi-face card: the cost, type and text live on the faces.
        parts.extend(_face_display_lines(card))
    parts.append("")
    parts.append(f"Color identity: {color_id}   CMC: {cmc_s}")
    return "\n".join(parts)


def _face_display_lines(card: dict) -> list[str]:
    """Display lines for each face of a multi-face card: name and cost,
    type and power/toughness, then the face's rules text."""
    lines: list[str] = []
    faces = card.get("card_faces")
    for face in faces if isinstance(faces, list) else []:
        if not isinstance(face, dict):
            continue
        if lines:
            lines.append("//")
        cost = face.get("mana_cost") or ""
        fname = face.get("name") or ""
        lines.append(f"{fname}   {cost}" if cost else fname)
        power, toughness = face.get("power"), face.get("toughness")
        pt = (f"   {power}/{toughness}"
              if power is not None and toughness is not None else "")
        lines.append(f"{face.get('type_line') or ''}{pt}")
        text = (face.get("oracle_text") or "").rstrip()
        if text:
            lines.append(text)
    return lines


def diff_oracle_text(name: str, candidate: str) -> Optional[dict]:
    """Compare cached oracle text for ``name`` against ``candidate``.

    Returns ``None`` if the card can't be found in the cache.
    Otherwise ``{"changed": bool, "before": str, "after": str}``.
    Use the freshly-fetched text as ``candidate`` to detect errata.
    """
    cached = lookup_card(name)
    if cached is None:
        return None
    # All faces: a double-faced card's top-level oracle_text is empty.
    before = card_oracle_text(cached)
    after = (candidate or "").strip()
    return {"changed": before != after, "before": before, "after": after}


# --- Process-level lookup memo (OPTIMIZATION_AUDIT 2026-07-25, P1) ---------
#
# Before this memo every ``lookup_card`` call re-stat'ed, re-read, and
# re-parsed the snapshot JSON (~197 us warm), and a 404 cost a
# rate-limit sleep plus a live HTTP round-trip on EVERY call, forever.
# Keyed on (current CACHE_DIR, folded name) because tests monkeypatch
# ``CACHE_DIR`` per test; the autouse conftest fixture clears the memo
# between tests.
#
# COPY CONTRACT: the memo holds the parsed snapshot dicts, but callers
# never see them — ``lookup_card`` / ``refresh_card`` return a fresh
# TOP-LEVEL ``dict(...)`` copy per call, so mutating a returned dict's
# keys cannot poison the process-wide cache. The copy is shallow (a
# deep copy would tax every call for a hazard no caller exhibits), so
# NESTED values — ``color_identity`` lists, ``prices``/``legalities``
# dicts — are still the cached objects: treat those as READ-ONLY.
#
# FRESHNESS: the memo is not for the life of the process. A web app or
# a long sim run holds one process for hours while other tools (the
# bulk refresh, forge_py, a second session) rewrite snapshot files.
#   - A remembered card carries its snapshot file's ``st_mtime_ns``. At
#     most once per ``_MEMO_RESTAT_SEC`` the file is stat'ed again; a
#     different mtime (or no file) drops the entry and the snapshot is
#     read again.
#   - A remembered 404 expires after ``_MEMO_MISS_TTL_SEC``, so a card
#     printed (or a typo'd snapshot added) since is found without a
#     restart.
_LOOKUP_MEMO: dict = {}
_LOOKUP_MEMO_MAX = 8192
#: Seconds between re-stats of a remembered card's snapshot file.
_MEMO_RESTAT_SEC = 60.0
#: Seconds a remembered 404 stays remembered.
_MEMO_MISS_TTL_SEC = 15 * 60.0
#: Negative-cache sentinel: Scryfall answered 404 for this name. Never
#: written to disk, and forgotten after ``_MEMO_MISS_TTL_SEC``, on the
#: next process start, or on clear_lookup_memo.
_LOOKUP_MISS = object()


def _monotonic() -> float:
    """Clock for the memo and the network breaker. One seam so tests
    can move time without sleeping."""
    return time.monotonic()


def clear_lookup_memo() -> None:
    """Drop every memoized lookup (positive and negative)."""
    _LOOKUP_MEMO.clear()


def _memo_key(name: str) -> tuple:
    return (str(CACHE_DIR), name.strip().lower())


def _snapshot_mtime_ns(path: Optional[Path]) -> Optional[int]:
    """``st_mtime_ns`` of a snapshot file, ``None`` when there is none."""
    if path is None:
        return None
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _memo_put(
    key: tuple, value, path: Optional[Path] = None,
    mtime_ns: Optional[int] = None,
) -> None:
    """Remember ``value`` (a card dict or ``_LOOKUP_MISS``) for ``key``.
    ``path`` is the snapshot file a card came from or was written to;
    its mtime is stored with the card (see FRESHNESS above). A caller
    that already stat'ed the file passes ``mtime_ns`` instead."""
    if len(_LOOKUP_MEMO) >= _LOOKUP_MEMO_MAX:
        # Whole-clear on overflow: dumb but deterministic, and 8k
        # entries outlasts any real deck-build or web session.
        _LOOKUP_MEMO.clear()
    if value is _LOOKUP_MISS:
        mtime_ns = None
    elif mtime_ns is None:
        mtime_ns = _snapshot_mtime_ns(path)
    _LOOKUP_MEMO[key] = (value, mtime_ns, _monotonic())


def _memo_get(key: tuple, cache_path: Path):
    """The remembered value for ``key`` (a card dict or
    ``_LOOKUP_MISS``), or ``None`` when nothing usable is remembered.
    Applies the FRESHNESS rules; a stale entry is dropped."""
    entry = _LOOKUP_MEMO.get(key)
    if entry is None:
        return None
    value, mtime_ns, checked_at = entry
    age = _monotonic() - checked_at
    if value is _LOOKUP_MISS:
        if age < _MEMO_MISS_TTL_SEC:
            return value
        _LOOKUP_MEMO.pop(key, None)
        return None
    if age < _MEMO_RESTAT_SEC:
        return value
    current = _snapshot_mtime_ns(cache_path)
    if current is not None and current == mtime_ns:
        _LOOKUP_MEMO[key] = (value, mtime_ns, _monotonic())
        return value
    _LOOKUP_MEMO.pop(key, None)
    return None


# --- Network breaker ---------------------------------------------------
#
# One Scryfall outage used to cost a connect timeout (20 s) PER CARD PER
# CALLER: every lookup of an unsnapshotted card tried the network again.
# After a hard failure (no connection, timeout: the server never
# answered) the plain lookups go cache-only for ``_OFFLINE_WINDOW_SEC``.
# An HTTP error status is not a hard failure: the server answered.

#: Seconds lookups stay cache-only after a hard network failure.
_OFFLINE_WINDOW_SEC = 60.0
#: ``_monotonic()`` time until which lookups are cache-only; 0 = closed.
_offline_until = 0.0
#: Failures that mean "Scryfall could not be reached". ``HTTPError`` is a
#: ``URLError`` subclass and must be caught BEFORE this tuple.
_HARD_NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError)


def network_breaker_open() -> bool:
    """True while lookups are cache-only after a hard network failure."""
    return _monotonic() < _offline_until


def reset_network_breaker() -> None:
    """End the cache-only window now (tests; after a successful fetch)."""
    global _offline_until
    _offline_until = 0.0


def _note_network_failure(exc: BaseException) -> None:
    """Open the cache-only window. Says so once per window."""
    global _offline_until
    was_open = network_breaker_open()
    _offline_until = _monotonic() + _OFFLINE_WINDOW_SEC
    if not was_open:
        print(
            f"[scryfall] network failure ({type(exc).__name__}); using "
            f"cached cards only for {_OFFLINE_WINDOW_SEC:g} s.",
            file=sys.stderr, flush=True,
        )


_REPLACE_ATTEMPTS = 5
_REPLACE_RETRY_SEC = 0.02


def write_snapshot_text(path: Path, text: str) -> None:
    """Write one snapshot file atomically: a temp file in the same
    directory, then ``os.replace``. A reader (this process, forge_py, a
    second session) sees the old file or the new one, never half of
    one; a crash mid-write leaves the old file. No fsync: a snapshot is
    a cache and can be fetched again.

    The temp name ends in ``.tmp`` so the ``*.json`` walks never see it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                # Windows: another process has the target open. Brief.
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_REPLACE_RETRY_SEC)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def lookup_card(
    name: str, cache: bool = True, cache_only: bool = False,
    force_network: bool = False,
) -> Optional[dict]:
    """Look up `name` via Scryfall's exact-named endpoint. Caches successful
    responses to ``oracle_snapshots/<slug>.json``. Returns None on 404.

    ``cache_only=True`` never touches the network — returns the memoized
    or disk-snapshotted card, or None on a miss (mirrors
    ``lookup_card_prints``). Callers use it as an offline circuit
    breaker: after one network failure, drain the remaining cards from
    cache instead of eating a connect-timeout per card. A cache-only
    miss is NOT negatively memoized — it means "not snapshotted yet",
    never "doesn't exist", so a later networked call must still fetch.

    After a hard network failure (no connection or a timeout; the
    failing call still raises) every call behaves as ``cache_only`` for
    ``_OFFLINE_WINDOW_SEC``: see the network breaker above.
    ``force_network=True`` ignores that window (an explicit refresh).
    """
    if not name:
        return None
    key = _memo_key(name)
    cache_path = _cache_path(name)
    if cache:
        hit = _memo_get(key, cache_path)
        if hit is _LOOKUP_MISS:
            return None
        if hit is not None:
            return dict(hit)  # top-level copy — see the memo contract note
    if cache and cache_path.exists():
        # The mtime is read BEFORE the content: if the file is replaced
        # in between, the next re-stat sees a newer mtime and reads again.
        mtime_ns = _snapshot_mtime_ns(cache_path)
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass  # Re-fetch on corruption.
        else:
            _memo_put(key, data, cache_path, mtime_ns=mtime_ns)
            return dict(data)
    if cache_only:
        return None
    if not force_network and network_breaker_open():
        return None  # cache-only window: not a 404, so not remembered
    url = f"{SCRYFALL_BASE}/cards/named?{urllib.parse.urlencode({'exact': name})}"
    try:
        time.sleep(REQUEST_SLEEP_SEC)
        data = _http_get_json(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            if cache:
                # Negative cache: without this an unresolvable name costs
                # sleep + HTTP on every future call in this process.
                _memo_put(key, _LOOKUP_MISS)
            return None
        raise
    except _HARD_NETWORK_ERRORS as exc:
        _note_network_failure(exc)
        raise
    reset_network_breaker()  # Scryfall answered: the outage is over.
    if cache:
        write_snapshot_text(cache_path, json.dumps(data))
        _memo_put(key, data, cache_path)
        return dict(data)  # top-level copy — see the memo contract note
    return data


# --- All-printings lookup (cheaper-printing savings feature) -----------

# Page cap for the paginated /cards/search?unique=prints walk. Scryfall
# pages hold 175 cards; even Counterspell/Lightning Bolt-class reprint
# champions fit in 2-3 pages, so 4 pages (~700 printings) is a safety
# valve against pathological pagination loops, not a realistic limit.
_PRINTS_PAGE_CAP = 4

#: Days a cached printings list is served before it is fetched again.
#: Printing prices move daily; before this the list never expired, so a
#: months-old cheapest price was served as current.
PRINTS_TTL_DAYS = 7.0


def _prints_record_age_days(cache_path: Path, data: object) -> Optional[float]:
    """Age in days of one printings record: from the ``fetched_at`` time
    stored in the file, else (files written before that field existed)
    the file's mtime. ``None`` when neither can be read."""
    fetched = data.get("fetched_at") if isinstance(data, dict) else None
    if not isinstance(fetched, (int, float)) or isinstance(fetched, bool):
        try:
            fetched = cache_path.stat().st_mtime
        except OSError:
            return None
    return max(0.0, (time.time() - float(fetched)) / 86400.0)


def prints_cache_age_days(name: str) -> Optional[float]:
    """Age in days of ``name``'s cached printings list, or ``None`` when
    there is none. This is the age of the PRICES in that list; the
    oracle snapshot of the same card has its own, unrelated age."""
    if not name:
        return None
    cache_path = _prints_cache_path(name)
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(
            data.get("printings"), list):
        return None
    return _prints_record_age_days(cache_path, data)


def _trim_printing(card: dict) -> dict:
    """Project one Scryfall card object down to the fields the
    cheaper-printing feature needs.

    Full card objects are ~4-8KB each and a heavily reprinted card has
    100+ printings — caching them verbatim would balloon the snapshot
    dir by orders of magnitude for fields (oracle text, image URIs,
    rulings links) that are identical across printings or unused here.
    The trimmed shape keeps the cache small AND acts as documentation
    of what downstream pricing code may rely on."""
    prices = card.get("prices") or {}
    legalities = card.get("legalities") or {}
    return {
        "set": card.get("set"),
        "set_name": card.get("set_name"),
        # set_type distinguishes "memorabilia" (gold-border World
        # Championship decks, oversized promos) which are not legal
        # game pieces — the pricing layer excludes them.
        "set_type": card.get("set_type"),
        "collector_number": card.get("collector_number"),
        "border_color": card.get("border_color"),
        "oversized": bool(card.get("oversized")),
        # digital=True printings (MTGO/Arena) can't be sleeved in a
        # paper Commander deck; kept so cached data filters correctly
        # even though the fetch query already excludes most of them.
        "digital": bool(card.get("digital")),
        "prices": {
            k: prices.get(k) for k in ("usd", "usd_foil", "usd_etched")
        },
        # Only the commander legality matters to this project; storing
        # the full 20+-format map would be dead weight in every file.
        "legalities": {"commander": legalities.get("commander")},
    }


def lookup_card_prints(
    name: str, cache: bool = True, cache_only: bool = False,
) -> Optional[list[dict]]:
    """Fetch ALL printings of ``name`` (trimmed to pricing-relevant
    fields — see ``_trim_printing``), cached one file per card under
    ``PRINTS_CACHE_DIR``.

    The oracle snapshots (``lookup_card``) carry exactly ONE printing
    per name (Scryfall's /cards/named default), so printing-price
    comparisons need this separate lazily-populated cache.

    - ``cache_only=True`` never touches the network — returns the
      cached list (of ANY age) or None. Callers use this as an offline
      circuit breaker: after one network failure, drain the remaining
      cards from cache instead of eating a connect-timeout per card.
    - A cached list older than ``PRINTS_TTL_DAYS`` is fetched again.
      When that fetch fails the error propagates like any other; the
      caller's ``cache_only=True`` retry then returns the old list, and
      ``prints_cache_age_days`` says how old it is.
    - Returns None on 404 (unknown card) or a cache-only miss.
    - Network errors (URLError, timeouts, 5xx) PROPAGATE — unlike the
      404 case they mean "unknown right now", not "doesn't exist", and
      the caller needs to tell the two apart to degrade gracefully.
    """
    if not name:
        return None
    cache_path = _prints_cache_path(name)
    if (cache or cache_only) and cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            cached = data.get("printings") if isinstance(data, dict) else None
            if isinstance(cached, list):
                age = _prints_record_age_days(cache_path, data)
                if cache_only or (age is not None and age < PRINTS_TTL_DAYS):
                    return cached
        except (OSError, ValueError):
            pass  # Re-fetch on corruption (mirrors lookup_card).
    if cache_only:
        return None
    # Exact-name search across all printings. ``game:paper`` drops
    # digital-only printings server-side (they can't be bought for a
    # paper deck and their usd prices are null anyway), shrinking the
    # page walk for heavily reprinted cards.
    query = urllib.parse.urlencode({
        "q": f'!"{name}" game:paper',
        "unique": "prints",
        "order": "released",
    })
    url: Optional[str] = f"{SCRYFALL_BASE}/cards/search?{query}"
    printings: list[dict] = []
    pages = 0
    try:
        while url and pages < _PRINTS_PAGE_CAP:
            time.sleep(REQUEST_SLEEP_SEC)  # Scryfall politeness floor.
            data = _http_get_json(url)
            printings.extend(
                _trim_printing(c)
                for c in data.get("data", [])
                if isinstance(c, dict)
            )
            url = data.get("next_page") if data.get("has_more") else None
            pages += 1
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None  # Card name doesn't exist — a real answer.
        raise  # 5xx/429 → caller's offline/backoff handling.
    if cache and printings:  # an empty list is never stored as data
        # Store under a "printings" key (not a bare list) so the file
        # format can grow metadata without breaking old readers.
        # ``fetched_at`` is what the TTL and the reported price age read.
        write_snapshot_text(cache_path, json.dumps({
            "name": name, "printings": printings,
            "fetched_at": time.time(),
        }))
    return printings


def normalize_color_identity(colors: list[str]) -> str:
    """Render Scryfall's color identity list as a WUBRG-ordered string."""
    if not colors:
        return ""  # Colorless commanders are valid and produce ''.
    seen = set(c.upper() for c in colors if isinstance(c, str))
    return "".join(c for c in _WUBRG if c in seen)


def _read_dck(path) -> str:
    """The one tolerant .dck reader (R3 W-04, 2026-09-03): a cp1252 byte
    in a deck used to raise UnicodeDecodeError out of the dashboard."""
    from .dck_utils import read_deck_text
    return read_deck_text(path)


def _parse_commander_names_from_dck(dck_path: Path) -> list[str]:
    """Extract commander names from a Forge .dck file's [Commander] section.

    Forge supports partner / Background / Signature Spell, so multiple names
    are valid. Strips set/CN suffixes (`Atraxa|CMM|1` → `Atraxa`).

    Thin wrapper over ``dck_utils.section_card_names``."""
    if not dck_path.exists():
        return []
    text = _read_dck(dck_path)
    return dck_utils.section_card_names(text, "Commander")


def color_identity_for_commander(dck_path: Path) -> str:
    """Resolve the union color identity of all commanders in a .dck file.

    For partner pairs, both color identities merge (WUBRG-ordered). Returns
    `""` for colorless commanders or when no commanders are listed."""
    names = _parse_commander_names_from_dck(dck_path)
    if not names:
        return ""
    union: set[str] = set()
    for name in names:
        card = lookup_card(name)
        if card is None:
            continue
        ci = card.get("color_identity") or []
        union.update(c.upper() for c in ci if isinstance(c, str))
    return "".join(c for c in _WUBRG if c in union)


if __name__ == "__main__":
    # Smoke entry point: `python -m commander_builder.scryfall_client <card>`
    import sys
    if len(sys.argv) < 2:
        print("Usage: scryfall_client.py <card-name>")
        sys.exit(2)
    card = lookup_card(" ".join(sys.argv[1:]))
    if card is None:
        print("Not found.")
        sys.exit(1)
    print(json.dumps({
        "name": card.get("name"),
        "color_identity": normalize_color_identity(card.get("color_identity") or []),
        "type_line": card.get("type_line"),
        "cmc": card.get("cmc"),
    }, indent=2))
