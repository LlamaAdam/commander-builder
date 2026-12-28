"""The deck owner's swap process file (2026-12-26): loader + validation.

The packaged file is his verbatim; every broken variant below is made by
editing a copy of that real file, never by writing a new one.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from commander_builder import bracket_rules, swap_process
from commander_builder.swap_process import (
    SwapProcessError, load_swap_process, parse_swap_process,
)

PACKAGED = swap_process.DEFAULT_SPEC_PATH.read_text(encoding="utf-8")
UPLOAD_HEADER_LINES = 30  # the provenance header above his text (owner edits are noted in it)


def test_packaged_file_is_the_owners_text_below_a_provenance_header():
    lines = PACKAGED.splitlines()
    assert all(l.startswith("#") for l in lines[:UPLOAD_HEADER_LINES])
    assert lines[UPLOAD_HEADER_LINES] == (
        "# Machine-readable Commander swap evaluation spec for commander-builder")
    assert "Provenance" in lines[0]


def test_packaged_file_loads_with_twelve_steps_in_order():
    spec = load_swap_process()
    assert spec.version == "2026-12-25"
    assert [s.name for s in spec.steps] == list(swap_process.STEP_NAMES)
    assert [s.id for s in spec.steps] == list(range(1, 13))
    # `lands` (floor 35, target 37) is the owner's edit of 2026-12-26.
    assert spec.targets == {"ramp": 10, "draw": 12, "removal": 10, "wipes": 3,
                            "graveyard_hate": 1, "lands": 37}
    assert spec.floors == {"ramp": 8, "draw": 10, "removal": 8, "wipes": 2,
                           "graveyard_hate": 1, "lands": 35}
    assert "engine" in spec.role_tags
    assert spec.style == {"em_dash": False, "en_dash": False, "curly_quotes": False}
    assert spec.commander_plus_one_label == "common_reading"


def test_comma_split_card_names_are_rejoined():
    """YAML reads [Homer, the Hermit, Hedge Shredder] as three items."""
    combos = [c.combo for c in load_swap_process().combo_cases()]
    assert ("Homer, the Hermit", "Hedge Shredder") in combos
    assert ("The Gitrog Monster", "Dakmor Salvage") in combos


def test_every_hard_protection_is_recognised():
    spec = load_swap_process()
    ids = [swap_process.protection_rule_id(r) for r in spec.protections]
    assert ids == ["fixing_rock", "land_for_spell", "multi_role", "engine",
                   "protected_cards"]


def _broken(old: str, new: str) -> str:
    assert old in PACKAGED, old
    return PACKAGED.replace(old, new, 1)


@pytest.mark.parametrize("old,new,needle", [
    ("schema_version: 1", "schema_version: 1\nextra_key: 1", "unknown top-level key"),
    ("      name: read_cards\n", "      name: read_cards\n      colour: red\n",
     "step 2 (`read_cards`) has unknown key(s): colour"),
    ("    - id: 2\n      name: read_cards", "    - id: 3\n      name: read_cards",
     "has id 3 at position 2"),
    ("name: tag_roles", "name: role_tags", "the code expects `tag_roles`"),
    ("floors:  {ramp: 8,", "floors:  {ramp: 11,", "floor for `ramp` is 11, above its target 10"),
    ("tags: [ramp,", "tags: [mana,", "cannot assign: mana"),
    ("outcome_alone_values: [wins, locks, loop_no_win]",
     "outcome_alone_values: [wins, loop_no_win]", "outcome_alone_values"),
    ("label: gray_area", "label: grey", "is not one of"),
])
def test_broken_files_fail_loudly(old, new, needle):
    with pytest.raises(SwapProcessError) as exc:
        parse_swap_process(_broken(old, new))
    assert needle in str(exc.value)


def test_missing_step_is_named():
    cut = PACKAGED.index("    - id: 12")
    end = PACKAGED.index("\nbrackets:")
    with pytest.raises(SwapProcessError, match=r"missing step id\(s\): 12 \(verdict\)"):
        parse_swap_process(PACKAGED[:cut] + PACKAGED[end:])


@pytest.mark.parametrize("old,new,needle", [
    ("3: {name: Clash, game_changers_max: 3,", "3: {name: Clash, game_changers_max: 4,",
     "brackets.3.game_changers_max is 4 but bracket_rules.BRACKETS[3].max_game_changers is 3"),
    ("fast_mana_gcs_max: 3", "fast_mana_gcs_max: 2",
     "brackets.4.fast_mana_gcs_max is 2 but bracket_rules.BRACKETS[4].max_permanent_fast_mana is 3"),
    ("4: {name: High-Power", "4: {name: Optimized",
     "brackets.4.name is 'Optimized' but bracket_rules.BRACKETS[4].name is 'High-Power'"),
    ("2: {name: Battlecruiser, game_changers: 0, two_card_combos: false",
     "2: {name: Battlecruiser, game_changers: 0, two_card_combos: true",
     "brackets.2.two_card_combos is True but bracket_rules.BRACKETS[2].two_card_combos is False"),
    ("rules_version: 2026-12-14", "rules_version: 2025-10-21",
     "rules_version is 2025-10-21 but bracket_rules.RULES_AS_OF is 2026-12-14"),
])
def test_brackets_table_must_agree_with_bracket_rules(old, new, needle):
    with pytest.raises(SwapProcessError) as exc:
        parse_swap_process(_broken(old, new))
    assert needle in str(exc.value)


def test_packaged_brackets_agree_with_the_repo_table():
    spec = load_swap_process()
    assert str(spec.brackets["rules_version"]) == bracket_rules.RULES_AS_OF
    for n in range(1, 6):
        if "name" in spec.brackets[n]:
            assert spec.brackets[n]["name"] == bracket_rules.BRACKETS[n].name


def test_override_env_var_points_at_a_personal_copy(tmp_path, monkeypatch):
    mine = tmp_path / "mine.yaml"
    mine.write_text(_broken("floors:  {ramp: 8,", "floors:  {ramp: 9,"), encoding="utf-8")
    monkeypatch.setenv(swap_process.OVERRIDE_ENV_VAR, str(mine))
    assert load_swap_process().floors["ramp"] == 9
    monkeypatch.setenv(swap_process.OVERRIDE_ENV_VAR, str(tmp_path / "nope.yaml"))
    with pytest.raises(SwapProcessError, match="cannot read"):
        load_swap_process()


def test_a_changed_load_does_not_change_the_next_load():
    """The parse is remembered per file text; each caller gets its own
    copy, so writing into one result must not reach the next."""
    first = load_swap_process()
    first.floors["ramp"] = 99
    first.brackets["made_up"] = True
    first.steps[0].body["made_up"] = True
    again = load_swap_process()
    assert again == parse_swap_process(PACKAGED)
    assert again.floors["ramp"] == 8 and "made_up" not in again.brackets
    assert "made_up" not in again.steps[0].body
    assert again == swap_process._parse_swap_process_uncached(PACKAGED)


def test_an_edit_to_the_file_is_read_at_once_even_at_the_same_size(tmp_path, monkeypatch):
    """Keyed on the text, not on a timestamp: a rewrite of the same
    length in the same instant still gets its own parse."""
    mine = tmp_path / "mine.yaml"
    monkeypatch.setenv(swap_process.OVERRIDE_ENV_VAR, str(mine))
    mine.write_text(PACKAGED, encoding="utf-8")
    assert load_swap_process().floors["ramp"] == 8
    mine.write_text(_broken("floors:  {ramp: 8,", "floors:  {ramp: 9,"), encoding="utf-8")
    assert load_swap_process().floors["ramp"] == 9
    mine.write_text(PACKAGED, encoding="utf-8")
    assert load_swap_process().floors["ramp"] == 8


def test_advisor_and_judge_blocks_carry_the_whole_process_in_plain_ascii():
    spec = load_swap_process()
    for block in (swap_process.advisor_block(spec), swap_process.judge_block(spec)):
        assert swap_process.breaks_style(block) == []
        for s in spec.steps:
            assert f"{s.id}. {s.name}:" in block
        for rule in spec.protections:
            assert rule in block
        assert "- ramp: target 10, floor 8" in block
        assert "The Gitrog Monster + Dakmor Salvage" in block
        assert "Homer, the Hermit + Hedge Shredder" in block
        assert "no em dash, no en dash and no curly quotes" in block
        assert "ask_which_deck_if_ambiguous" in block


def test_plain_replaces_dashes_and_curly_quotes():
    assert swap_process.plain("Landfall \u2014 \u201cgo\u201d \u2013 it\u2019s") == \
        "Landfall - \"go\" - it's"


def test_every_step_is_placed_in_the_coverage_table():
    keys = {k.split(".", 1)[0] for k in swap_process.SPEC_COVERAGE}
    assert {str(i) for i in range(1, 13)} <= keys
    for check in load_swap_process().trap_checks:
        assert f"6.{check}" in swap_process.SPEC_COVERAGE
    for rule in load_swap_process().protections:
        assert f"5.{swap_process.protection_rule_id(rule)}" in swap_process.SPEC_COVERAGE


# --- the prompts -------------------------------------------------------------

def test_advisor_prompt_carries_the_block_and_is_unchanged_without_it():
    from commander_builder import _advisor_claude as ac
    from commander_builder.advisor_checklist import CHECKLIST_PROMPT
    from commander_builder.user_rules import advisor_block as rules_block
    prompt = ac.advisor_system_prompt()
    block = swap_process.advisor_block()
    assert block in prompt
    assert prompt.index(rules_block()) < prompt.index(block) < prompt.index(CHECKLIST_PROMPT)
    previous = ac._CLAUDE_ADVISOR_SYSTEM + "\n" + rules_block() + "\n" + CHECKLIST_PROMPT
    assert prompt.replace(block + "\n", "", 1) == previous


def test_judge_prompt_carries_the_block_and_is_unchanged_without_it():
    from commander_builder import _deck_judge_prompt as jp
    prompt = jp.judge_system_prompt()
    block = swap_process.judge_block()
    assert prompt.endswith(block)
    assert prompt.replace("\n" + block, "", 1) == jp._base_judge_system_prompt()
    assert "DECK A" not in block and "[USER]" not in block   # blinding unchanged
    assert jp.judge_prompt_version() == f"{jp.JUDGE_PROMPT_VERSION}+swap-process-2026-12-25"


def test_broken_file_makes_the_advisor_prompt_raise(tmp_path, monkeypatch):
    from commander_builder import _advisor_claude as ac
    bad = tmp_path / "bad.yaml"
    bad.write_text(_broken("floors:  {ramp: 8,", "floors:  {ramp: 70,"), encoding="utf-8")
    monkeypatch.setenv(swap_process.OVERRIDE_ENV_VAR, str(bad))
    with pytest.raises(SwapProcessError, match="above its target"):
        ac.advisor_system_prompt()
