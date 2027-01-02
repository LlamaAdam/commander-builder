"""FP-002 (reframed) -- regress curator improvement *margin* on deck features.

The original FP-002 was a kept-vs-reverted *classifier*. It was concluded
NOT VIABLE on 2026-05-22 because, with correct seat-attribution, the curator's
swaps almost never made a deck strictly worse -> no negative class to learn
(see STATUS.md "Parked plans").

The accumulated 40-game A/B soak rows reopen it under the framing STATUS.md
itself proposed: *"regress on improvement margin."* Each curated deck ("... v2")
now has many high-confidence games vs its original, so we have a real, signed,
continuous target (win-rate margin) AND -- crucially -- both winners and losers
among the curated decks. This module:

  1. Aggregates soak JSONL rows per deck pair, keyed on BOTH decks
     (original `deck_a`, curated `deck_b`). Rows against a `[CONTROL]`
     deck are left out, a row repeated across soak files counts once, and
     when one original has several curated versions only the newest one
     reaches the regression (versions of one deck are not independent
     samples).
  2. Computes the **win-rate margin** = (wins_b - wins_a) / decisive_games,
     i.e. how much the curated version out- (or under-) performs the original.
  3. Extracts **pre-sim features of the ORIGINAL deck** via
     `deck_health.compute_deck_health` -- the honest predictive substrate
     (no sim outcome leaks in; we ask "from the deck alone, can we tell whether
     curation will help it?").
  4. Reports per-feature Pearson correlation with margin + a leave-one-out
     single-feature OLS baseline.

FP-002 closed REFUTED on 2026-07-30: at n=93 no deck_health feature predicts
curator margin. The closure names the only honest reopening path -- NEW
regressors, not more games on the same features. `--features` selects the
candidate substrate:

  * deck_health (default) -- the original 10 features; byte-identical output.
  * clusters   -- corpus-theme cluster labels (corpus_themes' transparent
    ladder, applied to the base deck), tested one-vs-rest as 0/1 indicators
    (point-biserial == Pearson on the indicator).
  * card_score -- FP-015's deck-level CardScore components
    (bubble_analysis.score_deck: total, role_fit, mana_fit, salt_fit,
    reference_alignment) as continuous regressors. Called through the
    internal entry directly -- no env flag is flipped.
  * tournament -- FP-017 cEDH tournament card statistics (edhtop16) projected
    onto the base deck. **Bracket-5 decks only** and **cache-only** (no
    network inside a regression loop): a non-B5 deck reports every feature as
    None, exactly like any other unavailable component. Exploratory: the
    source describes bracket-5 humans and has never passed a gate.
  * all        -- every family, each reported with its own multiple-testing
    honesty line (features tested + expected false positives at p<.05),
    because FP-002's history shows exactly how a lone hit misleads.

Significance: a feature is flagged only when |t| reaches the two-sided 95%
t critical value for its own df = n - 2 (12.706 at n=3, 2.776 at n=6,
2.048 at n=30), not the large-sample shortcut |t| >= 2. A feature that is
unavailable for a deck (card data down, no bracket tag) is None and is
dropped for that feature only; it never enters a correlation as 0.0.

Pure stdlib -- numpy / sklearn / scipy are NOT installed on the soak boxes.
The unit of analysis is the *deck* (group-level), so n == unique decks, not
games. With ~30 decks this is exploratory, not a shipped predictor: it answers
"is there a learnable signal here at all, and which deck traits drive it?"
"""
from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import math
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

# Make the package importable when run as a loose script.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from commander_builder.sim_outcomes import (  # noqa: E402
    gauntlet_scored, gauntlet_summary_lines, scored_wins, scoring_mode,
    sum_gauntlet_outcomes,
)

# The t critical-value table lives in the sibling tier-3 script; load it
# the way validate_card_score_perswap.py does instead of keeping a copy.
_T3_SPEC = importlib.util.spec_from_file_location(
    "validate_card_score",
    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                 "validate_card_score.py"))
_t3 = importlib.util.module_from_spec(_T3_SPEC)
_T3_SPEC.loader.exec_module(_t3)

#: Where the soak rows live on this machine. No built-in default: the old
#: one was one person's home directory, wrong everywhere else (2027-01-01).
INBOX_ENV = "COMMANDER_BUILDER_SOAK_INBOX"
DEFAULT_INBOX = os.environ.get(INBOX_ENV, "").strip()
NEUTRAL_BAND = 0.05  # |margin| <= this -> "neutral"

# Candidate feature substrates (FP-002 closure: reopening requires NEW
# regressors). "deck_health" is the original family and the default.
FEATURE_FAMILIES = ("deck_health", "clusters", "card_score", "tournament",
                    "all")

# A corpus-theme cluster only gets its own one-vs-rest indicator with at
# least this many member decks; thinner clusters lump into "other" (the
# same small-N refusal corpus_themes.MIN_CLUSTER_FOR_NORMS encodes).
CLUSTER_MIN_N = 5

#: Filename prefix of the do-nothing control decks (make_control_decks.py,
#: calibration_check.py). A row against one measures the harness, not a
#: curated version, so it never joins a pair.
CONTROL_PREFIX = "[CONTROL]"


def is_control_deck(name: Optional[str]) -> bool:
    return (name or "").lstrip().upper().startswith(CONTROL_PREFIX)


# --------------------------------------------------------------------------- #
# Soak-row aggregation
# --------------------------------------------------------------------------- #
@dataclass
class Pair:
    """All games accumulated for one original-vs-curated deck comparison."""
    deck_a: str                 # original deck filename
    deck_b: str                 # curated "v2" deck filename
    wins_a: int = 0
    wins_b: int = 0
    games: int = 0
    rows: int = 0
    last_ts: str = ""           # newest row timestamp ("" = rows carry none)

    @property
    def decisive(self) -> int:
        return self.wins_a + self.wins_b

    @property
    def margin(self) -> Optional[float]:
        """(curated - original) / decisive, in [-1, 1]. None if no decisive games."""
        d = self.decisive
        return (self.wins_b - self.wins_a) / d if d else None

    def verdict(self, band: float = NEUTRAL_BAND) -> str:
        m = self.margin
        if m is None:
            return "undecided"
        if m > band:
            return "kept"        # curated better
        if m < -band:
            return "reverted"    # original better
        return "neutral"


def dedupe_rows(rows: list[dict]) -> tuple[list[dict], int]:
    """(rows with exact repeats removed, how many were removed).

    A soak file copied into the inbox ("x - Copy.jsonl", a merged file
    next to its parts) repeats rows byte for byte, and counting them twice
    doubles that pair's games. Two rows are the same row when every field
    matches, timestamp and host included. A row with no ``ts`` is never
    treated as a repeat: without a timestamp two equal results may be two
    real sims."""
    seen: set[str] = set()
    unique: list[dict] = []
    for r in rows:
        if not r.get("ts"):
            unique.append(r)
            continue
        key = json.dumps(r, sort_keys=True, default=str)
        if key in seen:
            continue
        seen.add(key)
        unique.append(r)
    return unique, len(rows) - len(unique)


def load_rows(inbox: str, pattern: str = "*throughput*.jsonl") -> list[dict]:
    """Read every completed A/B row from the soak JSONL files in `inbox`.

    Rows repeated across files count once (``dedupe_rows``); the number
    dropped is warned on stderr."""
    rows, dropped = dedupe_rows(read_rows(inbox, pattern))
    if dropped:
        print(f"WARNING: {dropped} duplicate soak row(s) ignored (the same "
              f"row appears in more than one file, or twice in one file)",
              file=sys.stderr)
    return rows


def read_rows(inbox: str, pattern: str = "*throughput*.jsonl") -> list[dict]:
    """Every completed row of the soak JSONL files in `inbox`, repeats
    included, files in name order."""
    rows: list[dict] = []
    for path in sorted(glob.glob(os.path.join(inbox, pattern))):
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    # 'loop_unattributed' rows are honest SHORT rows: the
                    # batch was cut by a looping game no seat could be
                    # credited for, but the games they carry all completed.
                    # They participate here and are gated by --min-games like
                    # any other row (a 17-game row is legitimately sub-40).
                    if r.get("status") in ("done", "loop_unattributed"):
                        rows.append(r)
        except OSError:
            continue
    return rows


def row_stamp_summary(rows: list[dict]) -> dict:
    """Counts of soak rows by bracket-rules stamp and sim pilot, with the
    sentences that say when the pooled figures mix them (2026-12-20).
    A row's bracket is its deck's ``[B<n>]`` tag; rows written before
    the stamps existed carry neither key and count as unstamped."""
    from commander_builder.knowledge_stamps import summarize

    def _shaped(r: dict) -> dict:
        mb = re.search(r"\[B(\d)\]", r.get("deck_b") or r.get("test_deck") or "")
        return {"bracket": int(mb.group(1)) if mb else None,
                "bracket_rules_as_of": r.get("bracket_rules_as_of"),
                "sim_pilot": r.get("sim_pilot")}

    return summarize(_shaped(r) for r in rows)


def row_era(row: dict) -> Optional[int]:
    """Measurement era of one soak row, from the moment its sim ran
    (``ts``); ``None`` for a row with no usable timestamp. See
    ``knowledge_log.MEASUREMENT_ERAS``."""
    from commander_builder.knowledge_log import measurement_era_for

    ts = row.get("ts")
    return measurement_era_for(ts if isinstance(ts, str) else None)


def is_comparable_era_row(row: dict) -> bool:
    """True when the row was measured in the comparable era (era 6 since
    2027-01-01: wins mapped by seat position, crashes and true draws
    counted as draws)."""
    from commander_builder.knowledge_log import MIN_COMPARABLE_VERDICT_ERA

    era = row_era(row)
    return era is not None and era >= MIN_COMPARABLE_VERDICT_ERA


def row_era_summary(rows: list[dict]) -> dict:
    """Counts of soak rows by measurement era, with the sentence that
    says when the pooled figures mix comparable rows with older ones
    (2027-01-01). ``notes`` is empty when every row is on one side of
    the line (all comparable, or none), so such a report is unchanged."""
    from commander_builder.knowledge_log import MIN_COMPARABLE_VERDICT_ERA

    by_era: dict[str, int] = {}
    comparable = 0
    for r in rows:
        era = row_era(r)
        key = str(era) if era is not None else "undated"
        by_era[key] = by_era.get(key, 0) + 1
        if era is not None and era >= MIN_COMPARABLE_VERDICT_ERA:
            comparable += 1
    other = len(rows) - comparable
    notes = []
    if comparable and other:
        notes.append(
            f"the figures pool {comparable} row(s) of measurement era "
            f"{MIN_COMPARABLE_VERDICT_ERA} with {other} older or undated "
            f"row(s). What counts as a game result changed on 2027-01-01 "
            f"(wins mapped by seat position, crashes and true draws "
            f"counted as draws), so the two groups are not comparable; "
            f"pass --comparable-era-only to leave the older rows out.")
    return {
        "comparable_era": MIN_COMPARABLE_VERDICT_ERA,
        "by_era": dict(sorted(by_era.items())),
        "comparable_rows": comparable,
        "other_rows": other,
        "notes": notes,
    }


def count_control_rows(rows: list[dict]) -> int:
    """Rows that name a ``[CONTROL]`` deck on either side (left out of
    every pair)."""
    return sum(1 for r in rows if any(
        is_control_deck(r.get(k))
        for k in ("deck_a", "deck_b", "pair_base", "test_deck")))


def _newer_ts(current: str, row: dict) -> str:
    ts = str(row.get("ts") or "")
    return ts if ts > current else current


_VERSION_RE = re.compile(r"\bv(\d+)\b")


def _version_number(name: str) -> int:
    """The curated-version number in a deck filename ("X v3 [B4].dck" ->
    3); 0 when the name carries none."""
    found = _VERSION_RE.findall(name or "")
    return int(found[-1]) if found else 0


def newest_per_base(pairs: dict) -> tuple[dict, list[str]]:
    """One pair per original deck: ``({base: pair}, superseded notes)``.

    ``pairs`` is keyed ``(base, version)`` as ``aggregate_pairs`` /
    ``aggregate_gauntlet`` return it. Several curated versions of one
    original share its features and most of its cards, so they are not
    independent samples; only the newest goes on. Newest = highest version
    number in the filename, then the latest row timestamp, then the name
    (so the choice is the same on every run)."""
    by_base: dict[str, list[tuple[str, object]]] = {}
    for key, pair in pairs.items():
        base, version = key if isinstance(key, tuple) else (key, "")
        by_base.setdefault(base, []).append((version, pair))

    def recency(item):
        version, pair = item
        return (_version_number(version), getattr(pair, "last_ts", ""),
                version)

    chosen: dict = {}
    superseded: list[str] = []
    for base in sorted(by_base):
        ranked = sorted(by_base[base], key=recency)
        newest_version, chosen[base] = ranked[-1]
        for version, pair in ranked[:-1]:
            superseded.append(
                f"{base} vs {version or '(unnamed version)'} (superseded: "
                f"only the newest version, {newest_version}, is analysed)")
    return chosen, superseded


def aggregate_pairs(rows: list[dict],
                    min_games: int = 0) -> dict[tuple[str, str], Pair]:
    """Group rows by (original deck, curated deck), summing wins/games.

    The key is BOTH deck names: keyed on the original alone, a row of the
    original against any other deck (a second curated version, a control)
    was summed into the first pair seen. Rows that name a ``[CONTROL]``
    deck are left out.

    `min_games` filters to high-confidence rows (e.g. 40) BEFORE aggregation,
    so a pair's totals come only from trustworthy games.

    Wins are read through ``sim_outcomes.scored_wins`` (default
    'played_only': a win credited for a timed-out or clock-stopped game is
    nobody's win), the same rule the gauntlet scorer applies. A row
    without the counters counts as stored."""
    pairs: dict[tuple[str, str], Pair] = {}
    for r in rows:
        if int(r.get("games", 0) or 0) < min_games:
            continue
        a, b = r.get("deck_a"), r.get("deck_b")
        if not a or not b or is_control_deck(a) or is_control_deck(b):
            continue
        p = pairs.get((a, b))
        if p is None:
            p = pairs[(a, b)] = Pair(deck_a=a, deck_b=b)
        wins_a, wins_b = scored_wins(r)
        p.wins_a += wins_a
        p.wins_b += wins_b
        p.games += int(r.get("games", 0) or 0)
        p.rows += 1
        p.last_ts = _newer_ts(p.last_ts, r)
    return pairs


# --------------------------------------------------------------------------- #
# Gauntlet aggregation (unconfounded design)
# --------------------------------------------------------------------------- #
# In gauntlet mode each deck plays the SAME fixed 3-deck gauntlet on its own,
# so base and v2 never share a pod -- their win-rates are directly comparable
# without the head-to-head confound the A/B pod design carries. Each row is one
# (test_deck, role) result vs the gauntlet: {role: base|v2, pair_base, wins,
# losses, draws, games}. Margin = winrate(v2) - winrate(base).
@dataclass
class GauntletPair:
    pair_base: str                      # the original deck filename (the key)
    base_w: int = 0
    base_l: int = 0
    base_g: int = 0
    v2_w: int = 0
    v2_l: int = 0
    v2_g: int = 0
    rows: int = 0                       # soak rows folded into this pair
    v2_deck: str = ""                   # the curated deck file of this pair
    last_ts: str = ""                   # newest v2 row timestamp

    @staticmethod
    def _wr(w: int, l: int) -> Optional[float]:
        d = w + l
        return w / d if d else None

    @property
    def base_winrate(self) -> Optional[float]:
        return self._wr(self.base_w, self.base_l)

    @property
    def v2_winrate(self) -> Optional[float]:
        return self._wr(self.v2_w, self.v2_l)

    @property
    def complete(self) -> bool:
        return self.base_winrate is not None and self.v2_winrate is not None

    @property
    def margin(self) -> Optional[float]:
        """winrate(v2) - winrate(base), in [-1, 1]. None unless both sides
        have decisive games."""
        bw, vw = self.base_winrate, self.v2_winrate
        return None if bw is None or vw is None else vw - bw

    def verdict(self, band: float = NEUTRAL_BAND) -> str:
        m = self.margin
        if m is None:
            return "undecided"
        if m > band:
            return "kept"
        if m < -band:
            return "reverted"
        return "neutral"


def _gauntlet_totals(rows: list[dict]) -> dict:
    """Summed wins / losses / games / row count / newest ts of some
    gauntlet rows.

    2026-12-26: wins / losses under the no-result scoring mode
    (sim_outcomes; default 'played_only': a timed-out or clock-stopped
    game is nobody's win). Only rows that carry the counters can differ;
    an older row has no credits recorded and counts as stored.
    COMMANDER_BUILDER_NO_RESULT_SCORING=credit restores the stored pair
    for every row."""
    scored = [gauntlet_scored(r) for r in rows]
    last_ts = ""
    for r in rows:
        last_ts = _newer_ts(last_ts, r)
    return {"w": sum(w for w, _l in scored), "l": sum(l for _w, l in scored),
            "g": sum(int(r.get("games", 0) or 0) for r in rows),
            "rows": len(rows), "last_ts": last_ts}


def aggregate_gauntlet(
        rows: list[dict],
        min_games: int = 0) -> dict[tuple[str, str], GauntletPair]:
    """Group gauntlet rows into (original deck, curated deck) pairs.

    The key is ``(pair_base, test_deck of the v2 row)``: pooling every v2
    row of a ``pair_base`` summed different curated versions into one
    win rate. The base rows of a ``pair_base`` are shared by each of its
    versions. A ``pair_base`` with base rows only comes back under
    ``(pair_base, "")`` so it is still reported as incomplete; v2 rows
    without a ``test_deck`` (none are known) pool under the same key.
    Rows that name a ``[CONTROL]`` deck are left out."""
    base_rows: dict[str, list[dict]] = {}
    v2_rows: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        if int(r.get("games", 0) or 0) < min_games:
            continue
        base, role = r.get("pair_base"), r.get("role")
        test_deck = r.get("test_deck") or ""
        if not base or role not in ("base", "v2"):
            continue
        if is_control_deck(base) or is_control_deck(test_deck):
            continue
        if role == "base":
            base_rows.setdefault(base, []).append(r)
        else:
            v2_rows.setdefault((base, test_deck), []).append(r)

    keys = list(v2_rows) + [(b, "") for b in base_rows
                            if not any(k[0] == b for k in v2_rows)]
    pairs: dict[tuple[str, str], GauntletPair] = {}
    for base, version in sorted(keys):
        b = _gauntlet_totals(base_rows.get(base, []))
        v = _gauntlet_totals(v2_rows.get((base, version), []))
        pairs[(base, version)] = GauntletPair(
            pair_base=base, base_w=b["w"], base_l=b["l"], base_g=b["g"],
            v2_w=v["w"], v2_l=v["l"], v2_g=v["g"],
            rows=b["rows"] + v["rows"], v2_deck=version,
            last_ts=v["last_ts"])
    return pairs


def rows_below_min_games(rows: list[dict], min_games: int = 0) -> dict:
    """How many rows the ``--min-games`` filter drops, and their games.

    A row cut short by timeouts is short for that reason, so the count of
    dropped rows that recorded a timeout is given too."""
    dropped = [r for r in rows if int(r.get("games", 0) or 0) < min_games]
    return {
        "rows": len(dropped),
        "games": sum(int(r.get("games", 0) or 0) for r in dropped),
        "rows_with_timeouts": sum(
            1 for r in dropped if int(r.get("timeouts", 0) or 0) > 0),
    }


def gauntlet_no_result_summary(rows: list[dict], min_games: int = 0) -> dict:
    """Timeout / Forge-clock-draw totals of the gauntlet rows, split by
    role, plus how the margins were scored (2026-12-26).

    The totals cover EVERY valid row, before the ``min_games`` filter: a
    row cut short by a timeout is exactly the row that filter drops, so
    totals taken after it read zero. ``below_min_games`` says how many
    rows the filter dropped; the added-card figures (``v2_rows...``) stay
    on the rows the margins used.

    ``rows_tracked`` == 0 means no row carries the counters (all written
    before 2026-12-26): the caller then leaves the key out of the report,
    so a report over old rows is byte-identical to what it was.
    """
    valid = [r for r in rows
             if r.get("pair_base") and r.get("role") in ("base", "v2")]
    used = [r for r in valid if int(r.get("games", 0) or 0) >= min_games]
    out = sum_gauntlet_outcomes(valid)
    out["scoring"] = scoring_mode()
    out["by_role"] = {role: sum_gauntlet_outcomes(
        [r for r in valid if r.get("role") == role]) for role in ("base", "v2")}
    out["below_min_games"] = rows_below_min_games(valid, min_games)
    use = [r.get("added_card_use") for r in used if r.get("role") == "v2"]
    out["v2_rows"] = len(use)
    out["v2_rows_card_use_tracked"] = sum(1 for u in use if isinstance(u, dict))
    out["v2_rows_not_tested"] = sum(
        1 for u in use if isinstance(u, dict) and u.get("not_tested"))
    out["lines"] = gauntlet_summary_lines(out)
    if out["below_min_games"]["rows"]:
        out["lines"].append(
            "these totals cover every row, including the "
            f"{out['below_min_games']['rows']} below min_games={min_games} "
            "that the margins leave out")
    return out


def build_gauntlet_samples(
    pairs: dict[str, GauntletPair],
    decks_dirs: list[str],
    features: str = "deck_health",
) -> tuple[list[Sample], list[str], dict[str, int]]:
    """Join each complete gauntlet pair to its base deck file -> feature sample.

    Features describe the ORIGINAL (base) deck, same substrate as the A/B path,
    so the two analyses are directly comparable. ``pairs`` is keyed
    ``(pair_base, curated deck)``; one pair per base (the newest version,
    ``newest_per_base``) becomes a sample and the others are listed in
    ``skipped``.

    Returns ``(samples, skipped, missing_decks)`` where ``missing_decks``
    maps each deck filename that could NOT be found on disk to the number of
    soak rows dropped because of it. A loud per-file warning is printed to
    stderr (once per missing deck) so the exclusion is never silent."""
    samples: list[Sample] = []
    skipped: list[str] = []
    missing: dict[str, int] = {}
    chosen, superseded = newest_per_base(pairs)
    for name, p in sorted(chosen.items()):
        m = p.margin
        if m is None:
            skipped.append(f"{name} (incomplete: base or v2 has no decisive games)")
            continue
        path = _find_deck(p.pair_base, decks_dirs)
        if path is None:
            skipped.append(f"{name} (deck file not found)")
            missing[p.pair_base] = p.rows
            _warn_missing_deck(p.pair_base, p.rows)
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            skipped.append(f"{name} (unreadable)")
            continue
        feats, cluster = _featurize(text, name, features)
        samples.append(Sample(
            deck=name, margin=m, games=p.base_g + p.v2_g,
            features=feats, cluster=cluster,
        ))
    return samples, skipped + superseded, missing


# --------------------------------------------------------------------------- #
# Deck-composition features (of the ORIGINAL deck)
# --------------------------------------------------------------------------- #
_BRACKET_RE = re.compile(r"\[B(\d)\]")
_BASIC_RE = re.compile(
    r"^(\d+)\s+(?:Snow-Covered\s+)?"
    r"(?:Forest|Island|Swamp|Mountain|Plains|Wastes)\b",
    re.MULTILINE,
)

# The numeric features we regress margin on. Names are stable so a report is
# diff-able across runs.
FEATURE_NAMES: list[str] = [
    "bracket",
    "main_count",
    "basic_lands",
    "spell_density",
    "mana_sinks",
    "wincon_protection",
    "self_mill",
    "mdfc",
    "under_built_roles",      # how many roles fall short of template minimums
    "deficit_total",          # summed shortfall across roles (build headroom)
]


def _number(signal: Optional[dict], key: str) -> Optional[float]:
    """``signal[key]`` as a float; None when the signal is unavailable
    (deck_health's outage contract returns None for it) or has no such
    number."""
    if not isinstance(signal, dict):
        return None
    value = signal.get(key)
    return None if value is None else float(value)


def _role_features(health: dict) -> dict[str, Optional[float]]:
    """under_built_roles / deficit_total, or None for both when the role
    report cannot be trusted.

    Role counts come from the same card lookups as ``spell_density``.
    When those are down the role report still comes back, with every role
    counted as 0 (5 roles under-built, deficit 35 for any deck), so
    ``spell_density is None`` - deck_health's own outage signal - marks
    the role features unavailable too. An empty roles dict is the role
    report's documented degraded shape."""
    rt = health.get("role_targets")
    roles = (rt or {}).get("roles") or {}
    if health.get("spell_density") is None or not roles:
        return {"under_built_roles": None, "deficit_total": None}
    return {
        "under_built_roles": float(len(rt.get("under_built") or [])),
        "deficit_total": float(
            sum(int(v.get("deficit", 0) or 0) for v in roles.values())),
    }


def _health_features(health: dict) -> dict[str, Optional[float]]:
    sd = health.get("spell_density")
    return {
        "spell_density": _number(sd, "ratio"),
        "main_count": _number(sd, "total_main_count"),
        "mana_sinks": _number(health.get("mana_sinks"), "count"),
        "wincon_protection": _number(health.get("wincon_protection"), "count"),
        "self_mill": _number(health.get("self_mill"), "count"),
        "mdfc": _number(health.get("mdfc"), "count"),
        **_role_features(health),
    }


def deck_features(deck_text: str,
                  filename: str = "") -> dict[str, Optional[float]]:
    """Pre-sim features of a deck. Pure-offline (regex + heuristic health).

    A feature that could not be computed is None, never 0.0: no ``[Bn]``
    tag in the filename, deck_health raising, or a signal deck_health
    reports as unavailable (card data down). The analysis drops None per
    feature; a 0.0 would be read as a real measurement."""
    feats: dict[str, Optional[float]] = {name: None for name in FEATURE_NAMES}

    mb = _BRACKET_RE.search(filename)
    feats["bracket"] = float(mb.group(1)) if mb else None
    feats["basic_lands"] = float(
        sum(int(m.group(1)) for m in _BASIC_RE.finditer(deck_text))
    )

    try:
        from commander_builder.deck_health import compute_deck_health
        feats.update(_health_features(compute_deck_health(deck_text) or {}))
    except Exception as exc:
        print(f"WARNING: deck_health features unavailable for "
              f"{filename or '<deck>'}: {type(exc).__name__}: {exc}",
              file=sys.stderr)
    return feats


# --------------------------------------------------------------------------- #
# Candidate substrate 1: corpus-theme cluster labels (FP-002 reopening path)
# --------------------------------------------------------------------------- #
# Label used when the classifier can't run (module import failure, empty
# deck, no oracle snapshots resolving at all still yields a real label --
# corpus_themes degrades to goodstuff-midrange, not an error).
CLUSTER_UNCLASSIFIED = "unclassified"


def assign_cluster(deck_text: str, lookup=None) -> str:
    """Corpus-theme cluster label of a deck, via corpus_themes' OWN ladder.

    Reproduces ``corpus_themes.profile_deck`` exactly (same ``_deck_entries``
    -> ``_facts`` -> ``_classify`` pipeline, real quantities preserved) but
    from deck TEXT instead of a path, so soak-joined decks classify by
    precisely the rules that cluster the corpus. Offline by construction:
    the default lookup is corpus_themes' cache-only snapshot read.
    """
    try:
        from commander_builder import corpus_themes, dck_utils
        from commander_builder.collection import name_key
        if lookup is None:
            lookup = corpus_themes.default_lookup
        entries = list(corpus_themes._deck_entries(deck_text))
        if not entries:
            return CLUSTER_UNCLASSIFIED
        commanders = dck_utils.section_card_names(deck_text, "Commander")
        facts = corpus_themes._facts(
            entries, lookup,
            commander_keys={name_key(c) for c in commanders})
        import statistics
        cmcs = facts["cmcs"]
        role_counts = dict(facts["role_counts"])
        if "win_condition" in role_counts:
            role_counts["finisher"] = (
                role_counts.get("finisher", 0)
                + role_counts.pop("win_condition"))
        profile = corpus_themes.DeckProfile(
            filename="<soak>", role="user", commanders=commanders,
            role_counts=role_counts,
            curve=facts["curve"],
            cmc_mean=(round(statistics.fmean(cmcs), 2) if cmcs else 0.0),
            cmc_median=(round(statistics.median(cmcs), 2) if cmcs else 0.0),
            land_count=facts["land_count"],
            color_count=len(facts["colors"]),
            tribes=facts["tribes"], motifs=facts["motifs"],
            artifact_count=facts["artifact_count"],
            enchantment_count=facts["enchantment_count"],
            card_keys=facts["card_keys"],
        )
        label, _reason = corpus_themes._classify(profile)
        return label
    except Exception:
        return CLUSTER_UNCLASSIFIED


# --------------------------------------------------------------------------- #
# Candidate substrate 2: FP-015 CardScore deck-level components
# --------------------------------------------------------------------------- #
# The deck-level components bubble_analysis.score_deck exposes. Values may
# legitimately be None ("unavailable != bad" is that module's contract:
# reference_alignment needs a fetched corpus we deliberately do not fetch
# here; salt_fit needs bracket<=3 + a cached salt map). None values are
# excluded per-feature with an honest per-feature n.
CARD_SCORE_FEATURES: list[str] = [
    "cs_total",
    "cs_role_fit",
    "cs_mana_fit",
    "cs_salt_fit",
    "cs_reference_alignment",
]


def card_score_features(deck_text: str,
                        filename: str = "") -> dict[str, Optional[float]]:
    """FP-015 deck-level CardScore components for one deck.

    Calls ``bubble_analysis.score_deck`` DIRECTLY (the flag-independent
    internal entry) -- ``COMMANDER_BUILDER_CARD_SCORE`` is never read or
    flipped. ``corpus=None`` on purpose: no network corpus fetch inside a
    regression loop; the corpus-dependent components simply report None.
    Bracket comes from the ``[Bn]`` filename tag (same parse as the
    deck_health family) so salt_fit gets its bracket gate input.
    """
    feats: dict[str, Optional[float]] = {n: None for n in CARD_SCORE_FEATURES}
    try:
        from commander_builder.bubble_analysis import score_deck
        mb = _BRACKET_RE.search(filename)
        bracket = int(mb.group(1)) if mb else None
        rep = score_deck(deck_text=deck_text, corpus=None, bracket=bracket)
        feats["cs_total"] = float(rep.total)
        comps = rep.components or {}
        for comp in ("role_fit", "mana_fit", "salt_fit",
                     "reference_alignment"):
            v = (comps.get(comp) or {}).get("value")
            feats["cs_" + comp] = float(v) if v is not None else None
    except Exception:
        pass
    return feats


# --------------------------------------------------------------------------- #
# Candidate substrate 3: FP-017 cEDH tournament card statistics
# --------------------------------------------------------------------------- #
# WHY this substrate exists: FP-002 (deck_health) and FP-015 (CardScore) both
# failed their gates, and one diagnosis is that every feature we had was
# EDHREC-derived *deckbuilding preference* with no human *win* data behind it.
# edhtop16 aggregates cEDH tournament results -- real humans actually winning
# games -- so it is a genuinely NEW substrate rather than more of the same.
#
# Two hard limits, both enforced in code below rather than in prose:
#   1. BRACKET 5 ONLY. cEDH card statistics must not silently inform B2-B4
#      analysis; a non-B5 deck reports every feature as None.
#   2. CACHE-ONLY. No network fetch inside a regression loop (same rule as
#      card_score_features' `corpus=None`). Nothing cached -> None, which the
#      report renders as "unavailable", never as zero.
# It remains EXPLORATORY. Nothing here is a predictor until it passes a gate.
TOURNAMENT_FEATURES: list[str] = [
    "tt_coverage",            # share of the deck the stats even cover
    "tt_mean_presence",       # mean tournament play rate of covered cards
    "tt_staple_share",        # share of deck cards at >= 50% presence
    "tt_fringe_share",        # share of deck cards at <= 10% presence
    "tt_mean_card_winrate",   # mean entry win rate of the covered cards
]

#: A card at or above this tournament presence is a cEDH staple.
TOURNAMENT_STAPLE_FLOOR = 0.5
#: ...and at or below this, fringe among winning lists.
TOURNAMENT_FRINGE_CEILING = 0.1


def tournament_features(deck_text: str, filename: str = "",
                        lookup=None) -> dict[str, Optional[float]]:
    """FP-017 tournament card statistics projected onto one deck.

    ``lookup(commander)`` defaults to
    ``edhtop16_client.load_cached_card_stats`` -- the cache-only entry that
    NEVER touches the network. Injectable so tests run offline on synthetic
    rows.

    Returns all-None unless the deck is tagged ``[B5]``: the FP-017 scope
    gate, mirrored from ``bubble_analysis``' corpus-side gate so neither
    consumer can drift.
    """
    feats: dict[str, Optional[float]] = {n: None for n in TOURNAMENT_FEATURES}
    mb = _BRACKET_RE.search(filename)
    bracket = int(mb.group(1)) if mb else None
    try:
        from commander_builder.edhtop16_client import CEDH_BRACKET
    except Exception:
        return feats
    if bracket != CEDH_BRACKET:
        return feats  # scope gate: cEDH stats describe bracket 5 only
    try:
        from commander_builder import dck_utils
        if lookup is None:
            from commander_builder.edhtop16_client import (
                load_cached_card_stats as lookup)
        commanders = dck_utils.section_card_names(deck_text, "Commander")
        stats: dict = {}
        for cmdr in commanders:
            stats = lookup(cmdr) or {}
            if stats:
                break
        main = [n for n in dck_utils.section_card_names(deck_text, "Main")]
        if not main:
            return feats
        covered = []
        wrs = []
        for name in main:
            rec = stats.get(name.strip().lower())
            if rec is None:
                continue
            covered.append(float(rec.presence))
            wr = rec.mean_entry_win_rate
            if wr is not None:
                wrs.append(float(wr))
        feats["tt_coverage"] = len(covered) / len(main)
        if not covered:
            # Coverage 0 is a real, honest measurement; the rates over an
            # empty set are not.
            return feats
        feats["tt_mean_presence"] = sum(covered) / len(covered)
        feats["tt_staple_share"] = (
            sum(1 for p in covered if p >= TOURNAMENT_STAPLE_FLOOR)
            / len(main))
        feats["tt_fringe_share"] = (
            sum(1 for p in covered if p <= TOURNAMENT_FRINGE_CEILING)
            / len(main))
        if wrs:
            feats["tt_mean_card_winrate"] = sum(wrs) / len(wrs)
    except Exception:
        pass
    return feats


def _featurize(deck_text: str, filename: str,
               features: str) -> tuple[dict, Optional[str]]:
    """(numeric features, cluster label) for the selected substrate(s).

    ``features == "deck_health"`` runs exactly the original path (and only
    it), keeping the default output byte-identical."""
    feats: dict = {}
    cluster: Optional[str] = None
    if features in ("deck_health", "all"):
        feats.update(deck_features(deck_text, filename))
    if features in ("clusters", "all"):
        cluster = assign_cluster(deck_text)
    if features in ("card_score", "all"):
        feats.update(card_score_features(deck_text, filename))
    if features in ("tournament", "all"):
        feats.update(tournament_features(deck_text, filename))
    return feats, cluster


# --------------------------------------------------------------------------- #
# Pure-stdlib statistics
# --------------------------------------------------------------------------- #
def pearson(xs: list[float], ys: list[float]) -> Optional[float]:
    """Pearson correlation coefficient. None if undefined (n<2 or zero variance)."""
    n = len(xs)
    if n < 2 or len(ys) != n:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return sxy / math.sqrt(sxx * syy)


def t_stat(r: float, n: int) -> Optional[float]:
    """Two-sided t-statistic for a correlation (df = n-2)."""
    if n < 3 or abs(r) >= 1.0:
        return None
    return r * math.sqrt((n - 2) / (1 - r * r))


def t_crit_95(df: int) -> float:
    """Two-sided 95% t critical value for ``df`` degrees of freedom (the
    table shared with scripts/validate_card_score.py). ``inf`` for df <= 0:
    nothing is significant without a degree of freedom."""
    return _t3._t_crit(int(df))


def is_significant(t: Optional[float], n: int) -> Optional[bool]:
    """Whether a correlation's t-statistic over ``n`` points reaches the
    two-sided p < .05 level (df = n - 2). None when there is no t."""
    if t is None:
        return None
    return abs(t) >= t_crit_95(n - 2)


def available_xy(samples: list["Sample"],
                 feature: str) -> tuple[list[float], list[float]]:
    """(feature values, margins) over the samples where the feature is
    available. A missing key or a None value drops that sample for this
    feature only."""
    kept = [(float(v), s.margin) for s in samples
            if (v := s.features.get(feature)) is not None]
    return [x for x, _y in kept], [y for _x, y in kept]


def feature_correlation(samples: list["Sample"], feature: str,
                        min_n: int = 2) -> dict:
    """One feature's correlation with margin over the decks where it is
    available: n_avail, Pearson r, t (df = n_avail - 2), and whether t
    reaches the two-sided p < .05 critical value (``sig_p05``) or only the
    old |t| >= 2 mark (``abs_t_ge_2``)."""
    xs, ys = available_xy(samples, feature)
    n_avail = len(xs)
    r = pearson(xs, ys) if n_avail >= min_n else None
    t = t_stat(r, n_avail) if r is not None else None
    return {
        "feature": feature,
        "n_avail": n_avail,
        "pearson_r": None if r is None else round(r, 3),
        "t_stat": None if t is None else round(t, 2),
        "sig_p05": is_significant(t, n_avail),
        "abs_t_ge_2": t is not None and abs(t) >= 2.0,
    }


def _family_honesty(rows: list[dict]) -> dict:
    """``_honesty`` numbers for a family's ``feature_correlation`` rows."""
    return _honesty(
        sum(1 for f in rows if f["pearson_r"] is not None),
        sum(1 for f in rows if f["abs_t_ge_2"]),
        sum(1 for f in rows if f["sig_p05"]))


def _public(row: dict) -> dict:
    """A correlation row without the internal ``abs_t_ge_2`` mark."""
    return {k: v for k, v in row.items() if k != "abs_t_ge_2"}


def _ols_fit(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """Ordinary least-squares slope + intercept of ys ~ xs.

    Returns ``(slope, intercept)``. A feature with no variance (constant
    column) yields ``slope == 0.0`` and ``intercept == mean(ys)`` rather
    than a ZeroDivisionError, so a constant column is safe."""
    m = len(xs)
    if m == 0:
        return 0.0, 0.0
    mx = sum(xs) / m
    my = sum(ys) / m
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return 0.0, my
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = my - slope * mx
    return slope, intercept


def single_feature_ols(samples: list["Sample"], feature: str) -> dict:
    """Pure-stdlib single-feature OLS fit of margin on `feature`, plus a
    leave-one-out cross-validated RMSE -- the honest out-of-sample error.

    Samples where the feature is unavailable (None, or no such key) are
    dropped; they are not fitted as 0.0.

    Returns a dict with:
      "n"        : int   -- number of samples the feature is available for
      "slope"    : float -- OLS slope of margin ~ feature (0.0 when the
                            feature has no variance, so a constant column
                            is safe rather than a ZeroDivisionError)
      "intercept": float
      "r2"       : float -- coefficient of determination in [0, 1] (0.0 when
                            the feature is constant / no fit)
      "loo_rmse" : float -- root mean squared error of leave-one-out
                            predictions (refit on n-1 points, predict the
                            held-out one)
    """
    xs, ys = available_xy(samples, feature)
    n = len(xs)

    slope, intercept = _ols_fit(xs, ys)

    # r2: 1 - SS_res / SS_tot, clamped to [0, 1]. SS_tot == 0 (or a constant
    # feature giving slope 0) -> no fit -> r2 = 0.0.
    if n == 0:
        return {"n": 0, "slope": 0.0, "intercept": 0.0, "r2": 0.0, "loo_rmse": 0.0}
    my = sum(ys) / n
    ss_tot = sum((y - my) ** 2 for y in ys)
    if ss_tot == 0:
        r2 = 0.0
    else:
        ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
        r2 = 1.0 - ss_res / ss_tot
        r2 = max(0.0, min(1.0, r2))

    # Leave-one-out RMSE: refit on the other n-1 points, predict the held-out
    # one. Needs at least 3 points to leave one out and still fit a line.
    if n < 3:
        loo_rmse = 0.0
    else:
        sq_err = 0.0
        for i in range(n):
            xs_i = xs[:i] + xs[i + 1:]
            ys_i = ys[:i] + ys[i + 1:]
            s_i, b_i = _ols_fit(xs_i, ys_i)
            pred = s_i * xs[i] + b_i
            sq_err += (ys[i] - pred) ** 2
        loo_rmse = math.sqrt(sq_err / n)

    return {
        "n": n,
        "slope": slope,
        "intercept": intercept,
        "r2": r2,
        "loo_rmse": loo_rmse,
    }


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #
@dataclass
class Sample:
    deck: str
    margin: float
    games: int
    # None = the feature is unavailable for this deck (never 0.0).
    features: dict[str, Optional[float]] = field(default_factory=dict)
    cluster: Optional[str] = None   # corpus-theme label (--features clusters)


def _find_deck(filename: str, decks_dirs: list[str]) -> Optional[str]:
    """First existing path for `filename` across the search dirs."""
    for d in decks_dirs:
        cand = os.path.join(d, filename)
        if os.path.exists(cand):
            return cand
    return None


def _warn_missing_deck(filename: str, rows_dropped: int) -> None:
    """Loud, per-file stderr warning for a soak row whose deck left the disk.

    Rows referencing a vanished deck (renamed/pruned from the library, e.g.
    '[USER] Black Mage Blitz SPDET5-931 [B4].dck') are EXCLUDED from the
    regression -- that is correct (we cannot feature a deck we cannot read),
    but it must never be silent, or n quietly shrinks between runs."""
    print(f"WARNING: deck file not found: {filename!r} -- "
          f"excluding {rows_dropped} soak row(s) from the analysis",
          file=sys.stderr)


def build_samples(
    pairs: dict[str, Pair],
    decks_dirs: list[str],
    features: str = "deck_health",
) -> tuple[list[Sample], list[str], dict[str, int]]:
    """Join each decided pair to its original deck file -> feature sample.

    `pairs` is keyed (original, curated deck); one pair per original (the
    newest version, `newest_per_base`) becomes a sample and the others are
    listed in `skipped`.

    `decks_dirs` is a search path; the first dir containing the deck wins.
    Returns (samples, skipped, missing_decks) where `skipped` notes pairs we
    couldn't feature (missing deck file or no decisive games) and
    `missing_decks` maps each deck file absent from disk to the number of
    soak rows dropped because of it (also warned loudly on stderr, once per
    missing deck)."""
    samples: list[Sample] = []
    skipped: list[str] = []
    missing: dict[str, int] = {}
    chosen, superseded = newest_per_base(pairs)
    for name, p in sorted(chosen.items()):
        m = p.margin
        if m is None:
            skipped.append(f"{name} (no decisive games)")
            continue
        path = _find_deck(p.deck_a, decks_dirs)
        if path is None:
            skipped.append(f"{name} (deck file not found)")
            missing[p.deck_a] = p.rows
            _warn_missing_deck(p.deck_a, p.rows)
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            skipped.append(f"{name} (unreadable)")
            continue
        feats, cluster = _featurize(text, name, features)
        samples.append(Sample(
            deck=name, margin=m, games=p.games,
            features=feats, cluster=cluster,
        ))
    return samples, skipped + superseded, missing


def analyze(samples: list[Sample],
            feature_names: Optional[list[str]] = None) -> dict:
    """Per-feature correlation of deck traits with curator improvement margin.

    ``feature_names`` defaults to the deck_health family; pass ``[]`` when
    another substrate is the only one under test so no all-NA deck_health
    table is emitted.

    Each feature correlates over only the decks where it is available
    (None is dropped, never read as 0.0); ``n_avail`` is that per-feature
    n, and ``sig_p05`` says whether t reaches the two-sided 95% critical
    value for df = n_avail - 2."""
    if feature_names is None:
        feature_names = FEATURE_NAMES
    margins = [s.margin for s in samples]
    n = len(samples)
    out_feats = [_public(feature_correlation(samples, fname))
                 for fname in feature_names]
    out_feats.sort(key=lambda d: abs(d["pearson_r"] or 0.0), reverse=True)

    verdicts = {"kept": 0, "reverted": 0, "neutral": 0}
    for s in samples:
        if s.margin > NEUTRAL_BAND:
            verdicts["kept"] += 1
        elif s.margin < -NEUTRAL_BAND:
            verdicts["reverted"] += 1
        else:
            verdicts["neutral"] += 1

    mean_margin = sum(margins) / n if n else 0.0
    return {
        "n_decks": n,
        "total_games": sum(s.games for s in samples),
        "mean_margin": round(mean_margin, 4),
        "verdicts": verdicts,
        "feature_correlations": out_feats,
    }


def _honesty(n_tested: int, n_abs_t_ge_2: int, n_p05: int) -> dict:
    """Multiple-testing honesty numbers for one feature family.

    FP-002's own history is the reason this is mandatory: at n=66 a lone
    wincon_protection hit (1 of 10 features at p<.05, expected false
    positives 0.5) looked like signal and was refuted at n=93. Every
    family's report therefore states how many tests were run and how many
    hits pure chance would produce.

    ``hits_p05_two_sided`` is the count to read: tests whose |t| reaches
    the two-sided 95% t critical value for their own df = n - 2. It is the
    one that matches ``expected_false_positives_p05``.
    ``hits_abs_t_ge_2`` keeps its old meaning (|t| >= 2 at any n) for
    readers of earlier reports; at small n that mark is far looser than
    p < .05 (p = .14 at n = 5), so it overstates the hits."""
    return {
        "features_tested": n_tested,
        "expected_false_positives_p05": round(0.05 * n_tested, 2),
        "hits_abs_t_ge_2": n_abs_t_ge_2,
        "hits_p05_two_sided": n_p05,
    }


def _honesty_line(family: str, h: dict) -> str:
    return (f"  multiple-testing honesty ({family}): "
            f"{h['features_tested']} feature(s) tested; expect "
            f"~{h['expected_false_positives_p05']:.2f} false positive(s) at "
            f"p<.05 by chance alone; observed p<.05 hits (two-sided, t "
            f"critical value for df=n-2): {h['hits_p05_two_sided']}")


def analyze_clusters(samples: list[Sample],
                     min_n: int = CLUSTER_MIN_N) -> dict:
    """One-vs-rest corpus-theme cluster indicators vs curator margin.

    Each cluster with >= ``min_n`` member decks becomes a 0/1 indicator;
    Pearson on a binary x IS the point-biserial correlation, so the
    existing r/t machinery applies unchanged. Thinner clusters lump into
    "other" (reported, and tested as its own indicator when big enough)."""
    n = len(samples)
    margins = [s.margin for s in samples]
    counts: dict[str, int] = {}
    for s in samples:
        label = s.cluster or CLUSTER_UNCLASSIFIED
        counts[label] = counts.get(label, 0) + 1
    keep = {c for c, k in counts.items() if k >= min_n}
    lumped = sorted(c for c in counts if c not in keep)

    def group_of(s: Sample) -> str:
        label = s.cluster or CLUSTER_UNCLASSIFIED
        return label if label in keep else "other"

    groups: dict[str, list[Sample]] = {}
    for s in samples:
        groups.setdefault(group_of(s), []).append(s)

    out: list[dict] = []
    n_tested = 0
    n_abs_t_ge_2 = 0
    n_p05 = 0
    for label in sorted(groups, key=lambda g: (-len(groups[g]), g)):
        members = groups[label]
        k = len(members)
        mean_m = sum(m.margin for m in members) / k
        r = t = None
        if k >= min_n:
            xs = [1.0 if group_of(s) == label else 0.0 for s in samples]
            r = pearson(xs, margins)      # None when indicator has no variance
            if r is not None:
                n_tested += 1
                t = t_stat(r, n)
                n_abs_t_ge_2 += int(t is not None and abs(t) >= 2.0)
                n_p05 += int(bool(is_significant(t, n)))
        out.append({
            "cluster": label,
            "n": k,
            "mean_margin": round(mean_m, 4),
            "pearson_r": None if r is None else round(r, 3),
            "t_stat": None if t is None else round(t, 2),
            "sig_p05": is_significant(t, n),
        })
    return {
        "min_cluster_n": min_n,
        "lumped_into_other": lumped,
        "clusters": out,
        "multiple_testing": _honesty(n_tested, n_abs_t_ge_2, n_p05),
    }


def analyze_card_score(samples: list[Sample]) -> dict:
    """FP-015 deck-level CardScore components vs curator margin.

    A component can be None for some decks ("unavailable != bad"), so each
    feature correlates over only the decks where it computed, with that
    per-feature n reported honestly (r needs n>=3 for a t-stat anyway)."""
    rows = [feature_correlation(samples, fname, min_n=3)
            for fname in CARD_SCORE_FEATURES]
    rows.sort(key=lambda d: abs(d["pearson_r"] or 0.0), reverse=True)
    return {
        "features": [_public(f) for f in rows],
        "multiple_testing": _family_honesty(rows),
    }


def analyze_tournament(samples: list[Sample]) -> dict:
    """FP-017 cEDH tournament card statistics vs curator margin.

    Same per-feature-n discipline as ``analyze_card_score`` (None means
    "unavailable", never 0), plus an explicit ``n_bracket5`` count: the
    scope gate means a soak made entirely of B3 decks yields n_avail 0
    everywhere, and the report must say WHY rather than looking broken.
    Exploratory by construction -- see the module docstring."""
    n_b5 = sum(1 for s in samples
               if s.features.get("tt_coverage") is not None)
    rows = [feature_correlation(samples, fname, min_n=3)
            for fname in TOURNAMENT_FEATURES]
    rows.sort(key=lambda d: abs(d["pearson_r"] or 0.0), reverse=True)
    return {
        "features": [_public(f) for f in rows],
        "n_bracket5_decks": n_b5,
        "n_decks": len(samples),
        "scope_note": (
            "cEDH tournament data describes BRACKET-5 humans only; decks "
            "not tagged [B5] are excluded by design, not by accident. "
            "Exploratory source, not a validated predictor."),
        "multiple_testing": _family_honesty(rows),
    }


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--inbox", default=DEFAULT_INBOX or None,
                    required=not DEFAULT_INBOX,
                    help=f"dir holding the soak JSONL rows (default: ${INBOX_ENV}; "
                         f"required when that is not set)")
    ap.add_argument("--mode", choices=("ab", "gauntlet"), default="ab",
                    help="ab = v1-vs-v2-in-pod (*throughput*.jsonl); "
                         "gauntlet = each deck vs a fixed gauntlet, unconfounded "
                         "(*gauntlet*.jsonl). Default ab.")
    ap.add_argument("--decks", default=None, action="append",
                    help="dir holding deck .dck files; repeatable (search path). "
                         "Default: <inbox>/{box2_decks,popular_decks,new_decks} "
                         "+ the repo's vendor/forge user decks.")
    ap.add_argument("--min-games", type=int, default=40,
                    help="only aggregate rows with >= this many games (default 40)")
    ap.add_argument("--features", choices=FEATURE_FAMILIES,
                    default="deck_health",
                    help="feature substrate to regress margin on: deck_health "
                         "(default; the original 10 features, byte-identical "
                         "output), clusters (corpus-theme labels, one-vs-rest), "
                         "card_score (FP-015 deck-level components), "
                         "tournament (FP-017 cEDH card stats; BRACKET-5 decks "
                         "only, cache-only, exploratory), or all.")
    ap.add_argument("--comparable-era-only", action="store_true",
                    help="use only rows measured in the comparable era (era 6, "
                         "sims run from 2027-01-01: wins mapped by seat "
                         "position, crashes and true draws counted as draws). "
                         "Older and undated rows are left out and counted. "
                         "Default: every row is pooled, with a NOTE when the "
                         "pool mixes the two.")
    ap.add_argument("--json", action="store_true", help="emit JSON instead of text")
    args = ap.parse_args(argv)

    if args.decks:
        decks_dirs = args.decks
    else:
        repo_decks = os.path.join(os.path.dirname(__file__), "..", "vendor",
                                  "forge", "userdata", "decks", "commander")
        decks_dirs = [os.path.join(args.inbox, sub) for sub in
                      ("box2_decks", "popular_decks", "new_decks",
                       "gauntlet_decks", "control_decks")]
        decks_dirs.append(repo_decks)
    pattern = ("*gauntlet*.jsonl" if args.mode == "gauntlet"
               else "*throughput*.jsonl")
    rows, duplicate_rows = dedupe_rows(read_rows(args.inbox, pattern))
    # 2027-01-01. Era 6 changed what counts as a game result; a soak row
    # is classified by when its sim ran. Opt-in filter, default unchanged.
    era_dropped = 0
    if args.comparable_era_only:
        kept_rows = [r for r in rows if is_comparable_era_row(r)]
        era_dropped = len(rows) - len(kept_rows)
        rows = kept_rows
    control_rows = count_control_rows(rows)
    if args.mode == "gauntlet":
        pairs = aggregate_gauntlet(rows, min_games=args.min_games)
        samples, skipped, missing = build_gauntlet_samples(
            pairs, decks_dirs, features=args.features)
    else:
        pairs = aggregate_pairs(rows, min_games=args.min_games)
        samples, skipped, missing = build_samples(
            pairs, decks_dirs, features=args.features)
    dh_active = args.features in ("deck_health", "all")
    report = analyze(samples, feature_names=None if dh_active else [])
    report["mode"] = args.mode
    report["skipped"] = skipped
    report["min_games"] = args.min_games
    # Added only when the filter dropped something, so a report where it
    # dropped nothing stays byte-identical.
    below = rows_below_min_games(rows, args.min_games)
    if below["rows"]:
        report["rows_below_min_games"] = below
    report["missing_deck_files"] = missing            # {deck: rows dropped}
    report["missing_deck_rows_dropped"] = sum(missing.values())
    # Both added only when non-zero, like rows_below_min_games above.
    if duplicate_rows:
        report["duplicate_rows_ignored"] = duplicate_rows
    if control_rows:
        report["control_rows_excluded"] = control_rows
    if args.features != "deck_health":
        # New-substrate reports only; the default report keys stay pinned
        # byte-identical (tests assert this).
        report["features"] = args.features
        if dh_active:
            fam = report["feature_correlations"]
            report["deck_health_multiple_testing"] = _honesty(
                sum(1 for f in fam if f["pearson_r"] is not None),
                sum(1 for f in fam
                    if f["t_stat"] is not None and abs(f["t_stat"]) >= 2.0),
                sum(1 for f in fam if f["sig_p05"]))
        if args.features in ("clusters", "all"):
            report["cluster_analysis"] = analyze_clusters(samples)
        if args.features in ("card_score", "all"):
            report["card_score_analysis"] = analyze_card_score(samples)
        if args.features in ("tournament", "all"):
            report["tournament_analysis"] = analyze_tournament(samples)

    # 2026-12-20 (BR-D1). The figures pool every soak row; the key is
    # added ONLY when the rows mix bracket-rules versions or sim pilots,
    # so an unmixed report stays byte-identical to what it was.
    stamps = row_stamp_summary(rows)
    if stamps["notes"]:
        report["row_stamps"] = stamps

    # 2027-01-01. Same contract for measurement eras: the key is added
    # ONLY when the pool mixes comparable rows with older ones, or when
    # the era filter was asked for.
    eras = row_era_summary(rows)
    if eras["notes"]:
        report["measurement_eras"] = eras
    if args.comparable_era_only:
        report["era_filter"] = {
            "comparable_era": eras["comparable_era"],
            "dropped_rows": era_dropped,
        }

    # 2026-12-26. Timeouts and Forge clock draws of the gauntlet rows.
    # The key is added ONLY when a row carries the counters, so a report
    # over older rows stays byte-identical.
    no_result = (gauntlet_no_result_summary(rows, args.min_games)
                 if args.mode == "gauntlet" else None)
    if no_result is not None and no_result["rows_tracked"]:
        report["no_result_games"] = no_result
    else:
        no_result = None

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    margin_desc = ("winrate(v2)-winrate(base) vs fixed gauntlet"
                   if args.mode == "gauntlet" else "per-deck win-rate delta")
    feat_tag = ("" if args.features == "deck_health"
                else f", features={args.features}")
    print(f"FP-002 margin analysis  (mode={args.mode}, "
          f"min_games={args.min_games}{feat_tag})")
    print(f"  decks: {report['n_decks']}   games: {report['total_games']}")
    print(f"  mean curator margin: {report['mean_margin']:+.4f}  "
          f"(>0 = curation helps; {margin_desc})")
    if below["rows"]:
        print(f"  min_games={args.min_games} dropped {below['rows']} row(s) "
              f"({below['games']} games), {below['rows_with_timeouts']} of "
              f"them with a recorded timeout")
    if duplicate_rows:
        print(f"  {duplicate_rows} duplicate soak row(s) ignored (the same "
              f"row in more than one file)")
    if control_rows:
        print(f"  {control_rows} row(s) against a [CONTROL] deck left out")
    for note in stamps["notes"]:
        print(f"  NOTE: {note}")
    for note in eras["notes"]:
        print(f"  NOTE: {note}")
    if args.comparable_era_only:
        print(f"  --comparable-era-only: {era_dropped} row(s) from before "
              f"measurement era {eras['comparable_era']} (or undated) left out")
    if no_result is not None:
        for line in no_result["lines"]:
            print(f"  {line}")
        print(f"  margins score those games as: {no_result['scoring']} "
              f"(COMMANDER_BUILDER_NO_RESULT_SCORING; played_only = a "
              f"timed-out or clock-stopped game is nobody's win)")
        if no_result["v2_rows"]:
            print(f"  added-card use (v2 rows): "
                  f"{no_result['v2_rows_card_use_tracked']} of "
                  f"{no_result['v2_rows']} tracked, "
                  f"{no_result['v2_rows_not_tested']} NOT TESTED (an added "
                  f"card was never played in that row's games; the margin "
                  f"still counts those rows)")
    v = report["verdicts"]
    print(f"  per-deck verdicts: kept={v['kept']}  "
          f"reverted={v['reverted']}  neutral={v['neutral']}")
    if dh_active:
        print(f"\n  feature -> margin correlation (|r| desc, "
              f"n={report['n_decks']} decks):")
        for f in report["feature_correlations"]:
            r = f["pearson_r"]
            t = f["t_stat"]
            bar = ""
            if r is not None:
                star = "*" if f["sig_p05"] else " "
                bar = f"r={r:+.3f}  t={t if t is not None else 'NA':>6}  {star}"
            elif f["n_avail"] == 0:
                bar = "unavailable (computed for 0 decks)"
            else:
                bar = "r=  NA   (no variance)"
            # Said only when the feature is missing for some decks, so a
            # fully-available table reads as before.
            partial = ("" if f["n_avail"] in (0, report["n_decks"])
                       else f"  (n={f['n_avail']}: unavailable for "
                            f"{report['n_decks'] - f['n_avail']} deck(s))")
            print(f"    {f['feature']:<20} {bar}{partial}")
        if "deck_health_multiple_testing" in report:
            print(_honesty_line("deck_health",
                                report["deck_health_multiple_testing"]))
    if "cluster_analysis" in report:
        ca = report["cluster_analysis"]
        print(f"\n  corpus-theme cluster -> margin (one-vs-rest point-"
              f"biserial; indicator tested at n>={ca['min_cluster_n']}, "
              f"n={report['n_decks']} decks):")
        for c in ca["clusters"]:
            r, t = c["pearson_r"], c["t_stat"]
            if r is not None:
                star = "*" if c["sig_p05"] else " "
                stat = f"r={r:+.3f}  t={t if t is not None else 'NA':>6}  {star}"
            elif c["n"] < ca["min_cluster_n"]:
                stat = "(below min n -- reported, not tested)"
            else:
                stat = "r=  NA   (no variance)"
            print(f"    {c['cluster']:<24} n={c['n']:>3}  "
                  f"mean_margin={c['mean_margin']:+.4f}  {stat}")
        if ca["lumped_into_other"]:
            print(f"    'other' lumps {len(ca['lumped_into_other'])} small "
                  "cluster(s): " + ", ".join(ca["lumped_into_other"]))
        print(_honesty_line("clusters", ca["multiple_testing"]))
    if "card_score_analysis" in report:
        cs = report["card_score_analysis"]
        print("\n  CardScore deck-level component -> margin "
              "(|r| desc; n = decks where the component computed):")
        for f in cs["features"]:
            r, t = f["pearson_r"], f["t_stat"]
            if r is not None:
                star = "*" if f["sig_p05"] else " "
                stat = f"r={r:+.3f}  t={t if t is not None else 'NA':>6}  {star}"
            elif f["n_avail"] == 0:
                stat = "unavailable (computed for 0 decks)"
            else:
                stat = "r=  NA   (no variance or n<3)"
            print(f"    {f['feature']:<24} n={f['n_avail']:>3}  {stat}")
        print(_honesty_line("card_score", cs["multiple_testing"]))
    if "tournament_analysis" in report:
        ta = report["tournament_analysis"]
        print("\n  FP-017 cEDH tournament card stats -> margin "
              f"(bracket-5 decks: {ta['n_bracket5_decks']}/{ta['n_decks']}):")
        if not ta["n_bracket5_decks"]:
            print("    no bracket-5 decks in this sample - every feature is "
                  "unavailable BY DESIGN (cEDH data is gated to B5)")
        for f in ta["features"]:
            r, t = f["pearson_r"], f["t_stat"]
            if r is not None:
                star = "*" if f["sig_p05"] else " "
                stat = f"r={r:+.3f}  t={t if t is not None else 'NA':>6}  {star}"
            elif f["n_avail"] == 0:
                stat = "unavailable (computed for 0 decks)"
            else:
                stat = "r=  NA   (no variance or n<3)"
            print(f"    {f['feature']:<24} n={f['n_avail']:>3}  {stat}")
        print(_honesty_line("tournament", ta["multiple_testing"]))
        print(f"    scope: {ta['scope_note']}")
    if skipped:
        print(f"\n  skipped {len(skipped)} pair(s): "
              + "; ".join(skipped[:6]) + ("..." if len(skipped) > 6 else ""))
    if missing:
        print(f"\n  WARNING: {len(missing)} deck file(s) missing from disk -> "
              f"{report['missing_deck_rows_dropped']} soak row(s) EXCLUDED "
              f"(see stderr for per-file detail)")
    print("\n  note: * = two-sided p<.05: |t| reaches the t critical value "
          "for that row's df = n-2 (12.706 at n=3, 2.776 at n=6, 2.228 at "
          "n=12, 2.048 at n=30), not the |t|>2 shortcut. With ~30 decks this "
          "is exploratory.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
