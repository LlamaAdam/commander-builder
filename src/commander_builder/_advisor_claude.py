"""LLM-aided variant — Claude advisor for the deck improvement loop.

Contains the system prompt + ``_claude_swap_recommendations``
function. The prompt teaches Claude to reason in two passes (adds
first, then cuts), prioritizing bracket-peer references when
available and EDHREC data as fallback. Hard fences in the prompt
prevent cutting any land, Sol Ring, Arcane Signet or Command Tower.

Extracted from ``improvement_advisor.py`` as part of the per-source
module split. External code keeps importing from
``commander_builder.improvement_advisor``.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from typing import Optional

from ._advisor_models import DeckDiagnosis, SwapRecommendation
from ._llm_json import (
    LLMJsonError,
    ascii_fold,
    extract_json_object,
    string_list,
)
from .edhrec_client import CommanderPage


_CLAUDE_ADVISOR_SYSTEM = """You are a deck-tuning advisor for Magic: the Gathering Commander. \
Given:
  - The deck's commander(s)
  - The current decklist
  - Performance signals from prior simulations (win rate, draw rate, fastest loss, etc.)
  - EDHREC inclusion% / synergy% data for this commander (aggregate across all brackets)
  - When available: `bracket_peer_references` - top-N highest-liked
    Moxfield decks for the same commander **at the same bracket**.
    These are tuned builds. Their card overlap is the strongest
    signal for what belongs in a deck at this power level.

Think in two passes:

1. **Adds - what's missing?** Scan `bracket_peer_references.cards_by_frequency`.
   Cards appearing in a majority of the references but NOT in the
   `current_decklist` are the strongest add candidates. EDHREC data
   is a fallback when peer references aren't available or the peer
   set is small. Don't recommend universal staples (Sol Ring, Arcane
   Signet, Command Tower, basic lands) - they're either already
   present or deliberately excluded.

2. **Cuts - what's not pulling weight?** Cards in `current_decklist`
   that don't appear in any peer reference AND aren't role-essential
   are candidates. **NEVER cut any land** (basic, dual, fetch,
   shock, MDFC, utility) - manabase decisions are deliberate.
   **NEVER cut Sol Ring, Arcane Signet or Command Tower**. Cut card-disadvantage pieces or
   off-archetype slots first.

Return JSON ONLY (no prose, no markdown):

{
  "rationale": "one paragraph diagnosing the weakness and explaining the swap strategy, citing references by name when relevant",
  "added": ["Card A", "Card B", ...],
  "removed": ["Card X", "Card Y", ...]
}

Constraints:
- Recommend 4-8 adds and 4-8 removes (the [Main] card count must not change - 99 for a single commander, 98 for partner decks).
- Each `added` card SHOULD appear in `bracket_peer_references` when present, OR in EDHREC's data; rare deviations need strong synergy reason in the rationale.
- Each `removed` card MUST be in the current decklist.
- **Don't recommend cutting ANY land** (basic, dual, fetch, shock, MDFC, utility).
- Never recommend cutting Sol Ring, Arcane Signet or Command Tower. Other generic staples (Fellwar Stone, Mind Stone, Thought Vessel, Skullclamp, the boots) may be cut when the evidence supports it.
- Match adds and removes 1-for-1 by count.
- Focus the rationale on the weakness signals + reference-deck consensus, not generic deck-building advice.
"""


DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-5"

#: Reply budget. 2048 was too small once a per-swap checklist rode along:
#: a reply cut off mid-object used to parse as one of its own inner
#: objects and read as "no swaps" (2027-01-01). A cut-off reply is now an
#: error (see ``_claude_swap_recommendations``); the larger budget makes
#: it rare.
ADVISOR_MAX_TOKENS = 4096


def advisor_system_prompt() -> str:
    """The system prompt actually sent: the base prompt above, then the
    deck owner's rules, then the optional checklist contract.

    2026-12-19 (handoff task 1). WHY BUILT AT CALL TIME rather than
    baked into ``_CLAUDE_ADVISOR_SYSTEM``: the rules are a file the owner
    edits (``data/user_rules.yaml`` or his own copy), so the text is read
    through ``user_rules`` on every call and never hardcoded here. A
    rules file that fails validation raises; ``advise()`` turns that into
    its loud heuristic fallback, which names the broken rule.

    The base prompt's JSON contract is unchanged. The checklist is an
    OPTIONAL extra key (see ``advisor_checklist``).

    2026-12-26: the owner's swap process (``swap_process.advisor_block``:
    the twelve steps, floors, hard protections, known cases, process
    rules) follows the user-rules block. Removing that block yields the
    previous prompt byte for byte (pinned by test). A file that fails
    validation raises, like the rules file.
    """
    from .advisor_checklist import CHECKLIST_PROMPT
    from .swap_process import advisor_block as swap_process_block
    from .user_rules import advisor_block
    return (
        _CLAUDE_ADVISOR_SYSTEM + "\n" + advisor_block() + "\n"
        + swap_process_block() + "\n" + CHECKLIST_PROMPT
    )


#: Games per goldfish when it is computed for a prompt (a second of
#: work is too much inside a request; 1,000 games take about 0.15 s).
_GOLDFISH_PROMPT_TRIALS = 1000


def _optional_signals(commander_name: str, deck_cards,
                      deck_text: Optional[str] = None) -> dict:
    """Extra request keys that exist only when their opt-in is set.

    2026-12-20: ``commander_interaction`` — what the commander's oracle
    text does and which cards are engine pieces, feeders or traps for it
    (``commander_reading``), gated on ``COMMANDER_BUILDER_COMMANDER_READING``.
    ``goldfish`` — the list's opening turns played offline (``goldfish``),
    gated on ``COMMANDER_BUILDER_GOLDFISH``; needs the deck text (basic
    land counts), so it is skipped when the caller has only names.

    With the variables unset this returns ``{}`` and the request is the
    one it always was. Cache-only and fail-quiet: extra evidence must
    never fail an audit.
    """
    out: dict = {}
    try:
        from . import commander_reading as cr
        if cr.is_enabled():
            payload = cr.advisor_payload(cr.read_names(
                commander_name, deck_cards, lookup=cr.cache_only_lookup))
            if payload:
                out["commander_interaction"] = payload
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import goldfish as gf
        if gf.is_enabled() and deck_text:
            from .commander_reading import cache_only_lookup
            payload = gf.advisor_payload(gf.goldfish(
                deck_text, trials=_GOLDFISH_PROMPT_TRIALS, lookup=cache_only_lookup))
            if payload:
                out["goldfish"] = payload
    except Exception:  # noqa: BLE001
        pass
    return out


def _claude_swap_recommendations(
    deck_filename: str,
    bracket: int,
    deck_cards: set[str],
    diagnosis: DeckDiagnosis,
    edhrec_page: Optional[CommanderPage],
    model: str = DEFAULT_CLAUDE_MODEL,
    bracket_peers_summary: Optional[dict] = None,
    api_key: Optional[str] = None,
    deck_text: Optional[str] = None,
    commander_name: Optional[str] = None,
) -> tuple[list[SwapRecommendation], str]:
    """LLM-aided variant. Falls back via NotImplementedError when no
    API key or SDK — caller catches and degrades to heuristic.

    ``api_key`` (optional) is an EXPLICIT per-call Anthropic key,
    threaded down from the web layer's BYO-key header/config. None
    means "use the process credential" (``ANTHROPIC_API_KEY`` from
    the shell env or the credentials file) exactly as before. The
    explicit parameter exists so a threaded server can serve two
    concurrent requests with two different keys WITHOUT mutating the
    process-global ``os.environ`` — the old stage-key-in-env dance
    let concurrent requests read each other's keys (or wipe one
    mid-API-call on restore). Never write this value into os.environ.

    ``model`` lets callers pick a tier (haiku for cheap, sonnet for
    default quality, opus for deepest reasoning). The default tracks
    ``DEFAULT_CLAUDE_MODEL`` so existing callers don't change
    behavior; cost-sensitive runs can pass
    ``model='claude-haiku-4-5'`` for a ~3-5x cheaper request.

    ``bracket_peers_summary`` (optional) carries a compact
    frequency-keyed view of the top-N highest-liked Moxfield decks
    for this commander at this bracket. When present, Claude is
    instructed to prioritize adds from cards in the majority of peer
    references that are missing from the user's deck — strongest
    archetype-specific signal available. Add ~3-4K input tokens to
    the request (~$0.01 extra on Sonnet) but produces materially
    better recommendations than EDHREC-only context.
    """
    # Resolve the effective key: explicit per-call key wins; else fall
    # back to the process env (shell / credentials-file). Resolved ONCE
    # here and passed straight to the client constructor — never staged
    # through os.environ, so concurrent calls can't cross-bill.
    effective_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
    if not effective_key:
        raise NotImplementedError("claude advisor requires ANTHROPIC_API_KEY")
    try:
        from anthropic import Anthropic
    except ImportError as exc:
        raise NotImplementedError("claude advisor requires `pip install anthropic`") from exc

    # ``commander_name`` is the deck's own commander; the page's name is
    # the fallback for callers that hold only the page. A commander EDHREC
    # has no page for (``edhrec_page is None``) still gets its audit: the
    # signals are sent empty and the peer references carry the request.
    commander = commander_name or getattr(edhrec_page, "commander_name", "") or ""
    # Compact the EDHREC payload — full pages are too large.
    edhrec_compact = {
        "commander": commander,
        "deck_count": getattr(edhrec_page, "deck_count", None),
        "top_cards": [
            {"name": c.name, "inclusion_pct": c.inclusion_pct, "synergy_pct": c.synergy_pct}
            for c in (edhrec_page.top_cards[:50] if edhrec_page else [])
        ],
        "high_synergy_cards": [
            {"name": c.name, "inclusion_pct": c.inclusion_pct, "synergy_pct": c.synergy_pct}
            for c in (edhrec_page.high_synergy_cards[:30] if edhrec_page else [])
        ],
    }
    user_payload = {
        "deck_filename": deck_filename,
        "bracket": bracket,
        "current_decklist": sorted(deck_cards),
        "performance": asdict(diagnosis),
        "edhrec_signals": edhrec_compact,
    }
    # Include bracket-peer references only when actually available.
    # Omitting the key entirely (rather than sending an empty/null
    # value) keeps the prompt smaller for obscure commanders where
    # no references could be fetched.
    if bracket_peers_summary:
        user_payload["bracket_peer_references"] = bracket_peers_summary
    user_payload.update(_optional_signals(commander, deck_cards, deck_text))
    user_message = json.dumps(user_payload, indent=2)

    client = Anthropic(api_key=effective_key)
    response = client.messages.create(
        model=model,
        max_tokens=ADVISOR_MAX_TOKENS,
        system=advisor_system_prompt(),
        messages=[{"role": "user", "content": user_message}],
    )
    text = ""
    for block in response.content:
        if hasattr(block, "text"):
            text += block.text
    if not text.strip():
        raise RuntimeError("claude advisor: empty response")
    context = f"claude advisor (model={model}, response {len(text)} chars)"
    # A reply that stopped at the token limit is not advice: whatever
    # parses out of it is a fragment. Raise so ``advise()`` falls back to
    # the heuristic and says why.
    if getattr(response, "stop_reason", None) == "max_tokens":
        raise LLMJsonError(
            f"{context}: reply was cut off at max_tokens="
            f"{ADVISOR_MAX_TOKENS} - truncated reply, not used"
        )

    # Shared robust extractor (see _llm_json): handles fenced JSON even
    # after a prose preamble, prose trailers, and braces-in-strings — the
    # old startswith-``` strip here missed all of those and let a bare
    # JSONDecodeError escape. On unparseable/truncated output this raises
    # LLMJsonError with the response head/tail; the advise() dispatcher's
    # broad except catches it, prints a loud WARN naming the exception,
    # and degrades to the heuristic advisor (that degradation IS the
    # advise() contract — unlike propose(), there's a real heuristic
    # fallback here, not a misleading file-not-found).
    parsed = extract_json_object(text, context=context)
    # SHAPE CHECK (2027-01-01). ``extract_json_object`` returns the first
    # complete object it can find, so a reply cut off inside ``swaps``
    # came back as ``swaps[0]``: no ``added``, no ``removed``, and the
    # audit reported source "claude" with nothing in it. Both keys must be
    # lists; anything else is a malformed reply and raises.
    added = string_list(parsed.get("added"), context=context, key="added")
    removed = string_list(parsed.get("removed"), context=context, key="removed")
    # Model prose is folded to ASCII where it enters (owner rule: all
    # tool output is plain ASCII). Card names are left as written.
    rationale = ascii_fold(parsed.get("rationale", ""))
    if not isinstance(parsed.get("rationale", ""), str):
        rationale = ""
    # 2026-12-19: the optional per-swap checklist (quadrants, role for
    # role, confidence ...). Parsed tolerantly — a reply without one, or
    # with a mangled one, is still a successful audit. Each checklist
    # rides on BOTH recommendations of its pair under
    # ``evidence["checklist"]`` so the swap ledger can find it from
    # either card; recommendations no checklist names are unchanged.
    from .collection import match_key
    from .advisor_checklist import parse_checklists
    by_in: dict[str, dict] = {}
    by_out: dict[str, dict] = {}
    for chk in parse_checklists(parsed):
        by_in.setdefault(match_key(chk.card_in), chk.to_dict())
        by_out.setdefault(match_key(chk.card_out), chk.to_dict())

    def _evidence(lookup: dict[str, dict], name: str) -> dict:
        evidence: dict = {"source": "claude"}
        chk = lookup.get(match_key(name))
        if chk is not None:
            evidence["checklist"] = chk
        return evidence

    # ``pair_index`` records which add the model meant for which cut (the
    # reply pairs them by position). The orchestrator's filters can drop
    # one side of a pair; ``_advisor_filters._keep_pairs_aligned`` uses
    # this to keep the surviving pairs lined up for the apply step.
    recs: list[SwapRecommendation] = []
    for index, name in enumerate(added):
        evidence = _evidence(by_in, name)
        evidence["pair_index"] = index
        recs.append(SwapRecommendation(
            card=name, action="add",
            reason="recommended by Claude advisor",
            evidence=evidence,
        ))
    for index, name in enumerate(removed):
        evidence = _evidence(by_out, name)
        evidence["pair_index"] = index
        recs.append(SwapRecommendation(
            card=name, action="cut",
            reason="recommended by Claude advisor",
            evidence=evidence,
        ))
    return recs, rationale
