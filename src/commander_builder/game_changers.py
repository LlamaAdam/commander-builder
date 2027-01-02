"""Commander Brackets "Game Changers" list — dynamic fetch with cache.

WotC updates the Game Changers list periodically (cards too strong for the
sub-cEDH brackets). The audit prompt's hardcoded fallback can drift; this
module fetches the canonical list and caches it locally.

Authoritative source: WotC's Commander Brackets page. Format isn't a JSON
API. Since the 2026 site refresh the page is CLIENT-RENDERED: the list is
not in the HTML body at all but inside a JavaScript payload as escaped
strings (``entryTitle:"... Game Changer Wiki <group>" ... copy:"\u003Cli
\u003E\u003Cauto-card\u003ENAME..."``). The ``<li>`` scan that used to
work could only ever see site chrome, which is why every process served
the bundled fallback (audit open bug 1, fixed 2026-09-09 against a real
capture -- ``tests/fixtures/wotc_commander_page_2026-09-09.txt``).

CATEGORIES (2026-12-19). WotC's Commander Brackets Beta Update of
2026-12-14 sorted every Game Changer into exactly one of five categories
(``CATEGORIES``) and made one of them -- Permanent Fast Mana -- a bracket
rule (barred in Bracket 3, capped at three in Bracket 4; see
``bracket_rules``). The page changed shape with it: the ``<group>`` in
the entry title is now a CATEGORY, not a colour, which the colour-only
parser rejected outright (so every process was back on the stale bundled
list). Both shapes are parsed now; the category shape is pinned by
``tests/fixtures/wotc_commander_page_2026-12-19.txt``.

Cache: 7-day TTL since WotC updates are infrequent. On fetch failure, return
the bundled fallback so audits keep running.

MERGE POLICY: a scrape that passes the sanity check REPLACES the bundled
fallback rather than being union'd with it — WotC removes cards from the
list, and a union can only ever grow. See :func:`fetch_game_changers`.

Public API:

    from commander_builder.game_changers import load_game_changers

    cards = load_game_changers()  # set of card names
    "Smothering Tithe" in cards   # → True

    from commander_builder.game_changers import offline_game_changers

    cards = offline_game_changers()  # same list, GUARANTEED no network
                                     # (cache-if-trusted, else bundled)

    from commander_builder.game_changers import (
        game_changer_categories, permanent_fast_mana,
    )

    game_changer_categories()["Gaea's Cradle"]  # -> "Permanent Fast Mana"
    "Sol Ring" in permanent_fast_mana()         # -> False (not a GC)

The fallback list mirrors `prompts/moxfield_audit_v3.md` reference data so
the two stay in sync if WotC changes either side.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parents[2]
# Cache filename is versioned so we don't read files written by the prior
# (over-permissive) parser. Bumping the suffix is the simplest "invalidate
# polluted caches everywhere" mechanism -- old game_changers.json files are
# just orphaned. Bump again whenever the schema or parser changes shape.
#
# v3 (2026-12-19). WHY a bump and not just a new key: a v2 cache holds the
# pre-2026-12-14 list, and that list still shares 49 of its 53 names with
# the new 59-card bundled list (83 % >= the 80 % trust bar) -- so an old
# cache would have been TRUSTED and kept serving Biorhythm, Coalition
# Victory, Consecrated Sphinx and Panoptic Mirror as Game Changers, with
# no categories, for as long as the file existed. v3 also carries the
# ``categories`` map.
CACHE_PATH = REPO_ROOT / ".cache" / "game_changers.v3.json"
USER_AGENT = "commander-builder/0.2"
# WotC's MAINTAINED Commander format page — the living Game Changers list.
#
# WHY NOT THE ANNOUNCEMENT PAGE: this used to point at
# ``/en/news/announcements/introducing-commander-brackets-beta``, the
# original beta announcement. That is a frozen news post: it still carries
# the launch-era ~40-card list and will never be edited again, so every
# subsequent WotC revision (additions AND removals) was invisible to us.
# The format page is the one WotC actually updates. May 404 / redirect over
# time; the fetch path is wrapped in a broad try/except so failures fall
# back to the hardcoded list rather than crashing the audit prompt.
WOTC_URL = "https://magic.wizards.com/en/formats/commander"
CACHE_TTL_DAYS = 7

# --- Scrape trust thresholds ------------------------------------------------
# A scrape REPLACES the bundled fallback (see fetch_game_changers), which is
# the only way a card WotC removed can ever leave our list. Replacement is
# also the only way a parser regression can silently gut the list, so the
# scrape has to earn it by looking like the real thing:
#
#   * ``_MIN_SCRAPED_NAMES`` — the official list has been in the 40-60 card
#     range since launch (the bundled fallback is 59). A parse that yields
#     fewer than 40 plausible names found a redesigned page, a cookie wall,
#     or an error page — not the list.
#   * ``_MIN_FALLBACK_OVERLAP`` — the list changes by a handful of cards per
#     revision, never wholesale. A trustworthy scrape must still contain at
#     least 80% of the bundled fallback; below that we are looking at a
#     different page, not a WotC update.
#
# Both are deliberately loose enough to let a real revision through (WotC
# could drop ~11 of 59 cards and still clear 80%) and tight enough that
# garbage never replaces a known-good list. When the checks fail we use the
# fallback WHOLESALE and do not cache — conservative on missing data.
_MIN_SCRAPED_NAMES = 40
_MIN_FALLBACK_OVERLAP = 0.80

# Did the LAST fetch_game_changers call degrade to the bundled fallback
# (network failure or rejected scrape) rather than return trusted data
# (fresh cache or trusted scrape)? load_game_changers reads this to pick
# its memo TTL — a degraded result must not be pinned for the full
# window. A module-level flag rather than a widened return type so
# existing callers (and the tests that monkeypatch fetch_game_changers
# wholesale) keep working unchanged. Content comparison against
# _FALLBACK can't stand in for it: a trusted scrape that matches the
# bundled list exactly is the healthy in-sync steady state, not a
# degradation. Reset by clear_memo (test isolation seam).
_LAST_FETCH_DEGRADED = False

#: The five categories WotC sorts the Game Changers into (2026-12-14
#: update), in the order the page lists them. Every Game Changer is in
#: exactly one. Only ``PERMANENT_FAST_MANA`` carries a bracket rule.
PERMANENT_FAST_MANA = "Permanent Fast Mana"
CATEGORIES: tuple[str, ...] = (
    "Disruption", "Tutors", "Resource Advantage", PERMANENT_FAST_MANA,
    "Combo Pieces",
)

# Fallback list — keep in sync with prompts/moxfield_audit_v3.md "Hardcoded
# fallback" section. Update when the prompt updates (or when this module's
# dynamic fetch surfaces additions).
#
# 2026-12-19: the 59-card list of WotC's Commander Brackets Beta Update of
# 2026-12-14, keyed by category. Versus the 53-card list bundled before:
#   ADDED    Griselbrand, Sylvan Primordial (both unbanned the same day),
#            Entomb, Demonic Consultation, Tainted Pact, Displacer Kitten,
#            Mana Drain, Mox Opal, Mox Amber, Gemstone Caverns;
#   REMOVED  Biorhythm, Coalition Victory, Consecrated Sphinx, Panoptic
#            Mirror.
# By colour: W 7 · U 11 · B 14 · R 3 · G 7 · Multi 3 · Colorless 14.
# Pinned name-for-name against both verbatim captures (the announcement
# and the maintained format page) in tests/test_game_changers.py.
# Sol Ring is deliberately absent: "Sol Ring is not a Game Changer and is
# not counted as Permanent Fast Mana."
_FALLBACK_BY_CATEGORY: dict[str, tuple[str, ...]] = {
    "Disruption": (  # 17
        "Aura Shards", "Braids, Cabal Minion", "Cyclonic Rift",
        "Drannith Magistrate", "Farewell", "Fierce Guardianship",
        "Force of Will", "Glacial Chasm", "Grand Arbiter Augustin IV",
        "Humility", "Narset, Parter of Veils", "Notion Thief",
        "Opposition Agent", "Orcish Bowmasters", "Teferi's Protection",
        "Tergrid, God of Fright", "The Tabernacle at Pendrell Vale",
    ),
    "Tutors": (  # 15
        "Crop Rotation", "Demonic Consultation", "Demonic Tutor",
        "Enlightened Tutor", "Entomb", "Gamble", "Gifts Ungiven",
        "Imperial Seal", "Intuition", "Mystical Tutor", "Natural Order",
        "Survival of the Fittest", "Tainted Pact", "Vampiric Tutor",
        "Worldly Tutor",
    ),
    "Resource Advantage": (  # 11
        "Bolas's Citadel", "Field of the Dead", "Griselbrand",
        "Jeska's Will", "Mana Drain", "Necropotence", "Rhystic Study",
        "Seedborn Muse", "Smothering Tithe", "Sylvan Primordial",
        "The One Ring",
    ),
    PERMANENT_FAST_MANA: (  # 12
        "Ancient Tomb", "Chrome Mox", "Gaea's Cradle", "Gemstone Caverns",
        "Grim Monolith", "Lion's Eye Diamond", "Mana Vault",
        "Mishra's Workshop", "Mox Amber", "Mox Diamond", "Mox Opal",
        "Serra's Sanctum",
    ),
    "Combo Pieces": (  # 4
        "Ad Nauseam", "Displacer Kitten", "Thassa's Oracle",
        "Underworld Breach",
    ),
}
#: card -> its one category, for the bundled list.
_FALLBACK_CATEGORIES: dict[str, str] = {
    name: category
    for category, names in _FALLBACK_BY_CATEGORY.items()
    for name in names
}
_FALLBACK = frozenset(_FALLBACK_CATEGORIES)


def _cache_is_fresh(path: Path, ttl_days: int = CACHE_TTL_DAYS) -> bool:
    if not path.exists():
        return False
    age = datetime.now(timezone.utc) - datetime.fromtimestamp(
        path.stat().st_mtime, tz=timezone.utc,
    )
    return age < timedelta(days=ttl_days)


def _http_get_text(url: str, timeout: int = 20) -> str:
    # Imported here, not at the top of the module: urllib.request pulls
    # in http.client, email and ssl (35 to 45 ms), and most commands
    # that load this module never make a request.
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


_CHROME_BLOCK_RE = re.compile(
    r"<(nav|header|footer|aside)\b[^>]*>.*?</\1>",
    re.DOTALL | re.IGNORECASE,
)


def _looks_like_card_name(text: str) -> bool:
    """Heuristic guard against site-chrome / sentence fragments.

    Real Magic card names: 1-7 words, Title Case, may include
    ``,`` ``'`` ``-`` ``/``. Reject sentence-punctuation chars and ``&``
    (no real Magic card has ``&``; this also catches "Banned & Restricted
    List" once entities are decoded — previously slipped through as
    ``Banned &amp; Restricted List``).
    """
    if not 2 <= len(text) <= 50:
        return False
    if not text[0].isupper():
        return False
    if any(c in text for c in (":", "|", "(", "—", "•", "&", ";", "?", "!")):
        return False
    if len(text.split()) > 7:
        return False
    return True


# --- Client-rendered payload (2026-09-09; category shape 2026-12-19) --------
# The current page ships its content as a JavaScript object literal. Each
# content entry carries ``entryTitle:"..."`` and a ``copy:"..."`` string
# whose value is HTML with JS-style escapes (``\u003C`` for ``<``,
# ``\u002F`` for ``/``). The Game Changers live in entries titled
# "Formats | Commander Refresh | Game Changer Wiki <group>" as
# ``<li><auto-card>NAME</auto-card></li>`` items. Other entries on the
# same page (nav, footer, product carousels) never carry "Game Changer"
# in their title, which is the selector -- pinned by the verbatim
# fixtures, not assumed.
#
# TWO SHAPES of <group>, both pinned by a real capture:
#   * 2026-09-09: seven COLOUR entries (W, U, B, R, G, Multi, Colorless).
#   * 2026-12-19: five CATEGORY entries (``CATEGORIES``); the colours
#     moved INSIDE each entry's copy as ``<h3>`` sub-headings. The old
#     ``(\w+)$`` title pattern read "Permanent Fast Mana" as "Mana" and
#     "Resource Advantage" as "Advantage", found none of the seven
#     colours, and rejected the page.
# WHY ``<auto-card\b[^>]*>``: the 2026-12-19 page writes Mox Amber as
# ``<auto-card face="https://...">Mox Amber</auto-card>``. A bare
# ``<auto-card>`` match silently dropped that one card -- 58 names, well
# inside every trust gate.
_PAYLOAD_ENTRY_RE = re.compile(
    r'entryTitle:"([^"]*Game Changer[^"]*)"[^{}]*?copy:"((?:[^"\\]|\\.)*)"',
)
_AUTO_CARD_RE = re.compile(r"<auto-card\b[^>]*>(.*?)</auto-card>", re.DOTALL)
_JS_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")
_TAG_RE = re.compile(r"<[^>]+>")


def _decode_js_string(value: str) -> str:
    """Undo the JS string escapes the payload uses (``\\uXXXX``, ``\\/``,
    ``\\"``, ``\\n``). Only these four occur in the captured page; anything
    else is left alone rather than guessed at."""
    value = _JS_UNICODE_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), value)
    return (value.replace("\\/", "/").replace('\\"', '"')
                 .replace("\\n", "\n"))


#: The seven colour entries the 2026-09-09 list is split across (R4-FU
#: B-10, 2026-10-02), as the ``entryTitle`` suffix after "Game Changer
#: Wiki ". Pinned by the verbatim fixture. The "Game Changers Info" entry
#: is prose about the list and is never harvested.
_PAYLOAD_COLOUR_ENTRIES: tuple[str, ...] = (
    "W", "U", "B", "R", "G", "Multi", "Colorless",
)
_PAYLOAD_GROUP_TITLE_RE = re.compile(r"Game Changer Wiki (.+?)\s*$")
_KNOWN_GROUPS = frozenset(_PAYLOAD_COLOUR_ENTRIES) | frozenset(CATEGORIES)


def _parse_payload_entries(html: str) -> dict[str, set[str]]:
    """``{group: names}`` for every ``Game Changer Wiki <group>`` entry in
    the payload, where ``<group>`` is one of the seven colours (legacy
    shape) or one of the five ``CATEGORIES`` (current shape). Entries
    whose title names neither (the Info entry, any future "Game Changer
    ..." prose block) are skipped."""
    import html as _html_mod
    entries: dict[str, set[str]] = {}
    for m in _PAYLOAD_ENTRY_RE.finditer(html):
        title_m = _PAYLOAD_GROUP_TITLE_RE.search(m.group(1))
        if title_m is None or title_m.group(1) not in _KNOWN_GROUPS:
            continue
        copy = _decode_js_string(m.group(2))
        names = entries.setdefault(title_m.group(1), set())
        for raw_name in _AUTO_CARD_RE.findall(copy):
            text = _html_mod.unescape(_TAG_RE.sub("", raw_name)).strip()
            if _looks_like_card_name(text):
                names.add(text)
    return entries


def _payload_required_entries(entries: dict[str, set[str]]) -> tuple[str, ...]:
    """Which complete set of entries this payload must carry: the five
    categories as soon as ANY category entry is present (the current
    shape wins -- a page mid-migration must not pass on its colour
    leftovers), else the seven colours."""
    if any(c in entries for c in CATEGORIES):
        return CATEGORIES
    return _PAYLOAD_COLOUR_ENTRIES


def _payload_missing_entries(entries: dict[str, set[str]]) -> list[str]:
    """The required entries that are absent or carry no name (R4-FU B-10;
    adapted 2026-12-19 to whichever shape the payload is in)."""
    return [g for g in _payload_required_entries(entries) if not entries.get(g)]


def _parse_card_names_from_payload(html: str) -> set[str]:
    """Card names from the client-rendered payload (see the block comment
    above). Returns an empty set when the page carries no such payload --
    the caller then falls back to the legacy ``<li>`` scan, which keeps
    the pre-refresh page shape (and its tests) working. Only the entries
    of the payload's own shape are read; the Info entry never is."""
    entries = _parse_payload_entries(html)
    names: set[str] = set()
    for group in _payload_required_entries(entries):
        names |= entries.get(group, set())
    return names


def _parse_categories_from_html(html: str) -> dict[str, str]:
    """``{card: category}`` from a category-shaped payload; ``{}`` for the
    colour shape, the ``<li>`` shape, or an incomplete payload.

    WotC says every Game Changer is in exactly one category but also that
    "some cards ... fit more than one". Should a card ever be LISTED under
    two, Permanent Fast Mana wins (it is the only category with a rule
    attached, so that is the strict direction), then page order.
    """
    entries = _parse_payload_entries(html)
    if _payload_required_entries(entries) is not CATEGORIES:
        return {}
    if _payload_missing_entries(entries):
        return {}
    out: dict[str, str] = {}
    order = (PERMANENT_FAST_MANA,) + tuple(
        c for c in CATEGORIES if c != PERMANENT_FAST_MANA)
    for category in order:
        for name in entries[category]:
            out.setdefault(name, category)
    return out


def _parse_card_names_from_html(html: str) -> set[str]:
    """Card names from the WotC page: payload first, legacy ``<li>`` scan
    second (2026-09-09).

    The payload parser wins whenever it finds anything, because on the
    current page the ``<li>`` scan finds ONLY chrome ("Accounts", "Card
    Database", ...) -- five names, zero overlap with the list -- and the
    trust gate then rejected the scrape in every process for months.

    COMPLETENESS (R4-FU B-10, 2026-10-02; category shape 2026-12-19). WHY
    a first line before the 80 % gate: the list is split across entries
    (2026-12-19: Disruption 17 · Tutors 15 · Resource Advantage 11 ·
    Permanent Fast Mana 12 · Combo Pieces 4 = 59 names), so a page that
    lost the Resource Advantage or the Combo Pieces entry still clears
    the overlap gate (48 / 55 names, 0.81 / 0.93), is cached for seven
    days and served as the list. Losing Permanent Fast Mana lands at
    47/59 = 0.797 — rejected by ONE card's margin, and one more WotC
    addition elsewhere would let through a list on which every fast-mana
    Game Changer reads as legal in Bracket 3. A payload is trusted
    only when ALL the entries of its shape matched with at least one name
    each (five categories, or the seven colours of the 2026-09-09 shape);
    otherwise it is rejected here, by name, and nothing is cached. The
    80 % gate stays as the second line (a parser regression that returns
    junk in every entry).
    """
    entries = _parse_payload_entries(html)
    if entries:
        missing = _payload_missing_entries(entries)
        if missing:
            required = _payload_required_entries(entries)
            kind = "category" if required is CATEGORIES else "colour"
            print(
                f"[game_changers] rejecting the WotC payload: {kind} "
                f"entr{'y' if len(missing) == 1 else 'ies'} "
                f"{', '.join(missing)} missing or empty (need all "
                f"{len(required)}: {', '.join(required)}) - the page "
                f"layout moved or the fetch was cut short; using the "
                f"bundled fallback, not caching.",
                file=sys.stderr, flush=True,
            )
            return set()
        return _parse_card_names_from_payload(html)
    return _parse_card_names_from_li_html(html)


def _parse_card_names_from_li_html(html: str) -> set[str]:
    """Legacy extraction: ``<li>`` items of the pre-refresh server-rendered page.

    Two defenses against polluting the result with site-chrome links (the
    prior scraper let "About", "Privacy Policy", "Wizards Play Network",
    "Banned &amp; Restricted List", etc. through):

    1. Strip ``<nav>`` / ``<header>`` / ``<footer>`` / ``<aside>`` blocks
       before scanning ``<li>`` items — that is where the WotC page packs
       its site-wide nav, and every observed chrome ``<li>`` lived in one
       of them.
    2. Decode HTML entities first (``&amp;`` -> ``&``) so the ``&``
       reject-char in :func:`_looks_like_card_name` actually fires.

    Inevitably still noisy. The caller does NOT union the result with the
    bundled ``_FALLBACK`` (that made removals impossible); instead it
    sanity-checks the parse via :func:`_scrape_is_trustworthy` and either
    takes it wholesale or discards it wholesale.
    """
    import html as _html_mod
    decoded = _html_mod.unescape(html)
    body = _CHROME_BLOCK_RE.sub("", decoded)
    li_re = re.compile(r"<li[^>]*>(.+?)</li>", re.DOTALL | re.IGNORECASE)
    tag_re = re.compile(r"<[^>]+>")
    candidates: set[str] = set()
    for m in li_re.finditer(body):
        text = tag_re.sub("", m.group(1)).strip()
        if _looks_like_card_name(text):
            candidates.add(text)
    return candidates


def _scrape_is_trustworthy(names: set[str]) -> tuple[bool, float]:
    """``(trusted, fallback_overlap)`` for a candidate Game Changers list.

    Gatekeeper for the replace-not-union merge. Returns the overlap ratio
    alongside the verdict so callers can log HOW far off a rejected parse
    was — "0 of 53 bundled names present" and "44 of 53" are very different
    failures (dead page vs. a real WotC revision we should hand-review).

    Overlap is measured as *the share of the bundled fallback the candidate
    still contains*, not Jaccard: additions are expected and must not count
    against a scrape, only unexplained disappearances should. Case-folded
    for the same reason every other name comparison in this repo is.
    """
    fallback_folded = {c.casefold() for c in _FALLBACK}
    if not fallback_folded:  # defensive; _FALLBACK is never empty
        return len(names) >= _MIN_SCRAPED_NAMES, 1.0
    folded = {c.casefold() for c in names}
    # Computed even when the count bar already failed, so the rejection log
    # can tell "dead page, nothing recognizable" apart from "the real list,
    # truncated" — different bugs, different fixes.
    overlap = len(fallback_folded & folded) / len(fallback_folded)
    trusted = (
        len(names) >= _MIN_SCRAPED_NAMES
        and overlap >= _MIN_FALLBACK_OVERLAP
    )
    return trusted, overlap


def _trusted_disk_cache() -> Optional[set[str]]:
    """The on-disk cache's cards when it passes the trust bar, whatever
    its age; None when it is missing, unreadable or untrusted."""
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        cached = {c for c in data.get("cards", []) if _looks_like_card_name(c)}
    except (OSError, ValueError, AttributeError):
        return None
    trusted, _overlap = _scrape_is_trustworthy(cached)
    return cached if trusted else None


def offline_game_changers() -> frozenset[str]:
    """The Game Changers list WITHOUT any chance of a network call.

    ``load_game_changers`` is the right entry point almost everywhere: it
    refreshes a stale cache, which is how a card WotC removed eventually
    leaves our list. It is the wrong entry point on a code path that has
    promised not to touch the network. The deck judge is one such path —
    ``_deck_judge_prompt`` resolves every card ``cache_only=True`` on
    purpose, because a judge call runs inside the improve loop's round and
    must never be the reason a round takes an extra ten minutes — and the
    2026-08-27 swap-direction labeling runs there too.

    So: the on-disk cache if it exists AND still passes the same trust bar
    a live scrape must clear, else the bundled fallback. Cache FRESHNESS is
    deliberately not required — a week-old WotC list beats the bundled one
    and costs nothing, while requiring freshness here would only ever mean
    "silently fall back", since this function may not refresh it.

    Returns a frozenset (the caller is doing membership tests, and an
    immutable answer cannot be mutated back into the module's caches).
    Never raises: a corrupt cache degrades to the bundled list.
    """
    global _FALLBACK_USED
    why: str
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        cached = {c for c in data.get("cards", []) if _looks_like_card_name(c)}
        trusted, overlap = _scrape_is_trustworthy(cached)
        if trusted:
            _FALLBACK_USED = False
            return frozenset(cached)
        why = (f"cache at {CACHE_PATH} failed the trust bar "
               f"({len(cached)} names, {overlap:.0%} overlap with the "
               f"bundled list)")
    except (OSError, ValueError, AttributeError) as exc:
        why = f"cache at {CACHE_PATH} unreadable ({type(exc).__name__}: {exc})"
    # Loud once per process (2026-09-03, R3 F-15): this used to degrade
    # with no output and no flag, so which list labeled a G3 row was
    # unrecorded. The flag is what ``_deck_judge_prompt`` stamps into
    # ``swap_label["staple_list_source"]``.
    _FALLBACK_USED = True
    if why not in _FALLBACK_WARNED:
        _FALLBACK_WARNED.add(why)
        # 2026-12-26: the message used to end "Run load_game_changers()
        # online to refresh", a Python function the owner cannot run from
        # a prompt. REFRESH_COMMAND is the command line that does it.
        print(f"[game_changers] WARN: using the BUNDLED Game Changers list "
              f"({len(_FALLBACK)} cards, hand-synced): {why}. To refresh it "
              f"from WotC's page (needs internet), run:  {REFRESH_COMMAND}",
              file=sys.stderr, flush=True)
    return _FALLBACK


#: True when the last ``offline_game_changers()`` call served the bundled
#: list instead of a trusted cache (R3 F-15). Read by the judge's swap
#: labeling so the agreement table can separate rows by list source.
_FALLBACK_USED: bool = False
_FALLBACK_WARNED: set[str] = set()


def _log_divergence(names: set[str]) -> None:
    """Print what a trusted scrape changed relative to the bundled list.

    THE STALENESS ALARM. ``_FALLBACK`` is hand-synced with
    ``prompts/moxfield_audit_v3.md``; once a scrape is trusted enough to
    replace it, any disagreement means the bundled list (and the prompt) are
    out of date. Loud on purpose — this is the only signal a maintainer gets
    that WotC moved. Print-only: divergence is news, never an error.
    """
    folded_fallback = {c.casefold(): c for c in _FALLBACK}
    folded_scraped = {c.casefold(): c for c in names}
    added = sorted(folded_scraped[k] for k in folded_scraped.keys() - folded_fallback.keys())
    removed = sorted(folded_fallback[k] for k in folded_fallback.keys() - folded_scraped.keys())
    if not added and not removed:
        return
    print(
        f"[game_changers] scraped list diverges from bundled _FALLBACK "
        f"({len(names)} scraped vs {len(_FALLBACK)} bundled) - "
        f"update _FALLBACK + prompts/moxfield_audit_v3.md. "
        f"ADDED: {', '.join(added) or 'none'}. "
        f"REMOVED: {', '.join(removed) or 'none'}.",
        file=sys.stderr, flush=True,
    )


#: True only while ``load_game_changers(force_refresh=True)`` is fetching.
_SAVE_ON_REFRESH = False


def fetch_game_changers(use_cache: bool = True) -> set[str]:
    """Fetch the Game Changers list from WotC. Caches to
    ``.cache/game_changers.v2.json``.

    MERGE POLICY — a trusted scrape REPLACES the bundled fallback; it is not
    union'd with it. The union was a one-way ratchet: WotC has removed cards
    from the Game Changers list before, and a union can only ever grow, so a
    removed card stayed on our list forever and kept flooring innocent decks
    to B3. Replacement is the only merge that can shrink.

    Replacement is gated on :func:`_scrape_is_trustworthy` precisely because
    it is destructive — a parser regression that returns junk must not be
    able to gut the list. A rejected or failed scrape degrades to the last
    trusted on-disk cache even when it has expired, and only without one
    to the bundled fallback WHOLESALE, and divergence between a
    trusted scrape and the bundled list is logged loudly as the staleness
    alarm.

    The cache is persisted ONLY when the scrape was trusted. A failed /
    empty / rejected scrape degrades to the fallback WITHOUT writing the
    cache, so a fallback-only result never masquerades as "fresh" for the
    whole TTL and never blocks a retry on the next call — and a bad parse
    never poisons the cache for a week.

    Sets ``_LAST_FETCH_DEGRADED`` on every call so ``load_game_changers``
    can pin degraded results for a shorter window.
    """
    global _LAST_FETCH_DEGRADED
    if use_cache and _cache_is_fresh(CACHE_PATH):
        try:
            data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            # Re-apply the card-name filter to cached entries so caches written
            # before the stricter parser self-heal on next read (the prior
            # parser persisted site-chrome strings like "Privacy Policy").
            cached = {c for c in data.get("cards", []) if _looks_like_card_name(c)}
            # A cache entry is just a persisted scrape, so it faces the same
            # trust bar — and for the same reason. We return it INSTEAD of the
            # fallback (that's what makes removals stick across process
            # restarts), so a cache that was hand-edited, truncated, or
            # written by an older/looser parser must not be honored. An
            # untrusted cache falls through to a live re-fetch rather than
            # being served for the rest of its TTL.
            trusted, _overlap = _scrape_is_trustworthy(cached)
            if trusted:
                _LAST_FETCH_DEGRADED = False
                return cached
        except (OSError, ValueError):
            pass  # Re-fetch on cache corruption.

    categories: dict[str, str] = {}
    try:
        html = _http_get_text(WOTC_URL)
        scraped = _parse_card_names_from_html(html)
        categories = _parse_categories_from_html(html)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, TimeoutError):
        scraped = set()

    trusted, overlap = _scrape_is_trustworthy(scraped)
    if not trusted:
        if scraped:
            # Distinguish "we got nothing" (network down — silent, normal)
            # from "we got something that doesn't look like the list", which
            # means the page moved or the parser broke and needs a human.
            print(
                f"[game_changers] rejecting scrape of {WOTC_URL}: "
                f"{len(scraped)} plausible name(s), "
                f"{overlap:.0%} of the bundled list present "
                f"(need >= {_MIN_SCRAPED_NAMES} names and "
                f">= {_MIN_FALLBACK_OVERLAP:.0%} overlap) - "
                f"keeping the last trusted list, not caching.",
                file=sys.stderr, flush=True,
            )
        _LAST_FETCH_DEGRADED = True
        # 2026-12-31: an EXPIRED cache is still the newest list WotC gave
        # us. Falling back to the bundled list here brought back every
        # card WotC had removed since the bundle was written, and made
        # this function disagree with ``offline_game_changers`` (which
        # reads the same cache whatever its age). The cache is not
        # rewritten and the result stays "degraded", so the next call
        # tries the network again.
        stale = _trusted_disk_cache()
        return stale if stale is not None else set(_FALLBACK)

    _log_divergence(scraped)
    _LAST_FETCH_DEGRADED = False
    merged = set(scraped)

    # ``_SAVE_ON_REFRESH`` (2026-12-28): ``--refresh`` reads no cache but
    # must still save what it fetched. It used to pass ``use_cache=False``
    # alone, so the refresh command the warning names never wrote the file
    # and the warning never went away.
    if use_cache or _SAVE_ON_REFRESH:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(
            json.dumps({
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "source_url": WOTC_URL,
                "cards": sorted(merged),
                # 2026-12-19: card -> category as scraped ({} when the
                # page was in a shape without categories).
                "categories": {n: categories[n] for n in sorted(categories)
                               if n in merged},
                "scraped_count": len(scraped),
                "fallback_count": len(_FALLBACK),
                "fallback_overlap": round(overlap, 4),
            }, indent=2),
            encoding="utf-8",
        )
    return merged


# Process-level memo for load_game_changers. The list is effectively a
# process constant, yet before this memo existed a single deck build paid
# ~6 calls, and on the (currently broken) WotC-scrape path EVERY call was a
# live HTTPS round-trip: the rejected-scrape branch deliberately never
# writes the disk cache, so nothing short-circuited the retry. The TTL
# keeps the documented "a failed scrape never blocks a retry" property at
# process scope — a long-lived web app re-attempts every 15 minutes
# instead of on every request, and short-lived CLIs fetch exactly once.
# The tuple is (monotonic stamp, cards, ttl): the TTL is chosen per entry
# because degraded results get a much shorter one (below).
_MEMO: Optional[tuple[float, frozenset[str], float]] = None
_MEMO_TTL_SEC = 900.0
#: Serializes the miss path of ``load_game_changers`` (fetch + memo fill).
_LOAD_LOCK = threading.Lock()
# Degraded results (fallback served because the fetch failed or the
# scrape was rejected) get a much shorter pin: one transient network
# blip must not freeze the bundled fallback in place for the full
# 15-minute window — a bracket audit run inside it would silently use a
# possibly-stale list, and pre-memo code retried on every call. 60s
# keeps most of the memo's protection (a deck build's ~6 calls still
# collapse to one fetch) while restoring retry pressure quickly.
_FAILURE_TTL_SEC = 60.0

# Folded-set cache for is_game_changer, keyed on the exact set the last
# call to load_game_changers() returned so tests that monkeypatch the
# loader still see their patched list take effect immediately.
_FOLDED: Optional[tuple[frozenset[str], frozenset[str]]] = None


def clear_memo() -> None:
    """Reset the in-process memos (test isolation seam)."""
    global _MEMO, _FOLDED, _LAST_FETCH_DEGRADED, _CATEGORY_MEMO
    _MEMO = None
    _CATEGORY_MEMO = None
    _FOLDED = None
    _LAST_FETCH_DEGRADED = False


#: The command line that refreshes the on-disk Game Changers cache (this
#: module's ``__main__`` block). Named in the bundled-list warning.
REFRESH_COMMAND = "python -m commander_builder.game_changers --refresh"


def load_game_changers(force_refresh: bool = False) -> set[str]:
    """Load the cached Game Changers list. Triggers a fetch if cache is stale
    or missing. Returns the fallback set on any error so audits don't break.

    Memoized per process (15 min TTL for trusted data, ``_FAILURE_TTL_SEC``
    when the fetch degraded to the bundled fallback — degradation is also
    logged loudly once per pin, house style); ``force_refresh=True``
    bypasses and repopulates the memo."""
    cards = _memo_cards() if not force_refresh else None
    if cards is not None:
        return cards
    # Miss path, one caller at a time. Without the lock every thread that
    # arrived during a cold load (the web app's parallel audits) ran its
    # own fetch; now the first one fetches and the rest find its result
    # in the second memo check below.
    with _LOAD_LOCK:
        cards = _memo_cards() if not force_refresh else None
        if cards is not None:
            return cards
        return _load_and_memoize(force_refresh)


def _memo_cards() -> Optional[set[str]]:
    """A copy of the memoized list while its TTL holds, else ``None``."""
    memo = _MEMO
    if memo is None:
        return None
    stamp, cards, ttl = memo
    if time.monotonic() - stamp < ttl:
        return set(cards)
    return None


def _load_and_memoize(force_refresh: bool) -> set[str]:
    """Fetch (or fall back), log a degradation once, fill the memo.
    Callers hold ``_LOAD_LOCK``."""
    global _MEMO, _SAVE_ON_REFRESH
    try:
        _SAVE_ON_REFRESH = force_refresh
        try:
            result = fetch_game_changers(use_cache=not force_refresh)
        finally:
            _SAVE_ON_REFRESH = False
        degraded = _LAST_FETCH_DEGRADED
    except Exception:  # noqa: BLE001
        result = set(_FALLBACK)
        degraded = True
    ttl = _FAILURE_TTL_SEC if degraded else _MEMO_TTL_SEC
    if degraded:
        # Once per PIN, not per call — the memo would otherwise hide that
        # audits are running on the bundled fallback list for this window.
        print(
            f"[game_changers] fetch degraded to the bundled fallback "
            f"({len(result)} cards); serving it for {ttl:g}s before "
            f"retrying.",
            file=sys.stderr, flush=True,
        )
    _MEMO = (time.monotonic(), frozenset(result), ttl)
    return set(result)


def game_changer_categories() -> dict[str, str]:
    """``{card: category}`` for the Game Changers list (2026-12-19).

    NEVER fetches (the same promise as :func:`offline_game_changers`):
    the on-disk cache's scraped ``categories`` when the cache passes the
    trust bar and carries them, else the bundled map. A card on a trusted
    list whose category was not scraped (a legacy-shape cache) keeps its
    bundled category when it has one and is otherwise simply absent --
    callers must read "absent" as "uncategorised", never as fast mana.
    Never raises. Memoized on the cache file's identity + mtime, because
    per-card callers (the score gates) ask once per candidate.
    """
    global _CATEGORY_MEMO
    try:
        stamp = (str(CACHE_PATH), CACHE_PATH.stat().st_mtime_ns)
    except OSError:
        stamp = (str(CACHE_PATH), None)
    if _CATEGORY_MEMO is not None and _CATEGORY_MEMO[0] == stamp:
        return dict(_CATEGORY_MEMO[1])
    result = _read_categories()
    _CATEGORY_MEMO = (stamp, result)
    return dict(result)


_CATEGORY_MEMO: Optional[tuple[tuple, dict[str, str]]] = None


def _read_categories() -> dict[str, str]:
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        cards = {c for c in data.get("cards", []) if _looks_like_card_name(c)}
        scraped = data.get("categories") or {}
        if _scrape_is_trustworthy(cards)[0] and isinstance(scraped, dict):
            live = {n: c for n, c in scraped.items()
                    if n in cards and c in CATEGORIES}
            if live:
                for name in cards - live.keys():
                    if name in _FALLBACK_CATEGORIES:
                        live[name] = _FALLBACK_CATEGORIES[name]
                return live
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return dict(_FALLBACK_CATEGORIES)


def permanent_fast_mana() -> frozenset[str]:
    """The Game Changers in the Permanent Fast Mana category -- the only
    category WotC's bracket rules count (none in Bracket 3, at most three
    in Bracket 4). Sol Ring is not in it. Never fetches, never raises."""
    return frozenset(
        name for name, category in game_changer_categories().items()
        if category == PERMANENT_FAST_MANA
    )


def is_game_changer(card_name: str) -> bool:
    """Convenience wrapper — `True` if `card_name` is on the GC list.

    Case-insensitive: every other consumer of card-name sets in this
    codebase folds case before membership tests (deck files, EDHREC
    slugs, and user input all disagree on capitalization), and an
    exact-case check here silently missed e.g. "smothering tithe".
    casefold (not lower) for parity with how Python recommends caseless
    matching. The folded set is cached against the loader's exact return
    value so per-card loops don't rebuild it, while a monkeypatched or
    refreshed loader still takes effect immediately."""
    global _FOLDED
    cards = frozenset(load_game_changers())
    if _FOLDED is None or _FOLDED[0] != cards:
        _FOLDED = (cards, frozenset(c.casefold() for c in cards))
    key = card_name.casefold()
    if key in _FOLDED[1]:
        return True
    # The list names a double-faced card by its front face ("Tergrid, God
    # of Fright"); card data and older deck files say "Front // Back".
    return " // " in key and key.split(" // ", 1)[0].strip() in _FOLDED[1]


if __name__ == "__main__":
    import sys
    cards = load_game_changers(force_refresh="--refresh" in sys.argv)
    if "--refresh" in sys.argv:
        if _LAST_FETCH_DEGRADED:
            print(f"refresh FAILED: {WOTC_URL} could not be read or its list "
                  f"was rejected; nothing saved, the bundled list "
                  f"({len(_FALLBACK)} cards) stays in use.", file=sys.stderr)
        else:
            print(f"refresh ok: {len(cards)} cards saved to {CACHE_PATH}",
                  file=sys.stderr)
    print(json.dumps({
        "total": len(cards),
        "fallback_count": len(_FALLBACK),
        "permanent_fast_mana": sorted(permanent_fast_mana()),
        "first_10": sorted(cards)[:10],
    }, indent=2))
