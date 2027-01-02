"""Build assist: card recommendations conditioned on the cards already picked.

WHY (FP-021, owner prompt 2026-10-02; decisions answered 2026-12-20): every
other EDHREC-backed seam in this repo ranks cards by how often they appear
with the COMMANDER. None of them re-ranks as the deck takes shape. EDHREC's
"Recs" page does: for every card in your list it looks at what is played
alongside it. This module computes the same idea from EDHREC's public
per-card pages (decision D1 -- not the undocumented ``POST /api/recs``):

    fit(X) = mean over the picked cards s of P(X | s)

where ``P(X | s)`` is ``num_decks / potential_decks`` for X on s's card page
(0 when X is below that page's cut-off). ``fit`` is a percentage, not a
rank: "across the cards you picked, X is in N% of the decks that run them".
It is shown beside the commander page's own inclusion % and lift so the
reader can see where the two disagree.

Measured on real pages (2026-12-20, 5 decks): ranked by ``fit`` alone the
top of the list is generic staples (Arcane Signet, Rampant Growth,
Swiftfoot Boots) -- a mean of conditional inclusions is dominated by cards
that are in most decks anyway. Card pages also carry EDHREC's pairwise
``lift`` (the conditional share divided by the card's general share), so
each row also gets ``over_base``: fit divided by the fit that general
popularity alone would have produced. ``--sort specific`` ranks by it
(with a floor on fit so one-pick flukes do not lead). Both are real EDHREC
numbers; neither is a flattened score.

Rules this module holds to (BUILD_ASSIST_SCOPE.md section 5, D3, D4):

* one card-page fetch per picked card, through ``edhrec_client`` (0.5 s
  apart, 24 h cache); at most ``MAX_FETCHES_PER_SESSION`` cold fetches per
  run, and the counts are always printed;
* lands condition nothing, so they are neither picks nor (by default)
  candidates;
* ``fit`` does NOT feed the heuristic advisor. Gate G1 (``g1_report``)
  must pass first -- see ``docs/future-plans.md`` FP-021 for the measured
  result.

The scoring functions are pure. ``collect_card_pages`` and ``main`` are the
only parts that touch the network or the filesystem.
"""
from __future__ import annotations

import argparse
import gzip
import json
import lzma
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Sequence

from . import edhrec_client
from .collection import match_key
from .dck_utils import main_card_names, read_deck_text, section_card_names
from .edhrec_client import CardEntry, CardPage, CommanderPage
from .staples import is_basic_land, is_protected_staple

#: FP21-D3: cold card-page fetches allowed in one run (40 x 0.5 s = 20 s).
MAX_FETCHES_PER_SESSION = 40
#: G1: how many recommendations are compared, and the share of decks whose
#: lists must differ for the gate to pass.
G1_TOP_K = 10
G1_PASS_SHARE = 0.5
#: ``--sort specific`` ignores cards under this fit: an over-base ratio of
#: x100 on a card one pick vouches for is noise, not a recommendation.
SPECIFIC_MIN_FIT_PCT = 5.0


@dataclass(frozen=True)
class Rec:
    """One scored card. Percentages are 0-100."""
    name: str
    fit_pct: float                      #: mean P(name | pick) over the picks
    support: int                        #: picks whose page lists the card
    picks: int                          #: picks that had a page (the mean's n)
    inclusion_pct: Optional[float]      #: commander page; None = not on it
    lift: Optional[float]               #: commander page lift; None = not on it
    supporters: tuple[tuple[str, float], ...] = ()   #: strongest picks, with P
    #: fit / the fit general popularity alone would give (from the card
    #: pages' lift); 1.0 = no more than any deck in these colours. None
    #: when no listing pick carried a lift.
    over_base: Optional[float] = None
    role: str = ""                      #: staples.role_bucket, "" when unknown
    is_land: bool = False


@dataclass
class FetchReport:
    """What ``collect_card_pages`` did, for the count D3 says to show."""
    picks: int = 0                      #: nonland cards eligible to condition
    cached: int = 0                     #: served from the 24 h cache / a bundle
    fetched: int = 0                    #: cold fetches made this run
    missing: list[str] = field(default_factory=list)   #: no page (404 / network)
    skipped_cap: list[str] = field(default_factory=list)   #: cold, over the cap
    cap: int = MAX_FETCHES_PER_SESSION

    def line(self) -> str:
        used = self.cached + self.fetched
        parts = [f"conditioned on {used} of {self.picks} nonland cards",
                 f"{self.fetched} fetched this run (cap {self.cap})",
                 f"{self.cached} from cache"]
        if self.skipped_cap:
            parts.append(f"{len(self.skipped_cap)} not fetched: cap reached -- "
                         "run again to continue")
        if self.missing:
            parts.append(f"{len(self.missing)} with no page available")
        return "card pages: " + "; ".join(parts)


# --------------------------------------------------------------------------- #
# Pure scoring
# --------------------------------------------------------------------------- #
def _k(name: str) -> str:
    """The key every name table and membership set in this module uses:
    ``collection.match_key`` (case-folded FRONT FACE, apostrophes and
    accents folded).

    Was ``name.lower()`` until 2027-01-01. EDHREC names a double-faced
    card ``A // B`` and a ``.dck`` names it ``A``, so a DFC the deck held
    was offered as the top add under its full name, and the held copy was
    ranked the worst cut with fit 0."""
    return match_key(name or "")


def commander_entries(page: CommanderPage) -> dict[str, CardEntry]:
    """Name key -> the commander page's row (first occurrence)."""
    out: dict[str, CardEntry] = {}
    for rows in (page.top_cards, page.high_synergy_cards, page.new_cards,
                 *page.category_lists.values()):
        for row in rows:
            out.setdefault(_k(row.name), row)
    return out


def commander_land_names(page: CommanderPage) -> set[str]:
    """Lowercased names in the commander page sections EDHREC heads as lands."""
    return {_k(row.name) for header, rows in page.category_lists.items()
            if "land" in header.lower() for row in rows}


def _tables(card_pages: Mapping[str, CardPage]):
    """pick (lowercased) -> (display name, {co-card lowercased: row}), and the
    set of names any page files under a land header."""
    tables: dict[str, tuple[str, dict[str, CardEntry]]] = {}
    lands: set[str] = set()
    for pick, page in card_pages.items():
        # ``CardPage.co_cards`` / ``land_names`` key by lowercase name
        # (other callers rely on that); re-keyed here, first row kept.
        rows: dict[str, CardEntry] = {}
        for _lc, row in page.co_cards().items():
            rows.setdefault(_k(row.name), row)
        tables[_k(pick)] = (pick, rows)
        lands |= {_k(n) for n in page.land_names()}
    return tables, lands


def _fit(name_lc: str, tables, skip: str = ""):
    """(fit %, support, n, supporters, over_base) for one card over the pick
    tables. ``over_base`` = sum of P(card | pick) / sum of the base share
    each of those pages implies (P / lift), over the picks that list the
    card with a lift."""
    hits: list[tuple[str, float]] = []
    n = 0
    cond = base = 0.0
    for pick_lc, (pick, rows) in tables.items():
        if pick_lc == skip:
            continue
        n += 1
        row = rows.get(name_lc)
        if row is not None and row.inclusion_pct > 0:
            hits.append((pick, row.inclusion_pct))
            if row.lift > 0:
                cond += row.inclusion_pct
                base += row.inclusion_pct / row.lift
    if n == 0:
        return 0.0, 0, 0, (), None
    hits.sort(key=lambda h: (-h[1], h[0]))
    return (sum(p for _, p in hits) / n, len(hits), n, tuple(hits[:3]),
            (cond / base) if base > 0 else None)


def sort_recs(recs: Iterable[Rec], by: str = "fit") -> list[Rec]:
    """``fit``: best fit first. ``specific``: highest over-base first among
    cards with fit >= ``SPECIFIC_MIN_FIT_PCT`` (the rest follow, by fit).
    Ties break on commander inclusion, then name: deterministic."""
    if by not in ("fit", "specific"):
        raise ValueError(f"sort must be 'fit' or 'specific', got {by!r}")
    tail = lambda r: (-r.fit_pct, -(r.inclusion_pct or 0.0), r.name)   # noqa: E731
    if by == "fit":
        return sorted(recs, key=tail)
    def key(r: Rec):
        floor = r.fit_pct >= SPECIFIC_MIN_FIT_PCT and r.over_base is not None
        return (0, -(r.over_base or 0.0), *tail(r)) if floor else (1, 0.0, *tail(r))
    return sorted(recs, key=key)


def score_adds(
    commander_page: Optional[CommanderPage],
    card_pages: Mapping[str, CardPage],
    deck_names: Iterable[str],
    *,
    commander_names: Iterable[str] = (),
    include_lands: bool = False,
    off_page_ok: Optional[Callable[[str], bool]] = None,
    role_of: Optional[Callable[[str], str]] = None,
    sort: str = "fit",
) -> list[Rec]:
    """Cards NOT in the deck, best first (see ``sort_recs``).

    Candidates are the cards on the COMMANDER page. That is deliberate: a
    card page's share is "of the decks where the card is legal", so a
    mono-red goblin's page happily reports Swords to Plowshares at 58%.
    Measured 2026-12-20: with every co-card allowed, the top 10 for a
    Selesnya deck included Counterspell and Anguished Unmaking. The
    commander page is colour-legal by construction. ``off_page_ok`` opens
    the pool to other co-cards for which it returns True (the CLI passes a
    colour-identity check over already-snapshotted oracle cards).
    """
    tables, page_lands = _tables(card_pages)
    cmdr = commander_entries(commander_page) if commander_page else {}
    lands = page_lands | (commander_land_names(commander_page) if commander_page else set())
    owned = {_k(n) for n in deck_names} | {_k(n) for n in commander_names}
    display: dict[str, str] = {lc: row.name for lc, row in cmdr.items()}
    if off_page_ok is not None:
        for _pick, rows in tables.values():
            for lc, row in rows.items():
                if lc not in display and lc not in owned and off_page_ok(row.name):
                    display[lc] = row.name
    out: list[Rec] = []
    for lc, name in display.items():
        if lc in owned or is_basic_land(name):
            continue
        land = lc in lands
        if land and not include_lands:
            continue
        fit, support, n, supporters, over_base = _fit(lc, tables)
        entry = cmdr.get(lc)
        out.append(Rec(
            name=name, fit_pct=fit, support=support, picks=n,
            inclusion_pct=entry.inclusion_pct if entry else None,
            lift=entry.lift if entry else None,
            supporters=supporters, over_base=over_base,
            role=role_of(name) if role_of else "", is_land=land))
    return sort_recs(out, sort)


def score_cuts(
    commander_page: Optional[CommanderPage],
    card_pages: Mapping[str, CardPage],
    deck_nonlands: Iterable[str],
    *,
    role_of: Optional[Callable[[str], str]] = None,
) -> list[Rec]:
    """Cards IN the deck, worst fit first: the same statistic, each card
    scored against every OTHER pick (never against its own page)."""
    tables, _ = _tables(card_pages)
    cmdr = commander_entries(commander_page) if commander_page else {}
    out: list[Rec] = []
    for name in deck_nonlands:
        # The owner's standing rule: Sol Ring, Arcane Signet and Command
        # Tower are never cut candidates.
        lc = _k(name)
        if is_protected_staple(name):
            continue
        fit, support, n, supporters, over_base = _fit(lc, tables, skip=lc)
        entry = cmdr.get(lc)
        out.append(Rec(
            name=name, fit_pct=fit, support=support, picks=n,
            inclusion_pct=entry.inclusion_pct if entry else None,
            lift=entry.lift if entry else None,
            supporters=supporters, over_base=over_base,
            role=role_of(name) if role_of else ""))
    out.sort(key=lambda r: (r.fit_pct, r.inclusion_pct or 0.0, r.name))
    return out


def top_by_commander_inclusion(
    commander_page: CommanderPage, deck_names: Iterable[str], k: int = G1_TOP_K,
    *, commander_names: Iterable[str] = (), extra_lands: Iterable[str] = (),
) -> list[str]:
    """The baseline G1 compares against: the commander page's most-included
    nonland cards the deck does not run -- what the advisor recommends today."""
    owned = {_k(n) for n in deck_names} | {_k(n) for n in commander_names}
    lands = commander_land_names(commander_page) | {_k(n) for n in extra_lands}
    rows = [row for lc, row in commander_entries(commander_page).items()
            if lc not in owned and lc not in lands and not is_basic_land(row.name)]
    rows.sort(key=lambda r: (-r.inclusion_pct, r.name))
    return [r.name for r in rows[:k]]


def g1_deck(
    commander_page: CommanderPage,
    card_pages: Mapping[str, CardPage],
    deck_names: Sequence[str],
    *,
    commander_names: Iterable[str] = (),
    k: int = G1_TOP_K,
) -> dict:
    """G1 for one deck: top-k adds vs top-k by commander inclusion, both
    drawn from the SAME pool (the commander page's nonland cards the deck
    does not run), so they can differ only through the conditioning.

    ``fit`` is the gate as the scope note wrote it. ``specific`` (the
    over-base order) is measured beside it because ``fit`` turned out to
    differ from the commander page mostly by promoting generic staples.
    ``differs`` is "the two sets are not identical"; the shared count is
    reported so a one-card difference is visible as such.
    """
    _, page_lands = _tables(card_pages)
    baseline = top_by_commander_inclusion(
        commander_page, deck_names, k, commander_names=commander_names,
        extra_lands=page_lands)
    out = {"picks_with_pages": len(card_pages), "top_by_inclusion": baseline}
    adds = score_adds(commander_page, card_pages, deck_names,
                      commander_names=commander_names)
    for reading in ("fit", "specific"):
        names = [r.name for r in sort_recs(adds, reading)[:k]]
        shared = len({_k(n) for n in names} & {_k(n) for n in baseline})
        out[reading] = {"top": names, "shared": shared,
                        "differs": {_k(n) for n in names}
                        != {_k(n) for n in baseline}}
    return out


def g1_verdict(per_deck: Mapping[str, dict], reading: str = "fit") -> dict:
    """Roll the per-deck results up to the gate: passes when the lists
    differ in at least ``G1_PASS_SHARE`` of the decks."""
    n = len(per_deck)
    differing = sum(1 for d in per_deck.values() if d[reading]["differs"])
    shared = [d[reading]["shared"] for d in per_deck.values()]
    return {"reading": reading, "decks": n, "differing": differing,
            "mean_shared_of_top_k": (sum(shared) / n) if n else 0.0,
            "passes": bool(n) and differing / n >= G1_PASS_SHARE}


# --------------------------------------------------------------------------- #
# I/O: decks, pages, bundles
# --------------------------------------------------------------------------- #
def read_deck(path: Path) -> tuple[list[str], list[str]]:
    """(commanders, main card names in deck order) from a Forge .dck."""
    text = read_deck_text(path, warn=False)
    return section_card_names(text, "Commander"), main_card_names(text)


def load_bundle(path: Path) -> dict[str, dict]:
    """Read a page bundle written by ``scripts/trim_edhrec_pages.py``:
    ``{"pages": {"cards/<slug>": <document>, "commanders/<slug>": ...}}``,
    plain JSON or .gz / .xz. This is how tests, G1 and ``--pages`` run with
    no network on real captured pages."""
    raw = path.read_bytes()
    if path.suffix == ".xz":
        raw = lzma.decompress(raw)
    elif path.suffix == ".gz":
        raw = gzip.decompress(raw)
    data = json.loads(raw.decode("utf-8"))
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, dict):
        raise ValueError(f"{path}: not a page bundle (no 'pages' object)")
    return pages


def bundle_sources(pages: Mapping[str, dict]):
    """(fetch_commander, fetch_card) that serve parsed pages from a bundle,
    through the same parsers the live fetch uses."""
    def fetch_commander(name: str) -> Optional[CommanderPage]:
        slug = edhrec_client.commander_slug(name)
        doc = pages.get(f"commanders/{slug}")
        if doc is None:
            return None
        return edhrec_client._page_from_payload(name, slug, doc)

    def fetch_card(name: str) -> Optional[CardPage]:
        slug = edhrec_client.card_slug(name)
        doc = pages.get(f"cards/{slug}")
        if doc is None:
            return None
        return edhrec_client.card_page_from_payload(name, slug, doc)

    return fetch_commander, fetch_card


def collect_card_pages(
    picks: Sequence[str],
    *,
    fetch: Callable[[str], Optional[CardPage]] = edhrec_client.fetch_card_page,
    is_cached: Callable[[str], bool] = edhrec_client.card_page_is_cached,
    max_fetches: int = MAX_FETCHES_PER_SESSION,
    is_land: Optional[Callable[[str], bool]] = None,
) -> tuple[dict[str, CardPage], FetchReport]:
    """One page per pick, in deck order, spending at most ``max_fetches``
    cold fetches (FP21-D3). Cached pages are free and always used, so a
    second run continues where the cap stopped the first.

    A pick is dropped as a land when ``is_land`` says so or when its own
    page's type line does -- the page is the authority that needs no
    Scryfall lookup. (A land found that way has already cost its fetch.)
    """
    pages: dict[str, CardPage] = {}
    report = FetchReport(cap=max_fetches)
    seen: set[str] = set()
    for name in picks:
        lc = _k(name)
        if lc in seen or is_basic_land(name) or (is_land and is_land(name)):
            continue
        seen.add(lc)
        report.picks += 1
        cached = bool(is_cached(name))
        if not cached and report.fetched >= max_fetches:
            report.skipped_cap.append(name)
            continue
        page = fetch(name)
        if cached:
            report.cached += 1
        else:
            report.fetched += 1
        if page is None:
            if cached:
                report.cached -= 1
            report.missing.append(name)
            continue
        if "land" in page.type_line.split("//")[0].lower():
            report.picks -= 1
            if cached:
                report.cached -= 1
            continue
        pages[name] = page
    return pages, report


def _cached_role(name: str) -> str:
    """Role bucket from an already-snapshotted oracle card; "" when the card
    was never looked up. Never touches the network: this command's network
    budget is the EDHREC cap and nothing else."""
    try:
        from .scryfall_client import lookup_card
        from .staples import role_bucket
        card = lookup_card(name, cache_only=True)
    except Exception:  # noqa: BLE001 -- a role label must never fail the report
        return ""
    if not card:
        return ""
    from .card_text import text_and_types
    return role_bucket(*text_and_types(card))


def _cached_is_land(name: str) -> bool:
    try:
        from .scryfall_client import lookup_card
        card = lookup_card(name, cache_only=True)
    except Exception:  # noqa: BLE001
        return False
    return bool(card) and "land" in (card.get("type_line") or "").split("//")[0].lower()


def _cached_identity_check(commanders: Sequence[str]) -> Callable[[str], bool]:
    """Colour-identity test for ``--any-card`` over snapshotted oracle cards
    only. Unknown card or unknown commander identity -> False: an off-page
    card is admitted only when it is KNOWN to be legal."""
    try:
        from .scryfall_client import lookup_card
    except Exception:  # noqa: BLE001
        return lambda _name: False
    allowed: set[str] = set()
    for commander in commanders:
        card = lookup_card(commander, cache_only=True)
        if not card:
            return lambda _name: False
        allowed |= set(card.get("color_identity") or [])

    def ok(name: str) -> bool:
        card = lookup_card(name, cache_only=True)
        return bool(card) and set(card.get("color_identity") or []) <= allowed
    return ok


def _gather(deck_path: Path, pages: Optional[Mapping[str, dict]], max_fetches: int,
            is_land: Optional[Callable[[str], bool]]):
    """Deck -> (commanders, main, commander page, card pages, fetch report).
    ``pages`` (a loaded bundle) replaces the network entirely."""
    commanders, main = read_deck(deck_path)
    if not commanders:
        return commanders, main, None, {}, FetchReport(cap=max_fetches)
    if pages is not None:
        fetch_commander, fetch_card = bundle_sources(pages)
        is_cached: Callable[[str], bool] = lambda _name: True   # noqa: E731
    else:
        fetch_commander = edhrec_client.fetch_commander_page
        fetch_card = edhrec_client.fetch_card_page
        is_cached = edhrec_client.card_page_is_cached
    commander_page = fetch_commander(commanders[0])
    # The commander page's own land sections name most of a deck's lands
    # for free -- no Scryfall, and no card-page fetch spent on a land.
    known_lands = commander_land_names(commander_page) if commander_page else set()

    def land(name: str) -> bool:
        return _k(name) in known_lands or bool(is_land and is_land(name))

    card_pages, report = collect_card_pages(
        main, fetch=fetch_card, is_cached=is_cached, max_fetches=max_fetches, is_land=land)
    return commanders, main, commander_page, card_pages, report


def recommend(
    deck_path: Path,
    *,
    pages: Optional[Mapping[str, dict]] = None,
    max_fetches: int = MAX_FETCHES_PER_SESSION,
    include_lands: bool = False,
    any_card: bool = False,
    sort: str = "fit",
    role_of: Optional[Callable[[str], str]] = _cached_role,
    is_land: Optional[Callable[[str], bool]] = _cached_is_land,
) -> dict:
    """Everything ``commander recs`` prints, as data."""
    commanders, main, commander_page, card_pages, report = _gather(
        deck_path, pages, max_fetches, is_land)
    if not commanders:
        return {"error": f"{deck_path}: no [Commander] section"}
    picked_lc = {_k(n) for n in (*card_pages, *report.skipped_cap, *report.missing)}
    nonlands = [n for n in dict.fromkeys(main) if _k(n) in picked_lc]
    return {
        "deck": str(deck_path), "commander": commanders[0],
        "commander_page": commander_page is not None,
        "fetch": report,
        "sort": sort,
        "adds": score_adds(commander_page, card_pages, main,
                           commander_names=commanders, include_lands=include_lands,
                           off_page_ok=_cached_identity_check(commanders) if any_card else None,
                           role_of=role_of, sort=sort),
        "cuts": score_cuts(commander_page, card_pages, nonlands, role_of=role_of),
    }


def g1_report(deck_paths: Sequence[Path], pages: Optional[Mapping[str, dict]] = None,
              max_fetches: int = MAX_FETCHES_PER_SESSION) -> dict:
    """G1 over a set of decks. Decks whose commander page or card pages are
    unavailable are listed under ``skipped`` and not counted."""
    per_deck: dict[str, dict] = {}
    skipped: dict[str, str] = {}
    for path in deck_paths:
        commanders, main, commander_page, card_pages, report = _gather(
            path, pages, max_fetches, _cached_is_land)
        if not commanders:
            skipped[path.name] = "no [Commander] section"
        elif commander_page is None:
            skipped[path.name] = "no commander page"
        elif not card_pages:
            skipped[path.name] = "no card pages"
        else:
            result = g1_deck(commander_page, card_pages, main, commander_names=commanders)
            result["commander"] = commanders[0]
            result["fetch"] = report.line()
            per_deck[path.name] = result
    return {"k": G1_TOP_K, "pass_share": G1_PASS_SHARE, "decks": per_deck,
            "skipped": skipped,
            "verdict": {r: g1_verdict(per_deck, r) for r in ("fit", "specific")}}


# --------------------------------------------------------------------------- #
# Rendering + CLI
# --------------------------------------------------------------------------- #
def _pct(value: Optional[float]) -> str:
    return "    -" if value is None else f"{value:4.0f}%"


def _row(rec: Rec) -> str:
    lift = "    -" if rec.lift is None else f"{rec.lift:5.1f}"
    over = "     -" if rec.over_base is None else f"x{rec.over_base:5.1f}"
    why = ", ".join(f"{name} {p:.0f}%" for name, p in rec.supporters)
    role = f" [{rec.role}]" if rec.role else ""
    return (f"  {rec.name[:34]:34s} {_pct(rec.fit_pct)}  {over}  {_pct(rec.inclusion_pct)}  {lift}"
            f"  {rec.support:2d}/{rec.picks:<2d}{role}  {why}")


_HEADER = (f"  {'card':34s} {'fit':>5s}  {'x base':>6s}  {'incl':>5s}  {'lift':>5s}  {'by':>5s}  "
           "strongest picks (share of their decks running the card)")


def render_text(result: dict, top: int = 20, cuts: int = 10) -> str:
    report: FetchReport = result["fetch"]
    lines = [f"Build assist for {Path(result['deck']).name} -- {result['commander']}",
             report.line(),
             "fit    = mean share of the picked cards' decks that also run the card "
             "(EDHREC card pages)",
             "x base = fit / the fit the card's general popularity alone would give "
             "(x1 = nothing deck-specific)",
             "incl = share of this commander's decks running it; lift = EDHREC's "
             "commander-page lift ('-' = not on the commander page)"]
    if not result["commander_page"]:
        lines.append("commander page unavailable: incl and lift are blank")
    if report.cached + report.fetched - len(report.missing) <= 0:
        lines.append("no card pages available -- nothing to condition on")
        return "\n".join(lines)
    by = "fit" if result.get("sort", "fit") == "fit" else \
        f"x base (fit >= {SPECIFIC_MIN_FIT_PCT:.0f}%)"
    if top > 0 and result["adds"]:
        lines += ["", f"Adds -- top {min(top, len(result['adds']))} by {by}", _HEADER]
        lines += [_row(r) for r in result["adds"][:top]]
    if cuts > 0 and result["cuts"]:
        lines += ["", f"Cuts -- the {min(cuts, len(result['cuts']))} deck cards the rest "
                      "of the deck vouches for least", _HEADER]
        lines += [_row(r) for r in result["cuts"][:cuts]]
    if report.skipped_cap:
        lines += ["", "not yet conditioned on (cap): " + ", ".join(report.skipped_cap)]
    if report.missing:
        lines += ["", "no card page available (unknown to EDHREC, a failed fetch, or a "
                      "land nothing identified): " + ", ".join(report.missing)]
    return "\n".join(lines)


def render_g1(report: dict) -> str:
    lines = [f"G1 -- does fit say something the commander page does not? "
             f"(top {report['k']} adds by fit vs top {report['k']} by commander inclusion)"]
    for name, d in report["decks"].items():
        lines.append(f"\n{name} ({d['commander']}; {d['fetch']})")
        lines.append("  by inclusion:        " + ", ".join(d["top_by_inclusion"]))
        for reading, label in (("fit", "by fit:             "),
                               ("specific", "by over-base:       ")):
            lines.append(f"  {label} " + ", ".join(d[reading]["top"]))
            lines.append(f"    shared with inclusion list: {d[reading]['shared']} of "
                         f"{report['k']} -> {'differs' if d[reading]['differs'] else 'same'}")
    for name, why in report["skipped"].items():
        lines.append(f"\n{name}: skipped ({why})")
    lines.append("")
    for reading, v in report["verdict"].items():
        lines.append(
            f"{reading:8s}: lists differ in {v['differing']} of {v['decks']} decks, "
            f"mean {v['mean_shared_of_top_k']:.1f} of {report['k']} shared -> "
            f"{'PASS' if v['passes'] else 'FAIL'} "
            f"(needs >= {report['pass_share']:.0%} of decks)")
    n = len(report["decks"])
    if n < 20:
        lines.append(f"n = {n} decks: a small sample; the gate was specified on a "
                     "58-deck corpus.")
    return "\n".join(lines)


def _jsonable(result: dict) -> dict:
    out = dict(result)
    out["fetch"] = asdict(result["fetch"])
    out["adds"] = [asdict(r) for r in result["adds"]]
    out["cuts"] = [asdict(r) for r in result["cuts"]]
    return out


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="commander-recs",
        description="Deck-conditional card recommendations from EDHREC card pages: "
                    "what is played alongside the cards this deck already runs.")
    ap.add_argument("decks", nargs="+", type=Path, help="Forge .dck file(s)")
    ap.add_argument("--top", type=int, default=20, help="adds to show (default 20)")
    ap.add_argument("--cuts", type=int, default=10, help="cuts to show (default 10)")
    ap.add_argument("--lands", action="store_true", help="include lands among the adds")
    ap.add_argument("--sort", choices=("fit", "specific"), default="fit",
                    help="fit: best fit first (default). specific: highest 'x base' first "
                         f"among cards with fit >= {SPECIFIC_MIN_FIT_PCT:.0f}%% -- what this "
                         "deck wants more than decks in general do")
    ap.add_argument("--any-card", action="store_true",
                    help="also consider cards that are not on the commander's EDHREC page, "
                         "when a cached oracle card shows they fit the colour identity")
    ap.add_argument("--max-fetches", type=int, default=MAX_FETCHES_PER_SESSION,
                    help=f"cold card-page fetches this run (default and ceiling "
                         f"{MAX_FETCHES_PER_SESSION}; cached pages are free)")
    ap.add_argument("--pages", type=Path,
                    help="serve pages from a captured bundle (scripts/trim_edhrec_pages.py) "
                         "instead of the network")
    ap.add_argument("--g1", action="store_true",
                    help="measure gate G1 over the given decks instead of recommending")
    ap.add_argument("--json", action="store_true", help="print JSON")
    args = ap.parse_args(argv)
    if not 0 <= args.max_fetches <= MAX_FETCHES_PER_SESSION:
        ap.error(f"--max-fetches must be 0..{MAX_FETCHES_PER_SESSION}")
    pages = None
    if args.pages:
        try:
            pages = load_bundle(args.pages)
        except (OSError, ValueError, lzma.LZMAError) as exc:
            print(f"commander-recs: cannot read {args.pages}: {exc}", file=sys.stderr)
            return 2
    for path in args.decks:
        if not path.is_file():
            print(f"commander-recs: no such deck file: {path}", file=sys.stderr)
            return 2
    if args.g1:
        report = g1_report(args.decks, pages, args.max_fetches)
        print(json.dumps(report, indent=2) if args.json else render_g1(report))
        return 0 if report["decks"] else 1
    status = 0
    for i, path in enumerate(args.decks):
        result = recommend(path, pages=pages, max_fetches=args.max_fetches,
                           include_lands=args.lands, any_card=args.any_card,
                           sort=args.sort)
        if result.get("error"):
            print(f"commander-recs: {result['error']}", file=sys.stderr)
            status = 1
            continue
        if i and not args.json:
            print()
        print(json.dumps(_jsonable(result), indent=2) if args.json
              else render_text(result, args.top, args.cuts))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
