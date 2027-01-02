"""The deck owner's own deck-building rules, loaded from YAML.

2026-12-19 (handoff task 1). The repo had the bracket table, the combo
detector and an advisor prompt, but none of the owner's OWN rules: what
he refuses outright, what evidence he weighs and in which order, and
which steps must be recorded for every change. Those live in
``data/user_rules.yaml`` — his file, his wording — and this module is
the one place that reads it.

Three kinds, matching the file:

  ``guard``    hard rule; a swap that breaks it is refused before any sim
               runs. The code-checkable ones are enforced by
               ``user_guards``; the rest reach the advisor as text only.
  ``signal``   scored evidence, shown in the swap ledger and handed to
               the advisor.
  ``process``  a step the tool must run and record for every add and cut.

WHY YAML AND A REAL DEPENDENCY. The file is meant to be edited by a
person who is not a programmer, and it arrived as YAML. Translating it
to JSON would make the tool's copy drift from the one he keeps; so
``pyyaml`` is a core dependency (the first one — see pyproject.toml) and
the import below is lazy only so that a broken install fails with a
sentence instead of a traceback at import time of unrelated modules.

WHY VALIDATION IS LOUD. A typo in a rule id or a missing ``text`` would
otherwise produce a guard that silently never fires or an advisor block
with a hole in it. Every failure raises ``UserRulesError`` naming the
offending rule id (or its position when it has none).
"""
from __future__ import annotations

import copy
import functools
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

#: The packaged copy. Resolved off ``__file__`` like ``oracle_diff``'s
#: data file, so it works from a source checkout, a wheel and the frozen
#: desktop build (whose spec bundles the whole ``data/`` directory).
DEFAULT_RULES_PATH = Path(__file__).parent / "data" / "user_rules.yaml"

#: Point this at a personal copy to override the packaged file without
#: touching the install (same convention as COMMANDER_BUILDER_COLLECTION).
OVERRIDE_ENV_VAR = "COMMANDER_BUILDER_USER_RULES"

KINDS = ("guard", "signal", "process")
#: YAML section -> the ``kind`` every entry in it must carry.
_SECTION_KIND = {"guards": "guard", "signals": "signal", "process": "process"}


class UserRulesError(ValueError):
    """The rules file is unreadable or breaks its own schema."""


@dataclass(frozen=True)
class Rule:
    id: str
    kind: str
    text: str


@dataclass(frozen=True)
class UserRules:
    version: Optional[int]
    updated: Optional[str]
    guards: tuple[Rule, ...] = ()
    signals: tuple[Rule, ...] = ()
    process: tuple[Rule, ...] = ()
    #: Free-form ``name -> text`` notes about where lists and ownership
    #: come from. Not rules the code acts on; carried for the advisor.
    sources: dict[str, str] = field(default_factory=dict)

    def all_rules(self) -> tuple[Rule, ...]:
        return self.guards + self.signals + self.process

    def get(self, rule_id: str) -> Rule:
        for rule in self.all_rules():
            if rule.id == rule_id:
                return rule
        raise KeyError(rule_id)

    def guard_ids(self) -> tuple[str, ...]:
        return tuple(r.id for r in self.guards)


def rules_path() -> Path:
    """Resolved at CALL time (the DEFAULT_DB_PATH lesson: an import-time
    copy defeats every test monkeypatch)."""
    override = os.environ.get(OVERRIDE_ENV_VAR)
    return Path(override) if override else DEFAULT_RULES_PATH


def _parse_section(doc: dict, section: str, seen: dict[str, str]) -> tuple[Rule, ...]:
    raw = doc.get(section)
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise UserRulesError(f"user rules: `{section}` must be a list of rules")
    want = _SECTION_KIND[section]
    out: list[Rule] = []
    for pos, entry in enumerate(raw, start=1):
        where = f"{section}[{pos}]"
        if not isinstance(entry, dict):
            raise UserRulesError(f"user rules: {where} is not a mapping")
        rule_id = entry.get("id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise UserRulesError(f"user rules: {where} has no `id`")
        rule_id = rule_id.strip()
        kind = entry.get("kind")
        if kind not in KINDS:
            raise UserRulesError(
                f"user rules: rule `{rule_id}` has unknown kind {kind!r} "
                f"(expected one of {', '.join(KINDS)})"
            )
        if kind != want:
            raise UserRulesError(
                f"user rules: rule `{rule_id}` is kind `{kind}` but sits "
                f"under `{section}` (which holds `{want}` rules)"
            )
        text = entry.get("text")
        if not isinstance(text, str) or not text.strip():
            raise UserRulesError(f"user rules: rule `{rule_id}` has no `text`")
        if rule_id in seen:
            raise UserRulesError(
                f"user rules: duplicate rule id `{rule_id}` "
                f"(in `{seen[rule_id]}` and `{section}`)"
            )
        seen[rule_id] = section
        out.append(Rule(id=rule_id, kind=kind, text=" ".join(text.split())))
    return tuple(out)


#: Distinct file texts whose parse is remembered (the packaged file, an
#: override, a few test variants).
_PARSE_MEMO_SIZE = 8


def parse_user_rules(text: str) -> UserRules:
    """Parse + validate rules YAML text. Raises ``UserRulesError``.

    The parsed result is remembered per distinct TEXT (the YAML parse is
    about 5 ms and the same file is loaded for every advisor prompt and
    guard run). The file is still read on every load, so an edit or an
    override changes the text and gets its own parse. Each call returns
    its own deep copy (``sources`` is a dict). A text that fails to
    parse is not remembered.
    """
    if not isinstance(text, str):  # a stream or bytes: nothing to key on
        return _parse_user_rules_uncached(text)
    return copy.deepcopy(_parse_user_rules_cached(text))


@functools.lru_cache(maxsize=_PARSE_MEMO_SIZE)
def _parse_user_rules_cached(text: str) -> UserRules:
    return _parse_user_rules_uncached(text)


def _parse_user_rules_uncached(text: str) -> UserRules:
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - core dependency
        raise UserRulesError(
            "user rules need PyYAML (`pip install pyyaml`); it is a core "
            "dependency of commander-builder, so this install is incomplete"
        ) from exc
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise UserRulesError(f"user rules: not valid YAML ({exc})") from exc
    if not isinstance(doc, dict):
        raise UserRulesError("user rules: the file must be a YAML mapping")
    seen: dict[str, str] = {}
    guards = _parse_section(doc, "guards", seen)
    signals = _parse_section(doc, "signals", seen)
    process = _parse_section(doc, "process", seen)
    sources_raw = doc.get("sources") or {}
    if not isinstance(sources_raw, dict):
        raise UserRulesError("user rules: `sources` must be a mapping")
    sources = {str(k): " ".join(str(v).split()) for k, v in sources_raw.items()}
    version = doc.get("version")
    updated = doc.get("updated")
    return UserRules(
        version=version if isinstance(version, int) else None,
        # YAML reads a bare 2026-12-19 as a date; keep the ISO string.
        updated=str(updated) if updated is not None else None,
        guards=guards, signals=signals, process=process, sources=sources,
    )


def load_user_rules(path: Optional[Path] = None) -> UserRules:
    """Load the rules file (override env var, else the packaged copy)."""
    target = Path(path) if path is not None else rules_path()
    try:
        text = target.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise UserRulesError(f"user rules: cannot read {target} ({exc})") from exc
    return parse_user_rules(text)


def advisor_block(rules: Optional[UserRules] = None) -> str:
    """The "User rules" text appended to the advisor's system prompt:
    every guard and every signal, in the owner's words and order.

    ``process`` rules are not included: they describe what the TOOL must
    record (ledger columns, probation, photo counts), not how to pick a
    swap. The one process rule the advisor does act on — a confidence
    label on every verdict — is carried by the checklist contract in
    ``advisor_checklist``.
    """
    rules = rules if rules is not None else load_user_rules()
    lines = [
        "User rules (the deck owner's own; they override the generic "
        "advice above wherever the two disagree):",
        "",
        "GUARDS - a swap that breaks one is refused. Never propose it:",
    ]
    lines += [f"- [{r.id}] {r.text}" for r in rules.guards]
    lines += ["", "SIGNALS - weigh these, in this order, when choosing a swap:"]
    lines += [f"- [{r.id}] {r.text}" for r in rules.signals]
    return "\n".join(lines) + "\n"
