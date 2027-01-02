"""Web backend hardening: the loopback gate, deck ids, JSON errors, the
import / save / sim routes and the deck-write races.

Deck and card data here is real: the decks are the committed lists under
``tests/fixtures`` (copied into a temp deck folder, sometimes with one
line changed by the test), and card data comes from the committed oracle
snapshots.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import tracemalloc
from pathlib import Path

import pytest

flask = pytest.importorskip("flask")

from commander_builder import dck_utils
from commander_builder.web import _helpers, routes_decks, routes_sim
from commander_builder.web.app import (
    _is_ip_literal_host,
    _is_loopback_peer,
    create_app,
)

pytestmark = pytest.mark.usefixtures(
    "offline_scryfall", "offline_edhrec", "offline_game_changers",
    "offline_moxfield",
)

FIXTURES = Path(__file__).parent / "fixtures"
HAKBAL = FIXTURES / "hakbal_original_2026-12-27.dck"
HAKBAL_V2 = FIXTURES / "hakbal_v2_2026-12-27.dck"
GOBBY = FIXTURES / "green_gobby_b4_2026-12-28.dck"
ARCHIDEKT_JSON = FIXTURES / "archidekt_deck_shape.json"

DECK = "[USER] Hakbal [B3]"
LAN = {"REMOTE_ADDR": "192.168.1.50"}


def _put_fixture(deck_dir: Path, fixture: Path, stem: str) -> Path:
    target = deck_dir / f"{stem}.dck"
    shutil.copyfile(fixture, target)
    return target


@pytest.fixture
def deck_dir(tmp_path) -> Path:
    d = tmp_path / "commander"
    d.mkdir()
    _put_fixture(d, HAKBAL, DECK)
    return d


@pytest.fixture
def app(deck_dir, tmp_path, monkeypatch):
    monkeypatch.setenv(
        "COMMANDER_BUILDER_CONFIG", str(tmp_path / "no_such_config.json"))
    app = create_app(deck_dir=deck_dir, knowledge_db=tmp_path / "k.sqlite")
    app.config["TESTING"] = True
    return app


@pytest.fixture
def client(app):
    return app.test_client()


# ---------------------------------------------------------------------------
# F2: the loopback gate checks the peer address, not just the Host header
# ---------------------------------------------------------------------------

def test_lan_peer_with_a_spoofed_loopback_host_is_refused(client):
    resp = client.get(
        "/api/decks", headers={"Host": "localhost"}, environ_base=LAN)
    assert resp.status_code == 403
    assert resp.mimetype == "application/json"


def test_lan_peer_cannot_delete_a_deck(client, deck_dir):
    resp = client.delete(
        f"/api/deck_text?deck={DECK}", headers={"Host": "127.0.0.1"},
        environ_base=LAN, json={})
    assert resp.status_code == 403
    assert (deck_dir / f"{DECK}.dck").exists()


@pytest.mark.parametrize(
    "peer", ["127.0.0.1", "127.8.9.10", "::1", "::ffff:127.0.0.1"])
def test_loopback_peers_are_served(client, peer):
    resp = client.get("/api/decks", environ_base={"REMOTE_ADDR": peer})
    assert resp.status_code == 200


@pytest.mark.parametrize("addr, expected", [
    ("127.0.0.1", True), ("::1", True), ("::ffff:127.0.0.1", True),
    ("192.168.1.50", False), ("10.0.0.1", False), ("::ffff:10.0.0.1", False),
    ("", False), (None, False), ("localhost", False),
])
def test_is_loopback_peer(addr, expected):
    assert _is_loopback_peer(addr) is expected


@pytest.mark.parametrize("host, expected", [
    ("192.168.1.5:5000", True), ("192.168.1.5", True), ("[fe80::1]:5000", True),
    ("evil.example", False), ("evil.example:5000", False),
    ("192.168.1.5:abc", False), ("", False),
])
def test_is_ip_literal_host(host, expected):
    assert _is_ip_literal_host(host) is expected


def test_allow_lan_serves_a_lan_peer_but_not_a_dns_name(deck_dir, tmp_path):
    app = create_app(
        deck_dir=deck_dir, knowledge_db=tmp_path / "k.sqlite", allow_lan=True)
    lan_client = app.test_client()
    ok = lan_client.get(
        "/api/decks", headers={"Host": "192.168.1.5:5000"}, environ_base=LAN)
    assert ok.status_code == 200
    # Rebinding needs a name, so a name stays refused even in LAN mode.
    named = lan_client.get(
        "/api/decks", headers={"Host": "evil.example:5000"}, environ_base=LAN)
    assert named.status_code == 403
    # A same-origin POST from the LAN page carries its own origin.
    posted = lan_client.post(
        "/api/log_error", headers={
            "Host": "192.168.1.5:5000", "Origin": "http://192.168.1.5:5000"},
        environ_base=LAN, json={"message": "x"})
    assert posted.status_code == 200


def test_main_passes_allow_lan_only_when_asked(monkeypatch, capsys):
    from commander_builder.web import app as app_module, process_guard
    seen = []

    class _App:
        def run(self, **kw):
            seen.append(("run", kw))

    def fake_create(deck_dir=None, allow_lan=False, **_):
        seen.append(("create", allow_lan))
        return _App()

    monkeypatch.setattr(app_module, "create_app", fake_create)
    monkeypatch.setattr(process_guard, "install", lambda: None)

    monkeypatch.setattr("sys.argv", ["web", "--host", "0.0.0.0"])
    assert app_module.main() == 0
    assert ("create", False) in seen
    assert "REFUSED" in capsys.readouterr().out

    seen.clear()
    monkeypatch.setattr("sys.argv", ["web", "--host", "0.0.0.0", "--allow-lan"])
    assert app_module.main() == 0
    assert ("create", True) in seen
    assert "no login" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# F2: deck ids are checked as strings before any filesystem call
# ---------------------------------------------------------------------------

HOSTILE_IDS = [
    r"\\evil.invalid\share\x", "//evil.invalid/share/x", "C:x", r"C:\x",
    "a/b", r"a\b", "..", "deck.dck:stream", "x\x00y", "x\ny",
]


@pytest.mark.parametrize("deck_id", HOSTILE_IDS)
def test_hostile_deck_id_never_reaches_the_filesystem(
        deck_dir, monkeypatch, deck_id):
    touched = []
    real_resolve = Path.resolve

    def spy(self, *a, **kw):
        touched.append(str(self))
        return real_resolve(self, *a, **kw)

    monkeypatch.setattr(Path, "resolve", spy)
    assert _helpers._resolve_deck_path(deck_dir, deck_id, None) is None
    assert touched == []


@pytest.mark.skipif(os.name != "nt", reason="UNC paths are a Windows matter")
@pytest.mark.parametrize("explicit", [
    r"\\evil.invalid\share\x.dck", "//evil.invalid/share/x.dck",
    r"\\?\UNC\evil.invalid\share\x.dck",
])
def test_unc_explicit_path_never_reaches_the_os_resolver(
        deck_dir, monkeypatch, explicit):
    import ntpath
    seen = []
    real = ntpath._getfinalpathname

    def spy(path):
        seen.append(str(path))
        return real(path)

    monkeypatch.setattr(ntpath, "_getfinalpathname", spy)
    assert _helpers._resolve_deck_path(deck_dir, None, explicit) is None
    assert [s for s in seen if "evil" in s] == []


@pytest.mark.skipif(os.name != "nt", reason="NTFS streams are a Windows matter")
def test_stream_colon_in_explicit_path_is_refused(deck_dir):
    explicit = str(deck_dir / f"{DECK}.dck") + ":hidden.dck"
    assert _helpers._resolve_deck_path(deck_dir, None, explicit) is None


@pytest.mark.parametrize("stem", [
    "[USER] Kozilek's Return & Friends, Vol. 2 (draft) [B3]",
    "[PREMADE] Hakbal - copy (2) [B4]",
    "Norman Osborn + Green Goblin v2",
])
def test_ordinary_deck_names_still_resolve(client, deck_dir, stem):
    target = _put_fixture(deck_dir, HAKBAL, stem)
    assert _helpers._resolve_deck_path(deck_dir, stem, None) == target.resolve()
    assert _helpers._resolve_deck_path(
        deck_dir, None, str(target)) == target.resolve()
    resp = client.get("/api/deck_text", query_string={"deck": stem})
    assert resp.status_code == 200


def test_hostile_deck_id_is_a_json_404(client):
    resp = client.get(
        "/api/deck_text", query_string={"deck": r"\\evil.invalid\share\x"})
    assert resp.status_code == 404
    assert resp.mimetype == "application/json"


# ---------------------------------------------------------------------------
# F10: a wrong body shape is a JSON 400, never an HTML 500
# ---------------------------------------------------------------------------

BAD_BODIES = [
    ("post", "/api/import_deck", [1]),
    ("post", "/api/import_deck", {"name": 5, "paste_text": "x"}),
    ("post", "/api/import_deck", {"name": "x", "paste_text": 5}),
    ("post", "/api/import_deck", {"name": "x", "moxfield_url": ["u"]}),
    ("put", f"/api/deck_text?deck={DECK}", [1]),
    ("put", f"/api/deck_text?deck={DECK}", {"text": 5}),
    ("put", f"/api/deck_text?deck={DECK}", {"text": "[Main]", "base_version": 1}),
    ("post", "/api/build_deck", [1]),
    ("post", "/api/build_deck", {"commander": 5}),
    ("post", "/api/build_deck", {"commander": "x", "name": 5}),
    ("post", "/api/bulk_import", [1]),
    ("post", "/api/bulk_import", {"urls": [], "refresh": "yes"}),
    ("put", f"/api/deck_source?deck={DECK}", [1]),
    ("put", f"/api/deck_source?deck={DECK}", {"moxfield_url": 5}),
    ("post", "/api/propose_swap", [1]),
    ("post", "/api/propose_swap", {"deck": 5, "new_text": "x", "games": 10}),
    ("post", "/api/propose_swap", {"deck": DECK, "new_text": 5, "games": 10}),
    ("post", "/api/propose_swap_async", "text"),
    ("post", "/api/save_iteration", [1]),
    ("post", "/api/save_iteration", {"deck_id": 5}),
    ("post", "/api/save_iteration", {"deck_id": "x", "verdict": 5}),
    ("post", "/api/save_iteration", {"deck_id": "x", "verdict_notes": {}}),
    ("post", "/api/log_error", [1]),
    ("post", "/api/log_error", {"message": 5}),
    ("post", "/api/log_error", {"message": "x", "stack": 5}),
    ("patch", "/api/iterations/1/verdict", [1]),
    ("patch", "/api/iterations/1/milestone", [1]),
    ("put", "/api/config", [1]),
]


@pytest.mark.parametrize("method, url, body", BAD_BODIES)
def test_bad_body_is_a_json_400(client, method, url, body):
    resp = getattr(client, method)(url, json=body)
    assert resp.status_code == 400, resp.get_data(as_text=True)[:200]
    assert resp.mimetype == "application/json"
    assert "error" in resp.get_json()


def test_unexpected_error_in_an_api_route_is_json_without_the_message(
        client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret-detail-do-not-echo")

    monkeypatch.setattr(routes_decks, "read_deck_text", boom)
    resp = client.get("/api/deck_audit", query_string={"deck": DECK})
    assert resp.status_code == 500
    assert resp.mimetype == "application/json"
    assert resp.get_json()["detail"] == "RuntimeError"
    assert "secret-detail" not in resp.get_data(as_text=True)


# ---------------------------------------------------------------------------
# F6 / F7: card lines go through the shared parser; quantities are capped
# ---------------------------------------------------------------------------

def _with_line_changed(fixture: Path, old: str, new: str) -> str:
    text = dck_utils.read_deck_text(fixture)
    assert old in text, old
    return text.replace(old, new, 1)


def test_deck_audit_counts_a_foil_game_changer(client, deck_dir):
    foil = _with_line_changed(
        HAKBAL, "1 Rhystic Study|J22|114", "1 Rhystic Study+|J22|114")
    (deck_dir / f"{DECK}.dck").write_text(foil, encoding="utf-8")
    body = client.get("/api/deck_audit", query_string={"deck": DECK}).get_json()
    assert "Rhystic Study" in body["in_deck_game_changers"]
    assert not any(n.endswith("+") for n in body["unverified_cards"])


def test_import_refuses_an_absurd_quantity(client, deck_dir):
    paste = _with_line_changed(
        HAKBAL, "9 Island|J25|86", "999999999 Island|J25|86")
    resp = client.post(
        "/api/import_deck", json={"name": "Too Many", "paste_text": paste})
    assert resp.status_code == 400
    assert "quantity" in resp.get_json()["error"]
    assert not list(deck_dir.glob("*Too Many*"))


def test_save_refuses_an_absurd_quantity(client, deck_dir):
    before = (deck_dir / f"{DECK}.dck").read_bytes()
    text = _with_line_changed(
        HAKBAL, "9 Island|J25|86", "999999999 Island|J25|86")
    resp = client.put(f"/api/deck_text?deck={DECK}", json={"text": text})
    assert resp.status_code == 400
    assert (deck_dir / f"{DECK}.dck").read_bytes() == before


def test_a_normal_deck_passes_the_quantity_check():
    assert routes_decks.oversized_quantity_lines(
        dck_utils.read_deck_text(HAKBAL)) == []


def test_dashboard_does_not_allocate_per_copy(tmp_path, monkeypatch):
    from commander_builder import deck_dashboard
    cards = json.loads((FIXTURES / "oracle_forge_names_2026-12-28.json")
                       .read_text(encoding="utf-8"))["cards"]
    name = "Birgi, God of Storytelling // Harnfel, Horn of Bounty"
    text = dck_utils.read_deck_text(GOBBY)
    line = next(l for l in text.splitlines()
                if l.startswith(f"1 {name}"))
    deck = tmp_path / "[USER] Gobby [B4].dck"
    deck.write_text(
        text.replace(line, "999999999" + line[1:], 1), encoding="utf-8")
    monkeypatch.setattr(
        deck_dashboard, "lookup_card",
        lambda card, **_: cards.get(card))

    tracemalloc.start()
    try:
        data = deck_dashboard.build_dashboard(deck, bracket=4)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 50 * 1024 * 1024
    assert data.stat_tiles["avg_cmc"] == cards[name]["cmc"]


# ---------------------------------------------------------------------------
# F3: bulk import does not overwrite a deck that is already on disk
# ---------------------------------------------------------------------------

ARCHIDEKT_URL = "https://archidekt.com/decks/24864897/hazel"


@pytest.fixture
def archidekt_fetches(monkeypatch):
    from commander_builder import archidekt_client, moxfield_import
    raw = json.loads(ARCHIDEKT_JSON.read_text(encoding="utf-8"))
    calls = []

    def fake_fetch(deck_id, *a, **k):
        calls.append(str(deck_id))
        return raw

    monkeypatch.setattr(archidekt_client, "fetch_deck", fake_fetch)
    monkeypatch.setattr(moxfield_import, "FETCH_SLEEP_SEC", 0)
    return calls


def _first_import(client, deck_dir) -> Path:
    resp = client.post("/api/bulk_import", json={"urls": [ARCHIDEKT_URL]})
    body = resp.get_json()
    assert body["success_count"] == 1, body
    return Path(body["successes"][0]["path"])


def _edit_locally(path: Path) -> bytes:
    """Drop the last mainboard line: a local edit a re-import would undo."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    last_card = max(i for i, l in enumerate(lines)
                    if dck_utils.parse_card_line(l) is not None)
    del lines[last_card]
    path.write_text("".join(lines), encoding="utf-8")
    return path.read_bytes()


def test_bulk_import_skips_an_archidekt_deck_already_on_disk(
        client, deck_dir, archidekt_fetches):
    path = _first_import(client, deck_dir)
    edited = _edit_locally(path)
    archidekt_fetches.clear()

    body = client.post(
        "/api/bulk_import", json={"urls": [ARCHIDEKT_URL]}).get_json()

    assert body["success_count"] == 0
    assert body["duplicate_count"] == 1
    assert body["duplicates"][0]["existing_path"] == str(path)
    assert path.read_bytes() == edited
    assert archidekt_fetches == []


def test_bulk_import_refresh_overwrites_and_keeps_a_backup(
        client, deck_dir, archidekt_fetches):
    path = _first_import(client, deck_dir)
    original = path.read_bytes()
    edited = _edit_locally(path)

    body = client.post(
        "/api/bulk_import",
        json={"urls": [ARCHIDEKT_URL], "refresh": True}).get_json()

    assert body["success_count"] == 1, body
    entry = body["successes"][0]
    assert entry["refreshed"] is True
    backup = Path(entry["backup_path"])
    assert backup.read_bytes() == edited
    assert not backup.name.endswith(".dck")
    assert dck_utils.main_card_quantities(
        dck_utils.read_deck_text(Path(entry["path"]))
    ) == dck_utils.main_card_quantities(original.decode("utf-8"))


def test_bulk_import_refresh_backs_up_a_moxfield_deck(
        client, deck_dir, monkeypatch):
    from commander_builder import moxfield_import
    path = deck_dir / f"{DECK}.dck"
    before = path.read_bytes()
    calls = []

    def fake_import(url, out_dir, is_user):
        calls.append(url)
        return path

    monkeypatch.setattr(moxfield_import, "import_deck", fake_import)
    url = "https://moxfield.com/decks/wfWOfj2sMU6FTaXco2D2wQ"

    body = client.post(
        "/api/bulk_import", json={"urls": [url], "refresh": True}).get_json()

    assert calls == [url]
    assert body["success_count"] == 1, body
    assert Path(body["successes"][0]["backup_path"]).read_bytes() == before


# ---------------------------------------------------------------------------
# F5: a verdict without notes keeps the stored notes
# ---------------------------------------------------------------------------

@pytest.fixture
def saved_iteration(client):
    resp = client.post("/api/save_iteration", json={
        "deck_id": DECK, "deck_name": "Hakbal", "bracket": 3,
        "verdict": "pending", "verdict_notes": "try the new counterspells",
    })
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()["id"]


def test_verdict_without_notes_keeps_the_notes(client, saved_iteration):
    resp = client.patch(
        f"/api/iterations/{saved_iteration}/verdict", json={"verdict": "kept"})
    assert resp.status_code == 200
    row = client.get(f"/api/iteration/{saved_iteration}").get_json()
    assert row["verdict"] == "kept"
    assert row["verdict_notes"] == "try the new counterspells"


def test_verdict_with_null_notes_clears_them(client, saved_iteration):
    client.patch(f"/api/iterations/{saved_iteration}/verdict",
                 json={"verdict": "kept", "notes": None})
    row = client.get(f"/api/iteration/{saved_iteration}").get_json()
    assert row["verdict_notes"] is None


def test_verdict_with_notes_replaces_them(client, saved_iteration):
    client.patch(f"/api/iterations/{saved_iteration}/verdict",
                 json={"verdict": "reverted", "notes": "too slow"})
    row = client.get(f"/api/iteration/{saved_iteration}").get_json()
    assert row["verdict_notes"] == "too slow"


def test_verdict_for_an_unknown_iteration_is_404(client, saved_iteration):
    resp = client.patch("/api/iterations/987654/verdict",
                        json={"verdict": "kept"})
    assert resp.status_code == 404
    assert resp.mimetype == "application/json"


# ---------------------------------------------------------------------------
# F8 / F13: staging for a sim
# ---------------------------------------------------------------------------

def _swap_payload(deck: str, mode: str = "pod") -> dict:
    return {"deck": deck, "new_text": dck_utils.read_deck_text(HAKBAL_V2),
            "games": 10, "bracket": 3, "mode": mode}


def test_staged_deck_name_never_starts_with_a_dash(deck_dir, monkeypatch):
    from commander_builder import forge_runner
    monkeypatch.setattr(forge_runner.ForgeRunner, "locate",
                        classmethod(lambda cls: object()))
    stem = "[USER] -x [B3]"
    _put_fixture(deck_dir, HAKBAL, stem)

    ctx, err = routes_sim._prepare_swap(deck_dir, _swap_payload(stem))

    assert err is None
    try:
        assert not ctx["new_path"].name.startswith("-")
        assert ctx["new_path"].exists()
    finally:
        routes_sim._cleanup_staged(ctx)


def test_sim_is_handed_the_folder_the_decks_were_staged_in(
        client, deck_dir, monkeypatch):
    """The deck folder the app uses is what reaches compare(), as
    ``deck_dir``, with both decks present in it at call time."""
    from types import SimpleNamespace
    from commander_builder import compare_versions, forge_runner
    monkeypatch.setattr(forge_runner.ForgeRunner, "locate",
                        classmethod(lambda cls: object()))
    seen = {}

    def fake_compare(**kw):
        seen["deck_dir"] = kw["deck_dir"]
        seen["present"] = ((kw["deck_dir"] / kw["old_deck"]).exists()
                           and (kw["deck_dir"] / kw["new_deck"]).exists())
        stats = SimpleNamespace(wins=0, games=0)
        return SimpleNamespace(
            winner="tie", old_stats=stats, new_stats=stats, draws=0,
            margin=0, total_games=0, timestamp="t", pods=[],
            pods_planned=0, stopped_early=False)

    monkeypatch.setattr(compare_versions, "compare", fake_compare)
    resp = client.post("/api/propose_swap", json=_swap_payload(DECK))
    assert resp.status_code == 200, resp.get_json()
    assert seen["deck_dir"] == deck_dir.resolve()
    assert seen["present"] is True
    assert not list(deck_dir.glob("*_proposed_*"))


def test_1v1_staging_leaves_nothing_behind_when_forge_is_missing(
        client, deck_dir, monkeypatch):
    from commander_builder import forge_runner

    def no_forge(cls):
        raise RuntimeError("no Forge here")

    monkeypatch.setattr(
        forge_runner.ForgeRunner, "locate", classmethod(no_forge))
    resp = client.post("/api/propose_swap", json=_swap_payload(DECK, "1v1"))
    assert resp.status_code == 503
    constructed = deck_dir.parent / "constructed"
    assert list(constructed.glob("*.dck")) == []
    assert not list(deck_dir.glob("*_proposed_*"))


# ---------------------------------------------------------------------------
# R1-R4: deck-write races
# ---------------------------------------------------------------------------

def test_deck_source_put_does_not_revert_a_concurrent_save(
        app, client, deck_dir, monkeypatch):
    path = deck_dir / f"{DECK}.dck"
    path.write_text(
        dck_utils.read_deck_text(HAKBAL).replace(
            "Moxfield=wfWOfj2sMU6FTaXco2D2wQ\n", ""), encoding="utf-8")
    competing = dck_utils.read_deck_text(HAKBAL_V2)
    real_line_ending = routes_decks.line_ending
    saver = []

    def slow_line_ending(text):
        # Between deck_source's read and its write: a second request
        # saves a different list. Give it time to land if it can.
        def save():
            app.test_client().put(
                f"/api/deck_text?deck={DECK}", json={"text": competing})
        t = threading.Thread(target=save)
        t.start()
        t.join(timeout=1.0)
        saver.append(t)
        return real_line_ending(text)

    monkeypatch.setattr(routes_decks, "line_ending", slow_line_ending)
    resp = client.put(
        f"/api/deck_source?deck={DECK}",
        json={"moxfield_url": "https://moxfield.com/decks/wfWOfj2sMU6FTaXco2D2wQ"})
    assert resp.status_code == 200
    saver[0].join(timeout=10)
    assert not saver[0].is_alive()

    assert dck_utils.main_card_quantities(dck_utils.read_deck_text(path)) == \
        dck_utils.main_card_quantities(competing)


def test_marker_is_kept_when_the_deck_changed_under_the_dashboard(
        app, client, deck_dir, monkeypatch):
    from types import SimpleNamespace
    from commander_builder import dck_meta
    from commander_builder.web import routes_dashboard
    path = deck_dir / f"{DECK}.dck"
    agreeing = {"declared": 3, "estimate": 3, "mismatch_level": None}
    monkeypatch.setattr(
        routes_dashboard, "build_dashboard",
        lambda *a, **k: SimpleNamespace(
            to_dict=lambda: {"bracket_estimate": dict(agreeing)}))

    def save_lands_meanwhile(_path):
        path.write_text(dck_meta.set_bracket_unverified(
            dck_utils.read_deck_text(HAKBAL_V2), 3), encoding="utf-8")
        return {}

    monkeypatch.setattr(routes_dashboard, "_sim_coverage", save_lands_meanwhile)
    resp = client.get("/api/dashboard/core", query_string={"deck": DECK})
    assert resp.status_code == 200
    assert dck_meta.read_bracket_unverified(dck_utils.read_deck_text(path)) == 3


def test_marker_is_cleared_when_the_deck_did_not_change(
        app, client, deck_dir, monkeypatch):
    from types import SimpleNamespace
    from commander_builder import dck_meta
    from commander_builder.web import routes_dashboard
    path = deck_dir / f"{DECK}.dck"
    path.write_text(dck_meta.set_bracket_unverified(
        dck_utils.read_deck_text(HAKBAL), 3), encoding="utf-8")
    monkeypatch.setattr(
        routes_dashboard, "build_dashboard",
        lambda *a, **k: SimpleNamespace(to_dict=lambda: {"bracket_estimate": {
            "declared": 3, "estimate": 3, "mismatch_level": None}}))
    monkeypatch.setattr(routes_dashboard, "_sim_coverage", lambda _p: {})
    assert client.get(
        "/api/dashboard/core", query_string={"deck": DECK}).status_code == 200
    assert dck_meta.read_bracket_unverified(
        dck_utils.read_deck_text(path)) is None


def test_stale_editor_save_is_a_409(client, deck_dir):
    path = deck_dir / f"{DECK}.dck"
    loaded = client.get("/api/deck_text", query_string={"deck": DECK}).get_json()
    assert loaded["version"]
    # The deck changes elsewhere after the editor loaded it.
    shutil.copyfile(HAKBAL_V2, path)
    elsewhere = path.read_bytes()

    resp = client.put(f"/api/deck_text?deck={DECK}", json={
        "text": loaded["text"], "base_version": loaded["version"]})

    assert resp.status_code == 409
    assert resp.get_json()["current_version"] != loaded["version"]
    assert path.read_bytes() == elsewhere


def test_fresh_editor_save_returns_the_next_version(client, deck_dir):
    loaded = client.get("/api/deck_text", query_string={"deck": DECK}).get_json()
    saved = client.put(f"/api/deck_text?deck={DECK}", json={
        "text": dck_utils.read_deck_text(HAKBAL_V2),
        "base_version": loaded["version"]})
    assert saved.status_code == 200
    again = client.get("/api/deck_text", query_string={"deck": DECK}).get_json()
    assert saved.get_json()["version"] == again["version"]
    # Without base_version a save still works (scripted callers).
    plain = client.put(f"/api/deck_text?deck={DECK}",
                       json={"text": loaded["text"]})
    assert plain.status_code == 200


def test_save_does_not_recreate_a_deleted_deck(client, deck_dir, monkeypatch):
    path = deck_dir / f"{DECK}.dck"
    text = dck_utils.read_deck_text(path)
    real = routes_decks._resolve_deck_path

    def resolve_then_delete(*a, **k):
        found = real(*a, **k)
        path.unlink()
        return found

    monkeypatch.setattr(routes_decks, "_resolve_deck_path", resolve_then_delete)
    resp = client.put(f"/api/deck_text?deck={DECK}", json={"text": text})
    assert resp.status_code == 404
    assert not path.exists()


def test_built_deck_is_never_written_over_an_existing_one(deck_dir):
    path = deck_dir / f"{DECK}.dck"
    before = path.read_bytes()
    built = dck_utils.read_deck_text(HAKBAL_V2)
    with pytest.raises(FileExistsError):
        routes_decks.write_built_deck(path, built, overwrite=False)
    assert path.read_bytes() == before
    routes_decks.write_built_deck(path, built, overwrite=True)
    assert dck_utils.read_deck_text(path) == built
    fresh = deck_dir / "[USER] Fresh [B3].dck"
    routes_decks.write_built_deck(fresh, built, overwrite=False)
    assert dck_utils.read_deck_text(fresh) == built


def test_deck_lock_is_shared_between_spellings_of_one_path(deck_dir):
    path = deck_dir / f"{DECK}.dck"
    assert _helpers.deck_lock(path) is _helpers.deck_lock(
        deck_dir / "." / f"{DECK}.dck")
    assert _helpers.deck_lock(path) is not _helpers.deck_lock(
        deck_dir / "other.dck")
