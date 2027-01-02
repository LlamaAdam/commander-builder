"""Local improvement advisor — produce swap recommendations without a
browser-Claude session.

The Moxfield audit prompt (`prompts/moxfield_audit_v3.md`) is the gold-standard
proposer, but it requires a browser-equipped Claude session (with
`javascript_tool` and `get_page_text`). This module is the **non-browser
alternative**: it builds a swap recommendation from data we *already pull
locally*:

  - EDHREC commander page via `edhrec_client` (HTML scrape; no Moxfield API)
  - Scryfall card metadata via `scryfall_client`
  - The deck's own performance history from `knowledge_log` + `_matches/`
    (reveal weaknesses like "high draw rate → no finishers")

It then either:
  - Renders a heuristic swap proposal from EDHREC inclusion-% deltas (cheap,
    deterministic, no LLM)
  - OR asks Claude (or local Ollama) to synthesize a swap manifest given the
    diagnosis + EDHREC data + current deck

Output mirrors the `audit_manifest.json` schema, so the result flows directly
into `iteration_loop.run_one_iteration` like a normal audit.

Public API:

    from commander_builder.improvement_advisor import advise

    rec = advise(
        deck_path=Path("[USER] Hakbal of the Surging Soul [B3].dck"),
        bracket=3,
    )
    # rec is a dict matching audit_manifest schema:
    #   { added, removed, rationale, audit_version, ... }

CLI:

    commander-advise --user "[USER] Hakbal of the Surging Soul [B3].dck" --bracket 3
    commander-advise --user "..." --bracket 3 --output advice.json
    commander-advise --user "..." --bracket 3 --source bracket_peers
    commander-advise --user "..." --bracket 3 --source claude
    commander-advise --user "..." --bracket 3 --source claude --claude-model claude-haiku-4-5
    commander-advise --user "..." --bracket 3 --budget          # skip ABU duals + fetches
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from . import dck_utils
from .card_text import card_type_line, rules_text, text_and_types
from .edhrec_client import (
    AverageDeck,
    CardEntry,
    CommanderPage,
    fetch_average_deck,
    fetch_commander_page,
    fetch_tag_page,
    partner_slug,
    tribe_tag_slug,
)
from .forge_runner import VENDOR_FORGE
from .moxfield_import import find_top_liked_decks_for_commander
from .scryfall_client import _parse_commander_names_from_dck, lookup_card
from .staples import (  # noqa: F401
    ROLE_SATURATION_THRESHOLDS,
    classify_role,
    count_deck_roles,
    detect_themes,
    detect_tribal_type,
    essential_manabase_for_colors,
    is_basic_land,
    is_land,
    is_role_saturated,
    is_universal_staple,
    render_frequency_label,
    tribal_essential_lands,
)

DECK_DIR = VENDOR_FORGE / "userdata" / "decks" / "commander"
MATCH_DIR = DECK_DIR / "_matches"

# How many candidate adds + cuts to recommend. Roughly matches the audit
# prompt's expected swap-list size for a single-iteration pass.
DEFAULT_ADD_LIMIT = 8
DEFAULT_CUT_LIMIT = 8

# Inclusion% threshold below which a card is unlikely to be a top add.
MIN_INCLUSION_PCT_FOR_ADD = 30.0

# Synergy% threshold for the "high synergy" buckets — these get prioritized
# even if their inclusion is moderate.
MIN_SYNERGY_PCT = 25.0


# Dataclasses live in _advisor_models so the per-source recommender
# modules can share them without circular imports through this
# orchestrator. Re-exported here so external imports
# (`from commander_builder.improvement_advisor import AdviceReport`)
# stay valid.
from ._advisor_models import (
    AdviceReport,
    AdvicePhase,
    DeckDiagnosis,
    SwapRecommendation,
)


# --- Diagnosis (read past performance from local data) --------------------

def _aggregate_match_history(deck_filename: str, match_dir: Path = MATCH_DIR) -> DeckDiagnosis:
    """Walk `_matches/<deck>_*.json` reports and aggregate. Empty diagnosis
    when there are no prior matches."""
    diag = DeckDiagnosis()
    if not match_dir.exists():
        return diag

    # Filter by stem-prefix match — the run_match output filename starts with
    # a sanitized version of the deck filename.
    stem = re.sub(r"[^\w-]+", "_", Path(deck_filename).stem).strip("_")
    reports = sorted(
        match_dir.glob(f"{stem}_*.json"),
        key=lambda p: p.stat().st_mtime,
    )
    if not reports:
        return diag

    # Aggregate across reports.
    total_games = 0
    total_wins = 0
    total_draws = 0
    life_sum = 0.0
    life_count = 0
    damage_sum = 0.0
    damage_count = 0
    fastest_loss: Optional[int] = None
    for path in reports:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        total_games += data.get("games_played", 0)
        total_wins += data.get("user_wins", 0)
        total_draws += data.get("draws", 0)
        if data.get("avg_user_ending_life") is not None:
            life_sum += data["avg_user_ending_life"] * data.get("games_played", 0)
            life_count += data.get("games_played", 0)
        if data.get("avg_user_damage_taken") is not None:
            damage_sum += data["avg_user_damage_taken"] * data.get("games_played", 0)
            damage_count += data.get("games_played", 0)
        if data.get("fastest_loss_turn") is not None:
            cur = fastest_loss
            fastest_loss = (
                data["fastest_loss_turn"] if cur is None
                else min(cur, data["fastest_loss_turn"])
            )

    decisive = total_games - total_draws
    diag.games_played = total_games
    diag.draws = total_draws
    diag.draw_rate = total_draws / total_games if total_games else 0.0
    # None, not 0.0, with no decisive game: "never won" needs a game.
    diag.win_rate = total_wins / decisive if decisive > 0 else None
    diag.avg_ending_life = round(life_sum / life_count, 1) if life_count else None
    diag.avg_damage_taken = round(damage_sum / damage_count, 1) if damage_count else None
    diag.fastest_loss_turn = fastest_loss

    # Heuristic pattern detection.
    signals: list[str] = []
    if diag.draw_rate >= 0.5:
        signals.append(
            f"high draw rate ({diag.draw_rate:.0%}) - deck likely lacks "
            f"a closer / finisher"
        )
    if diag.win_rate is not None and diag.win_rate < 0.15 and decisive >= 5:
        signals.append(
            f"low win rate ({diag.win_rate:.0%}) over {decisive} decisive games"
        )
    if diag.avg_ending_life is not None and diag.avg_ending_life >= 25:
        signals.append("deck survives well; problem is offense, not defense")
    if diag.avg_ending_life is not None and diag.avg_ending_life <= 5:
        signals.append("deck consistently ends low - defense / sustain is weak")
    if diag.fastest_loss_turn is not None and diag.fastest_loss_turn <= 8:
        signals.append(
            f"fastest loss at turn {diag.fastest_loss_turn} - vulnerable to "
            f"early aggression / no T1-T3 interaction"
        )
    # Tag each signal with the role that addresses it. The advisor uses
    # these tags to re-rank role-categorized adds so the diagnosis directly
    # maps to which add bucket gets surfaced first.
    diag.priority_roles = _signals_to_priority_roles(signals)
    diag.weakness_signals = signals

    parts = []
    if diag.win_rate is not None:
        parts.append(f"{total_wins}W/{decisive - total_wins}L/{total_draws}D over {total_games} games (win rate {diag.win_rate:.0%})")
    if signals:
        parts.append("; ".join(signals))
    diag.pattern_summary = ". ".join(parts) if parts else "Insufficient match history."

    return diag


# --- Card-level signals from EDHREC ---------------------------------------

# Signal-to-roles map + _signals_to_priority_roles + heuristic
# recommender all live in _advisor_heuristic. Re-exported here so
# external imports (and the legacy in-file `_aggregate_match_history`
# that calls `_signals_to_priority_roles`) still resolve.
from ._advisor_heuristic import (  # noqa: E402
    MIN_INCLUSION_PCT_FOR_ADD,
    MIN_SYNERGY_PCT,
    _heuristic_swap_recommendations,
    _signals_to_priority_roles,
)


# Kept here only to avoid touching the constant during the chunked
# refactor — the orchestrator's _aggregate_match_history uses
# _signals_to_priority_roles which now lives in _advisor_heuristic.


# Post-recommendation filters extracted to _advisor_filters. Plus the
# manabase recommender. All re-exported here so external callers
# don't see the move.
from ._advisor_filters import (  # noqa: E402,F401
    _dedupe_adds,
    _filter_for_deck_rules,
    _filter_for_ownership,
    _filter_for_politics,
    _filter_for_saturation,
    _flag_popular_adds,
    _hold_popular_lands,
    _keep_pairs_aligned,
    _popular_adds_first,
    _validate_card_names,
)
from ._advisor_manabase import _missing_manabase_recommendations  # noqa: E402,F401


def _role_for_card(card_name: str) -> str:
    """Wrapper preserved for backward-compatible public imports.

    The actual implementation lives in ``_advisor_role_helpers``
    so per-source recommender modules can import from there
    without circular references through this orchestrator.
    """
    from ._advisor_role_helpers import _role_for_card as _impl
    return _impl(card_name)


def _category_from_type_line(type_line: str) -> Optional[str]:
    """Map a Scryfall ``type_line`` to an EDHREC-style section header.

    Used as a fallback when the EDHREC commander page's
    ``category_lists`` doesn't cover an average-deck entry — without
    this, ~21% of preview cards land in the UI's catch-all 'Other'
    bucket. Section names mirror EDHREC's headers so grouping stays
    consistent with EDHREC-categorized cards.

    Priority order matters for compound types:
    - ``Artifact Creature`` → ``Creatures`` (matches EDHREC's bucketing)
    - ``Legendary Planeswalker`` → ``Planeswalkers``
    - ``Basic Land — Forest`` → ``Lands``

    Returns ``None`` for empty / unrecognized type lines (e.g. ``Tribal``,
    ``Phenomenon``) so the UI's null-category 'Other' fallback still
    kicks in rather than the helper inventing a label.
    """
    if not type_line:
        return None
    tl = type_line.lower()
    if "creature" in tl:
        return "Creatures"
    if "planeswalker" in tl:
        return "Planeswalkers"
    if "battle" in tl:
        return "Battles"
    if "land" in tl:
        return "Lands"
    if "instant" in tl:
        return "Instants"
    if "sorcery" in tl:
        return "Sorceries"
    if "enchantment" in tl:
        return "Enchantments"
    if "artifact" in tl:
        return "Artifacts"
    return None


def _enrich_edhrec_categories_from_scryfall(
    edhrec_categories: dict,
    average_deck,
    lookup_fn=None,
) -> dict:
    """Mutate-and-return ``edhrec_categories`` with Scryfall-derived
    fallback entries for any ``average_deck`` card missing from the
    EDHREC commander-page map.

    Cards Scryfall can't resolve (custom cards, typos, transient
    outage) or whose ``type_line`` doesn't map to a known section
    stay absent from the dict — the UI surfaces those as 'Other'.

    ``lookup_fn`` is the Scryfall lookup callable; defaults to the
    shared ``scryfall_client.lookup_card`` (disk-cached). Injected
    for testability. Per-card exceptions are swallowed so a network
    blip on one card doesn't poison the whole enrichment pass.
    """
    if average_deck is None:
        return edhrec_categories
    cards = getattr(average_deck, "cards", None) or []
    if not cards:
        return edhrec_categories
    if lookup_fn is None:
        lookup_fn = lookup_card
    for entry in cards:
        name = getattr(entry, "name", None) or ""
        key = name.lower()
        if not key or key in edhrec_categories:
            continue
        try:
            card = lookup_fn(name)
        except Exception:
            card = None
        if card is None:
            continue
        type_line = card_type_line(card).split("//", 1)[0].strip()
        fallback = _category_from_type_line(type_line)
        if fallback:
            edhrec_categories[key] = fallback
    return edhrec_categories




# --- Bracket-peers recommender (sources from other tuned builds) ----------
#
# The bracket-peers source + Claude-prompt peer summary live in
# _advisor_bracket_peers. Re-exported here so existing
# `from commander_builder.improvement_advisor import _peer_card_frequency`
# style imports keep working.
from ._advisor_bracket_peers import (  # noqa: E402
    DEFAULT_BRACKET_PEERS_N,
    _bracket_peers_recommendations,
    _collect_bracket_peer_summary_for_prompt,
    _default_min_refs,
    _extract_main_cards_from_moxfield_json,
    _peer_card_frequency,
)



# --- LLM-aided variant (Claude) -------------------------------------------
#
# System prompt + _claude_swap_recommendations live in _advisor_claude
# so the per-source modules each have ~one file. Re-exported here.
from ._advisor_claude import (  # noqa: E402
    DEFAULT_CLAUDE_MODEL,
    _CLAUDE_ADVISOR_SYSTEM,
    _claude_swap_recommendations,
)

# --- Public entry ----------------------------------------------------------

#: Tag pages fetched from the deck's OWN evidence (intent themes, tribe,
#: detected themes), in that priority. Free-text pages are extra — see
#: ``_fetch_tag_pages_lazy`` (R3 F-03).
DERIVED_TAG_PAGE_CAP = 4
#: Additional pages for slugs an intent's free text mentions. Matches
#: ``intent.FREE_TEXT_SLUG_CAP`` — the two bound the same list from either
#: end so a longer free-text list can never cost more round-trips.
FREE_TEXT_TAG_PAGE_CAP = 2


def _page_has_cards(page: Optional[CommanderPage]) -> bool:
    return page is not None and bool(
        page.top_cards or page.high_synergy_cards or page.new_cards
        or page.category_lists
    )


def _fetch_page_for_commanders(
    commanders: list[str],
) -> tuple[Optional[CommanderPage], str, str]:
    """The EDHREC page this deck is judged against.

    Returns ``(page, scope, slug_source)``. ``scope`` is ``"solo"`` for
    one commander, ``"pair"`` when EDHREC's page for the commander PAIR
    was used, and ``"solo (no EDHREC page for the pair)"`` when a
    two-commander deck had to fall back to the first commander's own
    page. ``slug_source`` is what to hand ``fetch_average_deck`` for the
    same decks (the pair slug, or the first commander's name).

    WHY (2027-01-01). A partner deck was always read against the FIRST
    commander's solo page: every "Tana" deck with any partner. Its
    popularity figures, adds and cuts were for a different population of
    decks. EDHREC keeps a page per pair (``partner_slug``); both orders
    are tried because the page exists under one of them only.

    The returned page always carries the deck's first commander as
    ``commander_name`` (``fetch_commander_page`` stores a slug there when
    it is given one, and that name feeds the tribal shield, the card-score
    context and the LLM request).
    """
    import dataclasses as _dc
    primary = commanders[0]
    if len(commanders) >= 2:
        for order in (commanders[:2], commanders[1::-1]):
            slug = partner_slug(order)
            try:
                page = fetch_commander_page(slug)
            except Exception:  # noqa: BLE001 - fall through to the solo page
                page = None
            if _page_has_cards(page):
                return _dc.replace(page, commander_name=primary), "pair", slug
        return (fetch_commander_page(primary),
                "solo (no EDHREC page for the pair)", primary)
    return fetch_commander_page(primary), "solo", primary


def advise(
    deck_path: Path,
    bracket: int,
    use_claude: bool = False,
    source: Optional[str] = None,
    deck_dir: Path = DECK_DIR,
    match_dir: Path = MATCH_DIR,
    claude_model: str = DEFAULT_CLAUDE_MODEL,
    budget: bool = False,
    intent_themes: Optional[list[str]] = None,
    api_key: Optional[str] = None,
    collection_path: Optional[Path] = None,
    owned_only: bool = False,
    free_text_themes: Optional[list[str]] = None,
) -> AdviceReport:
    """Generate swap recommendations for one deck.

    ``source`` selects the recommendation backend:

    - ``"heuristic"`` (default when neither ``use_claude`` nor
      ``source`` is set) — EDHREC inclusion% / synergy% over the
      commander's aggregate page. Fast, deterministic, no LLM token
      cost. Worst on tuned high-bracket decks because EDHREC averages
      across all brackets.
    - ``"bracket_peers"`` — top-N highest-liked Moxfield decks for
      this commander **at this bracket**, frequency-ranked. Stays
      archetype-appropriate because the source decks are by definition
      tuned for the same goal. Falls back to heuristic when no
      references can be fetched.
    - ``"claude"`` (or legacy ``use_claude=True``) — LLM-aided
      synthesis. Most expressive; requires ``ANTHROPIC_API_KEY``.

    ``claude_model`` selects the Anthropic tier when source is
    ``"claude"``; defaults to Sonnet. Pass ``"claude-haiku-4-5"`` to
    cut cost ~3-5x on routine audits.

    ``use_claude=True`` is preserved as a legacy alias for
    ``source="claude"`` so existing callers don't break.

    ``api_key`` (optional) is an explicit per-call Anthropic key used
    ONLY by the Claude backend. ``None`` (default) means "use the
    process credential" (``ANTHROPIC_API_KEY`` in the env, typically
    loaded from the credentials file) — identical to prior behavior.
    The web layer passes its BYO key here so a threaded server never
    has to stage per-request secrets in the process-global
    ``os.environ`` (which raced across concurrent requests).

    ``collection_path`` / ``owned_only`` drive the ManaFoundry-parity
    ownership filter. ``collection_path=None`` (default) resolves the
    user's registered collection via ``collection.collection_path()``
    at call time; when NO collection file exists the filter is fully
    inert and output is identical to the pre-feature behavior. With a
    collection present: ``owned_only=False`` (default) annotates each
    add's evidence with ``owned: True/False`` ('flag' mode, so UIs
    can badge unowned picks); ``owned_only=True`` drops unowned adds
    entirely ('exclude' mode) and records them in the report's
    ``skipped_for_ownership``.

    Implementation note: this synchronous entry point collects all
    phases from ``_advise_steps()`` and assembles the final report.
    Callers that want to render partial progress (e.g. the streaming
    ``/api/audit/stream`` endpoint) should drive ``_advise_steps()``
    directly and consume each ``AdvicePhase`` as it arrives.
    """
    final_report: Optional[AdviceReport] = None
    for phase in _advise_steps(
        deck_path, bracket,
        use_claude=use_claude, source=source,
        deck_dir=deck_dir, match_dir=match_dir,
        claude_model=claude_model, budget=budget,
        intent_themes=intent_themes,
        api_key=api_key,
        collection_path=collection_path,
        owned_only=owned_only,
        free_text_themes=free_text_themes,
    ):
        if phase.phase == "complete":
            final_report = phase.data.get("report")
        elif phase.phase == "error":
            # Re-raise to preserve the legacy exception contract — the
            # synchronous entry point has always thrown for missing
            # deck files / no commanders. The streaming endpoint
            # catches this same condition at the generator level and
            # emits an ``error`` phase instead.
            err_type = phase.data.get("type", "RuntimeError")
            err_msg = phase.data.get("reason", "unknown error")
            if err_type == "FileNotFoundError":
                raise FileNotFoundError(err_msg)
            if err_type == "ValueError":
                raise ValueError(err_msg)
            raise RuntimeError(err_msg)
    if final_report is None:
        raise RuntimeError(
            "advise() pipeline ended without emitting a 'complete' phase",
        )
    return final_report


def _advise_steps(
    deck_path: Path,
    bracket: int,
    use_claude: bool = False,
    source: Optional[str] = None,
    deck_dir: Path = DECK_DIR,
    match_dir: Path = MATCH_DIR,
    claude_model: str = DEFAULT_CLAUDE_MODEL,
    budget: bool = False,
    intent_themes: Optional[list[str]] = None,
    api_key: Optional[str] = None,
    collection_path: Optional[Path] = None,
    owned_only: bool = False,
    free_text_themes: Optional[list[str]] = None,
) -> Iterator[AdvicePhase]:
    """Generator version of :func:`advise` — yields ``AdvicePhase``
    events as each stage of the pipeline completes.

    Event sequence (happy path):

    1. ``diagnosis`` — deck context resolved (~10ms): commanders,
       parsed deck cards, prior-match diagnosis.
    2. ``manabase`` — curated manabase essentials computed (~50ms):
       ABU duals / fetches / shocks / bond / tribal lands the deck
       is missing for its color identity.
    3. ``primary`` — source-specific recommendations (~100ms to 8s
       depending on source): the heuristic / bracket_peers / claude
       output. Includes ``effective_source`` which may differ from
       the requested source on fallback.
    4. ``complete`` — saturation filter + Scryfall hallucination
       validator have run; the final ``AdviceReport`` is assembled
       and ready to send.

    Failure modes:

    - File-not-found / no-commanders / bad-source-value: yields a
      single ``error`` phase with ``type`` set to the original
      exception class name. The synchronous ``advise()`` re-raises
      to preserve the legacy exception contract.
    - Mid-pipeline source failures (Claude API down, network blip
      on Moxfield, EDHREC slug mismatch) are NOT errors — they fall
      back to the heuristic and emit a normal ``primary`` event
      with a populated ``fallback_reason``.

    Test guidance: tests that need to inspect a single phase can
    iterate this directly and break early. The synchronous wrapper
    is the legacy contract; this generator is the source of truth.
    """
    # --- Validate inputs early so the error phase fires before any
    # work runs (saves a Scryfall round-trip on bad input).
    if source is None:
        source = "claude" if use_claude else "heuristic"
    if source not in ("heuristic", "claude", "bracket_peers"):
        yield AdvicePhase("error", {
            "type": "ValueError",
            "reason": (
                f"source must be one of heuristic/claude/bracket_peers, "
                f"got {source!r}"
            ),
            "where": "input_validation",
        })
        return

    if not deck_path.is_absolute():
        deck_path = deck_dir / deck_path
    if not deck_path.exists():
        yield AdvicePhase("error", {
            "type": "FileNotFoundError",
            "reason": f"deck not found: {deck_path}",
            "where": "input_validation",
        })
        return

    commanders = _parse_commander_names_from_dck(deck_path)
    if not commanders:
        yield AdvicePhase("error", {
            "type": "ValueError",
            "reason": f"no commanders found in {deck_path.name}",
            "where": "commander_parse",
        })
        return
    primary_commander = commanders[0]

    diagnosis = _aggregate_match_history(deck_path.name, match_dir=match_dir)
    # Read the raw ``.dck`` text ONCE and keep it alongside the name set:
    # the heuristic's FP-015 scoring seam derives manabase + effective-land
    # counts from deck TEXT, and handing it only names collapses stacked
    # lines ("27 Mountain") to 1x — phantom color deficits, inflated mana
    # producers. Existence was validated above, so a read failure here is
    # a real I/O error worth degrading quietly on (empty set, no audit).
    # ``read_deck_text`` (R4 B-02, 2026-09-16): the web routes above this
    # call already read tolerantly (R3 W-04), but this strict re-read
    # 503'd ``/api/audit`` and put an error frame on ``/api/audit/stream``
    # for the same cp1252 deck they had just accepted.
    try:
        deck_text = dck_utils.read_deck_text(deck_path)
    except OSError:
        deck_text = ""
    main_cards = set(dck_utils.main_card_names(deck_text))

    # --- Phase 1: diagnosis. Streamed immediately so the UI can
    # render weakness pills + "scanning for X" placeholders while
    # the slow source-specific call is still in flight.
    yield AdvicePhase("diagnosis", {
        "deck_filename": deck_path.name,
        "bracket": bracket,
        "commander_names": commanders,
        "diagnosis": asdict(diagnosis),
    })

    # --- Phase 2: manabase essentials. Cheap (one Scryfall lookup
    # for commander + a catalog walk), so we run this before the
    # slow source-specific recommender even though it's prepended
    # later. Streaming it now means manabase shock/fetch suggestions
    # appear in the UI in well under a second.
    manabase_recs: list[SwapRecommendation] = []
    tribe: Optional[str] = None
    try:
        commander_card = lookup_card(primary_commander)
        if commander_card:
            ci = list(commander_card.get("color_identity") or [])
            # A partner's colours count too (2027-01-01): read off the
            # first commander alone, a two-colour pair was offered the
            # lands of one colour.
            for other in commanders[1:]:
                try:
                    other_card = lookup_card(other)
                except Exception:  # noqa: BLE001
                    other_card = None
                ci.extend((other_card or {}).get("color_identity") or [])
            ci_set = {c.upper() for c in ci if isinstance(c, str)}
            tribe = detect_tribal_type(*text_and_types(commander_card))
            manabase_recs = list(_missing_manabase_recommendations(
                main_cards, ci_set, tribe=tribe, budget=budget,
            ))
    except Exception as exc:  # noqa: BLE001
        # Commander lookup failure shouldn't break the audit — emit
        # an empty manabase event so the UI doesn't hang waiting. But
        # say so: this phase flags missing shock/fetch lands, and a
        # silent empty result reads as "manabase is fine".
        print(
            f"WARN: manabase phase skipped for {primary_commander!r} "
            f"({type(exc).__name__}: {exc}); no manabase "
            "recommendations this audit.",
            flush=True,
        )
    yield AdvicePhase("manabase", {
        "recommendations": [asdict(r) for r in manabase_recs],
        "tribe": tribe,
    })

    # --- Phase 3: source-specific recommendations. The slow phase
    # — claude can take 6-8s for the LLM round trip. We yield as
    # soon as the call returns.
    rationale_override: Optional[str] = None
    fallback_reason: Optional[str] = None
    edhrec_page: Optional[CommanderPage] = None
    average_deck: Optional[AverageDeck] = None
    tag_pages: Optional[list[CommanderPage]] = None
    trending_names: Optional[set[str]] = None
    bracket_peer_ref_count: int = 0
    recs: list[SwapRecommendation]
    effective_source = source  # mutate on fallback

    # What the deck HAS, for every "is this card missing?" question: the
    # main cards and the command zone (2027-01-01: a partner at 74% on the
    # other partner's page was reported missing and recommended).
    deck_and_commanders = set(main_cards) | set(commanders)
    edhrec_fetched = False
    edhrec_scope = "solo"
    average_deck_source = primary_commander
    average_deck_fetched = False

    def _fetch_edhrec_lazy() -> Optional[CommanderPage]:
        # ``edhrec_fetched`` rather than ``edhrec_page is None``: None is
        # also the answer "EDHREC has no page", and that answer used to
        # be asked for again at every later call.
        nonlocal edhrec_page, edhrec_fetched, edhrec_scope
        nonlocal average_deck_source
        if not edhrec_fetched:
            edhrec_fetched = True
            edhrec_page, edhrec_scope, average_deck_source = (
                _fetch_page_for_commanders(commanders))
        return edhrec_page

    def _fetch_tag_pages_lazy() -> list[CommanderPage]:
        """Pull EDHREC ``/tags/<slug>`` pages for the deck's themes.

        Priority order:
          1. Intent themes (``intent_themes`` from ``--intent-themes``):
             explicit slugs learned from the deck's intent analysis.
             Highest-confidence signal — the user asked us to bias toward
             these archetypes.
          2. Tribe (``tribe_tag_slug(tribe)``): tribal decks have the
             tightest archetype identity, so this ranks above oracle-text
             scanning.
          3. Oracle-text scan (``detect_themes``): Tokens / Spellslinger /
             Aristocrats / +1+1 counters / Landfall / Lifegain /
             Reanimator / Equipment / Artifacts / Enchantress signals.

        Returns the list of successfully-fetched tag pages (may be
        empty for non-tribal, non-themed decks). Capped at 4 pages
        total to bound the cumulative HTTP cost.

        All pages have the same shape as a commander page so the
        heuristic can iterate them uniformly.
        """
        nonlocal tag_pages
        if tag_pages is not None:
            return tag_pages
        slugs: list[str] = []
        seen_slugs: set[str] = set()
        # Intent-themes first (soft-bias from FP-012 Slice A): these are
        # the slugs the improvement loop explicitly wants to bias toward.
        # Prepending ensures they claim slots in the 4-page cap before
        # the auto-detected slugs, giving the intent the loudest voice.
        for s in (intent_themes or []):
            s = s.strip()
            if s and s not in seen_slugs:
                slugs.append(s)
                seen_slugs.add(s)
        # Tribe second (highest auto-detected signal — tribal decks have
        # the tightest archetype identity).
        if tribe:
            s = tribe_tag_slug(tribe)
            if s and s not in seen_slugs:
                slugs.append(s)
                seen_slugs.add(s)
        # Detected themes third. Scan the deck's oracle texts via
        # the cached scryfall lookups (no extra network — just
        # ``lookup_card`` per card, all already warm from the
        # role-classifier pass earlier in this audit).
        try:
            deck_oracles: list[tuple[str, str]] = []
            for name in main_cards:
                try:
                    card = lookup_card(name)
                except Exception:  # noqa: BLE001
                    continue
                if card:
                    deck_oracles.append((name, rules_text(card)))
            for s in detect_themes(deck_oracles):
                if s and s not in seen_slugs:
                    slugs.append(s)
                    seen_slugs.add(s)
        except Exception:  # noqa: BLE001
            pass
        # Cap at 4 pages — each is a ~1-2s HTTP round-trip on a
        # cold cache, and beyond ~3 the signal diminishes quickly
        # (themes overlap heavily on staples).
        slugs = slugs[:DERIVED_TAG_PAGE_CAP]
        out: list[CommanderPage] = []
        for s in slugs:
            try:
                p = fetch_tag_page(s)
            except Exception:  # noqa: BLE001
                p = None
            if p is not None:
                out.append(p)
        # Free-text slugs (``free_text_themes`` — R3 F-03, 2026-09-03)
        # are fetched IN ADDITION to the derived cap, never inside it:
        # as part of one list, three derived themes plus one primer
        # slug filled the four slots before the tribe's, and the tribe
        # page is what exempts in-tribe cards from absence-cuts. They
        # are marked ``soft_bias`` so the heuristic ranks adds from
        # them but never folds them into that known-set.
        import dataclasses as _dc
        extra = [s.strip() for s in (free_text_themes or [])
                 if s.strip() and s.strip() not in seen_slugs]
        for s in extra[:FREE_TEXT_TAG_PAGE_CAP]:
            seen_slugs.add(s)
            try:
                p = fetch_tag_page(s)
            except Exception:  # noqa: BLE001
                p = None
            if p is not None:
                out.append(_dc.replace(p, soft_bias=True))
        tag_pages = out
        return tag_pages

    def _fetch_avg_deck_lazy() -> Optional[AverageDeck]:
        """Pull EDHREC's bracket-specific "average deck" — a curated
        ~73-98 card reference deck (vs. the 200+ uncategorized
        cards on the commander page itself).

        Adds ~1-2s per audit but the signal is uniquely strong:
        the average deck is a coherent SAMPLE BUILD, not a flat
        ranking. For cuts it acts as a high-confidence "yes this
        card belongs in this archetype" signal; for adds it
        surfaces cards that the typical tuned deck runs but the
        user's deck doesn't.

        Best-effort: returns None when EDHREC doesn't publish an
        average deck for this commander/bracket combo (newly-
        released or very obscure commanders). The heuristic
        gracefully degrades to the commander-page data only.
        """
        nonlocal average_deck, average_deck_fetched
        if not average_deck_fetched:
            average_deck_fetched = True
            try:
                average_deck = fetch_average_deck(
                    average_deck_source, bracket=bracket,
                )
            except Exception:  # noqa: BLE001
                average_deck = None
        return average_deck

    def _fetch_trending_lazy() -> set[str]:
        """Pull the cards currently trending on EDHREC's time-windowed
        ``/top`` view (past month) as a lowercased name set.

        Recency signal for the heuristic: a candidate add that's spiking
        this month is a stronger pick than a stale all-time staple. Used
        only to *re-rank* commander-relevant candidates, never to introduce
        cards, so a failed/empty fetch is harmless (no boost, no noise).
        Best-effort + memoized for the call.
        """
        nonlocal trending_names
        if trending_names is None:
            try:
                from .edhrec_client import fetch_top_cards
                trending_names = {
                    c.name.lower() for c in fetch_top_cards("month")
                    if getattr(c, "name", None)
                }
            except Exception:  # noqa: BLE001
                trending_names = set()
        return trending_names

    def _heuristic_recs() -> list[SwapRecommendation]:
        return _heuristic_swap_recommendations(
            main_cards, _fetch_edhrec_lazy(), diagnosis=diagnosis,
            average_deck=_fetch_avg_deck_lazy(),
            tag_pages=_fetch_tag_pages_lazy(),
            trending=_fetch_trending_lazy(),
            deck_text=deck_text,
            commander_names=commanders,
        )

    if source == "bracket_peers":
        peer_recs, ref_count = _bracket_peers_recommendations(
            commander_name=primary_commander,
            bracket=bracket,
            deck_cards=main_cards,
            diagnosis=diagnosis,
        )
        if peer_recs:
            recs = peer_recs
        else:
            # Say which of the two happened: nothing was found, or decks
            # were found and could not carry a recommendation.
            if ref_count:
                why = (f"{ref_count} usable bracket-peer reference "
                       f"deck(s) gave no recommendations")
            else:
                why = "no bracket-peer references found"
            fallback_reason = (
                f"{why} for {primary_commander!r} at B{bracket} - "
                f"falling back to EDHREC heuristic"
            )
            print(f"  WARN: {fallback_reason}.", flush=True)
            recs = _heuristic_recs()
            effective_source = "heuristic"
    elif source == "claude":
        page = _fetch_edhrec_lazy()
        try:
            peer_summary = _collect_bracket_peer_summary_for_prompt(
                primary_commander, bracket=bracket,
                n=DEFAULT_BRACKET_PEERS_N,
            )
        except Exception:  # noqa: BLE001
            peer_summary = None
        try:
            # api_key threads the (optional) per-request BYO key straight
            # to the Anthropic client constructor — see advise()'s
            # docstring. None → the advisor reads the process env as before.
            recs, rationale_override = _claude_swap_recommendations(
                deck_path.name, bracket, main_cards, diagnosis, page,
                model=claude_model,
                bracket_peers_summary=peer_summary,
                api_key=api_key,
                # Only read by opt-in extra signals (goldfish); see
                # _advisor_claude._optional_signals.
                deck_text=deck_text,
                # The deck's own commander: the request no longer needs an
                # EDHREC page to name it (an unknown commander crashed
                # here before the model was ever called).
                commander_name=primary_commander,
            )
            if peer_summary:
                bracket_peer_ref_count = int(
                    peer_summary.get("ref_count", 0) or 0,
                )
        except NotImplementedError as exc:
            fallback_reason = f"claude advisor unavailable: {exc}"
            print(f"  WARN: {fallback_reason}; falling back to heuristic.",
                  flush=True)
            recs = _heuristic_recs()
            effective_source = "heuristic"
        except Exception as exc:  # noqa: BLE001
            # Folded to ASCII: the message can quote the model's reply.
            from ._llm_json import ascii_fold as _ascii
            fallback_reason = _ascii(
                f"claude advisor failed ({type(exc).__name__}: {exc})"
            )
            print(f"  WARN: {fallback_reason}; falling back to heuristic.",
                  flush=True)
            recs = _heuristic_recs()
            effective_source = "heuristic"
    else:
        recs = _heuristic_recs()

    # Owner rule (2026-12-29): every card in 60%+ of this commander's
    # decks that the deck lacks IS recommended, whichever source built
    # the list above.
    #
    # PLACEMENT (2027-01-01). For the heuristic and bracket-peers sources
    # the backstop adds go first, as the heuristic's own popular adds do.
    # For the LLM source they go AFTER the model's adds: its reply pairs
    # add *i* with cut *i*, the apply step pairs by position, and adds
    # placed in front took the model's cuts for themselves (its own adds
    # were then dropped for balance). They are recommended either way.
    try:
        from .popular_missing import popular_add_recommendations
        backstop = popular_add_recommendations(
            deck_and_commanders, _fetch_edhrec_lazy(),
            existing_adds=[r.card for r in recs if r.action == "add"],
        )
        if effective_source == "claude":
            recs = list(recs) + backstop
        else:
            recs = backstop + list(recs)
    except Exception as exc:  # noqa: BLE001 - never fail the audit on this
        print(f"WARN: popular-card adds skipped "
              f"({type(exc).__name__}: {exc}).", flush=True)

    yield AdvicePhase("primary", {
        "recommendations": [asdict(r) for r in recs],
        "requested_source": source,
        "effective_source": effective_source,
        "fallback_reason": fallback_reason,
        "rationale_override": rationale_override,
        "bracket_peer_ref_count": bracket_peer_ref_count,
    })

    # --- Phase 4: finalize. Prepend manabase, apply saturation
    # filter, validate names. The UI can show "finalizing..." here
    # since this is the post-processing step.
    deck_id: Optional[str] = None
    try:
        text = dck_utils.read_deck_text(deck_path)  # tolerant (R4 B-02)
        m = re.search(r"^Moxfield=(.+)$", text, re.MULTILINE)
        if m:
            deck_id = m.group(1).strip()
    except OSError:
        pass

    # --- Lift Web (ManaFoundry parity): a few co-occurrence picks from
    # the harvested corpus, appended AFTER manabase + primary so dedup
    # always lets the established sources win a collision — lift only
    # ever contributes cards nobody else surfaced, clearly labeled
    # source='lift'. Fail-quiet like every supplemental signal: a
    # missing/too-small corpus or an I/O blip yields zero lift recs,
    # never a broken audit. Appending BEFORE the dedup/ownership/
    # saturation/CI stages below means lift adds flow through the
    # exact same post-processing as every other source (verified
    # ordering: ownership annotates/drops them, saturation checks
    # their role tag, enforce_color_identity strips off-color picks).
    lift_recs: list[SwapRecommendation] = []
    try:
        from .lift_analysis import lift_recommendations
        lift_recs = lift_recommendations(
            deck_path, deck_dir=deck_dir, bracket=bracket,
        )
    except Exception as exc:  # noqa: BLE001 — supplemental evidence only
        print(
            f"WARN: lift analysis skipped "
            f"({type(exc).__name__}: {exc}); no lift picks this audit.",
            flush=True,
        )

    # Prepend manabase so curated essentials surface at the top,
    # then deduplicate so the same card never appears in both the
    # manabase + primary slices (lift picks trail last — see above).
    #
    # Real failure mode caught in the 2026-05-13 live-browser audit:
    # manabase prepends shock lands (Steam Vents, Blood Crypt, etc.)
    # for a 5-color deck missing them, AND bracket_peers ALSO
    # recommends those shock lands because they appear in 4/5 peer
    # references and aren't in the user's deck. Without dedup, the
    # combined ``recs`` list contains "Steam Vents" twice; the audit
    # response renders it twice; the proposed .dck has ``1 Steam
    # Vents`` listed twice (illegal in singleton Commander) and Forge
    # rejects the deck.
    #
    # Manabase wins on collision because (a) it's prepended (first
    # to appear), and (b) its source tag (``manabase_essentials``)
    # is more specific than a generic peer reference for the UI's
    # source-badge rendering.
    #
    # The LLM source's own recommendations go FIRST for that source: a
    # collision then keeps the model's copy (with its pairing), and the
    # manabase lands no longer stand in front of the model's adds and
    # take its cuts (see ``_keep_pairs_aligned``). Keys are
    # ``collection.match_key``, so ``A // B`` and ``A`` are one card.
    if effective_source == "claude":
        combined = list(recs) + list(manabase_recs) + list(lift_recs)
    else:
        combined = list(manabase_recs) + list(recs) + list(lift_recs)
    recs = _dedupe_adds(combined)

    # 60% RULE, STEP 1: flag every popular add BEFORE any filter runs
    # (see ``_flag_popular_adds``). From here on the only filters allowed
    # to drop a flagged add are owned-only mode and colour identity.
    try:
        from .popular_missing import popular_keys as _popular_keys
        _flag_popular_adds(
            recs, _popular_keys(deck_and_commanders, _fetch_edhrec_lazy()))
    except Exception as exc:  # noqa: BLE001 - never fail the audit on this
        print(f"WARN: popular-card flagging skipped "
              f"({type(exc).__name__}: {exc}).", flush=True)
    # ADD ORDER (owner decision 2027-01-01): the model's own paired adds
    # (LLM source only), then popular adds, then the manabase lands and
    # the rest. And a popular LAND is recommended but held back from the
    # apply step, which would trade it for a spell (note X-15).
    recs = _popular_adds_first(recs)
    _hold_popular_lands(recs, is_land)

    # Owner's standing rules, enforced in code on every source (the LLM's
    # reply included): Sol Ring / lands / universal staples / Protect=
    # cards are never cut, a cut must be in the deck, an add must not be
    # (nor be a commander), and no card is both added and cut.
    recs, skipped_for_rules = _filter_for_deck_rules(
        recs, main_cards, commanders, deck_text)

    # Ownership filter (ManaFoundry parity). Runs FIRST among the
    # post-processing filters, on the deduped combined list, so that
    # (a) exclude-mode drops happen before the saturation / CI /
    # Scryfall passes waste lookups on cards that won't survive, and
    # (b) flag-mode annotations land on every add — including the
    # manabase prepends — before later filters thin the list (those
    # filters only drop recs, never rebuild evidence, so annotations
    # survive them). ``load_collection`` returning None (no collection
    # file registered) keeps this whole block inert — output stays
    # byte-identical to the pre-feature pipeline, which is the hard
    # backward-compatibility constraint (pinned by test).
    from .collection import load_collection
    skipped_for_ownership: list[dict] = []
    collection_keys = load_collection(collection_path)
    if collection_keys is not None:
        recs, skipped_for_ownership = _filter_for_ownership(
            recs, collection_keys,
            mode="exclude" if owned_only else "flag",
        )

    role_counts = count_deck_roles(main_cards)
    recs, skipped_for_saturation = _filter_for_saturation(recs, role_counts)
    # Politics guard (decision C2, 2026-08-17). Runs here, at the
    # orchestrator, so it covers EVERY source's cut recommendations —
    # the heuristic loop and card_score have their own in-path shields,
    # but Claude's and bracket-peers' cuts only pass through here.
    recs, skipped_for_politics = _filter_for_politics(recs, deck_text)

    def _safe_ci_lookup(card_name: str) -> bool:
        """Return True iff Scryfall resolves ``card_name`` to a real
        card (dict has a ``color_identity`` key, signaling it came
        from real Scryfall data rather than a test stub that omitted
        the field). Network errors are caught — better to skip the
        CI filter than crash the audit on a Scryfall blip."""
        try:
            from .scryfall_client import lookup_card as _lookup
            card = _lookup(card_name)
        except Exception:  # noqa: BLE001
            return False
        return isinstance(card, dict) and "color_identity" in card

    # Color-identity post-filter: strip add recs whose color identity
    # isn't a subset of the commander's. Mirrors the auto-curator's
    # enforce_color_identity defensive filter — EDHREC heuristic,
    # bracket-peers, and Claude advisor can all surface off-color
    # picks (e.g. multi-color tribal Goblin support on a mono-red
    # Krenko deck) that would produce an illegal proposed deck.
    # Cut recs are pass-through (always cards the user already runs).
    #
    # Disambiguate "deck is colorless" from "couldn't resolve
    # commander": ``color_identity_for_commander`` returns "" for
    # both cases. We need to distinguish so a test-fixture commander
    # like "Test Commander" (not in Scryfall) doesn't reject every
    # add against a phantom colorless CI. Same disambiguation
    # pattern as ``proposer.auto_propose`` (commit 962776a). Caught
    # on the 2026-05-19 master CI run where my autouse fixture
    # exposed this latent bug — without the autouse, the production
    # heuristic was hitting real EDHREC and accidentally masking
    # the issue because real cards have populated color_identity
    # fields. The test fixtures explicitly don't.
    try:
        from .scryfall_client import color_identity_for_commander
        from ._proposer_filters import enforce_color_identity
        # ``_parse_commander_names_from_dck`` is imported at module
        # top (line 67); reuse it rather than shadowing.
        commander_names = _parse_commander_names_from_dck(deck_path)
        # ALL commanders must resolve (2027-01-01, was ``any``): with one
        # partner unresolved the identity is only the other partner's
        # colours, and the filter stripped every add in the missing one.
        commander_resolved = bool(commander_names) and all(
            _safe_ci_lookup(name) for name in commander_names
        )
        deck_ci = (
            color_identity_for_commander(deck_path)
            if commander_resolved else None
        )
    except Exception:  # noqa: BLE001 -- defensive; better to skip filter
        deck_ci = None  # than crash the audit on a Scryfall blip.
    skipped_for_colour: list[str] = []
    if deck_ci is not None:
        add_names = [r.card for r in recs if r.action == "add"]
        kept_adds, _dropped_ci = enforce_color_identity(add_names, deck_ci)
        kept_set = {n.lower() for n in kept_adds}
        # Kept for the popular-cards list: an off-colour popular card is
        # listed with this as its reason.
        skipped_for_colour = [n for n in add_names if n.lower() not in kept_set]
        recs = [
            r for r in recs
            if r.action != "add" or r.card.lower() in kept_set
        ]

    # Every filter has run. Put the LLM's surviving pairs back in line
    # (no-op for the other sources).
    recs = _keep_pairs_aligned(recs)

    _validate_card_names(recs)

    # Structured per-recommendation logging (opt-in via the
    # ``COMMANDER_BUILDER_LOG_DECISIONS`` env var). One line per
    # rec lands in ``_audit_decisions.log`` next to the existing
    # ``_js_errors.log`` and ``_forge_py_correlation.csv``. Pattern
    # drift (e.g. another Cyclonic-Rift-shaped misclassification)
    # then surfaces via grep instead of via Chrome screenshot.
    from ._advisor_logging import log_decisions as _log_decisions
    _log_decisions(
        deck_path=deck_path,
        commander_names=commanders,
        effective_source=effective_source,
        recommendations=recs,
        fallback_reason=fallback_reason,
    )

    # Build the lowercase-name → EDHREC-section-header map so the
    # audit route can categorize the average-deck preview without
    # holding onto the heavy ``CommanderPage`` object. Cards present
    # in multiple sections take the first header seen — EDHREC's
    # category_lists rarely overlap, so the collision rate is
    # negligible. Empty dict on the no-page path (fallback returns
    # a valid AdviceReport with zero recommendations).
    edhrec_categories: dict[str, str] = {}
    if edhrec_page is not None:
        for category, entries in (edhrec_page.category_lists or {}).items():
            for entry in entries:
                key = entry.name.lower()
                edhrec_categories.setdefault(key, category)

    # Back-fill from Scryfall type_line for average-deck cards that
    # weren't covered by EDHREC's category_lists. Without this, ~21%
    # of preview cards landed under the UI's catch-all "Other" bucket.
    # Lookups go through the shared Scryfall disk cache — warm cache
    # is ~0ms; cold cache is one HTTP call per unmapped card.
    _enrich_edhrec_categories_from_scryfall(
        edhrec_categories, average_deck,
    )

    # Popular cards the deck lacks (owner rule, 2026-12-29). Read from
    # the commander page whatever source produced the recommendations, so
    # a Claude or bracket-peers audit reports them too.
    from .popular_missing import explain_passed_over, find_popular_missing
    try:
        popular_missing = explain_passed_over(
            find_popular_missing(
                deck_and_commanders, _fetch_edhrec_lazy(),
                recommended_adds=[r.card for r in recs if r.action == "add"],
            ),
            skipped_for_saturation=skipped_for_saturation,
            skipped_for_ownership=skipped_for_ownership,
            skipped_for_colour=skipped_for_colour,
            skipped_for_rules=skipped_for_rules,
        )
    except Exception as exc:  # noqa: BLE001 - disclosure, not a gate
        print(f"WARN: popular-cards check skipped "
              f"({type(exc).__name__}: {exc}).", flush=True)
        popular_missing = []

    report = AdviceReport(
        popular_missing=popular_missing,
        deck_filename=deck_path.name,
        deck_id=deck_id,
        bracket=bracket,
        commander_names=commanders,
        diagnosis=diagnosis,
        recommendations=recs,
        source=effective_source,
        timestamp=datetime.now(timezone.utc).isoformat(),
        fallback_reason=fallback_reason,
        skipped_for_saturation=skipped_for_saturation,
        skipped_for_politics=skipped_for_politics,
        skipped_for_ownership=skipped_for_ownership,
        skipped_for_rules=skipped_for_rules,
        edhrec_page_scope=edhrec_scope if edhrec_fetched else None,
        bracket_peer_ref_count=bracket_peer_ref_count,
        average_deck=average_deck,
        edhrec_categories=edhrec_categories,
    )
    if rationale_override:
        report.diagnosis.pattern_summary = rationale_override

    yield AdvicePhase("complete", {"report": report})


# --- CLI -------------------------------------------------------------------

def _format_report_text(
    report: AdviceReport,
    bracket_estimate: Optional[dict] = None,
    health_grade: Optional[dict] = None,
) -> str:
    lines = []
    lines.append("=" * 60)
    lines.append(f" Improvement advice - {report.deck_filename}")
    lines.append("=" * 60)
    lines.append(f"Bracket: B{report.bracket}")
    # Explainable bracket estimate (ManaFoundry parity) — rendered
    # right under the declared bracket so estimated-vs-declared reads
    # as one unit. ``bracket_estimate`` is the
    # bracket_estimator.estimate_bracket dict; None keeps the legacy
    # output byte-identical (callers that don't compute it lose
    # nothing). Mismatch levels per the estimator's documented rule:
    # diff >= 2 hard "MISMATCH", diff == 1 soft "check", and
    # "low_signal" when the estimate is low-confidence (signal
    # starvation) — rendered as unavailable/low-signal, never as a
    # verdict against the declared bracket.
    if bracket_estimate and bracket_estimate.get("estimate") is not None:
        est = bracket_estimate["estimate"]
        level = bracket_estimate.get("mismatch_level")
        if level == "low_signal":
            lines.append(
                f"Estimated bracket: unavailable/low-signal: B{est}? "
                f"(insufficient signal to compare vs declared)"
            )
        else:
            if level == "mismatch":
                verdict = "MISMATCH vs declared"
            elif level == "check":
                verdict = "check vs declared"
            else:
                verdict = "matches declared"
            lines.append(
                f"Estimated bracket: B{est} "
                f"({bracket_estimate.get('confidence', '?')} confidence) - "
                f"{verdict}"
            )
        for reason in bracket_estimate.get("reasons", []):
            lines.append(f"    {reason}")
    # Health grade (ManaFoundry parity) — one letter aggregating the
    # deck-health signals, rendered right beside the Estimated-bracket
    # block so the report header carries both at-a-glance verdicts.
    # ``health_grade`` is the deck_health.compute_health_grade dict;
    # None keeps the legacy output byte-identical. 'N/A' (the
    # all-signals-unavailable / Scryfall-outage contract) prints
    # explicitly rather than masquerading as a real grade.
    if health_grade and health_grade.get("grade"):
        if health_grade["grade"] == "N/A":
            lines.append("Health grade: N/A (signals unavailable)")
        else:
            lines.append(
                f"Health grade: {health_grade['grade']} "
                f"({health_grade.get('score')}/100)"
            )
            for reason in health_grade.get("reasons", []):
                lines.append(f"    {reason}")
    lines.append(f"Commander(s): {', '.join(report.commander_names)}")
    lines.append(f"Source: {report.source}")
    lines.append("")
    lines.append("Diagnosis:")
    lines.append(f"  {report.diagnosis.pattern_summary or '(no signal)'}")
    if report.diagnosis.weakness_signals:
        lines.append("  Signals:")
        for s in report.diagnosis.weakness_signals:
            lines.append(f"    - {s}")
    if report.diagnosis.priority_roles:
        lines.append(f"  Priority roles (re-ranked adds): "
                     f"{' > '.join(report.diagnosis.priority_roles)}")
    lines.append("")
    adds = [r for r in report.recommendations if r.action == "add"]
    cuts = [r for r in report.recommendations if r.action == "cut"]
    lines.append(f"Recommended adds ({len(adds)}):")
    # Group adds by role for readability — diagnosis-prioritized roles
    # appear first, then everything else in default order.
    from collections import defaultdict
    by_role: dict[str, list[SwapRecommendation]] = defaultdict(list)
    for r in adds:
        role = r.evidence.get("role", "unknown") if r.evidence else "unknown"
        by_role[role].append(r)
    role_order = (
        list(report.diagnosis.priority_roles)
        + [r for r in by_role if r not in report.diagnosis.priority_roles]
    )
    for role in role_order:
        if not by_role.get(role):
            continue
        marker = "*" if role in report.diagnosis.priority_roles else " "
        lines.append(f"  {marker} [{role}]")
        for r in by_role[role]:
            # Ownership marker (flag mode): only unowned adds get the
            # tag — owned/unannotated lines stay byte-identical to the
            # pre-collection output so no-collection users see zero
            # diff in the report.
            owned_tag = (
                "  [not owned]"
                if (r.evidence or {}).get("owned") is False else ""
            )
            lines.append(f"      + {r.card}  ({r.reason}){owned_tag}")
    # Exclude-mode disclosure: say how many adds were hidden for
    # ownership so a short list reads as filtered, not as "the
    # advisor found nothing". Mirrors the UI's skipped_for_saturation
    # disclosure contract.
    # getattr: stub reports in tests (SimpleNamespace) may predate the
    # field — same defensive pattern the web payload builder uses.
    skipped_own = getattr(report, "skipped_for_ownership", []) or []
    if skipped_own:
        dropped = ", ".join(e.get("card", "?") for e in skipped_own)
        lines.append(
            f"  (skipped {len(skipped_own)} unowned adds - "
            f"owned-only mode: {dropped})"
        )
    from .popular_missing import format_popular_missing
    popular_lines = format_popular_missing(
        getattr(report, "popular_missing", []) or [])
    if popular_lines:
        lines.append("")
        lines.extend(popular_lines)
    lines.append("")
    lines.append(f"Recommended cuts ({len(cuts)}):")
    for r in cuts:
        lines.append(f"  - {r.card}  ({r.reason})")
    # Recommendations the owner's standing rules refused (any source).
    # Printed so a shorter list reads as checked, not as missing advice.
    skipped_rules = getattr(report, "skipped_for_rules", []) or []
    if skipped_rules:
        lines.append("")
        lines.append(
            f"Refused by the deck rules ({len(skipped_rules)}):")
        for entry in skipped_rules:
            lines.append(
                f"  x {entry.get('action', '?')} {entry.get('card', '?')}"
                f"  ({entry.get('reason', '')})"
            )
    # One place guarantees the whole report is plain ASCII, whatever a
    # model or a card name put into it (owner rule).
    from ._llm_json import ascii_fold
    return ascii_fold("\n".join(lines))


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(
        prog="commander-advise",
        description="Suggest swaps for a deck without using a browser-Claude session.",
    )
    p.add_argument("--user", required=True, help="Filename of the user deck (under commander/).")
    p.add_argument("--bracket", type=int, required=True)
    p.add_argument(
        "--source",
        choices=("heuristic", "bracket_peers", "claude"),
        default=None,
        help=(
            "Recommendation backend. 'heuristic' (default): EDHREC "
            "aggregate. 'bracket_peers': top-5 Moxfield decks at this "
            "bracket. 'claude': LLM-aided synthesis (needs "
            "ANTHROPIC_API_KEY)."
        ),
    )
    p.add_argument(
        "--use-claude", action="store_true",
        help="Legacy alias for --source claude.",
    )
    p.add_argument(
        "--mode",
        choices=["polish", "overhaul", "free", "rebuild", "auto"],
        default=None,
        help=(
            "Adaptive change budget: cap the printed recommendations "
            "to a tier's add/cut budget (polish=5+5, overhaul=15+15, "
            "rebuild=30+30, free=unbounded). 'auto' resolves the tier "
            "from the deck's 0-100 health score at run time (>=75 "
            "keep, 55-74 polish, 35-54 overhaul, <35 rebuild; score "
            "unavailable falls back to polish with a note). Default: "
            "no capping - output identical to previous releases. The "
            "score only sizes the budget; whether a change stays is "
            "still the Forge A/B verdict's call."
        ),
    )
    p.add_argument(
        "--claude-model", default=None,
        help=(
            "When --source claude, pick the Anthropic tier. Default "
            "is Sonnet 4.5; use 'claude-haiku-4-5' for ~3-5x cheaper "
            "routine audits."
        ),
    )
    p.add_argument(
        "--budget", action="store_true",
        help=(
            "Skip $200+ ABU duals + $25-60 fetch lands from manabase "
            "recommendations. Shocks, bond lands, and utility fixers "
            "still surface. For users explicitly opting out of the "
            "most expensive cards."
        ),
    )
    p.add_argument(
        "--collection", default=None, metavar="PATH",
        help=(
            "Path to your card-collection file (one card name per "
            "line; '<qty> Name' also accepted). Default: the "
            "registered collection at ~/.commander-builder/"
            "collection.txt (or $COMMANDER_BUILDER_COLLECTION). With "
            "a collection present, unowned adds are annotated "
            "'[not owned]'; combine with --owned-only to drop them."
        ),
    )
    p.add_argument(
        "--owned-only", action="store_true",
        help=(
            "Drop recommendations for cards not in your collection "
            "(basic lands always count as owned). Requires a "
            "registered collection file - inert with a warning "
            "otherwise. Without this flag, unowned adds are kept but "
            "tagged '[not owned]'."
        ),
    )
    p.add_argument(
        "--show-lift", action="store_true",
        help=(
            "Append a Lift Web section: the deck's strongest in-deck "
            "card pairs and the top 'pairs well with your deck' "
            "candidate adds, both ranked by co-occurrence lift over "
            "the locally harvested (non-[USER]/[CONTROL]) deck corpus. "
            "Purely informational - does not change the manifest."
        ),
    )
    p.add_argument("--output", help="Write JSON manifest here (audit_manifest schema).")
    args = p.parse_args(argv)

    # If both --source and --use-claude are passed, --source wins
    # (it can name backends --use-claude can't). Otherwise the legacy
    # flag falls through to source=claude.
    effective_source = args.source
    if effective_source is None and args.use_claude:
        effective_source = "claude"

    advise_kwargs = {"source": effective_source}
    if args.claude_model:
        advise_kwargs["claude_model"] = args.claude_model
    if args.budget:
        advise_kwargs["budget"] = True
    # Ownership threading. --collection overrides the default path;
    # --owned-only flips the filter from flag ('[not owned]' tags) to
    # exclude (drop unowned adds). Warn — don't fail — when owned-only
    # is requested with no collection registered: the advice is still
    # useful, it just can't be ownership-filtered, and an unattended
    # batch shouldn't die over a missing optional file.
    from .collection import load_collection
    _coll_path = Path(args.collection) if args.collection else None
    if args.collection:
        advise_kwargs["collection_path"] = _coll_path
    if args.owned_only:
        if load_collection(_coll_path) is None:
            print(
                "WARN: --owned-only requested but no collection file "
                "found - showing unfiltered recommendations. Register "
                "one via the web Settings panel or pass --collection.",
                file=sys.stderr,
            )
        else:
            advise_kwargs["owned_only"] = True
    # The deck file, resolved ONCE (2027-01-01). ``--user`` is documented
    # as a bare filename under commander/; three later reads used it
    # unresolved, raised FileNotFoundError into their fail-quiet excepts,
    # and the report lost its "Estimated bracket" and "Health grade"
    # lines while ``--mode auto`` always fell back to polish.
    deck_file = Path(args.user)
    if not deck_file.is_absolute():
        deck_file = DECK_DIR / deck_file
    report = advise(deck_file, args.bracket, deck_dir=DECK_DIR,
                    match_dir=MATCH_DIR, **advise_kwargs)
    # Whole-deck verdict + change budget (FP-015 bubble slice). Only
    # runs when the card-score flag is on; fail-quiet — any error
    # (network, cache, parsing) leaves the report exactly as advise()
    # produced it, so the default path stays byte-identical.
    from .card_score import is_enabled as _card_score_on
    if _card_score_on():
        try:
            from . import bubble_analysis as _bubble
            _verdict_deck = deck_file
            _corpus = None
            if report.commander_names:
                _corpus = _bubble.build_reference_corpus(
                    " // ".join(report.commander_names),
                    bracket=args.bracket,
                )
            report = _bubble.apply_verdict_to_report(
                report,
                deck_text=dck_utils.read_deck_text(_verdict_deck),
                corpus=_corpus,
                bracket=args.bracket,
            )
        except Exception:  # noqa: BLE001 — advice must print regardless
            pass
    # Bracket estimate for the report header. Fail-quiet: the deck
    # read is the only thing that can raise (estimate_bracket and
    # derive_signals never do by contract), and a missing estimate must
    # not sink the advice output the user actually asked for.
    #
    # derive_signals supplies avg CMC + archetype — the context the
    # dashboard already had and this CLI did not, which left the curve
    # and archetype weights permanently silent here. We pass the deck
    # PATH as well as the text so the archetype classifier gets its
    # filename hint (a user-named "Storm Combo" deck is high signal).
    bracket_estimate = None
    try:
        from .bracket_estimator import derive_signals, estimate_bracket
        _deck_text = dck_utils.read_deck_text(deck_file)
        _avg_cmc, _archetype = derive_signals(
            _deck_text, deck_path=deck_file,
        )
        bracket_estimate = estimate_bracket(
            _deck_text,
            declared=args.bracket,
            avg_cmc=_avg_cmc,
            archetype=_archetype,
        )
    except Exception:  # noqa: BLE001 — advice must print regardless
        bracket_estimate = None
    # Health grade for the report header, mirroring the bracket-estimate
    # wiring above: fail-quiet, computed from the same deck text. A
    # Scryfall outage inside the grade yields 'N/A' by contract; any
    # unexpected exception just drops the line.
    health_grade = None
    try:
        from .deck_health import compute_health_grade
        health_grade = compute_health_grade(
            dck_utils.read_deck_text(deck_file),
        )
    except Exception:  # noqa: BLE001 — advice must print regardless
        health_grade = None
    # Adaptive change budget (--mode). Opt-in: absent flag = no capping,
    # no extra output — byte-identical to previous releases. 'auto'
    # resolves the tier from the health grade computed above (same
    # 0-100 score the report header prints), with the documented polish
    # fallback when the score is unavailable. The recommendations list
    # is trimmed IN the report so the printed text and any --output
    # manifest agree on what was advised.
    if args.mode:
        from .change_budget import (
            TIER_CAPS,
            format_auto_mode_line,
            resolve_tier,
            trim_recommendations,
        )
        if args.mode == "auto":
            _hg_score = (
                health_grade.get("score")
                if isinstance(health_grade, dict) else None
            )
            _tier = resolve_tier(_hg_score)
            _max_adds, _max_cuts = _tier.max_adds, _tier.max_cuts
            print(format_auto_mode_line(_tier))
        else:
            _max_adds, _max_cuts = TIER_CAPS[args.mode]
            print(
                f"mode: {args.mode} -> up to {_max_adds} adds "
                f"and {_max_cuts} cuts",
            )
        report.recommendations = trim_recommendations(
            report.recommendations, _max_adds, _max_cuts,
        )
    # Every trim above is done: read the popular-cards list against the
    # FINAL recommendations, so the text and the manifest can never call
    # a trimmed card recommended.
    report.popular_missing = report.popular_missing_now()
    text = _format_report_text(
        report,
        bracket_estimate=bracket_estimate,
        health_grade=health_grade,
    )
    try:
        print(text)
    except UnicodeEncodeError:
        sys.stdout.buffer.write((text + "\n").encode("utf-8", errors="replace"))

    # Whole-deck verdict section — present only when the FP-015 verdict
    # pass ran above (card-score flag on and nothing raised).
    #
    # Two deliberate presentation quirks (documented at
    # ``bubble_analysis.score_deck`` / ``apply_verdict_to_report``):
    # the budget counts SWAPS and trims adds and cuts to the max EACH,
    # so "propose 0-2 changes" can precede 2 adds + 2 cuts; and an
    # "overhaul" verdict prints "propose 0-0 changes" above a full,
    # untrimmed recommendation list — the recs ARE the structure fixes.
    if report.deck_score:
        _ds = report.deck_score
        _vlines = [
            "",
            f"Deck verdict: {_ds['total']}/100 -> {_ds['verdict']} "
            f"(propose {_ds['change_budget'][0]}-"
            f"{_ds['change_budget'][1]} changes)",
        ]
        for _b in report.bubble_cards[:5]:
            _repl = _b.get("replacement")
            _suffix = f" -> {_repl['card']}" if _repl else ""
            _vlines.append(f"  bubble: {_b['card']}{_suffix}")
        from ._llm_json import ascii_fold as _ascii_fold
        _vtext = _ascii_fold("\n".join(_vlines))
        try:
            print(_vtext)
        except UnicodeEncodeError:
            sys.stdout.buffer.write(
                (_vtext + "\n").encode("utf-8", errors="replace"))

    # Lift Web section (opt-in). Resolves the deck against DECK_DIR at
    # call time (same relative-filename contract as advise()) and uses
    # the same dir as the corpus root. User asked for it explicitly, so
    # a failure prints a visible one-liner instead of vanishing — but
    # it still never sinks the advice output above.
    if args.show_lift:
        try:
            from .lift_analysis import format_lift_report
            _lift_deck = deck_file
            lift_text = format_lift_report(
                _lift_deck, DECK_DIR, bracket=args.bracket,
            )
        except Exception as exc:  # noqa: BLE001 — informational section
            lift_text = (
                f"Lift analysis unavailable ({type(exc).__name__}: {exc})"
            )
        try:
            print(lift_text)
        except UnicodeEncodeError:
            sys.stdout.buffer.write(
                (lift_text + "\n").encode("utf-8", errors="replace"),
            )

    if args.output:
        Path(args.output).write_text(
            json.dumps(report.to_manifest(), indent=2),
            encoding="utf-8",
        )
        print(f"\nWrote manifest to {args.output}")
        print("Feed it into commander-iterate via --manifest after snapshotting v2.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
