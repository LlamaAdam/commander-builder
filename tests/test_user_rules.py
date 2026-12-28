"""The deck owner's rules file and its loader (handoff task 1, 2026-12-19).

The packaged ``data/user_rules.yaml`` is the owner's own file; these
tests read THAT file, not a synthetic one, for everything except the
deliberately broken documents that exercise the validation errors.
"""
from __future__ import annotations

import pytest

from commander_builder import user_guards, user_rules
from commander_builder.user_rules import UserRulesError, parse_user_rules


def test_packaged_rules_load_with_the_owners_sections():
    rules = user_rules.load_user_rules()
    assert rules.version == 1
    assert rules.updated == "2026-12-19"          # a string, not a date
    assert rules.guard_ids() == (
        "bracket_legal", "no_land_for_spell", "protected_cards",
        "no_gift_removal", "no_sidegrades", "engine_pieces", "combo_check",
    )
    assert [r.id for r in rules.signals][:2] == ["edhrec_synergy", "quadrant_theory"]
    assert rules.get("sim_is_not_the_table").kind == "process"
    assert "never overrides a guard" in rules.get("sim_is_not_the_table").text
    assert set(rules.sources) == {
        "target_list_rule", "bots_are_ideas_only", "ownership",
    }
    # His wording survives verbatim (whitespace-normalised only).
    assert rules.get("edhrec_synergy").text == (
        "Use EDHREC synergy and lift, never inclusion percent (inclusion is "
        "skewed by price). Check both the regular page and the $$$ page; "
        "weight $$$ synergy first."
    )


def test_every_guard_is_either_enforced_in_code_or_declared_advisor_only():
    """A guard added to the YAML must be placed on one side or the other
    on purpose — otherwise it would silently be prompt text only."""
    declared = set(user_guards.CODE_ENFORCED) | set(user_guards.ADVISOR_ONLY)
    assert set(user_rules.load_user_rules().guard_ids()) == declared
    assert not set(user_guards.CODE_ENFORCED) & set(user_guards.ADVISOR_ONLY)


def test_override_env_var_points_at_a_personal_copy(tmp_path, monkeypatch):
    mine = tmp_path / "mine.yaml"
    mine.write_text(
        "version: 2\nguards:\n  - id: only_one\n    kind: guard\n    text: Mine.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(user_rules.OVERRIDE_ENV_VAR, str(mine))
    rules = user_rules.load_user_rules()
    assert rules.version == 2 and rules.guard_ids() == ("only_one",)


_OK = "guards:\n  - id: a\n    kind: guard\n    text: Fine.\n"


@pytest.mark.parametrize("doc, needle", [
    (_OK.replace("kind: guard", "kind: gaurd"), "rule `a` has unknown kind 'gaurd'"),
    (_OK + "signals:\n  - id: a\n    kind: signal\n    text: Again.\n",
     "duplicate rule id `a`"),
    (_OK.replace("    text: Fine.\n", ""), "rule `a` has no `text`"),
    (_OK.replace("text: Fine.", "text: '  '"), "rule `a` has no `text`"),
    (_OK.replace("kind: guard", "kind: signal"), "rule `a` is kind `signal` but sits under `guards`"),
    ("guards:\n  - kind: guard\n    text: No id.\n", "guards[1] has no `id`"),
    ("guards: nope\n", "`guards` must be a list"),
    ("- just\n- a list\n", "must be a YAML mapping"),
    ("guards: [unclosed\n", "not valid YAML"),
])
def test_broken_rules_fail_loudly_naming_the_rule(doc, needle):
    with pytest.raises(UserRulesError) as err:
        parse_user_rules(doc)
    assert needle in str(err.value)


def test_a_changed_load_does_not_change_the_next_load():
    """The parse is remembered per file text; each caller gets its own
    copy of the one dict the result holds."""
    first = user_rules.load_user_rules()
    first.sources["made_up"] = "x"
    again = user_rules.load_user_rules()
    assert "made_up" not in again.sources
    text = user_rules.DEFAULT_RULES_PATH.read_text(encoding="utf-8")
    assert again == user_rules._parse_user_rules_uncached(text)


def test_an_edit_to_the_rules_file_is_read_at_once(tmp_path, monkeypatch):
    mine = tmp_path / "mine.yaml"
    monkeypatch.setenv(user_rules.OVERRIDE_ENV_VAR, str(mine))
    mine.write_text(_OK, encoding="utf-8")
    assert user_rules.load_user_rules().get("a").text == "Fine."
    mine.write_text(_OK.replace("Fine.", "Good."), encoding="utf-8")
    assert user_rules.load_user_rules().get("a").text == "Good."


def test_missing_file_is_a_rules_error(tmp_path):
    with pytest.raises(UserRulesError, match="cannot read"):
        user_rules.load_user_rules(tmp_path / "absent.yaml")


def test_advisor_block_carries_every_guard_and_signal_and_no_process_rule():
    rules = user_rules.load_user_rules()
    block = user_rules.advisor_block(rules)
    assert block.startswith("User rules")
    for rule in rules.guards + rules.signals:
        assert f"- [{rule.id}] {rule.text}" in block
    for rule in rules.process:
        assert rule.id not in block
    # Guards come before signals, in file order.
    assert block.index("[bracket_legal]") < block.index("[combo_check]") \
        < block.index("[edhrec_synergy]") < block.index("[self_target_ok]")
