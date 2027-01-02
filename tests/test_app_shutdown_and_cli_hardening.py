"""Stopping Forge when the app stops, the config file, and the status /
history / dashboard readers.

Deck data is real: the committed lists under ``tests/fixtures``, with at
most one line changed by the test that needs it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from commander_builder import config_store, dck_utils, desktop
from commander_builder.web import process_guard

FIXTURES = Path(__file__).parent / "fixtures"
HAKBAL = FIXTURES / "hakbal_original_2026-12-27.dck"
# Same shape as the key the existing config tests store; not a real key.
FAKE_KEY = "sk-ant-abcd1234efgh5678"


# ---------------------------------------------------------------------------
# F4: closing the app ends Forge and frees the profile
# ---------------------------------------------------------------------------

@pytest.fixture
def guard():
    process_guard.reset_for_tests()
    yield process_guard
    process_guard.reset_for_tests()


def _wait_gone(proc: subprocess.Popen, seconds: float = 10.0) -> bool:
    try:
        proc.wait(timeout=seconds)
        return True
    except subprocess.TimeoutExpired:
        return False


def test_shutdown_ends_the_child_process_and_frees_the_profile(
        guard, tmp_path, monkeypatch):
    from commander_builder import forge_batch
    # A harmless long-running child stands in for the Forge JVM; its image
    # name is what the guard is told to look for.
    image = os.path.basename(sys.executable).lower()
    monkeypatch.setattr(
        guard, "_FORGE_IMAGES", frozenset({image, "python", "python.exe"}))
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"])
    profile = tmp_path / "forge"
    profile.mkdir()
    lock = forge_batch._try_acquire_profile(profile)
    cleaned = []
    try:
        assert lock is not None and lock.path is not None
        assert lock.path.exists()
        deadline = time.monotonic() + 10
        while child.pid not in guard.forge_children():
            assert time.monotonic() < deadline, "child never showed up"
            time.sleep(0.05)

        with guard.sim_running(cleanup=lambda: cleaned.append("staged")):
            result = guard.shutdown(exiting=False)

        assert _wait_gone(child)
        assert not lock.path.exists()
        assert cleaned == ["staged"]
        assert result["killed"] >= 1
        assert result["locks_released"] >= 1
        assert forge_batch._try_acquire_profile(profile) is not None
    finally:
        if child.poll() is None:
            child.kill()
        for held in forge_batch._LOCK_HEARTBEAT.tracked():
            held.release()


def test_shutdown_leaves_other_processes_alone(guard):
    # Not a Forge image: the guard must not touch it.
    other = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        guard.shutdown(exiting=False)
        time.sleep(0.3)
        assert other.poll() is None
    finally:
        other.kill()


def test_finished_sim_drops_its_cleanup(guard):
    cleaned = []
    with guard.sim_running(cleanup=lambda: cleaned.append(1)):
        pass
    guard.shutdown(exiting=False)
    assert cleaned == []


@pytest.mark.skipif(os.name != "nt", reason="job objects are Windows only")
def test_forge_process_in_the_job_dies_with_the_job(guard, monkeypatch):
    """The hard-kill backstop: a process adopted into the kill-on-close
    job is ended by Windows when the job's last handle closes."""
    import ctypes
    image = os.path.basename(sys.executable).lower()
    monkeypatch.setattr(
        guard, "_FORGE_IMAGES", frozenset({image, "python", "python.exe"}))
    monkeypatch.setattr(guard, "_job_handle", None)
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        deadline = time.monotonic() + 10
        while guard.adopt_forge_children() < 1:
            assert time.monotonic() < deadline, "child never adopted"
            time.sleep(0.05)
        handle = guard._job()
        assert handle
        # What happens when this process dies: the handle goes away.
        ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(handle))
        assert _wait_gone(child)
    finally:
        guard._job_handle = None
        if child.poll() is None:
            child.kill()


def test_closing_the_desktop_window_stops_the_sims_first(monkeypatch):
    monkeypatch.setattr(desktop, "wait_until_up", lambda *a, **k: True)
    order = []

    class _Server:
        def shutdown(self):
            order.append("server")

    class _Lock:
        def close(self):
            order.append("lock")

    class _Event:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, fn):
            self.handlers.append(fn)
            return self

    class _Window:
        class events:
            closing = _Event()

    class _Webview:
        @staticmethod
        def create_window(title, url, **kw):
            return _Window

        @staticmethod
        def start():
            for fn in _Window.events.closing.handlers:
                fn()

    desktop.launch(
        deck_dir="C:/decks", port=5601, webview=_Webview,
        serve=lambda *a: _Server(), _acquire_lock=_Lock,
        _stop_sims=lambda: order.append("sims"),
    )
    assert order == ["sims", "server", "lock"]


# ---------------------------------------------------------------------------
# F9: config.json is read tolerantly and never saved over when unreadable
# ---------------------------------------------------------------------------

@pytest.fixture
def cfg_file(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "config.json"
    monkeypatch.setenv("COMMANDER_BUILDER_CONFIG", str(path))
    return path


def test_config_with_a_bom_is_read(cfg_file):
    cfg_file.write_bytes(
        b"\xef\xbb\xbf" + json.dumps({"anthropic_api_key": FAKE_KEY}).encode())
    assert config_store.load_config()["anthropic_api_key"] == FAKE_KEY
    assert config_store.config_problem() is None


def test_update_keeps_the_key_of_a_bom_config(cfg_file):
    cfg_file.write_bytes(
        b"\xef\xbb\xbf" + json.dumps({"anthropic_api_key": FAKE_KEY}).encode())
    config_store.apply_update({"default_bracket": 3})
    stored = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert stored == {"anthropic_api_key": FAKE_KEY, "default_bracket": 3}


@pytest.mark.parametrize("content", [
    b'{"anthropic_api_key": "' + FAKE_KEY.encode() + b'", "model": "caf\xe9"}',
    b'{"anthropic_api_key": "' + FAKE_KEY.encode() + b'",',
    b'["' + FAKE_KEY.encode() + b'"]',
])
def test_unreadable_config_is_never_saved_over(cfg_file, content):
    cfg_file.write_bytes(content)
    assert config_store.load_config() == {}
    problem = config_store.config_problem()
    assert problem and FAKE_KEY not in problem
    with pytest.raises(config_store.ConfigUnreadableError) as raised:
        config_store.apply_update({"default_bracket": 3})
    assert FAKE_KEY not in str(raised.value)
    assert cfg_file.read_bytes() == content


def test_config_routes_report_an_unreadable_file_and_leave_it(
        cfg_file, tmp_path):
    pytest.importorskip("flask")
    from commander_builder.web.app import create_app
    content = b'{"anthropic_api_key": "' + FAKE_KEY.encode() + b'", "m": "\xe9"}'
    cfg_file.write_bytes(content)
    decks = tmp_path / "decks"
    decks.mkdir()
    client = create_app(
        deck_dir=decks, knowledge_db=tmp_path / "k.sqlite").test_client()

    got = client.get("/api/config")
    assert got.status_code == 200
    assert "config_error" in got.get_json()

    put = client.put("/api/config", json={"default_bracket": 3})
    assert put.status_code == 409
    assert put.mimetype == "application/json"
    assert FAKE_KEY not in got.get_data(as_text=True)
    assert FAKE_KEY not in put.get_data(as_text=True)
    assert cfg_file.read_bytes() == content


@pytest.mark.parametrize("value", [
    r"\\evil.invalid\share\decks", "//evil.invalid/share/decks",
    r"\\?\C:\decks",
])
def test_network_deck_dir_is_refused_without_touching_it(monkeypatch, value):
    def must_not_run(self, *a, **k):
        raise AssertionError("filesystem touched")

    monkeypatch.setattr(Path, "exists", must_not_run)
    assert "network paths" in config_store.deck_dir_problem(value)


# ---------------------------------------------------------------------------
# F6 / F11 / F12 and the commander's Game Changer
# ---------------------------------------------------------------------------

def test_status_survives_a_deck_that_is_not_utf8(tmp_path):
    from commander_builder.status import collect_user_decks_summary
    deck_dir = tmp_path / "decks"
    deck_dir.mkdir()
    raw = HAKBAL.read_bytes().replace(
        b"[metadata]", b"[metadata]\nDisplayName=Hakbal caf\xe9", 1)
    assert b"\xe9" in raw
    (deck_dir / "[USER] Hakbal [B3].dck").write_bytes(raw)
    rows = collect_user_decks_summary(
        deck_dir=deck_dir, db_path=tmp_path / "k.sqlite")
    assert len(rows) == 1


def test_status_commander_name_drops_the_foil_marker(tmp_path):
    from commander_builder.status import _parse_dck_metadata
    text = dck_utils.read_deck_text(HAKBAL)
    line = "1 Hakbal of the Surging Soul|LCC|3"
    assert line in text
    deck = tmp_path / "[USER] Hakbal [B3].dck"
    deck.write_text(text.replace(
        line, "1 Hakbal of the Surging Soul+|LCC|3", 1), encoding="utf-8")
    assert _parse_dck_metadata(deck)[2] == "Hakbal of the Surging Soul"


def test_history_reads_the_web_apps_sim_report():
    from commander_builder.report import _format_sim_summary
    real = json.loads((FIXTURES / "miku_batch1_compare_report_2026-12-19.json")
                      .read_text(encoding="utf-8"))
    old_w = real["old_stats"]["wins"]
    new_w = real["new_stats"]["wins"]
    # The shape /api/propose_swap returns and /api/save_iteration stores:
    # flat win counts and an ABSOLUTE margin.
    web = {"old_wins": old_w, "new_wins": new_w,
           "total_games": real["total_games"], "draws": real["draws"],
           "winner": real["winner"], "margin": abs(new_w - old_w)}
    line = _format_sim_summary(web)
    assert f"OLD {old_w} - {new_w} NEW" in line
    assert f"over {real['total_games']} games" in line


def test_moxfield_line_drops_the_foil_marker():
    from commander_builder.moxfield_push import to_moxfield_line
    assert to_moxfield_line("1 Rhystic Study+|J22|114") == \
        "1 Rhystic Study (J22) 114"
    assert to_moxfield_line("1 Rhystic Study+") == "1 Rhystic Study"
    assert to_moxfield_line("1 Rhystic Study|J22|114") == \
        "1 Rhystic Study (J22) 114"


@pytest.fixture
def offline_dashboard(monkeypatch, offline_scryfall, offline_edhrec,
                      offline_game_changers):
    from commander_builder import deck_dashboard
    monkeypatch.setattr(deck_dashboard, "lookup_card", lambda *a, **k: None)
    return deck_dashboard


def test_dashboard_counts_a_foil_game_changer(tmp_path, offline_dashboard):
    text = dck_utils.read_deck_text(HAKBAL)
    deck = tmp_path / "[USER] Hakbal [B3].dck"
    deck.write_text(text, encoding="utf-8")
    plain = offline_dashboard.build_dashboard(deck, bracket=3)
    assert "Rhystic Study" in plain.legality["in_deck_game_changers"]

    line = "1 Rhystic Study|J22|114"
    assert line in text
    deck.write_text(
        text.replace(line, "1 Rhystic Study+|J22|114", 1), encoding="utf-8")
    foil = offline_dashboard.build_dashboard(deck, bracket=3)
    assert foil.legality["in_deck_game_changers"] == \
        plain.legality["in_deck_game_changers"]
    assert foil.stat_tiles["n_game_changers"] == \
        plain.stat_tiles["n_game_changers"]


def test_dashboard_counts_a_game_changer_commander(tmp_path, offline_dashboard):
    from commander_builder.game_changers import load_game_changers
    # A commander that is itself on the Game Changers list (the list the
    # app ships with), heading the real Hakbal 99.
    commander = "Tergrid, God of Fright"
    assert commander in load_game_changers()
    text = dck_utils.read_deck_text(HAKBAL)
    deck = tmp_path / "[USER] Hakbal [B3].dck"
    deck.write_text(text, encoding="utf-8")
    before = offline_dashboard.build_dashboard(deck, bracket=3)

    line = "1 Hakbal of the Surging Soul|LCC|3"
    assert line in text
    deck.write_text(text.replace(line, f"1 {commander}", 1), encoding="utf-8")
    after = offline_dashboard.build_dashboard(deck, bracket=3)

    assert commander in after.legality["in_deck_game_changers"]
    assert after.legality["n_game_changers"] == \
        before.legality["n_game_changers"] + 1
    assert after.stat_tiles["n_game_changers"] == \
        before.stat_tiles["n_game_changers"] + 1
