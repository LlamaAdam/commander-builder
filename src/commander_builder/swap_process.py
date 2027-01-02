"""The deck owner's swap evaluation process, loaded from YAML.

2026-12-26. The owner wrote down, as a machine-readable file, the twelve
steps he runs for every card in and every card out ("Lessons from the
decks I built"): load the commander, read both cards from oracle text,
tag roles, hold category floors, hard protections, trap checks, value
math, quadrants, EDHREC lift as an idea filter only, a combo check with
an outcome and a label, bracket / ownership / price, and a verdict with
a confidence. Plus a brackets table, known cases and process rules.

That file is ``data/swap_process.yaml`` (his wording, verbatim, below a
provenance header) and this module is the one place that reads it. It
does three things:

* parses and validates it LOUDLY (``SwapProcessError`` names the step,
  key or bracket field at fault): unknown keys, a missing or misordered
  step, a floor above its target, and a brackets table that disagrees
  with ``bracket_rules.BRACKETS`` (the repo's one bracket table) are all
  errors, never a silent fallback. A disagreement names both values.
* renders the advisor block (``advisor_block``) that goes into the
  Claude advisor's system prompt next to the user-rules block, and the
  judge block (``judge_block``) for the deck judge;
* records, in ``SPEC_COVERAGE``, which item of the file is checked in
  code (``swap_process_guards``, ``swap_combo_check``) and which reaches
  the model as text only.

WHY A SECOND FILE AND NOT MORE ``user_rules``. The two files are the
owner's, written at different times in different shapes: ``user_rules``
is a flat list of guards and signals; this one is an ordered procedure
with tables. Folding one into the other would rewrite his text.

STYLE RULE. The file's ``process_rules`` carry
``style: {em_dash: false, en_dash: false, curly_quotes: false}``. Every
string this module and the new check modules generate for the owner goes
through :func:`plain`, and the advisor and judge blocks tell the model
to follow the same rule.
"""
from __future__ import annotations

import copy
import functools
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

DEFAULT_SPEC_PATH = Path(__file__).parent / "data" / "swap_process.yaml"

#: Point this at a personal copy to override the packaged file (same
#: convention as COMMANDER_BUILDER_USER_RULES).
OVERRIDE_ENV_VAR = "COMMANDER_BUILDER_SWAP_PROCESS"

#: The twelve steps, in the order the file must list them. The checks
#: read steps by these names, so a renamed step is an error, not a
#: step the code quietly stops reading.
STEP_NAMES = (
    "load_commander", "read_cards", "tag_roles", "category_floors",
    "hard_protections", "trap_check", "value_math", "quadrant_theory",
    "data_filter", "combo_check", "bracket_ownership_price", "verdict",
)

#: Keys each step may carry besides ``id`` and ``name`` (the keys of the
#: owner's 2026-12-25 file). A key outside its step's set is a typo or a
#: new idea the code does not know about; either way the owner hears it.
STEP_KEYS: dict[str, frozenset[str]] = {
    "load_commander": frozenset({"do", "flags"}),
    "read_cards": frozenset({"do", "fields", "never"}),
    "tag_roles": frozenset({"tags", "multi_tag", "rule"}),
    "category_floors": frozenset({"targets", "floors", "lands", "reject_if"}),
    "hard_protections": frozenset({"reject_cut_if"}),
    "trap_check": frozenset({"checks"}),
    "value_math": frozenset({"units", "board_states", "also_record",
                             "draw_odds_reference_99_cards_12_seen_by_t5",
                             "doubler_vs_payoff"}),
    "quadrant_theory": frozenset({"quadrants", "prefer", "flag_if", "flag_exempt_tags",
                                  "dead_in_hand_test", "prefer_floor_over_ceiling"}),
    "data_filter": frozenset({"source", "metric", "pages", "use_as", "never",
                              "flag_low_sample", "new_card_no_data"}),
    "combo_check": frozenset({"tool", "input", "per_combo_report",
                              "outcome_alone_values", "verdict_labels"}),
    "bracket_ownership_price": frozenset({"do"}),
    "verdict": frozenset({"output", "judgment_call_output", "log", "only_recommend_if"}),
}

#: Role tags the code can assign (``swap_process_guards.role_tags``).
ROLE_TAGS = ("ramp", "fixing", "draw", "removal", "wipe", "protection",
             "plan", "engine", "graveyard_hate", "land")

#: ``category_floors`` keys -> the role tag each counts.
FLOOR_CATEGORY_TAG = {"ramp": "ramp", "draw": "draw", "removal": "removal",
                      "wipes": "wipe", "graveyard_hate": "graveyard_hate",
                      # Owner decision 2026-12-26: a land floor (35, target
                      # 37). Counted like the health grade and the build
                      # shape line count lands: by FRONT face, one per copy;
                      # a spell-front MDFC land is not a land here.
                      "lands": "land"}

#: The values the combo check emits; the file must list exactly these.
OUTCOME_ALONE_VALUES = ("wins", "locks", "loop_no_win")
VERDICT_LABELS = ("official_text", "common_reading", "gray_area")

#: Trap checks the code knows by name (one of them is checked in code).
TRAP_CHECKS = (
    "bad_interaction_with_commander_trigger", "gives_opponents_resources",
    "legend_rule_on_copy_effects", "exact_trigger_condition_met_in_practice",
    "breaks_deck_rules",
)

_TOP_KEYS = frozenset({"schema_version", "swap_process", "brackets",
                       "known_cases", "process_rules"})
_BRACKET_TOP_KEYS = frozenset({"rules_version", "overrides", "intent_rule",
                               "opponent_card_combos", "commander_plus_one_card",
                               "spellbook", 1, 2, 3, 4, 5})
_BRACKET_FIELDS = frozenset({"name", "game_changers", "game_changers_max",
                             "fast_mana_gcs_max", "two_card_combos",
                             "extra_turns_max", "mld", "restrictions"})
_CASE_KEYS = frozenset({"combo", "card", "deck", "outcome_alone", "label",
                        "action", "becomes_win_with", "bracket", "lesson"})
_STYLE_KEYS = ("em_dash", "en_dash", "curly_quotes")


class SwapProcessError(ValueError):
    """The swap process file is unreadable or breaks its own schema."""


# ---------------------------------------------------------------------------
# The style rule
# ---------------------------------------------------------------------------

_GLYPHS = {
    "\u2014": "-",   # em dash
    "\u2013": "-",   # en dash
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
}
_GLYPH_RE = re.compile("|".join(map(re.escape, _GLYPHS)))


def plain(text: str) -> str:
    """``text`` with em / en dashes and curly quotes made plain ASCII
    (the owner's style rule). Applied to every owner-facing line the new
    swap-process paths generate, oracle quotes included."""
    return _GLYPH_RE.sub(lambda m: _GLYPHS[m.group(0)], str(text))


def breaks_style(text: str) -> list[str]:
    """The banned glyphs present in ``text`` (empty when it is clean)."""
    return sorted(set(_GLYPH_RE.findall(str(text))))


# ---------------------------------------------------------------------------
# The parsed file
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Step:
    id: int
    name: str
    body: dict


@dataclass(frozen=True)
class KnownCase:
    combo: tuple[str, ...] = ()
    card: str = ""
    deck: str = ""
    outcome_alone: str = ""
    label: str = ""
    action: str = ""
    becomes_win_with: tuple[str, ...] = ()
    bracket: Optional[int] = None
    lesson: str = ""


@dataclass(frozen=True)
class SwapProcess:
    schema_version: int
    #: The ``# version:`` header line of the owner's file, when present.
    version: Optional[str]
    steps: tuple[Step, ...]
    targets: dict[str, int]
    floors: dict[str, int]
    protections: tuple[str, ...]
    trap_checks: tuple[str, ...]
    brackets: dict
    known_cases: tuple[KnownCase, ...]
    process_rules: tuple[Any, ...]
    style: dict[str, bool] = field(default_factory=dict)

    def step(self, name: str) -> Step:
        for s in self.steps:
            if s.name == name:
                return s
        raise KeyError(name)

    @property
    def role_tags(self) -> tuple[str, ...]:
        return tuple(self.step("tag_roles").body.get("tags") or ())

    @property
    def commander_plus_one_label(self) -> str:
        cp1 = self.brackets.get("commander_plus_one_card") or {}
        return str(cp1.get("label") or "common_reading")

    def combo_cases(self) -> tuple[KnownCase, ...]:
        return tuple(c for c in self.known_cases if c.combo)

    def card_cases(self) -> tuple[KnownCase, ...]:
        return tuple(c for c in self.known_cases if c.card)


def spec_path() -> Path:
    """Resolved at CALL time so a test monkeypatch of the env var works."""
    override = os.environ.get(OVERRIDE_ENV_VAR)
    return Path(override) if override else DEFAULT_SPEC_PATH


def _fail(msg: str) -> None:
    raise SwapProcessError(f"swap process: {msg}")


def _parse_steps(doc: dict) -> tuple[Step, ...]:
    sp = doc.get("swap_process")
    if not isinstance(sp, dict):
        _fail("`swap_process` must be a mapping with `run_order` and `steps`")
    unknown = set(sp) - {"run_order", "steps"}
    if unknown:
        _fail(f"unknown key(s) under `swap_process`: {', '.join(sorted(map(str, unknown)))}")
    if sp.get("run_order") != "strict":
        _fail(f"`swap_process.run_order` must be `strict`, got {sp.get('run_order')!r}")
    raw = sp.get("steps")
    if not isinstance(raw, list):
        _fail("`swap_process.steps` must be a list")
    steps: list[Step] = []
    for pos, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            _fail(f"step at position {pos} is not a mapping")
        sid, name = entry.get("id"), entry.get("name")
        if not isinstance(sid, int) or isinstance(sid, bool):
            _fail(f"step at position {pos} has no integer `id`")
        if sid != pos:
            _fail(f"step `{name}` has id {sid} at position {pos}; steps must be "
                  f"numbered 1 to {len(STEP_NAMES)} in order")
        if pos > len(STEP_NAMES):
            _fail(f"step {sid} (`{name}`) is beyond the {len(STEP_NAMES)} steps the code knows")
        want = STEP_NAMES[pos - 1]
        if name != want:
            _fail(f"step {sid} is named `{name}`; the code expects `{want}` there")
        body = {k: v for k, v in entry.items() if k not in ("id", "name")}
        extra = set(body) - STEP_KEYS[name]
        if extra:
            _fail(f"step {sid} (`{name}`) has unknown key(s): {', '.join(sorted(map(str, extra)))}")
        steps.append(Step(sid, name, body))
    if len(steps) != len(STEP_NAMES):
        missing = [f"{i} ({n})" for i, n in enumerate(STEP_NAMES, start=1)][len(steps):]
        _fail(f"missing step id(s): {', '.join(missing)}")
    return tuple(steps)


def _int_table(step: Step, key: str) -> dict[str, int]:
    table = step.body.get(key)
    if not isinstance(table, dict):
        _fail(f"step {step.id} (`{step.name}`) `{key}` must be a mapping")
    out: dict[str, int] = {}
    for cat, val in table.items():
        if cat not in FLOOR_CATEGORY_TAG:
            _fail(f"step {step.id} `{key}` has unknown category `{cat}` "
                  f"(known: {', '.join(FLOOR_CATEGORY_TAG)})")
        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            _fail(f"step {step.id} `{key}.{cat}` must be a whole number, got {val!r}")
        out[str(cat)] = val
    return out


def _check_steps(steps: tuple[Step, ...]) -> tuple[dict, dict, tuple, tuple]:
    by = {s.name: s for s in steps}
    tags = by["tag_roles"].body.get("tags") or []
    unknown = [t for t in tags if t not in ROLE_TAGS]
    if unknown:
        _fail(f"step 3 (`tag_roles`) has tag(s) the code cannot assign: {', '.join(map(str, unknown))}")
    floors_step = by["category_floors"]
    targets = _int_table(floors_step, "targets")
    floors = _int_table(floors_step, "floors")
    for cat, floor in floors.items():
        if cat not in targets:
            _fail(f"step 4 floor `{cat}` has no target")
        if floor > targets[cat]:
            _fail(f"step 4 floor for `{cat}` is {floor}, above its target {targets[cat]}")
    prot = by["hard_protections"].body.get("reject_cut_if")
    if not isinstance(prot, list) or not all(isinstance(p, str) and p.strip() for p in prot):
        _fail("step 5 (`hard_protections`) `reject_cut_if` must be a list of rule strings")
    checks = by["trap_check"].body.get("checks")
    if not isinstance(checks, list) or not checks:
        _fail("step 6 (`trap_check`) `checks` must be a non-empty list")
    bad = [c for c in checks if c not in TRAP_CHECKS]
    if bad:
        _fail(f"step 6 has unknown trap check(s): {', '.join(map(str, bad))}")
    combo = by["combo_check"].body
    if tuple(combo.get("outcome_alone_values") or ()) != OUTCOME_ALONE_VALUES:
        _fail(f"step 10 `outcome_alone_values` is {combo.get('outcome_alone_values')!r}; "
              f"the combo check emits {list(OUTCOME_ALONE_VALUES)}")
    if tuple(combo.get("verdict_labels") or ()) != VERDICT_LABELS:
        _fail(f"step 10 `verdict_labels` is {combo.get('verdict_labels')!r}; "
              f"the combo check emits {list(VERDICT_LABELS)}")
    return targets, floors, tuple(p.strip() for p in prot), tuple(checks)


def _check_brackets(raw: Any) -> dict:
    """Every field the file states must agree with ``bracket_rules``."""
    from . import bracket_rules as br
    if not isinstance(raw, dict):
        _fail("`brackets` must be a mapping")
    unknown = set(raw) - _BRACKET_TOP_KEYS
    if unknown:
        _fail(f"unknown key(s) under `brackets`: {', '.join(sorted(map(str, unknown)))}")
    version = raw.get("rules_version")
    if str(version) != br.RULES_AS_OF:
        _fail(f"brackets.rules_version is {version} but bracket_rules.RULES_AS_OF "
              f"is {br.RULES_AS_OF}")

    def disagree(n: int, key: str, mine, attr: str, theirs) -> None:
        _fail(f"brackets.{n}.{key} is {mine!r} but bracket_rules.BRACKETS[{n}].{attr} "
              f"is {theirs!r}")

    for n in (1, 2, 3, 4, 5):
        entry = raw.get(n)
        if not isinstance(entry, dict):
            _fail(f"brackets.{n} is missing or not a mapping")
        extra = set(entry) - _BRACKET_FIELDS
        if extra:
            _fail(f"brackets.{n} has unknown field(s): {', '.join(sorted(map(str, extra)))}")
        rule = br.BRACKETS[n]
        if "name" in entry and entry["name"] != rule.name:
            disagree(n, "name", entry["name"], "name", rule.name)
        for key in ("game_changers", "game_changers_max"):
            if key in entry and entry[key] != rule.max_game_changers:
                disagree(n, key, entry[key], "max_game_changers", rule.max_game_changers)
        if "fast_mana_gcs_max" in entry and entry["fast_mana_gcs_max"] != rule.max_permanent_fast_mana:
            disagree(n, "fast_mana_gcs_max", entry["fast_mana_gcs_max"],
                     "max_permanent_fast_mana", rule.max_permanent_fast_mana)
        if "two_card_combos" in entry and entry["two_card_combos"] != rule.two_card_combos:
            disagree(n, "two_card_combos", entry["two_card_combos"],
                     "two_card_combos", rule.two_card_combos)
        if "extra_turns_max" in entry:
            multiple = int(entry["extra_turns_max"]) > 1
            if multiple != rule.multiple_extra_turns:
                disagree(n, "extra_turns_max", entry["extra_turns_max"],
                         "multiple_extra_turns", rule.multiple_extra_turns)
        if "mld" in entry and entry["mld"] != rule.mass_land_denial:
            disagree(n, "mld", entry["mld"], "mass_land_denial", rule.mass_land_denial)
        if "restrictions" in entry:
            if entry["restrictions"] != "none":
                _fail(f"brackets.{n}.restrictions must be `none`, got {entry['restrictions']!r}")
            unrestricted = (rule.max_game_changers is None
                            and rule.max_permanent_fast_mana is None
                            and rule.two_card_combos and rule.multiple_extra_turns
                            and rule.mass_land_denial)
            if not unrestricted:
                disagree(n, "restrictions", "none", "(caps and bars)", "restricted")
    cp1 = raw.get("commander_plus_one_card")
    if cp1 is not None:
        if not isinstance(cp1, dict):
            _fail("brackets.commander_plus_one_card must be a mapping")
        if cp1.get("label") not in VERDICT_LABELS:
            _fail(f"brackets.commander_plus_one_card.label {cp1.get('label')!r} is not one "
                  f"of {', '.join(VERDICT_LABELS)}")
    return dict(raw)


def _names(value: Any, where: str) -> tuple[str, ...]:
    """A YAML list of card names, with comma-split names put back.

    WHY THE REJOIN. A YAML flow list splits on commas, so the owner's
    ``combo: [Homer, the Hermit, Hedge Shredder]`` reads as THREE items:
    "Homer", "the Hermit", "Hedge Shredder". The file stays verbatim (it
    is his), so the loader rejoins an item that starts with a lowercase
    letter to the one before it: an English card name never starts with
    one, and the epithet after a legend's comma usually does ("Homer,
    the Hermit"). An epithet that starts with a capital ("Multani,
    Yavimaya's Avatar") cannot be told apart from a second card; quote
    such a name in the file to keep it whole.
    """
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        _fail(f"{where} must be a list of card names")
    out: list[str] = []
    for item in (v.strip() for v in value):
        if out and item[:1].islower():
            out[-1] = f"{out[-1]}, {item}"
        else:
            out.append(item)
    return tuple(out)


def _check_cases(raw: Any) -> tuple[KnownCase, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        _fail("`known_cases` must be a list")
    out: list[KnownCase] = []
    for pos, entry in enumerate(raw, start=1):
        where = f"known_cases[{pos}]"
        if not isinstance(entry, dict):
            _fail(f"{where} is not a mapping")
        extra = set(entry) - _CASE_KEYS
        if extra:
            _fail(f"{where} has unknown key(s): {', '.join(sorted(map(str, extra)))}")
        combo = _names(entry.get("combo"), f"{where}.combo")
        card = entry.get("card") or ""
        if bool(combo) == bool(card):
            _fail(f"{where} must name either a `combo` (2+ cards) or one `card`")
        if combo and len(combo) < 2:
            _fail(f"{where}.combo names fewer than two cards")
        outcome = entry.get("outcome_alone") or ""
        if outcome and outcome not in OUTCOME_ALONE_VALUES:
            _fail(f"{where}.outcome_alone {outcome!r} is not one of {', '.join(OUTCOME_ALONE_VALUES)}")
        label = entry.get("label") or ""
        if label and label not in VERDICT_LABELS:
            _fail(f"{where}.label {label!r} is not one of {', '.join(VERDICT_LABELS)}")
        bracket = entry.get("bracket")
        if bracket is not None and bracket not in (1, 2, 3, 4, 5):
            _fail(f"{where}.bracket must be 1 to 5, got {bracket!r}")
        out.append(KnownCase(
            combo=combo, card=str(card).strip(), deck=str(entry.get("deck") or "").strip(),
            outcome_alone=outcome, label=label, action=str(entry.get("action") or ""),
            becomes_win_with=_names(entry.get("becomes_win_with"), f"{where}.becomes_win_with"),
            bracket=bracket, lesson=" ".join(str(entry.get("lesson") or "").split()),
        ))
    return tuple(out)


def _check_process_rules(raw: Any) -> tuple[tuple, dict]:
    if raw is None:
        return (), {}
    if not isinstance(raw, list):
        _fail("`process_rules` must be a list")
    style: dict[str, bool] = {}
    for pos, entry in enumerate(raw, start=1):
        if isinstance(entry, str):
            continue
        if not isinstance(entry, dict) or len(entry) != 1:
            _fail(f"process_rules[{pos}] must be a rule name or a one-key mapping")
        (key, val), = entry.items()
        if key == "style":
            if not isinstance(val, dict) or set(val) - set(_STYLE_KEYS):
                _fail(f"process_rules[{pos}].style keys must be among {', '.join(_STYLE_KEYS)}")
            style = {k: bool(v) for k, v in val.items()}
    return tuple(raw), style


#: Distinct file texts whose parse is remembered (the packaged file, an
#: override, a few test variants).
_PARSE_MEMO_SIZE = 8


def parse_swap_process(text: str) -> SwapProcess:
    """Parse + validate the file's text. Raises ``SwapProcessError``.

    The YAML parse costs about 10 ms and every guarded swap batch, combo
    check and judge prompt loads the same file, so the parsed result is
    remembered per distinct TEXT. The file is still read on every load:
    an edit, or a test pointing the override at another file, changes
    the text and so gets its own parse, with no reliance on timestamps.
    Each call returns its own deep copy (the result holds dicts), so a
    caller that changes one cannot change what the next caller gets. A
    text that fails to parse is not remembered.
    """
    if not isinstance(text, str):  # a stream or bytes: nothing to key on
        return _parse_swap_process_uncached(text)
    return copy.deepcopy(_parse_swap_process_cached(text))


@functools.lru_cache(maxsize=_PARSE_MEMO_SIZE)
def _parse_swap_process_cached(text: str) -> SwapProcess:
    return _parse_swap_process_uncached(text)


def _parse_swap_process_uncached(text: str) -> SwapProcess:
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - core dependency
        raise SwapProcessError("swap process needs PyYAML (`pip install pyyaml`)") from exc
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SwapProcessError(f"swap process: not valid YAML ({exc})") from exc
    if not isinstance(doc, dict):
        _fail("the file must be a YAML mapping")
    unknown = set(doc) - _TOP_KEYS
    if unknown:
        _fail(f"unknown top-level key(s): {', '.join(sorted(map(str, unknown)))}")
    if doc.get("schema_version") != 1:
        _fail(f"schema_version must be 1, got {doc.get('schema_version')!r}")
    steps = _parse_steps(doc)
    targets, floors, protections, traps = _check_steps(steps)
    brackets = _check_brackets(doc.get("brackets"))
    cases = _check_cases(doc.get("known_cases"))
    rules, style = _check_process_rules(doc.get("process_rules"))
    m = re.search(r"^#\s*version:\s*(\S+)", text, re.MULTILINE)
    return SwapProcess(
        schema_version=1, version=m.group(1) if m else None, steps=steps,
        targets=targets, floors=floors, protections=protections, trap_checks=traps,
        brackets=brackets, known_cases=cases, process_rules=rules, style=style,
    )


def load_swap_process(path: Optional[Path] = None) -> SwapProcess:
    """Load the file (override env var, else the packaged copy)."""
    target = Path(path) if path is not None else spec_path()
    try:
        text = target.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise SwapProcessError(f"swap process: cannot read {target} ({exc})") from exc
    return parse_swap_process(text)


# ---------------------------------------------------------------------------
# What runs in code, what only the model reads
# ---------------------------------------------------------------------------

#: Every item of the file, by the key a reader finds it under, and where
#: it is honoured. ``code:<guard>`` = refused or reported in code
#: (``swap_process_guards`` / ``swap_combo_check``); ``reuse:<guard>`` =
#: an existing ``user_guards`` check already enforces it; ``advisor`` =
#: prompt text only (a judgement code cannot make).
SPEC_COVERAGE: dict[str, str] = {
    "1.load_commander": "advisor",
    "2.read_cards": "advisor",            # the checks themselves read oracle data only
    "3.tag_roles": "code:role_tags",      # tags used by steps 4 and 5
    "4.category_floors": "code:category_floor",   # incl. the land floor (lands: 35)
    "5.fixing_rock": "code:fixing_rock",
    "5.land_for_spell": "reuse:no_land_for_spell",
    "5.multi_role": "code:multi_role_cut",
    "5.engine": "code:engine_cut",
    "5.protected_cards": "reuse:protected_cards",
    "6.bad_interaction_with_commander_trigger": "advisor",
    "6.gives_opponents_resources": "advisor",
    "6.legend_rule_on_copy_effects": "code:legend_rule_copy",
    "6.exact_trigger_condition_met_in_practice": "advisor",
    "6.breaks_deck_rules": "reuse:bracket_legal",
    "7.value_math": "advisor",
    "8.quadrant_theory": "advisor",
    "9.data_filter": "advisor",
    "10.combo_check": "code:combo_report",
    "11.bracket_ownership_price": "advisor",
    "12.verdict": "advisor",
    "known_cases": "code:combo_report",   # combo cases; card cases are advisor text
    "process_rules.style": "code:plain",
    "process_rules": "advisor",
}


def protection_rule_id(rule: str) -> Optional[str]:
    """Which coded check a step-5 ``reject_cut_if`` string is, or None
    when the code does not recognise it (it then reaches the advisor as
    text only, and the coverage report says so)."""
    low = rule.lower()
    if "fixing rock" in low:
        return "fixing_rock"
    if "card is land" in low and "card_in not land" in low:
        return "land_for_spell"
    if "role_tag_count" in low:
        return "multi_role"
    if "tagged engine" in low:
        return "engine"
    if "protected_cards" in low:
        return "protected_cards"
    return None


# ---------------------------------------------------------------------------
# Prompt text
# ---------------------------------------------------------------------------

def _render(value: Any) -> str:
    if isinstance(value, dict):
        return "; ".join(f"{k}={_render(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(_render(v) for v in value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


STYLE_INSTRUCTION = (
    "Style (the owner's rule): write every text field with no em dash, no "
    "en dash and no curly quotes. Use a plain hyphen and straight quotes."
)


def _body_lines(spec: SwapProcess) -> list[str]:
    lines = [f"STEPS (run_order strict: every step, for every card in and every card out):"]
    for s in spec.steps:
        if s.name == "hard_protections":
            lines.append(f"{s.id}. {s.name}: refuse the cut if any of these holds:")
            lines += [f"   - {r}" for r in spec.protections]
            continue
        parts = [f"{k}: {_render(v)}" for k, v in s.body.items()]
        lines.append(f"{s.id}. {s.name}: " + " | ".join(parts))
    lines += ["", "CATEGORY FLOORS (step 4; a cut that drops a category below its floor is refused):"]
    lines += [f"- {cat}: target {spec.targets[cat]}, floor {spec.floors.get(cat, '-')}"
              for cat in spec.targets]
    lines += ["", "KNOWN CASES (the owner's own findings):"]
    for c in spec.known_cases:
        head = " + ".join(c.combo) if c.combo else c.card
        bits = []
        if c.deck:
            bits.append(f"deck {c.deck}")
        if c.outcome_alone:
            bits.append(f"outcome alone {c.outcome_alone}")
        if c.label:
            bits.append(f"label {c.label}")
        if c.bracket:
            bits.append(f"bracket {c.bracket}")
        if c.action:
            bits.append(f"action {c.action}")
        if c.becomes_win_with:
            bits.append(f"becomes a win with {', '.join(c.becomes_win_with)}")
        if c.lesson:
            bits.append(c.lesson)
        lines.append(f"- {head}: " + "; ".join(bits))
    lines += ["", "PROCESS RULES:"]
    lines += [f"- {_render(r)}" for r in spec.process_rules]
    cp1 = spec.brackets.get("commander_plus_one_card") or {}
    lines += [
        "",
        f"BRACKETS (rules of {spec.brackets.get('rules_version')}): commander + 1 card "
        f"counts as a two-card combo (label {cp1.get('label', 'common_reading')}, "
        f"not official text). Intent rule: {spec.brackets.get('intent_rule', '')}. "
        f"Label every rules claim official_text, common_reading or gray_area, and "
        f"date-stamp bracket claims.",
        "", STYLE_INSTRUCTION,
    ]
    return lines


def advisor_block(spec: Optional[SwapProcess] = None) -> str:
    """The "Swap process" text appended to the advisor's system prompt
    after the user-rules block: all twelve steps, floors and targets,
    hard protections, known cases and process rules, in the file's order
    and words. Plain ASCII by construction (``plain``)."""
    spec = spec if spec is not None else load_swap_process()
    head = [
        "Swap process (the deck owner's own swap_process.yaml"
        + (f", version {spec.version}" if spec.version else "")
        + "). Run it for every add and every cut before proposing a swap; "
        "propose no cut until steps 1 to 5 pass, and only a swap that is "
        "clearly better with the commander (no sidegrades). Hard protections "
        "and category floors are also enforced in code: a swap that breaks "
        "one is refused before any simulation.",
        "",
    ]
    return plain("\n".join(head + _body_lines(spec))) + "\n"


def judge_block(spec: Optional[SwapProcess] = None) -> str:
    """The same process for the deck judge: the construction standard the
    owner applies to each card that differs. Carries no deck identity, so
    the panel's blinding is unchanged."""
    spec = spec if spec is not None else load_swap_process()
    head = [
        "THE OWNER'S SWAP PROCESS",
        "------------------------",
        "The deck owner judges each card that differs between the two decks "
        "with the process below"
        + (f" (swap_process.yaml, version {spec.version})" if spec.version else "")
        + ". Use it as the construction standard: a change that breaks a hard "
        "protection, drops a category below its floor, or springs a trap is "
        "worse built, and a sidegrade is not an improvement. It does not change "
        "the JSON contract above or the question you may not answer.",
        "",
    ]
    return plain("\n".join(head + _body_lines(spec))) + "\n"
