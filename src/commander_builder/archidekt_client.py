"""Archidekt deck-search client — the reference corpus' third source.

FP-015 bubble slice follow-up (operator direction 2026-07-25: ground
"what good decks look like" in Moxfield + EDHREC "and some other
site"). Archidekt is that site: its public JSON API needs no auth and
carries a per-deck ``edhBracket`` field the other sources lack.

API shapes (probed live 2026-07-25 with the project User-Agent):

- **Search**: ``GET archidekt.com/api/decks/v3/?commanderName=<name>
  &orderBy=-viewCount&pageSize=N`` →
  ``{count, results: [{id, name, size, edhBracket, deckFormat, ...}]}``.
  ``edhBracket`` is 1-5 or null (most decks are null — treat null as
  "unknown", never as a mismatch).
- **Detail**: ``GET archidekt.com/api/decks/<id>/`` →
  ``{cards: [{quantity, categories: [<name>, ...],
  card: {collectorNumber, edition: {editioncode},
  oracleCard: {name, layout, faces}}}],
  categories: [{name, isPremier, includedInDeck, ...}]}``. Category
  membership is the deck's own board semantics — the ``includedInDeck``
  FLAG decides, never the category's name.

WHAT A REAL DETAIL RESPONSE ACTUALLY LOOKS LIKE (R2-P18, 2026-08-20).
Everything above was probed by hand; the adapter below was then tested
only against synthesized shapes, which is exactly the setup where a wrong
assumption survives a green suite. Deck 24864897 ("Hazel demands
Sacrifice", 98 entries) was captured live and trimmed into
``tests/fixtures/archidekt_deck_shape.json``. What it corrected:

- **``includedInDeck`` is per-deck user state, NOT a property of the
  category's name.** This deck's ``Sideboard`` category carries
  ``includedInDeck: true`` — the old claim here ("Maybeboard/Sideboard
  carry ``includedInDeck: false``") is simply false, and any future
  name-based shortcut would import that deck's sideboard as maindeck.
  ``Maybeboard`` was the only excluded category in the capture.
- **Commanders are marked by the card-level category string
  ``"Commander"``**, matching a deck-level category that is the only one
  with ``isPremier: true``. There is no top-level ``commander`` field.
- **Entry categories stack**: a maybeboarded card carries BOTH, e.g.
  ``["Maybeboard", "Tokens"]`` — so exclusion has to test EVERY category
  on the entry (it does), not just the first.
- **``quantity`` is a real multiplier** (11x Forest, 9x Swamp in the
  capture) and must survive into the ``.dck``.
- **``collectorNumber`` is a string and is not always numeric**: The List
  printings come back as ``"M20-193"`` / ``"HOU-77"`` with
  ``editioncode: "plst"``.
- **Most non-``normal`` layouts need no special handling here**: the
  capture's one ``layout: "class"`` card (Ninja Teen) carries a single
  ``oracleCard.name`` and ``faces: []`` like every other entry.
  Double-faced layouts DO — see the next block.

DOUBLE-FACED CARDS (R2-P18 follow-up, 2026-08-27). The gap the block
above left open ("no modal-DFC/transform card was in this deck") was
closed by a second live capture: deck 5273595 ("From Cute to Brute -
Secret Lair Drop"), 100 entries — 53 ``normal``, 25 ``transform``, 22
``modal_dfc`` — trimmed into
``tests/fixtures/archidekt_deck_mdfc_shape.json``. It was not a
formality; it found a real bug:

- **A DFC's ``oracleCard.name`` IS the joined ``"Front // Back"``
  string**, and ``oracleCard.faces`` is a 2-element list whose
  ``[0].name`` is the front face. Plain entries keep ``faces: []``, and
  both shapes appear in the SAME response — the discriminator is
  per-entry ``layout``, not per-deck.
- **Forge, and every ``.dck`` reader in this project, names a DFC by its
  FRONT FACE.** The adapter used to emit the joined string, so an
  Archidekt import wrote the card line
  ``1 Bala Ged Recovery // Bala Ged Sanctuary|PLST|ZNR-180`` where Forge
  wants ``1 Bala Ged Recovery|PLST|ZNR-180``. Fixed in
  :func:`_entry_name`, which carries the evidence.
- **A commander can itself be an MDFC**: this deck's is Esika, God of
  the Tree // The Prismatic Bridge, i.e. ``categories: ["Commander"]``
  and ``layout: "modal_dfc"`` on one entry. Commander detection is
  category-driven and unaffected — but the ``[Commander]`` line is a
  ``.dck`` card line like any other and gets the same front-face
  treatment.
- STILL UNPINNED: no split / adventure / flip card is in either capture,
  so whether Archidekt's ``name`` for those is the card's own full name
  stays unverified. They are left untouched rather than guessed.
- **``description`` is a Quill Delta JSON string**, not prose — see
  ``tests/fixtures/hazel_primer.md``. Since FP-018.1 (2026-08-27)
  :func:`to_deck_json` passes it through RAW; rendering lives in
  ``primer``.
- **``intentionallySkippedCardData``** (false in the capture) is the API
  telling you the response omitted card data — see :func:`fetch_deck`.

Same degrade-don't-die contract as the other clients: every CORPUS
function returns an empty result on network/shape failure rather than
raising, and ``fetch_json`` is injectable so tests stay offline. The
single-deck import lane added 2026-08-17 (decision C3) is the documented
exception — see :func:`fetch_deck`.

WHAT THIS CLIENT COVERS, AND WHAT IT DOESN'T (decision C3, 2026-08-17).
Archidekt is the resilience lane for Moxfield, not a replacement:

- **Single-deck import** — full parity. ``parse_deck_id`` /
  ``fetch_deck`` / ``to_deck_json`` feed ``moxfield_import.import_deck``'s
  ``source="archidekt"`` path, which then runs the same render, dedupe,
  destination and metadata-merge code as a Moxfield import.
- **Commander-keyed reference decks** — partial. ``fetch_top_decks``
  ranks by ``viewCount`` (Archidekt exposes no like count) and can only
  SOFT-filter bracket, because ``edhBracket`` is null on most decks.
- **Bulk harvest by bracket** — NO equivalent. Archidekt's search has no
  reliable bracket axis to page through, so the opponent-pool harvest
  stays Moxfield-only.
- **Top-likes search** — NO equivalent (no like count in the API).
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional

BASE = "https://archidekt.com/api"
USER_AGENT = (
    "commander-builder/0.1 (+https://github.com/LlamaAdam/commander-builder)"
)

#: Default number of reference decks to pull. Each deck is one detail
#: GET, so this is also the request budget for a cold corpus build —
#: deliberately smaller than the Moxfield default (50).
DEFAULT_N = 25

#: Skip obviously-partial decks (a "Commander deck" with 30 cards is a
#: draft in progress, not a reference build).
MIN_DECK_SIZE = 60

#: Retry budget for rate-limited / transient-5xx requests. A couple of
#: retries, smaller than EDHREC's (3): a cold corpus build issues up to
#: ~26 sequential GETs, so a hard-down Archidekt must not multiply into
#: minutes of backoff.
MAX_RETRIES = 2
RETRY_BASE_DELAY_SEC = 1.0

#: ``fetch_top_decks`` stops asking for deck details after this many
#: failures in a row: a search page lists up to 100 decks, and a source
#: that is down must not be asked 100 times (one connect timeout each).
MAX_CONSECUTIVE_DETAIL_FAILURES = 3

# Same transient set as edhrec_client: 429 is rate-limiting (honor
# Retry-After), 5xx is server-side weather. Other 4xx (404, 400, 403)
# are deterministic — retrying can't help, raise immediately.
_RETRYABLE_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


def _http_get_json(url: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def _get_json_with_retry(
    get: Callable[[str], dict],
    url: str,
    max_retries: int = MAX_RETRIES,
    base_delay: float = RETRY_BASE_DELAY_SEC,
) -> dict:
    """Call ``get(url)`` with backoff on 429/5xx HTTPError.

    Mirrors edhrec_client's ``_http_get_text_with_retry`` house pattern
    (Retry-After honored and clamped, else exponential backoff, one
    stderr line per retry) but wraps the injectable ``get`` seam so
    tests exercise it with canned responses, and retries ONLY
    HTTPError: network-level failures (URLError/OSError) propagate
    immediately — the caller's degrade-don't-die handling owns those,
    and stacking sleeps onto a dead network would triple the corpus
    build's failure latency.
    """
    from .edhrec_client import MAX_RETRY_AFTER_SEC, _parse_retry_after

    last_exc: Optional[urllib.error.HTTPError] = None
    for attempt in range(max_retries + 1):
        try:
            return get(url)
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
            f"[archidekt] retry {attempt + 1}/{max_retries} after "
            f"HTTP {last_exc.code} - sleeping {delay:.1f}s",
            file=sys.stderr, flush=True,
        )
        time.sleep(delay)
    assert last_exc is not None  # the loop only exits via return or here
    raise last_exc


def _failure_label(exc: BaseException) -> str:
    """Short, URL-free description of a failed request for a log line."""
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return f"HTTP {code}"
    return type(exc).__name__


def _excluded_categories(deck_json: dict) -> set[str]:
    """Lowercased category names whose cards are NOT in the playable deck.

    Archidekt's board semantics live in the deck's own category list, and
    the ``includedInDeck`` FLAG is the whole rule. Do not shortcut it by
    name: in the real capture (R2-P18, deck 24864897, 2026-08-20) the
    ``Sideboard`` category carries ``includedInDeck: true`` while
    ``Maybeboard`` carries false — the flag is per-deck user state, so a
    name-based rule would silently import that deck's sideboard.
    """
    excluded: set[str] = set()
    for cat in deck_json.get("categories") or []:
        if isinstance(cat, dict) and cat.get("includedInDeck") is False:
            name = (cat.get("name") or "").strip().lower()
            if name:
                excluded.add(name)
    return excluded


def _split_boards(deck_json: dict) -> tuple[list[dict], list[dict]]:
    """``(commander_entries, mainboard_entries)`` from a detail JSON.

    ONE walk, ONE notion of "counts as part of the deck", shared by the
    corpus reader (:func:`extract_mainboard`) and the single-deck importer
    (:func:`to_deck_json`) — the two used to be able to disagree about a
    Maybeboard card, which would have meant the imported ``.dck`` and the
    reference corpus read the same URL differently.

    An entry counts iff ``quantity`` > 0 and none of its categories is
    excluded at the deck level. An entry in the ``Commander`` category is
    a commander; everything else that counts is mainboard. A card with NO
    categories is mainboard (Archidekt leaves categories empty for plain
    entries).
    """
    excluded = _excluded_categories(deck_json)
    commanders: list[dict] = []
    mainboard: list[dict] = []
    for entry in deck_json.get("cards") or []:
        if not isinstance(entry, dict):
            continue
        if not entry.get("quantity"):
            continue
        cats = [str(c).strip().lower()
                for c in (entry.get("categories") or [])]
        if any(c in excluded for c in cats):
            continue
        if "commander" in cats:
            commanders.append(entry)
        else:
            mainboard.append(entry)
    return commanders, mainboard


#: Archidekt ``oracleCard.layout`` values for cards with TWO PHYSICAL
#: FACES, whose ``name`` is the joined ``"Front // Back"`` string.
#:
#: Exactly the two layouts the MDFC capture proves (R2-P18 follow-up,
#: deck 5273595, 2026-08-27: 53 ``normal`` / 25 ``transform`` / 22
#: ``modal_dfc``). Other ``//``-bearing layouts are deliberately absent
#: rather than guessed — see :func:`_entry_name`.
_TWO_FACED_LAYOUTS = frozenset({"transform", "modal_dfc"})


def _entry_name(entry: dict) -> str:
    """The card name to write into a ``.dck`` / hand to the corpus.

    For a double-faced card that is the FRONT FACE ALONE, not
    Archidekt's joined ``"Front // Back"`` string.

    WHY (R2-P18 follow-up, 2026-08-27). The MDFC gap the 2026-08-20
    capture left open turned out to hide a real bug: this function
    returned ``oracleCard.name`` verbatim, so every double-faced card in
    an Archidekt import rendered as
    ``1 Bala Ged Recovery // Bala Ged Sanctuary|PLST|ZNR-180``. Forge
    names a DFC by its front face, and so does every reader in this
    project:

    - ``forge_cards_loader``: a DFC's script carries the FRONT face on
      its first ``Name:`` line, and ``CardsLoader`` keeps a whole
      front-face-slug → full-slug fallback index (``_build_dfc_index``)
      that exists for one reason — "``.dck`` files reference cards by
      front-face name only" (verified 2026-05-19 against the shipped
      ``cardsfolder.zip``). That corpus is the supported-name universe
      ``web/routes_dashboard._sim_coverage`` checks a deck against, and
      it is the same corpus whose misses become Forge's "An unsupported
      card was requested" at sim time.
    - ``deck_health._MDFC_LANDS`` — read through ``consistency`` and
      ``card_score.is_mdfc_land`` — is keyed on the lowercase FRONT-face
      name (``"bala ged recovery"``) and matched against names parsed
      straight out of ``.dck`` lines. The joined string misses it: 14 of
      the MDFC capture's cards are on that curated list and ALL 14 were
      counted as zero modal lands — a manabase report silently short by
      the entire Pathway package.
    - ``oracle_store`` writes bulk snapshots under a front-face alias
      because "deck files name DFC / split / adventure cards by their
      front face"; ``bubble_analysis`` matches corpus names against the
      user's deck names lowercased, so a corpus keyed ``"A // B"``
      scores zero reference support for every DFC the user actually
      plays. Both lanes share this function, so both are fixed at once.

    KEYED ON LAYOUT + ``faces``, NEVER ON SPLITTING ``"//"``. The
    separator is overloaded: EDHREC joins partner PAIRS with it
    (``premade_import._commander_card_names`` — "Frodo, Adventurous
    Hobbit // Sam, Loyal Attendant" is TWO cards), and split / adventure
    cards carry it inside one card's real name. Only the layouts the
    capture actually proves get reduced; a split or adventure entry —
    none is in this deck — passes through untouched rather than being
    guessed at, the same discipline the fixtures follow.

    The ``//`` split survives only as a drift fallback for the shape
    "layout says two-faced but ``faces`` is empty", which no healthy
    capture contains: better a front face derived from the name than a
    ``.dck`` line Forge cannot resolve.
    """
    oracle = ((entry.get("card") or {}).get("oracleCard") or {})
    name = (oracle.get("name") or "").strip()
    if oracle.get("layout") not in _TWO_FACED_LAYOUTS:
        # Any other two-part name (adventure, flip, ...) goes by what
        # the local card cache says about it, never by this entry's
        # unverified ``layout`` string: a split card keeps both halves,
        # the rest go by the front face, and a name with no card data
        # is left as it came (2026-12-28, ``forge_names``).
        from .forge_names import forge_card_name
        return forge_card_name(name)
    faces = oracle.get("faces") or []
    if faces and isinstance(faces[0], dict):
        front = (faces[0].get("name") or "").strip()
        if front:
            return front
    return name.split("//")[0].strip() or name


def extract_mainboard(deck_json: dict) -> list[str]:
    """Pull the playable-deck card names out of an Archidekt detail JSON.

    Commanders are excluded — the corpus wants the 99; the commander is
    the query key, not a data point. See :func:`_split_boards` for the
    membership rules.

    ONE NAME PER ENTRY, not per copy: the real capture's 81 in-deck
    entries sum to 99 cards (11x Forest, 9x Swamp), and this returns 81
    names. Deliberate — ``bubble_analysis`` folds each list into a
    ``frozenset`` of card keys, so duplicates would be discarded anyway.
    A caller that needs deck SIZE must not count this list (R2-P18,
    2026-08-20).
    """
    _, mainboard = _split_boards(deck_json)
    return [n for n in (_entry_name(e) for e in mainboard) if n]


# ---------------------------------------------------------------------------
# Single-deck import lane (decision C3, 2026-08-17)
# ---------------------------------------------------------------------------
#
# WHY THIS EXISTS: essentially all deck acquisition rides
# ``api2.moxfield.com`` — an UNDOCUMENTED private API. One ToS change, one
# CDN rule or one schema rename strands single-deck import, bracket-peer
# references and the meta-test reference pull at the same moment, with no
# second lane. Archidekt's API is public and documented, so this module
# becomes the fallback lane for the one capability a user cannot work
# around by hand: getting THEIR deck into Forge.
#
# Scope is deliberately the CLIENT layer only. There is no way to map a
# Moxfield deck id onto an Archidekt one (different sites, different decks,
# no shared identifier), so this is not an automatic rescue of a Moxfield
# URL — it is a swappable source the user points at their Archidekt copy.

#: Deck ids in an Archidekt URL are numeric:
#: ``archidekt.com/decks/1234567/my-deck-slug``. The slug is decoration.
_DECK_URL_RE = re.compile(r"/decks/(\d+)")


def is_archidekt_url(url_or_id: str) -> bool:
    """True when the string is recognizably an Archidekt deck URL.

    Host match only — a BARE numeric id is deliberately not claimed here,
    because a bare id is exactly what a Moxfield-shaped call site passes.
    Source selection is the caller's decision; this only answers "is this
    unambiguously Archidekt".
    """
    return "archidekt.com" in (url_or_id or "").lower()


def parse_deck_id(url_or_id: str) -> str:
    """Accept a full Archidekt URL or a bare deck id; return the id.

    Mirrors ``moxfield_import.parse_deck_id`` so the two importer lanes
    take the same shape of user input.
    """
    text = (url_or_id or "").strip()
    m = _DECK_URL_RE.search(text)
    if m:
        return m.group(1)
    if text.isdigit():
        return text
    # R3 W-06 (2026-09-03): the raw input used to pass through and be
    # spliced into ``/api/decks/<id>/``; an Archidekt id is digits only.
    raise ValueError(
        f"not an Archidekt deck URL or id: {text[:80]!r} (expected "
        f"https://archidekt.com/decks/<number> or a bare number)"
    )


def fetch_deck(
    deck_id: str,
    *,
    fetch_json: Optional[Callable[[str], dict]] = None,
) -> dict:
    """Fetch one deck's detail JSON. RAISES on failure, unlike the corpus
    functions above.

    The degrade-don't-die contract belongs to bulk corpus reads, where one
    dead deck out of 25 is noise. A single-deck import has no such
    redundancy: swallowing the error here would write an empty ``.dck``
    and call it success, which is exactly the silent failure the project's
    working principles forbid. Retries still apply (429/5xx).

    Raises :class:`ValueError` when the payload sets
    ``intentionallySkippedCardData``: a 200 with the card data omitted.

    WHY (R2-P18, 2026-08-20): the real capture
    (``tests/fixtures/archidekt_deck_shape.json``) carries this key —
    false there, so the deck was complete — which is the API stating out
    loud that it CAN return a deck whose card data it deliberately left
    out. Down that path every entry loses its ``oracleCard.name``,
    :func:`to_deck_json` drops every nameless entry, and the importer
    writes a 0-card ``.dck`` and prints "Wrote ... (0 commander + 0
    main)" as if it had worked. The exact silent success this function's
    raise-don't-degrade contract exists to prevent, so it is checked here
    rather than left to the caller. The corpus lane is untouched: it
    calls ``_get_json_with_retry`` directly and a skipped-data deck just
    yields no names, which is a degrade, not a lie.
    """
    get = fetch_json or _http_get_json
    payload = _get_json_with_retry(
        get, f"{BASE}/decks/{parse_deck_id(deck_id)}/")
    if isinstance(payload, dict) and payload.get(
            "intentionallySkippedCardData"):
        raise ValueError(
            f"Archidekt returned deck {parse_deck_id(deck_id)} with "
            f"intentionallySkippedCardData=true - the response omits the "
            f"card data, so importing it would write an empty deck. "
            f"Retry, or export the deck from Archidekt by hand."
        )
    return payload


def deck_bracket(deck_json: dict) -> int:
    """Archidekt's ``edhBracket`` as a 1-5 int, or 0 for unknown.

    Most decks leave it null. 0 is the same "unknown" value
    ``moxfield_import.resolve_bracket`` returns, so the filename tag comes
    out as ``[B?]`` and every bracket-aware consumer treats the deck the
    same way it treats an unbracketed Moxfield import.
    """
    value = deck_json.get("edhBracket")
    try:
        n = int(value)
    except (TypeError, ValueError):
        return 0
    return n if 1 <= n <= 5 else 0


def to_deck_json(deck_json: dict) -> dict:
    """Adapt an Archidekt detail JSON to the project's internal deck shape.

    That internal shape happens to be Moxfield's response shape — not
    because Moxfield is privileged, but because it is what
    ``moxfield_import.to_dck`` / ``card_line`` / ``deck_destination``
    already consume, and ``premade_import`` already treats it as the
    interchange format between sources ("Moxfield-shape deck JSON"). One
    adapter here is the whole cost of making the importer source-agnostic;
    the alternative — a second renderer — would fork the ``.dck`` writer,
    and with it the C0-control-character sanitizing and the printing
    (set/collector-number) handling.

    ``publicId`` is deliberately NOT set: an Archidekt id is not a
    Moxfield publicId and stamping one into the ``Moxfield=`` line would
    poison the re-import dedupe index. The importer records provenance as
    ``Archidekt=<id>`` / ``Source=archidekt`` instead.

    ``description`` passes through RAW (FP-018.1, 2026-08-27) — the Quill
    Delta JSON string exactly as the API returned it. This client stays a
    client: rendering the Delta to text is ``primer``'s job, and handing
    the importer the raw field means the render happens once, at the one
    place that decides whether a sidecar gets written.
    """
    commanders, mainboard = _split_boards(deck_json)

    def _mox_entry(entry: dict) -> dict:
        card = entry.get("card") or {}
        edition = card.get("edition") or {}
        return {
            "quantity": entry.get("quantity", 1),
            "card": {
                "name": _entry_name(entry),
                "set": (edition.get("editioncode") or "").strip(),
                "cn": str(card.get("collectorNumber") or "").strip(),
            },
        }

    def _board(entries: list[dict]) -> dict:
        return {"cards": {
            f"{i}": _mox_entry(e) for i, e in enumerate(entries)
            if _entry_name(e)
        }}

    # An entry with no ``oracleCard.name`` is unrenderable and gets
    # dropped above. Say so — WHY (R2-P18, 2026-08-20): the real capture
    # has a ``customCards`` list (empty for this deck) and an
    # ``intentionallySkippedCardData`` flag, i.e. two documented ways for
    # the API to hand back entries this adapter cannot name. Dropping
    # them quietly turns "we lost 12 cards" into a deck that merely looks
    # short, which no downstream consumer can tell from a 76-card
    # brew. One stderr line, never an exception: the import still
    # produces the cards it CAN name, and the user gets told what is
    # missing. ``fetch_deck`` owns the all-or-nothing case.
    counted = commanders + mainboard
    nameless = sum(1 for e in counted if not _entry_name(e))
    if nameless:
        print(
            f"[archidekt] WARN: {nameless} of {len(counted)} in-deck "
            f"entries have no oracleCard name and were dropped - the "
            f"imported deck is incomplete (custom cards, or a response "
            f"with card data omitted).",
            file=sys.stderr, flush=True,
        )

    return {
        "name": (deck_json.get("name") or "").strip() or "Untitled",
        "format": "commander",
        # Raw Quill Delta string (or whatever the API sent) — see the
        # docstring. Only set when non-empty so consumers can key on
        # plain truthiness.
        **({"description": deck_json["description"]}
           if deck_json.get("description") else {}),
        # ``resolve_bracket`` reads this key first; 0 stays unset so it
        # falls through to its own "unknown" default rather than being
        # handed an out-of-range int.
        **({"bracket": deck_bracket(deck_json)}
           if deck_bracket(deck_json) else {}),
        "boards": {
            "commanders": _board(commanders),
            "mainboard": _board(mainboard),
        },
    }


def fetch_top_decks(
    commander: str,
    bracket: Optional[int] = None,
    n: int = DEFAULT_N,
    *,
    fetch_json: Optional[Callable[[str], dict]] = None,
) -> list[list[str]]:
    """Return up to ``n`` mainboard card-name lists for ``commander``,
    most-viewed first.

    ``bracket`` soft-filters: a search hit whose ``edhBracket`` is SET
    and differs is skipped; null (the common case) always passes —
    strict filtering would starve the corpus. A non-numeric
    ``edhBracket`` (API drift) drops that hit only — never the whole
    source. Individual detail-fetch failures skip that deck; a search
    failure returns ``[]``. 429/5xx responses get a couple of retries
    (Retry-After honored) before either verdict.
    """
    if n <= 0:
        return []
    get = fetch_json or _http_get_json
    params = {
        "commanderName": commander,
        "orderBy": "-viewCount",
        # Overshoot the goal so bracket mismatches, partial decks, and
        # fetch failures don't shrink the result below n.
        "pageSize": str(min(max(n * 2, 50), 100)),
    }
    url = f"{BASE}/decks/v3/?{urllib.parse.urlencode(params)}"
    try:
        payload = _get_json_with_retry(get, url)
    except Exception as exc:  # noqa: BLE001 — search outage = empty corpus source
        print(
            f"[archidekt] deck search for {commander!r} failed "
            f"({_failure_label(exc)}) - continuing without Archidekt decks",
            file=sys.stderr, flush=True,
        )
        return []
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        results = []
    if not results:
        # Said out loud: an empty answer here is how a commander name
        # Archidekt spells differently (a double-faced card, say) would
        # show up, and it used to look the same as "asked, got decks".
        print(
            f"[archidekt] no decks listed for commander {commander!r} - "
            f"continuing without Archidekt decks",
            file=sys.stderr, flush=True,
        )
        return []

    out: list[list[str]] = []
    failures_in_a_row = 0
    for hit in results:
        if len(out) >= n:
            break
        if not isinstance(hit, dict) or not hit.get("id"):
            continue
        size = hit.get("size")
        if isinstance(size, int) and size < MIN_DECK_SIZE:
            continue
        if bracket is not None:
            hit_bracket = hit.get("edhBracket")
            if hit_bracket is not None:
                try:
                    if int(hit_bracket) != int(bracket):
                        continue
                except (TypeError, ValueError):
                    # API drift: an unparseable bracket drops THIS hit,
                    # not the whole source.
                    continue
        try:
            detail = _get_json_with_retry(get, f"{BASE}/decks/{hit['id']}/")
        except Exception as exc:  # noqa: BLE001 — one dead deck, not the run
            failures_in_a_row += 1
            # Still rate limited after the retries and their waits:
            # every further deck would be refused the same way.
            if getattr(exc, "code", None) == 429:
                print(
                    f"[archidekt] rate limit persisted past "
                    f"{MAX_RETRIES} retries - stopping at {len(out)} "
                    f"deck(s) for {commander!r}",
                    file=sys.stderr, flush=True,
                )
                break
            if failures_in_a_row >= MAX_CONSECUTIVE_DETAIL_FAILURES:
                print(
                    f"[archidekt] {failures_in_a_row} deck fetches failed "
                    f"in a row ({_failure_label(exc)}) - stopping at "
                    f"{len(out)} deck(s) for {commander!r}",
                    file=sys.stderr, flush=True,
                )
                break
            continue
        failures_in_a_row = 0
        names = extract_mainboard(detail)
        if names:
            out.append(names)
    return out
