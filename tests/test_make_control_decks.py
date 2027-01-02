"""scripts/make_control_decks.py (2027-01-01): dry run by default, and an
existing file is never replaced without --force. Deck bytes are the
owner's real fixture list."""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GOBBY = (REPO / "tests" / "fixtures" / "green_gobby_b4_2026-12-28.dck").read_bytes()


def _script():
    spec = importlib.util.spec_from_file_location(
        "make_control_decks", REPO / "scripts" / "make_control_decks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _dir(tmp_path):
    d = tmp_path / "decks"
    d.mkdir()
    (d / "[USER] Green Gobby [B4].dck").write_bytes(GOBBY)
    (d / "[USER] Green Gobby v2 [B4].dck").write_bytes(GOBBY)
    return d


def test_bare_run_writes_nothing(tmp_path, capsys):
    mod, d = _script(), _dir(tmp_path)
    before = sorted(p.name for p in d.iterdir())
    assert mod.main(["--deck-dir", str(d)]) == 0
    out = capsys.readouterr().out
    assert "dry run" in out and "would write [CONTROL] do-nothing [B4].dck" in out
    assert sorted(p.name for p in d.iterdir()) == before


def test_apply_builds_the_control_from_the_base_deck(tmp_path, capsys):
    mod, d = _script(), _dir(tmp_path)
    assert mod.main(["--deck-dir", str(d), "--apply"]) == 0
    text = (d / "[CONTROL] do-nothing [B4].dck").read_text(encoding="utf-8")
    assert "99 Wastes" in text and "[Commander]" in text
    assert "commander from [USER] Green Gobby [B4].dck" in capsys.readouterr().out


def test_existing_out_is_refused_and_unchanged(tmp_path, capsys):
    mod, d = _script(), _dir(tmp_path)
    src = d / "[USER] Green Gobby [B4].dck"
    target = d / "[USER] Green Gobby v2 [B4].dck"
    rc = mod.main(["--source", str(src), "--out", str(target), "--apply"])
    assert rc == 2
    assert target.read_bytes() == GOBBY
    assert "already exists" in capsys.readouterr().err
    # dry run refuses too, so the refusal is seen before --apply
    assert mod.main(["--source", str(src), "--out", str(target)]) == 2


def test_force_replaces(tmp_path):
    mod, d = _script(), _dir(tmp_path)
    src = d / "[USER] Green Gobby [B4].dck"
    target = d / "control.dck"
    target.write_text("old", encoding="utf-8")
    assert mod.main(["--source", str(src), "--out", str(target), "--apply", "--force"]) == 0
    assert "99 Wastes" in target.read_text(encoding="utf-8")


def test_default_set_keeps_a_control_that_is_already_there(tmp_path, capsys):
    mod, d = _script(), _dir(tmp_path)
    existing = d / "[CONTROL] do-nothing [B4].dck"
    existing.write_text("mine", encoding="utf-8")
    assert mod.main(["--deck-dir", str(d), "--apply"]) == 0
    assert existing.read_text(encoding="utf-8") == "mine"
    assert "kept [CONTROL] do-nothing [B4].dck" in capsys.readouterr().out
