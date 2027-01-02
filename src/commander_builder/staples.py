"""Universal staples and card-role categorization.

Two related concerns surface enough across the advisor pipeline that they
deserve a dedicated module:

1. **Universal staples** — cards that are in 80%+ of decks regardless of
   commander (Sol Ring, Arcane Signet, Command Tower, basic lands, etc.).
   These show up at the top of every EDHREC inclusion list, but
   recommending them as adds is noise — every deck already has them, and
   if it doesn't that's a deck-author choice (cube, budget, theme).
   Excluding them from the must-add list lets the rest of the
   recommendation surface signal.

2. **Card roles** — given a card's oracle text + type line, classify it
   into one of: ``ramp``, ``draw``, ``removal``, ``wipe``, ``protection``,
   ``tutor``, ``finisher``, ``threat``, ``land``, ``other``. Mirrors
   ``forge_py.card_tagger`` deliberately (we may consolidate later); for
   now we keep an independent local copy because the two projects share
   no code.

3. **Politics tagging** (2026-08-17, decision C2) — goad / monarch / vote /
   tempting offer / Rhystic-tax / pillow-fort detection. Same oracle-text
   shape as role classification, but it answers a different question: not
   "what does this card do for the deck" but "can the Forge AI that the A/B
   loop measures against value this card at all". See
   ``_POLITICS_PATTERNS``.

The classifiers are pure (no I/O, no network) and idempotent. Tests can
exercise them with synthetic ``oracle_text`` strings; the name-keyed
wrappers (``count_deck_roles``, ``is_politics_card_name``) resolve through
Scryfall and take an injectable lookup instead.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Optional

# Imported at module level (despite being only used inside
# ``count_deck_roles``) so tests can monkeypatch
# ``commander_builder.staples.lookup_card`` to inject synthetic card
# data without needing to know it lives in ``scryfall_client``.
from .card_text import strip_reminder, text_and_types
from .collection import match_key
from .scryfall_client import lookup_card

# Cards that show up in well over 50% of all decks regardless of commander.
# Recommending these as adds is noise. Cutting them is also rarely correct.
# Lowercase canonical form. Reviewed against EDHREC's "all decks" 2026 leaderboard.
UNIVERSAL_STAPLES_LC: frozenset[str] = frozenset({
    # Mana fixing — colorless artifacts / lands every deck wants
    "sol ring",
    "arcane signet",
    "command tower",
    "exotic orchard",
    "fellwar stone",
    "mind stone",
    "thought vessel",
    "skullclamp",
    # Color-indistinguishable card filtering
    "swiftfoot boots",
    "lightning greaves",
    # Generic answers
    "reliquary tower",
    "rogue's passage",
    "myriad landscape",
    "evolving wilds",
    "terramorphic expanse",
    "path of ancestry",
    "ash barrens",
})

# Basic lands by all known names.
BASIC_LANDS_LC: frozenset[str] = frozenset({
    "plains", "island", "swamp", "mountain", "forest", "wastes",
    "snow-covered plains", "snow-covered island", "snow-covered swamp",
    "snow-covered mountain", "snow-covered forest", "snow-covered wastes",
})


def is_universal_staple(card_name: str) -> bool:
    """Return True if ``card_name`` is on the universal-staples list.
    Case-insensitive."""
    return card_name.lower().strip() in UNIVERSAL_STAPLES_LC


# Owner decision 2027-01-01: the cards NO source may cut, trade away or
# list as a bubble card. Only these three. The other universal staples
# above (Fellwar Stone, Mind Stone, Thought Vessel, Skullclamp, the boots
# ...) may be suggested as cuts when the data supports it; lands are kept
# out of the cut lists by the land rules, not by this set.
PROTECTED_STAPLES: tuple[str, ...] = ("Sol Ring", "Arcane Signet", "Command Tower")
PROTECTED_STAPLES_LC: frozenset[str] = frozenset(n.lower() for n in PROTECTED_STAPLES)
_PROTECTED_STAPLE_KEYS: frozenset[str] = frozenset(match_key(n) for n in PROTECTED_STAPLES)
#: The three names as a refusal message lists them.
PROTECTED_STAPLES_TEXT: str = "Sol Ring, Arcane Signet and Command Tower"


def is_protected_staple(card_name: Optional[str]) -> bool:
    """True when ``card_name`` is Sol Ring, Arcane Signet or Command
    Tower, however it is spelled (``collection.match_key``: case, accents,
    curly quotes, a "Front // Back" name)."""
    return bool(card_name) and match_key(card_name) in _PROTECTED_STAPLE_KEYS


def protected_staple_reason(card_name: str) -> str:
    """The one sentence every source shows when it refuses to cut a
    protected staple: "Sol Ring is never cut (the owner's standing
    rule)", with the card's own name."""
    key = match_key(card_name)
    name = next((n for n in PROTECTED_STAPLES if match_key(n) == key),
                str(card_name).strip())
    return f"{name} is never cut (the owner's standing rule)"


def is_basic_land(card_name: str) -> bool:
    return card_name.lower().strip() in BASIC_LANDS_LC


# --- Manabase essentials (the "your deck should have these" lands) ------
#
# User feedback (2026-05-13): "tribal decks should have cavern of souls.
# All decks should have dual lands and bond lands and fetch lands." The
# advisor's heuristic + bracket_peers paths recommend lands only when
# they happen to appear in references/EDHREC. This curated set is a
# deterministic safety net: any color-identity-appropriate essential
# that the deck doesn't already own surfaces as a recommended add,
# regardless of what the references happen to include this week.
#
# Each map: lowercase-card-name → frozenset of WUBRG letters the land
# spans. We treat color identity inclusively — Bountiful Promenade (GW)
# only fits a deck that has BOTH G and W in its identity. A monocolor
# deck won't see two-color cards in its essentials list because the
# additional color is wasted there.

ABU_DUAL_LANDS: dict[str, frozenset[str]] = {
    "bayou": frozenset({"B", "G"}),
    "badlands": frozenset({"B", "R"}),
    "plateau": frozenset({"R", "W"}),
    "scrubland": frozenset({"B", "W"}),
    "savannah": frozenset({"G", "W"}),
    "taiga": frozenset({"G", "R"}),
    "tundra": frozenset({"U", "W"}),
    "tropical island": frozenset({"G", "U"}),
    "underground sea": frozenset({"B", "U"}),
    "volcanic island": frozenset({"R", "U"}),
}

# Onslaught + Zendikar fetches. Each fetches one of two basic-land
# types, so we encode the two colors those basic types produce.
FETCH_LANDS: dict[str, frozenset[str]] = {
    "arid mesa": frozenset({"R", "W"}),
    "bloodstained mire": frozenset({"B", "R"}),
    "flooded strand": frozenset({"U", "W"}),
    "marsh flats": frozenset({"B", "W"}),
    "misty rainforest": frozenset({"G", "U"}),
    "polluted delta": frozenset({"B", "U"}),
    "scalding tarn": frozenset({"R", "U"}),
    "verdant catacombs": frozenset({"B", "G"}),
    "windswept heath": frozenset({"G", "W"}),
    "wooded foothills": frozenset({"G", "R"}),
}

# Battlebond + Commander Legends bond lands ("untapped if an opponent
# controls an untapped creature" — perfect for multiplayer pods).
BOND_LANDS: dict[str, frozenset[str]] = {
    "bountiful promenade": frozenset({"G", "W"}),
    "luxury suite": frozenset({"B", "R"}),
    "morphic pool": frozenset({"B", "U"}),
    "sea of clouds": frozenset({"U", "W"}),
    "spectator seating": frozenset({"R", "W"}),
    "spire garden": frozenset({"G", "R"}),
    "training center": frozenset({"U", "R"}),
    "rejuvenating springs": frozenset({"G", "U"}),
    "undergrowth stadium": frozenset({"B", "G"}),
    "vault of champions": frozenset({"B", "W"}),
}

# Universal mana fixers — colorless mana cost, produce any color.
# Earn their slot in 3+ color decks where the consistency upside
# outweighs the life loss / opponent-token cost. Below 3 colors,
# Temple Garden / Bayou are strictly better than City of Brass.
UTILITY_FIXING_LANDS: tuple[str, ...] = (
    "City of Brass",       # any color, 1 damage to self when tapped
    "Mana Confluence",     # any color, 1 life when used
    "Reflecting Pool",     # color any other land in play produces
    "Forbidden Orchard",   # any color, opp gets a 1/1 spirit
)


# Ravnica shock lands — 2-color "pay 2 life or it enters tapped" duals.
# Cheaper than ABU duals but still archetype-defining in tuned decks.
SHOCK_LANDS: dict[str, frozenset[str]] = {
    "godless shrine": frozenset({"B", "W"}),
    "blood crypt": frozenset({"B", "R"}),
    "overgrown tomb": frozenset({"B", "G"}),
    "watery grave": frozenset({"B", "U"}),
    "stomping ground": frozenset({"G", "R"}),
    "temple garden": frozenset({"G", "W"}),
    "breeding pool": frozenset({"G", "U"}),
    "sacred foundry": frozenset({"R", "W"}),
    "steam vents": frozenset({"R", "U"}),
    "hallowed fountain": frozenset({"U", "W"}),
}

# Ikoria (2020) + New Capenna (2022) triomes — the 10 three-color lands
# carrying three basic land types plus cycling. They enter tapped, but
# they're fetchable (typed), fix THREE colors at once, and cycle away in
# the late game — the modern default for 3+ color manabases. Tiered
# BELOW the untapped duals (ABU / fetch / shock / bond) but above any
# generic tapland. The 3-of-3 color containment check in
# ``essential_manabase_for_colors`` naturally gates these to 3+ color
# identities — a two-color deck can never contain a triome's identity.
TRIOME_LANDS: dict[str, frozenset[str]] = {
    # Ikoria: Lair of Behemoths (allied wedges).
    "indatha triome": frozenset({"W", "B", "G"}),
    "ketria triome": frozenset({"G", "U", "R"}),
    "raugrin triome": frozenset({"U", "R", "W"}),
    "savai triome": frozenset({"R", "W", "B"}),
    "zagoth triome": frozenset({"B", "G", "U"}),
    # Streets of New Capenna (shards).
    "jetmir's garden": frozenset({"R", "G", "W"}),
    "raffine's tower": frozenset({"W", "U", "B"}),
    "spara's headquarters": frozenset({"G", "W", "U"}),
    "xander's lounge": frozenset({"U", "B", "R"}),
    "ziatora's proving ground": frozenset({"B", "R", "G"}),
}

# Murders at Karlov Manor (2024) surveil lands — the 10 two-color duals
# with both basic land types plus "surveil 1" on entry. Taplands, but
# fetchable (typed search finds them) and the surveil trigger is real
# card selection, which makes them the TOP budget-tier dual for any
# two-color pair ($2-8 each). Kept in budget mode alongside shocks and
# bonds; in full mode they tier below every untapped dual and below the
# triomes (three colors fixed beats two when both enter tapped).
SURVEIL_LANDS: dict[str, frozenset[str]] = {
    "commercial district": frozenset({"R", "G"}),
    "elegant parlor": frozenset({"R", "W"}),
    "hedge maze": frozenset({"G", "U"}),
    "lush portico": frozenset({"G", "W"}),
    "meticulous archive": frozenset({"W", "U"}),
    "raucous theater": frozenset({"B", "R"}),
    "shadowy backstreet": frozenset({"W", "B"}),
    "thundering falls": frozenset({"U", "R"}),
    "undercity sewers": frozenset({"U", "B"}),
    "underground mortuary": frozenset({"B", "G"}),
}


def utility_fixing_lands(color_identity) -> list[str]:
    """Universal-fixer lands worth slotting in 3+ color decks.

    Returns ``[]`` for mono- and 2-color decks because cheaper /
    cleaner alternatives exist there (Temple Garden vs City of Brass
    for a Selesnya deck). At 3+ colors, the consistency win from
    "any color, always" outweighs the life loss or token-gift cost
    of each.

    Order is the static order in ``UTILITY_FIXING_LANDS``: most-
    universally-played first (City of Brass > Mana Confluence >
    Reflecting Pool > Forbidden Orchard).
    """
    if not color_identity:
        return []
    identity = {c.upper() for c in color_identity if isinstance(c, str)}
    if len(identity) < 3:
        return []
    return list(UTILITY_FIXING_LANDS)


def essential_manabase_for_colors(
    color_identity, budget: bool = False,
) -> list[str]:
    """Return canonical card names for the manabase essentials whose
    color identity is fully contained in ``color_identity``.

    ``color_identity`` is a set / iterable of WUBRG letters
    (case-insensitive). Includes ABU duals, fetch lands, bond lands,
    shock lands, triomes (3+ color identities only — the containment
    check gates them naturally), surveil duals, and (for 3+ color
    decks) universal utility fixers. A multi-color land is included
    only when ALL of its colors are inside the deck's identity — a
    mono-red deck won't see Stomping Ground (RG) because the G slot
    is wasted.

    ``budget=True`` strips the $200+ ABU duals AND the $25-60 fetch
    lands — leaving shock lands ($10-30), bond lands ($5-20),
    triomes ($3-15), surveil duals ($2-8, the top budget-tier dual:
    basic-typed so they fetch, plus real card selection), and
    utility fixers ($5-30) as the realistic budget manabase. Use
    when the user opted out of the most expensive cards via the
    audit panel's budget toggle.

    Empty identity (colorless commander) → empty list. The caller
    can still surface colorless utility lands (Cavern of Souls,
    Strip Mine, etc.) separately via tribal / utility helpers.

    Order: duals → fetches → shocks → bond lands → triomes →
    surveil duals → universal fixers (when 3+ colors). The untapped
    tiers outrank the tapped ones (triomes / surveil); triomes
    outrank surveil duals because three fixed colors beat two when
    both enter tapped. Within each tier, alphabetical. Budget mode
    skips the first two tiers but preserves order within the rest.
    """
    if not color_identity:
        return []
    identity = {c.upper() for c in color_identity if isinstance(c, str)}

    tiers: tuple[dict[str, frozenset[str]], ...]
    if budget:
        # Drop ABU duals + fetches — the two expensive tiers. Shocks,
        # bonds, triomes, surveil duals, and utility fixers stay.
        tiers = (SHOCK_LANDS, BOND_LANDS, TRIOME_LANDS, SURVEIL_LANDS)
    else:
        tiers = (ABU_DUAL_LANDS, FETCH_LANDS, SHOCK_LANDS, BOND_LANDS,
                 TRIOME_LANDS, SURVEIL_LANDS)

    out: list[str] = []
    for source in tiers:
        tier = sorted(
            (name for name, colors in source.items() if colors <= identity),
            key=str.lower,
        )
        # Render display-cased names (title-case respects existing
        # convention like "Misty Rainforest", "Sea of Clouds").
        # Cards in the static map use simple word casing.
        out.extend(_titlecase_card_name(name) for name in tier)
    # Universal fixers — only for 3+ color decks (see
    # utility_fixing_lands docstring for the rationale). City of
    # Brass / Mana Confluence are $10-30, well under the budget
    # threshold, so we include them in both modes.
    out.extend(utility_fixing_lands(identity))
    return out


def _titlecase_card_name(lowercase_name: str) -> str:
    """Reverse the lowercase-key convention used in the manabase maps.

    'underground sea' → 'Underground Sea'; 'sea of clouds' →
    'Sea of Clouds' (the 'of' stays lowercased to match Scryfall's
    canonical capitalization for that specific land's name).
    """
    # Words that stay lowercase except when first.
    minor_words = {"of", "the", "in", "on", "and"}
    parts = lowercase_name.split()
    out = []
    for i, part in enumerate(parts):
        if i > 0 and part in minor_words:
            out.append(part)
        else:
            out.append(part.capitalize())
    return " ".join(out)


# --- Tribal essentials (Cavern of Souls etc.) -----------------------------
#
# Canonical Magic creature types that appear often enough as tribal
# archetypes to be worth detecting from a commander's oracle text.
# Order matters loosely — we check in this order and return the first
# match, so put the more-specific types before generic ones (e.g.
# "Soldier" matches a lot of cards but it's rarely the *primary*
# tribe; check more flavorful types first).
_CANONICAL_TRIBAL_TYPES: tuple[str, ...] = (
    "Dragon", "Sliver", "Elf", "Goblin", "Vampire", "Zombie", "Merfolk",
    "Angel", "Demon", "Beast", "Wizard", "Knight", "Spirit", "Ninja",
    "Pirate", "Dinosaur", "Faerie", "Eldrazi", "Werewolf", "Cat",
    "Bird", "Hydra", "Treefolk", "Giant", "Minotaur", "Druid",
    "Warrior", "Soldier", "Human",
)


def detect_tribal_type(oracle_text: str, type_line: str = "") -> Optional[str]:
    """Best-effort guess at a commander's primary tribal type.

    Looks for creature-type mentions in the oracle text (e.g. "Dragon
    spells you cast cost 1 less", "Create a Goblin creature token")
    and returns the **most-mentioned** canonical tribe. Frequency
    wins over canonical-list order — Lathliss mentioning "Spirit"
    twice and "Dragon" once would return Dragon (the more meaningful
    tribal signal there), but a synthetic oracle with "Spirit"
    twice and "Dragon" once returns Spirit because the text
    emphasizes Spirit more.

    Ties break by canonical-list order (more-played tribes first)
    so the result is deterministic. None when no canonical tribal
    type is mentioned at all.

    Not exhaustive — covers the ~30 most-played tribes. Misses for
    obscure tribal commanders (Frog, Otter, etc.) gracefully return
    None, which the caller treats as "this isn't a tribal deck."
    """
    if not oracle_text:
        return None
    import re
    # Count occurrences of each canonical tribe. Singular + plural
    # both count at word boundaries (so "Dragons" hits Dragon).
    counts: list[tuple[str, int]] = []
    for tribe in _CANONICAL_TRIBAL_TYPES:
        # "non-Human" names every type but Human (Kinnan, Bonder Prodigy).
        pattern = rf"(?<![Nn]on-)\b{re.escape(tribe)}s?\b"
        n = len(re.findall(pattern, oracle_text))
        if n > 0:
            counts.append((tribe, n))
    if not counts:
        return None
    # Most-frequent wins; ties break by canonical order (the
    # original list order is preserved in ``counts``, so a stable
    # sort by -count keeps canonical-earlier first on ties).
    counts.sort(key=lambda pair: -pair[1])
    return counts[0][0]


# Lands every tribal deck wants regardless of color identity. All are
# colorless mana cost so they fit any deck.
#
# Order = recommendation priority. Cavern of Souls leads because
# uncounterable on tribe commanders is unique; tribe-typed colorless
# filters (Secluded / Unclaimed / Three Tree City) come next; Path of
# Ancestry trails because its "mana of any color" filter is dead
# weight on mono-color tribal decks (the scry-1 trigger is still
# useful but it's a slower payoff than the up-front mana-fixing wins
# from the others).
_TRIBAL_LANDS = (
    "Cavern of Souls",      # mana of any color + uncounterable for the tribe
    "Three Tree City",      # taps for {C}, or tribe-typed mana of any color
    "Secluded Courtyard",   # tribe-typed mana
    "Unclaimed Territory",  # tribe-typed mana
    "Path of Ancestry",     # filter mana + scry 1 on tribe entry
)

# Extra tribal-relevant lands for MONO-COLOR tribal decks. Nykthos
# scales with devotion, which is overwhelmingly stronger in a deck
# where every creature contributes a single coloured pip than in a
# rainbow tribal deck. Listed separately so multi-color tribal decks
# don't get a Nykthos rec they can't fully exploit.
_MONO_TRIBAL_LANDS = (
    "Nykthos, Shrine to Nyx",  # devotion-scaling ramp; auto-include for mono tribal
)


# Theme-detection patterns. Each theme has a list of regex
# patterns (matched against card oracle text, case-insensitive)
# and a minimum count required to flag the deck. Mapped to EDHREC
# tag slugs so the advisor can pull /tags/<slug> for additional
# add candidates + cut-protection.
#
# Tuning rationale: thresholds reflect "the deck obviously cares
# about this" — at least 8 cards minimum for most themes,
# stricter (10-12) for broad themes that incidentally appear in
# many decks (Lifegain, Counters). Below threshold the deck is
# probably a goodstuff toolbox, not a themed build.
_THEME_PATTERNS: list[tuple[str, str, list[str], int]] = [
    # (theme_name_for_logging, edhrec_tag_slug, [oracle_regex...], min_count)
    (
        "Tokens", "tokens",
        [
            # Match anything between "create" and "token(s)" — token
            # blurbs include power/toughness ("1/1"), slashes,
            # numbers, colors, creature types. ``.+?`` with the
            # non-greedy modifier is broad-but-bounded; the
            # closing "token" anchors the match.
            r"creates? .+? tokens?",
            r"create [\w\s]+ tokens?",  # fallback for simple "Create N tokens"
        ],
        8,
    ),
    (
        "Spellslinger", "spellslinger",
        [
            r"whenever you cast (?:a|an|your)",
            r"prowess",
            r"copy target instant or sorcery",
            r"instant and sorcery spells you cast cost",
        ],
        8,
    ),
    (
        "Aristocrats", "sacrifice",
        [
            r"sacrifice (?:a|another) creature",
            r"whenever (?:a creature|another creature|this creature) (?:you control )?dies",
            r"creatures? you control dies?",
        ],
        8,
    ),
    (
        "+1/+1 Counters", "plus-1-plus-1-counters",
        [
            r"\+1/\+1 counter",
            r"enters? with a \+1/\+1",
            r"put a \+1/\+1 counter",
        ],
        10,
    ),
    (
        "Landfall", "landfall",
        [
            r"landfall",
            r"whenever a land enters",
            r"whenever you play a land",
            r"for each land you control",
        ],
        7,
    ),
    (
        "Lifegain", "lifegain",
        [
            r"you gain \w+ life",
            r"whenever you gain life",
            r"if you gained life this turn",
            r"lifelink",
        ],
        10,
    ),
    (
        "Reanimator", "reanimator",
        [
            r"return target creature card from (?:your |a )?graveyard",
            r"return [\w\s]+ from your graveyard to the battlefield",
            r"put target creature card from a graveyard onto the battlefield",
        ],
        6,
    ),
    (
        "Equipment", "equipment",
        [
            r"\bequip\s*\{",
            r"equipped creature",
            r"attach to target creature",
        ],
        8,
    ),
    (
        "Artifacts", "artifacts",
        [
            r"whenever (?:an? |another )?artifact (?:enters|you control)",
            r"artifacts? (?:you control )?(?:enters?|cost)",
            r"metalcraft",
            r"affinity for artifacts",
        ],
        10,
    ),
    (
        "Enchantress", "enchantress",
        [
            r"whenever you cast an enchantment",
            r"whenever an enchantment enters",
            r"constellation",
        ],
        6,
    ),
]


def card_theme_slugs(oracle_text: str) -> set[str]:
    """EDHREC tag slugs ONE card's oracle text matches, thresholds ignored.

    ``detect_themes`` answers "what is this DECK about" and therefore
    applies ``_THEME_PATTERNS``' min-count thresholds (8-12 cards). Some
    callers need the per-card half of that question — "does this one card
    pull toward a theme the deck already declared" — where the deck-level
    threshold is not just unhelpful but impossible: no single card clears
    a count of 8.

    Added 2026-08-27 for the deck judge's swap-direction labeling
    (``_deck_judge_prompt.classify_swap_direction``), which needs to ask
    whether a swapped-in card matches ``intent.themes``. Factored out of
    ``detect_themes`` rather than restated beside it — a second copy of
    the pattern loop is a second thing to keep in sync with
    ``_THEME_PATTERNS``, and the two answers must agree by construction or
    "this card is on-theme" and "this deck has that theme" can contradict
    each other.

    Empty / falsy text returns an empty set (never a partial match).
    """
    import re as _re

    if not oracle_text:
        return set()
    text = oracle_text.lower()
    return {
        slug
        for _theme_name, slug, patterns, _threshold in _THEME_PATTERNS
        if any(_re.search(p, text, _re.IGNORECASE) for p in patterns)
    }


def detect_themes(deck_oracles: list[tuple[str, str]]) -> list[str]:
    """Scan the deck's card oracle texts and return EDHREC tag
    slugs for any themes that meet their threshold count.

    ``deck_oracles`` is a list of ``(card_name, oracle_text)``
    tuples. Each pattern matches against the lowercased oracle;
    a card counts toward a theme if ANY of the theme's patterns
    match anywhere in its text. Cards can count for multiple
    themes (a token-producer with a +1/+1 effect counts toward
    both).

    Returns up to 3 theme slugs sorted by signal strength (most
    matches first). 3-slug cap keeps the audit's
    ``/tags/<slug>`` fetch count bounded — each tag page is a
    ~1-2s HTTP round-trip even with caching.

    Used by the advisor to pull theme-specific tag pages for
    non-tribal themed decks (Spellslinger, Tokens, Aristocrats,
    etc.). Tribal detection is separate (``detect_tribal_type``).
    """
    # Per-card matching lives in ``card_theme_slugs`` so the deck-level and
    # card-level answers cannot drift apart; this function is the counting
    # + thresholding half.
    counts: dict[str, int] = {}  # slug → count
    for _name, oracle in deck_oracles:
        for slug in card_theme_slugs(oracle):
            counts[slug] = counts.get(slug, 0) + 1
    # Filter to themes that cleared their min-count threshold.
    qualifying: list[tuple[str, int]] = []
    for _theme_name, slug, _patterns, min_count in _THEME_PATTERNS:
        count = counts.get(slug, 0)
        if count >= min_count:
            qualifying.append((slug, count))
    qualifying.sort(key=lambda kv: -kv[1])
    return [slug for slug, _ in qualifying[:3]]


def tribal_essential_lands(
    tribe: Optional[str], color_identity=None,
) -> list[str]:
    """Return the canonical tribal-utility lands for ``tribe``.

    Returns an empty list when ``tribe`` is None (deck isn't tribal).
    All lands here are colorless mana cost, so they fit any color
    identity — the manabase recommender appends them on top of the
    color-gated ABU duals / fetches / shocks / bond lands.

    ``color_identity`` (optional WUBRG-letter set/iterable) lets the
    recommender add the mono-color tribal extension list: Nykthos,
    Shrine to Nyx for any tribal deck whose CI is a single color.
    Nykthos's devotion-scaling ramp is degenerate on mono-color
    tribal but mostly dead on rainbow tribal, so it's surfaced only
    when the identity check passes. Pass None / empty / multi-color
    to get the base tribal land list unchanged.
    """
    if not tribe:
        return []
    base = list(_TRIBAL_LANDS)
    if color_identity is not None:
        identity = {
            c.upper() for c in color_identity
            if isinstance(c, str) and c.upper() in "WUBRG"
        }
        if len(identity) == 1:
            return base + list(_MONO_TRIBAL_LANDS)
    return base


def is_land(card_name: str) -> bool:
    """Catch any land — basic, dual, fetch, shock, MDFC, utility, etc.

    Manabase decisions are deliberate; the advisor's cut path uses this
    to skip lands so it never recommends pulling a $200 ABU dual
    (Savannah, 2026-05-13 Ur-Dragon audit) just because reference
    decks happened to substitute a different mana base configuration.

    Basics short-circuit through the static frozenset (no Scryfall
    round-trip). Everything else falls back to a type_line check via
    ``lookup_card``. Lookup failures return False — over-protecting
    an unknown nonland is the worse mistake.
    """
    if is_basic_land(card_name):
        return True
    try:
        card = lookup_card(card_name)
    except Exception:
        return False
    if not card:
        return False
    type_line = (card.get("type_line") or "").lower()
    return "land" in type_line


# --- Role classification --------------------------------------------------

# Each role has a list of (regex, expected_in_type_line, score) tuples.
# Highest-scoring matched role wins. Multiple roles may apply but we
# return the strongest one for category-style display.

# What a draw clause may count, 2026-12-26. The first table read only "a
# card", "two cards", "three cards", one digit, "x cards" and "cards
# equal", so Goblin Lore ("Draw four cards"), Asmodeus ("Draw seven
# cards"), Vilis ("draw that many cards") and Hydroid Krasis ("draw half
# X cards") were not draw. "an additional card" keeps its own pattern.
_DRAW_COUNT = (
    r"(?:a card|(?:two|three|four|five|six|seven|eight|nine|ten|\d+|x|half x"
    r"|that many|up to \w+) cards|cards equal)"
)
# "draw a card" that is not a card for you: a replacement or a condition
# ("If you would draw a card, ...", Laboratory Maniac, the dredge
# reminder; "Whenever you draw a card, ...", Psychosis Crawler) and the
# gift reminder ("they draw a card"). A card with a real draw clause
# beside one of these (Niv-Mizzet, Parun; Teferi's Ageless Insight) is
# still matched on that clause.
_DRAW_NOT_A_DRAW = (
    r"(?<!would )(?<!whenever you )(?<!time you )(?<!they )"
    # Somebody else's card: "target opponent may draw a card"
    # (Phelddagrif), "defending player may draw a card" (Sibilant
    # Spirit), "any number of target opponents each draw a card"
    # (Communal Brewing), "have target opponent draw a card" (Alania).
    # "you and target opponent each draw" still counts: you are one of
    # the two. "its controller may draw a card" is left as it was
    # (counted): on Selvala, Heart of the Wilds, Edric and Fecundity the
    # controller is you whenever the creature is yours. The price is Vex
    # ("That spell's controller may draw a card"), which stays counted.
    r"(?<!opponent may )(?<!opponents may )(?<!player may )"
    r"(?<!opponents each )(?<!opponent )"
)

#: The top of your library put into your hand, worded without "draw".
#: Group ``what`` is the thing put into the hand; ``selection_skips``
#: reads it to tell one card from several.
_TOP_TO_HAND = (
    r"\b(?:reveal|look at|exile) the top (?:\w+ )?cards? of your library"
    r"[^\n]{0,200}?\bputs? (?P<what>it|that card|them|those cards|one pile|the rest"
    r"|(?:up to )?\w+ of (?:them|those cards)|any number of them)"
    r"(?: and the chosen card)? into your hand"
)
#: ``what`` values that are exactly one card.
_ONE_CARD_TO_HAND = re.compile(r"^(?:it|that card|(?:up to )?(?:one|a|an) of (?:them|those cards))$")
#: The one-card wording that is many cards: a process run again at will
#: (Ad Nauseam: "You may repeat this process any number of times") and
#: "For each of those cards, put that card into your hand unless ..."
#: (Sword-Point Diplomacy).
_REPEAT_AT_WILL = re.compile(
    r"\brepeat this process any number of times\b"
    r"|\bfor each of (?:those cards|them), put that card into your hand\b")

#: Follows an "exile ... target" removal pattern and fails when the exile
#: is a flicker: the same card comes back to the battlefield, so nothing
#: was answered. Two shapes, the ones ``interaction._EXILE_QUANTIFIED_TARGET``
#: keeps out of the interaction rows: ", then return it" in the same
#: sentence (Eldrazi Displacer), and a following sentence that returns the
#: card to the battlefield ("Return that card to the battlefield ... at
#: the beginning of the next end step", Flickerwisp; "At the beginning of
#: the next end step, return that card to the battlefield", Phelia).
#: Oblivion Ring's and Fiend Hunter's return is a separate
#: leaves-the-battlefield trigger: a following sentence that starts
#: "When" is not a flicker, and those cards stay removal. A return that
#: depends on a condition ("If the gift wasn't promised, return that
#: card", Parting Gust) leaves the card in exile the other way, and stays
#: removal as well.
_NOT_A_FLICKER = (
    r"(?![^.]*\bthen return\b)"
    r"(?![^.]*\.\s+(?!when\b|if\b)[^.]*\breturn "
    r"(?:it|that card|that creature|that permanent|them|those cards|the exiled cards?)\b"
    r"[^.]*\bto the battlefield\b)"
)

#: Score of a pacifying Aura's removal reading. Above a cantrip's draw
#: (70), so Kenrith's Transformation is removal that also draws, and above
#: the mana patterns (50), so Imprisoned in the Moon is not ramp.
_PACIFY_SCORE = 75

#: "<someone or something else> has / have / gains", up to the keyword in
#: the same sentence. Not the card speaking of itself.
#: Nor a keyword taken away ("as though they didn't have hexproof",
#: Nowhere to Run).
_GRANT = (r"(?<!this creature )(?<!this permanent )(?<!this artifact )(?<!this vehicle )"
          r"(?<!didn't )(?<!don't )(?<!doesn't )"
          r"\b(?:have|has|gains?)\b[^.\n]{0,60}?\b")

_INFECT = r"(?<!lose )(?<!loses )\binfect\b"

_ROLE_PATTERNS: list[tuple[str, list[tuple[str, str | None, int]]]] = [
    # Order roughly matches priority when multiple apply.
    ("land", [
        (r"\bland\b", "land", 100),
    ]),
    ("ramp", [
        # Matches fetches and tutors-for-land in any phrasing. Once
        # "your library" + a "land" mention appear in the same clause,
        # it's a ramp/fetch effect.
        (r"search your library[^.]{0,80}\bland\b", None, 80),
        # "Search your library for a Forest card" / "Plains card" etc.
        # — Three Visits / Nature's Lore / Land Tax style. The basic
        # land type names act as "land" synonyms in the templating.
        # Live audit 2026-05-13 caught Three Visits returning "other"
        # because the original pattern required the literal word
        # "land", which Three Visits replaces with "Forest".
        (r"search your library[^.]{0,80}\b(?:forest|island|plains|swamp|mountain)\b card", None, 80),
        (r"add\s+\{[wubrgc]\}", None, 50),  # mana producers, colored or colorless
        # Natural-language mana-producer template ("Add one mana of
        # any color [in your commander's color identity]", "Add two
        # mana of any one color", "Add an amount of {C} equal to..."
        # etc.) — covers Arcane Signet, Chromatic Lantern, Coalition
        # Relic, Birds of Paradise, Mana Drain's deferred-add clause,
        # X-mana rituals like Mana Geyser, and the bulk of modern
        # colorless rocks that Scryfall templates without a literal
        # ``{X}`` symbol after "Add". Live audit follow-up 2026-05-16
        # caught Arcane Signet falling through to "other" on the
        # Krenko Goblin B4 dashboard.
        (
            r"\badd (?:one|two|three|four|five|six|seven|eight|nine|ten|"
            r"x|that much|an? amount of) mana\b",
            None, 50,
        ),
        # Same mana, other wording (2026-12-26, checked against Scryfall's
        # ramp tag): "add an additional {B}" / "add an additional one mana
        # of that color" (Crypt Ghast, Caged Sun), "Add an amount of {G}
        # equal to ..." (Karametra's Acolyte, Mana Drain: the pattern
        # above wants the word "mana" after "amount of"), "add that much
        # {R}" (Neheb, Dreadhorde Champion).
        (r"\badd an additional (?:\{[wubrgc]\}|one mana)", None, 50),
        (r"\badd (?:an amount of|x|that much) \{[wubrgc]\}", None, 50),
        # "adds", when the land is yours or every player's: Wild Growth
        # ("Whenever enchanted land is tapped for mana, its controller
        # adds an additional {G}"), Mana Flare ("Whenever a player taps a
        # land for mana, that player adds ..."). Tied to "tapped for
        # mana" so a bare "that player adds" is not read.
        (r"\btap(?:s|ped)? [^.\n]{0,40}for mana, (?:its controller|that player) adds\b",
         None, 50),
        # "Target player searches their library for a basic land card,
        # puts it onto the battlefield" (Fertilid): you may be the target.
        # "Its controller may search their library" (Path to Exile) is
        # the other player's land and is not read.
        (r"\btarget player searches their library[^.]{0,80}\bland\b", None, 80),
        (r"(?:put|return)[^.]+land card[^.]+(?:onto the battlefield|to the battlefield)", None, 80),
        (r"create a treasure token", None, 40),
        # Plural / variable Treasure production — "create two Treasure
        # tokens" (Big Score), "create X Treasure tokens" (Dockside
        # Extortionist), "create that many Treasure tokens" (Old
        # Gnawbone). Round-2 evergreen audit 2026-08-16: the singular
        # pattern above only matched "create a treasure token", so every
        # multi-Treasure producer was invisible to the ramp-role count.
        # Cards whose draw clause outranks this (Big Score's "Draw two
        # cards", score 70 > 40) still classify as draw — intended.
        (
            r"create (?:two|three|four|five|six|seven|eight|nine|ten|"
            r"x|that many|a number of) treasure tokens",
            None, 40,
        ),
        # 2026-12-31: reminder text is no longer read (see ``_role_text``),
        # so a card whose mana was visible only in a token's reminder needs
        # its own pattern: Gold, Lander, Powerstone, Heartwood and
        # Vibranium tokens (Curse of Opulence, Horizon Explorer, Dauntless
        # Scrapbot, Urza, Powerstone Prodigy), Treasure that enters
        # tapped (Gala Greeters, Magda the Hoardmaster) and "a Food token
        # or a Treasure token" (Tireless Provisioner).
        (r"\bcreates? (?:a|one|two|three|x|\d+) (?:tapped )?"
         r"(?:gold|lander|powerstone|heartwood|vibranium) tokens?\b",
         None, 40),
        (r"\bcreates? (?:a|one|two|three|x|\d+|that many) tapped treasure tokens?\b",
         None, 40),
        (r"\bfood token or a treasure token\b", None, 40),
        # ----------------------------------------------------------------
        # Owner decision 2026-12-26: extra land drops, mana doublers and
        # untappers count as ramp. Checked against
        # tests/fixtures/scryfall_owner_decision_pools_2026-12-26.json.gz.
        # ----------------------------------------------------------------
        # Extra land drops: "You may play an additional land on each of
        # your turns" (Exploration, Oracle of Mul Daya), "two additional
        # lands" (Azusa, Lost but Seeking), "up to three additional lands
        # this turn" (Summer Bloom), "X additional lands" (Nahiri's
        # Lithoforming), "any number of lands" (Fastbond). Burgeoning
        # ("put a land card from your hand onto the battlefield") was
        # already read by the land-card pattern above.
        (r"\bplay (?:an|one|two|three|x|up to \w+) additional lands?\b", None, 50),
        (r"\bplay any number of (?:additional )?lands\b", None, 50),
        # Mana doublers the "add" patterns do not read: "it produces twice
        # as much of that mana instead" (Mana Reflection), "three times as
        # much" (Nyxbloom Ancient, Virtue of Strength), "Double the amount
        # of each type of unspent mana you have" (Doubling Cube), and
        # "tapped for mana of the chosen color, its controller adds an
        # additional one mana" (Gauntlet of Power: the pattern above wants
        # "for mana," with nothing between). Zendikar Resurgent, Mirari's
        # Wake and Caged Sun were already read.
        (r"\bproduces (?:twice|three times) as much\b", None, 50),
        (r"\bdouble the amount of each type of unspent mana\b", None, 50),
        (r"\btapped for mana of the chosen color, its controller adds\b", None, 50),
        # Untappers of YOUR lands, of all your permanents, or of a land or
        # permanent you choose: "untap all lands you control" (Wilderness
        # Reclamation, Bear Umbra, Sword of Feast and Famine), "Untap all
        # permanents you control during each other player's untap step"
        # (Seedborn Muse), "Untap all nonland permanents you control"
        # (Dramatic Reversal), "Untap all Forests" (Patron of the Orochi),
        # "untap all creatures and lands" (Awakening), "{T}: Untap another
        # target permanent" (Kiora's Follower), "{T}: Untap target land"
        # (Voyaging Satyr), "Untap target Forest" (Arbor Elf), "Untap two
        # target lands" (Garruk Wildspeaker).
        #
        # NOT read, on purpose: "untap all creatures you control" and
        # "untap all attacking creatures" (Aggravated Assault, Hellkite
        # Charger: a second combat, no mana), "untap all artifacts you
        # control" (Unwinding Clock), "untap target creature", "untap
        # target artifact" (Voltaic Key), "untap enchanted creature"
        # (Pemmin's Aura, Freed from the Real: mana only on a mana
        # creature), "you may tap or untap target permanent" (Pestermite,
        # Derevi: a tempo trick first), "Untap target permanent and gain
        # control of it" (Word of Seizing), "untap up to three lands"
        # with no target (Frantic Search, Rewind: a free spell, the cost
        # paid back), and every "doesn't untap".
        (r"\buntaps? all (?:creatures and )?(?:basic )?"
         r"(?:lands|forests|islands|swamps|mountains|plains)\b"
         r"(?! (?:target|that|an|each) (?:player|opponent))", None, 50),
        (r"\buntap all (?:nonland )?permanents you control\b", None, 50),
        (r"(?<!tap or )\buntap (?:another |up to \w+ |two |three |x )?"
         r"target (?:lands?|permanents?|forest|island|swamp|mountain|plains)\b"
         r"(?! and gain control)", None, 50),
    ]),
    ("draw", [
        # YOUR draw, imperative or "you draw": see ``_DRAW_COUNT`` and
        # ``_DRAW_NOT_A_DRAW`` above the table (2026-12-26).
        (_DRAW_NOT_A_DRAW + r"\bdraw " + _DRAW_COUNT, None, 70),
        # A player you may choose, or every player, draws: Sign in Blood
        # ("Target player draws two cards"), Wheel of Fortune ("Each
        # player discards their hand, then draws seven cards"), Windfall
        # ("... then draws cards equal to ..."). The drawer and "draws"
        # sit in one sentence with no "opponent" between them. "Each
        # player who ..." (Shatter the Sky) is a condition you may not
        # meet and is left out, as are "each opponent", "target
        # opponent", "each other player", "that player" and "its
        # controller".
        (r"\b(?:target|each) player (?!who\b)(?:(?!opponent)[^.\n])*?\b(?:draws|may draw) "
         + _DRAW_COUNT, None, 70),
        # Every player's draw step, upkeep or end step, yours included:
        # Howling Mine ("At the beginning of each player's draw step,
        # ... that player draws an additional card"), Font of Mythos
        # ("two additional cards"), Seizan ("each player's upkeep, that
        # player loses 2 life and draws two cards"). A bare "that player
        # draws" is not read: after "Whenever an opponent ..." it is
        # their card, not yours.
        (r"\bat the beginning of each player's [^.\n]*?\bthat player "
         r"(?:(?!opponent)[^.\n])*?\bdraws (?:" + _DRAW_COUNT
         + r"|\w+ additional cards?)", None, 70),
        # "Draw two additional cards" / "draw an additional card" —
        # Sylvan Library / Howling Mine style. The "additional"
        # qualifier between the number and "cards" broke the literal
        # word-order pattern above; this looser one catches the
        # idiom. Live audit 2026-05-13 caught Sylvan Library
        # returning "other".
        (r"draw \w+ additional cards?", None, 70),
        (r"investigate", None, 40),
        # A Clue made without the word "investigate" (Obsessive Pursuit,
        # Nyla, Shirshu Sleuth). Not a Clue an opponent gets.
        (r"(?<!they )(?<!opponent )\bcreates? (?:a|x|one|two|three|\d+|that many) "
         r"clue tokens?\b", None, 40),
        # Plain "scry N" was here until 2026-12-31. Owner's definition:
        # scry is not card draw (Viscera Seer gains no card).
        (r"\bcantrip", None, 60),
        # Impulse draw — "Exile the top [two/three/X] card(s) of your
        # library. [Until end of turn / Until the end of your next
        # turn,] you may play ..." (Light Up the Stage, Wrenn's
        # Resolve, Prosper's end-step trigger). Round-2 evergreen audit
        # 2026-08-16: no pattern saw exile-to-play card advantage at
        # all. The window is ``[^\n]{0,60}`` — crossing the sentence
        # break but never a paragraph break — so the "exile the top"
        # clause and the "you may play/cast" permission must sit in the
        # SAME ability. Cascade reminder text can't false-positive:
        # its wording is "exile cards from the top of your library",
        # which never matches "exile the top", and its "you may cast
        # it" lives in the same reminder either way (pinned by the
        # Bloodbraid Elf fixture test).
        (
            r"exile the top (?:\w+ )?cards? of your library"
            r"[^\n]{0,60}?you may (?:play|cast)",
            None, 60,
        ),
        # Card advantage worded without "draw" (owner's definition,
        # 2026-12-31): the top of YOUR library goes to your hand. "Reveal
        # the top card of your library and put that card into your hand"
        # (Dark Confidant), "Exile the top card of your library face
        # down. Put that card into your hand at ..." (Necropotence), "Put
        # one pile into your hand" (Fact or Fiction). The top-of-library
        # clause and the hand clause sit in one ability (no line break
        # between). A library search is a tutor or a land fetch and never
        # says "the top". Scored 45, below the mana patterns and
        # single-target removal (50), so a burn spell that also digs
        # (Prophetic Bolt) stays removal.
        #
        # Owner decision 2027-01-01: card SELECTION is not draw. A match
        # of this pattern on an instant or sorcery that puts ONE card into
        # your hand (Impulse, Sleight of Hand, Demonic Consultation,
        # Tainted Pact) is skipped: see ``selection_skips``.
        (_TOP_TO_HAND, None, 45),
    ]),
    ("removal", [
        (r"destroy target", None, 70),
        # Not your own flicker ("Exile target creature you control, then
        # return it": Cloudshift, Ephemerate) and not a graveyard card
        # ("Exile target card from a graveyard": Scavenging Ooze, Cremate):
        # neither answers a permanent. Same exclusions as the "exile up
        # to one target" pattern below. "you don't control" is still read.
        # Nor a flicker of any permanent (see ``_NOT_A_FLICKER``).
        (r"exile target(?![^.]*graveyard)(?![^.]*\byou (?:control|own)\b)"
         + _NOT_A_FLICKER, None, 75),
        (r"return target (?:creature|permanent|nonland) (?:to its owner's hand|to your hand)", None, 50),
        # Toughness must go down: "target creature gets -2/-0" (Jace,
        # Vryn's Prodigy) kills nothing.
        (r"target creature gets -\d+/-[1-9]", None, 40),
        # The target is a creature, a planeswalker or "any target". Burn
        # aimed at a player ("deals 3 damage to target player or
        # planeswalker", Lava Spike; "to target opponent") removes nothing
        # from the board and is not read.
        (r"deals \d+ damage to (?:any target|target (?!player\b|opponent\b))", None, 50),
        # A number or "another" between the verb and "target"
        # (2026-12-26): "Destroy up to two target artifacts" (Force of
        # Vigor), "destroy another target creature" (Noxious Gearhulk),
        # "exile up to one target nonland permanent" (Grasp of Fate),
        # "Exile X target creatures" (Curse of the Swine).
        (r"destroy (?:up to \w+ |another |any number of |x |two |three )(?:other )?target",
         None, 70),
        # Not read: "exile up to one target ... card from a graveyard"
        # (Lara Croft) answers no permanent, and "exile another target
        # permanent you own, then return it" (Aminatou, Ghostly Flicker,
        # Displacer Kitten) is a flicker of your own card. A flicker of
        # any permanent (Flickerwisp, Eldrazi Displacer) is not read
        # either: ``_NOT_A_FLICKER``.
        (r"exile (?:up to \w+ |another |any number of |x |two |three )(?:other )?target"
         r"(?![^.]*graveyard)(?![^.]*\byou (?:control|own)\b)"
         + _NOT_A_FLICKER, None, 75),
        # X where the patterns above want digits: "deals X damage to any
        # target" (Dragon Tempest), "deals 4 damage to up to one target
        # creature" (Mjolnir), "Target creature gets -X/-X".
        (r"deals x damage to (?:any target|target (?!player\b|opponent\b))", None, 50),
        (r"deals (?:\d+|x) damage to (?:up to \w+ |another )target (?!player\b|opponent\b)",
         None, 50),
        (r"target creature gets -x/-x", None, 40),
        # Divided burn: "deals 2 damage divided as you choose among one or
        # two targets" (Fire // Ice, Forked Bolt).
        (r"deals (?:\d+|x) damage divided as you choose among [^.\n]{0,30}\btargets\b",
         None, 50),
        (r"counter target spell", None, 65),
        # Restricted counterspells — Negate ("counter target
        # noncreature spell"), Dovin's Veto, Swan Song ("counter target
        # enchantment, instant, or sorcery spell"), Spell Pierce
        # ("... noncreature spell unless its controller pays {2}").
        # Round-2 evergreen audit 2026-08-16: the pattern above
        # required "spell" IMMEDIATELY after "target", so every
        # restricted counter fell through to "other". ``[^.\n]{0,60}``
        # keeps the qualifier list inside one sentence; ``\bspell\b``
        # keeps ability counters (Stifle's "counter target activated
        # or triggered ability") out — those never say "spell".
        (r"counter target [^.\n]{0,60}?\bspell\b", None, 65),
        # Fight ("Target creature you control fights target creature
        # you don't control" — Prey Upon class) and bite ("deals damage
        # equal to its power to target creature" — Ram Through class).
        # Round-2 evergreen audit 2026-08-16: both classified "other".
        # Prey Upon's reminder text ("Each deals damage equal to its
        # power to the other.") matches neither pattern on its own —
        # "the other" is not "target creature".
        (r"fights? (?:up to \w+ )?(?:another )?target creature", None, 50),
        (r"deals damage equal to its power to target creature", None, 50),
        # Edicts — Diabolic Edict ("Target player sacrifices a
        # creature"), Soul Shatter ("Each opponent sacrifices a
        # creature or planeswalker ..."). Round-2 evergreen audit
        # 2026-08-16. Anchored on "(each|target) (opponent|player)" so
        # your-own-sacrifice costs ("Sacrifice a creature: Add
        # {C}{C}.") and aristocrats triggers ("Whenever you sacrifice
        # a creature") never match — same guard interaction.py's edict
        # pattern uses.
        (r"(?:each|target) (?:opponent|player) sacrifices? a creature", None, 65),
        # Edicts the line above does not read (2026-12-26): a number
        # ("Each player sacrifices two creatures", Liliana, Dreadhorde
        # General; "thirteen creatures", Blasphemous Edict), a qualifier
        # ("a nontoken creature", Accursed Marauder) and "each other
        # player" (Grave Pact). "all", "the" and "another" are not
        # numbers and stay out.
        (r"(?:each|target) (?:other )?(?:opponent|player) sacrifices? "
         r"(?!all\b|the\b|another\b)\w+ (?:nontoken |attacking )?creatures?\b", None, 65),
        # ----------------------------------------------------------------
        # Owner decision 2026-12-26: bounce, library tucks, -1/-1 counters
        # and pacifying Auras count as removal. Checked against
        # tests/fixtures/scryfall_owner_decision_pools_2026-12-26.json.gz.
        # ----------------------------------------------------------------
        # Bounce of a permanent that may be an opponent's: "Return target
        # nonland permanent to its owner's hand" (Chain of Vapor), "target
        # creature an opponent controls" (Reflector Mage), "target spell
        # or permanent" (Venser, Shaper Savant), "up to three target
        # creatures your opponents control to their owners' hands" (Sea
        # God's Revenge). The first pattern of this role read only "Return
        # target creature / permanent to its owner's hand" with nothing
        # between.
        #
        # NOT read: a target "you control" (Rescue, Chulane: saving your
        # own card), a "card" (a graveyard card going to hand), a spell
        # alone ("Return target spell to its owner's hand", Reprieve: no
        # permanent leaves) and a land alone (Aven Fogbringer). "you don't
        # control" does not contain "you control" and is read.
        (r"\breturn (?:up to \w+ |another )?target (?!spell to\b)"
         r"(?!(?:basic |nonsnow |nonbasic )?lands? )"
         r"(?:(?!\byou control\b|\bcards?\b)[^.\n]){1,70}?"
         r" to (?:its|their) owners?'s? hands?", None, 50),
        # Library tucks: "Put target creature on the bottom of its owner's
        # library" (Condemn says "attacking creature"), "on top of its
        # owner's library" (Temporal Spring), "into its owner's library
        # second from the top" (Oust, Commit), "just beneath the top X
        # cards" (Unexpectedly Absent), and "The owner of target permanent
        # shuffles it into their library" (Chaos Warp, Oblation). Same
        # exclusions as bounce: not your own permanent, not a graveyard
        # card (Noxious Revival), not a land alone (Uproot).
        (r"\bput (?:up to \w+ )?target (?!(?:basic |nonbasic )?lands? )"
         r"(?:(?!\byou control\b|\bcards?\b)[^.\n]){1,70}?"
         r" (?:on (?:the )?(?:top|bottom) of|into) its owner's library", None, 50),
        (r"\bowner of target (?:(?!\byou control\b)[^.\n]){0,40}?\bpermanent "
         r"(?:shuffles it into|puts it on)", None, 50),
        # -1/-1 counters on a creature you choose: "put a -1/-1 counter on
        # target creature" (Contagion Clasp), "three -1/-1 counters on
        # target creature" (Skinrender), "on up to one target creature"
        # (Yawgmoth, Thran Physician). Not "target creature you control"
        # and not "on this creature" (Devoted Druid: a cost).
        (r"\bputs? (?:an?|one|two|three|four|five|x|\d+) -1/-1 counters? on "
         r"(?:each of )?(?:up to \w+ |another )?(?:other )?target creatures?\b"
         r"(?! you control)", None, 50),
        # Pacifying Auras, read on Aura cards only: "Enchanted creature
        # can't attack or block" (Pacifism, Arrest, Faith's Fetters),
        # "loses all abilities" (Kenrith's Transformation, Lignify,
        # Darksteel Mutation: "loses all other abilities"), "loses all
        # other card types and abilities" (Imprisoned in the Moon) and
        # "Enchanted permanent is a colorless Forest land" (Song of the
        # Dryads). Also "Enchanted creature is a Spirit and can't attack
        # or block" (Fog on the Barrow-Downs) and "Enchanted artifact
        # can't attack or block, and its activated abilities can't be
        # activated" (Stasis Cocoon). Not "can't attack or block unless
        # ..." and not an Aura that says "Enchant creature you control".
        #
        # NOT read: "can't attack" alone or "can't attack you" (Vow of
        # Duty: it still blocks, or still attacks the others), "doesn't
        # untap" (Claustrophobia), and the same words off an Aura (Oko,
        # Thief of Crowns; Humility; Dress Down).
        (r"^(?![\s\S]*enchant (?:creature|permanent) you control)[\s\S]*?"
         r"\benchanted (?:creature|permanent|artifact)\b[^.\n]{0,40}? can't attack or block\b"
         r"(?! unless)",
         "aura", _PACIFY_SCORE),
        (r"^(?![\s\S]*enchant (?:creature|permanent) you control)[\s\S]*?"
         r"\benchanted (?:creature|permanent)\b[^.\n]*\bloses all (?:other )?"
         r"(?:abilities|card types)", "aura", _PACIFY_SCORE),
        (r"\benchanted (?:creature|permanent) is a colorless [^.\n]*\bland\b",
         "aura", _PACIFY_SCORE),
        # A permanent phased out for as long as this one stays: "target
        # creature phases out until this enchantment leaves the
        # battlefield" (Oubliette). Phasing your own cards out for a turn
        # is protection and is read there.
        (r"\btarget (?:(?!\byou control\b)[^.\n]){0,40}?\bphases out until\b[^.\n]*"
         r"\bleaves the battlefield", None, 60),
    ]),
    ("wipe", [
        (r"destroy all (?:creatures|nonland|nonland permanents|permanents)", None, 90),
        # "Destroy all <type> creatures" — Crux of Fate's real
        # Scryfall oracle reads "Destroy all Dragon creatures" /
        # "Destroy all non-Dragon creatures" (typed all-sweep, not
        # the "each" idiom). Live-browser audit 2026-05-13 caught
        # this: the dashboard reported wipe=0 on the Ur-Dragon deck
        # despite Crux of Fate being present. ``\S+`` covers
        # "Dragon" + "non-Dragon" + any hyphenated subtype.
        (r"destroy all \S+ creatures", None, 90),
        (r"exile all (?:creatures|permanents)", None, 90),
        # Never lands: "Return all lands to their owners' hands" (Sunder)
        # and "Return all Islands" (Omen of Fire) are land denial.
        (r"return all (?!(?:lands|plains|islands|swamps|mountains|forests)\b).* "
         r"to (?:its|their) owners' hands", None, 80),
        # Each creature, with or without the players ("to each creature
        # and each player", "to each player and each creature"). Damage to
        # players alone ("deals 4 damage to each player", Flame Rift)
        # clears no board and is not a wipe.
        (r"deals \d+ damage to each (?:creature|player and each (?:\w+ )?creature)", None, 75),
        # X-damage sweeps — Earthquake ("deals X damage to each
        # creature without flying and each player") / Chain Reaction
        # class. Round-2 evergreen audit 2026-08-16: the digit pattern
        # above requires literal digits, so every X-wipe classified
        # "other". Oracle text arrives lowercased, so the X is a
        # literal "x". Targeted X burn ("deals X damage to target
        # creature") stays out — the pattern is anchored on "to each".
        (r"deals x damage to each (?:creature|player and each (?:\w+ )?creature)", None, 75),
        # "deals damage equal to ... to each ... creature" — Widespread
        # Brutality class (the Army "deals damage equal to its power to
        # each non-Army creature"). Same-sentence window mirrors the
        # restricted-counterspell discipline; the trailing ``creature``
        # anchor keeps "to each opponent" finisher text (Torment of
        # Hailfire class) in the finisher bucket where it already
        # lives.
        (r"deals damage equal to [^.\n]{0,60}to each [^.\n]{0,25}creature", None, 75),
        # "Destroy each <typed> creature" / "destroy each <subtype>" —
        # In Garruk's Wake, Dusk // Dawn, etc. The "each <typed>"
        # idiom is modern templating for board-scoped removal.
        # Score above single-target removal (70-75) but at the same
        # tier as the "destroy all" wipe.
        (r"destroy each (?!land\b)(?:creature|non-?\w+ creature|\w+)", None, 90),
        # Permanents only: "Exile each opponent's graveyard" (Soul-Guide
        # Lantern) is graveyard hate, not a wipe.
        # Nor cards: "they exile each card they find" (Opposition Agent).
        (r"exile each (?![\w']+ graveyards?\b)(?!(?:nonland )?cards?\b)(?!land\b)"
         r"(?:creature|non-?\w+ creature|\w+)", None, 90),
        # Overload bounce wipes — Cyclonic Rift et al. Scryfall's
        # real oracle text puts the overload paragraph AFTER a
        # newline (``\n``) following the target clause, so the
        # regex must cross newlines. Using ``[\s\S]*`` (any char
        # incl. newline) instead of ``.*``, which Python's
        # ``re.search`` doesn't cross-line by default.
        #
        # Live-browser audit 2026-05-13 caught the original miss:
        # ``classify_role_extended('Cyclonic Rift oracle text')``
        # returned ``"other"`` because the test fixtures had
        # synthesized the oracle on one line. The real Scryfall
        # text reads:
        #   "Return target nonland permanent you don't control to
        #    its owner's hand.\nOverload {6}{U} (...)"
        #
        # Order matters: the target clause comes BEFORE the
        # overload paragraph in printed templating, so the regex
        # threads target-clause → overload-mention.
        (r"return target[\s\S]*?to (?:its|their) owner(?:'s|s')? hands?[\s\S]*overload\s*\{", None, 85),
        (r"destroy target (?:creature|permanent|artifact|enchantment)[\s\S]*overload\s*\{", None, 85),
        (r"exile target (?:creature|permanent|artifact|enchantment)[\s\S]*overload\s*\{", None, 85),
        # Symmetric: when the overload appears earlier (unlikely
        # but possible in re-formatted oracle text), still catch it.
        (r"return each[\s\S]*?(?:you don't control|nonland permanent)[\s\S]*?to (?:its|their) owner(?:'s|s')? hands?", None, 85),
        # -X/-X mass-shrink wipes — Toxic Deluge, Crippling Fear,
        # Languish (which uses literal -2/-2 and is already covered
        # by the digit form). The "all creatures get -X/-X" template
        # is the modern catch-all. Pattern allows digits OR variables
        # so it matches both "all creatures get -2/-2" (Languish) and
        # "all creatures get -X/-X" (Toxic Deluge).
        # Live audit 2026-05-13 caught Toxic Deluge returning "other".
        (r"all creatures get -[\dxn]+/-[\dxn]+", None, 80),
        # The same shrink said of "each creature" or with a qualifier
        # (2026-12-26): "each creature gets -X/-X" (The Meathook
        # Massacre), "each other creature gets -1/-1" (Massacre Girl),
        # "Each non-Vampire creature gets -X/-X" (Olivia's Wrath), "all
        # other creatures get -2/-2" (Demon of Dark Schemes), "all
        # non-Zombie creatures get -1/-1" (Noxious Ghoul). One-sided
        # shrinks ("creatures your opponents control get -2/-2") are not
        # read here.
        (r"each (?:other )?(?:non-?\w+ )?creature gets -[\dxn]+/-[\dxn]+", None, 80),
        (r"all (?:other |non-?\w+ )creatures get -[\dxn]+/-[\dxn]+", None, 80),
        # "to each other creature" (Raging Swordtooth), "to each
        # non-Dragon creature" (Desolation of Smaug), "to each
        # nonartifact creature" (Delete): the damage patterns above stop
        # at "each creature".
        (r"deals (?:\d+|x) damage to each (?:other |non-?\w+ )creature", None, 75),
        # ----------------------------------------------------------------
        # Owner decision 2026-12-26: one-sided wipes, -1/-1 counters on
        # each creature and mass removal of artifacts and enchantments
        # count as board wipes. Checked against
        # tests/fixtures/scryfall_owner_decision_pools_2026-12-26.json.gz.
        # ----------------------------------------------------------------
        # One-sided. Plague Wind and In Garruk's Wake ("Destroy all
        # creatures you don't control"), Ruinous Ultimatum ("Destroy all
        # nonland permanents your opponents control") and Cyclonic Rift's
        # overload were already read by the patterns above. Added: the
        # one-sided shrink of two or more, or X ("creatures your opponents
        # control get -2/-2", Massacre Wurm, Elesh Norn, Grand Cenobite).
        #
        # NOT read: "-1/-1" one-sided (Cower in Fear, Ethereal Absolution:
        # it kills tokens and little else), any "-N/-0" (Hysterical
        # Blindness: no creature dies) and "Creatures of the chosen type
        # your opponents control" (Plague Engineer).
        (r"\bcreatures your opponents control get -[\dx]+/-(?:[2-9]|\d\d|x)", None, 80),
        # One-sided mass bounce and exile the older patterns miss on
        # wording: "Return all nonland permanents target player controls
        # to their owner's hand" (River's Rebuke: "owner's", singular),
        # "Return all attacking creatures to their owner's hand"
        # (Aetherize), "return each creature your opponents control with
        # toughness X or less to its owner's hand" (Scourge of Fleets),
        # "Return to their owners' hands all creatures ..." (Engulf the
        # Shore), "Exile all attacking creatures target player controls"
        # (Settle the Wreckage).
        (r"\breturn all (?:(?!\byou control\b|\bcards?\b)[^.\n]){1,80}?"
         r" to their owner's hand", None, 80),
        (r"\breturn each (?:(?!\bcards?\b)[^.\n]){0,40}?your opponents control"
         r"[^.\n]{0,60}? to its owner's hand", None, 80),
        (r"\breturn to their owners' hands all creatures\b", None, 80),
        (r"\bexile all attacking creatures\b", None, 90),
        # -1/-1 counters on each creature: "Put X -1/-1 counters on each
        # creature" (Black Sun's Zenith), "on each other creature"
        # (Carnifex Demon), "on each nonblack creature" (Midnight
        # Banshee), "on each creature your opponents control" (Archfiend
        # of Ifnir), "on each creature target player controls" (Contagion
        # Engine). Not "each creature you control" (a cost to you).
        (r"\bputs? (?:an?|one|two|three|x|\d+) -1/-1 counters? on each "
         r"(?:other )?(?:non-?\w+ )?creature\b(?! you control)(?! with a -1/-1)",
         None, 80),
        # Mass removal of artifacts and enchantments: "Destroy all
        # artifacts" (Shatterstorm), "Destroy all enchantments"
        # (Tranquility), "Destroy all artifacts and enchantments" (Bane of
        # Progress), "all artifacts you don't control" (Anzrag's Rampage),
        # and the same with "exile". "Destroy all lands" (Armageddon) is
        # mass land denial, which ``bracket_card_rules`` handles, and is never a
        # wipe here.
        (r"\b(?:destroy|exile) all (?:artifacts|enchantments)\b", None, 80),
        # All creatures to their owners' libraries: Terminus, Hallowed
        # Burial ("Put all creatures on the bottom of their owners'
        # libraries").
        (r"\bput all creatures on the (?:top|bottom) of their owners' libraries",
         None, 80),
        # 2026-12-31, wipes worded as "keep some, lose the rest": "destroy
        # the rest" (Duneblast, Divine Reckoning), "sacrifices all other
        # creatures" (Slaughter the Strong), "each player ... sacrifices
        # the rest" (Tragic Arrogance, Cataclysm), "Each player sacrifices
        # all creatures they control" (Living Death), "Each creature deals
        # damage to itself equal to its power" (Wave of Reckoning). Never
        # your own board alone ("you control": Hellcarver Demon) and never
        # lands alone (Natural Balance, Limited Resources). Not a
        # planeswalker's last ability either ("-9: Each opponent chooses
        # ... and sacrifices the rest", Liliana, Dreadhorde General, who
        # draws cards every turn until then).
        (r"destroy the rest", None, 90),
        (r"sacrifices? all other (?:\w+ )?(?:creatures|permanents)\b(?! you control)",
         None, 90),
        (r"(?:each (?:player|opponent)|then) sacrifices all creatures\b(?! you control)",
         None, 90),
        (r"(?<!\d: )(?:each|that) (?:player|opponent)[^\n]{0,120}?\b(?:creatures?"
         r"|(?<!nonland )permanents?)\b[^\n]{0,120}?sacrifices? the rest", None, 90),
        (r"each creature deals damage to itself", None, 90),
        # Every creature phased out for as long as this stays (Out of Time).
        (r"\ball creatures, then those creatures phase out until\b", None, 90),
    ]),
    ("protection", [
        # 2026-12-31: a GRANT, not the card's own keyword line. Darksteel
        # Colossus ("Indestructible") and Progenitus ("Protection from
        # everything") protect nothing but themselves, the same reading
        # ward has had below since 2026-08-16. "Equipped creature has
        # hexproof and haste" (Swiftfoot Boots), "Permanents you control
        # gain hexproof and indestructible" (Heroic Intervention), "you
        # gain protection from everything" (Teferi's Protection), "Other
        # permanents you control have indestructible" (Avacyn). Not "This
        # creature has/gains ..." (a creature protecting itself).
        (_GRANT + r"hexproof", None, 50),
        (_GRANT + r"indestructible", None, 50),
        (_GRANT + r"protection from", None, 60),
        (_GRANT + r"shroud", None, 50),
        # An indestructible counter given to something else; "Put an
        # indestructible counter on Mondrak" (its own name) is the card
        # protecting itself.
        (r"\bputs? (?:a|an|one|two|x|\d+) indestructible counters? on "
         r"(?:target|each|up to|another|any)\b", None, 50),
        (r"can't be the target of", None, 50),
        # Ward, but only where the card GRANTS it — "equipped creature
        # has ward {2}", "creatures you control gain ward {1}".
        #
        # Round-2 evergreen audit 2026-08-16 added ward (the keyword
        # postdates the original table); the first cut matched the bare
        # keyword, which swept in every creature that merely HAS ward
        # (Miirym, Phyrexian Fleshgorger). That is the wrong reading for
        # THIS taxonomy: the ``protection`` role feeds a ROLE_TARGETS
        # quota that exists to ensure a deck can protect its commander
        # and key permanents. A Dragon with ward {2} protects nothing
        # but itself, and counting it would satisfy the quota with
        # bodies — suppressing the advisor's genuine protection
        # recommendations (Swiftfoot Boots and friends). Intrinsic ward
        # is resilience on a threat; granted ward is a protection slot.
        #
        # The cost marker (``{`` or em-dash) is still required after the
        # keyword, so card-name mentions ("Ward of Bones") never match,
        # and ``\b``-anchoring blocks "toward"/"reward".
        (r"(?:have|has|gains?)\s+ward\s*(?:\{|—)", None, 50),
        # Phasing — "phases out" / "phase out" (Teferi's Protection,
        # Slip Out the Back, Guardian of Faith). Round-2 review 2026-08-20
        # (R2-P11): the 2026-08-16 evergreen sweep added ward but not the
        # two protection families printed since: phasing and shield
        # counters. A phased-out permanent is treated as though it doesn't
        # exist, which is the strongest form of "answer the removal spell
        # on the stack" the game has — functionally the hexproof/
        # indestructible slot, and decks leaning on it were reading as
        # protection-deficient and being offered redundant
        # Swiftfoot-Boots-class adds against a full quota.
        #
        # ``phases?`` covers both the singular ("target creature you
        # control phases out") and the plural-subject form ("all
        # permanents you control phase out"). ``\b`` on both sides keeps
        # it off "phase" as a noun in unrelated text.
        # Not "phases out until this leaves the battlefield" (Oubliette:
        # removal) and not a permanent you do not control.
        (r"(?<!\bhe )(?<!\bshe )\bphases? out\b"
         r"(?! until\b[^.\n]*\bleaves the battlefield)", None, 50),
        # Shield counters — the DMU-era damage/destruction shield.
        # Deliberately the ``put ... on`` (GRANTING) form only, for the
        # same reason intrinsic ward is excluded above: a creature that
        # merely "enters with a shield counter on it" protects nothing
        # but itself and would satisfy the ROLE_TARGETS protection quota
        # with a body. The "enters with N shield counters" templating
        # uses no "put", so that form falls through to threat as intended.
        (r"\bputs? (?:a|an|one|two|three|four|x|\d+) shield counters? on\b",
         None, 50),
    ]),
    ("tutor", [
        (r"search your library for a (?:card|creature|artifact|enchantment|instant|sorcery|planeswalker|legendary)", None, 80),
        # "Search your library for an instant or sorcery card" —
        # Mystical Tutor style, where the type list is OR'd. Generic
        # version: "an? <type-word>(?: or <type-word>)* card". Live
        # audit 2026-05-13 caught Mystical Tutor returning "other".
        (r"search your library for an? (?:creature|artifact|enchantment|instant|sorcery|planeswalker|legendary|\w+)(?: or (?:creature|artifact|enchantment|instant|sorcery|planeswalker|legendary|\w+))+\s+card", None, 80),
        # 2026-12-31: a colour or other qualifier before the type, and
        # types the list above lacks: "a green creature card" (Green
        # Sun's Zenith, Natural Order), "an Equipment card" (Stoneforge
        # Mystic), "an Aura card". Never a land: no word between "for"
        # and "card" may be "land", "basic" or a basic land type, so
        # Cultivate, Rampant Growth and Nature's Lore stay ramp. Scored
        # 65, below a real draw (70) and "destroy target" (70): a
        # planeswalker whose last ability searches (Kaito Shizuki) keeps
        # the role of what it does every turn.
        (r"search your library for (?:an?|up to \w+) "
         r"(?:(?!(?:basic|land|lands|snow|forest|island|plains|swamp|mountain"
         r"|desert|gate|cave|locus|town)\b)"
         r"[\w'-]+,? (?:and/or |or )?){1,5}?cards?\b", None, 65),
        # Transmute and transfigure, whose search is in reminder text.
        # 45: below bounce (50) and a counterspell (65), so Muddle the
        # Mixture stays a counterspell and Dimir House Guard is a tutor.
        (r"\b(?:transmute|transfigure) \{", None, 45),
    ]),
    ("finisher", [
        (r"each opponent loses \d+ life", None, 60),
        (r"target opponent loses the game", None, 95),
        (r"each opponent's life total becomes", None, 70),
        (r"deals damage equal to .* to each opponent", None, 60),
        # The card's own or a granted infect; not "lose infect" (Melira).
        (_INFECT, None, 40),
    ]),
]

# Precompiled mirror of ``_ROLE_PATTERNS`` for the classify_role hot loop.
# The raw-string table above stays public: ``interaction.py`` imports it to
# derive its wipe patterns from the pattern STRINGS, so the strings remain
# the contract and this is purely the compiled view. Compiling here (like
# ``_LAND_PAYOFF_PATTERNS`` / ``_WIN_CONDITION_PATTERNS`` below already do)
# skips ~42 trips through ``re._compile``'s cache per classified card.
_ROLE_PATTERNS_COMPILED: list[
    tuple[str, list[tuple[re.Pattern[str], str | None, int]]]
] = [
    (role, [(re.compile(pattern), type_req, score)
            for pattern, type_req, score in patterns])
    for role, patterns in _ROLE_PATTERNS
]

#: How each of the owner's "also removal" patterns starts (bounce, library
#: tuck, -1/-1 counters, a permanent phased out for good). ``interaction``
#: reads the same patterns for its creature and artifact/enchantment rows
#: (``PERMANENT_ANSWER_PATTERNS``), so the role count and the coverage
#: matrix cannot disagree about Boomerang or Condemn.
_PERMANENT_ANSWER_PREFIXES: tuple[str, ...] = (
    r"\breturn (?:up to \w+ |another )?target (?!spell to\b)",
    r"\bput (?:up to \w+ )?target (?!(?:basic |nonbasic )?lands? )",
    r"\bowner of target ",
    r"\bputs? (?:an?|one|two|three|four|five|x|\d+) -1/-1 counters? on (?:each of )?",
    r"\btarget (?:(?!\byou control\b)[^.\n]){0,40}?\bphases out until",
)

#: ``(compiled pattern, type-line word it needs or None)``: bounce, tucks,
#: -1/-1 counters, phase-out removal and the pacifying Auras.
PERMANENT_ANSWER_PATTERNS: tuple[tuple[re.Pattern[str], Optional[str]], ...] = tuple(
    (pattern, type_req)
    for role, patterns in _ROLE_PATTERNS_COMPILED if role == "removal"
    for pattern, type_req, _score in patterns
    if type_req == "aura" or pattern.pattern.startswith(_PERMANENT_ANSWER_PREFIXES)
)
assert all(any(p.pattern.startswith(prefix) for p, _t in PERMANENT_ANSWER_PATTERNS)
           for prefix in _PERMANENT_ANSWER_PREFIXES), "a removal pattern was reworded"

_PACIFYING_AURA_COMPILED: tuple[re.Pattern[str], ...] = tuple(
    pattern
    for role, patterns in _ROLE_PATTERNS_COMPILED if role == "removal"
    for pattern, type_req, _score in patterns
    if type_req == "aura"
)

# Owner decision 2026-12-26: looting is not card draw. Only a card that
# nets at least one extra card counts as draw. The draw patterns that
# read a number of cards drawn ("draw two cards", "target player draws",
# "draws an additional card") are skipped for a card ``looting`` reads
# as looting (Faithless Looting, Careful Study, Dack Fayden). The other
# draw patterns (investigate, scry, impulse draw) are not a draw plus a
# discard and are left alone. ONE definition: ``classify_role`` below
# and ``swap_process_guards.role_tags`` both ask ``looting_skips``, and
# ``build_shape`` reports the cards it left out.
_CARD_DRAW_PATTERNS: frozenset[str] = frozenset(
    pattern
    for role, patterns in _ROLE_PATTERNS if role == "draw"
    for pattern, _type_req, _score in patterns
    if "draw" in pattern
)


def looting_skips(role: str, pattern: "re.Pattern[str]", oracle_text: str,
                  type_line: str) -> bool:
    """True when ``pattern`` is a card-draw pattern and the card is
    looting, so the match must not count as draw."""
    if role != "draw" or pattern.pattern not in _CARD_DRAW_PATTERNS:
        return False
    from .looting import is_looting
    return is_looting(oracle_text or "", type_line or "")


_TOP_TO_HAND_COMPILED = re.compile(_TOP_TO_HAND)


def is_card_selection(oracle_text: str, type_line: str) -> bool:
    """True when the card's only "top of the library to your hand" effect
    is card selection, not card advantage (owner decision 2027-01-01).

    Selection: an instant or sorcery that looks at, reveals or exiles
    cards from the top of your library and puts ONE of them into your
    hand. The spell is spent and one card replaces it, so nothing is
    gained: Impulse, Sleight of Hand, Anticipate, and the named-card digs
    Demonic Consultation and Tainted Pact.

    Still card advantage, and not selection: more than one card for the
    spell (Fact or Fiction's pile, Dig Through Time's two), a process the
    player may repeat at will (Ad Nauseam), and the same effect on a
    permanent, which repeats or leaves a body behind (Dark Confidant,
    Necropotence, Coiling Oracle). A spell that literally draws (Ponder,
    Brainstorm) is read by the draw patterns and is not asked here."""
    front = front_types(type_line)
    if "instant" not in front and "sorcery" not in front:
        return False
    text = _role_text(oracle_text, type_line)
    match = _TOP_TO_HAND_COMPILED.search(text)
    if not match or not _ONE_CARD_TO_HAND.match(match.group("what")):
        return False
    return not _REPEAT_AT_WILL.search(text)


def selection_skips(role: str, pattern: "re.Pattern[str]", oracle_text: str,
                    type_line: str) -> bool:
    """True when ``pattern`` is the top-of-library-to-hand pattern and the
    card is card selection, so the match must not count as draw."""
    if role != "draw" or pattern.pattern != _TOP_TO_HAND:
        return False
    return is_card_selection(oracle_text, type_line)


def looting_left_out(oracle_text: str, type_line: str) -> bool:
    """True when a card-draw pattern matches the card and it is not
    counted as draw because the card is looting (what ``build_shape``
    reports beside the draw count)."""
    text = _role_text(oracle_text, type_line)
    types = (type_line or "").lower()
    if "land" in types.split("//")[0]:
        return False        # a land is tagged land only (Geier Reach Sanitarium)
    for role, patterns in _ROLE_PATTERNS_COMPILED:
        if role != "draw":
            continue
        for pattern, type_req, _score in patterns:
            if (pattern.pattern in _CARD_DRAW_PATTERNS
                    and (not type_req or type_req in types) and pattern.search(text)):
                return looting_skips(role, pattern, oracle_text, type_line)
    return False


# --- Extended taxonomy (land_payoff / win_condition) ----------------------
#
# Two role buckets that the base ``classify_role`` taxonomy doesn't
# cover. They were originally defined in ``deck_dashboard`` because the
# UI's Categories panel surfaces them, but the advisor also wants to
# tag recommendations consistently — when the dashboard reports
# "win_condition=1" the advisor's evidence pill on the same card
# should read "win_condition", not the base ``finisher`` it would
# otherwise return. ``classify_role_extended`` (below) is the
# canonical entry point both callers should use; ``deck_dashboard``
# re-exports for backward compat with existing test imports.

_LAND_PAYOFF_PATTERNS = [
    re.compile(r"whenever a land enters", re.IGNORECASE),
    re.compile(r"whenever .*land .* enters", re.IGNORECASE),
    re.compile(r"landfall", re.IGNORECASE),
    re.compile(r"for each land you control", re.IGNORECASE),
    re.compile(r"whenever you play a land", re.IGNORECASE),
]

_WIN_CONDITION_PATTERNS = [
    re.compile(r"target opponent loses the game", re.IGNORECASE),
    # "You win the game" — Coalition Victory, Approach of the
    # Second Sun (second cast), Test of Endurance, Felidar
    # Sovereign, etc. Live-browser audit 2026-05-13 caught the
    # original miss: Coalition Victory was returning "other" for
    # the Ur-Dragon deck despite being listed as a Game Changer.
    re.compile(r"you win the game", re.IGNORECASE),
    re.compile(r"each opponent loses \d+ life", re.IGNORECASE),
    re.compile(r"deals damage equal to .* to each opponent", re.IGNORECASE),
    re.compile(r"each opponent's life total becomes", re.IGNORECASE),
    re.compile(_INFECT, re.IGNORECASE),
    # Not "You can't get poison counters" (Melira, Sylvok Outcast).
    re.compile(r"(?<!can't get )poison counter", re.IGNORECASE),
    # Toxic, whose poison counters are in reminder text.
    re.compile(r"\b(?:toxic|poisonous) \d", re.IGNORECASE),
    # Big-trample finishers — Craterhoof Behemoth, Pathbreaker
    # Ibex, Overwhelming Stampede, End-Raze Forerunners. Two
    # orderings: "get +N/+N and gain trample" OR "gain trample
    # and get +N/+N". Live audit 2026-05-13 caught Craterhoof
    # returning "threat" because its actual oracle says "gain
    # trample and get +X/+X" — opposite order from the original
    # pattern. The ``[\dxn]`` character class accepts both
    # literal-digit pumps and X-based pumps.
    re.compile(
        r"creatures you control "
        r"(?:get \+[\dxn]+/\+[\dxn]+ and gain trample"
        r"|gain trample and get \+[\dxn]+/\+[\dxn]+)",
        re.IGNORECASE,
    ),
    re.compile(r"craterhoof", re.IGNORECASE),
]


def front_types(type_line: str) -> str:
    """Front-face type line, lowercased. A card is a land when its FRONT
    face is one: "Sorcery // Land" (Sea Gate Restoration, a spell you may
    play as a land) and "Enchantment // Land" (Growing Rites of Itlimoc,
    which enters as an enchantment) keep the role their front face has."""
    return (type_line or "").split("//", 1)[0].lower()


def _role_text(oracle_text: str, type_line: str) -> str:
    """Lowercased oracle text the role patterns read. When the back face
    is a land and the front is not, only the front face's text is read
    (faces joined by a ``//`` line, the capture lane's shape): the back
    of Emeria's Call says "{T}: Add {W}", which is a land's text, not a
    reason to call the spell ramp.

    Reminder text is removed (2026-12-31, ``card_text.strip_reminder``):
    it explains a keyword and is not an effect of the card. Connive's
    "(Draw a card, then discard a card ...)" made Ledger Shredder card
    draw, extort's made Crypt Ghast a finisher and a landcycling
    reminder made a draw spell ramp. Where a card's role was visible only
    in reminder text (a Treasure, Gold, Lander or Clue token; transmute;
    toxic) the role table has a pattern for the words outside it."""
    text = strip_reminder(oracle_text or "").lower()
    front, _sep, back = (type_line or "").lower().partition("//")
    if "land" in back and "land" not in front:
        text = re.split(r"\n//\n", text, maxsplit=1)[0]
    return text


#: A mana ability an artifact taps for, on its own line: "{T}: Add {C}."
#: (Mind Stone), "{1}, {T}: Add {U}{B}." (a Signet). Not a sacrifice for
#: mana (Lotus Petal: the ramp patterns read that one) and not a mana
#: ability the card gives a token, which sits inside quotes mid-line.
_TAP_FOR_MANA_LINE = re.compile(r"(?m)^(?:\{[^}]+\}, )*\{t\}: add\b")


def _draws_only_by_sacrificing_itself(text: str) -> bool:
    """True when every line of ``text`` (lower case) that draws a card is
    an activated ability whose cost sacrifices the card itself, as on
    Mind Stone: "{1}, {T}, Sacrifice this artifact: Draw a card."."""
    draw_lines = [ln for ln in text.split("\n") if "draw" in ln]
    if not draw_lines:
        return False
    for line in draw_lines:
        cost, sep, effect = line.partition(":")
        if not sep or "draw" not in effect or not _SACRIFICES_ITSELF.search(cost):
            return False
    return True


#: "Sacrifice this artifact" / "Sacrifice Mind Stone" in a cost. Not
#: "Sacrifice a creature" or "Sacrifice another artifact": a rock that
#: draws by sacrificing something else keeps drawing, and is draw.
_SACRIFICES_ITSELF = re.compile(
    r"\bsacrifice (?!an? |another |one |two |three |x |\d)")


def _is_self_sacrifice_rock(text: str, type_line: str) -> bool:
    """A mana artifact whose every draw sacrifices it (Mind Stone,
    Commander's Sphere, Hedron Archive): ramp only, in the single role
    and in the multi-tag view. ``text`` is ``_role_text``'s."""
    return ("artifact" in front_types(type_line)
            and bool(_TAP_FOR_MANA_LINE.search(text))
            and _draws_only_by_sacrificing_itself(text))


def _is_pacifying_aura(text: str, types: str) -> bool:
    """An Aura that neutralises the permanent it enchants (Pacifism,
    Darksteel Mutation, Imprisoned in the Moon). What such an Aura gives
    the enchanted permanent is part of the removal, not a role of the
    card: Imprisoned in the Moon's "{T}: Add {C}" is not ramp and
    Darksteel Mutation's indestructible is not protection."""
    if "aura" not in types:
        return False
    return any(p.search(text) for p in _PACIFYING_AURA_COMPILED)


def _role_skipped(role: str, pattern: "re.Pattern[str]", oracle_text: str,
                  type_line: str, *, pacifier: bool) -> bool:
    """A matched pattern that must not count for ``role`` on this card.
    ONE rule for ``classify_role`` and ``strong_roles``."""
    if pacifier and role in ("ramp", "protection"):
        return True
    return (looting_skips(role, pattern, oracle_text, type_line)
            or selection_skips(role, pattern, oracle_text, type_line))


def strong_roles(oracle_text: str, type_line: str = "", *,
                 min_score: int = 50,
                 roles: tuple[str, ...] = ("ramp", "draw", "removal", "wipe",
                                           "protection")) -> set[str]:
    """Every role in ``roles`` the card matches with a pattern of at
    least ``min_score``: the multi-tag view ``swap_process_guards.role_tags``
    builds on. Same text and same exceptions as ``classify_role``
    (reminder text removed, looting is not draw, a pacifying Aura is not
    ramp or protection, a mana rock that draws only by sacrificing itself
    is not draw)."""
    text = _role_text(oracle_text, type_line)
    types = (type_line or "").lower()
    if "land" in front_types(type_line):
        return set()
    pacifier = _is_pacifying_aura(text, types)
    out: set[str] = set()
    for role, patterns in _ROLE_PATTERNS_COMPILED:
        if role not in roles:
            continue
        for pattern, type_req, score in patterns:
            if score < min_score or (type_req and type_req not in types):
                continue
            if pattern.search(text) and not _role_skipped(
                    role, pattern, oracle_text, type_line, pacifier=pacifier):
                out.add(role)
                break
    if "draw" in out and _is_self_sacrifice_rock(text, type_line):
        out.discard("draw")
    return out


def classify_role_extended(oracle_text: str, type_line: str = "") -> str:
    """Expanded role taxonomy. Tries the new (UI-relevant) categories
    first; falls back to the base ``classify_role`` taxonomy.

    Returns one of: ``land_payoff``, ``win_condition``, or whatever
    ``classify_role`` returns (ramp / draw / removal / wipe /
    protection / tutor / finisher / threat / land / other).

    This is the canonical role classifier — both the dashboard's
    Categories panel and the advisor's per-recommendation role tag
    should route through here so the two surfaces never disagree
    about what bucket a card belongs in.
    """
    # Lands take priority over the oracle-text payoff/wincon patterns: a land
    # whose text mentions landfall / "whenever a land enters" / "for each land
    # you control" (creature-lands, Field of the Dead, etc.) must classify as a
    # land, not land_payoff/win_condition. Defer to classify_role, which
    # short-circuits on the type line, before pattern-matching oracle text.
    if "land" in front_types(type_line):
        return classify_role(oracle_text, type_line)
    text = _role_text(oracle_text, type_line)
    if any(p.search(text) for p in _LAND_PAYOFF_PATTERNS):
        return "land_payoff"
    if any(p.search(text) for p in _WIN_CONDITION_PATTERNS):
        return "win_condition"
    return classify_role(oracle_text, type_line)


def classify_role(oracle_text: str, type_line: str = "") -> str:
    """Return the strongest-matching role for a card given its oracle text +
    type line. Returns ``"other"`` if nothing matches.

    The role taxonomy is intentionally coarse — granular enough to group
    advisor recommendations, not so fine that it becomes a card-text
    interpreter."""
    text = _role_text(oracle_text, type_line)
    types = (type_line or "").lower()

    # Land takes priority: a card whose FRONT face is a land is a land.
    if "land" in front_types(type_line):
        # Distinguish ramp lands (fetches, MDFC ramp, etc.) from generic mana lands
        if "search your library" in text:
            return "ramp"
        return "land"

    # Creature with no other strong signal — call it a threat.
    has_creature_type = "creature" in types

    pacifier = _is_pacifying_aura(text, types)
    best_role = "other"
    best_score = 0
    for role, patterns in _ROLE_PATTERNS_COMPILED:
        if role == "land":  # already handled above
            continue
        for pattern, type_req, score in patterns:
            # Skip the regex when it can't beat the current best — a
            # lower-or-equal score can never change the result.
            if score <= best_score:
                continue
            if type_req and type_req not in types:
                continue
            if pattern.search(text):
                if _role_skipped(role, pattern, oracle_text, type_line,
                                 pacifier=pacifier):
                    continue
                best_score = score
                best_role = role

    # A mana rock that can also be cashed in for a card (Mind Stone,
    # Commander's Sphere: "Sacrifice this artifact: Draw a card") is in
    # the deck for its mana. The draw patterns outscore the mana ones, so
    # without this it counted toward draw and not toward ramp.
    # Owner decision 2026-12-28: read the card. Only a rock whose every
    # draw is paid for by sacrificing it is ramp; one that draws while it
    # stays in play (The Great Henge, Coveted Jewel, Dragon's Hoard) is draw.
    if best_role == "draw" and _is_self_sacrifice_rock(text, type_line):
        return "ramp"
    if best_role == "other" and has_creature_type:
        return "threat"
    return best_role


# --- Politics detection (the sim-invisible multiplayer axis) --------------
#
# ADDED 2026-08-17 (decision C2). Forge's AI does not negotiate, does not
# reason about who the archenemy is, and does not model an opponent's
# incentive to pay a tax. Every mechanic below therefore reads as a no-op
# or near-no-op to the sim: goad redirects an attack the AI would likely
# have made anyway, the monarch's card-draw race is played out mechanically
# with no threat assessment, a vote among AI seats is decided by a table
# that never bargains, and a Rhystic tax the AI reflexively pays costs it
# nothing it knows how to miss. The A/B loop in ``compare_versions``
# measures margin against exactly that AI, so it will "empirically"
# recommend cutting the cards that define the multiplayer format. The
# margin is not evidence against these cards; it is evidence that the
# instrument can't see them.
#
# This table is the detector. Its consumers (the advisor cut loop, the
# advisor filters, ``card_score``'s cut rails) use it to SHIELD, never to
# promote — a politics card is not scored higher anywhere, it is only
# exempted from margin-driven cuts. Add recommendations are untouched.
#
# Patterns match ORACLE TEXT case-insensitively and are deliberately
# anchored on the printed rules templating rather than on card names, so a
# new printing of an existing mechanic is covered on day one.

#: Oracle-pattern table: ``(tag, compiled_pattern)``. Table order is the
#: order :func:`politics_tags` reports matches in.
_POLITICS_PATTERNS: list[tuple[str, "re.Pattern[str]"]] = [
    # Goad — the keyword and its inflections, ``\b`` on both sides so a
    # longer word that merely CONTAINS the letters can't match. The goad
    # reminder text ("attacks each combat if able and attacks a player
    # other than you if able") always ships alongside the keyword, so
    # there is no separate pattern for it: matching that reminder shape
    # independently would false-positive on plain "attacks each combat if
    # able" curses (Curse of the Nightly Hunt), which are goad-adjacent
    # but are not the goad keyword.
    ("goad", re.compile(r"\bgoad(?:s|ed|ing)?\b", re.IGNORECASE)),
    # The monarch — every monarch card carries the reminder text, whose
    # last sentence is "...its controller becomes the monarch", so one
    # pattern covers the whole mechanic. The hate side never says
    # "becomes", hence the second pattern.
    ("monarch", re.compile(r"\bbecomes? the monarch\b", re.IGNORECASE)),
    ("monarch", re.compile(r"\bcan't become the monarch\b", re.IGNORECASE)),
    # Voting — the two named mechanics plus the bare verb. The leading
    # ``\b`` is what keeps "devotion" / "devoted" out (the letters are
    # preceded by a word character there, so the boundary fails), and the
    # explicit inflection list keeps it off "voter"-shaped coinages.
    ("vote", re.compile(r"\bwill of the council\b", re.IGNORECASE)),
    ("vote", re.compile(r"\bcouncil's dilemma\b", re.IGNORECASE)),
    ("vote", re.compile(r"\bvot(?:e|es|ed|ing)\b", re.IGNORECASE)),
    # Tempting offer — named mechanic, one pattern.
    ("tempting_offer", re.compile(r"\btempting offer\b", re.IGNORECASE)),
    # Rhystic-style taxes (Rhystic Study, Mystic Remora). The load-bearing
    # half is WHO pays: "unless that player pays" is always an OPPONENT
    # being handed a decision. Deliberately NOT matched: "unless you pay"
    # (your own upkeep cost — cumulative upkeep, Braid of Fire) and
    # "unless its controller pays" (Spell Pierce and the rest of the
    # soft-counter family, which the AI plays perfectly well as ordinary
    # interaction). Both are pinned by tests.
    ("tax", re.compile(r"\bunless that player pays\b", re.IGNORECASE)),
    # The PUNISHER form of the same tax, which carries no "unless" at all:
    # "that player may pay {2}. If the player doesn't, you create a
    # Treasure token." Round-2 review 2026-08-20 (R2-P10) found that
    # Smothering Tithe — the card the comment above used to name as a
    # covered example — matched nothing, because modern templating splits
    # the offer and the consequence across a SENTENCE BREAK instead of
    # joining them with "unless". Same politics content as Rhystic Study
    # (an opponent is handed a pay-or-concede decision the AI can't
    # value), so it earns the same ``tax`` tag.
    #
    # The window therefore has to cross exactly one period: ``[^.]{0,40}``
    # spans the cost ("{2}", "3 life"), ``\.?\s*`` eats the sentence
    # break, and the consequence clause must be the NEGATIVE branch
    # ("doesn't"/"don't"). The positive branch ("If the player does,
    # untap that creature" — Dance of the Dead's upkeep option) is an
    # ordinary optional cost, not a tax, and is pinned as a real-oracle
    # negative in test_staples.py. Subject alternation covers the
    # each-opponent siblings of the same pay-or-else template ("each
    # opponent may pay {2}. If they don't, ..."). It does NOT cover
    # upkeep punishers whose option is a life payment with a positive
    # consequence ("any opponent may have you lose life ... If a player
    # does, ..."): that text has no "doesn't" branch, so this pattern
    # never fires on it, and no such card is on the tax list (comment
    # corrected 2026-09-03, R3 S-2 — it used to name one as covered).
    ("tax", re.compile(
        r"\b(?:that player|that opponent|each opponent) may pay\b"
        r"[^.]{0,40}\.?\s*\bif (?:the player|that player|they) "
        r"(?:doesn't|don't)\b",
        re.IGNORECASE)),
    #
    # SCOPED OUT, deliberately: the initiative ("takes the initiative" /
    # Undercity). It is the same sim-invisible class as the monarch — a
    # contested crown whose defense depends on table threat assessment
    # Forge's AI does not perform — and a one-line pattern
    # (``\btakes? the initiative\b``) would cover it. It is NOT added here
    # because every pattern in this table is pinned by a card whose oracle
    # text the repo can check, and this session had no Scryfall access
    # (see the provenance note in tests/fixtures/real_oracles.py), so the
    # initiative pattern would ship unpinned — precisely the synthetic-
    # fixture failure mode the real-oracle discipline exists to prevent.
    # Recorded as a known gap, not as coverage: initiative cards remain
    # cuttable by the margin loop until a session with network can add
    # the pattern together with a real fixture (an Undercity card plus a
    # "can't take the initiative" hate card, mirroring the monarch pair).
    # Deterrent / pillow-fort (Propaganda, Ghostly Prison, Norn's Annex).
    # The attack-tax clause can carry a rider between "you" and "unless"
    # ("...you or planeswalkers you control unless..."), so the window is
    # bounded by ``[^.]`` — it may cross that rider but never a sentence
    # break, which would otherwise let two unrelated clauses match as one.
    ("deterrent", re.compile(r"can't attack you\b[^.]{0,80}?\bunless\b",
                             re.IGNORECASE)),
]

#: The user-visible annotation the shield attaches wherever it fires.
#: One sentence, one source of truth: the advisor's skip records, the
#: ``card_score`` cut-block reason and any UI pill must all say the same
#: thing, because they are all reporting the same refusal.
POLITICS_SHIELD_REASON: str = (
    "sim-invisible: Forge's AI cannot value goad/monarch/tax effects, "
    "so the A/B margin is not evidence against this card"
)

#: ``[metadata]`` directive that turns the guard off for ONE deck.
#: Follows the ``Protect=`` precedent (see
#: ``web/_helpers.read_protected_cards``): a plain ``Key=Value`` line in
#: the deck file's ``[metadata]`` block, which Forge ignores and which
#: therefore travels with the deck across imports and version bumps.
#: Spelled as a POSITIVE switch (``PoliticsGuard=off``) rather than
#: ``NoPoliticsGuard=`` on purpose — a negated boolean makes the
#: explicit-enable case ("NoPoliticsGuard=false") unreadable.
POLITICS_GUARD_META_KEY: str = "PoliticsGuard"

#: Values that read as "off". Anything else — a missing line, an empty
#: value, a typo — leaves the guard ON, because the failure mode of a
#: mis-parsed opt-out must be "the card survives", not "the sim quietly
#: cut your monarch package".
_POLITICS_GUARD_OFF_VALUES: frozenset[str] = frozenset({
    "off", "false", "no", "0", "none", "disabled",
})


def politics_tags(oracle_text: str, type_line: str = "") -> tuple[str, ...]:
    """Which politics mechanics ``oracle_text`` uses, in table order.

    Returns a deduplicated tuple drawn from ``goad``, ``monarch``,
    ``vote``, ``tempting_offer``, ``tax``, ``deterrent`` — empty when the
    card isn't a politics card.

    ``type_line`` is accepted for signature parity with ``classify_role``
    / ``detect_tribal_type`` (callers hold the pair and shouldn't have to
    remember which classifier wants which half) but is NOT consulted:
    every mechanic here is a rules-text mechanic, and none of them has a
    type or subtype that identifies it.
    """
    text = oracle_text or ""
    if not text:
        return ()
    out: list[str] = []
    for tag, pattern in _POLITICS_PATTERNS:
        if tag in out:
            continue
        if pattern.search(text):
            out.append(tag)
    return tuple(out)


def is_politics_card(oracle_text: str, type_line: str = "") -> bool:
    """True iff the card uses a mechanic Forge's AI can't value.

    The predicate every cut path gates on. See ``_POLITICS_PATTERNS`` for
    what counts and why.
    """
    return bool(politics_tags(oracle_text, type_line))


def politics_tags_for_name(card_name: str, lookup=None) -> tuple[str, ...]:
    """Name-keyed :func:`politics_tags`: resolve the card, then classify.

    ``lookup`` is the same injectable Scryfall-shaped ``name -> dict``
    seam ``card_score`` uses, so an offline caller (or a cache-only one
    like the advisor's ``_cached_scryfall``) never touches the network.
    Defaults to this module's ``lookup_card``, matching how
    ``count_deck_roles`` resolves names.

    An unresolvable name has NO politics tags: the shield has to be
    positively earned, or a Scryfall outage would freeze every cut the
    advisor could otherwise propose. Never raises — the callers are
    ranking loops, and one bad name must not take down a whole audit.
    """
    resolve = lookup if lookup is not None else lookup_card
    try:
        card = resolve(card_name)
    except Exception:  # noqa: BLE001 — a blip must not block cut ranking
        return ()
    if not card:
        return ()
    return politics_tags(*text_and_types(card))


def is_politics_card_name(card_name: str, lookup=None) -> bool:
    """Boolean form of :func:`politics_tags_for_name`, for gate-style
    callers that don't need to report WHICH mechanic fired."""
    return bool(politics_tags_for_name(card_name, lookup))


def politics_guard_enabled(deck_text: str) -> bool:
    """Is the politics guard active for this deck?

    ON by default (decision C2: the guard protects a category the sim
    cannot judge, so opting IN would leave every un-annotated deck
    exposed). One deck turns it off with a ``[metadata]`` line::

        [metadata]
        Name=My Monarch Deck
        PoliticsGuard=off

    Only the ``[metadata]`` block is consulted and the key is
    case-insensitive — the same two rules ``read_protected_cards``
    enforces, so a user who already learned the ``Protect=`` syntax
    doesn't have to learn a second one.
    """
    from .dck_utils import strip_bom
    in_metadata = False
    for raw in strip_bom(deck_text).splitlines():  # R3 W-03
        s = raw.strip()
        if s.startswith("[") and s.endswith("]"):
            in_metadata = s.lower() == "[metadata]"
            continue
        if not in_metadata or "=" not in s:
            continue
        key, _, value = s.partition("=")
        if key.strip().lower() != POLITICS_GUARD_META_KEY.lower():
            continue
        if value.strip().lower() in _POLITICS_GUARD_OFF_VALUES:
            return False
    return True


# --- Frequency labels (for "in N of M references") -----------------------

def render_frequency_label(count: int, total: int) -> str:
    """Render ``count``-of-``total`` reference frequency as a human label.

    Used by the advisor when synthesizing must-add lists from multiple
    reference decks. Higher confidence labels read first.
    """
    if total <= 0:
        return ""
    if count == total and total >= 3:
        return f"unanimous ({count}/{total} refs)"
    if count >= total - 1 and total >= 3:
        return f"near-unanimous ({count}/{total} refs)"
    if count * 2 >= total and total >= 2:
        return f"majority ({count}/{total} refs)"
    if count >= 1:
        return f"minority ({count}/{total} refs)"
    return ""


def confidence_tier(count: int, total: int) -> int:
    """Bucket reference-frequency into 0..3 for sortable confidence.
    0 = absent, 1 = minority, 2 = majority, 3 = unanimous-ish."""
    if total <= 0 or count <= 0:
        return 0
    if count == total and total >= 3:
        return 3
    if count * 2 >= total:
        return 2
    return 1


# --- Role saturation thresholds (the advisor's redundancy guard) ---------

# --- The owner's targets and floors (ONE place) ---------------------------
#
# Owner's definitions, 2026-12-31. A TARGET is what a finished deck should
# hold; a FLOOR is the count a cut may never go below. Until this date the
# numbers lived in two places that disagreed: ``data/swap_process.yaml``
# (ramp 10, draw 12, removal 10, wipes 3, graveyard hate 1, lands 37;
# floors 8 / 10 / 8 / 2 / 1 / 35) and this module (draw 10, removal 8, no
# land or graveyard-hate row), so the health report called 10 draw cards
# complete while the swap rules aimed at 12.
#
# ``CATEGORY_TARGETS`` / ``CATEGORY_FLOORS`` use the category names of
# ``data/swap_process.yaml`` step 4 ("wipes", "lands"); a test pins the
# bundled file to them. The owner's file stays editable (and can be
# replaced through COMMANDER_BUILDER_SWAP_PROCESS), which is why the swap
# guards read the file and these are not derived from it at import time.
#
# ``ROLE_TARGETS`` / ``ROLE_FLOORS`` below are the same numbers under the
# role names ``classify_role`` returns ("wipe", "land"). Other modules
# should import from here and hard-code none of them.
CATEGORY_TARGETS: dict[str, int] = {
    "ramp": 10, "draw": 12, "removal": 10, "wipes": 3,
    "graveyard_hate": 1, "lands": 37,
}
CATEGORY_FLOORS: dict[str, int] = {
    "ramp": 8, "draw": 10, "removal": 8, "wipes": 2,
    "graveyard_hate": 1, "lands": 35,
}
#: Category name (swap_process.yaml) -> role name (``classify_role`` /
#: ``swap_process_guards.role_tags``).
CATEGORY_ROLE: dict[str, str] = {
    "ramp": "ramp", "draw": "draw", "removal": "removal", "wipes": "wipe",
    "graveyard_hate": "graveyard_hate", "lands": "land",
}
#: Floors by role name: ramp 8, draw 10, removal 8, wipe 2,
#: graveyard_hate 1, land 35.
ROLE_FLOORS: dict[str, int] = {
    CATEGORY_ROLE[cat]: floor for cat, floor in CATEGORY_FLOORS.items()
}
LAND_TARGET: int = CATEGORY_TARGETS["lands"]
LAND_FLOOR: int = CATEGORY_FLOORS["lands"]
GRAVEYARD_HATE_TARGET: int = CATEGORY_TARGETS["graveyard_hate"]
GRAVEYARD_HATE_FLOOR: int = CATEGORY_FLOORS["graveyard_hate"]


# Tuned-deck saturation points per role. The advisor uses these to
# drop adds whose role bucket is already full in the user's deck.
#
# Recalibrated 2026-05-13 (Phase A gap #4): the original values were
# padded UP to compensate for the role classifier's under-counting
# (e.g. Cyclonic Rift mis-classified as "other" rather than wipe;
# Crux of Fate ditto). With the wipe-pattern fixes + classify_role
# consolidation now in (1.1 / 3.2), the classifier counts are
# accurate, so the thresholds can drop back to the EDH tuned-deck
# norms documented in STAPLES.md:
#
#   ramp: 8-10 standard, 12+ is bloat → threshold 10
#   draw: 8-10 standard, 12+ is bloat → threshold 10
#     (was 9, raised 2026-07: a saturation ceiling BELOW the
#     ROLE_TARGETS floor of 10 made the same audit say "needs more
#     draw" while the redundancy guard refused every draw add — the
#     ceiling must be >= the floor for every role; see the
#     saturation-vs-target invariant test in test_staples.py)
#   removal: 6-8 standard             → threshold 8
#   wipe: 2-4 standard                → threshold 4
#   protection: 3-5 standard          → threshold 5
#   tutor: 1-4 standard (heavy decks
#     legitimately go higher)         → threshold 5
#   finisher: 1-2 specific lose-the-game effects (Coalition
#     Victory, Approach of the Second Sun). NOTE: post-consolidation
#     this is DISTINCT from ``win_condition`` (Craterhoof,
#     Insurrection, infect-pumps) which has its own bucket and
#     never saturates — wincon cards are too heterogeneous to
#     pattern-match a saturation curve.  → threshold 3
#
# COHERENCE WITH ROLE_TARGETS["finisher"] = 3 (added 2026-07): the two
# numbers match, so the floor <= ceiling invariant holds, but they are
# measured over different pools ON PURPOSE. The TARGET asks "can this
# deck win?" and counts ``finisher`` + ``win_condition`` together; the
# SATURATION ceiling asks "would one more of this specific effect be
# redundant?" and stays on the narrow ``finisher`` bucket, because
# "3 Craterhoof-alikes is too many" is exactly the judgement the comment
# above says wincon cards are too heterogeneous to support. Net effect: a
# deck can be told to add a win condition it doesn't have, and can never
# be told it has too many.
#
# Roles not listed here NEVER saturate — see ``is_role_saturated``.
# ``threat``/``land``/``other``/``win_condition``/``land_payoff``
# are deliberately excluded because they don't pattern-match the
# "too many of these" failure mode.
#
# 2026-12-31 (owner's targets): a role is full AT its target, never below
# it. Draw was 10 and removal 8, so a deck two draw cards short of the
# owner's 12 had every further draw add dropped. Ramp, draw and removal
# are read from ``CATEGORY_TARGETS``; wipe keeps one card of headroom
# above its target of 3.
ROLE_SATURATION_THRESHOLDS: dict[str, int] = {
    "ramp": CATEGORY_TARGETS["ramp"],
    "draw": CATEGORY_TARGETS["draw"],
    "removal": CATEGORY_TARGETS["removal"],
    "wipe": CATEGORY_TARGETS["wipes"] + 1,
    "protection": 5,
    "tutor": 5,
    "finisher": 3,
}


def is_role_saturated(role: str, count: int) -> bool:
    """True when ``count`` cards of ``role`` already in the deck exceeds
    the threshold for that role. Roles with no configured threshold
    never saturate — a typo in a role string would otherwise silently
    drop every add."""
    threshold = ROLE_SATURATION_THRESHOLDS.get(role)
    if threshold is None:
        return False
    return count >= threshold


# --- Count roles in a deck (for the saturation guard) --------------------

# Imported lazily inside the helper because ``staples`` is already
# imported by modules that don't want a scryfall round-trip surface
# (forge_runner, web app at boot, etc.). Lazy import keeps the
# top-level module dependency graph small.


# Base roles a card may be PROMOTED out of when the extended taxonomy
# recognizes it as a ``win_condition`` (see ``count_deck_roles``).
#
# WHY ONLY THE JUNK BUCKETS: ``classify_role`` and
# ``classify_role_extended`` disagree by construction — Craterhoof
# Behemoth is ``threat`` in the base taxonomy and ``win_condition`` in
# the extended one, Coalition Victory is ``other`` / ``win_condition``.
# The deck-target report needs the extended reading (a deck's ability to
# WIN is exactly what ``ROLE_TARGETS["finisher"]`` measures), but a blind
# switch to ``classify_role_extended`` would also move ``land_payoff``
# cards out of the base bucket they legitimately fill — Tatyova's
# "whenever a land enters, draw a card" is real card draw, and reading it
# as ``land_payoff`` would silently delete draw credit from every
# landfall deck.
#
# So the promotion is one-directional and narrow: a card only leaves
# ``threat`` / ``other`` (the two buckets no target and no saturation
# threshold reads) to become ``win_condition``. A card already filling a
# TARGETED role keeps it — a removal spell that happens to grant infect
# is still removal.
_WINCON_PROMOTABLE_ROLES: frozenset[str] = frozenset({"threat", "other"})


def role_bucket(oracle_text: str, type_line: str) -> str:
    """The ONE per-card bucket rule (pure, no lookups).

    Base ``classify_role`` decides the bucket, with the single
    documented promotion: a card the base classifier dropped into a
    ``_WINCON_PROMOTABLE_ROLES`` bucket that ``classify_role_extended``
    recognizes as a ``win_condition`` counts as ``win_condition``.
    Extracted from ``count_deck_roles`` (OPTIMIZATION_AUDIT P3) so
    offline callers — ``card_score``'s context, which must never touch
    this module's ``lookup_card`` — share the exact taxonomy instead of
    re-implementing it.
    """
    role = classify_role(oracle_text, type_line)
    if role in _WINCON_PROMOTABLE_ROLES:
        if classify_role_extended(oracle_text, type_line) == "win_condition":
            role = "win_condition"
    return role


def count_deck_roles(card_names) -> "dict[str, int]":
    """Resolve each card name via Scryfall + ``classify_role`` and return
    a Counter of role → count.

    Defensive against missing lookups and Scryfall exceptions: unknown
    cards bucket into ``"other"`` rather than crashing the count. The
    advisor reads this to decide whether a role bucket is already
    saturated.

    TAXONOMY: the base ``classify_role`` decides every bucket, with ONE
    documented exception — a card the base classifier dropped into
    ``threat`` / ``other`` that ``classify_role_extended`` recognizes as
    a ``win_condition`` is counted as ``win_condition`` (see
    ``_WINCON_PROMOTABLE_ROLES`` for why that promotion is deliberately
    one-directional). Keeping the base taxonomy everywhere else is what
    lets ``ROLE_SATURATION_THRESHOLDS`` keep its meaning: its buckets are
    base-taxonomy buckets, and ``win_condition`` is documented there as a
    bucket that never saturates.

    Cache pressure: each unique card name triggers at most one
    ``lookup_card`` call (which is itself disk-cached). On a 99-card
    deck the cost is ~99 dict lookups + maybe a handful of Scryfall
    misses; both are cheap.
    """
    out: Counter = Counter()
    for name in card_names:
        try:
            card = lookup_card(name)
        except Exception:
            out["other"] += 1
            continue
        if not card:
            out["other"] += 1
            continue
        out[role_bucket(*text_and_types(card))] += 1
    return out


# Recommended MINIMUM count per role — the "gold-standard" EDH deck-
# template ratios (Command Zone / widely-published guides; see
# docs/deck-building-resources.md). The floor a well-rounded deck should
# clear, mirroring ROLE_SATURATION_THRESHOLDS (the ceiling): a deck below
# target for a role is under-built there.
#   ramp 10 · card draw 10 · targeted removal 8 · board wipes 3 ·
#   protection 4 (situational but recommended) · finisher 3.
#
# WHY ``finisher`` EXISTS (added 2026-07): without it a deck of 99 ramp
# and card draw cleared every target and graded an A. Nothing in the
# health module asked the one question that decides games — "can this
# deck actually close?" 3 is the defensible floor rather than 1: EDH is
# singleton, so a single win condition is a card you may never draw and
# opponents only have to answer once; 3 gives the deck a real chance to
# find one and to survive the first two being removed. It also matches
# ROLE_SATURATION_THRESHOLDS["finisher"] (3), keeping the floor <=
# ceiling invariant that stops the advisor demanding more finishers
# while the redundancy guard refuses every finisher add.
#
# WHAT COUNTS AS A FINISHER (the taxonomy reconciliation): the base
# ``classify_role`` emits ``finisher`` and the extended
# ``classify_role_extended`` emits ``win_condition`` for an overlapping
# but different card pool — Coalition Victory and Craterhoof are
# ``win_condition``, Exsanguinate-style "each opponent loses N life" is
# ``finisher``. Both mean "this card wins the game", so
# ``role_target_report`` counts BOTH toward the single ``finisher``
# target; ``count_deck_roles`` supplies the ``win_condition`` bucket via
# its documented one-directional promotion. There is deliberately no
# separate ``win_condition`` target: two targets over one concept would
# let a Craterhoof deck be told it needs "3 more finishers".
#
# 2026-12-31: ramp, draw, removal and wipe are the owner's targets
# (``CATEGORY_TARGETS``: 10 / 12 / 10 / 3). Lands (37) and graveyard hate
# (1) are NOT rows here: this dict is the set of ``classify_role`` buckets
# the role report counts, a fetch land counts as ``ramp`` there, and
# graveyard hate is an ``interaction`` category, not a role bucket. Read
# ``LAND_TARGET`` / ``GRAVEYARD_HATE_TARGET`` (or ``CATEGORY_TARGETS``)
# for those two.
ROLE_TARGETS: dict[str, int] = {
    "ramp": CATEGORY_TARGETS["ramp"],
    "draw": CATEGORY_TARGETS["draw"],
    "removal": CATEGORY_TARGETS["removal"],
    "wipe": CATEGORY_TARGETS["wipes"],
    "protection": 4,
    "finisher": 3,
}

# How much of a role's target ONE commander filling that role absorbs.
#
# WHY 2, and why a target reduction rather than a +1 to the count: the
# commander is not a card you hope to draw — it starts in the command
# zone, is available every single game, and comes back after removal.
# Counting it as one more spell (+1) understates that; treating it as
# free (today's behavior) overstates the deficit badly enough to produce
# nonsense advice — an Edric, Spymaster of Trest deck was told to add 10
# card-draw spells when its commander IS the draw engine. 2 is the
# deliberate middle: the commander is worth about two copies of a
# drawn-once 1-of, which for the 10-target engine roles trims a fifth of
# the requirement and for the 3-target finisher role (Voltron: the
# commander IS the win condition) trims a third.
#
# Applied per commander line, so a partner pair that BOTH draw cards
# absorbs 4. The reduction floors at 0 via ``max`` and can never make a
# target negative.
COMMANDER_ROLE_CREDIT: int = 2


def commander_role_credits(commander_names) -> dict[str, int]:
    """Roles the COMMANDER(s) themselves fill → target reduction per role.

    Classifies each commander with ``classify_role_extended`` (the
    canonical entry point — the advisor's evidence pill and the
    dashboard's Categories panel both read it, so the commander's role
    must not disagree with what those surfaces show) and folds
    ``win_condition`` into ``finisher``, matching how
    ``role_target_report`` counts the deck's own cards.

    Roles outside ``ROLE_TARGETS`` (``threat``, ``tutor``,
    ``land_payoff``, ``other`` …) produce no credit: there is no target
    to reduce, and inventing one would be a fabricated signal.

    Fail-quiet: a lookup that raises or misses contributes nothing, so a
    Scryfall outage degrades to today's behavior (no commander credit,
    full targets) rather than to a wrong one.
    """
    out: Counter = Counter()
    for name in commander_names or []:
        try:
            card = lookup_card(name)
        except Exception:
            continue
        if not card:
            continue
        role = classify_role_extended(*text_and_types(card))
        if role == "win_condition":
            role = "finisher"
        if role in ROLE_TARGETS:
            out[role] += COMMANDER_ROLE_CREDIT
    return dict(out)


def role_target_report(card_names, commander_names=None, *,
                       win_route_verdict: Optional[str] = None) -> dict:
    """Compare a deck's role counts against ROLE_TARGETS.

    Returns ``{"roles": {role: {count, target, base_target,
    commander_credit, deficit}}, "under_built": [role, …]}``.
    ``target`` is the EFFECTIVE target after commander credit,
    ``base_target`` the unmodified ``ROLE_TARGETS`` entry, ``deficit`` is
    ``max(0, target - count)``, and ``under_built`` lists roles below
    target, worst-deficit first. The audit surfaces this so a deck light
    on (say) ramp or removal gets a "needs more X" nudge — the
    complement of the saturation guard, which only flags *excess*.
    (``target`` stays the key consumers read — the UI tile and the
    health grade both want the number the deck is actually held to.)

    ``commander_names`` is the ``[Commander]`` section. Passing it lets a
    commander that FILLS a role reduce that role's target by
    ``COMMANDER_ROLE_CREDIT`` — see that constant for why the commander
    can't be treated as just another card. Omitting it reproduces the
    pre-2026-07 behavior exactly (full targets, zero credit), which is
    what every caller that only has a card-name list still gets.

    The ``finisher`` count sums the base ``finisher`` bucket and the
    extended ``win_condition`` bucket; see ROLE_TARGETS' comment for why
    those two labels share one target.

    ``win_route_verdict`` (FP-020) is ``win_routes``' deck verdict. The
    finisher target asks "can this deck win?", and the pattern count
    answers it only for drain and infect decks (45 of the 58 most-liked
    primer decks fail it, every cEDH combo list among them). So a deck
    whose verdict is ``present`` — some route clears its bar — has NO
    finisher deficit whatever the pattern count says, and neither does
    one whose verdict is ``unknown`` (an outage is not evidence of a
    missing closer). The count is still reported; the row carries
    ``satisfied_by: "win_route"`` so a reader can see why 0 of 3 is not
    flagged. ``thin`` / ``none`` / omitted leave the count rule as it was.
    """
    counts = count_deck_roles(card_names)
    credits = commander_role_credits(commander_names)
    roles: dict[str, dict] = {}
    for role, base_target in ROLE_TARGETS.items():
        count = int(counts.get(role, 0))
        if role == "finisher":
            count += int(counts.get("win_condition", 0))
        credit = int(credits.get(role, 0))
        target = max(0, base_target - credit)
        roles[role] = {"count": count, "target": target,
                       "base_target": base_target,
                       "commander_credit": credit,
                       "deficit": max(0, target - count)}
        if (role == "finisher" and win_route_verdict in ("present", "unknown")
                and roles[role]["deficit"] > 0):
            roles[role]["deficit"] = 0
            roles[role]["satisfied_by"] = "win_route"
    under = sorted((r for r, v in roles.items() if v["deficit"] > 0),
                   key=lambda r: roles[r]["deficit"], reverse=True)
    return {"roles": roles, "under_built": under}
