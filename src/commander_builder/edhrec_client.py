"""EDHREC scraper for commander metadata + meta-opponent discovery.

EDHREC publishes per-commander pages with aggregated stats: card inclusion
percentages, synergy scores, popular variants, and "Average Deck" links to
Moxfield. The audit prompt scrapes this manually via a logged-in browser
session; this module is the programmatic equivalent for automated curation.

Strategy (2026-08 JSON-first migration): EDHREC serves every page's data
directly as JSON at ``json.edhrec.com/pages/<path>.json`` — the same
document next.js bakes into the HTML page's ``<script id="__NEXT_DATA__">``
blob (the JSON payload mirrors the blob's ``props.pageProps`` content).
The JSON endpoint is far less likely to serve the CDN bot-challenge
interstitials that break the HTML scrape (the STATUS.md salt-backfill
blocker), so every fetcher now tries json.edhrec.com FIRST and only
FALLS BACK to the legacy HTML ``__NEXT_DATA__`` scrape when the JSON
attempt fails (network error / non-JSON body / no recognizable cards).
Behavior can only improve: the fallback path is byte-for-byte the old one,
and all parsing is shared between the two paths (the walkers hunt by
shape, not by wrapper).

The bracket-deck-list pages (`/decks/<slug>/<bracket>`) sometimes block
non-browser fetches with a "Cookie/query string data" guard. The commander
page is reliably fetchable.

Public API:

    fetch_commander_page("Atraxa, Praetors' Voice") → CommanderPage
    fetch_commander_page("atraxa-praetors-voice")    → CommanderPage  (slug also OK)

    page.top_cards           # most-included cards (>50% inclusion)
    page.high_synergy_cards  # cards uniquely correlated with this commander
    page.average_deck_url    # Moxfield URL for the "Average Deck" sample
    page.related_commanders  # similar-archetype commanders for opponent discovery

Disk cache mirrors `scryfall_client` — 24-hour TTL since EDHREC stats refresh
weekly.
"""

from __future__ import annotations

import http.client
import json
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / ".cache" / "edhrec"
EDHREC_BASE = "https://edhrec.com"
# Direct JSON API (no HTML scrape). Serves the same document that the HTML
# pages embed as __NEXT_DATA__ pageProps. fetch_top_cards /
# fetch_top_commanders are JSON-only; the page fetchers (commander / tag /
# salt / average-deck) try this endpoint first and fall back to the HTML
# scrape (see _try_fetch_page_payload).
EDHREC_JSON_BASE = "https://json.edhrec.com/pages"
USER_AGENT = "commander-builder/0.2 (+https://github.com/LlamaAdam/commander-builder)"
REQUEST_SLEEP_SEC = 0.5  # EDHREC isn't rate-limited like Scryfall but be polite.
CACHE_TTL_HOURS = 24

# next.js embeds page data here. Match across newlines because the JSON can
# span thousands of lines.
_NEXT_DATA_RE = re.compile(
    r'<script\s+id="__NEXT_DATA__"\s+type="application/json"[^>]*>(.+?)</script>',
    re.DOTALL,
)


@dataclass
class CardEntry:
    """Single row from a card-list section of an EDHREC page."""
    name: str
    inclusion_pct: float = 0.0
    synergy_pct: float = 0.0
    num_decks: int = 0
    # EDHREC's own pairwise-lift score for the card against the page's
    # subject (commander or card). Live payloads carry it on every
    # cardview (2026-10-02 capture: 221/221); 0.0 when absent.
    lift: float = 0.0


def _entry_from_cardview(cv: dict) -> CardEntry:
    """The ONE CardEntry builder for a json.edhrec.com cardview.

    DRIFT PINNED 2026-10-02 (tests/fixtures/edhrec_commander_page_krenko
    _2026-10-02.json): live cardviews carry ``num_decks`` +
    ``potential_decks`` + ``synergy`` + ``lift`` + ``trend_zscore`` and
    NO ``inclusion`` key at all (0 of 221 on the Krenko page). Reading
    ``cv["inclusion"]`` therefore yielded ``inclusion_pct == 0.0`` for
    every card, which silently emptied every ``MIN_INCLUSION_PCT_FOR_ADD``
    gate in the heuristic advisor. Inclusion is what EDHREC itself
    displays: ``num_decks / potential_decks`` (decks running the card
    over decks where it is legal), as a percentage. ``inclusion`` is
    still honored first for any page that carries it.
    """
    num_decks = int(cv.get("num_decks", 0) or 0)
    potential = int(cv.get("potential_decks", 0) or 0)
    raw_incl = cv.get("inclusion")
    if raw_incl not in (None, "", 0):
        inclusion = float(raw_incl)
    elif potential > 0:
        inclusion = 100.0 * num_decks / potential
    else:
        inclusion = 0.0
    return CardEntry(
        name=str(cv.get("name", cv.get("sanitized", ""))),
        inclusion_pct=inclusion,
        synergy_pct=float(cv.get("synergy", 0) or 0) * 100,
        num_decks=num_decks,
        lift=float(cv.get("lift", 0) or 0),
    )


@dataclass
class CommanderPage:
    """Parsed view of an EDHREC commander page. Lists are best-effort —
    EDHREC's HTML schema shifts, so missing fields default to empty rather
    than raising."""
    commander_name: str
    slug: str
    fetched_at: str
    top_cards: list[CardEntry] = field(default_factory=list)
    high_synergy_cards: list[CardEntry] = field(default_factory=list)
    new_cards: list[CardEntry] = field(default_factory=list)
    # Per-category card lists keyed by EDHREC's section header
    # (``"Creatures"``, ``"Instants"``, ``"Sorceries"``, ``"Lands"``,
    # ``"Mana Artifacts"``, ``"Game Changers"``, etc.). The
    # 2026-05-14 live-audit investigation revealed EDHREC ships
    # 200+ cards per commander split across ~14 sections, but the
    # original parser only kept the 25 cards in top_cards +
    # high_synergy + new_cards. Capturing all sections gives the
    # heuristic 5-10× more signal for both adds and cuts.
    category_lists: dict[str, list[CardEntry]] = field(default_factory=dict)
    related_commanders: list[str] = field(default_factory=list)
    average_deck_url: Optional[str] = None
    deck_count: Optional[int] = None
    raw_size_bytes: int = 0
    #: True for a tag page fetched on the strength of FREE TEXT alone (an
    #: intent's primer / pilot preferences — R3 F-03, 2026-09-03). Such a
    #: page ranks candidate ADDS like any other but never joins the
    #: cut-protection known-set: words in a primer are not evidence that
    #: a card belongs in the deck.
    soft_bias: bool = False

    def all_known_cards(self) -> set[str]:
        """Return the lowercase union of every card across every section.

        Used by the heuristic cut path to answer "is this deck card
        in EDHREC's data for this commander?" — before the
        2026-05-14 parser expansion the answer relied only on
        top_cards + high_synergy (25 cards), so ~80% of any 99-card
        deck looked off-archetype. With all 14 sections captured
        the typical set is 200+ cards, comparable to the real
        EDHREC page.
        """
        out: set[str] = set()
        for c in self.top_cards:
            out.add(c.name.lower())
        for c in self.high_synergy_cards:
            out.add(c.name.lower())
        for c in self.new_cards:
            out.add(c.name.lower())
        for cards in self.category_lists.values():
            for c in cards:
                out.add(c.name.lower())
        return out

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


def commander_slug(commander_name: str) -> str:
    """EDHREC's URL slugs are lowercase + hyphenated, with apostrophes / commas
    stripped. `Atraxa, Praetors' Voice` → `atraxa-praetors-voice`.

    Double-faced commanders (DFCs) like
    ``Sephiroth, Fabled SOLDIER // Sephiroth, One-Winged Angel`` use
    only the front face on EDHREC. Split on ``//`` and slugify the
    front half — this matches EDHREC's URL convention exactly. (A
    partner PAIR, also written ``A // B``, is not a DFC: see
    ``partner_slug``.)

    Accents are folded first (NFKD, combining marks dropped), as
    ``card_slug`` does: EDHREC's slugs are ASCII, so ``Éowyn,
    Shieldmaiden`` is ``eowyn-shieldmaiden``. Without the fold the
    accented letter became a hyphen (``owyn-shieldmaiden``).
    """
    name = commander_name.split("//")[0].strip()
    name = unicodedata.normalize("NFKD", name).encode(
        "ascii", "ignore").decode("ascii")
    s = name.lower()
    s = re.sub(r"[',.]", "", s)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "unknown"


def partner_slug(commander_names: list[str]) -> str:
    """EDHREC slug for a commander PAIR (partners, background, friends
    forever, doctor's companion): each name's own slug, joined with a
    hyphen in the order given. ``Tana, the Bloodsower`` + ``Tymna the
    Weaver`` is ``tana-the-bloodsower-tymna-the-weaver``. EDHREC lists
    a pair as ``A // B``; keep that order. One name gives the plain
    ``commander_slug``."""
    slugs = [commander_slug(n) for n in commander_names if n and n.strip()]
    return "-".join(slugs) or "unknown"


#: What a cache read can raise when the file is unreadable, is not
#: JSON, or is JSON of the wrong shape (a list, a missing key, a
#: ``CardEntry`` row with a key this version does not know). All of
#: them mean "no usable cache": fetch again.
_CACHE_READ_ERRORS = (OSError, ValueError, TypeError, KeyError,
                      AttributeError)


def _safe_cache_stem(stem: str) -> str:
    """A cache filename stem that cannot leave its cache folder.

    Every run of characters outside ``[A-Za-z0-9_-]`` (path separators,
    dots, colons, spaces) becomes one underscore, so ``../../x`` is
    ``x`` inside the folder, never a path above it. A stem that is
    already a clean slug is returned unchanged."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", str(stem)).strip("_") or "unknown"


def _cache_path(slug: str) -> Path:
    return CACHE_DIR / f"{_safe_cache_stem(slug)}.json"


def _is_cache_fresh(path: Path, ttl_hours: int = CACHE_TTL_HOURS) -> bool:
    if not path.exists():
        return False
    age = datetime.now(timezone.utc) - datetime.fromtimestamp(
        path.stat().st_mtime, tz=timezone.utc
    )
    return age < timedelta(hours=ttl_hours)


def _http_get_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


# HTTP status codes that indicate a transient server-side problem and are
# worth retrying. 429 is rate-limiting (back off harder). 4xx other than
# 404 / 429 means the request itself is wrong — don't retry.
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})

# Upper bound on Retry-After honor. EDHREC sits behind a CDN that
# occasionally sends Retry-After: 300+ during incidents — long enough
# that the user would rather see a degraded result than block. Cap so
# a misbehaving server can't pin the audit forever.
MAX_RETRY_AFTER_SEC = 30.0


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    """Parse a Retry-After header per RFC 7231 §7.1.3.

    Returns the indicated delay in seconds, or None when the header is
    missing or malformed. Supports both forms the spec allows:
    ``delta-seconds`` (e.g., ``"60"``) and ``HTTP-date`` (e.g.,
    ``"Wed, 21 Oct 2026 07:28:00 GMT"``). Negative deltas clamp to 0.
    """
    if value is None:
        return None
    s = value.strip()
    if not s:
        return None
    # delta-seconds form first — most common from CDNs.
    try:
        return max(0.0, float(s))
    except ValueError:
        pass
    # HTTP-date form.
    try:
        from email.utils import parsedate_to_datetime
        target = parsedate_to_datetime(s)
        if target is None:
            return None
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        delta = (target - datetime.now(target.tzinfo)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError):
        return None


def _http_get_text_with_retry(
    url: str,
    max_retries: int = 3,
    base_delay: float = 1.0,
) -> str:
    """GET ``url`` with exponential backoff on transient failures.

    Retries on 5xx HTTPError, 429 (rate-limited), URLError (network /
    DNS / timeout), and ``http.client.HTTPException`` (mid-body
    connection failures — see below). 404 is deterministic — caller
    decides whether the miss is fatal — and propagates without
    retrying. Other 4xx (400, 401, 403) are caller-bug class errors
    and also don't retry.

    Why HTTPException: ``urllib.request.urlopen`` wraps most transport
    failures in URLError/HTTPError, but once the response object is
    handed back, ``resp.read()`` (inside ``_http_get_text``) talks to
    the raw ``http.client`` layer directly. A server/CDN that drops
    the connection mid-body raises ``http.client.IncompleteRead`` (or
    another ``HTTPException`` subclass) — which is NOT an OSError and
    NOT wrapped by urllib. These are exactly as transient as a 503,
    so they get the same retry treatment.

    Backoff: when the server sends a ``Retry-After`` header (RFC 7231),
    honor it (clamped to ``MAX_RETRY_AFTER_SEC`` so a 300+s instruction
    can't pin the audit). Otherwise fall back to ``base_delay * 2 **
    attempt``, so ``max_retries=3`` with ``base_delay=1.0`` yields
    sleeps of 1s, 2s, 4s between 4 total attempts.

    Each retry emits a single line to stdout so the operator sees
    "EDHREC was 503, retried" instead of silent slowdowns. The happy
    path stays quiet. Raises the final exception when retries are
    exhausted; callers downstream of ``fetch_*`` functions translate
    that into a graceful ``None`` return.
    """
    last_exc: Optional[Exception] = None
    for attempt in range(max_retries + 1):
        try:
            return _http_get_text(url)
        except urllib.error.HTTPError as exc:
            if exc.code not in _RETRYABLE_HTTP_CODES:
                raise
            last_exc = exc
        except urllib.error.URLError as exc:
            last_exc = exc
        except TimeoutError as exc:
            last_exc = exc
        except http.client.HTTPException as exc:
            # IncompleteRead / RemoteDisconnected / other connection-state
            # errors raised by resp.read() after urlopen() succeeded.
            # (RemoteDisconnected also subclasses ConnectionResetError so
            # some of these are OSErrors too — but IncompleteRead is not,
            # and would otherwise escape the loop entirely.) Transient by
            # nature: the body cut off mid-transfer, so retry.
            last_exc = exc
        if attempt >= max_retries:
            break
        # Prefer the server's own backoff hint over our exp curve.
        delay: Optional[float] = None
        if isinstance(last_exc, urllib.error.HTTPError):
            hdrs = getattr(last_exc, "headers", None)
            raw = hdrs.get("Retry-After") if hdrs is not None else None
            hint = _parse_retry_after(raw)
            if hint is not None:
                delay = min(hint, MAX_RETRY_AFTER_SEC)
        if delay is None:
            delay = base_delay * (2 ** attempt)
        # Single-line log so flaky EDHREC traffic is diagnosable from
        # the server log. Match the rest of the codebase's print style.
        reason = (
            f"HTTP {last_exc.code}"
            if isinstance(last_exc, urllib.error.HTTPError)
            else type(last_exc).__name__
        )
        print(
            f"[edhrec] retry {attempt + 1}/{max_retries} "
            f"after {reason} - sleeping {delay:.1f}s",
            file=sys.stderr, flush=True,
        )
        time.sleep(delay)
    assert last_exc is not None  # the loop only exits via return or here
    raise last_exc


def _try_fetch_page_payload(path: str) -> Optional[tuple[dict, int]]:
    """Best-effort fetch of ``json.edhrec.com/pages/<path>.json``.

    Returns ``(payload, raw_size_bytes)`` when the endpoint answered with
    a JSON object, or ``None`` on ANY failure — network error (incl.
    404/403 after `_http_get_text_with_retry`'s deterministic-4xx
    short-circuit), mid-body disconnect, or a non-JSON body (challenge
    page). ``None`` means "fall back to the HTML ``__NEXT_DATA__``
    scrape"; callers must treat it as a soft miss, never an error. A
    payload that parses but carries no recognizable cards is the
    CALLER's judgment call (the card walkers are shape-specific), so no
    signal check happens here.
    """
    url = f"{EDHREC_JSON_BASE}/{path}.json"
    time.sleep(REQUEST_SLEEP_SEC)
    try:
        raw = _http_get_text_with_retry(url)
        payload = json.loads(raw)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # Same failure envelope as fetch_top_cards: OSError covers
        # HTTPError/URLError/TimeoutError, HTTPException covers mid-body
        # disconnects, ValueError covers non-JSON bodies. Anything else
        # is a programming error and propagates. This is a fallback
        # seam, not a terminal failure, so log at info-ish volume — the
        # HTML path emits the loud warnings if IT also fails.
        print(
            f"[edhrec] json-api fetch failed for {path!r} ({exc!r}) - "
            "falling back to the HTML scrape",
            file=sys.stderr, flush=True,
        )
        return None
    if not isinstance(payload, dict):
        return None
    return payload, len(raw)


def _json_twin_path(direct_url: str) -> Optional[str]:
    """Map a pasted URL onto its ``json.edhrec.com/pages/<path>.json``
    probe path, or ``None`` when the URL has no JSON twin.

    Only ``edhrec.com/average-decks/*`` pages (and URLs that already
    point at ``json.edhrec.com/pages/*``) have a twin. An arbitrary
    pasted URL — a different edhrec.com page shape, or a non-EDHREC
    host entirely — does not, and probing json.edhrec.com with its
    path would be a guaranteed-miss request costing a polite sleep
    plus a retry cycle before the real fetch even starts.
    """
    parsed = urllib.parse.urlparse(direct_url)
    host = (parsed.netloc or "").lower().split(":", 1)[0]
    path = (parsed.path or "").strip("/")
    if not path:
        return None
    if host == "json.edhrec.com":
        # Already a JSON URL — normalize to the probe-path shape
        # (_try_fetch_page_payload re-adds the /pages prefix + .json).
        if path.endswith(".json"):
            path = path[: -len(".json")]
        if path.startswith("pages/"):
            path = path[len("pages/"):]
        return path or None
    if host == "edhrec.com" or host.endswith(".edhrec.com"):
        if path.startswith("average-decks/"):
            return path
    return None


def _extract_next_data(html: str) -> dict:
    """Pull the `__NEXT_DATA__` JSON out of an EDHREC HTML page. Raises
    ValueError if the blob isn't present (page changed shape, or we hit a
    redirect / 404 page)."""
    m = _NEXT_DATA_RE.search(html)
    if not m:
        raise ValueError("__NEXT_DATA__ blob not found in HTML")
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError as exc:
        raise ValueError(f"__NEXT_DATA__ blob isn't valid JSON: {exc}") from exc


def _walk_for_cardlists(node, out: dict[str, list[CardEntry]]) -> None:
    """Recursively walk the next-data blob looking for objects that look like
    EDHREC cardlist entries (`{name, inclusion, synergy, num_decks, ...}`).
    EDHREC's schema isn't strictly typed across page versions, so we hunt by
    shape rather than by path.

    Sections we recognize explicitly (kept under stable keys):
      - "high_synergy"  ← "High Synergy Cards"
      - "new_cards"     ← "New Cards"
      - "top_cards"     ← "Top Cards" / unheadered top section

    Every OTHER section ("Creatures", "Instants", "Sorceries",
    "Lands", "Mana Artifacts", "Game Changers", etc.) is bucketed
    under ``category:<original-header>`` so callers can reach all
    14ish sections EDHREC ships (~200+ cards total per page) via
    ``CommanderPage.category_lists``. Live audit 2026-05-14
    revealed the original parser was discarding 90% of EDHREC's
    data by ignoring every header that wasn't one of the three
    above — Muxus, Path to Exile, and most other staples lived in
    the broader category sections.
    """
    if isinstance(node, dict):
        # An EDHREC cardlist section typically has `header` and `cardviews`.
        if "header" in node and isinstance(node.get("cardviews"), list):
            raw_header = str(node.get("header", ""))
            header = raw_header.lower()
            bucket: list[CardEntry] = []
            for cv in node["cardviews"]:
                if not isinstance(cv, dict):
                    continue
                bucket.append(_entry_from_cardview(cv))
            # Bucket the section under a normalized key so the parser
            # tolerates EDHREC's variations ("Top Cards", "topcards", etc.).
            if "high synergy" in header or "high-synergy" in header:
                out.setdefault("high_synergy", []).extend(bucket)
            elif "new card" in header:
                out.setdefault("new_cards", []).extend(bucket)
            elif "top card" in header or header.strip() == "":
                out.setdefault("top_cards", []).extend(bucket)
            else:
                # Per-category sections: Creatures, Instants, Sorceries,
                # Lands, Mana Artifacts, Game Changers, Utility Lands,
                # Utility Artifacts, Enchantments, Planeswalkers,
                # Battles, etc. Keyed by the original header so the
                # CommanderPage.category_lists dict mirrors EDHREC's
                # own organization.
                key = f"category:{raw_header}"
                out.setdefault(key, []).extend(bucket)
        for v in node.values():
            _walk_for_cardlists(v, out)
    elif isinstance(node, list):
        for item in node:
            _walk_for_cardlists(item, out)


def _walk_for_moxfield_url(node) -> Optional[str]:
    """Recursively scan the next-data blob for any string that points to a
    Moxfield deck. EDHREC's "Average Deck" link goes through
    `moxfield.com/decks/<id>` but the path within the blob varies across
    page versions, so we hunt by content rather than by key."""
    if isinstance(node, str):
        if "moxfield.com/decks/" in node:
            return node
        return None
    if isinstance(node, dict):
        for v in node.values():
            hit = _walk_for_moxfield_url(v)
            if hit:
                return hit
    elif isinstance(node, list):
        for item in node:
            hit = _walk_for_moxfield_url(item)
            if hit:
                return hit
    return None


def _walk_for_int(node, key: str) -> Optional[int]:
    """Find the first int-typed value at any depth keyed by `key`."""
    if isinstance(node, dict):
        if key in node:
            v = node[key]
            if isinstance(v, int):
                return v
            try:
                return int(v)
            except (TypeError, ValueError):
                pass
        for v in node.values():
            hit = _walk_for_int(v, key)
            if hit is not None:
                return hit
    elif isinstance(node, list):
        for item in node:
            hit = _walk_for_int(item, key)
            if hit is not None:
                return hit
    return None


def _parse_commander_page(commander_name: str, slug: str, html: str) -> CommanderPage:
    """Build a CommanderPage from raw HTML. Tolerant of schema shifts —
    missing fields surface as empty lists, not exceptions."""
    try:
        next_data = _extract_next_data(html)
    except ValueError:
        # Empty page; caller can detect via empty top_cards.
        return CommanderPage(
            commander_name=commander_name,
            slug=slug,
            fetched_at=datetime.now(timezone.utc).isoformat(),
            raw_size_bytes=len(html),
        )
    return _page_from_payload(
        commander_name, slug, next_data, raw_size_bytes=len(html),
    )


def _page_from_payload(
    commander_name: str,
    slug: str,
    payload: dict,
    raw_size_bytes: int = 0,
) -> CommanderPage:
    """Build a CommanderPage from a parsed page document.

    Shared by BOTH fetch paths — ``payload`` is either the HTML page's
    ``__NEXT_DATA__`` blob or the json.edhrec.com document (which mirrors
    the blob's ``props.pageProps`` content) — so the two paths can never
    drift. All the walkers below hunt by shape, not by wrapper, which is
    what makes the sharing safe.
    """
    page = CommanderPage(
        commander_name=commander_name,
        slug=slug,
        fetched_at=datetime.now(timezone.utc).isoformat(),
        raw_size_bytes=raw_size_bytes,
    )

    buckets: dict[str, list[CardEntry]] = {}
    _walk_for_cardlists(payload, buckets)
    page.top_cards = buckets.get("top_cards", [])
    page.high_synergy_cards = buckets.get("high_synergy", [])
    page.new_cards = buckets.get("new_cards", [])
    # Per-category sections (Creatures, Instants, Sorceries, Lands,
    # Mana Artifacts, Game Changers, etc.) — strip the
    # ``"category:"`` prefix and keep the original EDHREC header
    # as the dict key.
    page.category_lists = {
        k[len("category:"):]: v
        for k, v in buckets.items()
        if k.startswith("category:")
    }

    # Recursively hunt for the "Average Deck" Moxfield URL — schema varies.
    page.average_deck_url = _walk_for_moxfield_url(payload)

    # Deck count is also schema-fluid; search for it by key name at any depth.
    deck_count = _walk_for_int(payload, "num_decks") or _walk_for_int(payload, "deck_count")
    page.deck_count = deck_count

    # Related commanders — best-effort, optional. The __NEXT_DATA__ blob
    # nests the page document under props.pageProps; the json.edhrec.com
    # payload IS that document, so fall back to the payload itself when
    # the wrapper isn't there.
    props = payload.get("props")
    page_props = props.get("pageProps", {}) if isinstance(props, dict) else {}
    container = page_props.get("data") or page_props or payload
    if isinstance(container, dict):
        related = container.get("related_commanders") or []
        if isinstance(related, list):
            page.related_commanders = [
                str(r.get("name", r.get("sanitized", "")))
                for r in related if isinstance(r, dict)
            ]
    return page


def _page_has_card_signal(page: CommanderPage) -> bool:
    """True when the parse extracted at least one card from ANY section.

    Why this exists: an HTTP 200 is NOT proof we got real EDHREC data.
    CDN bot-challenge pages, redirect interstitials, and site schema
    changes all come back 200 with HTML that has no usable
    ``__NEXT_DATA__`` card lists. ``_parse_commander_page`` deliberately
    degrades to an empty page in that case (its schema-tolerance
    contract), so the CALLER must decide whether the result is worth
    caching. Writing an empty parse to the 24h disk cache poisons every
    advisor/audit run for that commander (or tag) within the TTL —
    zero EDHREC signal, no error, no retry, recommendations quietly
    degrade. Mirrors the ``if salt_map:`` guard in ``fetch_salt_list``.

    ``deck_count`` / ``average_deck_url`` alone do NOT count as signal:
    the recommendation pipeline consumes cards, so a page with metadata
    but zero cards would still starve every run that hits the cache.
    """
    return bool(
        page.top_cards
        or page.high_synergy_cards
        or page.new_cards
        or page.category_lists
    )


def _warn_empty_parse(kind: str, ident: str) -> None:
    """One LOUD, grep-able line when a 200-OK fetch parsed to nothing.

    Kept as a helper so the commander-page and tag-page paths emit an
    identical message shape — operators grep server logs for
    ``[edhrec] WARNING`` to distinguish "EDHREC was down" from "EDHREC
    answered but served us a challenge page".
    """
    print(
        f"[edhrec] WARNING: {kind} {ident!r} fetched OK but contained no "
        "card data - EDHREC returned a page with no usable __NEXT_DATA__ "
        "(possibly a bot-challenge page, redirect interstitial, or schema "
        "change). Result NOT cached; will retry next run.",
        file=sys.stderr, flush=True,
    )


# Recognized "top" page slugs: time windows + card types. EDHREC serves
# each at json.edhrec.com/pages/top/<slug>.json.
TOP_WINDOWS = ("year", "month", "week")  # year == "Past 2 Years"
TOP_TYPES = ("creatures", "instants", "sorceries", "artifacts",
             "enchantments", "planeswalkers", "lands", "battles")


def fetch_top_cards(
    slug: str = "year",
    cache: bool = True,
    ttl_hours: int = CACHE_TTL_HOURS,
) -> list[CardEntry]:
    """Fetch EDHREC's "top cards" page for a time window or card type.

    ``slug`` is a window (``year`` = past 2 years, ``month``, ``week``) or
    a card type (``creatures``, ``instants``, ``lands``, …). Returns a
    ``CardEntry`` list ranked by popularity (``num_decks`` desc). Recency-
    aware: ``month``/``week`` surface cards trending NOW vs all-time
    staples — a stronger signal for "what to add" than a stale staple.

    Returns ``[]`` on any failure (network/404/parse) so callers degrade
    gracefully. Cached to ``.cache/edhrec/top-<slug>.json``.
    """
    cache_path = _cache_path(f"top-{slug}")
    if cache and _is_cache_fresh(cache_path, ttl_hours):
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return [CardEntry(**e) for e in data.get("cards", [])]
        except _CACHE_READ_ERRORS:
            pass

    url = f"{EDHREC_JSON_BASE}/top/{urllib.parse.quote(slug)}.json"
    time.sleep(REQUEST_SLEEP_SEC)
    try:
        raw = _http_get_text_with_retry(url)
        payload = json.loads(raw)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # OSError covers HTTPError/URLError/TimeoutError (all real
        # network failures); http.client.HTTPException covers
        # IncompleteRead-class mid-body disconnects that resp.read()
        # raises WITHOUT an OSError wrapper (they'd otherwise crash the
        # caller after retries are exhausted); ValueError covers
        # JSONDecodeError (CDN served non-JSON, e.g. a challenge page).
        # Anything else is a programming error and should propagate,
        # not be silently converted into "no top cards".
        print(
            f"[edhrec] WARNING: top-cards fetch failed for {slug!r} "
            f"({exc!r}) - continuing without trending signal",
            file=sys.stderr, flush=True,
        )
        return []

    buckets: dict[str, list[CardEntry]] = {}
    _walk_for_cardlists(payload, buckets)
    seen: set[str] = set()
    cards: list[CardEntry] = []
    for lst in buckets.values():
        for c in lst:
            key = c.name.lower()
            if key in seen:
                continue
            seen.add(key)
            cards.append(c)
    # /top "inclusion" is a raw deck count, not a %, so rank by num_decks.
    cards.sort(key=lambda c: c.num_decks, reverse=True)

    # Valid JSON but zero recognizable cards = schema change (or a bad
    # slug). The ``if cache and cards`` guard below already refuses to
    # cache the empty parse; warn so the degradation isn't silent.
    # (Bespoke message rather than _warn_empty_parse — this is the JSON
    # API, so "no __NEXT_DATA__" would be the wrong diagnosis.)
    if not cards:
        print(
            f"[edhrec] WARNING: top-cards page {slug!r} fetched OK but "
            "contained no recognizable cardlists - bad slug or JSON "
            "schema change. Result NOT cached; will retry next run.",
            file=sys.stderr, flush=True,
        )

    if cache and cards:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"slug": slug,
                        "fetched_at": datetime.now(timezone.utc).isoformat(),
                        "cards": [asdict(c) for c in cards]}),
            encoding="utf-8")
    return cards


def fetch_top_commanders(
    slug: str = "year",
    cache: bool = True,
    ttl_hours: int = CACHE_TTL_HOURS,
) -> list[CardEntry]:
    """Fetch EDHREC's most-popular commanders for a time window.

    ``slug`` is a window (``year`` = past 2 years, ``month``, ``week``) —
    EDHREC serves each at ``json.edhrec.com/pages/commanders/<slug>.json``,
    the commander-ranking sibling of the ``/pages/top/<slug>.json`` card
    pages ``fetch_top_cards`` reads. Returns a ``CardEntry`` list ranked by
    popularity (``num_decks`` desc) — ``name`` is the commander's name.

    Returns ``[]`` on any failure (network/404/parse) so callers degrade
    gracefully. Cached to ``.cache/edhrec/top-commanders-<slug>.json``;
    an empty parse is never cached (same no-cache-on-empty convention as
    ``fetch_top_cards`` / ``fetch_salt_list``) so a challenge page can't
    zero the ranking for a whole TTL.
    """
    cache_path = _cache_path(f"top-commanders-{slug}")
    if cache and _is_cache_fresh(cache_path, ttl_hours):
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return [CardEntry(**e) for e in data.get("commanders", [])]
        except _CACHE_READ_ERRORS:
            pass

    url = f"{EDHREC_JSON_BASE}/commanders/{urllib.parse.quote(slug)}.json"
    time.sleep(REQUEST_SLEEP_SEC)
    try:
        raw = _http_get_text_with_retry(url)
        payload = json.loads(raw)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # Same failure envelope as fetch_top_cards: OSError covers
        # HTTPError/URLError/TimeoutError, HTTPException covers mid-body
        # disconnects, ValueError covers non-JSON challenge pages.
        print(
            f"[edhrec] WARNING: top-commanders fetch failed for {slug!r} "
            f"({exc!r}) - continuing without commander ranking",
            file=sys.stderr, flush=True,
        )
        return []

    buckets: dict[str, list[CardEntry]] = {}
    _walk_for_cardlists(payload, buckets)
    seen: set[str] = set()
    commanders: list[CardEntry] = []
    for lst in buckets.values():
        for c in lst:
            key = c.name.lower()
            if not c.name or key in seen:
                continue
            seen.add(key)
            commanders.append(c)
    commanders.sort(key=lambda c: c.num_decks, reverse=True)

    if not commanders:
        print(
            f"[edhrec] WARNING: top-commanders page {slug!r} fetched OK but "
            "contained no recognizable cardlists - bad slug or JSON "
            "schema change. Result NOT cached; will retry next run.",
            file=sys.stderr, flush=True,
        )

    if cache and commanders:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"slug": slug,
                        "fetched_at": datetime.now(timezone.utc).isoformat(),
                        "commanders": [asdict(c) for c in commanders]}),
            encoding="utf-8")
    return commanders


def top_main(argv=None) -> int:
    """``commander-top`` — list EDHREC's most-played cards for a window/type."""
    import argparse
    p = argparse.ArgumentParser(
        prog="commander-top",
        description="EDHREC top cards by time window (year/month/week) or "
                    "card type (creatures/instants/lands/...).")
    p.add_argument("slug", nargs="?", default="year",
                   help="year (past 2yr) | month | week | a card type. Default year.")
    p.add_argument("--limit", type=int, default=25)
    args = p.parse_args(argv)
    cards = fetch_top_cards(args.slug)
    if not cards:
        print(f"(no top cards for {args.slug!r} - bad slug or network)")
        return 1
    print(f"EDHREC top cards [{args.slug}] (by deck count):")
    for i, c in enumerate(cards[:args.limit], 1):
        print(f"  {i:>3}. {c.name}  ({c.num_decks:,} decks)")
    return 0


def fetch_commander_page(
    commander_or_slug: str,
    cache: bool = True,
    ttl_hours: int = CACHE_TTL_HOURS,
    budget: Optional[str] = None,
) -> Optional[CommanderPage]:
    """Fetch + parse one commander's EDHREC page. Caches the parsed
    CommanderPage to disk; subsequent calls within `ttl_hours` skip the
    network. Tries the json.edhrec.com document first (same content,
    no bot-challenge interstitials) and falls back to the HTML
    ``__NEXT_DATA__`` scrape on any JSON-path failure. Returns ``None``
    when EDHREC has no page (404 — unknown/mis-slugged commander), the
    retries are exhausted, or parsing fails; callers must handle None
    (the heuristic recommender already does).

    ``budget`` (2026-12-19): ``"expensive"`` or ``"budget"`` selects the
    commander's price-filtered page (``/commanders/<slug>/expensive``) —
    the same document shape, computed over only the decks in that price
    band. WHY: inclusion on the regular page is skewed by price (a $48
    card sits in 25% of all Trostani decks and 59% of the expensive
    ones), so the swap ledger reads synergy and lift from BOTH pages.
    Same JSON-first path, same HTML fallback, same cache-poisoning
    guard; only the URL suffix and the cache key differ. ``None`` (the
    default) is byte-identical to the call before this parameter existed.
    """
    if budget not in (None, "expensive", "budget"):
        raise ValueError(f"budget must be 'expensive', 'budget' or None, got {budget!r}")
    # Always cleaned: commander_slug leaves a valid slug (a partner_slug
    # result included) unchanged, and a lowercase hyphenated NAME such
    # as "niv-mizzet, parun" or a path such as "../../x" must not reach
    # the URL or the cache filename as typed.
    slug = commander_slug(commander_or_slug)
    suffix = f"/{budget}" if budget else ""
    cache_path = _cache_path(f"{slug}__{budget}" if budget else slug)
    if cache and _is_cache_fresh(cache_path, ttl_hours):
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return _page_from_dict(data)
        except _CACHE_READ_ERRORS:
            pass  # Fall through to fresh fetch on cache corruption.

    # JSON-first: json.edhrec.com serves the same document the HTML page
    # embeds, without the CDN bot-challenge risk. Any failure (or a
    # payload with no card signal) falls through to the HTML scrape, so
    # behavior can only improve.
    got = _try_fetch_page_payload(f"commanders/{urllib.parse.quote(slug)}{suffix}")
    if got is not None:
        payload, raw_size = got
        page = _page_from_payload(
            commander_or_slug, slug, payload, raw_size_bytes=raw_size,
        )
        if _page_has_card_signal(page):
            if cache:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(page.to_json(), encoding="utf-8")
            return page

    # No extra sleep here: the JSON probe above already paid this
    # logical fetch's polite delay (one sleep per fetch, not per URL —
    # the old double-sleep made every fallback cost 2x REQUEST_SLEEP_SEC).
    url = f"{EDHREC_BASE}/commanders/{urllib.parse.quote(slug)}{suffix}"
    try:
        html = _http_get_text_with_retry(url)
    except urllib.error.HTTPError as exc:
        # 404 happens when the slug doesn't match EDHREC's
        # canonical name (newly released commanders, edge-case
        # spellings). Return None instead of crashing the audit;
        # the caller falls back to no-EDHREC heuristics. Exhausted
        # retries on 5xx land here too — same graceful fallback.
        if exc.code == 404:
            return None
        return None
    except (OSError, http.client.HTTPException) as exc:
        # URLError and TimeoutError are both OSError subclasses, so
        # OSError covers every network-level failure urllib itself can
        # raise (DNS, connection refused, TLS, socket timeout) WITHOUT
        # also swallowing genuine bugs — the old blanket
        # ``except Exception`` silently converted e.g. a parser-adjacent
        # TypeError into "EDHREC unavailable". http.client.HTTPException
        # closes the one gap in that theory: resp.read() can raise
        # IncompleteRead (mid-body disconnect) and friends, which are
        # NOT OSError subclasses and are just as much "the network
        # failed" as a socket timeout. Programming errors still
        # propagate; network errors degrade gracefully, but loudly
        # enough (exception repr) to be diagnosable from the server log.
        print(
            f"[edhrec] WARNING: commander-page fetch failed for {slug!r} "
            f"({exc!r}) - continuing without EDHREC signal",
            file=sys.stderr, flush=True,
        )
        return None
    page = _parse_commander_page(commander_or_slug, slug, html)
    # Cache-poisoning guard: only cache a parse that actually carries
    # card signal. A 200-OK challenge page / interstitial / schema-shift
    # parses to an EMPTY CommanderPage; caching that would silently
    # starve every run for this commander for the next 24h. Return the
    # empty page uncached instead (callers already handle empty pages),
    # so the next run retries the fetch.
    if not _page_has_card_signal(page):
        _warn_empty_parse("commander page", slug)
        return page
    if cache:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(page.to_json(), encoding="utf-8")
    return page


# Common tribal-tag slug mappings. EDHREC's tag URLs use lowercase
# plural forms with hyphens. Most tribes pluralize with `-s`
# ("dragon" → "dragons"), but a handful are irregular (elf →
# elves, merfolk stays "merfolk"). Curated here so callers don't
# need to special-case.
_TRIBE_TO_TAG_SLUG: dict[str, str] = {
    "Dragon": "dragons",
    "Goblin": "goblins",
    "Sliver": "slivers",
    "Elf": "elves",
    "Vampire": "vampires",
    "Zombie": "zombies",
    "Spirit": "spirits",
    "Angel": "angels",
    "Demon": "demons",
    "Beast": "beasts",
    "Wizard": "wizards",
    "Knight": "knights",
    "Merfolk": "merfolk",
    "Ninja": "ninjas",
    "Pirate": "pirates",
    "Dinosaur": "dinosaurs",
    "Faerie": "faeries",
    "Eldrazi": "eldrazi",
    "Werewolf": "werewolves",
    "Cat": "cats",
    "Bird": "birds",
    "Hydra": "hydras",
    "Treefolk": "treefolk",
    "Giant": "giants",
    "Minotaur": "minotaurs",
    "Druid": "druids",
    "Warrior": "warriors",
    "Soldier": "soldiers",
    "Human": "humans",
}


def tribe_tag_slug(tribe_name: str) -> Optional[str]:
    """Map a tribe display name (``"Dragon"``) to the EDHREC tag
    URL slug (``"dragons"``). Returns None when the tribe isn't in
    the curated map — caller skips the tag-page fetch.

    Matches ``detect_tribal_type``'s canonical tribal-type list.
    """
    return _TRIBE_TO_TAG_SLUG.get(tribe_name)


def _salt_scores_from_node(node) -> dict[str, float]:
    """Walk a parsed page document (``__NEXT_DATA__`` blob or the
    json.edhrec.com payload — the walk is shape-based, shared by both
    fetch paths) looking for cardviews carrying a
    ``label: "Salt Score: X.XX"`` annotation. There's exactly one such
    section on the /top/salt page; the parser tolerates any header
    text. Returns ``{card_name_lowercase: salt_score}``."""
    salt_map: dict[str, float] = {}

    def _walk(n):
        if isinstance(n, dict):
            if isinstance(n.get("cardviews"), list):
                for cv in n["cardviews"]:
                    if not isinstance(cv, dict):
                        continue
                    name = cv.get("name") or cv.get("sanitized")
                    label = cv.get("label", "")
                    if not name or "Salt Score" not in label:
                        continue
                    # "Salt Score: 3.06" → 3.06
                    m = re.search(r"([\d.]+)", label)
                    if m:
                        try:
                            salt_map[name.lower()] = float(m.group(1))
                        except ValueError:
                            pass
            for v in n.values():
                _walk(v)
        elif isinstance(n, list):
            for v in n:
                _walk(v)

    _walk(node)
    return salt_map


def fetch_salt_list(
    cache: bool = True,
    ttl_hours: int = 168,  # 7 days — salt scores change slowly
) -> dict[str, float]:
    """Fetch EDHREC's ``/top/salt`` page and return a mapping of
    ``{card_name_lowercase: salt_score}``.

    Salt scores are EDHREC's 0-5 measure of how unpopular a card
    is with opponents (Smothering Tithe, Rhystic Study, Cyclonic
    Rift, Stasis, etc.). Higher = more "salt" = more likely to
    cause table-talk problems. Used by the audit to flag
    bracket-mismatched picks (a B1/B2 Exhibition/Battlecruiser deck
    shouldn't include the top-10 saltiest cards).

    Returns an empty dict on fetch failure. Cached for 168h
    (a week) since salt scores update slowly and the URL doesn't
    take any parameters. Tries json.edhrec.com first, HTML scrape
    as fallback (same JSON-first contract as fetch_commander_page).
    """
    cache_path = CACHE_DIR.parent / "edhrec_salt" / "top-salt.json"
    if cache and _is_cache_fresh(cache_path, ttl_hours):
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached:
                return cached
        except _CACHE_READ_ERRORS:
            pass  # Cache corruption → fresh fetch.

    # JSON-first (same payload the HTML page embeds; same fallback
    # contract as fetch_commander_page). An empty salt map from the JSON
    # payload falls through to the HTML scrape rather than caching.
    got = _try_fetch_page_payload("top/salt")
    if got is not None:
        salt_map = _salt_scores_from_node(got[0])
        if salt_map:
            if cache:
                try:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_text(
                        json.dumps(salt_map), encoding="utf-8",
                    )
                except OSError:
                    pass
            return salt_map

    # No extra sleep: the JSON probe above already slept for this
    # logical fetch (one polite delay per fetch, not per URL).
    url = f"{EDHREC_BASE}/top/salt"
    try:
        html = _http_get_text_with_retry(url)
    except (OSError, http.client.HTTPException) as exc:
        # OSError covers HTTPError/URLError/TimeoutError;
        # http.client.HTTPException covers IncompleteRead-class mid-body
        # disconnects that escape urllib's OSError hierarchy. Together
        # that's every real network failure — without swallowing
        # programming errors like the old blanket ``except Exception``
        # did.
        print(
            f"[edhrec] WARNING: salt-list fetch failed ({exc!r}) - "
            "continuing without salt scores",
            file=sys.stderr, flush=True,
        )
        return {}

    try:
        next_data = _extract_next_data(html)
    except ValueError:
        # 200-OK but no __NEXT_DATA__ → challenge page / interstitial /
        # schema change. Nothing is cached on this path (the write below
        # is guarded by ``if salt_map``), so the next run retries — but
        # say so loudly instead of silently returning no salt signal.
        _warn_empty_parse("salt list", "top/salt")
        return {}

    salt_map = _salt_scores_from_node(next_data)

    # A present-but-saltless blob means the page schema shifted (the
    # ``label: "Salt Score: X"`` annotation moved/renamed). Warn so the
    # operator notices; the guard below already skips the cache write,
    # so the next run retries.
    if not salt_map:
        _warn_empty_parse("salt list", "top/salt")

    if cache and salt_map:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(salt_map), encoding="utf-8",
            )
        except OSError:
            pass
    return salt_map


def fetch_tag_page(
    tag_slug: str,
    cache: bool = True,
    ttl_hours: int = CACHE_TTL_HOURS,
) -> Optional[CommanderPage]:
    """Fetch + parse an EDHREC ``/tags/<slug>`` page.

    Tag pages have IDENTICAL structure to commander pages: same
    14ish sections (Top Cards / High Synergy / New Cards / Game
    Changers / Creatures / Instants / Sorceries / Lands / Mana
    Artifacts / ...) and the same ``__NEXT_DATA__`` shape. So we
    reuse ``_parse_commander_page`` verbatim — the returned
    ``CommanderPage`` is structurally identical, just sourced from
    a tag instead of a commander.

    Returns None on 404 (unknown tag slug) or any other fetch
    failure. Cached separately from commander pages under
    ``.cache/edhrec_tag/<slug>.json``. Tries json.edhrec.com first,
    HTML scrape as fallback (same JSON-first contract as
    fetch_commander_page).

    Use case: tribal/themed decks (Dragon, Goblin, Sliver, Tokens,
    Spellslinger, …). The commander-specific page covers what THIS
    commander runs; the tag page covers the broader archetype
    pool. Folding both into the heuristic's known-card set gives
    fuller coverage for cut decisions, and the tag page's high-
    synergy/top sections surface archetype staples the commander
    page might miss.
    """
    if not tag_slug:
        return None
    if not tag_slug.strip():
        return None
    # Same cleaning as a commander slug (a valid tag slug is unchanged):
    # themes arrive as free text, and the slug goes into a URL and a
    # cache filename.
    safe_slug = commander_slug(tag_slug)
    cache_path = (CACHE_DIR.parent / "edhrec_tag"
                  / f"{_safe_cache_stem(safe_slug)}.json")
    if cache and _is_cache_fresh(cache_path, ttl_hours):
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return _page_from_dict(data)
        except _CACHE_READ_ERRORS:
            pass  # Cache corruption → fresh fetch.

    # JSON-first, same contract as fetch_commander_page: tag pages live
    # at json.edhrec.com/pages/tags/<slug>.json with the same document
    # shape; any failure falls back to the HTML scrape below.
    got = _try_fetch_page_payload(f"tags/{urllib.parse.quote(safe_slug)}")
    if got is not None:
        payload, raw_size = got
        page = _page_from_payload(
            f"tag:{safe_slug}", safe_slug, payload, raw_size_bytes=raw_size,
        )
        if _page_has_card_signal(page):
            if cache:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(page.to_json(), encoding="utf-8")
            return page

    # No extra sleep: the JSON probe above already slept for this
    # logical fetch (one polite delay per fetch, not per URL).
    url = f"{EDHREC_BASE}/tags/{urllib.parse.quote(safe_slug)}"
    try:
        html = _http_get_text_with_retry(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        return None
    except (OSError, http.client.HTTPException) as exc:
        # Same rationale as fetch_commander_page: OSError covers
        # URLError/TimeoutError (network-level failures), HTTPException
        # covers resp.read()'s mid-body disconnects (IncompleteRead is
        # not an OSError) — while letting programming errors propagate
        # instead of masquerading as "EDHREC unavailable".
        print(
            f"[edhrec] WARNING: tag-page fetch failed for {safe_slug!r} "
            f"({exc!r}) - continuing without tag signal",
            file=sys.stderr, flush=True,
        )
        return None
    # Reuse the commander-page parser — tag pages have the same
    # __NEXT_DATA__ shape. The ``commander_name`` field on the
    # returned CommanderPage carries the tag slug (no real
    # commander name for tag pages); downstream code that cares
    # about display can grep for ``"slug": tag``.
    page = _parse_commander_page(
        commander_name=f"tag:{safe_slug}",
        slug=safe_slug,
        html=html,
    )
    # Same cache-poisoning guard as fetch_commander_page: a 200-OK
    # challenge page parses to an empty CommanderPage; caching it would
    # zero out this tag's signal for the next 24h. Return it uncached so
    # the next run retries.
    if not _page_has_card_signal(page):
        _warn_empty_parse("tag page", safe_slug)
        return page
    if cache:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(page.to_json(), encoding="utf-8")
    return page


def _page_from_dict(d: dict) -> CommanderPage:
    """Rehydrate a CommanderPage from a cached JSON dict."""
    def card_list(rows):
        return [CardEntry(**r) for r in rows or []]
    return CommanderPage(
        commander_name=d.get("commander_name", ""),
        slug=d.get("slug", ""),
        fetched_at=d.get("fetched_at", ""),
        top_cards=card_list(d.get("top_cards", [])),
        high_synergy_cards=card_list(d.get("high_synergy_cards", [])),
        new_cards=card_list(d.get("new_cards", [])),
        category_lists={
            k: card_list(v)
            for k, v in (d.get("category_lists") or {}).items()
        },
        related_commanders=list(d.get("related_commanders", [])),
        average_deck_url=d.get("average_deck_url"),
        deck_count=d.get("deck_count"),
        raw_size_bytes=int(d.get("raw_size_bytes", 0)),
    )


# --------------------------------------------------------------------------- #
# Card pages (FP-021 build assist, 2026-12-20)
# --------------------------------------------------------------------------- #
# WHY: a commander page says how often a card shows up with the COMMANDER.
# A card page (``json.edhrec.com/pages/cards/<slug>.json``) says how often
# every other card shows up in decks holding THAT card -- the pairwise
# counts EDHREC's "Recs" feature is built on. ``build_assist`` averages
# them over the cards already picked. Owner decision FP21-D1: these public
# pages are the data source, not the undocumented ``POST /api/recs``.
#
# Shape pinned on 220 pages captured 2026-12-20 through the CI lane
# (tests/fixtures/edhrec_card_pages_fp021_2026-12-20.json.xz):
# ``container.json_dict.cardlists`` is ~15 lists of ``{header, tag,
# cardviews}``; each cardview has ``num_decks`` (decks holding both cards)
# and ``potential_decks`` (decks holding the page's card where the other
# card is legal), plus ``lift``. The lists tagged ``topcommanders`` /
# ``newcommanders`` hold COMMANDERS (their cardview ``url`` starts with
# ``/commanders/``), where the two counts mean something else, so they are
# kept out of the co-card lists. ``container.json_dict.card`` describes the
# page's own card (``type_line``, ``num_decks``).

#: cardlist tags on a card page whose rows are commanders, not co-cards.
_CARD_PAGE_COMMANDER_TAGS = frozenset({"topcommanders", "newcommanders"})


@dataclass
class CardPage:
    """Parsed ``/pages/cards/<slug>`` document: the co-played cards of one card."""
    card_name: str
    slug: str
    fetched_at: str
    #: EDHREC's own list header ("Creatures", "High Lift Cards", "Lands" ...)
    #: -> rows. ``CardEntry.inclusion_pct`` here is conditional on the
    #: page's card: num_decks / potential_decks, as a percentage.
    lists: dict[str, list[CardEntry]] = field(default_factory=dict)
    type_line: str = ""
    deck_count: Optional[int] = None
    raw_size_bytes: int = 0

    def co_cards(self) -> dict[str, CardEntry]:
        """Lowercased name -> row, one row per co-card. A card can sit in
        two lists (its type list and "High Lift Cards") with identical
        counts; the first is kept."""
        out: dict[str, CardEntry] = {}
        for rows in self.lists.values():
            for row in rows:
                out.setdefault(row.name.lower(), row)
        return out

    def land_names(self) -> set[str]:
        """Lowercased names from the lists EDHREC itself heads as lands."""
        return {row.name.lower() for header, rows in self.lists.items()
                if "land" in header.lower() for row in rows}

    def to_dict(self) -> dict:
        return asdict(self)


def card_slug(card_name: str) -> str:
    """EDHREC slug for a CARD page. Same rule as ``commander_slug`` (front
    face only, apostrophes/commas/periods dropped, hyphenated) plus accent
    folding: EDHREC slugs are ASCII (``Lim-Dul's Vault`` for the accented
    name), which the commander rule would turn into a hole."""
    return commander_slug(card_name)


def card_page_from_payload(card_name: str, slug: str, payload: dict,
                           raw_size_bytes: int = 0) -> CardPage:
    """Build a CardPage from a json.edhrec.com card document. Tolerant like
    the commander parser: a missing piece is an empty field, not a raise."""
    page = CardPage(card_name=card_name, slug=slug,
                    fetched_at=datetime.now(timezone.utc).isoformat(),
                    raw_size_bytes=raw_size_bytes)
    container = payload.get("container") if isinstance(payload, dict) else None
    json_dict = container.get("json_dict") if isinstance(container, dict) else None
    if not isinstance(json_dict, dict):
        return page
    card = json_dict.get("card")
    if isinstance(card, dict):
        page.type_line = str(card.get("type_line") or card.get("type") or "")
        if isinstance(card.get("num_decks"), int):
            page.deck_count = card["num_decks"]
        if card.get("name"):
            page.card_name = str(card["name"])
    for section in json_dict.get("cardlists") or []:
        if not isinstance(section, dict) or not isinstance(section.get("cardviews"), list):
            continue
        if str(section.get("tag", "")).lower() in _CARD_PAGE_COMMANDER_TAGS:
            continue
        rows = [_entry_from_cardview(cv) for cv in section["cardviews"]
                if isinstance(cv, dict)
                and not str(cv.get("url") or "").startswith("/commanders/")]
        if rows:
            page.lists.setdefault(str(section.get("header", "")), []).extend(rows)
    return page


def _card_page_from_dict(d: dict) -> CardPage:
    return CardPage(
        card_name=d.get("card_name", ""), slug=d.get("slug", ""),
        fetched_at=d.get("fetched_at", ""),
        lists={k: [CardEntry(**r) for r in v or []]
               for k, v in (d.get("lists") or {}).items()},
        type_line=d.get("type_line", ""), deck_count=d.get("deck_count"),
        raw_size_bytes=int(d.get("raw_size_bytes", 0)),
    )


def _card_cache_path(slug: str) -> Path:
    # Own sub-directory: a card and a commander can share a slug (Krenko
    # has both pages) and the two documents are different shapes.
    return CACHE_DIR / "cards" / f"{_safe_cache_stem(slug)}.json"


def card_page_is_cached(card_name: str, ttl_hours: int = CACHE_TTL_HOURS) -> bool:
    """True when ``fetch_card_page(card_name)`` would not touch the network.
    ``build_assist`` uses it to spend its per-session fetch cap (FP21-D3)
    only on cold pages."""
    return _is_cache_fresh(_card_cache_path(card_slug(card_name)), ttl_hours)


def fetch_card_page(card_name: str, cache: bool = True,
                    ttl_hours: int = CACHE_TTL_HOURS) -> Optional[CardPage]:
    """Fetch + parse one card's EDHREC page (24 h disk cache, the shared
    ``REQUEST_SLEEP_SEC`` pause and retry ladder of every other fetch here).

    JSON endpoint only: the HTML fallback the commander fetch has was never
    captured for card pages, so it is not guessed at. Returns ``None`` when
    the page is missing (404 / mis-slugged), the network fails, or the
    document carries no co-cards -- and never caches that.
    """
    slug = card_slug(card_name)
    cache_path = _card_cache_path(slug)
    if cache and _is_cache_fresh(cache_path, ttl_hours):
        try:
            return _card_page_from_dict(json.loads(cache_path.read_text(encoding="utf-8")))
        except _CACHE_READ_ERRORS:
            pass  # corrupt cache entry: fall through to a fresh fetch
    got = _try_fetch_page_payload(f"cards/{urllib.parse.quote(slug)}")
    if got is None:
        return None
    payload, raw_size = got
    page = card_page_from_payload(card_name, slug, payload, raw_size_bytes=raw_size)
    if not page.lists:
        _warn_empty_parse("card page", slug)
        return None
    if cache:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(page.to_dict(), indent=2), encoding="utf-8")
    return page


def conditional_inclusion(page: CardPage, other: str) -> float:
    """P(other | page's card) as a percentage: of the decks running the
    page's card where ``other`` is legal, the share that also run
    ``other``. 0.0 when ``other`` is not in any of the page's lists (the
    lists are EDHREC's top rows per type, so "absent" means "below the
    page's cut-off", which is small but not literally zero)."""
    row = page.co_cards().get(other.lower())
    return row.inclusion_pct if row else 0.0


@dataclass
class AverageDeck:
    """EDHREC's auto-generated 'average deck' for a commander+bracket+budget.
    Lives at `/average-decks/<slug>/<bracket>/<budget>`. Returned as a
    Moxfield-shape dict so it can flow through `to_dck` and `_import_reference`
    unchanged."""
    commander_name: str
    slug: str
    url: str
    bracket_slug: Optional[str]      # "upgraded" / "optimized" / etc.
    budget_slug: Optional[str]       # "expensive" / "budget" / None
    cards: list[CardEntry]           # mainboard + commander, mixed

    def to_moxfield_shape(
        self,
        bracket_int: Optional[int] = None,
        commander_names: Optional[list[str]] = None,
    ) -> dict:
        """Build a Moxfield-shape deck JSON so existing import code can
        consume this without a separate path. The commander(s) ALWAYS land
        in the commanders board and never in [Main].

        Commander handling (bug fix 2026-07-29): EDHREC's average-deck
        cardlist does NOT include the commander itself (verified against
        live payloads — the commander is page chrome, not a deck slot).
        The prior code only *routed* a name-matched card from the payload
        into the commanders board, so real pulls produced .dck files with
        no [Commander] section at all ("no commanders found" downstream).
        Now the commanders board is built explicitly from
        ``commander_names`` (default: ``[self.commander_name]``), whether
        or not the payload happens to list them, and any payload card
        matching a commander (full name or front face — EDHREC uses
        front-face-only names for DFCs) is excluded from [Main] so the
        commander is never duplicated. Partner pairs pass two names and
        get a 98-card mainboard target (``100 - len(commander_names)``,
        the ``dck_utils.main_target`` invariant).

        The one exception is the ``direct_url`` fetch path, whose
        ``commander_name`` is the ``"Unknown"`` sentinel — injecting that
        as a card would corrupt the deck, so it keeps the legacy
        route-by-match behavior (usually: everything in [Main]).

        Basic-land handling (design choice 2026-05-30):
        EDHREC exposes ``num_decks`` ("appears in N decks") for each card but
        does NOT publish a per-basic count. The prior code used
        ``max(1, min(40, num_decks))`` which produced decks with up to 40
        copies of a single popular basic. Instead, we now treat the basics
        that EDHREC lists as the deck's *basic-land slot mix* and distribute
        ``max(0, main_target - non_basic_count)`` copies evenly across them
        (remainder goes to the first-listed basics). When EDHREC lists no
        basics we leave the deck short of the main target rather than
        guessing a color identity — the caller can decide to top up.
        """
        BASIC_TYPES = {
            "forest", "island", "plains", "mountain", "swamp", "wastes",
        }
        names = [
            n.strip() for n in (commander_names or [self.commander_name])
            if n and n.strip()
        ]
        # ``fetch_average_deck(direct_url=...)`` doesn't know the commander
        # and stores the "Unknown" sentinel — never inject that as a card.
        inject = bool(names) and names != ["Unknown"]

        def _name_keys(name: str) -> set[str]:
            """Lowercased match keys: full name + front face (DFC/EDHREC
            front-face convention, mirrors ``commander_slug``)."""
            lc = name.lower()
            return {lc, lc.split("//")[0].strip()}

        cmdr_keys: set[str] = set()
        if inject:
            for n in names:
                cmdr_keys |= _name_keys(n)

        def _is_commander(card_name: str) -> bool:
            return bool(_name_keys(card_name) & cmdr_keys)

        commanders: dict[str, dict] = {}
        if inject:
            for i, n in enumerate(names):
                commanders[f"cmdr-{i}"] = {
                    "quantity": 1,
                    "card": {"name": n, "set": "", "cn": ""},
                }
        mainboard: dict[str, dict] = {}

        # Legal mainboard size: 100 total minus the command zone (99 for a
        # single commander, 98 for partners; assume 1 when uninjectable).
        main_target = 100 - (len(commanders) or 1)

        # Pre-pass: count non-basic mainboard entries + collect basics in
        # the order EDHREC listed them.
        non_basic_count = 0
        listed_basics: list[int] = []  # indices into self.cards
        for i, card in enumerate(self.cards):
            lc = card.name.lower()
            if _is_commander(card.name):
                continue
            if lc in BASIC_TYPES:
                listed_basics.append(i)
            else:
                non_basic_count += 1

        # Even split of the remaining slots across the listed basics. Every
        # listed basic gets an explicit quantity (possibly 0 when the
        # non-basic load already meets/exceeds the target) so the prior
        # 40-cap behavior never re-emerges via the default.
        basic_target = max(0, main_target - non_basic_count)
        basic_qty_by_idx: dict[int, int] = {idx: 0 for idx in listed_basics}
        if listed_basics and basic_target > 0:
            n = len(listed_basics)
            base, remainder = divmod(basic_target, n)
            for rank, idx in enumerate(listed_basics):
                basic_qty_by_idx[idx] = base + (1 if rank < remainder else 0)

        for i, card in enumerate(self.cards):
            if _is_commander(card.name):
                # Already represented in the commanders board — a payload
                # copy must not ALSO occupy a [Main] slot.
                continue
            entry = {
                "quantity": 1,
                "card": {
                    "name": card.name,
                    "set": "",
                    "cn": "",
                },
            }
            if i in basic_qty_by_idx:
                entry["quantity"] = basic_qty_by_idx[i]
            # Non-basics keep qty=1 (singleton format).
            mainboard[f"main-{i}"] = entry
        return {
            "name": f"EDHREC Average - {self.commander_name}"
                    + (f" ({self.bracket_slug})" if self.bracket_slug else "")
                    + (f"/{self.budget_slug}" if self.budget_slug else ""),
            "publicId": None,  # Not a Moxfield deck.
            "format": "commander",
            "bracket": bracket_int,
            "boards": {
                "commanders": {"cards": commanders},
                "mainboard": {"cards": mainboard},
            },
        }


# Map our integer bracket → EDHREC's URL slug.
#
# 2026-12-22 (BR-D4): after WotC's bracket update of 2026-12-14 EDHREC
# links its bracket pages as ``/bracket-<n>`` and names them Exhibition,
# Battlecruiser, Clash, High-Power and Unlimited. The old named slugs
# (``exhibition`` / ``core`` / ``upgraded`` / ``optimized`` / ``cedh``)
# still answer, but with FROZEN pre-update data: captured the same day for
# Trostani, ``/upgraded`` counted 1,187 decks where ``/bracket-3`` counts
# 4,244 (and the live page's "Bracket 3: Clash" says 4,244). Requests use
# the new slugs; the old ones are kept only to read back cache entries
# and pasted URLs. Evidence: tests/fixtures/edhrec_bracket_slugs_2026-12-22.json.
BRACKET_SLUG: dict[int, str] = {n: f"bracket-{n}" for n in range(1, 6)}

#: EDHREC's slugs before the 2026-12-14 update. Never requested (the pages
#: are stale); recognised so an old cache entry or URL maps to its bracket.
LEGACY_BRACKET_SLUG: dict[int, str] = {
    1: "exhibition",
    2: "core",
    3: "upgraded",
    4: "optimized",
    5: "cedh",
}


def bracket_from_slug(slug: Optional[str]) -> Optional[int]:
    """The bracket an EDHREC bracket slug names, new or legacy; None if
    it names none. A legacy slug's number is the pre-update bracket."""
    if not slug:
        return None
    for table in (BRACKET_SLUG, LEGACY_BRACKET_SLUG):
        for n, s in table.items():
            if s == slug:
                return n
    return None


def _walk_for_average_deck_cards(node) -> list[CardEntry]:
    """Find the cardlist that represents the average deck itself. EDHREC's
    average-deck pages typically have ONE big cardlist (the deck contents)
    where every entry has a num_decks count near 100 (since it's "this many
    of the average deck's slots are this card"). Distinct from the commander
    page's many small cardlists per category."""
    out: list[CardEntry] = []
    seen: set[str] = set()

    def _walk(n):
        if isinstance(n, dict):
            # An average-deck card list looks like a `cardviews` array under
            # any object that also has cards in it. The cardviews inside
            # average-deck pages have `name` and either `num_decks` or
            # similar count.
            views = n.get("cardviews")
            if isinstance(views, list):
                for cv in views:
                    if not isinstance(cv, dict):
                        continue
                    name = str(cv.get("name", cv.get("sanitized", ""))).strip()
                    if not name or name.lower() in seen:
                        continue
                    seen.add(name.lower())
                    entry = _entry_from_cardview(cv)
                    entry.name = name
                    out.append(entry)
            for v in n.values():
                _walk(v)
        elif isinstance(n, list):
            for item in n:
                _walk(item)

    _walk(node)
    return out


def fetch_average_deck(
    commander_or_slug: str,
    bracket: Optional[int] = None,
    budget: Optional[str] = None,
    direct_url: Optional[str] = None,
    cache: bool = True,
    ttl_hours: int = CACHE_TTL_HOURS,
) -> Optional[AverageDeck]:
    """Fetch EDHREC's average deck.

    Three call shapes:
      1. `direct_url=...` (e.g. user passed an EDHREC URL on the CLI) —
         fetch that exact URL.
      2. `bracket=N, budget=X` — build URL `/average-decks/<slug>/<bracket-slug>/<budget>`.
      3. `bracket=N` — build URL `/average-decks/<slug>/<bracket-slug>` and
         try without the budget tier.
      4. Bare commander — fall back to `/average-decks/<slug>`.

    Returns None if no average deck is published for the request OR the page
    has no parseable cardlist. Tries the json.edhrec.com twin of the page
    first (for ``direct_url`` the path is lifted off the given URL), HTML
    scrape as fallback."""
    if direct_url:
        url = direct_url
        slug_from_url = urllib.parse.urlparse(direct_url).path
    else:
        slug = commander_slug(commander_or_slug)
        bracket_slug = BRACKET_SLUG.get(bracket) if bracket else None
        path = f"/average-decks/{slug}"
        if bracket_slug:
            path += f"/{bracket_slug}"
            if budget:
                path += f"/{budget}"
        url = f"{EDHREC_BASE}{path}"
        slug_from_url = path

    cache_key = re.sub(r"[^a-z0-9]+", "_", slug_from_url.lower()).strip("_")[:120] or "avg"
    if direct_url:
        # A pasted URL has no commander name ("Unknown" below), so it
        # must not share a cache file with the commander fetch of the
        # same path: that fetch would read back a deck with no
        # commander. Own key: a "url" marker plus the host.
        host = urllib.parse.urlparse(direct_url).netloc
        cache_key = re.sub(
            r"[^a-z0-9]+", "_", f"url_{host}_{cache_key}".lower(),
        ).strip("_")[:140]
    cache_path = CACHE_DIR.parent / "edhrec_avg" / f"{cache_key}.json"
    if cache and _is_cache_fresh(cache_path, ttl_hours):
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            return AverageDeck(
                commander_name=data["commander_name"],
                slug=data["slug"],
                url=data["url"],
                bracket_slug=data.get("bracket_slug"),
                budget_slug=data.get("budget_slug"),
                cards=[CardEntry(**c) for c in data["cards"]],
            )
        except _CACHE_READ_ERRORS:
            pass  # Fall through to fresh fetch.

    # JSON-first: the average-deck document lives at
    # json.edhrec.com/pages/<same-path>.json. For direct_url fetches the
    # probe path is derived via _json_twin_path, which returns None for
    # URL shapes that have no JSON twin (arbitrary pasted links) — those
    # skip straight to fetching the URL as given instead of paying a
    # guaranteed-miss probe first. Any probe failure — or a payload with
    # no parseable cardlist — falls back to the HTML scrape below.
    if direct_url:
        json_path: Optional[str] = _json_twin_path(direct_url)
    else:
        json_path = slug_from_url.strip("/")
    got = _try_fetch_page_payload(json_path) if json_path else None
    if got is not None:
        cards = _walk_for_average_deck_cards(got[0])
        if cards:
            deck = AverageDeck(
                commander_name=(
                    commander_or_slug if direct_url is None else "Unknown"
                ),
                slug=commander_slug(commander_or_slug) if direct_url is None else "",
                url=url,
                bracket_slug=BRACKET_SLUG.get(bracket) if bracket else None,
                budget_slug=budget,
                cards=cards,
            )
            if cache:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps({
                    "commander_name": deck.commander_name,
                    "slug": deck.slug,
                    "url": deck.url,
                    "bracket_slug": deck.bracket_slug,
                    "budget_slug": deck.budget_slug,
                    "cards": [asdict(c) for c in deck.cards],
                }, indent=2), encoding="utf-8")
            return deck

    try:
        # One polite delay per logical fetch: when the JSON probe ran it
        # already slept; only sleep here when the probe was skipped
        # (a direct_url shape with no JSON twin).
        if not json_path:
            time.sleep(REQUEST_SLEEP_SEC)
        html = _http_get_text_with_retry(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        return None
    except (OSError, http.client.HTTPException) as exc:
        # Same narrowing as the other fetchers: OSError covers
        # URLError/TimeoutError, HTTPException covers mid-body
        # disconnects from resp.read(); programming errors propagate.
        print(
            f"[edhrec] WARNING: average-deck fetch failed for {url!r} "
            f"({exc!r}) - continuing without average-deck signal",
            flush=True,
        )
        return None

    # Nothing below caches an empty result (both early returns skip the
    # cache write), so a challenge page here can't poison the cache —
    # but warn anyway so "no average deck" is distinguishable from
    # "EDHREC served us an interstitial" in the logs.
    try:
        next_data = _extract_next_data(html)
    except ValueError:
        _warn_empty_parse("average-deck page", cache_key)
        return None

    cards = _walk_for_average_deck_cards(next_data)
    if not cards:
        return None

    deck = AverageDeck(
        commander_name=commander_or_slug if direct_url is None else "Unknown",
        slug=commander_slug(commander_or_slug) if direct_url is None else "",
        url=url,
        bracket_slug=BRACKET_SLUG.get(bracket) if bracket else None,
        budget_slug=budget,
        cards=cards,
    )

    if cache:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps({
            "commander_name": deck.commander_name,
            "slug": deck.slug,
            "url": deck.url,
            "bracket_slug": deck.bracket_slug,
            "budget_slug": deck.budget_slug,
            "cards": [asdict(c) for c in deck.cards],
        }, indent=2), encoding="utf-8")

    return deck


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("Usage: edhrec_client.py <commander-name-or-slug>")
        sys.exit(2)
    page = fetch_commander_page(" ".join(sys.argv[1:]))
    if page is None:
        print(json.dumps({"error": "no EDHREC page found (unknown commander, "
                          "bad slug, or fetch failed)"}))
        sys.exit(1)
    print(json.dumps({
        "commander": page.commander_name,
        "slug": page.slug,
        "deck_count": page.deck_count,
        "top_card_count": len(page.top_cards),
        "high_synergy_count": len(page.high_synergy_cards),
        "first_5_top_cards": [c.name for c in page.top_cards[:5]],
        "average_deck_url": page.average_deck_url,
    }, indent=2))
