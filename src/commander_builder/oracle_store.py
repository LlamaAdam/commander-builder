"""Oracle-text-first card-reference store (FP-009).

A thin public surface over the substrate that already exists in
``scryfall_client`` — the per-card snapshot cache at
``mtg_cards/oracle_snapshots/<slug>.json``. This module deliberately does
**not** introduce a second datastore; it leans on the Scryfall client and
adds the three pieces FP-009 was missing:

  1. **Presentation helper** — ``card_reference(name)`` (a stable public
     alias for ``scryfall_client.format_card_for_display``) renders a
     card to the plain-text block used identically in CLI output, web
     panels, and LLM prompts. Oracle text is authoritative; images are
     decorative.
  2. **Errata-diff tooling** — ``check_errata(name)`` compares the cached
     snapshot's oracle text against a fresh (un-cached) Scryfall fetch and
     reports whether WotC re-worded the card since we last snapshotted it.
  3. **Bulk-refresh CLI** — ``bulk_refresh(...)`` / ``main()`` walk a set
     of cards (a deck, an explicit list, or the whole snapshot store),
     report drift, and optionally rewrite stale snapshots
     (``commander-oracle-refresh``).
  4. **Bulk-data snapshot path** — ``--from-bulk`` populates snapshots
     from Scryfall's ``oracle_cards`` bulk export: one ~150MB
     rate-limit-exempt GET instead of one request per card. Built for
     the cold-store case (11,721 missing snapshots) where the per-card
     path is both slow and 429-prone.

Network calls go through ``scryfall_client`` functions so they're easy to
stub in tests; nothing here talks to Scryfall directly.
"""
from __future__ import annotations

import gzip
import http.client
import json
import os
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from typing import Callable, Iterator, Optional

from . import scryfall_client

# Re-export the presentation helper under a stable, intention-revealing
# name. Callers wanting "render this card for a human/LLM" use this; they
# shouldn't need to know it lives in scryfall_client.
from .scryfall_client import format_card_for_display as card_reference  # noqa: F401


def iter_cached_snapshots() -> Iterator[tuple[Path, Optional[dict]]]:
    """Yield ``(path, data)`` for every snapshot file in the store, in
    path order. ``data`` is the parsed card object, or ``None`` when the
    file is unreadable, is not JSON, or holds JSON that is not an
    object. The walk is by FILE, so alias files (a front-face name, an
    accent-folded name) are each yielded in their own right."""
    cache_dir = scryfall_client.CACHE_DIR
    if not cache_dir.exists():
        return
    for path in sorted(cache_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        yield path, data if isinstance(data, dict) else None


def iter_cached_names() -> Iterator[str]:
    """Yield the canonical card name of every snapshot in the store.

    Reads each ``oracle_snapshots/*.json`` and yields its ``name`` field
    (falling back to the file stem). Corrupt / unreadable snapshots are
    skipped silently — a single bad file shouldn't abort a bulk pass.
    """
    for path, data in iter_cached_snapshots():
        if data is None:
            continue
        yield data.get("name") or path.stem


def query_name_for_snapshot(path: Path, data: Optional[dict]) -> str:
    """The card name to ask Scryfall for when checking the snapshot at
    ``path``: the name that file is stored under.

    A file's ``name`` field is the card's full name, but the file may be
    an alias: ``esika_god_of_the_tree.json`` holds "Esika, God of the
    Tree // The Prismatic Bridge", and an art card "X // X" may sit at
    ``x.json``. Asking for the ``name`` field would check (and rewrite)
    the full-name sibling instead of this file. Among the full name,
    each half of an "A // B" name, each face name, and the
    accent-folded form of each, the first whose slug equals the file
    stem is used. With no match the ``name`` field (else the stem) is
    returned.
    """
    stem = Path(path).stem
    if not isinstance(data, dict):
        return stem
    name = data.get("name")
    candidates: list[str] = []
    if isinstance(name, str) and name.strip():
        candidates.append(name)
        if " // " in name:
            candidates.extend(name.split(" // "))
    for face in data.get("card_faces") or []:
        fname = face.get("name") if isinstance(face, dict) else None
        if isinstance(fname, str) and fname.strip():
            candidates.append(fname)
    for cand in candidates + [_fold_name(c) for c in candidates]:
        if scryfall_client._slug(cand) == stem:
            return cand
    return candidates[0] if candidates else stem


def snapshot_age_days(name: str, path: Optional[Path] = None) -> Optional[float]:
    """Age in days of ``name``'s cached snapshot, or ``None`` if uncached.
    ``path`` names the snapshot file directly (the store walk)."""
    if path is None:
        path = scryfall_client._cache_path(name)
    if not path.exists():
        return None
    return (time.time() - path.stat().st_mtime) / 86400.0


def names_from_deck(deck_path: Path) -> list[str]:
    """Distinct card names (Commander + Main) from a ``.dck`` file, in
    first-seen order. Reuses the library analyzer's line parser so the
    ``|SET|CN`` suffix is handled consistently."""
    from .deck_library_analyzer import iter_deck_cards

    from .dck_utils import read_deck_text

    text = read_deck_text(Path(deck_path))  # tolerant (R4-FU B-02 sweep)
    seen: set[str] = set()
    out: list[str] = []
    for _qty, name in iter_deck_cards(text):
        key = name.lower()
        if key not in seen:
            seen.add(key)
            out.append(name)
    return out


def _commander_legality(card: dict) -> Optional[str]:
    legal = card.get("legalities")
    value = legal.get("commander") if isinstance(legal, dict) else None
    return value if isinstance(value, str) else None


def _layout(card: dict) -> str:
    return str(card.get("layout") or "").strip().lower()


def check_errata(name: str, path: Optional[Path] = None) -> dict:
    """Compare a cached snapshot against current Scryfall.

    ``path`` is the snapshot file to compare; it defaults to the file
    ``name`` slugs to. Returns a dict with ``status`` one of:
      - ``"not_cached"`` — no snapshot to compare against.
      - ``"corrupt"``    — snapshot exists but won't parse, or is not a
        JSON object.
      - ``"upstream_404"`` — Scryfall ANSWERED and no longer resolves
        the name. Never used for a failed request.
      - ``"ok"``         — compared; ``changed`` says whether it drifted.
    On ``ok`` the dict also carries ``before`` / ``after`` rules text
    (every face), and ``text_changed`` / ``layout_changed`` /
    ``legality_changed`` say why ``changed`` is set.

    Never raises for the missing/corrupt/404 cases — they're data. A
    request that fails (no connection, timeout, HTTP error other than
    404) RAISES: "could not ask" must never read as "Scryfall says the
    card is gone". The request ignores the cache-only window that a
    recent network failure opens, for the same reason.
    """
    if path is None:
        path = scryfall_client._cache_path(name)
    if not path.exists():
        return {"name": name, "status": "not_cached", "changed": False}
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"name": name, "status": "corrupt", "changed": False}
    if not isinstance(cached, dict):
        return {"name": name, "status": "corrupt", "changed": False}

    # Every face: a double-faced card's top-level oracle_text is empty.
    before = scryfall_client.card_oracle_text(cached)
    # cache=False fetches fresh AND does not overwrite the snapshot — so a
    # read-only errata check never mutates the store. force_network: a
    # None from here is a real 404, not "the breaker is open".
    current = scryfall_client.lookup_card(
        name, cache=False, force_network=True)
    if current is None:
        return {"name": name, "status": "upstream_404", "changed": False,
                "before": before}
    after = scryfall_client.card_oracle_text(current)
    # A stored token / art card under a real card's name must be replaced
    # even when the text happens to match (Ornithopter and its token both
    # read "Flying"), so a layout mismatch counts as drift too.
    cached_layout, current_layout = _layout(cached), _layout(current)
    layout_changed = bool(cached_layout and current_layout
                          and cached_layout != current_layout)
    # A short record (the old seven-field shape: no layout, legalities or
    # power) cannot answer legality or commander questions, so it is
    # replaced by the full card when Scryfall returns one.
    short_record = "layout" not in cached and bool(current.get("layout"))
    # A card banned (or unbanned) with unchanged text must be refreshed:
    # the legality check reads this snapshot. Prices are NOT compared;
    # they move daily and would rewrite nearly every file.
    legal_before = _commander_legality(cached)
    legal_after = _commander_legality(current)
    legality_changed = (legal_after is not None
                        and legal_before != legal_after)
    text_changed = before != after
    res = {"name": name, "status": "ok",
           "changed": (text_changed or layout_changed or short_record
                       or legality_changed),
           "before": before, "after": after,
           "text_changed": text_changed,
           "layout_changed": layout_changed,
           "legality_changed": legality_changed}
    if legality_changed:
        res["legality_before"] = legal_before
        res["legality_after"] = legal_after
    return res


# --- Per-card retry (house pattern, PRs #40/#41) ---------------------------
#
# Scryfall rate-limits with 429 + Retry-After. Before 2026-07 the per-card
# network path here had NO backoff, so a long `--all --write` run died
# mid-pass on the first 429 (urllib.error.HTTPError killed the loop).
# Mirrors archidekt_client._get_json_with_retry / edhrec_client's
# _http_get_text_with_retry: Retry-After honored and clamped, else
# exponential backoff, one stderr line per retry, bounded budget.

#: Retry budget for rate-limited / transient-5xx per-card requests.
MAX_RETRIES = 3
RETRY_BASE_DELAY_SEC = 1.0

# Same transient set as edhrec/archidekt: 429 is rate-limiting (honor
# Retry-After), 5xx is server-side weather. Other 4xx (404, 400, 403)
# are deterministic — retrying can't help, raise immediately.
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


def _call_with_retry(
    fn: Callable[[], dict],
    label: str,
    *,
    max_retries: int = MAX_RETRIES,
    base_delay: float = RETRY_BASE_DELAY_SEC,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Call ``fn()`` with backoff on 429/5xx ``HTTPError``.

    ``sleep`` is an injection seam so tests assert the backoff schedule
    without real waiting. Non-retryable HTTPErrors (404 etc.) and
    network-level failures (URLError/OSError) propagate immediately —
    stacking sleeps onto a dead network or a deterministic 4xx only
    multiplies failure latency. Raises the last HTTPError once the
    budget is exhausted; the caller owns degrade-don't-die.
    """
    from .edhrec_client import MAX_RETRY_AFTER_SEC, _parse_retry_after

    last_exc: Optional[urllib.error.HTTPError] = None
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except urllib.error.HTTPError as exc:
            if exc.code not in _RETRYABLE_HTTP_CODES:
                raise
            last_exc = exc
        if attempt >= max_retries:
            break
        # Prefer the server's own backoff hint over our exp curve.
        hdrs = getattr(last_exc, "headers", None)
        hint = _parse_retry_after(
            hdrs.get("Retry-After") if hdrs is not None else None)
        delay = (min(hint, MAX_RETRY_AFTER_SEC) if hint is not None
                 else base_delay * (2 ** attempt))
        print(
            f"[oracle] retry {attempt + 1}/{max_retries} for {label!r} "
            f"after HTTP {last_exc.code}, sleeping {delay:.1f}s",
            file=sys.stderr, flush=True,
        )
        sleep(delay)
    assert last_exc is not None  # the loop only exits via return or here
    raise last_exc


#: A run stops after this many network failures in a row: the network
#: is down, and each further card would only cost another timeout.
MAX_CONSECUTIVE_NETWORK_ERRORS = 3

_ERROR_STATUSES = ("not_cached", "corrupt", "upstream_404",
                   "http_error", "network_error")


def refresh_marker_path() -> Path:
    """File recording the last FULL refresh of the snapshot store. It
    sits beside the snapshot directory, not in it, so the ``*.json``
    walks never read it."""
    return scryfall_client.CACHE_DIR.parent / "oracle_last_refresh.json"


def write_refresh_marker(mode: str, cards: int) -> None:
    """Record that the whole store was refreshed now. ``doctor`` reads
    this instead of file mtimes, which one newly cached card resets.
    Best effort: a failed write is reported and otherwise ignored."""
    try:
        scryfall_client.write_snapshot_text(refresh_marker_path(), json.dumps({
            "refreshed_at": time.time(),
            "refreshed_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                              time.gmtime()),
            "mode": mode, "cards": int(cards),
        }))
    except OSError as exc:
        print(f"[oracle] could not write the refresh marker: "
              f"{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


def read_refresh_marker_age_days() -> Optional[float]:
    """Days since the last full refresh, or ``None`` when no readable
    marker exists (a store last refreshed before markers were written)."""
    try:
        data = json.loads(refresh_marker_path().read_text(encoding="utf-8"))
        at = data.get("refreshed_at") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return None
    return max(0.0, (time.time() - float(at)) / 86400.0)


def _check_one(name: str, path: Path, sleep: Callable[[float], None]) -> dict:
    """``check_errata`` with the 429/5xx backoff; a request that still
    fails becomes an ``http_error`` / ``network_error`` result."""
    try:
        return _call_with_retry(
            lambda: check_errata(name, path), name, sleep=sleep)
    except urllib.error.HTTPError as exc:
        # Retry budget exhausted (or a non-retryable code other than
        # the 404 check_errata already maps to upstream_404). Degrade
        # loudly and move on — do NOT kill the run.
        print(
            f"[oracle] giving up on {name!r}: HTTP {exc.code} "
            f"persisted past {MAX_RETRIES} retries - continuing "
            f"with the next card",
            file=sys.stderr, flush=True,
        )
        return {"name": name, "status": "http_error", "changed": False,
                "error": f"HTTP {exc.code}"}
    except (OSError, http.client.HTTPException) as exc:
        # Network-level failure below HTTP: DNS blip, connection
        # reset, TLS hiccup (URLError is an OSError subclass;
        # RemoteDisconnected is both). _call_with_retry deliberately
        # propagates these (no point backing off a dead network).
        print(
            f"[oracle] giving up on {name!r}: "
            f"{type(exc).__name__}: {exc} - continuing with the "
            f"next card",
            file=sys.stderr, flush=True,
        )
        return {"name": name, "status": "network_error", "changed": False,
                "error": f"{type(exc).__name__}: {exc}"}


def _rewrite_one(name: str, path: Path, res: dict,
                 sleep: Callable[[float], None]) -> bool:
    """Rewrite the snapshot at ``path``; record the outcome on ``res``.
    A rewrite that Scryfall answers with 404 is NOT a refresh."""
    default = path == scryfall_client._cache_path(name)
    try:
        card = _call_with_retry(
            lambda: (scryfall_client.refresh_card(name) if default
                     else scryfall_client.refresh_card(name, path=path))
            or {},
            name, sleep=sleep)
    except Exception as exc:  # noqa: BLE001
        res["refreshed"] = False
        res["error"] = f"{type(exc).__name__}: {exc}"
        return False
    if not card:
        res["refreshed"] = False
        res["error"] = "Scryfall returned no card on rewrite (404)"
        return False
    res["refreshed"] = True
    return True


def bulk_refresh(
    names: Optional[list[str]] = None,
    *,
    write: bool = False,
    stale_days: Optional[float] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """Check (and optionally rewrite) oracle snapshots for ``names``.

    ``names=None`` walks the entire snapshot store BY FILE: each file is
    checked under the name it is stored as and rewritten in place, so
    alias files (front-face and accent-folded names) are covered, and
    an unreadable file is reported as ``corrupt`` with its path.
    ``stale_days`` skips snapshots younger than that age (cheap
    incremental refresh). ``write=True`` rewrites the snapshot for any
    card whose text, layout or commander legality drifted; the default
    is a read-only report.

    Per-card network failures get the house 429/5xx backoff
    (``_call_with_retry``); a card that stays rate-limited past the
    retry budget degrades loudly (stderr line + ``status="http_error"``
    in its result) and the run CONTINUES with the next card — a long
    ``--all --write`` pass must never die mid-run to one 429.
    A network-level failure below HTTP (DNS blip, connection reset)
    gives ``status="network_error"`` and the run continues, but after
    ``MAX_CONSECUTIVE_NETWORK_ERRORS`` in a row the run STOPS: the
    remaining cards get ``status="not_checked"`` and the summary says
    ``stopped_early``. A failed request is never reported as
    ``upstream_404``.

    Returns a summary ``{checked, changed, refreshed, skipped, errors,
    not_checked, stopped_early, results}`` where ``results`` is the
    per-card ``check_errata`` dict (annotated with ``refreshed`` when
    written). Never raises.
    """
    whole_store = names is None
    if whole_store:
        targets = [(query_name_for_snapshot(path, data), path)
                   for path, data in iter_cached_snapshots()]
    else:
        targets = [(name, scryfall_client._cache_path(name))
                   for name in names]

    results: list[dict] = []
    changed = refreshed = errors = skipped = not_checked = 0
    network_run = 0
    stopped_early = False

    for name, path in targets:
        if stopped_early:
            results.append({"name": name, "status": "not_checked",
                            "changed": False})
            not_checked += 1
            continue
        if stale_days is not None:
            age = snapshot_age_days(name, path)
            if age is not None and age < stale_days:
                results.append({"name": name, "status": "skipped_fresh",
                                "changed": False, "age_days": round(age, 1)})
                skipped += 1
                continue

        res = _check_one(name, path, sleep)
        if whole_store:
            res["path"] = str(path)
        if res["status"] == "network_error":
            network_run += 1
            if network_run >= MAX_CONSECUTIVE_NETWORK_ERRORS:
                stopped_early = True
                print(
                    f"[oracle] {network_run} network failures in a row: "
                    f"stopping. The remaining cards were not checked.",
                    file=sys.stderr, flush=True,
                )
        else:
            network_run = 0
        if res["status"] in _ERROR_STATUSES:
            errors += 1
        if res.get("changed"):
            changed += 1
            if write and _rewrite_one(name, path, res, sleep):
                refreshed += 1
        results.append(res)

    if whole_store and write and not stopped_early and stale_days is None:
        write_refresh_marker("errata-all", len(targets))

    return {
        "checked": len(targets) - not_checked,
        "changed": changed,
        "refreshed": refreshed,
        "skipped": skipped,
        "errors": errors,
        "not_checked": not_checked,
        "stopped_early": stopped_early,
        "results": results,
    }


# --- Scryfall bulk-data snapshot path --------------------------------------
#
# One ~150MB GET replaces tens of thousands of per-card requests when the
# snapshot store is cold (the 2026-07 corpus-mining run found 11,721 cards
# with no snapshot; refreshing them one request at a time died on a 429).
# Per Scryfall's docs the bulk-data download_uri is served from CDN and is
# EXPLICITLY exempt from the per-request rate limits, so this path never
# needs the politeness sleep or the 429 backoff.

BULK_INDEX_URL = "https://api.scryfall.com/bulk-data"

#: A local bulk file younger than this is reused instead of re-downloaded
#: (Scryfall regenerates bulk exports daily; oracle text churns far more
#: slowly than that). ``--force-bulk`` overrides.
BULK_FRESH_DAYS = 7.0

# Both on-disk bulk formats: gzip-compressed JSONL (what Scryfall's index
# serves via ``jsonl_download_uri`` as of 2026-07) and the legacy plain
# JSON array (``download_uri``, kept as a fallback). Explicit per-format
# globs — a single ``oracle-cards-*.json*`` would also match stray
# ``.part`` temp files from a killed download.
_BULK_FILE_GLOBS = ("oracle-cards-*.jsonl.gz", "oracle-cards-*.json")

#: A ``*.part`` temp file older than this is an interrupted download
#: (the full ~150MB stream takes minutes, not hours) and gets cleaned
#: up on the next bulk-file scan. Younger ones are left alone — they
#: may belong to a download in progress in another process.
_PART_STALE_SEC = 6 * 3600.0


def bulk_data_dir() -> Path:
    """Directory the bulk oracle-cards file downloads into.

    Derived from ``scryfall_client.CACHE_DIR`` AT CALL TIME (tests
    monkeypatch that per test): a sibling ``bulk/`` next to the snapshot
    dir — ``mtg_cards/bulk/`` on the canonical layout, ``.cache/bulk/``
    on the fallback layout.
    """
    return scryfall_client.CACHE_DIR.parent / "bulk"


def find_fresh_bulk_file(max_age_days: float = BULK_FRESH_DAYS) -> Optional[Path]:
    """Newest local bulk file (``oracle-cards-*.jsonl.gz`` or the legacy
    ``oracle-cards-*.json``) younger than ``max_age_days``, or ``None``
    when there isn't one (missing dir, no files, all stale).

    Also sweeps stale ``*.part`` temp files left by interrupted
    downloads (older than ``_PART_STALE_SEC``) — they're never
    reusable, and letting them pile up in the bulk dir invites someone
    to mistake one for a real export."""
    d = bulk_data_dir()
    if not d.is_dir():
        return None
    now = time.time()
    for part in d.glob("*.part"):
        try:
            if now - part.stat().st_mtime > _PART_STALE_SEC:
                part.unlink()
        except OSError:
            pass  # another process may have grabbed/removed it; harmless
    best: Optional[Path] = None
    best_mtime = 0.0
    for pattern in _BULK_FILE_GLOBS:
        for p in d.glob(pattern):
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if mtime > best_mtime:
                best, best_mtime = p, mtime
    if best is None:
        return None
    age_days = (time.time() - best_mtime) / 86400.0
    return best if age_days < max_age_days else None


def _http_open_stream(url: str):
    """Open ``url`` for streaming reads (the ~150MB bulk GET). Injection
    seam — tests hand ``download_bulk_oracle`` a fake opener instead."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": scryfall_client.USER_AGENT,
                 "Accept": "application/json"},
    )
    return urllib.request.urlopen(req, timeout=300)


def download_bulk_oracle(
    *,
    force: bool = False,
    fetch_json: Optional[Callable[[str], dict]] = None,
    open_stream: Optional[Callable[[str], object]] = None,
) -> Path:
    """Ensure a local copy of Scryfall's ``oracle_cards`` bulk file and
    return its path.

    Reuses a fresh (< ``BULK_FRESH_DAYS`` days) local copy unless
    ``force``. Otherwise fetches the bulk-data index, picks the
    ``oracle_cards`` entry, and streams its payload to a dated filename
    under ``bulk_data_dir()`` via a ``.part`` temp file so a killed
    download never masquerades as a complete one.

    Index drift (observed live 2026-07-29): entries no longer carry
    ``download_uri``; the export is now published as gzip-compressed
    JSONL under ``jsonl_download_uri``. That's the primary format
    (saved as ``oracle-cards-YYYYMMDD.jsonl.gz``, kept compressed on
    disk); a plain-JSON ``download_uri`` is still honored as a fallback
    if Scryfall ever serves it again (``oracle-cards-YYYYMMDD.json``).
    Raises ``RuntimeError`` when the index carries no usable
    ``oracle_cards`` entry; network errors propagate.
    """
    if not force:
        fresh = find_fresh_bulk_file()
        if fresh is not None:
            print(
                f"[oracle-bulk] reusing {fresh} "
                f"(<{BULK_FRESH_DAYS:g} days old; --force-bulk to re-download)",
                file=sys.stderr, flush=True,
            )
            return fresh

    get = fetch_json or scryfall_client._http_get_json
    time.sleep(scryfall_client.REQUEST_SLEEP_SEC)  # index GET is rate-limited
    index = get(BULK_INDEX_URL)
    entry = next(
        (e for e in (index.get("data") or [])
         if isinstance(e, dict) and e.get("type") == "oracle_cards"),
        None,
    )
    uri: Optional[str] = None
    suffix = ""
    if entry is not None:
        if entry.get("jsonl_download_uri"):
            uri, suffix = entry["jsonl_download_uri"], ".jsonl.gz"
        elif entry.get("download_uri"):
            uri, suffix = entry["download_uri"], ".json"
    if uri is None:
        raise RuntimeError(
            "Scryfall bulk-data index has no usable oracle_cards entry "
            "(neither jsonl_download_uri nor download_uri)")

    dest_dir = bulk_data_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"oracle-cards-{time.strftime('%Y%m%d')}{suffix}"
    # Per-process temp name: two downloads at once must not write into
    # one file. Still ends in .part for the stale-temp sweep.
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.part")
    opener = open_stream or _http_open_stream
    print(
        f"[oracle-bulk] downloading {uri} -> {dest}",
        file=sys.stderr, flush=True,
    )
    with opener(uri) as resp, open(tmp, "wb") as out:
        shutil.copyfileobj(resp, out)
    tmp.replace(dest)
    return dest


class BulkFileCorruptError(RuntimeError):
    """A local bulk file failed to decompress or parse.

    ``find_fresh_bulk_file`` reuses any <``BULK_FRESH_DAYS``-day bulk
    file with no content validation, so a corrupt/truncated cached copy
    would otherwise surface as a raw ``gzip``/``json`` traceback on
    every run for a week (unless the operator knows ``--force-bulk``).
    A dedicated type lets the CLI quarantine the bad file and print a
    recovery hint instead.
    """


def _load_bulk_cards(bulk_path: Path) -> list[dict]:
    """Parse a local bulk file into a list of card dicts.

    Dispatches on extension: ``.jsonl.gz`` (Scryfall's current export —
    gzip-compressed, one card object per line; decompressed as a stream,
    never fully in memory as text) and ``.jsonl`` parse per line; anything
    else is the legacy plain JSON array. Non-dict entries and blank lines
    are dropped. Raises ``BulkFileCorruptError`` (a ``RuntimeError``)
    when the file won't decompress/parse or a plain file isn't an array.
    """
    p = Path(bulk_path)
    lower = p.name.lower()
    try:
        if lower.endswith(".jsonl.gz") or lower.endswith(".jsonl"):
            opener = gzip.open if lower.endswith(".gz") else open
            cards: list[dict] = []
            with opener(p, "rt", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        cards.append(obj)
            return cards
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
    except (ValueError, EOFError, OSError, zlib.error) as exc:
        # ValueError: bad JSON / UnicodeDecodeError; EOFError: truncated
        # gzip stream; OSError: gzip.BadGzipFile (bad magic) and read
        # errors; zlib.error: mid-stream decompression corruption.
        raise BulkFileCorruptError(
            f"failed to read bulk file {p}: "
            f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(data, list):
        raise BulkFileCorruptError(f"bulk file is not a JSON array: {bulk_path}")
    return [c for c in data if isinstance(c, dict)]


def _front_face_name(card: dict) -> Optional[str]:
    """Front-face name of a multi-face card, or ``None`` for single-face.

    Mirrors ``lookup_card``'s convention: Scryfall's exact-named endpoint
    resolves a face name to the FULL card object, and the snapshot lands
    under the slug of the name the caller asked for. Deck files name DFC /
    split / adventure cards by their front face, so bulk-written snapshots
    must be reachable under that slug too or front-face lookups miss.
    """
    faces = card.get("card_faces")
    if not isinstance(faces, list) or not faces:
        return None
    face = faces[0]
    fname = face.get("name") if isinstance(face, dict) else None
    return fname if isinstance(fname, str) and fname.strip() else None


def _fold_name(name: str) -> str:
    """Casefold + strip diacritics for bulk-index keys.

    Scryfall's ``/cards/named?exact=`` matches diacritic-insensitively
    (deck files say ``Lim-Dul's Vault``; the canonical name is
    ``Lim-Dûl's Vault``), so the bulk index must too or the bulk path
    silently misses cards the per-card API path would have found —
    caught against the live 2026-07-29 export."""
    folded = unicodedata.normalize("NFKD", name.strip().lower())
    return "".join(c for c in folded if not unicodedata.combining(c))


# Scryfall layouts that are never a card in a deck. Objects with these
# layouts share names with real cards in the oracle_cards export (the
# "Tarmogoyf" token copy, the "Storm Crow" token, art cards named
# "Brightglass Gearhulk // Brightglass Gearhulk", substitute "front
# cards" named "Inferno"), so indexing them lets a token or an art card
# be stored as the real card's snapshot.
NONPLAYABLE_LAYOUTS = frozenset({
    "token", "double_faced_token", "art_series", "emblem", "vanguard",
    "scheme", "planar", "front_card",
})


def _is_playable_card(card: object) -> bool:
    """True for a bulk object that can be a card in a deck: a dict whose
    ``layout`` is not in ``NONPLAYABLE_LAYOUTS``. An object with no
    layout at all is kept (older exports, partial objects)."""
    if not isinstance(card, dict):
        return False
    layout = card.get("layout")
    return not (isinstance(layout, str)
                and layout.strip().lower() in NONPLAYABLE_LAYOUTS)


def _bulk_name_index(cards: list) -> dict[str, dict]:
    """Index bulk card objects by folded name (``_fold_name``): full
    names AND individual face names, full names winning collisions (two
    passes) so a face name can never shadow a real card's canonical
    name. Tokens, art cards and the other ``NONPLAYABLE_LAYOUTS`` are
    left out entirely."""
    index: dict[str, dict] = {}
    playable = [c for c in cards if _is_playable_card(c)]
    for card in playable:
        name = card.get("name")
        if isinstance(name, str) and name.strip():
            index.setdefault(_fold_name(name), card)
    for card in playable:
        for face in (card.get("card_faces") or []):
            fname = face.get("name") if isinstance(face, dict) else None
            if isinstance(fname, str) and fname.strip():
                index.setdefault(_fold_name(fname), card)
    return index


def _everything_targets(cards: list) -> tuple[int, dict[Path, tuple[str, dict]]]:
    """Plan the ``everything=True`` writes: ``(card count, {snapshot
    path: (lookup name, card)})``.

    Each playable card goes under its full-name slug, the
    diacritic-folded form of that name ("Lim-Dul's Vault" for
    "Lim-Dûl's Vault"), its front-face name (deck files name DFC /
    split / adventure cards by the front face) and the folded front
    face. The passes run in that order and the first claim on a path
    wins, so a full name always beats a face alias: "Bind" stays the
    instant, not the front face of "Bind // Liberate".
    """
    playable = [
        c for c in cards
        if _is_playable_card(c)
        and isinstance(c.get("name"), str) and c["name"].strip()
    ]
    plan: dict[Path, tuple[str, dict]] = {}

    def _claim(alias: Optional[str], card: dict) -> None:
        if alias:
            plan.setdefault(scryfall_client._cache_path(alias), (alias, card))

    for card in playable:
        _claim(card["name"], card)
    for card in playable:
        _claim(_fold_name(card["name"]), card)
    for card in playable:
        front = _front_face_name(card)
        _claim(front, card)
        _claim(_fold_name(front) if front else None, card)
    return len(playable), plan


def find_nonplayable_snapshots(cache_dir: Optional[Path] = None) -> list[dict]:
    """List stored snapshots that hold a token, art card or other
    ``NONPLAYABLE_LAYOUTS`` object instead of a card.

    Read only: nothing is rewritten or deleted. Each entry is
    ``{"path": str, "name": str, "layout": str, "stored_as": str}``,
    sorted by path. Fix one with ``--name "<stored_as>" --from-bulk``
    (or delete the file): ``name`` is the object's own name ("X // X"
    for an art card), which the bulk data does not list as a card.
    Unreadable snapshots are skipped.
    """
    snap_dir = Path(cache_dir) if cache_dir is not None else scryfall_client.CACHE_DIR
    found: list[dict] = []
    if not snap_dir.is_dir():
        return found
    for path in sorted(snap_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and not _is_playable_card(data):
            found.append({
                "path": str(path),
                "name": str(data.get("name") or path.stem),
                "layout": str(data.get("layout")),
                # The name the file is stored under: what --name takes.
                "stored_as": query_name_for_snapshot(path, data),
            })
    return found


def write_snapshots_from_bulk(
    names: Optional[list[str]],
    *,
    bulk_path: Path,
    everything: bool = False,
) -> dict:
    """Write per-card oracle snapshots from a local bulk file.

    Each snapshot is the FULL Scryfall card object, byte-format-identical
    to what ``lookup_card`` writes from ``/cards/named`` — so every
    existing reader (``lookup_card``, ``card_reference``, forge_py's
    shared-dir contract) hits without change.

    - ``names``: target set; only these get written (case-insensitive,
      face names resolve to their full card). Missing names are reported,
      not fatal.
    - Tokens, art cards, emblems and the other ``NONPLAYABLE_LAYOUTS``
      are never written on either path.
    - ``everything=True``: ignore ``names`` and write ALL cards (~35k
      files) — each under its full-name slug, multi-face cards also under
      their front-face slug, and any name whose diacritic-folded form
      slugs differently (``Lim-Dûl's Vault`` → ``lim_dul_s_vault``) also
      under that folded slug — so deck-file names hit, exactly as they
      do on the ``names`` path (which writes under the requested name).

    Returns ``{"written": int, "missing": [str, ...], "targets": int}``.
    """
    cards = _load_bulk_cards(bulk_path)

    snap_dir = scryfall_client.CACHE_DIR
    snap_dir.mkdir(parents=True, exist_ok=True)

    def _write(lookup_name: str, card: dict) -> None:
        scryfall_client.write_snapshot_text(
            scryfall_client._cache_path(lookup_name), json.dumps(card))

    written = 0
    missing: list[str] = []
    if everything:
        targets, plan = _everything_targets(cards)
        for alias, card in plan.values():
            _write(alias, card)
            written += 1
    else:
        index = _bulk_name_index(cards)
        targets = len(names or [])
        for name in (names or []):
            card = index.get(_fold_name(name))
            if card is None:
                missing.append(name)
                continue
            _write(name, card)
            written += 1

    # Keep the process memo coherent: a name negative-memoized as a miss
    # earlier in this process now HAS a snapshot on disk.
    scryfall_client.clear_lookup_memo()
    return {"written": written, "missing": missing, "targets": targets}


def names_from_deck_dir(deck_dir: Path) -> list[str]:
    """Distinct card names across every ``.dck`` under ``deck_dir``, in
    first-seen order (case-insensitive dedupe, same as
    ``names_from_deck``)."""
    from .deck_library_analyzer import iter_deck_files

    seen: set[str] = set()
    out: list[str] = []
    for deck_file in iter_deck_files(Path(deck_dir)):
        for name in names_from_deck(deck_file):
            key = name.lower()
            if key not in seen:
                seen.add(key)
                out.append(name)
    return out


def _main_from_bulk(args, names: Optional[list[str]]) -> int:
    """CLI backend for ``--from-bulk``: ensure a local bulk file, resolve
    the target name set, write snapshots. ``names=None`` means --all
    (every card named in the deck dir) or --everything."""
    if names is None and not args.everything:
        # --all under --from-bulk targets the DECK DIR, not the snapshot
        # store: the whole point is populating snapshots for cards that
        # don't have one yet, which a store walk can never reach.
        #
        # Default = the FORGE deck dir (run_match.DECK_DIR), matching the
        # rest of the repo's CLI tooling (soak, curator, corpus_themes).
        # config_store.get_deck_dir() is the DESKTOP APP's library
        # (~/Documents/CommanderBuilder/decks) and defaulting to it sent
        # operators to "deck dir not found" on dev boxes (2026-07-29).
        deck_dir = args.deck_dir
        if deck_dir is None:
            from .run_match import DECK_DIR
            deck_dir = DECK_DIR
        if not Path(deck_dir).is_dir():
            print(f"ERROR: deck dir not found: {deck_dir}", flush=True)
            return 2
        names = names_from_deck_dir(Path(deck_dir))

    try:
        bulk_path = download_bulk_oracle(force=args.force_bulk)
    except Exception as exc:  # noqa: BLE001 — operator-facing CLI: one
        # clear line beats a traceback for "Scryfall is down" class errors.
        print(f"ERROR: bulk download failed: {type(exc).__name__}: {exc}",
              flush=True)
        return 2

    try:
        summary = write_snapshots_from_bulk(
            names, bulk_path=bulk_path,
            everything=bool(args.everything),
        )
    except BulkFileCorruptError as exc:
        # A corrupt/truncated cached bulk file would otherwise be reused
        # (and traceback) for BULK_FRESH_DAYS. Quarantine it so the next
        # run re-downloads, and tell the operator exactly that.
        moved = ""
        corrupt = bulk_path.with_name(bulk_path.name + ".corrupt")
        try:
            bulk_path.replace(corrupt)
            moved = f" (moved aside to {corrupt})"
        except OSError:
            pass
        print(f"ERROR: bulk file appears corrupt or truncated{moved}: "
              f"{exc}", flush=True)
        print("Re-run the command to download a fresh copy "
              "(or pass --force-bulk).", flush=True)
        return 2
    summary["bulk_file"] = str(bulk_path)
    if args.everything:
        # Only the whole-export write refreshes every stored card.
        write_refresh_marker("bulk-everything", summary["written"])

    if args.json:
        print(json.dumps(summary, indent=2))
        return 0

    print(f"Wrote {summary['written']} snapshot(s) from {bulk_path} "
          f"({summary['targets']} target(s), "
          f"{len(summary['missing'])} missing).")
    for name in summary["missing"]:
        print(f"  ? not in bulk data: {name}")
    return 0


def _main_list_nonplayable(args) -> int:
    """CLI backend for ``--list-nonplayable``: print the snapshots that
    hold a non-card object. Changes nothing."""
    found = find_nonplayable_snapshots()
    if args.json:
        print(json.dumps({"nonplayable": found}, indent=2))
        return 0
    print(f"{len(found)} snapshot(s) hold a token, art card or similar.")
    for row in found:
        print(f"  {row['layout']}: {row['name']} ({row['path']})")
        print(f'    fix: commander-oracle-refresh --name '
              f'"{row["stored_as"]}" --from-bulk')
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    """``commander-oracle-refresh`` — report (and optionally rewrite)
    oracle-snapshot drift for a deck, an explicit card list, or the whole
    store."""
    import argparse

    p = argparse.ArgumentParser(
        prog="commander-oracle-refresh",
        description=(
            "Detect oracle-text drift (WotC errata) between cached "
            "snapshots and current Scryfall, and optionally rewrite stale "
            "snapshots. Read-only by default - pass --write to persist."
        ),
    )
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--deck", type=Path, metavar="PATH",
                     help="Refresh the cards in this .dck file.")
    src.add_argument("--name", action="append", default=[], metavar="CARD",
                     help="Refresh a specific card. Repeatable.")
    src.add_argument("--all", action="store_true",
                     help="Default mode: walk the entire snapshot store "
                          "(slow; one Scryfall request per cached card). "
                          "With --from-bulk: every card named in the deck "
                          "dir (see --deck-dir).")
    src.add_argument("--list-nonplayable", action="store_true",
                     help="List stored snapshots that hold a token, art "
                          "card, emblem or similar instead of a card. "
                          "Read only: nothing is changed.")
    src.add_argument("--everything", action="store_true",
                     help="(--from-bulk only) Write a snapshot for EVERY "
                          "card in the bulk file (~35k files).")
    p.add_argument("--write", action="store_true",
                   help="Rewrite the snapshot for any drifted card "
                        "(default: report only). Implied by --from-bulk.")
    p.add_argument("--stale-days", type=float, default=None, metavar="N",
                   help="Skip snapshots younger than N days. Ignored "
                        "under --from-bulk, which always rewrites every "
                        "target from the bulk file (freshness there is "
                        "governed by the bulk file's own age; see "
                        "--force-bulk).")
    p.add_argument("--from-bulk", action="store_true",
                   help="Populate snapshots from Scryfall's oracle_cards "
                        "bulk export (ONE ~150MB rate-limit-exempt GET) "
                        "instead of one request per card. Always writes.")
    p.add_argument("--force-bulk", action="store_true",
                   help="Re-download the bulk file even if a fresh "
                        f"(<{BULK_FRESH_DAYS:g} days) local copy exists.")
    p.add_argument("--deck-dir", type=Path, default=None, metavar="DIR",
                   help="Deck directory for --from-bulk --all (default: "
                        "the Forge deck dir, "
                        "vendor/forge/userdata/decks/commander).")
    p.add_argument("--json", action="store_true",
                   help="Emit the summary as JSON.")
    args = p.parse_args(argv)

    if args.list_nonplayable:
        return _main_list_nonplayable(args)

    if args.everything and not args.from_bulk:
        print("ERROR: --everything requires --from-bulk", flush=True)
        return 2

    if args.deck is not None:
        if not args.deck.exists():
            print(f"ERROR: deck not found: {args.deck}", flush=True)
            return 2
        names: Optional[list[str]] = names_from_deck(args.deck)
    elif args.name:
        names = args.name
    else:  # --all / --everything
        names = None

    if args.from_bulk:
        return _main_from_bulk(args, names)

    summary = bulk_refresh(names, write=args.write, stale_days=args.stale_days)

    if args.json:
        print(json.dumps(summary, indent=2))
        return 1 if summary["stopped_early"] else 0

    verb = "rewrote" if args.write else "would rewrite"
    print(f"Checked {summary['checked']} card(s): "
          f"{summary['changed']} drifted, {verb} {summary['refreshed']}, "
          f"{summary['skipped']} skipped (fresh), {summary['errors']} error(s).")
    for res in summary["results"]:
        where = f" ({res['path']})" if res.get("path") else ""
        if res.get("changed"):
            flag = "rewrote" if res.get("refreshed") else "drifted"
            why = ", ".join(
                label for key, label in (
                    ("text_changed", "text"), ("layout_changed", "layout"),
                    ("legality_changed", "commander legality"))
                if res.get(key))
            if res.get("legality_changed"):
                why += (f" {res.get('legality_before')} -> "
                        f"{res.get('legality_after')}")
            print(f"  {flag}: {res['name']}"
                  + (f" [{why}]" if why else "") + where)
            if args.write and not res.get("refreshed"):
                print(f"    ! not rewritten: {res.get('error')}")
        elif res["status"] not in ("ok", "skipped_fresh", "not_checked"):
            print(f"  ! {res['status']}: {res['name']}{where}")
    if summary["stopped_early"]:
        print(f"Stopped: the network is not answering. "
              f"{summary['not_checked']} card(s) were NOT checked; "
              f"run the command again later.")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
