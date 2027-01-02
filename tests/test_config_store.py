"""Tests for the per-user config store (FP-011)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from commander_builder import config_store


@pytest.fixture
def cfg_file(tmp_path, monkeypatch):
    """Point the config store at a temp file via the override env var."""
    path = tmp_path / "config.json"
    monkeypatch.setenv("COMMANDER_BUILDER_CONFIG", str(path))
    return path


# --- path resolution ------------------------------------------------------

def test_override_env_wins(cfg_file):
    assert config_store.config_path() == cfg_file


def test_localappdata_used_on_windows(monkeypatch):
    monkeypatch.delenv("COMMANDER_BUILDER_CONFIG", raising=False)
    monkeypatch.setattr(config_store, "_is_windows", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\x\AppData\Local")
    p = config_store.config_path()
    assert p.name == "config.json"
    assert "commander-builder" in str(p)


# --- load / save round-trip ----------------------------------------------

def test_load_missing_returns_empty(cfg_file):
    assert config_store.load_config() == {}

def test_load_corrupt_returns_empty(cfg_file):
    cfg_file.write_text("{not json", encoding="utf-8")
    assert config_store.load_config() == {}


def test_load_drops_unknown_keys(cfg_file):
    cfg_file.write_text(json.dumps({"model": "x", "junk": 1}), encoding="utf-8")
    assert config_store.load_config() == {"model": "x"}


def test_save_round_trip_and_perms(cfg_file):
    config_store.save_config({"model": "claude", "junk": "dropped"})
    assert config_store.load_config() == {"model": "claude"}
    if os.name != "nt":
        assert (cfg_file.stat().st_mode & 0o777) == 0o600


# --- redaction ------------------------------------------------------------

def test_redact_never_emits_raw_token(cfg_file):
    red = config_store.redact_config({"anthropic_api_key": "sk-ant-abcd1234efgh5678"})
    assert "anthropic_api_key" not in red
    assert red["anthropic_api_key_set"] is True
    assert red["anthropic_api_key_hint"] == "...5678"


def test_redact_unset_token(cfg_file):
    red = config_store.redact_config({})
    assert red["anthropic_api_key_set"] is False
    assert "anthropic_api_key_hint" not in red


def test_redact_passes_through_nonsecret(cfg_file):
    red = config_store.redact_config({"model": "claude", "default_bracket": 3})
    assert red["model"] == "claude"
    assert red["default_bracket"] == 3


# --- validation -----------------------------------------------------------

def test_validate_rejects_unknown_key():
    _, errors = config_store.validate_update({"nope": 1})
    assert errors and "unknown config key" in errors[0]


def test_validate_accepts_well_formed_token():
    norm, errors = config_store.validate_update(
        {"anthropic_api_key": "sk-ant-abcd1234efgh5678ijkl"})
    assert not errors
    assert norm["anthropic_api_key"].startswith("sk-ant-")


def test_validate_rejects_malformed_token():
    norm, errors = config_store.validate_update({"anthropic_api_key": "hunter2"})
    assert errors and "Anthropic API key" in errors[0]
    assert "anthropic_api_key" not in norm


def test_validate_empty_token_clears():
    norm, errors = config_store.validate_update({"anthropic_api_key": ""})
    assert not errors
    assert norm["anthropic_api_key"] is None  # clear sentinel


def test_validate_bracket_range():
    _, errors = config_store.validate_update({"default_bracket": 9})
    assert errors and "1-5" in errors[0]
    norm, errors = config_store.validate_update({"default_bracket": "4"})
    assert not errors and norm["default_bracket"] == 4


def test_validate_string_key():
    norm, errors = config_store.validate_update({"model": "claude"})
    assert not errors and norm["model"] == "claude"


# --- the removed "Moxfield user" setting (owner decision 2027-01-01) ------

def test_moxfield_user_is_no_longer_a_setting():
    assert "moxfield_user" not in config_store.ALLOWED_KEYS
    assert "moxfield_user" in config_store.RETIRED_KEYS


def test_an_update_that_still_sends_moxfield_user_is_accepted_and_ignored():
    """A page cached from before the removal still sends the key: the
    save must go through, with nothing stored under it."""
    norm, errors = config_store.validate_update(
        {"moxfield_user": "Alice", "model": "claude"})
    assert not errors
    assert norm == {"model": "claude"}


def test_a_config_file_that_still_has_moxfield_user_loads_untouched(cfg_file):
    """The old key is ignored on load and the file is not rewritten just
    to drop it."""
    import json
    cfg_file.write_text(
        json.dumps({"moxfield_user": "Bob", "model": "claude",
                    "default_bracket": 4}),
        encoding="utf-8",
    )
    before = cfg_file.read_bytes()
    assert config_store.config_problem() is None
    assert config_store.load_config() == {
        "model": "claude", "default_bracket": 4}
    assert "moxfield_user" not in config_store.redact_config(
        config_store.load_config())
    assert cfg_file.read_bytes() == before


# --- apply_update merge semantics -----------------------------------------

def test_apply_update_sets_and_clears(cfg_file):
    config_store.apply_update({"model": "claude", "default_bracket": 4})
    assert config_store.load_config() == {"model": "claude", "default_bracket": 4}
    # None clears just that key, leaves the rest.
    config_store.apply_update({"default_bracket": None})
    assert config_store.load_config() == {"model": "claude"}


def test_apply_update_token_persists_but_redacts(cfg_file):
    config_store.apply_update({"anthropic_api_key": "sk-ant-abcd1234efgh5678"})
    stored = config_store.load_config()
    assert stored["anthropic_api_key"] == "sk-ant-abcd1234efgh5678"
    red = config_store.redact_config(stored)
    assert "anthropic_api_key" not in red and red["anthropic_api_key_set"]


# ---------------------------------------------------------------------------
# R3 W-07 / W-08 (2026-09-03)
# ---------------------------------------------------------------------------

def test_deck_dir_must_be_an_existing_absolute_directory(tmp_path):
    """R3 W-07: ``/etc``-style paths were fine, but ``"\\x00"`` bricked the
    next launch (ValueError in the serve thread), a relative path was
    CWD-relative, and a file path yielded an empty library silently."""
    from commander_builder import config_store as cs

    f = tmp_path / "some file.txt"
    f.write_text("x", encoding="utf-8")
    for bad in ("\x00", "relative/../../x", str(f), str(tmp_path / "missing")):
        normalized, errors = cs.validate_update({"deck_dir": bad})
        assert errors and errors[0].startswith("deck_dir:"), bad
        assert "deck_dir" not in normalized
    normalized, errors = cs.validate_update({"deck_dir": str(tmp_path)})
    assert errors == [] and normalized["deck_dir"] == str(tmp_path.resolve())
    # Clearing still works.
    assert cs.validate_update({"deck_dir": ""}) == ({"deck_dir": None}, [])


def test_save_config_is_atomic_and_owner_only_from_the_first_byte(
        cfg_file, monkeypatch):
    """R3 W-08: write_text-then-chmod left a 0o644 window and a
    truncating write failure left '' (key gone)."""
    import os
    from commander_builder import config_store as cs

    key = "sk-ant-" + "a" * 20
    cs.save_config({"anthropic_api_key": key})
    if os.name != "nt":
        assert oct(cfg_file.stat().st_mode & 0o777) == "0o600"
        assert oct(cfg_file.parent.stat().st_mode & 0o777) == "0o700"

    real = os.fsync

    def boom(fd):
        raise OSError("ENOSPC simulated")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError):
        cs.save_config({"anthropic_api_key": "sk-ant-" + "b" * 20})
    monkeypatch.setattr(os, "fsync", real)
    # The previous config survived the failed write, and no temp is left.
    assert cs.load_config(cfg_file)["anthropic_api_key"] == key
    assert not list(cfg_file.parent.glob(".*.tmp"))
