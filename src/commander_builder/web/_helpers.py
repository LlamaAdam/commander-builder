"""Pure helper functions shared across the web layer's route handlers.

Extracted from ``web/app.py`` as part of the blueprint refactor
(tier-3 issue #3.1). Every function here is independent of Flask
state — no ``current_app``, no ``request``, no closure over
``create_app``'s arguments — so the route blueprints can import
them freely.

2026-06-12 split: this module outgrew its format-helpers charter, so
cohesive groups were extracted verbatim into sibling modules (and are
re-exported below for backward compatibility):

- ``deck_pricing``     Scryfall USD pricing over .dck blobs
- ``deck_text_ops``    .dck text transformations (paste normalize,
                       constructed conversion, padding, swap splicing)
- ``deck_insights``    analysis / projection helpers (suggested adds,
                       average-deck preview, salt warning, cross-deck
                       library search)

Functions still defined here:

- ``_resolve_deck_path``        deck id / explicit path → real file
- ``_bracket_from_filename``    parse [B<n>] suffix from a deck name
- ``_match_pct_from_evidence``  evidence dict → 0..100 or None
- ``suggested_verdict``         A/B split → significance-tested verdict
                                suggestion (+ the p-value behind it)
- ``_iteration_to_dict``        Iteration row → JSON-friendly dict
- ``read_protected_cards``      [metadata] Protect= entries → list
- ``atomic_write_text``         crash-safe .dck overwrite (temp+rename)

The one non-pure function here is ``atomic_write_text`` (it writes a
file); it is still Flask-independent, which is the property this module
actually guarantees.

External callers should NOT import from this module — it's an
internal layout detail. The web layer's public surface stays
``commander_builder.web.app:create_app``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Backward-compatibility re-exports (2026-06-12 split).
#
# These names used to be defined in this module and are imported from
# here by the route blueprints, web/app.py, scripts/, and tests. They
# now live in the sibling modules below — keep importing them from
# their new homes; this shim exists so existing importers keep working
# unchanged.
# ---------------------------------------------------------------------------
from .deck_pricing import (  # noqa: F401
    _total_price_for_deck_text,
    audit_pricing_fields,
)
from .deck_text_ops import (  # noqa: F401
    _BASIC_LAND_KEYS,
    _BASIC_LANDS,
    _apply_swaps_to_dck,
    _count_main_cards,
    _dck_name_key,
    _format_added_line,
    _is_basic_land_name,
    _normalize_pasted_deck,
    _pad_main_to_99,
    _pad_main_to_target,
    _to_constructed_format,
)
from .deck_insights import (  # noqa: F401
    _SALT_WARN_BRACKET_MAX,
    _SALT_WARN_THRESHOLD,
    _build_suggested_adds,
    _user_deck_card_names,
    decks_containing_card,
    project_average_deck_preview,
    project_salt_warning,
)


def _resolve_deck_path(
    deck_dir: Path, deck_id: Optional[str], explicit_path: Optional[str],
) -> Optional[Path]:
    """Resolve a deck identifier or explicit path to a real file.

    Both forms are validated against ``deck_dir`` — explicit paths must
    be inside ``deck_dir`` after resolution AND carry a ``.dck`` suffix,
    otherwise None is returned. The ``.dck`` lock matters because this
    resolver also backs the DELETE/PUT deck routes: without it a crafted
    ``?path=`` could target a non-deck file inside the dir (pool JSON,
    soak summary, a staged file) and the write/delete would clobber it.

    Moved here from ``web/app.py`` in the 2026-05-14 Tier-1 #0a
    cleanup so the 5 blueprint factories can import it directly
    instead of receiving it as a constructor parameter.
    """
    # A NUL byte in either form raised ValueError out of ``resolve()`` /
    # ``exists()`` and rendered as an HTML 500 (R3 W-05, 2026-09-03); it
    # can never name a deck, so it is simply "not found".
    try:
        if deck_id:
            candidate = (deck_dir / f"{deck_id}.dck").resolve()
            try:
                candidate.relative_to(deck_dir.resolve())
            except ValueError:
                return None
            return candidate if candidate.exists() else None
        if explicit_path:
            candidate = Path(explicit_path).resolve()
            # Only ever resolve to actual deck files — never arbitrary
            # files that merely happen to live inside deck_dir.
            if candidate.suffix.lower() != ".dck":
                return None
            try:
                candidate.relative_to(deck_dir.resolve())
            except ValueError:
                return None
            return candidate if candidate.exists() else None
    except (ValueError, OSError):
        return None
    return None


def _bracket_from_filename(deck_id: str | None) -> int | None:
    """Parse the ``[B<n>]`` suffix the user encodes in deck filenames.

    Returns the bracket integer (1..5) or None if the suffix is missing
    or unparseable. The filename is the user's declared/intended
    bracket; it should override the heuristic guess unless the request
    explicitly passes a different bracket.
    """
    if not deck_id:
        return None
    import re as _re
    m = _re.search(r"\[B(\d)\](?:\.dck)?\s*$", deck_id)
    if not m:
        return None
    try:
        n = int(m.group(1))
    except ValueError:
        return None
    return n if 1 <= n <= 5 else None


def _match_pct_from_evidence(evidence: dict | None) -> int | None:
    """Mirror deck_dashboard.match_score combination so audit output
    uses the same 0..100 scale the suggestion panel renders.

    Bracket-peers recs (source="bracket_peers") only set
    ``in_n_references`` / ``total_references`` rather than the EDHREC
    inclusion%/synergy% pair. When those are present we compute
    ``100 * in_n_references / total_references`` — a card in 5/5
    references shows 100, 3/5 shows 60. This keeps the UI's match-pct
    pill meaningful across all sources without bracket_peers needing
    to fabricate EDHREC-shaped fields.

    Returns ``None`` (JSON ``null``) when evidence carries no usable
    scoring signal — manabase essentials, vanilla Claude recs with
    no peer-ref data, etc. The UI branches on null and shows a
    source-specific badge (Manabase / Claude analyst) instead of a
    misleading "0%" pill. Before 2026-05-13 we returned 0 here and
    the UI rendered it as "0%", which looked identical to "this
    card is a bad match" rather than "this card has no inclusion%
    to score against."
    """
    if not evidence:
        return None
    # Prefer reference-frequency math when bracket_peers fields are set.
    total = evidence.get("total_references")
    in_n = evidence.get("in_n_references")
    if isinstance(total, int) and total > 0 and isinstance(in_n, int):
        return max(0, min(100, round(100 * in_n / total)))
    inclusion = evidence.get("inclusion_pct")
    synergy = evidence.get("synergy_pct")
    # If neither inclusion nor synergy was provided, the rec carries
    # no scoring signal — return None so the UI renders a
    # source-tag badge instead of a confusing "0%" pill.
    if inclusion is None and synergy is None:
        return None
    inclusion = float(inclusion or 0)
    synergy = min(float(synergy or 0), 20.0)
    raw = inclusion + synergy
    # At least one field was explicitly provided (the both-None case
    # returned above), so this IS a real scoring signal — even when
    # negative EDHREC synergy drags the sum <= 0, or both fields are an
    # explicit 0. Clamp to a floor of 1 rather than returning None:
    # None must stay reserved for "no data at all" (the UI renders a
    # source-tag badge for null), while a genuinely weak match should
    # show as a real low pct, not masquerade as missing data.
    return max(1, min(100, round(raw)))


def suggested_verdict(old_wins, new_wins, *, added_card_use=None) -> dict:
    """``_suggested_verdict_from_split`` plus the never-cast rule
    (2026-12-26, ``sim_card_use``): when a card the swap added was never
    played in the sims, a 'reverted' or 'neutral' suggestion becomes
    'inconclusive' (the storable label for "not tested"), with
    ``not_tested: True``, the original label in ``verdict_before`` and the
    reason leading ``basis``. 'kept' and the numbers are unchanged."""
    from ..sim_card_use import stored_verdict

    out = _suggested_verdict_from_split(old_wins, new_wins)
    relabelled = stored_verdict(out["verdict"], added_card_use)
    if relabelled != out["verdict"]:
        out = {
            **out, "verdict_before": out["verdict"], "verdict": relabelled,
            "not_tested": True,
            "basis": (f"{added_card_use.get('text')} On the numbers alone it "
                      f"would be '{out['verdict']}': {out['basis']}"),
        }
    return out


def _suggested_verdict_from_split(old_wins, new_wins) -> dict:
    """Server-computed verdict suggestion for a web A/B result.

    Returns ``{verdict, p_value, decisive, min_decisive, alpha, margin,
    basis}`` -- the label the CLI's ``_verdict_from_ab`` would assign to
    this split, plus the numbers that produced it so the UI can show the
    reasoning instead of an unexplained pre-checked radio.

    WHY this exists (2026-08-20): the browser used to pick the default
    itself with ``decisive < 20 ? "inconclusive" : winner === "new" ?
    "kept" : ...``, where ``winner`` is ``ComparisonReport``'s ANY-lead
    field. That is the era-3 rule the 2026-08-14 significance fix
    retired: it pre-selects "Kept (apply changes)" on a 21-20 over 41
    decisive games (exact two-sided p ~= 1.0). A default is the label
    most saves get, and ``save_iteration`` stores the radio verbatim into
    a row stamped with the CURRENT era and eligible for FP-013's
    training floor -- so the "era 4 verdicts pool cleanly" claim rested
    on the web user never accepting a default. The suggestion now comes
    from the same exact binomial test (``analyst.binomial_two_sided_p``)
    and the same decisive-game floor every other writer uses; the user
    can still override with any radio.

    The margin pre-filter is pinned to the default of 1 (a no-op
    relative to the test): there is no ``--sim-margin`` on this path, and
    inventing a larger minimum effect for the browser would make web rows
    mean something different from CLI rows under the same era stamp.
    """
    from ..analyst import MIN_DECISIVE_GAMES_FOR_VERDICT, binomial_two_sided_p
    from .._proposer_sim import VERDICT_ALPHA

    try:
        old_w = int(old_wins or 0)
        new_w = int(new_wins or 0)
    except (TypeError, ValueError):
        old_w = new_w = 0
    decisive = old_w + new_w
    base = {
        "decisive": decisive,
        "min_decisive": MIN_DECISIVE_GAMES_FOR_VERDICT,
        "alpha": VERDICT_ALPHA,
        "margin": 1,
    }
    if decisive < MIN_DECISIVE_GAMES_FOR_VERDICT:
        return {
            **base, "verdict": "inconclusive", "p_value": None,
            "basis": (
                f"{decisive} decisive games is below the "
                f"{MIN_DECISIVE_GAMES_FOR_VERDICT}-game floor - no verdict "
                f"is trustworthy at this sample size."
            ),
        }
    p = binomial_two_sided_p(new_w, decisive)
    delta = new_w - old_w
    if delta == 0 or p >= VERDICT_ALPHA:
        return {
            **base, "verdict": "neutral", "p_value": p,
            "basis": (
                f"{old_w}-{new_w} over {decisive} decisive games, exact "
                f"two-sided p={p:.3f} >= alpha={VERDICT_ALPHA} - a real "
                f"near-tie at a trustworthy sample size."
            ),
        }
    return {
        **base,
        "verdict": "kept" if delta > 0 else "reverted",
        "p_value": p,
        "basis": (
            f"{old_w}-{new_w} over {decisive} decisive games, exact "
            f"two-sided p={p:.3f} < alpha={VERDICT_ALPHA} - the "
            f"{'new' if delta > 0 else 'old'} deck's lead is significant."
        ),
    }


def _iteration_to_dict(it) -> dict:
    """JSON-friendly projection of an Iteration. Drops the deck_snapshot
    blob to keep payloads small — callers can re-request the full row
    via /api/iteration/<id> if we add it later."""
    return {
        "id": it.id,
        "deck_id": it.deck_id,
        "deck_name": it.deck_name,
        "bracket": it.bracket,
        "parent_id": it.parent_id,
        "audit_version": it.audit_version,
        "audit_manifest": it.audit_manifest,
        "verdict": it.verdict,
        "verdict_notes": it.verdict_notes,
        "win_rate_old": it.win_rate_old,
        "win_rate_new": it.win_rate_new,
        "margin": it.margin,
        "created_at": it.created_at,
        # Milestone (schema v2 / #012) — None when unset. Powers the
        # iteration-graph flag glyph + "reference baseline" filter
        # on /api/iterations.
        "milestone": getattr(it, "milestone", None),
    }


# ---------------------------------------------------------------------------
# Protected-cards list — pet cards the curator must not propose for cut
# ---------------------------------------------------------------------------
#
# Per-deck protection lives in the .dck file's ``[metadata]`` section as
# ``Protect=`` entries. Forge ignores unknown metadata keys, so the
# list travels with the deck file across imports, Moxfield round-trips,
# and version bumps without polluting anything Forge cares about.
#
# Format (either / both work, unioned):
#
#     [metadata]
#     Name=Goblin
#     Moxfield=abc123
#     Protect=Krenko, Mob Boss
#     Protect=Goblin Lackey, Skirk Prospector
#
# Comma-separated on a single line OR multiple Protect= lines; both
# accepted. Card names preserve casing on read so the UI can render
# them faithfully — comparison against cut suggestions folds case at
# the call site.


def read_protected_cards(deck_text: str) -> list[str]:
    """Parse ``[metadata] Protect=`` entries out of a .dck blob.

    Convention: **one card per Protect= line**, comma is literal.
    This way the most common case — protecting your commander —
    works naturally without quoting:

        Protect=Krenko, Mob Boss
        Protect=Jaya Ballard, Task Mage
        Protect=Sol Ring

    All three are single cards. To protect multiple cards, use
    multiple Protect= lines (not comma-separated).

    Compact comma-separated form is supported only when entries are
    wrapped in double quotes, so users who want a one-line list of
    no-comma names can still do:

        Protect="Sol Ring", "Lightning Bolt", "Counterspell"

    Quoted form mixes safely with bare lines on the same .dck.

    Returns a list preserving input order with duplicates collapsed
    case-insensitively. Empty list when no Protect= entries exist —
    the caller treats this as "no protection list configured."

    Whitespace trimmed per entry; empty entries silently dropped.
    """
    import re as _re
    # Quoted-entry pattern: matches `"..."` sequences. We pull each
    # quoted chunk out separately and treat unquoted leftover as a
    # single bare entry (preserves the comma-in-name case).
    _quoted_re = _re.compile(r'"([^"]*)"')

    protected: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        n = name.strip()
        if not n:
            return
        key = n.lower()
        if key in seen:
            return
        seen.add(key)
        protected.append(n)

    from ..dck_utils import strip_bom
    in_metadata = False
    # BOM stripped first (R3 W-03): "\ufeff[metadata]" never matched.
    for raw in strip_bom(deck_text).splitlines():
        s = raw.strip()
        if s.startswith("[") and s.endswith("]"):
            in_metadata = s.lower() == "[metadata]"
            continue
        if not in_metadata or "=" not in s:
            continue
        key, _, value = s.partition("=")
        if key.strip().lower() != "protect":
            continue
        value = value.strip()
        if not value:
            continue
        if '"' in value:
            # Quoted form: pull each "..." chunk out; ignore any
            # commas / whitespace between chunks.
            for m in _quoted_re.finditer(value):
                _add(m.group(1))
        else:
            # Bare form: the entire value is ONE card name. Commas
            # inside the name (e.g. "Krenko, Mob Boss") stay literal
            # rather than splitting the name in half — which is the
            # whole point of this rule, since commanders are almost
            # always comma-named.
            _add(value)
    return protected


# ---------------------------------------------------------------------------
# .dck write primitive.
#
# Lived in ``routes_decks`` (M2 fix, 2026-08) with a note saying it was
# kept there because that blueprint was "the only writer that takes raw
# user-pasted text". It stopped being the only writer on 2026-08-20:
# ``routes_dashboard`` clears the ``BracketUnverified=`` marker when a
# bracket re-estimation actually verifies the declared tag, and that
# write must be exactly as crash-safe as the editor's. A shared primitive
# beats one blueprint reaching into another's private name.
# ---------------------------------------------------------------------------

# ``atomic_write_text`` moved to the core ``atomic_io`` module on
# 2026-09-03 (R3 W-09): the core layer's writers (``dck_meta``,
# ``config_store``) needed it and cannot import from ``web``. Re-exported
# here so every existing importer keeps working unchanged.
from ..atomic_io import atomic_write_text  # noqa: E402,F401


# --- URL import dispatch (2026-10-02) ---------------------------------------
# WHY: the desktop "Import" box said "Moxfield URL or deck id" and the route
# handed whatever was typed to ``moxfield_import.parse_deck_id``, whose
# ``/decks/<id>`` regex happily reads ``https://archidekt.com/decks/60036``
# as Moxfield id ``60036`` -- a 502 from Moxfield, or a silently different
# deck if that id exists there. The CLI importer has routed by host since
# the Archidekt lane shipped (``moxfield_import.resolve_source``); the web
# route never reached it. Found by the full-walkthrough e2e lane on its
# first live import. One dispatcher, both lanes, same provenance lines.
def fetch_deck_from_url(url: str) -> tuple[dict, str, list[str], str]:
    """``(deck_json, source_id, provenance_lines, source_label)`` for a
    Moxfield or Archidekt deck URL / id.

    Raises ``ValueError`` for an unrecognisable URL (a client error) and
    lets fetch failures propagate (the caller maps them to 502).
    ``source_id`` is the namespaced id the on-disk ``Moxfield=`` /
    ``Archidekt=`` lines and the primer sidecar header are keyed on.
    """
    from ..moxfield_import import fetch_deck, parse_deck_id, SOURCE_ARCHIDEKT
    from .. import archidekt_client
    if archidekt_client.is_archidekt_url(url):
        deck_id = archidekt_client.parse_deck_id(url)
        raw = archidekt_client.fetch_deck(deck_id)
        return (
            archidekt_client.to_deck_json(raw),
            f"archidekt:{deck_id}",
            [f"Archidekt={deck_id}", f"Source={SOURCE_ARCHIDEKT}"],
            "Archidekt",
        )
    public_id = parse_deck_id(url)
    return fetch_deck(public_id), public_id, [], "Moxfield"
