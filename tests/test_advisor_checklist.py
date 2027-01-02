"""The advisor's user-rules block and optional per-swap checklist
(handoff tasks 1-2, 2026-12-19). No network: the SDK is a stub and the
reply is built from the deck owner's REAL ledger row."""
from __future__ import annotations

import csv
import json
import sys
import types
from pathlib import Path

import pytest

from commander_builder import _advisor_claude, advisor_checklist, user_rules
from commander_builder._advisor_models import DeckDiagnosis
from commander_builder.advisor_checklist import parse_checklists
from commander_builder.edhrec_client import CommanderPage

FIXTURES = Path(__file__).parent / "fixtures"
LEDGER = FIXTURES / "swap_ledger_miku_2026-12-19.csv"


def _ledger_rows() -> list[dict]:
    with LEDGER.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _swap_entry(row: dict) -> dict:
    """An advisor ``swaps`` entry carrying exactly what the owner wrote
    in his ledger row (the reply shape of ``CHECKLIST_PROMPT``)."""
    return {
        "card_in": row["card_in"], "card_out": row["card_out"],
        "role": row["role"],
        "checklist": {
            "in": {q: row[f"in_{q}"] for q in advisor_checklist.QUADRANTS},
            "out": {q: row[f"out_{q}"] for q in advisor_checklist.QUADRANTS},
            "role_for_role": row["role_for_role"],
            "dead_in_hand": row["dead_in_hand"],
            "oracle_vs_commander": row["oracle_vs_commander"],
            "known_gaps": row["known_gaps"],
            "confidence": row["confidence"],
        },
    }


def _call_advisor(monkeypatch, reply: dict):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake")
    seen: dict = {}

    class FakeClient:
        def __init__(self, **kw):
            pass

        @property
        def messages(self):
            class M:
                def create(self, **kw):
                    seen.update(kw)
                    block = types.SimpleNamespace(text=json.dumps(reply))
                    return types.SimpleNamespace(content=[block])
            return M()

    fake = types.ModuleType("anthropic")
    fake.Anthropic = FakeClient
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    page = CommanderPage(commander_name="Trostani, Selesnya's Voice",
                         slug="trostani-selesnyas-voice", fetched_at="2026-12-19")
    recs, rationale = _advisor_claude._claude_swap_recommendations(
        "[USER] Miku Current [B3].dck", 3,
        {"Black Panther, Wakandan King", "Boon Reflection"},
        DeckDiagnosis(), page,
    )
    return recs, rationale, seen


def test_system_prompt_is_base_plus_user_rules_plus_checklist_contract():
    prompt = _advisor_claude.advisor_system_prompt()
    assert prompt.startswith(_advisor_claude._CLAUDE_ADVISOR_SYSTEM)
    assert user_rules.advisor_block() in prompt
    assert advisor_checklist.CHECKLIST_PROMPT in prompt
    # The existing contract text is still there, untouched.
    assert '"added": ["Card A", "Card B", ...]' in prompt


def test_prompt_follows_the_rules_file_not_a_hardcoded_copy(tmp_path, monkeypatch):
    mine = tmp_path / "mine.yaml"
    mine.write_text(
        "guards:\n  - id: house_rule\n    kind: guard\n"
        "    text: Never cut the foil Plains.\n", encoding="utf-8")
    monkeypatch.setenv(user_rules.OVERRIDE_ENV_VAR, str(mine))
    prompt = _advisor_claude.advisor_system_prompt()
    assert "- [house_rule] Never cut the foil Plains." in prompt
    assert "[no_land_for_spell]" not in prompt


def test_reply_with_checklist_attaches_it_to_both_cards_of_the_pair(monkeypatch):
    row = _ledger_rows()[0]     # Ocelot Pride for Black Panther, Wakandan King
    recs, rationale, seen = _call_advisor(monkeypatch, {
        "rationale": "token makers first",
        "added": [row["card_in"], "Exalted Sunborn"],
        "removed": [row["card_out"], "Boon Reflection"],
        "swaps": [_swap_entry(row)],
    })
    assert seen["system"] == _advisor_claude.advisor_system_prompt()
    assert rationale == "token makers first"
    by_card = {r.card: r for r in recs}
    assert [r.action for r in recs] == ["add", "add", "cut", "cut"]
    chk_in = by_card["Ocelot Pride"].evidence["checklist"]
    assert chk_in == by_card["Black Panther, Wakandan King"].evidence["checklist"]
    assert chk_in["confidence"] == "High"
    assert chk_in["quadrants_in"] == {
        "developing": "Good", "ahead": "Good", "parity": "Good", "behind": "OK"}
    assert chk_in["quadrants_out"] == {
        "developing": "OK", "ahead": "Weak", "parity": "Weak", "behind": "Weak"}
    assert chk_in["role_for_role"] == row["role_for_role"]
    # A pair with no checklist is exactly the old shape.
    # (``pair_index``, additive since 2027-01-01: which add the model
    # meant for which cut.)
    assert by_card["Exalted Sunborn"].evidence == {
        "source": "claude", "pair_index": 1}
    assert by_card["Boon Reflection"].evidence == {
        "source": "claude", "pair_index": 1}


def test_checklist_round_trips_onto_the_owners_ledger_columns():
    """Every judgement cell of his row comes back from the checklist."""
    for row in _ledger_rows()[:4]:
        (chk,) = parse_checklists({"swaps": [_swap_entry(row)]})
        cols = chk.ledger_columns()
        for column in (
            "role", "confidence", "role_for_role", "dead_in_hand",
            "oracle_vs_commander", "known_gaps",
            *(f"{side}_{q}" for side in ("in", "out")
              for q in advisor_checklist.QUADRANTS),
        ):
            assert cols.get(column, "") == row[column], (row["card_in"], column)
        # The stored (``to_dict``) shape parses back to the same thing.
        assert advisor_checklist.from_dict(chk.to_dict()) == chk


@pytest.mark.parametrize("swaps", [
    None, "see above", 7, {}, [], ["Ocelot Pride"], [None, 3],
    [{"card_in": "Ocelot Pride"}],                       # no card_out
    [{"card_in": "", "card_out": "X", "checklist": {}}],
])
def test_absent_or_malformed_checklist_never_fails_the_audit(monkeypatch, swaps):
    reply = {"rationale": "r", "added": ["Ocelot Pride"],
             "removed": ["Black Panther, Wakandan King"]}
    if swaps is not None:
        reply["swaps"] = swaps
    recs, _rationale, _seen = _call_advisor(monkeypatch, reply)
    assert [(r.card, r.action) for r in recs] == [
        ("Ocelot Pride", "add"), ("Black Panther, Wakandan King", "cut")]
    assert all(r.evidence == {"source": "claude", "pair_index": 0}
               for r in recs)


def test_unknown_ratings_and_labels_become_blanks_not_errors():
    (chk,) = parse_checklists({"swaps": [{
        "card_in": "A", "card_out": "B", "role": ["not", "text"],
        "checklist": {
            "in": {"Developing": "good", "ahead": "Great!", "parity": None,
                   "behind": "WEAK"},
            "out": "all weak",
            "confidence": "medium high",
            "known_gaps": {"nested": True},
            "dead_in_hand": "  two   spaces ",
        },
    }]})
    assert chk.quadrants_in == {"developing": "Good", "behind": "Weak"}
    assert chk.quadrants_out == {}
    assert chk.confidence == "Medium-high"
    assert chk.role == "" and chk.known_gaps == ""
    assert chk.dead_in_hand == "two spaces"
    assert parse_checklists("not a dict") == []
